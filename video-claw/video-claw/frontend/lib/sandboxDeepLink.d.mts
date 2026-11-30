export interface SandboxDeepLinkResult {
  kind: 'task' | 'record';
  task?: any;
  record?: any;
  legacy?: boolean;
}

export function resolveSandboxDeepLink(args: {
  taskId: string;
  fetchTask: (taskId: string) => Promise<any | null>;
  getHistory: () => any[];
  fetchTasks: () => Promise<any[]>;
}): Promise<SandboxDeepLinkResult | null>;
