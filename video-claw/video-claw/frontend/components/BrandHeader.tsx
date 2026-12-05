'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { withBasePath } from '@/lib/basePath';
import { withPreservedUser } from '@/lib/workflowUrl.mjs';

export default function BrandHeader() {
  const router = useRouter();
  return (
    <>
      <header className="fixed top-0 right-0 left-[var(--app-sidebar-width)] z-30 h-14 bg-white border-b border-gray-200 flex items-center px-4 min-w-0 transition-[left] duration-300">
        <Link
          href="/"
          onClick={event => {
            // 保留引导写入的 User；带修饰键/中键时仍交给浏览器默认新标签行为
            if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            router.push(withPreservedUser('/', window.location.search));
          }}
          className="flex items-center gap-2 hover:opacity-80 transition-opacity flex-shrink-0"
        >
          <img
            src={withBasePath('/jtyh.png')}
            alt="Logo"
            className="w-8 h-8 rounded-lg object-contain"
          />
          <span className="font-bold text-sm text-gray-800 tracking-tight">
            交心-Video
          </span>
        </Link>
      </header>
      <div className="h-14 flex-shrink-0" />
    </>
  );
}
