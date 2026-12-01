import test from 'node:test';
import assert from 'node:assert/strict';
import { buildQuarantineReleaseRequest } from '../lib/videoPoolDiagnostics.mjs';

test('unbound quarantine slot omits submission state and force', () => {
  const request = buildQuarantineReleaseRequest({
    resource_key: 'gpu-unbound',
    attempt_id: null,
    submission_state: 'unknown',
  });
  assert.deepEqual(request, {
    resource_key: 'gpu-unbound',
    reason: '管理员核对远端无任务后释放',
    expected_attempt_id: null,
    expected_remote_job_id: null,
    expected_submission_state: null,
    force: false,
  });
});

test('bound unknown slot sends expected state and force', () => {
  const request = buildQuarantineReleaseRequest({
    resource_key: 'gpu-bound',
    attempt_id: 'attempt-1',
    submission_state: 'unknown',
  });
  assert.equal(request.expected_attempt_id, 'attempt-1');
  assert.equal(request.expected_submission_state, 'unknown');
  assert.equal(request.force, true);
});

test('bound prepared slot does not force', () => {
  const request = buildQuarantineReleaseRequest({
    resource_key: 'gpu-bound',
    attempt_id: 'attempt-1',
    submission_state: 'prepared',
  });
  assert.equal(request.expected_submission_state, 'prepared');
  assert.equal(request.force, false);
});

test('bound slot without state is rejected before request', () => {
  assert.equal(buildQuarantineReleaseRequest({
    resource_key: 'gpu-bound',
    attempt_id: 'attempt-1',
    submission_state: null,
  }), null);
});
