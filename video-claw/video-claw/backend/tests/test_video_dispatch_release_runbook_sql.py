"""运维 runbook SQL 副本的正反例；不是应用运行时代码路径。"""
from __future__ import annotations

import uuid
from typing import Optional

import pytest

from db import database
from db.repositories.video_dispatch import VideoDispatchRepo


RUNBOOK_SQL = """
DO $$
DECLARE
  v_resource_key text := '{resource_key}';
  v_attempt_id text := {attempt_id};
  v_allow_unknown boolean := {allow_unknown};
  v_slot record;
  v_attempt record;
  v_job_id text;
BEGIN
  SELECT s.resource_key, s.active_attempt_id, s.quarantine_reason
    INTO v_slot
    FROM video_resource_slots s
   WHERE s.resource_key = v_resource_key
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'target slot not found';
  END IF;
  IF v_slot.quarantine_reason IS NULL THEN
    RAISE EXCEPTION 'slot is not quarantined';
  END IF;
  IF v_slot.active_attempt_id IS DISTINCT FROM v_attempt_id THEN
    RAISE EXCEPTION 'slot attempt mismatch';
  END IF;

  IF v_attempt_id IS NULL THEN
    UPDATE video_resource_slots
       SET active_attempt_id = NULL,
           token = NULL,
           boot_id = NULL,
           heartbeat_at = NULL,
           quarantine_reason = NULL
     WHERE resource_key = v_resource_key
       AND active_attempt_id IS NULL
       AND quarantine_reason IS NOT NULL;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'unbound slot changed';
    END IF;
  ELSE
    SELECT a.job_id INTO v_job_id
      FROM video_dispatch_attempts a
     WHERE a.attempt_id = v_attempt_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'attempt not found';
    END IF;
    PERFORM job_id FROM video_dispatch_jobs WHERE job_id = v_job_id FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'job not found';
    END IF;

    SELECT job_id, submission_state, remote_job_id
      INTO v_attempt
      FROM video_dispatch_attempts
     WHERE attempt_id = v_attempt_id
     FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'attempt not found';
    END IF;
    IF v_attempt.job_id IS DISTINCT FROM v_job_id THEN
      RAISE EXCEPTION 'attempt job mismatch';
    END IF;
    IF v_attempt.remote_job_id IS NOT NULL THEN
      RAISE EXCEPTION 'remote_job_id is present';
    END IF;
    IF v_attempt.submission_state IS NULL
       OR v_attempt.submission_state NOT IN ('prepared', 'unknown') THEN
      RAISE EXCEPTION 'submission_state is not releasable';
    END IF;
    IF v_attempt.submission_state = 'unknown' AND NOT v_allow_unknown THEN
      RAISE EXCEPTION 'unknown requires explicit manual confirmation';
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
       AND active_attempt_id = v_attempt_id
       AND quarantine_reason IS NOT NULL;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'slot attempt changed';
    END IF;
  END IF;
END $$;
"""


def _setup(repo: VideoDispatchRepo, *, state: str, remote: Optional[str] = None):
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
        assert repo.record_submitting(attempt["attempt_id"])
    if remote:
        repo.record_submitted(attempt_id=attempt["attempt_id"], remote_job_id=remote)
    repo.quarantine_slot(
        resource_key=key, reason="submit_unknown", only_with_attempt=True
    )
    return key, attempt


def _execute(resource_key: str, attempt_id: Optional[str], *, allow_unknown: bool = False):
    attempt_sql = "NULL" if attempt_id is None else f"'{attempt_id}'"
    with database.get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    RUNBOOK_SQL.replace("{resource_key}", resource_key)
                    .replace("{attempt_id}", attempt_sql)
                    .replace("{allow_unknown}", "true" if allow_unknown else "false")
                )


def test_release_runbook_sql_releases_unbound_slot():
    repo = VideoDispatchRepo()
    key = f"gpu-unbound-{uuid.uuid4().hex[:8]}"
    repo.save_qualification(
        instance_id="i-sql-unbound",
        resource_key=key,
        evidence={"checked_at": 1},
    )
    assert repo.quarantine_slot(
        resource_key=key, reason="submit_unknown", only_with_attempt=False
    )
    _execute(key, None)
    assert key not in repo.quarantined_resource_keys()
    with database.get_pool().connection() as conn:
        slot = conn.execute(
            "SELECT active_attempt_id, quarantine_reason FROM video_resource_slots "
            "WHERE resource_key = %s",
            (key,),
        ).fetchone()
    assert slot["active_attempt_id"] is None
    assert slot["quarantine_reason"] is None


def test_release_runbook_sql_null_attempt_cannot_clear_bound_slot():
    repo = VideoDispatchRepo()
    key, attempt = _setup(repo, state="prepared")
    with pytest.raises(Exception):
        _execute(key, None)
    assert repo.count_inflight() == 1
    slot = repo.slot_for_attempt(str(attempt["attempt_id"]))
    assert slot is not None and slot["resource_key"] == key
    assert slot["quarantine_reason"] is not None


def test_release_runbook_sql_releases_prepared():
    repo = VideoDispatchRepo()
    key, attempt = _setup(repo, state="prepared")
    _execute(key, attempt["attempt_id"])
    assert repo.count_inflight() == 0
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "terminal"


def test_release_runbook_sql_unknown_requires_manual_confirmation():
    repo = VideoDispatchRepo()
    key, attempt = _setup(repo, state="unknown")
    with pytest.raises(Exception):
        _execute(key, attempt["attempt_id"])
    assert repo.count_inflight() == 1
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "unknown"

    _execute(key, attempt["attempt_id"], allow_unknown=True)
    assert repo.count_inflight() == 0
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] == "terminal"


@pytest.mark.parametrize(
    "state,remote",
    [("submitting", None), ("prepared", "remote-1")],
)
def test_release_runbook_sql_rolls_back_unsafe_states(state, remote):
    repo = VideoDispatchRepo()
    key, attempt = _setup(repo, state=state, remote=remote)
    with pytest.raises(Exception):
        _execute(key, attempt["attempt_id"], allow_unknown=True)
    assert repo.count_inflight() == 1
    assert repo.get_attempt(attempt["attempt_id"])["submission_state"] != "terminal"


def test_release_runbook_sql_rolls_back_wrong_attempt():
    repo = VideoDispatchRepo()
    key, _attempt = _setup(repo, state="prepared")
    with pytest.raises(Exception):
        _execute(key, "not-an-attempt")
    assert repo.count_inflight() == 1
