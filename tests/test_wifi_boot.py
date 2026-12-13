"""Tests for the 120 s boot WiFi guard (fake clock, zero real sleeping).

Red line honoured: all time behaviour goes through injected ``time_fn`` /
``sleep_fn`` so the deadline, the skip-wait fast path and the hotspot
auto-off are fully deterministic here.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.model import WirelessLink  # noqa: E402
from edesk.wifi_boot import (  # noqa: E402
    DEFAULT_DEADLINE_SECONDS,
    GuardState,
    PHASES,
    WifiBootGuard,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            raise AssertionError("sleep_fn must never be called with <= 0")
        self.now += seconds


class Script:
    """Probe script: a list of outcomes; the last one repeats forever."""

    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    async def probe(self) -> object:
        idx = min(self.calls, len(self.outcomes) - 1)
        self.calls += 1
        outcome = self.outcomes[idx]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _link(connected: bool) -> WirelessLink:
    return WirelessLink(connected=connected, ssid="Home" if connected else None)


class _Hotspots:
    def __init__(self, fail_up: bool = False) -> None:
        self.ups = 0
        self.downs = 0
        self.fail_up = fail_up

    async def up(self) -> None:
        self.ups += 1
        if self.fail_up:
            raise RuntimeError("hostapd down")

    async def down(self) -> None:
        self.downs += 1


def make_guard(script: Script, clock: FakeClock, **kw) -> WifiBootGuard:
    kw.setdefault("poll_seconds", 5.0)
    return WifiBootGuard(
        probe=script.probe,
        hotspot_up=kw.pop("up"),
        hotspot_down=kw.pop("down"),
        time_fn=clock.time,
        sleep_fn=clock.sleep,
        **kw,
    )


class TestConstruction(unittest.TestCase):
    def test_default_deadline_is_the_user_decision(self) -> None:
        self.assertEqual(DEFAULT_DEADLINE_SECONDS, 120.0)

    def test_deadline_range_is_enforced(self) -> None:
        for bad in (5.0, 900.0):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                WifiBootGuard(probe=Script([]).probe, hotspot_up=_Hotspots().up,
                              hotspot_down=_Hotspots().down, deadline_seconds=bad)

    def test_state_is_json_friendly(self) -> None:
        import json

        json.dumps(GuardState().to_dict())


class TestHappyPaths(unittest.IsolatedAsyncioTestCase):
    async def test_connected_before_deadline_never_opens_ap(self) -> None:
        clock = FakeClock()
        script = Script([False, False, True])
        spots = _Hotspots()
        guard = make_guard(script, clock, up=spots.up, down=spots.down)
        state = await guard.run()
        self.assertEqual(state.phase, "online")
        self.assertEqual(spots.ups, 0)

    async def test_deadline_opens_ap_then_connection_closes_it(self) -> None:
        clock = FakeClock()
        # 24 polls x 5 s = 120 s of waiting (first probe already failed),
        # then the AP phase sees the station connection succeed.
        script = Script([False] * 25 + [True])
        spots = _Hotspots()
        guard = make_guard(script, clock, up=spots.up, down=spots.down)
        state = await guard.run()
        self.assertEqual(state.phase, "online")
        self.assertEqual(spots.ups, 1)
        self.assertEqual(spots.downs, 1)
        self.assertEqual(state.hotspot_reason, "deadline")
        self.assertFalse(state.hotspot_active)

    async def test_fresh_device_skips_the_wait(self) -> None:
        clock = FakeClock()
        script = Script([False, True])
        spots = _Hotspots()

        async def no_profiles() -> bool:
            return False

        guard = make_guard(script, clock, up=spots.up, down=spots.down,
                           has_known_networks=no_profiles)
        state = await guard.run()
        self.assertEqual(state.phase, "online")  # script flips to True next poll
        self.assertEqual(clock.now - 1000.0, 5.0)  # one poll, not 120 s
        self.assertEqual(state.hotspot_reason, "no-saved-networks")

    async def test_keep_alive_leaves_hotspot_running(self) -> None:
        clock = FakeClock()
        script = Script([False] * 25 + [True])
        spots = _Hotspots()
        guard = make_guard(script, clock, up=spots.up, down=spots.down,
                           keep_alive=True, auto_off=True)
        state = await guard.run()
        self.assertEqual(state.phase, "online")
        self.assertEqual(spots.downs, 0)
        self.assertTrue(state.hotspot_active)

    async def test_auto_off_false_leaves_hotspot_running(self) -> None:
        clock = FakeClock()
        script = Script([False] * 25 + [True])
        spots = _Hotspots()
        guard = make_guard(script, clock, up=spots.up, down=spots.down,
                           auto_off=False)
        state = await guard.run()
        self.assertEqual(spots.downs, 0)
        self.assertTrue(state.hotspot_active)


class TestDegradation(unittest.IsolatedAsyncioTestCase):
    async def test_probe_errors_do_not_abort_the_wait(self) -> None:
        clock = FakeClock()
        script = Script([RuntimeError("nmcli busy"), False, True])
        spots = _Hotspots()
        guard = make_guard(script, clock, up=spots.up, down=spots.down)
        state = await guard.run()
        self.assertEqual(state.phase, "online")
        self.assertIn("nmcli busy", state.last_error or "")

    async def test_hotspot_failure_is_reported_not_raised(self) -> None:
        clock = FakeClock()
        script = Script([False] * 25)
        spots = _Hotspots(fail_up=True)
        guard = make_guard(script, clock, up=spots.up, down=spots.down)
        state = await guard.run()
        self.assertEqual(state.phase, "failed")
        self.assertIn("hotspot_up", state.last_error or "")

    async def test_notify_sees_the_transitions(self) -> None:
        clock = FakeClock()
        events: list[str] = []
        script = Script([False] * 25 + [True])
        spots = _Hotspots()
        guard = make_guard(script, clock, up=spots.up, down=spots.down,
                           notify=lambda e, d: events.append(e))
        await guard.run()
        self.assertEqual(events, ["hotspot_up", "hotspot_down", "online"])

    async def test_stop_breaks_out_of_serving(self) -> None:
        clock = FakeClock()

        script = Script([False])
        spots = _Hotspots()

        async def probe_then_stop() -> object:
            outcome = await script.probe()
            if spots.ups and guard is not None:
                guard.stop()
            return outcome

        guard = WifiBootGuard(
            probe=probe_then_stop,
            hotspot_up=spots.up,
            hotspot_down=spots.down,
            deadline_seconds=10.0,
            poll_seconds=5.0,
            time_fn=clock.time,
            sleep_fn=clock.sleep,
        )
        state = await guard.run()
        self.assertEqual(state.phase, "hotspot_serve")
        self.assertTrue(state.hotspot_active)

    async def test_phases_are_a_closed_vocabulary(self) -> None:
        self.assertIn("boot_wait", PHASES)
        self.assertIn("hotspot_serve", PHASES)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
