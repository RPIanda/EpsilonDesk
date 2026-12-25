"""Tests for :mod:`edesk.config`."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.config import (  # noqa: E402
    ENV_CONFIG_PATH,
    AudioConfig,
    ConfigError,
    EdeskConfig,
    RendererConfig,
    ServerConfig,
    SysfsPaths,
    TerminalConfig,
    TlsConfig,
    WifiConfig,
    default_config,
    load_config,
    parse_config,
    resolve_config_path,
)

FULL_TOML = """
[server]
http_port = 9001
https_port = 9443
listen_address = "127.0.0.1"
tls_listen_address = "192.168.1.10"
metrics_interval_seconds = 2.5
ws_heartbeat_seconds = 20.0
static_root = "/srv/edesk/web"

[tls]
enabled = true
cert_file = "/etc/edesk/certs/localhost.pem"
key_file = "/etc/edesk/certs/localhost-key.pem"

[renderer]
enabled = false
backend = "auto"
url = "http://127.0.0.1:9001/"

[renderer.extra_env]
DISPLAY = ":0"

[terminal]
scrollback_limit = 10
default_cols = 120
default_rows = 30
max_sessions = 2
shell = ""

[audio]
enabled = false
fifo_path = "/run/edesk/test-audio.fifo"
sample_rate = 44100
channels = 1
chunk_bytes = 4096
queue_chunks = 8
max_clients = 4

[sysfs]
thermal = "/sys/class/thermal"
backlight = "/sys/class/backlight"
power_supply = "/sys/class/power_supply"
leds = "/sys/class/leds"
hwmon = "/sys/class/hwmon"

[sysfs.extra]
fan = "/sys/devices/platform/fan"
"""


class TestDefaults(unittest.TestCase):
    """Defaults must be usable on a board that has no configuration file."""

    def test_server_defaults(self) -> None:
        server = default_config().server
        self.assertEqual(server.http_port, 8080)
        self.assertEqual(server.https_port, 8443)
        self.assertEqual(server.listen_address, "127.0.0.1")
        self.assertEqual(server.tls_listen_address, "0.0.0.0")
        self.assertEqual(server.metrics_interval_seconds, 1.0)
        self.assertEqual(server.ws_heartbeat_seconds, 10.0)
        self.assertEqual(server.heartbeat_missed_seconds, 30.0)
        self.assertEqual(server.heartbeat_lost_seconds, 40.0)
        self.assertEqual(server.ws_max_connections, 16)
        self.assertEqual(server.static_root, "")

    def test_tls_enabled_by_default(self) -> None:
        """批㊺②：默认开。手机连进来是这台机器的主要用法，8443 不开等于少一条路。"""
        tls = default_config().tls
        self.assertTrue(tls.enabled)
        self.assertEqual(tls.cert_file, "")
        self.assertEqual(tls.key_file, "")

    def test_renderer_enabled_with_auto_backend(self) -> None:
        renderer = default_config().renderer
        self.assertTrue(renderer.enabled)
        self.assertEqual(renderer.backend, "auto")
        self.assertEqual(renderer.url, "")
        self.assertEqual(renderer.extra_env, {})

    def test_terminal_defaults(self) -> None:
        terminal = default_config().terminal
        self.assertEqual(terminal.scrollback_limit, 2000)
        self.assertEqual(terminal.default_cols, 80)
        self.assertEqual(terminal.default_rows, 24)
        self.assertEqual(terminal.max_sessions, 6)
        self.assertEqual(terminal.shell, "", "shell must be probed, not hardcoded")

    def test_audio_defaults(self) -> None:
        audio = default_config().audio
        self.assertTrue(audio.enabled)
        self.assertEqual(audio.fifo_path, "/run/edesk/audio.fifo")
        self.assertEqual(audio.sample_rate, 48000)
        self.assertEqual(audio.channels, 2)
        self.assertEqual(audio.chunk_bytes, 8192)
        self.assertEqual(audio.queue_chunks, 16)
        self.assertEqual(audio.max_clients, 8)

    def test_sysfs_paths_default_to_runtime_probe(self) -> None:
        sysfs = default_config().sysfs
        for name in ("thermal", "backlight", "power_supply", "leds", "hwmon"):
            self.assertEqual(getattr(sysfs, name), "", f"{name} must default to empty")
        self.assertEqual(sysfs.extra, {})
        self.assertEqual(sysfs.as_mapping(), {})

    def test_provenance_flags(self) -> None:
        config = default_config()
        self.assertFalse(config.loaded)
        self.assertIsNone(config.source_path)
        self.assertEqual(config.warnings, ())

    def test_to_dict_is_json_serialisable(self) -> None:
        payload = json.dumps(default_config().to_dict())
        self.assertIn('"http_port": 8080', payload)

    def test_sections_are_dataclasses_with_slots(self) -> None:
        for cls in (EdeskConfig, ServerConfig, TlsConfig, RendererConfig,
                    TerminalConfig, AudioConfig, SysfsPaths):
            with self.subTest(cls=cls.__name__):
                self.assertTrue(hasattr(cls(), "__slots__"))


class TestLoadConfig(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self._saved_env = os.environ.get(ENV_CONFIG_PATH)
        os.environ.pop(ENV_CONFIG_PATH, None)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._saved_env is None:
            os.environ.pop(ENV_CONFIG_PATH, None)
        else:
            os.environ[ENV_CONFIG_PATH] = self._saved_env

    def write(self, text: str, name: str = "edesk.toml") -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_missing_file_falls_back_to_defaults(self) -> None:
        missing = self.root / "does-not-exist.toml"
        config = load_config(missing, search=False)
        self.assertFalse(config.loaded)
        self.assertEqual(config.server.http_port, 8080)
        self.assertEqual(config.source_path, str(missing))
        self.assertEqual(len(config.warnings), 1)

    def test_no_path_and_no_search_uses_defaults(self) -> None:
        config = load_config(search=False)
        self.assertFalse(config.loaded)
        self.assertIsNone(config.source_path)
        self.assertEqual(config.warnings, ())

    def test_full_document_overrides_everything(self) -> None:
        path = self.write(FULL_TOML)
        config = load_config(path, search=False)
        self.assertTrue(config.loaded)
        self.assertEqual(config.source_path, str(path))
        self.assertEqual(config.server.http_port, 9001)
        self.assertEqual(config.server.https_port, 9443)
        self.assertEqual(config.server.tls_listen_address, "192.168.1.10")
        self.assertEqual(config.server.metrics_interval_seconds, 2.5)
        self.assertTrue(config.tls.enabled)
        self.assertFalse(config.renderer.enabled)
        self.assertEqual(config.renderer.extra_env, {"DISPLAY": ":0"})
        self.assertEqual(config.terminal.scrollback_limit, 10)
        self.assertEqual(config.terminal.default_cols, 120)
        self.assertFalse(config.audio.enabled)
        self.assertEqual(config.audio.fifo_path, "/run/edesk/test-audio.fifo")
        self.assertEqual(config.audio.sample_rate, 44100)
        self.assertEqual(config.audio.channels, 1)
        self.assertEqual(config.audio.chunk_bytes, 4096)
        self.assertEqual(config.audio.queue_chunks, 8)
        self.assertEqual(config.audio.max_clients, 4)
        self.assertEqual(config.sysfs.thermal, "/sys/class/thermal")
        self.assertEqual(config.sysfs.as_mapping()["fan"],
                         "/sys/devices/platform/fan")
        self.assertEqual(config.warnings, ())

    def test_partial_document_keeps_other_defaults(self) -> None:
        path = self.write("[server]\nhttp_port = 1234\n")
        config = load_config(path, search=False)
        self.assertEqual(config.server.http_port, 1234)
        self.assertEqual(config.server.https_port, 8443)
        self.assertEqual(config.terminal.scrollback_limit, 2000)
        self.assertEqual(config.sysfs.backlight, "")

    def test_empty_file_is_valid(self) -> None:
        config = load_config(self.write(""), search=False)
        self.assertTrue(config.loaded)
        self.assertEqual(config.server.http_port, 8080)

    def test_unknown_keys_are_reported_not_fatal(self) -> None:
        path = self.write("[server]\nhttp_prt = 1\n\n[nope]\nx = 1\n")
        config = load_config(path, search=False)
        self.assertTrue(config.loaded)
        self.assertEqual(config.server.http_port, 8080)
        joined = " ".join(config.warnings)
        self.assertIn("http_prt", joined)
        self.assertIn("nope", joined)

    def test_port_out_of_range_raises(self) -> None:
        for bad in ("0", "70000", "-1"):
            with self.subTest(port=bad):
                self.write(f"[server]\nhttp_port = {bad}\n")
                with self.assertRaises(ConfigError):
                    load_config(self.root / "edesk.toml", search=False)

    def test_wrong_type_raises(self) -> None:
        self.write('[server]\nhttp_port = "8080"\n')
        with self.assertRaises(ConfigError):
            load_config(self.root / "edesk.toml", search=False)

    def test_boolean_must_be_boolean(self) -> None:
        self.write('[renderer]\nenabled = "yes"\n')
        with self.assertRaises(ConfigError):
            load_config(self.root / "edesk.toml", search=False)

    def test_section_must_be_table(self) -> None:
        self.write("server = 3\n")
        with self.assertRaises(ConfigError):
            load_config(self.root / "edesk.toml", search=False)

    def test_malformed_toml_raises_config_error(self) -> None:
        self.write("[server\nhttp_port = = 1\n")
        with self.assertRaises(ConfigError):
            load_config(self.root / "edesk.toml", search=False)

    def test_directory_path_raises(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(self.root, search=False)

    def test_environment_variable_is_honoured(self) -> None:
        path = self.write("[server]\nhttp_port = 4321\n", "from-env.toml")
        os.environ[ENV_CONFIG_PATH] = str(path)
        config = load_config()
        self.assertTrue(config.loaded)
        self.assertEqual(config.server.http_port, 4321)
        self.assertEqual(config.source_path, str(path))

    def test_resolve_config_path_priority(self) -> None:
        explicit = self.write("", "explicit.toml")
        env = self.write("", "env.toml")
        os.environ[ENV_CONFIG_PATH] = str(env)
        self.assertEqual(resolve_config_path(explicit, search=False), explicit)
        self.assertEqual(resolve_config_path(None, search=False), env)


class TestParseConfig(unittest.TestCase):
    """``parse_config`` is pure, so it can be driven without touching disk."""

    def test_plain_dict(self) -> None:
        config = parse_config({"server": {"http_port": 1}, "terminal": {"shell": ""}})
        self.assertEqual(config.server.http_port, 1)
        self.assertFalse(config.loaded, "parse_config does not claim provenance")

    def test_non_mapping_root_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config(["not", "a", "table"])  # type: ignore[arg-type]

    def test_extra_table_must_map_strings(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config({"sysfs": {"extra": {"fan": 3}}})

    def test_interval_must_be_positive(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config({"server": {"metrics_interval_seconds": 0.0}})



class TestAudioSection(unittest.TestCase):
    """[audio]: PCM FIFO → /ws/audio settings and range validation."""

    def test_full_section_round_trip(self) -> None:
        cfg = parse_config({"audio": {
            "enabled": False,
            "fifo_path": "/tmp/edesk-audio.fifo",
            "sample_rate": 48000,
            "channels": 2,
            "chunk_bytes": 16384,
            "queue_chunks": 4,
            "max_clients": 3,
        }})
        audio = cfg.audio
        self.assertFalse(audio.enabled)
        self.assertEqual(audio.fifo_path, "/tmp/edesk-audio.fifo")
        self.assertEqual(audio.sample_rate, 48000)
        self.assertEqual(audio.channels, 2)
        self.assertEqual(audio.chunk_bytes, 16384)
        self.assertEqual(audio.queue_chunks, 4)
        self.assertEqual(audio.max_clients, 3)
        self.assertEqual(cfg.warnings, ())

    def test_unknown_audio_key_warns_but_survives(self) -> None:
        cfg = parse_config({"audio": {"codec": "opus"}})
        self.assertTrue(any("[audio]" in w and "codec" in w for w in cfg.warnings))

    def test_out_of_range_and_wrong_type_raise(self) -> None:
        cases = (
            {"sample_rate": 4000},
            {"sample_rate": 192001},
            {"channels": 0},
            {"channels": 9},
            {"chunk_bytes": 63},
            {"chunk_bytes": 1_048_577},
            {"queue_chunks": 0},
            {"max_clients": 65},
            {"enabled": "yes"},
            {"fifo_path": 123},
        )
        for patch in cases:
            with self.subTest(patch=patch):
                with self.assertRaises(ConfigError):
                    parse_config({"audio": patch})


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestProjectMetadata(unittest.TestCase):
    """``pyproject.toml`` is metadata only: no build backend, no dependency."""

    def setUp(self) -> None:
        import tomllib

        with (PROJECT_ROOT / "pyproject.toml").open("rb") as handle:
            self.data = tomllib.load(handle)

    def test_project_metadata(self) -> None:
        project = self.data["project"]
        self.assertEqual(project["name"], "edesk")
        # 3.12.1 is project policy, not a language floor: tomllib -- the reason
        # this assertion existed -- only needs 3.11. The micro floor tracks the
        # WSL Python guide's "fully supported" gradient (Ubuntu 24.04 ships
        # 3.12.3); the deployment runtime is 3.14.4.
        self.assertEqual(
            project["requires-python"],
            ">=3.12.1",
            "3.12.1 is the oldest supported interpreter (WSL fully-supported "
            "tier; deployment 3.14.4); tomllib itself only needs 3.11, so "
            "this floor is project policy rather than a language requirement",
        )
        self.assertEqual(project["dependencies"], [])

    def test_no_build_backend_is_declared(self) -> None:
        self.assertNotIn("build-system", self.data,
                         "edesk runs from the source tree, it is not packaged")

    def test_extras_are_allowlisted(self) -> None:
        """Exactly one extra, and exactly one requirement inside it.

        This guard used to demand that every extra be empty, which was a
        placeholder from the period when how aiohttp would land was undecided.
        The intent -- no dependency creep -- is kept and in fact tightened:
        ``dependencies`` must still be empty (guarded by
        test_project_metadata above), and the only extra allowed to exist is
        ``server``, holding only ``aiohttp>=3.13``,
        which is what the L1 service-assembly layer is built from and which is
        installed from apt (python3-aiohttp) on the target rather than from
        PyPI. Any other extra, or any additional entry inside ``server``, means
        a third-party runtime dependency has crept in and fails here.
        """
        extras = self.data["project"].get("optional-dependencies", {})
        self.assertEqual(
            sorted(extras), ["server"],
            "only the server extra may exist; a new extra is a new "
            "third-party runtime dependency",
        )
        self.assertEqual(
            list(extras["server"]), ["aiohttp>=3.13"],
            "the server extra must hold exactly aiohttp>=3.13 (L1 service "
            "assembly layer, apt: python3-aiohttp) and nothing else",
        )

    #: Former name of the guard above, kept as an alias so that references to
    #: it in review notes and in history still resolve to the same assertion.
    test_extras_stay_empty = test_extras_are_allowlisted


class TestStandardLibraryOnly(unittest.TestCase):
    """Nothing under ``src/`` may import a third-party module -- except that
    ``aiohttp`` is allowed inside ``src/edesk/api/`` only (red line: the
    L1 service assembly layer is the single place a web framework may appear;
    backends/, audit.py, session.py, heartbeat.py, config.py stay pure stdlib)."""

    def test_no_third_party_imports(self) -> None:
        import ast

        # ``gi`` (PyGObject) is the only non-stdlib name allowlisted here, and
        # it is allowlisted deliberately: it ships as the system package
        # python3-gi, it is optional at runtime (the WebKitGTK renderer probes
        # for it and degrades to no renderer capability when it is missing),
        # it never enters the ``dependencies`` of pyproject.toml, and it is
        # imported lazily inside functions of backends/renderer_webkitgtk.py --
        # never at module scope, so importing edesk on a board without
        # PyGObject cannot fail. This guard walks the AST, so it sees function
        # level imports as well: being lazy is necessary but not sufficient,
        # which is why the name has to be listed here too.
        allowed = set(sys.stdlib_module_names) | {"edesk", "gi"}
        api_dir = (PROJECT_ROOT / "src" / "edesk" / "api").resolve()
        offenders: list[str] = []
        for path in sorted((PROJECT_ROOT / "src").rglob("*.py")):
            in_api = api_dir in path.resolve().parents
            file_allowed = allowed | ({"aiohttp"} if in_api else set())
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue  # relative import inside the package
                    names = [(node.module or "").split(".")[0]]
                else:
                    continue
                for name in names:
                    if name and name not in file_allowed:
                        offenders.append(f"{path.name} imports {name}")
        self.assertEqual(offenders, [])


class TestWifiSection(unittest.TestCase):
    """[wifi]: boot hotspot fallback defaults and validation."""

    def test_defaults_match_the_backend_design(self) -> None:
        wifi = default_config().wifi
        self.assertTrue(wifi.enabled)
        self.assertEqual(wifi.boot_deadline_seconds, 120.0)
        self.assertEqual(wifi.poll_seconds, 5.0)
        self.assertEqual(wifi.ap_ssid, "")
        self.assertEqual(wifi.ap_password, "")
        self.assertEqual(wifi.ap_band, "bg")
        self.assertTrue(wifi.ap_auto_off)
        self.assertFalse(wifi.ap_keep_alive)

    def test_full_section_round_trip(self) -> None:
        cfg = parse_config({"wifi": {
            "enabled": False,
            "boot_deadline_seconds": 30,
            "poll_seconds": 2.5,
            "ap_ssid": "edesk-setup",
            "ap_password": "super-secret-ap",
            "ap_band": "na",
            "ap_auto_off": False,
            "ap_keep_alive": True,
        }})
        wifi = cfg.wifi
        self.assertFalse(wifi.enabled)
        self.assertEqual(wifi.boot_deadline_seconds, 30.0)  # int widens to float
        self.assertEqual(wifi.ap_band, "na")
        self.assertEqual(wifi.ap_password, "super-secret-ap")
        self.assertTrue(wifi.ap_keep_alive)
        self.assertEqual(cfg.warnings, ())

    def test_unknown_wifi_key_warns_but_survives(self) -> None:
        cfg = parse_config({"wifi": {"ap_colour": "neon"}})
        self.assertTrue(any("[wifi]" in w and "ap_colour" in w for w in cfg.warnings))

    def test_deadline_out_of_range_raises(self) -> None:
        for bad in (5.0, 9999.0, "120"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config({"wifi": {"boot_deadline_seconds": bad}})

    def test_band_and_password_are_validated(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config({"wifi": {"ap_band": "6g"}})
        with self.assertRaises(ConfigError):
            parse_config({"wifi": {"ap_password": "short"}})
        with self.assertRaises(ConfigError):
            parse_config({"wifi": {"ap_band": 5}})

    def test_wifi_present_in_to_dict(self) -> None:
        payload = default_config().to_dict()
        self.assertIn("wifi", payload)
        self.assertEqual(payload["wifi"]["boot_deadline_seconds"], 120.0)


if __name__ == "__main__":
    unittest.main()