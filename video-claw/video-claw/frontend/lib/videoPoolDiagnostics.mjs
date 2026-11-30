export function buildQuarantineReleaseRequest(item) {
  if (!item || !item.resource_key) return null;
  const bound = Boolean(item.attempt_id);
  const state = bound ? (item.submission_state ?? null) : null;
  if (bound && !state) return null;
  return {
    resource_key: item.resource_key,
    reason: '管理员核对远端无任务后释放',
    expected_attempt_id: bound ? item.attempt_id : null,
    expected_remote_job_id: null,
    expected_submission_state: state,
    force: bound && (state === 'submitting' || state === 'unknown'),
  };
}
