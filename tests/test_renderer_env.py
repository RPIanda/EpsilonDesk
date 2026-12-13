"""Tests for the kiosk child: software-GL env and web-process crash accounting."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.renderer_webkitgtk import (  # noqa: E402
    EXIT_WEB_CRASH,
    PROBE_HANG_SECONDS,
    WEB_CRASH_STRIKE_LIMIT,
    _exit_message,
    prefer_cairo_under_software_gl,
    probe_stalled,
    record_probe_ack,
    record_web_process_crash,
)


class PreferCairoUnderSoftwareGlTests(unittest.TestCase):
    def test_sets_cairo_and_skia_cpu_when_gl_is_the_cpu_one(self):
        env = {'LIBGL_ALWAYS_SOFTWARE': '1'}
        self.assertTrue(prefer_cairo_under_software_gl(env))
        self.assertEqual(env['GSK_RENDERER'], 'cairo')
        self.assertEqual(env['WEBKIT_DISABLE_COMPOSITING_MODE'], '1')
        self.assertEqual(env['WEBKIT_SKIA_ENABLE_CPU_RENDERING'], '1')

    def test_leaves_an_explicit_renderer_alone_but_sets_skia_cpu(self):
        env = {'LIBGL_ALWAYS_SOFTWARE': '1', 'GSK_RENDERER': 'vulkan'}
        self.assertTrue(prefer_cairo_under_software_gl(env))
        self.assertEqual(env['GSK_RENDERER'], 'vulkan')
        self.assertEqual(env['WEBKIT_DISABLE_COMPOSITING_MODE'], '1')
        self.assertEqual(env['WEBKIT_SKIA_ENABLE_CPU_RENDERING'], '1')

    def test_respects_an_explicit_compositing_choice(self):
        env = {'LIBGL_ALWAYS_SOFTWARE': '1', 'WEBKIT_DISABLE_COMPOSITING_MODE': '0'}
        self.assertTrue(prefer_cairo_under_software_gl(env))
        self.assertEqual(env['WEBKIT_DISABLE_COMPOSITING_MODE'], '0')

    def test_does_not_touch_a_machine_with_real_gl(self):
        env = {'WAYLAND_DISPLAY': 'wayland-0'}
        self.assertFalse(prefer_cairo_under_software_gl(env))
        self.assertNotIn('GSK_RENDERER', env)
        self.assertNotIn('WEBKIT_DISABLE_COMPOSITING_MODE', env)
        self.assertNotIn('WEBKIT_SKIA_ENABLE_CPU_RENDERING', env)

    def test_only_the_exact_switch_counts(self):
        env = {'LIBGL_ALWAYS_SOFTWARE': '0'}
        self.assertFalse(prefer_cairo_under_software_gl(env))
        self.assertNotIn('GSK_RENDERER', env)


class RecordWebProcessCrashTests(unittest.TestCase):
    def test_first_strikes_reload_without_giving_up(self):
        state = {'retries': 0, 'crashes': 0, 'give_up': False}
        for expected in range(1, WEB_CRASH_STRIKE_LIMIT):
            count, gave_up = record_web_process_crash(state)
            self.assertEqual(count, expected)
            self.assertFalse(gave_up)
            self.assertFalse(state['give_up'])

    def test_the_nth_strike_flips_give_up(self):
        state = {'crashes': 0, 'give_up': False}
        for _ in range(WEB_CRASH_STRIKE_LIMIT - 1):
            _, gave_up = record_web_process_crash(state)
            self.assertFalse(gave_up)
        count, gave_up = record_web_process_crash(state)
        self.assertEqual(count, WEB_CRASH_STRIKE_LIMIT)
        self.assertTrue(gave_up)
        self.assertTrue(state['give_up'])

    def test_strikes_keep_climbing_past_the_limit(self):
        # Once we give up the child exits, but the helper must not crash or
        # reset the counter if a stray termination slips through first.
        state = {'crashes': WEB_CRASH_STRIKE_LIMIT, 'give_up': True}
        count, gave_up = record_web_process_crash(state)
        self.assertEqual(count, WEB_CRASH_STRIKE_LIMIT + 1)
        self.assertTrue(gave_up)

    def test_a_state_without_counters_starts_at_one(self):
        # The real child seeds both keys, but the helper is defensive: a bare
        # dict must still count the first crash rather than raise KeyError.
        state = {}
        count, gave_up = record_web_process_crash(state)
        self.assertEqual(count, 1)
        self.assertFalse(gave_up)


class WebCrashExitCodeTests(unittest.TestCase):
    def test_exit_web_crash_maps_to_an_actionable_message(self):
        message = _exit_message(EXIT_WEB_CRASH)
        self.assertIn('web process', message)
        self.assertNotIn(f'code {EXIT_WEB_CRASH}', message)

    def test_exit_web_crash_is_a_failure_for_the_supervisor(self):
        # systemd Restart=on-failure only restarts on a non-zero status, so the
        # give-up path must never return the success code.
        self.assertNotEqual(EXIT_WEB_CRASH, 0)


class ProbeHangTests(unittest.TestCase):
    def test_a_fresh_ack_is_not_stalled(self):
        state = {'last_probe_ack': 100.0}
        self.assertFalse(probe_stalled(state, 100.0 + PROBE_HANG_SECONDS - 0.1))

    def test_silence_past_the_timeout_counts_as_stalled(self):
        state = {'last_probe_ack': 100.0}
        self.assertTrue(probe_stalled(state, 100.0 + PROBE_HANG_SECONDS))

    def test_no_ack_yet_never_judges_a_hang(self):
        # The page may still be loading; silence before the first ack is
        # not evidence, or startup would reload itself every timeout.
        state = {'last_probe_ack': None}
        self.assertFalse(probe_stalled(state, 10_000.0))

    def test_a_new_ack_resets_the_clock(self):
        state = {}
        record_probe_ack(state, 50.0)
        self.assertTrue(probe_stalled(state, 50.0 + PROBE_HANG_SECONDS))
        record_probe_ack(state, 60.0)
        self.assertFalse(probe_stalled(state, 60.0 + PROBE_HANG_SECONDS - 0.1))


if __name__ == '__main__':
    unittest.main()
