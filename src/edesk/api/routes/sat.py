"""Feature: 桌面唤起绑定（``/api/v1/desk/sat``，SAT）。

只有一条读口：桌面壳登录后取一次绑定表，把「哪把键开哪个程序」装进自己的
热键分发里。写入口**不在 HTTP 面上**——绑定由本机命令
``python -m edesk sat Ctrl+Alt+S htop`` 落盘（2026-11-21 用户口径：这是
后台命令，不是窗口里让用户输入命令的框框），面板只读，因此没有 CSRF 面。

读盘走 executor（与 /ely 同口径）：状态目录可能在慢盘上，一次 read 不许拖事件循环。
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from ...backends import sat
from ..middleware import ok

__all__ = ["register"]


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/desk/sat", bindings)


async def bindings(request: web.Request) -> web.Response:
    rows = await asyncio.to_thread(sat.load)
    return ok({"bindings": [b.to_dict() for b in rows],
               "file": str(sat.path())})
