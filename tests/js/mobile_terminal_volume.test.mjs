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

/* ---- 3. 移动端音量槽：Nerd Font 字形 + Omarchy header / OUTPUT+INPUT 面板 ------ */
assert.match(radio, /import \{ barVolumeIcon, volumeLevelNameEn \} from '\.\/nerd-bar\.js';/);
assert.match(radio, /h\('span\.radio-audio__nf'/);
assert.match(radio, /toggleBtn\.replaceChildren\(nfGlyph\(barVolumeIcon\(volume, muted \|\| state === 'error'\)\)\);/);
assert.match(radio, /h\('div\.radio-volume\[hidden\]'/);
assert.match(radio, /h\('div\.radio-volume__title', \{\}, 'Audio'\)/);
assert.match(radio, /h\('span\.radio-volume__hero-sub'\)/);
assert.match(radio, /h\('button\.radio-volume__toggle'[\s\S]*?role: 'switch'/);
assert.match(radio, /makeVolumeBlock\('OUTPUT'\)/);
assert.match(radio, /makeVolumeBlock\('INPUT'\)/);
assert.match(radio, /h\('span\.radio-volume__block-label', \{\}, label\)/);
assert.match(radio, /h\('input\.radio-volume__slider',\s*\{[\s\S]*?min: '0', max: '100', step: '5'/);
assert.match(radio, /h\('progress\.radio-volume__slider-bg'/);
assert.match(radio, /h\('progress\.radio-volume__meter'/);
assert.match(radio, /sliderEl\.addEventListener\('input',[\s\S]*?setVolume\(Number\(sliderEl\.value\) \/ 100\);/);
assert.match(radio, /ev\.key !== 'Escape'/);
assert.match(radio, /function useVolumePanel\(\)/);
assert.match(radio, /useVolumePanel,/);
assert.doesNotMatch(radio, /switchEl|toggleAudible|levelEl|pctEl|radio-volume__(?:switch|level|pct|hero-text|row|label|section)/,
  '音量面板不回到旧开关/档位/设备列表结构');
assert.doesNotMatch(radio, /'SOURCES'|radio-volume__(?:devices|sources)/);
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
assert.match(mobileCss, /--status-h: 32px;/);
{
  const slotBlock = mobileCss.match(/^\.statusbar__slot \{[^}]*\}/m);
  assert.ok(slotBlock, '缺 .statusbar__slot 样式块');
  assert.match(slotBlock[0], /min-width: 30px;/, '手机槽位触摸热区宽度保持 30px');
  assert.match(slotBlock[0], /height: var\(--status-h\);/, '手机槽位触摸热区高度跟随状态栏 32px');
  const nfBlock = mobileCss.match(/^\.statusbar__nf \{[^}]*\}/m);
  assert.ok(nfBlock, '缺 .statusbar__nf 样式块');
  assert.match(nfBlock[0], /width: 20px;/);
  assert.match(nfBlock[0], /height: 20px;/);
  assert.match(nfBlock[0], /font-size: 20px;/);
}
assert.match(radioCss, /\.statusbar__radio \.radio-audio \{ gap: 0; \}/);
assert.match(radioCss, /\.statusbar__radio \{[\s\S]*?--bar-ico: 20px;/);
assert.match(radioCss, /\.statusbar__radio \.radio-audio__btn \{[\s\S]*?width: 30px;[\s\S]*?height: var\(--status-h, 32px\);/);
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
assert.match(radioCss, /\.radio-volume__hero-sub \{/);
assert.match(radioCss, /\.radio-volume__toggle \{/);
assert.match(radioCss, /\.radio-volume__rule \{/);
assert.match(radioCss, /\.radio-volume__block-label \{/);
assert.match(radioCss, /\.radio-volume__percent \{/);
assert.match(radioCss, /\.radio-volume__slider-bg::-webkit-progress-value/);
assert.match(radioCss, /\.radio-volume__meter \{/);
assert.match(radioCss, /\.radio-volume__title \{/);
assert.match(radioCss, /\.radio-volume__slider::-webkit-slider-thumb/);
assert.doesNotMatch(radioCss, /\.radio-volume__(?:devices|sources)/,
  '面板不得保留设备列表 / 音源区样式');
assert.doesNotMatch(radioCss, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsl[a]?\(/,
  'radio-audio.css 禁止硬编码色值');

/* ---- 5. 电池面板三端接线：点按槽位开关 / 真实字段 / 移动端同样可用 ------- */
assert.match(mobile, /import \{ createBatteryPanel \} from '\.\/battery-panel\.js';/);
assert.match(mobile, /const batteryPanel = createBatteryPanel\(\);\s*statusbar\.append\(batteryPanel\.element\);/);
assert.match(mobile, /batSlot\.addEventListener\('click',[\s\S]*?setBatteryOpen\(!batteryOpen\);/);
assert.match(mobile, /\.battery-panel, \.statusbar__slot\[data-slot="battery"\]/);
assert.match(mobile, /if \(!batteryOpen \|\| ev\.key !== 'Escape'\) return;/);
assert.match(mobile, /batteryPanel\.render\(battery\);/);
assert.match(island, /import \{ createBatteryPanel \} from '\.\/battery-panel\.js';/);
assert.match(island, /const batteryPanel = createBatteryPanel\(\);/);
assert.match(island, /batterySlot\.addEventListener\('click',[\s\S]*?setBatt\(!battOpen\);/);
assert.match(island, /batteryPanel\.render\(battery\);/);
assert.match(mobileHtml, /<button type="button" class="statusbar__slot" data-slot="battery"[\s\S]*?aria-haspopup="dialog"[\s\S]*?aria-controls="batteryPanel"/);
assert.match(mobileHtml, /<link rel="stylesheet" href="\.\/css\/battery-panel\.css">/);

console.log('mobile_terminal_volume: 仅终端应用 / 顶栏紧凑间距 / 音量槽面板 / 网口电池状态 全过');
