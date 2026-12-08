/**
 * 缓存白名单：这些页面路径无条件 no-store（HTML/RSC/prefetch 均覆盖）。
 * 新增 app/**\/page.tsx 时必须同步加入；tests/pageCacheSources.test.mjs 会校验。
 */
export const PAGE_SOURCES = ['/', '/settings', '/sandbox', '/space', '/pipelines/:path*'];
