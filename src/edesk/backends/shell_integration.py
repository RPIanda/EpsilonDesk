"""Shell integration: the rc snippets that make OSC 7 / 133 have data.

表二 #12 (and the reason #3/#4/#11/#17 are buildable at all): a shell does not
announce its working directory or its command boundaries unless it is *told*
to. Nothing in this project injected that before, which is why the only exit
code the server ever had was a process-level one
(``terminal_pty.py`` ``info()``) and the only per-command one was a frontend
canary (``term.js`` ``inject()`` -> ``; echo CANARY$?``) that had to be scrubbed
out of the screen with ``term_echo.js``.

Approach (standard library only -- ``tempfile`` + ``pathlib``, no vendored
script files, no shell that we do not recognise):

* **bash** gets ``--rcfile <our file>``, which replaces ``~/.bashrc`` *for that
  shell only*, so our file sources ``~/.bashrc`` first and the user's prompt,
  aliases and completion survive;
* **zsh** gets ``ZDOTDIR=<our dir>`` with a ``.zshrc`` inside, which likewise
  sources the user's own ``$HOME/.zshrc`` (or ``$LDTERM_ZDOTDIR/.zshrc`` when
  the operator had pointed ZDOTDIR somewhere custom before we rebuilt the
  environment);
* **anything else** (``sh``, ``dash``, ``fish``, ``cmd.exe``) gets ``None``: no
  integration, and the caller spawns the plain shell. Honest absence beats a
  half-broken emulation of a shell we did not read the manual for.

Deliberate non-goals and preserved semantics
--------------------------------------------
* ``HISTFILE=/dev/null`` stays exactly where it is (``terminal_pty.py``
  ``_child_env``) and no script here touches ``HISTFILE``, ``HISTSIZE`` or
  ``set -o history``: the CVE lesson in the PTY module docstring is that an
  idle PTY must never write ``.bash_history`` to disk. Reading is another
  matter -- bash's ``fc -ln -1`` reads the *in-memory* list only, which is the
  one place that holds the whole submitted line (``$BASH_COMMAND`` is per
  simple command, zsh's ``preexec`` gets the whole line for free).
* The scripts emit **one command line per submitted command**, never per
  keystroke. That is the whole reason audit is built on top of this layer
  instead of on ``term.input``: the keystroke stream contains passwords
  (``api/terminal.py`` module docstring, password red line).
* Command text is sanitised in-shell (BEL/ESC/newlines removed, truncated to
  ``terminal_osc.COMMAND_MAX_CHARS``) because an OSC payload has no escaping
  grammar and the server's own cap must not silently disagree with the client's.
* If writing the state directory fails (read-only ``/tmp``, which does happen
  on appliance images), :func:`plan_for` returns ``None`` and the terminal
  still opens -- degraded semantics, no broken shell.

The state directory is created once per process and removed at exit; contents
are static text with ``$HOME``/``$PWD`` expanded at *shell* runtime, so one
directory serves every session on the box.
"""

from __future__ import annotations

import atexit
import logging
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .terminal_osc import COMMAND_MAX_CHARS

__all__ = ["IntegrationPlan", "plan_for", "rcfile_for", "is_supported", "state_dir"]

log = logging.getLogger("edesk.backends.shell_integration")

#: ``ESC ] 133;<seg> BEL`` and friends, as a shell-side helper.
_SEQ = "__ldterm_seq() { printf '\\033]133;%s\\007' \"$1\"; }"

_BASH_RC = f"""# edesk terminal integration -- generated, do not edit.
# Semantics (OSC 133 A/B/C/D + E, OSC 7) come from src/edesk/backends/
# shell_integration.py; the server-side scanner is terminal_osc.py.
if [ -n "${{__LDTERM_INTEGRATED:-}}" ]; then return 0; fi
__LDTERM_INTEGRATED=1
# --rcfile replaces ~/.bashrc, so chain it back in before installing our hooks:
# the user's prompt, aliases, completion and PATH edits must survive.
if [ -f "$HOME/.bashrc" ]; then . "$HOME/.bashrc" >/dev/null 2>&1 || true; fi
{_SEQ}
__ldterm_precmd() {{
  # Runs before every prompt; the D segment carries the previous command's
  # status, which is why it is captured on the very first line here.
  local __ld_rc=$?
  # 基线要在这里取，不能在 rc 里取：交互式 bash 是「先跑 rc，后读 HISTFILE」，
  # rc 那一时刻 history 还是空的，真正的上一-session 尾巴要到第一次画提示符时才
  # 在 fc 里出现。不挡住它，提示符展开里的 DEBUG trap 就会把「别人几条前敲的命令」
  # 当成本会话的命令审计一次（实测确实发生过：E;exit 出现在第一个提示符之前）。
  if [ -z "${{__ldterm_baseline_done:-}}" ]; then
    __ldterm_baseline_done=1
    __ldterm_baseline=$(fc -ln -1 2>/dev/null) || __ldterm_baseline=
  fi
  __ldterm_prompts=$((__ldterm_prompts + 1))
  __ldterm_seq "D;$__ld_rc"
  # OSC 0 真标题：用户的 ~/.bashrc 未必设标题（Ubuntu 设、很多定制的不设），
  # 不设时前端就只能拿 shell 路径兜底（用户 2026-11-14「为什么是 bin/bash」）。
  # 这里只报当前目录；若 PS1 自己带标题转义，它在本钩子之后展开、自然覆盖。
  printf '\\033]0;%s\\007' "$PWD"
  printf '\\033]7;file://%s%s\\007' "${{HOSTNAME:-localhost}}" "$PWD"
  __ldterm_seq "A"
  return $__ld_rc
}}
__ldterm_preexec() {{
  # One *submitted command line* per audit entry, never one per keystroke and
  # never one per simple command. The DEBUG trap re-fires for every element of
  # a pipeline and every loop iteration, so ``$BASH_COMMAND`` is deliberately
  # NOT used as the payload: it is per-simple-command ("ls", then "wc -l"),
  # which is exactly the granularity the password red line refuses. The line
  # readline just accepted -- ``fc -ln -1`` -- is the whole submitted command;
  # identical repeats (pipeline elements, loop bodies) collapse via
  # ``__ldterm_last``, so one submission produces exactly one E segment.
  # History stays in memory only: HISTFILE=/dev/null (terminal_pty._child_env)
  # is untouched and nothing here writes or enables history output.
  # readline 生效时（PTY 会话就是这样，见 terminal_pty.py 的 spawn）fc 给的正是
  # 刚提交的那一行；只有「stdin 是管道、没有 tty」的探测环境里 bash 才改成执行完
  # 再入历史，那会让 E 滞后一行。生产路径不存在这个窗口。
  local __ld_c
  __ld_c=$(fc -ln -1 2>/dev/null) || __ld_c=
  __ld_c=${{__ld_c#"${{__ld_c%%[![:space:]]*}}"}}
  if [ -z "$__ld_c" ]; then return 0; fi
  # 两道启动闸（顺序无关，两条都实测过才会出现）：
  #   1) 一个提示符都还没画出来（__ldterm_prompts 还是 0）就绝不报命令——rc 源文件
  #      读完之后、第一次 PROMPT_COMMAND 之前，bash 还会因为读 HISTFILE 等内部动作
  #      打一次 DEBUG trap，那一次拿到的是「别人几条前敲的」历史尾巴；
  #   2) 第一个提示符之后，fc 仍可能停在历史文件那条旧命令上（提示符里的命令替换
  #      也会触发 trap）。基线就是为它准备的：命中一次就忘掉基线，于是用户真的按
  #      上箭头重复那条命令时照常报 E。
  if [ "${{__ldterm_prompts:-0}}" -eq 0 ]; then return 0; fi
  if [ -n "$__ldterm_baseline" ] && [ "$__ld_c" = "$__ldterm_baseline" ]; then
    __ldterm_baseline=
    return 0
  fi
  case $__ld_c in
    __ldterm_*|*__ldterm_*) return 0;;
  esac
  __ld_c=${{__ld_c//$'\\a'/}}
  __ld_c=${{__ld_c//$'\\033'/}}
  __ld_c=${{__ld_c//$'\\n'/ }}
  __ld_c=${{__ld_c//$'\\r'/ }}
  # Dedup: a pipeline/loop re-triggers with the identical history line; only
  # the first occurrence is what the user typed.
  if [ "$__ld_c" = "$__ldterm_last" ]; then return 0; fi
  __ldterm_last="$__ld_c"
  __ldterm_seq "E;${{__ld_c:0:{COMMAND_MAX_CHARS}}}"
  __ldterm_seq "C"
}}
# Set the prompt plumbing *before* arming the DEBUG trap, otherwise the
# assignments below are themselves traced and show up as phantom commands.
if [ -n "${{PROMPT_COMMAND:-}}" ]; then
  PROMPT_COMMAND="__ldterm_precmd;${{PROMPT_COMMAND}}"
else
  PROMPT_COMMAND="__ldterm_precmd"
fi
# PS0 (bash >= 5.1) marks "prompt drawn, input starts" -> the B segment. On
# older bash PS0 is an unknown variable, so this is a harmless no-op.
PS0=$'\\033]133;B\\007'
__ldterm_last=
__ldterm_prompts=0
__ldterm_baseline=
trap '__ldterm_preexec' DEBUG
"""

_ZSH_RC = f"""# edesk terminal integration -- generated, do not edit.
if [[ -n "$__LDTERM_INTEGRATED" ]]; then return; fi
__LDTERM_INTEGRATED=1
if [[ -f "$HOME/.zshrc" ]]; then source "$HOME/.zshrc" >/dev/null 2>&1 || true; fi
if ! autoload -Uz add-zsh-hook 2>/dev/null; then return; fi
{_SEQ}
__ldterm_precmd() {{
  local __ld_rc=$?
  __ldterm_seq "D;$__ld_rc"
  # 与 bash 那条同口径：zsh 用户的 ~/.zshrc 也未必设标题，这里报当前目录兜底。
  printf '\\033]0;%s\\007' "$PWD"
  printf '\\033]7;file://%s%s\\007' "${{HOST:-localhost}}" "$PWD"
  __ldterm_seq "A"
  return 0
}}
__ldterm_preexec() {{
  # $1 is the line as the user submitted it -- exact, no function unrolling.
  local __ld_c=$1
  __ld_c=${{__ld_c//$'\\a'/}}
  __ld_c=${{__ld_c//$'\\033'/}}
  __ld_c=${{__ld_c//$'\\n'/ }}
  __ld_c=${{__ld_c//$'\\r'/ }}
  __ldterm_seq "E;${{__ld_c:0:{COMMAND_MAX_CHARS}}}"
  __ldterm_seq "C"
}}
add-zsh-hook precmd __ldterm_precmd
add-zsh-hook preexec __ldterm_preexec
"""


@dataclass(frozen=True, slots=True)
class IntegrationPlan:
    """How to spawn one shell so it announces itself.

    ``argv`` replaces the bare ``[shell]`` the backend would have used; ``env``
    is *merged on top of* :func:`edesk.backends.terminal_pty._child_env`, so
    the rebuilt-environment policy (and ``HISTFILE=/dev/null``) stays in one
    place.
    """

    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)


_DIR: Path | None = None


def state_dir() -> Path | None:
    """Directory holding the generated rc files (``None`` if unwritable)."""
    global _DIR
    if _DIR is not None:
        return _DIR
    base: Path | None = None
    try:
        base = Path(tempfile.mkdtemp(prefix="edesk-shell-int-"))
        zdotdir = base / "zsh"
        zdotdir.mkdir()
        for name, body in (("bash.bashrc", _BASH_RC), ("zsh/.zshrc", _ZSH_RC)):
            target = base / name
            target.write_text(body, encoding="utf-8")
            # rc files are read by the shell we spawn, which runs as this very
            # uid; keep them owner-writable and world-readable, nothing more.
            target.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        atexit.register(shutil.rmtree, base, True)
        _DIR = base
        log.debug("shell integration state dir: %s", base)
    except OSError as exc:  # read-only /tmp, full disk, weird umask
        log.warning("shell integration unavailable (cannot stage rc files): %s", exc)
        if base is not None:  # never leave a half-staged directory behind
            shutil.rmtree(base, ignore_errors=True)
        _DIR = None
    return _DIR


def _basename(shell: str) -> str:
    name = os.path.basename((shell or "").replace("\\", "/")).lower()
    return name.removesuffix(".exe")


def is_supported(shell: str) -> bool:
    return _basename(shell) in ("bash", "zsh")


def _disabled() -> bool:
    """操作员那一把闸（``EDESK_TERM_INTEGRATION=0``），plan_for 与 rcfile_for 共用。"""
    return os.environ.get("EDESK_TERM_INTEGRATION", "1") == "0"


def rcfile_for(shell: str) -> str | None:
    """bash 的生成 rc 路径，只要**这一个文件**，不要 env。

    存在的理由是 ConPTY 那条路：:mod:`terminal_conpty` 起子进程时
    ``lpEnvironment=None``（继承面板进程的环境，理由写在那份模块 docstring 的
    「安全与环境」段），zsh 靠 ``ZDOTDIR`` 递不进去，而 bash 的 ``--rcfile``
    是 argv，不需要环境块就能成立。于是 Windows 上 Git Bash 也能报 OSC 7/133，
    Git／Files 抽屉才拿得到「终端现在在哪个目录」。
    返回 ``None``＝不是 bash、闸被关掉、或状态目录写不出来（同 plan_for 的三档，
    判据一处说话，不各写一份）。
    """
    if _disabled() or _basename(shell) != "bash":
        return None
    base = state_dir()
    return str(base / "bash.bashrc") if base is not None else None


def plan_for(shell: str) -> IntegrationPlan | None:
    """Return the spawn plan for ``shell``, or ``None`` for "plain spawn".

    ``None`` means one of: the shell is not bash/zsh, the state directory could
    not be staged, or the operator disabled integration with
    ``EDESK_TERM_INTEGRATION=0`` -- the escape hatch a debugging admin
    needs, and the reason a report can say "integration off" without a config
    change (``config.py`` has no knob for it and ``_child_env`` deliberately
    does not inherit the parent environment, so this flag is read here, once,
    and never handed to the child).
    """
    if _disabled():
        return None
    name = _basename(shell)
    base = state_dir()
    if base is None:
        return None
    if name == "bash":
        # ``--rcfile`` only applies to interactive shells; a PTY shell is
        # interactive by construction. No ``-l``: a login shell would read
        # /etc/profile and ~/.profile, which is a different surprise we are not
        # taking on.
        rc = rcfile_for(shell)
        if rc is None:  # 闸被关掉：zsh 还能集成，bash 这一支如实不注入
            return None
        return IntegrationPlan(argv=[shell, "--rcfile", rc],
                               env={"LDTERM_SHELL_INTEGRATION": "bash"})
    if name == "zsh":
        return IntegrationPlan(argv=[shell],
                               env={
                                   "ZDOTDIR": str(base / "zsh"),
                                   "LDTERM_ZDOTDIR": os.environ.get("ZDOTDIR", ""),
                                   "LDTERM_SHELL_INTEGRATION": "zsh",
                               })
    return None
