#!/usr/bin/env python3
"""一键在开发机（Windows / WSL / Linux）跑起 edesk 面板。

做三件事：把 src/ 放进 PYTHONPATH、指定一个仓库内的运行态目录（会话/审计
落在 .dev-state/，不碰系统路径）、在 Windows 上启用 mock 认证后端（PAM 不可用）。
然后 exec 起 `python -m edesk serve`。纯标准库，不装任何依赖。

用法：
    python scripts/dev_serve.py            # 默认 http://127.0.0.1:8080
    python scripts/dev_serve.py --port 8090
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
STATE = REPO / ".dev-state"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="run edesk panel on a dev box")
    parser.add_argument("--port", type=int, default=8080, help="HTTP 端口（默认 8080）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    args = parser.parse_args(argv)

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    STATE.mkdir(exist_ok=True)
    env.setdefault("EDESK_STATE_DIR", str(STATE))
    env.setdefault("EDESK_ALLOW_MOCK_AUTH", "1")
    env.setdefault("EDESK_LOG_LEVEL", "INFO")

    # 端口/地址写进一份临时配置，避免污染仓库里的示例配置。
    # 注意：不设置 static_root —— 根保持仓库 web/，v2 前端走 /desk/ 路径。
    # v2 的 index.html 用 ../vendor/ 引用官方素材，换根会 404。
    toml = STATE / "dev.toml"
    toml.write_text(
        f"[server]\nhttp_port = {args.port}\nlisten_address = \"{args.host}\"\n"
        f"\n[renderer]\nenabled = false\n",
        encoding="utf-8",
    )

    url = f"http://{args.host}:{args.port}/desk/"
    print(f"edesk 面板  ->  {url}")
    print(f"运行态目录      ->  {STATE}")
    print("-" * 60)

    cmd = [sys.executable, "-m", "edesk", "serve", "--config", str(toml)]
    try:
        # cwd 用 .dev-state 而不是仓库根：这是 2026-09-25 那个坑留下的保险。当时根上的
        # 启动器与包同名（edesk.pyw），而 Windows 的 SOURCE_SUFFIXES 含 .pyw，
        # `python -m edesk` 会跑进启动器而不是 src/edesk 包。启动器现已按项目名
        # 统一改成 edesk.pyw，同名遮蔽不再发生，这条保险照旧留着。
        return subprocess.call(cmd, env=env, cwd=str(STATE))
    except KeyboardInterrupt:  # pragma: no cover -- 手动 Ctrl+C 停服
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
