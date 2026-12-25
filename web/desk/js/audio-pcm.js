/* ============================================================================
   edesk v2 · audio-pcm.js — rig PCM 的纯数据处理（无 DOM / 无 Web Audio）。

   手机端收的是裸 PCM：s16le / 立体声 / 48 kHz（由 /ws/audio 的 hello 帧
   声明）。本模块只做三件可单测的事：

   1. normalizeAudioHello()：校验服务端 hello，任何字段不对就拒绝建流；
   2. PcmFramer：按「帧大小」对齐跨包字节，并攒够 ~150ms 再交给 Web Audio，
      避免 42ms 的小块频繁排程造成抖动；
   3. pcm16leToChannels()：s16le 交错字节 → Float32 声道数组。

   判据在 tests/js/radio_audio.test.mjs。
   ========================================================================== */

export const S16LE = 's16le';
export const DEFAULT_SAMPLE_RATE = 48000;
export const DEFAULT_CHANNELS = 2;
export const DEFAULT_TARGET_SECONDS = 0.15;

const EMPTY = new Uint8Array(0);

/** 校验服务端 audio.hello；不合法返回 null（调用方保持关闭，不猜格式）。 */
export function normalizeAudioHello(payload) {
  if (!payload || typeof payload !== 'object') return null;
  if (payload.type !== 'audio.hello') return null;
  if (payload.sample_format !== S16LE) return null;
  const sampleRate = Number(payload.sample_rate);
  const channels = Number(payload.channels);
  if (!Number.isFinite(sampleRate) || sampleRate < 8000 || sampleRate > 192000) return null;
  if (!Number.isInteger(channels) || channels < 1 || channels > 8) return null;
  const frameBytes = channels * 2;
  const declaredFrame = Number(payload.frame_bytes);
  if (Number.isFinite(declaredFrame) && declaredFrame !== frameBytes) return null;
  const chunkBytes = Number(payload.chunk_bytes);
  return {
    sampleRate,
    channels,
    frameBytes,
    chunkBytes: Number.isFinite(chunkBytes) && chunkBytes > 0 ? chunkBytes : 8192,
  };
}

/** 把 s16le 交错字节解码成每声道一条 Float32Array（范围 [-1, 1)）。 */
export function pcm16leToChannels(bytes, channels) {
  const ch = Math.max(1, Math.floor(Number(channels) || 1));
  const frameBytes = ch * 2;
  const len = bytes && typeof bytes.byteLength === 'number' ? bytes.byteLength : 0;
  const frames = Math.floor(len / frameBytes);
  const out = Array.from({ length: ch }, () => new Float32Array(frames));
  if (!frames) return out;
  const view = new DataView(bytes.buffer, bytes.byteOffset, frames * frameBytes);
  for (let i = 0; i < frames; i += 1) {
    const base = i * frameBytes;
    for (let c = 0; c < ch; c += 1) {
      out[c][i] = view.getInt16(base + c * 2, true) / 32768;
    }
  }
  return out;
}

/**
 * 累积任意大小的 PCM 块：先按帧对齐（余字节留到下一块），攒够
 * targetSeconds 后一次性返回对齐的 Uint8Array，供 createBuffer 使用。
 */
export class PcmFramer {
  constructor({
    sampleRate = DEFAULT_SAMPLE_RATE,
    channels = DEFAULT_CHANNELS,
    targetSeconds = DEFAULT_TARGET_SECONDS,
  } = {}) {
    this.sampleRate = Math.max(8000, Math.floor(Number(sampleRate) || DEFAULT_SAMPLE_RATE));
    this.channels = Math.max(1, Math.floor(Number(channels) || DEFAULT_CHANNELS));
    this.frameBytes = this.channels * 2;
    const secs = Math.max(0.02, Number(targetSeconds) || DEFAULT_TARGET_SECONDS);
    this.targetBytes = Math.max(
      this.frameBytes,
      Math.round(this.sampleRate * secs) * this.frameBytes,
    );
    this._carry = EMPTY;
    this._pending = [];
    this._pendingBytes = 0;
  }

  get pendingBytes() {
    return this._pendingBytes;
  }

  reset() {
    this._carry = EMPTY;
    this._pending = [];
    this._pendingBytes = 0;
  }

  /** @param {ArrayBuffer|ArrayBufferView} chunk @returns {Uint8Array|null} */
  push(chunk) {
    let incoming;
    if (chunk instanceof Uint8Array) {
      incoming = chunk;
    } else if (chunk instanceof ArrayBuffer) {
      incoming = new Uint8Array(chunk);
    } else if (chunk && ArrayBuffer.isView(chunk)) {
      incoming = new Uint8Array(chunk.buffer, chunk.byteOffset, chunk.byteLength);
    } else {
      return null;
    }
    if (!incoming.byteLength) return null;

    let data = incoming;
    if (this._carry.length) {
      data = new Uint8Array(this._carry.length + incoming.byteLength);
      data.set(this._carry, 0);
      data.set(incoming, this._carry.length);
    }
    const complete = data.byteLength - (data.byteLength % this.frameBytes);
    this._carry = complete < data.byteLength ? data.slice(complete) : EMPTY;
    if (complete <= 0) return null;

    this._pending.push(data.subarray(0, complete));
    this._pendingBytes += complete;
    if (this._pendingBytes < this.targetBytes) return null;

    const merged = new Uint8Array(this._pendingBytes);
    let offset = 0;
    for (const part of this._pending) {
      merged.set(part, offset);
      offset += part.byteLength;
    }
    this._pending = [];
    this._pendingBytes = 0;
    return merged;
  }
}
