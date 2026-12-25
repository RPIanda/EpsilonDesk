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
"""

from __future__ import annotations

import errno
import logging
import os
import select
import stat
import threading
from pathlib import Path
from typing import Callable

__all__ = [
    "BYTES_PER_SAMPLE",
    "SAMPLE_FORMAT",
    "FifoAudioSource",
    "frame_bytes",
    "ensure_fifo",
]

log = logging.getLogger("edesk.audio")

#: Fixed wire format shared with the front end and the mpv.conf template.
SAMPLE_FORMAT = "s16le"
BYTES_PER_SAMPLE = 2

#: Read poll interval when the pipe has no data/writer (avoids EOF busy-loop).
_IDLE_WAIT_SECONDS = 0.02
_SELECT_TIMEOUT_SECONDS = 0.05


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
    """Continuously drain a PCM FIFO and hand chunks to ``on_chunk``.

    The reader thread calls ``on_chunk(bytes)`` for every non-empty read.  It
    must be cheap and thread-safe (the API layer hops to the event loop with
    ``loop.call_soon_threadsafe``).  ``close()`` is idempotent and joins the
    daemon thread with a short timeout so panel shutdown cannot hang.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        chunk_bytes: int,
        on_chunk: Callable[[bytes], None],
    ) -> None:
        self.path = Path(path).expanduser()
        self.chunk_bytes = max(1, int(chunk_bytes))
        self.on_chunk = on_chunk
        self._stop = threading.Event()
        self._fd: int | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Create/open the FIFO (O_RDONLY|O_NONBLOCK) and start draining."""
        if self._thread is not None:
            return
        ensure_fifo(self.path)
        self._fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="edesk-audio-fifo",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        fd = self._fd
        if fd is None:
            return
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select(
                    [fd], [], [], _SELECT_TIMEOUT_SECONDS
                )
            except (OSError, ValueError):
                if self._stop.is_set():
                    break
                continue
            if self._stop.is_set():
                break
            if not ready:
                continue
            try:
                data = os.read(fd, self.chunk_bytes)
            except BlockingIOError:
                continue
            except InterruptedError:
                continue
            except OSError as exc:
                if self._stop.is_set() or exc.errno in (errno.EBADF, errno.EINVAL):
                    break
                log.warning("audio FIFO read failed: %s", exc)
                self._stop.wait(_IDLE_WAIT_SECONDS)
                continue
            if not data:
                # No writer is attached.  With O_NONBLOCK an always-open read
                # fd reports EOF immediately; back off so idle CPU stays flat.
                self._stop.wait(_IDLE_WAIT_SECONDS)
                continue
            try:
                self.on_chunk(data)
            except Exception:  # noqa: BLE001 -- one bad callback must not kill audio
                log.exception("audio FIFO chunk handler failed")

    def close(self) -> None:
        """Stop the reader thread and release the FIFO read end."""
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
