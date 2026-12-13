"""``bt.*`` WebSocket frame handler: scan / connect / pair / disconnect / forget.

Follows the terminal.py pattern: admin-only, publisher callback for pushing
events to the client.  All operations delegate to ``BluetoothScanner``
(bluetoothctl subprocess) after checking adapter status from the radio
service (rfkill / PowerShell).

Event frames pushed to the client:
  bt.scan_started | bt.device_found | bt.scan_done | bt.scan_error
  bt.connecting | bt.connected | bt.connect_error
  bt.disconnected | bt.disconnect_error
  bt.paired | bt.pair_error
  bt.forgotten | bt.forget_error
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from ..bluetooth import BluetoothError
from ..bluetooth_scanner import get_scanner
from .middleware import state_of

log = logging.getLogger("edesk.api.bluetooth_ws")

__all__ = ["handle_ws_frame"]


async def handle_ws_frame(
    app: web.Application, conn: Any, kind: str, frame: dict[str, Any]
) -> None:
    state = state_of(app)
    if not state.bluetooth:
        await conn.send({"type": "bt.error", "error": "蓝牙不可用"})
        return
    if not getattr(conn, "admin", False):
        await conn.send({"type": "bt.error", "error": "仅管理员可操作蓝牙"})
        return

    async def publish(payload: dict[str, Any]) -> None:
        await conn.send(payload)

    try:
        if kind == "bt.scan_start":
            await _handle_scan_start(state, conn, publish, frame)
        elif kind == "bt.scan_stop":
            await _handle_scan_stop(publish)
        elif kind == "bt.connect":
            await _handle_connect(state, conn, publish, frame)
        elif kind == "bt.disconnect":
            await _handle_disconnect(state, publish, frame)
        elif kind == "bt.pair":
            await _handle_pair(state, publish, frame)
        elif kind == "bt.forget":
            await _handle_forget(state, publish, frame)
        else:
            await conn.send({"type": "bt.error", "error": f"未知帧类型 {kind!r}"})
    except Exception:
        log.exception("bluetooth frame error")
        await conn.send({"type": "bt.error", "error": "内部错误"})


async def _check_adapter(state: Any, conn: Any) -> bool:
    """Return True if adapter is present and powered; send error frame if not."""
    try:
        status = await state.bluetooth.status()
    except BluetoothError as exc:
        await conn.send({"type": "bt.error", "error": str(exc)})
        return False
    if not status.get("present"):
        await conn.send({"type": "bt.error", "error": "未检测到蓝牙硬件"})
        return False
    if not status.get("powered"):
        await conn.send({"type": "bt.error", "error": "蓝牙已关闭，请先打开"})
        return False
    return True


async def _handle_scan_start(
    state: Any, conn: Any, publish: Any, frame: dict[str, Any]
) -> None:
    if not await _check_adapter(state, conn):
        return
    scanner = get_scanner()
    duration = min(float(frame.get("duration", 10)), 30)

    async def on_device(device: dict[str, Any]) -> None:
        await publish({"type": "bt.device_found", "device": device})

    await scanner.start_scan(duration=duration, on_device=on_device)
    await publish({"type": "bt.scan_started", "duration": duration})

    async def wait_and_notify() -> None:
        while scanner.scanning:
            await asyncio.sleep(0.5)
        await publish({
            "type": "bt.scan_done",
            "devices": scanner.devices(),
        })

    asyncio.create_task(wait_and_notify())


async def _handle_scan_stop(publish: Any) -> None:
    scanner = get_scanner()
    await scanner.stop_scan()
    await publish({"type": "bt.scan_done", "devices": scanner.devices()})


async def _handle_connect(
    state: Any, conn: Any, publish: Any, frame: dict[str, Any]
) -> None:
    if not await _check_adapter(state, conn):
        return
    mac = frame.get("mac", "")
    if not mac:
        await conn.send({"type": "bt.connect_error", "error": "缺少设备地址"})
        return
    await publish({"type": "bt.connecting", "mac": mac})
    scanner = get_scanner()
    ok, msg = await scanner.connect(mac)
    if ok:
        await publish({"type": "bt.connected", "mac": mac, "message": msg})
    else:
        await publish({"type": "bt.connect_error", "mac": mac, "error": msg})


async def _handle_disconnect(state: Any, publish: Any, frame: dict[str, Any]) -> None:
    mac = frame.get("mac", "")
    if not mac:
        return
    scanner = get_scanner()
    ok, msg = await scanner.disconnect(mac)
    if ok:
        await publish({"type": "bt.disconnected", "mac": mac})
    else:
        await publish({"type": "bt.disconnect_error", "mac": mac, "error": msg})


async def _handle_pair(state: Any, publish: Any, frame: dict[str, Any]) -> None:
    mac = frame.get("mac", "")
    if not mac:
        return
    scanner = get_scanner()
    ok, msg = await scanner.pair(mac)
    if ok:
        await scanner.trust(mac)
        await publish({"type": "bt.paired", "mac": mac})
    else:
        await publish({"type": "bt.pair_error", "mac": mac, "error": msg})


async def _handle_forget(state: Any, publish: Any, frame: dict[str, Any]) -> None:
    mac = frame.get("mac", "")
    if not mac:
        return
    scanner = get_scanner()
    ok, msg = await scanner.forget(mac)
    if ok:
        await publish({"type": "bt.forgotten", "mac": mac})
    else:
        await publish({"type": "bt.forget_error", "mac": mac, "error": msg})
