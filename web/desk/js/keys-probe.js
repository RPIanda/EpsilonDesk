/* ============================================================================
   edesk · keys-probe.js — 按键取证页的读数器（keys.html 的唯一脚本）。
   --------------------------------------------------------------------------
   两件事：
     ① 把 window 上 capture 阶段的 keydown 摊成可读的一行——壳层折出的规范串
        （sat.js 的 comboOf / fnOf，与桌面认键用的**就是同两个函数**，所以这里
        显示 null 就等于桌面上那把键按不出东西）、事件原始字段；
     ② 2026-12-05 加：按一张「可能被系统抢掉的键」清单逐行记读数。
        这张表是为了键位表（keymap.html）服务的：Windows 与浏览器各抢哪几把，
        纸面上说是抢不算证据，在这台机器上按一下才算（#72 验 Win 键就是这一坑）。
        「预期那一列」写的是**待验的说法**（来源＝官方文档，逐条另附），
        本页只报读数、不下结论：收到＝那一下到了页面；一直「未收到」＝被上层吃掉。

   口径两条没变：本页不 fetch、不写 storage，任何机器打开都能用；
   CSP 是 script-src 'self'，所以引导必须是外部模块、观感必须在 keys-probe.css（W-0）。
   红线照旧：零 innerHTML。
   ========================================================================== */

import { comboOf, fnOf } from './sat.js';

/* 待验清单。who＝预期是哪一层抢；want＝这一行算命中的判据（照规范串比）。
   分四组，顺序就是页面上的顺序：Windows 层 / 浏览器层 / 驱动与固件层 / 对照与壳层。
   「预期」那一列的措辞抄自官方清单（W＝Windows 键盘快捷方式页，E＝Edge 键盘快捷方式页，
   R＝RegisterHotKey 文档，U＝UI Events Code 规范，D＝Intel/AMD 显卡热键 FAQ），
   逐条可在页脚对答案；本页只报读数、不下结论。 */
const WATCH = [
  ['一 · Windows 自己占的（官方口径：含 Win 的快捷键归操作系统，RegisterHotKey 文档明说这类组合是「系统保留」）', [
    ['Win+Space', 'W：切换输入语言与键盘布局', (c) => c === 'meta+space'],
    ['Win+Shift+Space', 'W：反向切换输入语言/布局', (c) => c === 'meta+shift+ '],
    ['Win+Ctrl+Space', 'W：切回先前选定的输入项', (c) => c === 'meta+ctrl+ '],
    ['Win+Shift+S', 'W：框选区域截图（Snipping Tool）', (c) => c === 'meta+shift+s'],
    ['Win+D', 'W：显示/隐藏桌面', (c) => c === 'meta+d'],
    ['Win+E', 'W：打开文件资源管理器', (c) => c === 'meta+e'],
    ['Win+L', 'W：锁屏（PowerToys 文档：这把连重映射都不允许）', (c) => c === 'meta+l'],
    ['Win+Tab', 'W：打开任务视图', (c) => c === 'meta+tab'],
    ['Win+Arrows', 'W：贴左/贴右/最大化/最小化', (c) => /^meta\+(←|→|↑|↓)$/.test(c)],
    ['Win+Shift+Arrows', 'W：跨显示器移窗 / 上下拉伸', (c) => /^meta\+shift\+(←|→|↑|↓)$/.test(c)],
    ['Win+C', 'W：打开 Copilot（Copilot 不可用时＝打开搜索）', (c) => c === 'meta+c'],
    ['Win+Alt', 'W 未列裸 Win+Alt（原应用排备胎，2026-12-11 快捷键全删）→ 仍待核：两个修饰键同按时有没有一把「落键」上报', (c, f, ev) => ev.altKey && ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !/^(Alt|Meta)$/i.test(ev.key)],
    ['Win+Esc', 'W：关闭放大镜（我们的全屏键，先验可达性）', (c) => c === 'meta+escape'],
    ['Win+G', 'W：打开游戏栏（PowerToys：即使重映射也常照样弹出）', (c) => c === 'meta+g'],
    ['Win+Z', 'W：打开贴窗布局', (c) => c === 'meta+z'],
    ['Win+V', 'W：打开剪贴板历史', (c) => c === 'meta+v'],
    ['Win+W', 'W：打开小组件', (c) => c === 'meta+w'],
    ['Win+Q / Win+S', 'W：打开搜索', (c) => c === 'meta+q' || c === 'meta+s'],
    ['Win+.', 'W：打开表情面板', (c) => c === 'meta+.'],
    ['Win+Alt+↑ / ↓', 'W：贴上半屏 / 下半屏', (c) => /^meta\+alt\+(↑|↓)$/.test(c)],
    ['裸 Win', 'W：打开/关闭开始菜单', (c) => c === 'meta'],
    ['Copilot 键', 'U/MS：固件把它报成 Win+Shift+F23（掌机若有这颗，读数是这一形）', (c, f, ev) => /^F23$/i.test(ev.key) || c === 'meta+shift+f23'],
    ['Alt+Tab', 'W：在打开的窗口间切换（系统层走 WM_SYSKEYDOWN，可能「收到了但同时也切了窗」）', (c, f, ev) => ev.altKey && ev.key === 'Tab'],
    ['Alt+Esc', 'W：按打开顺序切窗', (c) => c === 'alt+esc'],
    ['Alt+F4', 'W：关闭当前窗口', (c, f, ev) => ev.altKey && /^F4$/i.test(ev.key)],
    ['Alt+Space', 'W：打开当前窗口的系统菜单', (c, f, ev) => ev.altKey && ev.key === ' '],
    ['Ctrl+Esc', 'W：打开开始菜单', (c) => c === 'ctrl+escape'],
    ['Ctrl+Shift+Esc', 'W：打开任务管理器', (c) => c === 'ctrl+shift+escape'],
    ['Ctrl+Alt+Del', 'W/安全屏幕：可信路径，任何应用与网页都拦不到（预期一定收不到）', (c, f, ev) => ev.ctrlKey && ev.altKey && /^(Delete|Del)$/i.test(ev.key)],
    ['Ctrl+Shift', 'W：多键盘布局时切换布局（裸修饰键组合）', (c, f, ev) => ev.ctrlKey && ev.shiftKey && /^(Control|Shift)$/.test(ev.key)],
    ['Alt+Shift', 'W 未列这一把裸组（只列 Ctrl+Shift）→ 待核', (c, f, ev) => ev.altKey && ev.shiftKey && /^(Alt|Shift)$/.test(ev.key) && !ev.ctrlKey],
    ['Ctrl+Space', 'W：中文输入法开/关', (c, f, ev) => ev.ctrlKey && !ev.altKey && !ev.metaKey && ev.key === ' '],
    ['PrintScreen', 'W：截图（R：这是唯一可被前台应用热键争取的系统键）', (c, f, ev) => /PrintScreen/i.test(ev.key)],
    ['Alt+PrintScreen', 'W：截取活动窗口', (c, f, ev) => ev.altKey && /PrintScreen/i.test(ev.key)],
  ]],
  ['二 · Edge / Chromium 占的（E＝Edge 官方快捷键页；重点是「收到了但顺带干别的事」那几把）', [
    ['Ctrl+T', 'E：新开标签页并切过去', (c) => c === 'ctrl+t'],
    ['Ctrl+W', 'E：关闭当前标签页（整个桌面会没掉）', (c) => c === 'ctrl+w'],
    ['Ctrl+F4', 'E：关闭当前标签页（同上）', (c, f, ev) => ev.ctrlKey && /^F4$/i.test(ev.key)],
    ['Ctrl+Shift+W', 'E：关闭整个窗口', (c) => c === 'ctrl+shift+w'],
    ['Ctrl+N', 'E：新开窗口', (c) => c === 'ctrl+n'],
    ['Ctrl+Shift+N', 'E：新开 InPrivate 窗口', (c) => c === 'ctrl+shift+n'],
    ['Ctrl+Shift+T', 'E：恢复最近关掉的标签页', (c) => c === 'ctrl+shift+t'],
    ['Ctrl+Shift+K', 'E：复制当前标签页', (c) => c === 'ctrl+shift+k'],
    ['Ctrl+Tab', 'E：切到下一个标签页', (c, f, ev) => ev.ctrlKey && ev.key === 'Tab'],
    ['Ctrl+Shift+Tab', 'E：切到上一个标签页', (c, f, ev) => ev.ctrlKey && ev.shiftKey && ev.key === 'Tab'],
    ['Ctrl+PgDn / PgUp', 'E：切下一个 / 上一个标签页', (c, f, ev) => ev.ctrlKey && /Page(Up|Down)/i.test(ev.key)],
    ['Ctrl+1…9', 'E：跳到第 N 个标签 / 最后一个', (c) => /^ctrl\+[1-9]$/.test(c)],
    ['Ctrl+L / K / E', 'E：聚焦地址栏 / 在地址栏搜索', (c) => /^ctrl+[lek]$/.test(c)],
    ['Alt+D', 'E：聚焦地址栏', (c) => c === 'alt+d'],
    ['F4', 'E：聚焦地址栏', (c, f, ev) => /^F4$/i.test(ev.key) && !ev.ctrlKey && !ev.altKey && !ev.metaKey],
    ['Ctrl+O', 'E：打开本机文件（弹文件选择框）（我们的鸟瞰键 2026-12-11 已删，不再撞这把）', (c) => c === 'ctrl+o'],
    ['Ctrl+Shift+O', 'E：打开收藏夹', (c) => c === 'ctrl+shift+o'],
    ['Ctrl+D', 'E：收藏本页', (c) => c === 'ctrl+d'],
    ['Ctrl+F / F3', 'E：页内查找', (c, f, ev) => c === 'ctrl+f' || /^F3$/i.test(ev.key)],
    ['Ctrl+G / Shift+G', 'E：查找下一处 / 上一处', (c) => c === 'ctrl+g' || c === 'ctrl+shift+g'],
    ['Ctrl+H', 'E：打开历史记录', (c) => c === 'ctrl+h'],
    ['Ctrl+J', 'E：打开下载列表', (c) => c === 'ctrl+j'],
    ['Ctrl+P', 'E：打印本页', (c) => c === 'ctrl+p'],
    ['Ctrl+R / F5', 'E：重新加载本页', (c, f, ev) => c === 'ctrl+r' || /^F5$/i.test(ev.key)],
    ['Ctrl+S', 'E：保存本页', (c) => c === 'ctrl+s'],
    ['Ctrl+U', 'E：查看网页源代码', (c) => c === 'ctrl+u'],
    ['Ctrl+M', 'E：当前标签静音', (c) => c === 'ctrl+m'],
    ['Ctrl+Shift+B', 'E：显示/隐藏收藏夹栏', (c) => c === 'ctrl+shift+b'],
    ['Ctrl+Shift+Del', 'E：打开清除浏览数据', (c) => c === 'ctrl+shift+delete'],
    ['Ctrl+Shift+I / J / C', 'E：开发者工具 / 控制台 / 检查元素', (c) => /^ctrl+shift+[ijc]$/.test(c)],
    ['F12', 'E：开发者工具', (c, f, ev) => /^F12$/i.test(ev.key)],
    ['F11', 'E：整页全屏（浏览器自己的，不是桌面壳的）', (c, f, ev) => /^F11$/i.test(ev.key)],
    ['F1', 'E：打开帮助', (c, f, ev) => /^F1$/i.test(ev.key)],
    ['F6 / Shift+F6 / Ctrl+F6', 'E：焦点在窗格间移动', (c, f, ev) => /^F6$/i.test(ev.key)],
    ['F7', 'E：插入光标浏览开/关', (c, f, ev) => /^F7$/i.test(ev.key)],
    ['F9', 'E：进入/退出沉浸式阅读器', (c, f, ev) => /^F9$/i.test(ev.key)],
    ['F10 / Shift+F10', 'E：聚焦「设置及更多」/ 打开右键菜单', (c, f, ev) => /^F10$/i.test(ev.key)],
    ['Alt+E / Alt+F', 'E：打开「设置及更多」菜单', (c) => c === 'alt+e' || c === 'alt+f'],
    ['裸 Alt', 'E：聚焦「设置及更多」按钮', (c, f, ev) => ev.key === 'Alt' && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey],
    ['Alt+← / Alt+→', 'E：后退 / 前进（会把桌面这个标签导航走）', (c) => /^alt\+(←|→)$/.test(c)],
    ['Alt+Home', 'E：在当前标签打开主页', (c) => c === 'alt+home'],
    ['Space / Shift+Space / PgUp / PgDn', 'E：整页滚动一屏（焦点不在输入框时）', (c, f, ev) => ev.key === ' ' || /Page(Up|Down)/i.test(ev.key)],
    ['Home / End', 'E：跳到页面顶 / 底', (c) => c === 'home' || c === 'end'],
    ['Esc', 'E：停止加载 / 关掉弹窗', (c) => c === 'esc'],
  ]],
  ['三 · 驱动、固件与掌机键（预期：多半收不到——U 规范里 Fn 连独立 code 都不一定有）', [
    ['Ctrl+Alt+Arrows', 'D：核显旋转屏幕（Intel 文档：六代核显后已移除，待核）', (c) => /^ctrl\+alt\+(←|→|↑|↓)$/.test(c)],
    ['Ctrl+Alt+F1', 'D(Intel)：打开 Intel 图形面板（默认关闭，OEM 可禁）', (c, f, ev) => ev.ctrlKey && ev.altKey && /^F1$/i.test(ev.key)],
    ['Alt+R', 'D(AMD)：Radeon Overlay（AMD FAQ：默认开启）', (c) => c === 'alt+r'],
    ['裸 Fn', 'U：固件层修饰键，规范说它通常不产生独立 code（预期收不到）', (c, f) => f === 'fn'],
    ['Ctrl+Fn', '原应用排键之一（2026-12-11 快捷键全删；这条仍值得量——Fn 到底上不上报）', (c, f) => f === 'ctrl+fn'],
    ['Fn+Space / Fn+Arrows', 'D：厂商功能键（常见做法是固件直接改成别的键形上报）', (c, f, ev) => ev.code === 'Fn' || (ev.key === ' ' && ev.getModifierState && ev.getModifierState('Fn'))],
  ]],
  ['四 · 对照与桌面壳已占（这几把应当收得到；收到就证明页面本身没问题）', [
    ['Ctrl+O', '原我们的鸟瞰（2026-12-11 快捷键全删，壳层不再占这把；留着这一行量浏览器自己吃不吃）', (c) => c === 'ctrl+o'],
    ['Ctrl+Shift+Home', '终端回顶部', (c) => c === 'ctrl+shift+home'],
    ['Alt+W', '滚动带移出工作区', (c) => c === 'alt+w'],
    ['Alt+Shift+Arrows', '滚动带挪窗（W：Start 菜单聚焦时同样用它挪磁贴，冲突面小）', (c) => /^alt\+shift\+(←|→|↑|↓)$/.test(c)],
    ['Ctrl+Alt+字母', '原一级直达应用（2026-12-11 快捷键全删，派生键设施已从 desktop.js 删净）', (c) => /^ctrl\+alt\+[a-z0-9]$/.test(c)],
    ['Ctrl+Shift+V', '粘贴（我们占用；E 官方也列了它＝不带格式粘贴）', (c) => c === 'ctrl+shift+v'],
    ['Ctrl+[', '给前台发 ESC', (c) => c === 'ctrl+[' ],
    ['F2', '会话改名', (c, f, ev) => /^F2$/i.test(ev.key)],
    ['字母 / 数字裸键', '打字：应当全部收得到', (c, f, ev) => /^[a-z0-9]$/i.test(ev.key) && !ev.ctrlKey && !ev.altKey && !ev.metaKey],
  ]],
];

const els = {
  combo: document.getElementById('kp-combo'),
  meta: document.getElementById('kp-meta'),
  list: document.getElementById('kp-list'),
  rows: document.getElementById('kp-rows'),
  copy: document.getElementById('kp-copy'),
  count: document.getElementById('kp-count'),
};

const hits = new Map();
for (const [, rows] of WATCH) for (const [label, expect, want] of rows) hits.set(label, { n: 0, last: '', expect, want });

function buildList() {
  for (const [title, rows] of WATCH) {
    const h = document.createElement('h3');
    h.className = 'kp__group';
    h.textContent = title;
    els.list.appendChild(h);
    for (const [label] of rows) {
      const li = document.createElement('li');
      li.className = 'kp__item';
      li.dataset.label = label;
      li.dataset.state = 'none';
      const k = document.createElement('span'); k.className = 'kp__k'; k.textContent = label;
      const e = document.createElement('span'); e.className = 'kp__expect'; e.textContent = hits.get(label).expect;
      const s = document.createElement('span'); s.className = 'kp__s'; s.textContent = '未收到';
      li.append(k, e, s);
      els.list.appendChild(li);
    }
  }
}

function paintList() {
  let got = 0;
  for (const li of els.list.querySelectorAll('.kp__item')) {
    const hit = hits.get(li.dataset.label);
    li.querySelector('.kp__s').textContent = hit.n ? `收到 ${hit.n} 次 · 最近 ${hit.last}` : '未收到';
    li.dataset.state = hit.n ? 'got' : 'none';
    if (hit.n) got += 1;
  }
  if (els.count) els.count.textContent = `已验 ${got} / ${hits.size} 把`;
}

function row(ev, combo, fn) {
  const li = document.createElement('li');
  const mods = [ev.ctrlKey && 'Ctrl', ev.altKey && 'Alt', ev.shiftKey && 'Shift', ev.metaKey && 'Win']
    .filter(Boolean).join('+') || '—';
  li.textContent = `${combo || fn || '（壳层不认）'}  ·  key=${ev.key}  code=${ev.code || '—'}  修饰=${mods}`;
  els.rows.prepend(li);
  while (els.rows.children.length > 20) els.rows.lastElementChild.remove();
}

window.addEventListener('keydown', (ev) => {
  const combo = comboOf(ev) || '';
  const fn = fnOf(ev);
  const shown = fn || combo || null;
  els.combo.textContent = shown || '（收得到，但壳层不认这形）';
  els.combo.dataset.state = shown ? 'hit' : 'miss';
  els.meta.textContent = `key="${ev.key}" · code="${ev.code || '—'}" · Ctrl=${ev.ctrlKey} Alt=${ev.altKey} Shift=${ev.shiftKey} Win=${ev.metaKey} · repeat=${ev.repeat}`;
  for (const [label, hit] of hits) {
    if (hit.want(combo, fn, ev)) {
      hit.n += 1;
      hit.last = `${ev.code || ev.key}${ev.ctrlKey ? '+ctrl' : ''}${ev.metaKey ? '+win' : ''}`;
    }
  }
  paintList();
  row(ev, combo, fn);
  ev.preventDefault();          // 别让 Win+… 那几把在页面上触发系统行为，看不清读数
}, true);

window.addEventListener('keyup', (ev) => {
  els.meta.textContent = `（keyup）key="${ev.key}" · code="${ev.code || '—'}"`;
});

if (els.copy) {
  els.copy.addEventListener('click', () => {
    const lines = ['按键抢占体检（这台机器 · ' + new Date().toLocaleString() + '）', '浏览器：'
      + (/Edg\//.test(navigator.userAgent) ? 'Edge' : /Chrome\//.test(navigator.userAgent) ? 'Chrome' : navigator.userAgent.slice(0, 40))
      + ' · 系统：' + (navigator.platform || '—')];
    for (const [title, rows] of WATCH) {
      lines.push('', '## ' + title);
      for (const [label] of rows) {
        const h = hits.get(label);
        lines.push(`${label} = ${h.n ? `收到 ${h.n} 次（最近 ${h.last}）` : '未收到（被上层吃掉）'} · 预期：${h.expect}`);
      }
    }
    const text = lines.join('\n');
    navigator.clipboard?.writeText(text);
    els.copy.textContent = '已复制，贴回对话即可';
    setTimeout(() => { els.copy.textContent = '复制体检结果'; }, 2000);
  });
}

buildList();
paintList();
