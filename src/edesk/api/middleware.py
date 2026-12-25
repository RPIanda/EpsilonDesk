"""The fixed-order security chain plus the request plumbing every route shares.

Chain order is the main spec's (section 12): Origin/Referer -> session ->
authz -> CSRF -> audit. Authz itself is per-route (:func:`require_admin`),
because only the route knows which capability it guards; this module
provides the two always-on stages and the shared helpers.

Everything JSON on ``/api/v1``: backend errors are translated to status
codes here so no route repeats the mapping -- missing tool -> 501, tool
refused -> 502, audit write failure -> 500 (fail-closed), bad parameter ->
400. The session store is synchronous (sqlite + tmpfs files), so all calls
into it hop through the default executor: the event loop must never block
behind a disk write while metrics are due.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import urlsplit

from aiohttp import web

from ..audit import EVENT_AUTHZ_DENIED, AuditWriteError
from ..auth import AuthError
from ..backends.files_fs import FsError
from ..backends.net_nm import NmError
from ..backends.ops_linux import OpsError
from ..session import (
    COOKIE_NAME,
    HOST_COOKIE_NAME,
    SessionStatus,
    generate_csrf_token,
    session_cookie_for_https,
    session_cookie_for_loopback,
)

if TYPE_CHECKING:  # pragma: no cover
    from ..session import Session
    from .app import PanelState

__all__ = [
    "CSRF_HEADER",
    "STATE_KEY",
    "api_error",
    "audit_denied",
    "current_session",
    "error_middleware",
    "fail",
    "json_body",
    "need_str",
    "ok",
    "require_admin",
    "security_middleware",
    "state_of",
    "WS_PATHS",
]

log = logging.getLogger("edesk.api")

#: app key holding the :class:`~edesk.api.app.PanelState`.
STATE_KEY = "ed_state"

#: Header the L2 front end must echo on every mutating call (spec 12.1 #3).
CSRF_HEADER = "X-Edesk-CSRF"

#: WebSocket endpoints sharing the session/Origin chain and excluded from the
#: static-surface CSP branch in error_middleware.
WS_PATHS = frozenset({"/ws", "/ws/audio"})

#: Endpoints reachable without a session. Design 6.6 keeps exactly two
#: anonymous *reads* (splash prefetches) plus login/health; the "scan WiFi
#: before login" auth-free subset stays out of v1, PAM remains mandatory.
PUBLIC_PATHS = frozenset({
    "/api/v1/healthz",
    "/api/v1/login",
    "/api/v1/system/info",
    "/api/v1/wifi/status",
})

#: The DE power menu. Reachable *without* a session (option B: like a native
#: greeter, the login screen can shut the machine down), so it is not in
#: PUBLIC_PATHS -- it gets its own gate that still attributes a logged-in
#: actor for the audit trail. See :func:`security_middleware`.
POWER_PATH = "/api/v1/system/power"

#: Session-boundary helper for page reloads. Not anonymous (the cookie still
#: has to validate) and still origin-gated, but exempt from the *header* check
#: because the reload is precisely what wiped that header from memory. The
#: handler re-mints the token; see routes/auth.py::session_renew.
CSRF_RENEW_PATH = "/api/v1/session/renew"

_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def state_of(target: "web.Request | web.Application") -> "PanelState":
    """Accept either a Request or the Application itself."""
    app = target.app if isinstance(target, web.Request) else target
    return app[STATE_KEY]


def ok(payload: dict[str, Any] | None = None, *, status: int = 200) -> web.Response:
    body = {"ok": True}
    if payload:
        body.update(payload)
    return web.json_response(body, status=status, dumps=_dumps)


def fail(status: int, message: str, **extra: Any) -> web.Response:
    body = {"ok": False, "error": message}
    body.update(extra)
    return web.json_response(body, status=status, dumps=_dumps)


def _dumps(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


async def json_body(request: web.Request) -> dict:
    """Strict-ish body reader: JSON object or ValueError (-> 400 upstream)."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("request body must be a JSON object")
    return body


def need_str(data: dict, key: str, *, maxlen: int = 255) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value or len(value) > maxlen:
        raise ValueError(f"{key} must be a non-empty string (<= {maxlen})")
    return value


def api_error(request: web.Request, exc: Exception) -> web.Response:
    """Translate backend exceptions to the shared status mapping."""
    if isinstance(exc, OpsError) or isinstance(exc, NmError):
        unavailable = bool(getattr(exc, "unavailable", False))
        if unavailable:
            return fail(501, f"unavailable: {exc}")
        return fail(502, f"command failed: {exc}")
    if isinstance(exc, FsError):
        # FsError carries its own status (批二十拆沙箱后由文件面直接判定)；
        # extras (current_mtime_ns) pass through.
        return fail(exc.status, str(exc), **exc.extra)
    if isinstance(exc, AuditWriteError):
        # Fail closed: an action whose trail cannot be written is refused.
        return fail(500, "audit write failed; action refused")
    if isinstance(exc, AuthError):
        return fail(500, "authentication subsystem error")
    if isinstance(exc, ValueError):
        return fail(400, str(exc))
    log.exception("unhandled error on %s %s", request.method, request.path)
    return fail(500, "internal error")


# ---------------------------------------------------------------------------
# Stage helpers
# ---------------------------------------------------------------------------


def current_session(request: web.Request) -> "Session | None":
    return request.get("ed_session")


def require_admin(handler: Callable[[web.Request], Awaitable[web.Response]]):
    """Route decorator: admin principals only (authz stage of the chain)."""

    async def wrapped(request: web.Request) -> web.Response:
        if not request.get("ed_admin"):
            audit_denied(request, "admin-only endpoint")
            return fail(403, "admin privileges required")
        return await handler(request)

    wrapped.__name__ = getattr(handler, "__name__", "admin_handler")
    return wrapped


def audit_denied(request: web.Request, reason: str) -> None:
    state = state_of(request)
    state.audit.record(
        EVENT_AUTHZ_DENIED,
        actor=request.get("ed_principal"),
        sid=request.get("ed_sid"),
        ip=_peer_ip(request),
        resource=request.path,
        detail={"reason": reason, "method": request.method},
    )


def _peer_ip(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else request.remote or ""


def _origin_matches(request: web.Request) -> bool:
    """CSRF defence layer 2: a present Origin/Referer must name this host."""
    origin = request.headers.get("Origin", "")
    if not origin:
        referer = request.headers.get("Referer", "")
        if not referer:
            # Non-browser clients send neither; the CSRF header still applies.
            return True
        origin = referer
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if not parsed.netloc:
        return False
    return parsed.netloc.lower() == request.host.lower()


def _session_id(request: web.Request) -> str:
    return (request.cookies.get(HOST_COOKIE_NAME)
            or request.cookies.get(COOKIE_NAME)
            or "")


async def _implicit_session(request: web.Request, state: "PanelState") -> "Session":
    """2026-12-05 用户口径「不要登录，开机即用」：没有可用会话时不再回 401，
    直接就地铸一个本机管理员会话（principal=local, admin=True）。

    这是把鉴权从「掌机进门的门槛」降级成「局域网内谁连上都算主人」——用户在被明确
    告知后果（同网段任何设备打开本页都能驱动这台机器的真终端、可执行任意命令）之后
    仍然选了这条，所以这里不再加提示、不再留回退开关。要恢复 401 语义见
    tests/test_api.py 里那组「implicit LAN session」断言。

    铸出来的会话带 CSRF 令牌：POST/PUT/DELETE 那一关（见下面 _MUTATING 分支）
    照旧要令牌，令牌由前端 renewCsrf 用 cookie 取回，写能力不因免登录而降级。
    """
    session = await asyncio.get_running_loop().run_in_executor(
        None,
        lambda: state.sessions.create(
            "local",
            user_agent=request.headers.get("User-Agent", ""),
            client_ip=_peer_ip(request),
            attributes={"admin": True, "csrf": generate_csrf_token()},
        ),
    )
    return session


def _implicit_cookie(request: web.Request, sid: str) -> str:
    """按传输层挑 cookie 形态：https 走 __Host-/Secure，回环 http 走裸名（同 auth.login）。"""
    return (session_cookie_for_https(sid) if request.scheme == "https"
            else session_cookie_for_loopback(sid))


# ---------------------------------------------------------------------------
# Middlewares
# ---------------------------------------------------------------------------


#: Static-surface CSP (main spec 12.3): no inline script, no remote origins,
#: no framing. API replies carry JSON, no CSP needed. ``static._index`` may
#: extend script-src with a 'sha256-...' source for the importmap block.
STATIC_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
)


@web.middleware
async def error_middleware(request: web.Request, handler) -> web.Response:
    try:
        response = await handler(request)
    except web.HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 -- the translation table is the point
        if request.path.startswith("/api/"):
            return api_error(request, exc)
        raise
    if not request.path.startswith("/api/") and request.path not in WS_PATHS:
        # Static surface: the zero-build front end forbids inline script and
        # framing (main spec 12.3).
        response.headers.setdefault("Content-Security-Policy", STATIC_CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


async def _power_gate(request: web.Request, handler, state: "PanelState",
                      sid: str) -> web.Response:
    """Auth-optional gate for the DE power menu (option B).

    The login screen must be able to shut the machine down without a session,
    exactly like a native greeter. But the JSON body is *not* a CSRF defence on
    its own (a cross-site attacker can smuggle it as a CORS-simple
    ``text/plain`` request that never triggers a preflight), so a mismatching
    Origin/Referer is refused here. When a session cookie does happen to be
    present we still attribute the actor so the fail-closed audit names a
    person instead of an empty principal.
    """
    if not _origin_matches(request):
        audit_denied(request, "power origin mismatch")
        return fail(403, "origin mismatch")
    if sid:
        user_agent = request.headers.get("User-Agent", "")
        peer = _peer_ip(request)
        validate = lambda: state.sessions.validate(  # noqa: E731
            sid, user_agent=user_agent, client_ip=peer
        )
        session, status = await asyncio.get_running_loop().run_in_executor(
            None, validate
        )
        if session is not None and status is SessionStatus.VALID:
            request["ed_session"] = session
            request["ed_sid"] = session.sid
            request["ed_principal"] = session.principal
            request["ed_admin"] = bool(session.attributes.get("admin"))
    return await handler(request)


@web.middleware
async def security_middleware(request: web.Request, handler) -> web.Response:
    path = request.path
    if not (path.startswith("/api/v1") or path in WS_PATHS):
        return await handler(request)
    if path in PUBLIC_PATHS:
        return await handler(request)

    state = state_of(request)
    sid = _session_id(request)

    if path == POWER_PATH:
        return await _power_gate(request, handler, state, sid)

    user_agent = request.headers.get("User-Agent", "")
    peer = _peer_ip(request)
    session = None
    status = None
    if sid:
        validate = lambda: state.sessions.validate(  # noqa: E731
            sid, user_agent=user_agent, client_ip=peer
        )
        session, status = await asyncio.get_running_loop().run_in_executor(None, validate)
        if status is SessionStatus.HIJACK_SUSPECT:
            state.audit.record(
                "auth.session.hijack_suspect",
                actor=session.principal if session else None,
                sid=sid,
                ip=_peer_ip(request),
                resource=path,
            )

    # 免登录（2026-12-05）：没有 cookie、cookie 过期、cookie 被注销——三种情况一律
    # 就地铸一个新会话并把 Set-Cookie 挂在响应上，下一次请求就复用它，不再回 401。
    implicit = ""
    if session is None or status is not SessionStatus.VALID:
        session = await _implicit_session(request, state)
        implicit = _implicit_cookie(request, session.sid)

    request["ed_session"] = session
    request["ed_sid"] = session.sid
    request["ed_principal"] = session.principal
    request["ed_admin"] = bool(session.attributes.get("admin"))

    if request.method in _MUTATING:
        if not _origin_matches(request):
            audit_denied(request, "origin mismatch")
            return _with_cookie(fail(403, "origin mismatch"), implicit)
        # The reload-renew call is the one mutating endpoint that cannot carry
        # the header it is asking for -- see CSRF_RENEW_PATH. The session cookie
        # was already validated above and Origin is pinned to this host.
        if path != CSRF_RENEW_PATH:
            expected = str(session.attributes.get("csrf", ""))
            supplied = request.headers.get(CSRF_HEADER, "")
            if not expected or not hmac.compare_digest(expected, supplied):
                audit_denied(request, "csrf token mismatch")
                return _with_cookie(fail(403, "csrf token mismatch"), implicit)

    return _with_cookie(await handler(request), implicit)


def _with_cookie(response, cookie: str):
    """把铸出来的会话 cookie 挂回响应（含 403 那两条）：不挂的话，写失败的页面
    每按一次按钮就多铸一条会话，sqlite 会被越写越大。"""
    if cookie and isinstance(response, web.Response):
        response.headers.add("Set-Cookie", cookie)
    return response
