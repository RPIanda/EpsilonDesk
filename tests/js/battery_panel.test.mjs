// node --test tests/js/battery_panel.test.mjs
// 电池面板纯函数（真实字段映射/缺失诚实落 "-"）+ 三端接线与样式不变量。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import {
  formatBatterySize,
  formatBatteryCycles,
  formatBatteryDuration,
  formatChargeRate,
  batteryStatusText,
  batteryPanelModel,
} from '../../web/desk/js/battery-panel.js';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const panelJs = read('web/desk/js/battery-panel.js');
const panelCss = read('web/desk/css/battery-panel.css');
const island = read('web/desk/js/island.js');
const mobile = read('web/desk/js/mobile.js');
const html = read('web/desk/index.html');
const mobileHtml = read('web/desk/mobile.html');

/* ---- 1. 字段格式化：缺失一律 "-"，不补 0 不猜 ---- */
assert.equal(formatBatterySize(40), '40Wh');
assert.equal(formatBatterySize(40.04), '40Wh');
assert.equal(formatBatterySize(40.26), '40.3Wh');
assert.equal(formatBatterySize(null), '-');
assert.equal(formatBatterySize(undefined), '-');
assert.equal(formatBatterySize(0), '-');
assert.equal(formatBatteryCycles(0), '0');
assert.equal(formatBatteryCycles(321), '321');
assert.equal(formatBatteryCycles(null), '-');
assert.equal(formatBatteryCycles(undefined), '-');
assert.equal(formatBatteryCycles(-1), '-');
assert.equal(formatBatteryDuration(3600), '1h');
assert.equal(formatBatteryDuration(3660), '1h 1m');
assert.equal(formatBatteryDuration(45), '1m');
assert.equal(formatBatteryDuration(0), '-');
assert.equal(formatBatteryDuration(null), '-');
assert.equal(formatChargeRate(45), '45W');
assert.equal(formatChargeRate(45.26), '45.3W');
assert.equal(formatChargeRate(0), '-');
assert.equal(formatChargeRate(null), '-');

/* ---- 2. 状态文案与面板模型（参考图 2 的场景：99% FULLY CHARGED） ---- */
assert.equal(batteryStatusText(null), 'NO BATTERY');
assert.equal(batteryStatusText({ present: false, percent: 50 }), 'NO BATTERY');
assert.equal(batteryStatusText({ present: true, percent: 99, charging: true, fully_charged: true }), 'FULLY CHARGED');
assert.equal(batteryStatusText({ present: true, percent: 100, charging: true }), 'FULLY CHARGED');
assert.equal(batteryStatusText({ present: true, percent: 55, charging: true }), 'CHARGING');
assert.equal(batteryStatusText({ present: true, percent: 55, charging: false }), 'ON BATTERY');

{
  const full = batteryPanelModel({
    present: true, percent: 99, charging: true, fully_charged: true,
    energy_full_design_wh: 40, charge_cycles: null,
    time_to_full_seconds: 1800, charge_rate_w: 45,
  });
  assert.equal(full.present, true);
  assert.equal(full.percent, 99);
  assert.equal(full.percentText, '99%');
  assert.equal(full.status, 'FULLY CHARGED');
  assert.equal(full.charging, false, '已充满时 Time to full / Charging 必须落 "-"');
  assert.equal(full.sizeText, '40Wh');
  assert.equal(full.cyclesText, '-');
  assert.equal(full.timeToFullText, '-');
  assert.equal(full.chargingText, '-');
}
{
  const charging = batteryPanelModel({
    present: true, percent: 54.6, charging: true,
    energy_full_design_wh: 60, charge_cycles: 120,
    time_to_full_seconds: 3600, charge_rate_w: 45.2,
  });
  assert.equal(charging.percentText, '55%');
  assert.equal(charging.status, 'CHARGING');
  assert.equal(charging.charging, true);
  assert.equal(charging.sizeText, '60Wh');
  assert.equal(charging.cyclesText, '120');
  assert.equal(charging.timeToFullText, '1h');
  assert.equal(charging.chargingText, '45.2W');
}
{
  const discharging = batteryPanelModel({
    present: true, percent: 30, charging: false,
    energy_full_design_wh: 50, charge_cycles: 321, time_to_full_seconds: 99, charge_rate_w: 12,
  });
  assert.equal(discharging.status, 'ON BATTERY');
  assert.equal(discharging.charging, false);
  assert.equal(discharging.timeToFullText, '-');
  assert.equal(discharging.chargingText, '-');
  assert.equal(discharging.cyclesText, '321');
}
{
  const absent = batteryPanelModel(null);
  assert.equal(absent.present, false);
  assert.equal(absent.percent, null);
  assert.equal(absent.percentText, '—');
  assert.equal(absent.status, 'NO BATTERY');
  assert.equal(absent.sizeText, '-');
  assert.equal(absent.cyclesText, '-');
  assert.equal(absent.timeToFullText, '-');
  assert.equal(absent.chargingText, '-');
}
{
  const partial = batteryPanelModel({ present: true, percent: 42, charging: false });
  assert.equal(partial.percentText, '42%');
  assert.equal(partial.sizeText, '-');
  assert.equal(partial.cyclesText, '-');
  assert.equal(partial.timeToFullText, '-');
  assert.equal(partial.chargingText, '-');
}

/* ---- 3. 面板 DOM/文案/三端接线 ---- */
assert.match(panelJs, /h\('span\.battery-panel__icon'/);
assert.match(panelJs, /h\('div\.battery-panel__title', \{\}, 'Battery'\)/);
assert.match(panelJs, /pair\('Battery size', sizeV\)/);
assert.match(panelJs, /pair\('Charge cycles', cyclesV\)/);
assert.match(panelJs, /pair\('Time to full', timeV\)/);
assert.match(panelJs, /pair\('Charging', rateV\)/);
assert.match(panelJs, /role: 'progressbar'/);
assert.match(panelJs, /iconEl\.textContent = barBatteryIcon\(battery\);/);
assert.match(panelJs, /element\.dataset\.state = /);

assert.match(island, /import \{ createBatteryPanel \} from '\.\/battery-panel\.js';/);
assert.match(island, /dataset: \{ slot: 'battery' \}/);
assert.match(island, /'aria-controls': 'batteryPanel', 'aria-expanded': 'false'/);
assert.match(island, /function setBatt\(on\)/);
assert.match(island, /if \(on\) \{ setCal\(false\); setRes\(false\); setNet\(false\); \}/);
assert.match(island, /batterySlot\.addEventListener\('click', \(ev\) => \{\s*if \(!barOn\) return;/);
assert.match(island, /if \(battOpen && !inside\('\.battery-panel, \.island__slot\[data-slot="battery"\]'\)\) setBatt\(false\);/);
assert.match(island, /if \(battOpen\) \{ ev\.stopPropagation\(\); setBatt\(false\); \}/);
assert.match(island, /batteryPanel\.render\(battery\);/);
assert.match(island, /batterySlot\.append\(barNf\(nf\.barBatteryIcon\(battery\)\)\);/);

assert.match(mobile, /import \{ createBatteryPanel \} from '\.\/battery-panel\.js';/);
assert.match(mobile, /statusbar\.append\(batteryPanel\.element\);/);
assert.match(mobile, /batSlot\.addEventListener\('click', \(ev\) => \{\s*ev\.stopPropagation\(\);\s*setBatteryOpen\(!batteryOpen\);/);
assert.match(mobile, /batSlot\.addEventListener\('keydown',[\s\S]*?ev\.key !== 'Enter' && ev\.key !== ' '[\s\S]*?setBatteryOpen\(!batteryOpen\);/);
assert.match(mobile, /setBatteryOpen\(false\);\s*return;\s*\}\s*batSlot\.hidden = false;/);
assert.match(mobile, /if \(!batteryOpen \|\| ev\.key !== 'Escape'\) return;/);
assert.match(mobile, /batteryPanel\.render\(battery\);/);
assert.match(mobileHtml, /<button type="button" class="statusbar__slot" data-slot="battery"[\s\S]*?aria-haspopup="dialog"[\s\S]*?aria-controls="batteryPanel"[\s\S]*?aria-expanded="false"[\s\S]*?hidden>/);

assert.match(html, /<link rel="stylesheet" href="\.\/css\/battery-panel\.css">/);
assert.match(mobileHtml, /<link rel="stylesheet" href="\.\/css\/battery-panel\.css">/);
assert.ok(html.indexOf('./css/battery-panel.css') > html.indexOf('./css/radio-audio.css'),
  'battery-panel.css 必须排在 radio-audio.css 之后');
assert.ok(mobileHtml.indexOf('./css/battery-panel.css') > mobileHtml.indexOf('./css/radio-audio.css'),
  '移动页 battery-panel.css 必须排在 radio-audio.css 之后');

/* ---- 4. 样式：与其它面板同套且禁止硬编码色值 ---- */
assert.match(panelCss, /\.battery-panel \{[\s\S]*?position: absolute;[\s\S]*?top: 100%;/);
assert.match(panelCss, /\.battery-panel \{[\s\S]*?background: color-mix\(in srgb, var\(--island-bar-bg, var\(--c-bg\)\) 80%, transparent\);/);
assert.match(panelCss, /\.battery-panel \{[\s\S]*?border-radius: 4px;/);
assert.match(panelCss, /\.battery-panel \{[\s\S]*?box-shadow: var\(--shadow-float\);/);
assert.match(panelCss, /\.battery-panel__bar \{[\s\S]*?height: 8px;[\s\S]*?border-radius: 999px;/);
assert.match(panelCss, /\.battery-panel__stats \{[\s\S]*?display: flex;/);
assert.match(panelCss, /\.battery-panel__rule \{/);
assert.match(panelCss, /\.statusbar \.battery-panel \{[\s\S]*?right: 8px;/);
assert.match(panelCss, /\.statusbar \.battery-panel \{[\s\S]*?--island-fg: currentColor;[\s\S]*?--shadow-float:/,
  '移动页电池面板必须就地绑定面板令牌（与 radio-audio.css 同义）');
assert.doesNotMatch(panelCss, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/, 'battery-panel.css 禁止硬编码色值');

for (const [name, src] of [['battery-panel.js', panelJs]]) {
  assert.doesNotMatch(src, /\.innerHTML\b|innerHTML\s*=/, `${name} 禁止 innerHTML`);
}

console.log('battery_panel: 字段格式化 / 状态模型 / 三端接线 / 样式不变量 全过');
