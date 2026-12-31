/* ============================================================================
   edesk v2 · radio-audio.js — rig 电台音频的开关/静音与 Web Audio 播放器。

   链路：mpv --ao=pcm → /run/edesk/audio.fifo → 后端 /ws/audio（二进制 PCM）
        → 本模块（s16le 48k 立体声）→ AudioBufferSourceNode → GainNode → 输出。

   关键约束：
   - 浏览器自动播放策略要求用户手势：音频默认关闭，点按顶栏音量按钮只开面板，
     拖动滑杆（>0）时才在 input 事件里创建/恢复 AudioContext；
   - 断线自动重连（500ms 起，封顶 5s），重连后继续播新收到的实时 PCM；
   - 关闭则关 WebSocket + 停源 + 关 AudioContext；音量只走 GainNode（不中断拉流）；
   - 不写 innerHTML / 内联样式 / 色值；UI 挂进岛顶栏右簇，不改终端布局；
   - 三端统一走 useVolumePanel()：顶栏只留一枚白色 Nerd Font 音量字形，
     点开音量面板（Omarchy audio 面板的 header：喇叭图标、Audio 标题、
     大写音量档位副标题、右上角方块滑动开关；下方 OUTPUT 与 INPUT 两段：
     标签、百分比、细滑杆，INPUT 还带 level bar，不保留 SOURCES 与设备列表）。
     两根滑杆与百分比都联动同一个输出音量（GainNode）。
     面板底/圆角/浮动阴影沿用网口/系统资源/电池面板同套（80% 透底、4px 圆角），
     描边按参考图走 2px 主题蓝边。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { barVolumeIcon, volumeLevelNameEn } from './nerd-bar.js';
import {
  PcmFramer,
  normalizeAudioHello,
  pcm16leToChannels,
} from './audio-pcm.js';

const WS_PATH = '/ws/audio';
const RECONNECT_BASE_MS = 500;
const RECONNECT_MAX_MS = 5000;
const RECONNECT_MAX_SHIFT = 5;
const TARGET_BUFFER_SECONDS = 0.15;
const START_DELAY_SECONDS = 0.05;
const MIN_LEAD_SECONDS = 0.02;
const MAX_LEAD_SECONDS = 0.9;
const DISABLED_HELLO_REASONS = {
  disabled: '后端未启用音频',
  'empty fifo_path': '后端未配置 FIFO 路径',
};

function audioWsUrl() {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${location.host}${WS_PATH}`;
}

export function createRadioAudio() {
  let enabled = false;
  let volume = 1;
  let muted = false;
  let state = 'off';
  let unavailable = false;
  let errorReason = '';
  let ws = null;
  let ctx = null;
  let gain = null;
  let format = null;
  let framer = null;
  let nextTime = 0;
  let audioNodes = new Set();
  let reconnectTimer = null;
  let attempt = 0;
  let panelOpen = false;
  let panelEl = null;
  let heroNfEl = null;
  let heroSubEl = null;
  let toggleEl = null;
  let volumeBlocks = [];
  let meterEl = null;
  let peak = 0;
  let peakTimer = null;

  function nfGlyph(ch) {
    return h('span.radio-audio__nf', { attrs: { 'aria-hidden': 'true' } }, ch);
  }

  const toggleBtn = h('button.island__slot.radio-audio__btn', {
    type: 'button',
    dataset: { state: 'off' },
    attrs: {
      'aria-label': '音量：100%，点按打开音量面板',
      'aria-haspopup': 'dialog',
      'aria-controls': 'radioVolumePanel',
      'aria-expanded': 'false',
      title: '音量：100%，点按打开音量面板',
    },
  });

  const element = h('span.radio-audio.radio-audio--volume', {
    dataset: { state: 'off', open: 'false' },
  }, toggleBtn);

  function resumeContext() {
    if (!ctx || ctx.state === 'running') return;
    try {
      const resumed = ctx.resume();
      if (resumed && typeof resumed.catch === 'function') resumed.catch(() => {});
    } catch { /* 自动播放策略拒绝时保持 suspended，下次手势再试 */ }
  }

  function setState(next) {
    state = next;
    element.dataset.state = next;
    toggleBtn.dataset.state = next;
    renderVolumeTrigger();
    renderVolumePanel();
  }

  function clearReconnect() {
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }

  function stopNodes() {
    for (const node of audioNodes) {
      try { node.stop(); } catch { /* already stopped */ }
      try { node.disconnect(); } catch { /* already disconnected */ }
    }
    audioNodes.clear();
  }

  function closeSocket() {
    clearReconnect();
    const socket = ws;
    ws = null;
    if (!socket) return;
    socket.onopen = null;
    socket.onmessage = null;
    socket.onclose = null;
    socket.onerror = null;
    try {
      if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
        socket.close();
      }
    } catch { /* already closed */ }
  }

  function closeContext() {
    stopNodes();
    resetPeak();
    const old = ctx;
    ctx = null;
    gain = null;
    if (!old) return;
    old.onstatechange = null;
    try { old.close(); } catch { /* already closed */ }
  }

  function makeContext() {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    try {
      return new Ctor({ sampleRate: 48000, latencyHint: 'interactive' });
    } catch {
      try { return new Ctor(); } catch { return null; }
    }
  }

  function applyGain() {
    if (!gain || !ctx) return;
    const target = muted ? 0 : volume;
    try {
      gain.gain.cancelScheduledValues(ctx.currentTime);
      gain.gain.setTargetAtTime(target, ctx.currentTime, 0.015);
    } catch {
      gain.gain.value = target;
    }
  }

  function clampVolume(next) {
    const n = Number(next);
    if (!Number.isFinite(n)) return 0;
    return Math.max(0, Math.min(1, Math.round(n * 20) / 20));
  }

  function renderMeter() {
    if (!meterEl) return;
    meterEl.value = String(Math.round(Math.max(0, Math.min(1, peak)) * 100));
  }

  function stopPeakTimer() {
    if (peakTimer) clearInterval(peakTimer);
    peakTimer = null;
  }

  function resetPeak() {
    peak = 0;
    stopPeakTimer();
    renderMeter();
  }

  function pushPeak(value) {
    if (muted) return;
    const v = Number(value);
    if (!Number.isFinite(v)) return;
    peak = Math.max(peak, Math.max(0, Math.min(1, v)));
    renderMeter();
    if (peakTimer) return;
    peakTimer = setInterval(() => {
      peak = Math.max(0, peak * 0.82 - 0.01);
      if (peak <= 0.001) {
        resetPeak();
        return;
      }
      renderMeter();
    }, 80);
  }

  function pcmPeak(channels) {
    let max = 0;
    for (let c = 0; c < channels.length; c += 1) {
      const data = channels[c];
      const stride = Math.max(1, Math.floor(data.length / 256));
      for (let i = 0; i < data.length; i += stride) {
        const v = Math.abs(data[i]);
        if (v > max) max = v;
      }
    }
    return max;
  }

  function setMuted(next) {
    const m = Boolean(next);
    if (m === muted) return;
    muted = m;
    applyGain();
    if (m) resetPeak();
    renderVolumeTrigger();
    renderVolumePanel();
  }

  function setVolume(next) {
    const v = clampVolume(next);
    if (v === volume) return;
    volume = v;
    applyGain();
    renderVolumeTrigger();
    renderVolumePanel();
  }

  function scheduleReconnect() {
    if (!enabled || unavailable || reconnectTimer) return;
    setState('connecting');
    const shift = Math.min(attempt, RECONNECT_MAX_SHIFT);
    const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_BASE_MS * (2 ** shift));
    attempt += 1;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      if (enabled && !ws && !unavailable) connectSocket();
    }, delay);
  }

  function failStream(reason) {
    unavailable = true;
    errorReason = reason || '';
    closeSocket();
    setState('error');
  }

  function handleHello(text) {
    let msg;
    try {
      msg = JSON.parse(text);
    } catch {
      return;
    }
    if (!msg || msg.type !== 'audio.hello') return;
    if (msg.available === false) {
      failStream(DISABLED_HELLO_REASONS[msg.reason] || msg.reason || '后端音频不可用');
      return;
    }
    const fmt = normalizeAudioHello(msg);
    if (!fmt) {
      failStream('音频格式不匹配（需要 s16le 48k 立体声）');
      return;
    }
    format = fmt;
    framer = new PcmFramer({
      sampleRate: fmt.sampleRate,
      channels: fmt.channels,
      targetSeconds: TARGET_BUFFER_SECONDS,
    });
    attempt = 0;
    if (state !== 'live') setState('waiting');
  }

  function schedulePcm(bytes) {
    if (!ctx || ctx.state !== 'running' || !format || !bytes || !bytes.byteLength) return;
    const frames = Math.floor(bytes.byteLength / format.frameBytes);
    if (frames <= 0) return;
    const now = ctx.currentTime;
    let startAt = nextTime;
    if (!Number.isFinite(startAt) || startAt < now + MIN_LEAD_SECONDS) {
      startAt = now + START_DELAY_SECONDS;
    }
    if (startAt > now + MAX_LEAD_SECONDS) return;  // 网络补发/积压：丢块保实时
    let buffer;
    try {
      buffer = ctx.createBuffer(format.channels, frames, format.sampleRate);
    } catch {
      return;
    }
    try {
      const channels = pcm16leToChannels(bytes, format.channels);
      for (let c = 0; c < format.channels; c += 1) {
        buffer.copyToChannel(channels[c], c);
      }
      pushPeak(pcmPeak(channels));
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      src.connect(gain || ctx.destination);
      src.onended = () => {
        audioNodes.delete(src);
        try { src.disconnect(); } catch { /* already gone */ }
      };
      audioNodes.add(src);
      src.start(startAt);
      nextTime = startAt + buffer.duration;
      setState('live');
    } catch {
      /* 单个坏块不该停掉整条流；下一个块照常排程 */
    }
  }

  function handlePcm(data) {
    if (!enabled || !format || !framer) return;
    if (document.hidden) return;                 // 后台不积压，亮屏后重新收实时块
    if (!ctx || ctx.state !== 'running') {
      resumeContext(); // 被系统打断/挂起时重试，任意用户手势也会兜底恢复
      return;
    }
    let chunk;
    if (data instanceof ArrayBuffer) chunk = new Uint8Array(data);
    else if (data && ArrayBuffer.isView(data)) {
      chunk = new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    } else return;
    const merged = framer.push(chunk);
    if (merged) schedulePcm(merged);
  }

  function connectSocket() {
    if (!enabled || ws || unavailable) return;
    clearReconnect();
    setState('connecting');
    let socket;
    try {
      socket = new WebSocket(audioWsUrl());
    } catch {
      scheduleReconnect();
      return;
    }
    socket.binaryType = 'arraybuffer';
    ws = socket;
    socket.onopen = () => {
      if (ws === socket && enabled) setState('waiting');
    };
    socket.onmessage = (ev) => {
      if (ws !== socket) return;
      if (typeof ev.data === 'string') handleHello(ev.data);
      else handlePcm(ev.data);
    };
    socket.onclose = (ev) => {
      if (ws !== socket) return;
      ws = null;
      if (!enabled || unavailable) return;
      if (ev && ev.code === 4029) {
        failStream('同时收听人数已达上限');
        return;
      }
      scheduleReconnect();
    };
    socket.onerror = () => { /* 浏览器随后必触发 onclose，交给它重连 */ };
  }

  function enable() {
    if (enabled) return;
    enabled = true;
    unavailable = false;
    errorReason = '';
    attempt = 0;
    ctx = makeContext();                         // 必须在 click 手势同步栈里创建
    if (!ctx) {
      enabled = false;
      errorReason = '浏览器不支持 Web Audio';
      setState('error');
      return;
    }
    const active = ctx;
    active.onstatechange = () => {
      if (ctx !== active) return;
      if (active.state === 'running') {
        if (framer) framer.reset();
        nextTime = 0;
      } else if (enabled) {
        resumeContext(); // 中断结束后浏览器可直接恢复；拒绝则等下一次手势
      }
    };
    gain = ctx.createGain();
    gain.gain.value = muted ? 0 : volume;
    gain.connect(ctx.destination);
    resumeContext();
    nextTime = 0;
    format = null;
    framer = null;
    setState('connecting');
    connectSocket();
  }

  function disable() {
    if (!enabled && state === 'off') return;
    enabled = false;
    unavailable = false;
    errorReason = '';
    closeSocket();
    closeContext();
    format = null;
    framer = null;
    nextTime = 0;
    attempt = 0;
    setState('off');
  }

  toggleBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    setPanelOpen(!panelOpen);
  });

  const onOnline = () => {
    if (!enabled || ws || unavailable) return;
    clearReconnect();
    attempt = 0;
    connectSocket();
  };
  const onVisibility = () => {
    if (!enabled) return;
    if (document.hidden) {
      if (framer) framer.reset();
      return;
    }
    if (framer) framer.reset();
    nextTime = 0;
    resumeContext();
  };
  const onPageHide = (ev) => {
    if (!ev.persisted) disable();
  };
  const onGesture = () => {
    if (!enabled) return;
    if (ctx && ctx.state !== 'running') resumeContext();
  };
  window.addEventListener('online', onOnline);
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('pagehide', onPageHide);
  window.addEventListener('pointerdown', onGesture, true);
  window.addEventListener('touchstart', onGesture, { capture: true, passive: true });
  window.addEventListener('keydown', onGesture, true);

  /* ---- 音量槽（Omarchy audio 面板：header + OUTPUT/INPUT 两段滑块） ---- */
  function renderVolumeTrigger() {
    const pct = Math.round(volume * 100);
    toggleBtn.replaceChildren(nfGlyph(barVolumeIcon(volume, muted || state === 'error')));
    const muteNote = muted ? '（已静音）' : '';
    const label = state === 'error'
      ? `音频不可用${errorReason ? `：${errorReason}` : ''}`
      : `音量${muteNote}：${pct}%`;
    toggleBtn.title = `${label}，点按打开音量面板`;
    toggleBtn.setAttribute('aria-label', `${label}，点按打开音量面板`);
  }

  function makeVolumeBlock(label) {
    const pct = Math.round(volume * 100);
    const percentEl = h('span.radio-volume__percent', {}, `${pct}%`);
    const sliderBgEl = h('progress.radio-volume__slider-bg', {
      attrs: { min: '0', max: '100', value: String(pct), 'aria-hidden': 'true' },
    });
    const sliderEl = h('input.radio-volume__slider', {
      type: 'range',
      attrs: {
        min: '0', max: '100', step: '5', value: String(pct),
        'aria-label': `${label} 音量`,
      },
    });
    sliderEl.addEventListener('input', () => {
      setVolume(Number(sliderEl.value) / 100);
      if (muted && volume > 0) setMuted(false);
      if (!enabled) {
        if (volume > 0) enable();
      } else {
        resumeContext();
      }
    });
    volumeBlocks.push({ percentEl, sliderBgEl, sliderEl });
    return h('div.radio-volume__block', { dataset: { block: label.toLowerCase() } },
      h('div.radio-volume__block-head', {},
        h('span.radio-volume__block-label', {}, label),
        percentEl),
      h('div.radio-volume__track', {},
        sliderBgEl,
        sliderEl));
  }

  function ensureVolumePanel() {
    if (panelEl) return panelEl;
    volumeBlocks = [];
    heroNfEl = h('span.radio-volume__hero-nf', { attrs: { 'aria-hidden': 'true' } });
    heroSubEl = h('span.radio-volume__hero-sub');
    toggleEl = h('button.radio-volume__toggle', {
      type: 'button',
      dataset: { on: 'true' },
      attrs: { role: 'switch', 'aria-checked': 'true', 'aria-label': '音频开关', title: '静音' },
    }, h('i.radio-volume__toggle-knob', { attrs: { 'aria-hidden': 'true' } }));
    meterEl = h('progress.radio-volume__meter', {
      attrs: { min: '0', max: '100', value: '0', 'aria-label': '输出电平' },
    });
    const outputBlock = makeVolumeBlock('OUTPUT');
    const inputBlock = makeVolumeBlock('INPUT');
    inputBlock.append(meterEl);
    panelEl = h('div.radio-volume[hidden]', {
      attrs: { id: 'radioVolumePanel', role: 'dialog', 'aria-label': '音量控制' },
    },
    h('div.radio-volume__hero', {},
      heroNfEl,
      h('div.radio-volume__hero-labels', {},
        h('div.radio-volume__title', {}, 'Audio'),
        heroSubEl),
      toggleEl),
    h('hr.radio-volume__rule'),
    outputBlock,
    h('hr.radio-volume__rule'),
    inputBlock);
    toggleEl.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      setMuted(!muted);
    });
    document.addEventListener('pointerdown', onDocPointerDown, true);
    document.addEventListener('keydown', onDocKeyDown);
    element.append(panelEl);
    return panelEl;
  }

  function renderVolumePanel() {
    if (!panelEl) return;
    const pct = Math.round(volume * 100);
    heroNfEl.textContent = barVolumeIcon(volume, muted || state === 'error');
    heroSubEl.textContent = volumeLevelNameEn(volume, muted).toUpperCase();
    for (const block of volumeBlocks) {
      block.percentEl.textContent = `${pct}%`;
      block.sliderEl.value = String(pct);
      block.sliderEl.setAttribute('aria-valuetext', muted ? `${pct}%（已静音）` : `${pct}%`);
      block.sliderBgEl.value = String(pct);
    }
    toggleEl.setAttribute('aria-checked', String(!muted));
    toggleEl.dataset.on = muted ? 'false' : 'true';
    toggleEl.title = muted ? '取消静音' : '静音';
    panelEl.dataset.state = state;
    panelEl.dataset.muted = muted ? 'true' : 'false';
    renderMeter();
  }

  function setPanelOpen(open) {
    ensureVolumePanel();
    panelOpen = Boolean(open);
    panelEl.hidden = !panelOpen;
    element.dataset.open = panelOpen ? 'true' : 'false';
    toggleBtn.setAttribute('aria-expanded', panelOpen ? 'true' : 'false');
    if (panelOpen) renderVolumePanel();
  }

  const onDocPointerDown = (ev) => {
    if (!panelOpen) return;
    const t = ev.target;
    if (t instanceof Node && (panelEl.contains(t) || toggleBtn.contains(t))) return;
    setPanelOpen(false);
  };
  const onDocKeyDown = (ev) => {
    if (!panelOpen || ev.key !== 'Escape') return;
    ev.preventDefault();
    ev.stopPropagation();
    setPanelOpen(false);
  };

  function useVolumePanel() {
    if (panelEl) return;
    ensureVolumePanel();
    toggleBtn.setAttribute('aria-haspopup', 'dialog');
    toggleBtn.setAttribute('aria-controls', 'radioVolumePanel');
    toggleBtn.setAttribute('aria-expanded', 'false');
    renderVolumeTrigger();
    renderVolumePanel();
  }

  setState('off');

  return {
    element,
    useVolumePanel,
    destroy() {
      window.removeEventListener('online', onOnline);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('pointerdown', onGesture, true);
      window.removeEventListener('touchstart', onGesture, { capture: true, passive: true });
      window.removeEventListener('keydown', onGesture, true);
      document.removeEventListener('pointerdown', onDocPointerDown, true);
      document.removeEventListener('keydown', onDocKeyDown);
      disable();
    },
    get enabled() { return enabled; },
    get volume() { return volume; },
    get panelOpen() { return panelOpen; },
    get state() { return state; },
  };
}
