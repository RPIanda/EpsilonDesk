#!/usr/bin/env python3
"""EpsilonDesk 安装引导：检查桌面应用依赖，按发行版安装或给出指引。

仓库不随包分发任何第三方二进制。这里只做三件事：
  1. 检查 Python 运行时与 ``aiohttp``；
  2. 逐条 ``shutil.which`` 桌面登记的外部 TUI 命令；
  3. 缺失项按当前系统的包管理器安装，没有现成包名的给出官方获取方式。

用法：
  python3 scripts/install.py                  # 交互：先看清单，再问是否安装
  python3 scripts/install.py --with-tui       # 直接安装（仍会打印将执行的命令）
  python3 scripts/install.py --without-tui    # 只看状态与安装指引，不执行
  python3 scripts/install.py --dry-run        # 只打印将要执行的命令
  python3 scripts/install.py --yes            # 交互询问一律按“是”处理
"""
from __future__ import annotations

import argparse
import os
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

#: 桌面登记的外部 TUI（与 ``web/desk/js/desktop.js`` 的 APPS、后端
#: ``api/routes/tools.py`` 的 DESKTOP_COMMANDS 同名同序）。
PROGRAMS = (
    ("sparkplayer", "Spark 音乐"),
    ("pnana", "PNANA 编辑器"),
    ("lazygit", "Lazygit 版本管理"),
    ("yazi", "Yazi 文件管理器"),
    ("fzf", "Fzf 模糊查找"),
    ("glow", "Glow 文档浏览"),
    ("btop", "Btop 资源监视"),
)

#: 各包管理器里的包名。没有映射的程序只给官方获取指引，不猜包名。
PACKAGES = {
    "apt": {
        "lazygit": "lazygit",
        "yazi": "yazi",
        "fzf": "fzf",
        "glow": "glow",
        "btop": "btop",
    },
    "dnf": {
        "lazygit": "lazygit",
        "yazi": "yazi",
        "fzf": "fzf",
        "glow": "glow",
        "btop": "btop",
    },
    "pacman": {
        "lazygit": "lazygit",
        "yazi": "yazi",
        "fzf": "fzf",
        "glow": "glow",
        "btop": "btop",
    },
    "zypper": {
        "lazygit": "lazygit",
        "yazi": "yazi",
        "fzf": "fzf",
        "glow": "glow",
        "btop": "btop",
    },
    "winget": {
        "lazygit": "JesseDuffield.lazygit",
        "yazi": "sxyazi.yazi",
        "fzf": "junegunn.fzf",
        "glow": "charmbracelet.glow",
        "btop": "aristocratos.btop4win",
    },
}

#: 包管理器里没有现成包时的手动安装指引（不猜 URL，只指向官方发布页）。
HINTS = {
    "sparkplayer": "从项目官方发布页获取 sparkplayer 可执行文件，解压后放入 PATH"
                   "（Linux 可放 ~/.local/bin）。",
    "pnana": "从项目官方发布页获取 pnana 压缩包，解压后把 pnana 放入 PATH"
             "（Linux 可放 ~/.local/bin）。",
    "lazygit": "从上游官方发布页获取单个 lazygit 可执行文件，放入 PATH。",
    "yazi": "从上游官方发布页获取 yazi 与 ya 两个可执行文件，一起放入 PATH。",
    "fzf": "从上游官方发布页获取 fzf，或按官方仓库说明运行安装脚本，放入 PATH。",
    "glow": "从上游官方发布页获取 glow 可执行文件，放入 PATH。",
    "btop": "从上游官方发布页获取 btop 可执行文件，放入 PATH。",
}

_PACKAGE_PROBE = {
    "apt": ("apt-cache", "show"),
    "dnf": ("dnf", "-q", "info"),
    "pacman": ("pacman", "-Si"),
    "zypper": ("zypper", "--non-interactive", "info"),
}


def _which(name: str) -> str | None:
    return shutil.which(name)


def detect_manager() -> str | None:
    """当前系统可用的包管理器：Windows 用 winget，Linux 按常见发行版探测。"""
    if os.name == "nt":
        return "winget" if _which("winget") else None
    for manager, binary in (("apt", "apt-get"), ("dnf", "dnf"),
                            ("pacman", "pacman"), ("zypper", "zypper")):
        if _which(binary):
            return manager
    return None


def distro_label() -> str:
    if os.name == "nt":
        return f"Windows {platform.release()}"
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return platform.platform()
    for line in text.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return platform.platform()


def package_available(manager: str, package: str) -> bool:
    """包管理器的索引里有没有这个包；探测命令本身不可用时交给安装阶段报错。"""
    probe = _PACKAGE_PROBE.get(manager)
    if probe is None:
        return True
    try:
        done = subprocess.run([*probe, package], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False)
    except OSError:
        return True
    return done.returncode == 0


def install_commands(manager: str, packages: list[str]) -> list[list[str]]:
    if manager == "apt":
        return [["apt-get", "install", "-y", *packages]]
    if manager == "dnf":
        return [["dnf", "install", "-y", *packages]]
    if manager == "pacman":
        return [["pacman", "-S", "--needed", "--noconfirm", *packages]]
    if manager == "zypper":
        return [["zypper", "--non-interactive", "install", *packages]]
    if manager == "winget":
        return [["winget", "install", "--id", pkg, "--exact",
                 "--accept-source-agreements", "--accept-package-agreements"]
                for pkg in packages]
    return []


def _needs_sudo(manager: str) -> bool:
    return os.name != "nt" and manager != "winget" and hasattr(os, "geteuid") \
        and os.geteuid() != 0


def _with_sudo(argv: list[str], manager: str) -> list[str]:
    if _needs_sudo(manager) and _which("sudo"):
        return ["sudo", *argv]
    return argv


def _runtime_report(manager: str | None) -> None:
    version = ".".join(str(v) for v in sys.version_info[:3])
    if sys.version_info >= (3, 12, 1):
        print(f"[ok] Python {version}")
    else:
        print(f"[!!] Python {version} 低于 3.12.1，服务无法运行，请先升级 Python。")
    try:
        import aiohttp
    except ImportError:
        command = {
            "apt": "sudo apt install python3-aiohttp",
            "dnf": "sudo dnf install python3-aiohttp",
            "pacman": "sudo pacman -S python-aiohttp",
            "zypper": "sudo zypper install python3-aiohttp",
            "winget": "py -m pip install aiohttp",
        }.get(manager or "", "python3 -m pip install aiohttp")
        print(f"[!!] 缺少运行库 aiohttp（服务启动必需）：{command}")
    else:
        print(f"[ok] aiohttp {getattr(aiohttp, '__version__', '已安装')}")


def _status_table() -> None:
    for command, label in PROGRAMS:
        found = _which(command)
        if found:
            print(f"[ok] {command:<12} {label}  ->  {found}")
        else:
            print(f"[--] {command:<12} {label}  (未安装)")


def _print_hints(commands: list[str]) -> None:
    if not commands:
        return
    print("\n以下程序需要手动获取（仓库不附带第三方二进制）：")
    for command in commands:
        print(f"  - {command}: {HINTS.get(command, '从项目官方发布页获取后放入 PATH。')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="EpsilonDesk 安装引导：检查并安装桌面 TUI 应用依赖")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--with-tui", action="store_true",
                       help="安装缺失的 TUI 应用依赖")
    group.add_argument("--without-tui", action="store_true",
                       help="只检查并打印安装指引，不执行安装")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印将要执行的命令，不真正安装")
    parser.add_argument("--yes", action="store_true",
                        help="交互询问按“是”处理")
    args = parser.parse_args(argv)

    manager = detect_manager()
    print("== EpsilonDesk 安装引导 ==")
    print(f"系统：{distro_label()}  ({manager or '未识别到包管理器'})")
    _runtime_report(manager)

    missing = {command for command, _ in PROGRAMS if not _which(command)}
    print()
    _status_table()
    if not missing:
        print("\n所有登记的 TUI 命令都在 PATH 上，无需安装。")
        return 0

    ordered = [command for command, _ in PROGRAMS if command in missing]
    if args.without_tui or manager is None:
        if manager is None and not args.without_tui:
            print("\n未识别到 apt / dnf / pacman / zypper / winget，无法自动安装。")
        _print_hints(ordered)
        return 0

    mapping = PACKAGES.get(manager, {})
    installable = [command for command in ordered
                   if command in mapping and package_available(manager, mapping[command])]
    manual = [command for command in ordered if command not in installable]
    packages = [mapping[command] for command in installable]

    if not packages:
        print("\n包管理器的现成包覆盖不到缺失项。")
        _print_hints(manual)
        return 0

    commands = [_with_sudo(argv, manager) for argv in install_commands(manager, packages)]
    print("\n将执行：")
    for command in commands:
        print("  " + shlex.join(command))

    if args.dry_run:
        _print_hints(manual)
        print("\n--dry-run：以上命令未执行。")
        return 0

    if not args.with_tui and not args.yes:
        try:
            answer = input("\n是否安装以上 TUI 应用依赖？[y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("已跳过安装。")
            _print_hints(manual)
            return 0

    for command in commands:
        print("\n$ " + shlex.join(command))
        try:
            done = subprocess.run(command, check=False)
        except OSError as exc:
            print(f"执行失败：{exc}")
            print("请按上面的命令手动安装，或先在系统里装好 sudo。")
            return 1
        if done.returncode != 0:
            print(f"安装命令返回 {done.returncode}。")
            print("可先更新包索引（如 sudo apt update / sudo dnf check-update）后重试。")
            _print_hints(manual)
            return 1

    still = [command for command in ordered if not _which(command)]
    print()
    if still:
        print("安装结束后仍未在 PATH 上找到：" + "、".join(still))
        _print_hints(still)
        return 0
    print("全部 TUI 依赖已就绪。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
