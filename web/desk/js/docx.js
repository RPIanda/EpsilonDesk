/* ============================================================================
   edesk v2 · docx.js — 后端 docx 块结构 JSON → 真 DOM（批廿二⑥，用户批复「做」）
   铁律与 md.js 同款：一切文本走 textContent，零 innerHTML；后端只回蒸馏结构、
   原始字节不出盘（取回红线），这里连二进制都见不到。
   块合同（files_fs.read_docx）：
     {t:'h', l:1-6, r:[runs]} | {t:'p', r:[runs]} | {t:'ul', items:[[runs]…]}
     | {t:'table', rows:[[[runs]…cell]…row]}
   run：{s:'文本', b?, i?, k?, a?:'url'} | {img:1}
   样式全部借 .editor__md 的后代选择器（与 md 渲染共用一套版式）。
   ========================================================================== */

import { h } from './dom.js';

const SAFE_HREF = /^(https?:|mailto:)/i;    // 后端已过滤，前端双保险

function runNodes(runs) {
  const out = [];
  for (const r of runs || []) {
    if (!r || typeof r !== 'object') continue;
    if (r.img) {
      out.push(h('span.md-img', {}, '◇ 图片（docx 预览不内嵌）'));
      continue;
    }
    let node = null;
    if (typeof r.s === 'string' && r.s) {
      const parts = r.s.split('\n');
      const frag = [];
      parts.forEach((piece, i) => {
        if (i) frag.push(h('br'));
        if (piece) frag.push(document.createTextNode(piece));
      });
      if (!frag.length) continue;
      node = frag.length === 1 ? frag[0] : h('span', {}, ...frag);
    } else continue;
    if (r.b) node = h('strong', {}, node);
    if (r.i) node = h('em', {}, node);
    if (r.k) node = h('del', {}, node);
    if (typeof r.a === 'string' && SAFE_HREF.test(r.a)) {
      node = h('a', { attrs: { href: r.a, target: '_blank', rel: 'noopener noreferrer' } }, node);
    }
    out.push(node);
  }
  return out;
}

function blockNode(b) {
  if (!b || typeof b !== 'object') return null;
  switch (b.t) {
    case 'h': {
      const lvl = Math.min(6, Math.max(1, Number(b.l) || 1));
      return h(`h${lvl}`, {}, ...runNodes(b.r));
    }
    case 'p': return h('p', {}, ...runNodes(b.r));
    case 'ul':
      return h('ul', {}, ...(b.items || []).map((item) => h('li', {}, ...runNodes(item))));
    case 'table':
      return h('table', {}, ...(b.rows || []).map((row) => h('tr', {},
        ...(row || []).map((cell) => h('td', {}, ...runNodes(cell))))));
    default: return null;                          // 未知块：诚实丢弃，不编内容
  }
}

/** blocks JSON → 块级节点数组（可直接 replaceChildren 进 .editor__md）。 */
export function renderDocx(blocks) {
  if (!Array.isArray(blocks)) return [];
  const nodes = [];
  for (const b of blocks) {
    const el = blockNode(b);
    if (el) nodes.push(el);
  }
  return nodes;
}
