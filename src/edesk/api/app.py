"""L1 service assembly: create_app wires the mechanism layer behind routes.

This is the process's only aiohttp entry point (the routes/ws/listeners
modules import it too, but nothing outside ``api/`` may). The backends are
*injected*: ``create_app`` receives finished instances, so the whole surface
can be driven by mock backends in tests without a network stack, a radio or
systemd in sight -- the symmetric counterpart of "backends never learn
HTTP" (design section 4.1).

Startup semantics follow design section 4.2: anything that failed before
this point already killed the process; from here on every subsystem
degrades, because an unreachable panel would strand the WiFi hotspot.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine
from uuid import uuid4

from aiohttp import web

from .. import __version__
from ..audit import EVENT_PANEL_SHUTDOWN, EVENT_PANEL_STARTUP, AuditLog
from ..auth import LoginGuard
from ..backends.files_fs import FileSurface
from ..bluetooth import build_bluetooth_service
from ..config import EdeskConfig
from ..session import SessionManager
from ..wifi_boot import WifiBootGuard
from . import audio, ws
from .listeners import run_server  # noqa: F401  (re-exported for __main__)
from .middleware import STATE_KEY, log, security_middleware, state_of
from .middleware import error_middleware
from .routes import setup_routes
from .static import setup_static
from .terminal import TerminalManager

__all__ = ["PanelState", "create_app", "supervised"]

_TASK_STARTUP_GRACE = 1.0
_MAX_FAST_CRASHES = 5
_MAX_BACKOFF = 60.0


@dataclass
class PanelState:
    """Everything the routes need, assembled once at startup."""

    config: EdeskConfig
    audit: AuditLog
    sessions: SessionManager
    auth: Any                     # PamAuthBackend | MockAuthBackend
    guard: LoginGuard             # login-failure lockout
    metrics: Any                  # MetricsBackend
    net: Any                      # NetBackend (real or mock)
    ops: Any                      # OpsLinuxBackend
    wifi: Any = None              # NmWifiConfig | None -> write ops answer 501
    bluetooth: Any = None         # BluetoothService | None -> status answers honest absence
    files: Any = None             # FileSurface | None -> /fs surface (whole disk, batch 20)
    boot_guard: WifiBootGuard | None = None
    terminal: Any = None          # TerminalManager | None
    audio: Any = None             # AudioHub | None (PCM FIFO -> /ws/audio)
    started_at: float = field(default_factory=time.time)
    #: 每次进程启动换一个：前端把它存进窗口快照，值变了就是「服务重启/重开机」，
    #: 桌面清空重开；值没变就是刷新，窗口照旧留着（2026-12-05 用户口径）。
    boot_id: str = field(default_factory=lambda: uuid4().hex[:12])
    https_enabled: bool = False
    #: Latest metrics/wifi data for the poll fallback of GET endpoints.
    latest_metrics: dict[str, Any] | None = None
    latest_link: dict[str, Any] | None = None
    #: GuardState.to_dict() of the WiFi boot watchdog, kept fresh via notify.
    guard_status: dict[str, Any] = field(default_factory=dict)
    #: sid -> display summary, maintained by login/middleware; powers the
    #: admin session list at panel scale (a handful of sessions).
    live_sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    heartbeat_file: str = ""      # /run/edesk/heartbeat mtime watchdog
    audit_path: str = ""          # file the /api/v1/audit viewer tails
    #: Setup-AP credentials, resolved once at build time (design 6.1); the
    #: password is write-only -- it never leaves this process via a response.
    ap_ssid: str = ""
    ap_password: str = ""
    ap_active_cache: tuple[float, bool] = (0.0, False)
    tasks: list[asyncio.Task] = field(default_factory=list)


def create_app(
    config: EdeskConfig,
    *,
    audit: AuditLog,
    sessions: SessionManager,
    auth: Any,
    guard: LoginGuard,
    metrics: Any,
    net: Any,
    ops: Any,
    wifi: Any = None,
    bluetooth: Any = None,
    files_backend: Any = None,     # FileSurface | None -> defaults to whole-disk surface
    boot_guard: WifiBootGuard | None = None,
    terminal_backend: Any = None,  # TerminalBackend | None
    heartbeat_file: str = "",
    audit_path: str = "",
    ap_ssid: str = "",
    ap_password: str = "",
) -> web.Application:
    app = web.Application(middlewares=[error_middleware, security_middleware])
    state = PanelState(
        config=config, audit=audit, sessions=sessions, auth=auth, guard=guard,
        metrics=metrics, net=net, ops=ops, wifi=wifi, boot_guard=boot_guard,
        bluetooth=bluetooth or build_bluetooth_service(),
        files=files_backend or FileSurface(),
        heartbeat_file=heartbeat_file, audit_path=audit_path,
        ap_ssid=ap_ssid, ap_password=ap_password,
    )
    if terminal_backend is not None:
        state.terminal = TerminalManager(
            backend=terminal_backend, config=config.terminal, audit=audit,
            publisher=lambda payload, only_sid=None: ws.publish(app, payload, only_sid=only_sid),
        )
    state.audio = audio.AudioHub(config.audio)
    app[STATE_KEY] = state
    setup_routes(app)
    ws.setup(app)
    audio.setup(app, state.audio)
    setup_static(app)
    app.on_startup.append(_on_startup)
    app.on_shutdown.append(_on_shutdown)
    return app


async def _on_startup(app: web.Application) -> None:
    state = state_of(app)
    loop = asyncio.get_running_loop()
    if state.audio is not None:
        state.audio.start()
    state.audit.record(
        EVENT_PANEL_STARTUP,
        detail={
            "version": __version__,
            "http_port": state.config.server.http_port,
            "https_port": state.config.server.https_port,
            "https": state.https_enabled,
            "wifi_guard": state.config.wifi.enabled and state.boot_guard is not None,
            "terminal": state.terminal is not None,
            "audio_fifo": bool(state.audio and state.audio.available),
        },
    )
    state.tasks.append(
        loop.create_task(supervised("metrics", lambda: _metrics_loop(app)),
                         name="ed-metrics")
    )
    if state.boot_guard is not None:
        guard = state.boot_guard
        loop_task = loop.create_task(
            supervised("wifi-guard", lambda: _guard_run(app, guard)),
            name="ed-wifi-guard",
        )
        state.tasks.append(loop_task)
    if state.terminal is not None:
        state.tasks.append(
            loop.create_task(supervised("terminal-sweep", lambda: _terminal_sweep(app)),
                             name="ed-terminal-sweep")
        )


async def _on_shutdown(app: web.Application) -> None:
    state = state_of(app)
    for task in state.tasks:
        task.cancel()
    await asyncio.gather(*state.tasks, return_exceptions=True)
    state.tasks.clear()
    if state.boot_guard is not None:
        state.boot_guard.stop()
    if state.terminal is not None:
        state.terminal.close_all()
    if state.audio is not None:
        await state.audio.close()
    await ws.drain(app, reason="panel-shutdown")
    state.audit.record(EVENT_PANEL_SHUTDOWN,
                       detail={"uptime_seconds": round(time.time() - state.started_at, 1)})
    state.audit.stop()
    state.sessions.close()
    state.guard.close()
    for backend in (state.metrics, state.net, state.wifi, state.ops):
        try:
            if backend is not None:
                await backend.close()
        except Exception:  # noqa: BLE001 -- shutdown must not raise
            log.exception("backend close failed")


# ---------------------------------------------------------------------------
# Supervised background tasks (design section 4.3)
# ---------------------------------------------------------------------------


async def supervised(
    name: str,
    factory: Callable[[], Coroutine[Any, Any, None]],
    *,
    max_backoff: float = _MAX_BACKOFF,
) -> None:
    """Restart ``factory()`` on crash with 1s/2s/4s... backoff; five crashes
    inside one second each means the process is half-dead -- SIGTERM self and
    let systemd's Restart=on-failure bring a clean one up."""
    backoff = 1.0
    stamps: deque[float] = deque(maxlen=_MAX_FAST_CRASHES)
    while True:
        try:
            await factory()
            log.info("task %s finished", name)
            return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            now = time.monotonic()
            stamps.append(now)
            log.exception("task %s crashed; restart in %.0fs", name, backoff)
            if len(stamps) == _MAX_FAST_CRASHES and now - stamps[0] < 1.0:
                log.error("task %s crash-looping; terminating process for systemd", name)
                os.kill(os.getpid(), signal.SIGTERM)
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, max_backoff)


async def _guard_run(app: web.Application, guard: WifiBootGuard) -> None:
    """Drive the watchdog; its notify hook mirrors every event into the app
    so /wifi/status and the WS feed see each phase transition."""
    state = state_of(app)

    async def notify(event: str, detail: dict) -> None:
        snapshot = guard.state.to_dict()
        previous = state.guard_status.get("phase")
        state.guard_status = snapshot
        state.audit.record(
            "system.wifi.boot_guard_phase",
            resource="wifi-boot-guard",
            detail={"event": event, "from": previous, **detail},
        )
        await ws.publish(app, {"type": "wifi-guard", "guard": snapshot})

    guard.set_notify(notify)
    state.guard_status = guard.state.to_dict()
    await guard.run()


async def _metrics_loop(app: web.Application) -> None:
    """1 Hz sample -> WS broadcast; link/wifi re-read every fifth beat so the
    island's Wi-Fi slot stays honest without spawning nmcli per second."""
    state = state_of(app)
    interval = state.config.server.metrics_interval_seconds
    tick = 0
    while True:
        started = time.monotonic()
        try:
            snapshot = await state.metrics.read()
            state.latest_metrics = snapshot.to_dict()
            await ws.publish(app, {"type": "metrics", "metrics": state.latest_metrics})
        except Exception:  # noqa: BLE001 -- one bad sample must not kill the loop
            log.exception("metrics sample failed")
        if tick % 5 == 0:
            await _refresh_link(app)
        tick += 1
        if state.heartbeat_file:
            try:
                os.utime(state.heartbeat_file, None)
            except OSError:
                pass  # missing file = non-systemd dev box; watchdog off
        delay = max(0.0, interval - (time.monotonic() - started))
        await asyncio.sleep(delay)


async def _refresh_link(app: web.Application) -> None:
    state = state_of(app)
    try:
        link = await state.net.wireless_link()
    except Exception as exc:  # noqa: BLE001 -- degrade to "unknown", keep serving
        log.warning("wireless link read failed: %s", exc)
        return
    payload = link.to_dict() if link is not None else None
    if payload != state.latest_link:
        state.latest_link = payload
        await ws.publish(app, {"type": "wifi", "link": payload})


async def _terminal_sweep(app: web.Application) -> None:
    """1 Hz ticker for terminal sessions."""
    state = state_of(app)
    while True:
        try:
            if state.terminal is not None:
                await state.terminal.sweep()
        except Exception:  # noqa: BLE001
            log.exception("terminal sweep failed")
        await asyncio.sleep(1.0)
