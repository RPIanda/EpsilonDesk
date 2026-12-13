"""``/ws``: the push channel and its liveness wiring (design T4 mapping).

Frame protocol, JSON both ways (Cockpit-style channel semantics, main spec
13.1): server -> ``hello | state | metrics | wifi | wifi-guard | goodbye |
fs.changed``, client -> ``beat | attention {visible,focused} | ping``.
``fs.changed``（批廿三，常驻文件索引）载荷是 ``{dir, fingerprint, reason}``，
由索引增量落库后经 :func:`publish_fs_changed` 广播；详见 :mod:`edesk.api.
routes.fs` 与 :mod:`edesk.backends.fs_index`。 During the Phase 2
transition every ``state`` frame is immediately followed by the legacy
``status`` frame carrying the same hint value, and the legacy ``visibility``
frame is still accepted as ``attention`` -- both removed in Task 5.4 once
every kiosk has loaded the new conn.js (review C).

Liveness is *connection-as-liveness*, decided by the pure rules in
:mod:`edesk.liveness` through :class:`~edesk.runtime.RuntimeController`.
A blurred WebKitGTK kiosk freezes its entire web process, so neither a JS beat
nor a protocol ping/pong survives the freeze -- yet the kernel keeps the
WebSocket open through it (Phase 0 probe: with ``heartbeat=15.0`` the socket
rode a 90 s+ blur untouched). The open socket itself is the proof of presence:
the controller parks a silent-but-connected client in FROZEN/HOLD, the 1 s
sweeper keeps renewing the bound session behind the 20 s write gate (see
:func:`_renew_due` and ``session_renew_seconds``), and no display verdict ever
closes the connection -- MISSED and background are pushed as hints only. When
the socket actually closes (a real disconnect or crash) the controller goes
LOST, renewal stops, and the 45 s session recycle in :mod:`edesk.session`
runs its course via ``validate()`` -- never by revocation from here.

The middleware already validated the session cookie (a WebSocket handshake
is an authenticated GET), so this module only manages sockets.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web

from .. import __version__
from ..liveness import LivenessSignal, RuntimeState, Transition
from ..runtime import RuntimeController
from .middleware import state_of
from .terminal import MAX_INPUT_FRAME_BYTES

__all__ = ["FS_CHANGED", "MAX_WS_FRAME_BYTES", "WS_KEY", "drain", "publish",
           "publish_fs_changed", "setup"]

log = logging.getLogger("edesk.api.ws")

WS_KEY = "ed_ws"

#: 文件面增量帧（批廿三）：常驻索引每次把某个目录的内容集改动落库后广播一次。
#: 形如 ``{"type": "fs.changed", "dir": ..., "fingerprint": ..., "reason": ...}``；
#: ``dir`` 是**归一化绝对路径**（fs_index 的内部口径），前端要用自己那份盘面相对
#: 路径比对时先换算；``fingerprint`` 与 ``GET /fs/stat`` 同一算法，可直接比。
FS_CHANGED = "fs.changed"

#: Close code when a kick/admin revoke removed the session.
CLOSE_REVOKED = 4001
#: Close code when the connection cap is reached.
CLOSE_SATURATED = 4029

#: 传输层单帧字节上限（表二 #8）。推导写死成公式而不是抄一个 aiohttp 默认值：
#:
#: - 语义闸是 ``term.input`` 的 ``MAX_INPUT_FRAME_BYTES = 256 KiB``（按 UTF-8
#:   字节算），那道闸给的是**能看懂的拒绝**（term.error + tag）；
#: - 传输层闸给的是**socket 直接关掉**（aiohttp 以 1009 断开），前端只能看见
#:   断线。所以它必须恒大于语义闸的最坏情况，否则用户永远看不到那句解释。
#: - 最坏情况不是 256 KiB：帧是 JSON 文本，控制字符转义一枚变 6 个字符
#:   （``\\u0001``），一次「全控制字符」的粘帖能把 256 KiB 载荷撑成约 1.5 MiB
#:   报文。取 6 倍再加一截余量（帧壳、session_id、缩进），并保留 aiohttp 原来
#:   的 4 MiB 作为下限——**不放宽任何一条既有路径能过的字节数**，只是把已经
#:   生效的默认值写进代码，并且让它与语义闸的关系从此可验证。
#:
#: ``tests/test_terminal.py`` 钉住两条：公式关系（>6×）与这行真的被传进了
#: ``WebSocketResponse``。
MAX_WS_FRAME_BYTES = max(
    4 * 1024 * 1024,
    MAX_INPUT_FRAME_BYTES * 6 + 64 * 1024,
)


@dataclass
class Connection:
    ws: web.WebSocketResponse
    sid: str
    principal: str
    admin: bool
    controller: RuntimeController
    send_seq: int = 0
    sweeper: asyncio.Task | None = None
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # 「状态或提示变了才广播」判定的上次广播值（含 E-3 的 MISSED 非跃迁回归）。
    last_state: RuntimeState | None = None
    last_hint: str | None = None
    # 本连接是否已做过终端「同 owner 僵尸收割」。多标签下每条连接只在首开收割一次，
    # 后续开标签必须跳过，否则会把前一个标签刚开好的 shell 顶掉。
    term_swept: bool = False
    # 这条连接上终端帧自报的**页面号**（一次文档加载，刷新即换）。断开时按它精确
    # 把该页的 shell 打进网络档宽限窗（480 秒），不误伤同一登录下另开的标签。
    # 由 api/terminal.py::handle_ws_frame 逐帧登记，见批次「会话恢复」2026-12-11。
    term_page: str | None = None

    async def send(self, payload: dict[str, Any]) -> bool:
        if self.ws.closed:
            return False
        try:
            async with self.send_lock:
                await self.ws.send_json(payload, dumps=_dumps)
            return True
        except (ConnectionResetError, RuntimeError):
            return False


def thresholds_from_config(server_cfg) -> LivenessThresholds:
    """把 ServerConfig 的判定窗口映射成 liveness 阈值（任务书精确值照用）。"""
    from ..liveness import LivenessThresholds
    from .. import session as _sess
    return LivenessThresholds(
        beat_interval=server_cfg.ws_heartbeat_seconds,
        missed=server_cfg.heartbeat_missed_seconds,
        grace=server_cfg.heartbeat_lost_seconds,
        recycle=float(_sess.DEFAULT_HEARTBEAT_TIMEOUT),
    )


def _dumps(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def setup(app: web.Application) -> None:
    app[WS_KEY] = {}
    app.router.add_get("/ws", handle_socket)


def _connections(app: web.Application) -> dict[web.WebSocketResponse, Connection]:
    return app[WS_KEY]


async def publish(
    app: web.Application,
    payload: dict[str, Any],
    *,
    only_sid: str | None = None,
) -> None:
    conns = list(_connections(app).values())
    for conn in conns:
        if only_sid is not None and conn.sid != only_sid:
            continue
        await conn.send(payload)


async def publish_fs_changed(app: web.Application, *, dir_path: str,
                             fingerprint: str, reason: str) -> None:
    """广播一帧 ``fs.changed``（载荷键与前端契约一致：dir/fingerprint/reason）。

    只做装配，不改 :func:`publish` 的签名与广播语义——索引侧只关心「这一夹的内容
    集变了」，谁在听、听不听得懂，都不是这一层的事。
    """
    await publish(app, {"type": FS_CHANGED, "dir": dir_path,
                        "fingerprint": fingerprint, "reason": reason})


async def drain(app: web.Application, *, reason: str = "shutdown") -> None:
    """Polite exit: push a goodbye (the island plays its final frame), then
    close. Used by panel shutdown *and* by power verbs, which would otherwise
    drop every client mid-animation (design section 7)."""
    conns = list(_connections(app).items())
    if not conns:
        return
    await publish(app, {"type": "goodbye", "reason": reason})
    try:
        await asyncio.sleep(0.4)  # let the frame actually leave the buffer
    except asyncio.CancelledError:
        pass
    for ws_resp, _conn in conns:
        await ws_resp.close(code=1001, message=reason.encode()[:120])


async def kick_sid(app: web.Application, sid: str) -> int:
    """Close every socket riding a revoked session (admin session kill)."""
    n = 0
    for ws_resp, conn in list(_connections(app).items()):
        if conn.sid == sid:
            await conn.send({"type": "goodbye", "reason": "session-revoked"})
            await ws_resp.close(code=CLOSE_REVOKED)
            n += 1
    return n


async def handle_socket(request: web.Request) -> web.WebSocketResponse:
    state = state_of(request)
    cfg = state.config.server
    if len(_connections(request.app)) >= cfg.ws_max_connections:
        # Reject by answering the upgrade with a close frame.
        ws_resp = web.WebSocketResponse()
        await ws_resp.prepare(request)
        await ws_resp.close(code=CLOSE_SATURATED, message=b"connection cap")
        return ws_resp

    # Phase 0 决议③：心跳走 ws_ping 支（so_keepalive 整条作废），取值以 kiosk
    # 探针实测为准 —— heartbeat=15.0 扛过 90s+ 失焦冻结全程未 CLOSED（服务端
    # 349.9s 长连接为证），关窗后服务端同一秒即感知。任务书旧值 20.0 作废。
    #
    # max_msg_size（表二 #8 的另一半）：原来只吃 aiohttp 的默认 4 MiB，等于
    # 「有闸但没人写在代码里」。显式化有两个理由：①它是唯一的传输层闸，取值
    # 必须由我们说了算（默认值会变，aiohttp 3.x 之内已经改过口径）；②它必须与
    # term.input 的 256 KiB 语义闸**口径一致**——见 MAX_WS_FRAME_BYTES 的推导。
    # 两道闸不能互相矛盾：传输层先到顶是直接掐 socket（前端只看见断线），应用
    # 层先到才给得出带 tag 的 term.error。所以传输层必须恒大于应用层的最坏情况。
    ws_resp = web.WebSocketResponse(heartbeat=15.0, compress=False,
                                    max_msg_size=MAX_WS_FRAME_BYTES)
    await ws_resp.prepare(request)

    server_policy = state.sessions.policy
    controller = RuntimeController(thresholds_from_config(cfg))
    conn = Connection(
        ws=ws_resp,
        sid=str(request.get("ed_sid", "")),
        principal=str(request.get("ed_principal", "anonymous")),
        admin=bool(request.get("ed_admin")),
        controller=controller,
    )
    _connections(request.app)[ws_resp] = conn
    conn.sweeper = asyncio.get_running_loop().create_task(_sweeper(request.app, conn))

    # 连接即证据：握手成功即喂 CONNECT，controller 从「未接入」的 LOST 抬到
    # ACTIVE；state 帧在 hello/priming 之后广播，岛先亮徽标。
    tr = controller.feed(LivenessSignal.CONNECT, now=time.monotonic(),
                         socket_open=not ws_resp.closed)

    await conn.send({
        "type": "hello",
        "server": f"edesk/{__version__}",
        "heartbeat_seconds": cfg.ws_heartbeat_seconds,
        "missed_after_seconds": cfg.heartbeat_missed_seconds,
        "lost_after_seconds": cfg.heartbeat_lost_seconds,
        "session_idle_seconds": server_policy.idle_timeout,
        "principal": conn.principal,
        "admin": bool(request.get("ed_admin")),
        "server_time": time.time(),
    })
    # Prime the UI so the island renders before the first tick arrives.
    if state.latest_metrics is not None:
        await conn.send({"type": "metrics", "metrics": state.latest_metrics})
    await conn.send({"type": "wifi", "link": state.latest_link,
                     "guard": state.guard_status})
    await _broadcast(conn, tr)

    try:
        # Explicit receive(): `async for` waits for the peer's close-frame
        # echo after our side closes, which hangs the cleanup below forever.
        while not ws_resp.closed:
            try:
                msg = await ws_resp.receive()
            except (ConnectionResetError, RuntimeError):
                break
            if msg.type is WSMsgType.TEXT:
                await _handle_frame(request.app, conn, msg.data)
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING,
                              WSMsgType.CLOSED, WSMsgType.ERROR):
                break
    finally:
        # aiohttp may cancel this task while unwinding the connection, so
        # cleanup must be synchronous: an await before the pop would re-raise
        # CancelledError and leak the socket into the registry forever.
        _connections(request.app).pop(ws_resp, None)
        # 断开不等于「会话该死」，但也不等于「一直留着」：这一页的 shell 打进网络档
        # 宽限窗（480 秒），期间刷新/重连用 term.attach 认领就复活，没人认领到期由
        # TerminalManager.sweep 走 _finish 杀干净整族。只按 page 号点名，别的管理员
        # 连接和同登录的另一个标签不受影响。同步调用（不 await），遵守上面的约束。
        try:
            terminal = getattr(state_of(request), "terminal", None)
            if terminal is not None and conn.term_page:
                terminal.orphan_for_page(conn.sid, conn.term_page)
        except Exception:  # noqa: BLE001
            log.exception("terminal orphan marking failed on socket close")
        # 断开只记 SOCKET_CLOSE 裁决；不发任何 session 撤销（LOST 后的 45s
        # 上限由 validate() 把关）。ws 已关时 _broadcast 的 send 走 closed
        # 短路（无真实挂起点），不违反上面的同步性约束。
        tr = conn.controller.feed(LivenessSignal.SOCKET_CLOSE,
                                  now=time.monotonic(), socket_open=False)
        if conn.sweeper is not None:
            conn.sweeper.cancel()
        await _broadcast(conn, tr)
    return ws_resp


async def _broadcast(conn: Connection, tr: Transition) -> None:
    """发一帧 state；状态跃迁或显示提示(含 MISSED)变化都触发。MISSED 不是
    跃迁，只在 alive→missed 的 hint 变化里出现，漏发＝徽标回归（评审 E）。
    注：controller 的 feed/tick 已把 self._state 推进到 tr.state，所以这里
    比对的是「上次广播值」conn.last_state/last_hint，不是 controller 当前态。"""
    hint = conn.controller.ui(now=time.monotonic())
    if tr.state == conn.last_state and hint == conn.last_hint:
        return                       # 状态与提示都没变，不重复发
    conn.last_state = tr.state
    conn.last_hint = hint
    await conn.send({"type": "state", "state": tr.state.value, "hint": hint})
    # 过渡兼容（评审 C）：Phase 3 用户重启 kiosk 前，老前端只认 status 帧。
    await conn.send({"type": "status", "state": hint})   # Task 5.4 删除此行


def _attention_signal(frame: dict[str, Any]) -> LivenessSignal:
    """attention{visible,focused} → 存活信号：不在场 HIDE、在场失焦 BLUR、
    在场获焦 SHOW；帧只带 focused 时按 FOCUS（裁决层与 SHOW 同义）。"""
    visible = bool(frame.get("visible", True))
    focused = bool(frame.get("focused", False))
    if not visible:
        return LivenessSignal.HIDE
    if not focused:
        return LivenessSignal.BLUR
    return LivenessSignal.SHOW if "visible" in frame else LivenessSignal.FOCUS


async def _handle_frame(app: web.Application, conn: Connection, raw: str) -> None:
    import json

    try:
        frame = json.loads(raw)
    except ValueError:
        await conn.send({"type": "error", "error": "invalid json frame"})
        return
    if not isinstance(frame, dict):
        return
    kind = frame.get("type")
    sessions = state_of(app).sessions
    if kind in ("beat", "attention", "visibility"):
        if kind == "visibility":
            # 过渡兼容（一个发布周期，Task 5.4 撤）：旧 visibility{visible}
            # 映射为 attention{visible, focused=visible}。
            visible = bool(frame.get("visible", True))
            frame = {"visible": visible, "focused": visible}
        signal = (LivenessSignal.BEAT if kind == "beat"
                  else _attention_signal(frame))
        tr = conn.controller.feed(signal, now=time.monotonic(),
                                  socket_open=not conn.ws.closed)
        # beat/attention 到即「确有活证据」：直续一次 session，与 sweeper 的
        # 20s 写门无冲突（评审 D：写门只兜底定时器，不拦真信号）。
        if conn.controller.should_renew(tr.action) and conn.sid:
            asyncio.get_running_loop().run_in_executor(
                None, sessions.heartbeat, conn.sid
            )
        await _broadcast(conn, tr)
    elif kind == "ping":
        await conn.send({"type": "pong", "t": time.time()})
    elif kind.startswith("term."):
        from .terminal import handle_ws_frame as _handle_term_frame
        await _handle_term_frame(app, conn, kind, frame)
    elif kind.startswith("bt."):
        from .bluetooth_ws import handle_ws_frame as _handle_bt_frame
        await _handle_bt_frame(app, conn, kind, frame)
    else:
        await conn.send({"type": "error", "error": f"unknown frame type {kind!r}"})


def _renew_due(
    *,
    socket_open: bool,
    since_last_renew: float,
    renew_every: float,
) -> bool:
    """Whether the sweeper renews the bound session on this sweep.

    Connection-as-liveness: while the WebSocket is open the server refreshes the
    session's recycle clock itself, on a fixed cadence and with no time cap. A
    blurred WebKitGTK kiosk freezes its web process and cannot beat, but the
    kernel keeps answering TCP, so the open socket -- not a client heartbeat --
    is the proof of presence. Renewal stops the instant the socket closes (a real
    disconnect or crash), which is what lets the 45 s session recycle resume.
    """
    if not socket_open:
        return False
    return since_last_renew >= renew_every


async def _sweeper(app: web.Application, conn: Connection) -> None:
    """1 Hz 的**连接**脉搏，不是客户端脉搏：每跳让 controller 裁决「该不该续」
    （评审 D），推进 state 并广播（state/hint 变了才发，见 :func:`_broadcast`）；
    真正的 ``sessions.heartbeat`` 写仍走既有 :func:`_renew_due` 20s 门，决定
    「本轮写不写」，续期节奏不放回 1s。

    开着的 WebSocket 本身就是存活证据：ACTIVE/THROTTLED/FROZEN 皆可续，只有
    socket 关后 controller 才给 LOST/STOP。``RECYCLE`` 无需主动撤销 —— 它只在
    socket 关且静默满 45s 出现，此时 ``should_renew`` 为 False、写门不再触发，
    session 的上限由下次鉴权 ``validate()`` 判 EXPIRED_HEARTBEAT 兜底。"""
    server = state_of(app).config.server
    sessions = state_of(app).sessions
    renew_every = max(1.0, server.session_renew_seconds)
    last_renew = 0.0
    while not conn.ws.closed:
        try:
            await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            return
        now = time.monotonic()
        # 评审记档的下游义务：每次裁决显式带 socket_open，不吃 controller 的
        # sticky 默认。（tick() 不透传 socket_open，故这里直喂 TICK。）
        tr = conn.controller.feed(LivenessSignal.TICK, now=now,
                                  socket_open=not conn.ws.closed)
        await _broadcast(conn, tr)
        if (conn.sid and conn.controller.should_renew(tr.action)
                and _renew_due(socket_open=not conn.ws.closed,
                               since_last_renew=now - last_renew,
                               renew_every=renew_every)):
            last_renew = now
            asyncio.get_running_loop().run_in_executor(
                None, sessions.heartbeat, conn.sid
            )
