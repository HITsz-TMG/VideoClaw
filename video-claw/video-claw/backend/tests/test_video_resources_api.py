"""资源池查询/保存 API、管理员资格/async 影响与 owner 作业可见性。"""
from __future__ import annotations

import copy
import json
import time
import uuid

from config import Config, settings
from core.identity import owner_key as make_owner_key
from core.video_async_impact import ASYNC_CONFIRM_KEY
from core.video_pool_config import load_pool_config, write_pool_config
from core.video_qualification import build_qualification_evidence
from db import database
from db.repositories.video_dispatch import VideoDispatchRepo


def _pool():
    contract = {
        "task": "fl2va",
        "resolutions": ["768P"],
        "short_edge": 768,
        "ratios": ["16:9"],
        "duration": {"min": 4, "max": 15},
        "fps": [24],
    }
    return {
        "video_dispatch": {
            "default_mode": "auto",
            "default_profiles": {},
            "queue_timeout_seconds": 3600,
            "max_queued_jobs": 1000,
            "max_running_jobs": 8,
        },
        "video_profiles": [
            {"id": "pool", "instances": ["sglang-01"], "contracts": {"first_frame": contract}}
        ],
        "video_instances": [
            {
                "instance_id": "sglang-01",
                "model_id": "pool-model",
                "resource_key": "gpu-01",
                "access_mode": "exclusive",
                "enabled": True,
                "driver": "sglang_async",
                "probe": {
                    "kind": "sglang_diffusion",
                    "jobs_url": "http://video-01.internal:30010/v1/videos",
                    "metrics_url": "http://video-01.internal:30010/metrics",
                },
            }
        ],
    }


def _install(monkeypatch, tmp_path):
    path = tmp_path / "video_profiles.yaml"
    write_pool_config(path, _pool())
    monkeypatch.setattr(settings, "VIDEO_PROFILES_FILE", str(path))
    monkeypatch.setattr(Config, "VIDEO_PROFILES_FILE", str(path))
    monkeypatch.setattr(settings, "VIDEO_DISPATCH_ENABLED", True)
    monkeypatch.setattr(Config, "VIDEO_DISPATCH_ENABLED", True)
    monkeypatch.setattr(
        Config,
        "CONFIG",
        {
            **Config.CONFIG,
            "api_providers": {"p": {"protocol": "sglang", "base_url": "http://video-01.internal"}},
            "custom_models": [{"id": "pool-model", "provider": "p", "types": ["video"]}],
        },
    )
    return path


def test_profiles_and_summary_are_read_only(client, monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path)
    headers = {"X-User-Login-Name": "owner"}
    response = client.get("/api/video/profiles", headers=headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["dispatch_enabled"] is True
    assert payload["profiles"][0]["state"] == "not_ready"
    assert payload["profiles"][0]["missing"]

    summary = client.get("/api/video/resources/summary", headers=headers)
    assert summary.status_code == 200
    assert summary.json()["profiles"]["not_ready"] == 1


def test_only_admin_can_save_and_revision_is_required(client, monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path)
    values = _pool()
    revision_response = client.get(
        "/api/video/profiles", headers={"X-User-Login-Name": "owner"}
    )
    revision = revision_response.json()["config_revision"]

    denied = client.put(
        "/api/video/profiles",
        json={"values": values, "expected_revision": revision},
        headers={"X-User-Login-Name": "owner"},
    )
    assert denied.status_code == 403

    no_revision = client.put(
        "/api/video/profiles",
        json={"values": values},
        headers={"X-User-Login-Name": "admin"},
    )
    assert no_revision.status_code == 400

    updated = copy.deepcopy(values)
    updated["video_dispatch"]["queue_timeout_seconds"] = 7200
    saved = client.put(
        "/api/video/profiles",
        json={"values": updated, "expected_revision": revision},
        headers={"X-User-Login-Name": "admin"},
    )
    assert saved.status_code == 200
    assert saved.json()["saved"] is True

    stale = client.put(
        "/api/video/profiles",
        json={"values": values, "expected_revision": revision},
        headers={"X-User-Login-Name": "admin"},
    )
    assert stale.status_code == 409


def _vllm_pool():
    data = _pool()
    data["video_instances"][0].update(
        {
            "model_id": "vllm-model",
            "probe": {
                "kind": "vllm_omni",
                "jobs_url": "http://video-01.internal:8000/v1/videos",
                "metrics_url": "",
                "labels": {},
            },
        }
    )
    return data


def _install_vllm(monkeypatch, tmp_path):
    path = tmp_path / "video_profiles.yaml"
    write_pool_config(path, _vllm_pool())
    monkeypatch.setattr(settings, "VIDEO_PROFILES_FILE", str(path))
    monkeypatch.setattr(Config, "VIDEO_PROFILES_FILE", str(path))
    monkeypatch.setattr(Config, "VIDEO_DISPATCH_ENABLED", True)
    monkeypatch.setattr(
        Config,
        "CONFIG",
        {
            **Config.CONFIG,
            "api_providers": {
                "p": {"protocol": "vllm-omni", "base_url": "http://video-01.internal"}
            },
            "custom_models": [{"id": "vllm-model", "provider": "p", "types": ["video"]}],
        },
    )
    return path


def _save_evidence(path, instance_id: str = "sglang-01", resource_key: str = "gpu-01"):
    snapshot = load_pool_config(path)
    evidence = build_qualification_evidence(
        instance_id=instance_id,
        resource_key=resource_key,
        config_revision=snapshot.revision,
        boot_id=str(Config.BOOT_ID),
        checked_by="admin",
        checks={"config": True},
        confirmed=True,
        checked_at=time.time(),
    )
    VideoDispatchRepo().save_qualification(
        instance_id=instance_id,
        resource_key=resource_key,
        evidence=evidence.to_dict(),
    )
    return evidence


def _clear_resource_state():
    with database.get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DELETE FROM video_resource_slots")
                cur.execute("DELETE FROM schema_meta WHERE key = %s", (ASYNC_CONFIRM_KEY,))


def test_disabling_profile_closes_queued_jobs(client, monkeypatch, tmp_path):
    from types import SimpleNamespace

    path = _install(monkeypatch, tmp_path)
    revision = load_pool_config(path).revision
    repo = VideoDispatchRepo()
    repo.enqueue_batch(
        owner=make_owner_key("owner"), batch_id="offline-batch",
        jobs=[{
            "request_key": "offline-request", "item_id": "video", "source_kind": "sandbox",
            "source_id": "offline-record", "execution_id": "offline-record",
            "dispatch_mode": "auto", "profile_id": "pool", "profile_revision": 1,
            "snapshot_json": {"mode": "first_frame", "members": ["sglang-01"], "request": {"prompt": "x"}},
        }],
    )
    called = []
    runtime = SimpleNamespace(service=SimpleNamespace(
        fail_profile_queued=lambda profile_id: called.append(profile_id) or 1,
    ))
    monkeypatch.setattr("core.video_dispatch_runtime.get_dispatch_runtime", lambda: runtime)
    values = _pool()
    values["video_profiles"][0]["enabled"] = False
    response = client.put(
        "/api/video/profiles", headers={"X-User-Login-Name": "admin"},
        json={"values": values, "expected_revision": revision},
    )
    assert response.status_code == 200, response.text
    assert response.json()["stopped_queued"] == {"pool": 1}
    assert called == ["pool"]


def test_async_impact_confirm_gates_pool_readiness(client, monkeypatch, tmp_path):
    path = _install_vllm(monkeypatch, tmp_path)
    _save_evidence(path)
    try:
        owner = {"X-User-Login-Name": "owner"}
        admin = {"X-User-Login-Name": "admin"}
        assert client.get("/api/video/models/async-impact", headers=owner).status_code == 403

        impact = client.get("/api/video/models/async-impact", headers=admin)
        assert impact.status_code == 200
        items = impact.json()["items"]
        assert [item["model_id"] for item in items] == ["vllm-model"]
        assert items[0]["confirmed"] is False

        before = client.get("/api/video/profiles", headers=owner).json()
        assert before["profiles"][0]["state"] == "not_ready"

        confirmed = client.post(
            "/api/video/models/async-impact/confirm",
            json={"model_ids": ["vllm-model"]},
            headers=admin,
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["items"][0]["confirmed"] is True

        after = client.get("/api/video/profiles", headers=owner).json()
        assert after["profiles"][0]["state"] == "ready"
    finally:
        _clear_resource_state()


def _qualification_probe(monkeypatch, *, state="idle", coverage="complete", detail=None):
    from types import SimpleNamespace
    from core.video_instance_probe import ProbeObservation
    calls = []

    def check(instance):
        calls.append(instance.instance_id)
        return ProbeObservation(state, "2026-11-27T00:00:00Z", coverage, detail or {})

    runtime = SimpleNamespace(service=SimpleNamespace(probe_service=SimpleNamespace(check=check)))
    monkeypatch.setattr("core.video_dispatch_runtime.get_dispatch_runtime", lambda: runtime)
    return calls


def test_qualify_rejects_unconfirmed_async_model(client, monkeypatch, tmp_path):
    path = _install_vllm(monkeypatch, tmp_path)
    calls = _qualification_probe(monkeypatch, detail={"jobs_complete": True, "sync_coverage": True})
    admin = {"X-User-Login-Name": "admin"}
    try:
        pending = client.post("/api/video/instances/sglang-01/qualify", json={}, headers=admin)
        assert pending.status_code == 400
        assert pending.json()["detail"]["error_code"] == "async_model_unconfirmed"
        assert calls == []
        client.post("/api/video/models/async-impact/confirm", json={"model_ids": ["vllm-model"]}, headers=admin)
        ok = client.post("/api/video/instances/sglang-01/qualify", json={}, headers=admin)
        assert ok.status_code == 200, ok.text
        assert calls == ["sglang-01"]
        assert ok.json()["evidence"]["check_id"]
        assert ok.json()["evidence"]["unverified"] == ["download"]
    finally:
        _clear_resource_state()


def test_qualify_ready_auto_resumes_stopped_dispatch(client, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from core.video_instance_probe import ProbeObservation

    _install_vllm(monkeypatch, tmp_path)
    admin = {"X-User-Login-Name": "admin"}
    confirmed = client.post(
        "/api/video/models/async-impact/confirm",
        json={"model_ids": ["vllm-model"]},
        headers=admin,
    )
    assert confirmed.status_code == 200, confirmed.text

    class FakeService:
        def __init__(self):
            self._stopped = True
            self.resumed = 0

        @property
        def stopped(self):
            return self._stopped

        def resume_all(self):
            self._stopped = False
            self.resumed += 1
            return {"dispatch_enabled": True}

    service = FakeService()
    service.probe_service = SimpleNamespace(
        check=lambda instance: ProbeObservation(
            "idle", "2026-12-05T00:00:00Z", "complete",
            {"jobs_complete": True, "sync_coverage": True},
        )
    )
    monkeypatch.setattr(
        "core.video_dispatch_runtime.get_dispatch_runtime",
        lambda: SimpleNamespace(service=service),
    )
    try:
        response = client.post(
            "/api/video/instances/sglang-01/qualify", json={}, headers=admin
        )
        assert response.status_code == 200, response.text
        assert response.json()["qualified"] is True
        assert response.json()["dispatch_resumed"] is True
        assert service.resumed == 1
        assert service.stopped is False
    finally:
        _clear_resource_state()


def test_qualify_resume_failure_keeps_qualification(client, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from core.video_instance_probe import ProbeObservation

    _install_vllm(monkeypatch, tmp_path)
    admin = {"X-User-Login-Name": "admin"}
    confirmed = client.post(
        "/api/video/models/async-impact/confirm",
        json={"model_ids": ["vllm-model"]},
        headers=admin,
    )
    assert confirmed.status_code == 200, confirmed.text

    class FailingService:
        stopped = True

        def __init__(self):
            self.probe_service = SimpleNamespace(
                check=lambda instance: ProbeObservation(
                    "idle", "2026-12-05T00:00:00Z", "complete",
                    {"jobs_complete": True, "sync_coverage": True},
                )
            )

        def resume_all(self):
            raise RuntimeError("dispatch db unavailable")

    monkeypatch.setattr(
        "core.video_dispatch_runtime.get_dispatch_runtime",
        lambda: SimpleNamespace(service=FailingService()),
    )
    try:
        response = client.post(
            "/api/video/instances/sglang-01/qualify", json={}, headers=admin
        )
        assert response.status_code == 200, response.text
        assert response.json()["qualified"] is True
        assert response.json()["dispatch_resumed"] is False
        # 恢复失败不得反转资格落库
        assert VideoDispatchRepo().qualifications().get("sglang-01")
    finally:
        _clear_resource_state()


def test_qualify_route_permissions_placeholder_and_generate_test(client, monkeypatch, tmp_path):
    from api.routers.video_resources import configure_qualification_test_runner

    path = _install(monkeypatch, tmp_path)
    calls = _qualification_probe(monkeypatch)
    owner = {"X-User-Login-Name": "owner"}
    admin = {"X-User-Login-Name": "admin"}
    try:
        assert client.post("/api/video/instances/sglang-01/qualify", json={}, headers=owner).status_code == 403
        invalid = client.post("/api/video/instances/sglang-01/qualify",
                              json={"checks": {"anything": True}, "confirmed": True}, headers=admin)
        assert invalid.status_code == 400
        assert invalid.json()["detail"]["error_code"] == "self_reported_checks"
        assert calls == []

        placeholder = _pool()
        placeholder["video_instances"][0].update({"enabled": False, "resource_key": "example-gpu-01"})
        write_pool_config(path, placeholder)
        blocked = client.post("/api/video/instances/sglang-01/qualify", json={}, headers=admin)
        assert blocked.status_code == 400
        assert blocked.json()["detail"]["error_code"] == "placeholder_instance"
        assert calls == []

        write_pool_config(path, _pool())
        configure_qualification_test_runner(None)
        no_confirm = client.post("/api/video/instances/sglang-01/qualify",
                                 json={"generate_test": True}, headers=admin)
        assert no_confirm.json()["detail"]["error_code"] == "confirmation_required"
        no_runner = client.post("/api/video/instances/sglang-01/qualify",
                                json={"generate_test": True, "confirm_cost": True}, headers=admin)
        assert no_runner.status_code == 400
        assert no_runner.json()["detail"]["error_code"] == "generate_test_not_available"

        for result in ({"generate_submitted": True}, {"generate_test": True, "completed": False},
                       {"generate_test": True, "completed": True, "pending": "1"}):
            configure_qualification_test_runner(lambda instance, snapshot, value=result: value)
            incomplete = client.post("/api/video/instances/sglang-01/qualify",
                                     json={"generate_test": True, "confirm_cost": True}, headers=admin)
            assert incomplete.status_code == 409
            assert incomplete.json()["detail"]["error_code"] == "generate_test_incomplete"

        configure_qualification_test_runner(None)
        ok = client.post("/api/video/instances/sglang-01/qualify", json={}, headers=admin)
        assert ok.status_code == 200, ok.text
        assert ok.json()["evidence"]["checks"] == {"config": True, "probe": True, "metrics": True}
        assert ok.json()["evidence"]["unverified"] == ["download"]
        before = len(calls)
        called2 = []
        configure_qualification_test_runner(lambda instance, snapshot: called2.append(1)
                                           or {"generate_test": True, "completed": True})
        tested = client.post("/api/video/instances/sglang-01/qualify",
                             json={"generate_test": True, "confirm_cost": True}, headers=admin)
        assert tested.status_code == 200, tested.text
        assert called2 == [1]
        assert tested.json()["evidence"]["checks"]["generate_test"] is True
        assert len(calls) == before + 1
        assert load_pool_config(path).data["video_instances"][0]["enabled"] is True
    finally:
        configure_qualification_test_runner(None)
        _clear_resource_state()


def test_qualify_readonly_failure_cannot_save_success(client, monkeypatch, tmp_path):
    from api.routers.video_resources import configure_qualification_test_runner

    _install(monkeypatch, tmp_path)
    _qualification_probe(monkeypatch, state="unknown", coverage="none")
    called = []
    configure_qualification_test_runner(lambda *args: called.append(1))
    try:
        response = client.post("/api/video/instances/sglang-01/qualify",
                               json={"generate_test": True, "confirm_cost": True},
                               headers={"X-User-Login-Name": "admin"})
        assert response.status_code == 409
        assert response.json()["detail"]["error_code"] == "readonly_check_failed"
        assert called == []
    finally:
        configure_qualification_test_runner(None)


def test_job_visibility_is_owner_or_admin(client):
    login = f"api-{uuid.uuid4().hex[:8]}"
    owner = make_owner_key(login)
    repo = VideoDispatchRepo()
    job = repo.enqueue_batch(
        owner=owner,
        batch_id="batch",
        jobs=[{
            "request_key": "req",
            "item_id": "item",
            "source_kind": "workflow",
            "dispatch_mode": "auto",
            "snapshot_json": {"prompt": "secret"},
        }],
    ).jobs[0]
    try:
        own = client.get(
            f"/api/video/jobs/{job['job_id']}", headers={"X-User-Login-Name": login}
        )
        assert own.status_code == 200
        assert "prompt" not in own.json()
        assert own.json()["dispatch_phase"] in (
            "queued",
            "waiting_pool_unavailable",
            "unknown",
        )
        other = client.get(
            f"/api/video/jobs/{job['job_id']}", headers={"X-User-Login-Name": "other"}
        )
        assert other.status_code == 404
        admin = client.get(
            f"/api/video/jobs/{job['job_id']}", headers={"X-User-Login-Name": "admin"}
        )
        assert admin.status_code == 200
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_resource_slots")
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = %s", (owner,))

def test_admin_can_release_quarantined_slot(client):
    repo = VideoDispatchRepo()
    repo.save_qualification(
        instance_id="i-quarantine",
        resource_key="gpu-quarantine",
        evidence={"checked_at": time.time()},
    )
    assert repo.quarantine_slot(
        resource_key="gpu-quarantine",
        reason="submission_unknown",
        only_with_attempt=False,
    )
    admin = {"X-User-Login-Name": "admin"}
    diagnostics = client.get("/api/video/resources/diagnostics", headers=admin)
    assert diagnostics.status_code == 200
    assert any(
        item["resource_key"] == "gpu-quarantine"
        for item in diagnostics.json()["quarantined"]
    )
    released = client.post(
        "/api/video/resources/quarantine/release",
        json={"resource_key": "gpu-quarantine", "reason": "手工核对完成"},
        headers=admin,
    )
    assert released.status_code == 200, released.text
    assert released.json()["released"] is True
    assert "gpu-quarantine" not in repo.quarantined_resource_keys()

def test_release_unbound_quarantine_ignores_expected_submission_state(client):
    repo = VideoDispatchRepo()
    repo.save_qualification(
        instance_id="i-unbound",
        resource_key="gpu-unbound",
        evidence={"checked_at": time.time()},
    )
    assert repo.quarantine_slot(
        resource_key="gpu-unbound", reason="submission_unknown", only_with_attempt=False
    )
    response = client.post(
        "/api/video/resources/quarantine/release",
        json={
            "resource_key": "gpu-unbound",
            "reason": "旧 UI 可能携带状态，但槽已无 attempt",
            "expected_attempt_id": None,
            "expected_remote_job_id": None,
            "expected_submission_state": "unknown",
            "force": False,
        },
        headers={"X-User-Login-Name": "admin"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["released"] is True
    assert response.json()["attempt_id"] is None
    assert "gpu-unbound" not in repo.quarantined_resource_keys()


def test_release_unbound_quarantine_rejects_stale_attempt_id(client):
    repo = VideoDispatchRepo()
    repo.save_qualification(
        instance_id="i-unbound-stale",
        resource_key="gpu-unbound-stale",
        evidence={"checked_at": time.time()},
    )
    assert repo.quarantine_slot(
        resource_key="gpu-unbound-stale", reason="submission_unknown", only_with_attempt=False
    )
    response = client.post(
        "/api/video/resources/quarantine/release",
        json={
            "resource_key": "gpu-unbound-stale",
            "expected_attempt_id": "stale-attempt",
            "expected_remote_job_id": None,
            "expected_submission_state": None,
            "force": False,
        },
        headers={"X-User-Login-Name": "admin"},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "attempt_mismatch"
    assert "gpu-unbound-stale" in repo.quarantined_resource_keys()


def test_release_remote_attempt_requires_matching_remote_id(client):
    repo = VideoDispatchRepo()
    owner = make_owner_key(f"remote-release-{uuid.uuid4().hex[:8]}")
    key = f"gpu-remote-{uuid.uuid4().hex[:8]}"
    job = repo.enqueue_batch(
        owner=owner, batch_id=key,
        jobs=[{
            "request_key": key, "item_id": "seg", "source_kind": "workflow",
            "execution_id": f"exec-{key}", "dispatch_mode": "auto", "profile_id": "p1",
            "snapshot_json": {"prompt": "demo"},
        }],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"], resource_key=key, instance_id="i-remote", boot_id="boot-remote"
    )
    repo.record_submitted(attempt_id=attempt["attempt_id"], remote_job_id="remote-one")
    repo.quarantine_slot(resource_key=key, reason="engine_drain_unconfirmed", only_with_attempt=True)
    base = {
        "resource_key": key,
        "expected_attempt_id": attempt["attempt_id"],
        "expected_submission_state": "submitted",
        "force": True,
    }
    admin = {"X-User-Login-Name": "admin"}

    missing = client.post(
        "/api/video/resources/quarantine/release", json=base, headers=admin
    )
    assert missing.status_code == 409
    assert missing.json()["detail"]["error_code"] == "expected_remote_required"
    wrong = client.post(
        "/api/video/resources/quarantine/release",
        json={**base, "expected_remote_job_id": "remote-other"},
        headers=admin,
    )
    assert wrong.status_code == 409
    assert wrong.json()["detail"]["error_code"] == "remote_job_mismatch"
    assert repo.count_inflight() == 1

    released = client.post(
        "/api/video/resources/quarantine/release",
        json={**base, "expected_remote_job_id": "remote-one"},
        headers=admin,
    )
    assert released.status_code == 200, released.text
    assert repo.count_inflight() == 0


def test_admin_can_list_active_slot_and_release_safe_quarantine(client):
    repo = VideoDispatchRepo()
    owner = make_owner_key(f"safe-{uuid.uuid4().hex[:8]}")
    job = repo.enqueue_batch(
        owner=owner,
        batch_id="safe-release",
        jobs=[{
            "request_key": "safe-release", "item_id": "seg", "source_kind": "workflow",
            "execution_id": "exec-safe", "dispatch_mode": "auto", "profile_id": "p1",
            "snapshot_json": {"prompt": "demo"},
        }],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"], resource_key="gpu-safe", instance_id="i-safe", boot_id="boot-safe"
    )
    assert repo.quarantine_slot(
        resource_key="gpu-safe", reason="submit_unknown", only_with_attempt=True
    )
    admin = {"X-User-Login-Name": "admin"}
    diagnostics = client.get("/api/video/resources/diagnostics", headers=admin)
    assert diagnostics.status_code == 200
    assert any(item["resource_key"] == "gpu-safe" for item in diagnostics.json()["active_slots"])

    denied = client.post(
        "/api/video/resources/quarantine/release-safe",
        json={"confirmed": False}, headers=admin,
    )
    assert denied.status_code == 400
    forbidden = client.post(
        "/api/video/resources/quarantine/release-safe",
        json={"confirmed": True}, headers={"X-User-Login-Name": "owner"},
    )
    assert forbidden.status_code == 403

    released = client.post(
        "/api/video/resources/quarantine/release-safe",
        json={"confirmed": True, "reason": "确认无远端任务"}, headers=admin,
    )
    assert released.status_code == 200, released.text
    assert any(item["resource_key"] == "gpu-safe" for item in released.json()["released"])
    assert repo.count_inflight() == 0
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "terminal"


def test_release_safe_skips_unknown_and_remote_id(client):
    repo = VideoDispatchRepo()
    owner = make_owner_key(f"safe-skip-{uuid.uuid4().hex[:8]}")

    def make_attempt(resource_key: str, state: str):
        job = repo.enqueue_batch(
            owner=owner, batch_id=resource_key,
            jobs=[{
                "request_key": resource_key, "item_id": "seg", "source_kind": "workflow",
                "execution_id": f"exec-{resource_key}", "dispatch_mode": "auto", "profile_id": "p1",
                "snapshot_json": {"prompt": "demo"},
            }],
        ).jobs[0]
        attempt = repo.reserve(
            job_id=job["job_id"], resource_key=resource_key, instance_id="i-safe", boot_id="boot-safe"
        )
        if state == "unknown":
            repo.mark_attempt_unknown(attempt_id=attempt["attempt_id"], reason="test")
        else:
            repo.record_submitted(attempt_id=attempt["attempt_id"], remote_job_id="remote-keep")
        repo.quarantine_slot(
            resource_key=resource_key, reason="submit_unknown", only_with_attempt=True
        )
        return attempt

    unknown = make_attempt("gpu-unknown", "unknown")
    remote = make_attempt("gpu-remote", "remote")
    admin = {"X-User-Login-Name": "admin"}

    forbidden = client.post(
        "/api/video/resources/quarantine/release-safe",
        json={"confirmed": True},
        headers={"X-User-Login-Name": "owner"},
    )
    assert forbidden.status_code == 403

    result = client.post(
        "/api/video/resources/quarantine/release-safe",
        json={"confirmed": True, "reason": "测试"},
        headers=admin,
    )
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload["released"] == []
    reasons = {item["resource_key"]: item["reason"] for item in payload["skipped"]}
    assert reasons["gpu-unknown"] == "not_prepared"
    assert reasons["gpu-remote"] == "remote_job_id_present"
    assert repo.count_inflight() == 2
    assert repo.get_attempt(unknown["attempt_id"])["submission_state"] == "unknown"
    assert repo.get_attempt(remote["attempt_id"])["remote_job_id"] == "remote-keep"


def test_single_release_requires_expected_state_and_manual_confirmation(client):
    repo = VideoDispatchRepo()
    owner = make_owner_key(f"single-state-{uuid.uuid4().hex[:8]}")
    job = repo.enqueue_batch(
        owner=owner, batch_id="single-state",
        jobs=[{
            "request_key": "single-state", "item_id": "seg", "source_kind": "workflow",
            "execution_id": "exec-single-state", "dispatch_mode": "auto", "profile_id": "p1",
            "snapshot_json": {"prompt": "demo"},
        }],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"], resource_key="gpu-single-state", instance_id="i-safe", boot_id="boot-safe"
    )
    repo.mark_attempt_unknown(attempt_id=attempt["attempt_id"], reason="test")
    repo.quarantine_slot(
        resource_key="gpu-single-state", reason="submit_unknown", only_with_attempt=True
    )
    admin = {"X-User-Login-Name": "admin"}

    missing = client.post(
        "/api/video/resources/quarantine/release",
        json={"resource_key": "gpu-single-state", "expected_attempt_id": attempt["attempt_id"]},
        headers=admin,
    )
    assert missing.status_code == 409
    assert missing.json()["detail"]["error_code"] == "expected_submission_state_required"
    mismatch = client.post(
        "/api/video/resources/quarantine/release",
        json={
            "resource_key": "gpu-single-state", "expected_attempt_id": attempt["attempt_id"],
            "expected_submission_state": "prepared",
        },
        headers=admin,
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["error_code"] == "submission_state_mismatch"
    unconfirmed = client.post(
        "/api/video/resources/quarantine/release",
        json={
            "resource_key": "gpu-single-state", "expected_attempt_id": attempt["attempt_id"],
            "expected_submission_state": "unknown",
        },
        headers=admin,
    )
    assert unconfirmed.status_code == 409
    assert unconfirmed.json()["detail"]["error_code"] == "manual_confirmation_required"
    assert repo.count_inflight() == 1

    released = client.post(
        "/api/video/resources/quarantine/release",
        json={
            "resource_key": "gpu-single-state", "expected_attempt_id": attempt["attempt_id"],
            "expected_submission_state": "unknown", "force": True,
        },
        headers=admin,
    )
    assert released.status_code == 200, released.text
    assert repo.count_inflight() == 0


def test_release_safe_rechecks_state_after_stale_prepared_snapshot(client, monkeypatch):
    repo = VideoDispatchRepo()
    owner = make_owner_key(f"safe-race-{uuid.uuid4().hex[:8]}")
    job = repo.enqueue_batch(
        owner=owner, batch_id="safe-race",
        jobs=[{
            "request_key": "safe-race", "item_id": "seg", "source_kind": "workflow",
            "execution_id": "exec-safe-race", "dispatch_mode": "auto", "profile_id": "p1",
            "snapshot_json": {"prompt": "demo"},
        }],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"], resource_key="gpu-race", instance_id="i-safe", boot_id="boot-safe"
    )
    repo.quarantine_slot(
        resource_key="gpu-race", reason="submit_unknown", only_with_attempt=True
    )
    stale = repo.list_quarantined()
    assert stale[0]["submission_state"] == "prepared"
    assert repo.record_submitting(attempt["attempt_id"])
    monkeypatch.setattr(VideoDispatchRepo, "list_quarantined", lambda self: stale)

    result = client.post(
        "/api/video/resources/quarantine/release-safe",
        json={"confirmed": True, "reason": "模拟 TOCTOU"},
        headers={"X-User-Login-Name": "admin"},
    )
    assert result.status_code == 200, result.text
    assert result.json()["released"] == []
    assert result.json()["skipped"][0]["reason"] == "submission_state_mismatch"
    assert repo.count_inflight() == 1
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "submitting"


def test_job_cancel_is_owner_scoped(client, monkeypatch):
    from types import SimpleNamespace

    repo = VideoDispatchRepo()
    owner = make_owner_key("alice")
    repo.enqueue_batch(
        owner=owner,
        batch_id="cancel-owner",
        jobs=[
            {
                "request_key": "cancel-owner",
                "item_id": "seg",
                "source_kind": "workflow",
                "execution_id": "exec-cancel",
                "dispatch_mode": "auto",
                "profile_id": "p1",
                "profile_revision": 1,
                "snapshot_json": {"members": ["i1"], "request": {"prompt": "p"}},
            }
        ],
        queue_timeout_seconds=60,
        max_queued_jobs=10,
    )
    job_id = repo.list_queued()[0]["job_id"]
    runtime = SimpleNamespace(
        service=SimpleNamespace(
            cancel_job=lambda job_id, transport_factory=None: {
                "state": "reconciling"
            }
        ),
        transport_factory=lambda instance, job: None,
    )
    monkeypatch.setattr(
        "core.video_dispatch_runtime.get_dispatch_runtime", lambda: runtime
    )
    assert client.post(
        f"/api/video/jobs/{job_id}/cancel", headers={"X-User-Login-Name": "bob"}
    ).status_code == 404
    response = client.post(
        f"/api/video/jobs/{job_id}/cancel", headers={"X-User-Login-Name": "alice"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "reconciling"

def test_stop_drain_resume_routes_use_runtime(client, monkeypatch):
    from types import SimpleNamespace

    calls = []

    def stop_all():
        calls.append("stop")
        return {"stopped_queued": 2, "dispatch_enabled": False}

    def resume_all():
        calls.append("resume")
        return {"dispatch_enabled": True}

    def drain(profile_id):
        calls.append(("drain", profile_id))
        return {"profile_id": profile_id, "draining": True, "stopped_queued": 1}

    runtime = SimpleNamespace(
        service=SimpleNamespace(
            stop_all=stop_all,
            resume_all=resume_all,
            drain_profile=drain,
            undrain_profile=lambda profile_id: {"profile_id": profile_id, "draining": False},
        )
    )
    monkeypatch.setattr(
        "core.video_dispatch_runtime.get_dispatch_runtime", lambda: runtime
    )
    admin = {"X-User-Login-Name": "admin"}
    assert client.post("/api/video/dispatch/stop", headers=admin).json()["dispatch_enabled"] is False
    assert client.post("/api/video/dispatch/resume", headers=admin).json()["dispatch_enabled"] is True
    body = client.post("/api/video/profiles/p1/drain", headers=admin).json()
    assert body["draining"] is True
    assert client.post("/api/video/profiles/p1/undrain", headers=admin).json()["draining"] is False
    assert calls == ["stop", "resume", ("drain", "p1")]

def test_default_recommendation_and_dispatchable_state(client, monkeypatch, tmp_path):
    path = _install(monkeypatch, tmp_path)
    snapshot = load_pool_config(path)
    values = _pool()
    values["video_dispatch"]["default_profiles"] = {"first_frame": "pool"}
    write_pool_config(path, values, expected_revision=snapshot.revision)
    owner = {"X-User-Login-Name": "owner"}
    before = client.get("/api/video/profiles", headers=owner).json()
    assert before["has_default_recommendation"] is True
    assert before["recommendation_reason"] == "default_not_ready"
    assert before["profiles"][0]["dispatchable"] is False

    _save_evidence(path)
    after = client.get("/api/video/profiles", headers=owner).json()
    assert after["recommendation_reason"] == "none"
    assert after["profiles"][0]["state"] == "ready"
    assert after["profiles"][0]["dispatchable"] is True

def test_profiles_aggregate_real_probe_observation(client, monkeypatch, tmp_path):
    from types import SimpleNamespace

    path = _install(monkeypatch, tmp_path)
    _save_evidence(path)
    fake_service = SimpleNamespace(
        stopped=False,
        draining_profiles=set(),
        draining_instances=set(),
        probe_service=SimpleNamespace(
            last_observation=lambda instance_id: (
                SimpleNamespace(state="busy", observed_at="2026-01-01T00:00:00Z"),
                time.time(),
            )
        ),
    )
    monkeypatch.setattr(
        "core.video_dispatch_runtime.get_dispatch_runtime",
        lambda: SimpleNamespace(service=fake_service),
    )
    payload = client.get(
        "/api/video/profiles", headers={"X-User-Login-Name": "owner"}
    ).json()
    observation = payload["profiles"][0]["observation"]
    assert observation["state"] == "busy"
    assert observation["coverage"] == "complete"
    assert observation["stale"] is False


def test_exclusive_sglang_can_qualify_without_metrics_but_shared_cannot(
    client, monkeypatch, tmp_path, caplog
):
    path = _install(monkeypatch, tmp_path)
    values = load_pool_config(path).data
    values["video_instances"][0]["probe"]["metrics_url"] = (
        "http://video-01.internal:30010/metrics"
    )
    write_pool_config(path, values)
    _qualification_probe(
        monkeypatch, state="unreachable", coverage="none", detail={"reason": "http_404"}
    )
    admin = {"X-User-Login-Name": "admin"}
    try:
        exclusive = client.post(
            "/api/video/instances/sglang-01/qualify",
            json={"exclusive_declaration": True},
            headers=admin,
        )
        assert exclusive.status_code == 200, exclusive.text
        assert exclusive.json()["evidence"]["checks"] == {
            "config": True,
            "probe": True,
            "metrics": True,
        }
        assert "metrics" in exclusive.json()["evidence"]["unverified"]
        assert "qualified without metrics" in caplog.text

        values["video_instances"][0]["access_mode"] = "shared"
        write_pool_config(path, values)
        shared = client.post(
            "/api/video/instances/sglang-01/qualify",
            json={"exclusive_declaration": True},
            headers=admin,
        )
        assert shared.status_code == 409
        assert shared.json()["detail"]["error_code"] == "readonly_check_failed"
        assert "metrics" in shared.json()["detail"]["missing"]
    finally:
        _clear_resource_state()


def test_resource_summary_reports_node_counts_and_quarantined(client, monkeypatch, tmp_path):
    from types import SimpleNamespace

    contract = {
        "task": "fl2va",
        "resolutions": ["768P"],
        "short_edge": 768,
        "ratios": ["16:9"],
        "duration": {"min": 4, "max": 15},
        "fps": [24],
    }

    def _inst(instance_id: str, resource_key: str, *, enabled: bool = True):
        return {
            "instance_id": instance_id,
            "model_id": "pool-model",
            "resource_key": resource_key,
            "access_mode": "exclusive",
            "enabled": enabled,
            "driver": "sglang_async",
            "probe": {
                "kind": "sglang_diffusion",
                "jobs_url": "http://video-01.internal:30010/v1/videos",
                "metrics_url": "http://video-01.internal:30010/metrics",
            },
        }

    data = {
        "video_dispatch": {
            "default_mode": "auto",
            "default_profiles": {},
            "queue_timeout_seconds": 3600,
            "max_queued_jobs": 1000,
            "max_running_jobs": 8,
        },
        "video_profiles": [
            {
                "id": "pool-a",
                "name": "池A",
                "instances": ["inst-idle", "inst-run", "inst-quar", "inst-drain"],
                "contracts": {"first_frame": contract},
            },
            {
                "id": "pool-b",
                "name": "池B",
                # inst-idle-dup 与 pool-a 共享 gpu-idle，验证全局按 resource_key 去重
                "instances": ["inst-idle-dup", "inst-unqualified"],
                "contracts": {"first_frame": contract},
            },
        ],
        "video_instances": [
            _inst("inst-idle", "gpu-idle"),
            _inst("inst-idle-dup", "gpu-idle"),
            _inst("inst-run", "gpu-run"),
            _inst("inst-quar", "gpu-quar"),
            _inst("inst-drain", "gpu-drain"),
            _inst("inst-unqualified", "gpu-unqualified"),
        ],
    }
    path = tmp_path / "video_profiles.yaml"
    write_pool_config(path, data)
    monkeypatch.setattr(settings, "VIDEO_PROFILES_FILE", str(path))
    monkeypatch.setattr(Config, "VIDEO_PROFILES_FILE", str(path))
    monkeypatch.setattr(settings, "VIDEO_DISPATCH_ENABLED", True)
    monkeypatch.setattr(Config, "VIDEO_DISPATCH_ENABLED", True)
    monkeypatch.setattr(
        Config,
        "CONFIG",
        {
            **Config.CONFIG,
            "api_providers": {"p": {"protocol": "sglang", "base_url": "http://video-01.internal"}},
            "custom_models": [{"id": "pool-model", "provider": "p", "types": ["video"]}],
        },
    )

    for inst_id, res_key in (
        ("inst-idle", "gpu-idle"),
        ("inst-idle-dup", "gpu-idle"),
        ("inst-run", "gpu-run"),
        ("inst-quar", "gpu-quar"),
        ("inst-drain", "gpu-drain"),
    ):
        _save_evidence(path, instance_id=inst_id, resource_key=res_key)

    repo = VideoDispatchRepo()
    owner = make_owner_key(f"summary-{uuid.uuid4().hex[:8]}")
    jobs = repo.enqueue_batch(
        owner=owner,
        batch_id=f"batch-{uuid.uuid4().hex[:8]}",
        jobs=[
            {
                "request_key": "rk-run",
                "item_id": "seg-1",
                "source_kind": "workflow",
                "execution_id": "exec-summary",
                "dispatch_mode": "auto",
                "profile_id": "pool-a",
                "snapshot_json": {"members": ["inst-run"], "request": {"prompt": "p"}},
            },
            {
                "request_key": "rk-quar",
                "item_id": "seg-2",
                "source_kind": "workflow",
                "execution_id": "exec-summary",
                "dispatch_mode": "auto",
                "profile_id": "pool-a",
                "snapshot_json": {"members": ["inst-quar"], "request": {"prompt": "p"}},
            },
            {
                "request_key": "rk-queued",
                "item_id": "seg-3",
                "source_kind": "workflow",
                "execution_id": "exec-summary",
                "dispatch_mode": "auto",
                "profile_id": "pool-a",
                "snapshot_json": {"members": ["inst-idle"], "request": {"prompt": "p"}},
            },
        ],
    ).jobs
    repo.reserve(
        job_id=jobs[0]["job_id"], resource_key="gpu-run", instance_id="inst-run", boot_id="boot-s"
    )
    repo.reserve(
        job_id=jobs[1]["job_id"], resource_key="gpu-quar", instance_id="inst-quar", boot_id="boot-s"
    )
    repo.quarantine_slot(resource_key="gpu-quar", reason="submit_unknown", only_with_attempt=True)

    fake_service = SimpleNamespace(
        stopped=False,
        draining_profiles=set(),
        draining_instances={"inst-drain"},
        probe_service=None,
    )
    monkeypatch.setattr(
        "core.video_dispatch_runtime.get_dispatch_runtime",
        lambda: SimpleNamespace(service=fake_service),
    )

    try:
        resp = client.get(
            "/api/video/resources/summary", headers={"X-User-Login-Name": "owner"}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # 全局按 resource_key 去重：gpu-idle(空闲) + gpu-run(运行中) + gpu-quar(隔离中) = 3；
        # gpu-drain 在排空中、gpu-unqualified 未过资格，均不计入 available。
        assert body["nodes"] == {
            "available": 3,
            "idle": 1,
            "running": 1,
            "quarantined": 1,
        }
        by_profile = {row["profile_id"]: row for row in body["by_profile"]}
        assert by_profile["pool-a"] == {
            "profile_id": "pool-a",
            "name": "池A",
            "state": "ready",
            "available": 3,
            "idle": 1,
            "running": 1,
            "quarantined": 1,
            "queued_jobs": 1,
        }
        assert by_profile["pool-b"] == {
            "profile_id": "pool-b",
            "name": "池B",
            "state": "ready",
            "available": 1,
            "idle": 1,
            "running": 0,
            "quarantined": 0,
            "queued_jobs": 0,
        }
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_resource_slots")
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = %s", (owner,))
                    cur.execute("DELETE FROM schema_meta WHERE key = %s", (ASYNC_CONFIRM_KEY,))
