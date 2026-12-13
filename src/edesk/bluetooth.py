"""Bluetooth radio service: rfkill probe + power control (honest-absence rule).

Design contract notes:
- Pure stdlib (asyncio + subprocess calling the ``rfkill`` CLI shipped by
  util-linux on every target distro) -- the zero-dependency red line holds;
- Nothing found => ``present=False, source='none'``. The panel renders the
  honest "no adapter" state; we NEVER fake a radio (假检测红线);
- ``rfkill block/unblock`` needs root and edesk runs as a user service,
  so a non-zero exit is surfaced as BluetoothError (502), not swallowed;
  the deploy-stage sudoers entry can lift this later;
- On Windows/macOS (dev machines) there is no rfkill: NoBluetooth answers,
  so the dev panel shows the same honest absence as a board without hardware.
- Under WSL2 the kernel exposes no Bluetooth controller, so rfkill there is
  always empty -- a *false* "no adapter" while the laptop's real radio lives
  on the Windows host. build_bluetooth_service() therefore prefers
  PowerShellBluetooth via interop when running inside WSL: same real probe,
  same honest answers, no faked radio.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Callable


class BluetoothError(Exception):
    """Operation refused (missing hardware, or rfkill exited non-zero)."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def parse_rfkill_list(text: str) -> list[dict[str, Any]]:
    """Parse ``rfkill list bluetooth`` output into per-device dicts.

    Shape::

        0: hci0: Bluetooth
            Soft blocked: yes
            Hard blocked: no
    """
    entries: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        if re.match(r"^\d+:", line):
            cur = {"id": line.split(":", 1)[0].strip(), "name": line.split(":", 1)[1].strip()}
            entries.append(cur)
            continue
        m = re.match(r"^\s*(Soft blocked|Hard blocked):\s*(yes|no)\s*$", line)
        if m and cur is not None:
            cur[m.group(1).lower().replace(" ", "_")] = m.group(2) == "yes"
    return entries


class RfkillBluetooth:
    """Real adapter behind the rfkill CLI (Linux; runner injectable for tests)."""

    source = "rfkill"

    def __init__(self, runner: Callable[[list[str]], Any] | None = None) -> None:
        self._runner = runner

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        import subprocess

        if self._runner is not None:
            return self._runner(argv)
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        return proc.returncode, proc.stdout, proc.stderr

    async def status(self) -> dict[str, Any]:
        try:
            rc, out, _err = await asyncio.to_thread(self._run, ["rfkill", "list", "bluetooth"])
        except FileNotFoundError:
            return {"present": False, "powered": None, "source": "none"}
        if rc != 0:
            raise BluetoothError("rfkill list failed", status=502)
        entries = parse_rfkill_list(out)
        if not entries:
            return {"present": False, "powered": None, "source": self.source}
        first = entries[0]
        blocked = first.get("soft_blocked") or first.get("hard_blocked")
        return {
            "present": True,
            "powered": not blocked,
            "soft_blocked": bool(first.get("soft_blocked", False)),
            "hard_blocked": bool(first.get("hard_blocked", False)),
            "source": self.source,
        }

    async def set_powered(self, on: bool) -> dict[str, Any]:
        argv = ["rfkill", "unblock" if on else "block", "bluetooth"]
        try:
            rc, _out, err = await asyncio.to_thread(self._run, argv)
        except FileNotFoundError:
            raise BluetoothError("未检测到蓝牙硬件", status=501) from None
        if rc != 0:
            detail = (err or "").strip().splitlines()
            msg = detail[0] if detail else ("权限不足" if "permission" in (err or "").lower() else "rfkill 拒绝")
            raise BluetoothError(f"蓝牙开关切换失败：{msg}", status=502)
        return await self.status()


class NoBluetooth:
    """Machines without any probe tool: honest absence, always."""

    source = "none"

    async def status(self) -> dict[str, Any]:
        return {"present": False, "powered": None, "source": "none"}

    async def set_powered(self, on: bool) -> dict[str, Any]:  # noqa: ARG002
        raise BluetoothError("未检测到蓝牙硬件", status=501)


# Windows 开发机没有 rfkill，但 PnP 设备树里蓝牙适配器是真实可查的
# （Get-PnpDevice -Class Bluetooth，PowerShell 随系统自带，仍是零依赖口径）。
# 状态=诚实探测；开关=尝试 Enable/Disable-PnpDevice（普通权限通常被拒，
# 被拒就如实报 502，绝不演成功）。
_PS_STATUS = (
    "$d=@(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
    "Where-Object { $_.Present }); "
    "if (-not $d) { 'NONE' } "
    "elseif (@($d | Where-Object { $_.Status -eq 'OK' }).Count -gt 0) { 'ON' } "
    "else { 'OFF' }"
)
_PS_TOGGLE_TMPL = (
    "$ErrorActionPreference='Stop'; "   # 无管理员时 Disable-PnpDevice 默认只打非终止错误，
    "$d=@(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
    "Where-Object { $_.Present }); "
    "$err=''; foreach ($x in $d) { try { "
    "__VERB__ -InstanceId $x.InstanceId -Confirm:$false } "
    "catch { $err = $_.Exception.Message } }; if ($err) { $err } else { 'DONE' }"
)


def _ps_toggle_cmd(on: bool) -> str:
    # 动词是常量，不拼接任何外部输入
    return _PS_TOGGLE_TMPL.replace("__VERB__", "Enable-PnpDevice" if on else "Disable-PnpDevice")


class PowerShellBluetooth:
    """Windows adapter probe (runner injectable for tests)."""

    source = "powershell"
    recheck_delay = 1.0   # 秒；单测置 0

    def __init__(self, runner: Callable[[list[str]], Any] | None = None) -> None:
        self._runner = runner

    def _run(self, command: str, extra: list[str] | None = None) -> tuple[int, str, str]:
        import subprocess

        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
        if extra:
            argv += extra
        if self._runner is not None:
            return self._runner(argv)
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        return proc.returncode, proc.stdout, proc.stderr

    async def status(self) -> dict[str, Any]:
        try:
            rc, out, _err = await asyncio.to_thread(self._run, _PS_STATUS)
        except FileNotFoundError:
            return {"present": False, "powered": None, "source": "none"}
        except Exception as exc:  # noqa: BLE001 -- 探测失败降级为未知，不 500
            raise BluetoothError(f"蓝牙状态探测失败：{exc}", status=502) from None
        word = (out or "").strip().splitlines()[-1].strip().upper() if (out or "").strip() else ""
        if rc != 0 or word not in ("NONE", "ON", "OFF"):
            raise BluetoothError("蓝牙状态探测失败", status=502)
        if word == "NONE":
            return {"present": False, "powered": None, "source": self.source}
        return {"present": True, "powered": word == "ON", "source": self.source}

    async def set_powered(self, on: bool) -> dict[str, Any]:
        try:
            rc, out, err = await asyncio.to_thread(self._run, _ps_toggle_cmd(on))
        except FileNotFoundError:
            raise BluetoothError("未检测到蓝牙硬件", status=501) from None
        text = (out or "").strip()
        if rc != 0 or (text and text != "DONE"):
            first = (text or err or "").strip().splitlines()
            msg = first[0] if first else "权限不足（Enable/Disable-PnpDevice 需管理员）"
            raise BluetoothError(f"蓝牙开关切换失败：{msg}", status=502)
        await asyncio.sleep(self.recheck_delay)   # PnP 状态变化是异步的，立刻复查会误判
        result = await self.status()
        if result.get("powered") is not on:
            # 命令自称成功但复查不达目标态 = 没生效，如实报，绝不演
            raise BluetoothError("蓝牙开关未生效（可能需要管理员权限）", status=502)
        return result


def _in_wsl() -> bool:
    """WSL 判定与 ops_linux._in_wsl 同源旗标（env 快路 + /proc/version 实底）。"""
    import os

    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        with open("/proc/version", encoding="utf-8") as fh:
            return "microsoft" in fh.read().lower()
    except OSError:
        return False


def build_bluetooth_service() -> RfkillBluetooth | PowerShellBluetooth | NoBluetooth:
    import shutil
    import sys

    if sys.platform.startswith("linux"):
        # WSL2 内核不暴露蓝牙控制器：rfkill 永远空 → 面板只剩假「无硬件」。
        # 真实适配器在 Windows 主机侧，interop 的 powershell.exe 可达（10-04
        # 实机验证），报回的是真实硬件状态——不是演出来的 radio（假检测红线）。
        # interop 被关的 WSL 退回 rfkill 口径，有无硬件都如实答。
        if _in_wsl() and shutil.which("powershell.exe"):
            return PowerShellBluetooth()
        if shutil.which("rfkill"):
            return RfkillBluetooth()
    if sys.platform == "win32" and shutil.which("powershell.exe"):
        return PowerShellBluetooth()
    return NoBluetooth()
