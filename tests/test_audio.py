"""Tests for the FIFO → /ws/audio PCM fan-out.

Driven through the real aiohttp stack so the middleware exemptions, WS handshake,
binary framing and shutdown path are all exercised, plus direct unit checks for
bounded client queues and the disabled/unavailable honest hello.
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from aiohttp import WSMsgType
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover -- bare source tree without the extra
    HAS_AIOHTTP = False

from edesk.api import create_app
from edesk.api.audio import AUDIO_KEY, AudioClient, AudioHub
from edesk.audit import AuditLog, NullSink
from edesk.auth import LoginGuard, MockAuthBackend
from edesk.backends.audio_fifo import FifoAudioSource
from edesk.backends.metrics_mock import MockMetricsBackend
from edesk.backends.net_mock import MockNetBackend
from edesk.config import AudioConfig, default_config
from edesk.session import SessionManager


class _Collector:
    """Thread-safe sink for paced FifoAudioSource chunks."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.chunks: list[bytes] = []
        self.times: list[float] = []

    def __call__(self, chunk: bytes) -> None:
        with self.lock:
            self.chunks.append(chunk)
            self.times.append(time.monotonic())

    @property
    def data(self) -> bytes:
        with self.lock:
            return b"".join(self.chunks)

    @property
    def total(self) -> int:
        with self.lock:
            return sum(len(c) for c in self.chunks)

    def wait_for(self, nbytes: int, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.total >= nbytes:
                return True
            time.sleep(0.01)
        return False


class FifoAudioSourceTest(unittest.TestCase):
    """Reader/pacer behaviour without the HTTP stack.

    Covers the failure modes that made rig radio go silent a few seconds in:
    an untimed mpv blasting a burst, a writer restarting, and a wrapper that
    unlinks/recreates the FIFO path.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fifo = self.root / "run" / "audio.fifo"

    def _source(self, collector: _Collector, **kwargs) -> FifoAudioSource:
        source = FifoAudioSource(
            self.fifo, 8192, collector,
            sample_rate=48000, channels=2, **kwargs,
        )
        source.start()
        self.addCleanup(source.close)
        return source

    def _write(self, payload: bytes, timeout: float = 3.0) -> None:
        outcome: dict[str, object] = {}

        def run() -> None:
            try:
                fd = os.open(self.fifo, os.O_WRONLY)
                try:
                    view = memoryview(payload)
                    while view:
                        written = os.write(fd, view)
                        view = view[written:]
                finally:
                    os.close(fd)
                outcome["ok"] = True
            except Exception as exc:  # noqa: BLE001 -- surfaced by assertion
                outcome["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(timeout)
        self.assertFalse(thread.is_alive(), "FIFO writer blocked")
        self.assertNotIn("error", outcome, f"write failed: {outcome.get('error')!r}")

    def test_reopens_after_writer_restart(self) -> None:
        collector = _Collector()
        self._source(collector)
        p1 = b"\x01\x02\x03\x04" * 64
        p2 = b"\x05\x06\x07\x08" * 64
        self._write(p1)
        self.assertTrue(collector.wait_for(len(p1)))
        self._write(p2)
        self.assertTrue(collector.wait_for(len(p1) + len(p2)))
        self.assertEqual(collector.data, p1 + p2)

    def test_reopens_when_path_is_replaced(self) -> None:
        collector = _Collector()
        source = self._source(collector)
        p1 = b"\x01\x00\x02\x00" * 64
        self._write(p1)
        self.assertTrue(collector.wait_for(len(p1)))
        os.unlink(self.fifo)
        os.mkfifo(self.fifo, 0o660)
        p2 = b"\x09\x00\x0a\x00" * 64
        self._write(p2)
        self.assertTrue(collector.wait_for(len(p1) + len(p2), timeout=3.0))
        self.assertEqual(collector.data, p1 + p2)
        self.assertGreaterEqual(source.reopen_count, 1)

    def test_recovers_when_fd_becomes_unusable(self) -> None:
        collector = _Collector()
        source = self._source(collector)
        p1 = b"\x01\x00\x02\x00" * 64
        self._write(p1)
        self.assertTrue(collector.wait_for(len(p1)))
        old_fd = source._fd
        self.assertIsNotNone(old_fd)
        os.close(old_fd)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and source.reopen_count < 1:
            time.sleep(0.01)
        self.assertGreaterEqual(source.reopen_count, 1,
                                "reader must reopen the FIFO after fd failure")
        p2 = b"\x07\x00\x08\x00" * 64
        self._write(p2)
        self.assertTrue(collector.wait_for(len(p1) + len(p2)))
        self.assertEqual(collector.data, p1 + p2)

    def test_burst_is_paced_to_realtime(self) -> None:
        collector = _Collector()
        self._source(collector, buffer_seconds=2.0)
        total = 196608  # 1.024 s of 48 kHz stereo s16le, 24 exact 8 KiB chunks
        payload = bytes((i * 7) & 0xFF for i in range(1024)) * (total // 1024)
        started = time.monotonic()
        self._write(payload)
        self.assertTrue(collector.wait_for(total, timeout=3.0))
        time.sleep(0.05)
        self.assertEqual(collector.total, total)
        self.assertEqual(collector.data, payload)
        with collector.lock:
            times = list(collector.times)
            chunks = list(collector.chunks)
        self.assertLess(times[0] - started, 0.3, "first chunk must not wait for a full buffer")
        span = times[-1] - times[0]
        self.assertGreaterEqual(span, 0.7, "a burst must be spread over ~realtime")
        self.assertLessEqual(span, 1.7)
        for chunk in chunks:
            self.assertEqual(len(chunk) % 4, 0)
            self.assertLessEqual(len(chunk), 8192)

    def test_overflow_drops_oldest_whole_frames(self) -> None:
        collector = _Collector()
        source = self._source(collector, buffer_seconds=0.5)
        frames = 48000  # 1 s, each frame encodes its own index
        payload = b"".join(struct.pack("<I", i) for i in range(frames))
        self._write(payload)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            data = collector.data
            if data and struct.unpack("<I", data[-4:])[0] == frames - 1:
                break
            time.sleep(0.02)
        data = collector.data
        self.assertGreater(source.dropped_bytes, 0)
        self.assertEqual(len(data) % 4, 0)
        self.assertGreaterEqual(len(data), 96000 - 8192)
        self.assertLessEqual(len(data), 96000 + 2 * 8192)
        self.assertEqual(struct.unpack("<I", data[-4:])[0], frames - 1)
        for chunk in collector.chunks:
            self.assertEqual(len(chunk) % 4, 0)
            self.assertLessEqual(len(chunk), 8192)


class _NullOps:
    async def close(self) -> None:
        return None


@unittest.skipUnless(HAS_AIOHTTP, "pip install aiohttp (server extra) first")
class AudioStackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fifo = self.root / "run" / "audio.fifo"

        self.audit = AuditLog(NullSink()).start()
        self.addCleanup(self.audit.stop)
        self.sessions = SessionManager.open(
            run_dir=self.root / "run",
            db_path=self.root / "sessions.sqlite",
        )
        self.addCleanup(self.sessions.close)
        self.guard = LoginGuard(self.root / "login.sqlite")
        self.addCleanup(self.guard.close)
        self.auth = MockAuthBackend({"operator": "pw-edesk"},
                                    admins=("operator",))
        self.metrics = MockMetricsBackend(seed=7)
        self.net = MockNetBackend()
        self.ops = _NullOps()
        self.config = default_config()
        self.config.audio.enabled = True
        self.config.audio.fifo_path = str(self.fifo)
        self.config.audio.sample_rate = 48000
        self.config.audio.channels = 2
        self.config.audio.chunk_bytes = 8192
        self.config.audio.queue_chunks = 16
        self.config.audio.max_clients = 8
        # Keep the background metrics loop from waking every second in tests.
        self.config.server.metrics_interval_seconds = 60.0

    def _app(self):
        return create_app(
            self.config,
            audit=self.audit,
            sessions=self.sessions,
            auth=self.auth,
            guard=self.guard,
            metrics=self.metrics,
            net=self.net,
            ops=self.ops,
        )

    def _write(self, payload: bytes) -> None:
        fd = os.open(self.fifo, os.O_WRONLY)
        try:
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            os.close(fd)

    async def _expect_audio(self, ws, payload: bytes) -> None:
        msg = await ws.receive(timeout=3)
        self.assertEqual(msg.type, WSMsgType.BINARY,
                         f"expected binary PCM, got {msg.type!r} / {msg.data!r}")
        self.assertIsInstance(msg.data, bytes)
        self.assertEqual(msg.data, payload)

    # -- happy path / fan-out ---------------------------------------------

    async def test_hello_then_binary_pcm(self) -> None:
        app = self._app()
        payload = bytes(range(256)) * 4   # 1024 bytes, one atomic pipe write
        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/ws/audio") as ws:
                hello_msg = await ws.receive(timeout=3)
                self.assertEqual(hello_msg.type, WSMsgType.TEXT)
                hello = json.loads(hello_msg.data)
                self.assertEqual(hello["type"], "audio.hello")
                self.assertTrue(hello["available"])
                self.assertEqual(hello["sample_format"], "s16le")
                self.assertEqual(hello["sample_rate"], 48000)
                self.assertEqual(hello["channels"], 2)
                self.assertEqual(hello["frame_bytes"], 4)
                self.assertEqual(hello["chunk_bytes"], 8192)
                self.assertNotIn("reason", hello)

                hub = app[AUDIO_KEY]
                self.assertTrue(hub.available)
                self.assertEqual(hub.client_count, 1)

                await asyncio.to_thread(self._write, payload)
                await self._expect_audio(ws, payload)
            # ws context closed; give the handler a moment to unregister.
            for _ in range(50):
                if app[AUDIO_KEY].client_count == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(app[AUDIO_KEY].client_count, 0)

    async def test_fifo_path_replacement_keeps_streaming(self) -> None:
        p1 = b"\x01\x00\x02\x00" * 128   # 512 bytes
        p2 = b"\x03\x00\x04\x00" * 128
        async with TestClient(TestServer(self._app())) as client:
            async with client.ws_connect("/ws/audio") as ws:
                hello = await ws.receive_json(timeout=3)
                self.assertEqual(hello["type"], "audio.hello")
                await asyncio.to_thread(self._write, p1)
                await self._expect_audio(ws, p1)
                os.unlink(self.fifo)
                os.mkfifo(self.fifo, 0o660)
                await asyncio.to_thread(self._write, p2)
                await self._expect_audio(ws, p2)

    async def test_multiple_clients_and_reconnect(self) -> None:
        p1 = b"\x01\x00\x02\x00" * 128   # 512 bytes
        p2 = b"\x03\x00\x04\x00" * 128
        p3 = b"\x05\x00\x06\x00" * 128
        async with TestClient(TestServer(self._app())) as client:
            async with client.ws_connect("/ws/audio") as ws2:
                first = await ws2.receive_json(timeout=3)
                self.assertEqual(first["type"], "audio.hello")
                async with client.ws_connect("/ws/audio") as ws1:
                    second = await ws1.receive_json(timeout=3)
                    self.assertEqual(second["type"], "audio.hello")
                    await asyncio.to_thread(self._write, p1)
                    await self._expect_audio(ws1, p1)
                    await self._expect_audio(ws2, p1)
                # ws1 gone: ws2 keeps receiving, a fresh ws3 joins and gets new PCM.
                await asyncio.to_thread(self._write, p2)
                await self._expect_audio(ws2, p2)
                async with client.ws_connect("/ws/audio") as ws3:
                    third = await ws3.receive_json(timeout=3)
                    self.assertEqual(third["type"], "audio.hello")
                    await asyncio.to_thread(self._write, p3)
                    await self._expect_audio(ws3, p3)
                    await self._expect_audio(ws2, p3)

    async def test_no_clients_never_blocks_fifo_writer(self) -> None:
        async with TestClient(TestServer(self._app())) as _client:
            self.assertTrue(self.fifo.exists())
            # Far larger than any default pipe buffer; the reader must drain/drop
            # continuously even though nobody is connected.
            total = 2 * 1024 * 1024
            chunk = b"\x11\x22\x33\x44" * 256  # 1024 bytes
            result: dict[str, object] = {}

            def writer() -> None:
                try:
                    fd = os.open(self.fifo, os.O_WRONLY)
                    try:
                        remaining = total
                        while remaining:
                            n = os.write(fd, chunk[:min(len(chunk), remaining)])
                            remaining -= n
                        result["written"] = total
                    finally:
                        os.close(fd)
                except Exception as exc:  # noqa: BLE001 -- surfaced by assertion
                    result["error"] = exc

            thread = threading.Thread(target=writer, name="test-fifo-writer",
                                      daemon=True)
            thread.start()
            thread.join(timeout=4.0)
            self.assertFalse(thread.is_alive(),
                             "FIFO writer blocked: backend is not draining without clients")
            self.assertNotIn("error", result, f"writer failed: {result.get('error')!r}")
            self.assertEqual(result.get("written"), total)

    # -- failure / degradation --------------------------------------------

    async def test_broken_fifo_reports_hello_false_then_1013(self) -> None:
        blocker = self.root / "not-a-fifo"
        blocker.write_text("user data that must not be deleted", encoding="utf-8")
        self.config.audio.fifo_path = str(blocker)
        async with TestClient(TestServer(self._app())) as client:
            async with client.ws_connect("/ws/audio") as ws:
                hello_msg = await ws.receive(timeout=3)
                self.assertEqual(hello_msg.type, WSMsgType.TEXT)
                hello = json.loads(hello_msg.data)
                self.assertEqual(hello["type"], "audio.hello")
                self.assertFalse(hello["available"])
                self.assertIn("FIFO", hello["reason"])
                self.assertEqual(hello["sample_format"], "s16le")

                close_msg = await ws.receive(timeout=3)
                self.assertIn(close_msg.type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
                self.assertEqual(close_msg.data, 1013)
                self.assertEqual(ws.close_code, 1013)
        self.assertEqual(blocker.read_text(encoding="utf-8"),
                         "user data that must not be deleted")

    async def test_disabled_hub_hello_is_honest(self) -> None:
        hub = AudioHub(AudioConfig(enabled=False,
                                   fifo_path=str(self.root / "off.fifo")))
        hub.start()
        try:
            self.assertFalse(hub.available)
            self.assertEqual(hub.reason, "disabled")
            hello = hub.hello_payload()
            self.assertEqual(hello["type"], "audio.hello")
            self.assertFalse(hello["available"])
            self.assertEqual(hello["reason"], "disabled")
            self.assertEqual(hello["sample_format"], "s16le")
            self.assertEqual(hello["sample_rate"], 48000)
            self.assertEqual(hello["channels"], 2)
            self.assertEqual(hello["frame_bytes"], 4)
            self.assertFalse((self.root / "off.fifo").exists(),
                             "disabled audio must not touch the FIFO path")
        finally:
            await hub.close()

    async def test_slow_client_queue_drops_oldest(self) -> None:
        client = AudioClient(max_chunks=2)
        client.offer(b"a")
        client.offer(b"b")
        client.offer(b"c")
        self.assertEqual(client.dropped, 1)
        self.assertEqual(client.queue.qsize(), 2)
        self.assertEqual(await client.queue.get(), b"b")
        self.assertEqual(await client.queue.get(), b"c")


if __name__ == "__main__":
    unittest.main()
