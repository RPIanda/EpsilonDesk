/* ============================================================================
   edesk desk · battery-panel.js — 电池面板（Omarchy power 面板同款视觉）。

   桌面/平板挂进 island 顶栏，手机挂进 statusbar；两处共用同一份 DOM 与
   文案模型。数值只来自 metrics.battery 的真实字段，缺失一律落 "-" / "—"，
   不猜、不补 0。面板视觉走 battery-panel.css。
   ========================================================================== */

import { h } from './dom.js';
import { barBatteryIcon } from './nerd-bar.js';

export function formatBatterySize(wh) {
  const v = Number(wh);
  if (!Number.isFinite(v) || v <= 0) return '-';
  const rounded = Math.round(v * 10) / 10;
  return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)}Wh`;
}

export function formatBatteryCycles(cycles) {
  if (cycles === null || cycles === undefined || cycles === '') return '-';
  const v = Number(cycles);
  if (!Number.isFinite(v) || v < 0) return '-';
  return String(Math.round(v));
}

export function formatBatteryDuration(seconds) {
  const v = Number(seconds);
  if (!Number.isFinite(v) || v <= 0) return '-';
  const minutes = Math.max(1, Math.round(v / 60));
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  if (hours && mins) return `${hours}h ${mins}m`;
  if (hours) return `${hours}h`;
  return `${mins}m`;
}

export function formatChargeRate(watts) {
  const v = Number(watts);
  if (!Number.isFinite(v) || v <= 0) return '-';
  const rounded = Math.round(v * 10) / 10;
  return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)}W`;
}

export function batteryStatusText(battery) {
  if (!battery || battery.present === false) return 'NO BATTERY';
  const pct = Number(battery.percent);
  if (battery.fully_charged === true) return 'FULLY CHARGED';
  if (battery.charging) {
    if (Number.isFinite(pct) && pct >= 100) return 'FULLY CHARGED';
    return 'CHARGING';
  }
  return 'ON BATTERY';
}

export function batteryPanelModel(battery) {
  const present = Boolean(battery && battery.present !== false);
  const rawPct = present ? Number(battery.percent) : Number.NaN;
  const percent = present && Number.isFinite(rawPct)
    ? Math.max(0, Math.min(100, rawPct))
    : null;
  const status = batteryStatusText(battery);
  const charging = present && status === 'CHARGING';
  return {
    present,
    percent,
    percentText: percent === null ? '—' : `${Math.round(percent)}%`,
    status,
    charging,
    sizeText: present ? formatBatterySize(battery.energy_full_design_wh) : '-',
    cyclesText: present ? formatBatteryCycles(battery.charge_cycles) : '-',
    timeToFullText: charging ? formatBatteryDuration(battery.time_to_full_seconds) : '-',
    chargingText: charging ? formatChargeRate(battery.charge_rate_w) : '-',
  };
}

export function createBatteryPanel() {
  const iconEl = h('span.battery-panel__icon', { attrs: { 'aria-hidden': 'true' } });
  const statusEl = h('span.battery-panel__status');
  const pctEl = h('span.battery-panel__pct');
  const fillEl = h('i.battery-panel__fill');
  const barEl = h('div.battery-panel__bar', {
    attrs: {
      role: 'progressbar', 'aria-label': '电量',
      'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': '0',
    },
  }, fillEl);
  const sizeV = h('span.battery-panel__v');
  const cyclesV = h('span.battery-panel__v');
  const timeV = h('span.battery-panel__v');
  const rateV = h('span.battery-panel__v');
  const pair = (label, valueEl) => h('div.battery-panel__pair', {},
    h('span.battery-panel__k', {}, label), valueEl);
  const element = h('div.battery-panel[hidden]', {
    attrs: { id: 'batteryPanel', role: 'dialog', 'aria-label': '电池' },
  },
  h('div.battery-panel__hero',
    iconEl,
    h('div.battery-panel__labels',
      h('div.battery-panel__title', {}, 'Battery'),
      statusEl),
    pctEl),
  barEl,
  h('div.battery-panel__stats',
    h('div.battery-panel__col',
      pair('Battery size', sizeV),
      pair('Charge cycles', cyclesV)),
    h('div.battery-panel__col',
      pair('Time to full', timeV),
      pair('Charging', rateV))),
  h('hr.battery-panel__rule'));

  function render(battery) {
    const model = batteryPanelModel(battery);
    iconEl.textContent = barBatteryIcon(battery);
    statusEl.textContent = model.status;
    pctEl.textContent = model.percentText;
    sizeV.textContent = model.sizeText;
    cyclesV.textContent = model.cyclesText;
    timeV.textContent = model.timeToFullText;
    rateV.textContent = model.chargingText;
    const pct = model.percent === null ? 0 : model.percent;
    fillEl.style.width = `${pct.toFixed(1)}%`;
    barEl.setAttribute('aria-valuenow', String(Math.round(pct)));
    element.dataset.present = String(model.present);
    element.dataset.state = !model.present ? 'absent'
      : model.status === 'FULLY CHARGED' ? 'full'
        : model.charging ? 'charging' : 'discharging';
  }

  render(null);
  return { element, render };
}
