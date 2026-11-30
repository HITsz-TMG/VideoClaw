"""模型连通性测试接口：接受自定义模型条目与其供应商（草稿或已保存均可），
按类型发起最小请求验证连通性；MUST NOT 持久化配置。"""

import base64
import logging
import os
import time
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from config import CUSTOM_MODEL_TYPES, CUSTOM_PROTOCOLS, Config
from core.identity import CurrentUser, require_admin
from models.config_model import model_availability, resolve_model_entry

router = APIRouter(tags=["Models"])
logger = logging.getLogger(__name__)

# 1×1 PNG：作为 VLM/图生图/视频连通测试的内置测试图
_TEST_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_TEST_PNG_DATA_URL = f"data:image/png;base64,{_TEST_PNG_B64}"

# 连通测试使用最小时长参数（覆盖模型声明的 min=4 等，避免 1 秒测试被夹取/拒绝）
_TEST_DURATION_CAP = {"min": 1, "max": 60, "integer": True, "verified": True}
# 需从模型声明透传进测试视图的能力键（与任务对齐相关；其余声明不参与连通测试）
_TEST_TASK_CAP_KEYS = ("tasks", "allow_frame_as_reference")


class ModelTestRequest(BaseModel):
    model: Dict[str, Any]
    provider: Any = None  # dict（供应商草稿）或 str（已保存供应商名称）
    model_type: str


def _resolve_provider(req: ModelTestRequest) -> tuple:
    provider = req.provider
    if isinstance(provider, str) and provider:
        provider_config = (Config.CONFIG.get("api_providers") or {}).get(provider)
        if not isinstance(provider_config, dict):
            raise HTTPException(400, f"供应商不存在: {provider}")
        return provider, provider_config
    if isinstance(provider, dict):
        provider_key = str(provider.get("key") or (req.model or {}).get("provider") or "").strip()
        if not provider_key:
            raise HTTPException(400, "供应商缺少名称（key）")
        return provider_key, provider
    raise HTTPException(400, "provider 必须为供应商名称或供应商配置对象")


def _test_capabilities(model_id: str, model_entry: Dict[str, Any]) -> Dict[str, Any]:
    """连通测试的能力视图（design D7）：保留测试时长覆盖，合并任务对齐相关声明。

    来源优先请求体（用户刚编辑但尚未保存的值），请求体缺*某个键*时逐键回退注册表条目：
    不能因请求体带了其它能力（如 fast_h3）就整块跳过回退，否则测试路径会绕过任务约束。
    MUST 合并而非替换：否则声明 duration.min=4 的模型会无法完成 1 秒最小连通测试。
    """
    declared: Dict[str, Any] = {}
    entry_caps = model_entry.get("capabilities")
    if isinstance(entry_caps, dict):
        declared.update(entry_caps)
    missing = [key for key in _TEST_TASK_CAP_KEYS if key not in declared]
    if missing:
        kind, metadata = resolve_model_entry(model_id)
        registry_caps = metadata.get("capabilities") if kind == "custom" else None
        if isinstance(registry_caps, dict):
            for key in missing:
                if key in registry_caps:
                    declared[key] = registry_caps[key]
    capabilities: Dict[str, Any] = {
        key: declared[key] for key in _TEST_TASK_CAP_KEYS if key in declared
    }
    capabilities["duration"] = dict(_TEST_DURATION_CAP)
    return capabilities


def _build_meta(req: ModelTestRequest) -> Dict[str, Any]:
    model_entry = req.model if isinstance(req.model, dict) else {}
    model_id = str(model_entry.get("id") or "").strip()
    if not model_id:
        raise HTTPException(400, "model.id 不能为空")
    if req.model_type not in CUSTOM_MODEL_TYPES:
        raise HTTPException(400, f"model_type 非法（可选：{'/'.join(CUSTOM_MODEL_TYPES)}）")
    provider_key, provider_config = _resolve_provider(req)
    protocol = provider_config.get("protocol")
    base_url = str(provider_config.get("base_url") or "")
    if protocol not in CUSTOM_PROTOCOLS or not base_url.startswith(("http://", "https://")):
        raise HTTPException(400, f"供应商 {provider_key} 缺少 protocol 或 base_url")
    return {
        "id": model_id,
        "name": model_entry.get("name") or model_id,
        "provider": provider_key,
        "provider_label": provider_config.get("name") or provider_key,
        "family": "custom",
        "protocol": protocol,
        "base_url": base_url,
        "api_key": str(provider_config.get("api_key") or ""),
        "request_model": model_entry.get("model") or model_id,
        "type": [req.model_type],
        "abilities": list(model_entry.get("abilities") or []),
        "custom": True,
        # 连通测试使用最小时长参数；任务对齐声明（tasks / allow_frame_as_reference）透传，
        # 否则 ref2va-only 等实例的测试路径不受任务约束、失败只能来自服务端 500（D7）
        "capabilities": _test_capabilities(model_id, model_entry),
    }


def _test_chat(meta: Dict[str, Any], model_type: str) -> str:
    from models.custom_llm import CustomChatClient

    client = CustomChatClient(meta, timeout=60.0)
    try:
        if model_type == "vlm":
            answer = client.query("请回复 OK", image_urls=[_TEST_PNG_DATA_URL])
        else:
            answer = client.query("请回复 OK")
        if not str(answer or "").strip():
            raise RuntimeError("模型返回空内容")
        return f"返回内容: {str(answer)[:80]}"
    finally:
        client.close()


def _test_image(meta: Dict[str, Any], model_type: str) -> str:
    from models.custom_image import CustomImageClient

    save_dir = os.path.join(Config.TEMP_DIR, "model_test")
    os.makedirs(save_dir, exist_ok=True)
    client = CustomImageClient(meta, timeout=180.0)
    try:
        image_paths = None
        if model_type == "i2i":
            test_image = os.path.join(save_dir, "test_input.png")
            with open(test_image, "wb") as f:
                f.write(base64.b64decode(_TEST_PNG_B64))
            image_paths = [test_image]
        paths = client.generate_image(
            "a simple red dot on white background",
            image_paths=image_paths,
            save_dir=save_dir,
            video_ratio="1:1",
            resolution="512x512",
        )
        return f"生成 {len(paths)} 张图片"
    finally:
        client.close()


def _test_video(meta: Dict[str, Any], owner: Optional[str] = None) -> str:
    from core.video_generation_service import resolve_managed_instance
    from core.video_managed_bridge import ManagedBridgeError, managed_video_sync
    from models.custom_common import TaskDeclarationError, TaskNotSupportedError
    from models.custom_video import CustomVideoClient

    save_dir = os.path.join(Config.TEMP_DIR, "model_test")
    os.makedirs(save_dir, exist_ok=True)
    save_path = os.path.join(save_dir, "test_video.mp4")
    managed = resolve_managed_instance(str(meta.get("id") or ""))
    if managed is not None:
        if not owner:
            raise ManagedBridgeError(
                "trusted_context_required", "模型测试缺少可信 owner 上下文"
            )
        from core.video_dispatch_runtime import get_dispatch_runtime
        from core.identity import owner_key

        execution_id = f"model-test-{uuid.uuid4().hex}"
        save_dir = os.path.join(Config.TEMP_DIR, "users", owner_key(owner), "model_test", execution_id)
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir, "test_video.mp4")
        dispatch_runtime = get_dispatch_runtime()
        if dispatch_runtime is None:
            raise ManagedBridgeError(
                "dispatch_not_started", "视频资源池调度运行时尚未启动"
            )
        instance_id = str(managed.get("instance_id") or "")
        pool_runtime = dispatch_runtime.service.runtime()
        modes = set()
        contracts_by_mode = {}
        profiles_by_mode = {}
        for profile_id, profile in pool_runtime.profiles.items():
            if not profile.enabled or instance_id not in profile.members:
                continue
            eligible = {
                item.instance_id
                for item in pool_runtime.eligible_members(profile_id)
            }
            if instance_id not in eligible:
                continue
            for mode_name, contract in profile.contracts.items():
                modes.add(mode_name)
                contracts_by_mode.setdefault(mode_name, contract or {})
                profiles_by_mode.setdefault(mode_name, profile_id)
        if "t2va" in modes:
            mode, image_path, reference_image_paths = "t2va", None, None
        elif "first_frame" in modes or "reference" in modes:
            test_image = os.path.join(save_dir, "test_input.png")
            with open(test_image, "wb") as f:
                f.write(base64.b64decode(_TEST_PNG_B64))
            mode = "first_frame" if "first_frame" in modes else "reference"
            image_path = test_image if mode == "first_frame" else None
            reference_image_paths = [test_image] if mode == "reference" else None
        else:
            raise ManagedBridgeError(
                "pool_not_ready",
                "受管池没有已资格就绪且支持 t2va/first_frame/reference 的实例",
            )
        contract = contracts_by_mode.get(mode) or {}
        resolutions = contract.get("resolutions")
        ratios = contract.get("ratios")
        duration_spec = contract.get("duration") or {}
        try:
            duration = max(1, int(duration_spec.get("min", 1)))
        except (TypeError, ValueError):
            duration = 1
        fps_values = contract.get("fps")
        fps = int(fps_values[0]) if isinstance(fps_values, list) and fps_values else None
        managed_video_sync(
            model=str(meta.get("id") or ""),
            prompt="a small red dot slowly moving on white background",
            save_path=save_path,
            owner=owner,
            session_id=execution_id,
            execution_id=execution_id,
            source_kind="model_test",
            source_id=execution_id,
            item_id="video",
            request_key=execution_id,
            dispatch_mode="manual",
            mode=mode,
            profile_id=profiles_by_mode.get(mode),
            duration=duration,
            video_ratio=str(ratios[0]) if isinstance(ratios, list) and ratios else "1:1",
            resolution=str(resolutions[0]) if isinstance(resolutions, list) and resolutions else "480x480",
            fps=fps,
            image_path=image_path,
            reference_image_paths=reference_image_paths,
            wait_timeout=300.0,
        )
        return f"任务完成并成功下载（经由资源池调度，mode={mode}）"
    client = CustomVideoClient(meta, poll_interval=3.0, poll_timeout=120.0, timeout=120.0)
    try:
        client.generate_video(
            prompt="a small red dot slowly moving on white background",
            image_path=None,
            save_path=save_path,
            duration=1,
            video_ratio="1:1",
            resolution="480x480",
        )
        return "任务完成并成功下载"
    except TaskNotSupportedError as exc:
        # 声明了 tasks 但不含 t2va：连通测试以无参考图的最小请求发起，不是服务故障
        raise RuntimeError(f"该实例不支持纯文生视频（连通测试以无参考图的最小请求发起）：{exc}") from exc
    except TaskDeclarationError as exc:
        raise RuntimeError(f"模型的任务能力声明无效，请先修正 capabilities.tasks：{exc}") from exc
    except RuntimeError as exc:
        if "轮询超时" in str(exc):
            # 任务已成功创建但未在等待窗口内完成：连通性判定通过
            return "任务已创建但未在等待窗口内完成（连通性判定通过）"
        raise
    finally:
        client.close()


@router.get("/api/models/availability")
async def get_model_availability(model: Optional[str] = Query(None)):
    """只读返回指定模型的当前可用性判定 {available, code, reason}。

    code 取值：not_registered / provider_missing / provider_incomplete /
    missing_credentials / ""（可用）。目标模型不可用亦返回 200，由 available=False
    表达；接口不改动配置，不影响 /api/models 既有过滤契约。
    """
    if not model or not model.strip():
        raise HTTPException(400, "model 查询参数不能为空")
    return model_availability(model.strip())


@router.post("/api/models/test")
async def test_model_connection(
    req: ModelTestRequest, user: CurrentUser = Depends(require_admin)
):
    meta = _build_meta(req)
    started = time.time()
    logger.info(
        "Model connectivity test: id=%s type=%s protocol=%s",
        meta["id"],
        req.model_type,
        meta["protocol"],
    )
    try:
        if req.model_type in ("llm", "vlm"):
            detail = await run_in_threadpool(_test_chat, meta, req.model_type)
        elif req.model_type in ("t2i", "i2i"):
            detail = await run_in_threadpool(_test_image, meta, req.model_type)
        else:
            detail = await run_in_threadpool(_test_video, meta, user.login)
        elapsed_ms = int((time.time() - started) * 1000)
        return {
            "success": True,
            "model_type": req.model_type,
            "elapsed_ms": elapsed_ms,
            "reason": "",
            "detail": detail,
        }
    except HTTPException:
        raise
    except Exception as exc:
        elapsed_ms = int((time.time() - started) * 1000)
        logger.warning(
            "Model connectivity test failed: id=%s type=%s", meta["id"], req.model_type, exc_info=True
        )
        return {
            "success": False,
            "model_type": req.model_type,
            "elapsed_ms": elapsed_ms,
            "reason": str(exc)[:500],
            "detail": "",
        }