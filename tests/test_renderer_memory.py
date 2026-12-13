"""Tests for the web-process memory governor in :mod:`edesk.backends.renderer_webkitgtk`."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.backends.renderer_webkitgtk import (  # noqa: E402
    WEB_MEMORY_CONSERVATIVE,
    WEB_MEMORY_LIMIT_MB,
    WEB_MEMORY_POLL_SECONDS,
    WEB_MEMORY_STRICT,
    _build_context,
    build_memory_pressure_settings,
)


class _Settings:
    '''Stand-in for WebKit.MemoryPressureSettings that records the dial.'''

    def __init__(self):
        self.calls = {}

    def set_memory_limit(self, value):
        self.calls['memory_limit'] = value

    def set_poll_interval(self, value):
        self.calls['poll_interval'] = value

    def set_conservative_threshold(self, value):
        self.calls['conservative'] = value

    def set_strict_threshold(self, value):
        self.calls['strict'] = value

    def set_kill_threshold(self, value):
        self.calls['kill'] = value


def _webkit_with_settings():
    class WebKit:
        MemoryPressureSettings = _Settings
    return WebKit


class BuildMemoryPressureSettingsTests(unittest.TestCase):
    def test_turns_the_dial_below_the_budget(self):
        settings = build_memory_pressure_settings(_webkit_with_settings())
        self.assertEqual(
            settings.calls,
            {
                'memory_limit': WEB_MEMORY_LIMIT_MB,
                'poll_interval': WEB_MEMORY_POLL_SECONDS,
                'conservative': WEB_MEMORY_CONSERVATIVE,
                'strict': WEB_MEMORY_STRICT,
            },
        )

    def test_never_arms_the_kill_line(self):
        '''A killed web process is the crash the user sees; the governor may only
        prune caches, so kill_threshold must stay at WebKit's own default (0).'''
        settings = build_memory_pressure_settings(_webkit_with_settings())
        self.assertNotIn('kill', settings.calls)

    def test_absent_api_degrades_to_none(self):
        class WebKit:
            pass

        self.assertIsNone(build_memory_pressure_settings(WebKit))

    def test_unconstructable_settings_degrade_to_none(self):
        class WebKit:
            class MemoryPressureSettings:
                def __init__(self):
                    raise TypeError('no such type in this build')

        self.assertIsNone(build_memory_pressure_settings(WebKit))

    def test_partial_setters_still_build(self):
        class Partial(_Settings):
            def set_strict_threshold(self, value):  # pragma: no cover - absent in old builds
                raise AttributeError('gone')

        class WebKit:
            MemoryPressureSettings = Partial

        settings = build_memory_pressure_settings(WebKit)
        self.assertEqual(settings.calls['memory_limit'], WEB_MEMORY_LIMIT_MB)


class _Context:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.sandbox = None

    @classmethod
    def new(cls):
        return cls()

    def set_sandbox_enabled(self, enabled):
        self.sandbox = enabled


class BuildContextTests(unittest.TestCase):
    def test_settings_ride_the_constructor(self):
        '''memory-pressure-settings is CONSTRUCT_ONLY: the only way in is the
        WebContext constructor, ahead of the first web process.'''
        created = []

        class Context(_Context):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                created.append(self)

        class WebKit:
            MemoryPressureSettings = _Settings
            WebContext = Context

        context = _build_context(WebKit, disable_sandbox=False)
        self.assertIs(context, created[0])
        self.assertIsInstance(context.kwargs['memory_pressure_settings'], _Settings)

    def test_falls_back_when_the_kwarg_is_not_accepted(self):
        class Context:
            def __init__(self, **kwargs):
                if 'memory_pressure_settings' in kwargs:
                    raise TypeError('unexpected keyword memory_pressure_settings')
                self.kwargs = kwargs
                self.sandbox = None

            @classmethod
            def new(cls):
                return cls.__new__(cls)

            def set_sandbox_enabled(self, enabled):
                self.sandbox = enabled

        class WebKit:
            MemoryPressureSettings = _Settings
            WebContext = Context

        self.assertIsInstance(_build_context(WebKit, disable_sandbox=False), Context)

    def test_no_settings_still_builds_plain_context(self):
        class WebKit:
            WebContext = _Context

        context = _build_context(WebKit, disable_sandbox=True)
        self.assertIsInstance(context, _Context)
        self.assertFalse(context.sandbox)


if __name__ == '__main__':
    unittest.main()
