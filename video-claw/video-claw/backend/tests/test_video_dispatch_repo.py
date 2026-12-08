"""调度队列表：原子入队、幂等、冲突与容量。"""
from __future__ import annotations

import threading
import uuid

import pytest
from psycopg import errors

from config import settings
from core.identity import owner_key
from core.object_operations import ObjectCleanupWorker
from db import database
from db.repositories.operations import ObjectOperationRepo
from db.repositories.video_dispatch import (
    DispatchConflict,
    QueueFull,
    SlotBusy,
    VideoDispatchRepo,
)
from storage import get_storage


@pytest.fixture(autouse=True)
def clean_dispatch_jobs():
    with database.get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DELETE FROM video_resource_slots")
                cur.execute("DELETE FROM video_dispatch_jobs")
    yield
    with database.get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DELETE FROM video_resource_slots")
                cur.execute("DELETE FROM video_dispatch_jobs")


@pytest.fixture
def owner():
    return f"repo-{uuid.uuid4().hex[:8]}"


def _job(request_key: str, item_id: str, **snapshot):
    return {
        "request_key": request_key,
        "item_id": item_id,
        "source_kind": "workflow",
        "execution_id": f"exec-{request_key}",
        "dispatch_mode": "auto",
        "profile_id": "h3-fl2va",
        "profile_revision": 1,
        "snapshot_json": {"prompt": "demo", **snapshot},
    }


def test_batch_enqueue_and_same_input_is_idempotent(owner: str):
    repo = VideoDispatchRepo()
    jobs = [_job("req-1", "item-1"), _job("req-1", "item-2")]

    first = repo.enqueue_batch(owner=owner, batch_id="batch-1", jobs=jobs)
    assert first.created == 2
    assert len(first.jobs) == 2
    assert {row["state"] for row in first.jobs} == {"queued"}
    first_ids = sorted(row["job_id"] for row in first.jobs)

    again = repo.enqueue_batch(owner=owner, batch_id="batch-1", jobs=jobs)
    assert again.created == 0
    assert again.idempotent is True
    assert sorted(row["job_id"] for row in again.jobs) == first_ids
    assert repo.count_queued() >= 2


def test_same_key_different_input_conflicts(owner: str):
    repo = VideoDispatchRepo()
    repo.enqueue_batch(owner=owner, batch_id="batch-1", jobs=[_job("req-1", "item-1")])

    with pytest.raises(DispatchConflict):
        repo.enqueue_batch(
            owner=owner,
            batch_id="batch-1",
            jobs=[_job("req-1", "item-1", prompt="changed")],
        )

    with database.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM video_dispatch_jobs WHERE owner = %s", (owner,))
            assert cur.fetchone()["count"] == 1


def test_capacity_rejects_whole_batch(owner: str):
    repo = VideoDispatchRepo()
    with pytest.raises(QueueFull):
        repo.enqueue_batch(
            owner=owner,
            batch_id="batch-1",
            jobs=[_job("req-1", "item-1"), _job("req-1", "item-2")],
            max_queued_jobs=1,
        )
    with database.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM video_dispatch_jobs WHERE owner = %s", (owner,))
            assert cur.fetchone()["count"] == 0


def test_database_error_rolls_back_whole_batch(owner: str):
    repo = VideoDispatchRepo()
    first = repo.enqueue_batch(owner=owner, batch_id="batch-1", jobs=[_job("req-1", "item-1")])
    existing_job_id = first.jobs[0]["job_id"]

    new_job = _job("req-2", "item-2")
    new_job["job_id"] = "new-job-id"
    conflicting = _job("req-2", "item-3")
    conflicting["job_id"] = existing_job_id
    with pytest.raises(errors.UniqueViolation):
        repo.enqueue_batch(owner=owner, batch_id="batch-2", jobs=[new_job, conflicting])

    with database.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM video_dispatch_jobs WHERE owner = %s", (owner,))
            assert cur.fetchone()["count"] == 1


def test_duplicate_item_key_rolls_back_before_insert(owner: str):
    repo = VideoDispatchRepo()
    duplicate = [_job("req-1", "item-1"), _job("req-1", "item-1")]
    with pytest.raises(ValueError):
        repo.enqueue_batch(owner=owner, batch_id="batch-1", jobs=duplicate)
    assert repo.count_queued() == 0


def test_delete_waits_for_enqueue_lock_and_then_rejects_new_job(owner: str, monkeypatch):
    """确定性交错：入队先持锁，DELETE 必须等待，随后看到新 job 并拒绝删除。"""
    repo = VideoDispatchRepo()
    record_id = f"record-{uuid.uuid4().hex[:8]}"
    job = _job("req-delete-race", "video")
    job.update({
        "source_kind": "sandbox", "source_id": record_id, "execution_id": record_id,
    })
    enqueue_entered = threading.Event()
    enqueue_release = threading.Event()
    delete_started = threading.Event()
    delete_done = threading.Event()
    errors = []
    delete_result = []
    original_load = VideoDispatchRepo._load_existing

    def paused_load(self, cur, owner_arg, prepared):
        enqueue_entered.set()
        if not enqueue_release.wait(5):
            raise TimeoutError("test did not release enqueue lock")
        return original_load(self, cur, owner_arg, prepared)

    def enqueue():
        try:
            repo.enqueue_batch(owner=owner, batch_id="batch-delete-race", jobs=[job])
        except BaseException as exc:  # 线程异常必须回传，不能静默假绿
            errors.append(exc)

    def delete():
        delete_started.set()
        try:
            delete_result.append(repo.delete_sandbox_history_record(
                record_id=record_id, owner_login="alice", owner_key=owner,
                before_delete=lambda _cur: (_ for _ in ()).throw(
                    AssertionError("in-progress job must not reach record deletion")
                ),
            ))
        except BaseException as exc:
            errors.append(exc)
        finally:
            delete_done.set()

    monkeypatch.setattr(VideoDispatchRepo, "_load_existing", paused_load)
    enqueue_thread = threading.Thread(target=enqueue, daemon=True)
    delete_thread = threading.Thread(target=delete, daemon=True)
    enqueue_thread.start()
    assert enqueue_entered.wait(5)
    delete_thread.start()
    assert delete_started.wait(5)
    assert not delete_done.wait(0.25), "DELETE 未等待入队 advisory lock"
    enqueue_release.set()
    enqueue_thread.join(5)
    delete_thread.join(5)
    assert not enqueue_thread.is_alive() and not delete_thread.is_alive()
    assert errors == []
    assert delete_result == ["in_progress"]
    assert repo.get_job(repo.list_queued()[0]["job_id"])["source_id"] == record_id


@pytest.mark.parametrize("sibling_state", ["prepared", "retained"])
def test_abandon_publication_operations_is_attempt_scoped_for_shared_execution(sibling_state):
    repo = VideoDispatchRepo()
    source_id = f"shared-{uuid.uuid4().hex[:8]}"
    jobs = []
    for item in ("one", "two"):
        job = _job("req-shared", item)
        job.update({"source_kind": "sandbox", "source_id": source_id, "execution_id": source_id})
        jobs.append(job)
    accepted = repo.enqueue_batch(owner="owner-key", batch_id="batch-shared", jobs=jobs)
    attempts = [
        repo.reserve(job_id=row["job_id"], resource_key=f"gpu-{index}", instance_id=f"i-{index}", boot_id="boot")
        for index, row in enumerate(accepted.jobs)
    ]
    operations_repo = ObjectOperationRepo()
    operation_ids = [
        operations_repo.register_prepared(
            owner="alice", target_kind="minio", bucket=settings.STORAGE_BUCKET,
            object_key=f"tests-attempt/{uuid.uuid4().hex}.bin", domain="sandbox",
            resource_id=source_id, execution_id=source_id, attempt_id=attempt["attempt_id"],
            boot_id="boot", reason="publish",
        )
        for attempt in attempts
    ]
    first, second = operation_ids
    if sibling_state == "retained":
        with database.transaction() as conn:
            with conn.cursor() as cur:
                assert operations_repo.mark_retained([second], cur=cur) == 1
    assert [row["operation_id"] for row in operations_repo.list_publication_operations(
        attempt_id=str(attempts[0]["attempt_id"]),
    )] == [first]
    operations_repo.abandon_publication_operations(attempt_id=str(attempts[0]["attempt_id"]))
    assert operations_repo.get(first)["state"] == "delete_pending"
    assert operations_repo.get(second)["state"] == sibling_state


def test_cleanup_recovery_guard_is_attempt_scoped_for_shared_execution(tmp_path):
    repo = VideoDispatchRepo()
    source_id = f"guard-{uuid.uuid4().hex[:8]}"
    jobs = []
    for item in ("one", "two"):
        job = _job("req-guard", item)
        job.update({"source_kind": "sandbox", "source_id": source_id, "execution_id": source_id})
        jobs.append(job)
    accepted = repo.enqueue_batch(owner=owner_key("alice"), batch_id="batch-guard", jobs=jobs)
    attempts = [
        repo.reserve(job_id=row["job_id"], resource_key=f"gpu-{index}", instance_id=f"i-{index}", boot_id="boot-old")
        for index, row in enumerate(accepted.jobs)
    ]
    operations_repo = ObjectOperationRepo()
    operation_ids = []
    object_keys = []
    for attempt in attempts:
        key = f"tests-guard/{uuid.uuid4().hex}.bin"
        source = tmp_path / f"{len(object_keys)}.bin"
        source.write_bytes(b"guard")
        get_storage().upload(str(source), key, "application/octet-stream", bucket=settings.STORAGE_BUCKET)
        object_keys.append(key)
        operation_ids.append(operations_repo.register_prepared(
            owner="alice", target_kind="minio", bucket=settings.STORAGE_BUCKET, object_key=key,
            domain="sandbox", resource_id=source_id, execution_id=source_id,
            attempt_id=attempt["attempt_id"], boot_id="boot-old", reason="publish",
        ))
    with database.transaction() as conn:
        conn.execute(
            "UPDATE video_dispatch_attempts SET postprocess_state='publish_pending', "
            "completion_json='{\"publication_intent\": true}'::jsonb WHERE attempt_id = %s",
            (str(attempts[0]["attempt_id"]),),
        )
    eligible = operations_repo.list_eligible("boot-new", limit=100)
    assert {str(item["operation_id"]) for item in eligible} >= set(operation_ids), [
        operations_repo.get(operation_id) for operation_id in operation_ids
    ]
    counts = ObjectCleanupWorker(boot_id="boot-new").run_once()
    assert counts["deferred"] >= 1 and counts["deleted"] >= 1, counts
    assert operations_repo.get(operation_ids[0])["state"] == "prepared"
    assert operations_repo.get(operation_ids[1])["state"] == "done"
    assert get_storage().stat(object_keys[0], bucket=settings.STORAGE_BUCKET) is not None
    assert get_storage().stat(object_keys[1], bucket=settings.STORAGE_BUCKET) is None


def test_reserve_is_exclusive_and_old_token_cannot_release(owner: str):
    repo = VideoDispatchRepo()
    jobs = repo.enqueue_batch(
        owner=owner,
        batch_id="batch-1",
        jobs=[_job("req-1", "item-1"), _job("req-1", "item-2")],
    ).jobs
    first, second = jobs[0], jobs[1]

    attempt = repo.reserve(
        job_id=first["job_id"],
        resource_key="gpu-1",
        instance_id="sglang-01",
        boot_id="boot-1",
    )
    assert attempt["token"]
    assert repo.count_inflight() == 1

    with database.get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE video_dispatch_attempts SET submission_state = 'unknown' "
                    "WHERE attempt_id = %s",
                    (attempt["attempt_id"],),
                )
    assert repo.count_inflight() == 1

    with pytest.raises(SlotBusy):
        repo.reserve(
            job_id=second["job_id"],
            resource_key="gpu-1",
            instance_id="sglang-02",
        )

    assert repo.heartbeat(
        resource_key="gpu-1",
        attempt_id=attempt["attempt_id"],
        token="wrong-token",
    ) is False
    assert repo.heartbeat(
        resource_key="gpu-1",
        attempt_id=attempt["attempt_id"],
        token=attempt["token"],
    ) is True

    assert repo.release(
        resource_key="gpu-1",
        attempt_id=attempt["attempt_id"],
        token="wrong-token",
    ) is False
    assert repo.release(
        resource_key="gpu-1",
        attempt_id=attempt["attempt_id"],
        token=attempt["token"],
    ) is True
    assert repo.count_inflight() == 0

    second_attempt = repo.reserve(
        job_id=second["job_id"],
        resource_key="gpu-1",
        instance_id="sglang-02",
    )
    assert second_attempt["attempt_id"] != attempt["attempt_id"]
    assert repo.release(
        resource_key="gpu-1",
        attempt_id=attempt["attempt_id"],
        token=attempt["token"],
    ) is False
    assert repo.release(
        resource_key="gpu-1",
        attempt_id=second_attempt["attempt_id"],
        token=second_attempt["token"],
    ) is True


def test_concurrent_reserve_only_one_wins(owner: str):
    repo = VideoDispatchRepo()
    jobs = repo.enqueue_batch(
        owner=owner,
        batch_id="batch-1",
        jobs=[_job("req-1", "item-1"), _job("req-1", "item-2")],
    ).jobs
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        barrier.wait()
        try:
            repo.reserve(
                job_id=jobs[index]["job_id"],
                resource_key="gpu-1",
                instance_id=f"sglang-0{index + 1}",
            )
            result = "reserved"
        except SlotBusy:
            result = "busy"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["busy", "reserved"]
    assert repo.count_inflight() == 1


def test_concurrent_enqueue_respects_capacity(owner: str):
    repo = VideoDispatchRepo()
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        barrier.wait()
        try:
            repo.enqueue_batch(
                owner=owner,
                batch_id=f"batch-{index}",
                jobs=[_job(f"req-{index}", "item-1")],
                max_queued_jobs=1,
            )
            result = "ok"
        except QueueFull:
            result = "full"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["full", "ok"]
    with database.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM video_dispatch_jobs WHERE owner = %s", (owner,))
            assert cur.fetchone()["count"] == 1


def test_release_quarantine_single_winner_and_attempt_mismatch(owner: str):
    repo = VideoDispatchRepo()
    job = repo.enqueue_batch(
        owner=owner,
        batch_id="release-race",
        jobs=[_job("release-race", "seg")],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"],
        resource_key="gpu-release",
        instance_id="sglang-01",
        boot_id="boot-old",
    )
    repo.quarantine_slot(
        resource_key="gpu-release", reason="submit_unknown", only_with_attempt=True
    )
    with pytest.raises(Exception) as missing_state:
        repo.release_quarantine(
            resource_key="gpu-release",
            released_by="admin",
            expected_attempt_id=attempt["attempt_id"],
        )
    assert getattr(missing_state.value, "code", "") == "expected_submission_state_required"
    with pytest.raises(Exception) as mismatch:
        repo.release_quarantine(
            resource_key="gpu-release",
            released_by="admin",
            expected_attempt_id="not-the-attempt",
            expected_submission_state="prepared",
        )
    assert getattr(mismatch.value, "code", "") == "attempt_mismatch"
    assert repo.count_inflight() == 1

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def release_once():
        barrier.wait()
        try:
            results.append(
                repo.release_quarantine(
                    resource_key="gpu-release",
                    released_by="admin",
                    expected_attempt_id=attempt["attempt_id"],
                    expected_submission_state="prepared",
                )
            )
        except Exception as exc:  # noqa: BLE001 - 并发冲突是允许的结果
            errors.append(exc)

    threads = [threading.Thread(target=release_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert all(not thread.is_alive() for thread in threads)
    assert len([item for item in results if item]) == 1
    assert repo.count_inflight() == 0


def test_startup_recovery_quarantines_without_releasing(owner: str):
    repo = VideoDispatchRepo()
    job = repo.enqueue_batch(
        owner=owner,
        batch_id="batch-1",
        jobs=[_job("req-1", "item-1")],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"],
        resource_key="gpu-1",
        instance_id="sglang-01",
        boot_id="boot-old",
    )
    repo.mark_attempt_unknown(attempt_id=attempt["attempt_id"], reason="test")

    assert repo.recover_startup(boot_id="boot-new") == 1
    with database.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT active_attempt_id, quarantine_reason FROM video_resource_slots "
                "WHERE resource_key = 'gpu-1'"
            )
            slot = cur.fetchone()
    assert slot["active_attempt_id"] == attempt["attempt_id"]
    assert slot["quarantine_reason"] == "boot_changed"
    assert repo.count_inflight() == 1
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "unknown"
    assert repo.recover_startup(boot_id="boot-new") == 0
