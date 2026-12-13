"""Feature: ELY 观感与设置面（``/api/v1/ely/*``，E 包 批㊼）。

三件事，都只做“读上游真值 / 写用户旋钮”，不参与终端字节流：

* ``GET  /ely/themes``  —— 12 款主题清单，16+6 色逐字节来自 vendored 文件
  （上游那两款内置 ``ely-dark`` / ``ely-light`` 色值不在随附源码里，2026-11-21 做减法删掉）。
* ``GET  /ely/settings`` —— 当前设置（字段、默认值、量程照 ``src/settings/mod.rs``）。
* ``PUT  /ely/settings`` —— 合并式写入：请求体只带要改的键，其余留原值；
  校验不过回 422，``error`` 就是上游同形的那句话（``line_height is 2.5, outside 1 to 2``），
  前端原样显示，不另编一套文案。
  **字体四键（font_family/font_size/line_height/ligatures）是只读的**：2026-12-12 用户口径
  「单一来源、一处声明就能直接使用」⇒ 真值住在 ``assets/themes/<id>/theme.json``，读面由
  ``theme_packages.overlay`` 盖上，写面摘掉并在响应里点名（见 ``ignored``）。

阻塞读盘/写盘走 ``asyncio.to_thread``，慢盘不拖事件循环；Session + CSRF + Origin
由 ``security_middleware`` 在上游兜住。
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from ...backends import ely_settings, ely_themes, theme_packages
from ..middleware import fail, ok

__all__ = ["register"]

#: 句柄不挂 PanelState：这一面只有文件读写，没有设备，测试直接 monkeypatch 落点即可。
#: 装的是**一个空 dict 当盒子**（照 `ws.py:133` 的写法），之后只改盒子里的内容：
#: aiohttp 4 起，运行期往 `app[...]` 里换值会报 DeprecationWarning。
CACHE_KEY = "ed_ely_settings"


def register(app: web.Application) -> None:
    app[CACHE_KEY] = {}
    app.router.add_get("/api/v1/ely/themes", themes_list)
    app.router.add_get("/api/v1/ely/settings", settings_get)
    app.router.add_put("/api/v1/ely/settings", settings_put)


async def themes_list(request: web.Request) -> web.Response:
    themes = await asyncio.to_thread(ely_themes.all_themes)
    settings = await _current(request)
    return ok({
        "themes": [t.to_dict() for t in themes],
        "default": ely_settings.APP_DEFAULT_THEME,
        "selected": settings.theme,
        "chosen": settings.chosen_theme(dark=_prefers_dark(request)),
        "font": {"family": settings.font_family, "size": settings.font_size,
                 "line_height": settings.line_height, "ligatures": settings.ligatures},
    })


async def settings_get(request: web.Request) -> web.Response:
    return ok({"settings": (await _current(request)).to_dict()})


async def settings_put(request: web.Request) -> web.Response:
    try:
        patch = await request.json()
    except ValueError:
        return fail(400, "body must be a JSON object")
    if not isinstance(patch, dict):
        return fail(400, "body must be a JSON object")
    current = await _raw(request)
    merged = current.to_dict()
    # 字体四键是**只读**的（2026-12-12 用户口径「单一来源，一处声明」）：值住在
    # assets/themes/<id>/theme.json，从这条面写进来也不会生效，所以在这儿摘掉并说明，
    # 而不是默默收下让文件里多出一格永远不会被读到的配置。
    ignored = [k for k in theme_packages.FONT_FIELDS if k in patch]
    merged.update({k: v for k, v in patch.items() if k not in theme_packages.FONT_FIELDS})
    try:
        settings = ely_settings.from_dict(merged)
    except ely_settings.SettingsError as exc:
        return fail(422, str(exc))
    except TypeError as exc:                       # 字段类型不对（bool 当数字之类）
        return fail(422, str(exc))
    path = await asyncio.to_thread(
        lambda: ely_settings.save(settings, drop=theme_packages.FONT_FIELDS))
    _cache(request.app)["raw"] = settings
    return ok({"settings": theme_packages.overlay(settings).to_dict(),
               "saved_to": str(path),
               "ignored": ignored,
               "font_source": "web/desk/assets/themes/<id>/theme.json（改字体用这条："
                              "python -m edesk theme <id>，或直接编辑那份 JSON 后重跑生成器）"})


def _cache(app: web.Application) -> dict:
    return app[CACHE_KEY]


async def _raw(request: web.Request) -> ely_settings.Settings:
    """盘上的原值（缓存）。字体那几格在这里没有意义——它们由主题包覆盖。"""
    cache = _cache(request.app)
    if "raw" in cache:
        return cache["raw"]
    raw = await asyncio.to_thread(ely_settings.load)
    cache["raw"] = raw
    return raw


async def _current(request: web.Request) -> ely_settings.Settings:
    """给消费者看的那一份：盘上原值 + ``theme.json`` 的字体绑定。

    白话：设置文件里不再存字体（写盘时被 ``drop`` 摘掉），谁读设置都由主题包现盖一层，
    于是"改一处声明，终端与各 app 一起变"，且换配色不会把字体换丢。
    """
    return theme_packages.overlay(await _raw(request))


def _prefers_dark(request: web.Request) -> bool:
    """服务端不知道系统外观：前端把 `prefers-color-scheme` 报在查询串上（spec §6.1 的口径）。"""
    return request.query.get("dark", "").lower() in ("1", "true", "yes")
