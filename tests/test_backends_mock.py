"""Tests for the L0 abstract interfaces and the three mock backends."""

from __future__ import annotations

import ast
import json
import statistics
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends import (  # noqa: E402
    METRIC_NAMES,
    POWER_ACTIONS,
    ControlBackend,
    MetricsBackend,
    MockControlBackend,
    MockMetricsBackend,
    MockNetBackend,
    NetBackend,
)
from edesk.backends.base import (  # noqa: E402
    RendererBackend,
    TerminalBackend,
    TerminalSession,
)
from edesk.model import (  # noqa: E402
    BacklightStat,
    BatteryStat,
    CpuStat,
    DiskStat,
    MemStat,
    MetricsSnapshot,
    RendererHealth,
    SwapStat,
    TerminalInfo,
    ThermalStat,
    VolumeState,
    WirelessLink,
)


class FakeClock:
    """Injectable clock so the mock's continuity can be tested deterministically."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


class _StubSession(TerminalSession):
    """Proof that the terminal contract needs no hardware to implement."""

    def __init__(self, session_id: str = "stub-1") -> None:
        self._session_id = session_id
        self._callback = None
        self.written: list[str] = []
        self.cols = 80
        self.rows = 24
        self.closed = False

    @property
    def session_id(self) -> str:
        return self._session_id

    def set_output_callback(self, callback) -> None:
        self._callback = callback

    async def write(self, data: str) -> None:
        self.written.append(data)
        if self._callback is not None:
            self._callback(f"echo:{data}")

    async def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows

    async def info(self) -> TerminalInfo:
        return TerminalInfo(
            session_id=self._session_id,
            cols=self.cols,
            rows=self.rows,
            alive=not self.closed,
        )

    async def close(self) -> None:
        self.closed = True


class _StubTerminalBackend(TerminalBackend):
    CAPABILITIES = frozenset({"terminal"})

    def __init__(self) -> None:
        self.sessions: list[_StubSession] = []

    async def spawn(self, cols: int, rows: int) -> TerminalSession:
        session = _StubSession(f"stub-{len(self.sessions) + 1}")
        session.cols, session.rows = cols, rows
        self.sessions.append(session)
        return session


class _StubRendererBackend(RendererBackend):
    CAPABILITIES = frozenset({"renderer"})

    def __init__(self) -> None:
        self.url: str | None = None
        self.env: dict[str, str] = {}
        self.stopped = 0

    async def launch(self, url: str, env: dict[str, str]) -> None:
        self.url, self.env = url, dict(env)

    async def stop(self) -> None:
        self.stopped += 1
        self.url = None

    async def health(self) -> RendererHealth:
        return RendererHealth(alive=self.url is not None, backend="stub", url=self.url)


class TestAbstractInterfaces(unittest.TestCase):
    ABSTRACT_CLASSES = (
        MetricsBackend,
        ControlBackend,
        NetBackend,
        TerminalBackend,
        TerminalSession,
        RendererBackend,
    )

    def test_interfaces_cannot_be_instantiated(self) -> None:
        for cls in self.ABSTRACT_CLASSES:
            with self.subTest(cls=cls.__name__):
                with self.assertRaises(TypeError):
                    cls()  # type: ignore[abstract]

    def test_mocks_implement_their_interfaces(self) -> None:
        self.assertIsInstance(MockMetricsBackend(), MetricsBackend)
        self.assertIsInstance(MockControlBackend(), ControlBackend)
        self.assertIsInstance(MockNetBackend(), NetBackend)

    def test_capability_vocabulary_is_stable(self) -> None:
        self.assertEqual(
            METRIC_NAMES,
            frozenset({"cpu", "memory", "swap", "disk", "thermal",
                       "battery", "backlight", "uptime"}),
        )
        self.assertTrue({"suspend", "reboot", "shutdown", "lock"} <= POWER_ACTIONS)

    def test_no_machine_specific_names_in_backend_code(self) -> None:
        """Guard: no wlan0 / thermal_zone / amixer style constant in *code*.

        Docstrings and comments may name such things as counter-examples -- that
        is documentation. What must never happen is a hardcoded literal or
        identifier, because that is precisely what would pin edesk to one
        board or one distribution.
        """
        import edesk.backends.base as base_module
        import edesk.backends.control_mock as control_module
        import edesk.backends.metrics_mock as metrics_module
        import edesk.backends.net_mock as net_module

        banned = ("wlan0", "wlp", "eth0", "thermal_zone", "amixer", "/sys/")
        for module in (base_module, control_module, metrics_module, net_module):
            source = Path(module.__file__).read_text(encoding="utf-8")
            tree = ast.parse(source)
            docstrings = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef,
                                     ast.FunctionDef, ast.AsyncFunctionDef)):
                    doc = ast.get_docstring(node, clean=False)
                    if doc:
                        docstrings.add(doc)
            tokens: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if node.value not in docstrings:
                        tokens.append(node.value)
                elif isinstance(node, ast.Name):
                    tokens.append(node.id)
                elif isinstance(node, ast.Attribute):
                    tokens.append(node.attr)
            for token in tokens:
                for word in banned:
                    with self.subTest(module=module.__name__, word=word, token=token):
                        self.assertNotIn(word, token)


class TestTerminalAndRendererContracts(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_session_round_trip(self) -> None:
        backend = _StubTerminalBackend()
        session = await backend.spawn(cols=100, rows=30)
        self.assertEqual(session.session_id, "stub-1")

        received: list[str] = []
        session.set_output_callback(received.append)
        await session.write("ls")
        self.assertEqual(session.written, ["ls"])
        self.assertEqual(received, ["echo:ls"])

        await session.resize(120, 40)
        info = await session.info()
        self.assertEqual((info.cols, info.rows), (120, 40))
        self.assertTrue(info.alive)

        await session.close()
        self.assertFalse((await session.info()).alive)
        self.assertEqual(backend.capabilities(), {"terminal"})

    async def test_renderer_lifecycle(self) -> None:
        renderer = _StubRendererBackend()
        await renderer.launch("http://127.0.0.1:8080/", {"DISPLAY": ":0"})
        health = await renderer.health()
        self.assertTrue(health.alive)
        self.assertEqual(health.url, "http://127.0.0.1:8080/")
        await renderer.close()  # default implementation delegates to stop()
        self.assertEqual(renderer.stopped, 1)
        self.assertFalse((await renderer.health()).alive)


class TestMockMetricsBackend(unittest.IsolatedAsyncioTestCase):
    def make(self, **kwargs) -> tuple[MockMetricsBackend, FakeClock]:
        clock = kwargs.pop("clock", None) or FakeClock()
        kwargs.setdefault("seed", 20260911)
        backend = MockMetricsBackend(time_fn=clock, **kwargs)
        return backend, clock

    async def test_snapshot_shape_and_ranges(self) -> None:
        backend, clock = self.make(core_count=4, mount_points=("/", "/boot"))
        snapshot = await backend.read()

        self.assertIsInstance(snapshot, MetricsSnapshot)
        self.assertEqual(snapshot.source, "mock")
        self.assertEqual(snapshot.timestamp, clock.now)
        self.assertGreater(snapshot.uptime_seconds, 0.0)

        cpu = snapshot.cpu
        self.assertIsInstance(cpu, CpuStat)
        assert cpu is not None
        self.assertEqual(cpu.core_count, 4)
        self.assertEqual(len(cpu.per_core_percent), 4)
        self.assertTrue(0.0 <= cpu.usage_percent <= 100.0)
        for value in cpu.per_core_percent:
            self.assertTrue(0.0 <= value <= 100.0)
        self.assertGreaterEqual(cpu.load_average_1m, 0.0)
        self.assertIsNotNone(cpu.frequency_hz)

        memory = snapshot.memory
        assert memory is not None
        self.assertIsInstance(memory, MemStat)
        self.assertTrue(0.0 <= memory.percent <= 100.0)
        self.assertEqual(memory.used_bytes + memory.available_bytes,
                         memory.total_bytes)
        self.assertGreater(memory.total_bytes, 0)

        swap = snapshot.swap
        assert swap is not None
        self.assertIsInstance(swap, SwapStat)
        self.assertTrue(0.0 <= swap.percent <= 100.0)
        self.assertLessEqual(swap.used_bytes, swap.total_bytes)

        self.assertEqual(len(snapshot.disks), 2)
        for disk in snapshot.disks:
            self.assertIsInstance(disk, DiskStat)
            self.assertTrue(0.0 <= disk.percent <= 100.0)
            self.assertEqual(disk.used_bytes + disk.available_bytes,
                             disk.total_bytes)
        self.assertEqual([d.mount_point for d in snapshot.disks], ["/", "/boot"])

        self.assertEqual(len(snapshot.thermals), 2)
        for thermal in snapshot.thermals:
            self.assertIsInstance(thermal, ThermalStat)
            self.assertTrue(-20.0 <= thermal.temperature_celsius <= 125.0)

        battery = snapshot.battery
        assert battery is not None
        self.assertIsInstance(battery, BatteryStat)
        self.assertTrue(0.0 <= battery.percent <= 100.0)
        self.assertFalse(battery.charging)
        self.assertIsNotNone(battery.time_to_empty_seconds)

        backlight = snapshot.backlight
        assert backlight is not None
        self.assertIsInstance(backlight, BacklightStat)
        self.assertTrue(0.0 <= backlight.percent <= 100.0)
        self.assertTrue(0 <= backlight.brightness <= backlight.max_brightness)

    async def test_provided_matches_capabilities(self) -> None:
        backend, _ = self.make()
        snapshot = await backend.read()
        self.assertEqual(set(snapshot.provided), set(backend.capabilities()))
        self.assertEqual(set(snapshot.provided), set(METRIC_NAMES))

    async def test_aggregate_usage_is_the_mean_of_the_cores(self) -> None:
        backend, _ = self.make(core_count=6)
        snapshot = await backend.read()
        assert snapshot.cpu is not None
        expected = sum(snapshot.cpu.per_core_percent) / 6
        self.assertAlmostEqual(snapshot.cpu.usage_percent, expected, delta=0.02)

    async def test_consecutive_reads_are_smooth(self) -> None:
        backend, clock = self.make()
        previous = await backend.read()
        assert previous.cpu is not None
        worst = 0.0
        for _ in range(60):
            clock.advance(0.05)
            snapshot = await backend.read()
            assert snapshot.cpu is not None
            worst = max(worst, abs(snapshot.cpu.usage_percent - previous.cpu.usage_percent))
            previous = snapshot
        self.assertLess(worst, 25.0, "50 ms apart must not look like white noise")

    async def test_long_term_variation_is_visible(self) -> None:
        backend, clock = self.make()
        samples = []
        for _ in range(120):
            clock.advance(5.0)
            snapshot = await backend.read()
            assert snapshot.cpu is not None
            samples.append(snapshot.cpu.usage_percent)
        self.assertGreater(max(samples) - min(samples), 5.0)

    async def test_temperature_follows_cpu_load(self) -> None:
        async def mean_cpu_temp(load: float) -> float:
            backend, clock = self.make(base_load_percent=load)
            temps = []
            for _ in range(40):
                clock.advance(1.0)
                snapshot = await backend.read()
                temps.append(snapshot.thermals[0].temperature_celsius)
            return statistics.fmean(temps)

        idle = await mean_cpu_temp(3.0)
        busy = await mean_cpu_temp(90.0)
        self.assertGreater(busy - idle, 15.0)

    async def test_capability_degradation(self) -> None:
        backend, _ = self.make(capabilities={"cpu", "memory"})
        snapshot = await backend.read()
        self.assertEqual(backend.capabilities(), {"cpu", "memory"})
        self.assertTrue(backend.supports("cpu"))
        self.assertFalse(backend.supports("thermal"))
        self.assertIsNotNone(snapshot.cpu)
        self.assertIsNotNone(snapshot.memory)
        self.assertIsNone(snapshot.swap)
        self.assertEqual(snapshot.disks, ())
        self.assertEqual(snapshot.thermals, ())
        self.assertIsNone(snapshot.battery)
        self.assertIsNone(snapshot.backlight)
        self.assertEqual(snapshot.provided, ("cpu", "memory"))

    async def test_battery_less_and_swapless_shapes(self) -> None:
        backend, _ = self.make(has_battery=False, total_swap_bytes=0)
        snapshot = await backend.read()
        self.assertIsNone(snapshot.battery)
        assert snapshot.swap is not None
        self.assertEqual(snapshot.swap.total_bytes, 0)
        self.assertEqual(snapshot.swap.percent, 0.0)

    async def test_battery_drains_over_time(self) -> None:
        backend, clock = self.make(battery_percent=80.0, battery_drain_per_hour=10.0)
        first = await backend.read()
        clock.advance(1800.0)
        second = await backend.read()
        assert first.battery is not None and second.battery is not None
        self.assertAlmostEqual(first.battery.percent - second.battery.percent,
                               5.0, delta=0.05)
        backend.set_battery(100.0, charging=True)
        third = await backend.read()
        assert third.battery is not None
        self.assertTrue(third.battery.charging)
        self.assertIsNotNone(third.battery.time_to_full_seconds)

    async def test_backlight_echoes_linked_control_backend(self) -> None:
        control = MockControlBackend(brightness=25)
        backend, _ = self.make(control=control, backlight_percent=90.0)
        snapshot = await backend.read()
        assert snapshot.backlight is not None
        self.assertAlmostEqual(snapshot.backlight.percent, 25.0, delta=0.6)
        await control.set_brightness(80)
        snapshot = await backend.read()
        assert snapshot.backlight is not None
        self.assertAlmostEqual(snapshot.backlight.percent, 80.0, delta=0.6)

    async def test_unknown_capability_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            MockMetricsBackend(capabilities={"cpu", "gpu"})
        with self.assertRaises(ValueError):
            MockMetricsBackend(core_count=0)

    async def test_clock_going_backwards_is_survivable(self) -> None:
        backend, clock = self.make()
        await backend.read()
        clock.advance(-120.0)
        snapshot = await backend.read()
        self.assertTrue(0.0 <= (snapshot.cpu.usage_percent if snapshot.cpu else 0.0) <= 100.0)

    async def test_snapshot_is_json_serialisable(self) -> None:
        backend, _ = self.make()
        snapshot = await backend.read()
        payload = json.loads(json.dumps(snapshot.to_dict()))
        self.assertEqual(payload["source"], "mock")
        self.assertIsInstance(payload["cpu"]["per_core_percent"], list)
        self.assertIsInstance(payload["thermals"], list)

    async def test_read_after_close_raises(self) -> None:
        backend, _ = self.make()
        await backend.close()
        with self.assertRaises(RuntimeError):
            await backend.read()

    async def test_seeded_runs_are_reproducible(self) -> None:
        first, clock_a = self.make(seed=7)
        second, clock_b = self.make(seed=7)
        for _ in range(5):
            clock_a.advance(0.25)
            clock_b.advance(0.25)
            a = await first.read()
            b = await second.read()
            assert a.cpu is not None and b.cpu is not None
            self.assertEqual(a.cpu.usage_percent, b.cpu.usage_percent)

from edesk.backends.net_mock import rssi_to_quality  # noqa: E402


class TestMockControlBackend(unittest.IsolatedAsyncioTestCase):
    async def test_brightness_round_trip_is_recorded(self) -> None:
        control = MockControlBackend(brightness=40)
        self.assertEqual(control.brightness, 40)

        await control.set_brightness(75)
        self.assertEqual(await control.get_brightness(), 75)

        calls = control.calls_for("set_brightness")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args, {"value": 75})
        self.assertEqual(calls[0].applied, 75)
        self.assertIsNone(calls[0].error)
        self.assertGreater(calls[0].timestamp, 0.0)
        self.assertEqual(control.last_call.action, "get_brightness")

    async def test_brightness_is_clamped_to_the_normalised_scale(self) -> None:
        control = MockControlBackend()
        await control.set_brightness(150)
        self.assertEqual(await control.get_brightness(), 100)
        self.assertEqual(control.calls_for("set_brightness")[-1].applied, 100)

        await control.set_brightness(-20)
        self.assertEqual(await control.get_brightness(), 0)
        self.assertEqual(control.calls_for("set_brightness")[-1].applied, 0)

    async def test_illegal_brightness_values_are_rejected(self) -> None:
        control = MockControlBackend()
        for bad in ("80", 80.0, True, None, [80]):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(TypeError):
                    await control.set_brightness(bad)  # type: ignore[arg-type]
                last = control.last_call
                assert last is not None
                self.assertEqual(last.action, "set_brightness")
                self.assertTrue(last.error.startswith("TypeError"), last.error)
                self.assertIsNone(last.applied)
        self.assertEqual(control.brightness, 70, "rejected calls must not mutate state")

    async def test_volume_round_trip(self) -> None:
        control = MockControlBackend(volume=10, muted=False)
        await control.set_volume(30, True)
        state = await control.get_volume()
        self.assertIsInstance(state, VolumeState)
        self.assertEqual(state.volume, 30)
        self.assertTrue(state.muted)
        self.assertEqual((state.min_volume, state.max_volume), (0, 100))
        self.assertEqual(control.calls_for("set_volume")[-1].args,
                         {"value": 30, "mute": True})

    async def test_volume_is_clamped_and_mute_is_type_checked(self) -> None:
        control = MockControlBackend()
        await control.set_volume(250, False)
        self.assertEqual((await control.get_volume()).volume, 100)
        await control.set_volume(-5, False)
        self.assertEqual((await control.get_volume()).volume, 0)

        with self.assertRaises(TypeError):
            await control.set_volume(50, 1)  # type: ignore[arg-type]
        last = control.last_call
        assert last is not None
        self.assertIn("mute", last.error or "")

        with self.assertRaises(TypeError):
            await control.set_volume("50", False)  # type: ignore[arg-type]

    async def test_every_power_verb_is_accepted_and_recorded(self) -> None:
        control = MockControlBackend()
        for action in sorted(POWER_ACTIONS):
            with self.subTest(action=action):
                await control.power(action)
                self.assertEqual(control.calls_for("power")[-1].applied, action)
        self.assertEqual(len(control.calls_for("power")), len(POWER_ACTIONS))

    async def test_unknown_power_verb_is_rejected(self) -> None:
        control = MockControlBackend()
        for bad in ("hibernate", "", "SUSPEND", 42):
            with self.subTest(action=repr(bad)):
                with self.assertRaises((ValueError, TypeError)):
                    await control.power(bad)  # type: ignore[arg-type]
                self.assertIsNotNone(control.last_call.error)

    async def test_device_specific_power_verbs_can_be_declared_unavailable(self) -> None:
        control = MockControlBackend(unsupported_power_actions={"suspend"})
        with self.assertRaises(ValueError):
            await control.power("suspend")
        await control.power("reboot")  # still fine
        self.assertEqual(control.calls_for("power")[-1].applied, "reboot")

    async def test_capability_gating(self) -> None:
        control = MockControlBackend(capabilities={"power"})
        self.assertEqual(control.capabilities(), {"power"})
        self.assertFalse(control.supports("brightness"))
        with self.assertRaises(ValueError):
            await control.set_brightness(50)
        with self.assertRaises(ValueError):
            await control.get_volume()
        await control.power("lock")
        self.assertIn("UnsupportedCapability", control.calls[0].error or "")

    async def test_journal_is_bounded_filterable_and_clearable(self) -> None:
        control = MockControlBackend(record_limit=3, record_reads=False)
        for value in (10, 20, 30, 40, 50):
            await control.set_brightness(value)
        self.assertEqual(len(control.calls), 3)
        self.assertEqual([call.applied for call in control.calls], [30, 40, 50])
        self.assertEqual(control.calls_for("get_brightness"), ())

        await control.get_brightness()
        self.assertEqual(control.calls_for("get_brightness"), (),
                         "record_reads=False keeps the journal to write actions")

        control.clear_calls()
        self.assertEqual(control.calls, ())
        self.assertIsNone(control.last_call)

    async def test_reads_are_recorded_by_default(self) -> None:
        control = MockControlBackend()
        await control.get_brightness()
        await control.get_volume()
        self.assertEqual([call.action for call in control.calls],
                         ["get_brightness", "get_volume"])

    async def test_journal_is_json_serialisable(self) -> None:
        control = MockControlBackend()
        await control.set_brightness(30)
        with self.assertRaises(TypeError):
            await control.set_brightness("nope")  # type: ignore[arg-type]
        payload = json.loads(json.dumps([call.to_dict() for call in control.calls]))
        self.assertEqual(payload[0]["applied"], 30)
        self.assertTrue(payload[1]["error"].startswith("TypeError"))
        self.assertEqual(payload[1]["args"]["value"], "nope")

    async def test_closed_backend_refuses_work(self) -> None:
        control = MockControlBackend()
        await control.close()
        with self.assertRaises(RuntimeError):
            await control.set_brightness(10)
        with self.assertRaises(RuntimeError):
            await control.get_volume()
        with self.assertRaises(RuntimeError):
            await control.power("reboot")

    def test_constructor_validates_initial_state(self) -> None:
        with self.assertRaises(TypeError):
            MockControlBackend(brightness="70")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            MockControlBackend(muted=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            MockControlBackend(capabilities={"brightness", "fan"})
        control = MockControlBackend(brightness=900, volume=-3)
        self.assertEqual((control.brightness, control.volume), (100, 0))


class TestMockNetBackend(unittest.IsolatedAsyncioTestCase):
    async def test_default_link(self) -> None:
        net = MockNetBackend()
        link = await net.wireless_link()
        self.assertIsInstance(link, WirelessLink)
        assert link is not None
        self.assertTrue(link.connected)
        self.assertEqual(link.ssid, "edesk-lab")
        self.assertEqual(link.rssi_dbm, -52)
        self.assertEqual(link.frequency_mhz, 5180.0)
        self.assertTrue(0.0 <= (link.quality_percent or 0.0) <= 100.0)
        self.assertIsNone(link.interface_name,
                          "no interface name may be invented by the backend")
        self.assertTrue(net.supports("wireless"))

    async def test_repeated_reads_are_stable(self) -> None:
        net = MockNetBackend()
        first = await net.wireless_link()
        second = await net.wireless_link()
        self.assertEqual(first.to_dict(), second.to_dict())

    async def test_link_is_configurable_at_runtime(self) -> None:
        net = MockNetBackend(ssid="bench", rssi_dbm=-70, interface_name="wlan-test")
        link = await net.wireless_link()
        assert link is not None
        self.assertEqual((link.ssid, link.rssi_dbm, link.interface_name),
                         ("bench", -70, "wlan-test"))

        net.set_link(ssid="roamed", rssi_dbm=-45, frequency_mhz=2437.0)
        link = await net.wireless_link()
        assert link is not None
        self.assertEqual((link.ssid, link.rssi_dbm, link.frequency_mhz),
                         ("roamed", -45, 2437.0))

    async def test_disconnected_link_hides_association_data(self) -> None:
        net = MockNetBackend()
        net.set_link(connected=False)
        link = await net.wireless_link()
        assert link is not None
        self.assertFalse(link.connected)
        self.assertIsNone(link.ssid)
        self.assertIsNone(link.rssi_dbm)
        self.assertIsNone(link.frequency_mhz)
        self.assertIsNone(link.quality_percent)

    async def test_missing_radio_degrades_to_none(self) -> None:
        net = MockNetBackend(has_radio=False)
        self.assertIsNone(await net.wireless_link())
        net.set_radio_present(True)
        self.assertIsNotNone(await net.wireless_link())

    async def test_capability_degradation(self) -> None:
        net = MockNetBackend(capabilities=set())
        self.assertEqual(net.capabilities(), set())
        self.assertFalse(net.supports("wireless"))
        self.assertIsNone(await net.wireless_link())
        with self.assertRaises(ValueError):
            MockNetBackend(capabilities={"wireless", "cellular"})

    async def test_quality_mapping(self) -> None:
        self.assertEqual(rssi_to_quality(-100), 0.0)
        self.assertEqual(rssi_to_quality(-30), 100.0)
        self.assertEqual(rssi_to_quality(-120), 0.0)
        self.assertEqual(rssi_to_quality(0), 100.0)
        self.assertLess(rssi_to_quality(-90), rssi_to_quality(-50))
        net = MockNetBackend(rssi_dbm=-65, quality_percent=42.0)
        link = await net.wireless_link()
        assert link is not None
        self.assertEqual(link.quality_percent, 42.0, "explicit quality wins")

    async def test_jitter_stays_in_bounds(self) -> None:
        net = MockNetBackend(rssi_dbm=-52, jitter_db=4.0, seed=3)
        seen = []
        for _ in range(40):
            link = await net.wireless_link()
            assert link is not None and link.rssi_dbm is not None
            seen.append(link.rssi_dbm)
        self.assertTrue(all(-56 <= value <= -48 for value in seen), seen)
        self.assertGreater(len(set(seen)), 1, "jitter should actually move")

    async def test_link_is_json_serialisable(self) -> None:
        net = MockNetBackend()
        payload = json.loads(json.dumps((await net.wireless_link()).to_dict()))
        self.assertEqual(payload["ssid"], "edesk-lab")

    async def test_closed_backend_raises(self) -> None:
        net = MockNetBackend()
        await net.close()
        with self.assertRaises(RuntimeError):
            await net.wireless_link()


if __name__ == "__main__":
    unittest.main()