'use client';

import React from 'react';
import { AlertCircle } from 'lucide-react';

export default function StageDisabledNotice({ stageId }: { stageId: string }) {
  const isReference = stageId === 'reference_generation';
  return (
    <div className="m-4 rounded-2xl border border-amber-200 bg-amber-50 p-4">
      <div className="flex items-start gap-3">
        <AlertCircle className="mt-0.5 h-4 w-4 flex-shrink-0 text-amber-500" />
        <div className="space-y-1 text-xs text-amber-700">
          <p className="font-medium">
            {isReference ? '参考图生成阶段未启用' : `阶段 ${stageId} 未启用`}
          </p>
          <p>
            {isReference ? (
              <>
                请在设置页「参考图生成」开启 enable，或在 .env 设置
                <code className="mx-1 rounded bg-amber-100 px-1 py-0.5">VC_REFERENCE_GENERATION__ENABLE=true</code>
                后执行 docker compose up -d backend。
              </>
            ) : (
              '请联系管理员检查阶段开关配置。'
            )}
          </p>
          {isReference && (
            <p className="text-amber-600">
              禁用后仅支持参考图生视频模式（reference）；首帧和首尾帧模式会被后端拒绝。
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
