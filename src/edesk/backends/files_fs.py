"""Whole-disk file surface for the Files app (batch 13; jail removed 2026-09-30).

Contract notes (the Files surface design contract,
amended by the user: the project IS a desktop, so Files sees the whole disk
just like a native file manager — the HOME jail is gone):

- Paths anchor at the surface root, which defaults to the filesystem root
  ("/"; on Windows the current drive). A leading "/" is accepted and simply
  anchors; "~" / "~/..." expands to the service user's home. ``..`` segments,
  NUL and control characters are still refused *before* any syscall — not as
  a sandbox, but because the path model never gives them a meaning;
- A custom ``root`` (tests use a temp dir) still gets the realpath check, so
  the mechanism that keeps a jailed surface hermetic survives its removal
  from production;
- Absence is honest: 404 for missing, 403 for unreadable-by-OS-permissions,
  415 for binary-under-read. Nothing here ever fabricates content;
- A listing is honest too: one entry that cannot be statted (permission,
  dangling symlink, special file, raced delete) never sinks the whole
  listing, and a directory stream that dies mid-iteration never voids the
  names already in hand. The degrade is *reported*, not swallowed --
  ``degraded`` / ``failed_entries`` / ``failed_reason`` say so, and an
  unreadable directory answers a business error instead of a 500 traceback;
- Writes are atomic (temp file in the same directory + ``os.replace``) and
  guarded by an optimistic ``base_mtime_ns`` lock: conflicts answer 409 with
  the current mtime so the editor can offer two *real* choices.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import sqlite3
import time
import zipfile
import xml.etree.ElementTree as ET
from logging import getLogger
from pathlib import Path
from typing import Any

from .fs_index import IndexUnavailable, live_dir_fingerprint, norm

__all__ = ["FsError", "FileSurface"]

log = getLogger("edesk.backends.files_fs")

_MAX_REL_BYTES = 1024
_MAX_NAME_BYTES = 255
#: 首屏/单页条目上限。2026-11-13 实测拍板的混合方案：
#: 「丁（抬上限）管小目录 + 戊（游标分页）管大目录」的混合方案，这里落丁的那半：
#: 2000 → 5000 覆盖绝大多数真实目录；超过 5000 的目录走 `offset/cursor` 续拉，
#: 而不是把上限继续抬高（20000 条实测 357.6 ms / 2 MB / RSS +21.4 MB，且极差
#: 201–785 ms 不稳）。同一份探针的实测斜率：每 +1000 条 ≈ +15.3 ms。
#: **默认不带分页参数时行为与抬上限之前逐字一致**（第 0 页、`truncated` 照旧）。
_MAX_ENTRIES = 5000
#: 单页上限（`limit` 查询参数的天花板）：一页最多 5000，与首屏同值。
_MAX_PAGE_LIMIT = 5000
#: 一次目录列举最多看多少个名字（比页大 10 倍）：`total`/游标要的是真数，
#: 但绝不无界——到顶就如实 `scanned_capped=True`，绝不说「一共就这些」。
_MAX_LIST_SCAN = 50000
_MAX_READ_BYTES = 1 * 1024 * 1024          # editor gate: 1 MiB of text
_MAX_COPY_BYTES = 200 * 1024 * 1024        # design §4.3: refuse a 200 MiB copy
_SNIFF_BYTES = 8192
_MAX_SEARCH_RESULTS = 200                  # batch 18: Files full-home search
_MAX_SEARCH_DEPTH = 8
_MAX_SEARCH_SCANNED = 20000                # bound the walk even when nothing hits
_MAX_DOCX_BYTES = 16 * 1024 * 1024         # batch 22: docx zip on disk
_MAX_DOCX_XML_BYTES = 8 * 1024 * 1024      # decompressed document.xml (zip-bomb guard)
_MAX_DOCX_BLOCKS = 4000

#: OOXML namespaces (ECMA-376); only the handful of tags we actually render.
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
_DOCX_SAFE_HREF = re.compile(r"^(https?:|mailto:)", re.IGNORECASE)

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_BAD_NAME_CHARS = re.compile(r"[/\\\x00-\x1f\x7f]")

#: Extension whitelist for the *listing* hint only. Unknown extensions come
#: back as ``other`` and the viewer decides by sniffing on open -- the list
#: never claims "binary" for something it did not look at.
TEXT_EXTS = frozenset({
    "txt", "md", "markdown", "rst", "log", "csv", "tsv", "json", "jsonc",
    "yaml", "yml", "toml", "ini", "cfg", "conf", "service", "timer",
    "py", "js", "mjs", "ts", "tsx", "css", "scss", "html", "htm", "xml",
    "sh", "bash", "zsh", "fish", "c", "h", "cpp", "hpp", "go", "rs", "java",
    "kt", "rb", "pl", "php", "lua", "sql", "r", "m", "swift", "zig", "mbt",
    "vim", "el", "lisp", "tex", "bib", "org", "properties", "env", "gitignore",
    "editorconfig", "dockerignore", "desktop", "manifest", "lock",
})
TEXT_NAMES = frozenset({
    "readme", "makefile", "dockerfile", "license", "copying", "authors",
    "contributors", "changelog", "notice", "todo", "notes", "passwd", "hosts",
})
IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "avif", "tiff"})

#: 列表用的类型提示补齐表（2026-11-13 用户投诉「点视频，详情面板类型不知道」）。
#: 纪律与 TEXT_EXTS 同一条：只按尾缀查这张**固定表**，不嗅探内容、不查
#: ``mimetypes``（平台映射表在 Windows 开发机与 WSL 目标机上会给出两种答案）；
#: 表里没有的仍答 ``other``，绝不因为「看着像」就报名字。
#: ``code`` 抢在 TEXT_EXTS 之前答：源码件说「代码」比说「文本」准，而
#: ``text`` 这一档的既有答案（txt/md/json/...）逐字不变。
EXT_KIND: dict[str, str] = {
    "mp4": "video", "mkv": "video", "avi": "video", "mov": "video",
    "webm": "video", "flv": "video", "wmv": "video", "m4v": "video",
    "mpg": "video", "mpeg": "video", "3gp": "video",
    "mp3": "audio", "flac": "audio", "wav": "audio", "ogg": "audio",
    "oga": "audio", "m4a": "audio", "aac": "audio", "opus": "audio",
    "wma": "audio", "aiff": "audio", "mid": "audio", "midi": "audio",
    "zip": "archive", "tar": "archive", "gz": "archive", "tgz": "archive",
    "bz2": "archive", "xz": "archive", "7z": "archive", "rar": "archive",
    "zst": "archive", "iso": "archive",
    "pdf": "pdf",
    "doc": "doc", "docx": "doc", "odt": "doc", "rtf": "doc", "epub": "doc",
    "xls": "sheet", "xlsx": "sheet", "ods": "sheet",
    "py": "code", "js": "code", "mjs": "code", "ts": "code", "tsx": "code",
    "jsx": "code", "c": "code", "h": "code", "cpp": "code", "hpp": "code",
    "go": "code", "rs": "code", "java": "code", "kt": "code", "rb": "code",
    "php": "code", "lua": "code", "sql": "code", "swift": "code",
    "zig": "code", "mbt": "code", "sh": "code", "bash": "code",
    "css": "code", "scss": "code", "html": "code", "htm": "code", "xml": "code",
}

#: ``GET /fs/media`` 白名单（Media 规范 §4）。答案只从这张固定表里出，绝不查
#: ``mimetypes``：平台映射表是轮盘（本机 /etc/mime.types 与 Windows 注册表不同），
#: 同一个文件必须从 Windows 开发机与 WSL 目标机上答出同一个类型，``<audio>`` 才认。
#: 表只决定「答什么 mime」，不决定「放不放行」——放行还要过 :func:`sniff_audio`。
MEDIA_MIME = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "oga": "audio/ogg",
    "flac": "audio/flac",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
}

#: :func:`sniff_audio` 读的字节数。最远的判据是 ISO-BMFF 的 ``ftyp``（第 4~8 字
#: 节）；16 字节够全部容器判据，且一次读满不会因短读误判。
#: **名字必须带 MEDIA_**：模块早就有一枚 `_SNIFF_BYTES = 8192`（`:40`，`/fs/read`
#: 的二进制嗅探用它），同名重定义会把那道门从 8 KiB 悄悄缩成 16 字节。
_MEDIA_SNIFF_BYTES = 16


def sniff_audio(head: bytes, suffix: str) -> str | None:
    """Which audio container do the first bytes prove? ``None`` = none.

    只认容器头，不解码、不猜码率、不修文件。命中的容器名可能与扩展名不同（真
    MPEG 流挂在 ``.ogg`` 上就答 ``ogg``/``mp3`` 之争由下面的兜底决定）：以文件头
    为准是诚实的，因为要出声的是这些字节，不是这个名字。

    ``suffix`` 只用来拆一处无法分辨的平局：MPEG 音频帧同步字（``0xFF 0xEx``）对
    MP3 和裸 ADTS/AAC 长得一样，谁的扩展名在场上就认谁，都不在场上时按 ``mp3``
    （GStreamer 对 ``audio/mpeg`` 的宽容度最高）。
    """
    if head.startswith(b"ID3"):
        return "mp3"
    if head.startswith(b"OggS"):
        return suffix if suffix in ("ogg", "oga", "flac") else "ogg"
    if head.startswith(b"fLaC"):
        return "flac"
    if head[:4].upper() == b"RIFF" and head[8:12].upper() == b"WAVE":
        return "wav"
    if head[4:8] == b"ftyp":
        return "m4a"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return suffix if suffix in ("mp3", "aac") else "mp3"
    return None


class FsError(Exception):
    """File-surface failure carrying the HTTP status the route should answer."""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.extra = extra


def _clean_rel(rel: str) -> list[str]:
    """Validate a surface-relative path; return its segments (never empty).

    A leading "/" is allowed (it just anchors at the surface root); ``..``
    stays refused because the path model gives it no meaning, not as a
    sandbox — the default surface root is the whole disk anyway."""
    if not isinstance(rel, str) or len(rel.encode("utf-8", "surrogatepass")) > _MAX_REL_BYTES:
        raise FsError(400, "path must be a string within 1024 bytes")
    if _CONTROL_RE.search(rel):
        raise FsError(400, "path must not contain control characters")
    segs: list[str] = []
    for seg in rel.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise FsError(403, "path traversal is refused")
        if len(seg.encode("utf-8", "surrogatepass")) > _MAX_NAME_BYTES or "\\" in seg:
            raise FsError(400, "invalid path segment")
        segs.append(seg)
    return segs


def _clean_name(name: str, *, what: str = "name") -> str:
    if not isinstance(name, str) or not name:
        raise FsError(400, f"{what} must be a non-empty string")
    if len(name.encode("utf-8", "surrogatepass")) > _MAX_NAME_BYTES:
        raise FsError(400, f"{what} is too long")
    if _BAD_NAME_CHARS.search(name) or name in (".", ".."):
        raise FsError(400, f"invalid {what}")
    return name


def _name_matches(name: str, low: str, match: str, *, path_low: str = "") -> bool:
    """三档匹配（P1）：``name`` 子串、``prefix`` 前缀、``path`` 全路径子串。

    遍历降级路径与索引路径共用这一个判据，两条路必须答出同一批命中，否则
    「冷的那次」和「热的那次」会给用户两种结果。"""
    folded = name.lower()
    if match == "prefix":
        return folded.startswith(low)
    if match == "path":
        return low in folded or low in (path_low or folded)
    return low in folded


def _kind_of(p: Path) -> str:
    ext = p.suffix.lower().lstrip(".")
    if ext == "svg":
        return "image"                       # browsers render it; also text-editable
    if ext in IMAGE_EXTS:
        return "image"
    hint = EXT_KIND.get(ext)
    if hint:
        return hint
    if ext in TEXT_EXTS or p.name.lower() in TEXT_NAMES:
        return "text"
    return "other"


def _name_digest(pairs: list[tuple[str, bool]]) -> str:
    """**名字集摘要**（游标绑的东西，规格 §4.3「差量」层的服务端一侧）。

    只喂「有哪些名字 + 各自是不是目录」，**不喂大小与时间**：改名/增删会换摘要，
    而写内容不会——写内容那条路归 :mod:`edesk.backends.watch` 的 delta 帧
    与 ``fs_index.fingerprint_from_rows`` 管，两边口径一致（内容摘要同样是
    名字 + 类型 + 大小 + mtime 的聚合，而不是逐文件哈希）。

    排序后再哈希，让摘要与 ``pairs`` 的次序无关：同一份内容，翻第 0 页和第 3 页
    必须拿到同一个摘要，否则游标自己就成了不稳定源。
    ``surrogatepass``：Windows 上 ``os.scandir`` 会用代理位表示非法字节名，
    默认 utf-8 编码会在这些名字上抛 UnicodeEncodeError——一行脏名字不许把整个
    目录的列举打倒。
    """
    h = hashlib.sha1()
    for name, is_dir in sorted(pairs):
        h.update(name.encode("utf-8", "surrogatepass"))
        h.update(b"\x01" if is_dir else b"\x00")
    return h.hexdigest()[:16]


def _is_symlink(entry: Any) -> bool:
    """这一项是不是符号链接。

    为什么绕一层 ``getattr`` 而不是直接调：``list_dir`` 也吃测试注入的假目录项
    （``tests/test_files_fs.py:47`` 的 ``_LockedEntry`` 只有 ``name/is_dir/stat``），
    那种夹具本来是来测「元数据读不出的降级」的，缺一个方法就该照旧降级成
    「不是软链」，而不是抛 ``AttributeError`` 把整个目录列举打倒。
    """
    probe = getattr(entry, "is_symlink", None)
    if not callable(probe):
        return False
    try:
        return bool(probe())
    except OSError:
        return False


def _readlink_text(entry: Any) -> str:
    """链接指向的原始目标串；拿不到给空串（``getattr`` 的理由同 :func:`_is_symlink`）。

    不绝对化、不 ``realpath``：面板要讲的是「这个名字指向哪儿」，把 ``../`` 折成
    绝对路径等于替用户撒了个谎，而且断链会被 realpath 直接判死。
    """
    path = getattr(entry, "path", None)
    if not isinstance(path, str) or not path:
        return ""
    try:
        return os.readlink(path)
    except OSError:
        return ""


class _DirChild:
    """按名字重建的目录项替身（只在**没有** dirent 可用时用，例如改名后回读）。

    ``list_dir`` 的第二趟不用它——那里直接复用第一趟的 ``DirEntry``，因为
    元数据缓存随目录流一起失效。这张替身留给「手里只有名字」的调用方，
    ``stat``/``is_dir`` 现扫 ``parent/name``，形状与 ``os.DirEntry`` 一致。
    """

    __slots__ = ("name", "_path")

    def __init__(self, parent: Path, name: str) -> None:
        self.name = name
        self._path = os.path.join(str(parent), name)

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        st = os.stat(self._path, follow_symlinks=follow_symlinks)
        return st.st_mode & 0o170000 == 0o040000

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        return os.stat(self._path, follow_symlinks=follow_symlinks)


# -- docx distillers (batch 22): OOXML subtree -> structured run/block lists --

def _docx_bool_fmt(rpr: ET.Element | None) -> dict[str, int]:
    fmt: dict[str, int] = {}
    if rpr is None:
        return fmt
    for tag, key in (("b", "b"), ("i", "i"), ("strike", "k")):
        el = rpr.find(_W + tag)
        if el is not None and el.get(_W + "val") not in ("0", "false", "none"):
            fmt[key] = 1
    return fmt


def _docx_walk(node: ET.Element, rels: dict[str, str],
               fmt: dict[str, Any], out: list[dict[str, Any]]) -> None:
    """Collect runs from an element's subtree, in document order. Unknown
    wrappers (smart tags, revisions' <ins>, ...) are descended through;
    deletions vanish; drawings become an honest image placeholder."""
    for child in node:
        tag = child.tag
        if tag == _W + "r":
            rfmt: dict[str, Any] = {**fmt, **_docx_bool_fmt(child.find(_W + "rPr"))}
            for rc in child:
                if rc.tag == _W + "t":
                    if rc.text:
                        out.append({"s": rc.text, **rfmt})
                elif rc.tag == _W + "tab":
                    out.append({"s": "\t", **rfmt})
                elif rc.tag == _W + "br":
                    out.append({"s": "\n", **rfmt})
        elif tag == _W + "hyperlink":
            target = rels.get(child.get(_R + "id", ""))
            nfmt = dict(fmt)
            if target and _DOCX_SAFE_HREF.match(target):
                nfmt["a"] = target           # off-whitelist: keep text, drop link
            _docx_walk(child, rels, nfmt, out)
        elif tag in (_W + "drawing", _W + "pict"):
            out.append({"img": 1})
        elif tag == _W + "del":
            continue
        else:
            _docx_walk(child, rels, fmt, out)


def _docx_runs(elem: ET.Element, rels: dict[str, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    _docx_walk(elem, rels, {}, out)
    merged: list[dict[str, Any]] = []
    for run in out:
        prev = merged[-1] if merged else None
        if prev is not None and "s" in prev and "s" in run \
                and {k: v for k, v in prev.items() if k != "s"} == {k: v for k, v in run.items() if k != "s"}:
            merged[-1] = {**prev, "s": prev["s"] + run["s"]}
        else:
            merged.append(dict(run))
    return merged


_HEADING_RE = re.compile(r"^(?:Heading|heading)([1-6])$")


def _docx_para(p: ET.Element, rels: dict[str, str]) -> tuple[int, bool, list, str]:
    ppr = p.find(_W + "pPr")
    style, is_list = "", False
    if ppr is not None:
        st = ppr.find(_W + "pStyle")
        if st is not None:
            style = st.get(_W + "val", "")
        is_list = ppr.find(_W + "numPr") is not None
    m = _HEADING_RE.match(style)
    level = int(m.group(1)) if m else (1 if style.lower() == "title" else 0)
    runs = _docx_runs(p, rels)
    text = "".join(r.get("s", "") for r in runs if "s" in r)
    return level, is_list, runs, text


def _docx_blocks(body: ET.Element, rels: dict[str, str]) -> tuple[list, bool]:
    blocks: list[dict[str, Any]] = []
    pending_list: dict[str, Any] | None = None
    truncated = False
    for child in body:
        if len(blocks) >= _MAX_DOCX_BLOCKS:
            truncated = True
            break
        tag = child.tag
        if tag == _W + "p":
            level, is_list, runs, text = _docx_para(child, rels)
            if is_list and text.strip():
                if pending_list is None:
                    pending_list = {"t": "ul", "items": []}
                    blocks.append(pending_list)
                pending_list["items"].append(runs)
                continue
            pending_list = None
            if text.strip():
                blocks.append({"t": "h", "l": level, "r": runs} if level else {"t": "p", "r": runs})
        elif tag == _W + "tbl":
            pending_list = None
            rows: list[list[list]] = []
            for tr in child.findall(_W + "tr"):
                cells = []
                for tc in tr.findall(_W + "tc"):
                    cell: list[dict[str, Any]] = []
                    first = True
                    for p in tc.findall(_W + "p"):
                        _, _, runs, text = _docx_para(p, rels)
                        if text.strip():
                            if cell and not first:
                                cell.append({"s": "\n"})
                            cell.extend(runs)
                        first = False
                    cells.append(cell)
                rows.append(cells)
            if rows:
                blocks.append({"t": "table", "rows": rows})
        # sectPr / bookmarks / everything else: honestly ignored
    return blocks, truncated


_DRIVE_RE = re.compile(r"^([A-Za-z]:)([/\\].*)?$")


class FileSurface:
    """A file surface anchored at a root (production: the whole disk).

    ``root=None`` -> filesystem root ("/", or the current drive on Windows):
    the desktop Files app sees everything, exactly like a native one. Tests
    pass a temp dir and keep the old realpath containment for free."""

    def __init__(self, root: Path | str | None = None) -> None:
        base = Path(root) if root is not None else Path("/")
        self.root = base.resolve(strict=False)
        self.display = str(base)
        self.home = Path.home().resolve(strict=False)
        # 家目录在根内才算数（测试用临时根时 ~ 诚实报「无法展开」，跨平台一致）
        if self.home == self.root or self.home.is_relative_to(self.root):
            self.home_rel = self.display_rel(self.home)
        else:
            self.home_rel = ""

    # -- resolution ----------------------------------------------------------

    def resolve(self, rel: str, *, lexical_tail: bool = False) -> Path:
        """rel (surface-relative, ``~`` allowed) -> validated absolute Path.

        ``lexical_tail=True`` leaves the final segment un-resolved so a
        symlink node stays a link: delete/copy/move/rename then act on the
        link itself, like a native file manager, instead of through it (on
        Linux a resolved delete would remove the link's target). Containment
        then checks the realpath of the parent chain, so traversing *through*
        a linked directory is still refused on custom roots."""
        if not isinstance(rel, str):
            raise FsError(400, "path must be a string within 1024 bytes")
        if rel == "~" or rel.startswith("~/"):
            if not self.home_rel and self.home != self.root:
                raise FsError(400, "家目录不在该文件面根内，~ 无法展开")
            rest = rel[2:].replace("\\", "/") if rel != "~" else ""
            rel = f"{self.home_rel}/{rest}" if self.home_rel else rest
        if os.name == "nt":
            m = _DRIVE_RE.match(rel)
            if m:      # 全盘语义：Windows 上任何盘符都算「盘」，不困在根盘
                anchor = Path(m.group(1) + "\\")
                candidate = anchor
                for seg in _clean_rel((m.group(2) or "").replace("\\", "/")):
                    candidate = candidate / seg
                if lexical_tail:
                    return candidate
                return candidate.resolve(strict=False)
        candidate = self.root
        for seg in _clean_rel(rel):
            candidate = candidate / seg
        if lexical_tail:
            real = candidate.parent.resolve(strict=False)
        else:
            real = candidate.resolve(strict=False)
        if real != self.root and not real.is_relative_to(self.root):
            raise FsError(403, "path leaves the file surface root")
        return candidate if lexical_tail else real

    def display_rel(self, p: Path) -> str:
        try:
            rel = p.relative_to(self.root)
        except ValueError:
            s = str(p)
            if os.name == "nt" and re.match(r"^[A-Za-z]:", s):
                return s.replace("\\", "/")   # 异盘绝对路径：原样回显
            return ""
        return "" if rel == Path(".") else str(rel).replace(os.sep, "/")

    # -- reads ----------------------------------------------------------------

    def list_dir(self, rel: str, *, show_hidden: bool = False, offset: int = 0,
                 limit: int | None = None,
                 needle: str | None = None,
                 cursor: str | None = None) -> dict[str, Any]:
        """一次目录列举（规格 v1.0 §4.3「首屏 + 差量」两层的服务端形态）。

        **两趟扫描**（这是万级目录 300ms 判据能立住的原因）：

        1. 第一趟只要 **名字 + 目录位**（``os.scandir`` 的 dirent 缓存，不 stat），
           条目上限 :data:`_MAX_LIST_SCAN`，只看**一层**、绝不递归；排序后得到
           这份列表的次序与 ``total``；
        2. 第二趟只对**落在这一页里**的条目 ``stat`` 取元数据（大小/时间/权限），
           代价与页大小成正比、与目录规模无关。

        ``needle``（终端 Files 面板的「输入即过滤」，规格 §4.2 第二条）在**第一趟**
        生效：小写子串比名字，命中的才进名字集。为什么在这一趟而不是第二趟之后
        过滤：①这样过滤覆盖的是整个目录而不止当前一页，②``total``/游标摘要都
        跟着过滤后的集合走，翻页续拉的仍是「过滤后的第 0/1/2 页」，不会出现
        「过滤后只剩三条，翻到第二页却空」那种假象。绝不做递归：面板的形态是
        单层列表（规格 §4.1「不是目录树」），递归是 ``/fs/search`` 的活。

        分页三参数（都不传＝第 0 页、上限 :data:`_MAX_ENTRIES`，与抬上限之前的
        行为逐字一致）：``offset``、``limit``、``cursor="<摘要>:<序号>"``。
        游标绑的是**名字集摘要**（不是 mtime，也不是名字本身）：目录里一旦
        增删，摘要就变，续拉会得到 409 + ``cursor_stale``，前端据此回第 0 页——
        这正是规格表「禁止整表重建」的另一半：**翻页不许假装目录没变**。
        刻意不做「快照缓存」：第二趟只 stat 当前页之后，缓存能省的只剩第一趟
        那几毫秒的名字扫描，代价却是一份会变旧的真相。探针稿 §1.5 要的那条
        「分页必须有快照缓存」的前提（每页重扫全树 + 全量 stat）已经由这两趟
        拆扫描消掉了，写在这里是为了不让人以后又把它加回来。

        降级三档（缺口 A）逐字保留：目录打不开 → 业务错误；单条目读不出 →
        该行照出现、计入 ``failed_entries``；目录流半途中断 → 已拿到的一条不丢、
        尾巴写进 ``failed_reason``。
        """
        target = self.resolve(rel)
        try:
            target.stat()
        except FileNotFoundError:
            raise FsError(404, "目录不存在") from None
        except PermissionError:
            raise FsError(403, "没有权限读取该目录") from None
        except OSError as exc:
            raise FsError(404, f"路径不可用：{exc.strerror or exc}") from None
        if not target.is_dir():
            raise FsError(400, "目标不是目录")
        # 开目录失败与读条目失败是两件事：这里失败的是前者，直接业务错误。
        try:
            scanner = os.scandir(target)
        except PermissionError:
            raise FsError(403, "没有权限读取该目录") from None
        except FileNotFoundError:
            raise FsError(404, "目录不存在") from None
        except OSError as exc:
            raise FsError(404, f"目录不可读：{exc.strerror or exc}") from None

        pairs: list[tuple[str, bool, Any]] = []
        failed_reason = ""
        scanned_capped = False
        # 过滤词只在小写名字上做子串比较（与前端 files-picker.js 的本地过滤
        # 同一条判据），不做拼音、不做通配、不递归：面板要的是「输入即过滤」。
        needle_l = str(needle or "").strip().lower()
        with scanner:
            # 逐条 next 而不是一次 sorted(os.scandir(...))：目录流可能在中途
            # 抛，一次性消耗会把已经拿到手的名字连同异常一起扔掉。
            rows: list[Any] = []
            while True:
                try:
                    rows.append(next(scanner))
                except StopIteration:
                    break
                except OSError as exc:
                    failed_reason = f"目录枚举中断：{exc.strerror or exc}"
                    log.warning("fs list: 目录 %s 枚举中断：%s", target, exc)
                    break
            rows.sort(key=lambda e: e.name.lower())
            for entry in rows:
                if len(pairs) >= _MAX_LIST_SCAN:
                    scanned_capped = True
                    break
                if not show_hidden and entry.name.startswith("."):
                    continue
                if needle_l and needle_l not in entry.name.lower():
                    continue
                try:
                    # 第一趟只用 dirent 里的类型位（不新起一次 stat）。断链在
                    # is_dir 这一步也可能抛 OSError：按「不是目录」记名，
                    # 让第二趟的 _describe_entry 给出诚实的 broken 行。
                    pairs.append((entry.name, entry.is_dir(follow_symlinks=True), entry))
                except OSError:
                    pairs.append((entry.name, False, entry))
            # 第二趟**留在 with 里**：DirEntry 的元数据缓存随目录流一起失效，
            # 出了这块再 stat 就是文档里明说的未定义行为；测试夹具注入的假
            # 条目（_LockedEntry）也只有在这里才还是同一批对象。
            # 第三段 key（原名字）是给 `a.txt` / `A.txt` 这种只差大小写的邻居用的：
            # 只按 lower() 排是「稳定序」而不是「确定序」——同一份目录两次扫描可能
            # 给出不同先后。这枚三段判据原样抄自 files-panel.js 的 orderLess——当年差量
            # 插行要靠它二分定位，位置必须与这里整表重扫逐字一致；那个面板 2026-11-21
            # 随 Files 一起退役，如今 /fs/list 的消费者只剩编辑器文件树
            # （editor.js:2201）。判据留着不改：要的就是确定序本身——同一份目录两次扫描
            # 的先后必须一字不差，否则用户看到的是列表在眼皮底下自己重排。
            pairs.sort(key=lambda p: (not p[1], p[0].lower(), p[0]))
            total = len(pairs)
            digest = _name_digest([(name, is_dir) for name, is_dir, _e in pairs])

            start = 0
            cap = _MAX_ENTRIES if limit is None else max(1, min(int(limit), _MAX_PAGE_LIMIT))
            if cursor is not None:
                cur_digest, _, raw_off = str(cursor).rpartition(":")
                if cur_digest != digest:
                    raise FsError(409, "目录内容已变化，游标作废，请回第 0 页",
                                  cursor_stale=True, name_digest=digest, total=total)
                try:
                    start = max(0, int(raw_off))
                except ValueError:
                    raise FsError(400, "cursor 的序号段必须是整数") from None
            else:
                start = max(0, int(offset))

            entries: list[dict[str, Any]] = []
            failed_entries = 0
            for _name, _is_dir, entry in pairs[start:start + cap]:
                row, why = self._describe_entry(entry)
                entries.append(row)
                if why:
                    failed_entries += 1
                    if not failed_reason:
                        failed_reason = why
                        log.info("fs list: 目录 %s 有条目读不出：%s", target, why)
        next_start = start + len(entries)
        has_more = next_start < total or scanned_capped
        parent_rel = self.display_rel(target.parent) if target != self.root else None
        return {
            "path": self.display_rel(target),
            # ``abs``：归一化后的**绝对**目录路径（fs_index.norm 同一套切法）。
            # 面板顶行要给用户看绝对路径，而 ``path`` 是文件面相对串；更要紧的是
            # 差量帧 ``fs.delta.dir`` 用的就是这个形状，前端只有靠它才能把事件
            # 对上自己正在看的那一夹，不必在浏览器里再做一次跨平台路径算术。
            "abs": norm(str(target)),
            "home": self.home_rel or None,
            "root": self.display_rel(target) == "",
            "parent": parent_rel,
            "entries": entries,
            # 兼容口径：truncated 仍旧表示「这一页没把整个目录给你」。
            # 不传分页参数时 start=0、cap=_MAX_ENTRIES，与抬上限之前逐字相同。
            "truncated": has_more,
            "entry_cap": cap,
            # 新增（只增不改）：分页三件套 + 名字集摘要。
            "total": total,
            "offset": start,
            "limit": cap,
            "has_more": has_more,
            "cursor": f"{digest}:{next_start}" if has_more else None,
            "name_digest": digest,
            # 过滤回显：非空才写，前端据此决定页脚讲「过滤后剩 N 条」还是「共 N 条」。
            "filter": needle_l or None,
            "scanned_capped": scanned_capped,
            "scan_cap": _MAX_LIST_SCAN,
            # 缺口 A 的诚实三件套（只增不改，老客户端读不到也不炸）。
            "degraded": bool(failed_entries) or bool(failed_reason),
            "failed_entries": failed_entries,
            "failed_reason": failed_reason or None,
        }

    @staticmethod
    def _describe_entry(entry: Any) -> tuple[dict[str, Any], str]:
        """一行目录项 + 失败原因（``''`` = 真读到了）。

        条目级失败沿用既有 ``type="broken"`` 口径（前端与 CSS 早就认它），
        不改行形状；原因字符串只回传给调用方计数，前端不依赖它也讲得圆。
        捕获面收窄到 ``OSError``/``ValueError``：权限、软链、特殊文件、竞态
        删除都在这里，别的一律照抛——不借降级之名吞真 bug。

        2026-11-14 终端 Files 面板（规格 §4.2 元数据一条）只**增**两个字段：

        * ``link``：符号链接指向的原始目标（``os.readlink`` 给什么就是什么，
          不做绝对化——面板把它原样讲给用户，链接坏了也要能讲清坏在哪）；
        * ``mtime_ns``：这一项的**摘要口径**时间戳，十进制字符串。为什么要
          字符串：纳秒位在 2026 年已经长到 1.7e18，JSON 的 double 会砍掉低位，
          客户端拿去当差量键就会「看着没变却判成变了」；同一条理由见上面
          ``write_text`` 的 ``base_mtime_ns`` 也收十进制串。为什么口径是
          ``follow_symlinks=False``：差量事件源 ``watch._snapshot_dir`` 与
          指纹 ``fs_index.live_dir_fingerprint`` 都是 lstat 口径（:217 起），
          三处必须同一判据，否则「指纹说变了」和「差量说没变」会打架。
        """
        row: dict[str, Any] = {"name": entry.name}
        try:
            is_link = _is_symlink(entry)
            if is_link:
                target = _readlink_text(entry)
                if target:
                    row["link"] = target
            if entry.is_dir(follow_symlinks=True):
                row.update(type="dir", kind="dir")
                # 目录行原先不 stat（列表只显示名字）。补一次 lstat 只换一枚
                # 字段：差量键要能对上事件源，代价是一项一次系统调用。
                row["mtime_ns"] = str(entry.stat(follow_symlinks=False).st_mtime_ns)
            else:
                st = entry.stat(follow_symlinks=True)
                row.update(
                    type="file",
                    kind=_kind_of(Path(entry.name)),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    mode=oct(st.st_mode & 0o7777)[2:],
                )
                # 普通文件 lstat == stat，直接复用已有那份；软链必须另取，
                # 取的是链接自己（与事件源同一口径），指向的文件大小归 size。
                own = entry.stat(follow_symlinks=False) if is_link else st
                row["mtime_ns"] = str(own.st_mtime_ns)
        except (OSError, ValueError) as exc:     # 权限 / 断链 / 特殊文件 / 竞态删除
            row.update(type="broken", kind="other")
            reason = f"{entry.name}：{getattr(exc, 'strerror', None) or exc}"
            return row, reason
        return row, ""

    def read_text(self, rel: str) -> dict[str, Any]:
        target = self.resolve(rel)
        try:
            stat = target.stat()
        except FileNotFoundError:
            raise FsError(404, "文件不存在") from None
        except PermissionError:
            raise FsError(403, "没有权限读取该文件") from None
        if target.is_dir():
            raise FsError(400, "目标是目录")
        if stat.st_size == 0:
            return {"path": self.display_rel(target), "kind": _kind_of(target),
                    "text": "", "size": 0,
                    "mtime_ns": str(stat.st_mtime_ns), "truncated": False}
        with target.open("rb") as fh:
            head = fh.read(_SNIFF_BYTES)
            if b"\x00" in head:
                raise FsError(415, "binary file: 这是二进制文件，编辑器只处理文本")
            truncated = stat.st_size > _MAX_READ_BYTES
            body = head if truncated else head + fh.read()
        text = self._decode(body, errors="ignore" if truncated else "strict",
                            path=target)
        return {
            "path": self.display_rel(target),
            "kind": _kind_of(target),
            "text": text,
            "size": stat.st_size,
            "mtime_ns": str(stat.st_mtime_ns),
            "truncated": truncated,
        }

    @staticmethod
    def _decode(raw: bytes, *, errors: str, path: Path) -> str:
        for codec in ("utf-8", "gb18030"):
            try:
                return raw.decode(codec, errors)
            except (UnicodeDecodeError, LookupError):
                continue
        raise FsError(415, f"undecodable text: {path.name} 不是可解码的文本")

    # -- docx (batch 22: read-only *structure*, never raw bytes) --------------
    #
    # The user red line stands: no byte-stream route, no "retrieve to this
    # machine". A .docx is unzipped server-side with stdlib zipfile and its
    # word/document.xml is distilled into a small structured-JSON block list
    # (headings / paragraphs / lists / tables / whitelisted links / image
    # placeholders). The client never sees the file's bytes, only this tree,
    # and builds DOM from it with textContent -- same discipline as md.js.

    def read_docx(self, rel: str) -> dict[str, Any]:
        target = self.resolve(rel)
        try:
            stat = target.stat()
        except FileNotFoundError:
            raise FsError(404, "文件不存在") from None
        except PermissionError:
            raise FsError(403, "没有权限读取该文件") from None
        if target.is_dir():
            raise FsError(400, "目标是目录")
        if target.suffix.lower() != ".docx":
            raise FsError(415, "只有 .docx 走文档预览；其余二进制只会被拒绝")
        if stat.st_size > _MAX_DOCX_BYTES:
            raise FsError(413, f"docx 超过 {_MAX_DOCX_BYTES // (1024 * 1024)} MiB，不受理")
        if not zipfile.is_zipfile(target):
            raise FsError(415, "不是有效的 docx（打不开其 zip 容器）")
        try:
            with zipfile.ZipFile(target) as zf:
                info = zf.getinfo("word/document.xml") if "word/document.xml" in zf.namelist() else None
                if info is None:
                    raise FsError(415, "不是有效的 docx（缺 word/document.xml）")
                if info.file_size > _MAX_DOCX_XML_BYTES:
                    raise FsError(413, "docx 正文解压后过大，不受理")
                doc_xml = zf.read("word/document.xml")
                rels: dict[str, str] = {}
                try:
                    rels_xml = zf.read("word/_rels/document.xml.rels")
                except KeyError:
                    rels_xml = b"<Relationships/>"
                except OSError:
                    rels_xml = b"<Relationships/>"
        except zipfile.BadZipFile:
            raise FsError(415, "不是有效的 docx（zip 容器损坏）") from None
        except PermissionError:
            raise FsError(403, "没有权限读取该文件") from None
        try:
            root = ET.fromstring(rels_xml)
            for r_el in root:
                if r_el.tag == _PKG_REL and r_el.get("Target"):
                    if r_el.get("TargetMode", "External") == "External":
                        rels[r_el.get("Id", "")] = r_el.get("Target")
        except ET.ParseError:
            rels = {}
        try:
            body = ET.fromstring(doc_xml).find(f"{_W}body")
        except ET.ParseError:
            raise FsError(415, "docx 正文 XML 损坏，无法解析") from None
        blocks, truncated = _docx_blocks(body, rels)
        return {
            "path": self.display_rel(target),
            "kind": "docx",
            "blocks": blocks,
            "size": stat.st_size,
            "mtime_ns": str(stat.st_mtime_ns),
            "truncated": truncated,
        }

    def media_file(self, rel: str) -> tuple[Path, int, str]:
        """Gate for the audio byte stream (Media spec §4).

        The path means exactly what it means for every other ``/fs`` verb; what
        is new is that bytes leave the machine at all, so the extension
        whitelist plus a file-header sniff is the gate: an
        ``.html``/``.svg``/``.js`` behind a same-origin file URL is how a read
        endpoint turns into script execution, hence the whitelist. The sniff
        (批册⑬) is a different worry: an extension alone cannot tell a real
        track from a renamed MIDI or a half-finished transcode, and the browser
        does not error on those, it plays them as continuous noise. So the
        first bytes must prove an audio container, or nothing is streamed.
        Returns ``(path, size, mime)`` from the fixed table; the route does the
        ranging.
        """
        target = self.resolve(rel)
        try:
            stat = target.stat()
        except FileNotFoundError:
            raise FsError(404, "文件不存在") from None
        except PermissionError:
            raise FsError(403, "没有权限读取该文件") from None
        except OSError as exc:
            raise FsError(404, f"路径不可用：{exc.strerror or exc}") from None
        if target.is_dir():
            raise FsError(400, "目标是目录")
        suffix = target.suffix.lower().lstrip(".")
        if suffix not in MEDIA_MIME:
            raise FsError(415, "media: 只有音频白名单内的文件出字节流")
        try:
            with target.open("rb") as fh:
                head = fh.read(_MEDIA_SNIFF_BYTES)
        except PermissionError:
            raise FsError(403, "没有权限读取该文件") from None
        except OSError as exc:
            raise FsError(404, f"文件不可读：{exc.strerror or exc}") from None
        heard = sniff_audio(head, suffix)
        if heard is None:
            raise FsError(415,
                          f"media: {target.name} 的文件头不是任何已知音频容器"
                          f"（{'空文件' if not head else head[:4].hex()}），"
                          "改后缀的文件不放行")
        return target, stat.st_size, MEDIA_MIME[heard]

    def search(self, needle: str, *, rel_root: str = "",
               show_hidden: bool = False, index: Any = None,
               limit: int | None = None, offset: int = 0,
               match: str = "name", ext: list[str] | tuple[str, ...] | None = None,
               deadline_ms: float | None = None) -> dict[str, Any]:
        """名称搜索：有常驻索引就查库，没有就现走遍历（批廿三：Everything 式）。

        三条降级路径都如实回报在 ``index`` 字段里，绝不含糊：

        * ``"ready"`` —— 命中来自 sqlite 索引；
        * ``"cold"``  —— 索引在建中 / 建库失败，本次现扫磁盘；
        * ``"off"``   —— 索引没开，或本请求的搜索根不在覆盖范围内，本次现扫磁盘；

        ``index=None``（未接线，如单测直调）按 ``"off"`` 报，与旧行为一致。
        向后兼容：``results`` 及每行的 ``name/path/type/kind/size/mtime/mode``
        字段名与语义**一字未改**（:mod:`fs_index` 只换了来源），新增的
        ``hits/total/truncated/cursor/index/took_ms`` 只增不改。
        """
        if not isinstance(needle, str):
            raise FsError(400, "q must be a string")
        needle = needle.strip()
        if not needle:
            raise FsError(400, "搜索词不能为空")
        if len(needle) > 128 or _CONTROL_RE.search(needle):
            raise FsError(400, "搜索词须为 128 字符以内、无控制字符的文本")
        if match not in ("name", "path", "prefix"):
            raise FsError(400, "match 只认 name / path / prefix")
        cap = _MAX_SEARCH_RESULTS if limit is None else max(1, min(int(limit), 1000))
        off = max(0, int(offset))
        root = self.resolve(rel_root)
        try:
            if not root.exists():
                raise FsError(404, "搜索起点不存在")
            if not root.is_dir():
                raise FsError(400, "搜索起点不是目录")
        except PermissionError:
            raise FsError(403, "没有权限读取该目录") from None
        started = time.monotonic()
        state = "off"
        if index is not None:
            try:
                return self._search_indexed(
                    index, needle, root=root, show_hidden=show_hidden, cap=cap,
                    offset=off, match=match, ext=ext, deadline_ms=deadline_ms,
                    started=started)
            except IndexUnavailable as exc:
                # 索引不认这个请求不是错误，是降级：遍历照跑，index 字段如实写。
                # off＝「这个请求压根不走索引」（关了 / 搜索根不在覆盖范围）；
                # cold＝「索引在，但还没就绪」（建库中 / 建库失败）。两种都要现扫。
                if index.status().get("state") == "off" or not index.covers(str(root)):
                    state = "off"
                else:
                    state = "cold"
                log.info("fs search degraded to walk: %s", exc)
            except (sqlite3.Error, OSError) as exc:
                state = "cold"
                log.warning("fs index query failed, degrading to walk: %s", exc)
        payload = self._search_walk(needle, root=root, show_hidden=show_hidden,
                                    cap=cap, offset=off, match=match, ext=ext,
                                    deadline_ms=deadline_ms)
        payload.update(hits=payload["results"], index=state,
                       took_ms=round((time.monotonic() - started) * 1000, 2))
        return payload

    # -- search: 索引路径 ------------------------------------------------------

    def _search_indexed(self, index: Any, needle: str, *, root: Path,
                        show_hidden: bool, cap: int, offset: int, match: str,
                        ext: list[str] | tuple[str, ...] | None,
                        deadline_ms: float | None,
                        started: float) -> dict[str, Any]:
        found = index.search(needle, root=str(root), limit=cap, offset=offset,
                             show_hidden=show_hidden, match=match, ext=ext,
                             deadline_ms=deadline_ms)
        rows: list[dict[str, Any]] = []
        for hit in found["hits"]:
            # 库里的 size/mtime 可能已经过期（纯内容改写不广播），所以每条命中
            # 现 stat 一次：拿得到就是真值，拿不到就如实报 broken——绝不用旧
            # 元数据冒充刚刚的磁盘状态。索引在这里是「候选名单」，不是「真相」。
            rows.append(self._row_for(Path(hit.path), hit.name))
        total = int(found.get("total", len(rows)))
        more = total > offset + len(rows) or bool(found.get("total_capped"))
        return {
            "query": needle,
            "root": self.display_rel(root),
            "results": rows,
            "hits": rows,
            "total": total,
            "truncated": bool(found.get("truncated")) or more,
            "cursor": str(offset + len(rows)) if more else None,
            "engine": "sqlite",
            "result_cap": cap,
            "depth_cap": _MAX_SEARCH_DEPTH,
            "index": "ready",
            "took_ms": round((time.monotonic() - started) * 1000, 2),
        }

    # -- search: 遍历降级路径 --------------------------------------------------

    def _search_walk(self, needle: str, *, root: Path, show_hidden: bool,
                     cap: int, offset: int, match: str,
                     ext: list[str] | tuple[str, ...] | None,
                     deadline_ms: float | None) -> dict[str, Any]:
        """既有的 ``os.walk`` 实现，外加 deadline / match / ext / 分页四个旋钮。

        上限仍是三重（深度、扫描条目、结果数）再加**时间**这一重：原来没有
        deadline，慢盘上请求能一直挂着（客户端 15s abort 只掐客户端）。到点就
        带着已有命中返回并如实标 ``truncated``——不挂死，也不假装搜完。"""
        low = needle.lower()
        exts = {e.lstrip(".").lower() for e in (ext or ()) if str(e).strip(".")}
        deadline = None if deadline_ms is None else time.monotonic() + deadline_ms / 1000.0
        results: list[dict[str, Any]] = []
        skipped = 0
        scanned = 0
        truncated = False
        for dirpath, dirnames, filenames in os.walk(root):
            here = Path(dirpath)
            if not show_hidden:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                filenames = [f for f in filenames if not f.startswith(".")]
            if len(here.relative_to(root).parts) >= _MAX_SEARCH_DEPTH:
                dirnames[:] = []
                continue        # this dir's own name already matched in its parent pass
            for name in dirnames + filenames:
                scanned += 1
                if scanned > _MAX_SEARCH_SCANNED or (deadline is not None
                                                     and time.monotonic() >= deadline):
                    truncated = True
                    break
                path_low = (f"{here}/{name}").replace("\\", "/").lower() \
                    if match == "path" else ""
                if not _name_matches(name, low, match, path_low=path_low):
                    continue
                if exts and Path(name).suffix.lstrip(".").lower() not in exts:
                    continue
                if skipped < offset:
                    skipped += 1
                    continue
                results.append(self._row_for(here / name, name))
                if len(results) >= cap:
                    truncated = True
                    break
            if truncated:
                break
        results.sort(key=lambda r: (len(Path(r["path"]).parts), r["path"].lower()))
        return {
            "query": needle,
            "root": self.display_rel(root),
            "results": results,
            # 遍历走到底才知道「没有更多」；被截断时 total 只是下界，
            # cursor 给出来让前端能续翻——绝不假装这就是全部。
            "total": len(results) + skipped,
            "cursor": str(offset + len(results)) if truncated else None,
            "truncated": truncated,
            "engine": "walk",
            "result_cap": cap,
            "depth_cap": _MAX_SEARCH_DEPTH,
            "scanned": scanned,
        }

    def stat_dir(self, rel: str, *, index: Any = None) -> dict[str, Any]:
        """``GET /fs/stat``：目录指纹，给前端判断「我手里那份列表还新不新」。

        路径校验与其余读动词完全同一道门（``resolve``）——本项目在批二十已主动
        拆除 jail、全盘可访问，这是既定决策，这里既不另加沙箱也不缩小它。
        指纹算法见 :func:`edesk.backends.fs_index.fingerprint_from_rows`。
        """
        target = self.resolve(rel)
        try:
            st = target.stat()
        except FileNotFoundError:
            raise FsError(404, "目录不存在") from None
        except PermissionError:
            raise FsError(403, "没有权限读取该目录") from None
        except OSError as exc:
            raise FsError(404, f"路径不可用：{exc.strerror or exc}") from None
        if not target.is_dir():
            raise FsError(400, "目标不是目录")
        if index is not None:
            try:
                info = index.fingerprint(str(target))
            except (sqlite3.Error, OSError) as exc:
                log.warning("fs stat via index failed for %s: %s", target, exc)
                info = live_dir_fingerprint(str(target))
        else:
            info = live_dir_fingerprint(str(target))
        return {
            "path": self.display_rel(target),
            "fingerprint": info["fingerprint"],
            "entries": info["entries"],
            "mtime": float(info.get("mtime", st.st_mtime)),
            "source": info.get("source", "live"),
            "truncated": bool(info.get("truncated", False)),
        }

    def _row_for(self, p: Path, name: str) -> dict[str, Any]:
        """一行命中：legacy 字段（name/path/type/kind/size/mtime/mode）+ ``is_dir``。

        ``is_dir`` 是本次唯一新增的每行字段，其余与遍历时代逐字一致。"""
        row: dict[str, Any] = {"name": name, "path": self.display_rel(p),
                               "is_dir": False}
        try:
            if p.is_dir():
                row.update(type="dir", kind="dir", is_dir=True)
            else:
                st = p.stat()
                row.update(
                    type="file",
                    kind=_kind_of(p),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    mode=oct(st.st_mode & 0o7777)[2:],
                )
        except OSError:                # broken symlink / raced delete / 索引过期
            row.update(type="broken", kind="other")
        return row

    # -- writes (routes audit each of these) ---------------------------------

    def write_text(self, rel: str, text: str, base_mtime_ns: int | str | None) -> dict[str, Any]:
        if not isinstance(text, str) or len(text.encode("utf-8")) > 4 * _MAX_READ_BYTES:
            raise FsError(413, "文本超过 4 MiB，编辑器不受理")
        target = self.resolve(rel)
        if target == self.root or not self.display_rel(target):
            raise FsError(403, "不能写入磁盘根")
        parent = target.parent
        if not parent.is_dir():
            raise FsError(404, "目标目录不存在")
        try:
            current = target.stat().st_mtime_ns if target.exists() else None
        except PermissionError:
            raise FsError(403, "没有权限写入该位置") from None
        if current is None:
            if base_mtime_ns is not None:
                raise FsError(409, "文件已被删除，但编辑器还握着旧版本")
        else:
            if base_mtime_ns is None or int(base_mtime_ns) != current:
                # 锁凭证走十进制字符串：st_mtime_ns 超过 JS Number.MAX_SAFE_INTEGER，
                # 裸 int 过一遍 JSON 就会被 float64 舍入，回传必 409。
                raise FsError(409, "文件在别处被修改过", current_mtime_ns=str(current))
        tmp = parent / f".edesk-tmp-{secrets.token_hex(6)}"
        try:
            with tmp.open("xb") as fh:
                fh.write(text.encode("utf-8"))
            if current is not None:
                shutil.copymode(target, tmp)     # keep the old file's permission bits
            os.replace(tmp, target)
        except FileExistsError:
            raise FsError(409, "同名文件已存在") from None
        except PermissionError:
            raise FsError(403, "没有权限写入该位置") from None
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        stat = target.stat()
        return {"path": self.display_rel(target), "size": stat.st_size,
                "mtime_ns": str(stat.st_mtime_ns)}

    def mkdir(self, rel_parent: str, name: str) -> dict[str, Any]:
        name = _clean_name(name, what="目录名")
        parent = self.resolve(rel_parent)
        if not parent.is_dir():
            raise FsError(404, "父目录不存在")
        target = parent / name      # parent is a realpath; name has no separators
        try:
            os.mkdir(target)
        except FileExistsError:
            raise FsError(409, "同名条目已存在") from None
        except PermissionError:
            raise FsError(403, "没有权限在该目录创建") from None
        return {"path": self.display_rel(target), "type": "dir"}

    def rename(self, rel: str, new_name: str) -> dict[str, Any]:
        new_name = _clean_name(new_name, what="新名称")
        source = self.resolve(rel, lexical_tail=True)
        if source == self.root:
            raise FsError(403, "不能重命名磁盘根")
        if not source.is_symlink() and not source.exists():
            raise FsError(404, "条目不存在")
        target = source.parent / new_name
        if target == source:
            return {"path": self.display_rel(target), "renamed": new_name}
        if target.exists() or target.is_symlink():
            raise FsError(409, "同名条目已存在")
        try:
            os.rename(source, target)
        except PermissionError:
            raise FsError(403, "没有权限重命名") from None
        return {"path": self.display_rel(target), "renamed": new_name}

    def delete(self, rel: str) -> dict[str, Any]:
        target = self.resolve(rel, lexical_tail=True)
        if target == self.root:
            raise FsError(403, "不能删除磁盘根")
        if target.is_symlink() or target.is_file():
            try:
                target.unlink()
            except FileNotFoundError:
                raise FsError(404, "条目不存在") from None
            except PermissionError:
                raise FsError(403, "没有权限删除") from None
        elif target.is_dir():
            try:
                shutil.rmtree(target)
            except FileNotFoundError:
                raise FsError(404, "条目不存在") from None
            except PermissionError:
                raise FsError(403, "没有权限删除") from None
        else:
            raise FsError(404, "条目不存在")
        return {"deleted": self.display_rel(target)}

    # -- copy / move (batch 16: right-click verbs, routes audit each) ---------

    def _fresh_target(self, source: Path, rel_dest: str, new_name: str | None) -> Path:
        """Validate a copy/move landing spot: dest dir exists, no name clash,
        never onto itself, never a directory into its own subtree."""
        name = _clean_name(new_name, what="目标名") if new_name is not None else source.name
        dest = self.resolve(rel_dest)
        if not dest.is_dir():
            raise FsError(404, "目标目录不存在")
        if source.is_dir() and not source.is_symlink() and (dest == source or source in dest.parents):
            raise FsError(400, "不能把目录放进它自己里面")     # 设计稿 §4.3：dest=自身也算子树
        target = dest / name        # dest is realpath-clean; name has no separators
        if target == source:
            raise FsError(400, "原地不动不算复制/移动")
        if target.exists() or target.is_symlink():
            raise FsError(409, "目标目录已有同名条目")
        return target

    @staticmethod
    def _payload_size(source: Path) -> int:
        """Bytes a copy would move; bails out at the cap so a huge tree is
        measured as 'too big', not walked to exhaustion."""
        total = 0
        stack = [source]
        while stack:
            node = stack.pop()
            try:
                if node.is_symlink():
                    continue                     # 链接不透过目标计字节
                if node.is_file():
                    total += node.stat().st_size
                    if total > _MAX_COPY_BYTES:
                        return total
                elif node.is_dir():
                    stack.extend(os.scandir(node))
            except OSError:
                continue
        return total

    def copy(self, rel: str, rel_dest: str, new_name: str | None = None) -> dict[str, Any]:
        source = self.resolve(rel, lexical_tail=True)
        if not source.exists() and not source.is_symlink():
            raise FsError(404, "条目不存在")
        target = self._fresh_target(source, rel_dest, new_name)
        if not source.is_symlink() and self._payload_size(source) > _MAX_COPY_BYTES:
            raise FsError(413, f"复制内容超过 {_MAX_COPY_BYTES // (1024 * 1024)} MiB，这里不受理")
        try:
            if source.is_symlink():
                # 复制链接本身：绝不透过它读链接目标的内容
                os.symlink(os.readlink(source), target)
            elif source.is_dir():
                shutil.copytree(source, target, symlinks=True)
            else:
                shutil.copy2(source, target)
        except shutil.Error as exc:
            raise FsError(409, f"复制未完成：{exc}") from None
        except PermissionError:
            raise FsError(403, "没有权限复制") from None
        return {"path": self.display_rel(target), "type": "dir" if target.is_dir() else "file"}

    def move(self, rel: str, rel_dest: str, new_name: str | None = None) -> dict[str, Any]:
        source = self.resolve(rel, lexical_tail=True)
        if source == self.root:
            raise FsError(403, "不能移动磁盘根")
        if not source.exists() and not source.is_symlink():
            raise FsError(404, "条目不存在")
        target = self._fresh_target(source, rel_dest, new_name)
        try:
            # shutil.move：跨设备（HOME 与临时分区不同挂载点时）自动降级为
            # copy+unlink；同设备 rename，symlink 带着链接走而不是透过它搬内容。
            shutil.move(str(source), str(target))
        except (shutil.Error, OSError) as exc:
            if isinstance(exc, PermissionError):
                raise FsError(403, "没有权限移动") from None
            raise FsError(409, f"移动未完成：{exc}") from None
        return {"path": self.display_rel(target), "type": "dir" if target.is_dir() else "file"}
