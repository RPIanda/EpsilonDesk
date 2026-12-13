# eDesk 动效规范（MOTION.md）

> 与 `DESIGN.md` 同级、同具约束力的**动效真理源**。任何 transition /
> @keyframes / canvas 动画落地前，先在本文件登记；本文件没有的时长、
> 曲线、触发方式 = 不存在，不得凭感觉写 `0.3s ease`。
> 技术栈约束（先于一切条款）：**纯 CSS + 单个 `<canvas>` 2d + rAF**。
> Framer Motion、GSAP、Lottie、Anime.js、Lenis、View Transitions 全部
> 禁用——零依赖红线 + 墨水屏红线 + CSP（无 inline style/script）红线。

## 一、三条宪法

1. **时长三档制**：状态反馈 ≤200ms；入场/转场 500–600ms；叙事
   （Splash v3.1 六幕）整段 10000ms 封顶。三档之外不允许即兴定值。
2. **入场禁 linear**：匀速是廉价感的元凶。入场一律 ease-out 族
   （快出慢收），离场 ease-in，仅"循环类"（扫光、脉冲、跑马灯）允许
   linear / ease-in-out。
3. **降级是功能不是补丁**：`prefers-reduced-motion` 全局熔断（tokens.css
   已设 `!important` 兜底）；墨水屏语境禁一切大面擦除与视差；
   低端档（launcherUI）走 `?splash=lite` CSS-only 路径。

## 二、缓动曲线（唯一合法集合）

| 命名 | 值 | 用途 |
|---|---|---|
| `ease-out` | `cubic-bezier(0.25, 0.46, 0.45, 0.94)` | 通用状态反馈：hover 反色、边框变色、符号翻转、磷光回落（`tokens.css --ease-out`） |
| `ease-in-out` | `ease-in-out` | 循环呼吸（连接脉冲）与四边合拢遮罩（`--ease-inout`） |
| `ease-out-back-swing` | `cubic-bezier(0.22, 1, 0.36, 1)` | 慢收形变族：浣熊守护帧入场（v2.1 保留档，splash 其余旧用途已随 v3 退役） |
| `splash-cascade` | `cubic-bezier(0.21, 0.47, 0.32, 0.98)` | 幕 B 版本号单词级联入场 550ms（v3 新增，仅 `.sv-word`） |
| `island-spring` | `cubic-bezier(0.32, 0.72, 0, 1)` | 胶囊岛收起↔展开形变，180ms（顶部状态栏手感，已定案） |
| `linear` | `linear` | 仅限：CRT 逐行打印节奏、循环扫光、**幕 E 退潮背景 250ms（全项目唯一一条 background 过渡，白→纸白）** |
| `steps(n)` | `steps(1)` / `steps(8, end)` / `step-end` | 离散硬切专用：幕 C 抽搐、E3 进度条三档跳格（8/16/24 格）、幕 E 收场与光标闪烁。steps 是风格工具不是偷懒工具 |

不允许出现表外 `cubic-bezier(...)` 字面量。

## 三、时长阶梯

| 档位 | 值 | 绑定场景 |
|---|---|---|
| `micro` | 120ms | 按钮 hover 反色、输入框底边变色（`--dur-fast`） |
| `flip` | 150ms | 服务状态符号 rotateX 翻转（`--dur-flip`）；岛状态变色（Omarchy 150ms 纪律对齐） |
| `value` | 200ms | 指标值更新磷光增强→回落（`--dur-value`） |
| `island` | 180ms | 胶囊岛展开/收起形变（仅此一处用 spring 曲线） |
| `enter-row` | 60ms | stagger 单行入场（`--stagger-row`） |
| `stagger-gap` | 40ms | 行间交错（`--stagger-gap`）；6 行合计 260ms < 300ms |
| `reveal-step` | 0.4–2.2s 窗口 | 幕 A 图块显影节拍：81×29=2349 块按 Bayer8 相位+LCG(0xB0A5) ±40ms 抖动，前 0.7s 落 80% |
| `etch-step` | 5.0–6.2s 窗口 | 幕 E hero middleout：同行 ±40ms 抖动、外圈环平均晚于内圈（ring 步距 ~54ms） |
| `handoff` | 500ms | splash→登录高斯模糊交棒（`LOGIN_FADE_MS`，与 `data-phase="out"` 必须同值） |
| `desk-window` | 200/150/120ms | 桌面壳 P1：开窗 `window-in`（value/ease-out，P2 起 translateY(8px)+scale .98→1 + 淡入）；⌘K 面板入场 `launcher-in`（flip/ease-out，-0.5rem 下坠归位）；关窗与最小化（fast，反向收缩）。全部复用既有三档，无新增时长 |
| `desk-fx` | 66ms 节拍 / 1200ms 空闲闸 | P2 像素原野壁纸：环境微跳 ~15fps 拍点（每拍 3~6 格、寿命 2 拍、α≤.09）；光标拖尾逐帧重绘仅邻域 ~49 格（三修半径 3；纸面压暗、字面反色——二修用户批注禁压黑，三修反色幅度封顶 .55 禁泛白）；停手 1.2s 全场停 rAF。不是转场动画，是壁纸在场反馈——随 pointer 事件生灭 |
| `narrative` | 见 §六时间轴 | Splash v3.1 六幕绝对锚点 |

一组元素必须 stagger 交错（40–120ms 间隔），禁止整组同时弹出；
连续操作时必须取消/快进未完成动画（splash 的 `shouldSkip` →
`paintFinal` 是唯一合法实现范式）。

## 四、触发策略白名单

| 触发 | 允许场景 | eDesk 约束 |
|---|---|---|
| `hover` | 反色、tooltip | 必须 `(hover: hover)` 包裹；**岛不 hover 展开**（防误触），hover 只出 tooltip |
| `press / focus` | 按钮 active、岛展开、菜单移动 | 键盘/D-pad 与指针行为一致：`↓/Enter` 展开、`↑/Esc` 收起 |
| `state-change` | WS 推送驱动的数值闪烁、符号翻转、断流灰环 | 反馈必须来自真数据（`/ws` MISSED → 灰环，不做假动画） |
| `in-view` | **禁止**（本 UI 无长滚动叙事） | — |
| `scroll-linked` | **禁止** | 墨水屏与掌机不需要视差 |
| `pointer-move` | P2 壁纸像素场（拖尾 + 环境微跳） | 仅当 `ev.target === .desk__surface`（窗口上的操作零触发）；空闲 1.2s 停 rAF；reduced-motion 只留静态层 |

**非用户触发动画全项目预算 ≤2 处**（现行清单，占用即声明）：
① 指标栈入场 stagger；② 连接徽标 `●` 2s 呼吸脉冲。
Load-S splash 整体按「1 处内容承载」豁免（既有裁决），胶囊岛开合属用户
触发不占预算。**再加第 3 处需用户批准。**
桌面壳 P1 的开窗 `window-in`、关窗/最小化淡隐、⌘K 面板 `launcher-in`
均为 press/state-change 用户触发的直接后果，不占预算；开机默认概览窗
与手动开窗共用同一合同，不单列。
P2 像素原野壁纸（`desk-fx` 档）同理不占预算：拖尾与环境微跳只在指针
于壁纸上移动时存活、停手 1.2s 全停、`document.hidden` 停摆、
reduced-motion 只留静态层——属 pointer 触发的在场反馈，非自主循环动画
（用户 2026-09-24 批准该需求原话即含"随机跳动"，此为裁决依据）。

## 五、禁止清单（动效层）

- 禁 linear 入场；禁「万物淡入」——文本揭示用逐行/逐列打印
  （`revealRows/revealColumns` 模式），图形揭示用 `clip-path` 裁剪，
  标题可配 blur reveal + ≤4px 上移。
- 禁动画 layout 属性（`width/height/top/left/margin`）；
  唯一历史豁免：splash 像素进度条 `width`（v2.1 为 steps(24)，v3.1 起改
  三档数据驱动 `data-fill="8|16|24"` + `width 320ms steps(8, end)`，
  离散跳格、每步重排成本可忽略，且这是复古语义本身）。新增豁免需裁决。
- 禁 background 过渡；唯一豁免：幕 E 退潮 `background 250ms linear`
  （白→纸白，whiteout 之后的回落），幕 D 白闪本体必须硬切。
- 禁在 shell/视图使用 blur（滤镜与 backdrop）——墨水屏残影；
  允许面（逐处登记）：splash canvas 内容层与 500ms 交棒帧；登录屏
  玻璃件（`blur(16px)`）；桌面壳 P2 玻璃组（顶栏/Dock/窗框条
  `blur(28px) saturate(1.9)`，⌘K 盒与模态 `--glass-bg-strong`+同档 blur，
  二者的 veil `blur(6px)`）。**内容视图（`.window__body` 以内）仍禁**；
  玻璃件必须带 `@supports` 实色降级。桌面壁纸前的全幅磨砂纱
  （`--desk-veil-blur blur(6px)`）为静态层零动画，compact 档整层撤除。
- 禁 View Transitions / 大面 wipe 转场（e-ink 裁决，设计文档 §5.3）。
- 禁粒子无上限：单 `<canvas>`、粒子上限 560（v3.1 幕 C 图像采样，
  坐标+颜色取自墨像素，步长自适应封顶）、序列结束整层释放；
  无拖尾（每帧 clearRect 整幅清屏）。
- 禁忽略 abort：动画进行中被再次触发时必须可取消或快进。
- 禁 innerHTML 注入动画标记、禁 inline style/script（CSP 红线）；
  状态机一律 `data-phase` / `data-step` / `dataset.state` 驱动 CSS。

## 六、Splash v3.1 六幕时间轴（叙事动画合同）

总预算 `SPLASH_TOTAL_MS = 10000`（web/v2），绝对锚点（`boot-art.js T`，
改任一锚点须同步本表与 `test_boot_art_v3.mjs`；v1 `web/js` 的 5800ms
Load-S 时间轴已冻结，仅作历史参照，合同守 in `test_boot_art.mjs`）：

```
幕 A 图片切块显影  0.4 ─ 2.2s
  0.0–0.4   纸底静场留白（项目 Epsilon 图标预加载窗口）
  0.4–1.1   81×29 图块落 80%（Bayer8 相位"四角+中心同开工"，LCG ±40ms）
  1.1–2.2   剩余 20% 放慢补齐，字标完整成形；canvas 失败 → LOGO_ART 文本位图兜底
幕 B 上移+版本号   2.4 ─ 3.6s
  2.4       字标上移 1.4em（550ms splash-cascade）；版本号 /system/info 一
            落地即单词级联入场（.sv-word 550ms stagger 90ms）；600ms 未到挂默认值
幕 C 抽搐消散      3.6 ─ 4.6s
  3.6–4.1   steps(1) 抽搐 ×3（60ms invert 尖峰限 1 次、局限 logo 容器）
  4.1       burstFromImage：≤560 颗粒子，坐标+颜色取自字标墨像素，无拖尾；
            字标整块清空、版本号先行缩没（200ms）
幕 D 纯白一闪      4.6 ─ 4.8s   背景硬切 #ffffff（200ms，永不加 transition）
幕 E 像素 EPSILON   4.8 ─ 8.0s
  4.8–5.05  退潮 250ms linear 白→纸白（唯一背景过渡）
  5.0–6.2   HERO_ART（H1 81×13，蓝紫金灰六档台阶）middleout 刻入
  6.0 起    进度条真实检查驱动：prefetch 每落地一条进 8/24 格
            （data-fill 8→16→24，width 320ms steps(8,end)，填色淡紫）
  数据到即打印     三行真判词（/wifi/status + /system/info），6.3/6.8/7.3s
            为最迟展示锚点，未到挂 '…'——红线：不演假检测
  7.7       光标 █ step-end 1.06s 硬闪
  8.0       STOW：像素字+条+判词整组收场（150ms steps(1) 后不渲染，F 零残留）
幕 F 守护帧        8.2 ─ 10.0s  纸白径向底 + 官方浣熊淡入，静止交接
交棒               10.7s 后     blur(16px)+opacity 500ms → 登录视图（LOGIN_FADE_MS 同值）
```

降级路径（全部已实现并有单测）：
- 点击/任意键 → `shouldSkip` → `paintFinal` **纯 F 帧**直达（不撤 splash、不补 SKIP 判词行）；
- `prefers-reduced-motion` → 直接绘制终帧（粒子场静默、抽搐/显影全跳过）；
- 后台标签页定时器钳制 → main.js `SPLASH_TOTAL_MS + 700`（10700ms）cap 强走 skip 路径；
- SVG/canvas 任一失败 → 幕 A 回文本位图（LOGO_ART）、粒子回 `burstFrom` 墨色固定色；
- 后端不可达 → 判词数据挂 '…' 直到 cap 收敛，`/wifi` FAIL 语义色，不做假 OK。

## 七、动效需求描述公式（提需求照此写）

`触发方式 + 操作对象 + 动效类型 + 缓动/时长 + 结束状态 + 技术栈约束`

示例（本项目合法需求的写法）：

> 技术栈：纯 CSS 状态机，不引库
> 触发：胶囊岛电源钮按下
> 对象：岛体
> 动效：右端锚定，pill→320px 圆角矩形形变，背景 8% 遮罩淡入
> 缓动/时长：island-spring / 180ms；遮罩 micro / 120ms
> 结束状态：`data-open="true"`，菜单项获得焦点；Esc/点遮罩反向收起

## 八、性能与介质预算

- 目标设备 320MB 内存档 / WebKitGTK 2.52：动画只跑
  `transform / opacity / clip-path`，合成层 ≤ splash 期 3 层；
  canvas 序列结束即 `stop()` 并释放。
- P2 壁纸像素场预算（deskfx.js 闸门即合同）：静态层（大字）一次性
  预烘焙离屏 canvas，动帧每拍只 `drawImage` + 光标邻域 ~49 格实心矩形；
  dpr 上限 1.5；空闲 1.2s / `document.hidden` / reduced-motion 三闸均停
  rAF；ResizeObserver 重建仅发生在窗口尺寸变化时。backdrop-filter 玻璃件
  全场共 4 个常驻（顶栏/Dock/启动器盒/模态盒），veil blur 只在打开态存在。
- 墨水屏模式（未来介质）：帧率预算外一切归零——保留硬切状态变化、
  1px 描边环抬升、去 opacity 叠色（预烘焙实色）。
- 所有过渡在 `prefers-reduced-motion` 下必须为 `transition: none`
  或 0.01ms（tokens.css 全局兜底 + 组件级显式声明双保险）。

## 九、自检清单（输出代码前逐项过）

- [ ] 时长是否全部引用 §三 阶梯？有没有裸 `0.3s`？
- [ ] 入场缓动是否 ease-out 族？linear 是否只出现在循环/steps 场景？
- [ ] 多元素是否 stagger？间隔是否在 40–120ms？
- [ ] 是否写了 `prefers-reduced-motion` 降级？
- [ ] hover 动效是否 `(hover: hover)` 包裹？
- [ ] 连续触发是否可取消/快进（abort / paintFinal 范式）？
- [ ] 是否只动画 transform/opacity/clip-path（进度条豁免除外）？
- [ ] 是否新增非用户触发动画？（预算已满则先申请）
- [ ] splash 锚点改动是否同步了 `T`、本文件 §六、`test_boot_art_v3.mjs`（v1 另守 `test_boot_art.mjs`）？
- [ ] 有没有引入外部动画库？（答案必须是「没有」）
