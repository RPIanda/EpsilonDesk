# eDesk 全局窗口 CSS 规范

版本：2026-09-27（全覆盖对账）｜ 状态：生效 ｜ 来源：设计稿 v2 §2 + 三轮批复 CSS 硬约束 + 四轮批复 W-8 + 全覆盖批复（W-0）
本规范是「条款 → token/类名」的成文映射：**追认既有纪律为主，缺项按最小步补齐**。
任何新 App 窗开工前必须先对照本表；与本表冲突的写法一律不得入库。

## W-0 总纲（三轮批复硬约束）

**任何 App 的组件配色与交互态，只能从 CSS 层获取**——即 tokens.css 的 `--*` 变量
与本规范登记的类名。App 的 JS 与 App 自带的样式块不得：

- 自建一套颜色（新 hex/rgb/hsl 字面量，豁免见 W-1.3）；
- 自造按钮/菜单/notice/行列表外观（必须复用登记类名）；
- 用内联 `style` 表达配色或状态（内联只许承载"数据"，见 W-1.3）。

违反 W-0 的组件在验收时直接打回，不做「好看就行」的豁免。

**全覆盖纪律（2026-09-27 用户批复追加）**：全局 CSS 是可以直接更换并全局生效的
唯一样式层——**每一个元素都必须在全局有自己的登记样式**（tokens.css/布局/组件/
桌面壳四册之一）。查无登记的新元素，就地补进全局层对应文件，绝不允许：
- 在 App JS 里临时造一个只有自己能渲染的类名（CSS 无规则的游离选择器）；
- 用 `element.style.xxx = ...` 就地表达外观（豁免清单 W-1.3 只承载数据）；
- 靠浏览器默认样式裸奔（如新生成的 `a/button/pre` 不入册就上屏）。

每新增一个 App/组件，验收时须做一次「类名 → CSS 规则」双向对账：
JS 出现的每个类名在全局 CSS 有定义，全局 CSS 定义的组件类有使用方。

## W-1 令牌纪律

### W-1.1 唯一真源

| 层 | 文件 | 职责 |
|---|---|---|
| token | `css/tokens.css` | 四色（bg/ink/accent/muted）、字号阶、间距阶、边框、圆角、焦点环、动效时长、语义符号。**组件文件禁止新增裸数值** |
| 外壳布局 | `css/layout.css` | 视图切换、网格、响应式压缩档 |
| 组件 | `css/components.css` | 按钮/输入/电传行/notice/模态/各 App 组件 |
| 桌面壳 | `css/desktop.css` | 窗口、Dock、⌘K 启动器、壁纸层 |

### W-1.2 四色与双主题

- 色彩恰好 4 个角色：`--c-bg` 纸 / `--c-ink` 墨 / `--c-accent` 强调 / `--c-muted` 次级。
  语义状态用**五维区分**（明度阶梯 + 字重 + 边框样式 + 前缀符号 + 字距），不引入新色相。
- 桌面壳（`html[data-view="app"]`）为亮纸层，字色主题二档：
  `indigo`（缺省深蓝）/ `aubergine`（乌班图深紫），只换 `--c-accent/--c-muted/--bloom-*`，
  背景/玻璃/圆角骨架不动。**任何组件不得写死具体 accent 值**，永远走变量，
  保证 ⌘K 切主题时全壳跟色。

### W-1.3 内联样式豁免清单（固定，不扩；批册⑨ 定稿 1–5 原样＋新增 6–7 两条测量项）

1. 窗口几何：`left/top/width/height`（wm 数据，不是样式）；
2. `--row-i`（stagger 行序变量）；
3. 既有电池条 `fill.style.width`（百分比数据位）；
4. `.menu` 浮层定位 `left/top`（W-8，点击点坐标 = 数据）；
5. 终端游标 `--cur-x/--cur-y`（批十五，字符格坐标 = 数据；色形全在 `.term__cur` CSS）。
6. Media 现量几何 `--ring-cx/--bar-w/--disc-cx/--disc-cy/--disc-d`（批册⑨，规范 §1.1 环几何合同 v2）：
   这**测量结果**不是设计值——`resize()` 从 DOM 现量面板实宽、仪表带实高，反推
   `peak/rLimit` 后写入。作用域钉在 `.media` 根上
   （不写 `documentElement`，换 App 即失效），缺省值全给保守档（`50%`/`0`）。
   **批㊸ 曾撤除、批㊺① 已复原**：`--disc-cx/--disc-cy/--disc-d` 三条随唱片盘下线，
   但用户批复的范围只有**顶部状态栏那颗盘**，Media 窗口的盘属越界拆除，故本清单回到五项。
   色形一律不在此列：画布 RGB 走 `--viz-*` token（第 1 项口径）。
7. 滑杆填充 `--p`（批册⑨，进度轨与音量轨）：百分比是数据位，与既有的电池条
   `fill.style.width` 同族，只是从「直接写 width」收进「写一个百分比变量」，
   让轨道宽度/圆点/裁边留在 CSS。

## W-2 按钮矩阵（5 语义 × 5 态）

所有按钮基类 `.btn`（components.css）。图标钮靠 `min-width: var(--hit-min)` 撑正方形触控区。

| 语义 | 类名 | default | hover `(hover:hover)` | active | focus-visible | disabled |
|---|---|---|---|---|---|---|
| 默认描边 | `.btn` | 2px accent 直角描边 + accent 字，透明底 | **墨底纸字反色**（ink 底 bg 字） | 同 hover | accent ring + offset 2px | muted 边字 + 50% + not-allowed |
| 紧凑工具 | `.btn--sm` | 1px muted 边 + muted 字 | muted 底纸字反色 | 同 hover | 同上 | 同上 |
| 危险 | `.btn--danger` | double 3px 描边（叠加于默认态） | 墨底纸字反色 | 同 hover | 反色态换 `--focus-ring-invert` 内环 + `--focus-halo` 外环 | 同上 |
| 只读账户 | `.btn--readonly` | 虚线边 + ◇ 前缀（JS 加符号） | **无 hover**（not-allowed） | 无 | 同默认 | — |
| 禁用 | `[disabled]`/`[aria-disabled]` | 50% 透明 | 无 | 无 | 保留 ring | cursor: not-allowed |

**场景绑定**（强制）：

| 场景 | 用哪种 |
|---|---|
| 工具条/行内动作（新建夹、重命名、刷新…） | `.btn--sm` |
| 表单主提交、模态主操作 | `.btn`；删除类确认钮叠加 `.btn--danger` |
| 非 admin 的写动作占位 | `.btn--readonly` + ◇ |
| 全宽主行动 | `.btn.btn--block` |

纪律：hover 一律包 `@media (hover: hover)` 防触控粘滞；accent 在交互态让位给
墨底反色（2026-09-26 用户批注：indigo 反色太扎眼），accent 只留焦点环与数据强调。
登录页 GDM 件（`.go/.pill/.eye`）是**登录屏专属豁免**，不对外供组件复用。

## W-3 窗体 chrome（desktop.css）

| 件 | 类名/驱动 | 规格 | 现状 |
|---|---|---|---|
| 窗体 | `.window` | 纸底、1px ink 12% 描边、`--radius-window` 16px、`--shadow-lift`；min 320×200（与 wm.js 同值） | 已有 |
| 激活态 | `[data-active="true"]` | `--shadow-float` 抬升 + 描边加浓 18% + 标题 ink 字 | 已有 |
| 失焦态 | `[data-active="false"]` | 标题 muted 字 | 已有 |
| 标题栏 | `.window__bar` | 40px 高（= wm BAR_H）、P Bar 玻璃档 `.36`、下缘 `--hairline`、`user-select:none`、`touch-action:none` | 已有 |
| 窗控钮 | `.window__btn[data-act]` | 26px 单色圆钮（macOS 形态×单色纪律，红绿灯三色破四色红线**不引入**）；hover `--hover-veil`；close 额外加深 | 已有 |
| 页签插槽 | `.window__tabs` | 标题栏内的 App 专属通道（`ctx.winTabs` → `wm.setTabs`）：`flex:1` 吃掉标题与窗控之间的剩余宽，**空插槽 `display:none`**，不用这条通道的 App 一条像素都不动；纯外观（不动几何、不进快照、不 emit）。拖窗与双击最大化对 `.window__tabs` 内的点击一律让路（`setPointerCapture` 会把 click 改派到 bar）。 | 已有（批㊵② 终端多标签首用） |
| resize 把手 | `.window__rz[data-dir]` | 八向 6px 贴边热区、角 16px；maximized/compact 时隐藏 | 已有 |
| 状态 | `[data-state]` | minimized/closing 只隐显（opacity+scale+visibility），DOM 与数据订阅全活；maximized 去圆角去描边且桌面表抬到 Dock 之上 | 已有 |
| z 序表 | — | 桌面表自造层叠上下文：窗口 z 只在表内竞争。全局层：桌面表 1 < Dock/面板 2 < 最大化表 3 < 岛 15 < ⌘K 18 < 模态 20 < **菜单 22** < tooltip（组件内 z5，随宿主层叠） | 已有（菜单层随 W-8 补齐） |

JS 纪律（desktop.css 文件头原文）：**JS 只写动态几何与 data-state/data-active，
静态外观全在 CSS**。

## W-4 App 窗内部格局（三段式）

```
.window__body（--sp-6 大内距，超宽/极矮档压缩——layout.css）
└─ .<app>            根：flex column
   ├─ .<app>__bar    工具条：钮 + 面包屑/标题，gap --sp-2，可 wrap
   ├─ .<app>__split  主体：列表栏 + 侧栏（可缺），flex:1 min-height:0
   └─ .notice…       状态/反馈条：常驻主体尾部
```

- 反馈条 `.notice` **五维配方为全体 App 强制**：
  `--warn`（▲ accent semibold 宽字距）/ `--danger`（■ ink 600+underline double 左缘）/
  `--offline`（○ muted dashed 90%）/ `--readonly`（◇ muted dashed）/ 正常（●）。
  符号常量与 CSS 共用 tokens `--sym-*`。
- App 私有类命名一律 `.<app>__<part>`（BEM 同族），登记进下方组件表后才算规范件。

| App 根 | bar | 主体 | 现状 |
|---|---|---|---|
| `.files` | `.files__bar` | `.files__split`（列表+右栏） | 已有 |
| `.settings` | `.settings__tabs` | `.settings__body/__pane` | 已有 |
| `.wifi-*` | `__head` | 连接卡/行列表 | 已有 |
| `.bt-card` | `__head` | 状态卡 | 已有 |
| `.term`（批十五） | 无（终端无头部） | `.term__out`（仿真屏+游标）/ `.notice` / `.term__status` 底行 | 已落地；16 色板 `.t-fg-N/.t-bg-N` 全派生自四枚字色 token |
| `.editor`（批十七） | `.editor__tabs` | `.editor__split`（树+板） | 已落地（批卅Х D2 五区） |
| `.media`（批册⑨） | 无头部条：`.media__stage`（自绘舞台）顶替，信息区在面板首块 `.media__np` | `.media__transport`（64px 控制带）＋ `.media__panel`（23rem 抽屉，`data-panel` 开合） | 已落地；本 App 用 `.window__body[data-flush="true"]` 撤纸边内距（舞台要净区） |

通用件（2026-09-27 全覆盖对账入册）：

| 件 | 类名 | 规格 | 现状 |
|---|---|---|---|
| App 工具条 | `.toolbar` / `.toolbar--loose` | flex 横排 wrap，gap `--sp-2`（loose 档 `--sp-4`），钮用 `.btn--sm` | 已落地（logs/services 收编，替代原 JS 内联样式） |
| 服务过滤框 | `.service-filter` | `flex:1; min-width:0` 吃满剩余宽 | 已落地 |
| 块本体登记 | `.bt-card/.collapsible/.term__screen/.wifi-conn/.wifi-saved/.wifi-scan` | 刻意空声明=全局换肤入口（块上禁 declare display，防压死 `[hidden]`） | 已登记（components.css 尾部） |
| 显隐守卫（纪律） | `.<x>[hidden] { display: none; }` | 凡带 display 声明的类可被 `[hidden]` 控制者，必须配套守卫让位 UA | 口径在册（`.files__detail[hidden]` 为活例）；死守卫不入库 |

## W-5 电传行式列表

行 = `glyph | name | meta(右对齐)`，全体列表组件同族配方：

| 件 | 类名 | 规格 |
|---|---|---|
| 容器 | `.files__list` / `.service-list` | 顶缘 `--border-thin` 起线，纵向 flex，`overflow-y:auto` |
| 行 | `.service-row` / `.wifi-net` | min-height `--hit-min`（48px 操作行档）、下缘 `--border-thin` |
| 行（密排） | `.files__row` | 文件列表密排档：内容高 + `--sp-2` 内距（≈36px），整行可点即触控区；glyph muted（dir 用 accent）、name 超长 ellipsis、meta `--text-xs` muted + `tabular-nums` |
| 选中 | `[data-active="true"]` | accent 左缘 2px（padding 补偿防抖）+ 状态字 accent 600 |
| hover | 行式 | 纸色浅纱（ink 5% 档），**不反色整行**（反色留给 ⌘K 行与菜单项） |
| 排序 | — | dirs-first；数字列 `tabular-nums` 原地刷新不跳 |
| 断链/失效 | `[data-type="broken"]` | muted + italic |

## W-6 空态 / 失败态

- 空态 `.empty-state`：骑缝线左缘 + muted 行式诚实文案，`code` 段 accent；
  文案是「行动邀请」，不写「暂无数据」。
- 加载失败/截断/无权限：一律行式文案或 `.notice` 配方（W-4），**不演骨架屏、不转假圈**。
- 未登录/只读语境用 ◇/○ 配方。

## W-7 动效

- 全部走 MOTION.md token：`--dur-fast`（hover 反色 120ms）/ `--dur-value`（数值反馈 200ms）/
  `--dur-flip`（符号翻转 150ms）/ `--ease-out`；胶囊岛与 S Bar 各自专档不动别的。
- 只动 `opacity/transform`；布局属性（width/height/top/left）不做过渡。
- 入场 stagger：`--stagger-row` 60ms 行内、`--stagger-gap` 40ms 行间，总量 <300ms。
- `prefers-reduced-motion: reduce` 全局降级已在 tokens.css 兜底，组件不得绕过。

## W-8 浮层菜单 `.menu`（批十四新增，缺项补齐）

右键菜单与「⋯」动作菜单**共用**本组件；App 不得自造第二套菜单样式。

| 件 | 规格 |
|---|---|
| `.menu` | fixed 定位（left/top = 点击点，属数据可内联）；玻璃浮层 = `.modal` 同档：`--glass-bg-strong` + `--glass-blur` + `--glass-edge` + `--shadow-float` + `--radius-window`；min-width 12rem；`z-index: 22` |
| `.menu__item` | `<button>`，min-height `--hit-sm`、`--text-sm`、ink 字、左内距对齐 glyph；hover `--hover-veil`；`[data-active]`（键盘行走）= ink 底 bg 字反色（与 `.launcher__row[data-active]` 同配方） |
| `.menu__item--danger` | double 左缘 3px + semibold（与 `.notice--danger` 同族信号） |
| `.menu__sep` | `--hairline` 一条 |
| `.menu__hint` | `--text-xs` muted 右对齐（快捷键/目标路径提示） |
| 行为 | 点外/Esc/窗口移动或缩放即关；方向键可行走；`role=menu`/`role=menuitem`；视口边缘翻转防裁切 |

落地状态（批十六，2026-09-27）：`menu.js` 为唯一 JS 实现（单例、点外 capture 关闭、
resize/scroll 即关）；首个消费者 = files.js 右键（行菜单 + 空白菜单），机验全链路通过。

## W-9 壳层栏体 `.desk__dock` / `.desk__panel`（批㊻ 新增，两套传统布局）

用户口径：「骨架走传统布局——Windows 和 Ubuntu 两套，可切换；其余观感参考这支片子」。
**一套 DOM、两副骨**：`html[data-desk-layout]`（`win` | `ubuntu`）是唯一换骨开关，
DOM 全桌只有一份，外观与排布由 `desktop.css`「传统布局骨架」整块重画。

| 件 | 规格 |
|---|---|
| 尺寸真源 | `tokens.css` 末块：`--shell-bar-h: 48px`（任务栏/面板栏高）、`--shell-dock-w: 56px`（布局 B 竖排 Dock 宽）、`--shell-safe-b/-t`（各自 `+env(safe-area-inset-*)`）。同一组 token 既裁桌面表又画栏体，两处永远对齐 |
| 总闸 | `html[data-desk-layout="win"] .desk__surface { inset: 0 0 var(--shell-safe-b) 0 }`；`ubuntu` 为 `inset: var(--shell-safe-t) 0 0 var(--shell-dock-w)`。**桌面表＝工作区**，五处避让（窗底/落位夹取/最大化矩形/窗顶缘/图标层行数学）全部由此自动同向，JS 侧 `getInsets()` 因此给四边 0 |
| `.desk__dock`（A） | 底部整宽：`border-top: --glass-edge` + `--glass-bg-strong` + `--shadow-lift`，`z-index: 4`，圆角归零（整宽栏不谈圆角）；槽位＝图标 24 档 + 文字标签 `--text-xs`（`max-width 5.5rem` 单行截断） |
| `.desk__dock`（B） | 左侧竖排：`--shell-dock-w` 宽、`border-right` + `backdrop-filter: --glass-blur`；40px 圆角方钮（`--radius` 档）；`--start` 钮 `order: 9` 落底 |
| `.desk__panel` | 仅 B 显示的顶部整宽面板栏：`grid-template-columns: 1fr auto 1fr` 保证时钟永远在中轴；玻璃档 = `.desk__dock` 同款（壳层浮面，不在 `.window__body` 内，合规）；`z-index: 4` |
| 运行/激活指示 | 状态只走五维，不新增色相。A：运行＝图标下 2px 细线（`[data-open]` 加 `--hover-veil` 底），激活＝`--c-accent` 描边 + `translateY(1px)` + `--fw-semibold`；B：运行＝左缘 3×20px 短横，激活＝`--hover-veil` 底 + `inset` accent 描边 |
| `.desk__ibtn` | 托盘圆钮 2.5rem 见方 / 图标 1.5rem / `border-radius: 50%`；hover 收在 `@media (hover: hover)` 内；未连接=透明度 0.55（W-1.2 五维档） |
| `.desk__clock` | 仅 A：两行右对齐（时间 `--fw-semibold` / 日期 `--c-muted`），`font-variant-numeric: tabular-nums`。B 的一行读数 = `.desk__panel-clock` |
| `.desk__showdesk` | 仅 A 最右窄条 1.25rem：`border-left: --hairline` + `.desk__showdesk-mark`（2px `--c-muted` 竖痕，opacity 0.6）。行为＝Windows 同款 toggle，真最小化/还原那一批 |
| 顶部状态栏 | `html[data-view="app"][data-desk-layout] #island-root { display: none }`。**收起不删码**：`island.js` 一字未删，登录页/开屏仍是它的家；托盘经 `setWifiMirror` / `requestPower` 复用岛的真链路，状态不在壳里另存一份 |
| 旧形态 | 不带 `data-desk-layout` 时（悬浮胶囊 Dock + S Bar）一条像素不动：最大化抬层规则已限定 `html:not([data-desk-layout])`，新增栏内件缺省全 `display: none` |

已知取舍（待用户复判）：总闸裁短桌面表 ⇒ **壁纸不再铺到栏体底下**，栏背后是
`--c-bg` 纸底，`backdrop-filter` 因此糊不到壁纸。这更像 Win10/Ubuntu 的传统观感，
与参考片「玻璃透出壁纸」不同；要真穿透须把 `.desk__surface` 改回满幅、避让交回
`wm.getInsets`，代价是最大化重新盖住栏（批廿一③ 裁决回流）。

## 验收清单（每批收尾自照）

1. 新组件的每个颜色/尺寸引用都能追溯到 `--*` token 或本表登记的类名；
2. `grep` 组件 CSS 无新增裸 hex（豁免清单外）；
3. 存量 App（设置五分区/文件/日志/WiFi/蓝牙）目检不变样——本规范是成文追认，不是视觉重铺；
4. ⌘K 切 indigo/aubergine 两档时新组件跟色（无写死值）。
