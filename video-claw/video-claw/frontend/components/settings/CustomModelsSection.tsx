'use client';

import React, { useState } from 'react';
import { AlertCircle, CheckCircle, Loader2, Plus, Trash2, Zap } from 'lucide-react';
import { testCustomModel, type ModelTestResult } from '@/lib/workflowApi';
import { invalidTaskTokens } from '@/lib/capabilityParams';

/** 环境变量覆盖信息（GET /api/config 返回） */
export interface EnvOverrides {
  fields: string[];
  providers: string[];
  models: string[];
}

/** 自定义供应商条目（api_providers 中非内置条目） */
interface ProviderEntry {
  protocol?: string;
  base_url?: string;
  api_key?: string;
  enable_proxy?: boolean;
  [field: string]: unknown;
}

/** 自定义模型条目（custom_models[]） */
interface CustomModelEntry {
  id?: string;
  provider?: string;
  model?: string;
  name?: string;
  types?: unknown;
  abilities?: unknown;
  capabilities?: Record<string, unknown>;
  tasks?: unknown;
  [field: string]: unknown;
}

type ConfigTree = Record<string, unknown>;

/** 内置供应商：不在「自定义供应商」管理区中展示 */
export const BUILTIN_PROVIDERS = ['common', 'openai', 'gemini', 'deepseek', 'dashscope', 'ark', 'kling'];

export const PROTOCOL_OPTIONS = [
  { id: 'openai', label: 'OpenAI 标准接口 (vllm 等)' },
  { id: 'vllm-omni', label: 'vLLM-Omni' },
  { id: 'sglang', label: 'SGLang' },
];

export const MODEL_TYPE_OPTIONS = [
  { id: 'llm', label: 'LLM 文本' },
  { id: 'vlm', label: 'VLM 视觉语言' },
  { id: 't2i', label: '文生图' },
  { id: 'i2i', label: '图生图' },
  { id: 'video', label: '视频生成' },
];

export const ABILITY_OPTIONS = [
  { id: 'text_to_video', label: '文生视频' },
  { id: 'first_frame_i2v', label: '首帧生视频' },
  { id: 'start_end_frame_i2v', label: '首尾帧生视频' },
  { id: 'reference_to_video', label: '参考图生视频' },
  { id: 'image_to_video', label: '图生视频（通用）' },
  { id: 'audio_reference', label: '音频参考' },
  { id: 'video_reference', label: '参考视频' },
  { id: 'text_to_image', label: '文生图能力' },
  { id: 'image_to_image', label: '图生图能力' },
  { id: 'reference_image', label: '参考图能力' },
  { id: 'text_generation', label: '文本生成能力' },
  { id: 'vision_language', label: '视觉语言能力' },
  { id: 'image_understanding', label: '视觉理解能力' },
];

const inputClass =
  'h-9 w-full min-w-0 rounded-lg border border-gray-200 bg-white px-2.5 text-xs text-gray-700 outline-none focus:border-blue-300 disabled:bg-gray-50 disabled:text-gray-400';

/** 视频模型 tasks 合法值与分隔符口径见 `@/lib/capabilityParams`（评审 M-1）。 */

function EnvBadge() {
  return (
    <span className="ml-1.5 inline-flex shrink-0 items-center rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-600">
      来自 .env
    </span>
  );
}

function FieldLabel({ text, envLocked }: { text: string; envLocked?: boolean }) {
  return (
    <span className="mb-1 flex items-center text-[11px] font-medium text-gray-500">
      {text}
      {envLocked && <EnvBadge />}
    </span>
  );
}

/** 自定义供应商管理区：管理 api_providers 中的非内置条目 */
export function CustomProvidersSection({
  config,
  savedConfig,
  setConfig,
  envOverrides,
}: {
  config: ConfigTree;
  savedConfig: ConfigTree;
  setConfig: React.Dispatch<React.SetStateAction<ConfigTree>>;
  envOverrides: EnvOverrides;
}) {
  const [draft, setDraft] = useState({ key: '', protocol: 'openai', base_url: '', api_key: '' });
  const [error, setError] = useState('');

  const providerMap = (config.api_providers || {}) as Record<string, ProviderEntry>;
  const providers = Object.entries(providerMap).filter(
    ([key]) => !BUILTIN_PROVIDERS.includes(key),
  );
  const savedProviders: Record<string, ProviderEntry> = (savedConfig.api_providers as Record<string, ProviderEntry> | undefined) || {};

  const isEnvField = (key: string, field: string) => envOverrides.fields.includes(`api_providers.${key}.${field}`);
  const isEnvOnly = (key: string) => envOverrides.providers.includes(key);
  // 当前编辑值与已保存值不一致：工作流实际使用已保存配置
  const isProviderDirty = (key: string) =>
    JSON.stringify(providerMap[key] ?? null) !== JSON.stringify(savedProviders[key] ?? null);

  const updateProvider = (key: string, field: string, value: unknown) => {
    setConfig(current => {
      const next = structuredClone(current || {});
      const providers = (next.api_providers || {}) as Record<string, ProviderEntry>;
      providers[key] = { ...(providers[key] || {}), [field]: value };
      next.api_providers = providers;
      return next;
    });
  };

  const removeProvider = (key: string) => {
    const referenced = ((config.custom_models || []) as CustomModelEntry[])
      .filter(m => m?.provider === key)
      .map(m => m.id);
    if (referenced.length > 0) {
      setError(`供应商 ${key} 仍被模型引用（${referenced.join('、')}），请先删除或改绑这些模型`);
      return;
    }
    setError('');
    setConfig(current => {
      const next = structuredClone(current || {});
      const providers = next.api_providers as Record<string, ProviderEntry> | undefined;
      if (providers) delete providers[key];
      return next;
    });
  };

  const addProvider = () => {
    const key = draft.key.trim();
    if (!key) {
      setError('请填写供应商名称（key）');
      return;
    }
    if (!/^[A-Za-z0-9_-]+$/.test(key)) {
      setError('供应商名称仅支持字母、数字、下划线和中划线');
      return;
    }
    if (BUILTIN_PROVIDERS.includes(key) || providerMap[key]) {
      setError(`供应商名称已存在：${key}`);
      return;
    }
    if (!draft.base_url.trim()) {
      setError('请填写 Base URL');
      return;
    }
    setError('');
    setConfig(current => {
      const next = structuredClone(current || {});
      const providers = (next.api_providers || {}) as Record<string, ProviderEntry>;
      providers[key] = {
        protocol: draft.protocol,
        base_url: draft.base_url.trim(),
        api_key: draft.api_key,
        enable_proxy: false,
      };
      next.api_providers = providers;
      return next;
    });
    setDraft({ key: '', protocol: 'openai', base_url: '', api_key: '' });
  };

  return (
    <section className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
      <div className="mb-4">
        <h2 className="text-sm font-semibold text-gray-800">自定义供应商</h2>
        <p className="mt-1 text-xs text-gray-500">
          每台部署的推理服务器登记为一个供应商（protocol 区分 openai / vllm-omni / sglang）；建议按能力命名
          （如 local_llm / local_vlm / local_image_t2i / local_image_it2i / local_video）。被 .env 覆盖的字段只读展示，保存不会写回配置文件。
        </p>
      </div>

      {providers.length === 0 && <p className="mb-3 text-xs text-gray-400">暂无自定义供应商</p>}

      <div className="space-y-3">
        {providers.map(([key, provider]) => {
          const envOnly = isEnvOnly(key);
          return (
            <div key={key} className="rounded-xl border border-gray-100 bg-gray-50/60 p-3">
              <div className="mb-2 flex items-center gap-2">
                <span className="font-mono text-xs font-semibold text-gray-700">{key}</span>
                {envOnly && <EnvBadge />}
                {!envOnly && isProviderDirty(key) && (
                  <span className="inline-flex items-center rounded bg-sky-50 px-1.5 py-0.5 text-[10px] font-medium text-sky-600">
                    未保存
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => removeProvider(key)}
                  disabled={envOnly}
                  className="ml-auto inline-flex items-center gap-1 rounded-lg bg-red-50 px-2 py-1 text-[11px] font-medium text-red-600 hover:bg-red-100 disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-400"
                >
                  <Trash2 className="h-3 w-3" />
                  删除
                </button>
              </div>
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2 lg:grid-cols-4">
                <label className="flex flex-col">
                  <FieldLabel text="protocol 协议" envLocked={isEnvField(key, 'protocol')} />
                  <select
                    className={inputClass}
                    value={provider.protocol || ''}
                    disabled={envOnly || isEnvField(key, 'protocol')}
                    onChange={e => updateProvider(key, 'protocol', e.target.value)}
                  >
                    <option value="">请选择</option>
                    {PROTOCOL_OPTIONS.map(option => (
                      <option key={option.id} value={option.id}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex flex-col">
                  <FieldLabel text="base_url 接口地址" envLocked={isEnvField(key, 'base_url')} />
                  <input
                    className={inputClass}
                    value={provider.base_url || ''}
                    disabled={envOnly || isEnvField(key, 'base_url')}
                    placeholder="http://127.0.0.1:8000/v1"
                    onChange={e => updateProvider(key, 'base_url', e.target.value)}
                  />
                </label>
                <label className="flex flex-col">
                  <FieldLabel text="api_key（可空）" envLocked={isEnvField(key, 'api_key')} />
                  <input
                    className={inputClass}
                    type="text"
                    value={envOnly || isEnvField(key, 'api_key') ? provider.api_key || '' : (provider.api_key ?? '')}
                    disabled={envOnly || isEnvField(key, 'api_key')}
                    placeholder="零鉴权服务留空即可"
                    onChange={e => updateProvider(key, 'api_key', e.target.value)}
                  />
                </label>
              </div>
            </div>
          );
        })}
      </div>

      <div className="mt-4 rounded-xl border border-dashed border-gray-200 p-3">
        <p className="mb-2 text-xs font-medium text-gray-600">新增供应商</p>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2 lg:grid-cols-4">
          <input className={inputClass} placeholder="名称（如 local_llm）" value={draft.key} onChange={e => setDraft({ ...draft, key: e.target.value })} />
          <select className={inputClass} value={draft.protocol} onChange={e => setDraft({ ...draft, protocol: e.target.value })}>
            {PROTOCOL_OPTIONS.map(option => (
              <option key={option.id} value={option.id}>
                {option.label}
              </option>
            ))}
          </select>
          <input className={inputClass} placeholder="Base URL" value={draft.base_url} onChange={e => setDraft({ ...draft, base_url: e.target.value })} />
        </div>
        <div className="mt-2 flex items-center gap-2">
          <input className={`${inputClass} max-w-xs`} placeholder="api_key（可空）" value={draft.api_key} onChange={e => setDraft({ ...draft, api_key: e.target.value })} />
          <button
            type="button"
            onClick={addProvider}
            className="inline-flex items-center gap-1 rounded-lg bg-blue-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-600"
          >
            <Plus className="h-3 w-3" />
            添加
          </button>
        </div>
      </div>

      {error && (
        <p className="mt-2 flex items-center gap-1 text-xs text-red-600">
          <AlertCircle className="h-3.5 w-3.5" />
          {error}
        </p>
      )}
    </section>
  );
}

/** 自定义模型管理区：管理 custom_models 注册列表（引用供应商） */
export function CustomModelsSection({
  config,
  savedConfig,
  setConfig,
  envOverrides,
}: {
  config: ConfigTree;
  savedConfig: ConfigTree;
  setConfig: React.Dispatch<React.SetStateAction<ConfigTree>>;
  envOverrides: EnvOverrides;
}) {
  const [error, setError] = useState('');
  const [testing, setTesting] = useState<Record<string, boolean>>({});
  const [testResults, setTestResults] = useState<Record<string, ModelTestResult | string>>({});
  // 高级能力参数（capabilities）折叠区，默认收起以免干扰主流程
  const [capsOpen, setCapsOpen] = useState<Record<string, boolean>>({});

  const models: CustomModelEntry[] = (Array.isArray(config.custom_models) ? config.custom_models : []) as CustomModelEntry[];
  const providerMap = (config.api_providers || {}) as Record<string, ProviderEntry>;
  const providerKeys = Object.keys(providerMap).filter(key => !BUILTIN_PROVIDERS.includes(key));
  const savedModels = (Array.isArray(savedConfig.custom_models) ? savedConfig.custom_models : []) as CustomModelEntry[];
  const savedModelsById = new Map<string, CustomModelEntry>();
  for (const item of savedModels) {
    if (item?.id) savedModelsById.set(item.id, item);
  }

  const isEnvField = (id: string, field: string) => envOverrides.fields.includes(`custom_models[${id}].${field}`);
  const isEnvOnly = (id: string) => envOverrides.models.includes(id);
  // 当前编辑值与已保存值不一致：工作流实际使用已保存配置
  const isModelDirty = (entry: CustomModelEntry | undefined) => JSON.stringify(entry ?? null) !== JSON.stringify(savedModelsById.get(entry?.id ?? '') ?? null);

  const updateModel = (index: number, field: string, value: unknown) => {
    setConfig(current => {
      const next = structuredClone(current || {});
      const list = (Array.isArray(next.custom_models) ? next.custom_models : []) as CustomModelEntry[];
      list[index] = { ...(list[index] || {}), [field]: value };
      next.custom_models = list;
      return next;
    });
  };

  const toggleListValue = (index: number, field: 'types' | 'abilities', value: string) => {
    const list = (models[index]?.[field] as string[] | undefined) || [];
    const next = list.includes(value) ? list.filter(item => item !== value) : [...list, value];
    updateModel(index, field, next);
  };

  const removeModel = (index: number) => {
    setConfig(current => {
      const next = structuredClone(current || {});
      const list = (Array.isArray(next.custom_models) ? next.custom_models : []) as CustomModelEntry[];
      list.splice(index, 1);
      next.custom_models = list;
      return next;
    });
  };

  /**
   * 写回 custom_models[].capabilities：留空/取消勾选 = 该维度不下发（保持默认行为）；
   * 逗号分隔列表解析为数组；duration 以 {min,max} 嵌套结构写入。
   */
  const updateCapability = (index: number, key: string, raw: string | boolean) => {
    setConfig(current => {
      const next = structuredClone(current || {});
      const list = (Array.isArray(next.custom_models) ? next.custom_models : []) as CustomModelEntry[];
      const entry = list[index];
      if (!entry) return current;
      const caps: Record<string, unknown> = { ...(entry.capabilities || {}) };
      const [group, sub] = key.split('.');
      if (sub) {
        const duration: Record<string, unknown> = { ...((caps[group] as Record<string, unknown> | undefined) || {}) };
        if (typeof raw === 'string' && raw.trim() === '') delete duration[sub];
        else duration[sub] = raw;
        if (Object.keys(duration).length) caps[group] = duration;
        else delete caps[group];
      } else if (typeof raw === 'boolean') {
        if (raw) caps[group] = true;
        else delete caps[group];
      } else if (raw.trim() === '') {
        delete caps[group];
      } else if (group === 'fps' || group === 'resolutions' || group === 'ratios' || group === 'tasks') {
        caps[group] = raw.split(',').map(item => item.trim()).filter(Boolean);
      } else {
        caps[group] = raw;
      }
      if (Object.keys(caps).length) entry.capabilities = caps;
      else delete entry.capabilities;
      list[index] = entry;
      next.custom_models = list;
      return next;
    });
  };

  const capValue = (entry: CustomModelEntry | undefined, key: string, sub?: string): string => {
    const caps = (entry?.capabilities || {}) as Record<string, unknown>;
    if (sub) {
      const group = caps[key] as Record<string, unknown> | undefined;
      return String(group?.[sub] ?? '');
    }
    const value = caps[key];
    if (Array.isArray(value)) return value.join(', ');
    return value === true ? '' : String(value ?? '');
  };

  const addModel = () => {
    const base = 'my-model';
    let candidate = base;
    let seq = 1;
    const existing = new Set(models.map(item => item?.id));
    while (existing.has(candidate)) {
      candidate = `${base}-${seq++}`;
    }
    setConfig(current => {
      const next = structuredClone(current || {});
      const list = Array.isArray(next.custom_models) ? next.custom_models : [];
      list.push({
        id: candidate,
        provider: providerKeys[0] || '',
        model: '',
        types: [],
        abilities: [],
      });
      next.custom_models = list;
      return next;
    });
  };

  const runTest = async (index: number, modelType: string) => {
    const entry: CustomModelEntry = models[index] || {};
    const key = `${entry.id}:${modelType}`;
    setTesting(prev => ({ ...prev, [key]: true }));
    setTestResults(prev => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    try {
      const providerKey = entry.provider || '';
      const providerDraft = { key: providerKey, ...(providerMap[providerKey] || {}) };
      const result = await testCustomModel({
        model: {
          id: entry.id,
          model: entry.model,
          abilities: entry.abilities || [],
          // 透传当前编辑值：未保存的 capabilities（tasks / allow_frame_as_reference）
          // 后端草稿模型没有注册表条目可回退，否则任务对齐在测试路径上不生效（D7）
          capabilities: entry.capabilities || {},
        },
        provider: providerDraft,
        model_type: modelType as 'llm' | 'vlm' | 't2i' | 'i2i' | 'video',
      });
      setTestResults(prev => ({ ...prev, [key]: result }));
    } catch (e: unknown) {
      setTestResults(prev => ({ ...prev, [key]: (e as Error | null)?.message || '测试请求失败' }));
    } finally {
      setTesting(prev => ({ ...prev, [key]: false }));
    }
  };

  return (
    <section className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
      <div className="mb-4">
        <h2 className="text-sm font-semibold text-gray-800">自定义模型</h2>
        <p className="mt-1 text-xs text-gray-500">
          模型通过 provider 引用「自定义供应商」；concurrency 缺省 1（本地服务最保守，可显式调高）。媒体类连通测试会发起一次真实生成。
          「测试连接」使用当前编辑值验证；<b>开始工作流使用已保存配置</b>，修改后请先点击底部「保存配置」。
        </p>
      </div>

      {models.length === 0 && <p className="mb-3 text-xs text-gray-400">暂无自定义模型</p>}

      <div className="space-y-3">
        {models.map((entry, index) => {
          const entryId = entry.id || '';
          const envOnly = isEnvOnly(entryId);
          const selectedTypes: string[] = Array.isArray(entry.types) ? entry.types : [];
          // 图像与视频同名参数（num_inference_steps）语义不同，控件文案按类型区分
          const hasImageType = selectedTypes.includes('t2i') || selectedTypes.includes('i2i');
          const hasVideoType = selectedTypes.includes('video');
          const selectedAbilities: string[] = Array.isArray(entry.abilities) ? entry.abilities : [];
          // key 使用稳定的行下标：编辑 id 时不触发重挂载（否则输入一个字符就失焦）
          return (
            <div key={index} className="rounded-xl border border-gray-100 bg-gray-50/60 p-3">
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2 lg:grid-cols-4">
                <label className="flex flex-col">
                  <FieldLabel text="id 模型标识" envLocked={isEnvField(entryId, 'id')} />
                  <input
                    className={inputClass}
                    value={entry.id || ''}
                    disabled={envOnly || isEnvField(entryId, 'id')}
                    onChange={e => updateModel(index, 'id', e.target.value)}
                  />
                </label>
                <label className="flex flex-col">
                  <FieldLabel text="provider 供应商" envLocked={isEnvField(entryId, 'provider')} />
                  <select
                    className={inputClass}
                    value={entry.provider || ''}
                    disabled={envOnly || isEnvField(entryId, 'provider')}
                    onChange={e => updateModel(index, 'provider', e.target.value)}
                  >
                    <option value="">请选择</option>
                    {providerKeys.map(key => (
                      <option key={key} value={key}>
                        {String(providerMap[key]?.name ?? '') || key}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex flex-col">
                  <FieldLabel text="model 请求模型名（可空=id）" envLocked={isEnvField(entryId, 'model')} />
                  <input
                    className={inputClass}
                    value={entry.model || ''}
                    disabled={envOnly || isEnvField(entryId, 'model')}
                    onChange={e => updateModel(index, 'model', e.target.value)}
                  />
                </label>
              </div>

              <div className="mt-2 flex flex-wrap items-start gap-x-6 gap-y-2">
                <div>
                  <FieldLabel text="types 模型类型" envLocked={isEnvField(entryId, 'types')} />
                  <div className="flex flex-wrap gap-1.5">
                    {MODEL_TYPE_OPTIONS.map(option => (
                      <button
                        key={option.id}
                        type="button"
                        disabled={envOnly || isEnvField(entryId, 'types')}
                        onClick={() => toggleListValue(index, 'types', option.id)}
                        className={`rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors disabled:cursor-not-allowed ${
                          selectedTypes.includes(option.id)
                            ? 'border-blue-300 bg-blue-50 text-blue-600'
                            : 'border-gray-200 bg-white text-gray-500 hover:border-gray-300'
                        }`}
                      >
                        {option.label}
                      </button>
                    ))}
                  </div>
                </div>
                <div>
                  <FieldLabel text="abilities 能力标签（可留空按类型推导）" envLocked={isEnvField(entryId, 'abilities')} />
                  <div className="flex flex-wrap gap-1.5">
                    {ABILITY_OPTIONS.map(option => (
                      <button
                        key={option.id}
                        type="button"
                        disabled={envOnly || isEnvField(entryId, 'abilities')}
                        onClick={() => toggleListValue(index, 'abilities', option.id)}
                        className={`rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors disabled:cursor-not-allowed ${
                          selectedAbilities.includes(option.id)
                            ? 'border-emerald-300 bg-emerald-50 text-emerald-600'
                            : 'border-gray-200 bg-white text-gray-500 hover:border-gray-300'
                        }`}
                      >
                        {option.label}
                      </button>
                    ))}
                  </div>
                </div>
                <label className="flex w-32 flex-col">
                  <FieldLabel text="concurrency 并发" envLocked={isEnvField(entryId, 'concurrency')} />
                  <input
                    className={inputClass}
                    type="number"
                    min={1}
                    placeholder="1"
                    value={entry.concurrency == null ? '' : String(entry.concurrency)}
                    disabled={envOnly || isEnvField(entryId, 'concurrency')}
                    onChange={e => updateModel(index, 'concurrency', e.target.value === '' ? undefined : Number(e.target.value))}
                  />
                </label>
              </div>

              <div className="mt-2 flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setCapsOpen(prev => ({ ...prev, [String(entry.id || index)]: !prev[String(entry.id || index)] }))}
                  className="text-[11px] font-medium text-gray-500 hover:text-blue-600"
                >
                  {capsOpen[String(entry.id || index)] ? '▾ 收起高级能力参数' : '▸ 高级能力参数（capabilities）'}
                </button>
                <span className="text-[10px] text-gray-400">留空即不下发；视频模型建议 short_edge=768、时长 4-15；图像模型可声明参考图上限/去噪步数等</span>
              </div>
              {capsOpen[String(entry.id || index)] && (
                <div className="mt-2 grid grid-cols-1 gap-2 rounded-lg border border-gray-100 bg-white p-2 md:grid-cols-3 lg:grid-cols-4">
                  <label className="flex flex-col">
                    <FieldLabel text="short_edge 短边（如 768）" />
                    <input className={inputClass} type="number" min={1} placeholder="768" value={capValue(entry, 'short_edge')} disabled={envOnly} onChange={e => updateCapability(index, 'short_edge', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="duration.min 时长下限" />
                    <input className={inputClass} type="number" min={1} placeholder="5" value={capValue(entry, 'duration', 'min')} disabled={envOnly} onChange={e => updateCapability(index, 'duration.min', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="duration.max 时长上限" />
                    <input className={inputClass} type="number" min={1} placeholder="15" value={capValue(entry, 'duration', 'max')} disabled={envOnly} onChange={e => updateCapability(index, 'duration.max', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="fps（逗号分隔，如 24）" />
                    <input className={inputClass} placeholder="24" value={capValue(entry, 'fps')} disabled={envOnly} onChange={e => updateCapability(index, 'fps', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="resolutions（如 768P）" />
                    <input className={inputClass} placeholder="768P" value={capValue(entry, 'resolutions')} disabled={envOnly} onChange={e => updateCapability(index, 'resolutions', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="ratios（逗号分隔）" />
                    <input className={inputClass} placeholder="16:9, 9:16" value={capValue(entry, 'ratios')} disabled={envOnly} onChange={e => updateCapability(index, 'ratios', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="tasks 支持的任务（如 ref2va）" />
                    <input className={inputClass} placeholder="ref2va 或 fl2va, ref2va" value={capValue(entry, 'tasks')} disabled={envOnly} onChange={e => updateCapability(index, 'tasks', e.target.value)} />
                    {invalidTaskTokens(capValue(entry, 'tasks')).length > 0 && (
                      <span className="mt-1 text-[10px] text-amber-600">
                        无法识别：{invalidTaskTokens(capValue(entry, 'tasks')).join('、')}
                        （合法值：t2va / fl2va / ref2va，逗号分隔；无法识别的值会被忽略，
                        若没有任何合法值则按配置错误拒绝而不是当作未声明）
                      </span>
                    )}
                  </label>
                  <label className="flex items-start gap-2 pt-4">
                    <input
                      id={`frame-as-ref-${String(entry.id || index)}`}
                      type="checkbox"
                      className="mt-0.5 h-3.5 w-3.5 accent-violet-600"
                      checked={Boolean(entry.capabilities?.allow_frame_as_reference)}
                      disabled={envOnly}
                      onChange={e => updateCapability(index, 'allow_frame_as_reference', e.target.checked)}
                    />
                    <span className="text-[11px] leading-snug text-gray-500">
                      首/尾帧图按参考图下发（仅在 tasks 含 ref2va 时生效；只解决任务与分区匹配，提示词仍按当前生成方式生成）
                    </span>
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text={hasImageType && !hasVideoType ? 'num_inference_steps 去噪步数' : 'num_inference_steps 步数（sigma 点数）'} />
                    <input className={inputClass} type="number" min={1} placeholder={hasImageType && !hasVideoType ? 'Qwen-Image-2.1：40；Turbo 请留空' : '标准 50；Turbo 4step→5'} value={capValue(entry, 'num_inference_steps')} disabled={envOnly} onChange={e => updateCapability(index, 'num_inference_steps', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="flow_shift" />
                    <input className={inputClass} type="number" step="0.1" min={0} placeholder="12 或 6" value={capValue(entry, 'flow_shift')} disabled={envOnly} onChange={e => updateCapability(index, 'flow_shift', e.target.value)} />
                  </label>
                  <label className="flex flex-col">
                    <FieldLabel text="audio_flow_shift" />
                    <input className={inputClass} type="number" step="0.1" min={0} placeholder="3.0" value={capValue(entry, 'audio_flow_shift')} disabled={envOnly} onChange={e => updateCapability(index, 'audio_flow_shift', e.target.value)} />
                  </label>
                  <label className="flex items-center gap-2 pt-4">
                    <input
                      id={`fast-mode-${String(entry.id || index)}`}
                      type="checkbox"
                      className="h-3.5 w-3.5 accent-violet-600"
                      checked={Boolean(entry.capabilities?.fast_h3)}
                      disabled={envOnly}
                      onChange={e => updateCapability(index, 'fast_h3', e.target.checked)}
                    />
                    <span className="text-[11px] text-gray-500">快速模式（仅 4 步，不下发 shift）</span>
                  </label>
                  {hasImageType && (
                    <>
                      <label className="flex flex-col">
                        <FieldLabel text="max_reference_images 参考图上限" />
                        <input className={inputClass} type="number" min={1} placeholder="vllm-omni：4" value={capValue(entry, 'max_reference_images')} disabled={envOnly} onChange={e => updateCapability(index, 'max_reference_images', e.target.value)} />
                        <span className="mt-1 text-[10px] text-gray-400">超出部分由后端按顺序保留并记录；无法识别的值等同未声明</span>
                      </label>
                      <label className="flex flex-col">
                        <FieldLabel text="true_cfg_scale 真 CFG" />
                        <input className={inputClass} type="number" step="0.1" min={0} placeholder="1.0（关闭 CFG）" value={capValue(entry, 'true_cfg_scale')} disabled={envOnly} onChange={e => updateCapability(index, 'true_cfg_scale', e.target.value)} />
                      </label>
                      <label className="flex flex-col">
                        <FieldLabel text="seed 随机种子" />
                        <input className={inputClass} type="number" min={0} placeholder="42" value={capValue(entry, 'seed')} disabled={envOnly} onChange={e => updateCapability(index, 'seed', e.target.value)} />
                      </label>
                      <label className="flex flex-col">
                        <FieldLabel text="size_alignment 尺寸对齐粒度" />
                        <input className={inputClass} type="number" min={1} placeholder="32" value={capValue(entry, 'size_alignment')} disabled={envOnly} onChange={e => updateCapability(index, 'size_alignment', e.target.value)} />
                        <span className="mt-1 text-[10px] text-gray-400">需为正整数且为 2 的幂；声明后宽高向下取整到该倍数</span>
                      </label>
                      <label className="flex items-center gap-2 pt-4">
                        <input
                          id={`turbo-mode-${String(entry.id || index)}`}
                          type="checkbox"
                          className="h-3.5 w-3.5 accent-violet-600"
                          checked={Boolean(entry.capabilities?.turbo)}
                          disabled={envOnly}
                          onChange={e => updateCapability(index, 'turbo', e.target.checked)}
                        />
                        <span className="text-[11px] text-gray-500">蒸馏权重（不下发步数，调度随权重保存）</span>
                      </label>
                      <p className="col-span-full text-[10px] text-gray-400">
                        sigmas（显式调度覆盖）只能在 config.yaml 的 capabilities 里声明；此处不提供控件，已有声明也不会被本页改动清除。
                      </p>
                    </>
                  )}
                </div>
              )}

              <div className="mt-2 flex flex-wrap items-center gap-2">
                {selectedTypes.length === 0 && <span className="text-[11px] text-gray-400">选择类型后可测试连通性</span>}
                {selectedTypes.map(type => {
                  const key = `${entry.id}:${type}`;
                  const result = testResults[key];
                  return (
                    <span key={type} className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        disabled={Boolean(testing[key]) || envOnly}
                        onClick={() => runTest(index, type)}
                        className="inline-flex items-center gap-1 rounded-lg bg-violet-50 px-2 py-1 text-[11px] font-medium text-violet-600 hover:bg-violet-100 disabled:cursor-wait disabled:bg-gray-100 disabled:text-gray-400"
                      >
                        {testing[key] ? <Loader2 className="h-3 w-3 animate-spin" /> : <Zap className="h-3 w-3" />}
                        测试 {type}
                      </button>
                      {result && typeof result !== 'string' && (
                        <span className={`inline-flex items-center gap-1 text-[11px] ${result.success ? 'text-green-600' : 'text-red-600'}`}>
                          {result.success ? <CheckCircle className="h-3 w-3" /> : <AlertCircle className="h-3 w-3" />}
                          {result.success ? `通过 ${result.elapsed_ms}ms` : result.reason.slice(0, 60)}
                        </span>
                      )}
                      {typeof result === 'string' && <span className="text-[11px] text-red-600">{result.slice(0, 60)}</span>}
                    </span>
                  );
                })}
                {!envOnly && isModelDirty(entry) && (
                  <span className="inline-flex items-center rounded bg-sky-50 px-1.5 py-0.5 text-[10px] font-medium text-sky-600">
                    未保存
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => removeModel(index)}
                  disabled={envOnly}
                  className="ml-auto inline-flex items-center gap-1 rounded-lg bg-red-50 px-2 py-1 text-[11px] font-medium text-red-600 hover:bg-red-100 disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-400"
                >
                  <Trash2 className="h-3 w-3" />
                  删除
                </button>
              </div>
            </div>
          );
        })}
      </div>

      <div className="mt-4 flex items-center gap-2">
        <button
          type="button"
          onClick={addModel}
          className="inline-flex items-center gap-1 rounded-lg bg-blue-500 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-600"
        >
          <Plus className="h-3 w-3" />
          新增模型
        </button>
        <span className="text-[11px] text-gray-400">保存后自动出现在主流程、沙盒与 Pipeline 的模型选择列表中</span>
      </div>

      {error && (
        <p className="mt-2 flex items-center gap-1 text-xs text-red-600">
          <AlertCircle className="h-3.5 w-3.5" />
          {error}
        </p>
      )}
    </section>
  );
}