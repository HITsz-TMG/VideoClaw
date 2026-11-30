"""7.x F8-A/B/C/E：8 用户同池/四池/零就绪/公平去重的真实调度服务测试（Fake transport）。"""
from __future__ import annotations

import threading
import time
import uuid
from collections import Counter
from typing import Any, Dict, List

from core.video_dispatch_service import (
    DispatchService,
    PollOutcome,
    SubmitOutcome,
)
from core.video_pool_config import compute_revision
from db.repositories.video_dispatch import VideoDispatchRepo


def _instance(instance_id: str, resource_key: str) -> Dict[str, Any]:
    return {
        "instance_id": instance_id,
        "model_id": f"model-{instance_id}",
        "resource_key": resource_key,
        "access_mode": "exclusive",
        "enabled": True,
        "driver": "vllm_omni",
        "probe": {"kind": "vllm_omni", "jobs_url": "", "metrics_url": "", "labels": {}},
    }


def _profile(profile_id: str, members: List[str]) -> Dict[str, Any]:
    return {
        "id": profile_id,
        "name": profile_id,
        "revision": 1,
        "instances": members,
        "enabled": True,
        "max_concurrency_per_execution": 2,
        "contracts": {
            "first_frame": {
                "task": "fl2va",
                "resolutions": ["720P"],
                "short_edge": 720,
                "ratios": ["16:9"],
                "duration": {"min": 4, "max": 15},
                "fps": [24],
            }
        },
    }


def _data(instances, profiles, max_running=8) -> Dict[str, Any]:
    return {
        "video_dispatch": {
            "default_mode": "auto",
            "default_profiles": {},
            "queue_timeout_seconds": 3600,
            "max_queued_jobs": 1000,
            "max_running_jobs": max_running,
        },
        "video_profiles": profiles,
        "video_instances": instances,
    }


def _qualify(repo: VideoDispatchRepo, data: Dict[str, Any]) -> None:
    from core.video_qualification import build_qualification_evidence

    for row in data["video_instances"]:
        repo.save_qualification(
            instance_id=row["instance_id"],
            resource_key=row["resource_key"],
            evidence=build_qualification_evidence(
                instance_id=row["instance_id"],
                resource_key=row["resource_key"],
                config_revision=compute_revision(data),
                boot_id="boot-f8",
                checks={"probe_ready": True},
                checked_by="admin",
                confirmed=True,
                checked_at=time.time(),
            ).to_dict(),
        )


def _service(data: Dict[str, Any]) -> DispatchService:
    repo = VideoDispatchRepo()
    return DispatchService(
        pool_loader=lambda: (data, compute_revision(data)),
        repo=repo,
        boot_id="boot-f8",
        blocked_models_provider=lambda _data: set(),
        sleep=lambda _seconds: None,
    )


class _Remote:
    def __init__(self) -> None:
        self.submits: List[str] = []
        self.lock = threading.Lock()
        self.completed = set()

    def factory(self, instance, job):
        return _Transport(self, instance, job)


class _Transport:
    def __init__(self, remote: _Remote, instance, job) -> None:
        self.remote = remote
        self.instance = instance
        self.job = job

    def submit(self, *, job, instance, grant):
        with self.remote.lock:
            self.remote.submits.append(str(job["job_id"]))
            return SubmitOutcome("accepted", remote_job_id=f"r-{len(self.remote.submits)}")

    def poll(self, *, attempt, instance, job):
        if str(attempt.get("attempt_id")) in self.remote.completed:
            return PollOutcome("success")
        return PollOutcome("pending")

    def download(self, *, attempt, instance, job):
        path = f"/tmp/{attempt['remote_job_id']}.mp4"
        with open(path, "wb") as stream:
            stream.write(b"f8-video")
        return {"save_path": path}

    def cancel(self, *, attempt, instance, job):
        return True

    def close(self):
        return None


def _enqueue(service: DispatchService, owner: str, count: int = 1, profile_id: str = "p1", execution_id: str = "") -> None:
    batch_id = f"b-{owner}-{uuid.uuid4().hex[:6]}"
    jobs = [
        {
            "request_key": batch_id,
            "item_id": f"i-{index}",
            "source_kind": "workflow",
            "source_id": f"s-{owner}",
            "execution_id": execution_id or batch_id,
            "dispatch_mode": "auto",
            "profile_id": profile_id,
            "profile_revision": 1,
            "snapshot_json": {
                "mode": "first_frame",
                "members": [m for p in service.runtime().profiles.values() if p.profile_id == profile_id for m in p.members],
                "enable_concurrency": True,
                "max_concurrency_per_execution": 2,
                "request": {"prompt": "x"},
            },
        }
        for index in range(count)
    ]
    service.enqueue_batch(
        owner=owner, batch_id=batch_id, jobs=jobs,
        queue_timeout_seconds=3600, max_queued_jobs=1000,
    )


def test_f8a_eight_owners_two_slots_wait_fairly():
    barrier = threading.Barrier(8)
    data = _data([_instance("i1", "gpu-1"), _instance("i2", "gpu-2")], [_profile("p1", ["i1", "i2"])])
    service = _service(data)
    _qualify(service._repo, data)
    def submit(owner):
        barrier.wait()
        _enqueue(service, owner, 2)
    threads = [threading.Thread(target=submit, args=(f"u{index}",)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    remote = _Remote()
    report = service.dispatch_once(remote.factory)
    assert report.posts == 2
    assert len(remote.submits) == 2
    assert service._repo.count_queued() == 14
    active = service._repo.list_active_attempts()
    assert len({row["resource_key"] for row in active}) == 2
    assert len({row["owner"] for row in active}) == 2


def test_f8b_four_pools_use_eight_slots_and_one_owner_result_each():
    instances = []
    profiles = []
    for pool in range(4):
        ids = [f"i{pool}a", f"i{pool}b"]
        instances.extend([_instance(ids[0], f"gpu-{ids[0]}"), _instance(ids[1], f"gpu-{ids[1]}")])
        profiles.append(_profile(f"p{pool}", ids))
    data = _data(instances, profiles)
    service = _service(data)
    _qualify(service._repo, data)
    for index in range(8):
        _enqueue(service, f"u{index}", 1, profile_id=f"p{index % 4}")
    remote = _Remote()
    report = service.dispatch_once(remote.factory)
    assert report.posts == 8
    assert len(remote.submits) == 8
    assert service._repo.count_queued() == 0
    jobs = [service._repo.get_job(row["job_id"]) for row in service._repo.list_jobs_by_states(("remote_queued", "running"))]
    assert Counter((row["owner"], row["execution_id"]) for row in jobs) == Counter(
        (f"u{index}", f"b-u{index}-{row['batch_id'].split('-')[-1]}") for index, row in enumerate(jobs))


def test_f8c_zero_ready_is_rejected_before_enqueue(monkeypatch):
    from types import SimpleNamespace
    from api.routers.workflow import _preflight_auto_video_pool
    data = _data([_instance("i1", "gpu-1")], [_profile("p1", ["i1"])])
    service = _service(data)
    monkeypatch.setattr("core.video_dispatch_runtime.get_dispatch_runtime", lambda: SimpleNamespace(service=service))
    before = service._repo.count_queued()
    for index in range(8):
        try:
            _preflight_auto_video_pool("video_generation", {"video_generation_mode": "first_frame"})
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 409
        else:
            raise AssertionError("零就绪预检必须拒绝")
    assert service._repo.count_queued() == before
    assert service._repo.active_resource_keys() == set()


def test_f8e_cross_round_owner_and_session_fairness():
    data = _data(
        [_instance("i1", "gpu-1"), _instance("i2", "gpu-2"), _instance("i3", "gpu-3"), _instance("i4", "gpu-4")],
        [_profile("p1", ["i1", "i2", "i3", "i4"])],
    )
    service = _service(data)
    _qualify(service._repo, data)
    for index in range(8):
        _enqueue(service, f"u{index}", 1)
    remote = _Remote()
    service.dispatch_once(remote.factory)
    owners = [service._repo.get_job(job_id)["owner"] for job_id in remote.submits]
    assert len(owners) == 4
    assert len(set(owners)) == 4
    active_ids = {row["attempt_id"] for row in service._repo.list_active_attempts()}
    assert len(active_ids) == 4
    remote.completed.update(active_ids)
    reconciled = service.reconcile_once(remote.factory)
    assert reconciled.completed == 4, (reconciled.events, [(row["attempt_id"], row["postprocess_state"], row["submission_state"], row.get("slot_token")) for row in service._repo.list_active_attempts()])
    assert service._repo.count_inflight() == 0
    second = service.dispatch_once(remote.factory)
    assert second.posts == 4
    owners2 = [service._repo.get_job(job_id)["owner"] for job_id in remote.submits[4:]]
    assert set(owners2).isdisjoint(owners)
    assert len(set(owners2)) == 4

    # 同owner两会话：第一轮后下一轮必须换另一个source。
    small = _data([_instance("if1", "gpu-fair")], [_profile("pf1", ["if1"])])
    fair = _service(small)
    _qualify(fair._repo, small)
    for source in ("session-a", "session-b"):
        jobs = [{"request_key": source, "item_id": "i", "source_kind": "workflow", "source_id": source,
                 "execution_id": source, "dispatch_mode": "auto", "profile_id": "pf1", "profile_revision": 1,
                 "snapshot_json": {"mode": "first_frame", "members": ["if1"], "request": {"prompt": "x"}}}]
        fair.enqueue_batch(owner="same", batch_id=source, jobs=jobs, queue_timeout_seconds=60, max_queued_jobs=10)
    r1 = _Remote()
    baseline_inflight = fair._repo.count_inflight()
    fair.dispatch_once(r1.factory)
    first_source = fair._repo.get_job(r1.submits[0])["source_id"]
    fair_attempts = [row for row in fair._repo.list_active_attempts() if row["profile_id"] == "pf1"]
    r1.completed.update(row["attempt_id"] for row in fair_attempts)
    reconciled = fair.reconcile_once(r1.factory)
    assert reconciled.completed == 1, reconciled.events
    assert fair._repo.count_inflight() == baseline_inflight
    fair.dispatch_once(r1.factory)
    assert fair._repo.get_job(r1.submits[1])["source_id"] != first_source


def test_f8d_temporary_drain_preserves_queue_and_deadline():
    data = _data([_instance("i1", "gpu-1")], [_profile("p1", ["i1"])])
    service = _service(data)
    _qualify(service._repo, data)
    for index in range(8):
        _enqueue(service, f"u{index}", 1)
    before = {row["job_id"]: row["queue_deadline_at"] for row in service._repo.list_queued()}
    result = service.drain_profile("p1")
    assert result["stopped_queued"] == 0
    remote = _Remote()
    report = service.dispatch_once(remote.factory)
    assert report.posts == 0
    assert service._repo.count_queued() == 8
    assert service._repo.active_resource_keys() == set()
    assert all(row["queue_deadline_at"] == before[row["job_id"]] for row in service._repo.list_queued())
    assert all(service.job_phase(row["job_id"]) == "waiting_pool_unavailable" for row in service._repo.list_queued())
    service.undrain_profile("p1")
    assert service.dispatch_once(remote.factory).posts == 1
    data["video_profiles"][0]["enabled"] = False
    service.fail_profile_queued("p1")
    assert service._repo.count_queued() == 0
    assert all(row["error_json"]["error_code"] == "pool_unavailable" for row in service._repo.list_jobs_by_states(("failed",)))
