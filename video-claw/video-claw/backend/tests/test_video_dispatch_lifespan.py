"""4.11：应用 lifespan 启动/停止受管调度运行时。"""
from __future__ import annotations

import logging

import pytest
from config import settings
from fastapi.testclient import TestClient

from api.app import app
from api.dependencies import workflow_engine
from core.object_operations import current_boot_id
from core.resource_publisher import ResourcePublisher
from core.video_dispatch_runtime import get_dispatch_runtime
from core.workflow_store import ExecutionPublisher
from db.repositories.video_dispatch import VideoDispatchRepo


def test_lifespan_starts_and_stops_dispatch_runtime():
    for _ in range(2):
        with TestClient(app) as client:
            runtime = get_dispatch_runtime()
            assert runtime is not None
            assert runtime._thread is not None and runtime._thread.is_alive()
            assert runtime.service._boot_id == settings.BOOT_ID
            assert workflow_engine._boot_id == settings.BOOT_ID == current_boot_id()
            from api.routers import video_resources

            assert video_resources._qualification_test_runner is not None
            assert client.get("/api/health").status_code == 200
        assert get_dispatch_runtime() is None
        assert runtime._thread is None


def test_publishers_default_to_the_single_process_boot_id():
    resource = ResourcePublisher(
        owner="alice", domain="sandbox", resource_id="record-boot", stage="sandbox",
    )
    execution = ExecutionPublisher(
        owner="alice", session_id="session-boot", stage="character_design",
        execution_id="execution-boot",
    )
    assert resource.boot_id == execution.boot_id == settings.BOOT_ID == current_boot_id()


@pytest.mark.parametrize("enabled", [True, False])
def test_lifespan_recovers_queued_jobs_before_start(monkeypatch, enabled):
    monkeypatch.setattr(settings, "VIDEO_DISPATCH_ENABLED", enabled)
    repo = VideoDispatchRepo()
    batch = "startup-recovery"
    repo.enqueue_batch(
        owner="u1",
        batch_id=batch,
        jobs=[
            {
                "request_key": batch,
                "item_id": "seg-1",
                "source_kind": "workflow",
                "execution_id": "exec-startup",
                "dispatch_mode": "auto",
                "profile_id": "p1",
                "profile_revision": 1,
                "snapshot_json": {
                    "members": ["i1"],
                    "request": {"prompt": "p"},
                },
            }
        ],
        queue_timeout_seconds=3600,
        max_queued_jobs=10,
    )
    job_id = repo.list_queued()[0]["job_id"]

    with TestClient(app):
        runtime = get_dispatch_runtime()
        assert runtime is not None
        assert runtime.service.runtime().dispatch_enabled is enabled
        job = repo.get_job(job_id)
        assert job is not None
        assert job["state"] == "failed"
        assert (job.get("error_json") or {}).get("error_code") == ("interrupted" if enabled else "dispatch_disabled")


def test_logging_listener_survives_second_lifespan(capsys):
    # lifespan 启动会重建 logging handler，caplog 的 handler 会被清掉，因此这里用 capsys 看真实 stdout。
    with TestClient(app):
        pass
    with TestClient(app):
        logging.getLogger("vc.lifecycle").info("second-lifespan-marker")
    assert "second-lifespan-marker" in capsys.readouterr().out
