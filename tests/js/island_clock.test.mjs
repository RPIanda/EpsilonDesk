// node tests/js/island_clock.test.mjs
// 时钟那一串 HH:MM 为什么必须拆成一格一字符。
//
// 2026-11-28 用户选定 BOXING 并明令「这个只单独应用在时钟和日历」。装上去真机一量：
// BOXING **没有 tnum 特性、数字又是比例宽度**（'1' 0.201em 对 '5' 0.403em，字体内部
// 量出来的），11px 上整串文本节点在 11:11 / 22:45 / 00:00 / 19:58 四个时刻宽
// 33.0 → 41.2px，极差 8.2px（约 25%）——分钟一换档，整串钟面左右呼吸。
// 拆格（数字一格 0.42em、冒号一格 0.24em）后同一组时刻极差 0.0px。
// 这条判据防的就是「日后有人觉得拆格多余、改回 textContent」：
// 症状不是报错，是时钟重新开始抖，所以必须点得出来。
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';

const url = (p) => new URL(`../../${p}`, import.meta.url);
const js = readFileSync(url('web/desk/js/island.js'), 'utf8');
const css = readFileSync(url('web/desk/css/island.css'), 'utf8');

/* ---- 1. 拆格本体 ------------------------------------------------------- */
assert.match(js, /clockBtn\.replaceChildren\(\s*\.\.\.c\.hm\.split\(''\)\.map/,
  'island.js 的条上时钟又变回整串 textContent：BOXING 的比例宽度会让分钟换档时左右呼吸');
assert.match(js, /island__clock-c/, 'island.js 没给冒号单开一档（它两点画在 y −0.200..0.362，与数字不同高）');
assert.doesNotMatch(js, /if \(barOn\) clockBtn\.textContent = c\.hm;/,
  'clockBtn.textContent 那版整串写法已撤，不许偷偷接回来');

/* ---- 2. CSS 侧的格宽、字距与冒号抬量 ---------------------------------- */
assert.match(css, /\.island--bar \.island__clock-d \{ width: [0-9.]+em; \}/,
  'island.css 没有数字定宽格（宽度必须是定值，min-width 撑不住）');
assert.match(css, /\.island--bar \.island__clock-c \{ width: [0-9.]+em; position: relative; top: -[0-9.]+em; \}/,
  'island.css 的冒号格没带向上抬量：BOXING 冒号中心比数字中心低 0.216em，不抬就明显偏低');
assert.match(css, /\.island--bar \.island__clock-d,\n\.island--bar \.island__clock-c \{[\s\S]*?letter-spacing: 0;/,
  '定宽格没把 letter-spacing 归零：每格后面白吃一档字距，四格多出约 0.16em');

/* ---- 3. BOXING 的作用面只有两处 --------------------------------------- */
// @font-face 里那条声明是 `font-family: "BOXING";`（后面没逗号），不计入作用面。
const sites = [...css.matchAll(/font-family:[^;]*"BOXING",[^;]*;/g)].map((m) => m[0].trim());
assert.equal(sites.length, 2,
  `BOXING 的 font-family 栈出现 ${sites.length} 处，明令只有时钟与日历两处：\n${sites.join('\n')}`);
assert.match(css, /island__clock[\s\S]*?font-family: "BOXING"/, '时钟那一处没吃到 BOXING');
assert.match(css, /\.island--bar \.island__cal \{[\s\S]*?font-family: "BOXING"/, '日历下拉那一处没吃到 BOXING');

/* ---- 4. 入库的两颗文件在位（字体 + 授权原文）-------------------------- */
for (const p of ['web/desk/assets/fonts/boxing-400.woff2', 'web/desk/assets/fonts/BOXING-LICENSE.txt']) {
  assert.ok(existsSync(url(p)), `缺件：${p}（子集字体与授权原文必须同件入库）`);
}

console.log(`island_clock: 时钟定宽格对账全过（拆格 / 冒号档 / 禁回整串 / 格宽与抬量 / BOXING 作用面 ${sites.length} 处 / 入库两件）`);
