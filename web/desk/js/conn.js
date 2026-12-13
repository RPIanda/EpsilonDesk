/* ============================================================================
   edesk v2 · conn.js — the /ws client, written against the REAL server
   protocol (src/edesk/api/ws.py), not the v1 fantasy:

   * liveness rides the open WebSocket server-side (批㊴): the sweeper renews
     the session for as long as the socket stays connected, so a blurred or
     throttled kiosk page that cannot beat no longer gets logged out. The
     `beat{seq}` frame is a liveness source for the runtime bus; the island's
     badge is driven by the `state` frame's hint (and our socket events). `ping`
     is only ever a latency probe.
   * server frames handled: hello / metrics / wifi / wifi-guard / state /
     goodbye / pong / error. There is no resync or subscribe frame — sending
     one answers with an error frame. conn is no longer the state owner: the
     authoritative mirror lives in runtime.js, which it feeds via
     setServerState/markConnected/beatArrived and the local predict* helpers.
     During the transition the server double-sends a legacy `status` frame; the
     new conn ignores it (no case — the default branch swallows it, Task 5.4).
   * close codes: 4001 session-revoked, 4029 saturated, 1001 server drain (the
     beat window no longer closes us -- see liveness above). On reopen the
     server primes fresh data; we still re-pull REST so a long gap cannot leave
     stale panels.

   Everything else in the app subscribes here instead of polling:
   `on('metrics', fn)` etc., plus `onState(fn)` for the connection badge.
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import {
  markConnected, setServerState, beatArrived,
  predictFocus, predictBlur, predictHide, predictShow,
} from './runtime.js';

const MAX_ATTEMPTS = 5;

/** ws:/wss: for the current page (cookie rides along same-origin). */
function wsUrl() {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${location.host}/ws`;
}

/* ---------------------------------------------------------------------------
   Tiny pub/sub bus. Handlers get the frame body; late subscribers do NOT
   replay history — views pull the REST snapshot first, then ride pushes.
   ------------------------------------------------------------------------ */

const handlers = new Map();

export function on(type, fn) {
  if (!handlers.has(type)) handlers.set(type, new Set());
  handlers.get(type).add(fn);
  return () => handlers.get(type).delete(fn);
}

function emit(type, payload) {
  const set = handlers.get(type);
  if (!set) return;
  for (const fn of [...set]) {
    try {
      fn(payload);
    } catch (err) {
      // one broken subscriber must never kill the feed
      console.error('[conn] handler error for', type, err);
    }
  }
}

/* ---------------------------------------------------------------------------
   Connection badge surfaced to the island (transport status, NOT the runtime
   liveness mirror): connecting -> alive (hello seen) -> missed/lost/offline.
   The `state` frame's hint drives alive/missed/background/lost while we are
   riding the socket; our own socket events drive connecting/offline. The
   authoritative front-end mirror lives in runtime.js.
   ------------------------------------------------------------------------ */

const stateSubs = new Set();
let connState = 'offline';
let helloInfo = null;
let goodbyeReason = null;

function setState(next, notice) {
  if (connState === next && !notice) return;
  connState = next;
  for (const fn of [...stateSubs]) fn(next, notice);
}

export function onState(fn) {
  stateSubs.add(fn);
  fn(connState);
  return () => stateSubs.delete(fn);
}

export function connectionState() {
  return connState;
}

/** The `hello` frame body once it arrives: {principal, admin, ...}. */
export function serverHello() {
  return helloInfo;
}

/** Non-null after a power goodbye; island.js renders the fade frame. */
export function powerGoodbye() {
  return goodbyeReason;
}

let ws = null;
let beatSeq = 0;
let heartbeatTimer = null;
let beatWorker = null;
let attempt = 0;
let closedByUs = false;
let giveUpReconnect = false;
let reconnectTimer = null;
let started = false;
let lastBeatAt = 0;
let lastReconnectAt = 0;

function sendFrame(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(obj));
    return true;
  }
  return false;
}

/** One `beat{seq}`. It refreshes the runtime mirror (beatArrived → ACTIVE) and,
    while the page is awake, the session too. Session survival across a
    blurred/frozen kiosk no longer depends on it: since 批㊴ the server renews the
    session from the open WebSocket itself, so a beat the throttled surface never
    fired can no longer log us out. Still pumped on the page interval, the worker
    and the kiosk tick so the mirror stays honest while the page is running. */
function pumpBeat() {
  const ok = sendFrame({ type: 'beat', seq: ++beatSeq });
  if (ok) {
    lastBeatAt = Date.now();
    beatArrived();   // local optimistic pin back to ACTIVE (runtime owns the mirror)
  }
  return ok;
}

/** The page interval is the fast path, the worker is a throttle-resistant
    backup, the kiosk tick (window.__ldKeepalive) is the backstop when BOTH page
    timers freeze — which is exactly what a paused Media surface used to trigger. */
function startHeartbeat(seconds) {
  stopHeartbeat();
  const ms = Math.max(2, seconds) * 1000;
  heartbeatTimer = setInterval(pumpBeat, ms);
  pumpBeat();
  startBeatWorker(ms);
}

function stopHeartbeat() {
  if (heartbeatTimer) clearInterval(heartbeatTimer);
  heartbeatTimer = null;
  stopBeatWorker();
}

/** A dedicated worker's setInterval is not tied to the page's rendering
    activity, so it keeps handing beats back to the main thread even when an
    idle/paused surface would let WebKit throttle the page's own timers.
    Same-origin classic worker (zero build; CSP default-src 'self' permits it).
    If it cannot be created the page interval and the kiosk tick still cover the
    heartbeat, so we degrade silently rather than spam errors. */
function startBeatWorker(ms) {
  stopBeatWorker();
  try {
    const url = new URL('beat-worker.js', import.meta.url);
    beatWorker = new Worker(url, { type: 'classic' });
    beatWorker.onmessage = () => pumpBeat();
    beatWorker.onerror = () => stopBeatWorker();
    beatWorker.postMessage({ ms });
  } catch {
    beatWorker = null;
  }
}

function stopBeatWorker() {
  if (beatWorker) {
    try { beatWorker.terminate(); } catch { /* already gone */ }
    beatWorker = null;
  }
}

/** Tell the server our attention: visible + focused. The server maps the frame
    to a liveness signal (HIDE when not visible, BLUR when visible-but-unfocused,
    SHOW/FOCUS when focused). Replaces the legacy `visibility` frame (Task 5.4). */
function reportVisibility() {
  sendFrame({ type: 'attention', visible: !document.hidden, focused: document.hasFocus() });
}

function handleFrame(msg) {
  switch (msg.type) {
    case 'hello':
      helloInfo = msg;
      attempt = 0;
      giveUpReconnect = false;
      setState('alive');
      markConnected();
      startHeartbeat(msg.heartbeat_seconds || 10);
      reportVisibility();
      // Re-pull REST after any (re)connect: the prime covers metrics/wifi,
      // but sessions and caps labels benefit from a fresh authoritative read.
      break;
    case 'metrics':
      emit('metrics', msg.metrics ?? msg);
      break;
    case 'wifi':
      if (msg.link) emit('wifi-link', msg.link);
      if (msg.guard) emit('wifi-guard', msg.guard);
      break;
    case 'wifi-guard':
      emit('wifi-guard', msg.guard ?? msg);
      break;
    case 'state':
      // Authoritative liveness from the server's RuntimeController, as
      // {state, hint}: state (active/throttled/frozen/lost) pins the runtime
      // mirror; hint (alive/missed/background/lost) drives the island badge.
      // The transition `status` frame is NOT handled here — its default branch
      // swallows it (the server stops double-sending it in Task 5.4).
      setServerState(msg.state);
      setState(msg.hint);
      break;
    case 'goodbye':
      goodbyeReason = msg.reason || 'bye';
      if (/^power-/.test(goodbyeReason) || goodbyeReason === 'panel-shutdown' || goodbyeReason === 'session-revoked') {
        emit('goodbye', goodbyeReason);
      }
      // The server closes right after; do not fight it with a reconnect.
      closedByUs = true;
      break;
    case 'pong':
      emit('pong', msg);
      break;
    case 'error':
      console.warn('[conn] server error frame:', msg.error);
      emit('server-error', msg.error);
      break;
    default:
      // 视图自己的命名空间帧在这里转发（bt.* 随蓝牙下线，2026-10-04 批卅Δ）。
      // fs.changed 之前不在名单里被静默丢掉：files.js:1438 当年订阅了它却永远收不到
      // （files.js 2026-11-21 退役后，fs.changed 在本仓暂时没有订阅方；这一行转发留着，
      //   谁要监听文件系统变化都收得到——转发的判据不变：term.* 与 fs.* 两个命名空间）。
      if (/^(term|fs)\./.test(String(msg.type))) {
        emit(msg.type, msg);
      }
      break;
  }
}

function scheduleReconnect() {
  if (closedByUs || attempt >= MAX_ATTEMPTS) {
    setState('offline');
    return;
  }
  attempt += 1;
  const backoff = Math.min(1000 * 2 ** (attempt - 1), 30000) + Math.random() * 1000;
  setState('connecting');
  reconnectTimer = setTimeout(connect, backoff);
}

export function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  started = true;
  closedByUs = false;
  setState('connecting');
  try {
    ws = new WebSocket(wsUrl());
  } catch (err) {
    ws = null;
    scheduleReconnect();
    return;
  }
  ws.onmessage = (ev) => {
    let msg = null;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (msg && msg.type) handleFrame(msg);
  };
  ws.onclose = (ev) => {
    stopHeartbeat();
    // Pin the runtime mirror back to LOST on ANY close: predictBlur()'s LOST
    // guard depends on it, so a blurred-while-disconnected client keeps showing
    // the real LOST instead of a faked "background" (same root as the 3.1 guard).
    setServerState('lost');
    ws = null;
    if (closedByUs) {
      setState('offline');
      return;
    }
    if (ev.code === 4001) {
      // session revoked server-side: main.js reloads the page and the
      // middleware mints a fresh session (2026-12-05 免登录)
      giveUpReconnect = true;
      setState('offline', 'session-revoked');
      emit('session-revoked', null);
      return;
    }
    if (ev.code === 4029) {
      giveUpReconnect = true;
      setState('offline', 'saturated');
      return;
    }
    scheduleReconnect();
  };
  ws.onerror = () => {
    // onclose always follows; nothing extra to do
  };
}

/** Kick the reconnect budget back to full (user retried login, etc.). */
export function retryNow() {
  attempt = 0;
  giveUpReconnect = false;
  lastReconnectAt = Date.now();
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = null;
  closedByUs = false;
  connect();
}

/** Send a `term.*` frame (terminal view, admin-only server-side).
 *
 *  批次「会话恢复」2026-12-11：每一帧都盖两枚归属号，服务端据此分得开
 *  「刷新」与「另开一个标签」（两边共用同一枚登录 sid，光靠 sid 会把隔壁标签的
 *  shell 一起收割）：
 *  - ``lease``＝哪条标签：写在 sessionStorage，刷新后仍是同一个值，新开标签是新值；
 *  - ``page``＝哪次文档加载：模块顶层取一次，刷新即换，服务端拿它在断开时精确点名。
 *  集中在这里盖而不是让三个调用方各带一遍：漏一处，那一处就退回按 sid 收割的老口径。 */
export function sendTerm(obj) {
  let frame = obj;
  if (obj && typeof obj === 'object' && String(obj.type || '').startsWith('term.')) {
    const ids = leaseIds();
    // 复制而不是原地盖：调用方（term.js 的注入队列）可能拿着同一份对象重试，
    // 盖过一次的号在下次就改不动了。
    frame = { ...obj };
    if (ids.lease && frame.lease === undefined) frame.lease = ids.lease;
    if (frame.page === undefined) frame.page = ids.page;
  }
  return sendFrame(frame);
}

/* -- 租约号 --------------------------------------------------------------- */
const LEASE_KEY = 'edesk.lease.v1';

function newId() {
  try {
    if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID();
  } catch { /* 非安全上下文没有 crypto.randomUUID，往下退 */ }
  return `x${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
}

/** 本次文档加载的号（刷新即换）。放在模块顶层：一个文档一个值，天然稳定。 */
const PAGE_ID = newId();
let leaseCache = '';

/** 本标签的号：sessionStorage 里那个，没有就现造一枚并写下。
 *  为什么写 sessionStorage 而不是内存：刷新后 JS 全部重来，内存里的号必然丢，
 *  而服务端要靠它认出「这还是刚才那条标签」。localStorage 不行——它跨标签共享，
 *  两个标签会拿到同一枚 lease，等于没修。隐私模式写失败就退回内存值（恢复不了，
 *  但也不会误伤别人）。 */
export function leaseId() {
  if (leaseCache) return leaseCache;
  let raw = '';
  try {
    raw = sessionStorage.getItem(LEASE_KEY) || '';
    if (!raw) {
      raw = newId();
      sessionStorage.setItem(LEASE_KEY, raw);
    }
  } catch {
    raw = newId();          // 存取都不许把终端拖下水
  }
  leaseCache = String(raw).slice(0, 64);
  return leaseCache;
}

export function leaseIds() {
  return { lease: leaseId(), page: PAGE_ID };
}

/* 模块一加载就把号落进 sessionStorage，不等第一帧 term.*：窗还没开就刷新，刷新后的
   文档也要拿到**同一个** lease（否则服务端认不出这是同一条标签，旧会话会被当成
   别人的按 120 秒默认档收掉）。原来是懒写，开窗前那一段完全没有归属号。 */
leaseId();

/** 页面要走了：谁需要先落盘就登记在这里（快照补写），登记顺序＝执行顺序。
 *  唯一的 pagehide 监听留在本模块，避免三处各听一次、bye 抢在快照前面。 */
const leavingSubs = new Set();

export function onPageLeave(fn) {
  if (typeof fn !== 'function') return () => {};
  leavingSubs.add(fn);
  return () => leavingSubs.delete(fn);
}

window.addEventListener('pagehide', (ev) => {
  for (const fn of [...leavingSubs]) {
    try {
      fn();
    } catch (err) {
      console.error('[conn] leave handler failed', err);
    }
  }
  // 道别放在最后：此刻上面几处已经把快照写进 sessionStorage 了。服务端收到这一句
  // 就把本片的 shell 收进 60 秒窗（刷新几秒后 attach 回来；真关标签则一分钟后杀）。
  if (!ev || !ev.persisted) sendTerm({ type: 'term.bye' });
});

export function disconnect() {
  closedByUs = true;
  stopHeartbeat();
  if (reconnectTimer) clearTimeout(reconnectTimer);
  if (ws) ws.close(1000, 'panel-closing');
}

function onWake() {
  if (document.hidden) return;
  // A wake event reaches the page even when its own timers were throttled, so
  // use it to beat immediately and to recover a socket the frozen setTimeout
  // backoff never got to reopen.
  if (ws && ws.readyState === WebSocket.OPEN) {
    predictFocus();   // local optimistic: focused + visible again, pin ACTIVE now
    pumpBeat();
    reportVisibility();
    return;
  }
  if (started && !closedByUs && !giveUpReconnect && Date.now() - lastReconnectAt >= 5000) {
    retryNow();
  }
}

document.addEventListener('visibilitychange', () => {
  if (pumpBeat()) reportVisibility();
  // local pre-freeze prediction: hide → THROTTLED, show → ACTIVE (runtime bus)
  document.hidden ? predictHide() : predictShow();
  // a hidden tab may have missed pushes; the 1Hz metrics tick recovers by
  // itself, but wifi-guard is diff-only, so re-pull the authoritative read.
  if (!document.hidden && ws && ws.readyState === WebSocket.OPEN) {
    api.soft(api.wifiStatus()).then((d) => {
      if (d) {
        if (d.link) emit('wifi-link', d.link);
        if (d.guard) emit('wifi-guard', d.guard);
      }
    });
  }
});

window.addEventListener('focus', onWake);

/** Blur is our pre-freeze cue: WebKitGTK suspends the whole web process on blur,
    so pin FROZEN locally (predictBlur keeps LOST when the socket is down) and
    hand the attention{focused:false} frame off immediately — we do not wait for
    the server's state echo. No beat here: a beat would report liveliness and
    contradict the very loss-of-focus we are signalling. */
window.addEventListener('blur', () => {
  predictBlur();
  reportVisibility();
});

/** The kiosk renderer calls this on its own unthrottled GLib timer (about every
    2s). Page timers freeze when Media is paused and the surface goes idle
    (WebKit throttles the timer queue), which is exactly when the heartbeat was
    dying. The tick fires a beat whenever the page interval clearly missed its
    slot, and reopens a socket the throttled backoff never reopened — without
    doubling the normal cadence or fighting a terminal close code. */
window.__ldKeepalive = () => {
  if (!started) return;
  if (ws && ws.readyState === WebSocket.OPEN) {
    if (Date.now() - lastBeatAt >= 6000) pumpBeat();
    return;
  }
  if (ws && ws.readyState === WebSocket.CONNECTING) return;
  if (closedByUs || giveUpReconnect) return;
  if (Date.now() - lastReconnectAt >= 5000) retryNow();
};
