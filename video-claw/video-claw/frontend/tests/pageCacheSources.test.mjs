import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { PAGE_SOURCES } from '../lib/pageCacheSources.mjs';

const APP_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../app');

function listPageRoutes(dir, prefix = '') {
  const routes = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith('_')) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      let segment = entry.name;
      if (segment.startsWith('(') && segment.endsWith(')')) segment = '';
      else if (segment.startsWith('[') && segment.endsWith(']')) segment = ':param';
      routes.push(...listPageRoutes(full, `${prefix}/${segment}`.replace(/\/+/g, '/')));
    } else if (/^page\.(tsx|ts|jsx|js)$/.test(entry.name)) {
      routes.push(prefix || '/');
    }
  }
  return routes;
}

function sourceMatchesRoute(source, route) {
  if (source === route) return true;
  if (source.endsWith('/:path*')) {
    const prefix = source.slice(0, -'/:path*'.length);
    return route === prefix || route.startsWith(`${prefix}/`);
  }
  const pattern = new RegExp(
    '^' +
      source
        .split('/')
        .map(segment =>
          segment.startsWith(':')
            ? '[^/]+'
            : segment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'),
        )
        .join('/') +
      '$',
  );
  return pattern.test(route);
}

test('every app page is covered by PAGE_SOURCES', () => {
  const routes = listPageRoutes(APP_DIR);
  const uncovered = routes.filter(
    route => !PAGE_SOURCES.some(source => sourceMatchesRoute(source, route)),
  );
  assert.deepEqual(uncovered, [], `新增页面未加入 PAGE_SOURCES: ${uncovered.join(', ')}`);
});

test('PAGE_SOURCES has no stale concrete entry', () => {
  const routes = new Set(listPageRoutes(APP_DIR));
  const stale = PAGE_SOURCES.filter(
    source => source !== '/' && !source.includes(':') && !routes.has(source),
  );
  assert.deepEqual(stale, [], `PAGE_SOURCES 存在已删除页面: ${stale.join(', ')}`);
});
