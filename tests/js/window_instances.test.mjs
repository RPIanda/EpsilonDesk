// node tests/js/window_instances.test.mjs
// 多开（同一个 app 开第 2、3 扇窗）之后的四条「不许退回单实例」对账。
//
// 2026-11-15 用户口径：「终端竟然不能多开。这个限制未免有点严格了。」放开之后，
// 窗口 id 与 app key 从此是两件事：首扇 id 是裸 key，之后依次 terminal-2、terminal-3。
// 麻烦不在开窗那一下，在**所有拿 id 当 key 用的老地方**——这类地方一旦漏改，
// 症状不是报错而是静默降级（图标退成文字、快照恢复把多开那几扇直接丢掉、
// 第 2 扇的状态说给第 1 扇的标题栏）。所以这里逐条钉死：
//   A 归类一律经基名：APP_BY_KEY.get(...) 的实参必须是 baseKeyOf/kindOf/字面量 key，
//     不许直接喂 w.id / s.id（那正是「静默丢弃」的写法）；
//   B 终端那几颗回打窗口层的调用不许写死 'terminal'（winId 由 ctx 递进来）；
//   C 会话快照的边界（2026-12-11 改判）：只许刷新恢复，跨重启的落点仍不许复活；
//   D wm 那边 kind 要真进记录并导出 kindOf——A 组全部依赖这一颗。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../web/desk/js/${p}`, import.meta.url), 'utf8');
const deComment = (s) => s.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ');
const src = {
  desktop: read('desktop.js'),
  wm: read('wm.js'),
  overview: read('overview.js'),
  tabs: read('term-tabs.js'),
  term: read('term.js'),
  full: read('term-full.js'),
};

/* ---- A. 归类一律经基名 -------------------------------------------------- */
// 允许喂给 APP_BY_KEY.get 的实参：字面量 key（'terminal' 这类）、baseKeyOf(...)、
// wm.kindOf(...)、key 变量。凡是形如「某个窗口的 id」的直接喂去查表，一律算漏改。
const GET_RE = /APP_BY_KEY\.get\(\s*([^)]*?)\s*\)/g;
let seenA = 0;
for (const m of src.desktop.matchAll(GET_RE)) {
  seenA += 1;
  /* 规则只有一条：实参里出现「某个窗口的 id」，外面必须套着基名解析。
     没套就是漏改——查不到 → 图标退成文字、快照恢复直接丢窗，全是静默症状。 */
  const wrapped = /^(?:baseKeyOf|wm\.kindOf)\(/.test(m[1]);
  assert.ok(wrapped || !/\.id\b/.test(m[1]),
    `desktop.js 拿窗口 id 直查 APPS 表（多开的那几扇会被静默丢掉）：APP_BY_KEY.get(${m[1]})`);
}
assert.ok(seenA >= 2, `desktop.js 里 APP_BY_KEY.get 的调用点数了 ${seenA} 个，与工程实况不符，扫描可能失效`);
// overview 那颗应用标记同理：按基名查，否则 terminal-2 的图标退成「标题前三字」
assert.match(src.overview, /apps\.get\(\s*wm\.kindOf/, 'overview.js 的应用标记没按基名查登记表');
assert.match(src.desktop, /function baseKeyOf/, 'desktop.js 没有基名解析这一颗');

/* ---- B. 终端不许写死窗口 id -------------------------------------------- */
for (const [name, text] of [['term-tabs.js', src.tabs], ['term.js', src.term]]) {
  const code = deComment(text);
  const hard = [...code.matchAll(/ctx\.win(Tabs|Title)\(\s*'terminal'/g)];
  assert.equal(hard.length, 0,
    `${name} 把窗口 id 写死成 'terminal'：第 2 扇终端会把页签栏/状态说给第 1 扇 —— ${hard.map((h) => h[0]).join(' / ')}`);
}
assert.match(src.tabs, /const winId = ctx\.winId/, 'term-tabs.js 没接住壳层递进来的 winId');
assert.match(src.term, /ctx\.winId/, 'term.js 的状态没说给本窗（多开后要按 ctx.winId 走）');
// 标题也要带序号：两扇一模一样的标题在带子里分不出谁是谁
assert.match(src.tabs, /ctx\.winLabel/, 'term-tabs.js 的标题没接 winLabel（第 2 扇要叫 Terminal 2）');

/* ---- C. 会话快照的边界（2026-12-06 撤整族 → 2026-12-11 清单第 2 项接回一半）----
   2026-12-06 那批的判据是「根本没有这条路径」；清单第 2 项把「仅刷新恢复」接回来后，
   判据对象收窄成三条仍然成立的硬边界：
     ① 落点只许 sessionStorage：跨重启的那三个 IndexedDB 键必须继续缺席
        （terminal.v1 / desktop.v1 / band.model.v1），restore.js 也不许摸别的存储；
     ② 必须有「这一次是刷新」的判据：没有它，新开一扇标签就会复活上一会话；
     ③ wm 只许出序列化的一头（serialize），不许有读侧 applySaved——复开一律走
        桌面壳 openApp 的正常开窗路径，不在窗口层开后门。
   凭证红线一并钉住：恢复快照里不许出现 token/csrf（api.js 把 token 只留在内存）。 */
for (const [name, text] of [['term-tabs.js', src.tabs], ['desktop.js', src.desktop]]) {
  assert.doesNotMatch(deComment(text), /terminal\.v1|desktop\.v1|band\.model\.v1/,
    `${name} 还挂着跨重启的会话快照键：IndexedDB 那一族已按明令退役，不许借刷新恢复回来`);
}
assert.match(deComment(src.wm), /\bserialize\b/,
  'wm.js 没有 serialize()：刷新恢复拿不到窗口顺序与每扇的停泊旗');
assert.doesNotMatch(deComment(src.wm), /\bapplySaved\b/,
  'wm.js 不许有 applySaved()：复开必须走 openApp，窗口层不留第二条读盘路径');
const restore = read('restore.js');
assert.match(restore, /sessionStorage/, 'restore.js 不写在 sessionStorage：刷新恢复不许跨重启');
assert.doesNotMatch(deComment(restore), /localStorage|indexedDB|openDatabase|document\.cookie/,
  'restore.js 摸到了别的落点：恢复快照只许 sessionStorage 一处');
assert.match(restore, /reloadOnly/, 'restore.js 没有「这一次是刷新」的判据：新开标签会复活上一会话');
assert.doesNotMatch(deComment(restore), /csrf|\btoken\b/i,
  'restore.js 出现了凭证类字段：token 只许待在内存（api.js 红线）');
assert.match(deComment(src.term), /function requestAttach/,
  'term.js 没有 term.attach 这一路：挂回旧会话会变成重开一个 shell（boot 被重跑）');

/* ---- D. wm 那一侧的真值 ------------------------------------------------ */
assert.match(src.wm, /kind: opts\.kind \|\| id/, 'wm.open 没把 kind 记进窗口记录，kindOf 只能回 null');
assert.match(src.wm, /const kindOf = \(id\) => windows\.get\(id\)\?\.kind/, 'wm 没有 kindOf 这颗');
assert.ok(/open, close,[^\n]*\bkindOf\b[^\n]*/.test(src.wm), 'wm 没把 kindOf 导出');
// 派生 id 的号只看在开的窗（关掉的号可复用），且首扇必须是裸 key
assert.match(src.desktop, /if \(!wm\.has\(key\)\) return key;/, 'desktop.js 的首扇不再是裸 key');
// 多开的一级入口：2026-11-15 ⌘K 面板停装后一度落在 Alt+Shift+数字 那把加键上，
// 2026-11-28 用户口径「所有的应用都可以多开，不需要设置额外的键」——加键撤下，
// 入口改由顶部状态栏那一次点击带 fresh 旗子承担（onLaunch），热键那一路只管轮唤。
// 判据本体没动（多开必须有一级入口），换的是它盯哪一行。
assert.match(src.desktop, /onLaunch: \(row\) => openApp\(row\.key, undefined, \{ fresh: true \}\)/,
  '顶部状态栏点中一枚没带 fresh 旗子：多开没有一级入口了');
assert.doesNotMatch(src.desktop, /if \(ev\.shiftKey\) openApp\(key, undefined, \{ fresh: true \}\)/,
  'Ctrl+Alt+Shift+字母 那把加键已按明令撤下，不许偷偷接回来');
assert.match(src.desktop, /ctx\.openApp = \(key[^)]*\) => openApp\(key(?!, undefined, \{ fresh)/,
  '跨 App 桥不该每次都新开一扇（files 点十个文件＝十扇编辑器）');

console.log(`window_instances: 多开四条对账全过（APP_BY_KEY.get ${seenA} 处、终端回写 2 文件、快照只刷新恢复 4 文件、wm kind/kindOf）`);
