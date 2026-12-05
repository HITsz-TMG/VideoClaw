'use client';

import React, { useEffect, useState } from 'react';
import { AlertTriangle, Loader2, Pause, Play, RefreshCw, Save, Trash2 } from 'lucide-react';
import { apiFetch } from '@/lib/identityGuard';
import { fetchVideoProfiles, type VideoProfilesPayload } from '@/lib/videoPools';
import { buildQuarantineReleaseRequest } from '@/lib/videoPoolDiagnostics.mjs';

/** 管理员视频资源池：YAML 原文编辑 + expected_revision 保存 + 排空/停用动作。 */

type DiagnosticSlot = {
  resource_key?: string;
  attempt_id?: string;
  quarantine_reason?: string;
  job_id?: string;
  instance_id?: string;
  submission_state?: string;
  remote_job_id?: string | null;
  owner?: string;
  profile_id?: string;
  job_state?: string;
  age_ms?: number | null;
};

type Diagnostics = {
  quarantined?: DiagnosticSlot[];
  active_slots?: DiagnosticSlot[];
  deleting_sources?: unknown[];
  inflight?: number;
};

export default function VideoPoolSection({ isAdmin }: { isAdmin: boolean }) {
  const [payload, setPayload] = useState<VideoProfilesPayload | null>(null);
  const [revision, setRevision] = useState('');
  const [draft, setDraft] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);

  const load = async (showLoading = true) => {
    if (showLoading) setLoading(true);
    try {
      const profiles = await fetchVideoProfiles();
      setPayload(profiles);
      if (!isAdmin) {
        setRevision(profiles.config_revision || '');
        setDraft('');
        return;
      }
      const raw = await apiFetch('/api/video/profiles/raw');
      if (!raw.ok) throw new Error('读取池文件失败（需要管理员权限）');
      const data = await raw.json();
      setRevision(data.revision || profiles.config_revision || '');
      setDraft(JSON.stringify(data.values || {}, null, 2));
      const diag = await apiFetch('/api/video/resources/diagnostics');
      if (diag.ok) setDiagnostics(await diag.json());
    } catch (e: unknown) {
      setError((e as Error)?.message || '读取资源池失败');
    } finally {
      if (showLoading) setLoading(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    const initialize = async () => {
      try {
        const profiles = await fetchVideoProfiles();
        if (cancelled) return;
        setPayload(profiles);
        if (!isAdmin) {
          setRevision(profiles.config_revision || '');
          setDraft('');
          return;
        }
        const raw = await apiFetch('/api/video/profiles/raw');
        if (!raw.ok) throw new Error('读取池文件失败（需要管理员权限）');
        const data = await raw.json();
        if (cancelled) return;
        setRevision(data.revision || profiles.config_revision || '');
        setDraft(JSON.stringify(data.values || {}, null, 2));
        const diag = await apiFetch('/api/video/resources/diagnostics');
        if (!cancelled && diag.ok) setDiagnostics(await diag.json());
      } catch (e) {
        if (!cancelled) setError((e as Error)?.message || '读取资源池失败');
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void initialize();
    return () => { cancelled = true; };
  }, []);

  const save = async (override?: unknown) => {
    setBusy('save');
    setError('');
    setMessage('');
    try {
      const values = override === undefined ? JSON.parse(draft) : override as Record<string, unknown>;
      const resp = await apiFetch('/api/video/profiles', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ values, expected_revision: revision }),
      });
      if (!resp.ok) {
        const detail = await resp.json().catch(() => ({}));
        throw new Error(detail.detail?.reason || detail.detail || '保存资源池失败');
      }
      const saved = await resp.json().catch(() => ({}));
      setMessage(saved.stopped_queued && Object.keys(saved.stopped_queued).length
        ? `资源池已保存；未派发作业已按下线收口：${JSON.stringify(saved.stopped_queued)}`
        : '资源池已保存并热加载');
      await load();
    } catch (e: unknown) {
      setError((e as Error)?.message || '保存资源池失败');
    } finally {
      setBusy('');
    }
  };

  const action = async (path: string, body?: unknown) => {
    setBusy(path);
    setError('');
    try {
      const resp = await apiFetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
      });
      if (!resp.ok) {
        const detail = await resp.json().catch(() => ({}));
        const reason = typeof detail?.detail === 'object' ? detail.detail?.reason : detail?.detail;
        throw new Error(reason || '操作失败');
      }
      const result = await resp.json().catch(() => ({}));
      setMessage('操作已生效');
      await load();
      return result;
    } catch (e: unknown) {
      setError((e as Error)?.message || '操作失败');
    } finally {
      setBusy('');
    }
  };

  const releaseSlot = async (item: DiagnosticSlot) => {
    if (!item.resource_key) return;
    if (item.remote_job_id) {
      setError('该槽仍有远端 job id，必须先确认远端终态，不能直接释放');
      return;
    }
    const request = buildQuarantineReleaseRequest(item);
    if (!request) {
      setError('该槽仍绑定 attempt，但诊断缺少 submission_state，请刷新后重试');
      return;
    }
    const stateLabel = request.expected_submission_state || '未绑定 attempt';
    if (!window.confirm(`释放隔离槽 ${item.resource_key}？当前状态 ${stateLabel}，请确认远端没有对应任务后再继续。`)) return;
    await action('/api/video/resources/quarantine/release', request);
  };

  const releaseSafeSlots = async () => {
    if (!window.confirm('只释放 prepared（确定尚未提交）的隔离槽？unknown/submitting 会跳过，带 remote_job_id 的槽也跳过。')) return;
    setBusy('release-safe');
    setError('');
    try {
      const resp = await apiFetch('/api/video/resources/quarantine/release-safe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirmed: true, reason: '管理员批量释放 prepared 隔离槽' }),
      });
      if (!resp.ok) {
        const detail = await resp.json().catch(() => ({}));
        throw new Error(detail?.detail?.reason || detail?.detail || '批量释放失败');
      }
      const data = await resp.json();
      setMessage(`已释放 ${data.released?.length || 0} 个，跳过 ${data.skipped?.length || 0} 个`);
      await load();
    } catch (e: unknown) {
      setError((e as Error)?.message || '批量释放失败');
    } finally {
      setBusy('');
    }
  };

  return (
    <section className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-gray-800">视频自动调度 / 资源池</h2>
          <p className="mt-1 text-xs text-gray-500">
            {payload?.profiles_file || '运行时 YAML'} · 配置来源：.env 的 VC_VIDEO_PROFILES_FILE（只读）
          </p>
        </div>
        <button onClick={() => void load()} disabled={loading} className="inline-flex items-center gap-1 rounded-lg bg-gray-100 px-2.5 py-1.5 text-xs text-gray-600">
          <RefreshCw className="h-3.5 w-3.5" />刷新
        </button>
      </div>

      {!isAdmin && (
        <p className="mb-3 flex items-center gap-1 text-xs text-amber-600">
          <AlertTriangle className="h-3.5 w-3.5" />当前账号只读，池保存与调度动作仅管理员可用。
        </p>
      )}
      {loading ? (
        <p className="flex items-center gap-2 text-xs text-gray-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />正在读取资源池</p>
      ) : (
        <div className="space-y-3">
          <div className="grid gap-2 md:grid-cols-2">
            {(payload?.profiles || []).map(profile => (
              <div key={profile.id} className="rounded-xl border border-gray-100 bg-gray-50/70 p-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-gray-700">{profile.name || profile.id}</span>
                  <span className={profile.state === 'ready' ? 'text-green-600' : profile.state === 'busy' ? 'text-amber-600' : 'text-gray-400'}>{profile.state}</span>
                </div>
                <p className="mt-1 text-[11px] text-gray-400">{profile.instances.join(', ') || '无实例'} · {profile.contracts.join('/') || '无契约'}</p>
                <div className="mt-1 text-[10px] text-gray-400">观测：{profile.observation?.state || 'unknown'}{profile.observation?.stale ? '（过期）' : ''} · 排队 {profile.queued_jobs || 0} / 在途 {profile.inflight_jobs || 0}</div>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {profile.instances.map(instanceId => {
                    const exclusive = profile.access_modes?.[instanceId] === 'exclusive';
                    return (
                      <div key={instanceId} className="flex flex-wrap gap-1">
                        <button
                          disabled={!isAdmin || !!busy}
                          onClick={() => {
                            if (!window.confirm(`对 ${instanceId} 执行服务端只读资格检查？`)) return;
                            const exclusiveDeclaration = exclusive && window.confirm(`确认 ${instanceId} 为独占实例，调度器可独占其资源？`);
                            void action(`/api/video/instances/${instanceId}/qualify`, {
                              expected_revision: revision,
                              exclusive_declaration: exclusiveDeclaration,
                              generate_test: false,
                            }).then(result => {
                              if (result?.evidence) {
                                const resumed = result.dispatch_resumed ? '；已自动恢复视频调度' : '';
                                setMessage(`资格已登记：${result.evidence.check_id}；未验证项 ${(result.evidence.unverified || []).join(', ') || '无'}${resumed}`);
                              }
                            });
                          }}
                          className="rounded bg-white px-2 py-1 text-[10px] text-gray-600"
                        >
                          资格检查 · {instanceId}
                        </button>
                        {payload?.draining_instances?.includes(instanceId) ? (
                          <button disabled={!isAdmin || !!busy} onClick={() => void action(`/api/video/instances/${instanceId}/undrain`)} className="rounded bg-white px-2 py-1 text-[10px] text-gray-600">恢复实例</button>
                        ) : (
                          <button
                            disabled={!isAdmin || !!busy}
                            onClick={() => {
                              const affected = (payload?.profiles || []).filter(item => item.instances.includes(instanceId));
                              const queued = affected.reduce((sum, item) => sum + (item.queued_jobs || 0), 0);
                              const inflight = affected.reduce((sum, item) => sum + (item.inflight_jobs || 0), 0);
                              if (!window.confirm(`排空实例 ${instanceId}？影响 ${affected.length} 个池，当前排队 ${queued}，在途 ${inflight}；保留队列和原期限，在途作业继续核对。`)) return;
                              void action(`/api/video/instances/${instanceId}/drain`);
                            }}
                            className="rounded bg-white px-2 py-1 text-[10px] text-gray-600"
                          >维护实例</button>
                        )}
                      </div>
                    );
                  })}
                  {payload?.draining_profiles?.includes(profile.id) ? (
                    <button disabled={!isAdmin || !!busy} onClick={() => void action(`/api/video/profiles/${profile.id}/undrain`)} className="inline-flex items-center gap-1 rounded bg-white px-2 py-1 text-[11px] text-gray-600">恢复池</button>
                  ) : (
                    <button
                      disabled={!isAdmin || !!busy}
                      onClick={() => {
                        if (!window.confirm(`临时排空池 ${profile.id}？当前排队 ${profile.queued_jobs || 0}，在途 ${profile.inflight_jobs || 0}；队列与期限保留。`)) return;
                        void action(`/api/video/profiles/${profile.id}/drain`);
                      }}
                      className="inline-flex items-center gap-1 rounded bg-white px-2 py-1 text-[11px] text-gray-600"
                    ><Pause className="h-3 w-3" />排空池</button>
                  )}
                  <button
                    disabled={!isAdmin || !!busy}
                    onClick={() => {
                      const values = JSON.parse(draft || '{}');
                      const target = (values.video_profiles || []).find((item: { id?: string }) => item.id === profile.id);
                      if (!target) return;
                      if (!window.confirm(`${profile.enabled ? '下线' : '启用'}池 ${profile.id}？下线会立即结束未派发作业，当前排队 ${profile.queued_jobs || 0}，在途 ${profile.inflight_jobs || 0} 保持原槽。`)) return;
                      target.enabled = !profile.enabled;
                      setDraft(JSON.stringify(values, null, 2));
                      void save(values);
                    }}
                    className="rounded bg-red-50 px-2 py-1 text-[10px] text-red-600 disabled:opacity-50"
                  >{profile.enabled ? '下线池' : '启用池'}</button>
                </div>
              </div>
            ))}
          </div>
          {diagnostics && (
            <div className="rounded-xl border border-amber-100 bg-amber-50/40 p-3 text-[11px] text-gray-600">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <span>
                  诊断：活动槽 {diagnostics.active_slots?.length || 0} · 隔离槽 {diagnostics.quarantined?.length || 0} · 在途 {diagnostics.inflight || 0} · 删除中来源 {diagnostics.deleting_sources?.length || 0}
                </span>
                {isAdmin && (diagnostics.quarantined || []).some(item => !item.remote_job_id && item.submission_state === 'prepared') && (
                  <button
                    type="button"
                    disabled={!!busy}
                    onClick={() => void releaseSafeSlots()}
                    className="inline-flex items-center gap-1 rounded bg-white px-2 py-1 text-[10px] text-amber-700 disabled:opacity-50"
                  >
                    <Trash2 className="h-3 w-3" />释放 prepared 隔离槽
                  </button>
                )}
              </div>
              {(diagnostics.quarantined || []).length > 0 && (
                <div className="space-y-1">
                  {(diagnostics.quarantined || []).map(item => (
                    <div key={`${item.resource_key}-${item.attempt_id}`} className="flex flex-wrap items-center gap-2 rounded bg-white/80 px-2 py-1">
                      <span className="font-mono">{item.resource_key}</span>
                      <span>{item.instance_id || '-'}</span>
                      <span>job={item.job_id || '-'}</span>
                      <span>state={item.submission_state || item.job_state || '-'}</span>
                      <span>remote={item.remote_job_id || '无'}</span>
                      {isAdmin && !item.remote_job_id && (
                        <button
                          type="button"
                          disabled={!!busy}
                          onClick={() => void releaseSlot(item)}
                          className="ml-auto rounded bg-amber-100 px-2 py-0.5 text-[10px] text-amber-800 disabled:opacity-50"
                        >
                          释放
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button disabled={!isAdmin || !!busy} onClick={() => void action('/api/video/dispatch/stop')} className="inline-flex items-center gap-1 rounded-lg bg-amber-50 px-3 py-1.5 text-xs text-amber-700"><Pause className="h-3.5 w-3.5" />停用新派发</button>
            <button disabled={!isAdmin || !!busy} onClick={() => void action('/api/video/dispatch/resume')} className="inline-flex items-center gap-1 rounded-lg bg-green-50 px-3 py-1.5 text-xs text-green-700"><Play className="h-3.5 w-3.5" />恢复派发</button>
            <button disabled={!isAdmin || !!busy} onClick={() => void action('/api/video/resources/deleting/reconcile')} className="rounded-lg bg-gray-100 px-3 py-1.5 text-xs text-gray-600">删除中恢复</button>
          </div>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-gray-400">运行时 YAML（JSON 编辑；保存需 expected_revision={revision}）</span>
            <textarea
              value={draft}
              onChange={e => setDraft(e.target.value)}
              disabled={!isAdmin}
              className="min-h-[220px] w-full rounded-xl border border-gray-200 bg-gray-50 p-3 font-mono text-[11px] text-gray-700 outline-none"
            />
          </label>
          <button
            onClick={() => void save()}
            disabled={!isAdmin || busy === 'save'}
            className="inline-flex items-center gap-1 rounded-xl bg-blue-500 px-4 py-2 text-xs font-medium text-white disabled:bg-gray-200"
          >
            {busy === 'save' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}保存资源池
          </button>
          {message && <p className="text-xs text-green-600">{message}</p>}
          {error && <p className="text-xs text-red-600">{error}</p>}
        </div>
      )}
    </section>
  );
}
