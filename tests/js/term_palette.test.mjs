// 批㊹ 终端 256 色令牌表合同测（M1 · §7-Q3「256 色表进 CSS 令牌，不破 W-0」）
// 钉三件事：① 256 个槽位各有令牌；② 每槽都有 .t-fg-N/.t-bg-N 登记；
// ③ term.js 里零色值——色值只许待在 CSS，这是 W-0 的正身，不是风格偏好。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('../../', import.meta.url));
const css = readFileSync(`${ROOT}web/desk/css/components.css`, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const js = readFileSync(`${ROOT}web/desk/js/term.js`, 'utf8');
// 断言一律只看代码体：历史说明注释里会出现 map256／16 色这类旧名字。
const code = js.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');

const decl = (name) => {
  const m = new RegExp(`--${name}(-\\d+)?:\\s*([^;}]+)`).exec(css);
  return m ? m[2].trim() : null;
};

test('0..255 每个槽位都有 --t-N 令牌，且值非空', () => {
  for (let n = 0; n < 256; n += 1) {
    const v = decl(`t-${n}`);
    assert.ok(v, `缺令牌 --t-${n}`);
    assert.match(v, /^(#[0-9a-fA-F]{6}|var\(--c-|color-mix)/, `--t-${n} 取值形态异常: ${v}`);
  }
});

test('0..255 每个槽位都有 .t-fg-N 与 .t-bg-N 登记（W-0 类登记）', () => {
  for (let n = 0; n < 256; n += 1) {
    assert.ok(css.includes(`.t-fg-${n} { color: var(--t-${n}); }`), `缺登记 .t-fg-${n}`);
    assert.ok(css.includes(`.t-bg-${n} { background: var(--t-${n}); }`), `缺登记 .t-bg-${n}`);
  }
});

test('term.js 零色值：SGR 与色板都只发类名，不拼颜色', () => {
  assert.ok(!/#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b/.test(code), 'term.js 里出现十六进制色值');
  assert.ok(!/\b(?:rgb|rgba|oklch|hsl|color-mix)\(/.test(code), 'term.js 里出现颜色函数');
  assert.ok(!/\b(?:color|background|borderColor)\s*[:=]/.test(code), 'term.js 里出现直接上色赋值');
});

test('256 色号位直达槽位，不再降采样到 16 色', () => {
  assert.match(code, /kind === 5[\s\S]{0,80}clamp256/, 'SGR 38;5 未走 256 槽');
  assert.ok(!/clamp16|map256|palette16/.test(code), '仍残留 16 色降采样的旧路径');
  assert.match(code, /for \(let i = 0; i < 256; i \+= 1\)/, '色板探针未批量读 256');
});
