/* ============================================================================
   edesk v2 · term.js — 「终端」App（2026-09-26 批十五，设计稿 v2 §3）。

   后端早已就绪（api/terminal.py：term.open/attach/input/resize/close 帧，
   admin-only，审计，登出收割；POSIX=真 PTY，Windows 开发机=exec 后端逐行
   真执行宿主 shell，批十八）。本文件补前端：
   零依赖最小 ANSI 仿真器——屏幕缓冲 + 增量解析器，范围按「日常 shell 全活、
   全屏 TUI 不承诺」：C0 / CSI 光标·擦除·SGR(16色，256/真彩就近降级) /
   ED·EL·IL·DL·DCH·ICH·ECH / 滚动区 / ?1049 备屏 / 其余私有序列静默吞。

   纪律（W-0）：16 色板全部由 components.css 的 .t-fg-N/.t-bg-N 类供给，
   JS 不写任何颜色字面量；256 色降级映射用的 RGB 也是从渲染后探针
   getComputedStyle 读回来的——CSS 是唯一真色源。
   零 innerHTML：行渲染 = textContent span 段合并；游标覆盖层只内联几何。
   -------------------------------------------------------------------------- */

import * as conn from './conn.js';
import { h, SYM } from './dom.js';
import { icon } from './icons.js';
import { askConfirm } from './confirm.js';
import { createEchoFilter } from './term_echo.js';
import { planPaste, pasteAskText } from './term_paste.js';
import { createImeGate } from './term_ime.js';
import { chWidth, installWidthProbe, widthProbeState } from './term_width.js';
import { onElySettings, whenElyLookSettled } from './ely-settings.js';
import {
  SCROLL_MAX, attrKeyOf, blankLine, lineSegments, reflowGrid,
} from './term_reflow.js';
import { findHits, hitsByLine, splitSegments, step } from './term_search.js';
import { windowFor, spacersFor, rowTop, centerOn } from './virt_list.js';
import { fitScaleFor } from './term_fit.js';

const TAB = 8;

/* 这里是零依赖 DOM 渲染器，没有 xterm.js 的 customGlyphs：行宽由每个字形的 advance
   累加，浏览器对非 ASCII 逐字回退，回退字体的 advance 并不等于网格（CJK 实测
   12.8px、emoji 📁 实测 17.85px，而两格是 2×7.8=15.6px）。宽字符少画 2.8px、
   emoji 多画 2.25px，整行随之缩短/撑宽，竖框线就一段一段左右错开。
   修法：ASCII 交给测得 0.6em 的等宽主字体保持文字流；其余每个码点按 unicode-width
   包进整数格宽盒——CJK/全角/假名/韩文/emoji 两格，PUA/Nerd 图标及符号一格。盒子
   宽度钉死，字形再离谱也推不动后面的内容。 */
function cellWidth(cp) {
  if (cp === 0x200b || cp === 0x200c || cp === 0x200d || cp === 0xfeff) return 0;
  if (cp < 0x20 || (cp >= 0x7f && cp < 0xa0)) return 0;
  if ((cp >= 0x0300 && cp <= 0x036f) || (cp >= 0x1ab0 && cp <= 0x1aff)
    || (cp >= 0x1dc0 && cp <= 0x1dff) || (cp >= 0x20d0 && cp <= 0x20ff)
    || (cp >= 0xfe00 && cp <= 0xfe0f) || (cp >= 0xfe20 && cp <= 0xfe2f)) return 0;
  if ((cp >= 0x1100 && cp <= 0x115f) || cp === 0x2329 || cp === 0x232a
    || (cp >= 0x2e80 && cp <= 0x303e) || (cp >= 0x3041 && cp <= 0x33ff)
    || (cp >= 0x3400 && cp <= 0x4dbf) || (cp >= 0x4e00 && cp <= 0x9fff)
    || (cp >= 0xa000 && cp <= 0xa4cf) || (cp >= 0xa960 && cp <= 0xa97f)
    || (cp >= 0xac00 && cp <= 0xd7a3) || (cp >= 0xf900 && cp <= 0xfaff)
    || (cp >= 0xfe10 && cp <= 0xfe19) || (cp >= 0xfe30 && cp <= 0xfe6f)
    || (cp >= 0xff00 && cp <= 0xff60) || (cp >= 0xffe0 && cp <= 0xffe6)
    || (cp >= 0x1b000 && cp <= 0x1b2ff) || (cp >= 0x1f200 && cp <= 0x1f251)
    || (cp >= 0x1f300 && cp <= 0x1faff) || (cp >= 0x20000 && cp <= 0x3fffd)) return 2;
  return 1;
}
/* 字体栈的头一位是**主题包给的网格脸**（--term-font-grid，见 assets/themes/<id>/theme.json
   与 scripts/gen_theme_package.py）：那张脸是把回退字体按 size-adjust 放大到「与主字体同格」
   的同一份 woff2，于是 ─ │ █ 这类按格画线的字形正好铺满一格、竖线跨行连成一条。
   包没挂时 var() 退到原来的 "LD Term Glyphs"（系统 local 字体），观感与旧稿一致。
   中文回退 --term-font-cjk 放在系统那串之后、monospace 之前：主字体缺 CJK 字形时
   由它接住（Monocraft 一个中文字都没有），而 Nerd Font 图标仍优先走 local 那两支。 */
const CELL_FONT = 'var(--term-font-grid, "LD Term Glyphs"), "Cascadia Mono", "Cascadia Code", "Consolas", "SF Mono", "Menlo", "Monaco", "DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono", "Symbols Nerd Font Mono", "Symbols Nerd Font", "LD Term Symbols", "Segoe UI Symbol", "Noto Sans Symbols 2", var(--term-font-cjk, var(--font-cjk, sans-serif)), monospace';
/* 连字关掉要用逐项值而不是 `none`：逐项值里能一并写 no-contextual（calt）。
   Monocraft 的 GSUB 只有 ccmp+liga，`none` 就够；回退进来的 Sarasa 带着 calt，
   只写 none 时 contextual 仍开着，框线序列有被换形的可能。开连字的开关
   （term-full.css:257 `font-variant-ligatures: normal`）照旧能整体放开。 */
const NO_LIGATURES = 'no-common-ligatures no-discretionary-ligatures no-historical-ligatures no-contextual';
/* @font-face 只接管上面那批码位：主字体缺字形时不再落到 CJK 全角字形，宽度探针
   量到的也是窄字形（1 格），TUI 程序按 1 格排的框线就和网格一致了。等宽字体都不
   收的符号（⏸ ✦ ➤ 之类）走第二段符号字体，size-adjust 把它的 1em advance 压到
   0.6em，探针同样只算一格；字形只在这些码位上使用，不影响正文与中文。 */
/* 页面 CSP 是 style-src 'self'，<style> 和 style 属性都会被拦；样式只能走 CSSOM：
   构造样式表塞进 adoptedStyleSheets（Chrome/Edge 73+），老一点的浏览器再把规则
   insertRule 进同源样式表。两条路都不算「内联样式」，不会触发 CSP 违规。 */
const GLYPH_RULES = [
  `@font-face {
    font-family: "LD Term Glyphs";
    src: local("Cascadia Mono"), local("Cascadia Code"), local("Consolas"), local("SF Mono"), local("Menlo"), local("Monaco"), local("DejaVu Sans Mono"), local("Liberation Mono"), local("Noto Sans Mono"), local("Symbols Nerd Font Mono"), local("Symbols Nerd Font");
    unicode-range: U+00B1, U+00B7, U+00D7, U+2014, U+2022, U+2026, U+2039-203A, U+2190-21FF, U+2212, U+2248, U+23F8-23FA, U+2500-259F, U+25A0-25FA, U+25FF, U+2605-2606, U+266A-266C, U+2726, U+2736, U+27A4, U+2800-28FF, U+2900-297F, U+E000-F8FF;
  }`,
  `@font-face {
    font-family: "LD Term Symbols";
    src: local("Segoe UI Symbol"), local("Apple Symbols"), local("Noto Sans Symbols 2"), local("DejaVu Sans");
    size-adjust: 60%;
    unicode-range: U+00B1, U+00B7, U+00D7, U+2014, U+2022, U+2026, U+2039-203A, U+2190-21FF, U+2212, U+2248, U+23F8-23FA, U+2500-259F, U+25A0-25FA, U+25FF, U+2605-2606, U+266A-266C, U+2726, U+2736, U+27A4, U+2800-28FF, U+2900-297F, U+E000-F8FF;
  }`,
  `.term .term__out.term__out--glyphfix {
    font-family: var(--term-font-grid, "LD Term Glyphs"), "LD Term Glyphs", "LD Term Symbols", var(--term-font, var(--font-mono, monospace)), var(--term-font-cjk, var(--font-cjk, monospace));
    letter-spacing: normal;
    font-kerning: none;
    font-variant-ligatures: ${NO_LIGATURES};
  }`,
  `.term__out .t-cell {
    display: inline-block;
    width: var(--term-cw, 1ch);
    font-family: ${CELL_FONT};
    font-style: normal;
    letter-spacing: 0;
    font-kerning: none;
    font-variant-ligatures: ${NO_LIGATURES};
    text-align: center;
  }`,
  /* 宽字符盒恒 2 格。CJK 字形本身 13px（实测 advance 12.8px），只加两侧留白，
     字号不动；emoji 的彩色字体 advance 实测 1.37em（13px 下 17.85px），比两格
     15.6px 还宽，按比例缩到 0.874em 才能完整落在盒内。 */
  `.term .term__out.term__out--glyphfix .t-wide {
    display: inline-block;
    width: calc(var(--term-cw, 1ch) * 2);
    overflow: hidden;
    text-align: center;
    font-style: normal;
    letter-spacing: 0;
    font-kerning: none;
    font-variant-ligatures: ${NO_LIGATURES};
  }`,
  `.term .term__out.term__out--glyphfix .t-wide.t-emoji {
    font-size: 0.874em;
  }`,
  /* 宽字符的第二格只占位不画字：宽度归零，否则补位空格会把整行再撑宽一格。 */
  `.term .term__out.term__out--glyphfix .t-fill {
    display: inline-block;
    width: 0;
    overflow: hidden;
    font-size: 0;
    line-height: 0;
  }`,
];
const GLYPH_CSS = GLYPH_RULES.join('\n');
let glyphSheet = null;
function installGlyphCss() {
  if (typeof document === 'undefined') return;
  if (!glyphSheet) {
    try {
      if (typeof CSSStyleSheet === 'function' && 'replaceSync' in CSSStyleSheet.prototype) {
        glyphSheet = new CSSStyleSheet();
        glyphSheet.replaceSync(GLYPH_CSS);
      }
    } catch { glyphSheet = null; }
  }
  if (glyphSheet && 'adoptedStyleSheets' in document) {
    try {
      if (!document.adoptedStyleSheets.includes(glyphSheet)) {
        document.adoptedStyleSheets = [...document.adoptedStyleSheets, glyphSheet];
      }
      if (document.adoptedStyleSheets.includes(glyphSheet)) return;
    } catch { /* 交给下面的 insertRule 降级 */ }
  }
  /* 降级：往同源样式表尾部逐条 insertRule（CSSOM，不受 style-src 限制）。 */
  const sheets = document.styleSheets;
  for (let i = 0; i < sheets.length; i += 1) {
    const target = sheets[i];
    try {
      const rules = target.cssRules;
      let installed = false;
      for (let j = 0; j < rules.length; j += 1) {
        if (String(rules[j].cssText).includes('term__out--glyphfix')) { installed = true; break; }
      }
      if (installed) return;
      for (const rule of GLYPH_RULES) target.insertRule(rule, target.cssRules.length);
      return;
    } catch { /* 跨域样式表读不到 cssRules，换下一张 */ }
  }
}
installGlyphCss();

/* 批册②：终端实例可以有两个（独立 App 窗 + 编辑器底部面板内嵌）。document 捕获层的
   键入兜底是「焦点不在任何可编辑控件时把键喂给 PTY」——两个实例都听同一个 document，
   不加认领就会一份键入喂两路、开两个会话（会话池就 max_sessions 那么几只，直接吃掉
   一大截配额）。
   口径：谁被点过／被 activate／被注入，谁认领键入权；同一时刻只有一个实例吃捕获键。 */
let activeTerm = null;

/* ---- 屏幕缓冲 + 解析器：与 DOM 无关，可独立心智演练 ---------------------- */
class Screen {
  constructor(cols, rows) {
    this.resize(cols, rows);
    this.scrollTop = 0;
    this.scrollBottom = this.rows - 1;
    this.saved = null;          // CSI s / ESC 8
    this.alt = null;            // ?1049 备屏快照
    this.scrollback = [];       // 被卷出的行（段数组）
    this.scrollDirty = false;
    this.wrapPending = false;
    this.autoWrap = true;
    this.cursorVisible = true;
    this.bracketedPaste = false;   // ?2004h/l：前台程序声明能吃括号粘贴（B8）
    this.st = 'g';
    this.csiParams = '';
    this.csiPriv = '';
    this.defAttrs = blankAttr();
    this.cur = this.defAttrs;
    this.dirty = true;
  }

  resize(cols, rows) {
    this.cols = Math.max(2, cols | 0);
    this.rows = Math.max(2, rows | 0);
    const grid = [];
    for (let y = 0; y < this.rows; y += 1) grid.push(blankLine(this.cols));
    this.grid = grid;
    this.x = 0;
    this.y = 0;
    this.scrollTop = 0;
    this.scrollBottom = this.rows - 1;
    this.dirty = true;
  }

  /** 保内容重排（窗口拖拽缩放时）。批〇三 B2：判据「拖窄后历史行重排，无半字符无错位」。 */
  reflow(cols, rows) {
    const newCols = Math.max(2, cols | 0);
    const newRows = Math.max(2, rows | 0);
    /* 备屏（TUI）那一份快照必须跟着重排：不然退出备屏时旧列数的行直接盖回主屏，
       主屏历史就在那一刻错位。程序自己会因 SIGWINCH 重画备屏，但主屏滚出去的历史救不回来。 */
    if (this.alt) {
      const a = reflowGrid(this.alt.grid, this.alt.scrollback || [], this.alt.x, this.alt.y,
        this.cols, newCols, newRows);
      this.alt.grid = a.grid;
      if (this.alt.scrollback) this.alt.scrollback = a.scrollback;
      this.alt.x = a.x;
      this.alt.y = a.y;
      this.alt.scrollTop = 0;
      this.alt.scrollBottom = newRows - 1;
    }
    const m = reflowGrid(this.grid, this.scrollback, this.x, this.y, this.cols, newCols, newRows);
    this.grid = m.grid;
    this.scrollback = m.scrollback;
    this.x = m.x;
    this.y = m.y;
    this.cols = newCols;
    this.rows = newRows;
    this.scrollTop = 0;
    this.scrollBottom = newRows - 1;
    this.wrapPending = false;
    this.scrollDirty = true;
    this.dirty = true;
  }

  attrKey(a) { return attrKeyOf(a); }

  put(ch) {
    const a = { ...this.cur };
    const w = chWidth(ch.codePointAt(0));
    // 宽字符（中日韩/全角）在屏幕上占两格：只写一格的话 DOM 行宽会超出 cols×cw，
    // 于是浏览器再折一次行 → 网格比行数高 → 容器出滚动条、每帧贴底 → 提示符往上爬。
    if (w === 2 && this.x + 1 >= this.cols) {
      this.grid[this.y][this.cols - 1] = [' ', null];
      if (!this.autoWrap) { this.dirty = true; return; }   // 关了自动换行：整字没地方放，只能不吃
      /* 批〇三 B2：旧口径到这里就 return，宽字符**被吞掉**（末格只剩一格，宁可少一个字
         也不摆半个）——游标是靠显式 CSI 摆到末列时才会走到这条路（vim/`printf` 排表格
         都会），少一个字比折行更难查。现在整字挪到下一行行首：cols 恒 ≥2，必定放得下。 */
      this.x = 0;
      this.lineDown();
    }
    this.grid[this.y][this.x] = [ch, this.attrKey(a) ? a : null];
    if (w === 2) this.grid[this.y][this.x + 1] = [' ', null];
    if (this.x + w >= this.cols) {
      this.wrapPending = this.autoWrap;
      this.x = this.cols - 1;
      return;
    }
    this.x += w;
  }

  newline(scrollDown = true) {
    this.wrapPending = false;
    if (scrollDown) this.lineDown();
  }

  lineDown() {
    if (this.y === this.scrollBottom) this.scrollUp(1);
    else if (this.y < this.rows - 1) this.y += 1;
  }

  lineUp() {
    if (this.y === this.scrollTop) this.scrollDown(1);
    else if (this.y > 0) this.y -= 1;
  }

  scrollUp(n = 1) {
    const { scrollTop: top, scrollBottom: bot } = this;
    for (let i = 0; i < n; i += 1) {
      const gone = this.grid.splice(top, 1)[0];
      this.grid.splice(bot, 0, blankLine(this.cols));
      if (top === 0 && bot === this.rows - 1 && !this.alt) {
        this.scrollback.push(lineSegments(gone));
        if (this.scrollback.length > SCROLL_MAX) this.scrollback.splice(0, this.scrollback.length - SCROLL_MAX);
        this.scrollDirty = true;
      }
    }
    this.dirty = true;
  }

  scrollDown(n = 1) {
    const { scrollTop: top, scrollBottom: bot } = this;
    for (let i = 0; i < n; i += 1) {
      this.grid.splice(bot, 0, blankLine(this.cols));
      this.grid.splice(top, 1);
    }
    this.dirty = true;
  }

  /* ---- 解析器：逐字符状态机 --------------------------------------------- */
  feed(str) {
    for (const ch of str) this.step(ch.codePointAt(0));
    this.dirty = true;
  }

  step(c) {
    if (this.st === 'osc') {
      if (c === 0x07) this.st = 'g';
      else if (c === 0x1b) this.st = 'oscesc';
      return;
    }
    if (this.st === 'oscesc') { this.st = c === 0x5c ? 'g' : 'osc'; return; }
    if (this.st === 'esc') return this.esc(c);
    if (this.st === 'csi') return this.csi(c);
    if (this.st === 'paren') { this.st = 'g'; return; }
    // ground
    if (c === 0x1b) { this.st = 'esc'; return; }
    if (c === 0x07) return;                       // BEL：忽略
    if (c === 0x08) { this.wrapPending = false; this.x = Math.max(0, this.x - 1); return; }
    if (c === 0x09) { this.wrapPending = false; this.x = Math.min(this.cols - 1, (Math.floor(this.x / TAB) + 1) * TAB); return; }
    if (c === 0x0a || c === 0x0b || c === 0x0c) { this.newline(true); return; }
    if (c === 0x0d) { this.wrapPending = false; this.x = 0; return; }
    if (c < 0x20) return;                         // 其余 C0：吞
    if (this.wrapPending && this.autoWrap) { this.x = 0; this.lineDown(); this.wrapPending = false; }
    this.put(String.fromCodePoint(c));
  }

  esc(c) {
    this.st = 'g';
    switch (c) {
      case 0x5b: this.st = 'csi'; this.csiParams = ''; this.csiPriv = ''; return;
      case 0x5d: this.st = 'osc'; return;         // OSC：吃到 BEL/ST，不渲染
      case 0x28: case 0x29: this.st = 'paren'; return;
      case 0x37: this.saved = { x: this.x, y: this.y, cur: { ...this.cur } }; return; // ESC 7
      case 0x38: if (this.saved) { ({ x: this.x, y: this.y } = this.saved); this.cur = { ...this.saved.cur }; } return; // ESC 8
      case 0x44: this.lineDown(); return;         // IND
      case 0x4d: this.lineUp(); return;           // RI
      case 0x45: this.x = 0; this.lineDown(); return; // NEL
      case 0x63: this.reset(); return;            // RIS
      default: return;                            // =>, >, 其余：吞
    }
  }

  csi(c) {
    if ((c >= 0x30 && c <= 0x3f) || (c >= 0x20 && c <= 0x2f)) {
      if (this.csiParams.length === 0 && (c === 0x3f || c === 0x3e)) this.csiPriv = String.fromCharCode(c);
      else this.csiParams += String.fromCharCode(c);
      return;
    }
    this.st = 'g';
    this.dispatch(String.fromCharCode(c));
  }

  params() {
    return this.csiParams.split(/[;:]/).map((p) => (p === '' ? 0 : Number(p) || 0));
  }

  dispatch(final) {
    const raw = this.csiParams;
    const P = this.params();
    // 移动类参数：空或 0 均按 1（xterm 口径）；模式类用 num0 原样取
    const num = (i, d = 1) => ((raw === '' || P[i] === undefined || P[i] === 0) ? d : P[i]);
    const num0 = (i) => ((raw === '' || P[i] === undefined) ? 0 : P[i]);
    switch (final) {
      case 'A': this.y = Math.max(this.scrollTop, this.y - num(0)); this.wrapPending = false; break;
      case 'B': this.y = Math.min(this.scrollBottom, this.y + num(0)); this.wrapPending = false; break;
      case 'C': this.x = Math.min(this.cols - 1, this.x + num(0)); this.wrapPending = false; break;
      case 'D': this.x = Math.max(0, this.x - num(0)); this.wrapPending = false; break;
      case 'E': this.y = Math.min(this.scrollBottom, this.y + num(0)); this.x = 0; this.wrapPending = false; break;
      case 'F': this.y = Math.max(this.scrollTop, this.y - num(0)); this.x = 0; this.wrapPending = false; break;
      case 'G': case '`': this.x = Math.min(this.cols - 1, Math.max(0, num(0) - 1)); this.wrapPending = false; break;
      case 'd': this.y = Math.min(this.rows - 1, Math.max(0, num(0) - 1)); this.wrapPending = false; break;
      case 'H': case 'f':
        this.y = Math.min(this.rows - 1, Math.max(0, (raw === '' ? 1 : (P[0] || 1)) - 1));
        this.x = Math.min(this.cols - 1, Math.max(0, (P[1] || 1) - 1));
        this.wrapPending = false;
        break;
      case 'J': this.eraseDisplay(num0(0)); break;
      case 'K': this.eraseLine(num0(0)); break;
      case 'L': for (let i = 0; i < num(0); i += 1) { this.grid.splice(this.y, 0, blankLine(this.cols)); this.grid.splice(this.scrollBottom + 1, 1); } break;
      case 'M': for (let i = 0; i < num(0); i += 1) { this.grid.splice(this.scrollBottom + 1, 0, blankLine(this.cols)); this.grid.splice(this.y, 1); } break;
      case 'P': case '@': case 'X': {
        const n = num(0);
        const line = this.grid[this.y];
        if (final === 'P') { line.splice(this.x, n); while (line.length < this.cols) line.push([' ', null]); }
        else if (final === '@') { const ins = Array.from({ length: n }, () => [' ', null]); line.splice(this.x, 0, ...ins); line.length = this.cols; }
        else for (let i = this.x; i < Math.min(this.cols, this.x + n); i += 1) line[i] = [' ', null];
        break;
      }
      case 'r': {
        // DECSTBM 参数是 1 基行号，缺省/0 = 全屏
        const t = P[0] === undefined || P[0] === 0 ? 1 : P[0];
        const b = P[1] === undefined || P[1] === 0 ? this.rows : P[1];
        this.scrollTop = Math.max(0, t - 1);
        this.scrollBottom = Math.min(this.rows - 1, b - 1);
        if (this.scrollTop >= this.scrollBottom) { this.scrollTop = 0; this.scrollBottom = this.rows - 1; }
        this.x = 0; this.y = this.scrollTop;
        break;
      }
      case 'S': this.scrollUp(num(0)); break;
      case 'T': this.scrollDown(num(0)); break;
      case 's': this.saved = { x: this.x, y: this.y, cur: { ...this.cur } }; break;
      case 'u': if (this.saved) { ({ x: this.x, y: this.y } = this.saved); this.cur = { ...this.saved.cur }; } break;
      case 'm': this.sgr(raw); break;
      case 'n':
        // DSR 光标位置上报：`\x1b[6n` 问「光标在哪」，回 `\x1b[行;列R`（1 基）。
        // 不回话，tcell/wtfutil 这类「先把光标顶到右下角再问位置」的程序就永远
        // 卡在等回话那一步（2026-12-05 真 PTY 取证：wtfutil 最后一帧正是 ESC[6n）。
        if (num0(0) === 6 && this.respond) this.respond(`\x1b[${this.y + 1};${this.x + 1}R`);
        break;
      case 'h': case 'l': this.mode(final === 'h'); break;
      default: break;                             // 其余：静默吞
    }
    this.dirty = true;
  }

  mode(on) {
    const priv = this.csiPriv === '?';
    const codes = this.params();
    for (const c0 of codes) {
      if (!priv) { if (c0 === 7) this.autoWrap = on; continue; }
      if (c0 === 7) this.autoWrap = on;
      else if (c0 === 25) this.cursorVisible = on;
      else if (c0 === 1049 || c0 === 47 || c0 === 1047) this.altScreen(on, c0 === 1049);
      else if (c0 === 2004) this.bracketedPaste = on;
      // 其余私有模式（光标样式/鼠标上报…）：静默吞
    }
    this.dirty = true;
  }

  altScreen(on, clearScroll) {
    if (on) {
      if (this.alt) return;
      this.alt = {
        grid: this.grid, x: this.x, y: this.y,
        scrollTop: this.scrollTop, scrollBottom: this.scrollBottom,
        scrollback: clearScroll ? this.scrollback : null,
      };
      this.scrollback = clearScroll ? [] : this.scrollback;
      this.scrollDirty = true;
      this.resizeKeep(this.cols, this.rows);
    } else if (this.alt) {
      const a = this.alt;
      this.grid = a.grid; this.x = a.x; this.y = a.y;
      this.scrollTop = a.scrollTop; this.scrollBottom = a.scrollBottom;
      if (a.scrollback) { this.scrollback = a.scrollback; this.scrollDirty = true; }
      this.alt = null;
    }
  }

  resizeKeep(cols, rows) {
    this.grid = Array.from({ length: rows }, () => blankLine(cols));
    this.cols = cols; this.rows = rows;
    this.x = 0; this.y = 0;
    this.scrollTop = 0; this.scrollBottom = rows - 1;
    this.wrapPending = false;
  }

  /* SGR：参数字串按 `;` 分组，组内再按 `:` 拆子参数。
     旧实现吃 `split(/[;:]/)` 的平铺数组——`CSI 4:0m`（关下划线）被切成 [4,0]，
     先开下划线、紧接着被 `0` 整条复位，粗体与颜色一起丢；`4:3`（波浪线）的样式号
     还被当成一条独立代码丢掉。这是「缺功能还反噬」，比单纯没做更糟。 */
  sgr(raw) {
    if (raw === '') { this.cur = blankAttr(); return; }
    const a = { ...this.cur };
    const on = (s) => s !== 0;                       // 子参数缺省＝开；`4:0`/`1:0` 那种显式 0＝关
    const groups = raw.split(';')
      .map((g) => g.split(':').map((n) => (n === '' ? 0 : Number(n) || 0)));
    for (let i = 0; i < groups.length; i += 1) {
      const g = groups[i];
      const v = g[0];
      const sub = g.length > 1 ? g[1] : null;
      /* 256 色／真彩两种写法都要吃：`38;5;196`（分号式，散成三组）和
         `38:5:196`（冒号式，自成一组）。分号式跳过后面占掉的组。 */
      if (v === 38 || v === 48) {
        const tail = g.length > 2 ? g.slice(1) : null;
        const kind = tail ? tail[0] : (groups[i + 1] ? groups[i + 1][0] : null);
        if (kind === 5 || kind === 2) {
          const q = tail ? tail.slice(1)
            : [1, 2, 3, 4].map((k) => (groups[i + 1 + k] ? groups[i + 1 + k][0] : 0));
          const idx = kind === 5 ? clamp256(q[0] | 0) : clamp256(mapRGB(q[0] | 0, q[1] | 0, q[2] | 0));
          if (!tail) i += kind === 5 ? 2 : 4;
          if (v === 38) a.fg = idx; else a.bg = idx;
          continue;
        }
      }
      if (v === 0) { Object.assign(a, blankAttr()); continue; }
      if (v === 1) { a.bold = on(sub); continue; }
      if (v === 2) { a.dim = on(sub); continue; }
      if (v === 3) { a.italic = on(sub); continue; }
      if (v === 4) { a.ul = sub === null ? 1 : Math.min(5, Math.max(0, sub)); continue; }
      if (v === 7) { a.rev = on(sub); continue; }
      if (v === 8) { a.hidden = on(sub); continue; }
      if (v === 9) { a.strike = on(sub); continue; }
      if (v === 53) { a.over = on(sub); continue; }
      if (v === 22) { a.bold = false; a.dim = false; continue; }
      if (v === 23) { a.italic = false; continue; }
      if (v === 24) { a.ul = 0; continue; }
      if (v === 27) { a.rev = false; continue; }
      if (v === 28) { a.hidden = false; continue; }
      if (v === 29) { a.strike = false; continue; }
      if (v === 55) { a.over = false; continue; }
      if (v >= 30 && v <= 37) { a.fg = v - 30; continue; }
      if (v === 39) { a.fg = null; continue; }
      if (v >= 40 && v <= 47) { a.bg = v - 40; continue; }
      if (v === 49) { a.bg = null; continue; }
      if (v >= 90 && v <= 97) { a.fg = v - 90 + 8; continue; }
      if (v >= 100 && v <= 107) { a.bg = v - 100 + 8; continue; }
      /* 5/6（闪烁）与 21（老式双下划线）继续吞：闪烁属动效，MOTION 预算已满；
         21 各家口径不一（xterm=双下划线，别家=关粗体），宁可不接也不猜——
         双下划线走明确的 `4:2`。 */
    }
    this.cur = a;
  }

  eraseDisplay(mode) {
    if (mode === 0) {
      this.eraseLine(0);
      for (let y = this.y + 1; y < this.rows; y += 1) this.grid[y] = blankLine(this.cols);
    } else if (mode === 1) {
      this.eraseLine(1);
      for (let y = 0; y < this.y; y += 1) this.grid[y] = blankLine(this.cols);
    } else if (mode === 2 || mode === 3) {
      for (let y = 0; y < this.rows; y += 1) this.grid[y] = blankLine(this.cols);
      if (mode === 3) { this.scrollback = []; this.scrollDirty = true; }
    }
  }

  eraseLine(mode) {
    const line = this.grid[this.y];
    if (mode === 0) for (let x = this.x; x < this.cols; x += 1) line[x] = [' ', null];
    else if (mode === 1) for (let x = 0; x <= Math.min(this.x, this.cols - 1); x += 1) line[x] = [' ', null];
    else this.grid[this.y] = blankLine(this.cols);
  }

  reset() {
    this.resizeKeep(this.cols, this.rows);
    this.scrollback = [];
    this.scrollDirty = true;
    this.alt = null;
    this.cur = blankAttr();
    this.autoWrap = true;
    this.cursorVisible = true;
    this.bracketedPaste = false;   // 重置后不许留着上一段 ?2004h——程序若还要，会自己再发一次
  }
}

/* 格子样式的全部字段。`ul` 是**下划线样式号**不是布尔：0=无 1=单 2=双 3=波浪 4=点 5=虚线
   （SGR `4:n` 的 n，xterm/Kitty 同一套）。加字段必须同时动 term_reflow.js 的 attrKeyOf，
   否则合段键漏掉它，相邻不同样的格子会并成一坨、后半截样式静默丢失。 */
function blankAttr() {
  return {
    fg: null, bg: null, bold: false, dim: false, italic: false, hidden: false,
    strike: false, over: false, ul: 0, rev: false,
  };
}

/* 行的格↔段换算与重折（blankLine / lineSegments / reflowGrid）在 term_reflow.js：
   纯几何、不碰 DOM，才能用 node --test 把「不丢字 / 不劈半 / 游标跟行」钉死。
   单元格宽度在 term_width.js：硬宽区间查静态表，ambiguous 那批（│─┌└ · × ○ ● ★ → ⚠）
   在真语境里量字形定格数——一台机一张表必错，见该文件头注。 */

/* ---- 256 色令牌表探针：色值全在 CSS，JS 零色值 -------------------------
   批㊹（§7-Q3 用户批复「256 色表进 CSS 令牌，不破 W-0」）：以前 38;5;n 先经
   map256 降到 16 色，等于把程序的颜色谎报成房子色，fastfetch 那种 256 色条必然
   失真。现在 16..255 各有自己的令牌与 .t-fg-N/.t-bg-N 登记（components.css 末尾
   由 scripts/gen_term256.mjs 生成的表），SGR 直达槽位；只有真彩 38;2 仍就近映射，
   因为 1600 万色不可能各给一枚令牌。探针一次批量建 256 个隐藏 span，读完即拆：
   全部读数之间无 DOM 变更，样式只重算一次。 */
let paletteCache = null;
const rgbMemo = new Map();
function palette() {
  if (paletteCache) return paletteCache;
  const box = document.createElement('div');
  box.className = 't-palette';
  const spans = [];
  for (let i = 0; i < 256; i += 1) {
    const s = document.createElement('span');
    s.className = 't-probe';
    s.classList.add(`t-fg-${i}`);
    s.textContent = 'W';
    spans.push(s);
    box.append(s);
  }
  document.body.append(box);
  const list = spans.map((s) => {
    const m = /rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)/.exec(getComputedStyle(s).color) || [];
    return [Number(m[1] || 0), Number(m[2] || 0), Number(m[3] || 0)];
  });
  box.remove();
  paletteCache = list;
  return list;
}

function clamp256(i) { return Math.max(0, Math.min(255, i | 0)); }

// 字色主题/亮度切换会改变色板探针读数，缓存与就近映射表必须跟着失效
if (typeof MutationObserver !== 'undefined') {
  new MutationObserver(() => { paletteCache = null; rgbMemo.clear(); }).observe(
    document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-view'] });
}

/* 真彩 → 256 槽就近映射（加权亮度距离，键为打包 RGB，同色不重复算 256 次） */
function mapRGB(r, g, b) {
  const key = ((r << 16) | (g << 8) | b) >>> 0;
  const hit = rgbMemo.get(key);
  if (hit !== undefined) return hit;
  const pal = palette();
  let best = 7;
  let dist = Infinity;
  for (let i = 0; i < pal.length; i += 1) {
    const [pr, pg, pb] = pal[i];
    const d = (pr - r) ** 2 * 0.3 + (pg - g) ** 2 * 0.59 + (pb - b) ** 2 * 0.11;
    if (d < dist) { dist = d; best = i; }
  }
  rgbMemo.set(key, best);
  return best;
}

/* ---- App 窗本体 ----------------------------------------------------------- */
export function createTerminal(main, ctx) {
  /* 非 admin：◇ 整窗诚实，不演假终端（服务端也会回 term.error） */
  if (!ctx.isAdmin()) {
    const box = h('div.term.term--locked', {},
      h('p.notice.notice--readonly', { role: 'status' },
        h('span.notice__sym', {}, SYM.readonly),
        h('span.notice__text', {}, '终端以运行 edesk 服务的系统用户身份执行命令，仅 admin 可开。')));
    main.append(box);
    /* 批册③：内嵌实例（编辑器面板）拿的是同一张接口，只是全是死口——
       非 admin 本来就没有会话可喂，宿主不必为两种返回形状各写一套分支。 */
    return {
      activate() {}, inject: () => false, input: () => false, ready: () => false,
      stage: () => false,
      metrics: () => ({ cols: 0, rows: 0, x: 0, y: 0, hist: 0, alt: false }),
      search: () => ({ open: false, query: '', total: 0, cur: -1 }),
      view: () => ({ first: 0, last: 0, hist: 0, rendered: 0, domLines: 0, scrollTop: 0, scrollHeight: 0, rowH: 0, toTop: false }),
      scrollRows: () => [],
      clear() {}, interrupt() {}, refit() {}, destroy() {},
    };
  }

  /* 屏上浮层退场（2026-12-05 用户「右上角通知系统的残留一定要干掉」）：
     这里原来有一对 showNotice/hideNotice 把错误文案甩进右上角横幅，现已整族撤除。
     错误照旧进各自的分支（禁用输入、撤挂回、重开会话），只是不再飘字。 */

  const scrollBox = h('div.term__scroll');
  const screenBox = h('div.term__screen', { attrs: { 'aria-hidden': 'true' } });
  const cursor = h('i.term__cur', { attrs: { 'aria-hidden': 'true' } });
  const screenWrap = h('div.term__screenwrap', {}, screenBox, cursor);
  const out = h('div.term__out', {}, scrollBox, screenWrap);
  out.classList.add('term__out--glyphfix');
  const kbd = h('textarea.term__kbd', {
    attrs: { 'aria-label': '终端输入', spellcheck: 'false', autocapitalize: 'off', autocomplete: 'off' },
  });
  // 批十八（用户点名底部状态条「会话已开/45×23/数据源 mock echo」无用）：
  // .term__status 整条撤掉，输入区占满窗口；状态改说给标题栏（setStatus）。
  // 批册（用户截图「一条留白的框框」）：窗口体那圈 --sp-6 纸边会把终端挤小一圈，
  // 且盒子被内容顶住时 fit() 会自锁在初始行数（下半窗全白）。终端和 Media 一样要铺满。
  // 内嵌实例（编辑器面板）拿的是 .editor__panel-term，不归这个豁免管，故按宿主判。
  const standalone = main.classList.contains('window__body');
  if (standalone) main.dataset.flush = 'true';
  /* 批〇三 B9：回滚区搜索浮层（判据「Ctrl+F 高亮全部命中，回车跳下一个，Esc 关闭清高亮」）。
     挂在 .term 而不是 .term__out 里：挂进输出区就会跟内容一起滚，用户翻到第 800 行时
     搜索框已经飘出视野。位置与配色全归 CSS（W-0：JS 不写颜色，W-1.3：不写内联样式）。 */
  const findInput = h('input.input.term__find-input', {
    type: 'search',
    attrs: { placeholder: '在终端输出中查找', 'aria-label': '终端查找', spellcheck: 'false', autocomplete: 'off' },
  });
  const findCount = h('span.term__find-count', {});
  const findBtn = (label, tip, run) => h('button.term__find-btn', {
    type: 'button', attrs: { 'aria-label': tip, title: tip }, onclick: run,
  }, label);
  const findBar = h('div.term__find', { attrs: { hidden: true } },
    findInput, findCount,
    findBtn('▲', '上一个（Shift+Enter）', () => hopFind(-1)),
    findBtn('▼', '下一个（Enter）', () => hopFind(1)),
    findBtn('×', '关闭查找（Esc）', () => closeFind()));
  /* 批〇三 B10：翻上历史后一键回到底部继续干活。判据原文只说「即时回滚到顶部」，
     没说键位；拍板 #6 明确这是**用户点按钮**触发的动移（故不占 MOTION ≤2 预算）。
     只在真翻离底部时露头，贴底时不占地方。 */
  const topBtn = h('button.term__totop', {
    type: 'button',
    attrs: { 'aria-label': '回到回滚区顶部', title: '回到顶部（Ctrl+Shift+Home）' },
    onclick: revealTop,
  }, '↑');
  main.append(h('div.term', {}, out, kbd, findBar, topBtn));
  /* B1：宽度探针要在第一段输出解析前装上。fit() 的 measure() 也装，但首次可能落在
     150ms 之后——那之前 shell 已经开始回话，ambiguous 字符会按静态表的一格落位，
     后面重排也纠不回来（网格已写死）。入档即装，量不到时回退静态口径。 */
  installWidthProbe(out);

  let screen = new Screen(80, 24);
  /* 刷新恢复（批次「会话恢复」2026-12-11）：宿主可以把上一轮的 session_id 从
     ctx.resumeSession 递进来。递进来的那一刻本实例就**不是新开一条会话**，而是挂回
     它——tryOpen() 见 sid 已存在直接返回，onState('alive') 那条走的是 requestAttach()，
     于是后端的 boot（新开 shell 时那一串 shell 集成注入）一次都不重跑，屏幕由
     term.attached 的全量 scrollback 重放。挂不回（服务端明确 "no such session"
     或 5 秒无回复）时 attachLost() 自己退回新开那条路，用户看到的仍是一个能用终端。 */
  const RESUME_MAX = 64;
  let sid = typeof ctx.resumeSession === 'string'
    && /^[ -~]+$/.test(ctx.resumeSession) && ctx.resumeSession.length <= RESUME_MAX
    ? ctx.resumeSession : null;
  let opening = false;   // 批十七A：onState 订阅即发 + 起步自调 = 同拍双开 term.open，
                         // 第二个会收割第一个的活会话（前端误判「进程已退出」不能输入）
  let openedInfo = null;
  let dead = false;
  /* 小屏 TUI 最小网格：宿主经 ctx.termMin 登记程序自身要求的最小行列（btop
     85×24，见 desktop.js APPS 与 tests/js/term_fit.test.mjs）。没登记＝null，
     整条缩放路径不参与，普通终端与其它 TUI 的度量一个像素都不变。 */
  const termMin = (() => {
    const m = ctx && ctx.termMin;
    const cols = Math.floor(Number(m && m.cols) || 0);
    const rows = Math.floor(Number(m && m.rows) || 0);
    return (cols > 0 || rows > 0) ? { cols: Math.max(0, cols), rows: Math.max(0, rows) } : null;
  })();
  let fitScale = 1;          // 当前字号缩放系数（--term-fit；1＝不缩）
  let cw = 8;
  let chh = 15;
  let raf = null;
  let resizeTimer = null;
  let resizedOnce = false;   // 批㊸④：首次量到真实盒子要立刻生效，不再等 150ms
  let postOpenRefit = false; // 2026-12-12：开窗动画结束后补量一次（每台终端只补一次）
  /* 盒子量到过没有（2026-12-06 批次 D 取证）：构造末尾那一趟 openSession() 跑在
     窗口进带、布局落位之前，clientWidth=0 → 跳过测量 → PTY 按初值 80×24 开。
     实测帧：term.open 80×24 → 1.2s 后 boot 命令 → 2.6s 后才补 term.resize。
     于是 TUI 先按 80×24 起排（用户看到的「占不满屏幕、下面一大片空白」），
     撑开那一下又赶上字体换族，列数在 144/143/137 之间跳（「超出屏幕边缘」）。
     这一枚 bool 就是那道门：没量到盒子，绝不发 term.open。 */
  let geoReady = false;
  /* 真值/字体这两道门（2026-12-06 批次 D 残余取证）：盒子量到了，可 --term-* 那组数
     是异步写进 <style> 的，等宽字体也还在路上。实测清掉连接额度重跑后，三扇窗最终
     都收敛到 137×42（铺满、无溢出），但首帧仍是 term.open 134×33 → 1.1–1.5s 后
     term.resize 137×42。134/33 用的是回退字体 + CSS 默认行高，正好落在用户投诉的
     「有的被缩小、有的超出屏幕边缘」上。所以开会话的判据从「量到盒子」升级为
     「量到盒子 + 观感真值读完 + 字体落地」，让**第一帧**就按最终度量开。 */
  let lookReady = false;
  let fontReady = !(document.fonts && document.fonts.ready);

  function markLookReady() {
    lookReady = true;
    resizedOnce = false;
    fit();
  }
  /* 真值落地**之后**再等一次字体：--term-font 这一串住在 theme-package.css 的 :root 段
     （族名来自 assets/themes/<id>/theme.json），它一变浏览器才第一次去要那枚 face；而
     document.fonts.ready 早就兑现过了（首屏那些字体已经齐），不会再等这一个新的。实测就是
     这一步漏掉的：门过了、字宽却仍是回退字体的 7.46px → 开 144 列，真字体 7.8px 到位后只能
     resize 回 137 列。所以这里按「即将渲染的那串字体」显式 load 一次再放行。 */
  function waitPaintedFont() {
    if (!document.fonts || !document.fonts.load) return Promise.resolve();
    const cs = getComputedStyle(out);
    const spec = `${cs.fontSize} ${cs.fontFamily}`;
    return document.fonts.load(spec, 'W').catch(() => {});
  }
  whenElyLookSettled().then(() => waitPaintedFont().then(markLookReady));
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => { fontReady = true; resizedOnce = false; fit(); });
  }
  let fallbackTimer = null;
  const unsubs = [];

  /* 批册②：本实例身份与注入状态。
     tag      —— 随 term.open 发出、后端原样回带（api/terminal.py），
                 只收养 tag 等于自己的 term.opened，别抢别人的会话；
     CANARY   —— 注入命令后紧跟一条 `echo CANARY$?`，退出码就藏在这个**只有后端→前端
                 方向才出现、shell 不回显**的串尾（批册④用它判运行成败，不再往可见
                 输出里埋用户看得见的标记）；canaryBuf 兜住 PTY 把该串拆成两块的情况。 */
  const tag = `term-${Math.random().toString(36).slice(2, 10)}`;
  const CANARY = `__EDESK_TERM_EXIT_${Math.random().toString(36).slice(2, 10)}_`;
  let canaryArmed = false;
  let canaryBuf = '';
  let exitCode = null;
  let exitCb = null;
  const waiters = [];

  /* 批㊸②：注入回显抑制（用户：「首先运行命令，它会出现这样的，不知道在干嘛？太多余了」）。
     我们喂给 shell 的是 `cmd; echo CANARY$?` 一整行，tty 会把它原样回显一次，那截随机
     哨兵落在屏幕上就是天书。过滤逻辑在纯函数模块 term_echo.js 里（契约由
     tests/js/term_echo.test.mjs 钉住）：命令体照常上屏，`; echo CANARY$?` 逐字符吞掉，
     与预期一字符对不上就解除抑制、剩余原样放行。 */
  const echo = createEchoFilter(CANARY);

  /* ---- 度量：等宽字符宽高反推 cols/rows ---------------------------------- */
  const ruler = h('span.term__ruler', {}, 'W'.repeat(20));
  out.append(ruler);
  /* 把 rect 读数换算回**布局像素**：getBoundingClientRect 吃祖先的 transform，
     offsetWidth/clientWidth 不吃。开窗那一下有 scale(0.98→1) 的动画
     （desktop.css:461–462 window-in），量尺恰好落在动画途中 → 字宽少读 0.6%~2%
     （2026-12-12 实测 --term-cw 被钉成 9.9158px，稳态应是 10px）。后果有两层：
       · 列数 = floor(盒宽/字宽) 被算多（实测发 108/109 列，盒子只装 107）
         → TUI 按 108 列排版、屏幕画到 107 就裁 → 右缘一列没了＝「内容撑出可视区」；
       · --term-cw 是 .t-cell 的定格宽，钉成小数 → Monocraft 的整像素格变成 9.916px，
         字形本身仍是 10px → 每格累加一点偏差，框线锯齿＋观感发糊。
     行高取的是 computed line-height（布局像素，本来就不含 transform），所以只有
     这条 rect 通路需要还原。ResizeObserver 看不见 transform 变化（盒子像素没动），
     事后不会自己纠回来——只能在这里就把缩放除掉。 */
  function layoutScale(el) {
    let s = 1;
    for (let n = el; n; n = n.parentElement) {
      const tr = getComputedStyle(n).transform;
      if (!tr || tr === 'none') continue;
      try {
        const m = new DOMMatrix(tr);
        if (Number.isFinite(m.a) && m.a > 0) s *= m.a;
      } catch { /* 老引擎没有 DOMMatrix：当没有缩放，宁可退回原口径 */ }
    }
    return s > 0 ? s : 1;
  }
  function measure() {
    const r = ruler.getBoundingClientRect();
    const sc = layoutScale(ruler);
    let w = r.width / 20 / sc;
    /* 吸附到整像素（2026-12-12 显示回归第四刀）：主题层已经把格宽保证成整数
       （theme.json 12px × 720/1080 = 8px，判据钉在 tests/test_theme_package.py 与
       tests/js/term_geometry.test.mjs），所以真值就是那颗整数；残余小数只可能来自
       上面那两次读数（rect 与 transform 之间隔了几行 JS）跨到动画的下一帧。
       yazi 实测吸附前 --term-cw = 8.000000934px → floor 少算一列（134 而非 135）
       → 右缘空出一条 8px 的白边（用户看到的「没铺满」）。容差 0.05px：
       换成非整像素的字号（例如 13px → 8.667）时不吸附，别把量尺改成瞎猜。 */
    const near = Math.round(w);
    if (near > 0 && Math.abs(w - near) < 0.05) w = near;
    /* 行距取 .term__out 的已用 line-height，不取量尺 span 的高：span 的行盒由字体
       内容高决定，实测比 .term__line 的 min-height:1.4em 小 3%（19.00 vs 19.585）
       → 行数算多 → 网格恒比盒子高 → 常驻滚动条 + 每帧贴底 → 提示符往上爬。 */
    const cs = getComputedStyle(out);
    let hgt = parseFloat(cs.lineHeight);
    if (!(hgt > 0)) hgt = r.height / sc;
    /* 引擎回传倍数而非 px 时才乘 fontSize。原来写 hgt < 8 就乘：12px 字号下
       行高 16px 侥幸没踩中，可 --term-fit 把字号缩到 ~5.6px 后合法行高只有
       ~7.5px（computed 仍是 px 串），会被误当倍数再乘一次 fontSize → 行数
       塌成个位数。改成按「有没有 px 单位」认倍数，纯数字倍数（1.3333）才乘。 */
    else if (!/px/i.test(String(cs.lineHeight)) && hgt < 4) hgt *= parseFloat(cs.fontSize);
    if (w > 0 && hgt > 0) {
      cw = w;
      chh = hgt;
      out.style.setProperty('--term-cw', `${cw}px`);   // .t-cell 的定格宽与量尺同一口径
      installWidthProbe(out);
    }
  }
  /* 小屏 TUI 最小网格的缩放同步：只有登记了 termMin（btop 85×24）且盒子按
     当前字号装不下时才参与。做法是把 .term__out 的字号乘 --term-fit（CSS 里
     那个 calc），量尺随之变小、cw/chh 由 measure() 重测，calc() 自然拿到
     ≥minCols/minRows 的网格；窗口几何、列式布局、Touch Bar、键盘都不动。
     先还原「未缩放字宽」再数盒子能装几列，交给 fitScaleFor 取最紧比例。 */
  function syncFit() {
    if (!termMin || dead || hiddenBox()) return false;
    measure();
    const cs = getComputedStyle(out);
    const padX = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
    const padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
    const boxW = out.clientWidth - padX;
    const boxH = out.clientHeight - padY;
    if (!(boxW > 0) || !(boxH > 0)) return false;
    const baseW = cw / fitScale;
    const baseH = chh / fitScale;
    if (!(baseW > 0) || !(baseH > 0)) return false;
    const next = fitScaleFor({
      capCols: Math.floor(boxW / baseW),
      capRows: Math.floor(boxH / baseH),
      minCols: termMin.cols,
      minRows: termMin.rows,
    });
    if (Math.abs(next - fitScale) < 0.002) return false;
    fitScale = next;
    if (next === 1) out.style.removeProperty('--term-fit');
    else out.style.setProperty('--term-fit', next.toFixed(4));
    measure();          // 字号变了，cw/chh/--term-cw 立刻按新字号重测
    return true;
  }
  function calc() {
    measure();
    // 用 client 盒量：getBoundingClientRect 含边框与纵向滚动条，会把滚动条那十几
    // 像素也当成列数 → 终端里长行被折（htop 命令行掉出孤字就是这么来的）
    const boxW = out.clientWidth;
    const boxH = out.clientHeight;
    if (boxW > 0 && boxH > 0) geoReady = true;
    view.vh = boxH;   // 顺手把可视高存进账本：render() 的窗口算法只看缓存，不在帧内读 DOM
    // 内衬从 CSS 读数（W-0：几何细节也归 CSS 管），JS 不写字面 pad
    const cs = getComputedStyle(out);
    const padX = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
    const padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
    return [
      Math.max(20, Math.floor((boxW - padX) / cw)),
      Math.max(4, Math.floor((boxH - padY) / chh)),
    ];
  }
  /* 这扇终端此刻「看不见」吗？（2026-12-12「有时候还会出现／停在旧内容不重绘」的时序根因）
     滚动带把停泊的窗顶成 `position:absolute; width:min(--band-slot,…); visibility:hidden`
     （scroll_band.css:211），输出盒从 1102px 掉到槽位宽；desktop.css:419 那一份旧档用
     opacity:0 + visibility:hidden。两种都不销毁 DOM，于是 fit() 照算不误，给 PTY 发一次
     25×N 的 term.resize，应用按 25 列重排；归队时再发回 135 列。这一压一放就是
     「半旧半新、上面半屏是旧画面」的来源——TUI 只在收到 SIGWINCH 时整屏重画，
     两次挤压之间它往往只画了新宽度的一部分，旧宽度的残帧就留在网格里。
     白话：窗口藏起来的时候别去改它的行列，等它露面那一刻再重量一次。 */
  function hiddenBox() {
    const cs = getComputedStyle(out);
    if (cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return true;
    return out.clientWidth <= 0 || out.clientHeight <= 0;   // 未入档/被 display:none 时量不到
  }
  let pendingRefit = false;   // 藏起来期间攒下的重量需求，归队补一趟
  function fit() {
    if (hiddenBox()) {
      /* 隐藏期间只保证会话能开（刷新恢复会把窗开完再最小化，见 desktop.js:874），
         行列与量尺一律冻在原值；归队时 ResizeObserver 或下面那颗 MutationObserver 会再来。 */
      pendingRefit = true;
      tryOpen();
      return;
    }
    if (pendingRefit) { pendingRefit = false; resizedOnce = false; }   // 归队这一趟走同步生效
    if (syncFit()) resizedOnce = false;   // 小屏 TUI：字号缩放变了就走同步通道，别等 150ms 稳定窗
    const [cols, rows] = calc();
    tryOpen();                     // 量到盒子这一刻才终于有资格开会话（判据在 tryOpen 里）
    if (cols === screen.cols && rows === screen.rows) return;
    /* 批册（2026-10-06 用户截图：每打一个字提示符往上走）：原来 reflow 立刻做、
       term.resize 延迟 150ms 做 → 拖拽窗口的那几百毫秒里，网格按新尺寸折行、
       PTY 还按旧尺寸排版，两边对不上，readline 的重绘就把光标一行行顶出可视区。
       现在两者一起延迟到尺寸稳定后再做，中间不再改网格。
       批㊸④（用户「光标错位是换行导致的」）：但「首次量到真实尺寸」不能等——
       工厂构造时元素还没入档，量出来是 0，等 150ms 的这段时间里 shell 已经按
       80×24 把首屏排完了。所以第一次拿到有效盒子立即同步生效。 */
    const apply = () => {
      resizeTimer = null;
      if (dead) return;
      const [c2, r2] = calc();
      if (c2 !== screen.cols || r2 !== screen.rows) { screen.reflow(c2, r2); markFindStale(); schedule(); }
      if (sid && !dead) conn.sendTerm({ type: 'term.resize', session_id: sid, cols: screen.cols, rows: screen.rows });
      resizedOnce = true;
      /* 动画结束后再补量一次（2026-12-12 显示回归）：首次同步生效发生在开窗那一下，
         量尺读数正被 scale(0.98→1) 污染（判据见 layoutScale），吸附整像素只救得了格宽，
         救不了「整段都被压 2%」这种没落在整数上的数。ResizeObserver 只看盒子像素、
         看不见 transform，动画完了它不会再来第二趟——所以自己补一趟。
         desktop.css:461 那段 window-in 动画是 0.32s，450ms 后必然已经停稳。 */
      if (!postOpenRefit) {
        postOpenRefit = true;
        setTimeout(() => { if (!dead) { resizedOnce = false; fit(); } }, 450);
      }
      renderStatus();
    };
    clearTimeout(resizeTimer);
    if (!resizedOnce && out.clientWidth > 0) { apply(); return; }
    resizeTimer = setTimeout(apply, 150);
  }
  /* 开会话的门（批次 D）：三样齐了才开——盒子量到过、观感真值读完、等宽字体落地。
     没量到盒子＝窗口还没进带／这格被藏起来了，此时开出来的 PTY 是 80×24，shell 与
     boot 的 TUI 程序全按它排版，撑开那一下只能靠事后 resize 补救——补救来得越晚，
     用户看到的「占不满／超出边缘」越久。真值与字体同理：度量还会变，就别让 shell
     先按错的排版把首屏画完。
     还差最后一道「几何稳了没」（2026-12-06 p5 取证）：第 2、3 扇窗是在带子里
     挤位时开出来的，宽度正走 CSS 过渡（量到 7.61px/格 → 开 141 列，稳态是 137）。
     所以要连着两次量到同一个盒子尺寸才放行，差一点就再等一拍。
     会话已有（重连挂回）与在途（opening）都不重复发，语义与旧 openSession 一致。 */
  let lastOpenBox = '';
  let openStableTimer = null;
  function tryOpen() {
    if (dead || sid || opening) return;
    if (!geoReady || !lookReady || !fontReady) return;
    const box = `${out.clientWidth}x${out.clientHeight}`;
    if (box !== lastOpenBox) {
      lastOpenBox = box;
      clearTimeout(openStableTimer);
      openStableTimer = setTimeout(tryOpen, 90);
      return;
    }
    openSession();
  }
  const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => fit()) : null;
  if (ro) ro.observe(out);
  unsubs.push(() => { if (ro) ro.disconnect(); });
  /* 归队补量（配合 hiddenBox）：槽位宽与归队宽**相同**的场合（compact 单列聚焦）
     ResizeObserver 不会触发，光靠它这扇窗会永远停在冻结前的行列。窗口状态写在
     `.window[data-state]` 上（wm.js:91），所以盯这颗属性：minimized → normal 那一刻补一趟。 */
  const hostWin = out.closest ? out.closest('.window') : null;
  if (hostWin && typeof MutationObserver !== 'undefined') {
    const mo = new MutationObserver(() => { fit(); });
    mo.observe(hostWin, { attributes: true, attributeFilter: ['data-state', 'style', 'class', 'hidden'] });
    unsubs.push(() => mo.disconnect());
  }
  /* 等宽字体是异步的：到位前后字宽/行高都变，而容器尺寸没变 → ResizeObserver 不会
     再来第二次，行列会永远停在用回退字体量出的那组数。补两个重量时机。 */
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => fit());
  /* 字体分批加载完成（loadingdone 会多次触发，ready 那条 promise 只兑现一次）：
     换字族＝字宽换数，容器像素却没变，ResizeObserver 不会再来第二次。 */
  if (document.fonts && document.fonts.addEventListener) {
    const onFonts = () => { resizedOnce = false; fit(); };
    document.fonts.addEventListener('loadingdone', onFonts);
    unsubs.push(() => document.fonts.removeEventListener('loadingdone', onFonts));
  }
  /* 后端观感真值落地（字号/行高/padding/字体族由 ely-settings 写成 --term-*）：
     同上，像素盒没变但字宽变了。实测在 1280×800 的窗里，回退字体量出 7.46px/格
     → 发 144 列，真字体（13px×0.6=7.8px）到位后盒子只装得下 137 列——程序按 144
     排版、屏幕画到 137 就裁，右缘那一截没了＝用户说的「超出屏幕边缘」。
     真值一到就重量并走同步通道（resizedOnce 复位），不再等 150ms 稳定窗，也不再
     靠「碰巧又开了一扇窗」才纠正。 */
  unsubs.push(onElySettings(() => { resizedOnce = false; fit(); }));
  window.addEventListener('resize', fit);
  unsubs.push(() => window.removeEventListener('resize', fit));

  /* ---- 回滚区虚拟滚动（批〇三 B10）：只渲染视口内那几十行 -------------------
     判据「`seq 1 200000` 滚动不掉帧，结束后即时回滚到顶部」。旧的 render() 每帧把
     整段 scrollback（上限 2000 行）全量建成 DOM，滚动一帧就重算一次 → 掉帧。
     窗口算法在 virt_list.js（纯几何、零 DOM，Files F10 / Git G4 共用同一套），
     这里只管：窗口 → 行元素、窗口外 → 上下垫高、垫高 → CSS 自定义属性（W-1.3）。
     等高前提由 CSS 钉住：`.term__scroll .term__line { white-space: pre }`——B2 重折后
     回滚区每行本来就是一条视觉行，不许 DOM 再折出第二行，否则垫高与行号对不上。 */
  const VBUF = 24;      // 视口上下各多渲染的行（快速滚动不露白）
  const VMAX = 200;     // 渲染行数硬顶（判据的 DOM ≤200）
  /* 一帧的账本（批㊾ 2026-11-15 CPU 取证改造，见 render() 顶部）：
     first/last/hist = 已渲染的回滚区窗口；top/vh = 滚动读数缓存；
     cx/cy/curVis = 上一帧的光标态，用来判「这帧到底有没有活」（搜索态另算：
     findHistDirty 是唯一口径，见 render()）。
     top 与 vh 一律不在帧内读 DOM：读 scrollTop/clientHeight/scrollHeight 会触发
     强制同步布局（旧 viewGeom 因此独占 23% 自耗时），只在 scroll 事件与量测时机取。 */
  const view = { first: 0, last: 0, hist: -1, top: 0, vh: 0, cx: -1, cy: -1, curVis: null };
  const gridRows = [];       // 屏面行元素，下标 = 屏面行号（与 screen.grid 同序）
  const gridKeys = [];       // 该行上次渲染的段数组，内容没变就不重建这一行
  const scrollEls = new Map();  // 回滚区行号 → {segs, el}；segs 身份变了才重建（见 scrollEl）
  let followBottom = true;   // 贴底跟随：只在 scroll 事件里重算，不在帧内量
  const BOTTOM = 1e9;        // 贴底的写法：赋一个大数由浏览器钳到最大，省一次 scrollHeight 读

  /* 回滚区此刻该露几行？（2026-12-12 用户「上下两屏叠在一起，上面半屏是旧画面，还能上下拖」）
     两个条件任一成立就归零——
       · screen.alt 非空：此刻屏面上是**备屏**（1049/1047）。备屏就是「一整屏」，主屏那一份
         被存进 this.alt；此时 screen.scrollback 装的是**应用自己卷出去的旧帧**，
         一次 resize（行变少）就能塞进几十行，挂在应用画面上方正好是「半屏旧画面」。
         真终端在备屏期间同样不给外层滚。
       · canaryArmed 为真：这扇窗是 shellApp 开的应用窗（desktop.js:122），注入的那条命令
         还在跑。命令没退出之前，卷出去的行只会是应用的残帧，不是用户要读的历史。
     命令跑完（哨兵回带退出码）或退出备屏，这个数立刻回到真实行数，回滚照旧。 */
  function shownHist() { return (screen.alt || canaryArmed) ? 0 : screen.scrollback.length; }
  function viewGeom() {
    return {
      total: shownHist(),
      scrollTop: view.top,
      viewport: view.vh,
      rowH: chh,
      buffer: VBUF,
      maxRows: VMAX,
    };
  }
  function windowNow() { return windowFor(viewGeom()); }

  /* 滚动条一动，窗口就得跟着动。这里只排帧不重建：rAF 天然合帧，惯性滚动连发几十个
     scroll 事件也只重排一次。别担心「贴底自动滚」回灌——那一下 scrollTop 落到最大值后
     窗口就稳了，第二次 render 算出同一个窗口，一个节点都不动。
     滚动读数在这里取（scroll 事件排在 rAF 回调之前，此刻布局是干净的，读它不花钱），
     帧内一律用缓存值。 */
  const onOutScroll = () => {
    if (dead) return;
    view.top = out.scrollTop;
    followBottom = out.scrollHeight - out.scrollTop - out.clientHeight < chh * 2;
    schedule();
  };
  out.addEventListener('scroll', onOutScroll, { passive: true });
  unsubs.push(() => out.removeEventListener('scroll', onOutScroll));

  /* 我们自己动滚动条的唯一入口：写完 DOM 立刻回读，账本里的读数与浏览器保持同一口径。
     这里允许读（用户点一次/跳一个命中，不是每帧的事），render() 的贴底走另一条不读的路。 */
  function setScroll(v) {
    out.scrollTop = v;
    view.top = out.scrollTop;
    followBottom = out.scrollHeight - out.scrollTop - out.clientHeight < chh * 2;
  }

  /* 翻到回滚区最顶：判据「结束后即时回滚到顶部」。触发口径按拍板 #6——**用户自己点的**
     （按钮或 Ctrl+Shift+Home），故属用户触发动移，不占 MOTION.md 的 ≤2 预算。
     不用裸 Home／Ctrl+Home：那是 readline 的「行首」，K6 闸门也钉着 Ctrl+Home 必须发
     `\x1b[1;5H`——抢过来当滚动键，等于把日常改命令的行编辑打坏。 */
  function revealTop() {
    setScroll(0);
    schedule();
  }

  /* ---- 回滚区搜索（批〇三 B9）：命中快照 → 段内区间 → 高亮切段 -------------
     判据「Ctrl+F 高亮全部命中，回车跳下一个，Esc 关闭清高亮」。搜索几何与 DOM 无关，
     全部在 term_search.js（tests/js/term_search.test.mjs 钉死），这里只管三件事：
     ① 什么时候该重算命中 ② 命中怎么变成 .term__line 里的高亮碎片 ③ 跳到命中要滚到哪。
     行号口径与 render() 严格一致：回滚区在前（0..hist-1），屏面在后（hist..hist+rows-1）。
     两套定序一旦不一致，「跳下一个」就会跳到别的行——所以行号只从 render 的同一份
     scrollback/grid 顺序里数出来。 */
  const find = { open: false, query: '', hits: [], cur: -1 };
  let findDirty = false;          // 内容变了：命中快照作废（只在真会改内容的地方置位）
  let findHistDirty = false;      // 高亮变了：回滚区那批 DOM 要重建（render 读它）
  let findByLine = new Map();     // 行号 → 命中[]

  /* 快照什么时候作废：只有**内容真的会变**的四条路——喂输出、拖窄重折、清屏、挂回重放。
     写在 schedule() 里更省事，但打字时每帧都在 schedule，会把「重算全部行」O(回滚区+屏面)
     白烧在每一帧上（2000 行 ≈ 十几毫秒，帧率立刻垮）。所以逐点点名，不铺开。 */
  function markFindStale() { if (find.open) findDirty = true; }

  function findLines() {
    const lines = [];
    for (const segs of screen.scrollback) lines.push(segs);
    for (const line of screen.grid) lines.push(lineSegments(line));
    return lines;
  }
  function recountFind() {
    findDirty = false;
    find.hits = find.open ? findHits(findLines(), find.query) : [];
    findByLine = hitsByLine(find.hits);
    /* 命中变少（用户改了查询、或历史滚出上限）时把当前指针钳回末条：
       指着不存在的第 9 条再 renderFindCount 就会写出「9 / 8」这种假数。 */
    if (find.cur >= find.hits.length) find.cur = find.hits.length - 1;
    findHistDirty = true;
    renderFindCount();
  }
  function renderFindCount() {
    if (!find.open || !find.query) { findCount.textContent = ''; return; }
    if (!find.hits.length) { findCount.textContent = '0 处'; return; }
    findCount.textContent = find.cur < 0
      ? `${find.hits.length} 处`
      : `${find.cur + 1} / ${find.hits.length}`;
  }
  /** 这一行要点的段内区间；当前那条命中额外带 cur，CSS 用「有没有边框」区分——
      形状维在灰度截图里也分得出，不靠颜色（Q8 五维口径）。 */
  function hitRanges(lineIdx) {
    const hits = findByLine.get(lineIdx);
    if (!hits) return [];
    const cur = find.cur >= 0 ? find.hits[find.cur] : null;
    const out = [];
    for (const hh of hits) {
      for (const r of hh.segs) out.push(hh === cur ? { ...r, cur: true } : r);
    }
    return out;
  }
  function termLine(segs, lineIdx) {
    const kids = [];
    if (find.open && findByLine.has(lineIdx)) {
      for (const p of splitSegments(segs, hitRanges(lineIdx))) {
        kids.push(segSpan(p, p.hit ? (p.cur ? 't-hit t-hit-on' : 't-hit') : ''));
      }
    } else {
      for (const seg of segs) kids.push(segSpan(seg));
    }
    return h('div.term__line', {}, ...kids);
  }
  function lineElFor(lineIdx) {
    const hist = shownHist();
    if (lineIdx < hist) return scrollBox.children[lineIdx - view.first] || null;
    return screenBox.children[lineIdx - hist] || null;
  }
  /* 跳命中：回滚区那批行**可能没渲染**（虚拟窗口），量 DOM 会量到 null，故按等高几何
     直接算出落点；屏面那批行永远全渲染，仍用 getBoundingClientRect 做差——屏面行的
     offsetParent 是 `.term__screenwrap`（它 position:relative），两套原点混用会滚错。
     render() 的「原本贴底就继续贴底」只看当下 scrollTop，用户已经翻上去读历史时不会再
     被抢回底部，所以这条滚动是安全的；命中在最后几行时算出的 scrollTop 由浏览器钳到最大。 */
  function scrollToHit(hit) {
    const hist = shownHist();
    if (hit.line < hist) {
      const g = viewGeom();
      const rt = rowTop(g, hit.line);
      if (rt >= g.scrollTop && rt + chh <= g.scrollTop + g.viewport) return;   // 已经看得见，别乱跳
      setScroll(centerOn(g, hit.line));
      return;
    }
    const el = lineElFor(hit.line);
    if (!el) return;
    const orect = out.getBoundingClientRect();
    const lrect = el.getBoundingClientRect();
    if (lrect.top >= orect.top && lrect.bottom <= orect.bottom) return;
    setScroll(out.scrollTop + lrect.top - orect.top - Math.round((out.clientHeight - lrect.height) / 2));
  }
  function hopFind(dir) {
    if (!find.open) return;
    if (findDirty) recountFind();                  // 先把快照追平，再按快照跳
    if (!find.hits.length) { find.cur = -1; renderFindCount(); return; }
    find.cur = step(find.cur, find.hits.length, dir);
    findHistDirty = true;
    renderFindCount();
    scrollToHit(find.hits[find.cur]);
    schedule();
  }
  function openFind() {
    find.open = true;
    findBar.hidden = false;
    findInput.focus();
    findInput.select();                            // 上次的查询留着，直接改比重新打快
    recountFind();
    schedule();
  }
  function closeFind() {
    find.open = false;
    find.hits = [];
    find.cur = -1;
    findByLine = new Map();
    findHistDirty = true;
    findBar.hidden = true;
    renderFindCount();
    kbd.focus();                                   // 键入权还给 PTY
    schedule();
  }
  findInput.addEventListener('input', () => {
    find.query = findInput.value;
    find.cur = -1;                                 // 换了查询＝从头数，旧指针没有意义
    recountFind();
    schedule();
  });
  /* 输入法在候选未定、按 Enter 上屏时也算 Enter——那一下归 IME，不许被当成「跳下一个」
     （与 B12 的 IME 纪律同口径：组合中一律不动作）。 */
  findInput.addEventListener('keydown', (ev) => {
    if (ev.isComposing || ev.keyCode === 229) return;
    if (ev.key === 'Enter') { ev.preventDefault(); hopFind(ev.shiftKey ? -1 : 1); return; }
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeFind(); }
  });

  /* ---- 渲染：段合并 span，rAF 节流 ---------------------------------------- */
  /* 宽字符盒：两格宽；emoji 走 .t-emoji 缩字号，汉字只加留白、字号不动。
     其余非 ASCII（PUA/Nerd 图标、框线、符号）锁一格。 */
  function cellSpan(ch, w) {
    const cp = ch.codePointAt(0);
    const cell = document.createElement('span');
    cell.className = w === 2
      ? (cp >= 0x1f300 && cp <= 0x1faff ? 't-wide t-emoji' : 't-wide')
      : 't-cell';
    cell.textContent = ch;
    return cell;
  }
  function segSpan(seg, extra) {
    const kind = seg.kind === 'wide' ? 't-wide' : seg.kind === 'fill' ? 't-fill' : '';
    let cls = `${segClasses(seg.attr)} ${kind} ${extra || ''}`.trim();
    const cp0 = kind === 't-wide' ? seg.text.codePointAt(0) : 0;
    if (cp0 >= 0x1f300 && cp0 <= 0x1faff) cls += ' t-emoji';
    /* 上游已经按格判好的宽字符/补位格：盒宽由 CSS 钉死（2 格/0 格）。 */
    if (kind) return h('span', cls ? { class: cls } : {}, seg.text);
    /* 普通段：ASCII 交给等宽主字体保持文字流；其余每个码点按 unicode-width 包
       整数格宽盒。for...of 按 code point 遍历，代理对不会被拆成两半。 */
    const el = h('span', cls ? { class: cls } : {});
    let plain = '';
    const flush = () => { if (plain) { el.append(plain); plain = ''; } };
    for (const ch of seg.text) {
      const cp = ch.codePointAt(0);
      const w = cellWidth(cp);
      if (w === 1 && cp >= 0x20 && cp < 0x7f) { plain += ch; continue; }
      if (w === 0) {
        const last = el.lastElementChild;
        if (!plain && last && (last.classList.contains('t-cell') || last.classList.contains('t-wide'))) {
          last.textContent += ch;
        } else plain += ch;
        continue;
      }
      flush();
      el.append(cellSpan(ch, w));
    }
    flush();
    return el;
  }
  function segClasses(a) {
    if (!a) return '';
    let fg = a.rev ? (a.bg === null ? null : a.bg) : a.fg;
    const bg = a.rev ? (a.fg === null ? 7 : a.fg) : a.bg;
    // 有底色但没指定前景：按底色亮度选黑族/白族，防墨字压墨底（亮度=探针读回）
    if (!a.rev && fg === null && bg !== null) {
      const [pr, pg, pb] = palette()[bg];
      fg = pr * 0.299 + pg * 0.587 + pb * 0.114 > 110 ? 0 : 7;
    }
    // 批卅Δ 2026-10-04（用户截图：ls 下 777 目录糊成实心蓝条「看不见文件名」）：
    // ls 对 other-writable 目录发 34;42（蓝字绿底），色板里两色亮度几乎相同 →
    // 前景背景撞车。亮度差 <48 时把前景换成墨/灰族中与底色差最大的一档。
    if (!a.rev && fg !== null && bg !== null) {
      const lum = (i) => { const [r, g, b] = palette()[i]; return r * 0.299 + g * 0.587 + b * 0.114; };
      const bgL = lum(bg);
      if (Math.abs(lum(fg) - bgL) < 48) {
        let best = fg;
        let bestD = Math.abs(lum(fg) - bgL);
        for (const c of [15, 0, 7, 8]) {
          const d = Math.abs(lum(c) - bgL);
          if (d > bestD) { bestD = d; best = c; }
        }
        fg = best;
      }
    }
    const parts = [];
    parts.push(fg === null ? (a.rev ? 't-fg-def-bg' : '') : `t-fg-${fg}`);
    if (bg !== null) parts.push(`t-bg-${bg}`);
    if (a.bold) parts.push('t-b');
    if (a.dim) parts.push('t-dim');
    if (a.italic) parts.push('t-i');
    if (a.hidden) parts.push('t-hide');
    /* 下划线／删除线／顶线共用**同一条** `text-decoration-line` 属性，各写一条会互相覆盖
       （后写的赢，删掉一条另两条就漏）。所以按「此刻有哪几种」拼一个组合类，一个类管一件事。 */
    const dec = `${a.ul ? 'u' : ''}${a.strike ? 's' : ''}${a.over ? 'o' : ''}`;
    if (dec) parts.push(`t-dec-${dec}`);
    if (a.ul > 1) parts.push(`t-u-${a.ul}`);   // 2..5＝双/波浪/点/虚线；1＝默认实线，不需变体类
    return parts.filter(Boolean).join(' ');
  }
  /* 两段是否等价：文本、宽字符角色、样式键三项全同才算同一段。样式键用 attrKeyOf
     （与 Screen.put 存格子时同一把尺，见 term_reflow 那段注释），不比对对象身份——
     put() 每次都 `{ ...this.cur }` 造新对象，按身份比会把没变的行判成变了。 */
  function sameSegs(a, b) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i += 1) {
      if (a[i].text !== b[i].text || a[i].kind !== b[i].kind
        || attrKeyOf(a[i].attr) !== attrKeyOf(b[i].attr)) return false;
    }
    return true;
  }
  /** 回滚区第 i 行的元素。一行滚出屏面后内容永不再改，所以拿**段数组的身份**当有效性
     判据：重折（reflowGrid 换掉整批数组）与顶掉最老的行（scrollback.splice 让行号整体
     平移）都会让身份对不上，于是自动重建——行号平移是最容易做错的坑，这里不靠版本号。 */
  function scrollEl(i) {
    const segs = screen.scrollback[i];
    const hit = scrollEls.get(i);
    if (hit && hit.segs === segs) return hit.el;
    const el = termLine(segs, i);
    scrollEls.set(i, { segs, el });
    return el;
  }
  /** 把 DOM 变成 [first,last) 这一段窗口：只摘滑出的那头、只补滑入的那头。
     旧口径每帧 replaceChildren 重建整窗（硬顶 200 行 ≈ 两千个节点），快速滚动必掉帧。
     行号缓存会被两件事整体平移：回滚区顶到 SCROLL_MAX 后的 push+splice（每帧平移一行）、
     重折（reflowGrid 换掉全部数组）。平移一旦发生，「这个行号还是上次那个元素」就不成立，
     所以内容变过的帧先验窗口头行的**段数组身份**，对不上就整窗重建（不逐行验，省一次遍历）。
     不平移的常态（追加一行 / 窗口滑动）只走「只进只出」，一帧一个新节点。 */
  function mountScroll(win, contentChanged) {
    if (contentChanged && scrollBox.childElementCount) {
      const head = scrollEls.get(view.first);
      if (head && head.segs !== screen.scrollback[view.first]) {
        scrollEls.clear();
        scrollBox.replaceChildren();
      }
    }
    if (scrollBox.childElementCount === 0) { view.first = win.first; view.last = win.first; }
    while (view.first > win.first) { view.first -= 1; scrollBox.prepend(scrollEl(view.first)); }
    while (view.first < win.first && scrollBox.firstChild) { scrollBox.firstChild.remove(); view.first += 1; }
    view.last = view.first + scrollBox.childElementCount;
    while (view.last < win.last) { scrollBox.append(scrollEl(view.last)); view.last += 1; }
    while (view.last > win.last && scrollBox.lastElementChild) { scrollBox.lastElementChild.remove(); view.last -= 1; }
    for (const idx of [...scrollEls.keys()]) {
      if (idx < win.first || idx >= win.last) scrollEls.delete(idx);   // 缓存只留窗口内那几十行
    }
    const pads = spacersFor(viewGeom());
    // W-1.3 豁免第 5 条同款：几何=数据，只写自定义属性，规则在 components.css
    scrollBox.style.setProperty('--v-pad-top', `${pads.top}px`);
    scrollBox.style.setProperty('--v-pad-bottom', `${pads.bottom}px`);
  }
  /** 屏面逐行比内容，只重建真的变了的那几行（打字时只有光标那一行，不是整屏 47 行）。
     force：搜索高亮变了（行号要重拼）或行数变了（下标整体错位）→ 一律重来，
     宁可多建也不许漏改。 */
  function mountGrid(hist, force) {
    const grid = screen.grid;
    if (force) {
      screenBox.replaceChildren();
      gridRows.length = 0; gridKeys.length = 0;
    }
    for (let i = 0; i < grid.length; i += 1) {
      const segs = lineSegments(grid[i]);
      if (gridRows[i] && sameSegs(gridKeys[i], segs)) continue;
      const el = termLine(segs, hist + i);
      if (gridRows[i]) gridRows[i].replaceWith(el); else screenBox.append(el);
      gridRows[i] = el; gridKeys[i] = segs;
    }
    gridRows.length = grid.length;
    gridKeys.length = grid.length;
  }
  /* ---- 一帧的活 -----------------------------------------------------------
     批㊾ 2026-11-15 CPU 取证（tmp/cpu_profile.mjs，`seq 1 20000` 那一段）：旧 render
     每帧无条件 `screen.grid.map(...) + replaceChildren(...)` 把整屏连回滚区窗口全部建成
     DOM，并在帧内读四次滚动几何触发强制同步布局，render + viewGeom 两项吃掉 44% 主线程
     自耗时——用户说的「响应流太慢很卡」量的就是它。现在四条口径：
       · 模型没写（Screen.dirty）、窗口没滑、光标没动、搜索态没变 → 这一帧直接返回；
       · 屏面按行比段，只重建真的变了的那几行；
       · 回滚区按行号缓存元素，窗口滑动只进只出；
       · 帧内不读 DOM 几何（读数由 scroll 事件与量测时机喂进 view）。
     诚实边界：滚动时「每帧滑一行」是模型的本质，行缓存救不了它，救的是同帧里另外
     199 行被白白重建。 */
  function render() {
    raf = null;
    if (findDirty) recountFind();
    const hist = shownHist();   // 备屏/应用运行中＝不露旧帧，判据见 shownHist()
    const win = windowNow();
    const wantHidden = !screen.cursorVisible || dead;
    const moved = win.first !== view.first || win.last !== view.last;
    /* 高亮态一变，两批行的 class 都要重拼：findHistDirty 是**唯一**口径
       （recountFind 与 hopFind 两条路都置它，跳命中不重算快照也照样置）。 */
    const findChanged = findHistDirty;
    const cursorMoved = screen.x !== view.cx || screen.y !== view.cy || screen.cursorVisible !== view.curVis;
    const rowsChanged = gridRows.length !== screen.rows;
    const modelChanged = screen.dirty;
    const histChanged = hist !== view.hist;
    screen.dirty = false;
    screen.scrollDirty = false;
    findHistDirty = false;
    if (!modelChanged && !moved && !findChanged && !rowsChanged && !histChanged
      && !cursorMoved && wantHidden === cursor.hidden
      && screenBox.childElementCount === screen.rows) {
      topBtn.hidden = !hist || followBottom || view.top <= 0;   // B10：翻离底部且没到顶才露头
      return;
    }
    /* 高亮变了：回滚区里**已经挂在 DOM 上**的那几十行也必须重拼，光清缓存不够——
       mountScroll 只动窗口两头，中间的行不碰。故整窗摘下重建（一次用户动作，不是每帧）。 */
    if (findChanged) {
      scrollEls.clear();
      scrollBox.replaceChildren();
      view.first = 0; view.last = 0;
    }
    view.hist = hist;
    /* 没有历史可滚 → 外层根本不许有滚动位（判据见 components.css 的 .term__out--noscroll）。
       口径来源：2026-12-12 用户「TUI 应用本不该能滚」「窗口内容撑出可视区、顶部显示不全」。
       备屏程序（lazygit/yazi/PNANA）的 scrollback 恒 0，这类窗口从此彻底贴合窗口；
       普通 shell 一旦有输出卷出去，hist > 0，这个类自动摘掉，回滚照旧。 */
    out.classList.toggle('term__out--noscroll', !hist);
    if (moved || findChanged || modelChanged || histChanged) mountScroll(win, modelChanged || findChanged);
    if (modelChanged || findChanged || rowsChanged) mountGrid(hist, findChanged || rowsChanged);
    cursor.hidden = wantHidden;
    /* 贴底跟随：只在真的写过内容时写一次滚动位。赋一个大数让浏览器钳到底，
       是为了躲开 `out.scrollHeight` 那一次读——读它会把刚才的写入立刻逼成同步布局。 */
    if (followBottom && (modelChanged || histChanged)) { out.scrollTop = BOTTOM; view.top = BOTTOM; }
    topBtn.hidden = !hist || followBottom || view.top <= 0;   // B10：翻离底部且没到顶才露头
    /* 游标几何：W-1.3 豁免第 5 条＝几何是数据，只写自定义属性，色形全在 CSS。
       批十七A 软换行后行高/行号不再是 `x*cw / y*chh` 的直积：
       y 用行元素真实 offsetTop；x 用 Range 量到该行第 col 个字符的水平位。
       批㊸②（用户「这个光标有时候会错位」）：光标方块的宽原来在 CSS 写死 1ch，
       而汉字/全角在网格里占两格——方块只盖住字的一半，看着就是光标歪了一格。
       宽度改成随格数走：先按 chWidth 折算「几格 × 单格宽」，能从 DOM 量到字符
       就直接用量到的真实宽（软换行、字距异常都跟着走）。
       批㊾：这三样量的是 DOM（offsetTop + Range + getBoundingClientRect），所以只在
       光标动了或本屏内容变了的那一帧量——其余帧结果必然一样，不重算。行元素取
       gridRows：它现在不再每帧新建，旧 kids 数组已不是真相。 */
    if (modelChanged || findChanged || rowsChanged || cursorMoved) {
      const cell = screen.grid[screen.y] && screen.grid[screen.y][screen.x];
      let cx = screen.x * cw;
      let cy = screen.y * chh;
      let cwid = (cell ? chWidth(cell[0].codePointAt(0)) : 1) * cw;
      const lineEl = gridRows[screen.y];
      if (lineEl) {
        if (lineEl.offsetTop) cy = lineEl.offsetTop;
        const cr = caretRect(lineEl, screen.x);
        if (cr) {
          cx = cr.x + (lineEl.offsetLeft || 0);
          cy += cr.dy;
          if (cr.w > 0) cwid = cr.w;
        }
      }
      cursor.style.setProperty('--cur-x', `${cx}px`);
      /* 光标不许坐在网格下面一格（2026-12-12 显示回归第三刀）：末行敲下回车而屏幕
         还没卷时 screen.y == rows，gridRows[rows] 不存在 → cy 停在 rows*chh，比最后一行
         还低一格。.term__cur 是 .term__out 里的绝对定位子元素，它那一格把 scrollHeight
         从 660 撑到 672 → 又凭空多一条能拖的滚动条，render() 每帧贴底 → 第一行顶出可视区。
         真终端在这种「待滚」状态下把光标画在最后一行的行首，这里照办：钳到最后一行的 top。 */
      const lastTop = gridRows.length ? gridRows[gridRows.length - 1].offsetTop : 0;
      if (lastTop && cy > lastTop) cy = lastTop;
      cursor.style.setProperty('--cur-y', `${cy}px`);
      cursor.style.setProperty('--cur-w', `${cwid}px`);
      view.cx = screen.x; view.cy = screen.y;
    }
    view.curVis = screen.cursorVisible;
  }
  function caretRect(lineEl, col) {
    try {
      const walker = document.createTreeWalker(lineEl, NodeFilter.SHOW_TEXT);
      let tn;
      let acc = 0;
      while ((tn = walker.nextNode())) {
        const len = tn.data.length;
        if (acc + len >= col) {
          const r = document.createRange();
          const at = Math.min(col - acc, len);
          /* 批㊸④（用户「光标错位…是换行导致的」）：宽字符那格被 .t-wide 锁成两格
             宽，字形本身只有 1em 上下，按 Range 量字符会量到「比格子窄」的框。
             所以直接取该 span 的盒＝格子盒；落在补位格（.t-fill 零宽）说明程序把
             光标停在宽字符的第二格，取左邻宽字符盒的右缘 + 一个单格宽。
             批㊼（2026-11-13，b-term-harness/b1_caret_cells 机验出来的）：上面那句注释
             写的口径代码里其实没做——at===0 的门让补位格整条分支失效，掉到下面按字符量，
             量到的是 .t-wide **居中字形**的墨迹右缘（本机实测 1.853 格，方块糊进下一格
             0.853 格）。用户报的「光标有时候会错位」就是这个。宽字符盒恒 2ch，
             补位格的方块按 xterm/vte 口径取盒子右半。 */
          const par = tn.parentElement;
          if (par && par.classList.contains('t-cell')) {
            const pr = par.getBoundingClientRect();
            const own = lineEl.getBoundingClientRect();
            return { x: pr.left - own.left, dy: pr.top - own.top, w: pr.width };
          }
          if (par && par.classList.contains('t-wide')) {
            const pr = par.getBoundingClientRect();
            const own = lineEl.getBoundingClientRect();
            if (at === 0) return { x: pr.left - own.left, dy: pr.top - own.top, w: pr.width };
            return { x: pr.right - own.left - cw, dy: pr.top - own.top, w: cw };
          }
          if (par && par.classList.contains('t-fill')) {
            const prev = par.previousElementSibling;
            if (prev) {
              const pr = prev.getBoundingClientRect();
              const own = lineEl.getBoundingClientRect();
              return { x: pr.right - own.left, dy: pr.top - own.top, w: cw };
            }
          }
          r.setStart(tn, at);
          r.setEnd(tn, Math.min(at + 1, len));
          let rect = r.getBoundingClientRect();
          if (!rect.width && !rect.height && !rect.left) return null; // 零尺寸页：回退乘法
          if (!rect.width) {                                          // 行尾光标：取左邻字符右缘
            r.setStart(tn, Math.max(0, at - 1));
            r.setEnd(tn, at);
            const back = r.getBoundingClientRect();
            if (!back.width && !back.left) return null;
            rect = { left: back.right, top: back.top };
          }
          const own = lineEl.getBoundingClientRect();
          // w = 该格字符的真实宽（汉字两格 ≈ 2cw）；行尾回退那条路量不到，给 0 让调用方折算
          return { x: rect.left - own.left, dy: rect.top - own.top, w: rect.width || 0 };
        }
        acc += len;
      }
    } catch { /* 量不到就回退乘法口径 */ }
    return null;
  }
  function schedule() {
    if (raf === null) raf = requestAnimationFrame(render);
    else if (fallbackTimer === null && typeof document !== 'undefined' && document.hidden) {
      // 后台页签 rAF 挂起：低频兜底帧让输出不冻（回到前台仍走 rAF）
      fallbackTimer = setTimeout(() => { fallbackTimer = null; if (raf !== null) render(); }, 1000);
    }
  }
  /* 注入结果的读取：PTY 按块吐字节，CANARY 可能被拆成两块，所以哨兵在途时
     尾部先留一小段缓冲不喂屏；命中「CANARY+数字」才算真结果（命令回显里
     CANARY 后面跟的是 `$?` 的 `$`，不是数字，不会误命中）。 */
  const HOLD = CANARY.length + 8;
  function feedOutput(raw) {
    raw = echo.swallow(raw);
    if (!raw) return;
    markFindStale();
    if (!canaryArmed) { screen.feed(raw); return; }
    canaryBuf += raw;
    const at = canaryBuf.indexOf(CANARY);
    if (at < 0) {
      const cut = Math.max(0, canaryBuf.length - HOLD);
      const show = canaryBuf.slice(0, cut);
      canaryBuf = canaryBuf.slice(cut);
      if (show) screen.feed(show);
      return;
    }
    const after = canaryBuf.slice(at + CANARY.length);
    const m = /^(-?\d+)(?![0-9A-Za-z_])/.exec(after);
    if (!m) {                       // 这是回显那一行，不是退出码：原样放行
      canaryArmed = true;
      const show = canaryBuf;
      canaryBuf = '';
      screen.feed(show);
      return;
    }
    exitCode = Number(m[1]);
    canaryArmed = false;
    const tail = canaryBuf.slice(0, at) + after.slice(m[0].length);
    canaryBuf = '';
    if (tail) screen.feed(tail);
    renderStatus();
    const cb = exitCb;
    exitCb = null;
    if (cb) { try { cb(exitCode); } catch { /* 调用方自己兜 */ } }
  }
  unsubs.push(conn.on('term.output', (msg) => {
    if (msg.session_id !== sid) return;
    feedOutput(msg.data || '');
    schedule();
  }));

  /* ---- 工作目录（批 F1：完整终端左栏 Sessions 那一列的副标题） ----------
     口径与规格 2.3 第 1 条一致：**目录只从服务端说的那里来**（OSC 7 / 133;P;Cwd
     由 terminal_osc.py 认出、api/terminal.py 汇成 term.cwd 帧），前端一个字都不猜。
     开话时的初值走 info.extra.cwd、挂回时走 term.attached.cwd——那两条是同一句话
     的三个时态，不是三份实现。 */
  let cwdNow = '';
  /* shell 用 OSC 0/2 自报的窗口标题（后端 terminal_osc 抽头、api 汇成 term.title 帧）。
     2026-11-14 用户问「Terminal 后面为什么会 bin/bash」：此前前端压根没订阅这条帧，
     标题兜底拿的是 openedInfo.shell——可执行文件路径，不是名字。现在真标题优先。 */
  let oscTitle = '';
  const cwdSubs = new Set();
  function setCwd(next) {
    const val = String(next || '');
    if (val === cwdNow) return;
    cwdNow = val;
    for (const cb of cwdSubs) { try { cb(cwdNow); } catch { /* 订阅者自己负责 */ } }
    renderStatus();
  }
  unsubs.push(conn.on('term.cwd', (msg) => {
    if (msg.session_id !== sid) return;   // 多标签共用一条下行口：只认自己那一个会话
    setCwd(msg.cwd);
  }));
  unsubs.push(conn.on('term.title', (msg) => {
    if (msg.session_id !== sid) return;
    const next = String(msg.title || '');
    if (next === oscTitle) return;
    oscTitle = next;
    renderStatus();
  }));

  /* ---- 会话生命周期 -------------------------------------------------------- */
  /* 状态口径（批十八）：不再占窗底一条，只说给窗口标题「Terminal — …」。 */
  function setStatus(text) {
    /* 内嵌实例没有自己的窗口：状态说给宿主（编辑器写成面板页签文案），
       绝不去改窗标题——改 'terminal' 会把独立终端窗的标题按走，改 'editor' 会盖掉文件名。 */
    if (ctx.termStatus) { ctx.termStatus(text); return; }
    /* 本窗的 id 与标题口径由壳层经 ctx 递进来（多开后第 2 扇不许把状态说给
       第 1 扇的标题栏）；拿不到就按首扇那套走——独立审查页没有 wm，照旧。 */
    const label = ctx.winLabel || 'Terminal';
    ctx.winTitle(ctx.winId || 'terminal', text ? `${label} — ${text}` : label);
  }
  function renderStatus() {
    if (dead) return;
    /* 优先级：哨兵在跑 > mock 自报 > shell 的 OSC 0 真标题 > OSC 7 的 cwd > 运行中。
       最后两档是兜底的真话；shell 路径不进标题（用户 2026-11-14 拍掉）。 */
    const src = canaryArmed && sid ? '运行中…'
      : openedInfo && openedInfo.shell === 'mock' ? 'mock（开发机回显）'
      : oscTitle || cwdNow || (sid ? '运行中' : '连接中');
    setStatus(sid ? src : `未开会话 · ${src}`);
  }
  function openSession() {
    if (dead || sid || opening) return;
    opening = true;
    /* 批㊸④（用户「光标错位是换行导致的」）：这里原来直接把 screen.cols/rows 发出去，
       而它们此刻还是初值 80×24 —— fit() 只起了个 150ms 定时器，会话早开完了。
       shell 于是按 80 列排版、我们按真实列数折行，长行必然折错、光标跟着飘。
       开会话前同步量一次。2026-12-06 批次 D 起，调用方一律走 tryOpen()：盒子没量到
       就根本不发这一帧，所以这里的「量不到就跳过」只剩防呆作用（真到这一步说明
       有人绕过门了，宁可退回 80×24 也不许把错误的初值当成量过的结果）。 */
    if (out.clientWidth > 0 && out.clientHeight > 0) {
      syncFit();   // 小屏 TUI：开会话这一帧就要按最小行列开，不能等后续 resize 补救
      const [cols, rows] = calc();
      if (cols !== screen.cols || rows !== screen.rows) screen.reflow(cols, rows);
    }
    if (!conn.sendTerm({ type: 'term.open', cols: screen.cols, rows: screen.rows, tag })) {
      // 没发出去（WS 未 OPEN）：撤回在途标记，等 WS 就绪后由 onState('alive') 重试
      opening = false;
      // 兜底：若 onState 已触发过（connState 仍是 alive 不会再变），用定时器补一次
      clearTimeout(fallbackTimer);
      fallbackTimer = setTimeout(() => {
        fallbackTimer = null;
        if (!dead) tryOpen();
      }, 800);
    } else {
      clearTimeout(fallbackTimer);
    }
  }
  unsubs.push(conn.on('term.opened', (msg) => {
    if (msg.tag !== tag) return;   // 批册②：不是本实例请求的会话，一律不收养
    opening = false;
    clearTimeout(fallbackTimer);
    fallbackTimer = null;
    sid = msg.session_id;
    openedInfo = msg.info || null;
    /* 会话号变了要说给宿主（刷新恢复的快照要存这一枚；存旧号＝下次刷新挂不回）。
       只在这里和 term.exit 两处报，别处不许自己拼一条通知路。 */
    ctx.termSession?.(sid);
    oscTitle = '';                       // 新会话的标题从它自己的 OSC 帧重新攒
    setCwd(openedInfo?.extra?.cwd);
    renderStatus();
    if (!canaryArmed && ctx.termAutoFocus !== false) kbd.focus();  // 注入运行的会话不抢编辑区焦点
    const queued = waiters.splice(0);
    for (const cb of queued) { try { cb(sid); } catch { /* 排队者自己负责 */ } }
  }));
  unsubs.push(conn.on('term.error', (msg) => {
    // 批㊵②：多标签共用一条下行口，错误帧回带 tag。不是自己那一个就闭嘴——
    // 否则一次撞配额要给三个实例各报一份同样的错。
    if (msg.tag && msg.tag !== tag) return;
    opening = false;
    if (msg.tag === tag && awaitingAttach) { attachLost(); return; }
    if (/admin/.test(String(msg.error || ''))) kbd.disabled = true;
  }));
  unsubs.push(conn.on('term.exit', (msg) => {
    if (msg.session_id !== sid) return;   // 别人的会话退出不动本实例（也不清 opening）
    opening = false;
    sid = null;
    ctx.termSession?.(null);      // 号作废：快照下次就不该再存它
    dead = true;
    canaryArmed = false;
    canaryBuf = '';
    echo.off();
    if (exitCb) { const cb = exitCb; exitCb = null; cb(null); }
    kbd.disabled = true;
    cursor.hidden = true;
    setStatus(`已退出${msg.exit_code === null || msg.exit_code === undefined ? '' : `（code ${msg.exit_code}）`} · ${Math.round(msg.duration_seconds || 0)}s`);
    /* 会话没了，「当前目录」这句话就不再成立：左栏那一行宁可空着，也不能挂着一个
       已经属于死会话的目录——那是最像真话的假话。 */
    setCwd('');
  }));
  /* ---- 批〇三 B11：断流恢复后**挂回原会话**，而不是默默重开一个 -------------
     后端一直备着这条道（api/terminal.py:330-340：`term.attach` → `term.attached`
     带整段 scrollback），前端 0 处发过 ⇒ 用户体感＝断网 30 秒回来提示符还在、
     但上半屏的历史全没了（其实是我们自己新开了一个干净会话）。

     三条口径：
     ① 重放前先清屏。服务端回的是**全量历史**（含断线前那半屏），往本地追加＝重影。
     ② 挂不回才新开，且要说出来。静默重开等于把「会话没断」这件事撒谎过去。
     ③ 在途的注入（编辑器「运行当前文件」）认不回来：哨兵可能被重放切碎，
        按诚实口径交回 `null`（＝退出码未知），不许把重放里的数字当成退出码。 */
  let awaitingAttach = false;
  let attachTimer = null;
  function requestAttach() {
    if (dead || !sid || awaitingAttach) return;
    awaitingAttach = true;
    if (!conn.sendTerm({ type: 'term.attach', session_id: sid, tag })) {
      awaitingAttach = false;      // WS 还没 OPEN：等下一次 onState('alive') 再试
      return;
    }
    clearTimeout(attachTimer);
    attachTimer = setTimeout(() => attachLost(), 5000);
  }
  function attachLost() {
    if (!awaitingAttach) return;
    awaitingAttach = false;
    clearTimeout(attachTimer);
    attachTimer = null;
    sid = null;
    openedInfo = null;
    ctx.termSession?.(null);
    tryOpen();
  }
  unsubs.push(conn.on('term.attached', (msg) => {
    if (!awaitingAttach || msg.session_id !== sid) return;   // 不是自己那一个的回复
    awaitingAttach = false;
    clearTimeout(attachTimer);
    attachTimer = null;
    canaryArmed = false;
    canaryBuf = '';
    echo.off();
    const cb = exitCb;
    exitCb = null;
    const history = String(msg.scrollback || '');
    setCwd(msg.cwd);                 // 挂回帧自带 last_cwd：新连接不发 term.open 也知道自己在哪
    screen.reset();
    markFindStale();                 // 挂回＝整块重放：旧快照里的行号一概作废（空重放也要清）
    if (history) feedOutput(history);
    schedule();
    renderStatus();
    if (cb) { try { cb(null); } catch { /* 调用方自己兜 */ } }
  }));
  unsubs.push(conn.onState((state) => {
    if (state !== 'alive') {
      opening = false;              // 断流即视为开没开成都作废，重连后可再试
      if (awaitingAttach) {         // 挂回在途时又断了：撤掉这次等待，等下一次 alive
        awaitingAttach = false;
        clearTimeout(attachTimer);
        attachTimer = null;
      }
      if (!dead) setStatus(sid ? '数据流断开，重连后挂回原会话' : '数据流断开，重连后可再开');
      return;
    }
    if (dead) return;
    if (sid) requestAttach();       // 手里还攥着会话号 → 先挂回，不重开
    else tryOpen();
  }));

  /* ---- 输入：隐藏 textarea 捕获（保 IME），特殊键直投 ---------------------- */
  const KEYS = {
    Enter: '\r', Tab: '\t', Escape: '\x1b', Backspace: '\x7f',
    ArrowUp: '\x1b[A', ArrowDown: '\x1b[B', ArrowRight: '\x1b[C', ArrowLeft: '\x1b[D',
    Home: '\x1b[H', End: '\x1b[F', Insert: '\x1b[2~', Delete: '\x1b[3~',
    PageUp: '\x1b[5~', PageDown: '\x1b[6~',
  };
  /* 批〇三 K6：Ctrl/Meta 修饰下的导航键，走 xterm 家族序列（`\x1b[1;5X` 与
     `\x1b[n;5~`）——readline、vim、tmux、htop 都按这套认「Ctrl+词边界／翻页」。
     表里没有的键一律让路（不发），因为旧代码是 `m >= 'a' && m <= 'z'` 比**字典序**：
     'home'、'arrowup'、'escape' 这些键名按字典序全落在 a..z 里，于是
     Ctrl+Home 发成 ^H、Ctrl+← 发成 ^A（readline 里＝跳到行首，用户以为动了光标）、
     Ctrl+Esc 发成 0x05 ENQ（前台程序白挨一发，也是 S6 替代键的前置障碍）。
     Ctrl+Backspace 取 0x08（^H）：POSIX readline 默认把 C-h 绑成退格，
     各终端在这键上口径本就不一，先给它一个「动得了且不误伤」的字节。 */
  const CTRL_KEYS = {
    ArrowLeft: '\x1b[1;5D', ArrowRight: '\x1b[1;5C',
    ArrowUp: '\x1b[1;5A', ArrowDown: '\x1b[1;5B',
    Home: '\x1b[1;5H', End: '\x1b[1;5F',
    PageUp: '\x1b[5;5~', PageDown: '\x1b[6;5~',
    Delete: '\x1b[3;5~', Backspace: '\x08',
  };
  function onKbdKey(ev) {
    /* 壳层已经消费掉的键，不许再折成转义序列喂 PTY。Alt+←/→ 是滚动带的「切上一扇/
       下一扇」，scroll_band 在 document capture 上只 preventDefault（那不住传播），
       事件照样落到本 textarea ⇒ 切窗的同时又给 shell 发了一发 `\x1b[D`；readline 把
       ESC 单独吃掉时，`[D` 就当字符插进输入行（2026-11-15 WS 帧 + 截图实锤）。 */
    if (ev.defaultPrevented) return;
    /* 输入法组合中（2026-12-12 移动端实锤）：拼音还在候选框里时，浏览器照样会给
       每个键发一条 keydown（keyCode 229 是「这键归输入法管」的固定标记）。旧写法
       把它当普通键折成转义序列喂进 tty ⇒ 上屏文本 + 拼音 + 退格三路叠加，就是
       「打两下出三个字」「删完再打字又被当成删除」。这里一刀切住。 */
    if (ime.keyIsComposing(ev)) return;
    if (ev.key === 'Enter') { ev.preventDefault(); send('\r'); return; }
    /* 批㊷（Tabby 口径）：Ctrl+Shift+字母是**桌面快捷键位**，不许折成控制码喂 PTY。
       过去 Ctrl+Shift+C 会发出 0x03（SIGINT），用户按复制反而打断前台程序。 */
    if (ev.ctrlKey && ev.shiftKey && !ev.altKey) {
      const m = ev.key.toLowerCase();
      if (m === 'c') { ev.preventDefault(); copySelection(); return; }
      if (m === 'v') { ev.preventDefault(); pasteClipboard(); return; }
      /* 全选：原先只挂在输出区的右键菜单里，菜单撤了就必须有条点得出的路。
         Ctrl+A 是 readline 的行首、一发不许抢，所以给 Ctrl+Shift+A——
         Ctrl+Shift+字母这一档本就是桌面位，折不喂 PTY 的规则已经在那儿。 */
      if (m === 'a') { ev.preventDefault(); selectAllOutput(); return; }
      /* 批〇三 B10：回滚到顶部的键位。**裸 Home 与 Ctrl+Home 都不许抢**——前者是
         readline 的行首，后者 K6 闸门钉着必须发 `\x1b[1;5H`（vim/tmux/htop 都按这套认）。
         Ctrl+Shift+Home 原本只让路、一帧都不发，挂在让路之前是零副作用；宿主那边
         （desktop/editor/island/menu）没有 Ctrl+Shift+Home，实测无碰撞。 */
      if (ev.key === 'Home') { ev.preventDefault(); revealTop(); return; }
      return;                       // 分屏／新标签／关窗格由宿主听，这里只让路
    }
    if (ev.ctrlKey || ev.metaKey) {
      if (CTRL_KEYS[ev.key]) { ev.preventDefault(); send(CTRL_KEYS[ev.key]); return; }
      /* 批〇三 B9：Ctrl+F（Mac 上 ⌘F 同）开搜索，**不许再折成 0x06 喂 PTY**——
         以前按 Ctrl+F 是往 shell 发一发 ^F（readline 里＝前进一个字符），既没搜索也改了行。
         放在字母折叠之前、Ctrl+Shift 让路之后：Ctrl+Shift+F 仍归宿主（桌面键位纪律）。 */
      if (!ev.altKey && ev.key.toLowerCase() === 'f') { ev.preventDefault(); openFind(); return; }
      const m = ev.key.toLowerCase();
      /* length===1 是关键闸：只有真正的单字符键（a–z、数字符号里的字母形）才配折控制码，
         多字符键名（Home/Escape/F5/Dead…）一律让路，别再被字典序蒙混。 */
      if (m.length === 1 && m >= 'a' && m <= 'z') {
        ev.preventDefault();
        send(String.fromCharCode(m.charCodeAt(0) - 96));
        return;
      }
      if (ev.key === '[') { ev.preventDefault(); send('\x1b'); return; }
      return;
    }
    if (KEYS[ev.key]) {
      ev.preventDefault();
      /* 删除只发一次的凭据：桌面在这里发了 `\x7f`，input 通路那条
         deleteContentBackward 就不许再补一发（旧行为＝一次删除连删两个字符）。 */
      if (ev.key === 'Backspace') ime.noteKeySent('delete');
      send(KEYS[ev.key]);
    }
  }
  kbd.addEventListener('keydown', onKbdKey);
  /* 输入法口径收进 term_ime.js（2026-12-12）：组合中的拼音一个字节都不发、上屏
     文本只发一次、删除只发一次。旧的「把整框值发出去」写法，实测打 ni 上屏「你」
     会发出 n / ni / 你 三帧，屏上就是 nni你——光标看着慢一拍也是它。 */
  const ime = createImeGate({ send, pasteText });
  ime.attach(kbd);
  out.addEventListener('mousedown', (ev) => {
    if (ev.button === 0 && window.getSelection().toString() === '') kbd.focus();
  });

  /* ---- 双击选词 / 三击选行（批 B13，2026-11-15 补） --------------------------------
     此前屏上取词只有一条路：按住拖。双击交给浏览器自己——而一行文本被 SGR 切成
     若干 <span>，浏览器的词边界会在颜色交界处断掉（复制一个路径常得半截），
     三击则会把整块 .term__out 连读成一大段。所以两条都自己接：
       · 词字符口径对齐 xterm/vte：字母数字与 _ - . / : ~ 连成一体，
         路径与 URL 一次选全；点到非词字符（标点／空格除外）就只选那一格；
       · 三击＝这一 .term__line 的整行文本，首尾空格不进场（复制出来不留一串空白）；
       · 两条都接着上面「选中即复制」那条道走：选完直接进剪贴板。
     字符下标先用 caretRangeFromPoint 拿（Chrome/Edge/Firefox 各有前缀），
     拿不到就退到按文本节点盒子找列——宽字符那一格的补位 span 是零宽，
     几何查找天然跳得过去，不需要认识 .t-wide。 */
  const WORD_CH = /[A-Za-z0-9_\-.:/~]/;
  function lineTextNodes(line) {
    const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
    const nodes = [];
    let text = '';
    let n;
    while ((n = walker.nextNode())) {
      if (!n.data.length) continue;
      nodes.push({ node: n, start: text.length });
      text += n.data;
    }
    return { nodes, text };
  }
  function indexAtPoint(nodes, text, x, y) {
    const probe = document.caretRangeFromPoint || document.caretPositionFromPoint;
    if (document.caretRangeFromPoint) {
      const r = document.caretRangeFromPoint(x, y);
      if (r) {
        const hit = nodes.find((e) => e.node === r.startContainer);
        if (hit) return hit.start + Math.min(r.startOffset, hit.node.data.length);
      }
    } else if (probe) {
      const p = document.caretPositionFromPoint(x, y);
      if (p) {
        const hit = nodes.find((e) => e.node === p.offsetNode);
        if (hit) return hit.start + Math.min(p.offset, hit.node.data.length);
      }
    }
    const rng = document.createRange();
    for (const e of nodes) {
      rng.selectNodeContents(e.node);
      const rects = Array.from(rng.getClientRects());
      const box = rects.length ? rects[0] : e.node.parentElement?.getBoundingClientRect();
      if (box && x >= box.left && x <= box.right) return e.start;
      if (box && x < box.left) return e.start;
    }
    return Math.max(0, text.length - 1);
  }
  function selectRange(nodes, a, b) {
    const find = (i) => {
      for (const e of nodes) if (i >= e.start && i <= e.start + e.node.data.length) return { node: e.node, at: i - e.start };
      const last = nodes[nodes.length - 1];
      return { node: last.node, at: last.node.data.length };
    };
    const from = find(a);
    const to = find(b);
    const r = document.createRange();
    r.setStart(from.node, from.at);
    r.setEnd(to.node, to.at);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
  }
  function pickUnit(ev, mode) {
    if (ev.button !== 0) return false;
    const line = ev.target && ev.target.closest ? ev.target.closest('.term__line') : null;
    if (!line || !out.contains(line)) return false;
    const { nodes, text } = lineTextNodes(line);
    if (!text) return false;
    let a;
    let b;
    if (mode === 'line') {
      a = 0;
      b = text.length;
      while (a < b && text[a] === ' ') a += 1;
      while (b > a && text[b - 1] === ' ') b -= 1;
      if (a >= b) return false;
    } else {
      let i = indexAtPoint(nodes, text, ev.clientX, ev.clientY);
      if (!WORD_CH.test(text[i] || '') && i > 0 && WORD_CH.test(text[i - 1])) i -= 1;
      if (!WORD_CH.test(text[i] || '')) return false;   // 空格／空位：不抢浏览器的默认
      a = i;
      b = i + 1;
      while (a > 0 && WORD_CH.test(text[a - 1])) a -= 1;
      while (b < text.length && WORD_CH.test(text[b])) b += 1;
    }
    ev.preventDefault();
    selectRange(nodes, a, b);
    copySelection();
    return true;
  }
  out.addEventListener('dblclick', (ev) => { pickUnit(ev, 'word'); });
  out.addEventListener('mouseup', (ev) => { if (ev.detail === 3) pickUnit(ev, 'line'); });

  /* ---- 选区与剪贴板（批㊷，Tabby 三条交互：选中即复制 / Ctrl+Shift+C·V / 右键菜单）
     选区只认落在本窗格 `.term__out` 里的那一份——多窗格同屏时，别的窗格里
     还没消失的高亮不许被这一次右键当成「用户要复制的东西」。 ---------------------- */
  function selectedText() {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return '';
    const node = sel.anchorNode;
    const el = node ? (node.nodeType === 3 ? node.parentElement : node) : null;
    if (!el || !out.contains(el)) return '';
    return sel.toString();
  }
  function copySelection() {
    const text = selectedText();
    if (!text) return false;
    /* execCommand 保留选区、不需要安全上下文；async API 在非安全 origin 下直接不存在，
       在安全 origin 下也常被权限拒。两条道都试，全败才说做不到。 */
    /* 浮层撤了（2026-12-05 用户下令），剪贴板这条路失败就只是「没成」：
       copy 回 false、paste 直接不动，不再往屏上飘字。 */
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    if (!ok && navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).catch(() => {});
      ok = true;
    }
    return ok;
  }
  async function pasteClipboard() {
    if (!navigator.clipboard?.readText) return;
    let text = '';
    try { text = await navigator.clipboard.readText(); }
    catch { return; }
    if (!text) return;
    claim();
    pasteText(text);
  }
  /* 批〇三 B8：粘贴闸门。**判定在 term_paste.js（纯函数，tests/js 钉死）**，
     这里只负责落地副作用：send / 弹模态。
     旧版把行尾一律归成 CR ⇒ 粘 3 行命令就自动跑 3 条（复制一段脚本＝直接执行）。
     取消那一路必须**一行都不发**——不猜用户想不想执行。 */
  function pasteText(text) {
    const plan = planPaste(text, screen.bracketedPaste);
    if (plan.action === 'drop') return;
    if (plan.action === 'send' || plan.action === 'bracket') { send(plan.payload); return; }
    askConfirm('粘贴多行', pasteAskText(plan)).then((yes) => {
      if (yes) send(plan.payload);
    });
  }
  function selectAllOutput() {
    const r = document.createRange();
    r.selectNodeContents(out);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
  }
  /* 选中即复制（Tabby 的 copyOnSelect，默认开）：静默——选区本身就在眼前，
     每松一次手弹一条 toast 会把桌面淹掉。 */
  out.addEventListener('mouseup', () => { if (selectedText()) copySelection(); });
  /* 输出区的右键菜单整族撤下（2026-11-28 用户明令「右键的交互我们要删掉」）。
     三条能力一条没丢，只是换了点得出的入口：复制＝松手即复制（上面 mouseup）与
     Ctrl+Shift+C，粘贴＝Ctrl+Shift+V，全选＝Ctrl+Shift+A（原先只有菜单里那一项）。 */

  /* 批册②：谁拿到焦点／谁被注入，谁认领 document 捕获层的键入权。
     批㊷：多窗格时宿主还要知道「现在谁在吃键」——分屏快捷键和标题栏状态都按它归位。 */
  function claim() {
    activeTerm = kbd;
    if (typeof ctx.termFocused === 'function') ctx.termFocused();
  }
  kbd.addEventListener('focus', claim);
  unsubs.push(() => { if (activeTerm === kbd) activeTerm = null; });
  // 批廿九（kiosk 探针实锤）：WebKitGTK 里对 1px 透明 textarea 的程序化
  // focus() 约 2 秒内会被复位到 BODY（登录页点击聚焦则稳定），kbd 上的
  // 监听成了死口。兜底：终端窗口 active 且焦点不在任何可编辑控件时，
  // 直接在 document 捕获层把键入转发进 PTY；焦点在 kbd 上则走原路不重发。
  function isEditable(el) {
    return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA'
      || el.tagName === 'SELECT' || el.isContentEditable);
  }
  function onFallbackKey(ev) {
    if (ev.defaultPrevented || isEditable(document.activeElement)) return;
    if (ime.keyIsComposing(ev)) return;        // 组合中的键归输入法，2026-12-12
    const winEl = main.closest('[data-active]');
    if (!winEl || winEl.dataset.active !== 'true' || dead) return;
    if (activeTerm !== kbd) return;   // 批册②：键入权在另一个终端实例手上，不双喂
    if (ev.ctrlKey || ev.metaKey || KEYS[ev.key]) { onKbdKey(ev); return; }
    if (!ev.altKey && ev.key.length === 1) { ev.preventDefault(); send(ev.key); }
  }
  document.addEventListener('keydown', onFallbackKey, true);
  unsubs.push(() => document.removeEventListener('keydown', onFallbackKey, true));
  function send(data) {
    if (!sid || dead) return;
    /* 用户一按键就回到底部：贴底开关原本只在 scroll 事件与 setScroll 里重算，
       输入从不武装它 ⇒ 翻上历史读日志时打字，输出在底部滚，视野却停在上面，
       提示符和光标都在屏幕外，等于盲打（2026-11-15 实测：上翻后敲 ls 回车，
       scrollTop 停在 1673 而 scrollMax 已到 2535）。 */
    if (!followBottom) { out.scrollTop = BOTTOM; view.top = BOTTOM; followBottom = true; }
    conn.sendTerm({ type: 'term.input', session_id: sid, data });
  }

  /* 渲染器要回话（DSR 光标位置上报）时走这一条：与 send 同一只会话、同一个口，
     但不吃 send 里「按键就回到底部」那一步——程序自己问的一句话，不该动用户的视野。 */
  screen.respond = (reply) => {
    if (!sid || dead) return;
    conn.sendTerm({ type: 'term.input', session_id: sid, data: reply });
  };

  /* ---- 起 --------------------------------------------------------------- */
  fit();
  schedule();
  renderStatus();
  tryOpen();      // 盒子还没量到时这里开不了，由 ResizeObserver 第一次落到真实尺寸时开

  /* 注入一条命令并跑它（批册④「运行当前文件」走这里）：会话已开就直接喂，
     还没开（面板刚展开／WS 刚连上）就排队等本实例自己的 term.opened。
     命令与取码写成**同一行** `cmd; echo CANARY$?`：分号后的 echo 是 shell 自己
     的下一条语句，命令被 Ctrl+C 打断后照样执行（退出码 130 也拿得到），且只有一
     个 \r，不靠 readline 的输入队列排队。
     批㊸②：这行 tty 会回显一次，回显由 echo.swallow() 过滤——命令体照显示，
     `; echo CANARY$?` 那截吞掉（旧版写的「代价＝用户会看见这行尾巴一次」已不成立）。 */
  function inject(line, done) {
    if (dead) return false;
    exitCb = done || null;
    const go = (id) => {
      canaryArmed = true;
      canaryBuf = '';
      exitCode = null;
      echo.arm(line);
      conn.sendTerm({ type: 'term.input', session_id: id, data: `${line}; echo ${CANARY}$?\r` });
      renderStatus();
    };
    if (sid) go(sid); else waiters.push(go);
    return true;
  }

  /* 批〇三 G12/F3：把一行命令**填到输入行上，但不执行**（Git 包「在终端执行」/ Files 包 F3 的通道）。
     与 inject 的差别就一条：不发 \r、不挂退出码哨兵。字符照普通键入喂进去，
     回显由对端负责——PTY 走 readline 的行编辑，Exec 后端走 terminal_exec.py:89-91
     的本地行编辑（逐字符 _line += ch 再 _emit(ch)）。两条都把字符画在提示符后面
     停在原地，用户按回车才跑、按退格能改，所以「填而不run」在两种后端上都成立，
     不是只在 PTY 上的巧劲（R13）。
     控制字符会让这条通道变成按键注入（\x03 弃行、\r 直接执行），所以一律滤掉，
     只留可打印字符、制表符与空格；会话没开时跟 inject 一样排队等自己的 term.opened。
     焦点不动：面板填完通常还要留在自己那格，调用方想交键入权自己再 activate()。 */
  function stage(text) {
    if (dead || typeof text !== 'string') return false;
    const clean = Array.from(text)
      .filter((c) => c === '\t' || (c.codePointAt(0) >= 0x20 && c.codePointAt(0) !== 0x7f))
      .join('');
    if (!clean) return false;
    const go = (id) => {
      conn.sendTerm({ type: 'term.input', session_id: id, data: clean });
      renderStatus();
    };
    if (sid) go(sid); else waiters.push(go);
    return true;
  }

  /* 面板「清屏」：清本地屏面与回滚，不发命令、
     不动会话；游标由下一次 render 重画，提示符会在下一次输出时回来。 */
  function clear() {
    if (dead) return;
    screen.reset();
    markFindStale();
    schedule();
  }

  /* 面板「中断」：投一个 Ctrl+C（0x03）。哨兵继续在途等 130，不提前解除——
     提前解除就等于把输出里那行标记留给用户看。 */
  function interrupt() {
    if (dead || !sid) return false;
    send('\x03');
    return true;
  }

  return {
    activate() { claim(); kbd.focus(); },
    inject,
    input(data) {
      if (dead || typeof data !== 'string' || !data) return false;
      if (sid) { send(data); return true; }
      waiters.push((id) => {
        conn.sendTerm({ type: 'term.input', session_id: id, data });
      });
      return true;
    },
    stage,
    clear,
    interrupt,
    ready: () => !!sid && !dead,
    /* 批 F1：完整终端左栏 Sessions 要按行显示「这个会话现在在哪个目录」。
       读的是 term.cwd 帧带来的值，前端不猜（规格 2.3 第 1 条同一口径）。
       onCwd 返回退订函数，宿主销毁时必须退订——多标签共用一条下行口，
       漏一条订阅就是往已拆掉的行里写文本。 */
    cwd: () => cwdNow,
    onCwd(cb) {
      if (typeof cb !== 'function') return () => {};
      cwdSubs.add(cb);
      try { cb(cwdNow); } catch { /* 订阅者首帧自己负责 */ }
      return () => { cwdSubs.delete(cb); };
    },
    /* 只读几何体检：列数是重折的基准量，从 DOM 反推不可靠——一个落单的宽字符
       会把行尾的补白格认领成自己的补位，格数因此虚高一列（B2 的假绿灯就栽在这儿）。
       产品页面不读它，取证台与后续 Overview 的「N×M」才读。 */
    /* 刷新恢复用（批次「会话恢复」2026-12-11）：宿主写快照时读这一枚号，
       不自己攒第二份会话表（规格第七章「只允许有一处实现」）。 */
    session: () => sid,
    metrics: () => ({
      cols: screen.cols, rows: screen.rows, x: screen.x, y: screen.y,
      hist: screen.scrollback.length, alt: Boolean(screen.alt),
      fit: fitScale, minCols: termMin ? termMin.cols : 0, minRows: termMin ? termMin.rows : 0,
    }),
    /* B9 搜索体检（与 metrics 同一纪律：只读，产品页不读，取证台与 Overview 才读）。
       cur=-1 ＝已输入查询但还没 Enter 跳过；total 是**当前快照**的命中条数。 */
    search: () => ({ open: find.open, query: find.query, total: find.hits.length, cur: find.cur }),
    /* B10 虚拟滚动体检（与 metrics 同一纪律：只读，产品页不读，取证台与 Overview 才读）。
       rendered=回滚区真正建出来的行数；domLines=输出区里全部 .term__line（含屏面），
       判据的「DOM ≤200」量的就是它；toTop=回顶钮此刻是否露着。 */
    view: () => ({
      first: view.first, last: view.last, hist: screen.scrollback.length,
      /* shown=回滚区此刻**该露出**的行数（备屏或应用窗运行中＝0，见 shownHist）；
         取证台拿它对照 DOM 行数判「有没有旧帧压在画面上方」，hist 仍是模型真值。 */
      shown: shownHist(), alt: Boolean(screen.alt), appRunning: canaryArmed,
      rendered: scrollBox.children.length,
      domLines: out.querySelectorAll('.term__line').length,
      scrollTop: out.scrollTop, scrollHeight: out.scrollHeight,
      rowH: chh, toTop: !topBtn.hidden,
    }),
    /* 回滚区的**全量**纯文本行，取自模型不取自 DOM。B10 之后 DOM 只是窗口，
       从 DOM 反推历史会把「没渲染」读成「重折丢了」（B2 那条判据当场就这样假红）。
       口径与取证台 rowPlain 一致：剔除宽字符的零宽补位段 + 去行尾补白。 */
    scrollRows: () => screen.scrollback.map((segs) => segs
      .filter((s) => s.kind !== 'fill')
      .map((s) => s.text)
      .join('')
      .replace(/\s+$/g, '')),
    /* 批㊼ E5：设置面改完字号/行高/padding 后重量网格。容器净尺寸没变 →
       ResizeObserver 不会再来第二次，行列会永远停在旧字宽算出的那组数——
       与「等宽字体异步到位」同一类坑，故补同一个口子。resizedOnce 复位是走
       「首次量到真实尺寸」那条**同步**通道（批㊸④ 开的口），设置改动不该等
       150ms 稳定窗；schedule() 负责把光标格按新行高重画。 */
    refit() {
      if (dead) return;
      resizedOnce = false;
      fit();
      schedule();
    },
    destroy() {
      dead = true;
      cwdSubs.clear();
      if (exitCb) { const cb = exitCb; exitCb = null; cb(null); }
      if (sid) conn.sendTerm({ type: 'term.close', session_id: sid });
      for (const fn of unsubs) { try { fn(); } catch { /* 各自清理 */ } }
      if (raf !== null) cancelAnimationFrame(raf);
      clearTimeout(resizeTimer);
      clearTimeout(fallbackTimer);
      clearTimeout(attachTimer);
      if (standalone) delete main.dataset.flush;
    },
  };
}
