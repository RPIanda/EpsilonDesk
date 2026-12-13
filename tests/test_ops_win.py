"""Tests for the Windows CIM-backed services view (dev box only).

No subprocess is ever spawned here: ``parse_services`` is a pure function
and the backend's runner is injected, same discipline as test_net_win.
"""

from __future__ import annotations

import asyncio
import json
import unittest

from edesk.backends.ops_linux import OpsError
from edesk.backends.ops_win import WinOpsBackend, parse_services

PS_ROWS = [
    {"Name": "WlanSvc", "DisplayName": "WLAN AutoConfig", "State": "Running"},
    {"Name": "Spooler", "DisplayName": "打印后台处理程序", "State": "Running"},
    {"Name": "WbioSrvc", "DisplayName": "Windows 生物识别服务", "State": "Stopped"},
    {"Name": "wuauserv", "DisplayName": "Windows Update", "State": "Start pending"},
    {"Name": "Odd", "DisplayName": "怪状态", "State": "Unknown"},
]


def run(coro):
    return asyncio.run(coro)


class FakeRunner:
    def __init__(self, out="", rc=0, err=""):
        self.calls: list[list[str]] = []
        self.out, self.rc, self.err = out, rc, err

    async def __call__(self, argv):
        self.calls.append(list(argv))
        return self.rc, self.out, self.err


def backend_with(runner):
    return WinOpsBackend(runner=runner, tool_exists_fn=lambda name: True)


class ParseServicesTests(unittest.TestCase):
    def test_state_vocabulary_maps_to_systemd_words(self):
        units = parse_services(PS_ROWS)
        by_name = {u.name: u for u in units}
        self.assertEqual(by_name["WlanSvc"].active_state, "active")
        self.assertEqual(by_name["WbioSrvc"].active_state, "inactive")
        self.assertEqual(by_name["wuauserv"].active_state, "activating")
        self.assertEqual(by_name["Odd"].active_state, "failed")
        self.assertEqual(by_name["Spooler"].description, "打印后台处理程序")
        self.assertTrue(all(u.load_state == "loaded" for u in units))

    def test_single_dict_and_junk_rows(self):
        one = parse_services({"Name": "A", "DisplayName": "甲", "State": "Running"})
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0].sub_state, "running")
        junk = parse_services([{"Name": ""}, "str", {"State": "Running"}, 42])
        self.assertEqual(junk, ())

    def test_empty_input(self):
        self.assertEqual(parse_services([]), ())
        self.assertEqual(parse_services(None), ())


class WinOpsBackendTests(unittest.TestCase):
    def test_list_units_builds_cim_argv_and_parses(self):
        runner = FakeRunner(out="﻿" + json.dumps(PS_ROWS, ensure_ascii=False))
        ops = backend_with(runner)
        units = run(ops.list_units())
        argv = runner.calls[0]
        self.assertEqual(argv[0], "powershell")
        self.assertIn("-NoProfile", argv)
        script = argv[3]
        self.assertIn("Get-CimInstance Win32_Service", script)
        self.assertIn("[Console]::OutputEncoding", script)   # 中文 DisplayName 保命
        self.assertIn("$ErrorActionPreference='Stop'", script)
        self.assertEqual(units[1].description, "打印后台处理程序")
        self.assertEqual(units[0].active_state, "active")

    def test_list_units_bad_json_is_honest_error(self):
        ops = backend_with(FakeRunner(out="not json at all"))
        with self.assertRaises(OpsError) as cm:
            run(ops.list_units())
        self.assertFalse(cm.exception.unavailable)

    def test_missing_powershell_falls_back_to_501(self):
        ops = WinOpsBackend(runner=FakeRunner(), tool_exists_fn=lambda n: False)
        with self.assertRaises(OpsError) as cm:
            run(ops.list_units())
        self.assertTrue(cm.exception.unavailable)

    def test_reload_is_unavailable_on_windows(self):
        runner = FakeRunner()
        ops = backend_with(runner)
        with self.assertRaises(OpsError) as cm:
            run(ops.unit_action("reload", "Spooler"))
        self.assertTrue(cm.exception.unavailable)
        self.assertEqual(runner.calls, [])

    def test_start_passes_service_name_in_script(self):
        runner = FakeRunner(out="OK")
        ops = backend_with(runner)
        run(ops.unit_action("start", "WbioSrvc"))
        self.assertIn("Start-Service -Name 'WbioSrvc'", runner.calls[0][3])

    def test_denied_action_raises_command_error(self):
        runner = FakeRunner(rc=1, err="对于服务的控制访问被拒绝")
        ops = backend_with(runner)
        with self.assertRaises(OpsError) as cm:
            run(ops.unit_action("stop", "WlanSvc"))
        self.assertFalse(cm.exception.unavailable)
        self.assertIn("访问被拒绝", str(cm.exception))

    def test_invalid_unit_name_rejected_before_runner(self):
        runner = FakeRunner()
        ops = backend_with(runner)
        with self.assertRaises(ValueError):
            run(ops.unit_action("start", "x'; Restart-Service y; '"))
        self.assertEqual(runner.calls, [])

    def test_unit_status_returns_dict(self):
        runner = FakeRunner(out=json.dumps({"Name": "A", "State": "Running"}))
        ops = backend_with(runner)
        props = run(ops.unit_status("A"))
        self.assertEqual(props["Name"], "A")
        self.assertIn("-Filter", runner.calls[0][3])

    def test_power_stays_honestly_501_on_dev_box(self):
        ops = backend_with(FakeRunner())
        self.assertIsNotNone(ops.power_unavailable_reason())
        with self.assertRaises(OpsError) as cm:
            run(ops.power("shutdown"))
        self.assertTrue(cm.exception.unavailable)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
