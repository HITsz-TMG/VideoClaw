"""A2-05：仅替换HTTP，真实DB、传输、物化及MinIO发布的崩溃回执验证。"""
from __future__ import annotations

import copy
import time
from types import SimpleNamespace
from pathlib import Path

import httpx
import pytest
import yaml

from config import Config, settings
from core.artifact_publisher import execution_work_root
from core.identity import owner_key
from core.video_dispatch_media import prepare_dispatch_job, publish_dispatch_result
from core.video_dispatch_service import DispatchCrashInjected, DispatchService
from core.video_dispatch_transport import build_custom_video_transport
from core.video_generation_service import BatchVideoItem, VideoGenerationService
from core.video_pool_config import compute_revision, load_pool_config, write_pool_config
from core.video_send_gate import InFlightConfigConflict
from core.video_dispatch_runtime import set_dispatch_runtime
from core.video_qualification import build_qualification_evidence
from db import database
from db.repositories.video_dispatch import VideoDispatchRepo

BOOT = "hardening-recovery-old"
RESTART_BOOT = "hardening-recovery-new"


@pytest.mark.parametrize("point", [
    "after_completion_receipt", "after_download_receipt", "before_publication", "after_publication_receipt", "after_publication",
    "guard_config", "guard_pool", "guard_pool_reload", "binding_drift", "retry_restart",
])
def test_native_postprocess_receipt_recovers_without_new_generation(tmp_path, monkeypatch, point, client):
    contract = {"task": "fl2va", "resolutions": ["720P"], "short_edge": 720,
                "ratios": ["16:9"], "duration": {"min": 1, "max": 10}, "fps": [24]}
    data = {
        "video_dispatch": {"default_mode": "auto", "default_profiles": {}, "queue_timeout_seconds": 60,
                           "max_queued_jobs": 10, "max_running_jobs": 1},
        "video_profiles": [{"id": "p1", "name": "fixture", "revision": 1, "enabled": True,
                            "model_family": "fixture", "artifact_revision": "v1", "prompt_contract_revision": "v1",
                            "sampling_contract_revision": "v1", "instances": ["i1"], "contracts": {"first_frame": contract}}],
        "video_instances": [{"instance_id": "i1", "model_id": "fixture-video", "resource_key": "fixture-gpu",
                             "enabled": True, "access_mode": "exclusive", "driver": "vllm_omni",
                             "probe": {"kind": "vllm_omni", "jobs_url": "http://127.0.0.1:9876/jobs", "metrics_url": "", "labels": {}}}],
    }
    pool = tmp_path / "profiles.yaml"
    pool.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr(Config, "VIDEO_PROFILES_FILE", str(pool))
    monkeypatch.setattr(Config, "CONFIG", {
        "api_providers": {"fixture": {"protocol": "vllm-omni", "base_url": "http://127.0.0.1:9876", "api_key": ""}},
        "custom_models": [{"id": "fixture-video", "provider": "fixture", "model": "fixture-model", "types": ["video"],
                           "capabilities": {"tasks": ["fl2va"], "duration": {"min": 1, "max": 10},
                                            "ratios": ["16:9"], "resolutions": ["720P"], "fps": [24], "short_edge": 720}}],
    })
    repo = VideoDispatchRepo()
    revision = compute_revision(data)
    evidence = build_qualification_evidence(instance_id="i1", resource_key="fixture-gpu", config_revision=revision,
                                            boot_id=BOOT, checked_by="admin", checks={"probe": True}, confirmed=True,
                                            checked_at=time.time())
    repo.save_qualification(instance_id="i1", resource_key="fixture-gpu", evidence=evidence.to_dict())
    calls = []

    def http(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"id": "remote-one", "status": "queued"})
        if request.url.path.endswith("/content"):
            if point == "retry_restart" and sum(path.endswith("/content") for _method, path in calls) < 3:
                return httpx.Response(503, content=b"fixture-download-unavailable")
            return httpx.Response(200, content=b"video-recovery-fixture", headers={"content-type": "video/mp4"})
        return httpx.Response(200, json={"id": "remote-one", "status": "completed"})

    monkeypatch.setattr("models.custom_video.make_http_client", lambda **kwargs: httpx.Client(
        transport=httpx.MockTransport(http), base_url=kwargs["base_url"],
    ))

    def service(boot_id=BOOT):
        return DispatchService(pool_loader=lambda: (data, revision), repo=repo, boot_id=boot_id,
                               blocked_models_provider=lambda _data: set(), job_input_preparer=prepare_dispatch_job,
                               result_publisher=publish_dispatch_result)

    before = service()
    image = Path(settings.TEMP_DIR) / "users" / owner_key("alice") / "recovery" / "image.png"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"fixture-image")
    output = Path(execution_work_root(owner_key("alice"), "sessions", f"source-{point}", "execution-one")) / "video.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    resolution = before.resolve_execution_pool(mode="first_frame", explicit_profile_id="p1")
    handle = VideoGenerationService(before).submit(
        owner=owner_key("alice"), owner_login="alice", session_id=f"source-{point}", execution_id="execution-one",
        batch_id="batch-one", contract=resolution.contract, members=["i1"], publish_result=True,
        items=[BatchVideoItem(item_id="video", prompt="fixture", save_path=str(output), image_path=str(image),
                              canonical_image_path=f"users/{owner_key('alice')}/recovery/image.png")],
    )
    assert before.dispatch_once(build_custom_video_transport).posts == 1
    job_id = handle.job_ids["video"]
    if point == "retry_restart":
        before.reconcile_once(build_custom_video_transport)
        assert repo.latest_attempt(job_id)["completion_json"]["download_attempts"] == 1
        for _ in range(2):
            pending = repo.latest_attempt(job_id)
            time.sleep(max(0, pending["next_retry_at"] / 1000 - time.time()) + 0.01)
            service(boot_id=RESTART_BOOT).postprocess_once(build_custom_video_transport)
        assert repo.get_job(job_id)["state"] == "succeeded"
        assert repo.latest_attempt(job_id)["completion_json"]["download_attempts"] == 3
        assert sum(method == "POST" for method, _path in calls) == 1
        return
    if point in ("guard_config", "guard_pool", "guard_pool_reload", "binding_drift"):
        set_dispatch_runtime(SimpleNamespace(service=before))
        original = copy.deepcopy(Config.CONFIG)
        candidate = copy.deepcopy(original)
        candidate["api_providers"]["fixture"]["base_url"] = "http://127.0.0.1:9876/changed"
        if point == "guard_config":
            with pytest.raises(InFlightConfigConflict):
                Config.update_config(candidate)
            response = client.put("/api/config", headers={"X-User-Login-Name": "admin"}, json={"values": candidate})
            assert response.status_code == 409, response.json()
            assert response.json()["detail"]["error_code"] == "in_flight_dependency"
            assert Config.CONFIG == original
        elif point in ("guard_pool", "guard_pool_reload"):
            models = {row["id"]: row for row in original["custom_models"]}
            load_pool_config(pool, providers=original["api_providers"], models=models)
            changed = copy.deepcopy(data)
            changed["video_instances"][0]["resource_key"] = "changed-gpu"
            previous = pool.read_bytes()
            snapshot = load_pool_config(pool, providers=original["api_providers"], models=models)
            if point == "guard_pool_reload":
                pool.write_text(yaml.safe_dump(changed), encoding="utf-8")
                response = client.post("/api/video/profiles/reload", headers={"X-User-Login-Name": "admin"})
                assert response.status_code == 409, response.json()
                visible = client.get("/api/video/profiles", headers={"X-User-Login-Name": "alice"})
                assert visible.status_code == 200, visible.json()
                assert visible.json()["configuration_errors"]
                assert all(not profile["dispatchable"] for profile in visible.json()["profiles"])
                return
            with pytest.raises(InFlightConfigConflict):
                write_pool_config(pool, changed, providers=original["api_providers"], models=models, enforce_enabled=False)
            response = client.put("/api/video/profiles", headers={"X-User-Login-Name": "admin"},
                                  json={"values": changed, "expected_revision": snapshot.revision})
            assert response.status_code == 409, response.json()
            assert pool.read_bytes() == previous
        else:
            monkeypatch.setattr(Config, "CONFIG", candidate)
            before.reconcile_once(build_custom_video_transport)
            assert repo.count_inflight() == 1
            assert repo.count_quarantined() == 1
            assert before.has_pending_work() is False
            assert all(method == "POST" for method, _path in calls)
            return
        before.reconcile_once(build_custom_video_transport)
        assert repo.get_job(job_id)["state"] == "succeeded"
        assert sum(method == "POST" for method, _path in calls) == 1
        return

    def crash(stage, _payload):
        if stage == point:
            raise DispatchCrashInjected(point)

    before._crash_hook = crash
    with pytest.raises(DispatchCrashInjected):
        before.reconcile_once(build_custom_video_transport)
    assert repo.count_inflight() == 0
    job_id = handle.job_ids["video"]
    assert repo.latest_attempt(job_id)["postprocess_state"] in ("download_pending", "publish_pending")
    after = service(boot_id=RESTART_BOOT)
    after.recover_startup(interrupt_queued=False)
    after.postprocess_once(build_custom_video_transport)
    receipt = repo.latest_attempt(job_id)["completion_json"]
    assert receipt["download"]["sha256"]
    if point == "after_publication":
        assert repo.get_job(job_id)["state"] == "failed"
        assert repo.latest_attempt(job_id)["postprocess_state"] == "needs_review"
        assert receipt["review_reason"] == "publication_unknown"
    else:
        assert repo.get_job(job_id)["state"] == "succeeded"
        assert receipt["publication_done"] is True
    assert sum(method == "POST" for method, _path in calls) == 1
    with database.transaction() as conn:
        operations = conn.execute("SELECT operation_id FROM object_operations WHERE resource_id = %s", (f"source-{point}",)).fetchall()
    assert len(operations) == 1
