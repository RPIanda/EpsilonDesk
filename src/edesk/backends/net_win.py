"""Real read-only Wi-Fi state for the Windows dev box (netsh wlan).

The dev machine has no nmcli, and the mock radio there shows invented
numbers -- the exact complaint this backend exists to kill (2026-09-26,
"island data isn't real"). ``netsh wlan show interfaces`` answers with the
genuine SSID / signal% / channel on the machine we develop on, in the
machine's own UI language, so ``parse_interfaces`` is bilingual by label.

Scope discipline: *read-only*. Windows has no sanctioned write channel in
this project (no NetworkManager; ``netsh connect`` needs profile XML), so
the assembly passes ``wifi=None`` and every write verb answers its honest
501 exactly as before. Absence degrades: no netsh, stopped wlansvc, or an
unparseable reply all answer ``None`` = "no radio" -- never a guess.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Sequence

from ..model import WirelessLink
from .base import NET_NAMES, NetBackend

__all__ = ["WinNetBackend", "decode_netsh", "parse_interfaces"]

Runner = Callable[[Sequence[str]], "asyncio.Future[tuple[int, str]]"]

#: Label -> canonical key, bilingual (zh-CN capture of 2026-09-26 + en-US).
_LABELS: dict[str, str] = {
    "名称": "name", "name": "name",
    "状态": "state", "state": "state",
    "ssid": "ssid",
    "信号": "signal", "signal": "signal",
    "通道": "channel", "信道": "channel", "channel": "channel",
    "波段": "band", "band": "band",
    "身份验证": "auth", "authentication": "auth",
}

_CONNECTED = {"已连接", "connected"}
_UNAVAILABLE = ("没有无线接口", "no wireless interface",
                "wlansvc", "autoconfig")


def _split_fields(text: str) -> dict[str, str]:
    """First ``label: value`` per line, canonical keys only, first wins."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        parts = re.split(r"[:：]", line, maxsplit=1)
        if len(parts) != 2:
            continue
        label, value = parts
        key = _LABELS.get(label.strip().lower())
        if key and key not in fields:
            fields[key] = value.strip()
    return fields


def _quality_percent(raw: str | None) -> float | None:
    if not raw:
        return None
    m = re.search(r"(\d{1,3})", raw)
    return float(m.group(1)) if m and 0 <= int(m.group(1)) <= 100 else None


def _frequency_mhz(band: str | None, channel: str | None) -> float | None:
    if not channel:
        return None
    m = re.search(r"\d+", channel)
    if not m:
        return None
    ch = int(m.group())
    if ch <= 0:
        return None
    b = (band or "").lower()
    if "5" in b or "60" in b:          # "5 GHz" / 6 GHz 的 "60 GHz" 段皆按 5G 规则近似
        return 5000.0 + 5.0 * ch
    return 2407.0 + 5.0 * ch if ch <= 14 else None


def _security(raw: str | None) -> str | None:
    if not raw:
        return None
    r = raw.upper()
    if "WPA3" in r:
        return "wpa3-sae"
    if "WPA2" in r:
        return "wpa2-psk"
    if "WPA" in r:
        return "wpa-psk"
    if "开放" in raw or "OPEN" in r:
        return "open"
    return raw


def parse_interfaces(text: str) -> WirelessLink | None:
    """netsh ``show interfaces`` output -> WirelessLink, or None = no radio.

    Only the first interface block is consumed: the dev box is one WLAN
    card, and guessing which of several to report would be its own lie.
    """
    if not text.strip():
        return None
    lowered = text.lower()
    if any(needle in lowered for needle in _UNAVAILABLE):
        return None
    fields = _split_fields(text)
    state = fields.get("state")
    if state is None:
        return None
    link = WirelessLink(
        connected=state in _CONNECTED,
        interface_name=fields.get("name"),
        security=_security(fields.get("auth")),
    )
    if link.connected:
        link.ssid = fields.get("ssid") or None
        link.quality_percent = _quality_percent(fields.get("signal"))
        link.frequency_mhz = _frequency_mhz(fields.get("band"),
                                            fields.get("channel"))
    return link


def decode_netsh(raw: bytes) -> str:
    """netsh over a pipe answers UTF-8 on recent Windows (dev-box capture,
    2026-09-26); older builds emit the OEM codepage, so GBK is the fallback.
    Decoding wrong silently kills every Chinese label -> honest None."""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


class WinNetBackend(NetBackend):
    """Live wireless link read through ``netsh wlan`` (read-only).

    ``command`` is the netsh argv prefix: default ``("netsh",)`` on Windows;
    WSL2 hands the host its binary under interop as ``netsh.exe``, and the
    reply is still the host's genuine radio (批卅Δ 2026-10-04, same shape
    as the PowerShell Bluetooth probe).
    """

    CAPABILITIES = NET_NAMES

    def __init__(self, *, timeout: float = 5.0,
                 command: Sequence[str] = ("netsh",)) -> None:
        self._timeout = float(timeout)
        self._command = tuple(command)
        self._closed = False

    def capabilities(self) -> set[str]:
        return set(self.CAPABILITIES)

    async def close(self) -> None:
        self._closed = True

    async def _run(self, argv: Sequence[str]) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=self._timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return -1, ""
        # netsh answers in the OEM console codepage (cp936 on zh-CN, not utf-8).
        return proc.returncode or 0, decode_netsh(out)

    async def wireless_link(self) -> WirelessLink | None:
        self._ensure_open()
        rc, out = await self._run([*self._command, "wlan", "show", "interfaces"])
        if rc != 0:
            return None
        return parse_interfaces(out)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("WinNetBackend is closed")
