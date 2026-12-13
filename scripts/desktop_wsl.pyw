# -*- coding: utf-8 -*-
"""eDesk WSL 桌面一键启动器（Windows 双击，无控制台窗）。

保险点（相对 scripts/start_desktop_wsl.sh 手敲）：
  1) 先体检：weston 未开 gfx 重定向（use_gfxredir ≠ 1）= WSLg 图形通道坏
     （灰窗病根，2026-10-02 实锤），弹窗引导你亲跑 `wsl --shutdown`（重则重启 Windows），
     不再闷头起一个灰窗挡手；
  2) 代码同步：起窗前把 Windows 侧 src/ web/ rsync 进 WSL，永不跑旧代码；
  3) serve 每次起窗前必重启（旧进程不换＝rsync 的新代码进不了内存），
     并等 8080 端口真应答，绝不空页起窗；
  4) kiosk 前台托管（本进程盯它）：你点 ✕ 关窗 = 正常退出、不再拉起；
     崩溃退出 = 自动重启至多 3 次；WSL 发行版整个没了（桌面内真关机）=
     静默收工，绝不把刚关掉的 VM 又拉起来。

日志：%TEMP%\\edesk_wsl.log。真身住仓库，桌面放两行桩指过来。
用法：双击运行；`python desktop_wsl.pyw --check` 只体检打印、不弹窗不起窗。
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import time

DISTRO = "Ubuntu"
# 两个位置都可按现场覆盖；默认值不含任何个人路径：
#   EDESK_WIN_REPO  Windows 侧仓库根（默认＝本脚本的上一级目录）
#   EDESK_WSL_REPO  WSL 侧运行副本（默认＝WSL 用户主目录下的 edesk）
_WIN_REPO_WIN = os.environ.get(
    "EDESK_WIN_REPO",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DRIVE, _REST = os.path.splitdrive(_WIN_REPO_WIN)
WIN_REPO = ("/mnt/%s%s" % (_DRIVE[:1].lower(), _REST.replace("\\", "/"))
            if _DRIVE else _WIN_REPO_WIN.replace("\\", "/"))
WSL_REPO = os.environ.get("EDESK_WSL_REPO", "$HOME/edesk")
URL = "http://127.0.0.1:8080"
KIOSK_ARGS = ("--url {u} --no-fullscreen --width 1280 --height 800"
              .format(u=URL))
KIOSK_LOG = "/tmp/edesk-kiosk.log"
SERVE_LOG = "/tmp/edesk-serve.log"
MAX_RESTARTS = 3
LOG_FILE = os.path.join(tempfile.gettempdir(), "edesk_wsl.log")

NO_WINDOW = 0x08000000  # subprocess.CREATE_NO_WINDOW
MB_OK, MB_YESNO, MB_ICONWARNING, MB_ICONERROR = 0x0, 0x4, 0x30, 0x10
IDYES = 6
TITLE = "eDesk 桌面"


def log(msg):
    line = "%s %s\n" % (time.strftime("%H:%M:%S"), msg)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def box(text, flags=MB_OK):
    """弹窗；--check 模式或无 GUI 时退回打印。"""
    if CHECK:
        print(text)
        return IDYES
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags)


def wsl(cmd, timeout=120):
    """WSL 内跑一条 bash -c；只信退出码，stdout 是 UTF-16 仅供取尾日志。"""
    return subprocess.run(
        ["wsl.exe", "-d", DISTRO, "--", "bash", "-c", cmd],
        capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
    )


def wsl_out(cmd, timeout=120):
    r = wsl(cmd, timeout)
    return (r.stdout or b"").decode("utf-16-le", "replace")


def distro_running():
    """`wsl -l --running` 里有没有本发行版（不会把 VM 拉起来）。"""
    r = subprocess.run(["wsl.exe", "-l", "--running"],
                       capture_output=True, timeout=60,
                       creationflags=NO_WINDOW)
    return DISTRO.lower() in (r.stdout or b"").decode("utf-16-le", "replace").lower()


def sync_repo():
    """Windows 侧真 git 库 → WSL 运行副本；失败只告警不拦路。

    第三方 TUI 不随仓库同步：它们在两台机器上各自用 scripts/install.py
    装进系统 PATH。这里只需要同步代码本身。
    """
    cmd = ("rsync -a {w}/src/ {r}/src/ && rsync -a {w}/web/ {r}/web/"
           .format(w=WIN_REPO, r=WSL_REPO))
    rc = wsl(cmd).returncode
    log("rsync src+web -> rc=%d" % rc)
    if rc:
        box("代码同步没成功（退出码 %d），本次可能起的是 WSL 里的旧代码。"
            "不影响继续，但观感异常时先想到这条。" % rc, MB_ICONWARNING)


def wslg_healthy():
    """真判据 = weston 报 gfx 重定向通道已开（use_gfxredir = 1）。
    /mnt/shared_memory 目录是懒挂载，开机初期不存在属正常，不能当判据。"""
    rc = wsl("grep -q 'use_gfxredir = 1' /mnt/wslg/weston.log").returncode
    log("wslg gfxredir -> rc=%d" % rc)
    return rc == 0


def kill_serve():
    """重启 serve：rsync 只换磁盘，内存里的旧 serve 还是旧代码。

    保活重构（连接即心跳续 session）住在服务端，旧进程不换掉，已开的
    终端会话会晾一会儿就失效。session 真值在状态目录的 sessions.sqlite
    （WAL、跨重启），所以起窗时这一杀不会把现有会话一起丢掉。
    """
    rc = wsl("pkill -f 'edesk serv[e]'").returncode
    log("serve kill -> rc=%d (1=本就没跑)" % rc)
    time.sleep(1)


def ensure_serve():
    """serve 不在就后台补起，然后等 /desk/ 真应答（最多 ~20s）。"""
    if wsl("pgrep -f 'edesk serv[e]'").returncode != 0:
        log("serve not running, starting")
        # ( … & ) + sleep 2：bash 前台多留两秒，否则 wsl.exe 退出时把刚
        # 后台化的 serve 连进程树一起收走（10-04 实锤：日志文件都没生成）。
        rc = wsl("cd {r} && ( EDESK_STATE_DIR=$HOME/.local/state/edesk"
                 " PYTHONPATH=src setsid nohup python3 -m edesk serve"
                 " > {lg} 2>&1 < /dev/null & ) ; sleep 2"
                 .format(r=WSL_REPO, lg=SERVE_LOG)).returncode
        log("serve start cmd rc=%d" % rc)
    probe = ("python3 -c \"import urllib.request as u;"
             " u.urlopen('%s/desk/', timeout=2)\"" % URL)
    for _ in range(20):
        if wsl(probe, timeout=15).returncode == 0:
            log("serve port OK")
            return True
        time.sleep(1)
    tail = wsl_out("tail -n 15 %s" % SERVE_LOG)[-800:]
    box("服务起不来：%s/desk/ 一直不应答。\n\n%s 尾部：\n%s"
        % (URL, SERVE_LOG, tail), MB_ICONERROR)
    return False


def kill_kiosk():
    """清掉散养的老 kiosk（本启动器只认自己托管的那个）。"""
    wsl("pkill -f 'renderer_webkitgt[k]'")
    time.sleep(1)


def run_kiosk_once():
    """前台阻塞跑 kiosk；退出码 0=你点了关窗。stderr 追加进 WSL 日志。"""
    cmd = ("cd {r} && LIBGL_ALWAYS_SOFTWARE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1"
           " PYTHONPATH=src python3 -m edesk.backends.renderer_webkitgtk"
           " {a} 2>>{lg}".format(r=WSL_REPO, a=KIOSK_ARGS, lg=KIOSK_LOG))
    return subprocess.run(
        ["wsl.exe", "-d", DISTRO, "--", "bash", "-c", cmd],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
    ).returncode


def watch_kiosk():
    for attempt in range(1, MAX_RESTARTS + 2):
        rc = run_kiosk_once()
        log("kiosk exit rc=%s (attempt %d)" % (rc, attempt))
        if rc == 0:
            return  # 用户主动关窗
        if not distro_running():
            log("distro gone (real shutdown), quit quietly")
            return
        if attempt <= MAX_RESTARTS:
            box("桌面窗崩了（退出码 %s），2 秒后自动重拉（第 %d/%d 次）。"
                % (rc, attempt, MAX_RESTARTS), MB_ICONWARNING)
            time.sleep(2)
    tail = wsl_out("tail -n 20 %s" % KIOSK_LOG)[-1200:]
    box("桌面窗连崩 %d 次，放弃自动重启。\n\n%s 尾部：\n%s"
        % (MAX_RESTARTS, KIOSK_LOG, tail), MB_ICONERROR)


def check_only():
    print("distro running :", distro_running())
    print("wslg shmem ok  :", wslg_healthy())
    print("serve running  :", wsl("pgrep -f 'edesk serv[e]'").returncode == 0)
    print("kiosk running  :", wsl("pgrep -f 'renderer_webkitgt[k]'").returncode == 0)


def main():
    global CHECK
    CHECK = "--check" in sys.argv[1:]
    log("launcher start argv=%s" % sys.argv[1:])
    if CHECK:
        check_only()
        return 0
    if not wslg_healthy():
        answer = box(
            "WSLg 图形通道体检不合格：weston 未开启 gfx 重定向（use_gfxredir ≠ 1）。\n"
            "现在起窗大概率是灰屏（标题带 [WARN:COPY MODE]）。\n\n"
            "修法：在你自己的终端跑    wsl --shutdown    等半分钟再双击本图标；"
            "若仍灰，重启 Windows（挂载在 Windows 侧 WSL 服务开机时建立）。\n\n"
            "仍要继续尝试起窗吗？", MB_YESNO | MB_ICONWARNING)
        if answer != IDYES:
            return 0
    sync_repo()
    kill_serve()
    if not ensure_serve():
        return 1
    kill_kiosk()
    watch_kiosk()
    return 0


CHECK = False

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # 双击场景下没控制台，异常必须可见
        log("launcher crashed: %r" % exc)
        box("启动器出错了：%s\n\n细节见 %s" % (exc, LOG_FILE), MB_ICONERROR)
        raise SystemExit(1)
