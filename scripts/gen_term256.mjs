// 终端 256 色令牌表生成器（M1 批㊹，2026-10-23）
// 用法：node scripts/gen_term256.mjs [raw|adapt] > out.css
//   raw   = xterm-256 原色照抄（色相亮度全保真）
//   adapt = 色相/饱和度保真、明度压进纸面可读带（默认推荐）
// 0..15 不在此表内：仍由 components.css 的 color-mix 四色派生，语义不动。
const MODE = process.argv[2] === 'raw' ? 'raw' : 'adapt';

/* ---- xterm-256 基准：16..231 六阶立方，232..255 灰阶 ------------------ */
const CUBE = [0, 0x5f, 0x87, 0xaf, 0xd7, 0xff];
function xterm(n) {
  if (n < 16) throw new Error('0..15 由主题派生，不生成');
  if (n >= 232) { const v = 8 + (n - 232) * 10; return [v, v, v]; }
  const t = n - 16;
  return [CUBE[Math.floor(t / 36) % 6], CUBE[Math.floor(t / 6) % 6], CUBE[t % 6]];
}

/* ---- sRGB ⇄ Oklab（无依赖，照 Björn Ottosson 的矩阵） ------------------ */
const lin = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const gam = (c) => (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055);
function toOklab(r, g, b) {
  const R = lin(r / 255), G = lin(g / 255), B = lin(b / 255);
  const l = Math.cbrt(0.4122214708 * R + 0.5363325363 * G + 0.0514459929 * B);
  const m = Math.cbrt(0.2119034982 * R + 0.6806995451 * G + 0.1073969566 * B);
  const s = Math.cbrt(0.0883024617 * R + 0.2817188376 * G + 0.6299787005 * B);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}
function toSrgb(L, A, B) {
  const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3;
  const m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3;
  const s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3;
  return [
    gam(4.0767416621 * l - 3.3077115913 * m + 0.2309698746 * s),
    gam(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s),
    gam(-0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s),
  ];
}
const hex = (n255) => Math.round(Math.max(0, Math.min(1, n255)) * 255).toString(16).padStart(2, '0');

/* ---- adapt：明度带 + 彩度上限 ----------------------------------------
   256 色表是固定可读带：xterm 原表的 #ffff00 那类高亮色在浅色终端上作
   前景字看不见，#000000 那类在深色层又糊成一片。所以只动明度：
   把 L 单调压进一个中段带，色相 H 原样保留、彩度只削不增（上限 0.135）。
   本表与壳层 --c-bg 无关：桌面壳 2026-12-13 起固定 Tokyo Night 夜色，
   终端 ANSI 0..15 仍由主题包给色，这张 16..255 只是程序输出的兜底阶梯。 */
const BAND_HUE = [0.44, 0.72];
const BAND_GRAY = [0.38, 0.82];
const C_MAX = 0.135;
function adapt(r, g, b, gray) {
  const [L, A, B] = toOklab(r, g, b);
  const C = Math.hypot(A, B);
  const H = Math.atan2(B, A);
  const [lo, hi] = gray ? BAND_GRAY : BAND_HUE;
  const L2 = lo + (hi - lo) * Math.max(0, Math.min(1, (L - 0.0) / 1.0));
  const C2 = Math.min(C, C_MAX);
  const [R, G, Bl] = toSrgb(L2, C2 * Math.cos(H), C2 * Math.sin(H));
  return `#${hex(R)}${hex(G)}${hex(Bl)}`;
}

const lines = [];
lines.push(`/* 终端 256 色令牌表 —— MODE=${MODE}，由 scripts/gen_term256.mjs 生成，勿手改 */`);
lines.push(':root {');
for (let n = 16; n < 256; n += 1) {
  const [r, g, b] = xterm(n);
  const gray = n >= 232 || (r === g && g === b);
  const v = MODE === 'raw'
    ? `#${hex(r / 255)}${hex(g / 255)}${hex(b / 255)}`
    : adapt(r, g, b, gray);
  lines.push(`  --t-${n}: ${v};`);
}
lines.push('}');
lines.push('');
for (let n = 16; n < 256; n += 1) {
  lines.push(`.t-fg-${n} { color: var(--t-${n}); } .t-bg-${n} { background: var(--t-${n}); }`);
}
process.stdout.write(`${lines.join('\n')}\n`);
