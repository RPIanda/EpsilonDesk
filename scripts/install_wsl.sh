#!/usr/bin/env bash
# eDesk 一键安装：装环境依赖，然后拉起桌面（serve + kiosk 窗）。
#
# 用法（在本机 Ubuntu/Debian 里跑，含 WSL）：
#   bash scripts/install_wsl.sh            # 只装依赖 + 跑测试
#   bash scripts/install_wsl.sh --start    # 装完顺手起桌面
#   bash scripts/install_wsl.sh --full     # 再加媒体解码 / WiFi / 防火墙依赖
#
# 纪律：不 pip 安装、不打包（项目无 build-system，跑源码树 PYTHONPATH=src）。
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

START=0; FULL=0
for a in "$@"; do
  case "$a" in
    --start) START=1 ;;
    --full)  FULL=1 ;;
    *) echo "未知参数：$a（可用 --start / --full）"; exit 2 ;;
  esac
done

SUDO=""
[ "$(id -u)" = 0 ] || SUDO="sudo"

PY="$(python3 -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null || echo none)"
case "$PY" in
  none) echo "缺 python3，先装它"; exit 1 ;;
esac
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,12,1) else 1)' \
  || { echo "Python $PY 低于地板 3.12.1，eDesk 不可用（见 README「多发行版支持」）"; exit 1; }
echo "== Python $PY 达标 =="

# 依赖包名来自 README 支持表 + renderer_webkitgtk._REQUIRED_PACKAGES。
PKGS="python3 python3-aiohttp python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 libwebkitgtk-6.0-4 \
fonts-noto-cjk fonts-dejavu-core"
[ "$FULL" = 1 ] && PKGS="$PKGS labwc gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
gstreamer1.0-libav gstreamer1.0-pulseaudio network-manager ufw"

echo "== 装依赖：$SUDO apt install $PKGS =="
$SUDO apt-get update -qq
$SUDO apt-get install -y --no-install-recommends $PKGS

echo "== 自检：aiohttp / gi 可用性 =="
python3 -c 'import aiohttp; print("aiohttp", aiohttp.__version__)' || echo "!! aiohttp 不可用，服务起不来"
python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("WebKit","6.0"); print("WebKitGTK 6.0 OK")' \
  || echo "◇ WebKitGTK 6.0 不可用：本机屏（L3）关闭，局域网（L4）照常用"

echo "== 跑测试 =="
python3 -m unittest discover -s tests || { echo "!! 测试未过，先别起服务"; exit 1; }

if [ "$START" = 1 ]; then
  bash scripts/start_desktop_wsl.sh
else
  echo "起服务：PYTHONPATH=src python3 -m edesk serve"
  echo "起桌面：bash scripts/start_desktop_wsl.sh"
fi
