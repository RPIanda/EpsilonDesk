// 启发式扫描：列出「被引用但既没在本文件定义、也不在已知全局/导入名单里」的标识符。
// 目的＝抓 ReferenceError 级的漏定义常量（node --check 抓不到）。
import fs from 'node:fs';

const GLOBALS = new Set([
  'Math', 'JSON', 'Object', 'Array', 'String', 'Number', 'Boolean', 'Set', 'Map', 'WeakMap', 'Promise',
  'Error', 'TypeError', 'RangeError', 'Date', 'RegExp', 'Symbol', 'Intl', 'NaN', 'Infinity', 'undefined',
  'globalThis', 'window', 'document', 'navigator', 'location', 'history', 'localStorage', 'sessionStorage',
  'console', 'fetch', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'requestAnimationFrame',
  'cancelAnimationFrame', 'AudioContext', 'webkitAudioContext', 'ResizeObserver', 'MutationObserver',
  'IntersectionObserver', 'Float32Array', 'Uint8Array', 'Uint8ClampedArray', 'Int32Array', 'ArrayBuffer',
  'URL', 'URLSearchParams', 'Blob', 'File', 'FileReader', 'FormData', 'Image', 'Audio', 'Event', 'CustomEvent',
  'KeyboardEvent', 'MouseEvent', 'PointerEvent', 'DragEvent', 'FocusEvent', 'DOMParser', 'XMLHttpRequest',
  'indexedDB', 'IDBKeyRange', 'matchMedia', 'getComputedStyle', 'structuredClone', 'crypto', 'performance',
  'encodeURI', 'encodeURIComponent', 'decodeURI', 'decodeURIComponent', 'parseInt', 'parseFloat', 'isNaN',
  'isFinite', 'AbortController', 'TextEncoder', 'TextDecoder', 'queueMicrotask', 'Path2D', 'DOMRect',
  'HTMLElement', 'HTMLInputElement', 'Node', 'Range', 'Selection', 'ResizeObserverEntry', 'localStorage',
  'MASKED',   // 下面 method-shorthand 遮蔽正则的占位符，不是真标识符
]);

const file = process.argv[2];
const src = fs.readFileSync(file, 'utf8');

// 1) 收集「定义面」：const/let/var/function/class/参数/import 具名/解构/对象解构
const defined = new Set();
const defs = [
  /\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)/g,
  /\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)/g,
  /\bclass\s+([A-Za-z_$][\w$]*)/g,
  /\bimport\s+(?:\*\s+as\s+([\w$]+)|\{([^}]*)\}|([\w$]+))/g,
];
for (const re of defs) {
  for (const m of src.matchAll(re)) {
    if (m[1]) defined.add(m[1].trim());
    if (m[2]) m[2].split(',').forEach((p) => defined.add(p.trim().split(/\s+as\s+/).pop()));
    if (m[3]) defined.add(m[3]);
  }
}
// 多声明符 const A = 1, B = 2;
for (const m of src.matchAll(/^\s*(?:const|let|var)\s+(.*)$/gm)) {
  let part = m[1];
  if (/^[{(]/.test(part)) continue;      // 解构另行处理
  part.split(',').forEach((p) => {
    const t = p.trim().match(/^([A-Za-z_$][\w$]*)/);
    if (t) defined.add(t[1]);
  });
}
// 解构 const { a, b: c } = ...
for (const m of src.matchAll(/\b(?:const|let|var)\s*\{([^}]*)\}\s*=/g)) {
  m[1].split(',').forEach((p) => {
    const t = p.trim();
    if (!t) return;
    defined.add(t.includes(':') ? t.split(':')[1].trim() : t);
  });
}
// 函数参数（含解构与默认值）
// 参数表按逗号切之前必须先看嵌套深度：`{ ctx, openApp, shellItems }` 这种解构参数
// 直接 split(',') 会切成 `{ ctx` / `openApp` / `shellItems }`，末位带着 ` }` 过不了
// 标识符正则 → 明明定义了却被报 SUSPECT（2026-11-15 deskitems.js 实测）。
for (const m of src.matchAll(/\b(?:function\s*\*?[\w$]*\s*)?\(([^)]*)\)\s*(?:=>|\{)/g)) {
  const parts = [];
  let depth = 0, cur = '';
  for (const ch of m[1]) {
    if (ch === '{' || ch === '[' || ch === '(') { depth += 1; cur += ch; continue; }
    if (ch === '}' || ch === ']' || ch === ')') { depth -= 1; cur += ch; continue; }
    if (ch === ',' && depth === 0) { parts.push(cur); cur = ''; continue; }
    cur += ch;
  }
  if (cur.trim()) parts.push(cur);
  parts.forEach((p) => {
    let t = p.trim();
    if (!t) return;
    t = t.split('=')[0].trim();
    t = t.replace(/^\.\.\./, '');
    if (t.startsWith('{') || t.startsWith('[')) {
      const inner = t.replace(/^[{[]/, '').replace(/[}\]]$/, '');
      inner.split(',').forEach((q) => {
        const u = q.trim().split(':')[0].trim().replace(/^\.\.\./, '');
        if (u) defined.add(u);
      });
    } else if (/^[A-Za-z_$][\w$]*$/.test(t)) defined.add(t);
  });
}
// 箭头单参 x => ...
for (const m of src.matchAll(/(?:^|[^\w$.])([A-Za-z_$][\w$]*)\s*=>/g)) defined.add(m[1]);
// 解构参数带默认箭头值：`createScrollBand({ onFocus = () => {}, onClose = () => {} })`。
// 上面参数表那条正则的 `[^)]*` 会在第一个 ')' 处截断（默认值自带括号），于是这类
// 形参一个都登记不上 → 引用处被报 SUSPECT（2026-11-15 scroll_band.js 实测）。
// `name = (…) =>` 右侧永远是赋值目标，直接登记不会认错。
for (const m of src.matchAll(/[{,]\s*([A-Za-z_$][\w$]*)\s*=\s*\([^)]*\)\s*=>/g)) defined.add(m[1]);
// catch (e)
for (const m of src.matchAll(/catch\s*\(\s*([A-Za-z_$][\w$]*)/g)) defined.add(m[1]);
// for (const x of ...) 已被 const 规则覆盖
// 对象字面量里的 key: value —— key 不是定义，跳过
// 标签/属性访问剔除在引用面处理

// 2) 引用面：去掉字符串/模板/注释后再找大写常量
// 去内容必须**保行数**：块注释与多行模板原来被整体换成一个空格/一对反引号，
// 于是报出来的行号比真实位置靠前（2026-11-15 实测 scroll_band.js 的 519 行报成 466），
// 逐行核对时会被误导。这里改成「非换行字符换空格」，内容一样进不了标识符正则。
const blank = (s) => s.replace(/[^\n]/g, ' ');
const stripped = src
  .replace(/\/\*[\s\S]*?\*\//g, blank)
  .replace(/(^|[^:])\/\/[^\n]*/g, '$1  ')
  .replace(/`(?:\\[\s\S]|[^`\\])*`/g, blank)
  .replace(/'(?:\\.|[^'\\\n])*'/g, "''")
  .replace(/"(?:\\.|[^"\\\n])*"/g, '""')
  .replace(/\/(?:\\.|\[[^\]\n]*\]|[^/\\\n])+\/[gimsuy]*/g, '/RX/')
  // 对象字面量里的方法定义（activate() { ）与访问器（get focused() { ）不是引用
  .replace(/^\s{2,}(?:(?:async|get|set)\s+)?[\w$]+\([^)]*\)\s*\{/gm, '  MASKED(');

const missing = new Map();
for (const m of stripped.matchAll(/(^|[^\w$.])([A-Z][A-Z0-9_$]{2,})(?![\w$])/g)) {
  const id = m[2];
  if (GLOBALS.has(id) || defined.has(id)) continue;
  const line = stripped.slice(0, m.index).split('\n').length;
  if (!missing.has(id)) missing.set(id, []);
  missing.get(id).push(line);
}
// 也查全小写但明显是函数调用的漏定义：形如 foo( 且 foo 未定义、前面无点
for (const m of stripped.matchAll(/(^|[^\w$.'"])([a-z$][\w$]*)\s*\(/g)) {
  const id = m[2];
  if (defined.has(id) || GLOBALS.has(id)) continue;
  if (['if', 'for', 'while', 'switch', 'catch', 'return', 'typeof', 'function', 'of', 'in', 'do', 'else', 'await', 'new', 'case', 'void', 'delete', 'instanceof',
    // `addEventListener('click', async () => …)` 里的 async 是修饰符，不是调用：
    // 匿名 async 箭头没有名字可登记，早先会被报成 async() 漏定义（island.js 三处）。
    'async',
    // 语言构造，不是「漏定义的函数」：动态 import() 是本仓表面板懒加载的正道
    // （term-full.js 的 Git|Files 抽屉），bare `import` 只在 import() 里以调用形态出现。
    'import', 'export', 'super', 'yield', 'throw'].includes(id)) continue;
  const line = stripped.slice(0, m.index).split('\n').length;
  if (!missing.has(id + '()')) missing.set(id + '()', []);
  missing.get(id + '()').push(line);
}
if (!missing.size) {
  console.log(`CLEAN ${file}`);
} else {
  console.log(`SUSPECT ${file}`);
  for (const [k, v] of [...missing].sort()) console.log(`  ${k}  @ ${[...new Set(v)].join(',')}`);
}
