"""ELY 终端主题的读法与清单（E 包 批㊼，2026-11-13 用户口径「主题字体配色沿用它仓库的，一个都不要改」）。

这一模块**不存色值**：十二份主题的 22 个色全部来自 ``web/desk/assets/ely/themes/``
里按字节复制进来的上游文件（sha256 与 ``tmp/re/ely/elyterminal/assets/themes/*`` 逐一对齐，
tests/test_ely_themes.py 钉死）。解析规则照上游 ``src/themes/mod.rs:178–235`` 逐条搬：

* Ghostty 的 ``key = value`` 行式；空行跳过，按**第一个** ``=`` 劈键值；
* ``palette`` 的键要再劈一次拿下标，下标必须 < 16，否则整份文件判废；
* 角色键 ``background / foreground / cursor-color / cursor-text /
  selection-background / selection-foreground`` **缺一即失败**（上游同样 ensure 六个）；
* 颜色只接 ``#rrggbb``，六位之外一律报错，不做「宽容解析」；
* 同名键取**第一次**出现（上游 ``keys.iter().find``），重复的 palette 下标后者覆盖前者。

`ely-dark` / `ely-light` 曾作为「上游内置款」登记在清单最前，但它们的 16+6 色住在
未随附的 Ely 组件库（``ely_gpui_component::theme::Palette::dark/light``）里，本机
永远拿不到色值——只能空着标「待核」，用户在主题格里点了什么也看不见。2026-11-21
用户口径「做减法」把这两条删掉：清单只留有值的 12 款，正好铺满 3×4 格。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "DEFAULT_ID", "ROLE_KEYS", "Theme", "ThemeError", "all_themes", "default_id",
    "find", "known", "load_file", "themes_root",
]

#: 上游 FILES 表里有随附色值的那十二款，顺序即清单顺序（mod.rs:46–108 去掉 Ely 两款）。
FILE_IDS: tuple[tuple[str, str], ...] = (
    ("catppuccin-mocha", "Catppuccin Mocha"),
    ("catppuccin-macchiato", "Catppuccin Macchiato"),
    ("catppuccin-frappe", "Catppuccin Frappé"),
    ("catppuccin-latte", "Catppuccin Latte"),
    ("tokyo-night", "Tokyo Night"),
    ("dracula", "Dracula"),
    ("nord", "Nord"),
    ("gruvbox-dark", "Gruvbox Dark"),
    ("rose-pine", "Rosé Pine"),
    ("solarized-light", "Solarized Light"),
    ("one-light", "One Light"),
    ("kanagawa-wave", "Kanagawa Wave"),
)

#: 上游强制的六个角色键（mod.rs:205–211）；顺序即 API 里 roles 的键序。
ROLE_KEYS: tuple[str, ...] = (
    "background", "foreground", "cursor-color", "cursor-text",
    "selection-background", "selection-foreground",
)

#: 默认款：Linux 上若装了 Omarchy 会跟随它，我们这侧没有那个全局，照非 Omarchy 分支走。
DEFAULT_ID = "catppuccin-mocha"

_HEX = re.compile(r"^#([0-9a-fA-F]{6})$")


class ThemeError(ValueError):
    """一份主题文件读不过上游的口径——宁可整份判废，不猜。"""


@dataclass(frozen=True)
class Theme:
    id: str
    name: str
    ansi: tuple[str, ...]          # 16 个 #rrggbb
    roles: dict[str, str]          # 6 个角色色

    def is_dark(self) -> bool:
        """上游 `TerminalTheme::is_dark`：背景 HSL 明度 < 0.5（mod.rs:31–33）。"""
        return _lightness(self.roles["background"]) < 0.5

    @property
    def is_light(self) -> bool:
        return not self.is_dark()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "dark": self.is_dark(),
            "palette": list(self.ansi),
            "roles": dict(self.roles),
        }


def _lightness(color: str) -> float:
    """gpui `Rgba → Hsla` 的 L：(max+min)/2，sRGB 通道归一。"""
    digits = _HEX.match(color).group(1)  # 解析期已验过格式
    r, g, b = (int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return (max(r, g, b) + min(r, g, b)) / 2


def _hex(value: str) -> str:
    """只接 `#rrggbb`（mod.rs:221–235 的 hex()：前缀、长度、十六进制三道门）。"""
    if not _HEX.match(value):
        raise ThemeError(f"`{value}` is not #rrggbb")
    return value.lower()


def load_file(text: str, theme_id: str, name: str) -> Theme:
    """按上游 parse() 的语义读一份 Ghostty 式主题文本。"""
    palette: list[str | None] = [None] * 16
    roles: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if "=" not in line:
            raise ThemeError(f"no `=` in `{line}`")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if key == "palette":
            if "=" not in value:
                raise ThemeError(f"no index in `{line}`")
            index, color = value.split("=", 1)
            try:
                slot = int(index.strip(), 10)
            except ValueError as exc:
                raise ThemeError(f"`{line}`") from exc
            if slot >= 16:
                raise ThemeError(f"palette index {slot} past 15")
            palette[slot] = _hex(color.strip())
            continue
        # 上游 keys.push 全收，取色时 find 命中第一个 ⇒ 同名键先到先得
        roles.setdefault(key, _hex(value))
    missing = [k for k in ROLE_KEYS if k not in roles]
    if missing:
        raise ThemeError(f"no `{missing[0]}`")
    gaps = [i for i, c in enumerate(palette) if c is None]
    if gaps:
        raise ThemeError(f"no palette {gaps[0]}")
    return Theme(id=theme_id, name=name,
                 ansi=tuple(palette), roles={k: roles[k] for k in ROLE_KEYS})


def themes_root() -> Path:
    """vendored 主题文件落点（与 CSS 生成器同源，一份真相）。"""
    return Path(__file__).resolve().parents[3] / "web" / "desk" / "assets" / "ely" / "themes"


def all_themes(root: Path | None = None) -> tuple[Theme, ...]:
    base = root or themes_root()
    out: list[Theme] = []
    for theme_id, name in FILE_IDS:
        path = base / theme_id
        if not path.is_file():
            raise ThemeError(f"bundled theme {theme_id}: missing {path}")
        out.append(load_file(path.read_text(encoding="utf-8"), theme_id, name))
    return tuple(out)


_CACHE: dict[str, tuple[Theme, ...]] = {}


def _registry() -> tuple[Theme, ...]:
    key = str(themes_root())
    if key not in _CACHE:
        _CACHE[key] = all_themes()
    return _CACHE[key]


def find(theme_id: str) -> Theme | None:
    return next((t for t in _registry() if t.id == theme_id), None)


def known(theme_id: str) -> bool:
    """设置项校验口径（mod.rs:124–126 `known`）：内置 12 款才认，Omarchy 不接。"""
    return find(theme_id) is not None


def default_id() -> str:
    return DEFAULT_ID
