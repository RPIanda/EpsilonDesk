"""Streaming OSC tap: pull terminal *semantics* back out of a raw byte stream.

Why this module exists (terminal backend gap analysis, items #2/#3/#4)
---------------------------------------------------------------------
The PTY backend is a byte relay: whatever the kernel hands us goes straight to
the WebSocket (``terminal_pty.py`` ``_read_loop`` -> ``_emit``) and the browser
interprets it. That is the frozen L0 contract (``backends/base.py``
``set_output_callback``: "raw PTY chunks, escape sequences included ... Never
split by line"), and it is why the shell's window title (OSC 0/2), its working
directory (OSC 7) and its command segmentation (OSC 133 A/B/C/D) were simply
invisible to the server: nothing looked at the stream.

Server-side knowledge is needed because three of those facts have no honest
frontend-only answer:

* OSC 7/133 only exist at all if the server injects shell integration
  (:mod:`edesk.backends.shell_integration`), and that is a backend job;
* command-level audit (:data:`edesk.audit.EVENT_TERM_COMMAND`) must see the
  whole command line, which requires reading the stream, not the keystrokes
  (password red line -- see the ``api/terminal.py`` module docstring);
* per-keystroke input cannot tell ``cd`` from a ``cd`` inside a script.

Why a *streaming* state machine
-------------------------------
A PTY read boundary is not an escape-sequence boundary. One title change
arrives as ``"...\\x1b]0:ede"`` then ``"sk\\x07..."`` as often as not, and a
regex-per-chunk scanner would silently drop every split one. Two naive fixes
are both wrong:

* assuming one sequence per read loses the split cases;
* forwarding an unterminated half sequence leaves a torn escape in the
  scrollback replay *and* swallows whatever follows it, because the reader
  cannot tell where the (nonexistent) terminator is.

So bytes belonging to an unfinished sequence are held in the tap and re-emitted
with the next feed; every other byte passes through **untouched and in order**.
The only visible effect of the tap is therefore latency of a few bytes at the
end of a read, plus the events. :data:`MAX_SEQUENCE_BYTES` bounds that latency:
garbage that never terminates (a ``cat`` of a binary file, a program that
scribbles ``ESC ]`` and dies) is flushed as literal text instead of stalling
the screen.

Contract notes
--------------
* ``feed()`` returns the passthrough text as **one string** so a caller can keep
  the "one emit == one frame" shape the manager's batching relies on;
* the passthrough keeps the OSC sequences themselves. They are not stripped:
  the browser's own ANSI parser consumes them (``web/desk/js/term.js`` reads to
  BEL/ST and discards), replay of a saved scrollback stays byte-identical to
  what the shell really sent, and a client that does not know OSC 133 still
  sees an intact stream.

Standard library only, and deliberately importable on Windows: the exec backend
uses it too (it synthesizes the same sequences), which is what makes this
scanner testable on a dev box that has no PTY.
"""

from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "OscEvent",
    "OscTap",
    "EVENT_TITLE",
    "EVENT_CWD",
    "EVENT_SEGMENT",
    "EVENT_COMMAND",
    "MAX_SEQUENCE_BYTES",
    "format_osc",
    "sanitize_text",
]

#: Event kinds (the vocabulary the L1 manager maps onto WS frames).
EVENT_TITLE = "title"
EVENT_CWD = "cwd"
EVENT_SEGMENT = "segment"
EVENT_COMMAND = "command"

#: Longest sequence we are willing to hold waiting for a terminator. Real OSC
#: titles/paths are tens of bytes; ``133;E;<command>`` is the only long one and
#: the integration scripts cap the command at :data:`COMMAND_MAX_CHARS` first.
MAX_SEQUENCE_BYTES = 4096
#: Titles longer than this are UI noise, not information.
TITLE_MAX_CHARS = 256
#: Cap for a command line carried inside an OSC payload/audit detail. The shell
#: integration scripts truncate at the same number so the two halves agree.
COMMAND_MAX_CHARS = 2000

_C0_CONTROL = "".join(chr(c) for c in range(0x20)) + "\x7f"

# Scanner states.
_TEXT = 0        # ordinary output bytes
_ESCAPE = 1      # a trailing ESC seen; next char decides OSC vs. something else
_IN_OSC = 2      # inside "ESC ] payload ..." waiting for BEL / ST


@dataclass(frozen=True, slots=True)
class OscEvent:
    """One recognised escape sequence and its decoded payload."""

    kind: str
    data: dict[str, Any] = field(default_factory=dict)


def sanitize_text(value: str, cap: int) -> str:
    """Make ``value`` safe to carry inside an OSC payload or a WS frame.

    Control characters would terminate the sequence early (BEL), start a new
    one (ESC) or move the cursor mid-title, so they are dropped, not escaped:
    an OSC payload has no escape grammar of its own to lean on.
    """
    cleaned = "".join(ch for ch in value if ch not in _C0_CONTROL)
    cleaned = cleaned.replace("\x1b\\", "")
    if len(cleaned) > cap:
        cleaned = cleaned[:cap]
    return cleaned


def format_osc(payload: str) -> str:
    """Build one OSC sequence (BEL terminated, the form every terminal accepts).

    Used by the exec backend, which knows cwd/exit codes directly and therefore
    does not need a shell to tell it -- emitting the same wire format keeps one
    scanner and one frame shape on both backends.
    """
    return f"\x1b]{payload}\x07"


def file_uri_to_path(uri: str) -> str | None:
    """``file://host/path`` (or bare ``/path``) -> local path, or ``None``.

    OSC 7 carries the *host* name, which on a shared machine is not ours: we
    keep the path and drop the rest, because the alternative (showing
    ``file://somebox/…``) is noise. Percent-decoding is needed for real paths
    with spaces.
    """
    if not uri:
        return None
    if uri.startswith("file://"):
        rest = uri[len("file://"):]
        slash = rest.find("/")
        if slash < 0:
            return None
        path = rest[slash:]
    else:
        path = uri
    if not path.startswith("/"):
        return None
    return _localize(urllib.parse.unquote(path))


def _parse_133(rest: str) -> OscEvent | None:
    """OSC 133 payload -> segment/command/cwd event.

    Segments are the shell-integration protocol: ``A`` prompt started, ``B``
    prompt finished / input begins, ``C`` command started executing, ``D;<rc>``
    command finished with that exit code. ``E;<line>`` is our own extension for
    the command line as the shell sees it (same slot VS Code uses) and is what
    makes command-level audit possible without touching keystrokes.
    ``P;Cwd=`` is the parameter block (also VS Code's) and is accepted as a
    second source for cwd.
    """
    sub, _, args = rest.partition(";")
    sub = sub.strip().upper()
    if sub in ("A", "B", "C"):
        return OscEvent(EVENT_SEGMENT, {"segment": sub})
    if sub == "D":
        code: int | None
        try:
            code = int(args.strip().split()[0]) if args.strip() else None
        except ValueError:
            code = None
        return OscEvent(EVENT_SEGMENT, {"segment": "D", "exit_code": code})
    if sub == "E":
        return OscEvent(EVENT_COMMAND, {"command": sanitize_text(args, COMMAND_MAX_CHARS)})
    if sub == "P":
        for pair in args.split(";"):
            key, _, value = pair.partition("=")
            if key.strip() == "Cwd" and value:
                return OscEvent(EVENT_CWD, {
                    "cwd": sanitize_text(value, COMMAND_MAX_CHARS),
                    "source": "133P",
                })
    return None


def _localize(path: str) -> str:
    r"""Windows：把 shell 报来的 POSIX 写法换成本机写法。非 Windows 原样返回。

    Git Bash 的 ``$PWD`` 是 ``/c/Users/me/proj``，OSC 7 与 OSC 0 都照着它发。这个串
    交给 Windows 的 ``os.path.isdir``／``subprocess(cwd=)`` 一律不认，于是 Git 抽屉
    对着一个确确实实的仓库演「⑂ 不是仓库」（2026-11-15 真程序截图）。三种写法归一成
    ``C:\Users\me\proj``：``/c/x``（MSYS / Git Bash）、``/cygdrive/c/x``（Cygwin）、
    ``/C:/x``（原生 ``file://host/C:/x``）。
    ``/mnt/c/x``（WSL）**不翻译**：那是另一个文件系统的视图，硬说成 ``C:\`` 是假话；
    ConPTY 的 shell 探测也刻意绕开了 ``System32\bash.exe``（见 terminal_conpty.probe_shell_win）。
    """
    if os.name != "nt" or not path.startswith("/"):
        return path
    parts = [p for p in path.split("/") if p]
    if not parts:
        return path
    if parts[0].lower() == "cygdrive":
        parts = parts[1:]
    if not parts:
        return path
    head = parts[0]
    if len(head) == 1 and "a" <= head.lower() <= "z":          # /c/Users/... 或裸 /c
        rest = "\\".join(parts[1:])
        return f"{head.upper()}:" + (f"\\{rest}" if rest else "\\")
    if len(head) >= 2 and head[1] == ":" and "a" <= head[0].lower() <= "z":
        return "\\".join(parts)                                # /C:/Users/...
    return path


def _strip_shell_prefix(text: str) -> str:
    r"""Git Bash 的 PS1 把标题写成 ``MINGW64:/c/Users/...``——前缀不是路径的一部分。

    ``TITLEPREFIX``（还有 MSYS/UCRT64 两族）是 shell 自己贴在标题最前面的标签，
    后面才是 ``$PWD``。不剥掉它，``_localize`` 看见的第一个字符不是 ``/``，
    整串原样进标题栏，于是同一个目录在标题栏写 ``MINGW64:/c/Users/me/...``、
    在 Git 抽屉写 ``C:/Users/me/...``——用户 2026-11-15 对质的就是这类「两处各说
    一套」。剥完再交给 :func:`_localize`，与 OSC 7 走同一条归一路。
    """
    if os.name != "nt":
        return text
    head, sep, rest = text.partition(":")
    if sep and rest.startswith("/") and head.upper() in ("MINGW64", "MSYS", "UCRT64"):
        return rest
    return text


def _parse_payload(payload: str) -> OscEvent | None:
    code, _, rest = payload.partition(";")
    code = code.strip()
    if code in ("0", "2"):
        # 0 = icon+title, 2 = title. Both end up as "the window/tab name".
        # 标题与 OSC 7 共用同一串归一（先剥 shell 前缀，再换盘符写法）。
        return OscEvent(EVENT_TITLE, {
            "title": sanitize_text(_localize(_strip_shell_prefix(rest)), TITLE_MAX_CHARS),
            "osc": int(code),
        })
    if code == "1":
        return None  # icon name only; nothing to show
    if code == "7":
        path = file_uri_to_path(rest)
        if path is None:
            return None
        return OscEvent(EVENT_CWD, {"cwd": sanitize_text(path, COMMAND_MAX_CHARS),
                                    "source": "osc7"})
    if code == "133":
        return _parse_133(rest)
    return None  # anything else (52 clipboard, 9 notify, 10/11 colours): untouched


class OscTap:
    """Incremental OSC recogniser; see the module docstring for the framing rules."""

    def __init__(self) -> None:
        self._state = _TEXT
        self._pending = ""

    @property
    def pending_bytes(self) -> int:
        """Bytes held back waiting for a terminator (0 when nothing is pending)."""
        return len(self._pending)

    def feed(self, text: str) -> tuple[str, list[OscEvent]]:
        """Consume one output chunk; return (passthrough text, events).

        The returned text is everything in ``text`` except a trailing partial
        escape sequence, which is held for the next call.
        """
        if not text and self._state == _TEXT:
            return "", []
        out: list[str] = []
        events: list[OscEvent] = []
        i = 0
        n = len(text)
        while i < n:
            if self._state == _TEXT:
                j = text.find("\x1b", i)
                if j < 0:
                    out.append(text[i:])
                    break
                if j > i:
                    out.append(text[i:j])
                self._pending = "\x1b"
                self._state = _ESCAPE
                i = j + 1
                continue
            if self._state == _ESCAPE:
                ch = text[i]
                if ch == "]":
                    self._pending += ch
                    self._state = _IN_OSC
                    i += 1
                    continue
                # Not an OSC: an ESC followed by something else (CSI, SS3, a
                # doubled ESC). Emit both bytes as ordinary stream content --
                # the browser's parser owns them, we only must not lose them.
                out.append(self._pending + ch)
                self._pending = ""
                self._state = _TEXT
                i += 1
                continue
            # _IN_OSC: look for a terminator in the remainder.
            rest = text[i:]
            bel = rest.find("\x07")
            st = rest.find("\x1b\\")
            ends = [pos for pos in (bel, st) if pos >= 0]
            if not ends:
                self._pending += rest
                if len(self._pending) > MAX_SEQUENCE_BYTES:
                    out.append(self._pending)
                    self._pending = ""
                    self._state = _TEXT
                break
            end = min(ends)
            term_len = 1 if end == bel else 2
            sequence = self._pending + rest[:end + term_len]
            out.append(sequence)
            event = _parse_payload(sequence[2:-term_len])
            if event is not None:
                events.append(event)
            self._pending = ""
            self._state = _TEXT
            i += end + term_len
        return "".join(out), events

    def flush(self) -> str:
        """Release held bytes unconditionally (session close / EOF)."""
        held, self._pending, self._state = self._pending, "", _TEXT
        return held
