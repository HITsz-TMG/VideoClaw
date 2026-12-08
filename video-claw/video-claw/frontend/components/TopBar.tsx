'use client';

import React, { useState, useRef, useEffect } from 'react';
import { CheckCircle, Circle, Loader, Edit3, AlertCircle, Square, Zap, Settings2, ChevronDown } from 'lucide-react';
import clsx from 'clsx';
import {
  VIDEO_RATIOS,
  VIDEO_RESOLUTIONS,
  VIDEO_GENERATION_MODES,
  type ProviderGroup,
  type VideoGenerationMode,
  type VideoModelCapabilities,
} from '@/config/models';
import { fetchModelGroupsByType, fetchVideoModelGroupsByAbility, fetchVideoModelCapabilities } from '@/lib/modelRegistry';
import ProviderSelect from '@/components/ProviderSelect';
import ReferenceLimitHint from '@/components/ReferenceLimitHint';

import { apiFetch, useIdentity } from "@/lib/identityGuard";
import { withBasePath } from '@/lib/basePath';
import { fetchVideoProfiles, type VideoProfile } from '@/lib/videoPools';
import { saveGlobalGenerationDefaults } from '@/lib/generationDefaults';
const MODEL_SELECT_CLASS = 'bg-gray-50 border border-gray-200 rounded-lg px-2 py-1.5 text-xs text-gray-700 outline-none w-full';

export type StageStatus = 'pending' | 'running' | 'waiting' | 'completed' | 'error' | 'stopped';

export const STAGES = [
  { id: 'script_generation', name: '剧本生成', shortName: '剧本' },
  { id: 'character_design', name: '角色设计', shortName: '角色' },
  { id: 'storyboard', name: '分镜设计', shortName: '分镜' },
  { id: 'reference_generation', name: '参考图', shortName: '参考图' },
  { id: 'prompt_rewrite', name: '提示词改写', shortName: '改写' },
  { id: 'video_generation', name: '视频生成', shortName: '视频' },
  { id: 'post_production', name: '后期剪辑', shortName: '后期' },
] as const;

export type StageId = typeof STAGES[number]['id'];

/** 禁用态（默认）的阶段集合：不含 prompt_rewrite，与引入本阶段前的默认阶段集合一致 */
export const DEFAULT_ENABLED_STAGES: string[] = STAGES.map(s => s.id).filter(id => id !== 'prompt_rewrite');

let cachedEnabledStages: string[] | null = null;
let cachedEnabledStagesReady = false;
let cachedReferenceGenerationEnabled: boolean | null = null;
// 负缓存：后端停机/异常时避免组件随重挂反复打 /api/stages（短 TTL 后允许重试）
let negativeCacheUntil = 0;
const NEGATIVE_CACHE_TTL_MS = 60_000;

type EnabledStagesResult = { ids: string[]; ready: boolean };

async function fetchEnabledStagesResult(): Promise<EnabledStagesResult> {
  if (cachedEnabledStages && cachedEnabledStagesReady) {
    return { ids: cachedEnabledStages, ready: true };
  }
  if (Date.now() < negativeCacheUntil) return { ids: DEFAULT_ENABLED_STAGES, ready: false };
  try {
    const resp = await apiFetch('/api/stages');
    if (!resp.ok) {
      negativeCacheUntil = Date.now() + NEGATIVE_CACHE_TTL_MS;
      return { ids: DEFAULT_ENABLED_STAGES, ready: false };
    }
    const data = await resp.json();
    const rawStages = data?.stages;
    if (!Array.isArray(rawStages)) {
      negativeCacheUntil = Date.now() + NEGATIVE_CACHE_TTL_MS;
      return { ids: DEFAULT_ENABLED_STAGES, ready: false };
    }
    const ids: string[] = rawStages
      .map((s: { id?: string }) => s?.id)
      .filter((id: string | undefined): id is string => Boolean(id));
    const valid = ids.filter(id => STAGES.some(s => s.id === id));
    if (!valid.length) {
      // 空/非法阶段列表必须保持未知态，不得用默认阶段集合冒充已就绪。
      negativeCacheUntil = Date.now() + NEGATIVE_CACHE_TTL_MS;
      return { ids: DEFAULT_ENABLED_STAGES, ready: false };
    }
    cachedEnabledStages = valid;
    cachedReferenceGenerationEnabled = typeof data?.reference_generation_enabled === 'boolean'
      ? data.reference_generation_enabled
      : null;
    cachedEnabledStagesReady = true;
    return { ids: cachedEnabledStages, ready: true };
  } catch {
    negativeCacheUntil = Date.now() + NEGATIVE_CACHE_TTL_MS;
    return { ids: DEFAULT_ENABLED_STAGES, ready: false };
  }
}

/** 后端启用的阶段列表与 ready 状态；ready=false 时只能渲染静态骨架。 */
export function useEnabledStagesResult(): EnabledStagesResult {
  const [result, setResult] = useState<EnabledStagesResult>(() => ({
    ids: cachedEnabledStages || DEFAULT_ENABLED_STAGES,
    ready: Boolean(cachedEnabledStages && cachedEnabledStagesReady),
  }));
  useEffect(() => {
    if (cachedEnabledStages && cachedEnabledStagesReady) return;
    let cancelled = false;
    fetchEnabledStagesResult().then(next => {
      if (!cancelled) setResult(next);
    });
    return () => { cancelled = true; };
  }, []);
  return result;
}

/** 兼容旧调用：只返回阶段 id 列表。 */
export function useEnabledStages(): string[] {
  return useEnabledStagesResult().ids;
}

/** 参考图开关的权威判定；未知态不锁、不误报。 */
export function useReferenceGenerationEnabled(): { known: boolean; enabled: boolean } {
  const [flag, setFlag] = useState<{ known: boolean; enabled: boolean }>(() => ({
    known: cachedEnabledStagesReady && cachedReferenceGenerationEnabled !== null,
    enabled: cachedReferenceGenerationEnabled ?? true,
  }));
  useEffect(() => {
    if (cachedEnabledStagesReady && cachedReferenceGenerationEnabled !== null) return;
    let cancelled = false;
    fetchEnabledStagesResult().then(result => {
      if (cancelled || !result.ready || cachedReferenceGenerationEnabled === null) return;
      setFlag({ known: true, enabled: cachedReferenceGenerationEnabled });
    });
    return () => { cancelled = true; };
  }, []);
  return flag;
}

/** 设置页保存后清理模块级缓存；调用方随后整页刷新。 */
export function resetEnabledStagesCache(): void {
  cachedEnabledStages = null;
  cachedEnabledStagesReady = false;
  cachedReferenceGenerationEnabled = null;
  negativeCacheUntil = 0;
}

export interface ModelConfig {
  llm_model: string;
  vlm_model: string;
  image_t2i_model: string;
  image_it2i_model: string;
  video_model: string;
  video_first_frame_model: string;
  video_start_end_model: string;
  video_reference_model: string;
  video_generation_mode: VideoGenerationMode;
  video_ratio: string;
  video_resolution: string;
  /** 会话级时长覆盖（秒）；空串 = 跟随分镜时长 */
  video_duration: string;
  /** 会话级帧率；空串 = 服务端默认（不注入 fps 字段） */
  video_fps: string;
  video_dispatch_mode?: 'auto' | 'manual';
  video_profile_id?: string;
  enable_concurrency: boolean;
}

interface TopBarProps {
  /** null = 首页 */
  activeStage: string | null;
  stageStatuses: Record<string, StageStatus>;
  onStageClick: (stageId: string) => void;
  onHomeClick: () => void;
  /** 是否处于工作流中（有 sessionId） */
  hasSession: boolean;
  /** 是否正在执行 */
  isRunning: boolean;
  /** 停止执行 */
  onStop: () => void;
  /** 代理模式（自动执行全流程） */
  autoMode: boolean;
  onAutoModeChange: (auto: boolean) => void;
  /** 当前模型配置 */
  modelConfig?: ModelConfig;
  /** 模型配置变更 */
  onModelConfigChange?: (config: ModelConfig) => void;
  /** 项目状态（如 running, waiting, completed, stopped, idle, error 等） */
  projectStatus?: string;
  /** 当前阶段本地状态同步超时（workflow-poll-timeout-visibility）：顶栏显示“同步超时”角标 */
  timedOut?: boolean;
  /** 后台人物/场景重解析是否处于活动态 */
  castReparseActive?: boolean;
}

/* ─── 模型选择下拉面板 ─── */
function ModelSelector({
  config,
  onChange,
  isAdmin,
}: {
  config: ModelConfig;
  onChange: (config: ModelConfig) => void;
  isAdmin: boolean;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [videoCaps, setVideoCaps] = useState<VideoModelCapabilities | null>(null);
  const [clampHint, setClampHint] = useState('');
  const [capsReady, setCapsReady] = useState(false);
  const [llmProviders, setLlmProviders] = useState<ProviderGroup[]>([]);
  const [vlmProviders, setVlmProviders] = useState<ProviderGroup[]>([]);
  const [t2iProviders, setT2iProviders] = useState<ProviderGroup[]>([]);
  const [i2iProviders, setI2iProviders] = useState<ProviderGroup[]>([]);
  const [firstFrameVideoProviders, setFirstFrameVideoProviders] = useState<ProviderGroup[]>([]);
  const [startEndVideoProviders, setStartEndVideoProviders] = useState<ProviderGroup[]>([]);
  const [referenceVideoProviders, setReferenceVideoProviders] = useState<ProviderGroup[]>([]);
  const [videoPools, setVideoPools] = useState<VideoProfile[]>([]);
  const [savingGlobal, setSavingGlobal] = useState(false);
  const [globalMessage, setGlobalMessage] = useState('');
  const [globalError, setGlobalError] = useState('');
  const referenceFlag = useReferenceGenerationEnabled();
  const referenceLocked = referenceFlag.known && !referenceFlag.enabled;
  const effectiveMode = referenceLocked ? 'reference' : config.video_generation_mode;
  const referenceMode = effectiveMode === 'reference';
  const sessionReferenceMode = config.video_generation_mode === 'reference';

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    if (open) document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [open]);

  // 供模型不可用兜底弹窗「更换模型」按钮唤起本面板
  useEffect(() => {
    const openHandler = () => setOpen(true);
    window.addEventListener('open-model-selector', openHandler);
    return () => window.removeEventListener('open-model-selector', openHandler);
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchVideoProfiles()
      .then(payload => {
        if (cancelled) return;
        setVideoPools(payload.profiles || []);
        // 推荐池只用于展示；不得在自动模式下写回显式偏好。
      })
      .catch(() => {});
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchModelGroupsByType('llm')
      .then(groups => { if (!cancelled) setLlmProviders(groups); })
      .catch(() => {});
    fetchModelGroupsByType('vlm')
      .then(groups => { if (!cancelled) setVlmProviders(groups); })
      .catch(() => {});
    fetchModelGroupsByType('t2i')
      .then(groups => { if (!cancelled) setT2iProviders(groups); })
      .catch(() => {});
    fetchModelGroupsByType('i2i')
      .then(groups => { if (!cancelled) setI2iProviders(groups); })
      .catch(() => {});
    fetchVideoModelGroupsByAbility('first_frame_i2v')
      .then(groups => { if (!cancelled) setFirstFrameVideoProviders(groups); })
      .catch(() => {});
    fetchVideoModelGroupsByAbility('start_end_frame_i2v')
      .then(groups => { if (!cancelled) setStartEndVideoProviders(groups); })
      .catch(() => {});
    fetchVideoModelGroupsByAbility('reference_to_video')
      .then(groups => { if (!cancelled) setReferenceVideoProviders(groups); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  const update = (key: keyof ModelConfig, val: string | boolean) => {
    onChange({ ...config, video_generation_mode: effectiveMode, [key]: val });
  };

  const activeVideoModel =
    effectiveMode === 'start_end_frame'
      ? config.video_start_end_model
      : effectiveMode === 'reference'
        ? config.video_reference_model
        : config.video_first_frame_model;
  const activeVideoProviders =
    effectiveMode === 'start_end_frame'
      ? startEndVideoProviders
      : effectiveMode === 'reference'
        ? referenceVideoProviders
        : firstFrameVideoProviders;
  const activeVideoLabel = VIDEO_GENERATION_MODES.find(item => item.id === effectiveMode)?.label || '首帧生视频';

  // 供模型切换联动读取最新 config（避免 effect 依赖 config 导致重复触发）。
  // 渲染期不写 ref（react-hooks/refs）：改为提交后同步；读取方均为异步回调，时序等价。
  const configRef = useRef(config);
  useEffect(() => {
    configRef.current = config;
  }, [config]);

  // 切换模型即重置联动提示与就绪态（渲染期同步，替代 effect 内同步 setState；
  // 无模型时 capsLoading 由下方派生式计算，不依赖此处置位）
  const [clampSyncKey, setClampSyncKey] = useState(activeVideoModel);
  if (clampSyncKey !== activeVideoModel) {
    setClampSyncKey(activeVideoModel);
    setClampHint('');
    setCapsReady(false);
    if (!activeVideoModel) setVideoCaps(null);
  }

  // 切换模型时按新模型能力联动：夹取当前值并提示（能力未声明的维度不限制）
  useEffect(() => {
    if (!activeVideoModel) return;
    let cancelled = false;
    fetchVideoModelCapabilities(activeVideoModel)
      .then(caps => {
        if (cancelled) return;
        setVideoCaps(caps);
        setCapsReady(true);
        if (!caps) return;
        const current = configRef.current;
        const hints: string[] = [];
        const next: Partial<ModelConfig> = {};
        if (caps.ratios?.length && !caps.ratios.includes(current.video_ratio)) {
          next.video_ratio = caps.ratios[0];
          hints.push(`画幅 ${current.video_ratio}→${caps.ratios[0]}`);
        }
        if (caps.resolutions?.length && !caps.resolutions.includes(current.video_resolution)) {
          next.video_resolution = caps.resolutions[0];
          hints.push(`分辨率 ${current.video_resolution}→${caps.resolutions[0]}`);
        }
        if (current.video_duration) {
          const val = Number(current.video_duration);
          const min = caps.duration?.min;
          const max = caps.duration?.max;
          if (Number.isFinite(val)) {
            if (min != null && val < min) {
              next.video_duration = String(min);
              hints.push(`时长 ${val}→${min}s`);
            } else if (max != null && val > max) {
              next.video_duration = String(max);
              hints.push(`时长 ${val}→${max}s`);
            }
          }
        }
        if (current.video_fps) {
          const fpsList = caps.fps?.length ? caps.fps : null;
          if (!fpsList) {
            next.video_fps = '';
            hints.push('FPS 已重置（模型未声明）');
          } else if (!fpsList.includes(Number(current.video_fps))) {
            const nearest = fpsList.reduce((a, b) =>
              Math.abs(b - Number(current.video_fps)) < Math.abs(a - Number(current.video_fps)) ? b : a);
            next.video_fps = String(nearest);
            hints.push(`FPS ${current.video_fps}→${nearest}`);
          }
        }
        if (Object.keys(next).length) {
          onChange({ ...current, ...next });
          setClampHint(`已按模型能力调整：${hints.join('，')}`);
        }
      })
      .catch(() => { if (!cancelled) setCapsReady(true); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeVideoModel]);

  // 模型能力尚未就绪时不给出具期选项，避免首屏闪现未按能力过滤的默认集（如 11–15s、21:9）。
  // 无模型可联动时（activeVideoModel 为空）不视为加载中，直接展示全量选项。
  const capsLoading = !capsReady && Boolean(activeVideoModel);
  const ratioOptions = capsLoading
    ? []
    : videoCaps?.ratios?.length
      ? VIDEO_RATIOS.filter(r => videoCaps.ratios!.includes(r.id))
      : VIDEO_RATIOS;
  const resolutionOptions = capsLoading
    ? []
    : videoCaps?.resolutions?.length
      ? VIDEO_RESOLUTIONS.filter(r => videoCaps.resolutions!.includes(r.id))
      : VIDEO_RESOLUTIONS;
  const fpsOptions = capsLoading ? [] : videoCaps?.fps?.length ? videoCaps.fps : [];
  const durationMin = capsLoading ? 5 : Math.max(5, Math.min(videoCaps?.duration?.min ?? 5, videoCaps?.duration?.max ?? 15));
  const durationMax = capsLoading ? 0 : Math.max(durationMin, Math.min(videoCaps?.duration?.max ?? 15, durationMin + 19));
  const durationOptions: number[] = [];
  for (let v = durationMin; v <= durationMax; v++) durationOptions.push(v);

  const updateVideoMode = (mode: VideoGenerationMode) => {
    if (referenceFlag.known && !referenceFlag.enabled && mode !== 'reference') return;
    const nextModel =
      mode === 'start_end_frame'
        ? config.video_start_end_model
        : mode === 'reference'
          ? config.video_reference_model
          : config.video_first_frame_model;
    onChange({ ...config, video_generation_mode: mode, video_model: nextModel });
  };

  const updateActiveVideoModel = (model: string) => {
    if (effectiveMode === 'start_end_frame') {
      onChange({ ...config, video_generation_mode: effectiveMode, video_start_end_model: model, video_model: model });
    } else if (effectiveMode === 'reference') {
      onChange({ ...config, video_generation_mode: effectiveMode, video_reference_model: model, video_model: model });
    } else {
      onChange({ ...config, video_generation_mode: effectiveMode, video_first_frame_model: model, video_model: model });
    }
  };

  const saveAsGlobalDefault = async () => {
    setSavingGlobal(true);
    setGlobalMessage('');
    setGlobalError('');
    try {
      const result = await saveGlobalGenerationDefaults({
        models: {
          llm: config.llm_model,
          vlm: config.vlm_model,
          image_t2i: config.image_t2i_model,
          image_it2i: config.image_it2i_model,
          video_first_frame: config.video_first_frame_model,
          video_start_end: config.video_start_end_model,
          video_reference: config.video_reference_model,
        },
        generation: {
          video_ratio: config.video_ratio,
          video_resolution: config.video_resolution,
          video_duration: config.video_duration,
          video_fps: config.video_fps,
          video_generation_mode: effectiveMode,
          video_dispatch_mode: config.video_dispatch_mode || 'auto',
          video_profile_id: config.video_profile_id || '',
          enable_concurrency: config.enable_concurrency,
        },
      });
      const blocked = result.blockedFields.length
        ? `；以下字段由 .env 覆盖，保存后不会生效：${result.blockedFields.join('、')}`
        : '';
      setGlobalMessage(`已保存为全体默认，后续新建项目生效${blocked}`);
    } catch (e: unknown) {
      setGlobalError((e as Error | null)?.message || '保存全局生成配置失败');
    } finally {
      setSavingGlobal(false);
    }
  };

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen(!open)}
        className={clsx(
          'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all',
          open
            ? 'bg-blue-50 text-blue-700 ring-1 ring-blue-200'
            : 'text-gray-500 hover:bg-gray-50'
        )}
        title="生成配置"
      >
        <Settings2 className="w-3.5 h-3.5" />
        <span>生成配置</span>
        <ChevronDown className={clsx('w-3 h-3 transition-transform', open && 'rotate-180')} />
      </button>

      {open && (
        <div className="absolute right-0 top-full mt-1 w-72 max-h-[70vh] overflow-y-auto overscroll-contain bg-white rounded-xl shadow-lg border border-gray-200 p-3 z-50 space-y-2.5">
          <div className="flex items-center justify-between">
            <span className="text-[10px] text-gray-400 font-medium">视频调度</span>
            <div className="inline-flex rounded-md bg-gray-100 p-0.5">
              <button type="button" onClick={() => update('video_dispatch_mode', 'auto')} className={clsx('px-1.5 py-0.5 rounded text-[9px]', (config.video_dispatch_mode || 'auto') === 'auto' ? 'bg-white text-blue-600 shadow-sm' : 'text-gray-500')}>自动</button>
              <button type="button" onClick={() => update('video_dispatch_mode', 'manual')} className={clsx('px-1.5 py-0.5 rounded text-[9px]', config.video_dispatch_mode === 'manual' ? 'bg-white text-blue-600 shadow-sm' : 'text-gray-500')}>手动</button>
            </div>
          </div>
          {(config.video_dispatch_mode || 'auto') === 'auto' ? (
            <label className="flex flex-col gap-1">
              <span className="text-[10px] text-gray-400 font-medium">资源池</span>
              <select value={config.video_profile_id || ''} onChange={e => update('video_profile_id', e.target.value)} className={MODEL_SELECT_CLASS}>
                <option value="">默认推荐</option>
                {videoPools.map(pool => (
                  <option key={pool.id} value={pool.id} disabled={pool.state === 'not_ready'}>
                    {pool.name || pool.id} · {pool.state === 'ready' ? '就绪' : pool.state === 'busy' ? '忙碌可排队' : '未就绪'}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-gray-400 font-medium">LLM 模型</span>
            <ProviderSelect value={config.llm_model} providers={llmProviders} onChange={v => update('llm_model', v)} className={MODEL_SELECT_CLASS} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-gray-400 font-medium">VLM 评估模型</span>
            <ProviderSelect value={config.vlm_model} providers={vlmProviders} onChange={v => update('vlm_model', v)} className={MODEL_SELECT_CLASS} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-gray-400 font-medium">文生图</span>
            <ProviderSelect value={config.image_t2i_model} providers={t2iProviders} onChange={v => update('image_t2i_model', v)} className={MODEL_SELECT_CLASS} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-gray-400 font-medium">图生图{referenceMode ? '（reference 模式可选）' : ''}</span>
            <ProviderSelect value={config.image_it2i_model} providers={i2iProviders} onChange={v => update('image_it2i_model', v)} className={MODEL_SELECT_CLASS} />
            <ReferenceLimitHint modelId={config.image_it2i_model} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-gray-400 font-medium">视频生成方式</span>
            <select
              value={effectiveMode}
              onChange={e => updateVideoMode(e.target.value as VideoGenerationMode)}
              className="bg-gray-50 border border-gray-200 rounded-lg px-2 py-1.5 text-xs text-gray-700 outline-none w-full"
            >
              {VIDEO_GENERATION_MODES.map(item => (
                <option
                  key={item.id}
                  value={item.id}
                  disabled={Boolean(item.disabled) || (referenceFlag.known && !referenceFlag.enabled && item.id !== 'reference')}
                >
                  {item.label}
                </option>
              ))}
            </select>
            {referenceFlag.known && !referenceFlag.enabled && (
              <span className="text-[10px] text-amber-600">
                参考图阶段已禁用，仅支持参考图生视频。
                {!sessionReferenceMode && (
                  <button type="button" className="ml-1 underline" onClick={() => updateVideoMode('reference')}>
                    切换到 reference
                  </button>
                )}
              </span>
            )}
          </label>
          {config.video_dispatch_mode === 'manual' ? (
            <label className="flex flex-col gap-1">
              <span className="text-[10px] text-gray-400 font-medium">{activeVideoLabel}模型</span>
              <ProviderSelect value={activeVideoModel} providers={activeVideoProviders} onChange={updateActiveVideoModel} className={MODEL_SELECT_CLASS} />
            </label>
          ) : (
            <p className="text-[10px] text-gray-400">自动调度按资源池排队，不读取具体视频模型。</p>
          )}
          <label className="flex flex-col gap-1">
            <span className="text-[10px] text-gray-400 font-medium">{capsLoading ? '视频比例（加载模型能力中…）' : '视频比例'}</span>
            <div className="flex gap-0.5">
              {ratioOptions.map(r => (
                <button
                  key={r.id}
                  onClick={() => update('video_ratio', r.id)}
                  className={`flex flex-col items-center gap-0.5 p-1 rounded border transition-all ${
                    config.video_ratio === r.id
                      ? 'border-indigo-500 bg-indigo-50'
                      : 'border-gray-200 hover:border-gray-300'
                  }`}
                  title={r.label}
                >
                  <div
                    className="bg-gray-600 rounded-sm"
                    style={{
                      width: r.ratio === '16:9' ? '16px' :
                             r.ratio === '9:16' ? '9px' :
                             r.ratio === '1:1' ? '12px' :
                             r.ratio === '4:3' ? '14px' :
                             r.ratio === '3:4' ? '10px' :
                             '18px',
                      height: r.ratio === '16:9' ? '9px' :
                             r.ratio === '9:16' ? '16px' :
                             r.ratio === '1:1' ? '12px' :
                             r.ratio === '4:3' ? '10px' :
                             r.ratio === '3:4' ? '14px' :
                             '7px',
                    }}
                  />
                  <span className="text-[8px] text-gray-500">{r.label}</span>
                </button>
              ))}
            </div>
          </label>
          {/* 高级参数：默认折叠，可选项按所选模型能力联动 */}
          <div className="rounded-lg border border-gray-200">
            <button
              type="button"
              onClick={() => setAdvancedOpen(!advancedOpen)}
              className="flex w-full items-center justify-between px-2 py-1.5 text-[10px] text-gray-400 font-medium"
            >
              <span>高级参数（时长 / FPS / 分辨率）</span>
              <ChevronDown className={clsx('w-3 h-3 transition-transform', advancedOpen && 'rotate-180')} />
            </button>
            {advancedOpen && (
              <div className="space-y-2.5 px-2 pb-2">
                <label className="flex flex-col gap-1">
                  <span className="text-[10px] text-gray-400 font-medium">视频时长（秒）</span>
                  <select
                    value={config.video_duration}
                    onChange={e => update('video_duration', e.target.value)}
                    disabled={capsLoading}
                    className="bg-gray-50 border border-gray-200 rounded-lg px-2 py-1.5 text-xs text-gray-700 outline-none w-full disabled:opacity-60"
                  >
                    <option value="">{capsLoading ? '加载模型能力中…' : '跟随分镜'}</option>
                    {durationOptions.map(v => (
                      <option key={v} value={String(v)}>{v}s</option>
                    ))}
                  </select>
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[10px] text-gray-400 font-medium">帧率 FPS</span>
                  <select
                    value={config.video_fps}
                    onChange={e => update('video_fps', e.target.value)}
                    disabled={capsLoading}
                    className="bg-gray-50 border border-gray-200 rounded-lg px-2 py-1.5 text-xs text-gray-700 outline-none w-full disabled:opacity-60"
                  >
                    <option value="">默认（服务端）</option>
                    {fpsOptions.map(v => (
                      <option key={v} value={String(v)}>{v}</option>
                    ))}
                  </select>
                  {!capsLoading && !fpsOptions.length && (
                    <span className="text-[9px] text-gray-300">当前模型未声明 FPS 能力，设置后将被忽略</span>
                  )}
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[10px] text-gray-400 font-medium">视频分辨率</span>
                  <select
                    value={config.video_resolution}
                    onChange={e => update('video_resolution', e.target.value)}
                    disabled={capsLoading}
                    className="bg-gray-50 border border-gray-200 rounded-lg px-2 py-1.5 text-xs text-gray-700 outline-none w-full disabled:opacity-60"
                  >
                    {capsLoading && <option value="">加载模型能力中…</option>}
                    {resolutionOptions.map(item => (
                      <option key={item.id} value={item.id}>{item.label}</option>
                    ))}
                  </select>
                </label>
              </div>
            )}
          </div>
          {clampHint && (
            <p className="text-[10px] text-amber-600 leading-snug">{clampHint}</p>
          )}
          <label className="flex items-center gap-2 text-xs cursor-pointer select-none">
            <input
              type="checkbox"
              checked={!!config.enable_concurrency}
              onChange={e => update('enable_concurrency', e.target.checked)}
              className="w-3.5 h-3.5 rounded border-gray-300 text-blue-500 focus:ring-blue-500/30"
            />
            <span className="text-gray-500">并发生成</span>
          </label>
          {isAdmin && (
            <div className="space-y-1.5 border-t border-gray-100 pt-2">
              <button
                type="button"
                onClick={() => void saveAsGlobalDefault()}
                disabled={savingGlobal}
                className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-blue-500 px-2 py-1.5 text-[10px] font-medium text-white transition-colors hover:bg-blue-600 disabled:cursor-not-allowed disabled:bg-gray-300"
              >
                {savingGlobal ? <Loader className="h-3 w-3 animate-spin" /> : null}
                设为全体默认
              </button>
              <p className="text-[9px] text-gray-400">
                保存后所有成员新建项目生效；当前会话不变。
              </p>
              {globalMessage && <p className="text-[9px] text-green-600">{globalMessage}</p>}
              {globalError && <p className="text-[9px] text-red-500">{globalError}</p>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function TopBar({
  activeStage,
  stageStatuses,
  onStageClick,
  onHomeClick,
  hasSession,
  isRunning,
  onStop,
  autoMode,
  onAutoModeChange,
  modelConfig,
  onModelConfigChange,
  projectStatus,
  timedOut,
  castReparseActive = false,
}: TopBarProps) {
  const { ids: enabledStages } = useEnabledStagesResult();
  const { isAdmin } = useIdentity();
  const visibleStages = STAGES.filter(s => enabledStages.includes(s.id));
  const getStageIcon = (status: StageStatus, isActive: boolean) => {
    switch (status) {
      case 'completed':
        return <CheckCircle className="w-4 h-4 text-green-500" />;
      case 'running':
        return <Loader className="w-4 h-4 text-blue-500 animate-spin" />;
      case 'waiting':
        return <Edit3 className="w-4 h-4 text-amber-500" />;
      case 'error':
        return <AlertCircle className="w-4 h-4 text-red-500" />;
      default:
        return (
          <Circle
            className={clsx('w-4 h-4', isActive ? 'text-blue-400' : 'text-gray-300')}
          />
        );
    }
  };

  return (
    <>
    <header className="fixed top-0 right-0 left-[var(--app-sidebar-width)] z-30 h-14 bg-white border-b border-gray-200 flex items-center px-4 min-w-0 transition-[left] duration-300">
      {/* Logo & 名称 */}
      <button
        onClick={onHomeClick}
        className="flex items-center gap-2 mr-6 hover:opacity-80 transition-opacity flex-shrink-0"
      >
        <img
          src={withBasePath('/jtyh.png')}
          alt="Logo"
          className="w-8 h-8 rounded-lg object-contain"
        />
        <div className="flex flex-col leading-tight">
          <span className="font-bold text-sm text-gray-800 tracking-tight">
            交心-Video
          </span>
        </div>
      </button>

      {/* 分隔线 */}
      {hasSession && <div className="w-px h-6 bg-gray-200 mr-4 flex-shrink-0" />}

      {/* 阶段进度条 */}
      {hasSession && (
        <nav className="flex items-center gap-1 overflow-x-auto flex-1 min-w-0">
          {visibleStages.map((stage, idx) => {
            const status = stageStatuses[stage.id] || 'pending';
            const isActive = activeStage === stage.id;

            return (
              <React.Fragment key={stage.id}>
                {idx > 0 && (
                  <div
                    className={clsx(
                      'w-6 h-px flex-shrink-0',
                      stageStatuses[visibleStages[idx - 1].id] === 'completed'
                        ? 'bg-green-300'
                        : 'bg-gray-200'
                    )}
                  />
                )}
                <button
                  onClick={() => onStageClick(stage.id)}
                  className={clsx(
                    'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all whitespace-nowrap flex-shrink-0',
                    isActive
                      ? 'bg-blue-50 text-blue-700 ring-1 ring-blue-200'
                      : status === 'completed'
                        ? 'text-green-700 hover:bg-green-50'
                        : status === 'error'
                          ? 'text-red-600 hover:bg-red-50'
                          : 'text-gray-500 hover:bg-gray-50'
                  )}
                >
                  {getStageIcon(status, isActive)}
                  <span>{stage.shortName}</span>
                </button>
              </React.Fragment>
            );
          })}
        </nav>
      )}

      {/* 右侧控制区 */}
      <div className="ml-auto flex min-w-0 items-center justify-end gap-2 flex-shrink-0">
        {/* 模型选择（仅管理员可见；普通成员使用管理员统一配置） */}
        {hasSession && isAdmin && modelConfig && onModelConfigChange && (
          <ModelSelector
            config={modelConfig}
            onChange={onModelConfigChange}
            isAdmin={isAdmin}
          />
        )}

        {/* 代理模式切换 */}
        {hasSession && (
          <button
            onClick={() => onAutoModeChange(!autoMode)}
            className={clsx(
              'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all',
              autoMode
                ? 'bg-amber-50 text-amber-700 ring-1 ring-amber-200'
                : 'text-gray-500 hover:bg-gray-50'
            )}
            title={autoMode ? '代理模式：自动执行全流程' : '手动模式：每阶段需确认'}
          >
            <Zap className="w-3.5 h-3.5" />
            <span>{autoMode ? '自动' : '手动'}</span>
          </button>
        )}

        {/* 停止按钮 */}
        {(isRunning || castReparseActive) && (
          <button
            onClick={onStop}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-red-50 text-red-600 hover:bg-red-100 rounded-lg text-xs font-medium transition-colors ring-1 ring-red-200"
            title={isRunning && castReparseActive ? '停止阶段生成与人物/场景更新' : (isRunning ? '停止阶段生成' : '停止人物/场景更新')}
          >
            <Square className="w-3.5 h-3.5 fill-current" />
            <span>{isRunning && castReparseActive ? '停止生成与更新' : (isRunning ? '停止生成' : '停止更新')}</span>
          </button>
        )}

        {/* 本地状态同步超时角标（与面板内横幅同时可见） */}
        {timedOut && (
          <div
            className="px-2 py-1 rounded-lg text-xs font-medium flex items-center gap-1 bg-amber-50 text-amber-700 ring-1 ring-amber-200"
            title="本地状态同步已超时，实际执行状态尚未确认"
          >
            <AlertCircle className="w-3 h-3" />
            <span>同步超时</span>
          </div>
        )}

        {/* 项目状态（超时态下由上方“同步超时”角标取代“执行中”，故 timedOut 时不渲染本徽标） */}
        {hasSession && projectStatus && !timedOut && (
          <div
            className={clsx(
              'px-2 py-1 rounded-lg text-xs font-medium flex items-center gap-1',
              projectStatus === 'running' && 'bg-blue-50 text-blue-700',
              projectStatus === 'waiting' && 'bg-amber-50 text-amber-700',
              projectStatus === 'completed' && 'bg-green-50 text-green-700',
              projectStatus === 'pending' && 'bg-gray-50 text-gray-600',
              projectStatus === 'error' && 'bg-red-50 text-red-700',
              projectStatus === 'stopped' && 'bg-orange-50 text-orange-700'
            )}
            title="项目状态"
          >
            {projectStatus === 'running' && <Loader className="w-3 h-3 animate-spin" />}
            {projectStatus === 'waiting' && <Edit3 className="w-3 h-3" />}
            {projectStatus === 'error' && <AlertCircle className="w-3 h-3" />}
            <span>
              {projectStatus === 'running' ? '执行中' :
               projectStatus === 'waiting' ? '等待确认' :
               projectStatus === 'completed' ? '已完成' :
               projectStatus === 'pending' ? '空闲' :
               projectStatus === 'stopped' ? '已停止' :
               projectStatus === 'error' ? '出错' : projectStatus}
            </span>
          </div>
        )}

      </div>
    </header>
    <div className="h-14 flex-shrink-0" />
    </>
  );
}
