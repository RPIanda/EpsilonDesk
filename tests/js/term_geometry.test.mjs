// node tests/js/term_geometry.test.mjs
// 终端几何合同（2026-12-12 换 Monocraft 后的显示回归钉桩）。
//
// 用户报的三件事在 live 8081 上量到的根因有两条，都是「字体度量换了、别处没跟着对齐」：
//   ① 量尺自己撑出滚动条：.term__ruler 是 .term__out 里的 absolute 元素，没写 top/left
//      时它落在**静态位置**（网格底下），一只 20px 高的隐藏 span 把 scrollHeight 从
//      676 撑到 687 → TUI 应用凭空多一条能拖的滚动条，而 render() 每帧贴底
//      （scrollTop=11）→ 第一行被顶出可视区 11px（「顶部内容显示不全」）。
//   ② 量尺读数被祖先 transform 污染：开窗动画带 scale(0.98→1)（desktop.css:461），
//      getBoundingClientRect 吃 transform、offsetWidth/clientWidth 不吃 → 动画途中
//      量到的字宽少 0.6%~2%（实测 --term-cw 钉成 9.9158px，稳态应是 10px）
//      → 列数算多（实发 108/109，盒子只装 107）→ 右缘裁一列（「内容撑出可视区」）。
//      ResizeObserver 看不见 transform 变化（盒子像素没动），事后不会自愈。
// 本测按本仓库「诚实登记」的路子钉源码不变量（真机数值由 CDP 取证另跑）。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const cssOf = (n) => readFileSync(new URL(`../../web/desk/css/${n}`, import.meta.url), 'utf8');
const jsOf = (n) => readFileSync(new URL(`../../web/desk/js/${n}`, import.meta.url), 'utf8');

/* ---- ① 量尺/探针不许参与滚动高度 ---------------------------------------- */
{
  const css = cssOf('components.css');
  const m = /\.t-probe,\s*\.term__ruler,\s*\.t-palette\s*\{([^}]*)\}/.exec(css);
  assert.ok(m, '找不到量尺/探针那条共用规则（.t-probe, .term__ruler, .t-palette）');
  const body = m[1];
  for (const need of ['position: absolute', 'top: 0', 'left: 0']) {
    assert.ok(body.includes(need), `量尺必须钉到 padding box 原点，缺 ${need}——不钉就会挂在网格底下把 scrollHeight 撑高一行`);
  }
  assert.ok(!/bottom:/.test(body), '钉了 top 就不该再写 bottom：两个都写会让 absolute 盒被拉伸，量出来的高就不再是行高');
}

/* ---- ② 量宽必须除掉祖先缩放，行高仍走 computed --------------------------- */
{
  const js = jsOf('term.js');
  const i = js.indexOf('function measure()');
  assert.ok(i > 0, 'term.js 找不到 measure()，量尺口径改了名要去同步本测');
  const body = js.slice(i, js.indexOf('\n  }', i) + 4);
  assert.ok(/layoutScale\(ruler\)/.test(body), 'measure() 要把量尺读数除以祖先累乘的缩放（layoutScale）');
  assert.ok(/r\.width\s*\/\s*20\s*\/\s*sc/.test(body), '字宽口径必须是 rect 宽 ÷ 字数 ÷ 缩放，少除掉缩放就会把列数算多');
  assert.ok(!/const w = r\.width \/ 20;/.test(body), '不许留「直接吃 rect 宽」的旧口径');
  assert.ok(/parseFloat\(cs\.lineHeight\)/.test(body), '行高仍取 computed line-height（布局像素，本来不含 transform）');
  assert.ok(/Math\.round\(w\)/.test(body) && /< 0\.05/.test(body),
    '格宽要吸附整像素：吸附前 yazi 实测 --term-cw = 8.000000934px → floor 少算一列 → 右缘空一条白边');
  assert.ok(/!postOpenRefit/.test(js) && /450/.test(js),
    '开窗动画结束后要补量一次（每台终端一次）：ResizeObserver 看不见 transform，动画完了不会再来第二趟');
  const j = js.indexOf('function layoutScale');
  assert.ok(j > 0, '缺 layoutScale()：它就是把 rect 换回布局像素的那一处');
  const helper = js.slice(j, js.indexOf('\n  }', j) + 4);
  assert.ok(/transform/.test(helper) && /DOMMatrix/.test(helper), 'layoutScale() 要真去读祖先 transform（DOMMatrix.a）');
  assert.ok(/try\s*\{[\s\S]*catch/.test(helper), '老引擎没有 DOMMatrix 时必须兜底，不能让量尺直接抛异常把终端开不了');
}

/* ---- ③ 单一来源那两格数字必须落在整像素上 -------------------------------- */
{
  const css = cssOf('theme-package.css');
  const root = /:root\s*\{([^}]*)\}/.exec(css);
  assert.ok(root, 'theme-package.css 的 :root 字体层不见了');
  const grab = (k) => {
    const hit = new RegExp(`--${k}:\\s*([^;]+);`).exec(root[1]);
    return hit ? hit[1].trim() : '';
  };
  const size = parseFloat(grab('term-size'));
  const lh = parseFloat(grab('term-lh'));
  assert.ok(size > 0 && lh > 0, `字体层要同时给出 --term-size 与 --term-lh（读到 ${size} / ${lh}）`);
  // Monocraft 720/1080 = 0.6667em；格宽/行高落在整像素上才不会糊（判据同 tests/test_theme_package.py）
  const cellW = size * 720 / 1080;
  assert.ok(Math.abs(cellW - Math.round(cellW)) < 0.01,
    `格宽 ${cellW}px 不是整像素：改 --term-size 要挑 Monocraft advance 除得尽的字号`);
  const cellH = size * lh;
  assert.ok(Math.abs(cellH - Math.round(cellH)) < 0.01,
    `行高 ${cellH}px 不是整像素：--term-lh 与 --term-size 要一起挑，否则 .term__line 每行差半像素`);
}

/* ---- ④ 屏幕行必须钉死等高（行盒被回退脸撑高 = 又是一条滚动条） ------------ */
{
  const css = cssOf('components.css');
  const m = /\.term__screen \.term__line\s*\{([^}]*)\}/.exec(css);
  assert.ok(m, '找不到 .term__screen .term__line 那条规则');
  const body = m[1];
  assert.ok(/white-space:\s*pre\b/.test(body), '屏幕行不许在 DOM 里再折一次（折行归模拟器按 cols 负责）');
  assert.ok(/height:\s*calc\(var\(--term-lh/.test(body),
    '屏幕行必须写 height（不是 min-height）：yazi 实测 40/41 行是 16.98px 而非 16.00px——某一格的'
    + '回退脸把行盒顶出 line-height，41 行就比可视区高几十像素，于是又长出滚动条 + 首行被顶出');
  assert.ok(/overflow:\s*hidden/.test(body), '钉高等同时要藏掉超出的墨迹，否则行与行互相盖');
}

/* ---- ⑤ 没有历史可滚就不许有滚动位；光标不许坐在网格下面 ------------------ */
{
  const css = cssOf('components.css');
  const m = /\.term__out--noscroll\s*\{([^}]*)\}/.exec(css);
  assert.ok(m, '缺 .term__out--noscroll：TUI（备屏，scrollback 恒 0）应彻底关掉外层竖向滚动条');
  assert.ok(/overflow-y:\s*hidden/.test(m[1]), '这个类必须关 overflow-y');
  const js = jsOf('term.js');
  assert.ok(/classList\.toggle\(\s*'term__out--noscroll'\s*,\s*!hist\s*\)/.test(js),
    'term.js 要按 hist（回滚行数）挂/摘 term__out--noscroll——按 alt 挂会漏掉「刚开还没输出」的 shell');
  const i = js.indexOf("cursor.style.setProperty('--cur-x'");
  assert.ok(i > 0, '找不到游标几何那段（--cur-x），口径改名要同步本测');
  const seg = js.slice(i, js.indexOf("cursor.style.setProperty('--cur-w'", i));
  assert.ok(/gridRows\[gridRows\.length - 1\]\.offsetTop/.test(seg), '光标 y 要钳到最后一行的 offsetTop');
  assert.ok(/cy > lastTop/.test(seg), '光标坐在网格下面那一格会把 scrollHeight 撑高一行（实测 660→672）');
}

/* ---- ⑥ 藏起来的窗口不许改行列（一压一放＝半旧半新） ---------------------- */
{
  const js = jsOf('term.js');
  const i = js.indexOf('function hiddenBox()');
  assert.ok(i > 0, '缺 hiddenBox()：窗口 visibility:hidden / opacity:0 / 量不到盒子时必须认得出「此刻不可见」');
  const f = js.indexOf('function fit()');
  assert.ok(f > i, 'fit() 要在 hiddenBox() 之后');
  const head = js.slice(f, js.indexOf('const [cols, rows] = calc();', f));
  assert.ok(/if \(hiddenBox\(\)\)\s*\{/.test(head), 'fit() 开头要有隐藏分支，否则停泊时照样 reflow + term.resize');
  assert.ok(/pendingRefit\s*=\s*true/.test(head) && /tryOpen\(\);/.test(head),
    '隐藏分支要攒下补量需求并仍允许开会话（刷新恢复是「开完窗再最小化」，见 desktop.js:874）');
  assert.ok(!/calc\(\)/.test(head), '隐藏分支里不许出现 calc()：量尺一跑就会把 25 列发给 PTY');
  assert.ok(/pendingRefit\s*=\s*false;\s*resizedOnce\s*=\s*false/.test(js),
    '归队那一趟要把 resizedOnce 复位走同步生效，不能再等 150ms 稳定窗');
  assert.ok(/MutationObserver/.test(js) && /attributeFilter: \['data-state'/.test(js),
    '要盯 .window[data-state]（wm.js:91）：槽位宽与归队宽相等时 ResizeObserver 不会触发');
}

/* ---- ⑦ 备屏/应用窗期间不许把旧帧挂在画面上方 ---------------------------- */
{
  const js = jsOf('term.js');
  const m = /function shownHist\(\)\s*\{([^}]*)\}/.exec(js);
  assert.ok(m, '缺 shownHist()：备屏（screen.alt）与应用窗命令在跑（canaryArmed）期间，回滚区必须归零');
  assert.ok(/screen\.alt/.test(m[1]) && /canaryArmed/.test(m[1]), 'shownHist() 要同时认这两把锁，少一把就还会露旧帧');
  assert.ok(/total:\s*shownHist\(\)/.test(js), 'viewGeom().total 必须吃 shownHist()——虚拟窗口与垫高都由它算');
  const uses = [...js.matchAll(/const hist = (shownHist\(\)|screen\.scrollback\.length);/g)].map((x) => x[1]);
  assert.deepEqual(uses, ['shownHist()', 'shownHist()', 'shownHist()'],
    `DOM 映射那三处（lineElFor / scrollToHit / render）都得换成 shownHist()，实际读到 ${uses.join(' / ')}`);
  assert.ok(/shown:\s*shownHist\(\)/.test(js) && /appRunning:\s*canaryArmed/.test(js),
    '体检面要同时报 shown 与 appRunning，否则复测无法区分「模型有历史」与「画面该露历史」');
}

console.log('term_geometry: 7 组不变量全绿（量尺不参与滚动 / 字宽除掉缩放 / 字号落整像素 / 屏幕行等高 / 无历史不滚 / 停泊不改行列 / 备屏不露旧帧）');
