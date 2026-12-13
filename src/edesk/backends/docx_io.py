"""docx round-trip conversions (batch 23, user ruling「保图版本」):
blocks ↔ Markdown ↔ OOXML, all pure functions.

The distillation contract from batch 22 stays the spine: FileSurface unzips a
.docx server-side and answers a small structured-block tree. This module turns
that tree into an editable Markdown text (the editor's buffer), parses edited
Markdown back into the same tree, and rebuilds a word/document.xml from it.

Images never leave the disk: an image run carries only its *part path*
(``media/image1.png``, relative to ``word/``) — the bytes stay inside the zip,
the rebuilt document re-references the same parts through fresh
relationships. The client sees an honest placeholder chip and never bytes
(the retrieve red line, 2026-09-27, untouched).

The Markdown dialect is deliberately the md.js subset (ATX headings, ``-``
lists, pipe tables, ``**``/``_``/``~~``/links/images inline) plus one shared
escape convention: a backslash before any non-alphanumeric char means that
char literally. Export escapes, both parsers (here and md.js) unescape —
what you preview is what saves. Things outside the dialect (fenced code,
quotes, ordered lists) degrade to literal paragraph text: content never
vanishes, decoration may.
"""

from __future__ import annotations

import re
import struct
from typing import Any
from xml.etree import ElementTree as ET

# -- OOXML vocabulary -----------------------------------------------------------

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
T_IMAGE = DOC_REL + "/image"
T_HYPERLINK = DOC_REL + "/hyperlink"

W_ = "{" + W + "}"
R_ = "{" + R + "}"
WP_ = "{" + WP + "}"
A_ = "{" + A + "}"
PIC_ = "{" + PIC + "}"
_PKG_REL_ = "{" + PKG_REL + "}"

#: Hand ElementTree our prefixes at import time. ET's registry is
#: process-global; the service only *parses* XML elsewhere, never serialises
#: competing prefixes, so this stays collision-free.
for _p, _u in (("w", W), ("r", R), ("wp", WP), ("a", A), ("pic", PIC), ("", PKG_REL)):
    ET.register_namespace(_p, _u)

_SAFE_HREF = re.compile(r"^(https?:|mailto:)", re.IGNORECASE)
#: media part paths we are willing to re-reference; conservative on purpose
_MEDIA_SRC = re.compile(r"^[A-Za-z0-9._/-]+$")
_PX_EMU = 9525                          # 96 dpi: 914400 EMU / 96 px
_MAX_IMG_PX = 4000                      # clamp runaway headers


# -- small shared helpers ---------------------------------------------------------

def _is_punct(ch: str) -> bool:
    """The escape convention: backslash + non-alphanumeric = that char.
    (``_`` counts as punctuation here; md.js mirrors this exactly.)"""
    return bool(ch) and ch != "\n" and not (ch.isalnum() or ch == "_")


def merge_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse adjacent text runs sharing formatting (files_fs's merger)."""
    keys = {"b", "i", "k", "a"}
    out: list[dict[str, Any]] = []
    for run in runs:
        prev = out[-1] if out else None
        if prev is not None and "s" in prev and "s" in run \
                and all(prev.get(k) == run.get(k) for k in keys):
            out[-1] = {**prev, "s": prev["s"] + run["s"]}
        else:
            out.append(dict(run))
    return out


# -- blocks -> Markdown -------------------------------------------------------------

_ESC_CHARS = ("\\", "`", "*", "_", "~", "[", "]")


def _esc_text(text: str) -> str:
    """Escape literal text so both parsers read it back verbatim: char-level
    for markup punctuation, line-level for ``#``/``>``/leading list marks."""
    for ch in _ESC_CHARS:
        text = text.replace(ch, "\\" + ch)
    out = []
    for line in text.split("\n"):
        if re.match(r"^ {0,3}[#>]", line):
            line = "\\" + line
        elif re.match(r"^ {0,3}[-+]([ \t]|$)", line) or re.match(r"^ {0,3}-+$", line):
            i = len(line) - len(line.lstrip())
            line = line[:i] + "\\" + line[i:]
        out.append(line)
    return "\n".join(out)


def _href_out(url: str) -> str:
    """Targets must survive ``[x](...)``: percent-encode what breaks syntax."""
    if any(c in url for c in "\n\t"):
        return ""
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _src_ok(src: str) -> bool:
    return bool(_MEDIA_SRC.match(src)) and ".." not in src


def inline_to_markdown(runs: list[dict[str, Any]], *, cell: bool = False) -> str:
    parts: list[str] = []
    img_n = 0
    for r in runs or []:
        if not isinstance(r, dict):
            continue
        if r.get("img"):
            img_n += 1
            src = r.get("src")
            if isinstance(src, str) and _src_ok(src):
                parts.append(f"![图{img_n}]({src})")
            else:
                parts.append("〔图片〕")        # 找不到原部件：诚实留字
            continue
        text = r.get("s")
        if not isinstance(text, str) or not text:
            continue
        s = _esc_text(text)
        if cell:
            s = s.replace("|", "\\|")
        if r.get("b"):
            s = f"**{s}**"
        if r.get("i"):
            s = f"_{s}_"
        if r.get("k"):
            s = f"~~{s}~~"
        a = r.get("a")
        if isinstance(a, str) and _SAFE_HREF.match(a):
            href = _href_out(a)
            if href:
                s = f"[{s}]({href})"
        parts.append(s)
    return "".join(parts)


def blocks_to_markdown(blocks: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        t = b.get("t")
        if t == "h":
            lvl = min(6, max(1, int(b.get("l") or 1)))
            text = inline_to_markdown(b.get("r"))
            if text.strip():
                out.append(f"{'#' * lvl} {text}")
        elif t == "p":
            text = inline_to_markdown(b.get("r"))
            if text.strip():
                out.append(text)
        elif t == "ul":
            items = []
            for item in b.get("items") or []:
                text = inline_to_markdown(item).replace("\n", " ")
                if text.strip():
                    items.append(f"- {text}")
            if items:
                out.append("\n".join(items))
        elif t == "table":
            rows = [[inline_to_markdown(cell_, cell=True).replace("\n", " ")
                     for cell_ in row] for row in (b.get("rows") or []) if row]
            if rows:
                width = max(len(row) for row in rows)
                rows = [row + [""] * (width - len(row)) for row in rows]
                lines = ["| " + " | ".join(row) + " |" for row in rows]
                lines.insert(1, "| " + " | ".join(["---"] * width) + " |")
                out.append("\n".join(lines))
    return ("\n\n".join(out) + "\n") if out else ""


# -- Markdown -> blocks -------------------------------------------------------------

def _find_close(text: str, start: int, token: str, *, escape_aware: bool = True) -> int:
    i = start
    n = len(text)
    while i < n:
        if escape_aware and text[i] == "\\" and _is_punct(text[i + 1:i + 2]):
            i += 2
            continue
        if text.startswith(token, i):
            return i
        i += 1
    return -1


def _span_close(text: str, i: int, token: str) -> int:
    """Close index of a ``**``/``~~`` span opened at i, or -1. The content may
    not contain the marker unescaped and must not be blank (md.js's
    ``(?:\\\\.|[^*])+`` mirror)."""
    ln = len(token)
    p = _find_close(text, i + ln, token[0], escape_aware=True)
    if p == -1 or not text.startswith(token, p):
        return -1
    return p if text[i + ln:p].strip() else -1


def _apply_fmt(runs: list[dict[str, Any]], fmt: str) -> list[dict[str, Any]]:
    for run in runs:
        if "s" in run:
            run[fmt] = 1
    return runs


def _try_media(text: str, i: int, image: bool) -> tuple[list[dict[str, Any]] | None, int]:
    """Parse ``![label](src)`` / ``[label](url)`` at i -> (runs, next) or
    (None, i + 1) meaning "literal text from here"."""
    j = i + 2 if image else i + 1
    close = _find_close(text, j, "]")
    if close == -1:
        return None, i + 1
    label = text[j:close]
    if close + 1 >= len(text) or text[close + 1] != "(":
        return None, i + 1
    u = close + 2
    while u < len(text) and text[u] not in (")", " ", "\t", "\n"):
        u += 1
    if u >= len(text) or text[u] != ")" or u == close + 2:
        return None, i + 1
    url = text[close + 2:u]
    if image:
        run: dict[str, Any] = {"img": 1}
        if _src_ok(url):
            run["src"] = url
        return [run], u + 1
    if not _SAFE_HREF.match(url):
        return None, i + 1               # 协议不过白名单：原样留字（files_fs 同款）
    inner = inline_to_runs(label)
    if not inner:
        return None, i + 1
    for run in inner:
        run.setdefault("a", url)
    return inner, u + 1


def inline_to_runs(text: str) -> list[dict[str, Any]]:
    """Parse one Markdown inline string into the batch-22 run contract."""
    runs: list[dict[str, Any]] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            runs.append({"s": "".join(buf)})
            del buf[:]

    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and _is_punct(text[i + 1:i + 2]):
            buf.append(text[i + 1])
            i += 2
            continue
        for token, key in (("~~", "k"), ("**", "b")):
            if text.startswith(token, i):
                p = _span_close(text, i, token)
                if p != -1:
                    flush()
                    runs.extend(_apply_fmt(inline_to_runs(text[i + len(token):p]), key))
                    i = p + len(token)
                else:
                    buf.append(token)
                    i += len(token)
                break
        else:
            if ch == "`":               # 代码段：docx 无代码样式，反引号原样留字
                close = text.find("`", i + 1)
                if close != -1 and close > i + 1:
                    buf.append(text[i:close + 1])
                    i = close + 1
                    continue
            if ch == "!" and text.startswith("![", i):
                got, nxt = _try_media(text, i, True)
                if got is not None:
                    flush()
                    runs.extend(got)
                    i = nxt
                    continue
            if ch == "[":
                got, nxt = _try_media(text, i, False)
                if got is not None:
                    flush()
                    runs.extend(got)
                    i = nxt
                    continue
            if ch in "*_":
                # md.js 同款单标记斜体：内容不许含该标记、首字符非空白；
                # `_` 还要求词边界（snake_case 不算斜体）。转义对不算闭合。
                close = _find_close(text, i + 1, ch, escape_aware=False)
                inner = text[i + 1:close] if close != -1 else ""
                ok = close != -1 and bool(inner) and not inner[0].isspace()
                if ok and ch == "_":
                    prev = text[i - 1] if i else ""
                    nxtch = text[close + 1] if close + 1 < n else ""
                    ok = not (prev.isalnum() or prev == "*") \
                        and not (nxtch.isalnum() or nxtch == "*")
                if ok:
                    flush()
                    runs.extend(_apply_fmt(inline_to_runs(inner), "i"))
                    i = close + 1
                    continue
            buf.append(ch)
            i += 1
    flush()
    return merge_runs(runs)


_BLOCK_START = re.compile(r"^ {0,3}(#{1,6}\s|>|```|~~~|[-+*]\s|\d+[.)]\s)")
_HR = re.compile(r"^ {0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$")
_HEAD = re.compile(r"^ {0,3}(#{1,6})\s+(.*)$")
_ITEM = re.compile(r"^\s*[-+*]\s+(.*)$")


def _is_table_sep(line: str | None) -> bool:
    return bool(line) and "-" in line and bool(re.fullmatch(r"[\s|:-]+", line.strip()))


def _split_row(line: str) -> list[str]:
    s = line.strip().removeprefix("|").removesuffix("|")
    cells: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and s[i + 1:i + 2] == "|":
            cur.append("|")
            i += 2
            continue
        if s[i] == "|":
            cells.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(s[i])
        i += 1
    cells.append("".join(cur))
    return [c.strip() for c in cells]


def _starts_block(lines: list[str], i: int) -> bool:
    line = lines[i]
    if not line.strip() or _BLOCK_START.match(line) or _HR.match(line):
        return True
    return "|" in line and _is_table_sep(lines[i + 1] if i + 1 < len(lines) else None)


def markdown_to_blocks(src: str) -> list[dict[str, Any]]:
    """Parse the editor's Markdown into the batch-22 block contract."""
    lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[dict[str, Any]] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        fence = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            body = [line]
            i += 1
            while i < n and not lines[i].startswith(fence[1]):
                body.append(lines[i])
                i += 1
            if i < n:
                body.append(lines[i])
                i += 1
            blocks.append({"t": "p", "r": [{"s": "\n".join(body)}]})
            continue
        if _HR.match(line):
            blocks.append({"t": "p", "r": [{"s": line.strip()}]})
            i += 1
            continue
        head = _HEAD.match(line)
        if head:
            runs = inline_to_runs(re.sub(r"\s+#+\s*$", "", head.group(2)))
            if runs:
                blocks.append({"t": "h", "l": len(head.group(1)), "r": runs})
            i += 1
            continue
        if re.match(r"^ {0,3}>", line):        # 引用块降级为逐行字面段落
            para = []
            while i < n and lines[i].strip():
                para.append(lines[i])
                i += 1
                if i < n and _starts_block(lines, i):
                    break
            blocks.append({"t": "p", "r": [{"s": "\n".join(para)}]})
            continue
        if _ITEM.match(line):
            pending: dict[str, Any] | None = None
            while i < n:
                if lines[i].strip():
                    m = _ITEM.match(lines[i])
                    if m:
                        if pending is None:
                            pending = {"t": "ul", "items": []}
                            blocks.append(pending)
                        pending["items"].append(inline_to_runs(m.group(1)))
                        i += 1
                        continue
                    if pending is not None and not _starts_block(lines, i):
                        pending["items"][-1].extend(inline_to_runs(" " + lines[i].strip()))
                        i += 1
                        continue
                break
            continue
        if "|" in line and _is_table_sep(lines[i + 1] if i + 1 < n else None):
            rows = [_split_row(line)]
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_row(lines[i]))
                i += 1
            width = max(len(r) for r in rows)
            blocks.append({"t": "table", "rows": [
                [inline_to_runs(cell_) for cell_ in row + [""] * (width - len(row))]
                for row in rows]})
            continue
        para = [line]
        i += 1
        while i < n and not _starts_block(lines, i):
            para.append(lines[i])
            i += 1
        runs = inline_to_runs("\n".join(para))
        if runs:
            blocks.append({"t": "p", "r": runs})
    return blocks


# -- relationships plan ---------------------------------------------------------------

class RelsPlan:
    """New relationships to append to the original word/_rels/document.xml.rels.

    Original entries all stay (styles/numbering/settings references keep the
    file Word-friendly); images get fresh ids pointing at the *existing*
    media parts, external links get External rels. Ids are ``rIdLdN`` and
    collision-checked against the file."""

    def __init__(self, existing_ids: set[str]) -> None:
        self._ids = set(existing_ids)
        self._images: dict[str, str] = {}
        self._links: dict[str, str] = {}
        self._counter = 0

    def _new_id(self) -> str:
        while True:
            self._counter += 1
            rid = f"rIdLd{self._counter}"
            if rid not in self._ids:
                self._ids.add(rid)
                return rid

    def image(self, src: str) -> str:
        if src not in self._images:
            self._images[src] = self._new_id()
        return self._images[src]

    def link(self, url: str) -> str:
        if url not in self._links:
            self._links[url] = self._new_id()
        return self._links[url]

    def entries(self) -> list[tuple[str, str, str, bool]]:
        out = [(rid, T_IMAGE, src, False) for src, rid in self._images.items()]
        out += [(rid, T_HYPERLINK, url, True) for url, rid in self._links.items()]
        return out


def collect_rels_ids(rels_root: ET.Element | None) -> set[str]:
    ids: set[str] = set()
    if rels_root is not None:
        for el in rels_root:
            if el.tag == _PKG_REL_ + "Relationship" and el.get("Id"):
                ids.add(el.get("Id"))
    return ids


def build_rels(original: bytes | None, plan: RelsPlan) -> bytes:
    root = None
    if original:
        try:
            root = ET.fromstring(original)
        except ET.ParseError:
            root = None
    if root is None or root.tag != _PKG_REL_ + "Relationships":
        root = ET.Element(_PKG_REL_ + "Relationships")
    entries = plan.entries()
    if not entries and original:
        return original                      # 无新增：原字节原样回写
    for rid, type_, target, external in entries:
        el = ET.SubElement(root, _PKG_REL_ + "Relationship")
        el.set("Id", rid)
        el.set("Type", type_)
        el.set("Target", target)
        if external:
            el.set("TargetMode", "External")
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


# -- media geometry (headers only; bytes never leave the module) ------------------------

def media_emu(data: bytes) -> tuple[int, int]:
    """(cx, cy) in EMU from a raster header; honest fallback when unknown."""
    w = h = 0
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
        elif data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
        elif data[:2] == b"\xff\xd8":                     # JPEG: scan SOFn
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0x01, 0x02) or 0xD0 <= marker <= 0xD9:
                    i += 2
                    continue
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    break
                seg = struct.unpack(">H", data[i + 2:i + 4])[0]
                i += 2 + seg
        elif data[:2] == b"BM":
            w, hh = struct.unpack("<II", data[18:26])
            h = hh & 0x7FFFFFFF
    except (struct.error, IndexError):
        w = h = 0
    if not (w and h):
        w, h = 640, 480                          # 报不出尺寸：按常见小图占位
    w, h = min(w, _MAX_IMG_PX), min(h, _MAX_IMG_PX)
    return w * _PX_EMU, h * _PX_EMU


# -- blocks -> document.xml --------------------------------------------------------------

def _run_el(parent: ET.Element, run: dict[str, Any], plan: RelsPlan,
            sizes: dict[str, tuple[int, int]], img_seq: list[int]) -> None:
    if run.get("img"):
        src = run.get("src")
        if not isinstance(src, str) or not _src_ok(src):
            return                               # 无从指回：宁缺不伪
        rid = plan.image(src)
        cx, cy = sizes.get(src) or media_emu(b"")
        img_seq[0] += 1
        did = 10_000 + img_seq[0]
        drawing = ET.SubElement(parent, W_ + "drawing")
        inline = ET.SubElement(drawing, WP_ + "inline")
        for k in ("distT", "distB", "distL", "distR"):
            inline.set(k, "0")
        ET.SubElement(inline, WP_ + "extent", {"cx": str(cx), "cy": str(cy)})
        ET.SubElement(inline, WP_ + "docPr", {"id": str(did), "name": f"图片 {did}"})
        graphic = ET.SubElement(inline, A_ + "graphic")
        gdata = ET.SubElement(graphic, A_ + "graphicData", {"uri": PIC})
        pic = ET.SubElement(gdata, PIC_ + "pic")
        nv = ET.SubElement(pic, PIC_ + "nvPicPr")
        ET.SubElement(nv, PIC_ + "cNvPr", {"id": str(did), "name": src})
        ET.SubElement(nv, PIC_ + "cNvPicPr")
        fill = ET.SubElement(pic, PIC_ + "blipFill")
        blip = ET.SubElement(fill, A_ + "blip")
        blip.set(R_ + "embed", rid)
        stretch = ET.SubElement(fill, A_ + "stretch")
        ET.SubElement(stretch, A_ + "fillRect")
        spr = ET.SubElement(pic, PIC_ + "spPr")
        xfrm = ET.SubElement(spr, A_ + "xfrm")
        ET.SubElement(xfrm, A_ + "off", {"x": "0", "y": "0"})
        ET.SubElement(xfrm, A_ + "ext", {"cx": str(cx), "cy": str(cy)})
        prst = ET.SubElement(spr, A_ + "prstGeom", {"prst": "rect"})
        ET.SubElement(prst, A_ + "avLst")
        return
    text = run.get("s")
    if not isinstance(text, str) or not text:
        return
    r = ET.SubElement(parent, W_ + "r")
    fmt = [(k, tag) for k, tag in (("b", "b"), ("i", "i"), ("k", "strike")) if run.get(k)]
    if fmt:
        rpr = ET.SubElement(r, W_ + "rPr")
        for k, tag in fmt:
            ET.SubElement(rpr, W_ + tag)
    t = ET.SubElement(r, W_ + "t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text


def _para_el(parent: ET.Element, runs: list[dict[str, Any]], plan: RelsPlan,
             sizes: dict[str, tuple[int, int]], img_seq: list[int],
             style: str | None = None, prefix: str | None = None) -> None:
    p = ET.SubElement(parent, W_ + "p")
    if style:
        ppr = ET.SubElement(p, W_ + "pPr")
        ET.SubElement(ppr, W_ + "pStyle", {W_ + "val": style})
    if prefix:
        _run_el(p, {"s": prefix}, plan, sizes, img_seq)
    i, n = 0, len(runs or [])
    while i < n:
        r = runs[i]
        a = r.get("a")
        if isinstance(a, str) and _SAFE_HREF.match(a):
            j = i
            while j < n and runs[j].get("a") == a:
                j += 1
            hl = ET.SubElement(p, W_ + "hyperlink")
            hl.set(R_ + "id", plan.link(a))
            for rr in runs[i:j]:
                _run_el(hl, rr, plan, sizes, img_seq)
            i = j
        else:
            _run_el(p, r, plan, sizes, img_seq)
            i += 1


def build_document_xml(blocks: list[dict[str, Any]], plan: RelsPlan,
                       sizes: dict[str, tuple[int, int]],
                       sect_pr: ET.Element | None) -> bytes:
    """Rebuild word/document.xml. Lists become literal「- 」paragraphs (no
    numbering dependency), headings reuse the stock HeadingN styles, the
    original sectPr (page size/margins) is carried over untouched."""
    doc = ET.Element(W_ + "document")
    body = ET.SubElement(doc, W_ + "body")
    img_seq = [0]
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        t = b.get("t")
        if t == "h":
            lvl = min(6, max(1, int(b.get("l") or 1)))
            _para_el(body, b.get("r"), plan, sizes, img_seq, style=f"Heading{lvl}")
        elif t == "p":
            _para_el(body, b.get("r"), plan, sizes, img_seq)
        elif t == "ul":
            for item in b.get("items") or []:
                _para_el(body, item, plan, sizes, img_seq, prefix="- ")
        elif t == "table":
            tbl = ET.SubElement(body, W_ + "tbl")
            for row in b.get("rows") or []:
                tr = ET.SubElement(tbl, W_ + "tr")
                for cell in row or []:
                    tc = ET.SubElement(tr, W_ + "tc")
                    _para_el(tc, cell, plan, sizes, img_seq)
    if sect_pr is not None:
        body.append(sect_pr)
    return ET.tostring(doc, encoding="UTF-8", xml_declaration=True)
