// node tests/js/island_launch.test.mjs
// 顶部状态栏搜索/全览（island-launch.js）的四个纯计算函数 + 汉字拼音表覆盖。
//
// 为什么要钉：这四处是照着《终端顶部状态栏交互设计文档》第六章③④、第五章②、第三章
// 逐字实现的，肉眼看不出「对数插值」写错成线性、也看不出档位边界差一个。而岛是无
// 输入框、无光标的形态，一旦匹配或滚动判据漂了，用户在 22px 条带上只能靠猜。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { motionTier, matchApps, pinyinOf, scrollSpeed, scrollVelocity, PREROLL } from '../../web/desk/js/island-launch.js';

/* ---- 第六章③：对数插值（边缘快、深处趋 0，不是线性） -------------------- */
assert.equal(scrollSpeed(0, 100, 10), 10, '贴边必须是满速');
assert.ok(scrollSpeed(100, 100, 10) < 1e-9, '加速区末端速度必须归零');
assert.ok(scrollSpeed(10, 100, 10) > scrollSpeed(50, 100, 10), '越靠边越快');
assert.ok(scrollSpeed(50, 100, 10) > scrollSpeed(90, 100, 10), '中段仍要单调下降');
/* 对数曲线的特征：前半段掉得快（远快于线性）。线性会在 d=25% 处给 7.5，对数要明显更低。 */
assert.ok(scrollSpeed(25, 100, 10) < 5, `25% 处仍给 ${scrollSpeed(25, 100, 10)}，那是线性不是对数`);
assert.ok(scrollSpeed(-30, 100, 10) === scrollSpeed(30, 100, 10), '距离取绝对值');
assert.equal(scrollSpeed(10, 0, 10), 0, '加速区宽为 0 不许炸');

/* ---- 第六章④：带符号的每帧速度（正＝列表左滚，露出右侧隐藏项） ---------- */
const W = 800;
assert.equal(scrollVelocity(W / 2, W), 0, '中间安全区必须不滚');
assert.ok(scrollVelocity(W - 4, W) > 0, '右侧加速区要往正方向滚');
assert.ok(scrollVelocity(4, W) < 0, '左侧加速区要往负方向滚');
assert.equal(Math.abs(scrollVelocity(6, W)), Math.abs(scrollVelocity(W - 6, W)), '左右必须对称');
const edgeV = Math.abs(scrollVelocity(W - 0.001, W));
assert.ok(edgeV <= PREROLL.maxSpeed + 1e-9, `贴边不能超过 maxSpeed：${edgeV}`);
assert.ok(edgeV > 9, `贴边接近满速才对，实得 ${edgeV}`);

/* ---- 第五章②：结果越少越值得炫 ------------------------------------------ */
assert.deepEqual(['few', 'few', 'few', 'some'].map((x, i) => motionTier(i + 1)),
  ['few', 'few', 'few', 'some'], '≤3 走聚合放大档，第 4 项起逐块点亮');
assert.equal(motionTier(8), 'some');
assert.equal(motionTier(9), 'many');

/* ---- 第三章：模糊搜索 + 全拼（没有输入框，判据就是这一条） --------------- */
const APPS = [
  { key: 'terminal', label: '终端', en: 'Terminal' },
  { key: 'editor', label: '编辑器', en: 'Editor' },
  { key: 'helix', label: 'Helix', en: 'Helix' },
  { key: 'lazygit', label: 'Lazygit', en: 'Lazygit' },
  { key: 'pigma', label: 'Pigma 音乐', en: 'Pigma' },
];
assert.equal(matchApps('', APPS).length, APPS.length, '空串＝不过滤，回全表（全览态靠它）');
assert.deepEqual(matchApps('terminal', APPS).map((r) => r.key), ['terminal'], '全等必须独占');
assert.deepEqual(matchApps('term', APPS).map((r) => r.key), ['terminal'], '前缀命中');
assert.deepEqual(matchApps('igma', APPS).map((r) => r.key), ['pigma'], '片段命中（PIGMA 的中段）');
assert.deepEqual(matchApps('hx', APPS).map((r) => r.key), ['helix'], '散序 fuzzy');
assert.deepEqual(matchApps('zhongduan', APPS).map((r) => r.key), ['terminal'], '全拼命中中文标签');
assert.deepEqual(matchApps('pigma', APPS).map((r) => r.key), ['pigma'], '英文名不许多带别的行');
assert.equal(matchApps('zzzz', APPS).length, 0, '乱码必须空命中，让「没有匹配」那一格出来');
assert.ok(matchApps('EDITOR', APPS)[0].key === 'editor', '大小写不敏感');
/* 同分时按名次：'e' 同时前缀命中 Editor，且 Lazygit 里有 e —— Editor 必须排在前面 */
assert.equal(matchApps('e', APPS)[0].key, 'editor', '前缀要压过散序');

/* ---- 汉字表：登记面里出现的每个中文字都必须在表里有全拼 ------------------ */
/* 从真实登记面取字，避免这份表只覆盖测试里那几行样例。 */
const src = readFileSync(new URL('../../web/desk/js/desktop.js', import.meta.url), 'utf8');
const labels = [...src.matchAll(/\blabel:\s*'([^']*)'/g)].map((m) => m[1]);
assert.ok(labels.length >= 3, `desktop.js 里没抓到 label，登记面写法变了：${labels.length}`);
const han = new Set(labels.join('').match(/[一-鿿]/g) || []);
assert.ok(han.size >= 3, `没抓到中文标签字：${[...han].join('')}`);
const missed = [...han].filter((ch) => !pinyinOf(ch).full);
assert.deepEqual(missed, [], `这些中文标签用字没有全拼，岛里打字搜不到：${missed.join(' ')}`);
for (const ch of han) assert.equal(pinyinOf(ch).init, pinyinOf(ch).full[0], `${ch} 的首字母与全拼对不上`);

/* ---- 2026-11-28 用户口径「打的字也不会显示出来，图标下方没有任何字」 ------
   岛中间区从此只有图标：查询串那一格（.island__lq）与「选中那枚换成名字」
   （.island__appname）都不许回来。这一条在屏上无从核对（正确形态就是什么都没有），
   所以钉在源码上——类名一出现，就是有人又把字画上了岛。零匹配那句提示留下：
   它不是「打出的字」，是搜不到时的唯一交代。 */
const launcherSrc = readFileSync(new URL('../../web/desk/js/island-launch.js', import.meta.url), 'utf8');
assert.doesNotMatch(launcherSrc, /island__lq|island__appname/, '岛上又长出文字节点了');
assert.doesNotMatch(readFileSync(new URL('../../web/desk/css/island.css', import.meta.url), 'utf8'),
  /^\.island__lq \{|^\.island__appname \{/m, '岛样式里又养回了那两处文字');
assert.match(launcherSrc, /'aria-label': row\.label/, '可见文字撤了，读屏那条通道得留在');

console.log(`island_launch: 对数插值 ${PREROLL.logScale} · 演出三档 · 匹配七判据 · 汉字表覆盖 ${han.size} 字 · 岛内零文字`);
