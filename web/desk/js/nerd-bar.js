/* ============================================================================
   edesk desk · nerd-bar.js — 顶栏 Nerd Font 字形与 Omarchy 网口/电源模型。

   字形全部来自 JetBrainsMono Nerd Font 3.5.1（OFL 1.1，仓库子集见
   assets/fonts/jetbrains-mono-nerd-400.woff2 与同目录 LICENSE）。码位与
   Omarchy 上游对齐：显示器 md-monitor、网口 md-ethernet(-cable_off)、
   电池档位/充电、音量 Font Awesome 档位（audio/Panel.qml outputIcon）；
   无电池设备固定用满电+闪电电池字形（F0085），与参考图顶栏/电池面板一致，
   不再显示插头/市电。

   下面这组纯函数逐条对应 Omarchy shell/plugins/panels/network/Model.js 与
   power/Model.js 的算法与文案，便于单测直接对账。
   ========================================================================== */

/* ---- Nerd Font 码位 ------------------------------------------------------ */
export const NF_MONITOR = '\u{F0379}';          // md-monitor：系统资源槽
export const NF_ETHERNET = '\u{F0200}';         // md-ethernet：网口已连接
export const NF_ETHERNET_OFF = '\u{F0202}';     // md-ethernet_cable_off：受限/断开
// Omarchy audio/outputIcon 同款 Font Awesome 音量字形
export const NF_VOLUME_LOW = '\u{F026}';        // fa-volume_off：低音量
export const NF_VOLUME_MEDIUM = '\u{F027}';     // fa-volume_low：中音量
export const NF_VOLUME_HIGH = '\u{F028}';       // fa-volume_up：高音量
export const NF_VOLUME_MUTE = '\u{EEE8}';       // fa-volume_xmark：静音/无声

// Omarchy power/Model.js batteryIcon 的两组 10 档（10%..100%）
export const BATTERY_DEFAULT_ICONS = [
  '\u{F007A}', '\u{F007B}', '\u{F007C}', '\u{F007D}', '\u{F007E}',
  '\u{F007F}', '\u{F0080}', '\u{F0081}', '\u{F0082}', '\u{F0079}',
];
export const BATTERY_CHARGING_ICONS = [
  '\u{F089C}', '\u{F0086}', '\u{F0087}', '\u{F0088}', '\u{F089D}',
  '\u{F0089}', '\u{F089E}', '\u{F008A}', '\u{F008B}', '\u{F0085}',
];
export const BATTERY_FULLY_CHARGED = '\u{F0085}';
export const NF_BATTERY_FALLBACK = BATTERY_FULLY_CHARGED;  // F0085 满电+闪电方形档

/** 字体子集覆盖的全部码位（与 assets/fonts/jetbrains-mono-nerd-400.woff2 一致）。 */
export const NERD_FONT_CODEPOINTS = [
  0xEEE8, 0xF0079, 0xF007A, 0xF007B, 0xF007C, 0xF007D, 0xF007E, 0xF007F,
  0xF0080, 0xF0081, 0xF0082, 0xF0085, 0xF0086, 0xF0087, 0xF0088, 0xF0089,
  0xF008A, 0xF008B, 0xF0200, 0xF0202, 0xF026, 0xF027, 0xF028, 0xF0379,
  0xF089C, 0xF089D, 0xF089E,
];

/* ---- 顶栏电池 / 网络图标 -------------------------------------------------- */
/** BatteryStat ({present, percent 0-100, charging}) → 档位字形；无电池返回 ''. */
export function batteryIcon(battery) {
  if (!battery || battery.present === false) return '';
  if (battery.fully_charged) return BATTERY_FULLY_CHARGED;
  const percent = Number(battery.percent);
  const fraction = Number.isFinite(percent) ? Math.max(0, Math.min(1, percent / 100)) : 0;
  const index = Math.max(0, Math.min(9, Math.floor(fraction * 10)));
  if (battery.charging && fraction >= 1) return BATTERY_FULLY_CHARGED;
  if (battery.charging) return BATTERY_CHARGING_ICONS[index];
  return BATTERY_DEFAULT_ICONS[index];
}

/** 顶栏电池槽：无电池设备固定显示满电档电池字形；有电池走 Omarchy 档位表。 */
export function barBatteryIcon(battery) {
  if (!battery || battery.present === false) return NF_BATTERY_FALLBACK;
  return batteryIcon(battery) || NF_BATTERY_FALLBACK;
}

/** 顶栏网络槽：默认路由在 → md-ethernet；断开/受限 → md-ethernet_cable_off。 */
export function barNetworkIcon(connected, connectivity) {
  const restricted = connectivity === 'portal' || connectivity === 'limited';
  return connected && !restricted ? NF_ETHERNET : NF_ETHERNET_OFF;
}

/* ---- 顶栏音量槽（Omarchy audio/Panel.qml outputIcon 同档） ---------------- */
/** muted（或不可用）→ fa-volume_xmark；≥67% 高、≥34% 中、>0 低、0 → xmark。 */
export function barVolumeIcon(volume, muted) {
  if (muted) return NF_VOLUME_MUTE;
  const v = Number(volume);
  if (!Number.isFinite(v) || v <= 0) return NF_VOLUME_MUTE;
  if (v >= 0.67) return NF_VOLUME_HIGH;
  if (v >= 0.34) return NF_VOLUME_MEDIUM;
  return NF_VOLUME_LOW;
}

/** Omarchy audio/Model.js outputVolumeName（zh-CN 文案）。 */
export function volumeLevelName(volume, muted) {
  if (muted) return '静音';
  const v = Number(volume);
  const p = Math.round((Number.isFinite(v) ? v : 0) * 100);
  if (p === 0) return '寂静';
  if (p >= 100) return '音乐厅';
  if (p >= 85) return '派对模式';
  if (p >= 70) return '开到最大';
  if (p >= 50) return '平稳律动';
  if (p >= 30) return '轻松聆听';
  if (p >= 15) return '低语';
  return '耳语';
}

/** Omarchy audio/Model.js outputVolumeName (English copy, used by the Audio panel). */
export function volumeLevelNameEn(volume, muted) {
  if (muted) return 'Muted';
  const v = Number(volume);
  const p = Math.round((Number.isFinite(v) ? v : 0) * 100);
  if (p === 0) return 'Silenced';
  if (p >= 100) return 'Concert hall';
  if (p >= 85) return 'Party mode';
  if (p >= 70) return 'Cranked up';
  if (p >= 50) return 'Steady groove';
  if (p >= 30) return 'Easy listening';
  if (p >= 15) return 'Murmur';
  return 'Whisper';
}

/** 后端 status → 归一化 connectivity（后端未探测 captive portal 时只区分 full/none）。 */
export function netConnectivity(status) {
  if (!status) return 'none';
  const c = status.connectivity;
  if (c === 'portal' || c === 'limited' || c === 'full' || c === 'none' || c === 'unknown') return c;
  return status.connected ? 'full' : 'none';
}

/* ---- Omarchy 网口面板文案（default/i18n/en/shell.json） ------------------ */
export const NET_LABELS = {
  ethernet: 'Ethernet',
  connected: 'Connected',
  disconnected: 'Disconnected',
  noConnection: 'No connection',
  notConnected: 'NOT CONNECTED',
  limitedAccessHeader: 'LIMITED INTERNET ACCESS',
  ping: 'Ping',
  packetLoss: 'Packet Loss',
  receiving: 'Receiving',
  sending: 'Sending',
  downloaded: 'Downloaded',
  uploaded: 'Uploaded',
  ipAddress: 'IP Address',
  gateway: 'Gateway',
  timeout: 'Timeout',
};

export const CONNECTION_PHRASES = [
  'Wiring bits',
  'Handling packets',
  'Sorting frames',
  'Hauling bytes',
  'Routing crumbs',
  'Counting collisions',
  'Bending light',
];

export function connectionPhrase(index) {
  const n = CONNECTION_PHRASES.length;
  const i = ((Number(index) || 0) % n + n) % n;
  return CONNECTION_PHRASES[i];
}

export const NET_POLL_MS = 1500;
export const PHRASE_INTERVAL_MS = 2800;
export const PING_HISTORY_WINDOW = 24;
export const PING_AVERAGE_WINDOW = 5;

/* ---- Omarchy network/Model.js 纯函数（逐条对齐） ------------------------- */
export function formatHeaderSpeed(mbps) {
  const v = parseInt(mbps, 10);
  if (!v || v < 0) return '';
  if (v >= 1000) return (v % 1000 === 0 ? String(v / 1000) : (v / 1000).toFixed(1)) + 'gbit';
  return String(v) + 'mbit';
}

export function formatBytes(bytes) {
  let n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) n = 0;
  if (n < 1024) return Math.round(n) + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
  return (n / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
}

export function formatRate(bytesPerSec) {
  return formatBytes(bytesPerSec) + '/s';
}

export function formatPingLatency(ms, hasSamples) {
  if (hasSamples === false) return '--';
  const value = parseFloat(ms);
  if (!Number.isFinite(value) || value < 0) return NET_LABELS.timeout;
  return value.toFixed(value > 0 && value < 10 ? 1 : 0) + ' ms';
}

export function formatPacketLoss(percent, hasSamples) {
  if (hasSamples === false) return '--';
  const value = parseInt(percent, 10);
  if (!value || value < 0) return '0%';
  return value + '%';
}

export function throughputState(previous, next, now) {
  const prev = previous || {};
  const sample = next || {};
  const iface = sample.iface || '';
  const rx = parseFloat(sample.rx_bytes || '0');
  const tx = parseFloat(sample.tx_bytes || '0');
  const previousTime = Number(prev.prevSampleTime || 0);
  if (iface !== (prev.prevIface || '') || previousTime === 0) {
    return {
      prevIface: iface,
      prevRxBytes: rx,
      prevTxBytes: tx,
      prevSampleTime: now,
      downloadRate: 0,
      uploadRate: 0,
    };
  }
  let downloadRate = Number(prev.downloadRate || 0);
  let uploadRate = Number(prev.uploadRate || 0);
  const dt = now - previousTime;
  if (dt > 0) {
    downloadRate = Math.max(0, (rx - Number(prev.prevRxBytes || 0)) / dt);
    uploadRate = Math.max(0, (tx - Number(prev.prevTxBytes || 0)) / dt);
  }
  return {
    prevIface: iface, prevRxBytes: rx, prevTxBytes: tx, prevSampleTime: now,
    downloadRate, uploadRate,
  };
}

export function pingSampleValue(raw) {
  const value = parseFloat(raw);
  if (!Number.isFinite(value) || value < 0) return null;
  return value;
}

export function appendPingSample(samples, raw, limit) {
  const values = Array.isArray(samples) ? samples.slice() : [];
  values.push(pingSampleValue(raw));
  while (values.length > limit) values.shift();
  return values;
}

export function averagePingLatency(samples, limit) {
  const values = Array.isArray(samples) ? samples : [];
  const sampleLimit = Math.max(1, parseInt(limit, 10) || values.length || 1);
  let total = 0;
  let count = 0;
  for (let i = Math.max(0, values.length - sampleLimit); i < values.length; i++) {
    const value = values[i];
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) continue;
    total += value;
    count++;
  }
  return count > 0 ? total / count : -1;
}

export function pingPacketLossPercent(samples) {
  const values = Array.isArray(samples) ? samples : [];
  if (values.length === 0) return 0;
  let lost = 0;
  for (let i = 0; i < values.length; i++) if (values[i] === null) lost++;
  return Math.round((lost / values.length) * 100);
}

export function internetPingReadable(samples, connectivity) {
  const values = Array.isArray(samples) ? samples : [];
  if (connectivity === 'portal' || connectivity === 'limited' || connectivity === 'none') return false;
  return values.length > 0;
}

export function pingLatencyState(previous, next, limit, averageLimit) {
  const prev = previous || {};
  const sample = next || {};
  const iface = sample.iface || '';
  const window = Math.max(1, parseInt(limit, 10) || 5);
  const averageWindow = Math.max(1, parseInt(averageLimit, 10) || window);
  const reset = iface === '' || iface !== (prev.pingIface || '');
  let routerSamples = reset ? [] : prev.routerPingSamples;
  let internetSamples = reset ? [] : prev.internetPingSamples;
  routerSamples = sample.router_ping_ms === undefined
    ? [] : appendPingSample(routerSamples, sample.router_ping_ms, window);
  internetSamples = sample.internet_ping_ms === undefined
    ? [] : appendPingSample(internetSamples, sample.internet_ping_ms, window);
  return {
    pingIface: iface,
    routerPingSamples: routerSamples,
    internetPingSamples: internetSamples,
    routerPingLatency: averagePingLatency(routerSamples, averageWindow),
    internetPingLatency: averagePingLatency(internetSamples, averageWindow),
    internetPingPacketLoss: pingPacketLossPercent(internetSamples),
  };
}

/* ---- 网口面板标题 / 状态短语 --------------------------------------------- */
export function networkTitle(status) {
  const info = status || {};
  if (info.type === 'ethernet') return NET_LABELS.ethernet;
  if (info.type === 'wifi') return info.ssid || 'Wi-Fi';
  if (info.iface) return info.iface;
  return info.connected === false ? NET_LABELS.disconnected : NET_LABELS.noConnection;
}

/** Omarchy heroSsid：ethernet 在名字后括号挂协商速率，如 “Ethernet (2.5gbit)”。 */
export function networkHeading(status) {
  const info = status || {};
  const title = networkTitle(info);
  const detail = info.type === 'ethernet' ? formatHeaderSpeed(info.speed_mbps || '') : '';
  return detail ? `${title} (${detail})` : title;
}

export function networkMeta(status, phraseIndex) {
  const info = status || {};
  const connectivity = netConnectivity(status);
  if (connectivity === 'portal' || connectivity === 'limited') return NET_LABELS.limitedAccessHeader;
  if (info.type === 'ethernet' || info.type === 'wifi') return connectionPhrase(phraseIndex).toUpperCase();
  if (status && info.connected === false) return NET_LABELS.notConnected;
  return '';
}

/** 网口面板详情字段（label 顺序即 Omarchy 4 列 Grid 的 8 格）。 */
export const NET_DETAIL_LABELS = [
  NET_LABELS.ping, NET_LABELS.packetLoss,
  NET_LABELS.receiving, NET_LABELS.sending,
  NET_LABELS.downloaded, NET_LABELS.uploaded,
  NET_LABELS.ipAddress, NET_LABELS.gateway,
];
