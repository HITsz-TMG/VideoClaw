import asyncio
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from api.schemas.sandbox import (
    SandboxI2IRequest,
    SandboxLLMRequest,
    SandboxT2IRequest,
    SandboxVideoRequest,
    SandboxVLMRequest,
)
from core.identity import CurrentUser, get_current_user, owner_key
from core.media_refs import canonicalize_media_value, materialize_media_value
from core.object_operations import current_boot_id, register_resource_delete
from core.ownership import is_owner
from core.resource_publisher import ResourcePublisher
from core.video_dispatch_runtime import get_dispatch_runtime
from core.video_generation_service import resolve_managed_instance
from core.video_managed_bridge import ManagedBridgeError, managed_video_submit
from core.video_pool_selection import parse_strict_int
from core.video_dispatch_errors import HTTP_STATUS_BY_ERROR
from core.video_dispatch_service import DispatchUnavailable
from db.repositories import SandboxRepo
from db.repositories.video_dispatch import VideoDispatchRepo

router = APIRouter(tags=["Sandbox"])
logger = logging.getLogger(__name__)

# 活动任务仍在进程内（D16）；成功记录、文件索引与路径索引只在 DB
SANDBOX_ACTIVE_TASKS: dict[str, dict] = {}
SANDBOX_STAGE = "sandbox"
HISTORY_LIMIT = 1000
SANDBOX_LOCK = threading.RLock()


def _media_input(value: str, field: str, user: CurrentUser) -> Tuple[str, str]:
    """用户媒体入参 → (canonical 持久值, 物化运行值)；记录只存前者。"""
    del field  # validation errors are raised by canonicalize/materialize
    canonical = str(canonicalize_media_value(value, user))
    return canonical, materialize_media_value(canonical, user)


def _media_inputs(values: List[str] | None, field: str, user: CurrentUser) -> Tuple[List[str], List[str]]:
    pairs = [_media_input(item, field, user) for item in (values or []) if str(item or "").strip()]
    return [canonical for canonical, _ in pairs], [runtime for _, runtime in pairs]


def _iso(value: Any) -> str:
    try:
        return datetime.fromtimestamp(int(value) / 1000).isoformat()
    except (TypeError, ValueError):
        return ""


def _record_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": str(row["record_id"]),
        "owner": str(row.get("owner") or ""),
        "tool": str(row.get("tool") or ""),
        "model": str(row.get("model") or ""),
        "input": row.get("input_json") or {},
        "output": row.get("output_json") or {},
        "files": list(row.get("files_json") or []),
        "created_at": _iso(row.get("created_at")),
    }


def _record_visible(record_id: str, job: Optional[Dict[str, Any]]) -> bool:
    if job is None:
        return True
    return (
        str(job.get("state") or "") == "succeeded"
        and str(job.get("postprocess_state") or "") == "complete"
    )


def _load_history(owner: str) -> List[dict]:
    rows = SandboxRepo().list(owner, limit=HISTORY_LIMIT)
    states = VideoDispatchRepo().sandbox_record_job_states(
        owner_key(owner), [str(row["record_id"]) for row in rows]
    )
    return [
        _record_view(row) for row in rows
        if _record_visible(str(row["record_id"]), states.get(str(row["record_id"])))
    ]


def _publisher(record_id: str, user: CurrentUser) -> ResourcePublisher:
    return ResourcePublisher(
        owner=user.login, domain="sandbox", resource_id=record_id, stage=SANDBOX_STAGE, boot_id=current_boot_id(),
    )


def _commit_record(
    publisher: ResourcePublisher,
    *,
    tool: str,
    model: str,
    input_data: dict,
    output_data: dict,
    media: List[Tuple[str, str]] = (),
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """成功结果：发布本次输出 → 记录 + 文件行 + 路径索引同事务。"""
    from core.sandbox_records import publish_sandbox_record

    return publish_sandbox_record(
        publisher, tool=tool, model=model, input_data=input_data,
        output_data=output_data, media=media,
    )


def _start_active_task(tool: str, model: str, input_data: dict, owner: str, task_id: Optional[str] = None) -> str:
    with SANDBOX_LOCK:
        task_id = str(task_id or uuid.uuid4().hex)
        SANDBOX_ACTIVE_TASKS[task_id] = {
            "id": task_id,
            "owner": str(owner),
            "tool": tool,
            "model": model,
            "input": input_data,
            "status": "running",
            "progress": 1,
            "created_at": datetime.now().isoformat(),
        }
        return task_id


def _finish_active_task(task_id: str) -> None:
    with SANDBOX_LOCK:
        SANDBOX_ACTIVE_TASKS.pop(task_id, None)


def _audio_reference(value: str, user: CurrentUser, record_id: str):
    """音频参考 → 推理可取的 HTTP 地址（D16/D17）：远程/data 原样；受管对象按需预签名；
    legacy/上传文件复制为本记录名下的受管暂存对象再签发。不再拼裸 `/code` 网关地址。

    返回 (canonical 持久值, 推理用 URL, 暂存对象或 None)。
    """
    from core.reference_values import StagingUnavailable, stage_for_http
    from models.media_types import UnsupportedReference, select_for_protocol

    text = (value or "").strip()
    if not text:
        raise ValueError("音频参考为空（audio_url 不能为空字符串）")
    if text.startswith(("http://", "https://", "data:")):
        return text, text, None
    canonical = str(canonicalize_media_value(text, user))
    try:
        ref, staged = stage_for_http(
            canonical, user, domain="sandbox", resource_id=record_id,
            execution_id=record_id, boot_id=current_boot_id(),
        )
        url = select_for_protocol("http_uri", ref)["http_uri"]
    except (StagingUnavailable, UnsupportedReference) as exc:
        raise ValueError(f"音频参考无法生成推理端可访问的地址（需要对象存储可用）: {exc}") from exc
    return canonical, url, staged


def _release(staged) -> None:
    if staged is None:
        return
    from core.reference_values import release_staging

    try:
        release_staging(staged, remote_done=True)
    except Exception:
        logger.warning("sandbox staging release failed: %s", staged, exc_info=True)


# 请求模型
@router.get("/api/sandbox/history")
async def sandbox_get_history(user: CurrentUser = Depends(get_current_user)):
    """获取历史记录列表"""
    history = await run_in_threadpool(_load_history, user.login)
    return {
        "success": True,
        "records": [
            {
                "id": r["id"],
                "tool": r["tool"],
                "model": r["model"],
                "input": r["input"],
                "output": r.get("output"),
                "created_at": r["created_at"],
            }
            for r in history
        ]
    }


@router.get("/api/sandbox/tasks")
async def sandbox_get_active_tasks(user: CurrentUser = Depends(get_current_user)):
    """获取临时工作台正在执行的任务"""
    with SANDBOX_LOCK:
        tasks = [
            dict(task) for task in SANDBOX_ACTIVE_TASKS.values()
            if is_owner(task.get("owner"), user)
        ]
    repo = VideoDispatchRepo()
    for job in await run_in_threadpool(
        repo.list_jobs_by_owner, user.owner_key, source_kind="sandbox", active_only=True
    ):
        snapshot = dict(job.get("snapshot_json") or {})
        metadata = snapshot.get("source_metadata") or {}
        tasks.append({
            "id": str(job["job_id"]),
            "job_id": str(job["job_id"]),
            "record_id": str(job.get("source_id") or ""),
            "owner": str(job.get("owner") or ""),
            "tool": "video",
            "model": str(metadata.get("model") or ""),
            "input": dict(metadata.get("input") or {}),
            "status": str(job.get("state") or "queued"),
            "progress": 1,
            "created_at": _iso(job.get("accepted_at")),
        })
    return {"success": True, "tasks": tasks}


@router.get("/api/sandbox/tasks/{task_id}")
async def sandbox_get_task(task_id: str, user: CurrentUser = Depends(get_current_user)):
    """解析受管视频深链：job_id/record_id 均可，返回活动或终态作业。"""
    job = await run_in_threadpool(VideoDispatchRepo().get_sandbox_job_for_task, user.owner_key, task_id)
    if job is None:
        raise HTTPException(status_code=404, detail="task not found")
    snapshot = dict(job.get("snapshot_json") or {})
    metadata = snapshot.get("source_metadata") or {}
    return {
        "success": True,
        "task": {
            "id": str(job["job_id"]),
            "job_id": str(job["job_id"]),
            "record_id": str(job.get("source_id") or ""),
            "owner": str(job.get("owner") or ""),
            "tool": "video",
            "model": str(metadata.get("model") or ""),
            "input": dict(metadata.get("input") or {}),
            "status": str(job.get("state") or "queued"),
            "dispatch_phase": str(job.get("postprocess_state") or job.get("state") or ""),
            "error_detail": job.get("error_json"),
            "progress": 1,
            "created_at": _iso(job.get("accepted_at")),
        },
    }


@router.get("/api/sandbox/history/{record_id}")
async def sandbox_get_record(record_id: str, user: CurrentUser = Depends(get_current_user)):
    """获取单条历史记录详情"""
    row = await run_in_threadpool(SandboxRepo().get, record_id)
    if row and is_owner(row.get("owner"), user):
        states = await run_in_threadpool(
            VideoDispatchRepo().sandbox_record_job_states,
            user.owner_key, [str(record_id)],
        )
        if _record_visible(str(record_id), states.get(str(record_id))):
            return {"success": True, "record": _record_view(row)}
    return {"success": False, "error": "记录不存在"}


@router.delete("/api/sandbox/history/{record_id}")
async def sandbox_delete_record(record_id: str, user: CurrentUser = Depends(get_current_user)):
    """删除历史记录：同事务登记对象/本地文件清理后删记录（级联文件行与路径索引）。"""
    owner = user.login

    def delete() -> str:
        return VideoDispatchRepo().delete_sandbox_history_record(
            record_id=record_id, owner_login=owner, owner_key=user.owner_key,
            before_delete=lambda cur: register_resource_delete(
                cur, owner=owner, domain="sandbox", resource_id=record_id
            ),
        )

    status = await run_in_threadpool(delete)
    if status == "in_progress":
        return JSONResponse(status_code=409, content={
            "success": False, "error_code": "sandbox_record_in_progress",
            "error": "受管视频仍在生成或收尾，完成前不能删除记录",
        })
    if status != "deleted":
        return {"success": False, "error": "记录不存在"}
    logger.info("Sandbox history deleted (object cleanup queued): record_id=%s", record_id)
    return {"success": True}


@router.post("/api/sandbox/llm")
async def sandbox_llm(
    req: SandboxLLMRequest, user: CurrentUser = Depends(get_current_user)
):
    """临时工作台 - LLM 文字生成"""
    from models.llm_client import LLM
    client = LLM()
    input_data = {"prompt": req.prompt, "web_search": req.web_search}
    task_id = _start_active_task("llm", req.model, input_data, user.login)
    try:
        logger.info("Sandbox LLM started: model=%s web_search=%s", req.model, req.web_search)
        result = await run_in_threadpool(
            client.query,
            req.prompt,
            model=req.model,
            web_search=req.web_search,
        )
        await run_in_threadpool(
            _commit_record, _publisher(task_id, user), tool="llm", model=req.model,
            input_data=input_data, output_data={"response": result},
        )
        logger.info("Sandbox LLM completed: model=%s record_id=%s", req.model, task_id)
        return {"success": True, "result": result, "record_id": task_id}
    except Exception as e:
        logger.exception("Sandbox LLM failed: model=%s", req.model)
        return {"success": False, "error": str(e)}
    finally:
        _finish_active_task(task_id)


@router.post("/api/sandbox/vlm")
async def sandbox_vlm(
    req: SandboxVLMRequest, user: CurrentUser = Depends(get_current_user)
):
    """临时工作台 - VLM 图片理解"""
    from models.vlm_client import VLM
    client = VLM()
    # 图片入参统一守卫（I-A）：本地路径限定白名单，越界在发起请求前拒绝
    try:
        image_inputs, image_paths = _media_inputs(req.images, "图片", user)
    except ValueError as e:
        logger.warning("Sandbox VLM media input rejected: model=%s %s", req.model, e)
        return {"success": False, "error": str(e)}
    input_data = {"prompt": req.prompt, "images": image_inputs}
    task_id = _start_active_task("vlm", req.model, input_data, user.login)
    try:
        logger.info("Sandbox VLM started: model=%s images=%d", req.model, len(image_paths))
        result = await run_in_threadpool(
            client.query,
            req.prompt,
            image_paths=image_paths,
            model=req.model,
        )
        await run_in_threadpool(
            _commit_record, _publisher(task_id, user), tool="vlm", model=req.model,
            input_data=input_data, output_data={"response": result},
        )
        logger.info("Sandbox VLM completed: model=%s record_id=%s", req.model, task_id)
        return {"success": True, "result": result, "record_id": task_id}
    except Exception as e:
        logger.exception("Sandbox VLM failed: model=%s", req.model)
        return {"success": False, "error": str(e)}
    finally:
        _finish_active_task(task_id)


async def _image_tool(
    tool: str, model: str, prompt: str, ratio: Optional[str], input_data: dict,
    image_paths: Optional[List[str]], user: CurrentUser,
) -> dict:
    from models.image_client import ImageClient

    client = ImageClient()
    task_id = _start_active_task(tool, model, input_data, user.login)
    publisher = _publisher(task_id, user)
    try:
        save_dir = await run_in_threadpool(publisher.ensure_root)
        logger.info("Sandbox %s started: model=%s ratio=%s", tool.upper(), model, ratio)
        result = await run_in_threadpool(
            client.generate_image,
            prompt,
            model=model,
            image_paths=image_paths,
            save_dir=save_dir,
            video_ratio=ratio,
        )
        images = [str(path) for path in result] if isinstance(result, list) else []
        record, mapping = await run_in_threadpool(
            _commit_record, publisher, tool=tool, model=model, input_data=input_data,
            output_data={"images": images}, media=[(path, "image") for path in images],
        )
        logger.info("Sandbox %s completed: model=%s record_id=%s images=%d", tool.upper(), model, task_id, len(images))
        return {"success": True, "result": record["output"].get("images", []), "record_id": task_id}
    except Exception as e:
        logger.exception("Sandbox %s failed: model=%s", tool.upper(), model)
        return {"success": False, "error": str(e)}
    finally:
        await run_in_threadpool(publisher.cleanup_root)
        _finish_active_task(task_id)


@router.post("/api/sandbox/t2i")
async def sandbox_t2i(
    req: SandboxT2IRequest, user: CurrentUser = Depends(get_current_user)
):
    """临时工作台 - 文生图"""
    input_data = {"prompt": req.prompt, "style": req.style, "ratio": req.ratio}
    return await _image_tool("t2i", req.model, req.prompt, req.ratio, input_data, None, user)


@router.post("/api/sandbox/i2i")
async def sandbox_i2i(
    req: SandboxI2IRequest, user: CurrentUser = Depends(get_current_user)
):
    """临时工作台 - 图生图"""
    # 图片入参统一守卫（I-A）：本地路径限定白名单，越界在发起生成前拒绝
    try:
        image_input, image_path = _media_input(req.image or "", "参考图片", user)
    except ValueError as e:
        logger.warning("Sandbox I2I media input rejected: model=%s %s", req.model, e)
        return {"success": False, "error": str(e)}
    input_data = {"prompt": req.prompt, "reference_image": image_input}
    return await _image_tool("i2i", req.model, req.prompt, req.ratio, input_data, [image_path], user)


def _sandbox_record_id(user: CurrentUser, submission_id: str) -> str:
    return "sandbox-" + uuid.uuid5(
        uuid.NAMESPACE_URL, f"videoclaw:sandbox-video:{user.owner_key}:{submission_id}"
    ).hex


async def _wait_managed_job(job_id: str, timeout: float) -> Dict[str, Any]:
    job_id = str(job_id or "")
    if not job_id:
        raise ManagedBridgeError("dispatch_unavailable", "受管作业缺少 job_id")
    deadline = time.monotonic() + max(1.0, float(timeout))
    while time.monotonic() < deadline:
        job = await run_in_threadpool(VideoDispatchRepo().get_job, job_id)
        if job is None:
            raise ManagedBridgeError("dispatch_unavailable", "受管作业不存在")
        state = str(job.get("state") or "queued")
        if state == "succeeded":
            return job
        if state in ("failed", "cancelled"):
            error = job.get("error_json") or {}
            raise ManagedBridgeError(
                str(error.get("error_code") or "video_dispatch_failed"),
                str(error.get("reason") or error.get("error") or "受管视频生成失败"),
            )
        if state == "unknown" and str((job.get("error_json") or {}).get("error_code") or "") == "dispatch_unknown":
            raise ManagedBridgeError("dispatch_unknown", "提交结果未知，作业已进入人工核对")
        await asyncio.sleep(0.2)
    raise ManagedBridgeError("queue_timeout", "本地等待受管视频作业超时")


def _integer_parameter(value: Any, field: str, *, default: Optional[int] = None) -> Optional[int]:
    if value is None or value == "":
        return default
    parsed = parse_strict_int(value)
    if parsed is None:
        raise ManagedBridgeError(
            "parameter_invalid", f"{field} 必须为严格整数",
            issues=[{"field": field, "code": "parameter_invalid", "reason": "拒绝 bool、浮点及非整数字符串"}],
        )
    return parsed


def _managed_error(exc: ManagedBridgeError) -> JSONResponse:
    if exc.error_code in (
        "invalid_dispatch_mode", "model_required", "async_requires_managed",
        "invalid_submission", "parameter_invalid",
    ):
        status = 400
    elif exc.error_code == "dispatch_unavailable":
        status = 500
    else:
        status = HTTP_STATUS_BY_ERROR.get(exc.error_code, 409)
    return JSONResponse(status_code=status, content={
        "success": False, "error": exc.reason, "error_code": exc.error_code,
        "issues": exc.issues,
    })


@router.post("/api/sandbox/video")
async def sandbox_video(
    req: SandboxVideoRequest, request: Request, user: CurrentUser = Depends(get_current_user)
):
    """临时工作台视频：受管默认异步受理，非受管保留同步兼容入口。"""
    del request
    from models.video_client import VideoClient

    try:
        duration = _integer_parameter(req.duration, "duration", default=5)
        fps = _integer_parameter(req.fps, "fps")
        short_edge = _integer_parameter(req.short_edge, "short_edge")
    except ManagedBridgeError as exc:
        return _managed_error(exc)
    submission_id = str(req.client_submission_id or "").strip()
    if len(submission_id) > 200:
        return _managed_error(ManagedBridgeError("invalid_submission", "client_submission_id 过长"))
    model_name = str(req.model or "").strip()
    dispatch_mode = str(req.video_dispatch_mode or "manual").strip().lower()
    if dispatch_mode not in ("auto", "manual"):
        return _managed_error(ManagedBridgeError("invalid_dispatch_mode", "video_dispatch_mode 必须是 auto 或 manual"))
    async_requested = bool(req.async_job)
    if async_requested and not submission_id:
        return _managed_error(ManagedBridgeError("invalid_submission", "异步受管视频必须提供 client_submission_id"))
    submission_id = submission_id or uuid.uuid4().hex
    record_id = _sandbox_record_id(user, submission_id)
    publisher = _publisher(record_id, user)
    staged = None
    accepted_managed = False
    preserve_root = False
    try:
        try:
            image_input = str(canonicalize_media_value(req.image, user)) if req.image else ""
            video_inputs = [str(canonicalize_media_value(value, user)) for value in (req.reference_videos or []) if str(value or "").strip()]
            audio_input = str(canonicalize_media_value(req.audio_url, user)) if req.audio_url else ""
        except ValueError as exc:
            logger.warning("Sandbox video media reference rejected: model=%s %s", req.model, exc)
            return JSONResponse(status_code=400, content={"success": False, "error": str(exc), "error_code": "invalid_media"})
        input_data = {
            "prompt": req.prompt,
            "reference_image": image_input,
            "audio_url": audio_input,
            "reference_videos": video_inputs,
            "ratio": req.ratio,
            "resolution": req.resolution,
            "duration": duration,
            "fps": fps,
            "short_edge": short_edge,
        }
        mode = "first_frame" if image_input else ("reference" if video_inputs else "t2va")
        request_key = f"sandbox:{submission_id}"
        existing = await run_in_threadpool(
            VideoDispatchRepo().get_job_by_request, user.owner_key, request_key, "video"
        )
        if existing is not None:
            snapshot = dict(existing.get("snapshot_json") or {})
            metadata = dict(snapshot.get("source_metadata") or {})
            same_input = (
                str(existing.get("source_kind") or "") == "sandbox"
                and str(existing.get("source_id") or "") == record_id
                and str(snapshot.get("mode") or "") == mode
                and dict(metadata.get("input") or {}) == input_data
                and str(metadata.get("dispatch_mode") or "") == dispatch_mode
                and str(metadata.get("requested_profile_id") or "") == str(req.video_profile_id or "")
                and (dispatch_mode != "manual" or str(metadata.get("model") or "") == model_name)
            )
            if not same_input:
                preserve_root = True
                return _managed_error(ManagedBridgeError("submission_conflict", "同一 client_submission_id 已绑定不同输入"))
            accepted_managed = True
            if async_requested:
                return JSONResponse(status_code=202, content={
                    "success": True, "async_job": True, "job_id": existing["job_id"],
                    "record_id": record_id, "submission_id": submission_id,
                    "dispatch": {
                        "state": str(existing.get("state") or "queued"),
                        "profile_id": existing.get("profile_id"),
                        "queue_deadline_at": existing.get("queue_deadline_at"),
                    },
                })
            if str(existing.get("state") or "") == "succeeded":
                record = await run_in_threadpool(SandboxRepo().get, record_id)
                if record is None:
                    return _managed_error(ManagedBridgeError("publish_failed", "受管视频已完成但 sandbox 记录未提交"))
                view = _record_view(record)
                return {
                    "success": True, "result": view["output"].get("video"),
                    "video_path": view["output"].get("video_path", ""),
                    "record_id": record_id, "job_id": existing["job_id"], "warnings": [],
                }
            await _wait_managed_job(existing["job_id"], 10800.0 + 600.0)
            record = await run_in_threadpool(SandboxRepo().get, record_id)
            if record is None:
                return _managed_error(ManagedBridgeError("publish_failed", "受管视频已完成但 sandbox 记录未提交"))
            view = _record_view(record)
            return {
                "success": True, "result": view["output"].get("video"),
                "video_path": view["output"].get("video_path", ""),
                "record_id": record_id, "job_id": existing["job_id"], "warnings": [],
            }
        selected_instance = None
        effective_profile = str(req.video_profile_id or "")
        runtime = get_dispatch_runtime()
        if dispatch_mode == "auto":
            if runtime is None:
                return _managed_error(ManagedBridgeError("dispatch_not_started", "视频调度运行时尚未启动"))
            try:
                resolution = runtime.service.resolve_execution_pool(
                    mode=mode,
                    explicit_profile_id=effective_profile or None,
                    parameters={
                        "duration": duration, "ratio": req.ratio, "resolution": req.resolution,
                        "fps": fps, "short_edge": short_edge,
                    },
                )
            except DispatchUnavailable as exc:
                return _managed_error(ManagedBridgeError(
                    str(getattr(exc, "error_code", "dispatch_unavailable") or "dispatch_unavailable"),
                    str(exc),
                ))
            except Exception as exc:  # noqa: BLE001
                logger.exception("sandbox auto pool resolution failed")
                return _managed_error(ManagedBridgeError("dispatch_unavailable", str(exc)))
            if resolution.error:
                reason = (
                    "输入参数不合法" if resolution.error == "parameter_invalid"
                    else "没有支持当前生成方式的就绪资源池"
                )
                return _managed_error(ManagedBridgeError(
                    resolution.error, reason,
                    issues=list(getattr(resolution, "issues", ()) or ()),
                ))
            effective_profile = str(resolution.contract.profile_id or "")
            pool_runtime = runtime.service.runtime()
            for member in resolution.members:
                instance = pool_runtime.instances.get(member)
                if instance is not None and instance.enabled:
                    selected_instance = instance.instance_id
                    model_name = instance.model_id
                    break
            if not selected_instance:
                return _managed_error(ManagedBridgeError("pool_not_ready", "资源池暂无可用实例"))
        elif not model_name:
            return _managed_error(ManagedBridgeError("model_required", "手动模式必须选择视频模型"))

        try:
            managed = resolve_managed_instance(model_name, selected_instance) if selected_instance else resolve_managed_instance(model_name)
        except Exception as exc:  # noqa: BLE001
            return _managed_error(ManagedBridgeError(
                str(getattr(exc, "error_code", "managed_instance_invalid") or "managed_instance_invalid"), str(exc),
            ))
        if managed is None:
            if async_requested:
                return _managed_error(ManagedBridgeError("async_requires_managed", "异步接口仅用于受管视频；非受管模型请使用同步入口"))
            task_id = _start_active_task("video", model_name, input_data, user.login, task_id=record_id)
            try:
                image_path = materialize_media_value(image_input, user) if image_input else ""
                reference_video_paths = [materialize_media_value(value, user) for value in video_inputs]
                audio_reference_url = None
                if audio_input:
                    _canonical, audio_reference_url, staged = await run_in_threadpool(_audio_reference, audio_input, user, task_id)
                save_dir = await run_in_threadpool(publisher.ensure_root)
                save_path = os.path.join(save_dir, "video.mp4")
                result = await run_in_threadpool(
                    VideoClient().generate_video,
                    prompt=req.prompt, image_path=image_path or "", save_path=save_path, model=req.model,
                    duration=duration, shot_type="multi", video_ratio=req.ratio or "16:9",
                    resolution=req.resolution or "768P", fps=fps, short_edge=short_edge,
                    audio_reference_url=audio_reference_url, reference_video_paths=reference_video_paths or None,
                    adjustments=[],
                )
                media = [(save_path, "video")] if os.path.isfile(save_path) else []
                record, _mapping = await run_in_threadpool(
                    _commit_record, publisher, tool="video", model=model_name, input_data=input_data,
                    output_data={"video": result, "video_path": save_path if media else ""}, media=media,
                )
                return {
                    "success": True, "result": record["output"].get("video"),
                    "video_path": record["output"].get("video_path", ""),
                    "record_id": record_id, "warnings": [],
                }
            finally:
                _finish_active_task(task_id)

        save_dir = await run_in_threadpool(publisher.ensure_root)
        save_path = os.path.join(save_dir, "video.mp4")
        submission = await run_in_threadpool(
            managed_video_submit,
            model=model_name, prompt=req.prompt, save_path=save_path, owner=user.login,
            session_id=record_id, execution_id=record_id, source_kind="sandbox", source_id=record_id,
            item_id="video", request_key=f"sandbox:{submission_id}", dispatch_mode=dispatch_mode,
            publish_policy="sandbox_record",
            canonical_image_path=image_input or None,
            canonical_reference_video_paths=video_inputs or None,
            canonical_audio_reference_url=audio_input or None,
            source_metadata={
                "model": model_name, "input": input_data, "dispatch_mode": dispatch_mode,
                "requested_profile_id": str(req.video_profile_id or ""),
            },
            mode=mode, duration=duration, video_ratio=req.ratio or "16:9",
            resolution=req.resolution or "768P", fps=fps, short_edge=short_edge,
            profile_id=effective_profile or None, instance_id=selected_instance,
        )
        accepted_managed = True
        if async_requested:
            job = await run_in_threadpool(runtime.service.get_job, submission["job_id"])
            return JSONResponse(status_code=202, content={
                "success": True, "async_job": True, "job_id": submission["job_id"],
                "record_id": record_id, "submission_id": submission_id,
                "dispatch": {
                    "state": str((job or {}).get("state") or "queued"),
                    "profile_id": submission["profile_id"],
                    "queue_deadline_at": (job or {}).get("queue_deadline_at"),
                },
            })
        queue_timeout = float(runtime.service.runtime().queue_timeout_seconds) if runtime is not None else 3600.0
        await _wait_managed_job(submission["job_id"], queue_timeout + 10800.0 + 600.0)
        record = await run_in_threadpool(SandboxRepo().get, record_id)
        if record is None:
            raise ManagedBridgeError("publish_failed", "受管视频已完成但 sandbox 记录未提交")
        view = _record_view(record)
        return {
            "success": True, "result": view["output"].get("video"),
            "video_path": view["output"].get("video_path", ""),
            "record_id": record_id, "job_id": submission["job_id"], "warnings": [],
        }
    except ManagedBridgeError as exc:
        preserve_root = exc.error_code == "submission_conflict"
        logger.warning("Sandbox managed video rejected: model=%s code=%s %s", model_name, exc.error_code, exc.reason)
        return _managed_error(exc)
    except Exception as exc:
        logger.exception("Sandbox video failed: model=%s", model_name)
        return JSONResponse(status_code=500, content={"success": False, "error": str(exc)})
    finally:
        _release(staged)
        if not accepted_managed and not preserve_root:
            await run_in_threadpool(publisher.cleanup_root)
