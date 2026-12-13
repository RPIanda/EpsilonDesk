// node tests/js/term_width_emoji.test.mjs
// SparkPlayer 📁 对齐回归（2026-12-12）。
//
// 这条测试钉的不是「emoji 算几格」，而是**同一套终端里两张宽度表不许互相打脸**：
//   · term_width.js 的 chWidth()  →  Screen.put() 推进几列、lineSegments() 配不补位格；
//   · term.js 的 cellWidth()      →  segSpan() 给字形套几格的盒（.t-cell / .t-wide）。
// 一旦 cellWidth 判 2 而 chWidth 判 1，DOM 就比网格宽出一格：该行后续所有内容
// （含 TUI 用绝对定位画的右框线）整体右漂 cw 像素。U+1F300–U+1FAFF 这批 emoji
// 正落在这个缝上——静态硬宽表当年只收了 BMP 内的 CJK 区间，星面补充平面漏了。
// 实测口径：参考行（─/中/空格）框线 19 格，含 📁 的行 20 格，每颗 emoji 恰好 +1。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { staticWide, chWidth, resetWidthProbe } from '../../web/desk/js/term_width.js';

/* term.js 的 cellWidth 没导出，且 term.js 顶层 import 了 conn/dom（要 DOM），
   在 node 里 import 不动。这里只把那个纯函数的源码抠出来跑——抠法本身也是断言：
   函数体一改名字，这条回归会先炸，而不是悄悄失去保护。 */
const here = dirname(fileURLToPath(import.meta.url));
const termSrc = readFileSync(resolve(here, '../../web/desk/js/term.js'), 'utf8');
const body = termSrc.match(/\nfunction cellWidth\(cp\) \{[\s\S]*?\n\}/);
assert.ok(body, 'term.js 里的 cellWidth(cp) 没找到，抠取口径需同步更新');
const cellWidth = new Function(`${body[0]}; return cellWidth;`)();

const EMOJI = {
  folder: 0x1f4c1,      // 📁 SparkPlayer 文件列表的图标
  musicNote: 0x1f3b5,   // 🎵
  grinning: 0x1f600,    // 😀
  encloseCjk: 0x1f200,  // ① 星面补充平面里的中日韩
  cjkExtB: 0x20000,     // 𠀀 中日韩扩展 B
};

// 1) emoji 必须是硬宽 2 格：应用侧（ratatui 走 unicode-width）按两格排版，
//    实测抓到的字节流是 `│`@1 `␣␣`@2-3 `📁`@4 `\x1b[12;6H`（下一格内容从 col 6 起）。
{
  resetWidthProbe();
  for (const [name, cp] of Object.entries(EMOJI)) {
    assert.equal(staticWide(cp), 2, `U+${cp.toString(16)} (${name}) 应进硬宽表`);
    assert.equal(chWidth(cp), 2, `U+${cp.toString(16)} (${name}) 网格要记两列`);
    assert.equal(cellWidth(cp), 2, `U+${cp.toString(16)} (${name}) DOM 盒要两格`);
  }
}

// 2) 核心不变量：全码位扫描，DOM 盒宽不许超过网格列数。
//    （反方向 chWidth 2 / cellWidth 1 是合法的：ambiguous 字符在宋体语境实测占两格，
//     渲染走 lineSegments 的 'wide'+'fill' 分支，与网格自洽，不受这条约束。）
//
//    EXCEPTIONS 是**已记录的另桩缺陷**，不是本条守卫的让步：cellWidth 把三个
//    EastAsianWidth=Ambiguous 的族硬判成两格，而 term_width.js 的整桩设计就是
//    「ambiguous 读字形不读表」（宋体机 2 格 / DejaVu 机 1 格）。要改得动 term.js
//    并让 cellWidth 让位给 chWidth，与 📁 这桩（网格漏收星面）方向相反，另批处理。
//    列在这里的意义是：出现**新的**分歧码位时这条测试照样会炸。
const EXCEPTIONS = new Set([
  ...[0x2329, 0x232a],                 // ⟨ ⟩ Legacy angle brackets：EAW=A，非硬宽
  ...range(0xa960, 0xa97f),            // Hangul Jamo Extended-A：EAW=N，本就半角
  ...range(0xfe10, 0xfe19),            // Vertical Forms：EAW=A，该由探针判
]);
function range(lo, hi) {
  const a = [];
  for (let c = lo; c <= hi; c += 1) a.push(c);
  return a;
}
{
  resetWidthProbe();                       // 无探针语境＝只看静态表，跨机可复现
  const offenders = [];
  for (let cp = 0; cp <= 0x3fffd; cp += 1) {
    if (cp >= 0xd800 && cp <= 0xdfff) continue;   // 代理区不是字符
    if (EXCEPTIONS.has(cp)) continue;
    if (cellWidth(cp) > chWidth(cp)) offenders.push(cp.toString(16));
    if (offenders.length > 8) break;
  }
  assert.deepEqual(offenders, [], `这些码位 DOM 比网格宽，整行会右漂：${offenders.join(', ')}`);
}

// 2b) 星面（>U+FFFF）一律不许出现两表分歧——📁 这桩的准确边界。
{
  resetWidthProbe();
  const offenders = [];
  for (let cp = 0x10000; cp <= 0x3fffd; cp += 1) {
    if (cellWidth(cp) > chWidth(cp)) offenders.push(cp.toString(16));
    if (offenders.length > 8) break;
  }
  assert.deepEqual(offenders, [], `星面又漏收：${offenders.join(', ')}`);
}

// 2c) 例外表不许过期：里面每个码位必须**仍然**分歧，修好了就得从这张表删掉。
{
  resetWidthProbe();
  const stale = [...EXCEPTIONS].filter((cp) => cellWidth(cp) <= chWidth(cp));
  assert.deepEqual(stale, [], `这些码位已不再分歧，请从 EXCEPTIONS 移除：${stale.map((c) => `U+${c.toString(16)}`).join(', ')}`);
}


// 3) 已对齐的族不许被带跑：ASCII / 盒符 / 汉字 / PUA 图标仍按原口径。
{
  resetWidthProbe();
  for (const cp of [0x41, 0x7e, 0x20, 0x2500, 0x2502, 0x26a0, 0xe0b0]) {
    assert.equal(chWidth(cp), 1, `U+${cp.toString(16)} 应保持单格`);
    assert.equal(cellWidth(cp), 1, `U+${cp.toString(16)} 的 DOM 盒应保持单格`);
  }
  for (const cp of [0x4e2d, 0x6587, 0xff21, 0x3042]) {
    assert.equal(chWidth(cp), 2, `U+${cp.toString(16)} 汉字/全角仍两格`);
    assert.equal(cellWidth(cp), 2, `U+${cp.toString(16)} 汉字盒仍两格`);
  }
}

console.log('term_width_emoji: ok');
