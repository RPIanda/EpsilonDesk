"""``/ws/audio``: raw PCM fan-out from the rig/mpv FIFO to browsers.

Protocol (separate socket from the JSON ``/ws`` control channel so conn.js's
text-frame parser and terminal protocol stay untouched):

* server → client, first frame (text JSON)::

      {"type": "audio.hello", "available": true,
       "sample_format": "s16le", "sample_rate": 48000, "channels": 2,
       "frame_bytes": 4, "chunk_bytes": 8192}

  If the FIFO is disabled/broken the hello carries ``available: false`` and a
  ``reason``, then the socket closes with 1013.
* server → client, every following frame: binary PCM (s16le interleaved).

Fan-out rules: the FIFO reader always drains (see
:mod:`edesk.backends.audio_fifo`); each client owns a bounded queue and a
dedicated sender task.  A slow client drops its oldest queued chunk rather
than blocking the reader or other listeners.  Reconnect is just a new socket;
the client gets only newly-read PCM, never a replay backlog.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from aiohttp import WSMsgType, web

from ..backends.audio_fifo import SAMPLE_FORMAT, FifoAudioSource, frame_bytes
from ..config import AudioConfig

__all__ = [
    "AUDIO_KEY",
    "AudioClient",
    "AudioHub",
    "CLOSE_SATURATED",
    "CLOSE_UNAVAILABLE",
    "handle_socket",
    "setup",
]

log = logging.getLogger("edesk.api.audio")

#: app key -> AudioHub
AUDIO_KEY = "ed_audio"

#: Same saturation code as the main WS channel; the HTTP upgrade still says
#: 101, so the close frame is the only honest signal.
CLOSE_SATURATED = 4029
#: Panel has no usable FIFO (disabled or creation/open failed).
CLOSE_UNAVAILABLE = 1013


class AudioClient:
    """One listener's bounded real-time queue."""

    __slots__ = ("queue", "dropped")

    def __init__(self, max_chunks: int) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(
            maxsize=max(1, int(max_chunks))
        )
        self.dropped = 0

    def offer(self, chunk: bytes) -> None:
        """Never block: when full, evict the oldest chunk and keep the newest."""
        try:
            self.queue.put_nowait(chunk)
            return
        except asyncio.QueueFull:
            pass
        try:
            self.queue.get_nowait()
            self.dropped += 1
        except asyncio.QueueEmpty:  # pragma: no cover -- full implies non-empty
            pass
        try:
            self.queue.put_nowait(chunk)
        except asyncio.QueueFull:  # pragma: no cover -- single producer/consumer
            self.dropped += 1


class AudioHub:
    """Owns the FIFO reader thread and broadcasts chunks to WS clients."""

    def __init__(self, config: AudioConfig) -> None:
        self.config = config
        self.available = False
        self.reason = "not started"
        self._source: FifoAudioSource | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[AudioClient] = set()
        self._sockets: set[web.WebSocketResponse] = set()
        self._closed = False

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Called from app startup on the event loop."""
        if self._closed:
            return
        if not self.config.enabled:
            self.available = False
            self.reason = "disabled"
            log.info("audio FIFO disabled by configuration")
            return
        if not str(self.config.fifo_path or "").strip():
            self.available = False
            self.reason = "empty fifo_path"
            log.warning("audio FIFO not started: empty fifo_path")
            return
        self._loop = asyncio.get_running_loop()

        def publish(chunk: bytes) -> None:
            if self._closed:
                return
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(self._dispatch, chunk)
            except RuntimeError:  # loop shutting down
                pass

        source = FifoAudioSource(
            self.config.fifo_path,
            self.config.chunk_bytes,
            publish,
            sample_rate=self.config.sample_rate,
            channels=self.config.channels,
        )
        try:
            source.start()
        except OSError as exc:
            self.available = False
            self.reason = str(exc)
            log.warning(
                "audio FIFO unavailable (%s): %s -- /ws/audio will report it honestly",
                self.config.fifo_path,
                exc,
            )
            return
        self._source = source
        self.available = True
        self.reason = ""
        log.info("audio FIFO ready: %s", self.config.fifo_path)

    async def close(self) -> None:
        """Stop reading, close client sockets, release the FIFO fd."""
        if self._closed:
            return
        self._closed = True
        source = self._source
        self._source = None
        if source is not None:
            try:
                await asyncio.get_running_loop().run_in_executor(None, source.close)
            except RuntimeError:
                source.close()
        sockets = list(self._sockets)
        self._clients.clear()
        self._sockets.clear()
        self.available = False
        for ws_resp in sockets:
            with contextlib.suppress(Exception):
                await ws_resp.close(code=1001, message=b"panel-shutdown")

    # -- fan-out -----------------------------------------------------------

    def _dispatch(self, chunk: bytes) -> None:
        if self._closed or not self._clients:
            return
        for client in tuple(self._clients):
            client.offer(chunk)

    def hello_payload(self) -> dict[str, Any]:
        cfg = self.config
        channels = max(1, int(cfg.channels))
        payload: dict[str, Any] = {
            "type": "audio.hello",
            "available": bool(self.available),
            "sample_format": SAMPLE_FORMAT,
            "sample_rate": int(cfg.sample_rate),
            "channels": channels,
            "frame_bytes": frame_bytes(channels),
            "chunk_bytes": int(cfg.chunk_bytes),
        }
        if not self.available:
            payload["reason"] = self.reason or "unavailable"
        return payload

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def _send_loop(
        self,
        ws_resp: web.WebSocketResponse,
        client: AudioClient,
    ) -> None:
        while not ws_resp.closed:
            chunk = await client.queue.get()
            if ws_resp.closed:
                return
            try:
                await ws_resp.send_bytes(chunk)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- client went away mid-send
                log.debug("audio socket send failed: %s", exc)
                with contextlib.suppress(Exception):
                    await ws_resp.close()
                return


def setup(app: web.Application, hub: AudioHub) -> None:
    app[AUDIO_KEY] = hub
    app.router.add_get("/ws/audio", handle_socket)


async def _reject(request: web.Request, code: int, reason: bytes,
                  hello: dict[str, Any] | None = None) -> web.WebSocketResponse:
    ws_resp = web.WebSocketResponse()
    await ws_resp.prepare(request)
    if hello is not None:
        with contextlib.suppress(Exception):
            await ws_resp.send_json(hello)
    with contextlib.suppress(Exception):
        await ws_resp.close(code=code, message=reason)
    return ws_resp


async def handle_socket(request: web.Request) -> web.WebSocketResponse:
    hub: AudioHub | None = request.app.get(AUDIO_KEY)
    if hub is None:
        raise web.HTTPServiceUnavailable(text="audio unavailable")
    cfg = hub.config
    if hub.client_count >= max(1, int(cfg.max_clients)):
        return await _reject(request, CLOSE_SATURATED, b"audio client cap")

    ws_resp = web.WebSocketResponse(heartbeat=15.0, compress=False)
    await ws_resp.prepare(request)

    if not hub.available:
        hello = hub.hello_payload()
        with contextlib.suppress(Exception):
            await ws_resp.send_json(hello)
        with contextlib.suppress(Exception):
            await ws_resp.close(code=CLOSE_UNAVAILABLE, message=b"audio unavailable")
        return ws_resp

    client = AudioClient(cfg.queue_chunks)
    hub._clients.add(client)
    hub._sockets.add(ws_resp)
    sender: asyncio.Task[None] | None = None
    try:
        # Hello MUST be the first frame; register-before-hello is safe because
        # no sender exists yet -- PCM chunks simply wait in the bounded queue.
        await ws_resp.send_json(hub.hello_payload())
        sender = asyncio.get_running_loop().create_task(
            hub._send_loop(ws_resp, client),
            name="ed-audio-send",
        )
        while not ws_resp.closed:
            msg = await ws_resp.receive()
            if msg.type in (
                WSMsgType.CLOSE,
                WSMsgType.CLOSING,
                WSMsgType.CLOSED,
                WSMsgType.ERROR,
            ):
                break
    finally:
        hub._clients.discard(client)
        hub._sockets.discard(ws_resp)
        if sender is not None:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sender
        if not ws_resp.closed:
            with contextlib.suppress(Exception):
                await ws_resp.close()
    return ws_resp
