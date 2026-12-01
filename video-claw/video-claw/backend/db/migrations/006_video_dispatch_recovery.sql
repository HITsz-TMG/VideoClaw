-- 006: 远端完成回执及脱离GPU槽的持久后处理；只追加，不改历史迁移。
ALTER TABLE video_dispatch_attempts
  ADD COLUMN IF NOT EXISTS completion_json JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE video_dispatch_attempts
  ADD COLUMN IF NOT EXISTS postprocess_state TEXT NOT NULL DEFAULT 'none';
ALTER TABLE video_dispatch_attempts
  ADD COLUMN IF NOT EXISTS next_retry_at BIGINT;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'video_dispatch_attempts_postprocess_check'
      AND conrelid = 'video_dispatch_attempts'::regclass
  ) THEN
    ALTER TABLE video_dispatch_attempts
      ADD CONSTRAINT video_dispatch_attempts_postprocess_check
      CHECK (postprocess_state IN (
        'none', 'download_pending', 'publish_pending', 'complete', 'discarded', 'needs_review'
      ));
  END IF;
END;
$$;

CREATE INDEX IF NOT EXISTS ix_video_dispatch_postprocess_due
  ON video_dispatch_attempts(postprocess_state, next_retry_at)
  WHERE postprocess_state IN ('download_pending', 'publish_pending');

-- 老版本已脱槽下载没有可靠回执，不能推断完成或重新生成，显式交给核对。
-- attempt 与 job 必须在同一事务收口，否则 job 会永久停留在 downloading，
-- 既进不了 pending 扫描，也无法通过取消接口终态化。
DO $$
DECLARE
  legacy record;
BEGIN
  FOR legacy IN
    SELECT a.attempt_id, a.job_id, j.cancel_requested, j.execution_id
      FROM video_dispatch_attempts a
      JOIN video_dispatch_jobs j ON j.job_id = a.job_id
     WHERE j.state = 'downloading'
       AND a.submission_state = 'terminal'
       AND a.postprocess_state = 'none'
     FOR UPDATE OF a, j
  LOOP
    UPDATE video_dispatch_attempts
       SET postprocess_state = 'needs_review',
           completion_json = completion_json || jsonb_build_object(
             'v', 1, 'reason', 'legacy_download_without_receipt'
           )
     WHERE attempt_id = legacy.attempt_id;

    UPDATE video_dispatch_jobs
       SET state = CASE WHEN legacy.cancel_requested THEN 'cancelled' ELSE 'failed' END,
           error_json = jsonb_build_object(
             'error_code', 'legacy_download_without_receipt',
             'reason', '旧版本下载缺少持久回执，作业已转人工核对',
             'execution_id', legacy.execution_id
           )
     WHERE job_id = legacy.job_id;
  END LOOP;
END;
$$;

INSERT INTO schema_meta(key, value) VALUES ('schema_version', '6')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
