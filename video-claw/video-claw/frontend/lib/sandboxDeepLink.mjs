export async function resolveSandboxDeepLink({
  taskId,
  fetchTask,
  getHistory,
  fetchTasks,
}) {
  let task = null;
  try {
    task = await fetchTask(taskId);
  } catch {
    task = null;
  }
  if (task) return { kind: 'task', task };

  const record = (getHistory() || []).find(item => item.id === taskId);
  if (record) return { kind: 'record', record };

  const tasks = await fetchTasks();
  const activeTask = tasks.find(item => item.id === taskId);
  return activeTask ? { kind: 'task', task: activeTask, legacy: true } : null;
}
