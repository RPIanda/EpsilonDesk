/* ============================================================================
   edesk v2 · island.js — 胶囊岛组件（设计文档 §2，F2）。

   形态：收起 = 36px 胶囊（Wi-Fi 槽 · 供电槽 · 分隔线 · 电源钮），
   展开 = 320px 圆角矩形（电源三项 / 热点开关 / 已保存网络 / 供电脚注）。
   登录页与主 shell 共用同一个岛实例：#island-root 常挂，本模块只建一次
   DOM，视图切换不重建（避免焦点与数据订阅丢失）。

   与真实后端对齐的三处裁决（记录进 Known Gaps）：
   1. 后端没有 Wi-Fi 射频开关端点 → 展开态的「◉ Wi-Fi [开关]」落地为
      热点 AP 开关（POST /wifi/hotspot），网络管理走 profiles 二级列表；
   2. 蓝牙（批卅Δ 2026-10-04 用户拍板下线：「把蓝牙功能下线 一点用都没有」）：
      岛蓝牙槽与「设置 · 蓝牙」分区整体撤除，bluetooth.js 退役；后端
      /bluetooth 端点暂留作诊断，不再是用户功能；
   3. 电源三项是 DE 登录屏菜单（方案 B）：无需登录、无需二次密码即可
      关机/重启，与原生 greeter 一致；防误触只留一个「是/否」确认，
      取消绝不发请求（验收 F4）。跨站关机由后端 Origin 校验挡（§12.2 改）。
      批卅С（2026-10-04 用户拍板）：「休眠」不再打后端（VM 无休眠态，
      501 兜底原样留）——前端自进屏保：简约桌面盖满全屏、中央一只浣熊、
      任意输入唤醒；重启的中继拆-起重排班在 ops_linux._power_wsl。

   数据来源：conn.js 的 wifi-link / wifi-guard / metrics 推送 + 展开时
   REST 补拉；能力信号 = /wifi/status.managed 与 hello.admin。

   桌面 P3（2026-09-25 docx S Bar 裁决 + 用户多轮批注定稿）：进桌面后同一个
   岛切到 **sbar 形态** —— 居中悬浮玻璃胶囊，收束态常驻显示（等宽时钟 +
   Wi-Fi/供电槽 + ≤4 任务徽标 + 电源钮）。展开**不再是挂面板**，而是**胶囊
   原地横向拉伸**，且以**悬停**为主驱动（用户批注"太生硬，放上去就迅速拉长，
   不用点"）：鼠标进胶囊 → 立即长出等宽日期；进 ⏻ → 电源段单独向右拉长
   （圆角胶囊列表横排 关机/重启/休眠）；离开岛 400ms 宽限后全收。点按仍是
   触屏/键盘的备胎通道；供电不单独占块：电池槽的充电符号 + 百分比即是充电
   态。登录页/开屏仍是右上角暗色面板形态（那里 hover 不展开，防误触）。
   零持久记忆（展开状态不进 storage）。
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import * as conn from './conn.js';
import { askConfirm } from './confirm.js';
import { h, byId, stepped, formatBytes, formatUptime } from './dom.js';
import { icon } from './icons.js';
import { currentState } from './runtime.js';
import { RuntimeState } from './liveness.js';
import * as nf from './nerd-bar.js';
import { createBatteryPanel } from './battery-panel.js';

const POWER_LABELS = {
  shutdown: '关机',
  reboot: '重启',
  suspend: '休眠',
};

// lucide 图标族：图标名 → 按信号/电量选片；缺片时回退文本（null 安全）。
const WIFI_ICONS = ['wifi-off', 'wifi-zero', 'wifi-low', 'wifi', 'wifi', 'wifi-high'];

/* 音乐胶囊合同（规格 §1.5，值照原型实测口径搬，不顺手调优） */
const MEDIA_NAME_MAX = 8;    // 展开态曲名截断 ≤8 字（控制卡里走滚动，不截）
const MEDIA_HOLD_MS = 500;   // 长按出控制卡
const MEDIA_PAD_MS = 8000;   // 控制卡基准停留（批卅З②：旧 3.5s 被批「太短不方便操作」）

const mmss = (sec) => {
  const v = Math.max(0, Math.round(Number(sec) || 0));
  return `${Math.floor(v / 60)}:${String(v % 60).padStart(2, '0')}`;
};

export function createIsland() {
  const root = byId('island-root');
  if (!root) return null;

  // 图标 + 文本兜底（生成器外的名字一律回退，永远画得出来）
  const glyph = (name, fallback) => icon(name) || h('span.island__glyph', {}, fallback);

  /* ---- DOM 骨架 ---- */
  // 中间那颗钟 2026-11-27 用户点名撤掉（顶部状态栏规格第二章：中间区是搜索结果展示位，
  // 不该被常驻时间占着）。日期仍只在 sbar 拉伸态长出。
  const pillDate = h('span.island__date');   // sbar 拉伸态才显（9月25日 周五），CSS 管显隐
  const wifiSlot = h('span.island__slot', { dataset: { state: 'off', slot: 'wifi' }, title: 'Wi-Fi' });
  const batterySlot = h('span.island__slot[hidden]', {
    dataset: { slot: 'battery' },
    attrs: {
      role: 'button', tabindex: '0', 'aria-label': '电池', title: '供电',
      'aria-haspopup': 'dialog', 'aria-controls': 'batteryPanel', 'aria-expanded': 'false',
    },
  });
  /* 中间区（规格第二章）：Idle 态留白，激活搜索/全览时由 island-launch.js 铺图标。
     它必须是胶囊里唯一吃 flex 的一段，两侧组件才在任何状态下都不挪窝。 */
  const centerBox = h('div.island__center', { dataset: { mode: 'idle' } });
  const pillTasks = h('span.island__tasks[hidden]', { title: '运行中' });

  /* 音乐胶囊（Media App 单向推送，规格 §1.5）：可点容器必须是 div[role=button]——
     button 嵌 button 会被 HTML 解析器自动闭合，内层钮逃逸成兄弟件（§1.5 反面教训）。 */
  const mediaMark = h('span.island__media-mark', { attrs: { 'aria-hidden': 'true' } }, glyph('music', '♪'));
  const mediaName = h('span.island__media-name');
  const mediaLvFill = h('i');
  const mediaLv = h('span.island__media-lv', { attrs: { 'aria-hidden': 'true' } }, mediaLvFill);
  const playBtn = (label) => h('button.island__media-btn', {
    type: 'button', dataset: { act: 'toggle' }, attrs: { 'aria-label': label },
  }, glyph('play', '▶'));
  const mediaToggle = playBtn('播放');
  const padToggle = playBtn('播放');
  const mediaPrev = h('button.island__media-btn', {
    type: 'button', dataset: { act: 'prev' }, attrs: { 'aria-label': '上一首' },
  }, glyph('skip-back', '⏮'));
  const mediaNext = h('button.island__media-btn', {
    type: 'button', dataset: { act: 'next' }, attrs: { 'aria-label': '下一首' },
  }, glyph('skip-forward', '⏭'));
  const mediaFill = h('i.island__media-fill');
  const mediaTrack = h('div.island__media-track', {
    attrs: { role: 'slider', tabindex: '0', 'aria-label': '播放进度',
      'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': '0' },
  }, mediaFill);
  const mediaPos = h('span.island__media-tm', {}, '0:00');
  const mediaDur = h('span.island__media-tm', {}, '…');
  const mediaRollT = h('span.island__media-roll-t', h('b'), h('b', { attrs: { 'aria-hidden': 'true' } }));
  const mediaRoll = h('span.island__media-roll', mediaRollT);
  const padBox = h('div.island__media-pad',
    h('div.island__media-bar', mediaPos, mediaTrack, mediaDur),
    h('div.island__media-below', mediaRoll, h('div.island__media-btns', mediaPrev, padToggle, mediaNext)));
  const mediaSlot = h('div.island__media[hidden]', {
    dataset: { state: 'mini', pad: 'false' },
    attrs: { role: 'button', tabindex: '0', 'aria-expanded': 'false', 'aria-label': '音乐胶囊' },
  }, mediaMark, mediaName, mediaLv, mediaToggle, padBox);

  const powerBtn = h('button.island__power-btn', {
    type: 'button',
    'aria-expanded': 'false',
    'aria-label': '电源与网络',
    dataset: { tip: '展开电源菜单' },
  }, glyph('power', '⏻'));
  /* 鸟瞰钮（2026-11-15 派发件「入口一级直达：岛上一个按钮」）：缺省不上岗——
     岛同时活在登录页与开屏，那里没有桌面壳可鸟瞰；desktop.js 注入回调后
     才摘掉 hidden。模式旗子由 overview.js 钉在 html[data-ov] 上，本钮不存状态。 */
  const ovBtn = h('button.island__ov-btn', {
    type: 'button',
    dataset: { act: 'overview', tip: '鸟瞰所有窗口' },
    /* 屏上/读屏都不再写 Ctrl+O：那把键 2026-12-11 随桌面快捷键一并删了，
       这颗 ▦ 是鸟瞰唯一的入口（写一个按不出来的键名就是骗人）。 */
    attrs: { 'aria-label': '鸟瞰所有窗口', title: '鸟瞰所有窗口', hidden: true },
  }, glyph('layout-dashboard', '▦'));
  const powerWrap = h('div.island__powerwrap');   // sbar：电源段容器，actionsBox 会搬进来

  /* ---- 顶栏那一窄条专用的三段（2026-11-28 用户口径重排）---------------------
     左＝本项目标、中＝时钟（点一下下拉成日历）、右＝网口 / 系统资源 / 电池。
     左标原先是 pixicons 的 16 格 mini 族（isl-mark-bolt），2026-12-05 换成用户
     给的 epsilon.svg（见下一段）；右侧三槽走 Nerd Font 线性字形（网口/显示器/
     电池，见 nerd-bar.js），lucide 那套平滑 SVG 在 20px 条上是「有平滑的」，
     用户两轮点名否掉，这里一枚都不留。sbar 胶囊态这三段整族不显，两侧老组件不动。 */
  /* 岛标是一枚按钮，不只是本项目标（2026-11-29 用户「这个按键肯定是被吃掉了」）：
     Win 族键在 Windows 上被 OS 吞掉，屏上写的判据就得有一条点得出的等价路——
     点这枚＝弹出那一排应用（Super+Space 等六把弹应用排键 2026-12-11 全删，
     岛标从此是唯一入口）。动作由 desktop.js 注入，岛自己不认识启动器。
     2026-12-05 用户口径（语音转写有歧义，返工两次后定）：把这枚闪电换成
     他给的 assets/epsilon.svg，上条按**等比**——高 16（走条上唯一口径
     --bar-ico），宽交给图自己的比例（约 21）。按钮身份、aria-label、动作
     （launcher.toggleDock，由 desktop.js 注入）全不变；换的是脸，不是接线。 */
  const brandSlot = h('button.island__brand', {
    type: 'button',
    attrs: { 'aria-label': '应用排：点开列出所有应用', title: 'eDesk · 点开/收起应用' },
  }, h('img.island__logo', {
    src: './assets/epsilon.svg', alt: '', height: 16, draggable: false,
  }));
  const clockBtn = h('button.island__clock', {
    type: 'button', attrs: { 'aria-label': '时钟：点开日历', title: '点开日历' },
  });
  centerBox.appendChild(clockBtn);   // 钟挂中间区正中，全览菜单（island-launch.js）也挂这层、往下长
  /* 「系统资源」不是文件管理器（2026-11-28 用户更正）：吃 metrics 帧的 cpu/memory 真值，
     点开出资源下拉卡片。没有 metrics 帧时槽上不出数字——屏上不写没有来源的读数。
     2026-11-29 用户嫌卡片「鸡肋、没有高级感」，定的是：走势曲线画在**下拉面板里**
     （槽上只留图标＋百分比，不画）。面板底部那颗「打开资源仪表」按钮 2026-12-04 已按
     用户口令删净，所以这一族不再拉起任何外部程序；要看完整监视器就用应用排里的
     Btop 那一枚（2026-12-05 晚由 wtfutil 换成 btop，见 desktop.js 登记面）。
     2026-12-20 用户报「系统资源管理器右上角的那个打不开来」：01bb8b5 误把本槽的点击与
     下拉面板删成静态字形，这里恢复；图标保留 01bb8b5 的显示器 NF_MONITOR。 */
  const SPARK_W = 200, SPARK_H = 22;   // 面板行宽里的走势幅面（60 帧铺满 200px，约 3.4px 一帧）
  const sparkOf = (n) => {
    const box = h('span.island__res-spark', { attrs: { 'aria-hidden': 'true' } });
    box.innerHTML = `<svg width="${n}" height="${SPARK_H}" viewBox="0 0 ${n} ${SPARK_H}" preserveAspectRatio="none"><polyline fill="none" points=""/></svg>`;
    return [box, box.querySelector('polyline')];
  };
  const sysmonSlot = h('button.island__slot', {
    type: 'button', dataset: { slot: 'sysmon' },
    attrs: { 'aria-label': '系统资源', title: '系统资源' },
  }, h('span.island__nf', { attrs: { 'aria-hidden': 'true' } }, nf.NF_MONITOR));
  const resBox = h('div.island__res[hidden]', { role: 'dialog', 'aria-label': '系统资源' });
  const barRight = h('span.island__right', {}, sysmonSlot);
  const calBox = h('div.island__cal[hidden]', { role: 'dialog', 'aria-label': '日历' });
  const netBox = h('div.island__net[hidden]', { role: 'dialog', 'aria-label': '网络' });
  const batteryPanel = createBatteryPanel();

  const pill = h('div.island__pill', {},
    brandSlot, wifiSlot, batterySlot, centerBox, barRight, pillDate, pillTasks, mediaSlot,
    h('i.island__divider'), ovBtn, powerBtn, powerWrap);

  const headTime = h('span.island__head-time');
  const panelHead = h('div.island__head[hidden]', {}, headTime);

  const tasksList = h('ul.island__tasklist');
  const tasksHeading = h('h3.island__section-title', {}, '运行中');
  const tasksSection = h('div.island__tasksec[hidden]', {}, tasksHeading, tasksList);

  const apBanner = h('p.island__ap-banner[hidden]', { role: 'status' });

  const actionsBox = h('div.island__powerlist');   // 电源三项：登录态在面板、sbar 态搬进胶囊（用户批注：圆角列表、左对齐、小一档）
  /* 顶栏形态不留电源（2026-11-29 用户「电源选项，我们不要了」，接 11-28「也要给我
     擦掉，太丑了」）：曾一度把三项塞进「系统资源」下拉底部当等价通道，现在连那条也
     撤了。关机/重启/休眠的真链路还在，只是不在桌面上——登录屏（方案 B）与 sbar 胶囊
     态的 ⏻；顶栏形态下桌面上不再有任何电源入口，这是用户两轮点名的审美裁决。 */
  const hotspotRow = h('div.island__row[hidden]');
  const netlist = h('ul.island__netlist');
  const netSection = h('div[hidden]', {}, h('h3.island__section-title', {}, '已保存网络'), netlist);
  const foot = h('p.island__power-foot[hidden]', {}, '供电：—');

  // 面板只服务登录/开屏形态；桌面 sbar 不再挂面板（原地横向拉伸，2026-09-25
  // 用户三轮批注定稿）。powerSection 仍是 actionsBox 在非 sbar 态的家。
  const powerSection = h('div.island__powersec', {},
    h('h3.island__section-title', {}, glyph('power', '⏻'), ' 电源'), actionsBox);
  const netWrap = h('div.island__netsec', {}, hotspotRow, netSection);
  // 分隔线跟着内容走：登录页没有网络区/没收到 metrics 时不留孤线与「供电：—」
  const ruleNet = h('hr.island__rule[hidden]');
  const ruleFoot = h('hr.island__rule[hidden]');
  function syncNetRule() {
    ruleNet.hidden = netSection.hidden && hotspotRow.hidden;
  }
  function revealFoot() {
    foot.hidden = false;
    ruleFoot.hidden = false;
  }

  const panel = h('div.island__panel', { role: 'dialog', 'aria-label': '顶部状态栏菜单' },
    panelHead,
    apBanner,
    tasksSection,
    powerSection,
    ruleNet,
    netWrap,
    ruleFoot,
    foot,
  );

  const lockoutBar = h('div.island__lockout[hidden]', { role: 'status' },
    h('span'), h('div.island__lockout-bar', {}, h('i')));

  const island = h('div.island', { dataset: { open: 'false', media: 'off' } },
    pill, calBox, resBox, netBox, batteryPanel.element, panel, lockoutBar);
  root.replaceChildren(island);

  /* ---- 状态 ---- */
  let link = null;          // WirelessLink | null
  let guard = null;         // GuardState | null
  let battery = null;       // BatteryStat | null（metrics.battery）
  let hasMetrics = false;   // 收到过任一 metrics（决定供电槽是否可判）
  let managed = false;      // /wifi/status.managed：Wi-Fi 写能力
  let hotspotOn = false;
  let session = false;      // 已登录（写操作可能成功）
  let admin = false;        // hello.admin
  let open = false;
  let goodbyeDone = false;
  let sbarOn = false;         // 桌面 S Bar 形态（desktop.js 开关）
  let barOn = false;          // 顶栏形态（2026-11-27 顶部状态栏规格第二章）：S Bar 的子档，
                              // 胶囊的「悬停即横向拉伸」在这里作废——全幅没有可拉伸的余量
  let barExtra = null;        // 可选扩展槽（main.js 挂电台音频开关），永远排在右簇末尾
  let tasks = [];             // [{id, abbr, title, state}]，desktop.js 喂入
  let tasksActivate = null;   // 行点击 → wm.focus/还原（不持久，随桌面生灭）
  let sectionOpener = null;   // 四合一连锁：WiFi 槽点击 → 设置的网络分区（desktop.js 注入）
  let overviewOpener = null;  // 鸟瞰一级直达：岛上那颗钮点击 → 开关鸟瞰（desktop.js 注入）
  let brandAction = null;     // 岛标点击 → 全览（desktop.js 注入；没注入时岛标只是本项目标，不吞点击）
  let powerMenuOpener = null; // ⏻ 改开壳层 W-8 .menu（desktop.js 注入；登录页/开屏没注入＝仍开岛自带面板）
  let metrics = null;         // 最近一帧 metrics（顶栏「系统资源」槽与下拉卡片的唯一真值源）
  /* 走势曲线的样本池：metrics 帧 1Hz 推一帧，攒最近 60 帧＝一分钟窗口。两条序列各自
     攒，缺哪条就不画哪条（屏上不画没有来源的曲线）。 */
  const TREND_N = 60;
  const trend = { cpu: [], memory: [] };
  let resOpen = false;        // 顶栏资源下拉是否开着
  let calOpen = false;        // 顶栏时钟点开的日历下拉
  let netOpen = false;        // 顶栏网络槽点开的网口面板
  let battOpen = false;       // 顶栏电池槽点开的电池面板
  let netStatus = null;       // /net/status.status 最近一份真值（null＝未知/能力缺失）
  let netFresh = false;       // 面板打开后收到过带计数器的样本
  let netThroughput = null;   // Omarchy throughputState 状态
  let netPing = null;         // Omarchy pingLatencyState 状态
  let netPhraseIdx = 0;
  let netPollTimer = null;
  let netPhraseTimer = null;
  let netPollGen = 0;
  let barClockTimer = null;   // 顶栏钟点每分钟自己刷一次（sbar 态靠形态切换刷，顶栏常驻没人刷）
  let autoTimer = null;       // sbar 展开态 10s 无操作自动收起（触屏/键盘通道；悬停期挂起）
  let leaveTimer = null;      // sbar 指针离岛 400ms 宽限后全收
  let hovering = false;       // 指针在岛上：暂停 10s 超时，离岛才收
  let powerOpen = false;      // sbar 电源段独立拉伸态（⏻ 悬停/点击，与胶囊拉伸互不牵连）
  /* 音乐胶囊（规格 §1.5）：np 是 Media 推来的镜像，真源永远在 media.js，岛不反向持有播放态 */
  let np = null;              // {title, artist, playing, pos, dur, level|null} | null
  let transportCb = null;     // media.js 注册的播控回调 (action, arg) => void
  let pillState = 'mini';     // mini ↔ expanded（单击互切）
  let padOpen = false;        // control 层：正交于 mini/expanded 的一层（§1.5）
  let padClock = null;        // 控制卡 8s 基准停留（卡内交互期间停表）
  let holdClock = null;       // 长按 500ms 出卡
  let longFired = false;      // 长按已触发 → 抬起那次不再算单击

  /* ---- S Bar：时钟与任务（docx §S Bar 双态） ---------------------------- */

  const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];

  function clockParts() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
    const date = `${d.getMonth() + 1}月${d.getDate()}日 周${WEEKDAYS[d.getDay()]}`;
    return { hm, date, full: `${date} ${hm}` };
  }

  /* 常态胶囊的钟点已撤（2026-11-15 装上、2026-11-27 用户点名撤掉，让位给搜索结果展示
     区）。这里只剩 sbar 拉伸态的日期与全称，两处都在形态切换时显式调用，不必轮询。 */
  function renderClock() {
    const c = clockParts();
    if (sbarOn) headTime.textContent = c.full;
    /* HH:MM 拆成一格一字符：BOXING（2026-11-28 用户选定，只喂时钟与日历）没有 tnum
       特性、数字又是比例宽度（'1' 0.201em 对 '5' 0.403em，实测同字号下 22:45 比
       11:11 宽 65%），整串文本节点会让分钟一换档就左右呼吸。定宽之后宽度恒定。 */
    if (barOn) clockBtn.replaceChildren(
      ...c.hm.split('').map((ch) => h(ch === ':' ? 'span.island__clock-c' : 'span.island__clock-d', {}, ch)));
    pillDate.textContent = (sbarOn && open) ? c.date : '';
  }

  /* 日历（2026-11-28 用户口径「时钟点下下拉，成为一个日历」）：整月网格，周日打头，
     与上面「周X」那套星期文案同一口径；今天描一圈，别的不猜（无节假日数据源）。 */
  function renderCalendar() {
    const d = new Date();
    const y = d.getFullYear(), m = d.getMonth();
    const lead = new Date(y, m, 1).getDay();
    const days = new Date(y, m + 1, 0).getDate();
    calBox.replaceChildren(
      h('h3.island__cal-title', {}, `${y} 年 ${m + 1} 月`),
      h('div.island__cal-grid', { dataset: { head: 'true' } },
        WEEKDAYS.map((w) => h('span.island__cal-wd', {}, w))),
      h('div.island__cal-grid', {},
        ...Array.from({ length: lead }, () => h('span.island__cal-cell[aria-hidden="true"]')),
        ...Array.from({ length: days }, (_, i) => h('span.island__cal-cell', {
          dataset: { today: i + 1 === d.getDate() ? 'true' : 'false' },
        }, String(i + 1)))),
    );
  }

  function setCal(on) {
    calOpen = Boolean(on);
    if (calOpen) { renderCalendar(); setRes(false); setNet(false); setBatt(false); }   // 下拉不同时开（点一个即换）
    calBox.hidden = !calOpen;
    clockBtn.dataset.open = calOpen ? 'true' : 'false';
  }

  function renderTasks() {
    pillTasks.hidden = !(sbarOn && tasks.length);
    tasksSection.hidden = !sbarOn;
    pillTasks.replaceChildren();
    tasksList.replaceChildren();
    if (!sbarOn) return;
    for (const t of tasks.slice(0, 4)) {
      const mark = h('span.island__taskmark', { dataset: { state: t.state } });
      const ico = t.icon ? icon(t.icon) : null;
      if (ico) mark.appendChild(ico);
      else mark.appendChild(document.createTextNode(t.abbr));
      pillTasks.appendChild(mark);
    }
    if (tasks.length > 4) {
      pillTasks.appendChild(h('span.island__taskmore', {}, `+${tasks.length - 4}`));
    }
    pillTasks.title = tasks.length ? `运行中 ${tasks.length}` : '运行中';
    tasksHeading.textContent = `运行中 · ${tasks.length}`;
    if (!tasks.length) {
      tasksList.appendChild(h('li.island__taskempty', {}, '（没有打开的窗口）'));
      return;
    }
    for (const t of tasks) {
      const row = h('button.island__taskrow', { type: 'button', dataset: { state: t.state } },
        h('span.island__taskglyph', {}, t.icon ? (icon(t.icon) || t.abbr) : t.abbr),
        h('span.island__taskname', { title: t.title }, t.title),
        h('span.island__taskstate', {}, t.state === 'active' ? '▶' : t.state === 'min' ? '·' : '●'));
      row.addEventListener('click', () => {
        if (tasksActivate) tasksActivate(t.id);
        setOpen(false);
      });
      tasksList.appendChild(row);
    }
  }

  function setSbarMode(on) {
    on = Boolean(on);
    if (on === sbarOn) return;
    sbarOn = on;
    island.classList.toggle('island--sbar', on);
    if (on) {
      powerWrap.appendChild(actionsBox);        // 电源三项从面板搬进胶囊（原地拉伸）
      renderClock();                            // 日期文案随形态长出
    } else {
      setPower(false);
      powerSection.appendChild(actionsBox);     // 登录形态面板里还要用它
      clearTimeout(leaveTimer); leaveTimer = null;
      hovering = false;
      if (open) setOpen(false);
      if (barOn) setBarMode(false);             // 顶栏是 sbar 的子档，母档退了子档必退（顺带把网络/供电搬回左侧）
      centerBox.dataset.mode = 'idle';
      tasks = []; tasksActivate = null;
      renderClock();                            // 日期收回，钟点照旧
    }
    renderTasks();
    syncMedia();   // 音乐槽只活在 sbar：登录形态没有曲目可镜像
    renderWifi();   // tapHint 随 sbar 形态进出更新（WiFi 槽点击只在 sbar 有效）
  }

  /* ---- 顶栏形态（2026-11-27 顶部状态栏规格第二章）------------------------------
     常态是一条贯穿屏幕顶部、贴边、20~24px 的极窄长条：纯黑、与终端融合、无额外
     边框；左系统状态、中间展示区（Idle 留白，搜索/全览时铺图标）、右其他组件，
     两侧在任何状态下都不挪窝。它是 S Bar 的子档：任务位、音乐槽、Wi-Fi 镜像
     仍走同一条真值通道，只有「悬停即横向拉伸」那一套作废——全幅没有可拉伸的余量。 */
  function setBarMode(on) {
    on = Boolean(on);
    if (on === barOn) return;
    if (on) {
      setSbarMode(true);
      barOn = true;
      island.classList.add('island--bar');
      if (open) setOpen(false);
      /* 网络/供电从左侧迁到右侧（用户口径：左边只留本项目标，右边一簇按
         网口 → 音量 → 系统资源 → 电池 排列）。sbar 胶囊态退出时再搬回原位。 */
      arrangeBarRight();
      clockBtn.textContent = clockParts().hm;
      clearInterval(barClockTimer);
      barClockTimer = setInterval(renderClock, 20000);
    } else {
      barOn = false;
      island.classList.remove('island--bar');
      centerBox.dataset.mode = 'idle';
      clearInterval(barClockTimer); barClockTimer = null;
      setCal(false);
      setRes(false);
      setNet(false);
      setBatt(false);
      powerWrap.appendChild(actionsBox);
      pill.insertBefore(wifiSlot, centerBox);
      pill.insertBefore(batterySlot, centerBox);
    }
    /* 条上＝16 格像素件，胶囊态＝原来那套 lucide：同一槽位两种画法，切换时重刷一遍，
       不然留着上一形态的图标（用户两轮点名「不要用那个图标了，要像素的」）。 */
    renderWifi();
    renderBattery();
    renderSysmon();
  }

  /** 顶栏右簇顺序：网口 → 音量（扩展槽）→ 系统资源 → 电池。 */
  function arrangeBarRight() {
    const slots = [wifiSlot];
    if (barExtra) slots.push(barExtra);
    slots.push(sysmonSlot, batterySlot);
    barRight.replaceChildren(...slots);
  }

  /** 顶栏右侧扩展槽：不参与网络/供电搬迁，挂在网口与系统资源之间（音量槽位）。 */
  function setBarExtra(node) {
    const next = node || null;
    if (next === barExtra) return;
    if (barExtra && barExtra.parentNode) barExtra.parentNode.removeChild(barExtra);
    barExtra = next;
    if (barExtra && barOn) arrangeBarRight();
  }

  /** 顶栏右侧「系统资源」槽（2026-11-28 用户更正：是系统资源，不是文件管理器）。
      顶部状态栏只显示图标，读数留在下拉面板里。 */
  function renderSysmon() {
    const pct = metrics && metrics.cpu ? metrics.cpu.usage_percent : null;
    sysmonSlot.dataset.state = pct === null ? 'unknown' : 'on';
    const label = pct === null ? '系统资源：暂无数据' : `系统资源 · CPU ${Math.round(pct)}%`;
    sysmonSlot.title = label;
    sysmonSlot.setAttribute('aria-label', label);
    if (resOpen) renderResCard();
  }

  /* 资源下拉卡片：只列后端这一帧真给了的项（metrics.provided 是能力清单），
     没给的不猜、也不留空行。 */
  function renderResCard() {
    const rows = [];
    const m = metrics;
    const has = (k) => m && (m.provided || []).includes(k);
    if (has('cpu') && m.cpu) {
      rows.push(resRow('CPU', `${m.cpu.usage_percent.toFixed(0)}%`,
        `${m.cpu.core_count} 核 · load ${m.cpu.load_average_1m.toFixed(2)}`, m.cpu.usage_percent, 'cpu'));
    }
    if (has('memory') && m.memory) {
      // 辅行报「可用」：那正是 `free -h` 的 available 列，百分比 =（总 − 可用）/ 总，
      // 屏上的数能用一条命令对上一遍（2026-12-04 用户点名「内存不真实」）。
      rows.push(resRow('内存', `${m.memory.percent.toFixed(0)}%`,
        `可用 ${formatBytes(m.memory.available_bytes)} · 共 ${formatBytes(m.memory.total_bytes)}`,
        m.memory.percent, 'memory'));
    }
    if (has('swap') && m.swap && m.swap.total_bytes > 0) {
      rows.push(resRow('Swap', `${m.swap.percent.toFixed(0)}%`,
        formatBytes(m.swap.used_bytes), m.swap.percent));
    }
    if (has('disk') && m.disks && m.disks.length) {
      const d = m.disks.find((x) => x.mount_point === '/') || m.disks[0];
      // 进位而不是四舍五入：`df -h` 的 Use% 就是这么算的，0.5% 报 0% 会被读成「没在测」。
      rows.push(resRow(`磁盘 ${d.mount_point}`, `${Math.ceil(d.percent)}%`,
        `余 ${formatBytes(d.available_bytes)}`, d.percent));
    }
    if (has('thermal') && m.thermals && m.thermals.length) {
      const t = m.thermals.reduce((a, b) => (b.temperature_celsius > a.temperature_celsius ? b : a));
      rows.push(resRow(`温度 ${t.label}`, `${t.temperature_celsius.toFixed(0)}°C`, '',
        Math.min(100, t.temperature_celsius)));
    }
    if (has('uptime') && m.uptime_seconds) {
      rows.push(resRow('已运行', formatUptime(m.uptime_seconds), '', null));
    }
    resBox.replaceChildren(
      h('h3.island__res-title', {}, '系统资源'),
      ...(rows.length ? rows : [h('p.island__res-empty', {}, '暂无数据（后端未上报 metrics）')]),
    );
  }

  function resRow(label, value, extra, pct, trendKey) {
    const state = pct === null ? 'flat' : pct >= 85 ? 'danger' : pct >= 70 ? 'warn' : 'ok';
    const kids = [
      h('span.island__res-k', {}, label),
      h('span.island__res-v', {}, value),
      h('span.island__res-x', {}, extra || ''),
    ];
    const samples = trendKey ? trend[trendKey] : null;
    if (samples && samples.length > 1) {
      /* 攒到走势就画 60 秒折线（右边＝刚刚这一帧），取代那条只表示当前值的粗细条；
         样本还没攒够（刚连上/刚进 ACTIVE）时退回那条平条，不留一条空白曲线骗人。 */
      const [box, line] = sparkOf(SPARK_W);
      const step = SPARK_W / (TREND_N - 1);
      const left = TREND_N - samples.length;
      line.setAttribute('points', samples.map((v, i) =>
        `${((left + i) * step).toFixed(1)},${(SPARK_H - 2 - (v / 100) * (SPARK_H - 4)).toFixed(1)}`).join(' '));
      kids.push(box);
    } else if (pct !== null) {
      kids.push(h('i.island__res-bar', {
        dataset: { state },
        style: { width: `${Math.max(0, Math.min(100, pct)).toFixed(0)}%` },
      }));
    }
    return h('div.island__res-row', { dataset: { state } }, ...kids);
  }

  function setRes(on) {
    resOpen = Boolean(on);
    if (resOpen) { renderResCard(); setCal(false); setNet(false); setBatt(false); }   // 下拉不同时开（点一个即换）
    resBox.hidden = !resOpen;
    sysmonSlot.dataset.open = resOpen ? 'true' : 'false';
  }

  /* ---- 电池面板（Omarchy power 面板同款视觉/字段，数据只认 metrics.battery） ---- */
  function setBatt(on) {
    on = Boolean(on) && barOn;
    if (on === battOpen) return;
    if (on) { setCal(false); setRes(false); setNet(false); }
    battOpen = on;
    batteryPanel.element.hidden = !battOpen;
    batterySlot.dataset.open = battOpen ? 'true' : 'false';
    batterySlot.setAttribute('aria-expanded', battOpen ? 'true' : 'false');
    if (battOpen) batteryPanel.render(battery);
  }

  /* ---- 网口面板（Omarchy Ethernet 面板同款字段/文案，数据只认真实 /net/status） ---- */
  const barNf = (ch) => h('span.island__nf', { attrs: { 'aria-hidden': 'true' } }, ch);

  function applyNetSample(status) {
    const now = Date.now() / 1000;
    if (typeof status.rx_bytes === 'number' && typeof status.tx_bytes === 'number') {
      netThroughput = nf.throughputState(netThroughput || {}, {
        iface: status.iface || '',
        rx_bytes: status.rx_bytes,
        tx_bytes: status.tx_bytes,
      }, now);
    } else {
      netThroughput = null;
    }
    netPing = nf.pingLatencyState(netPing || {}, {
      iface: status.iface || '',
      router_ping_ms: status.router_ping_ms,
      internet_ping_ms: status.internet_ping_ms,
    }, nf.PING_HISTORY_WINDOW, nf.PING_AVERAGE_WINDOW);
  }

  async function pullNetStatus({ ping = false, panel = false } = {}) {
    const gen = netPollGen;
    let body = null;
    try { body = await api.netStatus({ ping }); } catch { body = null; }
    if (gen !== netPollGen) return;              // 开关过面板：旧响应作废
    if (panel ? !netOpen : netOpen) return;      // 开着时只吃带探针的面板轮询
    if (body && body.status && typeof body.status === 'object') {
      netStatus = body.status;
      if (panel) {
        netFresh = true;
        applyNetSample(netStatus);
      }
    } else {
      netStatus = null;
      if (panel) netFresh = false;
    }
    renderWifi();
    if (netOpen) renderNetPanel();
  }

  function netCell(label, value, urgent = false) {
    return [
      h('span.island__net-k', {}, label),
      h('span.island__net-v', urgent ? { dataset: { state: 'urgent' } } : null, value),
    ];
  }

  function renderNetPanel() {
    if (!netOpen) return;
    const info = netStatus || {};
    const connectivity = nf.netConnectivity(netStatus);
    const connected = Boolean(info.connected);
    const hasPing = nf.internetPingReadable(
      netPing ? netPing.internetPingSamples : [], connectivity);
    const pingMs = netPing ? netPing.internetPingLatency : -1;
    const loss = netPing ? netPing.internetPingPacketLoss : 0;
    const urgent = hasPing && loss > 0;
    const transfer = netFresh && Boolean(netStatus)
      && typeof info.rx_bytes === 'number' && typeof info.tx_bytes === 'number';
    const downRate = netThroughput ? netThroughput.downloadRate : 0;
    const upRate = netThroughput ? netThroughput.uploadRate : 0;
    const metaText = nf.networkMeta(netStatus, netPhraseIdx);
    netBox.replaceChildren(
      h('div.island__net-hero',
        h('span.island__net-hero-ico.island__nf', {
          attrs: { 'aria-hidden': 'true' },
          dataset: { state: connected ? 'on' : 'off' },
        }, nf.barNetworkIcon(connected, connectivity)),
        h('div.island__net-hero-text',
          h('div.island__net-title', {}, nf.networkHeading(netStatus)),
          metaText ? h('div.island__net-meta', {}, metaText) : null)),
      h('div.island__net-grid',
        ...netCell(nf.NET_LABELS.ping, nf.formatPingLatency(pingMs, hasPing), urgent),
        ...netCell(nf.NET_LABELS.packetLoss, nf.formatPacketLoss(loss, hasPing), urgent),
        ...netCell(nf.NET_LABELS.receiving, transfer ? nf.formatRate(downRate) : '--'),
        ...netCell(nf.NET_LABELS.sending, transfer ? nf.formatRate(upRate) : '--'),
        ...netCell(nf.NET_LABELS.downloaded, transfer ? nf.formatBytes(info.rx_bytes) : '--'),
        ...netCell(nf.NET_LABELS.uploaded, transfer ? nf.formatBytes(info.tx_bytes) : '--'),
        ...netCell(nf.NET_LABELS.ipAddress, info.ip || '--'),
        ...netCell(nf.NET_LABELS.gateway, info.gateway || '--')),
    );
  }

  function setNet(on) {
    const wasOpen = netOpen;
    on = Boolean(on) && barOn;
    if (on === netOpen) return;
    if (on) { setCal(false); setRes(false); setBatt(false); }
    netOpen = on;
    netPollGen += 1;
    if (on) {
      netFresh = false;
      netThroughput = null;
      netPing = null;
      netPhraseIdx = 0;
      netBox.hidden = false;
      wifiSlot.dataset.open = 'true';
      renderNetPanel();
      clearInterval(netPollTimer);
      netPollTimer = setInterval(() => {
        if (netOpen) pullNetStatus({ ping: true, panel: true });
      }, nf.NET_POLL_MS);
      clearInterval(netPhraseTimer);
      netPhraseTimer = setInterval(() => {
        if (!netOpen) return;
        const info = netStatus || {};
        if (info.type === 'ethernet' || info.type === 'wifi') {
          netPhraseIdx = (netPhraseIdx + 1) % nf.CONNECTION_PHRASES.length;
          renderNetPanel();
        }
      }, nf.PHRASE_INTERVAL_MS);
      pullNetStatus({ ping: true, panel: true });
    } else {
      clearInterval(netPollTimer); netPollTimer = null;
      clearInterval(netPhraseTimer); netPhraseTimer = null;
      netBox.hidden = true;
      wifiSlot.dataset.open = 'false';
      netFresh = false;
      netThroughput = null;
      netPing = null;
      if (wasOpen && barOn) pullNetStatus({ ping: false });
    }
  }

  brandSlot.addEventListener('click', (ev) => {
    if (!brandAction) return;               // 没注入（登录页/开屏）＝岛标不吞点击
    ev.stopPropagation();
    brandAction();
  });
  clockBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    setCal(!calOpen);
  });
  sysmonSlot.addEventListener('click', (ev) => {
    ev.stopPropagation();
    setRes(!resOpen);
  });
  batterySlot.addEventListener('click', (ev) => {
    if (!barOn) return;
    ev.stopPropagation();
    setBatt(!battOpen);
  });
  batterySlot.addEventListener('keydown', (ev) => {
    if (!barOn || (ev.key !== 'Enter' && ev.key !== ' ')) return;
    ev.preventDefault();
    setBatt(!battOpen);
  });
  /* 点下拉外面 / 按 Esc 都收（触屏优先：不能只绑 hover 或只绑键盘） */
  document.addEventListener('pointerdown', (ev) => {
    if (!calOpen && !resOpen && !netOpen && !battOpen) return;
    const inside = (sel) => Boolean(ev.target.closest && ev.target.closest(sel));
    if (calOpen && !inside('.island__cal, .island__clock')) setCal(false);
    if (resOpen && !inside('.island__res, .island__slot[data-slot="sysmon"]')) setRes(false);
    if (netOpen && !inside('.island__net, .island__slot[data-slot="wifi"]')) setNet(false);
    if (battOpen && !inside('.battery-panel, .island__slot[data-slot="battery"]')) setBatt(false);
  }, true);
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    if (calOpen) { ev.stopPropagation(); setCal(false); }
    if (resOpen) { ev.stopPropagation(); setRes(false); }
    if (netOpen) { ev.stopPropagation(); setNet(false); }
    if (battOpen) { ev.stopPropagation(); setBatt(false); }
  }, true);

  function setTasks(items, onActivate) {
    tasks = Array.isArray(items) ? items : [];
    tasksActivate = typeof onActivate === 'function' ? onActivate : null;
    renderTasks();
  }

  /** 四合一连锁（desktop.js 注入）：(sectionKey) => 打开设置对应分区。 */
  function setSectionOpener(fn) {
    sectionOpener = typeof fn === 'function' ? fn : null;
  }

  /** 鸟瞰直达（desktop.js 注入）：() => 开关鸟瞰。没注入 = 那颗钮保持 hidden。 */
  function setBrandAction(fn) {
    brandAction = typeof fn === 'function' ? fn : null;
  }
  function setOverviewOpener(fn) {
    overviewOpener = typeof fn === 'function' ? fn : null;
    ovBtn.hidden = !overviewOpener;
  }

  /** ⏻ 改接壳层菜单（desktop.js 注入）：(openerEl) => 打开 W-8 .menu。
   *  2026-11-15 用户口径「把 Dock 栏的电源选项优化一下，太丑了」+ 同日撤掉桌面
   *  右键菜单与 ⌘K 面板：壳层只剩这一张菜单，就照文件/终端右键那同一册外观长，
   *  不再由岛自造一套 320px 悬浮面板。登录页/开屏不注入，面板照旧。 */
  function setPowerMenu(fn) {
    powerMenuOpener = typeof fn === 'function' ? fn : null;
  }

  ovBtn.addEventListener('click', () => {
    if (!overviewOpener) return;
    overviewOpener();
  });

  /* ---- 批 XZG 外供两条只读/动作通道（桌面壳两套传统布局的托盘用） ----------
     岛在桌面侧收起不挂载，但 Wi-Fi 真信号与电源三项的真链路一直住在这里，
     托盘要复用就订阅，不复制一份假状态。 */
  let wifiMirror = null;

  /** Wi-Fi 摘要镜像：订阅方 (summary) => void；注册即回灌一次当前真值。 */
  function setWifiMirror(cb) {
    wifiMirror = typeof cb === 'function' ? cb : null;
    if (wifiMirror) wifiMirror(wifiSummary());
  }

  /** 岛外唯一能拿到的网络真值：档位 0–5 + 名称 + 一句话提示（与槽位同源）。 */
  function wifiSummary() {
    if (hotspotOn || (guard && (guard.phase === 'hotspot_up' || guard.phase === 'hotspot_serve'))) {
      return { state: 'ap', level: 0, name: 'edesk-setup', tip: '热点配网模式：edesk-setup' };
    }
    if (link && link.connected) {
      const level = signalLevel(link);
      const rssi = typeof link.rssi_dbm === 'number' ? ` · ${link.rssi_dbm} dBm` : '';
      return {
        state: 'on', level, name: link.ssid || 'Wi-Fi',
        tip: `${link.ssid || 'Wi-Fi'}${rssi} · ${SIGNAL_NAMES[level]}`,
      };
    }
    return {
      state: 'off', level: 0, name: 'Wi-Fi',
      tip: link ? 'Wi-Fi 未连接' : 'Wi-Fi 状态未知',
    };
  }

  /** 电源三项（关机/重启/休眠）走岛的同一条真通道：确认框、501 诚实拒绝全在
   *  runPower 里，托盘只是换个地方按同一颗钮。 */
  function requestPower(action) {
    if (!POWER_LABELS[action]) return;
    runPower(action, { disabled: false });
  }

  /* ---- 收起态槽位渲染 ---- */

  /* 顶栏条上＝pixicons 的 16 格像素件，胶囊态＝原来那套 lucide：同一槽位两种画法，
     按 barOn 选。用户两轮点名「不要用那个图标了，要像素的」，条上这一族不留平滑件。
     离线/未连不另配像素件（库里没有 wifi-off 那一类），改由 data-state 把同一枚压暗。 */
  const slotGlyph = (pix, smooth, fb) => glyph(barOn ? pix : smooth, fb);

  function renderWifi() {
    wifiSlot.replaceChildren();
    if (wifiMirror) wifiMirror(wifiSummary());   // 托盘镜像（批 XZG）：与槽位同一份真值
    const tapHint = barOn ? ' · 点击查看网口详情'
      : sbarOn && sectionOpener ? ' · 点击打开网络设置' : '';
    const apMode = hotspotOn || (guard && (guard.phase === 'hotspot_up' || guard.phase === 'hotspot_serve'));
    if (apMode) {
      wifiSlot.dataset.state = 'pending';
      wifiSlot.append(h('i.island__ap-dot'),
        barOn ? barNf(nf.NF_ETHERNET) : slotGlyph('isl-net', 'wifi', 'WiFi'),
        h('span', {}, 'AP'));
      wifiSlot.title = '热点配网模式：edesk-setup';
      return;
    }
    if (barOn) {
      /* 顶栏网络槽换成 Omarchy 同款 Nerd Font 线性字形：真值走 /net/status 的默认路由，
         后端不可用/尚未回来时退回 Wi-Fi link 能力，不凭空造连接态。 */
      const st = netStatus;
      const connected = st ? Boolean(st.connected) : Boolean(link && link.connected);
      const connectivity = st ? nf.netConnectivity(st) : 'full';
      wifiSlot.dataset.state = connected ? 'on' : 'off';
      const rssi = link && typeof link.rssi_dbm === 'number' ? ` · ${link.rssi_dbm} dBm` : '';
      let label;
      if (st) label = nf.networkHeading(st);
      else if (link && link.connected) label = `${link.ssid || 'Wi-Fi'}${rssi}`;
      else label = link ? 'Wi-Fi 未连接' : '网络状态未知';
      wifiSlot.title = `${label}${tapHint}`;
      wifiSlot.append(barNf(nf.barNetworkIcon(connected, connectivity)));
      return;
    }
    if (link && link.connected) {
      wifiSlot.dataset.state = 'on';
      const level = signalLevel(link);
      const rssi = typeof link.rssi_dbm === 'number' ? ` · ${link.rssi_dbm} dBm` : '';
      wifiSlot.title = `${link.ssid || 'Wi-Fi'}${rssi} · ${SIGNAL_NAMES[level]}${tapHint}`;
      wifiSlot.append(slotGlyph('isl-net', WIFI_ICONS[Math.max(0, Math.min(5, level))], 'WiFi'));
    } else {
      wifiSlot.dataset.state = 'off';
      wifiSlot.title = (link ? 'Wi-Fi 未连接' : 'Wi-Fi 状态未知') + tapHint;
      wifiSlot.append(slotGlyph('isl-net', 'wifi-off', 'WiFi'));
    }
  }

  /* ---- 蓝牙（批卅Δ 2026-10-04 用户拍板整体下线：槽位/直达/拉取全撤；
     旧实现见 bluetooth.js 退役记录） ------------------------------------ */

  function renderBattery() {
    if (!hasMetrics) { batterySlot.hidden = true; return; }   // 无数据不猜
    batterySlot.hidden = false;
    batterySlot.replaceChildren();
    const tap = barOn ? ' · 点击查看电池详情' : '';
    if (!battery || battery.present === false) {
      batterySlot.dataset.state = 'on';
      batterySlot.title = `市电供电${tap}`;
      batterySlot.setAttribute('aria-label', '电池：市电供电，点按查看详情');
      if (barOn) {
        batterySlot.append(barNf(nf.barBatteryIcon(battery)));
      } else {
        batterySlot.append(slotGlyph('isl-batt', 'zap', '⌁'), h('span', {}, '市电'));
      }
    } else {
      batterySlot.dataset.state = 'on';
      const pct = Math.round(battery.percent);
      batterySlot.title = `${battery.charging ? `充电中 ${pct}%` : `电池 ${pct}%`}${tap}`;
      batterySlot.setAttribute('aria-label', `电池 ${pct}%，点按查看详情`);
      if (barOn) {
        batterySlot.append(barNf(nf.barBatteryIcon(battery)));
      } else {
        batterySlot.append(
          slotGlyph('isl-batt', battery.charging ? 'battery-charging' : 'battery-medium', '▮'),
          h('span', {}, `${pct}%`));
      }
    }
    foot.textContent = !battery || battery.present === false
      ? '供电：电源已连接'
      : `供电：${Math.round(battery.percent)}% · ${battery.charging ? '充电中' : '电池供电'}`;
    revealFoot();
    batteryPanel.render(battery);
  }

  const SIGNAL_NAMES = ['无信号', '极弱', '弱', '中', '强', '极强'];

  // 分级优先看 dBm（与原生桌面一致的阈值），退化时才用 quality_percent。
  function signalLevel(lk) {
    if (!lk) return 0;
    if (typeof lk.rssi_dbm === 'number') {
      const r = lk.rssi_dbm;
      if (r >= -50) return 5;
      if (r >= -60) return 4;
      if (r >= -70) return 3;
      if (r >= -80) return 2;
      if (r > -95) return 1;
      return 0;
    }
    if (typeof lk.quality_percent === 'number') {
      return Math.max(0, Math.min(5, Math.round((lk.quality_percent / 100) * 5)));
    }
    return 0;
  }

  /* ---- 音乐胶囊（Media App 单向推送，规格 §1.5 四态机） -------------------
     hidden＝无曲目（整槽不占位）· mini＝一颗旋转唱片 · expanded＝唱片＋曲名＋电平＋▶⏸
     · control＝长按 500ms 就长大的控制内容（进度轨／滚动歌名／三钮）。
     拉伸不吃独立 clip-path 卡，改由岛级 data-media 放宽胶囊 max-width——与
     data-open / data-power 同族（§1.5「真身落点差异」明文授权并入岛既有口径）。
     真源在 media.js：岛只镜像推来的 np，播控请求一律经 onTransport 回调送回。 */

  const chars = (s) => [...String(s)];
  const shortTitle = (s) => {
    const c = chars(s);
    return c.length > MEDIA_NAME_MAX ? `${c.slice(0, MEDIA_NAME_MAX).join('')}…` : String(s);
  };

  function emitTransport(action, arg) {
    if (transportCb) transportCb(action, arg);
  }

  /** media.js 注册播控回调：(action, arg)，action ∈ prev / next / toggle / seek。 */
  function onTransport(cb) {
    transportCb = typeof cb === 'function' ? cb : null;
  }

  function syncMedia() {
    const live = sbarOn && Boolean(np);
    mediaSlot.hidden = !live;
    if (!live) {
      island.dataset.media = 'off';
      mediaSlot.dataset.pad = 'false';
      mediaSlot.setAttribute('aria-expanded', 'false');
      mediaSlot.setAttribute('aria-label', '音乐胶囊 · 未播放');
      return;
    }
    mediaSlot.dataset.state = pillState;
    mediaSlot.dataset.pad = padOpen ? 'true' : 'false';
    island.dataset.media = padOpen ? 'control' : pillState;
    mediaSlot.setAttribute('aria-expanded', padOpen ? 'true' : 'false');
    mediaSlot.setAttribute('aria-label', `音乐胶囊 · ${np.title}` + (padOpen
      ? ' · 迷你控制卡已展开'
      : pillState === 'expanded' ? ' · 已展开（单击收起，长按出卡）'
        : ' · 已收起（单击展开，长按出卡）'));
  }

  function clearPadClock() {
    if (padClock) { clearTimeout(padClock); padClock = null; }
  }
  function armPadClock() {
    clearPadClock();
    if (padOpen) padClock = setTimeout(() => setPad(false), MEDIA_PAD_MS);
  }

  /** control 层开关：正交于 mini/expanded（§1.5），底层档位保留，收卡即回到原态。 */
  function setPad(next) {
    next = Boolean(next);
    if (next === padOpen) return;
    padOpen = next;
    syncMedia();
    syncRoll();
    armPadClock();
    armAuto();
  }

  function togglePill() {
    pillState = pillState === 'expanded' ? 'mini' : 'expanded';
    syncMedia();
    syncRoll();
  }

  /* 跑马灯只在真放不下时才滚（原型实测口径：第一个副本宽 + 一份间隙 > 槽宽）。
     胶囊 max-width 正在过渡时量到的槽宽偏小，故过渡收尾再测一次。 */
  const ROLL_GAP = 24;
  function syncRoll() {
    const first = mediaRollT.firstElementChild;
    if (!padOpen || !first || !mediaRoll.clientWidth) { mediaRoll.dataset.over = 'false'; return; }
    mediaRoll.dataset.over = (first.offsetWidth + ROLL_GAP > mediaRoll.clientWidth + 2) ? 'true' : 'false';
  }
  pill.addEventListener('transitionend', (ev) => {
    if (ev.target === pill && ev.propertyName === 'max-width') syncRoll();
  });

  /* 暂停涟漪：一次性 420ms 扩散，播完自删（reduced-motion 不播） */
  function ping() {
    if (prefersReduced()) return;
    const ripple = h('i.island__media-ping', { attrs: { 'aria-hidden': 'true' } });
    ripple.addEventListener('animationend', () => ripple.remove());
    mediaSlot.appendChild(ripple);
  }

  /** media.js 的唯一推入口：np=null（无曲目／关窗停播）即整槽 hidden。 */
  function setNowPlaying(p) {
    const wasPlaying = Boolean(np && np.playing);
    np = (p && p.title) ? p : null;
    if (!np) {
      if (padOpen) padOpen = false;
      clearPadClock();
      pillState = 'mini';
      syncMedia();
      return;
    }
    const playing = Boolean(np.playing);
    const dur = Number(np.dur) || 0;
    const pos = Math.max(0, Number(np.pos) || 0);
    const ratio = dur > 0 ? Math.min(1, pos / dur) : 0;
    mediaName.textContent = shortTitle(np.title);
    mediaName.title = np.artist ? `${np.title} · ${np.artist}` : np.title;
    for (const b of [mediaToggle, padToggle]) {
      b.replaceChildren(glyph(playing ? 'pause' : 'play', playing ? '⏸' : '▶'));
      b.setAttribute('aria-label', playing ? '暂停' : '播放');
    }
    mediaFill.style.setProperty('--p', ratio.toFixed(4));
    mediaTrack.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
    mediaTrack.setAttribute('aria-valuetext', `${mmss(pos)} / ${dur ? mmss(dur) : '—'}`);
    mediaPos.textContent = mmss(pos);
    mediaDur.textContent = dur ? mmss(dur) : '…';
    for (const b of mediaRollT.children) b.textContent = np.title;
    // 电平只在 Media 帧环跑着时才有值（窗口可见且播放）；缺席就落 0，不演假电平。
    const lv = (playing && typeof np.level === 'number') ? np.level : 0;
    mediaLvFill.style.setProperty('--lv', Math.min(1, Math.max(0, lv)).toFixed(3));
    if (wasPlaying && !playing) ping();
    syncMedia();
    syncRoll();
  }

  /* ---- 音乐胶囊交互（§1.5：单击互切 / 长按出卡 / 卡内停表 / 点空白即收） -- */
  for (const b of [mediaToggle, padToggle, mediaPrev, mediaNext]) {
    b.addEventListener('click', (ev) => {
      ev.stopPropagation();          // 槽本身是 div[role=button]，不能连带触发它的单击道
      emitTransport(b.dataset.act);
      armPadClock();
    });
  }
  const seekAt = (ev) => {
    const r = mediaTrack.getBoundingClientRect();
    const dur = Number(np && np.dur) || 0;
    if (!r.width || !dur) return;
    emitTransport('seek', Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)) * dur);
  };
  mediaTrack.addEventListener('click', (ev) => { ev.stopPropagation(); seekAt(ev); });
  mediaTrack.addEventListener('keydown', (ev) => {
    const dur = Number(np && np.dur) || 0;
    if (!dur) return;
    const cur = Math.min(1, Math.max(0, (Number(np.pos) || 0) / dur));
    let next = null;
    if (ev.key === 'ArrowRight') next = cur + 0.05;
    else if (ev.key === 'ArrowLeft') next = cur - 0.05;
    else if (ev.key === 'Home') next = 0;
    else if (ev.key === 'End') next = 1;
    if (next === null) return;
    ev.preventDefault();
    ev.stopPropagation();
    emitTransport('seek', Math.min(1, Math.max(0, next)) * dur);
  });

  mediaSlot.addEventListener('pointerdown', (ev) => {
    if (padOpen && ev.target.closest('.island__media-pad')) { clearPadClock(); return; }
    if (ev.button !== 0 || ev.target.closest('button')) return;
    longFired = false;
    clearTimeout(holdClock);
    holdClock = setTimeout(() => { longFired = true; setPad(true); }, MEDIA_HOLD_MS);
  });
  for (const evt of ['pointerup', 'pointercancel', 'pointerleave']) {
    mediaSlot.addEventListener(evt, () => clearTimeout(holdClock));
  }
  mediaSlot.addEventListener('pointerup', () => { if (padOpen) armPadClock(); });
  mediaSlot.addEventListener('click', (ev) => {
    if (ev.target.closest('.island__media-pad')) { armPadClock(); return; }   // 卡内点击只续表
    if (ev.target.closest('button')) return;
    if (longFired) { longFired = false; return; }                              // 长按抬起不算单击
    if (padOpen) { setPad(false); return; }
    togglePill();
  });
  padBox.addEventListener('focusin', () => clearPadClock());
  padBox.addEventListener('focusout', () => armPadClock());
  // 键盘等效（§10）：div[role=button] 无原生激活，Enter/Space/C 自己接
  mediaSlot.addEventListener('keydown', (ev) => {
    if (ev.target.closest('button')) return;
    if (ev.code === 'Enter') { ev.preventDefault(); togglePill(); }
    else if (ev.code === 'Space') { ev.preventDefault(); emitTransport('toggle'); }
    else if (ev.key.toLowerCase() === 'c') { ev.preventDefault(); setPad(!padOpen); }
  });
  const onDocPointerDown = (ev) => {
    if (padOpen && !ev.target.closest('.island__media')) setPad(false);   // 点空白立即收
  };
  const onDocPointerRelease = () => { if (padOpen) armPadClock(); };
  document.addEventListener('pointerdown', onDocPointerDown);
  document.addEventListener('pointerup', onDocPointerRelease);
  document.addEventListener('pointercancel', onDocPointerRelease);

  /* ---- 展开态 ---- */

  function buildActions() {
    actionsBox.replaceChildren();
    // 方案 B：电源三项对所有人开放（含登录屏），不再按 session 禁用。
    for (const action of ['shutdown', 'reboot', 'suspend']) {
      const btn = h('button.island__action' + (action === 'shutdown' ? '.island__action--danger' : ''), {
        type: 'button',
        dataset: { action },
      }, h('span.island__action-label', {}, POWER_LABELS[action]));
      btn.addEventListener('click', () => runPower(action, btn));
      actionsBox.appendChild(btn);
    }
  }

  async function runPower(action, btn) {
    if (btn.disabled) return;
    // 批卅С（用户拍板 2026-10-04）：休眠=前端屏保，不碰后端（VM 无休眠态，
    // 后端 501 原样保留作诚实兜底）。
    if (action === 'suspend') { enterScreensaver(); return; }
    // 免密，但关机/重启留一个「是/否」防误触；取消则一个请求都不发（验收 F4）。
    if (action === 'shutdown' || action === 'reboot') {
      const go = await askConfirm(`${POWER_LABELS[action]}确认`,
        `确定要${POWER_LABELS[action]}这台设备吗？`);
      if (!go) return;
    }
    btn.disabled = true;
    try {
      await api.power(action);
      markGoodbye(`power-${action}`);  // WS goodbye 帧随后到，这里先进入终态
    } catch (err) {
      btn.disabled = false;
      // 501：后端预检诚实拒绝（无 systemd 的机器，如 Win 开发机）——不许演「正在关机」
      const msg = err && err.status === 403 ? '请求来源不被允许'
        : err && err.status === 501 ? '当前系统不支持电源操作'
        : '操作失败';
      showFootError(msg);
    }
  }

  function showFootError(msg) {
    foot.textContent = `▲ ${msg}`;
    revealFoot();
  }

  /* ---- 休眠屏保（批卅С，用户拍板 2026-10-04）------------------------------
     「休眠」= 简约桌面：Dock/顶部状态栏/窗口全被纱幔盖住，中央一只浣熊，
     任意点击/按键/滚轮唤醒。纯前端零后端请求。 */
  let saver = null;
  function enterScreensaver() {
    if (saver) return;
    saver = h('div.screensaver', { dataset: { waking: 'false' } },
      h('img.screensaver__pet', { src: '../vendor/raccoon-pixel-avatar.jpg', alt: '' }),
      h('p.screensaver__hint', {}, '点击或按任意键唤醒'));
    const wake = () => {
      if (!saver) return;
      document.removeEventListener('pointerdown', wake, true);
      document.removeEventListener('keydown', wake, true);
      document.removeEventListener('wheel', wake, true);
      saver.dataset.waking = 'true';
      const dying = saver;
      saver = null;
      setTimeout(() => dying.remove(), 340);   // 与 CSS 淡出 .3s 同档
    };
    document.body.appendChild(saver);
    // 宽限 250ms：吞掉按下「休眠」那一击的余波（pointerup/click/按键连发），
    // 免得屏保刚落地就被同一次交互唤醒。
    setTimeout(() => {
      if (!saver) return;
      document.addEventListener('pointerdown', wake, true);
      document.addEventListener('keydown', wake, true);
      document.addEventListener('wheel', wake, true);
    }, 250);
  }

  function buildHotspotRow() {
    hotspotRow.replaceChildren();
    if (!managed || !session) { hotspotRow.hidden = true; syncNetRule(); return; }
    hotspotRow.hidden = false;
    syncNetRule();
    const sw = h('button.island__switch', {
      type: 'button',
      role: 'switch',
      'aria-pressed': hotspotOn ? 'true' : 'false',
    }, hotspotOn ? '开' : '关');
    sw.addEventListener('click', async () => {
      sw.disabled = true;
      try {
        const res = await api.hotspot(!hotspotOn);
        hotspotOn = !hotspotOn;
        sw.setAttribute('aria-pressed', hotspotOn ? 'true' : 'false');
        sw.textContent = hotspotOn ? '开' : '关';
        if (hotspotOn && res && res.ssid) apBanner.textContent = `热点 ${res.ssid} 已开启 — 手机连接后打开控制面板配网`;
      } catch (err) {
        showFootError(err && err.status === 403 ? '需要管理员' : '热点切换失败');
      } finally {
        sw.disabled = false;
      }
    });
    hotspotRow.append(glyph('wifi', '◉'), h('span', {}, ' 热点 AP'), sw);
  }

  async function renderApBanner() {
    const apMode = hotspotOn || (guard && (guard.phase === 'hotspot_up' || guard.phase === 'hotspot_serve'));
    if (apMode) {
      apBanner.hidden = false;
      const ssid = (guard && guard.hotspot_active && 'edesk-setup') || 'edesk-setup';
      apBanner.textContent = `配网模式：热点 ${ssid} 已开启，手机连接后可配网`;
    } else {
      apBanner.hidden = true;
    }
  }

  let netCache = [];
  async function refreshNetworks() {
    if (!session) { netSection.hidden = true; syncNetRule(); return; }
    const data = await api.soft(api.profiles());
    netCache = (data && data.profiles) || [];
    netSection.hidden = netCache.length === 0 && !managed;
    syncNetRule();
    netlist.replaceChildren();
    for (const p of netCache) {
      const isCur = !!(link && link.ssid === p.ssid);
      const connectBtn = h('button.island__linkbtn', { type: 'button', disabled: isCur || !managed }, isCur ? '已连接' : '连接');
      connectBtn.addEventListener('click', async () => {
        connectBtn.disabled = true;
        try { await api.wifiConnect(p.ssid); } catch { connectBtn.textContent = '失败'; connectBtn.disabled = false; }
        setTimeout(() => refreshNetworks(), 1500);
      });
      const forgetBtn = h('button.island__linkbtn', { type: 'button', disabled: !managed }, '忘记');
      forgetBtn.addEventListener('click', async () => {
        forgetBtn.disabled = true;
        try { await api.deleteProfile(p.name); } catch { forgetBtn.textContent = '失败'; forgetBtn.disabled = false; return; }
        refreshNetworks();
      });
      netlist.appendChild(h('li.island__netrow', { dataset: { current: String(isCur) } },
        h('span.island__netname', { title: p.ssid }, p.ssid),
        h('span.island__netprio', {}, `P${p.priority ?? 0}`),
        h('span', {}, connectBtn, forgetBtn),
      ));
    }
    if (!netCache.length) {
      netlist.appendChild(h('li.island__netrow', {}, h('span.island__netprio', {}, '（暂无保存网络）')));
    }
  }

  /* ---- 开合 ---- */

  function clearAuto() {
    if (autoTimer) { clearTimeout(autoTimer); autoTimer = null; }
  }
  function armAuto() {
    clearAuto();
    // 悬停期不倒计时（鼠标停在岛上不该被收走）；触屏/键盘展开才吃 10s 档。
    if (sbarOn && !hovering && (open || powerOpen || padOpen)) {
      autoTimer = setTimeout(collapseAll, 10000);
    }
  }

  function syncScrim() {
    if (open || powerOpen) scrim.addEventListener('pointerdown', closeFromScrim);
    else scrim.removeEventListener('pointerdown', closeFromScrim);
  }

  function collapseAll() {
    setPad(false);
    setPower(false);
    setOpen(false);
  }

  /* sbar 电源段：⏻ 悬停/点击后单独向右拉长（关机/重启/休眠），不牵连胶囊拉伸 */
  function setPower(next, andFocus = true) {
    next = Boolean(next);
    if (next === powerOpen) return;
    powerOpen = next;
    island.dataset.power = next ? 'true' : 'false';
    powerBtn.setAttribute('aria-expanded', String(next));
    if (next) {
      if (andFocus) {
        const first = actionsBox.querySelector('button:not([disabled])');
        if (first) first.focus();
      }
    } else if (!open && andFocus && island.contains(document.activeElement)) {
      powerBtn.focus();
    }
    syncScrim();
    armAuto();
  }

  function setOpen(next) {
    if (next === open) return;
    open = next;
    if (sbarOn && !next) { setPower(false); setPad(false); }   // 胶囊收拢，电源段与音乐卡同收
    if (next) {
      island.dataset.open = 'true';
      island.removeAttribute('data-closing');
      if (sbarOn) {
        renderClock();                      // 日期随拉伸长出
      } else {
        powerBtn.setAttribute('aria-expanded', 'true');
        buildHotspotRow();
        refreshNetworks();
        renderApBanner();
        const first = panel.querySelector('button:not([disabled])');
        if (first) first.focus();
      }
      syncScrim();
      armAuto();
    } else {
      clearAuto();
      if (sbarOn) renderClock();            // 日期文案随收拢清空
      island.dataset.closing = 'true';
      powerBtn.setAttribute('aria-expanded', 'false');
      setTimeout(() => {
        island.removeAttribute('data-closing');
        island.dataset.open = 'false';
      }, prefersReduced() ? 0 : (sbarOn ? 250 : 180));
      syncScrim();
      if (!powerOpen && island.contains(document.activeElement)) powerBtn.focus();
    }
  }
  const scrim = h('div.island__scrim', { 'aria-hidden': 'true' });
  function closeFromScrim(ev) {
    if (ev.target === scrim) collapseAll();
  }
  island.appendChild(scrim);

  function prefersReduced() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  /* ⏻ 的三条道：壳层注入了 powerMenuOpener 就开壳的那张 .menu（桌面）；否则
     sbar 形态原地拉长电源段；登录页/开屏仍开岛自带面板。 */
  function activatePower() {
    if (powerMenuOpener) { powerMenuOpener(powerBtn); return; }
    if (sbarOn) setPower(!powerOpen);     // sbar：电源段单独向右拉长
    else setOpen(!open);
  }
  powerBtn.addEventListener('click', activatePower);

  /* ---- sbar 专属交互（用户批注定稿：悬停即拉伸，离岛即收；点按留作触屏备胎） */
  const hoverCapable = () => window.matchMedia('(hover: hover)').matches;
  pill.addEventListener('click', (ev) => {
    if (!sbarOn || barOn || ev.target.closest('button, .island__powerwrap, .island__slot[data-slot], .island__media')) return;   // 电源段/WiFi 槽/音乐胶囊走自己的道；顶栏形态不靠点按拉伸
    setOpen(!open);
  });
  // WiFi 槽点击：顶栏形态开网口面板；sbar 胶囊态仍→设置的网络分区（2026-09-26 四合一批复）
  wifiSlot.addEventListener('click', (ev) => {
    if (barOn) {
      ev.stopPropagation();
      setNet(!netOpen);
      return;
    }
    if (!sbarOn || !sectionOpener) return;
    setOpen(false);
    sectionOpener('network');
  });
  pill.addEventListener('pointerenter', () => {
    if (sbarOn && !barOn && !open && hoverCapable()) setOpen(true);   // 迅速拉长，不再等 700ms；顶栏形态没有可拉余量
  });
  powerBtn.addEventListener('pointerenter', () => {
    if (sbarOn && !barOn && !powerOpen && hoverCapable()) setPower(true, false);   // 悬停即出电源段，不抢焦点；顶栏形态改由点按走壳层菜单
  });
  island.addEventListener('pointerenter', () => {
    if (!sbarOn) return;
    hovering = true;
    clearTimeout(leaveTimer); leaveTimer = null;
    clearAuto();                                // 在岛上 = 不倒计时
    // 2026-09-26 用户批注「还是不够灵敏」：触发面从 pill 扩到整岛，
    // 指针扫到岛任意角落即拉伸，不必精确命中胶囊本体
    if (!open && !barOn && hoverCapable()) setOpen(true);
  });
  island.addEventListener('pointerleave', () => {
    if (!sbarOn) return;
    hovering = false;
    clearTimeout(leaveTimer);
    // 控制卡在场时不抢它的 8s 停留（触屏抬起后 pointerleave 会立刻到，
    // 若无条件收＝批卅З② 用户批的「太短不方便操作」换个地方复现）。
    leaveTimer = setTimeout(() => { if (!padOpen) collapseAll(); }, prefersReduced() ? 0 : 400);
  });
  island.addEventListener('pointermove', () => {
    if (sbarOn && (open || powerOpen)) armAuto();   // 岛内活动 = 续 10s 命（触屏通道）
  });
  island.addEventListener('focusout', (ev) => {
    if (!sbarOn || (!open && !powerOpen)) return;
    const next = ev.relatedTarget;
    if (next && island.contains(next)) { armAuto(); return; }
    setOpen(false);                     // 焦点整体离岛 → 全收（含电源段）
  });

  /* ---- 键盘模型（§2.4）：收起态 ↓/Enter 展开、岛内 ↑/Esc 收起 ---- */
  island.addEventListener('keydown', (ev) => {
    if (padOpen && ev.key === 'Escape') {   // 音乐控制卡优先收（§1.5：Esc 即回底层档位）
      ev.preventDefault();
      setPad(false);
      return;
    }
    if (!open) {
      if (ev.key === 'Escape' && powerOpen) {
        ev.preventDefault();
        setPower(false);
      } else if (ev.key === 'ArrowDown' && document.activeElement === powerBtn) {
        ev.preventDefault();
        activatePower();
      }
      return;
    }
    const inActions = actionsBox.contains(document.activeElement);
    if (ev.key === 'Escape'
        || (ev.key === 'ArrowUp' && !panel.contains(document.activeElement) && !inActions)) {
      ev.preventDefault();
      setOpen(false);
    }
  });

  /* ---- 锁定倒计时条（登录 429 → 岛下方进度条，设计文档 §3）---- */
  let lockTimer = null;
  function showLockout(seconds) {
    lockoutBar.hidden = false;
    const label = lockoutBar.firstElementChild;
    const fill = lockoutBar.querySelector('.island__lockout-bar i');
    const total = Math.max(1, Math.round(seconds));
    let left = total;
    const paint = () => {
      label.textContent = `▲ 登录尝试过多，${left}s 后可重试`;
      fill.style.width = `${(left / total) * 100}%`;
    };
    paint();
    if (lockTimer) clearInterval(lockTimer);
    lockTimer = setInterval(() => {
      left -= 1;
      if (left <= 0) { clearInterval(lockTimer); lockTimer = null; lockoutBar.hidden = true; return; }
      paint();
    }, 1000);
  }

  /* ---- goodbye ---- */
  function markGoodbye(reason) {
    if (goodbyeDone) return;
    goodbyeDone = true;
    setOpen(false);
    island.dataset.goodbye = 'true';
    const label = POWER_LABELS[reason.replace('power-', '')] || '退出';
    foot.textContent = `■ ${label}指令已发出…`;
    revealFoot();
  }

  /* ---- 数据订阅 ---- */

  async function pullAuthoritative() {
    if (!netOpen) pullNetStatus({ ping: false });
    const status = await api.soft(api.wifiStatus());
    if (status) {
      if (status.link !== undefined) link = status.link;
      if (status.guard !== undefined) guard = status.guard;
      hotspotOn = Boolean(status.hotspot_active);
      managed = Boolean(status.managed);
      renderWifi();
      renderApBanner();
    }
  }

  conn.on('wifi-link', (l) => { link = l; renderWifi(); });
  conn.on('wifi-guard', (g) => { guard = g; renderWifi(); renderApBanner(); });
  conn.on('metrics', (m) => {
    // 随状态降频：与 dashboard 同闸。帧内记账均为最新值覆盖（非累积量），跳帧不丢信息；
    // 回 ACTIVE 后 ≤1s 的下一帧 push 自然补齐电池槽。
    if (currentState() !== RuntimeState.ACTIVE) return;
    if (!m) return;
    hasMetrics = true;
    battery = m.battery || null;
    metrics = m;
    /* 攒走势：后端这一帧真给了才进池（provided 是能力清单，没给的不补 0，
       否则曲线左半段是一条假平的零线）。 */
    const gave = (k) => (m.provided || []).includes(k);
    for (const [key, value] of [['cpu', gave('cpu') && m.cpu ? m.cpu.usage_percent : null],
                                ['memory', gave('memory') && m.memory ? m.memory.percent : null]]) {
      if (value === null) continue;
      trend[key].push(Math.max(0, Math.min(100, value)));
      if (trend[key].length > TREND_N) trend[key].shift();
    }
    renderBattery();
    renderSysmon();
  });
  conn.on('goodbye', markGoodbye);
  const helloUnsub = conn.onState(() => {
    const hello = conn.serverHello();
    if (hello) {
      admin = Boolean(hello.admin);
      session = true;
      buildActions();
    } else if (session) {
      session = false;
      admin = false;
      buildActions();
    }
  });

  /* ---- 生命周期 ---- */

  buildActions();          // 三项常开（方案 B：登录屏即可用），登录态只影响热点/网络区
  pullAuthoritative();
  setInterval(pullAuthoritative, 30000);   // 热点/配网状态的低频兜底（非动画）

  /* 构造即顶栏（2026-12-06 用户口径「服务器启动时右上角会先出现旧的顶部状态栏，随后又被
     现在的顶部栏覆盖……把旧组件和旧代码路径去掉，保证首帧只显示当前顶部栏」）。
     旧顺序是「胶囊态先上屏 → 桌面壳装配时才补 sbar/bar 两枚类」，中间隔着 main.js
     两次 await 网络：那几百毫秒里画在右上角的是**胶囊态**，而它在浅色系统外观下
     底色就是纸白 `--c-bg`（island.css 的 prefers-color-scheme: light 段）——用户读到
     的「右上角一枚米白色、比岛位略低、一闪而过」正是这一帧。
     顶栏是 sbar 的子档，setBarMode(true) 自己会把 sbarOn 一起立起来（见函数首行），
     所以这一句之后没有任何一帧以胶囊形态存在；桌面壳那句同值调用变成幂等空转。 */
  setBarMode(true);

  return {
    /** 登录成功后由 main.js 调用：解锁电源三项 + 补拉网络。 */
    onLoggedIn(isAdmin) {
      session = true;
      admin = Boolean(isAdmin);
      buildActions();
      pullAuthoritative();
    },
    onLoggedOut() {
      session = false;
      admin = false;
      hasMetrics = false;
      buildActions();
      renderBattery();
      collapseAll();
    },
    showLockout,
    /** 配网横幅/管理位可从 network 视图刷新时调用。 */
    refresh: pullAuthoritative,
    /** 桌面壳进出时切换 S Bar 形态（居中常驻胶囊 + 时钟 + 任务位）。 */
    setSbarMode,
    /** 2026-11-27 规格第二章：顶栏形态（sbar 子档）——全幅贴顶、中间区做展示位。 */
    setBarMode,
    /** 顶栏右簇末尾的可选扩展槽（电台音频开关）；传 null 摘除。 */
    setBarExtra,
    /** 中间区宿主：island-launch.js 挂在这里面（desktop.js 负责建搜索/全览）。 */
    launcherHost: centerBox,
    /** 四合一连锁：WiFi 槽点击 → (sectionKey)=>打开设置分区（desktop.js 注入）。 */
    setSectionOpener,
    /** 鸟瞰一级直达：岛上那颗钮 → () => 开关鸟瞰（desktop.js 注入）。 */
    setOverviewOpener,
    /** 岛标一级直达：点本项目标 → 全览（desktop.js 注入，2026-11-29 补的鼠标通道）。 */
    setBrandAction,
    /** 2026-11-15：桌面壳接管 ⏻ 那颗钮（改开壳层 .menu），传 null 即还给岛面板。 */
    setPowerMenu,
    /** 批 XZG：桌面壳托盘订阅 Wi-Fi 真值（岛收起后信号仍只有一份源）。 */
    setWifiMirror,
    /** 批 XZG：桌面壳托盘复用电源三项（shutdown / reboot / suspend）。 */
    requestPower,
    /** desktop.js 每次 wm 变化喂入 [{id, abbr, icon, title, state}] 与激活回调。 */
    setTasks,
    /** Media App 单向推入当前曲目镜像；null（无曲目/关窗停播）= 音乐槽整槽 hidden。 */
    setNowPlaying,
    /** Media App 注册播控回调 (action, arg)，action ∈ prev/next/toggle/seek。 */
    onTransport,
    element: island,
    destroy() {
      helloUnsub();
      clearInterval(lockTimer);
      clearAuto();
      clearTimeout(leaveTimer);
      clearPadClock();
      clearTimeout(holdClock);
      clearInterval(netPollTimer);
      clearInterval(netPhraseTimer);
      netPollGen += 1;
      document.removeEventListener('pointerdown', onDocPointerDown);
      document.removeEventListener('pointerup', onDocPointerRelease);
      document.removeEventListener('pointercancel', onDocPointerRelease);
    },
  };
}
