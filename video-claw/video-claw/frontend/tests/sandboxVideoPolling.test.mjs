import test from 'node:test';
import assert from 'node:assert/strict';
import { VideoCancelFence, VideoPollCoordinator } from '../lib/sandboxVideoPolling.mjs';
import { resolveSandboxDeepLink } from '../lib/sandboxDeepLink.mjs';

test('poll is single-flight and terminal stops future requests', () => {
  const coordinator = new VideoPollCoordinator();
  const first = coordinator.begin();
  assert.equal(coordinator.begin(), null);
  assert.equal(coordinator.finish(first, true), true);
  assert.equal(coordinator.begin(), null);
});

test('stale response cannot complete a newer poll', () => {
  const coordinator = new VideoPollCoordinator();
  const first = coordinator.begin();
  assert.equal(coordinator.finish(first), true);
  const second = coordinator.begin();
  assert.equal(coordinator.isCurrent(first), false);
  assert.equal(coordinator.finish(first), false);
  assert.equal(coordinator.inFlight, true);
  assert.equal(coordinator.finish(second), true);
  assert.equal(coordinator.inFlight, false);
});

test('late cancel response is ignored after tool or job changes', () => {
  let context = { tool: 'video', jobId: 'job-a' };
  const fence = new VideoCancelFence(() => context);
  const ticket = fence.begin('job-a');
  assert.equal(fence.isCurrent(ticket), true);

  context = { tool: 'llm', jobId: 'job-a' };
  assert.equal(fence.isCurrent(ticket), false);

  context = { tool: 'video', jobId: 'job-b' };
  assert.equal(fence.isCurrent(ticket), false);

  context = { tool: 'video', jobId: 'job-a' };
  assert.equal(fence.isCurrent(ticket), true);
  const newer = fence.begin('job-a');
  assert.equal(fence.isCurrent(ticket), false);
  assert.equal(fence.isCurrent(newer), true);
});

test('history-first deep link uses the latest history after task API resolves', async () => {
  let resolveTask;
  const taskRequest = new Promise(resolve => { resolveTask = resolve; });
  let history = [];
  let fallbackCalls = 0;
  const pending = resolveSandboxDeepLink({
    taskId: 'record-a',
    fetchTask: () => taskRequest,
    getHistory: () => history,
    fetchTasks: async () => { fallbackCalls += 1; return []; },
  });

  history = [{ id: 'record-a', tool: 'video', output: { response: 'done' } }];
  resolveTask(null);
  const result = await pending;
  assert.equal(result.kind, 'record');
  assert.equal(result.record.id, 'record-a');
  assert.equal(fallbackCalls, 0);
});

test('task API result wins over history and legacy active tasks', async () => {
  const task = { id: 'job-a', job_id: 'job-a', tool: 'video', status: 'running' };
  const result = await resolveSandboxDeepLink({
    taskId: 'job-a',
    fetchTask: async () => task,
    getHistory: () => [{ id: 'job-a', tool: 'video' }],
    fetchTasks: async () => { throw new Error('must not fetch legacy tasks'); },
  });
  assert.equal(result.kind, 'task');
  assert.equal(result.task.job_id, 'job-a');
});
