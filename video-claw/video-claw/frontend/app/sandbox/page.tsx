import Link from 'next/link';
import { AlertCircle, ArrowRight } from 'lucide-react';

import BrandHeader from '@/components/BrandHeader';
import { PIPELINE_UNAVAILABLE_MESSAGE } from '@/lib/pipelineAvailability';

export default function SandboxPage() {
  return (
    <div className="min-h-screen bg-gray-50/50 overflow-y-auto">
      <BrandHeader />
      <div className="mx-auto flex min-h-[60vh] w-full max-w-6xl flex-col items-center justify-center px-6">
        <div className="w-full max-w-md rounded-2xl border border-amber-200 bg-amber-50 px-6 py-8 text-center">
          <AlertCircle className="mx-auto mb-3 h-6 w-6 text-amber-500" />
          <h1 className="text-base font-semibold text-amber-900">临时工作台</h1>
          <p className="mt-2 text-sm text-amber-800">{PIPELINE_UNAVAILABLE_MESSAGE}</p>
          <Link
            href="/"
            className="mt-5 inline-flex items-center gap-1.5 rounded-xl bg-blue-500 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-blue-600"
          >
            返回首页
            <ArrowRight className="h-4 w-4" />
          </Link>
        </div>
      </div>
    </div>
  );
}
