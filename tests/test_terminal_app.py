"""应用外壳（功能性终端）的后端契约测试。

钉的是规格 docs/specs/2026-11-14-ely-terminal-scrolling-desktop-spec-v1.md
§2.1（两个形态的分工）+ §2.3·4（关掉窗口不留僵尸）+ §2.2（不接 readline、
不留 shell 历史）在 :mod:`edesk.api.terminal` 那一侧的落点：

- ``term.profile`` 是**邻接**握手：只许被紧接着的那一次 ``term.open`` 吃掉，
  中间隔任何别的终端帧、或超过 :data:`APP_PROFILE_TTL_SECONDS` 都作废；
- 后端没有 ``spawn_app`` 时**拒绝**而不是退化成 shell（那等于给用户一个
  带提示符的假应用窗口）；
- ``term.exec`` / ``term.app_write`` 只许打在应用会话上：打在 shell 标签上
  会绕过 readline 顶掉用户正打的字；
- 应用会话不进同 owner 收割与孤儿宽限窗，但照样被登出收割与 ``term.close`` 关掉。

替身后端只加 :meth:`spawn_app`，其余沿用 mock 的形状——真 PTY/ConPTY 那两条
路在 ``test_terminal.py`` 的 posix/Windows 分支里各验各的，这里不重复。
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.api.terminal import (
    APP_PROFILE_TTL_SECONDS,
    TerminalManager,
    handle_ws_frame,
)
from edesk.backends.terminal_mock import (
    MockTerminalBackend,
    MockTerminalSession,
)
from edesk.config import TerminalConfig


def _resolved(argv: list[str]) -> list[str]:
    """``clean_argv`` 会把裸程序名换成绝对路径；断言只看程序名与参数。"""
    return [os.path.basename(argv[0]), *argv[1:]]


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, kind: str, result: str = "ok", **kw) -> None:
        self.events.append({"kind": kind, "result": result, **kw})


class FakeConn:
    def __init__(self, sid: str, admin: bool = True) -> None:
        self.sid = sid
        self.admin = admin
        self.principal = "operator"
        self.sent: list[dict] = []

    async def send(self, payload: dict) -> None:
        self.sent.append(payload)

    def last(self, type_: str) -> dict:
        for msg in reversed(self.sent):
            if msg.get("type") == type_:
                return msg
        raise AssertionError(f"no {type_} frame; sent: {self.sent}")

    def error_text(self) -> str:
        return str(self.last("term.error").get("error", ""))


class AppSession(MockTerminalSession):
    """应用会话的替身：记录 argv，命令与文本都走同一条输出流。

    两处与 shell 那侧刻意不同，为的是让「没有提示符」这条可断言：
    ``set_output_callback`` 不补 banner/prompt，``write``（键入）不代画提示符。
    """

    def __init__(self, backend, session_id, cols, rows, scrollback_limit,
                 argv=None) -> None:
        super().__init__(backend, session_id, cols, rows, scrollback_limit)
        self.app_argv = list(argv) if argv else []
        self.execs: list[list[str]] = []
        self.texts: list[str] = []
        self.keys: list[str] = []
        self.closed = False

    def set_output_callback(self, callback) -> None:
        self._callback = callback          # 覆盖：应用会话不画 shell 提示符

    async def write(self, data: str) -> None:
        self.keys.append(data)
        self._emit(data)                   # 覆盖：不回显、不补提示符

    async def exec_command(self, argv):
        self.execs.append(list(argv))
        self._emit(" ".join(argv) + "\r\n")

    async def app_write(self, text: str) -> None:
        self.texts.append(text)
        self._emit(text)

    async def close(self) -> None:
        await super().close()
        self.closed = True

    async def info(self):
        info = await super().info()
        info.extra = {**(info.extra or {}), "app_mode": True, "app_input": True,
                      "argv": list(self.app_argv)}
        return info


class AppTerminalBackend(MockTerminalBackend):
    """:class:`MockTerminalBackend` 加一枚 ``spawn_app``（真后端两家都有）。"""

    def __init__(self, config=None) -> None:
        super().__init__(config or TerminalConfig())
        self.app_spawns: list[list[str]] = []

    async def spawn_app(self, cols, rows, argv=None):
        if self._closed:
            raise RuntimeError("terminal backend is closed")
        from edesk.backends.terminal_exec import clean_argv
        parts = clean_argv(argv) if argv else []
        self.app_spawns.append(list(parts))
        session_id = f"a{int(time.time() * 1000):x}-app{len(self.app_spawns)}"
        session = AppSession(self, session_id, cols, rows,
                             self._config.scrollback_limit, parts)
        self._sessions[session_id] = session
        return session


def make_manager(backend):
    outbox: list[tuple[dict, str | None]] = []

    async def publisher(payload: dict, only_sid: str | None = None) -> None:
        outbox.append((payload, only_sid))

    audit = FakeAudit()
    mgr = TerminalManager(backend=backend, config=TerminalConfig(),
                         audit=audit, publisher=publisher)
    return mgr, audit, outbox


def make_app(mgr):
    """WS 层要的两块 state：`terminal` 与 `sessions`。

    第二块不是摆设：每一次 ``term.open`` 之前都会 ``reap_orphans(validate)``，
    那个回调打的正是 ``state.sessions.validate(owner)``——会话为空时它一次都不跑，
    所以只在「同一条连接上开第二扇」这类用例里才暴露出来。
    """
    from aiohttp import web

    from edesk.api.middleware import STATE_KEY
    from edesk.session import SessionStatus

    class ValidatingSessions:
        def validate(self, owner_sid: str):
            return None, SessionStatus.VALID

    class St:
        terminal = mgr
        sessions = ValidatingSessions()

    app = web.Application()
    app[STATE_KEY] = St()
    return app


class TestProfileAdjacentHandshake(unittest.IsolatedAsyncioTestCase):
    """``term.profile`` → 紧邻的 ``term.open`` 才做成应用会话。"""

    async def asyncSetUp(self):
        self.backend = AppTerminalBackend()
        self.mgr, self.audit, self.outbox = make_manager(self.backend)
        self.app = make_app(self.mgr)

    async def asyncTearDown(self):
        await self.backend.close()

    async def _frame(self, conn, kind, frame):
        await handle_ws_frame(self.app, conn, kind, frame)

    async def test_profile_then_adjacent_open(self):
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.profile", {
            "argv": ["git", "log", "--graph"], "app": "Git", "token": "tok-1"})
        await self._frame(conn, "term.open", {"cols": 80, "rows": 24})
        opened = conn.last("term.opened")
        self.assertEqual(opened["app_token"], "tok-1")
        self.assertTrue(opened["info"]["extra"]["app_mode"])
        self.assertEqual([_resolved(a) for a in self.backend.app_spawns],
                         [["git", "log", "--graph"]])
        self.assertTrue(os.path.isabs(self.backend.app_spawns[0][0]),
                        "裸程序名必须先解析成绝对路径再交给后端")
        ms = self.mgr.sessions[opened["session_id"]]
        self.assertTrue(ms.app_mode)
        self.assertEqual(ms.app_token, "tok-1")
        # 提示符不许从这条路上来：应用会话连 banner 都没往屏幕上写
        outputs = [p for p, _ in self.outbox if p.get("type") == "term.output"]
        self.assertEqual(outputs, [])

    async def test_open_without_profile_is_shell(self):
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.open", {"cols": 80, "rows": 24})
        opened = conn.last("term.opened")
        self.assertNotIn("app_token", opened)
        self.assertNotIn("app_mode", opened["info"].get("extra") or {})
        self.assertIn(opened["session_id"], self.mgr.sessions)
        self.assertEqual(self.backend.app_spawns, [])

    async def test_profile_is_consumed_once(self):
        """第二次 open 没有档案 ⇒ 老老实实开 shell（迟到的标签不该被劫走）。"""
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.profile", {"argv": ["git", "status"], "token": "t"})
        await self._frame(conn, "term.open", {})
        await self._frame(conn, "term.open", {})
        opened = [m for m in conn.sent if m.get("type") == "term.opened"]
        self.assertEqual(len(opened), 2)
        self.assertEqual(opened[0].get("app_token"), "t")
        self.assertNotIn("app_token", opened[1])
        self.assertEqual(len(self.backend.app_spawns), 1)

    async def test_interleaved_frame_voids_profile(self):
        """邻接：档案之后先打了别的终端帧，那次 open 不属于应用窗口。"""
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.open", {})
        sid_shell = conn.last("term.opened")["session_id"]
        await self._frame(conn, "term.profile", {"argv": ["htop"], "token": "t2"})
        await self._frame(conn, "term.input", {"session_id": sid_shell, "data": "ls\r"})
        await self._frame(conn, "term.open", {})
        opened = [m for m in conn.sent if m.get("type") == "term.opened"]
        self.assertNotIn("app_token", opened[-1])
        self.assertEqual(len(self.backend.app_spawns), 0)

    async def test_expired_profile_voids(self):
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.profile", {"argv": ["htop"], "token": "t3"})
        self.assertTrue(conn.term_profile)
        conn.term_profile["armed_at"] = time.time() - APP_PROFILE_TTL_SECONDS - 1
        await self._frame(conn, "term.open", {})
        opened = conn.last("term.opened")
        self.assertNotIn("app_token", opened)
        self.assertEqual(self.backend.app_spawns, [])

    async def test_line_is_split_into_argv(self):
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.profile", {"line": "git commit -m '多行 正文'"})
        await self._frame(conn, "term.open", {})
        self.assertEqual([_resolved(a) for a in self.backend.app_spawns],
                         [["git", "commit", "-m", "多行 正文"]])

    async def test_empty_argv_is_a_valid_window_without_first_command(self):
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.profile", {"argv": [], "app": "Agent"})
        await self._frame(conn, "term.open", {})
        self.assertEqual(conn.last("term.opened").get("app_token"), None)
        self.assertTrue(self.mgr.sessions[conn.last("term.opened")["session_id"]].app_mode)

    async def test_profile_shape_rejections(self):
        cases = [
            ({"argv": "htop"}, "must be a list"),
            ({"argv": ["git", "log"], "line": "git log"}, "not both"),
            ({"argv": ["a\x00b"]}, "NUL"),
            ({"line": "git commit -m '未闭合"}, "cannot parse"),
            ({"line": "   "}, "non-empty"),
        ]
        for frame, needle in cases:
            with self.subTest(frame=frame):
                conn = FakeConn("sid-A")
                await self._frame(conn, "term.profile", dict(frame))
                self.assertEqual(conn.sent[-1]["type"], "term.error")
                self.assertIn(needle, conn.error_text())
                self.assertIsNone(getattr(conn, "term_profile", None))

    async def test_non_admin_cannot_arm_profile(self):
        conn = FakeConn("sid-A", admin=False)
        await self._frame(conn, "term.profile", {"argv": ["htop"]})
        self.assertIn("admin", conn.error_text())
        self.assertEqual(self.backend.app_spawns, [])

    async def test_audit_records_app_open(self):
        conn = FakeConn("sid-A")
        await self._frame(conn, "term.profile",
                          {"argv": ["git", "status"], "app": "Git", "token": "tk"})
        await self._frame(conn, "term.open", {})
        opened_ev = self.audit.events[-1]
        self.assertEqual(opened_ev["kind"], "term.open")
        self.assertTrue(opened_ev["detail"]["app_mode"])
        self.assertEqual(opened_ev["detail"]["app_token"], "tk")
        self.assertEqual(_resolved(opened_ev["detail"]["argv"]), ["git", "status"])


class TestNoAppCapabilityStaysHonest(unittest.IsolatedAsyncioTestCase):
    """没有 ``spawn_app`` 的后端（mock）：拒绝，而不是偷偷开一条 shell。"""

    async def asyncSetUp(self):
        self.backend = MockTerminalBackend(TerminalConfig())
        self.mgr, self.audit, self.outbox = make_manager(self.backend)
        self.app = make_app(self.mgr)

    async def asyncTearDown(self):
        await self.backend.close()

    async def test_mock_backend_rejects_app_open(self):
        self.assertFalse(hasattr(self.backend, "spawn_app"))
        conn = FakeConn("sid-A")
        await handle_ws_frame(self.app, conn, "term.profile", {"argv": ["htop"]})
        await handle_ws_frame(self.app, conn, "term.open", {})
        self.assertIn("cannot run application commands", conn.error_text())
        self.assertNotIn("term.opened", [m.get("type") for m in conn.sent])
        self.assertEqual(self.mgr.sessions, {})


class TestAppExclusivePorts(unittest.IsolatedAsyncioTestCase):
    """``term.exec`` / ``term.app_write`` 只认应用会话。"""

    async def asyncSetUp(self):
        self.backend = AppTerminalBackend()
        self.mgr, self.audit, self.outbox = make_manager(self.backend)
        self.app = make_app(self.mgr)
        self.conn = FakeConn("sid-A")
        await handle_ws_frame(self.app, self.conn, "term.profile",
                              {"argv": [], "token": "tok"})
        await handle_ws_frame(self.app, self.conn, "term.open", {"cols": 80, "rows": 24})
        self.sid = self.conn.last("term.opened")["session_id"]
        self.sess = self.mgr.sessions[self.sid].session

    async def asyncTearDown(self):
        await self.backend.close()

    async def test_exec_argv_reaches_session(self):
        await handle_ws_frame(self.app, self.conn, "term.exec",
                              {"session_id": self.sid, "argv": ["git", "status"]})
        self.assertEqual(self.sess.execs, [["git", "status"]])

    async def test_exec_line_is_split(self):
        await handle_ws_frame(self.app, self.conn, "term.exec",
                              {"session_id": self.sid, "line": "git log -n 5"})
        self.assertEqual(self.sess.execs, [["git", "log", "-n", "5"]])

    async def test_exec_rejects_both_or_neither(self):
        for frame in ({"session_id": self.sid, "argv": ["a"], "line": "a"},
                      {"session_id": self.sid}):
            with self.subTest(frame=frame):
                await handle_ws_frame(self.app, self.conn, "term.exec", frame)
                self.assertEqual(self.conn.sent[-1]["type"], "term.error")
        self.assertEqual(self.sess.execs, [])

    async def test_exec_on_shell_session_is_refused(self):
        """打在 shell 标签上会绕过 readline 顶掉用户正打的字——必须拒。"""
        shell_sid, _ = await self.mgr.open(owner_sid="sid-A", principal="operator")
        before = len(self.conn.sent)
        await handle_ws_frame(self.app, self.conn, "term.exec",
                              {"session_id": shell_sid, "argv": ["rm", "-rf", "/tmp/x"]})
        self.assertEqual(self.conn.sent[before]["type"], "term.error")
        self.assertIn("not an application terminal", str(self.conn.sent[before]))

    async def test_exec_isolation_between_logins(self):
        other = FakeConn("sid-B")
        await handle_ws_frame(self.app, other, "term.exec",
                              {"session_id": self.sid, "argv": ["id"]})
        self.assertIn("another login", other.error_text())
        self.assertEqual(self.sess.execs, [])

    async def test_app_write_lands_in_stream_and_scrollback(self):
        await handle_ws_frame(self.app, self.conn, "term.app_write",
                              {"session_id": self.sid, "text": "等你介入\r\n"})
        await asyncio.sleep(0.2)           # 输出合批 EVENT_FLUSH_INTERVAL
        self.assertEqual(self.sess.texts, ["等你介入\r\n"])
        outputs = [p for p, _ in self.outbox
                   if p.get("type") == "term.output" and p["session_id"] == self.sid]
        self.assertTrue(any("等你介入" in p.get("data", "") for p in outputs))
        self.assertIn("等你介入\r\n", self.mgr.sessions[self.sid].scrollback)

    async def test_app_write_oversize_is_rejected_whole(self):
        big = "x" * (256 * 1024 + 1)
        await handle_ws_frame(self.app, self.conn, "term.app_write",
                              {"session_id": self.sid, "text": big})
        self.assertEqual(self.conn.sent[-1]["type"], "term.error")
        self.assertEqual(self.sess.texts, [])

    async def test_keyboard_goes_to_the_app_not_readline(self):
        await handle_ws_frame(self.app, self.conn, "term.input",
                              {"session_id": self.sid, "data": "q"})
        self.assertEqual(self.sess.keys, ["q"])
        self.assertEqual(self.sess.execs, [])


class TestAppSessionLifecycle(unittest.IsolatedAsyncioTestCase):
    """生命周期：窗口在＝会话在；窗口关＝进程族关；不占孤儿宽限那套。"""

    async def asyncSetUp(self):
        self.backend = AppTerminalBackend()
        self.mgr, self.audit, self.outbox = make_manager(self.backend)

    async def asyncTearDown(self):
        await self.backend.close()

    async def _open_app(self, argv=("git", "log"), sweep_owner=True):
        _, info = await self.mgr.open(owner_sid="sid-A", principal="op",
                                      app={"argv": list(argv), "token": "tk"},
                                      sweep_owner=sweep_owner)
        return info

    async def test_app_session_skips_owner_sweep(self):
        """同 owner 收割只管 shell：应用会话不该被下一扇顶掉，也不进宽限窗。"""
        first_sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        second_sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        self.assertIsNotNone(self.mgr.sessions[first_sid].orphaned_at)  # 收割落到旧的那条
        self.assertIsNone(self.mgr.sessions[second_sid].orphaned_at)
        info = await self._open_app()
        self.assertIsNone(self.mgr.sessions[info.session_id].orphaned_at)
        self.assertIn(first_sid, self.mgr.sessions)      # 只是进窗，没被当场关掉

    async def test_app_session_not_orphaned_by_next_open(self):
        first = await self._open_app()
        second = await self._open_app(argv=("git", "status"))
        self.assertNotEqual(first.session_id, second.session_id)
        for ms in self.mgr.sessions.values():
            self.assertTrue(ms.app_mode)
            self.assertIsNone(ms.orphaned_at)      # 应用会话不进宽限窗

    async def test_close_session_kills_backend_process(self):
        info = await self._open_app()
        sess = self.mgr.sessions[info.session_id].session
        await self.mgr.close_session(info.session_id, "sid-A")
        self.assertTrue(sess.closed)
        self.assertNotIn(info.session_id, self.mgr.sessions)

    async def test_logout_closes_app_sessions(self):
        info = await self._open_app()
        sess = self.mgr.sessions[info.session_id].session
        self.mgr.close_for_sid("sid-A")
        await asyncio.sleep(0.05)
        self.assertTrue(sess.closed)               # 「不留僵尸」不因豁免而松动
        self.assertNotIn(info.session_id, self.mgr.sessions)

    async def test_quota_evicts_orphan_shell_before_refusing_app_window(self):
        """配额撞墙：先当场关掉本 owner 的孤儿 shell，应用窗口照样开得出（#139 不变量）。"""
        limit = TerminalConfig().max_sessions
        fill: list[str] = []
        while len(self.mgr.sessions) < limit - 1:
            sid, _ = await self.mgr.open(owner_sid=f"sid-fill-{len(fill)}",
                                        principal="op")
            fill.append(sid)
        mine_sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                          sweep_owner=False)
        self.assertEqual(len(self.mgr.sessions), limit)
        self.mgr.sessions[mine_sid].orphaned_at = time.time() - 1
        _, info = await self.mgr.open(owner_sid="sid-A", principal="op",
                                      app={"argv": ["git", "log"], "token": "tk"})
        self.assertIn(info.session_id, self.mgr.sessions)
        self.assertTrue(info.extra.get("app_mode") or self.mgr.sessions[info.session_id].app_mode)
        self.assertNotIn(mine_sid, self.mgr.sessions)    # 孤儿让位，当场关掉
        for sid in fill:
            self.assertIn(sid, self.mgr.sessions)        # 别人家的会话不动


class TestTTYBackendsRefuseIdleApp(unittest.IsolatedAsyncioTestCase):
    """真 tty 那两家（ConPTY / pty）：空 argv 的应用窗口要**说清楚**，不许退回挂 shell。

    「待命的应用窗口」是管道后端（:class:`AppExecTerminalSession`）的能力——那里
    会话可以先开着、命令之后逐条 ``term.exec`` 进来。pts / ConPTY 上必须有个进程
    可挂，所以这一家给的是拒绝，而不是一个带提示符的假应用窗口。
    """

    async def _refuses(self, backend):
        if not getattr(backend, "shell", None):
            self.skipTest("no shell for this backend on this host")
        for argv in (None, []):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError) as ctx:
                    await backend.spawn_app(80, 24, argv)
                self.assertIn("needs a command", str(ctx.exception))
        self.assertEqual(getattr(backend, "_sessions", {}) or {}, {})
        await backend.close()

    @unittest.skipUnless(os.name == "nt", "ConPTY is Windows-only")
    async def test_conpty_refuses(self):
        from edesk.backends.terminal_conpty import ConPtyTerminalBackend

        await self._refuses(ConPtyTerminalBackend(TerminalConfig()))

    @unittest.skipUnless(os.name == "posix", "pty is POSIX-only")
    async def test_pty_refuses(self):
        from edesk.backends.terminal_pty import PtyTerminalBackend

        await self._refuses(PtyTerminalBackend(TerminalConfig()))


class TestSystemPathAppProgram(unittest.TestCase):
    """外部 TUI 程序按**系统 PATH** 解析——仓库不再自带 ``tools/``。

    钉五条：PATH 上的裸名换成绝对路径、PATH 之外找不到就当场报错并给安装提示、
    调用方自己指定的路径不插手、形状闸在解析前后都咬得住、重复名取 PATH 首位。
    """

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.bin = Path(self._tmp.name) / "bin"
        self.bin.mkdir()
        self.leaf = "pigma.exe" if os.name == "nt" else "pigma"
        self.prog = self.bin / self.leaf
        self.prog.write_bytes(b"")
        if os.name != "nt":
            self.prog.chmod(0o755)
        self._path = mock.patch.dict(
            os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", "")})
        self._path.start()

    def tearDown(self):
        self._path.stop()
        self._tmp.cleanup()

    def test_bare_name_resolves_to_absolute_path(self):
        from edesk.backends import terminal_exec

        out = terminal_exec.clean_argv(["pigma", "status"])
        self.assertTrue(os.path.isabs(out[0]))
        self.assertTrue(os.path.samefile(out[0], self.prog))
        self.assertEqual(out[1:], ["status"])

    def test_missing_name_is_refused_with_install_hint(self):
        from edesk.backends import terminal_exec

        with self.assertRaises(ValueError) as ctx:
            terminal_exec.clean_argv(["edesk-no-such-tui-xyz"])
        msg = str(ctx.exception)
        self.assertIn("命令不存在", msg)
        self.assertIn("scripts/install.py", msg)

    def test_caller_specified_path_is_untouched(self):
        from edesk.backends import terminal_exec

        for argv in (["./pigma"], ["../pigma"], ["apps/pigma/pigma"],
                     [str(self.prog)]):
            with self.subTest(argv=argv):
                self.assertEqual(terminal_exec.clean_argv(argv), argv)

    def test_shape_gate_still_bites_after_resolution(self):
        from edesk.backends import terminal_exec

        for bad in ([""], ["pigma", ""],
                    ["pigma", "x" * (terminal_exec.MAX_APP_ARG_CHARS + 1)]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    terminal_exec.clean_argv(bad)

    def test_first_path_entry_wins(self):
        """同名程序在 PATH 上有两份时，必须取排在前面的那份。"""
        from edesk.backends import terminal_exec

        other = Path(self._tmp.name) / "other"
        other.mkdir()
        decoy = other / self.leaf
        decoy.write_bytes(b"")
        if os.name != "nt":
            decoy.chmod(0o755)
        with mock.patch.dict(os.environ,
                             {"PATH": str(self.bin) + os.pathsep + str(other)}):
            out = terminal_exec.clean_argv(["pigma"])
        self.assertTrue(os.path.samefile(out[0], self.prog))


if __name__ == "__main__":
    unittest.main()
