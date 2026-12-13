// node tests/js/band_layout.test.mjs
// 「窗口大小固定 + 只有一种布局（单窗占满、两侧留边）」的对账闸门。
//
// 判据换代（2026-12-05 用户口径，覆盖 2026-11-16 那版「两种布局」）：
//   「现在大小是不能够调整的。每一个应用就单独占一个，就整个屏幕只有一个应用程序。
//     但是左右两边我们还是要留一部分出来，用于点击或者是切换这个应用程序。
//     最侧边留一部分出来，点击一下它，就可以切到中间来。」
//   ⇒ 两窗并行（pair）与「□ 那颗钮切布局」整族退役：宽度不再有任何开关，
//     只剩 --band-slot-single 一个值；两侧的 peek 边从「并排时露出去」变成
//     「单窗居中后天然露出的邻窗一截」，点它＝那扇换到中间。
//   本文件因此改了判据（不是为了让它变绿而放宽：删掉的是产品侧已退役的能力，
//   新增的是「只剩一种布局」「点窗体任意处即聚焦」两条新硬要求）。
//
// 烂法不是报错，是**宽度又偷偷跟着焦点/窗数走**：那样拖拽途中 commitSnap 一交焦点，
// 窗口同时变宽变窄，弹簧奔着旧宽度算的锚点去，右缘连同标题栏一起被裁掉
// （用户截图「窗口又被吞掉了一部分」）。所以这里把三件事钉死：
//   ① 宽度只有一个来源（--band-slot-single），焦点、窗数、内容档位一律不参与；
//   ② 焦点窗整扇落在净区里，且左右各留一条 peek 边（切换用）；
//   ③ 底部圆点读数排整块退役，垂直留白不再给它让位。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as P from '../../web/desk/js/band_physics.js';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const css = read('web/desk/css/scroll_band.css');
const band = read('web/desk/js/scroll_band.js');
const wm = read('web/desk/js/wm.js');
const strip = (s) => s.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ');
const cssCode = strip(css);
const bandCode = strip(band);
const physicsCode = strip(read('web/desk/js/band_physics.js'));

/* ---- A. 宽度不许再看焦点、窗数与档位 ------------------------------------- */
assert.doesNotMatch(cssCode, /\[data-active="true"\][^{]*\{[^}]*--band-slot/,
  '焦点窗不许有自己的宽度：一变焦点就同时改尺寸，正是「滚动时变大变小」的根因');
assert.doesNotMatch(cssCode, /\[data-band-tier="[a-z]+"\]\s*\{[^}]*--band-slot/,
  '内容档位不许再决定宽度：所有窗必须一样宽（大小固定）');
assert.doesNotMatch(cssCode, /\[data-band-span/,
  '手动宽度预设（data-band-span）已退役：没有第二种尺寸');
assert.doesNotMatch(cssCode, /\[data-live[^\]]*\][^{]*\{[^}]*--band-slot/,
  '窗数也不许决定宽度：布局只剩一种，两扇三扇一样宽');
assert.doesNotMatch(bandCode, /data-band-tier|bandTier|TIER_BY_ID/,
  '带子不再翻档位属性（宽度归 CSS 的单一变量，档位是死钩子）');
assert.doesNotMatch(strip(wm), /TIER_BY_ID|bandTier|setSpan|spanOf/,
  'wm 不再持有档位/宽度预设');

/* ---- B. 只剩一种布局：净区减两条 peek 边 --------------------------------- */
assert.match(cssCode, /--band-slot-single:\s*calc\(var\(--band-slot-cap\)\s*-\s*2\s*\*\s*var\(--band-peek\)\)/,
  '单窗宽＝净区减两条 peek 边（左右都要留出点击切换用的空间）');
assert.match(cssCode, /--band-slot:\s*var\(--band-slot-single\)/,
  '唯一的 --band-slot 必须直接指向 single（缺省即终值，没有换档）');
assert.doesNotMatch(cssCode, /--band-slot-pair|\[data-layout="pair"\]|data-layout/,
  '两窗并行那一档连同它的 CSS 开关要整块删掉（留着就是死规则）');
assert.doesNotMatch(cssCode, /--band-narrow/,
  '窄屏退档旗随 pair 一起作废：本来就只有一扇占中，不存在「并不出两扇」');
assert.doesNotMatch(cssCode, /@media[^{]*\{[^}]*--band-slot/,
  '不许再用媒体查询偷偷改宽度——宽度只有一个来源');
assert.match(cssCode, /--band-peek:\s*clamp\(/, 'peek 边随视口收，窄屏上不至于把窗挤到下限');

/* ---- C. 圆点排退役，垂直留白不再给它让位 -------------------------------- */
assert.doesNotMatch(cssCode, /\.band__dot|\.band__dots|\.band__rail|--band-rail-h/,
  '底部圆点读数排的 CSS 要整块删掉（留着就是死规则）');
assert.doesNotMatch(bandCode, /band__dot|band__rail|renderRail/,
  '底部圆点排的 DOM 与渲染要整块删掉：用户要那块面积还给窗口');
assert.match(cssCode, /--band-inset-block:\s*var\(--sp-6\)/,
  '上下留白回到对称的 --sp-6：不再给控件带垫半截（窗口因此更高）');

/* ---- D. 吸附数学：焦点窗整扇居中，两侧仍留边 ---------------------------- */
const VIEW = 1392;                 // 1440vw − 2×24 内衬（实测口径）
const PEEK = 64;
const GAP = 16;
const W1 = VIEW - 2 * PEEK;        // 1264：单窗布局的固定宽（1440vw 下）
const widths = [W1, W1, W1];
const { centers, trackW } = P.slotCenters(widths, GAP);
assert.equal(W1, 1264, '单窗的固定宽（1440vw 下）');

for (let i = 0; i < widths.length; i += 1) {
  const x = P.canonicalX(i, centers, VIEW, trackW);
  const left = centers[i] - W1 / 2 + x;
  const right = centers[i] + W1 / 2 + x;
  assert.ok(left >= PEEK - 0.5, `第 ${i} 扇左缘 ${left} 必须留出 peek 边`);
  assert.ok(right <= VIEW - PEEK + 0.5, `第 ${i} 扇右缘 ${right} 必须留出 peek 边`);
  assert.ok(left >= -0.5 && right <= VIEW + 0.5, '焦点窗必须整扇落在净区里（不许裁右缘）');
  assert.equal(P.snapIndex(x, centers, VIEW, trackW), i, '落位后重算序号必须还是它');
}
assert.equal(P.canonicalX(99, centers, VIEW, trackW), P.canonicalX(widths.length - 1, centers, VIEW, trackW),
  '序号越界钳到末窗');
assert.equal(P.canonicalX(0, [], VIEW, 0), 0, '空带不算');

/* 行程边界必须吸得到每一扇：首窗/末窗居中位是外扩出来的，不是钳掉的。 */
const { lo, hi } = P.trackRange(VIEW, trackW, centers);
for (let i = 0; i < widths.length; i += 1) {
  const x = P.canonicalX(i, centers, VIEW, trackW);
  assert.ok(x >= lo - 1e-6 && x <= hi + 1e-6, `第 ${i} 扇的规范位必须在带行程里`);
  assert.ok(P.clampX(x + 5000, VIEW, trackW, centers) <= hi + 0.5, '拽过头也要钳回行程');
}

/* 吸附：撒点 × 甩速，落点必是某一扇的规范位，且重算序号还是它 */
const anchors = widths.map((_, i) => P.canonicalX(i, centers, VIEW, trackW));
for (let x = lo - 200; x <= hi + 200; x += 137) {
  for (const v of [-4200, -600, 0, 600, 4200]) {
    const p = P.releasePlan(x, v, centers, VIEW, trackW);
    assert.ok(anchors.includes(p.target), `吸附落点 ${p.target} 必须是某一扇的规范位`);
    assert.equal(P.snapIndex(p.target, centers, VIEW, trackW), p.index, '落位后重算序号必须还是它');
  }
}
assert.equal(P.releasePlan(0, 0, [], VIEW, 0).index, -1, '空带照旧回 -1');
assert.doesNotMatch(physicsCode, /pairX|snapPair|pairStartFor|opts\.pair/,
  'pair 那套落位数学要整族删掉（留着就是没人调的第二个真相源）');
/* 减弱动效：不做惯性，落点仍是规范位，且不再起接力速度 */
const rm = P.releasePlan(anchors[1] + 300, 4200, centers, VIEW, trackW, { reducedMotion: true });
assert.ok(anchors.includes(rm.target), 'reducedMotion 也要吸到规范位');
assert.equal(rm.gliding, false, 'reducedMotion 不做惯性');
assert.equal(rm.velocity, 0, 'reducedMotion 不保留速度');

/* ---- E. 带子接线 + 焦点一次到位 ------------------------------------------ */
assert.doesNotMatch(bandCode, /pairMode|pairX|snapPair|setLayout|toggleLayout|LAYOUTS/,
  '带子不再持有布局开关（只剩一种，没有可切的对象）');
assert.match(bandCode, /const locked = \(\) => anchorCount\(\) <= 1/,
  '只有一个规范位时才锁位移（带上一扇窗时拽不动）');
assert.doesNotMatch(bandCode, /const tiled = \(\)/,
  '旧的「铺满即锁位移」判据要退役：现在恒留 peek 边，位移不再恒为 0');
assert.match(bandCode, /function commitSnap\(\) \{[\s\S]{0,240}it\.id !== focusId\(\)\) onFocus/,
  '落位交焦点时：焦点已经在落位那一扇就不许再动它（否则拖一下焦点自己跳到邻窗）');
/* 焦点一次到位（2026-12-05 用户「有些根本就获得不了焦点，要点很多下」）：
   旧代码只有 .window__bar 吃按下，peek 边露出的多半是内容区 ⇒ 点了没下文。 */
assert.match(bandCode, /const barGrab = ev\.target\.closest\('\.window__bar'\)/,
  '拖带的抓手仍只有标题栏（栏内控件要让路）');
assert.match(bandCode, /if \(!barGrab\) \{[\s\S]{0,60}if \(it\.id !== focusId\(\)\) onFocus\(it\.id\);/,
  '不按在标题栏时也要立刻交焦点：点两侧那截邻窗＝那扇换到中间');

/* ---- F. □ 那颗钮连同「切布局」这一族动作一起退役 ------------------------ */
assert.doesNotMatch(strip(wm), /maximize|toggleLayout|\.solo\b/,
  '布局只剩一种 ⇒ maximize/toggleLayout/solo 没有对象，整族删掉');
/* JS 只写位移，不写尺寸：宽度口径全仓只剩 scroll_band.css 那一条变量。 */
assert.match(bandCode, /setProperty\('--band-x'/, '位移仍是唯一由带子写的几何（translate3d 消费）');
assert.doesNotMatch(bandCode, /setProperty\('--band-(?!x)|style\.width\s*=/,
  '带子不许再写第二个尺寸口径（--band-slot 只在 CSS 里定，JS 只量它）');

/* ---- G. 鸟瞰：纱幔不许盖住卡片，每一扇都拖得动 --------------------------
   2026-11-20 无头实测抓到的真 bug：纱幔是 position:absolute（定位元素），两列与
   中央舞台都是普通流里的网格项 ⇒ 按绘画顺序定位元素画在静态兄弟之上，于是
   elementFromPoint 处处摸到 scrim：点卡、拖卡、拖到中央全失效，只剩「点空白退出」
   活着，而按一次空白就把鸟瞰关了，看上去像「拖动没反应」。修法＝纱幔 z-index:-1
   （.overview 自己 z14 定位＝层叠上下文，-1 只沉到本浮层内容底下，不穿到桌面后）。 */
const ovCss = strip(read('web/desk/css/overview.css'));
const ovJs = strip(read('web/desk/js/overview.js'));
const scrim = /\.overview__scrim\s*\{([^}]*)\}/.exec(ovCss);
assert.ok(scrim, '鸟瞰纱幔的规则整块不见了');
assert.match(scrim[1], /z-index:\s*-1/, '纱幔必须沉到卡片与落位区之下，否则鸟瞰里一切指针输入都被它吃掉');
assert.match(ovCss, /\.overview\s*\{[^}]*position:\s*fixed[^}]*z-index:\s*\d+/,
  '浮层根必须是定位元素且有 z-index（自成层叠上下文），纱幔的 -1 才不会穿到桌面后面');
assert.match(ovCss, /\.overview__rail\s*\{[^}]*pointer-events:\s*auto/, '左列右列要自己声明吃指针');
assert.match(ovCss, /\.overview__stage\s*\{[^}]*pointer-events:\s*auto/, '中央舞台（拖到中央＝跳窗）要吃指针');
assert.match(ovCss, /\.overview__card\[data-drag="on"\]\s*\{[^}]*pointer-events:\s*none/,
  '被拖那枚要关掉指针，否则 elementFromPoint 永远只摸到自己、判不出落点区');
assert.match(ovJs, /onpointerdown:\s*\(ev\)\s*=>\s*beginDrag\(ev, ev\.currentTarget\)/,
  '每一扇（含停泊那扇）的卡片都挂拖动：用户要「所有的窗口都可以拖动」');
assert.match(ovJs, /kind === 'rail'\) wm\.move\(d\.id, insertOffset\(/, '落到列里 ⇒ 改带上顺序');
assert.match(ovJs, /kind === 'focus'\) commit\(d\.id\)/, '落到中央 ⇒ 那扇聚焦并退出鸟瞰');

/* ---- H. 顶缘给顶部状态栏让位：窗钮不许压在岛底下 ----------------------------
   2026-11-20 无头实测：岛歇着时底缘 48px，窗钮落在 y≈30..56，右窗四颗钮的
   elementFromPoint 全摸到 island__pill／island__ov-btn＝永远点不到。
   修法＝带视口顶缘单独让一档（--band-inset-top），底缘仍对称 --sp-6。 */
assert.match(cssCode, /--band-inset-top:\s*3\.5rem/, '顶缘让位档要在（岛底 48 + 8 呼吸）');
assert.match(cssCode, /\.band__view\s*\{[^}]*inset:\s*var\(--band-inset-top\)\s+var\(--band-inset-inline\)\s+var\(--band-inset-block\)/,
  '视口顶缘必须消费让位档（只改底缘或只改变量不接线都等于没让）');
assert.match(cssCode, /html:has\(\.island\[data-media="control"\]\)\s*\.band\s*\{\s*--band-inset-top:\s*9rem/,
  '媒体控制垫是唯一竖向长高的岛形态：它展开时顶缘再让一档');

console.log('band_layout: 单一固定宽/两侧留边/成扇吸附/焦点一次到位/布局开关退役/圆点退役/鸟瞰可拖/岛下让位 全部对上');
