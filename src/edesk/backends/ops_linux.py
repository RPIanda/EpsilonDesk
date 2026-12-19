"""Real-system operations backend (L0-adjacent, pure standard library).

The "write / interactive" foundation behind the v1 feature list of the main
spec section 11.1: systemd units, journald, netplan, ufw, device info,
timezone and power verbs. Everything goes through ``subprocess_exec``-style
argv arrays -- never a shell -- and every interpolated parameter is validated
first (red line: argv + ``--`` + whitelist). Sudo is applied per-call by the
caller asking for ``privileged=True``; the exact commands here are the ones
the sudoers fragment of the deploy docs allow-lists.

Absence degrades like every other backend: no ``systemctl`` (Windows dev
box, non-systemd container) answers :class:`OpsError` with a clear message
and L1 reports 501, while the mock ops backend keeps the panel usable.

Design: docs/specs/2026-09-18-edesk-boot-wifi-backend.md sections 4 and 7.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

__all__ = [
    "OPS_NAMES",
    "OpsError",
    "OpsLinuxBackend",
    "ServiceUnit",
    "validate_token",
]

#: Capability vocabulary this backend family answers with.
OPS_NAMES: frozenset[str] = frozenset(
    {"units", "journal", "netplan", "ufw", "info", "time", "power"}
)

_TOKEN = re.compile(r"^[a-zA-Z0-9@_.\-]+$")
_TZ = re.compile(r"^[A-Za-z0-9_+/-]+$")
_UFW_WORDS = re.compile(r"^[a-zA-Z0-9_.\-/ :]+$")  # "22/tcp", "192.168.1.0/24 80/tcp"
_PING_TIME = re.compile(r"time[=<]\s*([0-9]+(?:\.[0-9]+)?)\s*ms")
_PROBE_HOST = "1.1.1.1"

#: WSL 内经 interop 可达的 Windows 侧命令。注意：**interop 拉起的 Windows
#: 进程隶属发行版生命周期**，`wsl --shutdown` 会把它们一并杀掉（批卅Х 真机
#: 实锤：cmd 中继「自杀式关机」，后续重拉永远不跑）。所以——
#: 关机：本进程 detach `wsl.exe --shutdown` 即可（它是拆机的发起者，不是被拆对象）；
#: 重启：拆-起序列必须交给 **Task Scheduler 一次性任务**（services.exe 在 VM 外，
#: 天然活得过 wsl --shutdown），批处理文件放 Windows %TEMP%。
_WSL_EXE = "/mnt/c/Windows/System32/wsl.exe"
_CMD_EXE = "/mnt/c/Windows/System32/cmd.exe"

_REBOOT_TASK = "eDesk-Reboot"
_REBOOT_BATCH = "edesk_reboot.cmd"


def _spawn_detached(argv: list[str]) -> None:
    """拉起一个脱离本进程组的 Windows 侧进程（测试可替换的注入点）。

    单测里一律换成假函数——真 Popen 会当场关掉整台 VM。
    """
    subprocess.Popen(argv, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _win_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """同步跑一条 Windows 侧 interop 命令并收输出（测试注入点）。

    编码一律宽松，不许 ``text=True``：中文 Windows 的 cmd 输出是 GBK，而
    interop 进程的 CWD 是 UNC 路径（``\\\\wsl.localhost\\...``），cmd 会往
    stderr 补一句 GBK 中文警告「UNC 路径不受支持」。批卅Х 真机实锤：
    ``echo %TEMP%`` 本身成功、返回码 0，却被 UTF-8 硬解 stderr 炸掉，
    整条重启链死在第一步。路径与命令名都是 ASCII，宽松解不失可用信息。
    """
    proc = subprocess.run(argv, capture_output=True, timeout=20)
    return subprocess.CompletedProcess(
        argv, proc.returncode,
        (proc.stdout or b"").decode("utf-8", "replace"),
        (proc.stderr or b"").decode("utf-8", "replace"),
    )


def _winpath_to_unix(path: str) -> str:
    r"""`C:\Users\x\AppData\Local\Temp` → `/mnt/c/Users/x/AppData/Local/Temp`。"""
    p = path.strip().strip('"').replace("\\", "/")
    if len(p) >= 2 and p[1] == ":":
        p = f"/mnt/{p[0].lower()}{p[2:]}"
    return p


def validate_token(value: str, *, what: str, pattern: re.Pattern[str] | None = None,
                   maxlen: int = 255) -> str:
    """Whitelist gate for every argv-interpolated parameter."""
    pat = pattern or _TOKEN
    if (not isinstance(value, str) or not value or len(value) > maxlen
            or not pat.match(value)):
        raise ValueError(f"invalid {what}: {value!r}")
    return value


class OpsError(RuntimeError):
    """The underlying tool exists but refused, or the tool is unavailable."""

    def __init__(self, message: str, *, unavailable: bool = False) -> None:
        super().__init__(message)
        self.unavailable = unavailable


Runner = Callable[[list[str]], Awaitable[tuple[int, str, str]]]


async def _subprocess_runner(argv: list[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


@dataclass(slots=True)
class ServiceUnit:
    """One systemd unit row as the panel lists it."""

    name: str = ""
    load_state: str = ""
    active_state: str = ""
    sub_state: str = ""
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "load_state": self.load_state,
            "active_state": self.active_state, "sub_state": self.sub_state,
            "description": self.description,
        }


class OpsLinuxBackend:
    """Command runner for every read/write admin verb, argv-safe.

    ``runner`` is injectable for tests (and for a future chroot/WSL probe);
    ``tool_exists_fn`` lets tests fake a machine without systemctl.
    """

    def __init__(self, *, runner: Runner | None = None,
                 command_timeout: float = 20.0,
                 tool_exists_fn: Callable[[str], bool] | None = None,
                 sudo_user: str = "root",
                 sysfs_net_root: str = "/sys/class/net") -> None:
        self._runner = runner or _subprocess_runner
        self._timeout = float(command_timeout)
        self._tool_exists = tool_exists_fn or shutil.which
        self._closed = False
        self._sysfs_net = Path(sysfs_net_root)

    async def close(self) -> None:
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("OpsLinuxBackend is closed")

    # -- plumbing -------------------------------------------------------------

    async def _exec(self, argv: list[str], *, check: bool = True) -> tuple[int, str, str]:
        tool = argv[0] if argv[0] != "sudo" else (argv[2] if len(argv) > 2 else "")
        if tool and not self._tool_exists(tool):
            raise OpsError(f"{tool} is not available on this system", unavailable=True)
        try:
            rc, out, err = await asyncio.wait_for(self._runner(argv), timeout=self._timeout)
        except asyncio.TimeoutError as exc:
            raise OpsError(f"timed out: {' '.join(argv[:3])} ...") from exc
        if check and rc != 0:
            raise OpsError((err or out).strip() or f"exit {rc}: {' '.join(argv[:3])}")
        return rc, out, err

    async def run(self, *argv: str, privileged: bool = False, check: bool = True) -> str:
        """Public escape hatch used by routes/* (validated argv in, stdout out)."""
        self._ensure_open()
        for part in argv:
            if not isinstance(part, str):
                raise ValueError("argv members must be str")
        full = (["sudo", "-n", *argv] if privileged else list(argv))
        _, out, _ = await self._exec(full, check=check)
        return out

    # -- 2. systemd units -------------------------------------------------------

    async def list_units(self, *, unit_type: str = "service", all_units: bool = True) -> tuple[ServiceUnit, ...]:
        validate_token(unit_type, what="unit type")
        argv = ["systemctl", "list-units", f"--type={unit_type}", "--output=json", "--plain"]
        if all_units:
            argv.append("--all")
        out = await self.run(*argv)
        try:
            rows = json.loads(out or "[]")
        except json.JSONDecodeError as exc:
            raise OpsError(f"systemctl json parse failed: {exc}") from exc
        return tuple(
            ServiceUnit(
                name=str(r.get("unit", "")),
                load_state=str(r.get("load", "")),
                active_state=str(r.get("active", "")),
                sub_state=str(r.get("sub", "")),
                description=str(r.get("description", "")),
            )
            for r in rows
        )

    async def unit_action(self, action: str, unit: str) -> str:
        """start/stop/restart/reload -- the four the sudoers fragment allows."""
        if action not in ("start", "stop", "restart", "reload"):
            raise ValueError(f"unit action not allowed: {action!r}")
        validate_token(unit, what="unit name")
        return await self.run("systemctl", action, "--", unit, privileged=True)

    async def unit_status(self, unit: str) -> dict[str, Any]:
        validate_token(unit, what="unit name")
        out = await self.run("systemctl", "show", "--output=json", "--property=*", "--", unit)
        try:
            rows = json.loads(out or "[]")
        except json.JSONDecodeError:
            rows = []
        props: dict[str, Any] = {}
        for r in rows:
            props.update({str(k): v for k, v in r.items()})
        return props

    # -- 3. journald ---------------------------------------------------------------

    async def journal_tail(self, *, limit: int = 200, unit: str | None = None,
                           priority: str | None = None) -> tuple[dict[str, Any], ...]:
        limit = int(limit)
        if not 1 <= limit <= 5000:
            raise ValueError("journal limit must be 1-5000")
        argv = ["journalctl", "--no-pager", "--output=json", f"--lines={limit}"]
        if unit:
            validate_token(unit, what="unit name")
            argv += ["--unit", "--", unit]
        if priority:
            validate_token(priority, what="priority")
            argv += ["--priority", "--", priority]
        out = await self.run(*argv, check=False)
        entries: list[dict[str, Any]] = []
        for line in out.splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            entries.append({
                "timestamp": str(row.get("__REALTIME_TIMESTAMP", "")),
                "unit": str(row.get("_SYSTEMD_UNIT", "")),
                "priority": str(row.get("PRIORITY", "")),
                "message": str(row.get("MESSAGE", "")),
            })
        return tuple(entries)

    # -- 4. netplan (read + try + rollback is composed at L1) ------------------------

    async def netplan_get(self, key: str = "") -> str:
        if key:
            validate_token(key.replace(".", "x"), what="netplan key")
            if "." in key and not all(_TOKEN.match(part) for part in key.split(".")):
                raise ValueError(f"invalid netplan key: {key!r}")
        argv = ["netplan", "get"] + ([key] if key else [])
        return await self.run(*argv, check=False)  # empty output = key absent

    async def netplan_try(self, timeout_seconds: int = 60) -> str:
        timeout = int(timeout_seconds)
        if not 10 <= timeout <= 120:
            raise ValueError("netplan try timeout must be 10-120")
        return await self.run("netplan", "try", "--timeout", str(timeout), privileged=True)

    # -- 5. ufw -----------------------------------------------------------------------

    async def ufw_status(self) -> str:
        return await self.run("ufw", "status", "verbose", privileged=True, check=False)

    async def ufw_rule(self, action: str, rule: str) -> str:
        if action not in ("allow", "deny", "delete"):
            raise ValueError(f"ufw action not allowed: {action!r}")
        if (not rule or len(rule) > 120 or not _UFW_WORDS.match(rule)
                or ".." in rule or rule.strip() != rule):
            raise ValueError(f"invalid ufw rule: {rule!r}")
        return await self.run("ufw", action, "--", *rule.split(), privileged=True)

    # -- 6. device info -------------------------------------------------------------------

    async def hostnamectl(self) -> dict[str, Any]:
        out = await self.run("hostnamectl", "--json", check=False)
        try:
            return json.loads(out or "{}")
        except json.JSONDecodeError:
            return {}

    async def lsblk(self) -> dict[str, Any]:
        out = await self.run("lsblk", "--json", check=False)
        try:
            return json.loads(out or "{}")
        except json.JSONDecodeError:
            return {"blockdevices": []}

    async def ip_addr(self) -> tuple[dict[str, Any], ...]:
        out = await self.run("ip", "-j", "addr")
        try:
            rows = json.loads(out or "[]")
        except json.JSONDecodeError as exc:
            raise OpsError(f"ip -j addr parse failed: {exc}") from exc
        return tuple(rows)

    def _sysfs_text(self, iface: str, *parts: str) -> str:
        try:
            return (self._sysfs_net / iface).joinpath(*parts).read_text(
                encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""

    def _sysfs_int(self, iface: str, *parts: str) -> int | None:
        raw = self._sysfs_text(iface, *parts)
        if not raw or not raw.isdigit():
            return None
        return int(raw)

    async def _ping_once(self, host: str) -> float | None:
        try:
            rc, out, _ = await self._exec(
                ["ping", "-n", "-c", "1", "-W", "1", host], check=False)
        except OpsError:
            return None
        if rc != 0 and not out:
            return None
        m = _PING_TIME.search(out or "")
        if not m:
            return None
        try:
            value = float(m.group(1))
        except ValueError:
            return None
        return value if value >= 0 else None

    async def network_status(self, *, ping: bool = True,
                             probe_host: str = _PROBE_HOST) -> dict[str, Any]:
        """Active-route network status for the bar icon and Ethernet panel.

        Mirrors ``omarchy-network-status --verbose``: default route via
        ``ip -j route get``, address prefix via ``ip -j addr show dev``,
        counters/speed/duplex/carrier from sysfs, optional ``iw`` for Wi-Fi
        and two one-shot pings (gateway + probe host) run in parallel.
        Missing capabilities stay explicit: no ``ping`` sets
        ``ping_available=False`` and omits both latency keys instead of
        inventing samples.
        """
        self._ensure_open()
        try:
            host = str(ipaddress.ip_address(probe_host))
        except ValueError:
            host = _PROBE_HOST
        rc, out, _ = await self._exec(
            ["ip", "-j", "route", "get", host], check=False)
        route: dict[str, Any] = {}
        if rc == 0 and out.strip():
            try:
                parsed = json.loads(out)
            except json.JSONDecodeError as exc:
                raise OpsError(f"ip -j route parse failed: {exc}") from exc
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                route = parsed[0]

        iface = ""
        try:
            iface = validate_token(str(route.get("dev") or ""), what="interface")
        except ValueError:
            iface = ""
        if not iface:
            return {
                "connected": False, "iface": "", "type": "", "ip": "", "prefix": None,
                "gateway": "", "rx_bytes": None, "tx_bytes": None,
                "speed_mbps": None, "duplex": "", "carrier": None,
                "ping_available": bool(self._tool_exists("ping")),
            }

        gateway = ""
        raw_gw = str(route.get("gateway") or "")
        if raw_gw:
            try:
                gateway = str(ipaddress.ip_address(raw_gw))
            except ValueError:
                gateway = ""
        ip = ""
        raw_src = str(route.get("prefsrc") or "")
        if raw_src:
            try:
                ip = str(ipaddress.ip_address(raw_src))
            except ValueError:
                ip = ""

        addr_info: list[dict[str, Any]] = []
        rc, out, _ = await self._exec(
            ["ip", "-j", "addr", "show", "dev", iface], check=False)
        if rc == 0 and out.strip():
            try:
                rows = json.loads(out)
            except json.JSONDecodeError:
                rows = []
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                for entry in rows[0].get("addr_info", []):
                    if isinstance(entry, dict) and entry.get("family") == "inet":
                        addr_info.append(entry)
        if not ip and addr_info:
            try:
                ip = str(ipaddress.ip_address(str(addr_info[0].get("local") or "")))
            except ValueError:
                ip = ""
        prefix: int | None = None
        if addr_info:
            chosen = next((a for a in addr_info if str(a.get("local") or "") == ip),
                          addr_info[0])
            p = chosen.get("prefixlen")
            if isinstance(p, int) and 0 <= p <= 32:
                prefix = p

        is_wifi = (self._sysfs_net / iface / "wireless").is_dir()
        speed_raw = self._sysfs_int(iface, "speed")
        speed_mbps = speed_raw if speed_raw and 0 < speed_raw <= 4_000_000 else None
        duplex_raw = self._sysfs_text(iface, "duplex")
        duplex = duplex_raw if duplex_raw in ("full", "half") else ""
        carrier_raw = self._sysfs_text(iface, "carrier")
        carrier = True if carrier_raw == "1" else False if carrier_raw == "0" else None

        status: dict[str, Any] = {
            "connected": True,
            "iface": iface,
            "type": "wifi" if is_wifi else "ethernet",
            "ip": ip,
            "prefix": prefix,
            "gateway": gateway,
            "rx_bytes": self._sysfs_int(iface, "statistics", "rx_bytes"),
            "tx_bytes": self._sysfs_int(iface, "statistics", "tx_bytes"),
            "speed_mbps": speed_mbps,
            "duplex": duplex,
            "carrier": carrier,
        }
        if is_wifi:
            ssid, signal_dbm, freq_mhz, bitrate = "", None, None, ""
            if self._tool_exists("iw"):
                try:
                    rc, out, _ = await self._exec(["iw", "dev", iface, "link"], check=False)
                except OpsError:
                    rc, out = 1, ""
                if rc == 0 and out:
                    m = re.search(r"^\s*SSID:\s*(.*)$", out, re.M)
                    if m:
                        ssid = m.group(1).strip()
                    m = re.search(r"^\s*signal:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dBm", out, re.M)
                    if m:
                        sig = float(m.group(1))
                        signal_dbm = int(sig) if sig.is_integer() else sig
                    m = re.search(r"^\s*freq:\s*([0-9]+)", out, re.M)
                    if m:
                        freq_mhz = int(m.group(1))
                    m = re.search(r"^\s*tx bitrate:\s*([0-9.]+)\s*(\S+)", out, re.M)
                    if m:
                        bitrate = f"{m.group(1)} {m.group(2)}"
            status.update({"ssid": ssid, "signal_dbm": signal_dbm,
                           "freq_mhz": freq_mhz, "bitrate": bitrate})

        ping_available = bool(self._tool_exists("ping"))
        status["ping_available"] = ping_available
        if ping and ping_available:
            probes = []
            if gateway:
                probes.append(self._ping_once(gateway))
            probes.append(self._ping_once(host))
            results = await asyncio.gather(*probes)
            if gateway:
                status["router_ping_ms"] = results[0]
                status["internet_ping_ms"] = results[1]
            else:
                status["internet_ping_ms"] = results[0]
        return status

    # -- 8. timezone / NTP ---------------------------------------------------------------------

    async def timedate(self) -> dict[str, str]:
        out = await self.run("timedatectl", "show", "--all")
        props: dict[str, str] = {}
        for line in out.splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                props[k.strip()] = v.strip()
        return props

    async def set_timezone(self, timezone: str) -> str:
        validate_token(timezone, what="timezone", pattern=_TZ)
        return await self.run("timedatectl", "set-timezone", "--", timezone, privileged=True)

    # -- power (island menu verbs) -------------------------------------------------------------

    def _in_wsl(self) -> bool:
        if os.environ.get("WSL_DISTRO_NAME"):
            return True
        try:
            with open("/proc/version", encoding="utf-8") as fh:
                return "microsoft" in fh.read().lower()
        except OSError:
            return False

    def power_unavailable_reason(self, action: str | None = None) -> str | None:
        """POST /system/power 的同步预检。

        路由必须在排程 drain 之前定 200 还是 501——goodbye 帧一飞就回不来了。
        真机走 systemd/shutdown + sudo；没有 systemctl 的盒子（Windows 开发机）
        只能演成功，所以必须诚实回答。WSL 内诚实的动词在 Windows 侧
        （wsl.exe interop），且虚拟机根本没有休眠态——两者都按动作在此回答。
        """
        if self._in_wsl():
            if action == "suspend":
                return "WSL 虚拟机没有休眠态：请在 Windows 侧休眠整机"
            if not os.path.exists(_WSL_EXE):
                return "wsl.exe not reachable via interop"
            return None
        if not self._tool_exists("systemctl"):
            return "systemctl not available: power verbs need systemd (Linux)"
        return None

    async def power(self, action: str) -> str:
        """shutdown / reboot / suspend; lock is a renderer-side verb, not here."""
        mapping = {
            "shutdown": ("shutdown", "-h", "now"),
            "reboot": ("reboot",),
            "suspend": ("systemctl", "suspend"),
        }
        if action not in mapping:
            raise ValueError(f"power action not allowed: {action!r}")
        reason = self.power_unavailable_reason(action)
        if reason:
            raise OpsError(reason, unavailable=True)
        if self._in_wsl():
            return self._power_wsl(action)
        return await self.run(*mapping[action], privileged=True)

    def _power_wsl(self, action: str) -> str:
        """经 Windows 侧把整个 WSL 桌面收场。

        ``wsl.exe --shutdown`` 停掉 VM：里面所有窗口与服务随之消亡，
        正是承诺的语义。重启（批卅Х 根治，用户报「重启=关机、只能手动重开
        启动器」）：批卅С 的 cmd 中继是 interop 进程，**会随它自己执行的
        ``wsl --shutdown`` 一同被杀**，且串内 ``&&``/``>>`` 会被 cmd（不认
        单引号）截断——两层病根。现在拆-起序列交给 Task Scheduler 一次性
        任务（VM 外存活）：等 5s（goodbye 帧/审计落盘）→ --shutdown →
        等 15s（wslservice 静置）→ 起 VM 调 ``reboot_relaunch_wsl.sh``
        重试拉桌面（日志持久在 ``~/.local/state/edesk/reboot.log``，
        /tmp 随 VM 蒸发不可用）→ 任务自删 + 批处理自删。
        """
        if action == "reboot":
            return self._schedule_wsl_reboot()
        _spawn_detached([_WSL_EXE, "--shutdown"])
        return f"wsl --shutdown scheduled ({action})"

    def _schedule_wsl_reboot(self) -> str:
        distro = validate_token(os.environ.get("WSL_DISTRO_NAME") or "Ubuntu",
                                what="distro")
        root = Path(__file__).resolve().parents[3]
        script = f"{root}/scripts/reboot_relaunch_wsl.sh"
        out = _win_run([_CMD_EXE, "/c", "echo %TEMP%"])
        win_temp = out.stdout.strip()
        if out.returncode != 0 or not win_temp:
            raise OpsError(f"cannot resolve Windows %TEMP%: "
                           f"{(out.stderr or out.stdout).strip()}")
        batch_win = f"{win_temp}\\{_REBOOT_BATCH}"
        batch_dir = Path(os.environ.get("EDESK_REBOOT_BATCH_DIR")
                         or _winpath_to_unix(win_temp))
        batch = "\r\n".join([
            "@echo off",
            "rem eDesk reboot relay - runs under Task Scheduler (outside the VM),",
            "rem so it survives the very wsl --shutdown it schedules.",
            "ping -n 6 127.0.0.1 >nul",
            "wsl --shutdown",
            "ping -n 16 127.0.0.1 >nul",
            f'wsl -d {distro} -- bash -lc "bash {script}"',
            f"schtasks /delete /f /tn {_REBOOT_TASK}",
            'del "%~f0"',
            "",
        ])
        (batch_dir / _REBOOT_BATCH).write_text(batch, encoding="ascii",
                                               newline="")
        at = (datetime.now() + timedelta(minutes=2)).strftime("%H:%M")
        created = _win_run([_CMD_EXE, "/c",
                            f"schtasks /create /f /tn {_REBOOT_TASK} "
                            f'/tr "{batch_win}" /sc once /st {at}'])
        if created.returncode != 0:
            raise OpsError("schtasks create failed: "
                           f"{(created.stderr or created.stdout).strip()}")
        started = _win_run([_CMD_EXE, "/c", f"schtasks /run /tn {_REBOOT_TASK}"])
        if started.returncode != 0:
            raise OpsError("schtasks run failed: "
                           f"{(started.stderr or started.stdout).strip()}")
        return f"wsl reboot scheduled via task {_REBOOT_TASK} (batch {batch_win})"
