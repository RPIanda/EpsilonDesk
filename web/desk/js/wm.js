/* ============================================================================
   edesk v2 · wm.js — 窗口层（2026-11-14 推倒重建：自由叠放 → 滚动带）。
   --------------------------------------------------------------------------
   规格《eDesk 终端核心与滚动桌面规格说明 v1.0》§5.1/§5.3/第八章：
     · 窗口不叠放、不自由拖拽定位 → 排在一条可以横向滚动的带上（scroll_band.js）。
     · 用户不参与尺寸调整 → 缩放柄与自由拖动已撤；宽度固定，只有两种布局
       （单窗独占 / 两窗并行），两种都在左右各留一条边用于切换程序。
     · 数据模型里刻意不保留尺寸与权重字段：wm 的窗口记录只剩
       {id, el, bar, body, tabs, instance}，顺序与焦点序号住在带子那边。
   被撤掉的旧能力（用户下令「整个桌面推倒重做」）：
     八向缩放柄 .window__rz、标题栏自由拖动定位、全局 z 序计数器与 z-index 落盘。
     撤前核对：web/desk/js 里除本文件外无人读 .window__rz / [data-dir] /
     win.x|y|w|h / z —— App 只经 ctx.winTitle/winTabs/instanceOf/openApp 与
     closest('.window')/dataset.state 这几条既有通道摸窗口（term.js、
     term-tabs.js（media.js、deskitems.js 也走这几条，但两者 2026-11-21 已退役），
     这几条本文件一字未改。
   --------------------------------------------------------------------------
   仍然对外的 API 形状（applySaved 于 2026-12-06 随会话恢复一起退役；serialize 于
   2026-12-11 随「刷新恢复」回来，但只出数据不落盘，落点与判据在 restore.js）：
     open / close / focus / minimize / setTitle / setTabs /
     list / relayout / has / ids / instanceOf / focused
   观感与几何全在 CSS：JS 只翻 data-state / data-active（W-0），位移是带子写的
   --band-x、宽度全在 CSS 的一条 --band-slot-single 上（几何=数据，豁免口径同
   slider 的 --p 与终端游标的 --cur-x）。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { icon } from './icons.js';

/* 大小合同（2026-12-05 用户口径）：窗口宽度固定且不可调整，整个屏幕只有一扇
   应用占中，左右各留一条 peek 边用于点击切换。
   宽度只有一个来源：scroll_band.css 的 --band-slot-single（净区 − 两条 peek）。
   两窗并行（旧 --band-slot-pair 与 data-layout 开关）、内容档位（旧 TIER_BY_ID）
   与手动宽度预设（旧 setSpan/spanOf）整族退役：所有窗一样宽，焦点换窗只换高亮与
   落位，一个像素的尺寸都不动。 */

/**
 * @param surface  桌面表元素（壁纸层在它里面、带子之后；本文件不再往上挂窗口）
 * @param band     createScrollBand() 的返回值 —— 顺序数组与焦点序号的真相源
 * @param onChange 窗口清单变化后回调（type, id）——2026-12-06 起不再带快照，
 *                 壳层只据此重画 Dock / 空态旗子，不落盘
 */
export function createWM({ surface, band, onChange = () => {} }) {
  const windows = new Map();   // id -> win record（无几何、无 z）
  let focusedId = null;

  if (!band) throw new Error('wm: 滚动带（band）是窗口组织的真相源，不能没有');
  void surface;                // 窗口一律进带子的轨道，不再直接铺在桌面表上

  function emit(type, id) { onChange(type, id); }

  function setActive(win) {
    for (const w of windows.values()) w.el.dataset.active = String(Boolean(win) && w === win);
    focusedId = win ? win.id : null;
  }

  function isVisible(id) {
    const w = windows.get(id);
    return Boolean(w) && w.el.dataset.state !== 'minimized' && w.el.dataset.state !== 'closing';
  }

  /** 关掉/停泊掉正中央那个之后，焦点交给同位置的邻窗（先右后左）。 */
  function neighborId(fromId) {
    const order = band.order();
    const i = order.indexOf(fromId);
    for (let d = 1; d <= order.length; d += 1) {
      const r = order[i + d];
      if (r !== undefined && isVisible(r)) return r;
    }
    for (let d = -1; d >= -order.length; d -= 1) {
      const l = order[i + d];
      if (l !== undefined && isVisible(l)) return l;
    }
    return null;
  }

  function focus(id) {
    const win = windows.get(id);
    if (!win) return;
    if (win.el.dataset.state === 'minimized') win.el.dataset.state = 'normal';  // 泊位→归队，实例从未销毁
    // 顺序要紧：data-active 先落（compact 档「只有焦点那扇进带」的显隐跟着它），
    // 带子量到的才是新排布；setFocused 发现这扇不在卡位里会自己补量一次。
    setActive(win);
    band.setFocused(id);
    emit('focus', id);
  }

  function minimize(id) {
    const win = windows.get(id);
    if (!win || win.el.dataset.state === 'minimized') return;
    win.el.dataset.state = 'minimized';
    band.measure();              // 少一格卡位：先重量（不弹），再谈谁居中
    if (focusedId === id) {
      focusedId = null;
      const next = neighborId(id);
      if (next) { focus(next); emit('minimize', id); return; }
      setActive(null);
    }
    band.relayout({ animate: true });
    emit('minimize', id);
  }

  /** 布局只剩一种（单窗占满＋两侧 peek），所以「独占」「切布局」这两个动作
   *  本身没有对象了：maximize / toggleLayout 与记在窗上的 solo 一起退役
   *  （2026-12-05 用户口径）。开一扇新窗就是占满，不需要谁请求，也不需要还。 */

  /** 这扇窗是哪个 app 开的（2026-11-15 放开多开）：窗口 id 与 app key 从此是两件
   *  事——首扇 id 就是裸 key（老快照零迁移），之后依次 terminal-2、terminal-3。
   *  凡要「按应用归类」的读方（岛任务位、Dock 点亮、鸟瞰图标）一律问这里，
   *  不许再拿 id 直接查 APPS 表——查不到就把多开的那几扇静默丢了。 */
  const kindOf = (id) => windows.get(id)?.kind || null;

  /** 全屏＝浏览器那层壳的开关，不是带宽的开关（与 maximize 分得很清）。
   *  实现只在这一处：桌面壳启动器里那条「全屏」项现在也走这里，
   *  免得两处各写一份 requestFullscreen 而将来只有一处记得处理 rejection。
   *  非安全上下文／被策略禁掉时 requestFullscreen 会 reject，如实吞掉并
   *  保持按钮原样——按钮状态永远由 fullscreenchange 说，不由点击意图说。 */
  function toggleFullscreen() {
    if (document.fullscreenElement) {
      Promise.resolve(document.exitFullscreen()).catch(() => {});
      return;
    }
    Promise.resolve(document.documentElement.requestFullscreen?.()).catch(() => {});
  }

  function close(id) {
    const win = windows.get(id);
    if (!win) return;
    try { win.instance?.deactivate?.(); win.instance?.destroy?.(); } catch { /* 视图自清理失败不拦关窗 */ }
    windows.delete(id);
    const wasFocused = focusedId === id;
    win.el.dataset.state = 'closing';           // 120ms 收场动画（desktop.css 既有）
    setTimeout(() => {
      band.remove(id);                          // 出流 + 重量 + 重锚：带子的活
      win.el.remove();
    }, 140);
    if (wasFocused) {
      focusedId = null;
      const next = neighborId(id);
      if (next) focus(next);
      else { setActive(null); band.relayout({ animate: true }); }
    }
    emit('close', id);
  }

  /**
   * 开一个窗口。签名照旧（id/title/render/width/height/x/y 都收），但
   * width/height/x/y 从 2026-11-14 起不再进模型——宽度由布局定（大小合同），
   * 同一布局里所有窗一样宽，App 说了不算。
   * @param {object} opts {id, title, render(body), kind?}
   */
  function open(opts) {
    const { id, title, render } = opts;
    if (windows.has(id)) { focus(id); return windows.get(id); }
    if (band.has(id)) band.remove(id);          // 上次关窗的 140ms 收场还没走完

    const body = h('div.window__body');
    // 页签插槽（批㊵②）：App 通过 ctx.winTabs 把自己的一排标签放进来。
    const tabs = h('div.window__tabs');
    /* 标题栏只回答一件事：这是哪个应用（用户口径 2026-11-21「上面那个什么都不要
     * 显示，你只要把它显示出来，这是什么就好了，其余的全都不要有」）。
     * 那一批把四颗窗控钮（min/max/full/close）整排撤了，关窗一度只剩键盘：Alt+W 关这扇、
     * Alt+←/→ 切窗（同类窗轮唤那把 Ctrl+Alt+<字母> 属于 2026-12-11 快捷键全删的那一批，
     * 清单与替身见 desktop.js 的键位现状表）。2026-12-06 只把「关」这一颗按回来（见下面
     * btns），min/max/full 照旧不要——掌机没键盘，一条只能靠键的通道在真机上等于没有通道。
     * 再开一扇不加键：顶部状态栏中间区点中一枚永远开新的一扇（2026-11-28 用户口径
     * 「所有的应用都可以多开，不需要设置额外的键」，Ctrl+Alt+Shift+<字母> 同日撤下）。
     * OSC 真标题不再打进栏里（见 setTitle）：它退到 aria-label 与悬停提示，
     * 信息不丢，但栏里一个字都不多占。 */
    const mark = opts.icon ? icon(opts.icon, 'window__mark') : null;
    /* 栏右端一颗 ×（2026-12-06 用户第 5 条「这些窗口关不掉，单个程序也终止不了」）。
       2026-11-21 那批把四颗窗控钮整排撤了，关窗只剩 Alt+W 这一条键盘道——可掌机
       触屏上没有键盘，desktop.js:756 那句「收窗有窗钮与 Alt+W」从此是空话。现在
       把鼠标/触摸那一条补回来，只留关闭这一颗（min/max/full 照旧不要）：主要交互
       不埋二级菜单，也不埋在一把按得出的键后面。
       类名沿用 desktop.css 里既有的 .window__btns / .window__btn[data-act=close]，
       一像素的 CSS 都不新增；带子抓手那侧（scroll_band.js 的 .window__btn 豁免）
       本来就认识它，按下去不会被当成拖带子。 */
    const btns = h('div.window__btns', {},
      h('button.window__btn', {
        type: 'button',
        dataset: { act: 'close' },
        attrs: { title: '关闭这扇窗', 'aria-label': '关闭这扇窗' },
        onclick: (ev) => { ev.stopPropagation(); close(id); },
      }, icon('x')),
    );
    const bar = h('div.window__bar', {},
      mark,
      h('span.window__title', {}, title),
      tabs,
      btns,
    );
    // 缩放柄与自由定位那一族已退役（§5.3/第八章）：窗口 = 标题栏 + 内容区。
    // data-kind 同时写进 DOM：CSS 那一侧要按「这扇窗属于哪个 app」决定吃不吃终端
    // 主题色（Editor／设置这类纸色应用不许被 Ely 主题连边框一起刷黑）。
    const el = h('div.window', {
      dataset: { state: 'normal', active: 'false', id, kind: opts.kind || id },
    }, bar, body);

    /* kind = 这扇窗属于哪个 app（多开后 id 带序号，归类不许靠解析 id 字符串）；
     * 没传就是裸 id，老调用方一律照旧。 */
    const win = { id, kind: opts.kind || id, el, bar, body, tabs, instance: null, solo: false };
    band.add(id, el);
    attachChrome(win);
    // 先登记再 render：App 的工厂在构造体内就会回打 ctx.winTabs / ctx.winTitle，
    // 登记晚了 setTabs/setTitle 查无此窗、递进来的东西被静默丢弃
    // （2026-11-15 桌面窗取证：DOM 里连 .term-tabs 都没有，用户看到的便是
    //  「没有 Tab 栏、设置去哪了」）。今天 winTabs 只剩 term-tabs.js 撤退时
    //  递一次 null 清插槽——插槽通道照留，别当成死口删掉。
    windows.set(id, win);

    if (typeof render === 'function') {
      win.instance = render(body);
      // 窗口模型「窗口在=实例在」，但视图的初始拉数仍挂在 activate()（旧壳
      // 换页语义遗留）：开窗即激活一次，否则服务/日志首开全是空白。
      win.instance?.activate?.();
    }
    focus(id);                     // 焦点跟着新窗口走：带子弹簧把它推进到正中
    return win;
  }

  /* ---- 抓手 -----------------------------------------------------------------
     标题栏是滚动带的抓手（scroll_band.js 在带子上做 pointerdown 委托），
     按着标题栏横向拖 = 推带子；按下位移不到 6px = 点击聚焦（§5.2 阈值）。
     栏右端那一颗 × 不算抓手：带子的判定里 .window__btn 一路让路，点它＝关窗，
     拖它＝什么也不做（键那侧只剩滚动带那两族等价通道：关窗 Alt+W、切窗 Alt+←/→；
     2026-12-11 快捷键全删后，再开一扇与唤回同类窗都只有点——顶部状态栏那枚图标与 Dock 钮）。 */
  function attachChrome(win) {
    const { el, id } = win;
    el.addEventListener('pointerdown', () => { if (focusedId !== id) focus(id); }, true);
  }

  /** 应用侧报来的真标题（OSC 0 / 文档名）。栏里不再显示它——那一排只留应用身份；
   *  真值挂到悬停提示与 aria-label，信息一样读得到，只是不占版面。 */
  function setTitle(id, title) {
    const win = windows.get(id);
    if (!win || typeof title !== 'string' || !title) return;
    win.bar.title = title;
    win.bar.setAttribute('aria-label', title);
  }

  /** App 往标题栏放自己的页签条（批㊵② 终端多标签）；传 null/非节点即撤空插槽。
   *  与 setTitle 同款：纯外观通道，不动几何、不进快照、不 emit。 */
  function setTabs(id, node) {
    const win = windows.get(id);
    if (!win) return;
    if (node instanceof Node) win.tabs.replaceChildren(node);
    else win.tabs.replaceChildren();
  }

  /* 快照口径整族退役（2026-12-06 用户口径「彻底不恢复上次会话」）：原先这里
     serialize() 把 band.order() 折成 [{id, state}] 落 IndexedDB，applySaved()
     再排回来。窗口只活在这一页里，顺序与停泊态没有第二个真值来源。
     2026-12-11 批次「会话恢复」把 serialize() 接回来了（见上面「刷新恢复的读侧」），
     applySaved() 那一路没有回来：复开窗口是桌面壳经 openApp 正常开窗，不绕这条道。 */

  /* 换骨（win/ubuntu 两套传统布局裁给带子的净宽不同）与视口变化：重锚一次。 */
  function relayout() { band.relayout({ animate: false }); }
  const onFullscreenChange = () => { band.relayout({ animate: false }); };
  document.addEventListener('fullscreenchange', onFullscreenChange);

  /* ---- 刷新恢复的读侧（批次「会话恢复」2026-12-11）--------------------------
     几何只有一个真相：带子里的顺序 + 每扇的停泊旗（大小合同把宽度写死在 CSS，
     没有 x/y/w/h 可存）。App 自己的那一段（终端的标签清单）经 instance.snapshot()
     递上来，wm 不认识它的内容、只负责带着走——快照的落盘仍在 restore.js 一处。
     与 2026-12-06 撤掉的那套的区别：那份落 IndexedDB、跨重启复开；这份只活
     sessionStorage，刷新复开，关标签即散。 */
  function serialize() {
    return band.order().filter((id) => windows.has(id)).map((id) => {
      const w = windows.get(id);
      let extra = null;
      try {
        extra = w.instance?.snapshot?.() ?? null;
      } catch {
        extra = null;              // 一个 App 的 snapshot 崩了不许带走整份快照
      }
      return {
        id,
        kind: w.kind,
        minimized: w.el.dataset.state === 'minimized',
        extra,
      };
    });
  }

  function list() {
    return band.order().filter((id) => windows.has(id)).map((id) => {
      const w = windows.get(id);
      return {
        id,
        title: w.bar.querySelector('.window__title').textContent,
        minimized: w.el.dataset.state === 'minimized',
        active: id === focusedId && w.el.dataset.state !== 'minimized',
      };
    });
  }

  /** 壳层收场（logout / destroy）：带子的全局监听（键位、resize、减弱动效
   *  开关）跟着撤——wm 不再有「窗口即全局状态」，泄漏点只剩这一处。 */
  function destroy() {
    document.removeEventListener('fullscreenchange', onFullscreenChange);
    band.destroy();
  }

  return {
    open, close, focus, minimize, kindOf, toggleFullscreen, setTitle, setTabs,
    list, relayout, destroy, serialize,
    get focused() { return focusedId; },
    has: (id) => windows.has(id),
    instanceOf: (id) => windows.get(id)?.instance || null,
    ids: () => [...windows.keys()],
    /* 滚动带补的两条一级直达入口（Alt+←/→ 切焦点、Alt+Shift+←/→ 带上移位、
       Alt+W 移出工作区 由 scroll_band.js 自己挂着，App 与桌面壳不必接）；
       band 供取证与复用。 */
    move: (id, delta) => band.move(id, delta),
    stepFocus: (delta) => band.step(delta),
    band,
  };
}
