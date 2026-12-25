/* ============================================================================
   edesk v2 · term_fit.js — 小屏 TUI 最小网格的缩放计算（纯函数）。

   手机竖屏的终端净区只有 ~40 列（390px 视口、342px 窗宽、Monocraft 12px →
   8px/格）。btop 这类 TUI 在自身行列低于最小配置时会画「Terminal size too
   small」并停在那里（btop 默认 85×24；rig 80×26）。EpsilonDesk 不改窗口几何
   与列式布局，而是把这台终端的字号按比例缩小（term.js 的 --term-fit），让 PTY
   收到的最小行列装得下。本模块只回答「缩放系数该是多少」这一道算术，DOM 在
   term.js（syncFit）。

   判据在 tests/js/term_fit.test.mjs（node tests/js/term_fit.test.mjs）。
   ========================================================================== */

/** 缩放地板：再小就看不清，宁可让应用照旧报尺寸不足（也不会把字号算成 0）。 */
export const FIT_FLOOR = 0.25;

/**
 * @param {object} opt
 * @param {number} opt.capCols    当前字号下盒子装得下的列数（未缩放）
 * @param {number} opt.capRows    当前字号下盒子装得下的行数（未缩放）
 * @param {number} [opt.minCols]  应用要求的最小列数（0＝不要求）
 * @param {number} [opt.minRows]  应用要求的最小行数（0＝不要求）
 * @param {number} [opt.floor]    缩放地板（默认 FIT_FLOOR）
 * @returns {number} 1＝不缩；<1＝字号乘这个系数
 */
export function fitScaleFor({ capCols, capRows, minCols = 0, minRows = 0, floor = FIT_FLOOR } = {}) {
  const cc = Math.max(0, Number(capCols) || 0);
  const cr = Math.max(0, Number(capRows) || 0);
  const mc = Math.max(0, Number(minCols) || 0);
  const mr = Math.max(0, Number(minRows) || 0);
  const fl = Math.min(1, Math.max(0.05, Number(floor) || FIT_FLOOR));
  let s = 1;
  if (mc > 0 && cc < mc) s = Math.min(s, cc / mc);
  if (mr > 0 && cr < mr) s = Math.min(s, cr / mr);
  if (!(s > 0)) return 1;       // 盒子还量不到（cap=0）＝不缩，别把字号按 0 算
  return Math.max(fl, Math.min(1, s));
}
