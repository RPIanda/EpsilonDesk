// node tests/js/term_fit.test.mjs
// 小屏 TUI 最小网格自适应的两块合同：
//   ① 纯算术 fitScaleFor()：盒子装不下应用最小行列时该缩到多少（单一公式）；
//   ② 接线不变量：btop 登记 termMin 85×24 → openApp 透传 ctx.termMin →
//      term.js syncFit 写 --term-fit → components.css 把字号乘上它；
//      没登记 termMin 的终端不参与缩放；measure() 不再把缩后的 px 行高
//      误认成「倍数」。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { FIT_FLOOR, fitScaleFor } from '../../web/desk/js/term_fit.js';

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8');
const jsOf = (n) => read(`../../web/desk/js/${n}`);
const cssOf = (n) => read(`../../web/desk/css/${n}`);

/* ---- ① fitScaleFor() 行为 ------------------------------------------------ */
{
  const near = (a, b, msg) => assert.ok(Math.abs(a - b) < 1e-9, `${msg}（实得 ${a}，期望 ${b}）`);

  // 手机竖屏实测口径：~40 列 × ~40 行，btop 要 85×24 → 最紧约束是宽度
  near(fitScaleFor({ capCols: 40, capRows: 40, minCols: 85, minRows: 24 }),
    40 / 85, '40×40 装 btop 85×24 必须按列数缩到 40/85');

  // 大屏（或回到桌面）装得下就不缩——这是「放大后自动还原」的依据
  near(fitScaleFor({ capCols: 100, capRows: 40, minCols: 85, minRows: 24 }),
    1, '100×40 已经装得下 85×24，必须原样 1');

  // 刚好等于门槛也不缩
  near(fitScaleFor({ capCols: 85, capRows: 24, minCols: 85, minRows: 24 }),
    1, '刚好 85×24 不该再缩');

  // 高度成为最紧约束（键盘顶起 / 横置掌机）
  near(fitScaleFor({ capCols: 200, capRows: 10, minCols: 85, minRows: 24 }),
    10 / 24, '列够、行不够时按行数缩');

  // 两个约束同时不够 → 取更小的那个
  near(fitScaleFor({ capCols: 40, capRows: 10, minCols: 85, minRows: 24 }),
    Math.min(40 / 85, 10 / 24), '宽高都不够时取最紧（更小）的比例');

  // 地板：再小就看不清，宁可让应用照旧报尺寸不足
  near(fitScaleFor({ capCols: 10, capRows: 40, minCols: 85, minRows: 24 }),
    FIT_FLOOR, '算出来低于地板时钳到 FIT_FLOOR，绝不把字号缩成 0');
  near(fitScaleFor({ capCols: 10, capRows: 40, minCols: 85, minRows: 24, floor: 0.5 }),
    0.5, 'floor 参数要生效');

  // 没量到盒子（cap=0）或没登记最小尺寸 → 1（不缩，别把字号按 0 算）
  near(fitScaleFor({ capCols: 0, capRows: 0, minCols: 85, minRows: 24 }),
    1, '盒子还没量到（cap=0）返回 1');
  near(fitScaleFor({ capCols: 40, capRows: 40 }), 1, '没登记 min 时恒为 1');
  near(fitScaleFor({}), 1, '空参数也安全返回 1');
  near(fitScaleFor({ capCols: 40, capRows: 40, minCols: 0, minRows: 0 }), 1, 'min=0 不构成约束');
  assert.ok(FIT_FLOOR > 0 && FIT_FLOOR < 1, 'FIT_FLOOR 必须在 (0,1) 之间');
}

/* ---- ② 接线：btop 登记 → openApp 透传 → term.js 缩放 → CSS 消费 ---------- */
{
  const desktop = jsOf('desktop.js');
  assert.match(desktop, /key: 'btop'[\s\S]{0,400}?termMin:\s*\{\s*cols:\s*85,\s*rows:\s*24\s*\}/,
    "desktop.js 的 btop 登记行必须带 termMin: { cols: 85, rows: 24 }（btop get_min_size 真值）");
  assert.match(desktop, /key: 'rig'[\s\S]{0,400}?termMin:\s*\{\s*cols:\s*80,\s*rows:\s*26\s*\}/,
    "desktop.js 的 rig 登记行必须带 termMin: { cols: 80, rows: 26 }（rig layout.go 真值）");
  assert.match(desktop, /termMin:\s*app\.termMin\s*\|\|\s*null/,
    'openApp 要把 app.termMin 透传进 createFullTerminal 的 ctx，否则 term.js 收不到');
  // 只有确有硬门的两行登记 termMin：普通终端/其它 TUI 不会被缩放
  const withMin = [...desktop.matchAll(/key:\s*'([^']+)'[\s\S]{0,400}?termMin:/g)].map((m) => m[1]);
  assert.deepEqual(withMin, ['rig', 'btop'], '只给有硬门的 rig 与 btop 登记 termMin，别顺手扩大范围');

  const term = jsOf('term.js');
  assert.match(term, /import\s*\{\s*fitScaleFor\s*\}\s*from\s*'\.\/term_fit\.js'/,
    'term.js 要 import fitScaleFor（算术单一来源）');
  assert.match(term, /const termMin\s*=/,
    'term.js 要从 ctx.termMin 解析出最小行列（无效/缺省＝null）');
  assert.match(term, /function syncFit\(\)/,
    'term.js 缺 syncFit()：按 termMin 与盒子算出 --term-fit');
  assert.match(term, /setProperty\('--term-fit'/,
    "syncFit 要把结果写成 --term-fit（CSS 消费点）");
  assert.match(term, /removeProperty\('--term-fit'\)/,
    '装得下时必须摘掉 --term-fit（回桌面/横屏自动还原到原字号）');
  const fitIdx = term.indexOf('function fit()');
  const fitHead = term.slice(fitIdx, term.indexOf('const [cols, rows] = calc();', fitIdx));
  assert.match(fitHead, /syncFit\(\)/,
    'fit() 里要在 calc() 前先 syncFit()，否则行列还是旧字号算的');
  const openIdx = term.indexOf('function openSession()');
  const openBlock = term.slice(openIdx, term.indexOf("conn.sendTerm({ type: 'term.open'", openIdx));
  assert.match(openBlock, /syncFit\(\)/,
    'openSession() 里开会话前也要 syncFit()，首帧就按 ≥min 的行列开');
  assert.match(term, /metrics:\s*\(\)\s*=>\s*\(\{[\s\S]{0,300}?fit:\s*fitScale/,
    'metrics() 要报 fit 系数（取证台可读；产品页不读）');
  // 行高启发式：不能再按 hgt < 8 硬判断（缩到 47% 后合法行高 ~7.5px 会被误乘）
  assert.ok(!/else if \(hgt < 8\)/.test(term),
    'measure() 的 hgt < 8 启发式必须改掉：缩字号后合法行高 < 8px');
  assert.ok(/!\/px\/i\.test\(String\(cs\.lineHeight\)\)/.test(term),
    'measure() 要按「有没有 px 单位」认倍数行高，不能再按阈值猜');
  assert.ok(/parseFloat\(cs\.lineHeight\)/.test(term), '行高仍取 computed line-height');

  const css = cssOf('components.css');
  const outBlock = /\.term__out\s*\{([^}]*)\}/.exec(css);
  assert.ok(outBlock, 'components.css 找不到 .term__out 规则');
  assert.match(outBlock[1], /font-size:\s*calc\(var\(--term-size, var\(--text-sm\)\)\s*\*\s*var\(--term-fit,\s*1\)\)/,
    '.term__out 的 font-size 必须乘 --term-fit（缺省 1 原样）');
  assert.match(outBlock[1], /line-height:\s*var\(--term-lh,\s*1\.4\)/,
    '行高仍走 --term-lh（unitless 倍数，跟着字号一起缩）');
}

console.log('term_fit: 算术 + btop 接线 + --term-fit 消费 全部对上');
