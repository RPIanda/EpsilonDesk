/* ============================================================================
   edesk v2 · dashboard.js — 概览视图。

   结构（DESIGN.md）：hero（大号运行时长）→ 电报 bar 指标栈（CPU/内存/
   swap/磁盘/温度/电池，五维状态配方）→ 系统信息块。（2026-09-26 用户
   批注：数据源诚实标注与「数据流断开」提示两条撤除。）
   数据全部来自 conn 的 1Hz metrics 推送；首帧未到时各槽显 ○ offline，
   provided 里没有的项直接不挂载（能力缺失即降级，不画假数据）。
   动效只有两处（MOTION.md 环境动效预算=2）：入场 stagger 一次 +
   数值变化 200ms 磷光回落（.is-updating）。
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import * as conn from './conn.js';
import { h, byId, formatBytes, formatUptime, barText, stepped, SYM, cssNum } from './dom.js';
import { currentState } from './runtime.js';
import { RuntimeState } from './liveness.js';

const WARN_PCT = 70;
const DANGER_PCT = 90;

function stateFor(percent) {
  if (percent >= DANGER_PCT) return 'danger';
  if (percent >= WARN_PCT) return 'warn';
  return 'normal';
}

export function createDashboard(main) {
  const heroValue = h('div.hero-value', {}, '—');
  const hero = h('div', { 'aria-label': '运行时长' },
    h('span.label-en', {}, 'UPTIME'), heroValue);

  const stack = h('div.metric-stack');
  const rows = new Map();

  function ensureRow(key, label) {
    if (rows.has(key)) return rows.get(key);
    const bar = h('span.metric-row__bar');
    const value = h('span.metric-row__value');
    const sym = h('span.metric-row__sym', {}, SYM.offline);
    const extra = h('span.metric-row__extra.muted');
    const row = h('div.metric-row', { dataset: { metric: key, state: 'offline' } },
      h('span.metric-row__label', {}, label), bar, value, sym, extra);
    rows.set(key, { row, bar, value, sym, extra, last: null });
    stack.appendChild(row);
    return rows.get(key);
  }

  function paintBar(entry, percent) {
    const chars = cssNum('--bar-chars', 20);
    const { fill, empty } = barText(percent, chars);
    entry.bar.replaceChildren(
      h('span.bar-fill', {}, fill),
      h('span.bar-empty', {}, empty),
    );
  }

  function updateRow(key, label, percent, valueText, extraText, state) {
    const entry = ensureRow(key, label);
    const next = state || stateFor(percent);
    paintBar(entry, percent);
    entry.value.textContent = valueText;
    entry.extra.textContent = extraText || '';
    entry.sym.textContent = next === 'danger' ? SYM.danger : next === 'warn' ? SYM.warn : SYM.normal;
    if (entry.row.dataset.state !== next) entry.row.dataset.state = next;
    // 值变化 = 200ms 磷光回落（同一 tick 多次更新只闪一次）
    if (entry.last !== null && entry.last !== valueText) {
      entry.value.classList.add('is-updating');
      setTimeout(() => entry.value.classList.remove('is-updating'), 220);
    }
    entry.last = valueText;
  }

  const infoBox = h('dl', { class: 'system-info' });

  main.replaceChildren(
    hero, stack, h('hr.rule'), infoBox,
  );

  let entered = false;

  function render(m) {
    if (!m) return;
    const provided = new Set(m.provided || []);
    const has = (n) => provided.size === 0 || provided.has(n); // provided 缺失时宽容渲染

    if (has('uptime') && m.uptime_seconds) {
      heroValue.textContent = formatUptime(m.uptime_seconds);
    }
    if (has('cpu') && m.cpu) {
      const c = m.cpu;
      const freq = c.frequency_hz ? ` · ${(c.frequency_hz / 1e6).toFixed(0)}MHz` : '';
      updateRow('cpu', 'CPU', c.usage_percent,
        `${c.usage_percent.toFixed(0)}%`,
        `${c.core_count}核 · load ${c.load_average_1m.toFixed(2)}${freq}`,
        stateFor(c.usage_percent));
    }
    if (has('memory') && m.memory) {
      const mm = m.memory;
      updateRow('mem', '内存', mm.percent,
        `${mm.percent.toFixed(0)}%`,
        `可用 ${formatBytes(mm.available_bytes)} · 共 ${formatBytes(mm.total_bytes)}`,
        stateFor(mm.percent));
    }
    if (has('swap') && m.swap && m.swap.total_bytes > 0) {
      updateRow('swap', 'Swap', m.swap.percent,
        `${m.swap.percent.toFixed(0)}%`,
        formatBytes(m.swap.used_bytes), stateFor(m.swap.percent));
    }
    if (has('disk') && m.disks && m.disks.length) {
      const d = m.disks.find((x) => x.mount_point === '/') || m.disks[0];
      // 进位口径与岛内资源卡一致：跟 `df -h` 的 Use% 对得上，0.5% 不会报成 0%。
      updateRow('disk', `磁盘 ${d.mount_point}`, d.percent,
        `${Math.ceil(d.percent)}%`,
        `余 ${formatBytes(d.available_bytes)}`, stateFor(d.percent));
    }
    if (has('thermal') && m.thermals && m.thermals.length) {
      const t = m.thermals.reduce((a, b) => (b.temperature_celsius > a.temperature_celsius ? b : a));
      const pct = Math.min(100, (t.temperature_celsius / 100) * 100);
      updateRow('temp', `温度 ${t.label}`, pct,
        `${t.temperature_celsius.toFixed(0)}°C`, '',
        t.temperature_celsius >= 85 ? 'danger' : t.temperature_celsius >= 70 ? 'warn' : 'normal');
    }
    if (has('battery') && m.battery && m.battery.present) {
      updateRow('bat', '电池', m.battery.percent,
        `${m.battery.percent.toFixed(0)}%`,
        `${stepped(m.battery.percent)} ${m.battery.charging ? '充电中' : '电池供电'}`,
        'normal');
    }

    if (!entered) {
      entered = true;
      [...rows.values()].forEach((e, i) => e.row.style.setProperty('--row-i', String(i)));
      stack.classList.add('is-entering');
      setTimeout(() => stack.classList.remove('is-entering'), 800);
    }
  }

  async function pullStatic() {    const info = await api.soft(api.systemInfo());
    const s = info && info.system;
    if (!s) return;
    const pairs = [
      ['主机名', s.hostname],
      ['系统', s.os_pretty_name],
      ['内存总量', s.memory_total_bytes ? formatBytes(s.memory_total_bytes, 0) : '—'],
      ['CPU 核心', s.cpu_core_count],
    ];
    infoBox.replaceChildren();
    for (const [k, v] of pairs) {
      if (v === undefined || v === null) continue;
      infoBox.append(h('dt.label-en', {}, k), h('dd', {}, String(v)));
    }
  }

  // 随状态降频：THROTTLED 及以下跳过 1Hz 全量重绘；服务端帧仍照到，回 ACTIVE 后
  // ≤1s 的下一帧 push 自然补齐，无需另存 pending。
  const unsub = conn.on('metrics', (m) => {
    if (currentState() === RuntimeState.ACTIVE) render(m);
  });
  const unsubState = conn.onState((state) => {
    if (state === 'offline' || state === 'lost') {
      for (const e of rows.values()) {
        e.row.dataset.state = 'offline';
        e.sym.textContent = SYM.offline;
      }
    }
  });

  // 首帧兜底：WS 的 priming metrics 若因时序错过，REST 补拉一次。
  // 有意不加状态闸——这是一次性初始化而非周期重绘，闸掉会造成非 active 首屏空白。
  api.soft(api.metrics()).then((d) => { if (d && d.metrics) render(d.metrics); });

  return {
    activate() { pullStatic(); },
    deactivate() {},
    destroy() { unsub(); unsubState(); },
  };
}
