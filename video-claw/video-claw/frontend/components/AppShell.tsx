'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { AlertCircle, CheckCircle2, ChevronLeft, ChevronRight, Clapperboard, Clock, Hexagon, Home, Library, Loader2, Repeat2, Settings, Trash2, UserRound, type LucideIcon } from 'lucide-react';
import clsx from 'clsx';
import { useEffect, useState, type CSSProperties } from 'react';
import { clearTempCache, fetchPipelineTasks, fetchSandboxTasks, fetchSessions, type PipelineTask, type SandboxTask, type SessionSummary } from '@/lib/workflowApi';
import { useIdentity } from '@/lib/identityGuard';
import { PIPELINE_UNAVAILABLE_MESSAGE, isPipelineAvailable, isPipelineHidden } from '@/lib/pipelineAvailability';
import { withPreservedUser } from '@/lib/workflowUrl.mjs';
import { useEnabledStagesResult } from './TopBar';

interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** 对应 Pipeline id：后端未开放时点击只弹提示，不跳转 */
  pipeline?: string;
  /** 非 Pipeline 的前端未开放入口：点击只弹提示，不跳转 */
  unavailable?: boolean;
}

const NAV_ITEMS: NavItem[] = [
  { href: '/', label: '交心-Video', icon: Home },
  { href: '/space', label: '个人空间', icon: Library },
  { href: '/sandbox', label: '临时工作台', icon: Hexagon, unavailable: true },
  { href: '/pipelines/standard', label: '模板制作', icon: Clapperboard, pipeline: 'standard' },
  { href: '/pipelines/action-transfer', label: '动作迁移', icon: Repeat2, pipeline: 'action_transfer' },
  { href: '/pipelines/digital-human', label: '其他', icon: UserRound, pipeline: 'digital_human' },
  // 隐藏开关（.env NEXT_PUBLIC_HIDE_ACTION_TRANSFER，默认隐藏）命中的入口不渲染
].filter(item => !item.pipeline || !isPipelineHidden(item.pipeline));

const SETTINGS_ITEM = { href: '/settings', label: '设置', icon: Settings };

const PIPELINE_ROUTES: Record<string, { href: string; label: string }> = {
  standard: { href: '/pipelines/standard', label: '模板制作' },
  action_transfer: { href: '/pipelines/action-transfer', label: '动作迁移' },
  digital_human: { href: '/pipelines/digital-human', label: '其他' },
};

const TASK_STATUS_STYLE: Record<string, string> = {
  pending: 'bg-gray-100 text-gray-500',
  running: 'bg-blue-50 text-blue-600',
  waiting: 'bg-amber-50 text-amber-600',
  completed: 'bg-green-50 text-green-600',
  failed: 'bg-red-50 text-red-600',
};

function statusText(status?: string) {
  if (status === 'pending') return '等待中';
  if (status === 'running') return '生成中';
  if (status === 'waiting') return '待确认';
  if (status === 'completed') return '已完成';
  if (status === 'failed') return '失败';
  return status || '未知';
}

function taskTitle(task: PipelineTask) {
  const input = task.input || {};
  const output = task.output || {};
  return output.title || input.title || input.goods_title || input.text || input.prompt_text || input.goods_text || task.task_id;
}

type RunningTaskItem = {
  id: string;
  href: string;
  title: string;
  scope: string;
  status: string;
  progress: number;
};

const COMPLETED_TASK_DISMISS_KEY = 'video-claw.dismissed-completed-tasks';
const SIDEBAR_OPEN_KEY = 'video-claw.sidebar-open';

function projectTaskFromSession(session: SessionSummary, enabledStages: string[]): RunningTaskItem | null {
  const allowed = new Set(enabledStages);
  const statusMap = Object.fromEntries(
    Object.entries(session.status || {}).filter(([stage]) => allowed.has(stage)),
  );
  const values = Object.values(statusMap);
  if (!values.includes('running')) return null;
  const completed = values.filter(value => ['completed', 'session_completed'].includes(String(value))).length;
  const runningStage = Object.keys(statusMap).find(key => statusMap[key] === 'running');
  return {
    id: `project-${session.id || ''}`,
    href: `/?session=${encodeURIComponent(session.id || '')}${runningStage ? `&stage=${encodeURIComponent(runningStage)}` : ''}`,
    title: session.idea || session.id || '',
    scope: runningStage ? `主流程 · ${runningStage}` : '主流程',
    status: 'running',
    progress: enabledStages.length ? Math.round((completed / enabledStages.length) * 100) : 0,
  };
}

function projectReviewTaskFromSession(session: SessionSummary, enabledStages: string[]): RunningTaskItem | null {
  const allowed = new Set(enabledStages);
  const statusMap: Record<string, string> = Object.fromEntries(
    Object.entries(session.status || {}).filter(([stage]) => allowed.has(stage)),
  );
  const values = Object.values(statusMap).map(String);
  // 执行中 / 出错的会话分别由「进行中任务」与错误提示处理，不进入本面板
  if (values.includes('running') || values.includes('error')) return null;

  const coreStages = enabledStages.filter(stage => stage !== 'prompt_rewrite');
  const completedStages = coreStages.filter(stage =>
    ['completed', 'session_completed'].includes(String(statusMap[stage])),
  );
  const waitingStage = coreStages.find(stage => String(statusMap[stage]) === 'waiting');
  const allDone = completedStages.length >= coreStages.length || statusMap.completed === 'completed';

  // 进入本面板：有停留待确认的阶段（含手动停止保留），或已完成部分阶段、等待用户确认继续
  if (!waitingStage && completedStages.length === 0) return null;
  const targetStage = waitingStage || completedStages[completedStages.length - 1] || '';
  return {
    id: `project-review-${session.id || ''}-${targetStage || 'completed'}`,
    href: `/?session=${encodeURIComponent(session.id || '')}${targetStage ? `&stage=${encodeURIComponent(targetStage)}` : ''}`,
    title: session.idea || session.title || session.id || '',
    scope: waitingStage ? `主流程 · ${waitingStage}` : '主流程',
    status: allDone ? 'completed' : 'waiting',
    progress: allDone ? 100 : coreStages.length ? Math.round((completedStages.length / coreStages.length) * 100) : 0,
  };
}

function pipelineTaskItem(task: PipelineTask): RunningTaskItem | null {
  const route = PIPELINE_ROUTES[task.pipeline];
  if (!route || isPipelineHidden(task.pipeline) || !['pending', 'running'].includes(task.status)) return null;
  return {
    id: `pipeline-${task.task_id}`,
    href: `${route.href}?task=${encodeURIComponent(task.task_id)}`,
    title: String(taskTitle(task)),
    scope: route.label,
    status: task.status,
    progress: task.progress || 0,
  };
}

function pipelineCompletedTaskItem(task: PipelineTask): RunningTaskItem | null {
  const route = PIPELINE_ROUTES[task.pipeline];
  if (!route || isPipelineHidden(task.pipeline) || task.status !== 'completed') return null;
  return {
    id: `pipeline-completed-${task.task_id}`,
    href: `${route.href}?task=${encodeURIComponent(task.task_id)}`,
    title: String(taskTitle(task)),
    scope: route.label,
    status: 'completed',
    progress: 100,
  };
}

const SANDBOX_TOOL_LABELS: Record<string, string> = {
  llm: 'LLM',
  vlm: 'VLM',
  t2i: '文生图',
  i2i: '图生图',
  video: '视频生成',
};

function sandboxTaskItem(task: SandboxTask): RunningTaskItem {
  const input = task.input || {};
  return {
    id: `sandbox-${task.id}`,
    href: `/sandbox?task=${encodeURIComponent(task.id)}`,
    title: input.prompt || input.reference_image || task.id,
    scope: `临时工作台 · ${SANDBOX_TOOL_LABELS[task.tool] || task.tool}`,
    status: task.status || 'running',
    progress: task.progress || 1,
  };
}

function loadDismissedCompletedTasks(): Set<string> {
  if (typeof window === 'undefined') return new Set();
  try {
    const raw = window.localStorage.getItem(COMPLETED_TASK_DISMISS_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string') : []);
  } catch {
    return new Set();
  }
}

function saveDismissedCompletedTasks(ids: Set<string>) {
  if (typeof window === 'undefined') return;
  window.localStorage.setItem(COMPLETED_TASK_DISMISS_KEY, JSON.stringify(Array.from(ids)));
}

function loadSidebarOpen(): boolean {
  if (typeof window === 'undefined') return false;
  return window.localStorage.getItem(SIDEBAR_OPEN_KEY) === 'true';
}

function saveSidebarOpen(open: boolean) {
  if (typeof window === 'undefined') return;
  window.localStorage.setItem(SIDEBAR_OPEN_KEY, open ? 'true' : 'false');
}

function TaskPanel({
  title,
  icon,
  loading,
  tasks,
  currentPath,
  emptyText,
  onTaskClick,
}: {
  title: string;
  icon: React.ReactNode;
  loading?: boolean;
  tasks: RunningTaskItem[];
  currentPath: string;
  emptyText: string;
  onTaskClick: (task: RunningTaskItem) => void;
}) {
  return (
    <section className="h-[20vh] min-h-32 border-t border-gray-100 p-3">
      <div className="mb-2 flex items-center gap-2 px-1">
        {icon}
        <span className="text-xs font-medium text-gray-500">{title}</span>
        {loading && <Loader2 className="ml-auto h-3 w-3 animate-spin text-gray-300" />}
      </div>
      <div className="h-[calc(100%-26px)] overflow-y-auto pr-1">
        {tasks.length ? (
          <div className="space-y-1.5">
            {tasks.map(task => {
              const active = currentPath === task.href.split('?')[0];
              return (
                <button
                  key={task.id}
                  type="button"
                  onClick={() => onTaskClick(task)}
                  className={clsx(
                    'w-full rounded-lg border px-2.5 py-2 text-left transition-colors',
                    active ? 'border-blue-100 bg-blue-50/60' : 'border-gray-100 bg-white hover:border-blue-200 hover:bg-blue-50/40'
                  )}
                >
                  <div className="flex items-center gap-2">
                    <span className="min-w-0 flex-1 truncate text-xs font-medium text-gray-700">
                      {task.title.slice(0, 36)}
                    </span>
                    <span className={clsx('flex-shrink-0 rounded px-1.5 py-0.5 text-[10px]', TASK_STATUS_STYLE[task.status] || TASK_STATUS_STYLE.pending)}>
                      {statusText(task.status)}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center gap-2">
                    <span className="truncate text-[10px] text-gray-400">{task.scope}</span>
                    <div className="h-1 min-w-10 flex-1 overflow-hidden rounded-full bg-gray-100">
                      <div className="h-full rounded-full bg-blue-500" style={{ width: `${task.progress || 0}%` }} />
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        ) : (
          <div className="flex h-full items-center justify-center rounded-lg border border-dashed border-gray-100 px-2 text-center text-xs text-gray-300">
            {emptyText}
          </div>
        )}
      </div>
    </section>
  );
}

// 侧栏任务面板已按产品要求隐藏；保留实现，后续需要恢复时再挂回。
// eslint-disable-next-line @typescript-eslint/no-unused-vars
function SidebarTaskPanels({ currentPath }: { currentPath: string }) {
  const router = useRouter();
  const [runningTasks, setRunningTasks] = useState<RunningTaskItem[]>([]);
  const [completedTasks, setCompletedTasks] = useState<RunningTaskItem[]>([]);
  const [dismissedCompleted, setDismissedCompleted] = useState<Set<string>>(() => loadDismissedCompletedTasks());
  const [loading, setLoading] = useState(false);
  const { ids: enabledStages, ready: stagesReady } = useEnabledStagesResult();

  const load = async () => {
    setLoading(true);
    try {
      const [pipelineRecords, sessions, sandboxRecords] = await Promise.all([
        fetchPipelineTasks(100).catch(() => []),
        fetchSessions().catch(() => []),
        fetchSandboxTasks().catch(() => []),
      ]);
      setRunningTasks([
        ...sandboxRecords.map(sandboxTaskItem),
        ...pipelineRecords.map(pipelineTaskItem).filter((task): task is RunningTaskItem => Boolean(task)),
        ...(stagesReady ? sessions.map(session => projectTaskFromSession(session, enabledStages)) : []).filter((task): task is RunningTaskItem => Boolean(task)),
      ]);
      setCompletedTasks([
        ...pipelineRecords.map(pipelineCompletedTaskItem).filter((task): task is RunningTaskItem => Boolean(task)),
        ...(stagesReady ? sessions.map(session => projectReviewTaskFromSession(session, enabledStages)) : []).filter((task): task is RunningTaskItem => Boolean(task)),
      ].filter(task => !dismissedCompleted.has(task.id)));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    // 延后到微任务执行：load() 内含同步 setLoading(true)，effect 体内同步 setState
    // 会触发级联渲染（react-hooks/set-state-in-effect）；轮询回调不受此限，行为不变
    queueMicrotask(() => { load().catch(() => {}); });
    const timer = window.setInterval(() => load().catch(() => {}), 3000);
    return () => window.clearInterval(timer);
  }, [dismissedCompleted]);

  const handleRunningClick = (task: RunningTaskItem) => {
    router.push(withPreservedUser(task.href, window.location.search));
  };

  const handleCompletedClick = (task: RunningTaskItem) => {
    const next = new Set(dismissedCompleted);
    next.add(task.id);
    saveDismissedCompletedTasks(next);
    setDismissedCompleted(next);
    setCompletedTasks(current => current.filter(item => item.id !== task.id));
    router.push(withPreservedUser(task.href, window.location.search));
  };

  return (
    <>
      <TaskPanel
        title="进行中任务"
        icon={<Clock className="h-3.5 w-3.5 text-gray-400" />}
        loading={loading}
        tasks={runningTasks}
        currentPath={currentPath}
        emptyText="暂无进行中任务"
        onTaskClick={handleRunningClick}
      />
      <TaskPanel
        title="已完成/等待确认"
        icon={<CheckCircle2 className="h-3.5 w-3.5 text-gray-400" />}
        tasks={completedTasks}
        currentPath={currentPath}
        emptyText="暂无已完成或待确认任务"
        onTaskClick={handleCompletedClick}
      />
    </>
  );
}

export default function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [settingsMenuOpen, setSettingsMenuOpen] = useState(false);
  const [clearingCache, setClearingCache] = useState(false);
  const [unavailableFeature, setUnavailableFeature] = useState('');
  const { login, isAdmin } = useIdentity();
  // 保留引导写入的 User 参数；延后到微任务避免 effect 内同步 setState 触发级联渲染。
  // 不能只依赖 pathname：同页仅 query 变化（例如进入 session）也要刷新，否则会拿着旧 User。
  const [externalSearch, setExternalSearch] = useState('');
  useEffect(() => {
    queueMicrotask(() => {
      const next = window.location.search;
      setExternalSearch(prev => (prev === next ? prev : next));
    });
  });
  const withUser = (href: string) => withPreservedUser(href, externalSearch);

  useEffect(() => {
    // 延后到微任务执行：effect 体内同步 setState 会触发级联渲染（react-hooks/set-state-in-effect）
    const stored = loadSidebarOpen();
    queueMicrotask(() => setOpen(stored));
  }, []);

  const setSidebarOpen = (nextOpen: boolean) => {
    setOpen(nextOpen);
    saveSidebarOpen(nextOpen);
  };

  const handleClearCache = async () => {
    setClearingCache(true);
    try {
      const result = await clearTempCache();
      window.alert(`缓存已清空，删除 ${result.deleted} 项，释放 ${Number(result.freed_mb || 0).toFixed(2)} MB。`);
      setSettingsMenuOpen(false);
    } catch (error: unknown) {
      window.alert((error as Error | null)?.message || '清空缓存失败');
    } finally {
      setClearingCache(false);
    }
  };

  return (
    <div
      className="min-h-screen bg-gray-50 text-gray-800"
      style={{ '--app-sidebar-width': open ? '15rem' : '0px' } as CSSProperties}
    >
      <aside
        className={clsx(
          'fixed inset-y-0 left-0 z-40 border-r border-gray-200 bg-white shadow-sm transition-all duration-300',
          open ? 'w-60' : 'w-0 border-r-0'
        )}
      >
        <div className={clsx('flex h-full flex-col overflow-hidden transition-opacity duration-200', open ? 'opacity-100' : 'opacity-0')}>
          <div className="flex h-16 items-center px-4 border-b border-gray-100">
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-sm font-semibold text-gray-800 truncate">交心-Video</span>
            </div>
          </div>
          <nav className="min-h-0 flex-1 overflow-y-auto p-3 space-y-1">
            {NAV_ITEMS.map(item => {
              const Icon = item.icon;
              const active = item.href === '/' ? pathname === '/' : pathname.startsWith(item.href);
              const unavailable = Boolean(item.unavailable)
                || (Boolean(item.pipeline) && !isPipelineAvailable(item.pipeline as string));
              return (
                <Link
                  key={item.href}
                  href={withUser(item.href)}
                  onClick={event => {
                    if (!unavailable) return;
                    event.preventDefault();
                    setUnavailableFeature(item.label);
                  }}
                  title={unavailable ? PIPELINE_UNAVAILABLE_MESSAGE : undefined}
                  className={clsx(
                    'flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition-colors',
                    active
                      ? 'bg-blue-50 text-blue-600'
                      : 'text-gray-500 hover:bg-gray-50 hover:text-gray-800'
                  )}
                >
                  <Icon className="w-4 h-4 flex-shrink-0" />
                  <span className="truncate">{item.label}</span>
                </Link>
              );
            })}
          </nav>
          <div className="relative border-t border-gray-100 p-3">
            {(() => {
              const Icon = SETTINGS_ITEM.icon;
              const active = pathname.startsWith(SETTINGS_ITEM.href);
              return (
                <>
                  {settingsMenuOpen && (
                    <div className="absolute bottom-[62px] left-3 right-3 rounded-xl border border-gray-200 bg-white p-2 shadow-lg">
                      {isAdmin && (
                        <button
                          type="button"
                          onClick={() => {
                            setSettingsMenuOpen(false);
                            router.push(withUser(SETTINGS_ITEM.href));
                          }}
                          className="flex h-10 w-full items-center gap-2 rounded-lg px-3 text-left text-sm font-medium text-gray-600 hover:bg-blue-50 hover:text-blue-600"
                        >
                          <Settings className="h-4 w-4" />
                          修改配置
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => handleClearCache()}
                        disabled={clearingCache}
                        className="mt-1 flex h-10 w-full items-center gap-2 rounded-lg px-3 text-left text-sm font-medium text-gray-600 hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {clearingCache ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
                        清空缓存
                      </button>
                    </div>
                  )}
                  <button
                    type="button"
                    onClick={() => setSettingsMenuOpen(value => !value)}
                  className={clsx(
                    'flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition-colors',
                    active || settingsMenuOpen
                      ? 'bg-blue-50 text-blue-600'
                      : 'text-gray-500 hover:bg-gray-50 hover:text-gray-800'
                  )}
                >
                  <Icon className="w-4 h-4 flex-shrink-0" />
                  <span className="truncate">{SETTINGS_ITEM.label}</span>
                  </button>
                </>
              );
            })()}
          </div>
          <div className="flex items-center gap-2 border-t border-gray-100 px-4 py-2 text-xs text-gray-400">
            <span className="truncate" title={`当前身份：${login}`}>
              {login}
              {isAdmin ? ' · 管理员' : ''}
            </span>
          </div>
        </div>
      </aside>

      {open && (
        <button
          onClick={() => setSidebarOpen(false)}
          className="fixed left-60 top-1/2 z-50 h-14 w-7 -translate-y-1/2 rounded-r-xl border border-l-0 border-gray-200 bg-white text-gray-400 shadow-sm hover:w-9 hover:text-blue-600 hover:border-blue-200 hover:bg-blue-50 flex items-center justify-center transition-all"
          title="收起侧边栏"
        >
          <ChevronLeft className="w-4 h-4" />
        </button>
      )}

      {!open && (
        <button
          onClick={() => setSidebarOpen(true)}
          className="fixed left-0 top-1/2 z-50 h-14 w-7 -translate-y-1/2 rounded-r-xl border border-l-0 border-gray-200 bg-white text-gray-400 shadow-sm hover:w-9 hover:text-blue-600 hover:border-blue-200 hover:bg-blue-50 flex items-center justify-center transition-all"
          title="打开侧边栏"
        >
          <ChevronRight className="w-4 h-4" />
        </button>
      )}

      <main className={clsx('min-h-screen min-w-0 overflow-x-hidden transition-[margin] duration-300', open ? 'ml-60' : 'ml-0')}>
        {children}
      </main>

      {/* 未开放 Pipeline 的点击提示（.env 的 NEXT_PUBLIC_ENABLE_* 开启后不再弹出） */}
      {unavailableFeature && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          onClick={() => setUnavailableFeature('')}
        >
          <div
            className="w-80 rounded-2xl bg-white p-6 shadow-xl"
            onClick={event => event.stopPropagation()}
          >
            <div className="mb-3 flex items-center gap-2">
              <AlertCircle className="h-4 w-4 text-amber-500" />
              <h4 className="text-sm font-semibold text-gray-700">{unavailableFeature}</h4>
            </div>
            <p className="mb-5 text-xs leading-relaxed text-gray-500">{PIPELINE_UNAVAILABLE_MESSAGE}</p>
            <button
              type="button"
              onClick={() => setUnavailableFeature('')}
              className="w-full rounded-lg bg-blue-500 py-2 text-sm font-medium text-white transition-colors hover:bg-blue-600"
            >
              知道了
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
