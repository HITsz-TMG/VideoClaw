'use client';

import React from 'react';
import { Clock, Clapperboard, Download, Film, RefreshCw } from 'lucide-react';
import type { StageViewProps } from './types';
import { assetUrl } from './utils';
import StageProgress from './StageProgress';
import StageActions from './StageActions';

/* ─── 本地结构类型（后端动态 JSON，按消费字段声明） ─── */
interface FinalVideoItem {
  name?: string;
  path?: string;
  episode?: number;
}
interface PostProductionArtifact {
  final_videos?: FinalVideoItem[];
  final_video?: string;
}
interface EpisodeTitleItem {
  episode_number?: number;
  episode?: number;
  act_title?: string;
  title?: string;
}
interface ClipStatItem {
  episode?: number | string;
  id?: string;
  selected?: string | boolean;
  duration?: number | string;
}

export default function PostProductionStage({ state, onConfirm, onIntervene, onExecute, onRegenerateStage, isRunning, hasPendingItems, hasNextStageStarted, artifacts, scriptArtifact, stagesReady = true }: StageViewProps) {
  // 提取最终视频列表
  const artifact = state.artifact as PostProductionArtifact | undefined;
  const finalVideos: FinalVideoItem[] = artifact?.final_videos || [];

  // 兼容旧格式及其变形
  const legacyVideo = artifact?.final_video;

  // 从剧本或分镜数据中提取剧集名称映射
  const episodeTitleMap = React.useMemo(() => {
    // 优先从 scriptArtifact 获取
    const episodes: EpisodeTitleItem[] =
      (scriptArtifact as { episodes?: EpisodeTitleItem[] } | undefined)?.episodes ||
      (artifacts?.storyboard as { episodes?: EpisodeTitleItem[] } | undefined)?.episodes ||
      (artifacts?.script as { episodes?: EpisodeTitleItem[] } | undefined)?.episodes ||
      [];
    const map: Record<number, string> = {};
    episodes.forEach(ep => {
      const epNum = ep.episode_number || ep.episode;
      if (epNum) {
        map[Number(epNum)] = ep.act_title || ep.title || '';
      }
    });
    return map;
  }, [artifacts, scriptArtifact]);

  const selectedClipStatsMap = React.useMemo(() => {
    const clips: ClipStatItem[] = (artifacts?.video_generation as { clips?: ClipStatItem[] } | undefined)?.clips || [];
    const map: Record<number, { count: number; duration: number }> = {};
    const parseEpisode = (clip: ClipStatItem): number => {
      if (clip?.episode) return Number(clip.episode);
      const id = String(clip?.id || '');
      const match = id.match(/(?:seg_|shot_)?(\d{1,3})_\d{1,3}/);
      return match ? Number(match[1]) : 1;
    };

    clips.forEach(clip => {
      if (!clip?.selected) return;
      const epNum = parseEpisode(clip);
      if (!map[epNum]) map[epNum] = { count: 0, duration: 0 };
      map[epNum].count += 1;
      map[epNum].duration += Number(clip.duration) || 0;
    });
    return map;
  }, [artifacts]);
  
  // 确保能拿到展示数据
  const videosToDisplay = React.useMemo(() => {
    if (finalVideos && finalVideos.length > 0) return finalVideos;
    if (legacyVideo) return [{ name: '最终成片', path: legacyVideo, episode: 1 }];
    return [];
  }, [finalVideos, legacyVideo]);

  return (
    <div className="flex flex-col h-full">
      <div className="flex-1 min-w-0 overflow-y-auto p-4 sm:p-6">
        <h2 className="text-lg font-semibold text-gray-800 mb-1">后期剪辑</h2>
        <p className="text-sm text-gray-500 mb-6">按剧集拼接视频，生成各集独立成片</p>

        {/* 运行中 */}
        {state.status === 'running' && (
          <StageProgress message={state.progressMessage} fallback="正在合成视频..." progress={state.progress} color="cyan" />
        )}

        {state.error && (
          <div className="text-sm text-red-600 bg-red-50 border border-red-200 p-4 rounded-xl mb-4">{state.error}</div>
        )}

        {/* 最终视频列表 */}
        {videosToDisplay.length > 0 && (
          <div className="space-y-10 pb-10">
            {videosToDisplay.map((video, idx) => {
              const epNum = video.episode || (idx + 1);
              const scriptTitle = episodeTitleMap[epNum];
              const epTitle = scriptTitle ? `第 ${epNum} 集：${scriptTitle}` : (video.name || `第 ${epNum} 集`);
              const stats = selectedClipStatsMap[epNum] || { count: 0, duration: 0 };
              
              return (
                <div key={idx} className="space-y-4">
                  {/* 剧集分割行 - 完全同步 S4/S5 格式 */}
                  <div className="flex flex-wrap items-center justify-between gap-3 py-2 px-1 border-b border-gray-100">
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="w-1.5 h-6 bg-cyan-500 rounded-full" />
                      <h3 className="min-w-0 text-base font-bold text-gray-800">{epTitle}</h3>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex items-center gap-1 text-[11px] text-cyan-600 font-medium bg-cyan-50 px-2.5 py-1 rounded-full border border-cyan-100 italic">
                        <Clapperboard className="w-3 h-3" />
                        选中 {stats.count} 个分镜
                      </span>
                      <span className="inline-flex items-center gap-1 text-[11px] text-cyan-600 font-medium bg-cyan-50 px-2.5 py-1 rounded-full border border-cyan-100 italic">
                        <Clock className="w-3 h-3" />
                        总计 {stats.duration}s
                      </span>
                    </div>
                  </div>
                  
                  <div className="bg-black rounded-xl overflow-hidden shadow-lg border border-gray-800">
                    <video 
                      src={assetUrl(video.path || '')}
                      controls 
                      className="w-full max-h-[60vh] object-contain" 
                    />
                  </div>
                  
                  <div className="flex items-center justify-between gap-3">
                    <button
                      onClick={() => onIntervene({ regenerate_episodes: [epNum] })}
                      disabled={isRunning || !stagesReady}
                      className="flex items-center gap-2 px-4 py-2 bg-cyan-50 border border-cyan-200 text-cyan-700 rounded-lg text-xs font-medium hover:bg-cyan-100 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <RefreshCw className="w-3.5 h-3.5" />
                      重新生成本集
                    </button>
                    <a
                      href={assetUrl(video.path || '')}
                      download={`${epTitle}.mp4`}
                      className="flex items-center gap-2 px-4 py-2 bg-gray-800 text-white rounded-lg text-xs font-medium hover:bg-black transition-colors"
                    >
                      <Download className="w-3.5 h-3.5" />
                      下载本集
                    </a>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {state.status === 'completed' && videosToDisplay.length === 0 && (
          <div className="flex flex-col items-center justify-center py-20 text-gray-400">
            <Film className="w-12 h-12 mb-3" />
            <div className="text-sm">视频合成完成</div>
          </div>
        )}

        {state.status === 'pending' && (
          <div className="text-center text-gray-400 text-sm py-20">等待上一阶段完成...</div>
        )}
      </div>

      <StageActions
        status={state.status}
        onConfirm={onConfirm}
        showConfirm={false}
        onExecute={onExecute}
        onRegenerateStage={onRegenerateStage}
        stageId="post_production"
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
