'use client';

import { useEffect, useState } from 'react';
import { CheckCircle, Loader2, Save, Settings, XCircle } from 'lucide-react';
import BrandHeader from '@/components/BrandHeader';
import { apiFetch, useIdentity } from '@/lib/identityGuard';
import { fetchModelGroupsByType, fetchVideoModelGroupsByAbility, describeSlotIssue, mergeProviderGroups } from '@/lib/modelRegistry';
import {
  CustomModelsSection,
  CustomProvidersSection,
  type EnvOverrides,
} from '@/components/settings/CustomModelsSection';
import VideoPoolSection from '@/components/settings/VideoPoolSection';
import { resetEnabledStagesCache } from '@/components/TopBar';
import {
  VIDEO_RATIOS,
  VIDEO_RESOLUTIONS,
  VIDEO_GENERATION_MODES,
  STYLES,
  type ProviderGroup,
} from '@/config/models';

type ConfigTree = Record<string, unknown>;

type Field = {
  path: string;
  label: string;
  type?: 'text' | 'number' | 'boolean' | 'password' | 'select';
  options?: Array<{ id: string; label: string; disabled?: boolean }> | ProviderGroup[];
};

type ModelSelectKey = 'llm' | 'vlm' | 'image_it2i' | 'image_t2i' | 'video_first_frame' | 'video_start_end' | 'video_reference';

const EMPTY_MODEL_SELECTS: Record<ModelSelectKey, ProviderGroup[]> = {
  llm: [],
  vlm: [],
  image_it2i: [],
  image_t2i: [],
  video_first_frame: [],
  video_start_end: [],
  video_reference: [],
};

const EMPTY_ENV_OVERRIDES: EnvOverrides = { fields: [], providers: [], models: [] };

// 说明：API Server / Common 与内置供应商（OpenAI/Gemini/DashScope/ARK/Kling 等）
// 的密钥配置已不再在设置页展示，统一通过 .env 或 config.yaml 配置（见项目 .env.example）。
// 模型接入统一通过下方「自定义供应商 / 自定义模型」管理区完成（如 local_llm、local_vlm、
// local_image_t2i、local_image_it2i 等）。
const GROUPS: Array<{ title: string; description: string; fields: Field[] }> = [
  {
    title: 'Default Models',
    description: '主流程和 Pipeline 使用的默认模型；每个下拉列出的都是全部可用模型（不做类型限制，可交叉选择，如 vlm 模型放入 llm 槽位）。',
    fields: [
      { path: 'models.llm', label: 'llm 文本模型', type: 'select', options: [] },
      { path: 'models.vlm', label: 'vlm 视觉语言模型', type: 'select', options: [] },
      { path: 'models.image_it2i', label: 'image_it2i 图生图模型', type: 'select', options: [] },
      { path: 'models.image_t2i', label: 'image_t2i 文生图模型', type: 'select', options: [] },
      { path: 'models.video_first_frame', label: 'video_first_frame 首帧生视频模型', type: 'select', options: [] },
      { path: 'models.video_start_end', label: 'video_start_end 首尾帧生视频模型', type: 'select', options: [] },
      { path: 'models.video_reference', label: 'video_reference 参考图生视频模型', type: 'select', options: [] },
    ],
  },
  {
    title: '视频生成配置',
    description: '只对主流程生效：选择视频生成方式、风格、画幅比例和视频分辨率。',
    fields: [
      { path: 'generation.video_generation_mode', label: 'video_generation_mode 视频生成方式', type: 'select', options: VIDEO_GENERATION_MODES },
      { path: 'generation.style', label: 'style 风格', type: 'select', options: STYLES },
      { path: 'generation.video_ratio', label: 'video_ratio 视频长宽比', type: 'select', options: VIDEO_RATIOS },
      { path: 'generation.video_resolution', label: 'video_resolution 视频分辨率', type: 'select', options: VIDEO_RESOLUTIONS },
      { path: 'generation.video_duration', label: 'video_duration 默认时长/秒（留空跟随分镜，实际按模型能力夹取）', type: 'text' },
      { path: 'generation.video_fps', label: 'video_fps 帧率（留空使用服务端默认，需模型声明 fps 能力）', type: 'text' },
      {
        path: 'generation.video_dispatch_mode',
        label: 'video_dispatch_mode 视频调度方式',
        type: 'select',
        options: [
          { id: 'auto', label: '自动调度（按资源池排队）' },
          { id: 'manual', label: '手动指定视频模型' },
        ],
      },
      { path: 'generation.video_profile_id', label: 'video_profile_id 默认资源池 ID（留空使用后端推荐）', type: 'text' },
      { path: 'generation.enable_concurrency', label: 'enable_concurrency 并发生成', type: 'boolean' },
    ],
  },
  {
    title: '提示词改写',
    description:
      '主流程「提示词改写」阶段（原生实现：知识资产内嵌，本地 LLM 调用）。默认开启，位于参考图与视频生成之间；显式 enable=false 时该阶段不出现在流程与导航中。grounding_enable 独立控制 VLM 参考图看图（关闭后退化为纯文本输入，模式不变；未配置可用 VLM 或看图失败时同样条目级降级，阶段完成日志汇总降级数）。',
    fields: [
      { path: 'h3_rewrite.enable', label: 'enable 启用提示词改写阶段', type: 'boolean' },
      { path: 'h3_rewrite.grounding_enable', label: 'grounding_enable VLM 参考图看图（独立开关）', type: 'boolean' },
      { path: 'h3_rewrite.llm_model', label: 'llm_model 改写用模型（留空回退会话 llm）', type: 'text' },
      { path: 'h3_rewrite.vlm_model', label: 'vlm_model 看图用 VLM 模型（留空回退会话 vlm）', type: 'text' },
      { path: 'h3_rewrite.temperature', label: 'temperature 采样温度（当前未生效，预留）', type: 'text' },
    ],
  },
  {
    title: '参考图生成',
    description:
      '控制主流程「参考图生成」阶段。默认开启；禁用后该阶段不注入流程，仅支持参考图生视频模式（reference），所有非 reference 会话（包括存量会话）会被阻断。禁用是全局操作，请确认影响后保存。',
    fields: [
      { path: 'reference_generation.enable', label: 'enable 启用参考图生成阶段', type: 'boolean' },
    ],
  },
];

function getValue(config: ConfigTree, path: string): unknown {
  let current: unknown = config;
  for (const key of path.split('.')) {
    if (current === null || current === undefined) return undefined;
    current = (current as Record<string, unknown>)[key];
  }
  return current;
}

function setValue(config: ConfigTree, path: string, value: unknown): ConfigTree {
  const next = structuredClone(config || {}) as ConfigTree;
  const parts = path.split('.');
  let current = next;
  for (const part of parts.slice(0, -1)) {
    const existing = current[part];
    if (!existing || typeof existing !== 'object') {
      current[part] = {};
    }
    current = current[part] as ConfigTree;
  }
  current[parts[parts.length - 1]] = value;
  return next;
}

function formatConfigPath(path: string) {
  if (!path) return 'backend/config.yaml';
  const normalized = path.replace(/\\/g, '/');
  const marker = '/video-claw/video-claw/';
  const markerIndex = normalized.lastIndexOf(marker);
  if (markerIndex >= 0) return normalized.slice(markerIndex + marker.length);
  const backendIndex = normalized.lastIndexOf('/backend/config.yaml');
  if (backendIndex >= 0) return normalized.slice(backendIndex + 1);
  return normalized;
}

function maskSecret(value: unknown) {
  const text = String(value ?? '');
  if (!text) return '';
  if (text.length <= 10) return '*'.repeat(text.length);
  return `${text.slice(0, 5)}${'*'.repeat(Math.min(12, text.length - 10))}${text.slice(-5)}`;
}

function isProviderOptions(options: Field['options']): options is ProviderGroup[] {
  return Array.isArray(options) && options.some(option => 'models' in option);
}

/** 当前值不在可选列表时（如条目被改名/删除）注入「未注册」占位，避免下拉静默空白。 */
function withMissingPlaceholder(options: ProviderGroup[], value: unknown): ProviderGroup[] {
  const id = String(value ?? '');
  if (!id) return options;
  const exists = options.some(group => group.models.some(model => model.id === id));
  if (exists) return options;
  return [
    { provider: '__missing__', label: '未注册', models: [{ id, label: `${id}（未注册）` }] },
    ...options,
  ];
}

export default function SettingsPage() {
  const [config, setConfig] = useState<ConfigTree>({});
  const [path, setPath] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [secretDrafts, setSecretDrafts] = useState<Record<string, string>>({});
  const [modelSelects, setModelSelects] = useState<Record<ModelSelectKey, ProviderGroup[]>>(EMPTY_MODEL_SELECTS);
  // 本槽位在首页/运行时会使用的过滤列表（用于计算非阻塞警告），与合并后的 modelSelects 不同
  const [slotLists, setSlotLists] = useState<Record<ModelSelectKey, ProviderGroup[]>>(EMPTY_MODEL_SELECTS);
  // 非阻塞黄字提示：key = config 字段路径（如 'models.video_first_frame'）
  const [modelIssues, setModelIssues] = useState<Record<string, string>>({});
  const [envOverrides, setEnvOverrides] = useState<EnvOverrides>(EMPTY_ENV_OVERRIDES);
  // 已保存配置基线：用于提示“当前编辑值未保存”（工作流实际使用已保存值）
  const [savedConfig, setSavedConfig] = useState<ConfigTree>({});
  const [confirmDisableReference, setConfirmDisableReference] = useState(false);
  const { isAdmin } = useIdentity();

  useEffect(() => {
    const load = async () => {
      setLoading(true);
      setError('');
      try {
        const resp = await apiFetch('/api/config');
        if (!resp.ok) throw new Error('读取配置失败');
        const data = await resp.json();
        setConfig(data.config || {});
        setPath(data.path || '');
        setSecretDrafts({});
        setEnvOverrides(data.env_overrides || EMPTY_ENV_OVERRIDES);
        setSavedConfig(data.config || {});
      } catch (e: unknown) {
        setError((e as Error | null)?.message || '读取配置失败');
      } finally {
        setLoading(false);
      }
    };
    load();
  }, []);

  // Default Models 各下拉共享同一份「全部可用模型」：不做类型/能力过滤，
  // 任何模型（含 vlm/图像/视频）都可以被任一下拉选中（保持可交叉选择的逻辑）。
  // 额外并行拉取首页/运行时实际使用的过滤列表，仅用于下游不可用提示，不影响下拉选项。
  const refreshModelSelects = () => {
    Promise.all([
      fetchModelGroupsByType('llm'),
      fetchModelGroupsByType('vlm'),
      fetchModelGroupsByType('i2i'),
      fetchModelGroupsByType('t2i'),
      fetchModelGroupsByType('video'),
      fetchVideoModelGroupsByAbility('first_frame_i2v'),
      fetchVideoModelGroupsByAbility('start_end_frame_i2v'),
      fetchVideoModelGroupsByAbility('reference_to_video'),
    ])
      .then(([llm, vlm, i2i, t2i, video, ff, se, ref]) => {
        const merged = mergeProviderGroups([llm, vlm, i2i, t2i, video]);
        setModelSelects({
          llm: merged,
          vlm: merged,
          image_it2i: merged,
          image_t2i: merged,
          video_first_frame: merged,
          video_start_end: merged,
          video_reference: merged,
        });
        // 下游过滤列表（与首页/运行时取数一致）
        setSlotLists({
          llm,
          vlm,
          image_it2i: i2i,
          image_t2i: t2i,
          video_first_frame: ff,
          video_start_end: se,
          video_reference: ref,
        });
      })
      .catch(() => {});
  };

  useEffect(() => {
    refreshModelSelects();
  }, []);

  // 非阻塞黄字警告：当前保存值在本槽位对应的首页/运行时过滤列表中不存在时，
  // 异步拉取不可用原因并展示；不阻止保存、不禁用下拉。
  const MODEL_FIELD_PATHS: Array<{ path: string; key: ModelSelectKey }> = [
    { path: 'models.llm', key: 'llm' },
    { path: 'models.vlm', key: 'vlm' },
    { path: 'models.image_it2i', key: 'image_it2i' },
    { path: 'models.image_t2i', key: 'image_t2i' },
    { path: 'models.video_first_frame', key: 'video_first_frame' },
    { path: 'models.video_start_end', key: 'video_start_end' },
    { path: 'models.video_reference', key: 'video_reference' },
  ];
  useEffect(() => {
    let cancelled = false;
    const tasks = MODEL_FIELD_PATHS.map(({ path, key }) => {
      const value = getValue(config, path);
      return describeSlotIssue(slotLists[key], String(value ?? '')).then(text => ({ path, text }));
    });
    Promise.all(tasks)
      .then(results => {
        if (cancelled) return;
        const next: Record<string, string> = {};
        for (const r of results) if (r.text) next[r.path] = r.text;
        setModelIssues(next);
      })
      .catch(() => { /* 无警告降级 */ });
    return () => { cancelled = true; };
  }, [slotLists, config]);

  const groups = GROUPS.map(group => {
    if (group.title !== 'Default Models') return group;
    return {
      ...group,
      fields: group.fields.map(field => {
        // 当前值未注册（条目被改名/删除）时注入「未注册」占位，避免下拉静默空白
        const currentValue = getValue(config, field.path);
        if (field.path === 'models.llm') return { ...field, options: withMissingPlaceholder(modelSelects.llm, currentValue) };
        if (field.path === 'models.vlm') return { ...field, options: withMissingPlaceholder(modelSelects.vlm, currentValue) };
        if (field.path === 'models.image_it2i') return { ...field, options: withMissingPlaceholder(modelSelects.image_it2i, currentValue) };
        if (field.path === 'models.image_t2i') return { ...field, options: withMissingPlaceholder(modelSelects.image_t2i, currentValue) };
        if (field.path === 'models.video_first_frame') return { ...field, options: withMissingPlaceholder(modelSelects.video_first_frame, currentValue) };
        if (field.path === 'models.video_start_end') return { ...field, options: withMissingPlaceholder(modelSelects.video_start_end, currentValue) };
        if (field.path === 'models.video_reference') return { ...field, options: withMissingPlaceholder(modelSelects.video_reference, currentValue) };
        return field;
      }),
    };
  });

  const updateField = (field: Field, raw: string | boolean) => {
    const value = field.type === 'number' ? Number(raw) || 0 : raw;
    setConfig(current => setValue(current, field.path, value));
  };

  const save = async () => {
    // 保存前预检：自定义模型必须已选类型（types），避免提交后被后端校验拒绝（400）
    const customModels = (Array.isArray(config.custom_models) ? config.custom_models : []) as Array<{ id?: unknown; types?: unknown }>;
    const invalidModels = customModels
      .map((item, index) => ({ id: String(item?.id || `第 ${index + 1} 条`), types: item?.types }))
      .filter(item => !Array.isArray(item.types) || item.types.length === 0);
    if (invalidModels.length > 0) {
      setSaving(false);
      setMessage('');
      setError(`请先为这些自定义模型选择类型（types）：${invalidModels.map(item => item.id).join('、')}`);
      return;
    }
    setSaving(true);
    setMessage('');
    setError('');
    try {
      const resp = await apiFetch('/api/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ values: config }),
      });
      if (!resp.ok) {
        // 透出后端硬校验的具体原因（400 detail，如 protocol/base_url/id 冲突等）
        let reason = '';
        try {
          const body = await resp.json();
          reason = typeof body?.detail === 'string' ? body.detail : '';
        } catch {
          /* 非 JSON 响应 */
        }
        throw new Error(reason || '保存配置失败');
      }
      const data = await resp.json();
      setConfig(data.config || {});
      setPath(data.path || '');
      setSecretDrafts({});
      setEnvOverrides(data.env_overrides || EMPTY_ENV_OVERRIDES);
      setSavedConfig(data.config || {});
      refreshModelSelects();
      resetEnabledStagesCache();
      setMessage('配置已保存；阶段开关已热更新，请整页刷新页面以清理前端阶段缓存。');
    } catch (e: unknown) {
      setError((e as Error | null)?.message || '保存配置失败');
    } finally {
      setSaving(false);
    }
  };

  const updateSecretField = (field: Field, raw: string) => {
    setSecretDrafts(current => ({ ...current, [field.path]: raw }));
    setConfig(current => setValue(current, field.path, raw));
  };

  return (
    <div className="min-h-screen bg-gray-50/50">
      <BrandHeader />
      <main className="w-full max-w-6xl mx-auto px-6 pt-10 pb-12">
        <div className="mb-8 text-center">
          <div className="inline-flex items-center gap-2 mb-3">
            <Settings className="w-7 h-7 text-blue-500" />
            <h1 className="text-2xl font-bold text-gray-800">设置</h1>
          </div>
          {isAdmin ? (
            <p className="text-sm text-gray-500">
              修改后端配置并保存到 <span className="font-mono">{formatConfigPath(path)}</span>
            </p>
          ) : (
            <p className="text-sm text-gray-500">生成配置由管理员统一管理</p>
          )}
          {isAdmin && (
            <p className="mt-1 text-xs text-gray-400">
              API Server / Common 与内置供应商密钥已改为通过 <span className="font-mono">.env</span> 或 config.yaml 配置（参考项目 .env.example）；模型接入请使用下方「自定义供应商 / 自定义模型」。
            </p>
          )}
          {!isAdmin && (
            <p className="mt-2 text-xs text-amber-600">
              当前账号只读：生成配置由管理员统一维护，普通成员无需修改。
            </p>
          )}
        </div>

        {loading ? (
          <div className="h-56 rounded-2xl border border-gray-200 bg-white flex items-center justify-center text-sm text-gray-400">
            <Loader2 className="w-4 h-4 mr-2 animate-spin" />
            正在读取配置
          </div>
        ) : !isAdmin ? (
          <div className="rounded-2xl border border-gray-200 bg-white p-8 text-center">
            <p className="text-sm font-medium text-gray-700">配置由管理员统一管理</p>
            <p className="mt-2 text-xs text-gray-400">
              模型、画幅、视频调度等生成配置对普通成员不可见；如需调整请联系管理员。
            </p>
          </div>
        ) : (
          <div className="space-y-5">
            {groups.map(group => (
              <section key={group.title} className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
                <div className="mb-4">
                  <h2 className="text-sm font-semibold text-gray-800">{group.title}</h2>
                  <p className="mt-1 text-xs text-gray-500">{group.description}</p>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {group.fields.map(field => {
                    const rawValue = getValue(config, field.path);
                    const value = rawValue !== undefined
                      ? rawValue
                      : field.path === 'generation.enable_concurrency'
                        ? true
                        : field.path === 'generation.video_dispatch_mode'
                          ? 'auto'
                          : rawValue;
                    // 被 .env 覆盖的字段只读展示（保存不会写回覆盖值）
                    const overridden = envOverrides.fields.includes(field.path);
                    return (
                      <label key={field.path} className="flex flex-col gap-1.5 min-w-0">
                        <span className="text-xs font-medium text-gray-500">
                          {field.label}
                          {overridden && (
                            <span className="ml-1.5 rounded bg-amber-100 px-1 py-0.5 text-[10px] font-normal text-amber-700">
                              来自 .env
                            </span>
                          )}
                        </span>
                        {field.type === 'boolean' ? (
                          <select
                            value={String(Boolean(value))}
                            disabled={overridden}
                            onChange={event => {
                              const next = event.target.value === 'true';
                              if (field.path === 'reference_generation.enable' && !next && Boolean(value)) {
                                setConfirmDisableReference(true);
                                return;
                              }
                              updateField(field, next);
                            }}
                            className={`h-10 rounded-lg border border-gray-200 px-3 text-sm text-gray-700 outline-none focus:border-blue-300 ${overridden ? 'bg-gray-100 text-gray-400' : 'bg-white'}`}
                          >
                            <option value="true">true</option>
                            <option value="false">false</option>
                          </select>
                        ) : field.type === 'select' ? (
                          <select
                            value={String(value ?? '')}
                            disabled={overridden}
                            onChange={event => updateField(field, event.target.value)}
                            className={`h-10 rounded-lg border border-gray-200 px-3 text-sm text-gray-700 outline-none focus:border-blue-300 ${overridden ? 'bg-gray-100 text-gray-400' : 'bg-white'}`}
                          >
                            {isProviderOptions(field.options) ? (
                              <>
                                {!String(value ?? '') && (
                                  // 默认模型未配置时给空值一个可见项，避免看起来像已选中第一个模型
                                  <option value="">— 未选择（必需在下方或开始页指定）—</option>
                                )}
                                {field.options.map(group => (
                                  <optgroup key={group.provider} label={group.label}>
                                    {group.models.map(model => (
                                      // 自定义模型的 label 即 id；内置模型保留友好显示名
                                      <option key={model.id} value={model.id}>{model.label}</option>
                                    ))}
                                  </optgroup>
                                ))}
                              </>
                            ) : (
                              (field.options || []).map(option => (
                                <option key={option.id} value={option.id} disabled={option.disabled}>{option.label}</option>
                              ))
                            )}
                          </select>
                        ) : field.type === 'password' ? (
                          <input
                            type="text"
                            disabled={overridden}
                            value={secretDrafts[field.path] ?? maskSecret(value)}
                            onFocus={event => event.currentTarget.select()}
                            onChange={event => updateSecretField(field, event.target.value)}
                            placeholder="输入新密钥覆盖"
                            className={`h-10 rounded-lg border border-gray-200 px-3 font-mono text-sm text-gray-700 outline-none focus:border-blue-300 ${overridden ? 'bg-gray-100 text-gray-400' : 'bg-white'}`}
                          />
                        ) : (
                          <input
                            type={field.type === 'number' ? 'number' : 'text'}
                            disabled={overridden}
                            value={String(value ?? '')}
                            onChange={event => updateField(field, event.target.value)}
                            className={`h-10 rounded-lg border border-gray-200 px-3 text-sm text-gray-700 outline-none focus:border-blue-300 ${overridden ? 'bg-gray-100 text-gray-400' : 'bg-white'}`}
                          />
                        )}
                        {modelIssues[field.path] && (
                          <span className="text-[11px] text-amber-600">{modelIssues[field.path]}</span>
                        )}
                      </label>
                    );
                  })}
                </div>
              </section>
            ))}

        {confirmDisableReference && (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4">
            <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-xl">
              <h3 className="text-sm font-semibold text-gray-800">确认禁用参考图生成阶段？</h3>
              <p className="mt-2 text-xs leading-relaxed text-gray-500">
                禁用后，所有非 reference 会话（包括已有完整参考图的存量会话）将被阻断；在途执行不会自动停止。保存后请整页刷新前端。
              </p>
              <div className="mt-4 flex justify-end gap-2">
                <button type="button" className="rounded-lg border border-gray-200 px-3 py-1.5 text-xs text-gray-600" onClick={() => setConfirmDisableReference(false)}>
                  取消
                </button>
                <button
                  type="button"
                  className="rounded-lg bg-amber-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-600"
                  onClick={() => {
                    setConfig(current => setValue(current, 'reference_generation.enable', false));
                    setConfirmDisableReference(false);
                  }}
                >
                  确认禁用
                </button>
              </div>
            </div>
          </div>
        )}

        <CustomProvidersSection config={config} savedConfig={savedConfig} setConfig={setConfig} envOverrides={envOverrides} />
            <CustomModelsSection config={config} savedConfig={savedConfig} setConfig={setConfig} envOverrides={envOverrides} />
            <VideoPoolSection isAdmin={isAdmin} />

            <div className="sticky bottom-4 flex items-center gap-3 rounded-2xl border border-gray-200 bg-white/95 p-3 shadow-lg backdrop-blur">
              {message && (
                <span className="flex items-center gap-1.5 text-sm text-green-600">
                  <CheckCircle className="w-4 h-4" />
                  {message}
                </span>
              )}
              {error && (
                <span className="flex items-center gap-1.5 text-sm text-red-600">
                  <XCircle className="w-4 h-4" />
                  {error}
                </span>
              )}
              <button
                onClick={save}
                disabled={saving || !isAdmin}
                className="ml-auto flex items-center gap-2 rounded-xl bg-blue-500 px-5 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:bg-blue-600 disabled:cursor-not-allowed disabled:bg-gray-200"
              >
                {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
                保存配置
              </button>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
