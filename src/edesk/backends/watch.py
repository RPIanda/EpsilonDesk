"""共享变更事件源（规格 v1.0 §4.3 第一层「事件源」）：当前目录 + Git 关键引用文件。

Git 与 Files 共用这一份，因为规格要的是「同一套四层增量模型」——两条面各自造
一个监听器，就会有第二种「什么时候才刷新」的答案，防抖窗口也对不齐。

**这一层禁止什么（逐字对着判据表）**：定时轮询、聚焦触发全量重取、全树遍历。
本模块的实现口径：

* 只监听**调用方显式注册的那几个目录**（Files 的当前目录、Git 的 `.git` 一层），
  注册动作由路由层在 ``/fs/list`` / ``/git/status`` 命中时发起——也就是「用户正在
  看的那个目录」，不是磁盘；
* 每次比较只读**一层** ``os.scandir`` 的名字集，绝不递归；单目录条目上限
  :data:`MAX_ENTRIES_PER_DIR`，到顶截断并如实标 ``truncated``；
* 事件来了才扫，扫出**增删改三类**再广播；没有任何「每秒把注册表扫一遍」的路径
  （唯一例外见下面的兜底档）；
* 防抖 + 批量合并的数值写在模块常量里，可单测、可核对：
  :data:`DEBOUNCE_SECONDS = 0.12`（同一目录的连续事件并成一批）
  :data:`MAX_BATCH_SECONDS = 0.20`（一批最多攒这么久，防止持续写入把事件饿死）
  :data:`MAX_BATCH_DIRS = 32`（一批最多合并 32 个目录，超了立刻先出前面那批）。
  ⇒ 判据「万级目录增删一个文件 300ms 内列表出现或消失」的时间预算是
  120ms 防抖 + 一次 1 层 scandir（实测 1 万条目 ~20-40ms）+ 广播，
  余量给序列化与 WebSocket，不是靠把窗口调大凑出来的。

**三档引擎，按能力降档、不按平台降档**：

1. ``inotify``（Linux，复用 :class:`edesk.backends.fs_index._Inotify` 的
   ctypes 绑定，零新依赖）：每目录一个 watch，事件驱动；
2. ``winfind``（Windows，``kernel32.FindFirstChangeNotificationW`` +
   ``WaitForMultipleObjects``）：内核级目录通知，``bWatchSubtree=False`` ⇒
   同样只看一层。句柄数有内核上限（文档值 64），所以
   :data:`MAX_DIRS` 就是 64，超出注册的目录自动落进第 3 档；
3. ``scan``（兜底档，也是唯一允许「定时」的一档）：
   :data:`FALLBACK_SCAN_SECONDS = 1.0` 一次，**只扫注册目录的一层名字集**，
   每轮再受 :data:`SCAN_DEADLINE_SECONDS = 0.3` 的墙钟闸（到点带着「这轮没扫完」
   如实返回，下一轮接着扫）。这一档存在的理由：前两种引擎的额度用尽、内核不支持、
   或者事件队列溢出（inotify 的 ``IN_Q_OVERFLOW``）时，宁可给一条**有界**的慢路径，
   也不许退化成「永远不刷新」。它的边界就写在上面这三枚常量里，
   :meth:`ChangeWatcher.status` 会把它当前用的是哪档如实报出来。

另外每档都带一条 :data:`RECONCILE_SECONDS = 30.0` 的对账扫描（同样只扫注册目录
的一层），用来兜住「事件丢了」——丢了不能变成「界面永远不更新」。

发布形状（``publisher`` 由路由层注入，本模块不 import aiohttp）::

    {"kind": "fs.delta", "dir": <归一化绝对路径>,
     "added": [{name,is_dir,size,mtime_ns}...], "removed": [name...],
     "changed": [{name,is_dir,size,mtime_ns}...], "total": <目录条目数>,
     "truncated": bool, "fingerprint": "sha1:...",
     "engine": "inotify|winfind|scan", "took_ms": float, "seq": int,
     "reason": "event|fallback|reconcile|manual"}

    {"kind": "git.refs", "dir": <.git 一层路径>, "refs": [name...],
     "reason": "...", "engine": ..., "seq": int}

（``mtime_ns`` 一律是十进制字符串，理由见 :func:`diff_snapshots`；接线与广播帧型
见 ``api/routes/fs.py`` 的 ``start_change_watcher``——帧型沿用已有的
``fs.changed``，靠 ``kind`` 区分差量帧与索引侧的老指纹帧。）

引用文件不做「每秒 stat 一次」的独立轮询：注册 :meth:`watch_ref` 时把它挂在**所在
目录**上，该目录因为事件被扫描时顺带比对这些路径的 ``(mtime_ns, size)`` 签名，
签名变了才出 ``git.refs``。scan 兜底档下这跟目录快照是同一轮，不多一条时间线。
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import sys
import threading
import time
from typing import Any, Callable, Iterable

from .fs_index import _Inotify, fingerprint_from_rows, norm

__all__ = [
    "ChangeWatcher",
    "DEBOUNCE_SECONDS",
    "MAX_BATCH_SECONDS",
    "MAX_BATCH_DIRS",
    "MAX_DIRS",
    "MAX_ENTRIES_PER_DIR",
    "FALLBACK_SCAN_SECONDS",
    "SCAN_DEADLINE_SECONDS",
    "RECONCILE_SECONDS",
]

log = logging.getLogger("edesk.backends.watch")

#: 防抖窗口：同一目录在这段静默期内的所有事件并成一批（判据表「带防抖」的数字）。
DEBOUNCE_SECONDS = 0.12
#: 批量合并的墙钟上限：持续写入时事件不许被无限期推迟。
MAX_BATCH_SECONDS = 0.20
#: 一批最多合并多少个目录；超了立刻先出前面那批，后面的排下一轮。
MAX_BATCH_DIRS = 32
#: 同时监听的目录上限（Windows 通知句柄的文档上限是 64，取齐）。
MAX_DIRS = 64
#: 单次快照最多看多少条目：到顶截断并标 truncated，绝不无界。
MAX_ENTRIES_PER_DIR = 20000
#: 兜底扫描的节拍（只有 inotify / winfind 都不可用时才是主节拍）。
FALLBACK_SCAN_SECONDS = 1.0
#: 单轮兜底扫描的墙钟闸，秒；到点带着「没扫完」如实返回。
SCAN_DEADLINE_SECONDS = 0.3
#: 事件引擎正常时 also 每隔这么久对账一次（事件可能丢，丢了不等于不更新）。
RECONCILE_SECONDS = 30.0
#: 引用文件签名一次最多带多少个路径（有界，防止注册表膨胀）。
MAX_REF_PATHS = 256

#: FILE_NOTIFY_CHANGE_* 位（winbase.h）：文件名/大小/最后写入/创建/目录名。
_WIN_FILTER = 0x00000001 | 0x00000002 | 0x00000004 | 0x00000008 | 0x00000010
_WIN_WAIT_OBJECT_0 = 0x00000000
_WIN_WAIT_TIMEOUT = 0x00000102
_WIN_INCOMPLETE = (None, 0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)


def _snapshot_dir(abs_dir: str, *, cap: int = MAX_ENTRIES_PER_DIR,
                  deadline: float | None = None) -> dict[str, tuple[int, int, int]] | None:
    """一层 ``os.scandir`` -> ``{name: (is_dir, size, mtime_ns)}``。

    ``None`` = 这个目录读不动（权限 / 已消失 / 特殊文件），调用方必须把它当成
    「不知道」而不是「空目录」——与 :mod:`fs_index` 的诚实降级同一条口径。
    不递归：判据表第一行写的是「只监听当前目录」，不是「监听磁盘」。
    """
    rows: dict[str, tuple[int, int, int]] = {}
    try:
        it = os.scandir(abs_dir)
    except OSError:
        return None
    with it:
        for ent in it:
            if len(rows) >= cap:
                break
            if deadline is not None and time.monotonic() >= deadline and rows:
                break
            try:
                is_dir = 1 if ent.is_dir(follow_symlinks=False) else 0
                st = ent.stat(follow_symlinks=False)
            except OSError:
                # 读不出元数据的条目仍然算「这个名字在场」（名字是 scandir 给的），
                # 签名记 0/0：与 files_fs._describe_entry 的 broken 行同一口径。
                rows[ent.name] = (0, 0, 0)
                continue
            rows[ent.name] = (is_dir, st.st_size, st.st_mtime_ns)
    return rows


def diff_snapshots(old: dict[str, tuple[int, int, int]],
                   new: dict[str, tuple[int, int, int]]) -> dict[str, Any]:
    """两份快照 -> 增删改三类。**纯函数**，可单测，不需要真文件系统。

    键＝名字，内容摘要＝``(is_dir, size, mtime_ns)`` 三元组（与
    :func:`edesk.backends.fs_index.fingerprint_from_rows` 参与摘要的字段同一
    套口径，两处必须同一判据，否则「指纹说变了」和「差量说有改动」会打架）。

    2026-11-14 终端 Files 面板接这一层时的两处形状调整（**没有其他消费者**：
    全仓 ``fs.delta`` 的引用点只有本模块，面板是第一个订户）：

    * ``added`` 从名字列表改成 ``{name,is_dir,size,mtime_ns}`` 行：面板要「300ms
      内新文件出现在列表里」，只有名字就得再发一次请求补元数据，那既是第二次
      往返也是第二种刷新时机；新行与改动行同形状，客户端一条补丁逻辑通吃。
      ``removed`` 保持名字列表——删掉的行没有元数据可讲，讲什么都是编的。
    * ``mtime_ns`` 出成十进制**字符串**：纳秒位在 2026 年已经长到 ~1.7e18，
      JSON 的 double 会砍掉低位，客户端拿它当差量键就会「看着没变却判成变了」。
      同一理由见 ``files_fs.write_text`` 的 ``base_mtime_ns``（:1052 附近）。
    """
    added = [{"name": name, "is_dir": bool(new[name][0]), "size": new[name][1],
              "mtime_ns": str(new[name][2])} for name in sorted(new) if name not in old]
    removed = sorted(name for name in old if name not in new)
    changed: list[dict[str, Any]] = []
    for name, sig in new.items():
        prev = old.get(name)
        if prev is not None and prev != sig:
            changed.append({"name": name, "is_dir": bool(sig[0]),
                            "size": sig[1], "mtime_ns": str(sig[2])})
    changed.sort(key=lambda r: r["name"])
    return {"added": added, "removed": removed, "changed": changed}


def ref_signature(path: str) -> tuple[int, int]:
    """引用文件的 ``(mtime_ns, size)`` 签名；读不到给 ``(-1, -1)``（＝不知道）。"""
    try:
        st = os.stat(path)
    except OSError:
        return (-1, -1)
    return (st.st_mtime_ns, st.st_size)


def refs_changed(old: dict[str, tuple[int, int]],
                 new: dict[str, tuple[int, int]]) -> list[str]:
    """两份引用签名表 -> 变了的引用路径（**纯函数**）。"""
    out = []
    for path, sig in new.items():
        if old.get(path) != sig:
            out.append(path)
    return sorted(out)


class _WinNotifier:
    """``FindFirstChangeNotificationW`` 的最小绑定：一层目录通知，句柄式。

    刻意不用 ``ReadDirectoryChangesW``：那是 overlapped IO + 每目录一个缓冲区，
    复杂度与本层的收益不成比例（与 :mod:`fs_index` 放弃它的理由同一条）；这里只需要
    「这个目录里有过一次改动」这个信号，改动内容自己从一层快照里算。

    坑（本机实测）：只有 ``FindFirstChangeNotification`` 分 W/A 两个版本，
    ``FindNextChangeNotification`` / ``FindCloseChangeNotification`` **没有** ``W``
    后缀——照着文档标题写 ``...W`` 会在 ``getattr`` 时抛 ``AttributeError``，整档
    引擎静默退到 scan 兜底（=1s 节拍，300ms 判据必输）。所以这里按候选名逐个试。
    """

    _CANDIDATES = {
        "first": ("FindFirstChangeNotificationW", "FindFirstChangeNotificationA"),
        "next": ("FindNextChangeNotification",),
        "close": ("FindCloseChangeNotification",),
        "wait": ("WaitForMultipleObjects",),
    }

    def __init__(self) -> None:
        self._first: Callable | None = None
        self._next: Callable | None = None
        self._close: Callable | None = None
        self._wait: Callable | None = None
        if sys.platform != "win32":
            return
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            def bind(slot: str, argtypes: list, restype: Any) -> Callable | None:
                for name in self._CANDIDATES[slot]:
                    try:
                        fn = getattr(k32, name)
                    except AttributeError:
                        continue
                    fn.argtypes = argtypes
                    fn.restype = restype
                    return fn
                log.info("winfind 缺函数 %s：%s", slot, "/".join(self._CANDIDATES[slot]))
                return None

            self._first = bind("first", [ctypes.c_wchar_p, ctypes.c_bool, ctypes.c_uint32],
                               ctypes.c_void_p)
            self._next = bind("next", [ctypes.c_void_p], ctypes.c_bool)
            self._close = bind("close", [ctypes.c_void_p], ctypes.c_bool)
            self._wait = bind("wait", [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.c_bool, ctypes.c_uint32], ctypes.c_uint32)
        except OSError as exc:                    # pragma: no cover - 加载不了 kernel32
            log.info("winfind unavailable: %s", exc)
            self._first = None

    def available(self) -> bool:
        return None not in (self._first, self._next, self._close, self._wait)

    def open(self, abs_dir: str) -> Any:
        if self._first is None:
            return None
        handle = self._first(abs_dir, False, _WIN_FILTER)
        return None if handle in _WIN_INCOMPLETE else handle

    def rearm(self, handle: Any) -> None:
        if self._next is not None and handle is not None:
            self._next(handle)

    def close(self, handle: Any) -> None:
        if self._close is not None and handle is not None:
            self._close(handle)

    def wait(self, handles: list[Any], timeout: float) -> int:
        """返回被触发的句柄下标；``-1`` = 超时或没人触发。

        ``MAXIMUM_WAIT_OBJECTS`` 是 64，与 :data:`MAX_DIRS` 同值：注册表在
        :meth:`ChangeWatcher.watch_dir` 那一侧就已经封顶，这里不可能越界。
        """
        if self._wait is None or not handles:
            time.sleep(min(timeout, 0.05))
            return -1
        arr = (ctypes.c_void_p * len(handles))(*handles)
        result = int(self._wait(len(handles), arr, False,
                                max(1, int(timeout * 1000)) if timeout > 0 else 0))
        if _WIN_WAIT_OBJECT_0 <= result < _WIN_WAIT_OBJECT_0 + len(handles):
            return result - _WIN_WAIT_OBJECT_0
        return -1


class ChangeWatcher:
    """注册目录 + 引用文件 -> 带防抖的变更事件。线程安全，注册面很便宜。"""

    def __init__(self, *,
                 publisher: Callable[[dict[str, Any]], None] | None = None,
                 debounce_seconds: float = DEBOUNCE_SECONDS,
                 max_batch_seconds: float = MAX_BATCH_SECONDS,
                 max_batch_dirs: int = MAX_BATCH_DIRS,
                 max_dirs: int = MAX_DIRS,
                 max_entries_per_dir: int = MAX_ENTRIES_PER_DIR,
                 fallback_scan_seconds: float = FALLBACK_SCAN_SECONDS,
                 scan_deadline_seconds: float = SCAN_DEADLINE_SECONDS,
                 reconcile_seconds: float = RECONCILE_SECONDS,
                 name: str = "ed-watch") -> None:
        self.publisher = publisher
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self.max_batch_seconds = max(self.debounce_seconds, float(max_batch_seconds))
        self.max_batch_dirs = max(1, int(max_batch_dirs))
        self.max_dirs = max(1, int(max_dirs))
        self.max_entries_per_dir = max(1, int(max_entries_per_dir))
        self.fallback_scan_seconds = max(0.05, float(fallback_scan_seconds))
        self.scan_deadline_seconds = max(0.01, float(scan_deadline_seconds))
        self.reconcile_seconds = max(0.0, float(reconcile_seconds))
        self._name = name

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshots: dict[str, dict[str, tuple[int, int, int]]] = {}
        self._refs: dict[str, str] = {}              # 引用绝对路径 -> 挂载的目录
        self._ref_sigs: dict[str, tuple[int, int]] = {}
        self._dirty: dict[str, float] = {}            # 目录 -> 首次变脏时刻
        self._overflowed = False
        self.seq = 0
        self.events_published = 0
        self.scan_passes = 0
        self.overflow_count = 0
        self.dropped_dirs = 0                         # 超出 max_dirs 的注册次数
        self.engine = "scan"

        self._inotify = _Inotify() if sys.platform == "linux" else None
        self._win = _WinNotifier() if sys.platform == "win32" else None
        self._handles: dict[str, Any] = {}            # 目录 -> Windows 通知句柄
        self._wds: dict[int, str] = {}                # inotify wd -> 目录
        self._paths_by_wd: dict[str, int] = {}

    # -- 生命周期 ------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        if self._inotify is not None and self._inotify.available():
            self.engine = "inotify"
        elif self._win is not None and self._win.available():
            self.engine = "winfind"
        else:
            self.engine = "scan"
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        log.info("变更事件源启动：engine=%s debounce=%.0fms batch<=%.0fms 兜底扫描=%.1fs",
                 self.engine, self.debounce_seconds * 1000,
                 self.max_batch_seconds * 1000, self.fallback_scan_seconds)

    def stop(self, *, join_seconds: float = 2.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=join_seconds)
        with self._lock:
            for wd in list(self._wds):
                if self._inotify is not None:
                    self._inotify.rm_watch(wd)
            self._wds.clear()
            self._paths_by_wd.clear()
            if self._inotify is not None:
                self._inotify.close()
            for handle in self._handles.values():
                if self._win is not None:
                    self._win.close(handle)
            self._handles.clear()

    # -- 注册 ----------------------------------------------------------------

    def watch_dir(self, abs_path: str) -> bool:
        """把「用户正在看的这个目录」挂进事件源。返回是否真的挂上。

        幂等：重复注册只补一次快照（快照本来就有，代价是一次 stat 级别的比较）。
        """
        path = norm(abs_path)
        with self._lock:
            if path in self._snapshots:
                return True
            if len(self._snapshots) >= self.max_dirs:
                self.dropped_dirs += 1
                log.info("事件源目录额度已满（%d），%s 不注册：这一档由分页兜底",
                         self.max_dirs, path)
                return False
            # 读不到也登记（值为 None）：否则每次 /fs/list 都要重试一遍 stat，
            # 而 None 与 {} 的区别正是「不知道」与「空的」；None 的那一项在
            # _diff_one 里一旦发现读不到就自动摘除。
            self._snapshots[path] = _snapshot_dir(path, cap=self.max_entries_per_dir)
            if self.engine == "inotify" and path not in self._paths_by_wd:
                self._arm_inotify(path)
            if self.engine == "winfind" and path not in self._handles:
                self._arm_win(path)
            # 新登记的目录不广播：它没有「上一版」可比，第一次真事件才是它的第 0 帧。
        return True

    def unwatch_dir(self, abs_path: str) -> None:
        path = norm(abs_path)
        with self._lock:
            self._snapshots.pop(path, None)
            self._dirty.pop(path, None)
            for ref in [r for r, d in self._refs.items() if d == path]:
                self._refs.pop(ref, None)
                self._ref_sigs.pop(ref, None)
            if self.engine == "inotify":
                wd = self._paths_by_wd.pop(path, None)
                if wd is not None:
                    self._wds.pop(wd, None)
                    self._inotify.rm_watch(wd)      # type: ignore[union-attr]
            handle = self._handles.pop(path, None)
            if handle is not None and self._win is not None:
                self._win.close(handle)

    def watch_ref(self, abs_path: str) -> bool:
        """登记一个 Git 关键引用文件（HEAD / index / packed-refs / refs/…）。

        它挂在**所在目录**上：该目录因为事件被扫描时顺带比对签名，不开第二条时间线。
        """
        path = norm(abs_path)
        parent = path.rsplit("/", 1)[0] or "/"
        if not self.watch_dir(parent):
            return False
        with self._lock:
            if len(self._refs) >= MAX_REF_PATHS and path not in self._refs:
                return False
            self._refs[path] = parent
            self._ref_sigs[path] = ref_signature(path)
        return True

    def watch_refs(self, paths: Iterable[str]) -> int:
        return sum(1 for p in paths if self.watch_ref(p))

    def note_written(self, abs_path: str) -> None:
        """本进程刚写过某个路径：刷新它的快照/签名，避免自激事件。

        与 :meth:`edesk.backends.fs_index.FsIndex.note_change` 同一动机——
        用户刚做的动作不该在 120ms 后再给自己推一帧「变了」。
        """
        path = norm(abs_path)
        with self._lock:
            targets = [d for d in self._snapshots
                       if path == d or path.startswith(d + "/")]
            ref_target = path in self._refs
        # 快照重算在锁外做：一次 20000 条目的 scandir 不该把注册面锁住。
        for dir_path in targets:
            snap = _snapshot_dir(dir_path, cap=self.max_entries_per_dir)
            if snap is not None:
                with self._lock:
                    self._snapshots[dir_path] = snap
        if ref_target:
            with self._lock:
                self._ref_sigs[path] = ref_signature(path)

    def snapshot(self, abs_path: str) -> dict[str, tuple[int, int, int]]:
        """测试/对账用：当前记住的那份一层快照（不触发扫描）。"""
        with self._lock:
            return dict(self._snapshots.get(norm(abs_path), {}))

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "engine": self.engine,
                "watched_dirs": len(self._snapshots),
                "max_dirs": self.max_dirs,
                "dropped_dirs": self.dropped_dirs,
                "watched_refs": len(self._refs),
                "debounce_ms": round(self.debounce_seconds * 1000, 1),
                "max_batch_ms": round(self.max_batch_seconds * 1000, 1),
                "max_batch_dirs": self.max_batch_dirs,
                "entry_cap_per_dir": self.max_entries_per_dir,
                "fallback_scan_seconds": self.fallback_scan_seconds,
                "scan_deadline_seconds": self.scan_deadline_seconds,
                "reconcile_seconds": self.reconcile_seconds,
                "events_published": self.events_published,
                "scan_passes": self.scan_passes,
                "overflow_count": self.overflow_count,
                "pending_dirs": len(self._dirty),
                "seq": self.seq,
            }

    # -- 线程主体 ------------------------------------------------------------

    def _run(self) -> None:
        last_reconcile = time.monotonic()
        if self.engine == "inotify" and self._inotify is not None:
            mask = 0x00000100 | 0x00000200 | 0x00000040 | 0x00000080 | 0x00000002 \
                | 0x00000004 | 0x00000400 | 0x00000800
            self._mask = mask
        while not self._stop.is_set():
            self._pump_once()
            now = time.monotonic()
            if self.reconcile_seconds > 0 and now - last_reconcile >= self.reconcile_seconds:
                last_reconcile = now
                self._reconcile("reconcile")
        self._flush_pending(force=True)

    def _pump_once(self) -> None:
        if self.engine == "inotify" and self._inotify is not None:
            self._pump_inotify()
        elif self.engine == "winfind" and self._win is not None:
            self._pump_win()
        else:
            self._stop.wait(self.fallback_scan_seconds)
            self._scan_registered("fallback")

    # -- inotify ------------------------------------------------------------

    def _arm_inotify(self, path: str) -> None:
        if self._inotify is None or path in self._paths_by_wd:
            return
        wd = self._inotify.add_watch(path, getattr(self, "_mask", 0x00000BCE))
        if wd >= 0:
            self._wds[wd] = path
            self._paths_by_wd[path] = wd

    def _pump_inotify(self) -> None:
        assert self._inotify is not None
        for wd, _name, mask in self._inotify.read(self.debounce_seconds):
            if mask & 0x00004000:                      # IN_Q_OVERFLOW
                self.overflow_count += 1
                log.warning("inotify 队列溢出，本轮对账补齐")
                self._reconcile("overflow")
                continue
            here = self._wds.get(wd)
            if here:
                self._mark_dirty(here)
        self._flush_pending()

    # -- winfind ------------------------------------------------------------

    def _arm_win(self, path: str) -> None:
        if self._win is None or path in self._handles:
            return
        handle = self._win.open(path)
        if handle is not None:
            self._handles[path] = handle

    def _pump_win(self) -> None:
        assert self._win is not None
        with self._lock:
            order = list(self._handles)
            handles = [self._handles[k] for k in order]
        if not handles:
            self._stop.wait(self.debounce_seconds)
            return
        index = self._win.wait(handles, self.debounce_seconds)
        if index >= 0:
            path = order[index]
            self._win.rearm(handles[index])
            self._mark_dirty(path)
            # 同一次等待里可能有多个目录同时触发：句柄是自动重挂的信号态，
            # 再问一次（不阻塞）把它们全收下，避免「只处理第一个」。
            while True:
                again = self._win.wait(handles, 0.0)
                if again < 0:
                    break
                self._win.rearm(handles[again])
                self._mark_dirty(order[again])
        self._flush_pending()

    # -- 扫描兜底 ------------------------------------------------------------

    def _scan_registered(self, reason: str) -> None:
        """兜底档：把注册目录的一层名字集重算一遍。**只此一档允许定时**。

        边界：目录数 ≤ :data:`MAX_DIRS`、每目录只看一层、条目 ≤
        :data:`MAX_ENTRIES_PER_DIR`、整轮墙钟 ≤ :data:`SCAN_DEADLINE_SECONDS`
        （到点带着剩下的目录退出下一轮，绝不在这里做全树遍历）。
        """
        with self._lock:
            order = list(self._snapshots)
        deadline = time.monotonic() + self.scan_deadline_seconds
        self.scan_passes += 1
        for index, path in enumerate(order):
            if self._stop.is_set():
                return
            if time.monotonic() > deadline:
                # 到点了：把**这一个和它后面所有**没扫的目录都标回待处理，
                # 下一轮接着扫。漏标＝那一支永远等不到对账，比慢更糟。
                for rest in order[index:]:
                    self._mark_dirty(rest)
                break
            self._diff_one(path, reason)
        self._flush_pending()

    def _reconcile(self, reason: str) -> None:
        self._scan_registered(reason)

    # -- 差量与发布 ----------------------------------------------------------

    def _mark_dirty(self, path: str) -> None:
        with self._lock:
            self._dirty.setdefault(path, time.monotonic())

    def _flush_pending(self, *, force: bool = False) -> None:
        """把攒够防抖窗口的目录逐个算差量并广播。

        两条闸（数字就是判据要的那两条）：
        * 到点条件 ``now - 首次变脏 >= debounce_seconds``：``_dirty`` 用
          ``setdefault`` 记首次时刻，所以持续写入也**不会**被无限期推迟——
          最多 :data:`MAX_BATCH_SECONDS` 之外的这一轮一定出帧；
        * 一批最多 :data:`MAX_BATCH_DIRS` 个目录，剩下的留在 ``_dirty`` 里下一轮
          接着出（一帧一帧排队，绝不在一次循环里把几百个目录灌进 WebSocket）。
        """
        now = time.monotonic()
        with self._lock:
            ready = sorted(
                (p for p, since in self._dirty.items()
                 if force or now - since >= self.debounce_seconds),
                key=lambda p: self._dirty.get(p, now))
        for path in ready[: self.max_batch_dirs]:
            with self._lock:
                self._dirty.pop(path, None)
            self._diff_one(path, "event")

    def _diff_one(self, path: str, reason: str) -> None:
        """重算一个目录的快照 -> 出帧（含引用文件签名比对）。"""
        with self._lock:
            old = self._snapshots.get(path)
        started = time.monotonic()
        new = _snapshot_dir(path, cap=self.max_entries_per_dir,
                            deadline=started + self.scan_deadline_seconds)
        if new is None:
            # 目录读不动：把它从注册表摘掉并如实广播一次「这个目录不可读了」，
            # 而不是悄悄留着旧快照假装一切正常。
            with self._lock:
                self._snapshots.pop(path, None)
                for ref in [r for r, d in self._refs.items() if d == path]:
                    self._refs.pop(ref, None)
                    self._ref_sigs.pop(ref, None)
            self._emit({"kind": "fs.gone", "dir": path, "reason": reason,
                        "engine": self.engine})
            return
        with self._lock:
            self._snapshots[path] = new
            ref_paths = [r for r, d in self._refs.items() if d == path]
            old_ref_sigs = {r: self._ref_sigs.get(r, (-1, -1)) for r in ref_paths}
        delta = diff_snapshots(old or {}, new)
        truncated = len(new) >= self.max_entries_per_dir
        touched_refs = False
        if ref_paths:
            new_ref_sigs = {r: ref_signature(r) for r in ref_paths}
            with self._lock:
                for r, sig in new_ref_sigs.items():
                    self._ref_sigs[r] = sig
            changed_refs = refs_changed(old_ref_sigs, new_ref_sigs)
            if changed_refs or delta["added"] or delta["removed"]:
                # .git 里的增删本身就是引用变化（新 commit 写 refs/heads/*），
                # 只报 ref 名变化会漏掉 packed-refs 之外的新文件。
                touched_refs = True
                self._emit({"kind": "git.refs", "dir": path,
                            "refs": [os.path.basename(r) for r in changed_refs],
                            "reason": reason, "engine": self.engine,
                            "seq": self._next_seq()})
        if any(delta[k] for k in ("added", "removed", "changed")) or old is None:
            self._emit({
                "kind": "fs.delta", "dir": path,
                "added": delta["added"], "removed": delta["removed"],
                "changed": delta["changed"], "total": len(new),
                "truncated": truncated,
                "fingerprint": fingerprint_from_rows(
                    [(n, s[0], s[1], s[2]) for n, s in new.items()]),
                "engine": self.engine, "reason": reason,
                "took_ms": round((time.monotonic() - started) * 1000, 2),
                "seq": self._next_seq(),
            })

    def _next_seq(self) -> int:
        with self._lock:
            self.seq += 1
            return self.seq

    def _emit(self, payload: dict[str, Any]) -> None:
        publisher = self.publisher
        if publisher is None:
            return
        try:
            publisher(payload)
            self.events_published += 1
        except Exception as exc:  # noqa: BLE001 -- 广播坏了不能带崩事件线程
            log.debug("变更事件广播失败（%s）：%s", payload.get("kind"), exc)
