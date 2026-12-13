/* ============================================================================
   edesk v2 · scroll_band.js — 滚动带：窗口组织的真相源 + 物理层接线。

   规格《eDesk 终端核心与滚动桌面规格说明 v1.0》§5.1/§5.2/§6.2：窗口不叠放、
   不自由拖拽定位，排在一条可以横向滚动的带上；焦点窗口停在屏幕正中，新窗口
   从侧边推进去，不挤压已经存在的窗口。

   真相源只有两样（§6.2 原文）：**一个顺序数组 `items` + 一个焦点序号
   `focusOrder`**。窗口尺寸/权重刻意不进模型（§5.3）——带宽全在 CSS 的一条
   `--band-slot-single` 上，JS 只量它、不算它。
   数学全部住 band_physics.js（纯函数、零 DOM、可单测）。

   大小合同（2026-12-05 用户口径，覆盖 2026-11-16 那版「两种布局」）：
     · 窗口宽度**固定**，布局只剩一种：一扇占满屏幕中间（single）；
     · 左右各留一条 peek 边——露出的是邻窗的一截，点它＝那扇换到中间，
       尺寸一个像素都不动；
     · 两窗并行（旧 pair）与「□ 那颗钮切布局」整族退役，带子不再接受点名；
     · 底部圆点读数排整块退役，那块面积还给窗口。
   宽度不再看焦点、不再看窗数、不再看内容档位：旧册把 --band-slot 挂在
   [data-active] 与 [data-band-tier] 上，一交焦点两扇窗同时改尺寸，正是用户报的
   「滚动时窗口有时变大变小」与「右上角三颗钮被吞掉」的根因。

   §5.2 手感指标对账：
     惯性  抬手后 glideStep 指数衰减 → 衰减到判停速度交 springStep 吸附；
           落点由 canonicalX(序号) 算出 ⇒ 绝不停在两个窗口之间。
     跟手  拖拽期间 pos = 起点位移 + 指针 dx，一比一，无滤波无延迟无橡皮筋。
     跳转  jumpPlan ⇒ 质量-弹簧-阻尼定步长积分；零 CSS transition。
     阈值  isTap：按下位移 < 6px 判点击聚焦，≥ 6px 才进拖拽。
     滚轮  2026-11-15 补：横向意图一律推带子；竖向意图只在指针不落在窗口上时推带子
           （落在窗口上让给窗内内容滚）。停手 90ms 后按同一套 releasePlan 吸附。
     帧率  只在动画期间跑 rAF，静置零帧；位移只写 --band-x（translate3d），
           不改 top/left/width ⇒ 带上滑动不触发窗口内终端重排（合成层隔离）。
     降级  prefers-reduced-motion: reduce ⇒ 关惯性与弹簧，即时跳转。

   持久化：无（2026-12-06 用户口径「彻底不恢复上次会话，相关持久化恢复逻辑直接
   去掉」）。原先 {order, focus} 去抖 300ms 落 IndexedDB 的 band.model.v1，配合
   desktop.js 的窗口快照复开——两头一起退役，带子的模型只活在这一页里。
   「容器可以换，状态不换」：带子只挪窗口节点、只写位移，绝不销毁重建窗口，
   也绝不碰 .window__body 里的视图实例。

   拖带子的抓手 = 窗口标题栏；但**聚焦**不吃标题栏（2026-12-05 用户「焦点有点难
   抢到，要点很多下」）：按下落在哪一扇窗的任意位置（含两侧 peek 边露出的内容区）
   就把焦点交给它。带子本体 pointer-events:none，于是壁纸层与桌面图标层
   （z0/z7）照旧可点，壁纸永远留在带子之后且不动（§6.1）。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import * as P from './band_physics.js';

const SAMPLE_MS = 90;                // 抬手判速的取样窗口
const MAX_FRAME_MS = 50;             // 单帧时长上限：切后台回来不许跳一大段
const WHEEL_REST_MS = 90;            // 滚轮停手这么久就算「抬手」，进惯性+吸附
/* 布局只剩一种（2026-12-05 用户口径「整个屏幕只有一个应用程序，但左右两边还是要
   留一部分出来，用于点击或切换应用程序」）：单窗占满 ＋ 两侧 peek 边。
   'pair'（两窗并行）与「□ 那颗钮切布局」整族退役，像素全在 scroll_band.css 的
   --band-slot-single 上，JS 只量它、不算它（W-0 口径不变）。 */

const num = (n, dflt = 0) => { const v = Number(n); return Number.isFinite(v) ? v : dflt; };
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const nowMs = () => (typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now());

/**
 * @param surface    桌面表元素（带的宿主；壁纸层在它里面、带子之后）
 * @param onChange   带子自己发起的、影响持久化的事件（type, id）
 * @param onFocus    请求 wm 聚焦某个窗口（点击 / 键盘 / 吸附落位都走这条）
 * @param onClose    请求 wm 把窗口移出工作区（键盘一级直达 Alt+W）
 */
export function createScrollBand({ surface, onChange = () => {}, onFocus = () => {}, onClose = () => {} } = {}) {
  const items = [];        // 真相源①：顺序数组，元素 {id, el}（尺寸不进模型）
  let focusOrder = -1;     // 真相源②：焦点序号（同一数组空间，-1 = 空带）

  /* ---- DOM：view 是视口与裁剪框，track 是唯一被位移的层 ---- */
  const track = h('div.band__track');
  const view = h('div.band__view', { attrs: { role: 'group', 'aria-label': '滚动带' } }, track);
  /* 底部那条控件带（◀▶ 与圆点读数）整块退役：2026-11-16 用户「窗口的底部有一个栏，
     是一个点一个点的，拿来点一下可以切换的那个，这个我们去掉，这样的话就可以增加
     窗口的面积」。切换程序改点两侧留出来的那截邻窗（整扇窗都吃指针 → wm.focus），
     键盘等价照旧（Alt+←/→ 切、Alt+Shift+←/→ 移位、Alt+W 移出）。
     窗数与焦点序号仍写进 attribute：纯取证口径（鸟瞰、探针），CSS 不读它。 */
  const element = h('div.band', { dataset: { count: '0', focus: '-1', live: '0' } }, view);
  surface.appendChild(element);

  /* ---- 排布缓存：只在结构变化时量一次（量 = 强制回流，绝不逐帧做） ---- */
  let centers = [];        // 参与排布的那些窗口，各自中心（带上坐标）
  let trackW = 0;
  let live = [];           // 未停泊（未最小化）的窗口，顺序同 items
  let contentW = 0;        // 带视口净宽（CSS 的 inset 之后）

  /* ---- 位移与动画状态 ---- */
  let pos = 0;             // 当前位移（px）
  let vel = 0;             // 惯性/弹簧共用的速度（px/s）
  let mode = 'idle';       // idle | drag | glide | spring
  let target = 0;          // 弹簧目标（某窗口的规范位）
  let snapLive = -1;       // glide→spring 收尾后要交还给 wm 的焦点（live 序号）
  let raf = 0;
  let lastTs = 0;

  /* ---- 减弱动效（§5.2 降级） ---- */
  const rmq = typeof matchMedia === 'function' ? matchMedia('(prefers-reduced-motion: reduce)') : null;
  let reducedMotion = Boolean(rmq && rmq.matches);
  function onRMChange(e) {
    reducedMotion = Boolean(e.matches);
    if (!reducedMotion) return;
    stopLoop();
    mode = 'idle';
    vel = 0;
    pos = target;          // 关掉惯性与弹簧：就地落位
    paint();
  }
  if (rmq && rmq.addEventListener) rmq.addEventListener('change', onRMChange);

  /* ================================ 几何 ================================ */

  /* 零点钉死：带子的全部数学假设「track 的布局位就是 view 的内容原点」，位移只由
     --band-x 提供。但 .band__view 是 overflow:hidden —— 隐藏≠不可滚：浏览器仍会因
     scrollIntoView / 焦点滚入把它的 scrollLeft 推走（2026-11-14 无头实测：开终端后
     view.scrollLeft 自己变成 940，整条带子凭空左移 940px，焦点窗再也吸不到正中，
     量到 focusCenter −220）。这里把 scrollLeft/scrollTop 按回 0，位移仍只归 --band-x。 */
  function pinZero() {
    if (view.scrollLeft !== 0) view.scrollLeft = 0;
    if (view.scrollTop !== 0) view.scrollTop = 0;
  }
  view.addEventListener('scroll', pinZero, { passive: true });

  /** 间距住在 CSS（scroll_band.css 的 --band-gap）：这里只读，不写第二套真值。 */
  function gapPx() {
    if (typeof getComputedStyle !== 'function') return 0;
    const cs = getComputedStyle(track);
    const n = parseFloat(cs.columnGap || cs.gap || '');
    return Number.isFinite(n) && n > 0 ? n : 0;
  }

  /** 不占卡位的窗口：泊位（最小化）与不可见（compact 档非焦点那几扇）。
   *  DOM 节点与视图实例都留在原位，只是不进轨道数学。 */
  const parked = (it) => it.el.dataset.state === 'minimized' || it.el.offsetParent === null;

  /** 重量带上排布。offsetWidth/offsetLeft 是布局真值，布局改了就跟着改。 */
  function measure() {
    pinZero();
    live = items.filter((it) => !parked(it));
    contentW = Math.max(0, num(view.clientWidth));
    /* 先落属性再量宽：读 offsetWidth 本身强制回流，写完属性紧接着量即是新宽。
       与 paintedFocus 同款纪律——值没变不写，免得白失效一整块选择器。
       （旧版这里还要先落 data-layout 再量宽，因为宽度随布局换档；布局只剩一种，
       那个属性连同 pair 一起退役，宽度从始至终是同一个数。） */
    if (paintedLive !== live.length) {
      paintedLive = live.length;
      element.dataset.live = String(live.length);
    }
    const s = P.slotCenters(live.map((it) => num(it.el.offsetWidth)), gapPx());
    centers = s.centers;
    trackW = s.trackW;
  }
  let paintedLive = -1;

  const indexOf = (id) => items.findIndex((it) => it.id === id);
  const liveIndexOf = (id) => live.findIndex((it) => it.id === id);
  const focusId = () => (items[focusOrder] ? items[focusOrder].id : null);

  /* 布局只剩一种，且没有开关：宽度恒等于 scroll_band.css 的 --band-slot-single
     （净区 − 两条 peek 边），两侧露出的那一条就是相邻窗的一截，点它＝换到中间
     （见 onPointerDown）。旧「屏窄并不出两扇有用的窗」那层窄屏旗（--band-narrow）
     随 pair 一起作废：本来就只有一扇占中。 */
  /** 规范位个数＝未停泊窗数：一扇一个位，居中的永远只有那一个。 */
  const anchorCount = () => live.length;
  const locked = () => anchorCount() <= 1;
  const xForLive = (li) => (li < 0 ? 0 : P.canonicalX(li, centers, contentW, trackW));
  const homeX = () => { const li = liveIndexOf(focusId()); return xForLive(li >= 0 ? li : 0); };
  /* 行程边界＝轨道本身：单窗布局能拽到的范围就是第一扇到最后一扇的规范位，
     松手必落在某个规范位上（§5.2 明令不要橡皮筋）。 */
  const bandRange = () => P.trackRange(contentW, trackW, centers);
  const clampBand = (x) => {
    if (locked()) return homeX();
    const { lo, hi } = bandRange();
    return clamp(x, lo, hi);
  };

  /* 落位再夹一道**盒子自己的边界**：canonicalX 只保证「那一扇的中心落在带视口正中」，
     量到的宽与 CSS 实际宽差一拍（停泊/compact 显隐刚变）时，居中就会把窗的
     右缘推出净区、右上角那几颗窗钮跟着被吞（用户截图原文「窗口又被吞掉了一部分」）。
     夹的就是那一扇：pos ∈ [−left, contentW − right]。宽度已固定
     （大小合同），这道夹只在量宽与布局换档的同一帧里起作用。只夹落位目标，不夹
     拖拽中的跟手位移——拖拽途中夹旧焦点的盒子会把带子锁死（「没有办法轻易地移动」）。 */
  function focusSafe(x, li) {
    const i = li >= 0 ? li : liveIndexOf(focusId());
    const it = live[i];
    if (!it) return x;
    const w = num(it.el.offsetWidth);
    if (!(w > 0)) return x;
    const left = centers[i] - w / 2;
    const right = centers[i] + w / 2;
    if (right - left > contentW + 0.5) return x;
    const lo = -left;
    const hi = contentW - right;
    return hi < lo ? x : Math.min(hi, Math.max(lo, x));
  }

  /* ================================ 绘制 ================================ */

  let paintedFocus = -2;   // 上一次真正写进 DOM 的焦点序号（缺省的 '-1' 也算没写过）

  function paint() {
    // 几何 = 数据：只写一个自定义属性，位移由 scroll_band.css 的
    // transform: translate3d(var(--band-x),0,0) 消费（W-1.3 既有口径）。
    track.style.setProperty('--band-x', `${pos.toFixed(2)}px`);
    // 焦点序号只在真变了时写 DOM：属性写入会让以它为键的 CSS 选择器整块失效，
    // 而一次拖拽里焦点根本不动（只有吸附落位才交回 wm）——2026-11-15 帧耗时取证。
    if (paintedFocus !== focusOrder) {
      paintedFocus = focusOrder;
      element.dataset.focus = String(focusOrder);
    }
  }

  /* ================================ 动画 ================================ */

  function stopLoop() {
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    lastTs = 0;
  }

  function ensureLoop() {
    if (!raf) raf = requestAnimationFrame(frame);
  }

  /** 跳到规范位。reducedMotion / animate:false ⇒ instant 分支，不起 rAF。 */
  function springTo(to, { animate = true, commit = -1 } = {}) {
    snapLive = commit;
    const plan = P.jumpPlan(pos, to, { reducedMotion });
    target = focusSafe(plan.to, commit);
    if (plan.mode === 'instant' || !animate) {
      stopLoop();
      mode = 'idle';
      vel = 0;
      pos = target;
      commitSnap();
      paint();
      return;
    }
    mode = 'spring';
    ensureLoop();
  }

  /** 吸附落位后把居中的那个窗口交回 wm（焦点跟着中心走）。 */
  function commitSnap() {
    if (snapLive < 0) return;
    const i = snapLive;
    snapLive = -1;
    const it = live[i];
    if (it && it.id !== focusId()) onFocus(it.id);   // → wm.focus → setFocused（已在位，幂等）
  }

  function frame(ts) {
    raf = 0;
    if (mode === 'idle') { lastTs = 0; return; }
    let dt = lastTs ? ts - lastTs : 16.7;
    lastTs = ts;
    if (dt > MAX_FRAME_MS) dt = MAX_FRAME_MS;
    if (probe) probe.samples.push(dt);
    if (mode === 'drag') {                 // 只有帧率取样期间才跑这条（见 probeFrames）
      probeRun = true;
      ensureLoop();
      return;
    }
    if (mode === 'glide') {
      const g = P.glideStep(pos, vel, dt, { tauS: P.GLIDE_TAU_S, stopVelocity: P.GLIDE_STOP_V_PX_S });
      pos = clampBand(g.pos);
      vel = g.vel;
      paint();
      if (g.gliding) ensureLoop();
      else { mode = 'spring'; ensureLoop(); }
      return;
    }
    const s = P.springStep(pos, vel, target, dt, {
      stiffness: P.SPRING_K, damping: P.SPRING_C, mass: P.SPRING_M,
    });
    pos = s.pos;
    vel = s.vel;
    paint();
    if (s.done) { mode = 'idle'; vel = 0; commitSnap(); return; }
    ensureLoop();
  }

  /* ================================ 焦点 ================================ */

  /** wm.focus 的落点：写焦点序号 + 弹簧过去；已在位则幂等（不再起动画）。 */
  function setFocused(id) {
    const oi = indexOf(id);
    if (oi < 0) return false;
    const changed = focusOrder !== oi;
    focusOrder = oi;
    /* 焦点一变就重量：未停泊窗数可能刚变（停泊归队 / compact 显隐），布局与
       锚点都跟着它。measure() 只读 offsetWidth/clientWidth，一次焦点切换的
       量算成本可忽略；宽度本身不再随焦点变，所以没有「奔着旧宽度去」的偏差。 */
    measure();
    const li = liveIndexOf(id);
    if (li < 0) {                       // 仍停泊：交给 relayout 重锚
      syncMeta();
      paint(); return changed;
    }
    const to = xForLive(li);
    /* 宽度不再随焦点变（大小合同），所以这一趟可以放心走弹簧：换焦点只是把带子
       推到新的规范位，窗体尺寸全程恒定，不会再出现「变宽后的窗体挂在旧位移上、
       右缘连同三颗窗钮留在屏外」那个中间态（2026-11-16 用户报的正是它）。 */
    springTo(to, { animate: true });
    if (changed) syncMeta();
    return changed;
  }

  /** 左右切焦点窗口（键盘 Alt+←/→；点两侧露出来的那截邻窗走的是同一条 onFocus）。 */
  function step(delta) {
    if (!live.length) return null;
    const cur = liveIndexOf(focusId());
    let i;
    if (cur < 0) i = delta > 0 ? 0 : live.length - 1;      // 没焦点：从端点起步
    else i = clamp(cur + delta, 0, live.length - 1);        // 到端点就停：不循环
    const it = live[i];
    if (it) onFocus(it.id);
    return it ? it.id : null;
  }

  /* ============================ 顺序数组的编辑 ============================ */

  /** 把窗口在带上移一位（§6.2 键盘等价操作；不越过端点）。 */
  function move(id, delta) {
    const oi = indexOf(id);
    if (oi < 0 || items.length < 2) return false;
    const to = clamp(oi + delta, 0, items.length - 1);
    if (to === oi) return false;
    const [it] = items.splice(oi, 1);
    items.splice(to, 0, it);
    focusOrder = indexOf(id);
    reflowDom();
    measure();
    const li = liveIndexOf(id);
    if (li >= 0) springTo(xForLive(li), { animate: true });
    syncMeta();
    onChange('order', id);
    return true;
  }

  /** DOM 顺序 ≡ 模型顺序：同一件事不留第二套真值。只挪节点（insertBefore 的
   *  语义 = appendChild 到尾），绝不动 .window__body 里的视图实例。 */
  function reflowDom() {
    for (const it of items) track.appendChild(it.el);
  }

  /* ================================ 增删 ================================ */

  /** 窗口进带。尺寸不在这里给：宽度由布局（data-layout）在 CSS 里定，
   *  同一布局里所有窗一样宽（大小合同），所以既不收档位也不收预设。 */
  function add(id, el) {
    if (indexOf(id) >= 0) return false;
    const it = { id, el };
    /* 就近插入（2026-11-14 用户批复：「我已经打开了很多个标签，那我再打开一个，
       其他的不需要往一次是滚，而是在就近中间插入一个就好了」）：新窗落在**焦点的
       右侧相邻位**，不是带尾。带尾追加时弹簧要从正中一路滚到最右（无头取证原文
       `tap.bandMovedPx: 1345.99`），那一趟整排平移就是用户口中的「往一次滚」；
       就近插完只需推一格，左边那些窗口一个像素都不动。
       没有焦点（首窗 / 全停泊）才追加到尾部。 */
    const at = focusOrder >= 0 && focusOrder < items.length ? focusOrder + 1 : items.length;
    items.splice(at, 0, it);
    // DOM 顺序 ≡ 模型顺序：只把手里这一枚插进它该在的位置，
    // 不走 reflowDom() 重排全场——挪动别的窗口节点会白闪一下。
    track.insertBefore(el, items[at + 1] ? items[at + 1].el : null);
    measure();
    syncMeta();
    return true;
  }

  function remove(id) {
    const oi = indexOf(id);
    if (oi < 0) return false;
    const [it] = items.splice(oi, 1);
    it.el.remove();
    if (focusOrder === oi) focusOrder = -1;
    else if (focusOrder > oi) focusOrder -= 1;
    measure();
    // 关的是正中央那个 ⇒ 焦点交给同位置的邻窗（右边没有就交给左边）
    if (focusOrder < 0 && live.length) {
      const next = items[clamp(oi, 0, items.length - 1)] || items[clamp(oi - 1, 0, items.length - 1)];
      if (next && !parked(next)) onFocus(next.id);
      else onFocus(live[clamp(oi, 0, live.length - 1)].id);
    } else {
      const cur = liveIndexOf(focusId());
      if (cur >= 0) springTo(xForLive(cur), { animate: true });
      else paint();
    }
    syncMeta();
    return true;
  }

  /** 结构变了（开合/停泊/预设/视口）：重量 + 重锚。默认即时落位，不演。 */
  function relayout({ animate = false } = {}) {
    measure();
    syncMeta();
    const li = liveIndexOf(focusId());
    if (li < 0) {
      const fallback = live.length ? live[0].id : null;
      if (fallback) { setFocused(fallback); return; }
      target = 0;
      pos = clampBand(pos);
      paint();
      return;
    }
    springTo(xForLive(li), { animate });
  }

  /* ================================ 拖拽 ================================ */

  let drag = null;      // {id, startX, startY, startPos, moved, samples[]}

  function onPointerDown(ev) {
    if (ev.button !== undefined && ev.button !== 0) return;
    const winEl = ev.target && ev.target.closest ? ev.target.closest('.window') : null;
    if (!winEl || !track.contains(winEl)) return;
    const it = items.find((x) => x.el === winEl);
    if (!it || parked(it)) return;
    /* 抓手仍只有标题栏，且要让路给窗控钮与页签。 */
    const barGrab = ev.target.closest('.window__bar')
      && !ev.target.closest('.window__btn, .window__tabs');
    if (!barGrab) {
      /* 焦点一次到位（2026-12-05 用户「有些根本就获得不了焦点，仓库的焦点得多点
         几下，比较麻烦」）：按下去的那一格只要属于某一扇窗，立刻把焦点交给它。
         两侧 peek 边露出来的那一条多半是内容区而不是标题栏，旧代码只认栏，点上去
         没有下文，只能连点几下——现在点侧边任意一处＝那扇换到中间。
         已经聚焦的那扇不重复走一遍 wm.focus（免得白派一次 onChange 与持久化）。 */
      if (it.id !== focusId()) onFocus(it.id);
      return;
    }
    stopLoop();
    mode = 'drag';
    snapLive = -1;
    vel = 0;
    drag = {
      id: it.id,
      startX: num(ev.clientX), startY: num(ev.clientY),
      startPos: pos, moved: false,
      samples: [{ t: nowMs(), x: num(ev.clientX) }],
    };
    // 不用 setPointerCapture：带子本体 pointer-events:none，捕获件不可靠；
    // 标题栏的 touch-action:none 已保证手势不被滚动抢走（desktop.css 既有）。
    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
    window.addEventListener('pointercancel', onPointerUp);
    if (probe) { probe.samples.length = 0; ensureLoop(); }
  }

  function onPointerMove(ev) {
    if (!drag) return;
    const dx = num(ev.clientX) - drag.startX;
    const dy = num(ev.clientY) - drag.startY;
    if (!drag.moved) {
      if (P.isTap(dx, dy)) return;                    // §5.2 阈值之前不算拖拽
      drag.moved = true;
      view.dataset.dragging = 'true';
    }
    pos = clampBand(drag.startPos + dx);   // 跟手 1:1，无滤波无延迟
    const t = nowMs();
    drag.samples.push({ t, x: num(ev.clientX) });
    while (drag.samples.length > 2 && t - drag.samples[0].t > SAMPLE_MS) drag.samples.shift();
    paint();
    if (ev.cancelable) ev.preventDefault();
  }

  function estimateVelocity() {
    if (!drag || drag.samples.length < 2) return 0;
    const a = drag.samples[0];
    const b = drag.samples[drag.samples.length - 1];
    const dt = (b.t - a.t) / 1000;
    if (dt <= 0.004) return 0;
    return clamp((b.x - a.x) / dt, -6000, 6000);
  }

  function onPointerUp(ev) {
    if (!drag) return;
    const d = drag;
    drag = null;
    window.removeEventListener('pointermove', onPointerMove);
    window.removeEventListener('pointerup', onPointerUp);
    window.removeEventListener('pointercancel', onPointerUp);
    delete view.dataset.dragging;
    const dx = num(ev.clientX) - d.startX;
    const dy = num(ev.clientY) - d.startY;
    if (!d.moved || P.isTap(dx, dy)) {
      mode = 'idle';
      onFocus(d.id);                                  // 点击聚焦：位移不过阈值
      return;
    }
    const v = estimateVelocity();
    if (locked()) { mode = 'idle'; pos = homeX(); paint(); return; }   // 只有一个卡位：没有行程可吸附
    const plan = P.releasePlan(pos, v, centers, contentW, trackW, {
      reducedMotion, tauS: P.GLIDE_TAU_S, stopVelocity: P.GLIDE_STOP_V_PX_S,
    });
    if (plan.index < 0) { mode = 'idle'; paint(); return; }
    target = focusSafe(plan.target, plan.index);
    snapLive = plan.index;
    vel = plan.velocity;
    if (plan.gliding) { mode = 'glide'; ensureLoop(); return; }
    mode = 'idle';
    springTo(plan.target, { commit: plan.index });    // 慢抬手：直接弹簧吸附
  }

  view.addEventListener('pointerdown', onPointerDown);

  /* ================================ 滚轮 ================================
     2026-11-15 用户批复「这个窗口滚动一点都不流畅」——原话里的「滚动」此前根本
     不存在：带子只认标题栏拖拽，鼠标滚轮与触控板推不动它（全仓 grep 'wheel' 只有
     island 的唤醒监听）。补这一条，规则按「指针在哪 + 意图朝哪」两步走：
       · 横向意图（|deltaX| > |deltaY|，触控板两指横推 / shift+滚轮）→ 一律推带子；
       · 竖向意图且指针在某一扇窗上 → 让给窗口内容自己滚（终端回滚、文件列表），绝不抢；
       · 竖向意图且指针在带子的空档/边条上 → 推带子。
     跟手与吸附沿用拖拽那一套：事件期间 pos 一比一改（无滤波），最后一次事件 90ms
     后按取样速度走惯性 → 弹簧吸附到规范位，所以滚轮甩一下也会停在某一扇的正中。 */
  let wheelTimer = 0;
  let wheelVel = 0;
  let wheelLast = 0;
  function onWheelEnd() {
    wheelTimer = 0;
    const v = wheelVel;
    wheelVel = 0;
    if (locked()) { mode = 'idle'; pos = homeX(); paint(); return; }
    const plan = P.releasePlan(pos, v, centers, contentW, trackW, {
      reducedMotion, tauS: P.GLIDE_TAU_S, stopVelocity: P.GLIDE_STOP_V_PX_S,
    });
    if (plan.index < 0) { mode = 'idle'; paint(); return; }
    target = focusSafe(plan.target, plan.index);
    snapLive = plan.index;
    vel = plan.velocity;
    if (plan.gliding) { mode = 'glide'; ensureLoop(); return; }
    mode = 'idle';
    springTo(plan.target, { commit: plan.index });
  }
  function onWheel(ev) {
    if (!live.length || locked() || ev.ctrlKey || ev.metaKey) return;
    const dx = num(ev.deltaX), dy = num(ev.deltaY);
    if (!dx && !dy) return;
    const horizontal = Math.abs(dx) > Math.abs(dy);
    const overWin = ev.target && ev.target.closest ? ev.target.closest('.window') : null;
    if (!horizontal && overWin) return;
    const d = horizontal ? dx : dy;
    if (ev.cancelable) ev.preventDefault();
    stopLoop();
    mode = 'idle';
    snapLive = -1;
    pos = clampBand(pos + d);
    paint();
    const t = nowMs();
    const dt = Math.max(1, t - wheelLast);
    wheelLast = t;
    wheelVel = clamp(0.6 * wheelVel + 0.4 * ((d / dt) * 1000), -6000, 6000);
    if (wheelTimer) clearTimeout(wheelTimer);
    wheelTimer = setTimeout(onWheelEnd, WHEEL_REST_MS);
  }
  view.addEventListener('wheel', onWheel, { passive: false });

  /* ============================ 带上的读数 ============================ */

  /** 只写 attribute，不建任何节点：底部圆点排已退役（用户要那块面积还给窗口）。
   *  count/focus/order/live 是取证与外部读方（鸟瞰、探针）的口径，不吃像素。 */
  function syncMeta() {
    element.dataset.count = String(items.length);
    element.dataset.order = items.map((it) => it.id).join(' ');
  }

  /* ============================== 键盘等价 ============================== */

  /** §6.2 末段：拖拽能做的，键盘必须同样做。capture 阶段拦在 App 之前。 */
  function onKeyDown(ev) {
    if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.repeat) return;
    const k = String(ev.key || '');
    if (k === 'ArrowLeft' || k === 'ArrowRight') {
      const dir = k === 'ArrowLeft' ? -1 : 1;
      ev.preventDefault();
      const id = focusId();
      if (ev.shiftKey) { if (id) move(id, dir); }
      else step(dir);
      return;
    }
    if (k.toLowerCase() === 'w') {
      const id = focusId();
      if (!id) return;
      ev.preventDefault();
      onClose(id);                     // 把焦点窗口移出工作区：一级直达，不进二级菜单
    }
  }
  document.addEventListener('keydown', onKeyDown, true);

  /* ============================ 持久化：已退役 ============================
     2026-12-06 用户口径「彻底不恢复上次会话，不留『恢复上次会话』开关，相关
     持久化恢复逻辑直接去掉」。原先这一节把 {v, order, focus} 去抖 300ms 落
     IndexedDB 的 band.model.v1（persist），进桌面时 hydrate 排回来。整节删除：
     带子的顺序与焦点序号只有内存一份真值，页面关掉即散。 */

  let resizeTimer = null;
  function onResize() {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { resizeTimer = null; relayout({ animate: false }); }, 120);
  }
  window.addEventListener('resize', onResize, { passive: true });

  function destroy() {
    stopLoop();
    if (wheelTimer) clearTimeout(wheelTimer);
    window.removeEventListener('pointermove', onPointerMove);
    window.removeEventListener('pointerup', onPointerUp);
    window.removeEventListener('pointercancel', onPointerUp);
    if (resizeTimer) clearTimeout(resizeTimer);
    window.removeEventListener('resize', onResize);
    document.removeEventListener('keydown', onKeyDown, true);
    if (rmq && rmq.removeEventListener) rmq.removeEventListener('change', onRMChange);
    view.removeEventListener('pointerdown', onPointerDown);
    element.remove();
  }

  /* ============================ 帧率取证（验收 5） ============================ */
  /* 只在取样期间为拖拽多跑一条 rAF（静置零帧的纪律不变）：记连续帧间隔。 */
  let probe = null;
  let probeRun = false;
  function probeFrames() {
    if (probe) return probe;
    probe = { startedAt: nowMs(), samples: [] };
    if (mode === 'drag') ensureLoop();
    return probe;
  }
  function readFrames() {
    if (!probe) return null;
    const s = probe.samples.slice();
    const out = {
      frames: s.length,
      avgMs: s.length ? Number((s.reduce((a, b) => a + b, 0) / s.length).toFixed(2)) : 0,
      maxMs: s.length ? Number(Math.max(...s).toFixed(2)) : 0,
      p95Ms: s.length ? Number(s.slice().sort((a, b) => a - b)[Math.min(s.length - 1, Math.floor(s.length * 0.95))].toFixed(2)) : 0,
      fps: s.length ? Number((1000 / (s.reduce((a, b) => a + b, 0) / s.length)).toFixed(1)) : 0,
      dragging: mode === 'drag',
    };
    probe.samples.length = 0;
    return out;
  }
  function endFrameProbe() {
    const r = readFrames();
    if (probeRun && mode !== 'drag') stopLoop();
    probeRun = false;
    probe = null;
    return r;
  }

  return {
    element,
    add, remove, move, setFocused, step, relayout,
    order: () => items.map((it) => it.id),
    indexOf, index: () => focusOrder, focused: focusId,
    has: (id) => indexOf(id) >= 0,
    count: () => items.length,
    liveCount: () => live.length,
    measure,
    /** 取证快照：读 attribute（这仓库实测 dataset 在外部浏览器里会回 {}）。 */
    debug: () => ({
      pos, target, vel, mode, reducedMotion, contentW, trackW,
      live: live.length,
      centers: centers.slice(), order: items.map((it) => it.id), focus: focusOrder,
      style: track.getAttribute('style'),
    }),
    probeFrames, readFrames, endFrameProbe,
    destroy,
  };
}
