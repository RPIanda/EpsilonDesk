// node tests/js/term_standalone_checklist.test.mjs
// 终端独立审查页（term.html / js/term-standalone.js）的「诚实登记」对账。
//
// 这一页的卖点是顶上那条审查清单，清单的价值全在「写上去的能力真的在代码里」。
// 所以本测不测 DOM（DOM 归浏览器闸门），只钉两条：
//   A. 每一条 `<file:line>` + 符号锚点都能回到 web/desk/js 的真实源码——
//      符号必须在该文件里出现（写不出符号＝这条是虚的），登记的行号与符号
//      实际所在不许离得太远（离远了＝重构后登记过期，宁可报错也不静默）；
//      行号选 ±40 容差而不是严格相等：term.js / term-tabs.js 正在被别人改，
//      严格相等只会把「还活着」误报成「已死」。
//   B. 新落的两个文件守本仓库红线：零 innerHTML、零内联样式、JS 零色值、
//      零 CDN/外链、HTML 零内联脚本（CSP 是 script-src 'self'，内联本来也进不来）。
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';

const HTML = new URL('../../web/desk/term.html', import.meta.url);
const BOOT = new URL('../../web/desk/js/term-standalone.js', import.meta.url);
const CSS = new URL('../../web/desk/css/term-standalone.css', import.meta.url);

const html = readFileSync(HTML, 'utf8');
const boot = readFileSync(BOOT, 'utf8');
const css = readFileSync(CSS, 'utf8');
const srcCache = new Map();
const esc = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
function srcOf(name) {
  if (!srcCache.has(name)) {
    const url = new URL(`../../web/desk/js/${name}`, import.meta.url);
    assert.ok(existsSync(url), `清单指向的文件不存在：js/${name}`);
    srcCache.set(name, readFileSync(url, 'utf8').split('\n'));
  }
  return srcCache.get(name);
}

/* ---- A. 清单逐条回源码 --------------------------------------------------- */
const entries = [...html.matchAll(
  /<li class="termso__ck">([\s\S]*?)<\/li>/g,
)].map((m) => {
  const code = /<code class="termso__ck-src"([^>]*)>([^<]*)<\/code>/.exec(m[1]);
  const grab = (k) => {
    const hit = new RegExp(`data-${k}="([^"]*)"`).exec(code ? code[1] : '');
    return hit ? hit[1] : null;
  };
  return {
    name: /termso__ck-name">([^<]*)</.exec(m[1])?.[1] || '',
    file: grab('file'),
    line: Number(grab('line')),
    sym: grab('sym'),
    text: code ? code[2] : '',
  };
});

const want = entries.length;
// 2026-12-06 会话快照整族退役（用户口径「彻底不恢复上次会话」）时「刷新恢复标签数
// 与自定义名」那条登记随实现一起删，地板 15→14；2026-12-11 清单第 2 项把「仅
// 刷新恢复」接回来，登记跟着补回一条（落点收窄成 sessionStorage）。地板仍留 14：
// 判据是「不许有人随手删条目」，不是「必须等于今天的条数」。
assert.ok(want >= 14, `清单条目缩水到 ${want} 条（退役后仍登记 14 条，少＝有人随手删）`);
assert.ok(entries.every((e) => e.name.trim().length > 4), '有条目的名称是空的');
assert.ok(entries.every((e, i, all) => all.findIndex((x) => x.name === e.name) === i),
  '清单里有重名条目');

for (const e of entries) {
  const at = `${e.file}:${e.line} 「${e.name}」`;
  assert.ok(e.file && e.sym && Number.isInteger(e.line) && e.line > 0, `登记缺属性：${at}`);
  const lines = srcOf(e.file);
  assert.ok(e.line <= lines.length, `行号越界（${e.file} 只有 ${lines.length} 行）：${at}`);
  // 符号必须真在登记行号附近（±40 行）：既挡住「虚写」（文件里根本没有这个符号），
  // 也挡住「行号飘到别的功能上去」。取最近一处，而不是文件里第一处——
  // 名字先出现在调用点很常见（term-tabs.js:74 就是 splitTab 的 onclick），故取
  // 行号附近的那一处而不是文件里的第一处；前缀允许 `.`（store.getItem 是方法名）。
  const re = new RegExp(`(^|[^\\w$])${esc(e.sym)}([^\\w$]|$)`);
  const lo = Math.max(0, e.line - 1 - 40);
  const hi = Math.min(lines.length, e.line + 40);
  const near = lines.slice(lo, hi).findIndex((l) => re.test(l));
  const where = lines.map((l, i) => (re.test(l) ? i + 1 : 0)).filter(Boolean);
  assert.ok(where.length > 0, `源码里找不到符号 ${e.sym}：${at} —— 这条是虚写，要么补实现要么删条目`);
  assert.ok(near >= 0,
    `登记行号已漂移：${at}，符号实际在 ${where.slice(0, 3).map((n) => `${e.file}:${n}`).join(' / ')}`);
  // 页面上给读者看的字面，必须与它自己的 data-file/data-line 一致（不两套话）
  assert.equal(e.text, `js/${e.file}:${e.line}`, `展示文本与登记属性不符：${at}`);
}

// 三条「不做」的承诺也不许被偷偷写成能力
for (const banned of ['拖放窗格', '标签分组', '会话录制']) {
  assert.ok(!html.includes(banned), `清单里出现了没实现的东西：${banned}`);
}

/* ---- A2. 页脚那条「所以这三条我没写」的说明：出处同样要回得到源码 -------
   这一页的诚实边界就长在那三行里；出处漂了，读者按图索骥会扑空。 */
const noteHit = /<p class="termso__check-note">([\s\S]*?)<\/p>/.exec(html);
assert.ok(noteHit, '「不写成能力」那段说明被删了——它是本页唯一的边界声明');
const note = noteHit[1].replace(/\s+/g, ' ');
const notClaimed = [
  { path: 'js/term.js', line: 8, needle: 'TUI 不承诺' },
  { path: 'js/ely-settings.js', line: 178, needle: 'background_blur' },
  { path: 'css/term-tabs.css', line: 53, needle: '不落地' },
];
for (const c of notClaimed) {
  assert.ok(note.includes(`${c.path}:${c.line}`), `「不做」说明里少了出处 ${c.path}:${c.line}`);
  const text = readFileSync(new URL(`../../web/desk/${c.path}`, import.meta.url), 'utf8').split('\n');
  assert.ok(c.line <= text.length, `出处行号越界：${c.path}:${c.line}`);
  const win = text.slice(Math.max(0, c.line - 4), c.line + 3).join('\n');
  assert.ok(win.includes(c.needle),
    `出处 ${c.path}:${c.line} 附近找不到「${c.needle}」——漂了就去改登记，别漂着写`);
}

/* ---- B. 红线扫描：新落的三个文件 ----------------------------------------
   先把注释剥掉再扫：这几个文件从头注到尾都在讲「零 innerHTML、零色值」，
   不剥的话扫描器讲的是注释，不是代码。 */
const deJs = (s) => s
  .replace(/\/\*[\s\S]*?\*\//g, ' ')
  .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ');
const deHtml = (s) => s.replace(/<!--[\s\S]*?-->/g, ' ');
const bootCode = deJs(boot);
const htmlCode = deHtml(html);
const cssCode = css.replace(/\/\*[\s\S]*?\*\//g, ' ');

const noInnerHTML = /innerHTML|outerHTML|insertAdjacentHTML|document\.write/;
for (const [name, text] of [['term-standalone.js', bootCode], ['term.html', htmlCode]]) {
  assert.ok(!noInnerHTML.test(text), `${name} 里出现了 innerHTML/document.write`);
}
assert.ok(!/style\s*=/.test(bootCode), 'term-standalone.js 写了内联样式（W-1.3 豁免清单固定不扩）');
assert.ok(!/\.style\.|setProperty\(/.test(bootCode), 'term-standalone.js 直接改元素样式');
assert.ok(!/style="|<style/.test(htmlCode), 'term.html 有内联样式或 <style> 块');
assert.ok(!/<script(?![^>]*\bsrc=)/.test(htmlCode), 'term.html 有内联脚本（CSP script-src \'self\'）');
// W-0：JS 一个色值都不写（十六进制 / rgb() / hsl() / 颜色名都算）
assert.ok(!/#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/.test(bootCode), 'term-standalone.js 里出现色值');
// 零第三方依赖、零 CDN
assert.ok(!/https?:\/\/|cdn\.|integrity=/.test(htmlCode + bootCode + cssCode), '出现了外链/CDN 引用');
// 本册不许新增色值字面量（四色冻结 R2）：只准走 --c-* / 既有令牌
assert.ok(!/#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/.test(cssCode),
  'term-standalone.css 写了色值字面量（必须走 token）');
// 只被独立页命中，一条都不许渗进桌面壳
for (const m of cssCode.matchAll(/(^|\})\s*([^{}@/]+)\{/g)) {
  const sel = m[2].trim();
  if (!sel || sel.startsWith('html[data-standalone="term"]')) continue;
  assert.ok(/^\./.test(sel), `未加独立页前缀的选择器会渗进桌面壳：${sel}`);
}
assert.ok(/html\[data-standalone="term"\][\s\S]*\bbody\b/.test(cssCode), '缺独立页的高度链起点');
// 高度链那条规则本身：三段 100% 缺一段，.termstage 就 0 高、fit() 自锁 24 行
assert.ok(/html\[data-standalone="term"\],\s*html\[data-standalone="term"\] > body\s*\{\s*height: 100%;?\s*\}/
  .test(cssCode), 'html→body 的 height:100% 那一条不见了（.termso__stage 会塌成 0 高）');
// 块注释必须成对：注释里出现「星号紧接斜杠」（把令牌族写成 --sp-*/ 就是这样）会
// 提前关掉注释，解析器接着把后面第一条规则当成残句整段吞掉——2026-11-14 本页
// 高度链第一次就是这么哑的，量出来是 html 高 95.6px 而不是 100%。
const opens = css.split('/*').length - 1;
const closes = css.split('*/').length - 1;
assert.equal(closes, opens,
  `term-standalone.css 块注释不成对（开 ${opens}／闭 ${closes}）：多出来的那处会吃掉紧跟的规则`);

console.log(`term_standalone_checklist: 清单 ${want} 条 + 「不做」3 条出处回到源码 + 红线 10 项全过`);
