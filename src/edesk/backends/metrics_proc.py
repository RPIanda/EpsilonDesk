"""L2 real metrics: /proc + sysfs on Linux, Win32 API on the Windows dev box.

Honesty rule (red line): a number the OS cannot answer stays ``None`` /
absent from ``provided`` -- never invented. This is why MockMetricsBackend
must remain opt-in: the panel used to ship mock numbers everywhere
(``__main__`` never got its P1-T5 real backend); these classes close that gap.

LinuxProcMetrics reads:
  /proc/stat            cpu busy% (delta between successive reads) + per-core
  /proc/loadavg         1/5/15 m load
  /proc/meminfo         memory + swap
  /proc/uptime          uptime
  /proc/mounts + statvfs  the filesystem under "/"
  /sys/class/thermal/thermal_zone*/   temperatures (milli-°C)
  /sys/class/power_supply/BAT*/       battery (capacity/status/energy)
  /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq  (optional)

WindowsSystemMetrics (dev box only, ctypes, no deps):
  GlobalMemoryStatusEx   memory + page-file-as-swap
  GetSystemTimes         cpu busy% (delta between reads)
  GetTickCount64         uptime
  GetDiskFreeSpaceExW    the C: volume
  GetSystemPowerStatus   battery (laptops only)

CPU usage is a *window* between two read() calls. The first read pays one
short warm-up window (``_CPU_WARMUP_S``) so the panel never shows a 0% the
machine did not earn; later reads carry the gap between frames.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import time
from pathlib import Path

from ..model import (
    BatteryStat,
    CpuStat,
    DiskStat,
    MemStat,
    MetricsSnapshot,
    SwapStat,
    ThermalStat,
)
from .base import MetricsBackend

__all__ = ["LinuxProcMetrics", "WindowsSystemMetrics"]

_GIB = 1024 ** 3
#: 首帧 CPU 窗口的预热时长（秒）：见模块顶部的 honesty rule。
_CPU_WARMUP_S = 0.12


def _clamp_pct(x: float) -> float:
    return round(max(0.0, min(100.0, x)), 1)


# ---------------------------------------------------------------------------
# Pure parsers (unit-testable on any OS against fixture text)
# ---------------------------------------------------------------------------

def parse_stat(text: str) -> tuple[tuple[int, ...], list[tuple[int, ...]]]:
    """/proc/stat -> (aggregate cpu row, per-core rows) as raw jiffies tuples.

    Only the first eight fields matter (user nice system idle iowait irq
    softirq steal); short rows pad with zero.
    """
    agg: tuple[int, ...] = ()
    cores: list[tuple[int, ...]] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "cpu":
            agg = _pad8(parts[1:9])
        elif parts[0].startswith("cpu") and parts[0][3:].isdigit():
            cores.append(_pad8(parts[1:9]))
    return agg, cores


def _pad8(fields: list[str]) -> tuple[int, ...]:
    values = tuple(int(v) for v in fields)
    return values + (0,) * (8 - len(values))


def stat_busy_percent(prev: tuple[int, ...], cur: tuple[int, ...]) -> float:
    """Busy % between two jiffies rows: idle = idle+iowait, rest = busy."""
    if len(prev) < 4 or len(cur) < 4 or cur == prev:
        return 0.0
    d = [c - p for c, p in zip(cur, prev)]
    idle = d[3] + (d[4] if len(d) > 4 else 0)
    total = sum(d)
    if total <= 0:
        return 0.0
    return _clamp_pct((total - idle) / total * 100.0)


def parse_meminfo(text: str) -> dict[str, int]:
    """/proc/meminfo -> {key: bytes} (source values are kB)."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        fields = rest.split()
        if fields:
            out[key.strip()] = int(fields[0]) * 1024
    return out


def memstat_from_meminfo(m: dict[str, int]) -> tuple[MemStat | None, SwapStat | None]:
    total = m.get("MemTotal", 0)
    mem = None
    if total:
        avail = m.get("MemAvailable", m.get("MemFree", 0))
        used = total - avail
        mem = MemStat(
            total_bytes=total,
            used_bytes=used,
            available_bytes=avail,
            percent=_clamp_pct(used / total * 100.0),
        )
    swap_total = m.get("SwapTotal", 0)
    swap = None
    if swap_total:
        swap_free = m.get("SwapFree", 0)
        swap_used = swap_total - swap_free
        swap = SwapStat(
            total_bytes=swap_total,
            used_bytes=swap_used,
            percent=_clamp_pct(swap_used / swap_total * 100.0),
        )
    elif "SwapTotal" in m:      # swapless device: an honest zero, not absence
        swap = SwapStat()
    return mem, swap


def parse_loadavg(text: str) -> tuple[float, float, float]:
    a = (text.split() + ["0", "0", "0"])[:3]
    return float(a[0]), float(a[1]), float(a[2])


# ---------------------------------------------------------------------------
# Linux: /proc + /sys
# ---------------------------------------------------------------------------

class LinuxProcMetrics(MetricsBackend):
    """Real sysfs/procfs collector. Roots are injectable for tests."""

    def __init__(
        self,
        proc_root: Path | str = "/proc",
        sys_root: Path | str = "/sys",
        disk_mount: str = "/",
    ) -> None:
        self._proc = Path(proc_root)
        self._sys = Path(sys_root)
        self._mount = disk_mount
        self._prev: tuple[int, ...] | None = None
        self._prev_cores: list[tuple[int, ...]] = []
        caps = set()
        if (self._proc / "stat").is_file():
            caps |= {"cpu", "uptime"}
        if (self._proc / "meminfo").is_file():
            caps |= {"memory", "swap"}
        if hasattr(os, "statvfs"):
            caps.add("disk")
        if any(self._thermal_zones()):
            caps.add("thermal")
        if any(self._batteries()):
            caps.add("battery")
        self._caps = frozenset(caps)

    def capabilities(self) -> set[str]:
        return set(self._caps)

    # -- helpers ----------------------------------------------------------

    def _read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8", errors="replace")

    def _read_number(self, path: Path) -> float | None:
        try:
            return float(self._read(path).strip())
        except (OSError, ValueError):
            return None

    def _thermal_zones(self):
        base = self._sys / "class" / "thermal"
        if base.is_dir():
            for zone in sorted(base.glob("thermal_zone*")):
                if (zone / "temp").is_file():
                    yield zone

    def _batteries(self):
        base = self._sys / "class" / "power_supply"
        if base.is_dir():
            for bat in sorted(base.glob("BAT*")):
                if (bat / "capacity").is_file():
                    yield bat

    def _disk(self) -> DiskStat | None:
        try:
            st = os.statvfs(self._mount)
        except (OSError, AttributeError):
            return None
        total = st.f_blocks * st.f_frsize
        if not total:
            return None
        avail = st.f_bavail * st.f_frsize
        used = (st.f_blocks - st.f_bfree) * st.f_frsize
        fstype = None
        try:  # best-effort label for the mount we measured
            for line in self._read(self._proc / "mounts").splitlines():
                f = line.split()
                if len(f) >= 3 and f[1] == self._mount:
                    fstype = f[2]
                    break
        except OSError:
            pass
        return DiskStat(
            mount_point=self._mount,
            total_bytes=total,
            used_bytes=used,
            available_bytes=avail,
            # 分母取「用 + 可用」而不是 f_blocks：ext4 默认给 root 预留 5%，拿 total
            # 当分母，屏上的百分比就永远比用户敲 `df -h` 看到的小一截，读起来像假数
            #（2026-12-04 用户点名「磁盘数据不真实」）。这一口径与 df/`statvfs` 一致。
            percent=_clamp_pct(used / (used + avail) * 100.0) if used + avail else 0.0,
            fstype=fstype,
            read_only=bool(st.f_flag & os.ST_RDONLY) if hasattr(os, "ST_RDONLY") else False,
        )

    # -- the contract ------------------------------------------------------

    async def read(self) -> MetricsSnapshot:
        provided: list[str] = []
        cpu = None
        mem = swap = None
        battery = None
        thermals: tuple[ThermalStat, ...] = ()
        disks: tuple[DiskStat, ...] = ()
        uptime = 0.0

        try:
            agg, cores = parse_stat(self._read(self._proc / "stat"))
            if self._prev is None:
                # 占用率是「两次读数之间」的窗口。首帧没有窗口，硬写 0.0 等于让屏上
                # 出现机器从未挣来的读数（2026-12-04 用户「数据其实都不真实」）。
                # 付一次 120ms 预热（只在服务启动后第一帧），比整秒空行更实在。
                await asyncio.sleep(_CPU_WARMUP_S)
                prev_agg, prev_cores = agg, cores
                agg, cores = parse_stat(self._read(self._proc / "stat"))
            else:
                prev_agg, prev_cores = self._prev, self._prev_cores
            usage = stat_busy_percent(prev_agg, agg)
            per_core = tuple(
                stat_busy_percent(p, c) if len(p) == len(c) else 0.0
                for p, c in zip(prev_cores, cores)
            )
            self._prev, self._prev_cores = agg, cores
            load1 = load5 = load15 = 0.0
            try:
                load1, load5, load15 = parse_loadavg(self._read(self._proc / "loadavg"))
            except OSError:
                pass
            freq = None
            try:
                freq = int(self._read(
                    self._sys / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"
                ).strip()) * 1000
            except (OSError, ValueError):
                pass
            cpu = CpuStat(
                core_count=len(cores) or (os.cpu_count() or 0),
                usage_percent=usage,
                per_core_percent=per_core,
                load_average_1m=load1,
                load_average_5m=load5,
                load_average_15m=load15,
                frequency_hz=freq,
            )
            provided.append("cpu")
        except OSError:
            pass

        try:
            uptime = float(self._read(self._proc / "uptime").split()[0])
            provided.append("uptime")
        except (OSError, ValueError, IndexError):
            pass

        try:
            mem, swap = memstat_from_meminfo(parse_meminfo(self._read(self._proc / "meminfo")))
            if mem:
                provided.append("memory")
            if swap:
                provided.append("swap")
        except OSError:
            pass

        disks = tuple(d for d in (self._disk(),) if d)
        if disks:
            provided.append("disk")

        for zone in self._thermal_zones():
            try:
                milli = int(self._read(zone / "temp").strip())
            except (OSError, ValueError):
                continue
            label = "cpu"
            try:
                label = self._read(zone / "type").strip().lower() or "cpu"
            except OSError:
                pass
            thermals += (ThermalStat(label=label, temperature_celsius=milli / 1000.0,
                                     source=zone.name),)
        if thermals:
            provided.append("thermal")

        for bat in self._batteries():
            try:
                percent = float(self._read(bat / "capacity").strip())
            except (OSError, ValueError):
                continue
            status = ""
            try:
                status = self._read(bat / "status").strip()
            except OSError:
                pass
            charging = status.lower() in ("charging", "full", "not charging") and status.lower() != "discharging"
            fully_charged = status.lower() == "full"
            empty = full = None
            rate_w = None
            power_now = self._read_number(bat / "power_now")
            energy_now = self._read_number(bat / "energy_now")
            if power_now and power_now > 0:
                # power_now + energy_(now|full) -> seconds, if the kernel says
                if status.lower() == "discharging" and energy_now is not None:
                    empty = int(energy_now / power_now * 3600)
                elif energy_now is not None:
                    energy_full = self._read_number(bat / "energy_full")
                    if energy_full is not None:
                        full = max(0, int((energy_full - energy_now) / power_now * 3600))
                if status.lower() == "charging":
                    rate_w = power_now / 1_000_000.0
            else:
                # Fallback for batteries that expose current_now + voltage_now instead.
                current_now = self._read_number(bat / "current_now")
                voltage_now = self._read_number(bat / "voltage_now")
                if status.lower() == "charging" and current_now and voltage_now and current_now > 0 and voltage_now > 0:
                    rate_w = current_now * voltage_now / 1_000_000_000_000.0
            design_wh = None
            design_uj = self._read_number(bat / "energy_full_design")
            if design_uj is not None and design_uj > 0:
                design_wh = round(design_uj / 1_000_000.0, 2)
            else:
                charge_design = self._read_number(bat / "charge_full_design")
                voltage_min = self._read_number(bat / "voltage_min_design")
                if charge_design and voltage_min and charge_design > 0 and voltage_min > 0:
                    design_wh = round(charge_design * voltage_min / 1_000_000_000_000.0, 2)
            cycles_raw = self._read_number(bat / "cycle_count")
            charge_cycles = int(cycles_raw) if cycles_raw is not None and cycles_raw >= 0 else None
            battery = BatteryStat(
                present=True, percent=percent, charging=charging,
                fully_charged=fully_charged,
                time_to_empty_seconds=empty, time_to_full_seconds=full,
                energy_full_design_wh=design_wh, charge_cycles=charge_cycles,
                charge_rate_w=round(rate_w, 2) if rate_w is not None else None,
            )
            provided.append("battery")
            break

        return MetricsSnapshot(
            timestamp=time.time(),
            cpu=cpu, memory=mem, swap=swap, disks=disks,
            thermals=thermals, battery=battery, uptime_seconds=uptime,
            source="proc",
            provided=tuple(sorted(provided)),
        )


# ---------------------------------------------------------------------------
# Windows dev box: kernel32 via ctypes
# ---------------------------------------------------------------------------

class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _ft_to_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


class WindowsSystemMetrics(MetricsBackend):
    """Real numbers from kernel32 so the dev box shows its own machine.

    Dev-only surface: production targets are Linux desktops. Thermal sensors
    have no stable plain Win32 API, so 'thermal' is honestly absent here.
    """

    def __init__(self) -> None:
        if os.name != "nt":  # pragma: no cover -- guard against mis-wiring
            raise RuntimeError("WindowsSystemMetrics is win32-only")
        self._k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        self._prev_times: tuple[int, int, int] | None = None
        self._caps = {"cpu", "memory", "swap", "disk", "uptime"}
        status = _SYSTEM_POWER_STATUS()
        if self._k32.GetSystemPowerStatus(ctypes.byref(status)) and status.BatteryFlag != 128:
            self._caps.add("battery")

    def capabilities(self) -> set[str]:
        return set(self._caps)

    async def read(self) -> MetricsSnapshot:
        provided: list[str] = []
        snap = MetricsSnapshot(timestamp=time.time(), source="win32")

        ms = _MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if self._k32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            total, avail = ms.ullTotalPhys, ms.ullAvailPhys
            used = total - avail
            snap.memory = MemStat(
                total_bytes=total, used_bytes=used, available_bytes=avail,
                percent=_clamp_pct(used / total * 100.0) if total else 0.0,
            )
            provided.append("memory")
            # Page file carries the swap role. Windows counts phys+pagefile
            # together in the "page file" totals, so subtract to isolate it.
            swap_total = max(0, ms.ullTotalPageFile - total)
            swap_used = max(0, (ms.ullTotalPageFile - ms.ullAvailPageFile) - used)
            snap.swap = SwapStat(
                total_bytes=swap_total, used_bytes=swap_used,
                percent=_clamp_pct(swap_used / swap_total * 100.0) if swap_total else 0.0,
            )
            provided.append("swap")

        idle, kern, user = _FILETIME(), _FILETIME(), _FILETIME()
        if self._k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
            cur = (_ft_to_int(idle), _ft_to_int(kern), _ft_to_int(user))
            prev = self._prev_times
            if prev is None:
                # 首帧没有窗口，同 Linux 侧：预热一次，不硬写机器没挣来的 0.0。
                await asyncio.sleep(_CPU_WARMUP_S)
                idle2, kern2, user2 = _FILETIME(), _FILETIME(), _FILETIME()
                if self._k32.GetSystemTimes(
                    ctypes.byref(idle2), ctypes.byref(kern2), ctypes.byref(user2),
                ):
                    prev = cur
                    cur = (_ft_to_int(idle2), _ft_to_int(kern2), _ft_to_int(user2))
            usage = 0.0
            if prev:
                d_idle = cur[0] - prev[0]
                d_total = (cur[1] - prev[1]) + (cur[2] - prev[2])
                if d_total > 0:
                    usage = _clamp_pct((d_total - d_idle) / d_total * 100.0)
            self._prev_times = cur
            snap.cpu = CpuStat(core_count=os.cpu_count() or 0, usage_percent=usage)
            provided.append("cpu")

        snap.uptime_seconds = self._k32.GetTickCount64() / 1000.0
        provided.append("uptime")

        free_avail = ctypes.c_ulonglong()
        free_total = ctypes.c_ulonglong()
        total_bytes = ctypes.c_ulonglong()
        root = os.environ.get("SystemDrive", "C:") + "\\"
        if self._k32.GetDiskFreeSpaceExW(root, ctypes.byref(free_avail),
                                         ctypes.byref(total_bytes), ctypes.byref(free_total)):
            total = total_bytes.value
            used = total - free_total.value
            snap.disks = (DiskStat(
                mount_point=root, total_bytes=total, used_bytes=used,
                available_bytes=free_avail.value,
                percent=_clamp_pct(used / total * 100.0) if total else 0.0,
            ),)
            provided.append("disk")

        status = _SYSTEM_POWER_STATUS()
        if "battery" in self._caps and self._k32.GetSystemPowerStatus(ctypes.byref(status)):
            pct = float(status.BatteryLifePercent)
            if pct <= 100:
                life = status.BatteryLifeTime
                snap.battery = BatteryStat(
                    present=True,
                    percent=pct,
                    charging=bool(status.ACLineStatus & 1) or bool(status.BatteryFlag & 8),
                    fully_charged=bool(status.ACLineStatus & 1) and pct >= 100,
                    time_to_empty_seconds=life if life != 0xFFFFFFFF else None,
                )
                provided.append("battery")

        snap.provided = tuple(sorted(provided))
        return snap
