"""NetworkManager-backed wireless: read link (frozen ``NetBackend`` ABC) plus
a separate **write-capable** controller for multi-SSID profiles and hotspot.

Design: ``docs/specs/2026-09-18-edesk-boot-wifi-backend.md`` section 3.

Why NetworkManager and not raw netplan: netplan has no native AP mode, so the
120 s boot fallback ("no WiFi? open a setup hotspot") would mean hand-rolled
hostapd + dnsmasq. NM profiles are also exactly the native home for
"remember many WiFi networks with priorities", and the PSK lives in
``/etc/NetworkManager/system-connections`` (0600) -- edesk never stores a
second copy of a password.

Rules honoured here:

* pure standard library (``asyncio.create_subprocess_exec``), like the rest of
  ``backends/``; argv arrays only, no shell, every argument validated first;
* the ``NetBackend`` ABC signature is **frozen** (red line), so write verbs do
  not extend it -- they live on :class:`NmWifiConfig`, a separate class, which
  is the "becomes a separate write-capable backend" path foreseen in base.py;
* absence degrades, never raises: no nmcli binary / no radio answers
  ``None`` from :meth:`NmNetBackend.wireless_link`, matching the mock backends.

Argument validation: general tokens (profile names, bands) pass the red-line
whitelist ``^[a-zA-Z0-9@_.\\-]+$``. SSIDs are arbitrary Unicode by spec, so
they get their own rule instead of a false whitelist: no control characters,
and at most 31 bytes in UTF-8 (the 802.11 SSID limit).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..model import WirelessLink
from .base import NET_NAMES, NetBackend

__all__ = [
    "HOTSPOT_PROFILE",
    "NmError",
    "NmNetBackend",
    "NmWifiConfig",
    "WifiNetwork",
    "WifiProfile",
    "clean_ssid",
    "derive_ap_ssid",
    "generate_ap_password",
    "load_or_create_ap_password",
    "validate_token",
]

#: Connection profile name used for the fallback hotspot.
HOTSPOT_PROFILE = "edesk-ap"

_ARG_TOKEN = re.compile(r"^[a-zA-Z0-9@_.\-]+$")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_MAX_SSID_BYTES = 31  # 802.11 SSID element is 1-32 bytes; keep the 31 safe edge

#: Runner signature: argv -> (returncode, stdout, stderr). Injectable so tests
#: never spawn a process and so L1 can impose its own timeout policy.
Runner = Callable[[list[str]], Awaitable[tuple[int, str, str]]]


class NmError(RuntimeError):
    """nmcli was available but refused the operation."""


def validate_token(value: str, *, what: str) -> str:
    """Red-line whitelist for anything interpolated into an argv slot."""
    if not isinstance(value, str) or len(value) > 255 or not _ARG_TOKEN.match(value):
        raise ValueError(f"invalid {what}: {value!r}")
    return value


def clean_ssid(ssid: str) -> str:
    """Validate an SSID: printable, non-empty, within the 802.11 length cap."""
    if not isinstance(ssid, str) or not ssid:
        raise ValueError("ssid must be a non-empty string")
    if _CONTROL_CHARS.search(ssid):
        raise ValueError("ssid must not contain control characters")
    if len(ssid.encode("utf-8")) > _MAX_SSID_BYTES:
        raise ValueError(f"ssid exceeds {_MAX_SSID_BYTES} bytes in UTF-8")
    return ssid


# ---------------------------------------------------------------------------
# Hotspot credentials (design doc section 6.1)
# ---------------------------------------------------------------------------

_AP_SSID_PREFIX = "edesk-setup"


def derive_ap_ssid(hostname: str, *, prefix: str = _AP_SSID_PREFIX) -> str:
    """``edesk-setup-<host short name>``; deterministic, NM-safe, <=31 B.

    The short name is the first four alphanumeric characters of the lowercased
    hostname; a host name with no alphanumerics falls back to four hex digits
    of its SHA-256, so two boards never collide on an empty suffix.
    """
    host = (hostname or "").strip().lower()
    alnum = re.sub(r"[^a-z0-9]", "", host)
    suffix = alnum[:4] or hashlib.sha256(host.encode("utf-8")).hexdigest()[:4] or "boot"
    ssid = f"{prefix}-{suffix}" if alnum or host else prefix
    return clean_ssid(ssid)


def generate_ap_password() -> str:
    """Random WPA2 passphrase: 16 URL-safe chars (alphabet keeps it typeable)."""
    return secrets.token_urlsafe(12)[:16]


def load_or_create_ap_password(path: str | os.PathLike[str]) -> str:
    """Read the persisted AP passphrase, creating (atomically, 0600) if absent.

    Called by L1 before ``hotspot_up`` so a reboot never changes the password
    the phone already knows. A corrupt/oversized file is replaced, never used.
    """
    target = Path(os.fspath(path))
    if target.is_file():
        try:
            value = target.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            value = ""
        if 8 <= len(value) <= 63:
            return value
    value = generate_ap_password()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (value + "\n").encode("ascii"))
        finally:
            os.close(fd)
        os.replace(tmp, target)
    except FileExistsError:
        # Another writer raced us: their file wins, it is equally random.
        existing = target.read_text(encoding="ascii").strip() if target.is_file() else ""
        if 8 <= len(existing) <= 63:
            return existing
    return value


async def _subprocess_runner(argv: list[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _split_terse(line: str) -> list[str]:
    """Split nmcli ``-t`` output on *unescaped* colons and undo ``\\:`` / ``\\;``."""
    fields: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            nxt = line[i + 1]
            if nxt in (":", ";", "\\"):
                buf.append(nxt)
                i += 2
                continue
        if ch == ":":
            fields.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    fields.append("".join(buf))
    return fields


def _parse_freq(raw: str) -> float | None:
    match = re.match(r"([0-9]+(?:\.[0-9]+)?)", raw.strip())
    return float(match.group(1)) if match else None


def _parse_security(raw: str) -> str | None:
    raw = raw.strip()
    if not raw or raw == "--":
        return None
    return raw.lower()


@dataclass(slots=True)
class WifiNetwork:
    """One scanned network. ``saved`` marks a matching profile on the device."""

    ssid: str = ""
    signal_percent: float = 0.0
    frequency_mhz: float | None = None
    security: str | None = None
    in_use: bool = False
    saved: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ssid": self.ssid,
            "signal_percent": self.signal_percent,
            "frequency_mhz": self.frequency_mhz,
            "security": self.security,
            "in_use": self.in_use,
            "saved": self.saved,
        }


@dataclass(slots=True)
class WifiProfile:
    """One saved connection. Passwords are never read back out of NM."""

    name: str = ""
    ssid: str = ""
    priority: int = 0
    autoconnect: bool = True
    last_used: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ssid": self.ssid,
            "priority": self.priority,
            "autoconnect": self.autoconnect,
            "last_used": self.last_used,
        }


class _NmBase:
    """Shared plumbing: runner injection, call-with-timeout, closed flag."""

    def __init__(self, *, runner: Runner | None = None, command_timeout: float = 15.0) -> None:
        self._runner: Runner = runner or _subprocess_runner
        self._timeout = float(command_timeout)
        self._closed = False
        self._available: bool | None = None

    async def close(self) -> None:
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"{type(self).__name__} is closed")

    async def _nmcli(self, *args: str, check: bool = True) -> str:
        argv = ["nmcli", *args]
        try:
            rc, out, err = await asyncio.wait_for(self._runner(argv), timeout=self._timeout)
        except asyncio.TimeoutError as exc:
            raise NmError(f"nmcli timed out: {' '.join(argv[:3])}") from exc
        if check and rc != 0:
            raise NmError(err.strip() or f"nmcli exited {rc}")
        return out

    async def _probe_available(self) -> bool:
        """False means 'no nmcli here' (or it is not answering). Cached: a
        machine either has the binary or it never will within one process."""
        if self._available is None:
            try:
                await self._nmcli("--version")
            except (NmError, FileNotFoundError, OSError):
                self._available = False
            else:
                self._available = True
        return self._available


class NmNetBackend(_NmBase, NetBackend):
    """Read-only wireless link through ``nmcli``; drop-in for the mock."""

    CAPABILITIES = NET_NAMES

    async def wireless_link(self) -> WirelessLink | None:
        """``None`` when there is no radio at all (or no NM to ask).

        Radio present but unassociated yields ``connected=False``.
        """
        self._ensure_open()
        try:
            if not await self._probe_available():
                return None
            radio = (await self._nmcli("-t", "-f", "WIFI", "radio", check=False)).strip()
        except OSError:
            return None
        if radio and not radio.startswith("enabled"):
            # Radio killed: still a radio in the machine, report degraded.
            return WirelessLink(connected=False)
        out = await self._nmcli(
            "-t", "-e", "no", "-f", "ACTIVE,SSID,SIGNAL,FREQ,SECURITY,DEVICE",
            "device", "wifi", "list", "--rescan", "no", check=False,
        )
        for line in out.splitlines():
            if not line.strip():
                continue
            fields = _split_terse(line)
            if len(fields) < 6 or fields[0].strip().lower() not in ("yes", "*"):
                continue
            ssid = fields[1].strip()
            signal = fields[2].strip()
            device = fields[5].strip()
            return WirelessLink(
                connected=True,
                ssid=ssid or None,
                rssi_dbm=None,  # NM exposes quality, not dBm, in terse mode
                frequency_mhz=_parse_freq(fields[3]),
                quality_percent=float(signal) if signal.isdigit() else None,
                security=_parse_security(fields[4]),
                interface_name=device if device and device != "/" else None,
            )
        return WirelessLink(connected=False)


class NmWifiConfig(_NmBase):
    """Write-capable WiFi controller: profiles, priorities, hotspot.

    Not a subclass of any frozen ABC by design (see module docstring). L1
    wires these verbs onto the ``/api/v1/wifi/*`` endpoints of the backend
    design doc, section 3.5.
    """

    # -- scanning / listing --------------------------------------------------

    async def scan(self, *, rescan: bool = True, include_saved: bool = True) -> tuple[WifiNetwork, ...]:
        self._ensure_open()
        out = await self._nmcli(
            "-t", "-e", "no", "-f", "ACTIVE,SSID,SIGNAL,FREQ,SECURITY",
            "device", "wifi", "list", "--rescan", "yes" if rescan else "no",
        )
        saved: set[str] = set()
        if include_saved:
            try:
                saved = {p.ssid for p in await self.list_profiles()}
            except NmError:
                saved = set()
        networks: list[WifiNetwork] = []
        seen: set[str] = set()
        for line in out.splitlines():
            if not line.strip():
                continue
            fields = _split_terse(line)
            if len(fields) < 5:
                continue
            ssid = fields[1].strip()
            if not ssid or ssid in seen:
                continue
            seen.add(ssid)
            signal = fields[2].strip()
            networks.append(
                WifiNetwork(
                    ssid=ssid,
                    signal_percent=float(signal) if signal.isdigit() else 0.0,
                    frequency_mhz=_parse_freq(fields[3]),
                    security=_parse_security(fields[4]),
                    in_use=fields[0].strip().lower() in ("yes", "*"),
                    saved=ssid in saved,
                )
            )
        return tuple(networks)

    async def list_profiles(self) -> tuple[WifiProfile, ...]:
        self._ensure_open()
        out = await self._nmcli(
            "-t", "-e", "no", "-f",
            "connection.id,wifi.ssid,802-11-wireless.priority,connection.autoconnect",
            "connection", "show", "--type", "802-11-wireless",
        )
        active: set[str] = set()
        try:
            for line in (await self._nmcli(
                "-t", "-f", "NAME", "connection", "show", "--active", check=False
            )).splitlines():
                if line.strip():
                    active.add(_split_terse(line)[0])
        except NmError:
            pass
        profiles: list[WifiProfile] = []
        for line in out.splitlines():
            if not line.strip():
                continue
            fields = _split_terse(line)
            if len(fields) < 4:
                continue
            name, ssid = fields[0], fields[1] or fields[0]
            if name == HOTSPOT_PROFILE:
                continue  # the fallback AP is not a user network
            priority = fields[2].strip()
            profiles.append(
                WifiProfile(
                    name=name,
                    ssid=ssid,
                    priority=int(priority) if priority.lstrip("-").isdigit() else 0,
                    autoconnect=fields[3].strip().lower() in ("yes", "true"),
                    last_used=name in active,
                )
            )
        profiles.sort(key=lambda p: (-p.priority, p.name))
        return tuple(profiles)

    # -- saving / connecting ---------------------------------------------------

    async def remember(self, ssid: str, password: str | None = None, *,
                       name: str | None = None, priority: int | None = None,
                       hidden: bool = False) -> str:
        """Create/refresh a profile for ``ssid`` without connecting yet."""
        self._ensure_open()
        clean_ssid(ssid)
        profile = validate_token(name or f"edesk-{re.sub(r'[^a-zA-Z0-9._-]', '-', ssid)}",
                                 what="profile name")
        argv = ["nmcli", "connection", "add", "type", "wifi",
                "con-name", profile, "ssid", ssid]
        argv += ["802-11-wireless.mode", "infrastructure"]
        if hidden:
            argv += ["802-11-wireless.hidden", "yes"]
        if password:
            argv += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
        if priority is not None:
            argv += ["802-11-wireless.priority", str(int(priority))]
        rc, out, err = await self._runner(argv)
        if rc != 0:
            # "already exists" -> modify in place instead of failing.
            if "already exists" in err.lower() or "duplicate" in err.lower():
                mod = ["nmcli", "connection", "modify", profile]
                if password:
                    mod += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
                mrc, _, merr = await self._runner(mod)
                if mrc != 0:
                    raise NmError(merr.strip() or f"modify failed ({mrc})")
            else:
                raise NmError(err.strip() or f"connection add failed ({rc})")
        await self._nmcli("connection", "modify", profile,
                          "connection.autoconnect", "yes")
        return profile

    async def connect(self, ssid: str, password: str | None = None, *,
                      priority: int | None = None) -> str:
        """Remember (if needed) then activate the network."""
        profile = await self.remember(ssid, password, priority=priority)
        await self._nmcli("connection", "up", profile)
        return profile

    async def connect_profile(self, name: str) -> None:
        self._ensure_open()
        await self._nmcli("connection", "up", validate_token(name, what="profile name"))

    async def device_down(self, device: str) -> None:
        """Deactivate any connection on the wireless device (``nmcli device
        disconnect``). The device name is runtime data; it is validated
        before reaching the argv just like a profile name."""
        self._ensure_open()
        await self._nmcli("device", "disconnect",
                          validate_token(device, what="device name"))

    async def forget(self, name: str) -> None:
        self._ensure_open()
        await self._nmcli("connection", "delete", validate_token(name, what="profile name"))

    async def set_priority(self, name: str, priority: int) -> None:
        self._ensure_open()
        validate_token(name, what="profile name")
        await self._nmcli("connection", "modify", name,
                          "802-11-wireless.priority", str(int(priority)))

    # -- hotspot (fallback AP) ---------------------------------------------------

    async def hotspot_up(self, *, ssid: str, password: str | None = None,
                         band: str = "bg") -> None:
        """Open the setup AP. ``band`` is NM's ``bg`` (2.4 GHz) or ``na`` (5 GHz)."""
        self._ensure_open()
        clean_ssid(ssid)
        validate_token(band, what="band")
        if band not in ("bg", "na"):
            raise ValueError("band must be 'bg' or 'na'")
        if password is not None and not 8 <= len(password) <= 63:
            raise ValueError("hotspot password must be 8-63 characters")
        argv = ["nmcli", "device", "wifi", "hotspot",
                "con-name", HOTSPOT_PROFILE, "ssid", ssid, "band", band]
        if password:
            argv += ["password", password]
        rc, _, err = await self._runner(argv)
        if rc != 0:
            raise NmError(err.strip() or f"hotspot up failed ({rc})")

    async def hotspot_down(self) -> None:
        self._ensure_open()
        await self._nmcli("connection", "down", HOTSPOT_PROFILE, check=False)

    async def hotspot_active(self) -> bool:
        self._ensure_open()
        out = await self._nmcli("-t", "-f", "NAME", "connection", "show", "--active",
                                check=False)
        return any(_split_terse(l)[0].strip() == HOTSPOT_PROFILE
                   for l in out.splitlines() if l.strip())

    async def has_known_networks(self) -> bool:
        """Fast check the boot guard uses: an empty profile list skips the deadline."""
        return bool(await self.list_profiles())
