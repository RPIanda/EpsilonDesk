"""Mock network backend (read-only wireless status).

Returns one fixed fake link by default -- deterministic, so tests and UI work
can rely on it -- and every field is configurable, including "there is no radio
at all", which is what a wired-only server reports.

Standard library only. No interface name is baked in: ``interface_name`` is
data supplied by the caller, never a constant of this module, because which
device exists is exactly what the field research still has to answer.
"""

from __future__ import annotations

import random
from collections.abc import Iterable

from ..model import WirelessLink
from .base import NET_NAMES, NetBackend

__all__ = ["MockNetBackend", "rssi_to_quality"]

#: dBm window mapped onto the 0 - 100 quality bar (common vendor convention).
RSSI_FLOOR_DBM = -100
RSSI_CEILING_DBM = -30


def rssi_to_quality(rssi_dbm: int) -> float:
    """Map a received signal strength onto a 0 - 100 display value."""
    span = float(RSSI_CEILING_DBM - RSSI_FLOOR_DBM)
    ratio = (float(rssi_dbm) - RSSI_FLOOR_DBM) / span
    return round(max(0.0, min(1.0, ratio)) * 100.0, 1)


class MockNetBackend(NetBackend):
    """Fake wireless link with a configurable, deterministic default."""

    CAPABILITIES = NET_NAMES

    def __init__(
        self,
        *,
        ssid: str | None = "edesk-lab",
        rssi_dbm: int = -52,
        frequency_mhz: float = 5180.0,
        connected: bool = True,
        security: str | None = "wpa2-psk",
        interface_name: str | None = None,
        quality_percent: float | None = None,
        has_radio: bool = True,
        jitter_db: float = 0.0,
        seed: int | None = None,
        capabilities: Iterable[str] | None = None,
    ) -> None:
        self._ssid = ssid
        self._rssi = int(rssi_dbm)
        self._frequency = float(frequency_mhz)
        self._connected = bool(connected)
        self._security = security
        self._interface_name = interface_name
        self._quality = quality_percent
        self._has_radio = bool(has_radio)
        self._jitter = max(0.0, float(jitter_db))
        self._rng = random.Random(seed)
        self._closed = False

        if capabilities is None:
            self._caps = frozenset(self.CAPABILITIES)
        else:
            self._caps = frozenset(capabilities)
            unknown = self._caps - NET_NAMES
            if unknown:
                raise ValueError(f"unknown net capabilities: {sorted(unknown)}")

    # -- capability probing ------------------------------------------------

    def capabilities(self) -> set[str]:
        return set(self._caps)

    # -- scenario knobs ----------------------------------------------------

    def set_link(
        self,
        *,
        ssid: str | None = None,
        rssi_dbm: int | None = None,
        frequency_mhz: float | None = None,
        connected: bool | None = None,
        security: str | None = None,
        interface_name: str | None = None,
        quality_percent: float | None = None,
    ) -> None:
        """Reconfigure the fake link at run time (roaming, disconnect, ...)."""
        if ssid is not None:
            self._ssid = ssid
        if rssi_dbm is not None:
            self._rssi = int(rssi_dbm)
        if frequency_mhz is not None:
            self._frequency = float(frequency_mhz)
        if connected is not None:
            self._connected = bool(connected)
        if security is not None:
            self._security = security
        if interface_name is not None:
            self._interface_name = interface_name
        if quality_percent is not None:
            self._quality = float(quality_percent)

    def set_radio_present(self, present: bool) -> None:
        self._has_radio = bool(present)

    # -- lifecycle ---------------------------------------------------------

    async def close(self) -> None:
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("MockNetBackend is closed")

    # -- NetBackend --------------------------------------------------------

    async def wireless_link(self) -> WirelessLink | None:
        """``None`` means "no radio here"; a link with ``connected=False``
        means "radio present, not associated"."""
        self._ensure_open()
        if "wireless" not in self._caps or not self._has_radio:
            return None
        if not self._connected:
            return WirelessLink(
                connected=False,
                ssid=None,
                rssi_dbm=None,
                frequency_mhz=None,
                quality_percent=None,
                security=None,
                interface_name=self._interface_name,
            )
        rssi = self._rssi
        if self._jitter > 0.0:
            rssi += int(round(self._rng.uniform(-self._jitter, self._jitter)))
        rssi = max(RSSI_FLOOR_DBM, min(-5, rssi))
        quality = self._quality if self._quality is not None else rssi_to_quality(rssi)
        return WirelessLink(
            connected=True,
            ssid=self._ssid,
            rssi_dbm=rssi,
            frequency_mhz=self._frequency,
            quality_percent=round(float(quality), 1),
            security=self._security,
            interface_name=self._interface_name,
        )