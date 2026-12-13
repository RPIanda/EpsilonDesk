"""Mock control backend.

Also a first-class citizen: it is the write path edesk exercises when no
real backlight / mixer is present, and its call journal doubles as the debug
view ("what did the panel actually do to this machine?").

Behaviour contract:

* every interaction -- accepted *and* rejected -- is appended to a bounded
  journal that can be queried and cleared;
* values are clamped to the normalised 0 - 100 scale (150 becomes 100, -20
  becomes 0);
* illegal values are rejected, never coerced: a ``str``/``float``/``bool``
  raises :exc:`TypeError`, an unknown power verb raises :exc:`ValueError`;
* a capability the backend does not advertise raises :exc:`ValueError` too, so
  L1 can answer 501 without inspecting internals.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from ..model import VolumeState
from .base import CONTROL_NAMES, POWER_ACTIONS, ControlBackend

__all__ = ["SCALE_MAX", "SCALE_MIN", "ControlCall", "MockControlBackend"]

#: Normalised scale every setter speaks. Raw hardware scales (0 - 255 backlight,
#: dB curves on a mixer) are a real backend's private business.
SCALE_MIN = 0
SCALE_MAX = 100


def _jsonable(value: Any) -> Any:
    """Make an arbitrary argument safe to store in the journal and dump as JSON."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    return repr(value)


@dataclass(slots=True)
class ControlCall:
    """One entry of the mock backend's call journal."""

    action: str
    args: dict[str, Any] = field(default_factory=dict)
    #: Value that was actually applied (after clamping), if any.
    applied: Any = None
    #: ``None`` when the call succeeded, otherwise ``"TypeError: ..."`` etc.
    error: str | None = None
    timestamp: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class MockControlBackend(ControlBackend):
    """In-memory backlight / volume / power with a full audit trail."""

    CAPABILITIES = CONTROL_NAMES

    def __init__(
        self,
        *,
        brightness: int = 70,
        volume: int = 45,
        muted: bool = False,
        volume_label: str | None = "mock-output",
        capabilities: Iterable[str] | None = None,
        record_reads: bool = True,
        record_limit: int | None = 512,
        unsupported_power_actions: Iterable[str] = (),
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        if isinstance(brightness, bool) or not isinstance(brightness, int):
            raise TypeError("brightness must be an int")
        if isinstance(volume, bool) or not isinstance(volume, int):
            raise TypeError("volume must be an int")
        if not isinstance(muted, bool):
            raise TypeError("muted must be a bool")

        self._brightness = max(SCALE_MIN, min(SCALE_MAX, brightness))
        self._volume = max(SCALE_MIN, min(SCALE_MAX, volume))
        self._muted = muted
        self._volume_label = volume_label
        self._record_reads = bool(record_reads)
        self._unsupported_power = frozenset(unsupported_power_actions)
        self._time_fn = time_fn
        self._calls: deque[ControlCall] = deque(maxlen=record_limit)
        self._closed = False

        if capabilities is None:
            self._caps = frozenset(self.CAPABILITIES)
        else:
            self._caps = frozenset(capabilities)
            unknown = self._caps - CONTROL_NAMES
            if unknown:
                raise ValueError(f"unknown control capabilities: {sorted(unknown)}")

    # -- capability probing ------------------------------------------------

    def capabilities(self) -> set[str]:
        return set(self._caps)

    # -- journal -----------------------------------------------------------

    @property
    def calls(self) -> tuple[ControlCall, ...]:
        """Every recorded call, oldest first."""
        return tuple(self._calls)

    def calls_for(self, action: str) -> tuple[ControlCall, ...]:
        """Recorded calls whose action name equals ``action``."""
        return tuple(call for call in self._calls if call.action == action)

    @property
    def last_call(self) -> ControlCall | None:
        return self._calls[-1] if self._calls else None

    def clear_calls(self) -> None:
        self._calls.clear()

    def _record(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        *,
        applied: Any = None,
        error: str | None = None,
    ) -> ControlCall:
        call = ControlCall(
            action=action,
            args={k: _jsonable(v) for k, v in (args or {}).items()},
            applied=_jsonable(applied),
            error=error,
            timestamp=self._time_fn(),
        )
        self._calls.append(call)
        return call

    # -- state accessors (handy for tests and for the metrics mock) --------

    @property
    def brightness(self) -> int:
        return self._brightness

    @property
    def volume(self) -> int:
        return self._volume

    @property
    def muted(self) -> bool:
        return self._muted

    # -- lifecycle ---------------------------------------------------------

    async def close(self) -> None:
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("MockControlBackend is closed")

    def _require(self, capability: str, action: str, args: dict[str, Any]) -> None:
        if capability not in self._caps:
            self._record(action, args, error=f"UnsupportedCapability: {capability}")
            raise ValueError(f"backend does not provide {capability!r}")

    @staticmethod
    def _coerce_scale(value: Any, what: str) -> int:
        """Clamp to 0 - 100, or reject non-integer input outright."""
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{what} expects an int, got {type(value).__name__}")
        return max(SCALE_MIN, min(SCALE_MAX, value))

    # -- ControlBackend ----------------------------------------------------

    async def set_brightness(self, value: int) -> None:
        self._ensure_open()
        args = {"value": value}
        self._require("brightness", "set_brightness", args)
        try:
            applied = self._coerce_scale(value, "brightness")
        except TypeError as exc:
            self._record("set_brightness", args, error=f"TypeError: {exc}")
            raise
        self._brightness = applied
        self._record("set_brightness", args, applied=applied)

    async def get_brightness(self) -> int:
        self._ensure_open()
        self._require("brightness", "get_brightness", {})
        if self._record_reads:
            self._record("get_brightness", applied=self._brightness)
        return self._brightness

    async def set_volume(self, value: int, mute: bool) -> None:
        self._ensure_open()
        args = {"value": value, "mute": mute}
        self._require("volume", "set_volume", args)
        if not isinstance(mute, bool):
            error = f"TypeError: mute expects a bool, got {type(mute).__name__}"
            self._record("set_volume", args, error=error)
            raise TypeError(error)
        try:
            applied = self._coerce_scale(value, "volume")
        except TypeError as exc:
            self._record("set_volume", args, error=f"TypeError: {exc}")
            raise
        self._volume = applied
        self._muted = mute
        self._record("set_volume", args, applied=applied)

    async def get_volume(self) -> VolumeState:
        self._ensure_open()
        self._require("volume", "get_volume", {})
        state = VolumeState(
            volume=self._volume,
            muted=self._muted,
            label=self._volume_label,
            min_volume=SCALE_MIN,
            max_volume=SCALE_MAX,
        )
        if self._record_reads:
            self._record("get_volume", applied=self._volume)
        return state

    async def power(self, action: str) -> None:
        self._ensure_open()
        args = {"action": action}
        self._require("power", "power", args)
        if not isinstance(action, str):
            error = f"TypeError: action expects a str, got {type(action).__name__}"
            self._record("power", args, error=error)
            raise TypeError(error)
        if action not in POWER_ACTIONS:
            error = f"ValueError: unknown power action {action!r}"
            self._record("power", args, error=error)
            raise ValueError(error)
        if action in self._unsupported_power:
            error = f"ValueError: power action {action!r} is not available here"
            self._record("power", args, error=error)
            raise ValueError(error)
        self._record("power", args, applied=action)