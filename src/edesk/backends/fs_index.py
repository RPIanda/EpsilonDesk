"""常驻文件名索引（Everything 式）：首扫建库 + 事件/轮询增量 + 查询走库。

为什么要有这个模块：``/fs/search`` 原来每次请求都现走一遍 ``os.walk``，
首字延迟随目录规模线性上升，还没有服务端 deadline。这里把「扫树」挪到进程
启动后的后台线程里，结果落 sqlite（落盘，不占常驻内存），之后靠 inotify
（Linux）或定时重扫（Windows / 监听额度用尽）增量维护，查询只在库里做一
次带索引的 LIKE。

设计红线（与任务书对齐）：

* **零第三方依赖**：只用 ``sqlite3`` / ``threading`` / ``ctypes``。Linux 的
  inotify 直接用 libc 的 ``inotify_init1``/``inotify_add_watch``——选它而不是
  「全平台统一轮询指纹」，是因为生产在 WSL/Linux，全盘面轮询要周期性重读
  整棵目录树，首扫省下的 IO 又被加回来了；inotify 是 O(1) 的每目录一个
  watch，代价只在内核侧。Windows 只是开发机，``ReadDirectoryChangesW`` 要
  每目录一个句柄 +  overlapped IO，收益/复杂度不划算，因此走轮询降级；
* **内存可预算**：扫描是流式的（``os.scandir`` 迭代器 + ``executemany`` 批
  量），从建树到查询都不把目录树读成 Python list；条目上限 ``max_entries``
  一到就停扫并如实标 ``partial``；
* **诚实降级**：索引没就绪 / 被关闭 / 搜索根不在覆盖范围内时，调用方（
  :meth:`FileSurface.search`）走原有遍历路径，并在响应里如实带
  ``index:"cold"|"off"``；本模块从不把「没扫到」说成「没有这个文件」；
* **watch 额度**：Linux 的 ``max_user_watches``（常见默认 8192）是硬墙，目录
  数超过 ``max_watches`` 后不再加 watch，改由 ``rescan_interval_seconds``
  的定期对账重扫兜底，并在 ``status()`` 里报 ``partial:true``。
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import select
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

__all__ = [
    "FsIndex",
    "IndexUnavailable",
    "IndexHit",
    "ensure_schema",
    "fingerprint_from_rows",
    "live_dir_fingerprint",
    "resolve_state_dir",
]

log = logging.getLogger("edesk.fs_index")

#: 建库语句：v1 只索引文件名与元数据，不做全文（Everything 也不做）。
_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
  path     TEXT PRIMARY KEY,      -- 归一化的绝对路径（分隔符统一成 "/"）
  name     TEXT NOT NULL,         -- basename 原文
  lname    TEXT NOT NULL,         -- basename.lower()：与遍历路径同一套大小写折叠
  parent   TEXT NOT NULL,         -- 父目录绝对路径
  is_dir   INTEGER NOT NULL,
  size     INTEGER NOT NULL DEFAULT 0,
  mtime    REAL NOT NULL DEFAULT 0,
  mns      INTEGER NOT NULL DEFAULT 0,  -- st_mtime_ns：指纹用它，浮点秒不够准
  depth    INTEGER NOT NULL,      -- 相对索引根的层数（排序键之一）
  hidden   INTEGER NOT NULL DEFAULT 0,
  broken   INTEGER NOT NULL DEFAULT 0,
  ext      TEXT NOT NULL DEFAULT ''    -- 小写扩展名（不含点）：ext 过滤走这列
);
CREATE INDEX IF NOT EXISTS ix_parent ON entries(parent);
CREATE INDEX IF NOT EXISTS ix_depth  ON entries(depth);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_SCHEMA_VERSION = 1

#: ``entries`` 必须有的列，同时也是 ``_row()`` 的产出顺序（两处只能有一份，
#: 否则改了 schema 忘了改这里＝自愈永远发现不了缺列）。
_REQUIRED_COLS = ("path", "name", "parent", "lname", "is_dir", "size", "mtime",
                  "mns", "depth", "hidden", "broken", "ext")

_ROW_BATCH = 500                  # executemany 的批大小：常驻内存与它成正比
_EXT_CACHE_SIZE_KB = 2048         # sqlite 页缓存上限（约 2 MiB/连接）
_MAX_COUNT = 1000                 # total 的下界式统计上限
_FP_ENTRY_CAP = 5000              # 目录指纹最多看前 N 个子项（有界）

#: 默认不进入索引的目录名：不是沙箱，只是别让 .git/node_modules 把库撑爆。
DEFAULT_PRUNE_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".cache", ".venv", "venv", ".tox", ".local/state",
})

# inotify 事件位（<sys/inotify.h>）：只用得上这几个，全部按位或传给自己。
_IN_MODIFY = 0x00000002
_IN_ATTRIB = 0x00000004
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_IN_MOVED_FROM = 0x00000040
_IN_MOVED_TO = 0x00000080
_IN_IGNORED = 0x00000008
_IN_ONLYDIR = 0x00000100
_IN_DONT_FOLLOW = 0x00002000
_IN_Q_OVERFLOW = 0x00004000
_EVENT_HDR = 16                   # struct inotify_event 头部字节数（无 name）


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """表当前的列名集合；表不存在给空集。表名只接内部常量，不接外部串。"""
    return {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)}


def ensure_schema(conn: sqlite3.Connection) -> str:
    """建库，并把「旧版留下的库」自愈成当前表形；返回重建原因（没重建给 ""）。

    坑实录：``CREATE TABLE IF NOT EXISTS`` 对同名的旧表是不作数的——表已经在那儿，
    语句直接跳过，随后按新列名 INSERT 就炸（本机实锤：旧库 entries 缺 ``mns``，
    建库线程一次性 ``state=failed`` 退出，索引从此永久瘫）。所以这里先量表形再建：
    缺列或版本对不上就整表重建。索引是可丢的派生数据，代价只有一次全扫，
    远比「永远查不出东西」轻。
    """
    reason = ""
    cols = table_columns(conn, "entries")
    if cols:
        missing = [c for c in _REQUIRED_COLS if c not in cols]
        if missing:
            reason = "entries 缺列 %s（旧版建库留下的表形）" % ",".join(missing)
        elif table_columns(conn, "meta"):
            row = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            stored = row[0] if row else ""
            if stored != str(_SCHEMA_VERSION):
                reason = f"库内版本 {stored or '未记录'} != 当前 {_SCHEMA_VERSION}"
    if reason:
        conn.executescript("DROP TABLE IF EXISTS entries; DROP TABLE IF EXISTS meta;")
    conn.executescript(_SCHEMA)
    #: 建完就盖章：version 缺席会被下一轮当成「旧库」，反复清库就成了自旋。
    conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('version',?)",
                 (str(_SCHEMA_VERSION),))
    conn.commit()
    return reason


class IndexUnavailable(RuntimeError):
    """索引此刻不可用（未就绪 / 未覆盖该根 / 建库失败）。

    调用方必须降级到遍历路径，绝不允许把它当成「零命中」返回。"""


@dataclass(frozen=True)
class IndexHit:
    """一条命中；``path`` 是归一化绝对路径，由 FileSurface 换算成盘面相对路径。"""

    path: str
    name: str
    parent: str
    is_dir: bool
    size: int
    mtime: float
    depth: int
    broken: bool = False


# ---------------------------------------------------------------------------
# 路径与指纹
# ---------------------------------------------------------------------------


def norm(p: os.PathLike[str] | str) -> str:
    """绝对 + 归一化 + 分隔符统一为 "/"，让 sqlite 前缀匹配跨平台一致。"""
    s = os.path.abspath(os.fspath(p))
    s = s.replace("\\", "/")
    while len(s) > 1 and s.endswith("/"):
        s = s[:-1]
    return s


def join_norm(parent: str, name: str) -> str:
    return parent if parent in ("/", "") else f"{parent}/{name}"


def is_under(child: str, root: str) -> bool:
    """``child`` 是否落在 ``root`` 之内（含 root 自身），按归一化路径比较。"""
    if root in ("/", ""):
        return True
    return child == root or child.startswith(root + "/")


def ext_of(name: str) -> str:
    """小写扩展名（不含点），无扩展名给空串。与 ``_kind_of`` 同一套切法。"""
    dot = name.rfind(".")
    if dot <= 0:
        return ""
    return name[dot + 1:].lower()


def fingerprint_from_rows(name_flags: list[tuple[str, int, int, int]]) -> str:
    """子项列表 -> ``sha1:<40hex>`` 指纹。

    参与摘要的是「看得见的变化」：名字、是不是目录、字节数、mtime 的纳秒位；
    不含 owner/mode——因为前端用它判断「这个夹的内容是否还是我刚才那份」，
    权限位变了不算内容变了。排序后再摘要，与 scandir 的返回顺序无关。
    """
    body = "\n".join(
        f"{name}\x1f{kind}\x1f{size}\x1f{mtime_ns}"
        for name, kind, size, mtime_ns in sorted(name_flags)
    )
    return "sha1:" + hashlib.sha1(body.encode("utf-8", "surrogatepass")).hexdigest()


def live_dir_fingerprint(abs_dir: str, *, cap: int = _FP_ENTRY_CAP) -> dict[str, Any]:
    """不依赖索引，当场 ``os.scandir`` 算目录指纹（冷路径）。

    诚实边界：子项超过 ``cap`` 时只摘要前 ``cap`` 个（排序后），并如实带
    ``truncated``；目录读不动则抛 OSError，由路由层翻译成 403/404。
    """
    rows: list[tuple[str, int, int, int]] = []
    with os.scandir(abs_dir) as it:
        for ent in it:
            try:
                st = ent.stat(follow_symlinks=False)
            except OSError:
                continue
            rows.append((ent.name, 1 if ent.is_dir(follow_symlinks=False) else 0,
                         st.st_size, st.st_mtime_ns))
    rows.sort()
    truncated = len(rows) > cap
    return {
        "fingerprint": fingerprint_from_rows(rows[:cap]),
        "entries": len(rows),
        "mtime": _os_mtime(abs_dir),
        "source": "live",
        "truncated": truncated,
    }


def _os_mtime(abs_dir: str) -> float:
    try:
        return os.stat(abs_dir).st_mtime
    except OSError:
        return 0.0


def resolve_state_dir(db_file: str = "") -> str:
    """索引库文件的落点：显式配置 > ``$EDESK_STATE_DIR`` > 系统状态目录。

    与 ``__main__._paths()`` 同一套优先级（生产 /var/lib/edesk），不可写
    时退到 ``~/.edesk/fsindex``；绝不硬编码 /tmp（重启即失＝白扫）。
    """
    if db_file:
        return db_file
    override = os.environ.get("EDESK_STATE_DIR")
    if override:
        base = os.path.join(os.path.expanduser(override), "lib")
    elif os.name == "nt":
        base = os.path.join(os.path.expanduser("~"), ".edesk")
    else:
        xdg = os.environ.get("XDG_STATE_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "state")
        base = "/var/lib/edesk" if not os.access(os.path.dirname("/var/lib/edesk"),
                                                    os.W_OK) else "/var/lib/edesk"
        if not os.access("/var/lib", os.W_OK):
            base = os.path.join(xdg, "edesk")
    try:
        os.makedirs(base, exist_ok=True)
        probe = os.path.join(base, ".fsindex-write-test")
        with open(probe, "wb"):
            pass
        os.unlink(probe)
    except OSError:
        base = os.path.join(os.path.expanduser("~"), ".edesk", "fsindex")
        os.makedirs(base, exist_ok=True)
    return os.path.join(base, "fs-index.sqlite")


def _like_escape(text: str) -> str:
    """把用户输入变成 LIKE 的中间串：``%_\\`` 都按字面处理（ESCAPE '\\'）。"""
    out = []
    for ch in text:
        if ch in ("%", "_", "\\"):
            out.append("\\")
        out.append(ch)
    return "".join(out)


# ---------------------------------------------------------------------------
# inotify（仅 Linux，纯 ctypes；任何失败都只降级不抛）
# ---------------------------------------------------------------------------


class _Inotify:
    """libc inotify 的最小绑定。``available()`` 为假时上层走轮询。"""

    def __init__(self) -> None:
        self._libc: ctypes.CDLL | None = None
        self.fd = -1
        if sys.platform != "linux":
            return
        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
            fd = int(libc.inotify_init1(0o2000 | 0o4000))  # IN_CLOEXEC|IN_NONBLOCK
            if fd < 0:
                fd = int(libc.inotify_init1(0))
            if fd >= 0:
                self._libc = libc
                self.fd = fd
        except Exception as exc:  # noqa: BLE001 -- 加载失败＝没这能力，不是错误
            log.debug("inotify unavailable: %s", exc)
            self.fd = -1

    def available(self) -> bool:
        return self._libc is not None and self.fd >= 0

    def add_watch(self, path: str, mask: int) -> int:
        if not self.available():
            return -1
        try:
            return int(self._libc.inotify_add_watch(  # type: ignore[union-attr]
                ctypes.c_int(self.fd), path.encode("utf-8", "surrogatepass"),
                ctypes.c_uint32(mask)))
        except Exception:  # noqa: BLE001
            return -1

    def rm_watch(self, wd: int) -> None:
        if self.available():
            try:
                self._libc.inotify_rm_watch(ctypes.c_int(self.fd),  # type: ignore[union-attr]
                                            ctypes.c_int(wd))
            except Exception:  # noqa: BLE001
                pass

    def read(self, timeout: float) -> list[tuple[int, str, int]]:
        """阻塞至多 ``timeout`` 秒，返回 ``(watch_dir_id, name, mask)``。

        ``wd`` 由上层维护的 ``wd -> 目录路径`` 表反查；返回空表＝纯超时。
        """
        if not self.available():
            time.sleep(min(timeout, 0.2))
            return []
        try:
            ready, _, _ = select.select([self.fd], [], [], timeout)
        except (OSError, ValueError):
            return []
        if not ready:
            return []
        try:
            raw = os.read(self.fd, 65536)
        except OSError:
            return []
        events: list[tuple[int, str, int]] = []
        i = 0
        n = len(raw)
        while i + _EVENT_HDR <= n:
            wd, mask, _cookie, length = _unpack_event(raw[i:i + _EVENT_HDR])
            i += _EVENT_HDR
            name_bytes = raw[i:i + length] if length > 0 else b""
            i += max(length, 0)
            name = name_bytes.split(b"\x00", 1)[0].decode(
                "utf-8", "surrogateescape") if name_bytes else ""
            events.append((wd, name, mask))
        return events

    def close(self) -> None:
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1


def _unpack_event(chunk: bytes) -> tuple[int, int, int, int]:
    import struct

    wd, mask, cookie, length = struct.unpack("iIii", chunk[:_EVENT_HDR])
    return wd, mask, cookie, length


# ---------------------------------------------------------------------------
# 索引本体
# ---------------------------------------------------------------------------


class FsIndex:
    """常驻索引：一条后台线程负责首扫与增量，查询走 sqlite 只读连接。

    ``publisher`` 是 ``({dir, fingerprint, reason}) -> None``，由路由层注入
    （内部再 ``run_coroutine_threadsafe`` 交给 ``ws.publish``）；本模块不 import
    aiohttp，保持后端层不知道 HTTP 的纪律。
    """

    def __init__(self, *, roots: Iterable[str], db_path: str,
                 max_entries: int = 60000, max_depth: int = 8,
                 max_watches: int = 8000, poll_interval_seconds: float = 300.0,
                 rescan_interval_seconds: float = 900.0,
                 scan_deadline_seconds: float = 60.0,
                 query_deadline_ms: float = 1500.0,
                 prune_dirs: Iterable[str] = DEFAULT_PRUNE_DIRS,
                 publisher: Callable[[dict[str, Any]], None] | None = None,
                 name: str = "fs-index") -> None:
        self.roots = [norm(r) for r in roots if str(r).strip()]
        self.db_path = db_path
        self.max_entries = int(max_entries)
        self.max_depth = int(max_depth)
        self.max_watches = int(max_watches)
        self.poll_interval = float(poll_interval_seconds)
        self.rescan_interval = float(rescan_interval_seconds)
        self.scan_deadline = float(scan_deadline_seconds)
        self.query_deadline_ms = float(query_deadline_ms)
        self.prune_dirs = frozenset(norm_name for norm_name in prune_dirs)
        self.publisher = publisher
        self._name = name

        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        self._write = sqlite3.connect(self.db_path, check_same_thread=False, timeout=5.0)
        self._write.execute("PRAGMA journal_mode=WAL")
        self._write.execute("PRAGMA synchronous=NORMAL")
        self._write.execute("PRAGMA cache_size=-%d" % _EXT_CACHE_SIZE_KB)
        healed = ensure_schema(self._write)
        if healed:
            log.warning("fs index schema healed: %s (db=%s)", healed, self.db_path)
        self._read = sqlite3.connect(self.db_path, check_same_thread=False, timeout=5.0)
        self._read.execute("PRAGMA query_only=ON")
        self._read.execute("PRAGMA cache_size=-%d" % _EXT_CACHE_SIZE_KB)

        self._read_lock = threading.Lock()
        self._stop = threading.Event()
        self._lock_db = threading.Lock()      # 写事务与「批量重建」互斥
        self._thread: threading.Thread | None = None
        self._watches: dict[int, str] = {}    # wd -> 目录绝对路径
        self._watch_paths: dict[str, int] = {}   # 目录绝对路径 -> wd
        self._inotify = _Inotify()
        self.state = "cold"                   # cold|building|ready|failed|off
        self.error = ""
        self.partial = False
        self.scanned = 0
        self.build_ms = 0.0
        self.built_at = 0.0
        self.engine = "poll"
        self._seen_dirs: list[str] = []
        self._events_seen = 0

    # -- 生命周期 ------------------------------------------------------------

    def start(self) -> None:
        if not self.roots:
            self.state = "off"
            self.error = "未配置索引根（roots 为空），查询走遍历降级"
            log.info("fs index off: no roots configured")
            return
        if self._thread is not None:
            return
        self.state = "building"
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()

    def stop(self, *, join_seconds: float = 2.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=join_seconds)
        if self._inotify is not None:
            for wd in list(self._watches):
                self._inotify.rm_watch(wd)
            self._inotify.close()
        with self._lock_db:
            for conn in (self._read, self._write):
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def _run(self) -> None:
        try:
            self.rebuild(reason="startup")
        except Exception as exc:  # noqa: BLE001 -- 建库失败必须可见，不许静默空结果
            self.state = "failed"
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("fs index build failed: %s", exc)
        if self.state == "failed":
            return
        if self._inotify.available():
            self.engine = "inotify"
            self._arm_watches()
            log.info("fs index live: inotify over %d dirs (cap %d, partial=%s)",
                     len(self._watches), self.max_watches, self.partial)
            self._watch_loop()
        else:
            log.info("fs index live: poll rescan every %.0fs", self.poll_interval)
            self._poll_loop()

    # -- 扫描 ----------------------------------------------------------------

    _COLS = _REQUIRED_COLS     # 与 ensure_schema 的量表同一份，不许两头改

    def _row(self, path: str, name: str, parent: str, *, is_dir: bool, size: int,
             mtime: float, depth: int, broken: bool = False,
             mns: int = 0) -> tuple:
        return (path, name, parent, name.lower(), 1 if is_dir else 0, int(size),
                float(mtime), int(mns or round(float(mtime) * 1e9)), depth,
                1 if name.startswith(".") else 0, 1 if broken else 0, ext_of(name))

    def rebuild(self, *, reason: str = "manual") -> dict[str, Any]:
        """全量（重）扫：流式 upsert，条目/时限/额度三重封顶，绝不一次性入内存。

        收尾会清掉「本轮没再看见」的旧行——但只在扫完整棵树时才清：时限/额度
        截断（``partial``）的那一轮留着旧行更诚实，否则把没扫到的部分当成已删除。
        """
        started = time.monotonic()
        deadline = started + self.scan_deadline
        self.scanned = 0
        self.partial = False
        self.error = "" if reason != "startup" else self.error
        seen: list[str] = []
        batch: list[tuple] = []
        with self._lock_db:
            cur = self._write.cursor()
            cur.execute("BEGIN")
            try:
                cur.execute("DROP TABLE IF EXISTS temp.build_seen")
                cur.execute("CREATE TABLE temp.build_seen(path TEXT PRIMARY KEY)")
                for root in self.roots:
                    stack: list[tuple[str, int]] = [(root, 0)]
                    if os.path.isdir(root):
                        st = os.stat(root, follow_symlinks=False)
                        self._flush(cur, [self._row(
                            root, os.path.basename(root) or root,
                            self._parent_of(root), is_dir=True, size=0,
                            mtime=st.st_mtime, depth=0)], track=True)
                    else:
                        self.partial = True
                        self.error = f"索引根不可用：{root}"
                        log.warning("fs index root unusable: %s", root)
                    while stack:
                        if self._stop.is_set():
                            self.partial = True
                            break
                        if self.scanned >= self.max_entries:
                            self.partial = True
                            break
                        if time.monotonic() >= deadline:
                            self.partial = True
                            self.error = f"扫描超过 {self.scan_deadline:.0f}s 时限，只覆盖部分"
                            log.warning("fs index scan deadline hit: %s", self.error)
                            break
                        dirpath, depth = stack.pop()
                        seen.append(dirpath)
                        try:
                            it = os.scandir(dirpath)
                        except OSError:
                            continue                        # 没权限的目录：跳过，不假装空盘
                        with it:
                            for ent in it:
                                if self.scanned >= self.max_entries:
                                    self.partial = True
                                    break
                                name = ent.name
                                if self._pruned(name, dirpath):
                                    continue
                                full = join_norm(dirpath, name)
                                try:
                                    is_dir = ent.is_dir(follow_symlinks=False)
                                    st = ent.stat(follow_symlinks=False)
                                    size, mtime, mns, broken = (st.st_size,
                                                                   st.st_mtime,
                                                                   st.st_mtime_ns, False)
                                except OSError:
                                    is_dir, size, mtime, mns, broken = (False, 0,
                                                                            0.0, 0, True)
                                batch.append(self._row(full, name, dirpath, is_dir=is_dir,
                                                       size=size, mtime=mtime,
                                                       mns=mns, depth=depth + 1,
                                                       broken=broken))
                                self.scanned += 1
                                if len(batch) >= _ROW_BATCH:
                                    self._flush(cur, batch, track=True)
                                    batch = []
                                if is_dir and depth + 1 <= self.max_depth:
                                    stack.append((full, depth + 1))
                        if self.scanned >= self.max_entries or self._stop.is_set():
                            break
                self._flush(cur, batch, track=True)
                if not self.partial:
                    cur.execute("DELETE FROM entries WHERE path NOT IN"
                                " (SELECT path FROM temp.build_seen)")
                cur.execute("DROP TABLE IF EXISTS temp.build_seen")
                cur.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('built_at',?)",
                            (str(time.time()),))
                cur.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('version',?)",
                            (str(_SCHEMA_VERSION),))
                cur.execute("COMMIT")
            except Exception:
                try:
                    cur.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        self.build_ms = round((time.monotonic() - started) * 1000, 1)
        self.built_at = time.time()
        self.state = "ready"
        self._seen_dirs = seen
        log.info("fs index built: %d entries in %.1f ms (roots=%s partial=%s reason=%s)",
                 self.count(), self.build_ms, self.roots, self.partial, reason)
        return {"entries": self.count(), "took_ms": self.build_ms, "partial": self.partial}

    def _flush(self, cur: sqlite3.Cursor, batch: list[tuple], *,
               track: bool = False) -> None:
        """批量 upsert；``track`` 时把路径记进 temp.build_seen（收尾清理旧行用）。

        内存与 ``_ROW_BATCH`` 成正比，与树的规模无关——这是「不许把整棵树读进
        Python list」这条红线的落点。
        """
        if not batch:
            return
        cols = ",".join(self._COLS)
        marks = ",".join("?" for _ in self._COLS)
        cur.executemany(f"INSERT OR REPLACE INTO entries({cols}) VALUES({marks})", batch)
        if track:
            cur.executemany("INSERT OR IGNORE INTO temp.build_seen(path) VALUES(?)",
                            [(row[0],) for row in batch])

    def _pruned(self, name: str, parent: str) -> bool:
        if name in self.prune_dirs:
            return True
        rel = join_norm(parent, name)
        return any(rel.endswith("/" + p) for p in self.prune_dirs if "/" in p)

    def count(self) -> int:
        with self._read_lock:
            row = self._read.execute("SELECT COUNT(*) FROM entries").fetchone()
        return int(row[0]) if row else 0

    # -- 增量：inotify -------------------------------------------------------

    def _arm_watches(self) -> None:
        mask = (_IN_CREATE | _IN_DELETE | _IN_MOVED_FROM | _IN_MOVED_TO
                | _IN_MODIFY | _IN_ATTRIB | _IN_DELETE_SELF | _IN_MOVE_SELF
                | _IN_ONLYDIR | _IN_DONT_FOLLOW)
        dirs: list[str] = []
        for root in self.roots:
            dirs.append(root)
            dirs.extend(self._sub_dirs(root))
        for d in dirs:
            if len(self._watches) >= self.max_watches:
                self.partial = True
                break
            if d in self._watch_paths:
                continue
            wd = self._inotify.add_watch(d, mask)
            if wd >= 0:
                self._watches[wd] = d
                self._watch_paths[d] = wd

    def _sub_dirs(self, root: str) -> list[str]:
        """索引库里的目录集合（比现场重扫便宜得多）。"""
        with self._read_lock:
            rows = self._read.execute(
                "SELECT path FROM entries WHERE is_dir=1 AND (path=? OR path LIKE ?)",
                (root, root + "/%")).fetchall()
        return [r[0] for r in rows]

    def _watch_loop(self) -> None:
        quiet = min(0.25, max(0.02, self.poll_interval / 1000.0))
        last_reconcile = time.monotonic()
        pending: dict[str, int] = {}          # 变更路径 -> mask 或起来
        last_flush = time.monotonic()
        while not self._stop.is_set():
            for wd, name, mask in self._inotify.read(quiet):
                if mask & _IN_Q_OVERFLOW:
                    self.error = "inotify 队列溢出，改由对账重扫补齐"
                    log.warning("inotify queue overflow")
                    pending.clear()
                    self._reconcile("overflow")
                    last_reconcile = time.monotonic()
                    continue
                if name in (".", ".."):
                    continue
                here = self._watches.get(wd, "")
                if not here:
                    continue
                self._events_seen += 1
                target = join_norm(here, name) if name else here
                pending[target] = pending.get(target, 0) | mask
                if mask & _IN_IGNORED:
                    self._forget_watch(here)
            if pending and (time.monotonic() - last_flush >= quiet * 4):
                self._apply_batch(dict(pending))
                pending.clear()
                last_flush = time.monotonic()
            if self.rescan_interval > 0 and \
                    time.monotonic() - last_reconcile >= self.rescan_interval:
                last_reconcile = time.monotonic()
                self._reconcile("reconcile")

    def _forget_watch(self, path: str) -> None:
        wd = self._watch_paths.pop(path, None)
        if wd is not None:
            self._watches.pop(wd, None)

    def _apply_batch(self, events: dict[str, int]) -> None:
        """把一批事件落成行级增删改；「名字集合变了」的父目录各广播一次 fs.changed。

        只改名/增删/移动才广播——纯内容写入（IN_MODIFY）也顺手刷新 size/mtime，
        但不惊动前端，免得一个正在被 tail 的日志把 WS 刷满。
        """
        rename_mask = _IN_CREATE | _IN_DELETE | _IN_MOVED_FROM | _IN_MOVED_TO \
            | _IN_DELETE_SELF | _IN_MOVE_SELF
        touched: set[str] = set()
        new_dirs: list[str] = []
        with self._lock_db:
            cur = self._write.cursor()
            cur.execute("BEGIN")
            try:
                for path, mask in events.items():
                    parent = self._parent_of(path)
                    if mask & (_IN_DELETE | _IN_MOVED_FROM | _IN_DELETE_SELF | _IN_MOVE_SELF):
                        cur.execute(
                            "DELETE FROM entries WHERE path=? OR path LIKE ?",
                            (path, path + "/%"))
                        if mask & rename_mask:
                            touched.add(parent)
                        self._drop_subtree_watches(path)
                        continue
                    try:
                        is_dir = os.path.isdir(path)
                        st = os.stat(path, follow_symlinks=False)
                        broken = False
                    except OSError:
                        is_dir, st, broken = False, None, True
                    name = os.path.basename(path)
                    if st is None:
                        cur.execute("DELETE FROM entries WHERE path=?", (path,))
                    else:
                        cur.execute(
                            "INSERT OR REPLACE INTO entries(%s) VALUES(%s)"
                            % (",".join(self._COLS), ",".join("?" for _ in self._COLS)),
                            self._row(path, name, self._parent_of(path),
                                      is_dir=is_dir, size=st.st_size,
                                      mtime=st.st_mtime, mns=st.st_mtime_ns,
                                      depth=self._depth_of(path), broken=broken))
                    if mask & rename_mask:
                        touched.add(parent)
                    if is_dir and (mask & (_IN_CREATE | _IN_MOVED_TO)):
                        new_dirs.append(path)
                cur.execute("COMMIT")
            except Exception:
                try:
                    cur.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        for d in new_dirs:
            self._scan_children(d)
            self._add_watch_one(d)
        for d in touched:
            self._notify(d, reason="inotify")

    def _depth_of(self, path: str) -> int:
        best = 0
        for root in self.roots:
            if is_under(path, root):
                rel = path[len(root):].strip("/")
                depth = len([s for s in rel.split("/") if s]) if rel else 0
                best = max(best, depth)
        return best

    @staticmethod
    def _parent_of(path: str) -> str:
        """归一化路径的父目录（分隔符已统一成 "/"，不依赖 os.sep）。"""
        head, _, _tail = path.rpartition("/")
        return head or "/"

    def _drop_subtree_watches(self, path: str) -> None:
        for d in [d for d in self._watch_paths if is_under(d, path) and d != path]:
            wd = self._watch_paths.pop(d)
            self._watches.pop(wd, None)
            self._inotify.rm_watch(wd)

    def _add_watch_one(self, path: str) -> None:
        if path in self._watch_paths:
            return
        if len(self._watches) >= self.max_watches:
            self.partial = True          # 额度用尽：这一支只能靠对账重扫兜底
            return
        mask = (_IN_CREATE | _IN_DELETE | _IN_MOVED_FROM | _IN_MOVED_TO
                | _IN_MODIFY | _IN_ATTRIB | _IN_DELETE_SELF | _IN_MOVE_SELF)
        wd = self._inotify.add_watch(path, mask)
        if wd >= 0:
            self._watches[wd] = path
            self._watch_paths[path] = wd

    def _scan_children(self, dirpath: str) -> None:
        """新目录只补一层子项（更深的等它的 watch 上线）。"""
        rows: list[tuple] = []
        try:
            with os.scandir(dirpath) as it:
                for ent in it:
                    if self._pruned(ent.name, dirpath):
                        continue
                    try:
                        st = ent.stat(follow_symlinks=False)
                        size, mtime, mns = st.st_size, st.st_mtime, st.st_mtime_ns
                        is_dir = ent.is_dir(follow_symlinks=False)
                        broken = False
                    except OSError:
                        size, mtime, mns, is_dir, broken = 0, 0.0, 0, False, True
                    rows.append(self._row(join_norm(dirpath, ent.name), ent.name, dirpath,
                                          is_dir=is_dir, size=size, mtime=mtime,
                                          mns=mns, depth=self._depth_of(dirpath) + 1,
                                          broken=broken))
        except OSError:
            return
        with self._lock_db:
            cur = self._write.cursor()
            cur.execute("BEGIN")
            self._flush(cur, rows)
            cur.execute("COMMIT")

    # -- 增量：轮询 / 对账 ----------------------------------------------------

    def _poll_loop(self) -> None:
        interval = max(2.0, self.poll_interval)
        while not self._stop.wait(interval):
            self._reconcile("poll")

    def _reconcile(self, reason: str) -> None:
        """有界对账：逐根重扫并 upsert（Windows 主路径 / Linux 兜底）。"""
        if self._stop.is_set():
            return
        try:
            self.rebuild(reason=reason)
            if self.engine == "inotify":
                self._arm_watches()
            for root in self.roots:
                self._notify(root, reason=reason)
        except Exception as exc:  # noqa: BLE001
            self.error = f"对账重扫失败：{type(exc).__name__}: {exc}"
            log.warning("%s", self.error)

    def note_change(self, abs_path: str, *, reason: str = "write") -> None:
        """写操作后的即时补记：重插/删除这一条，并广播父目录。

        写端点（write/mkdir/rename/delete/copy/move）走这里，索引不必等下一轮
        inotify/poll 就与新状态一致——前端刚动过的文件，下一次 search 必须看得见。
        """
        if self.state not in ("ready", "building"):
            return
        path = norm(abs_path)
        parent = self._parent_of(path)
        try:
            is_dir = os.path.isdir(path)
            st = os.stat(path, follow_symlinks=False)
            broken = False
        except OSError:
            is_dir, st, broken = False, None, True
        with self._lock_db:
            cur = self._write.cursor()
            cur.execute("BEGIN")
            if st is None:
                cur.execute("DELETE FROM entries WHERE path=? OR path LIKE ?",
                            (path, path + "/%"))
            else:
                name = os.path.basename(path)
                cols = ",".join(self._COLS)
                cur.execute(
                    f"INSERT OR REPLACE INTO entries({cols}) VALUES"
                    f"({','.join('?' for _ in self._COLS)})",
                    self._row(path, name, parent, is_dir=is_dir, size=st.st_size,
                              mtime=st.st_mtime, mns=st.st_mtime_ns,
                              depth=self._depth_of(path), broken=broken))
            cur.execute("COMMIT")
        if is_dir:
            self._add_watch_one(path)
        self._notify(parent, reason=reason)

    def _notify(self, dir_path: str, *, reason: str) -> None:
        if self.publisher is None:
            return
        try:
            fp = self.fingerprint(dir_path)
            payload = {"dir": dir_path, "fingerprint": fp["fingerprint"], "reason": reason}
            self.publisher(payload)
        except Exception as exc:  # noqa: BLE001 -- 推送坏了不能带崩索引线程
            log.debug("fs.changed publish failed for %s: %s", dir_path, exc)

    # -- 查询 ----------------------------------------------------------------

    def covers(self, abs_root: str) -> bool:  # noqa: D -- 见 IndexUnavailable 文案
        return any(is_under(norm(abs_root), r) for r in self.roots)

    def ready(self, abs_root: str) -> bool:
        return self.state == "ready" and self.covers(abs_root)

    def search(self, needle: str, *, root: str, limit: int, offset: int = 0,
               show_hidden: bool = False, match: str = "name",
               ext: tuple[str, ...] | None = None,
               deadline_ms: float | None = None) -> dict[str, Any]:
        """名字子串/前缀查询。未就绪或不在覆盖范围 -> :class:`IndexUnavailable`。"""
        low = needle.lower()
        self._assert_usable(root)
        timeout = float(deadline_ms if deadline_ms is not None else self.query_deadline_ms)
        started = time.monotonic()
        root_abs = norm(root)

        clauses = ["(parent = ? OR parent LIKE ?)"]
        params: list[Any] = [root_abs, root_abs + "/%"]
        esc = _like_escape(low)
        if match == "prefix":
            clauses.append("lname LIKE ? ESCAPE '\\'" )
            params.append(f"{esc}%")
        elif match == "path":
            clauses.append("(lname LIKE ? ESCAPE '\\' OR lower(path) LIKE ? ESCAPE '\\')")
            params.extend([f"%{esc}%", f"%{esc}%"])
        else:
            clauses.append("lname LIKE ? ESCAPE '\\'")
            params.append(f"%{esc}%")
        if not show_hidden:
            clauses.append("hidden=0")
        if ext:
            clean = sorted({e.lstrip(".").lower() for e in ext if e.strip(".")})
            if clean:
                clauses.append(f"ext IN ({','.join('?' for _ in clean)})")
                params.extend(clean)
        where = " AND ".join(clauses)
        cap = max(1, min(int(limit), 1000))

        with self._read_lock:
            total_row = self._read.execute(
                f"SELECT COUNT(*) FROM (SELECT 1 FROM entries WHERE {where} LIMIT ?)",
                (*params, _MAX_COUNT)).fetchone()
            if (time.monotonic() - started) * 1000 > timeout:
                raise IndexUnavailable(
                    f"查询超过 {timeout:.0f}ms 时限（索引未就绪或命中过多）")
            rows = self._read.execute(
                f"SELECT path,name,parent,is_dir,size,mtime,depth,broken FROM entries"
                f" WHERE {where} ORDER BY depth ASC, lname ASC, path ASC LIMIT ? OFFSET ?",
                (*params, cap, max(0, int(offset)))).fetchall()
        took = round((time.monotonic() - started) * 1000, 2)
        total = int(total_row[0]) if total_row else 0
        hits = [IndexHit(path=r[0], name=r[1], parent=r[2], is_dir=bool(r[3]),
                        size=int(r[4]), mtime=float(r[5]), depth=int(r[6]),
                        broken=bool(r[7])) for r in rows]
        return {
            "hits": hits, "total": total,
            "total_capped": total >= _MAX_COUNT,
            "truncated": bool(total > offset + len(hits)) or self.partial,
            "took_ms": took,
        }

    def _assert_usable(self, root: str) -> None:
        if self.state == "off":
            raise IndexUnavailable("索引未启用（未配置根）")
        if self.state == "failed":
            raise IndexUnavailable(f"索引建库失败：{self.error}")
        if self.state != "ready":
            raise IndexUnavailable(f"索引尚在建立中（{self.state}）")
        if not self.covers(root):
            raise IndexUnavailable("搜索根不在索引覆盖范围内")

    def fingerprint(self, dir_path: str) -> dict[str, Any]:
        """目录指纹：优先吃索引里的子项表；库里没有就现算（并如实标 source）。"""
        path = norm(dir_path)
        if self.state == "ready":
            with self._read_lock:
                rows = self._read.execute(
                    "SELECT name,is_dir,size,mns FROM entries WHERE parent=?"
                    " ORDER BY name LIMIT ?", (path, _FP_ENTRY_CAP + 1)).fetchall()
            if rows or self.covers(path):
                capped = len(rows) > _FP_ENTRY_CAP
                pairs = [(r[0], int(r[1]), int(r[2]), int(r[3]))
                         for r in rows[:_FP_ENTRY_CAP]]
                return {
                    "fingerprint": fingerprint_from_rows(pairs),
                    "entries": len(pairs),
                    "mtime": self._mtime_of(path),
                    "source": "index",
                    "truncated": capped or self.partial,
                }
        try:
            return live_dir_fingerprint(path)
        except OSError:
            return {"fingerprint": "sha1:" + hashlib.sha1(path.encode()).hexdigest(),
                    "entries": 0, "mtime": 0.0, "source": "unreachable",
                    "truncated": False}

    def _mtime_of(self, path: str) -> float:
        with self._read_lock:
            row = self._read.execute(
                "SELECT mtime FROM entries WHERE path=?", (path,)).fetchone()
        if row is not None:
            return float(row[0])
        return _os_mtime(path)

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "engine": self.engine,
            "roots": self.roots,
            "entries": self.count() if self.state != "off" else 0,
            "scanned": self.scanned,
            "max_entries": self.max_entries,
            "depth_cap": self.max_depth,
            "build_ms": self.build_ms,
            "built_at": self.built_at,
            "partial": self.partial,
            "watched_dirs": len(self._watches),
            "events_seen": self._events_seen,
            "error": self.error,
            "db_path": self.db_path,
        }
