'use client';

import React, { useState } from 'react';
import { Save, X, Users, MapPin, Film, Sparkles, ShieldCheck, BookOpen, Lightbulb, Target, User, Crosshair, RefreshCw, Palette, Edit3, Plus, Trash2, AlertCircle, Loader2, Square, CheckCircle2 } from 'lucide-react';
import type { StageViewProps } from './types';
import StageActions from './StageActions';
import StageProgress from './StageProgress';

import { apiFetch } from "@/lib/identityGuard";
import { diffText } from "@/lib/textDiff";
import {
  acceptCastReparseStale,
  ApiRequestError,
  applyCastSuggestions,
  retryCastReparse,
  stopCastReparse,
  throwResponseError,
  type CastSuggestion,
} from '@/lib/workflowApi';

/* 时长提示条配色：显式写状态色，不用「currentColor + 透明度」工具类——Tailwind
   对 currentColor 只能回退成实色，Chrome 108（不支持 color-mix）会把 20% 边框
   渲染成 100% 实色。调色板颜色在 108 上有精确的 hex8 回退。 */
const DURATION_TONE = {
  over: { panel: 'border-red-200 bg-red-50 text-red-800', border: 'border-red-800/20', fill: 'bg-red-800/10' },
  under: { panel: 'border-amber-200 bg-amber-50 text-amber-800', border: 'border-amber-800/20', fill: 'bg-amber-800/10' },
  ok: { panel: 'border-emerald-200 bg-emerald-50 text-emerald-800', border: 'border-emerald-800/20', fill: 'bg-emerald-800/10' },
} as const;

/* ─── 类型 ─── */

interface LoglineData {
  logline: string;
  who: string;
  goal: string;
  conflict: string;
  twist: string;
  theme: string;
}

interface ScriptCharacter {
  name: string;
  character_id?: string;
  description: string;
  age?: string;
  species?: string;
  occupation?: string;
  /** 后端动态 JSON 附加字段（按消费处声明） */
  role?: string;
  personality?: string;
  motivation?: string;
  arc_description?: string;
}

interface ScriptSetting {
  name: string;
  description: string;
}

interface ScriptScene {
  scene_number: number;
  act?: number;
  location: string;
  characters: string[];
  plot: string;
}

interface ActCompleteData {
  act: number;
  act_name: string;
  characters: ScriptCharacter[];
  settings: ScriptSetting[];
  scenes: ScriptScene[];
}

interface ScriptEpisode {
  act_number: number;
  episode_number?: number;
  act_title: string;
  content: string;
  line_start?: number;
  line_end?: number;
}

interface RevisionRemovedItem {
  name: string;
  id?: string;
  asset_count?: number;
}

interface RevisionEditedItem {
  name: string;
  id?: string;
  current_description?: string;
  incoming_description?: string;
}

interface PendingRevision {
  instruction?: string;
  scope?: 'all' | 'episode';
  episode_number?: number | null;
  summary?: string;
  diff_episode_numbers?: number[];
  stale_storyboards?: number[];
  removed_items?: RevisionRemovedItem[];
  user_edited_items?: RevisionEditedItem[];
  duplicate_names?: string[];
  episodes?: ScriptEpisode[];
  episode?: ScriptEpisode;
}

interface ScriptReviewIssue {
  id: string;
  episode_number: number;
  line: number;
  type?: string;
  severity?: string;
  problem?: string;
  suggestion?: string;
  action: 'replace' | 'insert_after' | 'delete';
  /** 质检时的原文行，用于弹窗展示与应用前比对 */
  original?: string;
  text?: string;
}

interface ScriptReview {
  summary?: string;
  issues?: ScriptReviewIssue[];
  base_version?: string;
  created_at?: string;
}

interface ReviewRollback {
  episodes?: ScriptEpisode[];
  summary?: string;
  before_version?: string;
  after_version?: string;
  applied_at?: string;
  issue_ids?: string[];
}

interface ScriptData {
  title?: string;
  logline?: string;
  genre?: string[];
  characters?: ScriptCharacter[];
  settings?: ScriptSetting[];
  scenes?: ScriptScene[];
  episodes?: ScriptEpisode[];
  overall_style?: string;
  mood?: string;
  session_id?: string;
  /** 剧本 AI 质检：逐行修改建议预览（用户勾选后应用） */
  pending_review?: ScriptReview;
  /** 最近一次质检写入的快照；用于“恢复上版剧本” */
  review_rollback?: ReviewRollback;
  /** 导入路径元信息（生成路径可缺省） */
  meta?: {
    source_format?: string;
    target_duration_seconds?: number | null;
    suggested_total_seconds?: number | null;
    duration_budget?: string;
    original_text?: string;
    explicit_cast?: boolean;
    [key: string]: unknown;
  };
  /** 阶段推进标识（logline_selection / logline_confirm / mode_selection ...） */
  phase?: string;
  /** logline 六要素候选与已选结果 */
  logline_data?: LoglineData;
  logline_options?: LoglineData[];
  logline_summary?: LoglineData;
  selected_logline?: LoglineData;
  /** 逐幕生成进度 */
  beat_sheet?: string;
  completed_acts?: ActCompleteData[];
  /** 修订预览：仅由 AI 修改流程产生，应用/取消后清除 */
  pending_revision?: PendingRevision;
  [key: string]: unknown;
}

const REVIEW_SEVERITY: Record<string, { label: string; className: string }> = {
  high: { label: '高', className: 'bg-red-100 text-red-700' },
  medium: { label: '中', className: 'bg-amber-100 text-amber-700' },
  low: { label: '低', className: 'bg-gray-100 text-gray-600' },
};

const REVIEW_TYPE_LABEL: Record<string, string> = {
  content: '内容',
  structure: '结构',
  description: '画面描述',
  dialogue: '台词',
  pacing: '节奏',
  consistency: '一致性',
  format: '格式',
};

const REVIEW_ACTION_LABEL: Record<string, string> = {
  replace: '改写',
  insert_after: '插入',
  delete: '删除',
};

const DISABLED_ACTION_CLASS = 'disabled:cursor-not-allowed disabled:border-gray-200 disabled:bg-none disabled:bg-gray-100 disabled:text-gray-400 disabled:opacity-100 disabled:shadow-none disabled:hover:bg-gray-100 disabled:hover:text-gray-400';

const REPARSE_STATUS_LABEL: Record<string, string> = {
  pending: '等待更新人物/场景',
  running: '正在更新人物/场景',
  done: '人物/场景已更新',
  failed: '人物/场景更新失败',
  stopped: '人物/场景更新已停止',
  superseded: '已被新版本替代，等待最新重解析',
  accepted_stale: '已接受旧人物/场景',
};

/* ─── Logline 六要素展示卡 ─── */
function LoglineSummaryBar({ logline }: { logline: LoglineData }) {
  const items = [
    { icon: Lightbulb, label: 'Logline', value: logline.logline, color: 'text-amber-600' },
    { icon: User, label: '主角', value: logline.who, color: 'text-blue-600' },
    { icon: Target, label: '目标', value: logline.goal, color: 'text-green-600' },
    { icon: Crosshair, label: '障碍', value: logline.conflict, color: 'text-red-500' },
    { icon: RefreshCw, label: '反转', value: logline.twist, color: 'text-purple-600' },
    { icon: Palette, label: '主题', value: logline.theme, color: 'text-cyan-600' },
  ];
  return (
    <div className="bg-gradient-to-r from-amber-50 to-orange-50 border border-amber-200 rounded-xl p-4">
      <div className="flex items-center gap-2 mb-3">
        <Lightbulb className="w-4 h-4 text-amber-500" />
        <span className="text-xs font-semibold text-amber-700">Logline 核心</span>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6 gap-3">
        {items.map(({ icon: Icon, label, value, color }) => (
          <div key={label} className="min-w-0">
            <div className={`flex items-center gap-1 mb-1 ${color}`}>
              <Icon className="w-3 h-3 flex-shrink-0" />
              <span className="text-[10px] font-semibold">{label}</span>
            </div>
            <p className="text-xs text-gray-600 leading-relaxed break-words">{value}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function ScriptStage({ state, sessionId, onConfirm, onIntervene, onExecute, onRegenerateStage, scriptSource, onUpdateArtifact, onArtifactMutated, showConfirm, isRunning, hasPendingItems, hasNextStageStarted, staleStoryboardEpisodes, staleFinalVideos, onRegenerateStoryboardEpisodes, scriptLocked = false, castReparse = null, castReparseReady = true, castSuggestions = [], castPollPaused = false, stagesReady = true }: StageViewProps) {
  const data = (state.artifact || {}) as ScriptData;

  const isLoglinePhase = data.phase === 'logline_selection' || data.phase === 'logline_confirm' || data.phase === 'mode_selection';
  const isImportMode = Boolean(data.meta?.source_format);
  const isUploadMode = scriptSource === 'upload' || isImportMode;
  const pendingReview = data.pending_review;
  const reviewKey = pendingReview?.created_at || (pendingReview ? 'pending' : '');
  const reviewIssues = Array.isArray(pendingReview?.issues) ? pendingReview.issues : [];

  // 时长提示：目标、估算与最低可达；手改后由后端规则估算刷新。
  const durationCheck = (data.meta?.duration_check || null) as {
    status?: string;
    target_seconds?: number | null;
    target_source?: string;
    estimate_seconds?: number;
    minimum_seconds?: number;
  } | null;
  const durationTone = DURATION_TONE[
    durationCheck?.status === 'over' ? 'over' : durationCheck?.status === 'under' ? 'under' : 'ok'
  ];
  const importSummary = (data.meta?.import_summary || null) as {
    removed_lines?: number;
    removed?: Array<{ line?: number; text?: string; kind?: string; reason?: string }>;
  } | null;
  const [showRemovedLines, setShowRemovedLines] = useState(false);
  const [targetDraft, setTargetDraft] = useState('');
  const [savingTarget, setSavingTarget] = useState(false);
  const [targetOverride, setTargetOverride] = useState<number | null>(null);
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [policyNotice, setPolicyNotice] = useState('');

  const [editingEpisodeIndex, setEditingEpisodeIndex] = useState<number | null>(null);
  const [savingEpisodeIndex, setSavingEpisodeIndex] = useState<number | null>(null);
  const [episodeDraft, setEpisodeDraft] = useState<{ title: string; content: string }>({ title: '', content: '' });
  const [editingCharacterIndex, setEditingCharacterIndex] = useState<number | null>(null);
  const [savingCharacterIndex, setSavingCharacterIndex] = useState<number | null>(null);
  const [characterDraft, setCharacterDraft] = useState({
    name: '',
    species: '',
    description: '',
  });
  const [editingSettingIndex, setEditingSettingIndex] = useState<number | null>(null);
  const [savingSettingIndex, setSavingSettingIndex] = useState<number | null>(null);
  const [settingDraft, setSettingDraft] = useState({ name: '', description: '' });
  const [deleteMode, setDeleteMode] = useState({
    characters: false,
    settings: false,
    episodes: false,
  });
  const [showRevisionDialog, setShowRevisionDialog] = useState(false);
  const [revisionInstruction, setRevisionInstruction] = useState('');
  const [revisionScope, setRevisionScope] = useState<'all' | 'episode'>('all');
  const [revisionEpisode, setRevisionEpisode] = useState<number | null>(null);
  const [showApplyConfirm, setShowApplyConfirm] = useState(false);
  const [dismissedReviewKey, setDismissedReviewKey] = useState('');
  const [reviewSelectionByKey, setReviewSelectionByKey] = useState<Record<string, string[]>>({});
  const [reviewApplyKey, setReviewApplyKey] = useState('');
  const [actionError, setActionError] = useState<{ message: string; code?: string; fields?: string[] } | null>(null);
  const [castControlBusy, setCastControlBusy] = useState(false);
  const contentLocked = scriptLocked || isRunning;
  const reparseStatus = castReparse?.status;
  const reparseActive = Boolean(reparseStatus && ['pending', 'running', 'superseded'].includes(reparseStatus));
  // 质检结果弹窗与勾选状态均由 pending_review 派生，不靠 effect 写 state（新结果自动弹出）。
  // 质检仅导入模式开放：灵感生成会话即使携带历史 pending_review 也不弹窗、不显示入口。
  const showReviewDialog = isImportMode && Boolean(pendingReview) && dismissedReviewKey !== reviewKey;
  // 默认不勾选：用户必须逐条确认后才可应用（尤其是 delete / 整行 replace）
  const selectedReviewIds = reviewSelectionByKey[reviewKey] ?? [];
  // 应用失败只展示本次质检触发的错误；弹窗打开期间其它动作失败不误报为“应用失败”
  const reviewApplyAttempted = Boolean(reviewKey) && reviewApplyKey === reviewKey;
  const reviewDisplayError = reviewApplyAttempted && state.status === 'error'
    ? (state.error || '应用失败，请重试')
    : '';
  /**
   * 集级/成片过期提示全部取 `stageStates` 派生的 props（openspec: stage-view-resync）：
   * 保存与确认都会走一次 `resyncSessionView({ refreshArtifacts: true })` 重算它们。
   * 不再另存一份本地累加列表：否则“确认已接受旧结果”后本地残留的集号会让提示与
   * 重跑按钮继续显示，误导用户重复付费。
   */
  const staleEpisodes = Array.from(new Set(staleStoryboardEpisodes || [])).sort((a, b) => a - b);
  const finalVideosStale = Boolean(staleFinalVideos);

  const hasContent = Boolean(data.title || data.characters?.length || data.scenes?.length);

  const getEpisodeNumber = (ep: ScriptEpisode, index: number) =>
    Number(ep.episode_number || ep.act_number || index + 1);

  const patchScriptArtifact = async (patch: Record<string, unknown>) => {
    if (!sessionId) throw new Error('缺少会话 ID');
    const response = await apiFetch(`/api/project/${sessionId}/artifact/script_generation`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    setActionError(null);
    if (!response.ok) {
      try {
        await throwResponseError(response, '保存剧本修改失败');
      } catch (error) {
        const apiError = error as ApiRequestError;
        setActionError({ message: apiError.message, code: apiError.code, fields: apiError.fields });
        throw error;
      }
    }
    const result = await response.json();
    // 写入即同步（openspec: stage-view-resync）：剧本变更会重建角色/场景条目并标下游为待重新确认，
    // 因此除了回写状态表，还要重取受影响阶段产物，不让用户靠刷新页面才能看到结果。
    onArtifactMutated?.(result?.status_map, { refreshArtifacts: true });
    return result;
  };

  const runCastControl = async (action: () => Promise<unknown>) => {
    if (!sessionId || castControlBusy) return;
    setCastControlBusy(true);
    setActionError(null);
    try {
      await action();
      onArtifactMutated?.(undefined, { refreshArtifacts: true });
    } catch (error) {
      const apiError = error as ApiRequestError;
      setActionError({ message: apiError.message, code: apiError.code, fields: apiError.fields });
    } finally {
      setCastControlBusy(false);
    }
  };

  const retryReparse = () => {
    if (!castReparse || castReparse.attempt == null || !castReparse.base_version) return;
    void runCastControl(() => retryCastReparse(sessionId, castReparse.attempt as number, castReparse.base_version as string));
  };

  const acceptStale = () => {
    if (!castReparse || castReparse.attempt == null || !castReparse.base_version) return;
    if (!window.confirm('接受旧人物/场景后，下游将使用当前清单继续；新正文仍会再次触发重解析。确定接受吗？')) return;
    void runCastControl(() => acceptCastReparseStale(sessionId, castReparse.attempt as number, castReparse.base_version as string));
  };

  const stopReparse = () => {
    void runCastControl(() => stopCastReparse(sessionId));
  };

  const applySuggestion = (suggestion: CastSuggestion) => {
    if (!castReparse?.base_version) return;
    const risky = suggestion.kind === 'rename' || suggestion.reason === 'removed_from_body';
    if (risky && !window.confirm('该操作会按建议修改人物/场景清单，确定采纳吗？')) return;
    void runCastControl(() => applyCastSuggestions(sessionId, [suggestion.id], castReparse.base_version as string));
  };

  const revision = data.pending_revision;
  const revisionEpisodes = Array.isArray(data.episodes) ? data.episodes : [];

  const openRevisionDialogForEpisode = (episodeNumber: number) => {
    setRevisionScope('episode');
    setRevisionEpisode(episodeNumber);
    setShowRevisionDialog(true);
  };

  const submitRevision = () => {
    const instruction = revisionInstruction.trim();
    if (!instruction) return;
    const payload: Record<string, unknown> = {
      action: 'revise_script',
      instruction,
      scope: revisionScope,
    };
    if (revisionScope === 'episode') {
      const target = revisionEpisode
        ?? revisionEpisodes[0]?.episode_number
        ?? revisionEpisodes[0]?.act_number;
      if (!target) return;
      payload.episode_number = Number(target);
    }
    onIntervene(payload);
    setShowRevisionDialog(false);
  };

  const cancelRevision = async () => {
    try {
      await patchScriptArtifact({ pending_revision: null });
      onUpdateArtifact?.({ pending_revision: undefined });
      // 状态表回写已由 patchScriptArtifact 统一完成（写入即同步，不等下一轮轮询）
      setShowRevisionDialog(false);
      setShowApplyConfirm(false);
    } catch (error) {
      console.error('取消修订失败:', error);
    }
  };

  const applyRevision = (confirmRemovals: boolean, confirmOverwrites: boolean) => {
    onIntervene({
      action: 'apply_revision',
      confirm_removals: confirmRemovals,
      confirm_overwrites: confirmOverwrites,
    });
    setShowApplyConfirm(false);
  };

  const startScriptReview = () => {
    setDismissedReviewKey('');
    setReviewApplyKey('');
    onIntervene({ action: 'review_script' });
  };

  const toggleReviewIssue = (issueId: string) => {
    const next = selectedReviewIds.includes(issueId)
      ? selectedReviewIds.filter(id => id !== issueId)
      : [...selectedReviewIds, issueId];
    setReviewSelectionByKey({ [reviewKey]: next });
  };

  const selectAllReviewIssues = () => {
    setReviewSelectionByKey({ [reviewKey]: reviewIssues.map(issue => issue.id) });
  };

  const selectNoReviewIssues = () => {
    setReviewSelectionByKey({ [reviewKey]: [] });
  };

  const dismissReviewDialog = () => {
    setDismissedReviewKey(reviewKey);
  };

  const applySelectedReview = () => {
    if (!selectedReviewIds.length) return;
    // 不提前收起弹窗：应用成功由 pending_review 消失自动关闭；失败时弹窗留在原处
    // 展示 state.error，用户可直接重试。
    setReviewApplyKey(reviewKey);
    onIntervene({ action: 'apply_script_review', selected_issue_ids: selectedReviewIds });
  };

  const toggleDeleteMode = (key: keyof typeof deleteMode) => {
    setDeleteMode(prev => ({ ...prev, [key]: !prev[key] }));
  };

  const createCharacter = async () => {
    const nextCharacter: ScriptCharacter = {
      name: '新人物',
      species: '',
      description: '请填写人物描述。',
    };
    const nextCharacters = [...(data.characters || []), nextCharacter];
    try {
      const result = await patchScriptArtifact({ characters: nextCharacters });
      const characters = result.artifact?.characters || nextCharacters;
      onUpdateArtifact?.({ characters });
      startCharacterEdit(characters[characters.length - 1], characters.length - 1);
    } catch (error) {
      console.error('新建角色失败:', error);
    }
  };

  const deleteCharacter = async (index: number) => {
    const target = data.characters?.[index];
    if (!target) return;
    const confirmText = `确认删除人物「${target.name || index + 1}」吗？\n\n该条目将从人物/场景阶段产物中移除（已生成的图片/视频文件不会被删除，只移除引用）。`;
    if (!window.confirm(confirmText)) return;
    try {
      const nextCharacters = (data.characters || []).filter((_, itemIndex) => itemIndex !== index);
      const result = await patchScriptArtifact({ characters: nextCharacters });
      onUpdateArtifact?.({ characters: result.artifact?.characters || nextCharacters });
      if (editingCharacterIndex === index) cancelCharacterEdit();
    } catch (error) {
      console.error('删除角色失败:', error);
    }
  };

  const createSetting = async () => {
    const nextSetting: ScriptSetting = {
      name: '新场景',
      description: '请填写场景描述。',
    };
    const nextSettings = [...(data.settings || []), nextSetting];
    try {
      const result = await patchScriptArtifact({ settings: nextSettings });
      const settings = result.artifact?.settings || nextSettings;
      onUpdateArtifact?.({ settings });
      startSettingEdit(settings[settings.length - 1], settings.length - 1);
    } catch (error) {
      console.error('新建场景失败:', error);
    }
  };

  const deleteSetting = async (index: number) => {
    const target = data.settings?.[index];
    if (!target) return;
    const confirmText = `确认删除场景「${target.name || index + 1}」吗？\n\n该条目将从角色/场景阶段产物中移除（已生成的图片/视频文件不会被删除，只移除引用）。`;
    if (!window.confirm(confirmText)) return;
    try {
      const nextSettings = (data.settings || []).filter((_, itemIndex) => itemIndex !== index);
      const result = await patchScriptArtifact({ settings: nextSettings });
      onUpdateArtifact?.({ settings: result.artifact?.settings || nextSettings });
      if (editingSettingIndex === index) cancelSettingEdit();
    } catch (error) {
      console.error('删除场景失败:', error);
    }
  };

  const createEpisode = async () => {
    const nextNumber = (data.episodes || []).reduce((max, ep, index) => {
      return Math.max(max, getEpisodeNumber(ep, index));
    }, 0) + 1;
    const nextEpisode: ScriptEpisode = {
      act_number: nextNumber,
      episode_number: nextNumber,
      act_title: '新剧集',
      content: '请填写本集剧情。',
    };
    const nextEpisodes = [...(data.episodes || []), nextEpisode];
    try {
      const result = await patchScriptArtifact({ episodes: nextEpisodes });
      const episodes = result.artifact?.episodes || nextEpisodes;
      onUpdateArtifact?.({ episodes });
      startEpisodeEdit(episodes[episodes.length - 1], episodes.length - 1);
    } catch (error) {
      console.error('新建分集失败:', error);
    }
  };

  const deleteEpisode = async (index: number) => {
    const target = data.episodes?.[index];
    if (!target || !window.confirm(`确认删除第 ${getEpisodeNumber(target, index)} 集「${target.act_title || ''}」吗？`)) return;
    try {
      const nextEpisodes = (data.episodes || []).filter((_, itemIndex) => itemIndex !== index);
      const result = await patchScriptArtifact({ episodes: nextEpisodes });
      onUpdateArtifact?.({ episodes: result.artifact?.episodes || nextEpisodes });
      if (editingEpisodeIndex === index) cancelEpisodeEdit();
    } catch (error) {
      console.error('删除分集失败:', error);
    }
  };

  const startEpisodeEdit = (ep: ScriptEpisode, index: number) => {
    setEditingEpisodeIndex(index);
    setEpisodeDraft({
      title: ep.act_title || '',
      content: ep.content || '',
    });
  };

  const cancelEpisodeEdit = () => {
    setEditingEpisodeIndex(null);
    setEpisodeDraft({ title: '', content: '' });
  };

  const saveEpisodeEdit = async (ep: ScriptEpisode, index: number) => {
    if (!sessionId || savingEpisodeIndex !== null) return;
    setSavingEpisodeIndex(index);
    try {
      const nextEpisodes = (data.episodes || []).map((item, itemIndex) => {
        if (itemIndex !== index) return item;
        return {
          ...item,
          act_title: episodeDraft.title,
          ...(Object.prototype.hasOwnProperty.call(item, 'title') ? { title: episodeDraft.title } : {}),
          content: episodeDraft.content,
        };
      });
      const result = await patchScriptArtifact({ episodes: nextEpisodes });
      if (result.artifact?.episodes) {
        onUpdateArtifact?.({ episodes: result.artifact.episodes });
      }
      cancelEpisodeEdit();
    } catch (error) {
      console.error('保存分集剧本失败:', error);
    } finally {
      setSavingEpisodeIndex(null);
    }
  };

  const startCharacterEdit = (character: ScriptCharacter, index: number) => {
    setEditingCharacterIndex(index);
    setEditingSettingIndex(null);
    setCharacterDraft({
      name: character.name || '',
      species: character.species || '',
      description: character.description || '',
    });
  };

  const cancelCharacterEdit = () => {
    setEditingCharacterIndex(null);
    setCharacterDraft({
      name: '',
      species: '',
      description: '',
    });
  };

  const saveCharacterEdit = async (index: number) => {
    if (savingCharacterIndex !== null) return;
    setSavingCharacterIndex(index);
    try {
      const nextCharacters = (data.characters || []).map((character, itemIndex) => {
        if (itemIndex !== index) return character;
        const restCharacter = { ...character };
        delete restCharacter.role;
        delete restCharacter.personality;
        delete restCharacter.motivation;
        delete restCharacter.arc_description;
        return {
          ...restCharacter,
          name: characterDraft.name,
          species: characterDraft.species,
          description: characterDraft.description,
        };
      });
      const result = await patchScriptArtifact({ characters: nextCharacters });
      if (result.artifact?.characters) {
        onUpdateArtifact?.({ characters: result.artifact.characters });
      }
      cancelCharacterEdit();
    } catch (error) {
      console.error('保存角色失败:', error);
    } finally {
      setSavingCharacterIndex(null);
    }
  };

  const startSettingEdit = (setting: ScriptSetting, index: number) => {
    setEditingSettingIndex(index);
    setEditingCharacterIndex(null);
    setSettingDraft({
      name: setting.name || '',
      description: setting.description || '',
    });
  };

  const cancelSettingEdit = () => {
    setEditingSettingIndex(null);
    setSettingDraft({ name: '', description: '' });
  };

  const saveSettingEdit = async (index: number) => {
    if (savingSettingIndex !== null) return;
    setSavingSettingIndex(index);
    try {
      const nextSettings = (data.settings || []).map((setting, itemIndex) => (
        itemIndex === index
          ? { ...setting, name: settingDraft.name, description: settingDraft.description }
          : setting
      ));
      const result = await patchScriptArtifact({ settings: nextSettings });
      if (result.artifact?.settings) {
        onUpdateArtifact?.({ settings: result.artifact.settings });
      }
      cancelSettingEdit();
    } catch (error) {
      console.error('保存场景失败:', error);
    } finally {
      setSavingSettingIndex(null);
    }
  };

  return (
    <div className="flex h-full min-w-0 flex-col">
      {state.status === 'running' && (
        <div className="sticky top-0 z-20 flex-shrink-0 border-b border-blue-100 bg-white/95 px-4 py-3 shadow-sm backdrop-blur sm:px-6">
          <StageProgress
            message={state.progressMessage}
            fallback={hasContent ? '正在处理剧本...' : '正在生成剧本...'}
            progress={state.progress}
            color={hasContent ? 'cyan' : 'blue'}
            floating
          />
        </div>
      )}
      <div className="flex-1 min-w-0 overflow-y-auto p-4 sm:p-6">

        {durationCheck && durationCheck.status && durationCheck.status !== 'unknown' && (
          <div className={`mb-4 rounded-xl border px-4 py-3 text-xs ${durationTone.panel}`}>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <span className="font-bold">
                目标 {targetOverride ?? durationCheck.target_seconds ?? '-'}s
                {durationCheck.target_source === 'user'
                  ? '（用户填写）'
                  : durationCheck.target_source === 'idea'
                    ? '（idea）'
                    : durationCheck.target_source === 'script_label'
                      ? '（剧本标注）'
                      : durationCheck.target_source === 'default'
                        ? '（默认）'
                        : ''}
              </span>
              <span>估算 {durationCheck.estimate_seconds ?? '-'}s</span>
              <span>最低可达 {durationCheck.minimum_seconds ?? '-'}s</span>
              <span className="font-bold">
                {durationCheck.status === 'over' ? '超出目标' : durationCheck.status === 'under' ? '低于目标' : '接近目标'}
              </span>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <input
                type="number"
                min={5}
                max={120}
                placeholder={String(durationCheck.target_seconds ?? 20)}
                value={targetDraft}
                onChange={(e) => setTargetDraft(e.target.value)}
                className={`w-20 rounded border ${durationTone.border} bg-white/80 px-2 py-1 text-xs`}
              />
              <button
                onClick={async () => {
                  const value = parseInt(targetDraft || String(durationCheck.target_seconds ?? 20), 10);
                  if (!Number.isFinite(value) || value < 5 || value > 120) {
                    setActionError({ message: '目标时长需在 5-120 秒之间' });
                    return;
                  }
                  setSavingTarget(true);
                  try {
                    const resp = await apiFetch(`/api/project/${sessionId}/preferences`, {
                      method: 'PATCH',
                      headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify({ target_duration_seconds: value }),
                    });
                    if (!resp.ok) throw new Error('保存目标失败');
                    setTargetDraft('');
                    setTargetOverride(value);
                    onArtifactMutated?.();
                  } catch (error) {
                    setActionError({ message: error instanceof Error ? error.message : '保存目标失败' });
                  } finally {
                    setSavingTarget(false);
                  }
                }}
                disabled={savingTarget}
                className={`rounded ${durationTone.fill} px-2 py-1 font-bold disabled:opacity-50`}
              >
                调整目标
              </button>
              {importSummary && (importSummary.removed_lines || 0) > 0 && (
                <button
                  onClick={() => setShowRemovedLines(!showRemovedLines)}
                  className={`rounded border ${durationTone.border} px-2 py-1`}
                >
                  查看被清理行（{importSummary.removed_lines}）
                </button>
              )}
              {(['keep', 'compress', 'pad'] as const).map((policy) => (
                <button
                  key={policy}
                  onClick={async () => {
                    setSavingPolicy(true);
                    try {
                      const resp = await apiFetch(`/api/project/${sessionId}/preferences`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ duration_policy: policy }),
                      });
                      if (!resp.ok) throw new Error('保存时长策略失败');
                      setPolicyNotice('策略已保存；已有分镜需在分镜页重新生成后生效');
                      onArtifactMutated?.();
                    } catch (error) {
                      setActionError({
                        message: error instanceof Error ? error.message : '保存时长策略失败',
                      });
                    } finally {
                      setSavingPolicy(false);
                    }
                  }}
                  disabled={savingPolicy}
                  className={`rounded border ${durationTone.border} px-2 py-1 disabled:opacity-50`}
                >
                  {policy === 'keep' ? '保留内容' : policy === 'compress' ? '按目标压缩' : '补足到目标'}
                </button>
              ))}
            </div>
            {policyNotice && <p className="mt-1 text-[11px] font-medium">{policyNotice}</p>}
            {showRemovedLines && importSummary?.removed?.length ? (
              <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto rounded bg-white/70 p-2">
                {importSummary.removed.map((item, index) => (
                  <li key={`${item.line}-${index}`} className="text-[11px]">
                    第 {item.line ?? '-'} 行 · {item.reason || item.kind || '非正文'}：{item.text}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        )}

        {!!data.meta?.source_format && (
          <div className="mb-4 space-y-1">
            <p className="text-xs text-gray-400">
              导入剧本 ·{" "}
              {data.meta.source_format === 'act'
                ? '幕结构（整篇 1 集）'
                : data.meta.source_format === 'episode'
                  ? '集结构'
                  : data.meta.source_format === 'scene'
                    ? '场结构（整篇 1 集）'
                    : data.meta.source_format === 'markdown'
                      ? '标题结构'
                      : '无分段标记（整篇 1 集）'}
              {` · ${data.episodes?.length || 0} 集`}
              {data.meta.target_duration_seconds ? ` · 目标 ${data.meta.target_duration_seconds} 秒` : ''}
            </p>
            {(data.episodes || []).some(ep => (ep.content || '').split('\n').filter(Boolean).length > 60) && (
              <p className="text-xs text-amber-600">
                部分集行数较多；分镜阶段按内容完整优先保留，不再为原剧本时长压缩正文。
              </p>
            )}
          </div>
        )}

        {actionError && (
          <div role="alert" className="mb-4 flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            <AlertCircle className="mt-0.5 h-4 w-4 flex-shrink-0" />
            <span>
              {actionError.message}
              {actionError.code && <span className="ml-2 font-mono text-[11px]">({actionError.code})</span>}
              {actionError.fields && actionError.fields.length > 0 && (
                <span className="ml-2">字段：{actionError.fields.join('、')}</span>
              )}
            </span>
          </div>
        )}

        {scriptLocked && (
          <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
            <p className="font-bold">剧本已进入角色阶段，正文、人物与场景已锁定；如需修改请新建会话。</p>
            <p className="mt-1 text-xs text-amber-700">仍可查看剧本、历史记录，或使用下方人物/场景更新控制。</p>
          </div>
        )}

        {castReparse && (
          <div className={`mb-4 rounded-xl border px-4 py-3 ${reparseStatus === 'failed' ? 'border-red-200 bg-red-50' : reparseStatus === 'accepted_stale' ? 'border-amber-200 bg-amber-50' : 'border-blue-200 bg-blue-50'}`}>
            <div className="flex flex-wrap items-center gap-2">
              {reparseActive && <Loader2 className="h-4 w-4 animate-spin text-blue-600" />}
              {reparseStatus === 'done' && <CheckCircle2 className="h-4 w-4 text-green-600" />}
              {reparseStatus === 'failed' && <AlertCircle className="h-4 w-4 text-red-600" />}
              <span className="text-sm font-bold text-gray-800">{REPARSE_STATUS_LABEL[reparseStatus || ''] || reparseStatus}</span>
              {castReparse.summary && (
                <span className="text-xs text-gray-500">
                  新增 {Number(castReparse.summary.added || 0)} · 更新 {Number(castReparse.summary.updated || 0)} · 建议 {castSuggestions.length}
                </span>
              )}
              <div className="ml-auto flex flex-wrap items-center gap-2">
                {(reparseStatus === 'pending' || reparseStatus === 'running') && (
                  <button onClick={stopReparse} disabled={castControlBusy} className="rounded-lg border border-red-200 bg-white px-3 py-1.5 text-xs font-bold text-red-600 hover:bg-red-50 disabled:opacity-50">
                    <Square className="mr-1 inline h-3 w-3" />停止更新
                  </button>
                )}
                {(reparseStatus === 'failed' || reparseStatus === 'stopped') && (
                  <>
                    <button onClick={retryReparse} disabled={castControlBusy} className="rounded-lg border border-blue-200 bg-white px-3 py-1.5 text-xs font-bold text-blue-600 hover:bg-blue-50 disabled:opacity-50">重试</button>
                    <button onClick={acceptStale} disabled={castControlBusy} className="rounded-lg border border-amber-200 bg-white px-3 py-1.5 text-xs font-bold text-amber-700 hover:bg-amber-50 disabled:opacity-50">接受旧清单继续</button>
                  </>
                )}
              </div>
            </div>
            {castPollPaused && reparseActive && (
              <p className="mt-1 text-xs text-amber-700">状态刷新已暂停（已覆盖文本模型最长等待时间），请刷新页面继续跟踪。</p>
            )}
            {reparseStatus === 'superseded' && <p className="mt-1 text-xs text-blue-700">旧任务不会覆盖新正文；页面将继续轻轮询最新版本。</p>}
            {reparseStatus === 'accepted_stale' && <p className="mt-1 text-xs text-amber-700">当前使用旧人物/场景继续，存在与正文不一致的风险。</p>}
            {reparseStatus === 'failed' && castReparse.error && <p className="mt-1 text-xs text-red-700">{castReparse.error}</p>}
            {castSuggestions.length > 0 && (
              <div className="mt-3 space-y-2 border-t border-blue-200 pt-3">
                {castSuggestions.map(suggestion => (
                  <div key={suggestion.id} className="flex flex-wrap items-center gap-2 text-xs text-gray-700">
                    <span>
                      {suggestion.kind === 'rename'
                        ? `改名建议：${suggestion.from || ''} → ${suggestion.to || ''}`
                        : suggestion.reason === 'removed_from_body'
                          ? `删除候选：${suggestion.name || ''}`
                          : `描述建议：${suggestion.name || ''}`}
                    </span>
                    {suggestion.description && <span className="text-gray-500">{suggestion.description}</span>}
                    <button onClick={() => applySuggestion(suggestion)} disabled={castControlBusy || scriptLocked} className="ml-auto rounded-lg border border-blue-200 bg-white px-2.5 py-1 font-bold text-blue-600 hover:bg-blue-50 disabled:opacity-50">采纳</button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* 运行中 - 已选 Logline & 逐幕生成结果 */}
        {state.status === 'running' && (
          <>
            {data.selected_logline && (
              <div className="mb-4">
                <LoglineSummaryBar logline={data.selected_logline} />
              </div>
            )}

            {/* 节拍表展示 */}
            {data.beat_sheet && (
              <div className="mb-4">
                <div className="flex items-center gap-2 mb-2">
                  <BookOpen className="w-4 h-4 text-orange-500" />
                  <h3 className="text-sm font-semibold text-gray-700">节拍表 (Beat Sheet)</h3>
                </div>
                <div className="bg-white border border-gray-200 rounded-xl p-4">
                  <pre className="text-sm text-gray-600 leading-relaxed whitespace-pre-wrap font-sans">{data.beat_sheet}</pre>
                </div>
              </div>
            )}

            {/* 逐幕完成的分场结果 */}
            {data.completed_acts && data.completed_acts.length > 0 && (
              <div className="mb-4 space-y-4">
                {data.completed_acts.map((actData) => (
                  <div key={actData.act}>
                    {/* 幕分隔线 */}
                    <div className="flex items-center gap-3 mb-3">
                      <div className="flex-1 h-px bg-gradient-to-r from-purple-200 to-transparent" />
                      <span className="px-3 py-1 bg-purple-50 text-purple-600 text-xs font-semibold rounded-full whitespace-nowrap">
                        第{actData.act}幕 — {actData.act_name}
                      </span>
                      <div className="flex-1 h-px bg-gradient-to-l from-purple-200 to-transparent" />
                    </div>

                    {/* 本幕场景 */}
                    <div className="space-y-2">
                      {actData.scenes.map((sc, i) => (
                        <div key={i} className="bg-white border border-gray-200 rounded-xl p-4 hover:shadow-sm transition-shadow">
                          <div className="flex items-center gap-3 mb-2">
                            <span className="flex items-center justify-center w-7 h-7 rounded-full bg-purple-100 text-purple-700 text-xs font-bold flex-shrink-0">{sc.scene_number}</span>
                            <span className="px-2 py-0.5 bg-green-50 text-green-600 text-xs rounded-full">{sc.location}</span>
                            <div className="flex flex-wrap gap-1">
                              {(sc.characters || []).map((c, ci: number) => (
                                <span key={ci} className="px-2 py-0.5 bg-blue-50 text-blue-600 text-xs rounded-full">{c}</span>
                              ))}
                            </div>
                          </div>
                          <p className="text-sm text-gray-600 leading-relaxed pl-10">{sc.plot}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}

          </>
        )}

        {/* 错误 */}
        {state.error && (
          <div className="text-sm text-red-600 bg-red-50 border border-red-200 p-4 rounded-xl mb-4">{state.error}</div>
        )}

        {/* ===== Logline 选择/确认阶段 ===== */}
        {isLoglinePhase && state.status === 'waiting' && (
          <div className="space-y-4">
            {/* 3 个 Logline 选项卡 */}
            {data.phase === 'logline_selection' && data.logline_options && (
              <>
                <div className="flex items-center gap-2 mb-2">
                  <Lightbulb className="w-4 h-4 text-amber-500" />
                  <h3 className="text-sm font-semibold text-gray-700">选择一个 Logline 方案</h3>
                  <span className="text-xs text-gray-400">点击卡片以选择</span>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  {data.logline_options.map((opt, i) => (
                    <button
                      key={i}
                      onClick={() => onIntervene({ selected_logline: opt })}
                      className="text-left p-4 bg-white border border-gray-200 rounded-xl hover:border-blue-400 hover:shadow-md transition-all group cursor-pointer"
                    >
                      <p className="text-sm font-medium text-gray-800 group-hover:text-blue-600 mb-3 leading-relaxed">
                        {opt.logline}
                      </p>
                      <div className="space-y-1.5 text-xs text-gray-500">
                        <p><span className="text-gray-600 font-medium">主角:</span> {opt.who}</p>
                        <p><span className="text-gray-600 font-medium">目标:</span> {opt.goal}</p>
                        <p><span className="text-gray-600 font-medium">障碍:</span> {opt.conflict}</p>
                        <p><span className="text-gray-600 font-medium">反转:</span> {opt.twist}</p>
                        <p><span className="text-gray-600 font-medium">主题:</span> {opt.theme}</p>
                      </div>
                    </button>
                  ))}
                </div>
              </>
            )}

            {/* 单个 Logline 确认 */}
            {data.phase === 'logline_confirm' && data.logline_summary && (
              <>
                <div className="flex items-center gap-2 mb-2">
                  <Lightbulb className="w-4 h-4 text-amber-500" />
                  <h3 className="text-sm font-semibold text-gray-700">Logline 提取结果</h3>
                </div>
                <LoglineSummaryBar logline={data.logline_summary} />
                <div className="flex justify-center pt-2">
                  <button
                    onClick={() => onIntervene({ selected_logline: data.logline_summary })}
                    className="flex items-center gap-2 px-5 py-2.5 bg-blue-500 text-white rounded-lg text-sm font-medium hover:bg-blue-600 transition-colors"
                  >
                    <Sparkles className="w-4 h-4" />
                    确认 Logline 并生成剧本
                  </button>
                </div>
              </>
            )}

            {/* 创作模式选择 */}
            {data.phase === 'mode_selection' && (
              <>
                {data.selected_logline && (
                  <div className="mb-4">
                    <LoglineSummaryBar logline={data.selected_logline} />
                  </div>
                )}
                <div className="flex items-center gap-2 mb-3">
                  <Film className="w-4 h-4 text-purple-500" />
                  <h3 className="text-sm font-semibold text-gray-700">选择创作模式</h3>
                </div>
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <button
                    onClick={() => onIntervene({ selected_mode: 'movie' })}
                    className="text-left p-5 bg-white border-2 border-gray-200 rounded-xl hover:border-purple-400 hover:shadow-lg transition-all group cursor-pointer"
                  >
                    <div className="flex items-center gap-2 mb-3">
                      <span className="flex items-center justify-center w-10 h-10 rounded-xl bg-purple-100 text-purple-600 text-lg">🎬</span>
                      <span className="text-base font-semibold text-gray-800 group-hover:text-purple-600">电影模式</span>
                    </div>
                    <p className="text-sm text-gray-600 leading-relaxed mb-3">
                      按照四幕结构生成完整情节，叙事连贯丰富，有完整的起承转合。
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      <span className="px-2 py-0.5 bg-purple-50 text-purple-500 text-xs rounded-full">四幕结构</span>
                      <span className="px-2 py-0.5 bg-purple-50 text-purple-500 text-xs rounded-full">叙事完整</span>
                      <span className="px-2 py-0.5 bg-purple-50 text-purple-500 text-xs rounded-full">情节丰富</span>
                    </div>
                  </button>
                  <button
                    onClick={() => onIntervene({ selected_mode: 'micro' })}
                    className="text-left p-5 bg-white border-2 border-gray-200 rounded-xl hover:border-cyan-400 hover:shadow-lg transition-all group cursor-pointer"
                  >
                    <div className="flex items-center gap-2 mb-3">
                      <span className="flex items-center justify-center w-10 h-10 rounded-xl bg-cyan-100 text-cyan-600 text-lg">🎞️</span>
                      <span className="text-base font-semibold text-gray-800 group-hover:text-cyan-600">微电影模式</span>
                    </div>
                    <p className="text-sm text-gray-600 leading-relaxed mb-3">
                      所有内容生成在一幕内，叙事节奏快，情节紧凑，适合短片创作。
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      <span className="px-2 py-0.5 bg-cyan-50 text-cyan-500 text-xs rounded-full">单幕结构</span>
                      <span className="px-2 py-0.5 bg-cyan-50 text-cyan-500 text-xs rounded-full">节奏紧凑</span>
                      <span className="px-2 py-0.5 bg-cyan-50 text-cyan-500 text-xs rounded-full">3-6场景</span>
                    </div>
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {/* ===== 剧本AI修改：预览 ===== */}
        {revision && (
          <section className="mb-6 bg-amber-50 border border-amber-200 rounded-xl p-4">
            <div className="flex flex-wrap items-center gap-2 mb-2">
              <Sparkles className="w-4 h-4 text-amber-600" />
              <h3 className="text-sm font-semibold text-amber-800">修订预览</h3>
              <span className="text-xs text-amber-600">
                {revision.scope === 'episode' ? `仅第 ${revision.episode_number ?? '?'} 集` : '全剧'}
              </span>
            </div>
            <p className="text-sm text-gray-700 mb-2">{revision.summary || '（模型未返回摘要）'}</p>
            {!!revision.diff_episode_numbers?.length && (
              <div className="flex flex-wrap gap-1.5 mb-2">
                {revision.diff_episode_numbers.map(num => (
                  <span key={num} className="px-2 py-0.5 bg-white border border-amber-200 text-amber-700 text-xs rounded-full">
                    第 {num} 集已改动
                  </span>
                ))}
              </div>
            )}
            {!!revision.duplicate_names?.length && (
              <p className="text-xs text-amber-700 mb-1">同名条目（按出现顺序配对）：{revision.duplicate_names.join('、')}</p>
            )}
            {!!revision.removed_items?.length && (
              <p className="text-xs text-red-600 mb-1">
                将删除：{revision.removed_items.map(item => `${item.name}（已有资产 ${item.asset_count ?? 0}）`).join('、')}
              </p>
            )}
            {!!revision.user_edited_items?.length && (
              <p className="text-xs text-red-600 mb-1">
                将覆盖手改描述：{revision.user_edited_items.map(item => item.name).join('、')}
              </p>
            )}
            {!!revision.stale_storyboards?.length && (
              <p className="text-xs text-red-600 mb-1">
                第 {revision.stale_storyboards.join('、')} 集分镜可能已过期，需手动重新生成
              </p>
            )}
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                onClick={() => {
                  if (revision.removed_items?.length || revision.user_edited_items?.length) {
                    setShowApplyConfirm(true);
                  } else {
                    // 未展示覆盖确认就不传 confirm_overwrites：预览后新增的手改由后端
                    // 返回待确认预览，这里只做一次不带确认的提交。
                    applyRevision(true, false);
                  }
                }}
                disabled={contentLocked}
                className={`px-4 py-2 bg-amber-600 text-white rounded-lg text-sm font-medium hover:bg-amber-700 transition-colors ${DISABLED_ACTION_CLASS}`}
              >
                应用修改
              </button>
              <button
                onClick={cancelRevision}
                disabled={contentLocked}
                className={`px-4 py-2 text-gray-600 bg-white border border-gray-200 rounded-lg text-sm font-medium hover:bg-gray-50 transition-colors ${DISABLED_ACTION_CLASS}`}
              >
                取消
              </button>
              <button
                onClick={() => setShowRevisionDialog(true)}
                disabled={contentLocked}
                className={`px-4 py-2 text-purple-600 bg-purple-50 rounded-lg text-sm font-medium hover:bg-purple-100 transition-colors ${DISABLED_ACTION_CLASS}`}
              >
                重新输入
              </button>
            </div>
          </section>
        )}

        {/* ===== 查看模式 ===== */}
        {hasContent && (
          <div className="space-y-8">

            {/* 标题 / Logline / 标签 */}
            {data.title && (
              <section className="bg-white border border-gray-200 rounded-xl p-5">
                <h3 className="mb-2 text-xl font-bold text-gray-800">
                  <span className="mr-1.5 text-sm font-semibold text-gray-400">剧本标题：</span>
                  {data.title}
                </h3>
                {data.logline && <p className="text-sm text-gray-500 mb-3">{data.logline}</p>}
                <div className="flex flex-wrap gap-1.5">
                  {data.genre?.map((g, i) => (
                    <span key={i} className="px-2.5 py-0.5 bg-violet-50 text-violet-600 text-xs rounded-full font-medium">{g}</span>
                  ))}
                  {data.mood && <span className="px-2.5 py-0.5 bg-pink-50 text-pink-600 text-xs rounded-full font-medium">{data.mood}</span>}
                  {data.overall_style && <span className="px-2.5 py-0.5 bg-cyan-50 text-cyan-600 text-xs rounded-full font-medium">{data.overall_style}</span>}
                </div>
              </section>
            )}

            {/* 剧本内容 */}
            {Array.isArray(data.episodes) ? (
          <section className="bg-gray-50 p-4 rounded-xl border border-gray-100">
            <div className="flex items-center justify-between mb-4">
              <div className="flex items-center gap-2">
                <Film className="w-5 h-5 text-purple-500" />
                <h3 className="text-sm font-bold text-gray-800">剧本内容</h3>
                <button
                  onClick={createEpisode}
                  disabled={contentLocked}
                  className={`ml-2 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-purple-600 bg-purple-50 hover:bg-purple-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                >
                  <Plus className="w-3 h-3" />
                  新建
                </button>
                <button
                  onClick={() => toggleDeleteMode('episodes')}
                  disabled={contentLocked}
                  className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors ${
                    deleteMode.episodes
                      ? 'text-red-600 bg-red-50 hover:bg-red-100'
                      : 'text-gray-500 bg-gray-100 hover:bg-gray-200'
                  } ${DISABLED_ACTION_CLASS}`}
                >
                  <Trash2 className="w-3 h-3" />
                  删除
                </button>
              </div>
            </div>
            {/* 正文变更后的下游过期提示：只提示，由用户显式点「重跑本集分镜」才会调用模型 */}
            {(staleEpisodes.length > 0 || finalVideosStale) && (
              <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50/70 p-3 space-y-1">
                {staleEpisodes.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-amber-700">第 {staleEpisodes.join('、')} 集正文已修改，该集分镜仍是旧内容。</span>
                    {staleEpisodes.map(number => (
                      <button
                        key={number}
                        type="button"
                        onClick={() => onRegenerateStoryboardEpisodes?.([number])}
                        disabled={contentLocked || !stagesReady}
                        title={`将重新调用模型生成第 ${number} 集分镜，其他集不受影响`}
                        className={`inline-flex items-center gap-1 rounded-lg border border-amber-300 bg-white px-2 py-1 text-xs font-medium text-amber-700 hover:bg-amber-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                      >
                        <RefreshCw className="w-3 h-3" />
                        重跑第 {number} 集分镜（会调用模型）
                      </button>
                    ))}
                  </div>
                )}
                {finalVideosStale && (
                  <p className="text-xs text-amber-700">最终成片可能已过期：成片文件与选择均保留，可到「后期制作」重新导出。</p>
                )}
              </div>
            )}
            <div className="space-y-6">
              {data.episodes.map((ep, i) => {
                const episodeNumber = getEpisodeNumber(ep, i);
                const isEpisodeEditing = editingEpisodeIndex === i && !scriptLocked;
                const isSavingEpisode = savingEpisodeIndex === i;
                return (
                <div key={i} className="bg-white border border-gray-200 rounded-xl overflow-hidden shadow-sm hover:shadow-md transition-shadow">
                  <div className="bg-gradient-to-r from-purple-50 to-white px-4 py-3 border-b border-purple-100 flex flex-wrap items-center justify-between gap-3">
                    {isEpisodeEditing ? (
                      <div className="flex min-w-0 flex-1 items-center gap-2">
                        <span className="font-bold text-purple-800 whitespace-nowrap">第 {episodeNumber} 集：</span>
                        <input
                          value={episodeDraft.title}
                          onChange={e => setEpisodeDraft(prev => ({ ...prev, title: e.target.value }))}
                          className="min-w-0 flex-1 rounded-lg border border-purple-100 bg-white px-3 py-1.5 text-sm font-bold text-purple-800 outline-none focus:ring-2 focus:ring-purple-200"
                        />
                      </div>
                    ) : (
                      <h4 className="font-bold text-purple-800">第 {episodeNumber} 集：{ep.act_title}</h4>
                    )}
                    {isEpisodeEditing ? (
                      <div className="flex items-center gap-2">
                        <button
                          onClick={cancelEpisodeEdit}
                          disabled={isRunning || isSavingEpisode}
                          className={`flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-gray-500 hover:bg-gray-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                        >
                          <X className="w-3.5 h-3.5" />
                          取消
                        </button>
                        <button
                          onClick={() => saveEpisodeEdit(ep, i)}
                          disabled={isRunning || isSavingEpisode || !episodeDraft.content.trim()}
                          className={`flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-white bg-purple-500 hover:bg-purple-600 transition-colors ${DISABLED_ACTION_CLASS}`}
                        >
                          <Save className="w-3.5 h-3.5" />
                          {isSavingEpisode ? '保存中' : '保存'}
                        </button>
                      </div>
                    ) : deleteMode.episodes ? (
                      <button
                        onClick={() => deleteEpisode(i)}
                        disabled={contentLocked}
                        className={`flex items-center justify-center w-8 h-8 rounded-lg text-red-600 bg-red-50 hover:bg-red-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                        title="删除分集"
                      >
                        <X className="w-4 h-4" />
                      </button>
                    ) : (
                      <div className="flex items-center gap-2">
                        <button
                          onClick={() => startEpisodeEdit(ep, i)}
                          disabled={contentLocked}
                          className={`flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-purple-600 bg-purple-50 hover:bg-purple-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                        >
                          <Edit3 className="w-3.5 h-3.5" />
                          手工修改
                        </button>
                        <button
                          onClick={() => openRevisionDialogForEpisode(episodeNumber)}
                          disabled={contentLocked}
                          className={`flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-fuchsia-600 bg-fuchsia-50 hover:bg-fuchsia-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                        >
                          <Sparkles className="w-3.5 h-3.5" />
                          剧本AI修改
                        </button>
                      </div>
                    )}
                  </div>
                  {isEpisodeEditing ? (
                    <div className="p-5">
                      <textarea
                        value={episodeDraft.content}
                        onChange={e => setEpisodeDraft(prev => ({ ...prev, content: e.target.value }))}
                        rows={12}
                        className="w-full resize-y rounded-xl border border-gray-200 bg-gray-50 p-4 text-[15px] leading-relaxed text-gray-700 outline-none focus:bg-white focus:ring-2 focus:ring-purple-200"
                      />
                    </div>
                  ) : (
                    <div className="p-5 text-gray-700 whitespace-pre-wrap leading-relaxed text-[15px]">
                      {ep.content}
                    </div>
                  )}
                </div>
                );
              })}
            </div>
          </section>
        ) : data.scenes && data.scenes.length > 0 && (
              <section>
                <div className="flex items-center gap-2 mb-3">
                  <Film className="w-4 h-4 text-purple-500" />
                  <h3 className="text-sm font-semibold text-gray-700">故事线 ({data.scenes.length} 场)</h3>
                </div>
                <div className="space-y-3">
                  {data.scenes.map((sc, i) => {
                    // 幕分隔线：当场景有 act 字段，且是第一场或与上一场不同幕时显示
                    const showActSep = sc.act != null && (i === 0 || data.scenes![i - 1].act !== sc.act);
                    const actNames: Record<number, string> = { 1: '激励事件', 2: '进入新世界', 3: '灵魂黑夜', 4: '高潮决战' };
                    return (
                      <React.Fragment key={i}>
                        {showActSep && (
                          <div className="flex items-center gap-3 pt-2">
                            <div className="flex-1 h-px bg-gradient-to-r from-purple-200 to-transparent" />
                            <span className="px-3 py-1 bg-purple-50 text-purple-600 text-xs font-semibold rounded-full whitespace-nowrap">
                              第{sc.act}幕 — {actNames[sc.act!] || ''}
                            </span>
                            <div className="flex-1 h-px bg-gradient-to-l from-purple-200 to-transparent" />
                          </div>
                        )}
                        <div className="bg-white border border-gray-200 rounded-xl p-4 hover:shadow-sm transition-shadow">
                          <div className="flex items-center gap-3 mb-2">
                            <span className="flex items-center justify-center w-7 h-7 rounded-full bg-purple-100 text-purple-700 text-xs font-bold flex-shrink-0">{sc.scene_number}</span>
                            <span className="px-2 py-0.5 bg-green-50 text-green-600 text-xs rounded-full">{sc.location}</span>
                            <div className="flex flex-wrap gap-1">
                              {(sc.characters || []).map((c, ci: number) => (
                                <span key={ci} className="px-2 py-0.5 bg-blue-50 text-blue-600 text-xs rounded-full">{c}</span>
                              ))}
                            </div>
                          </div>
                          <p className="text-sm text-gray-600 leading-relaxed pl-10">{sc.plot}</p>
                        </div>
                      </React.Fragment>
                    );
                  })}
                </div>
              </section>
            )}

            {/* ===== 剧本操作：剧本AI修改 / 剧本AI质检 ===== */}
            {reviewDisplayError && (
              <p className="mt-4 text-xs text-red-600">
                质检操作失败：{reviewDisplayError}。可打开「查看质检结果」重新勾选后重试。
              </p>
            )}
            {isImportMode && data.review_rollback && state.status !== 'running' && !revision && (
              <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800">
                <span>本次剧本AI质检已应用，可恢复为质检前的正文。</span>
                <button
                  onClick={() => onIntervene({ action: 'rollback_script_review' })}
                  disabled={contentLocked}
                  className={`rounded-lg border border-amber-300 bg-white px-3 py-1.5 font-bold text-amber-700 transition-colors hover:bg-amber-100 ${DISABLED_ACTION_CLASS}`}
                >
                  恢复上版剧本
                </button>
              </div>
            )}
            {isImportMode && !revision && (
              <div className="mt-2 flex justify-center">
                {pendingReview ? (
                  <button
                    onClick={() => setDismissedReviewKey('')}
                    disabled={contentLocked}
                    className={`flex items-center gap-2 px-6 py-2.5 bg-gradient-to-r from-sky-500 to-cyan-600 text-white rounded-full shadow-md hover:shadow-lg hover:from-sky-600 hover:to-cyan-700 transition-all font-medium text-sm ${DISABLED_ACTION_CLASS}`}
                  >
                    <ShieldCheck className="w-4 h-4" />
                    查看质检结果{reviewIssues.length ? `（${reviewIssues.length}）` : ''}
                  </button>
                ) : (
                  <button
                    onClick={startScriptReview}
                    disabled={contentLocked}
                    className={`flex items-center gap-2 px-6 py-2.5 bg-gradient-to-r from-sky-500 to-cyan-600 text-white rounded-full shadow-md hover:shadow-lg hover:from-sky-600 hover:to-cyan-700 transition-all font-medium text-sm ${DISABLED_ACTION_CLASS}`}
                  >
                    <ShieldCheck className="w-4 h-4" />
                    剧本AI质检
                  </button>
                )}
              </div>
            )}

            {/* 剧本人物与场景 */}
            {(Array.isArray(data.characters) || Array.isArray(data.settings)) && (
              <section>
                <div className="flex items-center gap-2 mb-3">
                  <Users className="w-4 h-4 text-blue-500" />
                  <h3 className="text-sm font-semibold text-gray-700">剧本人物与场景</h3>
                </div>
                <div className="space-y-6">
                  {Array.isArray(data.characters) && (
                    <div>
                      <div className="flex items-center gap-2 mb-3">
                        <Users className="w-4 h-4 text-blue-500" />
                        <h4 className="text-sm font-semibold text-gray-700">人物</h4>
                        <button
                          onClick={createCharacter}
                          disabled={contentLocked}
                          className={`ml-2 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-blue-600 bg-blue-50 hover:bg-blue-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                        >
                          <Plus className="w-3 h-3" />
                          新建
                        </button>
                        <button
                          onClick={() => toggleDeleteMode('characters')}
                          disabled={contentLocked}
                          className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors ${
                            deleteMode.characters
                              ? 'text-red-600 bg-red-50 hover:bg-red-100'
                              : 'text-gray-500 bg-gray-100 hover:bg-gray-200'
                          } ${DISABLED_ACTION_CLASS}`}
                        >
                          <Trash2 className="w-3 h-3" />
                          删除
                        </button>
                      </div>
                      <p className="-mt-1 mb-3 text-xs text-gray-400">所有的人物以及非人物主体，包括产品、logo、人物等</p>
                      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                        {data.characters.map((c, i) => {
                          const isCharacterEditing = editingCharacterIndex === i && !scriptLocked;
                          const isCharacterSaving = savingCharacterIndex === i;
                          return (
                            <div key={i} className="bg-white border border-gray-200 rounded-xl p-4 hover:shadow-sm transition-shadow">
                              <div className="flex items-start justify-between gap-2 mb-2">
                                <div className="min-w-0">
                                  {isCharacterEditing ? (
                                    <input
                                      value={characterDraft.name}
                                      onChange={e => setCharacterDraft(prev => ({ ...prev, name: e.target.value }))}
                                      className="w-full rounded-lg border border-blue-100 px-2 py-1 text-sm font-medium text-gray-800 outline-none focus:ring-2 focus:ring-blue-200"
                                    />
                                  ) : (
                                    <div className="flex flex-wrap items-center gap-2">
                                      <span className="font-medium text-gray-800">{c.name}</span>
                                      {c.species && c.species !== '人类' && c.species !== 'human' && (
                                        <span className="px-1.5 py-0.5 bg-emerald-50 text-emerald-600 text-[10px] rounded">{c.species}</span>
                                      )}
                                    </div>
                                  )}
                                </div>
                                {isCharacterEditing ? (
                                  <div className="flex flex-shrink-0 items-center gap-1">
                                    <button
                                      onClick={cancelCharacterEdit}
                                      disabled={isRunning || isCharacterSaving}
                                      className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-gray-500 hover:bg-gray-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                                    >
                                      <X className="w-3 h-3" />取消
                                    </button>
                                    <button
                                      onClick={() => saveCharacterEdit(i)}
                                      disabled={isRunning || isCharacterSaving || !characterDraft.name.trim() || !characterDraft.description.trim()}
                                      className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-white bg-blue-500 hover:bg-blue-600 transition-colors ${DISABLED_ACTION_CLASS}`}
                                    >
                                      <Save className="w-3 h-3" />{isCharacterSaving ? '保存中' : '保存'}
                                    </button>
                                  </div>
                                ) : deleteMode.characters ? (
                                  <button
                                    onClick={() => deleteCharacter(i)}
                                    disabled={contentLocked}
                                    className={`flex flex-shrink-0 items-center justify-center w-7 h-7 rounded-lg text-red-600 bg-red-50 hover:bg-red-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                                    title="删除人物"
                                  >
                                    <X className="w-3.5 h-3.5" />
                                  </button>
                                ) : (
                                  <button
                                    onClick={() => startCharacterEdit(c, i)}
                                    disabled={contentLocked}
                                    className={`flex flex-shrink-0 items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-blue-600 bg-blue-50 hover:bg-blue-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                                  >
                                    <Edit3 className="w-3 h-3" />修改
                                  </button>
                                )}
                              </div>
                              {isCharacterEditing ? (
                                <div className="space-y-2">
                                  <label className="flex flex-col gap-1 text-xs">
                                    <span className="text-gray-500 font-medium">物种/类型</span>
                                    <input
                                      value={characterDraft.species}
                                      onChange={e => setCharacterDraft(prev => ({ ...prev, species: e.target.value }))}
                                      className="rounded-lg border border-gray-200 px-2 py-1.5 text-sm text-gray-700 outline-none focus:ring-2 focus:ring-blue-200"
                                    />
                                  </label>
                                  <label className="flex flex-col gap-1 text-xs">
                                    <span className="text-gray-500 font-medium">描述</span>
                                    <textarea
                                      value={characterDraft.description}
                                      onChange={e => setCharacterDraft(prev => ({ ...prev, description: e.target.value }))}
                                      rows={3}
                                      className="resize-y rounded-lg border border-gray-200 px-2 py-1.5 text-sm text-gray-700 outline-none focus:ring-2 focus:ring-blue-200"
                                    />
                                  </label>
                                </div>
                              ) : (
                                <p className="text-sm text-gray-500 leading-relaxed mb-2">{c.description}</p>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {/* 场景 */}
                  {Array.isArray(data.settings) && (
                    <div>
                      <div className="flex items-center gap-2 mb-3">
                        <MapPin className="w-4 h-4 text-green-500" />
                        <h4 className="text-sm font-semibold text-gray-700">场景</h4>
                        <button
                          onClick={createSetting}
                          disabled={contentLocked}
                          className={`ml-2 inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-green-600 bg-green-50 hover:bg-green-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                        >
                          <Plus className="w-3 h-3" />
                          新建
                        </button>
                        <button
                          onClick={() => toggleDeleteMode('settings')}
                          disabled={contentLocked}
                          className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors ${
                            deleteMode.settings
                              ? 'text-red-600 bg-red-50 hover:bg-red-100'
                              : 'text-gray-500 bg-gray-100 hover:bg-gray-200'
                          } ${DISABLED_ACTION_CLASS}`}
                        >
                          <Trash2 className="w-3 h-3" />
                          删除
                        </button>
                      </div>
                      <p className="-mt-1 mb-3 text-xs text-gray-400">背景地点图片</p>
                      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                        {data.settings.map((s, i) => {
                          const isSettingEditing = editingSettingIndex === i && !scriptLocked;
                          const isSettingSaving = savingSettingIndex === i;
                          return (
                            <div key={i} className="bg-white border border-gray-200 rounded-xl p-4 hover:shadow-sm transition-shadow">
                              <div className="flex items-start justify-between gap-2 mb-2">
                                {isSettingEditing ? (
                                  <input
                                    value={settingDraft.name}
                                    onChange={e => setSettingDraft(prev => ({ ...prev, name: e.target.value }))}
                                    className="min-w-0 flex-1 rounded-lg border border-green-100 px-2 py-1 text-sm font-medium text-gray-800 outline-none focus:ring-2 focus:ring-green-200"
                                  />
                                ) : (
                                  <div className="font-medium text-gray-800">{s.name}</div>
                                )}
                                {isSettingEditing ? (
                                  <div className="flex flex-shrink-0 items-center gap-1">
                                    <button
                                      onClick={cancelSettingEdit}
                                      disabled={isRunning || isSettingSaving}
                                      className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-gray-500 hover:bg-gray-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                                    >
                                      <X className="w-3 h-3" />取消
                                    </button>
                                    <button
                                      onClick={() => saveSettingEdit(i)}
                                      disabled={isRunning || isSettingSaving || !settingDraft.name.trim() || !settingDraft.description.trim()}
                                      className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-white bg-green-500 hover:bg-green-600 transition-colors ${DISABLED_ACTION_CLASS}`}
                                    >
                                      <Save className="w-3 h-3" />{isSettingSaving ? '保存中' : '保存'}
                                    </button>
                                  </div>
                                ) : deleteMode.settings ? (
                                  <button
                                    onClick={() => deleteSetting(i)}
                                    disabled={contentLocked}
                                    className={`flex flex-shrink-0 items-center justify-center w-7 h-7 rounded-lg text-red-600 bg-red-50 hover:bg-red-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                                    title="删除场景"
                                  >
                                    <X className="w-3.5 h-3.5" />
                                  </button>
                                ) : (
                                  <button
                                    onClick={() => startSettingEdit(s, i)}
                                    disabled={contentLocked}
                                    className={`flex flex-shrink-0 items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-green-600 bg-green-50 hover:bg-green-100 transition-colors ${DISABLED_ACTION_CLASS}`}
                                  >
                                    <Edit3 className="w-3 h-3" />修改
                                  </button>
                                )}
                              </div>
                              {isSettingEditing ? (
                                <textarea
                                  value={settingDraft.description}
                                  onChange={e => setSettingDraft(prev => ({ ...prev, description: e.target.value }))}
                                  rows={4}
                                  className="w-full resize-y rounded-lg border border-gray-200 px-2 py-1.5 text-sm text-gray-700 outline-none focus:ring-2 focus:ring-green-200"
                                />
                              ) : (
                                <p className="text-sm text-gray-500 leading-relaxed">{s.description}</p>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              </section>
            )}
          </div>
        )}

        {/* 等待状态 */}
        {state.status === 'pending' && (
          <div className="text-center text-gray-400 text-sm py-20">等待生成...</div>
        )}
      </div>

      {!isLoglinePhase && (
        <StageActions
          status={state.status}
          onConfirm={onConfirm}
          showConfirm={showConfirm}
          reconfirm={state.reconfirm}
          onExecute={onExecute}
          onRegenerateStage={onRegenerateStage}
          allowRegenerate={!isUploadMode}
          stageId="script_generation"
          // 上传导入是整阶段原子完成；completed 不存在失败集补跑场景，失败只落在 error/stopped。
          hasPendingItems={isUploadMode ? false : hasPendingItems}
          hasNextStageStarted={hasNextStageStarted}
          isRunning={isRunning}
          confirmDisabled={!stagesReady || !castReparseReady}
          confirmDisabledReason={!stagesReady ? '阶段列表加载中，执行入口已禁用' : (castReparseReady ? '' : '人物/场景正在更新或尚未就绪，请等待完成、重试或接受旧清单')}
          executeDisabled={!stagesReady || scriptLocked}
          executeDisabledReason={!stagesReady ? '阶段列表加载中，执行入口已禁用' : (scriptLocked ? '剧本已进入角色阶段，如需修改请新建会话' : '')}
          regenerateDisabled={!stagesReady || scriptLocked}
          regenerateDisabledReason={!stagesReady ? '阶段列表加载中，执行入口已禁用' : (scriptLocked ? '剧本已进入角色阶段，如需修改请新建会话' : '')}
        />
      )}

      {/* ===== 剧本AI修改弹窗 ===== */}
      {showRevisionDialog && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 backdrop-blur-sm">
          <div className="w-[min(560px,calc(100vw-2rem))] rounded-2xl bg-white p-6 shadow-2xl">
            <h3 className="mb-1 flex items-center gap-2 border-b border-gray-100 pb-3 text-lg font-bold text-gray-800">
              <Sparkles className="h-5 w-5 text-purple-500" />
              剧本AI修改
            </h3>
            <p className="mb-3 mt-2 text-xs text-gray-400">输入修改方向，先预览再应用</p>
            <textarea
              value={revisionInstruction}
              onChange={e => setRevisionInstruction(e.target.value)}
              placeholder="例如：把第二集的冲突提前到开场，结尾更明确"
              className="h-28 w-full resize-none rounded-xl border border-gray-200 p-3 text-sm text-gray-700 focus:border-purple-400 focus:outline-none focus:ring-2 focus:ring-purple-500/20"
            />
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <select
                value={revisionScope}
                onChange={e => setRevisionScope(e.target.value as 'all' | 'episode')}
                className="rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-700 focus:border-purple-400 focus:outline-none"
              >
                <option value="all">全剧</option>
                <option value="episode">仅某一集</option>
              </select>
              {revisionScope === 'episode' && (
                <select
                  value={revisionEpisode ?? revisionEpisodes[0]?.episode_number ?? revisionEpisodes[0]?.act_number ?? ''}
                  onChange={e => setRevisionEpisode(Number(e.target.value))}
                  className="rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-700 focus:border-purple-400 focus:outline-none"
                >
                  {revisionEpisodes.map((ep, index) => {
                    const num = getEpisodeNumber(ep, index);
                    return (
                      <option key={`${num}-${index}`} value={num}>
                        第 {num} 集：{ep.act_title}
                      </option>
                    );
                  })}
                </select>
              )}
            </div>
            <div className="mt-6 flex justify-end gap-3">
              <button
                onClick={() => setShowRevisionDialog(false)}
                disabled={contentLocked}
                className={`px-5 py-2.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-700 rounded-xl text-sm font-bold ${DISABLED_ACTION_CLASS}`}
              >
                取消
              </button>
              <button
                onClick={submitRevision}
                disabled={isRunning || !revisionInstruction.trim()}
                className={`px-6 py-2.5 bg-purple-600 text-white rounded-xl text-sm font-bold transition-colors hover:bg-purple-700 ${DISABLED_ACTION_CLASS}`}
              >
                按此方向修改
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ===== 剧本AI质检结果弹窗 ===== */}
      {showReviewDialog && pendingReview && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 backdrop-blur-sm">
          <div className="flex max-h-[85vh] w-[min(760px,calc(100vw-2rem))] flex-col rounded-2xl bg-white p-6 shadow-2xl">
            <h3 className="mb-2 flex items-center gap-2 border-b border-gray-100 pb-3 text-lg font-bold text-gray-800">
              <ShieldCheck className="h-5 w-5 text-sky-500" />
              剧本AI质检结果
              <span className="ml-auto text-xs font-normal text-gray-400">默认不勾选，请选择要接受的修改；红=删除，绿=新增</span>
            </h3>
            <p className="mt-2 text-sm leading-relaxed text-gray-600">
              <span className="font-semibold text-gray-700">整体结果：</span>
              {pendingReview.summary || '（模型未返回摘要）'}
            </p>
            {reviewIssues.length === 0 ? (
              <div className="py-10 text-center text-sm text-gray-400">本次质检未发现需要修改的问题。</div>
            ) : (
              <>
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-gray-500">
                  <span>共 {reviewIssues.length} 条建议，已选 {selectedReviewIds.length} 条</span>
                  <div className="flex gap-2">
                    <button
                      onClick={selectAllReviewIssues}
                      disabled={contentLocked}
                      className={`rounded-lg bg-gray-100 px-2.5 py-1 font-medium text-gray-600 hover:bg-gray-200 ${DISABLED_ACTION_CLASS}`}
                    >
                      全选
                    </button>
                    <button
                      onClick={selectNoReviewIssues}
                      disabled={contentLocked}
                      className={`rounded-lg bg-gray-100 px-2.5 py-1 font-medium text-gray-600 hover:bg-gray-200 ${DISABLED_ACTION_CLASS}`}
                    >
                      全不选
                    </button>
                  </div>
                </div>
                <div className="mt-2 flex-1 space-y-2 overflow-y-auto pr-1">
                  {reviewIssues.map(issue => {
                    const severity = REVIEW_SEVERITY[issue.severity || 'medium'] || REVIEW_SEVERITY.medium;
                    const checked = selectedReviewIds.includes(issue.id);
                    const diff = diffText(
                      issue.action === 'insert_after' ? '' : issue.original || '',
                      issue.text || '',
                    );
                    const originalParts = issue.action === 'insert_after'
                      ? [{ type: 'same' as const, text: issue.original || '' }]
                      : diff.filter(part => part.type !== 'add');
                    const newParts = diff.filter(part => part.type !== 'remove');
                    return (
                      <div
                        key={issue.id}
                        className={`rounded-xl border p-3 transition-colors ${
                          checked ? 'border-sky-200 bg-sky-50/50' : 'border-gray-200 bg-white'
                        }`}
                      >
                        <label className="flex cursor-pointer items-start gap-2">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleReviewIssue(issue.id)}
                            disabled={contentLocked}
                            className="mt-1 h-4 w-4 rounded border-gray-300 text-sky-500 focus:ring-sky-400 disabled:opacity-50"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5 text-xs">
                              <span className={`rounded px-1.5 py-0.5 ${severity.className}`}>{severity.label}</span>
                              <span className="text-gray-500">第 {issue.episode_number} 集 · 第 {issue.line} 行</span>
                              <span className="rounded bg-gray-100 px-1.5 py-0.5 text-gray-500">
                                {REVIEW_TYPE_LABEL[issue.type || 'content'] || '内容'}
                              </span>
                              <span className="rounded bg-sky-100 px-1.5 py-0.5 text-sky-700">
                                {REVIEW_ACTION_LABEL[issue.action] || '改写'}
                              </span>
                            </div>
                            <div className="mt-2 space-y-1 text-xs">
                              <p className="whitespace-pre-wrap rounded bg-gray-50 px-2 py-1 text-gray-600">
                                <span className="font-semibold text-gray-500">剧本原文：</span>
                                {originalParts.map((part, idx) => (
                                  <span
                                    key={`${issue.id}-old-${idx}`}
                                    className={part.type === 'remove' ? 'rounded bg-red-100 text-red-700' : undefined}
                                  >
                                    {part.text}
                                  </span>
                                ))}
                              </p>
                              <p className="whitespace-pre-wrap rounded bg-emerald-50 px-2 py-1 text-emerald-700">
                                <span className="font-semibold text-emerald-800">修改后：</span>
                                {issue.action === 'delete'
                                  ? '删除此行'
                                  : newParts.map((part, idx) => (
                                    <span
                                      key={`${issue.id}-new-${idx}`}
                                      className={part.type === 'add' ? 'rounded bg-emerald-200/70 text-emerald-900' : undefined}
                                    >
                                      {part.text}
                                    </span>
                                  ))}
                              </p>
                              <p className="whitespace-pre-wrap rounded bg-gray-50 px-2 py-1 text-gray-600">
                                <span className="font-semibold text-gray-500">修改原因：</span>
                                {issue.problem || '（模型未返回原因）'}
                              </p>
                            </div>
                          </div>
                        </label>
                      </div>
                    );
                  })}
                </div>
              </>
            )}
            <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 pt-4">
              <button
                onClick={dismissReviewDialog}
                disabled={contentLocked}
                className={`px-5 py-2.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-700 rounded-xl text-sm font-bold ${DISABLED_ACTION_CLASS}`}
              >
                忽略质检
              </button>
              <div className="flex flex-wrap gap-2">
                {reviewIssues.length > 0 && (
                  <button
                    onClick={applySelectedReview}
                    disabled={isRunning || !selectedReviewIds.length}
                    className={`rounded-xl bg-sky-600 px-6 py-2.5 text-sm font-bold text-white transition-colors hover:bg-sky-700 ${DISABLED_ACTION_CLASS}`}
                  >
                    {isRunning ? '正在应用...' : `应用所选修改（${selectedReviewIds.length}）`}
                  </button>
                )}
              </div>
            </div>
            {reviewDisplayError && (
              <div className="mt-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-600">
                操作失败：{reviewDisplayError}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ===== 应用修订确认弹窗 ===== */}
      {showApplyConfirm && revision && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 backdrop-blur-sm shadow-2xl">
          <div className="bg-white rounded-2xl w-[min(560px,calc(100vw-2rem))] p-6 shadow-2xl">
            <h3 className="text-lg font-bold text-gray-800 mb-4 border-b border-gray-100 pb-3">确认应用修改</h3>
            <div className="space-y-2 text-sm text-gray-600">
              {!!revision.removed_items?.length && (
                <p className="text-red-600">
                  将删除 {revision.removed_items.length} 个条目：
                  {revision.removed_items.map(item => `${item.name}（资产 ${item.asset_count ?? 0}）`).join('、')}
                </p>
              )}
              {!!revision.user_edited_items?.length && (
                <p className="text-red-600">
                  将覆盖 {revision.user_edited_items.length} 个手改描述：
                  {revision.user_edited_items.map(item => item.name).join('、')}
                </p>
              )}
              <p className="text-xs text-gray-400">已生成的图片/视频文件不会被删除，只移除产物中的引用。</p>
            </div>
            <div className="mt-6 flex justify-end gap-3">
              <button
                onClick={() => setShowApplyConfirm(false)}
                className="px-5 py-2.5 text-gray-500 hover:text-gray-700 hover:bg-gray-100 rounded-xl text-sm font-bold transition-colors"
              >
                返回
              </button>
              <button
                onClick={() => applyRevision(true, true)}
                className="px-6 py-2.5 bg-amber-600 text-white rounded-xl text-sm font-bold hover:bg-amber-700 transition-colors shadow-md"
              >
                确认应用
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
