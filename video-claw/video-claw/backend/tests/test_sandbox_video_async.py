"""M5 A5-01/A5-02：sandbox 受管异步受理、幂等、owner 可见性与持久收尾。"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from config import Config, settings
from core import artifact_publisher, media_refs, object_operations
from core.artifact_publisher import execution_work_root
from core.identity import owner_key
from core.resource_publisher import ResourcePublisher
from core.sandbox_video_dispatch import (
    cleanup_sandbox_video,
    recover_sandbox_publication,
)
from core.video_dispatch_media import prepare_dispatch_job, publish_dispatch_result
from core.video_dispatch_runtime import set_dispatch_runtime
from core.video_dispatch_service import (
    DispatchCrashInjected,
    DispatchService,
    DispatchReport,
    DispatchUnavailable,
    PostprocessReviewError,
)
from core.video_managed_bridge import ManagedBridgeError
from core.video_dispatch_transport import build_custom_video_transport
from core.video_generation_service import VideoGenerationService
from core.video_pool_config import compute_revision
from core.video_qualification import build_qualification_evidence
from db import database
from db.repositories import FileRepo, SandboxRepo
from db.repositories.operations import ObjectOperationRepo
from db.repositories.video_dispatch import VideoDispatchRepo
from storage import get_storage

BOOT = "sandbox-async-test"
OWNER = "alice"


@pytest.fixture
def managed_runtime(tmp_path, monkeypatch):
    executions = tmp_path / "executions"
    temp = tmp_path / "temp"
    refs = tmp_path / "refs"
    temp.mkdir()
    refs.mkdir()
    monkeypatch.setattr(artifact_publisher, "work_roots_base", lambda: str(executions))
    monkeypatch.setattr(object_operations, "work_roots_base", lambda: str(executions))
    monkeypatch.setattr(settings, "TEMP_DIR", str(temp))
    monkeypatch.setattr(media_refs, "_REFS_ROOT", refs)

    contract = {
        "task": "fl2va", "resolutions": ["720P"], "short_edge": 720,
        "ratios": ["16:9"], "duration": {"min": 1, "max": 10}, "fps": [24],
    }
    data = {
        "video_dispatch": {
            "default_mode": "auto", "default_profiles": {}, "queue_timeout_seconds": 60,
            "max_queued_jobs": 10, "max_running_jobs": 1,
        },
        "video_profiles": [{
            "id": "p1", "name": "fixture", "revision": 1, "enabled": True,
            "model_family": "fixture", "artifact_revision": "v1",
            "prompt_contract_revision": "v1", "sampling_contract_revision": "v1",
            "instances": ["i1"], "contracts": {"first_frame": contract},
        }],
        "video_instances": [{
            "instance_id": "i1", "model_id": "fixture-video", "resource_key": "fixture-gpu",
            "enabled": True, "access_mode": "exclusive", "driver": "vllm_omni",
            "probe": {"kind": "vllm_omni", "jobs_url": "http://127.0.0.1:9876/jobs", "metrics_url": "", "labels": {}},
        }],
    }
    pool = tmp_path / "profiles.yaml"
    pool.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr(Config, "VIDEO_PROFILES_FILE", str(pool))
    monkeypatch.setattr(Config, "VIDEO_DISPATCH_ENABLED", True)
    monkeypatch.setattr(Config, "CONFIG", {
        "api_providers": {"fixture": {"protocol": "vllm-omni", "base_url": "http://127.0.0.1:9876", "api_key": ""}},
        "custom_models": [{
            "id": "fixture-video", "provider": "fixture", "model": "fixture-model", "types": ["video"],
            "capabilities": {"tasks": ["fl2va"], "duration": {"min": 1, "max": 10},
                             "ratios": ["16:9"], "resolutions": ["720P"], "fps": [24], "short_edge": 720},
        }],
    })
    image_dir = temp / "users" / owner_key(OWNER)
    image_dir.mkdir(parents=True, exist_ok=True)
    (image_dir / "input.png").write_bytes(b"fixture-image")
    image_value = f"users/{owner_key(OWNER)}/input.png"

    repo = VideoDispatchRepo()
    revision = compute_revision(data)
    evidence = build_qualification_evidence(
        instance_id="i1", resource_key="fixture-gpu", config_revision=revision,
        boot_id=BOOT, checked_by="admin", checks={"probe": True}, confirmed=True,
        checked_at=time.time(),
    )
    repo.save_qualification(instance_id="i1", resource_key="fixture-gpu", evidence=evidence.to_dict())

    calls = []

    def http(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"id": "remote-one", "status": "queued"})
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=b"sandbox-async-video", headers={"content-type": "video/mp4"})
        return httpx.Response(200, json={"id": "remote-one", "status": "completed"})

    monkeypatch.setattr("models.custom_video.make_http_client", lambda **kwargs: httpx.Client(
        transport=httpx.MockTransport(http), base_url=kwargs["base_url"],
    ))

    def service(crash_hook=None):
        return DispatchService(
            pool_loader=lambda: (data, revision), repo=repo, boot_id=BOOT,
            blocked_models_provider=lambda _data: set(), job_input_preparer=prepare_dispatch_job,
            result_publisher=publish_dispatch_result, publication_recoverer=recover_sandbox_publication,
            job_cleanup=cleanup_sandbox_video, crash_hook=crash_hook,
        )

    runtime = SimpleNamespace(
        service=service(), generation=VideoGenerationService(service()),
        transport_factory=build_custom_video_transport,
    )
    runtime.generation = VideoGenerationService(runtime.service)
    set_dispatch_runtime(runtime)
    yield SimpleNamespace(runtime=runtime, service=service, repo=repo, calls=calls, executions=executions, image=image_value)
    set_dispatch_runtime(None)


def _headers(login: str = OWNER) -> dict:
    return {"X-User-Login-Name": login}


def _body(submission: str, prompt: str = "p", image: str = "") -> dict:
    return {
        "model": "", "prompt": prompt, "video_dispatch_mode": "auto",
        "async_job": True, "client_submission_id": submission,
        "duration": 5, "ratio": "16:9", "resolution": "720P",
        "image": image,
    }


@pytest.mark.parametrize("value", [24.5, True, "abc"])
def test_sandbox_rejects_invalid_integer_parameters(client, value):
    payload = _body(f"sub-invalid-int-{value}", image="")
    payload["fps"] = value
    response = client.post("/api/sandbox/video", headers=_headers(), json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "parameter_invalid"
    assert response.json()["issues"][0]["field"] == "fps"


@pytest.mark.parametrize("digits", [4301, 5000])
def test_sandbox_rejects_overlong_integer_strings(client, digits):
    payload = _body(f"sub-long-int-{digits}", image="")
    payload["fps"] = "9" * digits
    response = client.post("/api/sandbox/video", headers=_headers(), json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "parameter_invalid"
    assert response.json()["issues"][0]["field"] == "fps"


def test_sandbox_accepts_integer_strings(managed_runtime, client):
    env = managed_runtime
    payload = _body("sub-int-strings", image=env.image)
    payload.update({"duration": "5", "fps": "24", "short_edge": "720"})
    response = client.post("/api/sandbox/video", headers=_headers(), json=payload)
    assert response.status_code == 202, response.text
    job = env.repo.get_job(response.json()["job_id"])
    assert job["snapshot_json"]["request"]["fps"] == 24
    assert job["snapshot_json"]["request"]["short_edge"] == 720


def test_sandbox_pool_resolution_preserves_issues(managed_runtime, client):
    env = managed_runtime
    payload = _body("sub-pool-issues", image=env.image)
    payload["fps"] = 25
    response = client.post("/api/sandbox/video", headers=_headers(), json=payload)
    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "pool_incompatible"
    assert any(item["field"] == "video_fps" and item["code"] == "fps_incompatible"
               for item in response.json()["issues"])


@pytest.mark.parametrize("exc,status,code", [
    (DispatchUnavailable("bad config", error_code="pool_configuration_error"), 400, "pool_configuration_error"),
    (DispatchUnavailable("db down", error_code="dispatch_unavailable"), 500, "dispatch_unavailable"),
    (RuntimeError("boom"), 500, "dispatch_unavailable"),
])
def test_sandbox_pool_resolution_exception_codes(managed_runtime, client, monkeypatch, exc, status, code):
    env = managed_runtime

    def fail(**_kwargs):
        raise exc

    monkeypatch.setattr(env.runtime.service, "resolve_execution_pool", fail)
    response = client.post("/api/sandbox/video", headers=_headers(),
                           json=_body(f"sub-pool-error-{code}", image=env.image))
    assert response.status_code == status, response.text
    assert response.json()["error_code"] == code


def test_async_submission_idempotency_owner_query_cancel_and_completion(managed_runtime, client):
    env = managed_runtime
    first = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-1", image=env.image))
    assert first.status_code == 202, first.text
    payload = first.json()
    job_id = payload["job_id"]
    record_id = payload["record_id"]
    assert payload["async_job"] is True and payload["dispatch"]["state"] == "queued"
    assert SandboxRepo().get(record_id) is None
    root = Path(execution_work_root(owner_key(OWNER), "sandbox", record_id, record_id))
    assert root.is_dir()

    duplicate = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-1", image=env.image))
    assert duplicate.status_code == 202
    assert duplicate.json()["job_id"] == job_id
    assert duplicate.json()["record_id"] == record_id
    conflict = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-1", "different", env.image))
    assert conflict.status_code == 409
    assert conflict.json()["error_code"] == "submission_conflict"
    assert env.repo.count_queued() == 1

    visible = client.get(f"/api/video/jobs/{job_id}", headers=_headers())
    assert visible.status_code == 200
    assert visible.json()["record_id"] == record_id
    assert client.get(f"/api/video/jobs/{job_id}", headers=_headers("bob")).status_code == 404
    tasks = client.get("/api/sandbox/tasks", headers=_headers()).json()["tasks"]
    assert any(item.get("job_id") == job_id and item.get("record_id") == record_id for item in tasks)
    assert not any(item.get("job_id") == job_id for item in client.get("/api/sandbox/tasks", headers=_headers("bob")).json()["tasks"])

    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    report = env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert report.completed == 1, report.events
    assert sum(method == "POST" for method, _path in env.calls) == 1
    job = env.repo.get_job(job_id)
    assert job["state"] == "succeeded"
    record = SandboxRepo().get(record_id)
    assert record is not None and record["owner"] == OWNER
    detail = client.get(f"/api/sandbox/history/{record_id}", headers=_headers())
    assert detail.status_code == 200 and detail.json()["record"]["id"] == record_id
    video_path = record["output_json"]["video_path"]
    assert video_path.startswith("/code/result/_media/")
    assert FileRepo().get_by_public_path(video_path)["record_id"] == record_id
    assert not root.exists()

    completed_duplicate = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-1", image=env.image))
    assert completed_duplicate.status_code == 202
    assert completed_duplicate.json()["job_id"] == job_id
    assert completed_duplicate.json()["dispatch"]["state"] == "succeeded"
    deleted = client.delete(f"/api/sandbox/history/{record_id}", headers=_headers())
    assert deleted.status_code == 200
    assert SandboxRepo().get(record_id) is None
    with database.get_pool().connection() as conn:
        assert conn.execute(
            "SELECT 1 FROM object_operations WHERE resource_id = %s AND state = 'delete_pending'",
            (record_id,),
        ).fetchone()

    second = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-cancel", image=env.image))
    second_job = second.json()["job_id"]
    second_record = second.json()["record_id"]
    cancelled = client.post(f"/api/video/jobs/{second_job}/cancel", headers=_headers())
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "cancelled"
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    assert SandboxRepo().get(second_record) is None
    assert not Path(execution_work_root(owner_key(OWNER), "sandbox", second_record, second_record)).exists()
    assert sum(method == "POST" for method, _path in env.calls) == 1


@pytest.mark.asyncio
async def test_sync_wait_uses_only_short_threadpool_calls(monkeypatch):
    from api.routers import sandbox as sandbox_router

    original = sandbox_router.run_in_threadpool
    durations = []

    async def tracked(function, *args, **kwargs):
        started = time.monotonic()
        try:
            return await original(function, *args, **kwargs)
        finally:
            durations.append(time.monotonic() - started)

    def queued_job(_self, _job_id):
        time.sleep(0.02)
        return {"state": "queued"}

    monkeypatch.setattr(sandbox_router, "run_in_threadpool", tracked)
    monkeypatch.setattr(sandbox_router.VideoDispatchRepo, "get_job", queued_job)
    started = time.monotonic()
    results = await asyncio.gather(*[
        sandbox_router._wait_managed_job("job", timeout=0.35) for _ in range(40)
    ], return_exceptions=True)
    elapsed = time.monotonic() - started
    assert all(isinstance(item, ManagedBridgeError) and item.error_code == "queue_timeout" for item in results)
    assert elapsed < 2.0
    assert len(durations) >= 80
    assert max(durations) < 0.15


def _assert_sandbox_record_hidden(client, record_id: str) -> None:
    history = client.get("/api/sandbox/history", headers=_headers()).json()["records"]
    assert record_id not in {row["id"] for row in history}
    detail = client.get(f"/api/sandbox/history/{record_id}", headers=_headers())
    assert detail.json() == {"success": False, "error": "记录不存在"}


def _assert_sandbox_record_compensated(record_id: str) -> None:
    assert SandboxRepo().get(record_id) is None
    with database.get_pool().connection() as conn:
        files = conn.execute(
            "SELECT file_id FROM artifact_files WHERE record_id = %s", (record_id,)
        ).fetchall()
        operations = conn.execute(
            "SELECT state FROM object_operations WHERE resource_id = %s AND reason = 'dispatch_discarded'",
            (record_id,),
        ).fetchall()
    assert files == []
    assert operations and all(row["state"] == "delete_pending" for row in operations)


def test_cancel_before_publication_never_commits_record(managed_runtime, client):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "before_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-early-cancel", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert SandboxRepo().get(record_id) is None

    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    assert env.repo.get_job(job_id)["state"] == "cancelled"
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "discarded"
    assert SandboxRepo().get(record_id) is None
    assert sum(method == "POST" for method, _path in env.calls) == 1


@pytest.mark.parametrize("terminal", ["cancelled", "failed"])
def test_terminal_after_publication_commit_compensates_record_and_objects(managed_runtime, client, terminal):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-post-cancel", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert SandboxRepo().get(record_id) is not None

    if terminal == "cancelled":
        env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)
    else:
        env.repo.set_job_state(job_id=job_id, state="failed", expected_states=("downloading",))
    _assert_sandbox_record_hidden(client, record_id)
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    assert env.repo.get_job(job_id)["state"] == terminal
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "discarded"
    _assert_sandbox_record_compensated(record_id)
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_cancel_at_final_success_cas_compensates_record_and_objects(managed_runtime, client, monkeypatch):
    env = managed_runtime
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-cas-cancel", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    original = env.repo.update_postprocess

    def cancel_at_final(**kwargs):
        if kwargs.get("state") == "complete" and kwargs.get("job_state") == "succeeded":
            env.repo.mark_job_cancel_requested(job_id)
        return original(**kwargs)

    monkeypatch.setattr(env.repo, "update_postprocess", cancel_at_final)
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert env.repo.get_job(job_id)["state"] == "cancelled"
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "discarded"
    _assert_sandbox_record_compensated(record_id)
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_user_delete_before_final_cas_is_rejected_then_record_completes(managed_runtime, client, monkeypatch):
    env = managed_runtime
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-delete-cas", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    original = env.repo.update_postprocess

    def delete_before_final(**kwargs):
        if kwargs.get("state") == "complete" and kwargs.get("job_state") == "succeeded":
            response = client.delete(f"/api/sandbox/history/{record_id}", headers=_headers())
            assert response.status_code == 409
            assert response.json()["error_code"] == "sandbox_record_in_progress"
        return original(**kwargs)

    monkeypatch.setattr(env.repo, "update_postprocess", delete_before_final)
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert env.repo.get_job(job_id)["state"] == "succeeded"
    assert SandboxRepo().get(record_id) is not None


def test_delete_after_publication_crash_is_rejected_and_recovery_keeps_record(managed_runtime, client):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-delete-crash", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    before = SandboxRepo().get(record_id)
    response = client.delete(f"/api/sandbox/history/{record_id}", headers=_headers())
    assert response.status_code == 409
    assert SandboxRepo().get(record_id)["created_at"] == before["created_at"]

    restarted = env.service()
    restarted.postprocess_once(env.runtime.transport_factory)
    assert restarted.get_job(job_id)["state"] == "succeeded"
    assert SandboxRepo().get(record_id)["created_at"] == before["created_at"]
    assert sum(method == "POST" for method, _path in env.calls) == 1
    with database.get_pool().connection() as conn:
        operations = conn.execute(
            "SELECT operation_id FROM object_operations WHERE resource_id = %s AND reason = 'publish'",
            (record_id,),
        ).fetchall()
    assert len(operations) == 1


def test_missing_record_at_final_cas_marks_needs_review(managed_runtime, client, monkeypatch):
    from db.repositories.resource_commits import delete_sandbox_cascade

    env = managed_runtime
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-missing-cas", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    original = env.repo.update_postprocess

    def delete_before_final(**kwargs):
        if kwargs.get("state") == "complete" and kwargs.get("job_state") == "succeeded":
            delete_sandbox_cascade(
                record_id, OWNER,
                lambda cur: object_operations.register_resource_delete(
                    cur, owner=OWNER, domain="sandbox", resource_id=record_id
                ),
            )
        return original(**kwargs)

    monkeypatch.setattr(env.repo, "update_postprocess", delete_before_final)
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    report = env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert env.repo.get_job(job_id)["state"] == "failed"
    attempt = env.repo.latest_attempt(job_id)
    assert attempt["postprocess_state"] == "needs_review"
    assert attempt["completion_json"]["review_reason"] == "sandbox_record_missing"
    assert report.failed == 1
    assert SandboxRepo().get(record_id) is None


def test_compensation_cas_failure_does_not_call_external_cleanup(managed_runtime, client, monkeypatch):
    from core import sandbox_video_dispatch

    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-comp-cas", image=env.image))
    job_id = accepted.json()["job_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)

    original = env.repo.update_postprocess

    def deny_intent(**kwargs):
        if (kwargs.get("completion") or {}).get("compensation_intent"):
            return None
        return original(**kwargs)

    calls = []
    monkeypatch.setattr(env.repo, "update_postprocess", deny_intent)
    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video", lambda job: calls.append(job["job_id"]))
    report = env.runtime.service.postprocess_once(env.runtime.transport_factory)
    assert calls == []
    assert any(event["kind"] == "compensation_cas_failed" for event in report.events)


def test_compensation_intent_survives_crash_without_budget_reset(managed_runtime, client, monkeypatch):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-comp-crash", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)

    original = env.repo.update_postprocess
    crashed = False

    def crash_after_intent(**kwargs):
        nonlocal crashed
        result = original(**kwargs)
        completion = kwargs.get("completion") or {}
        if completion.get("compensation_intent") and completion.get("compensation_attempts") == 1 and not crashed:
            crashed = True
            raise KeyboardInterrupt("simulated crash during compensation")
        return result

    monkeypatch.setattr(env.repo, "update_postprocess", crash_after_intent)
    with pytest.raises(KeyboardInterrupt):
        env.runtime.service.postprocess_once(env.runtime.transport_factory)
    attempt = env.repo.latest_attempt(job_id)
    assert attempt["postprocess_state"] == "publish_pending"
    assert attempt["completion_json"]["compensation_attempts"] == 1
    assert attempt["completion_json"]["compensation_intent"] is True
    assert SandboxRepo().get(record_id) is not None

    monkeypatch.setattr(env.repo, "update_postprocess", original)
    restarted = env.service()
    restarted._boot_id = "sandbox-restarted"
    restarted.postprocess_once(env.runtime.transport_factory)
    attempt = env.repo.latest_attempt(job_id)
    assert attempt["postprocess_state"] == "discarded"
    assert attempt["completion_json"]["compensation_attempts"] == 2
    _assert_sandbox_record_compensated(record_id)


def test_compensation_failure_retries_and_hides_record_until_cleanup(managed_runtime, client, monkeypatch):
    from core import sandbox_video_dispatch

    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-comp-retry", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)

    original = sandbox_video_dispatch.discard_sandbox_video
    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video",
                        lambda job: (_ for _ in ()).throw(RuntimeError("compensation unavailable")))
    report = env.runtime.service.postprocess_once(env.runtime.transport_factory)
    attempt = env.repo.latest_attempt(job_id)
    assert attempt["postprocess_state"] == "publish_pending"
    assert attempt["completion_json"]["compensation_attempts"] == 1
    assert attempt["completion_json"]["compensation_last_error"]["code"] == "compensation_failed"
    assert attempt["next_retry_at"] is not None
    assert any(event["kind"] == "compensation_retry" for event in report.events)
    assert SandboxRepo().get(record_id) is not None
    _assert_sandbox_record_hidden(client, record_id)

    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video", original)
    env.repo.update_postprocess(
        attempt_id=attempt["attempt_id"], expected="publish_pending", state="publish_pending",
        completion=dict(attempt["completion_json"]), next_retry_at=int(time.time() * 1000),
    )
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    assert env.repo.get_job(job_id)["state"] == "cancelled"
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "discarded"
    _assert_sandbox_record_compensated(record_id)


def test_compensation_exhaustion_marks_needs_review_and_hides_record(managed_runtime, client, monkeypatch):
    from core import sandbox_video_dispatch

    env = managed_runtime
    env.runtime.service._compensation_attempts = 1

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-comp-review", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)
    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video",
                        lambda job: (_ for _ in ()).throw(RuntimeError("compensation unavailable")))

    report = env.runtime.service.postprocess_once(env.runtime.transport_factory)
    attempt = env.repo.latest_attempt(job_id)
    assert env.repo.get_job(job_id)["state"] == "cancelled"
    assert attempt["postprocess_state"] == "needs_review"
    assert attempt["completion_json"]["review_reason"] == "compensation_failed"
    assert report.failed == 1
    assert SandboxRepo().get(record_id) is not None
    _assert_sandbox_record_hidden(client, record_id)


def test_admin_abandon_cleans_committed_record_before_releasing_protection(managed_runtime, client, monkeypatch):
    from core import sandbox_video_dispatch

    env = managed_runtime
    original_discard = sandbox_video_dispatch.discard_sandbox_video

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-review-abandon", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)
    monkeypatch.setattr(
        sandbox_video_dispatch, "discard_sandbox_video",
        lambda job: (_ for _ in ()).throw(RuntimeError("compensation unavailable")),
    )
    env.runtime.service._compensation_attempts = 1
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    reviewed = env.repo.latest_attempt(job_id)
    assert reviewed["postprocess_state"] == "needs_review"
    assert SandboxRepo().get(record_id) is not None
    assert any(item["attempt_id"] == str(reviewed["attempt_id"]) for item in env.repo.list_protected_attempts())

    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video", original_discard)
    abandoned = client.post(
        f"/api/video/postprocess/reviews/{reviewed['attempt_id']}/abandon",
        headers={"X-User-Login-Name": "admin"}, json={"reason": "确认结果废弃"},
    )
    assert abandoned.status_code == 200, abandoned.text
    final = env.repo.latest_attempt(job_id)
    assert final["postprocess_state"] == "discarded"
    assert final["completion_json"]["review_audit"][-1]["result"] == "abandoned"
    assert SandboxRepo().get(record_id) is None
    with database.get_pool().connection() as conn:
        states = conn.execute(
            "SELECT state FROM object_operations WHERE resource_id = %s AND execution_id = %s",
            (record_id, record_id),
        ).fetchall()
    assert states and all(row["state"] == "done" for row in states)
    assert all(item["attempt_id"] != str(final["attempt_id"]) for item in env.repo.list_protected_attempts())
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_abandon_fencing_blocks_concurrent_retry_before_cleanup(managed_runtime, client, monkeypatch):
    from core import sandbox_video_dispatch

    env = managed_runtime
    original_discard = sandbox_video_dispatch.discard_sandbox_video

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-abandon-race", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)
    monkeypatch.setattr(
        sandbox_video_dispatch, "discard_sandbox_video",
        lambda job: (_ for _ in ()).throw(RuntimeError("compensation unavailable")),
    )
    env.runtime.service._compensation_attempts = 1
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    reviewed = env.repo.latest_attempt(job_id)
    assert reviewed["postprocess_state"] == "needs_review"

    entered = threading.Event()
    release = threading.Event()
    errors = []
    results = []

    def paused_discard(job, force=False):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test did not release abandon")
        return original_discard(job, force=force)

    def abandon():
        try:
            results.append(env.runtime.service.abandon_needs_review(
                attempt_id=str(reviewed["attempt_id"]), actor="admin", reason="放弃残留",
            ))
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video", paused_discard)
    thread = threading.Thread(target=abandon, daemon=True)
    thread.start()
    assert entered.wait(5)
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "abandoning"
    with pytest.raises(PostprocessReviewError) as exc:
        env.runtime.service.retry_needs_review(
            attempt_id=str(reviewed["attempt_id"]), actor="admin", reason="不能重试",
        )
    assert exc.value.code == "review_conflict"
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "abandoning"
    release.set()
    thread.join(5)
    assert not thread.is_alive() and errors == [] and results
    final = env.repo.latest_attempt(job_id)
    assert final["postprocess_state"] == "discarded"
    assert final["completion_json"]["review_phase"] == "done"
    assert SandboxRepo().get(record_id) is None
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_admin_retry_compensation_uses_persisted_receipt_without_new_generation(managed_runtime, client, monkeypatch):
    from core import sandbox_video_dispatch

    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-review-retry", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)

    original_discard = sandbox_video_dispatch.discard_sandbox_video
    monkeypatch.setattr(
        sandbox_video_dispatch, "discard_sandbox_video",
        lambda job: (_ for _ in ()).throw(RuntimeError("compensation unavailable")),
    )
    env.runtime.service._compensation_attempts = 1
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    reviewed = env.repo.latest_attempt(job_id)
    assert reviewed["postprocess_state"] == "needs_review"
    assert reviewed["completion_json"]["review_reason"] == "compensation_failed"
    assert SandboxRepo().get(record_id) is not None

    denied = client.post(
        f"/api/video/postprocess/reviews/{reviewed['attempt_id']}/retry",
        headers=_headers(), json={"reason": "owner cannot retry"},
    )
    assert denied.status_code == 403
    retried = client.post(
        f"/api/video/postprocess/reviews/{reviewed['attempt_id']}/retry",
        headers={"X-User-Login-Name": "admin"}, json={"reason": "补偿服务已恢复"},
    )
    assert retried.status_code == 200, retried.text
    pending = env.repo.latest_attempt(job_id)
    assert pending["postprocess_state"] == "publish_pending"
    assert pending["completion_json"]["compensation_attempts"] == 0
    assert pending["completion_json"]["review_audit"][-1]["actor"] == "admin"
    assert env.repo.get_job(job_id)["state"] == "cancelled"

    monkeypatch.setattr(sandbox_video_dispatch, "discard_sandbox_video", original_discard)
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    final = env.repo.latest_attempt(job_id)
    assert final["postprocess_state"] == "discarded"
    assert final["completion_json"]["compensation_attempts"] == 1
    assert SandboxRepo().get(record_id) is None
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_cleanup_preserves_uploaded_prepared_until_postprocess_review(managed_runtime, client, monkeypatch):
    """模拟上传成功后、sandbox record 提交前崩溃：旧 boot cleanup 不得删除唯一结果。"""
    env = managed_runtime
    original_publish = ResourcePublisher.publish

    def publish_then_crash(self, refs):
        original_publish(self, refs)
        raise KeyboardInterrupt("simulated crash after upload before record commit")

    monkeypatch.setattr(ResourcePublisher, "publish", publish_then_crash)
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-upload-crash", image=env.image))
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(KeyboardInterrupt):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)

    attempt = env.repo.latest_attempt(job_id)
    assert attempt["postprocess_state"] == "publish_pending"
    assert attempt["completion_json"]["publication_intent"] is True
    assert attempt["completion_json"]["postprocess_boot_id"] == BOOT
    assert SandboxRepo().get(record_id) is None
    with database.get_pool().connection() as conn:
        operation = conn.execute(
            "SELECT * FROM object_operations WHERE resource_id = %s AND reason = 'publish'",
            (record_id,),
        ).fetchone()
    assert operation is not None and operation["state"] == "prepared"
    assert operation["boot_id"] == BOOT
    object_key = str(operation["object_key"])
    bucket = str(operation["bucket"])
    assert get_storage().stat(object_key, bucket=bucket) is not None

    worker = object_operations.ObjectCleanupWorker(boot_id="boot-new")
    counts = worker.run_once()
    assert counts["deferred"] >= 1
    assert ObjectOperationRepo().get(str(operation["operation_id"]))["state"] == "prepared"
    assert get_storage().stat(object_key, bucket=bucket) is not None

    monkeypatch.setattr(ResourcePublisher, "publish", original_publish)
    env.repo.update_postprocess(
        attempt_id=str(attempt["attempt_id"]), expected="publish_pending", state="publish_pending",
        completion=dict(attempt["completion_json"]), next_retry_at=0,
    )
    env.runtime.service.postprocess_once(env.runtime.transport_factory)
    reviewed = env.repo.latest_attempt(job_id)
    assert reviewed["postprocess_state"] == "needs_review"
    assert reviewed["completion_json"]["review_reason"] == "publication_unknown"
    counts = worker.run_once(now=int(time.time() * 1000) + 120_000)
    assert counts["deferred"] >= 1
    assert get_storage().stat(object_key, bucket=bucket) is not None

    denied = client.get("/api/video/postprocess/reviews", headers=_headers())
    assert denied.status_code == 403
    listing = client.get("/api/video/postprocess/reviews", headers={"X-User-Login-Name": "admin"})
    assert listing.status_code == 200, listing.text
    assert any(item["attempt_id"] == str(reviewed["attempt_id"]) for item in listing.json()["items"])

    # 管理员显式放弃后，对象清理完成与 attempt 收口原子推进，配置保护才解除。
    abandoned = client.post(
        f"/api/video/postprocess/reviews/{reviewed['attempt_id']}/abandon",
        headers={"X-User-Login-Name": "admin"},
        json={"reason": "远端结果不可恢复，放弃残留"},
    )
    assert abandoned.status_code == 200, abandoned.text
    assert abandoned.json()["cleanup"]["deleted"] >= 1
    final = env.repo.latest_attempt(job_id)
    assert final["postprocess_state"] == "discarded"
    assert final["completion_json"]["review_audit"][-1]["action"] == "abandon"
    assert final["completion_json"]["review_audit"][-1]["actor"] == "admin"
    assert ObjectOperationRepo().get(str(operation["operation_id"]))["state"] == "done"
    assert get_storage().stat(object_key, bucket=bucket) is None
    assert all(item["attempt_id"] != str(final["attempt_id"]) for item in env.repo.list_protected_attempts())


def test_task_resolver_accepts_job_and_record_ids_for_active_and_terminal_states(managed_runtime, client):
    env = managed_runtime
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-task-resolver", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    for task_id in (job_id, record_id):
        response = client.get(f"/api/sandbox/tasks/{task_id}", headers=_headers())
        assert response.status_code == 200, response.text
        task = response.json()["task"]
        assert task["job_id"] == job_id and task["record_id"] == record_id
        assert task["status"] == "queued"
    assert client.get(f"/api/sandbox/tasks/{job_id}", headers=_headers("bob")).status_code == 404

    env.runtime.service.cancel_job(job_id, transport_factory=env.runtime.transport_factory)
    terminal = client.get(f"/api/sandbox/tasks/{job_id}", headers=_headers()).json()["task"]
    assert terminal["status"] == "cancelled"
    assert terminal["record_id"] == record_id


def test_review_cas_cancel_race_discards_instead_of_reporting_needs_review(managed_runtime, client, monkeypatch):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-review-cas-race", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    attempt = env.repo.latest_attempt(job_id)
    original = env.repo.update_postprocess

    def cancel_at_review(**kwargs):
        if kwargs.get("state") == "needs_review":
            env.repo.mark_job_cancel_requested(job_id)
        return original(**kwargs)

    monkeypatch.setattr(env.repo, "update_postprocess", cancel_at_review)
    report = DispatchReport()
    env.runtime.service._postprocess_review(attempt, "publication_unknown", report)
    assert env.repo.get_job(job_id)["state"] == "cancelled"
    assert env.repo.latest_attempt(job_id)["postprocess_state"] == "discarded"
    assert not any(event["kind"] == "needs_review" for event in report.events)
    assert SandboxRepo().get(record_id) is None
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_cross_boot_recovery_publication_uses_current_boot_and_attempt_binding(managed_runtime, client):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "before_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-cross-boot-publish", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert SandboxRepo().get(record_id) is None

    restarted = env.service()
    restarted._boot_id = "boot-new"
    restarted.postprocess_once(env.runtime.transport_factory)
    assert restarted.get_job(job_id)["state"] == "succeeded"
    attempt = restarted._repo.latest_attempt(job_id)
    with database.get_pool().connection() as conn:
        operation = conn.execute(
            "SELECT * FROM object_operations WHERE resource_id = %s AND reason = 'publish'",
            (record_id,),
        ).fetchone()
    assert operation is not None
    assert operation["boot_id"] == "boot-new"
    assert operation["attempt_id"] == str(attempt["attempt_id"])
    assert attempt["completion_json"]["postprocess_boot_id"] == "boot-new"
    assert sum(method == "POST" for method, _path in env.calls) == 1


def test_publication_crash_recovers_existing_record_without_duplicate_upload(managed_runtime, client):
    env = managed_runtime

    def crash(stage, _payload):
        if stage == "after_publication":
            raise DispatchCrashInjected(stage)

    env.runtime.service._crash_hook = crash
    accepted = client.post("/api/sandbox/video", headers=_headers(), json=_body("sub-crash", image=env.image))
    job_id = accepted.json()["job_id"]
    record_id = accepted.json()["record_id"]
    assert env.runtime.service.dispatch_once(env.runtime.transport_factory).posts == 1
    with pytest.raises(DispatchCrashInjected):
        env.runtime.service.reconcile_once(env.runtime.transport_factory)
    assert SandboxRepo().get(record_id) is not None
    assert env.repo.get_job(job_id)["state"] == "downloading"

    restarted = env.service()
    restarted.postprocess_once(env.runtime.transport_factory)
    assert restarted.get_job(job_id)["state"] == "succeeded"
    assert sum(method == "POST" for method, _path in env.calls) == 1
    with database.get_pool().connection() as conn:
        operations = conn.execute(
            "SELECT operation_id FROM object_operations WHERE resource_id = %s AND reason = 'publish'",
            (record_id,),
        ).fetchall()
    assert len(operations) == 1
