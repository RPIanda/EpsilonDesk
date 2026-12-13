/* ============================================================================
   edesk v2 · dom.js — 极小的 DOM 工具层
   铁律：一切文本走 textContent（h() 的 string 子节点即 textContent），
   全项目零 innerHTML（F1 静态扫描同款纪律）。
   ========================================================================== */

/** h('div.muted', {dataset:{state:'warn'}}, 'text', otherNode, ...)
 *  spec 支持 '.class' 简写与尾部 '[attr]' / '[attr=value]' 属性。 */
export function h(spec, props = null, ...children) {
  let head = String(spec);
  const bracketAttrs = [];
  head = head.replace(/\[([^\]]+)\]/g, (_, a) => { bracketAttrs.push(a); return ''; });
  const [tag, ...classes] = head.split('.');
  const el = document.createElement(tag || 'div');
  if (classes.length) el.className = classes.join(' ');
  for (const b of bracketAttrs) {
    const i = b.indexOf('=');
    if (i === -1) el.setAttribute(b, '');
    else el.setAttribute(b.slice(0, i), b.slice(i + 1).replace(/^["']|["']$/g, ''));
  }
  if (props && typeof props === 'object' && !Array.isArray(props) && !(props instanceof Node)) {
    const { dataset, attrs, style, class: extra, ...rest } = props;
    if (dataset) for (const [k, v] of Object.entries(dataset)) {
      if (v !== null && v !== undefined) el.dataset[k] = String(v);
    }
    if (attrs) for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === false) continue;
      if (v === true) el.setAttribute(k, ''); else el.setAttribute(k, String(v));
    }
    if (style) for (const [k, v] of Object.entries(style)) el.style.setProperty(camelToDash(k), String(v));
    if (extra) el.className = el.className ? `${el.className} ${extra}` : String(extra);
    for (const [k, v] of Object.entries(rest)) {
      if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined) el[k] = v;
    }
  } else if (props !== null && props !== undefined) {
    children.unshift(props);
  }
  for (const child of flatten(children)) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function flatten(list) {
  const out = [];
  for (const item of list) {
    if (Array.isArray(item)) out.push(...flatten(item));
    else out.push(item);
  }
  return out;
}

function camelToDash(name) {
  return name.replace(/[A-Z]/g, (m) => `-${m.toLowerCase()}`);
}

/** 清空并回填子节点。 */
export function replaceChildren_(el, ...children) {
  el.textContent = '';
  for (const child of flatten(children)) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

export function byId(id) {
  return document.getElementById(id);
}

/* ---- 数值格式化（全部电传风格：窄空格、tabular 友好） ------------------- */

const KIB = 1024;

/** 字节 → "1.9 GiB" / "812 MiB"；null/0 → '—'。 */
export function formatBytes(bytes, digits = 1) {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return '—';
  if (bytes >= KIB ** 3) return `${(bytes / KIB ** 3).toFixed(digits)} GiB`;
  if (bytes >= KIB ** 2) return `${(bytes / KIB ** 2).toFixed(0)} MiB`;
  if (bytes >= KIB) return `${(bytes / KIB).toFixed(0)} KiB`;
  return `${bytes} B`;
}

/** 秒 → "3d 04:11" / "04:11:09" / "9 分钟"。 */
export function formatUptime(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—';
  const s = Math.floor(seconds);
  const d = Math.floor(s / 86400);
  const hh = String(Math.floor((s % 86400) / 3600)).padStart(2, '0');
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
  const ss = String(s % 60).padStart(2, '0');
  if (d > 0) return `${d}d ${hh}:${mm}`;
  return `${hh}:${mm}:${ss}`;
}

/** 百分比 → 电报 bar：█ 已用 + ░ 空闲，固定 chars 列宽。 */
export function barText(percent, chars) {
  const p = Math.max(0, Math.min(100, Number(percent) || 0));
  const filled = Math.round((p / 100) * chars);
  return {
    fill: '\u2588'.repeat(filled),
    empty: '\u2591'.repeat(chars - filled),
  };
}

/** 电量/信号的 4 格块字符阶梯（0-100 → ▁▃▅█）。 */
export function stepped(percent, steps = ['\u2581', '\u2583', '\u2585', '\u2588']) {
  const p = Math.max(0, Math.min(100, Number(percent) || 0));
  return steps[Math.min(steps.length - 1, Math.floor((p / 100) * steps.length))];
}

/* ---- 状态符号表：与 tokens.css --sym-* 一字不差（DESIGN.md 五维配方） -- */
export const SYM = Object.freeze({
  normal: '\u25cf',   // ●
  active: '\u25b6',   // ▶
  warn: '\u25b2',     // ▲
  danger: '\u25a0',   // ■
  offline: '\u25cb',  // ○
  readonly: '\u25c7', // ◇
});

/** CSS 自定义属性读取（bar 列宽等布局常量由 token 层供给，不散落 magic number）。 */
export function cssNum(name, fallback) {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name);
  const n = Number(raw && raw.trim());
  return Number.isFinite(n) && n > 0 ? n : fallback;
}
