/* ============================================================================
   edesk v2 · term_reflow.js — 行的格↔段换算 + 重折（批〇三 B2 拆出来的纯函数）

   为什么单独一个文件：重折是**纯几何**（吃格数组，吐格数组），不碰 DOM、不碰连接。
   判据「拖窄后历史行重排，无半字符无错位」要的正是这种可机验的东西——留在 term.js 里
   只能靠浏览器取证台量像素，拆出来才能用 node --test 把「不丢字 / 不劈半 / 游标跟行」
   钉死（tests/js/term_reflow.test.mjs）。term.js 只负责把 Screen 的格递进来再把结果装回去。

   口径：
   - 旧 reflow 按列 1:1 拷贝，窗口一窄，每行超出新宽的那截**直接没了**；行高变化时
     保不住的顶部行也是静默丢弃。现在摊平、按新列数重切、装不下的顶部卷进回滚区。
   - 不猜「哪一行是上一行的软换行续行」：网格里没有软换行标记（wrapPending 只在 put
     之后短暂存在），要靠「上一行铺满最后一格」启发去并回长行，会在 ls 那种刚好铺到
     末列的输出上错并成一行——猜错比不并更糟，而判据只要「重折 + 不丢 + 不劈半」。
   - 宽字符（中日韩/全角）与它的补位格捆在一起搬：段尾只剩一格时整字挪到下一段，
     绝不在上一段留半个字。
   ========================================================================== */

import { chWidth } from './term_width.js';

export const SCROLL_MAX = 2000;   // 回滚上限（行）

export function blankLine(cols) { return Array.from({ length: cols }, () => [' ', null]); }

/** 属性 → 合段键（**唯一口径**）：null ＝全默认（无样式，不必建带 class 的 span）。
 *  `Screen.attrKey` 与下面的 `lineSegments` 必须用同一把尺：两处各写一份的话，
 *  样式族一扩（批〇三 D4 的 dim/italic/hidden/strike/over + `4:n` 线型）就会有一边
 *  漏字段，相邻不同样的格子被并成一坨 span，后半截样式静默丢失。 */
export function attrKeyOf(a) {
  if (!a) return null;
  const ul = a.ul | 0;
  if (a.fg === null && a.bg === null && !a.bold && !a.dim && !a.italic && !a.hidden
    && !a.strike && !a.over && !ul && !a.rev) return null;
  return `${a.fg}|${a.bg}|${a.bold ? 1 : 0}${a.dim ? 1 : 0}${a.italic ? 1 : 0}${a.hidden ? 1 : 0}`
    + `${a.strike ? 1 : 0}${a.over ? 1 : 0}${a.rev ? 1 : 0}|u${ul}`;
}

/** 行 → 段数组 [{text, attr, kind}]：普通段按属性合段，宽字符单独成段并带上它
 *  右邻的补位格（kind = 'wide' / 'fill'）。
 *  批㊸②（用户「这个光标有时候会错位」）：网格按「汉字占两格」算列，DOM 却按
 *  字形自然宽排版。等宽拉丁面的字宽普遍 0.55~0.6em，中日韩面是全角 1em，一个汉字
 *  只排出 1.7~1.8 格宽 → 一行里只要有中文，后面的字符整段往左挤，游标（跟着真实
 *  像素量出来的）和程序以为的列位对不上。所谓「有时候」＝「有中文的时候」。
 *  现在宽字符锁死两格、补位格锁死零宽，DOM 几何与网格列一一对应，不再看字体脸色。
 *  补位格的文本节点必须留着（不是删掉）：caretRect 靠「字符下标 = 网格列」定位。 */
export function lineSegments(line) {
  const out = [];
  let runKey = null;
  for (let i = 0; i < line.length; i += 1) {
    const [ch, attr] = line[i];
    if (chWidth(ch.codePointAt(0)) === 2) {
      out.push({ text: ch, attr, kind: 'wide' });
      runKey = null;
      const next = line[i + 1];
      // 补位格是 put() 写下的 [' ', null]（见 Screen.put）；不是它就单独占一格，
      // 不能顺手吃掉——吃掉就少显示一个真字符。
      if (next && next[0] === ' ' && next[1] === null) {
        i += 1;
        out.push({ text: next[0], attr: null, kind: 'fill' });
        runKey = null;
      }
      continue;
    }
    const key = attrKeyOf(attr) || '__none__';
    if (key !== runKey) {
      runKey = key;
      out.push({ text: ch, attr });
    } else {
      out[out.length - 1].text += ch;
    }
  }
  return out;
}

/** 段数组 → 格数组（lineSegments 的逆操作）。回滚区存的是段，重折要按格算，
    所以先还原：'wide' 段写宽字符、'fill' 段写它的补位格，普通段逐格带同一份属性。 */
export function segmentsToCells(segs, cols) {
  const line = blankLine(cols);
  let x = 0;
  for (const s of segs) {
    if (s.kind === 'fill') {
      if (x < cols) { line[x] = [' ', null]; x += 1; }
      continue;
    }
    if (s.kind === 'wide') {
      if (x < cols) { line[x] = [Array.from(s.text)[0] || ' ', s.attr ?? null]; x += 1; }
      continue;
    }
    for (const ch of s.text) {
      if (x >= cols) break;
      line[x] = [ch, s.attr ?? null];
      x += 1;
    }
  }
  return line;
}

/** 一行格按新列数切开。返回 { pieces, spans }：pieces 每段补足 cols 格，
    spans[p] = [该段起始格号, 吃掉格数]，游标列靠它换算到新段新列。
    minCells：游标行要多留一段空白（游标停在行尾空格上也得保住它的列位），其余行了不得。
    尾部空白（[' ', null]）先剪掉再折：不剪的话一条 85 格的全空行折到 41 列会胀成
    两三条空行，24 行的屏一窄就全被空行挤进回滚区（本轮 B2 取证实测 34 条幽灵空行）。
    带属性的空格（画到行尾的色条）不算空白，照原样参与重折。 */
export function wrapRow(cells, cols, minCells = 0) {
  let end = 0;
  for (let i = 0; i < cells.length; i += 1) {
    if (cells[i][0] !== ' ' || cells[i][1] !== null) end = i + 1;
  }
  const limit = Math.max(end, Math.min(Math.max(minCells | 0, 0), cells.length));
  const pieces = [];
  const spans = [];
  let out = [];
  let start = 0;
  let x = 0;
  while (x < limit) {
    const unit = chWidth(cells[x][0].codePointAt(0)) === 2 ? 2 : 1;   // 宽字符连着补位格整块搬
    if (out.length + unit > cols) {
      pieces.push(padRow(out, cols));
      spans.push([start, x - start]);
      out = [];
      start = x;
    }
    out.push(cells[x]);
    if (unit === 2) out.push(cells[x + 1] || [' ', null]);
    x += unit;
  }
  pieces.push(padRow(out, cols));
  spans.push([start, limit - start]);
  return { pieces, spans };
}

export function padRow(cells, cols) {
  const line = blankLine(cols);
  for (let i = 0; i < cells.length && i < cols; i += 1) line[i] = cells[i];
  return line;
}

/** 一份「回滚区 + 屏面 + 游标」按新列数重折、按新行高开窗。
    屏面（活的那几行）折完若超出新行高，顶部溢出的部分卷进回滚区——极端组合下
    （游标贴顶 + 高度猛缩）游标行也会跟着卷上去，此时游标钳到屏面首行：
    内容仍在历史里，一个字没丢，这一点与 xterm.js 同口径。 */
export function reflowGrid(grid, scrollback, x, y, oldCols, newCols, newRows) {
  const hist = [];
  for (const segs of scrollback) {
    for (const p of wrapRow(segmentsToCells(segs, oldCols), newCols).pieces) hist.push(p);
  }
  const screen = [];
  let cursorRow = null;
  let cursorCol = Math.min(x, newCols - 1);
  for (let i = 0; i < grid.length; i += 1) {
    const w = wrapRow(grid[i], newCols, i === y ? x + 1 : 0);   // 游标那行的尾巴空白得留住它的列位
    const base = screen.length;
    if (i === y) {
      for (let p = 0; p < w.spans.length; p += 1) {
        const [from, len] = w.spans[p];
        if (x < from + len || p === w.spans.length - 1) {
          cursorRow = base + p;
          cursorCol = Math.min(Math.max(0, x - from), newCols - 1);
          break;
        }
      }
    }
    for (const p of w.pieces) screen.push(p);
  }
  let rows = screen;
  if (rows.length > newRows) {
    const overflow = rows.length - newRows;
    for (let i = 0; i < overflow; i += 1) hist.push(rows[i]);
    rows = rows.slice(overflow);
    if (cursorRow !== null) cursorRow = Math.max(0, cursorRow - overflow);
  }
  while (rows.length < newRows) rows.push(blankLine(newCols));
  if (hist.length > SCROLL_MAX) hist.splice(0, hist.length - SCROLL_MAX);
  return {
    grid: rows,
    scrollback: hist.map(lineSegments),
    x: cursorCol,
    y: cursorRow === null ? Math.min(y, newRows - 1) : cursorRow,
  };
}
