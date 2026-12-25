/* ============================================================================
   edesk v2 · term-full.js — 完整形态终端的外壳（左 Sessions + 中央舞台）

   壳只做三件事，终端本体一个零件都不重画：
     ① 两栏 flex：Sessions（定宽 240，**不可拖**——用户 2026-11-13 拍板）
        / 中央舞台（挂 createTerminalTabs；齿轮与设置浮层 2026-12-05 整族删除，
        本壳不再给递宿主通道）；
     ② 一个栏开关（栏头一颗，折叠后由贴边竖条常驻接管「再展开」，一级直达）
        + 一条键位（Ctrl+Shift+S；Chrome 把 Ctrl+Shift+B 吃了，所以不用 B）；
     ③ Sessions 列表＝**下面那份 tabs[] 的投影**，不是第二份会话表（规格第七章
        「只允许一处实现」）：名字走 tabName()、目录走 term.cwd、三个动作转回
        select/addTab/closeTab——所以关会话的二次确认（批 B7 ③）自动生效。

   右栏 Git|Files 抽屉整族退役（2026-11-21 用户口径「做减法」）：面板宿主、段选、
   抽屉宽度、Ctrl+Shift+A 与 `term.drawer.v1` 落盘一并撤下，中栏从此拿到整幅净区。

   红线自觉：零 innerHTML、JS 一个色值都不写（W-0）。
   ========================================================================== */

import { h } from './dom.js';
import { icon } from './icons.js';
import { createTerminal } from './term.js';
import { createTerminalTabs } from './term-tabs.js';

/** 左侧会话栏的名字，全族只此一处（栏头／两枚钮的提示／无障碍名都从它派生）。
 *  2026-12-04 用户口径「终端的这个会话栏统一命名成 Session」。 */
const COL_NAME = 'Session';

/** APPS.terminal 的工厂（桌面壳）与 term.html 的宿主（独立审查页）共用这一颗。
 *  非 admin 没有会话可开，侧栏演的是空壳，直接把窗交回 term.js 的诚实只读卡
 *  ——与 term-tabs.js:50 同一口径。
 *  opts.bare＝TUI 框架（2026-11-16 用户口径「它本质上其实就是一个终端…只要把
 *  左右两边那个栏全都给撤掉，然后就是一个框架」）：同一颗壳、同一台终端，
 *  只是左 Sessions 栏连贴边竖条一起不挂，开关键位随之失效。
 *  opts.command＝这扇窗开好会话后立刻跑的那一行（由后台 `edesk sat` 配好、
 *  桌面壳随开窗载荷递进来）；没有＝裸终端。窗内不提供任何命令输入格。 */
export function createFullTerminal(main, ctx, opts = {}) {
  if (!ctx.isAdmin()) return createTerminal(main, ctx);
  const bare = Boolean(opts.bare) || Boolean(ctx && ctx.mobile);

  main.dataset.flush = 'true';

  const state = {
    sessions: !bare,
    dir: '',
  };
  const root = h('div.termfull');

  /* 生命周期旗子：启动命令回读与改名收场两条异步路读它。声明留在构造体开头——
     写在调用点之后会撞 `let` 的暂时性死区（2026-11-14 无头取证原文）。 */
  let closed = false;

  /* ---- 中栏：整套多标签／页签原样搬进来，本壳不碰一件 ----------------
     原先这里还要把窗口体当 settingsHost 递给 term-tabs（终端设置浮层要铺满整窗）；
     那扇浮层 2026-12-05 整族删除，这一格跟着退役，term-tabs 只吃 center。 */
  const center = h('div.termfull__col.termfull__center');
  /* 框架窗（bare）跑哪条命令＝后台那条 `python -m edesk sat` 配好的（用户口径
     2026-11-21：「不是给用户输入命令的框框，是用户自己在终端里敲一条命令配好，
     下次启动直接生效」）。窗内从此没有任何输入格，命令由 opts.command 递进来。 */
  const boot = String(opts.command || '').trim();
  /* 刷新恢复（批次「会话恢复」2026-12-11）：这一扇若是挂回旧会话起来的，boot 此刻
     不要敲——会话还活着、程序正在屏幕上跑，再发一行等于往 htop 的画面上打「htop」。
     但挂回可能失败（服务端明确 no such session 或 5 秒无回复），那时 term.js 会自己
     新开一条 shell，屏幕上只剩一个空提示符：这一条要补敲，所以补敲的触发点交给
     inner.onFresh()（term-tabs 认出「号换了＝这是条新 shell」才喊），不在这行猜。 */
  let bootRan = false;
  const runBoot = () => {
    if (!boot || bootRan) return;
    bootRan = true;
    inner.run(boot);
  };
  const inner = createTerminalTabs(center, ctx);
  inner.onFresh?.(runBoot);
  if (!inner.isRestored?.()) runBoot();

  /* ---- 左栏：Session（栏名口径见文件头 COL_NAME） ---------------------- */
  const sCount = h('span.termfull__scount', { attrs: { 'aria-live': 'polite' } });
  const sList = h('div.termfull__slist', { attrs: { role: 'listbox', 'aria-label': '会话列表' } });
  const sEmpty = h('p.termfull__sempty', {}, '没有会话，点上面的加号开一个');
  const collapseLeft = h('button.termfull__ibtn', {
    type: 'button',
    dataset: { act: 'collapse', side: 'left' },
    attrs: { 'aria-label': `隐藏 ${COL_NAME} 栏 (Ctrl+Shift+S)`, title: `隐藏 ${COL_NAME} 栏 (Ctrl+Shift+S)` },
    onclick: () => setSessions(false),
  }, h('i.termfull__mark', { attrs: { 'aria-hidden': 'true' }, dataset: { side: 'left' } }));
  const addRow = h('button.termfull__ibtn', {
    type: 'button',
    dataset: { act: 'newsession' },
    attrs: { 'aria-label': '新建会话', title: '新建会话' },
    onclick: () => inner.newSession(),
  }, icon('plus') || '+');
  /* 顶栏那颗 + 撤掉后（2026-11-15 批复 B），新建这一条只有这里一个入口，配额满了
     必须在这一颗上说出原因——原先是 term-tabs.js 里 render() 给 addBtn 挂
     「最多 3 个标签」的 title，那段代码随页签条一起拆了，不接过来就变成
     「点了没反应」。禁用态由这颗钮自己表达，逻辑仍归 term-tabs（canNewSession）。 */
  function syncAddState(n) {
    const max = inner.sessionMax ? inner.sessionMax() : Infinity;
    const full = inner.canNewSession ? !inner.canNewSession() : n >= max;
    addRow.disabled = full;
    addRow.dataset.max = full ? 'true' : 'false';
    addRow.setAttribute('title', full ? `最多 ${max} 个会话（Ctrl+Shift+T 也是新建）` : '新建会话');
  }
  const sessionsCol = h('aside.termfull__col.termfull__sessions', { attrs: { 'aria-label': COL_NAME } },
    h('div.termfull__chead', {}, collapseLeft, h('span.termfull__ctitle', {}, COL_NAME),
      h('i.termfull__grow'), sCount, addRow),
    sList, sEmpty);

  /* ---- 折叠后的贴边竖条（左：Session）--------------------------------- */
  const railLeft = h('div.termfull__rail.termfull__rail--left', {},
    h('button.termfull__ibtn', {
      type: 'button',
      dataset: { act: 'expand', side: 'left' },
      attrs: { 'aria-label': `显示 ${COL_NAME} 栏 (Ctrl+Shift+S)`, title: `显示 ${COL_NAME} 栏 (Ctrl+Shift+S)` },
      onclick: () => setSessions(true),
    }, h('i.termfull__mark', { attrs: { 'aria-hidden': 'true' }, dataset: { side: 'left' } })));

  if (bare) root.append(center);
  else root.append(sessionsCol, railLeft, center);
  main.append(root);

  syncOpen();

  /* ---- 左栏开合 ---------------------------------------------------------
     Git|Files 右抽屉整族退役后，这里只剩会话列表一开关；宽度、段选、落盘三件
     事随之没有对象可写（用户口径 2026-11-21「git file 侧边栏没有删掉」）。 */
  function syncOpen() {
    root.dataset.sessions = state.sessions ? 'on' : 'off';
    railLeft.hidden = state.sessions;
    collapseLeft.setAttribute('aria-expanded', state.sessions ? 'true' : 'false');
  }

  function setSessions(on) {
    if (bare) return;              // 框架窗没有左栏，开关无从谈起
    state.sessions = Boolean(on);
    syncOpen();
  }

  /* ---- Sessions 投影 + 目录广播 ----------------------------------------- */
  /* 就地改名（2026-11-15 用户口径「应用内的操作有些也是多余的。比方说，重命名标签。
     还弹个窗口」）：改一行名字不值得叠一层模态，也不值得占一个窗格右键项——
     输入框直接长在名字那一格上，Enter 交、Esc 撤、点到别处（blur）也交
     （资源管理器改文件名同语义）。写名字仍只有 term-tabs 那一处（inner.setSessionName），
     这一层只管输入与「哪一行在改」。 */
  let rename = null;          // { index, name, input }，一次只改一行；name＝开工那一刻的名字

  function currentRows() {
    return inner.sessions ? inner.sessions() : [];
  }

  /* 收场只有两种：commit=true 落名，false 放弃。
     放弃／不写的那一路是必须的——编辑期间若有人新开或关掉标签，tabs 下标整体
     前移，rec.index 指的已经不是原来那个会话；这时照写会把名字盖到别人头上。
     所以下标还在、且那一行还叫当初那个名字，才允许写。 */
  function endRename(commit) {
    const rec = rename;
    if (!rec) return;                  // 拆掉输入框会连带一次 blur，这一句把它挡掉
    rename = null;
    const rows = Array.isArray(currentRows()) ? currentRows() : [];
    const at = rows[rec.index];
    const drifted = !(at && at.name === rec.name);
    if (commit && !drifted) inner.setSessionName?.(rec.index, rec.input.value);
    /* 补画：改名成功时 setSessionName 自己已经 publish 了一帧，
       但上面取的是改名之前的行数据；取消那一路更不会有人 publish，不补画就留着半截。 */
    renderSessions(Array.isArray(currentRows()) ? currentRows() : []);
  }

  function beginRename(index, current) {
    if (closed || rename) return;      // 已经有一行在改：要先 Enter/Esc/点别处，不并行
    rename = {
      index,
      name: String(current || ''),
      input: h('input.termfull__sedit', {
        type: 'text',
        attrs: { 'aria-label': '会话名', title: 'Enter 改名 · Esc 取消 · 留空＝回到默认名' },
        value: String(current || ''),
        onkeydown: (ev) => {
          ev.stopPropagation();          // 别让列表行的 Enter/F2 再吃一遍
          if (ev.key === 'Enter') { ev.preventDefault(); endRename(true); }
          else if (ev.key === 'Escape') { ev.preventDefault(); endRename(false); }
        },
        onblur: () => endRename(true),
        onclick: (ev) => ev.stopPropagation(),
        ondblclick: (ev) => ev.stopPropagation(),
      }),
    };
    const back = sList.querySelector(`.termfull__srow[data-index="${index}"]`);
    if (back) back.querySelector('.termfull__sname')?.replaceWith(rename.input);
    rename.input.focus();
    rename.input.select();
  }

  function renderSessions(rows) {
    const list = Array.isArray(rows) ? rows : [];
    /* 编辑期间一律不重绘：replaceChildren 会把输入框拆下来，而拆下来就是 blur，
       blur 又等于「用户点别处了，落名」——名字还在打，就被半截内容提交了。
       这一帧先按住，endRename 收尾时拿最新一帧补画。 */
    if (rename) return;
    sCount.textContent = `${list.length} 会话`;
    sEmpty.hidden = list.length > 0;
    syncAddState(list.length);
    /* 键盘光标所在行：replaceChildren 把旧节点整批换掉，焦点会掉回 <body>，
       于是「方向键走列表」「F2 改名」这两条按键盘走一趟就断——改名交出去那一轮
       自己就会触发重绘（setSessionName → render → publishSessions），断得更彻底。
       所以先记下聚焦那一行的下标，重绘完原位还回去。 */
    const ae = document.activeElement;
    const keepIdx = ae && sList.contains(ae) ? Number(ae.dataset.index) : NaN;
    sList.replaceChildren(...list.map((row) => {
      const dir = String(row.dir || '');
      const line = h('div.termfull__srow', {
        dataset: { index: row.index, active: row.active ? 'true' : 'false' },
        attrs: { role: 'option', tabindex: '0', 'aria-selected': row.active ? 'true' : 'false' },
        title: `${row.name || '会话'} · ${dir || '未知目录'} · 双击或 F2 改名 · Ctrl+Tab 切换`,
      },
        h('span.termfull__sname', {}, String(row.name || '')),
        h('span.termfull__sdir', {}, dir || '—'),
        h('button.termfull__sclose', {
          type: 'button',
          attrs: { 'aria-label': `关闭 ${row.name || '会话'}`, title: '关闭会话' },
          onclick: (ev) => { ev.stopPropagation(); inner.closeSession(row.index); },
        }, '×'));
      const pick = () => inner.selectSession(row.index);
      line.addEventListener('click', pick);
      /* 改名的两条路（就地输入框 beginRename，不弹窗、不占右键项）：
         双击行、或行拿到焦点后按 F2。双击落在关闭钮／输入框上不算改名。 */
      line.addEventListener('dblclick', (ev) => {
        if (ev.target.closest('.termfull__sclose, .termfull__sedit')) return;
        ev.preventDefault();
        beginRename(row.index, row.name);
      });
      line.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); return; }
        if (ev.key === 'F2') { ev.preventDefault(); beginRename(row.index, row.name); }
      });
      return line;
    }));
    if (Number.isInteger(keepIdx)) {
      const back = sList.querySelector(`.termfull__srow[data-index="${keepIdx}"]`);
      if (back) back.focus({ preventScroll: true });
    }
  }

  function onRows(rows) {
    renderSessions(rows);
    const list = Array.isArray(rows) ? rows : [];
    const act = list.find((r) => r.active) || list[0] || null;
    state.dir = String(act?.dir || '');
  }

  const unsubSessions = inner.onSessions ? inner.onSessions(onRows) : null;
  onRows(inner.sessions ? inner.sessions() : []);

  /* ---- 键位：左栏开关（Ctrl+Shift+S）------------------------------------- */
  function onKey(ev) {
    if (bare) return;              // 撤掉的栏不许被键位再「开」出来（连 preventDefault 都不吞）
    if (!(ev.ctrlKey || ev.metaKey) || !ev.shiftKey || ev.altKey) return;
    const winEl = main.closest('[data-active]');
    if (winEl && winEl.dataset.active !== 'true') return;
    const m = String(ev.key || '').toLowerCase();
    if (m === 's') { setSessions(!state.sessions); ev.preventDefault(); }
  }
  document.addEventListener('keydown', onKey);

  return {
    activate() { inner.activate?.(); },
    stage(text) { return Boolean(inner.stage?.(text)); },
    input(data) { return Boolean(inner.input?.(data)); },
    metrics() { return inner.metrics?.() || null; },
    /** 鸟瞰只读存活旗子（转 term-tabs 的同名口，理由见那边注释）。 */
    ready() { return Boolean(inner.ready?.()); },
    handoff(text) { return inner.handoff?.(text) || false; },
    /* 刷新恢复的读侧（批次 2026-12-11）：桌面壳收快照时经这一句问到底下的标签，
       外壳自己一个字都不猜（规格第七章「只允许有一处实现」）。 */
    snapshot: () => inner.snapshot?.() || null,
    toggleSessions(on) { setSessions(on === undefined ? !state.sessions : Boolean(on)); },
    get state() {
      return {
        sessions: state.sessions, cwd: state.dir,
      };
    },
    destroy() {
      closed = true;
      document.removeEventListener('keydown', onKey);
      unsubSessions?.();
      inner.destroy();
      root.remove();
      delete main.dataset.flush;
    },
  };
}
