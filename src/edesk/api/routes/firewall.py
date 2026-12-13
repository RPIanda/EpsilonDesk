"""Feature 5: ufw status and rule management.

`ufw status verbose` is human-oriented output; we parse the few stable
headers, hand the rules through a small line parser, and always ship the
raw text too -- when parsing misses a case the UI shows the truth instead
of a confident blank. Writes are admin-only (spec 11.1) and the rule token
goes through the ops backend's word whitelist before any argv is built.
"""

from __future__ import annotations

import re

from aiohttp import web

from ..middleware import fail, json_body, need_str, ok, require_admin, state_of


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/firewall", firewall_status)
    app.router.add_post("/api/v1/firewall/rules", require_admin(firewall_rule))


_RULE_LINE = re.compile(
    r"^(?P<action>ALLOW|DENY|REJECT|LIMIT)\s+(?P<from>\S+)?"
    r"(?:\s+(?P<to>\S+))?(?:\s+(?P<proto>\S+))?\s*$"
)


def parse_ufw_status(text: str) -> dict:
    parsed: dict = {
        "active": "Status: active" in text,
        "default_incoming": "",
        "default_outgoing": "",
        "rules": [],
        "raw": text,
    }
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Default:"):
            _, _, rest = stripped.partition(":")
            for part in rest.split(","):
                part = part.strip().lower()
                if part.startswith("incoming"):
                    parsed["default_incoming"] = part.split()[-1]
                elif part.startswith("outgoing"):
                    parsed["default_outgoing"] = part.split()[-1]
            continue
        match = _RULE_LINE.match(stripped)
        if match:
            parsed["rules"].append({
                k: v for k, v in match.groupdict().items() if v
            })
    return parsed


async def firewall_status(request: web.Request) -> web.Response:
    state = state_of(request)
    text = await state.ops.ufw_status()
    return ok({"firewall": parse_ufw_status(text)})


async def firewall_rule(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    action = need_str(data, "action", maxlen=8)
    rule = need_str(data, "rule", maxlen=120)
    out = await state.ops.ufw_rule(action, rule)
    state.audit.record(
        f"system.ufw.{action}",
        actor=request.get("ed_principal"), sid=request.get("ed_sid"),
        resource=rule, ip=_peer(request),
    )
    return ok({"action": action, "rule": rule, "output": out.strip()[:2000]})


def _peer(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else (request.remote or "")
