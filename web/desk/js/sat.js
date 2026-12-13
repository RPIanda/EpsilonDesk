/* ============================================================================
   edesk v2 · sat.js — SAT（桌面唤起绑定）的读侧键位解析
   --------------------------------------------------------------------------
   产品口径（2026-11-21 用户两轮拍板）：绑定是**主机级后台命令**配的，不在窗口里
   给输入格——

       python -m edesk sat Ctrl+Alt+S htop

   落盘一份全局表（src/edesk/backends/sat.py，Windows 落
   `%USERPROFILE%\.edesk\sat.json`），桌面壳登录后经 `GET /api/v1/desk/sat`
   读回来，按下那把键就开一扇 TUI 框架窗并把那一行喂进已经开好的 PTY。
   本文件只做两件纯计算：把 KeyboardEvent 折成规范组合串、把服务端的行建成索引。
   开不开窗、开哪一扇全在 desktop.js，这里一个 DOM 都不碰。
   --------------------------------------------------------------------------
   规范形态与后端 normalize_keys 逐字对齐（分隔符 +- 空格、修饰键定序去重、
   主键恰好一个）：两侧各写一套判据迟早漂移，所以**读侧只宽松、不新增合法键名**——
   后端没登记的键名这里也认不出来，宁可不开窗，绝不开错一扇。
   ========================================================================== */

/** 修饰键书写顺序，与后端 _MOD_ORDER 同序同字。 */
const MOD_ORDER = ['ctrl', 'alt', 'shift', 'meta'];

/** `ev.code` → 主键名。code 是物理键位，与键盘布局无关（俄语键盘上的 KeyS 仍是 s），
 *  所以它优先于 `ev.key`；这条口径与 desktop.js 的 hotkeyLetter 一致。 */
const CODE_MAIN = {
  Space: 'space', Tab: 'tab', Enter: 'enter', NumpadEnter: 'enter', Escape: 'escape',
  ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down',
  Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
  Minus: 'minus', Equal: 'equal', Slash: 'slash', Backslash: 'backslash',
  Comma: 'comma', Period: 'period', Semicolon: 'semicolon', Quote: 'quote',
  Backquote: 'backtick',
};

/** 兜底一路：没有 code（老浏览器、合成事件）时按 `ev.key` 认。
 *  只收后端 _KEY_NAMES 里登记过的那几个名字，且一律折成后端的那一枚规范名
 *  （return→enter、esc→escape：同一条绑定不能因为写法不同就对不上号）。 */
const KEY_MAIN = {
  ' ': 'space', enter: 'enter', return: 'enter', tab: 'tab',
  escape: 'escape', esc: 'escape',
  arrowleft: 'left', arrowright: 'right', arrowup: 'up', arrowdown: 'down',
  pageup: 'pageup', pagedown: 'pagedown', home: 'home', end: 'end',
  '-': 'minus', '=': 'equal', '/': 'slash', '\\': 'backslash',
  ',': 'comma', '.': 'period', ';': 'semicolon', "'": 'quote', '`': 'backtick',
};

/** 规范组合串里的一个合法主键？判据与后端 normalize_keys 同一条：
 *  单字符 ASCII 字母数字 ／ F1-F12 ／ 后端 _KEY_NAMES 折完别名剩下的那些名字。 */
const MAIN_NAMES = new Set([
  'space', 'tab', 'enter', 'escape', 'left', 'right', 'up', 'down',
  'home', 'end', 'pageup', 'pagedown', 'minus', 'equal', 'slash', 'backslash',
  'comma', 'period', 'semicolon', 'quote', 'backtick',
]);
function isMainKey(k) {
  return /^[a-z0-9]$/.test(k) || /^f(?:[1-9]|1[0-2])$/.test(k) || MAIN_NAMES.has(k);
}

/** 裸修饰键按下时 `ev.key` 的那几个值 → 规范修饰键名。
 *  2026-11-27 用户口径：「SAT 键就是 Windows 的 Win 键 / Linux 的 Super 键」，
 *  而 Win/Super 单按在 DOM 里就是一枚 keydown，主键位空着——所以规范串允许
 *  「只有修饰键」这一形（'meta'、'meta+alt'），与后端 normalize_keys 同步开口子。 */
const BARE_MOD = {
  Meta: 'meta', Control: 'ctrl', Alt: 'alt', Shift: 'shift',
};

/** 这次按键折成 'ctrl+alt+s' 或裸修饰的 'meta'／'meta+alt'；判不动回 null。 */
export function comboOf(ev) {
  const mods = [];
  if (ev.ctrlKey) mods.push('ctrl');
  if (ev.altKey) mods.push('alt');
  if (ev.shiftKey) mods.push('shift');
  if (ev.metaKey) mods.push('meta');

  /* 修饰键自身落下：串 = 当时按住的全部修饰键（含刚按下这枚，浏览器在
     keydown 时已把它的位置了）。Alt 按住再按 Win 与 Win 按住再按 Alt 收敛到
     同一串 'meta+alt'，先后顺序不进判据。 */
  const bare = BARE_MOD[ev.key];
  if (bare) {
    if (!mods.includes(bare)) return null;
    if (!mods.some((m) => m === 'ctrl' || m === 'alt' || m === 'meta')) return null;
    return MOD_ORDER.filter((m) => mods.includes(m)).join('+');
  }

  if (!mods.some((m) => m === 'ctrl' || m === 'alt' || m === 'meta')) return null;

  const code = String(ev.code || '');
  let main = null;
  const letter = /^Key([A-Z])$/.exec(code);
  const digit = /^Digit([0-9])$/.exec(code);
  const fn = /^F([1-9]|1[0-2])$/.exec(code);
  if (letter) main = letter[1].toLowerCase();
  else if (digit) main = digit[1];
  else if (fn) main = `f${fn[1]}`;
  else if (CODE_MAIN[code]) main = CODE_MAIN[code];

  if (!main) {
    const raw = String(ev.key || '').toLowerCase();
    if (/^[a-z0-9]$/.test(raw)) main = raw;
    else main = KEY_MAIN[raw] || null;
  }
  if (!main || !isMainKey(main)) return null;
  return `${MOD_ORDER.filter((m) => mods.includes(m)).join('+')}+${main}`;
}

/** Fn 那枚键的键形（2026-11-29 用户口径：全览＝Ctrl+Fn，搜索＝裸 Fn 后按任意首字母）。
 *  为什么单开一条而不并进 comboOf：Fn **不是 DOM 修饰键**——事件里没有 ev.fnKey，
 *  按下 Fn 时 ctrlKey/altKey/metaKey 全是 false，所以它只能当主键名看；而
 *  comboOf 那道「主键必须配 ctrl/alt/meta 之一」的门正好会把裸 Fn 判成 null。
 *  它也不进 SAT 绑定表：后端 normalize_keys 的键名清单里没有 fn，读侧绝不自造
 *  一个后端认不出的名字（宁可不开窗，绝不开错一扇）。
 *  待核：浏览器能不能收到 Fn 的 keydown 依机型/固件而定（不少掌机把 Fn+字母整枚
 *  折成 F13-F24 或媒体键，页面只见那枚结果）。在掌机上开 /desk/keys.html 实测。 */
export function fnOf(ev) {
  if (ev.key !== 'Fn' && ev.code !== 'Fn') return null;
  if (ev.ctrlKey && !ev.altKey && !ev.metaKey) return 'ctrl+fn';
  if (!ev.ctrlKey && !ev.altKey && !ev.metaKey && !ev.shiftKey) return 'fn';
  return null;
}

/** 把一条 `keys` 文本（"Ctrl-Alt S"／"ctrl+alt+shift+s"／"Win"／"Super+Alt"）折成规范串；
 *  不合法回 null。服务端 load() 已经过 normalize_keys，这一层是给测试与手改坏数据
 *  兜底的第二次验，判据与后端逐字同条：主键最多一个；不带主键时必须含 Meta。 */
export function normalizeKeys(raw) {
  const parts = String(raw || '').toLowerCase().replace(/[-\s]/g, '+').split('+').filter(Boolean);
  const mods = [];
  const keys = [];
  for (const p of parts) {
    if (p === 'ctrl' || p === 'control') push('ctrl');
    else if (p === 'alt' || p === 'option') push('alt');
    else if (p === 'shift') push('shift');
    else if (p === 'meta' || p === 'cmd' || p === 'command' || p === 'super' || p === 'win' || p === 'windows') push('meta');
    else keys.push(p);
  }
  function push(m) { if (!mods.includes(m)) mods.push(m); }
  if (keys.length > 1) return null;
  if (!mods.some((m) => m === 'ctrl' || m === 'alt' || m === 'meta')) return null;
  const ordered = MOD_ORDER.filter((m) => mods.includes(m));
  if (keys.length === 0) return ordered.includes('meta') ? ordered.join('+') : null;
  const main = keys[0];
  if (!isMainKey(main)) return null;
  return `${ordered.join('+')}+${main}`;
}

/** 服务端那一列绑定 → 组合串索引。坏行（键位不合法／命令空）静默丢：
 *  桌面启动不该被手改坏的一行拖死，与后端 load() 同一口径。 */
export function satIndex(rows) {
  const map = new Map();
  for (const r of Array.isArray(rows) ? rows : []) {
    const spec = normalizeKeys(r && r.keys);
    const command = String((r && r.command) || '').trim();
    if (!spec || !command) continue;
    map.set(spec, { keys: spec, command, label: String(r.label || command) });
  }
  return map;
}
