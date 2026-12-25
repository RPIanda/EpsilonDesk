/* ============================================================================
   edesk v2 · radio-audio.js — rig 电台音频的开关/静音与 Web Audio 播放器。

   链路：mpv --ao=pcm → /run/edesk/audio.fifo → 后端 /ws/audio（二进制 PCM）
        → 本模块（s16le 48k 立体声）→ AudioBufferSourceNode → GainNode → 输出。

   关键约束：
   - 浏览器自动播放策略要求用户手势：音频默认关闭，只有点按顶栏的
     「电台音频」按钮时才在 click 回调里创建/恢复 AudioContext；
   - 断线自动重连（500ms 起，封顶 5s），重连后继续播新收到的实时 PCM；
   - 静音走 GainNode（不中断拉流），关闭则关 WebSocket + 停源 + 关 AudioContext；
   - 不写 innerHTML / 内联样式 / 色值；UI 挂进岛顶栏右簇，不改终端布局。
   -------------------------------------------------------------------------- */

import { h } from './dom.js';
import { icon } from './icons.js';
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
    toggleBtn.replaceChildren(glyph(next === 'off' ? 'music' : next === 'error' ? 'volume-x' : 'music', '♪'));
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

  function applyMuteGain() {
    if (!gain || !ctx) return;
    const value = muted ? 0 : 1;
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
    applyMuteGain();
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
    if (!ctx || ctx.state !== 'running') return; // 等用户手势恢复 AudioContext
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
    muteBtn.hidden = false;
    renderMute();
    ctx = makeContext();                         // 必须在 click 手势同步栈里创建
    if (!ctx) {
      enabled = false;
      muteBtn.hidden = true;
      errorReason = '浏览器不支持 Web Audio';
      setState('error');
      return;
    }
    gain = ctx.createGain();
    gain.gain.value = muted ? 0 : 1;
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
    muteBtn.hidden = true;
    setState('off');
  }

  toggleBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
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
    resumeContext();
  };
  const onPageHide = (ev) => {
    if (!ev.persisted) disable();
  };
  window.addEventListener('online', onOnline);
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('pagehide', onPageHide);

  renderMute();
  setState('off');

  return {
    element,
    destroy() {
      window.removeEventListener('online', onOnline);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('pagehide', onPageHide);
      disable();
    },
    get enabled() { return enabled; },
    get muted() { return muted; },
    get state() { return state; },
  };
}
