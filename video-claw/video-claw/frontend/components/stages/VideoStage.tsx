'use client';

import React, { useState, useRef, useCallback, useEffect, useMemo } from 'react';
import { Film, RefreshCw, ChevronLeft, ChevronRight, Loader, AlertCircle, AlertTriangle, Play, Edit2, Save, X, RotateCcw } from 'lucide-react';
import type { StageViewProps } from './types';
import { FlaggedItemBanner } from './MissingInputs';
import { assetUrl } from './utils';
import StageActions from './StageActions';
import StageProgress from './StageProgress';
import RewriteResultBadge, { type RewriteResult } from './RewriteResultBadge';
import { formatStaleReasons } from '@/lib/promptSources';

import { apiFetch } from "@/lib/identityGuard";
/* ─── 类型 ─── */
interface ClipItem {
  id: string;             // shot_001_01, shot_001_02, ...
  name: string;           // 场景1-镜头1
  index?: number;         // 全局编号
  description: string;    // 提示词
  duration?: number;      // 视频时长（秒）
  selected: string;       // 当前选中的视频路径
  versions: string[];     // 所有历史版本路径
  status?: 'pending' | 'done' | 'failed' | 'running';
  rewrite_result?: RewriteResult;
  /** 当前有效正文来源（Q1）：manual / h3 / description + 新鲜度 */
  prompt_source?: {
    source?: 'manual' | 'h3' | 'description' | string;
    freshness?: 'fresh' | 'stale' | 'unknown' | string;
    stale_reasons?: string[];
  };
  /** 用户保存的权威正文（PATCH 写入，Agent 不产出） */
  manual_prompt?: string;
  manual_prompt_fingerprint?: string;
  manual_prompt_dimensions?: Record<string, string>;
  /** 本次视频生成实际提交的正文（限长快照，仅供展示） */
  submitted_prompt?: string;
  submitted_prompt_truncated?: boolean;
  /** WF-04 读时派生：视频是否仍使用当前正文（不落库） */
  needs_regeneration?: boolean;
  regeneration_reasons?: string[];
  /** 失败原因与类别（由后端逐条失败分类写入；未尝试的占位片段不带这两个字段） */
  error?: string;
  error_type?: string;
  /** 后端动态 JSON 附加字段（按消费处声明） */
  episode?: number;
  episode_title?: string;
}

function promptSourceView(clip: ClipItem): { text: string; className: string; title?: string } {
  const meta = clip.prompt_source;
  if (!meta) return { text: '来源未知', className: 'bg-gray-100 text-gray-500' };
  const joinReasons = () => formatStaleReasons(meta.stale_reasons);
  if (meta.source === 'manual') {
    if (meta.freshness === 'fresh') {
      return { text: '人工正文', className: 'bg-blue-100 text-blue-700' };
    }
    if (meta.freshness === 'unknown') {
      return { text: '人工正文（未校验）', className: 'bg-amber-100 text-amber-700' };
    }
    const reasons = joinReasons();
    return {
      text: `人工正文（已过期${reasons.short ? `：${reasons.short}` : ''}）`,
      className: 'bg-amber-100 text-amber-700',
      title: reasons.full,
    };
  }
  if (meta.source === 'h3') {
    return meta.freshness === 'fresh'
      ? { text: 'H3 改写', className: 'bg-violet-100 text-violet-700' }
      : { text: 'H3 改写（非新鲜）', className: 'bg-amber-100 text-amber-700' };
  }
  if (meta.source === 'description') {
    const reasons = joinReasons();
    return {
      text: reasons.short ? `回退分镜描述（${reasons.short}）` : '回退分镜描述',
      className: 'bg-amber-100 text-amber-700',
      title: reasons.full,
    };
  }
  return { text: '来源未知', className: 'bg-gray-100 text-gray-500' };
}

const PROMPT_FOLD_CHARS = 240;

function PromptSourceBadge({ clip }: { clip: ClipItem }) {
  const view = promptSourceView(clip);
  // 来源只看 prompt_source；submitted_prompt 仅作“本次已提交”的提示
  const titleParts: string[] = [];
  if (view.title) titleParts.push(`变化：${view.title}`);
  if (clip.submitted_prompt) {
    titleParts.push(
      `本次已提交：${clip.submitted_prompt}${clip.submitted_prompt_truncated ? '（已截断）' : ''}`
    );
  }
  const title = titleParts.length ? titleParts.join('\n') : undefined;
  return (
    <span
      className={`h-6 px-1.5 rounded-full text-[10px] font-bold whitespace-nowrap ${view.className}`}
      title={title}
    >
      {view.text}
    </span>
  );
}

interface H3ItemView {
  status?: string;
  rewritten_prompt?: string;
  needs_regeneration?: boolean;
  regeneration_reasons?: string[];
}

/** 需重生成文案：旧数据（无生成时输入记录）单独说明，不暴露哈希术语。 */
function regenerationText(clip: ClipItem): string | null {
  if (!clip.needs_regeneration) return null;
  const reasons = clip.regeneration_reasons || [];
  if (reasons.length === 1 && reasons[0] === 'fingerprint_missing') {
    return '需重生成（该片段生成于旧版本，无法定位具体变化）';
  }
  if (reasons.length === 1 && reasons[0] === 'fingerprint_changed') {
    return '需重生成（无法定位具体变化）';
  }
  const { short } = formatStaleReasons(reasons);
  return short ? `需重生成（${short}）` : '需重生成';
}

/** 只读解析链：当前正文 / 来源新鲜度 / 本次提交 / 生成状态 / H3 条目。 */
function PromptDetails({
  clip, effectivePrompt, h3Item, onNavigateH3,
}: {
  clip: ClipItem;
  effectivePrompt: string;
  h3Item?: H3ItemView;
  onNavigateH3?: () => void;
}) {
  const [showFull, setShowFull] = useState(false);
  const [showSubmitted, setShowSubmitted] = useState(false);
  const meta = clip.prompt_source;
  const reasons = formatStaleReasons(meta?.stale_reasons);
  const generated = (clip.versions?.length || 0) > 0;

  const sourceSentence = (() => {
    if (!meta) return '缺少输入记录，无法判断内容是否仍匹配当前分镜';
    if (meta.source === 'manual') {
      return meta.freshness === 'fresh' ? '内容仍匹配当前分镜' : '当前分镜已变化';
    }
    if (meta.source === 'h3') {
      return meta.freshness === 'fresh' ? '内容仍匹配当前改写输入' : 'H3 结果可能已过期';
    }
    if (meta.source === 'description') return '使用分镜描述作为正文';
    return '缺少输入记录，无法判断';
  })();
  const reasonLabel = meta?.source === 'manual' ? '相比保存时：' : '相比生成时：';

  const submittedText = clip.submitted_prompt
    ? `${clip.submitted_prompt}${clip.submitted_prompt_truncated ? '（仅显示前 1000 字）' : ''}`
    : generated
      ? '旧版本未记录提交正文（功能上线前生成）'
      : '本片段尚无生成记录';
  const submittedCollapsed = Boolean(clip.submitted_prompt) && (clip.submitted_prompt || '').length > PROMPT_FOLD_CHARS && !showSubmitted;
  const submittedDisplay = submittedCollapsed
    ? `${(clip.submitted_prompt || '').slice(0, PROMPT_FOLD_CHARS)}…`
    : submittedText;

  const generationText = !generated ? '未生成' : (regenerationText(clip) || '已生成');
  const manualExplain =
    generated && clip.needs_regeneration && meta?.source === 'manual'
      ? '当前使用人工正文；本条视频由旧正文生成，建议重新生成'
      : null;
  const h3Text = !h3Item
    ? '未执行改写'
    : h3Item.needs_regeneration
      ? '需重跑'
      : h3Item.status === 'done'
        ? '已改写且内容匹配'
        : '待改写';

  const body = effectivePrompt || clip.description || '';
  const bodyCollapsed = body.length > PROMPT_FOLD_CHARS && !showFull;

  return (
    <div className="rounded-lg border border-gray-200 bg-gray-50 p-3 space-y-2 text-[11px] text-gray-600">
      <div>
        <div className="flex items-center gap-2 mb-1">
          <span className="font-medium text-gray-700">当前有效正文</span>
          <PromptSourceBadge clip={clip} />
          {body.length > PROMPT_FOLD_CHARS ? (
            <button
              onClick={() => setShowFull(v => !v)}
              className="ml-auto text-[10px] text-blue-600 hover:underline"
            >
              {showFull ? '收起全文' : '展开全文'}
            </button>
          ) : null}
        </div>
        <p className="whitespace-pre-wrap break-words">
          {bodyCollapsed ? `${body.slice(0, PROMPT_FOLD_CHARS)}…` : body || '（暂无正文）'}
        </p>
      </div>

      <div>
        <span className="font-medium text-gray-700">来源与新鲜度：</span>
        {meta ? `${promptSourceView(clip).text}——${sourceSentence}` : sourceSentence}
        {reasons.full ? <div className="mt-0.5">{reasonLabel}{reasons.full}</div> : null}
      </div>

      <div>
        <div className="flex items-center gap-2 mb-1">
          <span className="font-medium text-gray-700">本次已提交：</span>
          {Boolean(clip.submitted_prompt) && (clip.submitted_prompt || '').length > PROMPT_FOLD_CHARS ? (
            <button
              onClick={() => setShowSubmitted(v => !v)}
              title={clip.submitted_prompt_truncated ? '原文超过 1000 字，仅记录前 1000 字' : undefined}
              className="ml-auto text-[10px] text-blue-600 hover:underline"
            >
              {showSubmitted ? '收起全文' : '展开全文'}
            </button>
          ) : null}
        </div>
        <span className="whitespace-pre-wrap break-words">{submittedDisplay}</span>
      </div>

      <div>
        <span className="font-medium text-gray-700">生成状态：</span>
        {generated ? '已生成' : '未生成'}
        {generated && clip.needs_regeneration ? `——${generationText}` : ''}
        {manualExplain ? <div className="mt-0.5 text-amber-700">{manualExplain}</div> : null}
      </div>

      <div className="flex items-center gap-2">
        <span className="font-medium text-gray-700">改写阶段：</span>
        {h3Text}
        {onNavigateH3 ? (
          <button onClick={onNavigateH3} className="text-[10px] text-blue-600 hover:underline">
            前往改写阶段
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** 本阶段 artifact 的本地结构（后端动态 JSON，按消费字段声明） */
interface VideoStageArtifact {
  clips?: ClipItem[];
  video_clips?: Record<string, string>;
}

/** 剧集标题条目（scriptArtifact.episodes） */
interface EpisodeTitleItem {
  episode_number?: number;
  episode?: number;
  act_title?: string;
  title?: string;
}

/** 参考图场景条目（referenceArtifact.scenes） */
interface ReferenceSceneItem {
  id: string;
  selected?: string;
  versions?: string[];
}

/* ─── 水平滚动视频画廊 ─── */
function VideoGallery({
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

  const scroll = (dir: 'left' | 'right') => {
    if (!scrollRef.current) return;
    scrollRef.current.scrollBy({ left: dir === 'left' ? -300 : 300, behavior: 'smooth' });
  };

  if (!versions.length && !showPlaceholder) {
    return (
      <div className="flex items-center justify-center h-full text-gray-400 text-xs">
        暂无视频
      </div>
    );
  }

  return (
    <div className="relative group">
      {(versions.length > 1 || (versions.length >= 1 && showPlaceholder)) && (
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
                  ? 'ring-3 ring-rose-500 shadow-lg shadow-rose-200'
                  : 'ring-1 ring-gray-200 hover:ring-gray-300 hover:shadow-md'
              }`}
            >
              <div className="relative bg-black flex items-center justify-center h-32 aspect-video overflow-hidden">
                <video
                  src={assetUrl(path)}
                  controls={isSelected}
                  preload="metadata"
                  className="h-full w-full object-contain"
                />
                {!isSelected && (
                  <div className="absolute inset-0 flex items-center justify-center bg-black/20 group-hover:bg-black/10 transition-colors">
                    <Play className="w-8 h-8 text-white filter drop-shadow-lg" />
                  </div>
                )}
              </div>
              <div className={`text-center text-[10px] py-1 ${
                isSelected ? 'bg-rose-500 text-white font-medium' : 'bg-gray-50 text-gray-400'
              }`}>
                v{i + 1}
              </div>
            </div>
          );
        })}
        {showPlaceholder && (
          <div className="flex-shrink-0 flex items-center justify-center h-32 aspect-video bg-gray-50 rounded-lg border border-dashed border-gray-200 px-4">
            <div className="flex items-center gap-2 text-gray-400 text-xs">
              <Loader className="w-4 h-4 animate-spin" />
              <span>生成中...</span>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/* ─── 视频行 ─── */
function ClipRow({
  clip,
  editDesc,
  initialPrompt,
  h3Item,
  onNavigateH3,
  onDescChange,
  onSavePrompt,
  onClearManual,
  onRegenerate,
  onSelectVersion,
  onToggleEdit,
  onCancelEdit,
  isStageRunning,
  isRegenerating,
  isEditing,
  canEdit,
  disabled,
  isSaving,
  allowMissingGenerate,
}: {
  clip: ClipItem;
  editDesc?: string;
  /** 当前有效正文（按 prompt_source 选源），仅用于预填 */
  initialPrompt?: string;
  /** 对应 H3 条目（含 needs_regeneration），用于只读解析链 */
  h3Item?: H3ItemView;
  onNavigateH3?: () => void;
  onDescChange?: (val: string) => void;
  onSavePrompt?: () => void;
  onClearManual?: () => void;
  onRegenerate: () => void;
  onSelectVersion: (path: string) => void;
  onToggleEdit?: () => void;
  onCancelEdit?: () => void;
  isStageRunning?: boolean;
  isRegenerating?: boolean;
  isEditing?: boolean;
  canEdit?: boolean;
  disabled?: boolean;
  isSaving?: boolean;
  allowMissingGenerate?: boolean;
}) {
  const isRunning = clip.status === 'running' || isRegenerating;
  const isPending = clip.status === 'pending';
  const isFailed = clip.status === 'failed' && !isRegenerating;
  const hasChanges = editDesc !== undefined && editDesc !== (initialPrompt ?? clip.description);
  const hasVideo = Boolean(clip.selected) || clip.versions.length > 0;
  const isUnselectedCandidate = !clip.selected && clip.versions.length > 0;
  const [showDetails, setShowDetails] = React.useState(false);
  const canGenerateMissing = Boolean(allowMissingGenerate) && !hasVideo && !isRunning && !isRegenerating;

  return (
    <div className={`flex flex-col xl:flex-row border rounded-xl overflow-hidden bg-white ${disabled ? 'opacity-50' : ''} ${
      isFailed ? 'border-red-200' : 'border-gray-200'
    }`}>
      {/* 左侧: 描述信息 */}
      <div className="w-full xl:w-80 xl:flex-shrink-0 p-4 border-b xl:border-b-0 xl:border-r border-gray-100 flex flex-col">
        <div className="flex items-center gap-2 mb-2">
          <RewriteResultBadge rewriteResult={clip.rewrite_result} />
          <PromptSourceBadge clip={clip} />
          <span className="flex items-center justify-center h-6 px-1.5 rounded-full bg-rose-100 text-rose-700 text-[10px] font-bold flex-shrink-0 whitespace-nowrap">
            {clip.index ?? clip.id.replace('Scene_', '')}
          </span>
          <span className="text-sm font-semibold text-gray-800 truncate">{clip.name}</span>
          {clip.duration && (
            <span className="text-[10px] bg-gray-100 text-gray-500 px-1.5 py-0.5 rounded">{clip.duration}s</span>
          )}
          {isPending && (
            <span className="text-[10px] bg-gray-100 text-gray-500 px-1.5 py-0.5 rounded">等待中</span>
          )}
          {isRunning && (
            <span className="inline-flex items-center gap-1 text-[10px] bg-amber-50 text-amber-600 px-1.5 py-0.5 rounded">
              <Loader className="w-2.5 h-2.5 animate-spin" />生成中
            </span>
          )}
          {isFailed && (
            <span className="text-[10px] bg-red-50 text-red-500 px-1.5 py-0.5 rounded" title={clip.error || undefined}>失败</span>
          )}
          {/* 条目级失败原因：无原因的占位片段不渲染，避免把“未尝试”误读为失败原因 */}
          {isFailed && clip.error && (
            <span
              className="min-w-0 max-w-[260px] truncate text-[10px] text-red-400"
              title={`${clip.error_type ? clip.error_type + '：' : ''}${clip.error}`}
            >
              {clip.error_type ? `${clip.error_type}：` : ''}{clip.error}
            </span>
          )}
          {/* 编辑/保存按钮 */}
          {canEdit && !isStageRunning && (
            isEditing ? (
              <div className="ml-auto flex gap-1 shrink-0 whitespace-nowrap">
                {clip.manual_prompt ? (
                  <button
                    onClick={onClearManual}
                    disabled={isSaving}
                    className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-amber-600 bg-amber-50 hover:bg-amber-100 shrink-0 whitespace-nowrap"
                  >
                    <RotateCcw className="w-3 h-3" />恢复自动
                  </button>
                ) : null}
                <button
                  onClick={onCancelEdit}
                  className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-gray-500 hover:bg-gray-100 shrink-0 whitespace-nowrap"
                >
                  <X className="w-3 h-3" />取消
                </button>
                <button
                  onClick={onSavePrompt}
                  disabled={!hasChanges || isSaving}
                  className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors shrink-0 whitespace-nowrap ${
                    hasChanges && !isSaving
                      ? 'text-white bg-emerald-500 hover:bg-emerald-600'
                      : 'text-gray-400 bg-gray-100 cursor-not-allowed'
                  }`}
                >
                  <Save className="w-3 h-3" />
                  {isSaving ? '保存中' : '保存'}
                </button>
              </div>
            ) : (
              <div className="ml-auto flex gap-1 shrink-0 whitespace-nowrap">
                <button
                  onClick={() => setShowDetails(v => !v)}
                  className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-gray-500 hover:bg-gray-100 shrink-0 whitespace-nowrap"
                >
                  {showDetails ? '收起详情' : '详情'}
                </button>
                <button
                  onClick={onToggleEdit}
                  className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-blue-600 bg-blue-50 hover:bg-blue-100 transition-colors shrink-0 whitespace-nowrap"
                >
                  <Edit2 className="w-3 h-3" />
                  编辑
                </button>
              </div>
            )
          )}
        </div>
        {isEditing ? (
          <div>
            <p className="mb-1 text-[10px] text-gray-400">
              保存后本片段将固定使用这段正文，直到清空或再次修改
            </p>
            <textarea
            value={editDesc ?? initialPrompt ?? clip.description}
            onChange={e => onDescChange?.(e.target.value)}
            rows={4}
            className="h-[120px] text-xs text-gray-600 bg-gray-50 border border-gray-200 rounded-lg p-2 resize-none focus:outline-none focus:ring-1 focus:ring-rose-300"
          />
          </div>
        ) : clip.description ? (
          <div className="h-[120px] overflow-y-auto pr-1 custom-scrollbar">
             <p className="text-xs text-gray-600 leading-relaxed whitespace-pre-wrap">{clip.description}</p>
          </div>
        ) : (
          <div className="h-[120px] flex items-center justify-center">
            <p className="text-xs text-gray-400 italic">无提示词</p>
          </div>
        )}
        {isEditing && clip.manual_prompt ? (
          <p className="mt-1 text-[10px] text-gray-400">清空后保存将恢复自动来源</p>
        ) : null}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {/* 已有视频显示重新生成；失败/旧数据空资源允许补生成。 */}
          {!isStageRunning && (hasVideo || isFailed || canGenerateMissing) && (
            <button
              onClick={onRegenerate}
              disabled={disabled}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                disabled
                  ? 'text-gray-400 bg-gray-100 cursor-not-allowed'
                  : isFailed
                    ? 'text-red-600 bg-red-50 hover:bg-red-100'
                    : 'text-rose-600 bg-rose-50 hover:bg-rose-100'
              }`}
            >
              <RefreshCw className="w-3 h-3" />
              {isFailed ? '点击重试' : hasVideo ? '重新生成' : '生成'}
            </button>
          )}
          {isUnselectedCandidate && (
            <div className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-amber-50 border border-amber-200 text-[11px] font-medium text-amber-700">
              <AlertTriangle className="w-3 h-3 flex-shrink-0" />
              未选择片段，将在后期阶段跳过本片段
            </div>
          )}
        </div>
        {showDetails ? (
          <div className="mt-3">
            <PromptDetails
              clip={clip}
              effectivePrompt={initialPrompt ?? clip.description}
              h3Item={h3Item}
              onNavigateH3={onNavigateH3}
            />
          </div>
        ) : null}
      </div>

      {/* 右侧: 视频画廊 / 占位 */}
      <div className="flex-1 min-w-0 p-3 flex items-center">
        {isRunning && !hasVideo ? (
          <div className="flex items-center justify-center h-32 aspect-video bg-gray-50 rounded-lg border border-dashed border-gray-200">
            <div className="flex items-center gap-2 text-gray-400 text-xs px-4">
              <Loader className="w-4 h-4 animate-spin" />
              <span>正在生成视频...</span>
            </div>
          </div>
        ) : isPending && !hasVideo ? (
          <div className="flex items-center justify-center h-32 aspect-video bg-gray-50/30 rounded-lg border border-dashed border-gray-200">
            <div className="flex items-center gap-2 text-gray-400 text-xs px-4">
              <span>等待生成视频...</span>
            </div>
          </div>
        ) : isFailed && !hasVideo ? (
          <div className="flex items-center justify-center h-32 aspect-video bg-red-50/50 rounded-lg border border-dashed border-red-200">
            <div className="flex flex-col items-center gap-1 text-red-400 text-xs px-4">
              <AlertCircle className="w-4 h-4" />
              <span>生成失败</span>
              {!isStageRunning && (
                <button
                  onClick={onRegenerate}
                  disabled={disabled}
                  className={`mt-1 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[10px] font-medium transition-colors ${
                    disabled
                      ? 'text-gray-400 bg-gray-100 cursor-not-allowed'
                      : 'text-red-600 bg-red-50 hover:bg-red-100'
                  }`}
                >
                  <RefreshCw className="w-2.5 h-2.5" />
                  点击重试
                </button>
              )}
            </div>
          </div>
        ) : !hasVideo ? (
          <div className="flex items-center justify-center h-32 aspect-video bg-gray-50/30 rounded-lg border border-dashed border-gray-200">
            <div className="flex flex-col items-center gap-1 text-gray-400 text-xs px-4">
              <span>暂无视频</span>
              {!isStageRunning && canGenerateMissing && (
                <button
                  onClick={onRegenerate}
                  disabled={disabled}
                  className={`mt-1 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[10px] font-medium transition-colors ${
                    disabled
                      ? 'text-gray-400 bg-gray-100 cursor-not-allowed'
                      : 'text-rose-600 bg-rose-50 hover:bg-rose-100'
                  }`}
                >
                  <RefreshCw className="w-2.5 h-2.5" />
                  生成
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="relative w-full">
            <VideoGallery
              versions={clip.versions}
              selected={clip.selected}
              onSelect={onSelectVersion}
              showPlaceholder={isRunning}
            />
            {isFailed && (
              <button
                onClick={onRegenerate}
                className="absolute top-1 right-1 z-10 flex items-center gap-1 px-2 py-1 rounded-lg text-[10px] font-medium text-white bg-red-500/80 hover:bg-red-600 shadow transition-colors"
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
export default function VideoStage({ state, sessionId, onConfirm, onIntervene, onExecute, onRegenerateStage, onUpdateArtifact, onArtifactMutated, onSaveSelections, showConfirm, isRunning, referenceArtifact, hasPendingItems, hasNextStageStarted, scriptArtifact, flaggedItems, onNavigateStage, artifacts, videoGenerationMode, stagesReady = true }: StageViewProps) {
  const artifact = (state.artifact ?? {}) as VideoStageArtifact;
  // 提取剧集标题映射
  const episodeTitleMap = React.useMemo(() => {
    const map: Record<number, string> = {};
    const episodes = (scriptArtifact as { episodes?: EpisodeTitleItem[] } | undefined)?.episodes;
    if (episodes) {
      episodes.forEach(ep => {
        // 关键修复：兼容剧本阶段的字段名
        const epNum = ep.episode_number || ep.episode;
        const epTitle = ep.act_title || ep.title;
        if (epNum) {
          map[Number(epNum)] = epTitle || '';
        }
      });
    }
    return map;
  }, [scriptArtifact]);

  // Q1：H3 正文按分镜 id 索引（编辑预填用；不在组件内另起请求）
  const h3PromptById = React.useMemo(() => {
    const items =
      (artifacts?.prompt_rewrite as { items?: Array<{ id?: string; rewritten_prompt?: string }> } | undefined)
        ?.items || [];
    const map: Record<string, string> = {};
    items.forEach(item => {
      if (item?.id && item.rewritten_prompt) map[item.id] = item.rewritten_prompt;
    });
    return map;
  }, [artifacts]);

  const h3ItemById = React.useMemo(() => {
    const items =
      (artifacts?.prompt_rewrite as { items?: Array<Record<string, unknown>> } | undefined)?.items || [];
    const map: Record<string, H3ItemView> = {};
    items.forEach(item => {
      const id = typeof item?.id === 'string' ? item.id : '';
      if (id) map[id] = item as H3ItemView;
    });
    return map;
  }, [artifacts]);

  /** 预填规则：只认 prompt_source（manual → manual_prompt，h3 → H3 条目，其余 → description） */
  const prefillPrompt = React.useCallback((clip: ClipItem): string => {
    const source = clip.prompt_source?.source;
    if (source === 'manual') return (clip.manual_prompt || '').trim() || clip.description;
    if (source === 'h3') return h3PromptById[clip.id] || clip.description;
    return clip.description;
  }, [h3PromptById]);

  // 检查每个 clip 是否有对应的参考图
  const hasReferenceImage = useCallback((clipId: string): boolean => {
    const scenes = (referenceArtifact as { scenes?: ReferenceSceneItem[] } | undefined)?.scenes;
    if (!scenes) return false;
    const refScene = scenes.find(s => s.id === clipId);
    return !!(refScene?.selected || refScene?.versions?.length);
  }, [referenceArtifact]);

  // 参考图阶段处于跳过形态（reference 模式）时，视频入参来自角色/场景资产，
  // 分镜参考图不参与：MUST NOT 误报“未检测到首帧参考图”或因该原因禁用条目
  const referenceSkipped = videoGenerationMode === 'reference';

  // 兼容旧格式: video_clips: {Scene_1: "path"} → clips: [{id, ...}]
  // 必须用 useMemo 稳定引用（依赖原始 state.artifact，不能用 `?? {}` 后的对象）：
  // 兜底分支（空产物/旧格式）每次渲染都会生成新数组，若直接拿它做下方渲染期
  // 同步块的比较键会无限自渲染，触发 React "Too many re-renders" 卸载整树
  const clips: ClipItem[] = useMemo(() => {
    const art = (state.artifact ?? {}) as VideoStageArtifact;
    if (art.clips?.length) return art.clips;
    if (art.video_clips) {
      const vc = art.video_clips;
      return Object.entries(vc)
        .sort(([a], [b]) => {
          const na = parseInt(a.replace(/\D/g, '')) || 0;
          const nb = parseInt(b.replace(/\D/g, '')) || 0;
          return na - nb;
        })
        .map(([id, path]) => ({
          id,
          name: `片段 ${id.replace('Scene_', '')}`,
          description: '',
          selected: path,
          versions: [path],
          status: 'done' as const,
        }));
    }
    return [];
  }, [state.artifact]);

  const [selectedVersions, setSelectedVersions] = useState<Record<string, string>>({});
  const [editDescs, setEditDescs] = useState<Record<string, string>>({});
  const [regeneratingIds, setRegeneratingIds] = useState<Set<string>>(new Set());
  const regenerationStartCounts = useRef<Record<string, number>>({});
  const [editingIds, setEditingIds] = useState<Set<string>>(new Set());
  const [savingIds, setSavingIds] = useState<Set<string>>(new Set());

  // 当分镜数据变化时，初始化编辑描述：渲染期完成（替代 effect 内同步 setState）
  const [descsSyncKey, setDescsSyncKey] = useState(clips);
  if (descsSyncKey !== clips) {
    setDescsSyncKey(clips);
    if (clips.length > 0) {
      setEditDescs(prev => {
        const next: Record<string, string> = {};
        clips.forEach(c => { next[c.id] = prev[c.id] ?? prefillPrompt(c); });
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
      clips.forEach(clip => {
        if (!next.has(clip.id)) return;
        const startCount = regenerationStartCounts.current[clip.id] ?? 0;
        const currentCount = clip.versions?.length ?? 0;
        if (currentCount > startCount || clip.status === 'failed') {
          next.delete(clip.id);
          delete regenerationStartCounts.current[clip.id];
          changed = true;
        }
      });
      return changed ? next : prev;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clips]);

  const hasClips = clips.length > 0;
  const canEdit = state.status === 'waiting' || state.status === 'completed';

  // 注意：manual_prompt 等新字段必须用数组形状；键控形状仅兼容旧的 description/duration
  const patchManualPrompt = async (clipId: string, value: string): Promise<ClipItem | undefined> => {
    const response = await apiFetch(`/api/project/${sessionId}/artifact/video_generation`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ clips: [{ id: clipId, manual_prompt: value }] }),
    });
    if (!response.ok) return undefined;
    // 后端会同时刷新 prompt_source；直接合并返回的条目（徽标立即回显）
    const data = await response.json().catch(() => ({}));
    const savedClip = (data?.artifact?.clips || []).find((item: ClipItem) => item.id === clipId);
    if (onUpdateArtifact && artifact.clips) {
      const updatedClips = artifact.clips.map((c: ClipItem) =>
        c.id === clipId ? { ...c, ...(savedClip || { manual_prompt: value }) } : c
      );
      onUpdateArtifact({ clips: updatedClips });
    }
    // 写入即同步：人工正文变更会改变其它阶段读到的新鲜度，回写状态表而不只改本阶段
    onArtifactMutated?.(data?.status_map);
    return savedClip as ClipItem | undefined;
  };

  // 保存单个提示词：保存后本片段固定使用人工正文（直到清空或再次修改）
  const handleSavePrompt = async (clipId: string) => {
    const clip = clips.find(item => item.id === clipId);
    const newPrompt = (editDescs[clipId] ?? '').trim();
    const hadManual = Boolean(clip?.manual_prompt);
    if (!newPrompt && !hadManual) return;
    if (!newPrompt && hadManual && !window.confirm('清空人工正文并恢复自动来源？当前未保存的修改将丢失。')) return;

    setSavingIds(prev => new Set(prev).add(clipId));
    try {
      const savedClip = await patchManualPrompt(clipId, newPrompt);
      if (savedClip !== undefined) {
        setEditingIds(prev => {
          const next = new Set(prev);
          next.delete(clipId);
          return next;
        });
        setEditDescs(prev => ({
          ...prev,
          [clipId]: newPrompt || (savedClip?.description ?? clip?.description ?? ''),
        }));
      }
    } catch (error) {
      console.error('保存提示词失败:', error);
    } finally {
      setSavingIds(prev => {
        const next = new Set(prev);
        next.delete(clipId);
        return next;
      });
    }
  };

  // 恢复自动来源：清空人工正文（后端会重算 prompt_source）
  const handleClearManual = async (clipId: string) => {
    if (!window.confirm('清空人工正文并恢复自动来源？当前未保存的修改将丢失。')) return;
    const clip = clips.find(item => item.id === clipId);
    setSavingIds(prev => new Set(prev).add(clipId));
    try {
      const savedClip = await patchManualPrompt(clipId, '');
      if (savedClip !== undefined) {
        setEditDescs(prev => ({
          ...prev,
          [clipId]: savedClip?.description ?? clip?.description ?? '',
        }));
      }
    } catch (error) {
      console.error('清空人工正文失败:', error);
    } finally {
      setSavingIds(prev => {
        const next = new Set(prev);
        next.delete(clipId);
        return next;
      });
    }
  };

  // 切换编辑模式
  const handleToggleEdit = (clipId: string) => {
    if (!stagesReady) return;
    setEditingIds(prev => {
      const next = new Set(prev);
      if (next.has(clipId)) {
        next.delete(clipId);
      } else {
        next.add(clipId);
      }
      return next;
    });
  };

  const handleCancelEdit = (clipId: string) => {
    const clip = clips.find(item => item.id === clipId);
    setEditDescs(prev => ({ ...prev, [clipId]: clip ? prefillPrompt(clip) : '' }));
    setEditingIds(prev => {
      const next = new Set(prev);
      next.delete(clipId);
      return next;
    });
  };

  const handleRegenerate = (clipId: string) => {
    if (!stagesReady) return;
    const clip = clips.find(c => c.id === clipId);
    regenerationStartCounts.current[clipId] = clip?.versions?.length ?? 0;
    setRegeneratingIds(prev => new Set(prev).add(clipId));
    onIntervene({ regenerate_clips: [clipId] });
  };

  const handleSelectVersion = async (clipId: string, path: string) => {
    if (!stagesReady) return;
    const clip = clips.find(c => c.id === clipId);
    const currentSelected = clip ? getSelected(clip) : '';
    const nextSelected = currentSelected === path ? '' : path;
    setSelectedVersions(prev => ({ ...prev, [clipId]: nextSelected }));
    // 同步更新 artifact 以便确认时能传递正确的选中片段给后期剪辑阶段
    if (onUpdateArtifact && artifact.clips) {
      const updatedClips = artifact.clips.map((c: ClipItem) =>
        c.id === clipId ? { ...c, selected: nextSelected } : c
      );
      onUpdateArtifact({ clips: updatedClips });
    }
    // 自动保存选择
    const selections: Record<string, string> = {};
    clips.forEach(c => {
      selections[c.id] = Object.prototype.hasOwnProperty.call(selectedVersions, c.id)
        ? selectedVersions[c.id]
        : c.selected;
    });
    selections[clipId] = nextSelected;
    if (onSaveSelections) {
      await onSaveSelections(selections);
    }
  };

  const getSelected = (clip: ClipItem) => Object.prototype.hasOwnProperty.call(selectedVersions, clip.id)
    ? selectedVersions[clip.id]
    : clip.selected;

  return (
    <div className="flex flex-col h-full">
      <div className="flex-1 min-w-0 overflow-y-auto p-4 sm:p-6">
        {/* 标题栏 */}
        <div className="flex items-center justify-between mb-1">
          <h2 className="text-lg font-semibold text-gray-800">视频生成</h2>
        </div>
        <p className="text-sm text-gray-500 mb-4">
          将场景参考图转化为视频片段，支持逐项重新生成
        </p>

        {/* 运行中 */}
        {state.status === 'running' && (
          <StageProgress message={state.progressMessage} fallback="正在生成视频..." progress={state.progress} color="rose" />
        )}

        {state.error && (
          <div className="text-sm text-red-600 bg-red-50 border border-red-200 p-4 rounded-xl mb-4">{state.error}</div>
        )}

        {/* ═══ 视频列表 ═══ */}
        {hasClips && (
          <div className="space-y-10">
            {(() => {
              // 按剧集分组
              const episodes: Record<number, ClipItem[]> = {};
              clips.forEach(c => {
                const ep = c.episode || 1;
                if (!episodes[ep]) episodes[ep] = [];
                episodes[ep].push(c);
              });

              return Object.keys(episodes).sort((a, b) => Number(a) - Number(b)).map(epNum => {
                const epClips = episodes[Number(epNum)];
                const fallbackTitle = epClips[0].episode_title || `第 ${epNum} 集`;
                const scriptTitle = episodeTitleMap[Number(epNum)];
                const episodeTitle = scriptTitle ? `第 ${epNum} 集：${scriptTitle}` : fallbackTitle;
                
                return (
                  <div key={epNum} className="space-y-6">
                    <div className="flex items-center justify-between py-2 px-1 border-b border-gray-100">
                      <div className="flex items-center gap-3">
                        <div className="w-1.5 h-6 bg-blue-500 rounded-full" />
                        <h3 className="text-base font-bold text-gray-800">{episodeTitle}</h3>
                      </div>
                      <span className="text-[11px] text-blue-600 font-medium bg-blue-50 px-2.5 py-1 rounded-full border border-blue-100 italic">
                        {epClips.length} 个片段
                      </span>
                    </div>

                    <div className="space-y-4">
                      {epClips.map(clip => {
                        // 检查是否有参考图（reference 模式下不依赖分镜图）
                        const hasRef = referenceSkipped || hasReferenceImage(clip.id);
                        const flag = flaggedItems?.[clip.id];
                        return (
                          <div
                            key={clip.id}
                            className={`relative ${flag ? 'rounded-xl ring-2 ring-red-400 ring-offset-2' : ''}`}
                          >
                            {flag && (
                              <FlaggedItemBanner flag={flag} currentStage="video_generation" onNavigateStage={onNavigateStage} />
                            )}
                            {!hasRef && (
                              <div className="mb-2 px-3 py-2 bg-amber-50 border border-amber-200 rounded-lg text-xs text-amber-700 flex items-center gap-2">
                                <AlertTriangle className="w-3.5 h-3.5" />
                                未检测到首帧参考图，请先完成参考图生成
                              </div>
                            )}
                            <ClipRow
                              clip={{ ...clip, selected: getSelected(clip) }}
                              editDesc={editDescs[clip.id]}
                              initialPrompt={prefillPrompt(clip)}
                              h3Item={h3ItemById[clip.id]}
                              onNavigateH3={() => onNavigateStage?.('prompt_rewrite')}
                              onDescChange={canEdit ? (val => setEditDescs(prev => ({ ...prev, [clip.id]: val }))) : undefined}
                              onSavePrompt={() => handleSavePrompt(clip.id)}
                              onClearManual={() => handleClearManual(clip.id)}
                              onRegenerate={() => handleRegenerate(clip.id)}
                              onSelectVersion={path => handleSelectVersion(clip.id, path)}
                              onToggleEdit={() => handleToggleEdit(clip.id)}
                              onCancelEdit={() => handleCancelEdit(clip.id)}
                              isStageRunning={state.status === 'running'}
                              isRegenerating={regeneratingIds.has(clip.id)}
                              isEditing={editingIds.has(clip.id)}
                              canEdit={canEdit && stagesReady}
                              disabled={!hasRef || !stagesReady}
                              isSaving={savingIds.has(clip.id)}
                              allowMissingGenerate={state.status !== 'pending'}
                            />
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              });
            })()}
          </div>
        )}

        {/* 如果有 artifact 数据（即使 status 是 pending），也显示内容 */}
        {state.status === 'pending' && !hasClips && (
          <div className="text-center text-gray-400 text-sm py-20">等待上一阶段完成...</div>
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
        stageId="video_generation"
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
    </div>
  );
}
