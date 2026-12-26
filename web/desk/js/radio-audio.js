/* ============================================================================
   edesk v2 · radio-audio.js — rig 电台音频的开关/静音与 Web Audio 播放器。

   链路：mpv --ao=pcm → /run/edesk/audio.fifo → 后端 /ws/audio（二进制 PCM）
        → 本模块（s16le 48k 立体声）→ AudioBufferSourceNode → GainNode → 输出。

   关键约束：
   - 浏览器自动播放策略要求用户手势：音频默认关闭，只有点按顶栏的
     「电台音频」按钮时才在 click 回调里创建/恢复 AudioContext；
   - 断线自动重连（500ms 起，封顶 5s），重连后继续播新收到的实时 PCM；
   - 静音走 GainNode（不中断拉流），关闭则关 WebSocket + 停源 + 关 AudioContext；
   - 不写 innerHTML / 内联样式 / 色值；UI 挂进岛顶栏右簇，不改终端布局；
   - 移动端通过 useVolumePanel() 切成 Omarchy 同款音量槽：顶栏按钮显示
     Nerd Font 音量字形并展开面板（主开关 + 输出百分比 + 0–100% 滑杆），
     桌面端不调用该方法，保持原来的开关/静音两枚按钮。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { icon } from './icons.js';
import { barVolumeIcon, volumeLevelName } from './nerd-bar.js';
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

function glyph(name, fallback) {
  return icon(name) || h('span.radio-audio__glyph', {}, fallback);
}

export function createRadioAudio() {
  let enabled = false;
  let muted = false;
  let volume = 1;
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
  let volumeMode = false;
  let panelOpen = false;
  let panelEl = null;
  let heroNfEl = null;
  let levelEl = null;
  let pctEl = null;
  let sliderEl = null;
  let switchEl = null;

  const toggleBtn = h('button.island__slot.radio-audio__btn', {
    type: 'button',
    dataset: { state: 'off' },
    attrs: {
      'aria-label': '开启电台音频',
      'aria-pressed': 'false',
      title: '电台音频：关闭（点按开启，需先播放 rig 电台）',
    },
  }, glyph('music', '♪'));

  const muteBtn = h('button.island__slot.radio-audio__btn.radio-audio__mute[hidden]', {
    type: 'button',
    dataset: { muted: 'false' },
    attrs: { 'aria-label': '静音', 'aria-pressed': 'false', title: '静音' },
  }, glyph('volume-2', '♪'));

  const element = h('span.radio-audio', { dataset: { state: 'off' } },
    toggleBtn, muteBtn);

  function resumeContext() {
    if (!ctx || ctx.state === 'running') return;
    try {
      const resumed = ctx.resume();
      if (resumed && typeof resumed.catch === 'function') resumed.catch(() => {});
    } catch { /* 自动播放策略拒绝时保持 suspended，下次手势再试 */ }
  }

  function renderMute() {
    muteBtn.dataset.muted = muted ? 'true' : 'false';
    muteBtn.setAttribute('aria-pressed', muted ? 'true' : 'false');
    muteBtn.setAttribute('aria-label', muted ? '取消静音' : '静音');
    muteBtn.title = muted ? '取消静音' : '静音';
    muteBtn.replaceChildren(glyph(muted ? 'volume-x' : 'volume-2', '♪'));
  }

  function stateLabel(next) {
    switch (next) {
      case 'connecting':
        return ['电台音频：连接中…', '关闭电台音频'];
      case 'waiting':
        return ['电台音频：已连接，等待 rig 播放', '关闭电台音频'];
      case 'live':
        return ['电台音频：播放中', '关闭电台音频'];
      case 'error':
        return [
          `电台音频不可用${errorReason ? `：${errorReason}` : ''}`,
          '关闭电台音频',
        ];
      default:
        return ['电台音频：关闭（点按开启，需先播放 rig 电台）', '开启电台音频'];
    }
  }

  function setState(next) {
    state = next;
    element.dataset.state = next;
    toggleBtn.dataset.state = next;
    const [title, aria] = stateLabel(next);
    toggleBtn.title = title;
    toggleBtn.setAttribute('aria-label', aria);
    toggleBtn.setAttribute('aria-pressed', enabled ? 'true' : 'false');
    if (volumeMode) {
      renderVolumeTrigger();
      renderVolumePanel();
    } else {
      toggleBtn.replaceChildren(glyph(next === 'off' ? 'music' : next === 'error' ? 'volume-x' : 'music', '♪'));
    }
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
    const value = muted ? 0 : volume;
    try {
      gain.gain.cancelScheduledValues(ctx.currentTime);
      gain.gain.setTargetAtTime(value, ctx.currentTime, 0.015);
    } catch {
      gain.gain.value = value;
    }
  }

  function setMuted(next) {
    muted = Boolean(next);
    renderMute();
    applyGain();
    if (volumeMode) {
      renderVolumeTrigger();
      renderVolumePanel();
    }
  }

  function clampVolume(next) {
    const n = Number(next);
    if (!Number.isFinite(n)) return 0;
    return Math.max(0, Math.min(1, Math.round(n * 20) / 20));
  }

  function setVolume(next) {
    const v = clampVolume(next);
    if (v === volume) return;
    volume = v;
    applyGain();
    if (volumeMode) {
      renderVolumeTrigger();
      renderVolumePanel();
    }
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
    if (!volumeMode) muteBtn.hidden = false;
    renderMute();
    ctx = makeContext();                         // 必须在 click 手势同步栈里创建
    if (!ctx) {
      enabled = false;
      if (!volumeMode) muteBtn.hidden = true;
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
    if (!volumeMode) muteBtn.hidden = true;
    setState('off');
  }

  toggleBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    if (volumeMode) {
      setPanelOpen(!panelOpen);
      return;
    }
    if (enabled) disable();
    else enable();
  });

  muteBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    if (!enabled) return;
    setMuted(!muted);
    resumeContext();                             // 移动端 AudioContext 被挂起时借这次手势恢复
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

  /* ---- 移动端音量槽（Omarchy audio 面板语义：音量图标 + 主开关 + 输出滑杆） ---- */
  function nfGlyph(ch) {
    return h('span.radio-audio__nf', { attrs: { 'aria-hidden': 'true' } }, ch);
  }

  function renderVolumeTrigger() {
    if (!volumeMode) return;
    const pct = Math.round(volume * 100);
    const silent = muted || state === 'error';
    toggleBtn.replaceChildren(nfGlyph(barVolumeIcon(volume, silent)));
    const label = state === 'error'
      ? '音频不可用'
      : muted ? `音量：静音（${pct}%）` : `音量：${pct}%`;
    toggleBtn.title = `${label}，点按打开音量面板`;
    toggleBtn.setAttribute('aria-label', `${label}，点按打开音量面板`);
    element.dataset.muted = muted ? 'true' : 'false';
  }

  function ensureVolumePanel() {
    if (panelEl) return panelEl;
    heroNfEl = h('span.radio-volume__hero-nf', { attrs: { 'aria-hidden': 'true' } });
    levelEl = h('div.radio-volume__level');
    pctEl = h('span.radio-volume__pct');
    sliderEl = h('input.radio-volume__slider', {
      type: 'range',
      attrs: {
        min: '0', max: '100', step: '5', value: String(Math.round(volume * 100)),
        'aria-label': '输出音量',
      },
    });
    switchEl = h('button.radio-volume__switch', {
      type: 'button',
      attrs: { role: 'switch', 'aria-checked': 'false', 'aria-label': '音频开关' },
    }, h('span.radio-volume__thumb', { attrs: { 'aria-hidden': 'true' } }));
    panelEl = h('div.radio-volume[hidden]', {
      attrs: { id: 'radioVolumePanel', role: 'dialog', 'aria-label': '音量控制' },
    },
    h('div.radio-volume__hero', {},
      heroNfEl,
      h('div.radio-volume__hero-text', {},
        h('div.radio-volume__title', {}, '音频'),
        levelEl),
      switchEl),
    h('div.radio-volume__sep', { attrs: { 'aria-hidden': 'true' } }),
    h('div.radio-volume__section', {},
      h('div.radio-volume__row', {},
        h('span.radio-volume__label', {}, '输出'),
        pctEl),
      sliderEl));
    sliderEl.addEventListener('input', () => {
      setVolume(Number(sliderEl.value) / 100);
      if (!enabled && volume > 0) enable();
      else resumeContext();
    });
    switchEl.addEventListener('click', (ev) => {
      ev.stopPropagation();
      toggleAudible();
    });
    element.append(panelEl);
    return panelEl;
  }

  function renderVolumePanel() {
    if (!panelEl) return;
    heroNfEl.textContent = barVolumeIcon(volume, muted || state === 'error');
    levelEl.textContent = state === 'error'
      ? `音频不可用${errorReason ? `：${errorReason}` : ''}`
      : !enabled ? '未开启' : volumeLevelName(volume, muted);
    pctEl.textContent = Math.round(volume * 100) + '%';
    sliderEl.value = String(Math.round(volume * 100));
    const audible = enabled && !muted;
    switchEl.dataset.checked = audible ? 'true' : 'false';
    switchEl.setAttribute('aria-checked', audible ? 'true' : 'false');
    const switchLabel = audible ? '静音' : (!enabled ? '开启音频' : '取消静音');
    switchEl.setAttribute('aria-label', switchLabel);
    switchEl.title = switchLabel;
    panelEl.dataset.muted = muted ? 'true' : 'false';
    panelEl.dataset.state = state;
  }

  function setPanelOpen(open) {
    if (!volumeMode) return;
    ensureVolumePanel();
    panelOpen = Boolean(open);
    panelEl.hidden = !panelOpen;
    element.dataset.open = panelOpen ? 'true' : 'false';
    toggleBtn.setAttribute('aria-expanded', panelOpen ? 'true' : 'false');
    if (panelOpen) renderVolumePanel();
  }

  function toggleAudible() {
    if (enabled && !muted) {
      setMuted(true);
      return;
    }
    if (muted) setMuted(false);
    if (!enabled) enable();
    else resumeContext();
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
    if (volumeMode) return;
    volumeMode = true;
    element.classList.add('radio-audio--volume');
    ensureVolumePanel();
    toggleBtn.setAttribute('aria-haspopup', 'dialog');
    toggleBtn.setAttribute('aria-controls', 'radioVolumePanel');
    toggleBtn.setAttribute('aria-expanded', 'false');
    toggleBtn.removeAttribute('aria-pressed');
    muteBtn.hidden = true;
    element.dataset.open = 'false';
    document.addEventListener('pointerdown', onDocPointerDown, true);
    document.addEventListener('keydown', onDocKeyDown);
    renderMute();
    renderVolumeTrigger();
    renderVolumePanel();
  }

  renderMute();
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
    get muted() { return muted; },
    get volume() { return volume; },
    get panelOpen() { return panelOpen; },
    get state() { return state; },
  };
}
