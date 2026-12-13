"""SAT：桌面唤起绑定（一条快捷键 → 一个应用/命令行）。

产品口径（2026-11-21 用户拍板）：这是**后台命令**，不是窗口里的输入框——
操作者在自己的终端里敲

    python -m edesk sat Ctrl+Alt+S htop

绑定就落盘了；下次（以及刷新后的）桌面里按下这把键，桌面壳开一扇 TUI 框架窗
并在里面跑 ``htop``。窗内从此没有任何命令输入格。

三条边界：

* **一份全局表**：绑定不属于某个用户或某扇窗，谁按下这把键就在自己的会话里跑
  这一行。写权限只有本机 CLI（文件落在状态目录，服务侧只读），所以不存在
  「远程访客改了你的快捷键」这条路；反过来说，命令是全局的——面板给别人登录
  用时，他按同一把键跑的也是这一行。
* **命令不经过 shell 解析**：存的是原样一行，桌面壳把它喂给已经开好的 PTY，
  由用户自己的 shell 解释。后端不 exec、不拼接、不判断，因此没有注入面。
* **读不到就回空表**：文件缺失/损坏一律当「没配过」，绝不把桌面启动拖死
  （与 ``ely_settings.load`` 同一条口径）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "STATE_NAME",
    "SatError",
    "Binding",
    "normalize_keys",
    "path",
    "load",
    "save",
    "set_binding",
    "remove_binding",
]

#: 状态目录里的文件名（主机级一份，见 :func:`path`）。
STATE_NAME = "sat.json"

#: 显式指路用（测试与特殊场景）；正常配置不需要设它。
ENV_SAT_PATH = "EDESK_SAT"

#: 修饰键别名 → 规范名。顺序即书写顺序，比较与展示都按它排。
_MOD_ORDER = ("ctrl", "alt", "shift", "meta")
_MOD_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "option": "alt",
    "shift": "shift",
    "meta": "meta", "cmd": "meta", "command": "meta", "super": "meta",
    "win": "meta", "windows": "meta",
}

#: 允许的非字母键名（``code`` 与 ``key`` 两种写法都收）。
_KEY_NAMES = {
    "space", "tab", "enter", "return", "escape", "esc",
    "left", "right", "up", "down", "home", "end", "pageup", "pagedown",
    "minus", "equal", "slash", "backslash", "comma", "period", "semicolon",
    "quote", "backtick",
}


class SatError(ValueError):
    """绑定写不进去：键位不合法或命令为空。CLI 原样打印这句话。"""


@dataclass(frozen=True)
class Binding:
    keys: str          # 规范形态，如 "ctrl+alt+s"
    command: str       # 原样一行，交给用户自己的 shell
    label: str = ""    # 展示名，留空则由 command 派生

    def to_dict(self) -> dict:
        return {"keys": self.keys, "command": self.command,
                "label": self.label or self.command}


def normalize_keys(raw: str) -> str:
    """``"Ctrl-Alt S"`` / ``"ctrl+alt+shift+s"`` → ``"ctrl+alt+shift+s"``；
    ``"Win"`` / ``"Super"`` → ``"meta"``，``"Super+Alt"`` → ``"meta+alt"``。

    分隔符接受 ``+ - 空格``；修饰键按固定顺序重排、去重；主键最多一个，
    且至少带一个 ctrl/alt/meta（只按 Shift 太容易和打字撞车）。

    裸修饰键（无主键）是 2026-11-27 用户口径「SAT 键就是 Windows 的 Win 键 /
    Linux 的 Super 键」开的一个口子，但**只认含 Meta 的那几种**：Ctrl / Alt /
    Shift 单按在打字与游戏里天天发生，绑上去等于随机开窗。
    """
    parts = [p for p in str(raw or "").lower().replace("-", "+").replace(" ", "+").split("+") if p]
    if not parts:
        raise SatError("快捷键为空，例：Ctrl+Alt+S")
    mods: list[str] = []
    keys: list[str] = []
    for part in parts:
        alias = _MOD_ALIASES.get(part)
        if alias:
            if alias not in mods:
                mods.append(alias)
        else:
            keys.append(part)
    if len(keys) > 1:
        raise SatError(f"主键最多一个，收到 {keys}")
    if not any(m in mods for m in ("ctrl", "alt", "meta")):
        raise SatError("至少要带 Ctrl / Alt / Meta 之一，免得和打字撞键")
    ordered = [m for m in _MOD_ORDER if m in mods]
    if not keys:
        if "meta" not in mods:
            raise SatError("不带主键的绑定只认 Win/Super（Meta）；"
                           "Ctrl / Alt / Shift 单按太容易和打字撞键")
        return "+".join(ordered)
    key = keys[0]
    if not (len(key) == 1 and key.isascii() and key.isalnum()
            or key in _KEY_NAMES or (key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12)):
        raise SatError(f"不认识的键名 {key!r}（可用：字母、数字、F1-F12、"
                       f"{'、'.join(sorted(_KEY_NAMES))}）")
    return "+".join(ordered + [key])


def path(override: Path | str | None = None) -> Path:
    """绑定表落点：**主机级一份**，与在哪个目录敲命令、服务用哪个状态目录都无关。

    用户口径（2026-11-21）：「只要在这台主机上有这个项目，执行一条命令就配好了」
    ——所以它不能跟着 ``$EDESK_STATE_DIR`` 走：开发机上服务被 dev_serve 指到
    ``.dev-state/lib``，而操作者另开的终端没有那个环境变量，两边各写一份永远对不上
    （落实当天实测到：CLI 落 ``~/.edesk``、服务读 ``.dev-state/lib``）。
    固定到用户级状态目录，CLI 与服务读的是同一个文件：

    * Windows：``%USERPROFILE%\\.edesk\\sat.json``；
    * POSIX：``$XDG_STATE_HOME/edesk``，缺省 ``~/.local/state/edesk``；
    * ``EDESK_SAT`` 与显式 override 只给测试和特殊场景指路用。
    """
    if override:
        return Path(os.fspath(override)).expanduser()
    env = os.environ.get(ENV_SAT_PATH)
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        base = Path.home() / ".edesk"
    else:
        xdg = Path(os.environ.get("XDG_STATE_HOME")
                   or os.path.join(os.path.expanduser("~"), ".local", "state"))
        base = xdg / "edesk"
    return base / STATE_NAME


def load(override: Path | str | None = None) -> list[Binding]:
    target = override or path()
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("bindings") if isinstance(raw, dict) else raw
    out: list[Binding] = []
    if not isinstance(rows, list):
        return []
    for item in rows:
        if not isinstance(item, dict):
            continue
        try:
            keys = normalize_keys(item.get("keys", ""))
        except SatError:
            continue                       # 手改坏的那条跳过，别连累其余绑定
        command = str(item.get("command") or "").strip()
        if not command:
            continue
        out.append(Binding(keys, command, str(item.get("label") or "")))
    return out


def save(bindings: list[Binding], override: Path | str | None = None) -> Path:
    target = Path(os.fspath(override or path())).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"bindings": [b.to_dict() for b in bindings]}
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def set_binding(keys: str, command: str, label: str = "",
                override: Path | str | None = None) -> Binding:
    """新增或覆盖一条（同一把键只留最新的一条）。"""
    spec = normalize_keys(keys)
    text = str(command or "").strip()
    if not text:
        raise SatError("命令为空：sat <快捷键> <命令>")
    binding = Binding(spec, text, str(label or ""))
    rows = [b for b in load(override) if b.keys != spec]
    rows.append(binding)
    rows.sort(key=lambda b: b.keys)
    save(rows, override)
    return binding


def remove_binding(keys: str, override: Path | str | None = None) -> bool:
    """删掉一把键的绑定；没有这一把回 False。"""
    spec = normalize_keys(keys)
    rows = load(override)
    left = [b for b in rows if b.keys != spec]
    if len(left) == len(rows):
        return False
    save(left, override)
    return True
