"""L1 terminal manager: session registry, scrollback, admin gating, and /ws frame dispatch.

This module lives in ``api/`` (aiohttp allowed) because it needs to publish
to the WebSocket channel and enforce per-login-session isolation. It is a
thin layer over the frozen L0 backends: no HTTP concepts leak into backends.

Security decisions (design §13.3, spec red lines):

- **admin-only**: terminals run commands; viewer role gets "admin only" error.
- **per-login isolation**: a session can only attach to its own terminal.
- **audit aggregation**: we do NOT log every keystroke (password red line + flood).
  Instead, term.close records {input_writes, duration_seconds}. Since B15 there
  is a *second*, coarser level: :data:`~edesk.audit.EVENT_TERM_COMMAND`
  records one entry per **submitted command line**, sourced from OSC 133 (the
  shell's own notion of "a command finished"), never from ``term.input`` -- see
  :meth:`TerminalManager._on_event` for why the keystroke path stays untouched.
- **uid**: spawns as panel process uid (edesk user), not the logged-in PAM
  user's uid. Documented deviation from PiKVM pattern (requires root + setuid).

Frame vocabulary on the downlink (all ``only_sid`` scoped, all carry
``session_id`` so the client can route to the right tab/pane):

================ =========================================================
``term.output``  coalesced raw stream bytes (see :data:`OUTPUT_FLUSH_*`)
``term.opened``  spawn result (+ ``tag`` echo, unchanged)
``term.attached`` full scrollback replay (+ last known title/cwd)
``term.title``   OSC 0/2 window title changed
``term.cwd``     OSC 7 / 133;P;Cwd working directory changed
``term.segment`` OSC 133 A/B/C/D prompt-and-command segmentation; D carries
                 ``exit_code`` -- the reliable per-command exit code
``term.command`` one finished command: {command, exit_code, duration_ms}
``term.sessions`` this login's live sessions (so a reload can attach instead
                 of starting blank shells; ``app`` marks the application shells)
``term.exit``    session finished (unchanged)
``term.error``   refusal (+ ``tag`` echo, unchanged)
================ =========================================================

帧词汇表的**上行**一半（同样全部 admin-only；应用外壳那三条见规格 2026-11-14
§2.1/§2.3，它们的语义住 :meth:`TerminalManager.exec_command` 与
:meth:`TerminalManager.app_write`）：

================ =========================================================
``term.profile`` 「紧跟着的那一次 ``term.open`` 属于某个应用窗口」：带
                 ``argv``（或 ``line``，由 :func:`split_commandline` 拆词）+
                 可选 ``app``/``token``。只活一帧、只被紧邻的 open 吃、5 秒超龄
                 ——见 ``handle_ws_frame`` 的邻接段。
``term.exec``    应用发一条命令：``{session_id, argv|line}``，二选其一。
``term.app_write`` 应用往屏幕上说一句话：``{session_id, text}``，与命令输出
                 同一条流（因此同样进 scrollback、同样过 256 KiB 那闸）。
``term.bye``     页面自己道别（pagehide／关掉最后一个标签）：不带参数之外的信息，
                 服务端把**这一页**的 shell 打进 :data:`ORPHAN_GRACE_SAYONARA_SECONDS`
                 窗。不回帧——发这帧时连接往往正在被拆。
================ =========================================================

租约归属（批次「会话恢复」2026-12-11）：``term.open``/``term.attach``/``term.bye``
可带两枚前端自报的号——``lease``＝哪条标签（sessionStorage，跨刷新稳定）、
``page``＝哪次文档加载（刷新即换）。有了它们，「刷新」与「另开一个标签」才在
服务端分得开：断线时只把**同一 page** 的会话打进宽限窗，同登录下的另一个标签不再
被无辜收割；page 号也决定重连时该留 60 秒（页面道过别）还是 480 秒（没说再见）。
两枚号只做路由，不当凭据（闸仍是 admin + ``owner_sid``），详见
:class:`ManagedSession` 的字段注释。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from aiohttp import web

from ..audit import (
    EVENT_AUTHZ_DENIED,
    EVENT_TERM_CLOSE,
    EVENT_TERM_COMMAND,
    EVENT_TERM_OPEN,
)
from ..backends.base import TerminalBackend, TerminalSession
from ..backends.terminal_exec import clean_argv, split_commandline
from ..backends.terminal_osc import COMMAND_MAX_CHARS
from ..config import TerminalConfig
from ..model import TerminalInfo
from ..session import SessionStatus
from .middleware import state_of

log = logging.getLogger("edesk.api.terminal")

__all__ = ["TerminalManager", "TerminalError"]

#: 单帧 ``term.input`` 的 data 字节上限（B15 后端小账·一）。
#:
#: 为什么存在：前端一次粘贴就把整块文本塞进一个 JSON 帧，后端此前原样喂 PTY、
#: 没有任何上限——几十 MB 的粘贴既撑爆行缓冲，也把终端会话变成随手可打的 DoS 面。
#: 更麻烦的是「截断着喂」：用户以为粘全了，实际命令少了一截，跑出来的结果南辕
#: 北辙。所以这条闸只做一件事——整帧拒收 + 把实际字节数和上限说清楚。
#:
#: 为什么是 256 KiB（口径来源，不是拍脑袋）：
#: - 人手粘贴的天花板远在这之下：几千行代码按每行 ~80 字节算也就两三百 KB，
#:   再大的单一帧已经不是「粘贴」而是脚本在灌；
#: - 全仓现成的字节级额度只有一枚可参照：编辑器读文件上限
#:   ``_MAX_READ_BYTES = 1 MiB``（backends/files_fs.py:51，口径＝一整个文本文件）。
#:   终端单帧是「一次键入/一次粘贴」而不是「一整个文件」，取其 1/4 立闸：两个数
#:   之间是有意的阶梯，不是又造一套孤立数字；
#: - 按要求先查过 :mod:`edesk.config` 的 ``TerminalConfig``：只有
#:   ``scrollback_limit``（行数）、``max_sessions``、``default_cols/rows``、``shell``，
#:   **没有**任何字节级输入额度可复用，所以常量落在本文件，风格对齐
#:   backends/terminal_exec.py 的 ``_CMD_TIMEOUT_SECONDS``。
#:
#: 计量口径：按 **UTF-8 字节**，不按字符数——否则同样的内容 CJK 比 ASCII 少算
#: 三倍，闸等于形同虚设。
MAX_INPUT_FRAME_BYTES = 256 * 1024

#: 输出合批（表二 #22）：两个上限，任一先到就 flush。
#:
#: 为什么要合批：读线程每吐一个 chunk 就 ``create_task(publisher(...))``，一个
#: ``ls -l /usr`` 能演成几十帧、几十个 task，几十个 task，还把背压全丢给发送队列。
#: 前端自己有 rAF 合帧（term.js:740-746），后端这一侧原来没有任何节流。
#:
#: 两个数怎么来的：
#: - ``OUTPUT_FLUSH_INTERVAL_SECONDS = 20 ms``：人眼可感的流畅阈值在 50 ms 一量级，
#:   20 ms 已经在「一帧里塞满一次读取」和「打字回显仍然跟手」之间取了偏保守的那头；
#:   前端 PTY 单次 read 是 64 KiB（``terminal_pty._READ_CHUNK``），所以 20 ms 内
#:   能积到的字节数天然被那个块大小框住。
#: - ``OUTPUT_FLUSH_MAX_BYTES = 64 KiB``：与 ``_READ_CHUNK`` 同量级，等于「一个满块
#:   立刻就走」，长输出（cat 大文件）不会因为等定时器而积压内存，也不会有单帧超过
#:   读块尺寸的新增延迟。
#:
#: **契约**：合批只做「合并」，绝不做「拆分」。``backends/base.py``
#: ``set_output_callback`` 那句 “Never split by line” 的反面读法同样成立——一行
#: 不许被拆成两帧发出去。这里把连续若干个 chunk 原样拼成一帧，行边界不可能被
#: 我们造出来，所以契约不破；断线重放走 ``term.attached`` 的全量 scrollback，
#: 与本文件无关（scrollback 里存的是未经合并的原始 chunk 序列）。
#: **2026-12-11 输入延迟取证后的改法**（只动「等多久」，不动「合不合」）：旧口径下
#: 读线程吐出的每个 chunk 都要等这只定时器到点才发，交互式打字因此恒定背着 20 ms
#: ——实测逐键 key→回显 p50 21.6 ms，其中 20 ms 就是这只定时器，传输与 PTY 只占
#: 约 1.5 ms。现在改成「距上一帧已经满一个合批窗口就立刻发，没满就只等剩下的那
#: 截」：孤立的一次按键回显不再等，持续输出时两帧间隔仍是 20 ms，合批原本要防的
#: 事情（一个 ``ls -l /usr`` 不演成几十帧几十个 task）一条没丢；紧急路
#: （≥ ``OUTPUT_FLUSH_MAX_BYTES``）照旧立刻走。
OUTPUT_FLUSH_INTERVAL_SECONDS = 0.02
OUTPUT_FLUSH_MAX_BYTES = 64 * 1024

#: 事件帧（term.title/term.cwd/term.segment/term.command）的合批窗口。
#: 标题/目录只在变化时发（见 ``_on_event`` 的去重），133 段则是「一次提示符一组」
#: 的固定开销：不合并的话，光 A/B/C/D 就能把一屏交互演成四帧。100 ms 足够把一组
#: 分段并成一帧，又不会让「命令还在跑」的指示明显滞后。
EVENT_FLUSH_INTERVAL_SECONDS = 0.1

#: 会话跨连接存活窗口（表二 #16）。见 :meth:`TerminalManager.open` 的说明。
ORPHAN_GRACE_SECONDS = 120.0

# -- 租约（批次「会话恢复」2026-12-11）------------------------------------------
#: 三条到期线，各对一个真实场景，不要合并成一枚数字：
#:
#: - :data:`ORPHAN_GRACE_SAYONARA_SECONDS`＝**页面自己道过别**（刷新、点标签上的
#:   关闭、pagehide 发出 ``term.bye``）。刷新回手最多几秒，人为关标签则根本不会回来；
#:   60 秒给前者留足余量，又让后者在用户眼里就是「一分钟后没了」，不会攒一屋子壳。
#: - :data:`ORPHAN_GRACE_NETWORK_SECONDS`＝**没说再见就断了**（断网、Wi-Fi 掉线、
#:   标签被浏览器节流冻结）。这类用户预期是「回来还在」，取 8 分钟：够跨过宿舍路由
#:   重启与一次锁屏，又不至于让一屋子 PTY 陪一个再也没打开的页面。
#:   验收清单里「断网 8 分钟内重连 PID 不变」「后台 5 分钟不杀」压的就是这一档。
#: - 到期动作与 :data:`ORPHAN_GRACE_SECONDS` 一样走 :meth:`TerminalManager._finish`，
#:   所以杀进程那条路只有一处真相（POSIX 走会话组、Windows 走作业，见
#:   :mod:`edesk.backends.terminal_pty` / :mod:`.terminal_conpty`）。
ORPHAN_GRACE_SAYONARA_SECONDS = 60.0
ORPHAN_GRACE_NETWORK_SECONDS = 480.0
#: 一个登录名下同时允许几条孤儿。4 号进来就按 :attr:`ManagedSession.last_active`
#: 顶掉最老的（用户验收：「第 4 个 orphan 顶掉最旧的」）。为什么不看 opened_at：
#: 一条刚敲过命令的会话比一条三分钟前就没人看的更该留下。
ORPHAN_MAX = 3
#: 保留期间 scrollback 的另设上限。为什么必须另设：孤儿没有读者，后端替它攒历史
#: 纯属白占内存，而「8 分钟后回来还要看得见」这句承诺需要的只是**一屏多一点**，
#: 不是完整的 ``scrollback_limit``（默认 6000 行）。取 400 ≈ 常见窗口的十余屏。
ORPHAN_SCROLLBACK_LINES = 400
#: 前端自报的 lease/page 号由 :func:`_clean_token` 归一（与 app_token 同口径：
#: 可打印、限长 64、只做路由，不当凭据）。


# -- 应用外壳（规格 2026-11-14 §2.1 的功能性形态）------------------------------
#: ``term.profile`` 从挂起到被 ``term.open`` 吃掉的最长年龄。
#:
#: 为什么要这么短：这枚档案的语义是「**紧接着的那一次** open 属于应用外壳」，而
#: 前端的做法是先发 profile 再同步构造 :func:`term.js`（构造尾部就会发 open，
#: term.js:1366），两者之间正常只隔几毫秒。留长就等于让一条迟到的 shell 标签
#: ``term.open`` 被上一个应用窗口的档案劫走——那是把别人的会话做成带提示符的裸
#: shell，正好是契约 2.3 反面。超龄就当作没这回事：open 老老实实开 shell。
APP_PROFILE_TTL_SECONDS = 5.0
#: 前端自报的归属号长度：与 ``tag`` 同一口径（只做路由，不当凭据）。
APP_TOKEN_MAX_CHARS = 64
#: 应用名只用于审计与标题，限长防「应用名里塞一整篇日志」。
APP_LABEL_MAX_CHARS = 64
#: 审计里最多留前 N 个参数（argv 整条已经在 OSC 133;E 那一路进
#: EVENT_TERM_COMMAND，这里只是 open 事件的形状记录，不需要全量）。
APP_ARGV_ECHO_MAX = 32


class TerminalError(Exception):
    """Raised when a terminal operation fails."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class ManagedSession:
    """A terminal session owned by a login session."""

    session: TerminalSession
    owner_sid: str
    principal: str
    scrollback: list[str] = field(default_factory=list)
    input_writes: int = 0
    opened_at: float = field(default_factory=time.time)
    exited: bool = False
    # -- 输出合批状态（表二 #22）------------------------------------------------
    # 全部只在事件循环线程里读写：读线程的 callback 只做一次
    # call_soon_threadsafe，剩下的都在 _ingest/_flush 里，所以不需要锁。
    pending: list[str] = field(default_factory=list)
    pending_bytes: int = 0
    flush_handle: Any = None
    flush_inflight: bool = False
    #: 上一帧 ``term.output`` **发完**的钟点（monotonic）。合批的节奏按「距上一帧
    #: 发完过了多久」算，不按「这个 chunk 等了多久」算——见 :data:
    #: ``OUTPUT_FLUSH_INTERVAL_SECONDS`` 那段 2026-12-11 的改法说明。初值 0 ⇒
    #: 会话的第一帧不等。
    last_flush_at: float = 0.0
    # -- 增量 scrollback 行数（同 #22 的另一半）------------------------------
    scrollback_lines: int = 0
    # -- OSC 事件（表二 #2/#3/#4/#11/#17）--------------------------------------
    pending_events: list[dict[str, Any]] = field(default_factory=list)
    event_handle: Any = None
    event_inflight: bool = False
    last_title: str | None = None
    last_cwd: str | None = None
    last_command: str | None = None
    command_started_at: float | None = None
    # -- 跨连接存活（表二 #16）--------------------------------------------------
    orphaned_at: float | None = None
    # -- 租约归属（批次「会话恢复」2026-12-11）----------------------------------
    #: 哪一条**标签**开的这条会话（前端 sessionStorage 里的号，跨刷新稳定）。
    #: 为什么要它：``owner_sid`` 是登录号，同一个浏览器里几个标签共用一枚（都读同
    #: 一个 ``ed_sid`` cookie），而 open 的老口径按 sid 收割——第 2 个标签一开终端
    #: 就把第 1 个标签正在用的 shell 打进孤儿窗，到点那扇窗凭空少一半。有了 lease，
    #: 「刷新」与「另开一个标签」才分得开：前者换 page 不换 lease，后者两者都换。
    #: 只做路由，不当凭据（权限闸仍是 admin + owner_sid）。
    lease_id: str | None = None
    #: 哪一次**文档加载**（页面），刷新即换。断开时按 page 精确打孤儿，而不是拿
    #: 「这条连接开过哪些会话」的缓存去猜——多条连接同属一个标签时那缓存会说谎。
    page_id: str | None = None
    #: 这条孤儿自己的到期线（None ⇒ 用 :attr:`TerminalManager.orphan_grace_seconds`）。
    #: 每会话而不是全局一枚：60 秒与 480 秒要在同一次 sweep 里并存。
    grace_seconds: float | None = None
    #: 最后一次有人碰它（输入/resize/attach）的钟点，orphan 上限的 LRU 判据。
    last_active: float = field(default_factory=time.time)
    # -- 应用外壳（规格 2026-11-14 §2.1 的功能性形态）---------------------------

    #: True ⇒ 这条会话是**某个应用的外壳**，不是 shell：
    #: 后端跑的是 ``spawn_app``，屏幕上没有提示符，键盘上没有 readline。
    app_mode: bool = False
    #: 发起那一侧的前端实例自报的号（``term.profile`` 带来的 token），
    #: 后端原样回带在 ``term.opened.app_token`` 上。为什么需要它：``tag`` 是
    #: :func:`term.js` 的私有随机数、我们看不到，多个外壳 + 多个 shell 标签又共用
    #: 一条下行口，没有这枚号前端就分不出「刚开的那条会话是我的应用会话，还是
    #: 别人家的 shell」。同 ``api/terminal.py`` 对 ``tag`` 的处理一样，只做归一
    #: 与限长，不当凭据用（admin 闸在 handle_ws_frame 那一层）。
    app_token: str | None = None
    # _finish 的可重入锁：它自己会 await（关后端 + 排空 call_soon 队列），
    # 这期间 sweep/open 都可能再次打进来，光靠 exited 挡不住。
    finishing: bool = False

    def touch_activity(self) -> None:
        """Refresh the orphan-grace clock ("someone is still using this").

        ``opened_at`` deliberately does *not* move: it is the duration basis
        for the ``term.close`` audit record, and letting input rewrite it would
        silently under-report session lengths for long-lived terminals.
        """
        if self.orphaned_at is not None:
            self.orphaned_at = time.time()
        self.last_active = time.time()


class TerminalManager:
    """Manages terminal sessions with max count, scrollback trimming, and ws routing."""

    def __init__(
        self,
        *,
        backend: TerminalBackend,
        config: TerminalConfig,
        audit: Any,
        publisher: Callable[[dict[str, Any], str | None], Any],
    ) -> None:
        self._backend = backend
        self._config = config
        self._audit = audit
        self._publisher = publisher
        self.sessions: dict[str, ManagedSession] = {}
        #: 实例化字段而不是模块常量读取，测试才能把宽限窗缩到毫秒级；
        #: 默认值与 :data:`ORPHAN_GRACE_SECONDS` 同源，不改行为。
        self.orphan_grace_seconds = ORPHAN_GRACE_SECONDS

    async def open(
        self,
        *,
        owner_sid: str,
        principal: str,
        cols: int | None = None,
        rows: int | None = None,
        sweep_owner: bool = True,
        app: dict[str, Any] | None = None,
        lease_id: str | None = None,
        page_id: str | None = None,
    ) -> tuple[str, TerminalInfo]:
        """Spawn a new terminal session. Admin-only.

        ``app`` 非空 ⇒ 开的是**应用外壳**那条会话（规格 2026-11-14 §2.1）：形状是
        ``{"argv": [...], "token": "..."}``，由 :func:`handle_ws_frame` 从这条连接
        刚吃下的 ``term.profile`` 里取。为什么由 L1 决定而不是由前端直接指定解释器：
        ``backends/base.py:110-116`` 那句 “The shell to run is *not* a parameter” 管
        的是解释器，而这里的参数是**要跑的命令**，且 argv 直跑不进 shell（比整行喂
        ``shell=True`` 窄一档），权限仍然只落在 admin 闸后面。后端没有 ``spawn_app``
        （mock 那条路）时**拒绝**而不是退回 shell 会话：那等于用户点了「用终端打开」
        却拿到一个带提示符的 shell，那是最像真话的假话。

        sweep_owner=False 用于同一条连接上再开一个终端标签：旧口径（每次 open 都
        收割同 owner 的在活会话）是给「一登录一终端窗」写的，多标签下会把刚开好的
        前一个标签的 shell 顶掉。刷新＝新连接，那条路仍走默认 True，僵尸会话照收
        （#139/#140：不收割就白占 max_sessions 配额）。

        「收割」在 B15 从**立即关闭**改成**打入孤儿宽限窗**（表二 #16）：刷新这条
        新连接如果想接着看老屏幕，唯一的办法是会话还活着并且能被 attach 到。宽限
        窗不放宽配额——#139 的那个不变量由 :meth:`_evict_owner_orphans` 兜住：配额
        真撞墙时先当场关掉最老的孤儿，open 照样成功。也就是说：
        「僵尸白占配额」这个老毛病没被改回来，只是多给了刷新一次重挂的机会。

        应用会话**不进宽限窗**（``app_mode`` 那条 continue）：它的主人是窗口而不是
        标签，断线重挂是常态，而它没有 shell 的历史包袱可保。它照样会被
        :meth:`reap_orphans`（登录死了）、:meth:`close_for_sid`（登出/被踢）和
        :meth:`close_all`（进程退出）收走，所以「不留僵尸」这条不因为豁免而松动。
        """
        if "terminal" not in self._backend.capabilities():
            raise TerminalError("terminal not available on this system")
        cfg = self._config
        lease_id = _clean_token(lease_id)
        page_id = _clean_token(page_id)
        if sweep_owner:
            for ms in list(self.sessions.values()):
                if ms.owner_sid != owner_sid or ms.exited \
                        or ms.orphaned_at is not None or ms.app_mode:
                    continue
                # 有 lease ⇒ 只收「同一条标签的上一次页面」留下的会话。不带 lease
                # 的老前端退回 sid 口径，行为与改前逐字一致（含 120 秒默认宽限）。
                if lease_id and ms.lease_id and ms.lease_id != lease_id:
                    continue
                # 打孤儿时顺手把宽限收到「道过别」那一档：能走到这里说明这个 lease
                # 正在开新会话，老会话再无人认领，480 秒纯属白占。
                self._orphan(ms,
                             ORPHAN_GRACE_SAYONARA_SECONDS if lease_id else None,
                             why="reopen")
        if len(self.sessions) >= cfg.max_sessions:
            # 配额优先于宽限：孤儿立刻让位，绝不让 open 因为「上一个连接的会话还没
            # 到点」而被拒（#139 的根因就是这个）。
            await self._evict_owner_orphans(owner_sid)
        if len(self.sessions) >= cfg.max_sessions:
            raise TerminalError("terminal session limit reached")
        cols = min(max(cols or cfg.default_cols, 2), 1000)
        rows = min(max(rows or cfg.default_rows, 2), 1000)
        if app is not None:
            spawn_app = getattr(self._backend, "spawn_app", None)
            if not callable(spawn_app):
                raise TerminalError(
                    "this terminal backend cannot run application commands "
                    "(app mode needs the pty or exec backend)")
            try:
                tsess = await spawn_app(cols, rows, app.get("argv"))
            except ValueError as exc:
                # 形状闸（clean_argv）住在 L0，话要在这里才听得懂：不接住就一路
                # 冒到 handle_ws_frame 的兜底分支，用户只看见 "internal error"。
                raise TerminalError(str(exc)) from exc
        else:
            tsess = await self._backend.spawn(cols, rows)
        ms = ManagedSession(tsess, owner_sid, principal)
        ms.scrollback = []
        ms.scrollback_lines = 0
        ms.app_mode = app is not None
        ms.app_token = _clean_token(app.get("token")) if app else None
        ms.lease_id = lease_id
        ms.page_id = page_id
        tsess.set_output_callback(self._make_callback(ms))
        # OSC 语义钩子（表二 #2/#3/#4）。后端没有这个方法就等于「这个后端不产
        # 事件」（mock 后端就是这样），所以按 hasattr 走，不硬依赖 L0 契约。
        set_events = getattr(tsess, "set_event_callback", None)
        if callable(set_events):
            set_events(self._make_event_callback(ms))
        self.sessions[tsess.session_id] = ms
        self._audit.record(
            EVENT_TERM_OPEN,
            actor=principal, sid=owner_sid, resource=tsess.session_id,
            detail={"cols": cols, "rows": rows,
                    "app_mode": ms.app_mode,
                    "app_token": ms.app_token,
                    "argv": list(app.get("argv") or [])[:APP_ARGV_ECHO_MAX]
                    if ms.app_mode else None},
        )
        info = await tsess.info()
        return tsess.session_id, info

    async def attach(
        self,
        session_id: str,
        owner_sid: str,
        *,
        lease_id: str | None = None,
        page_id: str | None = None,
    ) -> ManagedSession:
        """Reattach to an existing session (scrollback replay).

        attach 就是「认领」（表二 #16）：宽限窗作废，会话重新有人在看。认领同时
        把归属改写到**发起这一次 attach 的页面**上——不这么做的话，刷新后的新文档
        拿不到这条会话，它一断线仍然按老 page 号被打孤儿（孤儿标记只认 page），
        恢复链路等于白接。
        """
        ms = self.sessions.get(session_id)
        if not ms:
            raise TerminalError("no such session")
        if ms.owner_sid != owner_sid:
            # Isolation: another login's terminal
            self._audit.record(
                EVENT_AUTHZ_DENIED, "denied", actor="unknown",
                sid=owner_sid, resource=session_id,
                detail={"reason": "session belongs to another login"},
            )
            raise TerminalError("session belongs to another login")
        ms.orphaned_at = None
        ms.grace_seconds = None
        ms.lease_id = _clean_token(lease_id) or ms.lease_id
        ms.page_id = _clean_token(page_id) or ms.page_id
        ms.touch_activity()
        return ms

    def _orphan(self, ms: ManagedSession, grace: float | None, *, why: str) -> None:
        """把一条会话打进孤儿窗，并按 :data:`ORPHAN_MAX` 挤掉最老的。

        为什么收口成一个方法而不是三处各写 ``ms.orphaned_at = time.time()``：
        加了「每会话宽限」之后，标记动作不再是一行赋值——它同时决定 grace、
        保留期内的 scrollback 上限、以及第 4 条孤儿进来时谁被顶掉。散在三处迟早
        会有一处只改时间不改别的，那种 bug 只在「挂着十几个标签」时出现。
        """
        if ms.exited or ms.finishing:
            return
        ms.orphaned_at = time.time()
        ms.grace_seconds = grace
        log.debug("terminal %s orphaned (%s)", ms.session.session_id, why)
        # 超上限：按最后活跃时间 LRU 顶掉最老的（验收：「第 4 个 orphan 顶掉最旧的」）。
        orphans = [o for o in self.sessions.values()
                   if o.owner_sid == ms.owner_sid and o.orphaned_at is not None]
        if len(orphans) > ORPHAN_MAX:
            orphans.sort(key=lambda o: (o.last_active, o.orphaned_at or 0.0))
            for victim in orphans[:len(orphans) - ORPHAN_MAX]:
                self._cancel_timers(victim)
                asyncio.create_task(self._finish(victim))

    def bye(
        self,
        owner_sid: str,
        page_id: str | None,
        *,
        lease_id: str | None = None,
    ) -> int:
        """页面自己道别（pagehide／关标签）：这一页的 shell 进 60 秒窗。

        与「断线」分开是因为两者的用户预期相反：道过别的页面大概率是被用户关掉的
        （不该留 8 分钟），没道别的断开才是网络在捣乱（该留）。刷新时前端先 bye
        再 reload，几秒后 attach 回来，两档都活得下来。
        """
        page_id = _clean_token(page_id)
        lease_id = _clean_token(lease_id)
        n = 0
        for ms in list(self.sessions.values()):
            if ms.owner_sid != owner_sid or ms.exited or ms.app_mode:
                continue
            if page_id and ms.page_id != page_id:
                continue
            if lease_id and ms.lease_id and ms.lease_id != lease_id:
                continue
            if ms.orphaned_at is not None and ms.grace_seconds is not None \
                    and ms.grace_seconds <= ORPHAN_GRACE_SAYONARA_SECONDS:
                continue          # 已经在更紧的窗里，不再重置计时
            self._orphan(ms, ORPHAN_GRACE_SAYONARA_SECONDS, why="bye")
            n += 1
        return n

    def orphan_for_page(self, owner_sid: str, page_id: str | None) -> int:
        """WS 断开且这一页没道过别 ⇒ 网络档（480 秒）。由 ``api/ws.py`` 同步调用。

        没带 page 号的会话不动：那多半是别的客户端（或老前端）开的，按 sid 全扫
        会把同时开着的另一个标签的终端一起打进窗——正是 lease 这次要修掉的东西。
        """
        page_id = _clean_token(page_id)
        if not page_id:
            return 0
        n = 0
        for ms in list(self.sessions.values()):
            if ms.owner_sid != owner_sid or ms.page_id != page_id \
                    or ms.exited or ms.orphaned_at is not None:
                continue
            self._orphan(ms, ORPHAN_GRACE_NETWORK_SECONDS, why="socket closed")
            n += 1
        return n

    def list_sessions(self, owner_sid: str) -> list[dict[str, Any]]:
        """这个登录名下还活着的终端（表二 #16 的发现问题）。

        刷新后前端只知道标签布局、不知道会话号，没有这份列表 ``term.attach`` 就
        是一条没人能用的死能力。形状故意薄：只给路由与自绘需要的字段，其余走
        ``term.attached``。
        """
        return [
            {"session_id": key, "orphaned": ms.orphaned_at is not None,
             # lease 一并回带：前端刷新后按自己的标签号优先认领上一次的那几条，
             # 剩下的（别的标签或别的设备）不抢。
             "lease": ms.lease_id,
             # 刷新后前端要认回「哪一条是应用外壳的会话」：shell 标签列表与应用
             # 窗口各自认领自己那一份，靠的就是这个标志（app_token 只回给发起连接，
             # 不进这份列表——列表是给 UI 看的，token 是给协议对齐用的）。
             "app": ms.app_mode}
            for key, ms in self.sessions.items() if ms.owner_sid == owner_sid
        ]

    # -- 应用外壳的三个专属口（规格 2.1「命令由应用自己发出」）------------------

    async def exec_command(
        self, session_id: str, owner_sid: str,
        *, argv: Any = None, line: Any = None
    ) -> None:
        """让**应用**跑一条命令；不经 readline、不经 shell 交互。

        两种给法，只允许给一种：
        - ``argv``：逐词列表，形状闸在
          :func:`~edesk.backends.terminal_exec.clean_argv`（两处共用一份，
          不在这一层另立口径）；
        - ``line``：一行文本，**用现成的** :func:`split_commandline` 拆词——这是
          B15 后端小账·三定下的口径（内置命令参数就走这道），不配对引号会抛
          ``ValueError``，这里把它转成能给用户看的拒绝，绝不半吞（「报错不执行」
          与 terminal_exec.py:354 的 ``_argv`` 同一个原则）。

        为什么拆词而不是整行交给 shell：应用模式没有 shell，``shell=True`` 会把
        提示符、readline、历史三件事一起请回来，规格 2.2 列的污染就全回来了。
        代价如实登记：管道与重定向在应用模式不可用（要 shell 语义请用完整终端）。
        """
        ms = self._app_session(session_id, owner_sid)
        run = getattr(ms.session, "exec_command", None)
        if not callable(run):
            raise TerminalError("session backend cannot run application commands")
        if argv is not None and line is not None:
            raise TerminalError("term.exec takes either argv or line, not both")
        if line is not None:
            from ..backends.terminal_exec import split_commandline
            if not isinstance(line, str):
                raise TerminalError("line must be a string")
            _gate_text_bytes(line, "line")
            try:
                parts = split_commandline(line)
            except ValueError as exc:
                raise TerminalError(f"cannot parse command line: {exc}") from exc
        elif argv is not None:
            parts = list(argv) if isinstance(argv, (list, tuple)) else argv
        else:
            raise TerminalError("term.exec needs argv or line")
        ms.touch_activity()
        try:
            await run(parts)
        except ValueError as exc:      # clean_argv 在会话里再闸一次（同一份规则）
            raise TerminalError(str(exc)) from exc

    async def app_write(self, session_id: str, owner_sid: str, text: Any) -> None:
        """应用往屏幕上「说一句话」：与命令输出同一条流，因此同样进 scrollback。

        上限复用 :data:`MAX_INPUT_FRAME_BYTES`（256 KiB）而不是新造一枚：口径
        就是「一帧能装多少文本」，两处不一致迟早会变成排查时的两个真相。整帧拒收
        的纪律也照抄——截断着写等于骗用户「写全了」。
        """
        ms = self._app_session(session_id, owner_sid)
        write = getattr(ms.session, "app_write", None)
        if not callable(write):
            raise TerminalError("session backend cannot take app text")
        if not isinstance(text, str) or not text:
            return
        _gate_text_bytes(text, "text")
        ms.touch_activity()
        await write(text)

    def _app_session(self, session_id: str, owner_sid: str) -> ManagedSession:
        """三条专属口共用的归属检查：存在、属于这个登录、并且是应用会话。

        为什么第三句必要：``term.exec`` 打进一条 shell 会话会绕过 readline 直接
        动那个标签的进程，用户在标签里正打一半的字就被应用的命令顶掉了——两个
        形态的分工（2.1）必须由后端来说话，不能只靠前端不给输入框。
        """
        ms = self.sessions.get(session_id)
        if not ms:
            raise TerminalError("no such session")
        if ms.owner_sid != owner_sid:
            raise TerminalError("session belongs to another login")
        if not ms.app_mode:
            raise TerminalError("session is not an application terminal")
        return ms

    async def input(self, session_id: str, owner_sid: str, data: str) -> None:
        """Send keystrokes to a terminal. Admin-only.

        Deliberately **not** an audit point: this is the keystroke stream, and
        a keystroke-level trail would record passwords (module docstring, spec
        red line). Command-level audit lives in :meth:`_on_event`, fed by
        OSC 133 from the shell itself.
        """
        ms = self.sessions.get(session_id)
        if not ms:
            raise TerminalError("no such session")
        if ms.owner_sid != owner_sid:
            raise TerminalError("session belongs to another login")
        if not isinstance(data, str) or not data:
            return
        ms.touch_activity()
        # 帧长闸（B15·一）：超限整帧拒收，一次字节都不喂给 PTY——截断着喂等于
        # 骗用户「粘全了」。报错走 handle_ws_frame 已有的 term.error 通道（        # term.js:977 把它显示成 danger notice），带 tag，发起标签自己认领。
        # surrogatepass：JSON 理论上能带出孤立代理对，直接 encode 会抛 UnicodeEncodeError
        # 变成一句「internal error」，那是把可解释的拒绝演成天书。
        n_bytes = len(data.encode("utf-8", "surrogatepass"))
        if n_bytes > MAX_INPUT_FRAME_BYTES:
            raise TerminalError(
                f"input frame too large: {n_bytes} bytes > limit "
                f"{MAX_INPUT_FRAME_BYTES} bytes per frame "
                f"(nothing was sent; split the paste into smaller chunks)"
            )
        await ms.session.write(data)
        ms.input_writes += 1

    async def resize(
        self, session_id: str, owner_sid: str, cols: int, rows: int
    ) -> None:
        """Resize viewport. Admin-only."""
        ms = self.sessions.get(session_id)
        if not ms:
            raise TerminalError("no such session")
        if ms.owner_sid != owner_sid:
            raise TerminalError("session belongs to another login")
        ms.touch_activity()
        await ms.session.resize(cols, rows)

    async def close_session(self, session_id: str, owner_sid: str) -> None:
        """Close a specific session. Admin-only."""
        ms = self.sessions.get(session_id)
        if not ms:
            return
        if ms.owner_sid != owner_sid:
            raise TerminalError("session belongs to another login")
        await self._finish(ms)

    def close_for_sid(self, owner_sid: str) -> None:
        """Close all terminals owned by a login session (logout/kick)."""
        for sid_key, ms in list(self.sessions.items()):
            if ms.owner_sid == owner_sid:
                self._cancel_timers(ms)
                asyncio.create_task(self._finish(ms))
        self.sessions = {k: v for k, v in self.sessions.items() if v.owner_sid != owner_sid}

    def reap_orphans(self, owner_alive: Callable[[str], bool]) -> None:
        """回收登录会话已失效的终端会话。

        旋转/空闲·心跳过期/吊销会销毁 sid 却不通知终端层：那些 shell 还活着，
        白占 max_sessions 配额，直到每次新 open 都被
        "terminal session limit reached" 拒掉。谓词必须用会话存储自己的
        validate()——过期但还没被清掉的 sid 也算死。

        和 :data:`ORPHAN_GRACE_SECONDS` 的分工要说清楚（表二 #16）：**登录死了**
        没有宽限可言，会话当场关——那是安全边界，不是体验问题；只有「登录还活着、
        只是换了条连接」才走宽限窗。两条路共用 :meth:`_finish`，所以谁也不会漏关。
        """
        dead = [ms for ms in self.sessions.values() if not owner_alive(ms.owner_sid)]
        for ms in dead:
            self._cancel_timers(ms)
            asyncio.create_task(self._finish(ms))
        if dead:
            self.sessions = {k: v for k, v in self.sessions.items()
                             if owner_alive(v.owner_sid)}

    def close_all(self) -> None:
        """Shutdown hook: close everything."""
        for ms in list(self.sessions.values()):
            self._cancel_timers(ms)
            asyncio.create_task(self._finish(ms))
        self.sessions.clear()

    async def sweep(self) -> None:
        """1 Hz ticker: poll exits, push term.exit frames, expire orphan grace.

        孤儿宽限窗的到期检查挂在这里而不是自建定时器：``api/app.py`` 已经按 1 Hz
        跑 :meth:`sweep`，再起一个循环只是多一条要关停的任务和一处时序歧义。
        """
        now = time.time()
        default_grace = self.orphan_grace_seconds
        for ms in list(self.sessions.values()):
            if ms.exited:
                continue
            grace = ms.grace_seconds if ms.grace_seconds is not None else default_grace
            if grace is not None and ms.orphaned_at is not None \
                    and now - ms.orphaned_at >= grace:
                await self._finish(ms)
                continue
            try:
                info = await ms.session.info()
            except Exception:  # noqa: BLE001
                continue
            if not info.alive:
                await self._finish(ms)

    @staticmethod
    def _cancel_timers(ms: ManagedSession) -> None:
        for attr in ("flush_handle", "event_handle"):
            handle = getattr(ms, attr)
            if handle is not None:
                handle.cancel()
                setattr(ms, attr, None)

    # -- 输出合批 + 增量 scrollback 计数（表二 #22）---------------------------

    def _make_callback(self, ms: ManagedSession) -> Callable[[str], Any]:
        loop = asyncio.get_running_loop()

        def cb(chunk: str) -> Any:
            # 读线程那一侧只做一件事：把 chunk 递进事件循环。原来的写法在这里
            # 直接改 scrollback（跨线程动同一个列表），而且每个 chunk 起一个
            # create_task —— 一次 `ls -l /usr` 就是几十帧几十任务。
            try:
                loop.call_soon_threadsafe(self._ingest, ms, chunk)
            except RuntimeError:  # loop closed during shutdown
                pass

        return cb

    def _ingest(self, ms: ManagedSession, chunk: str) -> None:
        """Loop-thread half of the output path: bookkeeping + coalescing."""
        if ms.exited or not chunk:
            return
        ms.scrollback.append(chunk)
        # 增量计数：旧实现每次裁剪都 sum(c.count("\n") for c in scrollback)，那是
        # 每个 chunk 一遍 O(n)、n 上限 = scrollback_limit 行数；现在进来到此加一次、
        # 淘汰时减一次，裁剪摊还回到 O(1)。
        ms.scrollback_lines += chunk.count("\n")
        self._trim_scrollback(ms)
        ms.pending.append(chunk)
        ms.pending_bytes += len(chunk)
        self._schedule_flush(
            ms, urgent=ms.pending_bytes >= OUTPUT_FLUSH_MAX_BYTES)

    def _trim_scrollback(self, ms: ManagedSession) -> None:
        """Keep total lines <= scrollback_limit.

        淘汰判据与旧实现逐字等价（只要还剩一个 chunk 就不再裁，否则从头弹出到
        行数达标），改的只是「总数怎么来」。
        """
        limit = self._config.scrollback_limit
        if ms.orphaned_at is not None:
            # 保留期内的另一档上限（见 ORPHAN_SCROLLBACK_LINES）：没人的会话没必要
            # 替它攒满 6000 行，回来时看得见的只是「一屏多一点」。
            limit = min(limit, ORPHAN_SCROLLBACK_LINES)
        while ms.scrollback_lines > limit and len(ms.scrollback) > 1:
            dropped = ms.scrollback.pop(0)
            ms.scrollback_lines -= dropped.count("\n")

    def _schedule_flush(self, ms: ManagedSession, *, urgent: bool) -> None:
        if ms.flush_inflight:
            return  # 在途那一帧落地后自己接上（见 _flush 尾部）
        if ms.flush_handle is not None:
            if not urgent:
                return
            ms.flush_handle.cancel()
            ms.flush_handle = None
        if urgent:
            asyncio.create_task(self._flush(ms))
            return
        # 交互式快路（2026-12-11）：合批窗口的起算点从「这个 chunk 到了多久」改成
        # 「上一帧发出去过了多久」。已满一个窗口就立刻发——孤立的一次按键回显不该
        # 再干等 20 ms；没满就只等剩下的那截，持续输出时两帧间隔仍是 20 ms，合批
        # 原本要防的事情（一个 ``ls -l /usr`` 演成几十帧几十个 task）一条没丢。
        wait = OUTPUT_FLUSH_INTERVAL_SECONDS - (time.monotonic() - ms.last_flush_at)
        if wait <= 0:
            asyncio.create_task(self._flush(ms))
            return
        ms.flush_handle = asyncio.get_running_loop().call_later(
            wait, self._on_flush_timer, ms)

    def _on_flush_timer(self, ms: ManagedSession) -> None:
        ms.flush_handle = None
        if ms.pending and not ms.exited:
            asyncio.create_task(self._flush(ms))

    async def _flush(self, ms: ManagedSession) -> None:
        """Publish everything buffered as ONE frame, order preserved.

        合批只合并、不拆分：``backends/base.py`` 的发布契约（“Never split by
        line”）在这里的反面读法是一行不许被拆成两帧，而拼接永远安全。一次只允许
        一帧在途，否则两个 publisher 任务完成顺序不保证，屏幕上就会出现乱序的
        大块文本——那比多几帧严重的多。
        """
        if ms.flush_inflight or not ms.pending:
            return
        data = "".join(ms.pending)
        ms.pending.clear()
        ms.pending_bytes = 0
        ms.flush_inflight = True
        try:
            await self._publisher(
                {"type": "term.output",
                 "session_id": ms.session.session_id, "data": data},
                only_sid=ms.owner_sid,
            )
        except Exception:  # noqa: BLE001 -- client may already be gone
            log.debug("term.output publish failed for %s", ms.session.session_id)
        finally:
            ms.flush_inflight = False
            # 节奏锚点是「上一帧**发完**」而不是「上一帧开始」。写在起点上（2026-12-11
            # 第一版）在大输出时会自己拆自己的台：一帧 339 KB 发送耗掉 200 ms，起点算出
            # 的剩余窗口早就是负数，于是接续帧立刻走，合批等于没开——实测 `seq 1 50000`
            # 从 5 帧涨到 9 帧、总时长 73 ms 涨到 221 ms。锚在发完的时刻，孤立按键照样
            # 立刻出帧（帧本身就几十字节、瞬间发完），而慢帧期间涌进来的 chunk 会自动
            # 并成下一帧。
            ms.last_flush_at = time.monotonic()
        if ms.pending and not ms.exited:
            self._schedule_flush(
                ms, urgent=ms.pending_bytes >= OUTPUT_FLUSH_MAX_BYTES)

    # -- OSC 事件 → WS 帧 + 命令级审计（表二 #2/#3/#4/#11/#17）--------------

    def _make_event_callback(self, ms: ManagedSession) -> Callable[[str, dict], Any]:
        loop = asyncio.get_running_loop()

        def on_event(kind: str, data: dict[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(self._on_event, ms, kind, data)
            except RuntimeError:  # loop closed during shutdown
                pass

        return on_event

    def _on_event(self, ms: ManagedSession, kind: str, data: dict[str, Any]) -> None:
        if ms.exited:
            return
        sid = ms.session.session_id
        if kind == "title":
            title = data.get("title")
            if not isinstance(title, str) or title == ms.last_title:
                return   # 去重：提示符每次都重发同一枚标题，不吞就是洪水
            ms.last_title = title
            self._queue_event(ms, {"type": "term.title", "session_id": sid,
                                   "title": title})
        elif kind == "cwd":
            cwd = data.get("cwd")
            if not isinstance(cwd, str) or cwd == ms.last_cwd:
                return
            ms.last_cwd = cwd
            self._queue_event(ms, {"type": "term.cwd", "session_id": sid,
                                   "cwd": cwd, "source": data.get("source")})
        elif kind == "segment":
            segment = data.get("segment")
            exit_code = data.get("exit_code")
            frame: dict[str, Any] = {"type": "term.segment", "session_id": sid,
                                     "segment": segment}
            if segment == "C":
                ms.command_started_at = time.time()
            if segment == "D":
                frame["exit_code"] = exit_code
                self._record_command(ms, exit_code)
                ms.command_started_at = None
                ms.last_command = None
            self._queue_event(ms, frame)
        elif kind == "command":
            # E 段：整条命令行，只存不播。命令行一定出现在随后那条
            # term.command 里——分成两帧等于给前端两个必须自己对齐的真相源。
            command = data.get("command")
            if isinstance(command, str) and command:
                ms.last_command = command

    def _record_command(self, ms: ManagedSession, exit_code: Any) -> None:
        """Fire EVENT_TERM_COMMAND once per finished command (表二 #17).

        只有「整条命令」这一级：文本来自 OSC 133;E，也就是 shell 自己提交的行，
        不是我们从 ``term.input`` 拼出来的按键序列。口令红线的界线就在这儿——
        按键流里有 ``mysql -u root -p`` 后面那串，命令行这一级才谈得上可审计。
        命令为空（注入没跑起来、或宿主根本不是 bash/zsh）时什么都不记：宁可留
        缺口，也不给用户演「已经审计过了」。
        """
        command = ms.last_command
        if not command:
            return
        duration_ms = (
            int((time.time() - ms.command_started_at) * 1000)
            if ms.command_started_at else None
        )
        self._audit.record(
            EVENT_TERM_COMMAND,
            actor=ms.principal, sid=ms.owner_sid,
            resource=ms.session.session_id,
            detail={
                "command": command[:COMMAND_MAX_CHARS],
                "exit_code": exit_code,
                "duration_ms": duration_ms,
            },
        )
        frame: dict[str, Any] = {
            "type": "term.command",
            "session_id": ms.session.session_id,
            "command": command[:COMMAND_MAX_CHARS],
            "exit_code": exit_code,
        }
        if duration_ms is not None:
            frame["duration_ms"] = duration_ms
        self._queue_event(ms, frame)

    def _queue_event(self, ms: ManagedSession, frame: dict[str, Any]) -> None:
        """Append an event frame to the burst queue (one task per burst)."""
        ms.pending_events.append(frame)
        if ms.event_handle is not None:
            return
        ms.event_handle = asyncio.get_running_loop().call_later(
            EVENT_FLUSH_INTERVAL_SECONDS, self._on_event_timer, ms)

    def _on_event_timer(self, ms: ManagedSession) -> None:
        ms.event_handle = None
        if ms.pending_events and not ms.exited:
            asyncio.create_task(self._flush_events(ms))

    async def _flush_events(self, ms: ManagedSession) -> None:
        if ms.event_inflight or not ms.pending_events:
            return
        ms.event_inflight = True
        try:
            while ms.pending_events:
                batch, ms.pending_events = ms.pending_events, []
                for frame in batch:
                    try:
                        await self._publisher(frame, only_sid=ms.owner_sid)
                    except Exception:  # noqa: BLE001
                        log.debug("terminal event frame failed: %s",
                                  frame.get("type"))
        finally:
            ms.event_inflight = False

    async def _evict_owner_orphans(self, owner_sid: str) -> int:
        """配额撞闸时立刻关掉该 owner 的孤儿会话（最老的先走）。

        #139 的不变量：没人认领的 shell 永远不能把 max_sessions 堵住。宽限窗只是
        「给刷新一次重挂的机会」，不是「多占一会儿配额的理由」，所以两者冲突时
        配额赢。
        """
        orphans = [ms for ms in self.sessions.values()
                   if ms.owner_sid == owner_sid and ms.orphaned_at is not None]
        orphans.sort(key=lambda ms: ms.orphaned_at or 0.0)
        freed = 0
        for ms in orphans:
            await self._finish(ms)
            freed += 1
            if len(self.sessions) < self._config.max_sessions:
                break
        return freed

    async def _finish(self, ms: ManagedSession) -> None:
        """Audit close, callbacks off, flush, remove from registry."""
        if ms.exited or ms.finishing:
            return
        ms.finishing = True
        # -- 尾流不丢（#22 合批自带的新风险，必须补）---------------------------
        # 读线程那一侧的 callback 现在只做一次 call_soon_threadsafe，落账发生在
        # _ingest；而 _ingest 见 exited 就 return。旧写法（每 chunk 直接同步改
        # scrollback + create_task）没有这个窗口。关闭时如果队列里还压着最后一个
        # chunk，它就凭空消失了：term.attached 的重放少一截、屏幕上少的正是用户
        # 最后看到的那几行。让出两轮事件循环（第二轮接住第一轮里新排的那批），
        # 再关后端；后端 close() 里还可能推出 OSC 未闭合的尾巴，所以关完再让两轮。
        for _ in range(2):
            await asyncio.sleep(0)
        try:
            await ms.session.close()
        except Exception:  # noqa: BLE001
            pass
        for _ in range(2):
            await asyncio.sleep(0)
        ms.exited = True
        self._cancel_timers(ms)
        ms.session.set_output_callback(None)
        set_events = getattr(ms.session, "set_event_callback", None)
        if callable(set_events):
            set_events(None)
        # 最后一帧输出必须排在 term.exit 前面：合批之后缓冲区里可能还压着一段
        # 内容，先发 exit 会让前端在屏幕上凭空少一段。
        await self._flush(ms)
        await self._flush_events(ms)
        duration = time.time() - ms.opened_at
        exit_code = None
        try:
            exit_code = (await ms.session.info()).extra.get("exit_code")
        except Exception:  # noqa: BLE001
            pass
        self._audit.record(
            EVENT_TERM_CLOSE,
            actor=ms.principal, sid=ms.owner_sid, resource=ms.session.session_id,
            detail={"input_writes": ms.input_writes, "duration_seconds": round(duration, 2)},
        )
        self.sessions.pop(ms.session.session_id, None)
        try:
            await self._publisher(
                {"type": "term.exit", "session_id": ms.session.session_id,
                 "exit_code": exit_code, "duration_seconds": round(duration, 2)},
                ms.owner_sid,
            )
        except Exception:  # noqa: BLE001 -- client may already be gone
            log.debug("term.exit publish failed for %s", ms.session.session_id)


def _gate_text_bytes(text: str, what: str) -> None:
    """文本类上行帧的字节闸：**超限整帧拒收，一个字节都不喂**。

    与 :meth:`TerminalManager.input` 里那一段同一个口径、同一个常量
    (:data:`MAX_INPUT_FRAME_BYTES`)。为什么复用而不是新造一枚数字：口径本来就是
    「一帧能装多少文本」，两处不一致迟早变成排查时的两个真相。「截断着喂」比拒收
    恶劣得多——用户以为写全了，实际少一截，跑出来的东西南辕北辙。

    ``surrogatepass``：JSON 理论上能带出孤立代理对，直接 encode 会抛
    ``UnicodeEncodeError``，那是把可解释的拒绝演成天书（与 :meth:`input` 同处理）。
    """
    n_bytes = len(text.encode("utf-8", "surrogatepass"))
    if n_bytes > MAX_INPUT_FRAME_BYTES:
        raise TerminalError(
            f"{what} too large: {n_bytes} bytes > limit "
            f"{MAX_INPUT_FRAME_BYTES} bytes per frame (nothing was sent)"
        )


def _clean_token(value: Any) -> str | None:
    """归一前端自报的归属号：只留可打印字符、限长，不当凭据用。"""
    if not isinstance(value, str) or not value:
        return None
    kept = "".join(c for c in value if 0x20 <= ord(c) != 0x7F)[:APP_TOKEN_MAX_CHARS]
    return kept or None


def _app_profile(frame: dict[str, Any]) -> dict[str, Any]:
    """校验 ``term.profile`` 并归一，返回 :meth:`TerminalManager.open` 吃的那份档案。

    argv 的形状闸**不在这里重写**，直接调后端的
    :func:`~edesk.backends.terminal_exec.clean_argv`（两处一份规则，与拆词
    口径住在 :func:`split_commandline` 同一思路），再把 :class:`ValueError` 翻成
    一句能看懂的 :class:`TerminalError`。
    """
    raw_argv = frame.get("argv")
    line = frame.get("line")
    if raw_argv is not None and line is not None:
        raise TerminalError("term.profile takes either argv or line, not both")
    if isinstance(raw_argv, (list, tuple)) and not raw_argv:
        # 空 argv ＝「先开一扇应用窗口，命令之后由 run() 逐条发」——合法，
        # 归一成「没有起手命令」而不是报错（桌面壳登记面上命令为空的那几行就是这么发的）。
        raw_argv = None
    label = frame.get("app")
    if isinstance(label, str) and label:
        label = label[:APP_LABEL_MAX_CHARS]
    else:
        label = None
    token = _clean_token(frame.get("token"))
    if line is not None:
        if not isinstance(line, str) or not line.strip():
            raise TerminalError("term.profile line must be a non-empty string")
        _gate_text_bytes(line, "term.profile line")
        try:
            parts = split_commandline(line)      # 与 term.exec 的 line 同一口径
        except ValueError as exc:
            raise TerminalError(f"cannot parse command line: {exc}") from exc
    else:
        parts = raw_argv
    if parts is None:
        # 「没有起手命令」是合法档案（窗先开着，命令之后走 term.exec）。原来这里
        # 直接把 None 交给 clean_argv，它按「argv 必须是非空列表」拒收——于是        # 前端 term.profile 那一帧 `argv: []` 变成 term.error，紧接的 open 又
        # 没有档案可用，用户点「用应用窗口打开」拿到的是一个带提示符的裸 shell，
        # 正是本函数注释里承诺不会发生的那件事（2026-11-15 新增契约测试抓到）。
        argv: list[str] | None = None
    else:
        try:
            argv = clean_argv(parts)
        except ValueError as exc:
            raise TerminalError(str(exc)) from exc
    return {"argv": argv, "label": label, "token": token, "armed_at": time.time()}


def _err_frame(tag: str | None, reason: str) -> dict[str, Any]:
    """term.error 统一构造。

    多标签共用一条下行口，错误帧必须回带 tag，否则发起方分不清是自己哪个标签失败
    （批㊵②）。无 tag 时保持旧形状，老客户端不受影响。
    """
    frame: dict[str, Any] = {"type": "term.error", "error": reason}
    if tag:
        frame["tag"] = tag
    return frame

async def handle_ws_frame(
    app: web.Application, conn: Any, kind: str, frame: dict[str, Any]
) -> None:
    """Handle term.* frames from WebSocket. Admin-only."""
    state = state_of(app)
    # 客户端自报的会话归属标记（可选）：归一后原样回带，让发起方在多个终端实例
    # 各订阅的广播里认出自己的那一个（批册①；批㊵② 起错误帧同样回带）。
    raw_tag = frame.get("tag")
    tag = raw_tag[:64] if isinstance(raw_tag, str) and raw_tag else None
    if not state.terminal:
        await conn.send(_err_frame(tag, "terminal not available"))
        return
    # Admin check
    admin = getattr(conn, "admin", False)
    if not admin:
        await conn.send(_err_frame(tag, "admin only"))
        return
    sid = conn.sid
    principal = str(conn.principal)
    # -- 租约号（批次「会话恢复」2026-12-11）------------------------------------
    # lease＝哪条标签（跨刷新稳定，前端放 sessionStorage），page＝哪次文档加载。
    # 逐帧都收而不记「第一帧说了算」：一条连接可能只发 attach 从不发 open，也可能
    # 先发 bye 后什么都不发。收到 page 就顺手登记在 conn 上，断开时 ws.py 拿它精确
    # 打孤儿（见 :meth:`TerminalManager.orphan_for_page`）。
    lease = _clean_token(frame.get("lease"))
    page = _clean_token(frame.get("page"))
    if page:
        conn.term_page = page
    # -- term.profile 的**邻接**处理（规格 2.3 第 1 条的实现骨架）----------------
    # 档案只许被「紧接着的那一次 term.open」吃掉；这条连接上出现任何别的终端帧
    # 都把它作废。为什么这么严：档案说的是一件私事（「下一个会话属于某个应用
    # 窗口」），而同一时刻用户完全可能在另一个标签里开 shell——邻接是唯一不把
    # 别人的会话做成应用会话的办法。超龄同样作废（APP_PROFILE_TTL_SECONDS）。
    pending_profile = getattr(conn, "term_profile", None)
    if kind != "term.profile":
        conn.term_profile = None          # 登记新的 / 用掉旧的，两种情况都别留着
    if pending_profile is not None and kind != "term.open":
        pending_profile = None            # 邻接：不是紧跟着的那一次 open，档案作废
    elif pending_profile is not None \
            and time.time() - pending_profile["armed_at"] > APP_PROFILE_TTL_SECONDS:
        pending_profile = None            # 超龄：这一次 open 老老实实开 shell
    try:
        if kind == "term.profile":
            # 只登记，不开会话：开会话那一步必须由 term.js 自己走（全仓只有一处
            # 终端仿真，规格第七章），而它的 open 就在构造尾部（term.js:1366）。
            conn.term_profile = _app_profile(frame)
        elif kind == "term.open":
            cols = frame.get("cols")
            rows = frame.get("rows")
            # 僵尸回收：被 rotate/过期/吊销销毁的 sid 不会自己关终端，
            # 配额检查之前先把它们收掉（#139 根因）。
            state.terminal.reap_orphans(
                lambda owner: state.sessions.validate(owner)[1] is SessionStatus.VALID
            )
            # 同 owner 收割降为「每条连接首开一次」：同一连接上再开的是另一个标签，
            # 每次都收就会顶掉前一个标签的 shell；刷新是新连接，首开照收（#140）。
            sweep = not getattr(conn, "term_swept", False)
            conn.term_swept = True
            profile = pending_profile
            session_id, info = await state.terminal.open(
                owner_sid=sid, principal=principal, cols=cols, rows=rows,
                sweep_owner=sweep,
                lease_id=lease, page_id=page,
                app={"argv": profile["argv"], "token": profile["token"]}
                if profile else None,
            )
            opened = {
                "type": "term.opened",
                "session_id": session_id,
                "info": info.to_dict(),
            }
            if tag:
                opened["tag"] = tag
            # 应用外壳的身份回执：``tag`` 是 term.js 的私有随机数（term.js:577），
            # 我们看不见，所以另回一枚前端自己给的 app_token，让发起那侧能确定
            # 「这条会话是我的」——尤其是同一连接上还挂着 shell 标签在广播的时候。
            if profile and profile.get("token") \
                    and (info.extra or {}).get("app_mode"):
                opened["app_token"] = profile["token"]
            await conn.send(opened)
        elif kind == "term.attach":
            session_id = frame.get("session_id")
            if not session_id:
                raise ValueError("session_id required")
            ms = await state.terminal.attach(session_id, sid,
                                             lease_id=lease, page_id=page)
            scrollback = "".join(ms.scrollback)
            await conn.send({
                "type": "term.attached",
                "session_id": session_id,
                "scrollback": scrollback,
                # 重挂时一并把已知的标题/目录带上：这两个值原来只随变化广播，
                # 新连接若不发 term.open 就永远不知道它们（表二 #2/#3 的接线半段）。
                "title": ms.last_title,
                "cwd": ms.last_cwd,
            })
        elif kind == "term.sessions":
            # 表二 #16：刷新后前端只知道标签布局、不知道会话号，attach 是一条
            # 没人能用的死能力。这帧就是那份「发现」入口，形状故意薄。
            await conn.send({
                "type": "term.sessions",
                "sessions": state.terminal.list_sessions(sid),
            })
        elif kind == "term.input":
            session_id = frame.get("session_id")
            data = frame.get("data", "")
            if not session_id:
                raise ValueError("session_id required")
            await state.terminal.input(session_id, sid, data)
        elif kind == "term.exec":
            # 应用外壳的命令通道：逐条 exec，不经 readline（规格 2.1 那一行）。
            # 没有 session_id 就是前端在猜——让它听见实话，而不是悄悄跑一条。
            session_id = frame.get("session_id")
            if not session_id:
                raise ValueError("session_id required")
            await state.terminal.exec_command(
                session_id, sid,
                argv=frame.get("argv"), line=frame.get("line"),
            )
        elif kind == "term.app_write":
            session_id = frame.get("session_id")
            if not session_id:
                raise ValueError("session_id required")
            await state.terminal.app_write(session_id, sid, frame.get("text"))
        elif kind == "term.resize":
            session_id = frame.get("session_id")
            cols = frame.get("cols")
            rows = frame.get("rows")
            if not session_id or cols is None or rows is None:
                raise ValueError("session_id/cols/rows required")
            await state.terminal.resize(session_id, sid, cols, rows)
        elif kind == "term.bye":
            # 页面自己道别（pagehide／关最后一个标签）。不回帧：发这帧的时刻连接
            # 往往正在被拆，等回复只会让浏览器丢掉这一句。
            state.terminal.bye(sid, page or getattr(conn, "term_page", None),
                               lease_id=lease)
        elif kind == "term.close":
            session_id = frame.get("session_id")
            if not session_id:
                raise ValueError("session_id required")
            await state.terminal.close_session(session_id, sid)
        else:
            await conn.send(_err_frame(tag, f"unknown frame type {kind}"))
    except TerminalError as e:
        await conn.send(_err_frame(tag, e.reason))
    except Exception as exc:  # noqa: BLE001
        log.exception("terminal frame error")
        await conn.send(_err_frame(tag, "internal error"))
