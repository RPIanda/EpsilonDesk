"""PTY terminal backend: a real interactive shell over a pseudo-terminal.

Pure standard library (``pty``/``subprocess``/``termios``) and POSIX-only --
importing this module on Windows raises ImportError, which is deliberate:
the dev box gets :mod:`edesk.backends.terminal_mock` instead.

Security posture (main spec 13.1/13.3, PiKVM/webshell lessons):

- the child runs with the **panel process uid** (the systemd unit's
  ``edesk`` user), never root, and the panel never grants the shell
  sudo -- there is no NOPASSWD line that reaches a terminal;
- ``HISTFILE=/dev/null`` so an idle PTY never persists history to disk
  (CVE lesson: webshell PTYs leaking .bash_history);
- the environment is rebuilt, not inherited: TERM, HOME, PATH, LANG only.

Output is still a byte relay -- but a *read* one. Since B15 the read path runs
:mod:`.terminal_osc` over every chunk, so window titles (OSC 0/2), the shell's
working directory (OSC 7) and command segmentation (OSC 133) become server-side
events (:meth:`PtyTerminalSession.set_event_callback`) while the bytes
themselves continue to reach the browser untouched. The announcements only
exist because :mod:`.shell_integration` teaches the shell to make them; shells
we do not recognise (``sh``, ``dash``, ``fish``) are spawned bare, exactly as
before, and simply produce no events.
"""

from __future__ import annotations

import asyncio
import fcntl
import inspect
import logging
import os
import pty
import re
import shlex
import signal
import struct
import subprocess
import termios
import threading
import time
from typing import Any, Optional

from ..config import TerminalConfig
from ..model import TerminalInfo
from .base import TERMINAL_NAMES, TerminalBackend, TerminalSession
from .shell_integration import IntegrationPlan, plan_for
from .terminal_osc import OscTap

__all__ = ["PtyTerminalBackend", "PtyTerminalSession", "probe_shell"]

log = logging.getLogger("edesk.backends.terminal_pty")

_SHELL_RE = re.compile(r"^[a-zA-Z0-9@_./\-]+$")
_READ_CHUNK = 65536


def probe_shell(configured: str = "") -> str | None:
    """Configured shell (single argv, whitelisted), else $SHELL, else the
    usual suspects. None means "no shell on this box" -> no capability."""
    candidates: list[str] = []
    if configured:
        try:
            parts = shlex.split(configured)
        except ValueError:
            return None
        if not parts or any(not _SHELL_RE.match(p) for p in parts):
            return None
        candidates.append(parts[0])
    else:
        candidates.append(os.environ.get("SHELL", ""))
        candidates += ["/bin/bash", "/bin/sh"]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


#: 子进程 PATH 的底座：面板什么都不继承（见 :func:`_child_env`），系统这一段是钉死的。
_BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def _child_env(shell: str) -> dict[str, str]:
    """Rebuilt child environment -- nothing is inherited from the panel.

    ``HISTFILE=/dev/null`` is load-bearing (see the module docstring: an idle
    PTY must never write ``.bash_history`` to disk) and the shell-integration
    plan (:mod:`.shell_integration`) is designed to add keys around it, never
    to replace it -- integration reads the in-memory history list only, so the
    no-disk guarantee survives the feature.

    ``PATH`` is the pinned system set plus the user's ``~/.local/bin``, which
    is where per-user installs land. Desktop apps are system commands now:
    installing them into a standard bin directory is all it takes for the
    bare command in the app window to resolve.
    """
    local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin")
    return {
        "TERM": "xterm-256color",
        "HOME": os.path.expanduser("~"),
        "PATH": ":".join([local_bin, _BASE_PATH]),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "HISTFILE": "/dev/null",
        "SHELL": shell,
    }


#: 关窗杀树的两段时限（秒）。为什么是这个量级：SIGTERM 之后给一秒钟「自己收摊」
#: （btop/git 这类程序靠 TERM 写回屏面、删 lockfile），到点还活着就 SIGKILL。
#: 整段跑在工作线程里（:meth:`PtyTerminalSession.close` 用 ``asyncio.to_thread``），
#: 关一个窗口不许把事件循环按住两秒。
_TERM_GRACE_SECONDS = 1.0
_KILL_WAIT_SECONDS = 1.0


def _session_members(sid: int) -> set[int]:
    """本机上属于会话 ``sid`` 的 pid 集合。

    判据取 **session** 而不是 **进程组**，原因量出来的不是猜的（tmp/probe_pty_kill.py）：
    交互式 bash 开了 job control，每条命令自成一组——实测 ``sleep`` 的
    ``pgid==自己的 pid``、``sid`` 才是 shell 那个号，所以 ``killpg(shell_pid)``
    **结构上就够不着**任何一条作业，更够不着作业的子孙。而 ``start_new_session=True``
    给这条会话的是**独占的 session**，按 session 收口既不会漏（作业换组不换会话），
    也不会越界（``setsid`` 自立的守护进程在别的会话里，正该放过）。

    ``/proc`` 不在（非 Linux 的 POSIX 角）就回空集，调用方退回组信号，不比旧行为差。
    """
    pids: set[int] = set()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return pids
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == os.getpid():      # 面板自己永远在别的会话里，防呆一并挡掉
            continue
        try:
            if os.getsid(pid) == sid:
                pids.add(pid)
        except OSError:  # 扫的瞬间就退了 / 不是我们的进程
            continue
    return pids


def _target_groups(proc: subprocess.Popen, master_fd: int, sid: int) -> set[int]:
    """这一次关窗要打的**进程组**全集（组号，不是 pid）。

    三个来源并起来，缺一不可：
    - 子进程自己那一组（spawn 时自成会话，组号＝pid）；
    - tty 的前台组 ``tcgetpgrp``——正在全屏跑的那个程序（btop）就在这一组；
    - 同会话的其余各组的组号——后台作业与它们的子孙。
    按组号发信号（:func:`os.killpg`）而不是按 pid 逐个发：同组里我们没扫到的
    （fork 出去还没被 listdir 看见的）也一起接住。**不按进程名杀**，所以隔壁窗口
    与浏览器进程不在此列。
    """
    groups: set[int] = set()
    # 安全闸：万一某条 spawn 忘了带 start_new_session（或将来被改坏），sid 会等于**面板
    # 自己**那个会话，按会话扫就把面板和它的兄弟进程一起点了。宁可退回「只打子进程
    # 自己那一组」，也绝不向自己的会话发信号。
    if sid == os.getsid(0):
        return {proc.pid}
    for pid in [proc.pid, *_session_members(sid)]:
        try:
            groups.add(os.getpgid(pid))
        except OSError:
            continue
    try:  # 前台组可能在 proc 退了之后才问，也可能已经没了——两条路都容错
        groups.add(os.tcgetpgrp(master_fd))
    except OSError:
        pass
    groups = {pgid for pgid in groups if pgid > 0}  # 0 = 没有前台组，killpg(0) 会打自己
    groups.discard(os.getpgid(0))   # 第二道保险：面板自己那一组永远不在射程里
    return groups


def _kill_tree(proc: subprocess.Popen, master_fd: int, sid: int, *,
               term_grace: float = _TERM_GRACE_SECONDS,
               kill_wait: float = _KILL_WAIT_SECONDS) -> list[int]:
    """POSIX 整族清理：``killpg`` 先 ``SIGTERM`` 再 ``SIGKILL``，返回打过的组号。

    **锚点必须活着**（``proc.poll() is None``）才肯扫会话：pid 会被内核复用，拿一个
    已回收的 pid 当会话号去扫 /proc，扫到的可能是别人家的会话——「关自己的窗、杀别人
    的进程」比留一具残骸恶劣得多。shell 自己先退了的情况就退回旧行为：什么都不额外
    打，靠 :meth:`PtyTerminalSession.close` 关 master 时内核发给前台组的 SIGHUP 收场。

    幂等：第二次进来 proc 已经退了 ⇒ 直接返回空，不重复发信号，也不误伤别人的组。
    一切信号失败都只吞不抛（``ProcessLookupError``＝恰好退了，是好消息）。
    """
    if proc.poll() is not None:
        return []
    try:
        live_sid = os.getsid(proc.pid)
    except OSError:
        return []
    if live_sid != sid:
        # spawn 时记的会话号与现场不一致（子进程自己 setsid 走了？），以现场为准，
        # 因为「我们杀的是这条会话名下的东西」这句话只有按现场才成立。
        sid = live_sid
    groups = _target_groups(proc, master_fd, sid)
    if not groups:
        return []

    def _signal(signum: int) -> None:
        for pgid in groups:
            if pgid <= 0:       # killpg(0) 打的是自己那一组，结构上就不该出现在这里
                continue
            try:
                os.killpg(pgid, signum)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    _signal(signal.SIGTERM)
    deadline = time.time() + term_grace
    while time.time() < deadline:
        if proc.poll() is not None and not (_target_groups(proc, master_fd, sid) & groups):
            break
        time.sleep(0.05)
    else:
        _signal(signal.SIGKILL)
    # 收尾再补一刀兜底：SIGKILL 不可屏蔽，但组可能在我们读全集之后又长出一个成员。
    for pgid in _target_groups(proc, master_fd, sid) & groups:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.wait(timeout=kill_wait)
    except subprocess.TimeoutExpired:
        pass
    return sorted(groups)


class PtyTerminalSession(TerminalSession):
    """One ``subprocess`` behind a ``pty`` pair; a reader thread bridges the
    blocking master fd into the asyncio loop via the output callback."""

    def __init__(self, session_id: str, backend: PtyTerminalBackend,
                 proc: subprocess.Popen, master_fd: int, shell: str,
                 cols: int, rows: int, scrollback_limit: int,
                 loop: asyncio.AbstractEventLoop,
                 integration: IntegrationPlan | None = None,
                 app_argv: Optional[list[str]] = None) -> None:
        self._id = session_id
        self._backend = backend
        self._proc = proc
        self._master = master_fd
        self._shell = shell
        self._cols = cols
        self._rows = rows
        self._scrollback_limit = scrollback_limit
        self._loop = loop
        self._integration = integration
        #: 非 None ⇒ 这个 pty 上跑的是应用而不是 shell（规格 2.1 的功能性形态）。
        #: 只用来把「我是应用会话」这件事说给 L1 与前端听（info().extra）；读线程、
        #: resize、close 三处全部共用 shell 那条路的实现，不另写一份。
        self._app_argv = app_argv
        self._callback = None
        self._event_callback = None
        #: 这条会话的 **session id**，构造时就记下来（此刻子进程一定还活着，问得到）。
        #: 关窗杀族要靠它划界：``start_new_session=True`` 让 shell 自立会话，它底下的
        #: 每一条作业、每一个子孙都留在这个会话里（换组不换会话），而隔壁窗口在另一个
        #: 会话——所以「只杀本会话」这句话有明确的判据可执行。事后不现问是因为子进程
        #: 一旦退出，pid 会被内核复用，那时再拿它当会话号就可能点到别人家。
        try:
            self._sid = os.getsid(proc.pid)
        except OSError:
            self._sid = proc.pid
        # Read-path scanner. Only ever touched by the reader thread, plus
        # close() after the reader has been joined -- no lock needed.
        self._osc = OscTap()
        self._started_at = time.time()
        self._closing = threading.Event()
        self._reader = threading.Thread(
            target=self._read_loop, name=f"ed-term-{session_id[:6]}", daemon=True
        )
        self._reader.start()

    # -- TerminalSession (frozen signatures) ---------------------------------

    @property
    def session_id(self) -> str:
        return self._id

    def set_output_callback(self, callback) -> None:
        self._callback = callback

    def set_event_callback(self, callback) -> None:
        """L1 hook (not part of the frozen L0 contract): OSC semantics tap.

        Called as ``callback(kind, data)`` from the reader thread with the
        kinds documented in :mod:`.terminal_osc` (``title`` / ``cwd`` /
        ``segment`` / ``command``). The manager hops onto the loop itself, so
        this stays backend-local and every other backend (mock, and any future
        one) is free not to implement it -- ``api/terminal.py`` looks it up
        with ``getattr``.
        """
        self._event_callback = callback

    async def write(self, data: str) -> None:
        payload = data.encode("utf-8")
        if not payload or self._proc.poll() is not None:
            return
        await asyncio.get_running_loop().run_in_executor(
            None, self._write_all, payload
        )

    async def resize(self, cols: int, rows: int) -> None:
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        self._cols, self._rows = cols, rows
        packed = struct.pack("HHHH", rows, cols, 0, 0)
        try:
            fcntl.ioctl(self._master, termios.TIOCSWINSZ, packed)
        except OSError as exc:
            log.debug("TIOCSWINSZ failed: %s", exc)
        try:  # child got its own session at spawn -> its pgid is its pid
            os.killpg(self._proc.pid, signal.SIGWINCH)
        except (ProcessLookupError, PermissionError):
            pass

    async def info(self) -> TerminalInfo:
        alive = self._proc.poll() is None and not self._closing.is_set()
        return TerminalInfo(
            session_id=self._id,
            cols=self._cols,
            rows=self._rows,
            alive=alive,
            scrollback_limit=self._scrollback_limit,
            shell=self._shell,
            started_at=self._started_at,
            extra={
                "exit_code": None if alive else self._proc.returncode,
                # What the shell was told to announce; None == plain spawn, so
                # "no OSC 7/133 traffic" is explainable from info() alone.
                "shell_integration": (
                    self._integration.env.get("LDTERM_SHELL_INTEGRATION")
                    if self._integration else None
                ),
                # 应用会话的两个字段只在 app 模式出现，与 terminal_exec.py 那条
                # spawn_app 同名字、同语义（差别只在 app_input：pty 有真 tty，所以
                # 键入权可以留在应用身上；管道那条路给 False）。
                **({"app_mode": True, "app_input": True,
                    "app_command": " ".join(self._app_argv)[:256]}
                   if self._app_argv else {}),
            },
        )

    async def close(self) -> None:
        """Hang up the process group, reap, release the fd. Idempotent.

        杀树那段是阻塞活（等 SIGTERM 生效、等 wait），丢进工作线程：关一扇窗不该把
        事件循环按住两秒——口径与
        :meth:`~.terminal_exec.AppExecTerminalSession.close` 里那句注释一致。
        顺序也说明一下：先杀**整族**（TERM→KILL），再关 master。反过来只发 SIGHUP
        的话，命运系在「bash 恰好把作业转发一遍」上——量过的反例是屏蔽了 SIGHUP 的
        后台作业（``trap '' HUP``），旧口径下它就活在窗口之外（见本文件
        :func:`_kill_tree` 上方注释与 tmp/probe_pty_kill.py）。
        """
        if self._closing.is_set():
            return
        self._closing.set()
        killed = await asyncio.to_thread(_kill_tree, self._proc, self._master, self._sid)
        if killed:
            log.debug("closed pty %s, signalled process groups %s", self._id, killed)
        self._reader.join(timeout=2.0)
        if not self._reader.is_alive():
            # The reader is done, so nothing else touches the tap: hand over
            # whatever it was still holding (a sequence that got no terminator
            # because the shell died mid-write) instead of dropping bytes the
            # scrollback replay is supposed to contain.
            held = self._osc.flush()
            if held:
                self._push_output(held)
        try:
            self._proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=2.0)
        try:
            os.close(self._master)
        except OSError:
            pass
        self._backend._forget(self._id)

    # -- internals -------------------------------------------------------------

    def _write_all(self, payload: bytes) -> None:
        view = memoryview(payload)
        while view:
            try:
                written = os.write(self._master, view)
            except OSError:
                return
            view = view[written:]

    def _read_loop(self) -> None:
        while not self._closing.is_set():
            try:
                chunk = os.read(self._master, _READ_CHUNK)
            except OSError:
                break
            if not chunk:
                break
            self._emit(chunk.decode("utf-8", "replace"))
        try:  # EOF: reap so info() can report the exit code promptly
            self._proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass

    def _emit(self, text: str) -> None:
        """Split one read chunk into (bytes to forward, OSC events).

        Forwarding is unchanged in substance -- the passthrough is the same
        bytes in the same order, only a trailing unfinished escape sequence is
        held back for the next read. Why the split is safe with respect to the
        ``base.py`` contract: nothing here re-wraps or re-breaks lines; the only
        latency added is a handful of bytes at the tail of a read.
        """
        passthrough, events = self._osc.feed(text)
        if passthrough:
            self._push_output(passthrough)
        for event in events:
            self._push_event(event)

    def _push_output(self, text: str) -> None:
        callback = self._callback
        if callback is None:
            return
        try:
            result = callback(text)
        except Exception:  # noqa: BLE001 -- a broken sink must not kill the reader
            log.exception("terminal output callback failed")
            return
        if inspect.isawaitable(result):  # coroutine sink -> hop onto the loop
            def _run() -> None:
                asyncio.ensure_future(result)

            try:
                self._loop.call_soon_threadsafe(_run)
            except RuntimeError:  # loop already closed (shutdown race)
                pass

    def _push_event(self, event) -> None:
        callback = self._event_callback
        if callback is None:
            return
        try:
            callback(event.kind, event.data)
        except Exception:  # noqa: BLE001 -- an event sink is never worth a crash
            log.exception("terminal event callback failed (%s)", event.kind)


class PtyTerminalBackend(TerminalBackend):
    """:meth:`spawn` opens a pty pair and starts the configured shell on the
    slave end. Without a resolvable shell the capability set is empty and L1
    answers "terminal unavailable" instead of pretending."""

    CAPABILITIES = TERMINAL_NAMES

    def __init__(self, config: TerminalConfig) -> None:
        self._config = config
        self._shell = probe_shell(config.shell)
        self._sessions: dict[str, PtyTerminalSession] = {}
        self._closed = False

    def capabilities(self) -> set[str]:
        return set(TERMINAL_NAMES) if self._shell else set()

    @property
    def shell(self) -> str | None:
        return self._shell

    async def spawn(self, cols: int, rows: int) -> TerminalSession:
        if self._closed or not self._shell:
            raise RuntimeError("terminal backend is closed or has no shell")
        # Shell integration (表二 #12): bash gets --rcfile, zsh gets
        # ZDOTDIR, everything else is spawned bare. The shell *path* is
        # still not a client parameter (base.py contract) -- we only ever
        # add our own flags to the probed shell.
        plan = plan_for(self._shell)
        env = _child_env(self._shell)
        if plan:
            env.update(plan.env)
        return await self._spawn_on_pty(
            cols, rows, plan.argv if plan else [self._shell],
            shell=self._shell, integration=plan, app_argv=None, env=env,
        )

    async def spawn_app(self, cols: int, rows: int, argv=None) -> PtyTerminalSession:
        """应用外壳的 PTY 版：把一个**应用**挂在 pts 上，而不是把 shell 挂上去。

        为什么这条路必须存在（规格 2026-11-14 §2.1「典型承载＝Git TUI」、§3.3）：
        ``lazygit`` 这类程序要的是真 tty——光标寻址、全屏重绘、键位全在 tty 上才
        成立；:class:`~.terminal_exec.AppExecTerminalSession` 那条路是管道，TUI 在
        上面只会画出一堆错位。两家后端各有一个 ``spawn_app``，说的是同一件事
        （「这条会话属于应用，不属于 shell」），实现按各自能力分档。

        与 shell 那条路的三处差别，逐条对契约：
        - 提示符：这里压根没有 shell，屏幕上的字全部由应用自己画（契约 2.3·1
          「提示符永远由 shell 生成」在这条路上是空真——更没有人替它拼）；
        - 键入：**照旧喂进 tty**。契约 2.1 说的是「用户不敲 shell 命令」，不是
          「用户不许按键盘」；TUI 的键位归应用自己管，所以 :meth:`write` 一行不改，
          这也是为什么 ``info().extra.app_input`` 在这条路上是 True；
        - 生命周期：``start_new_session=True`` 沿用 shell 那条路的同一句（第 353
          行），子进程自成一个进程组，所以现成的 :meth:`PtyTerminalSession.close`
          （第 193 行：``killpg`` + join 读线程 + 关 master）就是契约 2.3·4 要的
          整族清理，**不需要新写一份**。
        """
        if self._closed or not self._shell:
            raise RuntimeError("terminal backend is closed or has no shell")
        from .terminal_exec import clean_argv   # 形状闸两处一份实现，见该函数
        if not argv:
            # pts 上得有个进程可挂：没有起手命令就没有可画的屏幕，也不许退回去挂
            # shell（那是「带提示符的假应用窗口」）。待命那条路归管道后端。
            raise ValueError(
                "an application terminal on a real tty needs a command to run")
        parts = clean_argv(argv)
        return await self._spawn_on_pty(
            cols, rows, parts,
            shell=f"app:{os.path.basename(parts[0])}",
            integration=None, app_argv=parts, env=_child_env(self._shell),
        )

    async def _spawn_on_pty(self, cols: int, rows: int, argv: list[str], *,
                            shell: str, integration: IntegrationPlan | None,
                            app_argv: Optional[list[str]],
                            env: dict[str, str]) -> PtyTerminalSession:
        """pty 开对、尺寸钉死、argv 上 tty、读线程接手——shell 与 app 共用这四步。"""
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        master, slave = pty.openpty()
        session_id = f"t{int(time.time() * 1000):x}-{os.urandom(3).hex()}"
        # 批㊸④（用户「光标错位是换行导致的」）：winsize 原来只在 resize() 里设，
        # spawn 完到前端第一帧 term.resize 之间 PTY 一直是 0×0，shell/readline 按
        # 回退宽度排版第一屏，之后重绘就把光标顶出格。开子进程前先把尺寸钉在从端。
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError as exc:
            log.debug("initial TIOCSWINSZ failed: %s", exc)
        try:
            from .terminal_exec import shell_start_dir   # 惰性口径同本文件其它跨家引用
            proc = subprocess.Popen(
                argv,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                close_fds=True,
                start_new_session=True,
                cwd=shell_start_dir(self._config.start_dir),   # 不继承服务自己的 cwd（见该函数注释）
                env=env,
            )
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)  # the parent must not hold the slave end
        session = PtyTerminalSession(
            session_id, self, proc, master, shell, cols, rows,
            self._config.scrollback_limit, asyncio.get_running_loop(),
            integration=integration, app_argv=app_argv,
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
        return sum(
            1 for s in self._sessions.values() if s._proc.poll() is None
        )

    def __del__(self) -> None:  # pragma: no cover -- best-effort fd hygiene
        for session in getattr(self, "_sessions", {}).values():
            try:
                session._closing.set()
                os.close(session._master)
            except OSError:
                pass
