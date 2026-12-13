// node tests/js/term_search.test.mjs
// 批〇三 B9：终端回滚区搜索的契约。判据原文「Ctrl+F 高亮全部命中，回车跳下一个，
// Esc 关闭清高亮」——纯几何这一层能机验的是：① 中文查询命中得了（补位格不许夹进
// 搜索文本）② 命中换算回段时宽字符不劈半 ③ 大小写不分、不重叠 ④ 环游步进不卡死
// ⑤ 半个代理对不许当命中。键盘与 DOM 那半归浏览器闸门（b-term-harness B9 组）。
import assert from 'node:assert/strict';
import { chWidth } from '../../web/desk/js/term_width.js';
import { blankLine, lineSegments } from '../../web/desk/js/term_reflow.js';
import {
  visibleLine, rangesToSegments, findHits, hitsByLine, step, splitSegments,
} from '../../web/desk/js/term_search.js';

// 造一行格 → 段数组（与 Screen.put() 的写法一字不差：宽字符连着补位格）
function segs(text, cols = 40, attr = null) {
  const line = blankLine(cols);
  let x = 0;
  for (const ch of text) {
    const w = chWidth(ch.codePointAt(0));
    if (x + w > cols) break;
    line[x] = [ch, attr];
    if (w === 2) { line[x + 1] = [' ', null]; x += 2; } else x += 1;
  }
  return lineSegments(line);
}

// 1) 可见序列：补位格整个跳过，中文连成一体——「世界」不能长成「世·界·」
{
  const s = segs('abc 世界 ok');
  const v = visibleLine(s);
  assert.equal(v.text, 'abc 世界 ok');
  assert.equal(v.text.length, 9);
  assert.equal(v.parts.length, 9);
  // 每个可见字符都要能追回它自己的段与段内偏移
  for (let i = 0; i < v.parts.length; i += 1) {
    const p = v.parts[i];
    assert.equal(s[p.seg].text.slice(p.off, p.off + p.len), v.text[i]);
  }
}

// 2) 中文命中：宽字符 + 它的补位格分属两段，换算回来是两条段内区间，各自整字
{
  const s = segs('日志：错误 世界 end');
  const hits = findHits([s], '世界');
  assert.equal(hits.length, 1);
  assert.equal(hits[0].segs.length, 2);                                  // 世／界各一条，中间 fill 跳过
  assert.deepEqual(hits[0].segs.map((r) => s[r.seg].text.slice(r.from, r.to)), ['世', '界']);
  assert.deepEqual(hits[0].segs.map((r) => s[r.seg].kind), ['wide', 'wide']);
  const pieces = splitSegments(s, hits[0].segs);
  const hitPieces = pieces.filter((p) => p.hit);
  assert.deepEqual(hitPieces.map((p) => p.text), ['世', '界']);
  assert.deepEqual(hitPieces.map((p) => p.kind), ['wide', 'wide']);      // 2ch 不许丢
  // 拆完一个字都不多、一个段都不少（补位格仍在原位）
  assert.equal(pieces.map((p) => p.text).join(''), s.map((p) => p.text).join(''));
}

// 3) 大小写不分 + 不重叠 + 一行多命中全给
{
  const s = segs('ERROR error ErROR');
  assert.equal(findHits([s], 'error').length, 3);
  assert.equal(findHits([s], 'ERROR').length, 3);
  const t = segs('aaaaaa');                       // 不重叠：从左到右吃掉，不回头半步
  assert.equal(findHits([t], 'aa').length, 3);
  assert.equal(findHits([t], 'aaa').length, 2);
}

// 4) 空格是普通字符，照搜照高亮（普通串里的空格不是补位格，别误跳）
{
  const s = segs('hello world');
  const hits = findHits([s], 'lo wo');
  assert.equal(hits.length, 1);
  assert.equal(visibleLine(s).text.slice(hits[0].from, hits[0].to), 'lo wo');
}

// 5) 空查询 / 无命中 / 多行归堆
{
  const a = segs('alpha');
  const b = segs('beta alpha');
  assert.deepEqual(findHits([a, b], ''), []);
  assert.deepEqual(findHits([a, b], 'zzz'), []);
  const hits = findHits([a, b], 'alpha');
  assert.deepEqual(hits.map((h) => h.line), [0, 1]);
  const by = hitsByLine(hits);
  assert.equal(by.size, 2);
  assert.equal(by.get(1).length, 1);
}

// 6) 环游步进：正反都能回头，total=0 与 cur=-1 都有确定落点
{
  assert.equal(step(-1, 5, 1), 0);
  assert.equal(step(-1, 5, -1), 4);
  assert.equal(step(3, 5, 1), 4);
  assert.equal(step(4, 5, 1), 0);        // 末条 → 回头
  assert.equal(step(0, 5, -1), 4);       // 首条 → 回头
  assert.equal(step(2, 0, 1), -1);
  assert.equal(step(-1, 0, 1), -1);
}

// 7) 跨属性段的命中：两段都要亮，属性各归各
{
  const line = blankLine(20);
  for (let i = 0; i < 10; i += 1) line[i] = ['x', null];
  for (let i = 10; i < 14; i += 1) line[i] = ['x', { fg: 1, bg: null, bold: false, ul: false, rev: false }];
  const s = lineSegments(line);
  assert.equal(s.length, 3);                       // 10 无属性 x + 4 蓝 x + 行尾空白
  const hits = findHits([s], 'xxxx');
  assert.equal(hits.length, 3);                    // 14 个 x → 不重叠三条
  const crossing = hits[2];                        // 第三条正好压在属性换档处
  assert.equal(crossing.segs.length, 2);
  const pieces = splitSegments(s, crossing.segs);
  const lit = pieces.filter((p) => p.hit);
  assert.equal(lit.map((p) => p.text).join(''), 'xxxx');
  assert.equal(lit[0].attr, null);
  assert.equal(lit[lit.length - 1].attr.fg, 1);
  // 行尾空白不进搜索文本：拿空格当查询不该把每行尾巴点亮
  assert.equal(findHits([s], ' ').length, 0);
}

// 8) 半个代理对不许当命中：代理对第二半起头的查询直接跳过
{
  const s = segs('a😀b');
  const emoji = '😀';
  const low = emoji[1];                          // 后半截，单独拿去搜
  const hits = findHits([s], low);
  assert.equal(hits.length, 0);
  const full = findHits([s], emoji);
  assert.equal(full.length, 1);
  assert.equal(visibleLine(s).text.slice(full[0].from, full[0].to), emoji);
}

// 6b) cur 标记要从区间带到碎片上：浏览器闸门量的就是 .t-hit-on，带丢了「当前条」就永远不亮
{
  const s = segs('one two one');
  const hits = findHits([s], 'one');
  assert.equal(hits.length, 2);
  const withCur = hits[1].segs.map((r) => ({ ...r, cur: true }));
  const pieces = splitSegments(s, withCur);
  assert.equal(pieces.filter((p) => p.hit).length, 1);            // 只切第二条命中时，点亮一块
  assert.equal(pieces.filter((p) => p.cur).length, 1);
  assert.equal(pieces.find((p) => p.cur).text, 'one');
  const both = splitSegments(s, [...hits[0].segs, ...withCur]);
  assert.deepEqual(both.filter((p) => p.hit).map((p) => p.text), ['one', 'one']);
  assert.equal(both.filter((p) => p.cur).length, 1);              // 两块都亮，当前块只一块
}

console.log('term_search: 9 组全过');
