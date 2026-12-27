// node --test tests/js/sky_wallpaper.test.mjs
// 三端统一像素星空壁纸：手机保持，桌面/平板复用 mobile_sky.js + 同一套画布结构。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const sky = read('web/desk/js/mobile_sky.js');
const main = read('web/desk/js/main.js');
const mobile = read('web/desk/js/mobile.js');
const html = read('web/desk/index.html');
const mobileHtml = read('web/desk/mobile.html');
const desktopCss = read('web/desk/css/desktop.css');
const mobileCss = read('web/desk/css/mobile.css');

/* ---- 1. 共用绘制脚本：手机走 #desk，桌面/平板回退到画布父层 #desk-wall ---- */
assert.match(sky, /const desk = \$\('#desk'\) \|\| \(c1 && c1\.parentElement\);/);
assert.match(sky, /if \(!c1 \|\| !c2 \|\| !desk\) return \{ start\(\) \{\} \};/);
assert.match(sky, /const PIX = 3;/);
assert.match(sky, /requestAnimationFrame\(loop\)/);
assert.match(sky, /prefers-reduced-motion: reduce/);

assert.match(mobile, /import '\.\/mobile_sky\.js';/);
assert.match(main, /import '\.\/mobile_sky\.js';/);

/* ---- 2. 手机端保持原画布结构 ------------------------------------------- */
assert.match(mobileHtml, /<canvas class="sky" id="sky" aria-hidden="true"><\/canvas>/);
assert.match(mobileHtml, /<canvas class="sky" id="skyTwinkle" aria-hidden="true"><\/canvas>/);
assert.match(mobileHtml, /<div class="desk__shade" aria-hidden="true"><\/div>/);
assert.match(mobileHtml, /id="desk"/);

/* ---- 3. 桌面/平板：照片壁纸替换为同款像素星空画布 + 暗角 --------------- */
const wall = html.match(/<div id="desk-wall" class="desk__wall" aria-hidden="true">([\s\S]*?)<\/div>/);
assert.ok(wall, 'index.html 必须有 #desk-wall 壁纸层');
const layers = ['id="sky"', 'id="skyTwinkle"', 'class="desk__shade"']
  .map((needle) => wall[1].indexOf(needle));
assert.ok(layers.every((i) => i >= 0), '桌面壁纸层必须包含 #sky / #skyTwinkle / .desk__shade');
assert.deepEqual(layers, [...layers].sort((a, b) => a - b), '桌面壁纸层顺序应为 静态星空→闪烁层→暗角');
assert.doesNotMatch(wall[1], /<img\b|desk__wall-img/, '桌面不再渲染照片壁纸');
assert.doesNotMatch(html.replace(/<!--[\s\S]*?-->/g, ''), /wallpaper-liftoff-dusk\.webp/, 'index.html 不再引用照片壁纸');

/* ---- 4. 桌面样式与 mobile.css 同口径（像素画布 + 暗角渐变） ------------- */
assert.match(desktopCss, /\.desk__wall \.sky \{[\s\S]*?position: absolute;[\s\S]*?image-rendering: pixelated;/);
assert.match(desktopCss, /\.desk__wall \.desk__shade \{[\s\S]*?linear-gradient\([\s\S]*?radial-gradient\(/);
assert.match(mobileCss, /\.sky \{[\s\S]*?image-rendering: pixelated;/);
assert.match(mobileCss, /\.desk__shade \{[\s\S]*?linear-gradient\([\s\S]*?radial-gradient\(/);

console.log('sky_wallpaper: 手机保持 / 桌面平板复用同一像素星空壁纸 全过');
