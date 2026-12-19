"""Tests for OpsLinuxBackend.network_status (bar network slot + Ethernet panel).

No real command is spawned: a fake runner replays `ip -j`, `iw` and `ping`
answers while a temporary directory stands in for /sys/class/net. Assertions
cover the argv discipline, the Omarchy-compatible field mapping, and honest
degradation when ping/ip/route/sysfs are missing.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.ops_linux import OpsError, OpsLinuxBackend  # noqa: E402

ROUTE_JSON = (
    '[{"dst":"1.1.1.1","gateway":"192.168.1.1","dev":"enp0s3",'
    '"prefsrc":"192.168.1.50","flags":["UP"]}]'
)
ADDR_JSON = (
    '[{"ifname":"enp0s3","addr_info":['
    '{"family":"inet","local":"192.168.1.50","prefixlen":24}]}]'
)


def asyncio_run(coro):
    return asyncio.run(coro)


class FakeRunner:
    def __init__(self, answers: dict[str, tuple[int, str, str]] | None = None,
                 default: tuple[int, str, str] = (0, "", "")) -> None:
        self.calls: list[list[str]] = []
        self.answers = answers or {}
        self.default = default

    async def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, answer in self.answers.items():
            if needle in joined:
                return answer
        return self.default


def make_backend(runner: FakeRunner, sysfs: Path, *,
                 tools: set[str] | None = None) -> OpsLinuxBackend:
    exists = (lambda name: True) if tools is None else (lambda name: name in tools)
    return OpsLinuxBackend(runner=runner, tool_exists_fn=exists,
                           sysfs_net_root=str(sysfs))


def write_sysfs(root: Path, iface: str, *, rx: int = 1234567, tx: int = 7654321,
                speed: str = "2500", duplex: str = "full", carrier: str = "1",
                wireless: bool = False) -> None:
    base = root / iface
    (base / "statistics").mkdir(parents=True, exist_ok=True)
    (base / "statistics" / "rx_bytes").write_text(f"{rx}\n", encoding="utf-8")
    (base / "statistics" / "tx_bytes").write_text(f"{tx}\n", encoding="utf-8")
    (base / "speed").write_text(f"{speed}\n", encoding="utf-8")
    (base / "duplex").write_text(f"{duplex}\n", encoding="utf-8")
    (base / "carrier").write_text(f"{carrier}\n", encoding="utf-8")
    if wireless:
        (base / "wireless").mkdir(exist_ok=True)


PING_ROUTER = (0, "64 bytes from 192.168.1.1: icmp_seq=1 ttl=64 time=1.23 ms\n", "")
PING_INTERNET = (0, "64 bytes from 1.1.1.1: icmp_seq=1 ttl=64 time=9.87 ms\n", "")


class TestNetworkStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sysfs = Path(self.tmp.name)

    def test_ethernet_full_sample(self) -> None:
        write_sysfs(self.sysfs, "enp0s3")
        runner = FakeRunner({
            "route get": (0, ROUTE_JSON, ""),
            "addr show dev enp0s3": (0, ADDR_JSON, ""),
            "ping -n -c 1 -W 1 192.168.1.1": PING_ROUTER,
            "ping -n -c 1 -W 1 1.1.1.1": PING_INTERNET,
        })
        status = asyncio_run(make_backend(runner, self.sysfs).network_status())
        self.assertTrue(status["connected"])
        self.assertEqual(status["iface"], "enp0s3")
        self.assertEqual(status["type"], "ethernet")
        self.assertEqual(status["ip"], "192.168.1.50")
        self.assertEqual(status["prefix"], 24)
        self.assertEqual(status["gateway"], "192.168.1.1")
        self.assertEqual(status["rx_bytes"], 1234567)
        self.assertEqual(status["tx_bytes"], 7654321)
        self.assertEqual(status["speed_mbps"], 2500)
        self.assertEqual(status["duplex"], "full")
        self.assertIs(status["carrier"], True)
        self.assertTrue(status["ping_available"])
        self.assertEqual(status["router_ping_ms"], 1.23)
        self.assertEqual(status["internet_ping_ms"], 9.87)
        joined = [" ".join(c) for c in runner.calls]
        self.assertIn("ip -j route get 1.1.1.1", joined)
        self.assertIn("ping -n -c 1 -W 1 192.168.1.1", joined)
        self.assertIn("ping -n -c 1 -W 1 1.1.1.1", joined)
        for argv in runner.calls:
            self.assertNotIn("sudo", argv)
            self.assertTrue(all(isinstance(p, str) for p in argv))

    def test_ping_false_skips_probes(self) -> None:
        write_sysfs(self.sysfs, "enp0s3")
        runner = FakeRunner({"route get": (0, ROUTE_JSON, ""),
                             "addr show": (0, ADDR_JSON, "")})
        status = asyncio_run(make_backend(runner, self.sysfs).network_status(ping=False))
        self.assertTrue(status["ping_available"])
        self.assertNotIn("router_ping_ms", status)
        self.assertNotIn("internet_ping_ms", status)
        self.assertFalse(any("ping" in c[0] for c in runner.calls))

    def test_missing_ping_is_explicit(self) -> None:
        write_sysfs(self.sysfs, "enp0s3")
        runner = FakeRunner({"route get": (0, ROUTE_JSON, ""),
                             "addr show": (0, ADDR_JSON, "")})
        backend = make_backend(runner, self.sysfs, tools={"ip", "iw"})
        status = asyncio_run(backend.network_status())
        self.assertFalse(status["ping_available"])
        self.assertNotIn("router_ping_ms", status)
        self.assertNotIn("internet_ping_ms", status)
        self.assertFalse(any(c[0] == "ping" for c in runner.calls))

    def test_ping_timeout_is_null_sample(self) -> None:
        write_sysfs(self.sysfs, "enp0s3")
        runner = FakeRunner({
            "route get": (0, ROUTE_JSON, ""),
            "addr show": (0, ADDR_JSON, ""),
            "ping -n -c 1 -W 1": (1, "1 packets transmitted, 0 received, 100% packet loss\n", ""),
        })
        status = asyncio_run(make_backend(runner, self.sysfs).network_status())
        self.assertTrue(status["ping_available"])
        self.assertIsNone(status["router_ping_ms"])
        self.assertIsNone(status["internet_ping_ms"])

    def test_disconnected_without_route(self) -> None:
        runner = FakeRunner({"route get": (2, "", "RTNETLINK answers: Network is unreachable")})
        status = asyncio_run(make_backend(runner, self.sysfs).network_status())
        self.assertFalse(status["connected"])
        self.assertEqual(status["iface"], "")
        self.assertEqual(status["type"], "")
        self.assertTrue(status["ping_available"])
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0], ["ip", "-j", "route", "get", "1.1.1.1"])

    def test_invalid_values_are_dropped(self) -> None:
        route = ('[{"dev":"eth0;bad","gateway":"192.168.1.1",'
                 '"prefsrc":"192.168.1.50"}]')
        runner = FakeRunner({"route get": (0, route, "")})
        status = asyncio_run(make_backend(runner, self.sysfs).network_status())
        self.assertFalse(status["connected"])
        self.assertEqual(status["iface"], "")

    def test_invalid_gateway_is_ignored(self) -> None:
        write_sysfs(self.sysfs, "enp0s3")
        route = ('[{"dev":"enp0s3","gateway":"not-an-ip;rm -rf /",'
                 '"prefsrc":"192.168.1.50"}]')
        runner = FakeRunner({
            "route get": (0, route, ""),
            "addr show": (0, ADDR_JSON, ""),
            "ping -n -c 1 -W 1 1.1.1.1": PING_INTERNET,
        })
        status = asyncio_run(make_backend(runner, self.sysfs).network_status())
        self.assertEqual(status["gateway"], "")
        self.assertNotIn("router_ping_ms", status)
        self.assertEqual(status["internet_ping_ms"], 9.87)
        self.assertFalse(any("not-an-ip" in " ".join(c) for c in runner.calls))

    def test_bogus_speed_and_missing_carrier(self) -> None:
        write_sysfs(self.sysfs, "enp0s3", speed="4294967295", carrier="")
        runner = FakeRunner({"route get": (0, ROUTE_JSON, ""),
                             "addr show": (0, ADDR_JSON, "")})
        status = asyncio_run(make_backend(runner, self.sysfs).network_status(ping=False))
        self.assertIsNone(status["speed_mbps"])
        self.assertIsNone(status["carrier"])
        self.assertEqual(status["duplex"], "full")

    def test_wifi_type_and_iw_details(self) -> None:
        write_sysfs(self.sysfs, "wlp2s0", speed="", duplex="", carrier="1", wireless=True)
        route = ('[{"dev":"wlp2s0","gateway":"192.168.1.1",'
                 '"prefsrc":"192.168.1.77"}]')
        addr = ('[{"ifname":"wlp2s0","addr_info":[{"family":"inet",'
                '"local":"192.168.1.77","prefixlen":24}]}]')
        iw_out = (
            "Connected to aa:bb:cc:dd:ee:ff (on wlp2s0)\n"
            "\tSSID: HomeNet\n"
            "\tfreq: 5180\n"
            "\tsignal: -55 dBm\n"
            "\ttx bitrate: 866.7 MBit/s VHT-MCS 9\n"
        )
        runner = FakeRunner({
            "route get": (0, route, ""),
            "addr show": (0, addr, ""),
            "iw dev wlp2s0 link": (0, iw_out, ""),
        })
        status = asyncio_run(make_backend(runner, self.sysfs).network_status(ping=False))
        self.assertEqual(status["type"], "wifi")
        self.assertEqual(status["ssid"], "HomeNet")
        self.assertEqual(status["signal_dbm"], -55)
        self.assertEqual(status["freq_mhz"], 5180)
        self.assertEqual(status["bitrate"], "866.7 MBit/s")
        self.assertIsNone(status["speed_mbps"])
        self.assertEqual(status["duplex"], "")

    def test_wifi_without_iw_stays_honest(self) -> None:
        write_sysfs(self.sysfs, "wlp2s0", speed="", duplex="", wireless=True)
        route = '[{"dev":"wlp2s0","gateway":"192.168.1.1","prefsrc":"192.168.1.77"}]'
        runner = FakeRunner({"route get": (0, route, "")})
        backend = make_backend(runner, self.sysfs, tools={"ip", "ping"})
        status = asyncio_run(backend.network_status(ping=False))
        self.assertEqual(status["type"], "wifi")
        self.assertEqual(status["ssid"], "")
        self.assertIsNone(status["signal_dbm"])

    def test_missing_ip_tool_is_unavailable(self) -> None:
        backend = make_backend(FakeRunner(), self.sysfs, tools=set())
        with self.assertRaises(OpsError) as ctx:
            asyncio_run(backend.network_status())
        self.assertTrue(ctx.exception.unavailable)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
