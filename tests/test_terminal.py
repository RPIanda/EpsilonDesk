"""Terminal tests: mock backend, L1 TerminalManager over fake WS, PTY (posix),
OSC tap, exec wrapping/shell-integration parity, orphan grace."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.terminal_exec import ExecTerminalBackend
from edesk.backends.terminal_mock import MockTerminalBackend
from edesk.backends.terminal_osc import OscTap, format_osc
from edesk.config import TerminalConfig


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, kind: str, result: str = "ok", **kw) -> None:
        self.events.append({"kind": kind, "result": result, **kw})


class FakeConn:
    def __init__(self, sid: str, admin: bool, principal: str = "operator") -> None:
        self.sid = sid
        self.admin = admin
        self.principal = principal
        self.sent: list[dict] = []

    async def send(self, payload: dict) -> None:
        self.sent.append(payload)

    async def wait_for(self, type_: str, timeout: float = 2.0) -> dict:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            for msg in self.sent:
                if msg.get("type") == type_:
                    return msg
            await asyncio.sleep(0.02)
        raise AssertionError(f"no {type_} frame; sent: {self.sent}")


class TestMockTerminalBackend(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = TerminalConfig()
        self.backend = MockTerminalBackend(self.config)

    async def asyncTearDown(self):
        await self.backend.close()

    async def test_capabilities(self):
        self.assertEqual(self.backend.capabilities(), {"terminal"})

    async def test_spawn_and_echo(self):
        session = await self.backend.spawn(80, 24)
        info = await session.info()
        self.assertTrue(info.alive)
        self.assertEqual((info.cols, info.rows), (80, 24))
        chunks: list[str] = []
        session.set_output_callback(chunks.append)
        self.assertTrue(any("mock-terminal" in c for c in chunks))
        await session.write("hello\r")
        self.assertTrue(any("hello" in c for c in chunks))
        await session.write("\r")
        await session.write("exit\r")
        info = await session.info()
        self.assertFalse(info.alive)
        self.assertEqual(info.extra.get("exit_code"), 0)

    async def test_prompt_on_attach_and_bare_enter(self):
        # 用户批注（批十七A）：开机只有 banner 没有提示符，被读成「不能输入」。
        session = await self.backend.spawn(80, 24)
        chunks: list[str] = []
        session.set_output_callback(chunks.append)
        self.assertTrue(chunks and chunks[-1].endswith("mock> "))
        chunks.clear()
        await session.write("echo\r")
        self.assertEqual(chunks[-1], "mock> ")          # 命令行后接新提示符
        chunks.clear()
        await session.write("\r")                        # 裸回车也要有提示符
        joined = "".join(chunks)
        self.assertIn("mock> ", joined)
        self.assertTrue(joined.startswith("\r\n"))

    async def test_resize(self):
        session = await self.backend.spawn(80, 24)
        await session.resize(40, 10)
        info = await session.info()
        self.assertEqual((info.cols, info.rows), (40, 10))

    async def test_close_idempotent(self):
        session = await self.backend.spawn(80, 24)
        await session.close()
        await session.close()

    async def test_dimension_validation(self):
        with self.assertRaises(ValueError):
            await self.backend.spawn(1, 24)
        with self.assertRaises(ValueError):
            await self.backend.spawn(80, 1001)

    async def test_contract_methods(self):
        from edesk.backends.base import TerminalBackend, TerminalSession

        session = await self.backend.spawn(80, 24)
        self.assertIsInstance(self.backend, TerminalBackend)
        self.assertIsInstance(session, TerminalSession)
        self.assertTrue(session.session_id)


class TestTerminalManager(unittest.IsolatedAsyncioTestCase):
    """L1 manager over the mock backend with a fake WS connection."""

    def setUp(self):
        from edesk.api.terminal import TerminalManager

        self.audit = FakeAudit()
        self.outbox: list[tuple[dict, str | None]] = []

        async def publisher(payload: dict, only_sid: str | None = None) -> None:
            self.outbox.append((payload, only_sid))

        self.backend = MockTerminalBackend(TerminalConfig())
        self.mgr = TerminalManager(
            backend=self.backend, config=TerminalConfig(),
            audit=self.audit, publisher=publisher,
        )

    async def asyncTearDown(self):
        await self.backend.close()

    async def test_open_input_output_close(self):
        session_id, info = await self.mgr.open(owner_sid="sid-A", principal="op",
                                               cols=80, rows=24)
        self.assertTrue(info.alive)
        await self.mgr.input(session_id, "sid-A", "echo hi\r")
        await asyncio.sleep(0.05)
        outputs = [p for p, sid in self.outbox
                   if p.get("type") == "term.output" and p.get("session_id") == session_id]
        self.assertTrue(any("hi" in p.get("data", "") for p in outputs))
        await self.mgr.close_session(session_id, "sid-A")
        kinds = [e["kind"] for e in self.audit.events]
        self.assertEqual(kinds, ["term.open", "term.close"])
        close = self.audit.events[1]
        self.assertEqual(close["detail"]["input_writes"], 1)
        exits = [p for p, _ in self.outbox if p.get("type") == "term.exit"]
        self.assertEqual(len(exits), 1)

    async def test_isolation_between_login_sessions(self):
        session_id, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        with self.assertRaises(Exception) as ctx:
            await self.mgr.input(session_id, "sid-B", "ls\r")
        self.assertIn("another login", str(ctx.exception))
        with self.assertRaises(Exception):
            await self.mgr.attach(session_id, "sid-B")
        # The attempt was denied, and audit says so
        self.assertTrue(any(e["kind"] == "authz.denied" for e in self.audit.events))

    async def test_max_sessions(self):
        cfg_limit = TerminalConfig().max_sessions
        for i in range(cfg_limit):
            await self.mgr.open(owner_sid=f"sid-{i}", principal="op")
        from edesk.api.terminal import TerminalError

        with self.assertRaises(TerminalError):
            await self.mgr.open(owner_sid="sid-x", principal="op")

    async def test_reap_orphans_frees_quota(self):
        # #139 根因：rotate/过期/吊销销毁 sid 不通知终端层，僵尸会话占满
        # max_sessions，之后每次 open 都被 limit 拒掉。reap_orphans 谓词回收后
        # 配额必须放行。
        cfg_limit = TerminalConfig().max_sessions
        for i in range(cfg_limit):
            await self.mgr.open(owner_sid=f"sid-{i}", principal="op")
        from edesk.api.terminal import TerminalError

        with self.assertRaises(TerminalError):
            await self.mgr.open(owner_sid="sid-live", principal="op")
        self.mgr.reap_orphans(lambda owner: owner == "sid-live")
        await asyncio.sleep(0.05)          # 等 _finish 后台任务收尸
        self.assertEqual(self.mgr.sessions, {})
        session_id, info = await self.mgr.open(owner_sid="sid-live", principal="op")
        self.assertTrue(info.alive)
        self.assertIn(session_id, self.mgr.sessions)

    async def test_reopen_same_owner_orphans_not_closes(self):
        # 表二 #16 改的就是这一条的旧口径。旧断言（第二次 open 立刻把第一个会话
        # 关掉并审计 term.close）在「刷新＝新连接」下等于把用户屏幕清零——那条
        # 语义本来就是为「一登录一终端窗」写的。新契约：旧会话进宽限窗，仍然占位、
        # 仍然可 attach，配额由 _evict_owner_orphans 兜底（见下面两条配额用例），
        # 到期由 sweep() 关。这里钉「不立刻关」+「关得掉」。
        first, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        second, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        self.assertNotEqual(first, second)
        self.assertIn(first, self.mgr.sessions)         # 还在，能被 attach
        self.assertIsNotNone(self.mgr.sessions[first].orphaned_at)
        self.assertIsNone(self.mgr.sessions[second].orphaned_at)
        self.assertEqual([e["kind"] for e in self.audit.events].count("term.close"), 0)
        self.mgr.orphan_grace_seconds = 0.0
        await self.mgr.sweep()                          # 宽限到期 → 收割
        self.assertNotIn(first, self.mgr.sessions)
        self.assertIn(second, self.mgr.sessions)
        self.assertEqual(
            [e["kind"] for e in self.audit.events].count("term.close"), 1)

    # -- 租约（批次「会话恢复」2026-12-11）------------------------------------
    # 这组用例钉的是「谁在什么时候该死」，而不是「杀得干净不干净」——后者由
    # TestPtyTerminalBackend 在真 PTY 上验。三档宽限必须各就各位，因为它们的用户
    # 预期是相反的：刷新要活、关标签要一分钟没、断网要八分钟还在。

    async def test_bye_uses_sayonara_grace_and_attach_claims(self):
        """刷新：页面道别 → 60 秒窗；attach 认领 → 窗作废。"""
        from edesk.api.terminal import ORPHAN_GRACE_SAYONARA_SECONDS

        sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                     lease_id="L1", page_id="P1")
        ms = self.mgr.sessions[sid]
        self.assertEqual((ms.lease_id, ms.page_id), ("L1", "P1"))
        self.assertEqual(self.mgr.bye("sid-A", "P1"), 1)
        self.assertIsNotNone(ms.orphaned_at)
        self.assertEqual(ms.grace_seconds, ORPHAN_GRACE_SAYONARA_SECONDS)
        # 全局宽限故意放长：证明到期用的是**这条会话自己的**那一档，不是全局值。
        self.mgr.orphan_grace_seconds = 9999.0
        await self.mgr.sweep()
        self.assertIn(sid, self.mgr.sessions)             # 还没到点
        ms.orphaned_at = time.time() - ORPHAN_GRACE_SAYONARA_SECONDS - 1
        await self.mgr.sweep()
        self.assertNotIn(sid, self.mgr.sessions)          # 到点收干净
        self.assertEqual(
            [e["kind"] for e in self.audit.events].count("term.close"), 1)

    async def test_bye_then_attach_keeps_session(self):
        """刷新真正走的路：bye 之后几秒 attach 回来，PID 那侧等于什么都没发生。"""
        sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                     lease_id="L1", page_id="P1")
        self.mgr.bye("sid-A", "P1")
        ms = await self.mgr.attach(sid, "sid-A", lease_id="L1", page_id="P2")
        self.assertIsNone(ms.orphaned_at)
        self.assertIsNone(ms.grace_seconds)
        self.assertEqual(ms.page_id, "P2")                # 归属改写到了新页面
        self.mgr.orphan_grace_seconds = 0.0
        await self.mgr.sweep()                            # 全局 0 也不该杀认领过的
        self.assertIn(sid, self.mgr.sessions)

    async def test_socket_drop_without_bye_uses_network_grace(self):
        """没说再见就断：480 秒档，且**只**点名同一 page 的会话。"""
        from edesk.api.terminal import ORPHAN_GRACE_NETWORK_SECONDS

        dropped, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                        lease_id="L1", page_id="P1")
        other_tab, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                          lease_id="L2", page_id="P2",
                                          sweep_owner=False)
        legacy, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                       sweep_owner=False)   # 不带 page 的老客户端
        self.assertEqual(self.mgr.orphan_for_page("sid-A", "P1"), 1)
        self.assertEqual(self.mgr.sessions[dropped].grace_seconds,
                         ORPHAN_GRACE_NETWORK_SECONDS)
        self.assertIsNone(self.mgr.sessions[other_tab].orphaned_at,
                          "同登录的另一个标签被无辜打进孤儿窗＝跨标签误杀")
        self.assertIsNone(self.mgr.sessions[legacy].orphaned_at)
        # 后台 5 分钟不杀、断网 8 分钟内重连还在：都压在这一档上
        self.mgr.sessions[dropped].orphaned_at = time.time() - 300
        self.mgr.orphan_grace_seconds = 9999.0
        await self.mgr.sweep()
        self.assertIn(dropped, self.mgr.sessions)
        self.mgr.sessions[dropped].orphaned_at = \
            time.time() - ORPHAN_GRACE_NETWORK_SECONDS - 1
        await self.mgr.sweep()
        self.assertNotIn(dropped, self.mgr.sessions)

    async def test_lease_scoped_open_sweep_spares_other_tab(self):
        """第 2 个标签开终端不能把第 1 个标签正在用的 shell 顶掉（sid 是共用的）。"""
        first, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                      lease_id="L1", page_id="P1")
        second, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                       lease_id="L2", page_id="P2")
        self.assertIsNone(self.mgr.sessions[first].orphaned_at)
        self.assertIsNotNone(self.mgr.sessions[second].lease_id)
        # 同一条标签刷新（lease 相同、page 不同）才该收割上一次那份
        third, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                      lease_id="L1", page_id="P3")
        self.assertIsNotNone(self.mgr.sessions[first].orphaned_at)
        self.assertIsNone(self.mgr.sessions[second].orphaned_at)
        self.assertNotEqual(first, third)

    async def test_orphan_cap_lru_evicts_oldest(self):
        """第 4 条孤儿进来，按最后活跃时间顶掉最老的那条。"""
        from edesk.api.terminal import ORPHAN_MAX

        ids = []
        for i in range(ORPHAN_MAX):
            sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                        lease_id=f"L{i}", page_id=f"P{i}",
                                        sweep_owner=False)
            self.mgr.bye("sid-A", f"P{i}", lease_id=f"L{i}")
            ids.append(sid)
        now = time.time()
        for i, sid in enumerate(ids):
            self.mgr.sessions[sid].last_active = now + i        # L0 最老
        fresh, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                      lease_id="L9", page_id="P9",
                                      sweep_owner=False)
        self.mgr.bye("sid-A", "P9", lease_id="L9")
        await asyncio.sleep(0.05)                               # 等后台 _finish
        self.assertNotIn(ids[0], self.mgr.sessions,
                         "超上限却没有按 LRU 顶掉最老的孤儿")
        for sid in ids[1:] + [fresh]:
            self.assertIn(sid, self.mgr.sessions)
        live = [s for s, ms in self.mgr.sessions.items() if ms.orphaned_at is not None]
        self.assertLessEqual(len(live), ORPHAN_MAX)

    async def test_orphaned_scrollback_capped(self):
        """保留期只留一屏多一点；认领回去之后恢复完整上限。"""
        from edesk.api.terminal import ORPHAN_SCROLLBACK_LINES

        cfg = self.mgr._config
        cfg.scrollback_limit = ORPHAN_SCROLLBACK_LINES + 2000
        sid, _ = await self.mgr.open(owner_sid="sid-A", principal="op",
                                    lease_id="L1", page_id="P1")
        ms = self.mgr.sessions[sid]
        self.mgr.bye("sid-A", "P1")
        # 分多块喂：_trim_scrollback 的「至少留一个 chunk」是老设计，一整块 900 行
        # 是量不出上限的（真机上后端按 PTY 读块给，一块几十行）。
        for _ in range(60):
            self.mgr._ingest(ms, "line\n" * 20)
        self.assertLessEqual(ms.scrollback_lines, ORPHAN_SCROLLBACK_LINES)
        await self.mgr.attach(sid, "sid-A", lease_id="L1", page_id="P2")
        self.mgr._ingest(ms, "line\n" * 1200)
        self.assertGreater(ms.scrollback_lines, ORPHAN_SCROLLBACK_LINES,
                           "认领后仍卡在孤儿上限＝重连后屏幕比改前还短")
        self.assertLessEqual(ms.scrollback_lines, cfg.scrollback_limit)

    async def test_ws_frame_lease_and_bye(self):
        """协议面：lease/page 从帧里进、term.bye 打窗、conn 记下 page 供断开用。"""
        from edesk.api.terminal import (
            ORPHAN_GRACE_SAYONARA_SECONDS, handle_ws_frame,
        )
        from edesk.api.middleware import STATE_KEY
        from edesk.session import SessionStatus
        from aiohttp import web

        app = web.Application()

        class FakeSessions:
            @staticmethod
            def validate(owner):
                return (owner, SessionStatus.VALID)

        class St:
            terminal = self.mgr
            sessions = FakeSessions()

        app[STATE_KEY] = St()
        conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, conn, "term.open",
                              {"cols": 80, "rows": 24,
                               "lease": "LT", "page": "PP"})
        sid = (await conn.wait_for("term.opened"))["session_id"]
        ms = self.mgr.sessions[sid]
        self.assertEqual((ms.lease_id, ms.page_id), ("LT", "PP"))
        self.assertEqual(conn.term_page, "PP")           # ws.py 断开时靠它点名
        await handle_ws_frame(app, conn, "term.bye", {"page": "PP", "lease": "LT"})
        self.assertIsNotNone(ms.orphaned_at)
        self.assertEqual(ms.grace_seconds, ORPHAN_GRACE_SAYONARA_SECONDS)
        # term.bye 不回帧：pagehide 那一刻连接正在被拆，等回复只会让浏览器丢掉这句
        self.assertNotIn("term.bye", [p.get("type") for p in conn.sent])

    async def test_close_for_sid(self):
        session_id, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        other, _ = await self.mgr.open(owner_sid="sid-B", principal="op")
        self.mgr.close_for_sid("sid-A")
        await asyncio.sleep(0.05)
        self.assertNotIn(session_id, self.mgr.sessions)
        self.assertIn(other, self.mgr.sessions)

    async def test_ws_frame_admin_gate(self):
        from edesk.api.terminal import handle_ws_frame
        from aiohttp import web

        app = web.Application()
        from edesk.api.middleware import STATE_KEY

        class St:
            terminal = self.mgr

        app[STATE_KEY] = St()
        conn = FakeConn(sid="sid-A", admin=False)
        await handle_ws_frame(app, conn, "term.open", {})
        self.assertEqual(conn.sent[-1]["type"], "term.error")
        self.assertIn("admin", conn.sent[-1]["error"])
        admin_conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, admin_conn, "term.open", {"cols": 80, "rows": 24})
        opened = await admin_conn.wait_for("term.opened")
        self.assertTrue(opened["session_id"])

    async def test_ws_frame_open_tag_echo(self):
        """批册①：term.open 可带归属标记，term.opened 原样回带。
        两个终端实例（Terminal App + 编辑器内嵌）同时订阅 term.opened，
        各自只认自己 tag 的那一个，否则互相收养会话。"""
        from edesk.api.terminal import handle_ws_frame
        from edesk.api.middleware import STATE_KEY
        from edesk.session import SessionStatus
        from aiohttp import web

        app = web.Application()

        class FakeSessions:
            @staticmethod
            def validate(owner):
                return (owner, SessionStatus.VALID)

        class St:
            terminal = self.mgr
            sessions = FakeSessions()

        app[STATE_KEY] = St()
        # 每个用例各用一个 owner：同一连接有 per-conn 会话上限，连开三次会被拒
        for i, (tag, expect) in enumerate([
            ("editor-term", "editor-term"),   # 原样回带
            (None, None),                     # 不带 → 帧形状与旧客户端一致
            ("x" * 300, "x" * 64),            # 超长截断
            (12, None),                       # 非字符串丢弃
        ]):
            conn = FakeConn(sid=f"sid-tag-{i}", admin=True)
            frame = {"cols": 80, "rows": 24}
            if tag is not None:
                frame["tag"] = tag
            await handle_ws_frame(app, conn, "term.open", frame)
            opened = conn.sent[-1]
            self.assertEqual(opened.get("type"), "term.opened", opened)
            if expect is None:
                self.assertNotIn("tag", opened)
            else:
                self.assertEqual(opened["tag"], expect)

    # ---- 批㊵②：终端标签多开的后端口径 -------------------------------------
    def _ws_app(self):
        """把 mgr 挂进一个假 app，帧处理走真路径（与 tag 回带用例同款）。"""
        from aiohttp import web
        from edesk.api.middleware import STATE_KEY
        from edesk.session import SessionStatus

        app = web.Application()

        class FakeSessions:
            @staticmethod
            def validate(owner):
                return (owner, SessionStatus.VALID)

        class St:
            terminal = self.mgr
            sessions = FakeSessions()

        app[STATE_KEY] = St()
        return app

    async def test_multi_tab_open_same_connection(self):
        """标签多开：同一条连接上第二次 term.open 不许再收割前一个标签的活会话。
        「每次 open 都收割同 owner」那条是为单实例窗口写的，多标签下一点「+」
        就把旧标签的 shell 顶掉，前端表现为前一个标签突然「已退出」。"""
        from edesk.api.terminal import handle_ws_frame

        app = self._ws_app()
        conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, conn, "term.open", {"tag": "tab-1"})
        first = conn.sent[-1]["session_id"]
        await handle_ws_frame(app, conn, "term.open", {"tag": "tab-2"})
        second = conn.sent[-1]["session_id"]
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.mgr.sessions), 2)   # 两个标签的会话同时在活
        exits = [p for p, _ in self.outbox if p.get("type") == "term.exit"]
        self.assertEqual(exits, [])                   # 旧会话没被收割

    async def test_new_connection_first_open_graces_then_reaps(self):
        """换连接（刷新＝新 WS）首开把同 owner 的旧会话打入宽限窗，而不是立刻关。

        #139/#140 的成果没被松开：旧 shell 只是「暂时留着等你 attach」，到期由
        sweep() 关掉（term.exit + term.close 一条不少），配额真撞墙时更是一条都不
        留（test_quota_pressure_evicts_orphans）。这里同时钉住新收益：宽限窗内
        attach 拿得到整屏 scrollback——旧口径下这帧必然回「no such session」。
        """
        from edesk.api.terminal import handle_ws_frame

        app = self._ws_app()
        old = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, old, "term.open", {"tag": "tab-1"})
        stale = next(iter(self.mgr.sessions))
        await self.mgr.input(stale, "sid-A", "echo keep-me\r")
        await asyncio.sleep(0.05)                       # 让输出走完合批
        fresh = FakeConn(sid="sid-A", admin=True)       # 同一登录、新连接
        await handle_ws_frame(app, fresh, "term.open", {"tag": "tab-1"})
        self.assertIn(stale, self.mgr.sessions)         # 没被立刻关
        exits = [p for p, _ in self.outbox if p.get("type") == "term.exit"]
        self.assertEqual(exits, [])                     # 也没偷偷关
        fresh.sent.clear()
        await handle_ws_frame(app, fresh, "term.attach", {"session_id": stale})
        attached = fresh.sent[-1]
        self.assertEqual(attached["type"], "term.attached", attached)
        self.assertIn("keep-me", attached["scrollback"])
        self.assertIsNone(self.mgr.sessions[stale].orphaned_at)  # attach = 认领
        # 认领之后，同一条连接再开一个标签不能把它打回孤儿：批㊵② 的
        # sweep_owner=False（按连接记 term_swept）必须和 #16 的「认领」共存，
        # 否则多标签页面自己就把自己的会话赶走了。
        await handle_ws_frame(app, fresh, "term.open", {"tag": "tab-2"})
        self.assertIsNone(self.mgr.sessions[stale].orphaned_at)
        self.mgr.orphan_grace_seconds = 0.0
        # 再一次刷新（新连接首开）才把它送回宽限窗；宽限到点就得被收掉。
        again = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, again, "term.open", {"tag": "tab-1"})
        self.assertIsNotNone(self.mgr.sessions[stale].orphaned_at)
        await self.mgr.sweep()                          # 不 attach 就得被收掉
        self.assertNotIn(stale, self.mgr.sessions)
        newest = again.sent[-1]["session_id"]
        # 只有 again 刚开的那条还算「有人在看」，其余全被 again 的首开打回宽限窗、
        # 又被 0 秒宽限收掉——这条同时钉住「认领状态只有新连接首开才会被重置」。
        self.assertEqual(list(self.mgr.sessions), [newest])
        exits = sorted(p["session_id"] for p, _ in self.outbox
                       if p.get("type") == "term.exit")
        self.assertIn(stale, exits)
        self.assertNotIn(newest, exits)                 # 没把在用的会话也收了
        closes = sorted(e["resource"] for e in self.audit.events
                        if e["kind"] == "term.close")
        # 收一条 = 审计一条：宽限窗改成延后收割之后，这条对应关系最容易先烂掉。
        self.assertEqual(closes, exits)

    async def test_error_frame_echoes_tag(self):
        """配额撞闸时 term.error 必须回带发起方的 tag：多标签下同一条连接共用一个
        下行口，不带 tag 就分不清是哪个标签失败，会把不相干的标签一起演成出错。"""
        from edesk.api.terminal import handle_ws_frame

        app = self._ws_app()
        conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, conn, "term.open", {"tag": "tab-1"})
        i = 0
        while len(self.mgr.sessions) < TerminalConfig().max_sessions:
            await self.mgr.open(owner_sid=f"sid-fill-{i}", principal="op")
            i += 1
        await handle_ws_frame(app, conn, "term.open", {"tag": "tab-overflow"})
        err = conn.sent[-1]
        self.assertEqual(err["type"], "term.error", err)
        self.assertIn("limit", err["error"])
        self.assertEqual(err["tag"], "tab-overflow")

    # ---- B15 后端小账·一：term.input 的单帧字节闸 --------------------------
    async def _open_spied(self) -> tuple[str, list[str]]:
        """开一个会话，并把 backend 的 write 换成记录器。

        为什么非要盯「写没写」：闸的口径是**整帧拒收**，而「截断着喂」同样一句异常
        都不抛，光看异常和看 input_writes 都可能被糊过去，所以直接量后端收到什么。
        """
        session_id, _ = await self.mgr.open(owner_sid="sid-A", principal="op")
        ms = self.mgr.sessions[session_id]
        writes: list[str] = []
        real_write = ms.session.write

        async def spy(data: str) -> None:
            writes.append(data)
            await real_write(data)

        ms.session.write = spy          # type: ignore[assignment]
        return session_id, writes

    async def test_input_frame_over_byte_limit_refused_without_write(self):
        """超限：零字节进 PTY，报错里带实际字节数与上限（静默截断＝用户以为粘全了）。"""
        from edesk.api.terminal import MAX_INPUT_FRAME_BYTES, TerminalError

        session_id, writes = await self._open_spied()
        payload = "x" * (MAX_INPUT_FRAME_BYTES + 1)
        with self.assertRaises(TerminalError) as ctx:
            await self.mgr.input(session_id, "sid-A", payload)
        self.assertEqual(writes, [])
        self.assertEqual(self.mgr.sessions[session_id].input_writes, 0)
        reason = str(ctx.exception)
        self.assertIn(str(len(payload)), reason)
        self.assertIn(str(MAX_INPUT_FRAME_BYTES), reason)
        # 拒收不许把会话打断：闸后的正常帧照旧喂进去
        await self.mgr.input(session_id, "sid-A", "echo ok\r")
        self.assertEqual(writes, ["echo ok\r"])

    async def test_input_frame_exactly_at_limit_accepted(self):
        """边界口径：上限之内（含刚好等于）一律放行，闸只拦「超过」。"""
        from edesk.api.terminal import MAX_INPUT_FRAME_BYTES

        session_id, writes = await self._open_spied()
        payload = "x" * MAX_INPUT_FRAME_BYTES
        await self.mgr.input(session_id, "sid-A", payload)
        self.assertEqual(writes, [payload])
        self.assertEqual(self.mgr.sessions[session_id].input_writes, 1)

    async def test_input_gate_counts_utf8_bytes_not_characters(self):
        """计量口径是字节：一串汉字的字符数看着没超，UTF-8 下已经三倍超限——
        按 len(str) 设闸等于给 CJK 粘贴留了个三倍大的后门。"""
        from edesk.api.terminal import MAX_INPUT_FRAME_BYTES, TerminalError

        session_id, writes = await self._open_spied()
        payload = "字" * (MAX_INPUT_FRAME_BYTES // 3 + 1)
        self.assertLess(len(payload), MAX_INPUT_FRAME_BYTES)   # 字符数看着是合法的
        with self.assertRaises(TerminalError) as ctx:
            await self.mgr.input(session_id, "sid-A", payload)
        self.assertIn(str(len(payload.encode("utf-8"))), str(ctx.exception))
        self.assertEqual(writes, [])

    async def test_input_gate_refusal_surfaces_as_term_error_with_tag(self):
        """拒绝必须回到发起方：term.error 带 tag（前端 term.js:977 把它演成 danger
        notice），否则多标签下用户只看得到屏幕不动，不知道被闸了。"""
        from edesk.api.terminal import MAX_INPUT_FRAME_BYTES, handle_ws_frame

        app = self._ws_app()
        conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, conn, "term.open", {"tag": "tab-gate"})
        session_id = conn.sent[-1]["session_id"]
        conn.sent.clear()
        await handle_ws_frame(app, conn, "term.input", {
            "session_id": session_id, "tag": "tab-gate",
            "data": "y" * (MAX_INPUT_FRAME_BYTES + 1),
        })
        err = conn.sent[-1]
        self.assertEqual(err["type"], "term.error", err)
        self.assertEqual(err["tag"], "tab-gate")
        self.assertIn("too large", err["error"])
        self.assertIn(str(MAX_INPUT_FRAME_BYTES), err["error"])

    # ---- B15 后端小账·二：死字段 TerminalManager._seq ---------------------
    def test_dead_seq_field_is_gone(self):
        """`_seq` 原本只在 __init__ 里赋 0，全仓（src/tests/scripts/web）无一处读它，
        也没有自增——死代码（同类判定见 terminal_osc 的注释）。
        这条同时钉「实例上没这属性」和「源码里连注释都不留 _seq」：将来谁再写
        self._seq = 0 就红，要么给出真读方，要么别再留第二本死账。
        """
        self.assertNotIn("_seq", vars(self.mgr))
        source = (Path(__file__).resolve().parents[1]
                  / "src" / "edesk" / "api" / "terminal.py")
        self.assertNotIn("_seq", source.read_text(encoding="utf-8"))


class TestOscTap(unittest.TestCase):
    """表二 #2/#3/#4 的扫描器本体：必须流式、必须不吞半截、必须不动别的字节。

    这些用例刻意跑在纯 Python 层（不碰 PTY/exec），因为「PTY 把一条 OSC 拆成两
    帧」这件事只能在扫描器这一层被稳定地复现——真机上它是时序问题，测试里它是
    feed() 的调用顺序问题。
    """

    def test_title_recognised_in_one_piece(self):
        tap = OscTap()
        text, events = tap.feed("out\x1b]0;edesk\x07more")
        self.assertEqual(text, "out\x1b]0;edesk\x07more")   # 原样转发，不剥
        self.assertEqual([(e.kind, e.data["title"]) for e in events],
                         [("title", "edesk")])

    def test_sequence_split_across_reads_still_recognised(self):
        """一条 OSC 被 PTY 拆成三次 read：事件必须照样出来，而且只出一次。"""
        tap = OscTap()
        chunks = ["\x1b]0;ed", "esk\x07", "rest"]
        out = []
        events = []
        for chunk in chunks:
            text, evs = tap.feed(chunk)
            out.append(text)
            events.extend(evs)
        self.assertEqual("".join(out), "".join(chunks))
        self.assertEqual([(e.kind, e.data["title"]) for e in events],
                         [("title", "edesk")])

    def test_split_at_the_escape_itself(self):
        """最坏拆法：ESC 落在帧尾，`]"` 在下一帧。"""
        tap = OscTap()
        first, ev1 = tap.feed("a\x1b")
        self.assertEqual((first, ev1), ("a", []))
        second, ev2 = tap.feed("]7;file://box/etc\x07b")
        self.assertEqual(second, "\x1b]7;file://box/etc\x07b")
        self.assertEqual([(e.kind, e.data["cwd"]) for e in ev2], [("cwd", "/etc")])

    def test_unterminated_sequence_is_flushed_not_swallowed(self):
        """没闭合的半截不许把后续输出吃掉：超上限就原样吐回字节流，不猜语义。"""
        from edesk.backends.terminal_osc import MAX_SEQUENCE_BYTES

        tap = OscTap()
        junk = "\x1b]0;" + "x" * MAX_SEQUENCE_BYTES
        text, events = tap.feed(junk)
        self.assertEqual(events, [])          # 猜出来的标题不如不报
        self.assertEqual(text, junk)          # 字节一个不丢
        self.assertEqual(tap.pending_bytes, 0)
        tail, ev = tap.feed("\x07after")
        self.assertEqual((tail, ev), ("\x07after", []))

    def test_csi_and_unknown_osc_pass_through_untouched(self):
        """颜色/光标序列不是我们的事：字节必须逐字一致，零事件。"""
        tap = OscTap()
        stream = "\x1b[31mred\x1b[0m \x1b[?1049h \x1b]52;c;aGVsbG8=\x07 ok"
        text, events = tap.feed(stream)
        self.assertEqual(text, stream)
        self.assertEqual(events, [])

    def test_st_terminator_and_icon_only_titles(self):
        tap = OscTap()
        _, events = tap.feed("\x1b]2;title\x1b\\tail")
        self.assertEqual(events[0].data["title"], "title")
        tap2 = OscTap()
        _, events2 = tap2.feed("\x1b]1;just-an-icon\x07")
        self.assertEqual(events2, [])          # 图标名不进标题（两家是不同字段）

    def test_133_segments_and_exit_code(self):
        tap = OscTap()
        _, events = tap.feed(
            format_osc("133;A") + format_osc("133;B")
            + format_osc("133;E;git commit -m 'a b'") + format_osc("133;C")
            + format_osc("133;D;1"))
        kinds = [(e.kind, e.data) for e in events]
        self.assertEqual(kinds[0], ("segment", {"segment": "A"}))
        self.assertEqual(kinds[1], ("segment", {"segment": "B"}))
        self.assertEqual(kinds[2], ("command", {"command": "git commit -m 'a b'"}))
        self.assertEqual(kinds[3], ("segment", {"segment": "C"}))
        self.assertEqual(kinds[4], ("segment", {"segment": "D", "exit_code": 1}))

    def test_133_d_without_code_and_with_junk(self):
        """退出码缺失/非数字：段还是要报（前端要知道「命令结束了」），码给 None。"""
        tap = OscTap()
        _, events = tap.feed(format_osc("133;D") + format_osc("133;D;abc"))
        self.assertEqual([e.data["exit_code"] for e in events], [None, None])

    def test_133_p_cwd_param_block(self):
        tap = OscTap()
        _, events = tap.feed(format_osc("133;P;Cwd=/tmp/a b"))
        self.assertEqual(events[0].kind, "cwd")
        self.assertEqual(events[0].data["cwd"], "/tmp/a b")

    def test_control_chars_cannot_forge_a_second_event(self):
        """命令行里混进 BEL/ESC：先剥掉再上线，否则一条命令能演成两条事件。"""
        from edesk.backends.terminal_osc import sanitize_text

        dirty = "rm -rf /\x07\x1b]0;pwned\x07 tail"
        clean = sanitize_text(dirty, 2000)
        self.assertNotIn("\x07", clean)
        self.assertNotIn("\x1b", clean)
        self.assertIn("tail", clean)

    def test_flush_releases_held_bytes(self):
        """会话关闭时 tap 里的半截必须交出去，不然 scrollback 少一段。"""
        tap = OscTap()
        tap.feed("\x1b]0;never-ending")
        self.assertEqual(tap.pending_bytes, len("\x1b]0;never-ending"))
        self.assertEqual(tap.flush(), "\x1b]0;never-ending")
        self.assertEqual(tap.pending_bytes, 0)


class TestWindowsPathLocalization(unittest.TestCase):
    """Git Bash 报来的是 POSIX 写法，Windows 那一侧必须有**一颗**函数把它换成本机写法。

    立案的现场（2026-11-15 真程序截图）：窗标题写着 `~/Desktop/edesk/.dev-state`，
    Git 抽屉却演「⑂ 不是仓库 / 终端还没有目录」——ConPTY 那条路压根没注入 rc，
    OSC 7 一个字都没有；注入之后拿到的又是 `/c/Users/...`，`os.path.isdir` 不认，
    照样演「不是仓库」。两条都在这一组用例里钉住。
    """

    def _nt(self):
        from unittest import mock

        from edesk.backends import terminal_osc as osc
        return mock.patch.object(osc.os, "name", "nt")

    def test_msys_cygdrive_and_uri_paths_all_become_drive_letters(self):
        from edesk.backends import terminal_osc as osc

        with self._nt():
            self.assertEqual(osc.file_uri_to_path("file://examplebox/c/Users/me/proj"),
                             r"C:\Users\me\proj")
            self.assertEqual(osc.file_uri_to_path("file://h/cygdrive/d/a b/proj"),
                             r"D:\a b\proj")
            self.assertEqual(osc.file_uri_to_path("file://h/C:/Users/me/proj"),
                             r"C:\Users\me\proj")
            self.assertEqual(osc.file_uri_to_path("/c"), "C:\\")
            # 盘符之外的东西不许瞎翻译
            self.assertEqual(osc.file_uri_to_path("file://h/mnt/c/Users/me"),
                             "/mnt/c/Users/me")
            self.assertEqual(osc.file_uri_to_path("file://h/home/user/proj"),
                             "/home/user/proj")
            self.assertEqual(osc.file_uri_to_path("file://h//srv/share/x"),
                             "//srv/share/x")
            self.assertEqual(osc.file_uri_to_path(""), None)

    def test_git_bash_title_prefix_does_not_defeat_the_localize(self):
        """Git Bash 的 PS1 标题带 ``MINGW64:`` 前缀，剥掉之后才换得成盘符。

        立案现场：窗标题 ``MINGW64:/c/Users/me/Desktop/edesk/.dev-state``，
        Git 抽屉同一目录写 ``C:/Users/me/Desktop/edesk``——同一个目录两种写法，
        用户只能怀疑「面板根本没跟着终端走」。真机 raw 字节里抓到的就是这一串。
        """
        from edesk.backends import terminal_osc as osc

        with self._nt():
            tap = osc.OscTap()
            _, events = tap.feed(osc.format_osc("0;MINGW64:/c/Users/me/proj"))
            self.assertEqual(events[0].data["title"], r"C:\Users\me\proj")
            for prefix in ("MSYS", "UCRT64"):
                _, ev = osc.OscTap().feed(osc.format_osc(f"0;{prefix}:/d/a b"))
                self.assertEqual(ev[0].data["title"], r"D:\a b", prefix)
            # 不是前缀的冒号不许乱剥（应用自己把标题设成 "build: ok" 之类）
            _, ev = osc.OscTap().feed(osc.format_osc("0;build: ok"))
            self.assertEqual(ev[0].data["title"], "build: ok")

    def test_posix_hosts_pass_the_path_through_untouched(self):
        """同一颗函数在 Linux 上必须一个字都不改：`/c` 在那儿是个真目录名。"""
        from unittest import mock

        from edesk.backends import terminal_osc as osc

        with mock.patch.object(osc.os, "name", "posix"):
            self.assertEqual(osc.file_uri_to_path("file://box/c/Users/me/proj"),
                             "/c/Users/me/proj")

    def test_osc0_title_goes_through_the_same_localize(self):
        """标题与 OSC 7 共用一颗 _localize（第七章「只允许一处实现」）。"""
        from edesk.backends import terminal_osc as osc

        with self._nt():
            tap = osc.OscTap()
            _, events = tap.feed(osc.format_osc("0;/c/Users/me/proj"))
            self.assertEqual(events[0].kind, "title")
            self.assertEqual(events[0].data["title"], r"C:\Users\me\proj")


class TestShellIntegration(unittest.TestCase):
    """表二 #12：注入的 rc 是 133/7 有没有数据的唯一来源，所以按文本钉。"""

    def test_bash_plan_uses_rcfile_and_keeps_history_off_disk(self):
        from edesk.backends import shell_integration as si

        plan = si.plan_for("/bin/bash")
        self.assertIsNotNone(plan)
        self.assertEqual(plan.argv[0], "/bin/bash")
        self.assertEqual(plan.argv[1], "--rcfile")
        rc = Path(plan.argv[2])
        self.assertTrue(rc.is_file(), plan.argv)
        text = rc.read_text(encoding="utf-8")
        self.assertIn("PROMPT_COMMAND", text)
        self.assertIn("trap '__ldterm_preexec' DEBUG", text)
        # 序列是走 __ldterm_seq 这个 helper 发的（wire 格式只在
        # terminal_osc.format_osc 一处定义），所以钉 helper + 各段参数。
        self.assertIn("\\033]133;%s\\007", text)
        self.assertIn('"D;$__ld_rc"', text)
        self.assertIn('"E;${__ld_c:0:2000}"', text)
        self.assertIn('"C"', text)
        self.assertIn("\\033]7;file://", text)
        # 用户自己的 rc 必须先被 source 进来，否则提示符/别名全没了
        self.assertIn('.bashrc', text)
        # 口令/历史红线：不许打开落盘历史，也不许动 HISTFILE。注释里允许提到
        # HISTFILE（要交代为什么不动它），所以判据只看真正的 shell 语句。
        code = "\n".join(line for line in text.splitlines()
                         if not line.lstrip().startswith("#"))
        self.assertNotIn("HISTFILE", code)
        self.assertNotIn("history -w", code)
        self.assertNotIn("set -o history", code)
        self.assertNotIn("HISTFILE", str(plan.env))
        # E 的正文只取「整行」，绝不退回 $BASH_COMMAND：后者是 per-simple-command
        # （先 ls 再 wc -l），正好是审计红线不想要的粒度。
        self.assertNotIn("BASH_COMMAND", code)
        # 启动闸：一个提示符都还没画出来时不许报命令（否则历史文件里的旧命令
        # 会被当成本会话敲的审计一次——实测踩过）。
        self.assertIn("__ldterm_prompts", code)
        # 时序钉：DEBUG trap 必须排在 PROMPT_COMMAND/PS0 赋值之后。开发时先装
        # trap 后赋值，结果 rc 自己那几行赋值被当成「用户命令」审计了一遍。
        self.assertGreater(text.index("trap '__ldterm_preexec' DEBUG"),
                           text.index("PS0="))


    def test_zsh_plan_uses_zdotdir_and_preexec(self):
        from edesk.backends import shell_integration as si

        plan = si.plan_for("/usr/bin/zsh")
        self.assertIsNotNone(plan)
        zdot = Path(plan.env["ZDOTDIR"])
        self.assertTrue((zdot / ".zshrc").is_file(), plan.env)
        text = (zdot / ".zshrc").read_text(encoding="utf-8")
        self.assertIn("add-zsh-hook preexec", text)
        self.assertIn("add-zsh-hook precmd", text)
        self.assertIn("\\033]133;%s\\007", text)
        self.assertIn('"E;${__ld_c:0:2000}"', text)
        self.assertIn('"D;$__ld_rc"', text)

    def test_unrecognised_shell_gets_no_plan(self):
        """dash/sh/fish/cmd 一律不注入：宁可不报分段，也不演一套半通的 shell 方言。"""
        from edesk.backends import shell_integration as si

        for shell in ("/bin/sh", "/bin/dash", "/usr/bin/fish",
                      r"C:\\Windows\\System32\\cmd.exe", ""):
            self.assertIsNone(si.plan_for(shell), shell)
        self.assertFalse(si.is_supported("/bin/dash"))
        self.assertTrue(si.is_supported("/bin/bash"))
        self.assertTrue(si.is_supported(r"C:\Program Files\Git\bin\bash.exe"))

    def test_integration_escape_hatch_disables_everything(self):
        """EDESK_TERM_INTEGRATION=0 是唯一的一刀切开关（排查用），必须真生效。"""
        from edesk.backends import shell_integration as si

        old = os.environ.get("EDESK_TERM_INTEGRATION")
        os.environ["EDESK_TERM_INTEGRATION"] = "0"
        try:
            self.assertIsNone(si.plan_for("/bin/bash"))
        finally:
            if old is None:
                os.environ.pop("EDESK_TERM_INTEGRATION", None)
            else:
                os.environ["EDESK_TERM_INTEGRATION"] = old

    def test_rcfile_for_is_the_bash_only_slice_of_plan_for(self):
        """ConPTY 只要 rc 文件（它不递 env），所以这一颗必须与 plan_for 同源。"""
        from edesk.backends import shell_integration as si

        plan = si.plan_for("/bin/bash")
        self.assertEqual(si.rcfile_for("/bin/bash"), plan.argv[2])
        self.assertEqual(si.rcfile_for(r"C:\Users\me\.git\bin\bash.exe"),
                         si.rcfile_for("/bin/bash"))
        for other in ("/bin/zsh", "/bin/sh", r"C:\Windows\System32\cmd.exe", ""):
            self.assertIsNone(si.rcfile_for(other), other)
        old = os.environ.pop("EDESK_TERM_INTEGRATION", None)
        os.environ["EDESK_TERM_INTEGRATION"] = "0"
        try:
            self.assertIsNone(si.rcfile_for("/bin/bash"))
        finally:
            if old is None:
                os.environ.pop("EDESK_TERM_INTEGRATION", None)
            else:
                os.environ["EDESK_TERM_INTEGRATION"] = old

    @unittest.skipUnless(os.name == "nt", "ConPTY is Windows-only")
    def test_conpty_bash_argv_carries_the_rcfile_before_the_dash_i(self):
        """Windows 上给 bash 注入 rc 的两个实测坑，都在这里钉住顺序。

        ① MSYS bash 5.2 对 ``-i --rcfile X``（以及 ``-i --norc``）直接回
           ``bash: --: invalid option`` 打印 usage 退出，会话一个字都不输出；
           ``--rcfile X -i`` 正常。本机 2026-11-15 逐条试过，别改回去。
        ② 操作员在配置里自己点名旗标时，argv 照他的字面来，我们不往里塞东西
           ——这条判据比第①条更早返回，所以比对 shell 名时必须两边都去掉 .exe
           （配置里写 `bash`，探测出来的是 `bash.exe`）。
        """
        from edesk.backends import shell_integration as si
        from edesk.backends.terminal_conpty import _shell_argv

        bash = r"C:\Program Files\Git\bin\bash.exe"
        argv = _shell_argv(bash)
        self.assertEqual(argv[0], bash)
        self.assertIn("--rcfile", argv)
        self.assertLess(argv.index("--rcfile"), argv.index("-i"), argv)
        self.assertEqual(argv[2], si.rcfile_for(bash))
        self.assertEqual(_shell_argv(r"C:\a\cmd.exe"), [r"C:\a\cmd.exe"])
        self.assertEqual(_shell_argv(bash, "bash --norc"), ["bash", "--norc"])
        self.assertEqual(_shell_argv(bash, "zsh --norc")[1], "--rcfile")

    @unittest.skipUnless(shutil.which("bash"), "no bash on this host")
    def test_live_bash_actually_emits_the_sequences(self):
        """注入不是「rc 文本看起来对」就算数：真起一个 bash，把它吐的字节喂进
        OscTap，验服务端那一侧真的认得 133/7。

        这个用例跑在管道 stdin 上（没有 PTY），而 bash 在没有 readline 时是
        「执行完才把这一行写进历史」，于是 E 会比对应命令晚出现一条 —— 生产路径
        （terminal_pty 的 PTY）里 readline 在 accept-line 就写历史，不会滞后。
        所以判据绕开「E 与命令一一对应」这条只有 PTY 才成立的时序，钉住三件与
        滞后无关的事实：分段真的出现、失败命令的退出码真的是 1、而 E 的正文
        **只可能**是这里真的敲过的四行之一（HOME 是空的、HISTFILE=/dev/null，
        所以任何别处的旧命令冒出来就是幻影，正是要防的那件事）。
        """
        import subprocess

        from edesk.backends import shell_integration as si

        bash = shutil.which("bash")
        plan = si.plan_for(bash)
        self.assertIsNotNone(plan)
        home = tempfile.mkdtemp(prefix="edesk-bash-home-")
        env = {**os.environ, **plan.env, "HOME": home,
               "HISTFILE": os.devnull, "PROMPT_COMMAND": ""}
        lines = ["echo ld-int-1", "echo ld-int-2", "false", "exit"]
        try:
            proc = subprocess.Popen([plan.argv[0], "--rcfile", plan.argv[2], "-i"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, env=env)
            try:
                for line in lines:
                    proc.stdin.write(line.encode() + b"\n")
                    proc.stdin.flush()
                    time.sleep(0.25)
                out, _ = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _ = proc.communicate()
        finally:
            shutil.rmtree(home, ignore_errors=True)

        _screen, events = OscTap().feed(out.decode("utf-8", "replace"))
        segments = [ev.data["segment"] for ev in events if ev.kind == "segment"]
        codes = [ev.data.get("exit_code") for ev in events
                 if ev.kind == "segment" and ev.data["segment"] == "D"]
        commands = [ev.data["command"] for ev in events if ev.kind == "command"]
        cwd_events = [ev for ev in events if ev.kind == "cwd"]
        self.assertTrue({"A", "C", "D"} <= set(segments), segments)
        self.assertIn(1, codes, codes)                    # false 的退出码到得了服务端
        self.assertTrue(commands, "E 段一条都没有")
        self.assertTrue(set(commands) <= set(lines), commands)   # 没有幻影命令
        self.assertTrue(cwd_events, "OSC 7 一条都没有")


class TestExecColumnWrap(unittest.IsolatedAsyncioTestCase):
    """表二 #1 的 Windows 半边：exec 后端没有 ConPTY，就自己按 cols 折行。"""

    def setUp(self):
        self.backend = ExecTerminalBackend(TerminalConfig())

    async def asyncTearDown(self):
        await self.backend.close()

    async def _attach(self, cols: int = 80, rows: int = 24):
        session = await self.backend.spawn(cols, rows)
        chunks: list[str] = []
        session.set_output_callback(chunks.append)
        chunks.clear()
        return session, chunks

    @staticmethod
    def _screen(text: str) -> str:
        """剥掉所有转义序列，只留「屏幕上打得出来」的字符。

        为什么必须剥：133;E 的正文里就有那 95 个 z，不剥的话 count 出来是回显 +
        输出 + OSC 载荷三份，判据就变成猜数字了。序列边界用后端自己的
        ``_ColumnWrap._escape_end``，与折行器同一套口径。
        """
        from edesk.backends.terminal_exec import _ColumnWrap

        out: list[str] = []
        i, n = 0, len(text)
        while i < n:
            if text[i] == "\x1b":
                i = _ColumnWrap._escape_end(text, i)
                continue
            out.append(text[i])
            i += 1
        return "".join(out)

    async def test_long_output_is_wrapped_at_cols(self):
        """真实命令的长输出必须被折行：cols 只是存字段 = resize 根本没生效。"""
        session, chunks = await self._attach(cols=20)
        marker = "z" * 95
        await session.write(f"echo {marker}\r")
        joined = "".join(chunks)
        screen = self._screen(joined)
        self.assertIn("\r\n", screen)
        for line in screen.replace("\r\n", "\n").split("\n"):
            self.assertLessEqual(len(line), 20, repr(line))
        # 内容一字不少（只折行，不截断）：95 个在敲进去的回显里、95 个在输出里
        self.assertEqual(screen.count("z"), 190)

    async def test_resize_changes_the_wrap_width(self):
        session, chunks = await self._attach(cols=80)
        await session.resize(10, 24)
        chunks.clear()
        await session.write("echo " + "y" * 30 + "\r")
        screen = self._screen("".join(chunks))
        for line in screen.replace("\r\n", "\n").split("\n"):
            self.assertLessEqual(len(line), 10, repr(line))
        self.assertEqual(screen.count("y"), 60)        # 回显 + 输出

    async def test_escape_sequences_are_never_torn(self):
        """折行绝不许插进转义序列内部：撕开的 CSI 比超宽的行长得多。"""
        from edesk.backends.terminal_exec import _ColumnWrap

        wrap = _ColumnWrap(10)
        out = wrap.feed("\x1b[38;5;196m" + "q" * 25 + "\x1b[0m")
        self.assertIn("\x1b[38;5;196m", out)        # 序列本体完整
        self.assertIn("\x1b[0m", out)
        self.assertNotIn("\x1b[38;5\n", out)
        self.assertEqual(out.count("\n"), 2)         # 25 列 → 10|10|5，两处断点
        stripped = out.replace("\x1b[38;5;196m", "").replace("\x1b[0m", "")
        self.assertEqual(stripped.replace("\r\n", ""), "q" * 25)

    async def test_wide_and_control_chars_count_honestly(self):
        from edesk.backends.terminal_exec import _ColumnWrap

        wrap = _ColumnWrap(4)
        out = wrap.feed("汉汉汉")                     # 每字两列 → 2 + 2
        self.assertEqual(out, "汉汉\r\n汉")
        wrap2 = _ColumnWrap(4)
        self.assertEqual(wrap2.feed("\x1b]133;D;0\x07abcd"), "\x1b]133;D;0\x07abcd")

    async def test_backspace_does_not_push_the_counter_forward(self):
        """行编辑回显（\\b \\b）若被当成列前进，折行点会一路漂到右边。"""
        from edesk.backends.terminal_exec import _ColumnWrap

        wrap = _ColumnWrap(10)
        wrap.feed("abcdefghij")                      # 正好填满
        self.assertEqual(wrap.col, 10)
        out = wrap.feed("\b \bk")
        self.assertTrue(out.startswith("\b \b"))
        self.assertNotIn("\r\n", out)                 # 退过格才写得下

    async def test_crlf_normalisation_survives_wrapping(self):
        session, chunks = await self._attach(cols=8)
        await session.write("echo " + "w" * 17 + "\r")
        joined = "".join(chunks)
        self.assertIn("\r\n", joined)
        self.assertNotIn("\n\r", joined)


class TestExecTerminalBackend(unittest.IsolatedAsyncioTestCase):
    """批十八（2026-09-27 用户点名「输入回车就可以执行命令，否则不是终端」）：
    exec 后端逐行真跑宿主 shell，提示符自绘、无横幅。"""

    def setUp(self):
        self.backend = ExecTerminalBackend(TerminalConfig())

    async def asyncTearDown(self):
        await self.backend.close()

    async def _attach(self) -> tuple[object, list[str]]:
        session = await self.backend.spawn(80, 24)
        chunks: list[str] = []
        session.set_output_callback(chunks.append)
        return session, chunks

    async def test_prompt_only_no_banner(self):
        session, chunks = await self._attach()
        self.assertEqual(len(chunks), 1)   # 挂上回调只吐一个提示符，无横幅
        joined = "".join(chunks)
        self.assertTrue(joined.endswith("> ") or joined.endswith("$ "))
        self.assertNotIn("mock-terminal", joined)
        info = await session.info()
        self.assertEqual(info.shell, "exec")
        self.assertTrue(session.session_id.startswith("x"))

    async def test_echo_really_executes(self):
        session, chunks = await self._attach()
        await session.write("echo exec-9f3a-check\r")
        self.assertIn("exec-9f3a-check", "".join(chunks))
        self.assertTrue((await session.info()).alive)

    async def test_cd_tracks_cwd_and_bad_dir_honest(self):
        session, chunks = await self._attach()
        await session.write("cd ..\r")
        expect = os.path.normpath(os.path.join(os.path.expanduser("~"), ".."))
        self.assertEqual((await session.info()).extra.get("cwd"), expect)
        chunks.clear()
        await session.write("cd definitely-not-a-dir-9x7\r")
        self.assertIn("no such directory", "".join(chunks))
        self.assertEqual((await session.info()).extra.get("cwd"), expect)  # 失败不改目录

    async def test_backspace_edits_line(self):
        session, chunks = await self._attach()
        await session.write("echooX\r")     # 先打出错误命令再退格改掉
        chunks.clear()
        await session.write("X\x7f\r")      # 退格后成 echo <marker>
        # 上一行是 "echooX" 命令（shell 报 command not found），本行输入 X⌫ 即空行
        joined = "".join(chunks)
        self.assertIn("\b \b", joined)

    async def test_ctrl_c_discards_line(self):
        session, chunks = await self._attach()
        await session.write("ghost-line")
        chunks.clear()
        await session.write("\x03")
        joined = "".join(chunks)
        self.assertIn("^C", joined)
        chunks.clear()
        await session.write("\r")           # 弃行后回车 = 空行，只再来个提示符
        self.assertNotIn("ghost-line", "".join(chunks))

    async def test_stage_line_without_cr_does_not_run(self):
        """批〇三 G12/F3：前端 stage()「填到输入行但不回车」只喂字符、不喂 \\r。
        exec 后端逐字符本地回显（terminal_exec.py:89-91），所以填上去的内容**看得见**
        而**没跑**；补一个 \\r 才真执行。这条把「填而不 run 不只成立在 PTY 上」（R13）
        钉在后端，前端那半由真浏览器取证的 G12 组钉帧形状。"""
        session, chunks = await self._attach()
        chunks.clear()                                        # 丢掉首屏提示符，只量这次填的字符
        await session.write("echo stage-7c41-norun")
        self.assertEqual("".join(chunks), "echo stage-7c41-norun")   # 只有回显，零执行输出
        chunks.clear()
        await session.write("\r")
        self.assertIn("stage-7c41-norun", "".join(chunks))           # 回车才真跑

    async def test_exit_closes_session(self):
        session, chunks = await self._attach()
        await session.write("exit 3\r")
        info = await session.info()
        self.assertFalse(info.alive)
        self.assertEqual(info.extra.get("exit_code"), 3)
        self.assertEqual(self.backend.live_count(), 0)
        chunks.clear()
        await session.write("echo dead\r")  # 死后输入一律无声
        self.assertEqual("".join(chunks), "")

    async def test_geometry_and_closed_backend(self):
        with self.assertRaises(ValueError):
            await self.backend.spawn(1, 24)
        await self.backend.close()
        self.assertEqual(self.backend.capabilities(), set())
        with self.assertRaises(RuntimeError):
            await self.backend.spawn(80, 24)

    # ---- B15 后端小账·三：内置命令的 POSIX 拆词 ----------------------------
    def test_split_commandline_posix_quoting(self):
        """POSIX 侧四种行为逐一点名：单引号含空格、双引号、反斜杠转义、不配对引号
        （最后一种必须 ValueError，不许半吞）。"""
        from edesk.backends.terminal_exec import split_commandline

        self.assertEqual(split_commandline("cd 'My Docs'", posix=True), ["cd", "My Docs"])
        self.assertEqual(split_commandline('cd "My Docs"', posix=True), ["cd", "My Docs"])
        self.assertEqual(split_commandline(r"cd My\ Docs", posix=True), ["cd", "My Docs"])
        self.assertEqual(split_commandline("grep 'a b' f", posix=True), ["grep", "a b", "f"])
        self.assertEqual(split_commandline("exit 3", posix=True), ["exit", "3"])
        with self.assertRaises(ValueError):
            split_commandline("exit '3", posix=True)
        with self.assertRaises(ValueError):
            split_commandline('cd "My Docs', posix=True)

    def test_split_commandline_windows_keeps_backslashes(self):
        """Windows 侧的反斜杠坑：posix=True 会把 ``C:\\Users\\x`` 啃成 ``C:Usersx``
        （路径作废），所以宿主是 nt 时必须走 posix=False；引号由 _strip_quotes 成对剥。
        已知代价照写：posix=False 下反斜杠不是转义符，``My\\ Docs`` 就拆成两段——
        cmd.exe 本来也不认反斜杠转义，这不是我们的引号方言。
        """
        from edesk.backends.terminal_exec import split_commandline

        self.assertEqual(split_commandline(r"cd C:\Users\x", posix=False), ["cd", r"C:\Users\x"])
        self.assertEqual(split_commandline(r'cd "C:\Program Files"', posix=False),
                         ["cd", r"C:\Program Files"])
        self.assertEqual(split_commandline("cd 'My Docs'", posix=False), ["cd", "My Docs"])
        self.assertEqual(split_commandline(r"cd My\ Docs", posix=False), ["cd", "My\\", "Docs"])
        self.assertEqual(split_commandline("exit 3", posix=False), ["exit", "3"])
        with self.assertRaises(ValueError):
            split_commandline("exit '3", posix=False)

    def test_split_commandline_default_follows_host(self):
        """默认口径＝跟随宿主（不写死不区分 nt/posix 的一套数）。"""
        from edesk.backends import terminal_exec

        expect = ["cd", "My Docs"] if terminal_exec._host_is_posix() else ["cd", "My\\", "Docs"]
        self.assertEqual(terminal_exec.split_commandline(r"cd My\ Docs"), expect)

    async def test_cd_quoted_dir_with_space(self):
        """真走一遍内置 cd：目录名带空格、整串引号包住。旧 ``cmd.split()`` 口径把它
        拆成两段，第一段当然是「no such directory」，用户的目录被半吞。"""
        path = tempfile.mkdtemp(prefix="edesk sp 9x ")
        self.addCleanup(shutil.rmtree, path, True)
        session, chunks = await self._attach()
        quote = '"' if os.name == "nt" else "'"    # cmd.exe 认双引号；POSIX 单引号最稳
        await session.write(f"cd {quote}{path}{quote}\r")
        self.assertEqual((await session.info()).extra.get("cwd"), os.path.normpath(path),
                         "".join(chunks))
        self.assertNotIn("no such directory", "".join(chunks))

    async def test_unbalanced_quote_is_honest_error_not_half_action(self):
        """不配对引号：打一句 parse error，**什么都不执行**——
        ``exit '3`` 半吞就变成用户没要求的登出，``cd 'x`` 半吞就变成切错目录。"""
        session, chunks = await self._attach()
        cwd_before = (await session.info()).extra.get("cwd")
        await session.write("exit '3\r")
        self.assertIn("parse error", "".join(chunks))
        self.assertTrue((await session.info()).alive)
        self.assertEqual(self.backend.live_count(), 1)
        chunks.clear()
        await session.write("cd 'My Docs\r")
        self.assertIn("parse error", "".join(chunks))
        self.assertEqual((await session.info()).extra.get("cwd"), cwd_before)

    async def test_quoted_argument_reaches_the_shell_whole(self):
        """普通命令这条路不拆词：整行交给宿主 shell，所以带空格的引号参数天生是一段。
        （旧账里「grep 'a b' f 会被拆成 4 段」那句说的是 argv 拆词本身，而真执行从来
        没经过它——这条把「交给 shell」这半边钉住，另半边由上面三个 split 用例钉。）"""
        session, chunks = await self._attach()
        marker = "a b 9x"
        script = "import sys;print(chr(35).join(sys.argv[1:]))"
        # script 里的分隔符用 chr(35) 而不是字面量 '#'：POSIX 单引号不能嵌套，
        # 写成 '...print('#'.join(...))' 时外层引号在 '#' 前就闭合了，shell 会把
        # 引号拼成一整个词（print(#.join(...))），测的就不再是「不拆词」而是引号语法。
        if os.name == "nt":
            line = f'"{sys.executable}" -c "{script}" "{marker}" f'
        else:
            line = f"'{sys.executable}' -c '{script}' '{marker}' f"
        chunks.clear()
        await session.write(line + "\r")
        joined = "".join(chunks)
        self.assertIn(f"{marker}#f", joined)      # 两段参数：'a b 9x' 与 'f'
        self.assertNotIn("parse error", joined)


class _ProbeSession:
    """可控会话：测试自己决定何时吐字、吐什么 OSC 事件。

    为什么不用 mock/exec 后端做合批与事件用例：那两个的**节奏**不由测试决定
    （mock 一句 echo 吐几块、exec 走宿主 shell），而这两项要量的恰好是节奏与
    形状。这里只实现 L0 契约的方法，其余一律按后端同款签名。
    """

    def __init__(self, session_id: str = "p1") -> None:
        self._id = session_id
        self._callback = None
        self._event_callback = None
        self.cols, self.rows = 80, 24
        self.alive = True
        self.closed = False
        self.writes: list[str] = []

    @property
    def session_id(self) -> str:
        return self._id

    def set_output_callback(self, callback) -> None:
        self._callback = callback

    def set_event_callback(self, callback) -> None:
        self._event_callback = callback

    # -- test drivers ---------------------------------------------------------
    def out(self, text: str) -> None:
        if self._callback is not None:
            self._callback(text)

    def event(self, kind: str, data: dict) -> None:
        if self._event_callback is not None:
            self._event_callback(kind, data)

    # -- contract -------------------------------------------------------------
    async def write(self, data: str) -> None:
        self.writes.append(data)

    async def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows

    async def info(self):
        from edesk.model import TerminalInfo

        return TerminalInfo(session_id=self._id, cols=self.cols, rows=self.rows,
                            alive=self.alive, scrollback_limit=2000,
                            shell="probe", started_at=0.0, extra={"exit_code": 0})

    async def close(self) -> None:
        self.closed = True
        self.alive = False


class _ProbeBackend:
    def __init__(self) -> None:
        self.spawned: list[_ProbeSession] = []

    def capabilities(self) -> set[str]:
        return {"terminal"}

    async def spawn(self, cols: int, rows: int):
        session = _ProbeSession(f"p{len(self.spawned) + 1}")
        self.spawned.append(session)
        return session

    async def close(self) -> None:
        for session in self.spawned:
            await session.close()


class _ManagerHarness(unittest.IsolatedAsyncioTestCase):
    """共用装配：一个探针后端 + 一个把帧收进列表的 publisher。"""

    def _build(self, backend=None):
        from edesk.api.terminal import TerminalManager

        self.audit = FakeAudit()
        self.outbox: list[tuple[dict, str | None]] = []
        self.probe = backend or _ProbeBackend()

        async def publisher(payload: dict, only_sid: str | None = None) -> None:
            self.outbox.append((payload, only_sid))

        self.mgr = TerminalManager(backend=self.probe, config=TerminalConfig(),
                                   audit=self.audit, publisher=publisher)

    async def _open(self, owner_sid: str = "sid-A") -> _ProbeSession:
        await self.mgr.open(owner_sid=owner_sid, principal="op", cols=80, rows=24)
        return self.probe.spawned[-1]

    def _frames(self, type_: str) -> list[dict]:
        return [p for p, _sid in self.outbox if p.get("type") == type_]

    def _sids(self, type_: str) -> list[str | None]:
        return [sid for _p, sid in self.outbox if p_type(_p) == type_]

    async def _drain(self, turns: int = 4) -> None:
        """让出几轮事件循环，把读线程侧排进 call_soon 队列的 chunk 消化完。

        为什么需要：#22 之后 callback 只做 ``call_soon_threadsafe(_ingest)``，
        scrollback/pending 的落账发生在下一轮。这是**时序**适配，不是判据放宽：
        断言的内容与数量一个字没改。
        """
        for _ in range(turns):
            await asyncio.sleep(0)

    async def _settle(self) -> None:
        """:meth:`_drain` 再加上「跨过 20 ms flush 定时器」并再排空一轮。"""
        from edesk.api.terminal import OUTPUT_FLUSH_INTERVAL_SECONDS

        await self._drain()
        await asyncio.sleep(OUTPUT_FLUSH_INTERVAL_SECONDS * 3)
        await self._drain()


def p_type(payload: dict) -> str:
    return payload.get("type", "")


class TestOutputBatching(_ManagerHarness):
    """表二 #22：输出合批 + scrollback 增量计数。"""

    async def asyncSetUp(self):
        self._build()

    async def test_burst_of_chunks_coalesces_into_one_frame(self):
        """一次读取的若干 chunk 必须并成一帧：原来是每 chunk 一个 create_task。"""
        session = await self._open()
        for i in range(6):
            session.out(f"line {i}\r\n")
        await asyncio.sleep(0.1)
        frames = self._frames("term.output")
        self.assertEqual(len(frames), 1, frames)
        self.assertEqual(frames[0]["data"],
                         "".join(f"line {i}\r\n" for i in range(6)))

    async def test_coalesce_loses_nothing_and_splits_nothing(self):
        """合批的硬契约：字节序列逐字等长，且绝不拆行——把跨帧的一行拆成两帧
        等于把 base.py 的发布契约从反面破掉。"""
        session = await self._open()
        stream = ["\x1b[31mwarn", "ing: disk full\x1b[0m\r\n", "next line he", "re\r\n"]
        for chunk in stream:
            session.out(chunk)
        await asyncio.sleep(0.1)
        frames = self._frames("term.output")
        self.assertEqual("".join(f["data"] for f in frames), "".join(stream))
        # 「disk full」这一行原来被 PTY 拆成两块，合批后必须在同一帧里
        self.assertIn("disk full", frames[0]["data"])
        self.assertIn("ing: disk", frames[0]["data"])

    async def test_two_bursts_keep_order(self):
        session = await self._open()
        session.out("AAAA\r\n")
        await asyncio.sleep(0.1)
        session.out("BBBB\r\n")
        await asyncio.sleep(0.1)
        frames = self._frames("term.output")
        self.assertEqual([f["data"] for f in frames], ["AAAA\r\n", "BBBB\r\n"])

    async def test_oversized_chunk_flushes_without_waiting(self):
        """满块立刻走：长输出不许为了合批而攒内存/攒延迟。

        判据做法：把 flush 定时器人为拉长到 30 s，这样「0.05 s 内就出现一帧」只
        可能来自 urgent 分支，不可能来自定时器——否则这个用例根本证明不了什么。
        """
        from edesk.api.terminal import OUTPUT_FLUSH_MAX_BYTES
        from edesk.api import terminal as terminal_mod

        original = terminal_mod.OUTPUT_FLUSH_INTERVAL_SECONDS
        terminal_mod.OUTPUT_FLUSH_INTERVAL_SECONDS = 30.0
        self.addCleanup(setattr, terminal_mod,
                        "OUTPUT_FLUSH_INTERVAL_SECONDS", original)
        session = await self._open()
        session.out("x" * (OUTPUT_FLUSH_MAX_BYTES + 1))
        await asyncio.sleep(0.05)              # 远小于 30 s，远大于 20 ms
        frames = self._frames("term.output")
        self.assertEqual(len(frames), 1, frames)
        self.assertEqual(len(frames[0]["data"]), OUTPUT_FLUSH_MAX_BYTES + 1)

    async def test_pending_output_flushes_before_term_exit(self):
        """关会话时缓冲区里剩下的必须先进 WS，再发 term.exit——否则前端在屏幕上
        凭空少一段，而 exit 已经把它标成「已结束」。"""
        session = await self._open()
        session.out("last words\r\n")
        await self.mgr.close_session(session.session_id, "sid-A")
        types = [p.get("type") for p, _ in self.outbox]
        self.assertIn("term.output", types)
        self.assertLess(types.index("term.output"), types.index("term.exit"))
        self.assertEqual(self._frames("term.output")[0]["data"], "last words\r\n")

    async def test_scrollback_line_count_matches_and_trims(self):
        """增量计数与旧的全量重算必须给同一个数，淘汰规则一字不动。"""
        cfg_limit = TerminalConfig().scrollback_limit
        session = await self._open()
        ms = next(iter(self.mgr.sessions.values()))
        for i in range(cfg_limit // 100 + 2):
            session.out(f"row\r\n" * 100 + f"tail-{i}")
            await self._drain()
            # 这是判据本身：增量值必须永远等于现场重算值
            self.assertEqual(ms.scrollback_lines,
                             sum(c.count("\n") for c in ms.scrollback))
        self.assertLessEqual(ms.scrollback_lines, cfg_limit)
        self.assertGreater(len(ms.scrollback), 0)          # 裁但不裁空
        self.assertIn("tail-", "".join(ms.scrollback))      # 最新的还在里面

    async def test_trim_keeps_at_least_one_chunk(self):
        """一个巨块也不能被裁没（旧口径 len(scrollback) <= 1 就停）。"""
        session = await self._open()
        ms = next(iter(self.mgr.sessions.values()))
        session.out("z" * 10)
        await self._drain()
        before = list(ms.scrollback)
        self.assertEqual(before, ["z" * 10])
        session.out("q" * 10)
        await self._drain()
        self.assertEqual(len(ms.scrollback), 2)
        self.assertEqual(ms.scrollback_lines, 0)

    def test_incremental_counter_replaced_the_rescan(self):
        """源码守卫：_trim_scrollback 里不许再出现「每个 chunk 重算总数」那句。"""
        import inspect

        from edesk.api.terminal import TerminalManager

        body = inspect.getsource(TerminalManager._trim_scrollback)
        self.assertNotIn("sum(", body)
        self.assertIn("scrollback_lines", body)


class TestTerminalEventFrames(_ManagerHarness):
    """表二 #2/#3/#4/#11/#17 的派发面：OSC 事件 → WS 帧 → 审计。"""

    async def asyncSetUp(self):
        self._build()

    async def _settle_events(self) -> None:
        from edesk.api.terminal import EVENT_FLUSH_INTERVAL_SECONDS

        await asyncio.sleep(EVENT_FLUSH_INTERVAL_SECONDS * 3)

    async def test_title_frame_only_on_change(self):
        """去重：注入脚本每个提示符都重发同一枚标题，不吞就是每秒一帧的洪水。"""
        session = await self._open()
        session.event("title", {"title": "vim notes.md", "osc": 0})
        session.event("title", {"title": "vim notes.md", "osc": 0})
        session.event("title", {"title": "htop", "osc": 2})
        await self._settle_events()
        frames = self._frames("term.title")
        self.assertEqual([f["title"] for f in frames], ["vim notes.md", "htop"])
        self.assertEqual(frames[0]["session_id"], session.session_id)
        self.assertEqual(self._sids("term.title"), ["sid-A", "sid-A"])

    async def test_cwd_frame_carries_source(self):
        session = await self._open()
        session.event("cwd", {"cwd": "/etc/edesk", "source": "osc7"})
        await self._settle_events()
        frames = self._frames("term.cwd")
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["cwd"], "/etc/edesk")
        self.assertEqual(frames[0]["source"], "osc7")

    async def test_segment_frames_reach_client(self):
        session = await self._open()
        for seg, code in (("A", None), ("B", None), ("C", None), ("D", 0)):
            session.event("segment", {"segment": seg, "exit_code": code})
        await self._settle_events()
        frames = self._frames("term.segment")
        self.assertEqual([f["segment"] for f in frames], ["A", "B", "C", "D"])
        self.assertEqual(frames[3]["exit_code"], 0)

    async def test_command_frame_and_audit_pair(self):
        """E 段（整条命令行）+ D 段（退出码）→ 一帧 term.command + 一条审计。"""
        session = await self._open()
        session.event("command", {"command": "systemctl restart nginx"})
        session.event("segment", {"segment": "C"})
        await asyncio.sleep(0.02)
        session.event("segment", {"segment": "D", "exit_code": 3})
        await self._settle_events()
        frames = self._frames("term.command")
        self.assertEqual(len(frames), 1, frames)
        self.assertEqual(frames[0]["command"], "systemctl restart nginx")
        self.assertEqual(frames[0]["exit_code"], 3)
        self.assertIn("duration_ms", frames[0])
        events = [e for e in self.audit.events if e["kind"] == "term.command"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["detail"]["command"], "systemctl restart nginx")
        self.assertEqual(events[0]["detail"]["exit_code"], 3)
        self.assertEqual(events[0]["resource"], session.session_id)
        self.assertEqual(events[0]["sid"], "sid-A")

    async def test_exit_without_command_line_audits_nothing(self):
        """没有 E 段就什么都不记：宁可留缺口，也不演「已经审计过了」。"""
        session = await self._open()
        session.event("segment", {"segment": "D", "exit_code": 1})
        await self._settle_events()
        self.assertEqual(self._frames("term.command"), [])
        self.assertEqual([e for e in self.audit.events if e["kind"] == "term.command"],
                         [])
        # D 段本身照样上屏（前端需要「命令结束了」这个信号）
        self.assertEqual([f["segment"] for f in self._frames("term.segment")], ["D"])

    async def test_command_text_is_truncated_for_wire_and_audit(self):
        from edesk.backends.terminal_osc import COMMAND_MAX_CHARS

        session = await self._open()
        session.event("command", {"command": "l" * (COMMAND_MAX_CHARS + 500)})
        session.event("segment", {"segment": "D", "exit_code": 0})
        await self._settle_events()
        frame = self._frames("term.command")[0]
        self.assertEqual(len(frame["command"]), COMMAND_MAX_CHARS)
        event = [e for e in self.audit.events if e["kind"] == "term.command"][0]
        self.assertEqual(len(event["detail"]["command"]), COMMAND_MAX_CHARS)

    async def test_no_event_callback_backend_still_works(self):
        """契约兼容：不带 set_event_callback 的后端（mock）不能因此报错。"""
        from edesk.api.terminal import TerminalManager

        audit = FakeAudit()
        outbox: list[tuple[dict, str | None]] = []

        class NoEvent(_ProbeSession):
            set_event_callback = None          # 属性意义上的「没有这个钩子」

        class NoEventBackend(_ProbeBackend):
            async def spawn(self, cols: int, rows: int):
                session = NoEvent(f"n{len(self.spawned) + 1}")
                self.spawned.append(session)
                return session

        async def publisher(payload, only_sid=None):
            outbox.append((payload, only_sid))

        backend = NoEventBackend()
        mgr = TerminalManager(backend=backend, config=TerminalConfig(),
                             audit=audit, publisher=publisher)
        session_id, info = await mgr.open(owner_sid="sid-A", principal="op")
        self.assertTrue(info.alive)
        await mgr.input(session_id, "sid-A", "echo hi\r")
        self.assertEqual(backend.spawned[0].writes, ["echo hi\r"])
        await mgr.close_session(session_id, "sid-A")
        self.assertIn("term.exit", [p.get("type") for p, _ in outbox])

    async def test_keystrokes_are_never_audited(self):
        """口令红线：input() 再多也只是 term.close 里的 input_writes 计数。"""
        session = await self._open()
        ms = self.mgr.sessions[session.session_id]
        for text in ("s", "e", "c", "r", "e", "t", "passw0rd"):
            await self.mgr.input(session.session_id, "sid-A", text)
        await self._settle_events()
        kinds = [e["kind"] for e in self.audit.events]
        self.assertNotIn("term.command", kinds)
        self.assertTrue(all("detail" not in e or "command" not in (e["detail"] or {})
                            for e in self.audit.events))
        self.assertEqual(ms.input_writes, 7)
        self.assertEqual(session.writes,
                         ["s", "e", "c", "r", "e", "t", "passw0rd"])


class TestSessionSurvivalAcrossConnections(_ManagerHarness):
    """表二 #16：宽限窗、attach 认领、配额优先、发现帧。"""

    async def asyncSetUp(self):
        self._build()

    async def test_orphan_survives_until_grace_expires(self):
        session = await self._open()
        session.out("history that matters\r\n")
        await asyncio.sleep(0.1)
        self.mgr.orphan_grace_seconds = 0.05
        await self.mgr.open(owner_sid="sid-A", principal="op")   # 新连接首开
        self.assertIn(session.session_id, self.mgr.sessions)     # 没被立刻关
        await asyncio.sleep(0.12)
        await self.mgr.sweep()
        self.assertNotIn(session.session_id, self.mgr.sessions)
        self.assertTrue(session.closed)

    async def test_dead_login_gets_no_grace_at_all(self):
        """安全边界：登录本身死了没有宽限可言，会话必须当场收（与 #139 同源）。"""
        session = await self._open()
        self.mgr.orphan_grace_seconds = 3600.0
        self.mgr.reap_orphans(lambda owner: False)
        await asyncio.sleep(0.05)
        self.assertEqual(self.mgr.sessions, {})
        self.assertTrue(session.closed)

    async def test_quota_pressure_evicts_orphans_immediately(self):
        """#139 的不变量：孤儿占位不能把配额堵住。宽限只是体验，配额是硬门。"""
        limit = TerminalConfig().max_sessions
        firsts = []
        for _ in range(limit):
            sid, _info = await self.mgr.open(owner_sid="sid-A", principal="op")
            firsts.append(sid)
        self.assertEqual(len(self.mgr.sessions), limit)
        # 全部成孤儿后再开：必须成功，且关掉一个孤儿
        for sid in firsts:
            self.mgr.sessions[sid].orphaned_at = time.time()
        new_id, info = await self.mgr.open(owner_sid="sid-A", principal="op")
        self.assertTrue(info.alive)
        self.assertEqual(len(self.mgr.sessions), limit)
        self.assertNotIn(firsts[0], self.mgr.sessions)

    async def test_term_sessions_frame_lists_sessions_for_reconnect(self):
        from edesk.api.terminal import handle_ws_frame

        app = self._ws_app()
        conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, conn, "term.open", {"tag": "tab-1"})
        session_id = conn.sent[-1]["session_id"]
        conn.sent.clear()
        await handle_ws_frame(app, conn, "term.sessions", {})
        frame = conn.sent[-1]
        self.assertEqual(frame["type"], "term.sessions", frame)
        self.assertEqual([s["session_id"] for s in frame["sessions"]], [session_id])
        self.assertIs(frame["sessions"][0]["orphaned"], False)
        # 别的登录看不见（隔离口径与 attach 一致）
        other = FakeConn(sid="sid-B", admin=True)
        await handle_ws_frame(app, other, "term.sessions", {})
        self.assertEqual(other.sent[-1]["sessions"], [])

    async def test_attached_frame_carries_title_and_cwd(self):
        from edesk.api.terminal import handle_ws_frame

        session = await self._open()
        session.event("title", {"title": "alsamixer", "osc": 0})
        session.event("cwd", {"cwd": "/var/log", "source": "133P"})
        from edesk.api.terminal import EVENT_FLUSH_INTERVAL_SECONDS

        await asyncio.sleep(EVENT_FLUSH_INTERVAL_SECONDS * 3)
        app = self._ws_app()
        conn = FakeConn(sid="sid-A", admin=True)
        await handle_ws_frame(app, conn, "term.attach",
                              {"session_id": session.session_id})
        frame = conn.sent[-1]
        self.assertEqual(frame["type"], "term.attached", frame)
        self.assertEqual(frame["title"], "alsamixer")
        self.assertEqual(frame["cwd"], "/var/log")

    async def test_input_keeps_the_grace_window_open(self):
        """宽限窗按「最后一次有人在用」计时，不是按 open 的绝对时刻。"""
        session = await self._open()
        ms = self.mgr.sessions[session.session_id]
        self.mgr.orphan_grace_seconds = 0.05
        await self.mgr.open(owner_sid="sid-A", principal="op")
        self.assertIsNotNone(ms.orphaned_at)
        for _ in range(4):
            await self.mgr.input(session.session_id, "sid-A", "ls")
            await asyncio.sleep(0.02)
            await self.mgr.sweep()
            self.assertIn(session.session_id, self.mgr.sessions)   # 一直在用就一直在
        await asyncio.sleep(0.08)
        await self.mgr.sweep()
        self.assertNotIn(session.session_id, self.mgr.sessions)

    def _ws_app(self):
        from aiohttp import web

        from edesk.api.middleware import STATE_KEY
        from edesk.session import SessionStatus

        app = web.Application()

        class FakeSessions:
            @staticmethod
            def validate(owner):
                return (owner, SessionStatus.VALID)

        class St:
            terminal = self.mgr
            sessions = FakeSessions()

        app[STATE_KEY] = St()
        return app


class TestTransportGate(unittest.TestCase):
    """表二 #8 的另一半：传输层闸必须比语义闸宽，否则拒绝变成断线。"""

    def test_transport_gate_exceeds_worst_case_input_frame(self):
        import inspect

        from edesk.api import ws as ws_module
        from edesk.api.terminal import MAX_INPUT_FRAME_BYTES
        from edesk.api.ws import MAX_WS_FRAME_BYTES

        self.assertGreater(MAX_WS_FRAME_BYTES, MAX_INPUT_FRAME_BYTES * 6)
        source = inspect.getsource(ws_module.handle_socket)
        self.assertIn("max_msg_size=MAX_WS_FRAME_BYTES", source.replace(" ", ""))

    def test_gate_coherence_holds_for_a_full_control_char_frame(self):
        """最坏情况实测：全控制字符的 256 KiB 载荷 JSON 转义后仍小于传输闸。"""
        import json

        from edesk.api.terminal import MAX_INPUT_FRAME_BYTES
        from edesk.api.ws import MAX_WS_FRAME_BYTES

        worst = "\x01" * MAX_INPUT_FRAME_BYTES
        wire = json.dumps({"type": "term.input", "session_id": "x", "data": worst})
        self.assertLessEqual(len(wire.encode("utf-8")), MAX_WS_FRAME_BYTES)


@unittest.skipUnless(os.name == "posix", "terminal_pty 依赖 fcntl，Windows 上导不进来本模块")
class TestPtyChildEnv(unittest.TestCase):
    """`_child_env` 的两条契约——纯字符串断言，不进那间要求有 shell 的 PTY 测试房。

    （放在 ``TestPtyTerminalBackend`` 里会被它的 ``asyncSetUp`` 一句「no shell found」
    整房跳过，Windows 侧就永远不跑，等于没闸。）
    """

    def test_child_path_is_local_bin_plus_system_dirs(self):
        """PTY 子进程的 PATH＝``~/.local/bin`` + 钉死的系统目录，不继承服务进程。

        PTY 后端明令「什么都不继承」，所以 PATH 由 ``_BASE_PATH`` 显式给出；
        应用是系统命令，装进标准 bin（或 ``~/.local/bin``）后裸命令即可解析。
        """
        from unittest import mock

        from edesk.backends import terminal_pty

        with mock.patch.object(terminal_pty, "_BASE_PATH", "/usr/bin:/bin"):
            path = terminal_pty._child_env("/bin/bash")["PATH"]
        local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin")
        self.assertTrue(path.startswith(local_bin + ":"), f"~/.local/bin 没排在最前：{path}")
        self.assertIn("/usr/bin", path)          # 系统那一份仍在，不是拿它换了个新口子
        self.assertIn("/bin", path)

    def test_child_env_still_pins_the_rest(self):
        """除 PATH 之外照旧「什么都不继承」：历史不许落盘，这条是承重墙。"""
        from edesk.backends.terminal_pty import _child_env

        env = _child_env("/bin/bash")
        self.assertEqual(env["HISTFILE"], "/dev/null")
        self.assertEqual(env["TERM"], "xterm-256color")
        self.assertNotIn("PROMPT_COMMAND", env)


class TestShellStartDir(unittest.TestCase):
    """2026-12-12 用户口径「每次新开终端都到用户 home（Windows ``C:\\Users\\<user>``，
    Linux 用对应用户主目录）」——三家后端（PTY / ConPTY / exec）都只走这一个函数，
    所以契约也只钉这一处。

    这条为什么值得单独闸：服务进程自己的 cwd 在开发机上是 ``D:\\edesk\\.dev-state``
    （scripts/dev_serve.py 为躲同名遮蔽特意起在状态目录里），一旦有人把
    ``shell_start_dir`` 改回「留空就继承 cwd」，用户看到的又是「终端一开就是内部
    状态目录」，而 lazygit 那类程序在那里直接报 Not in a git repository。
    """

    def test_empty_config_lands_in_home(self):
        from edesk.backends.terminal_exec import shell_start_dir

        self.assertEqual(shell_start_dir(""), os.path.expanduser("~"))

    def test_unusable_pin_falls_back_to_home(self):
        from edesk.backends.terminal_exec import shell_start_dir

        self.assertEqual(shell_start_dir("/definitely/not/a/real/dir/ld"),
                         os.path.expanduser("~"),
                         "配置写错不该把人关在门外：不存在的那一格必须回主目录")

    def test_dev_configs_no_longer_pin_a_project_dir(self):
        """两份 dev-state 配置里的工程钉子必须已经拔掉（否则 live 机器仍落工程目录）。"""
        import tomllib

        for name in ("wsl.toml", "ebh-8091.toml"):
            f = Path(__file__).resolve().parents[1] / ".dev-state" / name
            if not f.is_file():
                continue
            raw = tomllib.loads(f.read_text(encoding="utf-8"))
            self.assertFalse((raw.get("terminal") or {}).get("start_dir"),
                             f"{name} 又把终端钉到工程目录，违背 2026-12-12 口径")


@unittest.skipUnless(os.name == "posix", "PTY requires POSIX")
class TestPtyTerminalBackend(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from edesk.backends.terminal_pty import PtyTerminalBackend, probe_shell

        if not probe_shell(""):
            self.skipTest("no shell found")
        self.backend = PtyTerminalBackend(TerminalConfig())

    async def asyncTearDown(self):
        await self.backend.close()

    async def test_spawn_run_exit(self):
        session = await self.backend.spawn(80, 24)
        chunks: list[str] = []
        session.set_output_callback(chunks.append)
        await session.write("echo hello-pty-test\r")
        for _ in range(50):
            await asyncio.sleep(0.1)
            if "hello-pty-test" in "".join(chunks):
                break
        self.assertIn("hello-pty-test", "".join(chunks))
        await session.write("exit\r")
        for _ in range(50):
            await asyncio.sleep(0.1)
            info = await session.info()
            if not info.alive:
                break
        info = await session.info()
        self.assertFalse(info.alive)
        self.assertEqual(info.extra.get("exit_code"), 0)

    async def test_resize(self):
        session = await self.backend.spawn(80, 24)
        await session.resize(100, 30)
        info = await session.info()
        self.assertEqual((info.cols, info.rows), (100, 30))

    # -- 关窗杀族（批次「关窗结束后端 PTY」）------------------------------------
    # 三条判据对着用户的验收清单：关窗后 PID 消失、btop 无残留、别的窗口不受影响、
    # 重复关闭幂等。为什么不用 mock 后端验：mock 压根没有真进程，「杀干净」这件事
    # 只能在真 PTY 上讲。

    async def _type_and_getpid(self, session, command: str, marker: str,
                               timeout: float = 8.0) -> int:
        """在真会话里敲一行，等它自己报出 `$!` 的 pid。"""
        chunks: list[str] = []
        session.set_output_callback(chunks.append)
        await session.write(command)
        deadline = time.time() + timeout
        while time.time() < deadline:
            await asyncio.sleep(0.1)
            match = re.search(rf"{marker}=(\d+)", "".join(chunks))
            if match:
                return int(match.group(1))
        self.fail(f"{marker} never echoed back: {''.join(chunks)[-300:]!r}")

    @staticmethod
    def _alive(pid: int) -> bool:
        """pid 还在不在（且不是僵尸）。僵尸算死：它的组已经不再执行任何代码。"""
        try:
            with open(f"/proc/{pid}/stat") as fh:
                fields = fh.read().rsplit(")", 1)[1].split()
        except OSError:
            return False
        return fields[0] != "Z"

    @staticmethod
    def _reap(pid: int) -> None:
        """测试自己收尾：只按我们记下的那个 pid 打，不扫进程名。"""
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    async def test_close_kills_child_immune_to_sighup(self):
        """关窗要把**屏蔽了 SIGHUP 的后台作业**一起带走。

        这条是改前必红的判据：旧 :meth:`close` 只 `killpg(shell)` 发 SIGHUP，而
        ① 交互式 bash 开了 job control，后台作业自成一个组（实测 ``pgid==自己的 pid``），
        ``killpg(shell_pid)`` 结构上就够不着它；② ``trap '' HUP`` 让信号被屏蔽。
        旧口径下这具残骸会一直活到 sleep 自己醒（量过，见 tmp/probe_pty_kill.py）。
        """
        if not os.path.isdir("/proc"):
            self.skipTest("needs /proc to see the child")
        session = await self.backend.spawn(100, 24)
        pid = await self._type_and_getpid(
            session, "bash -c 'trap \"\" HUP; sleep 611' & echo LDKID=$!\r", "LDKID")
        self.addCleanup(self._reap, pid)
        self.assertTrue(self._alive(pid), "后台作业应该先起来了")
        await asyncio.wait_for(self.backend.close(), timeout=20)
        self.assertFalse(self._alive(pid), "关窗后后台作业还在＝整族没杀干净")

    async def test_close_leaves_other_session_alone(self):
        """只杀本会话：隔壁窗口（另一条 PTY）的作业一个都不许碰。

        判据落在**会话边界**上而不是进程名上，所以这条测的是「不过界」：
        A 关掉之后 B 的作业必须还活着，B 自己关掉之后才允许死。
        """
        if not os.path.isdir("/proc"):
            self.skipTest("needs /proc to see the child")
        session_a = await self.backend.spawn(100, 24)
        session_b = await self.backend.spawn(100, 24)
        pid_a = await self._type_and_getpid(session_a, "sleep 613 & echo LDA=$!\r", "LDA")
        pid_b = await self._type_and_getpid(session_b, "sleep 614 & echo LDB=$!\r", "LDB")
        self.addCleanup(self._reap, pid_a)
        self.addCleanup(self._reap, pid_b)
        await asyncio.wait_for(session_a.close(), timeout=20)
        await asyncio.sleep(0.3)
        self.assertFalse(self._alive(pid_a), "A 的作业没死")
        self.assertTrue(self._alive(pid_b), "关 A 把 B 的作业也带走了＝越界")
        await asyncio.wait_for(session_b.close(), timeout=20)
        self.assertFalse(self._alive(pid_b), "关掉 B 之后 B 的作业还在")

    async def test_close_is_idempotent(self):
        """重复关窗不许炸，也不许在第一次之后留下任何活口。"""
        if not os.path.isdir("/proc"):
            self.skipTest("needs /proc to see the child")
        session = await self.backend.spawn(100, 24)
        pid = await self._type_and_getpid(session, "sleep 615 & echo LDC=$!\r", "LDC")
        self.addCleanup(self._reap, pid)
        await session.close()
        await session.close()                      # 第二次：_closing 挡着，直接返回
        await self.backend.close()                 # 第三次：整族收场
        self.assertFalse(self._alive(pid))

    # -- 刷新恢复 × 真进程（批次「会话恢复」2026-12-11）--------------------------
    # 上面那批 lease 单测跑在 mock 后端上，钉的是状态机；这两条把 L1 管理器接到
    # **真 PTY** 上，钉的是用户验收清单里最容易蒙过去的两句：宽限窗只是记账
    # （窗内进程一个不许死），窗到期是真杀（连 SIGHUP 免疫的后台作业一起走）。
    # 取 pid 用 `_proc.pid` 是因为「刷新后 PID 不变」这句话的主语就是那枚 shell。

    async def _manager_with_real_shell(self, lease: str, page: str):
        from edesk.api.terminal import TerminalManager

        outbox: list[tuple[dict, str | None]] = []

        async def publisher(payload: dict, only_sid: str | None = None) -> None:
            outbox.append((payload, only_sid))

        mgr = TerminalManager(backend=self.backend, config=TerminalConfig(),
                              audit=FakeAudit(), publisher=publisher)
        sid, _info = await mgr.open(owner_sid="sid-P", principal="op",
                                    lease_id=lease, page_id=page)
        return mgr, mgr.sessions[sid], outbox

    async def test_bye_grace_survives_reload_then_kills_on_expiry(self):
        """道别→刷新→认领＝同一个 pid；无人认领到点＝整族真死。"""
        if not os.path.isdir("/proc"):
            self.skipTest("needs /proc to see the child")
        from edesk.api.terminal import ORPHAN_GRACE_SAYONARA_SECONDS

        mgr, ms, _out = await self._manager_with_real_shell("lease-1", "page-1")
        shell_pid = ms.session._proc.pid
        child = await self._type_and_getpid(
            ms.session, """bash -c 'trap "" HUP; sleep 617' & echo LDE=$!\r""", "LDE")
        self.addCleanup(self._reap, child)
        self.assertTrue(self._alive(shell_pid))

        # ① 页面道别（pagehide 发 term.bye）：只记账，一个进程都不许动。
        self.assertEqual(mgr.bye("sid-P", "page-1", lease_id="lease-1"), 1)
        self.assertIsNotNone(ms.orphaned_at)
        self.assertEqual(ms.grace_seconds, ORPHAN_GRACE_SAYONARA_SECONDS)
        await mgr.sweep()
        self.assertTrue(self._alive(shell_pid), "60 秒窗没到就把 shell 杀了＝刷新必掉会话")
        self.assertTrue(self._alive(child), "窗没到就把后台作业杀了")

        # ② 刷新后的新文档在同一条 lease 上把它认领回来。
        got = await mgr.attach(ms.session.session_id, "sid-P",
                              lease_id="lease-1", page_id="page-2")
        self.assertIs(got, ms)
        self.assertIsNone(ms.orphaned_at)
        self.assertIsNone(ms.grace_seconds)
        await mgr.sweep()
        self.assertEqual(ms.session._proc.pid, shell_pid, "认领后换了 pid＝挂回失败")
        self.assertTrue(self._alive(shell_pid))
        self.assertIn("lease-1", [d.get("lease") for d in mgr.list_sessions("sid-P")],
                      "list_sessions 没回带 lease：刷新后前端认不出哪几条是自己上一轮的")

        # ③ 标签真关了（道过别且无人再来）：过了那一档就必须死干净。
        mgr.bye("sid-P", "page-2", lease_id="lease-1")
        ms.orphaned_at -= ORPHAN_GRACE_SAYONARA_SECONDS + 1.0
        await mgr.sweep()
        for _ in range(100):
            await asyncio.sleep(0.1)
            if not self._alive(shell_pid):
                break
        self.assertFalse(self._alive(shell_pid), "到期后 shell 还在＝关标签杀不掉后端")
        await asyncio.sleep(0.5)
        self.assertFalse(self._alive(child), "到期后 SIGHUP 免疫的作业还在＝只杀了壳")
        self.assertNotIn(ms.session.session_id, mgr.sessions)

    async def test_network_grace_outlives_five_background_minutes(self):
        """断网档（480 秒）：后台挂着 5 分钟不许被收，且真重挂还拿得到。"""
        if not os.path.isdir("/proc"):
            self.skipTest("needs /proc to see the child")
        from edesk.api.terminal import ORPHAN_GRACE_NETWORK_SECONDS

        mgr, ms, _out = await self._manager_with_real_shell("lease-n", "page-n")
        shell_pid = ms.session._proc.pid
        # ws.py 在 socket 关闭时同步调这一颗（没发过 term.bye 才是这一档）。
        self.assertEqual(mgr.orphan_for_page("sid-P", "page-n"), 1)
        self.assertEqual(ms.grace_seconds, ORPHAN_GRACE_NETWORK_SECONDS)
        ms.orphaned_at -= 300.0            # 假装已在后台挂了 5 分钟
        await mgr.sweep()
        self.assertTrue(self._alive(shell_pid), "后台 5 分钟就把会话杀了")
        await mgr.attach(ms.session.session_id, "sid-P",
                        lease_id="lease-n", page_id="page-n2")
        await mgr.sweep()
        self.assertTrue(self._alive(shell_pid))
        self.assertEqual(ms.session._proc.pid, shell_pid)
        # 隔壁标签（同 sid、不同 page）不该被这一页的断开牵连。
        self.assertEqual(mgr.orphan_for_page("sid-P", "no-such-page"), 0)
        # 第二次断开才重新起表（attach 已把孤儿标记清掉，窗也随之作废）。
        self.assertEqual(mgr.orphan_for_page("sid-P", "page-n2"), 1)
        ms.orphaned_at -= ORPHAN_GRACE_NETWORK_SECONDS + 1.0
        await mgr.sweep()
        for _ in range(100):
            await asyncio.sleep(0.1)
            if not self._alive(shell_pid):
                break
        self.assertFalse(self._alive(shell_pid), "8 分钟窗走完却没杀")

    async def test_tool_command_is_typed_not_found(self):
        """真跑一遍：把假工具目录并进子进程 PATH，进 shell 敲它，得跑出结果而不是 not found。

        这条改前必红——红的那句正是用户屏上看到的 ``Command '...' not found``。
        """
        import tempfile
        from unittest import mock

        from edesk.backends import terminal_pty

        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "edeskprobe")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho TOOL-ON-PATH\n")
            os.chmod(fake, 0o755)
            with mock.patch.object(terminal_pty, "_BASE_PATH",
                                   d + ":/usr/bin:/bin"):
                backend = terminal_pty.PtyTerminalBackend(TerminalConfig())
                try:
                    session = await backend.spawn(80, 24)
                    chunks: list[str] = []
                    session.set_output_callback(chunks.append)
                    await session.write("edeskprobe\r")
                    for _ in range(50):
                        await asyncio.sleep(0.1)
                        if "TOOL-ON-PATH" in "".join(chunks):
                            break
                    out = "".join(chunks)
                finally:
                    await backend.close()
            self.assertIn("TOOL-ON-PATH", out)
            self.assertNotIn("not found", out)


if __name__ == "__main__":
    unittest.main()
