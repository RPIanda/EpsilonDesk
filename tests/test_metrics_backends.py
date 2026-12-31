"""Tests for the real metrics backends (metrics_proc).

Parser tests run on any OS against fixture text. LinuxProcMetrics is fed a
temp-directory /proc + /sys fixture so it is testable on the Windows dev box
too (where statvfs is missing, so 'disk' honestly drops out). The win32
backend only runs its integration smoke on nt.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.metrics_proc import (  # noqa: E402
    LinuxProcMetrics,
    memstat_from_meminfo,
    parse_loadavg,
    parse_meminfo,
    parse_stat,
    stat_busy_percent,
)

STAT_SAMPLE = """\
cpu  100 20 30 800 50 5 5 5
cpu0 50 10 15 400 25 2 2 2
cpu1 50 10 15 400 25 3 3 3
intr 12345
ctxt 6789
"""

STAT_SAMPLE_LATER = """\
cpu  150 30 40 950 60 8 8 6
cpu0 75 15 20 475 30 4 4 3
cpu1 75 15 20 475 30 4 4 3
intr 23456
"""

MEMINFO_SAMPLE = """\
MemTotal:       1000000 kB
MemFree:          20000 kB
MemAvailable:    400000 kB
Buffers:          50000 kB
SwapTotal:       512000 kB
SwapFree:        500000 kB
"""


class ParserTests(unittest.TestCase):
    def test_parse_stat_rows(self):
        agg, cores = parse_stat(STAT_SAMPLE)
        self.assertEqual(agg, (100, 20, 30, 800, 50, 5, 5, 5))
        self.assertEqual(len(cores), 2)
        self.assertEqual(cores[1], (50, 10, 15, 400, 25, 3, 3, 3))

    def test_parse_stat_pads_short_rows(self):
        agg, _ = parse_stat("cpu 1 2 3\n")
        self.assertEqual(len(agg), 8)
        self.assertEqual(agg[3], 0)

    def test_busy_percent_delta(self):
        prev, cur = parse_stat(STAT_SAMPLE)[0], parse_stat(STAT_SAMPLE_LATER)[0]
        # deltas: 50+10+10+150+10+3+3+1 = 237 total; idle = 150+10 = 160
        self.assertAlmostEqual(stat_busy_percent(prev, cur),
                               round((237 - 160) / 237 * 100, 1), places=1)

    def test_busy_percent_edge_cases(self):
        self.assertEqual(stat_busy_percent((), ()), 0.0)
        self.assertEqual(stat_busy_percent((1, 2, 3, 4), (1, 2, 3, 4)), 0.0)
        # pure-busy window: all deltas outside idle/iowait -> 100 %
        self.assertEqual(
            stat_busy_percent((0, 0, 0, 0, 0, 0, 0, 0),
                              (10, 0, 0, 0, 0, 0, 0, 0)), 100.0)
        # all idle -> 0 %
        self.assertEqual(
            stat_busy_percent((0, 0, 0, 0, 0, 0, 0, 0),
                              (0, 0, 0, 40, 10, 0, 0, 0)), 0.0)

    def test_parse_meminfo_kb_to_bytes(self):
        m = parse_meminfo(MEMINFO_SAMPLE)
        self.assertEqual(m["MemTotal"], 1000000 * 1024)
        self.assertEqual(m["SwapFree"], 500000 * 1024)

    def test_memstat_prefers_mem_available(self):
        mem, swap = memstat_from_meminfo(parse_meminfo(MEMINFO_SAMPLE))
        self.assertEqual(mem.available_bytes, 400000 * 1024)
        self.assertEqual(mem.used_bytes, 600000 * 1024)
        self.assertAlmostEqual(mem.percent, 60.0, places=1)
        self.assertEqual(swap.total_bytes, 512000 * 1024)
        self.assertEqual(swap.used_bytes, 12000 * 1024)

    def test_memstat_memfree_fallback(self):
        mem, _ = memstat_from_meminfo(
            {"MemTotal": 1000, "MemFree": 250})
        self.assertEqual(mem.available_bytes, 250)

    def test_swapless_is_honest_zero_not_absence(self):
        mem, swap = memstat_from_meminfo(
            {"MemTotal": 1000, "MemAvailable": 500, "SwapTotal": 0})
        self.assertEqual(swap.total_bytes, 0)
        mem2, swap2 = memstat_from_meminfo({"MemTotal": 1000, "MemAvailable": 500})
        self.assertIsNone(swap2)

    def test_no_memory_line(self):
        mem, swap = memstat_from_meminfo({"Buffers": 10})
        self.assertIsNone(mem)
        self.assertIsNone(swap)

    def test_parse_loadavg(self):
        self.assertEqual(parse_loadavg("0.52 0.48 0.41 1/234 5678\n"),
                         (0.52, 0.48, 0.41))
        self.assertEqual(parse_loadavg("0.1"), (0.1, 0.0, 0.0))


class LinuxProcMetricsTests(unittest.TestCase):
    """Runs anywhere: the backend only reads the fixture tree we give it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.proc = root / "proc"
        self.sys = root / "sys"
        self.proc.mkdir()
        (self.proc / "stat").write_text(STAT_SAMPLE)
        (self.proc / "loadavg").write_text("0.30 0.25 0.20 2/300 999\n")
        (self.proc / "meminfo").write_text(MEMINFO_SAMPLE)
        (self.proc / "uptime").write_text("12345.67 98765.43\n")
        zone = self.sys / "class" / "thermal" / "thermal_zone0"
        zone.mkdir(parents=True)
        (zone / "temp").write_text("48250\n")
        (zone / "type").write_text("x86_pkg_temp\n")
        bat = self.sys / "class" / "power_supply" / "BAT0"
        bat.mkdir(parents=True)
        (bat / "capacity").write_text("87\n")
        (bat / "status").write_text("Discharging\n")
        (bat / "energy_full_design").write_text("50000000\n")
        (bat / "cycle_count").write_text("321\n")
        freq = self.sys / "devices" / "system" / "cpu" / "cpu0" / "cpufreq"
        freq.mkdir(parents=True)
        (freq / "scaling_cur_freq").write_text("2400000\n")

    def _backend(self, **kw):
        return LinuxProcMetrics(proc_root=self.proc, sys_root=self.sys, **kw)

    def test_capabilities_probe(self):
        b = self._backend()
        caps = b.capabilities()
        self.assertIn("cpu", caps)
        self.assertIn("memory", caps)
        self.assertIn("thermal", caps)
        self.assertIn("battery", caps)
        self.assertNotIn("backlight", caps)

    def test_read_snapshot(self):
        b = self._backend()
        snap = asyncio.run(b.read())
        self.assertEqual(snap.source, "proc")
        self.assertEqual(snap.timestamp > 0, True)
        # 首帧读的是真窗口：预热期间桩文件没变 ⇒ 窗口内增量为 0，0.0 是被测出来的
        self.assertEqual(snap.cpu.usage_percent, 0.0)
        self.assertEqual(snap.cpu.core_count, 2)
        self.assertAlmostEqual(snap.cpu.load_average_1m, 0.30)
        self.assertEqual(snap.cpu.frequency_hz, 2_400_000_000)
        self.assertAlmostEqual(snap.uptime_seconds, 12345.67)
        self.assertEqual(snap.memory.total_bytes, 1000000 * 1024)
        self.assertEqual(snap.swap.used_bytes, 12000 * 1024)
        self.assertEqual(snap.thermals[0].temperature_celsius, 48.25)
        self.assertEqual(snap.thermals[0].label, "x86_pkg_temp")
        self.assertEqual(snap.battery.percent, 87.0)
        self.assertEqual(snap.battery.charging, False)
        self.assertEqual(snap.battery.fully_charged, False)
        self.assertEqual(snap.battery.energy_full_design_wh, 50.0)
        self.assertEqual(snap.battery.charge_cycles, 321)
        self.assertIsNone(snap.battery.charge_rate_w)
        self.assertIn("cpu", snap.provided)
        self.assertIn("thermal", snap.provided)
        self.assertIn("battery", snap.provided)

    def test_cpu_delta_between_reads(self):
        b = self._backend()
        (self.proc / "stat").write_text(STAT_SAMPLE)
        asyncio.run(b.read())
        (self.proc / "stat").write_text(STAT_SAMPLE_LATER)
        snap = asyncio.run(b.read())
        self.assertGreater(snap.cpu.usage_percent, 0.0)
        self.assertEqual(len(snap.cpu.per_core_percent), 2)

    def test_first_read_pays_a_warmup_window(self):
        """首帧不许写机器没挣来的 0%：预热窗口里计数器在动，读到的就是真值。

        2026-12-04 用户「系统资源的曲线没有真实画出来，还有一些数据其实都不真实」，
        点名 CPU 0%。改前首帧＝同一次读数自减＝恒 0.0，这个断言会红。
        """
        b = self._backend()

        async def run():
            task = asyncio.create_task(b.read())
            await asyncio.sleep(0.02)   # 此刻 read() 正在付预热窗口
            (self.proc / "stat").write_text(STAT_SAMPLE_LATER)
            return await task

        snap = asyncio.run(run())
        self.assertGreater(snap.cpu.usage_percent, 0.0)
        self.assertIn("cpu", snap.provided)

    def test_disk_only_where_statvfs_exists(self):
        b = self._backend(disk_mount=self.tmp.name)
        caps = b.capabilities()
        snap = asyncio.run(b.read())
        if hasattr(os, "statvfs"):
            self.assertIn("disk", caps)
            self.assertEqual(snap.disks[0].mount_point, self.tmp.name)
            self.assertGreater(snap.disks[0].total_bytes, 0)
            self.assertIn("disk", snap.provided)
        else:
            self.assertNotIn("disk", caps)
            self.assertEqual(snap.disks, ())

    def test_missing_sensors_degrade(self):
        (self.sys / "class" / "thermal" / "thermal_zone0" / "temp").unlink()
        shutil.rmtree(self.sys / "class" / "power_supply")
        (self.proc / "uptime").unlink()
        b = self._backend()
        caps = b.capabilities()
        self.assertNotIn("thermal", caps)
        self.assertNotIn("battery", caps)
        snap = asyncio.run(b.read())
        self.assertIsNone(snap.battery)
        self.assertEqual(snap.thermals, ())
        self.assertNotIn("uptime", snap.provided)
        self.assertIn("cpu", snap.provided)  # the rest still works

    def test_empty_proc_root(self):
        empty = Path(self.tmp.name) / "nothing"
        empty.mkdir()
        b = LinuxProcMetrics(proc_root=empty, sys_root=empty,
                             disk_mount=self.tmp.name)
        self.assertNotIn("cpu", b.capabilities())
        snap = asyncio.run(b.read())
        self.assertIsNone(snap.cpu)
        self.assertIsNone(snap.memory)


@unittest.skipUnless(os.name == "nt", "win32-only backend")
class WindowsSystemMetricsTests(unittest.TestCase):
    def test_real_numbers(self):
        from edesk.backends.metrics_proc import WindowsSystemMetrics

        b = WindowsSystemMetrics()
        self.assertIn("cpu", b.capabilities())
        self.assertNotIn("thermal", b.capabilities())
        snap = asyncio.run(b.read())
        self.assertEqual(snap.source, "win32")
        self.assertGreaterEqual(snap.cpu.usage_percent, 0.0)  # 首帧＝真预热窗口，闲置机器也可以是 0
        self.assertGreater(snap.memory.total_bytes, 3 * 1024 ** 3)
        self.assertGreater(snap.uptime_seconds, 0.0)
        self.assertEqual(len(snap.disks), 1)
        self.assertGreater(snap.disks[0].total_bytes, 0)
        for name in ("cpu", "memory", "swap", "uptime", "disk"):
            self.assertIn(name, snap.provided)
        # second read still sane (delta window over ~0 s is allowed to be 0)
        snap2 = asyncio.run(b.read())
        self.assertGreaterEqual(snap2.cpu.usage_percent, 0.0)


if __name__ == "__main__":
    unittest.main()
