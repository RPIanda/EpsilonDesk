/* ============================================================================
   edesk v2 · ely-settings.js — 后端设置真值 → 终端观感的**落地层**。

   2026-12-05 用户口径「终端设置，我觉得吧，把它删掉。不太符合这个主题」：
   那一族设置面（齿轮 ⚙、Ctrl+, 浮层、两栏设置窗、主题卡阵、滑块/开关/键位表页）
   连同 ely-settings.css 整块退役，本文件只剩**读与刷**两件事：
     · 读：GET /ely/settings → 内存快照（后端是唯一真值源，绝不本地改写）；
     · 刷：把快照挂到 <html> 与终端台子上，色与度量全部由 CSS 级联消费。
   要改主题/字号/透明度：在主机侧改 Ely 自己的配置（一条命令，任意目录跑一次即
   生效），应用窗口里不再摆输入框——与 2026-11-21 那条框架窗口径同一条理。

   量程/默认值不在这里重写——它们住在 src/edesk/backends/ely_settings.py
   （= 上游 src/settings/mod.rs:88–123），本页只读后端回的真值。

   红线照旧：零 innerHTML；JS 一个色值都不写（W-0）——色由 data-ely-theme 从
   ely-theme.css 级联下来；连续量只写 CSS 自定义属性（W-1.3）。
   -------------------------------------------------------------------------- */

import * as api from './api.js';

/* ---- 与后端同一套枚举（ely_settings.py 的 CURSOR_STYLES） ----------------- */
const CURSOR_STYLES = [
  ['block', 'Block'], ['bar', 'Bar'], ['underline', 'Underline'], ['hollow', 'Hollow'],
];

/* ---- 读侧状态：后端真值的内存副本，绝不本地改写 ---------------------------- */
let snapshot = null;      // settings.settings
const watchers = new Set();

/* 「真值这一趟跑完了没有」（2026-12-06 批次 D）。
   终端的字号/行高/padding/字体族来自这里，而 GET /ely/settings 是异步的：
   抢在它落地前开 PTY，排版用的是回退字体 + CSS 默认行高。实测 1280×800 的窗里
   首帧发出 term.open 134×33，1.5s 后真值落地才 term.resize 到 137×42——
   那 1.5 秒里 TUI 按 33 行排版，用户看到的就是「占不满、下面一大片空白」。
   所以 term.js 需要一枚「等一次真值」的判据，而不是等订阅回调碰巧先来。
   注意：兑现＝「这一趟读完了」，不等于「读到了」——后端没上线时 snapshot 为 null
   也照样兑现，否则终端永远开不了会话（宁可按默认度量开，也别把人关在门外）。 */
let settled = false;
const settling = [];
let inflight = null;

/** 订阅「设置变了」；返回退订函数。终端观感走这条拿真值。 */
export function onElySettings(fn) {
  watchers.add(fn);
  return () => watchers.delete(fn);
}

function notify() {
  paintGlobal();
  /* 顺序即判据（2026-12-06 批次 D）：先把 --term-* 写进 DOM，再广播。
     以前广播在前、落地在后，于是所有订阅者（终端的量尺、tab 栏）拿到的都是
     「真值已知但样式未改」的中间态，量出来的还是回退度量的那组数——
     实测正是 term.open 134×33 拖到 1.5s 后才 resize 的根因。 */
  paintLooks();
  for (const fn of [...watchers]) {
    try { fn(snapshot); } catch { /* 订阅者自己崩，不许带走观感刷新 */ }
  }
  if (!settled) {
    settled = true;
    const waiters = settling.splice(0, settling.length);
    for (const resolve of waiters) { try { resolve(snapshot); } catch { /* 同上 */ } }
  }
}

/* 需要吃 --term-* 的那几块台子（term-tabs 的 stage）。注册在这里而不是各自刷，
   是为了让「刷」这件事只有一个时机、且早于任何「真值到了」的通知。 */
const lookTargets = new Set();

function paintLooks() {
  for (const el of [...lookTargets]) {
    try { applyElyLook(el, snapshot); } catch { /* 单块台子崩，不带走其余观感 */ }
  }
}

/** 挂一块台子到观感落地表：立刻按内存真值刷一次，没读过就去读。返回退订函数。 */
export function mountElyLook(el) {
  lookTargets.add(el);
  if (snapshot) applyElyLook(el, snapshot);
  refresh();
  return () => lookTargets.delete(el);
}

/* 主题全局生效（用户口径 2026-11-21「主题是全局生效的，所有的都生效」）：
   data-ely-theme 除了挂在终端台子上，还挂一次到 <html>——ely-theme.css 头注早就
   写明「挂在 <html> 上＝全局」，那一族 --ely-* 从这里往下继承，窗口壳与标题栏
   才吃得到同一套底色。JS 依旧一个色值都不写。 */
function paintGlobal() {
  if (typeof document === 'undefined') return;
  /* 读不到后端真值时**什么都不做**（2026-12-06）：applyElyTheme(el, null) 会摘掉
     data-ely-theme，而首帧的那枚属性是服务端在发文档时就写进去的（api/static.py
     的 _document），摘掉＝桌面从主题色掉回纸白＝用户投诉的「先米白再刷成 Tokyo
     Night」。没有新真值，就不该动已有真值。 */
  if (!snapshot) return;
  applyElyTheme(document.documentElement, snapshot);
}

async function refresh() {
  if (inflight) return inflight;   // 去重：终端为等真值自己发起的一次，与观感落地那次合流
  inflight = (async () => {
    try {
      snapshot = (await api.elySettings()).settings;
    } catch { /* 后端没上线/读不到：保持我方默认观感，不猜一份假设置 */ }
    notify();
    return snapshot;
  })().finally(() => { inflight = null; });
  return inflight;
}

/** 等「后端真值这一趟读完」，兑现值 = 读到的 settings（读不到为 null）。见 settled 注。 */
export function whenElyLookSettled() {
  if (settled) return Promise.resolve(snapshot);
  const p = new Promise((resolve) => settling.push(resolve));
  refresh();
  return p;
}

export function prefersDark() {
  return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
}

/** 把设置应用到某个元素：挂 data-ely-theme，那一族色就由 ely-theme.css 接管。
   主题 id 在 CSS 里不存在时照挂——那条规则不存在，元素保持我方现有 token，
   属于诚实降级，不是画了个假色。 */
export function applyElyTheme(el, settings) {
  if (!settings) { el.removeAttribute('data-ely-theme'); return null; }
  const id = settings.dark_theme && prefersDark() ? settings.dark_theme : settings.theme;
  if (el.dataset.elyTheme !== id) el.dataset.elyTheme = id;
  return id;
}

/* ---- 观感落地（E 包 E5）：把设置真值交给**真终端** -------------------------
   纪律与 ely-theme.css 同一条：JS 一个色值都不写。
     · 配色 = data-ely-theme 挂上台子，那一族 --ely-* 与 --t-0..15 由 CSS 级联下来
       （ANSI 色就是这么换血的，不是 JS 挑色）；
     · 连续量 = 数字写进 --term-* 自定义属性，components.css 消费；
     · 枚举量 = data-term-* 属性，属性选择器消费（规则在 term-full.css）。
   ⚠️ 红线待拍板（不擅自扩清单）：--term-* 走 style.setProperty，属内联自定义属性，
   docs/standards/window-css.md:48–64 的豁免清单标「固定，不扩」，里面只有
   slider 的 --p 与光标的 --cur-x/y/w。同类（数字＝数据）但没这条，等批复回填。 */

/* 字体族**不再由 JS 拼**（2026-12-12 用户口径「单一来源、一处声明；不要保留只有某个
   主题才生效的字体变量」）：族名与栈序住在 assets/themes/<id>/theme.json，生成到
   theme-package.css 的 :root 段（--term-font / --term-font-cjk / --term-font-grid /
   --font-mono / --font-ui / --font-cjk）。以前这里从设置里读 font_family 拼一条内联栈，
   等于第二个来源：设置文件里那一格和主题包里那一格能各说各话，实测就出现过
   「主题写 Monocraft、设置留 JetBrains Mono」——页面吃到的是后者。

   字号/行高/连字（--term-size / --term-lh / --term-ligatures）同属那一段主题声明，
   所以**先看主题层要多少，主题层没到货才退到设置里那格**（老状态文件、或没挂包的机器）。
   白话：真值只住 theme.json；这里只是把同一份数搬到终端台子上，不再是第二个能改它的地方。 */

const num = (v, fallback) => (Number.isFinite(Number(v)) && String(v).trim() !== '' ? Number(v) : fallback);

/** 主题层（:root）声明的那一格；没挂 theme-package.css 时回空串＝没有意见。 */
function themeVar(name) {
  if (!document.documentElement || !window.getComputedStyle) return '';
  try {
    return String(getComputedStyle(document.documentElement).getPropertyValue(name) || '').trim();
  } catch (err) {
    return '';                     //  detached 元素之类的怪状态：当主题层没说话
  }
}

export function applyElyLook(el, s) {
  if (!el || !s) return null;
  const id = applyElyTheme(el, s);
  const size = themeVar('--term-size') || `${num(s.font_size, 14)}px`;
  const lh = themeVar('--term-lh') || String(num(s.line_height, 1.4));
  el.style.setProperty('--term-size', size);
  el.style.setProperty('--term-lh', lh);
  el.style.setProperty('--term-pad-x', `${num(s.padding_x, 8)}px`);
  el.style.setProperty('--term-pad-y', `${num(s.padding_y, 8)}px`);
  el.style.setProperty('--term-opacity', `${Math.round(num(s.background_opacity, 1) * 100)}%`);
  el.dataset.termCursor = CURSOR_STYLES.some(([v]) => v === s.cursor_style) ? s.cursor_style : 'block';
  el.dataset.termBlink = String(!!s.cursor_blink);
  const lig = themeVar('--term-ligatures');
  el.dataset.termLigatures = lig ? String(lig === 'normal') : String(!!s.ligatures);
  /* background_blur 故意**不落地**：规格说明 v1.0 第八章「终端内使用玻璃质感＝不做」
     （玻璃只允许在浮层与 Overview 边框）。上游有这个开关，本机不生效，
     不静默吞掉，也不拿它给代码区糊一层磨砂。 */
  return id;
}

/** 首帧就要有观感：终端起来时挂表并读一次真值，兑现时样式已落地。 */
export async function applyElyLookNow(el) {
  mountElyLook(el);
  return whenElyLookSettled();
}
