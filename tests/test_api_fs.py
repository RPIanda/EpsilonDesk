"""/fs 文件面 L1 集成（批十三② / 批十六③）：会话门、全盘面口径、CSRF、审计。

红线对照：
- 2026-12-05 免登录：/fs 不再对没有会话的请求回 401（中间件就地铸一条本机管理员
  会话），读因此匿名可答；写仍然缺 CSRF 头 = 403，Origin 不对 = 403（见
  test_anonymous_reads_answer_and_writes_stay_guarded）；
- 面在 HTTP 层同样硬：.. 403、控制字符 400，绝不夹回也绝不 500（批二十：绝对路径已合法）；
- 写操作缺 CSRF 头 = 403（中间件免费给）；409 必须带 current_mtime_ns，
  编辑器才能给出「重新加载/强制覆盖」两个真选项；
- 每次成功写都落审计（fs.write/mkdir/rename/delete/copy/move），失败不演成功；
- 没有**通用**取回字节流的口子：/fs/raw 按红线拆除，访问即 404；唯一例外是
  /fs/media（Media 规范 §0.1/§4，2026-10-05 批复）——只放行音频白名单、
  五件套头钉死、无 Content-Disposition，415/416 拒付逐笔记 authz.denied。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from aiohttp import web  # noqa: F401
    from aiohttp.test_utils import TestClient, TestServer

    HAS_AIOHTTP = True
except ImportError:  # pragma: no cover
    HAS_AIOHTTP = False

from edesk.api import create_app
from edesk.audit import AuditLog, AuditSink
from edesk.auth import LoginGuard, MockAuthBackend
from edesk.backends.files_fs import FileSurface
from edesk.backends.metrics_mock import MockMetricsBackend
from edesk.backends.net_mock import MockNetBackend
from edesk.backends.ops_linux import OpsLinuxBackend
from edesk.config import default_config
from edesk.session import SessionManager

CSRF = "X-Edesk-CSRF"


class ListSink(AuditSink):
    def __init__(self) -> None:
        self.records: list = []

    def emit(self, record) -> None:
        self.records.append(record)


class FakeOpsRunner:
    async def runner(self, argv):
        return 0, "", ""

    @staticmethod
    def exists_fn(tool: str) -> bool:
        return True


@unittest.skipUnless(HAS_AIOHTTP, "pip install aiohttp (server extra) first")
class FsApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        (self.home / "hello.txt").write_bytes("你好 edesk\n".encode("utf-8"))
        (self.home / "blob.dat").write_bytes(b"\x00\x01\x02binary")
        (self.home / "sub").mkdir()
        (self.home / "sub" / "note.md").write_bytes(b"# note\n")
        # Media 规范 §4 夹具：一条真 16-bit/mono WAV（44 字节头 + 400 帧）
        with wave.open(str(self.home / "song.wav"), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(b"\x00\x01" * 400)
        self.song_size = (self.home / "song.wav").stat().st_size
        self.sink = ListSink()
        self.audit = AuditLog(self.sink).start()
        self.addCleanup(self.audit.stop)
        self.sessions = SessionManager.open(
            run_dir=Path(self.tmp.name) / "run",
            db_path=Path(self.tmp.name) / "sessions.sqlite",
        )
        self.addCleanup(self.sessions.close)
        self.guard = LoginGuard(Path(self.tmp.name) / "login.sqlite")
        self.addCleanup(self.guard.close)
        self.auth = MockAuthBackend({"operator": "pw-edesk"}, admins=("operator",))
        self.ops = OpsLinuxBackend(runner=FakeOpsRunner().runner,
                                   tool_exists_fn=FakeOpsRunner.exists_fn)
        self.config = default_config()

    def _app(self):
        return create_app(
            self.config, audit=self.audit, sessions=self.sessions, auth=self.auth,
            guard=self.guard, metrics=MockMetricsBackend(seed=7), net=MockNetBackend(),
            ops=self.ops, wifi=None, files_backend=FileSurface(root=self.home),
        )

    def _call(self, coro):
        return asyncio.run(coro)

    async def _login(self, client) -> str:
        resp = await client.post("/api/v1/login",
                                 json={"username": "operator", "password": "pw-edesk"})
        self.assertEqual(resp.status, 200, await resp.text())
        return (await resp.json())["csrf"]

    def _events(self, prefix: str) -> list[str]:
        return [r.event for r in self.sink.records if r.event.startswith(prefix)]

    # -- gates ---------------------------------------------------------------

    def test_anonymous_reads_answer_and_writes_stay_guarded(self) -> None:
        """2026-12-05 免登录改了读门，没改写门。

        原来这一条是 test_anonymous_refused_everywhere（没有会话＝401，读到文件名都
        不可能）。现在没有会话也会就地铸一条本机管理员会话，所以读答 200；写仍然
        要 CSRF 头，缺头＝403。这一条钉的是后半句：文件面的写门一秒没松。
        """
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                # 铸会话这件事对文件面也是同一条道：第一次读就把 cookie 写回来，
                # 后面每一读都复用同一条会话（判据必须问第一次，TestClient 会带 cookie）
                first = await client.get("/api/v1/fs/list")
                self.assertEqual(first.status, 200)
                self.assertTrue(any("edesk-sid=" in c
                                    for c in first.headers.getall("Set-Cookie", [])),
                                "免登录铸的会话没写回 cookie：每次读都要新铸一条")
                for verb, url in (("get", "/api/v1/fs/list"),
                                  ("get", "/api/v1/fs/search?q=note"),
                                  ("get", "/api/v1/fs/read?path=hello.txt"),
                                  ("get", "/api/v1/fs/media?path=song.wav")):
                    r = await getattr(client, verb)(url)
                    self.assertEqual(r.status, 200, url)
                for path in ("write", "mkdir", "rename", "delete", "copy", "move"):
                    r = await client.post(f"/api/v1/fs/{path}", json={"path": "hello.txt"})
                    self.assertEqual(r.status, 403, path)
        self._call(go())

    def test_raw_endpoint_is_gone(self) -> None:
        """**通用**字节流端点仍在红线之外：路由不在表上，落到静态兜底 = 404。
        （Media 规范 §0.1 批的只有音频这一个窄口子，见下方媒体用例。）"""
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/raw", params={"path": "hello.txt"})
                self.assertEqual(r.status, 404)
        self._call(go())

    def test_write_without_csrf_header_403(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.post("/api/v1/fs/write",
                                      json={"path": "n.txt", "text": "x"})
                self.assertEqual(r.status, 403)
                body = await r.json()
                self.assertFalse(body["ok"])
        self._call(go())

    # -- reads -----------------------------------------------------------------

    def test_list_read_happy_paths(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/list")
                self.assertEqual(r.status, 200)
                body = await r.json()
                names = [e["name"] for e in body["entries"]]
                self.assertEqual(names[:2], ["sub", "blob.dat"])  # dirs first
                self.assertFalse(body["truncated"])
                # 缺口 A 的三件套在 HTTP 层同样成立：全读通就不许报降级。
                self.assertFalse(body["degraded"])
                self.assertEqual(body["failed_entries"], 0)
                self.assertIsNone(body["failed_reason"])

                r = await client.get("/api/v1/fs/read", params={"path": "hello.txt"})
                self.assertEqual(r.status, 200)
                doc = await r.json()
                self.assertEqual(doc["text"], "你好 edesk\n")
                self.assertEqual(doc["kind"], "text")
                self.assertGreater(int(doc["mtime_ns"]), 0)
        self._call(go())

    def test_list_unreadable_dir_is_403_not_traceback(self) -> None:
        """缺口 A（HTTP 侧）：目录本身开不了 → 明确业务错误，不是 500 堆栈。

        夹具用替身而非真 chmod：Windows 开发机上 chmod 不落到 ACL，root 又绕过
        权限位，只有「开目录这一步抛 PermissionError」这个事实是跨平台稳定的。
        """
        from unittest import mock

        def boom(*_a, **_k):
            raise PermissionError(13, "拒绝访问")

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                with mock.patch("edesk.backends.files_fs.os.scandir", side_effect=boom):
                    r = await client.get("/api/v1/fs/list")
                self.assertEqual(r.status, 403)
                body = await r.json()
                self.assertFalse(body["ok"])
                self.assertIn("权限", body["error"])
        self._call(go())

    def test_read_binary_415_and_absence_404(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                r = await client.get("/api/v1/fs/read", params={"path": "blob.dat"})
                self.assertEqual(r.status, 415)
                r = await client.get("/api/v1/fs/read", params={"path": "ghost.txt"})
                self.assertEqual(r.status, 404)
                self.assertIsNotNone(csrf)
        self._call(go())

    def test_read_sniff_window_reaches_8kib(self) -> None:
        """`/fs/read` 的二进制嗅探必须读到 8 KiB 深处。

        真实病例：`/fs/media` 加文件头嗅探时新写了枚同名常量 `_SNIFF_BYTES = 16`，
        Python 逐行执行模块级赋值，于是把它上面那道 8 KiB 的门一并改成 16 字节——
        NUL 在第 17 字节之后的二进制文件会被当文本读出去。`blob.dat` 的 NUL 在首位，
        所以既有那条测不出这种换代。这里把钉子钉在「深位置的 NUL 仍然 415」。
        """
        (self.home / "deep_nul.txt").write_bytes(b"a" * 4096 + b"\x00" + b"b" * 64)

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/read", params={"path": "deep_nul.txt"})
                self.assertEqual(r.status, 415)
        self._call(go())

    def test_docx_distill_over_http(self) -> None:
        """批廿二⑥：/fs/docx 登录回结构化块 JSON——只回蒸馏结果，
        原始字节不出盘（取回红线），读侧不审计。"""
        wml = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        doc = (f'<?xml version="1.0"?><w:document xmlns:w="{wml}">'
               f'<w:body><w:p><w:r><w:t>hello docx</w:t></w:r></w:p></w:body>'
               f'</w:document>')
        with zipfile.ZipFile(self.home / "report.docx", "w") as zf:
            zf.writestr("word/document.xml", doc)

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/docx", params={"path": "report.docx"})
                self.assertEqual(r.status, 200)
                body = await r.json()
                self.assertEqual(body["kind"], "docx")
                self.assertEqual(body["blocks"], [{"t": "p", "r": [{"s": "hello docx"}]}])
                self.assertFalse(body["truncated"])
                r = await client.get("/api/v1/fs/docx", params={"path": "hello.txt"})
                self.assertEqual(r.status, 415)      # 非 .docx：后缀门在 HTTP 层同样硬
                self.assertEqual(self._events("fs."), [])
        self._call(go())

    def test_search_happy_empty_and_traversal(self) -> None:
        """批十八③：/fs/search 只读不审计——结果形状、空 q 400、越界 403 三口径。"""
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/search", params={"q": "NOTE"})
                self.assertEqual(r.status, 200, await r.text())
                body = await r.json()
                paths = [row["path"] for row in body["results"]]
                self.assertEqual(paths, ["sub/note.md"])
                self.assertEqual(body["query"], "NOTE")
                self.assertFalse(body["truncated"])
                self.assertGreater(body["depth_cap"], 0)

                r = await client.get("/api/v1/fs/search", params={"q": "  "})
                self.assertEqual(r.status, 400)
                r = await client.get("/api/v1/fs/search",
                                     params={"q": "x", "path": "../etc"})
                self.assertEqual(r.status, 403)
                await asyncio.sleep(0.3)
                self.assertEqual(self._events("fs."), [])   # 只读动词零审计
        self._call(go())

    # -- media（批卅Д① / Media 规范 §4）----------------------------------------

    def test_media_happy_stream_headers_and_quiet_audit(self) -> None:
        """全量出流：类型钉死、五个头全套、**没有** Content-Disposition（红线：
        这道口子只喂 <audio>，不生成下载入口）；成功读流既不落 fs.* 也不记账。"""
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/media", params={"path": "song.wav"})
                # 消息里别放 await r.text()：出流是二进制，解码断言本身会炸
                self.assertEqual(r.status, 200)
                raw = (self.home / "song.wav").read_bytes()
                self.assertEqual(await r.read(), raw)
                self.assertEqual(r.headers["Content-Type"], "audio/wav")
                self.assertEqual(r.headers["Accept-Ranges"], "bytes")
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(r.headers["Cache-Control"], "no-store")
                self.assertEqual(r.headers["Content-Length"], str(self.song_size))
                self.assertNotIn("Content-Disposition", r.headers)
                await asyncio.sleep(0.3)
                self.assertEqual(self._events("fs."), [])
                self.assertEqual(self._events("authz.denied"), [])
        self._call(go())

    def test_media_mime_table_is_fixed_not_platform_mimetypes(self) -> None:
        """答案只从 MEDIA_MIME 这张固定表里出，绝不查 mimetypes：同一文件在
        Windows 开发机与 WSL 目标机上必须答出同一个 audio/*（平台映射表是轮盘，
        而 <audio> 只认 audio 族）。每份夹具都带真容器头，因为放行还要过嗅探。"""
        cases = (("clip.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00", "audio/mpeg"),
                 ("clip.flac", b"fLaC\x00\x00\x00\x22", "audio/flac"),
                 ("clip.m4a", b"\x00\x00\x00\x20ftypM4A \x00\x00", "audio/mp4"),
                 ("clip.ogg", b"OggS\x00\x02\x00\x00\x00\x00\x00\x00", "audio/ogg"))
        for name, head, _ in cases:
            (self.home / name).write_bytes(head + b"\x00" * 32)

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                for name, _, mime in cases:
                    r = await client.get("/api/v1/fs/media", params={"path": name})
                    self.assertEqual(r.status, 200, name)
                    self.assertEqual(r.headers["Content-Type"], mime, name)
        self._call(go())

    def test_media_refuses_audio_ext_without_audio_header(self) -> None:
        """批册⑬：扩展名在 whitelist 里、文件头却不是任何已知音频容器 = 415。
        病根是用户机上的「电流声」：一首换后缀的 MIDI 喂给 MPEG 解码器不会报错，
        会响成一片噪声，所以字节流出口必须自己认出这是音频（不扫目录、不猜，
        只读前 16 字节）。MThd/空文件/全零都算「不是音频」。"""
        (self.home / "fake.mp3").write_bytes(b"MThd\x00\x00\x00\x06\x00\x01")
        (self.home / "zero.wav").write_bytes(b"\x00" * 64)
        (self.home / "empty.flac").write_bytes(b"")

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                for name in ("fake.mp3", "zero.wav", "empty.flac"):
                    r = await client.get("/api/v1/fs/media", params={"path": name})
                    self.assertEqual(r.status, 415, name)
                    body = await r.json()
                    self.assertFalse(body["ok"], name)
                    self.assertIn("文件头", body["error"], name)
                await asyncio.sleep(0.3)
                self.assertEqual(len(self._events("authz.denied")), 3)
                self.assertEqual(self._events("fs."), [])
        self._call(go())

    def test_media_header_wins_over_extension_when_both_are_audio(self) -> None:
        """容器头说了算：真 WAV 改名 .mp3 时答 audio/wav 而不是拒付——扩展名只能
        证明「不在 whitelist 外」，不能证明字节是假的；把它当假音频拒了就是撒谎。"""
        (self.home / "renamed.mp3").write_bytes(
            (self.home / "song.wav").read_bytes())

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/media", params={"path": "renamed.mp3"})
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers["Content-Type"], "audio/wav")
        self._call(go())


    def test_media_refuses_non_audio_and_books_it(self) -> None:
        """白名单外 = 415 且逐笔落 authz.denied：同源 HTML/JS/SVG 挂着文件 URL
        就是把一个读端点变成脚本执行，所以只有白名单，没有别的放行。"""
        names = ("page.html", "app.js", "tool.py", "notes.txt", "pic.svg")
        for name in names:
            (self.home / name).write_bytes(b"<script>alert(1)</script>")

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                for name in names:
                    r = await client.get("/api/v1/fs/media", params={"path": name})
                    self.assertEqual(r.status, 415, name)
                    self.assertFalse((await r.json())["ok"])
                await asyncio.sleep(0.3)
                self.assertEqual(len(self._events("authz.denied")), len(names))
                self.assertEqual(self._events("fs."), [])
        self._call(go())

    def test_media_absence_directory_and_traversal(self) -> None:
        """缺席 404 / 目录 400 / 越界 403。目录那条量的是判定顺序：
        ``track.wav`` 是**目录**也要答 400，不能因为后缀在 stat 之前抢答 415。"""
        (self.home / "track.wav").mkdir()

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/media", params={"path": "ghost.wav"})
                self.assertEqual(r.status, 404)
                r = await client.get("/api/v1/fs/media", params={"path": "track.wav"})
                self.assertEqual(r.status, 400)
                r = await client.get("/api/v1/fs/media", params={"path": "../etc/passwd"})
                self.assertEqual(r.status, 403)
        self._call(go())

    def test_media_range_206_clamp_and_416(self) -> None:
        """Range 自解析（不用 FileResponse，否则 416 生在框架内部记不了账）：
        半程 206、纯后缀 206、终点超尾按 RFC 夹住、越界 416 带真实总长、
        多段拒付（不出 multipart/byteranges）、语法不通按 RFC 忽略回全量。"""
        size = self.song_size

        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)

                async def fetch(range_header):
                    hdr = {} if range_header is None else {"Range": range_header}
                    r = await client.get("/api/v1/fs/media",
                                         params={"path": "song.wav"}, headers=hdr)
                    return r, await r.read()

                r, body = await fetch(f"bytes=0-{size // 2 - 1}")
                self.assertEqual(r.status, 206)
                self.assertEqual(r.headers["Content-Range"],
                                 f"bytes 0-{size // 2 - 1}/{size}")
                self.assertEqual(len(body), size // 2)
                self.assertEqual(r.headers["Content-Length"], str(size // 2))

                r, body = await fetch("bytes=-64")
                self.assertEqual(r.status, 206)
                self.assertEqual(r.headers["Content-Range"],
                                 f"bytes {size - 64}-{size - 1}/{size}")
                self.assertEqual(len(body), 64)

                r, body = await fetch(f"bytes={size - 10}-99999")
                self.assertEqual(r.status, 206)          # 超尾夹住，不是 416
                self.assertEqual(len(body), 10)

                r, _ = await fetch(f"bytes={size + 100}-{size + 900}")
                self.assertEqual(r.status, 416)
                self.assertEqual(r.headers["Content-Range"], f"bytes */{size}")
                self.assertEqual(r.headers["Accept-Ranges"], "bytes")

                r, _ = await fetch("bytes=0-9,20-29")
                self.assertEqual(r.status, 416)          # 多段不受理

                r, body = await fetch("bytes=abc")
                self.assertEqual(r.status, 200)          # 读不懂就整发（RFC）
                self.assertEqual(len(body), size)

                r, _ = await fetch(None)
                self.assertEqual(r.status, 200)

                await asyncio.sleep(0.3)
                self.assertEqual(len(self._events("authz.denied")), 2)   # 两次 416
                self.assertEqual(self._events("fs."), [])
        self._call(go())

    def test_traversal_and_control_chars_over_http(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                r = await client.get("/api/v1/fs/list", params={"path": "../etc"})
                self.assertEqual(r.status, 403)
                # 批二十拆沙箱：前导 "/" 合法，只是锚定在面根——此处即临时根下
                # 不存在的路径，诚实 404（生产面上 /etc/passwd 就是真读）。
                r = await client.get("/api/v1/fs/read", params={"path": "/etc/passwd"})
                self.assertEqual(r.status, 404)
                r = await client.get("/api/v1/fs/list", params={"path": "a\x01b"})
                self.assertEqual(r.status, 400)
        self._call(go())

    # -- writes + audit ----------------------------------------------------------

    def test_write_mkdir_rename_delete_flow_and_audit(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                hdr = {CSRF: csrf}

                r = await client.post("/api/v1/fs/write", json={
                    "path": "notes/todo.txt", "text": "first\n"}, headers=hdr)
                self.assertEqual(r.status, 404, await r.text())   # 面不代建父目录
                self.assertEqual((await r.json())["ok"], False)

                r = await client.post("/api/v1/fs/mkdir",
                                      json={"path": "", "name": "notes"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())
                r = await client.post("/api/v1/fs/mkdir",
                                      json={"path": "", "name": "notes"}, headers=hdr)
                self.assertEqual(r.status, 409)

                r = await client.post("/api/v1/fs/write", json={
                    "path": "notes/todo.txt", "text": "first\n"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())
                made = await r.json()

                r = await client.post("/api/v1/fs/rename", json={
                    "path": "notes/todo.txt", "new_name": "done.txt"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())

                r = await client.post("/api/v1/fs/delete", json={
                    "path": "notes/done.txt"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())

                self.assertFalse((self.home / "notes" / "todo.txt").exists())
                await asyncio.sleep(0.3)   # 审计走 worker 队列
                for ev in ("fs.write", "fs.mkdir", "fs.rename", "fs.delete"):
                    self.assertIn(ev, self._events("fs."), ev)
                written = [rec for rec in self.sink.records if rec.event == "fs.write"]
                self.assertEqual(written[0].actor, "operator")
                self.assertEqual(written[0].resource, "notes/todo.txt")
                self.assertGreater(made["size"], 0)
        self._call(go())

    def test_write_conflict_409_with_current_mtime(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                hdr = {CSRF: csrf}
                r = await client.post("/api/v1/fs/write", json={
                    "path": "conf.txt", "text": "v1"}, headers=hdr)
                self.assertEqual(r.status, 200)
                base = (await r.json())["mtime_ns"]
                await asyncio.sleep(0.05)   # Windows 粗粒度时钟
                r = await client.post("/api/v1/fs/write", json={
                    "path": "conf.txt", "text": "v2"}, headers=hdr)
                self.assertEqual(r.status, 409)
                body = await r.json()
                self.assertIn("current_mtime_ns", body)
                fresh = body["current_mtime_ns"]
                r = await client.post("/api/v1/fs/write", json={
                    "path": "conf.txt", "text": "v3", "base_mtime_ns": fresh}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())
                self.assertEqual((self.home / "conf.txt").read_bytes(), b"v3")
        self._call(go())

    def test_delete_root_and_traversal_refused(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                hdr = {CSRF: csrf}
                r = await client.post("/api/v1/fs/delete", json={"path": ""}, headers=hdr)
                self.assertEqual(r.status, 403)
                r = await client.post("/api/v1/fs/delete",
                                      json={"path": "../out"}, headers=hdr)
                self.assertEqual(r.status, 403)
                self.assertTrue(self.home.exists())
        self._call(go())

    def test_copy_and_move_flow_and_audit(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                csrf = await self._login(client)
                hdr = {CSRF: csrf}

                r = await client.post("/api/v1/fs/copy", json={
                    "path": "hello.txt", "dest": "sub"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())
                made = await r.json()
                self.assertEqual(made["path"], "sub/hello.txt")
                self.assertTrue((self.home / "hello.txt").exists())
                self.assertEqual((self.home / "sub" / "hello.txt").read_bytes(),
                                 "你好 edesk\n".encode("utf-8"))

                # 同名撞车：409 真话，不自动改名
                r = await client.post("/api/v1/fs/copy", json={
                    "path": "hello.txt", "dest": "sub"}, headers=hdr)
                self.assertEqual(r.status, 409)

                # 指定目标名
                r = await client.post("/api/v1/fs/copy", json={
                    "path": "hello.txt", "dest": "sub", "name": "again.txt"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())
                r = await client.post("/api/v1/fs/copy", json={
                    "path": "hello.txt", "dest": "sub", "name": "third.txt"}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())

                # 剪切 = 粘贴走 move：源消失
                r = await client.post("/api/v1/fs/move", json={
                    "path": "sub/again.txt", "dest": ""}, headers=hdr)
                self.assertEqual(r.status, 200, await r.text())
                moved = await r.json()
                self.assertEqual(moved["path"], "again.txt")
                self.assertFalse((self.home / "sub" / "again.txt").exists())

                # 越界与落点缺失在 HTTP 层同样硬
                r = await client.post("/api/v1/fs/move", json={
                    "path": "hello.txt", "dest": "../outside"}, headers=hdr)
                self.assertEqual(r.status, 403)
                r = await client.post("/api/v1/fs/copy", json={
                    "path": "hello.txt", "dest": "ghost"}, headers=hdr)
                self.assertEqual(r.status, 404)
                r = await client.post("/api/v1/fs/copy", json={
                    "path": "hello.txt"}, headers=hdr)                # dest 缺省 = HOME
                self.assertEqual(r.status, 400)                       # 原地不动

                await asyncio.sleep(0.3)
                events = self._events("fs.")
                # 只记成功：3 次 copy 成功 / 1 次 move 成功，409/403/404/400 四次失败不入账
                self.assertEqual(events.count("fs.copy"), 3, events)
                self.assertEqual(events.count("fs.move"), 1, events)
                self.assertEqual(events.count("fs.write"), 0, events)
                copies = [rec for rec in self.sink.records if rec.event == "fs.copy"]
                self.assertEqual(copies[0].actor, "operator")
                self.assertEqual(copies[0].resource, "hello.txt")
                self.assertEqual(copies[0].detail["to"], "sub/hello.txt")
                self.assertEqual(copies[-1].detail["to"], "sub/third.txt")
        self._call(go())

    def test_copy_without_csrf_header_403(self) -> None:
        async def go():
            async with TestClient(TestServer(self._app())) as client:
                await self._login(client)
                for path in ("copy", "move"):
                    r = await client.post(f"/api/v1/fs/{path}",
                                          json={"path": "hello.txt", "dest": "sub"})
                    self.assertEqual(r.status, 403, path)
        self._call(go())


if __name__ == "__main__":
    unittest.main()
