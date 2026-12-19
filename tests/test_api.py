"""L1 integration tests: the full aiohttp stack over mock backends.

Login -> CSRF -> reads -> authz -> 501-degradation -> WebSocket heartbeat
-> logout, driven through a real TestClient against create_app so the
middleware order and the aiohttp wiring are covered, not just handlers.
No nmcli, systemd or PAM anywhere near this file (red line: routes stay
backend-agnostic; ops answers come from a fake runner).

2026-12-05 免登录（用户口径「不要登录，开机即用」）：``/api/v1/*`` 与 ``/ws``
不再对没有会话的请求回 401，中间件就地铸一条 principal=local 的管理员会话。
``/login`` 与 ``/logout`` 两条路由连同它们在这一册里的用例一起保留——登录面
还在，只是桌面壳不再需要走它。下面这几条钉的是换掉之后的不变量：铸得出、
cookie 写得回、同一条会话能复用、CSRF 与 Origin 两关一秒没松。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from aiohttp import WSMsgType, web
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover -- bare source tree without the extra
    HAS_AIOHTTP = False

from edesk.api import create_app
from edesk.api.ws import WS_KEY, _renew_due
from edesk.audit import AuditLog, NullSink
from edesk.auth import LoginGuard, MockAuthBackend
from edesk.backends.metrics_mock import MockMetricsBackend
from edesk.backends.net_mock import MockNetBackend
from edesk.backends.ops_linux import OpsLinuxBackend
from edesk.config import default_config
from edesk.session import SessionManager


class FakeOpsRunner:
    """Runner + tool_exists pair: systemctl et al. 'exist' and reply JSON."""

    UNITS = json.dumps([
        {"unit": "ssh.service", "load": "loaded", "active": "active",
         "sub": "running", "description": "OpenBSD Secure Shell server"},
    ]).encode()

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def runner(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        if "list-units" in joined:
            return 0, self.UNITS.decode(), ""
        if "show" in joined and "systemctl" in joined:
            return 0, '[{"Id":"ssh.service","ActiveState":"active"}]', ""
        return 0, "", ""

    def exists(self, tool: str) -> bool:
        return True

    @staticmethod
    def exists_fn(tool: str) -> bool:
        return True


def make_ops(runner, tool_exists_fn) -> OpsLinuxBackend:
    """测试专用装配：钉死 _in_wsl=False。

    套件本身就跑在 WSL 里，不钉死这个开关，电源用例会拐进 _power_wsl
    真发 ``wsl.exe --shutdown``，把整台 VM 连套件一起关掉（#142 事故）。
    """
    ops = OpsLinuxBackend(runner=runner, tool_exists_fn=tool_exists_fn)
    ops._in_wsl = lambda: False
    return ops


@unittest.skipUnless(HAS_AIOHTTP, "pip install aiohttp (server extra) first")
class ApiStackTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.audit = AuditLog(NullSink()).start()
        self.addCleanup(self.audit.stop)
        self.sessions = SessionManager.open(
            run_dir=Path(self.tmp.name) / "run",
            db_path=Path(self.tmp.name) / "sessions.sqlite",
        )
        self.addCleanup(self.sessions.close)
        self.guard = LoginGuard(Path(self.tmp.name) / "login.sqlite")
        self.addCleanup(self.guard.close)
        self.auth = MockAuthBackend({"operator": "pw-edesk", "viewer": "pw-viewer"},
                                    admins=("operator",))
        self.ops_runner = FakeOpsRunner()
        self.ops = make_ops(self.ops_runner.runner, FakeOpsRunner.exists_fn)
        self.metrics = MockMetricsBackend(seed=7)
        self.net = MockNetBackend()
        self.config = default_config()

    # -- harness ----------------------------------------------------------

    def _app(self, **over):
        kwargs = dict(audit=self.audit, sessions=self.sessions, auth=self.auth,
                      guard=self.guard, metrics=self.metrics, net=self.net,
                      ops=self.ops, wifi=None)
        kwargs.update(over)
        return create_app(self.config, **kwargs)

    def _call(self, coro):
        return asyncio.run(coro)

    async def _login(self, client, username="operator", password="pw-edesk"):
        resp = await client.post("/api/v1/login",
                                 json={"username": username, "password": password})
        self.assertEqual(resp.status, 200, await resp.text())
        body = await resp.json()
        return body["csrf"]

    # -- anonymous surface -------------------------------------------------

    def test_healthz_and_public_info(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                r = await client.get("/api/v1/healthz")
                self.assertEqual(r.status, 200)
                body = await r.json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["service"], "edesk")

                r = await client.get("/api/v1/system/info")
                self.assertEqual(r.status, 200)
                self.assertIn("system", await r.json())

                r = await client.get("/api/v1/wifi/status")
                self.assertEqual(r.status, 200)
                status = await r.json()
                self.assertTrue(status["link"]["connected"])
                self.assertEqual(status["guard"]["phase"], "disabled")
        self._call(go())

    def test_static_serves_index_with_csp(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                # v1 retired: "/" redirects to the desk document (TestClient
                # follows the hop, so the final answer is still 200 HTML).
                r = await client.get("/")
                self.assertEqual(r.status, 200)
                self.assertEqual(str(r.url).rstrip("/").split("/")[-1], "index.html")
                self.assertIn("text/html", r.headers["Content-Type"])
                csp = r.headers["Content-Security-Policy"]
                self.assertIn("script-src 'self'", csp)
                self.assertNotIn("unsafe-inline", csp)
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

                # directory index: /desk/ opens /desk/index.html with the same
                # document CSP (launcher opens this URL, 2026-09-25)
                r2 = await client.get("/desk/")
                self.assertEqual(r2.status, 200)
                self.assertIn("text/html", r2.headers["Content-Type"])

                # legacy bookmark: /v2/ 301s to /desk/ (renamed 2026-10-03)
                r3 = await client.get("/v2/", allow_redirects=False)
                self.assertEqual(r3.status, 301)
                self.assertEqual(r3.headers["Location"], "/desk/")

                # the v2 document ships no importmap (plain relative ES
                # modules), so its CSP must stay at the clean baseline
                body = await r.text()
                self.assertNotIn('type="importmap"', body)
                self.assertIn("main.js", body)

                r = await client.get("/..%2f..%2fwindows/win.ini")
                self.assertIn(r.status, (400, 404))
        self._call(go())

    def test_static_importmap_hash_still_applies(self) -> None:
        # custom builds may still embed a map: _csp_for_document must hash
        # the exact body bytes into script-src (v1-era contract kept).
        import base64 as _b64
        import hashlib as _hl

        from edesk.api.static import _csp_for_document

        body = '\n{"imports":{}}\n'
        html = f'<script type="importmap">{body}</script>'
        csp = _csp_for_document(html)
        digest = _b64.b64encode(_hl.sha256(body.encode("utf-8")).digest()).decode("ascii")
        self.assertIn(f"'sha256-{digest}'", csp)
        self.assertNotIn("unsafe-inline", csp)

    # -- auth flow ----------------------------------------------------------

    def test_anonymous_read_mints_lan_session(self) -> None:
        """2026-12-05 免登录（用户口径「不要登录，开机即用」，并明确接受「同网段任何
        设备打开本页都能驱动这台机器」这一后果）：没有 cookie 的读不再回 401，中间件
        就地铸一条 principal=local 的管理员会话（api/middleware.py::_implicit_session）。

        这一条钉的是新不变量的两面：铸得出（读得到 200）也必须写回 cookie——不写回
        的话每个请求都新铸一条会话，sessions.sqlite 会被越写越大。
        """
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                r = await client.get("/api/v1/metrics")
                self.assertEqual(r.status, 200)
                self.assertIn("metrics", await r.json())
                cookies = r.headers.getall("Set-Cookie", [])
                self.assertTrue(any("edesk-sid=" in c for c in cookies),
                                f"免登录铸的会话没写回 cookie：{cookies}")
                me = await (await client.get("/api/v1/me")).json()
                self.assertEqual(me["username"], "local")
                self.assertTrue(me["admin"])
                # 令牌随会话一起铸出来，但绝不进响应体（红线：只走 /session/renew）
                self.assertNotIn("csrf", json.dumps(me))
                # 第二条请求带上铸回来的 cookie：复用同一条会话，不再重铸
                again = await client.get("/api/v1/metrics")
                self.assertEqual(again.status, 200)
                self.assertEqual(again.headers.getall("Set-Cookie", []), [])
        self._call(go())

    def test_login_bad_password_then_lockout(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                for _ in range(4):
                    r = await client.post("/api/v1/login",
                                          json={"username": "operator",
                                                "password": "wrong"})
                    self.assertEqual(r.status, 401)
                r = await client.post("/api/v1/login",
                                      json={"username": "operator",
                                            "password": "wrong"})
                self.assertEqual(r.status, 429)
                body = await r.json()
                self.assertGreater(body["retry_after_seconds"], 0)
                r = await client.post("/api/v1/login",
                                      json={"username": "viewer",
                                            "password": "pw-viewer"})
                self.assertEqual(r.status, 200)  # other principals unaffected
        self._call(go())

    def test_login_csrf_session_lifecycle(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)

                r = await client.get("/api/v1/me")
                me = await r.json()
                self.assertEqual(me["username"], "operator")
                self.assertTrue(me["admin"])
                self.assertNotIn("csrf", json.dumps(me))

                r = await client.get("/api/v1/metrics")
                self.assertEqual(r.status, 200)
                metrics = await r.json()
                self.assertIn("metrics", metrics)

                # write without CSRF header -> 403
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"})
                self.assertEqual(r.status, 403)

                # with CSRF -> ops backend answers through the fake runner
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 200, await r.text())
                sudoed = [c for c in self.ops_runner.calls
                          if c[:2] == ["sudo", "-n"]]
                self.assertTrue(sudoed)
                self.assertIn("--", sudoed[-1])

                # non-whitelisted unit verb -> ValueError -> 400
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "mask"},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 400)

                # logout 注销的是「刚才那条已登录会话」；免登录时代它不再把人挡在门外，
                # 而是就地铸一条全新的 local 会话——旧的 operator 身份与旧令牌一起作废。
                r = await client.post("/api/v1/logout",
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 200)
                r = await client.get("/api/v1/metrics")
                self.assertEqual(r.status, 200)
                me = await (await client.get("/api/v1/me")).json()
                self.assertEqual(me["username"], "local")
                # 旧 CSRF 属于已注销那条会话，拿它写不进去（新令牌客户端并不知道）
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_admin_gate_for_writes(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client, "viewer", "pw-viewer")
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_origin_mismatch_rejected(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": csrf,
                                               "Origin": "https://evil.example"})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_session_renew_restores_writes_after_reload(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)

                # A reload drops the in-memory token but keeps the cookie: the
                # write is refused until the session is renewed.
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"})
                self.assertEqual(r.status, 403)

                r = await client.post("/api/v1/session/renew", json={})
                self.assertEqual(r.status, 200, await r.text())
                body = await r.json()
                fresh = body["csrf"]
                self.assertTrue(fresh)
                self.assertNotEqual(fresh, csrf)

                # The fresh token writes...
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": fresh})
                self.assertEqual(r.status, 200, await r.text())

                # ...and the pre-reload token is dead: renew rotates, it does
                # not mint a second parallel secret.
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_session_renew_anonymous_and_origin_guarded(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                # 免登录（2026-12-05）：匿名 renew 不再回 401，而是铸一条会话并回一张
                # 新令牌——这正是刷新后恢复写能力的那条道，语义没变，只是门槛降了。
                r = await client.post("/api/v1/session/renew", json={})
                self.assertEqual(r.status, 200, await r.text())
                fresh = (await r.json())["csrf"]
                self.assertTrue(fresh)
                r = await client.post("/api/v1/units/ssh.service/action",
                                      json={"action": "restart"},
                                      headers={"X-Edesk-CSRF": fresh})
                self.assertEqual(r.status, 200, await r.text())

                # Cross-site Origin -> refused like any write（这一关一秒没松：
                # 免登录去掉的是「你是谁」，不是「这一下是不是你自己点的」）。
                r = await client.post("/api/v1/session/renew", json={},
                                      headers={"Origin": "https://evil.example"})
                self.assertEqual(r.status, 403)
        self._call(go())

    # -- degradation ---------------------------------------------------------

    def test_missing_tool_degrades_to_501(self) -> None:
        ops = make_ops(FakeOpsRunner().runner, lambda name: False)
        async def go() -> None:
            async with TestClient(TestServer(self._app(ops=ops))) as client:
                csrf = await self._login(client)
                r = await client.get("/api/v1/units")
                self.assertEqual(r.status, 501)
                body = await r.json()
                self.assertFalse(body["ok"])
                self.assertIn("unavailable", body["error"])
        self._call(go())

    def test_wifi_writes_501_without_networkmanager(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                # 免登录（2026-12-05）之后，写门仍然在能力探测之前关上，只是那一道
                # 从「没有会话 401」换成「没有 CSRF 头 403」——工具缺失轮不到回答。
                r = await client.post("/api/v1/wifi/disconnect", json={})
                self.assertEqual(r.status, 403)

                csrf = await self._login(client)
                r = await client.post("/api/v1/wifi/hotspot",
                                      json={"action": "on"},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 501)
                r = await client.post("/api/v1/wifi/disconnect",
                                      json={},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 501)
        self._call(go())

    def test_net_status_endpoint(self) -> None:
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                r = await client.get("/api/v1/net/status?ping=0")
                self.assertEqual(r.status, 200)
                body = await r.json()
                self.assertTrue(body["ok"])
                status = body["status"]
                self.assertFalse(status["connected"])
                self.assertEqual(status["iface"], "")
                self.assertIn("ping_available", status)
                r2 = await client.get("/api/v1/net/status")
                self.assertEqual(r2.status, 200)
                self.assertTrue((await r2.json())["ok"])
        self._call(go())

    def test_net_status_501_without_ip(self) -> None:
        ops = make_ops(FakeOpsRunner().runner, lambda name: False)

        async def go() -> None:
            async with TestClient(TestServer(self._app(ops=ops))) as client:
                r = await client.get("/api/v1/net/status")
                self.assertEqual(r.status, 501)
                body = await r.json()
                self.assertFalse(body["ok"])
                self.assertIn("unavailable", body["error"])
        self._call(go())

    # -- power ------------------------------------------------------------------

    def test_power_is_open_but_origin_guarded(self) -> None:
        # Option B (DE greeter): power needs no session and no password, so the
        # login screen can shut down like a native desktop. The only gate left
        # is the drive-by CSRF defence -- a cross-site Origin is refused, and
        # unknown verbs still 400.
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                r = await client.post("/api/v1/system/power", json={"action": "reboot"})
                self.assertEqual(r.status, 200)
                r = await client.post("/api/v1/system/power",
                                      json={"action": "shutdown"},
                                      headers={"Origin": "http://evil.example"})
                self.assertEqual(r.status, 403)
                r = await client.post("/api/v1/system/power",
                                      json={"action": "launch-missiles"})
                self.assertEqual(r.status, 400)
        self._call(go())

    def test_power_501_without_systemd(self) -> None:
        # Windows dev box guard: the route must refuse *before* scheduling the
        # drain -- a 200 there would fake "shutting down" forever.
        ops = make_ops(FakeOpsRunner().runner, lambda name: name != "systemctl")
        async def go() -> None:
            async with TestClient(TestServer(self._app(ops=ops))) as client:
                r = await client.post("/api/v1/system/power", json={"action": "reboot"})
                self.assertEqual(r.status, 501)
                body = await r.json()
                self.assertIn("systemctl", body["error"])
        self._call(go())

    # -- WebSocket -----------------------------------------------------------

    def test_ws_mints_session_without_cookie(self) -> None:
        """免登录（2026-12-05）：/ws 与 /api/v1/* 走同一条 security_middleware，
        没有 cookie 的握手不再被 401 挡掉，而是就地铸一条 local 会话——hello 帧
        里报的就是它。登录过的人（下面那条 lifecycle 用例）不受影响。"""
        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                async with client.ws_connect("/ws") as ws:
                    hello = await ws.receive_json()
                    self.assertEqual(hello["type"], "hello")
                    self.assertEqual(hello["principal"], "local")
                    self.assertTrue(hello["admin"])
        self._call(go())

    def test_ws_hello_beat_lifecycle(self) -> None:
        # 缩短存活阈值（beat 1s / missed 2s / grace 4s，recycle 仍是 45s），
        # 让测试里 sweeper 每 1s 一跳，几跳之内走满 blur→grace→frozen 全程。
        self.config.server.ws_heartbeat_seconds = 1.0
        self.config.server.heartbeat_missed_seconds = 2.0
        self.config.server.heartbeat_lost_seconds = 4.0

        async def go() -> None:
            app = self._app()
            seen: list[dict] = []
            async with TestClient(TestServer(app)) as client:
                await self._login(client)
                async with client.ws_connect("/ws") as ws:
                    hello = await ws.receive_json()
                    self.assertEqual(hello["type"], "hello")
                    self.assertEqual(hello["principal"], "operator")
                    self.assertTrue(hello["admin"])
                    self.assertEqual(hello["heartbeat_seconds"], 1.0)

                    async def collect_until(pred, why: str) -> dict:
                        """排空文本帧（metrics 秒推会穿插）直到目标帧。

                        收到 CLOSE/CLOSED/ERROR 即服务器先关了 socket——正是
                        「冻结期间从未发过 close」要否证的行为，直接判负。"""
                        for _ in range(80):
                            msg = await ws.receive(timeout=5)
                            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING,
                                            WSMsgType.CLOSED, WSMsgType.ERROR):
                                self.fail(f"socket closed by server waiting for {why}")
                            if msg.type is not WSMsgType.TEXT:
                                continue  # 服务端 ws_ping 控制帧不参与断言
                            frame = json.loads(msg.data)
                            seen.append(frame)
                            if pred(frame):
                                return frame
                        self.fail(f"no frame matched {why}")

                    first = await collect_until(lambda f: f["type"] == "metrics",
                                                "priming metrics")
                    self.assertEqual(first["type"], "metrics")

                    # 握手即 CONNECT：第一帧 state{active, alive}，过渡期同帧序
                    # 双发旧 status（state 填 hint 值），老前端徽标不断档。
                    await collect_until(lambda f: f.get("type") == "state"
                                        and f.get("state") == "active"
                                        and f.get("hint") == "alive",
                                        "initial state(active)")
                    await collect_until(lambda f: f.get("type") == "status"
                                        and f.get("state") == "alive",
                                        "compat status(alive)")

                    await ws.send_json({"type": "beat", "seq": 1})

                    # 过渡兼容：旧 visibility 帧映射为 attention —— 收起=HIDE 进
                    # throttled，亮回=SHOW 回 active，均由 controller 裁决。
                    await ws.send_json({"type": "visibility", "visible": False})
                    await collect_until(lambda f: f.get("type") == "state"
                                        and f.get("state") == "throttled",
                                        "state(throttled)")
                    await ws.send_json({"type": "visibility", "visible": True})
                    await collect_until(lambda f: f.get("type") == "state"
                                        and f.get("state") == "active",
                                        "state(active) again")

                    # blur→grace→frozen：失焦后 JS 停摆（测试里即不再喂任何信号），
                    # sweeper 逐跳推进 hint alive→missed，静默过 grace 落 frozen。
                    await ws.send_json({"type": "attention",
                                        "visible": True, "focused": False})
                    await collect_until(lambda f: f.get("type") == "state"
                                        and f.get("hint") == "missed",
                                        "state hint(missed)")
                    await collect_until(lambda f: f.get("type") == "state"
                                        and f.get("state") == "frozen"
                                        and f.get("hint") == "background",
                                        "state(frozen)")
                    await collect_until(lambda f: f.get("type") == "status"
                                        and f.get("state") == "background",
                                        "compat status(background)")
                    self.assertFalse(any(f.get("type") == "goodbye" for f in seen))
                    self.assertEqual(len(app[WS_KEY]), 1)  # 冻结全程 socket 未被关
                # socket 关闭（用户收起页面）只拆连接、不撤销 session：
                # 45s 回收上限由 validate() 把关，此刻同一 cookie 仍能过鉴权。
                for _ in range(40):  # server-side cleanup is async
                    await asyncio.sleep(0.05)
                    if not app[WS_KEY]:
                        break
                self.assertEqual(len(app[WS_KEY]), 0)
                r = await client.get("/api/v1/me")
                self.assertEqual(r.status, 200)
        self._call(go())

    def test_desk_tools_names_this_platform_can_run(self) -> None:
        """``/api/v1/desk/tools``：本机 PATH 上真敲得出来的那几个系统命令。

        应用不随包分发，所以判据只有一条：名单恰好等于登记表里 ``shutil.which``
        命中的那一批，顺序也照登记表。前端拿这份名单决定点开应用还是弹安装提示；
        两边各数一套就是漂移的本体。
        """
        import shutil

        from edesk.api.routes.tools import DESKTOP_COMMANDS

        async def go() -> None:
            async with TestClient(TestServer(self._app())) as client:
                # 免登录（2026-12-05）：这条读口匿名也答——门槛由「先登录」换成
                # 「在同一张局域网里打开本页」，这是用户明示接受后的口径。
                r = await client.get("/api/v1/desk/tools")
                self.assertEqual(r.status, 200, await r.text())
                await self._login(client)          # 读口：cookie 过鉴权即可，无 CSRF 面
                r = await client.get("/api/v1/desk/tools")
                self.assertEqual(r.status, 200, await r.text())
                body = await r.json()
                self.assertTrue(body["ok"])
                names = body["tools"]
                self.assertEqual(names, [n for n in DESKTOP_COMMANDS if shutil.which(n)],
                                 "名单必须与登记表∩本机 PATH 逐字同序")
                self.assertTrue(all(isinstance(n, str) and "/" not in n and "\\" not in n
                                    for n in names),
                                "名单给的是命令名，不是路径（前端只拿它比登记行）")
        self._call(go())


class ConnectionRenewTest(unittest.TestCase):
    """Connection-as-liveness: the sweeper renews the session while the socket
    stays open, independent of any client beat.

    A blurred WebKitGTK kiosk freezes its whole web process, so the beat stops
    even though the kernel keeps the WebSocket alive. The open socket -- not a
    heartbeat -- is the proof of presence, so renewal carries no time cap: it
    only stops when the socket actually closes (a real disconnect), which lets
    the 90 s session recycle run its course.
    """

    def test_closed_socket_never_renews(self) -> None:
        self.assertFalse(
            _renew_due(socket_open=False, since_last_renew=999, renew_every=20)
        )

    def test_open_socket_renews_on_cadence(self) -> None:
        self.assertTrue(
            _renew_due(socket_open=True, since_last_renew=20, renew_every=20)
        )

    def test_not_due_before_cadence_elapses(self) -> None:
        self.assertFalse(
            _renew_due(socket_open=True, since_last_renew=5, renew_every=20)
        )

    def test_first_renew_is_immediate(self) -> None:
        # last_renew starts at 0.0 against a large monotonic clock, so the first
        # sweep after (re)connect renews without waiting a full cadence.
        self.assertTrue(
            _renew_due(socket_open=True, since_last_renew=10_000, renew_every=20)
        )

    def test_no_time_cap_while_connected(self) -> None:
        # Contrast with the old hidden-grace: a very long suspension still renews
        # as long as the socket is open; only the socket closing stops it.
        self.assertTrue(
            _renew_due(socket_open=True, since_last_renew=7200, renew_every=20)
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
