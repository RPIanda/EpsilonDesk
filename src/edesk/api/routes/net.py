"""Feature 4: network configuration surface (netplan read + try).

v1 ships the *safe half* of the netplan contract: read (``netplan get``) and
the self-reverting ``netplan try`` (admin, re-auth, fail-closed audit, spec
12.2). Free-form YAML editing plus backup/rollback of files under
/etc/netplan stays out of the panel -- one wrong indent on a headless box
means a device nobody can reach, and the 120 s hotspot guard exists precisely
to make that recovery story about reconfiguration, not about the panel
becoming the author of the outage. The deviation is recorded in the design
doc; ``POST /net/rollback`` returns a 501 pointing at the documented manual
flow instead of pretending.
"""

from __future__ import annotations

import asyncio
import re

from aiohttp import web

from ...audit import EVENT_AUTHZ_DENIED, EVENT_SYSTEM_NETPLAN_APPLY
from ..middleware import fail, json_body, ok, require_admin, state_of

_KEY_RE = re.compile(r"^[A-Za-z0-9._-]*$")


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/net/interfaces", interfaces)
    app.router.add_get("/api/v1/net/status", net_status)
    app.router.add_get("/api/v1/net/netplan", netplan_read)
    app.router.add_post("/api/v1/net/try", require_admin(netplan_try))
    app.router.add_post("/api/v1/net/rollback", require_admin(netplan_rollback))


async def interfaces(request: web.Request) -> web.Response:
    state = state_of(request)
    rows = await state.ops.ip_addr()
    slim = [
        {
            "ifname": r.get("ifname", ""),
            "type": r.get("link_type", ""),
            "operstate": r.get("operstate", ""),
            "mtu": r.get("mtu"),
            "addresses": [
                {"family": a.get("family", ""), "local": a.get("local", "")}
                for a in r.get("addr_info", [])
                if isinstance(a, dict)
            ],
        }
        for r in rows
        if isinstance(r, dict)
    ]
    return ok({"interfaces": slim})


async def net_status(request: web.Request) -> web.Response:
    """Active-route status for the top-bar network slot and Ethernet panel.

    ``?ping=0`` skips the two one-shot probes (panel closed: the bar only
    needs the default route); the default keeps them for the open panel.
    """
    state = state_of(request)
    ping = request.query.get("ping", "1").lower() not in ("0", "false", "no")
    status = await state.ops.network_status(ping=ping)
    return ok({"status": status})


async def netplan_read(request: web.Request) -> web.Response:
    state = state_of(request)
    key = request.query.get("key", "")
    if not _KEY_RE.match(key):
        return fail(400, "invalid netplan key")
    text = await state.ops.netplan_get(key)
    return ok({"key": key, "yaml": text})


async def netplan_try(request: web.Request) -> web.Response:
    """``netplan try`` reverts itself if the confirmer never presses enter --
    the only apply path the panel exposes. Re-auth like spec 12.2 demands."""
    state = state_of(request)
    data = await json_body(request)
    principal = str(request.get("ed_principal", ""))
    ip = _peer(request)
    timeout = data.get("timeout", 60)
    if not isinstance(timeout, int) or not 10 <= timeout <= 120:
        return fail(400, "timeout must be an integer in 10-120")
    password = data.get("password")
    if not isinstance(password, str) or not password:
        return fail(401, "password confirmation required")
    result = await asyncio.get_running_loop().run_in_executor(
        None, state.auth.verify, principal, password
    )
    if not result.ok:
        state.audit.record(EVENT_AUTHZ_DENIED, "denied", actor=principal,
                           sid=request.get("ed_sid"), ip=ip,
                           resource="netplan-try", detail={"reason": "re-auth failed"})
        return fail(403, "password confirmation failed")
    out = await state.ops.netplan_try(timeout)
    state.audit.record(EVENT_SYSTEM_NETPLAN_APPLY, actor=principal,
                       sid=request.get("ed_sid"), ip=ip,
                       detail={"mode": "try", "timeout": timeout})
    return ok({"applied": "try", "output": out.strip()[:4000]})


async def netplan_rollback(request: web.Request) -> web.Response:
    return fail(501, "netplan rollback is a manual flow in v1: edit the file "
                     "under /etc/netplan backups, then POST /net/try")


def _peer(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else (request.remote or "")
