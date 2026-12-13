#!/usr/bin/env python3
"""ELY 主题 CSS 生成器（E 包 批㊼）：`web/desk/assets/ely/themes/*` → `web/desk/css/ely-theme.css`。

用法（Git Bash，仓库根）：
    python scripts/gen_ely_themes.py            # 重新生成
    python scripts/gen_ely_themes.py --check    # 只校验现稿是否与源文件一致

为什么要有这个生成器：判据是「主题/字体/配色沿用它仓库的，一个都不要改」。手抄 12×22 个
hex 早晚出错，而且错了没人能发现。生成器让 CSS 里的每一个色**只能**来自 vendored 文件，
`--check` 再把现稿逐色回对一遍，改动上游文件或手改 CSS 都会当场红。

口径来源：
* 16 色 + 6 角色色 —— `src/themes/mod.rs:178–219`（经 backends/ely_themes.py 同一份解析器）。
* chrome 派生 `tint(share)=bg.mix(fg,share)`、`wash(c)=bg.mix(c,0.18)` —— `src/themes/chrome.rs:21–55`。
  混合空间上游藏在 gpui 里、本机不可核；这里取 **sRGB γ 空间线性插值**，
  依据是 `tasks/acceptance.md:82` 实测边框色 `#37384A` 恰等于 mocha `#1e1e2e`→`#cdd6f4` 14% 的
  γ 混色结果（R54.5→37 G55.8→38 B76.0→4C）。**这是推断，不是对 gpui 的复现**，故用 CSS
  `color-mix(in srgb, …)` 把公式留在成品里，一眼可查、要换口径只改一处。
* `ely-dark` / `ely-light` 曾按上游内置款登记在清单里，但 16+6 色住在未随附的
  ely_gpui_component 里、本机永远核不到 ⇒ 2026-11-21 做减法删掉，本文件只写有值的 12 款。
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from edesk.backends import ely_themes as et  # noqa: E402

OUT = ROOT / "web" / "desk" / "css" / "ely-theme.css"

#: chrome.rs 的 tint(share)：share 是 fg 的占比，CSS 里写成「bg 占 100-share」。
TINTS = {
    "--ely-sunken": 0.03,
    "--ely-overlay": 0.07,
    "--ely-hover": 0.10,
    "--ely-active": 0.15,
    "--ely-border": 0.14,
    "--ely-border-strong": 0.26,
    "--ely-fg-muted": 0.80,
    "--ely-fg-subtle": 0.62,
    "--ely-fg-disabled": 0.36,
    "--ely-accent-hover": 0.85,
    "--ely-tooltip-bg": 0.20,
    # 主题预览卡左色条（appearance.rs:270 附近 bg.mix(fg, 0.06)）：不另抄一遍，走同一张表。
    "--ely-rail": 0.06,
}
WASHES = {  # wash(c) = bg.mix(c, 0.18)
    "--ely-success-subtle": "--t-2",
    "--ely-warning-subtle": "--t-3",
    "--ely-danger-subtle": "--t-1",
    "--ely-info-subtle": "--t-4",
}


def block(theme: et.Theme) -> str:
    """一个 vendored 主题 → 一个 `[data-ely-theme="id"]` 块。

    选择器不限定在 `html` 上：设置页的主题预览卡自己挂 `data-ely-theme`，
    靠 CSS 自定义属性的继承拿到同一族色，JS 因此一个色值都不写（W-0）。
    """
    lines = [f'[data-ely-theme="{theme.id}"] {{',
             f'  /* 源 web/desk/assets/ely/themes/{theme.id}（逐字节等于上游） */']
    roles = theme.roles
    lines += [
        f"  --ely-bg: {roles['background']};",
        f"  --ely-fg: {roles['foreground']};",
        f"  --ely-cursor: {roles['cursor-color']};",
        f"  --ely-cursor-text: {roles['cursor-text']};",
        f"  --ely-sel-bg: {roles['selection-background']};",
        f"  --ely-sel-fg: {roles['selection-foreground']};",
    ]
    lines.append("  /* ANSI 0..15：上游 palette 原值，不派生、不改明度带 */")
    for i, hexv in enumerate(theme.ansi):
        lines.append(f"  --t-{i}: {hexv};")
    lines.append(f"  --ely-dark: {'1' if theme.is_dark() else '0'};")
    lines.append("}")
    return "\n".join(lines)


def fonts() -> str:
    """上游随包四款（app.rs:29–39）：正体由 Nerd Font Mono Regular 承担，图标同族兜底。"""
    fam = "../assets/ely/fonts/"
    return """
/* ---- 字体：上游 assets/fonts/* 四个 TTF，按字节 vendored ---------------------
   上游 MONO = "JetBrains Mono"（view.rs:43），ICONS = "JetBrainsMono Nerd Font Mono"
   （view.rs:40，私用区字形走它，paint.rs:189–214）。包里**没有** plain Regular，
   正体 400 就是 Nerd Font Mono Regular——照搬，不拿系统的 IBM Plex 顶。 ---- */
@font-face {
  font-family: "JetBrains Mono";
  src: url('%sJetBrainsMonoNerdFontMono-Regular.ttf') format('truetype');
  font-weight: 400; font-style: normal; font-display: block;
}
@font-face {
  font-family: "JetBrains Mono";
  src: url('%sJetBrainsMono-Bold.ttf') format('truetype');
  font-weight: 700; font-style: normal; font-display: block;
}
@font-face {
  font-family: "JetBrains Mono";
  src: url('%sJetBrainsMono-Italic.ttf') format('truetype');
  font-weight: 400; font-style: italic; font-display: block;
}
@font-face {
  font-family: "JetBrains Mono";
  src: url('%sJetBrainsMono-BoldItalic.ttf') format('truetype');
  font-weight: 700; font-style: italic; font-display: block;
}
@font-face {
  font-family: "JetBrainsMono Nerd Font Mono";
  src: url('%sJetBrainsMonoNerdFontMono-Regular.ttf') format('truetype');
  font-weight: 400; font-style: normal; font-display: block;
}
""" % (fam, fam, fam, fam, fam)


def render() -> str:
    themes = list(et.all_themes())
    head = f"""/* 生成物，别手改：python scripts/gen_ely_themes.py
   色值唯一来源 = web/desk/assets/ely/themes/*（sha256 等于上游仓库）；
   回对校验 = python scripts/gen_ely_themes.py --check（tests/test_ely_themes.py 也钉）。
   生效开关 = 元素上的 data-ely-theme 属性：没挂时本文件一条规则都不改我方现有观感；
   挂在 <html> 上＝全局，挂在设置页预览卡上＝只喂那一张卡（自定义属性继承）。 */
{fonts()}
/* ---- chrome 派生（chrome.rs:21–55）：share 全是 fg/c 的占比，写死在公式里 -------
   ⚠️ 混合空间系推断（gpui Hsla::mix 不可核），口径见 scripts/gen_ely_themes.py 头注。 ---- */
[data-ely-theme] {{
  --ely-surface: var(--ely-bg);
  --ely-on-accent: var(--ely-bg);
  --ely-fg2: var(--ely-fg);
  --ely-accent: var(--ely-fg);            /* chrome.rs:36 accent = fg，不是彩色 */
  --ely-tooltip-fg: var(--ely-fg);
  --ely-focus: var(--t-4);                /* :39 focus = ansi[4] */
  --ely-link: var(--t-12);                /* :40 link = ansi[12] */
  --ely-success: var(--t-2);
  --ely-warning: var(--t-3);
  --ely-danger: var(--t-1);
  --ely-info: var(--t-4);
  --ely-selection: color-mix(in srgb, transparent 60%, var(--ely-sel-bg));  /* selection.alpha(0.4) */
{chr(10).join(f'  {k}: color-mix(in srgb, var(--ely-bg) {round((1 - s) * 100, 2)}%, var(--ely-fg));'
              for k, s in TINTS.items())}
{chr(10).join(f'  {k}: color-mix(in srgb, var(--ely-bg) 82%, var({v}));'
              for k, v in WASHES.items())}
}}
/* chart[8]（chrome.rs:53–55）与 syntax 表（:57–71）留作 E4 设置页取色用。 */

/* ---- 12 款 vendored 主题：按上游 THEMES 顺序 ---- */
"""
    body = "\n\n".join(block(t) for t in themes)
    tail = """


/* ---- 上游内置两款 ely-dark / ely-light：2026-11-21 做减法从清单删掉 --------------
   它们的 16+6 色住在未随附的 ely_gpui_component 里，核不到就不编；
   于是本文件只写有值的 12 款，一款不落空、也不需要「色值待核」的占位观感。 ---- */
"""
    return head + "\n" + body + tail + "\n"


def parse_generated(text: str) -> dict[str, dict[str, str]]:
    """把现稿读回成 {theme_id: {var: hex}}，供 --check 与单测逐色回对。"""
    out: dict[str, dict[str, str]] = {}
    current = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith('[data-ely-theme="'):
            current = s.split('="', 1)[1].split('"', 1)[0]
            out[current] = {}
            continue
        if current and s.startswith(("--", "}")):
            if s == "}":
                current = None
            elif s.endswith(";"):
                key, _, val = s[:-1].partition(":")
                if val.strip().startswith("#"):
                    out[current][key.strip()] = val.strip()
    return out


def check() -> int:
    if not OUT.is_file():
        print(f"MISSING {OUT}")
        return 1
    got = parse_generated(OUT.read_text(encoding="utf-8"))
    bad = 0
    for theme in et.all_themes():
        expect = {f"--t-{i}": v for i, v in enumerate(theme.ansi)}
        expect.update({
            "--ely-bg": theme.roles["background"],
            "--ely-fg": theme.roles["foreground"],
            "--ely-cursor": theme.roles["cursor-color"],
            "--ely-cursor-text": theme.roles["cursor-text"],
            "--ely-sel-bg": theme.roles["selection-background"],
            "--ely-sel-fg": theme.roles["selection-foreground"],
        })
        found = got.get(theme.id)
        if found is None:
            print(f"FAIL {theme.id} 整块缺席")
            bad += 1
            continue
        for var, want in expect.items():
            if found.get(var, "").lower() != want.lower():
                print(f"FAIL {theme.id} {var} 现稿 {found.get(var)} ≠ 源 {want}")
                bad += 1
    oracle = "#37384a"   # acceptance.md:82 实测边框色，反证 sRGB γ 混色口径
    mocha = et.find("catppuccin-mocha")
    r = _mix(mocha.roles["background"], mocha.roles["foreground"], 0.14)
    if r != oracle:
        print(f"FAIL tint(0.14) oracle: 算出 {r}，实测 {oracle}")
        bad += 1
    print("CHECK OK" if not bad else f"CHECK {bad} 处不一致")
    return 1 if bad else 0


def _mix(bg: str, fg: str, share: float) -> str:
    chans = []
    for i in (1, 3, 5):
        a, b = int(bg[i:i + 2], 16), int(fg[i:i + 2], 16)
        # 四舍五入取半上（round-half-up）：mocha tint(0.14) 的 R 通道正好落在 54.5，
        # 而 acceptance.md:82 的实测边框色是 0x37=55——Python 内建 round() 的银行家舍入
        # 会取 54（#36384a），oracle 当场红。这不是口味，是上游取整口径的证据。
        chans.append(math.floor(a * (1 - share) + b * share + 0.5))
    return "#" + "".join(f"{c:02x}" for c in chans)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只回对现稿，不写文件")
    args = ap.parse_args()
    if args.check:
        return check()
    OUT.write_text(render(), encoding="utf-8")
    print(f"WROTE {OUT.relative_to(ROOT)}  ({len(et.all_themes())} 款主题，逐款写入色值)")
    return check()


if __name__ == "__main__":
    raise SystemExit(main())
