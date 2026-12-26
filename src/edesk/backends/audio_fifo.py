"""PCM FIFO reader for the rig/mpv → browser audio path.

mpv runs with ``--ao=pcm --ao-pcm-file=<fifo> --ao-pcm-waveheader=no
--audio-format=s16le`` and writes raw PCM to a named pipe.  This module owns
the OS half of that contract: make sure the FIFO exists, keep a read end open
*for the lifetime of the panel*, and continuously drain it on a small daemon
thread.

Why keep reading even when no browser is listening?  A work queue (``ao=pcm``)
writes synchronously; once the 64 KiB pipe buffer fills, mpv's audio thread
blocks and rig freezes.  Draining and dropping is therefore a correctness
requirement, not an optimisation.  The HTTP/WebSocket fan-out lives in
:mod:`edesk.api.audio`; this backend module has no aiohttp dependency and
never learns about clients.

Two timing facts shape the implementation:

* mpv's ``pcm`` AO is untimed (``ao->untimed = true`` in ``ao_pcm.c`` and an
  audio-only player never throttles untimed AOs).  It writes decoded audio as
  fast as the stream/decoder delivers, so the FIFO rate is arbitrary: an
  Icecast pre-buffer or a local file arrives in a burst.  Browsers can only
  play s16le PCM at ``sample_rate * channels * 2`` bytes per second, so this
  reader keeps a small realtime queue: it drains the FIFO eagerly into a
  bounded buffer, drops the oldest frames when the producer runs ahead, and
  emits chunks on a wall-clock schedule matching the wire format.  A burst is
  thus turned into continuous playback instead of a flood the browser has to
  throw away.
* A writer closing and reopening (mpv restart, station switch) leaves the read
  fd valid on Linux, but a wrapper that unlinks and recreates the FIFO path
  does not.  The reader re-checks the path inode when the pipe reports EOF (or
  the fd fails) and reopens when the path was replaced, so the panel survives
  mpv restarts without being restarted itself.
"""

from __future__ import annotations

import errno
import logging
import os
import select
import stat
import threading
import time
from pathlib import Path
from typing import Callable

__all__ = [
    "BYTES_PER_SAMPLE",
    "SAMPLE_FORMAT",
    "DEFAULT_BUFFER_SECONDS",
    "FifoAudioSource",
    "frame_bytes",
    "ensure_fifo",
]

log = logging.getLogger("edesk.audio")

#: Fixed wire format shared with the front end and the mpv.conf template.
SAMPLE_FORMAT = "s16le"
BYTES_PER_SAMPLE = 2

#: Default realtime backlog cap: ~3 s of PCM absorbs bursty producers while
#: keeping radio latency bounded (drop oldest beyond this).
DEFAULT_BUFFER_SECONDS = 3.0

#: Read poll interval when the pipe has no data/writer (avoids EOF busy-loop).
_IDLE_WAIT_SECONDS = 0.02
_SELECT_TIMEOUT_SECONDS = 0.05
#: Retry interval after a failed reopen (e.g. FIFO unreadable mid-replace).
_REOPEN_RETRY_SECONDS = 0.2
#: Longest the pacer sleeps without re-checking the stop flag.
_PACER_MAX_WAIT_SECONDS = 0.05


def frame_bytes(channels: int) -> int:
    """Bytes per interleaved sample frame for s16le."""
    return max(1, int(channels)) * BYTES_PER_SAMPLE


def ensure_fifo(path: str | os.PathLike[str]) -> Path:
    """Create ``path`` as a FIFO if missing; refuse a non-FIFO at that path.

    Raises :class:`OSError` (including :class:`FileExistsError` when a regular
    file/directory occupies the path) so the caller can degrade honestly
    instead of deleting unrelated user data.
    """
    target = Path(path).expanduser()
    try:
        info = os.stat(target)
    except FileNotFoundError:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkfifo(target, 0o660)
        except FileExistsError:
            info = os.stat(target)
        else:
            try:
                os.chmod(target, 0o660)
            except OSError:  # pragma: no cover -- best effort on odd FS
                pass
            return target
    if not stat.S_ISFIFO(info.st_mode):
        raise OSError(
            errno.EEXIST,
            f"{target} exists and is not a FIFO",
            str(target),
        )
    return target


class FifoAudioSource:
    """Continuously drain a PCM FIFO and hand realtime-paced chunks on.

    The reader thread drains the FIFO eagerly (so the writer never blocks) into
    a bounded buffer; the pacer thread calls ``on_chunk(bytes)`` in wall-clock
    cadence for ``sample_rate``/``channels`` s16le, dropping the oldest whole
    frames if the producer gets more than ``buffer_seconds`` ahead.  ``on_chunk``
    must be cheap and thread-safe (the API layer hops to the event loop with
    ``loop.call_soon_threadsafe``, so a fast handler cannot hold up the pacer).
    ``close()`` is idempotent and joins the daemon threads with a short timeout
    so panel shutdown cannot hang.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        chunk_bytes: int,
        on_chunk: Callable[[bytes], None],
        *,
        sample_rate: int = 48000,
        channels: int = 2,
        buffer_seconds: float = DEFAULT_BUFFER_SECONDS,
    ) -> None:
        self.path = Path(path).expanduser()
        self.channels = max(1, int(channels))
        self.frame_bytes = frame_bytes(self.channels)
        self.sample_rate = max(1, int(sample_rate))
        self.bytes_per_second = self.sample_rate * self.frame_bytes
        raw_chunk = max(1, int(chunk_bytes))
        aligned = raw_chunk - (raw_chunk % self.frame_bytes)
        self.chunk_bytes = max(self.frame_bytes, aligned)
        self.max_buffer_bytes = max(
            self.chunk_bytes,
            int(self.bytes_per_second * max(0.1, float(buffer_seconds))),
        )
        self.max_buffer_bytes -= self.max_buffer_bytes % self.frame_bytes
        self.max_buffer_bytes = max(self.chunk_bytes, self.max_buffer_bytes)
        self.on_chunk = on_chunk
        self.dropped_bytes = 0
        self.reopen_count = 0
        self._stop = threading.Event()
        self._cond = threading.Condition()
        self._buf = bytearray()
        self._next_emit = 0.0
        self._fd: int | None = None
        self._reader: threading.Thread | None = None
        self._pacer: threading.Thread | None = None

    def start(self) -> None:
        """Create/open the FIFO (O_RDONLY|O_NONBLOCK) and start draining."""
        if self._reader is not None:
            return
        ensure_fifo(self.path)
        self._fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        self._stop.clear()
        self._reader = threading.Thread(
            target=self._reader_run,
            name="edesk-audio-fifo",
            daemon=True,
        )
        self._pacer = threading.Thread(
            target=self._pacer_run,
            name="edesk-audio-pace",
            daemon=True,
        )
        self._pacer.start()
        self._reader.start()

    # -- reader thread -----------------------------------------------------

    def _path_replaced(self, fd: int) -> bool:
        """True when the FIFO path no longer names the inode of ``fd``."""
        try:
            path_stat = os.stat(self.path)
            fd_stat = os.fstat(fd)
        except (OSError, ValueError):
            return True
        return (path_stat.st_dev, path_stat.st_ino) != (
            fd_stat.st_dev,
            fd_stat.st_ino,
        )

    def _reopen(self, old_fd: int | None) -> int | None:
        if old_fd is not None:
            try:
                os.close(old_fd)
            except OSError:
                pass
        if self._stop.is_set():
            return None
        try:
            ensure_fifo(self.path)
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as exc:
            log.warning("audio FIFO reopen failed (%s): %s", self.path, exc)
            self._fd = None
            self._stop.wait(_REOPEN_RETRY_SECONDS)
            return None
        self._fd = fd
        self.reopen_count += 1
        log.info("audio FIFO reopened: %s", self.path)
        return fd

    def _reader_run(self) -> None:
        fd = self._fd
        while not self._stop.is_set():
            if fd is None:
                fd = self._reopen(None)
                continue
            try:
                ready, _, _ = select.select(
                    [fd], [], [], _SELECT_TIMEOUT_SECONDS
                )
            except (OSError, ValueError) as exc:
                if self._stop.is_set():
                    break
                log.warning("audio FIFO select failed: %s", exc)
                fd = self._reopen(fd)
                continue
            if self._stop.is_set():
                break
            if not ready:
                if self._path_replaced(fd):
                    fd = self._reopen(fd)
                continue
            try:
                data = os.read(fd, self.chunk_bytes)
            except BlockingIOError:
                continue
            except InterruptedError:
                continue
            except OSError as exc:
                if self._stop.is_set():
                    break
                if exc.errno in (errno.EBADF, errno.EINVAL, errno.ENODEV):
                    fd = self._reopen(fd)
                    continue
                log.warning("audio FIFO read failed: %s", exc)
                self._stop.wait(_IDLE_WAIT_SECONDS)
                continue
            if not data:
                # No writer is attached.  With O_NONBLOCK an always-open read
                # fd reports EOF immediately; back off so idle CPU stays flat.
                if self._path_replaced(fd):
                    fd = self._reopen(fd)
                else:
                    self._stop.wait(_IDLE_WAIT_SECONDS)
                continue
            self._append(data)

    def _append(self, data: bytes) -> None:
        with self._cond:
            self._buf.extend(data)
            overflow = len(self._buf) - self.max_buffer_bytes
            if overflow > 0:
                # Drop the oldest whole frames so the stream stays aligned.
                drop = (
                    (overflow + self.frame_bytes - 1) // self.frame_bytes
                ) * self.frame_bytes
                drop = min(drop, len(self._buf))
                del self._buf[:drop]
                self.dropped_bytes += drop
            self._cond.notify()

    # -- pacer thread ------------------------------------------------------

    def _pacer_run(self) -> None:
        while not self._stop.is_set():
            chunk: bytes | None = None
            with self._cond:
                while not self._stop.is_set():
                    now = time.monotonic()
                    if not self._buf:
                        self._next_emit = 0.0
                        self._cond.wait(_PACER_MAX_WAIT_SECONDS)
                        continue
                    if self._next_emit <= 0.0:
                        self._next_emit = now
                    wait = self._next_emit - now
                    if wait > 0:
                        self._cond.wait(min(wait, _PACER_MAX_WAIT_SECONDS))
                        continue
                    take = min(len(self._buf), self.chunk_bytes)
                    take -= take % self.frame_bytes
                    if take <= 0:
                        self._cond.wait(_PACER_MAX_WAIT_SECONDS)
                        continue
                    chunk = bytes(self._buf[:take])
                    del self._buf[:take]
                    due = self._next_emit + take / self.bytes_per_second
                    if due < now:
                        due = now
                    self._next_emit = due
                    break
            if chunk is None:
                continue
            try:
                self.on_chunk(chunk)
            except Exception:  # noqa: BLE001 -- one bad callback must not kill audio
                log.exception("audio FIFO chunk handler failed")

    def close(self) -> None:
        """Stop both threads and release the FIFO read end."""
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        reader = self._reader
        pacer = self._pacer
        self._reader = None
        self._pacer = None
        for thread in (pacer, reader):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=1.0)
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
