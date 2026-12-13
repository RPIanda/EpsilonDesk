#!/bin/bash
# edesk WSL 桌面一键启动器：serve + kiosk 窗。
# 用法：bash scripts/start_desktop_wsl.sh
# 纪律：已活的 serve/kiosk 不重复起。
# 批廿八④：独立终端窗已撤——终端能力只由桌面内 Terminal App 承担
# （WS 连本机 WSL PTY、实时回显）；wslg_term_window.py 保留作样机，不再默认起。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

if ! ps -eo args | grep -qE 'edesk serv[e]'; then
  EDESK_STATE_DIR="$HOME/.local/state/edesk" PYTHONPATH=src \
    setsid nohup python3 -m edesk serve > /tmp/edesk-serve.log 2>&1 < /dev/null &
  sleep 2
fi

if ! ps -eo args | grep -q 'renderer_webkitgt[k]'; then
  LIBGL_ALWAYS_SOFTWARE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1 PYTHONPATH=src \
    setsid nohup python3 -m edesk.backends.renderer_webkitgtk \
    --url http://127.0.0.1:8080 --no-fullscreen --width 1280 --height 800 \
    > /tmp/edesk-kiosk.log 2>&1 < /dev/null &
fi

echo "== ps =="
ps -eo pid,args | grep -E 'edesk serv[e]|renderer_webkitgt[k]' || echo "NOT RUNNING"
