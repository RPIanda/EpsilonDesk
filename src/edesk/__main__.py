"""``python -m edesk serve`` -- process entry point and backend factory.

This is design section 4.2's t0-t3/t5 assembly: paths resolve first (real
system locations on a board, an opt-in state directory elsewhere so a dev
box runs the same code), the audit log starts before anything auditable,
then backends are probed real-first/mock-fallback, then the web app is
handed to the dual listener. Renderer launch is *not* here: L3 is a
separate systemd unit reaching this process over HTTP/WS, never a child.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import sys
from pathlib import Path

from .audit import AuditLog, FileAuditSink
from .auth import LoginGuard, build_auth_backend
from .backends.base import MetricsBackend
from .backends.metrics_mock import MockMetricsBackend
from .backends.net_mock import MockNetBackend
from .backends.ops_linux import OpsLinuxBackend
from .config import EdeskConfig, load_config
from .session import SessionManager
from .wifi_boot import WifiBootGuard

log = logging.getLogger("edesk")

# Terminal backend imports (guarded by os.name)
if os.name == "posix":
    try:
        from .backends.terminal_pty import PtyTerminalBackend, probe_shell
    except ImportError:  # pragma: no cover -- non-posix fallback
        PtyTerminalBackend = None  # type: ignore
        probe_shell = lambda x: None  # type: ignore

if os.name == "nt":
    # ConPTY = Windows 上唯一一条真 tty 的路（Win10 1809+ 内建，纯 ctypes，零依赖）。
    # 没有它就退回 exec 后端：一行一进程、跑完才出字、交互程序全废。
    try:
        from .backends.terminal_conpty import ConPtyTerminalBackend, probe_shell_win
    except ImportError:  # pragma: no cover -- 非 nt / 老 Windows
        ConPtyTerminalBackend = None  # type: ignore
        probe_shell_win = lambda x: None  # type: ignore

#: Dev-box override; on a real board these system paths are the defaults.
ENV_STATE_DIR = "EDESK_STATE_DIR"

#: Opt out of real metric collection (demo recordings, odd sandboxes).
ENV_FORCE_MOCK_METRICS = "EDESK_FORCE_MOCK_METRICS"


def _build_metrics_backend() -> MetricsBackend:
    """Real numbers first; the mock only when the OS truly can't answer.

    The panel shipped for a week with mock metrics hardcoded -- the user
    called it out ("数据不是真实的") on 2026-09-25, closing the P1-T5 TODO.
    Honesty rule: whatever the backend cannot probe stays absent, and the
    snapshot's ``source`` field ('proc'/'win32'/'mock') labels provenance.
    """
    if os.environ.get(ENV_FORCE_MOCK_METRICS) == "1":
        log.warning("metrics backend: mock forced by %s", ENV_FORCE_MOCK_METRICS)
        return MockMetricsBackend()
    if sys.platform.startswith("linux"):
        try:
            from .backends.metrics_proc import LinuxProcMetrics
            backend = LinuxProcMetrics()
            if backend.capabilities() & {"cpu", "memory"}:
                log.info("metrics backend: /proc + /sys (real)")
                return backend
            log.warning("procfs readable but yielded no cpu/memory; mock")
        except OSError as exc:
            log.warning("proc metrics unusable (%s); mock", exc)
    elif os.name == "nt":
        try:
            from .backends.metrics_proc import WindowsSystemMetrics
            backend = WindowsSystemMetrics()
            log.info("metrics backend: win32 kernel32 (real, dev box)")
            return backend
        except (OSError, RuntimeError) as exc:
            log.warning("win32 metrics unusable (%s); mock", exc)
    log.warning("metrics backend: mock -- dashboard numbers are invented")
    return MockMetricsBackend()


def _paths(config: EdeskConfig) -> dict[str, Path]:
    override = os.environ.get(ENV_STATE_DIR)
    if override:
        base = Path(override).expanduser()
        return {
            "run": base / "run",
            "lib": base / "lib",
            "log": base / "logs",
        }
    return {"run": Path("/run/edesk/sessions"),
            "lib": Path("/var/lib/edesk"),
            "log": Path("/var/log/edesk")}


def _ensure_writable(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".edesk-write-test"
        probe.touch()
        probe.unlink()
        return path
    except OSError:
        fallback = Path.home() / ".edesk" / path.name.replace("/", "_")
        log.warning("%s not writable; falling back to %s", path, fallback)
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _build_wifi_stack(config: EdeskConfig, paths: dict[str, Path]):
    """Real NetworkManager when present; otherwise the mock radio + no
    write controller -- the panel still boots and says so (t2 degradation
    rule). Returns (net_backend, wifi_config, boot_guard, ap_ssid, ap_pw)."""
    wifi_cfg = config.wifi
    if shutil.which("nmcli"):
        from .backends.net_nm import (
            NmNetBackend,
            NmWifiConfig,
            derive_ap_ssid,
            load_or_create_ap_password,
        )

        net = NmNetBackend()
        ctrl = NmWifiConfig()
        ap_ssid = wifi_cfg.ap_ssid or derive_ap_ssid(socket.gethostname())
        if wifi_cfg.ap_password:
            ap_password = wifi_cfg.ap_password
        else:
            psk_dir = _ensure_writable(paths["lib"] / "wifi")
            ap_password = load_or_create_ap_password(psk_dir / "ap.psk")

        async def probe() -> bool:
            link = await net.wireless_link()
            return bool(link and link.connected)

        guard = WifiBootGuard(
            probe=probe,
            hotspot_up=lambda: ctrl.hotspot_up(ssid=ap_ssid, password=ap_password,
                                               band=wifi_cfg.ap_band),
            hotspot_down=ctrl.hotspot_down,
            deadline_seconds=wifi_cfg.boot_deadline_seconds,
            poll_seconds=wifi_cfg.poll_seconds,
            has_known_networks=ctrl.has_known_networks,
            auto_off=wifi_cfg.ap_auto_off,
            keep_alive=wifi_cfg.ap_keep_alive,
        ) if wifi_cfg.enabled else None
        return net, ctrl, guard, ap_ssid, ap_password

    if os.name != "nt" and shutil.which("netsh.exe"):
        # WSL2 无 nmcli 也无无线网卡：真 WiFi 在 Windows 主机侧，interop 把
        # netsh.exe 递到 PATH 上（批卅Δ 2026-10-04 用户拍板：「连哪个网络都
        # 不知道啦。你还自己编一个」——mock 的 edesk-lab 编名到此为止，
        # 报回的是主机射频的真状态；读同一张网卡，不是演出来的 link）。
        # 写操作依旧缺席（无 NetworkManager）， routes 如实 501。
        from .backends.net_win import WinNetBackend

        log.info("wifi backend: netsh.exe via WSL interop (host radio, read-only)")
        return WinNetBackend(command=("netsh.exe",)), None, None, "", ""

    if os.name == "nt" and shutil.which("netsh"):
        # Dev box honesty (2026-09-26): real *read-only* Wi-Fi via netsh wlan
        # so the island/network app shows this machine's actual SSID instead
        # of mock numbers. Writes stay absent -> the routes' plain 501.
        from .backends.net_win import WinNetBackend

        log.info("wifi backend: netsh wlan (real read-only, dev box; writes 501)")
        return WinNetBackend(), None, None, "", ""
    log.warning("nmcli not found: radio shows mock state, hotspot disabled")
    return MockNetBackend(), None, None, "", ""


def build(config: EdeskConfig):
    """Assemble every long-lived object; the caller owns their shutdown."""
    paths = _ensure_paths(config)
    logging.basicConfig(
        level=os.environ.get("EDESK_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    audit = AuditLog(FileAuditSink(paths["log"] / "audit.log")).start()
    try:
        auth = build_auth_backend(mode=os.environ.get("EDESK_AUTH_MODE", "auto"))
        log.info("auth backend: %s", auth.name)
    except Exception as exc:  # noqa: BLE001 -- t1 semantics: no auth, no boot
        audit.stop()
        raise SystemExit(f"cannot start authentication ({exc}); refusing to boot "
                         "a panel nobody can log into") from exc

    guard = LoginGuard(paths["lib"] / "login-failures.sqlite")
    sessions = SessionManager.open(
        run_dir=paths["run"],
        db_path=paths["lib"] / "sessions.sqlite",
    )
    if sessions.degraded:
        log.warning("session storage degraded: %s", sessions.degraded)
        audit.record("panel.session_storage_degraded", "error",
                     detail={"reason": sessions.degraded})

    metrics = _build_metrics_backend()
    net, wifi_ctrl, boot_guard, ap_ssid, ap_password = _build_wifi_stack(config, paths)
    if os.name == "nt":
        # 2026-09-26「无法挂在服务」：Win 开发机走 CIM 真列举服务，
        # power 仍诚实 501；journal/ufw/netplan 等继承父类照常 501。
        from .backends.ops_win import WinOpsBackend
        ops = WinOpsBackend()
        log.info("ops backend: Windows services via CIM (dev box; power stays 501)")
    else:
        ops = OpsLinuxBackend()
    
    # Terminal backend (posix -> PTY when a shell exists, else line-exec:
    # 批十八 用户批注「没有执行命令就不是终端」——mock 纯回显退居测试专用)
    # nt -> ConPTY 优先（用户 2026-11-14「响应的流太慢了，很卡」：exec 后端一行一进程，
    #      根本没有流；ConPTY 才是真 tty）。老 Windows 或找不到 shell 才退回 exec。
    from .backends.terminal_exec import ExecTerminalBackend

    terminal_backend = None
    if os.name == "posix":
        shell = probe_shell(config.terminal.shell)
        if shell:
            try:
                terminal_backend = PtyTerminalBackend(config.terminal)
            except Exception as exc:  # noqa: BLE001 -- terminal is optional
                log.warning("pty terminal unavailable (%s); using exec backend", exc)
        else:
            log.warning("no shell found; terminal uses the exec backend")
    elif os.name == "nt" and ConPtyTerminalBackend is not None:
        shell = probe_shell_win(config.terminal.shell)
        if shell:
            try:
                candidate = ConPtyTerminalBackend(config.terminal)
                if candidate.capabilities():
                    terminal_backend = candidate
                    log.info("terminal backend: conpty (real tty on Windows, shell=%s)", shell)
                else:
                    log.warning("CreatePseudoConsole missing (needs Windows 10 1809+); "
                                "using exec backend")
            except Exception as exc:  # noqa: BLE001 -- terminal is optional
                log.warning("conpty terminal unavailable (%s); using exec backend", exc)
        else:
            log.warning("no shell found; terminal uses the exec backend")
    if terminal_backend is None:
        terminal_backend = ExecTerminalBackend(config.terminal)
        log.info("terminal backend: exec (line-by-line host shell)")
    
    return {"audit": audit, "auth": auth, "guard": guard, "sessions": sessions,
            "metrics": metrics, "net": net, "wifi": wifi_ctrl,
            "boot_guard": boot_guard, "ap_ssid": ap_ssid,
            "ap_password": ap_password, "ops": ops, "paths": paths,
            "terminal": terminal_backend}


def _ensure_paths(config: EdeskConfig) -> dict[str, Path]:
    paths = _paths(config)
    paths["run"] = _ensure_writable(paths["run"])
    paths["lib"] = _ensure_writable(paths["lib"])
    paths["log"] = _ensure_writable(paths["log"])
    return paths


def _sat_cli(argv: list[str]) -> int:
    """``python -m edesk sat`` —— 桌面唤起绑定的后台配置口。

    用户口径（2026-11-21）：绑定是**在终端里敲的一条命令**，不是面板里的输入框；
    配一次落进状态目录，下次启动（以及刷新后的桌面）直接生效。
    """
    import argparse

    from .backends import sat

    parser = argparse.ArgumentParser(
        prog="edesk sat",
        description="配置桌面的「快捷键 → 程序」唤起绑定（写本机状态目录，面板只读）",
    )
    parser.add_argument("keys", nargs="?", help="快捷键，例 Ctrl+Alt+S")
    parser.add_argument("command", nargs="*", help="按这把键要在终端里跑的那一行，例 htop")
    parser.add_argument("--label", default="", help="展示名（留空＝用命令本身）")
    parser.add_argument("--list", action="store_true", help="列出当前绑定")
    parser.add_argument("--rm", action="store_true", help="删掉这把键的绑定")
    parser.add_argument("--clear", action="store_true", help="清空全部绑定")
    parser.add_argument("--file", default=None, help="绑定表文件（默认主机级那一份）")
    args = parser.parse_args(argv)
    override = Path(args.file).expanduser() if args.file else None
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Windows 控制台默认 GBK，中文提示会糊
        except (AttributeError, ValueError):
            pass

    if args.list or not args.keys:
        rows = sat.load(override)
        if not rows:
            print("（还没有绑定）例：python -m edesk sat Ctrl+Alt+S htop")
        for b in rows:
            print(f"{b.keys:<24} {b.command}")
        print(f"落点：{sat.path(override)}")
        return 0

    try:
        if args.clear:
            sat.save([], override)
            print("已清空全部绑定")
            return 0
        if not args.command:
            print("缺命令：sat <快捷键> <命令>", file=sys.stderr)
            return 2
        line = " ".join(args.command)
        if args.rm:
            if sat.remove_binding(args.keys, override):
                print(f"已删除 {sat.normalize_keys(args.keys)}")
                return 0
            print(f"没有这把键的绑定：{args.keys}", file=sys.stderr)
            return 1
        binding = sat.set_binding(args.keys, line, args.label, override)
    except sat.SatError as exc:
        print(f"绑定没写进去：{exc}", file=sys.stderr)
        return 2

    print(f"已绑定 {binding.keys} → {binding.command}")
    print(f"落点：{sat.path(override)}")
    print("桌面里按这把键即开；正在跑的面板刷新一次页面就认新表。")
    return 0


def _theme_cli(argv: list[str]) -> int:
    """``python -m edesk theme`` —— 「桌面用哪一套主题」的后台配置口。

    2026-12-05 用户两句话合起来是这条命令的来由：「终端设置删掉，不太符合这个主题」
    ＋「使用的是 Tokyo Night」。面板里那一族设置面（齿轮 ⚙、浮层、主题卡阵）整块退役
    之后，改配色只剩这一条命令——与 `sat` 同款口径：本机任意目录跑一次即落进状态目录，
    桌面刷新一次就认，窗口里不再摆输入框。
    缺省指针不再照抄上游：``ely_settings.APP_DEFAULT_THEME``（tokyo-night）是**本产品**的
    首开配色，``ely_themes.DEFAULT_ID`` 仍是上游 Ely 那一份的镜像（catppuccin-mocha），
    两者在 /ely/settings 的 default 与 theme 两个字段里各说各的。

    2026-12-12 用户再收一刀：「整个桌面共用一套主题…字体和配色收成一个单一来源、一处声明就能
    直接使用，不要再出现 ely-settings.json 里单独写 font_family」⇒ 这条命令**只写指针**
    （``theme`` / ``dark_theme``），字体那四格不再往设置文件里抄（写盘时 ``drop`` 摘掉）；
    字体的真值住在 ``web/desk/assets/themes/<id>/theme.json``，渲染层由
    ``scripts/gen_theme_package.py`` 生成的 ``theme-package.css`` 从同一份 JSON 吃。
    所以：``theme <id>`` 一切，色（壳＋终端＋各 app＋窗题）与字体**同时**跟着走，
    不需要第二道手工配置；切到一款没绑字体的配色，字体也不会丢。
    """
    import argparse

    from .backends import ely_settings, ely_themes, theme_packages

    parser = argparse.ArgumentParser(
        prog="edesk theme",
        description="配置桌面与终端的主题（写本机状态目录，面板只读）",
    )
    parser.add_argument("theme", nargs="?", help="主题 id，例 tokyo-night")
    parser.add_argument("--dark", default=None, help="系统外观是深色时改用哪一款（留空＝跟随 theme）")
    parser.add_argument("--list", action="store_true", help="列出可用主题")
    parser.add_argument("--file", default=None, help="设置文件（默认主机级那一份）")
    args = parser.parse_args(argv)
    override = Path(args.file).expanduser() if args.file else None
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Windows 控制台默认 GBK，中文提示会糊
        except (AttributeError, ValueError):
            pass
    where = override or ely_settings.path()

    try:
        settings = ely_settings.load(override)
        if args.theme or args.dark is not None:
            if args.theme:
                settings.theme = args.theme
            if args.dark is not None:
                settings.dark_theme = args.dark or None
            ely_settings.save(settings, override, drop=theme_packages.FONT_FIELDS)
        else:
            print(f"当前：theme={settings.theme}  dark_theme={settings.dark_theme or '（跟随 theme）'}")
        if not (args.theme or args.dark is not None) or args.list:
            for t in ely_themes.all_themes():
                mark = '◆' if theme_packages.find(t.id) else ' '
                print(f"{mark} {t.id:<22} {t.name}{'  ←' if t.id == settings.theme else ''}")
    except (ely_settings.SettingsError, ely_themes.ThemeError, theme_packages.PackageError) as exc:
        print(f"主题没写进去：{exc}", file=sys.stderr)
        return 2

    # 字体永远从"那一套主题"来（theme_packages.default），与指针是否带包无关——
    # 这一句就是"换个主题字体就丢"不再可能出现的结构性原因。
    anchor = theme_packages.default()
    if anchor is not None:
        f = anchor.font
        try:
            shown = anchor.source.relative_to(Path(__file__).resolve().parents[2])
        except ValueError:
            shown = anchor.source
        print(f"字体（唯一来源 {shown.as_posix()}）："
              f"{f['family']} + 中文回退 {f['cjk_family']} · {f['size']}px · 行高 {f['line_height']}"
              f" · 连字{'开' if f['ligatures'] else '关'} · 网格脸 {f['grid_face']}")
        print("　（改字体只改上面那份 JSON，然后 python scripts/gen_theme_package.py 重生成 CSS）")
    else:
        print("注意：仓库里没有主题包，桌面退回 tokens.css 的系统字体保底。")
    bound = theme_packages.find(settings.theme)
    if settings.theme and bound is None:
        print(f"配色 {settings.theme}：上游 vendored 调色板（无壁纸）；字体仍走上面那一份。")
    elif bound is not None:
        print(f"配色＋壁纸：{bound.title}（{bound.wallpaper['file']}）")
    print(f"落点：{where}")
    print("正在跑的面板刷新一次页面就换新主题（窗口里不再有设置框，这条是唯一入口）。")
    return 0


def _tls_cli(argv: list[str]) -> int:
    """``python -m edesk tls`` —— 局域网 HTTPS 的那一条根证书怎么签、装到哪。

    2026-12-05 用户口径「不要登录，在局域网内签个证」，形态选**本地 CA + 掌机装根
    证书**：签一条十年根（设备上只装这一次），由它签一张带本机局域网 IP 的短命叶证书。
    以后 DHCP 换了 IP 或叶证书临近到期，重跑这一条只换叶证书，根不动，于是设备上那次
    信任一直有效——这就是它相对纯自签证书的全部意义。与 ``sat``／``theme`` 同款口径：
    本机任意目录跑一次即生效，不在桌面里摆任何输入框。
    """
    import argparse

    from .backends import tls_cert
    from .config import default_config

    parser = argparse.ArgumentParser(
        prog="edesk tls",
        description="签发/复用局域网本地 CA 与叶证书，并打印设备侧安装指引",
    )
    parser.add_argument("--ip", default="", help="把指定的局域网 IP 也写进 SAN")
    parser.add_argument("--force", action="store_true", help="地址没变也重签叶证书")
    parser.add_argument("--status", action="store_true", help="只看现状，不签任何东西")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Windows 控制台默认 GBK，中文提示会糊
        except (AttributeError, ValueError):
            pass

    cfg = default_config()
    port = cfg.server.https_port
    target = tls_cert.cert_dir()

    if args.status:
        st = tls_cert.status(target)
        print(f"证书目录：{st['dir']}")
        print(f"本地根 CA：{st['ca'] or '（还没签）'}")
        print(f"叶证书　：{st['leaf'] or '（还没签）'}")
        print(f"现有 SAN ：{'，'.join(st['sans']) if st['sans'] else '（读不出）'}")
        print(f"该有 SAN ：{'，'.join(st['wanted_sans'])}")
        return 0

    if args.force and (target / tls_cert.PEM_NAME).is_file():
        (target / tls_cert.PEM_NAME).unlink()
        (target / tls_cert.KEY_NAME).unlink()

    pair = tls_cert.ensure_cert(target, ip=args.ip)
    if pair is None:
        print("证书没签出来，原因见上面几行日志；HTTPS 监听不会开。", file=sys.stderr)
        return 2
    cert, key = pair
    ca, _ca_key = tls_cert.ca_paths(target)
    sans = tls_cert._leaf_sans(cert) or tls_cert.subject_alt_names(args.ip)

    print(f"本地根 CA：{ca}")
    print(f"叶证书　：{cert}（私钥 {key}）")
    print(f"叶证书 SAN：{'，'.join(sans)}")
    print(f"叶证书寿命：{tls_cert.LEAF_VALID_DAYS} 天，剩余不足 30 天时启动会自动重签")

    ips = [s[3:] for s in sans if s.startswith("IP:") and s != "IP:127.0.0.1"]
    print("\n局域网地址（在同一张网上用掌机浏览器打开）：")
    for ip in ips or ["<本机局域网 IP>"]:
        print(f"    https://{ip}:{port}")

    print(f"\n设备上要做的只有一件事：把这一条根证书装进「受信任的根证书颁发机构」。")
    print(f"    {ca}")
    print("    Android／多数掌机：设置 → 安全 → 更多安全设置 → 加密与凭据 → 安装证书 → CA 证书；")
    print("    Windows：双击 → 安装证书 → 本地计算机 → 将所有的证书都放入下列存储 → 受信任的根证书颁发机构；")
    print("    iOS／macOS：隔空投送或存进「文件」→ 点它安装 → 描述文件里设为完全信任。")
    print("    （掌机具体是哪套系统未取证，上面三条按常见形态并列，走对得上的那一条。）")

    if cfg.server.tls_listen_address == "0.0.0.0":
        print(f"\n端口：HTTPS 绑 {cfg.server.tls_listen_address}:{port}。"
              "若面板跑在 WSL2 里，Windows 默认只转发 localhost——"
              "掌机连不上时需要在 Windows「管理员 PowerShell」里补一条转发（本机是否已转发＝待核）：")
        print("    netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 "
              f"listenport={port} connectaddress=<WSL 的 IP> connectport={port}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "sat":
        return _sat_cli(argv[1:])
    if argv and argv[0] == "theme":
        return _theme_cli(argv[1:])
    if argv and argv[0] == "tls":
        return _tls_cli(argv[1:])

    parser = argparse.ArgumentParser(prog="edesk")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="跑面板服务（默认）")
    serve.add_argument("--config", default=None, help="path to edesk.toml")
    parser.add_argument("--config", default=None, help="path to edesk.toml")
    args = parser.parse_args(argv)
    config_path = getattr(args, "config", None)

    from .api import create_app, run_server
    from .config import ConfigError

    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    for warning in config.warnings:
        log.warning("%s", warning)

    parts = build(config)
    heartbeat_file = str(parts["paths"]["run"] / "heartbeat")
    try:
        Path(heartbeat_file).touch()
    except OSError:
        heartbeat_file = ""

    app = create_app(
        config,
        audit=parts["audit"], sessions=parts["sessions"], auth=parts["auth"],
        guard=parts["guard"], metrics=parts["metrics"], net=parts["net"],
        ops=parts["ops"], wifi=parts["wifi"], boot_guard=parts["boot_guard"],
        terminal_backend=parts.get("terminal"),
        heartbeat_file=heartbeat_file,
        audit_path=str(parts["paths"]["log"] / "audit.log"),
        ap_ssid=parts["ap_ssid"], ap_password=parts["ap_password"],
    )
    return run_server(app, config)


if __name__ == "__main__":
    raise SystemExit(main())
