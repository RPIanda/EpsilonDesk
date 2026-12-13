"""ELY 终端设置面（E 包 批㊼）：把上游 ``src/settings/mod.rs`` 的字段、默认值、量程与
报错文案逐条搬到 Python，落盘为一份 JSON。

为什么值得逐条搬：判据是「主题、字体、配色沿用它仓库的，一个都不要改」。观感面（色板/字体）
已经由 ``ely_themes`` + ``scripts/gen_ely_themes.py`` 钉死；这里钉的是**那些值的旋钮本身**——
默认值、允许区间、越界时的说法。三处刻意照抄上游，不做“更友好”的改写：

* 默认值（mod.rs:88–114）：`JetBrains Mono` 13 / 行高 1.2 / 连字开 / Block 光标且闪 /
  透明度 0.88 / blur 开 / padding 10×8 / scrollback 10000 / 两栏 240 / 窗 1200×760。
* 区间（mod.rs:117–123）：字号 6–72、行高 1.0–2.0、透明度 0.3–1.0、padding 0–64、
  scrollback 0–100000、栏宽 160–960、窗 100–16384。
* 报错文案（settings/mod.rs 的 `within` + tests 的三条断言）：
  `line_height is 2.5, outside 1 to 2`、`scrollback is 100001, outside 0 to 100000`、
  `theme is "x", no built-in theme`、`font_family is empty`——整数不带 `.0`，这是 Rust 的
  `{}` 打印口径，前端直接把这句原样显示给用户。

上游还有两条我们这侧**故意没有**的：`option_as_alt`（macOS 专属，spec §5.3 标「仅 macOS
显示」）与 Omarchy 主题跟随（Linux 全局主题，本机没有那个包）。字段照收但前端不显示，
Omarchy 的 id 则不进 `known` 名单——不假装支持。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from . import ely_themes

__all__ = ["APP_DEFAULT_THEME", "Settings", "SettingsError", "load", "path", "save", "STATE_NAME"]

STATE_NAME = "ely-settings.json"

#: 本产品的缺省配色（2026-12-13 用户口径「默认 Tokyo Night，整屏深色」）。
#: 与 ``ely_themes.DEFAULT_ID`` 分开：那个常量是上游 Ely 镜像语义（catppuccin-mocha），
#: 主题清单与 ``/ely/themes`` 的 ``themes`` 数组仍按上游口径走；这里只决定**这台机器
#: 第一次打开桌面**用哪一款。已有 ``ely-settings.json`` 的机器不受影响（指针已落盘）。
APP_DEFAULT_THEME = "tokyo-night"

#: 与 mod.rs:117–123 同一张量程表（字段名 → (下界, 上界)）。
RANGES: dict[str, tuple[float, float]] = {
    "font_size": (6.0, 72.0),
    "line_height": (1.0, 2.0),
    "background_opacity": (0.3, 1.0),
    "padding_x": (0.0, 64.0),
    "padding_y": (0.0, 64.0),
    "scrollback": (0, 100000),
    "sessions_width": (160.0, 960.0),
    "panel_width": (160.0, 960.0),
    "window_width": (100.0, 16384.0),
    "window_height": (100.0, 16384.0),
}

CURSOR_STYLES = ("block", "bar", "underline", "hollow")      # mod.rs:24–30
START_IN = ("home", "session")                                # mod.rs:16–20
PANEL_TABS = ("git", "files")                                 # mod.rs:46–50
OPTION_AS_ALT = ("off", "left", "right", "both")              # mod.rs:35–41（macOS 项，前端不显示）


class SettingsError(ValueError):
    """一条不合法的值；``str(exc)`` 即可直接给用户看（文案与上游同形）。"""


def _num(value: float | int) -> str:
    """Rust `{}` 打印 f32 的口径：整数值不带小数点。"""
    f = float(value)
    return str(int(f)) if f.is_integer() else repr(f)


@dataclass
class Settings:
    """上游 `Settings` 的逐字段端口（serde 的 snake_case 名字直接当 JSON 键）。"""

    shell: str = ""
    start_in: str = "home"
    theme: str = APP_DEFAULT_THEME
    dark_theme: str | None = None
    font_family: str = "JetBrains Mono"
    font_size: float = 13.0
    line_height: float = 1.2
    ligatures: bool = True
    cursor_style: str = "block"
    cursor_blink: bool = True
    background_opacity: float = 0.88
    background_blur: bool = True
    padding_x: float = 10.0
    padding_y: float = 8.0
    scrollback: int = 10_000
    option_as_alt: str = "off"
    copy_on_select: bool = False
    show_sessions: bool = True
    show_panel: bool = True
    panel: str = "git"
    sessions_width: float = 240.0
    panel_width: float = 240.0
    window_width: float = 1200.0
    window_height: float = 760.0

    # --- 校验 ---------------------------------------------------------------
    def validate(self) -> None:
        """`Settings::validate`（mod.rs:126–152）逐条搬；第一条不合格即抛。"""
        for name, (low, high) in RANGES.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise SettingsError(f"{name} is not a number")
            if not (low <= float(value) <= high):
                raise SettingsError(f"{name} is {_num(value)}, outside {_num(low)} to {_num(high)}")
        for name, allowed in (("start_in", START_IN), ("cursor_style", CURSOR_STYLES),
                              ("panel", PANEL_TABS), ("option_as_alt", OPTION_AS_ALT)):
            if getattr(self, name) not in allowed:
                raise SettingsError(f"{name} is {json.dumps(getattr(self, name))},"
                                    f" not one of {list(allowed)}")
        for name in ("theme", "dark_theme"):
            value = getattr(self, name)
            if value is not None and not ely_themes.known(value):
                # 上游用 {:?} 打印 ⇒ 双引号；Python 的 !r 是单引号，这里对齐成 JSON 形状
                raise SettingsError(f"{name} is {json.dumps(value)}, no built-in theme")
        if not self.font_family.strip():
            raise SettingsError("font_family is empty")
        if self.shell and not _executable(self.shell):
            raise SettingsError(f"{self.shell} is not a runnable program")

    def to_dict(self) -> dict:
        return asdict(self)

    # --- 上游 themes::chosen 的口径（mod.rs:140–149） -----------------------
    def chosen_theme(self, dark: bool) -> str:
        """只有系统外观真是深色时才取 `dark_theme`，否则用 `theme`。"""
        return self.dark_theme if (self.dark_theme and dark) else self.theme


def _executable(shell: str) -> bool:
    """`program_path`（mod.rs:155–172）的等价：要么是全路径的文件，要么是 PATH 里的裸名。

    POSIX 用 X_OK；Windows 没有 X_OK 语义，退化成「存在且是文件」，并补试 PATHEXT 后缀。
    """
    path = Path(shell)
    if path.is_absolute() or len(path.parts) > 1:
        if not path.is_file():
            return False
        return True if os.name == "nt" else os.access(path, os.X_OK)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        base = Path(folder).expanduser() / shell
        if base.is_file():
            return True
        if os.name == "nt":
            for ext in (os.environ.get("PATHEXT") or ".EXE").split(os.pathsep):
                if base.with_suffix(ext.lower()).is_file():
                    return True
    return False


def path() -> Path:
    """设置落点：借用 fs_index 的状态目录（同一套优先级与“不可写就退到用户目录”判定）。

    `resolve_state_dir()` 返回的是**库文件路径**，所以取它的父目录当状态目录——
    不另起一套优先级，免得两份状态文件落在不同地方。
    """
    from .fs_index import resolve_state_dir
    return Path(resolve_state_dir()).parent / STATE_NAME


def load(override: Path | None = None) -> Settings:
    """读盘；缺字段取默认（上游 `#[serde(default)]`），多字段判废（`deny_unknown_fields`）。"""
    target = override or path()
    if not target.is_file():
        return Settings()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()          # 读不动就当没存过，别把启动拖死
    return from_dict(raw)


def from_dict(raw: dict) -> Settings:
    if not isinstance(raw, dict):
        raise SettingsError("settings must be an object")
    known = {f.name for f in fields(Settings)}
    extra = sorted(set(raw) - known)
    if extra:
        raise SettingsError(f"unknown field {extra[0]!r}")
    clean = dict(raw)
    if clean.get("dark_theme") == "":
        clean["dark_theme"] = None
    settings = Settings(**{k: v for k, v in clean.items() if k in known})
    settings.validate()
    return settings


def save(settings: Settings, override: Path | None = None,
         drop: tuple[str, ...] = ()) -> Path:
    """落盘。``drop`` 列出的键**不写进文件**（值仍然过校验）。

    用途只有一个：字体那四格住在 ``assets/themes/<id>/theme.json``，不该在这份文件里
    再存一份（2026-12-12 用户口径「单一来源」）。留空＝上游镜像的原样行为。
    """
    settings.validate()
    target = override or path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    payload = {k: v for k, v in settings.to_dict().items() if k not in drop}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, target)
    return target
