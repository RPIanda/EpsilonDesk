"""ELY 设置面（`backends/ely_settings.py` + `/api/v1/ely/*`）的机验（E 包 批㊼）。

钉三件事：

1. **默认值与量程逐字等于上游**（`src/settings/mod.rs:88–123`）——用户口径「沿用它仓库的」
   不止色值，也包括那些旋钮的初值与边界；
2. **报错文案与上游同形**——直接抄 `settings/mod.rs` 测试里断言过的四条原句
   （`line_height is 2.5, outside 1 to 2` 等），前端拿到就能显示给用户，不另编一套；
3. HTTP 面：免登录（2026-12-05：匿名读答 200，写缺 CSRF 头 = 403）、合并式 PUT
   （只带要改的键）、422 透传文案、落盘后重启仍在。

状态目录用 `EDESK_STATE_DIR` 指到系统临时目录，不碰用户家目录，也不依赖仓库内目录。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from aiohttp.test_utils import TestClient, TestServer  # noqa: F401
    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover
    HAS_AIOHTTP = False

from edesk.api import create_app
from edesk.audit import AuditLog, AuditSink
from edesk.auth import LoginGuard, MockAuthBackend
from edesk.backends import ely_settings, ely_themes, theme_packages
from edesk.backends.files_fs import FileSurface
from edesk.backends.metrics_mock import MockMetricsBackend
from edesk.backends.net_mock import MockNetBackend
from edesk.backends.ops_linux import OpsLinuxBackend
from edesk.config import default_config
from edesk.session import SessionManager

CSRF = "X-Edesk-CSRF"

#: 前端两册的路径（批㊼ F4 起机验要读它们，见 FrontendTruth 的文档串）。
_JS = Path(__file__).resolve().parents[1] / "web" / "desk" / "js"
_CSS = Path(__file__).resolve().parents[1] / "web" / "desk" / "css"
_DESK = Path(__file__).resolve().parents[1] / "web" / "desk"


class ListSink(AuditSink):
    """写法照抄 `tests/test_api_git.py:66`：审计面是内存收集器，不落盘。"""

    def __init__(self) -> None:
        self.records: list = []

    def emit(self, record) -> None:
        self.records.append(record)


class FakeOpsRunner:
    """照抄 `tests/test_api_git.py:74`：E 包不碰运维面，这里只保证测试绝不真起进程。"""

    async def runner(self, argv):
        return 0, "", ""

    @staticmethod
    def exists_fn(tool: str) -> bool:
        return True


class UpstreamDefaults(unittest.TestCase):
    """mod.rs:88–114 的 `Default` 逐字段。"""

    def test_every_default(self):
        s = ely_settings.Settings()
        self.assertEqual(s.font_family, "JetBrains Mono")
        self.assertEqual(s.font_size, 13.0)
        self.assertEqual(s.line_height, 1.2)
        self.assertTrue(s.ligatures)
        self.assertEqual(s.cursor_style, "block")
        self.assertTrue(s.cursor_blink)
        self.assertEqual(s.background_opacity, 0.88)
        self.assertTrue(s.background_blur)
        self.assertEqual((s.padding_x, s.padding_y), (10.0, 8.0))
        self.assertEqual(s.scrollback, 10_000)
        self.assertFalse(s.copy_on_select)
        self.assertTrue(s.show_sessions and s.show_panel)
        self.assertEqual(s.panel, "git")
        self.assertEqual((s.sessions_width, s.panel_width), (240.0, 240.0))
        self.assertEqual((s.window_width, s.window_height), (1200.0, 760.0))
        self.assertEqual(s.theme, ely_settings.APP_DEFAULT_THEME)
        self.assertEqual(s.theme, "tokyo-night")
        self.assertIsNone(s.dark_theme)
        self.assertEqual(s.start_in, "home")

    def test_ranges(self):
        self.assertEqual(ely_settings.RANGES["font_size"], (6.0, 72.0))
        self.assertEqual(ely_settings.RANGES["line_height"], (1.0, 2.0))
        self.assertEqual(ely_settings.RANGES["background_opacity"], (0.3, 1.0))
        self.assertEqual(ely_settings.RANGES["padding_x"], (0.0, 64.0))
        self.assertEqual(ely_settings.RANGES["scrollback"], (0, 100000))
        self.assertEqual(ely_settings.RANGES["sessions_width"], (160.0, 960.0))
        self.assertEqual(ely_settings.RANGES["window_width"], (100.0, 16384.0))

    def test_defaults_all_validate(self):
        ely_settings.Settings().validate()


class ErrorWordings(unittest.TestCase):
    """文案形状抄上游测试（mod.rs 的 a_value_out_of_range_names_its_field）。"""

    def test_line_height_phrase(self):
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.Settings(line_height=2.5).validate()
        self.assertEqual(str(ctx.exception), "line_height is 2.5, outside 1 to 2")

    def test_scrollback_phrase(self):
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.Settings(scrollback=100_001).validate()
        self.assertEqual(str(ctx.exception), "scrollback is 100001, outside 0 to 100000")

    def test_window_width_phrase(self):
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.Settings(window_width=50.0).validate()
        self.assertEqual(str(ctx.exception), "window_width is 50, outside 100 to 16384")

    def test_panel_width_phrase(self):
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.Settings(panel_width=1000.0).validate()
        self.assertEqual(str(ctx.exception), "panel_width is 1000, outside 160 to 960")

    def test_unknown_theme_phrase(self):
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.Settings(theme="nordish").validate()
        self.assertEqual(str(ctx.exception), 'theme is "nordish", no built-in theme')

    def test_empty_font_family(self):
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.Settings(font_family="   ").validate()
        self.assertEqual(str(ctx.exception), "font_family is empty")

    def test_dark_theme_must_also_be_known(self):
        with self.assertRaises(ely_settings.SettingsError):
            ely_settings.Settings(dark_theme="omarchy").validate()   # Omarchy 我方不接


class ThemeChoice(unittest.TestCase):
    """mod.rs:140–149：`dark_theme` 只在系统外观为暗时才生效。"""

    def test_dark_only_when_system_dark(self):
        s = ely_settings.Settings(theme="nord", dark_theme="dracula")
        self.assertEqual(s.chosen_theme(dark=True), "dracula")
        self.assertEqual(s.chosen_theme(dark=False), "nord")

    def test_no_dark_theme_keeps_theme(self):
        s = ely_settings.Settings(theme="nord")
        self.assertEqual(s.chosen_theme(dark=True), "nord")


class Persistence(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ely-settings-")
        self._old = os.environ.get("EDESK_STATE_DIR")
        os.environ["EDESK_STATE_DIR"] = self.dir

    def tearDown(self):
        if self._old is None:
            os.environ.pop("EDESK_STATE_DIR", None)
        else:
            os.environ["EDESK_STATE_DIR"] = self._old
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_round_trip_survives_reload(self):
        s = ely_settings.Settings(theme="gruvbox-dark", font_size=15.0, copy_on_select=True)
        ely_settings.save(s)
        self.assertEqual(ely_settings.load(), s)

    def test_missing_keys_take_defaults(self):
        """上游 `#[serde(default)]`：文件里没写的字段回默认，不是报错。"""
        target = Path(self.dir) / "lib" / ely_settings.STATE_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"theme": "nord"}), encoding="utf-8")
        s = ely_settings.load()
        self.assertEqual(s.theme, "nord")
        self.assertEqual(s.font_size, 13.0)

    def test_unknown_field_refused(self):
        """上游 `deny_unknown_fields`：多一个键就判废，不静默吞。"""
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.from_dict({"theme": "nord", "font_shadow": 3})
        self.assertIn("unknown field", str(ctx.exception))

    def test_unreadable_file_is_not_fatal(self):
        target = Path(self.dir) / "lib" / ely_settings.STATE_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{ not json", encoding="utf-8")
        self.assertEqual(ely_settings.load(), ely_settings.Settings())

    def test_dark_theme_empty_string_reads_as_none(self):
        target = Path(self.dir) / "lib" / ely_settings.STATE_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"dark_theme": ""}), encoding="utf-8")
        self.assertIsNone(ely_settings.load().dark_theme)


@unittest.skipUnless(HAS_AIOHTTP, "aiohttp 未装")
class HttpSurface(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ely-http-")
        self._old = os.environ.get("EDESK_STATE_DIR")
        os.environ["EDESK_STATE_DIR"] = self.dir
        base = Path(self.dir)
        self.config = default_config()
        self.sessions = SessionManager.open(run_dir=base / "run", db_path=base / "sessions.sqlite")
        self.addCleanup(self.sessions.close)
        self.auth = MockAuthBackend({"operator": "pw-edesk"}, admins=("operator",))
        self.guard = LoginGuard(base / "login.sqlite")
        self.addCleanup(self.guard.close)
        self.audit = AuditLog(ListSink()).start()
        self.addCleanup(self.audit.stop)
        self.ops = OpsLinuxBackend(runner=FakeOpsRunner().runner,
                                   tool_exists_fn=FakeOpsRunner.exists_fn)
        self.files = FileSurface(root=self.dir)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("EDESK_STATE_DIR", None)
        else:
            os.environ["EDESK_STATE_DIR"] = self._old
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _app(self):
        return create_app(self.config, audit=self.audit, sessions=self.sessions,
                          auth=self.auth, guard=self.guard,
                          metrics=MockMetricsBackend(seed=7), net=MockNetBackend(),
                          ops=self.ops, wifi=None, files_backend=self.files)

    async def _login(self, client) -> str:
        resp = await client.post("/api/v1/login",
                                 json={"username": "operator", "password": "pw-edesk"})
        self.assertEqual(resp.status, 200, await resp.text())
        return (await resp.json())["csrf"]

    def _call(self, coro):
        return asyncio.run(coro)

    def test_anonymous_read_answers_and_put_stays_guarded(self):
        """2026-12-05 免登录：这一条原来是 test_anonymous_refused（匿名全 401）。
        读面现在匿名可答（中间件铸会话），写面的门换成了 CSRF 头——缺头仍是 403，
        这一句是这条用例今天真正要钉的东西。"""
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                for path in ("/api/v1/ely/themes", "/api/v1/ely/settings"):
                    self.assertEqual((await client.get(path)).status, 200, path)
                r = await client.put("/api/v1/ely/settings", json={"theme": "nord"})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_themes_list_carries_vendored_colors_and_admits_ely_gaps(self):
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                resp = await client.get("/api/v1/ely/themes", headers={CSRF: csrf})
                body = await resp.json()
                self.assertTrue(body["ok"])
                themes = body["themes"]
                self.assertEqual(len(themes), 12)
                nord = next(t for t in themes if t["id"] == "nord")
                self.assertEqual(nord["palette"][0], "#3b4252")          # vendored 原值
                self.assertEqual(nord["roles"]["background"], "#2e3440")
                self.assertEqual(body["default"], "tokyo-night")
                # 2026-12-12 用户口径「单一来源」：font 块来自 theme.json，不是设置文件里那一格。
                # 2026-12-13 起首开指针是 tokyo-night（APP_DEFAULT_THEME），不再是上游镜像
                # catppuccin-mocha；字体层仍整桌一份，不跟主题块走。
                f = theme_packages.default().font
                self.assertEqual(body["font"]["family"], f["family"])
                self.assertEqual(body["font"]["size"], f["size"])
        self._call(go())

    def test_put_merges_and_persists(self):
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                r = await client.put("/api/v1/ely/settings", headers={CSRF: csrf},
                                     json={"theme": "kanagawa-wave", "font_size": 11,
                                           "ligatures": True, "padding_x": 12})
                self.assertEqual(r.status, 200, await r.text())
                s = (await r.json())["settings"]
                self.assertEqual(s["theme"], "kanagawa-wave")
                self.assertEqual(s["padding_x"], 12.0)          # 没被摘的键＝合并式写入
                # 字体两键是只读的：响应里回的是主题包那份，且点名忽略
                self.assertEqual((await r.json())["ignored"], ["font_size", "ligatures"])
                self.assertEqual(s["font_size"], float(theme_packages.default().font["size"]))
                self.assertFalse(s["ligatures"])
                # 盘上根本没有字体键——「ely-settings.json 里单独写 font_family」这条不复存在
                raw = json.loads(ely_settings.path().read_text(encoding="utf-8"))
                for field in theme_packages.FONT_FIELDS:
                    self.assertNotIn(field, raw, f"{field} 又被写进设置文件")
                # 重启（新 app、新缓存）后仍在
                app2 = self._app()
                async with TestClient(TestServer(app2)) as c2:
                    csrf2 = await self._login(c2)
                    body = await (await c2.get("/api/v1/ely/settings",
                                               headers={CSRF: csrf2})).json()
                    self.assertEqual(body["settings"]["theme"], "kanagawa-wave")
        self._call(go())

    def test_out_of_range_returns_the_upstreams_sentence(self):
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                r = await client.put("/api/v1/ely/settings", headers={CSRF: csrf},
                                     json={"padding_x": 999})
                self.assertEqual(r.status, 422)
                self.assertEqual((await r.json())["error"],
                                 "padding_x is 999, outside 0 to 64")
                # 拒绝写入：原值不动
                body = await (await client.get("/api/v1/ely/settings",
                                               headers={CSRF: csrf})).json()
                self.assertEqual(body["settings"]["padding_x"], 10.0)
        self._call(go())

    def test_a_font_less_file_still_loads_and_gets_the_package_font(self):
        """字体四键**不在文件里**才是常态：缺键走上游 `#[serde(default)]`，读面再由包覆盖。

        另一面也钉住：谁手填一格出界的 `line_height`，`load()` 会抛上游那句原话，
        不是悄悄吞掉——字体不归设置文件管，不等于它可以乱写。
        """
        target = ely_settings.path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"theme": "nord"}), encoding="utf-8")
        raw = ely_settings.load()
        self.assertEqual(raw.theme, "nord")
        bound = theme_packages.overlay(raw)
        f = theme_packages.default().font
        self.assertEqual(bound.font_family, f["family"])
        self.assertEqual(bound.line_height, float(f["line_height"]))
        target.write_text(json.dumps({"theme": "nord", "line_height": 2.5}), encoding="utf-8")
        with self.assertRaises(ely_settings.SettingsError) as ctx:
            ely_settings.load()
        self.assertEqual(str(ctx.exception), "line_height is 2.5, outside 1 to 2")

    def test_unknown_theme_rejected(self):
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                r = await client.put("/api/v1/ely/settings", headers={CSRF: csrf},
                                     json={"theme": "dracula-not"})
                self.assertEqual(r.status, 422)
                self.assertIn("no built-in theme", (await r.json())["error"])
        self._call(go())


class ElyFrontendRedLines(unittest.TestCase):
    """红线类判据：ely-settings.js 零色值（W-0）＋「脸删净、接线还在」。

    2026-11-29 用户批复「键位说明书全删，键位只写在代码注释里」——设置页连同那张
    SHORTCUTS 表一起退役（表与 `shortcutTable()` 已从 ely-settings.js 删净），所以原先
    钉这张表的三条（出处真文件真行号 / 已接线键一条不漏 / 没接线的键不许混进来）判据
    对象已不存在，随功能一起走；逐行回源码取证的 `shortcuts_citations.test.mjs` 同日
    移入 tmp/removed-2026-11-29/。这里留下的是**与键位无关**的两条本体判据。
    """

    def setUp(self):
        self.js = (_JS / "ely-settings.js").read_text(encoding="utf-8")

    def test_no_color_literals_and_no_innerhtml_in_the_frontend(self):
        code = re.sub(r"/\*[\s\S]*?\*/", "", self.js)          # 注释里讲色名/讲纪律不算违规
        code = re.sub(r"//[^\n]*", "", code)
        for pattern in (r"#[0-9a-fA-F]{3,8}\b", r"\brgba?\(", r"\bhsla?\("):
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, code),
                                  "W-0：JS 里不许出现色值，主题卡的色走 data-ely-theme 级联")
        self.assertNotIn("innerHTML", code)

    def test_settings_face_retired_but_look_layer_survives(self):
        """2026-12-05 用户口径「终端设置，我觉得吧，把它删掉。不太符合这个主题」。

        判据随产品决策改向（不是放宽）：原先钉的是**设置浮层的两栏结构**
        （.ely-sheet__split/nav/pages/panel + inset:0 铺满 + 窄屏塌档），那一族
        UI 连同 ely-settings.css、term-tabs.js 的 gearBtn 与 Ctrl+, 键位整族退役，
        所以这里改钉两件事：
          ① 设置面确实删净了（模块里不再造浮层、页面不再链那本 CSS、齿轮不再出现）；
          ② 删的是「改设置的脸」，不是「设置落到终端」——观感链路一条不许跟着撤
             （同日「深黑掉回米白」的根因正是把接线连着钮一起删了）。
        """
        tabs = (_JS / "term-tabs.js").read_text(encoding="utf-8")
        code = re.sub(r"/\*[\s\S]*?\*/", "", self.js)
        code = re.sub(r"//[^\n]*", "", code)
        # ① 脸删净
        for dead in ("createElySettingsSheet", "createElyAppearance", "createElyTerminal",
                     "ely-sheet", "themeGrid", "shortcutTable"):
            with self.subTest(dead=dead):
                self.assertNotIn(dead, code, f"设置面的「{dead}」又回来了")
        self.assertNotIn("createElySettingsSheet", tabs, "term-tabs 不许再挂设置浮层")
        self.assertNotIn("term-tabs__gear", tabs, "齿轮那颗钮要整族删掉")
        for page in ("index.html", "term.html"):
            html = (_DESK / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertNotIn("ely-settings.css", html, "那本 CSS 已退役，页面不许还链它")
        self.assertFalse((_CSS / "ely-settings.css").exists(),
                         "ely-settings.css 只剩设置面的样式，随功能整块删（备份在 tmp/）")
        # ② 落地层还在
        for live in ("applyElyTheme", "applyElyLook", "applyElyLookNow", "onElySettings",
                     "data-ely-theme", "--term-size", "termCursor", "termLigatures"):
            with self.subTest(live=live):
                self.assertIn(live, self.js, f"观感落地的「{live}」被连着删了——终端会掉回默认色")
        for hook in ("applyElyLook", "applyElyLookNow", "onElySettings"):
            with self.subTest(hook=hook):
                self.assertIn(hook, tabs, f"term-tabs 不再调 {hook}＝后端真值刷不到终端")
        full = (_CSS / "term-full.css").read_text(encoding="utf-8")
        for sel in ('.termstage[data-ely-theme] .term__out',
                    '.termstage[data-term-cursor="bar"] .term__cur',
                    '.termstage[data-term-ligatures="true"]',
                    '.termstage[data-term-blink="false"]'):
            with self.subTest(sel=sel):
                self.assertIn(sel, full, f"主题的 CSS 消费点「{sel}」不见了（JS 挂属性没人接）")


class ShellDarkContract(unittest.TestCase):
    """2026-12-13 用户口径：新装/首开即 Tokyo Night，桌面壳整屏深色，无米白兜底。

    两条口径分开钉：``ely_themes.DEFAULT_ID`` 仍是上游 Ely 镜像语义
    （catppuccin-mocha），产品缺省是 ``APP_DEFAULT_THEME``；后者不许被前者拽回去。
    """

    def test_product_default_is_tokyo_night_and_upstream_mirror_is_untouched(self):
        self.assertEqual(ely_settings.APP_DEFAULT_THEME, "tokyo-night")
        self.assertEqual(ely_settings.Settings().theme, "tokyo-night")
        self.assertEqual(ely_themes.DEFAULT_ID, "catppuccin-mocha")
        self.assertEqual(ely_themes.default_id(), "catppuccin-mocha")

    def test_shell_tokens_are_dark_without_cream_fallback(self):
        tokens = (_CSS / "tokens.css").read_text(encoding="utf-8")
        code = re.sub(r"/\*[\s\S]*?\*/", "", tokens)          # 注释里讲「删了米白」不算违规
        self.assertNotRegex(code, r"(?i)#f4f1ea")              # 浅色兜底整条删除
        self.assertIn("--c-bg: #1a1b26;", code)                # 根与 app 层都是 Tokyo Night 夜色
        self.assertIn("--c-ink: #c0caf5;", code)
        self.assertIn("--hover-cream: #2c2e42;", code)          # hover 也是深色面板，不再反米白
        self.assertIn('html[data-view="app"][data-ely-theme="tokyo-night"]', code)
        # 两套字色主题只换前景，不许在档位里重设 --c-bg
        indigo = re.search(r'html\[data-view="app"\][^{]*data-theme="indigo"[^{]*\{(.*?)\}',
                           code, re.S)
        aubergine = re.search(r'html\[data-view="app"\][^{]*data-theme="aubergine"[^{]*\{(.*?)\}',
                              code, re.S)
        self.assertIsNotNone(indigo)
        self.assertIsNotNone(aubergine)
        for m in (indigo, aubergine):
            self.assertNotIn("--c-bg", m.group(1), "字色主题档不许动背景 token")


if __name__ == "__main__":
    unittest.main()
