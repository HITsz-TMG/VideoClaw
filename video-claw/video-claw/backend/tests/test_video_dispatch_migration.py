"""003/006视频调度迁移：幂等、持久回执及业务删除不解除槽位。"""
from __future__ import annotations

import time
import uuid
from pathlib import Path

import pytest
from psycopg import errors

from db import database


def _now_ms() -> int:
    return int(time.time() * 1000)


def test_006_closes_legacy_downloading_jobs_with_attempts():
    database.init_db()
    suffix = uuid.uuid4().hex[:10]
    cases = [(f"legacy-failed-{suffix}", False, "failed"),
             (f"legacy-cancelled-{suffix}", True, "cancelled")]
    sql = (Path(database.__file__).parent / "migrations" / "006_video_dispatch_recovery.sql").read_text(encoding="utf-8")
    try:
        with database.transaction() as conn:
            for job_id, cancel_requested, _expected in cases:
                conn.execute(
                    "INSERT INTO video_dispatch_jobs("
                    "job_id, owner, batch_id, source_kind, execution_id, item_id, "
                    "request_key, dispatch_mode, state, cancel_requested, accepted_at, queue_deadline_at"
                    ") VALUES (%s, %s, %s, 'workflow', %s, 'item-1', %s, 'auto', 'downloading', %s, %s, %s)",
                    (job_id, "owner-a", f"batch-{job_id}", job_id, f"req-{job_id}",
                     cancel_requested, _now_ms(), _now_ms() + 3600_000),
                )
                conn.execute(
                    "INSERT INTO video_dispatch_attempts("
                    "attempt_id, job_id, attempt_no, instance_id, resource_key, submission_state, postprocess_state"
                    ") VALUES (%s, %s, 1, 'sglang-01', %s, 'terminal', 'none')",
                    (f"attempt-{job_id}", job_id, f"gpu-{job_id}"),
                )

        first = {}
        for run in range(2):
            with database.transaction() as conn:
                conn.execute(sql)
            with database.get_pool().connection() as conn:
                for job_id, _cancel, expected in cases:
                    row = conn.execute(
                        "SELECT j.state, j.error_json, a.postprocess_state, a.completion_json "
                        "FROM video_dispatch_jobs j JOIN video_dispatch_attempts a ON a.job_id = j.job_id "
                        "WHERE j.job_id = %s",
                        (job_id,),
                    ).fetchone()
                    assert row["state"] == expected
                    assert row["error_json"]["error_code"] == "legacy_download_without_receipt"
                    assert row["postprocess_state"] == "needs_review"
                    assert row["completion_json"]["reason"] == "legacy_download_without_receipt"
                    if run:
                        assert row["error_json"] == first[job_id]["error_json"]
                    else:
                        first[job_id] = dict(row)
        # 006 的直接重入会把版本号写回 6；随后重入 007，模拟最终迁移集合。
        sql_007 = (Path(database.__file__).parent / "migrations" / "007_video_dispatch_attempt_isolation.sql").read_text(encoding="utf-8")
        with database.transaction() as conn:
            conn.execute(sql_007)
    finally:
        with database.transaction() as conn:
            for job_id, _cancel, _expected in cases:
                conn.execute("DELETE FROM video_dispatch_jobs WHERE job_id = %s", (job_id,))


def test_migration_is_idempotent_and_does_not_release_slots():
    database.init_db()
    database.init_db()
    # 前一测试会直接重入 006；再重入 007 验证新迁移幂等且恢复最终版本号。
    sql_007 = (Path(database.__file__).parent / "migrations" / "007_video_dispatch_attempt_isolation.sql").read_text(encoding="utf-8")
    with database.transaction() as conn:
        conn.execute(sql_007)

    with database.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            )
            assert cur.fetchone()["value"] == "7"
            cur.execute(
                "SELECT COUNT(*) AS count FROM schema_migrations WHERE name = %s",
                ("003_video_dispatch.sql",),
            )
            assert cur.fetchone()["count"] == 1
            cur.execute("SELECT COUNT(*) AS count FROM schema_migrations WHERE name = %s", ("006_video_dispatch_recovery.sql",))
            assert cur.fetchone()["count"] == 1
            cur.execute("SELECT completion_json, postprocess_state, next_retry_at FROM video_dispatch_attempts LIMIT 0")

    suffix = uuid.uuid4().hex[:10]
    job_id = f"job-{suffix}"
    attempt_id = f"attempt-{suffix}"
    resource_key = f"gpu-{suffix}"
    session_id = f"session-{suffix}"
    now = _now_ms()

    try:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sessions(session_id, owner, status, created_at, updated_at) "
                        "VALUES (%s, %s, 'running', %s, %s)",
                        (session_id, "owner-a", now, now),
                    )
                    cur.execute(
                        "INSERT INTO video_dispatch_jobs("
                        "job_id, owner, batch_id, source_kind, execution_id, item_id, "
                        "request_key, dispatch_mode, accepted_at, queue_deadline_at"
                        ") VALUES (%s, %s, %s, 'workflow', %s, 'item-1', %s, 'auto', %s, %s)",
                        (job_id, "owner-a", f"batch-{suffix}", session_id, f"req-{suffix}", now, now + 3600_000),
                    )
                    cur.execute(
                        "INSERT INTO video_dispatch_attempts("
                        "attempt_id, job_id, attempt_no, instance_id, resource_key"
                        ") VALUES (%s, %s, 1, 'sglang-01', %s)",
                        (attempt_id, job_id, resource_key),
                    )
                    cur.execute(
                        "INSERT INTO video_resource_slots(resource_key, active_attempt_id, token) "
                        "VALUES (%s, %s, %s)",
                        (resource_key, attempt_id, "token-1"),
                    )

        sql = (Path(database.__file__).parent / "migrations" / "006_video_dispatch_recovery.sql").read_text(encoding="utf-8")
        for _ in range(2):
            with database.transaction() as conn:
                conn.execute(sql)
                row = conn.execute("SELECT active_attempt_id FROM video_resource_slots WHERE resource_key = %s", (resource_key,)).fetchone()
                assert row["active_attempt_id"] == attempt_id
        sql_007 = (Path(database.__file__).parent / "migrations" / "007_video_dispatch_attempt_isolation.sql").read_text(encoding="utf-8")
        with database.transaction() as conn:
            conn.execute(sql_007)

        with database.get_pool().connection() as conn:
            with pytest.raises(errors.UniqueViolation):
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO video_dispatch_attempts("
                            "attempt_id, job_id, attempt_no, instance_id, resource_key"
                            ") VALUES (%s, %s, 1, 'sglang-01', %s)",
                            (f"attempt-dup-{suffix}", job_id, resource_key),
                        )

        # 业务会话删除没有外键连到调度账本，槽位必须保留。
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM sessions WHERE session_id = %s", (session_id,))
                    cur.execute(
                        "SELECT active_attempt_id FROM video_resource_slots WHERE resource_key = %s",
                        (resource_key,),
                    )
                    assert cur.fetchone()["active_attempt_id"] == attempt_id

        # 直接删 job 会级联 attempt，但槽位 RESTRICT 必须阻止这次删除。
        with database.get_pool().connection() as conn:
            with pytest.raises(errors.ForeignKeyViolation):
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            "DELETE FROM video_dispatch_jobs WHERE job_id = %s", (job_id,)
                        )
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT active_attempt_id FROM video_resource_slots WHERE resource_key = %s",
                        (resource_key,),
                    )
                    assert cur.fetchone()["active_attempt_id"] == attempt_id
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM video_resource_slots WHERE resource_key = %s", (resource_key,)
                    )
                    cur.execute(
                        "DELETE FROM video_dispatch_jobs WHERE job_id = %s", (job_id,)
                    )
                    cur.execute("DELETE FROM sessions WHERE session_id = %s", (session_id,))
