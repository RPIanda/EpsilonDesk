"""蓝牙链路单测 + L1 集成：rfkill 解析、注入 runner 的真切、路由诚实口径。

红线对照：
- 没有硬件 = present:false（200，缺席是真实状态，绝不假检测）；
- rfkill 拒绝（无权限）= 502 如实透传，绝不演成功；
- 匿名公开读名单保持恰好两个 → /bluetooth/status 必须 401；
- toggle 走 require_admin + CSRF。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from aiohttp import web  # noqa: F401
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover
    HAS_AIOHTTP = False

from edesk.api import create_app
from edesk.audit import AuditLog, NullSink
from edesk.auth import LoginGuard, MockAuthBackend
from edesk.backends.metrics_mock import MockMetricsBackend
from edesk.backends.net_mock import MockNetBackend
from edesk.backends.ops_linux import OpsLinuxBackend
from edesk.bluetooth import (
    BluetoothError,
    NoBluetooth,
    PowerShellBluetooth,
    RfkillBluetooth,
    build_bluetooth_service,
    parse_rfkill_list,
)
from edesk.config import default_config
from edesk.session import SessionManager


RFKILL_ON = "0: hci0: Bluetooth\n\tSoft blocked: no\n\tHard blocked: no\n"
RFKILL_SOFT = "0: hci0: Bluetooth\n\tSoft blocked: yes\n\tHard blocked: no\n"
RFKILL_HARD = "0: hci0: Bluetooth\n\tSoft blocked: no\n\tHard blocked: yes\n"


class ParseRfkillTest(unittest.TestCase):
    def test_parses_first_device_block(self) -> None:
        entries = parse_rfkill_list(RFKILL_ON)
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual(e["id"], "0")
        self.assertEqual(e["name"], "hci0: Bluetooth")
        self.assertFalse(e["soft_blocked"])
        self.assertFalse(e["hard_blocked"])

    def test_multiple_devices(self) -> None:
        text = (RFKILL_ON +
                "1: phy0: Wireless LAN\n\tSoft blocked: no\n\tHard blocked: no\n")
        entries = parse_rfkill_list(text)
        self.assertEqual(len(entries), 2)
        self.assertIn("Bluetooth", entries[0]["name"])

    def test_empty_output(self) -> None:
        self.assertEqual(parse_rfkill_list(""), [])
        # 只有标题行没有旗标行：条目保留、blocked 字段缺席（status 端按未屏蔽处理）
        entries = parse_rfkill_list("0: hci0: Bluetooth\n")
        self.assertEqual(len(entries), 1)
        self.assertNotIn("soft_blocked", entries[0])


class RfkillServiceTest(unittest.TestCase):
    """runner 注入：不碰真机，验三种诚实结局。"""

    def _call(self, coro):
        return asyncio.run(coro)

    def _svc(self, replies):
        """replies: argv 拼接关键词 -> (rc, out, err)；命中不到就 FileNotFoundError。"""
        calls: list[list[str]] = []

        def runner(argv):
            calls.append(list(argv))
            joined = " ".join(argv)
            for key, reply in replies.items():
                if key in joined:
                    if reply is None:
                        raise FileNotFoundError(2, "rfkill not found")
                    return reply
            raise FileNotFoundError(2, "rfkill not found")

        return RfkillBluetooth(runner=runner), calls

    def test_status_present_and_powered(self) -> None:
        svc, calls = self._svc({"list": (0, RFKILL_ON, "")})
        st = self._call(svc.status())
        self.assertTrue(st["present"])
        self.assertTrue(st["powered"])
        self.assertEqual(st["source"], "rfkill")
        self.assertEqual(calls[0], ["rfkill", "list", "bluetooth"])

    def test_status_soft_blocked_is_powered_off(self) -> None:
        svc, _ = self._svc({"list": (0, RFKILL_SOFT, "")})
        st = self._call(svc.status())
        self.assertTrue(st["present"])
        self.assertFalse(st["powered"])
        self.assertTrue(st["soft_blocked"])

    def test_status_hard_blocked(self) -> None:
        svc, _ = self._svc({"list": (0, RFKILL_HARD, "")})
        st = self._call(svc.status())
        self.assertFalse(st["powered"])
        self.assertTrue(st["hard_blocked"])

    def test_status_no_devices(self) -> None:
        svc, _ = self._svc({"list": (0, "", "")})
        st = self._call(svc.status())
        self.assertFalse(st["present"])
        self.assertEqual(st["source"], "rfkill")

    def test_status_missing_tool_is_honest_absence(self) -> None:
        svc, _ = self._svc({})           # 什么都找不到
        st = self._call(svc.status())
        self.assertFalse(st["present"])
        self.assertEqual(st["source"], "none")

    def test_status_rfkill_fails_surfaces_502(self) -> None:
        svc, _ = self._svc({"list": (1, "", "Failed to open /dev/rfkill")})
        with self.assertRaises(BluetoothError) as ctx:
            self._call(svc.status())
        self.assertEqual(ctx.exception.status, 502)

    def test_toggle_runs_unblock_then_refresh(self) -> None:
        svc, calls = self._svc({"unblock": (0, "", ""), "list": (0, RFKILL_ON, "")})
        st = self._call(svc.set_powered(True))
        self.assertTrue(st["powered"])
        self.assertEqual(calls[0], ["rfkill", "unblock", "bluetooth"])
        self.assertEqual(calls[-1], ["rfkill", "list", "bluetooth"])

    def test_toggle_block(self) -> None:
        svc, calls = self._svc({"block": (0, "", ""), "list": (0, RFKILL_SOFT, "")})
        st = self._call(svc.set_powered(False))
        self.assertFalse(st["powered"])
        self.assertEqual(calls[0], ["rfkill", "block", "bluetooth"])

    def test_toggle_permission_denied_is_502_with_real_message(self) -> None:
        svc, _ = self._svc({"block": (1, "", "Permission denied\nnoise")})
        with self.assertRaises(BluetoothError) as ctx:
            self._call(svc.set_powered(False))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("Permission denied", str(ctx.exception))

    def test_no_bluetooth_answers_absence(self) -> None:
        svc = NoBluetooth()
        st = self._call(svc.status())
        self.assertFalse(st["present"])
        with self.assertRaises(BluetoothError) as ctx:
            self._call(svc.set_powered(True))
        self.assertEqual(ctx.exception.status, 501)

    def test_build_service_off_linux(self) -> None:
        import shutil

        if sys.platform.startswith("linux"):
            self.skipTest("linux 机上有 rfkill 与否不定，跳过装配断言")
        if sys.platform == "win32" and shutil.which("powershell.exe"):
            self.assertIsInstance(build_bluetooth_service(), PowerShellBluetooth)
        else:
            self.assertIsInstance(build_bluetooth_service(), NoBluetooth)


class BuildServiceWslTest(unittest.TestCase):
    """WSL 装配分支：WSL2 内核不暴露蓝牙控制器，rfkill 恒空 → 假「无硬件」；
    主机 Windows 侧适配器经 interop 的 powershell.exe 才是真状态（诚实口径）。
    全部 mock 环境三要素（platform / _in_wsl / which），不吃真机。"""

    def _build(self, platform, in_wsl, tools):
        from unittest import mock

        from edesk import bluetooth as bt_mod

        with mock.patch.object(sys, "platform", platform), \
                mock.patch.object(bt_mod, "_in_wsl", return_value=in_wsl), \
                mock.patch("shutil.which", side_effect=lambda t: t if t in tools else None):
            return bt_mod.build_bluetooth_service()

    def test_wsl_prefers_powershell_over_rfkill(self) -> None:
        svc = self._build("linux", True, {"rfkill", "powershell.exe"})
        self.assertIsInstance(svc, PowerShellBluetooth)

    def test_wsl_without_powershell_falls_back_to_rfkill(self) -> None:
        # interop 被关的 WSL：退回本机 rfkill 口径（有无硬件都如实答）
        svc = self._build("linux", True, {"rfkill"})
        self.assertIsInstance(svc, RfkillBluetooth)

    def test_plain_linux_keeps_rfkill(self) -> None:
        # 真板子（Pi 等）行为不许变：非 WSL 一律 rfkill 优先
        svc = self._build("linux", False, {"rfkill", "powershell.exe"})
        self.assertIsInstance(svc, RfkillBluetooth)

    def test_wsl_without_either_is_honest_none(self) -> None:
        svc = self._build("linux", True, set())
        self.assertIsInstance(svc, NoBluetooth)

    def test_windows_still_powershell(self) -> None:
        svc = self._build("win32", False, {"powershell.exe"})
        self.assertIsInstance(svc, PowerShellBluetooth)


class PowerShellBluetoothTest(unittest.TestCase):
    """Windows 探测：注入 runner，验 ON/OFF/NONE 三态与如实拒绝。"""

    def _call(self, coro):
        return asyncio.run(coro)

    def _svc(self, reply):
        calls: list[list[str]] = []

        def runner(argv):
            calls.append(list(argv))
            if reply is None:
                raise FileNotFoundError(2, "powershell not found")
            return reply
        return PowerShellBluetooth(runner=runner), calls

    def _status_argv_is_ps(self, argv):
        self.assertEqual(argv[:4], ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"])

    def test_status_on(self) -> None:
        svc, calls = self._svc((0, "ON\n", ""))
        st = self._call(svc.status())
        self.assertTrue(st["present"])
        self.assertTrue(st["powered"])
        self.assertEqual(st["source"], "powershell")
        self._status_argv_is_ps(calls[0])

    def test_status_off(self) -> None:
        svc, _ = self._svc((0, "OFF", ""))
        st = self._call(svc.status())
        self.assertTrue(st["present"])
        self.assertFalse(st["powered"])

    def test_status_none(self) -> None:
        svc, _ = self._svc((0, "NONE", ""))
        st = self._call(svc.status())
        self.assertFalse(st["present"])
        self.assertEqual(st["source"], "powershell")

    def test_status_missing_powershell_is_honest(self) -> None:
        svc, _ = self._svc(None)
        st = self._call(svc.status())
        self.assertFalse(st["present"])
        self.assertEqual(st["source"], "none")

    def test_status_garbage_is_502(self) -> None:
        svc, _ = self._svc((1, "", "Get-PnpDevice : 找不到命令"))
        with self.assertRaises(BluetoothError) as ctx:
            self._call(svc.status())
        self.assertEqual(ctx.exception.status, 502)

    def test_toggle_denied_surfaces_real_message(self) -> None:
        svc, calls = self._svc((0, "拒绝访问。", ""))
        with self.assertRaises(BluetoothError) as ctx:
            self._call(svc.set_powered(True))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("拒绝访问", str(ctx.exception))
        self.assertIn("Enable-PnpDevice", " ".join(calls[0]))

    def test_toggle_done_then_refresh(self) -> None:
        seen = {"n": 0}

        def runner(argv):
            seen["n"] += 1
            joined = " ".join(argv)
            if "Enable-PnpDevice" in joined:
                return 0, "DONE", ""
            return 0, "ON", ""      # 状态复查
        svc = PowerShellBluetooth(runner=runner)
        svc.recheck_delay = 0
        st = self._call(svc.set_powered(True))
        self.assertTrue(st["powered"])
        self.assertEqual(seen["n"], 2)

    def test_toggle_cmd_uses_terminating_errors(self) -> None:
        # 无管理员时 Disable-PnpDevice 只打非终止错误；不加 Stop 就会演成假成功
        svc, calls = self._svc((0, "拒绝访问。", ""))
        with self.assertRaises(BluetoothError):
            self._call(svc.set_powered(False))
        self.assertIn("$ErrorActionPreference='Stop'", " ".join(calls[0]))

    def test_toggle_no_effect_is_502_not_fake_success(self) -> None:
        def runner(argv):
            joined = " ".join(argv)
            if "Disable-PnpDevice" in joined:
                return 0, "DONE", ""
            return 0, "ON", ""      # 复查说还是开着 = 根本没关掉
        svc = PowerShellBluetooth(runner=runner)
        svc.recheck_delay = 0
        with self.assertRaises(BluetoothError) as ctx:
            self._call(svc.set_powered(False))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("未生效", str(ctx.exception))


class StubBluetooth:
    source = "stub"

    def __init__(self, *, present=True, powered=True, toggle_error=None):
        self.present = present
        self.powered = powered
        self.toggle_error = toggle_error
        self.toggles: list[bool] = []

    async def status(self):
        return {"present": self.present, "powered": self.powered, "source": self.source}

    async def set_powered(self, on):
        self.toggles.append(on)
        if self.toggle_error is not None:
            raise self.toggle_error
        self.powered = on
        return await self.status()


@unittest.skipUnless(HAS_AIOHTTP, "pip install aiohttp (server extra) first")
class BluetoothRoutesTest(unittest.TestCase):
    def setUp(self) -> None:
        from edesk.api import create_app
        from edesk.auth import LoginGuard, MockAuthBackend
        from edesk.audit import AuditLog, NullSink
        from edesk.backends.metrics_mock import MockMetricsBackend
        from edesk.backends.net_mock import MockNetBackend
        from edesk.backends.ops_linux import OpsLinuxBackend
        from edesk.config import default_config
        from edesk.session import SessionManager

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sink = NullSink()
        self.audit = AuditLog(self.sink).start()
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
        self.ops = OpsLinuxBackend(
            runner=lambda argv: asyncio.sleep(0, result=(0, "", "")),
            tool_exists_fn=lambda tool: True)
        self.config = default_config()
        self._create_app = create_app

    def _call(self, coro):
        return asyncio.run(coro)

    def _app(self, bluetooth):
        return self._create_app(
            self.config, audit=self.audit, sessions=self.sessions, auth=self.auth,
            guard=self.guard, metrics=MockMetricsBackend(seed=7), net=MockNetBackend(),
            ops=self.ops, wifi=None, bluetooth=bluetooth)

    async def _login(self, client, username="operator", password="pw-edesk"):
        resp = await client.post("/api/v1/login",
                                 json={"username": username, "password": password})
        self.assertEqual(resp.status, 200, await resp.text())
        return (await resp.json())["csrf"]

    def test_status_answers_without_login(self) -> None:
        """2026-12-05 免登录：这条原来是 test_status_requires_session（匿名 401）。
        现在没有会话也铸得出，读照答——状态面本来就是只读，写门（CSRF/Origin）另有
        用例盯着，这里不重复。"""
        async def go():
            async with TestClient(TestServer(self._app(StubBluetooth()))) as client:
                r = await client.get("/api/v1/bluetooth/status")
                self.assertEqual(r.status, 200)
                self.assertTrue(any("edesk-sid=" in c
                                    for c in r.headers.getall("Set-Cookie", [])))
        self._call(go())

    def test_status_reports_present_device(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app(StubBluetooth()))) as client:
                await self._login(client)
                r = await client.get("/api/v1/bluetooth/status")
                self.assertEqual(r.status, 200)
                bt = (await r.json())["bluetooth"]
                self.assertTrue(bt["present"])
                self.assertTrue(bt["powered"])
        self._call(go())

    def test_absence_is_200_not_error(self) -> None:
        async def go():
            # create_app 会自动装配真机服务，缺席口径用 NoBluetooth 显式注入来验
            app = self._app(NoBluetooth())
            async with TestClient(TestServer(app)) as client:
                await self._login(client)
                r = await client.get("/api/v1/bluetooth/status")
                self.assertEqual(r.status, 200)
                bt = (await r.json())["bluetooth"]
                self.assertFalse(bt["present"])
                self.assertEqual(bt["source"], "none")
        self._call(go())

    def test_toggle_requires_admin(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app(StubBluetooth()))) as client:
                csrf = await self._login(client, "viewer", "pw-viewer")
                r = await client.post("/api/v1/bluetooth/toggle",
                                      json={"on": True},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_toggle_requires_csrf(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app(StubBluetooth()))) as client:
                await self._login(client)
                r = await client.post("/api/v1/bluetooth/toggle", json={"on": True})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_toggle_success_and_audit(self) -> None:
        bt = StubBluetooth()
        async def go():
            async with TestClient(TestServer(self._app(bt))) as client:
                csrf = await self._login(client)
                r = await client.post("/api/v1/bluetooth/toggle",
                                      json={"on": False},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 200, await r.text())
                self.assertFalse((await r.json())["bluetooth"]["powered"])
                self.assertEqual(bt.toggles, [False])
                await asyncio.sleep(0.2)   # 审计走 worker 队列
                self.assertGreater(self.sink.count, 0)
        self._call(go())

    def test_toggle_501_without_hardware(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app(NoBluetooth()))) as client:
                csrf = await self._login(client)
                r = await client.post("/api/v1/bluetooth/toggle",
                                      json={"on": True},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 501)
        self._call(go())

    def test_toggle_502_passes_rfkill_refusal(self) -> None:
        bt = StubBluetooth(toggle_error=BluetoothError("蓝牙开关切换失败：Permission denied", 502))
        async def go():
            async with TestClient(TestServer(self._app(bt))) as client:
                csrf = await self._login(client)
                r = await client.post("/api/v1/bluetooth/toggle",
                                      json={"on": True},
                                      headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(r.status, 502)
                self.assertIn("Permission denied", (await r.text()))
        self._call(go())


if __name__ == "__main__":
    unittest.main()
