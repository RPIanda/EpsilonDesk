---
version: alpha
name: edesk-telex-terminal
description: >-
  eDesk（Lyra 手持电脑上的轻量级 Linux 面板 UI）的设计真理源。
  参照系「Telex & Terminal：电传打字机 × 琥珀磷光终端」。
  硬约束：全局色彩恰好 4 色、字体族 ≤2、直角零圆角、零投影模糊、
  零 CDN 零运行时依赖、墨水屏可读优先。Load-S 开屏与胶囊岛为
  .splash-view / .island 作用域局部调色板例外。token 实现于
  web/css/tokens.css，本文件是其上游契约。
colors:
  primary: "#d4920a"
  on-primary: "#1c1916"
  canvas: "#1c1916"
  ink: "#e8e0d4"
  muted: "#9a8c78"
  hairline: "#9a8c78"
  warning: "#d4920a"
  danger-ink: "#e8e0d4"
  focus-ring: "#d4920a"
  splash-brand-warm: "#E95420"
  splash-brand-cool: "#772953"
  splash-contrast-warm: "#772953"
  splash-contrast-cool: "#E95420"
  splash-white: "#FFFFFF"
  splash-paper: "#e8e0d4"
  splash-ink-crest: "#1c1916"
  splash-hero-crest: "#0746DA"
  splash-hero-blue-violet: "#3E3B97"
  splash-hero-violet: "#772953"
  splash-hero-violet-gradient: "#95497B"
  splash-hero-light-purple: "#B06E93"
  splash-hero-grey: "#9E96A0"
  desk-canvas-light: "#f4f1ea"
  desk-ink-light: "#1c1916"
  desk-accent-light: "#8a5c00"
  desk-muted-light: "#6b5f4f"
  desk-brand-violet: "#772953"
typography:
  display-hero:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 34px
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: -0.01em
  heading-page:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 28px
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: -0.01em
  heading-section:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 22px
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: -0.01em
  nav-item:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 18px
    fontWeight: 400
    lineHeight: 1.6
    letterSpacing: 0px
  body-md:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace, "PingFang SC", "Microsoft YaHei", sans-serif'
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.6
    letterSpacing: 0px
  body-compact:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace, "PingFang SC", "Microsoft YaHei", sans-serif'
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.4
    letterSpacing: 0px
  metric-line:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 14px
    fontWeight: 400
    lineHeight: 2
    letterSpacing: 0px
  label-caps:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 11px
    fontWeight: 400
    lineHeight: 1.6
    letterSpacing: 0.08em
  button-md:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 14px
    fontWeight: 600
    lineHeight: 1
    letterSpacing: 0px
  code-md:
    fontFamily: '"IBM Plex Mono", ui-monospace, "DejaVu Sans Mono", monospace'
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.6
    letterSpacing: 0px
rounded:
  none: 0px
  focus-soft: 1px
  desk-shell: 10px
  desk-window: 16px
  desk-pill: 999px
spacing:
  xxs: 4px
  xs: 8px
  sm: 12px
  md: 16px
  lg: 24px
  xl: 32px
  xxl: 48px
  section: 64px
  page-hero: 96px
components:
  button-primary:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.primary}"
    typography: "{typography.button-md}"
    rounded: "{rounded.none}"
    padding: "12px 16px"
    height: 48px
  button-primary-hover:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.none}"
  button-secondary:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.muted}"
    typography: "{typography.button-md}"
    rounded: "{rounded.none}"
    padding: "8px 12px"
    height: 44px
  button-danger:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.primary}"
    typography: "{typography.button-md}"
    rounded: "{rounded.none}"
    height: 48px
  button-disabled:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.muted}"
    rounded: "{rounded.none}"
    height: 48px
  text-input:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.ink}"
    typography: "{typography.body-md}"
    rounded: "{rounded.none}"
    padding: "8px 0"
    height: 48px
  text-input-focused:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.ink}"
    rounded: "{rounded.none}"
  nav-item-selected:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.primary}"
    typography: "{typography.nav-item}"
    rounded: "{rounded.none}"
    height: 44px
  tab-item-selected:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.primary}"
    typography: "{typography.label-caps}"
    rounded: "{rounded.none}"
    height: 48px
  hero-value:
    textColor: "{colors.primary}"
    typography: "{typography.display-hero}"
  metric-row:
    textColor: "{colors.ink}"
    typography: "{typography.metric-line}"
  panel-heading:
    textColor: "{colors.ink}"
    typography: "{typography.heading-section}"
  notice-warning:
    textColor: "{colors.warning}"
    typography: "{typography.body-md}"
  notice-danger:
    textColor: "{colors.danger-ink}"
    typography: "{typography.body-md}"
  conn-badge:
    textColor: "{colors.muted}"
    typography: "{typography.label-caps}"
  tooltip:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.muted}"
    typography: "{typography.label-caps}"
    rounded: "{rounded.none}"
    padding: "4px 8px"
---

# eDesk 设计规范（DESIGN.md）

> 本文件是 eDesk 全部界面代码（`web/css/`、`web/js/views/`、后续胶囊岛
> island.js）的**视觉真理源**。写任何 HTML/CSS 之前必须先读本文件与
> `MOTION.md`；两文件未覆盖的数值一律**不得凭感觉补全**，先补进本文件并送审。
> 方法框架来自用户 2026-09-19 提供的「DESIGN.md + MOTION.md 双规范」提示词
> （docx 已存档）；其中第三方工具链（getdesign CLI、Framer Motion、GSAP、
> Lottie、Lenis 等）与本项目**零依赖红线冲突，全部不采纳**，只吸收其方法论。

## Overview：这台机器应该"感觉"像什么

- **参照系**：Telex & Terminal —— 电传打字机的纸带格式 + 琥珀磷光 CRT 终端。
  界面是一台"打印出来的仪器"，不是一个"设计出来的网页"。
- **桌面壳修订（2026-09-24 P2，用户拍板）**：进入桌面（`html[data-view="app"]`）
  后参照系扩展为「macOS 玻璃壳 × Linux 魂」——悬浮磨砂顶栏/Dock、圆角窗口、
  柔和投影、像素原野壁纸（splash 幕 E 同款大字作桌面壁纸）；但数据层人格
  不变：等宽、tabular-nums、前缀符号、四色纪律照样说机器话。splash 与登录
  屏维持原深色语境不受本修订影响。
- **运行介质**：Lyra 手持电脑（Linux/WebKitGTK，触屏 + 物理键盘 + D-pad），
  经 L4 远程访问时是手机/平板浏览器；未来可能落到墨水屏。
  一切视觉决策先问：低刷新率、低灰阶、强光环境下还成立吗？
- **信息人格**：数值与状态码说机器话（等宽、tabular-nums、前缀符号），
  给方向不给情绪（错误文案必须附带下一步动作，见 Components · notice）。
- **禁止的观感**：渐变、圆角卡片、投影模糊、emoji、"暂无数据"式空态、
  任何蓝紫 SaaS 默认审美。

## Colors：4 色硬约束与五维状态法

全局恰好 4 色（`tokens.css --c-*`，**冻结，改动需用户裁决**）：

| token | 值 | 角色 | 对底对比度 |
|---|---|---|---|
| `{colors.canvas}` | `#1c1916` | 唯一底色。暖褐深炭，刻意避开假黑 `#0A0A0A` | — |
| `{colors.ink}` | `#e8e0d4` | 主文本、bar 字符 | 13.0:1 (AAA) |
| `{colors.primary}` | `#d4920a` | 强调/活跃/警告/品牌。磷光琥珀。本项目无品牌色相，`primary` 即琥珀强调色（无独立 on-primary 面，hover 反色时以 `{colors.on-primary}` 为字色） | 6.5:1 (AA) |
| `{colors.muted}` | `#9a8c78` | 次级文本、分隔线、离线、禁用、只读 | 5.2:1 (AA) |

**桌面亮色语境的同构四色**（2026-09-24 P2 修订，用户批准；2026-09-26
字色双主题再修订：accent/muted 做成 indigo/aubergine 两档，⌘K 循环，
`localStorage edesk.theme` 持久；仅 `html[data-view="app"]` 作用域
生效，splash/登录仍用上表深色四色——"每个语境恰好 4 色"是原约束的忠实
延伸，不是放宽）：

| token | 值 | 角色 | 对底对比度 |
|---|---|---|---|
| `{colors.desk-canvas-light}` | `#f4f1ea` | 桌面纸底（暖米白，与 ink 同族） | — |
| `{colors.desk-ink-light}` | `#1c1916` | 主文本（原 canvas 值反用） | 15.5:1 (AAA) |
| `{colors.desk-accent-light}` | indigo `#1d4ed8`（缺省）/ aubergine `#772953` | 强调/活跃/警告 | 6.0 / 8.5:1 (AA+) |
| `{colors.desk-muted-light}` | indigo `#5d6a85` / aubergine `#6f5f74` | 次级字 | 4.9 / 5.3:1 (AA) |

**品牌紫流向**（2026-09-24 二修设立 → 2026-09-25 P4 退役）：
`--c-brand: #772953` 原锁死于顶栏 `.brand__name` 一处；P4 用户点名撤除
顶栏 brand 后该 token 已删除，`#772953` 以 aubergine 字色主题档与
hero ramp 阶 3 的身份继续存在（见下方语义档色）。

**没有第 5 种色相。** 成功/危险/离线等语义状态不靠色相，靠
**颜色 × 字重 × 字距 × 边框样式 × 前缀符号** 五维组合区分：

| 状态 | 五维配方 |
|---|---|
| normal | `{colors.ink}` + 400 + `●` |
| active | `{colors.primary}` + 600 + `▶` |
| warn | `{colors.primary}` + 600 + `▲` + letter-spacing `{spacing.xxs}` 档加宽（0.12em） |
| danger | `{colors.danger-ink}` + 600 + **underline**（无 700 字面时用 600+下划线表达"更重"）+ double 边框 + `■` |
| offline | `{colors.muted}` + opacity 0.8~0.9 + dashed 边框 + `○` |
| readonly | `{colors.muted}` + dashed 边框 + `◇` + cursor not-allowed |

前缀符号集中定义于 `tokens.css --sym-*`，JS 与 CSS 共用同一套。

**桌面亮层语义档色**（eDesk 设计规范 v1.0 吸收修订，2026-09-30
用户拍板）：外来规范给了 macOS 红绿蓝（`#FF3B30/#34C759/#007AFF`）等
丰富色板，用户裁决「颜色太丰富，基于原来的五个色阶进行丰富，不要
突出显眼」——色值全部收编进 hero 五档色阶
（`#0746DA→#3E3B97→#772953→#95497B→#B06E93`，`hero-art.mjs
HERO_RAMP`），只新增三枚 token，**只点亮三类点位，禁止铺面**：

| token | 值（ramp 档位） | 点位 | 对纸底对比度 |
|---|---|---|---|
| `{colors.desk-ok}` | `#3e3b97`（阶2 蓝紫） | 已连接/运行中/在线：conn-badge、service-row、bt-card(on)、wifi 信号条、文件夹图标 | 8.2:1 (AA+) |
| `{colors.desk-danger}` | `#6b2148`（阶3 茄紫加深） | 破坏性操作字色与描边：btn--danger、notice--danger、menu__item--danger、metric-row(danger) | 9.6:1 (AAA) |
| `{colors.desk-orchid}` | `#95497b`（阶4 兰紫） | 文件图标分色点缀：图像图标 | 5.3:1 (AA) |

纪律：①仅 `html[data-view="app"]` 作用域生效，深色壳/splash 零接入，
五维配方原样保留（颜色只是第六层冗余提示）；②danger 取阶3加深变体，
与 aubergine 字色主题的 `#772953` 保持可辨深浅距；③ramp 阶1
`#0746DA` 与阶5 `#B06E93` 暂作储备（阶5 对比 3.4:1 不达正文 AA，
只可用于大图形，未来桌面图标容器色板由此五档 ± 纸底调 tint，
待 #107 规划批复）；④规范 v1.0 的等宽禁令、弹窗四件套、IconBox
等结构性条款按其语境另行吸收，不改动本项目 mono 数据层人格。

**局部调色板豁免（红线 8 的既有先例）**：Splash v3.1（六幕像素白闪版）
在 `.splash-view` 作用域自带两套局部色阶——纸底六档墨阶
`--t-f-crest..--t-f-bg`（`#1c1916→#e8e0d4`，服务幕 A 文本兜底、噪点场、
判词行、回落帧；`{colors.splash-paper}` 是幕 A–C 纸底，幕 D 硬切
`{colors.splash-white}` 纯白）与幕 E hero 六档台阶
`{colors.splash-hero-*}`（深蓝→蓝紫→紫罗兰→渐变紫→淡紫→灰，与
`web/desk/js/assets/hero-art.mjs` HERO_RAMP 逐字一致，淡紫 `{colors.splash-hero-light-purple}`
兼 E3 进度条填色）。版本号对比色沿用 `{colors.splash-brand-cool}` /
冷语境换 `{colors.splash-brand-warm}`（20px 属 splash 局部字号豁免）。
胶囊岛沿用 `--c-ink/--c-bg` 反色体系。任何 shell/视图组件引用 splash 色 = 违规。
**桌面壁纸层豁免（2026-09-24 P2，用户批准"原图五色阶"）**：`deskfx.js`
在壁纸 canvas 上以 `{colors.splash-hero-*}` 六档台阶（HERO_RAMP 逐字一致）
绘制像素 EPSILON 大字——splash 素材**原样复用零改绘**，且色阶只允许出现在
壁纸 canvas 上（窗口、顶栏、Dock、岛一律不引用）。这是该色板第二次、也是
最后一次语境扩展。

## Typography：一栈通吃 + 双字重

- **display 与 body 同源** IBM Plex Mono（vendored 子集，零 CDN），仅字重
  区分——这是电传参照系的要求。CJK 逐字回落系统栈（苹方/雅黑/思源），
  字体文件零额外体积。
- **桌面壳双栈分工（2026-09-24 P2 修订，用户批准）**：进入 app 作用域后
  `--font-body` 换挂 `--font-ui`（SF Pro/Segoe UI/system-ui + 苹方/雅黑，
  系统栈零 CDN）——「无衬线给机器壳」；数据层显式回锁等宽（metric-row、
  log-viewer/log-table、slider 视觉、hero-value、code、时钟读数）——
  「等宽给机器话」。字体族计数仍为 mono + UI 两族（+CJK 逐字回落），
  ≤2 硬约束在 app 语境 = 壳与话各一，不增第 3 族。splash/登录不变。
- 数字一律 `font-variant-numeric: tabular-nums`（html 全局已设）。
  指标刷新必须"原地跳字"，不得引起横向抖动。
- 层级只用下表（1.250 比例，基准 14px）；**不允许**表外字号：

| level | 尺寸/字重 | 用途 |
|---|---|---|
| `{typography.display-hero}` | 34/600 | 英雄指标数值（.hero-value） |
| `{typography.heading-page}` | 28/600 | 页面标题（登录卡标题） |
| `{typography.heading-section}` | 22/600 | 区块标题（.panel__title） |
| `{typography.nav-item}` | 18/400 | 侧栏导航项 |
| `{typography.body-md}` | 14/400 lh1.6 | 桌面正文、终端输出 |
| `{typography.body-compact}` | 14/400 lh1.4 | 移动端正文（收紧行高增密度） |
| `{typography.metric-line}` | 14/400 lh2 | 电报行指标条（记忆点） |
| `{typography.label-caps}` | 11/400 ls0.08em | 英文区块标签、微型状态、tooltip |
| `{typography.button-md}` | 14/600 lh1 | 所有按钮 |

## Layout：桌面三段与"重新排版"原则

- 桌面外壳（P2 起）：**全幅桌面表铺底 + 玻璃件悬浮覆盖**。`.desk__surface`
  绝对铺满（含壁纸 canvas z0、窗口 z≥10），顶栏与 Dock 是浮在其上的
  absolute 玻璃条（z2）——窗口可以从玻璃下面滑过去，被 backdrop-filter
  糊出景深。滚动只发生在 `.window__body`（`overflow:auto` + `min-height:0`），
  桌面表本身 `overflow:hidden`，body 不滚。旧的 12col 侧栏+主区网格随
  四视图导航一起退役（2026-09-24 桌面壳 P1）。
- **顶栏内容只有两件**：brand 药丸 + 居中时钟。用户批注（2026-09-24 三修）
  把右端"重新登录/连接/用户/退出"整组撤下——状态与操作一律收进 ⌘K 启动器，
  顶栏不留按钮。胶囊岛（fixed 右上 z15）不再需要让位：顶栏右端本就空着，
  岛直接压在玻璃角上，跟 macOS 控制中心同一个关系。
- **WM 内缩量（insets）**：拖移钳制与最大化以顶栏实测高+18、Dock 实测高+24
  为上下内缩（`getInsets()` 回调，wm.js），标题栏永不被玻璃件盖住；最大化是
  JS 算好的几何，CSS 只负责把最大化窗压成直角，不再 `inset:0 !important`。
- 高度单位：外壳 `100svh`，滚动容器语义 `100dvh`，**禁用 `100vh`**
  （地址栏显隐会跳动）。safe-area 避让一律 `max(env(...), 8px)` 兜底
  （顶栏/底 Dock 已挂）。
- Android 竖屏是**重新排版**，不是等比缩小：窗口铺满桌面表、只见活动窗、
  Dock 运行项缩为符号、指标 bar 缩短 20→14 字符（JS 读
  `--bar-chars-compact`）。触发 `<html data-viewport="compact">`
  （adapt.js）+ `max-width:39.9375rem` 双保险。
- 超宽横屏（`min-aspect-ratio:2/1`，如 DevTerm 1280×480）与极矮
  （`max-height:25rem`）：窗口正文留白与 Dock/顶栏各压缩一档。
- 间距只用 4/8 基数刻度（frontmatter `spacing`），**禁 magic number**。

## Elevation & Depth：零阴影，两种材质

层级表达**禁止 box-shadow blur**（墨水屏低灰阶下糊成脏块；胶囊岛起
一律用 1px 描边环——收起 7%、hover/展开 13% 白色描边，Omarchy 手法）。
允许的深度线索只有两种材质，且各自使用面锁死：

1. **磷光扩散** `--bloom-accent`：`0 0 4px rgba(212,146,10,.15)`，
   仅限品牌名与英雄数值；强化档 `.15→.3` 只作 200ms 用户触发反馈。
   透明度上限 15%，不许加大。
2. **骑缝线** `1px dashed var(--c-muted)`：电传纸带进纸孔边缘——
   日志区左边框、空状态左边框（内容视图内，P2 起在 app 语境自动换算为
   `--perforation` 亮色档）。窗口 titlebar 底边、Dock 分组分隔、⌘K
   输入框底边在 P1 曾挂此 token，P2 玻璃化后一律改 `--hairline`
   （8% 墨色细线）——骑缝线的玻璃面使用面清零，材质计数仍 ≤2/语境。

除此之外背景不许出现任何装饰（无 blob、无渐变、无纹理图）。

**玻璃材质登记（2026-09-24 P2 修订，用户批准；深色语境仍守上文全文）**：
app 语境（桌面壳 + 其上的模态/启动器遮罩）新增第三材质「磨砂玻璃」，
参数锁死为一组 token：`--glass-bg .38 / --glass-bg-strong .66 /
--glass-blur blur(28px) saturate(1.9) / --glass-edge 1px 白描边 .72`
（二修：.62 白在纸底上糊成"实心白"不似玻璃，透明度拉高；三修：blur 与
边缘反光再加一档，并给 `--shadow-glass` 补一条 `inset 0 1px 0 白 .5` 内缘
高光——玻璃的"感觉"靠 blur 深度 + 边缘/内缘两道反光，用户批注），
配套阴影三档 `--shadow-glass`（贴层）/ `--shadow-lift`（浮起，窗口/静息）/
`--shadow-float`（托底，活动窗/模态/启动器盒）。使用面 = 顶栏、Dock、
窗口 titlebar 半透条、模态盒、⌘K 盒与其 veil（veil 用 `rgba(28,25,22,.28)
+ blur(6px)`）；**内容视图（.window__body 以内）禁用玻璃与阴影**。
**全幅磨砂纱 `.desk__surface::before`（二修，用户点名"整个背景前面要有一层
磨砂玻璃挡着，透明度很高"）**：`--desk-veil-bg rgba(255,255,255,.10) +
--desk-veil-blur blur(12px) saturate(1.5)`，z5 垫在壁纸之上、窗口之下——
像素原野隔纱成雾，窗口浮在纱上保持锐利；compact 档整层撤除（掌机省全屏
backdrop-filter）。不支持 backdrop-filter 时 `@supports` 降级为高不透明
实色，层级感只靠阴影。文字清晰度红线：玻璃上的文字一律实色（ink/muted），
磷光扩散不进玻璃层。

## Shapes：直角二元论

- 一切内容容器与控件 `rounded.none = 0px`（打印纸与字符网格的几何）。
- 唯一例外：`:focus-visible` outline 允许 `rounded.focus-soft = 1px` 柔化锯齿。
- 胶囊岛是既定豁免：收起态 pill 全圆角、展开面板 20px——**只此一处**，
  不得蔓延（见 Known Gaps 的 e-ink 待议项）。
- **桌面壳圆角豁免（2026-09-24 P2，用户批准）**：app 语境的外壳构件改用
  柔和圆角三档——`{rounded.desk-window} = 16px`（窗口/顶栏/Dock 内按钮列外
  的一切玻璃板与模态盒）、`{rounded.desk-shell} = 10px`（app 作用域
  `--radius`，按钮等控件）、`{rounded.desk-pill} = 999px`（Dock 胶囊、
  时钟胶囊、brand 药丸、运行项 chips）。窗口体 `overflow:hidden` 裁圆，
  但**窗口内容（.window__body 以内的表格、指标、日志）仍是直角**——
  圆角属于"壳"，直角属于"话"。最大化与 compact 档压回 0。

## Components

（frontmatter 各条目 ↔ 实现类名；边框/outline 等细节在此节，不入 frontmatter。）

- **button-primary**（`.btn`）：2px 实框琥珀描边、透底。hover/active 沿革：
  曾「墨底纸字反色」（2026-09-26 裁决），**批廿一② 用户再裁决
  （2026-09-30「反成黑色太难看，全局换米白」）改米白底深炭字**：
  `--hover-cream`（亮语境=纸白 `{colors.desk-canvas-light}`，暗语境=羊皮纸白）
  + `--hover-cream-ink` 字 + 1px 内细边 + ≤8px 轻投影——亮语境米白与纸同色，
  抬升感全靠边影，不加第 5 色。launcher 行走位/菜单行同款配方。
  米白态下的键盘焦点仍须可见：内环反色 outline + 外环琥珀 halo
  （`--focus-ring-invert` + `--focus-halo`）。
  变体只有 `--sm/--block/--danger/--readonly` 四种，不许新造。
  触控目标 = border-box：min 48×48（次级 44），2px 边框计入热区。
- **button-danger**（`.btn--danger`）：3px **double** 边框表达"关键操作"，
  颜色不变——危险感来自线型，不来自红色。
- **text-input**（`.field .input`）：下划线输入框，2px `{colors.muted}`
  底边，focus 换 `{colors.primary}`（120ms）。无盒式圆角、无背景填充。
  label 永远存在（`.field__label`，label-caps），placeholder 不得替代 label。
- **metric-row**（记忆点组件）：`LABEL(4) SPACE BAR(20/14) SPACE VALUE
  右对齐 SPACE SYM SPACE EXTRA`；bar 用 `█` 已用 + `░` 空闲，
  `white-space: pre` + 固定列宽 + tabular-nums 保证原地刷新。
  五种 data-state 按 Colors 节配方切换；danger 附加左侧 double 边框。
- **hero-value**：34px 琥珀 + 磷光扩散，一屏至多一个（页面主读数）。
- **service-row / nav / tabbar**：行高 ≥48px；选中态统一 =
  `{colors.primary}` + 600 字重 + 指示边（nav 左边框 / tab 上边框）+
  nav 前缀 `>`。禁用态 opacity .5~.6 + not-allowed，不加新颜色。
- **notice 族**：左边框 2px currentColor；warn/danger/offline/readonly
  变体按五维配方。danger 用 double 左边框 + 下划线文本。
- **conn-badge**：`●`（online，2s 呼吸脉冲）/ `○`（断开）。
- **slider**：视觉是文本 `[────●────]`，交互叠加透明原生 `<input type=range>`
  （键盘与读屏免费获得）。48px 触控高。
- **tooltip**（`[data-tip]`）：只服务只读权限解释等辅助说明；
  hover 与 focus-visible 双触发；不进触控路径（用 (hover:hover) 包裹）。
- **登录屏**（2026-09-24 二修，用户拍板「做成跟传统 Linux 桌面一样的登录界面」）：
  GDM3 复刻——无卡片底板，整列居中浮于模糊壁纸上（垂直中心上移 40px）；
  96px 头像 = 用户提供的像素浣熊 JPG（`web/vendor/raccoon-pixel-avatar.jpg`，
  2026-09-24 三修换下早期矢量图标；素材原样直用零改绘）。头像外形为**圆角
  方卡**（24px 圆角 + 2px 白环）而非正圆：方形不透明 JPG 的横构图主体塞进
  正圆必留一伤（cover 裁左右 / contain 露方边），圆角方卡零裁切零缝边；
  用户名**直显**（记住上次
  登录名于 localStorage，键 `edesk.user`，只存名字无口令；点击可换人，
  Enter 跳密码框）；密码 = 玻璃胶囊（`rgba(0,0,0,.38)` + `blur(16px)`，
  999px 全圆角，focus 时 accent 描边 + 2px 外发光）；显隐用**纯 CSS 眼睛**
  （明文态加斜划线）；登录键 = 白圆「→」。**玻璃拟态豁免面 = 登录屏 +
  桌面壳（P2 起）**，内容视图仍执行「材质锁死、直角、无阴影」；
  error 不破四色：▲ + ±8px 抖动
  （--dur-value，重放=删属性+回流+回加）；success 整列淡出 200ms。
  dockbar（胶囊岛）与背景层不受本条目影响。
- **桌面壳**（P1 2026-09-24 搭建，同日 P2 视觉大改「macOS 玻璃壳 × 像素原野」，
  `docs/design/2026-09-24-desktop-shell-p1.md`）：三段结构 = 悬浮玻璃顶栏 │
  桌面表（`.desk__surface`：壁纸 canvas + 窗口）│ 悬浮玻璃 Dock。**定位是桌面，
  不是管理面板的 Tab 栏**。
  - **像素原野壁纸**（`deskfx.js`，用户批准的需求原话直译）：一块铺满桌面表的
    `<canvas>`（`.desk__fx`，z0，`pointer-events:none`，`aria-hidden`）——
    ① 静态层：居中像素 EPSILON 大字（`hero-art.mjs` HERO_ART 81×13 /
    HERO_RAMP 六档**原样复用**，行→台阶 `floor(i*6/13)` 与 splash 幕 E
    同规则；字宽 ≤90% 屏宽，格边 4~16px 吸附网格）。二修（用户批注）：
    **1px 静态格线撤除**——"切分线太显眼"，格子只在鼠标点亮时存在；
    ② 鼠标像素场：光标在**壁纸上**移动时，「方框(Chebyshev R=5) ∪ 十字臂」
    影响区内格子被点亮——逐格哈希打散（密度 .62，松散不成实心块），
    纸面格向墨色压暗（无边框实心方格），扫过大字时字面格**反色**：
    深色档（蓝/靛/紫/渐变紫）向浅白转、浅色档（淡紫/灰）向深紫转
    ——用户原话"深蓝就会显示浅蓝……把它反过来"，禁再压黑；
    ③ 环境微跳：光标邻域每拍点亮 3~6 格、寿命两拍、α≤.09——是"活"不是"闹"。
    窗口上的操作**完全不触发**（`ev.target !== surface` 即忽略）。
    性能闸门：静态层预烘焙离屏、每帧只 drawImage + 邻域 ~49 格（三修半径
    3 格）、空闲 1.2s 停 rAF、dpr ≤1.5、`document.hidden` 停摆、
    reduced-motion 只留静态层。
  - **窗口**（`.window`，P2 玻璃化）：16px 圆角（体 `overflow:hidden` 裁圆，
    内容仍直角）、1px `rgba(28,25,22,.12)` 描边、`--shadow-lift`，活动窗升
    `--shadow-float`；titlebar = 半透明白条（`rgba(255,255,255,.5)` +
    `--hairline` 底边）高 40px（wm `BAR_H` 与 CSS 同值互锁）；三键为
    **单色圆形钮**（批九：lucide 图标 13px，缺片回退等宽字符 ─ □ ×，
    hover `--hover-veil` 淡底、close 稍重 14% ink——**明令禁止 macOS
    红黄绿交通灯**，Linux 魂条款）。最小化只切 `visibility/opacity`——DOM、
    视图实例、1Hz 数据订阅全存活；**最大化**（批廿一③，用户裁决
    2026-09-30）= 铺满整块屏幕：顶缘到 y=0、标题栏直接垫在顶部状态栏正后方
    （岛永远浮在最上，macOS 刘海压标题栏语法），底缘盖住 Dock——旧
    「顶栏下、Dock 上」避让作废；默认开窗尺寸不动（勿全屏）。CSS 只把
    最大化窗压回直角去描边。
  - **顶栏**（`.desk__panel`，P2）：悬浮玻璃条（顶 10px + safe-area，
    16px 圆角，`--glass-bg` + `blur(28px) saturate(1.9)` + `--glass-edge`
    + `--shadow-glass`〔含内缘高光 inset〕）＝ **只有 brand 药丸 + 居中时钟
    两件**（三修 2026-09-24：右端重新登录/连接/用户/退出整组撤下，状态与
    操作只住 ⌘K；胶囊岛直接压顶栏右角，不再做让位）。brand 字色 =
    `--c-brand` 深紫（二修，用户点名）。时钟胶囊**绝对定位钉在顶栏
    几何中心**（二修：flex 流内居中会被两端不等宽挤偏——用户批注"不居中"）：
    日期 11px muted + 读数 15px **等宽** 600（`HH:MM`，app 语境唯一的等宽
    外壳件——读数即数据），胶囊内 align-items:center 竖向对齐。
  - **动态几何豁免口径**（红线「JS 零内联样式」的边界，与胶囊岛进度条、
    dashboard `--row-i` 同族）：窗口拖移/缩放产生的 `left/top/width/height`
    与 `zIndex` 是**用户摆出的数据/实测的布局量**，
    属状态不属样式；静态外观（颜色/边框/字号/动效）一律留在样式表。
    除上述几条外，JS 不得写任何 style 属性。
  - **层序（stacking）**：桌面表自造层叠上下文（`z-index:1`），内部
    壁纸(0) < 磨砂纱(5) < 眩光遮罩(6) < 窗口(≥10 计数器)——桌面图标等
    未来表面对象从 z6 之后领号；外壳层级：面板/Dock(2) < 胶囊岛(15，
    S Bar 态 16——最大化窗标题栏垫在岛后，批廿一③) < toast(17) <
    ⌘K 启动器(18) < 模态(20)。窗口永远滑不过玻璃件。
  - **眩光遮罩（Dimming Overlay，P3；批廿一① 细化为四档）**：桌面表
    `::after` 纯黑半透纱（z6、`pointer-events:none`），压壁纸与磨砂纱
    之上、一切窗口/玻璃件之下——降屏幕强光。档位 = surface 的
    `data-dim` 直写百分比（**关/20/28/35 四档**，设置「桌面」分区下拉
    选择，`--desk-dim-1/2/3` token 定透明度），localStorage
    `edesk.dim` 存同一个数（白名单内）；切换是用户触发反馈，
    200ms 淡入淡出。
  - **Dock**（`.desk__dock`，P2）：悬浮居中胶囊玻璃岛（16px 圆角、
    离底 16px+safe-area、同套 glass token + `--shadow-glass`）＝ 应用槽
    （四 App：设置/文件/终端/编辑器——**lucide 图标钮**（批九 #57，缺片时
    JS 回退英文三字母纹样 SET/FIL/TRM/EDI，图标必须走文本零依赖的纪律不变；
    hover 抬 2px + `--hover-veil` 淡圆底）＋ 细线分隔（`--hairline`）
    ＋ ⌘K 按钮。运行指示（2026-09-26 六修 + 批九 #67）：已开窗图标下
    3×3 实心圆点（静息 ink / 活动 accent——macOS 黑点语法单色化），
    hover 拉成 22×1 极细发丝线；指示条挂 `::before`、`::after` 归还
    tooltip（同伪元素双规则会互相漏属性——历轮「太粗」病根）。
    **运行列表胶囊 chip 已退役**（2026-09-26 用户批注：运行窗只以图标下
    圆点指示，Dock 内不再重复显示；窗口切换收进图标点击与 S Bar 任务位，
    点活动窗图标 = 最小化）。触控目标走 `--hit-sm`。中文名只活在
    tooltip/⌘K 启动器/无障碍标签里。
  - **⌘K 启动器**（P2 Spotlight 化）：veil = `rgba(28,25,22,.28)` +
    `blur(6px)`，盒 = `--glass-bg-strong` + blur + `--shadow-float` 16px
    圆角；输入行 `--hairline` 底边；选中行 = 米白底深炭字（批廿一② 裁决，
    原「ink/bg 反色」作废，与 `.menu__item` 同配方，不加第 5 色）；
    ↑↓/Enter/Esc 与指针行为一致；条目（批二十②，用户裁决只列 App 且去
    「打开」前缀；设置子分区/眩光遮罩/字色主题已并入设置 App 不再罗列）
    ＝ 设置/文件/终端 三项 +（只读会话时）重新登录解锁写入 + 退出登录 +
    重载页面 + 全屏切换。编辑器不进启动器——唯一入口是文件 App 点文本文件。
  - **模态/确认框**（`components.css` app 作用域条目）：同款玻璃盒
    （`--glass-bg-strong` + 16px 圆角 + `--shadow-float`）配同款 veil。
  - **会话持久化**：IndexedDB（库 `edesk`/表 `state`/键 `desktop.v1`）
    只存窗口布局 `{id,x,y,w,h,state,z}` + 焦点——**零权限信息**（CSRF 仍
    只活内存，红线不变）；布局活过 logout（真桌面不因退出丢窗口位置）。
    IDB 损坏时回退内存 Map。
  - **刷新免重登**（三修，用户拍板）：boot 先探 `GET /me`——cookie 有效
    即 `POST /session/renew` 原地换发新 CSRF（旧令牌作废，写能力恢复）后
    **直接进桌面、不重放开屏**；开屏六幕只在未登录时完整播。renew 失败
    退回「可读不可写」旧降级，⌘K「重新登录解锁写入」为兜底入口。
    安全口径见主规格 §12.1 第 3 层例外。
  - **compact 档**（`data-viewport="compact"`）：窗口强制铺满桌面表
    （`!important` 压过内联几何）、非活动窗隐藏、缩放手柄与最大化钮收掉、
    运行列表只留符号——是「重新排版」不是等比缩小。
  - 动效登记见 MOTION.md §三「桌面壳」档。
- **Editor App**（批二十④ 立项，用户拍板 2026-09-30「窗口保持悬浮」860×560；
  批二十⑥ 参考图改造；批廿二 会话持久化 + MD/docx 渲染预览）：系统级文本
  编辑器，**唯一入口是文件 App 点文本文件**（不进 ⌘K 启动器，用户批二十③
  原话点名启动器只列 设置/文件/终端）。
  - **结构**：菜单行 grid 三格「空 │ 菜单组居中 │ 工具组靠右」——
    文件/编辑/查看 三张真菜单（`.menu` 家族下拉）+ Markdown 片段工具栏；
    其下 = 页签栏 + 左 Neo-tree 文件树 + 编辑/预览区。
  - **文件树诚实口径**（批廿二收尾修订，用户嫌格式太少）：树列**目录 +
    一切非图片文件**（含 `.docx`）——未知后缀由后端打开时按字节嗅探定夺：
    能解出文本就真能编辑，解不出诚实 415 婉拒，不演半份内容；图片/坏链
    不进树（编辑器画不了图）。docx 节点用 `file` 图标与文本的 `file-text`
    区分。
  - **MD 渲染预览**（批廿二⑤）：`.md` 打开即默认渲染态；预览开关是
    **per-doc** 页签级状态（`pv`），各页签源码/渲染互不串台；渲染走
    md.js，铁律与全站一致——一切文本 `textContent`，零 innerHTML。
  - **docx 只读蒸馏预览**（批廿二⑥，用户批复「做」）：`GET /api/v1/fs/docx`
    后端解 `word/document.xml`，只回结构 JSON——blocks
    `{t:'h/p/ul/table'}` × runs `{s,b?,i?,k?,a?}`/`{img:1}`；**原始字节
    不出盘**（「取回红线」不松动：无 `/fs/raw`、无取回钮，永久缺席）。
    安全面：外链白名单 `^(https?:|mailto:)` 后端过滤 + docx.js 双保险复检；
    `w:del` 修订痕迹丢弃；图片只给占位文本不内嵌。体积闸门 16MiB 文件 /
    8MiB XML / 4000 块，超限诚实报 413/截断提示。只读页签：eye 源码钮
    disabled（没有源码可编辑）、保存/Ctrl+S/查找/全选全部守卫并转 toast
    提示。
  - **会话持久化**（批廿二①，用户点名 2026-10-01「刷新别丢会话」）：
    IndexedDB（库 `edesk`/表 `state`）新增键 **`editor.v1`** =
    页签（路径+名字+草稿 text/text0/base/isNew/pv）+ active + selDir +
    preview——**用途白名单据此扩展登记，零凭据**（只有文本缓冲与路径，
    CSRF 仍只活内存红线不变）。文本草稿即真值，恢复不回读磁盘（用户的
    未保存改动正是与磁盘的差异）；docx 页签只存壳，恢复重走 openPath
    回读磁盘（磁盘即真值）。400ms 去抖 + unload flush；IDB 不可用回退
    内存，不阻塞编辑。
  - **去大蓝框**（批廿二，用户报障「点击编辑框出现大蓝色框」）：编辑区连续打字时浏览器默认 focus 大蓝框刺眼，
    `.editor__text:focus-visible { outline: none }` 豁免；豁免只此一处——
    编辑器其余控件（菜单/工具钮/页签/树行）照旧全局 `--focus-ring` 配方，
    键盘可见性不打折。
- **toast（系统级通知浮层）**（批廿一④，2026-09-30 用户裁决「一些状态用
  系统级弹窗提示更优雅」，参照用户 Windows toast 截图；toast.js 建卡）：
  右上堆栈（顶部状态栏居中占顶、右上是空位），z17 = 岛之上、启动器/模态之下；
  壳 = `--c-bg` + `--border-thin` + `--radius` + `--shadow-lift`（不加新
  颜色）；体 = 符号 + 文本 + 关闭 ×。kind 五档沿用五维配方：
  ok/warn/danger/offline 符号色走 `--c-ok/--c-accent/--c-danger/--c-muted`，
  **hint = 淡灰无影、2s 自动收**（批廿一返修：误操作提示一律转 hint，
  不打断不施压）。进/出各 180ms（与 toast.js CLOSE_MS 互锁）。

## Motion

全部动效契约（缓动命名、时长阶梯、Splash v3.1 六幕时间轴、降级矩阵）见
**MOTION.md**——与本文件同级、同样具有约束力。要点摘录：
时长只有 120/150/200（状态反馈）、500~600（入场）、10000（splash 总预算）
三档体系；入场禁 linear；非用户触发动画全项目预算 ≤2 处
（stagger 入场 + 连接脉冲），splash 整体按 1 处内容承载豁免。

## Do's and Don'ts

**Do**
- 一切颜色/字号/间距/圆角/动效引用 token；本文件没有的值 → 先补文件再写代码。
- 每个 `:hover` 规则包进 `@media (hover: hover)`（防触控粘滞）。
- 语义状态用五维组合，符号+边框先于颜色。
- 空状态给方向（含可执行命令，`code` 琥珀高亮），如
  `尚无保存的网络 —— 手机连接热点 edesk-setup 开始配网`。
- 只动画 `transform` / `opacity` / `clip-path`；layout 属性动画一律禁止。

**Don't**
- 禁止臆造样式：不用本文件未定义的色值、字体、圆角、间距。
- 禁止浏览器默认样式残留（默认按钮、列表 marker、range 外观均已显式重置）。
- 禁止硬编码 hex（`splash.css` 的 Splash 局部变量层——六档墨阶 + hero
  六档台阶——除外，且仅限该文件，并与 `hero-art.mjs` HERO_RAMP 逐字互锁）。
- 禁止给 项目图标矢量加渐变或改绘（官方素材严格参照，红线）。
- 禁止第 5 色相、禁止 blur 阴影、禁止万物圆角、禁止 emoji 当图标。
  **语境锁死（P2 修订）**：blur/柔和阴影/圆角三件套只许出现在
  ①登录屏玻璃件、②桌面壳（顶栏/Dock/窗框/模态/启动器及其 veil）、
  ③splash canvas 内容层；内容视图（`.window__body` 以内）依旧无 blur、
  无阴影、直角。越界 = 违规。
- 禁止引入任何运行时动画库（Framer/GSAP/Lottie/Anime/lenis 全部不适用）。
- 禁止把 splash 色板漏进 shell 组件，或把 shell 的 4 色当 splash 全部
  素材的依据（幕 A/E 是纸白浅底，墨阶与 hero 台阶都按浅底定值）。
  唯一例外：桌面壁纸 canvas 的 hero 大字（Colors 节"桌面壁纸层豁免"）。

## Accessibility Contract

- 对比度门槛：正文 ≥4.5:1、大字号 ≥3:1；现行三色 13.0/6.5/5.2 全部达标；
  桌面亮语境三色 15.5/5.15/5.52 全部达标（玻璃底 .62/.80 白叠纸底后仍 ≥AA，
  已按 composite 实底复算）。新增配色必须先算对比再进文件。
- 键盘焦点永远可见：`:focus-visible` 2px 琥珀 outline + 2px offset；
  反色/米白 hover 面上用双环配方（批廿一② 后米白态同款，`--focus-halo`
  保外环）；D-pad 焦点序是产品功能（岛→表单 Tab 序不变）。
  **唯一豁免**：编辑器编辑区 `.editor__text`（批廿二去大蓝框——连续打字
  时鼠标焦点无需蓝框），豁免只此一处，编辑器其余控件照旧。
- 颜色不作为唯一信息通道：状态符号 `●▶▲■○◇` 与边框线型承担冗余。
- `prefers-reduced-motion: reduce`：tokens.css 全局熔断动画；
  splash 直达终帧且**不撤下**（终帧兼任发布指示器与 L1 就绪探针）。
- 表单：label 常显；错误 = `▲` + 琥珀 + 600 字重，写在字段旁而非仅 toast；
  锁定倒计时用岛下方进度条呈现，不打断键盘操作者。
- 触控：主目标 48px、次级 44px；hover-only 信息在触屏上必须有等价入口。

## Token ↔ 代码映射

| 规范 | 实现 |
|---|---|
| frontmatter `colors` | `tokens.css --c-bg/--c-ink/--c-accent/--c-muted`；splash 四色在 `css/splash.css` `.splash-view` 作用域 `--t-*` 两级变量（语义层→主题层，为 e-ink 一键换层预留） |
| `typography.*` | `--text-xs…--text-2xl`、`--fw-*`、`--ls-*`、`--lh-*`、`--font-mono/--font-cjk/--font-body`、`--font-ui`（P2 桌面壳无衬线栈） |
| `spacing.*` | `--sp-1…--sp-24` |
| `rounded.*` | `--radius` / `--radius-focus`；P2：`--radius-window(16px)` / `--radius-pill(999px)`（app 作用域 `--radius` 覆为 10px） |
| 材质 | `--bloom-accent(-strong)` / `--perforation`；P2 桌面壳玻璃组：`--glass-bg(-strong)/--glass-blur/--glass-edge/--shadow-{glass,lift,float}/--hairline/--hover-veil`（均定义于 `tokens.css` `html[data-view="app"]` 层）；批廿一② 米白 hover 组：`--hover-cream`（亮语境=纸白 `#f4f1ea`）/`--hover-cream-ink`；批廿一① 遮罩组：`--desk-dim-1/2/3` |
| 边框 | `--border-thin/--border-accent/--border-dashed/--border-double` |
| 焦点 | `--focus-ring/--focus-offset/--focus-ring-invert/--focus-halo` |
| 动效 | `--dur-fast/--dur-value/--dur-flip/--ease-out/--ease-inout/--stagger-*`（详见 MOTION.md） |
| 布局 | `--sidebar-w/--header-h/--tabbar-h/--hit-min/--hit-sm/--bar-chars*/--grid-cols*` |
| 状态符号 | `--sym-normal/active/warn/danger/offline/readonly` |

## Known Gaps / Open Design Decisions

- [ ] **胶囊岛未实现**（F2）：pill 36px 高、展开 320×auto、180ms
  `cubic-bezier(0.32,0.72,0,1)` 已在设计文档定案，但实现落地后须把
  `.island` 局部变量表回填本文件 Components 节 —— `needs-design-decision`: 岛的
  1px 描边环在亮语境下用 ink 还是 accent。
- [ ] **e-ink 主题**：主题层已按两级变量预留，但 4 灰档下
  opacity 叠色策略（bar-empty 0.5、disabled 0.5）需要实测定值 ——
  `needs-design-decision`。
- [x] **浅色语境**：已裁决落地（2026-09-24 P2）——整套亮色四色只挂在
  `html[data-view="app"]` 作用域（见 Colors 节），splash/登录保持深色；
  e-ink 下玻璃自动 `@supports`/语境降级仍是待议延伸项（并入上方 e-ink 条）。
- [ ] **700 字重**：现用 600+underline 代理；若 IBM Plex Mono 子集补 700
  字面，需回改本表 —— 低优先级。
