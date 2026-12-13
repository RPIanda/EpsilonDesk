"""Tests for the ops backend (systemd / journald / netplan / ufw / power).

No real command is ever spawned: a fake runner records argv and replays
canned output, so the argv assertions double as the security tests
(red line: argv arrays, sudo -n, ``--`` separators, validated parameters).
Missing tools must degrade to OpsError(unavailable=True) -- L1 turns that
into 501 while the mock backend keeps the panel usable.
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.ops_linux import (  # noqa: E402
    OpsError,
    OpsLinuxBackend,
    validate_token,
)


def asyncio_run(coro):
    return asyncio.run(coro)


class FakeRunner:
    """Records argv; answers from a {substring-match: (rc, out, err)} script."""

    def __init__(self, answers: dict[str, tuple[int, str, str]] | None = None,
                 available_tools: set[str] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answers: dict[str, tuple[int, str, str]] = answers or {}
        self.default: tuple[int, str, str] = (0, "", "")
        self.available_tools = available_tools  # None = everything exists

    async def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, answer in self.answers.items():
            if needle in joined:
                return answer
        return self.default

    def last(self) -> list[str]:
        return self.calls[-1]


def backend_with(runner: FakeRunner, *, tools: set[str] | None = None,
                 in_wsl: bool = False) -> OpsLinuxBackend:
    exists = (lambda name: True) if tools is None else (lambda name: name in tools)
    backend = OpsLinuxBackend(runner=runner, tool_exists_fn=exists)
    # 测试套件本身常跑在 WSL 里：不钉死这个开关，sudo 映射用例会拐进
    # _power_wsl 真发 wsl.exe --shutdown，当场把整台 VM 关掉（#142 事故）。
    backend._in_wsl = lambda: in_wsl
    return backend


UNITS_JSON = (
    '[{"unit":"ssh.service","load":"loaded","active":"active",'
    '"sub":"running","description":"OpenBSD Secure Shell server"},'
    '{"unit":"NetworkManager.service","load":"loaded","active":"active",'
    '"sub":"running","description":"Network Manager"}]'
)

JOURNAL_JSONL = (
    '{"__REALTIME_TIMESTAMP":"1750000000000000","_SYSTEMD_UNIT":"ssh.service",'
    '"PRIORITY":"6","MESSAGE":"Accepted publickey for root"}\n'
    "not-json-line-skipped\n"
    '{"__REALTIME_TIMESTAMP":"1750000001000000","_SYSTEMD_UNIT":"edesk.service",'
    '"PRIORITY":"4","MESSAGE":"boot guard entered ONLINE"}\n'
)


class TestArgvDiscipline(unittest.TestCase):
    """The security surface: what actually reaches subprocess is asserted."""

    def test_unit_action_uses_sudo_and_separator(self) -> None:
        runner = FakeRunner()
        backend = backend_with(runner)
        asyncio_run(backend.unit_action("restart", "ssh.service"))
        self.assertEqual(runner.last(),
                         ["sudo", "-n", "systemctl", "restart", "--", "ssh.service"])

    def test_unit_action_rejects_unlisted_verbs(self) -> None:
        runner = FakeRunner()
        backend = backend_with(runner)
        for verb in ("enable", "disable", "mask", "kill"):
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                asyncio_run(backend.unit_action(verb, "ssh.service"))
        self.assertEqual(runner.calls, [])

    def test_unit_name_validated(self) -> None:
        backend = backend_with(FakeRunner())
        for bad in ("", "ssh; rm -rf /", "unit|pipe", "a" * 300):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                asyncio_run(backend.unit_action("start", bad))

    def test_power_verbs_mapped(self) -> None:
        for action, argv in (
            ("shutdown", ["sudo", "-n", "shutdown", "-h", "now"]),
            ("reboot", ["sudo", "-n", "reboot"]),
            ("suspend", ["sudo", "-n", "systemctl", "suspend"]),
        ):
            runner = FakeRunner()
            backend = backend_with(runner)
            asyncio_run(backend.power(action))
            self.assertEqual(runner.last(), argv, msg=action)

    def test_power_rejects_unknown_action(self) -> None:
        backend = backend_with(FakeRunner())
        with self.assertRaises(ValueError):
            asyncio_run(backend.power("hibernate-and-wipe"))

    def test_power_preflight_honest_without_systemd(self) -> None:
        # Windows dev box: shutdown.exe/sudo.exe exist but answer to no
        # Linux argv -- absence of systemctl must degrade to 501, never spawn.
        runner = FakeRunner()
        backend = backend_with(runner, tools={"shutdown", "reboot", "sudo"})
        self.assertIsNotNone(backend.power_unavailable_reason())
        with self.assertRaises(OpsError) as cm:
            asyncio_run(backend.power("reboot"))
        self.assertTrue(cm.exception.unavailable)
        self.assertEqual(runner.calls, [])

    def test_power_preflight_passes_on_systemd_box(self) -> None:
        backend = backend_with(FakeRunner(), tools={"systemctl"})
        self.assertIsNone(backend.power_unavailable_reason())

    # -- WSL 电源路径（批廿八③）：真关机=detach Windows 侧 wsl.exe --shutdown --

    def _wsl_exists(self, ops_mod):
        """只放行 interop 探测的 os.path.exists，其余委托真实现。"""
        real = os.path.exists
        return mock.patch(
            "os.path.exists",
            side_effect=lambda p: True if p in (ops_mod._WSL_EXE, ops_mod._CMD_EXE)
            else real(p))

    def test_power_wsl_shutdown_spawns_detached_only(self) -> None:
        import edesk.backends.ops_linux as ops

        spawned: list[list[str]] = []
        with mock.patch.object(ops, "_spawn_detached", spawned.append), \
                self._wsl_exists(ops):
            backend = backend_with(FakeRunner(), in_wsl=True)
            msg = asyncio_run(backend.power("shutdown"))
        self.assertEqual(spawned, [[ops._WSL_EXE, "--shutdown"]])
        self.assertIn("wsl --shutdown", msg)

    def test_power_wsl_reboot_hands_sequence_to_task_scheduler(self) -> None:
        # 批卅Х 根治：批卅С 的 interop cmd 中继会随它自己执行的 wsl --shutdown
        # 一同被杀（且串里 && / >> 会被不认单引号的 cmd 截断），现场=关机。
        # 拆-起序列必须交给 Task Scheduler 一次性任务（services.exe 在 VM 外），
        # 服务侧一个中继都不许再 detach。
        import tempfile
        import subprocess as sp

        import edesk.backends.ops_linux as ops

        spawned: list[list[str]] = []
        runs: list[list[str]] = []

        def fake_win_run(argv):
            runs.append(argv)
            if argv[-1] == "echo %TEMP%":
                return sp.CompletedProcess(argv, 0,
                                           "C:\\Users\\t\\AppData\\Local\\Temp\r\n", "")
            return sp.CompletedProcess(argv, 0, "SUCCESS", "")

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(ops, "_spawn_detached", spawned.append), \
                mock.patch.object(ops, "_win_run", fake_win_run), \
                mock.patch.dict(os.environ, {"EDESK_REBOOT_BATCH_DIR": td}), \
                self._wsl_exists(ops):
            backend = backend_with(FakeRunner(), in_wsl=True)
            msg = asyncio_run(backend.power("reboot"))
            batch = (Path(td) / ops._REBOOT_BATCH).read_text(encoding="ascii")
        self.assertEqual(spawned, [])
        self.assertIn("schtasks /create", runs[1][2])
        self.assertIn(ops._REBOOT_TASK, runs[1][2])
        self.assertIn("edesk_reboot.cmd", runs[1][2])
        self.assertIn("schtasks /run", runs[2][2])
        self.assertIn("wsl --shutdown", batch)            # 关机由任务执行
        self.assertIn("reboot_relaunch_wsl.sh", batch)    # 拆完重试拉起+持久留痕
        self.assertIn("schtasks /delete", batch)          # 任务自删
        self.assertIn(ops._REBOOT_TASK, msg)

    def test_power_wsl_reboot_honest_when_schtasks_fails(self) -> None:
        # schtasks 建不成就不许声称排了重启，且绝不 fallback 到自杀中继。
        import subprocess as sp

        import edesk.backends.ops_linux as ops

        spawned: list[list[str]] = []
        runs: list[list[str]] = []

        def fake_win_run(argv):
            runs.append(argv)
            if argv[-1] == "echo %TEMP%":
                return sp.CompletedProcess(argv, 0, "C:\\Temp\r\n", "")
            return sp.CompletedProcess(argv, 1, "", "Access is denied.")

        with mock.patch.object(ops, "_spawn_detached", spawned.append), \
                mock.patch.object(ops, "_win_run", fake_win_run), \
                mock.patch.dict(os.environ, {"EDESK_REBOOT_BATCH_DIR": str(self._tmp_td())}), \
                self._wsl_exists(ops):
            backend = backend_with(FakeRunner(), in_wsl=True)
            with self.assertRaises(OpsError) as cm:
                asyncio_run(backend.power("reboot"))
        self.assertIn("schtasks create failed", str(cm.exception))
        self.assertEqual(spawned, [])

    @staticmethod
    def _tmp_td():
        import tempfile
        td = tempfile.mkdtemp()
        return Path(td)

    def test_win_run_tolerates_non_utf8_windows_output(self) -> None:
        # 真机实锤（批卅Х）：中文 Windows 的 cmd 输出是 GBK，且 interop 的
        # CWD 是 UNC 路径时 cmd 会往 stderr 补一句 GBK 中文警告。`text=True`
        # 硬解 UTF-8 会抛 UnicodeDecodeError，把整条重启链死在 `echo %TEMP%`
        # 那一步——哪怕命令本身返回码 0、路径输出完好。
        import sys

        import edesk.backends.ops_linux as ops

        child = ('import sys;'
                 'sys.stdout.buffer.write(b"C:\\\\Temp");'
                 'sys.stderr.buffer.write(b"\\xd3\\xc4\\xd3\\xc4")')
        done = ops._win_run([sys.executable, "-c", child])
        self.assertEqual(done.returncode, 0)
        self.assertIn("Temp", done.stdout)
        self.assertIsInstance(done.stderr, str)

    def test_winpath_to_unix(self) -> None:
        import edesk.backends.ops_linux as ops

        self.assertEqual(ops._winpath_to_unix("C:\\Users\\x\\AppData\\Local\\Temp"),
                         "/mnt/c/Users/x/AppData/Local/Temp")
        self.assertEqual(ops._winpath_to_unix('"D:\\tmp"\r\n'), "/mnt/d/tmp")

    def test_power_wsl_suspend_honest_501(self) -> None:
        # VM 没有休眠态：预检直接诚实 501，一个进程都不许发。
        import edesk.backends.ops_linux as ops

        spawned: list[list[str]] = []
        with mock.patch.object(ops, "_spawn_detached", spawned.append):
            backend = backend_with(FakeRunner(), in_wsl=True)
            self.assertIsNotNone(backend.power_unavailable_reason("suspend"))
            with self.assertRaises(OpsError) as cm:
                asyncio_run(backend.power("suspend"))
        self.assertTrue(cm.exception.unavailable)
        self.assertEqual(spawned, [])

    def test_power_wsl_preflight_honest_without_interop(self) -> None:
        import edesk.backends.ops_linux as ops

        real = os.path.exists
        with mock.patch("os.path.exists",
                        side_effect=lambda p: False if p == ops._WSL_EXE else real(p)):
            backend = backend_with(FakeRunner(), in_wsl=True)
            self.assertIsNotNone(backend.power_unavailable_reason("shutdown"))

    def test_ufw_rule_allow_argv(self) -> None:
        runner = FakeRunner()
        backend = backend_with(runner)
        asyncio_run(backend.ufw_rule("allow", "22/tcp"))
        self.assertEqual(runner.last(),
                         ["sudo", "-n", "ufw", "allow", "--", "22/tcp"])

    def test_ufw_rule_rejects_shell_shaped_input(self) -> None:
        backend = backend_with(FakeRunner())
        for bad in ("", " 22/tcp", "22/tcp ", "a..b", "x" * 121, "80;reboot",
                    "22/tcp|tee"):
            with self.subTest(rule=bad), self.assertRaises(ValueError):
                asyncio_run(backend.ufw_rule("allow", bad))

    def test_ufw_action_whitelist(self) -> None:
        backend = backend_with(FakeRunner())
        with self.assertRaises(ValueError):
            asyncio_run(backend.ufw_rule("flush", "22/tcp"))

    def test_timezone_validated(self) -> None:
        runner = FakeRunner()
        backend = backend_with(runner)
        asyncio_run(backend.set_timezone("Asia/Shanghai"))
        self.assertEqual(
            runner.last(),
            ["sudo", "-n", "timedatectl", "set-timezone", "--", "Asia/Shanghai"])
        for bad in ("", "UTC;date", "a b"):
            with self.subTest(tz=bad), self.assertRaises(ValueError):
                asyncio_run(backend.set_timezone(bad))

    def test_netplan_try_window(self) -> None:
        runner = FakeRunner()
        backend = backend_with(runner)
        asyncio_run(backend.netplan_try(45))
        self.assertEqual(
            runner.last(), ["sudo", "-n", "netplan", "try", "--timeout", "45"])
        for bad in (9, 121, 0, -5):
            with self.subTest(timeout=bad), self.assertRaises(ValueError):
                asyncio_run(backend.netplan_try(bad))

    def test_journal_limit_window(self) -> None:
        backend = backend_with(FakeRunner())
        for bad in (0, 5001):
            with self.subTest(limit=bad), self.assertRaises(ValueError):
                asyncio_run(backend.journal_tail(limit=bad))

    def test_run_rejects_non_str_members(self) -> None:
        backend = backend_with(FakeRunner())
        with self.assertRaises(ValueError):
            asyncio_run(backend.run("systemctl", 42))


class TestParsing(unittest.TestCase):
    def test_list_units_parses_json(self) -> None:
        runner = FakeRunner({"list-units": (0, UNITS_JSON, "")})
        backend = backend_with(runner)
        units = asyncio_run(backend.list_units())
        self.assertEqual(len(units), 2)
        self.assertEqual(units[0].name, "ssh.service")
        self.assertEqual(units[0].active_state, "active")
        self.assertEqual(units[1].description, "Network Manager")
        self.assertEqual(runner.last()[:2], ["systemctl", "list-units"])
        self.assertIn("--all", runner.last())

    def test_list_units_bad_json_raises_ops_error(self) -> None:
        runner = FakeRunner({"list-units": (0, "not json", "")})
        backend = backend_with(runner)
        with self.assertRaises(OpsError):
            asyncio_run(backend.list_units())

    def test_journal_tail_skips_garbage_lines(self) -> None:
        runner = FakeRunner({"journalctl": (0, JOURNAL_JSONL, "")})
        backend = backend_with(runner)
        rows = asyncio_run(backend.journal_tail(limit=10, unit="ssh.service"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["unit"], "ssh.service")
        self.assertIn("boot guard", rows[1]["message"])
        argv = runner.last()
        self.assertIn("--lines=10", argv)
        self.assertEqual(argv[argv.index("--unit") + 1:][:1], ["--"])

    def test_timedate_parses_key_value(self) -> None:
        runner = FakeRunner({
            "timedatectl": (0, "Timezone=Asia/Shanghai\nNTP=yes\nLocalRTC=no\n", "")
        })
        backend = backend_with(runner)
        props = asyncio_run(backend.timedate())
        self.assertEqual(props["Timezone"], "Asia/Shanghai")
        self.assertEqual(props["NTP"], "yes")

    def test_hostnamectl_degrades_to_empty_dict(self) -> None:
        runner = FakeRunner({"hostnamectl": (0, "", "no systemd")})
        backend = backend_with(runner)
        self.assertEqual(asyncio_run(backend.hostnamectl()), {})

    def test_unit_status_merges_properties(self) -> None:
        payload = ('[{"Id":"ssh.service","ActiveState":"active"},'
                   '{"MainPID":"911"}]')
        runner = FakeRunner({"systemctl show": (0, payload, "")})
        backend = backend_with(runner)
        props = asyncio_run(backend.unit_status("ssh.service"))
        self.assertEqual(props["Id"], "ssh.service")
        self.assertEqual(props["MainPID"], "911")


class TestDegradation(unittest.TestCase):
    def test_missing_tool_is_unavailable_error(self) -> None:
        runner = FakeRunner()
        backend = backend_with(runner, tools={"python3"})  # no systemctl
        with self.assertRaises(OpsError) as ctx:
            asyncio_run(backend.list_units())
        self.assertTrue(ctx.exception.unavailable)
        self.assertEqual(runner.calls, [])  # never even reached the runner

    def test_failing_command_raises_with_stderr(self) -> None:
        runner = FakeRunner({"list-units": (1, "", "Failed to connect to bus")})
        backend = backend_with(runner)
        with self.assertRaises(OpsError) as ctx:
            asyncio_run(backend.list_units())
        self.assertFalse(ctx.exception.unavailable)
        self.assertIn("bus", str(ctx.exception))

    def test_check_false_tolerates_nonzero_exit(self) -> None:
        runner = FakeRunner({"ufw status": (1, "ERROR: init fired", "")})
        backend = backend_with(runner)
        out = asyncio_run(backend.ufw_status())
        self.assertIn("ERROR", out)

    def test_closed_backend_raises(self) -> None:
        backend = backend_with(FakeRunner())
        asyncio_run(backend.close())
        with self.assertRaises(RuntimeError):
            asyncio_run(backend.power("reboot"))

    def test_timeout_becomes_ops_error(self) -> None:
        class Hang(FakeRunner):
            async def __call__(self, argv):  # never returns
                import asyncio as _a
                self.calls.append(list(argv))
                await _a.sleep(5)
                return (0, "", "")

        runner = Hang()
        exists = lambda name: True  # noqa: E731
        backend = OpsLinuxBackend(runner=runner, command_timeout=0.01,
                                  tool_exists_fn=exists)
        with self.assertRaises(OpsError):
            asyncio_run(backend.ip_addr())


class TestTokenValidator(unittest.TestCase):
    def test_boundaries(self) -> None:
        self.assertEqual(validate_token("ssh.service", what="x"), "ssh.service")
        for bad in ("", "a b", "a;b", "a\\b", "a" * 256):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_token(bad, what="x")


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
