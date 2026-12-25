/* ============================================================================
   edesk v2 · desktop.js — 桌面壳编排（P3：S Bar 合一 + 眩光遮罩）。

   结构（2026-09-25 docx 裁决）：**全幅顶栏退役** —— 时钟/brand/电源/Wi-Fi/
   任务聚合全部并入居中的胶囊岛 S Bar 形态（island.js setSbarMode），
   桌面只剩「桌面表（图标层 + wm 窗口层）+ 悬浮 Dock」两层玻璃件，壁纸是桌面表
   底下独立的 .desk__wall 层（一层两幅同图，2026-11-14 用户批复换照片壁纸，
   deskfx.js 的像素原野同日退役为默认关闭）。
   批 XZG（用户口径「骨架走传统布局——Windows 和 Ubuntu 两套，可切换」）：
   悬浮胶囊 Dock 与 S Bar 双双收起，同一份 DOM 按 html[data-desk-layout] 换骨成
   布局 A（底部整宽任务栏）或布局 B（顶部整宽面板栏 + 左侧竖排 Dock），
   桌面表被 CSS 裁到工作区，窗口/图标/最大化三处避让自动跟着走。详见文末
   「壳层托盘行为」与 desktop.css「传统布局骨架」。
   批卅Б（2026-10-04 规范 §1 批复）：桌面表内加图标层 deskicons.js（z7，
   纱/遮罩之上、窗口之下；固定系统图标 + ~/Desktop 文件、拖拽吸附、槽位持久化）。
   新增眩光遮罩（Dimming Overlay）：纯黑半透纱压在壁纸上、窗口下，
   关/轻/中/重四档，批二十②起在设置「桌面」分区里选，档位存
   localStorage edesk.dim（设置项白名单，CSRF 依然零落盘）。
   会话恢复：整族退役（2026-12-06 用户口径「彻底不恢复上次会话」）。进桌面永远是
   空桌面，窗口开合只活在这一页里；唯一读回的偏好是布局档 desktop.layout.v1。
   compact 档（手机/掌机）CSS 强制窗口
   铺满，Dock 运行列表就是任务切换器。

   视图工厂签名不变：createXxx(body, ctx) → {activate, deactivate, destroy}，
   挂载点是 .window__body（窗口在=实例在，不再切换销毁）。
   -------------------------------------------------------------------------- */

import * as api from './api.js';
import { h, SYM } from './dom.js';
import { icon } from './icons.js';
import { openMenu } from './menu.js';
import { createWM } from './wm.js';
import { createScrollBand } from './scroll_band.js';
import { createDeskFx } from './deskfx.js';
import * as store from './store.js';
import * as restore from './restore.js';
import { createFullTerminal } from './term-full.js';
/* comboOf 留着只为一把键：Super+Esc 全屏（2026-12-11 用户裁决后的唯一幸存键）。
   satIndex / fnOf 随 SAT 自配键与 Fn 那一族一起撤下（本文件不再有消费者；
   sat.js 那两个函数还在，keys-probe.js 的探针页照用）。 */
import { comboOf } from './sat.js';
import { createLauncher } from './island-launch.js';
/* 2026-11-15 用户口径「把右键桌面上的右键菜单全都撤掉。除了应用内的操作」：
   桌面空白右键（deskitems.js）与 ⌘K 启动面板（launcher.js）双双停装。
   2026-11-21 做减法：deskitems.js／deskicons.js 连同文件 App 一起删净（它们
   从停装那天起就没有 import 方，留着只剩注释里一个名字）；⌘K 面板本体仍在，
   只是不挂监听。应用内右键（编辑器／终端）一项没动。 */
import { createOverview } from './overview.js';

const DIM_KEY = 'edesk.dim';   // 设置项（红线白名单允许 localStorage）
/* 批廿一①（用户批复 2026-09-30「只有四档！！」）：档位不加密，仍是
   关/20%/28%/35% 四档，只是从钮排换成带数值的下拉菜单；
   旧 localStorage 的档号 1/2/3 迁移到对应百分比。 */
const DIM_PCTS = [0, 20, 28, 35];
const DIM_LEGACY = { 1: 20, 2: 28, 3: 35 };
/* 字色双主题（2026-09-26 用户批注「棕色黑色难看」→ 澄清原话：「我说的是
   把字的颜色换掉！！不是背景！！」）：桌面壳 Tokyo Night 夜色骨架原样保留，
   只有 accent/muted/辉光两档换族——indigo 深蓝（缺省）/ aubergine 乌班图深紫，
   批二十②起在设置「桌面」分区里选，档位存 localStorage edesk.theme
   （设置项豁免，与 edesk.dim 同族）。色值定义在 tokens.css 主题层，这里只管换档。 */
const THEME_KEY = 'edesk.theme';
const THEMES = [['indigo', '深蓝字色'], ['aubergine', '深紫字色']];

/* ---- 桌面骨架（2026-11-15 批 F7：用户口径「撤掉 Dock 栏、顶栏及一切常驻组件，
     桌面不再有任何常驻条，只留顶部那个岛与窗口本身」）
   三套形态收到只剩 band 一套——它不是「三种外观之一」，而是桌面的唯一形状：
   Dock、面板栏、托盘、任务栏时钟、显示桌面窄条一并退场，桌面只剩
   壁纸 + 滚动带 + 顶部那颗岛 + 空态英雄时钟。
   另两套（win/ubuntu）从登记表里撤下：applyLayout() 认表不认档，
   老机器 IndexedDB 里存过的 'ubuntu' 会被直接忽略、落回 band
   （用户截图里那两条常驻条就是这么来的——代码缺省早就是 band，
   是旧快照把它盖掉了）。
   ⚠ 只撤登记，不撤实现：desktop.css「传统布局骨架」那两副骨、
   panel/dock 的 DOM 与 renderDock() 全留着，LAYOUTS 恢复一行即回到旧观感。
   切窗口走带上的一级直达（邻窗露边点一下 / ◀ ▶ / 圆点排 / Alt+←→），
   开应用走左上角那枚岛标：点一下弹出那一排应用，点中一枚即开新的一扇
   ——2026-11-15 那句「打开的话，全都用快捷键」已被 2026-12-11 用户裁决
   「桌面原有的那些快捷键全都不要了，全部删掉」覆盖（批语「全删，但全屏留一把」）。
   栏体退役不许把入口一起带走，入口现在全在点得出的通道上：岛标（应用排）、
   窗栏右端那颗 ×（关窗）、岛上那颗 ▦（鸟瞰）；只有全屏仍多一把键 Super+Esc。 */
const LAYOUT_KEY = 'desktop.layout.v1';
const LAYOUTS = [
  {
    key: 'band', label: '滚动带（无外壳）', kicker: 'BAND / NO SHELL',
    desc: '缺省。Dock、顶栏、托盘、时钟全部退场：桌面只有壁纸与一条滚动带，焦点窗居中、邻窗左右各露一条边，点那条边即切窗。',
  },
];

/* ---- 应用登记面（唯一入口）------------------------------------------------
   一行一项；Dock 槽、桌面 tile、⌘K 启动器、岛任务位全部从这张表派生，
   新增 App 只改这里 + 写实现文件，别去那四处各自手写条目（以前正是这么慢的）。
   字段：
     key        窗口 id，全局唯一
     label      中文：tooltip / 启动器 / aria
     en         窗题与岛任务位（用户拍板：Dock 不用中文）
     icon       本地图标名（线性段已固化进 icons.js；像素段见 web/desk/assets/pixicons/）
     abbr       岛任务位三字母兜底，缺省＝en 前三字母大写（终端 TRM 是显式例外）
     factory    createXxx(body, ctx, section) → {activate, deactivate, destroy}
     width/height 默认窗几何，缺省走 surface 自适应
     desk       （已停用）false＝不上桌面 tile。2026-11-15 批 F7+ 桌面图标层撤除后
                这个字段没有消费者了，原样留在表里是给图标层复原时少改一行登记。
                批卅Ц（用户拍板 2026-10-04）：「设置还是不要放在桌面好了，
                就文件、终端、编辑器放在桌面上」；设置的一级入口本来就是岛槽与启动器。
     ⌘K 启动器的 launcher= 关键词字段（2026-11-15 用户口径「我们就不需要用那个
     Ctrl+K 键来弹出来的面板」）随面板一起停装：登记面上不再有任何"谁进哪个列表"
     的旗子（唯一的例外是 host= 那面旗：它标的不是「进哪个列表」，而是
     「这一行由哪颗壳托管」），可开的应用一律从岛标弹出的那一排应用里点 ---------- */
/* 打开一个应用到底是怎么开的（2026-11-29 用户口径，原话）：
   「我们打开一个 TUI 的应用程序，我们是先打开一个 shell，然后再执行打开这个
   TUI 程序的应用的命令。就可以了。没有别的了。」
   登记行于是只剩两件事：`command` ＝进 shell 后自动敲下的那一行，`en` ＝窗名。
   ⚠️ 2026-11-30 用户拿 wtfutil 那扇窗的截图下令「把这个东西给我删掉，把原来那个
   shell 给我找回来」：功能性终端 term-functional.js（应用名 + 状态点阵 + 命令读数 +
   右上两颗钮那一层薄壳）**整族删除，一个不留**，外来 TUI 与终端从此共用同一颗完整
   终端 createFullTerminal——开窗就是字面意义的「开一扇 shell，再敲那一行命令」，
   命令走 term-full 的 opts.command（它内部就是 inner.run(boot)）。
   宿主窗那一层（app-host.js：argv 不进 shell）照旧不许复活。
   能敲出这一行的前提是系统 PATH 里真有这个命令。程序由用户自己安装
   （scripts/install.py 提供引导）；服务端经 `GET /desk/tools` 报回哪些命令
   找得到，缺的那款点开是安装提示，不是静默失败。 */
const shellApp = (command) => Object.assign(
  (body, ctx, section) => createFullTerminal(body, ctx, {
    /* bare＝这扇 Shell 不挂左栏 SESSIONS（2026-11-30 用户口径：「那个版本的 Shell 跟
       完整性终端在配色方面、其他方面基本上是一样的，只是没有 SESSIONS，其他都一样」）。
       壳、终端、主题接线全是同一颗，只差那一栏；「终端」那一行才带栏。 */
    bare: true,
    /* 行上写了命令（外来程序那几行）就以它为准；空命令的行（终端）才吃开窗载荷
       里的 section。section 的唯一来源原是 SAT 绑定表（2026-12-11 随那把键一并撤下，
       openApp 之外再没有人递它），于是「跑一条命令的 shell」与「点岛标开的裸 shell」
       共用同一个工厂。 */
    command: String(command || section || ''),
  }),
  /* 命令文本挂在工厂上给登记面读（见下面 appCommand），同一串字面量不写两遍。 */
  { command: String(command || '') },
);

export const APPS = [
  /* 2026-11-29 用户口径「原有的那些我们都删掉，包括 editor 啊，还有设置啊」＋
     批复「页签也删，一窗一 shell」：登记面只剩「裸 shell」一类窗——
     · 设置（settings.js 那一扇）与编辑器（editor.js）整族删除，桌面不再有它们的窗；
     · 终端（terminal）与 TUI 框架（tui）合并成同一行：区别只在进 shell 后
       自动敲不敲那一行命令（命令＝openApp 的 section，原来源是 SAT 绑定表
       `python -m edesk sat Ctrl+Alt+S htop`，2026-12-11 随那把键撤下；窗内从来不给输入框）；
     · 其余每行是一个外来 TUI 程序，同样走 shellApp。
     · 可选 termMin: { cols, rows }＝程序自身硬要求的终端最小网格（不满足就画
       「Terminal size too small」停住）。只给确有硬门的行登记；term.js 的
       syncFit() 在手机竖屏这类小盒子里按它把字号等比缩小（--term-fit），
       窗口几何与列式布局不动，大屏装得下时系数自动回到 1。
     2026-11-21「做减法」删掉的文件 App／Git 历史页／媒体 App 一条不回。 */
  {
    /* 2026-11-29 用户拿截图点名「是这个」：那一版长这样——左边一栏 SESSIONS（会话计数
       + 加号 + 每行名字与目录）、窗头 `>_ Terminal` 右侧当时还有一颗齿轮（设置浮层）、屏幕深黑。
       左栏在 term-full.js 手里。桌面只有这一颗终端壳：「终端」这一行带左栏 SESSIONS，
       外来 TUI 那几行走下面的 shellApp＝同一颗壳的 bare 形态（不挂那一栏，其余全同）；
       功能性终端那层薄壳已按 2026-11-30 用户下令整族删净，见上方口径批注。
       齿轮与设置浮层：2026-11-29 按截图保留，2026-12-05 用户改判「终端设置…把它删掉，
       不太符合这个主题」⇒ 连同 term-tabs.js 的 gearBtn、ely-settings.js 的那两页 UI、
       ely-settings.css 一起整族撤下（后端真值仍照旧刷到终端上，观感不掉色）。 */
    key: 'terminal', label: '终端', en: 'Terminal', icon: 'elyterminal', abbr: 'TRM',
    factory: (body, ctx, section) => createFullTerminal(body, ctx, { command: section || '' }),
    width: 1200, height: 720,
  },

  {
    /* rig 电台（TUI 终端网络电台）：2026-12-23 README 应用表已把 Spark 音乐换成
       rig 电台，登记行同步为 `rig`。图标沿用同一枚磁带 musicfree。
       路与其余各行完全相同：开一扇 shell，敲 `rig` 这一行。它不随仓库分发，
       需用户从上游发布页安装并放进 PATH（scripts/install.py 会给出指引）。
       入口只有应用排上那一枚（2026-12-11 快捷键全删后不再有派生键，SAT 也一并撤了）。
       termMin 80×26 来自上游 pkg/ui/layout.go 的 minLayoutWidth/minLayoutHeight：
       不够时会画「Terminal too small. Resize to at least 80 × 26.」停住。 */
    key: 'rig', label: 'rig 电台', en: 'Rig', icon: 'musicfree',
    factory: shellApp('rig'), width: 1024, height: 640,
    termMin: { cols: 80, rows: 26 },
  },
  /* ---- TUI 应用（用户口径「安装一些 TUI 的应用，并给它配上图标」）：
     下面六行都是系统 PATH 上的外来程序，一律照同一套登记法——
     · `command` 只写裸程序名（它是**进 shell 后敲下去的那一行**，不是 argv）。
       后端 `resolve_app_program` 用 shutil.which 解析成绝对路径；找不到时
       开窗阶段就给出安装提示，不会静默失败。
     · 程序不随包分发：用 scripts/install.py 或发行版包管理器装进 PATH。
     · 图标按上游件的入库本名（code / gitee / btop / marktext /
       io.elementary.files / omacut，逐字搬自 OmaPix，出处标在
       web/desk/assets/pixicons/ 每枚上方）；icon() 取不到名字时才降级显示三位缩写。 */
  {
    // PNANA（Cyxuan0311/PNANA 0.0.7）：FTXUI 写的终端文本编辑器，Nano/Micro/Sublime 一路
    // ——开箱即用、非模态，比 Helix 那套模式键对新手友好（用户 2026-12-06 第 1 条
    // 「代码编辑器换掉，换成 PNANA」，Helix 那一行整族撤下）。
    // 上游直接发预编译包（pnana-0.0.7-x86_64.tar.gz）。装好后把 pnana 放进 PATH
    // （scripts/install.py 会给出指引）；找不到时开窗就是一条安装提示。
    key: 'pnana', label: 'PNANA 编辑器', en: 'Pnana', icon: 'code',
    factory: shellApp('pnana'),
    width: 1024, height: 640,
  },
  {
    // Lazygit（0.66.3）：Git 的全屏界面，与编辑器同一族键位互不占用。
    key: 'lazygit', label: 'Lazygit 版本管理', en: 'Lazygit', icon: 'gitee',
    factory: shellApp('lazygit'),
    width: 1024, height: 640,
  },
  {
    // Yazi（26.9.1）：三栏文件管理器。`ya`（随包的配套 CLI）与 yazi.exe 同目录，
    // yazi 自己按 exe 位置找它，登记面只用得到 yazi 这一颗。
    key: 'yazi', label: 'Yazi 文件管理器', en: 'Yazi', icon: 'io.elementary.files',
    factory: shellApp('yazi'),
    width: 1100, height: 660,
  },
  {
    // Fzf（0.75.0）： stdin 是真 tty 时它自带一条列文件的默认命令，
    // 所以裸跑就有一屏候选可筛（实测在工程根目录列出 docs/ 下一堆条目）。
    key: 'fzf', label: 'Fzf 模糊查找', en: 'Fzf', icon: 'fzf',
    factory: shellApp('fzf'),
    width: 1024, height: 640,
  },
  {
    // Glow（3.0.0）：终端 Markdown 浏览器。裸跑＝浏览当前目录，
    // 应用会话的 cwd 就是服务端那一层，所以看见的是工程自己的那批文档。
    key: 'glow', label: 'Glow 文档浏览', en: 'Glow', icon: 'marktext',
    factory: shellApp('glow'),
    width: 1024, height: 640,
  },
  /* ---- 这一行是「资源监视」，2026-12-05 晚由 wtfutil 换成 btop（用户口径
     「把 wtfutil 换成 btop，系统资源管理器的那个不要换掉」）。两侧要分清：
     · **换掉的**是下面这枚应用窗——原先跑 wtfutil（终端仪表盘，还得给它配
       ~/.config/wtf/config.yml 才好看，裸跑是默认多模块网格）；现在跑 btop，
       开箱即是完整的 CPU/内存/磁盘/网络/进程监视器，没有配置文件要安置。
       同批明令还有一句「表里没有的（把 btop 当程序装等）上游再有货也不加」
       （2026-11-28），本轮按后令作废：btop 升成登记行，由用户用系统包管理器安装
       （api/routes/tools.py 的 DESKTOP_COMMANDS 同样登记它）。
     · **没动的**是顶栏那枚「系统资源」槽与它的下拉走势卡片：吃的是 metrics 帧
       的 cpu/memory 真值（island.js），本来就不经过这一行；面板底部那颗「打开
       资源仪表」按钮早在 2026-12-04 按用户口令删净了。wtfutil 那一行撤掉之后
       这一族不再有第二处引用。
     图标沿用 `btop` 那枚入库本名（OmaPix 出处见 web/desk/assets/pixicons/），
     与顶栏资源槽同一枚——这条是 2026-11-28 的明令，没变。
     ⚠️ 外来 TUI「打开就爆」那一批的病根是尺寸握手：程序把光标顶到右下角再问
     位置（最后一帧 `ESC[6n`），我们曾经不回话，它就永远等在原地。回答那一句现在
     在 term.js 的 DSR 分支里，btop 同样吃这条。
     ⚠️ 手机竖屏还有一道尺寸门：btop 默认布局 get_min_size() 要求 85×24
     （box min：CPU 60×8 / Mem 41×8 / Net 36×10 / Proc 44×16），不够就画
     「Terminal size too small」并停住；这就是 termMin 要登记的值。
     （rig 那一行也已登记它自己的 80×26，见上方。）---- */
  {
    key: 'btop', label: 'Btop 资源监视', en: 'Btop', icon: 'btop',
    factory: shellApp('btop'),
    width: 1024, height: 640,
    termMin: { cols: 85, rows: 24 },
  },
].map((a) => ({ abbr: a.en.slice(0, 3).toUpperCase(), ...a }));

/* 本机键位现状（2026-11-29 用户批复「键位说明书全删，键位只写在代码注释里」：
   设置页与那张 SHORTCUTS 表整块退役，这儿是唯一的一份。
   2026-12-11 用户裁决「桌面原有的那些快捷键全都不要了，全部删掉」，批复
   「全删，但全屏留一把」＋SAT「一并撤掉」⇒ 这张表从一整页缩成下面几行。

   壳层（本文件 onHotkey）只剩一把：
     Super+Esc   全屏 ↔ 退出全屏
   留它一条理由：全屏没有鼠标入口（窗控钮那一排 2026-11-21 撤下后没补过，鸟瞰卡片上
   那三颗是装饰、点不动），撤了这把键等于桌面没有全屏。

   本轮删掉的键（右列是替它接住入口的鼠标通道，不是新键）：
     Ctrl+Alt+字母 派生八把（Terminal→T、Spark→S、Pnana→P、Lazygit→L、Yazi→Y、
                                            Fzf→F、Glow→G、Btop→B）
                                          → 应用排／Dock 上点那一枚（点中即开新的一扇）
     Ctrl+T        新开 ↔ 唤前一扇终端      → 同上
     Super+Space / Win+Alt / Ctrl+Tab / Ctrl+Fn / 裸 Fn / 裸 Win（六把弹应用排）
                                          → 点左上角那枚岛标
     Super+C       关当前焦点那一扇        → 窗栏右端那颗 ×（wm.js，2026-12-06 补）
     Ctrl+O        鸟瞰                   → 岛上那颗 ▦（setOverviewOpener）
     SAT 自配键    前端查表那一支整块撤下（后端 backends/sat.py 与 /desk/sat 路由按
                   批复未动，只是从此没有消费方；`python -m edesk sat` 配了也不再生效）
   派生键设施（hotkeyLetterOf / APP_BY_HOTKEY / HOTKEY_BY_KEY / hotkeyLetter / cycleApp）
   随之删净，登记面的 `en` 只剩「窗题与岛任务位」一个用处。

   不在本轮清单里的（面板内键与窗内键，不是壳层全局快捷键）：
   滚动带上（scroll_band.js onKeyDown）：Alt+←/→ 走一格、Alt+Shift+←/→ 挪位置、
   Alt+W 把焦点窗移出工作区；切窗的鼠标等价＝点两侧露出来的那截邻窗，
   关窗的鼠标等价＝标题栏右端那颗 ×（2026-12-06 补：掌机触屏没键盘）。
   终端窗内（term-*.js）：Ctrl+Shift+T 新标签、Ctrl+Shift+W 关标签、
   Ctrl+Shift+S 收放 Session 栏、F2 会话改名、Ctrl+Shift+C/V/A 复制·粘贴·全选、
   Ctrl+F 搜索、Ctrl+Shift+Home 回到输出顶部、Ctrl+[ 给前台发一发 ESC。
   应用排弹出来之后就地打字即筛、方向键换焦点（island-launch.js），鸟瞰开着时的
   Esc / 方向键 / [ ] m（overview.js）——都在面板自己那层，不算全局键，照旧留着。
   ⚠ 两条连带账：① term-tabs.js 那条 Ctrl+Tab 环形切标签以前被本文件的 window capture
   抢走、永远按不到；这条撤掉后不再抢它（该文件属禁区，未实机验）。② Ctrl+F 仍在
   term.js 手里（窗内搜索，归终端自己吃），壳层这一侧没有再抢任何一把 Ctrl+字母。
   已退役、别再当键位查：窗控钮那一排（min/max/full/close）、齿轮 ⚙ 与 Ctrl+,
   设置浮层（2026-12-05），Alt+Enter 全屏（从未接上过代码），以及上面那批 2026-12-11 键。 */
const APP_BY_KEY = new Map(APPS.map((a) => [a.key, a]));

/* ---- 程序可用性：桌面登记的是系统 PATH 上的命令（2026-12-13）-------------
   应用窗口不夹带二进制：`rig`、`lazygit` 这些都要用户自己装进 PATH
   （随包的 scripts/install.py 会引导安装）。服务端用 which 报回本机真有的那批；
   问到之前一律当可用（null），不能因为一次请求没回来就把应用排洗空。 */
let machineTools = null;
const appCommand = (app) => String(app.factory?.command || '');
function appAvailable(app) {
  const cmd = appCommand(app);
  return !cmd || machineTools === null || machineTools.includes(cmd);
}

/* ---- 多开：窗口 id 与 app key 分成两件事（用户 2026-11-15「终端竟然不能多开，
   这个限制未免有点严格了」）。2026-11-28 用户又拍「所有的应用都可以多开，不需要
   设置额外的键」，登记面上的 multi 旗随之撤净：任何一扇都能再开一扇，不再是三行白名单。
   同一个应用的首扇仍是裸 key（老快照零迁移），
   之后依次 terminal-2、terminal-3……凡要「按应用归类」的读方（Dock 点亮、岛任务位、
   鸟瞰图标、快照恢复）一律先回基名——拿 id 直查 APPS 表会把多开那几扇静默丢掉。 ---- */
const INSTANCE_RE = /^(.+)-\d+$/;
function baseKeyOf(id) {
  if (APP_BY_KEY.has(id)) return id;
  const m = INSTANCE_RE.exec(String(id || ''));
  return m && APP_BY_KEY.has(m[1]) ? m[1] : null;
}
/** 是不是「某 app 的第 N 扇」——快照里带这个形状的记录，恢复时要按原 id 复开。 */
function isInstanceId(id) {
  const key = baseKeyOf(id);
  return Boolean(key) && id !== key;
}

/**
 * @param host   #shell-view 元素
 * @param hooks  { session, island }
 *               2026-12-05 免登录：原来的 actions:{relogin,logout} 随登录屏一起退役。
 */
export function createDesktop(host, { session, island }) {
  const ctx = {
    isAdmin: () => Boolean(session && session.admin),
    hasSession: () => Boolean(session && api.hasCsrf()),
    // 批十八：App 改自己窗口标题（终端撤底部状态条，状态进标题栏）。id=app key。
    winTitle: (id, title) => wm.setTitle(id, title),
    // 批㊵②：终端的标签条插进标题栏插槽，与最小化/最大化/关闭三颗钮同层
    // （用户点名「一级直达」）。node 为 null 即撤空插槽，其他 App 从来不用这条通道。
    winTabs: (id, node) => wm.setTabs(id, node),
    /* ctx.island（音乐胶囊通道）随 Media App 一起退场（2026-11-21）：它的唯一生产者
       就是 media.js，岛那边的 setNowPlaying/onTransport 从此没有人再推。App 拿不到
       岛，也不该拿——岛是壳层的常驻件，不是应用的私有控件。 */
  };

  /* ---- 骨架：桌面表 + 任务栏/Dock（一份 DOM、三副骨，CSS 按
     html[data-desk-layout] 重画）+ 面板栏（仅布局 B 显示） ------------------ */
  let layout = 'band';
  document.documentElement.dataset.deskLayout = layout;  // 先钉缺省 C（无外壳），胶囊形态不闪帧

  const surface = h('div.desk__surface');
  /* ⌘K 启动面板停装（2026-11-15 用户口径）：Dock 那颗「启动器」钮与它的
     Ctrl+K 键位一起退场。开应用现在只有一路——点岛标弹出那一排应用，点中一枚开新的一扇
     （2026-12-11 快捷键全删，连 Ctrl+Alt+首字母 那批派生键也撤了）。 */
  const dockApps = h('div.desk__dock-group');
  const dockSpacer = h('i.desk__dock-spacer', { attrs: { 'aria-hidden': 'true' } });

  /* 托盘钮工厂：布局 A 的右下角与布局 B 的面板右端各摆一组钮。DOM 不共用，
     但行为共用同一批处理函数、状态只读真值（Wi-Fi 走岛的镜像，电源走岛的三项），
     绝不在两处各存一份假状态。 */
  function trayBtn(iconName, fallback, tip, onClick) {
    return h('button.desk__ibtn', {
      type: 'button', dataset: { tip }, attrs: { 'aria-label': tip },
      onclick: (ev) => onClick(ev.currentTarget),
    }, icon(iconName) || fallback);
  }
  /* Wi-Fi 托盘改成**只读状态牌**（2026-11-29 用户批复「设置全删」）：它原来点的
     是设置窗的网络分区，那扇窗退役了，就再也没有「点开」这件事——留着钮不办事
     是骗手指。射频状态照旧由岛的镜像喂（下面的 setWifiMirror），要连哪个网络
     走终端那一行命令（Linux `nmcli`，Windows `netsh wlan`）。 */
  const mkTrayWifi = () => h('span.desk__ibtn.desk__ibtn--chip', {
    dataset: { tip: '网络（只读，连网走终端）' },
    attrs: { 'aria-label': '网络状态（只读，连网走终端）' },
  }, icon('wifi-off') || 'WiFi');
  const trayWifi = mkTrayWifi();
  const trayPower = trayBtn('power', '⏻', '电源', (b) => shellMenu(b, powerItems(), '电源'));
  const traySystem = trayBtn('settings', '⚙', '系统菜单', (b) => shellMenu(b, systemItems(), '系统'));
  const trayA = h('div.desk__tray', { attrs: { 'aria-label': '状态区' } }, trayWifi, trayPower);

  /* 布局 A 右端：两行右对齐时钟（上时间、下日期） */
  const clockTime = h('span.desk__clock-time');
  const clockDate = h('span.desk__clock-date');
  const clockA = h('div.desk__clock', { attrs: { 'aria-label': '日期和时间' } }, clockTime, clockDate);
  const showDeskBtn = h('button.desk__showdesk', {
    type: 'button', dataset: { tip: '显示桌面' }, attrs: { 'aria-label': '显示桌面' },
    onclick: () => showDesktop(),
  }, h('i.desk__showdesk-mark', { attrs: { 'aria-hidden': 'true' } }));

  /* 布局 B 顶栏：左「活动」· 正中一行日期时间 · 右端托盘 */
  const panelAct = h('button.desk__panel-btn.desk__panel-act', {
    type: 'button', dataset: { tip: '活动 · 鸟瞰所有窗口' },
    onclick: () => overview?.toggle(),
  }, '活动');
  const panelClock = h('span.desk__panel-clock');
  const panelTray = h('div.desk__panel-tray',
    mkTrayWifi(),
    trayBtn('power', '⏻', '电源', (b) => shellMenu(b, powerItems(), '电源')),
    traySystem);
  const panel = h('header.desk__panel', { attrs: { 'aria-label': '系统面板栏' } },
    panelAct, h('div.desk__panel-mid', {}, panelClock), panelTray);

  const dock = h('nav.desk__dock', { attrs: { 'aria-label': '任务栏与 Dock' } },
    dockApps,
    dockSpacer,
    trayA,
    clockA,
    showDeskBtn,
  );
  /* 壁纸层（2026-11-14 用户批复「我给你一个壁纸，把它替换掉」）：素材在
     web/desk/assets/wallpaper-dusk-rail.jpg，两层同图的 <div id="desk-wall">
     静态声明于 index.html 的 #shell-view 里（随文档开始解码，进桌面不闪纸底）。
     host.replaceChildren 会把它连壳清空，故先取下引用、装配后原样挂回桌面表**之前**——
     它是 .desk__surface 的兄弟而非子孙：规格说明 v1.0 第六章要求 Overview 里
     「桌面壁纸留在其后且不动」，桌面表将来被 transform/scale 也只带走窗口与图标层，
     壁纸留在原位。
     铺法（底图 cover + 模糊、前图 contain 全显）与 z 序全在 desktop.css，
     JS 零样式零色值；「整图全显」与「占满屏幕」的取舍缘由写在那一册里。 */
  const wallpaper = document.getElementById('desk-wall');

  host.replaceChildren(surface, panel, dock);
  if (wallpaper) host.insertBefore(wallpaper, surface);
  /* 像素原野（deskfx.js 的 canvas）同日退役：PIXEL_FIELD_ENABLED=false，本调用只回
     一个空壳（refresh/destroy 均 no-op）。挂载点原样留着——把常量开回来即回老观感。 */
  const fx = createDeskFx(surface);

  /* ---- 壳层托盘行为（两套布局共用） -------------------------------------- */

  /** 托盘菜单：贴着触发钮下方弹出（W-8 .menu 同款，零自造弹层）。 */
  /** 托盘菜单：贴着触发钮下方弹出（W-8 .menu 同款，零自造弹层）。
   *  openMenu 在「整单皆灰」时直接拒开（menu.js:44），那一按就成了死点击。
   *  2026-12-05 用户下令撤掉右上角横幅，这一按从此不给屏上反馈——整单皆灰
   *  只在电源模块没挂载时出现，属于装机态而不是日常态。 */
  function shellMenu(anchor, items, label) {
    const r = anchor.getBoundingClientRect();
    openMenu({ x: r.left, y: Math.round(r.bottom + 4), label, items, opener: anchor });
  }

  /** 电源三项＝岛的真通道（island.requestPower → 确认框 → POST /system/power）。
   *  岛没挂载时如实 disabled，不放假绿灯。 */
  function powerItems() {
    const lock = island && island.requestPower ? undefined : '◇ 电源模块未挂载';
    /* disabled 看 lock 有没有话说：挂载时 lock=undefined，旧写法 `!lock` 把它翻成
       true ⇒ 真模块在位反而整单皆灰，openMenu 拒开，⏻ 只剩一句「电源暂时不可用」
       （2026-11-20 无头实测 toast 取证）。未挂载才灰，灰时 hint 如实说缘由。 */
    return [
      { icon: 'power', label: '关机', hint: lock, disabled: Boolean(lock), run: () => island.requestPower('shutdown') },
      { icon: 'refresh-cw', label: '重启', hint: lock, disabled: Boolean(lock), run: () => island.requestPower('reboot') },
      { icon: 'eye-off', label: '休眠（屏保）', hint: lock, disabled: Boolean(lock), run: () => island.requestPower('suspend') },
    ];
  }

  /* 通知系统退场（两批）：2026-11-21 用户「做减法：通知系统代码与 UI 撤掉」先拔掉
     托盘那颗「通知」钮与它的观察者；2026-12-05 用户再下令「右上角那个通知系统的
     残留一定要干掉」，toast.js 本体与右上角浮层随之整族撤除——屏上不再有任何自动
     飘出的横幅，就地反馈只剩控件自己身上的状态。 */

  /** 布局 B 的系统菜单：全部是既有真入口，不放装饰性条目。
   *  2026-11-29 设置窗退役，原先挂在这里的「显示设置／网络设置」两条一起走
   *  （点了开不出东西的条目比没有条目更坏）。 */
  function systemItems() {
    return [
      { icon: 'refresh-cw', label: '重载页面', run: () => location.reload() },
    ];
  }

  /* 显示桌面（布局 A 最右窄条）：Windows 同款 toggle —— 真最小化，再点还原刚才
     那批（用户本来就关着的窗不动）。 */
  let hiddenByShowDesk = null;
  function showDesktop() {
    if (hiddenByShowDesk) {
      for (const id of hiddenByShowDesk) wm.focus(id);   // focus 即解除 minimized
      hiddenByShowDesk = null;
      return;
    }
    const open = wm.list().filter((w) => !w.minimized).map((w) => w.id);
    if (!open.length) return;
    for (const id of open) wm.minimize(id);
    hiddenByShowDesk = open;
  }

  /* 壳层时钟：布局 A 两行（上时间、下日期）、布局 B 一行（10月24日 20:41）。
     纯文本读数，零动画。档位 1s 保留：这三行只到分，但分钟换档最坏要等满一整档
     才跳，10s 档会让人对着「已经 21:00 了还写 20:59」的读数。 */
  function renderShellClock() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
    clockTime.textContent = hm;
    clockDate.textContent = `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())}`;
    panelClock.textContent = `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
  }
  renderShellClock();
  const shellClockTimer = setInterval(renderShellClock, 1000);

  /* 空态旗子（2026-11-15 用户口径「空态的桌面……不显示其他的」）：真值只有一个——
     窗口清单空不空。写进 html[data-desk-empty]，由 desktop.css 决定图标层让位
     （desktop.css:150）。开窗即隐藏，关到零窗即回来。
     读 DOM 属性而不是本地变量：布局旗子 data-desk-layout 就是 CSS 那把钥匙，
     空态必须共用同一形状，否则设置里换骨后两边会打架。 */
  function syncEmpty() {
    document.documentElement.dataset.deskEmpty = wm.list().length ? 'false' : 'true';
  }

  /* Wi-Fi 托盘图标真值：订阅岛已算好的档位（island.setWifiMirror），
     岛自己那份槽位逻辑一字不改——两套布局都不挂岛，但真信号仍在那条链上。
     小签走全局 data-tip 通道（原生 title 会跟它叠成两层气泡，故不写）。 */
  const WIFI_TRAY_ICONS = ['wifi-off', 'wifi-zero', 'wifi-low', 'wifi', 'wifi', 'wifi-high'];
  const wifiTrayBtns = [trayWifi, panelTray.firstElementChild];
  if (island && island.setWifiMirror) {
    island.setWifiMirror((s) => {
      const name = s.state === 'ap' ? 'wifi' : WIFI_TRAY_ICONS[Math.max(0, Math.min(5, s.level))];
      for (const b of wifiTrayBtns) {
        if (!b) continue;
        b.dataset.state = s.state;
        b.dataset.tip = s.tip;
        b.replaceChildren(icon(name) || 'WiFi');
      }
    });
  }

  /* ---- 眩光遮罩（Dimming Overlay）：关/20/28/35 四档，数值持久 --------------- */
  const rawDim = Number(localStorage.getItem(DIM_KEY)) || 0;
  const nearDim = DIM_PCTS.reduce((a, b) => (Math.abs(b - rawDim) < Math.abs(a - rawDim) ? b : a), 0);
  let dimPct = DIM_LEGACY[rawDim] ?? nearDim;
  function applyDim() {
    if (dimPct === 0) delete surface.dataset.dim;
    else surface.dataset.dim = String(dimPct);
    try { localStorage.setItem(DIM_KEY, String(dimPct)); } catch { /* 隐私模式 */ }
  }
  applyDim();

  /* ---- 字色主题：两套（深蓝/深紫），⌘K 循环，档位持久 ---------------------- */
  let theme = THEMES.some(([k]) => k === localStorage.getItem(THEME_KEY))
    ? localStorage.getItem(THEME_KEY) : THEMES[0][0];
  function applyTheme() {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem(THEME_KEY, theme); } catch { /* 隐私模式 */ }
  }
  applyTheme();

  /* ---- 批二十②（用户裁决 2026-09-30）：眩光遮罩/字色主题从 ⌘K 启动器撤出，
     并入设置「桌面」分区——壳状态经 ctx.desktop 暴露给分区视图读写。 -------- */
  ctx.desktop = {
    dimPct: () => dimPct,
    setDim: (n) => { dimPct = DIM_PCTS.includes(Math.trunc(Number(n) || 0)) ? Math.trunc(Number(n) || 0) : 0; applyDim(); },
    dimPcts: DIM_PCTS,
    theme: () => theme,
    setTheme: (key) => {
      if (!THEMES.some(([k]) => k === key)) return;
      theme = key;
      applyTheme();
      fx.refresh();   // 像素场退役后是 no-op；开回 PIXEL_FIELD_ENABLED 时它重读 token 重烘焙大字
    },
    themes: THEMES,
    /* 界面形态（两套传统布局）：设置「主题」分区两张并列预览卡的读写面。
       真值住壳层，分区只读回显，不自存一份假状态。 */
    layouts: LAYOUTS,
    layout: () => layout,
    setLayout: (key) => applyLayout(key, { persist: true }),
  };

  /* ---- 窗口快照落盘：整族退役（2026-12-06 用户口径「彻底不恢复上次会话，
     不留『恢复上次会话』开关，相关持久化恢复逻辑直接去掉」）---------------
     旧这一段把 {geo, boot, windows, focused} 去抖 300ms 写进 IndexedDB 的
     desktop.v1，再交给 start() 复开。现在连同 start() 的恢复段、wm.serialize /
     wm.applySaved、scroll_band.js 的 band.model.v1 一起删净：窗口开合只改内存里
     的带子模型，一页活完就散。布局档 desktop.layout.v1 是偏好不是会话，保留。
     2026-12-11 批次「会话恢复」把其中**一半**按新口径接回来了，别再照这段理解现状：
     快照改落 sessionStorage（一标签一份，新标签/关标签都不复开），只有刷新才认，
     读写集中在 restore.js；IndexedDB 那套跨重启复开仍然没有回来，也不该回来。 */

  /* ---- 滚动带装配（2026-11-14 规格 v1.0 第五、六章）-----------------------
     桌面表被 CSS 裁到的那块净区就是带子的视口（布局 A 让开任务栏、布局 B 让开
     面板栏 + 竖排 Dock），带子内部自己的上下左右留白住在 scroll_band.css。
     带子是窗口组织的真相源：一个顺序数组 + 一个焦点序号，窗口尺寸不进模型。
     壁纸层是 .desk__surface 的兄弟、带子之后且不动（规格 §6.1），带子只写
     --band-x 这一条 transform 位移，于是滑动不带壁纸、也不触发窗口内终端重排。 */
  /* 带子先于 wm 存在（它是窗口组织的真相源），但它只管位移与顺序：聚焦/关窗
     一律回扣 wm 的同名 API，所以这里给的是迟绑定闭包——运行时 wm 早已就位。
     鸟瞰同理挂在带子后面：它只读 wm/band 的清单与焦点，不另存一份窗口真值。 */
  let overview = null;
  const onBandChange = () => { renderDock(); syncEmpty(); overview?.refresh(); restore.schedule(); };
  const band = createScrollBand({
    surface,
    onChange: onBandChange,
    onFocus: (id) => wm.focus(id),
    onClose: (id) => wm.close(id),
  });
  const wm = createWM({
    surface,
    band,
    onChange: onBandChange,
  });
  /* ---- 刷新恢复的两位来源（批次「会话恢复」2026-12-11）---------------------
     落点在 sessionStorage，只在这次加载确为「刷新」时读回（判据与理由在 restore.js：
     IndexedDB 跨标签共享＝新标签也复开，那是 2026-12-06 用户否掉的行为）。
     windows＝带子顺序 + 每扇的停泊旗 + 该 App 自己那段（终端是它的标签清单）；
     focus＝当前焦点窗。窗口「几何」在这套大小合同下没有可存的东西：宽度定死在
     CSS，活的位置只有带子顺序与是否停泊，serialize() 出来的就是这些。
     写由 onBandChange() 那颗去抖 300ms，页面走前 restore 自己补写一次。 */
  const unregSnap = [
    restore.registerCollector('windows', () => wm.serialize()),
    restore.registerCollector('focus', () => wm.focused),
  ];
  overview = createOverview({
    wm,
    apps: APP_BY_KEY,
    hostEl: document.body,   // 与启动器同款：fixed 浮层挂 body，不进桌面表的层叠上下文
  });
  /* 岛上一颗钮 = 鸟瞰的唯一入口（用户长期偏好：主要交互不埋二级菜单）。
     原先另有一把 Ctrl+O 由 overview.js 自己在 capture 级挂着（终端把 Ctrl+字母整段
     发给 PTY，冒泡阶段的壳层收不到，故挂那一层）——2026-12-11 快捷键全删，
     那条一并从 overview.js 撤下，鸟瞰只剩这一点。 */
  island?.setOverviewOpener?.(() => overview?.toggle());

  /* ---- 顶部状态栏顶栏形态（2026-11-27 用户批复「顶部状态栏你来干」，照《终端顶部状态栏交互
     设计文档_优化版》第二~八章落）：岛从右上角那颗胶囊换成一条贴顶全幅长条，
     中间区＝搜索/全览的展示位。
     · 入口自 2026-12-11 起只有点：点岛标 → 那排应用弹出来，就地打字即筛（没有输入光标）。
       文档第七章那两把键（裸 Win 进来打字、Win+Alt 全览）随壳层快捷键一起撤下；
     · 鸟瞰（看已开的那几扇窗）走岛上那颗 ▦（Ctrl+O 那条同日删掉）。
     清单只从 APPS 登记面派生：装进来的每个程序都先要在那儿有一行，岛不凭空造入口。 */
  island?.setBarMode?.(true);
  const launcher = island?.launcherHost ? createLauncher({
    host: island.launcherHost,
    getApps: () => APPS,
    /* 岛上点中一枚＝开新的一扇，不是「有则唤前」（2026-11-28 用户口径「所有的应用
       都可以多开，不需要设置额外的键」）：快捷键全删（2026-12-11）之后这是唯一的开应用通道，
       唤回已有那几扇归 Dock 钮的 toggleApp，两条各管一件事，点十次就是十扇——
       以前只有 terminal/editor/tui 三行吃 multi 旗，现在门槛没了。 */
    onLaunch: (row) => openApp(row.key, undefined, { fresh: true }),
  }) : null;
  /* 应用排的鼠标通道（2026-11-29 用户「这个按键肯定是被吃掉了」）：Win 族键在 Windows 上
     被 OS 吞，Super+Space 那条按不出来，所以点左上角那枚岛标＝同一条路。2026-12-04 用户
     改判「应用图标只有按下按键或点击左上角那个图标的时候才会弹出来」；2026-12-11 快捷键
     全删之后，点岛标是这一排应用**唯一**的开关——按一下弹出来、再按一下收回去。
     关窗走窗栏右端那颗 ×（wm.js，2026-12-06 补），不再依赖 Super+C；全屏没有点得出的
     入口，所以 Super+Esc 是本轮唯一幸存的壳层键——不拿 F11 冒充壳层的全屏。
     ⚠ /desk/keymap.html 那张填表页还停在删键之前的旧口径，本任务未动它。 */
  island?.setBrandAction?.(() => launcher?.toggleDock());

  /** 换骨：翻 html[data-desk-layout] → 落盘 → 重锚一切几何。
   *  CSS 改的是 surface 的 inset，窗口与图标层都不会自己醒，故：
   *  wm.relayout() 重算最大化/夹取，派一次 resize 让 deskicons.js 重排行位。 */
  function applyLayout(key, { persist = false } = {}) {
    if (!LAYOUTS.some((l) => l.key === key) || key === layout) return;
    layout = key;
    document.documentElement.dataset.deskLayout = key;
    renderDock();
    wm.relayout();
    window.dispatchEvent(new Event('resize'));
    if (persist) store.setItem(LAYOUT_KEY, key);
  }

  /**
   * 开一扇窗（或把已有的唤前）。
   * @param keyOrId  app key（启动器/热键/跨 App 桥）或快照里带序号的实例 id（恢复）
   * @param section  透传给 App 工厂的分区/路径
   * @param opts     { fresh }  fresh=true：即便已有实例也再开一扇（顶部状态栏那一次
   *                点击就是它；跨 App 桥不传，所以 files 点十个文件仍是一扇编辑器）。
   *                2026-11-28 起不再有 multi 白名单——所有登记行都可多开。
   */
  /** 复开某扇窗时临时挂着的「上次那段」：只在这一次 openApp 调用期间有效，
     工厂拿到后经 ctx.resume 交给 App（终端拿去复开标签并挂回会话）。
     用一张表而不是往共享 ctx 上写字段：两扇同类窗同时复开时后者会盖前者。 */
  const resumeSlots = {};

  function openApp(keyOrId, section, { fresh = false } = {}) {
    const key = baseKeyOf(keyOrId);
    const app = key && APP_BY_KEY.get(key);
    if (!app) return;
    if (!appAvailable(app)) {
      openMissingApp(app);
      return;
    }
    /* 独立页形态（external）：不进 wm，直接开一个真浏览器窗口。
       section 对这一形态的含义是「起始路径」，用 query 递过去（git-standalone.js 读）。
       必须在用户手势里调用——弹窗拦截只放行手势触发的 window.open。 */
    if (app.external) {
      const url = app.external + (section ? `?path=${encodeURIComponent(section)}` : '');
      window.open(url, `edesk-${app.key}`,
        `width=${app.width || 1024},height=${app.height || 720}`);
      return;
    }
    /* id 定案三档：
       · 调用方点名的实例 id（terminal-2）→ 原样复开，几何/顺序才对得上那一扇；
       · fresh（顶部状态栏那一次点击）→ 顺延到下一个空号；
       · 其余（热键、跨 App 桥、首开）→ 有则聚焦，无则用裸 key 开首扇。 */
    const wantId = isInstanceId(keyOrId) && !wm.has(keyOrId) ? keyOrId : null;
    const id = wantId || (fresh ? nextInstanceId(app.key) : app.key);
    if (wm.has(id)) {
      if (section) wm.instanceOf(id)?.showSection?.(section);
      wm.focus(id);
      return;
    }
    /* 2026-11-16 用户口径「一个应用，我们不给它标上 ID。所有的全都统一使用自己的
       名字（即使多开）」：标题永远是应用名，不带序号。实例 id（terminal-2）只活在
       模型里，用户看到的每一扇都叫同一个名字。 */
    const label = app.en;
    const r = surface.getBoundingClientRect();
    wm.open({
      id,
      kind: app.key,
      title: label,
      icon: app.icon,
      width: app.width || Math.min(760, Math.max(360, r.width - 96)),
      height: app.height || Math.min(520, Math.max(240, r.height - 96)),
      render: (body) => app.factory(body, {
        ...ctx, winId: id, winLabel: label, resume: resumeSlots[id] || null,
        termMin: app.termMin || null,
      }, section),
    });
  }

  /** 下一个空号：terminal → terminal-2 → terminal-3……
   *  只看 wm（在开的），不看快照记录——已关窗的号可以复用的代价是恢复时少一扇，
   *  比「号越排越大、桌面里全是看不见的空号」划算。 */
  function nextInstanceId(key) {
    if (!wm.has(key)) return key;
    for (let n = 2; n < 100; n += 1) if (!wm.has(`${key}-${n}`)) return `${key}-${n}`;
    return key;
  }

  // 跨 App 桥（批十六）：文件 App 的「打开」按 kind 分流到承接 App（编辑器=批十七）。
  // 桥接方报的都是**基名**：多开之后它们不必知道第几扇，也不许自己派生 id。
  ctx.hasApp = (key) => APP_BY_KEY.has(key);
  ctx.openApp = (key, section) => openApp(key, section);
  ctx.appInstance = (key) => {
    const direct = wm.instanceOf(key);
    if (direct) return direct;
    // 本尊没开、但同 app 的另一扇开着（terminal-2 这类）：递给那一扇，别回 null
    // 让桥接方以为「终端不存在」而白跑一次 openApp。
    const other = wm.ids().find((id) => wm.kindOf(id) === key);
    return other ? wm.instanceOf(other) : null;
  };

  /* ---- 桌面壳的电源菜单：桌面空白右键（deskitems.js）与 ⌘K 面板（launcher.js）
     双双停装后，⏻ 只承担电源这一件事（见 shellSysMenu）。 ---- */
  /* ---- ⏻ 就是电源键（2026-11-16 用户口径「电源键，你为什么要把之前右键菜单全都
     给我加进去？电源键就电源键，右键菜单我们现在是删掉的，因为用不到」）：
     这里只剩关机/重启/休眠三条真电源动作。显示设置、网络设置、全屏、重载、登出
     那一排全部撤出——它们各有自己的家（主题/字号/透明度在主机侧一条命令里改，
     见 ely-settings.js 头注；网络在岛内 WiFi 槽；全屏见 wm.toggleFullscreen，
     浏览器自己的 F11 也算；登出走登录页），不再借电源键还魂成第二张右键菜单。 ---- */
  function shellSysMenu(opener) {
    shellMenu(opener, powerItems(), '电源');
  }
  island?.setPowerMenu?.(shellSysMenu);

  /* 岛内 WiFi 槽不再挂「点开设置网络分区」那条连锁（2026-11-29 设置窗退役）：
     island.js 里没有 opener 就不显「点击打开网络设置」那句提示，槽位退回纯状态显示。 */

  // 顶栏右簇第一格＝系统资源：CPU/内存读数与点击后的资源下拉面板都由
  // island.js 内部渲染，桌面侧不需要注入打开器；电源三项也已被擦出条外，条上不设电源入口。

  /* ---- 应用切换（Dock 钮点击那一条路，2026-12-11 快捷键全删后是唯一的唤回通道）：
     没开＝开，开着但最小化/非焦点＝唤前，正聚焦＝最小化。
     2026-11-15 放开多开后，这一路管的是「同 app 的几扇里挑一扇」——Dock 只负责唤回，
     **新开**归岛标弹出来那一次点击（2026-11-28 用户口径「所有的应用都可以多开，
     不需要设置额外的键」；两条都是一级，谁也不藏谁）。唤回挑带子里最后那一扇：新开的窗总是排在带尾。 ---- */
  function toggleApp(key) {
    const mine = wm.list().filter((w) => wm.kindOf(w.id) === key);
    const act = mine.find((w) => w.active && !w.minimized);
    if (act) wm.minimize(act.id);
    else if (mine.length) wm.focus(mine[mine.length - 1].id);
    else openApp(key);
  }

  /* SAT 自配键这一族 2026-12-11 整块撤下（用户批复「一并撤掉」）：satMap / satWin /
     runSat / loadSat 四个件删净——绑定表读回来也没人按了。后端 backends/sat.py、
     /desk/sat 路由与它的测试按「不做其他扩展」留着，`python -m edesk sat` 从此
     配了不生效（要真生效得另开一单，把某个入口接回 runSat 那条流程）。 */

  /** 缺程序窗：不静默失败，也不藏起入口。告诉用户缺的是哪条命令、怎么装。 */
  function openMissingApp(app) {
    const id = `missing-${app.key}`;
    if (wm.has(id)) {
      wm.focus(id);
      return;
    }
    const cmd = appCommand(app);
    wm.open({
      id,
      kind: 'missing',
      title: app.en,
      icon: app.icon,
      width: 640,
      height: 260,
      render: (body) => body.append(
        h('div.notice.notice--warn', { role: 'status' },
          h('span.notice__sym', {}, SYM.warn),
          h('span.notice__text', {}, `系统 PATH 中找不到 ${cmd}。`)),
        h('div.notice.notice--readonly', {},
          h('span.notice__sym', {}, SYM.normal),
          h('span.notice__text', {},
            '请先安装该程序，或运行安装引导：python3 scripts/install.py。')),
      ),
    });
  }

  /** 问一次「这台机器上哪几款系统命令真敲得出来」：失败＝不动清单，
   *  全按可开处理（宁可多列一枚点开得到安装提示，也不把 Dock 洗空）。 */
  async function loadTools() {
    try {
      const r = await api.deskTools();
      if (r && Array.isArray(r.tools)) machineTools = r.tools;
    } catch { /* 老后端无此路由/未登录：一律当全都可用 */ }
    applyToolFilter();
  }

  /* ---- 任务栏/Dock 槽位（A、B 共用这一批钮）：图标 + 文字标签（标签只在
     布局 A 露脸，B 的竖排 Dock 只显图标），点击 = 打开 / 唤前 / 活动窗再点 = 最小化 */
  for (const app of APPS) {
    dockApps.appendChild(h('button.desk__dock-btn', {
      type: 'button',
      dataset: { app: app.key, tip: app.label },
      attrs: { 'aria-label': `${app.label}（点击切换）` },
      onclick: () => toggleApp(app.key),
    }, icon(app.icon) || app.abbr, h('span.desk__dock-btn-label', {}, app.label)));
  }

  /** 名单到手后刷新应用排；Dock 不筛——缺程序的入口点开就是安装提示。 */
  function applyToolFilter() {
    launcher?.refresh();
  }

  function renderDock() {
    // 应用槽点亮：开窗 = data-open（运行指示），聚焦且未最小化 = data-active
    //（布局 A 用「描边 + 下沉」表达激活，B 用左缘短横 + 抬升）。
    // 一个 app 多开时按基名归类：一颗钮对同 app 的几扇窗只说「有没有/在不在前」。
    const list = wm.list();
    for (const btn of dockApps.children) {
      const mine = list.filter((x) => wm.kindOf(x.id) === btn.dataset.app);
      if (mine.length) btn.dataset.open = 'true';
      else delete btn.dataset.open;
      if (mine.some((x) => x.active && !x.minimized)) btn.dataset.active = 'true';
      else delete btn.dataset.active;
    }
    // S Bar 任务位：岛在两套传统布局下都不挂载，这份喂数照旧（岛本体不改一行）
    // 图标/简称按基名查——多开的那几扇 id 带序号，直查 APPS 表会退成「标题前三字」。
    if (island && island.setTasks) {
      island.setTasks(
        list.map((w) => ({
          id: w.id,
          abbr: APP_BY_KEY.get(baseKeyOf(w.id))?.abbr || String(w.title).slice(0, 3).toUpperCase(),
          icon: APP_BY_KEY.get(baseKeyOf(w.id))?.icon || null,
          title: w.title,
          state: w.minimized ? 'min' : w.active ? 'active' : 'open',
        })),
        (id) => { wm.focus(id); },
      );
    }
  }


  /* ---- 壳层唯一留下的一把键：Super+Esc 全屏 ↔ 退出全屏 ----------------------
     2026-12-11 用户裁决「桌面原有的那些快捷键全都不要了，全部删掉」，批复
     「全删，但全屏留一把」＋SAT「一并撤掉」。九把派生键（Ctrl+Alt+首字母）、裸 Ctrl+T、
     六把弹应用排（Super+Space / Win+Alt / Ctrl+Tab / Ctrl+Fn / 裸 Fn / 裸 Win）、
     Super+C、SAT 查表那一支全部撤下；Ctrl+O 由 overview.js 自己那层一并撤。
     各自的鼠标替身见上面那张键位现状表（launcher.toggleDock、overview.toggle、
     toggleApp、wm.close 都还在，只是改由岛与窗栏上的钮在调）。
     capture + stopPropagation 仍然必须（不是讲究）：终端在 document 的 capture 阶段
     有自己的兜底按键（term.js onFallbackKey），它跑在本文件的 bubble 监听之前——
     焦点在终端里时不抢在 window capture 就永远轮不到壳层。
     键形继续借 comboOf 折名（sat.js）：Win+Esc 折成 'meta+escape'，与后端 sat.py 同一
     口径。这里只用它的折名，不查任何绑定表。 ---- */
  function onHotkey(ev) {
    if (ev.repeat) return;                     // 按住连发：全屏只认第一下
    if (comboOf(ev) !== 'meta+escape') return;
    ev.preventDefault();
    ev.stopPropagation();
    wm.toggleFullscreen();
  }
  window.addEventListener('keydown', onHotkey, true);

  /* ---- 首开：永远一张空桌面 ---- */
  /* ---- 刷新复开（批次「会话恢复」2026-12-11） ------------------------------
     顺序：先按快照把窗一扇扇开回来（带子顺序＝开窗顺序，不必再排一次），再补停泊旗，
     最后把焦点交还给上次那扇。中间任一扇的 App 已下架或本机缺产物就跳过：快照是
     提示不是合同，不猜也不报错。
     终端那一扇的标签清单经 resumeSlots 递进去（见 openApp），挂回由 term-tabs 与
     term.js 负责；壳层不知道也不关心每条会话的生死——那套租约与宽限窗在后端。 */
  function restoreWindows(snap) {
    const saved = Array.isArray(snap?.windows) ? snap.windows : [];
    const opened = [];
    for (const w of saved) {
      const id = typeof w?.id === 'string' ? w.id.slice(0, 64) : '';
      const kind = typeof w?.kind === 'string' ? w.kind.slice(0, 64) : '';
      const key = baseKeyOf(id) || kind;
      const app = key && APP_BY_KEY.get(key);
      if (!id || !app || !appAvailable(app) || wm.has(id)) continue;
      resumeSlots[id] = w.extra && typeof w.extra === 'object' ? w.extra : null;
      try {
        openApp(id);
      } finally {
        delete resumeSlots[id];
      }
      if (wm.has(id)) opened.push({ id, minimized: Boolean(w.minimized) });
    }
    for (const w of opened) { if (w.minimized) wm.minimize(w.id); }
    const focus = typeof snap?.focus === 'string' && wm.has(snap.focus)
      ? snap.focus : (opened.length ? opened[opened.length - 1].id : null);
    if (focus) wm.focus(focus);
    restore.schedule();
    return opened.length;
  }

  async function start() {
    // 布局档位是唯一读回的偏好：几何要按换骨后的工作区重锚一次。
    // 顶部状态栏不再进 S Bar 形态（两套传统布局各自接管时钟/托盘），island.js
    // 本体一字不删，登录页/开屏仍是它的家。
    let savedLayout = null;
    try { savedLayout = await store.getItem(LAYOUT_KEY); } catch { savedLayout = null; }
    applyLayout(savedLayout);
    /* 刷新复开（批次「会话恢复」2026-12-11）：restore.js 判「这次算不算刷新」，
       不算就返回 null 并清掉旧档——新标签与关标签因此都拿到一张干净桌面。
       不再问 /healthz 的 boot_id：服务重启后旧会话在租约到点时被后端杀干净，
       挂回自然失败（term.attached 收不到 → term.js 另开一条），比前端猜进程活没活准。 */
    const snap = restore.readSnapshot();
    if (snap) restoreWindows(snap);
    /* 会话恢复整族删除（2026-12-06 用户口径「彻底不恢复上次会话，不留『恢复上次
       会话』开关，相关持久化恢复逻辑直接去掉」）。旧这一段先问 /healthz 的 boot_id
       判「同一个进程＝整页刷新，窗口照旧留着」，再从 IndexedDB 的 desktop.v1 把上次
       开着的窗一扇扇复开，配上 band.hydrate()（带子顺序 band.model.v1）与
       wm.applySaved()（几何与焦点）。三处真值一起退役，于是进桌面只剩一种结果：
       空桌面——第 5 条「网页端关掉再重进，之前打开的程序还保留着」由此根除。
       顺带省掉 start() 里 /healthz 那一趟往返，首屏少等一个来回。
       「窗口关不掉、进程终止不了」是另一条，交给标题栏的一级直达关闭钮（批次 C）。
       2026-12-11 接回来的是「刷新复开」那一种（见上面 restoreWindows 与 restore.js）：
       不再问 boot_id，也不跨重启——服务端租约到点自己杀干净，挂不回就另开。 */
    renderDock();
    syncEmpty();   // 首开一张空桌：空态旗子不必等任何恢复，直接可信
    // SAT 绑定表那次读回（loadSat）2026-12-11 随快捷键一并撤下，登录首帧少一趟请求。
    loadTools();
  }

  function destroy() {
    for (const fn of unregSnap) { try { fn(); } catch { /* 撤订失败不拦收场 */ } }
    clearInterval(shellClockTimer);
    fx.destroy();
    if (island && island.setSbarMode) island.setSbarMode(false);
    launcher?.destroy();
    island?.setBarMode?.(false);
    for (const id of wm.ids()) wm.close(id);
    wm.destroy();          // 滚动带的全局监听（Alt 键位/resize/减弱动效）跟着撤
    window.removeEventListener('keydown', onHotkey, true);
    if (island && island.setPowerMenu) island.setPowerMenu(null);
    if (island && island.setOverviewOpener) island.setOverviewOpener(null);
    if (overview) { overview.destroy(); overview = null; }   // 键位 capture 监听与浮层一起撤
    host.replaceChildren();
  }

  return { start, destroy, openApp, wm };
}
