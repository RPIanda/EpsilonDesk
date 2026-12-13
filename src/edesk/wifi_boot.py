"""Boot WiFi watchdog: "connected within 120 s, else open a setup hotspot".

Design: ``docs/specs/2026-09-18-edesk-boot-wifi-backend.md`` section 3.4.

The guard is pure asyncio logic with **everything behavioural injected** --
link probe, hotspot up/down, clock, sleeper, notifier -- so the whole state
machine is unit-testable with a fake clock (red line: no real ``time.sleep``
in tests) and without a network stack.

Timeline (deadline = 120 s by default, monotonic clock so NTP steps cannot
shorten or lengthen it):

    BOOT_WAIT ──┬── probe says connected ──────────────▶ ONLINE   (retire)
                ├── no saved networks at all ──────────▶ HOTSPOT_UP (skip wait)
                └── deadline reached ──────────────────▶ HOTSPOT_UP
    HOTSPOT_UP ── hotspot opened ───────────────────────▶ HOTSPOT_SERVE
    HOTSPOT_SERVE ─┬── probe says connected + auto_off ─▶ HOTSPOT_OFF ─▶ ONLINE
                   └── still serving (keep polling) ────▶ (loop)

During HOTSPOT_SERVE the station side keeps being retried by NetworkManager
itself (autoconnect on saved profiles) and by the operator through the panel
served on the AP; the guard only watches for success and cleans up.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

__all__ = ["DEFAULT_DEADLINE_SECONDS", "GuardState", "PHASES", "WifiBootGuard"]

#: User decision 2026-09-18: hotspot opens when boot cannot reach a saved
#: network within this many seconds.
DEFAULT_DEADLINE_SECONDS = 120.0

#: Legal phases of :attr:`GuardState.phase`.
PHASES = frozenset(
    {"starting", "boot_wait", "hotspot_up", "hotspot_serve", "hotspot_off",
     "online", "failed"}
)

Probe = Callable[[], Awaitable[Any]]
Action = Callable[[], Awaitable[None]]
Notify = Callable[[str, dict], Any]


@dataclass(slots=True)
class GuardState:
    """Public snapshot, JSON-friendly for ``GET /api/v1/wifi/status``."""

    phase: str = "starting"
    #: Seconds since the guard started (monotonic).
    elapsed_seconds: float = 0.0
    #: Seconds left in the boot window; ``None`` once the window is over.
    deadline_remaining_seconds: float | None = None
    hotspot_active: bool = False
    #: Why we ended up in hotspot mode: 'deadline' or 'no-saved-networks'.
    hotspot_reason: str | None = None
    probes: int = 0
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "deadline_remaining_seconds": (
                None if self.deadline_remaining_seconds is None
                else round(self.deadline_remaining_seconds, 1)
            ),
            "hotspot_active": self.hotspot_active,
            "hotspot_reason": self.hotspot_reason,
            "probes": self.probes,
            "last_error": self.last_error,
        }


class WifiBootGuard:
    """Runs as a task inside L1; one instance per boot."""

    def __init__(
        self,
        *,
        probe: Probe,
        hotspot_up: Action,
        hotspot_down: Action,
        deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
        poll_seconds: float = 5.0,
        has_known_networks: Callable[[], Awaitable[bool]] | None = None,
        auto_off: bool = True,
        keep_alive: bool = False,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        notify: Notify | None = None,
    ) -> None:
        if not 10.0 <= float(deadline_seconds) <= 600.0:
            raise ValueError("deadline_seconds must be within 10-600")
        if float(poll_seconds) <= 0.0:
            raise ValueError("poll_seconds must be > 0")
        self._probe = probe
        self._hotspot_up = hotspot_up
        self._hotspot_down = hotspot_down
        self._deadline = float(deadline_seconds)
        self._poll = float(poll_seconds)
        self._has_known = has_known_networks
        self._auto_off = bool(auto_off)
        self._keep_alive = bool(keep_alive)
        self._time = time_fn
        self._sleep = sleep_fn
        self._notify = notify
        self._state = GuardState()
        self._start = 0.0
        self._stopped = False
        self._task: asyncio.Task[None] | None = None

    # -- public surface ------------------------------------------------------

    def set_notify(self, notify: Notify | None) -> None:
        """Late binding: L1 builds the guard before the web app exists."""
        self._notify = notify

    @property
    def state(self) -> GuardState:
        """Live view; elapsed fields are refreshed on read."""
        if self._start:
            self._state.elapsed_seconds = self._time() - self._start
            if self._state.phase == "boot_wait":
                left = self._deadline - self._state.elapsed_seconds
                self._state.deadline_remaining_seconds = max(0.0, left)
            else:
                self._state.deadline_remaining_seconds = None
        return self._state

    def start(self) -> asyncio.Task[None]:
        """Schedule :meth:`run` as a background task (L1's job)."""
        if self._task is not None:  # pragma: no cover - guard against double start
            raise RuntimeError("guard already started")
        self._task = asyncio.ensure_future(self.run())
        return self._task

    def stop(self) -> None:
        self._stopped = True

    async def run(self) -> GuardState:
        """Drive the state machine to a terminal phase and return it."""
        self._start = self._time()
        self._set_phase("boot_wait")

        connected = await self._check()
        if connected:
            return self._finish_online()

        if self._has_known is not None:
            try:
                known = bool(await self._has_known())
            except Exception as exc:  # noqa: BLE001 - degraded, not fatal
                self._state.last_error = f"has_known_networks: {exc}"
                known = True
            if not known:
                # Fresh device: skip the wait, go straight to setup mode.
                return await self._open_hotspot("no-saved-networks")

        while not self._stopped:
            elapsed = self._time() - self._start
            if elapsed >= self._deadline:
                return await self._open_hotspot("deadline")
            await self._sleep(min(self._poll, max(0.01, self._deadline - elapsed)))
            if self._stopped:
                break
            if await self._check():
                return self._finish_online()

        self._set_phase("failed" if self._state.phase == "starting" else self._state.phase)
        return self._state

    # -- internals -----------------------------------------------------------

    async def _check(self) -> bool:
        """One probe; truthy-and-connected means success. Errors keep waiting."""
        self._state.probes += 1
        try:
            link = await self._probe()
        except Exception as exc:  # noqa: BLE001 - transient nmcli failures expected
            self._state.last_error = str(exc)
            return False
        if link is None:
            return False
        connected = getattr(link, "connected", link)
        return bool(connected)

    async def _open_hotspot(self, reason: str) -> GuardState:
        self._state.hotspot_reason = reason
        self._set_phase("hotspot_up")
        try:
            await self._hotspot_up()
        except Exception as exc:  # noqa: BLE001 - report, stay in serve loop anyway
            self._state.last_error = f"hotspot_up: {exc}"
            self._set_phase("failed")
            self._emit("hotspot_failed", {"reason": reason, "error": str(exc)})
            return self._state
        self._state.hotspot_active = True
        self._set_phase("hotspot_serve")
        self._emit("hotspot_up", {"reason": reason})

        while not self._stopped:
            await self._sleep(self._poll)
            if self._stopped:
                break
            if not await self._check():
                continue
            if self._auto_off and not self._keep_alive:
                self._set_phase("hotspot_off")
                try:
                    await self._hotspot_down()
                except Exception as exc:  # noqa: BLE001
                    self._state.last_error = f"hotspot_down: {exc}"
                self._state.hotspot_active = False
                self._emit("hotspot_down", {"reason": "connected"})
            return self._finish_online()
        return self._state

    def _finish_online(self) -> GuardState:
        self._set_phase("online")
        self._emit("online", {"elapsed_seconds": round(self.state.elapsed_seconds, 1)})
        return self._state

    def _set_phase(self, phase: str) -> None:
        assert phase in PHASES, phase
        self._state.phase = phase

    def _emit(self, event: str, detail: dict) -> None:
        if self._notify is None:
            return
        result = self._notify(event, detail)
        if asyncio.iscoroutine(result):  # allow an async audit hook
            asyncio.ensure_future(result)
