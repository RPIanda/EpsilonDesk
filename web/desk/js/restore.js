/* ============================================================================
   edesk v2 · restore.js — 「刷新恢复」这一份快照的唯一落点
   （批次「会话恢复」2026-12-11）。

   只做四件事：读一次、攒着写、走前补写一次、判「这次算不算刷新」。
   窗口几何/顺序/焦点、每个终端标签的 session_id/cwd/active 都折进同一份对象，
   存在 **sessionStorage**：

   · 为什么是 sessionStorage 而不是 IndexedDB（改前那套 desktop.v1 用的正是它）：
     IndexedDB 跨标签、跨重启共享，于是「新开一个标签」也会把上一轮的窗口全复开，
     而 2026-12-06 用户口径明确否掉了那个行为（「彻底不恢复上次会话」）。
     sessionStorage 天生一标签一份：刷新还在、新标签没有、关标签即散——
     「只在刷新时恢复，新标签/关标签不恢复」这一条不需要我们自己写判据，
     浏览器的存储边界就是判据。本模块只在它上面补了「只有 reload 才认」这一道
     （见 reloadOnly()：bfcache 回退与复制标签都算不得刷新）。
   · 为什么全仓只留这一处读写：快照的真相一旦有两份（窗口那份、标签那份），
     谁后写谁就把对方的字段盖掉——老代码就是这么把「刷新恢复标签」写没的
     （term-tabs.js 批注里那条 B7 坑：addTab→select→persist 抢在 getItem 之前落盘）。
     各来源通过 registerCollector() 报自己那一段，一个 key、一个 writer。

   红线自觉：这里一个字都不碰登录态。CSRF 仍只活在 api.js 的模块内存里
   （api.js:20 那条严禁写盘的规矩照旧），存进去的只有窗口号、目录字符串与会话号
   ——会话号不是凭据（服务端仍按 admin + owner_sid 闸，见 api/terminal.py::attach）。
   ========================================================================== */

import { onPageLeave } from './conn.js';
import * as store from './store.js';

const SNAP_KEY = 'edesk.restore.v1';
const DEBOUNCE_MS = 300;      // 用户清单点名的那枚去抖
const MAX_AGE_MS = 10 * 60 * 1000;   // 超过 10 分钟的快照按过期丢弃（服务端最宽 8 分钟窗）

const collectors = new Map();   // name -> () => plain value
let timer = null;
let pending = false;
let dirty = false;
let readOnce = false;           // readSnapshot() 只兑现一次：复开是一次性动作

/** 本次文档加载是不是「刷新」。
    判据用 Navigation Timing 的 type：'reload' 才是刷新。'back_forward' 是 bfcache
    回退——那种情况下文档没死、终端实例还挂着原会话，再“恢复”一次就是给同一批会话
    各接一条新连接（attach 会把它们的孤儿窗抢来抢去）；'navigate' 是新开。 */
export function reloadOnly() {
  try {
    const nav = performance.getEntriesByType?.('navigation')?.[0];
    if (nav) return nav.type === 'reload';
    // 老引擎退回 performance.navigation.type === 1（TYPE_RELOAD）
    return performance.navigation?.type === 1;
  } catch {
    return false;
  }
}

/** 读快照：只有刷新这一种情况给，其余一律 null 并顺手把旧档清掉。
    第二次调用永远返回 null——免得 start() 被重进一次就同一批窗口再开一遍。 */
export function readSnapshot() {
  if (readOnce) return null;
  readOnce = true;
  let value = null;
  try {
    const raw = sessionStorage.getItem(SNAP_KEY);
    if (!raw || !reloadOnly()) {
      if (raw) sessionStorage.removeItem(SNAP_KEY);
    } else {
      const parsed = JSON.parse(raw);
      const ok = parsed && Number(parsed.v) === 1
        && Array.isArray(parsed.windows)
        && Date.now() - Number(parsed.at || 0) <= MAX_AGE_MS;
      value = ok ? parsed : null;
      sessionStorage.removeItem(SNAP_KEY);   // 吃干抹净：下次 start() 不再复开
    }
  } catch {
    value = null;                            // 隐私模式／JSON 坏了：如实当没有
  }
  return value;
}

/** 登记一段快照的来源。collector 返回可 JSON 化的值；抛异常就跳过这一段，
    不许因为一个 App 的 snapshot() 崩了就把整份快照写不出去。 */
export function registerCollector(name, fn) {
  if (!name || typeof fn !== 'function') return () => {};
  collectors.set(name, fn);
  dirty = true;                    // 新登记一段：下次 schedule 就带上它
  return () => collectors.delete(name);
}

/** 攒一下：300ms 去抖。开窗、切标签、cwd 变了都走这里，别自己 setTimeout。 */
export function schedule() {
  pending = true;
  if (timer) return;
  timer = setTimeout(() => {
    timer = null;
    if (pending) flushNow();
  }, DEBOUNCE_MS);
}

/** 立刻写。pagehide 前必须走这一趟（去抖里那份还没落盘，得跟告别同一批走掉）。 */
export function flushNow() {
  if (timer) { clearTimeout(timer); timer = null; }
  pending = false;
  const parts = {};
  for (const [name, fn] of collectors) {
    try {
      const v = fn();
      if (v !== undefined && v !== null) parts[name] = v;
    } catch { /* 单段失败不拦其余 */ }
  }
  try {
    const body = { v: 1, at: Date.now(), ...parts };
    if (Array.isArray(parts.windows) && !parts.windows.length) {
      // 空桌面不值得留档：下次刷新就是干净起步。
      // 判据必须是「真拿到了一份空数组」而不是「没拿到」：采集器还没注册上（模块
      // 顺序一改就可能发生）时 parts.windows 是 undefined，老写法会顺手把上一轮
      // 已经落好的档删掉——刷新恢复于是静默失效，而且现场看不出任何报错。
      sessionStorage.removeItem(SNAP_KEY);
      dirty = false;
      return body;
    }
    sessionStorage.setItem(SNAP_KEY, JSON.stringify(body));
    dirty = false;
    return body;
  } catch {
    return null;                             // 写不进（配额/隐私模式）就放弃恢复，不报错刷屏
  }
}

/* 页面要走时补写一次。conn.js 里那条 term.bye 也在同一个 pagehide 分发里发（谁先谁后
   都一样成立：两句都是同步动作，一个落 sessionStorage 一个进已开着的 WebSocket）。
   去抖里那份若还没落盘，就靠这一次兜住——用户关标签可不会等 300ms。 */
onPageLeave(() => { if (pending || dirty) flushNow(); });

/** 取证口（控制台/取证台）：看当前内存里那份待写的快照与落点原文。 */
export function peek() {
  let raw = null;
  try { raw = sessionStorage.getItem(SNAP_KEY); } catch { raw = null; }
  return { key: SNAP_KEY, pending, reload: reloadOnly(), raw };
}
