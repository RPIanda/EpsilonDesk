"""Login / logout / whoami / healthz -- the session boundary (PAM feature 1).

Login order is the pinned one: verify -> create -> rotate (anti-fixation) ->
audit -> Set-Cookie with the CSRF token in the *body* (never a cookie, spec
12.1 layer 3). PAM is blocking, so verification hops to the default
executor; the sqlite-backed LoginGuard makes password spraying expensive
(5 tries, 15-minute window, per principal).
"""

from __future__ import annotations

import asyncio
import logging
import time

from aiohttp import web

from ... import __version__
from ...audit import (
    EVENT_AUTH_CSRF_RENEWED,
    EVENT_AUTH_LOGIN_FAILURE,
    EVENT_AUTH_LOGIN_SUCCESS,
    EVENT_AUTH_LOGOUT,
    EVENT_AUTH_SESSION_ROTATED,
)
from ...auth import AuthResult
from ...session import generate_csrf_token, session_cookie_for_https, session_cookie_for_loopback
from ..middleware import fail, json_body, need_str, ok, state_of

log = logging.getLogger("edesk.api.auth")


def register(app: web.Application) -> None:
    app.router.add_post("/api/v1/login", login)
    app.router.add_post("/api/v1/logout", logout)
    app.router.add_post("/api/v1/session/renew", session_renew)
    app.router.add_get("/api/v1/me", me)
    app.router.add_get("/api/v1/healthz", healthz)


async def login(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    username = need_str(data, "username", maxlen=64)
    password = data.get("password")
    if not isinstance(password, str) or not 1 <= len(password) <= 4096:
        return fail(400, "password must be a string")

    remaining = state.guard.locked_remaining(username)
    if remaining > 0:
        return fail(429, "too many failed logins", retry_after_seconds=round(remaining))

    result: AuthResult = await asyncio.get_running_loop().run_in_executor(
        None, state.auth.verify, username, password
    )
    ip = _peer(request)
    agent = request.headers.get("User-Agent", "")[:256]

    if not result.ok:
        attempts = state.guard.record_failure(username)
        state.audit.record(
            EVENT_AUTH_LOGIN_FAILURE, "denied",
            actor=username, ip=ip, detail={"attempt": attempts},
        )
        locked = state.guard.locked_remaining(username)
        status = 429 if locked > 0 else 401
        return fail(status, "invalid credentials",
                    **({"retry_after_seconds": round(locked)} if locked else {}))

    state.guard.record_success(username)
    csrf = generate_csrf_token()
    session = state.sessions.create(
        username, user_agent=agent, client_ip=ip,
        attributes={"admin": bool(result.admin), "csrf": csrf},
    )
    rotated = state.sessions.rotate(session.sid) or session
    state.audit.record(EVENT_AUTH_LOGIN_SUCCESS, actor=username,
                       sid=rotated.sid, ip=ip, detail={"admin": bool(result.admin)})
    state.audit.record(EVENT_AUTH_SESSION_ROTATED, actor=username,
                       sid=rotated.sid, resource=session.sid)
    _note_session(state, rotated)

    cookie = (session_cookie_for_https(rotated.sid) if _is_https(request)
              else session_cookie_for_loopback(rotated.sid))
    response = ok({
        "username": username,
        "admin": bool(result.admin),
        "csrf": csrf,
        "idle_timeout_seconds": state.sessions.policy.idle_timeout,
    })
    response.headers["Set-Cookie"] = cookie
    return response


async def logout(request: web.Request) -> web.Response:
    state = state_of(request)
    sid = str(request.get("ed_sid", ""))
    if sid:
        state.sessions.revoke(sid)
        state.live_sessions.pop(sid, None)
        # Close all terminals owned by this session
        if state.terminal is not None:
            state.terminal.close_for_sid(sid)
        state.audit.record(EVENT_AUTH_LOGOUT, actor=request.get("ed_principal"), sid=sid,
                           ip=_peer(request))
    from ...session import COOKIE_NAME, HOST_COOKIE_NAME

    response = ok()
    for name in (COOKIE_NAME, HOST_COOKIE_NAME):
        response.headers.add("Set-Cookie", f"{name}=; Max-Age=0; Path=/")
    return response


async def session_renew(request: web.Request) -> web.Response:
    """Re-mint the CSRF token for a cookie-authenticated session (page reload).

    A reload keeps the session cookie but wipes the front end's in-memory
    token, which is the *only* place the token lives (spec 12.1 layer 3).
    Without this channel a refresh would strand a valid session in read-only
    mode. The security middleware already validated the cookie, pinned
    Origin/Referer to this host, and exempted exactly this path from the
    header check. The response body is unreadable cross-origin (this server
    sends no CORS headers), so issuing a token here leaks nothing.
    """
    state = state_of(request)
    sid = str(request.get("ed_sid", ""))
    csrf = await asyncio.get_running_loop().run_in_executor(
        None, state.sessions.renew_csrf, sid
    )
    if not csrf:
        return fail(401, "session not found")
    state.audit.record(EVENT_AUTH_CSRF_RENEWED, actor=request.get("ed_principal"),
                       sid=sid, ip=_peer(request))
    return ok({"csrf": csrf})


async def me(request: web.Request) -> web.Response:
    session = request.get("ed_session")
    return ok({
        "username": session.principal,
        "admin": bool(request.get("ed_admin")),
        "sid_prefix": session.sid[:4],
        "created_at": session.created_at,
        "last_seen_at": session.last_seen_at,
        "attributes": {k: v for k, v in session.attributes.items() if k != "csrf"},
    })


async def healthz(request: web.Request) -> web.Response:
    """Anonymous liveness only -- deliberately carries no device data
    (design 6.6: the auth-free subset is these two lines and nothing more).

    ``boot_id`` 是进程启动时随机的一串，不是设备数据：它只回答「这还是刚才那个
    服务吗」。前端拿它区分刷新（同一个 id，窗口留着）与重启（换了 id，桌面清空）。
    """
    state = state_of(request)
    return ok({
        "service": "edesk",
        "version": __version__,
        "boot_id": state.boot_id,
        "uptime_seconds": round(time.time() - state.started_at, 1),
    })


# ---------------------------------------------------------------------------


def _peer(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else (request.remote or "")


def _is_https(request: web.Request) -> bool:
    transport = request.transport
    if transport is not None and transport.get_extra_info("sslcontext") is not None:
        return True
    return request.scheme == "https"


def _note_session(state, session) -> None:
    state.live_sessions[session.sid] = {
        "sid_prefix": session.sid[:8],
        "principal": session.principal,
        "admin": bool(session.attributes.get("admin")),
        "created_at": session.created_at,
        "last_seen_at": session.last_seen_at,
    }
    # Bounded by policy: panel scale is single digits; keep a hard ceiling.
    while len(state.live_sessions) > 256:
        state.live_sessions.pop(next(iter(state.live_sessions)))
