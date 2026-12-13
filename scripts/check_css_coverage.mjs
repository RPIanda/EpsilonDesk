// W-0 全覆盖纪律对账（批十五后 2026-09-27 转正）：JS/HTML 使用的每个类名必须
// 在 web/desk/css 全局层有登记规则；每新增 App 验收时跑一次：node scripts/check_css_coverage.mjs
// 「使用了但全局 CSS 无登记」必须为 0；孤立侧含状态变体噪声，人工过目即可。
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

// 路径从脚本自身位置推导：Windows 开发机与 WSL 运行副本都能直接跑（登记验收不挑机器）
const ROOT = new URL('../web/desk/', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const cssFiles = readdirSync(join(ROOT, 'css')).filter((f) => f.endsWith('.css'));
const jsFiles = readdirSync(join(ROOT, 'js')).filter((f) => f.endsWith('.js'));

// ---- CSS 侧：所有 .class 选择器 token ----
const cssDefined = new Set();
for (const f of cssFiles) {
  let src = readFileSync(join(ROOT, 'css', f), 'utf8');
  src = src.replace(/\/\*[\s\S]*?\*\//g, '');           // 去注释
  for (const m of src.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)) cssDefined.add(m[1]);
}

// ---- JS/HTML 侧：类名出现点 ----
const used = new Map(); // class -> Set(file)
function note(cls, file, dyn) {
  if (!cls || /^\d/.test(cls)) return;
  if (!used.has(cls)) used.set(cls, new Set());
  used.get(cls).add(file + (dyn ? ' (dyn)' : ''));
}
const IGNORE = new Set(['hidden', 'open', 'checked']); // 全局属性/无害词

for (const f of jsFiles) {
  if (f === 'boot-art-data.js' || f === 'icons.js') continue; // 纯数据
  const src = readFileSync(join(ROOT, 'js', f), 'utf8');
  // h('div.a.b[..]', ...) / h('i.term__cur') 选择器串
  for (const m of src.matchAll(/h\(\s*'([a-zA-Z][\w-]*(?:\.[\w-]+)+[^']*)'/g)) {
    const sel = m[1].split(/\[/)[0];
    for (const part of sel.split('.').slice(1)) note(part, f);
  }
  // class: 'a b' / class: `a b` / className = 'a b'
  for (const m of src.matchAll(/(?:class|className)\s*[:=]\s*'([^']*)'/g)) {
    for (const c of m[1].split(/\s+/)) note(c, f);
  }
  for (const m of src.matchAll(/(?:class|className)\s*[:=]\s*`([^`]*)`/g)) {
    const dyn = m[1].includes('${');
    for (let c of m[1].split(/\s+/)) {
      if (!c) continue;
      if (c.includes('${')) { note(c.replace(/\$\{[\s\S]*$/, ''), f, true); continue; }
      note(c, f, dyn);
    }
  }
  // classList.add/remove/toggle('a', ...) 与 addClass 多参
  for (const m of src.matchAll(/classList\.(?:add|remove|toggle)\(\s*((?:'[\w-]+'(?:,\s*)?)+)\)/g)) {
    for (const q of m[1].matchAll(/'([\w-]+)'/g)) note(q[1], f);
  }
  // 模板类名数组 join：notice--warn 之类已在 className 模板里覆盖
}
const html = readFileSync(join(ROOT, 'index.html'), 'utf8');
for (const m of html.matchAll(/class="([^"]*)"/g)) {
  for (const c of m[1].split(/\s+/)) note(c, 'index.html');
}

// ---- 报告：JS/HTML 用了但 CSS 无规则 ----
const missing = [];
for (const [cls, files] of used) {
  if (IGNORE.has(cls)) continue;
  const isDyn = [...files].some((f) => f.endsWith('(dyn)'));
  // 动态前缀（如 t-fg-、notice--）：前缀在 CSS 里以完整名出现的放行
  if (cssDefined.has(cls)) continue;
  missing.push([cls, [...files].join(', '), isDyn]);
}
missing.sort((a, b) => a[0].localeCompare(b[0]));
console.log(`CSS 登记类名: ${cssDefined.size} ｜ JS/HTML 使用类名: ${used.size}`);
console.log(`\n== 使用了但全局 CSS 无登记 (${missing.length}) ==`);
for (const [c, f, d] of missing) console.log(`  ${c}${d ? ' [动态]' : ''}  <- ${f}`);

// ---- 报告：CSS 登记了但从未使用（孤立规则，剔除动态前缀命中） ----
const usedKeys = new Set(used.keys());
const orphans = [...cssDefined].filter((c) => {
  if (usedKeys.has(c)) return false;
  // 动态拼接名（t-fg-N/t-bg-N/data 驱动）：JS 里以 `t-fg-` 前缀出现即算有使用方
  for (const u of usedKeys) if (u.endsWith('-') && c.startsWith(u)) return false;
  return !/^(?:is-|has-|no-)/.test(c) || true;
});
console.log(`\n== CSS 登记但未检索到使用方 (${orphans.length})，含 media/状态变体噪声，仅列前 60 ==`);
for (const c of orphans.slice(0, 60)) console.log(`  .${c}`);
