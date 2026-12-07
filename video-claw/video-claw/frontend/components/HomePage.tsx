'use client';

import React, { useState, useRef, useEffect } from 'react';
import { Sparkles, Play, Settings2, Clock, ArrowRight, Zap, CheckCircle, Trash2, X, Lock, ListOrdered, Upload, Loader2 } from 'lucide-react';
import clsx from 'clsx';
import { PROMPT_EXAMPLES } from '@/config/examples';
import {
  STYLES,
  VIDEO_RATIOS,
  VIDEO_RESOLUTIONS,
  VIDEO_GENERATION_MODES,
  type ProviderGroup,
  type VideoGenerationMode,
} from '@/config/models';
import { STAGES, useEnabledStagesResult, useReferenceGenerationEnabled } from './TopBar';
import { fetchModelGroupsByType, fetchVideoModelGroupsByAbility } from '@/lib/modelRegistry';
import ReferenceLimitHint from '@/components/ReferenceLimitHint';
import ProviderSelect from './ProviderSelect';

import { apiFetch, useIdentity } from "@/lib/identityGuard";
import { fetchVideoProfiles, type VideoProfilesPayload } from '@/lib/videoPools';
import { saveGlobalGenerationDefaults } from '@/lib/generationDefaults';
const HOME_MODEL_SELECT_CLASS = 'bg-white border border-gray-200 rounded-lg px-2.5 py-2 text-gray-700 outline-none';

export interface ProjectParams {
  idea: string;
  file_path?: string; // 上传的文件路径 (由后端返回的文件名)
  /** 剧本来源：idea=按灵感生成；upload=保真导入上传剧本 */
  script_source?: 'idea' | 'upload';
  style: string;
  video_ratio: string;
  video_resolution: string;
  video_duration?: string; // 会话级时长覆盖（秒）；空 = 跟随分镜
  video_fps?: string; // 会话级帧率；空 = 服务端默认
  llm_model: string;
  vlm_model: string;
  image_t2i_model: string;
  image_it2i_model: string;
  video_model: string;
  video_first_frame_model: string;
  video_start_end_model: string;
  video_reference_model: string;
  video_generation_mode: VideoGenerationMode;
  video_dispatch_mode?: 'auto' | 'manual';
  video_profile_id?: string;
  expand_idea?: boolean;
  enable_concurrency?: boolean;
  web_search?: boolean;
  episodes?: number;
  /** 每集目标时长（秒）：仅用户修改过输入时提交 */
  target_duration_seconds?: number;
}

interface HistoryItem {
  id: string;
  idea: string;
  style?: string;
  date: string;
  status: string;
  stages?: Record<string, string>;
}

interface HomePageProps {
  onStartProject: (params: ProjectParams, autoMode?: boolean) => void;
  onResumeProject: (sessionId: string) => void;
  onDeleteSession: (sessionId: string) => Promise<void>;
  history: HistoryItem[];
}

/* 根据 status 映射生成进度文本；只统计后端启用阶段，隐藏阶段不进入分子。 */
function stageProgressLabel(statusMap: Record<string, string> | undefined, enabledStageIds: string[]): { text: string; color: string } {
  const map = statusMap || {};
  const allowed = new Set(enabledStageIds);
  const completed = Object.keys(map).filter(k => allowed.has(k) && ["completed", "session_completed"].includes(map[k]));
  // reconfirm（产物已完成但上游输入已变）不计入完成数：进度回退是“需要重新确认”的真实信号，
  // 必须同时显式标出待确认个数，避免用户把回退误解为阶段被清空（openspec: stage-view-resync）。
  const reconfirm = Object.keys(map).filter(k => allowed.has(k) && map[k] === 'reconfirm').length;
  const suffix = reconfirm > 0 ? ` · 待确认 ${reconfirm}` : '';
  if (completed.length === 0) {
    return reconfirm > 0
      ? { text: `待确认 ${reconfirm} 个阶段`, color: 'text-amber-600' }
      : { text: '未开始', color: 'text-gray-400' };
  }
  if (completed.length >= enabledStageIds.length) return { text: `已完成${suffix}`, color: suffix ? 'text-amber-600' : 'text-green-600' };

  // 对比 STAGES 获取最后一个已完成的
  const lastStageId = STAGES.filter(s => completed.includes(s.id)).pop()?.id || completed[completed.length - 1];
  const stageDef = STAGES.find(s => s.id === lastStageId);
  const name = stageDef?.shortName || lastStageId;
  return { text: `已完成: ${name} (${completed.length}/${enabledStageIds.length})${suffix}`, color: suffix ? 'text-amber-600' : 'text-blue-600' };
}

export default function HomePage({ onStartProject, onResumeProject, onDeleteSession, history }: HomePageProps) {
  const { ids: enabledStages, ready: stagesReady } = useEnabledStagesResult();
  const referenceFlag = useReferenceGenerationEnabled();
  const { isAdmin } = useIdentity();
  const [idea, setIdea] = useState('');
  const [showSettings, setShowSettings] = useState(false);
  const [selectedStyle, setSelectedStyle] = useState('realistic');
  const [selectedLLM, setSelectedLLM] = useState('');
  const [selectedVLM, setSelectedVLM] = useState('');
  const [selectedT2I, setSelectedT2I] = useState('');
  const [selectedI2I, setSelectedI2I] = useState('');
  const [selectedFirstFrameVideo, setSelectedFirstFrameVideo] = useState('');
  const [selectedStartEndVideo, setSelectedStartEndVideo] = useState('');
  const [selectedReferenceVideo, setSelectedReferenceVideo] = useState('');
  const [selectedVideoMode, setSelectedVideoMode] = useState<VideoGenerationMode>('reference');
  const effectiveVideoMode: VideoGenerationMode = referenceFlag.known && !referenceFlag.enabled
    ? 'reference'
    : selectedVideoMode;
  const [dispatchMode, setDispatchMode] = useState<'auto' | 'manual'>('auto');
  const [selectedProfileId, setSelectedProfileId] = useState('');
  const [poolPayload, setPoolPayload] = useState<VideoProfilesPayload | null>(null);
  const [poolError, setPoolError] = useState('');
  const [selectedRatio, setSelectedRatio] = useState('16:9');
  const [selectedResolution, setSelectedResolution] = useState('768P');
  const [selectedDuration, setSelectedDuration] = useState('');
  const [selectedFps, setSelectedFps] = useState('');
  const [configLoading, setConfigLoading] = useState(true);
  const [configError, setConfigError] = useState('');
  const [savingGlobal, setSavingGlobal] = useState(false);
  const [globalMessage, setGlobalMessage] = useState('');
  const [globalError, setGlobalError] = useState('');
  const [enableConcurrency, setEnableConcurrency] = useState(true);
  const [episodes, setEpisodes] = useState(1);
  const [showEpisodesPanel, setShowEpisodesPanel] = useState(false);
  const [targetDuration, setTargetDuration] = useState(20);
  const [targetDurationTouched, setTargetDurationTouched] = useState(false);
  const [showDurationPanel, setShowDurationPanel] = useState(false);

  // 上传相关状态
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadedFile, setUploadedFile] = useState<{name: string, path: string} | null>(null);
  const [creationMode, setCreationMode] = useState<'idea' | 'upload'>('idea');

  // 管理模式状态
  const [manageMode, setManageMode] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState('');
  const [deleting, setDeleting] = useState(false);
  const [llmProviders, setLlmProviders] = useState<ProviderGroup[]>([]);
  const [vlmProviders, setVlmProviders] = useState<ProviderGroup[]>([]);
  const [t2iProviders, setT2iProviders] = useState<ProviderGroup[]>([]);
  const [i2iProviders, setI2iProviders] = useState<ProviderGroup[]>([]);
  const [firstFrameVideoProviders, setFirstFrameVideoProviders] = useState<ProviderGroup[]>([]);
  const [startEndVideoProviders, setStartEndVideoProviders] = useState<ProviderGroup[]>([]);
  const [referenceVideoProviders, setReferenceVideoProviders] = useState<ProviderGroup[]>([]);
  const activeVideoModel =
    effectiveVideoMode === 'start_end_frame'
      ? selectedStartEndVideo
      : effectiveVideoMode === 'reference'
        ? selectedReferenceVideo
        : selectedFirstFrameVideo;
  const modelConfigReady = Boolean(
    selectedLLM && selectedVLM && selectedT2I && (effectiveVideoMode === 'reference' || selectedI2I) && selectedRatio && selectedResolution
    && (dispatchMode === 'auto' || activeVideoModel)
  );
  const canStart = Boolean(
    (creationMode === 'upload' ? Boolean(uploadedFile) : (idea.trim() || uploadedFile))
    && modelConfigReady
    && !configLoading
    && stagesReady
  );

  useEffect(() => {
    let cancelled = false;
    fetchVideoProfiles()
      .then(payload => {
        if (cancelled) return;
        setPoolPayload(payload);
        // 推荐只展示；未显式选择时提交空 profile_id，交给后端默认推荐。
      })
      .catch((e: unknown) => { if (!cancelled) setPoolError((e as Error)?.message || '资源池不可用'); });
    return () => { cancelled = true; };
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

  useEffect(() => {
    let cancelled = false;
    const loadDefaultConfig = async () => {
      setConfigLoading(true);
      setConfigError('');
      try {
        const resp = await apiFetch('/api/config');
        if (!resp.ok) throw new Error('读取默认模型配置失败');
        const data = await resp.json();
        const models = data.config?.models || {};
        const generation = data.config?.generation || {};
        // Legacy config compatibility: older config.yaml only has models.video, so treat it as first-frame video.
        const firstFrameModel = models.video_first_frame || models.video;
        const startEndModel = models.video_start_end || 'wan2.7-i2v';
        const referenceModel = models.video_reference || 'wan2.7-r2v';
        const videoMode = (generation.video_generation_mode || 'reference') as VideoGenerationMode;
        const selectedModel = videoMode === 'start_end_frame' ? startEndModel : videoMode === 'reference' ? referenceModel : firstFrameModel;
        // i2i 是否必需由当前有效模式在 modelConfigReady 中判断；reference 模式允许缺省。
        if (!models.llm || !models.vlm || !models.image_t2i) {
          throw new Error('backend/config.yaml 缺少主流程默认模型');
        }
        if (cancelled) return;
        setSelectedStyle(generation.style || 'realistic');
        setSelectedLLM(models.llm);
        setSelectedVLM(models.vlm);
        setSelectedT2I(models.image_t2i);
        setSelectedI2I(models.image_it2i);
        setSelectedVideoMode(videoMode);
        setSelectedFirstFrameVideo(firstFrameModel);
        setSelectedStartEndVideo(startEndModel);
        setSelectedReferenceVideo(referenceModel);
        setDispatchMode(generation.video_dispatch_mode === 'manual' ? 'manual' : 'auto');
        setSelectedProfileId(String(generation.video_profile_id || ''));
        setEnableConcurrency(generation.enable_concurrency !== false);
        setSelectedRatio(generation.video_ratio || '16:9');
        setSelectedResolution(generation.video_resolution || '768P');
        setSelectedDuration(generation.video_duration ? String(generation.video_duration) : '');
        setSelectedFps(generation.video_fps ? String(generation.video_fps) : '');
      } catch (e: unknown) {
        if (!cancelled) setConfigError((e as Error | null)?.message || '读取默认模型配置失败');
      } finally {
        if (!cancelled) setConfigLoading(false);
      }
    };
    loadDefaultConfig();
    return () => { cancelled = true; };
  }, []);

  const handleDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setDeleteError('');
    try {
      await onDeleteSession(deleteTarget);
      setDeleteTarget(null);
    } catch (e: unknown) {
      setDeleteError((e as Error | null)?.message || '删除失败');
    } finally {
      setDeleting(false);
    }
  };

  const activeVideoProviders =
    effectiveVideoMode === 'start_end_frame'
      ? startEndVideoProviders
      : effectiveVideoMode === 'reference'
        ? referenceVideoProviders
        : firstFrameVideoProviders;

  const setActiveVideoModel = (value: string) => {
    if (effectiveVideoMode === 'start_end_frame') {
      setSelectedStartEndVideo(value);
    } else if (effectiveVideoMode === 'reference') {
      setSelectedReferenceVideo(value);
    } else {
      setSelectedFirstFrameVideo(value);
    }
  };

  const selectedVideoModeLabel = VIDEO_GENERATION_MODES.find(item => item.id === effectiveVideoMode)?.label || '首帧生视频';

  const handleStart = (auto?: boolean) => {
    if (!canStart) return;
    onStartProject({
      idea,
      file_path: uploadedFile?.path, // 如果上传了文件，传给后端
      script_source: creationMode,
      style: selectedStyle,
      video_ratio: selectedRatio,
      video_resolution: selectedResolution,
      video_duration: selectedDuration || undefined,
      video_fps: selectedFps || undefined,
      llm_model: selectedLLM,
      vlm_model: selectedVLM,
      image_t2i_model: selectedT2I,
      image_it2i_model: selectedI2I,
      video_generation_mode: effectiveVideoMode,
      video_dispatch_mode: dispatchMode,
      video_profile_id: dispatchMode === 'auto' ? (selectedProfileId || undefined) : undefined,
      video_first_frame_model: selectedFirstFrameVideo,
      video_start_end_model: selectedStartEndVideo,
      video_reference_model: selectedReferenceVideo,
      video_model: activeVideoModel,
      enable_concurrency: enableConcurrency,
      episodes: creationMode === 'upload' ? undefined : episodes,
      target_duration_seconds: targetDurationTouched ? targetDuration : undefined,
    }, auto);
  };

  const handleExampleClick = (text: string) => {
    setIdea(text);
  };

  const saveAsGlobalDefault = async () => {
    setSavingGlobal(true);
    setGlobalMessage('');
    setGlobalError('');
    try {
      const result = await saveGlobalGenerationDefaults({
        models: {
          llm: selectedLLM,
          vlm: selectedVLM,
          image_t2i: selectedT2I,
          image_it2i: selectedI2I,
          video_first_frame: selectedFirstFrameVideo,
          video_start_end: selectedStartEndVideo,
          video_reference: selectedReferenceVideo,
        },
        generation: {
          style: selectedStyle,
          video_ratio: selectedRatio,
          video_resolution: selectedResolution,
          video_duration: selectedDuration,
          video_fps: selectedFps,
          video_generation_mode: effectiveVideoMode,
          video_dispatch_mode: dispatchMode,
          video_profile_id: selectedProfileId,
          enable_concurrency: enableConcurrency,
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

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    const allowedExtensions = ['.doc', '.docx', '.txt', '.md', '.pdf'];
    const extension = file.name.substring(file.name.lastIndexOf('.')).toLowerCase();
    
    if (!allowedExtensions.includes(extension)) {
      alert(`仅支持 ${allowedExtensions.join(', ')} 格式的文件`);
      return;
    }

    setUploading(true);
    const formData = new FormData();
    formData.append('file', file);

    try {
      // 同源相对路径：由 next.config.ts 的 rewrites 代理到后端（与其余 /api/* 接口一致）。
      // 曾经这里拼接一个全仓从未定义的构建期寻址变量并回退硬编码本机端口，Docker 部署下
      // 浏览器必打该端口（宿主机无监听）→ ERR_CONNECTION_REFUSED。
      // 该寻址约束记在 OpenSpec capability「frontend-api-addressing」（非流式请求走同源相对路径 + 服务端 rewrite 代理）。
      const response = await apiFetch('/api/upload_file', {
        method: 'POST',
        body: formData,
      });

      if (!response.ok) {
        throw new Error('文件上传失败');
      }

      const data = await response.json();
      if (data.file_path) {
        // 记录已上传的文件信息，不修改输入框
        setUploadedFile({
          name: file.name,
          path: data.file_path
        });
      }
    } catch (error) {
      console.error('上传错误:', error);
      alert('上传提取内容失败，请重试');
    } finally {
      setUploading(false);
      // 清空 input 方便下次选择同一文件
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  return (
    <div className="h-full flex flex-col items-center overflow-y-auto bg-gray-50/50">
      {/* 主区域 - 居中 */}
      <div className="w-full max-w-6xl px-6 pt-16 pb-8 flex-shrink-0">
        {/* 标题 */}
        <div className="text-center mb-10">
          <div className="inline-flex items-center gap-2 mb-3">
            <Sparkles className="w-7 h-7 text-blue-500" />
            <h1 className="text-2xl font-bold text-gray-800">交心-Video</h1>
          </div>
          <p className="text-sm text-gray-500">
            输入你的创意，AI 将为你分步生成完整短片
          </p>
        </div>

        {/* 输入区域 */}
        <div className="bg-white rounded-2xl shadow-sm border border-gray-200 p-5 mb-6">
          <div className="flex flex-wrap items-center gap-2 mb-3">
            <span className="text-xs text-gray-500">创作方式</span>
            <div className="inline-flex rounded-lg bg-gray-100 p-0.5">
              <button
                onClick={() => setCreationMode('idea')}
                className={clsx(
                  'px-3 py-1 rounded-md text-xs font-medium transition-colors',
                  creationMode === 'idea' ? 'bg-white text-gray-800 shadow-sm' : 'text-gray-500 hover:text-gray-700'
                )}
              >
                灵感生成
              </button>
              <button
                onClick={() => setCreationMode('upload')}
                className={clsx(
                  'px-3 py-1 rounded-md text-xs font-medium transition-colors',
                  creationMode === 'upload' ? 'bg-white text-gray-800 shadow-sm' : 'text-gray-500 hover:text-gray-700'
                )}
              >
                导入剧本
              </button>
            </div>
            {creationMode === 'upload' && (
              <span className="text-xs text-gray-400">按原文保真解析，不重新生成</span>
            )}
          </div>
          {creationMode === 'idea' ? (
            <textarea
              value={idea}
              onChange={e => setIdea(e.target.value)}
              placeholder="描述你的视频创意... 例如：介绍交通银行"
              className="w-full bg-transparent text-sm text-gray-800 placeholder-gray-400 resize-none outline-none min-h-[100px]"
              onKeyDown={e => {
                if (e.key === 'Enter' && !e.shiftKey && (idea.trim() || uploadedFile)) {
                  e.preventDefault();
                  handleStart(false);
                }
              }}
            />
          ) : (
            <div className="min-h-[100px] flex flex-col justify-center gap-3 text-sm text-gray-500">
              <span>上传 Word / TXT / MD / PDF 剧本，系统将按原文保真解析为结构化剧本，并自动提取角色与场景。</span>
            </div>
          )}

          <div className="flex items-center justify-between mt-3 pt-3 border-t border-gray-100">
            <div className="flex items-center gap-3">
              <div className={clsx('relative', creationMode === 'upload' && 'hidden')}>
                <button
                  onClick={() => setShowEpisodesPanel(!showEpisodesPanel)}
                  className={clsx(
                    'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors',
                    showEpisodesPanel
                      ? 'bg-blue-50 text-blue-600'
                      : 'text-gray-400 hover:text-gray-600 hover:bg-gray-50'
                  )}
                >
                  <ListOrdered className="w-3.5 h-3.5" />
                  剧集: {episodes}集
                </button>

                {showEpisodesPanel && (
                  <>
                    <div 
                      className="fixed inset-0 z-10" 
                      onClick={() => setShowEpisodesPanel(false)}
                    />
                    <div className="absolute bottom-full left-0 mb-2 w-48 bg-white rounded-xl shadow-xl border border-gray-100 p-4 z-20 animate-in fade-in slide-in-from-bottom-2">
                      <div className="flex flex-col gap-3">
                        <div className="flex items-center justify-between">
                          <span className="text-xs font-semibold text-gray-700">设置总集数</span>
                          <span className="text-[10px] text-blue-500 font-bold bg-blue-50 px-1.5 py-0.5 rounded-full">
                            {episodes} 集
                          </span>
                        </div>
                        
                        <div className="flex items-center gap-2">
                          <button 
                            onClick={(e) => { e.stopPropagation(); setEpisodes(Math.max(1, episodes - 1)); }}
                            className="w-7 h-7 flex items-center justify-center rounded-lg bg-gray-50 text-gray-600 hover:bg-gray-100 active:scale-95 transition-all text-sm font-bold"
                          >
                            -
                          </button>
                          <input
                            type="range"
                            min={1}
                            max={2}
                            value={episodes}
                            onChange={(e) => setEpisodes(parseInt(e.target.value))}
                            className="flex-1 h-1.5 bg-gray-100 rounded-lg appearance-none cursor-pointer accent-blue-500"
                          />
                          <button 
                            onClick={(e) => { e.stopPropagation(); setEpisodes(Math.min(2, episodes + 1)); }}
                            className="w-7 h-7 flex items-center justify-center rounded-lg bg-gray-50 text-gray-600 hover:bg-gray-100 active:scale-95 transition-all text-sm font-bold"
                          >
                            +
                          </button>
                        </div>

                        <div className="space-y-1 border-t border-gray-50 pt-2">
                          <p className="text-[10px] text-gray-400 leading-tight">
                            • 每集预估时长 {targetDuration} 秒
                          </p>
                          <p className="text-[10px] text-blue-400/80 leading-tight">
                            • 最多设置 2 集
                          </p>
                        </div>
                      </div>
                    </div>
                  </>
                )}
              </div>

              <div className="relative">
                <button
                  onClick={() => setShowDurationPanel(!showDurationPanel)}
                  className={clsx(
                    'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors',
                    showDurationPanel
                      ? 'bg-blue-50 text-blue-600'
                      : 'text-gray-400 hover:text-gray-600 hover:bg-gray-50'
                  )}
                >
                  <Clock className="w-3.5 h-3.5" />
                  每集: {targetDuration}s
                </button>

                {showDurationPanel && (
                  <>
                    <div
                      className="fixed inset-0 z-10"
                      onClick={() => setShowDurationPanel(false)}
                    />
                    <div className="absolute bottom-full left-0 mb-2 w-60 bg-white rounded-xl shadow-xl border border-gray-100 p-4 z-20 animate-in fade-in slide-in-from-bottom-2">
                      <div className="flex flex-col gap-2">
                        <div className="flex items-center justify-between">
                          <span className="text-xs font-semibold text-gray-700">每集预估时长</span>
                          <span className="text-[10px] text-blue-500 font-bold bg-blue-50 px-1.5 py-0.5 rounded-full">
                            5–120 秒
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          <input
                            type="number"
                            min={5}
                            max={120}
                            value={targetDuration}
                            onChange={(e) => {
                              const raw = parseInt(e.target.value || '30', 10);
                              const next = Number.isFinite(raw) ? Math.min(120, Math.max(5, raw)) : 30;
                              setTargetDuration(next);
                              setTargetDurationTouched(true);
                            }}
                            className="w-full bg-white border border-gray-200 rounded-lg px-2.5 py-1.5 text-sm text-gray-700 outline-none"
                          />
                          <span className="text-xs text-gray-400">秒</span>
                        </div>
                        <p className="text-[10px] text-gray-400 leading-tight">
                          {creationMode === 'upload'
                            ? '集数以剧本分集标记为准；未修改本输入时以剧本标注片长为准。'
                            : `共 ${episodes} 集 × 每集 ${targetDuration}s ≈ 预计总时长 ${episodes * targetDuration}s`}
                        </p>
                      </div>
                    </div>
                  </>
                )}
              </div>

              <button
                onClick={() => setShowSettings(!showSettings)}
                className={clsx(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors',
                  showSettings
                    ? 'bg-blue-50 text-blue-600'
                    : 'text-gray-400 hover:text-gray-600 hover:bg-gray-50'
                )}
              >
                <Settings2 className="w-3.5 h-3.5" />
                生成配置
              </button>
            </div>
            <div className="flex items-center gap-2">
              {/* 隐藏的文件输入框 */}
              <input
                type="file"
                ref={fileInputRef}
                onChange={handleFileUpload}
                accept=".doc,.docx,.txt,.md,.pdf"
                className="hidden"
              />
              <button
                onClick={() => {
                  if (uploadedFile) {
                    setUploadedFile(null); // 已有文件则点击取消
                  } else {
                    fileInputRef.current?.click();
                  }
                }}
                disabled={uploading}
                className={clsx(
                  'flex items-center gap-2 px-5 py-2 rounded-xl text-sm font-medium transition-colors border shadow-sm relative',
                  uploading
                    ? 'bg-gray-50 text-gray-400 cursor-not-allowed border-gray-100'
                    : uploadedFile
                    ? 'bg-blue-50 text-blue-600 border-blue-100 hover:bg-blue-100'
                    : 'bg-white text-gray-600 hover:bg-gray-50 border-gray-200'
                )}
                title={uploadedFile ? `已选择: ${uploadedFile.name} (点击取消)` : (creationMode === 'upload' ? "导入剧本 (Word/TXT/MD/PDF)" : "上传文档 (Word/TXT/MD)")}
              >
                {uploading ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : uploadedFile ? (
                  <CheckCircle className="w-4 h-4" />
                ) : (
                  <Upload className="w-4 h-4" />
                )}
                {uploading ? '上传中...' : uploadedFile ? `已选: ${uploadedFile.name.length > 8 ? uploadedFile.name.substring(0, 8) + '...' : uploadedFile.name}` : (creationMode === 'upload' ? '导入剧本' : '上传文件')}
                {uploadedFile && (
                  <div className="absolute -top-1 -right-1 bg-red-500 text-white rounded-full p-0.5">
                    <X className="w-2.5 h-2.5" />
                  </div>
                )}
              </button>
              <button
                onClick={() => handleStart(false)}
                disabled={!canStart}
                className={clsx(
                  'flex items-center gap-2 px-5 py-2 rounded-xl text-sm font-medium transition-colors',
                  canStart
                    ? 'bg-blue-500 text-white hover:bg-blue-600 shadow-sm'
                    : 'bg-gray-100 text-gray-400 cursor-not-allowed'
                )}
              >
                <Play className="w-4 h-4" />
                {creationMode === 'upload' ? '开始解析' : '逐步创作'}
              </button>
              {creationMode === 'idea' && (
                <button
                  onClick={() => handleStart(true)}
                  disabled={!canStart}
                  className={clsx(
                    'flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium transition-colors',
                    canStart
                      ? 'bg-amber-500 text-white hover:bg-amber-600 shadow-sm'
                      : 'bg-gray-100 text-gray-400 cursor-not-allowed'
                  )}
                  title={`自动执行全部 ${enabledStages.length} 个阶段，无需手动确认`}
                >
                  <Zap className="w-4 h-4" />
                  一键生成
                </button>
              )}
            </div>
          </div>
          {(configLoading || configError) && (
            <div className={clsx('mt-3 text-xs', configError ? 'text-red-500' : 'text-gray-400')}>
              {configError
                ? (isAdmin ? configError : '管理员尚未完成生成配置，请联系管理员')
                : (isAdmin ? '正在读取 backend/config.yaml 中的默认模型...' : '正在读取生成配置...')}
            </div>
          )}

          {/* 生成配置面板：普通成员仅保留风格/分辨率/画幅/生成方式/并发 */}
          {showSettings && (
            <div className="mt-4 p-4 bg-gray-50 rounded-xl space-y-4 text-xs max-h-[60vh] overflow-y-auto overscroll-contain pr-3">
              <div className="grid grid-cols-1 gap-3">
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">风格</span>
                  <select
                    value={selectedStyle}
                    onChange={e => setSelectedStyle(e.target.value)}
                    className="bg-white border border-gray-200 rounded-lg px-2.5 py-2 text-gray-700 outline-none"
                  >
                    {STYLES.map(s => (
                      <option key={s.id} value={s.id}>{s.label}</option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">视频分辨率</span>
                  <select
                    value={selectedResolution}
                    onChange={e => setSelectedResolution(e.target.value)}
                    className="bg-white border border-gray-200 rounded-lg px-2.5 py-2 text-gray-700 outline-none min-h-[40px]"
                  >
                    {VIDEO_RESOLUTIONS.map(item => (
                      <option key={item.id} value={item.id}>{item.label}</option>
                    ))}
                  </select>
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">视频长宽比</span>
                  <div className="flex gap-1">
                    {VIDEO_RATIOS.map(r => (
                      <button
                        key={r.id}
                        onClick={() => setSelectedRatio(r.id)}
                        className={`flex flex-col items-center gap-1 p-2 rounded-lg border transition-all ${
                          selectedRatio === r.id
                            ? 'border-indigo-500 bg-indigo-50'
                            : 'border-gray-200 hover:border-gray-300'
                        }`}
                        title={r.label}
                      >
                        <div
                          className="bg-gray-700 rounded-sm"
                          style={{
                            width: r.ratio === '16:9' ? '32px' :
                                   r.ratio === '9:16' ? '18px' :
                                   r.ratio === '1:1' ? '24px' :
                                   r.ratio === '4:3' ? '28px' :
                                   r.ratio === '3:4' ? '20px' :
                                   r.ratio === '3:2' ? '30px' :
                                   r.ratio === '2:3' ? '20px' :
                                   r.ratio === '5:4' ? '28px' :
                                   r.ratio === '4:5' ? '22px' :
                                   r.ratio === '9:21' ? '15px' :
                                   '36px',
                            height: r.ratio === '16:9' ? '18px' :
                                   r.ratio === '9:16' ? '32px' :
                                   r.ratio === '1:1' ? '24px' :
                                   r.ratio === '4:3' ? '21px' :
                                   r.ratio === '3:4' ? '28px' :
                                   r.ratio === '3:2' ? '20px' :
                                   r.ratio === '2:3' ? '30px' :
                                   r.ratio === '5:4' ? '22px' :
                                   r.ratio === '4:5' ? '28px' :
                                   r.ratio === '9:21' ? '35px' :
                                   '15px',
                          }}
                        />
                        <span className="text-[10px] text-gray-500">{r.label}</span>
                      </button>
                    ))}
                  </div>
                </label>
              </div>

              {isAdmin && (
              <div className="space-y-3 border-t border-gray-200/70 pt-4">
                <div className="flex items-center justify-between">
                  <span className="text-gray-500 font-semibold">视频调度</span>
                  <div className="inline-flex rounded-lg bg-white border border-gray-200 p-0.5">
                    <button
                      onClick={() => setDispatchMode('auto')}
                      className={clsx('px-2.5 py-1 rounded-md text-[11px]', dispatchMode === 'auto' ? 'bg-blue-50 text-blue-600' : 'text-gray-500')}
                    >
                      自动调度（推荐）
                    </button>
                    <button
                      onClick={() => setDispatchMode('manual')}
                      className={clsx('px-2.5 py-1 rounded-md text-[11px]', dispatchMode === 'manual' ? 'bg-blue-50 text-blue-600' : 'text-gray-500')}
                    >
                      手动指定模型
                    </button>
                  </div>
                </div>
                {dispatchMode === 'auto' ? (
                  <div className="space-y-1.5">
                    <select
                      value={selectedProfileId}
                      onChange={e => setSelectedProfileId(e.target.value)}
                      className="w-full bg-white border border-gray-200 rounded-lg px-2.5 py-2 text-gray-700 outline-none"
                    >
                      <option value="">由后端按默认推荐选池</option>
                      {(poolPayload?.profiles || []).map(profile => (
                        <option key={profile.id} value={profile.id} disabled={profile.state === 'not_ready'}>
                          {profile.name || profile.id} · {profile.state === 'ready' ? '就绪' : profile.state === 'busy' ? '忙碌可排队' : '未就绪'}
                        </option>
                      ))}
                    </select>
                    <p className="text-[10px] text-gray-400">
                      {poolError || (poolPayload?.profiles?.length
                        ? '自动调度会按资源池排队；忙碌池仍可提交等待。'
                        : '暂无已配置资源池；可先创建项目，或到设置页完成实例配置。')}
                    </p>
                  </div>
                ) : null}
              </div>
              )}

              <div className="space-y-3 border-t border-gray-200/70 pt-4">
                <div className="flex items-center justify-between">
                  <span className="text-gray-500 font-semibold">{isAdmin ? '模型配置' : '生成设置'}</span>
                  <span className="text-[10px] text-gray-400">
                    {isAdmin ? '用于主流程各阶段调用' : '模型由管理员统一配置'}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-3">
                {isAdmin && (
                  <>
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">LLM 模型</span>
                  <ProviderSelect
                    value={selectedLLM}
                    providers={llmProviders}
                    onChange={v => setSelectedLLM(v)}
                    className={HOME_MODEL_SELECT_CLASS}
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">VLM 评估模型</span>
                  <ProviderSelect
                    value={selectedVLM}
                    providers={vlmProviders}
                    onChange={v => setSelectedVLM(v)}
                    className={HOME_MODEL_SELECT_CLASS}
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">文生图</span>
                  <ProviderSelect
                    value={selectedT2I}
                    providers={t2iProviders}
                    onChange={v => setSelectedT2I(v)}
                    className={HOME_MODEL_SELECT_CLASS}
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-gray-500 font-medium">图生图{effectiveVideoMode === 'reference' ? '（reference 模式可选）' : ''}</span>
                  <ProviderSelect
                    value={selectedI2I}
                    providers={i2iProviders}
                    onChange={v => setSelectedI2I(v)}
                    className={HOME_MODEL_SELECT_CLASS}
                  />
                  <ReferenceLimitHint modelId={selectedI2I} />
                </label>
                  </>
                )}
                <label className="flex flex-col gap-1 col-span-2">
                  <span className="text-gray-500 font-medium">视频生成方式</span>
                  <select
                    value={effectiveVideoMode}
                    onChange={e => {
                      const mode = e.target.value as VideoGenerationMode;
                      if (referenceFlag.known && !referenceFlag.enabled && mode !== 'reference') return;
                      setSelectedVideoMode(mode);
                    }}
                    className="bg-white border border-gray-200 rounded-lg px-2.5 py-2 text-gray-700 outline-none"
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
                    <span className="text-[10px] text-amber-600">参考图阶段已禁用，仅支持参考图生视频。</span>
                  )}
                </label>
                {isAdmin && (
                  <>
                {dispatchMode === 'manual' ? (
                  <label className="flex flex-col gap-1 col-span-2">
                    <span className="text-gray-500 font-medium">{selectedVideoModeLabel}模型</span>
                    <ProviderSelect
                      value={activeVideoModel}
                      providers={activeVideoProviders}
                      onChange={v => setActiveVideoModel(v)}
                      className={HOME_MODEL_SELECT_CLASS}
                    />
                  </label>
                ) : (
                  <p className="col-span-2 text-[10px] text-gray-400">
                    自动调度无需选择具体视频模型；需要临时指定时切到“手动指定模型”。
                  </p>
                )}
                  </>
                )}
                <label className="flex items-center gap-2 text-sm cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={enableConcurrency}
                    onChange={e => setEnableConcurrency(e.target.checked)}
                    className="w-4 h-4 rounded border-gray-300 text-blue-500 focus:ring-blue-500/30"
                  />
                  <span className="text-gray-600">并发生成</span>
                </label>
                {!isAdmin && (
                  <p className="col-span-2 text-[10px] text-gray-400">
                    模型、时长与调度由管理员统一配置；普通成员可调整以上生成设置。
                  </p>
                )}
                </div>
              </div>

              {isAdmin && (
              <div className="space-y-2 border-t border-gray-200/70 pt-4">
                <button
                  type="button"
                  onClick={() => void saveAsGlobalDefault()}
                  disabled={savingGlobal}
                  className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-500 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-blue-600 disabled:cursor-not-allowed disabled:bg-gray-300"
                >
                  {savingGlobal ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                  设为全体默认
                </button>
                <p className="text-[10px] text-gray-400">
                  保存后所有成员新建的项目使用该配置；当前已存在项目不受影响。
                </p>
                {globalMessage && <p className="text-[10px] text-green-600">{globalMessage}</p>}
                {globalError && <p className="text-[10px] text-red-500">{globalError}</p>}
              </div>
              )}
            </div>
          )}
        </div>

        {/* 示例卡片 */}
        <div className="mb-10">
          <h3 className="text-xs font-medium text-gray-400 uppercase tracking-wider mb-3">
            灵感示例
          </h3>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-2.5">
            {PROMPT_EXAMPLES.map((ex, idx) => (
              <button
                key={idx}
                onClick={() => handleExampleClick(ex.text)}
                className="text-left p-3.5 bg-white rounded-xl border border-gray-200 hover:border-blue-300 hover:shadow-sm transition-all group"
              >
                <div className="text-sm font-medium text-gray-700 group-hover:text-blue-600 transition-colors mb-1">
                  {ex.title}
                </div>
                <div className="text-xs text-gray-400 line-clamp-2">
                  {ex.description}
                </div>
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* 历史记录区域 */}
      {history.length > 0 && (
        <div className="w-full max-w-6xl px-6 pb-12 flex-shrink-0">
          <div className="flex items-center gap-2 mb-4">
            <Clock className="w-4 h-4 text-gray-400" />
            <h3 className="text-sm font-medium text-gray-600">历史记录</h3>
            <button
              onClick={() => setManageMode(m => !m)}
              className={`ml-auto text-xs px-2 py-0.5 rounded transition-colors ${
                manageMode ? 'bg-red-100 text-red-600' : 'bg-gray-100 text-gray-500 hover:bg-gray-200'
              }`}
            >
              {manageMode ? '完成' : '管理'}
            </button>
          </div>
          <div className="max-h-[60vh] overflow-y-auto pr-1">
            <div className="grid grid-cols-2 gap-3">
              {history.map(item => {
                const progress = stageProgressLabel(item.stages, enabledStages);
                return (
                <div key={item.id} className="relative group">
                  <div
                    onClick={() => !manageMode && onResumeProject(item.id)}
                    className={`w-full text-left p-4 bg-white rounded-xl border border-gray-200 hover:border-blue-300 hover:shadow-sm transition-all ${!manageMode ? 'cursor-pointer' : ''}`}
                  >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex-1 min-w-0">
                      <div className="text-sm font-medium text-gray-700 group-hover:text-blue-600 transition-colors truncate">
                        {item.idea}
                      </div>
                      <div className="flex items-center gap-2 mt-1.5 flex-wrap">
                        {item.style && (
                          <span className="text-[10px] bg-gray-100 text-gray-500 px-1.5 py-0.5 rounded">
                            {item.style}
                          </span>
                        )}
                        <span className="text-[10px] text-gray-400">{item.date}</span>
                      </div>
                      <div className={`flex items-center gap-1 mt-1.5 text-[10px] font-medium ${progress.color}`}>
                        {item.stages && Object.keys(item.stages).filter(k => enabledStages.includes(k) && ["completed", "session_completed"].includes(item.stages![k])).length >= enabledStages.length ? (
                          <CheckCircle className="w-3 h-3" />
                        ) : (
                          <span className="w-1.5 h-1.5 rounded-full bg-current flex-shrink-0" />
                        )}
                        <span>{progress.text}</span>
                      </div>
                    </div>
                    {manageMode ? (
                      <button
                        onClick={(e) => { e.stopPropagation(); setDeleteTarget(item.id); setDeleteError(''); }}
                        className="w-6 h-6 rounded-full bg-red-500 text-white flex items-center justify-center hover:bg-red-600 transition-colors flex-shrink-0 mt-0.5"
                        title="删除"
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    ) : (
                      <ArrowRight className="w-4 h-4 text-gray-300 group-hover:text-blue-400 transition-colors flex-shrink-0 mt-0.5" />
                    )}
                  </div>
                </div>
                </div>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {/* 删除确认弹窗 */}
      {deleteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="bg-white rounded-2xl shadow-xl w-80 p-6 relative">
            <button
              onClick={() => { setDeleteTarget(null); setDeleteError(''); }}
              className="absolute top-3 right-3 text-gray-400 hover:text-gray-600"
            >
              <X className="w-4 h-4" />
            </button>
            <div className="flex items-center gap-2 mb-4">
              <Trash2 className="w-4 h-4 text-red-500" />
              <h4 className="text-sm font-semibold text-gray-700">确认删除</h4>
            </div>
            <p className="text-xs text-gray-500 mb-6">删除后不可恢复，确定要删除此项目吗？</p>
            {deleteError && <p className="text-xs text-red-500 mb-2">{deleteError}</p>}
            <div className="flex gap-2">
              <button
                onClick={() => { setDeleteTarget(null); setDeleteError(''); }}
                className="flex-1 text-sm py-1.5 rounded-lg border border-gray-200 text-gray-600 hover:bg-gray-50"
              >
                取消
              </button>
              <button
                onClick={handleDelete}
                disabled={deleting}
                className="flex-1 text-sm py-1.5 rounded-lg bg-red-500 text-white hover:bg-red-600 disabled:opacity-50"
              >
                {deleting ? '删除中…' : '确认删除'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
