"""4.9：派发时把 canonical 媒体物化为 job 私有运行副本，并在成功后调用发布器。"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
from typing import Any, Dict, Mapping

from config import settings
from core import media_refs
from core.artifact_publisher import execution_work_root
from core.identity import owner_key
from core.reference_values import build_media_reference
from core.workflow_store import ExecutionPublisher
from core.video_generation_service import SOURCE_DOMAINS

logger = logging.getLogger(__name__)


def canonical_dispatch_media(
    value: Any, *, owner_login: str, source_kind: str, source_id: str, execution_id: str
) -> str | None:
    """保留已校验规范值；执行内自产文件钉住为当前用户的不可变临时输入。"""
    if value is None or not str(value).strip():
        return None
    user = {"login": owner_login}
    public = str(getattr(value, "public_path", "") or "")
    if public:
        return str(media_refs.canonicalize(public, user))
    raw = str(value)
    domain = SOURCE_DOMAINS.get(source_kind)
    if not domain:
        raise ValueError("不支持的受管输入来源")
    expected = os.path.realpath(execution_work_root(owner_key(owner_login), domain, source_id, execution_id))
    real = os.path.realpath(raw)
    if os.path.isabs(raw) and real.startswith(expected + os.sep):
        if not os.path.isfile(real):
            raise RuntimeError("执行自产输入文件不存在")
        digest = sha256_file(real)
        suffix = os.path.splitext(real)[1].lower() or ".bin"
        relative = os.path.join("users", owner_key(owner_login), "dispatch", execution_id, digest + suffix)
        target = os.path.join(settings.TEMP_DIR, relative)
        _publish_content_addressed(real, target, digest)
        return relative.replace(os.sep, "/")
    return str(media_refs.canonicalize(raw, user))


def sha256_stream(stream) -> str:
    """Python 3.9 兼容的分块 SHA-256；不依赖 hashlib.file_digest。"""
    digest = hashlib.sha256()
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: str) -> str:
    with open(path, "rb") as stream:
        return sha256_stream(stream)


def _file_digest(path: str) -> str:
    return sha256_file(path)


def _publish_content_addressed(source: str, target: str, expected_digest: str) -> None:
    """原子发布内容寻址文件；复用前校验摘要，失败副本不覆盖最终路径。"""
    if os.path.isfile(target):
        try:
            if _file_digest(target) == expected_digest:
                return
        except OSError:
            pass
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".dispatch-media-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as output, open(source, "rb") as input_stream:
            shutil.copyfileobj(input_stream, output)
            output.flush()
            os.fsync(output.fileno())
        shutil.copystat(source, temporary)
        if _file_digest(temporary) != expected_digest:
            raise RuntimeError("内容寻址媒体复制期间源文件发生变化")
        os.replace(temporary, target)
        if hasattr(os, "O_DIRECTORY"):
            directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _copy_to_job_dir(source: str, target: str) -> str:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy2(source, target)
    return target


def _materialize_scalar(
    value: Any,
    user: Dict[str, Any],
    target: str,
    *,
    fallback_reference: Any = None,
) -> Any:
    ref = media_refs.materialize(str(value), user)
    if media_refs.is_remote(str(ref)):
        return str(ref)
    local = str(getattr(ref, "local_path", "") or ref)
    if not local or not os.path.isfile(local):
        raise RuntimeError(f"canonical 媒体不可物化: {value}")
    copied = _copy_to_job_dir(local, target)
    # 受管对象（MinIO）的预签名工厂必须随值带到适配器；否则 worker 只看到
    # job 私有目录的 file:// 路径，跨机推理服务无法读取（迁移环境 500）。
    reference = getattr(fallback_reference, "reference", None)
    if reference is None:
        try:
            reference = build_media_reference(str(value), user)
        except Exception:  # noqa: BLE001 - 本地/用户上传件仍可走 file 兼容
            logger.warning("dispatch media reference unavailable: %s", value, exc_info=True)
            reference = None
    resolved = media_refs.ResolvedMedia(
        copied, public_path=str(value), local_path=copied
    )
    if reference is not None:
        resolved.reference = reference
    return resolved


def prepare_dispatch_job(job: Mapping[str, Any], attempt: Mapping[str, Any]) -> Dict[str, Any]:
    """返回仅用于本次提交的 job 副本；原快照仍保存 canonical/运行副本，不写预签名。"""
    snapshot = dict(job.get("snapshot_json") or {})
    canonical = snapshot.get("canonical_media")
    if not isinstance(canonical, dict):
        return dict(job)
    owner_login = str(snapshot.get("owner_login") or "")
    if not owner_login:
        raise RuntimeError("派发快照缺少 owner_login，不能物化 canonical 媒体")
    owner = owner_key(owner_login)
    if str(job.get("owner") or "") != owner:
        raise PermissionError("受管输入 owner_key 与可信登录身份不一致")
    domain = SOURCE_DOMAINS.get(str(job.get("source_kind") or ""))
    if not domain:
        raise ValueError("受管输入来源非法")
    request = dict(snapshot.get("request") or {})
    source_id = str(job.get("source_id") or "")
    execution_id = str(job.get("execution_id") or "")
    if not source_id or not execution_id:
        raise RuntimeError("派发快照缺少 session/execution 归属")
    job_id = str(job.get("job_id") or "")
    input_root = os.path.join(
        execution_work_root(owner, domain, source_id, execution_id),
        "inputs",
        job_id,
    )
    if os.path.isdir(input_root):
        shutil.rmtree(input_root)
    os.makedirs(input_root, exist_ok=True)
    user = {"login": owner_login}

    for field in ("image_path", "last_image_path"):
        value = canonical.get(field)
        if value:
            value = canonical_dispatch_media(
                value, owner_login=owner_login, source_kind=str(job["source_kind"]),
                source_id=source_id, execution_id=execution_id,
            )
            ext = os.path.splitext(str(value))[1] or ".bin"
            request[field] = _materialize_scalar(
                value,
                user,
                os.path.join(input_root, f"{field}{ext}"),
                fallback_reference=request.get(field),
            )
    for field, prefix in (
        ("reference_image_paths", "reference_image"),
        ("reference_video_paths", "reference_video"),
    ):
        references = canonical.get(field) or []
        if not references:
            continue
        materialized = []
        for index, value in enumerate(references):
            value = canonical_dispatch_media(
                value, owner_login=owner_login, source_kind=str(job["source_kind"]),
                source_id=source_id, execution_id=execution_id,
            )
            ext = os.path.splitext(str(value))[1] or ".bin"
            existing = request.get(field) or []
            materialized.append(
                _materialize_scalar(
                    value, user, os.path.join(input_root, f"{prefix}_{index}{ext}"),
                    fallback_reference=existing[index] if index < len(existing) else None,
                )
            )
        request[field] = materialized

    audio = canonical.get("audio_reference_url")
    if audio:
        ref = build_media_reference(audio, user)
        candidates = [item for item in ref.candidates() if item.startswith("http")]
        if candidates:
            request["audio_reference_url"] = candidates[0]
        else:
            request["audio_reference_url"] = _materialize_scalar(
                audio, user, os.path.join(input_root, "audio_reference.bin")
            )

    snapshot["request"] = request
    return {**job, "snapshot_json": snapshot}


def publish_dispatch_result(
    job: Mapping[str, Any], attempt: Mapping[str, Any], result: Any
) -> Dict[str, Any] | None:
    """下载成功后通过既有 ExecutionPublisher 上传；不提交 DB，阶段提交仍由工作流完成。"""
    snapshot = dict(job.get("snapshot_json") or {})
    if str(job.get("source_kind") or "") == "sandbox":
        if snapshot.get("publish_policy") != "sandbox_record":
            return None
        from core.sandbox_video_dispatch import finalize_sandbox_video

        return finalize_sandbox_video(job, attempt, result)
    if str(job.get("source_kind") or "") != "workflow":
        return None
    if not snapshot.get("publish_result"):
        return None
    owner_login = str(snapshot.get("owner_login") or "")
    session_id = str(job.get("source_id") or "")
    execution_id = str(job.get("execution_id") or "")
    save_path = str((result or {}).get("save_path") or "")
    if not owner_login or not session_id or not execution_id or not save_path:
        raise RuntimeError("发布器缺少 owner/session/execution 或输出路径")
    publisher = ExecutionPublisher(
        owner=owner_login,
        session_id=session_id,
        stage="video_generation",
        execution_id=execution_id,
        attempt_id=str(attempt.get("attempt_id") or ""),
        boot_id=str(
            (attempt.get("completion_json") or {}).get("postprocess_boot_id")
            or getattr(settings, "BOOT_ID", "")
            or ""
        ),
    )
    _, published = publisher.publish(
        {
            "video_generation": {
                "clips": [{"selected": save_path, "versions": [save_path]}]
            }
        },
        set(),
    )
    return published


__all__ = ["canonical_dispatch_media", "prepare_dispatch_job", "publish_dispatch_result", "sha256_file", "sha256_stream"]
