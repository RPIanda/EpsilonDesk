"""Mock terminal backend: an echo loopback shaped like the PTY one.

First-class citizen per the package docstring -- this is what the front end
develops against and what non-POSIX dev boxes run. Typing into it echoes the
line back; ``exit`` ends the session so L1's sweep can observe termination.

Same security posture as the PTY backend (no history, no privilege), just
without a real process behind it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable, Optional

from ..config import TerminalConfig
from ..model import TerminalInfo
from .base import TERMINAL_NAMES, OutputCallback, TerminalBackend, TerminalSession

__all__ = ["MockTerminalBackend", "MockTerminalSession"]

log = logging.getLogger("edesk.backends.terminal_mock")

_BANNER = "\x1b[1;33mmock-terminal\x1b[0m (echo only, no shell) -- type 'exit' to close\r\n"
_MOCK_PROMPT = "mock> "


class MockTerminalSession(TerminalSession):
    def __init__(self, backend: "MockTerminalBackend", session_id: str,
                 cols: int, rows: int, scrollback_limit: int) -> None:
        self._id = session_id
        self._backend = backend
        self._cols = cols
        self._rows = rows
        self._scrollback_limit = scrollback_limit
        self._alive = True
        self._exit_code: int | None = None
        self._started_at = time.time()
        self._callback: Optional[OutputCallback] = None
        self._buffer = ""

    @property
    def session_id(self) -> str:
        return self._id

    def set_output_callback(self, callback: OutputCallback | None) -> None:
        self._callback = callback
        if callback is not None:
            # A real shell paints its own prompt; the mock must too, or the
            # user stares at a blank screen with no sign typing is possible.
            self._emit(_BANNER + _MOCK_PROMPT)

    async def write(self, data: str) -> None:
        if not self._alive:
            return
        # Echo input (terminals do this locally). A line-discipline tty echoes
        # Enter as CRLF; a bare CR would make the next prompt overwrite the
        # command line, so normalise CR/LF to CRLF for the echo stream only.
        self._emit(data.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n"))
        self._buffer += data
        while "\r" in self._buffer or "\n" in self._buffer:
            line, _, self._buffer = (
                self._buffer.replace("\r\n", "\n").replace("\r", "\n").partition("\n")
            )
            if line.strip().lower() == "exit":
                code = 0
                n = line.strip().split()
                if len(n) > 1 and n[1].lstrip("-").isdigit():
                    code = int(n[1])
                self._end(code)
                self._emit(f"logout\r\n[process exited with code {code}]\r\n")
                return
            # Echo already showed the line; paint the next prompt — including
            # after a bare Enter, which a real shell also answers with a prompt.
            self._emit(_MOCK_PROMPT)

    async def resize(self, cols: int, rows: int) -> None:
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        self._cols, self._rows = cols, rows

    async def info(self) -> TerminalInfo:
        return TerminalInfo(
            session_id=self._id,
            cols=self._cols,
            rows=self._rows,
            alive=self._alive,
            scrollback_limit=self._scrollback_limit,
            shell="mock",
            started_at=self._started_at,
            extra={"exit_code": None if self._alive else self._exit_code},
        )

    async def close(self) -> None:
        """Idempotent."""
        if not self._alive:
            self._backend._forget(self._id)
            return
        self._end(0)
        self._emit("closed\r\n")
        self._backend._forget(self._id)

    # -- internals -------------------------------------------------------------

    def _end(self, code: int) -> None:
        self._alive = False
        self._exit_code = code

    def _emit(self, text: str) -> None:
        callback = self._callback
        if callback is None or not text:
            return
        try:
            result = callback(text)
        except Exception:  # noqa: BLE001 -- a broken sink must not kill the echo
            log.exception("terminal output callback failed")
            return
        if asyncio.iscoroutine(result):
            try:
                asyncio.get_running_loop().create_task(result)
            except RuntimeError:
                result.close()


class MockTerminalBackend(TerminalBackend):
    """:class:`PtyTerminalBackend`'s shape-alike without a child process."""

    CAPABILITIES = TERMINAL_NAMES

    def __init__(self, config: TerminalConfig | None = None) -> None:
        self._config = config or TerminalConfig()
        self._sessions: dict[str, MockTerminalSession] = {}
        self._closed = False

    def capabilities(self) -> set[str]:
        return set() if self._closed else set(TERMINAL_NAMES)

    async def spawn(self, cols: int, rows: int) -> MockTerminalSession:
        if self._closed:
            raise RuntimeError("terminal backend is closed")
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        session_id = f"m{int(time.time() * 1000):x}-{os.urandom(3).hex()}"
        session = MockTerminalSession(
            self, session_id, cols, rows, self._config.scrollback_limit
        )
        self._sessions[session_id] = session
        return session

    async def close(self) -> None:
        self._closed = True
        for session in list(self._sessions.values()):
            await session.close()

    def _forget(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def live_count(self) -> int:
        return sum(1 for s in self._sessions.values() if s._alive)
