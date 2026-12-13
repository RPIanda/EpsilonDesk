/* ============================================================================
   edesk v2 · launcher.js — ⌘K / Ctrl+K 启动器（桌面壳 P1，设计文档 §5）。

   覆盖层 = 输入框 + 过滤列表。条目由 getItems() 现取（应用四项 + 动作：
   重新登录/退出登录/重载页面——动作可用性随会话状态变，不做静态表）。
   过滤是子序列匹配（label + keywords，大小写不敏感）；↑↓ 选择、Enter 执行、
   Esc 关闭、点遮罩关闭。全局快捷键绑定在 desktop.js（这里只管面板自身）。
   红线：只 textContent/classList/dataset，零 innerHTML。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { icon } from './icons.js';

function fuzzy(needle, hay) {
  const q = needle.toLowerCase();
  const s = hay.toLowerCase();
  let i = 0;
  for (const ch of s) {
    if (ch === q[i]) i += 1;
    if (i === q.length) return true;
  }
  return i === q.length;
}

export function createLauncher({ getItems }) {
  const input = h('input.launcher__input', {
    attrs: {
      type: 'text',
      placeholder: '搜索应用与动作…',
      'aria-label': '启动器搜索',
      autocomplete: 'off',
    },
  });
  const listEl = h('ul.launcher__list', { attrs: { role: 'listbox', 'aria-label': '候选项' } });
  const backdrop = h('div.launcher-backdrop[hidden]', {},
    h('div.launcher', { attrs: { role: 'dialog', 'aria-modal': 'true', 'aria-label': '启动器' } },
      h('div.launcher__box', {}, input, listEl)),
  );

  let rows = [];
  let sel = 0;

  function refresh() {
    const q = input.value.trim();
    rows = getItems().filter((it) => !q || fuzzy(q, `${it.label} ${it.keywords || ''}`));
    sel = clampSel(sel);
    listEl.replaceChildren(
      ...rows.map((it, i) => h('li.launcher__row', {
        dataset: { active: String(i === sel) },
        attrs: { role: 'option', 'aria-selected': String(i === sel) },
        onclick: () => run(i),
        onpointerenter: () => { sel = i; repaint(); },
      },
        h('span.launcher__glyph', {}, icon(it.glyph) || it.glyph || '▸'),
        h('span.launcher__label', {}, it.label),
        it.hint ? h('span.launcher__hint', {}, it.hint) : null,
      )),
    );
    if (!rows.length) {
      listEl.appendChild(h('li.launcher__empty', {}, '没有匹配的项'));
    }
  }

  function clampSel(i) {
    return rows.length ? Math.max(0, Math.min(i, rows.length - 1)) : 0;
  }

  function repaint() {
    [...listEl.children].forEach((li, i) => {
      if (li.classList.contains('launcher__empty')) return;
      li.dataset.active = String(i === sel);
      li.setAttribute('aria-selected', String(i === sel));
    });
  }

  function run(i) {
    const it = rows[i];
    close();
    if (it && typeof it.run === 'function') it.run();
  }

  function move(delta) {
    sel = clampSel(sel + delta);
    repaint();
    listEl.children[sel]?.scrollIntoView({ block: 'nearest' });
  }

  input.addEventListener('input', () => { sel = 0; refresh(); });
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowDown') { ev.preventDefault(); move(1); }
    else if (ev.key === 'ArrowUp') { ev.preventDefault(); move(-1); }
    else if (ev.key === 'Enter') { ev.preventDefault(); if (rows.length) run(sel); }
    else if (ev.key === 'Escape') { ev.preventDefault(); close(); }
  });
  backdrop.addEventListener('pointerdown', (ev) => { if (ev.target === backdrop) close(); });

  function open() {
    if (!backdrop.hidden) return;
    backdrop.hidden = false;
    input.value = '';
    sel = 0;
    refresh();
    input.focus();
    document.dispatchEvent(new CustomEvent('launcher:open'));
  }

  function close() {
    if (backdrop.hidden) return;
    backdrop.hidden = true;
    document.dispatchEvent(new CustomEvent('launcher:close'));
  }

  return {
    element: backdrop,
    open, close,
    toggle() { backdrop.hidden ? open() : close(); },
    isOpen: () => !backdrop.hidden,
  };
}
