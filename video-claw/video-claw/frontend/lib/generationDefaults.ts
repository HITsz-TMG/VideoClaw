import { apiFetch } from '@/lib/identityGuard';

/** 管理员“设为全体默认”时允许写入的生成配置子集。 */
export type GlobalGenerationPatch = {
  models?: Record<string, string>;
  generation?: Record<string, unknown>;
};

export type SaveGlobalGenerationResult = {
  config: Record<string, unknown>;
  /** 本次写入路径中被 .env 覆盖、保存后不会生效的字段。 */
  blockedFields: string[];
};

type ConfigPayload = {
  config?: Record<string, unknown>;
  env_overrides?: { fields?: string[] };
  detail?: unknown;
};

function buildPaths(patch: GlobalGenerationPatch): string[] {
  return [
    ...Object.keys(patch.models || {}).map(key => `models.${key}`),
    ...Object.keys(patch.generation || {}).map(key => `generation.${key}`),
  ];
}

/**
 * 复用设置页的 PUT /api/config 保存全局生成配置。
 * 先读取完整配置再合并，避免只提交局部配置把其他配置项覆盖掉。
 */
export async function saveGlobalGenerationDefaults(
  patch: GlobalGenerationPatch,
): Promise<SaveGlobalGenerationResult> {
  const getResp = await apiFetch('/api/config', { cache: 'no-store' });
  if (!getResp.ok) {
    throw new Error('读取当前配置失败');
  }
  const current = (await getResp.json()) as ConfigPayload;
  const config = (current.config || {}) as Record<string, unknown>;
  const currentModels = (config.models || {}) as Record<string, unknown>;
  const currentGeneration = (config.generation || {}) as Record<string, unknown>;

  const values = {
    ...config,
    models: { ...currentModels, ...(patch.models || {}) },
    generation: { ...currentGeneration, ...(patch.generation || {}) },
  };

  const putResp = await apiFetch('/api/config', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ values }),
  });
  if (!putResp.ok) {
    let reason = '';
    try {
      const body = (await putResp.json()) as { detail?: unknown };
      reason = typeof body?.detail === 'string' ? body.detail : '';
    } catch {
      /* 非 JSON 响应 */
    }
    throw new Error(reason || '保存全局生成配置失败');
  }

  const saved = (await putResp.json()) as ConfigPayload;
  const envFields = saved.env_overrides?.fields || current.env_overrides?.fields || [];
  const blockedFields = buildPaths(patch).filter(path => envFields.includes(path));
  return {
    config: (saved.config || values) as Record<string, unknown>,
    blockedFields,
  };
}
