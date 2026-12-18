// node tests/js/default_fullscreen.test.mjs
// 「访问页面时默认全屏」的三层策略与边界：
//   ① 加载先自动 requestFullscreen；成功即收口，不挂任何手势监听；
//   ② 被浏览器拒绝（无用户激活）→ 挂一次性 capture 监听，首次 click / keydown
//      再请求一次；不 preventDefault / stopPropagation，桌面第一下操作照常生效；
//      请求过即撤监听，失败不再重试；其他入口进入全屏也经 fullscreenchange 撤监听；
//   ③ 已在元素全屏 / display-mode: fullscreen / 无 API / 被禁用时跳过。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  initDefaultFullscreen, toggleBrowserFullscreen,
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

function makeEnv({ plan = ['reject'], mode = 'browser', api = 'standard', enabled = true, search = '' } = {}) {
  let index = 0;
  const calls = { request: 0, exit: 0 };
  const winBag = listenerBag();
  const docBag = listenerBag();
  const doc = {
    fullscreenEnabled: enabled,
    fullscreenElement: null,
    webkitFullscreenElement: null,
    documentElement: {},
    addEventListener(type, fn) { docBag.add(type, fn); },
    removeEventListener(type, fn) { docBag.remove(type, fn); },
    dispatch(type, ev) { docBag.fire(type, ev); },
  };
  const win = {
    location: { search },
    addEventListener(type, fn) { winBag.add(type, fn); },
    removeEventListener(type, fn) { winBag.remove(type, fn); },
    dispatch(type, ev) { winBag.fire(type, ev); },
    matchMedia: (q) => ({ matches: q === '(display-mode: fullscreen)' && mode === 'fullscreen' }),
  };
  doc.defaultView = win;
  const onRequest = () => {
    calls.request += 1;
    const outcome = plan[Math.min(index, plan.length - 1)];
    index += 1;
    if (outcome === 'throw') throw new Error('denied');
    if (outcome === 'reject') return Promise.reject(new Error('denied'));
    doc.fullscreenElement = doc.documentElement;
    if (outcome === 'undefined') return undefined;   // webkit 前缀返回 undefined
    return Promise.resolve();
  };
  const onExit = () => {
    calls.exit += 1;
    doc.fullscreenElement = null;
    doc.webkitFullscreenElement = null;
    return Promise.resolve();
  };
  if (api === 'standard') {
    doc.documentElement.requestFullscreen = onRequest;
    doc.exitFullscreen = onExit;
  } else if (api === 'webkit') {
    doc.documentElement.webkitRequestFullscreen = onRequest;
    doc.webkitExitFullscreen = onExit;
  }
  return { win, doc, calls, winBag, docBag };
}

const noopEvent = (type, extra = {}) => ({
  type,
  prevented: false,
  stopped: false,
  preventDefault() { this.prevented = true; },
  stopPropagation() { this.stopped = true; },
  ...extra,
});

// ① 自动全屏成功：不挂手势监听，后续点击不再请求
{
  const env = makeEnv({ plan: ['resolve'] });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 1);
  assert.equal(env.winBag.count(), 0);
  assert.equal(env.docBag.count(), 0);
  env.win.dispatch('click', noopEvent('click'));
  await tick();
  assert.equal(env.calls.request, 1);
}

// ② 自动被拒（无用户激活）→ 首次点击进入，不拦原事件，之后撤监听不再重试
{
  const env = makeEnv({ plan: ['reject', 'resolve'] });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 1);
  assert.equal(env.winBag.map.get('click')?.size, 1);
  assert.equal(env.winBag.map.get('keydown')?.size, 1);
  assert.equal(env.docBag.map.get('fullscreenchange')?.size, 1);
  const ev = noopEvent('click');
  env.win.dispatch('click', ev);
  await tick();
  assert.equal(env.calls.request, 2);
  assert.equal(env.doc.fullscreenElement, env.doc.documentElement);
  assert.equal(ev.prevented, false, '首次点击不许被 preventDefault');
  assert.equal(ev.stopped, false, '首次点击不许被 stopPropagation');
  assert.equal(env.winBag.count(), 0, '请求过即撤监听');
  assert.equal(env.docBag.count(), 0);
  env.win.dispatch('click', noopEvent('click'));
  await tick();
  assert.equal(env.calls.request, 2, '用户之后退出全屏也不会被拉回去');
}

// ③ 按键降级：Esc / 纯修饰键 / IME 组合中不触发；普通按键触发且不拦事件
{
  const env = makeEnv({ plan: ['reject', 'resolve'] });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  env.win.dispatch('keydown', { type: 'keydown', key: 'Escape', isComposing: false });
  env.win.dispatch('keydown', { type: 'keydown', key: 'Shift', isComposing: false });
  env.win.dispatch('keydown', { type: 'keydown', key: 'a', isComposing: true });
  await tick();
  assert.equal(env.calls.request, 1, '没有用户激活的按键不算首次交互');
  const ev = {
    type: 'keydown',
    key: 'a',
    isComposing: false,
    preventDefault() { throw new Error('不许 preventDefault'); },
    stopPropagation() { throw new Error('不许 stopPropagation'); },
  };
  env.win.dispatch('keydown', ev);
  await tick();
  assert.equal(env.calls.request, 2);
  assert.equal(env.winBag.count(), 0);
}

// ④ 已经在全屏 / 无 API / 被禁用的宿主：跳过且不抛错
for (const setup of [
  () => { const e = makeEnv(); e.doc.fullscreenElement = e.doc.documentElement; return e; },
  () => makeEnv({ mode: 'fullscreen' }),
  () => makeEnv({ api: 'none' }),
  () => makeEnv({ enabled: false }),
]) {
  const env = setup();
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 0);
  assert.equal(env.winBag.count(), 0);
  assert.equal(env.docBag.count(), 0);
}

// ⑤ 同步抛错（策略拒绝）同样落到首次点击降级
{
  const env = makeEnv({ plan: ['throw', 'resolve'] });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.winBag.map.get('click')?.size, 1);
  env.win.dispatch('click', noopEvent('click'));
  await tick();
  assert.equal(env.calls.request, 2);
  assert.equal(env.doc.fullscreenElement, env.doc.documentElement);
}

// ⑥ webkit 前缀兜底（返回 undefined 视为成功）
{
  const env = makeEnv({ plan: ['undefined'], api: 'webkit' });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 1);
  assert.equal(env.winBag.count(), 0);
  assert.equal(env.docBag.count(), 0);
}

// ⑦ 别的入口（Super+Esc / F11 内核）进入全屏时，经 fullscreenchange 撤掉监听
{
  const env = makeEnv({ plan: ['reject', 'resolve'] });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.winBag.map.get('click')?.size, 1);
  env.doc.fullscreenElement = env.doc.documentElement;
  env.doc.dispatch('fullscreenchange', { type: 'fullscreenchange' });
  assert.equal(env.winBag.count(), 0);
  assert.equal(env.docBag.count(), 0);
  env.win.dispatch('click', noopEvent('click'));
  await tick();
  assert.equal(env.calls.request, 1);
}

// ⑧ 共享的全屏开关：request ↔ exit，webkit 前缀可退出，rejection 如实吞掉
{
  const env = makeEnv({ plan: ['resolve', 'resolve'] });
  await toggleBrowserFullscreen(env.doc);
  assert.equal(env.calls.request, 1);
  assert.equal(env.doc.fullscreenElement, env.doc.documentElement);
  await toggleBrowserFullscreen(env.doc);
  assert.equal(env.calls.exit, 1);
  assert.equal(env.doc.fullscreenElement, null);

  const webkit = makeEnv({ api: 'webkit' });
  webkit.doc.webkitFullscreenElement = webkit.doc.documentElement;
  await toggleBrowserFullscreen(webkit.doc);
  assert.equal(webkit.calls.exit, 1);

  const denied = makeEnv({ plan: ['reject'] });
  assert.equal(await toggleBrowserFullscreen(denied.doc), false);
}

// ⑨ kiosk 启动（?kiosk=1）：不自动全屏、不挂首次交互监听，Super+Esc 也不再请求
for (const search of ['?kiosk=1', '?foo=1&kiosk=1']) {
  const env = makeEnv({ plan: ['resolve'], search });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 0, 'kiosk 下不许自动 requestFullscreen');
  assert.equal(env.winBag.count(), 0, 'kiosk 下不挂手势监听');
  assert.equal(env.docBag.count(), 0);
  env.win.dispatch('click', noopEvent('click'));
  env.win.dispatch('keydown', { type: 'keydown', key: 'a', isComposing: false });
  await tick();
  assert.equal(env.calls.request, 0, 'kiosk 下首次交互也不补全屏');
  assert.equal(await toggleBrowserFullscreen(env.doc), false);
  assert.equal(env.calls.request, 0, 'kiosk 下 Super+Esc 不发 requestFullscreen');
  assert.equal(env.calls.exit, 0);
}

// ⑩ 非 kiosk 查询参数不误伤：默认全屏与首次点击降级照常
{
  const env = makeEnv({ plan: ['reject'], search: '?foo=1&kiosk=0' });
  initDefaultFullscreen(env.win, env.doc);
  await tick();
  assert.equal(env.calls.request, 1);
  assert.equal(env.winBag.map.get('click')?.size, 1);
}

// ⑪ 接线与页面契约
const mainJs = read('web/desk/js/main.js');
assert.match(mainJs, /import \{[^}]*initDefaultFullscreen[^}]*\} from '\.\/fullscreen\.js'/,
  'main.js 没有引入默认全屏模块');
assert.match(mainJs, /async function main\(\) \{\s*initDefaultFullscreen\(\);/,
  'main.js 没有在启动时调用 initDefaultFullscreen');
const wmJs = read('web/desk/js/wm.js');
assert.match(wmJs, /\{ toggleBrowserFullscreen \} from '\.\/fullscreen\.js'/,
  'wm.js 没有复用 fullscreen.js 的 request/exit 路径');
assert.match(wmJs, /toggleFullscreen\(\) \{\s*toggleBrowserFullscreen\(\);/,
  'wm.toggleFullscreen 没有走共享路径');
const manifest = JSON.parse(read('web/desk/manifest.json'));
assert.equal(manifest.display_override[0], 'fullscreen', 'manifest 第一优先仍是 fullscreen');
assert.ok(['fullscreen', 'standalone'].includes(manifest.display), 'manifest display 需有合理兜底');
assert.match(read('web/desk/index.html'), /<link rel="manifest" href="\.\/manifest\.json">/,
  'index.html 没挂 manifest（PWA 全屏兜底失效）');

const deComment = (s) => s.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ');
const fsCode = deComment(read('web/desk/js/fullscreen.js'));
assert.doesNotMatch(fsCode, /preventDefault|stopPropagation/,
  '默认全屏模块不许拦截桌面输入事件');
assert.doesNotMatch(fsCode, /localStorage|sessionStorage|indexedDB/,
  '默认全屏模块不碰任何 storage');

console.log('default_fullscreen: 自动请求 / 首次点击按键 / 跳过边界 / 撤监听 / manifest 兜底 全部对上');
