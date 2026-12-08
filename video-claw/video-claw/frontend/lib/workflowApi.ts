/**
 * 工作流 API 客户端
 */
import { apiFetch } from "@/lib/identityGuard";

/**
 * 流式接口（SSE / 长请求）的基址。
 *
 * 部署形态：浏览器经 SLB 以 `/Bocom_Video_Generation` 前缀访问，后端端口不对浏览器开放，
 * 因此这里默认返回空串 —— 即同源相对路径，由 `apiFetch` 统一补上部署前缀后
 * 经 Next rewrite 代理到后端。如需回到「浏览器直连后端端口」的老形态，
 * 显式设置构建期变量 NEXT_PUBLIC_API_URL=http(s)://host:port 即可覆盖。
 */
function resolveDirectApiBase(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (configured) return configured.replace(/\/+$/, '');
  return '';
}

export const DIRECT_API_BASE = resolveDirectApiBase();
const STREAM_API_BASE = DIRECT_API_BASE;

/**
 * 流式请求封装：失败时给出可操作提示（跨域/防火墙/超时下 fetch 只抛 "Failed to fetch"）。
 */
async function fetchStreamRequest(url: string, init: RequestInit): Promise<Response> {
  try {
    return await apiFetch(url, init);
  } catch (err) {
    const reason = (err as Error)?.message || 'Failed to fetch';
    throw new Error(
      `无法访问后端流式接口 ${url}（${reason}）：请确认 SLB/反向代理已放行该路径并允许长连接，或检查后端服务状态`,
    );
  }
}

export interface StageInfo {
  id: string;
  name: string;
  order: number;
  description: string;
}

/** 上次未完成执行中的单个条目摘要（type 为条目容器：characters/settings/scenes/items/clips） */
export interface ExecutionPreviewItem {
  type: string;
  id: string;
  status?: string;
  selected?: string;
  versions?: string[];
  error?: string;
  error_type?: string;
  rewritten_prompt?: string;
  truncated?: boolean;
}

/** 失败/中断执行的只读摘要：不是正式结果，不推进停点，也不提供自动应用 */
export interface ExecutionPreview {
  execution_id: string;
  status: 'failed' | 'interrupted' | string;
  error?: string | null;
  error_code?: string | null;
  items: ExecutionPreviewItem[];
}

/** 阶段因必需输入不可用而无法开始时的可定位清单（stage_progress[stage].missing_inputs，不含本地路径） */
export interface MissingInput {
  stage: string;
  source_stage: string;
  container: string;
  item_id: string;
  field: string;
  reason: string;
  uses: string[];
  consumers: string[];
  message: string;
}

export type CastReparseStatus =
  | 'pending'
  | 'running'
  | 'done'
  | 'failed'
  | 'stopped'
  | 'superseded'
  | 'accepted_stale';

export interface CastReparseState {
  status: CastReparseStatus;
  base_version: string | null;
  attempt: number | null;
  error: string | null;
  accepted_base_version: string | null;
  accepted_attempt: number | null;
  summary: Record<string, unknown> | null;
  reason?: string | null;
  changed_episodes?: number[] | null;
  requested_at?: number | null;
  started_at?: number | null;
  finished_at?: number | null;
  superseded_at?: number | null;
  superseded_attempt?: number | null;
  interrupted_by_restart?: boolean | null;
}

export interface CastSuggestion {
  id: string;
  kind: string;
  container?: string;
  item_id?: string;
  name?: string;
  description?: string;
  reason?: string;
  from?: string;
  to?: string;
}

export interface ProjectStatus {
  session_id: string;
  current_stage: string;
  status: Record<string, string>;
  error: string | null;
  script_locked?: boolean;
  cast_reparse?: CastReparseState | null;
  cast_reparse_ready?: boolean;
  cast_suggestions?: CastSuggestion[];
  /** 按阶段的上次未完成执行摘要；正式结果仍以 artifacts 为准 */
  execution_preview?: Record<string, ExecutionPreview>;
  /** 阶段进度快照；失败且缺必需输入时带 missing_inputs */
  stage_progress?: Record<string, { missing_inputs?: MissingInput[]; [key: string]: unknown }>;
}

export interface StreamEvent {
  type: 'progress' | 'heartbeat' | 'stage_complete' | 'error' | 'content';
  message?: string;
  phase?: string;
  step_desc?: string;
  percent?: number;
  stage?: string;
  /** stage_complete 携带持久化后的状态表；其他事件可能是字符串状态 */
  status?: string | Record<string, string>;
  requires_intervention?: boolean;
  payload_summary?: unknown;
  content?: string;
  time?: number;
  data?: Record<string, unknown>;
  cast_restored?: boolean;
  cast_diff?: Record<string, unknown>;
  cast_legacy?: boolean;
}

export interface PipelineTask {
  task_id: string;
  pipeline: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | string;
  progress?: number;
  message?: string;
  input?: Record<string, unknown>;
  output?: Record<string, unknown>;
  artifacts?: Array<{ kind: string; name?: string; path: string; exists?: boolean; created_at?: string }>;
  error?: string | null;
  error_code?: string | null;
  created_at?: string;
  updated_at?: string;
  output_dir?: string;
  video_job_id?: string;
  video_job_ids?: string[];
}

/** 临时工作台任务输入（按 Sandbox/AppShell 实际读取字段声明） */
export interface SandboxTaskInput {
  prompt?: string;
  reference_image?: string;
  images?: string[];
  ratio?: string;
  resolution?: string;
  duration?: number | string;
  audio_url?: string;
  reference_videos?: string[];
}

export interface SandboxTask {
  id: string;
  tool: string;
  model: string;
  input?: SandboxTaskInput;
  status: string;
  progress?: number;
  created_at?: string;
  job_id?: string;
  record_id?: string;
  dispatch_phase?: string;
  error_detail?: unknown;
}

export interface PipelineStartResponse {
  task_id: string;
  pipeline: string;
  status: string;
  metadata_url: string;
  output_dir: string;
}

export interface PipelineTaskEvent {
  type: 'snapshot' | 'progress' | 'artifact' | 'completed' | 'failed';
  task_id: string;
  status?: string;
  progress?: number;
  artifact?: { kind: string; name?: string; path: string; exists?: boolean; created_at?: string };
}

export interface ApiModelOption {
  id: string;
  label: string;
  provider: string;
  provider_label?: string;
  family?: string;
  media_type?: 'image' | 'video';
  model_type?: 'llm' | 'vlm' | 't2i' | 'i2i' | 'video';
  type?: string[];
  ability_type?: string;
  ability_types?: string[];
  adapter_ability_types?: string[];
  input_modalities?: string[];
  adapter_input_modalities?: string[];
  api_contract_verified?: boolean;
  capabilities?: Record<string, unknown>;
}

export interface StandardTemplateOption {
  id: string;
  name: string;
  label: string;
  size: string;
  ratio: '9:16' | '1:1' | '16:9' | string;
  width: number;
  height: number;
  media_width: number;
  media_height: number;
  media_ratio: string;
  media_resolution: string;
  supports_video?: boolean;
  fields: Array<{ key: string; type: string; default: string }>;
  preview_url: string;
}

export async function fetchStages(): Promise<StageInfo[]> {
  const resp = await apiFetch('/api/stages');
  const data = await resp.json();
  return data.stages;
}

/** 历史会话摘要（/api/sessions 下发；字段按消费方实际使用声明，其余动态字段走索引签名） */
export interface SessionSummary {
  id?: string;
  session_id?: string;
  title?: string;
  idea?: string;
  style?: string;
  date?: number;
  status?: Record<string, string>;
  [key: string]: unknown;
}

export async function fetchSessions(): Promise<SessionSummary[]> {
  const resp = await apiFetch('/api/sessions');
  const data = await resp.json();
  return data.sessions || [];
}

async function postPipelineTask(path: string, params: Record<string, unknown>): Promise<PipelineStartResponse> {
  const resp = await apiFetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '启动任务失败' }));
    throw new Error(err.detail || '启动任务失败');
  }
  return resp.json();
}

export async function startStandardPipeline(params: Record<string, unknown>): Promise<PipelineStartResponse> {
  return postPipelineTask('/api/pipelines/standard/tasks', params);
}

export async function startActionTransferPipeline(params: Record<string, unknown>): Promise<PipelineStartResponse> {
  return postPipelineTask('/api/pipelines/action_transfer/tasks', params);
}

export async function startDigitalHumanPipeline(params: Record<string, unknown>): Promise<PipelineStartResponse> {
  return postPipelineTask('/api/pipelines/digital_human/tasks', params);
}

export async function fetchPipelineTasks(limit = 100): Promise<PipelineTask[]> {
  const resp = await apiFetch(`/api/tasks?limit=${limit}`);
  if (!resp.ok) throw new Error('获取任务历史失败');
  const data = await resp.json();
  return data.tasks || [];
}

export async function fetchPipelineTask(taskId: string): Promise<PipelineTask> {
  const resp = await apiFetch(`/api/tasks/${taskId}`);
  if (!resp.ok) throw new Error('获取任务状态失败');
  return resp.json();
}

export async function fetchSandboxTasks(): Promise<SandboxTask[]> {
  const resp = await apiFetch('/api/sandbox/tasks');
  if (!resp.ok) return [];
  const data = await resp.json();
  return data.tasks || [];
}

export async function fetchSandboxTask(taskId: string): Promise<SandboxTask | null> {
  const resp = await apiFetch(`/api/sandbox/tasks/${encodeURIComponent(taskId)}`);
  if (resp.status === 404) return null;
  if (!resp.ok) throw new Error('获取任务状态失败');
  const data = await resp.json();
  return data.task || null;
}

export async function clearTempCache(): Promise<{ status: string; deleted: number; freed_bytes?: number; freed_mb?: number; errors?: Array<{ path: string; error: string }> }> {
  const resp = await apiFetch('/api/cache/temp', { method: 'DELETE' });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '清空缓存失败' }));
    throw new Error(err.detail || '清空缓存失败');
  }
  return resp.json();
}

export async function deletePipelineTask(taskId: string): Promise<void> {
  const resp = await apiFetch(`/api/tasks/${taskId}`, { method: 'DELETE' });
  if (!resp.ok) throw new Error('删除任务失败');
}

/** 模型不可用（第 2/4 阶段预检失败）结构化错误 */
export interface ModelUnavailableDetail {
  code: string;
  stage?: string;
  field?: string;
  model?: string;
  reason?: string;
  error_code?: string;
  mode?: string;
  profile_id?: string;
  execution_id?: string;
  missing?: Array<{ field: string; code: string; message?: string }>;
  actions?: string[];
}

export class ModelUnavailableError extends Error {
  detail: ModelUnavailableDetail;

  constructor(detail: ModelUnavailableDetail) {
    super(detail.reason || `模型不可用：${detail.model || ''}`);
    this.name = 'ModelUnavailableError';
    this.detail = detail;
  }
}

export class ApiRequestError extends Error {
  code?: string;
  fields?: string[];
  missingEpisodes?: number[];
  emptyEpisodes?: number[];
  detail: Record<string, unknown>;

  constructor(message: string, detail: Record<string, unknown>) {
    super(message);
    this.name = 'ApiRequestError';
    this.detail = detail;
    this.code = typeof detail.code === 'string' ? detail.code : undefined;
    this.fields = Array.isArray(detail.fields) ? detail.fields.map(String) : undefined;
    this.missingEpisodes = Array.isArray(detail.missing_episodes) ? detail.missing_episodes.map(Number) : undefined;
    this.emptyEpisodes = Array.isArray(detail.empty_episodes) ? detail.empty_episodes.map(Number) : undefined;
  }
}

export async function throwResponseError(resp: Response, fallback: string): Promise<never> {
  let detail: { code?: string; reason?: string; message?: string; [key: string]: unknown } | string | null = null;
  try {
    const body = await resp.json();
    detail = body?.detail ?? null;
  } catch {
    /* 非 JSON 响应 */
  }
  if (
    detail &&
    typeof detail === 'object' &&
    (detail.code === 'model_unavailable' || detail.code === 'video_dispatch_error')
  ) {
    throw new ModelUnavailableError(detail as ModelUnavailableDetail);
  }
  const message = typeof detail === 'string' ? detail : detail?.reason || detail?.message || fallback;
  if (detail && typeof detail === 'object') {
    throw new ApiRequestError(message || fallback, detail);
  }
  throw new Error(message || fallback);
}

export async function fetchApiModels(params: {
  mediaType?: 'image' | 'video';
  modelType?: 'llm' | 'vlm' | 't2i' | 'i2i' | 'video';
  ability?: string;
  verifiedOnly?: boolean;
} = {}): Promise<ApiModelOption[]> {
  const search = new URLSearchParams();
  if (params.mediaType) search.set('media_type', params.mediaType);
  if (params.modelType) search.set('model_type', params.modelType);
  if (params.ability) search.set('ability', params.ability);
  if (params.verifiedOnly) search.set('verified_only', 'true');
  // 列表随配置变更实时变化：禁止浏览器/代理缓存，避免保存后下拉仍显示旧模型
  const resp = await apiFetch(`/api/models${search.toString() ? `?${search.toString()}` : ''}`, { cache: 'no-store' });
  if (!resp.ok) throw new Error('获取模型列表失败');
  const data = await resp.json();
  return data.models || [];
}

/** 模型可用性判定（harden-model-selector-fallback）。
 * code 与后端 model_availability 对齐：not_registered / provider_missing /
 * provider_incomplete / missing_credentials / ""。不可用时 HTTP 仍为 200。
 */
export interface ModelAvailability {
  available: boolean;
  code: string;
  reason: string;
}

export async function fetchModelAvailability(model: string): Promise<ModelAvailability> {
  const search = new URLSearchParams({ model });
  const resp = await apiFetch(`/api/models/availability?${search.toString()}`, { cache: 'no-store' });
  if (!resp.ok) throw new Error('获取模型可用性失败');
  const data = await resp.json();
  return {
    available: Boolean(data?.available),
    code: String(data?.code ?? ''),
    reason: String(data?.reason ?? ''),
  };
}

export interface ModelTestResult {
  success: boolean;
  model_type: string;
  elapsed_ms: number;
  reason: string;
  detail?: string;
}

/** 自定义模型连通性测试（模型/供应商草稿或已保存条目均支持；媒体类会发起一次真实生成） */
export async function testCustomModel(payload: {
  model: Record<string, unknown>;
  provider: Record<string, unknown> | string;
  model_type: 'llm' | 'vlm' | 't2i' | 'i2i' | 'video';
}): Promise<ModelTestResult> {
  const resp = await apiFetch('/api/models/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '测试请求失败' }));
    throw new Error(typeof err.detail === 'string' ? err.detail : '测试请求失败');
  }
  return resp.json();
}

export async function fetchStandardTemplates(): Promise<StandardTemplateOption[]> {
  const resp = await apiFetch('/api/pipelines/standard/templates');
  if (!resp.ok) throw new Error('获取模版列表失败');
  const data = await resp.json();
  return data.templates || [];
}

export async function uploadMedia(file: File): Promise<{ filename: string; file_path: string }> {
  const formData = new FormData();
  formData.append('file', file);
  const resp = await apiFetch('/api/upload_media', {
    method: 'POST',
    body: formData,
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '上传失败' }));
    throw new Error(err.detail || '上传失败');
  }
  return resp.json();
}

export async function uploadArtifactImage(
  sessionId: string,
  stage: string,
  itemType: string,
  itemId: string,
  file: File,
): Promise<{ status: string; path: string; artifact: unknown; status_map: Record<string, string> }> {
  const formData = new FormData();
  formData.append('item_type', itemType);
  formData.append('item_id', itemId);
  formData.append('file', file);
  const resp = await apiFetch(`/api/project/${sessionId}/artifact/${stage}/upload_image`, {
    method: 'POST',
    body: formData,
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '上传图片失败' }));
    throw new Error(err.detail || '上传图片失败');
  }
  return resp.json();
}

export interface PipelineStreamError {
  /** http：服务端拒绝（含 401/404）；network：连不上或中途断开 */
  kind: 'http' | 'network';
  status?: number;
}

/** 解析单个 SSE 帧：支持 `data:` 多行、忽略心跳注释与其它字段。 */
function dispatchSseFrame(frame: string, onEvent: (event: PipelineTaskEvent) => void): void {
  const dataLines: string[] = [];
  for (const rawLine of frame.split(/\r?\n/)) {
    const line = rawLine.trimEnd();
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
  }
  if (!dataLines.length) return;
  try {
    onEvent(JSON.parse(dataLines.join('\n')) as PipelineTaskEvent);
  } catch {
    // 单个畸形帧不影响后续事件
  }
}

export function subscribePipelineTask(
  taskId: string,
  onEvent: (event: PipelineTaskEvent) => void,
  onError?: (error: PipelineStreamError) => void,
): () => void {
  // 原生 EventSource 无法携带 API 身份头（guip 下事件流 401），改用 fetch + 流读取。
  const controller = new AbortController();
  let closed = false;

  const close = () => {
    if (closed) return;
    closed = true;
    controller.abort();
  };

  void (async () => {
    try {
      const response = await apiFetch(
        `${STREAM_API_BASE}/api/tasks/${encodeURIComponent(taskId)}/events`,
        {
          method: 'GET',
          headers: { Accept: 'text/event-stream' },
          cache: 'no-store',
          signal: controller.signal,
        },
      );
      if (!response.ok || !response.body) {
        if (!closed) {
          onError?.({ kind: 'http', status: response.status });
          close();
        }
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (!closed) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        // 帧分隔符可能是 \n\n 或 \r\n\r\n，且可能跨 chunk 到达
        let boundary = buffer.search(/\r?\n\r?\n/);
        while (boundary !== -1) {
          const frame = buffer.slice(0, boundary);
          const separatorLength = buffer[boundary] === '\r' ? 4 : 2;
          buffer = buffer.slice(boundary + separatorLength);
          if (closed) break;
          dispatchSseFrame(frame, onEvent);
          boundary = buffer.search(/\r?\n\r?\n/);
        }
      }
    } catch {
      // 主动取消订阅（AbortError）不算任务失败
      if (!closed) onError?.({ kind: 'network' });
    } finally {
      close();
    }
  })();

  return close;
}

export async function startProject(params: {
  idea: string;
  file_path?: string;
  /** 剧本来源：idea=按灵感生成；upload=保真导入上传剧本 */
  script_source?: 'idea' | 'upload';
  style?: string;
  video_ratio?: string;
  video_resolution?: string;
  video_duration?: string;
  video_fps?: string;
  llm_model?: string;
  vlm_model?: string;
  image_t2i_model?: string;
  image_it2i_model?: string;
  video_model?: string;
  video_first_frame_model?: string;
  video_start_end_model?: string;
  video_reference_model?: string;
  video_generation_mode?: string;
  video_dispatch_mode?: 'auto' | 'manual';
  video_profile_id?: string;
  scene_number?: number;
  enable_concurrency?: boolean;
  web_search?: boolean;
  expand_idea?: boolean;
  episodes?: number;
}): Promise<{ session_id: string; status: string; params: unknown }> {
  const resp = await apiFetch('/api/project/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '项目创建失败' }));
    throw new Error(err.detail || '项目创建失败');
  }
  return resp.json();
}

export async function getProjectStatus(sessionId: string): Promise<ProjectStatus> {
  const resp = await apiFetch(`/api/project/${sessionId}/status`);
  if (!resp.ok) throw new Error('Failed to get project status');
  return resp.json();
}

// 兼容旧路由名；后端实际会通过统一的 workflow state 入口返回状态。
export async function getProjectStatusFromDisk(sessionId: string): Promise<ProjectStatus> {
  const resp = await apiFetch(`/api/project/${sessionId}/status/from_disk`);
  if (!resp.ok) throw new Error('Failed to get project status snapshot');
  return resp.json();
}

export async function getArtifact(sessionId: string, stage: string): Promise<{ artifact: unknown }> {
  const resp = await apiFetch(`/api/project/${sessionId}/artifact/${stage}`);
  if (!resp.ok) throw new Error(`Artifact for stage '${stage}' not found`);
  return resp.json();
}

export async function checkSceneAssets(sessionId: string, sceneNumber: number): Promise<{
  scene_number: number;
  reference_images: number;
  videos: number;
  shot_count: number;
}> {
  const resp = await apiFetch(`/api/project/${sessionId}/scene/${sceneNumber}/assets`);
  if (!resp.ok) return { scene_number: sceneNumber, reference_images: 0, videos: 0, shot_count: 0 };
  return resp.json();
}

export async function executeStage(
  sessionId: string,
  stage: string,
  inputData: Record<string, unknown> = {},
  signal?: AbortSignal,
): Promise<Response> {
  const resp = await fetchStreamRequest(`${STREAM_API_BASE}/api/project/${sessionId}/execute/${stage}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(inputData),
    signal,
  });
  if (!resp.ok) await throwResponseError(resp, '阶段执行失败');
  return resp;
}

export async function intervene(
  sessionId: string,
  stage: string,
  modifications: Record<string, unknown>,
): Promise<Response> {
  // Use STREAM_API_BASE to bypass Next.js proxy (SSE endpoint)
  const resp = await fetchStreamRequest(`${STREAM_API_BASE}/api/project/${sessionId}/intervene`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ stage, modifications }),
  });
  if (!resp.ok) await throwResponseError(resp, '修改请求失败');
  return resp;
}

export async function stopProject(sessionId: string): Promise<{ status: string }> {
  const resp = await apiFetch(`/api/project/${sessionId}/stop`, {
    method: 'POST',
  });
  return resp.json();
}

export async function updateModels(
  sessionId: string,
  models: Partial<Record<string, string | boolean>>,
): Promise<{ status: string }> {
  const resp = await apiFetch(`/api/project/${sessionId}/models`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(models),
  });
  const payload = (await resp.json().catch(() => null)) as { status?: string; detail?: unknown } | null;
  if (!resp.ok) {
    const detail = payload?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string'
          ? String((detail as { message?: string }).message)
          : '模型配置保存失败';
    throw new Error(message);
  }
  return { status: payload?.status || 'ok' };
}

/** 会话级偏好：自动运行、人工介入超时、精细估算开关、时长策略与目标。 */
export async function updatePreferences(
  sessionId: string,
  preferences: Record<string, unknown>,
): Promise<{ status: string; meta?: Record<string, unknown> }> {
  const resp = await apiFetch(`/api/project/${sessionId}/preferences`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(preferences),
  });
  const payload = (await resp.json().catch(() => null)) as
    | { status?: string; meta?: Record<string, unknown>; detail?: unknown }
    | null;
  if (!resp.ok) {
    const detail = payload?.detail;
    throw new Error(typeof detail === 'string' ? detail : '偏好保存失败');
  }
  return { status: payload?.status || 'ok', meta: payload?.meta };
}

export async function deleteSession(
  sessionId: string,
): Promise<{ status: string }> {
  const resp = await apiFetch(`/api/sessions/${sessionId}`, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: '删除失败' }));
    throw new Error(err.detail || '删除失败');
  }
  return resp.json();
}

export async function saveSelections(
  sessionId: string,
  stage: string,
  selections: Record<string, unknown>,
): Promise<{
  status: string;
  /** 写入与同步完成后的阶段状态表（可含 reconfirm） */
  status_map?: Record<string, string>;
  artifact?: unknown;
  stale_storyboards?: number[];
  stale_final_videos?: boolean;
}> {
  const resp = await apiFetch(`/api/project/${sessionId}/artifact/${stage}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(selections),
  });
  if (!resp.ok) await throwResponseError(resp, '保存选项失败');
  return resp.json();
}

export async function continueWorkflow(
  sessionId: string,
  // 从哪个阶段点确认就只确认哪个阶段（openspec: script-manual-edit-resync）；不传时后端仍用 current_stage
  stage?: string,
  options?: { allowFailedItems?: boolean },
): Promise<{
  status: string;
  next_stage?: string;
  status_map?: Record<string, string>;
  /** 拒绝继续时的可读原因（running / 状态不允许） */
  message?: string;
  openclaw?: string;
  current_status?: string;
}> {
  const resp = await apiFetch(`/api/project/${sessionId}/continue`, {
    method: 'POST',
    // 只在确实需要阶段或显式放行失败条目时带 body：无选项保持旧请求形状
    ...((stage || options?.allowFailedItems !== undefined)
      ? {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ...(stage ? { stage } : {}),
            ...(options?.allowFailedItems !== undefined
              ? { allow_failed_items: options.allowFailedItems }
              : {}),
          }),
        }
      : {}),
  });
  // 4xx/5xx MUST NOT 被当成“已确认”（否则阶段会被本地误置 completed 并接着跑后续阶段）
  if (!resp.ok) await throwResponseError(resp, '确认阶段失败');
  return resp.json();
}

export async function retryCastReparse(sessionId: string, attempt: number, baseVersion: string) {
  const resp = await apiFetch(`/api/project/${sessionId}/cast-reparse/retry`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ attempt, base_version: baseVersion }),
  });
  if (!resp.ok) await throwResponseError(resp, '重试人物/场景更新失败');
  return resp.json();
}

export async function acceptCastReparseStale(
  sessionId: string,
  acceptedAttempt: number,
  acceptedBaseVersion: string,
) {
  const resp = await apiFetch(`/api/project/${sessionId}/cast-reparse/accept-stale`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      accepted_attempt: acceptedAttempt,
      accepted_base_version: acceptedBaseVersion,
    }),
  });
  if (!resp.ok) await throwResponseError(resp, '接受旧人物/场景失败');
  return resp.json();
}

export async function stopCastReparse(sessionId: string) {
  const resp = await apiFetch(`/api/project/${sessionId}/cast-reparse/stop`, {
    method: 'POST',
  });
  if (!resp.ok) await throwResponseError(resp, '停止人物/场景更新失败');
  return resp.json();
}

export async function applyCastSuggestions(sessionId: string, ids: string[], baseVersion: string) {
  const resp = await apiFetch(`/api/project/${sessionId}/cast-suggestions/apply`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids, base_version: baseVersion }),
  });
  if (!resp.ok) await throwResponseError(resp, '采纳人物/场景建议失败');
  return resp.json();
}

/** 事件流空闲上限：后端心跳间隔 15s，取 3 倍作为断流判定阈值 */
export const STREAM_IDLE_TIMEOUT_MS = 45000;

/** 事件流长时间无数据（代理截断 / 半开连接）：按“未确认终态”处理，不得直接判失败 */
export class StreamIdleError extends Error {
  constructor() {
    super('执行流长时间无数据（判定为断流）');
    this.name = 'StreamIdleError';
  }
}

export async function* parseStreamEvents(
  response: Response,
  idleTimeoutMs: number = STREAM_IDLE_TIMEOUT_MS,
): AsyncGenerator<StreamEvent> {
  if (!response.body) return;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const readOnce = async (): Promise<ReadableStreamReadResult<Uint8Array>> => {
    if (!Number.isFinite(idleTimeoutMs) || idleTimeoutMs <= 0) return reader.read();
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([
        reader.read(),
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new StreamIdleError()), idleTimeoutMs);
        }),
      ]);
    } finally {
      if (timer) clearTimeout(timer);
    }
  };
  try {
    while (true) {
      const { done, value } = await readOnce();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() || ''; // keep incomplete trailing line in buffer
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const event: StreamEvent = JSON.parse(line);
          if (event.type !== 'heartbeat') yield event;
        } catch { /* skip malformed */ }
      }
    }
  } catch (error) {
    if (error instanceof StreamIdleError) {
      // 放弃悬挂的读取，避免半开连接继续占用连接池
      try { await reader.cancel(); } catch { /* ignore */ }
    }
    throw error;
  }
  // Process any remaining data in buffer after stream ends
  if (buffer.trim()) {
    try {
      const event: StreamEvent = JSON.parse(buffer);
      if (event.type !== 'heartbeat') yield event;
    } catch { /* skip malformed */ }
  }
}
