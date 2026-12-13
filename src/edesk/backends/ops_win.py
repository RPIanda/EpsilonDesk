"""edesk · ops_win.py — Windows 服务真列举（仅开发机）。

病根（2026-09-26 批注「无法挂在服务」）：ops 一直只有 OpsLinuxBackend，
Windows 上 systemctl 不存在 → /units 恒 501，服务页整页空白。

这里继承它、只换 units 三动词与 power：
- list_units / unit_status：Get-CimInstance Win32_Service（无需管理员），
  zh-CN 系统的 DisplayName 自带中文，中文搜索天然能命中；
- unit_action：Start/Stop/Restart-Service——非管理员会失败，
  $ErrorActionPreference='Stop' 前置防「非终止错误被吞成成功」
  （Windows 蓝牙假成功同款教训，见 bluetooth.py 批注）；
- power：开发机不许被网页关机，保持诚实 501（目标机是 Ubuntu）；
- 其余动词（journal/ufw/netplan/timezone/hostnamectl/ip_addr）原样继承
  父类：工具不存在 → 照常 501，不演。
"""

from __future__ import annotations

import json
from typing import Any

from .ops_linux import OpsError, OpsLinuxBackend, ServiceUnit, validate_token

__all__ = ["WinOpsBackend", "parse_services"]

_PS = "powershell"

# CIM State → 面板 active_state 词表（前端 stateOf 认 systemd 词汇，不发明新词）
_STATE_MAP = {
    "running": "active",
    "stopped": "inactive",
    "start pending": "activating",
    "stop pending": "deactivating",
    "unknown": "failed",
}


def parse_services(rows: Any) -> tuple[ServiceUnit, ...]:
    """Win32_Service 行（dict 或 list[dict]）→ ServiceUnit 元组。纯函数，可单测。"""
    if isinstance(rows, dict):          # ConvertTo-Json 单结果不套数组
        rows = [rows]
    units: list[ServiceUnit] = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("Name") or "")
        if not name:
            continue
        state = str(r.get("State") or "").strip().lower()
        units.append(ServiceUnit(
            name=name,
            load_state="loaded",       # CIM 能列出来就是"已加载"
            active_state=_STATE_MAP.get(state, "failed"),
            sub_state=state or "unknown",
            description=str(r.get("DisplayName") or ""),
        ))
    return tuple(units)


def _ps_script(body: str) -> str:
    """统一前缀：UTF-8 输出（防 zh-CN OEM 码页把中文 DisplayName 弄成乱码）+
    终止式错误（防非终止错误被吞，退出码仍 0 演成成功）。"""
    return ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "$ErrorActionPreference='Stop'; " + body)


class WinOpsBackend(OpsLinuxBackend):
    """systemd 词汇的 Windows 服务面；runner/tool_exists 注入口径同父类。"""

    async def list_units(self, *, unit_type: str = "service",
                         all_units: bool = True) -> tuple[ServiceUnit, ...]:
        # Windows 没有 unit_type/all 概念：一律列全部服务（字段诚实映射即可）。
        out = await self.run(_PS, "-NoProfile", "-Command", _ps_script(
            "Get-CimInstance Win32_Service | "
            "Select-Object Name,DisplayName,State | ConvertTo-Json -Compress"
        ))
        try:
            rows = json.loads(out.lstrip("\ufeff").strip() or "[]")
        except json.JSONDecodeError as exc:
            raise OpsError(f"powershell json parse failed: {exc}") from exc
        return parse_services(rows)

    async def unit_status(self, unit: str) -> dict[str, Any]:
        validate_token(unit, what="unit name")
        out = await self.run(_PS, "-NoProfile", "-Command", _ps_script(
            f"Get-CimInstance Win32_Service -Filter \"Name='{unit}'\" | "
            "Select-Object * | ConvertTo-Json -Compress"
        ))
        try:
            rows = json.loads(out.lstrip("\ufeff").strip() or "{}")
        except json.JSONDecodeError:
            return {}
        return rows if isinstance(rows, dict) else {}

    async def unit_action(self, action: str, unit: str) -> str:
        if action not in ("start", "stop", "restart", "reload"):
            raise ValueError(f"unit action not allowed: {action!r}")
        if action == "reload":
            raise OpsError("Windows services do not support reload", unavailable=True)
        validate_token(unit, what="unit name")
        body = {
            "start": f"Start-Service -Name '{unit}'",
            "stop": f"Stop-Service -Name '{unit}' -Force",
            "restart": f"Restart-Service -Name '{unit}' -Force",
        }[action]
        out = await self.run(_PS, "-NoProfile", "-Command", _ps_script(
            body + "; 'OK'"))
        return out

    # -- power：开发机保持诚实 501（关机走真机的电源岛） ----------------------

    def power_unavailable_reason(self, action: str | None = None) -> str | None:
        return "power verbs are disabled on the Windows dev box (target device is Ubuntu)"

    async def power(self, action: str) -> str:
        raise OpsError(self.power_unavailable_reason() or "power unavailable",
                       unavailable=True)
