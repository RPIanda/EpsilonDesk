# -*- coding: utf-8 -*-
"""edesk 桌面启动器：双击即用。

行为：
  1. 问一句 127.0.0.1:8080 的健康检查口 —— 确实是 edesk 在跑就直接开浏览器，不重复起进程；
  2. 端口被别的程序占了（连得通但不答我们）：往 8081…8089 退，找第一个空位起服务；
  3. 服务没跑：新开一个 edesk-dev-server 控制台窗口拉起 dev 服务器
     （关掉那个窗口 = 停服），最多等 10 秒，起来后开浏览器指向实际端口。

2026-12-05 免登录：不再有登录账号，进场即桌面。
"""

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

REPO = os.path.dirname(os.path.abspath(__file__))
PORT = 8080
# 8080 被别的程序占了就往后面退几档（2026-11-29 实测：本机 0.0.0.0:8080 归 Windows
# 自己的 svchost 服务，TCP 连得通但永远不吐字节——旧版只探 TCP，就把它当成
# 「edesk 已在跑」，直接开浏览器，页面自然点了没反应）。
FALLBACK_PORTS = (8081, 8082, 8083, 8084, 8085, 8086, 8087, 8088, 8089)


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ours_alive(port):
    """问一句 /api/v1/healthz（服务端免登录的健康检查口）：只有 edesk 自己会答 200。
    TCP 连得通不等于服务是我们的，必须拿到 HTTP 200 才算。"""
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v1/healthz", timeout=1.5) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def url_for(port):
    return f"http://127.0.0.1:{port}/desk/"


def pick_port():
    """返回要用的端口：8080 上确实是 edesk 就用它；被占但不是我们的就退到后面第一个空位。"""
    if ours_alive(PORT):
        return PORT
    if not port_open(PORT):
        return PORT
    for cand in FALLBACK_PORTS:
        if ours_alive(cand):
            return cand
        if not port_open(cand):
            return cand
    return None


def python_cli():
    """双击 .pyw 时 sys.executable 是 pythonw.exe——它没有控制台，
    服务端日志无处可看，崩了也是静默。规整成同目录 python.exe。"""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[: -len("pythonw.exe")] + "python.exe"
        if os.path.isfile(cand):
            return cand
    return exe


def notify(text):
    """pythonw 名下 print/input 都是静默死路，报错只能用系统消息框（ctypes 标准库）。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "edesk 启动器", 0x30)
    except Exception:
        pass


def main():
    port = pick_port()
    if ours_alive(port):
        webbrowser.open(url_for(port))
        return 0

    script = os.path.join(REPO, "scripts", "dev_serve.py")
    if not os.path.isfile(script):
        notify(f"找不到 edesk 仓库：{REPO}")
        return 1

    # 整条命令用「字符串命令行」直交 CreateProcess，由 cmd.exe 自己解析引号。
    # 2026-09-26 实锤的反面教材：列表参数会被 subprocess 转义成 \"...\"，
    # cmd 把 '"C:\...\pythonw.exe\""' 当成命令名 →「不是内部或外部命令」，双击必炸。
    cmdline = (
        f'cmd.exe /k title edesk-dev-server && '
        f'"{python_cli()}" "{script}" --port {port}'
    )
    subprocess.Popen(cmdline, cwd=REPO,
                     creationflags=subprocess.CREATE_NEW_CONSOLE)

    for _ in range(20):
        time.sleep(0.5)
        if ours_alive(port):
            webbrowser.open(url_for(port))
            return 0

    if port != PORT:
        notify(f"服务在 {port} 端口 10 秒内没有起来。\n\n请看一眼刚弹出的 "
               f"edesk-dev-server 窗口里的报错，把红字部分发给我。")
    else:
        notify("服务 10 秒内没有起来。\n\n请看一眼刚弹出的 edesk-dev-server "
               "窗口里的报错，把红字部分发给我。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
