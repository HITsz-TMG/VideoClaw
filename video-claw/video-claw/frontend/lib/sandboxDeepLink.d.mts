export interface SandboxDeepLinkResult {
  kind: 'task' | 'record';
  task?: unknown;
  record?: unknown;
  legacy?: boolean;
}

export function resolveSandboxDeepLink(args: {
  taskId: string;
  fetchTask: (taskId: string) => Promise<unknown | null>;
  getHistory: () => unknown[];
  fetchTasks: () => Promise<unknown[]>;
}): Promise<SandboxDeepLinkResult | null>;
