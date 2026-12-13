/* ============================================================================
   edesk v2 · adapt.js — 视口档位探测。

   只做一件事：把 <html data-viewport> 设成 compact / wide，规则来源是
   DESIGN.md §响应式 —— 宽度 ≤ 39.9375rem（639px）或高度极矮（横屏手机
   之下沿，≤ 30rem）判 compact。CSS 自身有媒体查询兜底，这里的 dataset
   是给 JS 消费方（岛档位、焦点策略）用的单一事实源。

   不做的事（v1 教训）：不探测 input 类型去改布局、不监听 orientation
   做重排动画；resize 去抖 150ms，仅跨档时写一次属性。
   -------------------------------------------------------------------------- */

const COMPACT_MAX_PX = 639;   // 39.9375rem @16px
const SHORT_MAX_PX = 480;     // 30rem：矮视口（横屏手机）也走 compact 底栏

let current = null;
const listeners = new Set();
let timer = null;

function evaluate() {
  const w = window.innerWidth || document.documentElement.clientWidth;
  const h = window.innerHeight || document.documentElement.clientHeight;
  const next = w <= COMPACT_MAX_PX || h <= SHORT_MAX_PX ? 'compact' : 'wide';
  if (next === current) return;
  current = next;
  document.documentElement.dataset.viewport = next;
  for (const fn of [...listeners]) fn(next);
}

export function viewport() {
  if (current === null) evaluate();
  return current;
}

/** 档位变化订阅；立即以当前档回调一次。 */
export function onViewport(fn) {
  listeners.add(fn);
  fn(viewport());
  return () => listeners.delete(fn);
}

export function startAdapt() {
  evaluate();
  window.addEventListener('resize', () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(evaluate, 150);
  }, { passive: true });
  window.addEventListener('orientationchange', () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(evaluate, 150);
  }, { passive: true });
}
