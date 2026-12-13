/* ============================================================================
   edesk v2 · appearance.js — 设置 App「主题」分区（批二十②，
   2026-09-30 用户裁决：启动器精简——眩光遮罩、字色主题从 ⌘K 罗列撤出，
   并入设置）。批 XZG（2026-10-24）升格为「主题」：第一屏是**界面形态**两张
   并列预览卡（Windows 传统 / Ubuntu 传统，点卡即整壳换骨，一级直达），
   形制照定稿预览帧。状态真值住在 desktop.js 壳层
   （localStorage edesk.dim / edesk.theme 两把豁免钥匙 + IndexedDB
   desktop.layout.v1 档位），本模块只是它的读写面板：经 ctx.desktop 取档/切档，
   切完即回读渲染，绝不自存一份假状态。
   红线：零 innerHTML、零内联样式（外观全在 components.css 登记）。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';

export function createAppearance(main, ctx) {
  const desk = ctx.desktop;

  /* ---- 眩光遮罩（批廿一①，用户裁决「只有四档！！」）：关/20/28/35 下拉 ------ */
  const dimSelect = h('select.select.appearance__dim', {
    attrs: { 'aria-label': '眩光遮罩档位' },
    onchange: () => { desk.setDim(Number(dimSelect.value)); render(); },
  },
    ...desk.dimPcts.map((p) => h('option', { attrs: { value: String(p) } },
      p === 0 ? '遮罩关' : `压暗 ${p}%`)));
  const dimNote = h('p.appearance__note.muted');

  /* ---- 字色主题：深蓝 / 深紫 两套（只换字色 token，背景保持 Tokyo Night 夜色） ---- */
  const themeOpts = h('div.appearance__opts', { attrs: { role: 'group', 'aria-label': '字色主题' } });
  const themeNote = h('p.appearance__note.muted');
  const themeButtons = desk.themes.map(([key, label]) => {
    const btn = h('button.btn.btn--sm.appearance__opt', { type: 'button' },
      h('span', {}, label));
    btn.addEventListener('click', () => { desk.setTheme(key); render(); });
    themeOpts.appendChild(btn);
    return btn;
  });

  /* ---- 界面形态（批 XZG，形制照定稿预览帧）----------------------------------
     两张并列预览卡：卡里一张 CSS 画的微缩桌面示意（一眼看出栏在哪一侧）、
     卡下一行 kicker 小签 + 名称 +「当前」徽章 + 一句说明。点卡即整壳换骨，
     一级直达、不埋二级菜单。真值住在 desktop.js（html[data-desk-layout] +
     IndexedDB 档位），本卡只读回显，绝不自存一份假状态。
     批 F7（2026-11-15 用户口径「撤掉 Dock 栏、顶栏及一切常驻组件」）：
     desktop.js 的 LAYOUTS 收到只剩 band 一套，「点卡换骨」没有可换的了——
     整组随登记表一起退场，不留一张只有一个选项的假选择器。
     判据读 desk.layouts.length 本身（它就是那张表），表里恢复多项即自动回来。 */
  const hasForms = desk.layouts.length > 1;
  const cards = h('div.theme-cards', { attrs: { role: 'group', 'aria-label': '界面形态' } });
  const cardByForm = new Map();
  for (const l of desk.layouts) {
    const card = h('button.theme-card', {
      type: 'button', dataset: { form: l.key },
      onclick: () => { desk.setLayout(l.key); render(); },
    },
      h('div.theme-card__art', { attrs: { 'aria-hidden': 'true' } },
        h('i.theme-card__win'), h('i.theme-card__bar'), h('i.theme-card__dock')),
      h('p.theme-card__kicker', {}, l.kicker),
      h('div.theme-card__head',
        h('h4.theme-card__name', {}, l.label),
        h('span.theme-card__badge', {}, '当前')),
      h('p.theme-card__desc', {}, l.desc));
    cardByForm.set(l.key, card);
    cards.appendChild(card);
  }
  const formsNote = h('p.appearance__note.muted');

  function render() {
    const pct = desk.dimPct();
    dimSelect.value = String(pct);
    dimNote.textContent = pct === 0
      ? '当前：遮罩关——壁纸原亮度。'
      : `当前：压暗 ${pct}%——纯黑半透纱压在壁纸上、窗口下，护眼用。`;
    const now = desk.theme();
    themeButtons.forEach((btn, i) => btn.setAttribute('aria-pressed', String(desk.themes[i][0] === now)));
    const label = desk.themes.find(([k]) => k === now)?.[1] || '—';
    themeNote.textContent = `当前：${label}——只换字色一族，Tokyo Night 夜色背景与窗壳骨架原样保留，壁纸取色跟着换季。`;
    const form = desk.layout();
    if (!hasForms) return;      // 整组未挂载：卡与说明都是游离节点，不必回显
    for (const [key, card] of cardByForm) {
      card.dataset.current = String(key === form);
      card.setAttribute('aria-pressed', String(key === form));
    }
    const f = desk.layouts.find((l) => l.key === form);
    formsNote.textContent = f
      ? `当前：${f.label}——点卡即整壳换骨：任务栏/面板栏与 Dock 重排，窗口、最大化矩形、桌面图标按新工作区重锚，档位落 IndexedDB，刷新仍在。`
      : '当前：形态未知。';
  }

  main.replaceChildren(h('div.appearance', {},
    hasForms && h('section.appearance__group.appearance__group--forms', {},
      h('h3.appearance__title', {}, '界面形态'), cards, formsNote),
    h('section.appearance__group', {},
      h('h3.appearance__title', {}, '眩光遮罩'), dimSelect, dimNote),
    h('section.appearance__group', {},
      h('h3.appearance__title', {}, '字色主题'), themeOpts, themeNote),
  ));
  render();

  return {
    activate() { render(); },
    deactivate() {},
    destroy() {},
  };
}
