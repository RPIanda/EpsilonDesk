/* ============================================================================
   edesk v2 · virt_list.js — 等高虚拟列表的纯几何（零 DOM）
   批〇三 B10：回滚区曾经每帧全量重建（2000 行 = 2000 个 div + 若干 span），
   `seq 1 200000` 一滚就掉帧。这里只回答三件事：该渲染哪几行、上下各垫多少像素、
   某一行的顶端在哪。Files（F10）与 Git（G4）共用同一套算法，故独立成模块。

   前提（诚实边界）：**行等高**。终端回滚区在 B2 重折后每行就是一条视觉行，
   等高成立；DOM 侧不许再折（`.term__scroll .term__line { white-space: pre }`），
   否则垫高与行号就对不上。变高列表（文件行有缩略图那种）不归本模块管。
   ========================================================================== */

const trunc = (n) => Math.max(0, Math.trunc(Number(n) || 0));
const num = (n, dflt = 0) => { const v = Number(n); return Number.isFinite(v) ? v : dflt; };

/** 该渲染的第几行到第几行（左闭右开）。
 *  @param total     总行数
 *  @param scrollTop 滚动容器已滚过的像素
 *  @param viewport  可视区高度（像素）
 *  @param rowH      单行高度（像素，必须 > 0）
 *  @param buffer    视口上下各多渲染几行（防快速滚动露白）
 *  @param maxRows   渲染行数硬顶（判据里的「DOM ≤N」）
 *  缓冲与硬顶冲突时**先保视口**：宁可上下露白也不许把眼前的内容裁掉。 */
export function windowFor(opts) {
  const o = opts || {};
  const rh = num(o.rowH, 1) > 0 ? num(o.rowH, 1) : 1;
  const tot = trunc(o.total);
  if (!tot) return { first: 0, last: 0 };
  const visible = Math.max(1, Math.ceil(Math.max(0, num(o.viewport)) / rh) + 1);
  const buf = trunc(o.buffer);
  // maxRows 缺省/非正 = 不设顶（别把它当 1，那会把缓冲整个裁没）
  const capRaw = Number(o.maxRows);
  const cap = Number.isFinite(capRaw) && capRaw > 0 ? Math.trunc(capRaw) : Infinity;
  const span = Math.min(visible + 2 * buf, Math.max(visible, Math.min(cap, tot)));
  const half = Math.trunc((span - visible) / 2);
  let first = Math.floor(Math.max(0, num(o.scrollTop)) / rh) - half;
  if (first > tot - span) first = Math.max(0, tot - span);
  if (first < 0) first = 0;
  return { first, last: Math.min(tot, first + span) };
}

/** 窗口外的行用什么垫住：上垫 top、下垫 bottom（像素）。
 *  垫高走 CSS 自定义属性（W-1.3：几何不许写成内联样式之外的第二套真值）。 */
export function spacersFor(opts) {
  const o = opts || {};
  const rh = num(o.rowH, 1) > 0 ? num(o.rowH, 1) : 1;
  const tot = trunc(o.total);
  const { first, last } = windowFor({ ...o, total: tot });
  return { top: first * rh, bottom: Math.max(0, tot - last) * rh };
}

/** 第 idx 行的顶端相对内容原点在哪（像素）。负数与越界都钳进 [0, total*rowH]。 */
export function rowTop(opts, idx) {
  const o = opts || {};
  const rh = num(o.rowH, 1) > 0 ? num(o.rowH, 1) : 1;
  const tot = trunc(o.total);
  const i = Math.min(Math.max(trunc(idx), 0), Math.max(0, tot - 1));
  return i * rh;
}

/** 把第 idx 行滚到视口中间（顶到头/到尾由调用方或浏览器钳，这里不假装有边界）。 */
export function centerOn(opts, idx) {
  const o = opts || {};
  const viewport = Math.max(0, num(o.viewport));
  return Math.max(0, rowTop(o, idx) - Math.round(viewport / 2));
}
