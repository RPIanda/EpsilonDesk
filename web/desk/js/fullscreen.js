/* ============================================================================
   edesk v2 · fullscreen.js — 浏览器层全屏：默认进入 + 手势降级。

   浏览器只允许在瞬态用户激活（点击 / 按键）里调用 requestFullscreen，
   页面加载时直接调用通常会被拒绝。策略因此分三层：
     ① 加载时先尝试自动 requestFullscreen（kiosk / 已授权内核可能放行）；
     ② 被拒绝时只挂一组一次性捕获监听：首次 click / keydown 再请求一次。
        不 preventDefault、不 stopPropagation，桌面第一下操作照常生效；
        请求过即撤监听，成功失败都不再抢；其他入口（Super+Esc 等）进入
        全屏也会经 fullscreenchange 把监听撤掉；用户主动退出全屏后不会
        被拉回去，重新访问页面才重新按默认策略尝试；
     ③ 已安装 PWA 由 manifest.json 的 display_override（fullscreen 优先、
        standalone 兜底）进入无浏览器壳的应用窗口。
   已经在元素全屏或 display-mode: fullscreen 里时跳过，不重复请求。
   ?kiosk=1 时跳过自动全屏与 Super+Esc 切换，避免浏览器 kiosk 下弹出原生退出提示。

   手机横屏：网页不能随意锁方向；只有手机/非 kiosk 场景，在用户手势触发的全屏
   进入成功之后才尝试 screen.orientation.lock('landscape')，同步异常与 Promise
   rejection 一律吞掉。锁定不可用/失败时，竖屏显示 #rotate-hint「请横屏使用」，
   横屏隐藏；提示层 pointer-events:none，不拦触摸，也不旋转画布或变换触摸坐标。
   桌面浏览器与 kiosk 不尝试锁方向，也不显示提示。
   ========================================================================== */

const GESTURE_EVENTS = ['click', 'keydown'];
const FS_EVENTS = ['fullscreenchange', 'webkitfullscreenchange'];
const NON_ACTIVATING_KEYS = new Set([
  'Escape', 'Esc', 'Shift', 'Control', 'Alt', 'Meta', 'OS', 'CapsLock', 'AltGraph', 'Fn',
]);
const HANDHELD_UA = /Android|iPhone|iPad|iPod|Mobile|HarmonyOS|OpenHarmony/i;

function isKioskLaunch(win) {
  try {
    const search = win?.location?.search;
    return typeof search === 'string' && new URLSearchParams(search).get('kiosk') === '1';
  } catch {
    return false;
  }
}

function isHandheldDevice(win) {
  if (!win || isKioskLaunch(win)) return false;
  const nav = win.navigator;
  const ua = typeof nav?.userAgent === 'string' ? nav.userAgent : '';
  if (HANDHELD_UA.test(ua)) return true;
  if (nav?.userAgentData?.mobile === true) return true;
  let coarse = false;
  try {
    coarse = typeof win.matchMedia === 'function'
      && win.matchMedia('(pointer: coarse)').matches === true
      && win.matchMedia('(hover: none)').matches === true;
  } catch { coarse = false; }
  if (!coarse || !(Number(nav?.maxTouchPoints) > 0)) return false;
  const sw = Number(win.screen?.width);
  const sh = Number(win.screen?.height);
  return sw > 0 && sh > 0 && Math.min(sw, sh) <= 900;
}

function isPortrait(win) {
  try {
    if (typeof win?.matchMedia === 'function') {
      return win.matchMedia('(orientation: portrait)').matches === true;
    }
  } catch { /* 回退到视口尺寸 */ }
  const w = Number(win?.innerWidth);
  const h = Number(win?.innerHeight);
  return w > 0 && h > 0 && h > w;
}

function tryLockLandscape(win) {
  if (!isHandheldDevice(win)) return Promise.resolve(false);
  try {
    const orientation = win?.screen?.orientation;
    if (!orientation || typeof orientation.lock !== 'function') return Promise.resolve(false);
    return Promise.resolve(orientation.lock('landscape')).then(() => true, () => false);
  } catch {
    return Promise.resolve(false);
  }
}

function fullscreenElementOf(doc) {
  return doc.fullscreenElement || doc.webkitFullscreenElement || null;
}

function requestTarget(doc) {
  const root = doc?.documentElement;
  if (!root) return null;
  const fn = root.requestFullscreen || root.webkitRequestFullscreen;
  return typeof fn === 'function' ? { root, fn } : null;
}

function requestFullscreen(doc, win, fromGesture = false) {
  if (!doc || fullscreenElementOf(doc) || doc.fullscreenEnabled === false) {
    return Promise.resolve(false);
  }
  const target = requestTarget(doc);
  if (!target) return Promise.resolve(false);
  try {
    return Promise.resolve(target.fn.call(target.root)).then(() => {
      if (fromGesture) tryLockLandscape(win).catch(() => {});
      return true;
    }, () => false);
  } catch {
    return Promise.resolve(false);
  }
}

function exitFullscreen(doc) {
  if (!doc || !fullscreenElementOf(doc)) return Promise.resolve(false);
  const fn = doc.exitFullscreen || doc.webkitExitFullscreen;
  if (typeof fn !== 'function') return Promise.resolve(false);
  try {
    return Promise.resolve(fn.call(doc)).then(() => true, () => false);
  } catch {
    return Promise.resolve(false);
  }
}

/** 切换浏览器层全屏。wm 的 Super+Esc 与默认全屏共用这一条 request/exit 路径，
 *  含 webkit 前缀兜底；非安全上下文 / 被策略禁掉时的 rejection 一律吞掉；
 *  ?kiosk=1 时直接返回 false，不触发 requestFullscreen。 */
export function toggleBrowserFullscreen(doc = document, win = doc?.defaultView || globalThis) {
  if (isKioskLaunch(win)) return Promise.resolve(false);
  if (fullscreenElementOf(doc)) return exitFullscreen(doc);
  return requestFullscreen(doc, win, true);
}

/** 访问页面时的默认全屏：自动尝试一次，被拦截则等首次点击或按键再试一次。 */
export function initDefaultFullscreen(win = window, doc = document) {
  if (!win || !doc) return;
  if (isKioskLaunch(win)) return;
  if (fullscreenElementOf(doc) || doc.fullscreenEnabled === false) return;
  if (!requestTarget(doc)) return;
  try {
    if (typeof win.matchMedia === 'function'
      && win.matchMedia('(display-mode: fullscreen)').matches) return;
  } catch { /* 没有 matchMedia 的宿主按普通窗口处理 */ }

  let settled = false;
  let armed = false;

  function onGesture(ev) {
    if (settled) return;
    if (ev?.type === 'keydown') {
      if (ev.isComposing || NON_ACTIVATING_KEYS.has(String(ev.key ?? ''))) return;
    }
    settle();
    requestFullscreen(doc, win, true);
  }

  function onFsChange() {
    if (fullscreenElementOf(doc)) settle();
  }

  function disarm() {
    if (!armed) return;
    armed = false;
    for (const type of GESTURE_EVENTS) win.removeEventListener(type, onGesture, true);
    for (const type of FS_EVENTS) doc.removeEventListener(type, onFsChange);
  }

  function settle() {
    if (settled) return;
    settled = true;
    disarm();
  }

  function arm() {
    if (settled || armed || fullscreenElementOf(doc)) return;
    armed = true;
    for (const type of GESTURE_EVENTS) {
      win.addEventListener(type, onGesture, { capture: true, passive: true });
    }
    for (const type of FS_EVENTS) doc.addEventListener(type, onFsChange);
  }

  requestFullscreen(doc, win, false).then((ok) => {
    if (ok) settle();
    else arm();
  });
}

/** 手机竖屏降级提示：仅手机/非 kiosk 监听视口方向；横屏或桌面/kiosk 保持隐藏。 */
export function initMobileLandscape(win = window, doc = document) {
  if (!win || !doc) return;
  const hint = typeof doc.getElementById === 'function' ? doc.getElementById('rotate-hint') : null;
  if (!hint || !isHandheldDevice(win)) {
    if (hint) hint.hidden = true;
    return;
  }
  function sync() {
    hint.hidden = !isPortrait(win);
  }
  sync();
  if (typeof win.addEventListener === 'function') {
    win.addEventListener('resize', sync, { passive: true });
    win.addEventListener('orientationchange', sync, { passive: true });
  }
  try {
    const orientation = win.screen?.orientation;
    if (orientation && typeof orientation.addEventListener === 'function') {
      orientation.addEventListener('change', sync);
    }
  } catch { /* 没有 screen.orientation 事件的宿主只靠 resize/orientationchange */ }
}
