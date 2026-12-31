/* EpsilonDesk 移动端壳：原型 UI + 真实 PTY / APPS / 状态数据。 */
import * as api from './api.js';
import * as conn from './conn.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { applyDevice } from './device.js';
import { createRadioAudio } from './radio-audio.js';
import { createBatteryPanel } from './battery-panel.js';
import {
  barBatteryIcon, barNetworkIcon, netConnectivity, networkHeading, NF_BATTERY_FALLBACK,
} from './nerd-bar.js';
import './mobile_sky.js';

applyDevice();

const NS = 'http://www.w3.org/2000/svg';
const $ = (sel, root = document) => root.querySelector(sel);

const niriEl = $('#niri');
const kb = $('#keyboard');
const kbRows = $('#kbRows');
const touchbar = $('#touchbar');
const brandBtn = $('#touchbarBrandBtn');
const launchEl = $('#launch');
const launchZone = $('#launchZone');
const launchRail = $('#launchRail');
const clockEl = $('#clock');

function icoUse(id) {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('class', 'ico');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(NS, 'use');
  use.setAttribute('href', '#' + id);
  svg.appendChild(use);
  return svg;
}

function haptic() {
  try { if (navigator.vibrate) navigator.vibrate(6); } catch { /* ignore */ }
}

function pressVisual(el) {
  if (!el) return;
  el.classList.add('is-down');
  setTimeout(() => el.classList.remove('is-down'), 120);
}

/* ---------------- session / real apps ---------------- */
let session = { username: '本机', admin: true };
let APPS = [];
const windows = new Map();
const cols = [];
let activeCol = 0;
let activeTarget = 'terminal';

const MOBILE_APP_KEYS = ['terminal'];

const COL_DEFS = [
  { col: 'terminal', apps: ['terminal'] },
];

function createAppCtx(app, w) {
  return {
    isAdmin: () => Boolean(session.admin),
    mobile: true,
    termAutoFocus: false,
    termMin: app.termMin || null,
    winId: app.key,
    winLabel: app.en || app.key,
    winTitle: () => {},
    winTabs: () => {},
    termStatus: () => {},
    termFocused: () => {},
    termSession: (sid) => {
      w.hasSession = Boolean(sid);
      if (sid) w.everOpened = true;
    },
  };
}

function setActiveTarget(key) {
  activeTarget = key;
  for (const [k, w] of windows) w.el.dataset.active = k === key ? 'true' : 'false';
}

function ensureWindow(key) {
  const w = windows.get(key);
  if (!w) return null;
  if (w.started) {
    if (w.everOpened && !w.hasSession && w.inst) {
      try { w.inst.destroy?.(); } catch { /* ignore */ }
      w.body.replaceChildren();
      w.inst = null;
      w.started = false;
      w.everOpened = false;
      w.hasSession = false;
    } else {
      return w;
    }
  }
  w.started = true;
  w.body.replaceChildren();
  try {
    w.inst = w.app.factory(w.body, createAppCtx(w.app, w), '');
  } catch (err) {
    console.error('[mobile] app start failed', key, err);
    w.body.append(h('div.ln.err', {}, '启动失败：' + (err && err.message ? err.message : err)));
  }
  return w;
}

function activeInstance() {
  let key = activeTarget;
  if (!windows.has(key)) key = 'terminal';
  const w = ensureWindow(key);
  return w ? w.inst : null;
}

function inputData(data) {
  const inst = activeInstance();
  if (!inst || typeof inst.input !== 'function') return false;
  return Boolean(inst.input(data));
}

function buildDesktop() {
  for (const def of COL_DEFS) {
    const apps = def.apps.map((k) => APPS.find((a) => a.key === k)).filter(Boolean);
    if (!apps.length) continue;
    const stacked = apps.length > 1;
    const colEl = h(stacked ? 'div.niri__col.niri__col--stack' : 'div.niri__col', {
      dataset: { col: def.col, app: apps.map((a) => a.key).join(' ') },
      attrs: { 'aria-label': apps.map((a) => a.label).join(' / ') + ' 窗口列' },
    });
    for (const app of apps) {
      const fitEl = h('span.win__fit', { attrs: { hidden: true } });
      const bar = h('header.win__bar', {},
        h('span.win__dot', { attrs: { 'aria-hidden': 'true' } }),
        h('span.win__title', {}, app.en || app.key),
        fitEl,
        h('span.win__tab', {}, app.label || app.key),
        h('span.win__x', { attrs: { 'aria-hidden': 'true' } }, icoUse('i-x')));
      const body = h('div.win__body.win__body--term');
      body.append(h('div.ln.dim', {}, '点 Touch Bar 的 ε 启动 ' + (app.label || app.key)));
      const winEl = h('div.win.win--term', {
        dataset: { win: app.key, active: 'false' },
        attrs: { 'aria-label': app.label || app.key },
      }, bar, body);
      const w = {
        app, el: winEl, body, fitEl, inst: null,
        started: false, everOpened: false, hasSession: false,
      };
      windows.set(app.key, w);
      winEl.addEventListener('pointerdown', () => {
        focusWindow(app.key);
      }, { passive: true });
      colEl.append(winEl);
    }
    cols.push({ col: def.col, apps: apps.map((a) => a.key), el: colEl });
    niriEl.append(colEl);
  }
  setActiveTarget('terminal');
}

function focusWindow(key) {
  const w = windows.get(key);
  if (!w) return;
  ensureWindow(key);
  setActiveTarget(key);
  const idx = cols.findIndex((c) => c.apps.includes(key));
  if (idx >= 0 && idx !== activeCol) scrollToCol(idx);
  flashWin(w.el);
  haptic();
}

/* ---------------- real status bar ---------------- */
const statusbar = $('#statusbar');
const netSlot = $('[data-slot="net"]', statusbar);
const sysSlot = $('[data-slot="sysmon"]', statusbar);
const batSlot = $('[data-slot="battery"]', statusbar);
const batteryPanel = createBatteryPanel();
statusbar.append(batteryPanel.element);
let batteryOpen = false;
let wifiLink = null;
let netInfo = null;
let metricsState = { has: false, battery: null, cpu: null };

function setBatteryOpen(open) {
  open = Boolean(open) && !batSlot.hidden;
  if (open === batteryOpen) return;
  batteryOpen = open;
  batteryPanel.element.hidden = !batteryOpen;
  batSlot.dataset.open = batteryOpen ? 'true' : 'false';
  batSlot.setAttribute('aria-expanded', batteryOpen ? 'true' : 'false');
  if (batteryOpen) batteryPanel.render(metricsState.battery);
}

batSlot.addEventListener('click', (ev) => {
  ev.stopPropagation();
  setBatteryOpen(!batteryOpen);
});

batSlot.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Enter' && ev.key !== ' ') return;
  ev.preventDefault();
  ev.stopPropagation();
  setBatteryOpen(!batteryOpen);
});

document.addEventListener('pointerdown', (ev) => {
  if (!batteryOpen) return;
  const t = ev.target;
  if (t instanceof Element && t.closest('.battery-panel, .statusbar__slot[data-slot="battery"]')) return;
  setBatteryOpen(false);
}, true);

document.addEventListener('keydown', (ev) => {
  if (!batteryOpen || ev.key !== 'Escape') return;
  ev.preventDefault();
  ev.stopPropagation();
  setBatteryOpen(false);
}, true);

function renderNet() {
  const st = netInfo;
  const connected = st ? Boolean(st.connected) : Boolean(wifiLink && wifiLink.connected);
  const connectivity = st ? netConnectivity(st) : 'full';
  $('.statusbar__nf', netSlot).textContent = barNetworkIcon(connected, connectivity);
  netSlot.dataset.state = connected ? 'on' : 'off';
  let label;
  if (st) label = networkHeading(st);
  else if (wifiLink && wifiLink.connected) label = wifiLink.ssid || 'Wi-Fi';
  else label = wifiLink ? 'Wi-Fi 未连接' : '网络状态未知';
  netSlot.setAttribute('aria-label', label);
  netSlot.title = label;
}

function renderSysmon() {
  const pct = metricsState.cpu;
  if (typeof pct === 'number' && Number.isFinite(pct)) {
    sysSlot.dataset.state = 'on';
    sysSlot.setAttribute('aria-label', '系统资源 CPU ' + Math.round(pct) + '%');
    sysSlot.title = '系统资源 · CPU ' + Math.round(pct) + '%';
  } else {
    sysSlot.dataset.state = 'unknown';
    sysSlot.setAttribute('aria-label', '系统资源');
    sysSlot.title = '系统资源：暂无数据';
  }
}

function renderBattery() {
  if (!metricsState.has) {
    batSlot.hidden = true;
    setBatteryOpen(false);
    return;
  }
  batSlot.hidden = false;
  batSlot.dataset.state = 'on';
  const battery = metricsState.battery;
  $('.statusbar__nf', batSlot).textContent = barBatteryIcon(battery) || NF_BATTERY_FALLBACK;
  if (!battery || battery.present === false) {
    batSlot.setAttribute('aria-label', '市电供电');
    batSlot.title = '市电供电';
  } else {
    const pct = Math.round(Number(battery.percent) || 0);
    const label = battery.charging ? `充电中 ${pct}%` : `电池 ${pct}%`;
    batSlot.setAttribute('aria-label', label);
    batSlot.title = label;
  }
  batteryPanel.render(battery);
}

function applyMetrics(m) {
  if (!m) return;
  metricsState.has = true;
  metricsState.battery = m.battery || null;
  const cpu = m.cpu && typeof m.cpu.usage_percent === 'number' ? m.cpu.usage_percent : null;
  metricsState.cpu = cpu;
  renderBattery();
  renderSysmon();
}

function pullNet() {
  api.soft(api.wifiStatus()).then((s) => {
    if (!s) return;
    if (s.link !== undefined) wifiLink = s.link;
    renderNet();
  }).catch(() => {});
  api.soft(api.netStatus({ ping: false })).then((body) => {
    if (!body) return;
    netInfo = body.status && typeof body.status === 'object' ? body.status : null;
    renderNet();
  }).catch(() => {});
}

function refreshFitBadges() {
  for (const w of windows.values()) {
    if (!w.fitEl) continue;
    const m = w.inst && typeof w.inst.metrics === 'function' ? w.inst.metrics() : null;
    if (m && m.minCols && Number(m.fit) < 0.999) {
      w.fitEl.hidden = false;
      w.fitEl.textContent = `小屏适配 ${m.minCols}×${m.minRows} · ${Math.round(m.fit * 100)}%`;
    } else {
      w.fitEl.hidden = true;
      w.fitEl.textContent = '';
    }
  }
}

/* ---------------- keyboard ---------------- */
const state = {
  shift: 0, page: 'abc', ctrl: false, alt: false, super: false,
};

const L = (ch) => ({ t: ch, v: ch, alpha: true, key: ch });
const P = (ch) => ({ t: ch, v: ch, key: ch });
const S = (ch) => ({ t: ch, v: ch });
const space = (w) => ({ t: '空格', act: 'space', cls: 'is-mod is-space', w, aria: '空格' });
const back = { icon: 'i-back', act: 'back', cls: 'is-mod', w: 1.5, aria: '退格' };
const enter = { icon: 'i-enter', act: 'enter', cls: 'is-accent', w: 2.1, aria: '回车' };
const shiftKey = { icon: 'i-shift', act: 'shift', cls: 'is-mod', w: 1.5, aria: 'Shift 大小写' };
const pageKey = (t, target, aria, w) => ({ t, act: 'page', v: target, cls: 'is-mod is-page', w, aria });

const PAGES = {
  abc: [
    { keys: [...'qwertyuiop'].map(L) },
    { indent: true, keys: [...'asdfghjkl'].map(L) },
    { keys: [shiftKey, ...[...'zxcvbnm'].map(L), back] },
    { keys: [pageKey('123', 'num', '数字和符号', 1.5), P(','), space(4.4), P('.'), enter] },
  ],
  num: [
    { keys: [...'1234567890'].map(P) },
    { keys: ['-', '/', ':', ';', '(', ')', '$', '&', '@', '"'].map(S) },
    { keys: [pageKey('#+=', 'sym', '更多符号', 1.5), P('.'), P(','), P('?'), P('!'), P("'"), P('+'), P('='), back] },
    { keys: [pageKey('ABC', 'abc', '字母键盘', 1.5), space(6.4), enter] },
  ],
  sym: [
    { keys: ['[', ']', '{', '}', '#', '%', '^', '*', '+', '='].map(S) },
    { keys: ['_', '\\', '|', '~', '<', '>', '$', '&', '"', "'"].map(S) },
    { keys: [pageKey('123', 'num', '数字和符号', 1.5), P('.'), P(','), P('?'), P('!'), P(':'), P(';'), P('-'), back] },
    { keys: [pageKey('ABC', 'abc', '字母键盘', 1.5), space(6.4), enter] },
  ],
};

function makeKeyEl(k) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'kb__key' + (k.cls ? ' ' + k.cls : '') + (k.alpha ? ' is-alpha' : '');
  if (k.act) b.dataset.act = k.act;
  if (k.v !== undefined) b.dataset.v = k.v;
  if (k.key) b.dataset.key = k.key;
  if (k.w && k.w !== 1) b.dataset.w = String(k.w);
  b.setAttribute('aria-label', k.aria || k.t || k.v || '');
  if (k.icon) b.append(icoUse(k.icon));
  else b.textContent = k.t;
  return b;
}

function renderKeyboard() {
  const rows = PAGES[state.page] || PAGES.abc;
  kbRows.replaceChildren();
  for (const row of rows) {
    const r = document.createElement('div');
    r.className = 'kb__row' + (row.indent ? ' kb__row--indent' : '');
    r.style.gridTemplateColumns = row.keys.map((k) => (k.w || 1) + 'fr').join(' ');
    for (const k of row.keys) r.appendChild(makeKeyEl(k));
    kbRows.appendChild(r);
  }
  syncModsUI();
}

function syncModsUI() {
  kb.classList.toggle('kb--shift', state.shift > 0);
  const shiftEl = kb.querySelector('[data-act="shift"]');
  if (shiftEl) {
    shiftEl.classList.toggle('is-on', state.shift === 1);
    shiftEl.classList.toggle('is-lock', state.shift === 2);
    shiftEl.setAttribute('aria-pressed', state.shift > 0 ? 'true' : 'false');
    const use = shiftEl.querySelector('use');
    if (use) use.setAttribute('href', state.shift === 2 ? '#i-caps' : '#i-shift');
    shiftEl.setAttribute('aria-label', state.shift === 2 ? 'Shift 已锁定' : 'Shift 大小写');
  }
  for (const mod of ['ctrl', 'alt', 'super']) {
    const el = document.querySelector('.kb__key[data-act="' + mod + '"]');
    if (!el) continue;
    el.classList.toggle('is-on', state[mod]);
    el.setAttribute('aria-pressed', state[mod] ? 'true' : 'false');
  }
}

function setPage(p) {
  if (!PAGES[p]) return;
  state.page = p;
  state.shift = 0;
  state.ctrl = false;
  state.alt = false;
  state.super = false;
  renderKeyboard();
}

function cycleShift() {
  state.shift = state.shift === 0 ? 1 : state.shift === 1 ? 2 : 0;
  syncModsUI();
}

function toggleMod(name) {
  state[name] = !state[name];
  syncModsUI();
}

function handleSuper(k) {
  if (k !== 't') return;
  const w = ensureWindow('terminal');
  setActiveTarget('terminal');
  scrollToCol(0);
  if (w) flashWin(w.el);
}

function pressChar(ch) {
  if (!ch) return;
  if (/^[a-z]$/i.test(ch) && (state.ctrl || state.alt || state.super)) {
    const k = ch.toLowerCase();
    const ctrl = state.ctrl;
    const alt = state.alt;
    const sup = state.super;
    state.ctrl = false;
    state.alt = false;
    state.super = false;
    if (state.shift === 1) state.shift = 0;
    syncModsUI();
    if (sup && !ctrl && !alt) { handleSuper(k); return; }
    if (ctrl) {
      const code = String.fromCharCode(k.charCodeAt(0) - 96);
      inputData(alt ? '\x1b' + code : code);
      return;
    }
    if (alt) { inputData('\x1b' + k); return; }
    return;
  }
  if (state.page === 'abc' && /^[a-z]$/.test(ch) && state.shift > 0) {
    ch = ch.toUpperCase();
    if (state.shift === 1) {
      state.shift = 0;
      syncModsUI();
    }
  }
  inputData(ch);
}

function activateKey(el) {
  const act = el.dataset.act || 'char';
  const v = el.dataset.v || '';
  if (act === 'char') pressChar(v);
  else if (act === 'space') pressChar(' ');
  else if (act === 'back') inputData('\x7f');
  else if (act === 'enter') inputData('\r');
  else if (act === 'shift') cycleShift();
  else if (act === 'ctrl') toggleMod('ctrl');
  else if (act === 'alt') toggleMod('alt');
  else if (act === 'super') toggleMod('super');
  else if (act === 'esc') {
    if (launchOpen) closeLauncher();
    else inputData('\x1b');
  } else if (act === 'tab') inputData('\t');
  else if (act === 'left') inputData('\x1b[D');
  else if (act === 'right') inputData('\x1b[C');
  else if (act === 'up') inputData('\x1b[A');
  else if (act === 'down') inputData('\x1b[B');
  else if (act === 'page') setPage(v);
}

let lastPointerTs = 0;
function onKeySurfacePointerDown(ev) {
  const keyEl = ev.target instanceof Element ? ev.target.closest('.kb__key') : null;
  if (!keyEl) return;
  ev.preventDefault();
  lastPointerTs = performance.now();
  pressVisual(keyEl);
  activateKey(keyEl);
  haptic();
}

function onKeySurfaceClick(ev) {
  if (performance.now() - lastPointerTs < 600) return;
  const keyEl = ev.target instanceof Element ? ev.target.closest('.kb__key') : null;
  if (keyEl) activateKey(keyEl);
}

for (const surface of [kb, touchbar]) {
  surface.addEventListener('pointerdown', onKeySurfacePointerDown, { passive: false });
  surface.addEventListener('click', onKeySurfaceClick);
}

function flashKeyByAct(act) {
  const el = document.querySelector('.kb__key[data-act="' + act + '"]');
  if (el) pressVisual(el);
}
function flashPhysical(ch) {
  const low = ch.toLowerCase();
  const el = kb.querySelector('.kb__key[data-key="' + low.replace(/["\\]/g, '\\$&') + '"]');
  if (el) pressVisual(el);
}

window.addEventListener('keydown', (ev) => {
  if (ev.metaKey) return;
  const t = ev.target;
  if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
  if (typeof ev.isComposing === 'boolean' && ev.isComposing) return;
  if (launchOpen && ev.key !== 'Escape') closeLauncher();
  if (ev.ctrlKey && ev.altKey && ev.key.length === 1) {
    ev.preventDefault();
    const k = ev.key.toLowerCase();
    if (/^[a-z]$/.test(k)) inputData('\x1b' + String.fromCharCode(k.charCodeAt(0) - 96));
    return;
  }
  if (ev.ctrlKey && ev.key.length === 1) {
    ev.preventDefault();
    const k = ev.key.toLowerCase();
    if (/^[a-z]$/.test(k)) inputData(String.fromCharCode(k.charCodeAt(0) - 96));
    return;
  }
  if (ev.altKey && ev.key.length === 1) {
    ev.preventDefault();
    inputData('\x1b' + ev.key);
    return;
  }
  if (ev.key === 'Backspace') {
    ev.preventDefault(); flashKeyByAct('back'); inputData('\x7f');
  } else if (ev.key === 'Enter') {
    ev.preventDefault(); flashKeyByAct('enter'); inputData('\r');
  } else if (ev.key === 'Tab') {
    ev.preventDefault(); flashKeyByAct('tab'); inputData('\t');
  } else if (ev.key === 'Escape') {
    ev.preventDefault(); flashKeyByAct('esc');
    if (launchOpen) closeLauncher(); else inputData('\x1b');
  } else if (ev.key === 'ArrowLeft') {
    ev.preventDefault(); flashKeyByAct('left'); inputData('\x1b[D');
  } else if (ev.key === 'ArrowRight') {
    ev.preventDefault(); flashKeyByAct('right'); inputData('\x1b[C');
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault(); flashKeyByAct('up'); inputData('\x1b[A');
  } else if (ev.key === 'ArrowDown') {
    ev.preventDefault(); flashKeyByAct('down'); inputData('\x1b[B');
  } else if (ev.key === 'Home') {
    ev.preventDefault(); inputData('\x1b[H');
  } else if (ev.key === 'End') {
    ev.preventDefault(); inputData('\x1b[F');
  } else if (ev.key === 'Shift') {
    cycleShift();
  } else if (ev.key.length === 1) {
    ev.preventDefault(); flashPhysical(ev.key); pressChar(ev.key);
  }
});

/* ---------------- niri scrollable tiling band ---------------- */
const niriCols = () => cols.map((c) => c.el);

function niriStep() {
  const list = niriCols();
  if (!list.length) return 0;
  const c = getComputedStyle(niriEl);
  const gap = parseFloat(c.columnGap || c.gap);
  const colW = list[0].getBoundingClientRect().width;
  return colW + (Number.isFinite(gap) ? gap : 16);
}

function setActiveCol(idx) {
  const list = niriCols();
  if (!list.length) return;
  idx = Math.max(0, Math.min(list.length - 1, idx));
  activeCol = idx;
  list.forEach((col, i) => {
    col.classList.toggle('is-active', i === idx);
    if (i === idx) col.setAttribute('aria-current', 'true');
    else col.removeAttribute('aria-current');
  });
  niriEl.dataset.active = String(idx);
  niriEl.dataset.activeCol = cols[idx].col || '';
  const def = cols[idx];
  if (def) {
    ensureWindow(def.apps[0]);
    if (!def.apps.includes(activeTarget)) setActiveTarget(def.apps[0]);
  }
}

let niriSyncRaf = 0;
let niriScrollGoal = null;
let niriScrollIdle = 0;
let wheelAcc = 0;
let wheelTimer = 0;
let wheelUntil = 0;

function syncActiveFromScroll() {
  const step = niriStep();
  if (!(step > 0)) return;
  setActiveCol(Math.round(niriEl.scrollLeft / step));
}

function scrollToCol(idx, instant) {
  const list = niriCols();
  if (!list.length) return;
  idx = Math.max(0, Math.min(list.length - 1, idx));
  const left = idx * niriStep();
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  niriScrollGoal = idx;
  setActiveCol(idx);
  clearTimeout(niriScrollIdle);
  niriScrollIdle = setTimeout(() => {
    niriScrollGoal = null;
    syncActiveFromScroll();
  }, 320);
  if (instant || reduced) niriEl.scrollLeft = left;
  else niriEl.scrollTo({ left, behavior: 'smooth' });
}

niriEl.addEventListener('scroll', () => {
  if (niriScrollGoal !== null) {
    clearTimeout(niriScrollIdle);
    niriScrollIdle = setTimeout(() => {
      niriScrollGoal = null;
      syncActiveFromScroll();
    }, 140);
    return;
  }
  if (niriSyncRaf) return;
  niriSyncRaf = requestAnimationFrame(() => {
    niriSyncRaf = 0;
    syncActiveFromScroll();
  });
}, { passive: true });

niriEl.addEventListener('scrollend', () => {
  niriScrollGoal = null;
  clearTimeout(niriScrollIdle);
  syncActiveFromScroll();
});

niriEl.addEventListener('wheel', (ev) => {
  if (ev.ctrlKey) return;
  let dx = ev.deltaX;
  let dy = ev.deltaY;
  if (ev.shiftKey && dx === 0) { dx = dy; dy = 0; }
  if (dx === 0 || Math.abs(dx) <= Math.abs(dy)) return;
  ev.preventDefault();
  if (performance.now() < wheelUntil) return;
  wheelAcc += dx;
  clearTimeout(wheelTimer);
  wheelTimer = setTimeout(() => {
    const acc = wheelAcc;
    wheelAcc = 0;
    if (Math.abs(acc) < 24) return;
    scrollToCol(activeCol + (acc > 0 ? 1 : -1));
    wheelUntil = performance.now() + 240;
  }, 70);
}, { passive: false });

let niriTap = null;
niriEl.addEventListener('pointerdown', (ev) => {
  if (ev.pointerType === 'mouse' && ev.button !== 0) { niriTap = null; return; }
  const col = ev.target instanceof Element ? ev.target.closest('.niri__col') : null;
  const idx = col ? niriCols().indexOf(col) : -1;
  niriTap = col ? { id: ev.pointerId, x: ev.clientX, y: ev.clientY, idx } : null;
}, { passive: true });
niriEl.addEventListener('pointercancel', () => { niriTap = null; }, { passive: true });
niriEl.addEventListener('click', (ev) => {
  if (!niriTap) return;
  const t = niriTap;
  niriTap = null;
  if (Math.abs(ev.clientX - t.x) > 6 || Math.abs(ev.clientY - t.y) > 6) return;
  if (t.idx < 0 || t.idx === activeCol) return;
  scrollToCol(t.idx);
});

/* ---------------- app launcher ---------------- */
let launchApps = [];
let launchOpen = false;
let choosing = false;

function buildLauncher() {
  launchApps = APPS.map((app, i) => {
    const btn = h('button.touchbar__app', {
      type: 'button',
      dataset: { key: app.key, label: app.label || app.key },
      attrs: { role: 'option', tabindex: '-1', 'aria-label': app.label || app.key },
    });
    btn.style.setProperty('--i', String(i));
    const svg = icon(app.icon);
    if (svg) btn.append(svg);
    else btn.textContent = app.abbr || app.key.slice(0, 3).toUpperCase();
    btn.addEventListener('pointerenter', () => {
      if (launchOpen && !choosing) paintFocus(app.key);
    });
    launchRail.append(btn);
    return btn;
  });
}

function paintFocus(focusKey) {
  for (const b of launchApps) {
    b.dataset.focus = b.dataset.key === focusKey ? 'true' : 'false';
    delete b.dataset.blast;
    delete b.dataset.scatter;
  }
}

function sweep() {
  const stale = launchZone.querySelector('.touchbar__sweep');
  if (stale) stale.remove();
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  launchEl.dataset.motion = reduced ? 'off' : 'full';
  if (reduced || launchApps.length < 4) return;
  const bar = document.createElement('i');
  bar.className = 'touchbar__sweep';
  bar.setAttribute('aria-hidden', 'true');
  bar.style.setProperty('--sweep-w', Math.max(60, launchZone.clientWidth) + 'px');
  bar.addEventListener('animationend', () => bar.remove());
  launchZone.appendChild(bar);
}

function setExpanded(open) {
  brandBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function openLauncher(focusKey) {
  choosing = false;
  launchOpen = true;
  launchEl.dataset.mode = 'dock';
  launchEl.dataset.tier = 'some';
  touchbar.dataset.mode = 'dock';
  setExpanded(true);
  paintFocus(focusKey || '');
  sweep();
}

function closeLauncher() {
  if (!launchOpen) return;
  launchOpen = false;
  choosing = false;
  launchEl.dataset.mode = 'idle';
  touchbar.dataset.mode = 'idle';
  setExpanded(false);
  for (const b of launchApps) {
    b.dataset.focus = 'false';
    delete b.dataset.blast;
    delete b.dataset.scatter;
  }
  const sw = launchZone.querySelector('.touchbar__sweep');
  if (sw) sw.remove();
}

function toggleLauncher() {
  if (launchOpen) closeLauncher();
  else openLauncher('');
  haptic();
}

function flashWin(winEl) {
  if (!winEl) return;
  winEl.classList.remove('is-flash');
  void winEl.offsetWidth;
  winEl.classList.add('is-flash');
  setTimeout(() => winEl.classList.remove('is-flash'), 600);
}

function launchApp(btn) {
  const key = btn.dataset.key;
  const w = ensureWindow(key);
  setActiveTarget(key);
  const colIdx = cols.findIndex((c) => c.apps.includes(key));
  if (colIdx >= 0) scrollToCol(colIdx);
  if (w) flashWin(w.el);
  haptic();
}

function chooseApp(btn) {
  if (!launchOpen || choosing) return;
  const idx = launchApps.indexOf(btn);
  if (idx < 0) return;
  choosing = true;
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const finish = () => { closeLauncher(); launchApp(btn); };
  if (reduced) { finish(); return; }
  btn.dataset.blast = 'true';
  for (const [k, b] of launchApps.entries()) {
    if (k !== idx) b.dataset.scatter = 'true';
    b.dataset.focus = 'false';
  }
  setTimeout(finish, 190);
}

function bindLauncherEvents() {
  brandBtn.addEventListener('click', () => toggleLauncher());
  launchRail.addEventListener('click', (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest('.touchbar__app') : null;
    if (btn) chooseApp(btn);
  });
  document.addEventListener('pointerdown', (ev) => {
    if (!launchOpen) return;
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t.closest('.touchbar__launch, .touchbar__brand')) return;
    closeLauncher();
  }, true);
}

/* ---------------- clock ---------------- */
function tickClock() {
  const d = new Date();
  const p2 = (n) => String(n).padStart(2, '0');
  const hm = p2(d.getHours()) + ':' + p2(d.getMinutes());
  clockEl.replaceChildren(...hm.split('').map((ch) => {
    const s = document.createElement('span');
    s.className = ch === ':' ? 'statusbar__clock-c' : 'statusbar__clock-d';
    s.textContent = ch;
    return s;
  }));
  clockEl.setAttribute('aria-label', hm);
}

/* ---------------- boot ---------------- */
async function main() {
  tickClock();
  setInterval(tickClock, 1000);
  renderKeyboard();

  const radioAudio = createRadioAudio();
  const radioMount = $('#statusbarRadio');
  if (radioMount) {
    radioMount.append(radioAudio.element);
    radioAudio.useVolumePanel();
  }

  const [desktopMod, me] = await Promise.all([
    import('./desktop.js').catch((err) => {
      console.error('[mobile] desktop registry load failed', err);
      return null;
    }),
    api.me().catch(() => null),
    api.renewCsrf().catch(() => null),
  ]);
  session = { username: (me && me.username) || '本机', admin: me ? Boolean(me.admin) : true };
  const loadedApps = desktopMod && Array.isArray(desktopMod.APPS) ? desktopMod.APPS : [];
  APPS = loadedApps.filter((app) => MOBILE_APP_KEYS.includes(app.key));

  buildDesktop();
  buildLauncher();
  bindLauncherEvents();
  setActiveCol(0);

  conn.onState((_state, notice) => {
    if (notice === 'session-revoked') location.reload();
  });
  conn.on('wifi-link', (l) => { wifiLink = l; renderNet(); });
  conn.on('wifi-guard', () => {});
  conn.on('metrics', (m) => applyMetrics(m));
  renderNet();
  renderSysmon();
  renderBattery();
  pullNet();
  conn.connect();
  setInterval(refreshFitBadges, 400);
}

main().catch((err) => console.error('[mobile]', err));
