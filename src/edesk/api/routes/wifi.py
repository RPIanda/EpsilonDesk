"""WiFi endpoint family (this design's section 3.5), the multi-network and
hotspot management surface.

Contract notes:
- ``GET /status`` is one of the two anonymous reads (section 6.6); everything
  else requires the session, writes require admin + CSRF (middleware).
- The AP password never appears in any response or audit detail; the manual
  hotspot toggle reuses the very credentials the boot guard was given.
- ``ap_band=na`` failing with "not supported" retries once on ``bg`` -- the
  one sanctioned auto-retry (section 5 note), because the alternative is a
  hotspot that silently never opens on 5G-challenged boards.
"""

from __future__ import annotations

import logging
import time

from aiohttp import web

from ...audit import (
    EVENT_SYSTEM_WIFI_HOTSPOT_DOWN,
    EVENT_SYSTEM_WIFI_HOTSPOT_UP,
    EVENT_SYSTEM_WIFI_PROFILE_ADD,
    EVENT_SYSTEM_WIFI_PROFILE_DELETE,
)
from ..middleware import fail, json_body, ok, require_admin, state_of

log = logging.getLogger("edesk.api.wifi")

_AP_ACTIVE_TTL = 5.0  # seconds; hotspot_active spawns nmcli too


def register(app: web.Application) -> None:
    base = "/api/v1/wifi"
    app.router.add_get(f"{base}/status", status)
    app.router.add_get(f"{base}/networks", networks)
    app.router.add_post(f"{base}/networks", require_admin(add_network))
    app.router.add_get(f"{base}/profiles", profiles)
    app.router.add_patch(base + "/profiles/{name}", require_admin(patch_profile))
    app.router.add_delete(base + "/profiles/{name}", require_admin(delete_profile))
    app.router.add_post(f"{base}/connect", require_admin(connect))
    app.router.add_post(f"{base}/disconnect", require_admin(disconnect))
    app.router.add_post(f"{base}/hotspot", require_admin(hotspot))


def _ctrl(request: web.Request):
    wifi = state_of(request).wifi
    return wifi


async def status(request: web.Request) -> web.Response:
    state = state_of(request)
    link = None
    try:
        wireless = await state.net.wireless_link()
        link = wireless.to_dict() if wireless is not None else None
    except Exception as exc:  # noqa: BLE001 -- status never 500s on a radio glitch
        log.warning("wifi status link read failed: %s", exc)
    hotspot_active = False
    if state.wifi is not None:
        cached = state.ap_active_cache
        if time.monotonic() - cached[0] < _AP_ACTIVE_TTL:
            hotspot_active = cached[1]
        else:
            try:
                hotspot_active = await state.wifi.hotspot_active()
            except Exception:  # noqa: BLE001
                hotspot_active = False
            state.ap_active_cache = (time.monotonic(), hotspot_active)
    return ok({
        "link": link,
        "hotspot_active": hotspot_active,
        "hotspot_ssid": state.ap_ssid if hotspot_active else None,
        "guard": state.guard_status or {"phase": "disabled"},
        "managed": state.wifi is not None,
    })


async def networks(request: web.Request) -> web.Response:
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    rescan = request.query.get("rescan", "0") in ("1", "true", "yes")
    rows = await wifi.scan(rescan=rescan)
    return ok({"networks": [n.to_dict() for n in rows], "rescan": rescan})


async def add_network(request: web.Request) -> web.Response:
    """Remember {ssid, password?, hidden?, priority?} and connect (spec:
    save + connect as one user intent)."""
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    data = await json_body(request)
    ssid = data.get("ssid")
    if not isinstance(ssid, str) or not ssid or len(ssid.encode("utf-8")) > 31:
        return fail(400, "ssid must be a non-empty string of <= 31 bytes")
    password = data.get("password")
    if password is not None and not isinstance(password, str):
        return fail(400, "password must be a string when present")
    hidden = bool(data.get("hidden", False))
    priority = data.get("priority")
    if priority is not None and (isinstance(priority, bool) or not isinstance(priority, int)):
        return fail(400, "priority must be an integer")
    profile = await wifi.remember(ssid, password, hidden=hidden, priority=priority)
    await wifi.connect_profile(profile)
    state_of(request).audit.record(
        EVENT_SYSTEM_WIFI_PROFILE_ADD,
        actor=request.get("ed_principal"), sid=request.get("ed_sid"),
        resource=profile,
        detail={"ssid": ssid, "hidden": hidden},  # password: never, spec 12.4
    )
    return ok({"profile": profile, "ssid": ssid, "connecting": True})


async def profiles(request: web.Request) -> web.Response:
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    rows = await wifi.list_profiles()
    return ok({"profiles": [p.to_dict() for p in rows]})


async def patch_profile(request: web.Request) -> web.Response:
    """Change priority or reconnect. Renaming a profile is a documented v1.x
    deferral (nmcli con modify connection.name risks NM auto-recreate)."""
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    name = request.match_info["name"]
    data = await json_body(request)
    did = False
    if "priority" in data:
        priority = data["priority"]
        if isinstance(priority, bool) or not isinstance(priority, int):
            return fail(400, "priority must be an integer")
        await wifi.set_priority(name, priority)
        did = True
    if data.get("connect"):
        await wifi.connect_profile(name)
        did = True
    if not did:
        return fail(400, "nothing to do: send priority and/or connect")
    state_of(request).audit.record(
        "system.wifi.profile_modify", actor=request.get("ed_principal"),
        sid=request.get("ed_sid"), resource=name,
        detail={k: v for k, v in data.items() if k != "password"},
    )
    return ok({"profile": name})


async def delete_profile(request: web.Request) -> web.Response:
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    name = request.match_info["name"]
    await wifi.forget(name)
    state_of(request).audit.record(
        EVENT_SYSTEM_WIFI_PROFILE_DELETE, actor=request.get("ed_principal"),
        sid=request.get("ed_sid"), resource=name,
    )
    return ok({"forgotten": name})


async def connect(request: web.Request) -> web.Response:
    """Connect to an already saved network by SSID."""
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    data = await json_body(request)
    ssid = data.get("ssid")
    if not isinstance(ssid, str) or not ssid or len(ssid.encode("utf-8")) > 31:
        return fail(400, "ssid must be a non-empty string of <= 31 bytes")
    rows = await wifi.list_profiles()
    match = next((p for p in rows if p.ssid == ssid), None)
    if match is None:
        return fail(404, "network is not saved; add it first")
    await wifi.connect_profile(match.name)
    state_of(request).audit.record("system.wifi.connect",
                                   actor=request.get("ed_principal"),
                                   sid=request.get("ed_sid"), resource=match.name)
    return ok({"profile": match.name, "connecting": True})


async def disconnect(request: web.Request) -> web.Response:
    """Drop the wireless association via ``nmcli device disconnect``. The
    device name comes from the live link read, never from the request body,
    so a client can never name an arbitrary interface."""
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    state = state_of(request)
    link = None
    try:
        link = await state.net.wireless_link()
    except Exception as exc:  # noqa: BLE001 -- honest refusal beats a 500
        log.warning("wifi disconnect link read failed: %s", exc)
    if link is None or not link.interface_name:
        return fail(409, "找不到可断开的 Wi-Fi 设备")
    await wifi.device_down(link.interface_name)
    state.ap_active_cache = (time.monotonic(), False)  # device down takes the AP too
    state.audit.record("system.wifi.disconnect",
                       actor=request.get("ed_principal"),
                       sid=request.get("ed_sid"), resource=link.interface_name)
    return ok({"disconnected": link.interface_name})


async def hotspot(request: web.Request) -> web.Response:
    wifi = _ctrl(request)
    if wifi is None:
        return fail(501, "no NetworkManager on this system")
    state = state_of(request)
    data = await json_body(request)
    action = data.get("action")
    if action == "off":
        await wifi.hotspot_down()
        state.ap_active_cache = (time.monotonic(), False)
        state.audit.record(EVENT_SYSTEM_WIFI_HOTSPOT_DOWN,
                           actor=request.get("ed_principal"),
                           sid=request.get("ed_sid"), ip=_peer(request))
        return ok({"hotspot": "off"})
    if action != "on":
        return fail(400, "action must be 'on' or 'off'")
    band = state.config.wifi.ap_band
    try:
        await wifi.hotspot_up(ssid=state.ap_ssid, password=state.ap_password, band=band)
    except Exception as exc:  # noqa: BLE001 -- inspect NM's refusal
        if band == "na" and "not supported" in str(exc).lower():
            log.warning("5G AP unsupported; retrying hotspot on 2.4G")
            await wifi.hotspot_up(ssid=state.ap_ssid, password=state.ap_password,
                                  band="bg")
        else:
            raise
    state.ap_active_cache = (time.monotonic(), True)
    state.audit.record(EVENT_SYSTEM_WIFI_HOTSPOT_UP,
                       actor=request.get("ed_principal"),
                       sid=request.get("ed_sid"), ip=_peer(request),
                       detail={"ssid": state.ap_ssid})  # never the password
    return ok({"hotspot": "on", "ssid": state.ap_ssid,
               "hint": "connect and open https://10.42.0.1:8443"})


def _peer(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else (request.remote or "")
