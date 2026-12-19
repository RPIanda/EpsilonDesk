// node tests/js/mobile_landscape.test.mjs
// 手机横屏：仅用户手势触发的全屏成功之后才尝试 screen.orientation.lock('landscape')；
// 自动全屏不锁；锁失败/API 缺失被吞掉；手机竖屏显示「请横屏」降级提示；
// 桌面浏览器与 kiosk 不锁方向、不显示提示、不加监听。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  initDefaultFullscreen, initMobileLandscape, toggleBrowserFullscreen,
} from '../../web/desk/js/fullscreen.js';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function listenerBag() {
  const map = new Map();
  return {
    map,
    add(type, fn) {
      if (!map.has(type)) map.set(type, new Set());
      map.get(type).add(fn);
    },
    remove(type, fn) { map.get(type)?.delete(fn); },
    count() {
      let n = 0;
      for (const set of map.values()) n += set.size;
      return n;
    },
    fire(type, ev = { type }) {
      for (const fn of [...(map.get(type) || [])]) fn(ev);
    },
  };
}

const DESKTOP_UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36';
const PHONE_UA = 'Mozilla/5.0 (Linux; Android 14; ALN-AL00) AppleWebKit/537.36 '
  + 'Chrome/114.0.0.0 Mobile Safari/537.36 HuaweiBrowser/14.0';

function makeEnv({
  plan = ['reject'],
  displayFullscreen = false,
  search = '',
  ua = DESKTOP_UA,
  coarse = false,
  hoverNone = coarse,
  touch = 0,
  screenSize = [1920, 1080],
  portrait = false,
  orientation = 'ok',
} = {}) {
  let index = 0;
  const state = { portrait, coarse, hoverNone };
  const calls = { request: 0, lock: [], lockSawFullscreen: [] };
  const log = [];
  const winBag = listenerBag();
  const docBag = listenerBag();
  const orientationBag = listenerBag();
  const hint = { hidden: true };
  const doc = {
    fullscreenEnabled: true,
    fullscreenElement: null,
    webkitFullscreenElement: null,
    documentElement: {},
    addEventListener(type, fn) { docBag.add(type, fn); },
    removeEventListener(type, fn) { docBag.remove(type, fn); },
    dispatch(type, ev) { docBag.fire(type, ev); },
    getElementById(id) { return id === 'rotate-hint' ? hint : null; },
  };
  const orientationObj = {
    addEventListener(type, fn) { orientationBag.add(type, fn); },
    removeEventListener(type, fn) { orientationBag.remove(type, fn); },
  };
  if (orientation !== 'missing' && orientation !== 'no-lock') {
    orientationObj.lock = (value) => {
      calls.lock.push(value);
      calls.lockSawFullscreen.push(Boolean(doc.fullscreenElement));
      log.push('lock');
      if (orientation === 'reject') return Promise.reject(new Error('lock denied'));
      if (orientation === 'throw') throw new Error('lock threw');
      return Promise.resolve();
    };
  }
  const win = {
    location: { search },
    navigator: { userAgent: ua, maxTouchPoints: touch },
    screen: {
      width: screenSize[0],
      height: screenSize[1],
      ...(orientation === 'missing' ? {} : { orientation: orientationObj }),
    },
    get innerWidth() { return state.portrait ? 390 : 844; },
    get innerHeight() { return state.portrait ? 844 : 390; },
    addEventListener(type, fn) { winBag.add(type, fn); },
    removeEventListener(type, fn) { winBag.remove(type, fn); },
    dispatch(type, ev) { winBag.fire(type, ev); },
    matchMedia: (q) => ({
      matches: q === '(display-mode: fullscreen)' ? displayFullscreen
        : q === '(orientation: portrait)' ? state.portrait
        : q === '(pointer: coarse)' ? state.coarse
        : q === '(hover: none)' ? state.hoverNone
        : false,
    }),
  };
  doc.defaultView = win;
  const onRequest = () => {
    calls.request += 1;
    log.push('request');
    const outcome = plan[Math.min(index, plan.length - 1)];
    index += 1;
    if (outcome === 'throw') throw new Error('denied');
    if (outcome === 'reject') return Promise.reject(new Error('denied'));
    doc.fullscreenElement = doc.documentElement;
    log.push('fullscreen');
    return outcome === 'undefined' ? undefined : Promise.resolve();
  };
  doc.documentElement.requestFullscreen = onRequest;
  doc.exitFullscreen = () => {
    doc.fullscreenElement = null;
    doc.webkitFullscreenElement = null;
    return Promise.resolve();
  };
  return { win, doc, hint, calls, log, state, winBag, docBag, orientationBag };
}

const phoneOptions = (extra = {}) => ({
  ua: PHONE_UA,
  coarse: true,
  hoverNone: true,
  touch: 5,
  screenSize: [390, 844],
  portrait: true,
  ...extra,
});

const clickEvent = () => ({
  type: 'click',
  preventDefault() { throw new Error('不许 preventDefault'); },
  stopPropagation() { throw new Error('不许 stopPropagation'); },
});

// ① 自动全屏成功没有用户手势：不锁方向
{
  const env = makeEnv(phoneOptions({ plan: ['resolve'] }));
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 1);
  assert.deepEqual(env.calls.lock, [], '自动全屏不属于用户手势，不许锁方向');
}

// ② 首次点击触发全屏成功之后，才调用 screen.orientation.lock('landscape')
{
  const env = makeEnv(phoneOptions({ plan: ['reject', 'resolve'] }));
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 1);
  assert.deepEqual(env.calls.lock, []);
  env.win.dispatch('click', clickEvent());
  await tick();
  assert.equal(env.calls.request, 2);
  assert.deepEqual(env.calls.lock, ['landscape']);
  assert.deepEqual(env.calls.lockSawFullscreen, [true], '调用锁方向时必须已经进入全屏');
  assert.ok(env.log.indexOf('fullscreen') >= 0 && env.log.indexOf('fullscreen') < env.log.indexOf('lock'),
    '全屏成功在前，方向锁定在后');
}

// ③ 共享的全屏开关（Super+Esc）也只在 request 成功后锁横屏
{
  const env = makeEnv(phoneOptions({ plan: ['resolve'] }));
  assert.equal(await toggleBrowserFullscreen(env.doc, env.win), true);
  await tick();
  assert.deepEqual(env.calls.lock, ['landscape']);
  assert.deepEqual(env.calls.lockSawFullscreen, [true]);
}

// ④ 全屏失败时绝不调用锁方向
{
  for (const outcome of ['reject', 'throw']) {
    const env = makeEnv(phoneOptions({ plan: ['reject', outcome] }));
    initDefaultFullscreen(env.win, env.doc);
    await tick();
    env.win.dispatch('click', clickEvent());
    await tick();
    assert.equal(env.calls.request, 2);
    assert.deepEqual(env.calls.lock, [], '全屏没成功就不能锁方向');
  }
}

// ⑤ lock 同步抛错 / Promise rejection 都被吞掉，不破坏全屏结果
for (const orientation of ['reject', 'throw']) {
  const env = makeEnv(phoneOptions({ plan: ['reject', 'resolve'], orientation }));
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  env.win.dispatch('click', clickEvent());
  await tick();
  await tick();
  assert.deepEqual(env.calls.lock, ['landscape']);
  assert.equal(env.doc.fullscreenElement, env.doc.documentElement);
}

// ⑥ orientation API 缺失 / 没有 lock 方法：不抛错、不调用锁
for (const orientation of ['missing', 'no-lock']) {
  const env = makeEnv(phoneOptions({ plan: ['reject', 'resolve'], orientation }));
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  env.win.dispatch('click', clickEvent());
  await tick();
  assert.equal(env.doc.fullscreenElement, env.doc.documentElement);
  assert.deepEqual(env.calls.lock, []);
}

// ⑦ 手机竖屏显示「请横屏」，横屏隐藏，并跟随 resize/orientationchange/change
{
  const env = makeEnv(phoneOptions());
  initMobileLandscape(env.win, env.doc);
  assert.equal(env.hint.hidden, false, '手机竖屏应显示提示');
  assert.ok(env.winBag.map.get('resize')?.size === 1);
  assert.ok(env.winBag.map.get('orientationchange')?.size === 1);
  assert.ok(env.orientationBag.map.get('change')?.size === 1);

  env.state.portrait = false;
  env.win.dispatch('resize', { type: 'resize' });
  assert.equal(env.hint.hidden, true, '横屏应隐藏提示');

  env.state.portrait = true;
  env.win.dispatch('orientationchange', { type: 'orientationchange' });
  assert.equal(env.hint.hidden, false);

  env.state.portrait = false;
  env.orientationBag.fire('change', { type: 'change' });
  assert.equal(env.hint.hidden, true);
}

// ⑧ 无移动 UA 时的触控平板兜底：coarse + hover:none + 触控点 + 小屏短边
{
  const env = makeEnv({
    ua: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15',
    coarse: true,
    hoverNone: true,
    touch: 5,
    screenSize: [820, 1180],
    portrait: true,
    plan: ['reject', 'resolve'],
  });
  initMobileLandscape(env.win, env.doc);
  assert.equal(env.hint.hidden, false);
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  env.win.dispatch('click', clickEvent());
  await tick();
  assert.deepEqual(env.calls.lock, ['landscape']);
}

// ⑨ 桌面浏览器（即使窗口窄成竖屏）不锁方向、不显示提示、不加方向监听
{
  const env = makeEnv({
    portrait: true,
    plan: ['reject', 'resolve'],
  });
  assert.equal(env.hint.hidden, true);
  initMobileLandscape(env.win, env.doc);
  assert.equal(env.hint.hidden, true, '桌面浏览器不显示请横屏提示');
  assert.equal(env.winBag.count(), 0, '桌面浏览器不加视口方向监听');
  assert.equal(env.orientationBag.count(), 0);
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  env.win.dispatch('click', clickEvent());
  await tick();
  assert.equal(env.calls.request, 2);
  assert.deepEqual(env.calls.lock, [], '桌面浏览器不尝试锁定方向');
}

// ⑩ kiosk 模式（?kiosk=1）即使手机 UA 也完全不触发横屏逻辑
{
  const env = makeEnv(phoneOptions({ search: '?kiosk=1' }));
  env.hint.hidden = false;
  initMobileLandscape(env.win, env.doc);
  assert.equal(env.hint.hidden, true, 'kiosk 强制隐藏提示');
  assert.equal(env.winBag.count(), 0);
  assert.equal(env.orientationBag.count(), 0);
  initDefaultFullscreen(env.win, env.doc);
  env.win.dispatch('click', clickEvent());
  await tick();
  assert.equal(env.calls.request, 0);
  assert.equal(await toggleBrowserFullscreen(env.doc, env.win), false);
  assert.deepEqual(env.calls.lock, []);
}

// ⑪ 页面与接线契约
const mainJs = read('web/desk/js/main.js');
assert.match(mainJs, /import \{[^}]*initMobileLandscape[^}]*\} from '\.\/fullscreen\.js'/,
  'main.js 没有引入手机横屏初始化');
assert.match(mainJs, /async function main\(\) \{\s*initDefaultFullscreen\(\);[^\n]*\n\s*initMobileLandscape\(\);/,
  'main.js 启动时应同时初始化全屏与手机横屏降级');
const indexHtml = read('web/desk/index.html');
assert.match(indexHtml, /id="rotate-hint"[^>]*hidden/, 'index.html 缺少默认隐藏的 #rotate-hint');
assert.match(indexHtml, /请横屏使用/);
const layoutCss = read('web/desk/css/layout.css');
assert.match(layoutCss, /\.rotate-hint\s*\{[^}]*pointer-events:\s*none/s,
  '请横屏提示层不能拦截触摸');
assert.doesNotMatch(layoutCss, /transform:\s*rotate\(/, '不得用旋转画布方式伪造横屏');
const fullscreenJs = read('web/desk/js/fullscreen.js');
assert.match(fullscreenJs, /orientation\.lock\('landscape'\)/,
  '全屏成功后应尝试 screen.orientation.lock(\'landscape\')');

console.log('mobile_landscape: 手势全屏后锁横屏 / 失败降级提示 / 桌面与 kiosk 隔离 全部对上');
