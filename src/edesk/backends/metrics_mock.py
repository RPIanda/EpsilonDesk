"""Mock metrics backend.

This is a **first-class citizen**, not a test fixture: it is what edesk
runs on a machine with no sensors, what the L2 front-end is developed against,
and what the demo mode shows. It therefore has to look believable.

Standard library only (``math`` / ``random`` / ``time``). The signal model is:

    value(t) = base + sum of sines(t) + Ornstein-Uhlenstein walk(t)

The random walks are mean-reverting and scaled by ``sqrt(dt)``, so two reads a
few milliseconds apart differ only slightly -- no per-frame jitter -- while a
read ten minutes later can be somewhere completely different. Temperature is
driven by the CPU load it is sampled with, so the panels tell one coherent
story instead of three unrelated ones.

Nothing here knows about a specific board: core count, memory size, mount
points and sensor labels are constructor arguments.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Callable

from ..model import (
    BacklightStat,
    BatteryStat,
    CpuStat,
    DiskStat,
    MemStat,
    MetricsSnapshot,
    SwapStat,
    ThermalStat,
)
from .base import METRIC_NAMES, MetricsBackend

if TYPE_CHECKING:  # avoid a hard dependency on the control mock at runtime
    from .control_mock import MockControlBackend

__all__ = ["MockMetricsBackend"]

MIB = 1024 * 1024
GIB = 1024 * MIB

#: Nominal clock used to derive a plausible frequency from the load.
_NOMINAL_FREQ_HZ = 1_600_000_000


def _clamp(value: float, lo: float, hi: float) -> float:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


class MockMetricsBackend(MetricsBackend):
    """Plausible, continuous, deterministic-if-seeded fake metrics."""

    CAPABILITIES = METRIC_NAMES

    def __init__(
        self,
        *,
        seed: int | None = None,
        time_fn: Callable[[], float] = time.time,
        core_count: int = 4,
        total_memory_bytes: int = 2 * GIB,
        total_swap_bytes: int = 512 * MIB,
        mount_points: Sequence[str] = ("/",),
        thermal_labels: Sequence[str] = ("cpu", "board"),
        base_load_percent: float = 14.0,
        load_period_seconds: float = 47.0,
        ambient_celsius: float = 38.0,
        thermal_critical_celsius: float | None = 100.0,
        disk_total_bytes: int = 29 * GIB,
        disk_used_percent: float = 41.0,
        has_battery: bool = True,
        battery_percent: float = 87.0,
        battery_drain_per_hour: float = 4.5,
        backlight_percent: float = 62.0,
        uptime_offset_seconds: float = 7 * 3600.0,
        capabilities: Iterable[str] | None = None,
        control: MockControlBackend | None = None,
    ) -> None:
        if core_count < 1:
            raise ValueError("core_count must be >= 1")
        self._rng = random.Random(seed)
        self._time_fn = time_fn
        self._control = control

        self._core_count = core_count
        self._total_memory = int(total_memory_bytes)
        self._total_swap = int(total_swap_bytes)
        self._mount_points = tuple(mount_points)
        self._thermal_labels = tuple(thermal_labels)
        self._base_load = float(base_load_percent)
        self._load_period = float(load_period_seconds)
        self._ambient = float(ambient_celsius)
        self._critical = thermal_critical_celsius
        self._disk_total = int(disk_total_bytes)
        self._disk_used_percent = float(disk_used_percent)
        self._has_battery = bool(has_battery)
        self._battery = float(battery_percent)
        self._charging = False
        self._battery_drain = float(battery_drain_per_hour)
        self._backlight = float(backlight_percent)
        self._uptime_offset = float(uptime_offset_seconds)

        if capabilities is None:
            self._caps = frozenset(self.CAPABILITIES)
        else:
            self._caps = frozenset(capabilities)
            unknown = self._caps - METRIC_NAMES
            if unknown:
                raise ValueError(f"unknown metric capabilities: {sorted(unknown)}")

        self._t0 = self._time_fn()
        self._last_t = self._t0
        self._walk: dict[str, float] = {}
        self._closed = False

    # -- capability probing ------------------------------------------------

    def capabilities(self) -> set[str]:
        return set(self._caps)

    # -- scenario knobs (a demo can drive the mock like real hardware) ------

    def set_battery(self, percent: float, *, charging: bool = False) -> None:
        self._battery = _clamp(float(percent), 0.0, 100.0)
        self._charging = charging

    def set_backlight(self, percent: float) -> None:
        self._backlight = _clamp(float(percent), 0.0, 100.0)

    # -- lifecycle ---------------------------------------------------------

    async def close(self) -> None:
        self._closed = True
        self._walk.clear()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("MockMetricsBackend is closed")

    # -- sampling ----------------------------------------------------------

    async def read(self) -> MetricsSnapshot:
        self._ensure_open()
        now = self._time_fn()
        dt = now - self._last_t
        if dt < 0.0:  # clock went backwards; ignore instead of exploding
            dt = 0.0
        self._last_t = now
        elapsed = now - self._t0
        caps = self._caps

        cpu = self._sample_cpu(elapsed, dt) if "cpu" in caps else None
        load = cpu.usage_percent if cpu is not None else self._base_load
        memory = self._sample_memory(elapsed, dt) if "memory" in caps else None
        swap = self._sample_swap(memory, dt) if "swap" in caps else None
        disks = self._sample_disks(dt) if "disk" in caps else ()
        thermals = self._sample_thermals(load, elapsed, dt) if "thermal" in caps else ()
        battery = self._sample_battery(dt) if "battery" in caps and self._has_battery else None
        backlight = await self._sample_backlight() if "backlight" in caps else None

        provided = [
            name
            for name, present in (
                ("cpu", cpu is not None),
                ("memory", memory is not None),
                ("swap", swap is not None),
                ("disk", bool(disks)),
                ("thermal", bool(thermals)),
                ("battery", battery is not None),
                ("backlight", backlight is not None),
                ("uptime", True),
            )
            if present and name in caps
        ]

        return MetricsSnapshot(
            timestamp=now,
            cpu=cpu,
            memory=memory,
            swap=swap,
            disks=disks,
            thermals=thermals,
            battery=battery,
            backlight=backlight,
            uptime_seconds=self._uptime_offset + elapsed,
            source="mock",
            provided=tuple(sorted(provided)),
        )
    # -- internal signal generators ---------------------------------------

    def _walk_step(
        self,
        key: str,
        dt: float,
        *,
        theta: float,
        sigma: float,
        lo: float,
        hi: float,
        init: float = 0.0,
    ) -> float:
        """One step of a mean-reverting (Ornstein-Uhlenstein) random walk.

        ``theta`` pulls the value back to zero, ``sigma`` injects noise scaled
        by ``sqrt(dt)`` -- which is what makes small ``dt`` produce small
        changes, i.e. a smooth curve instead of white noise.
        """
        value = self._walk.get(key, init)
        if dt > 0.0:
            value += -theta * value * dt
            value += sigma * math.sqrt(dt) * self._rng.gauss(0.0, 1.0)
        value = _clamp(value, lo, hi)
        self._walk[key] = value
        return value

    def _sample_cpu(self, elapsed: float, dt: float) -> CpuStat:
        phase = 2.0 * math.pi * elapsed / self._load_period
        target = self._base_load
        target += 21.0 * math.sin(phase)
        target += 8.0 * math.sin(2.7 * phase + 1.3)
        target += 4.0 * math.sin(0.37 * phase + 0.4)
        target += self._walk_step("cpu", dt, theta=0.35, sigma=5.0, lo=-24.0, hi=24.0)

        per_core = []
        for index in range(self._core_count):
            spread = 8.0 * math.sin(phase * 1.7 + index * 2.1)
            spread += self._walk_step(
                f"core{index}", dt, theta=1.1, sigma=7.0, lo=-28.0, hi=28.0
            )
            per_core.append(round(_clamp(target + spread, 0.5, 99.5), 2))

        usage = round(sum(per_core) / len(per_core), 2)
        runnable = usage / 100.0 * self._core_count
        ceiling = self._core_count * 4.0
        return CpuStat(
            core_count=self._core_count,
            usage_percent=usage,
            per_core_percent=tuple(per_core),
            load_average_1m=round(
                _clamp(runnable * (1.0 + 0.07 * math.sin(phase * 0.6)), 0.0, ceiling), 2
            ),
            load_average_5m=round(_clamp(runnable * 0.86, 0.0, ceiling), 2),
            load_average_15m=round(_clamp(runnable * 0.74, 0.0, ceiling), 2),
            frequency_hz=int(_NOMINAL_FREQ_HZ * (0.55 + 0.45 * usage / 100.0)),
        )

    def _sample_memory(self, elapsed: float, dt: float) -> MemStat:
        pct = 43.0 + 8.5 * math.sin(2.0 * math.pi * elapsed / 613.0 + 0.7)
        pct += self._walk_step("mem", dt, theta=0.05, sigma=1.1, lo=-7.0, hi=7.0)
        pct = _clamp(pct, 4.0, 96.0)
        used = int(self._total_memory * pct / 100.0)
        available = self._total_memory - used
        return MemStat(
            total_bytes=self._total_memory,
            used_bytes=used,
            available_bytes=available,
            percent=round(used / self._total_memory * 100.0, 2) if self._total_memory else 0.0,
        )

    def _sample_swap(self, memory: MemStat | None, dt: float) -> SwapStat:
        if self._total_swap <= 0:
            return SwapStat(total_bytes=0, used_bytes=0, percent=0.0)
        pressure = 0.0
        if memory is not None:
            pressure = max(0.0, memory.percent - 70.0) / 30.0
        pct = 2.0 + 26.0 * pressure
        pct += self._walk_step("swap", dt, theta=0.03, sigma=0.5, lo=-1.5, hi=4.0)
        pct = _clamp(pct, 0.0, 96.0)
        used = int(self._total_swap * pct / 100.0)
        return SwapStat(
            total_bytes=self._total_swap,
            used_bytes=used,
            percent=round(used / self._total_swap * 100.0, 2),
        )

    def _sample_disks(self, dt: float) -> tuple[DiskStat, ...]:
        result = []
        for mount in self._mount_points:
            drift = self._walk_step(
                f"disk:{mount}", dt, theta=0.002, sigma=0.03, lo=0.0, hi=3.0
            )
            pct = _clamp(self._disk_used_percent + drift, 0.5, 99.0)
            used = int(self._disk_total * pct / 100.0)
            result.append(
                DiskStat(
                    mount_point=mount,
                    total_bytes=self._disk_total,
                    used_bytes=used,
                    available_bytes=self._disk_total - used,
                    percent=round(used / self._disk_total * 100.0, 2),
                    device=None,
                    fstype=None,
                    read_only=False,
                )
            )
        return tuple(result)

    def _sample_thermals(
        self, load: float, elapsed: float, dt: float
    ) -> tuple[ThermalStat, ...]:
        result = []
        for index, label in enumerate(self._thermal_labels):
            gain = 0.42 if index == 0 else 0.22
            temp = self._ambient + gain * load
            temp += 1.6 * math.sin(2.0 * math.pi * elapsed / 911.0)
            temp += self._walk_step(
                f"thermal:{label}", dt, theta=0.25, sigma=1.2, lo=-2.5, hi=6.0
            )
            ceiling = 118.0 if self._critical is None else self._critical - 1.0
            temp = _clamp(temp, self._ambient - 4.0, ceiling)
            result.append(
                ThermalStat(
                    label=label,
                    temperature_celsius=round(temp, 2),
                    critical_celsius=self._critical,
                    source="mock",
                )
            )
        return tuple(result)

    def _sample_battery(self, dt: float) -> BatteryStat:
        if self._charging:
            rate = max(self._battery_drain, 1.0) * 2.0
            self._battery = _clamp(self._battery + rate * dt / 3600.0, 0.0, 100.0)
            percent = round(self._battery, 2)
            return BatteryStat(
                present=True,
                percent=percent,
                charging=True,
                fully_charged=percent >= 100.0,
                time_to_empty_seconds=None,
                time_to_full_seconds=int((100.0 - percent) / rate * 3600.0),
                energy_full_design_wh=60.0,
                charge_cycles=120,
                charge_rate_w=None if percent >= 100.0 else round(rate * 3.6, 2),
            )
        rate = max(self._battery_drain, 0.1)
        self._battery = _clamp(self._battery - rate * dt / 3600.0, 0.0, 100.0)
        percent = round(self._battery, 2)
        return BatteryStat(
            present=True,
            percent=percent,
            charging=False,
            fully_charged=False,
            time_to_empty_seconds=int(percent / rate * 3600.0),
            time_to_full_seconds=None,
            energy_full_design_wh=60.0,
            charge_cycles=120,
            charge_rate_w=None,
        )

    async def _sample_backlight(self) -> BacklightStat:
        """Backlight percent, preferably echoed from a linked control backend.

        The raw scale here is 0 - 255 (a very common sysfs range) while the
        model exposes both the raw value and the normalised percentage, which
        is exactly the mapping a real backend has to do.
        """
        percent = self._backlight
        control = self._control
        if control is not None and control.supports("brightness"):
            try:
                percent = float(await control.get_brightness())
            except RuntimeError:  # control backend already closed: degrade
                percent = self._backlight
        maximum = 255
        raw = int(round(percent / 100.0 * maximum))
        return BacklightStat(
            label="mock-backlight",
            brightness=raw,
            max_brightness=maximum,
            percent=round(raw / maximum * 100.0, 2),
        )