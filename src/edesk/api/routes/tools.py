"""Feature: 桌面应用在本机 PATH 上的可用性（``/api/v1/desk/tools``）.

一条只读口，服务于桌面壳的缺程序提示：浏览器不知道服务端装了哪些 TUI，
``navigator.platform`` 报的又是客户端系统，所以「这一台机器上哪几款真敲得出来」
只能由服务端 ``shutil.which`` 逐一回答。

写入口不存在：装程序是用户在自己机器上做的事，面板改不了，因此没有 CSRF 面。
"""

from __future__ import annotations

import asyncio
import shutil

from aiohttp import web

from ..middleware import ok

__all__ = ["register"]

#: 桌面壳登记的外来 TUI（与 ``web/desk/js/desktop.js`` 的 APPS 表同名）。
#: 这些程序不随包分发：用户用 ``scripts/install.py`` 或系统包管理器装进 PATH。
DESKTOP_COMMANDS = ("sparkplayer", "pnana", "lazygit", "yazi", "fzf", "glow", "btop")


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/desk/tools", tools)


def _machine_tools() -> list[str]:
    """本机 PATH 上真能找到的那几款，保序。"""
    return [name for name in DESKTOP_COMMANDS if shutil.which(name)]


async def tools(request: web.Request) -> web.Response:
    # which 会走 PATH 上每个目录的 stat，放到事件循环外跑（与 /sat 同口径）。
    return ok({"tools": await asyncio.to_thread(_machine_tools)})
