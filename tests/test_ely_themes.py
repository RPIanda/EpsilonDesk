"""ELY 主题还原的机验（E 包 批㊼）。

判据是用户口径「主题、字体、配色沿用它仓库的，一个都不要改」。「不改」不能靠人眼，
所以这里钉三层：

1. vendored 文件本身能被上游口径解析（16 palette + 6 角色，缺一即废）；
2. 生成物 `web/desk/css/ely-theme.css` 的每一个 hex 回对 vendored 文件；
3. **原型页手抄的 THEMES 数组**也回对 vendored 文件——它是人手敲进 html 的，
   正是最容易悄悄改了一个字节的地方；不一致就点名，不静默。

另外把上游 `themes/tests.rs:56–61` 的「恰好四款浅色」和 `tasks/acceptance.md:82`
的实测边框色 `#37384A` 当外部断言用：前者证明我方端口对 is_dark 的复现没错，
后者证明 sRGB γ 混色口径（tint）与真程序取色一致。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_SCRIPTS = _ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from edesk.backends import ely_themes as et  # noqa: E402

import gen_ely_themes as gen  # noqa: E402

CSS = _ROOT / "web" / "desk" / "css" / "ely-theme.css"
PROTOTYPE = _ROOT / "tests" / "fixtures" / "ely-terminal-prototype.html"


class VendoredFiles(unittest.TestCase):
    def test_registry_order_matches_upstream(self):
        """清单＝上游 FILES 表里有随附色值的那 12 款，顺序照 mod.rs:46–108。

        Ely 两款（ely-dark / ely-light）2026-11-21 做减法删掉：色住在未随附的
        ely_gpui_component 里、本机核不到，留在清单里就是一张画不出色的空白卡。
        """
        ids = [t.id for t in et.all_themes()]
        self.assertEqual(ids, [i for i, _ in et.FILE_IDS])
        self.assertEqual(len(ids), 12)
        self.assertNotIn("ely-dark", ids)
        self.assertNotIn("ely-light", ids)

    def test_every_vendored_file_parses_with_16_plus_6(self):
        for theme in et.all_themes():
            self.assertEqual(len(theme.ansi), 16, theme.id)
            self.assertEqual(tuple(theme.roles), et.ROLE_KEYS, theme.id)
            for value in list(theme.ansi) + list(theme.roles.values()):
                self.assertRegex(value, r"^#[0-9a-f]{6}$", theme.id)

    def test_light_set_is_exactly_upstreams_three(self):
        """themes/tests.rs:56–61 的浅色三支（去掉色值核不到、已删的 ely-light）。"""
        self.assertEqual(
            [t.id for t in et.all_themes() if t.is_light],
            ["catppuccin-latte", "solarized-light", "one-light"],
        )


class ParserStrictness(unittest.TestCase):
    """上游 parse()/hex() 的四道门，一条都不许宽容。"""

    base = [f"palette = {i}=#{i:02x}{i:02x}{i:02x}" for i in range(16)]

    def full(self, **over):
        roles = {"background": "#101010", "foreground": "#e0e0e0", "cursor-color": "#ffffff",
                 "cursor-text": "#000000", "selection-background": "#333333",
                 "selection-foreground": "#eeeeee"}
        roles.update(over)
        return "\n".join(self.base + [f"{k} = {v}" for k, v in roles.items()])

    def test_accepts_a_complete_file(self):
        theme = et.load_file(self.full(), "t", "T")
        self.assertEqual(theme.ansi[3], "#030303")
        self.assertEqual(theme.roles["background"], "#101010")

    def test_rejects_hex_without_hash_or_wrong_length(self):
        for bad in ("101010", "#10101", "#1010101"):
            with self.assertRaises(et.ThemeError):
                et.load_file(self.full(background=bad), "t", "T")

    def test_rejects_missing_role_key(self):
        for key in et.ROLE_KEYS:
            text = "\n".join(line for line in self.full().splitlines()
                             if not line.startswith(f"{key} ="))
            with self.assertRaises(et.ThemeError, msg=key):
                et.load_file(text, "t", "T")

    def test_rejects_missing_palette_slot(self):
        text = "\n".join(line for line in self.full().splitlines()
                         if not line.startswith("palette = 7="))
        with self.assertRaises(et.ThemeError):
            et.load_file(text, "t", "T")

    def test_rejects_index_past_15(self):
        text = self.full() + "\npalette = 16=#ffffff"
        with self.assertRaises(et.ThemeError):
            et.load_file(text, "t", "T")

    def test_rejects_line_without_equals(self):
        with self.assertRaises(et.ThemeError):
            et.load_file(self.full() + "\nno separator here", "t", "T")

    def test_duplicate_role_key_keeps_first(self):
        """上游 keys.push 全收、取值用 find ⇒ 同名键先到先得（mod.rs:196–201）。"""
        text = self.full() + "\nbackground = #ffffff"
        self.assertEqual(et.load_file(text, "t", "T").roles["background"], "#101010")

    def test_duplicate_palette_index_keeps_last(self):
        text = self.full() + "\npalette = 0=#ff0000"
        self.assertEqual(et.load_file(text, "t", "T").ansi[0], "#ff0000")


class GeneratedCss(unittest.TestCase):
    def test_css_matches_vendored_bytes(self):
        self.assertTrue(CSS.is_file(), "先跑 python scripts/gen_ely_themes.py")
        got = gen.parse_generated(CSS.read_text(encoding="utf-8"))
        for theme in et.all_themes():
            expect = {f"--t-{i}": v.lower() for i, v in enumerate(theme.ansi)}
            expect["--ely-bg"] = theme.roles["background"].lower()
            expect["--ely-fg"] = theme.roles["foreground"].lower()
            expect["--ely-cursor"] = theme.roles["cursor-color"].lower()
            expect["--ely-cursor-text"] = theme.roles["cursor-text"].lower()
            expect["--ely-sel-bg"] = theme.roles["selection-background"].lower()
            expect["--ely-sel-fg"] = theme.roles["selection-foreground"].lower()
            self.assertEqual(got.get(theme.id, {}), expect, theme.id)

    def test_tint_oracle_from_acceptance_notes(self):
        """tasks/acceptance.md:82 实测边框色：mocha tint(0.14) == #37384A。"""
        mocha = et.find("catppuccin-mocha")
        self.assertEqual(gen._mix(mocha.roles["background"], mocha.roles["foreground"], 0.14),
                         "#37384a")

    def test_font_faces_point_at_vendored_ttf(self):
        css = CSS.read_text(encoding="utf-8")
        self.assertEqual(css.count('@font-face'), 5)
        self.assertNotIn("url('url(", css)  # 生成器曾把 url() 套了两层
        for name in ("JetBrainsMono-Bold.ttf", "JetBrainsMono-Italic.ttf",
                     "JetBrainsMono-BoldItalic.ttf", "JetBrainsMonoNerdFontMono-Regular.ttf"):
            self.assertIn(name, css)
            self.assertTrue((_ROOT / "web" / "desk" / "assets" / "ely" / "fonts" / name).is_file(),
                            name)


class PrototypeArray(unittest.TestCase):
    """原型页的 THEMES 是人手敲的——逐色回对 vendored 文件，悄悄改了必须红。"""

    def test_prototype_hexes_match_sources(self):
        text = PROTOTYPE.read_text(encoding="utf-8")
        block = re.search(r"const THEMES=\[(.*?)\n\];", text, re.S)
        self.assertIsNotNone(block, "原型页的 THEMES 数组不见了")
        entries = re.findall(
            r'\{id:"([^"]+)"[^}]*?bg:"(#[0-9a-fA-F]{6})"[^}]*?fg:"(#[0-9a-fA-F]{6})"'
            r'[^}]*?cur:"(#[0-9a-fA-F]{6})"[^}]*?curt:"(#[0-9a-fA-F]{6})"'
            r'[^}]*?sel:"(#[0-9a-fA-F]{6})"[^}]*?selfg:"(#[0-9a-fA-F]{6})"'
            r'[^}]*?p:\[(.*?)\]\}', block.group(1), re.S)
        self.assertEqual(len(entries), 12, "原型页应带 12 款有值主题")
        bad = []
        for theme_id, bg, fg, cur, curt, sel, selfg, palette in entries:
            theme = et.find(theme_id)
            self.assertIsNotNone(theme, theme_id)
            found = re.findall(r"#[0-9a-fA-F]{6}", palette)
            if len(found) != 16:
                bad.append(f"{theme_id}: palette 只有 {len(found)} 色")
                continue
            pairs = list(zip([f"p[{i}]" for i in range(16)], [c.lower() for c in found]))
            pairs += [("bg", bg.lower()), ("fg", fg.lower()), ("cur", cur.lower()),
                      ("curt", curt.lower()), ("sel", sel.lower()), ("selfg", selfg.lower())]
            want = {f"p[{i}]": c.lower() for i, c in enumerate(theme.ansi)}
            want.update({"bg": theme.roles["background"], "fg": theme.roles["foreground"],
                         "cur": theme.roles["cursor-color"], "curt": theme.roles["cursor-text"],
                         "sel": theme.roles["selection-background"],
                         "selfg": theme.roles["selection-foreground"]})
            bad += [f"{theme_id} {k} 原型 {have} ≠ 源 {want[k]}"
                    for k, have in pairs if have != want[k]]
        self.assertEqual(bad, [], "原型页手抄色值与 vendored 源文件不一致：\n" + "\n".join(bad))


if __name__ == "__main__":
    unittest.main()
