// node --test tests/js/radio_audio.test.mjs
// rig PCM 音频的纯数据处理 + 前后端接线不变量。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import {
  S16LE,
  DEFAULT_SAMPLE_RATE,
  DEFAULT_CHANNELS,
  DEFAULT_TARGET_SECONDS,
  normalizeAudioHello,
  pcm16leToChannels,
  PcmFramer,
} from '../../web/desk/js/audio-pcm.js';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');

/* ---- 1. audio.hello 校验 ------------------------------------------------ */
assert.equal(S16LE, 's16le');
assert.equal(DEFAULT_SAMPLE_RATE, 48000);
assert.equal(DEFAULT_CHANNELS, 2);
assert.equal(DEFAULT_TARGET_SECONDS, 0.15);

assert.deepEqual(normalizeAudioHello({
  type: 'audio.hello',
  available: true,
  sample_format: 's16le',
  sample_rate: 48000,
  channels: 2,
  frame_bytes: 4,
  chunk_bytes: 8192,
}), { sampleRate: 48000, channels: 2, frameBytes: 4, chunkBytes: 8192 });

assert.deepEqual(normalizeAudioHello({
  type: 'audio.hello',
  sample_format: 's16le',
  sample_rate: 44100,
  channels: 1,
}), { sampleRate: 44100, channels: 1, frameBytes: 2, chunkBytes: 8192 });

for (const bad of [
  null,
  {},
  { type: 'hello', sample_format: 's16le', sample_rate: 48000, channels: 2 },
  { type: 'audio.hello', sample_format: 'f32le', sample_rate: 48000, channels: 2 },
  { type: 'audio.hello', sample_format: 's16le', sample_rate: 4000, channels: 2 },
  { type: 'audio.hello', sample_format: 's16le', sample_rate: 192001, channels: 2 },
  { type: 'audio.hello', sample_format: 's16le', sample_rate: 48000, channels: 0 },
  { type: 'audio.hello', sample_format: 's16le', sample_rate: 48000, channels: 2.5 },
  { type: 'audio.hello', sample_format: 's16le', sample_rate: 48000, channels: 9 },
  { type: 'audio.hello', sample_format: 's16le', sample_rate: 48000, channels: 2, frame_bytes: 3 },
]) {
  assert.equal(normalizeAudioHello(bad), null, `非法 hello 必须拒绝: ${JSON.stringify(bad)}`);
}

/* ---- 2. s16le → Float32 声道解码 --------------------------------------- */
{
  const raw = new ArrayBuffer(12);
  const dv = new DataView(raw);
  // frame0 L=0 R=-32768; frame1 L=32767 R=-1; frame2 L=16384 R=0
  dv.setInt16(0, 0, true);
  dv.setInt16(2, -32768, true);
  dv.setInt16(4, 32767, true);
  dv.setInt16(6, -1, true);
  dv.setInt16(8, 16384, true);
  dv.setInt16(10, 0, true);
  const ch = pcm16leToChannels(new Uint8Array(raw), 2);
  assert.equal(ch.length, 2);
  assert.equal(ch[0].length, 3);
  assert.equal(ch[0][0], 0);
  assert.equal(ch[1][0], -1);
  assert.ok(ch[0][1] > 0.999 && ch[0][1] < 1, `0x7fff 必须贴近 +1，实得 ${ch[0][1]}`);
  assert.ok(Math.abs(ch[0][2] - 0.5) < 1e-6);
  assert.ok(Math.abs(ch[1][1] + 1 / 32768) < 1e-6);

  // 带 byteOffset 的视图（WebSocket/分帧后常见）也必须按视口读取。
  const wrapped = new Uint8Array(16);
  wrapped.set(new Uint8Array(raw), 4);
  const ch2 = pcm16leToChannels(wrapped.subarray(4, 16), 2);
  assert.deepEqual(Array.from(ch2[0]), Array.from(ch[0]));
  assert.deepEqual(Array.from(ch2[1]), Array.from(ch[1]));
}

/* ---- 3. PcmFramer 跨包帧对齐 + 攒够目标才出块 -------------------------- */
{
  const framer = new PcmFramer({ sampleRate: 8000, channels: 2, targetSeconds: 0.02 });
  assert.equal(framer.targetBytes, 640); // round(8000*0.02)*4
  const data = new Uint8Array(640);
  for (let i = 0; i < data.length; i += 1) data[i] = i & 255;

  assert.equal(framer.push(data.subarray(0, 1)), null, '1 字节不够一帧，先留 carry');
  assert.equal(framer.push(data.subarray(1, 639)), null, '尚未攒够 640 字节');
  assert.equal(framer.pendingBytes, 636);
  const out = framer.push(data.subarray(639));
  assert.ok(out instanceof Uint8Array);
  assert.equal(out.byteLength, 640);
  assert.deepEqual(Array.from(out), Array.from(data));
  assert.equal(framer.pendingBytes, 0);

  framer.push(new Uint8Array(4).fill(9));
  assert.equal(framer.pendingBytes, 4);
  framer.reset();
  assert.equal(framer.pendingBytes, 0);
  const resetOut = framer.push(new Uint8Array(640).fill(2));
  assert.ok(resetOut instanceof Uint8Array);
  assert.equal(resetOut.byteLength, 640);
  assert.ok(resetOut.every((v) => v === 2), 'reset 后旧 carry/pending 不能串进新流');
}

{
  // 默认 48k/s16le/立体声：4 个 8192B 块（32768B > 28800B）才输出一块。
  const framer = new PcmFramer();
  assert.equal(framer.targetBytes, 28800);
  let merged = null;
  for (let i = 0; i < 4; i += 1) {
    merged = framer.push(new Uint8Array(8192).fill(i + 1).buffer);
    if (i < 3) assert.equal(merged, null);
  }
  assert.ok(merged instanceof Uint8Array);
  assert.equal(merged.byteLength, 32768);
  assert.equal(merged[0], 1);
  assert.equal(merged[8192], 2);
  assert.equal(merged[32767], 4);
}

/* ---- 4. 前端实现与顶栏接线 --------------------------------------------- */
const radio = read('web/desk/js/radio-audio.js');
const pcm = read('web/desk/js/audio-pcm.js');
const main = read('web/desk/js/main.js');
const mobile = read('web/desk/js/mobile.js');
const island = read('web/desk/js/island.js');
const html = read('web/desk/index.html');
const mobileHtml = read('web/desk/mobile.html');
const css = read('web/desk/css/radio-audio.css');

assert.match(radio, /from '\.\/audio-pcm\.js';/);
assert.match(radio, /import \{ barVolumeIcon, volumeLevelNameEn \} from '\.\/nerd-bar\.js';/);
assert.match(radio, /WS_PATH = '\/ws\/audio';/);
assert.match(radio, /socket\.binaryType = 'arraybuffer';/);
assert.match(radio, /new Ctor\(\{ sampleRate: 48000, latencyHint: 'interactive' \}\)/);
assert.match(radio, /ctx\.resume\(\)/);
assert.match(radio, /normalizeAudioHello\(msg\)/);
assert.match(radio, /audio\.hello/);
assert.match(radio, /createBuffer\(format\.channels, frames, format\.sampleRate\)/);
assert.match(radio, /copyToChannel\(channels\[c\], c\)/);
assert.match(radio, /createGain\(\)/);
assert.match(radio, /setTargetAtTime/);
assert.match(radio, /toggleBtn\.addEventListener\('click', \(ev\) => \{\s*ev\.stopPropagation\(\);\s*setPanelOpen\(!panelOpen\);/);
assert.match(radio, /h\('span\.radio-audio\.radio-audio--volume'/);
assert.match(radio, /toggleBtn\.replaceChildren\(nfGlyph\(barVolumeIcon\(volume, muted \|\| state === 'error'\)\)\);/);
assert.match(radio, /h\('div\.radio-volume\[hidden\]'/);
assert.match(radio, /h\('div\.radio-volume__hero'/);
assert.match(radio, /h\('div\.radio-volume__title', \{\}, 'Audio'\)/);
assert.match(radio, /h\('span\.radio-volume__hero-sub'\)/);
assert.match(radio, /heroSubEl\.textContent = volumeLevelNameEn\(volume, muted\)\.toUpperCase\(\);/);
assert.match(radio, /h\('button\.radio-volume__toggle'[\s\S]*?role: 'switch'[\s\S]*?'aria-checked': 'true'/);
assert.match(radio, /h\('progress\.radio-volume__slider-bg',[\s\S]*?min: '0', max: '100'/);
assert.match(radio, /h\('input\.radio-volume__slider',\s*\{[\s\S]*?min: '0', max: '100', step: '5'/);
assert.match(radio, /h\('progress\.radio-volume__meter',[\s\S]*?min: '0', max: '100'/);
assert.match(radio, /function makeVolumeBlock\(label\)/);
assert.match(radio, /h\('span\.radio-volume__block-label', \{\}, label\)/);
assert.match(radio, /makeVolumeBlock\('OUTPUT'\)/);
assert.match(radio, /makeVolumeBlock\('INPUT'\)/);
assert.match(radio, /for \(const block of volumeBlocks\)/);
assert.match(radio, /block\.percentEl\.textContent = `\$\{pct\}%`;/);
assert.match(radio, /block\.sliderEl\.value = String\(pct\);/);
assert.match(radio, /block\.sliderBgEl\.value = String\(pct\);/);
assert.match(radio, /toggleEl\.addEventListener\('click',[\s\S]*?setMuted\(!muted\);/);
assert.match(radio, /function setMuted\(next\)/);
assert.match(radio, /const target = muted \? 0 : volume;/);
assert.match(radio, /pushPeak\(pcmPeak\(channels\)\);/);
assert.match(radio, /sliderEl\.addEventListener\('input',[\s\S]*?setVolume\(Number\(sliderEl\.value\) \/ 100\);/);
assert.match(radio, /if \(muted && volume > 0\) setMuted\(false\);/);
assert.match(radio, /function useVolumePanel\(\)/);
assert.doesNotMatch(radio, /toggleAudible|switchEl|levelEl|pctEl|muteBtn|volumeMode|radio-audio__mute/,
  '音量面板只保留 header 与 OUTPUT/INPUT 滑块，不回到旧开关/静音按钮分支');
assert.doesNotMatch(radio, /'SOURCES'|radio-volume__(?:devices|sources)/,
  '音量面板不得出现 SOURCES / 设备列表');
assert.match(radio, /ev\.key !== 'Escape'/);
assert.match(radio, /document\.addEventListener\('pointerdown', onDocPointerDown, true\)/);
assert.match(radio, /RECONNECT_BASE_MS = 500/);
assert.match(radio, /RECONNECT_MAX_MS = 5000/);
assert.match(radio, /ev\.code === 4029/);
assert.match(radio, /document\.hidden/);
assert.match(radio, /MAX_LEAD_SECONDS/);
assert.match(radio, /addEventListener\('pagehide'/);
assert.match(radio, /onstatechange/);
assert.match(radio, /active\.state === 'running'/);
assert.match(radio, /addEventListener\('pointerdown', onGesture, true\)/);
assert.match(radio, /addEventListener\('touchstart', onGesture/);
assert.match(radio, /resumeContext\(\);\s*\/\//);
assert.match(radio, /setState\('error'\)/);

for (const [name, src] of [['radio-audio.js', radio], ['audio-pcm.js', pcm]]) {
  assert.doesNotMatch(src, /\.innerHTML\b|innerHTML\s*=/, `${name} 禁止 innerHTML`);
  assert.doesNotMatch(src, /\.style\./, `${name} 禁止内联样式`);
  assert.doesNotMatch(src, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/, `${name} 禁止色值字面量`);
}

assert.match(main, /import \{ createRadioAudio \} from '\.\/radio-audio\.js';/);
assert.match(main, /const radioAudio = createRadioAudio\(\);/);
assert.match(main, /radioAudio\.useVolumePanel\(\);/);
assert.match(main, /island\?\.setBarExtra\?\.\(radioAudio\.element\);/);
assert.match(mobile, /import \{ createRadioAudio \} from '\.\/radio-audio\.js';/);
assert.match(mobile, /const radioAudio = createRadioAudio\(\);/);
assert.match(mobile, /radioMount\.append\(radioAudio\.element\);\s*radioAudio\.useVolumePanel\(\);/);
assert.match(island, /const slots = \[wifiSlot\];\s*if \(barExtra\) slots\.push\(barExtra\);\s*slots\.push\(sysmonSlot, batterySlot\);\s*barRight\.replaceChildren\(\.\.\.slots\);/);
assert.match(island, /function setBarExtra\(node\)/);
assert.match(island, /setBarExtra,/);

assert.match(html, /<link rel="stylesheet" href="\.\/css\/radio-audio\.css">/);
assert.ok(html.indexOf('./css/radio-audio.css') > html.indexOf('./css/island.css'),
  'radio-audio.css 必须排在 island.css 之后');
assert.match(mobileHtml, /id="statusbarRadio"/);
assert.match(mobileHtml, /<link rel="stylesheet" href="\.\/css\/radio-audio\.css">/);
{
  const right = mobileHtml.match(/<div class="statusbar__right">([\s\S]*?)<\/div>/);
  assert.ok(right, 'mobile.html 必须有 statusbar__right 右簇');
  const slots = ['data-slot="net"', 'id="statusbarRadio"', 'data-slot="sysmon"', 'data-slot="battery"'];
  const pos = slots.map((needle) => right[1].indexOf(needle));
  assert.ok(pos.every((i) => i >= 0), '右簇必须同时包含网口/系统资源/电池/音量四槽');
  assert.deepEqual(pos, [...pos].sort((a, b) => a - b), '手机顶栏右簇顺序必须是 网口→音量→系统资源→电池');
  assert.ok(mobileHtml.indexOf('id="statusbarRadio"') > mobileHtml.indexOf('class="statusbar__right"'),
    '音量槽必须挂在右簇，不能再留在左侧');
}
assert.match(css, /\.statusbar__radio \{/);
assert.match(css, /--bar-ico: 20px;/);
assert.match(css, /\.statusbar__radio \.radio-audio__btn \{[\s\S]*?width: 30px;[\s\S]*?height: var\(--status-h, 32px\);/);

assert.match(css, /\.radio-audio__btn\[hidden\] \{ display: none; \}/);
assert.match(css, /\.radio-audio__btn\[data-state="live"\]/);
assert.match(css, /\.radio-audio__btn\[data-state="error"\]/);
assert.match(css, /\.radio-audio--volume\[data-open="true"\] \.radio-audio__btn/);
assert.match(css, /\.radio-volume__title \{/);
assert.match(css, /\.radio-volume__hero-sub \{/);
assert.match(css, /\.radio-volume__toggle \{[\s\S]*?width: 42px;[\s\S]*?height: 22px;/);
assert.match(css, /\.radio-volume__toggle-knob \{[\s\S]*?width: 16px;[\s\S]*?height: 16px;/);
assert.match(css, /\.radio-volume__toggle\[data-on="true"\] \.radio-volume__toggle-knob \{[\s\S]*?left: 23px;/);
assert.match(css, /\.radio-volume__rule \{/);
assert.match(css, /\.radio-volume__block-label \{/);
assert.match(css, /\.radio-volume__percent \{/);
assert.match(css, /\.radio-volume__slider-bg::-webkit-progress-value/);
assert.match(css, /\.radio-volume__meter::-webkit-progress-value/);
assert.match(css, /\.radio-volume__slider::-webkit-slider-thumb \{[\s\S]*?width: 10px;[\s\S]*?height: 10px;/);
assert.match(css, /\.radio-volume\[data-muted="true"\]/);
assert.match(css, /border: 2px solid var\(--theme-blue, var\(--island-accent, var\(--c-ink\)\)\);/,
  '音量面板描边对齐参考图的 2px 主题蓝边');
assert.doesNotMatch(css, /\.radio-volume__(?:devices|sources)/,
  '面板不得保留设备列表 / 音源区样式');
assert.match(css, /\.radio-volume \{[\s\S]*?position: absolute;[\s\S]*?top: 100%;/);
assert.match(css, /\.radio-volume \{[\s\S]*?background: color-mix\(in srgb, var\(--island-bar-bg, var\(--c-bg\)\) 80%, transparent\);/,
  '音量面板必须与网口/资源面板同套 80% 透底');
assert.match(css, /\.radio-volume \{[\s\S]*?border-radius: 4px;/,
  '音量面板圆角必须与网口/资源面板一致为 4px');
assert.match(css, /\.radio-volume \{[\s\S]*?box-shadow: var\(--shadow-float\);/);
assert.doesNotMatch(css, /\.radio-audio__mute/, '旧桌面静音按钮样式必须删除');
assert.match(css, /var\(--bar-ico/);
assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/, '新 CSS 禁止硬编码色值');

console.log('radio_audio: hello 校验 / s16le 解码 / PcmFramer / Web Audio 与顶栏接线 全过');
