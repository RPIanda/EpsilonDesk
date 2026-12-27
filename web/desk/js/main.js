/* ============================================================================
   edesk v2 · main.js — 应用编排。

   流程：startAdapt → createIsland → 直接进桌面。2026-12-05 用户口径「开屏动画都删掉，
   不要登录，开机即用」：登录屏（黑底 + η + username/password）整族退役，进场第一屏
   就是桌面；后端对没有会话的请求就地铸一个本机管理员会话（见 api/middleware.py 的
   _implicit_session）。GET /me 仍然探，但只用来拿用户名/管理员旗与重取 CSRF 令牌，
   探失败也照样进桌面（读得到、写不动，和以前 renew 失败的降级一样）。

   开屏动画已于 2026-11-27 整体删除（用户口径「所有的全都改掉，就要都删掉好了」）：
   boot-art.js / boot-art-data.js / splash.css 与 index.html 的 splash 标记一族
   同时退役。本次把当时留下的登录首屏也一并撤了。

   红线：只 textContent/classList/dataset，无 innerHTML、无内联脚本；
   CSRF 只活在 api.js 模块内存里，任何 storage 都不碰（IndexedDB 只存窗口布局）。
   页面刷新丢令牌不丢 cookie：/session/renew 是重取令牌的唯一正门
   （后端只对该路径免 CSRF 头、仍查 cookie+Origin）；renew 失败退可读不可写。
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import * as conn from './conn.js';
import { startAdapt } from './adapt.js';
import { h, byId } from './dom.js';
import { initDefaultFullscreen } from './fullscreen.js';
import { createIsland } from './island.js';
import { applyDevice } from './device.js';
import { createRadioAudio } from './radio-audio.js';
import './mobile_sky.js';

const root = document.documentElement;

let island = null;
let session = null;            // {username, admin}，来自 /me；探不到时按本机管理员处理
let desktop = null;            // 桌面壳实例（P1），进 app 视图时创建

/* 桌面壳那一半的模块图改成动态导入（用户 2026-12-06 第 4 条「首屏响应慢」）：
   实测（headless Edge + CDP resource timing，1280×800 冷进 /desk/）静态 import 时
   文档要拉 31 个脚本，二级图在 t≈386ms 才开始、t≈620ms 才到货齐，顶栏因此
   到 t≈731ms 才揭开——而顶栏本身只吃 island.js。desktop.js 是 wm/scroll_band/
   deskfx/store/term-full/sat/island-launch/overview 这八家唯一的静态入口，把它
   改成 import() 后首屏图只剩岛那一支；这条 promise 在 main() 一进门就发起，
   与 /me、/session/renew 两个来回并行下载，enterApp() 里再 await 收口。 */
const desktopModule = import('./desktop.js');

/* 通知浮层退场（2026-12-05 用户口径「右上角那个通知系统的残留一定要干掉」）：
   连接状态跃迁原来会各弹一条横幅，现在不再有任何屏上通知。状态本身照旧由
   conn 自己管重连，这里只留一条真需要动作的路：会话被服务端注销 → 重载本页。 */

/* ---------------------------------------------------------------------------
   Desktop（桌面壳 P1：顶栏 + 窗口层 + Dock + ⌘K + IndexedDB 会话恢复）

   2026-12-05 登录屏退役：showLogin / mountLogin / backToLogin / logout 整族删除，
   进场即 enterApp。会话被服务端注销（sqlite 清空、服务重启）不再把人赶回登录页，
   而是重载本页——后端会就地铸一条新会话（middleware._implicit_session）。
   ------------------------------------------------------------------------ */

async function enterApp() {
  root.dataset.view = 'app';
  const { createDesktop } = await desktopModule;   // 见 main() 里那行并行下载
  desktop = createDesktop(byId('shell-view'), {
    session,
    island,                    // P3：胶囊岛原地切 S Bar 形态，顶栏退役
  });
  desktop.start();
  conn.connect();
}

function reloadOnce() {
  // 会话被服务端注销（ws 4001，来自 admin 的 kick_sid）：重载本页，后端会就地
  // 铸一条新会话（middleware._implicit_session）。conn 在 4001 后停止重连，
  // 所以每条连接生命周期内最多走到这里一次，不会形成刷新循环。
  location.reload();
}

/* ---------------------------------------------------------------------------
   Goodbye（电源指令已发出：全屏终态帧，一条静态模态框承载）
   ------------------------------------------------------------------------ */

function attachGoodbye() {
  conn.on('goodbye', (reason) => {
    const label = {
      'power-shutdown': '系统正在关机…',
      'power-reboot': '系统正在重启…',
      'power-suspend': '系统正在休眠…',
      'panel-shutdown': '面板已退出',
    }[reason] || '设备即将断开';
    if (reason === 'session-revoked') { reloadOnce(); return; }
    document.body.appendChild(
      h('div.modal-backdrop', { role: 'status', 'aria-live': 'assertive' },
        h('div.modal', {},
          h('h2.modal__title', {}, label),
          h('p.modal__body', {}, '面板已锁定。设备恢复供电/重启后重新打开本页。'))),
    );
  });
}

/* ---------------------------------------------------------------------------
   Boot
   ------------------------------------------------------------------------ */

async function main() {
  initDefaultFullscreen();   // 访问即尝试全屏；被浏览器拦截则首次点击/按键再进
  applyDevice();
  startAdapt();
  island = createIsland();   // 出厂即顶栏形态（见 island.js 构造末尾），这一句之后
                             // 右上角再不存在「先画胶囊、再被顶栏盖掉」的那一帧
  const radioAudio = createRadioAudio();
  radioAudio.useVolumePanel();
  island?.setBarExtra?.(radioAudio.element);
  attachGoodbye();
  // 会话被服务端注销：不再赶人回登录页（登录屏已退役），重载本页拿一条新会话。
  conn.onState((_state, notice) => {
    if (notice === 'session-revoked') reloadOnce();
  });

  // 免登录：会话总是现成的（没有 cookie 时后端就地铸一条），/me 只为拿用户名与
  // 管理员旗。401/403/网络故障都按「本机用户」处理——写能力靠 /session/renew
  // 重取 CSRF 令牌恢复，取不到也只是可读不可写。
  // 顶栏可以在探测之前就露脸（2026-12-06）：它是只读状态条，不吃 /me 的结果；
  // 用户拍板的「开机即用」指的正是这一帧不该等网络。
  byId('island-root').hidden = false;
  /* 两条探测并行发（旧写法串行 await，首屏白等两个来回）：任一条失败都按本机管理员
     处理。CSRF 令牌只决定「写不动」，不改管理位——管理位仍只由 /me 说。 */
  const [me] = await Promise.all([
    api.me().catch((err) => { console.warn('[main] /me probe failed:', err); return null; }),
    api.renewCsrf().catch((err) => {
      console.warn('[main] csrf renew declined; staying read-only:', err); return null;
    }),
  ]);
  session = { username: (me && me.username) || '本机', admin: me ? Boolean(me.admin) : true };
  island.onLoggedIn(session.admin);
  await enterApp();
}

main().catch((err) => console.error('[main]', err));
