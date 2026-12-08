#!/usr/bin/env node
/**
 * Chrome 108 兼容门禁（内网最低内核，低于 Next 16 / Tailwind v4 的默认基线 111）。
 *
 * 背景：
 * - Next 16 未配置 browserslist 时按 chrome 111 编译；Tailwind v4 的 CSS 目标在
 *   包内硬编码为 chrome 111 / firefox 128 / safari 16.4，改 browserslist 也动不了。
 *   所以 CSS 新特性只能靠人工守则 + 本脚本兜住。
 * - Next 的现代 polyfill 只补到 URL.canParse；ES2023+ 的数组方法、Object.groupBy、
 *   Promise.withResolvers 等在 Chrome 108 上没有任何兜底。
 *
 * 用法：
 *   node scripts/check-chrome108.mjs          只扫源码（挂在 prebuild，构建前快速失败）
 *   node scripts/check-chrome108.mjs --dist   额外扫构建产物 CSS（挂在 postbuild + npm run check:chrome108）
 *
 * 覆盖范围：app/components/lib 下的 .ts/.tsx/.js/.mjs/.css，以及 TSX 里
 * <style jsx>{`...`}</style> 的模板 CSS（StoryboardStage 等在用，不能漏）。
 * 不扫 next.config.ts / scripts/*.mjs 这类只在 Node 侧跑的代码——它们合法使用
 * 浏览器侧不存在的新 API，套用浏览器规则只会产生误报。
 *
 * 已知边界（当前项目未触发，扩规则时需先看这里）：
 * - checkScrollbarWidth 的兜底判定局限在「同一份 CSS 文本」内，跨文件配对
 *   （例如 A.css 声明 scrollbar-width、B.css 写 ::-webkit-scrollbar）会误报。
 * - styled-jsx 的正则只识别 <style jsx>{`…`}</style> 反引号模板，不覆盖变量插值
 *   或单引号写法。
 */
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WITH_DIST = process.argv.includes('--dist');
const SRC_DIRS = ['app', 'components', 'lib'];
const JS_EXTS = new Set(['.ts', '.tsx', '.js', '.mjs']);
const CSS_EXTS = new Set(['.css']);

/** Chrome > 108 且当前无 polyfill 的 API（命中即构建失败） */
const FORBIDDEN_APIS = [
  ['toSorted', 'Array.prototype.toSorted 需要 Chrome 110'],
  ['toReversed', 'Array.prototype.toReversed 需要 Chrome 110'],
  ['toSpliced', 'Array.prototype.toSpliced 需要 Chrome 110'],
  ['Object.groupBy', 'Object.groupBy 需要 Chrome 117'],
  ['Map.groupBy', 'Map.groupBy 需要 Chrome 117'],
  ['Promise.withResolvers', 'Promise.withResolvers 需要 Chrome 119'],
  ['Array.fromAsync', 'Array.fromAsync 需要 Chrome 121'],
  ['AbortSignal.any', 'AbortSignal.any 需要 Chrome 116'],
  ['isWellFormed', 'String.prototype.isWellFormed 需要 Chrome 111'],
  ['toWellFormed', 'String.prototype.toWellFormed 需要 Chrome 111'],
  ['Promise.try', 'Promise.try 需要 Chrome 128'],
  ['Symbol.dispose', '显式资源管理需要 Chrome 134'],
  ['Symbol.asyncDispose', '显式资源管理需要 Chrome 134'],
  ['startViewTransition', 'View Transitions 需要 Chrome 111'],
  ['URL.parse', 'URL.parse 需要 Chrome 126'],
];

/** Chrome > 108 的 CSS 特性（源码里直接写会静默失效） */
const FORBIDDEN_CSS = [
  [/\b(?:color-mix|light-dark)\(/, 'color-mix()/light-dark() 需要 Chrome 111/123，需自带上限回退'],
  [/\b(?:oklch|oklab|lab|lch)\(/, 'CSS Color 4 色彩函数需要 Chrome 111，需自带上限回退'],
  [/@starting-style\b/, '@starting-style 需要 Chrome 117'],
  [/@scope\b/, '@scope 需要 Chrome 118'],
  [/text-wrap:\s*(?:balance|pretty)/, 'text-wrap: balance/pretty 需要 Chrome 114/117'],
  [/\bfield-sizing\s*:/, 'field-sizing 需要 Chrome 123'],
  [/\binterpolate-size\s*:/, 'interpolate-size 需要 Chrome 129'],
  [/\banchor-name\s*:/, 'CSS anchor positioning 需要 Chrome 125'],
  [/\bmask-image\s*:/, 'mask-image 无前缀需要 Chrome 120（108 只有 -webkit-mask-image）'],
  [/background-clip:\s*text/, 'background-clip: text 无前缀需要 Chrome 120（108 只有 -webkit-）'],
];

/** 需要 Chrome > 108 的 Tailwind 工具类（产物里不会带 -webkit- 兜底） */
const FORBIDDEN_CLASSES = [
  [
    /\b(?:bg|border|text|ring|fill|stroke|from|to|via|divide|outline|shadow|decoration)-current\/\d{1,3}\b/,
    'currentColor 的透明度在 Chrome 108 上会回退成实色（Tailwind 无法预计算 alpha），改用调色板颜色 + /透明度',
  ],
  [/\bbg-clip-text\b/, 'bg-clip-text 依赖无前缀 background-clip: text（Chrome 120+）'],
  [/\btext-(?:balance|pretty)\b/, 'text-balance/text-pretty 需要 Chrome 114/117'],
  [/\bmask-[a-z]/, 'mask-* 工具类依赖无前缀 mask（Chrome 120+）'],
];

const violations = [];

function report(file, line, message) {
  violations.push(`${path.relative(ROOT, file)}:${line}  ${message}`);
}

function walk(dir, out = []) {
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === 'node_modules' || entry.name === '.next' || entry.name === '.next-runtime') continue;
      walk(full, out);
    } else {
      out.push(full);
    }
  }
  return out;
}

function scanSourceFile(file) {
  const text = readFileSync(file, 'utf-8');
  const ext = path.extname(file);
  const lines = text.split('\n');

  lines.forEach((line, index) => {
    const lineNo = index + 1;
    if (/^\s*(?:\/\/|\*|\/\*)/.test(line)) return; // 注释行跳过，避免示例代码误报

    if (JS_EXTS.has(ext)) {
      for (const [needle, reason] of FORBIDDEN_APIS) {
        if (line.includes(needle)) report(file, lineNo, `${needle}: ${reason}`);
      }
      if (/scrollbarWidth\s*:/.test(line)) {
        report(file, lineNo, 'scrollbar-width 只有 Chrome 121+ 认识，隐藏滚动条请用 .scrollbar-hide 类');
      }
      for (const [re, reason] of FORBIDDEN_CLASSES) {
        if (re.test(line)) report(file, lineNo, reason);
      }
    }
  });

  // styled-jsx 里的 CSS 不走 .css 文件，单独抽出来按 CSS 规则扫
  if (JS_EXTS.has(ext)) {
    const styleRe = /<style\s+jsx[^>]*>\s*\{`([\s\S]*?)`\}\s*<\/style>/g;
    let match;
    while ((match = styleRe.exec(text)) !== null) {
      const startLine = text.slice(0, match.index).split('\n').length;
      scanCssText(file, match[1], startLine, 'styled-jsx');
    }
  }
  if (CSS_EXTS.has(ext)) scanCssText(file, text, 1, 'css');
}

/** 按行套用 CSS 禁令；styled-jsx 需要把行号映射回 TSX。.css 文件与 styled-jsx 共用这一条通道，避免重复扫描。 */
function scanCssText(file, cssText, startLine, origin) {
  const suffix = origin === 'css' ? '' : `（${origin}）`;
  cssText.split('\n').forEach((line, index) => {
    if (/^\s*(?:\/\/|\*|\/\*)/.test(line)) return;
    for (const [re, reason] of FORBIDDEN_CSS) {
      if (re.test(line)) report(file, startLine + index, `${reason}${suffix}`);
    }
  });
  checkScrollbarWidth(file, cssText, startLine, origin);
}

/**
 * scrollbar-width 不能用全局禁令：globals.css 自己就合法使用（配套 ::-webkit-scrollbar
 * 兜底）。规则：每个声明 scrollbar-width 的选择器，必须在同一份 CSS 里有
 * `选择器::-webkit-scrollbar { display: none }`。
 */
function checkScrollbarWidth(file, cssText, startLine, origin) {
  const blockRe = /([^{}]+)\{([^{}]*)\}/g;
  let block;
  while ((block = blockRe.exec(cssText)) !== null) {
    if (!/scrollbar-width\s*:/.test(block[2])) continue;
    // 块匹配从上一个规则的 } 之后开始，会带上空白/换行，按选择器首字符定位行号
    const lead = block[1].length - block[1].trimStart().length;
    const lineNo = startLine + cssText.slice(0, block.index + lead).split('\n').length - 1;
    for (const raw of block[1].split(',')) {
      // 选择器前可能挂着注释（[^{}]+ 会一并吃掉），先剥掉再判
      const selector = raw.replace(/\/\*[\s\S]*?\*\//g, '').trim();
      if (!selector || selector.startsWith('@')) continue;
      const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const guarded = new RegExp(`${escaped}::-webkit-scrollbar\\s*\\{[^}]*display\\s*:\\s*none`);
      if (!guarded.test(cssText)) {
        report(
          file,
          lineNo,
          `${selector} 用了 scrollbar-width 但缺少 ${selector}::-webkit-scrollbar{display:none} 兜底（Chrome 108 不认前两者）——${origin}`,
        );
      }
    }
  }
}

/** 找出所有「不在带该特性的 @supports 块内」的出现位置（支持嵌套 @supports） */
function findUnguarded(css, needle) {
  const ranges = [];
  let idx = 0;
  while ((idx = css.indexOf('@supports', idx)) >= 0) {
    const brace = css.indexOf('{', idx);
    if (brace < 0) break;
    let depth = 1;
    let j = brace + 1;
    while (j < css.length && depth > 0) {
      if (css[j] === '{') depth += 1;
      else if (css[j] === '}') depth -= 1;
      j += 1;
    }
    if (css.slice(idx, brace).includes(needle)) ranges.push([idx, j]);
    idx += 8; // 继续找下一个，嵌套块也要登记
  }

  const hits = [];
  let k = -1;
  while ((k = css.indexOf(needle, k + 1)) >= 0) {
    if (!ranges.some(([start, end]) => k >= start && k < end)) {
      hits.push(css.slice(Math.max(0, k - 60), k + 60));
    }
  }
  return hits;
}

function findCssIn(dir) {
  if (!existsSync(dir)) return [];
  const found = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) found.push(...findCssIn(full));
    else if (entry.name.endsWith('.css')) found.push(full);
  }
  return found;
}

/**
 * 优先扫 .next（postbuild 刚生成的产物）；.next-runtime 可能是上次组装的旧副本，
 * 拿它做 postbuild 门禁会漏掉本次回归。
 */
function findBuiltCss() {
  const candidates = [
    path.join(ROOT, '.next/static/chunks'),
    path.join(ROOT, '.next-runtime/.next/static/chunks'),
  ];
  for (const dir of candidates) {
    const found = findCssIn(dir);
    if (found.length > 0) return found;
  }
  return [];
}

function scanBuiltCss(file) {
  const css = readFileSync(file, 'utf-8');
  const rel = path.relative(ROOT, file);

  for (const needle of ['color-mix(', 'lab(', 'oklch(', 'lch(', 'light-dark(']) {
    const hits = findUnguarded(css, needle);
    if (hits.length > 0) {
      violations.push(
        `${rel}  有 ${hits.length} 处未受 @supports 保护的 ${needle}（Chrome 108 会整条丢弃），例如：${hits[0]}`,
      );
    }
  }
  if (!css.includes('.scrollbar-hide::-webkit-scrollbar')) {
    violations.push(`${rel}  缺少 .scrollbar-hide 的 -webkit- 兜底，Chrome 108 隐藏不了滚动条`);
  }
  if (/-current(?:color)?\\\/\d{1,3}\{/.test(css)) {
    violations.push(`${rel}  仍在使用 currentColor 的透明度工具类，108 上会回退成实色`);
  }
  // 产物侧也要卡 scrollbar-width：Tailwind 后续可能生成裸声明，源码侧规则拦不到
  checkScrollbarWidth(file, css, 1, 'built-css');
}

// 1) 源码扫描
for (const dir of SRC_DIRS) {
  for (const file of walk(path.join(ROOT, dir))) {
    const ext = path.extname(file);
    if (JS_EXTS.has(ext) || CSS_EXTS.has(ext)) scanSourceFile(file);
  }
}

// 2) browserslist 必须显式声明（否则 Next 按 chrome 111 编译）
const pkg = JSON.parse(readFileSync(path.join(ROOT, 'package.json'), 'utf-8'));
if (!pkg.browserslist) {
  violations.push('package.json  缺少 browserslist，Next 会默认按 chrome 111 编译');
}

// 3) 产物扫描（可选）
if (WITH_DIST) {
  const cssFiles = findBuiltCss();
  if (cssFiles.length === 0) {
    violations.push('未找到构建产物 CSS，请先 npm run build（或去掉 --dist）');
  }
  cssFiles.forEach(scanBuiltCss);
}

if (violations.length > 0) {
  console.error('[chrome108] 发现不兼容 Chrome 108 的用法：');
  violations.forEach((item) => console.error('  - ' + item));
  process.exit(1);
}

console.log(
  `[chrome108] OK：源码 ${SRC_DIRS.join('/')} 无 Chrome>108 API/CSS${WITH_DIST ? '，产物 CSS 回退齐全' : ''}`,
);
