/* ============================================================================
   edesk v2 · md.js — 零依赖 Markdown → DOM 渲染器（批廿二④，用户点名
   2026-10-01：「查看 MD 文件时给我看的是源码，并没有渲染过」）。

   铁律同 dom.js：一切文本走 textContent，零 innerHTML——渲染产物是真空 DOM
   节点，恶意文件里的 <script>/onerror 在这里只是普通文本。链接协议白名单
   http/https/mailto/#/绝对路径，javascript: 等一律降格为纯文本；图片只允许
   http(s) 外链真渲染，本地路径如实显示占位（/fs/raw 已因安全裁决永久拆除，
   预览绝不给它开后门）。

   支持面（够笔记/README/CHANGELOG 用，不做完整 CommonMark）：
     ATX 标题 #–######、围栏代码块 ```/~~~（可带语言）、引用块 >（可嵌套）、
     无序 - + * / 有序 1. 列表（按缩进嵌套，两空格一档）、表格（对齐行
     |---|，转义 \| 支持）、分隔线 --- *** ~~~、段落；
     行内：`码`、**粗**、*斜*、_斜_、~~删~~、[文](链)、![图](src)。
   列表条目里的续行折进同一条目；条目内再开代码块/表格暂不支持（如实留源码）。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';

const SAFE_HREF = /^(https?:|mailto:|#|\/)/i;

/* ---- 行内 ------------------------------------------------------------------ */

/* 行内解析。纪律：每次 inlineNodes 自造一个带 g 的新正则实例——嵌套调用
   （粗体内容再行内解析）若共享同一个 lastIndex，外层会被重置回起点死循环
   （2026-10-01 机验踩实：'**草稿**' 直接冻死主线程）。 */
const INLINE_SRC = '(`[^`]+`)|(!\\[[^\\]]*\\]\\([^)\\s]+\\))|(\\[[^\\]]+\\]\\([^)\\s]+\\))|(\\*\\*[^*]+\\*\\*)|(~~[^~]+~~)|(\\*[^*\\s][^*]*\\*)|((?<![\\w*_])_[^_\\s][^_]*_(?![\\w*]))';

function inlineNodes(text) {
  const re = new RegExp(INLINE_SRC, 'g');
  const out = [];
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const tok = m[0];
    if (tok.startsWith('`')) {
      out.push(h('code', {}, tok.slice(1, -1)));
    } else if (tok.startsWith('![')) {
      out.push(imageTok(tok));
    } else if (tok.startsWith('[')) {
      out.push(linkTok(tok));
    } else if (tok.startsWith('**')) {
      out.push(h('strong', {}, ...inlineNodes(tok.slice(2, -2))));
    } else if (tok.startsWith('~~')) {
      out.push(h('del', {}, ...inlineNodes(tok.slice(2, -2))));
    } else {
      out.push(h('em', {}, ...inlineNodes(tok.slice(1, -1))));
    }
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function hrefOf(tok) {               // '[文](url)' / '![图](url)' → { label, url }
  const bracket = tok.indexOf(']');
  const open = tok.indexOf('(', bracket);
  const label = tok.slice(tok.startsWith('!') ? 2 : 1, bracket);
  const url = tok.slice(open + 1, tok.lastIndexOf(')')).trim();
  return { label, url };
}

function linkTok(tok) {
  const { label, url } = hrefOf(tok);
  if (!SAFE_HREF.test(url)) return tok;          // 协议不过白名单：原样当文本
  return h('a', { attrs: { href: url, target: '_blank', rel: 'noopener noreferrer' } },
    ...inlineNodes(label));
}

function imageTok(tok) {
  const { label, url } = hrefOf(tok);
  if (/^https?:/i.test(url)) {
    return h('img', { attrs: { src: url, alt: label, loading: 'lazy' } });
  }
  // 本地图片没有内嵌通道（/fs/raw 永不复活，安全裁决）：如实占位，不演。
  return h('span.md-img', {}, `◇ 图片 ${label || url}（本地文件，预览不内嵌）`);
}

/* ---- 块级 ------------------------------------------------------------------ */

const isHR = (line) => /^ {0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$/.test(line);
const ITEM_RE = /^(\s*)(?:([-+*])|(\d+)[.)])\s+(.*)$/;
const BLOCK_START = /^ {0,3}(#{1,6}\s|>|```|~~~|[-+*]\s|\d+[.)]\s)/;

const isTableSep = (line) => Boolean(line) && line.includes('-') && /^[\s|:-]+$/.test(line.trim());

/** 第 i 行是否是一个「块/条目」的开头（段落续行的刹车片）。 */
function startsBlock(lines, i) {
  const line = lines[i];
  if (!line.trim() || BLOCK_START.test(line) || isHR(line)) return true;
  if (line.includes('|') && isTableSep(lines[i + 1])) return true;   // 表头行
  return false;
}

function renderBlocks(lines) {
  const blocks = [];
  let i = 0;
  const n = lines.length;
  while (i < n) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }

    const fence = line.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    if (fence) {
      const body = [];
      i += 1;
      while (i < n && !lines[i].startsWith(fence[1])) { body.push(lines[i]); i += 1; }
      i += 1;                                    // 吃掉闭合围栏（无闭合也如实收）
      const lang = fence[2].trim().split(/\s+/)[0];
      blocks.push(h('pre', lang ? { dataset: { lang } } : null, h('code', {}, body.join('\n'))));
      continue;
    }

    if (isHR(line)) { blocks.push(h('hr')); i += 1; continue; }

    const head = line.match(/^ {0,3}(#{1,6})\s+(.*)$/);
    if (head) {
      blocks.push(h(`h${head[1].length}`, {}, ...inlineNodes(head[2].replace(/\s+#+\s*$/, ''))));
      i += 1; continue;
    }

    if (/^ {0,3}>/.test(line)) {
      const inner = [];
      while (i < n && lines[i].trim()) {
        if (/^ {0,3}>/.test(lines[i])) inner.push(lines[i].replace(/^ {0,3}> ?/, ''));
        else if (inner.length && !BLOCK_START.test(lines[i])) inner.push(lines[i]);  // 懒续行
        else break;
        i += 1;
      }
      blocks.push(h('blockquote', {}, ...renderBlocks(inner)));
      continue;
    }

    if (ITEM_RE.test(line)) {
      const [el, next] = parseList(lines, i);
      blocks.push(el);
      i = next;
      continue;
    }

    if (line.includes('|') && isTableSep(lines[i + 1])) {
      const header = splitRow(line);
      i += 2;
      const rows = [];
      while (i < n && lines[i].trim() && lines[i].includes('|')) { rows.push(splitRow(lines[i])); i += 1; }
      blocks.push(h('table', {},
        h('thead', {}, h('tr', {}, ...header.map((c) => h('th', {}, ...inlineNodes(c))))),
        h('tbody', {}, ...rows.map((r) => h('tr', {},
          ...header.map((_, k) => h('td', {}, ...inlineNodes(r[k] ?? ''))))))));
      continue;
    }

    const para = [];
    while (i < n && !startsBlock(lines, i)) { para.push(lines[i]); i += 1; }
    blocks.push(h('p', {}, ...inlineNodes(para.join(' '))));
  }
  return blocks;
}

/** 从 start 起解析同层级列表，返回 [元素, 下一个未消费行号]。 */
function parseList(lines, start) {
  const m0 = lines[start].match(ITEM_RE);
  const base = m0[1].length;
  const bullet = m0[2] !== undefined;              // - + * 为无序，数字为有序
  const items = [];
  let i = start;
  const n = lines.length;
  while (i < n) {
    const m = lines[i].match(ITEM_RE);
    if (!m || m[1].length < base) break;
    if ((m[2] !== undefined) !== bullet) break;    // 标记换档 = 新列表（有序≠无序）
    if (m[1].length > base && items.length) {         // 更深缩进 = 上一条目的子列表
      const [child, next] = parseList(lines, i);
      items[items.length - 1].child = child;
      i = next;
      continue;
    }
    const item = { text: [m[4]] };
    items.push(item);
    i += 1;
    while (i < n && lines[i].trim() && !ITEM_RE.test(lines[i]) && !startsBlock(lines, i)) {
      item.text.push(lines[i].trim());                // 懒续行折进条目
      i += 1;
    }
  }
  const liNodes = items.map((it) => h('li', {},
    ...inlineNodes(it.text.join(' ')), ...(it.child ? [it.child] : [])));
  return [bullet ? h('ul', {}, ...liNodes) : h('ol', {}, ...liNodes), i];
}

function splitRow(line) {
  const s = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  const cells = [];
  let cur = '';
  for (let i = 0; i < s.length; i += 1) {
    if (s[i] === '\\' && s[i + 1] === '|') { cur += '|'; i += 1; continue; }
    if (s[i] === '|') { cells.push(cur); cur = ''; continue; }
    cur += s[i];
  }
  cells.push(cur);
  return cells.map((c) => c.trim());
}

/** 入口：Markdown 源文 → 块级 DOM 节点数组（调用方 replaceChildren 直装）。 */
export function renderMarkdown(src) {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n');
  return renderBlocks(lines);
}

/* ---- 反向序列化：编辑后的 DOM → Markdown 文本（批廿四，用户点名 WYSIWYG） ----
   contenteditable 让浏览器直接改 DOM，保存前需要把 DOM 树还原成 Markdown 纯文本。
   不追求 100% 保真——浏览器对 contenteditable 的 DOM 结构各行其是（Chrome 用
   <div> 换行、Firefox 用 <br>），只能覆盖 md.js 自己渲出的子集。
   覆盖：h1–6 / p / pre>code / blockquote / ul>li / ol>li / table / hr；
   行内：strong(b) / em(i) / del(s) / code / a / img。
   丢失兜底： unrecognized 元素退化为纯文本，绝不演假结构。 */

function escMd(text) {
  return text.replace(/([\\`*_~[\]#>])/g, '\\$1');
}

function serializeInline(node) {
  if (node.nodeType === 3) return node.textContent;
  if (node.nodeType !== 1) return '';
  const tag = node.tagName.toLowerCase();
  const inner = Array.from(node.childNodes).map(serializeInline).join('');
  if (tag === 'strong' || tag === 'b') return inner ? `**${inner}**` : '';
  if (tag === 'em' || tag === 'i') return inner ? `*${inner}*` : '';
  if (tag === 'del' || tag === 's' || tag === 'strike') return inner ? `~~${inner}~~` : '';
  if (tag === 'code') return inner ? `\`${inner}\`` : '';
  if (tag === 'a') {
    const href = node.getAttribute('href') || '';
    return href ? `[${inner}](${href})` : inner;
  }
  if (tag === 'img') {
    const src = node.getAttribute('src') || '';
    const alt = node.getAttribute('alt') || '';
    return src ? `![${alt}](${src})` : '';
  }
  if (tag === 'br') return '\n';
  return inner;
}

function serializeBlock(el, lines, indent) {
  const tag = el.tagName.toLowerCase();
  const pad = '  '.repeat(indent);

  if (/^h[1-6]$/.test(tag)) {
    const level = tag[1];
    const text = serializeInline(el).trim();
    if (text) lines.push(`${pad}${'#'.repeat(Number(level))} ${text}`);
    return;
  }

  if (tag === 'p') {
    const text = serializeInline(el).trim();
    if (text) lines.push(`${pad}${text}`);
    return;
  }

  if (tag === 'pre') {
    const code = el.querySelector('code');
    const lang = el.dataset.lang || (code && code.dataset?.lang) || '';
    const text = code ? code.textContent : el.textContent;
    lines.push(`${pad}\`\`\`${lang}`);
    for (const ln of text.split('\n')) lines.push(`${pad}${ln}`);
    lines.push(`${pad}\`\`\``);
    return;
  }

  if (tag === 'blockquote') {
    const inner = [];
    for (const child of el.children) serializeBlock(child, inner, 0);
    for (const ln of inner) lines.push(ln ? `${pad}> ${ln}` : `${pad}>`);
    return;
  }

  if (tag === 'ul' || tag === 'ol') {
    let i = 1;
    for (const li of el.children) {
      if (li.tagName.toLowerCase() !== 'li') continue;
      const parts = [];
      const childBlocks = [];
      for (const child of li.childNodes) {
        const ctag = child.nodeType === 1 ? child.tagName.toLowerCase() : '';
        if (ctag === 'ul' || ctag === 'ol') {
          serializeBlock(child, childBlocks, indent + 1);
        } else {
          parts.push(serializeInline(child));
        }
      }
      const text = parts.join('').trim();
      const bullet = tag === 'ul' ? '-' : `${i}.`;
      if (text) lines.push(`${pad}${bullet} ${text}`);
      else lines.push(`${pad}${bullet}`);
      for (const ln of childBlocks) lines.push(ln);
      i += 1;
    }
    return;
  }

  if (tag === 'table') {
    const headerCells = [];
    const bodyRows = [];
    const thead = el.querySelector('thead');
    if (thead) {
      const tr = thead.querySelector('tr');
      if (tr) for (const th of tr.children) headerCells.push(serializeInline(th).trim());
    }
    const tbody = el.querySelector('tbody');
    if (tbody) {
      for (const tr of tbody.querySelectorAll('tr')) {
        const cells = [];
        for (const td of tr.children) cells.push(serializeInline(td).trim());
        bodyRows.push(cells);
      }
    }
    if (headerCells.length) {
      lines.push(`${pad}| ${headerCells.join(' | ')} |`);
      lines.push(`${pad}| ${headerCells.map(() => '---').join(' | ')} |`);
      for (const row of bodyRows) {
        const cells = headerCells.map((_, k) => row[k] || '');
        lines.push(`${pad}| ${cells.join(' | ')} |`);
      }
    }
    return;
  }

  if (tag === 'hr') {
    lines.push(`${pad}---`);
    return;
  }

  const text = serializeInline(el).trim();
  if (text) lines.push(`${pad}${text}`);
}

/** 入口：渲染后的 DOM 容器 → Markdown 纯文本（保存前调用）。 */
export function serializeMarkdown(container) {
  const lines = [];
  for (const child of container.children) {
    if (lines.length) lines.push('');
    serializeBlock(child, lines, 0);
  }
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  return lines.join('\n') + '\n';
}
