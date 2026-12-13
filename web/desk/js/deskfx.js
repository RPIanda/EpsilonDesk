/* ============================================================================
   edesk v2 · deskfx.js — 桌面壁纸层「像素原野」（2026-09-24 视觉大改）。

   一块铺满桌面表的 <canvas>：
   1. 静态层：居中放大的像素 EPSILON 大字——位图与色阶直接 import
      hero-art.mjs（HERO_ART 81×13 / HERO_RAMP 六档），素材原样复用零改绘，
      与 splash 幕 E 同一数据源（1px 格线底纹 2026-09-24 用户批注撤除）；
   2. 鼠标像素场（P3 docx 收敛）：光标在壁纸上移动时，周边格子被点亮——
      影响区只允许「以指针格为中心、直径 5 格的圆」（欧氏距 ≤2.5 格），
      逐格哈希打散（约五成半参与，松散不成实心块）；纸面格向夜色压暗，
      扫过大字时字面格**反色**（深→亮字 #c0caf5——docx 禁白色炫光，
      不再向纯白反转；浅→紫罗兰），反色幅度封顶不泛白；
   3. 环境微跳**整体撤除**（2026-09-25 docx：禁高频闪烁），帧只随指针动。

   性能闸门（320MB / WebKitGTK）：静态层预烘焙进离屏 canvas，每帧只
   drawImage + 光标邻域 ≤25 格；空闲 1.2s 停 rAF；dpr 上限 1.5；
   鼠标在窗口上（事件目标命中 .window）完全不触发；帧开关由 runtime.js 总线
   策略裁决（非 ACTIVE 即停 rAF，取代旧 visibilitychange 直连）；
   prefers-reduced-motion → 只画静态层，零动效。

   ★ 2026-11-14 用户批复换照片壁纸，像素场退场（见下面的 PIXEL_FIELD_ENABLED）：
     桌面底改由 index.html 静态声明的 .desk__wall（一层两幅同图：底图 cover+模糊、
     前图 contain 全显）承担，素材
     web/desk/assets/wallpaper-dusk-rail.jpg（用户提供，1915×821 黄昏铁路插画），
     铺法与 z 序在 desktop.css。格子场与照片叠在一处读着脏，故默认不再挂载。
     本文件与 ./assets/hero-art.mjs 一字未删——开关改回 true 即原样复活。
   -------------------------------------------------------------------------- */

import { HERO_ART, HERO_RAMP, HERO_ROWS, HERO_COLS } from './assets/hero-art.mjs';
import { register } from './runtime.js';
import { RuntimeState } from './liveness.js';   // 与 media.js 同族引入法：runtime.js 不再导出 RuntimeState

/* ---- 退役闸门 --------------------------------------------------------------
   2026-11-14 用户批复换照片壁纸，像素场退场。原话：「我给你一个壁纸，把它替换掉。」
   桌面底换成 web/desk/assets/wallpaper-dusk-rail.jpg 那张照片（独立于 .desk__surface
   的底层 <img>，规格说明 v1.0 第六章要求 Overview 时壁纸「留在其后且不动」）。
   像素格子压在照片上会读脏，所以关掉挂载：下面的实现与 ./assets/hero-art.mjs 素材
   全部原样保留，改回 true 即恢复居中大字 + 鼠标点亮格子，注册处（desktop.js 的
   createDeskFx(surface) 一行）不用动。文件不删＝退路不封。 */
const PIXEL_FIELD_ENABLED = false;

const IDLE_MS = 1200;        // 无移动即停场
const TRAIL_R = 2.5;         // 圆域半径（格）：直径 5——docx 上限，不得超出
const DEAD_R = 1.2;          // 中心静默半径（治末端抖动），环带权重自此起算
const DENSITY = 0.55;        // 哈希参与密度：越大越实心
const HERO_TINT = 0.55;      // 大字反色幅度：权重满格时的混色上限，1 = 冲到底（泛白）

function hash2(x, y) {
  let n = (x * 374761393 + y * 668265263) | 0;
  n = ((n ^ (n >>> 13)) * 1274126177) | 0;
  return ((n ^ (n >>> 16)) >>> 0) / 4294967295;
}

/** 读 CSS token 当前值（桌面亮色层生效后的 --c-* ）。 */
function tokenColor(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

/** hex → [r,g,b]。支持 #rgb / #rrggbb。 */
function hexRgb(hex) {
  const c = String(hex).replace('#', '');
  const s = c.length === 3 ? c.split('').map((x) => x + x).join('') : c;
  const n = parseInt(s, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));

const DEEP_PURPLE = hexRgb(HERO_RAMP[2]);   // HERO_RAMP 第 3 档：浅色档的反转目标

export function createDeskFx(surface) {
  /* 闸门（2026-11-14 像素场退场）：关着就返回一个与真身同形的空壳——
     零 canvas、零监听、零 rAF，desktop.js 的 fx.refresh()/fx.destroy() 两处调用点
     一行不改也不报错。开回 PIXEL_FIELD_ENABLED=true 即恢复下面整套实现。 */
  if (!PIXEL_FIELD_ENABLED) return { refresh: () => {}, destroy: () => {} };

  const canvas = document.createElement('canvas');
  canvas.className = 'desk__fx';
  canvas.setAttribute('aria-hidden', 'true');
  surface.insertBefore(canvas, surface.firstChild);
  const ctx2d = canvas.getContext('2d');
  if (!ctx2d) return { destroy() {} };

  const off = document.createElement('canvas');       // 静态层预烘焙
  const offCtx = off.getContext('2d');

  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;

  let cell = 10;            // 格边长（CSS px）
  let cols = 0, rows = 0;
  let heroX0 = 0, heroY0 = 0, heroX1 = 0, heroY1 = 0;
  let heroGrid = null;      // Uint8Array: 0 空 / 1..6 = ramp 档+1
  let ink = [26, 27, 38];
  let paper = [192, 202, 245];   // 深色档反转目标 = Tokyo Night 亮字（docx：禁白色炫光）
  let dpr = 1;

  const cursor = { x: -999, y: -999, active: false, lastMove: 0 };
  let raf = 0, idleTimer = 0;

  function setup() {
    const r = surface.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return;
    dpr = Math.min(1.5, window.devicePixelRatio || 1);
    canvas.width = Math.round(r.width * dpr);
    canvas.height = Math.round(r.height * dpr);
    off.width = canvas.width;
    off.height = canvas.height;
    cols = Math.ceil(r.width / cell);
    rows = Math.ceil(r.height / cell);
    ink = hexRgb(tokenColor('--c-bg', '#1a1b26'));
    paper = hexRgb(tokenColor('--c-ink', '#c0caf5'));

    // 大字随屏宽缩放：占宽 ≤90%，格边 4~16px（用户批注：静态格线撤掉，
    // 只留鼠标点亮的方格——"就那个方格才是有的"）
    const want = Math.max(4, Math.min(16, Math.floor((r.width * 0.9) / HERO_COLS)));
    cell = want;
    cols = Math.ceil(r.width / cell);
    rows = Math.ceil(r.height / cell);
    const hw = HERO_COLS * cell, hh = HERO_ROWS * cell;
    heroX0 = Math.round((r.width - hw) / 2 / cell) * cell;
    heroY0 = Math.round((r.height - hh) / 2 / cell) * cell;
    heroX1 = heroX0 + hw;
    heroY1 = heroY0 + hh;

    heroGrid = new Uint8Array(cols * rows);
    for (let i = 0; i < HERO_ROWS; i += 1) {
      const step = Math.min(HERO_RAMP.length - 1, Math.floor((i * HERO_RAMP.length) / HERO_ROWS));
      const gy = Math.floor(heroY0 / cell) + i;
      for (let j = 0; j < HERO_COLS; j += 1) {
        if (HERO_ART[i][j] !== ' ') {
          const gx = Math.floor(heroX0 / cell) + j;
          if (gx >= 0 && gx < cols && gy >= 0 && gy < rows) heroGrid[gy * cols + gx] = step + 1;
        }
      }
    }
    bakeStatic(r);
    paint(r);
  }

  function bakeStatic(r) {
    offCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    offCtx.clearRect(0, 0, r.width, r.height);
    // HERO 大字：色阶直取 hero-art.mjs，行 i → ramp[floor(i*6/13)]（与 splash 同规则）
    // 静态格线已撤（2026-09-24 用户批注：切分线太显眼，只留鼠标点亮的方格）
    for (let gy = 0; gy < rows; gy += 1) {
      for (let gx = 0; gx < cols; gx += 1) {
        const step = heroGrid[gy * cols + gx];
        if (!step) continue;
        offCtx.fillStyle = HERO_RAMP[step - 1];
        offCtx.fillRect(gx * cell, gy * cell, cell, cell);
      }
    }
  }

  /** 光标影响权重：以指针格为中心、直径 5 格的圆（docx 唯一允许形状）。
      2026-09-26 用户批注「鼠标末端会抖动」：光标描边内部透明透出壁纸，
      箭尖正下方的格子随移动忽亮忽暗被读成光标自己在抖 → 半径 DEAD_R 格
      中心静默区，特效只活在箭头周围一圈。
      同日「没有反色」定案：加了静默区后旧公式没跟着归一，环带最大权重
      只剩 0.36，再乘 HERO_TINT 只剩两成混色＝肉眼读不出反色。
      现按环带 [DEAD_R, TRAIL_R] 归一：内缘满幅 1.0，外缘平滑到 0。 */
  function trailWeight(gx, gy) {
    const dx = gx - cursor.x, dy = gy - cursor.y;
    const d = Math.hypot(dx, dy);
    if (d < DEAD_R || d > TRAIL_R) return 0;
    const t = (d - DEAD_R) / (TRAIL_R - DEAD_R);
    const w = 1 - t;
    return w * w;
  }

  function paint(r) {
    ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx2d.clearRect(0, 0, r.width, r.height);
    ctx2d.drawImage(off, 0, 0, r.width, r.height);
    const [ir, ig, ib] = ink;
    if (!cursor.active) return;
    const lo = { x: Math.max(0, Math.floor(cursor.x - TRAIL_R)),
                 y: Math.max(0, Math.floor(cursor.y - TRAIL_R)) };
    const hi = { x: Math.min(cols - 1, Math.ceil(cursor.x + TRAIL_R)),
                 y: Math.min(rows - 1, Math.ceil(cursor.y + TRAIL_R)) };
    for (let gy = lo.y; gy <= hi.y; gy += 1) {
      for (let gx = lo.x; gx <= hi.x; gx += 1) {
        const w = trailWeight(gx, gy);
        if (w <= 0.02) continue;
        if (hash2(gx, gy) > DENSITY) continue;        // 哈希打散：松散不成块
        const step = heroGrid[gy * cols + gx];
        if (step) {
          // 用户批注：扫过大字不许压黑，要"呈现相反的颜色"——
          // 深色档向亮字反（docx 禁白色炫光：目标是 #c0caf5 不是纯白），
          // 浅色档（淡紫/灰）向深紫反。HERO_TINT 封顶混色幅度（治泛白）。
          const base = hexRgb(HERO_RAMP[step - 1]);
          const target = step <= 4 ? paper : DEEP_PURPLE;
          ctx2d.fillStyle = `rgb(${mix(base, target, w * HERO_TINT).join(',')})`;
        } else {
          ctx2d.fillStyle = `rgba(${ir},${ig},${ib},${(w * 0.3).toFixed(3)})`;
        }
        ctx2d.fillRect(gx * cell, gy * cell, cell, cell);
      }
    }
  }

  /* ---- 帧调度：只在有事可做时跑 ------------------------------------------ */
  function frame() {
    raf = 0;
    const r = surface.getBoundingClientRect();
    if (r.width < 1) return;
    paint(r);
    if (cursor.active) raf = requestAnimationFrame(frame);
  }
  function kick() {
    if (!raf && !document.hidden) raf = requestAnimationFrame(frame);
  }
  function goIdle() {
    if (!cursor.active) return;          // 已静默：鼠标划过窗口时免每帧空转重绘
    cursor.active = false;
    clearTimeout(idleTimer); idleTimer = 0;
    const r = surface.getBoundingClientRect();
    paint(r);
  }

  function onMove(ev) {
    if (reduced) return;
    // 窗口/岛上的操作不触发：特效是"桌面的"。2026-09-26「移动过快出现重影」：
    // 快速划过窗口时旧版只 return，光环冻在最后一个壁纸位最长 1.2s——
    // 离开表面即刻清场，不留幽灵环。
    if (ev.target !== surface) { goIdle(); return; }
    const r = surface.getBoundingClientRect();
    const gx = Math.floor((ev.clientX - r.left) / cell);
    const gy = Math.floor((ev.clientY - r.top) / cell);
    cursor.x = gx; cursor.y = gy;
    cursor.active = true;
    cursor.lastMove = Date.now();
    clearTimeout(idleTimer);
    idleTimer = setTimeout(goIdle, IDLE_MS);
    kick();
  }
  function onLeave() { goIdle(); }

  const ro = new ResizeObserver(() => setup());
  ro.observe(surface);
  surface.addEventListener('pointermove', onMove);
  surface.addEventListener('pointerleave', onLeave);
  /* 帧开关交总线策略（原 visibilitychange 监听撤除：hidden→THROTTLED 由管线裁决）。
     ACTIVE 才 kick；THROTTLED/FROZEN/LOST 一律取消 rAF 省资源。
     register 即时回调当前态一次：初装为 LOST → 走停支，此时 raf 本为 0，无害。 */
  const unregisterFx = register({
    name: 'deskfx',
    onEnter(s) {
      if (s === RuntimeState.ACTIVE) kick();
      else if (raf) { cancelAnimationFrame(raf); raf = 0; }
    },
  });
  setup();

  return {
    /** 主题切换后重读 --c-bg/--c-ink 并重烘焙静态层（字色主题两档）。 */
    refresh() { setup(); },
    destroy() {
      ro.disconnect();
      surface.removeEventListener('pointermove', onMove);
      surface.removeEventListener('pointerleave', onLeave);
      unregisterFx();
      clearTimeout(idleTimer);
      if (raf) cancelAnimationFrame(raf);
      canvas.remove();
    },
  };
}
