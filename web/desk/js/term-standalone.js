/* ============================================================================
   edesk · term-standalone.js —— 终端**独立审查页**的引导（web/desk/term.html）。

   2026-11-14 用户批复：「通过我们这个项目的这个站去显示出来，单独地显示整个的
   终端。来审查。」路子照 js/git-standalone.js：同一个 createFullTerminal（批 F1 的
   三栏壳，里面挂的就是桌面壳那颗 createTerminalTabs）、同一套 term-tabs.css +
   term-full.css，本文件只做三件事——
     ① 把登录态与 /ws 接通（同源 cookie 认脸，CSRF 走 /session/renew 重取）；
     ② 把终端宿主塞进页面挂载点；
     ③ 供一层 ctx 适配（桌面壳给的那几个钩子，本页各换一落点）。

   本文件不写一个终端零件：页签、分屏、改名、搜索、设置浮层、ANSI 仿真全在
   term-tabs.js / term.js 里，与桌面壳里的终端是同一份代码——审查页看到的
   就是桌面里那个终端，不是它的一个仿品。

   ctx 的六个键按 term-tabs.js 与 term.js 的真实读点逐条对过（不是猜的清单）：
     isAdmin()       term-tabs.js:50 非 admin 直接交回 term.js 的诚实只读卡
                     term.js:487     同上（只读卡那一支）
     winTitle(id,t)  term-tabs.js:125 publish() —— 批十八口径「状态说给标题栏」，
                     本页写 document.title，并抄一份进顶栏读数
     winTabs(id,node) term-tabs.js:456 —— 桌面壳插进 .window__tabs，本页挂到
                     顶栏 #term-slot；node 为 null 即清空插槽。齿轮 2026-12-05 删净后
                     这条只在撤退时递 null，插槽空着（css 里 :empty 隐藏）
     termStatus(t)   term.js:1032 只有**没有宿主改写**时才被读；多标签宿主给每个
                     窗格各塞一个（term-tabs.js:234），故这条只在直连单终端那支有用
     termFocused()   term.js:1312 claim() 里被调；同上，多标签那支由宿主改写
   term.js:1075 还读 ctx.termAutoFocus（编辑器内嵌面板才关它），本页不关＝不写。

   红线：零 innerHTML、零内联样式、JS 一个色值都不写（W-0）；不落任何 storage
   （CSRF 只在 api.js 模块内存里，R9）；零第三方依赖、零 CDN。
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import * as conn from './conn.js';
import { byId, h, SYM } from './dom.js';
import { startAdapt } from './adapt.js';
import { createFullTerminal } from './term-full.js';

const BASE_TITLE = 'edesk · 终端审查台';
const LOGIN_HREF = './index.html';
const AGAIN_HREF = './term.html';

const slot = byId('term-slot');
const statusEl = byId('term-status');
const connEl = byId('term-conn');
const gateEl = byId('term-gate');
const stage = byId('term-host');

let session = null;      // {username, admin}：/me 或 /login 的回体，只活在内存
let instance = null;     // createFullTerminal 的返回（activate/stage/destroy/三栏开关）

/* ---- 顶栏读数：ctx.winTitle 的落点 ---------------------------------------
   不加工、不翻译——publish() 给什么写什么（「Terminal — bash」「已退出（code 0）」），
   审查时要看到的是原话，不是本页替它润色的版本。 */
function setTitleText(text) {
  const t = String(text || '');
  document.title = t || BASE_TITLE;
  statusEl.textContent = t;
}

/* ---- 诚实门：没有会话就没有终端，不摆一个空框框演「正在连」 ----------------
   kind 走 components.css 已登记的 notice--* 四档（W-0：话术与观感都由那一册给，
   本页不新造一种「未登录」的画法）。 */
function showGate(kind, sym, lead, why) {
  instance?.destroy?.();
  instance = null;
  slot.replaceChildren();
  document.title = BASE_TITLE;
  gateEl.hidden = false;
  gateEl.replaceChildren(
    h(`div.notice.notice--${kind}`, { role: 'status' },
      h('span.notice__sym', {}, sym),
      h('span.notice__text', {}, lead, ' ', why)),
    h('div.notice.notice--readonly', {},
      h('span.notice__sym', {}, SYM.normal),
      h('span.notice__text', {},
        h('a', { href: LOGIN_HREF, attrs: { target: '_blank', rel: 'opener' } }, '去 /desk/ 登录'),
        ' · ',
        h('a', { href: AGAIN_HREF }, '登录完点这里重来'))));
  setStatusEl('没有会话');
}

function setStatusEl(text) {
  statusEl.textContent = String(text || '');
}

/* ---- WS 传输态读数：与「会话态」分两格，不拿连接恢复冒充会话已开 ---------- */
function sayConn(state, notice) {
  const extra = notice === 'session-revoked' ? ' · 会话已被注销'
    : notice === 'saturated' ? ' · 连接数已达上限' : '';
  connEl.textContent = `WS ${state}${extra}`;
}

/* ---- ctx 适配层 ---------------------------------------------------------- */
const ctx = {
  isAdmin: () => Boolean(session && session.admin),
  hasSession: () => api.hasCsrf(),
  winTitle: (id, text) => setTitleText(text),
  winTabs(id, node) {
    if (node instanceof Node) slot.replaceChildren(node);
    else slot.replaceChildren();          // null＝撤插槽（term-tabs.js:606 的口径）
  },
  termStatus: (text) => setTitleText(text ? `Terminal — ${text}` : 'Terminal'),
  /* 直连单终端那一支（非 admin 的只读卡）才会走到这条：只读卡里既没有窗格
     可归位，如实给死口，不编一个假的出来。多标签宿主会按窗格各自改写
     （term-tabs.js:232-237），本页正常路径不吃它。 */
  termFocused: () => {},
};

function mount() {
  gateEl.hidden = true;
  gateEl.replaceChildren();
  instance = createFullTerminal(stage, ctx);
  // 建完立刻把焦点交回活动窗格：与 wm.open() 开窗后 instance.activate() 同口径。
  instance?.activate?.();
}

/* ---- 起：会话 → CSRF → /ws → 宿主 ---------------------------------------- */
async function boot() {
  startAdapt();
  document.title = BASE_TITLE;

  conn.onState((state, notice) => {
    sayConn(state, notice);
    // 会话中途被服务端注销：/ws 以 4001 收尾、会话池被收割，这一页没有资格
    // 再摆着一个开着的终端——撤宿主，把「为什么输入不进去了」写在脸上。
    if (notice === 'session-revoked') {
      showGate('offline', SYM.offline, '会话已被注销，终端服务随之收摊。',
        '重新登录后点这里重来即可；桌面壳那边会自己回到登录页。');
    }
  });

  let me = null;
  try {
    me = await api.me();
  } catch (err) {
    const status = Number(err && err.status) || 0;
    if (status === 0 || status === 401 || status === 403) {
      const lead = status === 0
        ? '后端没答话（服务未起或网络不通）。'
        : `没有可用会话（${status === 401 ? '未登录' : '会话已失效'}）。`;
      const why = status === 0
        ? '本页不演数据，也不开一个假终端框框。'
        : '终端以运行 edesk 服务的系统用户身份执行命令，仅 admin 可开；'
          + '会话吃同源 cookie，在 /desk/ 里登录过一次，这一页就认。';
      showGate(status === 0 ? 'offline' : 'readonly', status === 0 ? SYM.offline : SYM.readonly, lead, why);
      return;
    }
    showGate('danger', SYM.warn, `会话探测失败：${(err && err.message) || '未知错误'}。`,
      '终端没开——这条不是「权限不足」，是探测本身出了岔，两回事不混着说。');
    return;
  }

  session = { username: me.username || '用户', admin: Boolean(me.admin) };
  setStatusEl(`已登录 ${session.username}${session.admin ? ' · admin' : ' · 非 admin'}`);

  /* 刷新丢的是内存里的 CSRF 令牌，cookie 还在：POST /session/renew 是重取令牌
     的唯一正门（main.js 同款）。取不到就维持降级——终端输入走 /ws 不吃这个头，
     照旧能用；只有设置浮层的保存（PUT /ely/settings）会 403，那就让它自己说。 */
  try {
    await api.renewCsrf();
  } catch { /* 取不到就维持降级：终端照用，只有设置浮层的保存会 403，由它自己报 */ }

  conn.connect();
  mount();
  /* 非 admin 不在这里另画一张卡：term-tabs.js:50 自己会把窗交回 term.js 的
     诚实只读卡（批①撤「再来开一个」钮之后，那张卡就是全部）。 */
}

boot().catch((err) => {
  console.error('[term-standalone]', err);
  showGate('danger', SYM.danger, '引导脚本自己炸了。', String((err && err.message) || err));
});
