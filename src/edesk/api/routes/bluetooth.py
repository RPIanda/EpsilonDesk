"""Bluetooth endpoints: honest adapter status + powered toggle.

Contract notes:
- Both require a session (the anonymous-read allowlist stays at exactly two
  entries); the toggle additionally requires admin + CSRF like the wifi
  writes;
- No hardware => status answers present=false (200, not an error: absence is
  a real state) and the toggle answers 501;
- rfkill refusing (no root) surfaces as 502 with its first stderr line,
  never a fake success.
"""

from __future__ import annotations

import logging

from aiohttp import web

from ...audit import EVENT_SYSTEM_BLUETOOTH_TOGGLE
from ...bluetooth import BluetoothError
from ..middleware import fail, json_body, ok, require_admin, state_of

log = logging.getLogger("edesk.api.bluetooth")


def register(app: web.Application) -> None:
    base = "/api/v1/bluetooth"
    app.router.add_get(f"{base}/status", status)
    app.router.add_post(f"{base}/toggle", require_admin(toggle))


def _peer(request: web.Request) -> str:
    return request.remote or ""


async def status(request: web.Request) -> web.Response:
    state = state_of(request)
    if state.bluetooth is None:      # hand-built PanelState without the service
        return ok({"bluetooth": {"present": False, "powered": None, "source": "none"}})
    try:
        payload = await state.bluetooth.status()
    except BluetoothError as exc:
        return fail(exc.status, str(exc))
    except Exception as exc:  # noqa: BLE001 -- status never 500s on a radio glitch
        log.warning("bluetooth status read failed: %s", exc)
        payload = {"present": False, "powered": None, "source": "error"}
    return ok({"bluetooth": payload})


async def toggle(request: web.Request) -> web.Response:
    state = state_of(request)
    if state.bluetooth is None:
        return fail(501, "未检测到蓝牙硬件")
    data = await json_body(request)
    on = bool(data.get("on"))
    try:
        payload = await state.bluetooth.set_powered(on)
    except BluetoothError as exc:
        return fail(exc.status, str(exc))
    state.audit.record(EVENT_SYSTEM_BLUETOOTH_TOGGLE,
                       actor=request.get("ed_principal"),
                       sid=request.get("ed_sid"), ip=_peer(request),
                       detail={"on": on})
    return ok({"bluetooth": payload})
