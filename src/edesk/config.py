"""Configuration loading, standard library :mod:`tomllib` only.

Rules:

* every field has a sane default, so **a missing file is not an error** --
  edesk must still boot on a fresh board with no configuration at all;
* every path that is machine-specific (sysfs nodes in particular) is
  *overridable*, and the default is the empty string, meaning "probe at run
  time". Nothing about a given board is compiled into the code;
* unknown keys never crash the service: they are reported through
  :attr:`EdeskConfig.warnings` so an operator sees the typo in the log
  instead of a stack trace;
* wrong *types* and out-of-range values do raise :exc:`ConfigError`, because
  silently ignoring ``http_port = "8080"`` would produce a panel nobody can
  reach.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

__all__ = [
    "AudioConfig",
    "CONFIG_FILENAME",
    "ConfigError",
    "ENV_CONFIG_PATH",
    "EdeskConfig",
    "RendererConfig",
    "SEARCH_PATHS",
    "ServerConfig",
    "SysfsPaths",
    "TerminalConfig",
    "FsIndexConfig",
    "TlsConfig",
    "WifiConfig",
    "default_config",
    "load_config",
    "parse_config",
    "resolve_config_path",
]

#: File name used when searching the well-known locations.
CONFIG_FILENAME = "edesk.toml"

#: Environment variable that always wins over the search path.
ENV_CONFIG_PATH = "EDESK_CONFIG"

#: Well-known locations, first match wins. ``~`` entries are expanded.
SEARCH_PATHS: tuple[str, ...] = (
    "/etc/edesk/edesk.toml",
    "~/.config/edesk/edesk.toml",
    "./edesk.toml",
)

_MAX_PORT = 65535


class ConfigError(Exception):
    """Raised when a TOML file exists but cannot be honoured."""


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ServerConfig:
    """L1 listeners and sampling cadence."""

    #: Plain HTTP port, used by the local L3 renderer.
    http_port: int = 8080
    #: HTTPS port, used by remote L4 browsers.
    https_port: int = 8443
    #: Bind address of the plain HTTP listener. Loopback by default: a local
    #: WebView is the only intended client, and the remote path must be TLS.
    listen_address: str = "127.0.0.1"
    #: Bind address of the HTTPS listener. Any-interface by default, otherwise
    #: a phone on the LAN could never reach it.
    tls_listen_address: str = "0.0.0.0"
    #: How often metrics are sampled and pushed, seconds.
    metrics_interval_seconds: float = 1.0
    #: WebSocket heartbeat interval, seconds. 10 s by user decision (was 25 s):
    #: short enough to survive mobile-network jitter and to keep the failure
    #: detection inside the 30 / 40 s judgement window without forcing the
    #: connection to stay alive on its own pulse alone.
    ws_heartbeat_seconds: float = 10.0
    #: Time after the last beat at which the stream enters MISSED.
    #: Must be > 2 x :attr:`ws_heartbeat_seconds` and < :attr:`heartbeat_lost_seconds`.
    #: 30 s by user decision.
    heartbeat_missed_seconds: float = 30.0
    #: grace：冻结确认窗口。自上一 beat 起连续静默超过它，即确认进入冻结态
    #: FROZEN（socket 仍开，会话继续被 HOLD，不是死亡）——本字段不再承担旧的
    #: 「判死 / LOST」语义：在 :mod:`edesk.liveness` 的四态裁决里，通往 LOST
    #: 的唯一入口是 socket 关闭。字段名保留历史 ``lost`` 拼写，语义已归位为
    #: :class:`~edesk.liveness.LivenessThresholds` 的 ``grace``（ws.py 以
    #: ``grace=heartbeat_lost_seconds`` 装配，四态刻度 beat=10 / missed=30 /
    #: grace=40 / recycle=45）。Must be > :attr:`heartbeat_missed_seconds`.
    #: 40 s by user decision. 背景不变：模糊虚化的 WebKitGTK kiosk 会冻结其
    #: web process、无法 beat，但内核仍保持 WebSocket 打开——静默而在线的客户端
    #: 是一扇被切换走的窗，不是一具尸体。45 s 会话回收上限位于上一层
    #: :mod:`edesk.session`，如今由打开的 socket 本身压住（见
    #: :attr:`session_renew_seconds`），而非由 beat 维持。
    heartbeat_lost_seconds: float = 40.0
    #: How often the WebSocket sweeper renews the bound session while the socket
    #: stays open, seconds. Connection-as-liveness: the open socket -- not a page
    #: heartbeat -- is the proof of presence, so the server refreshes the session's
    #: 45 s recycle clock itself for as long as the client is connected, and stops
    #: the moment the socket closes (a real disconnect), which then lets the
    #: recycle run. Must stay well under ``session.DEFAULT_HEARTBEAT_TIMEOUT`` (45)
    #: so a connected session keeps headroom; 20 s gives 2x+.
    #: 20 s by user decision.
    session_renew_seconds: float = 20.0
    #: Maximum concurrent WebSocket connections. 16 by user decision: the 8443
    #: LAN listener is not a public service, and a cap stops a stuck client
    #: from holding an unbounded number of zombie sockets.
    ws_max_connections: int = 16
    #: Directory holding the L2 front end. Empty means "the bundled web/ dir".
    static_root: str = ""


@dataclass(slots=True)
class TlsConfig:
    """Self-signed TLS for the L4 remote listener."""

    #: 批㊺② 打开：这台机器的用法就是让手机/别的电脑在局域网里连进来，8443 不开
    #: 等于少一整条路。自签证书由 ``backends.tls_cert.ensure_cert()`` 首启现签，
    #: 不再要求人手跑脚本；签不出来时监听照旧降级为「只有 HTTP」并写清原因，
    #: 不会拖垮热点恢复那条路。只想本机访问的人显式写 ``enabled = false`` 即可。
    enabled: bool = True
    #: 留空＝去默认证书目录（``EDESK_STATE_DIR/tls``，否则 ``/var/lib/edesk/tls``，
    #: 再否则用户 state 目录）。显式写死路径＝用你给的那一对，不自动换地方。
    cert_file: str = ""
    key_file: str = ""


@dataclass(slots=True)
class RendererConfig:
    """L3 local screen. Optional as a whole layer (servers switch it off)."""

    enabled: bool = True
    #: Which renderer backend to use. ``auto`` means "pick whatever this
    #: machine actually has" and is the default: no backend name is
    #: hardcoded, and a machine missing the typelibs degrades to the mock
    #: path instead of failing. Vocabulary, canonicalised by
    #: backends.renderer_webkitgtk.canonicalise_renderer_backend:
    #: ``auto``, ``webview-webkitgtk`` (WebKitGTK 6.0 -- the L3 local
    #: screen), ``native-lvgl`` (not implemented in v1) and ``none``.
    #: The WPE-era spelling ``webview-cog`` is still accepted as an alias
    #: and resolves to ``webview-webkitgtk``: Ubuntu 26.04 (resolute)
    #: removed the whole WPE chain and v1 implements no cog backend, so
    #: the old name is a placeholder abstraction, not a second code path.
    backend: str = "auto"
    #: URL to load. Empty means "derive from server.listen_address/http_port".
    url: str = ""
    #: Extra environment for the renderer process (display variables, sandbox
    #: switches, proxy). Keeps backend-specific knobs out of the code.
    extra_env: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class TerminalConfig:
    """Web terminal settings."""

    #: Maximum number of bytes/lines kept per session; bounds memory on
    #: small boards.
    scrollback_limit: int = 2000
    default_cols: int = 80
    default_rows: int = 24
    #: Concurrent sessions allowed. Desktop terminal is 3 tabs x 2 panes = 6
    #: (批㊷ split); the editor's embedded panel shares this pool, so the 7th
    #: open is refused with an honest term.error instead of quietly queueing.
    max_sessions: int = 6
    #: Shell to spawn. Empty means "probe at run time" (SHELL, then a
    #: well-known fallback) -- no hardcoded interpreter path.
    shell: str = ""
    #: Directory every app shell wakes up in. Empty means the user's home
    #: (see shell_start_dir). 2026-12-12 user ruling: **leave it empty** -- "every
    #: new terminal must open in the user's home" (C:\\Users\\<user> on Windows, the
    #: invoking user's home on Linux). Pinning it was the 2026-12-06 workaround for
    #: lazygit/glow wanting a git repo; that convenience is no longer worth waking
    #: every shell up inside the project tree, so it stays an opt-in per machine.
    start_dir: str = ""


@dataclass(slots=True)
class AudioConfig:
    """rig/mpv PCM FIFO → WebSocket 实时音频（手机浏览器收听）。

    后端启动时确认/创建 :attr:`fifo_path`，用专用线程持续排空 FIFO：
    没有浏览器客户端时数据直接丢弃，保证 mpv 的 ``ao=pcm`` 写端永不
    因为没人听而阻塞。采样格式固定为 ``s16le``（与 X2 侧 mpv.conf 对齐）；
    其余参数写入 ``audio.hello`` 帧，前端按它创建 AudioBuffer。
    """

    #: 总开关。关闭后 ``/ws/audio`` 仍可握手，但 hello 会如实报 available=false。
    enabled: bool = True
    #: mpv ``--ao-pcm-file`` 指向的命名管道；默认落在 systemd RuntimeDirectory。
    fifo_path: str = "/run/edesk/audio.fifo"
    #: 采样率（Hz）。必须与 mpv ``--audio-samplerate`` 一致。
    sample_rate: int = 48000
    #: 声道数。必须与 mpv ``--audio-channels`` 一致；默认立体声。
    channels: int = 2
    #: 每次从 FIFO 读取的字节数；建议是帧大小（s16le*channels）的整数倍。
    chunk_bytes: int = 8192
    #: 每个 WebSocket 客户端的待发块上限；慢客户端满队列时丢最旧块，保实时。
    queue_chunks: int = 16
    #: 并发音频客户端上限（独立于主 /ws 上限）。
    max_clients: int = 8


@dataclass(slots=True)
class SysfsPaths:
    """Override table for sysfs locations.

    Every value defaults to the empty string, which means **probe at run
    time**. Real defaults are deliberately not baked in, because the exact
    layout (thermal zones, backlight devices, power supplies, LED class nodes)
    is what the hardware research still has to confirm. Operators pin the paths
    here once probing turns out to be ambiguous.
    """

    thermal: str = ""
    backlight: str = ""
    power_supply: str = ""
    leds: str = ""
    hwmon: str = ""
    #: Escape hatch for anything not modelled above, e.g.
    #: ``{ fan = "/sys/devices/.../hwmon/hwmon2" }``.
    extra: dict[str, str] = field(default_factory=dict)

    def as_mapping(self) -> dict[str, str]:
        """Flat ``{name: path}`` view, including :attr:`extra`, non-empty only."""
        flat: dict[str, str] = {}
        for item in fields(self):
            if item.name == "extra":
                continue
            value = getattr(self, item.name)
            if value:
                flat[item.name] = value
        for name, value in self.extra.items():
            if value:
                flat[name] = value
        return flat


@dataclass(slots=True)
class WifiConfig:
    """WiFi management and the 120 s boot hotspot fallback.

    Design: docs/specs/2026-09-18-edesk-boot-wifi-backend.md section 3.
    """

    #: Master switch: ``false`` disables the boot guard and hotspot fallback.
    enabled: bool = True
    #: Seconds to wait for a saved network at boot before opening the AP.
    boot_deadline_seconds: float = 120.0
    #: Poll cadence of the boot guard, seconds.
    poll_seconds: float = 5.0
    #: Empty means ``edesk-setup-<host short name>``.
    ap_ssid: str = ""
    #: Empty means "generate randomly at first boot and persist".
    ap_password: str = ""
    #: NM hotspot band: ``bg`` (2.4 GHz) or ``na`` (5 GHz).
    ap_band: str = "bg"
    #: Close the AP once the station side has roamed onto a real network.
    ap_auto_off: bool = True
    #: Debug knob: never auto-close the AP even after connectivity.
    ap_keep_alive: bool = False


@dataclass(slots=True)
class FsIndexConfig:
    """常驻文件名索引（仿 Everything，批廿三）。

    只新增，不改动任何既有默认值。**生产开关在 roots**：``roots`` 为空＝索引
    不启动，``/fs/search`` 老实走遍历并回 ``index:"off"``；要全盘索引请显式写
    ``roots = ["/"]``（WSL 生产机）——没在部署侧确认过代价之前，不替操作者默认
    打开一次全盘扫描。
    """

    #: 总开关。关掉只是回到今天的遍历搜索，不影响任何其它功能。
    enabled: bool = True
    #: 要常驻索引的绝对路径（``~`` 由文件面展开）。空 = 不索引。
    roots: list[str] = field(default_factory=list)
    #: 库文件落点；空 = 状态目录里自动起名（见 fs_index.resolve_state_dir）。
    db_file: str = ""
    #: 条目硬上限：到顶就停并标 partial，绝不为了「更全」把内存吃穿。
    max_entries: int = 60000
    #: 目录深度上限（与遍历路径的旧值一致）。
    max_depth: int = 8
    #: inotify watch 额度（生产内核 max_user_watches 常为 8192）。
    max_watches: int = 8000
    #: Windows/降级路径的轮询重扫间隔，秒。
    poll_interval_seconds: float = 300.0
    #: Linux 侧的对账重扫间隔（inotify 掉事件/额度用尽时兜底），0=关。
    rescan_interval_seconds: float = 900.0
    #: 单轮扫描的墙钟时限，秒；到点返回部分索引并如实标 partial。
    scan_deadline_seconds: float = 60.0
    #: 单次查询的服务端时限，毫秒；超时回退到遍历，绝不挂死请求。
    query_deadline_ms: float = 1500.0
    #: 不进索引的目录名（.git / node_modules 之类）。
    prune_dirs: list[str] = field(default_factory=lambda: [
        ".git", ".hg", ".svn", "node_modules", "__pycache__", ".mypy_cache",
        ".pytest_cache", ".cache", ".venv", "venv", ".tox",
    ])


@dataclass(slots=True)
class EdeskConfig:
    """Whole configuration tree plus provenance for logging."""

    server: ServerConfig = field(default_factory=ServerConfig)
    tls: TlsConfig = field(default_factory=TlsConfig)
    renderer: RendererConfig = field(default_factory=RendererConfig)
    terminal: TerminalConfig = field(default_factory=TerminalConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    sysfs: SysfsPaths = field(default_factory=SysfsPaths)
    wifi: WifiConfig = field(default_factory=WifiConfig)
    fsindex: FsIndexConfig = field(default_factory=FsIndexConfig)
    #: Path the values were read from, ``None`` when pure defaults are in use.
    source_path: str | None = None
    #: ``True`` only when a TOML document was really parsed.
    loaded: bool = False
    #: Non-fatal findings (unknown keys and friends).
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly view, used by the diagnostics endpoint."""
        return asdict(self)


def default_config() -> EdeskConfig:
    """A fully populated configuration that needs no file at all."""
    return EdeskConfig()

# ---------------------------------------------------------------------------
# Scalar coercion: TOML has real types, so a wrong type is an operator mistake
# ---------------------------------------------------------------------------


def _as_int(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"expected an integer, got {type(raw).__name__}")
    return raw


def _as_float(raw: Any) -> float:
    if isinstance(raw, bool):
        raise ValueError("expected a number, got bool")
    if isinstance(raw, int):
        return float(raw)
    if not isinstance(raw, float):
        raise ValueError(f"expected a number, got {type(raw).__name__}")
    return raw


def _as_bool(raw: Any) -> bool:
    if not isinstance(raw, bool):
        raise ValueError(f"expected a boolean, got {type(raw).__name__}")
    return raw


def _as_str(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"expected a string, got {type(raw).__name__}")
    return raw


def _as_str_dict(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"expected a table, got {type(raw).__name__}")
    result: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("expected a table mapping string to string")
        result[key] = value
    return result


def _as_str_list(raw: Any) -> list[str]:
    """字符串数组（索引 roots / prune_dirs 用）：只接受字符串元素。"""
    if not isinstance(raw, list):
        raise ValueError("expected an array of strings")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("expected an array of strings")
        out.append(item)
    return out


def _keys(cls: type) -> frozenset[str]:
    return frozenset(f.name for f in fields(cls))


def _section(
    data: Mapping[str, Any], name: str, known: frozenset[str], warnings: list[str]
) -> dict[str, Any]:
    raw = data.get(name, {})
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"[{name}] must be a table")
    for key in raw:
        if key not in known:
            warnings.append(f"[{name}] unknown key {key!r} ignored")
    return raw


def _read(
    section: Mapping[str, Any],
    key: str,
    cast: Any,
    default: Any,
    *,
    where: str,
    lo: float | None = None,
    hi: float | None = None,
) -> Any:
    if key not in section:
        return default
    try:
        value = cast(section[key])
    except ValueError as exc:
        raise ConfigError(f"{where}.{key}: {exc}") from exc
    if lo is not None and value < lo:
        raise ConfigError(f"{where}.{key}: must be >= {lo}, got {value!r}")
    if hi is not None and value > hi:
        raise ConfigError(f"{where}.{key}: must be <= {hi}, got {value!r}")
    return value


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_config(data: Mapping[str, Any], *, source: str = "<data>") -> EdeskConfig:
    """Build a :class:`EdeskConfig` from an already decoded TOML document.

    Pure function, no I/O: this is what the unit tests drive directly.
    """
    if not isinstance(data, Mapping):
        raise ConfigError(f"{source}: expected a table at the document root")

    warnings: list[str] = []
    known_sections = {"server", "tls", "renderer", "terminal", "audio", "sysfs",
                      "wifi", "fsindex"}
    for key in data:
        if key not in known_sections:
            warnings.append(f"unknown section [{key}] ignored")

    srv_raw = _section(data, "server", _keys(ServerConfig), warnings)
    srv_def = ServerConfig()
    server = ServerConfig(
        http_port=_read(srv_raw, "http_port", _as_int, srv_def.http_port,
                        where="[server]", lo=1, hi=_MAX_PORT),
        https_port=_read(srv_raw, "https_port", _as_int, srv_def.https_port,
                         where="[server]", lo=1, hi=_MAX_PORT),
        listen_address=_read(srv_raw, "listen_address", _as_str, srv_def.listen_address,
                             where="[server]"),
        tls_listen_address=_read(srv_raw, "tls_listen_address", _as_str,
                                 srv_def.tls_listen_address, where="[server]"),
        metrics_interval_seconds=_read(srv_raw, "metrics_interval_seconds", _as_float,
                                       srv_def.metrics_interval_seconds,
                                       where="[server]", lo=0.05),
        ws_heartbeat_seconds=_read(srv_raw, "ws_heartbeat_seconds", _as_float,
                                   srv_def.ws_heartbeat_seconds, where="[server]", lo=1.0),
        heartbeat_missed_seconds=_read(srv_raw, "heartbeat_missed_seconds", _as_float,
                                       srv_def.heartbeat_missed_seconds,
                                       where="[server]", lo=5.0, hi=300.0),
        heartbeat_lost_seconds=_read(srv_raw, "heartbeat_lost_seconds", _as_float,
                                     srv_def.heartbeat_lost_seconds,
                                     where="[server]", lo=5.0, hi=300.0),
        session_renew_seconds=_read(srv_raw, "session_renew_seconds", _as_float,
                                    srv_def.session_renew_seconds,
                                    where="[server]", lo=1.0, hi=60.0),
        ws_max_connections=_read(srv_raw, "ws_max_connections", _as_int,
                                 srv_def.ws_max_connections,
                                 where="[server]", lo=1, hi=1024),
        static_root=_read(srv_raw, "static_root", _as_str, srv_def.static_root,
                          where="[server]"),
    )

    tls_raw = _section(data, "tls", _keys(TlsConfig), warnings)
    tls_def = TlsConfig()
    tls = TlsConfig(
        enabled=_read(tls_raw, "enabled", _as_bool, tls_def.enabled, where="[tls]"),
        cert_file=_read(tls_raw, "cert_file", _as_str, tls_def.cert_file, where="[tls]"),
        key_file=_read(tls_raw, "key_file", _as_str, tls_def.key_file, where="[tls]"),
    )

    rnd_raw = _section(data, "renderer", _keys(RendererConfig), warnings)
    rnd_def = RendererConfig()
    renderer = RendererConfig(
        enabled=_read(rnd_raw, "enabled", _as_bool, rnd_def.enabled, where="[renderer]"),
        backend=_read(rnd_raw, "backend", _as_str, rnd_def.backend, where="[renderer]"),
        url=_read(rnd_raw, "url", _as_str, rnd_def.url, where="[renderer]"),
        extra_env=_read(rnd_raw, "extra_env", _as_str_dict, dict(rnd_def.extra_env),
                        where="[renderer]"),
    )

    term_raw = _section(data, "terminal", _keys(TerminalConfig), warnings)
    term_def = TerminalConfig()
    terminal = TerminalConfig(
        scrollback_limit=_read(term_raw, "scrollback_limit", _as_int,
                               term_def.scrollback_limit, where="[terminal]", lo=0),
        default_cols=_read(term_raw, "default_cols", _as_int, term_def.default_cols,
                           where="[terminal]", lo=2, hi=1000),
        default_rows=_read(term_raw, "default_rows", _as_int, term_def.default_rows,
                           where="[terminal]", lo=2, hi=1000),
        max_sessions=_read(term_raw, "max_sessions", _as_int, term_def.max_sessions,
                           where="[terminal]", lo=1, hi=256),
        shell=_read(term_raw, "shell", _as_str, term_def.shell, where="[terminal]"),
        start_dir=_read(term_raw, "start_dir", _as_str, term_def.start_dir,
                        where="[terminal]"),
    )

    audio_raw = _section(data, "audio", _keys(AudioConfig), warnings)
    audio_def = AudioConfig()
    audio = AudioConfig(
        enabled=_read(audio_raw, "enabled", _as_bool, audio_def.enabled,
                      where="[audio]"),
        fifo_path=_read(audio_raw, "fifo_path", _as_str, audio_def.fifo_path,
                        where="[audio]"),
        sample_rate=_read(audio_raw, "sample_rate", _as_int, audio_def.sample_rate,
                          where="[audio]", lo=8000, hi=192000),
        channels=_read(audio_raw, "channels", _as_int, audio_def.channels,
                       where="[audio]", lo=1, hi=8),
        chunk_bytes=_read(audio_raw, "chunk_bytes", _as_int, audio_def.chunk_bytes,
                          where="[audio]", lo=64, hi=1_048_576),
        queue_chunks=_read(audio_raw, "queue_chunks", _as_int, audio_def.queue_chunks,
                           where="[audio]", lo=1, hi=256),
        max_clients=_read(audio_raw, "max_clients", _as_int, audio_def.max_clients,
                          where="[audio]", lo=1, hi=64),
    )

    sys_raw = _section(data, "sysfs", _keys(SysfsPaths), warnings)
    sys_def = SysfsPaths()
    sysfs = SysfsPaths(
        thermal=_read(sys_raw, "thermal", _as_str, sys_def.thermal, where="[sysfs]"),
        backlight=_read(sys_raw, "backlight", _as_str, sys_def.backlight, where="[sysfs]"),
        power_supply=_read(sys_raw, "power_supply", _as_str, sys_def.power_supply,
                           where="[sysfs]"),
        leds=_read(sys_raw, "leds", _as_str, sys_def.leds, where="[sysfs]"),
        hwmon=_read(sys_raw, "hwmon", _as_str, sys_def.hwmon, where="[sysfs]"),
        extra=_read(sys_raw, "extra", _as_str_dict, dict(sys_def.extra), where="[sysfs]"),
    )

    wifi_raw = _section(data, "wifi", _keys(WifiConfig), warnings)
    wifi_def = WifiConfig()
    ap_band = _read(wifi_raw, "ap_band", _as_str, wifi_def.ap_band, where="[wifi]")
    if ap_band not in ("bg", "na"):
        raise ConfigError("[wifi].ap_band: must be 'bg' or 'na', got " + repr(ap_band))
    ap_password = _read(wifi_raw, "ap_password", _as_str, wifi_def.ap_password,
                        where="[wifi]")
    if ap_password and not 8 <= len(ap_password) <= 63:
        raise ConfigError("[wifi].ap_password: when set, must be 8-63 characters")
    wifi = WifiConfig(
        enabled=_read(wifi_raw, "enabled", _as_bool, wifi_def.enabled, where="[wifi]"),
        boot_deadline_seconds=_read(wifi_raw, "boot_deadline_seconds", _as_float,
                                    wifi_def.boot_deadline_seconds,
                                    where="[wifi]", lo=10.0, hi=600.0),
        poll_seconds=_read(wifi_raw, "poll_seconds", _as_float, wifi_def.poll_seconds,
                           where="[wifi]", lo=0.5, hi=60.0),
        ap_ssid=_read(wifi_raw, "ap_ssid", _as_str, wifi_def.ap_ssid, where="[wifi]"),
        ap_password=ap_password,
        ap_band=ap_band,
        ap_auto_off=_read(wifi_raw, "ap_auto_off", _as_bool, wifi_def.ap_auto_off,
                          where="[wifi]"),
        ap_keep_alive=_read(wifi_raw, "ap_keep_alive", _as_bool, wifi_def.ap_keep_alive,
                            where="[wifi]"),
    )

    idx_raw = _section(data, "fsindex", _keys(FsIndexConfig), warnings)
    idx_def = FsIndexConfig()
    fsindex = FsIndexConfig(
        enabled=_read(idx_raw, "enabled", _as_bool, idx_def.enabled, where="[fsindex]"),
        roots=_read(idx_raw, "roots", _as_str_list, list(idx_def.roots), where="[fsindex]"),
        db_file=_read(idx_raw, "db_file", _as_str, idx_def.db_file, where="[fsindex]"),
        max_entries=_read(idx_raw, "max_entries", _as_int, idx_def.max_entries,
                          where="[fsindex]", lo=100, hi=2_000_000),
        max_depth=_read(idx_raw, "max_depth", _as_int, idx_def.max_depth,
                        where="[fsindex]", lo=1, hi=64),
        max_watches=_read(idx_raw, "max_watches", _as_int, idx_def.max_watches,
                          where="[fsindex]", lo=0, hi=1_000_000),
        poll_interval_seconds=_read(idx_raw, "poll_interval_seconds", _as_float,
                                    idx_def.poll_interval_seconds, where="[fsindex]",
                                    lo=2.0, hi=86400.0),
        rescan_interval_seconds=_read(idx_raw, "rescan_interval_seconds", _as_float,
                                      idx_def.rescan_interval_seconds, where="[fsindex]",
                                      lo=0.0, hi=86400.0),
        scan_deadline_seconds=_read(idx_raw, "scan_deadline_seconds", _as_float,
                                    idx_def.scan_deadline_seconds, where="[fsindex]",
                                    lo=0.5, hi=3600.0),
        query_deadline_ms=_read(idx_raw, "query_deadline_ms", _as_float,
                                idx_def.query_deadline_ms, where="[fsindex]",
                                lo=1.0, hi=60000.0),
        prune_dirs=_read(idx_raw, "prune_dirs", _as_str_list,
                         list(idx_def.prune_dirs), where="[fsindex]"),
    )

    return EdeskConfig(
        server=server,
        tls=tls,
        renderer=renderer,
        terminal=terminal,
        audio=audio,
        sysfs=sysfs,
        wifi=wifi,
        fsindex=fsindex,
        warnings=tuple(warnings),
    )


def resolve_config_path(
    explicit: str | os.PathLike[str] | None = None, *, search: bool = True
) -> Path | None:
    """Decide which file to read: explicit path, then ``$EDESK_CONFIG``,
    then the well-known locations. ``None`` means "no file, use defaults"."""
    if explicit is not None:
        return Path(os.fspath(explicit)).expanduser()
    from_env = os.environ.get(ENV_CONFIG_PATH)
    if from_env:
        return Path(from_env).expanduser()
    if not search:
        return None
    for candidate in SEARCH_PATHS:
        path = Path(candidate).expanduser()
        if path.is_file():
            return path
    return None


def load_config(
    path: str | os.PathLike[str] | None = None, *, search: bool = True
) -> EdeskConfig:
    """Read the TOML configuration, falling back to defaults.

    A file that does not exist is **not** an error: defaults are returned with
    ``loaded == False`` and a note in ``warnings``, so a freshly flashed board
    boots without any configuration step.
    """
    resolved = resolve_config_path(path, search=search)
    if resolved is not None and resolved.is_dir():
        raise ConfigError(f"configuration path is a directory: {resolved}")
    if resolved is None or not resolved.is_file():
        config = default_config()
        config.source_path = str(resolved) if resolved is not None else None
        if resolved is not None:
            config.warnings = (f"{resolved} not found; using built-in defaults",)
        return config

    try:
        with resolved.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        raise ConfigError(f"cannot read {resolved}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {resolved}: {exc}") from exc

    config = parse_config(data, source=str(resolved))
    config.source_path = str(resolved)
    config.loaded = True
    return config