'use client';

import React, { useState, useRef, useEffect, useMemo } from 'react';
import { Image as ImageIcon, RefreshCw, ChevronLeft, ChevronRight, Loader, AlertCircle, ZoomIn, ImagePlus, Edit2, Save, X, Upload, Info } from 'lucide-react';
import type { StageViewProps } from './types';
import { FlaggedItemBanner } from './MissingInputs';
import { assetUrl, assetVersionLabel } from './utils';
import { uploadArtifactImage } from '@/lib/workflowApi';
import StageActions from './StageActions';
import StageProgress from './StageProgress';
import ImageLightbox from './ImageLightbox';
import RewriteResultBadge, { type RewriteResult } from './RewriteResultBadge';
import AssetEvaluationBadge, { type AssetEvaluation } from './AssetEvaluationBadge';
import {
  ImageUploadErrorDialog,
  ImageUploadSpecHint,
  validateImageFile,
} from '@/components/ImageUploadRules';

import { apiFetch } from "@/lib/identityGuard";
/* ─── 类型 ─── */
/** 场景/片段 ID 的短标签：兼容 seg_ / Scene_ 两种历史前缀。 */
function shortSceneLabel(id: string): string {
  return String(id ?? '').replace(/^(?:seg_|Scene_)/, '');
}

interface SceneItem {
  id: string;             // shot_001_01, shot_001_02, ...
  name: string;           // 场景1-镜头1
  index?: number;         // 全局编号
  description: string;    // 视觉提示词
  selected: string;       // 当前选中的文件路径
  versions: string[];     // 所有历史版本路径
  status?: 'pending' | 'done' | 'failed' | 'running';
  rewrite_result?: RewriteResult;
  /** Q9 评估状态白名单（旧产物可能缺失） */
  evaluation?: AssetEvaluation;
  /** 后端动态 JSON 附加字段（按消费处声明） */
  title?: string;
  episode?: number;
  episode_title?: string;
}

/** 本阶段 artifact 的本地结构（后端动态 JSON，按消费字段声明） */
interface ReferenceStageArtifact {
  scenes?: SceneItem[];
  scene_images?: Record<string, string>;
  /**
   * 跳过标记（reference-mode-skip-scene-images）：单一嵌套对象，
   * 仅作辅助证据；呈现与否以当前视频生成方式为首要判据。
   */
  skip?: { reason?: string; note?: string; mode?: string };
}

/** 剧集标题条目（scriptArtifact.episodes） */
interface EpisodeTitleItem {
  episode_number?: number;
  episode?: number;
  act_title?: string;
  title?: string;
}

/* ─── 水平滚动图片画廊 ─── */
function ImageGallery({
  versions,
  selected,
  onSelect,
  showPlaceholder,
}: {
  versions: string[];
  selected: string;
  onSelect: (path: string) => void;
  showPlaceholder?: boolean;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);

  const scroll = (dir: 'left' | 'right') => {
    if (!scrollRef.current) return;
    scrollRef.current.scrollBy({ left: dir === 'left' ? -260 : 260, behavior: 'smooth' });
  };

  if (!versions.length) {
    return (
      <div className="flex items-center justify-center h-full text-gray-400 text-xs">
        暂无图片
      </div>
    );
  }

  return (
    <div className="relative group">
      {versions.length > 1 && (
        <>
          <button
            onClick={() => scroll('left')}
            className="absolute left-0 top-1/2 -translate-y-1/2 z-10 w-7 h-7 rounded-full bg-white/90 shadow border border-gray-200 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity"
          >
            <ChevronLeft className="w-4 h-4 text-gray-600" />
          </button>
          <button
            onClick={() => scroll('right')}
            className="absolute right-0 top-1/2 -translate-y-1/2 z-10 w-7 h-7 rounded-full bg-white/90 shadow border border-gray-200 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity"
          >
            <ChevronRight className="w-4 h-4 text-gray-600" />
          </button>
        </>
      )}
      <div
        ref={scrollRef}
        className="flex gap-3 overflow-x-auto scrollbar-hide py-1 px-1"
        style={{ scrollbarWidth: 'none' }}
      >
        {versions.map((path, i) => {
          const isSelected = path === selected;
          return (
            <div
              key={path}
              onClick={() => onSelect(path)}
              className={`flex-shrink-0 cursor-pointer rounded-lg overflow-hidden transition-all ${
                isSelected
                  ? 'ring-3 ring-emerald-500 shadow-lg shadow-emerald-200'
                  : 'ring-1 ring-gray-200 hover:ring-gray-300 hover:shadow-md'
              }`}
            >
              <div className="relative group/img">
                <img
                  src={assetUrl(path)}
                  alt={`v${i + 1}`}
                  className="h-32 w-auto object-cover"
                  onError={(e) => { (e.target as HTMLImageElement).style.display = 'none'; }}
                />
                <button
                  onClick={(e) => { e.stopPropagation(); setLightboxIndex(i); }}
                  className="absolute top-1 right-1 w-6 h-6 rounded-full bg-black/40 flex items-center justify-center opacity-0 group-hover/img:opacity-100 transition-opacity hover:bg-black/60"
                  title="放大查看"
                >
                  <ZoomIn className="w-3 h-3 text-white" />
                </button>
              </div>
              <div className={`text-center text-[10px] py-0.5 ${
                isSelected ? 'bg-emerald-500 text-white font-medium' : 'bg-gray-50 text-gray-400'
              }`}>
                {assetVersionLabel(path, i)}
              </div>
            </div>
          );
        })}
        {showPlaceholder && (
          <div className="flex-shrink-0 flex items-center justify-center h-32 aspect-video bg-gray-50 rounded-lg border border-dashed border-gray-200">
            <div className="flex items-center gap-2 text-gray-400 text-xs">
              <Loader className="w-4 h-4 animate-spin" />
              <span>生成中...</span>
            </div>
          </div>
        )}
      </div>
      {lightboxIndex !== null && (
        <ImageLightbox
          images={versions}
          initialIndex={lightboxIndex}
          onClose={() => setLightboxIndex(null)}
        />
      )}
    </div>
  );
}

/* ─── 场景行 ─── */
function SceneRow({
  scene,
  canEdit,
  editDesc,
  onDescChange,
  onRegenerate,
  onSelectVersion,
  onSavePrompt,
  isStageRunning,
  isRegenerating,
  isEditing,
  onToggleEdit,
  getSelected,
  allowMissingGenerate,
  onCancelEdit,
  onUploadImage,
  isUploading,
  stagesReady,
}: {
  scene: SceneItem;
  canEdit: boolean;
  editDesc: string;
  onDescChange: (val: string) => void;
  onRegenerate: () => void;
  onSelectVersion: (path: string) => void;
  onSavePrompt: () => void;
  isStageRunning?: boolean;
  isRegenerating?: boolean;
  isEditing?: boolean;
  onToggleEdit?: () => void;
  getSelected: (scene: SceneItem) => string;
  allowMissingGenerate?: boolean;
  onCancelEdit?: () => void;
  onUploadImage: (file: File) => void;
  isUploading?: boolean;
  stagesReady: boolean;
}) {
  const isRunning = scene.status === 'running' || isRegenerating;
  const isPending = scene.status === 'pending';
  const isFailed = scene.status === 'failed' && !isRegenerating;
  const hasImage = Boolean(getSelected(scene)) || scene.versions.length > 0;
  const canGenerateMissing = Boolean(allowMissingGenerate) && !hasImage && !isRunning && !isRegenerating;
  const canShowRegenerate = !isRunning && !isPending && (hasImage || isFailed || canGenerateMissing);
  const hasChanges = editDesc !== scene.description;

  return (
    <div className={`flex flex-col xl:flex-row border rounded-xl overflow-hidden bg-white ${
      isFailed ? 'border-red-200' : 'border-gray-200'
    }`}>
      {/* 左侧: 提示词 */}
      <div className="w-full xl:w-80 xl:flex-shrink-0 p-4 border-b xl:border-b-0 xl:border-r border-gray-100 flex flex-col">
        <div className="flex items-center gap-2 mb-2">
          <RewriteResultBadge rewriteResult={scene.rewrite_result} />
          <span className="flex items-center justify-center h-6 px-1.5 rounded-full bg-emerald-100 text-emerald-700 text-[10px] font-bold flex-shrink-0 whitespace-nowrap">
            {scene.index ?? shortSceneLabel(scene.id)}
          </span>
          <span className="text-sm font-semibold text-gray-800 truncate">{scene.name || scene.title || `片段 ${scene.index ?? shortSceneLabel(scene.id)}`}</span>
          <AssetEvaluationBadge evaluation={scene.evaluation} />
          {isPending && (
            <span className="text-[10px] bg-gray-50 text-gray-500 px-1.5 py-0.5 rounded">等待中</span>
          )}
          {isRunning && (
            <span className="inline-flex items-center gap-1 text-[10px] bg-amber-50 text-amber-600 px-1.5 py-0.5 rounded">
              <Loader className="w-2.5 h-2.5 animate-spin" />生成中
            </span>
          )}
          {isFailed && (
            <span className="text-[10px] bg-red-50 text-red-500 px-1.5 py-0.5 rounded">失败</span>
          )}
          {/* 编辑/保存按钮 */}
          {canEdit && !isStageRunning && (
            isEditing ? (
              <div className="ml-auto flex gap-1">
                <button
                  onClick={onCancelEdit}
                  className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-gray-500 hover:bg-gray-100"
                >
                  <X className="w-3 h-3" />取消
                </button>
                <button
                  onClick={onSavePrompt}
                  disabled={!hasChanges}
                  className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors ${
                    hasChanges
                      ? 'text-white bg-emerald-500 hover:bg-emerald-600'
                      : 'text-gray-400 bg-gray-100 cursor-not-allowed'
                  }`}
                >
                  <Save className="w-3 h-3" />
                  保存
                </button>
              </div>
            ) : (
              <button
                onClick={onToggleEdit}
                className="ml-auto flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-blue-600 bg-blue-50 hover:bg-blue-100 transition-colors"
              >
                <Edit2 className="w-3 h-3" />
                编辑
              </button>
            )
          )}
        </div>
        {isEditing ? (
          <textarea
            value={editDesc}
            onChange={e => onDescChange(e.target.value)}
            rows={5}
            className="h-[120px] text-xs text-gray-600 bg-gray-50 border border-gray-200 rounded-lg p-2 resize-none focus:outline-none focus:ring-1 focus:ring-emerald-300"
          />
        ) : (
          <div className="h-[120px] overflow-y-auto pr-1 custom-scrollbar">
            <p className="text-xs text-gray-600 leading-relaxed whitespace-pre-wrap">{scene.description}</p>
          </div>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {canShowRegenerate && (
            <button
              onClick={onRegenerate}
              disabled={!stagesReady}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                isFailed
                  ? 'text-red-600 bg-red-50 hover:bg-red-100'
                  : 'text-emerald-600 bg-emerald-50 hover:bg-emerald-100'
              }`}
            >
              <RefreshCw className="w-3 h-3" />
              {isFailed ? '点击重试' : hasImage ? '重新生成' : '生成'}
            </button>
          )}
          {/* 上传闸门按条目判定（openspec: running-stage-write-visibility D7）：
              本条正在调图时置灰（避免在注定要等的行上做无效动作）；
              同片段的其他行与已完成/失败行仍可用，运行中的写入可见性由后端读模型保证。 */}
          <div className="relative group ml-auto">
            <label
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                !stagesReady
                  ? 'text-gray-400 bg-gray-100 cursor-not-allowed'
                  : isUploading
                    ? 'text-gray-400 bg-gray-100 cursor-wait'
                    : isRunning
                      ? 'text-gray-400 bg-gray-100 cursor-not-allowed'
                      : 'text-gray-600 bg-gray-100 hover:bg-gray-200 cursor-pointer'
              }`}
              aria-disabled={!stagesReady || isRunning || undefined}
              title={!stagesReady ? '阶段列表加载中，执行入口已禁用' : isRunning ? '本片段正在生成图片，完成后可上传自有图片' : undefined}
            >
              {isUploading ? <Loader className="w-3 h-3 animate-spin" /> : <Upload className="w-3 h-3" />}
              {isUploading ? '上传中...' : isRunning ? '本条生成中...' : '上传照片'}
              <input
                type="file"
                accept="image/*"
                className="hidden"
                disabled={!stagesReady || isUploading || isRunning}
                onChange={e => {
                  const file = e.target.files?.[0];
                  e.currentTarget.value = '';
                  if (file) onUploadImage(file);
                }}
              />
            </label>
            <ImageUploadSpecHint />
          </div>
        </div>
      </div>

      {/* 右侧: 图片画廊 / 占位 */}
      <div className="flex-1 min-w-0 p-3 flex items-center">
        {isRunning && !hasImage ? (
          <div className="flex items-center justify-center h-32 aspect-video bg-gray-50 rounded-lg border border-dashed border-gray-200">
            <div className="flex items-center gap-2 text-gray-400 text-xs">
              <Loader className="w-4 h-4 animate-spin" />
              <span>正在生成...</span>
            </div>
          </div>
        ) : !hasImage ? (
          <div className="flex items-center justify-center h-32 aspect-video bg-gray-50/60 rounded-lg border border-dashed border-gray-200">
            <div className="flex flex-col items-center gap-1 text-gray-400 text-xs">
              {isFailed ? (
                <>
              <AlertCircle className="w-4 h-4" />
                  <span>生成失败</span>
                  {!isRunning && (
                    <button
                      onClick={onRegenerate}
                      disabled={!stagesReady || isRegenerating}
                      className="mt-1 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[10px] font-medium text-red-600 bg-red-50 hover:bg-red-100 transition-colors disabled:text-gray-400 disabled:bg-gray-100 disabled:cursor-not-allowed"
                    >
                      <RefreshCw className="w-2.5 h-2.5" />
                      点击重试
                    </button>
                  )}
                </>
              ) : (
                <>
                  <ImagePlus className="w-4 h-4" />
                  <span>{isPending ? '等待生成...' : '暂无图片'}</span>
                  {canGenerateMissing && (
                    <button
                      onClick={onRegenerate}
                      disabled={!stagesReady || isRegenerating}
                      className="mt-1 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[10px] font-medium text-emerald-600 bg-emerald-50 hover:bg-emerald-100 transition-colors disabled:text-gray-400 disabled:bg-gray-100 disabled:cursor-not-allowed"
                    >
                      <RefreshCw className="w-2.5 h-2.5" />
                      生成
                    </button>
                  )}
                </>
              )}
            </div>
          </div>
        ) : (
          <div className="relative w-full">
            <ImageGallery
              versions={scene.versions}
              selected={getSelected(scene)}
              onSelect={onSelectVersion}
              showPlaceholder={isRunning}
            />
            {isFailed && (
              <button
                onClick={onRegenerate}
                disabled={!stagesReady}
                className="absolute top-1 right-1 z-10 flex items-center gap-1 px-2 py-1 rounded-lg text-[10px] font-medium text-white bg-red-500/80 hover:bg-red-600 shadow transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <RefreshCw className="w-2.5 h-2.5" />
                重试
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/* ─── 主组件 ─── */
export default function ReferenceStage({ state, sessionId, onConfirm, onIntervene, onExecute, onRegenerateStage, onUpdateArtifact, onArtifactMutated, onSaveSelections, showConfirm, isRunning, hasPendingItems, hasNextStageStarted, scriptArtifact, flaggedItems, onNavigateStage, videoGenerationMode, stagesReady = true }: StageViewProps) {
  const artifact = (state.artifact ?? {}) as ReferenceStageArtifact;
  // 跳过形态以“当前视频生成方式”为首要判据；skip 标记仅在 reference 下作辅助证据，
  // 历史残留标记在非 reference 模式下 MUST NOT 触发跳过说明（D5）
  const skipForm = videoGenerationMode === 'reference';
  // 兜底文案与后端 core/reference_skip.py::SKIP_NOTE 保持一致；改文案时需两处同步
  // （正常路径使用产物下发的 note，此处只用于标记缺失的历史产物）。
  const skipNote = artifact.skip?.note
    || '参考图生视频模式直接使用「角色/场景设计」阶段的选中素材，本阶段不生成分镜图。';
  const [editDescs, setEditDescs] = useState<Record<string, string>>({});
  const [selectedVersions, setSelectedVersions] = useState<Record<string, string>>({});
  const [regeneratingIds, setRegeneratingIds] = useState<Set<string>>(new Set());
  const regenerationStartCounts = useRef<Record<string, number>>({});
  const [editingIds, setEditingIds] = useState<Set<string>>(new Set());
  const [savingIds, setSavingIds] = useState<Set<string>>(new Set());
  const [uploadingIds, setUploadingIds] = useState<Set<string>>(new Set());
  const [uploadError, setUploadError] = useState<string | null>(null);

  // 提取剧集标题映射
  const episodeTitleMap = React.useMemo(() => {
    const map: Record<number, string> = {};
    const episodes = (scriptArtifact as { episodes?: EpisodeTitleItem[] } | undefined)?.episodes;
    if (episodes) {
      episodes.forEach(ep => {
        // 关键修复：这里的字段名应该是 episode_number 和 act_title
        const epNum = ep.episode_number || ep.episode;
        const epTitle = ep.act_title || ep.title;
        if (epNum) {
          map[Number(epNum)] = epTitle || '';
        }
      });
    }
    return map;
  }, [scriptArtifact]);

  const getSelected = (scene: SceneItem) => selectedVersions[scene.id] || scene.selected;

  // 兼容旧格式: scene_images: {Scene_1: "path"} → scenes: [{id, ...}]
  // 必须用 useMemo 稳定引用（依赖原始 state.artifact，不能用 `?? {}` 后的对象）：
  // 兜底分支（空产物/旧格式）每次渲染都会生成新数组，若直接拿它做下方渲染期
  // 同步块的比较键会无限自渲染，触发 React "Too many re-renders" 卸载整树
  const scenes: SceneItem[] = useMemo(() => {
    const art = (state.artifact ?? {}) as ReferenceStageArtifact;
    if (art.scenes?.length) return art.scenes;
    if (art.scene_images) {
      const si = art.scene_images;
      return Object.entries(si)
        .sort(([a], [b]) => {
          const na = parseInt(a.replace(/\D/g, '')) || 0;
          const nb = parseInt(b.replace(/\D/g, '')) || 0;
          return na - nb;
        })
        .map(([id, path]) => ({
          id,
          name: `场景 ${id.replace('Scene_', '')}`,
          description: '',
          selected: path,
          versions: [path],
          status: 'done' as const,
        }));
    }
    return [];
  }, [state.artifact]);

  const canEdit = state.status === 'waiting' || state.status === 'completed';

  // 当场景数据变化时，初始化编辑描述：渲染期完成（替代 effect 内同步 setState）
  const [descsSyncKey, setDescsSyncKey] = useState(scenes);
  if (descsSyncKey !== scenes) {
    setDescsSyncKey(scenes);
    if (scenes.length > 0) {
      setEditDescs(prev => {
        const next: Record<string, string> = {};
        scenes.forEach(s => { next[s.id] = prev[s.id] ?? s.description; });
        return next;
      });
    }
  }

  // 当对应片段新增版本或失败时，仅清除该片段的重新生成状态，支持多个任务并行。
  useEffect(() => {
    if (regeneratingIds.size === 0) return;
    setRegeneratingIds(prev => {
      let changed = false;
      const next = new Set(prev);
      for (const id of prev) {
        const scene = scenes.find(item => item.id === id);
        if (!scene) continue;
        const startCount = regenerationStartCounts.current[id] ?? 0;
        if ((scene.versions?.length || 0) > startCount || scene.status === 'failed') {
          next.delete(id);
          delete regenerationStartCounts.current[id];
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [scenes, regeneratingIds.size]);

  const hasScenes = scenes.length > 0;

  // 保存单个提示词到后端 JSON
  const handleSavePrompt = async (sceneId: string) => {
    if (!stagesReady) return;
    const newPrompt = editDescs[sceneId];
    if (!newPrompt) return;

    setSavingIds(prev => new Set(prev).add(sceneId));
    try {
      // 调用后端 API 保存提示词
      const response = await apiFetch(`/api/project/${sessionId}/artifact/reference_generation`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          segments: scenes.map(s => ({
            segment_id: s.id,
            visual_prompt: s.id === sceneId ? newPrompt : s.description
          }))
        })
      });
      if (response.ok) {
        // 保存成功后关闭编辑模式
        setEditingIds(prev => {
          const next = new Set(prev);
          next.delete(sceneId);
          return next;
        });
        // 更新本地状态，使用保存后的值
        setEditDescs(prev => ({ ...prev, [sceneId]: newPrompt }));
        // 同步更新 artifact 以便后续阶段能获取最新的提示词
        if (onUpdateArtifact && artifact.scenes) {
          const updatedScenes = artifact.scenes.map((s: SceneItem) =>
            s.id === sceneId ? { ...s, description: newPrompt } : s
          );
          onUpdateArtifact({ scenes: updatedScenes });
        }
        // 写入即同步：回写响应携带的阶段状态表（只改提示词不动其它阶段产物）
        const saved = await response.json().catch(() => null);
        onArtifactMutated?.(saved?.status_map);
      }
    } catch (error) {
      console.error('保存提示词失败:', error);
    } finally {
      setSavingIds(prev => {
        const next = new Set(prev);
        next.delete(sceneId);
        return next;
      });
    }
  };

  // 切换编辑模式
  const handleToggleEdit = (sceneId: string) => {
    if (!stagesReady) return;
    setEditingIds(prev => {
      const next = new Set(prev);
      if (next.has(sceneId)) {
        next.delete(sceneId);
      } else {
        next.add(sceneId);
      }
      return next;
    });
  };

  const handleCancelEdit = (sceneId: string) => {
    const scene = scenes.find(item => item.id === sceneId);
    setEditDescs(prev => ({ ...prev, [sceneId]: scene?.description || '' }));
    setEditingIds(prev => {
      const next = new Set(prev);
      next.delete(sceneId);
      return next;
    });
  };

  const handleUploadImage = async (sceneId: string, file: File) => {
    if (!stagesReady) return;
    setUploadError(null);
    try {
      await validateImageFile(file);
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : '图片不符合上传要求');
      return;
    }
    setUploadingIds(prev => new Set(prev).add(sceneId));
    try {
      const result = await uploadArtifactImage(sessionId, 'reference_generation', 'scenes', sceneId, file);
      const uploaded = result.artifact as ReferenceStageArtifact | undefined;
      if (uploaded?.scenes) {
        onUpdateArtifact?.({ scenes: uploaded.scenes });
      }
      // 写入即同步：上传后的阶段状态表回写到所有阶段
      onArtifactMutated?.(result.status_map);
      setSelectedVersions(prev => ({ ...prev, [sceneId]: result.path }));
    } catch (error) {
      console.error('上传图片失败:', error);
      setUploadError(error instanceof Error ? error.message : '上传图片失败');
    } finally {
      setUploadingIds(prev => {
        const next = new Set(prev);
        next.delete(sceneId);
        return next;
      });
    }
  };

  const handleRegenerate = (sceneId: string) => {
    if (!stagesReady) return;
    const scene = scenes.find(item => item.id === sceneId);
    regenerationStartCounts.current[sceneId] = scene?.versions?.length || 0;
    setRegeneratingIds(prev => {
      const next = new Set(prev);
      next.add(sceneId);
      return next;
    });
    onIntervene({ regenerate_scenes: [sceneId] });
  };

  const handleSelectVersion = async (sceneId: string, path: string) => {
    if (!stagesReady) return;
    setSelectedVersions(prev => ({ ...prev, [sceneId]: path }));
    // 同步更新 artifact 以便确认时能传递正确的选中图片给视频生成阶段
    if (onUpdateArtifact && artifact.scenes) {
      const updatedScenes = artifact.scenes.map((s: SceneItem) =>
        s.id === sceneId ? { ...s, selected: path } : s
      );
      onUpdateArtifact({ scenes: updatedScenes });
    }
    // 自动保存选择
    const selections: Record<string, string> = {};
    scenes.forEach(s => { selections[s.id] = selectedVersions[s.id] || s.selected; });
    selections[sceneId] = path;
    if (onSaveSelections) {
      await onSaveSelections(selections);
    }
  };

  return (
    <div className="flex flex-col h-full">
      <div className="flex-1 min-w-0 overflow-y-auto p-4 sm:p-6">
        {/* 标题栏 */}
        <div className="flex items-center justify-between mb-1">
          <h2 className="text-lg font-semibold text-gray-800">参考图生成</h2>
        </div>
        <p className="text-sm text-gray-500 mb-6">
          {skipForm
            ? '本模式直接使用「角色/场景设计」阶段的选中素材，不生成分镜参考图'
            : '基于角色/场景素材 + 分镜视觉描述，使用图生图生成场景参考图'}
        </p>

        {/* 运行中 */}
        {state.status === 'running' && (
          <StageProgress message={state.progressMessage} fallback="正在生成参考图..." progress={state.progress} color="emerald" />
        )}

        {state.error && (
          <div className="text-sm text-red-600 bg-red-50 border border-red-200 p-4 rounded-xl mb-4">{state.error}</div>
        )}

        {/* ═══ 跳过形态（reference 模式）═══ */}
        {skipForm && (
          <div className="rounded-2xl border border-emerald-100 bg-emerald-50/60 p-6">
            <div className="flex items-start gap-3">
              <Info className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600" />
              <div className="min-w-0">
                <h3 className="text-sm font-semibold text-emerald-800">本模式不生成参考图</h3>
                <p className="mt-1 text-xs leading-relaxed text-emerald-700">{skipNote}</p>
              </div>
            </div>
          </div>
        )}

        {/* ═══ 场景列表 ═══ */}
        {!skipForm && hasScenes && (
          <div className="space-y-10">
            {(() => {
              // 按剧集分组
              const episodes: Record<number, SceneItem[]> = {};
              scenes.forEach(s => {
                const ep = s.episode || 1;
                if (!episodes[ep]) episodes[ep] = [];
                episodes[ep].push(s);
              });

              return Object.keys(episodes).sort((a, b) => Number(a) - Number(b)).map(epNum => {
                const epScenes = episodes[Number(epNum)];
                const fallbackTitle = epScenes[0].episode_title || `第 ${epNum} 集`;
                const scriptTitle = episodeTitleMap[Number(epNum)];
                const episodeTitle = scriptTitle ? `第 ${epNum} 集：${scriptTitle}` : fallbackTitle;

                return (
                  <div key={epNum} className="space-y-4">
                    <div className="flex items-center justify-between py-2 px-1 border-b border-gray-100">
                      <div className="flex items-center gap-3">
                        <div className="w-1.5 h-6 bg-emerald-500 rounded-full" />
                        <h3 className="text-base font-bold text-gray-800">{episodeTitle}</h3>
                      </div>
                      <span className="text-[11px] text-emerald-600 font-medium bg-emerald-50 px-2.5 py-1 rounded-full border border-emerald-100 italic">
                        {epScenes.length} 个片段
                      </span>
                    </div>

                    <div className="space-y-4">
                      {epScenes.map(scene => (
                        <div
                          key={scene.id}
                          className={`relative ${flaggedItems?.[scene.id] ? 'rounded-xl ring-2 ring-red-400 ring-offset-2' : ''}`}
                        >
                          {flaggedItems?.[scene.id] && (
                            <FlaggedItemBanner flag={flaggedItems[scene.id]} currentStage="reference_generation" onNavigateStage={onNavigateStage} />
                          )}
                          <SceneRow
                            scene={scene}
                            editDesc={editDescs[scene.id] ?? scene.description}
                            onDescChange={(val) => setEditDescs(prev => ({ ...prev, [scene.id]: val }))}
                            onSavePrompt={() => handleSavePrompt(scene.id)}
                            onRegenerate={() => handleRegenerate(scene.id)}
                            onSelectVersion={(path) => handleSelectVersion(scene.id, path)}
                            isStageRunning={state.status === 'running'}
                            isRegenerating={regeneratingIds.has(scene.id)}
                            isEditing={editingIds.has(scene.id)}
                            onToggleEdit={() => handleToggleEdit(scene.id)}
                            onCancelEdit={() => handleCancelEdit(scene.id)}
                            canEdit={canEdit && stagesReady}
                            getSelected={getSelected}
                            allowMissingGenerate={state.status !== 'pending'}
                            onUploadImage={file => handleUploadImage(scene.id, file)}
                            isUploading={uploadingIds.has(scene.id)}
                            stagesReady={stagesReady}
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                );
              });
            })()}
          </div>
        )}

        {/* 如果有 artifact 数据（即使 status 是 pending），也显示内容 */}
        {!skipForm && !hasScenes && state.status === 'pending' && (
          <div className="text-center text-gray-400 text-sm py-20">尚无参考图产物，点击下方「继续生成」开始。</div>
        )}
      </div>

      {/* 底部操作栏 */}
      <StageActions
        status={state.status}
        onConfirm={onConfirm}
        showConfirm={showConfirm}
        reconfirm={state.reconfirm}
        onExecute={onExecute}
        onRegenerateStage={onRegenerateStage}
        stageId="reference_generation"
        hasPendingItems={hasPendingItems}
        hasNextStageStarted={hasNextStageStarted}
        isRunning={isRunning}
        confirmDisabled={!stagesReady}
        confirmDisabledReason={!stagesReady ? '阶段列表加载中，执行入口已禁用' : ''}
        executeDisabled={!stagesReady}
        executeDisabledReason={!stagesReady ? '阶段列表加载中，执行入口已禁用' : ''}
        regenerateDisabled={!stagesReady}
        regenerateDisabledReason={!stagesReady ? '阶段列表加载中，执行入口已禁用' : ''}
      />

      {uploadError && (
        <ImageUploadErrorDialog message={uploadError} onClose={() => setUploadError(null)} />
      )}
    </div>
  );
}
