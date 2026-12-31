// node --test tests/js/mobile_terminal_volume.test.mjs
// 手机端只保留终端应用 + 顶栏紧凑间距/音量槽/网口与电池状态对齐桌面端。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const mobile = read('web/desk/js/mobile.js');
const radio = read('web/desk/js/radio-audio.js');
const mobileHtml = read('web/desk/mobile.html');
const mobileCss = read('web/desk/css/mobile.css');
const radioCss = read('web/desk/css/radio-audio.css');
const desktop = read('web/desk/js/desktop.js');
const main = read('web/desk/js/main.js');
const island = read('web/desk/js/island.js');

/* ---- 1. 手机端应用白名单：只留 terminal -------------------------------- */
assert.match(mobile, /const MOBILE_APP_KEYS = \['terminal'\];/);
assert.match(mobile, /const COL_DEFS = \[\s*\{ col: 'terminal', apps: \['terminal'\] \},\s*\];/);
assert.match(mobile, /APPS = loadedApps\.filter\(\(app\) => MOBILE_APP_KEYS\.includes\(app\.key\)\);/);
assert.match(mobile, /function handleSuper\(k\) \{\s*if \(k !== 't'\) return;/);
for (const key of ['yazi', 'fzf', 'pnana', 'lazygit', 'btop', 'glow', 'spark']) {
  assert.doesNotMatch(mobile, new RegExp(`['"\`]${key}['"\`]`, 'i'), `mobile.js 不应再有 ${key} 入口`);
}
assert.doesNotMatch(mobile, /openLauncher\(['"](yazi|btop|pnana)['"]\)/);

/* ---- 2. 网口/系统资源/电池状态对齐桌面 island.js ----------------------- */
assert.match(mobile, /api\.soft\(api\.netStatus\(\{ ping: false \}\)\)\.then\(\(body\) => \{/);
assert.match(mobile, /netInfo = body\.status && typeof body\.status === 'object' \? body\.status : null;/);
assert.match(mobile, /networkHeading\(st\)/);
assert.match(mobile, /netSlot\.dataset\.state = connected \? 'on' : 'off';/);
assert.match(mobile, /barNetworkIcon\(connected, connectivity\)/);
assert.match(mobile, /barBatteryIcon\(battery\)/);
assert.match(mobile, /batSlot\.dataset\.state = 'on';/);
assert.match(mobile, /const label = battery\.charging \? `充电中 \$\{pct\}%` : `电池 \$\{pct\}%`;/);

/* ---- 3. 移动端音量槽：Nerd Font 字形 + 精简 Audio 面板 ---------------- */
assert.match(radio, /import \{ barVolumeIcon \} from '\.\/nerd-bar\.js';/);
assert.match(radio, /h\('span\.radio-audio__nf'/);
assert.match(radio, /toggleBtn\.replaceChildren\(nfGlyph\(barVolumeIcon\(volume, state === 'error'\)\)\);/);
assert.match(radio, /h\('div\.radio-volume\[hidden\]'/);
assert.match(radio, /h\('div\.radio-volume__title', \{\}, 'Audio'\)/);
assert.match(radio, /h\('input\.radio-volume__slider',\s*\{[\s\S]*?min: '0', max: '100', step: '5'/);
assert.match(radio, /sliderEl\.addEventListener\('input',[\s\S]*?setVolume\(Number\(sliderEl\.value\) \/ 100\);/);
assert.match(radio, /ev\.key !== 'Escape'/);
assert.match(radio, /function useVolumePanel\(\)/);
assert.match(radio, /useVolumePanel,/);
assert.doesNotMatch(radio, /switchEl|toggleAudible|levelEl|pctEl|radio-volume__(?:switch|level|pct|hero-text|row|label|section)/,
  '音量面板只保留 Audio 标题 + 一枚音量滑杆');
assert.match(mobile, /radioMount\.append\(radioAudio\.element\);\s*radioAudio\.useVolumePanel\(\);/);
assert.match(mobileHtml, /id="statusbarRadio" role="group" aria-label="音量"/);

/* 三端统一音量槽：手机/平板/桌面都走 useVolumePanel，只留音量图标 + 同套面板。 */
assert.doesNotMatch(desktop, /useVolumePanel/);
assert.match(main, /radioAudio\.useVolumePanel\(\);/);
assert.doesNotMatch(island, /useVolumePanel/);
assert.match(radio, /toggleBtn\.addEventListener\('click', \(ev\) => \{\s*ev\.stopPropagation\(\);\s*setPanelOpen\(!panelOpen\);/);
assert.doesNotMatch(radio, /if \(volumeMode\)|if \(enabled\) disable\(\);\s*else enable\(\);/);
assert.doesNotMatch(radio, /muteBtn|radio-audio__mute/);
{
  const right = mobileHtml.match(/<div class="statusbar__right">([\s\S]*?)<\/div>/);
  assert.ok(right, 'mobile.html 必须有 statusbar__right');
  const order = ['data-slot="net"', 'id="statusbarRadio"', 'data-slot="sysmon"', 'data-slot="battery"']
    .map((needle) => right[1].indexOf(needle));
  assert.ok(order.every((i) => i >= 0), '右簇必须包含网口/系统资源/电池/音量四槽');
  assert.deepEqual(order, [...order].sort((a, b) => a - b), '右簇顺序必须是 网口→音量→系统资源→电池');
  assert.ok(mobileHtml.indexOf('id="statusbarRadio"') > mobileHtml.indexOf('class="statusbar__right"'),
    '音量槽必须在顶栏右簇内');
}
assert.doesNotMatch(mobile, /statusbarRadio[^\n]*statusbar__center/);

/* ---- 4. 顶栏紧凑间距 + 面板样式（只用主题 token/color-mix，无硬编码色值） */
assert.match(mobileCss, /\.statusbar \{[\s\S]*?gap: 4px;[\s\S]*?padding: 0 8px;/);
assert.match(mobileCss, /\.statusbar__clock \{[\s\S]*?padding: 0 4px;/);
assert.match(mobileCss, /\.statusbar__right \{ display: inline-flex; align-items: center; gap: 4px;/);
assert.match(mobileCss, /\.statusbar__slot \{[\s\S]*?gap: 2px;/);
assert.match(radioCss, /\.statusbar__radio \.radio-audio \{ gap: 0; \}/);
assert.match(radioCss, /\.statusbar__radio \{[\s\S]*?--bar-ico: 22px;/);
assert.match(radioCss, /\.statusbar__radio \.radio-audio__btn \{[\s\S]*?width: 30px;[\s\S]*?height: var\(--status-h, 36px\);/);
assert.match(radioCss, /\.radio-audio__nf \{[\s\S]*?font-family: "JetBrainsMono Nerd Font"/);
assert.match(radioCss, /\.radio-audio__nf \{[\s\S]*?font-size: var\(--bar-ico, 1rem\);/);
assert.match(radioCss, /\.radio-volume \{[\s\S]*?position: absolute;[\s\S]*?top: 100%;/);
assert.match(radioCss, /\.radio-volume \{[\s\S]*?background: color-mix\(in srgb, var\(--island-bar-bg, var\(--c-bg\)\) 80%, transparent\);/,
  '手机音量面板必须与网口/资源面板同套 80% 透底');
assert.match(radioCss, /\.radio-volume \{[\s\S]*?border-radius: 4px;/);
assert.match(radioCss, /\.radio-volume \{[\s\S]*?box-shadow: var\(--shadow-float\);/);
assert.match(radioCss, /\.statusbar__radio \.radio-volume \{ right: 8px; \}/);
assert.match(radioCss, /\.radio-volume\[hidden\] \{ display: none; \}/);
assert.match(radioCss, /\.radio-volume__hero \{/);
assert.match(radioCss, /\.radio-volume__title \{/);
assert.match(radioCss, /\.radio-volume__slider::-webkit-slider-thumb/);
assert.doesNotMatch(radioCss, /\.radio-volume__(?:switch|thumb|level|pct|hero-text|section|row|label)/,
  '精简面板不得保留开关/档位/输入输出样式');
assert.doesNotMatch(radioCss, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsl[a]?\(/,
  'radio-audio.css 禁止硬编码色值');

console.log('mobile_terminal_volume: 仅终端应用 / 顶栏紧凑间距 / 音量槽面板 / 网口电池状态 全过');
