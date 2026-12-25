"""L2 hosting: serve ``web/`` with the frozen CSP header.

Zero build, zero CDN (red line): the front end is the source tree. The CSP
disallows inline script and remote origins. A CSP-enforcing browser treats
``<script type="importmap">`` as inline script, so ``_index`` hashes the
importmap body it is about to serve and ships it as a ``'sha256-...'``
script-src -- strictness stays, the map still resolves. The base header is
applied by the error middleware (one choke point); this module resolves the
root, maps files, and adds the document-level hash.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from pathlib import Path

from aiohttp import web

log = logging.getLogger("edesk.api.static")

__all__ = ["resolve_static_root", "setup_static"]

#: web/ ships three directories beside index.html.
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webmanifest": "application/manifest+json",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    # 内置演示音（Media 规范 §5.1）走静态面直出。类型必须钉死：兜底路径交给
    # FileResponse 的 mimetypes 就是平台轮盘，Windows 注册表与 Linux mime.types
    # 对 .wav 的答法不一致，而 <audio> 只认 audio/*。
    ".wav": "audio/wav",
}


def resolve_static_root(config) -> Path:
    """``[server].static_root`` wins; the default is the tree beside the
    installed package (``src/edesk/api`` -> repo ``web/``)."""
    explicit = str(getattr(config.server, "static_root", "") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path(__file__).resolve().parents[3] / "web"


def setup_static(app: web.Application) -> None:
    from .middleware import STATE_KEY

    root = resolve_static_root(app[STATE_KEY].config)
    app["ed_static_root"] = root
    app.router.add_get("/", _index)
    # Registered last so /api/v1/* and /ws keep priority. Hand-rolled instead
    # of add_static (3.14 dropped its content_types hook, and .mjs mapping is
    # platform roulette) -- traversal is impossible: the name is resolved and
    # matched against the root before anything opens it.
    app.router.add_get("/{tail:.*}", _asset)
    if not root.is_dir():  # pragma: no cover -- broken install, degrade loudly
        log.warning("static root %s does not exist", root)


_IMPORTMAP_RE = re.compile(r'<script type="importmap">(?P<body>.*?)</script>', re.S)
_HTML_TAG_RE = re.compile(r"<html\b[^>]*>", re.I)
_ELY_THEME_RE = re.compile(r'\sdata-ely-theme="[^"]*"', re.I)


def _ely_theme_attr() -> str:
    """`` data-ely-theme="..."`` for the document's ``<html>`` tag, or "" .

    Why the server writes it (2026-12-06): the theme id used to reach ``<html>``
    only from ``ely-settings.js``, and that module refreshes when a *terminal*
    mounts. Every paint before that round trip used the un-themed palette -- the
    user saw cream window shells flip to Tokyo Night on entry ("启动闪白").
    Serving the attribute with the document removes the flip entirely: the very
    first styled frame is themed. ``prefersDark`` still refines it client-side
    when a ``dark_theme`` is configured, which is one honest correction rather
    than the initial wrong color.

    The id is validated against the built-in theme list, so a hand-edited
    settings file cannot smuggle markup into the tag.
    """
    from ..backends import ely_settings, ely_themes

    try:
        theme = ely_settings.load().theme
    except Exception:  # noqa: BLE001 -- unreadable settings: serve the file as-is
        return ""
    if not theme or not ely_themes.known(theme):
        return ""
    return f' data-ely-theme="{theme}"'


def _theme_the_document(html_text: str) -> str:
    attr = _ely_theme_attr()
    if not attr:
        return html_text
    match = _HTML_TAG_RE.search(html_text)
    if not match:
        return html_text
    tag = match.group(0)
    if _ELY_THEME_RE.search(tag):
        tag = _ELY_THEME_RE.sub(lambda _: attr, tag, count=1)
    else:
        tag = tag[:-1] + attr + ">"
    return html_text[:match.start()] + tag + html_text[match.end():]


def _csp_for_document(html_text: str) -> str:
    """STATIC_CSP, with a sha256 source added for the importmap block.

    The hash covers the exact bytes between the tags -- browsers hash the
    text node of the element, and this file is served verbatim, so the two
    agree. No importmap (trimmed build) simply keeps the base header.
    """
    from .middleware import STATIC_CSP

    match = _IMPORTMAP_RE.search(html_text)
    if not match:
        return STATIC_CSP
    digest = base64.b64encode(
        hashlib.sha256(match.group("body").encode("utf-8")).digest()
    ).decode("ascii")
    return STATIC_CSP.replace(
        "script-src 'self'", f"script-src 'self' 'sha256-{digest}'"
    )


#: The panel is served over LAN from a folder that *is* the source tree:
#: front-end files change between server restarts, and browsers apply
#: heuristic freshness (Last-Modified with no Cache-Control) -- on
#: 2026-09-25 a user reload got a whole stale module graph from cache.
#: Revalidate everything; local transfers make the cost irrelevant.
_CACHE = "no-cache"


def _document(page: Path) -> web.Response:
    """Read an HTML document, pin its theme, ship it with the importmap hash."""
    html = _theme_the_document(page.read_text(encoding="utf-8"))
    return web.Response(
        text=html,
        headers={"Content-Type": "text/html; charset=utf-8",
                 "Content-Security-Policy": _csp_for_document(html),
                 "Cache-Control": _CACHE},
    )


_PHONE_UA_RE = re.compile(r"iPhone|iPod", re.I)
_TABLET_UA_RE = re.compile(r"iPad|Tablet", re.I)
_ANDROID_RE = re.compile(r"Android", re.I)
_MOBILE_RE = re.compile(r"Mobile", re.I)


def _device_of_ua(ua: str) -> str:
    """与 web/desk/js/device.js 同一套手机/平板判定（服务端只用来分流手机）。"""
    text = ua or ""
    if _PHONE_UA_RE.search(text):
        return "phone"
    if _TABLET_UA_RE.search(text):
        return "tablet"
    if _ANDROID_RE.search(text):
        return "phone" if _MOBILE_RE.search(text) else "tablet"
    return "desktop"


def _is_phone(request: web.Request) -> bool:
    return _device_of_ua(request.headers.get("User-Agent", "")) == "phone"


def _pick_document(request: web.Request, page: Path) -> Path:
    """手机 UA 打开 index 文档时改送同目录的 mobile.html（不存在则原样）。"""
    if page.name == "index.html" and _is_phone(request):
        mobile = page.with_name("mobile.html")
        if mobile.is_file():
            return mobile
    return page


async def _index(request: web.Request) -> web.Response:
    root = request.app["ed_static_root"]
    page = root / "index.html"
    if not page.is_file():
        # v1 retired (2026-09-25); v2 renamed to desk (2026-10-03):
        # the panel lives in web/desk/. Send visitors there.
        raise web.HTTPFound("/desk/index.html")
    return _document(_pick_document(request, page))


async def _asset(request: web.Request) -> web.Response:
    root: Path = request.app["ed_static_root"]
    tail = request.match_info["tail"]
    from .middleware import WS_PATHS

    if request.path.startswith("/api/") or request.path in WS_PATHS:
        raise web.HTTPNotFound(text="no such endpoint")
    if tail == "v2" or tail.startswith("v2/"):
        # old bookmarks: /v2/... -> 301 -> /desk/...
        raise web.HTTPMovedPermanently("/desk/" + tail[3:].lstrip("/"))
    candidate = (root / tail).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise web.HTTPNotFound() from None
    if not candidate.is_file():
        # directory index: /desk/ opens /desk/index.html (same document CSP).
        # Without this the trailing-slash URL 404s -- aiohttp's add_static
        # does it, our hand-rolled router must too (kiosk opens /desk/).
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return _document(_pick_document(request, candidate / "index.html"))
        raise web.HTTPNotFound()
    if candidate.name == "index.html":
        candidate = _pick_document(request, candidate)
    kind = _CONTENT_TYPES.get(candidate.suffix.lower())
    headers = {"Content-Type": kind} if kind else {}
    headers["Cache-Control"] = _CACHE
    return web.FileResponse(candidate, headers=headers)
