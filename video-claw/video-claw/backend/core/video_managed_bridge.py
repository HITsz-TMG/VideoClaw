"""4.8：沙盒/Pipeline/模型测试的受管同步桥；统一走 DispatchService 共享槽。"""
from __future__ import annotations

import os
import uuid
from typing import Any, Callable, Dict, List, Optional

from config import Config
from core.identity import owner_key
from core.video_dispatch_runtime import get_dispatch_runtime
from core.video_dispatch_service import DispatchUnavailable
from db.repositories.video_dispatch import DispatchConflict
from core.video_generation_service import BatchVideoItem, resolve_managed_instance
from core.video_dispatch_media import canonical_dispatch_media
from core.video_pool_selection import parse_strict_int
from core.video_reference_gate import limit_reference_images


class ManagedBridgeError(RuntimeError):
    def __init__(
        self, error_code: str, reason: str, *, issues: Optional[List[Dict[str, str]]] = None
    ) -> None:
        super().__init__(reason)
        self.error_code = error_code
        self.reason = reason
        self.issues = [dict(item) for item in (issues or [])]


def is_managed_video_model(model: str) -> bool:
    try:
        return resolve_managed_instance(str(model or "")) is not None
    except Exception:  # noqa: BLE001 - 多实例未指定等由 bridge 给出明确错误
        return True


def _profile_for_instance(runtime, instance_id: str, mode: str) -> Optional[str]:
    for profile_id, profile in runtime.profiles.items():
        if (
            profile.enabled
            and instance_id in profile.members
            and mode in profile.contracts
        ):
            return profile_id
    return None


def managed_video_submit(
    *,
    model: str,
    prompt: str,
    save_path: str,
    owner: str,
    session_id: str,
    execution_id: str,
    mode: str,
    duration: int = 5,
    video_ratio: str = "16:9",
    resolution: Optional[str] = None,
    fps: Optional[int] = None,
    short_edge: Optional[int] = None,
    image_path: Optional[str] = None,
    last_image_path: Optional[str] = None,
    reference_image_paths: Optional[List[str]] = None,
    reference_video_paths: Optional[List[str]] = None,
    audio_reference_url: Optional[str] = None,
    profile_id: Optional[str] = None,
    instance_id: Optional[str] = None,
    on_job_created: Optional[Callable[[str], None]] = None,
    source_kind: str = "workflow",
    source_id: Optional[str] = None,
    item_id: Optional[str] = None,
    request_key: Optional[str] = None,
    dispatch_mode: str = "manual",
    publish_policy: str = "none",
    canonical_image_path: Optional[str] = None,
    canonical_last_image_path: Optional[str] = None,
    canonical_reference_image_paths: Optional[List[str]] = None,
    canonical_reference_video_paths: Optional[List[str]] = None,
    canonical_audio_reference_url: Optional[str] = None,
    source_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """受理一个受管片段并立即返回持久作业句柄，不等待模型完成。"""
    invalid = []
    for field, value in (("duration", duration), ("fps", fps), ("short_edge", short_edge)):
        if value not in (None, "") and parse_strict_int(value) is None:
            invalid.append({"field": field, "code": "parameter_invalid",
                            "reason": "必须为严格整数，拒绝 bool、浮点及非整数字符串"})
    if invalid:
        raise ManagedBridgeError("parameter_invalid", "输入参数不合法", issues=invalid)
    # 受管请求同样执行最终门禁，最多 4 张参考图。
    reference_image_paths = limit_reference_images(reference_image_paths) or None
    if canonical_reference_image_paths is not None:
        canonical_reference_image_paths = limit_reference_images(canonical_reference_image_paths) or None
    dispatch_runtime = get_dispatch_runtime()
    if dispatch_runtime is None:
        raise ManagedBridgeError(
            "dispatch_not_started", "视频资源池调度运行时尚未启动"
        )
    try:
        managed = (
            resolve_managed_instance(model, instance_id)
            if instance_id
            else resolve_managed_instance(model)
        )
    except Exception as exc:  # noqa: BLE001 - 草稿/多实例均不能绕过
        raise ManagedBridgeError("managed_instance_invalid", str(exc)) from exc
    if managed is None:
        raise ManagedBridgeError(
            "not_managed_model", f"模型 {model} 不是受管视频模型"
        )

    runtime = dispatch_runtime.service.runtime()
    if not runtime.dispatch_enabled:
        raise ManagedBridgeError(
            "dispatch_disabled", "资源池调度已由运维停用"
        )
    instance_id = str(managed.get("instance_id") or instance_id or "")
    selected_profile = str(profile_id or "") or _profile_for_instance(
        runtime, instance_id, mode
    )
    profile = runtime.profiles.get(str(selected_profile or ""))
    if (
        profile is None
        or not profile.enabled
        or instance_id not in profile.members
        or mode not in profile.contracts
    ):
        reason = (
            "该池未声明首尾帧契约"
            if mode == "start_end_frame"
            else f"池 {selected_profile or '-'} 不包含实例 {instance_id} 或不支持 {mode}"
        )
        raise ManagedBridgeError("pool_incompatible", reason)
    resolution_obj = dispatch_runtime.service.resolve_execution_pool(
        mode=mode,
        explicit_profile_id=selected_profile,
        parameters={
            "duration": duration,
            "ratio": video_ratio,
            "resolution": resolution,
            "fps": fps,
            "short_edge": short_edge,
        },
        runtime=runtime,
    )
    if resolution_obj.error:
        raise ManagedBridgeError(
            resolution_obj.error,
            "输入参数不合法" if resolution_obj.error == "parameter_invalid" else "所选资源池不可用或与新执行不兼容",
            issues=list(getattr(resolution_obj, "issues", ()) or ()),
        )

    trusted_source = str(source_id or session_id)

    def canonical(value):
        return canonical_dispatch_media(
            value, owner_login=owner, source_kind=source_kind,
            source_id=trusted_source, execution_id=execution_id,
        )

    os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
    item = BatchVideoItem(
        item_id=str(item_id or "video"),
        prompt=prompt,
        save_path=save_path,
        image_path=image_path,
        last_image_path=last_image_path,
        reference_image_paths=reference_image_paths,
        reference_video_paths=reference_video_paths,
        duration=max(1, int(duration)),
        video_ratio=video_ratio,
        resolution=resolution,
        fps=fps,
        short_edge=short_edge,
        audio_reference_url=audio_reference_url,
        canonical_image_path=canonical(canonical_image_path or image_path),
        canonical_last_image_path=canonical(canonical_last_image_path or last_image_path),
        canonical_reference_image_paths=[canonical(value) for value in (
            canonical_reference_image_paths if canonical_reference_image_paths is not None else reference_image_paths or []
        )] or None,
        canonical_reference_video_paths=[canonical(value) for value in (
            canonical_reference_video_paths if canonical_reference_video_paths is not None else reference_video_paths or []
        )] or None,
        canonical_audio_reference_url=canonical(canonical_audio_reference_url or audio_reference_url),
    )
    batch_id = f"{execution_id}-{uuid.uuid4().hex[:8]}"
    try:
        handle = dispatch_runtime.generation.submit(
            owner=owner_key(owner),
            session_id=session_id,
            execution_id=execution_id,
            batch_id=batch_id,
            contract=resolution_obj.contract,
            members=[instance_id] if dispatch_mode == "manual" else list(resolution_obj.members),
            items=[item],
            enable_concurrency=False,
            max_concurrency_per_execution=1,
            queue_timeout_seconds=runtime.queue_timeout_seconds,
            max_queued_jobs=runtime.max_queued_jobs,
            owner_login=owner,
            source_kind=source_kind,
            source_id=trusted_source,
            request_key=request_key or execution_id,
            dispatch_mode=dispatch_mode,
            publish_policy=publish_policy,
            source_metadata=source_metadata,
        )
    except DispatchConflict as exc:
        raise ManagedBridgeError("submission_conflict", str(exc)) from exc
    except DispatchUnavailable as exc:
        raise ManagedBridgeError(
            str(getattr(exc, "error_code", "dispatch_unavailable")), str(exc)
        ) from exc
    job_id = str(handle.job_ids.get(item.item_id, "") or "")
    if job_id and on_job_created is not None:
        try:
            on_job_created(job_id)
        except Exception:  # noqa: BLE001 - 观测回调不得影响派发
            pass
    return {
        "handle": handle,
        "job_id": job_id,
        "profile_id": resolution_obj.contract.profile_id,
        "execution_id": str(getattr(handle, "execution_id", "") or execution_id),
        "source_id": str(getattr(handle, "source_id", "") or trusted_source),
        "save_path": save_path,
    }


def managed_video_sync(**kwargs) -> Dict[str, Any]:
    """兼容同步调用：内部先异步受理，再订阅持久作业结果。"""
    wait_timeout = kwargs.pop("wait_timeout", None)
    cancel_check = kwargs.pop("cancel_check", None)
    submission = managed_video_submit(**kwargs)
    dispatch_runtime = get_dispatch_runtime()
    runtime = dispatch_runtime.service.runtime()
    timeout = wait_timeout
    if timeout is None:
        timeout = (
            float(runtime.queue_timeout_seconds)
            + float(getattr(Config, "TIMEOUT_VIDEO", 10800) or 10800)
            + 600.0
        )
    wait_kwargs = {"timeout": timeout}
    if cancel_check is not None:
        wait_kwargs["cancel_check"] = cancel_check
    results = dispatch_runtime.generation.wait(submission["handle"], **wait_kwargs)
    item_id = next(iter(submission["handle"].job_ids))
    result = results.get(item_id) or {}
    if result.get("state") != "succeeded":
        error = result.get("error") or {}
        raise ManagedBridgeError(
            str(error.get("error_code") or "video_dispatch_failed"),
            str(error.get("reason") or error.get("error") or "受管视频生成失败"),
        )
    return {
        "save_path": result.get("save_path") or submission["save_path"],
        "job_id": submission["job_id"],
        "profile_id": submission["profile_id"],
        "execution_id": submission["execution_id"],
        "source_id": submission["source_id"],
    }


__all__ = [
    "ManagedBridgeError",
    "is_managed_video_model",
    "managed_video_submit",
    "managed_video_sync",
]
