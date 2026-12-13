/* ============================================================================
   edesk v2 · menu.js — W-8 浮层菜单的唯一实现（批十六，2026-09-27）。

   规范真值：docs/standards/window-css.md §W-8。外观（玻璃浮层、反色行走位、
   danger 双描边、hint 右对齐）全部在 components.css 的 .menu 家族里，
   这里只造 DOM 与行为——JS 唯一的内联豁免是 left/top（点击点坐标 = 数据，
   W-1.3 第 4 条）。

   行为合同（W-8「行为」行）：
   - 点外 / Esc / 视口 resize / 任一容器 scroll 即关；
   - ↑↓（含 Home/End）行走、Enter/Space 执行、Tab 不逃出菜单；
   - role=menu + role=menuitem，关闭后焦点还给唤起者；
   - 视口边缘翻转防裁切。
   同一时刻只有一个菜单：再次 openMenu 会先关掉上一个。
   红线：只 textContent/h()，零 innerHTML；条目文本由调用方给死字符串。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { icon } from './icons.js';

const PAD = 8;            // 贴边留白（px）：菜单永不压着视口边缘
let current = null;       // { el, cleanup, restore }

function closeCurrent() {
  if (!current) return;
  const { el, cleanup, restore } = current;
  current = null;
  cleanup();
  el.remove();
  if (restore && typeof restore.focus === 'function') {
    try { restore.focus({ preventScroll: true }); } catch { restore.focus(); }
  }
}

/**
 * @param {{x:number, y:number, label?:string, items:Array<object>, opener?:Element}} opts
 *   items: { label, glyph?, icon?, hint?, kind?:'danger', disabled?:boolean, run?() }
 *   {sep:true} 渲染一条 .menu__sep。
 * @returns {boolean} 是否成功打开（全项禁用/空表则不开）
 */
export function openMenu({ x, y, label, items = [], opener = null } = {}) {
  closeCurrent();
  const rows = items.filter((it) => it && (it.sep || it.label));
  if (!rows.some((it) => !it.sep && !it.disabled)) return false;

  let sel = -1;
  const buttons = [];
  const menu = h('div.menu', {
    attrs: { role: 'menu', 'aria-label': label || '操作菜单' },
  });

  rows.forEach((it) => {
    if (it.sep) { menu.appendChild(h('hr.menu__sep', { attrs: { 'aria-hidden': 'true' } })); return; }
    const glyphNode = it.icon ? icon(it.icon) : null;
    const btn = h('button.menu__item', {
      type: 'button',
      class: it.kind === 'danger' ? 'menu__item--danger' : null,
      attrs: { role: 'menuitem', 'aria-disabled': it.disabled ? 'true' : 'false' },
      disabled: Boolean(it.disabled),
      onclick: () => { closeCurrent(); if (it.run) it.run(); },
      onpointerenter: () => { if (!it.disabled) select(buttons.indexOf(btn)); },
    },
      (glyphNode || it.glyph) ? h('span.menu__glyph', {}, glyphNode || it.glyph) : null,
      h('span.menu__label', {}, it.label),
      it.hint ? h('span.menu__hint', {}, it.hint) : null,
    );
    buttons.push(btn);
    menu.appendChild(btn);
  });

  function firstEnabled() {
    const i = buttons.findIndex((b) => !b.disabled);
    return i;
  }
  function lastEnabled() {
    for (let i = buttons.length - 1; i >= 0; i -= 1) if (!buttons[i].disabled) return i;
    return -1;
  }

  function select(i) {
    for (const b of buttons) delete b.dataset.active;
    sel = i;
    if (buttons[i]) {
      buttons[i].dataset.active = 'true';
      buttons[i].focus({ preventScroll: true });
    }
  }

  function walk(delta) {
    if (!buttons.length) return;
    let next = sel;
    for (let step = 0; step < buttons.length; step += 1) {
      next = (next + delta + buttons.length) % buttons.length;
      if (!buttons[next].disabled) break;
    }
    select(next);
    buttons[next]?.scrollIntoView({ block: 'nearest' });
  }

  document.body.appendChild(menu);
  /* 定位：先入 DOM 才有尺寸可量；越界即翻转（右→左、下→上），再夹进视口。 */
  const rect = menu.getBoundingClientRect();
  const vw = window.innerWidth; const vh = window.innerHeight;
  let left = x; let top = y;
  if (left + rect.width > vw - PAD) left = Math.max(PAD, x - rect.width);
  if (top + rect.height > vh - PAD) top = Math.max(PAD, y - rect.height);
  menu.style.left = `${Math.min(Math.max(PAD, left), Math.max(PAD, vw - rect.width - PAD))}px`;
  menu.style.top = `${Math.min(Math.max(PAD, top), Math.max(PAD, vh - rect.height - PAD))}px`;

  const onPointerDown = (ev) => { if (!menu.contains(ev.target)) closeCurrent(); };
  const onKeyDown = (ev) => {
    if (ev.key === 'Escape') { ev.preventDefault(); closeCurrent(); }
    else if (ev.key === 'ArrowDown') { ev.preventDefault(); walk(1); }
    else if (ev.key === 'ArrowUp') { ev.preventDefault(); walk(-1); }
    else if (ev.key === 'Home') { ev.preventDefault(); select(firstEnabled()); }
    else if (ev.key === 'End') { ev.preventDefault(); select(lastEnabled()); }
    else if (ev.key === 'Tab') { ev.preventDefault(); walk(ev.shiftKey ? -1 : 1); }
    else if (ev.key === 'Enter' || ev.key === ' ') {
      if (sel < 0) { ev.preventDefault(); walk(1); return; }
      ev.preventDefault();
      buttons[sel].click();
    }
  };
  const onDismiss = () => closeCurrent();
  document.addEventListener('pointerdown', onPointerDown, true);
  document.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('resize', onDismiss);
  window.addEventListener('scroll', onDismiss, true);   // capture：容器内滚动也收

  current = {
    el: menu,
    restore: opener || document.activeElement,
    cleanup: () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('resize', onDismiss);
      window.removeEventListener('scroll', onDismiss, true);
    },
  };
  select(firstEnabled());            // 首项就位：键盘用户睁开眼就有反色行
  return true;
}

export function closeMenu() { closeCurrent(); }

export function isMenuOpen() { return current !== null; }
