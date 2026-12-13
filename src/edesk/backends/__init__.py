"""Pluggable L0 backends.

``base`` holds the abstract interfaces. Every other module in this package is
one concrete implementation. The mock backends and the WebKitGTK renderer
exist so far; the real sysfs / ALSA-or-PipeWire / wireless / PTY ones wait on
field research, and they will land as sibling modules **without changing a
single signature in ``base``** -- that is the whole point of the layer.

Mock backends are first-class citizens, not test props: they are what edesk
runs on hardware with no sensors, what the front end is developed against, and
what demo mode shows.
"""

from __future__ import annotations

from .base import (
    CONTROL_NAMES,
    METRIC_NAMES,
    NET_NAMES,
    POWER_ACTIONS,
    RENDERER_NAMES,
    TERMINAL_NAMES,
    ControlBackend,
    MetricsBackend,
    NetBackend,
    OutputCallback,
    RendererBackend,
    TerminalBackend,
    TerminalSession,
)
from .control_mock import ControlCall, MockControlBackend
from .metrics_mock import MockMetricsBackend
from .net_mock import MockNetBackend
from .terminal_exec import ExecTerminalBackend, ExecTerminalSession
from .terminal_mock import MockTerminalBackend
from .net_nm import (
    HOTSPOT_PROFILE,
    NmError,
    NmNetBackend,
    NmWifiConfig,
    WifiNetwork,
    WifiProfile,
    clean_ssid,
    validate_token,
)
from .renderer_webkitgtk import (
    BACKEND_NAME as WEBKITGTK_BACKEND_NAME,
    LEGACY_BACKEND_ALIASES,
    RENDERER_BACKEND_NAMES,
    SANDBOX_ENV_VAR,
    WebKitGtkAvailability,
    WebKitGtkRendererBackend,
    canonicalise_renderer_backend,
    probe_webkitgtk,
)

__all__ = [
    "CONTROL_NAMES",
    "HOTSPOT_PROFILE",
    "LEGACY_BACKEND_ALIASES",
    "METRIC_NAMES",
    "NET_NAMES",
    "POWER_ACTIONS",
    "RENDERER_BACKEND_NAMES",
    "RENDERER_NAMES",
    "SANDBOX_ENV_VAR",
    "TERMINAL_NAMES",
    "WEBKITGTK_BACKEND_NAME",
    "ControlBackend",
    "ControlCall",
    "ExecTerminalBackend",
    "ExecTerminalSession",
    "MetricsBackend",
    "MockControlBackend",
    "MockMetricsBackend",
    "MockNetBackend",
    "MockTerminalBackend",
    "NetBackend",
    "OutputCallback",
    "RendererBackend",
    "TerminalBackend",
    "TerminalSession",
    "WebKitGtkAvailability",
    "WebKitGtkRendererBackend",
    "canonicalise_renderer_backend",
    "probe_webkitgtk",
]