"""Feature: Files surface (``/api/v1/fs/*``, design 2026-09-26 §3).

The surface lives in :class:`~edesk.backends.files_fs.FileSurface`; this
module is pure plumbing: query/body parsing, ``to_thread`` hops so a slow
disk never stalls the metrics loop, and the fail-closed audit for the
mutating verbs. Session + CSRF + Origin are already enforced upstream by
``security_middleware`` (every /fs path is outside PUBLIC_PATHS), so no
route here repeats that; and no route is admin-gated -- the project is a
*desktop*, so since 2026-09-30 the surface spans the whole disk like a
native file manager does (the old HOME jail was removed by user ruling).

There is deliberately no general byte-stream route: the Files app never offers
a "retrieve to this machine" affordance (user red line, 2026-09-27), so raw
file bytes stay behind the text reader's sniff. The one exception is
``/fs/media`` (Media spec §0.1/§4, 2026-10-05): audio extensions only, consumed
by ``<audio>`` in this same origin, with no download verb, no
Content-Disposition and no entry in the Files context menu.

FsError carries its own HTTP status; error_middleware translates it, which
is why the handlers below read so plainly -- except /fs/media, which answers
raw bytes and so carries its own headers.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from aiohttp import web

from ...audit import (
    EVENT_FS_COPY,
    EVENT_FS_DELETE,
    EVENT_FS_MKDIR,
    EVENT_FS_MOVE,
    EVENT_FS_RENAME,
    EVENT_FS_WRITE,
)
from ...backends.files_fs import FsError
from ...backends.fs_index import FsIndex, is_under, norm, resolve_state_dir
from ...backends.watch import ChangeWatcher
from ..middleware import audit_denied, fail, json_body, need_str, ok, state_of

__all__ = ["register"]

log = logging.getLogger("edesk.api.routes.fs")

#: ``web.Application`` 上的索引句柄键。放在 app 上而不是 PanelState 上，是因为
#: 索引属于 /fs 这条特性面，不该逼着 app.py 的装配层多知道一件事。
FS_INDEX_KEY = "ed_fs_index"

#: 共享变更事件源（规格 §4.3 第一层）。句柄同样挂 app 上，理由与索引一致。
FS_WATCH_KEY = "ed_change_watcher"
#: 「最近被面板请求过的那些目录」的有界登记表（LRU）。事件源的目录额度是
#: ``watch.MAX_DIRS``（64），Git 面也在花它；这一半登记保证**当前正在看的目录
#: 永远有额度**——满了就摘最久没被请求的那一个，而不是让新来的吃闭门羹。
WATCHED_DIRS_KEY = "ed_watched_dirs"
TRACK_LOCK = threading.Lock()
#: 登记表上限：取事件源额度的一半，剩下一半留给 Git 的 `.git` 一层。
MAX_TRACKED_DIRS = 32


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/fs/list", fs_list)
    app.router.add_get("/api/v1/fs/search", fs_search)
    app.router.add_get("/api/v1/fs/stat", fs_stat)
    app.router.add_get("/api/v1/fs/read", fs_read)
    app.router.add_get("/api/v1/fs/docx", fs_docx)
    app.router.add_get("/api/v1/fs/media", fs_media)
    app.router.add_post("/api/v1/fs/write", fs_write)
    app.router.add_post("/api/v1/fs/mkdir", fs_mkdir)
    app.router.add_post("/api/v1/fs/rename", fs_rename)
    app.router.add_post("/api/v1/fs/delete", fs_delete)
    app.router.add_post("/api/v1/fs/copy", fs_copy)
    app.router.add_post("/api/v1/fs/move", fs_move)
    app.on_startup.append(start_fs_index)
    app.on_shutdown.append(stop_fs_index)
    app.on_startup.append(start_change_watcher)
    app.on_shutdown.append(stop_change_watcher)


async def start_fs_index(app: web.Application) -> None:
    """按配置拉起常驻索引；任何失败都只是降级，绝不拖垮服务启动。

    广播走 :func:`edesk.api.ws.publish`（与本任务书「别动 publish() 签名」相
    合）：索引线程不是事件循环里的协程，所以用 ``run_coroutine_threadsafe`` 把
    帧投递回这条循环。
    """
    state = state_of(app)
    cfg = getattr(state.config, "fsindex", None)
    loop = asyncio.get_running_loop()
    if cfg is None or not cfg.enabled:
        app[FS_INDEX_KEY] = None
        log.info("fs index disabled by config")
        return

    def publish(payload: dict[str, Any]) -> None:
        if not loop.is_running():
            return
        from .. import ws
        try:
            asyncio.run_coroutine_threadsafe(
                ws.publish(app, {"type": "fs.changed", **payload}), loop)
        except RuntimeError:
            pass                        # 循环已关：关停竞态，不值得再喊

    roots: list[str] = []
    for raw in cfg.roots:
        try:
            roots.append(norm(state.files.resolve(raw)))
        except (FsError, OSError, ValueError) as exc:
            log.warning("fs index root %r unusable: %s", raw, exc)
    if not roots:
        # 没配根就不开库（省两枚 sqlite 句柄），查询老实报 index:"off"。
        app[FS_INDEX_KEY] = None
        log.info("fs index off: [fsindex].roots 未配置，搜索走遍历降级")
        return
    index = FsIndex(roots=roots, db_path=resolve_state_dir(cfg.db_file),
                    max_entries=cfg.max_entries, max_depth=cfg.max_depth,
                    max_watches=cfg.max_watches,
                    poll_interval_seconds=cfg.poll_interval_seconds,
                    rescan_interval_seconds=cfg.rescan_interval_seconds,
                    scan_deadline_seconds=cfg.scan_deadline_seconds,
                    query_deadline_ms=cfg.query_deadline_ms,
                    prune_dirs=cfg.prune_dirs, publisher=publish)
    index.start()
    app[FS_INDEX_KEY] = index
    log.info("fs index starting: roots=%s db=%s", roots, index.db_path)


async def stop_fs_index(app: web.Application) -> None:
    index = app.get(FS_INDEX_KEY)
    if index is not None:
        index.stop()
        app[FS_INDEX_KEY] = None


async def start_change_watcher(app: web.Application) -> None:
    """拉起共享变更事件源（规格 §4.3 第一层：事件源 + 防抖，禁轮询）。

    `watch.ChangeWatcher` 早就把三档引擎、防抖、批量、差量都写好了，缺的是这一
    段接线：没有 publisher 它就只能被单测喂。广播复用 ``fs.changed`` 这一**已有**
    帧型（``conn.js:241`` 的默认分支会把 ``fs.*`` 转给前端订阅者），靠载荷里的
    ``kind`` 分「差量帧」与索引侧那种只有 ``fingerprint`` 的老帧；再加一枚
    ``rel``（文件面相对串），省得前端拿绝对路径反推相对路径——那是跨平台的坑
    （Windows 盘符大小写、``~`` 展开都在服务端已经算过一次）。

    任何失败都只是降级：事件源起不来，面板还能靠刷新与分页拿到真相，
    绝不允许因为这一层把服务启动打倒。
    """
    state = state_of(app)
    loop = asyncio.get_running_loop()

    def publish(payload: dict[str, Any]) -> None:
        if not loop.is_running():
            return
        from .. import ws
        try:
            asyncio.run_coroutine_threadsafe(
                ws.publish(app, {"type": "fs.changed", **_with_rel(state, payload)}), loop)
        except RuntimeError:
            pass                        # 循环已关：关停竞态，不值得再喊

    try:
        watcher = ChangeWatcher(publisher=publish)
        watcher.start()
    except Exception as exc:            # noqa: BLE001 -- 起不来就降级，不拖垮启动
        log.warning("change watcher 启动失败，列表只走显式刷新：%s", exc)
        app[FS_WATCH_KEY] = None
        app[WATCHED_DIRS_KEY] = None
        return
    app[FS_WATCH_KEY] = watcher
    app[WATCHED_DIRS_KEY] = OrderedDict()
    log.info("变更事件源已接线：engine=%s debounce_ms=%.0f",
             watcher.engine, watcher.debounce_seconds * 1000)


async def stop_change_watcher(app: web.Application) -> None:
    watcher = app.get(FS_WATCH_KEY)
    if watcher is not None:
        watcher.stop()
    app[FS_WATCH_KEY] = None
    app[WATCHED_DIRS_KEY] = None


def _with_rel(state: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """给带 ``dir`` 的帧补一枚文件面相对路径 ``rel``（补不出就原样回）。"""
    abs_dir = payload.get("dir")
    if not isinstance(abs_dir, str) or not abs_dir:
        return payload
    try:
        return {**payload, "rel": state.files.display_rel(Path(abs_dir))}
    except (OSError, ValueError):        # 路径形状不认识：宁可不补这枚字段
        return payload


def _watch_dir(app: web.Application, abs_dir: str) -> bool:
    """把「用户正在看的这一夹」挂进事件源（LRU 登记，额度永远给当前目录留着）。

    只在执行器线程里被调用（``_call``），因为 ``watch_dir`` 里就有一次一层
    ``scandir``——万条目录那一下是 20-40ms，不该落在事件循环上。
    """
    watcher = app.get(FS_WATCH_KEY)
    registry = app.get(WATCHED_DIRS_KEY)
    if watcher is None or registry is None:
        return False
    with TRACK_LOCK:
        if abs_dir in registry:
            registry.move_to_end(abs_dir)
            return True
        while len(registry) >= MAX_TRACKED_DIRS:
            victim, _ = registry.popitem(last=False)
            watcher.unwatch_dir(victim)
        registry[abs_dir] = None
        if watcher.watch_dir(abs_dir):
            return True
        # 额度真被 Git 面占满（watch_dir 返回 False）：摘掉自己最久没用的一项再试
        # 一次。当前目录必须挂得上，否则 300ms 判据只能靠对账扫描去碰运气。
        while len(registry) > 1:
            victim, _ = registry.popitem(last=False)
            watcher.unwatch_dir(victim)
            if watcher.watch_dir(abs_dir):
                registry[abs_dir] = None
                return True
        return False


def _root_key(state: Any, rel: str) -> str:
    """把一个请求路径折成「白名单比较用的键」：resolve（拒穿越）-> norm -> 小写键。

    Windows 上 ``C:/`` 与 ``c:/`` 是同一路径，比较不统一大小写就会把合法请求
    判成越界（反过来放行了也不可信）。
    """
    resolved = str(state.files.resolve(rel))
    key = norm(resolved)
    return key.lower() if os.name == "nt" else key


def _whitelist_keys(state: Any) -> list[str]:
    """操作者一侧的根白名单（规格 §4.2 第一条硬约束的落地）。

    来源就一张：``[fsindex].roots``。空列表**不**意味着「关掉全盘」，而是退回
    文件面根——「Files 应用看全盘」是批二十用户拍板的既定决策，规格 §8 的
    「不做」表里也明写着「不恢复 /fs 后端 jail」，所以这里加的是**面板形态**
    的白名单这一道，不是把整条文件面重新圈进沙箱。
    """
    cfg = getattr(state.config, "fsindex", None)
    keys: list[str] = []
    for raw in list(getattr(cfg, "roots", []) or []):
        try:
            keys.append(_root_key(state, str(raw)))
        except (FsError, OSError, ValueError) as exc:
            log.warning("白名单根 %r  unusable: %s", raw, exc)
    if not keys:
        keys.append(norm(str(state.files.root)).lower() if os.name == "nt"
                    else norm(str(state.files.root)))
    return keys


def _under_any(target_key: str, keys: list[str]) -> bool:
    """``target_key`` 是否落在 ``keys`` 里某一个根之内（含根自身）。

    用 `fs_index.is_under` 而不是自己切字符串：它对「root == /」的特判和索引侧
    是同一份。Windows 盘符根经 `norm` 是 ``c:``（尾斜杠被吃掉），而 ``is_under``
    比的是 ``root + "/"``，``c:/users`` 正好落进去，不用为盘符开第二条分支。

    **两侧都不再过一遍 `norm`**：进来的串已经是 `_root_key` / `_whitelist_keys`
    的产物，而 `norm` 走的是 `os.path.abspath`——Windows 上 ``c:`` 的真意是
    「C 盘的当前目录」，再过一遍就变成进程工作目录（2026-11-14 真机取证时是
    ``tmp/``），全盘根因此误拒自己底下的一切。norm 只在造键那一端跑。
    """
    return any(is_under(target_key, key) for key in keys)


def _check_panel_root(request: web.Request, rel: str, allow: list[str], *,
                      panel: bool) -> None:
    """面板形态的根必须过白名单，越界**拒绝并记录**（判据表 F13）。

    两层，缺一不可：

    * 操作者层 ``_whitelist_keys``：真正的安全边界，配置里没允许的根就是不行；
    * 调用者层 ``allow``：宿主（终端抽屉）自己声明「我只看这几个根」。这一层
      是 UI 契约而不是边界——浏览器里的东西说什么都不算数，写清楚免得以后有人
      把它当沙箱（与 ``files-picker.js`` 头部那句「前端 allow 是 UI 白名单」同
      一条口径）。

    只有请求显式声明了面板形态（``panel=1``）或带来了 ``allow`` 才走这道门：
    Files 应用与选择器是既有客户端，不能因为它们没改就突然 403（那是回归，
    不是加固）。路径穿越这一条不在这里判——``resolve`` 先一步拒（403），这里
    把那份 403 也**记一笔**，否则「拒绝并记录」会漏掉最该记的那一类。
    """
    if not panel and not allow:
        return
    state = state_of(request)
    try:
        target = _root_key(state, rel)
    except FsError as exc:
        if exc.status in (400, 403):
            audit_denied(request, f"fs panel path refused: {exc} ({rel!r})")
        raise
    keys = _whitelist_keys(state)
    if not _under_any(target, keys):
        audit_denied(request, f"fs panel root outside whitelist: {target}")
        raise FsError(403, "请求的目录不在允许的根白名单内", whitelist=keys)
    if allow:
        caller_keys: list[str] = []
        for raw in allow:
            try:
                caller_keys.append(_root_key(state, raw))
            except FsError as exc:
                if exc.status in (400, 403):
                    audit_denied(request, f"fs panel allow root refused: {exc} ({raw!r})")
                raise
        if not _under_any(target, caller_keys):
            audit_denied(request, f"fs panel root outside caller allow: {target}")
            raise FsError(403, "请求的目录不在调用方声明的白名单内", allow=caller_keys)


def _index(request: web.Request) -> Any:
    """索引句柄；没接上（配置关、路由直挂测试）就返回 None —— 查询自动降级。"""
    return request.app.get(FS_INDEX_KEY)



async def _call(func, *args: Any, **kwargs: Any) -> Any:
    call = functools.partial(func, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(None, call)


def _path_of(request: web.Request) -> str:
    return request.query.get("path", "")


def _body_path(data: dict, key: str = "path") -> str:
    """Body path: the empty string is *legitimate* (it names the disk root);
    the surface then decides 403 for root-targeted verbs. Only types and
    length are this layer's business."""
    path = data.get(key, "")
    if not isinstance(path, str) or len(path) > 1024:
        raise ValueError(f"{key} must be a string within 1024 chars")
    return path


def _peer(request: web.Request) -> str:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return str(peer[0]) if peer else (request.remote or "")


def _audit(request: web.Request, event: str, resource: str, **detail: Any) -> None:
    state_of(request).audit.record(
        event,
        actor=request.get("ed_principal"),
        sid=request.get("ed_sid"),
        ip=_peer(request),
        resource=resource or ".",
        detail=detail,
    )


# -- reads -------------------------------------------------------------------


async def fs_list(request: web.Request) -> web.Response:
    """``GET /fs/list?path=&q=&offset=&limit=&cursor=&allow=&panel=``。

    单个条目读不出（权限/断链/竞态删除）不是这次请求的失败：后端把它折进
    ``degraded`` / ``failed_entries`` / ``failed_reason`` 随 200 一起出，前端
    负责把「这次列表不完整」讲给用户；只有目录本身打不开才走 FsError → 403/404。

    终端 Files 面板（规格 §4）要的四件事全在**这一条**端点上，不开第二条实现：

    * ``q``：当前目录内的**一层**子串过滤（「输入即过滤」的服务端一侧，
      覆盖整个目录而不止一页）；跨目录的递归查找仍是 ``/fs/search`` 的活；
    * ``panel=1``：声明「组件形态」——请求根要过白名单（越界拒绝并记录），
      并把这一夹挂进变更事件源（差量帧由此而来，前端不需要额外的订阅端点）；
    * ``allow``：宿主自己声明的可见根列表（UI 契约，不是安全边界，见
      :func:`_check_panel_root`）；
    * ``offset``/``limit``/``cursor``：万条目录的首屏与续拉（判据 F10）。
    """
    state = state_of(request)
    hidden = request.query.get("hidden", "0") in ("1", "true", "yes")
    panel = request.query.get("panel", "0") in ("1", "true", "yes")
    q = request.query.get("q", "")
    if not isinstance(q, str) or len(q) > 512:
        raise ValueError("q must be a string within 512 chars")
    allow = _allow_query(request)
    offset = _int_query("offset", request.query.get("offset"), lo=0, hi=1_000_000)
    limit = _int_query("limit", request.query.get("limit"), lo=1, hi=5000)
    cursor = request.query.get("cursor")
    if cursor is not None and len(cursor) > 128:
        raise ValueError("cursor 过长")
    rel = _path_of(request)
    # 白名单这道门留在事件循环里跑：它要在拒的那一刻拿到 request 记一笔审计
    # （audit_denied 读 transport/request 上的挂载值，不该在别的线程里碰），
    # 而代价只是对**一个**路径做 resolve，不是对整个目录做扫描。
    _check_panel_root(request, rel, allow, panel=panel)
    payload = await _call(
        state.files.list_dir, rel,
        show_hidden=hidden, offset=offset or 0, limit=limit,
        needle=q.strip() or None, cursor=cursor,
    )
    if panel:
        # 注册动作放在响应之后、同一个执行器里：一次一层 scandir 的代价不该落在
        # 事件循环上，而「用户正在看这里」这件事只有在这个请求里才成立。
        await _call(_watch_dir, request.app, payload["abs"])
    return ok(payload)


def _allow_query(request: web.Request) -> list[str]:
    """``allow`` = 逗号分隔的根列表（调用方白名单）。空/缺省 = 不声明。

    上限 32 条：这一层是给抽屉用的（当前会话目录 + 少数几个常量根），不是给
    「把整盘列表塞进查询串」准备的；越界就当参数错误拒掉，不静默截断。
    """
    raw = request.query.get("allow", "")
    if not isinstance(raw, str) or not raw:
        return []
    items = [part for part in (p.strip() for p in raw.split(",")) if part]
    if len(items) > 32:
        raise ValueError("allow 最多 32 条")
    for item in items:
        if len(item) > 1024:
            raise ValueError("allow 的单条路径过长")
    return items


async def fs_search(request: web.Request) -> web.Response:
    """``GET /fs/search``：查常驻索引，索引不在就现扫（响应形状向后兼容）。

    新增查询参数全部可选、旧客户端不传即维持批十八③的行为：
    ``limit``/``offset``（分页）、``match``=name|path|prefix、``ext``=逗号分隔
    扩展名、``timeout``=服务端时限毫秒（到点带部分结果返回并标 truncated）。
    新增响应字段：``hits``/``total``/``cursor``/``index``/``took_ms``；既有
    ``results``/``query``/``root``/``truncated``/``result_cap``/``depth_cap``
    一字未改。
    """
    state = state_of(request)
    q = request.query.get("q", "")
    if not isinstance(q, str) or len(q) > 512:
        raise ValueError("q must be a string within 512 chars")
    hidden = request.query.get("hidden", "0") in ("1", "true", "yes")
    limit = _int_query("limit", request.query.get("limit"), lo=1, hi=1000)
    offset = _int_query("offset", request.query.get("offset"), lo=0, hi=1_000_000) or 0
    match = request.query.get("match", "name")
    if match not in ("name", "path", "prefix"):
        raise ValueError("match must be name|path|prefix")
    ext_raw = request.query.get("ext", "")
    ext = tuple(p.strip().lstrip(".").lower() for p in ext_raw.split(",") if p.strip())
    deadline = _int_query("timeout", request.query.get("timeout"), lo=1, hi=60_000)
    cfg = getattr(state.config, "fsindex", None)
    payload = await _call(
        state.files.search, q,
        rel_root=_path_of(request), show_hidden=hidden, index=_index(request),
        limit=limit, offset=offset, match=match, ext=ext,
        deadline_ms=float(deadline) if deadline is not None else (
            float(cfg.query_deadline_ms) if cfg is not None else None),
    )
    return ok(payload)


async def fs_stat(request: web.Request) -> web.Response:
    """``GET /fs/stat?path=`` -> ``{fingerprint, entries, mtime}``（+ 诚实附注）。

    路径校验与 list/read 同一道 ``resolve`` 门（404 缺席 / 403 无权限 / 400 不是
    目录）；本项目的「全盘可访问」是批二十的既定决策，这里不重开沙箱。
    """
    state = state_of(request)
    payload = await _call(state.files.stat_dir, _path_of(request),
                          index=_index(request))
    return ok(payload)


def _note_index(request: web.Request, *rels: str, reason: str = "write") -> None:
    """写动词之后立刻把新状态告诉索引（不等 inotify/poll）。

    前端刚建/删/改过的条目，下一次 ``/fs/search`` 必须立刻看得见或看不见——
    这是「不演」的一部分，也是广播 ``fs.changed`` 让别的标签页跟上的入口。
    """
    index = _index(request)
    watcher = request.app.get(FS_WATCH_KEY)
    surface = state_of(request).files
    for rel in rels:
        if not rel and rel != "":
            continue
        try:
            abs_path = str(surface.resolve(rel, lexical_tail=True))
        except (FsError, OSError, ValueError):
            continue
        try:
            if index is not None:
                index.note_change(abs_path, reason=reason)
        except Exception as exc:  # noqa: BLE001 -- 索引坏了不能把写操作变成 500
            log.warning("fs index note failed for %s: %s", rel, exc)
        # 同一个动机再说一遍给事件源：用户在 Files 应用里刚建的文件夹，
        # 不该在 120ms 后又给自己推一帧「变了」，那会变成自激刷新。
        try:
            if watcher is not None:
                watcher.note_written(abs_path)
        except Exception as exc:  # noqa: BLE001 -- 同上，降级不改变请求结果
            log.warning("change watcher note failed for %s: %s", rel, exc)


def _int_query(name: str, raw: str | None, *, lo: int, hi: int) -> int | None:
    """整数型查询参数：缺省 None，非数字/越界 400（不静默夹取值）。"""
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer") from None
    if value < lo or value > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return value



async def fs_read(request: web.Request) -> web.Response:
    state = state_of(request)
    return ok(await _call(state.files.read_text, _path_of(request)))


async def fs_docx(request: web.Request) -> web.Response:
    """Read-only docx distillation (batch 22): structured blocks, never raw
    bytes -- the no-retrieve red line stays intact."""
    state = state_of(request)
    return ok(await _call(state.files.read_docx, _path_of(request)))


# -- media byte stream (Media spec §4) ----------------------------------------

#: 64 KiB: small enough that a scrubbed-away request stops between two chunks
#: on a 320 MB machine, large enough to keep the executor hops cheap.
_MEDIA_CHUNK = 64 * 1024
_RANGE_RE = re.compile(r"(\d*)-(\d*)\Z")


def _byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Range header -> inclusive ``(start, end)``; None = serve it whole.

    Hand-rolled rather than left to ``web.FileResponse`` (which does speak
    ranges) because §4 wants an unsatisfiable range *audited*, and a 416
    raised inside aiohttp never comes back through this module.
    """
    if not header:
        return None
    unit, sep, spec = header.partition("=")
    if not sep or unit.strip().lower() != "bytes" or not spec.strip():
        return None                     # unknown range-unit: RFC says ignore it
    spec = spec.strip()
    if "," in spec:
        raise FsError(416, "range 无法满足（不出 multipart）", size=size)
    m = _RANGE_RE.match(spec)
    if m is None:
        return None                     # malformed: same treatment as no header
    first, last = m.groups()
    if not first and not last:
        return None
    if size == 0:
        raise FsError(416, "range 无法满足（空文件）", size=size)
    if not first:                       # bytes=-N -> the last N bytes
        n = int(last)
        if n == 0:
            raise FsError(416, "range 无法满足（后缀长度 0）", size=size)
        return max(size - n, 0), size - 1
    start = int(first)
    if start >= size:
        raise FsError(416, "range 无法满足（起点越界）", size=size)
    end = size - 1 if not last else int(last)
    if end < start:
        raise FsError(416, "range 无法满足（终点早于起点）", size=size)
    return start, min(end, size - 1)    # over-long end: RFC clamps, not 416


async def fs_media(request: web.Request) -> web.StreamResponse:
    """``GET /fs/media?path=`` -- the audio pipe behind ``<audio>``.

    Ranged because a scrub bar without byte ranges cannot seek; headers are
    set here because ``error_middleware`` only stamps the nosniff/CSP family
    on non-``/api`` paths (§4 头纪律). Reads are not audited, same as
    fs_read/fs_list; only the 415/416 refusals are.
    """
    state = state_of(request)
    try:
        target, size, mime = await _call(state.files.media_file, _path_of(request))
        span = _byte_range(request.headers.get("Range"), size)
    except FsError as exc:
        if exc.status == 415:
            audit_denied(request, f"media refused: {exc}")
        elif exc.status == 416:
            audit_denied(request, f"media range refused: {exc}")
            resp = fail(416, str(exc))
            resp.headers["Content-Range"] = f"bytes */{exc.extra['size']}"
            resp.headers["Accept-Ranges"] = "bytes"
            return resp
        raise
    start, end = span if span is not None else (0, size - 1)
    length = max(end - start + 1, 0)
    headers = {
        "Content-Type": mime,
        "Content-Length": str(length),
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    response = web.StreamResponse(status=206 if span else 200, headers=headers)
    if span:
        response.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    await response.prepare(request)
    try:
        remaining = length
        with target.open("rb") as fh:
            fh.seek(start)
            while remaining > 0:
                chunk = await _call(fh.read, min(remaining, _MEDIA_CHUNK))
                if not chunk:
                    break               # 文件被并发改短：宁可短播，不填假字节
                remaining -= len(chunk)
                await response.write(chunk)
        await response.write_eof()
    except ConnectionError:
        pass                            # <audio> 拖动进度条会掐断在途请求
    return response


# -- writes (each audited on success; failures answer via FsError) ------------


async def fs_write(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    path = _body_path(data)
    text = data.get("text")
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    base = data.get("base_mtime_ns")
    if base is not None and not isinstance(base, (int, str)):
        raise ValueError("base_mtime_ns must be an integer/decimal-string or null")
    payload = await _call(state.files.write_text, path, text, base)
    _audit(request, EVENT_FS_WRITE, path, size=payload["size"], created=base is None)
    await _call(_note_index, request, payload["path"])
    return ok(payload)


async def fs_mkdir(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    parent = _body_path(data)
    name = need_str(data, "name", maxlen=255)
    payload = await _call(state.files.mkdir, parent, name)
    _audit(request, EVENT_FS_MKDIR, payload["path"])
    await _call(_note_index, request, payload["path"])
    return ok(payload)


async def fs_rename(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    path = _body_path(data)
    new_name = need_str(data, "new_name", maxlen=255)
    payload = await _call(state.files.rename, path, new_name)
    _audit(request, EVENT_FS_RENAME, path, to=payload["path"])
    await _call(_note_index, request, path, payload["path"])
    return ok(payload)


async def fs_delete(request: web.Request) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    path = _body_path(data)
    payload = await _call(state.files.delete, path)
    _audit(request, EVENT_FS_DELETE, path)
    await _call(_note_index, request, payload["deleted"], path)
    return ok(payload)


def _optional_name(data: dict) -> str | None:
    """Target name for copy/move: absent/null means "keep the source name"."""
    name = data.get("name")
    if name is None:
        return None
    if not isinstance(name, str) or not name or len(name) > 255:
        raise ValueError("name must be a non-empty string (<= 255)")
    return name


async def _transfer(request: web.Request, event: str) -> web.Response:
    state = state_of(request)
    data = await json_body(request)
    path = _body_path(data)
    dest = _body_path(data, "dest")
    name = _optional_name(data)
    verb = state.files.copy if event == EVENT_FS_COPY else state.files.move
    payload = await _call(verb, path, dest, name)
    _audit(request, event, path, to=payload["path"])
    await _call(_note_index, request, path, payload["path"])
    return ok(payload)


async def fs_copy(request: web.Request) -> web.Response:
    return await _transfer(request, EVENT_FS_COPY)


async def fs_move(request: web.Request) -> web.Response:
    return await _transfer(request, EVENT_FS_MOVE)
