/* ============================================================================
   edesk v2 · island-launch.js — 顶部状态栏中间那排应用（叫出来才在，就地筛）
   --------------------------------------------------------------------------
   对着《终端顶部状态栏交互设计文档_优化版》第三~八章逐条落：
     · 三 激活：一把键进入，中间区变空白，**没有输入光标**，直接打字即搜
     · 四 结果：图标横排填满岛高、默认只显图标不显名、溢出走预滚动
     · 五 演出：按结果数量分三档，输入变快就降级，旧结果 80ms 淡出不排队
     · 六 预滚动：指针落在中间区左右两侧加速区内才滚，速度走对数插值
     · 七 全览：同一块地方改成平铺所有可运行应用，键盘与预滚动同一条路
     · 八 退出：Esc 回 Idle；Enter/点击即启动
   --------------------------------------------------------------------------
   两条与文档不同的地方，理由写在这儿（不是随手改）：
   1. **Tooltip 落在图标右侧岛内，不做「正上方弹出」**：文档第二章把岛定成贴顶
      全幅长条，屏幕顶上沿之上没有空间可弹；文档第九章②自己给了替代方案
      「在岛内用名称文字临时替换该图标本身」，这里就取那条，既不遮终端也不出屏。
   2. **入场取「逐块解码 + 扫描线」两式，像素粒子聚合暂未上**：文档第五章明文
      「首选 A，开发时择优」，而第九章④要求粒子走 Canvas/GPU 合成层、不许逐
      节点做 transition。掌机上 20px 条带同时进 8 个图标是明确的掉帧场景，所以
      先只用 transform+opacity 的 CSS 合成（解码点亮=透明度、扫描线=一条位移
      亮带），粒子留作后续项，配置面 perfDurationScale 与动效三档已经打通。
   --------------------------------------------------------------------------
   本模块不碰后端、不碰主题令牌：颜色全在 island.css 的 island--bar 一族里，
   JS 只翻 dataset / classList / textContent 与两个纯计算函数（可单测）。
   ========================================================================== */

import { h } from './dom.js';
import { icon } from './icons.js';

/* ---- 匹配（纯计算，单测覆盖） -------------------------------------------- */

/** 汉字 → 全拼的最小表：只登记登记面里真出现过的应用名字用字，谁新加中文应用名
 *  就在这儿补一行（配套测试会挡住漏字：tests/js/island_launch.test.mjs）。
 *  为什么不内建完整汉字表：一份常用字表就是几千条，装进零构建的读侧不划算。 */
const HAN_PY = {
  /* 应用登记面（desktop.js 的 APPS）*/
  终: 'zhong', 端: 'duan', 设: 'she', 置: 'zhi', 编: 'bian', 辑: 'ji', 器: 'qi',
  音: 'yin', 乐: 'yue', 框: 'kuang', 架: 'jia',
  /* 同一份登记面里其余带 label 的行：布局名、电源项、托盘项 */
  滚: 'gun', 带: 'dai', 无: 'wu', 外: 'wai', 壳: 'ke',
  关: 'guan', 机: 'ji', 重: 'chong', 启: 'qi', 休: 'xiu', 眠: 'mian',
  屏: 'ping', 保: 'bao', 显: 'xian', 示: 'shi', 界: 'jie', 面: 'mian',
  形: 'xing', 态: 'tai', 载: 'zai', 页: 'ye', 退: 'tui', 出: 'chu',
  登: 'deng', 录: 'lu', 网: 'wang', 络: 'luo',
  /* 岛与面板上还会露出来的字，顺路备着（同音字各占一键，如 启/气 都是 qi）*/
  文: 'wen', 件: 'jian', 活: 'huo', 动: 'dong', 系: 'xi', 统: 'tong',
  电: 'dian', 源: 'yuan', 日: 'ri', 历: 'li', 天: 'tian', 气: 'qi',
  相: 'xiang', 图: 'tu', 片: 'pian', 视: 'shi', 频: 'pin', 效: 'xiao',
  菜: 'cai', 单: 'dan', 桌: 'zhuo', 中: 'zhong', 搜: 'sou', 索: 'suo',
  通: 'tong', 知: 'zhi',
  /* #70 那批 TUI 应用的中文 label（测试逐字盯这张表，缺字＝岛里打字搜不到它） */
  版: 'ban', 本: 'ben', 管: 'guan', 理: 'li', 模: 'mo', 糊: 'hu',
  查: 'cha', 找: 'zhao', 集: 'ji', 群: 'qun', 控: 'kong', 制: 'zhi',
  台: 'tai', 档: 'dang', 浏: 'liu', 览: 'lan', 请: 'qing', 求: 'qiu',
  客: 'ke', 户: 'hu',
  /* 2026-11-28 用户那张 11 款清单里新登记的两款（Hitvid/Wtfutil）；同批明令把
     k9s/slumber/lazydocker 全删，所以「容器看板」那两字也跟着撤了。 */
  字: 'zi', 符: 'fu', 画: 'hua', 仪: 'yi', 表: 'biao',
  资: 'zi',
  /* 2026-11-29 资源面板底部那颗「打开资源仪表」（desktop.js 注入的 label）带出来的两字。 */
  打: 'da', 开: 'kai',
  /* 2026-12-05 晚登记面「Wtfutil 资源仪表」换成「Btop 资源监视」带出来的「监」。
     与 文/件 同音（都 jian），按本表既有的同音字口径各占一键，不打架。 */
  监: 'jian',
};

/** 一行应用 → { full: 'zhongduan', init: 'zd' }；没有汉字回空串。 */
export function pinyinOf(text) {
  let full = '';
  let init = '';
  for (const ch of String(text || '')) {
    const py = HAN_PY[ch];
    if (!py) continue;
    full += py;
    init += py[0];
  }
  return { full, init };
}

/** 散序子序列（fuzzy）：'hx' 命中 'helix'，'ez' 命中 'lazygit'。
 *  回命中紧凑度（起点 + 跨度），命不中回 null。 */
function subseq(needle, hay) {
  if (!needle) return null;
  let at = 0;
  let first = -1;
  for (const ch of needle) {
    const i = hay.indexOf(ch, at);
    if (i < 0) return null;
    if (first < 0) first = i;
    at = i + 1;
  }
  return { first, span: at - first };
}

/** 一条候选的分数（0 = 不命中）。判据从强到弱：全等 > 前缀 > 片段 > 散序。 */
function scoreRow(q, row) {
  const names = [row.en, row.key, row.label, row.abbr, ...(row.alias || [])]
    .map((s) => String(s || '').trim().toLowerCase())
    .filter(Boolean);
  const py = pinyinOf(row.label);
  let best = 0;
  for (const n of names) {
    if (n === q) best = Math.max(best, 100);
    else if (n.startsWith(q)) best = Math.max(best, 88 - n.length * 0.1);
    else if (n.includes(q)) best = Math.max(best, 70 - n.indexOf(q) * 0.2);
    else {
      const hit = subseq(q, n);
      if (hit) best = Math.max(best, 56 - hit.first - hit.span * 0.3);
    }
  }
  if (py.full) {
    if (py.full === q) best = Math.max(best, 99);
    else if (py.full.startsWith(q)) best = Math.max(best, 84);
    else if (py.full.includes(q)) best = Math.max(best, 66);
  }
  if (py.init && (py.init === q || py.init.startsWith(q))) best = Math.max(best, 82);
  return best > 0 ? best : 0;
}

/** 查询串 → 命中列表（按分数降序，同分按英文名）。q 为空回 null＝不过滤。 */
export function matchApps(query, apps) {
  const rows = Array.isArray(apps) ? apps : [];
  const q = String(query || '').trim().toLowerCase().replace(/\s+/g, '');
  if (!q) return rows.slice();
  const scored = [];
  for (const row of rows) {
    const s = scoreRow(q, row);
    if (s > 0) scored.push({ row, s });
  }
  scored.sort((a, b) => b.s - a.s || String(a.row.en || a.row.key).localeCompare(String(b.row.en || b.row.key)));
  return scored.map((x) => x.row);
}

/* ---- 预滚动（第六章核心公式，逐字照搬后改名） ---------------------------- */

export const PREROLL = { rampRatio: 0.25, maxSpeed: 11, logScale: 200 };

/** 距边缘越近越快：文档第六章③那条对数插值，一字未动。
 *  distance=指针到最近边缘的像素，rampDistance=加速区宽度（建议中间区宽的 25%）。 */
export function scrollSpeed(distance, rampDistance, maxSpeed, logScale = 200) {
  if (!rampDistance) return 0;
  const clamped = Math.min(Math.abs(distance), rampDistance);
  const ratio = clamped / rampDistance;
  const logFactor = Math.log(1 + ratio * logScale) / Math.log(1 + logScale);
  return maxSpeed * (1 - logFactor);
}

/** 文档第六章④：指针 X 落在哪一侧的加速区 → 带符号的每帧速度。
 *  正值＝列表向左滚（露出右侧隐藏项），负值＝向右滚，中间安全区＝0。 */
export function scrollVelocity(pointerX, areaWidth, opts = {}) {
  const { rampRatio, maxSpeed, logScale } = { ...PREROLL, ...opts };
  const ramp = Math.max(8, Math.min(areaWidth * rampRatio, areaWidth / 2 - 1));
  if (pointerX < ramp) return -scrollSpeed(pointerX, ramp, maxSpeed, logScale);
  if (pointerX > areaWidth - ramp) return scrollSpeed(areaWidth - pointerX, ramp, maxSpeed, logScale);
  return 0;
}

/* ---- 演出档位（第五章②：结果越少越值得炫） -------------------------------- */

export function motionTier(count) {
  if (count <= 3) return 'few';
  if (count <= 8) return 'some';
  return 'many';
}

/* ---- 挂载 ---------------------------------------------------------------- */

/**
 * @param {object} o
 * @param {HTMLElement} o.host        岛的中间区（规格第二章的展示区）
 * @param {()=>Array} o.getApps       可运行应用清单（desktop.js 从 APPS 派生）
 * @param {(row)=>void} o.onLaunch    选中一项 → 开它那一扇
 * @param {()=>void} o.onClose        退出后回调（岛据此收回中间区）
 * @param {string} o.exitAnim         'explode' | 'collapse'（文档第五章⑤）
 * @param {number} o.perfDurationScale 文档第九章⑤：0＝全关动效只验功能
 */
export function createLauncher({ host, getApps, onLaunch, onClose, exitAnim = 'explode', perfDurationScale = 1, motion = 'full' }) {
  if (!host) return null;

  /* 2026-11-28 用户口径「搜索的时候是不会有任何提示的，你直接打就好。然后这个字呢，
     也不会显示出来。它只会给你跳转对应的图标。图标下方没有任何字。就全凭你记住它，
     非常极简」：查询串那一格与「选中那枚换成名字」的替换文字整族撤下——中间区从头
     到尾只有图标。匹配仍吃 text（只是不再把它画上屏），aria-label 留着给读屏。 */
  const rail = h('div.island__rail', { attrs: { role: 'listbox', 'aria-label': '应用' } });
  const zone = h('div.island__zone', rail);
  const wrap = h('div.island__launch', { dataset: { mode: 'idle', tier: 'many', motion } }, zone);
  host.appendChild(wrap);
  wrap.style.setProperty('--mo', String(Math.max(0, Number(perfDurationScale) || 0)));
  wrap.dataset.exit = exitAnim === 'collapse' ? 'collapse' : 'explode';

  /* 静默态是 idle：条上什么都不铺。应用排（dock）是**叫出来才在**的——按那几把键或
     点左上角那枚岛标才弹出来，弹在日历那一行、比原来的面板小一档；打第一个字起它
     就在原地被筛成候选（2026-12-04 用户两轮口径：「展开所有的应用在日历的那一行，
     稍微小一点」＋「只有当按下按键的时候，或者点击左上角那个图标的时候，才会弹出来」）。 */
  let mode = 'idle';
  let text = '';
  let rows = [];
  let focusIdx = 0;
  let scrollX = 0;
  let over = 0;                 // 橡皮筋越界量（第六章⑥）
  let raf = 0;
  let pointer = null;           // {x,w}：指针在中间区内的坐标，离开即 null
  let lastInput = 0;            // 每秒 >5 次输入自动降级（第五章①）
  let buttons = [];

  function tierOf(n) { return motionTier(n); }

  function iconOf(row) {
    return icon(row.icon)
      || h('span.island__appabbr', {}, String(row.abbr || row.en || row.label || row.key).slice(0, 3));
  }

  function paint() {
    wrap.dataset.mode = mode;
    wrap.dataset.tier = tierOf(rows.length);
    host.dataset.mode = mode;                 // 岛据此知道中间区今天是不是被占用（CSS 让位）
    buttons = [];
    rail.replaceChildren();
    rail.style.transform = 'translate3d(0,0,0)';
    for (const [i, row] of rows.entries()) {
      const btn = h('button.island__app', {
        type: 'button',
        dataset: { key: String(row.key) },
        attrs: { role: 'option', tabindex: '-1', 'aria-label': row.label || row.en || row.key },
      }, iconOf(row));
      btn.style.setProperty('--i', String(Math.min(i, 12)));   // 错峰入场，超 12 位不再累加
      btn.addEventListener('click', () => choose(i));
      btn.addEventListener('pointerenter', () => { setFocus(i, false); });
      rail.appendChild(btn);
      buttons.push(btn);
    }
    rail.dataset.count = String(rows.length);
    if (!rows.length && mode === 'dock' && text) rail.appendChild(h('span.island__none', {}, '没有匹配'));
    sweep();
    setFocus(Math.min(focusIdx, rows.length - 1), false);
    clampScroll();
    applyScroll();
  }

  /* 扫描线（第五章③方案 3）：≥4 个结果才铺，重画即撤旧的——「演出不排队、不累积」
     就是靠这一句兑现的（第五章①：新输入到达立即抢占中断）。 */
  function sweep() {
    const stale = zone.querySelector('.island__sweep');
    if (stale) stale.remove();
    if (motion !== 'full' || !perfDurationScale || rows.length < 4) return;
    const bar = h('i.island__sweep', { attrs: { 'aria-hidden': 'true' } });
    bar.style.setProperty('--sweep-w', `${Math.max(60, zone.clientWidth)}px`);
    bar.addEventListener('animationend', () => bar.remove());
    zone.appendChild(bar);
  }

  function refresh() {
    /* 刚弹出来那一下不带焦点（等悬停/方向键点人）；一旦打了字，第 0 项就是最佳命中，
       直接选中它——Enter 才有的放矢。 */
    focusIdx = mode === 'dock' && text ? 0 : -1;
    scrollX = 0;
    over = 0;
    const all = getApps() || [];
    rows = mode !== 'dock' ? [] : text ? matchApps(text, all) : all.slice();
    paint();
  }

  function setFocus(next, scroll = true) {
    /* -1＝还没有焦点：全览刚铺开时谁都不该被选中（那圈描边是悬停/方向键点人的凭据，
       默认给第一项描边＝骗用户说 Enter 会开它）。岛上的文字整族撤了，描边是唯一的指向。 */
    const max = buttons.length - 1;
    focusIdx = max < 0 ? -1 : Math.max(-1, Math.min(max, next));
    for (const [i, b] of buttons.entries()) b.dataset.focus = i === focusIdx ? 'true' : 'false';
    if (scroll && focusIdx >= 0 && buttons[focusIdx]) reveal(buttons[focusIdx]);
  }

  /** ←/→/Tab：在首尾之间绕着走；还没有焦点时一律先进第 0 项。 */
  function moveFocus(delta) {
    if (!buttons.length) return;
    setFocus(focusIdx < 0 ? 0 : (focusIdx + delta + buttons.length) % buttons.length);
  }

  /** 把 focus 那枚滚进可视范围（键盘与鼠标共用这一条） */
  function reveal(el) {
    const w = zone.clientWidth;
    const left = el.offsetLeft;
    const right = left + el.offsetWidth;
    if (left < scrollX) scrollX = Math.max(0, left - 8);
    else if (right > scrollX + w) scrollX = right - w + 8;
    clampScroll();
    applyScroll(true);
  }

  function maxScroll() { return Math.max(0, rail.scrollWidth - zone.clientWidth); }
  function clampScroll() { scrollX = Math.max(0, Math.min(scrollX, maxScroll())); }

  function applySmooth(on) {
    rail.classList.toggle('island__rail--snap', on !== false);
  }

  function applyScroll(smooth = false) {
    rail.style.transform = `translate3d(${-(scrollX + over)}px,0,0)`;
    applySmooth(smooth);
  }

  /* ---- 预滚动循环：指针停在哪一侧就一路滚，离开即停在原地（第六章⑥） ---- */
  function tick() {
    raf = 0;
    if (mode === 'idle') return;
    const mx = maxScroll();
    if (pointer) {
      const v = scrollVelocity(pointer.x, pointer.w);
      const room = v > 0 ? mx - scrollX : -scrollX;
      if (v > 0 && room < 0) over = Math.min(over - v * 0.35, 14) * 0.92;          // 右端橡皮筋
      else if (v < 0 && room > 0) over = Math.max(over - v * 0.35, -14) * 0.92;    // 左端橡皮筋
      else { over *= 0.6; scrollX += v; clampScroll(); }
    } else if (Math.abs(over) > 0.4) {
      over *= 0.55;                                    // 松手只收越界量，不回弹到起点
    } else if (over) {
      over = 0;
    }
    applyScroll();
    if (pointer || Math.abs(over) > 0.4) raf = requestAnimationFrame(tick);
  }
  function arm() { if (!raf) raf = requestAnimationFrame(tick); }

  function onZoneMove(ev) {
    if (mode === 'idle') return;
    const r = zone.getBoundingClientRect();
    pointer = { x: ev.clientX - r.left, w: r.width };
    arm();
  }
  function onZoneLeave() { pointer = null; }
  zone.addEventListener('pointermove', onZoneMove);
  zone.addEventListener('pointerleave', onZoneLeave);

  /* 真机是触屏（用户 2026-11-27 红线：屏上判据必须与真机一致）。文档第八章只写了
     Esc 退出，掌机没键盘时那条走不通，所以补一条桌面既有先例（#42「点空白即退出」）：
     岛外任何一次按下都收摊。capture 阶段先于应用窗的点击处理，但不 stopPropagation——
     让那一下继续落到它原本要去的地方，只是顺手把岛关掉。 */
  function onPointerDown(ev) {
    if (mode !== 'dock') return;
    /* 岛标（全览的鼠标通道，2026-11-29 用户「这个按键肯定是被吃掉了」）算面板自己的
       开关件，不在这里收摊：否则 pointerdown 先把面板关掉、紧跟着的 click 又把它打开，
       第二下永远关不掉。 */
    if (ev.target.closest && ev.target.closest('.island__launch, .island__brand')) return;
    close();
  }
  document.addEventListener('pointerdown', onPointerDown, true);

  /* ---- 开合 ----
     静默态（idle）条上什么都不铺；dock 态就是躺在日历那一行的应用排。Esc、点岛外、
     或启动完，一律收回 idle——不是退回「常驻的一排」（2026-12-04 用户改判）。 */
  function enter() {
    mode = 'dock';
    text = '';
    pointer = null;
    refresh();
    wrap.dataset.open = 'true';
  }
  function close() {
    if (mode === 'idle') return;
    mode = 'idle';
    text = '';
    pointer = null;
    refresh();
    wrap.dataset.open = 'false';
    if (onClose) onClose();
  }
  function toggle() {
    if (mode === 'dock') close();
    else enter();
  }

  function choose(i) {
    const row = buttons[i] ? rows[i] : null;
    if (!row) { close(); return; }
    /* 退场演出（第五章⑤）：被选那颗放大后炸散/收缩，其余向两侧散开。
       动效关档时这一步直接进启动，不让人多等。 */
    const quiet = motion === 'off' || perfDurationScale === 0;
    if (!quiet && buttons[i]) {
      buttons[i].dataset.blast = 'true';
      for (const [k, b] of buttons.entries()) if (k !== i) b.dataset.scatter = 'true';
    }
    const done = () => { close(); if (onLaunch) onLaunch(row); };
    if (quiet) done();
    else setTimeout(done, 190);
  }

  /* ---- 键盘：岛自己吞字（文档第三章「激活后直接打字、没有光标」） -------- */
  function onKey(ev) {
    /* 只有弹出态吞字：静默时条上没东西，键盘必须原样交给焦点窗。 */
    if (mode !== 'dock') return;
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); return; }
    if (ev.key === 'Enter') { ev.preventDefault(); ev.stopPropagation(); if (focusIdx >= 0) choose(focusIdx); return; }
    if (ev.key === 'ArrowRight') { ev.preventDefault(); ev.stopPropagation(); moveFocus(1); return; }
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); ev.stopPropagation(); moveFocus(-1); return; }
    /* 裸 Tab 换下一枚、Shift+Tab 换上一枚；带 Ctrl 的 Tab 必须原样交回壳层——那一把是
       「弹出/收回应用排」的开关（desktop.js），在这里吃掉它就再也按不回去。 */
    if (ev.key === 'Tab' && !ev.ctrlKey && !ev.altKey && !ev.metaKey) { ev.preventDefault(); ev.stopPropagation(); moveFocus(ev.shiftKey ? -1 : 1); return; }
    if (ev.key === 'Backspace') {
      ev.preventDefault(); ev.stopPropagation();
      text = text.slice(0, -1);
      input();
      return;
    }
    if (ev.ctrlKey || ev.altKey || ev.metaKey) return;      // 组合键交回壳层
    if (ev.key.length !== 1 || ev.isComposing) return;       // 只吃可打印字符
    ev.preventDefault();
    ev.stopPropagation();
    text = (text + ev.key).slice(0, 32);
    input();
  }
  function input() {
    const now = Date.now();
    const fast = now - lastInput < 200;         // 文档第五章①：每秒 5 次以上降级
    lastInput = now;
    wrap.dataset.fast = fast ? 'true' : 'false';
    focusIdx = 0;
    scrollX = 0;
    over = 0;
    rows = matchApps(text, getApps() || []);
    paint();
  }
  window.addEventListener('keydown', onKey, true);
  /* 挂载即铺一次：静默态（idle）就是空的一条，等那几把键或岛标把它叫出来。 */
  refresh();

  return {
    get mode() { return mode; },
    /** 弹出/收回日历那一行的应用排（壳层那几把键与岛标共用这一个口子）。 */
    toggleDock: toggle,
    close,
    /** 应用清单变了（#70 装完新程序）→ 重算一次。 */
    refresh,
    destroy() {
      window.removeEventListener('keydown', onKey, true);
      document.removeEventListener('pointerdown', onPointerDown, true);
      if (raf) cancelAnimationFrame(raf);
      wrap.remove();
    },
  };
}
