"""主题包的机验（E 包 item 4，2026-12-11）。

用户给这一项的验收原话是两条：**「改一个 token 三处同步」**与**「CJK/emoji 对齐、对比度达标」**，
外加「字号整数、连字关闭、量出单元格宽度、把 woff2 随项目打包、主题包与壁纸/字体绑定、保留许可证和作者」。
这里逐条钉成断言，分五组：

1. **包本身合格**：能被严格口径解析；22 色与上游 vendored 文件逐字节相同（要偏离得先在
   ``deviation`` 里点名）；字体那组数落在设置层的合法区间内。
2. **一份 JSON 生成多处**：CSS / xterm.js / code-server 三个产物必须与磁盘现稿逐字节一致；
   像素包另加壁纸 SVG，photo 包则核「theme.json ↔ index.html <img> ↔ assets 原图」三者一致。
   手改 CSS 或忘了重跑生成器当场红；再把 ``roles.background`` 换成探针色，生成物同时出现
   探针色（像素包的壁纸也换底），这就是「改一个 token 三处同步」的机验版。
3. **颜色够用**：角色色两两对比度、ANSI 彩色的可读性，全按 WCAG 相对亮度实算，门槛写在测试里。
4. **字体随包**：两个 woff2 在场、非空、许可证正文与署名在场；有 fontTools 时逐条复量度量
   （upem / advance），并确认 Monocraft 真的没有表格线与中文——那正是必须有回退字体的理由。
   没有 fontTools 时这一条 skip，不假绿。
5. **接线没漏**：生成的 CSS 在两份 html 里都排在 ely-theme.css 之后；term.js 的字体栈引用了
   包给的 ``--term-font-grid`` / ``--term-font-cjk``；CSS 里没有任何外链（CSP ``font-src 'self'``）。
6. **字体是全机合同、且只有一个来源**（2026-12-12 用户口径「一处声明就能直接使用」「整个桌面
   共用一套主题」）：族名只许出现在 ``theme.json`` 与生成物 ``theme-package.css`` 里，
   ``tokens.css`` 与各 app 的样式都不许写死；字体层整段挂 ``:root``（主题块里不许有字体 var）；
   JS 不再从设置里拼字体栈；``ely-settings.json`` 不落 ``font_*`` 四键。再加网格脸与 term.js 那两支
   local 脸都不吃 ASCII——拉丁必须实际由 Monocraft 渲染，``0.6667em`` 那条宽度判据才立得住。
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / "src"), str(_ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from edesk.backends import ely_settings  # noqa: E402
from edesk.backends import theme_packages as tp  # noqa: E402

import gen_theme_package as gen  # noqa: E402
import gen_ely_themes as elygen  # noqa: E402

CSS = _ROOT / "web" / "desk" / "css" / "theme-package.css"
PKG_ID = "tokyo-night"

try:                                    # 度量复量只在装了 fontTools 的机器上做
    from fontTools.ttLib import TTFont  # noqa: F401
    HAVE_FONTS = True
except ImportError:                     # pragma: no cover
    HAVE_FONTS = False


def pkg():
    p = tp.find(PKG_ID)
    assert p is not None, f"没有主题包 {PKG_ID}"
    return p


class PackageValidity(unittest.TestCase):
    def test_at_least_one_package_exists(self):
        ids = [p.id for p in tp.all_packages()]
        self.assertIn(PKG_ID, ids, "web/desk/assets/themes/ 下一个包都没有")

    def test_colors_identical_to_upstream_unless_declared(self):
        """22 色与 vendored 上游文件一致；不一致只允许出现在 deviation 点名的键上。"""
        for p in tp.all_packages():
            drift = tp.upstream_matches(p)
            self.assertEqual(drift, [], f"{p.id} 悄悄改了上游色（未登记 deviation）：{drift}")
            for key in p.deviation:
                self.assertIn(".", key, f"{p.id} 的 deviation 键名要写成 roles.x / ansi[i]")

    def test_schema_rejects_unknown_and_malformed(self):
        raw = json.loads(pkg().source.read_text(encoding="utf-8"))
        good = json.dumps(raw)
        tp.load_file(good)                                   # 基线：现稿能过
        for mutate, why in (
            (lambda d: d.update(surely_unknown_field=1), "不认识的键"),
            (lambda d: d["roles"].pop("cursor-text"), "角色色缺一"),
            (lambda d: d["ansi"].__setitem__(3, "#abc"), "hex 不是六位"),
            (lambda d: d["ansi"].pop(), "ANSI 不满 16"),
            (lambda d: d["font"].update(size=15.5), "字号不是整数"),
            (lambda d: d["font"].update(line_height=3.0), "行高越出设置层区间"),
            (lambda d: d["font"].update(woff2="monocraft.ttf"), "打包的不是 woff2"),
            (lambda d: d.pop("wallpaper"), "没绑壁纸"),
            (lambda d: d["wallpaper"].update(file="../outside.webp"), "壁纸路径不许跳出 assets"),
            (lambda d: d["wallpaper"].update(style="canvas"), "不认识的壁纸风格"),
            (lambda d: d.pop("font"), "没绑字体"),
            (lambda d: d["font"].update(grid_unicode_ranges="U+2500-"), "unicode-range 写坏"),
            (lambda d: d.update(id="Tokyo Night"), "id 不能直接写进选择器"),
        ):
            bad = json.loads(good)
            mutate(bad)
            with self.assertRaises(tp.PackageError, msg=why):
                tp.load_file(json.dumps(bad))

    def test_font_binding_is_within_settings_ranges(self):
        """包写的字体数必须能被设置层收下——否则命令跑完 /ely/settings 就 400。"""
        f = pkg().font
        self.assertIsInstance(f["size"], int)
        lo, hi = ely_settings.RANGES["font_size"]
        self.assertTrue(lo <= f["size"] <= hi)
        lo, hi = ely_settings.RANGES["line_height"]
        self.assertTrue(lo <= f["line_height"] <= hi)
        self.assertFalse(f["ligatures"], "用户口径：连字关闭")
        s = ely_settings.from_dict({**ely_settings.Settings().to_dict(),
                                    **tp.theme_font(pkg())})
        self.assertEqual((s.font_family, s.font_size, s.ligatures),
                         (f["family"], f["size"], False))


class GeneratedOutputs(unittest.TestCase):
    def test_every_artifact_matches_disk(self):
        """CSS/xterm/code-server（像素包另加壁纸 SVG）逐字节回对现稿：
        手改生成物、或改了 JSON 忘了重跑，都在这里红。"""
        files = gen.outputs(list(tp.all_packages()))
        self.assertTrue(files, "生成器一个文件都没产")
        for path, want in files.items():
            self.assertTrue(path.is_file(), f"缺产物 {path.relative_to(_ROOT)}")
            got = path.read_text(encoding="utf-8")
            if got != want:
                first = next((i + 1 for i, (a, b) in enumerate(zip(got.splitlines(),
                                                                   want.splitlines())) if a != b), 1)
                self.fail(f"{path.relative_to(_ROOT)}:{first} 与 theme.json 不一致——"
                          f"跑 python scripts/gen_theme_package.py")

    def test_one_token_changes_all_outputs(self):
        """验收原话「改一个 token 三处同步」：探针色必须同时出现在 CSS/xterm/code-server/像素壁纸。"""
        probe = "#7F1D5A"
        raw = json.loads(pkg().source.read_text(encoding="utf-8"))
        self.assertNotIn(probe.lower(), json.dumps(raw).lower(), "探针色不该已在包里")
        raw["roles"]["background"] = probe
        tmp = Path(gen.THEMES_DIR) / "_probe"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            (tmp / "theme.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            p = tp.load_file((tmp / "theme.json").read_text(encoding="utf-8"), tmp / "theme.json")
            css = gen.render_css([p])
            self.assertIn(probe.lower(), css, "CSS 变量没跟上")
            self.assertEqual(gen.xterm_theme(p)["background"], probe.lower(), "xterm.js 主题没跟上")
            block = gen.code_server_colors(p)["workbench.colorCustomizations"][f"[{p.title}]"]
            self.assertEqual(block["terminal.background"], probe.lower(), "code-server 终端色没跟上")
            self.assertEqual(block["editor.background"], probe.lower(), "code-server 编辑器色没跟上")
            # 默认包现在是 photo：壁纸不跟 token 走，但像素包仍须换底。用同一份包换
            # style 探针验证生成器本身，别让「默认包恰好是照片」把这条能力测丢。
            if p.wallpaper["style"] == gen.PIXEL_STYLE:
                pixel = p
            else:
                from dataclasses import replace
                pixel = replace(p, wallpaper={**p.wallpaper, "style": gen.PIXEL_STYLE,
                                              "file": "themes/_probe/wallpaper.svg"})
            self.assertIn(probe.lower(), gen.wallpaper_svg(pixel), "壁纸没跟上（同一族色应当换底）")
            # 派生色也必须跟着动：tint(0.14) 是从 bg 混出来的，探针下它不该等于原稿
            bg0 = pkg().roles["background"]
            self.assertNotEqual(elygen._mix(probe.lower(), p.roles["foreground"], 0.14),
                                elygen._mix(bg0, p.roles["foreground"], 0.14))
        finally:
            (tmp / "theme.json").unlink(missing_ok=True)
            tmp.rmdir()

    def test_generated_css_has_no_external_urls(self):
        """CSP 是 font-src 'self'；外链字体会静默挂掉，所以生成物里不许出现 http(s)。"""
        text = CSS.read_text(encoding="utf-8")
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)
        self.assertIn("url('../assets/fonts/monocraft-400.woff2')", text)

    def test_xterm_and_code_server_shapes(self):
        p = pkg()
        x = gen.xterm_theme(p)
        for key in ("background", "foreground", "cursor", "cursorAccent", "selectionBackground"):
            self.assertTrue(re.fullmatch(r"#[0-9a-f]{6}", x[key]), f"xterm {key} 形状不对")
        self.assertEqual(x["black"], p.ansi[0])
        self.assertEqual(x["brightWhite"], p.ansi[15])
        # 6 个角色键（background/foreground/cursor/cursorAccent/selection/selectionBackground）+ 16 色
        self.assertEqual(len(x), 6 + 16)
        block = gen.code_server_colors(p)["workbench.colorCustomizations"][f"[{p.title}]"]
        self.assertTrue(all(re.fullmatch(r"#[0-9a-f]{6}", v) for v in block.values()),
                        "code-server 只吃 #rrggbb，别把 color-mix 漏进去")
        self.assertEqual(block["terminal.ansiRed"], p.ansi[1])
        self.assertEqual(block["terminal.background"], p.roles["background"])


class ColorQuality(unittest.TestCase):
    def test_role_contrast(self):
        p = pkg()
        r = tp.contrast_ratio
        bg, fg = p.roles["background"], p.roles["foreground"]
        self.assertGreaterEqual(r(fg, bg), 7.0, "正文/底色要到 AAA")
        self.assertGreaterEqual(r(p.roles["cursor-text"], p.roles["cursor-color"]), 4.5)
        self.assertGreaterEqual(r(p.roles["selection-foreground"],
                                  p.roles["selection-background"]), 4.5)

    def test_ansi_colors_are_readable_on_background(self):
        """1–7 与 9–15 都当过文本色用；0 与 8 按定义就是暗的（底色与灰），不参与断言。"""
        p = pkg()
        bg = p.roles["background"]
        weak = [(i, round(tp.contrast_ratio(v, bg), 2))
                for i, v in enumerate(p.ansi) if i not in (0, 8) and tp.contrast_ratio(v, bg) < 4.5]
        self.assertEqual(weak, [], f"这些 ANSI 色在底色上读不清：{weak}")

    def test_archived_pixel_wallpaper_keeps_package_palette(self):
        """旧像素壁纸留在 assets 存档，不参与默认绑定；它的颜色仍须只来自本包 token。"""
        p = pkg()
        svg = (gen.THEMES_DIR / p.id / "wallpaper-tokyo-night.svg").read_text(encoding="utf-8")
        used = {m.lower() for m in re.findall(r"#[0-9a-fA-F]{6}", svg)}
        allowed = gen.wallpaper_palette(p)
        self.assertFalse(used - allowed, f"壁纸里出现包外颜色：{sorted(used - allowed)}")
        self.assertIn(p.roles["background"], used, "壁纸没用包里的底色，说明它没跟着 token 走")

    def test_pixel_nebula_wallpaper_bound_on_all_shells(self):
        """默认主题绑定 1440×810 像素星云；桌面/平板与手机都渲染同一张静态图。

        2026-12-31 用户指认壁纸是像素星云（README 截图背景源图）：
        theme.json 的 wallpaper.file 指向 wallpaper-pixel-nebula.png，
        index.html 的 #desk-wall 与 mobile.html 的 #desk 都用
        <img class="desk__wall-img"> 铺这张图；火箭照片与旧像素 SVG 留在 assets 存档。
        """
        p = pkg()
        self.assertEqual(p.wallpaper["style"], gen.PHOTO_STYLE)
        self.assertEqual(p.wallpaper["file"], "wallpaper-pixel-nebula.png")
        self.assertEqual((p.wallpaper["width"], p.wallpaper["height"]), (1440, 810))
        asset = gen.ASSETS_DIR / p.wallpaper["file"]
        self.assertTrue(asset.is_file(), f"缺静态壁纸 {asset}")
        self.assertGreater(asset.stat().st_size, 100_000, "像素星云壁纸小得像缩略图")
        self.assertEqual(gen.check_wallpaper_assets(list(tp.all_packages())), [])
        self.assertTrue((gen.ASSETS_DIR / "wallpaper-liftoff-dusk.webp").is_file(),
                        "旧的火箭照片被删了；用户要求保留存档")

        text = CSS.read_text(encoding="utf-8")
        block = text.split('html[data-ely-theme="tokyo-night"]', 1)[1]
        self.assertIn("url('../assets/wallpaper-pixel-nebula.png')", block)
        self.assertNotIn(".desk__wall::before", block, "photo 不应再生成伪元素壁纸")
        self.assertNotIn(".desk__wall-img { visibility: hidden; }", block,
                         "photo 不应把主题声明的壁纸隐藏")
        self.assertIn('html[data-ely-theme="tokyo-night"] .desk__wall-img {', block)
        self.assertIn("visibility: visible;", block)
        self.assertIn("image-rendering: auto;", block)
        self.assertTrue((gen.THEMES_DIR / p.id / "wallpaper-tokyo-night.svg").is_file(),
                        "旧的像素 SVG 被删了；用户要求保留存档")

        for name, container in (("index.html", r'<div[^>]*id="desk-wall"[^>]*>([\s\S]*?)</div>'),
                                ("mobile.html", r'<section[^>]*id="desk"[^>]*>([\s\S]*?)</section>')):
            html = (_ROOT / "web" / "desk" / name).read_text(encoding="utf-8")
            wall = re.search(container, html)
            self.assertIsNotNone(wall, f"{name} 缺桌面壁纸容器")
            body = wall.group(1)
            self.assertRegex(body, r'<img class="desk__wall-img" src="\./assets/wallpaper-pixel-nebula\.png"',
                             f"{name} 的壁纸层没挂像素星云")
            self.assertNotIn("<canvas", body, f"{name} 的壁纸层已恢复静态图，不再放程序化画布")
            self.assertNotIn("desk__shade", body, f"{name} 的壁纸层不再有画布暗角层")
        self.assertFalse((_ROOT / "web" / "desk" / "js" / "mobile_sky.js").exists(),
                         "mobile_sky.js 已无引用，应删除")


@unittest.skipUnless(HAVE_FONTS, "这台机器没装 fontTools，度量与文件指纹交给另一条门（--check）")
class FontAssets(unittest.TestCase):
    def test_package_declares_files_that_exist(self):
        self.assertEqual(gen.check_font_assets(list(tp.all_packages())), [])

    def test_measured_advances_match_the_package(self):
        """size-adjust 的地基：两个 woff2 的真实 advance 必须等于 theme.json 里写的那组数。"""
        p = pkg()
        main = TTFont(str(gen.FONTS_DIR / p.font["woff2"]))
        alt = TTFont(str(gen.FONTS_DIR / p.font["cjk_woff2"]))
        self.assertEqual(main['head'].unitsPerEm, p.font["units_per_em"])
        self.assertEqual(alt['head'].unitsPerEm, p.font["cjk_units_per_em"])
        self.assertEqual(main['hmtx'][main.getBestCmap()[0x4D]][0], p.font["cell_advance_units"])
        self.assertEqual(alt['hmtx'][alt.getBestCmap()[0x4D]][0], p.font["cjk_advance_units"])
        self.assertEqual(tp.grid_scale_pct(p), 133.3333)

    def test_grid_face_only_claims_one_cell_codepoints(self):
        """网格脸只许接管「回退字体里正好一格」的码点。

        回退字体里 1em 的符号（← → ■ ▲ ● — … ★ ⏸ ➤）被 size-adjust 放大后是两格，
        而 term_width.js 的运行期探针按 ``adv/M >= 1.5`` 判两格——TUI 程序按 1 格排的
        框线就被顶歪（2026-12-12 实测：箭头与几何图形共 222 个码点被判两格）。
        那些码点必须留给后面的 local 字体族（0.6em 一格）去接。
        """
        p = pkg()
        alt = TTFont(str(gen.FONTS_DIR / p.font["cjk_woff2"]))
        cmap, hmtx = alt.getBestCmap(), alt["hmtx"]
        main_cell = p.font["cell_advance_units"] / p.font["units_per_em"]
        scale = main_cell / (p.font["cjk_advance_units"] / p.font["cjk_units_per_em"])
        bad = []
        for lo, hi in tp.grid_ranges(p):
            for cp in range(lo, hi + 1):
                name = cmap.get(cp)
                if name is None:
                    bad.append(f"U+{cp:04X} 回退字体没有这个字形（接管无意义）")
                    continue
                cells = hmtx[name][0] / p.font["cjk_units_per_em"] * scale / main_cell
                if abs(cells - 1) > 1e-4:
                    bad.append(f"U+{cp:04X} 放大后 {cells:.3f} 格")
        self.assertEqual(bad, [], "网格脸接管了不是一格的码点（探针会判两格）：" + "；".join(bad[:12]))

    def test_monocraft_genuinely_needs_the_fallback(self):
        """Monocraft 没有表格线/块/中文——回退字体与那张「网格脸」不是可选装饰。"""
        p = pkg()
        cm = TTFont(str(gen.FONTS_DIR / p.font["woff2"])).getBestCmap()
        for cp in (0x2500, 0x2502, 0x2588, 0x4E2D):
            self.assertNotIn(cp, cm, f"Monocraft 现在有 U+{cp:04X} 了，回退口径要重估")
        alt = TTFont(str(gen.FONTS_DIR / p.font["cjk_woff2"]))
        acm = alt.getBestCmap()
        for cp in (0x2500, 0x2502, 0x2588, 0x4E2D):
            self.assertIn(cp, acm, f"回退字体缺 U+{cp:04X}")
        # 半块必须落在行框中心：缩放到 133.3333% 后块高 = 1.25 × 1.3333 = 1.6667em，
        # 而行高 1.3333em 的线框里基线位置使内容盒关于行心对称（口径见脚本头注）。
        h = alt['hhea']
        self.assertEqual((h.ascent, h.descent), (967, -215))

    def test_license_texts_carry_ofl_and_author(self):
        p = pkg()
        for fam, who in ((p.font["family"], "Idrees Hassan"), (p.font["cjk_family"], "Renzhi Li")):
            f = gen.FONTS_DIR / f"{fam.replace(' ', '')}-LICENSE.txt"
            self.assertTrue(f.is_file(), f"缺许可证 {f.name}（用户要求：保留许可证和作者）")
            text = f.read_text(encoding="utf-8")
            self.assertIn("SIL OPEN FONT LICENSE", text)
            self.assertIn(who, text, f"{f.name} 里没有作者名")


class SingleSourceFontLayer(unittest.TestCase):
    """2026-12-12 用户两条口径合起来的形状：

    「字体和配色要收成一个单一来源、一处声明就能直接使用，不要再靠繁琐的多处配置」
    ＋「整个桌面共用一套主题……不要保留只有某个主题才生效的字体变量」。

    翻译成能机的判据就是四条：
    * 族名**只**出现在 ``theme.json`` 与它的生成物里（tokens.css 与各 app 的 CSS 一律不许写死）；
    * 字体层整段挂 ``:root``，任何 ``html[data-ely-theme="<id>"]`` 块里都不许出现字体 var；
    * JS 不再从设置里拼字体栈（那是第二个来源，实测与主题包打架过）；
    * ``ely-settings.json`` 里不落字体四键，读面由主题包覆盖。
    Latin/ASCII 那条（网格脸与 local 脸都不许吃 ASCII）也归在这一组，因为它保证「栈头是
    Monocraft」不只是纸面——宽度判据 0.6667em 全靠它。
    """

    FAMILIES = ("Monocraft", "Sarasa Mono SC")
    FONT_VARS = ("--font-mono", "--font-ui", "--font-cjk", "--font-body",
                 "--term-font", "--term-font-cjk", "--term-font-grid",
                 "--term-size", "--term-lh", "--term-ligatures")

    def _stripped(self, path: Path) -> str:
        """去掉注释后的样式/脚本正文——注释里提一嘴族名不算配置，声明里写才算。"""
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"/\*[\s\S]*?\*/", "", text)
        if path.suffix == ".js":
            text = re.sub(r"^\s*//[^\n]*$", "", text, flags=re.M)
        return text

    def test_only_the_theme_file_names_the_families(self):
        generated = _ROOT / "web" / "desk" / "css" / "theme-package.css"
        offenders = []
        for path in sorted([*(_ROOT / "web" / "desk" / "css").glob("*.css"),
                            *(_ROOT / "web" / "desk" / "js").glob("*.js")]):
            if path == generated:
                continue
            body = self._stripped(path)
            for fam in self.FAMILIES:
                if fam in body:
                    offenders.append(f"{path.name}:{fam}")
        self.assertEqual(offenders, [],
                         "族名又长出了第二处：改字体时这里不会被同步（唯一来源应是 theme.json）")

    def test_font_layer_is_ungated_and_complete(self):
        anchor = tp.default()
        self.assertIsNotNone(anchor, "仓库里没有 DEFAULT_ID 那款包，字体层没有来源")
        expected = tp.font_layer(anchor)
        text = CSS.read_text(encoding="utf-8")
        blocks = re.findall(r":root\s*\{([^}]*)\}", text)
        self.assertTrue(blocks, "生成物里没有 :root 段——字体层又变回配色相关了")
        root = "".join(blocks)
        for var, value in expected.items():
            self.assertIn(f"{var}: {value};", root,
                          f":root 段缺「{var}: {value}」；装配点在 theme_packages.font_layer")

    def test_no_theme_block_declares_font_vars(self):
        """字体 var 只许住在 :root；挂在 ``html[data-ely-theme="<id>"]`` 里＝只有那款主题有字体。"""
        text = CSS.read_text(encoding="utf-8")
        for m in re.finditer(r'html\[data-ely-theme="[^"]+"\][^{]*\{([^}]*)\}', text):
            body = m.group(1)
            for var in self.FONT_VARS:
                self.assertNotIn(var + ":", body,
                                 f"主题块里又声明了 {var}：指针切走这款配色时字体会跟着丢")

    def test_js_stops_injecting_font_families(self):
        for path in (_ROOT / "web" / "desk" / "js").glob("*.js"):
            body = self._stripped(path)
            for var in ("--term-font", "--font-mono", "--font-cjk", "--font-ui"):
                self.assertNotIn(f"setProperty('{var}'", body,
                                 f"{path.name} 又从设置里拼字体栈（第二个来源）")

    def test_declared_metrics_land_on_whole_pixels(self):
        """字号/行高这两个数必须让**格宽与行高都落在整像素**上。

        白话：Monocraft 是像素字体（一个字符的宽度 = 字号 × 720/1080 = 0.6667 倍）。
        15px → 10px 一格、12px → 8px 一格都干净；13px → 8.667px 就是小数格，
        屏幕每格差三分之一像素，一行累下来框线就锯齿、观感发糊。行高同理
        （12 × 1.3333 = 15.9996 ≈ 16px，容差 0.01 内算过）。
        这条判据钉在单一来源上：以后调字号只能挑「除得尽」的那几档。
        真机一侧的两条几何不变量（量尺不许撑滚动、字宽要除掉开窗动画的缩放）
        在 ``tests/js/term_geometry.test.mjs``，2026-12-12 显示回归的两条根因。
        """
        p = pkg()
        f = p.font
        tol = 0.01
        cw = f["size"] * f["cell_advance_units"] / f["units_per_em"]
        self.assertLess(abs(cw - round(cw)), tol,
                        f"格宽 {cw}px 不是整像素（size={f['size']}）：Monocraft 会糊")
        ch = f["size"] * f["line_height"]
        self.assertLess(abs(ch - round(ch)), tol,
                        f"行高 {ch}px 不是整像素（line_height={f['line_height']}）：每行高度不齐")
        # 网格脸（把 Sarasa 按 133.3333% 放大那一张）必须与主字体同宽，否则框线是虚线
        grid_cw = (f["size"] * f["cjk_advance_units"] / f["cjk_units_per_em"]
                   * tp.grid_scale_pct(p) / 100)
        self.assertLess(abs(grid_cw - cw), 0.01,
                        f"网格脸格宽 {grid_cw:.4f}px 与主字体 {cw:.4f}px 不齐：size-adjust 口径要重算")

    def test_settings_file_holds_no_font_config(self):
        """写盘摘掉字体四键、读面由包覆盖——「ely-settings.json 里单独写 font_family」到此为止。"""
        import tempfile

        s = ely_settings.Settings(theme=PKG_ID, font_family="随便填的", font_size=11.0,
                                  line_height=1.0, ligatures=True)
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "ely-settings.json"
            ely_settings.save(s, target, drop=tp.FONT_FIELDS)
            raw = json.loads(target.read_text(encoding="utf-8"))
            for field in tp.FONT_FIELDS:
                self.assertNotIn(field, raw, f"{field} 又被存进设置文件了")
        bound = tp.overlay(ely_settings.load(target))
        f = tp.default().font
        self.assertEqual(bound.font_family, f["family"])
        self.assertEqual(bound.font_size, float(f["size"]))
        self.assertEqual(bound.line_height, float(f["line_height"]))
        self.assertFalse(bound.ligatures)

    def test_ascii_is_never_claimed_by_the_grid_or_glyph_faces(self):
        """网格脸的 unicode-range 不许覆盖任何 ASCII（0x20–0x7E）。

        覆盖到就把拉丁从主字体手里抢走了：终端里的英文数字会变成放大 133.3333% 的
        Sarasa，「Monocraft 一格 0.6667em」那条宽度判据也当场失效。term.js 里那两支
        local 脸（LD Term Glyphs / LD Term Symbols）同理，一并核。
        """
        for lo, hi in tp.grid_ranges(pkg()):
            self.assertTrue(hi < 0x20 or lo > 0x7E,
                            f"网格脸接管了 U+{lo:04X}-U+{hi:04X}，ASCII 会被它抢走")
        js = (_ROOT / "web" / "desk" / "js" / "term.js").read_text(encoding="utf-8")
        for m in re.finditer(r"unicode-range:([^;]+);", js):
            for part in m.group(1).split(","):
                part = part.strip()
                if not part.startswith("U+"):
                    continue
                body = part[2:].split("-")
                lo = int(body[0], 16)
                hi = int(body[1], 16) if len(body) > 1 else lo
                self.assertTrue(hi < 0x20 or lo > 0x7E,
                                f"term.js 的 local 脸接管了 {part}，ASCII 不再由 Monocraft 画")


class ShellWiring(unittest.TestCase):
    def test_css_is_linked_after_ely_theme(self):
        """包 CSS 站在 ely-theme.css 之后才压得住基色（特异度 html[...] > [...]）。"""
        for name in ("index.html", "term.html"):
            html = (_ROOT / "web" / "desk" / name).read_text(encoding="utf-8")
            self.assertIn("theme-package.css", html, f"{name} 没挂主题包样式")
            self.assertLess(html.index("ely-theme.css"), html.index("theme-package.css"),
                            f"{name} 里主题包样式排在 ely-theme.css 之前")

    def test_every_page_with_the_token_stacks_loads_the_faces(self):
        """凡引 ``var(--font-*)`` 那三支栈的页面都必须同时挂 theme-package.css。

        ``@font-face`` 只写在生成物里；漏挂的后果是「Monocraft 排在栈头但没到货」，
        页面静默落回系统等宽——用户看到的正是「没有看到我要的那个字体」。
        这一条按目录扫，不写死页名：WSL 那份多出的 git.html / island-probe.html 也一起核。
        """
        for html in sorted((_ROOT / "web" / "desk").glob("*.html")):
            text = html.read_text(encoding="utf-8")
            if "tokens.css" not in text:
                continue
            self.assertIn("theme-package.css", text,
                          f"{html.name} 吃 tokens.css 的字体栈却没挂包字体（@font-face 没到货）")

    def test_term_js_consumes_package_font_vars(self):
        js = (_ROOT / "web" / "desk" / "js" / "term.js").read_text(encoding="utf-8")
        self.assertIn("--term-font-grid", js, "格子字体栈没引包给的网格脸")
        self.assertIn("--term-font-cjk", js, "格子字体栈没有中文回退")
        self.assertIn("no-contextual", js, "连字没关到 calt（回退字体带 calt）")

    def test_component_consumes_cjk_var(self):
        css = (_ROOT / "web" / "desk" / "css" / "components.css").read_text(encoding="utf-8")
        self.assertIn("var(--term-font-cjk", css, ".term__out 没接中文回退")

    def test_pixel_binding_targets_pseudo_layer(self):
        """像素包仍走 .desk__wall::before：tokens.css:200 那条 (0,2,2) 的 background 简写会抹掉
        元素自己的 background-image，伪元素在它之外——这条测试钉住生成器对 pixel 风格的分支。"""
        from dataclasses import replace
        p = pkg()
        pixel = replace(p, wallpaper={**p.wallpaper, "style": gen.PIXEL_STYLE,
                                      "file": "themes/tokyo-night/wallpaper-tokyo-night.svg"})
        text = gen.render_css([pixel])
        self.assertIn('.desk__wall::before', text)
        self.assertIn('.desk__wall-img { visibility: hidden; }', text)


class HostEntry(unittest.TestCase):
    """主机级那一条命令（``python -m edesk theme``）与生成物必须是同一张嘴。

    用户口径：「可配置项做成主机级一条命令」＋「切主题时所有部分一起变，不需要额外手动配置」。
    所以这条命令只写指针；字体一格都不落进设置文件；打印里要点名真值在哪。
    """

    def _run(self, argv):
        import contextlib
        import io

        from edesk.__main__ import _theme_cli

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = _theme_cli(argv)
        return code, buf.getvalue()

    def test_theme_cli_writes_only_the_pointer(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "lib" / "ely-settings.json"
            code, out = self._run([PKG_ID, "--file", str(target)])
            self.assertEqual(code, 0, out)
            raw = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(raw["theme"], PKG_ID)
            for field in tp.FONT_FIELDS:
                self.assertNotIn(field, raw, f"{field} 又被抄进设置文件：{raw}")
            self.assertIn("theme.json", out, "打印没点名字体的唯一来源，用户无从下手")
            # 指针切到一款没绑包的配色，字体照样有（不挂在主题块里）
            code, out = self._run(["nord", "--file", str(target)])
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["theme"], "nord")
            self.assertIn(tp.default().font["family"], out)

    def test_css_font_layer_equals_the_python_layer(self):
        """生成物里那段 :root ＝ ``theme_packages.font_layer``，一处装配两处消费（CSS / 覆盖）。"""
        layer = tp.font_layer(tp.default())
        text = CSS.read_text(encoding="utf-8")
        root = "".join(re.findall(r":root\s*\{([^}]*)\}", text))
        for var, value in layer.items():
            self.assertIn(f"{var}: {value};", root)
        # 消费方引的都是这些 var，没有旁路
        for consumer in ("components.css", "desktop.css", "term-full.css"):
            body = (_ROOT / "web" / "desk" / "css" / consumer).read_text(encoding="utf-8")
            self.assertTrue("var(--font-" in body or "var(--term-font" in body or "--term-size" in body,
                            f"{consumer} 既不引字体栈也不引终端字体，接线疑似断了")


if __name__ == "__main__":
    unittest.main()
