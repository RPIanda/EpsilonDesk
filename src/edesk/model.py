"""Data models shared by L0 (hardware abstraction) and L1 (service layer).

Design constraints (part of the approved architecture, do not change):

* Standard library ``dataclasses`` only. **Pydantic is explicitly rejected**:
  target devices have 512 MB - 4 GB RAM and we refuse to pay for a validator
  runtime plus a third-party dependency.
* Every model degrades to plain ``dict`` / ``list`` / scalars via
  :meth:`to_dict`, so L1 can ``json.dumps`` it straight to the renderers.
  Renderers are **separate processes** talking over URL + WebSocket only;
  a Python object is never handed to them through a language binding.
* Field names carry **no device-specific or distro-specific detail** (no
  ``wlan0``, no ``thermal_zone0``, no ``amixer``). Normalising that is the
  backend's job, which keeps these signatures stable when the real sysfs /
  pipewire / netplan backends are filled in later.
* Missing means degraded: hardware that cannot be probed yields ``None`` or an
  empty tuple, and callers decide what to render from
  :attr:`MetricsSnapshot.provided` plus ``backend.capabilities()``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any

__all__ = [
    "BacklightStat",
    "BatteryStat",
    "CpuStat",
    "DiskStat",
    "MemStat",
    "MetricsSnapshot",
    "RendererHealth",
    "SwapStat",
    "SystemInfo",
    "TerminalChunk",
    "TerminalInfo",
    "ThermalStat",
    "VolumeState",
    "WirelessLink",
]


def _to_plain(value: Any) -> Any:
    """Recursively convert a model value into a JSON-friendly structure.

    ``NaN`` / ``+inf`` / ``-inf`` are illegal in JSON, so they are normalised to
    ``None`` instead of breaking ``JSON.parse`` on the renderer side.
    """
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _to_plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_to_plain(v) for v in value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class _Serializable:
    """Adds a hand-written ``to_dict()`` to every model dataclass."""

    __slots__ = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a plain ``dict`` that :func:`json.dumps` can serialise."""
        if not is_dataclass(self):
            raise TypeError(f"{type(self).__name__} is not a dataclass")
        return {f.name: _to_plain(getattr(self, f.name)) for f in fields(self)}


# ---------------------------------------------------------------------------
# Metric models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class CpuStat(_Serializable):
    """CPU summary for one sampling window."""

    core_count: int = 0
    #: Aggregate busy percentage, 0.0 - 100.0.
    usage_percent: float = 0.0
    per_core_percent: tuple[float, ...] = ()
    load_average_1m: float = 0.0
    load_average_5m: float = 0.0
    load_average_15m: float = 0.0
    #: Clock frequency in Hz. Many SBCs cannot report it: keep ``None``,
    #: never fabricate a number.
    frequency_hz: int | None = None


@dataclass(slots=True)
class MemStat(_Serializable):
    """Physical memory. Bytes everywhere, ``percent`` is 0.0 - 100.0."""

    total_bytes: int = 0
    used_bytes: int = 0
    available_bytes: int = 0
    percent: float = 0.0


@dataclass(slots=True)
class SwapStat(_Serializable):
    """Swap area. A swapless device reports ``total_bytes == 0``."""

    total_bytes: int = 0
    used_bytes: int = 0
    percent: float = 0.0


@dataclass(slots=True)
class DiskStat(_Serializable):
    """Usage of one mount point."""

    mount_point: str = "/"
    total_bytes: int = 0
    used_bytes: int = 0
    available_bytes: int = 0
    percent: float = 0.0
    #: Backend-specific label (block device name, ...), display/debug only.
    device: str | None = None
    fstype: str | None = None
    read_only: bool = False


@dataclass(slots=True)
class ThermalStat(_Serializable):
    """One temperature sensor reading.

    ``label`` is normalised by the backend and is *not* guaranteed to equal the
    sysfs directory name -- that mapping stays inside the backend.
    """

    label: str = "cpu"
    temperature_celsius: float = 0.0
    critical_celsius: float | None = None
    #: Provenance (e.g. a hwmon node name), debug only, may be ``None``.
    source: str | None = None


@dataclass(slots=True)
class BatteryStat(_Serializable):
    """Battery state.

    Desktops and battery-less boards are reported by the backend as
    ``battery=None`` on the snapshot rather than ``present=False``.
    """

    present: bool = True
    percent: float = 0.0
    charging: bool = False
    #: True only when the OS reports the battery as full (sysfs status "Full").
    fully_charged: bool = False
    #: Seconds until empty / until full; ``None`` when the kernel says nothing.
    time_to_empty_seconds: int | None = None
    time_to_full_seconds: int | None = None
    #: Design capacity in Wh, charge cycle count and charge power in W;
    #: ``None`` when the kernel/OS does not expose them.
    energy_full_design_wh: float | None = None
    charge_cycles: int | None = None
    charge_rate_w: float | None = None


@dataclass(slots=True)
class BacklightStat(_Serializable):
    """Backlight state.

    ``brightness`` keeps the backend's raw scale, ``percent`` is the normalised
    0 - 100 value the UI should use.
    """

    label: str = "backlight"
    brightness: int = 0
    max_brightness: int = 100
    percent: float = 0.0

@dataclass(slots=True)
class MetricsSnapshot(_Serializable):
    """Result of one collection round.

    Any sub-block may be ``None`` / empty: that is exactly the
    "capabilities are probeable, absence degrades gracefully" contract.
    Callers inspect :attr:`provided` (or the backend's ``capabilities()``)
    before deciding what to render.
    """

    #: Sampling instant, UNIX epoch seconds.
    timestamp: float = 0.0
    cpu: CpuStat | None = None
    memory: MemStat | None = None
    swap: SwapStat | None = None
    disks: tuple[DiskStat, ...] = ()
    thermals: tuple[ThermalStat, ...] = ()
    battery: BatteryStat | None = None
    backlight: BacklightStat | None = None
    uptime_seconds: float = 0.0
    #: Name of the backend that produced this snapshot (``mock``, ``sysfs``,
    #: ...) so the UI can label the data source honestly.
    source: str = "unknown"
    #: Metric names actually present here; values come from
    #: :data:`edesk.backends.base.METRIC_NAMES`.
    provided: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Control / network / terminal / renderer models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VolumeState(_Serializable):
    """Audio output state. ``volume`` is the normalised 0 - 100 integer scale."""

    volume: int = 0
    muted: bool = False
    #: Human readable output name; ``None`` when the backend cannot tell.
    label: str | None = None
    min_volume: int = 0
    max_volume: int = 100


@dataclass(slots=True)
class WirelessLink(_Serializable):
    """Read-only snapshot of the wireless link.

    Configuring Wi-Fi is out of scope for this layer (it belongs to
    netplan / wpa and the interface is still pending field research), so this
    model only answers "what are we connected to, and how strong is it".
    When ``connected`` is false, ``ssid`` / ``rssi_dbm`` / ``frequency_mhz``
    are expected to be ``None``.
    """

    connected: bool = False
    ssid: str | None = None
    rssi_dbm: int | None = None
    frequency_mhz: float | None = None
    #: 0 - 100 value derived from RSSI, display only.
    quality_percent: float | None = None
    security: str | None = None
    #: Interface name is discovered at runtime by the backend; it is data,
    #: never part of a signature.
    interface_name: str | None = None


@dataclass(slots=True)
class RendererHealth(_Serializable):
    """Health of the L3 local renderer process.

    On a headless server the whole layer can be switched off, in which case
    ``alive`` is false and ``last_error`` explains why.
    """

    alive: bool = False
    #: Backend identifier (``mock``, ``webkitgtk``, ``native-lvgl``, ...).
    backend: str = ""
    url: str | None = None
    pid: int | None = None
    #: When this health check ran, UNIX epoch seconds.
    checked_at: float = 0.0
    restart_count: int = 0
    last_error: str | None = None


@dataclass(slots=True)
class SystemInfo(_Serializable):
    """Static system facts, collected once at L1 start-up."""

    hostname: str = ""
    kernel_release: str = ""
    os_pretty_name: str = ""
    architecture: str = ""
    python_version: str = ""
    edesk_version: str = ""
    cpu_core_count: int | None = None
    memory_total_bytes: int | None = None
    uptime_seconds: float | None = None


@dataclass(slots=True)
class TerminalChunk(_Serializable):
    """A chunk of terminal output.

    Deliberately "a chunk of text" and not "a line": PTY read boundaries have
    nothing to do with line boundaries, and splitting on newlines would shred
    ANSI escape sequences.
    """

    data: str = ""
    timestamp: float = 0.0
    #: Session identifier assigned by the backend; L1 uses it to route output
    #: to the right WebSocket connection.
    session_id: str = ""
    #: Exit code once the session has ended, otherwise ``None``.
    exit_code: int | None = None


@dataclass(slots=True)
class TerminalInfo(_Serializable):
    """Read-only description of a terminal session."""

    session_id: str = ""
    cols: int = 80
    rows: int = 24
    alive: bool = False
    scrollback_limit: int = 0
    #: Resolved shell, filled in by the backend (empty config means "probe").
    shell: str | None = None
    started_at: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)