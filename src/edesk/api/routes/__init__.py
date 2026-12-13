"""``/api/v1`` route families, one module per feature cluster (design 4.1).

Assembly rule: these modules import aiohttp for routing only -- all data
comes from the injected backends on ``PanelState``, all serialisation goes
through ``model.to_dict`` shapes. That keeps every route drivable by mock
backends in tests without a radio, systemd or PAM. Shared request helpers
live in :mod:`edesk.api.middleware` (single plumbing point).
"""

from __future__ import annotations

from aiohttp import web

from . import auth, bluetooth, ely, firewall, fs, logs, net, sat, system, tools, wifi


def setup_routes(app: web.Application) -> None:
    auth.register(app)
    system.register(app)
    bluetooth.register(app)
    fs.register(app)
    # Git 两面（只读 /git 与写面 /git-write）随 Git App 与终端右抽屉一起退役
    # （2026-11-21 用户口径「做减法」，隔离在 tmp/removed-2026-11-21/）。
    ely.register(app)
    sat.register(app)
    tools.register(app)
    logs.register(app)
    net.register(app)
    firewall.register(app)
    wifi.register(app)
