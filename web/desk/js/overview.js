/* ============================================================================
   edesk v2 · overview.js — 鸟瞰（Mission Control 形态，2026-11-15 推倒重写）。
   --------------------------------------------------------------------------
   用户口径逐字：「Overview视图要的是 Mission Control 那种：中间缩小实景桌面 +
   左右两列窗口缩略 + 拖动/快捷键选中后按排布套位。把原来的那些全都撤掉，重写。」
   旧实现那一屏卡片网格（卡片 = 标题 + 摘要文字）整块退役，换成三件事：
     ① 中间是**真桌面缩小**，不是画出来的替身：本文件不复制任何窗口节点、
        不起 canvas 镜像、不截图。缩放由 overview.css 给 .desk__surface 挂
        transform: scale()，壁纸是它的兄弟层所以原地不动（规格 §6.1 硬约束）。
     ② 左右两列 = 带上顺序的投影：前半进左列、后半进右列，读的都是 wm.list()，
        列内自上而下 ≡ 带上自左而右（焦点是谁由卡片描边说，不由摆位说）。
     ③ 动作只有两个入口，且都回打带子既有的真值操作，本文件不持有一份几何：
        · 拖放（pointer 事件，触屏也能用；HTML5 DnD 在掌机上不工作）
        · 键位（[ ] 移位、M 停泊、Enter 聚焦退出、↑↓←→ 换选）
        落点一律是 wm.move / wm.minimize / wm.focus——与窗控钮、Alt+←→、
        点两侧邻窗同一批 API（派发件第 5 条「不许各写一份」）。
        布局不在这里排：只有单窗独占与两窗并行两种，由带子按未停泊窗数自动定
        （□ 那颗钮可点名），鸟瞰里拖到中央＝聚焦那扇，尺寸一个像素都不动。

   为什么实景不吃指针：.desk__surface 被 scale 之后，窗口里的终端仍按
   getBoundingClientRect 反推格子坐标，缩放态下点哪一格都算不准。所以纱幔
   吃满整屏（点击 = 退出），要进哪扇就点它的缩略卡或按 Enter——退出后
   wm.focus 已经把真窗口摆好，用户在**未缩放**的那一帧里继续操作。

   红线自查：零 innerHTML、零色值、位移只经 --ovv-dx/--ovv-dy 两条自定义属性
   （与带子的 --band-x 同一条「几何=数据」豁免口径），只动 transform/opacity。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { icon } from './icons.js';

/* 缩略卡里那几行屏面文字：取**最下面**的非空行（最近的输出），不是首行——
   鸟瞰要回答的是「这扇窗现在在干什么」，首行往往是几个小时前敲的命令。 */
const THUMB_LINES = 3;
/* 位移超过这个像素数才算拖动，否则算点击（与带子 §5.2 的 6px 阈值同判据）。 */
const DRAG_PX = 6;

/* 2026-11-16 用户口径「底部的这个逻辑使用起来比较讨厌，请你把它删掉」＋
   「只有这两种情况：窗口独占、两个窗口并行」——底部那排「三栏/两栏/单列/回档位/
   停泊」套位条整块退役。带宽由带子按布局在 CSS 里定（2026-12-05 起只剩一种：
   单窗占满＋两侧 peek 边），鸟瞰里只剩两件事：点缩略卡＝跳到那扇窗、
   把卡拖到中央＝同上；拖到左右两列＝在带上换个位置。 */

/** 终端会话存活：只认实例自己报的 ready()，绝不拿标题文案猜。 */
function liveOf(instance) {
  if (!instance || typeof instance.ready !== 'function') return 'none';
  try { return instance.ready() ? 'live' : 'dead'; } catch { return 'unknown'; }
}

/** 缩略内容：终端取屏面**最下面**的非空行（最近的输出），不是首行——鸟瞰要回答的是
 *  「这扇窗现在在干什么」，首行往往是几个小时前敲的命令。非终端窗没有 .term__screen，
 *  退一步取窗口体自己的前几行（文件列表/设置分区/编辑器都是「一行一项」的 DOM），
 *  取不到就留白：宁可空着，也不拿图标冒充内容。 */
function tailLines(winEl, max) {
  if (!winEl) return [];
  const pane = winEl.querySelector('[data-focus="true"]') || winEl;
  const box = pane.querySelector('.term__screen');
  if (box) {
    const out = [];
    for (let i = box.children.length - 1; i >= 0 && out.length < max; i -= 1) {
      const t = String(box.children[i].textContent || '').trimEnd();
      if (t.trim()) out.unshift(t);
    }
    return out;
  }
  const body = winEl.querySelector('.window__body');
  if (!body) return [];
  const out = [];
  for (const row of body.querySelectorAll('li, tr, .row, [role="row"], button, a')) {
    if (out.length >= max) break;
    const t = String(row.textContent || '').replace(/\s+/g, ' ').trim();
    if (t) out.push(t.length > 46 ? `${t.slice(0, 46)}…` : t);
  }
  return out;
}

/**
 * @param wm      窗口层：清单/焦点/聚焦/套位/移位/停泊的唯一入口
 * @param apps    Map<key, 登记项>，取 icon/abbr（与岛任务位同源）
 * @param hostEl  浮层挂载点（与启动器同款：document.body + fixed）
 */
export function createOverview({ wm, apps = new Map(), hostEl } = {}) {
  const cards = new Map();          // id -> {el,titleEl,stateEl,thumbEl,noEl}
  let isOpen = false;
  let entryId = null;               // 进入前的焦点窗：Esc 要还给它
  let selId = null;                 // 鸟瞰里的光标（与带子的真焦点刻意分开）
  let lastIds = '';                 // 集合指纹：只有它变了才重建卡片
  let drag = null;                  // {id, el, x0, y0, on, over}
  let suppressClick = false;        // 拖动收尾那一下不算点击

  const scrim = h('div.overview__scrim', { attrs: { 'aria-hidden': 'true' }, onclick: () => hide() });
  const railPrev = h('div.overview__rail.overview__rail--prev', {
    dataset: { rail: 'prev', drop: 'rail' },
    attrs: { role: 'group', 'aria-label': '窗口带前半（带上顺序自上而下）' },
  }, h('p.overview__railtip', {}, '左列还没有窗口'));
  const railNext = h('div.overview__rail.overview__rail--next', {
    dataset: { rail: 'next', drop: 'rail' },
    attrs: { role: 'group', 'aria-label': '窗口带后半（带上顺序自上而下）' },
  }, h('p.overview__railtip', {}, '右列还没有窗口'));

  /* 中央舞台＝整块落点：点它退出鸟瞰，把卡拖到它上面＝聚焦那扇窗。
     底下不再压一条套位条，中央整片都是「拖到这里就跳过去」的热区。 */
  const stage = h('div.overview__stage', {
    dataset: { drop: 'focus' },
    onclick: () => hide(),
  });

  const empty = h('p.overview__empty.empty-state', { hidden: true }, '');
  const element = h('div.overview', {
    dataset: { state: 'off' },
    attrs: { role: 'dialog', 'aria-modal': 'true', 'aria-label': '鸟瞰：所有窗口' },
    hidden: true,
  }, scrim, railPrev, stage, railNext, empty);

  if (hostEl) hostEl.appendChild(element);
  /* 键位一直在构造期挂、销毁时才撤（2026-12-11 之前那是必需的：入口键 Ctrl+O 得在
     面板关着时也听得见）。入口键删了以后这里只剩面板内按键，挂撤时机用不着改，
     onKey 第一道 `if (!isOpen) return` 就把关着的时候全放行了。 */
  document.addEventListener('keydown', onKey, true);

  /* ---- 卡片：结构只在集合变化时重建，其余就地改 ------------------------ */

  function buildCard(row) {
    /* 应用标记按基名查登记表：多开那几扇 id 带序号（terminal-2），直查会退化成
       「标题前三字」——图标与简称该和首扇一模一样。 */
    const app = apps.get(wm.kindOf(row.id) || row.id);
    /* 缩略＝一扇迷你窗，不是一张通用卡片（用户 2026-11-15：「为什么不能还原成窗口
       的样子呢，一定要做成这种小卡片吗」）。所以结构照窗本体排：标题栏（应用标记 +
       标题 + 存活 + 序号 + 三颗窗钮的位子）在上，内容区在下，整块按真窗的宽高比缩。
       三颗钮是装饰（aria-hidden，不可点）：能力全在键盘与真窗上，这里不另开一套按钮。 */
    const mark = h('span.overview__mark', { attrs: { 'aria-hidden': 'true' } },
      (app && app.icon ? icon(app.icon) : null) || (app && app.abbr) || String(row.title).slice(0, 3));
    const titleEl = h('span.overview__title', {}, row.title);
    const stateEl = h('span.overview__state', { dataset: { live: 'none' }, hidden: true });
    const chrome = h('span.overview__chrome', { attrs: { 'aria-hidden': 'true' } },
      h('i.overview__chrome-btn', { dataset: { act: 'min' } }),
      h('i.overview__chrome-btn', { dataset: { act: 'max' } }),
      h('i.overview__chrome-btn', { dataset: { act: 'close' } }));
    const bar = h('span.overview__bar', {}, mark, titleEl, stateEl, chrome);
    const thumbEl = h('span.overview__thumb', { attrs: { 'aria-hidden': 'true' } });
    const el = h('button.overview__card', {
      type: 'button',
      dataset: { id: row.id },
      onclick: () => { if (!suppressClick) commit(row.id); },
      onpointerdown: (ev) => beginDrag(ev, ev.currentTarget),
    }, bar, thumbEl);
    return { el, titleEl, stateEl, thumbEl };
  }

  function fillCard(card, row) {
    card.titleEl.textContent = row.title;
    card.el.dataset.active = String(Boolean(row.active));
    card.el.dataset.min = String(Boolean(row.minimized));
    card.el.dataset.sel = String(row.id === selId);
    card.el.setAttribute('aria-label', `窗口 ${row.title}${row.minimized ? '（已停泊）' : ''}`);

    const live = liveOf(wm.instanceOf(row.id));
    card.stateEl.dataset.live = live;
    if (live === 'none') { card.stateEl.hidden = true; card.stateEl.textContent = ''; }
    else {
      card.stateEl.hidden = false;
      /* 文案只说真值；前缀符号（●/○/◇）由 CSS 的 ::before 按 data-live 给。 */
      card.stateEl.textContent = live === 'live' ? '会话在'
        : live === 'dead' ? '会话已断' : '会话状态未知';
    }

    const winEl = document.querySelector(`.window[data-id="${cssIdent(row.id)}"]`);
    /* 比例照真窗缩：量窗口本体的宽高，写成一个纯数字 --ovv-ar，像素仍归 CSS
       （aspect-ratio: var(--ovv-ar)）。停泊那扇不在带子里、量到 0，保留上一次的比例。 */
    if (winEl) {
      const r = winEl.getBoundingClientRect();
      if (r.width > 1 && r.height > 1) card.el.style.setProperty('--ovv-ar', (r.width / r.height).toFixed(3));
    }
    const lines = tailLines(winEl, THUMB_LINES);
    card.thumbEl.replaceChildren(...lines.map((t) => h('span.overview__line', {}, t)));
    card.thumbEl.hidden = lines.length === 0;
  }

  /** 带上顺序的投影：前半进左列、后半进右列（奇数时左列多一枚）。
   *  列内自上而下 ≡ 带上自左而右，所以「拖到哪两枚之间」直接就是带上第几格。
   *  分界点刻意**不跟焦点走**：焦点在带尾时满桌窗口全挤进左列、右列整条空掉，
   *  那不像两列，像一列加一条空缝。焦点是谁由卡片自己的描边说（data-active）。 */
  function project(list) {
    const cut = Math.ceil(list.length / 2);
    return { prev: list.slice(0, cut), next: list.slice(cut) };
  }

  /** 卡片节点在两条列里的摆位：appendChild 移动既有节点 = 就地重排，
   *  不重建 DOM、不丢焦点（列顺序 ≡ 带上顺序，这里只是把它画成两截）。 */
  function layoutRail(railEl, rows) {
    const tip = railEl.querySelector('.overview__railtip');
    if (tip) tip.hidden = rows.length > 0;
    for (const row of rows) {
      const card = cards.get(row.id);
      if (card) railEl.appendChild(card.el);
    }
  }

  function render() {
    const list = wm.list();
    /* 结构只在**集合**变化时动（用排序后的 id 做指纹）：带上换个顺序不是增删
       窗口，跟着重建卡片会把旧节点留在列里——2026-11-15 无头实测按一次 `]`
       之后左列 8 枚卡片、terminal 重复两枚，就是指纹写成了顺序串。
       顺序变化交给 layoutRail：appendChild 移动既有节点即完成重排。 */
    const ids = list.map((w) => w.id).sort().join(' ');
    if (ids !== lastIds) {
      for (const [id, card] of cards) {
        if (!list.some((w) => w.id === id)) { card.el.remove(); cards.delete(id); }
      }
      for (const row of list) if (!cards.has(row.id)) cards.set(row.id, buildCard(row));
      lastIds = ids;
    }
    const { prev, next } = project(list);
    layoutRail(railPrev, prev);
    layoutRail(railNext, next);
    const ordered = [...prev, ...next];
    ordered.forEach((row) => { const c = cards.get(row.id); if (c) fillCard(c, row); });

    empty.hidden = list.length > 0;
    if (!list.length) empty.textContent = '桌面上还没有窗口';
    railPrev.hidden = railNext.hidden = list.length === 0;

    if (!list.some((w) => w.id === selId)) {
      selId = list.some((w) => w.id === entryId) ? entryId
        : (list.some((w) => w.id === wm.focused) ? wm.focused
          : (list[0] ? list[0].id : null));
    }
    paintSel();
  }

  /** 选中态：卡片高亮（布局不再有点选条，真值全在带子那边）。 */
  function paintSel() {
    element.dataset.sel = selId || '';
    for (const [k, c] of cards) c.el.dataset.sel = String(k === selId);
  }

  /* ---- 动作：全部回打 wm/band，本文件不写几何 -------------------------- */

  function rowsNow() {
    const list = wm.list();
    const { prev, next } = project(list);
    return { list, prev, next };
  }

  function select(id) {
    if (!id) return;
    selId = id;
    paintSel();
    for (const [k, c] of cards) c.el.dataset.sel = String(k === id);
    cards.get(id)?.el.focus?.();
  }

  /** 同列上下换选（到端点就停，与带子 step() 同一判据：不循环）。 */
  function moveSel(delta) {
    const { prev, next } = rowsNow();
    const rows = prev.some((w) => w.id === selId) ? prev : next;
    if (!rows.length) return;
    const at = rows.findIndex((w) => w.id === selId);
    const to = Math.max(0, Math.min(rows.length - 1, (at < 0 ? 0 : at) + delta));
    select(rows[to].id);
  }

  /** 跨列换选：← 落到左列末，→ 落到右列首（列内顺序 ≡ 带上顺序，所以这两下
   *  恰好是「往前一列的头 / 往后一列的头」跳，不是随机换位）。 */
  function switchRail(dir) {
    const { prev, next } = rowsNow();
    if (dir < 0) { if (next.some((w) => w.id === selId) && prev.length) select(prev[prev.length - 1].id); }
    else if (prev.some((w) => w.id === selId) && next.length) select(next[0].id);
  }

  function applyMove(delta) {
    if (selId) wm.move(selId, delta);
  }

  function applyPark() {
    if (selId) wm.minimize(selId);
  }

  /** 点缩略卡 / Enter / 拖到中央 = 退出鸟瞰 + 该窗居中聚焦（其余按带子既有的
   *  就近插入留在原位——顺序与居中全归带子，这里一个字都不安排）。 */
  function commit(id) {
    hide({ restore: false });
    if (wm.has(id)) wm.focus(id);
  }

  /* ---- 拖动：pointer 事件自己走，不用 HTML5 DnD（掌机触屏不触发那套） ---- */

  function beginDrag(ev, el) {
    if (ev.button !== 0 || !el?.dataset.id) return;
    drag = { id: el.dataset.id, el, x0: ev.clientX, y0: ev.clientY, on: false, over: null };
    window.addEventListener('pointermove', onDragMove);
    window.addEventListener('pointerup', endDrag, { once: true });
    window.addEventListener('pointercancel', endDrag, { once: true });
  }

  function onDragMove(ev) {
    if (!drag) return;
    const dx = ev.clientX - drag.x0;
    const dy = ev.clientY - drag.y0;
    if (!drag.on) {
      if (Math.hypot(dx, dy) < DRAG_PX) return;
      drag.on = true;
      element.dataset.drag = 'on';
      drag.el.dataset.drag = 'on';   // CSS 里同时把被拖那枚 pointer-events 关掉，
                                     // 否则 elementFromPoint 只会一直摸到自己
      select(drag.id);
    }
    drag.el.style.setProperty('--ovv-dx', `${Math.round(dx)}px`);
    drag.el.style.setProperty('--ovv-dy', `${Math.round(dy)}px`);
    const zone = dropZoneAt(ev.clientX, ev.clientY);
    if (zone !== drag.over) {
      drag.over?.removeAttribute('data-drop-over');
      drag.over = zone;
      zone?.setAttribute('data-drop-over', 'true');
    }
  }

  function dropZoneAt(x, y) {
    const el = document.elementFromPoint(x, y);
    return el && el.closest ? el.closest('[data-drop]') : null;
  }

  function endDrag(ev) {
    window.removeEventListener('pointermove', onDragMove);
    const d = drag;
    drag = null;
    delete element.dataset.drag;
    if (d?.el) {
      delete d.el.dataset.drag;
      d.el.style.removeProperty('--ovv-dx');
      d.el.style.removeProperty('--ovv-dy');
    }
    d?.over?.removeAttribute('data-drop-over');
    if (!d || !d.on) return;
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 0);
    if (!d.over || !wm.has(d.id)) return;
    const kind = d.over.dataset.drop;
    if (kind === 'rail') wm.move(d.id, insertOffset(d.over, d.id, ev.clientY));
    else if (kind === 'focus') commit(d.id);
  }

  /** 落点换算成 move() 的偏移量：带子的 to 是「把被拖那枚摘掉之后」的下标，
   *  所以这里数的也是别的卡片；两列拼起来就是完整顺序，左列起点 0、
   *  右列起点 = 左列里其余那些的个数。 */
  function insertOffset(railEl, id, y) {
    const rows = [...railEl.querySelectorAll('.overview__card')].filter((c) => c.dataset.id !== id);
    let p = rows.length;
    for (let i = 0; i < rows.length; i += 1) {
      const r = rows[i].getBoundingClientRect();
      if (y < r.top + r.height / 2) { p = i; break; }
    }
    const prevOthers = railPrev.querySelectorAll('.overview__card').length
      - (railPrev.querySelector(`.overview__card[data-id="${cssIdent(id)}"]`) ? 1 : 0);
    const to = (railEl === railPrev ? 0 : prevOthers) + p;
    return to - wm.list().map((w) => w.id).indexOf(id);
  }

  /* ---- 开关 ---- */

  function show() {
    if (isOpen) return;
    isOpen = true;
    entryId = wm.focused;
    selId = entryId;
    element.hidden = false;
    element.dataset.state = 'on';
    document.documentElement.dataset.ov = 'on';
    render();
    (cards.get(selId)?.el || railPrev).focus?.();
  }

  /** restore:true = 焦点还给进入鸟瞰前的那一扇。 */
  function hide({ restore = true } = {}) {
    if (!isOpen) return;
    isOpen = false;
    element.dataset.state = 'off';
    delete document.documentElement.dataset.ov;
    const back = restore && entryId && wm.has(entryId) ? entryId : null;
    element.hidden = true;
    if (back && wm.focused !== back) wm.focus(back);
    const active = document.activeElement;
    if (active && element.contains(active)) active.blur?.();
    entryId = null;
    selId = null;
  }

  function toggle() { if (isOpen) hide(); else show(); }

  function onKey(ev) {
    if (ev.repeat) return;
    const mod = ev.ctrlKey || ev.metaKey;
    /* Ctrl+O 入口 2026-12-11 随桌面快捷键一并删掉（用户裁决「桌面原有的那些快捷键
       全都不要了，全部删掉」）。鸟瞰的唯一入口是岛上那颗 ▦（desktop.js 的
       setOverviewOpener），toggle() 仍由它调。下面整段因此只管「面板开着的时候」
       那一族面板内按键——面板内键不算全局快捷键，照旧留着。 */
    if (!isOpen) return;
    const k = String(ev.key || '');
    if (k === 'Escape') { ev.preventDefault(); ev.stopPropagation(); hide(); return; }
    if (k === 'ArrowUp' || k === 'ArrowDown') {
      ev.preventDefault(); ev.stopPropagation(); moveSel(k === 'ArrowUp' ? -1 : 1); return;
    }
    if (k === 'ArrowLeft' || k === 'ArrowRight') {
      ev.preventDefault(); ev.stopPropagation(); switchRail(k === 'ArrowLeft' ? -1 : 1); return;
    }
    if (!mod && !ev.altKey && (k === '[' || k === ']')) {
      ev.preventDefault(); ev.stopPropagation(); applyMove(k === '[' ? -1 : 1); return;
    }
    if (!mod && !ev.altKey && k.toLowerCase() === 'm') {
      ev.preventDefault(); ev.stopPropagation(); applyPark(); return;
    }
    /* 回车/空格留给按钮自己的 click（卡片就是 button，天然可键盘触发）。 */
  }

  /** 窗口集合/顺序/焦点变了：只在开着的时候重画（不许常驻轮询）。 */
  function refresh() { if (isOpen) render(); }

  function destroy() {
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('pointermove', onDragMove);
    delete document.documentElement.dataset.ov;
    element.remove();
  }

  return {
    element, show, hide, toggle, refresh,
    isOpen: () => isOpen,
    /** 取证快照：读 attribute 就够（这仓库实测 dataset 在外部浏览器里会回 {}）。 */
    debug: () => ({
      state: element.getAttribute('data-state'),
      sel: element.getAttribute('data-sel'),
      prev: [...railPrev.querySelectorAll('.overview__card')].map((c) => c.getAttribute('data-id')).join(','),
      next: [...railNext.querySelectorAll('.overview__card')].map((c) => c.getAttribute('data-id')).join(','),
      focused: wm.focused,
      htmlOv: document.documentElement.getAttribute('data-ov'),
    }),
    destroy,
  };
}

/** id 来自 APPS 登记表的字面量，仍按最严口径转义再进选择器。 */
function cssIdent(s) {
  const str = String(s);
  return window.CSS && typeof window.CSS.escape === 'function'
    ? window.CSS.escape(str) : str.replace(/[^\w-]/g, (c) => `\\${c}`);
}
