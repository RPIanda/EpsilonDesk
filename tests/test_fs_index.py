"""常驻文件索引（批廿三）：建库 / 降级 / 增量 / 指纹 / 契约兼容。

诚实纪律是这里的验收主体：索引没就绪必须报 ``cold``、 roots 没配必须报
``off``、扫描被上限截断必须报 ``partial``——「空结果」永远不能伪装成「没有这种
文件」。同时逐条守住向后兼容：``results`` 里每行的旧字段名一个字都不许改。
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.audit import AuditLog, AuditSink  # noqa: E402
from edesk.auth import LoginGuard, MockAuthBackend  # noqa: E402
from edesk.backends.files_fs import FileSurface, FsError  # noqa: E402
from edesk.backends.fs_index import (  # noqa: E402
    _REQUIRED_COLS,
    _SCHEMA,
    _SCHEMA_VERSION,
    FsIndex,
    IndexUnavailable,
    ensure_schema,
    ext_of,
    fingerprint_from_rows,
    live_dir_fingerprint,
    resolve_state_dir,
    table_columns,
)
from edesk.backends.metrics_mock import MockMetricsBackend  # noqa: E402
from edesk.backends.net_mock import MockNetBackend  # noqa: E402
from edesk.backends.ops_linux import OpsLinuxBackend  # noqa: E402
from edesk.config import default_config  # noqa: E402
from edesk.session import SessionManager  # noqa: E402

try:
    from aiohttp import web  # noqa: F401
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover
    HAS_AIOHTTP = False

LEGACY_FIELDS = {"name", "path", "type", "kind", "size", "mtime", "mode"}


class NullSink(AuditSink):
    def emit(self, record) -> None:
        pass


def make_tree(root: Path, names: list[str]) -> None:
    for n in names:
        p = root / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")


class FakeRunner:
    async def runner(self, argv):
        return 0, "", ""

    @staticmethod
    def exists_fn(tool: str) -> bool:
        return True


class IndexCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "disk"
        (self.root / "docs").mkdir(parents=True)
        make_tree(self.root, ["notes.txt", "docs/annual.md", "docs/todo.txt",
                             "image.PNG", "bin/tool", ".hidden.txt",
                             "deep/a/b/c/report.pdf"])
        self.index = self._mk(self.root)
        self.addCleanup(self.index.stop)

    def _mk(self, root: Path, **kw) -> FsIndex:
        opts = dict(max_entries=10_000, max_depth=8, poll_interval_seconds=2.0,
                    rescan_interval_seconds=0.0, scan_deadline_seconds=30.0,
                    query_deadline_ms=2000.0)
        opts.update(kw)
        return FsIndex(roots=[str(root)], db_path=str(self.base / "idx.sqlite"),
                       **opts)

    def test_rebuild_marks_ready_and_counts_entries(self) -> None:
        info = self.index.rebuild()
        self.assertEqual(self.index.state, "ready", self.index.error)
        self.assertGreaterEqual(self.index.count(), 10)
        self.assertFalse(self.index.partial, "小树不该触发上限")
        self.assertGreaterEqual(info["took_ms"], 0.0)

    def test_search_hits_index_and_reports_ready(self) -> None:
        self.index.rebuild()
        surface = FileSurface(root=self.root)
        out = surface.search("txt", index=self.index)
        self.assertEqual(out["index"], "ready")
        self.assertEqual(out["engine"], "sqlite")
        self.assertIn("took_ms", out)
        names = {r["name"] for r in out["results"]}
        self.assertIn("notes.txt", names)
        self.assertIn("todo.txt", names)
        self.assertNotIn(".hidden.txt", names, "默认藏隐藏文件")
        self.assertTrue(out["hits"] is out["results"], "hits/results 同一批行")

    def test_legacy_row_fields_survive(self) -> None:
        """向后兼容红线：老前端正在消费的字段一个都不能少。"""
        self.index.rebuild()
        surface = FileSurface(root=self.root)
        out = surface.search("notes", index=self.index)
        row = out["results"][0]
        for field in LEGACY_FIELDS:
            self.assertIn(field, row, f"legacy 字段 {field} 丢了")
        self.assertEqual(row["type"], "file")
        self.assertIs(row["is_dir"], False, "新增 is_dir 必须与 type 同源同值")
        drow = surface.search("docs", index=self.index)["results"][0]
        self.assertEqual((drow["type"], drow["is_dir"]), ("dir", True))
        self.assertEqual(set(out) >= {"query", "root", "results", "truncated",
                                      "result_cap", "depth_cap"}, True)

    def test_cold_index_degrades_honestly(self) -> None:
        surface = FileSurface(root=self.root)
        out = surface.search("notes", index=self.index)  # 还没 rebuild
        self.assertEqual(self.index.state, "cold")
        self.assertEqual(out["index"], "cold")
        self.assertEqual(out["engine"], "walk")
        self.assertTrue(out["results"], "降级路径必须真给结果，不演空")

    def test_off_when_roots_missing(self) -> None:
        idle = FsIndex(roots=[], db_path=str(self.base / "none.sqlite"))
        self.addCleanup(idle.stop)
        idle.start()
        self.assertEqual(idle.state, "off")
        out = FileSurface(root=self.root).search("notes", index=idle)
        self.assertEqual(out["index"], "off")

    def test_uncovered_root_reports_off_and_walks(self) -> None:
        other = self.base / "elsewhere"
        (other / "keepme.md").parent.mkdir(parents=True, exist_ok=True)
        (other / "keepme.md").write_bytes(b"hi")
        self.index.rebuild()
        surface = FileSurface(root=other)
        out = surface.search("keepme", index=self.index)
        self.assertEqual(out["index"], "off", "不在覆盖范围＝不假装命中索引")
        self.assertEqual(out["results"][0]["name"], "keepme.md")

    def test_note_change_adds_and_removes_plus_publish(self) -> None:
        frames: list[dict] = []
        self.index.publisher = lambda payload: frames.append(payload)
        self.index.rebuild()
        fresh = self.root / "docs" / "brand-new.md"
        fresh.write_bytes(b"hello")
        self.index.note_change(str(fresh))
        out = self.index.search("brand", root=str(self.root), limit=50)
        self.assertEqual([h.name for h in out["hits"]], ["brand-new.md"])
        self.assertEqual(frames[-1]["reason"], "write")
        self.assertEqual(set(frames[-1]), {"dir", "fingerprint", "reason"},
                         "fs.changed 载荷键必须与契约一致")
        fresh.unlink()
        self.index.note_change(str(fresh))
        self.assertEqual(self.index.search("brand", root=str(self.root), limit=50)
                         ["hits"], [])

    def test_rebuild_prunes_vanished_entries(self) -> None:
        self.index.rebuild()
        gone = self.root / "notes.txt"
        gone.unlink()
        self.index.rebuild(reason="poll")
        self.assertEqual(self.index.search("notes", root=str(self.root), limit=10)
                         ["hits"], [], "重扫必须清掉消失的条目，否则搜索给死链")

    def test_max_entries_bounds_and_flags_partial(self) -> None:
        tight = self._mk(self.root, max_entries=3)
        self.addCleanup(tight.stop)
        tight.rebuild()
        self.assertTrue(tight.partial)
        self.assertLessEqual(tight.count(), 120)
        status = tight.status()
        self.assertTrue(status["partial"])
        self.assertLessEqual(status["scanned"], 3)

    def test_query_deadline_degrades_not_hangs(self) -> None:
        self.index.rebuild()
        with self.assertRaises(IndexUnavailable):
            self.index.search("notes", root=str(self.root), limit=50,
                              deadline_ms=-1.0)   # 已过期：必须立刻让路
        out = FileSurface(root=self.root).search("notes", index=self.index,
                                                 deadline_ms=0.0001)
        self.assertIn(out["index"], ("cold", "off", "ready"))
        self.assertIn("results", out)

    def test_match_modes_and_ext(self) -> None:
        self.index.rebuild()
        surface = FileSurface(root=self.root)
        self.assertEqual({r["name"] for r in
                          surface.search("report", index=self.index, match="prefix")
                          ["results"]}, {"report.pdf"})
        with self.assertRaises(FsError):
            surface.search("report", index=self.index, match="fuzzy")
        by_ext = surface.search("t", index=self.index, ext=["png", "PNG"])
        self.assertTrue(all(r["name"].lower().endswith(".png")
                            for r in by_ext["results"]), by_ext["results"])
        self.assertEqual(ext_of("image.PNG"), "png")
        self.assertEqual(ext_of("Makefile"), "")

    def test_walk_path_honours_match_ext_and_limit(self) -> None:
        """降级路径的 match/ext/limit 语义必须与索引一致（冷那次也一样准）。"""
        surface = FileSurface(root=self.root)
        self.assertTrue(all(r["name"].lower().startswith("notes")
                            for r in surface.search("notes", match="prefix")["results"]))
        one = surface.search("txt", limit=1)
        self.assertEqual(len(one["results"]), 1)
        self.assertTrue(one["truncated"], "limit 挤掉了命中就必须报 truncated")
        self.assertEqual(one["cursor"], "1", "还有更多时给下一页游标")

    def test_hidden_files_visible_only_when_asked(self) -> None:
        self.index.rebuild()
        surface = FileSurface(root=self.root)
        self.assertIn(".hidden.txt",
                      {r["name"] for r in surface.search("hidden", index=self.index,
                                                          show_hidden=True)["results"]})
        self.assertEqual(surface.search("hidden", index=self.index)["results"], [])

    def test_stale_row_reports_broken_not_fabricated_size(self) -> None:
        self.index.rebuild()
        victim = self.root / "notes.txt"
        victim.unlink()
        (self.root / "notes.txt").write_bytes(b"xx")   # 同名重建，库里 size 已过期
        victim.unlink()                                  # 但磁盘上此刻没有
        out = FileSurface(root=self.root).search("notes", index=self.index)
        self.assertTrue(out["results"], "索引里还有旧行是预期的（等增量清）")
        self.assertEqual(out["results"][0]["type"], "broken",
                         "命中现 stat 拿不到就报 broken，不拿旧元数据冒充")

    def test_prune_dirs_skip_git_and_node_modules(self) -> None:
        make_tree(self.root, [".git/config", "node_modules/left-pad/index.js"])
        self.index.rebuild()
        paths = [r[0] for r in self.index._read.execute(  # noqa: SLF001 -- 只读校验
            "SELECT path FROM entries WHERE name='config' OR name='index.js'")]
        self.assertEqual(paths, [], "被剪枝的目录不该进库")

    def test_db_is_the_store_not_python_memory(self) -> None:
        """落盘预算：库文件在，行不在 Python 里（内存可预算这条红线的机器证）。"""
        self.index.rebuild()
        db = Path(self.index.db_path)
        self.assertTrue(db.exists() and db.stat().st_size > 0)
        bytes_per_entry = db.stat().st_size / max(1, self.index.count())
        self.assertLess(bytes_per_entry, 600, f"每条目 {bytes_per_entry:.0f}B 超预算")


class SchemaHealTest(unittest.TestCase):
    """旧库表形对不上时必须自愈，不能一次建库失败就永久瘫（本机实锤过的坑）。

    ``CREATE TABLE IF NOT EXISTS`` 对同名的旧表是不作数的：表已经在那儿就直接跳过，
    随后按新列名 INSERT 炸 ``no column named mns``，``_run()`` 置 failed 后线程退出，
    此后永远只走遍历降级。所以这里拿「上一版建的库」当 fixture 逐条钉住。
    """

    _LEGACY = """
CREATE TABLE entries(
  path TEXT PRIMARY KEY, name TEXT NOT NULL, lname TEXT NOT NULL,
  parent TEXT NOT NULL, is_dir INTEGER NOT NULL, size INTEGER NOT NULL DEFAULT 0,
  mtime REAL NOT NULL DEFAULT 0, depth INTEGER NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0, broken INTEGER NOT NULL DEFAULT 0,
  ext TEXT NOT NULL DEFAULT ''
);
INSERT INTO entries(path,name,lname,parent,is_dir,depth)
  VALUES('/disk/stale.txt','stale.txt','stale.txt','/disk',0,1);
"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "disk"
        (self.root / "docs").mkdir(parents=True)
        make_tree(self.root, ["notes.txt", "docs/todo.txt"])
        self.db = self.base / "idx.sqlite"

    def _mk_legacy(self) -> None:
        """造一份「上一版建的库」：entries 表存在但缺 mns，另带一行旧数据。"""
        conn = sqlite3.connect(self.db)
        with conn:
            conn.executescript(self._LEGACY)
        conn.close()

    def _index(self) -> FsIndex:
        idx = FsIndex(roots=[str(self.root)], db_path=str(self.db),
                      max_entries=10_000, scan_deadline_seconds=30.0)
        self.addCleanup(idx.stop)
        return idx

    def _heal(self) -> tuple[str, sqlite3.Connection]:
        """在 FsIndex 动工之前，用另一条连接把自愈跑一遍并拿到原因。"""
        probe = sqlite3.connect(self.db)
        self.addCleanup(probe.close)
        return ensure_schema(probe), probe

    def test_missing_column_is_dropped_and_rebuilt(self) -> None:
        self._mk_legacy()
        reason, probe = self._heal()
        self.assertEqual(reason, "entries 缺列 mns（旧版建库留下的表形）")
        self.assertEqual(probe.execute("SELECT COUNT(*) FROM entries").fetchone()[0], 0,
                         "旧行必须清干净，不拿上一版的元数据冒充")
        self.assertEqual(table_columns(probe, "entries"), set(_REQUIRED_COLS),
                         "自愈后表形必须补齐")
        self.assertEqual(ensure_schema(probe), "", "盖过章的库再走一遍不许再清")
        idx = self._index()
        idx.rebuild()
        self.assertEqual(idx.state, "ready", idx.error)
        self.assertEqual(idx.error, "")
        names = {r["name"] for r in FileSurface(root=self.root).search(
            "notes", index=idx)["results"]}
        self.assertIn("notes.txt", names)

    def test_version_mismatch_is_rebuilt(self) -> None:
        conn = sqlite3.connect(self.db)
        with conn:
            conn.executescript(_SCHEMA)
            conn.execute("INSERT INTO entries(path,name,lname,parent,is_dir,depth,mns)"
                         " VALUES('/disk/old.txt','old.txt','old.txt','/disk',0,1,5)")
            conn.execute("INSERT INTO meta(key,value) VALUES('version','99')")
        conn.close()
        reason, _ = self._heal()
        self.assertEqual(reason, f"库内版本 99 != 当前 {_SCHEMA_VERSION}")
        idx = self._index()
        self.assertEqual(idx.count(), 0)
        idx.rebuild()
        self.assertEqual(idx.state, "ready", idx.error)

    def test_matching_db_keeps_its_rows(self) -> None:
        """列齐、版本对得上的库不许被误伤——自愈只管表形，不顺手重建。"""
        idx = self._index()
        idx.rebuild()
        before = idx.count()
        self.assertGreater(before, 0)
        self.assertEqual(ensure_schema(idx._write), "")                       # noqa: SLF001
        self.assertEqual(idx.count(), before)

    def test_fresh_db_has_nothing_to_heal(self) -> None:
        idx = self._index()
        self.assertEqual(ensure_schema(idx._write), "")                       # noqa: SLF001
        self.assertEqual(set(table_columns(idx._write, "entries")),          # noqa: SLF001
                       set(_REQUIRED_COLS))


class FingerprintTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "scan"
        make_tree(self.base, ["a.txt", "b.txt"])

    def test_fingerprint_is_order_independent(self) -> None:
        rows = [("a.txt", 0, 1, 100), ("b.txt", 1, 0, 200)]
        self.assertEqual(fingerprint_from_rows(rows),
                         fingerprint_from_rows(list(reversed(rows))))

    def test_fingerprint_changes_on_content_set(self) -> None:
        before = live_dir_fingerprint(str(self.base))["fingerprint"]
        (self.base / "c.txt").write_bytes(b"x")
        after = live_dir_fingerprint(str(self.base))["fingerprint"]
        self.assertNotEqual(before, after)
        info = live_dir_fingerprint(str(self.base))
        self.assertEqual(info["entries"], 3)
        self.assertTrue(info["fingerprint"].startswith("sha1:"))

    def test_index_fingerprint_matches_live_semantics(self) -> None:
        index = FsIndex(roots=[str(self.base)], db_path=str(Path(self.tmp.name) / "i.sqlite"),
                        rescan_interval_seconds=0.0)
        self.addCleanup(index.stop)
        index.rebuild()
        self.assertEqual(index.fingerprint(str(self.base))["source"], "index")
        self.assertEqual(index.fingerprint(str(self.base))["fingerprint"],
                         live_dir_fingerprint(str(self.base))["fingerprint"],
                         "同一目录：索引指纹与现扫指纹必须同值，否则前端缓存判定会抖")

    def test_state_dir_resolution_never_hardcodes_tmp(self) -> None:
        import os

        os.environ["EDESK_STATE_DIR"] = str(self.base / "state")
        self.addCleanup(os.environ.pop, "EDESK_STATE_DIR")
        path = resolve_state_dir()
        self.assertTrue(path.endswith("fs-index.sqlite"))
        self.assertIn("state", path)
        self.assertTrue(path.startswith(str(self.base / "state")),
                        f"EDESK_STATE_DIR 没被采用：{path}")
        self.assertEqual(resolve_state_dir("D:/custom/x.sqlite"), "D:/custom/x.sqlite")


@unittest.skipUnless(HAS_AIOHTTP, "pip install aiohttp (server extra) first")
class FsIndexHttpTest(unittest.TestCase):
    """/fs/search 新字段与 /fs/stat 端点在 HTTP 层的真实形状。"""

    def setUp(self) -> None:
        import edesk.api.routes.fs as fs_routes

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "disk"
        make_tree(self.root, ["alpha.txt", "beta.md", "sub/alpha-copy.txt"])
        self.audit = AuditLog(NullSink()).start()
        self.addCleanup(self.audit.stop)
        self.sessions = SessionManager.open(run_dir=self.base / "run",
                                            db_path=self.base / "s.sqlite")
        self.addCleanup(self.sessions.close)
        self.guard = LoginGuard(self.base / "g.sqlite")
        self.addCleanup(self.guard.close)
        self.index = FsIndex(roots=[str(self.root)], db_path=str(self.base / "i.sqlite"),
                             rescan_interval_seconds=0.0, max_entries=5000)
        self.index.rebuild()
        self.addCleanup(self.index.stop)
        self.config = default_config()
        from edesk.api import create_app

        self.app = create_app(
            self.config, audit=self.audit, sessions=self.sessions,
            auth=MockAuthBackend({"op": "pw"}, admins=("op",)), guard=self.guard,
            metrics=MockMetricsBackend(seed=1), net=MockNetBackend(),
            ops=OpsLinuxBackend(runner=FakeRunner().runner,
                                tool_exists_fn=FakeRunner.exists_fn),
            files_backend=FileSurface(root=self.root),
        )
        # 绕过 on_startup 的全盘默认：测试里把索引直接挂到 app 上。
        self.app[fs_routes.FS_INDEX_KEY] = self.index

    def _call(self, coro):
        return asyncio.run(coro)

    def test_search_shape_and_stat_endpoint(self) -> None:
        async def go():
            async with TestClient(TestServer(self.app)) as client:
                resp = await client.post("/api/v1/login",
                                         json={"username": "op", "password": "pw"})
                self.assertEqual(resp.status, 200, await resp.text())
                csrf = (await resp.json())["csrf"]
                r = await client.get("/api/v1/fs/search", params={"q": "alpha"})
                self.assertEqual(r.status, 200, await r.text())
                body = await r.json()
                for key in ("query", "root", "results", "truncated", "result_cap",
                            "depth_cap", "hits", "total", "cursor", "index",
                            "took_ms"):
                    self.assertIn(key, body, key)
                self.assertEqual(body["index"], "off",
                                 "on_startup 未启动索引（roots 未配）＝诚实报 off")
                self.assertEqual(body["results"][0]["name"], "alpha.txt")
                self.assertTrue(body["total"] >= 2)

                s = await client.get("/api/v1/fs/stat", params={"path": "sub"},
                                     headers={"X-Edesk-CSRF": csrf})
                self.assertEqual(s.status, 200, await s.text())
                payload = await s.json()
                self.assertEqual(set(payload) >= {"fingerprint", "entries", "mtime"},
                                 True, payload)
                self.assertTrue(payload["fingerprint"].startswith("sha1:"))
                self.assertEqual(payload["entries"], 1)

                bad = await client.get("/api/v1/fs/stat", params={"path": "../etc"})
                self.assertEqual(bad.status, 403, "stat 必须过同一道路径校验")
                missing = await client.get("/api/v1/fs/stat", params={"path": "nope"})
                self.assertEqual(missing.status, 404)
        self._call(go())

    def test_search_params_validation(self) -> None:
        async def go():
            async with TestClient(TestServer(self.app)) as client:
                await client.post("/api/v1/login",
                                  json={"username": "op", "password": "pw"})
                for url in ("/api/v1/fs/search?q=alpha&limit=0",
                            "/api/v1/fs/search?q=alpha&match=fuzzy",
                            "/api/v1/fs/search?q=alpha&timeout=999999"):
                    r = await client.get(url)
                    self.assertEqual(r.status, 400, url)
                r = await client.get("/api/v1/fs/search",
                                     params={"q": "a", "ext": "md", "offset": 0})
                self.assertEqual(r.status, 200, await r.text())
        self._call(go())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
