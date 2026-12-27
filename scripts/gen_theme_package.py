#!/usr/bin/env python3
"""主题包生成器（E 包 item 4）：``web/desk/assets/themes/<id>/theme.json`` → 三件套 + 壁纸。

用法（Git Bash，仓库根）：
    python scripts/gen_theme_package.py             # 重新生成全部包
    python scripts/gen_theme_package.py --check      # 只回对现稿（不一致就红，不改文件）
    python scripts/gen_theme_package.py --print tokyo-night   # 把某个包的产物打到 stdout

**一份 JSON 是唯一真值。** 改一个 token（例：roles.background 从 #1A1B26 改成别的）再跑一次，
下面四处同时变——这就是用户那条验收「改一个 token 三处同步」的机验版（photo 壁纸是既有
照片，只有色/尺寸元数据，不随 token 重画；pixel 包连壁纸一起换底）：

1. ``web/desk/css/theme-package.css``            CSS 变量（--ely-* / --t-0..15 / --theme-* / --term-font-*）+ @font-face + 壁纸绑定
2. ``assets/themes/<id>/xterm-theme.json``        xterm.js 的 ``ITheme`` 形状（给外部消费者，本仓终端不依赖它）
3. ``assets/themes/<id>/code-server-colors.json`` VS Code ``workbench.colorCustomizations``（同上，本仓没接 code-server）
4. ``assets/<wallpaper.file>``                    壁纸——pixel-night-skyline 由本脚本画 SVG（只用同一族色）；
   photo 引用 assets 下已有的照片，不复制、不重编码，也不生成第二层

字体口径（Monocraft 主 + Sarasa Mono SC 中文/表格线回退）的关键是 ``size-adjust``：
Monocraft 一格 = 720/1080 = 0.6667em，Sarasa 一格 = 500/1000 = 0.5em。回退字体原样进格子时，
─ 的墨迹只有 0.5em 宽，落在 0.6667em 的格子里 ⇒ 一段段虚线；放大 0.6667/0.5 = **133.3333%** 后
表格线正好铺满一格，│ 的墨迹高 1.30em × 1.3333 = 1.7333em 跨过行框上下沿 ⇒ 竖线连成一条。
行高取 1.3333（= Monocraft 自己的 winAscent/winDescent 内容高 1200+240 / 1080）：此时字体的
内容盒关于行框中心对称，─ 落在行心、半块 ▄▀ 也正好二分行框（实测数见 tests/test_theme_package.py）。

三条 2026-12-12 用户口径钉在这里，改本子的人要先知道：
* **网格脸的 unicode-range 只收「回退字体里正好一格」的码点**（判据与推导见 :func:`font_faces`）；
* **整个桌面一套字体，且只从 ``theme.json`` 声明一次**：字体层（``--font-mono`` / ``--font-ui`` /
  ``--font-cjk`` / ``--font-body`` / ``--term-font`` / ``--term-font-cjk`` / ``--term-font-grid`` /
  ``--term-size`` / ``--term-lh`` / ``--term-ligatures``）由 ``theme_packages.font_layer`` 那唯一的装配点生成，挂在 ``:root``。
  所以 ``tokens.css`` 里不再有 ``"Monocraft"`` / ``"Sarasa Mono SC"`` 这类族名硬编码（那等于第二处配置），
  ``ely-settings.json`` 里也不再有 ``font_*`` 四个键（见 ``theme_packages.FONT_FIELDS``）——
  「终端 + 播放器 + 编辑器 + 文件管理 + 窗口标题」吃的都是同一支栈；
* **字体不跟配色开关走**：以前这些 var 只写在 ``html[data-ely-theme="<id>"]`` 里，指针一切到
  没绑包的配色就整层消失（中文掉成微软雅黑、框线断成虚线）。现在挂 ``:root``＝同一时间
  只有一套主题在生效，换配色不会把字体换丢。
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT / "src"), str(ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from edesk.backends import theme_packages as tp  # noqa: E402
from gen_ely_themes import TINTS, WASHES, _mix  # noqa: E402

OUT_CSS = ROOT / "web" / "desk" / "css" / "theme-package.css"
ASSETS_DIR = ROOT / "web" / "desk" / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
THEMES_DIR = ASSETS_DIR / "themes"
INDEX_HTML = ROOT / "web" / "desk" / "index.html"

PIXEL_STYLE = "pixel-night-skyline"
PHOTO_STYLE = "photo"

#: 生成物头注——「别手改」要写在文件里，不只在文档里。
HEAD = """/* 生成物，别手改：python scripts/gen_theme_package.py
   真值 = web/desk/assets/themes/<id>/theme.json（一份 JSON 同时喂 CSS / xterm.js / code-server / 壁纸 / 字体）
   回对 = python scripts/gen_theme_package.py --check（tests/test_theme_package.py 也钉）

   两层各管各的开关，2026-12-12 用户口径「整个桌面同一时间只有一套主题」：
   · **字体层挂 :root**——族名、栈序、字号、行高、网格脸、中文回退，全桌面一份，与配色无关。
     它一旦挂回 html[data-ely-theme="<id>"]，切到没绑包的配色就会整层消失（中文掉成
     微软雅黑、─ 断成虚线，真发生过），所以 tests/test_theme_package.py 钉住"字体变量
     只允许出现在 :root 那一段"。tokens.css 里也不留族名，改字体只改 theme.json。
   · **色与壁纸挂 html[data-ely-theme="<id>"]**——<html> 上那枚属性由服务端随文档发出
     （api/static.py），所以壳、终端、每个 app 窗口、窗口标题吃到的是同一次指针。
   · **壁纸两种来源**——pixel-night-skyline 由本脚本生成 SVG，走 .desk__wall::before；
     photo 只引用 assets 下已有的照片，不再额外生成一层伪元素（避免两张壁纸叠着）。
     2026-12-27 起桌面/平板壁纸层改挂手机同款像素星空画布（mobile_sky.js），
     index.html 不再渲染 .desk__wall-img；照片资产与主题声明保留存档（回对见
     check_wallpaper_assets）。
   本档在 ely-theme.css **之后**加载：同特异度后者胜，包里的基色覆盖 vendored 那族，
   ely-theme.css 里那族 color-mix 派生色会随之自动重算（自定义属性在用时展开）。 */
"""

#: 面板/编辑器要用到的派生面（chrome.rs:21–55 的 tint 口径，与 ely-theme.css 同一张表）。
def chrome_hexes(bg: str, fg: str, ansi: tuple[str, ...]) -> dict[str, str]:
    out = {var: _mix(bg, fg, share) for var, share in TINTS.items()}
    for var, ref in WASHES.items():
        out[var] = _mix(bg, ansi[int(ref.split("-")[-1])], 0.18)
    out["--ely-selection"] = out["--ely-border"]      # code-server 不支持 alpha，取同族实色
    out["--ely-accent"] = fg                          # chrome.rs:36 accent = fg，不是彩色
    out["--ely-focus"] = ansi[4]
    out["--ely-link"] = ansi[12]
    out["--ely-success"] = ansi[2]
    out["--ely-warning"] = ansi[3]
    out["--ely-danger"] = ansi[1]
    out["--ely-info"] = ansi[4]
    return out


# ---------------------------------------------------------------- CSS ---------

def font_faces(pkg: tp.Package) -> str:
    """三款 @font-face：主字体、回退字体、以及把回退字体放大到同格的「网格脸」。

    网格脸与回退字体是**同一个 woff2**，只多挂 size-adjust + unicode-range：
    unicode-range 不含私用区（Nerd Font 图标得按 1em 走原字体，不能被放大糊掉），
    也不含 CJK——中文按原尺寸进 .t-wide 的两格盒，放大会顶破格子。

    **覆盖范围只许收「回退字体里正好一格（advance = cjk_advance_units）」的码点。**
    回退字体里 1em 的符号（箭头 ←→、几何图形 ■▲●、破折号 —、省略号 …、★ ⏸ ➤ 之类）
    放大后是 1.3333em ＝两格，而 term_width.js 的运行期探针按 `adv/M >= 1.5` 判两格，
    TUI 程序按 1 格排的框线会被顶歪——这些码点必须留给后面的 local 字体族
    （LD Term Glyphs / LD Term Symbols，0.6em 一格）去接。
    判据由 tests/test_theme_package.py::test_grid_face_only_claims_one_cell_codepoints
    从字体文件逐码点钉住；改了 grid_unicode_ranges 先跑那条测试。
    """
    f = pkg.font
    scale = tp.grid_scale_pct(pkg)
    url = lambda name: f'../assets/fonts/{name}'  # noqa: E731
    return f"""@font-face {{
  font-family: "{f['family']}";
  src: url('{url(f['woff2'])}') format('woff2');
  font-weight: 400; font-style: normal; font-display: block;
}}
@font-face {{
  font-family: "{f['cjk_family']}";
  src: url('{url(f['cjk_woff2'])}') format('woff2');
  font-weight: 400; font-style: normal; font-display: block;
}}
/* 网格脸：{f['cjk_family']} 的一格 = {f['cjk_advance_units']}/{f['cjk_units_per_em']}em，
   放大 {scale}% 后正好等于 {f['family']} 的一格 = {f['cell_advance_units']}/{f['units_per_em']}em；
   于是 ─ │ █ 这类「按格子画线」的字形与主字体同宽，表格线连得起来。
   覆盖范围只收「回退字体里正好一格」的码点：1em 的符号（← → ■ ▲ ● — … ★ ⏸ ➤）
   放大后是两格，运行期宽度探针会把它们判成两格，TUI 的框线就错位了——
   那些码点交给后面的 local 字体族（0.6em 一格）去接。 */
@font-face {{
  font-family: "{f['grid_face']}";
  src: url('{url(f['cjk_woff2'])}') format('woff2');
  font-weight: 400; font-style: normal; font-display: block;
  size-adjust: {scale}%;
  unicode-range: {f['grid_unicode_ranges']};
}}"""


def font_layer_block(pkg: tp.Package) -> str:
    """桌面唯一的那一段字体声明（挂 ``:root``，与配色无关）。

    为什么必须有这一段、且只有这一段：``--term-font-cjk`` / ``--term-font-grid`` 原先只写在
    ``html[data-ely-theme="<id>"]`` 块里，于是「换一款没绑包的配色」（catppuccin 那一族
    就是）会把这两层回退整层抹掉——终端的主字体尾巴掉回 ``--font-cjk`` 的系统黑体，
    中文写成微软雅黑；框线也丢了放大 133.3333% 的网格脸，─ 的墨迹只有 0.5em 宽，
    一条横线断成虚线。2026-12-12 用户两句合起来是：「所有 app 字体统一 Monocraft、中文回退
    Sarasa Mono SC」＋「整个桌面同一时间只有一套主题，不要保留只有某个主题才生效的字体变量」
    ⇒ 字体是**全局合同**，一处声明、一段生成，不随配色开关。

    栈的装配住在 ``theme_packages.font_layer``（服务端与本子共用同一个函数），族名/字号/
    行高/网格脸范围这些**声明**住在 ``theme.json``；这里只负责把字典打成 CSS。
    """
    layer = tp.font_layer(pkg)
    order = ("--font-mono", "--font-ui", "--font-cjk", "--font-body",
             "--term-font", "--term-font-cjk", "--term-font-grid",
             "--term-size", "--term-lh", "--term-ligatures")
    lines = [
        "/* ---- 桌面唯一的一份字体层（声明住在 assets/themes/<id>/theme.json，装配住在",
        "   edesk.backends.theme_packages.font_layer）：壳、终端、每个 app 窗口、窗口标题",
        "   吃的都是这三支栈。挂 :root 而不是 html[data-ely-theme]——挂错地方＝换配色就丢字体。",
        "   尾巴那串系统字体是「包里的 woff2 没装上」时的兜底，不是第二处配置。 ---- */",
        ":root {",
    ]
    lines += [f"  {k}: {layer[k]};" for k in order]
    lines.append("}")
    return "\n".join(lines)


def css_block(pkg: tp.Package) -> str:
    sel = f'html[data-ely-theme="{pkg.id}"]'
    bg, fg = pkg.roles["background"], pkg.roles["foreground"]
    lines = [f"/* ---- {pkg.title}（rev {pkg.revision}）---- */", sel + " {",
             '  /* 基色：ely-theme.css 的派生色全靠这两个 var，改这里＝整族跟着变 */',
             f"  --ely-bg: {bg};",
             f"  --ely-fg: {fg};",
             f"  --ely-cursor: {pkg.roles['cursor-color']};",
             f"  --ely-cursor-text: {pkg.roles['cursor-text']};",
             f"  --ely-sel-bg: {pkg.roles['selection-background']};",
             f"  --ely-sel-fg: {pkg.roles['selection-foreground']};",
             f"  --ely-dark: {'1' if pkg.dark else '0'};",
             "  /* ANSI 0..15 */"]
    lines += [f"  --t-{i}: {v};" for i, v in enumerate(pkg.ansi)]
    lines += [
        "  /* 语义别名：壳里谁要用色走这一层，别直连 --t-N */",
        f"  --theme-name: \"{pkg.title}\";",
        "  --theme-bg: var(--ely-bg);",
        "  --theme-fg: var(--ely-fg);",
        "  --theme-accent: var(--ely-fg);",
        "  --theme-blue: var(--t-4);",
        "  --theme-purple: var(--t-5);",
        "  --theme-cyan: var(--t-6);",
        "  --theme-green: var(--t-2);",
        "  --theme-yellow: var(--t-3);",
        "  --theme-red: var(--t-1);",
        f"  --theme-grid-scale: {tp.grid_scale_pct(pkg)}%;",
        "  /* 这一段只有色与壁纸。字体不在这儿：2026-12-12 用户口径「不要保留只有某个",
        "     主题才生效的字体变量」，整桌面那一份字体层在上面的 :root 段里。 */",
        f"  --theme-wallpaper: url('../assets/{pkg.wallpaper['file']}');",
        "}",
    ]
    if pkg.wallpaper["style"] == PHOTO_STYLE:
        lines += [
            "/* 照片壁纸：主题包只声明资产；2026-12-27 起桌面/平板壁纸层改挂像素星空",
            "   画布（index.html #desk-wall 的 #sky/#skyTwinkle），不再渲染 .desk__wall-img。",
            "   下面保留 <img> 落点存在时的原绑定（cover/居中、image-rendering: auto）。 */",
            f"{sel} .desk__wall-img {{",
            "  visibility: visible;",
            "  object-fit: cover;",
            "  object-position: center;",
            "  image-rendering: auto;",
            "}",
        ]
    else:
        lines += [
            "/* 壁纸绑定：同一 id 的主题挂上即换壁纸。走 .desk__wall 的 ::before 而不是元素",
            "   自己的 background-image——tokens.css 里 `html[data-view=\"app\"] body .desk__wall`",
            "   那条 (0,2,2) 的 background 简写（为「照片解码前不露浅色」而写）会把",
            "   background-image 一并抹掉，伪元素在它之外，",
            "   几何仍等于 inset:0 满幅层；原 <img> 只是隐掉，淡入与解码那套管线一个字不动。",
            "   没用 `content: url()` 顶掉 <img>：WebKitGTK（kiosk 那侧）对替换元素上的 content 支持不齐。 */",
            f"{sel} .desk__wall::before {{",
            '  content: "";',
            "  position: absolute;",
            "  inset: 0;",
            "  background-image: var(--theme-wallpaper);",
            "  background-repeat: no-repeat;",
            "  background-size: cover;",
            "  background-position: center;",
            "}",
            f"{sel} .desk__wall-img {{ visibility: hidden; }}",
        ]
    return "\n".join(lines)


def render_css(pkgs: list[tp.Package]) -> str:
    parts = [HEAD]
    if pkgs:
        # 字体层只有一份，来自仓库里那一套主题（theme_packages.DEFAULT_ID）；指针切到
        # "只有配色"的款时它照样在——这正是「同一时间只有一套主题、字体不会换丢」的实现。
        anchor = tp.default() or pkgs[0]
        parts.append("/* ---- 字体：随包 vendored 的 woff2（font-src 'self' 之内，不外链）---- */")
        parts += [font_faces(p) for p in pkgs]
        parts.append(font_layer_block(anchor))
        parts.append("\n/* ---- 每个包一段：只有色 + 壁纸（字体在上面那一段，全桌面共用）---- */")
        parts += [css_block(p) for p in pkgs]
    else:
        parts.append("/* 现在一个包都没有：web/desk/assets/themes/ 是空的。 */")
    return "\n\n".join(parts) + "\n"


# ------------------------------------------------------- xterm.js / VS Code ----

def xterm_theme(pkg: tp.Package) -> dict[str, str]:
    """xterm.js ``ITheme`` 形状（键名按公开文档；本仓终端是零依赖自研仿真器，不消费它）。"""
    names = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
    out = {
        "background": pkg.roles["background"],
        "foreground": pkg.roles["foreground"],
        "cursor": pkg.roles["cursor-color"],
        "cursorAccent": pkg.roles["cursor-text"],
        "selection": pkg.roles["selection-background"],
        "selectionBackground": pkg.roles["selection-background"],
    }
    for i, n in enumerate(names):
        out[n] = pkg.ansi[i]
        out["bright" + n.title()] = pkg.ansi[i + 8]
    return out


def code_server_colors(pkg: tp.Package) -> dict[str, object]:
    """VS Code / code-server 的 ``workbench.colorCustomizations``（按主题名作用域）。

    本仓没接 code-server；这份是给「在同一个终端里开 web VS Code」时手边能对齐用的。
    颜色仍只从同一族 token 来：基色直取，面板/边框用 chrome 的 tint 口径算实色。
    """
    bg, fg = pkg.roles["background"], pkg.roles["foreground"]
    c = chrome_hexes(bg, fg, pkg.ansi)
    ansi = pkg.ansi
    names = ("Black", "Red", "Green", "Yellow", "Blue", "Magenta", "Cyan", "White")
    term: dict[str, str] = {
        "terminal.background": bg,
        "terminal.foreground": fg,
        "terminal.cursor": pkg.roles["cursor-color"],
        "terminal.cursorAccentColor": pkg.roles["cursor-text"],
        "terminal.selectionBackground": pkg.roles["selection-background"],
        "terminal.border": c["--ely-border"],
        "terminal.findMatchBackground": c["--ely-active"],
        "terminalCommandDecoration.defaultBackground": c["--ely-fg-disabled"],
    }
    for i, n in enumerate(names):
        term[f"terminal.ansi{n}"] = ansi[i]
        term[f"terminal.ansiBright{n}"] = ansi[i + 8]
    ui = {
        "editor.background": bg,
        "editor.foreground": fg,
        "editorLineNumber.foreground": c["--ely-fg-disabled"],
        "editorLineNumber.activeForeground": c["--ely-fg-subtle"],
        "editor.selectionBackground": c["--ely-selection"],
        "editor.lineHighlightBackground": c["--ely-overlay"],
        "editorWidget.background": c["--ely-sunken"],
        "editorGroupHeader.tabsBackground": c["--ely-sunken"],
        "tab.activeBackground": bg,
        "tab.inactiveBackground": c["--ely-sunken"],
        "tab.hoverBackground": c["--ely-hover"],
        "tab.border": c["--ely-border"],
        "sideBar.background": c["--ely-sunken"],
        "sideBarSectionHeader.background": c["--ely-overlay"],
        "activityBar.background": c["--ely-sunken"],
        "activityBar.foreground": fg,
        "activityBar.inactiveForeground": c["--ely-fg-disabled"],
        "statusBar.background": c["--ely-sunken"],
        "titleBar.activeBackground": c["--ely-sunken"],
        "panel.background": bg,
        "panel.border": c["--ely-border"],
        "panelTitle.activeBorder": c["--ely-accent"],
        "input.background": c["--ely-overlay"],
        "input.border": c["--ely-border"],
        "button.background": c["--ely-accent"],
        "button.foreground": bg,
        "focusBorder": c["--ely-focus"],
        "textLink.foreground": c["--ely-link"],
        "descriptionForeground": c["--ely-fg-muted"],
        "icon.foreground": c["--ely-fg-muted"],
        "errorForeground": c["--ely-danger"],
        "warningForeground": c["--ely-warning"],
    }
    block = {**ui, **term}
    return {
        "workbench.colorCustomizations": {f"[{pkg.title}]": block},
    }


# ------------------------------------------------------------- 壁纸 ----------

#: 天空可用的 token 端点：ansi0（最深）→ background → selection-background（地平线余晖）。
SKY_TINTS = 8


def sky_bands(pkg: tp.Package, horizon: int) -> list[tuple[int, int, str]]:
    """把天空分成若干横带，每带一个色——全部由 token 混出来，没有一支外部色。

    单测拿这份表当「壁纸允许色集」的一半，于是「改了 token 壁纸还留着旧色」这种事
    在测试里过不去：壁纸的每一带都能从 theme.json 重算出来。
    """
    bg, glow = pkg.roles["background"], pkg.roles["selection-background"]
    deep = pkg.ansi[0]
    out: list[tuple[int, int, str]] = []
    for i in range(SKY_TINTS):
        t = (i + 1) / (SKY_TINTS + 1)
        y0 = round(t * horizon * 0.86)
        y1 = round(((i + 2) / (SKY_TINTS + 1)) * horizon * 0.86) if i + 1 < SKY_TINTS else horizon
        # 上 86% 由 ansi0 走到背景色，剩下的贴地一段掺进 selection 色当余晖。
        col = _mix(deep, bg, min(1.0, t * 1.16)) if t < 0.86 else _mix(bg, glow, 0.18)
        out.append((y0, max(y1, y0 + 1), col))
    return out


def wallpaper_palette(pkg: tp.Package) -> set[str]:
    """这张壁纸**能出现**的全部颜色：token 本身 + chrome 派生 + 天空带。测试逐 hex 回对用它。"""
    bg, fg = pkg.roles["background"], pkg.roles["foreground"]
    c = chrome_hexes(bg, fg, pkg.ansi)
    allowed = set(pkg.ansi) | set(pkg.roles.values()) | set(c.values())
    allowed |= {col for _, _, col in sky_bands(pkg, int(pkg.wallpaper["height"] // pkg.wallpaper["pixel"] * 0.66))}
    return {a.lower() for a in allowed}


def wallpaper_svg(pkg: tp.Package) -> str:
    """pixel-night-skyline：一座只用本包 token 上色的夜景天际线。

    全部填色取自 ``roles``/``ansi``/``TINTS`` 派生——所以「token 改了壁纸还留着旧色」这种
    事在 --check 与单测里都过不去（``wallpaper_palette`` 逐 hex 回对）。坐标一律落在
    ``wallpaper.pixel`` 的网格上，配 shape-rendering=crispEdges，与 Monocraft 的点阵字同呼吸。
    """
    if pkg.wallpaper["style"] != PIXEL_STYLE:
        raise ValueError(f"{pkg.id} 的壁纸是 {pkg.wallpaper['style']}，不是像素画，不该调用 wallpaper_svg")
    w = pkg.wallpaper["width"]
    h = pkg.wallpaper["height"]
    px = pkg.wallpaper["pixel"]
    cols, rows = w // px, h // px
    rng = random.Random(pkg.wallpaper["seed"])
    bg, fg = pkg.roles["background"], pkg.roles["foreground"]
    ansi = pkg.ansi
    c = chrome_hexes(bg, fg, ansi)
    horizon = int(rows * 0.66)

    def rgb(var: str) -> str:
        return c[var] if var.startswith("--") else ansi[int(var)]

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
           f'width="{w}" height="{h}" shape-rendering="crispEdges" '
           f'role="img" aria-label="{pkg.title} 夜景天际线">']
    out.append(f"<!-- 生成物，别手改：python scripts/gen_theme_package.py"
               f"（真值 web/desk/assets/themes/{pkg.id}/theme.json，"
               f"只用同一族 token：roles/ansi/chrome tint）-->")

    # 1) 天空：横带全部由 sky_bands() 从 token 混出来，那张表同时是单测的允许色集。
    for y0, y1, col in sky_bands(pkg, horizon):
        out.append(f'<rect x="0" y="{y0 * px}" width="{w}" height="{(y1 - y0) * px}" fill="{col}"/>')
    out.append(f'<rect x="0" y="{horizon * px}" width="{w}" height="{(rows - horizon) * px}" '
               f'fill="{bg}"/>')

    # 2) 星：亮度分三档，用 fg-disabled/fg-subtle/ansi15——都是 token。
    star_colors = [rgb("--ely-fg-disabled"), rgb("--ely-fg-subtle"), ansi[15], ansi[6]]
    weights = [46, 30, 16, 8]
    for _ in range(int(cols * horizon * 0.10)):
        x = rng.randrange(0, cols)
        y = rng.randrange(0, max(1, int(horizon * 0.82)))
        col = rng.choices(star_colors, weights)[0]
        s = rng.choices((1, 1, 1, 2), (70, 15, 10, 5))[0]
        out.append(f'<rect x="{x * px}" y="{y * px}" width="{px * s}" height="{px * s}" fill="{col}"/>')

    # 3) 月：一个点阵圆盘 + 三处环形坑（fg-disabled 上色，不引新色）。
    mr = 7
    mcx, mcy = int(cols * 0.79), int(horizon * 0.30)
    out.append(f'<g fill="{ansi[15]}">')
    for dy in range(-mr, mr + 1):
        span = int((mr * mr - dy * dy) ** 0.5)
        out.append(f'<rect x="{(mcx - span) * px}" y="{(mcy + dy) * px}" '
                   f'width="{(2 * span + 1) * px}" height="{px}" fill="{ansi[15]}"/>')
    out.append("</g>")
    for _ in range(4):
        dx = rng.randrange(-mr + 2, mr - 1)
        dy = rng.randrange(-mr + 2, mr - 1)
        out.append(f'<rect x="{(mcx + dx) * px}" y="{(mcy + dy) * px}" width="{px}" '
                   f'height="{px}" fill="{rgb("--ely-fg-disabled")}"/>')

    # 4) 远山：一层 tint(0.07) 的剪影压在余晖上。
    ridge = rgb("--ely-overlay")
    peak = int(cols * 0.20)
    for x in range(0, int(cols * 0.46)):
        d = abs(x - peak)
        top = horizon - max(0, 9 - d // 2)
        out.append(f'<rect x="{x * px}" y="{top * px}" width="{px}" '
                   f'height="{(rows - top) * px}" fill="{ridge}"/>')

    # 5) 天际线：两排楼，后排淡（tint 0.10）、前排实（ansi0），窗光只有 token 色。
    win_colors = [ansi[3], ansi[3], ansi[3], ansi[6], ansi[5], ansi[15], ansi[2]]
    win_weights = [40, 20, 15, 8, 7, 6, 4]
    for layer, (fill, hmax, step) in enumerate((
            (rgb("--ely-hover"), 13, 3),
            (ansi[0], 19, 2),
    )):
        x = 0
        while x < cols:
            bw = rng.randrange(3, 9)
            bh = rng.randrange(3, hmax)
            top = horizon - bh
            out.append(f'<rect x="{x * px}" y="{top * px}" width="{bw * px}" '
                       f'height="{(rows - top) * px}" fill="{fill}"/>')
            if layer == 1:                     # 只给前排开窗，后排留剪影
                for wx in range(x + 1, x + bw - 1, 2):
                    for wy in range(top + 1, rows - 2):
                        if rng.random() > 0.24:
                            continue
                        out.append(f'<rect x="{wx * px}" y="{wy * px}" width="{px}" '
                                   f'height="{px}" fill="{rng.choices(win_colors, win_weights)[0]}"/>')
                if rng.random() > 0.7:         # 天线
                    out.append(f'<rect x="{(x + bw // 2) * px}" y="{(top - step) * px}" '
                               f'width="{px}" height="{step * px}" fill="{fill}"/>')
            x += bw + 1

    # 6) 前景一条地平亮线（tint 0.26 的强边框色），把天与地切开。
    out.append(f'<rect x="0" y="{horizon * px}" width="{w}" height="{px}" '
               f'fill="{rgb("--ely-border-strong")}"/>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ----------------------------------------------------------- 落盘 / 回对 -------

def outputs(pkgs: list[tp.Package]) -> dict[Path, str]:
    out: dict[Path, str] = {OUT_CSS: render_css(pkgs)}
    for pkg in pkgs:
        d = THEMES_DIR / pkg.id
        out[d / "xterm-theme.json"] = json.dumps(xterm_theme(pkg), ensure_ascii=False, indent=2,
                                                 sort_keys=False) + "\n"
        out[d / "code-server-colors.json"] = json.dumps(code_server_colors(pkg), ensure_ascii=False,
                                                        indent=2) + "\n"
        if pkg.wallpaper["style"] == PIXEL_STYLE:
            out[ASSETS_DIR / pkg.wallpaper["file"]] = wallpaper_svg(pkg)
        # photo：壁纸是仓库里已有的原图，不复制、不重编码，也不写进本映射。
    return out


def check_wallpaper_assets(pkgs: list[tp.Package]) -> list[str]:
    """照片壁纸必须真的在 assets 下，且 index.html 的壁纸层有明确落点。

    像素包由 outputs() 逐字节回对；photo 包是既有资产，生成器不重写它，所以这里单独
    钉住「主题声明 ↔ 页面壁纸层 ↔ 磁盘文件」三者一致：页面若仍渲染 <img>，src 必须
    指向声明的那张；2026-12-27 起桌面/平板改用三端共用的像素星空画布，则
    #desk-wall 里必须备齐 #sky / #skyTwinkle / .desk__shade，避免照片 B 或壁纸层
    整个静默消失这种漂移。
    """
    bad: list[str] = []
    index = INDEX_HTML.read_text(encoding="utf-8")
    for pkg in pkgs:
        if pkg.wallpaper["style"] != PHOTO_STYLE:
            continue
        rel = str(pkg.wallpaper["file"])
        f = ASSETS_DIR / rel
        if not f.is_file():
            bad.append(f"FAIL 缺照片壁纸 {f.relative_to(ROOT)}（{pkg.id} 的 wallpaper.file）")
        elif f.stat().st_size < 1024:
            bad.append(f"FAIL 照片壁纸过小 {f.relative_to(ROOT)} = {f.stat().st_size} B，像没下载完")
        m = re.search(r'<img[^>]*class="desk__wall-img"[^>]*src="([^"]+)"', index, re.S)
        if m is None:
            wall = re.search(r'<div[^>]*id="desk-wall"[^>]*>([\s\S]*?)</div>', index)
            body = wall.group(1) if wall else ""
            missing = [n for n in ('id="sky"', 'id="skyTwinkle"', 'class="desk__shade"')
                       if n not in body]
            if missing:
                bad.append("FAIL index.html 既没有 <img class=\"desk__wall-img\">，"
                           f"#desk-wall 也缺像素星空层 {', '.join(missing)}，壁纸没有落点")
            continue
        want = f"./assets/{rel}"
        if m.group(1) != want:
            bad.append(f"FAIL index.html 的壁纸 src={m.group(1)!r}，与 {pkg.id} 声明的 {want!r} 不一致")
    return bad


def _dumps_cmp(path: Path, want: str) -> str | None:
    """逐字节回对；不同则给一句人话（含第一个差异行），相同返回 None。"""
    if not path.is_file():
        return f"MISSING {path.relative_to(ROOT)}"
    got = path.read_text(encoding="utf-8")
    if got == want:
        return None
    for i, (a, b) in enumerate(zip(got.splitlines(), want.splitlines())):
        if a != b:
            return f"DIFF {path.relative_to(ROOT)}:{i + 1}\n     现稿 {a[:90]!r}\n     应得 {b[:90]!r}"
    return f"DIFF {path.relative_to(ROOT)} 行数不同（现稿 {len(got.splitlines())}，应得 {len(want.splitlines())}）"


def check_font_assets(pkgs: list[tp.Package]) -> list[str]:
    bad: list[str] = []
    for pkg in pkgs:
        for key in ("woff2", "cjk_woff2"):
            f = FONTS_DIR / pkg.font[key]
            if not f.is_file():
                bad.append(f"FAIL 缺字体 {f.relative_to(ROOT)}（{pkg.id} 的 font.{key}）")
            elif f.stat().st_size < 1024:
                bad.append(f"FAIL 字体过小 {f.relative_to(ROOT)} = {f.stat().st_size} B，像没下载完")
        lic = FONTS_DIR / f"{pkg.font['family'].replace(' ', '')}-LICENSE.txt"
        if not lic.is_file():
            bad.append(f"FAIL 缺许可 {lic.relative_to(ROOT)}（{pkg.font['family']}）")
        lic2 = FONTS_DIR / f"{pkg.font['cjk_family'].replace(' ', '')}-LICENSE.txt"
        if not lic2.is_file():
            bad.append(f"FAIL 缺许可 {lic2.relative_to(ROOT)}（{pkg.font['cjk_family']}）")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只回对现稿，不写文件")
    ap.add_argument("--print", dest="show", metavar="ID", help="把某个包的产物打到 stdout")
    args = ap.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Windows 控制台默认 GBK，中文提示会糊
        except (AttributeError, ValueError):
            pass

    try:
        pkgs = list(tp.all_packages())
    except tp.PackageError as exc:
        print(f"包不合格：{exc}", file=sys.stderr)
        return 2

    if args.show:
        pkg = tp.find(args.show)
        if pkg is None:
            print(f"没有这个包：{args.show}", file=sys.stderr)
            return 2
        print(json.dumps({"xterm": xterm_theme(pkg), "code_server": code_server_colors(pkg)},
                         ensure_ascii=False, indent=2))
        return 0

    files = outputs(pkgs)
    if args.check:
        bad = [msg for p in files.values() for msg in []]
        bad += [m for f, want in files.items() if (m := _dumps_cmp(f, want))]
        bad += check_font_assets(pkgs)
        bad += check_wallpaper_assets(pkgs)
        for pkg in pkgs:
            drift = tp.upstream_matches(pkg)
            if drift:
                bad.append(f"FAIL {pkg.id} 与上游 {pkg.upstream_theme} 有未登记的色差：{drift}")
        print("CHECK OK" if not bad else "\n".join(bad))
        return 1 if bad else 0

    for f, text in files.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        print(f"WROTE {f.relative_to(ROOT)}  ({len(text)} B)")
    print(f"共 {len(pkgs)} 个包：{', '.join(p.id for p in pkgs) or '（空）'}")
    return main_check()


def main_check() -> int:
    """写完立刻回对一遍：生成器自己产的稿必须与磁盘一致。"""
    bad: list[str] = []
    pkgs = list(tp.all_packages())
    bad += check_font_assets(pkgs)
    bad += check_wallpaper_assets(pkgs)
    for pkg in pkgs:
        drift = tp.upstream_matches(pkg)
        if drift:
            bad.append(f"FAIL {pkg.id} 与上游 {pkg.upstream_theme} 有未登记的色差：{drift}")
    print("CHECK OK" if not bad else "\n".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
