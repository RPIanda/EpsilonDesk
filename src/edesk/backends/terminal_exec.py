"""Line-exec terminal backend for non-POSIX dev boxes (and shell-less POSIX).

A real PTY needs POSIX, and the mock echo never actually *ran* anything —
the user's verdict (2026-09-27): "you didn't build command execution, so
this isn't a terminal." This backend executes every line typed at the
prompt through the host's own shell (cmd.exe on Windows, /bin/sh
otherwise) as a one-shot subprocess, so ``dir``, ``python --version`` and
``cd ..`` behave the way a terminal is expected to behave.

Honest limits, surfaced rather than hidden:
- no interactive programs: each line runs to completion or times out;
- cwd is tracked per session (``cd`` is intercepted) because every line
  spawns a fresh process;
- the child's own prompt is not shown — the session paints ``{cwd}> ``
  itself, one prompt per executed line;
- ``cols`` is honoured *server-side by wrapping* (表二 #1, B15): there is no
  ConPTY here, so the only honest way for a resize to mean something is for
  this module to break its own output at the width the client asked for.
  Already-printed lines are not re-flowed — see :class:`_ColumnWrap`.

Quoting (B15 后端小账·三): 只有内置命令（``exit``/``quit``/``cd``）的参数在我们
这一侧拆词，用的是 :func:`split_commandline`（POSIX 模式跟随宿主，理由见该函数）；
其余命令行整行交给宿主 shell，管道与重定向照旧可用，我们不替 shell 决定它的引号。

OSC 7/133 (表二 #2/#3/#4/#11, B15): 宿主 shell 没有被我们注入过 rc，所以它不会
自己报分段与退出码——本模块**合成**这些序列，走的正是 :mod:`.terminal_osc`
认识的那套线上格式：``133;E;<整条命令>`` + ``133;C`` 在执行前、``133;D;<rc>``
在执行后、``133;P;Cwd=<当前目录>`` 随每次提示符。这样 Windows 这台权威机上
「命令级退出码 / cwd / 命令级审计」和 PTY 那条路用的是同一份帧形状，而不是
另一套私有通道。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import shutil
import signal
import subprocess
import threading
import time
import unicodedata
from collections import deque
from typing import Optional

from ..config import TerminalConfig
from ..model import TerminalInfo
from .base import TERMINAL_NAMES, OutputCallback, TerminalBackend, TerminalSession
from .terminal_osc import OscEvent, OscTap, format_osc, sanitize_text

__all__ = [
    "AppExecTerminalSession",
    "ExecTerminalBackend",
    "ExecTerminalSession",
    "MAX_APP_ARGC",
    "MAX_APP_ARG_CHARS",
    "clean_argv",
    "resolve_app_program",
    "split_commandline",
]

log = logging.getLogger("edesk.backends.terminal_exec")

_CMD_TIMEOUT_SECONDS = 60
#: Tab stops for the column counter (only ever approximate: a real console
#: would query the child's own ``\t`` handling, which we do not have).
_TAB_STOP = 8

#: 应用模式下 argv 的形状上限（规格 2.3·4 与「输入帧上限不许退回」的同族纪律）。
#: 为什么要有：argv 直跑没有 shell 兜底，一条 ``argv=[\"rm\"] + 一万个参数`` 的帧
#: 照样能把子进程命令行撑到操作系统上限；这里先在自己家门口把形状钉住。
#: 数字口径：``MAX_ARG_STRLEN`` 在 Linux 上是单参数 128 KiB，我们取它的 1/32
#: （4 KiB）——应用发的是路径与开关，不是文件内容，超过这个长度就已经不是命令了；
#: 64 个参数则对齐前端 ``term.js`` 一行输入行的量级，再多属于脚本在灌。
MAX_APP_ARGC = 64
MAX_APP_ARG_CHARS = 4096
#: 子进程输出的读块大小，与 PTY 那条路的 64 KiB 同族但用途不同：这里只是
#: ``PipeFile.read(n)`` 的批量，避免一个字节一次唤醒事件循环。
_APP_READ_CHUNK = 8192
#: ``info().extra.app_command`` 的显示长度：审计里整条命令行走
#: ``terminal_osc.COMMAND_MAX_CHARS``（2000，见 terminal_osc.py 的同名常量），
#: 这里只是标题栏那一行，取其 1/8 档。
COMMAND_DISPLAY_MAX = 256


def _host_is_posix() -> bool:
    """拆词模式跟随宿主（B15 后端小账·三的明确选择，不留「待核」）。

    - POSIX：走 ``posix=True``，与 /bin/sh 的拆词口径一致——单引号原样、双引号内
      的反斜杠按 shell 规则、反斜杠转义空格；不配对的引号 ``shlex`` 直接 ValueError，
      这正是我们要的「如实报错」而不是把半截参数吞进去。
    - Windows：走 ``posix=False``。**这里必须关 posix**：posix=True 会把反斜杠当
      转义符吃掉，``cd C:\\Users\\x`` 拆成 ``C:Usersx``（shlex 在 Windows 路径上有名
      的坑），路径直接作废。代价是 posix=False 把引号留在 token 里、而且留得不一致
      （``"a b"`` 留着引号，``"C:\\a b"`` 反而剥掉了），所以再过一道 :func:`_strip_quotes`
      把成对的首尾引号统一剥掉。

    范围诚实交代：cmd.exe 自己的引号方言（``%VAR%``、``^`` 转义、``!=`` 延迟展开）
    这里不实现——内置命令的参数只需要「成对引号包空格 / 裸反斜杠路径」这两条。
    """
    return os.name != "nt"


def _strip_quotes(token: str) -> str:
    """剥掉成对的首尾引号（只给 ``posix=False`` 那条路用，见 :func:`_host_is_posix`）。"""
    while len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        token = token[1:-1]
    return token


def split_commandline(line: str, *, posix: Optional[bool] = None) -> list[str]:
    """把一行命令拆成 argv——只对**内置命令**的参数使用。

    为什么普通命令不拆：真正的执行仍然整行交给宿主 shell（``shell=True``），管道、
    重定向、``$VAR`` 展开这些 shell 语义才不会坏；我们在自己这一侧拆词，等于另立
    一套和宿主不一致的引号方言，`grep 'a b' f` 这类参数本来就没经过我们的手。
    拆词口径与选择理由见 :func:`_host_is_posix`。

    不配对的引号会抛 :class:`ValueError`（shlex 原文 ``No closing quotation``），
    调用方必须如实报错，不许吞半截。
    """
    if posix is None:
        posix = _host_is_posix()
    parts = shlex.split(line, posix=posix)
    return parts if posix else [_strip_quotes(p) for p in parts]


def clean_argv(argv: object) -> list[str]:
    """校验应用发来的 argv：形状不对就抛 :class:`ValueError`，**绝不尽力而为**。

    为什么由后端来管而不是前端：应用模式是「命令由应用发出」，前端只是传话的人；
    真正的边界必须在执行那一侧（规格 2.3·1「前端绝不自己拼提示符」是同一条纪律的
    另一面——前端也不该是唯一说得了话的人）。

    为什么 argv 直跑比整行交给 shell 更严：``argv`` 不进 shell，``; rm -rf`` /
    ``$(...)`` / ``|`` 这些元字符就只是文件名里的字符，注入面天然为零。代价也如实
    交代：管道与重定向在应用模式没有（要 shell 语义就去完整终端）。

    规则：
    - 必须是非空列表，每项是 ``str``；
    - 单项不许超过 :data:`MAX_APP_ARG_CHARS`，总长不许超过 :data:`MAX_APP_ARGC`；
    - 只禁 **NUL**：``execve`` 传不过去，而且它会演成「参数被截断」。空格、制表、
      换行在 argv 里就是**数据**——``git commit -m`` 的多行正文正是这条路的头号
      真实用例（规格 3.3），拿「防注入」的名义拒掉它等于把应用模式做成不能用。
      之所以不需要靠字符黑名单防注入：argv 不进 shell、也不进 readline，
      ``;`` / ``$()`` / ``|`` 在这儿只是文件名字符。
    - 形状全过之后，argv[0] 的裸程序名会在系统 PATH 上解析成绝对路径
      （:func:`resolve_app_program`）：找不到时当场给出可执行的提示，而不是让
      窗口打开后才冒出一句 command not found。
    """
    if isinstance(argv, str):
        raise ValueError("argv must be a list, not a string (use line= for a command line)")
    if not isinstance(argv, (list, tuple)):
        raise ValueError("argv must be a list of strings")
    parts = list(argv)
    if not parts:
        raise ValueError("argv is empty")
    if len(parts) > MAX_APP_ARGC:
        raise ValueError(f"argv too long: {len(parts)} args > limit {MAX_APP_ARGC}")
    for i, arg in enumerate(parts):
        if not isinstance(arg, str):
            raise ValueError(f"argv[{i}] is not a string")
        if not arg:
            raise ValueError(f"argv[{i}] is empty")
        if len(arg) > MAX_APP_ARG_CHARS:
            raise ValueError(
                f"argv[{i}] too long: {len(arg)} chars > limit {MAX_APP_ARG_CHARS}")
        if "\x00" in arg:
            raise ValueError(f"argv[{i}] contains a NUL byte")
    return resolve_app_program(parts)


def resolve_app_program(argv: list[str]) -> list[str]:
    """Resolve argv[0] against the system PATH; refuse early when it is absent.

    应用窗口交给后端的 argv 不经过 shell（PTY / ConPTY / exec 三条路都是
    ``Popen(argv)``），所以 PATH 解析必须在这里做一次。规则：

    - argv[0] 带路径分隔符、是绝对路径或以 ``.`` 开头 → 原样（调用方自己指定的
      位置，后端不插手）；
    - 裸程序名 → :func:`shutil.which`；找到就换成绝对路径，让三条后端拿到同一份；
    - 找不到 → :class:`ValueError`，消息直接告诉用户先安装（``scripts/install.py``）
      或把程序放进 PATH。开窗阶段就会显示这句话，而不是开出一个空壳。
    """
    head = argv[0] if argv else ""
    if not head or head.startswith(".") or "/" in head or "\\" in head:
        return argv
    found = shutil.which(head)
    if found:
        return [found, *argv[1:]]
    raise ValueError(
        f"命令不存在：{head}。请先安装（运行 python3 scripts/install.py），"
        "或把该程序加入 PATH 后重试。")


def shell_start_dir(start_dir: str = "") -> str:
    """子 shell / 子应用该在哪个目录里醒来：配置的那一个，没有就用户主目录。

    为什么必须明说而不是留空：留空＝继承服务进程自己的 cwd，而开发机上那个是
    ``D:\\edesk\\.dev-state``（scripts/dev_serve.py:61 为躲 2026-09-25 的同名遮蔽坑，
    特意把服务起在状态目录里）。后果是桌面里每一扇终端窗一开就是
    ``PS D:\\edesk\\.dev-state>``，lazygit 这类程序当场报「Not in a git repository」
    退出——用户看到的正是「打开程序要点回车、开了又是个空壳」。内部状态目录不是
    用户终端的家，主目录才是；与 :class:`ExecTerminalSession` 起手那一行同口径。

    ``[terminal] start_dir`` 那一格（2026-12-06）是给这类程序准备的：主目录不是
    git 仓库、也没有文档时，lazygit 会停在「Not in a git repository. Continue?」
    等一次按键，glow 开出来是空屏——正是用户第 4 条要点掉的「额外确认」。
    指到一个真仓库/工作目录，它们点开就是内容。填了却不存在的目录不算数，
    照旧回主目录（配置写错不该把人关在门外）。

    2026-12-12 用户裁决把优先级钉回主目录：「每次新开终端都到用户 home（Windows 为
    C:\\Users\\<user>，Linux 用对应用户 home）」。所以这一格**默认不填**（dev-state 里
    那两份配置的工程目录钉子已撤），要 lazygit 直接进仓库时由用户自己 ``cd`` 或
    明知故犯地把 start_dir 钉上——不再拿一台机器的偏好当全局默认。
    """
    if start_dir and os.path.isdir(start_dir):
        return start_dir
    home = os.path.expanduser("~")
    return home if os.path.isdir(home) else os.getcwd()


def _argv_display(argv: list[str]) -> str:
    """把 argv 打成一行**给人看、也给审计**的命令文本（OSC 133;E 的那段）。

    拆词口径必须和 :func:`split_commandline` 同源（:func:`_host_is_posix`）：
    POSIX 用 ``shlex.quote``，与 /bin/sh 的引号方言一致；Windows 上 cmd.exe 的
    方言（``%VAR%`` / ``^``）我们本来就不承诺还原，所以只在含空格或引号时补一对
    双引号，其余原样——审计要读的是「跑了什么」，不是一份假装能重放的字符串。
    """
    if _host_is_posix():
        return " ".join(shlex.quote(a) for a in argv)
    out = []
    for a in argv:
        needs = (not a) or " " in a or "\t" in a or '"' in a
        out.append(f'"{a}"' if needs else a)
    return " ".join(out)


def _kill_tree(proc: Optional[subprocess.Popen], *, grace: float = 2.0) -> None:
    """把**整棵进程树**按下去，不放过孙子（规格 2.3·4 前半句的落点）。

    为什么原来的 :class:`ExecTerminalSession` 不够：它每条命令一次
    ``subprocess.run(shell=True)``，一锤子打到自然退出或 60 秒超时（第 401 行），
    会话关闭时那个 ``run()`` 早就返回了，压根没有「还在跑的子进程」可关；而应用
    模式是**流式长驻**的，``close()`` 必须真的能掐住一个还没写完的进程。

    - POSIX：子进程 spawn 时带了 ``start_new_session=True``，它的 pgid 就是自己的
      pid（与 :mod:`.terminal_pty` 同一口径，那里 ``close()`` 也是 ``killpg``）——
      先 ``SIGTERM`` 给整组，等 ``grace`` 秒，没死透再 ``SIGKILL``。
    - Windows：没有进程组信号可用。用系统自带的 ``taskkill /F /T``（``/T`` 才管
      子孙），失败再退回 ``proc.kill()`` 至少杀直接子进程。``taskkill`` 是 OS
      组件、不是第三方依赖（红线 3 说的是包与 CDN）。

    幂等：进程已经退了就直接返回；一切失败都只记日志——关会话不该被杀进程失败顶死。
    """
    if proc is None:
        return
    if proc.poll() is not None:
        _close_pipes(proc)
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=grace + 3,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("taskkill failed for pid %s: %s", proc.pid, exc)
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        deadline = time.time() + grace
        while proc.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
    try:
        proc.wait(timeout=grace + 3)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=grace)
        except (OSError, subprocess.SubprocessError):
            log.warning("terminal app process %s refused to die", proc.pid)
    _close_pipes(proc)


def _close_pipes(proc: subprocess.Popen) -> None:
    """关掉管道句柄：读线程卡在 ``read()`` 上时，这是让它醒来的最后一公里。"""
    for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None),
                   getattr(proc, "stdin", None)):
        try:
            if stream is not None and not stream.closed:
                stream.close()
        except OSError:
            pass


def _console_encoding() -> str:
    """Encoding the host shell prints with (GBK on zh-CN Windows, UTF-8 elsewhere)."""
    try:
        import locale
        return locale.getpreferredencoding(False) or "utf-8"
    except Exception:  # noqa: BLE001
        return "utf-8"


def _ch_width(ch: str) -> int:
    """Display columns for one character: 2 for East Asian wide/fullwidth."""
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


class _ColumnWrap:
    """Hard-wrap a byte stream to the viewport width the client asked for.

    Why it exists (表二 #1 的 Windows 半边): ``terminal_exec.resize()`` used to
    store ``cols``/``rows`` and nothing read them, so a resize genuinely did
    nothing -- the child's output arrived as the child wrote it and the browser
    wrapped it at whatever width it happened to render. That is not a resize,
    it is a coincidence. Breaking the stream here makes ``cols`` a property of
    the *bytes*, which is the most a line-mode backend can honestly do without
    ConPTY (表二 #20, deliberately not attempted this round).

    Honest limits, all deliberate:
    * only *new* output is wrapped; lines already on the screen are not
      re-flowed, because this backend keeps no cell buffer to re-flow from
      (the frontend's own reflow in ``term.js`` covers the visual side);
    * escape sequences are copied verbatim and counted as zero width, and no
      break is ever inserted inside one -- a torn CSI/OSC is worse than a
      slightly long line;
    * tabs advance to the next 8-column stop instead of being passed to a
      console we do not have, and backspace walks the counter back one column
      so the line-editor echo (``\\b \\b``) does not drift;
    * the counter is per session and resets on any CR/LF.
    """

    def __init__(self, cols: int) -> None:
        self.cols = max(1, cols)
        self.col = 0

    def set_cols(self, cols: int) -> None:
        self.cols = max(1, cols)

    @staticmethod
    def _escape_end(text: str, start: int) -> int:
        """Index just past the escape sequence beginning at ``text[start]``."""
        nxt = text[start + 1] if start + 1 < len(text) else ""
        if nxt == "[":
            i = start + 2
            while i < len(text) and not (0x40 <= ord(text[i]) <= 0x7E):
                i += 1
            return min(i + 1, len(text))
        if nxt == "]":
            bel = text.find("\x07", start + 2)
            st = text.find("\x1b\\", start + 2)
            ends = [p for p in (bel, st) if p >= 0]
            if not ends:
                return len(text)      # unterminated: copy the rest verbatim
            end = min(ends)
            return end + (1 if end == bel else 2)
        if nxt in ("P", "_", "^", "X"):     # DCS / OSC-ish / PM / SOS: BEL or ST
            bel = text.find("\x07", start + 2)
            return len(text) if bel < 0 else bel + 1
        return start + 2 if nxt else start + 1

    def feed(self, text: str) -> str:
        if not text:
            return ""
        out: list[str] = []
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":
                j = self._escape_end(text, i)
                out.append(text[i:j])
                i = j
                continue
            if ch in ("\r", "\n"):
                out.append(ch)
                self.col = 0
                i += 1
                continue
            if ch == "\b":
                out.append(ch)
                self.col = max(0, self.col - 1)
                i += 1
                continue
            if ch == "\t":
                width = _TAB_STOP - (self.col % _TAB_STOP)
                if self.col + width > self.cols:
                    out.append("\r\n")
                    self.col = 0
                out.append(ch)
                self.col += width
                i += 1
                continue
            if ord(ch) < 32 or ord(ch) == 0x7f:
                out.append(ch)          # other controls: pass, zero width
                i += 1
                continue
            width = _ch_width(ch)
            if self.col + width > self.cols:
                out.append("\r\n")
                self.col = 0
            out.append(ch)
            self.col += width
            i += 1
        return "".join(out)


class ExecTerminalSession(TerminalSession):
    def __init__(self, backend: "ExecTerminalBackend", session_id: str,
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
        self._event_callback = None
        self._osc = OscTap()
        self._wrap = _ColumnWrap(cols)
        self._line = ""                       # 当前输入行（自绘行编辑）
        self._cwd = os.path.expanduser("~")
        #: 133;E 去重（同一条命令行只报一次，供 L1 审计与前端共用）
        self._last_reported_command: str | None = None

    @property
    def session_id(self) -> str:
        return self._id

    def set_output_callback(self, callback: OutputCallback | None) -> None:
        self._callback = callback
        if callback is not None:
            # 无横幅（用户批注：长串控制字「干什么也不知道」）——直接给提示符。
            self._emit(self._prompt())

    def set_event_callback(self, callback) -> None:
        """L1 hook (same shape as the PTY backend, not an L0 contract method).

        ``callback(kind, data)`` is invoked synchronously on the event loop:
        unlike the PTY backend there is no reader thread here, so the manager
        does not need a thread hop.
        """
        self._event_callback = callback

    async def write(self, data: str) -> None:
        if not self._alive:
            return
        for ch in data:
            if ch in ("\r", "\n"):
                self._emit("\r\n")
                await self._execute(self._line)
                self._line = ""
            elif ch == "\x7f":                # Backspace：本地行编辑（\b \b 擦一列）
                if self._line:
                    self._line = self._line[:-1]
                    self._emit("\b \b")
            elif ch == "\x03":                # Ctrl+C：弃当前行；执行中的命令无法中断（诚实）
                self._emit("^C\r\n" + self._prompt())
                self._line = ""
            elif ch == "\x1b" or (len(ch) == 1 and ord(ch) < 32 and ch != "\t"):
                continue                      # 其余控制字符：方向键序列等，行模式无补全，吞掉
            else:
                self._line += ch
                self._emit(ch)

    async def resize(self, cols: int, rows: int) -> None:
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        self._cols, self._rows = cols, rows
        # 生效的那一半：后续输出按新宽度折行（已上屏的行不回头重排，理由见
        # :class:`_ColumnWrap`）。rows 在本后端确实无用——行模式没有屏幕高度概念，
        # 这一点写进诚实清单而不是假装支持。
        self._wrap.set_cols(cols)

    async def info(self) -> TerminalInfo:
        return TerminalInfo(
            session_id=self._id,
            cols=self._cols,
            rows=self._rows,
            alive=self._alive,
            scrollback_limit=self._scrollback_limit,
            shell="exec",
            started_at=self._started_at,
            extra={"exit_code": None if self._alive else self._exit_code,
                   "cwd": self._cwd,
                   # 与 PTY 后端的 info().extra 同一口径：告诉 L1/前端 133/7 这些
                   # 事件是从哪来的（合成 vs 注入的 rc），排查时不必猜。
                   "shell_integration": "exec-synthesized"},
        )

    async def close(self) -> None:
        """Idempotent."""
        if self._alive:
            self._alive = False
            self._exit_code = 0
        self._backend._forget(self._id)

    # -- internals -------------------------------------------------------------

    def _prompt(self) -> str:
        # 133;P;Cwd 随每次提示符发出（比 OSC 7 的 file:// URI 更适合这里：宿主
        # 路径在 Windows 上是 ``C:\\x``，压根没有诚实的 file:// 拼法，而参数块
        # 形式对两家的路径语法都成立）。L1 只在变化时发帧，所以不会成为洪水。
        return (format_osc(f"133;P;Cwd={sanitize_text(self._cwd, 2000)}")
                + f"{self._cwd}{'>' if os.name == 'nt' else '$'} ")

    def _emit(self, text: str) -> None:
        """Put ``text`` on the wire: OSC tap first, then column wrapping.

        Order matters. The tap must see the bytes as the producer wrote them
        (so a sequence is recognised whole), and only its *passthrough* gets
        wrapped -- wrapping before scanning would tear long OSC payloads in
        half and the 133/7 events would simply stop existing.
        """
        if not text:
            return
        passthrough, events = self._osc.feed(text)
        if passthrough:
            self._forward(self._wrap.feed(passthrough))
        for event in events:
            self._push_event(event)

    def _forward(self, text: str) -> None:
        callback = self._callback
        if callback is None or not text:
            return
        try:
            result = callback(text)
        except Exception:  # noqa: BLE001 -- a broken sink must not kill the session
            log.exception("terminal output callback failed")
            return
        if asyncio.iscoroutine(result):
            try:
                asyncio.get_running_loop().create_task(result)
            except RuntimeError:
                result.close()

    def _push_event(self, event: OscEvent) -> None:
        callback = self._event_callback
        if callback is None:
            return
        try:
            callback(event.kind, event.data)
        except Exception:  # noqa: BLE001 -- never lose the stream over an event
            log.exception("terminal event callback failed (%s)", event.kind)

    def _argv(self, cmd: str) -> list[str] | None:
        """内置命令的 argv；引号不配对时打一句实话就返回 ``None``。

        为什么不「尽力而为」地拆半截：``exit '3`` 若被半吞成 ``exit``，用户就在一
        个他没要求过的退出码上登出；``cd 'My Docs`` 半吞会把目录切错。报错不执行。
        """
        try:
            return split_commandline(cmd)
        except ValueError as exc:
            self._emit(f"[parse error: {exc}]\r\n" + self._prompt())
            return None

    async def _execute(self, line: str) -> None:
        cmd = line.strip()
        if not cmd:
            self._emit(self._prompt())
            return
        # 命令分段（表二 #4/#11 的 Windows 半边）：宿主 shell 是一锤子进程，不会
        # 自己报 OSC 133，所以这里替它报。E 段带**整条命令行**——口令红线的界线
        # 就在这里：一条命令一次，绝不逐键；PTY 那条路由注入的 rc 报同样的格式。
        self._report_command_start(cmd)
        # 内置命令分派只看第一个词：词表就是 exit/quit/cd 三个命令名，不含空格也不
        # 含引号，所以这里用裸 split 是安全的；参数本身一律走 split_commandline。
        head = cmd.split(maxsplit=1)[0].lower()
        if head in ("exit", "quit"):
            parts = self._argv(cmd)
            if parts is None:                # 拆不动：已经打给用户实话，什么都不做
                self._report_command_end(2)
                return
            code = 0
            if len(parts) > 1 and parts[1].lstrip("-").isdigit():
                code = int(parts[1])
            self._alive = False
            self._exit_code = code
            self._report_command_end(code)
            self._emit(f"logout\r\n[process exited with code {code}]\r\n")
            self._backend._forget(self._id)
            return
        if head == "cd":
            parts = self._argv(cmd)
            if parts is None:
                self._report_command_end(2)
                return
            rc = self._chdir(parts[1] if len(parts) > 1 else "")
            self._report_command_end(rc)
            self._emit(self._prompt())
            return
        out, err, rc, timed_out = await asyncio.to_thread(self._run_blocking, cmd)
        if not self._alive:
            return
        for chunk in (out, err):
            if chunk:
                self._emit(chunk.replace("\r\n", "\n").replace("\r", "\n")
                            .replace("\n", "\r\n"))
        if timed_out:
            self._emit(f"[command timed out after {_CMD_TIMEOUT_SECONDS}s]\r\n")
        elif rc != 0 and not out and not err:
            self._emit(f"[exit code {rc}]\r\n")
        self._report_command_end(-1 if timed_out else rc)
        self._emit(self._prompt())

    def _report_command_start(self, cmd: str) -> None:
        """OSC 133 E/C: the whole command line, then "execution started"."""
        self._emit(format_osc(f"133;E;{sanitize_text(cmd, 2000)}")
                   + format_osc("133;C"))

    def _report_command_end(self, rc: int) -> None:
        """OSC 133 D: the exit status of exactly one command (表二 #11)."""
        self._emit(format_osc(f"133;D;{int(rc)}"))

    def _run_blocking(self, cmd: str):
        enc = _console_encoding()
        try:
            proc = subprocess.run(
                cmd, shell=True, cwd=self._cwd,
                capture_output=True, timeout=_CMD_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            def _dec(b):
                return (b or b"").decode(enc, errors="replace")
            return _dec(exc.stdout), _dec(exc.stderr), -1, True
        except OSError as exc:
            return "", f"[spawn failed: {exc}]\n", -1, False

        def _dec(b):
            return (b or b"").decode(enc, errors="replace")
        return _dec(proc.stdout), _dec(proc.stderr), proc.returncode, False

    def _chdir(self, target: str) -> int:
        """切目录，并返回给 133;D 段的退出码（0 成功 / 1 目录不存在 / 2 参数为空不算失败）。

        入参是**已经拆过词**的 argv 元素，所以这里不再自己剥引号
        （旧口径 ``strip('"').strip("'")`` 只认「整串首尾各一枚」，`cd "a'` 这种
        会剥出个怪路径；引号语义归 :func:`split_commandline` 管）。
        """
        raw = target.strip()
        if not raw:
            return 0
        path = raw if os.path.isabs(raw) else os.path.join(self._cwd, raw)
        path = os.path.normpath(path)
        if os.path.isdir(path):
            self._cwd = path
            return 0
        self._emit(f"[no such directory: {raw}]\r\n")
        return 1


class AppExecTerminalSession(ExecTerminalSession):
    """功能性终端（应用外壳）在这台非 POSIX 开发机上的落点：argv 直跑、无提示符。

    与 :class:`ExecTerminalSession` 的差别只有三条，且每一条都对着规格 2.1 的表：
    - **不画提示符**（2.1「通常不显示 shell 提示符」+ 2.3·1「提示符永远由 shell
      生成」）：这一路上根本没有 shell，所以谁都不许画——继承来的
      :meth:`set_output_callback` 那一句 ``self._emit(self._prompt())`` 必须被顶掉；
    - **不接 readline**（2.1「用户不敲 shell 命令」）：键盘上的字符在这里只有
      Ctrl+C 有意义，其余一律丢弃，不缓存、不回显、不入历史；
    - **命令逐条 exec 且流式**（2.2「外壳终端可以做得极薄」）：一次 ``Popen`` 一个
      命令，输出边读边上屏，``close()`` 能把没跑完的那棵树一并带走（2.3·4）。

    复用而不是复制：OSC 扫描（:class:`~.terminal_osc.OscTap`）、服务端折行
    （:class:`_ColumnWrap`）、输出投递（:meth:`_forward`）、事件投递
    （:meth:`_push_event`）、133 E/C/D 的合成（:meth:`_report_command_start` /
    :meth:`_report_command_end`）全都直接吃父类的，规格第七章「代码里只允许有一处
    实现」在后端这一侧同样成立。
    """

    def __init__(self, backend: "ExecTerminalBackend", session_id: str,
                 cols: int, rows: int, scrollback_limit: int,
                 argv: Optional[list[str]] = None) -> None:
        super().__init__(backend, session_id, cols, rows, scrollback_limit)
        #: 随会话一起生灭的那棵树的**根**（同一时刻只跑一条命令，见 :meth:`_pump`）。
        self._proc: Optional[subprocess.Popen] = None
        self._queue: deque[list[str]] = deque()
        self._busy = False
        self._cancel_requested = False
        self._timeout_hit = False
        self._timer: Optional[threading.Timer] = None
        self._startup = clean_argv(argv) if argv else None
        #: ``_emit`` 会被两类线程打到（事件循环里的 exec/cancel，和读线程里的
        #: 输出）。父类的 OscTap 与 _ColumnWrap 都是**有状态**的，串成一串比加锁
        #: 更省事，也符合 PTY 那条路「tap 只归读线程」的纪律。
        self._emit_lock = threading.Lock()
        #: 上一条命令的退出码，供 ``info().extra`` 与 L1 的状态机取用。
        self._last_exit_code: Optional[int] = None
        self._app_name = _argv_display(self._startup) if self._startup else ""

    # -- L0 契约面（继承签名，语义按应用模式改） --------------------------------

    def set_output_callback(self, callback: OutputCallback | None) -> None:
        self._callback = callback
        if callback is None:
            return
        # 契约 2.3·1 的落点：一个字都不画。目录仍然要报（L1 的 cwd 帧与审计吃它，
        # api/terminal.py:516 那条去重逻辑保证它不会变成洪水），但报的是转义序列，
        # 前端 term.js:529 一带的 esc() 只把它当标注、不参与布局计算。
        self._emit(format_osc(f"133;P;Cwd={sanitize_text(self._cwd, 2000)}"))
        if self._startup:
            argv, self._startup = self._startup, None
            self._enqueue(argv)

    async def write(self, data: str) -> None:
        """只认 Ctrl+C：中断当前命令。其余按键丢弃。

        为什么不缓存、不解释：一旦这里开始「看懂」用户输入，外壳就变成第二个
        shell，规格 2.2 列的三条污染（历史、Tab、会话残留）会一路涨回来。
        需要 shell 语义的用户走完整终端那条窗口，那是另一个形态的职责。
        """
        if not self._alive or "\x03" not in data:
            return
        await self.cancel()

    async def info(self) -> TerminalInfo:
        return TerminalInfo(
            session_id=self._id,
            cols=self._cols,
            rows=self._rows,
            alive=self._alive,
            scrollback_limit=self._scrollback_limit,
            # shell 字段留 "app"：前端 term.js:1056 按它挑「mock/连接中」那一类
            # 文案，L1 审计与 info().extra 一起构成「这条会话不是 shell」的证据。
            shell="app",
            started_at=self._started_at,
            extra={
                "exit_code": None if self._alive else self._exit_code,
                "cwd": self._cwd,
                "app_mode": True,
                # 这条路没有 tty，TUI 类应用请走 PTY 后端那条 spawn_app；把这件事
                # 写成数据而不是靠前端猜，前端据此决定要不要把键入权交给输出区。
                "app_input": False,
                "app_command": self._app_name[:COMMAND_DISPLAY_MAX],
                "running": self._busy,
                "last_exit_code": self._last_exit_code,
                "shell_integration": "app-synthesized",
            },
        )

    async def close(self) -> None:
        """幂等：窗口关掉 → 进程树一起没（规格 2.3·4 前半句）。"""
        self._alive = False
        with self._emit_lock:
            self._queue.clear()
            timer, self._timer = self._timer, None
            proc, self._proc = self._proc, None
            self._busy = False
        if timer is not None:
            timer.cancel()
        self._exit_code = 0
        if proc is not None:
            # 杀树是阻塞活（等 SIGTERM 生效、等 wait()），放到工作线程去，
            # 别把事件循环按住——关一个窗口不该让整个面板卡 2 秒。
            await asyncio.to_thread(_kill_tree, proc)
        self._backend._forget(self._id)

    # -- 应用模式的专属口（L1 用 getattr 找，不属于冻结的 L0 契约） ---------------

    async def exec_command(self, argv: object) -> None:
        """跑一条应用发来的命令；跑着就排队，**永不并发第二条**。

        为什么不并发：两条命令的输出会在同一个流里交错，屏幕上就是两件事糊成一
        坨；而「交错」这种东西没人能事后复原，比报错糟得多。
        """
        if not self._alive:
            raise ValueError("session is closed")
        self._enqueue(clean_argv(argv))

    async def app_write(self, text: object) -> None:
        """应用要「写给用户看」的文本：走与命令输出完全同一条管道。

        同一条管道的意思是：它也过 OSC 扫描、也按 cols 折行、也进 L1 的
        scrollback（``api/terminal.py:422`` 那份），所以断线重挂时它照样回放。
        另开一条「写字到屏幕上」的旁路＝第二套真相源，规格第七章不允许。
        """
        if not self._alive or not isinstance(text, str) or not text:
            return
        self._emit(_normalize_app_text(text))

    async def cancel(self) -> None:
        """中断当前命令，并放弃排队里的后续命令（一次 Ctrl+C 表两件事：停手）。"""
        with self._emit_lock:
            queued = len(self._queue)
            self._queue.clear()
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
        proc = self._proc
        if proc is None:
            return
        self._cancel_requested = True
        with self._emit_lock:
            self._emit_raw("[interrupted]\r\n")
        await asyncio.to_thread(_kill_tree, proc)
        if queued:
            with self._emit_lock:
                self._emit_raw(f"[{queued} queued command(s) dropped]\r\n")

    # -- 内部 -------------------------------------------------------------------

    def _emit(self, text: str) -> None:
        """父类的 OSC + 折行管道，套一把串行锁（理由见 ``__init__``）。"""
        with self._emit_lock:
            self._emit_raw(text)

    def _emit_raw(self, text: str) -> None:
        """:meth:`ExecTerminalSession._emit` 的原样转发——**已经握着锁时才准调用**。

        为什么要拆两层而不是在父类里加锁：仿真、折行、OSC 扫描这三件事全仓只有
        一份（规格第七章），应用模式只是给它排个队，不该再造一份。
        """
        super()._emit(text)

    def _enqueue(self, argv: list[str]) -> None:
        with self._emit_lock:
            self._queue.append(argv)
        self._pump()

    def _pump(self) -> None:
        """队列 → 一条在跑的进程；同一时刻最多一条。"""
        with self._emit_lock:
            if self._busy or self._proc is not None or not self._queue:
                return
            argv = self._queue.popleft()
            self._busy = True
            self._cancel_requested = False
            self._timeout_hit = False
            display = _argv_display(argv)
            if not self._app_name:
                self._app_name = display[:COMMAND_DISPLAY_MAX]
        self._report_command_start(display)
        try:
            proc = subprocess.Popen(
                argv,
                cwd=self._cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                close_fds=True,
                env=os.environ.copy(),
                **_app_popen_kwargs(),
            )
        except (OSError, ValueError) as exc:
            # 拆词没错、形状没错，只是这个可执行文件不存在/不可执行：如实打在屏幕
            # 上并给一个非零退出码，不许演成「命令跑过了」。
            with self._emit_lock:
                self._proc = None
                self._busy = False
                self._emit_raw(f"[spawn failed: {exc}]\r\n")
            self._report_command_end(-1)
            self._pump()
            return
        with self._emit_lock:
            self._proc = proc
        timer = threading.Timer(_CMD_TIMEOUT_SECONDS, self._on_timeout, args=(proc,))
        timer.daemon = True
        self._timer = timer
        timer.start()
        threading.Thread(
            target=self._read_proc, args=(proc,),
            name=f"ed-app-{self._id[:6]}", daemon=True,
        ).start()

    def _on_timeout(self, proc: subprocess.Popen) -> None:
        """60 秒到了：先说清楚，再把树按下去（沿用父类那套超时口径）。"""
        if proc.poll() is not None:
            return
        self._timeout_hit = True
        with self._emit_lock:
            self._emit_raw(
                f"\r\n[command timed out after {_CMD_TIMEOUT_SECONDS}s]\r\n")
        _kill_tree(proc)

    def _read_proc(self, proc: subprocess.Popen) -> None:
        """读线程：字节 → 宿主编码 → ``_emit``（OSC 扫描 + 折行都在锁里）。"""
        enc = _console_encoding()
        stream = proc.stdout
        try:
            while True:
                try:
                    raw = stream.read(_APP_READ_CHUNK)
                except (OSError, ValueError):   # close() 把管道掐了也会走到这里
                    break
                if not raw:
                    break
                self._emit(raw.decode(enc, errors="replace")
                            .replace("\r\n", "\n").replace("\r", "\n")
                            .replace("\n", "\r\n"))
        finally:
            try:
                rc = proc.wait(timeout=_CMD_TIMEOUT_SECONDS + 10)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                rc = proc.poll()
                if rc is None:
                    rc = -1
            with self._emit_lock:
                timer, self._timer = self._timer, None
                # ``self._proc is proc`` 是「这条命令还是我认的那一条」的唯一凭据：
                # close() 会先把 _proc 摘走，此时补一段 133;D 反而会让 L1 多记一条
                # 用户没看过的命令审计（api/terminal.py:542 那条审计就挂在 D 段上）。
                finished = self._proc is proc
                if finished:
                    self._proc = None
                    self._busy = False
            if timer is not None:
                timer.cancel()
            if finished and self._alive:
                code = 130 if self._cancel_requested else (-1 if self._timeout_hit else rc)
                self._last_exit_code = code
                self._report_command_end(code)
                # 会话本身不退：应用窗口还开着，下一条命令还得能跑。
                self._pump()

    async def resize(self, cols: int, rows: int) -> None:
        # 父类的实现就是对的（后续输出按新宽度折行，已上屏的不回头重排），这里只是
        # 显式声明「应用模式同样只做到这一档」，别让人误以为这里另有 ConPTY。
        await super().resize(cols, rows)


def _app_popen_kwargs() -> dict:
    """让子进程自成一个可整族 kill 的单位：POSIX 开新会话，Windows 开新进程组。

    ``start_new_session=True`` 与 :mod:`.terminal_pty` 的 spawn 同一口径（那里
    ``close()`` 靠 ``os.killpg`` 收全组，见 terminal_pty.py:199），这样
    :func:`_kill_tree` 在两家都能用「一条信号打一组」而不是「挨个猜 pid」。
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _normalize_app_text(text: str) -> str:
    """把应用要写的文本整成终端流：留 \\t、把换行统一成 CRLF、其余控制字符剔掉。

    为什么剔：``app_write`` 是给应用「说一句话」的通道，不是按键通道——留着
    ``\\x1b[2J`` 或 ``\\x03`` 就等于允许应用往会话里注入中断/清屏，那是输入语义，
    归 :meth:`write` 管（而 :meth:`write` 只认 Ctrl+C）。转义序列里 OSC（``\\x1b]``）
    也一并剔掉：标注提示符区间的序列由后端合成（契约 2.3·1），不该由应用代笔。
    """
    kept = []
    for ch in text:
        if ch in ("\n", "\t"):
            kept.append(ch)
            continue
        if ch == "\r":
            continue                     # 换行统一由下一句成对给出，不留裸 CR
        if ord(ch) < 32 or ord(ch) == 0x7f:
            continue
        kept.append(ch)
    return "".join(kept).replace("\n", "\r\n")


class ExecTerminalBackend(TerminalBackend):
    """:class:`MockTerminalBackend`'s big sibling: the same line protocol, but
    each line really runs on the host shell."""

    CAPABILITIES = TERMINAL_NAMES

    def __init__(self, config: TerminalConfig | None = None) -> None:
        self._config = config or TerminalConfig()
        self._sessions: dict[str, ExecTerminalSession] = {}
        self._closed = False

    def capabilities(self) -> set[str]:
        return set() if self._closed else set(TERMINAL_NAMES)

    async def spawn(self, cols: int, rows: int) -> ExecTerminalSession:
        if self._closed:
            raise RuntimeError("terminal backend is closed")
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        session_id = f"x{int(time.time() * 1000):x}-{os.urandom(3).hex()}"
        session = ExecTerminalSession(
            self, session_id, cols, rows, self._config.scrollback_limit
        )
        self._sessions[session_id] = session
        return session

    async def spawn_app(self, cols: int, rows: int,
                        argv: Optional[list[str]] = None) -> AppExecTerminalSession:
        """应用外壳用的 spawn：不交 shell，只交一个可整族 kill 的子进程位。

        为什么单独开一个方法而不动 :meth:`spawn`：``base.py`` 的 L0 契约写着
        “The shell to run is *not* a parameter”（backends/base.py:110-116，防的是
        客户端指定解释器）。这里多出来的参数是**要跑的命令本身**，它由应用面板发出、
        经 :func:`clean_argv` 校验、并且**不经过 shell**，比整行喂 ``shell=True``
        窄一档；权限那一侧仍然由 L1 的 admin 闸兜着（api/terminal.py 的 handle_ws_frame）。
        """
        if self._closed:
            raise RuntimeError("terminal backend is closed")
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        session_id = f"a{int(time.time() * 1000):x}-{os.urandom(3).hex()}"
        session = AppExecTerminalSession(
            self, session_id, cols, rows, self._config.scrollback_limit, argv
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
