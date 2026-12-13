// node tests/js/term_reflow.test.mjs
// 批〇三 B2：重折的契约。判据原文「拖窄后历史行重排，无半字符无错位」——
// 拆成三件可机验的事：① 一个字都不丢（窄/宽/往返都不丢）② 宽字符绝不劈半
// ③ 游标跟着它那一行走，落点的新列换算得对。红线＝**不许用「截断」换「不错位」**。
import assert from 'node:assert/strict';
import { chWidth } from '../../web/desk/js/term_width.js';
import {
  blankLine, lineSegments, segmentsToCells, wrapRow, reflowGrid,
} from '../../web/desk/js/term_reflow.js';

// 造一行格：宽字符连着写补位格，与 Screen.put() 的写法一字不差（不然测不到真形态）
function row(cols, text, attr = null) {
  const line = blankLine(cols);
  let x = 0;
  for (const ch of text) {
    const w = chWidth(ch.codePointAt(0));
    if (x + w > cols) break;                     // 行满即停：造好的行必须刚好 cols 格宽
    line[x] = [ch, attr];
    if (w === 2) { line[x + 1] = [' ', null]; x += 2; } else x += 1;
  }
  return line;
}
// 一行的可见文本：补位格是零宽的占位，不算内容
const textOf = (line) => lineSegments(line)
  .map((s) => (s.kind === 'fill' ? '' : s.text)).join('').replace(/ +$/, '');
const flat = (lines) => lines.map(textOf).join('');

// 1) 段↔格互逆：回滚区存段、重折按格算，还原必须逐格相等（含属性）
{
  const src = row(20, 'hello 世界 ok');
  src[3] = ['l', { fg: 2, bg: null, bold: true, ul: false, rev: false }];
  assert.deepEqual(segmentsToCells(lineSegments(src), 20), src, '格→段→格必须原样回来');
  assert.deepEqual(segmentsToCells(lineSegments(blankLine(9)), 9), blankLine(9));
}

// 2) 拖窄＝重折不是截断：100 列的一行折到 40 列，文本一字不少、顺序不变
{
  const long = 'x'.repeat(0) + Array.from({ length: 100 }, (_, i) => String.fromCharCode(97 + (i % 26))).join('');
  const grid = [row(100, long), row(100, 'tail')];
  const out = reflowGrid(grid, [], 0, 0, 100, 40, 24);
  assert.equal(out.grid.length, 24, '屏面补足到新行高');
  assert.equal(flat(out.grid), long + 'tail', '重折后全文与折前逐字相同');
  assert.deepEqual(out.grid.slice(0, 3).map((l) => l.length), [40, 40, 40], '每段都是新列数宽');
}

// 3) 宽字符绝不劈半：段尾只剩一格时整字挪到下一段。
//    刻意扫「前置窄字符 0..3 个」四种奇偶错位——只有Alternating 那一种时
//    段边界恰好都落在补位格上，故意把宽字符留在段尾的错法反而测不出来（本轮就这么假绿过一次）。
{
  const noSplit = (src, cols) => {
    const { pieces } = wrapRow(src, cols);
    assert.equal(flat(pieces), textOf(src), `折到 ${cols} 列后文本变了`);
    for (const p of pieces) {
      for (let i = 0; i < p.length; i += 1) {
        if (chWidth(p[i][0].codePointAt(0)) === 2) {
          assert.equal(p[i + 1]?.[0], ' ', `段尾出现半个宽字符：「${textOf(p)}」`);
          assert.equal(p[i + 1][1], null, '补位格属性必须是空');
          assert.ok(i + 1 < cols, '宽字符的补位格不许掉到段外');
          i += 1;
        }
      }
    }
    return pieces.length;
  };
  for (let pad = 0; pad <= 3; pad += 1) {
    for (const cols of [3, 4, 5]) {
      noSplit(row(10, `${'n'.repeat(pad)}汉字哈哈哈`), cols);
    }
  }
  assert.equal(noSplit(row(10, '汉字哈哈哈'), 4), 3, '10 格宽字符流折到 4 列 = 2+2+1 三段');
}

// 4) 游标跟着行走：折行处前后的落点都要换算对
{
  const src = row(80, 'a'.repeat(80));
  for (const x of [0, 1, 39, 40, 41, 79]) {
    const out = reflowGrid([src, src], [], x, 1, 80, 40, 40);
    const wantRow = 1 * 2 + Math.floor(x / 40);   // 游标在 grid[1]，该行折成两段
    assert.equal(out.y, wantRow, `x=${x} 应落在第 ${wantRow} 段`);
    assert.equal(out.x, x % 40, `x=${x} 的新列`);
  }
}

// 5) 游标落在宽字符内部（补位格）：钳到该字自己那一格，不许跳到下一段
{
  const src = row(10, '汉字哈哈');                        // 汉字=0,1 哈哈=4,5
  const out = reflowGrid([src], [], 5, 0, 10, 4, 8);      // x=5 是「哈」的补位格
  assert.equal(out.x % 4, 1, '补位格仍在本段本字右半');
  assert.equal(flat(out.grid), '汉字哈哈');
}

// 6) 回滚区一起重折：历史行同样不许丢字，段宽同样受新列数约束
{
  const hist = Array.from({ length: 5 }, (_, i) => lineSegments(row(100, `${i}-`.padEnd(97, '~'))));
  const out = reflowGrid([row(100, 'live')], hist, 4, 0, 100, 30, 3);
  const joined = [...out.scrollback.map(segsText), ...out.grid.map(textOf)].join('');
  for (let i = 0; i < 5; i += 1) assert.ok(joined.includes(`${i}-`), `历史第 ${i} 行丢了`);
  assert.equal(joined.split('~').length - 1, 5 * 95, '历史里的 ~ 一格没少');
  for (const segs of out.scrollback) {
    let w = 0;
    for (const s of segs) w += s.kind === 'wide' ? 2 : (s.kind === 'fill' ? 0 : Array.from(s.text).length);
    assert.ok(w <= 30, `重折后出现 ${w} 列 > 30 的历史段`);
  }
}

// 段数组的可见文本（回滚区存的是段，不是格）
function segsText(segs) {
  return segs.map((s) => (s.kind === 'fill' ? '' : s.text)).join('').replace(/ +$/, '');
}

// 7) 屏面装不下时顶部卷进历史，而不是静默丢字（判据「无错位」的下半）
{
  const grid = Array.from({ length: 10 }, (_, i) => row(20, `L${i}`));
  const out = reflowGrid(grid, [], 2, 0, 20, 20, 4);
  assert.equal(out.grid.length, 4);
  const seen = [...out.scrollback.map(segsText), ...out.grid.map(textOf)].join('|');
  for (let i = 0; i < 10; i += 1) assert.ok(seen.includes(`L${i}`), `缩行高时 L${i} 被丢了`);
  assert.equal(out.y, 0, '游标行卷上去后钳到屏面首行（内容仍在历史，不丢字）');
}

// 8) 窄→宽往返仍不丢字：折开的段不会并回去（不猜续行），但绝不吞内容
{
  const grid = [row(100, 'A'.repeat(100)), row(100, '汉'.repeat(50))];
  const narrow = reflowGrid(grid, [], 99, 1, 100, 25, 40);
  const wide = reflowGrid(narrow.grid, narrow.scrollback, narrow.x, narrow.y, 25, 100, 40);
  const asText = (r) => flat([r]);
  assert.equal(wide.grid.map(asText).join('') + wide.scrollback.map(segsText).join(''),
    'A'.repeat(100) + '汉'.repeat(50), '往返一次文本一字不变');
  assert.ok(wide.grid.every((l) => l.length === 100), '往返后每行都是新列数宽');
}

// 9) 尾部空白先剪掉再折：全空行不许胀成好几条（B2 取证第一轮的 34 条幽灵空行）
{
  assert.equal(wrapRow(blankLine(100), 40).pieces.length, 1, '全空行折一次还是一行');
  assert.equal(wrapRow(row(100, 'prompt $'), 40).pieces.length, 1, '短行不许被空格尾巴撑成三行');
  // 带属性的空格是色条，不是空白：画到行尾也要保住
  const bar = blankLine(100);
  for (let i = 20; i < 100; i += 1) bar[i] = [' ', { fg: null, bg: 4, bold: false, ul: false, rev: false }];
  assert.equal(wrapRow(bar, 40).pieces.length, 3, '带底色的尾巴不算空白，照常重折');
  // 游标停在行尾空格上：那一行的空白尾巴要留住，列位不能折算错
  const out = reflowGrid([row(100, 'ls'), row(100, 'ls')], [], 77, 1, 100, 40, 40);
  assert.equal(out.y, 2, '游标行仍折到它自己在的段（第一行 1 段 + 游标行的第 2 段）');
  assert.equal(out.x, 37, '停在空格上的列位照原样搬过去');
}

console.log('term_reflow: 9 组全过');
