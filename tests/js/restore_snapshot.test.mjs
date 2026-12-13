// node tests/js/restore_snapshot.test.mjs
// 「仅刷新恢复」的代码闸门（2026-12-11 清单第 2 项）。
//
// 真浏览器里那次 F5 由用户自己实测；这里只钉**代码契约**，回答四个问题：
//   A 档写在哪、谁写、什么时候写（一个 key、一个 writer、300ms 去抖、走前补写）；
//   B 什么时候读回（只有 Navigation Timing 判成 reload 的那一次，且只兑现一次）；
//   C 挂回走哪条路（term.attach，不重跑 boot；挂回失败才落成新 shell 并补敲 boot）；
//   D 红线（sessionStorage 一处落点；CSRF/token 一个字都不进档）。
// 判据对象是源码本身——这些字符串一旦被改掉，上面四条里就有一条悄悄不成立了。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../web/desk/js/${p}`, import.meta.url), 'utf8');
const deComment = (s) => s.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ');
const src = {
  conn: read('conn.js'),
  restore: read('restore.js'),
  desktop: read('desktop.js'),
  wm: read('wm.js'),
  tabs: read('term-tabs.js'),
  term: read('term.js'),
  full: read('term-full.js'),
};
const code = Object.fromEntries(Object.entries(src).map(([k, v]) => [k, deComment(v)]));

/* ---- A. 落点与写手 ------------------------------------------------------ */
assert.match(code.restore, /const SNAP_KEY = 'edesk\.restore\.v1'/, '快照键名变了：老档会变成孤儿');
assert.match(code.restore, /const DEBOUNCE_MS = 300;/, '用户点名的是 300ms 去抖');
assert.match(code.restore, /sessionStorage\.setItem\(SNAP_KEY, JSON\.stringify\(body\)\)/,
  '快照不再写 sessionStorage：刷新恢复整条失效');
assert.doesNotMatch(code.restore, /localStorage|indexedDB|openDatabase|document\.cookie/,
  'restore.js 摸到了别的落点：跨标签/跨重启的落点已被明令撤下');
assert.match(code.restore, /export function registerCollector\(/, '没有采集器登记口：多来源会各写一份');
assert.match(code.restore, /export function schedule\(\)/, '没有去抖入口：调用方会各写各的 setTimeout');
assert.match(code.restore, /onPageLeave\(\(\) => \{ if \(pending \|\| dirty\) flushNow\(\); \}\)/,
  '走前补写没了：关标签不会等 300ms，那一帧就丢了');
// 空桌面才删档——而且必须先真拿到一份空数组（没注册上采集器时不许顺手删旧档）
assert.match(code.restore, /if \(Array\.isArray\(parts\.windows\) && !parts\.windows\.length\)/,
  '删档判据退回了「没拿到也算空」：采集器一晚注册，上一轮的档就被静默抹掉');
assert.doesNotMatch(code.restore, /if \(!\(parts\.windows \|\| \[\]\)\.length\)/,
  '老判据不许回来（理由同上）');

/* 桌面壳那两段来源必须都登记上，且登记发生在第一次 schedule 之前 */
assert.match(code.desktop, /restore\.registerCollector\('windows', \(\) => wm\.serialize\(\)\)/,
  'desktop.js 少登记了窗口清单那一段');
assert.match(code.desktop, /restore\.registerCollector\('focus', \(\) => wm\.focused\)/,
  'desktop.js 少登记了焦点那一段');
/* 登记必须排在「读档复开」之前：restoreWindows() 里开窗会触发 onBandChange → schedule，
   那时两段来源要是还没登记上，第一次落盘就只有半份（老代码就是这么把标签写没的）。 */
const regAt = code.desktop.indexOf("registerCollector('windows'");
const reopenAt = code.desktop.indexOf('restore.readSnapshot()');
assert.ok(regAt > 0 && reopenAt > regAt,
  '采集器登记排在读档复开之后：复开时那一次落盘只有半份');
assert.match(code.desktop, /for \(const fn of unregSnap\)/, '收场没有撤订采集器：壳层销毁后还在往 sessionStorage 写');
assert.match(code.desktop, /const onBandChange = \(\) => \{[\s\S]{0,200}?restore\.schedule\(\);/,
  '开窗/关窗不再触发落盘：刷新后窗口回不来');
assert.match(code.wm, /function serialize\(\)/, 'wm.js 没有 serialize()：窗口顺序与停泊旗无处可取');
assert.match(code.wm, /w\.instance\?\.snapshot\?\.\(\) \?\? null/,
  'wm.serialize 没去问 App 自己那一段：终端的标签清单会被丢掉');
assert.match(code.wm, /extra = null;[\s\S]{0,80}?catch/, '一个 App 的 snapshot 崩了会带走整份快照');

/* ---- B. 读回只认「刷新」这一种 ------------------------------------------ */
assert.match(code.restore, /performance\.getEntriesByType\?\.\('navigation'\)\?\.\[0\]/,
  '刷新判据换了：bfcache 回退与复制标签会被当成刷新');
assert.match(code.restore, /if \(nav\) return nav\.type === 'reload';/, "只有 'reload' 才算刷新");
assert.match(code.restore, /performance\.navigation\?\.type === 1/, '老引擎的退路没了');
assert.match(code.restore, /if \(!raw \|\| !reloadOnly\(\)\) \{/, 'readSnapshot 不再先判「是不是刷新」');
assert.match(code.restore, /if \(readOnce\) return null;/, '读侧没有一次性闸门：start() 重进会把窗口开两遍');
assert.match(code.restore, /Number\(parsed\.v\) === 1/, '版本号判据没了：旧格式的档会被当真');
assert.match(code.restore, /MAX_AGE_MS/, '过期判据没了：服务端最宽 8 分钟，10 分钟以上的档不该用');
assert.match(code.desktop, /const snap = restore\.readSnapshot\(\);/, '桌面壳不读档了');
assert.match(code.desktop, /if \(snap\) restoreWindows\(snap\);|restoreWindows\(snap\)/,
  '读到档却没复开');
assert.match(code.desktop, /resumeSlots\[id\] = w\.extra/, '复开时没把 App 自己那一段递进去');

/* ---- C. 挂回走 term.attach，且不重跑 boot ------------------------------- */
assert.match(code.term, /const RESUME_MAX = 64;/, '会话号长度闸门没了');
assert.match(code.term, /typeof ctx\.resumeSession === 'string'/, 'term.js 不接 resumeSession：复开只会新开一条 shell');
assert.match(code.term, /if \(sid\) requestAttach\(\);/, '活着之后没先挂回：刷新＝换一条新会话');
assert.match(code.term, /function requestAttach\(\)/, '没有 term.attach 这一路');
assert.match(code.term, /ctx\.termSession\?\.\(sid\)/, '会话号没回报给标签层：快照里存不到它');
assert.match(code.term, /session: \(\) => sid,/, '实例没暴露 session()：标签层只能存到空号');
assert.match(code.tabs, /resumeSession: seed\?\.session \|\| null/, '带 seed 的窗格没把会话号递给 term.js');
assert.match(code.tabs, /const seedTabs = Array\.isArray\(ctx\.resume\?\.tabs\)/, '标签层不接 resume');
assert.match(code.tabs, /snapshot\(\) \{[\s\S]{0,320}?session: sid \|\| null,[\s\S]{0,160}?cwd:[\s\S]{0,120}?active:/,
  '标签清单的形状变了（要 session/cwd/title/active 四项）');
assert.match(code.tabs, /isRestored: \(\) => restoredAny/, '没有「这一扇是挂回来的」旗子：boot 会被重敲');
assert.match(code.tabs, /onFresh\(fn\) \{/, '没有「挂回失败退成新 shell」的通知口：boot 永远补不上');
// boot 的两条路：挂回来了就不敲；退成新 shell 才敲
assert.match(code.full, /inner\.onFresh\?\.\(runBoot\);/, '挂回失败时没人补敲 boot');
assert.match(code.full, /if \(!inner\.isRestored\?\.\(\)\) runBoot\(\);/, '挂回来的窗也敲了 boot（会往 htop 屏幕上再发一行）');
assert.match(code.full, /snapshot: \(\) => inner\.snapshot\?\.\(\) \|\| null/, '壳层没把标签清单递上去');

/* ---- D. 租约号与道别 --------------------------------------------------- */
assert.match(code.conn, /const LEASE_KEY = 'edesk\.lease\.v1';/, '租约键名变了');
assert.match(code.conn, /sessionStorage\.setItem\(LEASE_KEY, raw\)/, '租约号没落 sessionStorage：刷新后认不出是同一条标签');
assert.match(code.conn, /^leaseId\(\);$/m, '租约号改回懒写了：开窗前刷新＝没有归属号');
assert.match(code.conn, /const PAGE_ID = newId\(\);/, 'page 号必须一文档一枚（模块顶层取一次）');
assert.match(code.conn, /frame = \{ \.\.\.obj \};/, 'sendTerm 原地盖号：调用方重试的那份对象就改不动了');
assert.match(code.conn, /if \(ids\.lease && frame\.lease === undefined\) frame\.lease = ids\.lease;/,
  'term.* 帧没盖 lease：服务端只能按 sid 收割，会掐掉隔壁标签的 shell');
assert.match(code.conn, /if \(frame\.page === undefined\) frame\.page = ids\.page;/,
  'term.* 帧没盖 page：socket 断开时服务端点不到名');
assert.match(code.conn, /if \(!ev \|\| !ev\.persisted\) sendTerm\(\{ type: 'term\.bye' \}\);/,
  'pagehide 的道别没了（或 bfcache 时误发）：60 秒档/8 分钟档分不开');

/* ---- 红线：凭证不进档 -------------------------------------------------- */
for (const [name, text] of [['restore.js', code.restore], ['conn.js', code.conn]]) {
  assert.doesNotMatch(text, /csrf|\btoken\b/i, `${name} 出现了凭证类字段：token 只许待在 api.js 的内存里`);
}

console.log('restore_snapshot: 落点/读回/挂回/租约/红线 五组对账全过');
