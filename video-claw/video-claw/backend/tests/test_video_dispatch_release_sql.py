"""隔离槽 SQL 兜底的正反例：校验失败必须回滚，不清理槽。"""
from __future__ import annotations

import uuid

import pytest

from db import database
from db.repositories.video_dispatch import VideoDispatchRepo


SQL = """
DO $$
DECLARE
  v_resource_key text := '{resource_key}';
  v_attempt_id text := '{attempt_id}';
  v_slot record;
  v_attempt record;
BEGIN
  SELECT s.resource_key, s.active_attempt_id, s.quarantine_reason
    INTO v_slot
    FROM video_resource_slots s
    JOIN video_dispatch_attempts a
      ON a.attempt_id = s.active_attempt_id
   WHERE s.resource_key = v_resource_key
     AND s.active_attempt_id = v_attempt_id
   FOR UPDATE OF s, a;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'target slot/attempt not found';
  END IF;
  IF v_slot.quarantine_reason IS NULL THEN
    RAISE EXCEPTION 'slot is not quarantined';
  END IF;
  SELECT job_id, submission_state, remote_job_id
    INTO v_attempt
    FROM video_dispatch_attempts
   WHERE attempt_id = v_attempt_id
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'attempt not found';
  END IF;
  IF v_attempt.remote_job_id IS NOT NULL THEN
    RAISE EXCEPTION 'remote_job_id is present';
  END IF;
  IF v_attempt.submission_state IS NULL
     OR v_attempt.submission_state NOT IN ('prepared', 'unknown') THEN
    RAISE EXCEPTION 'submission_state is not releasable';
  END IF;
  UPDATE video_dispatch_attempts
     SET submission_state = 'terminal',
         finished_at = (EXTRACT(EPOCH FROM clock_timestamp()) * 1000)::bigint,
         error_json = '{"reason":"admin_sql_released"}'::jsonb
   WHERE attempt_id = v_attempt_id
     AND submission_state = v_attempt.submission_state;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'attempt state changed';
  END IF;
  UPDATE video_dispatch_jobs
     SET state = 'failed',
         error_json = '{"error_code":"admin_sql_released"}'::jsonb
   WHERE job_id = v_attempt.job_id
     AND state NOT IN ('succeeded', 'cancelled');
  UPDATE video_resource_slots
     SET active_attempt_id = NULL,
         token = NULL,
         boot_id = NULL,
         heartbeat_at = NULL,
         quarantine_reason = NULL
   WHERE resource_key = v_resource_key
     AND active_attempt_id = v_attempt_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'slot attempt changed';
  END IF;
END $$;
"""


def _setup(repo: VideoDispatchRepo, *, state: str, remote: str | None = None):
    owner = f"sql-{uuid.uuid4().hex[:8]}"
    key = f"gpu-{uuid.uuid4().hex[:8]}"
    job = repo.enqueue_batch(
        owner=owner,
        batch_id=key,
        jobs=[
            {
                "request_key": key,
                "item_id": "seg",
                "source_kind": "workflow",
                "execution_id": f"exec-{key}",
                "dispatch_mode": "auto",
                "profile_id": "p1",
                "snapshot_json": {"prompt": "demo"},
            }
        ],
    ).jobs[0]
    attempt = repo.reserve(
        job_id=job["job_id"],
        resource_key=key,
        instance_id="i-sql",
        boot_id="boot-sql",
    )
    if state == "unknown":
        repo.mark_attempt_unknown(attempt_id=attempt["attempt_id"], reason="test")
    elif state == "submitting":
        repo.record_submitting(attempt["attempt_id"])
    if remote:
        repo.record_submitted(attempt_id=attempt["attempt_id"], remote_job_id=remote)
    repo.quarantine_slot(
        resource_key=key, reason="submit_unknown", only_with_attempt=True
    )
    return key, attempt


def _execute(resource_key: str, attempt_id: str):
    with database.get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    SQL.replace("{resource_key}", resource_key).replace(
                        "{attempt_id}", attempt_id
                    )
                )


@pytest.mark.parametrize("state", ["prepared", "unknown"])
def test_sql_releases_allowed_states(state):
    repo = VideoDispatchRepo()
    key, attempt = _setup(repo, state=state)
    _execute(key, attempt["attempt_id"])
    assert repo.count_inflight() == 0
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "terminal"


@pytest.mark.parametrize(
    "state,remote",
    [("submitting", None), ("prepared", "remote-1")],
)
def test_sql_rolls_back_unsafe_states(state, remote):
    repo = VideoDispatchRepo()
    key, attempt = _setup(repo, state=state, remote=remote)
    with pytest.raises(Exception):
        _execute(key, attempt["attempt_id"])
    assert repo.count_inflight() == 1
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] != "terminal"


def test_sql_rolls_back_wrong_attempt():
    repo = VideoDispatchRepo()
    key, _attempt = _setup(repo, state="prepared")
    with pytest.raises(Exception):
        _execute(key, "not-an-attempt")
    assert repo.count_inflight() == 1