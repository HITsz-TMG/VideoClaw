"""受管 sandbox 视频的持久收尾：发布、原子记录提交、恢复核对与工作根清理。"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Mapping, Optional

from config import settings
from core.resource_publisher import ResourcePublisher
from core.sandbox_records import publish_sandbox_record, record_view
from core.object_operations import register_resource_delete
from db.repositories.resource_commits import delete_sandbox_cascade
from db.repositories.sandbox import SandboxRepo

logger = logging.getLogger(__name__)
SANDBOX_STAGE = "sandbox"


def _publisher(job: Mapping[str, Any], attempt: Mapping[str, Any]) -> ResourcePublisher:
    snapshot = dict(job.get("snapshot_json") or {})
    owner_login = str(snapshot.get("owner_login") or "")
    source_id = str(job.get("source_id") or "")
    execution_id = str(job.get("execution_id") or "")
    if not owner_login or not source_id or source_id != execution_id:
        raise RuntimeError("sandbox 视频收尾缺少可信 owner/record/execution 归属")
    completion = attempt.get("completion_json") or {}
    publication_boot = str(
        completion.get("postprocess_boot_id") or getattr(settings, "BOOT_ID", "") or ""
    )
    return ResourcePublisher(
        owner=owner_login,
        domain="sandbox",
        resource_id=source_id,
        stage=SANDBOX_STAGE,
        attempt_id=str(attempt.get("attempt_id") or ""),
        boot_id=publication_boot,
    )


def _metadata(job: Mapping[str, Any]) -> Dict[str, Any]:
    snapshot = dict(job.get("snapshot_json") or {})
    metadata = snapshot.get("source_metadata")
    return dict(metadata) if isinstance(metadata, Mapping) else {}


def _existing(job: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    snapshot = dict(job.get("snapshot_json") or {})
    row = SandboxRepo().get(str(job.get("source_id") or ""))
    if row is None:
        return None
    if str(row.get("owner") or "") != str(snapshot.get("owner_login") or ""):
        raise RuntimeError("sandbox 记录归属与作业 owner 不一致")
    if str(row.get("tool") or "") != "video":
        raise RuntimeError("sandbox record_id 已被其他工具占用")
    metadata = _metadata(job)
    if metadata and (
        str(row.get("model") or "") != str(metadata.get("model") or "")
        or dict(row.get("input_json") or {}) != dict(metadata.get("input") or {})
    ):
        raise RuntimeError("sandbox 记录与作业输入不一致")
    return row


def finalize_sandbox_video(
    job: Mapping[str, Any], attempt: Mapping[str, Any], result: Any
) -> Dict[str, Any]:
    """下载成功后发布并提交一次；记录已存在时直接返回既有归属。"""
    snapshot = dict(job.get("snapshot_json") or {})
    if str(job.get("source_kind") or "") != "sandbox":
        raise RuntimeError("非 sandbox 作业不能调用 sandbox 收尾器")
    if snapshot.get("publish_policy") != "sandbox_record":
        raise RuntimeError("sandbox 作业未声明 record 发布责任")
    existing = _existing(job)
    if existing is not None:
        return {"record_id": existing["record_id"], "video_path": (existing.get("output_json") or {}).get("video_path", "")}
    metadata = _metadata(job)
    save_path = str((result or {}).get("save_path") or "")
    if not save_path or not os.path.isfile(save_path):
        raise RuntimeError("sandbox 视频下载结果缺失")
    publisher = _publisher(job, attempt)
    record, _mapping = publish_sandbox_record(
        publisher,
        tool="video",
        model=str(metadata.get("model") or ""),
        input_data=dict(metadata.get("input") or {}),
        output_data={"video": result, "video_path": save_path},
        media=[(save_path, "video")],
    )
    if not publisher.cleanup_root():
        logger.warning("sandbox video execution root cleanup deferred: %s", record["id"])
    return {"record_id": record["id"], "video_path": record["output"].get("video_path", "")}


def recover_sandbox_publication(
    job: Mapping[str, Any], attempt: Mapping[str, Any], receipt: Mapping[str, Any]
) -> Optional[Dict[str, Any]]:
    """崩溃后仅用已提交记录证明恢复，不重新上传或另造 record。"""
    if str(job.get("source_kind") or "") != "sandbox":
        return None
    existing = _existing(job)
    if existing is None:
        return None
    output = existing.get("output_json") or {}
    return {"record_id": existing["record_id"], "video_path": output.get("video_path", "")}


def discard_sandbox_video(job: Mapping[str, Any], *, force: bool = False) -> bool:
    """取消/失败时补偿已提交 record；force 用于管理员放弃记录已缺失的残留。"""
    snapshot = dict(job.get("snapshot_json") or {})
    if str(job.get("source_kind") or "") != "sandbox":
        raise RuntimeError("非 sandbox 作业不能调用 sandbox 补偿器")
    if snapshot.get("publish_policy") != "sandbox_record":
        raise RuntimeError("sandbox 作业未声明 record 发布责任")
    if _existing(job) is None and not force:
        return False
    owner_login = str(snapshot.get("owner_login") or "")
    source_id = str(job.get("source_id") or "")
    execution_id = str(job.get("execution_id") or "")
    if not owner_login or not source_id or source_id != execution_id:
        raise RuntimeError("sandbox 视频补偿缺少可信 owner/record/execution 归属")

    def register(cur):
        return register_resource_delete(
            cur, owner=owner_login, domain="sandbox", resource_id=source_id,
            reason="dispatch_discarded",
        )

    return delete_sandbox_cascade(source_id, owner_login, register)


def cleanup_terminal_sandbox_jobs(limit: int = 100) -> int:
    from db.repositories.video_dispatch import VideoDispatchRepo

    cleaned = 0
    for job in VideoDispatchRepo().list_terminal_jobs_by_source_kind("sandbox", limit=limit):
        cleanup_sandbox_video(str(job["job_id"]))
        cleaned += 1
    return cleaned


def cleanup_sandbox_video(job_id: str) -> None:
    """终态且无需人工核对时清理执行根；needs_review 保留现场。"""
    from db.repositories.video_dispatch import VideoDispatchRepo

    repo = VideoDispatchRepo()
    job = repo.get_job(str(job_id))
    if job is None or str(job.get("source_kind") or "") != "sandbox":
        return
    if str(job.get("state") or "") not in ("succeeded", "failed", "cancelled"):
        return
    attempt = repo.latest_attempt(str(job_id))
    if attempt is not None:
        if str(attempt.get("postprocess_state") or "") in (
            "download_pending", "publish_pending", "needs_review", "abandoning",
        ):
            return
        if str(attempt.get("submission_state") or "") != "terminal" and str(attempt.get("postprocess_state") or "") == "none":
            return
    snapshot = dict(job.get("snapshot_json") or {})
    owner_login = str(snapshot.get("owner_login") or "")
    source_id = str(job.get("source_id") or "")
    if not owner_login or not source_id:
        return
    publisher = ResourcePublisher(
        owner=owner_login,
        domain="sandbox",
        resource_id=source_id,
        stage=SANDBOX_STAGE,
        boot_id=str(getattr(settings, "BOOT_ID", "") or ""),
    )
    publisher.cleanup_root()


__all__ = [
    "cleanup_sandbox_video",
    "cleanup_terminal_sandbox_jobs",
    "discard_sandbox_video",
    "finalize_sandbox_video",
    "recover_sandbox_publication",
    "record_view",
]
