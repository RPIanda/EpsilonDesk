"""BLE device scanner via ``bluetoothctl`` subprocess (zero new dependencies).

Design: one long-lived ``bluetoothctl`` interactive process.  ``scan-le``
starts BLE discovery; stdout is parsed line-by-line for ``Device XX:.. XX
name RSSI`` patterns.  ``scan-stop`` ends the session.  Paired/connected
state comes from ``bluetoothctl devices paired`` / ``connected``.

Subprocess calls are all ``asyncio.create_subprocess_exec`` or
``asyncio.to_thread(subprocess.run)``; no third-party library needed.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable

log = logging.getLogger("edesk.bluetooth.scanner")

# bluetoothctl scan output: "Device AA:BB:CC:DD:EE:FF Name RSSI dBm"
# Name may contain spaces; RSSI is a negative integer.
_SCAN_RE = re.compile(
    r"Device\s+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})"
    r"\s+(.+?)\s+(-?\d+)\s+dBm"
)
# "devices paired" / "devices connected" / plain "devices":
_DEV_RE = re.compile(
    r"Device\s+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s+(.*)"
)


class BluetoothScanner:
    """Manages BLE scan lifecycle and device queries via bluetoothctl."""

    def __init__(self) -> None:
        self._devices: dict[str, dict[str, Any]] = {}
        self._proc: asyncio.subprocess.Process | None = None
        self._scanning = False
        self._scan_task: asyncio.Task | None = None
        self._scan_timeout_task: asyncio.Task | None = None

    @property
    def scanning(self) -> bool:
        return self._scanning

    def devices(self) -> list[dict[str, Any]]:
        return sorted(
            self._devices.values(),
            key=lambda d: (
                # connected first, then paired, then by RSSI desc
                0 if d.get("connected") else 1,
                0 if d.get("paired") else 1,
                -(d.get("rssi") or 0),
            ),
        )

    # -- scan lifecycle -------------------------------------------------------

    async def start_scan(
        self,
        *,
        duration: float = 10.0,
        on_device: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        if self._scanning:
            return
        self._scanning = True
        self._devices.clear()
        self._on_device = on_device
        self._scan_task = asyncio.create_task(self._scan_run())
        self._scan_timeout_task = asyncio.create_task(
            self._scan_timeout(duration)
        )

    async def stop_scan(self) -> None:
        self._scanning = False
        if self._scan_timeout_task:
            self._scan_timeout_task.cancel()
            self._scan_timeout_task = None
        if self._proc and not self._proc.returncode:
            try:
                self._proc.stdin.write(b"scan-off\nquit\n")
                await self._proc.stdin.drain()
            except Exception:  # noqa: BLE001
                pass
        if self._scan_task:
            try:
                await asyncio.wait_for(self._scan_task, timeout=3.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                if self._proc and not self._proc.returncode:
                    self._proc.kill()
            self._scan_task = None
        self._proc = None

    async def _scan_timeout(self, duration: float) -> None:
        await asyncio.sleep(duration)
        if self._scanning:
            await self.stop_scan()

    async def _scan_run(self) -> None:
        try:
            self._proc = await asyncio.create_subprocess_exec(
                "bluetoothctl",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            assert self._proc.stdin and self._proc.stdout
            self._proc.stdin.write(b"scan-le\n")
            await self._proc.stdin.drain()
            while self._scanning and self._proc.returncode is None:
                try:
                    line = await asyncio.wait_for(
                        self._proc.stdout.readline(), timeout=1.0
                    )
                except asyncio.TimeoutError:
                    continue
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                self._parse_scan_line(text)
        except FileNotFoundError:
            log.warning("bluetoothctl not found")
        except Exception:
            log.exception("scan subprocess error")
        finally:
            self._scanning = False

    def _parse_scan_line(self, line: str) -> None:
        m = _SCAN_RE.search(line)
        if not m:
            return
        mac, name, rssi = m.group(1), m.group(2).strip(), int(m.group(3))
        if name in ("(unknown)", ""):
            name = mac
        is_new = mac not in self._devices
        self._devices[mac] = {
            "mac": mac,
            "name": name,
            "rssi": rssi,
            "paired": self._devices.get(mac, {}).get("paired", False),
            "connected": self._devices.get(mac, {}).get("connected", False),
            "connecting": False,
        }
        if is_new and self._on_device:
            try:
                self._on_device(self._devices[mac])
            except Exception:
                log.exception("on_device callback error")

    # -- device queries -------------------------------------------------------

    async def list_paired(self) -> list[dict[str, Any]]:
        return await self._query_devices("paired")

    async def list_connected(self) -> list[dict[str, Any]]:
        return await self._query_devices("connected")

    async def _query_devices(self, filter_kind: str = "") -> list[dict[str, Any]]:
        import subprocess

        argv = ["bluetoothctl", "devices"]
        if filter_kind:
            argv.append(filter_kind)
        try:
            proc = await asyncio.to_thread(
                subprocess.run, argv, capture_output=True, text=True, timeout=5
            )
        except FileNotFoundError:
            return []
        if proc.returncode != 0:
            return []
        paired_macs = set()
        connected_macs = set()
        for kind in ("paired", "connected"):
            try:
                p = await asyncio.to_thread(
                    subprocess.run,
                    ["bluetoothctl", "devices", kind],
                    capture_output=True, text=True, timeout=5,
                )
                for lm in _DEV_RE.finditer(p.stdout or ""):
                    (paired_macs if kind == "paired" else connected_macs).add(
                        lm.group(1).upper()
                    )
            except Exception:  # noqa: BLE001
                pass
        results: list[dict[str, Any]] = []
        for dm in _DEV_RE.finditer(proc.stdout or ""):
            mac = dm.group(1)
            name = dm.group(2).strip() or mac
            results.append({
                "mac": mac,
                "name": name,
                "rssi": 0,
                "paired": mac.upper() in paired_macs,
                "connected": mac.upper() in connected_macs,
                "connecting": False,
            })
        return results

    # -- connect / pair / disconnect / forget ---------------------------------

    async def pair(self, mac: str) -> tuple[bool, str]:
        return await self._bt_cmd(f"pair {mac}")

    async def trust(self, mac: str) -> tuple[bool, str]:
        return await self._bt_cmd(f"trust {mac}")

    async def connect(self, mac: str) -> tuple[bool, str]:
        return await self._bt_cmd(f"connect {mac}")

    async def disconnect(self, mac: str) -> tuple[bool, str]:
        return await self._bt_cmd(f"disconnect {mac}")

    async def forget(self, mac: str) -> tuple[bool, str]:
        return await self._bt_cmd(f"remove {mac}")

    async def _bt_cmd(self, cmd: str) -> tuple[bool, str]:
        import subprocess

        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                ["bluetoothctl", cmd],
                capture_output=True, text=True, timeout=30,
            )
        except FileNotFoundError:
            return False, "bluetoothctl 未安装"
        except subprocess.TimeoutExpired:
            return False, "操作超时"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        out = (proc.stdout or "") + (proc.stderr or "")
        failed = (
            proc.returncode != 0
            or "Failed" in out
            or "not available" in out
        )
        if failed:
            first = (out or "").strip().splitlines()
            msg = first[-1] if first else "操作失败"
            return False, msg
        return True, "完成"

    async def close(self) -> None:
        await self.stop_scan()


_scanner: BluetoothScanner | None = None


def get_scanner() -> BluetoothScanner:
    global _scanner
    if _scanner is None:
        _scanner = BluetoothScanner()
    return _scanner
