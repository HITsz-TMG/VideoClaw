-- 007: 后处理按 attempt 隔离对象操作，并增加可 fencing 的 abandoning 中间态。
ALTER TABLE object_operations
ADD COLUMN IF NOT EXISTS attempt_id TEXT;

CREATE INDEX IF NOT EXISTS idx_object_operations_attempt_state
ON object_operations(attempt_id, state);

ALTER TABLE video_dispatch_attempts
DROP CONSTRAINT IF EXISTS video_dispatch_attempts_postprocess_check;

ALTER TABLE video_dispatch_attempts
ADD CONSTRAINT video_dispatch_attempts_postprocess_check
CHECK (postprocess_state IN (
    'none', 'download_pending', 'publish_pending', 'complete', 'discarded', 'needs_review', 'abandoning'
));

INSERT INTO schema_meta(key, value) VALUES ('schema_version', '7')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
