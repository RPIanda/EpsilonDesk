"""Feature cluster 2/6/7/8/10 + power verbs (units, info, metrics, time,
sessions, and the island's shutdown/reboot/suspend menu).

Power is the DE greeter menu: reachable *without* a session (option B) so the
login screen can power the machine down like a native desktop would. The gate
that makes that safe (Origin/Referer CSRF defence + actor attribution) lives in
``middleware._power_gate``; here we only validate the verb, write the audit
line *synchronously before* the verb runs (fail-closed: no trail -> no action,
section 7), send a WS goodbye so the island can play its exit frame, and
schedule the command a beat later so the HTTP response reaches the client
before the machine goes down.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import time

from aiohttp import web

from ... import __version__
from ..middleware import fail, json_body, need_str, ok, require_admin, state_of

log = logging.getLogger("edesk.api.system")

POWER_EVENTS = {
    "shutdown": "system.power.shutdown",
    "reboot": "system.power.reboot",
    "suspend": "system.power.suspend",
}


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/system/info", system_info)
    app.router.add_get("/api/v1/metrics", metrics)
    app.router.add_get("/api/v1/units", list_units)
    app.router.add_get("/api/v1/units/{name}", unit_detail)
    app.router.add_post("/api/v1/units/{name}/action", require_admin(unit_action))
    app.router.add_get("/api/v1/time", time_status)
    app.router.add_post("/api/v1/time/timezone", require_admin(set_timezone))
    app.router.add_get("/api/v1/sessions", require_admin(list_sessions))
    app.router.add_delete("/api/v1/sessions/{sid}", require_admin(kick_session))
    app.router.add_post("/api/v1/system/power", power)


# ---------------------------------------------------------------------------
# info / metrics
# ---------------------------------------------------------------------------


async def system_info(request: web.Request) -> web.Response:
    """Anonymous-allowed per design 6.6 -- the splash screen's version line
    is read before login. Contains only non-sensitive identity fields."""
    state = state_of(request)
    info: dict = {
        "hostname": platform.node(),
        "kernel_release": platform.release(),
        "os_pretty_name": "",
        "architecture": platform.machine(),
        "python_version": platform.python_version(),
        "edesk_version": __version__,
        "cpu_core_count": None,
        "memory_total_bytes": None,
        "uptime_seconds": None,
    }
    try:
        ctl = await state.ops.hostnamectl()
        if ctl:
            info["hostname"] = str(ctl.get("hostname") or info["hostname"])
            info["kernel_release"] = str(ctl.get("kernel_version") or info["kernel_release"])
            info["os_pretty_name"] = str(ctl.get("operating_system") or "")
            info["architecture"] = str(ctl.get("architecture") or info["architecture"])
    except Exception as exc:  # noqa: BLE001 -- info must never 500
        log.debug("hostnamectl unavailable: %s", exc)
    if info["os_pretty_name"] == "":
        try:
            for line in open("/etc/os-release", encoding="utf-8"):
                if line.startswith("PRETTY_NAME="):
                    info["os_pretty_name"] = line.split("=", 1)[1].strip().strip('"')
                    break
        except OSError:
            info["os_pretty_name"] = platform.system()
    if state.latest_metrics:
        mem = state.latest_metrics.get("memory") or {}
        cpu = state.latest_metrics.get("cpu") or {}
        info["memory_total_bytes"] = mem.get("total_bytes")
        info["cpu_core_count"] = cpu.get("core_count")
        info["uptime_seconds"] = state.latest_metrics.get("uptime_seconds")
    return ok({"system": info})


async def metrics(request: web.Request) -> web.Response:
    state = state_of(request)
    if state.latest_metrics is None:  # first request before the loop's tick 0
        snapshot = await state.metrics.read()
        state.latest_metrics = snapshot.to_dict()
    return ok({"metrics": state.latest_metrics,
               "link": state.latest_link,
               "guard": state.guard_status})


# ---------------------------------------------------------------------------
# units
# ---------------------------------------------------------------------------


async def list_units(request: web.Request) -> web.Response:
    state = state_of(request)
    unit_type = request.query.get("type", "service")
    raw = request.query.get("all", "1") not in ("0", "false", "")
    units = await state.ops.list_units(unit_type=unit_type, all_units=raw)
    return ok({"units": [u.to_dict() for u in units]})


async def unit_detail(request: web.Request) -> web.Response:
    state = state_of(request)
    props = await state.ops.unit_status(request.match_info["name"])
    return ok({"unit": props})


async def unit_action(request: web.Request) -> web.Response:
    state = state_of(request)
    name = request.match_info["name"]
    data = await json_body(request)
    action = need_str(data, "action", maxlen=10)
    await state.ops.unit_action(action, name)
    state.audit.record(
        f"system.unit.{action}",
        actor=request.get("ed_principal"), sid=request.get("ed_sid"),
        resource=name, ip=_peer(request),
    )
    return ok({"unit": name, "action": action})


# ---------------------------------------------------------------------------
# time / timezone
# ---------------------------------------------------------------------------


async def time_status(request: web.Request) -> web.Response:
    state = state_of(request)
    props = await state.ops.timedate()
    return ok({"time": props})


async def set_timezone(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    zone = need_str(data, "timezone", maxlen=64)
    out = await state.ops.set_timezone(zone)
    state.audit.record("system.time.set_timezone",
                       actor=request.get("ed_principal"), resource=zone,
                       ip=_peer(request))
    return ok({"timezone": zone, "output": out.strip()})


# ---------------------------------------------------------------------------
# sessions (feature 10: view / kick, admin only)
# ---------------------------------------------------------------------------


async def list_sessions(request: web.Request) -> web.Response:
    state = state_of(request)
    now = time.time()
    rows = []
    for sid, note in state.live_sessions.items():
        session = state.sessions.get(sid)
        if session is None:
            continue
        rows.append({
            **note,
            "heartbeat_age_seconds": round(now - session.heartbeat_at, 0),
            "ws_connections": _sid_ws_count(request.app, sid),
        })
    return ok({"sessions": rows})


def _sid_ws_count(app: web.Application, sid: str) -> int:
    from ..ws import WS_KEY

    return sum(1 for conn in app[WS_KEY].values() if conn.sid == sid)


async def kick_session(request: web.Request) -> web.Response:
    state = state_of(request)
    sid = request.match_info["sid"]
    if sid == request.get("ed_sid"):
        return fail(400, "cannot kick your own session")
    session = state.sessions.get(sid)
    if session is None:
        return fail(404, "no such session")
    state.sessions.revoke(sid)
    state.live_sessions.pop(sid, None)
    # Close all terminals owned by this session
    if state.terminal is not None:
        state.terminal.close_for_sid(sid)
    from ..ws import kick_sid

    closed = await kick_sid(request.app, sid)
    state.audit.record("auth.session.revoked", actor=request.get("ed_principal"),
                       sid=sid, resource=session.principal, ip=_peer(request),
                       detail={"closed_sockets": closed})
    return ok({"revoked": True, "closed_sockets": closed})


# ---------------------------------------------------------------------------
# power (island menu)
# ---------------------------------------------------------------------------


async def power(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    action = need_str(data, "action", maxlen=10)
    if action not in POWER_EVENTS:
        return fail(400, f"power action must be one of {sorted(POWER_EVENTS)}")
    # Honest 501 before anything is scheduled: once the drain flies there is
    # no way back, and a box without systemd (Windows dev machine) would only
    # fake the verb -- ops_linux.power_unavailable_reason.
    reason = state.ops.power_unavailable_reason(action)
    if reason:
        return fail(501, reason)
    principal = str(request.get("ed_principal", ""))
    ip = _peer(request)

    event = POWER_EVENTS[action]
    try:
        # Fail closed: the trail must be on disk before the verb fires --
        # a power action would take the async queue down with it (section 7).
        # record_sync bypasses the queue and fsyncs through the sink.
        state.audit.record_sync(event, actor=principal, sid=request.get("ed_sid"),
                                ip=ip, resource=action,
                                detail={"scheduled": True})
    except Exception:  # noqa: BLE001 -- AuditWriteError and friends
        log.exception("audit flush failed; refusing %s", action)
        return fail(500, "audit could not be flushed; action refused")

    from ..ws import drain

    asyncio.get_running_loop().create_task(_fire(request, action))
    asyncio.get_running_loop().create_task(drain(request.app, reason=f"power-{action}"))
    return ok({"action": action, "executing_in_seconds": 2})


async def _fire(request: web.Request, action: str) -> None:
    await asyncio.sleep(2.0)  # let the HTTP reply and goodbye frames flush
    state = state_of(request)
    try:
        await state.ops.power(action)
    except Exception:  # noqa: BLE001 -- already reported via audit below
        log.exception("power %s failed after scheduling", action)
        state.audit.record(f"system.power.{action}.failed", "error",
                           resource=action)


def _peer(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else (request.remote or "")
