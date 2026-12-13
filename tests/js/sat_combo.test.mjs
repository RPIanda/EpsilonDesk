// node --test tests/js/sat_combo.test.mjs
// SAT 键位折形对账：KeyboardEvent → 规范串 → 绑定索引。
//
// 为什么钉这一张：2026-11-27 用户把 SAT 键重定义为「Windows 的 Win 键 /
// Linux 的 Super 键」，规范串从此多了一形——**只有修饰键、没有主键**
// （'meta'、'alt+meta'：定序按 ctrl+alt+shift+meta，Win+Alt 落在这条上）。判据前端（sat.js）与后端（backends/sat.py）各写一套，
// 漂移的后果是「配好了按了没反应」这种查半天的病。两侧跑同一张表，
// 表在这里，Python 那份在 tests/test_sat.py。
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { comboOf, normalizeKeys, satIndex } from '../../web/desk/js/sat.js';

const ev = (key, code, mods = {}) => ({
  key, code,
  ctrlKey: !!mods.ctrl, altKey: !!mods.alt, shiftKey: !!mods.shift, metaKey: !!mods.meta,
});

test('comboOf：带主键的组合照旧', () => {
  assert.equal(comboOf(ev('s', 'KeyS', { ctrl: 1, alt: 1 })), 'ctrl+alt+s');
  assert.equal(comboOf(ev('1', 'Digit1', { ctrl: 1, alt: 1, shift: 1 })), 'ctrl+alt+shift+1');
  assert.equal(comboOf(ev('F7', 'F7', { ctrl: 1, alt: 1 })), 'ctrl+alt+f7');
  assert.equal(comboOf(ev(' ', 'Space', { ctrl: 1 })), 'ctrl+space');
  assert.equal(comboOf(ev('a', 'KeyA')), null);            // 裸打字不配键
  assert.equal(comboOf(ev('Shift', 'ShiftLeft', { shift: 1 })), null);  // 只有 Shift：无主修饰
});

test('comboOf：裸 Win 与 Win+Alt（2026-11-27 新形）', () => {
  assert.equal(comboOf(ev('Meta', 'MetaLeft', { meta: 1 })), 'meta');
  // 先后顺序不进判据：Win 按住再 Alt、Alt 按住再 Win，收敛到同一串。
  assert.equal(comboOf(ev('Alt', 'AltLeft', { meta: 1, alt: 1 })), 'alt+meta');
  assert.equal(comboOf(ev('Meta', 'MetaLeft', { alt: 1, meta: 1 })), 'alt+meta');
  assert.equal(comboOf(ev('Meta', 'MetaRight', { meta: 1, shift: 1 })), 'shift+meta');
  // 裸 Ctrl / 裸 Alt 也折得出串，但后端存不进去（见 normalizeKeys 那侧）：
  // 折形宽松、登记严格，查表自然落空，不会误触。
  assert.equal(comboOf(ev('Control', 'ControlLeft', { ctrl: 1 })), 'ctrl');
  assert.equal(comboOf(ev('Alt', 'AltLeft', { alt: 1 })), 'alt');
});

test('normalizeKeys：写法千般，规范只一枚', () => {
  assert.equal(normalizeKeys('Ctrl-Alt S'), 'ctrl+alt+s');
  assert.equal(normalizeKeys('ctrl+alt+shift+s'), 'ctrl+alt+shift+s');
  assert.equal(normalizeKeys('Win'), 'meta');
  assert.equal(normalizeKeys('Super'), 'meta');
  assert.equal(normalizeKeys('super alt'), 'alt+meta');
  assert.equal(normalizeKeys('Win+T'), 'meta+t');
});

test('normalizeKeys：不合法的一律 null，且裸修饰只认含 Meta 的', () => {
  assert.equal(normalizeKeys(''), null);
  assert.equal(normalizeKeys('a'), null);                 // 无修饰的裸字母
  assert.equal(normalizeKeys('Shift'), null);             // 只有 Shift
  assert.equal(normalizeKeys('Ctrl'), null);              // 裸 Ctrl：打字天天按
  assert.equal(normalizeKeys('Alt'), null);               // 裸 Alt：同上
  assert.equal(normalizeKeys('Ctrl+Alt'), null);          // 无主键又不含 Meta
  assert.equal(normalizeKeys('Ctrl+Alt+S+D'), null);      // 主键多于一个
  assert.equal(normalizeKeys('Ctrl+Alt+F13'), null);      // 不存在的键名
});

test('satIndex：坏行静默丢，好行按规范串建索引', () => {
  const map = satIndex([
    { keys: 'Win', command: 'htop' },
    { keys: 'Super+Alt', command: 'overview' },
    { keys: 'Ctrl+Alt+S', command: 'bash' },
    { keys: 'Ctrl', command: 'rm -rf /' },                 // 存不进来的坏行
    { keys: 'Win', command: '  ' },                        // 命令空
  ]);
  assert.deepEqual([...map.keys()], ['meta', 'alt+meta', 'ctrl+alt+s']);
  assert.equal(map.get('meta').command, 'htop');
  assert.equal(map.get('meta').label, 'htop');
});
