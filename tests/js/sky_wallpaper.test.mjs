// node --test tests/js/sky_wallpaper.test.mjs
// 三端统一像素星云壁纸：桌面/平板与手机都渲染同一张静态图 assets/wallpaper-pixel-nebula.png。
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, statSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const url = (p) => new URL(`../../${p}`, import.meta.url);
const main = read('web/desk/js/main.js');
const mobile = read('web/desk/js/mobile.js');
const html = read('web/desk/index.html');
const mobileHtml = read('web/desk/mobile.html');
const desktopCss = read('web/desk/css/desktop.css');
const mobileCss = read('web/desk/css/mobile.css');
const theme = JSON.parse(read('web/desk/assets/themes/tokyo-night/theme.json'));

/* ---- 1. 壁纸资产：1440×810 像素星云（README 截图背景源图，逐字节钉住） ---- */
const assetPath = 'web/desk/assets/wallpaper-pixel-nebula.png';
assert.ok(existsSync(url(assetPath)), '缺像素星云壁纸资产');
const asset = readFileSync(url(assetPath));
assert.equal(asset.subarray(1, 4).toString('latin1'), 'PNG', '像素星云必须是 PNG');
assert.equal(asset.readUInt32BE(16), 1440, '像素星云宽度应为 1440');
assert.equal(asset.readUInt32BE(20), 810, '像素星云高度应为 810');
assert.ok(statSync(url(assetPath)).size > 100_000, '像素星云资产大小异常');
assert.equal(createHash('sha256').update(asset).digest('hex'),
  '3ded70efc40fad4cec993e23dec4c7fee43e551015237708d56d24cb727dcb19',
  '像素星云资产被改动：恢复用源图 sha256 漂移');
assert.equal(theme.wallpaper.file, 'wallpaper-pixel-nebula.png', '主题包声明的壁纸必须是像素星云');
assert.equal(theme.wallpaper.width, 1440);
assert.equal(theme.wallpaper.height, 810);

/* ---- 2. 桌面/平板与手机页面都渲染同一张 <img class="desk__wall-img"> ---- */
const imgRe = /<img class="desk__wall-img" src="\.\/assets\/wallpaper-pixel-nebula\.png"/;
assert.match(html, imgRe, '桌面/平板壁纸层必须引用像素星云');
assert.match(mobileHtml, imgRe, '手机壁纸层必须引用像素星云');
const wall = html.match(/<div id="desk-wall" class="desk__wall" aria-hidden="true">([\s\S]*?)<\/div>/);
assert.ok(wall, 'index.html 必须有 #desk-wall 壁纸层');
assert.match(wall[1], /<img class="desk__wall-img"/, '#desk-wall 必须放壁纸 img');
assert.doesNotMatch(wall[1], /<canvas|class="desk__shade"/, '桌面壁纸层不再放程序化画布');
const desk = mobileHtml.match(/<section class="desk" id="desk"[^>]*>([\s\S]*?)<\/section>/);
assert.ok(desk, 'mobile.html 必须有 #desk');
assert.match(desk[1], /<img class="desk__wall-img"/, '#desk 必须放壁纸 img');
assert.doesNotMatch(desk[1], /<canvas|class="desk__shade"/, '手机壁纸层不再放程序化画布');

/* ---- 3. 程序化星空脚本退役：不再被两端 import，也不再留在仓库 ---- */
assert.doesNotMatch(main, /mobile_sky/);
assert.doesNotMatch(mobile, /mobile_sky/);
assert.equal(existsSync(url('web/desk/js/mobile_sky.js')), false, 'mobile_sky.js 已无引用，应删除');

/* ---- 4. 两端样式都按 cover 铺满，残留的 .sky 画布规则清掉 --------------- */
assert.match(desktopCss, /\.desk__wall-img \{[\s\S]*?object-fit: cover;/);
assert.doesNotMatch(desktopCss, /\.desk__wall \.sky\b/);
assert.doesNotMatch(desktopCss, /\.desk__wall \.desk__shade\b/);
assert.match(mobileCss, /\.desk__wall-img \{[\s\S]*?object-fit: cover;/);
assert.doesNotMatch(mobileCss, /^\.sky\s*\{/m);
assert.doesNotMatch(mobileCss, /^\.desk__shade\s*\{/m);

console.log('sky_wallpaper: 三端渲染同一张像素星云静态壁纸 全过');
