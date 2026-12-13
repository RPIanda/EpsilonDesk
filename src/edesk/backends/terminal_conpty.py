"""ConPTY terminal backend: Windows 上唯一一条「真终端」的路。

为什么这个文件存在（用户 2026-11-14 原话：「这个响应的流太慢了，响应不够及时。
很卡」）：POSIX 那边有 :mod:`.terminal_pty`，Windows 这边过去只有
:mod:`.terminal_exec`——一行命令起一个进程、跑完才把输出一次性吐回来。那不是
「慢」，那是**没有流**：``python``/``top``/``lazygit`` 这类交互程序在上面根本
活不了，键入也要等一行结束才有回声。ConPTY 是 Windows 10 1809 起内建的伪控制台
（真 tty 语义：行编辑、光标寻址、ANSI 透传、resize 事件），本机已端到端验通
cmd / powershell / Git Bash 三个 shell（启动横幅、回显命中、resize HRESULT=0、
exit code=0）。

零第三方依赖：只用 ``ctypes`` 直接调 ``kernel32`` 的五个 ConPTY/CreateProcess
入口。本机没有 winpty/pywinpty，pip 也装不上（外网通道见项目备忘），所以这不是
「省事」，是唯一可行且已验证的路。

三处 ctypes 陷阱（原型阶段各踩过一次，都在这份代码里定死，别再改回去）：

1. ``UpdateProcThreadAttribute`` 的 ``lpValue`` 传的是 **HPCON 句柄值本身**
   （``c_void_p(hpc)``），不是 ``byref(hpc)``；``cbSize`` = ``sizeof(HPCON)`` = 8。
   传 byref 时函数**返回成功**但属性是错的，症状是子进程照旧挂到父进程的控制台、
   管道里一个字节都没有——静默失效，最难查的一种。
2. ``bInheritHandles=FALSE`` 与清继承位都**拦不住** std 句柄被父进程的句柄顶掉
   （服务端把 stdout 重定向到日志文件时，子进程的 ``GetStdHandle`` 会拿到那个
   文件句柄，于是所有输出写进日志、ConPTY 只收到握手字节）。治法：
   ``STARTF_USESTDHANDLES`` + 三个 ``INVALID_HANDLE_VALUE``。
   不用 ``SetStdHandle`` 那条路——它动的是**父进程全局**句柄表，多线程服务端里
   会顺手打断日志。
3. ``STARTUPINFOEXW.cb`` 必须是 ``sizeof(STARTUPINFOEXW)``（112），不是
   ``STARTUPINFOW`` 的 104，且 ``lpAttributeList`` 那块缓冲区要在
   ``CreateProcessW`` 返回前一直活着（挂在 session 上）。

安全与环境（与 :mod:`.terminal_pty` 的口径差异，如实交代）：
pty 那边「环境重建不继承」+ ``HISTFILE=/dev/null`` 的两条硬化在 Windows 上**不适用**：
子进程没有 ``SystemRoot``/``PATH``/``USERPROFILE`` 连 ``cmd`` 都起不来，而
``CreateProcessW`` 传自定义环境块要另写 UTF-16 双 NUL 编码，收益为零。所以这里
``lpEnvironment=None``（继承面板进程的环境）——面板本来就是登录用户自己在桌面会话里
起的，shell 历史归用户自己，跟 pty 那条「服务端 PTY 不许往盘上漏 .bash_history」
的教训不是同一个威胁模型。
子进程 argv 一律经 :func:`subprocess.list2cmdline` 组装、直跑 ``CreateProcessW``，
**不进任何 shell**，所以参数里的 ``&``/``|``/``$()`` 只是字符。
"""

from __future__ import annotations

import os

if os.name != "nt":
    # 与 terminal_pty 的 termios/pty 同一姿态：这个模块在非 Windows 上没有意义，
    # 导入即失败，由 __main__.py 按 os.name 决定挂谁。
    raise ImportError("terminal_conpty is Windows-only")

import asyncio
import ctypes
import inspect
import logging
import shutil
import subprocess
import threading
import time
from ctypes import wintypes
from typing import Optional

from ..config import TerminalConfig
from ..model import TerminalInfo
from .base import TERMINAL_NAMES, TerminalBackend, TerminalSession
from .terminal_exec import clean_argv, shell_start_dir
from .terminal_osc import OscTap
from .shell_integration import rcfile_for

__all__ = ["ConPtyTerminalBackend", "ConPtyTerminalSession", "probe_shell_win"]

log = logging.getLogger("edesk.backends.terminal_conpty")

_READ_CHUNK = 65536
_STILL_ACTIVE = 259          # GetExitCodeProcess 的「还活着」哨兵值
_WAIT_TIMEOUT = 0x00000102
_INVALID_HANDLE = wintypes.HANDLE(-1).value

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
                ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


HPCON = ctypes.c_void_p

_k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                            ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]

_k32.CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE,
                                     wintypes.DWORD, ctypes.POINTER(HPCON)]
_k32.CreatePseudoConsole.restype = ctypes.c_long          # HRESULT
_k32.ResizePseudoConsole.argtypes = [HPCON, COORD]
_k32.ResizePseudoConsole.restype = ctypes.c_long
_k32.ClosePseudoConsole.argtypes = [HPCON]
_k32.ClosePseudoConsole.restype = None
_k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD,
                                                   wintypes.DWORD,
                                                   ctypes.POINTER(ctypes.c_size_t)]
_k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.c_size_t)]
_k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.LPCWSTR,
                                ctypes.POINTER(STARTUPINFOEXW),
                                ctypes.POINTER(PROCESS_INFORMATION)]
_k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                           ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.ResumeThread.argtypes = [wintypes.HANDLE]
_k32.ResumeThread.restype = wintypes.DWORD

_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_STARTF_USESTDHANDLES = 0x00000100
#: 挂起创建，只为在第一条用户命令跑起来之前把进程塞进作业（见 :func:`_create_client`）。
_CREATE_SUSPENDED = 0x00000004

# --------------------------------------------------------------------------
# Job Object：关窗时的「整族连坐」
# --------------------------------------------------------------------------
#: ``PROC_THREAD_ATTRIBUTE_JOB_LIST``＝12 号属性（Windows 8 起可在 CreateProcessW
#: 那一刻就把子进程放进作业，抢在它 fork 第一个子孙之前）。
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000B
#: ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``：作业最后一个句柄被关掉时，**作业里的每一
#: 个进程**一起终止——子孙也算。这正是「按会话的 pgid / Job Object 杀，不按进程名杀」
#: 在 Windows 侧的等价物：Windows 没有进程组信号，而作业就是我们给每条会话自立的组。
#: 参照 ttyd/ConPTY 生态与 VS Code 的终端进程树收法（ConPTY + 作业句柄 lifetime 绑定）。
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
#: ``SetInformationJobObject`` 的那一档信息类。
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong)]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


_k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_k32.CreateJobObjectW.restype = wintypes.HANDLE
_k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, wintypes.INT,
                                         ctypes.c_void_p, wintypes.DWORD]
_k32.SetInformationJobObject.restype = wintypes.BOOL
_k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_k32.AssignProcessToJobObject.restype = wintypes.BOOL


def _create_kill_job() -> int:
    """开一个「关句柄即杀全族」的作业，返回句柄值（整数）。失败回 0。

    回 0 而不是抛异常：作业只是**更强的那条兜底**，起不来也必须照样能把 shell 挂上
    ConPTY（旧口径下根本就没这个作业）。少了它，teardown 退回
    ``ClosePseudoConsole`` + ``TerminateProcess``，行为不比改前差。
    """
    hjob = _k32.CreateJobObjectW(None, None)
    if not hjob:
        log.warning("CreateJobObjectW: %s", _win_error("CreateJobObjectW"))
        return 0
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = _k32.SetInformationJobObject(
        hjob, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
        ctypes.sizeof(info))
    if not ok:
        log.warning("SetInformationJobObject(KILL_ON_JOB_CLOSE): %s",
                    _win_error("SetInformationJobObject"))
        _k32.CloseHandle(hjob)
        return 0
    return int(hjob)


def _win_error(what: str) -> str:
    return f"{what} failed: GetLastError={ctypes.get_last_error()}"


def conpty_supported() -> bool:
    """CreatePseudoConsole 在不在（Windows 10 1809 起才有）。

    不在就是「这台机器给不了真终端」，如实说：capabilities() 返回空集，
    L1 回 terminal unavailable，__main__ 退回 exec 后端，而不是假装能跑。
    """
    try:
        _k32.CreatePseudoConsole
    except AttributeError:
        return False
    return True


_AVAILABLE = conpty_supported()


# --------------------------------------------------------------------------
# shell 探测
# --------------------------------------------------------------------------

#: Git for Windows 的常见落点（含便携版）。$SHELL 为空时按这个顺序找。
_GIT_BASH_CANDIDATES = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Git", "bin", "bash.exe"),
)


def _usable(path: str) -> bool:
    """存在的可执行文件才算数——与 pty 的 probe_shell 同一条判据。"""
    return bool(path) and "\x00" not in path and "\n" not in path and os.path.isfile(path)


def probe_shell_win(configured: str = "") -> str | None:
    """配置 → $SHELL → Git Bash → pwsh → powershell → %COMSPEC%，找不到就 None。

    为什么不直接 ``shutil.which("bash")``：Windows 上它命中的通常是
    ``System32\\bash.exe``＝WSL 启动器，把用户扔进另一个世界（盘符、编码、
    路径转换全变）。$SHELL 才是「用户自己那个 shell」，Git Bash 会设它。
    配置项允许带旗标（``powershell -NoLogo``），拆词交给 :func:`_shell_argv`。
    """
    candidates: list[str] = []
    if configured:
        candidates += _configured_candidates(configured)
    else:
        candidates.append(os.environ.get("SHELL", ""))
        # Git Bash 自己会设 EXEPATH（指向 <git>/bin），便携版安装就靠这条认得出来
        exepath = os.environ.get("EXEPATH", "")
        if exepath:
            candidates.append(os.path.join(exepath, "bash.exe"))
        candidates += _GIT_BASH_CANDIDATES
        candidates.append(shutil.which("pwsh") or "")
        candidates.append(shutil.which("powershell") or "")
        candidates.append(os.environ.get("COMSPEC", ""))
    for candidate in candidates:
        if _usable(candidate):
            return candidate
    return None


def _configured_candidates(configured: str) -> list[str]:
    """配置串拆成候选路径：整串优先（含空格的安装路径），再退到第一个词。"""
    whole = configured.strip().strip('"')
    if _usable(whole):
        return [whole]
    head = configured.split()[0].strip('"') if configured.split() else ""
    return [head]


def _shell_argv(shell: str, configured: str = "") -> list[str]:
    """argv = shell 路径 + 旗标。旗标只来自配置，永远不由客户端给。

    bash 家族补 ``-i``：ConPTY 的 stdin 是真 tty，bash 本来就会自己判定交互式，
    但显式写出来免得某天 ConPTY 的 tty 判定变了以后静默退化成一次性执行。

    ``--rcfile`` 是 2026-11-15 补上的一支（用户口径「你 Git 做好了吗」的第一现场）：
    这一层不注入 rc，Git Bash 就不发 OSC 7/133，前端拿不到 ``term.cwd``，
    Git／Files 抽屉对着真仓库演「终端还没有目录」。走 :func:`rcfile_for` 而不是
    :func:`plan_for`——ConPTY 这边 ``lpEnvironment=None``，plan 里的 env 递不进去，
    而 bash 的集成只要 argv 里这一条就成立（zsh 靠 ZDOTDIR，因此 Windows 上照旧
    没有集成，如实登记）。操作员用配置串自己点名旗标时（``configured`` 那一支）
    一切照他的字面来，我们不往里塞东西。
    """
    if configured:
        parts = [p.strip('"') for p in configured.split()]
        if parts and (os.path.splitext(os.path.basename(parts[0]))[0].lower()
                      == os.path.splitext(os.path.basename(shell))[0].lower()):
            return parts
    name = os.path.basename(shell).lower()
    if name.startswith(("bash", "sh", "zsh", "dash")):
        rc = rcfile_for(shell)
        if rc:
            # 顺序是实测定的：MSYS bash 5.2 见到 ``-i --rcfile X``（还有 ``-i --norc``）
            # 直接回 ``bash: --: invalid option`` 然后打印 usage 退出——`-i` 后面再跟
            # 长选项就炸，``--rcfile X -i`` 与单独 ``--rcfile X`` 都正常（本机
            # 2026-11-15 在 Git Bash 里逐条试过）。所以长选项在前、`-i` 收尾。
            return [shell, "--rcfile", rc, "-i"]
        return [shell, "-i"]
    return [shell]


# --------------------------------------------------------------------------
# ConPTY 句柄族
# --------------------------------------------------------------------------

class _ConPtyHandles:
    """一对匿名管道 + 一个 HPCON。失败路径上由 :meth:`release` 一把收干净。"""

    __slots__ = ("hpc", "h_input", "h_output", "_closed")

    def __init__(self, hpc: int, h_input: int, h_output: int) -> None:
        self.hpc = hpc
        self.h_input = h_input
        self.h_output = h_output
        self._closed = False

    def release(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.hpc:
            _k32.ClosePseudoConsole(self.hpc)
            self.hpc = 0
        for attr in ("h_input", "h_output"):
            handle = getattr(self, attr)
            if handle:
                _k32.CloseHandle(handle)
                setattr(self, attr, 0)


def _create_conpty(cols: int, rows: int) -> _ConPtyHandles:
    """起 ConPTY。尺寸在**建台时**就钉死（同 pty 批㊸④：spawn 完到前端第一帧
    resize 之间不许存在一个 80×24 之外的默认尺寸，否则首屏排版就是错的）。"""
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.bInheritHandle = True          # ConPTY 要继承这两端，必须 True
    sa.lpSecurityDescriptor = None

    h_in_read, h_in_write = wintypes.HANDLE(), wintypes.HANDLE()
    h_out_read, h_out_write = wintypes.HANDLE(), wintypes.HANDLE()
    if not _k32.CreatePipe(ctypes.byref(h_in_read), ctypes.byref(h_in_write),
                           ctypes.byref(sa), 0):
        raise RuntimeError(_win_error("CreatePipe(input)"))
    if not _k32.CreatePipe(ctypes.byref(h_out_read), ctypes.byref(h_out_write),
                           ctypes.byref(sa), 0):
        _k32.CloseHandle(h_in_read)
        _k32.CloseHandle(h_in_write)
        raise RuntimeError(_win_error("CreatePipe(output)"))

    hpc = HPCON()
    hresult = _k32.CreatePseudoConsole(COORD(cols, rows), h_in_read, h_out_write, 0,
                                       ctypes.byref(hpc))
    if hresult != 0:
        for handle in (h_in_read, h_in_write, h_out_read, h_out_write):
            _k32.CloseHandle(handle)
        raise RuntimeError(f"CreatePseudoConsole HRESULT=0x{hresult & 0xFFFFFFFF:08x}")
    # 官方样例口径：ConPTY 那两端的副本由 ConPTY 自己持有，我们立刻关掉自己的
    _k32.CloseHandle(h_in_read)
    _k32.CloseHandle(h_out_write)
    return _ConPtyHandles(int(hpc.value), int(h_in_write.value), int(h_out_read.value))


def _create_client(cmdline: str, hpc: int, cwd: str,
                   hjob: int = 0) -> tuple[int, int, ctypes.Array, bool]:
    """把 cmdline 挂到 hpc 上跑起来，返回 (pid, hProcess, 属性表缓冲区, 是否已进作业)。

    属性表缓冲区必须活到 CreateProcessW 返回之后，所以交给调用方保管。
    ``cwd`` 是给子进程的起手目录——传 None 会让它继承服务自己的 cwd（开发机上
    那是 ``.dev-state``），所以一律由 :func:`shell_start_dir` 明着给。
    ``hjob`` 非 0 ⇒ 多申请一条 ``PROC_THREAD_ATTRIBUTE_JOB_LIST``，让子进程**从第一
    条指令起**就在作业里；否则它 fork 的第一个子孙会漏在作业外（事后 Assign 只管
    此后的子孙）。属性写不进去（缺 KB5004331 之类别的怪 Windows）就退回单属性表
    照开，返回值里的 ``in_job`` 报 False，调用方自己补 Assign。
    """
    n_attr = 2 if hjob else 1
    size = ctypes.c_size_t(0)
    _k32.InitializeProcThreadAttributeList(None, n_attr, 0, ctypes.byref(size))
    abuf = (ctypes.c_byte * size.value)()
    if not _k32.InitializeProcThreadAttributeList(abuf, n_attr, 0, ctypes.byref(size)):
        raise RuntimeError(_win_error("InitializeProcThreadAttributeList"))
    # 陷阱①：句柄值本身，不是 byref；cbSize = sizeof(HPCON) = 8
    if not _k32.UpdateProcThreadAttribute(
            abuf, 0, ctypes.c_void_p(_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE),
            ctypes.c_void_p(hpc), ctypes.sizeof(HPCON), None, None):
        raise RuntimeError(_win_error("UpdateProcThreadAttribute(PSEUDOCONSOLE)"))
    in_job = False
    if hjob:
        jobs = (wintypes.HANDLE * 1)(hjob)
        # 属性表里存的是**指向这组句柄的指针**，所以它必须活到 CreateProcessW 返回；
        # 挂在 abuf 上随属性表一起保命（abuf 由调用方保管，见文件里那句注释）。
        abuf._job_list_keepalive = jobs          # type: ignore[attr-defined]
        in_job = bool(_k32.UpdateProcThreadAttribute(
            abuf, 0, ctypes.c_void_p(_PROC_THREAD_ATTRIBUTE_JOB_LIST),
            ctypes.cast(jobs, ctypes.c_void_p), ctypes.sizeof(jobs), None, None))
        if not in_job:
            log.warning("UpdateProcThreadAttribute(JOB_LIST) 不可用，退回建后 Assign")

    si = STARTUPINFOEXW()
    si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)     # 陷阱③：112 不是 104
    si.lpAttributeList = ctypes.addressof(abuf)
    # 陷阱②：不这么做，子进程的 std 会被父进程的句柄顶掉（输出写进面板的日志文件）
    si.StartupInfo.dwFlags |= _STARTF_USESTDHANDLES
    si.StartupInfo.hStdInput = _INVALID_HANDLE
    si.StartupInfo.hStdOutput = _INVALID_HANDLE
    si.StartupInfo.hStdError = _INVALID_HANDLE

    pi = PROCESS_INFORMATION()
    buffer = ctypes.create_unicode_buffer(cmdline)        # CreateProcessW 会原地改它
    # 属性那条路没走通（本机实测 UpdateProcThreadAttribute(JOB_LIST) 返 ERROR 24，
    # 见 tmp/probe_job_diag.py）就改走**挂起创建 → 塞进作业 → 放行**。为什么必须挂起：
    # 建完再 Assign 之间子进程已经能跑，它拉出的第一个子孙就留在作业外，而作业正是
    # 我们唯一的整族连坐手段——那条缝不能留。
    create_flags = _EXTENDED_STARTUPINFO_PRESENT
    if hjob and not in_job:
        create_flags |= _CREATE_SUSPENDED
    if not _k32.CreateProcessW(None, buffer, None, None, False,
                               create_flags, None, cwd,
                               ctypes.byref(si), ctypes.byref(pi)):
        raise RuntimeError(_win_error(f"CreateProcessW({cmdline!r})"))
    h_thread = int(pi.hThread or 0)
    if hjob and not in_job:
        if _k32.AssignProcessToJobObject(hjob, pi.hProcess):
            in_job = True
        else:
            log.warning("AssignProcessToJobObject: %s",
                        _win_error("AssignProcessToJobObject"))
        if h_thread:
            _k32.ResumeThread(h_thread)
    if h_thread:
        _k32.CloseHandle(h_thread)
    # 结构体里的 HANDLE(c_void_p) 字段在 Python 3.12 上直接给 int（不是 ctypes 对象），
    # 所以这里不能再 .value —— 独立声明的 HPCON()/HANDLE() 实例才有 .value。
    return int(pi.dwProcessId), int(pi.hProcess or 0), abuf, in_job


# --------------------------------------------------------------------------
# 会话
# --------------------------------------------------------------------------

class ConPtyTerminalSession(TerminalSession):
    """一个挂在 ConPTY 上的子进程；读线程把阻塞的 ReadFile 桥到 asyncio 循环。

    形状与 :class:`~.terminal_pty.PtyTerminalSession` 逐条对齐（同样的 OscTap
    拆事件、同样的 run_in_executor 写、同样的 info().extra 键），差别只在
    Win32 那几行——这样 L1（api/terminal.py）与前端一条都不用改。
    """

    def __init__(self, session_id: str, backend: ConPtyTerminalBackend, *,
                 handles: _ConPtyHandles, h_process: int, pid: int, shell: str,
                 cols: int, rows: int, scrollback_limit: int,
                 loop: asyncio.AbstractEventLoop,
                 app_argv: Optional[list[str]] = None,
                 integration: Optional[str] = None,
                 attribute_list: Optional[ctypes.Array] = None,
                 h_job: int = 0) -> None:
        self._id = session_id
        self._backend = backend
        self._handles = handles
        self._h_process = h_process
        #: 「关句柄即杀全族」的作业。**必须活着别提前关**：KILL_ON_JOB_CLOSE 的触发点
        #: 是本进程持有的最后一个作业句柄被 CloseHandle，也就是 :meth:`_teardown`
        #: 那一刻。0＝这台机器给不了作业，退回 TerminateProcess 打直接子进程。
        self._h_job = h_job
        self._pid = pid
        self._shell = shell
        self._cols = cols
        self._rows = rows
        self._scrollback_limit = scrollback_limit
        self._loop = loop
        #: 非 None ⇒ 这条会话跑的是应用而不是 shell（功能性形态），
        #: 只用来对 L1 与前端交代身份；读线程/resize/close 三处共用同一份实现。
        self._app_argv = app_argv
        #: 给 L1/前端交代「这个 shell 有没有被注入 rc」：值就是 argv 里真的带上的
        #: ``--rcfile`` 那颗 shell 名，没注入＝None。写在这里而不是 info() 里现算，
        #: 是为了让「报出去的话」和「实际敲下去的命令行」不可能各说各话。
        self._integration = integration
        #: 属性表缓冲区：CreateProcessW 之后不再用，但留着比让 GC 在
        #: 任何我们没预料到的时刻回收它要稳。
        self._attribute_list = attribute_list
        self._callback = None
        self._event_callback = None
        # 只有读线程碰它（外加 join 之后的 close），所以不需要锁——同 pty。
        self._osc = OscTap()
        self._started_at = time.time()
        self._closing = threading.Event()
        self._exit_code: Optional[int] = None
        self._reader = threading.Thread(
            target=self._read_loop, name=f"ed-conpty-{session_id[:6]}", daemon=True
        )
        self._reader.start()

    # -- TerminalSession（签名冻结） -----------------------------------------

    @property
    def session_id(self) -> str:
        return self._id

    def set_output_callback(self, callback) -> None:
        self._callback = callback

    def set_event_callback(self, callback) -> None:
        """L1 钩子（不在 L0 冻结契约里）：OSC 语义抽头，同 pty 那一份。"""
        self._event_callback = callback

    async def write(self, data: str) -> None:
        payload = data.encode("utf-8")
        if not payload or self._closing.is_set() or self._exit_code is not None:
            return
        await self._loop.run_in_executor(None, self._write_all, payload)

    async def resize(self, cols: int, rows: int) -> None:
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        self._cols, self._rows = cols, rows
        if self._closing.is_set() or not self._handles.hpc:
            return
        # ConPTY 自己会把新尺寸通知客户端（控制台 resize 事件），
        # 不需要 pty 那条 SIGWINCH。
        hresult = _k32.ResizePseudoConsole(self._handles.hpc, COORD(cols, rows))
        if hresult:
            log.debug("ResizePseudoConsole HRESULT=0x%08x", hresult & 0xFFFFFFFF)

    async def info(self) -> TerminalInfo:
        self._refresh_exit_code()
        alive = self._exit_code is None and not self._closing.is_set()
        return TerminalInfo(
            session_id=self._id,
            cols=self._cols,
            rows=self._rows,
            alive=alive,
            scrollback_limit=self._scrollback_limit,
            shell=self._shell,
            started_at=self._started_at,
            extra={
                "exit_code": None if alive else self._exit_code,
                # 注入与否由 spawn 那一刻的 argv 决定（见 __init__ 里的 _integration）：
                # bash 带 --rcfile → 有 OSC 7/133；cmd/powershell/zsh 或操作员自定旗标
                # → None，「没有 OSC 流量」这一条从 info() 就能解释。
                "shell_integration": self._integration,
                # ConPTY 是真控制台，所以应用会话的键入权留在应用身上（同 pty）。
                **({"app_mode": True, "app_input": True,
                    "app_command": " ".join(self._app_argv)[:256]}
                   if self._app_argv else {}),
            },
        )

    async def close(self) -> None:
        """关台、收进程、放句柄。幂等。

        整段阻塞活（join 读线程 + 等进程退，最长 4s）丢进 executor：关窗不该把
        事件循环摁住 4 秒，那是用户说的「窗口之间切换比较卡」里的一份子。
        """
        if self._closing.is_set():
            return
        self._closing.set()
        await self._loop.run_in_executor(None, self._teardown)
        self._backend._forget(self._id)

    # -- 内部 -----------------------------------------------------------------

    def _teardown(self) -> None:
        # 1) 关 ConPTY：文档口径下客户端随之终止，读线程的 ReadFile 以
        #    ERROR_BROKEN_PIPE(232) 返回。这一步必须在 join 之前。
        if self._handles.hpc:
            _k32.ClosePseudoConsole(self._handles.hpc)
            self._handles.hpc = 0
        self._reader.join(timeout=2.0)
        reader_done = not self._reader.is_alive()
        if reader_done:
            # 读线程收工＝再没人碰抽头：把它还攥着的半截转义序列交出去，
            # 别丢掉回滚区该有的尾巴（同 pty 的 close）。
            held = self._osc.flush()
            if held:
                self._push_output(held)
        else:
            log.warning("conpty reader of %s did not exit in 2s", self._id)

        # 2) 整族连坐：先给关台留一点自己退的时间，然后**关掉作业句柄**。
        #    KILL_ON_JOB_CLOSE 的语义是「作业的最后一个句柄被关 ⇒ 作业里每个进程
        #    都被终止」，子孙也算，所以这一步替 Windows 补上了 POSIX 那条 killpg：
        #    shell 底下已经跑起来的 python/http.server/编辑器不再活在窗口之外。
        if self._h_job:
            if self._exit_code is None and self._h_process:
                _k32.WaitForSingleObject(self._h_process, 500)
                self._exit_code = self._query_exit_code()
            _k32.CloseHandle(self._h_job)
            self._h_job = 0

        # 3) 等进程自己退（关台与关作业通常已带走它），等不到就 Terminate 兜底。
        #    没拿到作业的老 Windows 上这一条仍是唯一的杀手机制，只打直接子进程。
        if self._exit_code is None and self._h_process:
            if _k32.WaitForSingleObject(self._h_process, 2000) == _WAIT_TIMEOUT:
                _k32.TerminateProcess(self._h_process, 0)
                _k32.WaitForSingleObject(self._h_process, 2000)
            self._exit_code = self._query_exit_code()

        # 4) 放句柄。读端只有在读线程确实死了之后才关——
        #    线程还阻塞在 ReadFile 上就关句柄是 use-after-free，宁可漏一个句柄。
        if self._handles.h_input:
            _k32.CloseHandle(self._handles.h_input)
            self._handles.h_input = 0
        if reader_done and self._handles.h_output:
            _k32.CloseHandle(self._handles.h_output)
            self._handles.h_output = 0
        if self._h_process:
            _k32.CloseHandle(self._h_process)
            self._h_process = 0

    def _refresh_exit_code(self) -> None:
        """主动问一次退出码——不等读线程的 EOF。

        为什么必要：shell 退了到管道 EOF 之间有一小段（ConPTY 拆台），只靠读线程
        的话 ``info()`` 会在这段时间里报 ``alive=True`` 的假话，前端的九态 chip 就
        跟着说谎。closing 期间不查：那一刻句柄正在 teardown 手里。
        """
        if self._exit_code is None and not self._closing.is_set():
            self._exit_code = self._query_exit_code()

    def _query_exit_code(self) -> Optional[int]:
        if not self._h_process:
            return None
        code = wintypes.DWORD(0)
        if not _k32.GetExitCodeProcess(self._h_process, ctypes.byref(code)):
            return None
        return None if code.value == _STILL_ACTIVE else int(code.value)

    def _write_all(self, payload: bytes) -> None:
        view = memoryview(payload)
        written = wintypes.DWORD(0)
        while view:
            chunk = bytes(view)
            if not _k32.WriteFile(self._handles.h_input, chunk, len(chunk),
                                  ctypes.byref(written), None):
                return                       # 台已关：静默收手，别往日志里刷异常
            if written.value <= 0:
                return
            view = view[written.value:]

    def _read_loop(self) -> None:
        buf = ctypes.create_string_buffer(_READ_CHUNK)
        got = wintypes.DWORD(0)
        while not self._closing.is_set():
            if not _k32.ReadFile(self._handles.h_output, buf, _READ_CHUNK - 1,
                                 ctypes.byref(got), None):
                break                        # 管道断了（关台/客户端退出）
            if got.value == 0:
                break
            self._emit(buf.raw[:got.value].decode("utf-8", "replace"))
        if self._exit_code is None:
            # EOF 之后顺手收一下，让 info() 能尽快报出退出码（同 pty 的 _read_loop）
            _k32.WaitForSingleObject(self._h_process, 5000)
            self._exit_code = self._query_exit_code()

    def _emit(self, text: str) -> None:
        """一块读到的字节拆成（要转发的正文，OSC 事件）。同 pty 的 _emit。"""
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
        except Exception:  # noqa: BLE001 -- 坏掉的 sink 不许弄死读线程
            log.exception("terminal output callback failed")
            return
        if inspect.isawaitable(result):      # 协程 sink → 跳回循环
            def _run() -> None:
                asyncio.ensure_future(result)

            try:
                self._loop.call_soon_threadsafe(_run)
            except RuntimeError:             # 循环已关（收场竞态）
                pass

    def _push_event(self, event) -> None:
        callback = self._event_callback
        if callback is None:
            return
        try:
            callback(event.kind, event.data)
        except Exception:  # noqa: BLE001 -- 事件 sink 永远不值得崩一次
            log.exception("terminal event callback failed (%s)", event.kind)


class ConPtyTerminalBackend(TerminalBackend):
    """:meth:`spawn` 开一台 ConPTY 并把配置里的 shell 挂上去。

    shell 找不到、或者这台机器的 Windows 太老没有 CreatePseudoConsole，
    capability 就是空集，L1 回「终端不可用」而不是假装能跑——与 pty 同一条纪律。
    """

    CAPABILITIES = TERMINAL_NAMES

    def __init__(self, config: TerminalConfig) -> None:
        self._config = config
        self._shell = probe_shell_win(config.shell) if _AVAILABLE else None
        self._sessions: dict[str, ConPtyTerminalSession] = {}
        self._closed = False

    def capabilities(self) -> set[str]:
        return set(TERMINAL_NAMES) if (self._shell and _AVAILABLE) else set()

    @property
    def shell(self) -> str | None:
        return self._shell

    async def spawn(self, cols: int, rows: int) -> TerminalSession:
        if self._closed or not self._shell:
            raise RuntimeError("terminal backend is closed or has no shell")
        argv = _shell_argv(self._shell, self._config.shell)
        return await self._spawn_on_conpty(
            cols, rows, argv,
            shell=self._shell, app_argv=None,
            integration=(os.path.basename(self._shell).lower().removesuffix(".exe")
                         if "--rcfile" in argv else None),
        )

    async def spawn_app(self, cols: int, rows: int, argv=None) -> ConPtyTerminalSession:
        """应用形态（规格 §2.1「典型承载＝Git TUI」）的 ConPTY 版。

        ``lazygit`` 这类 TUI 要的正是 ConPTY 给的东西：真控制台、光标寻址、
        全屏重绘、键位直收。argv 的形状闸与 pty 那条路共用 :func:`clean_argv`
        （一份实现，两处调用）。
        """
        if self._closed or not self._shell:
            raise RuntimeError("terminal backend is closed or has no shell")
        if not argv:
            # 真控制台上必须有个进程可挂：没有起手命令就没有可画的屏幕，也不许
            # 退回去挂 shell（那是「带提示符的假应用窗口」）。空 argv 那条待命路
            # 是管道后端（terminal_exec）的能力，不是这一家的。
            raise ValueError(
                "an application terminal on a real console needs a command to run")
        parts = clean_argv(argv)
        return await self._spawn_on_conpty(
            cols, rows, parts,
            shell=f"app:{os.path.basename(parts[0])}", app_argv=parts,
        )

    async def _spawn_on_conpty(self, cols: int, rows: int, argv: list[str], *,
                               shell: str,
                               app_argv: Optional[list[str]],
                               integration: Optional[str] = None) -> ConPtyTerminalSession:
        """开台 → 挂进程 → 起读线程。shell 与 app 共用这三步。"""
        if not 2 <= cols <= 1000 or not 2 <= rows <= 1000:
            raise ValueError("cols/rows must be 2-1000")
        if not _AVAILABLE:
            raise RuntimeError("this Windows has no CreatePseudoConsole (needs 10 1809+)")
        handles = _create_conpty(cols, rows)
        hjob = _create_kill_job()
        try:
            # 直跑 CreateProcessW，不进 shell：参数里的元字符只是字符
            cmdline = subprocess.list2cmdline(argv)
            pid, h_process, abuf, in_job = _create_client(
                cmdline, handles.hpc, shell_start_dir(self._config.start_dir), hjob)
            if hjob and not in_job:
                # 进不了作业（这台 Windows 两条路都失败）就把作业句柄关掉，别留一个
                # 「以为会杀全族其实不会」的空壳：teardown 会照旧走 TerminateProcess。
                _k32.CloseHandle(hjob)
                hjob = 0
        except BaseException:
            if hjob:
                _k32.CloseHandle(hjob)
            handles.release()
            raise
        session_id = f"t{int(time.time() * 1000):x}-{os.urandom(3).hex()}"
        session = ConPtyTerminalSession(
            session_id, self,
            handles=handles, h_process=h_process, pid=pid, shell=shell,
            cols=cols, rows=rows,
            scrollback_limit=self._config.scrollback_limit,
            loop=asyncio.get_running_loop(),
            app_argv=app_argv, integration=integration, attribute_list=abuf,
            h_job=hjob,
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
        return sum(1 for s in self._sessions.values() if s._exit_code is None)

    def __del__(self) -> None:  # pragma: no cover -- 尽力而为的句柄卫生
        for session in getattr(self, "_sessions", {}).values():
            try:
                session._closing.set()
                session._teardown()
            except Exception:  # noqa: BLE001 -- 解释器收场期什么都不该抛
                pass
