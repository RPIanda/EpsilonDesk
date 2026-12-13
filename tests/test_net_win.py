"""Tests for the Windows netsh wlan read-only backend.

The zh-CN fixture below is a real capture from the dev box (2026-09-26,
``netsh wlan show interfaces``): netsh answers in the machine's UI
language, so bilingual label parsing is the contract under test. No
subprocess is ever spawned here; ``parse_interfaces`` is a pure function
and the backend's runner is injected.
"""

from __future__ import annotations

import asyncio
import unittest

from edesk.backends.net_win import WinNetBackend, parse_interfaces

ZH_CONNECTED = """\
系统上有 1 个接口: \n
    名称                   : WLAN
    说明            : Intel(R) Dual Band Wireless-AC 7260
    物理地址       : e8:b1:fc:f6:c0:39
    状态                  : 已连接
    SSID                   : miaoxingkeji
    AP BSSID               : e2:43:42:38:01:b2
    波段                   : 5 GHz
    通道                : 44
    无线电类型             : 802.11ac
    身份验证               : WPA2 - 个人
    信号                   : 71%
    配置文件               : miaoxingkeji
"""

EN_CONNECTED = """\
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6E AX211 160MHz
    State                  : connected
    SSID                   : office-net
    BSSID                  : aa:bb:cc:dd:ee:ff
    Band                   : 2.4 GHz
    Channel                : 6
    Radio type             : 802.11ax
    Authentication         : WPA3-Personal
    Signal                 : 84%
"""

ZH_DISCONNECTED = """\
系统上有 1 个接口: \n
    名称                   : WLAN
    状态                  : 已断开连接
"""

ZH_NO_INTERFACE = "系统上没有无线接口。\n"
EN_NO_INTERFACE = ("The Wireless AutoConfig Service (wlansvc) is not running.\n")


class ParseTest(unittest.TestCase):
    def test_zh_connected(self) -> None:
        link = parse_interfaces(ZH_CONNECTED)
        self.assertIsNotNone(link)
        self.assertTrue(link.connected)
        self.assertEqual(link.interface_name, "WLAN")
        self.assertEqual(link.ssid, "miaoxingkeji")
        self.assertEqual(link.quality_percent, 71.0)
        self.assertEqual(link.frequency_mhz, 5220.0)  # 5000 + 5*44
        self.assertEqual(link.security, "wpa2-psk")
        self.assertIsNone(link.rssi_dbm, "netsh has no dBm: field must stay None")

    def test_en_connected_wpa3_2g(self) -> None:
        link = parse_interfaces(EN_CONNECTED)
        self.assertTrue(link.connected)
        self.assertEqual(link.ssid, "office-net")
        self.assertEqual(link.quality_percent, 84.0)
        self.assertEqual(link.frequency_mhz, 2437.0)  # 2407 + 5*6
        self.assertEqual(link.security, "wpa3-sae")

    def test_disconnected_keeps_radio_but_no_link_fields(self) -> None:
        link = parse_interfaces(ZH_DISCONNECTED)
        self.assertIsNotNone(link)
        self.assertFalse(link.connected)
        self.assertIsNone(link.ssid)
        self.assertEqual(link.interface_name, "WLAN")

    def test_absence_answers_none(self) -> None:
        for text in (ZH_NO_INTERFACE, EN_NO_INTERFACE, "", "   \n"):
            with self.subTest(text=text[:16]):
                self.assertIsNone(parse_interfaces(text))


class BackendTest(unittest.TestCase):
    def test_wireless_link_uses_injected_runner(self) -> None:
        async def runner(argv):
            self.assertEqual(list(argv), ["netsh", "wlan", "show", "interfaces"])
            return 0, ZH_CONNECTED

        backend = WinNetBackend()
        backend._run = runner
        link = asyncio.run(backend.wireless_link())
        self.assertIsNotNone(link)
        self.assertEqual(link.ssid, "miaoxingkeji")

    def test_nonzero_rc_degrades_to_none(self) -> None:
        async def runner(argv):
            return 1, ""

        backend = WinNetBackend()
        backend._run = runner
        self.assertIsNone(asyncio.run(backend.wireless_link()))

    def test_capabilities_and_close(self) -> None:
        backend = WinNetBackend()
        self.assertEqual(backend.capabilities(), {"wireless"})
        asyncio.run(backend.close())
        with self.assertRaises(RuntimeError):
            asyncio.run(backend.wireless_link())

    def test_command_prefix_configurable(self) -> None:
        """WSL interop 下同一实现换皮成 netsh.exe 直呼主机（批卅Δ 2026-10-04：
        「连哪个网络都不知道，你还自己编一个」——mock 编名终结，报主机真 SSID）。"""
        async def runner(argv):
            self.assertEqual(list(argv), ["netsh.exe", "wlan", "show", "interfaces"])
            return 0, ZH_CONNECTED

        backend = WinNetBackend(command=("netsh.exe",))
        backend._run = runner
        link = asyncio.run(backend.wireless_link())
        self.assertIsNotNone(link)
        self.assertEqual(link.ssid, "miaoxingkeji")


class BuildWifiStackTest(unittest.TestCase):
    """装配口径：nmcli 真机 > WSL interop netsh.exe 真读 > Windows netsh > mock 兜底。"""

    def _stack(self, tools, osname="posix"):
        from unittest import mock
        import os as os_mod
        import shutil as shutil_mod
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import edesk.__main__ as m
        from edesk.config import EdeskConfig
        with TemporaryDirectory() as td:
            lib = Path(td)          # 先建 Path：os.name 打桩后 Path() 会变 PosixPath
            cfg = EdeskConfig()
            cfg.wifi.ap_ssid = "TestNet"        # 给定 AP 参数：nmcli 分支不碰 psk 文件
            cfg.wifi.ap_password = "passw0rd123"
            with mock.patch.object(m.shutil, "which",
                                   side_effect=lambda t: t if t in tools else None), \
                    mock.patch.object(m.os, "name", osname):
                net, _ctrl, _guard, _ssid, _pw = m._build_wifi_stack(
                    cfg, {"lib": lib})
        return net

    def test_wsl_interop_prefers_netsh_exe_real_read(self) -> None:
        from edesk.backends.net_win import WinNetBackend
        net = self._stack({"netsh.exe"})
        self.assertIsInstance(net, WinNetBackend)
        self.assertEqual(net._command, ("netsh.exe",))

    def test_nmcli_still_wins_over_interop(self) -> None:
        from edesk.backends.net_nm import NmNetBackend
        net = self._stack({"nmcli", "netsh.exe"})
        self.assertIsInstance(net, NmNetBackend)

    def test_plain_linux_without_interop_stays_mock(self) -> None:
        from edesk.backends.net_mock import MockNetBackend
        net = self._stack(set())
        self.assertIsInstance(net, MockNetBackend)

    def test_windows_dev_box_branch_untouched(self) -> None:
        from edesk.backends.net_win import WinNetBackend
        net = self._stack({"netsh"}, osname="nt")
        self.assertIsInstance(net, WinNetBackend)
        self.assertEqual(net._command, ("netsh",))


if __name__ == "__main__":
    unittest.main()
