// node tests/js/nerd_bar.test.mjs
// 顶栏 Nerd Font 字形（Omarchy 官方码位）+ 网口面板模型/文案/后端接线对账。
import assert from 'node:assert/strict';
import { readFileSync, existsSync, statSync } from 'node:fs';
import * as nf from '../../web/desk/js/nerd-bar.js';

const url = (p) => new URL(`../../${p}`, import.meta.url);
const js = readFileSync(url('web/desk/js/island.js'), 'utf8');
const css = readFileSync(url('web/desk/css/island.css'), 'utf8');
const api = readFileSync(url('web/desk/js/api.js'), 'utf8');
const route = readFileSync(url('src/edesk/api/routes/net.py'), 'utf8');
const hex = (ch) => ch.codePointAt(0).toString(16).toUpperCase();

/* ---- 1. 码位：系统资源（显示器）/ 网络 / 电池 --------------------------- */
assert.equal(hex(nf.NF_MONITOR), 'F0379', '系统资源槽必须是 md-monitor U+F0379');
assert.equal(hex(nf.NF_ETHERNET), 'F0200', '网口字形必须是 md-ethernet U+F0200');
assert.equal(hex(nf.NF_ETHERNET_OFF), 'F0202', '受限/断开必须是 md-ethernet_cable_off U+F0202');
assert.equal(hex(nf.NF_BATTERY_FALLBACK), 'F0085', '无电池设备回退必须是满电+闪电电池字形 U+F0085');
assert.equal(hex(nf.NF_VOLUME_LOW), 'F026', '低音量字形必须是 fa-volume_off U+F026');
assert.equal(hex(nf.NF_VOLUME_MEDIUM), 'F027', '中音量字形必须是 fa-volume_low U+F027');
assert.equal(hex(nf.NF_VOLUME_HIGH), 'F028', '高音量字形必须是 fa-volume_up U+F028');
assert.equal(hex(nf.NF_VOLUME_MUTE), 'EEE8', '静音字形必须是 fa-volume_xmark U+EEE8');
assert.equal(nf.BATTERY_DEFAULT_ICONS.length, 10);
assert.equal(nf.BATTERY_CHARGING_ICONS.length, 10);
assert.deepEqual(nf.BATTERY_DEFAULT_ICONS.map(hex),
  ['F007A', 'F007B', 'F007C', 'F007D', 'F007E', 'F007F', 'F0080', 'F0081', 'F0082', 'F0079']);
assert.deepEqual(nf.BATTERY_CHARGING_ICONS.map(hex),
  ['F089C', 'F0086', 'F0087', 'F0088', 'F089D', 'F0089', 'F089E', 'F008A', 'F008B', 'F0085']);
assert.equal(nf.NERD_FONT_CODEPOINTS.length, 27);
assert.equal(new Set(nf.NERD_FONT_CODEPOINTS).size, 27, '子集码位不许重复');
assert.ok(!nf.NERD_FONT_CODEPOINTS.includes(0xF012A), '旧折线图 U+F012A 不再进入顶栏字体子集');
assert.ok(!nf.NERD_FONT_CODEPOINTS.includes(0xF06A5), '插头 U+F06A5 不再进入顶栏字体子集');
for (const ch of [nf.NF_MONITOR, nf.NF_ETHERNET, nf.NF_ETHERNET_OFF, nf.NF_BATTERY_FALLBACK,
  nf.NF_VOLUME_LOW, nf.NF_VOLUME_MEDIUM, nf.NF_VOLUME_HIGH, nf.NF_VOLUME_MUTE,
  ...nf.BATTERY_DEFAULT_ICONS, ...nf.BATTERY_CHARGING_ICONS]) {
  assert.ok(nf.NERD_FONT_CODEPOINTS.includes(ch.codePointAt(0)), `码位 U+${hex(ch)} 不在子集清单`);
}

/* ---- 2. 电池档位与网络图标映射（Omarchy batteryIcon / connectionIcon） -- */
assert.equal(nf.batteryIcon({ present: false, percent: 50, charging: false }), '');
assert.equal(hex(nf.batteryIcon({ percent: 5, charging: false })), 'F007A');
assert.equal(hex(nf.batteryIcon({ percent: 55, charging: false })), 'F007F');
assert.equal(hex(nf.batteryIcon({ percent: 100, charging: false })), 'F0079');
assert.equal(hex(nf.batteryIcon({ percent: 25, charging: true })), 'F0087');
assert.equal(hex(nf.batteryIcon({ percent: 100, charging: true })), 'F0085');
assert.equal(hex(nf.batteryIcon({ percent: 99, charging: false, fully_charged: true })), 'F0085');
assert.equal(hex(nf.barBatteryIcon(null)), 'F0085');
assert.equal(hex(nf.barBatteryIcon({ present: false, percent: 0, charging: false })), 'F0085');
assert.equal(hex(nf.barNetworkIcon(true, 'full')), 'F0200');
assert.equal(hex(nf.barNetworkIcon(false, 'none')), 'F0202');
assert.equal(hex(nf.barNetworkIcon(true, 'portal')), 'F0202');
assert.equal(hex(nf.barNetworkIcon(true, 'limited')), 'F0202');

/* ---- 2b. 顶栏音量槽（Omarchy audio/Panel.qml outputIcon + 档位文案） ------- */
assert.equal(hex(nf.barVolumeIcon(1, false)), 'F028');
assert.equal(hex(nf.barVolumeIcon(0.67, false)), 'F028');
assert.equal(hex(nf.barVolumeIcon(0.66, false)), 'F027');
assert.equal(hex(nf.barVolumeIcon(0.34, false)), 'F027');
assert.equal(hex(nf.barVolumeIcon(0.33, false)), 'F026');
assert.equal(hex(nf.barVolumeIcon(0.05, false)), 'F026');
assert.equal(hex(nf.barVolumeIcon(0, false)), 'EEE8');
assert.equal(hex(nf.barVolumeIcon(1, true)), 'EEE8');
assert.equal(hex(nf.barVolumeIcon(Number.NaN, false)), 'EEE8');
assert.equal(nf.volumeLevelName(1, false), '音乐厅');
assert.equal(nf.volumeLevelName(0.85, false), '派对模式');
assert.equal(nf.volumeLevelName(0.7, false), '开到最大');
assert.equal(nf.volumeLevelName(0.5, false), '平稳律动');
assert.equal(nf.volumeLevelName(0.3, false), '轻松聆听');
assert.equal(nf.volumeLevelName(0.15, false), '低语');
assert.equal(nf.volumeLevelName(0.1, false), '耳语');
assert.equal(nf.volumeLevelName(0, false), '寂静');
assert.equal(nf.volumeLevelName(1, true), '静音');
assert.equal(nf.volumeLevelNameEn(1, false), 'Concert hall');
assert.equal(nf.volumeLevelNameEn(0.9, false), 'Party mode');
assert.equal(nf.volumeLevelNameEn(0.75, false), 'Cranked up');
assert.equal(nf.volumeLevelNameEn(0.5, false), 'Steady groove');
assert.equal(nf.volumeLevelNameEn(0.3, false), 'Easy listening');
assert.equal(nf.volumeLevelNameEn(0.2, false), 'Murmur');
assert.equal(nf.volumeLevelNameEn(0.05, false), 'Whisper');
assert.equal(nf.volumeLevelNameEn(0, false), 'Silenced');
assert.equal(nf.volumeLevelNameEn(1, true), 'Muted');

/* ---- 3. Omarchy 格式化与状态机 ------------------------------------------ */
assert.equal(nf.formatHeaderSpeed(100), '100mbit');
assert.equal(nf.formatHeaderSpeed(2500), '2.5gbit');
assert.equal(nf.formatHeaderSpeed(1000), '1gbit');
assert.equal(nf.formatHeaderSpeed(null), '');
assert.equal(nf.formatBytes(0), '0 B');
assert.equal(nf.formatBytes(1536), '1.5 KB');
assert.equal(nf.formatBytes(1048576), '1.0 MB');
assert.equal(nf.formatBytes(1073741824), '1.00 GB');
assert.equal(nf.formatBytes(-5), '0 B');
assert.equal(nf.formatRate(2048), '2.0 KB/s');
assert.equal(nf.formatPingLatency(12, false), '--');
assert.equal(nf.formatPingLatency(-1, true), 'Timeout');
assert.equal(nf.formatPingLatency(5.24, true), '5.2 ms');
assert.equal(nf.formatPingLatency(12.6, true), '13 ms');
assert.equal(nf.formatPacketLoss(0, false), '--');
assert.equal(nf.formatPacketLoss(0, true), '0%');
assert.equal(nf.formatPacketLoss(25, true), '25%');

const t0 = 1000;
const first = nf.throughputState({}, { iface: 'eth0', rx_bytes: 1000, tx_bytes: 2000 }, t0);
assert.equal(first.downloadRate, 0, '首样本不能造脉冲');
assert.equal(first.uploadRate, 0);
const second = nf.throughputState(first, { iface: 'eth0', rx_bytes: 3048, tx_bytes: 2000 }, t0 + 2);
assert.equal(second.downloadRate, 1024);
assert.equal(second.uploadRate, 0);
const shrink = nf.throughputState(second, { iface: 'eth0', rx_bytes: 100, tx_bytes: 100 }, t0 + 3);
assert.equal(shrink.downloadRate, 0, '计数器回绕/下降必须夹到 0');
const switched = nf.throughputState(second, { iface: 'eth1', rx_bytes: 99999, tx_bytes: 99999 }, t0 + 4);
assert.equal(switched.downloadRate, 0, '换网卡重置');
assert.equal(switched.uploadRate, 0);

const p1 = nf.pingLatencyState({}, { iface: 'eth0', internet_ping_ms: 10, router_ping_ms: 1 }, 24, 5);
assert.equal(p1.internetPingLatency, 10);
assert.equal(p1.internetPingPacketLoss, 0);
const p2 = nf.pingLatencyState(p1, { iface: 'eth0', internet_ping_ms: null }, 24, 5);
assert.equal(p2.internetPingPacketLoss, 50);
assert.equal(p2.internetPingLatency, 10, '丢包不污染平均延迟');
const p3 = nf.pingLatencyState(p2, { iface: 'eth0' }, 24, 5);
assert.deepEqual(p3.internetPingSamples, [], '探针不可用（键缺席）时清空样本');
assert.equal(nf.internetPingReadable(p1.internetPingSamples, 'full'), true);
assert.equal(nf.internetPingReadable(p1.internetPingSamples, 'none'), false);
assert.equal(nf.internetPingReadable([], 'full'), false);

/* ---- 4. 面板文案 / 字段：与 Omarchy QML 原文案一致，且无 DHCP 项 -------- */
assert.deepEqual(nf.NET_DETAIL_LABELS,
  ['Ping', 'Packet Loss', 'Receiving', 'Sending', 'Downloaded', 'Uploaded', 'IP Address', 'Gateway']);
assert.ok(!nf.NET_DETAIL_LABELS.some((x) => /dhcp|dns/i.test(x)), '面板不许出现 DHCP/DNS 字段');
assert.equal(nf.CONNECTION_PHRASES.length, 7);
assert.deepEqual(nf.CONNECTION_PHRASES,
  ['Wiring bits', 'Handling packets', 'Sorting frames', 'Hauling bytes',
    'Routing crumbs', 'Counting collisions', 'Bending light']);
assert.equal(nf.networkHeading({ type: 'ethernet', speed_mbps: 2500 }), 'Ethernet (2.5gbit)');
assert.equal(nf.networkHeading({ type: 'ethernet', speed_mbps: null }), 'Ethernet');
assert.equal(nf.networkHeading({ type: 'wifi', ssid: 'HomeNet' }), 'HomeNet');
assert.equal(nf.networkHeading({ connected: false, iface: '', type: '' }), 'Disconnected');
assert.equal(nf.networkMeta({ type: 'ethernet', connected: true }, 0), 'WIRING BITS');
assert.equal(nf.networkMeta({ type: 'ethernet', connected: true }, 6), 'BENDING LIGHT');
assert.equal(nf.networkMeta({ connected: false, iface: '', type: '' }, 0), 'NOT CONNECTED');
assert.equal(nf.networkMeta({ connected: true, connectivity: 'limited' }, 0), 'LIMITED INTERNET ACCESS');
assert.equal(nf.NET_POLL_MS, 1500);
assert.equal(nf.PHRASE_INTERVAL_MS, 2800);

/* ---- 5. 字体子集与 OFL 许可入库、CSS 接线 ------------------------------- */
for (const p of ['web/desk/assets/fonts/jetbrains-mono-nerd-400.woff2',
  'web/desk/assets/fonts/JetBrainsMonoNerdFont-LICENSE.txt']) {
  assert.ok(existsSync(url(p)), `缺件：${p}`);
  assert.ok(statSync(url(p)).size > 1000, `${p} 大小异常`);
}
const fontHead = readFileSync(url('web/desk/assets/fonts/jetbrains-mono-nerd-400.woff2')).subarray(0, 4).toString('latin1');
assert.equal(fontHead, 'wOF2', '子集必须是 woff2');
const lic = readFileSync(url('web/desk/assets/fonts/JetBrainsMonoNerdFont-LICENSE.txt'), 'utf8');
assert.match(lic, /SIL OPEN FONT LICENSE/);
assert.match(lic, /JetBrains Mono/);
assert.match(css, /@font-face\s*\{\s*font-family: "JetBrainsMono Nerd Font";\s*src: url\('\.\.\/assets\/fonts\/jetbrains-mono-nerd-400\.woff2'\) format\('woff2'\);/);
assert.match(css, /\.island--bar \.island__brand \.island__logo \{[\s\S]*?filter: brightness\(0\) invert\(1\);/,
  '顶栏 epsilon 标必须白色化且不改 SVG/favicon');
assert.match(css, /\.island--bar \.island__nf \{[\s\S]*?color: #fff;/);
assert.match(css, /\.island \{[\s\S]*?--bar-h: 24px;/,
  '顶栏视觉高度收回一档：24px');
assert.match(css, /\.island \{[\s\S]*?--bar-hit: 28px;/,
  '触摸热区保持 28px，不随视觉高度缩回 20px');
assert.match(css, /\.island--bar \{ --bar-ico: 20px; \}/,
  '顶栏图标统一口径收回一档：20px');
assert.match(css, /\.island--bar \.island__nf \{[\s\S]*?font-size: var\(--bar-ico\);/,
  '顶栏 Nerd 字形必须用统一口径 --bar-ico（20px），不许靠缩字号变细');
assert.doesNotMatch(css, /\.island--bar \.island__nf \{[\s\S]*?font-size: 14px;/,
  '顶栏 Nerd 字形不许再缩成 14px');
assert.match(css, /\.island--bar \.island__net \{/);
assert.match(css, /\.island--bar \.island__net \{[\s\S]*?background: color-mix\(in srgb, var\(--island-bar-bg\) 80%, transparent\);/,
  '网口面板背景要比 88% 再透一点');
assert.match(css, /\.island--bar \.island__net \{[\s\S]*?border-radius: 4px;/,
  '网口面板圆角收小到 4px');
assert.match(css, /\.island__net-v\[data-state="urgent"\]/);
const resBlock = css.match(/^\.island--bar \.island__res \{[^}]*\}/m);
assert.ok(resBlock, '缺资源下拉面板样式块（顶栏资源槽点击恢复）');
assert.match(resBlock[0], /background: color-mix\(in srgb, var\(--island-bar-bg\) 80%, transparent\);/,
  '资源面板背景必须与网口面板同套 80% 透明底');
assert.match(resBlock[0], /border-radius: 4px;/,
  '资源面板圆角必须与网口面板同套 4px');
assert.doesNotMatch(resBlock[0], /border-radius: 8px;|background: var\(--island-bar-bg\);/,
  '资源面板不许带回旧的实底 + 8px 圆角');
assert.doesNotMatch(css, /\.island--bar \.island__slot-v/, '顶栏资源槽不再挂百分比文本');
assert.doesNotMatch(js, /\.island__slot-v/, '顶栏资源槽不再渲染百分比文本');
assert.match(css, /\.island__app\[data-focus="true"\] \{[\s\S]*?outline: 1px solid rgba\(230, 233, 240, 0\.42\);/,
  '应用排选中框改成淡浅灰');
assert.doesNotMatch(css, /\.island__app\[data-focus="true"\] \{[\s\S]*?outline: 1px solid var\(--island-accent\);/,
  '应用排选中框不许再用亮白 accent');
const focusBlock = css.match(/^\.island__app\[data-focus="true"\] \{[^}]*\}/m);
assert.ok(focusBlock, '缺 .island__app[data-focus="true"] 样式块');
assert.match(focusBlock[0], /outline-offset: -1px;/,
  '选中框必须内收 1px（inset），完整包裹 16px 字形且不越出 20px 条');
assert.doesNotMatch(focusBlock[0], /transform:/,
  '选中态不许上浮/放大（会把框顶出条外，四边留白不均）');
assert.doesNotMatch(css, /\.island__app:hover \{ transform:/,
  '应用排悬停不许再上浮/放大（会挤动相邻项/溢出）');
const ring = css.match(/@keyframes lch-ring \{[\s\S]*?\n\}/);
assert.ok(ring, '缺 lch-ring 悬停动画');
assert.match(ring[0], /0%, 100% \{ outline-color: rgba\(230, 233, 240, 0\.42\); \}/,
  'lch-ring 起止必须与选中框同一淡浅灰');
assert.match(ring[0], /45% \{ outline-color: rgba\(230, 233, 240, 0\.18\); \}/,
  'lch-ring 中段用同色系更淡');
assert.doesNotMatch(ring[0], /--island-accent|#fff/i, 'lch-ring 不许闪回亮白');
assert.match(css, /\.island__launch \.island__app\[data-focus="true"\]:hover \{ animation: lch-ring 240ms var\(--ease-out\) 1; \}/,
  '悬停描边环选择器要压过档位入场动画名');

/* ---- 6. island.js / api.js / 路由接线 ---------------------------------- */
assert.match(js, /import \* as nf from '\.\/nerd-bar\.js';/);
assert.match(js, /nf\.NF_MONITOR/, '系统资源槽必须用 md-monitor U+F0379');
assert.match(js, /const slots = \[wifiSlot\];\s*if \(barExtra\) slots\.push\(barExtra\);\s*slots\.push\(sysmonSlot, batterySlot\);\s*barRight\.replaceChildren\(\.\.\.slots\);/,
  '顶栏右簇顺序必须是网口 → 音量 → 系统资源 → 电池');
assert.match(js, /const sysmonSlot = h\('button\.island__slot'/, '资源槽必须是可点击按钮');
assert.match(js, /sysmonSlot\.addEventListener\('click',[\s\S]*?setRes\(!resOpen\);/,
  '资源槽点击必须切换资源下拉面板');
assert.match(js, /const resBox = h\('div\.island__res\[hidden\]'/, '资源下拉面板 DOM 必须存在');
assert.match(js, /renderSysmon/, '资源槽百分比渲染必须恢复');
assert.match(js, /renderResCard/, '资源面板渲染必须恢复');
assert.match(js, /formatBytes, formatUptime/, '资源面板必须复用 dom.js 的格式化');
assert.match(js, /if \(resOpen\) \{ renderResCard\(\); setCal\(false\); setNet\(false\); setBatt\(false\); \}/,
  '资源面板必须与日历/网口/电池面板互斥');
assert.match(js, /\.island__res, \.island__slot\[data-slot="sysmon"\]/, '点外面必须收资源面板');
assert.match(js, /if \(resOpen\) \{ ev\.stopPropagation\(\); setRes\(false\); \}/, 'Esc 必须收资源面板');
assert.match(js, /nf\.barNetworkIcon\(connected, connectivity\)/, '顶栏网络槽必须用 F0200/F0202');
assert.match(js, /nf\.barBatteryIcon\(battery\)/, '顶栏电池槽必须用 Omarchy 档位字形');
assert.match(js, /if \(barOn\) \{\s*batterySlot\.append\(barNf\(nf\.barBatteryIcon\(battery\)\)\);/,
  '顶栏电源槽只显示电池字形');
assert.doesNotMatch(js, /barOn \? barNf\(nf\.barBatteryIcon\(battery\)\)/,
  '顶栏电源槽不许再附带市电或百分比文字');
assert.match(js, /api\.netStatus\(\{ ping \}\)/, '网口面板数据必须走 /net/status');
assert.match(js, /wifiSlot\.addEventListener\('click'[\s\S]*?if \(barOn\) \{[\s\S]*?setNet\(!netOpen\);/);
assert.match(js, /\.island__net, \.island__slot\[data-slot="wifi"\]/, '点外面必须收网口面板');
assert.match(js, /new Set|NET_POLL_MS/, '轮询间隔必须来自 nerd-bar.js 常量');
assert.doesNotMatch(js, /DHCP|speaker|volume/i, 'island.js 不许出现 DHCP 项或喇叭音量图标');
const apiBody = readFileSync(url('web/desk/js/island.js'), 'utf8');
assert.match(apiBody, /setInterval\([\s\S]*?nf\.NET_POLL_MS\)/);
assert.match(api, /export function netStatus\(\{ ping = true \} = \{\}\)[\s\S]*?\/net\/status\$\{ping \? '' : '\?ping=0'\}/);
assert.match(route, /\/api\/v1\/net\/status/);
assert.match(route, /async def net_status/);
assert.match(route, /state\.ops\.network_status\(ping=ping\)/);

console.log('nerd_bar: 码位/电池网络映射/Omarchy 文案与状态机/字体许可/面板接线 全过');
