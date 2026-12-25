/* ============================================================================
   edesk v2 · term-tabs.js — 「终端」App 的多标签 + 分屏宿主
   （批㊵② 多标签 2026-10-17 批复；批㊷ 分屏 2026-10-17 批复，Tabby 布局复刻）。

   两层结构：会话清单在**左栏 SESSIONS**（term-full.js 那份投影，2026-11-15 批复 B
   之后顶栏不再有第二排页签，标题栏插槽只剩分屏／设置两颗动作钮），每个会话体内
   是 1–2 个窗格（.term-split > .term-pane，中间一条可拖的分隔条）。窗格本体
   一行不改：term.js 在批册② 就做成可多实例（每实例自己的 tag 收养 term.opened、
   自己的 session_id 过滤输出、自己的 activeTerm 键入认领），本文件只做宿主：
   开／切／关、焦点归位、状态说给窗标题。持久化只有一种：刷新恢复（批次
   「会话恢复」2026-12-11）——标签清单经 snapshot() 交给 restore.js 落
   sessionStorage，起段按它复开并把 session_id 交给 term.js 挂回；跨重启复开仍然没有。

   配额：TAB_MAX 6 ＝ 后端 max_sessions 的默认值，一个标签就是一只 shell 会话。
   （2026-11-15 分屏撤除：先前这条写的是「TAB_MAX 3 × PANE_MAX 2 ＝ 6」，
   用户口径「你为什么要加一个分屏的功能啊」→ 窗格这一层整个退场，
   6 的额度全给标签，不再拿一半去换同屏两格。）

   批 B7（2026-11-12 冲刺册 v7.3 的 Terminal B7 条目）在三件事上补了口子：
   ① 标签可重命名——2026-11-15 收掉弹窗那一版：原先三个入口（左栏 SESSIONS 行上
      双击／该行聚焦时 F2／窗格右键菜单「重命名标签」）都弹 askModal 问名字，
      用户口径「应用内的操作有些也是多余的。比方说，重命名标签。还弹个窗口」⇒
      输入框直接长在左栏名字那一格上（term-full.js 的 beginRename），Enter 交、
      Esc 撤、点到别处也交；本文件只剩 setSessionName(i, text) 这一颗接收钮，
      右键菜单那一项连带撤掉（右键只剩复制／粘贴／全选）。名字只存 tab.title，
      活在内存里（2026-12-06 起快照退役，改名不再落盘）；左栏行标题、
      关闭钮 aria-label、改名输入框的占位都同源，都由 tabName() 现算。
   ② Ctrl+Tab / Ctrl+Shift+Tab 环形切标签——挂在已有的 document 捕获层里单开一支
      （旧守卫 `!ev.shiftKey` 即 return，Ctrl+Tab 落不进去，故不复用）。
      键位保留风险见 onGlobalKey 上方注释与真按键取证记录。
   ③ 关闭标签过 askConfirm 二次确认——await 在 destroy 之前，点「取消」／Esc／点遮罩
      一律零副作用（不杀会话、不关标签、不改下标、不写快照）。
   顺带交代一条历史坑（取证量出来的，不是猜的）：老代码起阶段 addTab()→select()→
   persist() 抢在 store.getItem 之前落盘，把上一轮的标签数／分屏／活动位整个盖掉，
   「刷新恢复标签」这一条从来没成立过。2026-12-06 用户口径「彻底不恢复上次会话」
   ⇒ 读写两头一起退役，这条坑连带消失。
   ========================================================================== */

import { h } from './dom.js';
import { icon } from './icons.js';
import { createTerminal } from './term.js';
import { askConfirm } from './confirm.js';
import { schedule as snapDirty } from './restore.js';
import { applyElyLook, applyElyLookNow, onElySettings } from './ely-settings.js';

/* 一标签一会话（分屏 2026-11-15 撤除后不再有 ×PANE_MAX 那层乘数）。
   TAB_MAX 直接吃满后端 max_sessions＝6：先前 3 是按「3 标签 × 2 窗格」凑的配额，
   窗格没了还留 3，等于凭空少一半会话数。 */
const TAB_MAX = 6;

/** APPS.terminal 的工厂。非 admin 没有会话可开，标签条演的是空壳，直接把窗交回
 *  term.js 的诚实卡（批①撤「再来开一个」钮之后，那张卡就是全部）。
 *  2026-11-15 放开终端多开：本窗的 id 与标题口径由壳层经 ctx 递进来（winId /
 *  winLabel），不再写死 'terminal'——写死会让第 2 扇的页签栏与状态说给第 1 扇的
 *  标题栏，两扇窗互相盖掉对方的话。 */
export function createTerminalTabs(main, ctx) {
  if (!ctx.isAdmin()) return createTerminal(main, ctx);
  const winId = ctx.winId || 'terminal';
  const winLabel = ctx.winLabel || 'Terminal';

  // 与批册终端同款铺满口径：窗口体的纸边内距撤掉，净区由标签页自己吃掉。
  main.dataset.flush = 'true';
  const stage = h('div.termstage');
  main.append(stage);

  const empty = h('p.termstage__empty', { role: 'status' },
    // 栏名与 term-full.js 的 COL_NAME 同词（那边是权威口径，这里只把话说到同一枚栏上）。
    '没有会话，点左侧 Session 栏的加号开一个');

  /* 顶栏页签条（2026-11-15 用户批复 B）：左侧 SESSIONS 栏与顶栏那一排画的是**同一批
     会话**，两处并存＝同一份数据演两遍，用户拿截图对质「为什么还会有一个在顶部的」。
     B＝留左栏、撤顶栏，所以 tab.el／list 这一整套节点连它的 CSS 一起拆了：留着不挂
     就是死代码，render() 也不许再往不在屏幕上的盒子里写文案。
     标题栏插槽现在一颗钮都不放（分屏那颗 2026-11-15 撤，齿轮那颗 2026-12-05 撤，见下）。
     被撤掉那条列表原本兼着两个改名入口（双击页签、页签聚焦时 F2）——两条都迁到
     SESSIONS 行上（term-full.js → 就地输入框 → inner.setSessionName），改名这条路不许因为撤一条栏
     就少一路；新建钮也由 SESSIONS 栏头那颗 + 接管（同一个 addTab）。 */
  /* 分屏（2026-11-15 用户口径「你为什么要加一个分屏的功能啊」）：标题栏那颗钮、
     右键菜单两项、Ctrl+Shift+D、分隔条拖动、快照 layout 五件一并撤除，
     一个标签恒一个窗格。.term-split 那层壳保留（窗格容器本身，CSS 挂在它上面）。 */
  /* 齿轮那颗 ⚙ 连同「终端设置」浮层整族删除（2026-12-05 用户口径「终端设置，
     我觉得吧，把它删掉。不太符合这个主题」）：标题栏插槽不再放任何东西，
     Ctrl+, 那条键位一并撤下。
     观感接线与那颗钮各管各的：拆钮不会掉色。下面三条是后端那份 settings 刷到
     终端上的唯一通路，一行都没跟着撤——主题/字号/透明度仍照后端真值落在终端上，
     只是改它们的地方搬到了主机侧（一条命令，不在应用窗口里摆输入框）。 */
  let elySnapshot = null;

  function setLook() {
    applyElyLook(stage, elySnapshot);
    /* 字号/行高/padding 变了 = 单元格度量变了，但容器净尺寸没变 →
       ResizeObserver 不会再来第二次，行列会永远停在旧字宽那组数（与等宽字体
       异步到位同一类坑）。每个窗格都要显式重量一次。 */
    for (const t of tabs) for (const p of t.panes) p.inst?.refit?.();
  }
  onElySettings((s) => { elySnapshot = s; setLook(); });
  applyElyLookNow(stage).then((s) => { elySnapshot = s; setLook(); }).catch(() => { /* 读不到就保持我方默认观感 */ });

  const tabs = [];          // { page, split, panes, activePane, title, confirming }
  let activeIdx = -1;
  let closed = false;       // 关窗后异步恢复回调不许再往已销毁的窗里塞标签

  /* ---- 状态：只有活动标签的活动窗格说话（批十八口径「状态进标题栏」） -- */
  function activeTab() { return tabs[activeIdx] || null; }
  function publish(text) { ctx.winTitle(winId, text ? `${winLabel} — ${text}` : winLabel); }
  function sayStatus(tab, pane, text) {
    pane.status = text;
    if (tabs[activeIdx] === tab && tab.panes[tab.activePane] === pane) publish(text);
  }
  function publishTab(tab) {
    if (tabs[activeIdx] !== tab) return;
    publish(tab.panes[tab.activePane]?.status || '');
  }

  /* ---- 外观同步 ---------------------------------------------------------- */
  /* 会话名（批 B7 ①「可重命名」）：用户改过名就用自己的名，否则回默认「终端 N」。
     名字只有一个来源（本函数）：左侧 SESSIONS 那一列的名字、行标题、关闭钮的
     aria-label、改名弹窗与关闭确认弹窗的文案都从这里取，几处不会各说各话。 */
  const NAME_MAX = 40;      // 超长名截断：左栏定宽 240，名字那一格吃省略号，不拦会挤爆目录那一列
  function defaultName(i) { return `终端 ${i + 1}`; }
  function tabName(tab, i) {
    const custom = String(tab.title || '').trim();
    return (custom || defaultName(i)).slice(0, NAME_MAX);
  }

  function render() {
    /* 顶栏页签条撤掉之后（2026-11-15 批复 B），这一轮只管**内容侧**的两面旗：
       哪一页在显示、这一页有几个窗格。标签名／ aria-label／关闭钮的文案不在这里写
       了——那些节点归左侧 SESSIONS 栏（sessionRows() → term-full.js 的 renderSessions），
       一处一份，不再有第二个盒子跟着改。 */
    for (let i = 0; i < tabs.length; i += 1) {
      const t = tabs[i];
      t.page.dataset.on = i === activeIdx ? 'true' : 'false';
      t.split.dataset.panes = String(t.panes.length);
    }
    empty.hidden = tabs.length > 0;
    publishSessions();
  }

  /* ---- 左栏 Sessions 的对外视图（批 F1：完整终端三栏里的左那一栏） ---------
     那一列与顶栏这一排页签**是同一批标签的两种看法**：这里只把既有的 tabs[]
     投影出去——名字仍走 tabName()（改名只有一个入口），目录仍走 term.js 从
     term.cwd 帧拿到的那个值（前端一个字都不猜）。不自建第二份会话表，
     规格第七章「代码里只允许有一处实现」在这一条上是有牙齿的。
     行上的动作（切／新建／关／改名）也一律转回既有的 select / addTab / closeTab /
     setSessionName：
     左栏不另开一条关标签的路，批 B7 ③ 那道二次确认因此自动生效。 */
  const sessionSubs = new Set();
  /* 「这条格子已经从挂回退成新开」的订阅者（term-full 用它补敲 boot 那一行）。
     只有带 seed 起格的窗格会喊，且只在号真的换了的时候喊一次口径由 term.js 的
     termSession 回调保证（term.opened 才报号，挂回走的是 term.attached）。 */
  const freshSubs = new Set();
  function sessionRows() {
    return tabs.map((t, i) => {
      const pane = t.panes[t.activePane] || t.panes[0] || null;
      return {
        index: i,
        name: tabName(t, i),
        dir: pane?.cwd || '',
        status: pane?.status || '',
        panes: t.panes.length,
        active: i === activeIdx,
      };
    });
  }
  function publishSessions() {
    snapDirty();
    if (!sessionSubs.size) return;
    const rows = sessionRows();
    for (const cb of sessionSubs) { try { cb(rows); } catch { /* 订阅者自己负责 */ } }
  }

  /* 落盘侧整族退役（2026-12-06 用户口径，缘由见下方「起」段）：原先这里把
     {tabCount, active, titles} 写进 IndexedDB 的 terminal.v1，配合「起」那段读回恢复。
     两头一起删干净——不留在屏幕上看不见的第二条真值路径。
     2026-12-11 接回来的 snapshot()/snapDirty() 不是那条老路：它不自己挑时机、也不自己
     挑落点，只在变化时喊 restore.schedule()；键名、去抖、刷新判据全在 restore.js。 */

  /* ---- 改名（批 B7 ①；2026-11-15 撤掉弹窗那一版）：唯一写 t.title 的入口 ----
     输入框直接长在左栏名字那一格上（term-full.js 的 beginRename），本函数只接收
     结果，不再 askModal 问一遍。留空／全空格＝清除自定义名，tabName() 自动回到
     默认名「终端 N」。下标由调用方给（它来自当前这一帧的行），越界就不写、不猜。 */
  function setSessionName(i, text) {
    if (closed) return;
    const tab = tabs[i];
    if (!tab) return;
    tab.title = String(text == null ? '' : text).trim().slice(0, NAME_MAX);
    render();                                 // 左栏那一列与关闭钮 aria-label 在这一句里同步
  }

  /* ---- 窗格：一个 .term-pane ＝ 一个终端实例 ＝ 一只 shell 会话 ----------- */
  function makePane(tab, seed) {
    const pane = { host: null, inst: null, status: '', cwd: '', session: null, closeEl: null };
    pane.closeEl = h('button.term-pane__x', {
      type: 'button',
      attrs: { 'aria-label': '关闭本会话' },
      onclick: (ev) => { ev.stopPropagation(); closeTab(tab); },
    }, icon('x') || '×');
    pane.host = h('div.term-pane', {
      dataset: { focus: 'false' },
      onpointerdown: () => focusPane(tab, pane),
    }, pane.closeEl);
    tab.split.append(pane.host);
    const myCtx = {
      ...ctx,
      /* 刷新恢复（批次「会话恢复」2026-12-11）：seed.session 非空 ⇒ 这一格不新开
         shell，而是把上一轮那条 session_id 挂回去（term.js 见 sid 已存在就不发
         term.open，boot 一次都不重跑）。挂不回时 term.js 自己退回新开那条路。 */
      resumeSession: seed?.session || null,
      termSession: (v) => {
        if (seed?.session && v && v !== seed.session) {
          for (const fn of [...freshSubs]) { try { fn(); } catch { /* 订阅者自己兜 */ } }
        }
        pane.session = v;
        snapDirty();
      },
      termStatus: (text) => sayStatus(tab, pane, text),
      termFocused: () => focusPane(tab, pane),
      /* 窗格右键已于 2026-11-28 整族撤下（改名改走就地输入框，复制/粘贴/全选归键），
         这里不再往 term.js 追加任何菜单项。 */
    };
    pane.inst = createTerminal(pane.host, myCtx);
    // 批 F1：目录变化只往左栏那一列推，不碰页签条——页签上从来不放路径（会挤爆）。
    pane.inst.onCwd?.((v) => { pane.cwd = v; publishSessions(); });
    tab.panes.push(pane);
    return pane;
  }

  function focusPane(tab, pane) {
    const i = tab.panes.indexOf(pane);
    // 幂等：pane.inst.activate() → kbd.focus → term.js claim → 回调这里，
    // 已经归位就不再往下走，否则 focusPane↔activate 互相调用成死循环。
    if (i < 0 || tab.activePane === i) return;
    tab.activePane = i;
    for (const p of tab.panes) p.host.dataset.focus = p === pane ? 'true' : 'false';
    publishTab(tab);
    pane.inst?.activate?.();
  }

  /* ---- 分 / 合：已整体撤除（2026-11-15 用户口径「你为什么要加一个分屏的功能啊」）
     splitTab / closePane / 分隔条拖动 / 比例 clamp / 快照 layout 五件一起走，
     不留「入口没了但机器还在转」的半截。一个标签恒一个窗格；
     .term-split 这层壳保留（它是窗格容器本身，CSS 与挂载路都挂在它上面）。 */

  /* ---- 标签：开 / 切 / 关 ------------------------------------------------ */
  function addTab(seed) {
    if (closed || tabs.length >= TAB_MAX) return null;
    const tab = {
      page: null, split: null,
      panes: [], activePane: 0,
      title: String(seed?.title || '').trim().slice(0, NAME_MAX), confirming: false,
    };
    tab.page = h('div.termstage__page');
    tab.split = h('div.term-split', { dataset: { dir: 'solo', drag: 'false' } });
    tab.page.append(tab.split);
    stage.append(tab.page);

    tabs.push(tab);
    makePane(tab, seed);
    select(tabs.length - 1);
    return tab;
  }

  function select(i) {
    if (i < 0 || i >= tabs.length) return;
    activeIdx = i;
    render();
    const tab = tabs[i];
    tab.panes[tab.activePane]?.inst?.activate?.();
    publishTab(tab);
  }

  /* ---- 关闭标签：先问一声，取消＝零副作用（批 B7 ③） --------------------
     口径照 editor.js:1549（deskicons.js:266 同一条路，但该文件 2026-11-21 已退役）：
     askConfirm 在任何 kill 动作之前
     await，false 直接 return——不销毁实例、不动 DOM、不改 tabs。
     参数从下标改成**标签对象**：弹窗一挂就是几百毫秒，期间用户完全可能关掉别的
     标签让下标整体前移，按对象重新定位才关得对。 */
  async function closeTab(tab) {
    if (closed || !tab || tabs.indexOf(tab) < 0) return;
    if (tab.confirming) return;                 // 连点关闭钮只叠一层模态
    const panes = tab.panes.length;
    const name = tabName(tab, tabs.indexOf(tab));
    tab.confirming = true;
    let yes = false;
    try {
      yes = await askConfirm('关闭终端标签',
        `「${name}」将关闭，${panes > 1 ? `其中 ${panes} 个窗格` : '它的'} shell 会话会被结束（输出不留存）。确定关闭吗？`,
        true);
    } finally {
      tab.confirming = false;
    }
    if (!yes) return;                           // 取消：一条副作用都不许有
    if (closed) return;
    const i = tabs.indexOf(tab);                // 弹窗期间的位置漂移在此重算
    if (i < 0) return;                          // 期间已被关掉：什么都不做
    removeTab(i);
  }

  function removeTab(i) {
    const t = tabs[i];
    if (!t) return;
    for (const p of t.panes) {
      try { p.inst?.destroy?.(); } catch { /* 各自清理 */ }
    }
    t.page.remove();
    tabs.splice(i, 1);
    // 关活动标签左边的：下标整体前移一位；关活动标签本身：落到前一个（没有就 0）。
    if (i <= activeIdx) activeIdx -= 1;
    if (activeIdx >= tabs.length) activeIdx = tabs.length - 1;
    if (tabs.length === 0) {
      activeIdx = -1;
      render();
      publish('');
      return;
    }
    render();
    tabs[activeIdx].panes[tabs[activeIdx].activePane]?.inst?.activate?.();
    publishTab(tabs[activeIdx]);
  }

  /* ---- 快捷键（T 新标签 / W 关标签；分屏的 D 已随功能一起撤） -------------
     挂在 document 捕获层而不是标签体内：批廿九 实锤 kiosk 里 1px 输入捕获器
     的焦点会被复位到 BODY，键事件根本进不到 stage，只在全窗 active 时兜住。 */
  function isEditable(el) {
    return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA'
      || el.tagName === 'SELECT' || el.isContentEditable);
  }
  /* 批 B7 ②：Ctrl+Tab 顺切 / Ctrl+Shift+Tab 逆切，环形（到尾回到 0）。
     单开一支，**不复用**下面那条 `!ev.ctrlKey || !ev.shiftKey` 守卫——那条把
     Ctrl+Tab（shiftKey=false）直接挡在门外，两档键型不同档不能混。 */
  function cycleTab(step) {
    if (tabs.length < 2 || activeIdx < 0) return false;
    const n = tabs.length;
    select(((activeIdx + step) % n + n) % n);
    return true;
  }
  function onGlobalKey(ev) {
    const winEl = main.closest('[data-active]');
    if (!winEl || winEl.dataset.active !== 'true') return;
    const ae = document.activeElement;
    if (isEditable(ae) && !ae.classList.contains('term__kbd') && !main.contains(ae)) return;
    if (ev.key === 'Tab' && ev.ctrlKey && !ev.altKey && !ev.metaKey) {
      if (cycleTab(ev.shiftKey ? -1 : 1)) ev.preventDefault();
      return;
    }
    if (!ev.ctrlKey || !ev.shiftKey || ev.altKey) return;
    const m = ev.key.toLowerCase();
    if (m !== 't' && m !== 'w') return;
    const tab = activeTab();
    if (m === 't') { if (tabs.length < TAB_MAX) addTab(); }
    else if (tab) closeTab(tab);
    ev.preventDefault();
  }
  document.addEventListener('keydown', onGlobalKey, true);

  /* ---- 起 ---------------------------------------------------------------- */
  /* 会话快照整族删除（2026-12-06 用户口径「彻底不恢复上次会话，不留『恢复上次会话』
     开关，相关持久化恢复逻辑直接去掉」）。旧这一段读 IndexedDB 的 `terminal.v1`，把
     上一轮的标签数、活动位、自定义名补开出来——「网页端关掉再重进，之前打开的程序
     还保留着」的一半根因就在这儿（另一半是桌面壳的窗口快照，见 desktop.js 与
     scroll_band.js）。新口径只有一句：**一窗一格起步，什么都不回收**。
     改名照旧可用（setSessionName 只改内存里的 t.title），只是不再落盘。 */
  /* ---- 起：刷新恢复（批次「会话恢复」2026-12-11） -------------------------
     ctx.resume 由桌面壳复开这一扇窗时递进来，形状 {tabs:[{session,cwd,title}],active}，
     来源是 sessionStorage 里那份快照——只有刷新才有（新标签没有、关标签即散）。
     有 seed 就按 seed 复开每一格并把原 session_id 交给 term.js 挂回；没有则照旧
     一窗起步开一条新 shell（2026-12-06 那条「什么都不回收」的口径在这里仍然是默认路）。
     去重与限长：号最多 TAB_MAX 枚、重复号只认第一次——快照写坏了也不该让两个窗格
     抢同一条会话（互相截屏），非法字符直接当没有号。 */
  const seedTabs = Array.isArray(ctx.resume?.tabs) ? ctx.resume.tabs : null;
  let restoredAny = false;
  if (seedTabs && seedTabs.length) {
    const taken = new Set();
    for (const s of seedTabs) {
      if (tabs.length >= TAB_MAX) break;
      const raw = typeof s?.session === 'string' ? s.session.slice(0, 64) : '';
      const reusable = raw && /^[ -~]+$/.test(raw) && !taken.has(raw) ? raw : '';
      if (reusable) taken.add(reusable);
      const tab = addTab({ session: reusable, title: s?.title });
      if (!tab || !reusable) continue;
      restoredAny = true;
      const pane = tab.panes[0];
      pane.session = reusable;
      pane.cwd = String(s?.cwd || '').slice(0, 512);
      pane.status = '挂回中…';
    }
    if (!tabs.length) addTab();
    const at = Number(ctx.resume.active);
    select(Number.isInteger(at) && at >= 0 && at < tabs.length ? at : tabs.length - 1);
  } else {
    addTab();
  }

  stage.append(empty);
  render();

  return {
    activate() {
      const tab = activeTab();
      tab?.panes[tab.activePane]?.inst?.activate?.();
    },
    /** 面板「在终端执行」的落点（Git 包 G12 / Files 包 F3）：填进**当前活动格子**的
     *  输入行，不执行。外面拿到的是本对象（wm.instanceOf('terminal') / ctx.appInstance），
     *  摸不到里面的 pane，所以路由只在这一处做。没有标签／没有实例时如实返回 false。 */
    stage(text) {
      const tab = activeTab();
      return Boolean(tab?.panes[tab.activePane]?.inst?.stage?.(text));
    },
    input(data) {
      const tab = activeTab();
      return Boolean(tab?.panes[tab.activePane]?.inst?.input?.(data));
    },
    metrics() {
      const tab = activeTab();
      return tab?.panes[tab.activePane]?.inst?.metrics?.() || null;
    },
    /** 启动命令（TUI 框架，2026-11-16）：把一整行交给当前活动格子**真跑**。
     *  与 stage 的差别就一条：inject 发回车（term.js 的 inject，会话没开时
     *  它自己排队等 term.opened）。路由仍只在这一处，外面摸不到 pane。 */
    run(line) {
      const tab = activeTab();
      return Boolean(tab?.panes[tab.activePane]?.inst?.inject?.(line));
    },
    /** 鸟瞰（Overview）的一面只读镜子：当前活动格子的会话是否活着。
     *  与 stage 同一条路由——外面拿到的是本对象，摸不到 pane，不转发这一句
     *  鸟瞰卡片上的存活徽标就只能说「未知」，而 term.js 那边其实一直知道。 */
    ready() {
      const tab = activeTab();
      return Boolean(tab?.panes[tab.activePane]?.inst?.ready?.());
    },
    /* ---- 批 F1：完整终端左栏 Sessions 的读与写 ------------------------------
       读＝sessionRows() 的投影；写＝转回本文件既有的那几个动作，不另开路。
       宿主（term-full.js）只拿这一面，摸不到 tabs[]，也就没法把标签数组改乱。 */
    sessions: sessionRows,
    onSessions(cb) {
      if (typeof cb !== 'function') return () => {};
      sessionSubs.add(cb);
      try { cb(sessionRows()); } catch { /* 订阅者首帧自己负责 */ }
      return () => { sessionSubs.delete(cb); };
    },
    selectSession(i) { select(i); },
    newSession() { addTab(); },
    /** 到配额了要说得出为什么停下：顶栏那颗 + 撤掉后，新建这一条只剩 SESSIONS
     *  栏头一个入口，宿主靠它决定钮是禁用还是照常点（禁用态由宿主画，理由写在这）。 */
    canNewSession() { return tabs.length < TAB_MAX; },
    sessionMax() { return TAB_MAX; },
    closeSession(i) { const t = tabs[i]; if (t) closeTab(t); },
    /** 改名（原顶栏页签的双击／F2 两条路，随页签条一起搬到左栏；2026-11-15 撤弹窗
     *  改就地输入）。唯一写入口是 setSessionName() → tab.title，左栏那一列是触发处，
     *  本函数是它落名的地方——名字字段不许有第二处写。 */
    setSessionName(i, text) { setSessionName(i, text); },
    /** 批 F1：把一段路径/命令交给**当前活动格子**的输入行并抢焦点。
     *  规格 2.3 第 3 条要的是「一键动作 + 可见的焦点变化」，所以这里必须
     *  连着 activate() 一起做：只填不抢焦点＝用户还得自己点一下终端，
     *  那条契约就只剩一半。 */
    handoff(text) {
      const tab = activeTab();
      const pane = tab?.panes[tab.activePane];
      if (!pane?.inst?.stage?.(text)) return false;
      pane.inst.activate?.();
      focusPane(tab, pane);
      return true;
    },
    /* ---- 刷新恢复的读侧（批次 2026-12-11）---------------------------------
       只出数据、不落盘：写快照的地方全仓只有 restore.js 一处，本文件只负责在变化
       时喊一声 snapDirty()（挂在 publishSessions 上，切标签／改名／目录变了都算）。 */
    snapshot() {
      return {
        active: activeIdx,
        tabs: tabs.map((t) => {
          const p = t.panes[t.activePane] || t.panes[0] || null;
          const sid = p?.inst?.session?.() ?? p?.session ?? null;
          return {
            session: sid || null,
            cwd: p?.cwd || '',
            title: t.title || '',
            active: t === tabs[activeIdx],
          };
        }),
      };
    },
    /** term-full.js 用：这一扇是挂回旧会话起来的，boot 那一行就别再敲了
     *  （重敲等于往正在跑的 htop 屏幕上再发一行「htop」）。 */
    /** 挂回失败退成新开时的通知口（见上面 freshSubs 的注释）。返回撤订函数。 */
    onFresh(fn) {
      if (typeof fn !== 'function') return () => {};
      freshSubs.add(fn);
      return () => freshSubs.delete(fn);
    },
    isRestored: () => restoredAny,
    destroy() {
      closed = true;
      document.removeEventListener('keydown', onGlobalKey, true);
      for (const t of tabs) {
        for (const p of t.panes) {
          try { p.inst?.destroy?.(); } catch { /* 各自清理 */ }
        }
      }
      tabs.length = 0;
      activeIdx = -1;
      sessionSubs.clear();
      freshSubs.clear();
      ctx.winTabs(winId, null);   // 撤掉标题栏插槽，别让下次开窗拿到旧条
      delete main.dataset.flush;
    },
  };
}
