"""L0 hardware abstraction: the complete set of interfaces edesk relies on.

Why these signatures look sparse
--------------------------------
The real backends (sysfs scraping, ALSA/PipeWire, iw/nl80211, PTY, WebKitGTK or
cog) are **still waiting on field research**: exact sysfs paths, whether WPE/cog
ships on Ubuntu 26.04, which mixer interface is usable -- none of that is
confirmed yet. So the rules for this module are:

1. **Minimal and stable.** Only what the UI genuinely needs. Every extra method
   is a method five backends must implement.
2. **No device or distro specifics in signatures.** No ``wlan0``, no
   ``thermal_zone0``, no ``amixer`` subcommand. Names like that are *runtime
   data* (a field value) or *configuration* (a sysfs path override), never a
   parameter or a type.
3. **Capabilities are probeable, absence degrades.** Each backend answers
   ``capabilities()``; hardware that is not there yields ``None`` / empty
   containers instead of exceptions. A real backend must be addable later
   without touching a single signature here.
4. **Async everywhere**, even for mock backends, because L1 is an asyncio
   service and a sync call would block the event loop.
5. **Lifecycle.** Backends own whatever file handles / subprocesses they open
   and release them in ``close()``. Calling any other method after ``close()``
   raises :exc:`RuntimeError`; that is the convention every backend follows.

Backends are *never* allowed to hand a Python object to a renderer: L1
serialises the models from :mod:`edesk.model` to JSON and the renderer is a
separate process reached over HTTP/WebSocket only.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, ClassVar

from ..model import (
    MetricsSnapshot,
    RendererHealth,
    TerminalInfo,
    VolumeState,
    WirelessLink,
)

__all__ = [
    "CONTROL_NAMES",
    "METRIC_NAMES",
    "NET_NAMES",
    "POWER_ACTIONS",
    "RENDERER_NAMES",
    "TERMINAL_NAMES",
    "ControlBackend",
    "MetricsBackend",
    "NetBackend",
    "OutputCallback",
    "RendererBackend",
    "TerminalBackend",
    "TerminalSession",
]

#: Vocabulary for :meth:`MetricsBackend.capabilities` and
#: :attr:`edesk.model.MetricsSnapshot.provided`. A backend that cannot
#: supply one of these simply omits it, and L1/L2 hide the corresponding panel.
METRIC_NAMES: frozenset[str] = frozenset(
    {
        "cpu",
        "memory",
        "swap",
        "disk",
        "thermal",
        "battery",
        "backlight",
        "uptime",
    }
)

#: Vocabulary for :meth:`ControlBackend.capabilities`. A headless server board
#: typically has neither backlight nor audio, and says so here.
CONTROL_NAMES: frozenset[str] = frozenset({"brightness", "volume", "power"})

#: Vocabulary for :meth:`NetBackend.capabilities`.
NET_NAMES: frozenset[str] = frozenset({"wireless"})

#: Vocabulary for :meth:`TerminalBackend.capabilities`.
TERMINAL_NAMES: frozenset[str] = frozenset({"terminal"})

#: Vocabulary for :meth:`RendererBackend.capabilities`.
RENDERER_NAMES: frozenset[str] = frozenset({"renderer"})

#: The only power verbs edesk understands. Anything else must be rejected
#: with :exc:`ValueError`. Whether a verb can actually be carried out on this
#: machine is the backend's business (and may be reported through
#: ``capabilities()`` by omitting ``"power"`` entirely).
POWER_ACTIONS: frozenset[str] = frozenset({"suspend", "reboot", "shutdown", "lock"})

#: Terminal output callback. Implementations await the return value when it is
#: awaitable, so L1 can register either a coroutine function (WebSocket push)
#: or a plain function (test capture / logging).
OutputCallback = Callable[[str], Any]


class _CapabilityProbe:
    """Shared "what can you do" convention.

    Subclasses declare :attr:`CAPABILITIES` and may override
    :meth:`capabilities` when the answer is only known after probing hardware
    at run time (which is exactly what the real sysfs backend will do).
    """

    __slots__ = ()

    #: Static capability vocabulary of the concrete backend.
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset()

    def capabilities(self) -> set[str]:
        """Return the set of feature names this backend can serve."""
        return set(self.CAPABILITIES)

    def supports(self, name: str) -> bool:
        """Whether ``name`` is part of :meth:`capabilities`."""
        return name in self.capabilities()


class MetricsBackend(_CapabilityProbe, ABC):
    """Read-only system metrics source."""

    @abstractmethod
    async def read(self) -> MetricsSnapshot:
        """Collect one snapshot.

        Must not raise when a sensor is missing: leave that field ``None`` /
        empty and drop the name from :meth:`capabilities`.
        """

    @abstractmethod
    def capabilities(self) -> set[str]:
        """Metric names from :data:`METRIC_NAMES` this backend can provide.

        Abstract on purpose: the metrics surface is the one that varies most
        between a Raspberry Pi, a laptop and a headless server, so every
        implementation has to state it explicitly and L2 degrades against it.
        """

    async def close(self) -> None:
        """Release handles. Default: nothing to do."""


class ControlBackend(_CapabilityProbe, ABC):
    """Write-capable controls (backlight, volume, power).

    All setters take **normalised** values: ``value`` is an int on a
    0 - 100 scale. Mapping that onto a raw sysfs scale (e.g. 0 - 255) or onto a
    mixer dB curve is the backend's private business.
    """

    @abstractmethod
    async def set_brightness(self, value: int) -> None:
        """Set backlight brightness, 0 - 100, clamped by the implementation.

        Non-integer input (including ``bool`` and ``float``) must be rejected
        with :exc:`TypeError` rather than silently coerced.
        """

    @abstractmethod
    async def get_brightness(self) -> int:
        """Current brightness, 0 - 100."""

    @abstractmethod
    async def set_volume(self, value: int, mute: bool) -> None:
        """Set volume 0 - 100 and mute flag in one atomic call."""

    @abstractmethod
    async def get_volume(self) -> VolumeState:
        """Current volume state."""

    @abstractmethod
    async def power(self, action: str) -> None:
        """Perform one of :data:`POWER_ACTIONS`.

        Unknown verbs raise :exc:`ValueError`; a verb the hardware cannot do
        raises :exc:`ValueError` as well, so L1 can answer 400/501 without
        importing backend internals.
        """

    async def close(self) -> None:
        """Release handles. Default: nothing to do."""


class NetBackend(_CapabilityProbe, ABC):
    """Read-only network status.

    Read-only on purpose: configuring connections means touching
    netplan / NetworkManager / wpa_supplicant, and that interface is not
    settled yet. When it is, it becomes a separate write-capable backend
    instead of growing this one.
    """

    @abstractmethod
    async def wireless_link(self) -> WirelessLink | None:
        """Current wireless link, or ``None`` when there is no radio at all."""

    async def close(self) -> None:
        """Release handles. Default: nothing to do."""


class TerminalSession(ABC):
    """One interactive shell session owned by a :class:`TerminalBackend`."""

    @property
    @abstractmethod
    def session_id(self) -> str:
        """Stable identifier used by L1 to route output to a WebSocket."""

    @abstractmethod
    def set_output_callback(self, callback: OutputCallback | None) -> None:
        """Register (or with ``None`` unregister) the output sink.

        Called with raw PTY chunks, escape sequences included; the renderer
        interprets them. Never split by line.
        """

    @abstractmethod
    async def write(self, data: str) -> None:
        """Feed keystrokes to the child process."""

    @abstractmethod
    async def resize(self, cols: int, rows: int) -> None:
        """Propagate a new viewport size (SIGWINCH on a PTY backend)."""

    @abstractmethod
    async def info(self) -> TerminalInfo:
        """Snapshot of geometry / liveness / scrollback limit."""

    @abstractmethod
    async def close(self) -> None:
        """Terminate the child and release the PTY. Idempotent."""


class TerminalBackend(_CapabilityProbe, ABC):
    """Factory for terminal sessions."""

    @abstractmethod
    async def spawn(self, cols: int, rows: int) -> TerminalSession:
        """Start a new session with the given geometry.

        The shell to run is *not* a parameter: it comes from configuration
        (empty means "probe at run time"), which keeps a machine-specific
        ``/bin/bash`` out of the signature.
        """

    async def close(self) -> None:
        """Close every live session. Default: nothing to do."""


class RendererBackend(_CapabilityProbe, ABC):
    """L3 local screen: drives an independent renderer process.

    The renderer is a **separate process** loading a URL. This interface must
    never grow a "call into the WebView" method -- that would re-couple Python
    to the renderer through a language binding, which the architecture forbids.
    """

    @abstractmethod
    async def launch(self, url: str, env: dict[str, str]) -> None:
        """Start the renderer pointing at ``url``.

        ``env`` carries environment overrides decided by configuration (proxy,
        sandbox switches, display variables) so no backend-specific knob needs
        a signature change.
        """

    @abstractmethod
    async def stop(self) -> None:
        """Stop the renderer process. Idempotent."""

    @abstractmethod
    async def health(self) -> RendererHealth:
        """Liveness report used by the watchdog to decide on a restart."""

    async def close(self) -> None:
        """Alias for :meth:`stop`, kept for the uniform lifecycle contract."""
        await self.stop()