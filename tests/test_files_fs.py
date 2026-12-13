"""FileSurface 文件后端单测（批十三①；批二十拆沙箱后口径更新）。

红线对照：
- 生产面=全盘（root 缺省 "/"），但机制仍在：测试传临时根即还原 containment
  ——.. 与软链外逃 403，绝不静默夹回；前导 "/" 只是锚定，不再 400；
- 缺席诚实：404 不存在、415 二进制、413 超限，绝不演内容；
- 乐观锁：base_mtime_ns 不符 409 且带 current_mtime_ns，编辑器才有真选项；
- 原子写：临时文件 + os.replace，冲突路径不留残骸。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends import files_fs
from edesk.backends.files_fs import FsError, FileSurface


def _can_symlink() -> bool:
    probe = tempfile.mkdtemp()
    try:
        target = Path(probe) / "t"
        target.write_text("x")
        os.symlink(target, Path(probe) / "l")
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(probe, ignore_errors=True)


HAS_SYMLINK = _can_symlink()


class _LockedEntry:
    """一枚「名字拿得到、元数据读不出」的假目录项（缺口 A 夹具）。

    真机上要复现它得靠权限位/断链/竞态删除，Windows 开发机与 root 下都造不
    出稳定夹具，所以直接在 ``scandir`` 的输出里插它：要测的是「名字已经拿到
    手、随后读不出」这段降级代码，不是内核肯不肯给这个 errno。
    """

    def __init__(self, name: str, error: OSError) -> None:
        self.name = name
        self._error = error

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        raise self._error

    def stat(self, *, follow_symlinks: bool = True):
        raise self._error


class _FakeScan:
    """可 ``with``、可在耗尽后抛错的目录流替身。

    ``error`` 模拟 NFS 掉线 / Windows 枚举中途被拒：条目不是在 ``stat`` 上
    坏的，而是目录流本身断了——这时已交到手里的名字同样不许丢。"""

    def __init__(self, entries, error: OSError | None = None) -> None:
        self._it = iter(list(entries))
        self._error = error

    def __enter__(self) -> "_FakeScan":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def __next__(self):
        try:
            return next(self._it)
        except StopIteration:
            if self._error is not None:
                raise self._error from None
            raise


class FsTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.fs = FileSurface(root=self.root)


class ResolutionMatrixTest(FsTestBase):
    def test_empty_and_dot_land_on_root(self) -> None:
        self.assertEqual(self.fs.resolve(""), self.root)
        self.assertEqual(self.fs.resolve("."), self.root)

    def test_cancelling_dotdot_still_refused(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.resolve("sub/..")
        self.assertEqual(cm.exception.status, 403)

    def test_nested_rel_is_joined(self) -> None:
        self.assertEqual(
            self.fs.resolve("a/b/c.txt"), self.root / "a" / "b" / "c.txt"
        )

    def test_absolute_style_anchors_at_root(self) -> None:
        # 批二十拆沙箱：前导 "/" 不再是 400，只是锚定在文件面根
        self.assertEqual(self.fs.resolve("/a/b.txt"), self.root / "a" / "b.txt")
        self.assertEqual(self.fs.resolve("/"), self.root)

    @unittest.skipUnless(os.name == "nt", "盘符语义仅 Windows")
    def test_drive_absolute_on_windows(self) -> None:
        self.assertEqual(self.fs.resolve("D:/x"), Path("D:\\x").resolve(strict=False))

    def test_tilde_honest_when_home_outside_surface(self) -> None:
        # 临时根不含家目录：~ 展开必须 400 报诚实，而不是悄悄指到盘上某处
        for bad in ("~", "~/Desktop"):
            with self.subTest(bad=bad), self.assertRaises(FsError) as cm:
                self.fs.resolve(bad)
            self.assertEqual(cm.exception.status, 400)

    def test_default_surface_is_whole_disk(self) -> None:
        # 生产缺省：root = 文件系统根（Windows 上即当前盘根）
        self.assertEqual(FileSurface().root, Path("/").resolve(strict=False))

    def test_traversal_rejected_403(self) -> None:
        for bad in ("..", "../../etc", "a/../../b"):
            with self.subTest(bad=bad), self.assertRaises(FsError) as cm:
                self.fs.resolve(bad)
            self.assertEqual(cm.exception.status, 403)

    def test_control_chars_and_nul_rejected(self) -> None:
        for bad in ("a\x00b", "a\nb", "tab\there"):
            with self.subTest(bad=repr(bad)), self.assertRaises(FsError) as cm:
                self.fs.resolve(bad)
            self.assertEqual(cm.exception.status, 400)

    def test_backslash_inside_segment_rejected(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.resolve("a\\b")
        self.assertEqual(cm.exception.status, 400)

    def test_overlong_rejected(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.resolve("a/" + "x" * 300)
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(FsError) as cm:
            self.fs.resolve("y" * 1100)
        self.assertEqual(cm.exception.status, 400)

    def test_non_string_rejected(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.resolve(None)  # type: ignore[arg-type]
        self.assertEqual(cm.exception.status, 400)

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_symlink_escape_rejected_403(self) -> None:
        outside = Path(self._tmp.name).parent / (Path(self._tmp.name).name + "-outside")
        outside.mkdir(exist_ok=True)
        (self.root / "escape").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(FsError) as cm:
            self.fs.resolve("escape/secret")
        self.assertEqual(cm.exception.status, 403)


class ListDirTest(FsTestBase):
    def setUp(self) -> None:
        super().setUp()
        (self.root / "Bdir").mkdir()
        (self.root / "Adir").mkdir()
        (self.root / "notes.txt").write_text("hi")
        (self.root / "pic.PNG").write_bytes(b"\x89PNG")
        (self.root / "prog.exe").write_bytes(b"MZ")
        (self.root / ".hidden").write_text("s")

    def test_dirs_first_and_name_sorted(self) -> None:
        payload = self.fs.list_dir("")
        self.assertEqual(payload["path"], "")
        self.assertTrue(payload["root"])
        self.assertIsNone(payload["parent"])
        names = [e["name"] for e in payload["entries"]]
        self.assertEqual(names, ["Adir", "Bdir", "notes.txt", "pic.PNG", "prog.exe"])

    def test_hidden_filtered_unless_requested(self) -> None:
        names = [e["name"] for e in self.fs.list_dir("")["entries"]]
        self.assertNotIn(".hidden", names)
        names = [e["name"] for e in self.fs.list_dir("", show_hidden=True)["entries"]]
        self.assertIn(".hidden", names)

    def test_kind_hints_from_extension(self) -> None:
        kinds = {
            e["name"]: e["kind"]
            for e in self.fs.list_dir("")["entries"]
        }
        self.assertEqual(kinds["notes.txt"], "text")
        self.assertEqual(kinds["pic.PNG"], "image")
        self.assertEqual(kinds["prog.exe"], "other")   # 未嗅探不乱称 binary
        self.assertEqual(kinds["Adir"], "dir")

    def test_kind_covers_media_archive_doc_code(self) -> None:
        """2026-11-13 用户投诉：点一个视频，详情面板「类型」答不上来。
        根因在后端只答得出 image/text/other，前端那一栏只能写「其他」。
        这里钉住补齐表的答案，也钉住「表里没有的仍答 other」——不嗅探内容
        就不许报名字（``prog.exe`` 的口径与上一测一致）。"""
        for name in ("clip.mp4", "song.flac", "pack.zip", "paper.pdf",
                     "report.docx", "table.xlsx", "main.py"):
            (self.root / name).write_bytes(b"x")
        kinds = {e["name"]: e["kind"] for e in self.fs.list_dir("")["entries"]}
        self.assertEqual(kinds["clip.mp4"], "video")
        self.assertEqual(kinds["song.flac"], "audio")
        self.assertEqual(kinds["pack.zip"], "archive")
        self.assertEqual(kinds["paper.pdf"], "pdf")
        self.assertEqual(kinds["report.docx"], "doc")
        self.assertEqual(kinds["table.xlsx"], "sheet")
        self.assertEqual(kinds["main.py"], "code")     # 源码件说「代码」不说「文本」
        self.assertEqual(kinds["prog.exe"], "other")
        self.assertEqual(kinds["notes.txt"], "text")   # 既有答案逐字不变
        self.assertEqual(kinds["pic.PNG"], "image")

    def test_file_rows_carry_size_mode_mtime(self) -> None:
        row = next(e for e in self.fs.list_dir("")["entries"] if e["name"] == "notes.txt")
        self.assertEqual(row["size"], 2)
        self.assertIsInstance(row["mtime"], float)
        self.assertIsInstance(row["mode"], str)

    def test_truncated_flag_honors_cap(self) -> None:
        with mock.patch.object(files_fs, "_MAX_ENTRIES", 3):
            payload = self.fs.list_dir("", show_hidden=True)
        self.assertTrue(payload["truncated"])
        self.assertEqual(len(payload["entries"]), 3)
        self.assertEqual(payload["entry_cap"], 3)

    def test_missing_dir_404_and_file_400(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.list_dir("nope")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(FsError) as cm:
            self.fs.list_dir("notes.txt")
        self.assertEqual(cm.exception.status, 400)

    def test_parent_of_subdir(self) -> None:
        payload = self.fs.list_dir("Adir")
        self.assertEqual(payload["path"], "Adir")
        self.assertEqual(payload["parent"], "")
        self.assertFalse(payload["root"])

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_broken_symlink_reported_not_raised(self) -> None:
        (self.root / "dangling").symlink_to(self.root / "ghost")
        row = next(e for e in self.fs.list_dir("")["entries"] if e["name"] == "dangling")
        self.assertEqual(row["type"], "broken")

    # -- 缺口 A：条目级降级必须"如实上报"，目录级不可读必须是业务错误 --------

    def _real_entries(self) -> list:
        with os.scandir(self.root) as it:
            return sorted(it, key=lambda e: e.name.lower())

    def test_clean_listing_is_not_marked_degraded(self) -> None:
        # 反方向的钉子：没有失败就不许报降级，不能把每次正常列举都演成"部分成功"。
        payload = self.fs.list_dir("")
        self.assertFalse(payload["degraded"])
        self.assertEqual(payload["failed_entries"], 0)
        self.assertIsNone(payload["failed_reason"])

    def test_unreadable_entry_does_not_sink_the_listing(self) -> None:
        real = self._real_entries()
        boom = _LockedEntry("locked.docx", PermissionError(13, "拒绝访问"))
        with mock.patch.object(files_fs.os, "scandir",
                               side_effect=lambda *_a, **_k: _FakeScan([*real, boom])):
            payload = self.fs.list_dir("", show_hidden=True)
        names = [e["name"] for e in payload["entries"]]
        self.assertIn("locked.docx", names)         # 名字在手就该出现在列表里
        for keep in ("Adir", "Bdir", "notes.txt", "pic.PNG", "prog.exe", ".hidden"):
            self.assertIn(keep, names)              # 一条坏的不能带走其余
        rows = {e["name"]: e for e in payload["entries"]}
        self.assertEqual(rows["locked.docx"]["type"], "broken")
        self.assertEqual(rows["Adir"]["type"], "dir")      # 好条目不被降级抹平
        self.assertEqual(rows["notes.txt"]["size"], 2)
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["failed_entries"], 1)
        self.assertIn("locked.docx", payload["failed_reason"])
        self.assertIn("拒绝访问", payload["failed_reason"])

    def test_two_bad_entries_count_both_but_report_the_first_reason(self) -> None:
        real = self._real_entries()
        bad = [_LockedEntry("aa_locked", PermissionError(13, "拒绝访问")),
               _LockedEntry("zz_gone", FileNotFoundError(2, "没有那个文件或目录"))]
        with mock.patch.object(files_fs.os, "scandir",
                               side_effect=lambda *_a, **_k: _FakeScan([*bad, *real])):
            payload = self.fs.list_dir("")
        names = [e["name"] for e in payload["entries"]]
        self.assertIn("aa_locked", names)
        self.assertIn("zz_gone", names)
        self.assertEqual(payload["failed_entries"], 2)
        # 名称序里 aa_locked 在前：第一条原因必须是它，不是随手抓的那条。
        self.assertIn("aa_locked", payload["failed_reason"])
        self.assertNotIn("zz_gone", payload["failed_reason"])

    def test_scan_abort_keeps_seen_entries_and_says_so(self) -> None:
        real = self._real_entries()
        head = real[:3]

        def cut(*_a, **_k):
            return _FakeScan(head, error=OSError(21, "设备未就绪"))

        with mock.patch.object(files_fs.os, "scandir", side_effect=cut):
            payload = self.fs.list_dir("", show_hidden=True)
        self.assertEqual(sorted(e["name"] for e in payload["entries"]),
                         sorted(e.name for e in head))   # 拿到手的名字一个不丢
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["failed_entries"], 0)   # 断的是目录流，不是条目
        self.assertIn("枚举中断", payload["failed_reason"])
        self.assertIn("设备未就绪", payload["failed_reason"])
        self.assertFalse(payload["truncated"])           # 触顶是触顶，降级是降级

    def test_unopenable_dir_answers_403_not_500(self) -> None:
        def boom(*_a, **_k):
            raise PermissionError(13, "拒绝访问")
        with mock.patch.object(files_fs.os, "scandir", side_effect=boom):
            with self.assertRaises(FsError) as cm:
                self.fs.list_dir("")
        self.assertEqual(cm.exception.status, 403)
        self.assertIn("权限", str(cm.exception))

    def test_unreadable_dir_answers_oserror_as_business_error(self) -> None:
        # 打开目录就失败（不是某个条目失败）：404 语义，绝不 500 堆栈。
        with mock.patch.object(files_fs.os, "scandir",
                               side_effect=OSError(21, "设备未就绪")):
            with self.assertRaises(FsError) as cm:
                self.fs.list_dir("")
        self.assertEqual(cm.exception.status, 404)
        self.assertIn("设备未就绪", str(cm.exception))

    @unittest.skipIf(hasattr(os, "getuid") and os.getuid() == 0,
                     "root 绕过权限位，造不出真的不可读目录")
    @unittest.skipIf(sys.platform == "win32",
                     "Windows 上 chmod 不落到 ACL，量不出真不可读")
    def test_unreadable_dir_403_on_posix(self) -> None:
        locked = self.root / "locked"
        locked.mkdir()
        (locked / "secret.txt").write_text("x")
        os.chmod(locked, 0o000)
        self.addCleanup(os.chmod, locked, 0o755)        # 临时目录要能删干净
        with self.assertRaises(FsError) as cm:
            self.fs.list_dir("locked")
        self.assertEqual(cm.exception.status, 403)

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_broken_symlink_also_marks_listing_degraded(self) -> None:
        # 既有的 type="broken" 不改成新形状（前端与 CSS 早认它），但要补上诚实账。
        (self.root / "dangling").symlink_to(self.root / "ghost")
        payload = self.fs.list_dir("")
        row = next(e for e in payload["entries"] if e["name"] == "dangling")
        self.assertEqual(row["type"], "broken")
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["failed_entries"], 1)
        self.assertIn("dangling", payload["failed_reason"])


class ReadTextTest(FsTestBase):
    def test_utf8_roundtrip_with_mtime_token(self) -> None:
        (self.root / "a.md").write_bytes("# 标题\n".encode("utf-8"))
        payload = self.fs.read_text("a.md")
        self.assertEqual(payload["text"], "# 标题\n")
        self.assertEqual(payload["kind"], "text")
        self.assertFalse(payload["truncated"])
        self.assertGreater(int(payload["mtime_ns"]), 0)

    def test_gb18030_fallback(self) -> None:
        (self.root / "old.txt").write_bytes("中文备注".encode("gb18030"))
        self.assertEqual(self.fs.read_text("old.txt")["text"], "中文备注")

    def test_binary_sniff_415(self) -> None:
        (self.root / "blob").write_bytes(b"\x00\x01\x02binary")
        with self.assertRaises(FsError) as cm:
            self.fs.read_text("blob")
        self.assertEqual(cm.exception.status, 415)

    def test_undecodable_415(self) -> None:
        (self.root / "junk.txt").write_bytes(b"\xff\xfe\xff" * 40)
        with self.assertRaises(FsError) as cm:
            self.fs.read_text("junk.txt")
        self.assertEqual(cm.exception.status, 415)

    def test_empty_file(self) -> None:
        (self.root / "e.txt").write_text("")
        payload = self.fs.read_text("e.txt")
        self.assertEqual(payload["text"], "")
        self.assertEqual(payload["kind"], "text")

    def test_truncated_above_cap(self) -> None:
        (self.root / "big.txt").write_text("a" * (1024 * 1024 + 50))
        payload = self.fs.read_text("big.txt")
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["size"], 1024 * 1024 + 50)
        self.assertLess(len(payload["text"]), payload["size"])

    def test_missing_404_dir_400(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.read_text("nope.txt")
        self.assertEqual(cm.exception.status, 404)
        (self.root / "D").mkdir()
        with self.assertRaises(FsError) as cm:
            self.fs.read_text("D")
        self.assertEqual(cm.exception.status, 400)


class CopyMoveTest(FsTestBase):
    def setUp(self) -> None:
        super().setUp()
        (self.root / "sub").mkdir()
        (self.root / "note.txt").write_text("原文", encoding="utf-8")

    def test_copy_file_keeps_source(self) -> None:
        made = self.fs.copy("note.txt", "sub")
        self.assertEqual(made["path"], "sub/note.txt")
        self.assertEqual(made["type"], "file")
        self.assertEqual((self.root / "sub" / "note.txt").read_text(encoding="utf-8"), "原文")
        self.assertTrue((self.root / "note.txt").exists())

    def test_copy_directory_recurses(self) -> None:
        (self.root / "box").mkdir()
        (self.root / "box" / "inner.txt").write_text("i", encoding="utf-8")
        made = self.fs.copy("box", "sub")
        self.assertEqual(made["type"], "dir")
        self.assertEqual((self.root / "sub" / "box" / "inner.txt").read_text(), "i")
        self.assertTrue((self.root / "box" / "inner.txt").exists())

    def test_copy_with_new_name(self) -> None:
        made = self.fs.copy("note.txt", "", "copy.txt")
        self.assertEqual(made["path"], "copy.txt")
        self.assertTrue((self.root / "copy.txt").exists())

    def test_copy_onto_itself_400(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.copy("note.txt", "")
        self.assertEqual(cm.exception.status, 400)

    def test_copy_clash_409(self) -> None:
        (self.root / "sub" / "note.txt").write_text("占位", encoding="utf-8")
        with self.assertRaises(FsError) as cm:
            self.fs.copy("note.txt", "sub")
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual((self.root / "sub" / "note.txt").read_text(encoding="utf-8"), "占位")

    def test_copy_missing_dest_404(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.copy("note.txt", "ghost")
        self.assertEqual(cm.exception.status, 404)

    def test_copy_missing_source_404(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.copy("nope.txt", "sub")
        self.assertEqual(cm.exception.status, 404)

    def test_dir_into_own_subtree_refused(self) -> None:
        (self.root / "outer").mkdir()
        (self.root / "outer" / "inner").mkdir()
        for verb in (self.fs.copy, self.fs.move):
            with self.assertRaises(FsError) as cm:
                verb("outer", "outer/inner")
            self.assertEqual(cm.exception.status, 400)

    def test_dir_into_itself_refused_400(self) -> None:
        # 机验抓到的洞（2026-09-27）：dest==source 也是「放进自己里面」，不得放行
        (self.root / "pack").mkdir()
        for verb in (self.fs.copy, self.fs.move):
            with self.assertRaises(FsError) as cm:
                verb("pack", "pack")
            self.assertEqual(cm.exception.status, 400)
        self.assertFalse((self.root / "pack" / "pack").exists())

    def test_copy_over_size_cap_413(self) -> None:
        (self.root / "big.bin").write_bytes(b"0" * 100)
        with mock.patch.object(files_fs, "_MAX_COPY_BYTES", 10):
            with self.assertRaises(FsError) as cm:
                self.fs.copy("big.bin", "sub")
        self.assertEqual(cm.exception.status, 413)
        self.assertFalse((self.root / "sub" / "big.bin").exists())

    def test_move_relocates_and_leaves_nothing(self) -> None:
        made = self.fs.move("note.txt", "sub")
        self.assertEqual(made["path"], "sub/note.txt")
        self.assertFalse((self.root / "note.txt").exists())
        self.assertEqual((self.root / "sub" / "note.txt").read_text(encoding="utf-8"), "原文")

    def test_move_root_refused_403(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.move("", "sub")
        self.assertEqual(cm.exception.status, 403)

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_copy_symlink_copies_the_link(self) -> None:
        (self.root / "link.txt").symlink_to(self.root / "note.txt")
        made = self.fs.copy("link.txt", "sub")
        target = self.root / "sub" / "link.txt"
        self.assertTrue(target.is_symlink())
        self.assertEqual(os.readlink(target), str(self.root / "note.txt"))
        self.assertTrue((self.root / "note.txt").exists())

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_move_symlink_moves_the_link_not_the_target(self) -> None:
        (self.root / "link.txt").symlink_to(self.root / "note.txt")
        self.fs.move("link.txt", "sub")
        self.assertFalse((self.root / "link.txt").exists())
        self.assertTrue((self.root / "sub" / "link.txt").is_symlink())
        self.assertTrue((self.root / "note.txt").exists())


class WriteTextTest(FsTestBase):
    def test_create_then_atomic_overwrite(self) -> None:
        made = self.fs.write_text("note.txt", "第一版", None)
        self.assertEqual(made["path"], "note.txt")
        self.assertEqual((self.root / "note.txt").read_bytes().decode("utf-8"), "第一版")
        time.sleep(0.05)      # Windows 粗粒度时钟：保证第二次写落在不同 mtime
        again = self.fs.write_text("note.txt", "第二版", made["mtime_ns"])
        self.assertEqual((self.root / "note.txt").read_bytes().decode("utf-8"), "第二版")
        self.assertNotEqual(again["mtime_ns"], made["mtime_ns"])

    def test_conflict_409_carries_current_mtime(self) -> None:
        made = self.fs.write_text("x.txt", "base", None)
        time.sleep(0.05)
        self.fs.write_text("x.txt", "elsewhere", made["mtime_ns"])
        with self.assertRaises(FsError) as cm:
            self.fs.write_text("x.txt", "stale", made["mtime_ns"])
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("current_mtime_ns", cm.exception.extra)

    def test_deleted_under_editor_409(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.write_text("gone.txt", "text", 12345)
        self.assertEqual(cm.exception.status, 409)

    def test_missing_base_on_existing_409(self) -> None:
        self.fs.write_text("y.txt", "one", None)
        with self.assertRaises(FsError) as cm:
            self.fs.write_text("y.txt", "two", None)
        self.assertEqual(cm.exception.status, 409)

    def test_root_write_forbidden(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.write_text("", "nope", None)
        self.assertEqual(cm.exception.status, 403)

    def test_missing_parent_404(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.write_text("nodir/z.txt", "x", None)
        self.assertEqual(cm.exception.status, 404)

    def test_oversize_413(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.write_text("s.txt", "x" * (4 * 1024 * 1024 + 1), None)
        self.assertEqual(cm.exception.status, 413)

    def test_failed_write_leaves_no_temp(self) -> None:
        made = self.fs.write_text("t.txt", "v1", None)
        with self.assertRaises(FsError):
            self.fs.write_text("t.txt", "v2", int(made["mtime_ns"]) + 7)
        strays = [p.name for p in self.root.iterdir() if p.name.startswith(".edesk-tmp")]
        self.assertEqual(strays, [])


class MkdirRenameDeleteTest(FsTestBase):
    def test_mkdir_and_collision(self) -> None:
        made = self.fs.mkdir("", "新目录")
        self.assertEqual(made["path"], "新目录")
        self.assertTrue((self.root / "新目录").is_dir())
        with self.assertRaises(FsError) as cm:
            self.fs.mkdir("", "新目录")
        self.assertEqual(cm.exception.status, 409)

    def test_mkdir_bad_names(self) -> None:
        for bad in ("", "a/b", "a\\b", "..", "x\x01"):
            with self.subTest(bad=repr(bad)), self.assertRaises(FsError) as cm:
                self.fs.mkdir("", bad)
            self.assertEqual(cm.exception.status, 400)

    def test_mkdir_missing_parent_404(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.mkdir("ghost", "in")
        self.assertEqual(cm.exception.status, 404)

    def test_rename_flow(self) -> None:
        self.fs.write_text("old.txt", "content", None)
        done = self.fs.rename("old.txt", "new.txt")
        self.assertEqual(done["path"], "new.txt")
        self.assertFalse((self.root / "old.txt").exists())
        same = self.fs.rename("new.txt", "new.txt")
        self.assertEqual(same["path"], "new.txt")

    def test_rename_collision_409_and_missing_404(self) -> None:
        self.fs.write_text("a.txt", "a", None)
        self.fs.write_text("b.txt", "b", None)
        with self.assertRaises(FsError) as cm:
            self.fs.rename("a.txt", "b.txt")
        self.assertEqual(cm.exception.status, 409)
        with self.assertRaises(FsError) as cm:
            self.fs.rename("ghost.txt", "x.txt")
        self.assertEqual(cm.exception.status, 404)

    def test_rename_root_forbidden(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.rename("", "sneaky")
        self.assertEqual(cm.exception.status, 403)

    def test_delete_file_dir_and_root(self) -> None:
        (self.root / "D").mkdir()
        (self.root / "D" / "f.txt").write_text("x")
        self.fs.delete("D/f.txt")
        gone = self.fs.delete("D")
        self.assertEqual(gone["deleted"], "D")
        self.assertFalse((self.root / "D").exists())
        with self.assertRaises(FsError) as cm:
            self.fs.delete("")
        self.assertEqual(cm.exception.status, 403)
        self.assertTrue(self.root.exists())

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_delete_symlink_unlinks_not_target(self) -> None:
        (self.root / "real.txt").write_text("keep")
        (self.root / "link.txt").symlink_to(self.root / "real.txt")
        self.fs.delete("link.txt")
        self.assertFalse(self.root.joinpath("link.txt").is_symlink())
        self.assertTrue((self.root / "real.txt").exists())

    def test_delete_missing_404(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.delete("ghost")
        self.assertEqual(cm.exception.status, 404)


class SearchTest(FsTestBase):
    """批十八③：全盘名称搜索（临时根隔离）——大小写不敏感、三重上限诚实回报。"""

    def setUp(self) -> None:
        super().setUp()
        (self.root / "Docs").mkdir()
        (self.root / "Docs" / "notes.txt").write_text("a")
        (self.root / "Docs" / "deep").mkdir()
        (self.root / "Docs" / "deep" / "NOTE.md").write_text("b")
        (self.root / ".cache").mkdir()
        (self.root / ".cache" / "notes.tmp").write_text("c")
        (self.root / "notes.txt").write_text("d")

    def test_case_insensitive_substring_shallowest_first(self) -> None:
        payload = self.fs.search("NOTE")
        self.assertEqual(payload["query"], "NOTE")
        self.assertEqual(payload["root"], "")
        self.assertFalse(payload["truncated"])
        paths = [r["path"] for r in payload["results"]]
        self.assertEqual(paths, ["notes.txt", "Docs/notes.txt", "Docs/deep/NOTE.md"])

    def test_rows_carry_type_kind_and_path(self) -> None:
        rows = {r["path"]: r for r in self.fs.search("note")["results"]}
        self.assertEqual(rows["Docs/notes.txt"]["type"], "file")
        self.assertEqual(rows["Docs/notes.txt"]["kind"], "text")
        self.assertEqual(rows["Docs/notes.txt"]["size"], 1)
        hit = self.fs.search("docs")["results"][0]
        self.assertEqual((hit["path"], hit["type"], hit["kind"]), ("Docs", "dir", "dir"))

    def test_hidden_excluded_unless_requested(self) -> None:
        paths = [r["path"] for r in self.fs.search("notes")["results"]]
        self.assertNotIn(".cache/notes.tmp", paths)
        paths = [r["path"] for r in
                 self.fs.search("notes", show_hidden=True)["results"]]
        self.assertIn(".cache/notes.tmp", paths)

    def test_rel_root_scopes_and_anchors_payload(self) -> None:
        payload = self.fs.search("note", rel_root="Docs")
        self.assertEqual(payload["root"], "Docs")
        self.assertEqual([r["path"] for r in payload["results"]],
                         ["Docs/notes.txt", "Docs/deep/NOTE.md"])
        with self.assertRaises(FsError) as cm:
            self.fs.search("x", rel_root="notes.txt")     # 起点不是目录
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(FsError) as cm:
            self.fs.search("x", rel_root="ghost")         # 起点不存在
        self.assertEqual(cm.exception.status, 404)

    def test_depth_cap_honest(self) -> None:
        with mock.patch.object(files_fs, "_MAX_SEARCH_DEPTH", 2):
            payload = self.fs.search("note")
        self.assertEqual([r["path"] for r in payload["results"]],
                         ["notes.txt", "Docs/notes.txt"])
        self.assertEqual(payload["depth_cap"], 2)
        self.assertFalse(payload["truncated"])   # 深度是口径，不是截断

    def test_result_cap_reports_truncated(self) -> None:
        with mock.patch.object(files_fs, "_MAX_SEARCH_RESULTS", 2):
            payload = self.fs.search("note")
        self.assertTrue(payload["truncated"])
        self.assertEqual(len(payload["results"]), 2)
        self.assertEqual(payload["result_cap"], 2)

    def test_needle_validation(self) -> None:
        for bad in ("", "   ", "a\x01b", "x" * 129):
            with self.subTest(bad=bad[:12]), self.assertRaises(FsError) as cm:
                self.fs.search(bad)
            self.assertEqual(cm.exception.status, 400)

    def test_needle_is_substring_never_path(self) -> None:
        # needle 只参与名称比对，绝不拼进路径：带 ../ 的搜索词零命中而非越界。
        payload = self.fs.search("../secret")
        self.assertEqual(payload["results"], [])
        payload = self.fs.search("Docs/deep")      # 名称里不可能有 /：同样零命中
        self.assertEqual(payload["results"], [])

    @unittest.skipUnless(HAS_SYMLINK, "本机无软链权限")
    def test_broken_symlink_and_no_walk_escape_via_symlink(self) -> None:
        (self.root / "dangling.txt").symlink_to(self.root / "ghost")
        # 链接目标必须真在文件面根外：setUp 的根就是临时目录本身，
        # 根内建目录会被搜索正当命中，量不出 walk 是否越链。
        outside_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(outside_tmp.cleanup)
        outside = Path(outside_tmp.name) / "outside"
        outside.mkdir()
        (self.root / "linkdir").symlink_to(outside)
        payload = self.fs.search("dan")
        self.assertEqual(payload["results"][0]["type"], "broken")
        paths = [r["path"] for r in self.fs.search("outside")["results"]]
        self.assertEqual(paths, [])              # walk 不进软链目录：链接外零命中
        with self.assertRaises(FsError) as cm:
            self.fs.search("x", rel_root="../outside")
        self.assertEqual(cm.exception.status, 403)


class DocxReadTest(FsTestBase):
    """批廿二⑥：read_docx 蒸馏合同（用户批复「做」）。

    只回结构化块 JSON，原始字节永不出盘（取回红线）；每个拒绝都是真拒绝：
    后缀/容器/部件/XML/两档体积守卫，全诚实报状态码，绝不演内容。"""

    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    DOC_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
 <w:body>
  <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
   <w:r><w:t>项目报告</w:t></w:r></w:p>
  <w:p><w:r><w:t xml:space="preserve">普通文字，</w:t></w:r>
   <w:r><w:rPr><w:b/><w:i/></w:rPr><w:t>粗斜</w:t></w:r>
   <w:r><w:rPr><w:strike/></w:rPr><w:t>删</w:t></w:r>
   <w:hyperlink r:id="rId1"><w:r><w:t>官网</w:t></w:r></w:hyperlink>
   <w:hyperlink r:id="rId2"><w:r><w:t>坏链</w:t></w:r></w:hyperlink>
   <w:drawing/><w:r><w:t>后文</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>条目一</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>条目二</w:t></w:r></w:p>
  <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>条目三</w:t></w:r></w:p>
  <w:tbl>
   <w:tr><w:tc><w:p><w:r><w:t>列A</w:t></w:r></w:p></w:tc>
       <w:tc><w:p><w:r><w:t>列B</w:t></w:r></w:p></w:tc></w:tr>
   <w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc>
       <w:tc><w:p><w:r><w:t>2</w:t></w:r></w:p></w:tc></w:tr>
  </w:tbl>
  <w:p><w:pPr><w:pStyle w:val="heading3"/></w:pPr><w:r><w:t>三级</w:t></w:r></w:p>
  <w:p><w:del><w:r><w:t>被删</w:t></w:r></w:del><w:r><w:t>留下</w:t></w:r></w:p>
 </w:body>
</w:document>"""
    RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com" TargetMode="External"/>
 <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="javascript:alert(1)" TargetMode="External"/>
</Relationships>"""

    def _make(self, name: str, doc_xml: bytes, rels: bytes | None = None) -> str:
        p = self.root / name
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("word/document.xml", doc_xml)
            if rels is not None:
                zf.writestr("word/_rels/document.xml.rels", rels)
        return name

    def test_block_contract_and_run_semantics(self) -> None:
        name = self._make("sample.docx", self.DOC_XML.encode(), self.RELS_XML.encode())
        out = self.fs.read_docx(name)
        self.assertEqual(out["kind"], "docx")
        self.assertEqual(out["path"], "sample.docx")
        self.assertIsInstance(out["mtime_ns"], str)
        self.assertFalse(out["truncated"])
        tags = [b["t"] for b in out["blocks"]]
        self.assertEqual(tags, ["h", "p", "ul", "table", "h", "p"])
        self.assertEqual(out["blocks"][0]["l"], 1)          # Heading1
        self.assertEqual(out["blocks"][4]["l"], 3)          # heading3（小写也认）
        runs = out["blocks"][1]["r"]
        self.assertIn({"s": "粗斜", "b": 1, "i": 1}, runs)   # b/i 组合同款 run
        self.assertTrue(any(r.get("a") == "https://example.com" for r in runs))
        self.assertFalse(any(str(r.get("a", "")).lower().startswith("javascript")
                             for r in runs))                 # 白名单外：保文字丢链接
        self.assertTrue(any(r.get("img") == 1 for r in runs))  # drawing → 占位
        self.assertEqual(len(out["blocks"][2]["items"]), 3)
        self.assertEqual(len(out["blocks"][3]["rows"]), 2)
        self.assertNotIn("被删", str(out["blocks"]))          # w:del 修订痕迹丢弃

    def test_rejects_non_docx_and_non_zip(self) -> None:
        (self.root / "plain.txt").write_text("hi")
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx("plain.txt")
        self.assertEqual(cm.exception.status, 415)           # 后缀门：只有 .docx 走预览
        (self.root / "fake.docx").write_bytes(b"not a zip at all")
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx("fake.docx")
        self.assertEqual(cm.exception.status, 415)

    def test_missing_part_and_broken_xml(self) -> None:
        with zipfile.ZipFile(self.root / "bare.docx", "w") as zf:
            zf.writestr("word/styles.xml", "<x/>")
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx("bare.docx")
        self.assertEqual(cm.exception.status, 415)           # 缺正文部件
        name = self._make("broken.docx", b"<w:document><unclosed>", None)
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx(name)
        self.assertEqual(cm.exception.status, 415)           # XML 损坏

    def test_size_guards_413(self) -> None:
        big = self.root / "big.docx"
        big.write_bytes(b"PK\x03\x04")
        with big.open("r+b") as fh:
            fh.truncate(files_fs._MAX_DOCX_BYTES + 1)
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx("big.docx")
        self.assertEqual(cm.exception.status, 413)
        # zip 炸弹：容器很小，但 document.xml 声明解压后 > 8 MiB
        name = self._make("bomb.docx", b" " * (files_fs._MAX_DOCX_XML_BYTES + 1))
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx(name)
        self.assertEqual(cm.exception.status, 413)

    def test_missing_file_404(self) -> None:
        with self.assertRaises(FsError) as cm:
            self.fs.read_docx("ghost.docx")
        self.assertEqual(cm.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
