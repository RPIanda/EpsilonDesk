"""Tests for the NetworkManager backend (read link + write controller).

nmcli is never spawned: a fake runner records argv and replays canned terse
output, which also makes the argv assertions themselves the security tests
(red line: argv arrays, validated parameters, no shell).
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from typing import Awaitable, Callable

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.net_nm import (  # noqa: E402
    HOTSPOT_PROFILE,
    NmError,
    NmNetBackend,
    NmWifiConfig,
    clean_ssid,
    derive_ap_ssid,
    generate_ap_password,
    load_or_create_ap_password,
    validate_token,
)
from edesk.model import WirelessLink  # noqa: E402


class FakeNmcli:
    """Records argv; answers from a {substring-match: (rc, out, err)} script."""

    def __init__(self, answers: dict[str, tuple[int, str, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answers: dict[str, tuple[int, str, str]] = answers or {}
        self.default: tuple[int, str, str] = (0, "", "")

    async def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, answer in self.answers.items():
            if needle in joined:
                return answer
        return self.default

    def last(self) -> list[str]:
        return self.calls[-1]


TERSE_WIFI = (
    "yes:HomeNet:74:2437 MHz:WPA2:p1\n"
    "no:Cafe-Guest:41:5180 MHz:--:/\n"
    "no:Hidden\\:Lab:22:2412 MHz:WPA3:/\n"
)


class TestSsidAndToken(unittest.TestCase):
    def test_validate_token_accepts_and_rejects(self) -> None:
        self.assertEqual(validate_token("edesk-3", what="x"), "edesk-3")
        self.assertEqual(validate_token("a@b.c-d_1", what="x"), "a@b.c-d_1")
        for bad in ("", "with space", "semi;colon", "back\\slash", "up|or", "a" * 300):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_token(bad, what="x")

    def test_clean_ssid_rules(self) -> None:
        self.assertEqual(clean_ssid("HomeNet"), "HomeNet")
        self.assertEqual(clean_ssid("实验室"), "实验室")  # unicode ok
        with self.assertRaises(ValueError):
            clean_ssid("")
        with self.assertRaises(ValueError):
            clean_ssid("evil\x00name")
        with self.assertRaises(ValueError):
            clean_ssid("x" * 32)  # > 31 UTF-8 bytes
        self.assertEqual(len(clean_ssid("x" * 31)), 31)

    def test_ssid_with_colon_survives_terse_split(self) -> None:
        from edesk.backends.net_nm import _split_terse

        self.assertEqual(_split_terse(r"no:Hidden\:Lab:22:2412 MHz:WPA3:/"),
                         ["no", "Hidden:Lab", "22", "2412 MHz", "WPA3", "/"])


class TestNmNetBackend(unittest.IsolatedAsyncioTestCase):
    async def test_wireless_link_parses_active_row(self) -> None:
        runner = FakeNmcli({
            "--version": (0, "nmcli 1.44", ""),
            "radio": (0, "enabled\n", ""),
            "device wifi list": (0, TERSE_WIFI, ""),
        })
        backend = NmNetBackend(runner=runner)
        link = await backend.wireless_link()
        self.assertIsInstance(link, WirelessLink)
        assert link is not None
        self.assertTrue(link.connected)
        self.assertEqual(link.ssid, "HomeNet")
        self.assertEqual(link.quality_percent, 74.0)
        self.assertEqual(link.frequency_mhz, 2437.0)
        self.assertEqual(link.security, "wpa2")
        self.assertEqual(link.interface_name, "p1")
        await backend.close()
        with self.assertRaises(RuntimeError):
            await backend.wireless_link()

    async def test_no_nmcli_degrades_to_none(self) -> None:
        runner = FakeNmcli({"--version": (1, "", "nmcli: not found")})
        backend = NmNetBackend(runner=runner)
        self.assertIsNone(await backend.wireless_link())
        # Availability probe is cached: second read does not re-probe --version.
        version_calls = [c for c in runner.calls if "--version" in " ".join(c)]
        self.assertEqual(len(version_calls), 1)

    async def test_radio_off_reports_degraded_link(self) -> None:
        runner = FakeNmcli({"radio": (0, "disabled\n", "")})
        backend = NmNetBackend(runner=runner)
        link = await backend.wireless_link()
        assert link is not None
        self.assertFalse(link.connected)
        self.assertIsNone(link.ssid)

    async def test_radio_on_but_unassociated(self) -> None:
        runner = FakeNmcli({"device wifi list": (0, "no:Cafe:40:2412 MHz:--:/\n", "")})
        backend = NmNetBackend(runner=runner)
        link = await backend.wireless_link()
        assert link is not None
        self.assertFalse(link.connected)

    async def test_capabilities_are_the_frozen_vocabulary(self) -> None:
        backend = NmNetBackend(runner=FakeNmcli())
        self.assertEqual(backend.capabilities(), {"wireless"})


class TestNmWifiConfig(unittest.IsolatedAsyncioTestCase):
    def _config(self, **answers: tuple[int, str, str]) -> tuple[NmWifiConfig, FakeNmcli]:
        base = {"--version": (0, "nmcli 1.44", "")}
        base.update(answers)
        runner = FakeNmcli(base)
        return NmWifiConfig(runner=runner), runner

    async def test_scan_marks_saved_and_in_use(self) -> None:
        cfg, runner = self._config(**{
            "device wifi list": (0, TERSE_WIFI, ""),
            "connection show --type 802-11-wireless": (0, "HomeNet-edesk:HomeNet:10:yes\n", ""),
        })
        networks = await cfg.scan()
        self.assertEqual([n.ssid for n in networks], ["HomeNet", "Cafe-Guest", "Hidden:Lab"])
        self.assertTrue(networks[0].in_use and networks[0].saved)
        self.assertFalse(networks[1].saved)
        self.assertEqual(networks[1].security, None)
        # the escaped colon came back intact
        self.assertEqual(networks[2].ssid, "Hidden:Lab")

    async def test_list_profiles_sorted_and_hotspot_hidden(self) -> None:
        cfg, runner = self._config(**{
            "connection show --type 802-11-wireless": (
                0,
                f"low:Net-Low:0:yes\nhigh:Net-High:50:yes\n{HOTSPOT_PROFILE}:ap:0:no\n",
                "",
            ),
            "connection show --active": (0, "high\n", ""),
        })
        profiles = await cfg.list_profiles()
        self.assertEqual([p.name for p in profiles], ["high", "low"])
        self.assertEqual(profiles[0].priority, 50)
        self.assertTrue(profiles[0].last_used)
        self.assertNotIn(HOTSPOT_PROFILE, [p.name for p in profiles])

    async def test_remember_builds_safe_argv_and_upserts(self) -> None:
        cfg, runner = self._config()
        name = await cfg.remember("Cafe-Guest", "s3cret-pass", priority=20)
        add = runner.calls[0]
        self.assertEqual(add[:4], ["nmcli", "connection", "add", "type"])
        self.assertIn("wifi-sec.key-mgmt", add)
        self.assertIn("wpa-psk", add)
        idx = add.index("wifi-sec.psk")
        self.assertEqual(add[idx + 1], "s3cret-pass")
        self.assertIn("20", add)
        self.assertEqual(name, "edesk-Cafe-Guest")
        # autoconnect enforced after add
        self.assertIn("connection.autoconnect", " ".join(runner.last()))

    async def test_remember_existing_profile_falls_back_to_modify(self) -> None:
        cfg, runner = self._config(**{
            "connection add": (2, "", "Error: Test connection.Cafe-Guest already exists."),
        })
        name = await cfg.remember("Cafe-Guest", "pw12345678")
        self.assertEqual(name, "edesk-Cafe-Guest")
        self.assertIn("connection modify", " ".join(runner.last()))

    async def test_remember_rejects_bad_ssid_before_spawning(self) -> None:
        cfg, runner = self._config()
        with self.assertRaises(ValueError):
            await cfg.remember("bad\x01ssid")
        self.assertEqual(runner.calls, [])

    async def test_forget_validates_name(self) -> None:
        cfg, runner = self._config()
        with self.assertRaises(ValueError):
            await cfg.forget("rm -rf /")
        await cfg.forget("edesk-HomeNet")
        self.assertEqual(runner.last()[:3], ["nmcli", "connection", "delete"])

    async def test_set_priority(self) -> None:
        cfg, runner = self._config()
        await cfg.set_priority("edesk-HomeNet", 30)
        self.assertIn("802-11-wireless.priority", runner.last())
        self.assertIn("30", runner.last())

    async def test_hotspot_up_argv_and_guards(self) -> None:
        cfg, runner = self._config()
        await cfg.hotspot_up(ssid="edesk-setup", password="hotspot-pass", band="bg")
        argv = runner.last()
        self.assertEqual(argv[:5], ["nmcli", "device", "wifi", "hotspot", "con-name"])
        self.assertIn(HOTSPOT_PROFILE, argv)
        self.assertIn("edesk-setup", argv)
        with self.assertRaises(ValueError):
            await cfg.hotspot_up(ssid="x", password="short")
        with self.assertRaises(ValueError):
            await cfg.hotspot_up(ssid="x", band="6g")
        runner.calls.clear()
        runner.answers["hotspot"] = (1, "", "no device")
        with self.assertRaises(NmError):
            await cfg.hotspot_up(ssid="x")

    async def test_hotspot_active_and_down(self) -> None:
        cfg, runner = self._config(**{
            "connection show --active": (0, f"{HOTSPOT_PROFILE}\n", ""),
        })
        self.assertTrue(await cfg.hotspot_active())
        await cfg.hotspot_down()
        self.assertEqual(runner.last()[:4], ["nmcli", "connection", "down", HOTSPOT_PROFILE])

    async def test_device_disconnect_argv(self) -> None:
        cfg, runner = self._config()
        await cfg.device_down("wlan0")
        self.assertEqual(runner.last()[:4], ["nmcli", "device", "disconnect", "wlan0"])

    async def test_device_disconnect_validates_name(self) -> None:
        cfg, runner = self._config()
        with self.assertRaises(ValueError):
            await cfg.device_down("wlan0; rm -rf /")
        self.assertEqual(runner.calls, [])

    async def test_closed_backend_raises_on_writes(self) -> None:
        cfg, _ = self._config()
        await cfg.close()
        with self.assertRaises(RuntimeError):
            await cfg.scan()


class TestHotspotCredentials(unittest.TestCase):
    """derive_ap_ssid / generate / persist (design section 6.1)."""

    def test_derive_ap_ssid_shapes(self) -> None:
        self.assertEqual(derive_ap_ssid("EpsilonDesk-Lab"), "edesk-setup-epsi")
        self.assertEqual(derive_ap_ssid("pi4"), "edesk-setup-pi4")
        self.assertEqual(derive_ap_ssid(""), "edesk-setup")
        self.assertTrue(derive_ap_ssid("实验室").startswith("edesk-setup-"))  # hex fallback
        self.assertTrue(derive_ap_ssid("wired-box").startswith("edesk-setup-"))
        # every output is a legal SSID (<=31 bytes, printable)
        for host in ("a" * 100, "x", "desk.local", "***"):
            clean_ssid(derive_ap_ssid(host))

    def test_generated_password_shape(self) -> None:
        pw = generate_ap_password()
        self.assertEqual(len(pw), 16)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9_\-]+", pw))
        self.assertNotEqual(pw, generate_ap_password())

    def test_load_or_create_is_stable_and_replaces_junk(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "wifi" / "ap.psk"
            first = load_or_create_ap_password(store)
            self.assertEqual(load_or_create_ap_password(store), first)
            self.assertTrue(store.is_file())
            store.write_text("x", encoding="ascii")  # too short = corrupt
            second = load_or_create_ap_password(store)
            self.assertNotEqual(second, "x")
            self.assertTrue(8 <= len(second) <= 63)
            if os.name == "posix":  # NTFS has no mode bits
                self.assertEqual(store.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
