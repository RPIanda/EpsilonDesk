"""主题包（E 包 item 4，2026-12-11 用户口径「一份 JSON 生成 CSS 变量、xterm.js 主题、
code-server 颜色；主题包与壁纸、字体绑定」）。

**这里不写色值，只定义「一份包长什么样、怎么判它合格」。** 色值住在
``web/desk/assets/themes/<id>/theme.json``，同一份 JSON 被三个消费者读：

* ``scripts/gen_theme_package.py`` → ``web/desk/css/theme-package.css``（CSS 变量 + @font-face + 壁纸绑定）；
* 同脚本 → ``web/desk/assets/themes/<id>/xterm-theme.json``（xterm.js ``ITheme`` 形状）；
* 同脚本 → ``web/desk/assets/themes/<id>/code-server-colors.json``（VS Code ``workbench.colorCustomizations``）；
* ``api/routes/ely.py`` 与 ``__main__._theme_cli`` → 用 ``theme_font()``/``overlay()`` **现读现给**，
  不再把字体抄进 ``ely-settings.json``（那四个键由 ``strip_font`` 在写盘前摘掉）。

**2026-12-12 用户两条口径钉在本模块**（原话：「字体和配色收成一个单一来源、一处声明就能直接
使用」「整个桌面共用一套主题，同一时间只有一套在生效，不要保留只有某个主题才生效的字体变量」）：

1. 字体的家在 ``theme.json``：族名、中文回退、网格脸覆盖范围、字号、行高、连字全在这一份里，
   栈序由 :func:`font_layer` 一处装配 ⇒ 生成到 CSS。``tokens.css`` 里不许再写死
   ``"Monocraft"``／``"Sarasa Mono SC"``（那等于第二个来源，改一处漏一处）。
   白话：以前是"三处各写一遍字体"，现在是"一处声明、别处只会引用"。
2. 桌面一套主题：字体层挂 ``:root``（:func:`default` 那一款），**不挂** ``html[data-ely-theme="<id>"]``。
   挂在主题块里的后果真发生过——指针指到 catppuccin 那种"只有配色没有包"的主题时，
   中文回退与网格脸整层消失，中文掉成微软雅黑、框线断成虚线。

合格口径与 ``ely_themes`` 同一派：能判废就判废，不猜、不宽容。与 ``ely_themes`` 的分工是
「上游那 12 款一个都不要改」＝ vendored 文件 + ``ely-theme.css``；本模块是**我方另加的一层打包**，
所以 ``upstream_theme`` 一栏若指得到上游同名款，``tests/test_theme_package.py`` 会逐色回对——
基线与上游一致，要偏离必须在 ``deviation`` 里点名登记（改了就是故意改，别让它悄悄漂移）。

``grid_scale_pct`` 是字体段唯一的算式：主字体一格多宽 ÷ 回退字体一格多宽，得出的百分比写进
``@font-face`` 的 ``size-adjust``，让回退字体的**表格线恰好铺满一格**（口径与推导过程见脚本头注）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .ely_settings import RANGES
from .ely_themes import ROLE_KEYS, find as find_upstream

__all__ = [
    "DEFAULT_ID", "FONT_FIELDS", "FONT_KEYS", "Package", "PackageError", "WALLPAPER_KEYS",
    "active", "all_packages", "contrast_ratio", "default", "find", "font_layer",
    "grid_scale_pct", "load_file", "overlay", "packages_root", "pointer", "rel_luminance",
    "strip_font", "theme_font",
]

_HEX = re.compile(r"^#([0-9a-fA-F]{6})$")
_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_FILENAME = re.compile(r"^[A-Za-z0-9._-]+$")
#: 壁纸路径相对 ``web/desk/assets``；允许子目录，但拒绝绝对路径与 ``..``。
_ASSET_PATH = re.compile(r"^[A-Za-z0-9._/-]+$")

TOP_KEYS = (
    "schema", "id", "title", "revision", "author", "license", "upstream_theme",
    "dark", "roles", "ansi", "deviation", "font", "wallpaper",
)
FONT_KEYS = (
    "family", "woff2", "cell_advance_units", "units_per_em",
    "cjk_family", "cjk_woff2", "cjk_advance_units", "cjk_units_per_em",
    "grid_face", "grid_unicode_ranges", "size", "line_height", "ligatures",
)
WALLPAPER_KEYS = ("file", "style", "width", "height", "pixel", "seed")
#: 像素壁纸由生成器画；photo 引用仓库里已有的照片，不复制、不重编码。
WALLPAPER_STYLES = ("pixel-night-skyline", "photo")

#: 本包 schema 版本；不认识的就地判废，别让旧格式的包混进新管线。
SCHEMA = 1


class PackageError(ValueError):
    """一份主题包不合格——宁可整份判废，不猜。"""


@dataclass(frozen=True)
class Package:
    id: str
    title: str
    revision: int
    author: str
    license: str
    upstream_theme: str | None
    dark: bool
    ansi: tuple[str, ...]                 # 16 个 #rrggbb（已归一为小写）
    roles: dict[str, str]
    deviation: tuple[str, ...]
    font: dict[str, object]
    wallpaper: dict[str, object]
    source: Path

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id, "title": self.title, "revision": self.revision,
            "author": self.author, "license": self.license, "dark": self.dark,
            "ansi": list(self.ansi), "roles": dict(self.roles),
            "font": dict(self.font), "wallpaper": dict(self.wallpaper),
        }


def _hex(value: object, where: str) -> str:
    if not isinstance(value, str) or not _HEX.match(value):
        raise PackageError(f"{where} 不是 #rrggbb：{value!r}")
    return value.lower()


def _keys(raw: dict, allowed: tuple[str, ...], where: str) -> None:
    extra = sorted(set(raw) - set(allowed))
    if extra:
        raise PackageError(f"{where} 有不认识的键：{extra}")


def packages_root(root: Path | None = None) -> Path:
    """包目录：与 ``ely_themes.themes_root`` 同款定位（仓库根的 web/desk/assets/themes）。"""
    base = root or Path(__file__).resolve().parents[3] / "web" / "desk" / "assets" / "themes"
    return base


def _int(value: object, where: str, *, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PackageError(f"{where} 得是整数，收到 {value!r}")
    if not (low <= value <= high):
        raise PackageError(f"{where} = {value}，不在 {low}–{high}")
    return value


def _num(value: object, where: str, *, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PackageError(f"{where} 得是数字，收到 {value!r}")
    if not (low <= float(value) <= high):
        raise PackageError(f"{where} = {value}，不在 {low}–{high}")
    return float(value)


def load_file(text: str, source: Path | None = None) -> Package:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PackageError(f"JSON 读不了：{exc}") from exc
    if not isinstance(raw, dict):
        raise PackageError("主题包得是一个对象")
    _keys(raw, TOP_KEYS, "theme.json")

    if raw.get("schema") != SCHEMA:
        raise PackageError(f"schema 只认 {SCHEMA}，收到 {raw.get('schema')!r}")
    pkg_id = raw.get("id")
    if not isinstance(pkg_id, str) or not _ID.match(pkg_id):
        raise PackageError(f"id 得能直接写进 CSS 选择器和 url()：{pkg_id!r}")
    for key in ("title", "author", "license"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise PackageError(f"{key} 不能空着（许可证与署名要随包走）")

    roles_raw = raw.get("roles")
    if not isinstance(roles_raw, dict):
        raise PackageError("roles 得是一个对象")
    _keys(roles_raw, ROLE_KEYS, "roles")
    missing = [k for k in ROLE_KEYS if k not in roles_raw]
    if missing:
        raise PackageError(f"roles 缺键：{missing}")
    roles = {k: _hex(roles_raw[k], f"roles.{k}") for k in ROLE_KEYS}

    ansi_raw = raw.get("ansi")
    if not isinstance(ansi_raw, list) or len(ansi_raw) != 16:
        raise PackageError(f"ansi 得是 16 个色，收到 {len(ansi_raw) if isinstance(ansi_raw, list) else ansi_raw!r}")
    ansi = tuple(_hex(v, f"ansi[{i}]") for i, v in enumerate(ansi_raw))

    deviation = raw.get("deviation", [])
    if not isinstance(deviation, list) or any(not isinstance(v, str) for v in deviation):
        raise PackageError("deviation 得是字符串数组（点名为难听的上游色键）")

    font_raw = raw.get("font")
    if not isinstance(font_raw, dict):
        raise PackageError("font 段缺席：主题包必须绑字体")
    _keys(font_raw, FONT_KEYS, "font")
    for key in FONT_KEYS:
        if key not in font_raw:
            raise PackageError(f"font 缺键：{key}")
    for key in ("family", "cjk_family", "grid_face", "woff2", "cjk_woff2", "grid_unicode_ranges"):
        if not isinstance(font_raw[key], str) or not font_raw[key].strip():
            raise PackageError(f"font.{key} 不能空着")
    for key in ("woff2", "cjk_woff2"):
        if not _FILENAME.match(font_raw[key]) or not font_raw[key].endswith(".woff2"):
            raise PackageError(f"font.{key} 得是个 .woff2 文件名：{font_raw[key]!r}")
    for key in ("family", "cjk_family", "grid_face"):
        if not re.match(r"^[A-Za-z0-9 ._-]+$", font_raw[key]):
            raise PackageError(f"font.{key} 里有 CSS 家族名不接受的字符：{font_raw[key]!r}")
    parse_unicode_ranges(font_raw["grid_unicode_ranges"])   # 写坏了当场判废，别等浏览器静默丢脸
    font = {
        **{k: font_raw[k] for k in ("family", "woff2", "cjk_family", "cjk_woff2",
                                    "grid_face", "grid_unicode_ranges")},
        "cell_advance_units": _int(font_raw["cell_advance_units"], "font.cell_advance_units", low=1, high=4096),
        "units_per_em": _int(font_raw["units_per_em"], "font.units_per_em", low=16, high=16384),
        "cjk_advance_units": _int(font_raw["cjk_advance_units"], "font.cjk_advance_units", low=1, high=4096),
        "cjk_units_per_em": _int(font_raw["cjk_units_per_em"], "font.cjk_units_per_em", low=16, high=16384),
        # 字号/行高/连字与 ely_settings 同一把尺，免得包写了设置层不收的值。
        "size": _int(font_raw["size"], "font.size",
                     low=int(RANGES["font_size"][0]), high=int(RANGES["font_size"][1])),
        "line_height": _num(font_raw["line_height"], "font.line_height",
                            low=RANGES["line_height"][0], high=RANGES["line_height"][1]),
        "ligatures": bool(font_raw["ligatures"]),
    }

    wall_raw = raw.get("wallpaper")
    if not isinstance(wall_raw, dict):
        raise PackageError("wallpaper 段缺席：主题包必须绑壁纸")
    _keys(wall_raw, WALLPAPER_KEYS, "wallpaper")
    for key in ("file", "style"):
        if key not in wall_raw or not isinstance(wall_raw[key], str) or not wall_raw[key].strip():
            raise PackageError(f"wallpaper.{key} 不能空着")
    wall_file = wall_raw["file"]
    if (not _ASSET_PATH.match(wall_file) or wall_file.startswith("/")
            or ".." in wall_file.split("/")):
        raise PackageError(f"wallpaper.file 得是 assets 下的相对路径：{wall_file!r}")
    if wall_raw["style"] not in WALLPAPER_STYLES:
        raise PackageError(f"wallpaper.style 只认 {WALLPAPER_STYLES}，收到 {wall_raw['style']!r}")
    wallpaper = {
        "file": wall_file, "style": wall_raw["style"],
        "width": _int(wall_raw.get("width", 1920), "wallpaper.width", low=320, high=8192),
        "height": _int(wall_raw.get("height", 1080), "wallpaper.height", low=200, high=8192),
        "pixel": _int(wall_raw.get("pixel", 20), "wallpaper.pixel", low=2, high=128),
        "seed": _int(wall_raw.get("seed", 0), "wallpaper.seed", low=0, high=2**31 - 1),
    }

    upstream = raw.get("upstream_theme")
    if upstream is not None and (not isinstance(upstream, str) or not _ID.match(upstream)):
        raise PackageError(f"upstream_theme 得是个主题 id：{upstream!r}")

    pkg = Package(
        id=pkg_id, title=raw["title"], revision=_int(raw.get("revision", 1), "revision", low=1, high=10**6),
        author=raw["author"], license=raw["license"], upstream_theme=upstream,
        dark=bool(raw.get("dark", True)), ansi=ansi, roles=roles,
        deviation=tuple(deviation), font=font, wallpaper=wallpaper,
        source=source or Path(f"<memory:{pkg_id}>"),
    )
    return pkg


def grid_scale_pct(pkg: Package, *, digits: int = 4) -> float:
    """回退字体要放大多少百分比才与主字体同格：``(主 adv/em) ÷ (回退 adv/em) × 100``。

    Monocraft 720/1080 = 0.6667em，Sarasa 500/1000 = 0.5em ⇒ 133.3333%。
    这一步是「表格线连得起来」的全部机关：不放大时 ─ 的墨迹宽 0.5em，落在
    0.6667em 的格子里，一条横线就成了一段段虚线。
    """
    main = pkg.font["cell_advance_units"] / pkg.font["units_per_em"]
    alt = pkg.font["cjk_advance_units"] / pkg.font["cjk_units_per_em"]
    if alt <= 0:
        raise PackageError("回退字体的 advance 不是正数")
    return round(main / alt * 100, digits)


_RANGE = re.compile(r"^U\+([0-9A-Fa-f]{1,6})(?:-([0-9A-Fa-f]{1,6}))?$")


def parse_unicode_ranges(text: str) -> list[tuple[int, int]]:
    """把 CSS 的 ``unicode-range`` 写法拆成闭区间列表。

    只收 ``U+XXXX`` 与 ``U+XXXX-YYYY`` 两种（够用，且都能一眼核）；写坏了当场判废——
    浏览器会静默丢掉整条 @font-face，网格脸没了却没人知道。
    """
    out: list[tuple[int, int]] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        m = _RANGE.match(part)
        if not m:
            raise PackageError(f"grid_unicode_ranges 有一段看不懂：{part!r}")
        lo = int(m.group(1), 16)
        hi = int(m.group(2), 16) if m.group(2) else lo
        if hi < lo or hi > 0x10FFFF:
            raise PackageError(f"grid_unicode_ranges 的区间反了或越界：{part!r}")
        out.append((lo, hi))
    if not out:
        raise PackageError("grid_unicode_ranges 一段都没有")
    return out


def grid_ranges(pkg: Package) -> list[tuple[int, int]]:
    """这份包的网格脸接管了哪些码位（生成器与测试共用这一处解析）。"""
    return parse_unicode_ranges(str(pkg.font["grid_unicode_ranges"]))


def upstream_matches(pkg: Package) -> list[str]:
    """包与上游同名款的 22 色回对：返回不一致的键名（全对则空表）。

    ``deviation`` 里点名的键不算错——那是「故意改的」，登记过就放行，但仍会被打印出来。
    """
    theme = find_upstream(pkg.upstream_theme or pkg.id)
    if theme is None:
        return []
    want = {f"ansi[{i}]": v for i, v in enumerate(theme.ansi)}
    want.update({f"roles.{k}": v for k, v in theme.roles.items()})
    got = {f"ansi[{i}]": v for i, v in enumerate(pkg.ansi)}
    got.update({f"roles.{k}": v for k, v in pkg.roles.items()})
    return [k for k, v in want.items()
            if k not in set(pkg.deviation) and got.get(k, "").lower() != v.lower()]


def rel_luminance(color: str) -> float:
    """WCAG 相对亮度（sRGB）。"""
    chans = []
    for i in (1, 3, 5):
        c = int(color[i:i + 2], 16) / 255
        chans.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = chans
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: str, b: str) -> float:
    """WCAG 对比度，1.0–21.0。字号整数、色值不改的前提下，这是「看得清」的唯一硬证。"""
    la, lb = rel_luminance(a), rel_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def theme_font(pkg: Package) -> dict[str, object]:
    """给 ``_theme_cli`` 与设置接口的那一份字体绑定（键名对齐 ely_settings 的字段）。

    2026-12-12 用户口径之后，这是**读**字体的正门：``ely-settings.json`` 里不再存
    ``font_family/font_size/line_height/ligatures`` 四个键（见 ``FONT_FIELDS`` 与
    ``strip_font``），谁要字体就来这儿问，答案只可能来自 ``theme.json``。
    """
    return {
        "font_family": pkg.font["family"],
        "font_size": pkg.font["size"],
        "line_height": pkg.font["line_height"],
        "ligatures": pkg.font["ligatures"],
    }


# ------------------------------------------------------------ 唯一主题口径 ----

#: 整个桌面**同一时间只有一套主题**（2026-12-12 用户口径：桌面壳、终端、所有 app、
#: 窗口标题共用，不按主题块也不按应用分叉）。这一枚就是仓库里那份"当前主题"，
#: 字体层（族名／栈序／字号／行高／连字／网格脸范围）只由它的 ``theme.json`` 生成一份。
#: 换主题＝ ``python -m edesk theme <id>`` 改指针；带包的款连字色壁纸一起走。
DEFAULT_ID = "tokyo-night"

#: 住在主题里、不该再抄进 ``ely-settings.json`` 的字段（"分散配置"就是这一族）。
FONT_FIELDS = ("font_family", "font_size", "line_height", "ligatures")

#: 系统兜底链。**不是**第二处配置：包里那两款字体没装上／woff2 解码失败时才有它出场。
#: 要换字体只改 ``theme.json`` 的 ``font.family`` / ``font.cjk_family``，这里一个字不用动。
_MONO_TAIL = 'ui-monospace, "DejaVu Sans Mono", "Liberation Mono", "Cascadia Mono", Consolas, monospace'
_UI_TAIL = '-apple-system, "SF Pro Text", "Segoe UI Variable Text", "Segoe UI", system-ui, monospace'
_CJK_TAIL = '"PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif'


def default(root: Path | None = None) -> Package | None:
    """仓库里那一套主题（``DEFAULT_ID``）。包不在就回 ``None``，让上层诚实降级。"""
    return find(DEFAULT_ID, root)


def pointer(root: Path | None = None) -> str:
    """本机指针：``ely-settings.json`` 的 ``theme`` 那一格；读不动回 ``DEFAULT_ID``。

    只当"这台机器选了哪一款配色"，不当字体真值——字体永远按 ``default()`` 那份走。
    """
    from .ely_settings import load          # 惰性：本模块被 ely_settings 的链上引到过

    try:
        return load().theme or DEFAULT_ID
    except Exception:                        # 状态目录不可写/文件判废都不该拖死渲染
        return DEFAULT_ID


def active(root: Path | None = None) -> Package | None:
    """指针指向的那款包；指针指向一款"只有配色没有包"的主题时，回仓库默认那款。

    白话：这样即使把配色切成 catppuccin 那一族（没有字体声明），字体层也**不会丢**——
    这正是 2026-12-12 用户要修的那条「换个主题字体就没了」。
    """
    return find(pointer(root), root) or default(root)


def font_layer(pkg: Package) -> dict[str, str]:
    """CSS 字体变量的**唯一装配点**：生成器写进 ``theme-package.css``，别处不再拼栈。

    三条纪律：
    * 族名只从 ``pkg.font`` 来（= ``theme.json`` 一份声明），尾巴那串是系统兜底；
    * 只挂 ``:root``，不挂 ``html[data-ely-theme="<id>"]``——挂在主题块里＝只有那款
      主题才有字体，换一款就掉回系统黑体（已发生过的事故，见 gen_theme_package 头注）；
    * 所有 app 共用这一组 var，没有"终端专用一套、播放器专用一套"。
    """
    f = pkg.font
    mono = f'"{f["family"]}", "{f["cjk_family"]}", {_MONO_TAIL}'
    return {
        "--font-mono": mono,
        "--font-cjk": f'"{f["cjk_family"]}", {_CJK_TAIL}',
        "--font-ui": f'"{f["family"]}", "{f["cjk_family"]}", {_UI_TAIL}',
        "--font-body": "var(--font-mono)",
        "--term-font": f'"{f["family"]}"',
        "--term-font-cjk": f'"{f["cjk_family"]}"',
        "--term-font-grid": f'"{f["grid_face"]}"',
        "--term-size": f"{f['size']}px",
        "--term-lh": _fmt(f["line_height"]),
        # 连字没有「一个属性」能表达：CSS 侧要的是 font-variant-ligatures 的那串值。
        # 关＝上游 baseline 那四条 no-*（连 required 之外的全关，与 components.css:1020 同写）；
        # 开＝normal。前端 termLigatures 那个属性从这一格读，不再从设置文件读。
        "--term-ligatures": ("normal" if f["ligatures"] else
                             "no-common-ligatures no-discretionary-ligatures "
                             "no-historical-ligatures no-contextual"),
    }


def _fmt(value: object) -> str:
    """Rust/JSON 口径的数：整数不带小数点，倍数原样。"""
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


def overlay(settings, pkg: Package | None = None):
    """把 ``theme.json`` 的字体绑定盖到一份 Settings 上（返回新对象，不落盘）。"""
    from dataclasses import replace

    pkg = pkg if pkg is not None else default()
    if pkg is None:
        return settings
    return replace(settings, **{k: v for k, v in theme_font(pkg).items()})


def strip_font(payload: dict) -> dict:
    """写盘前把字体四键摘掉——``ely-settings.json`` 里不该再有字体配置。"""
    return {k: v for k, v in payload.items() if k not in FONT_FIELDS}


_registry: tuple[Package, ...] | None = None


def all_packages(root: Path | None = None) -> tuple[Package, ...]:
    """按 id 排序读全部包。``root`` 给了就绕开缓存（单测拿临时目录用）。"""
    global _registry
    base = packages_root(root)
    if _registry is not None and root is None:
        return _registry
    if not base.is_dir():
        return ()
    out = []
    for child in sorted(base.iterdir()):
        f = child / "theme.json"
        if child.is_dir() and f.is_file():
            out.append(load_file(f.read_text(encoding="utf-8"), f))
    out.sort(key=lambda p: p.id)
    if root is None:
        _registry = tuple(out)
    return tuple(out)


def find(pkg_id: str, root: Path | None = None) -> Package | None:
    for p in all_packages(root):
        if p.id == pkg_id:
            return p
    return None
