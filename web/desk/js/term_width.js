/* ============================================================================
   edesk v2 · term_width.js —— 单元格宽度（2026-11-13 批〇四 B1）。

   为什么从 term.js 里拆出来单独一个文件：这条判据的真假**只在渲染机说了算**。
   字宽探针实测出两件互相打脸的事：
     · 本机 Windows 的 monospace 通用族落到 NSimSun，│ ─ ┌ └ · × ○ ● ★ → ⚠ 这类
       UAX#11「ambiguous width」字符每个都占满 1em = **2 个半角格**；
     · 部署机 WSL 是 monospace→DejaVu Sans Mono（0.602em）+ 汉字→Noto Sans Mono CJK
       （1.000em），比值 1.661 ≠ 2，同批字符又按**半角**画。
   一张静态表在两台机上必然有一台是错的（原表判 ambiguous 一律 1 格，本机每台行
   右边缘因此每出现一个符号漂 1 列，20 连排漂 40 列——制表符 ls/tree/htop 满屏都是）。
   所以这里改成**读字形，不读表**：静态表只保留 UAX#11 Wide/Fullwidth 硬宽区间，
   ambiguous 候选集在真语境里一次性量过，量到几格就判几格。

   口径三条：
     ① 参照量是同行同上下文的 'M'（等宽基线），比值 ≥1.5 判 2 格。比值不随字号变，
        所以 B4 切字号不需要重量。
     ② 量不到（无 DOM／零尺寸页／探针没装）→ 一律回 1 格＝**沿用改造前的静态表口径**，
        并且在 state() 里如实标 probed=false。不许把「没量到」当成「量到是窄的」。
     ③ 宽字符的 `.t-wide{width:2ch}` 折算在部署机是承重墙、本机是保险丝，两段都必须
        留着（探针报告 §0.6）——本模块只决定「几格」，格子的像素宽仍归 CSS 管（W-0）。
   -------------------------------------------------------------------------- */

/* UAX#11 Wide / Fullwidth 主区间：够用的启发式，不做全表（与原 term.js 一致）。 */
export function staticWide(cp) {
  return ((cp >= 0x1100 && cp <= 0x115F)      //  Hangul Jamo 初声
    || (cp >= 0x2e80 && cp <= 0xa4cf && cp !== 0x303f) // CJK 部首/假名/汉字/注音
    || (cp >= 0xac00 && cp <= 0xd7a3)          //  Hangul 音节
    || (cp >= 0xf900 && cp <= 0xfaff)          //  CJK 兼容表意
    || (cp >= 0xfe30 && cp <= 0xfe6f)          //  CJK 兼容标点/小写形式
    || (cp >= 0xff00 && cp <= 0xff60)          //  全角形式
    || (cp >= 0xffe0 && cp <= 0xffe6)          //  全角标点/人民币符
    /* 2026-12-12 SparkPlayer 📁 对齐：静态表当年只收到 BMP，星面（>U+FFFF）整片漏了。
       term.js 的 cellWidth() 认这批两格，于是 emoji 在 DOM 占 15.6px、在网格只推进
       7.8px（一格）——内联流累加之下，同一行里 emoji 之后的所有内容（含 ratatui 用
       绝对定位画的右框线）整体右漂一格。应用侧实测（抓 sparkplayer 的 PTY 字节流）：
       框线在 col1、📁 在 col4、下一格内容用 `ESC[12;6H` 摆到 col6，即 ratatui 给
       📁 记了两列。区间取值与 term.js:cellWidth 逐条一致，两张表不许再各说各话
       （回归：tests/js/term_width_emoji.test.mjs）。 */
    || (cp >= 0x1b000 && cp <= 0x1b2ff)        //  汉字天地 / 假名补充（星面）
    || (cp >= 0x1f200 && cp <= 0x1f251)        //  中日韩带圈字母补充
    || (cp >= 0x1f300 && cp <= 0x1faff)        //  emoji：📁 🎵 😀（Emoji_Presentation）
    || (cp >= 0x20000 && cp <= 0x3fffd)) ? 2 : 1;
}

/* ambiguous 候选区间：只收「终端真会出现、且各字体判宽判窄不一致」的那几块。
   收多收少不影响结论对错（判定来自实测），只影响要不要量这一格。 */
const AMBIGUOUS_RANGES = [
  [0x00a1, 0x00bf], [0x00d7, 0x00d7], [0x00f7, 0x00f7],   // Latin-1 标点/运算
  [0x2010, 0x2027], [0x2030, 0x205e],                    // 通用标点：— … ‰ ※
  [0x2190, 0x21ff],                                      // 箭头
  [0x2300, 0x23ff],                                      // 杂项技术符号
  [0x2500, 0x257f],                                      // 盒符（制表线）
  [0x2580, 0x259f],                                      // 块元素
  [0x25a0, 0x25ff],                                      // 几何图形：■ ▲ ○ ● ▶ ◇
  [0x2600, 0x26ff],                                      // 杂项符号：★ ☀ ⚠
  [0x2700, 0x27bf],                                      // 装饰符号
  [0x2b00, 0x2bff],                                      // 杂项符号与箭头
  [0x3000, 0x303e],                                      // CJK 符号与标点（〿之后由硬宽接管）
];

const REF_CHAR = 'M';       // 等宽基线：与 .term__out 同族同字号
const REPS = 8;             // 连排压次像素噪声：宽度差除以个数
const WIDE_RATIO = 1.5;     // adv(ch) / adv('M') ≥ 1.5 ⇒ 这字形实际占两格

let hostEl = null;          // 量测语境：真实 .term__out（继承它的字体）
let ctxKey = '';            // 当前语境键：fontFamily + letterSpacing
let wideSet = null;         // 该语境下实测为 2 格的 ambiguous 码位集
let probed = false;         // 上一轮是否真的量到了（false＝回退到静态口径）

function styleOf(el) {
  return (typeof getComputedStyle === 'function') ? getComputedStyle(el) : null;
}

function buildProbeSpan() {
  const s = document.createElement('span');
  // 只覆盖 letter-spacing：它与字形 advance 无关却会进 offsetWidth，归零最干净。
  // 位置移出布局流但保持可量（display 不能是 none，否则读数为 0）。
  s.setAttribute('aria-hidden', 'true');
  s.style.cssText = 'position:absolute;left:-10000px;top:0;visibility:hidden;'
    + 'white-space:pre;letter-spacing:normal;font-variant-ligatures:none';
  return s;
}

/** 在 hostEl 的真语境里量一批字符串的 advance（px）。一次 append、一次布局、逐条读。 */
function measureAll(strs) {
  const frag = document.createDocumentFragment();
  const spans = strs.map((t) => {
    const s = buildProbeSpan();
    s.textContent = t;
    frag.append(s);
    return s;
  });
  hostEl.append(frag);
  const px = spans.map((s) => s.getBoundingClientRect().width);
  spans.forEach((s) => s.remove());
  return px;
}

/** 判定核：给一个「码位 → 像素 advance」的量宽函数，产出该语境的 2 格码位集。
    与 DOM 解耦，所以同一套判定能在 tests/js 里用合成字体钉死（NSimSun 全宽、
    DejaVu 全窄、以及「只有盒符宽」的第三种字体）。 */
export function applyWidthContext(key, advanceOf) {
  const set = new Set();
  let ok = false;
  if (typeof advanceOf === 'function') {
    const ref = Number(advanceOf(REF_CHAR.codePointAt(0)));
    if (ref > 0) {
      ok = true;
      for (const [lo, hi] of AMBIGUOUS_RANGES) {
        for (let cp = lo; cp <= hi; cp += 1) {
          if (staticWide(cp) === 2) continue;
          const adv = Number(advanceOf(cp));
          if (adv > 0 && adv / ref >= WIDE_RATIO) set.add(cp);
        }
      }
    }
  }
  ctxKey = key;
  wideSet = set;
  probed = ok;
  return ok;
}

/** 装探针：hostEl 必须是渲染终端文本的那个元素（.term__out），字体从它继承。 */
export function installWidthProbe(el) {
  if (!el || typeof document === 'undefined') return false;
  const cs = styleOf(el);
  if (!cs) return false;
  const key = `${cs.fontFamily}|${cs.letterSpacing}`;
  if (key === ctxKey && probed) return true;
  const cps = [];
  for (const [lo, hi] of AMBIGUOUS_RANGES) {
    for (let cp = lo; cp <= hi; cp += 1) if (staticWide(cp) === 1) cps.push(cp);
  }
  const texts = [REF_CHAR, REF_CHAR.repeat(REPS)];
  for (const cp of cps) texts.push(String.fromCodePoint(cp), String.fromCodePoint(cp).repeat(REPS));
  hostEl = el;
  const px = measureAll(texts);
  const slot = new Map(cps.map((cp, i) => [cp, 2 + i * 2]));
  // 单份读数里含一次「尾部字距/盒模型」偏置，用 (n份 − 1份)/(n−1) 消掉。
  const per = (one, many) => (many > 0 && one >= 0 ? (many - one) / (REPS - 1) : 0);
  const refAdv = per(px[0], px[1]);
  const advOf = (cp) => {
    const i = slot.get(cp);
    return i === undefined ? refAdv : per(px[i], px[i + 1]);
  };
  const ok = applyWidthContext(key, advOf);
  if (!ok) { hostEl = null; ctxKey = ''; }    // 零尺寸页：别把「没量到」记成「量到过」
  return ok;
}

/** 语境变了（换主题/换字体/实例销毁）就把量测结果作废，下次调用重新量。 */
export function resetWidthProbe() {
  hostEl = null;
  ctxKey = '';
  wideSet = null;
  probed = false;
}

export function widthProbeState() {
  return { probed, ctxKey, wideCount: wideSet ? wideSet.size : 0 };
}

/** 码位 → 占几格。term.js 的 put/lineSegments/光标几何都走这一个口径。 */
export function chWidth(cp) {
  const hard = staticWide(cp);
  if (hard === 2) return 2;
  if (!probed || !wideSet) return 1;
  return wideSet.has(cp) ? 2 : 1;
}
