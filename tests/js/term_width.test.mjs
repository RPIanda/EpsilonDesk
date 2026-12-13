// node tests/js/term_width.test.mjs
// 批〇四 B1：单元格宽度的判定契约。红线＝**ambiguous 字符占几格由字形说了算，
// 不由静态表猜**：同一份代码在「宋体（歧义符全宽）」和「DejaVu（歧义符半宽）」
// 两台机上都得判对，量不到时必须诚实回退到旧口径（判 1 格）并标 probed=false。
import assert from 'node:assert/strict';
import {
  staticWide, applyWidthContext, chWidth, resetWidthProbe, widthProbeState,
} from '../../web/desk/js/term_width.js';

const AMB = {                          // 探针报告点名的那批（码位 → 字符）
  midot: 0x00b7, emdash: 0x2014, pm: 0x00b1, times: 0x00d7,
  circle: 0x25cb, filledCircle: 0x25cf, triUp: 0x25b2, sq: 0x25a0,
  diamond: 0x25c7, play: 0x25b6, vline: 0x2502, hline: 0x2500,
  cornerTL: 0x250c, cornerBL: 0x2514, arrowR: 0x2192, warn: 0x26a0,
};
const REF = 0x4d;                       // 'M'

// 1) 硬宽区间不动：汉字/假名/全角形式永远 2 格，与字体无关
{
  for (const cp of [0x6c49, 0x4e2d, 0x3042, 0xff21, 0x1100, 0xac00, 0xf900]) {
    assert.equal(staticWide(cp), 2, `U+${cp.toString(16)} 应在硬宽表内`);
  }
  for (const cp of [REF, 0x41, 0x7e, 0x20]) assert.equal(staticWide(cp), 1);
}

// 2) 宋体语境（歧义符 1em = 2 个半角格）：判 2 格——这正是改造前每行漂 1 列的那批
{
  resetWidthProbe();
  const ok = applyWidthContext('NSimSun', (cp) => (cp === REF ? 7 : (cp >= 0x00a1 && cp <= 0x2bff ? 14 : 7)));
  assert.equal(ok, true);
  assert.equal(widthProbeState().probed, true);
  for (const cp of Object.values(AMB)) assert.equal(chWidth(cp), 2, `U+${cp.toString(16)} 在宋体里占两格`);
  assert.equal(chWidth(REF), 1, 'ASCII 不许被带跑');
  assert.equal(chWidth(0x6c49), 2, '汉字走硬宽表，不进量测');
}

// 3) DejaVu / Consolas 语境（歧义符按半角画）：判 1 格＝与 P-B1 甲 的期望一致
{
  resetWidthProbe();
  applyWidthContext('DejaVu Sans Mono', (cp) => (cp >= 0x00a1 && cp <= 0x2bff ? 8.4 : 8.4));
  for (const cp of Object.values(AMB)) assert.equal(chWidth(cp), 1, `U+${cp.toString(16)} 在该字体只占一格`);
}

// 4) 混合字体：只有盒符宽、拉丁标点窄——逐码位判，不许整块一刀切
{
  resetWidthProbe();
  applyWidthContext('Mixed', (cp) => ((cp >= 0x2500 && cp <= 0x25ff) ? 14 : 7));
  assert.equal(chWidth(AMB.vline), 2);
  assert.equal(chWidth(AMB.sq), 2);
  assert.equal(chWidth(AMB.times), 1);
  assert.equal(chWidth(AMB.midot), 1);
}

// 5) 诚实回退：量不到（advance 拿不回来／参照为 0）必须标 probed=false，
//    且判定退回旧静态口径，绝不允许「没量到」被当成「量到是窄的」而谎报已修
{
  resetWidthProbe();
  assert.equal(chWidth(AMB.vline), 1, '未装探针＝沿用改造前口径');
  assert.equal(widthProbeState().probed, false);
  assert.equal(applyWidthContext('Zero', () => 0), false, '参照宽 0 要判为没量到');
  assert.equal(widthProbeState().probed, false);
  assert.equal(applyWidthContext('NoFn', null), false, '没有量宽函数也要判为没量到');
  assert.equal(chWidth(AMB.vline), 1);
}

// 6) 边界：比值恰好卡在阈值两侧（1.49 判窄 / 1.5 判宽），阈值口径钉死
{
  resetWidthProbe();
  applyWidthContext('Edge149', (cp) => (cp === REF ? 10 : (cp === AMB.vline ? 14.9 : 10)));
  assert.equal(chWidth(AMB.vline), 1);
  resetWidthProbe();
  applyWidthContext('Edge150', (cp) => (cp === REF ? 10 : (cp === AMB.vline ? 15 : 10)));
  assert.equal(chWidth(AMB.vline), 2);
}

// 7) 换语境即作废重判：主题/字体串变了不许沿用上一台的结论
{
  resetWidthProbe();
  applyWidthContext('Wide', (cp) => (cp === REF ? 7 : 14));
  assert.equal(chWidth(AMB.vline), 2);
  applyWidthContext('Narrow', (cp) => (cp === REF ? 14 : 7));
  assert.equal(chWidth(AMB.vline), 1, '换了语境必须重新判');
}

console.log('term_width: 7 组全过');
