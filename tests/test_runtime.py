'''RuntimeController contract: signal in -> transition + renew decision out.

No sockets, no session store: the controller is driven by an injected clock and
its own silence accounting, so the freeze-hold path is unit-testable.
'''
from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / 'src'
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.liveness import LivenessSignal, RuntimeState, SessionAction  # noqa: E402
from edesk.runtime import RuntimeController  # noqa: E402


class TestController(unittest.TestCase):
    def test_connect_opens_active(self) -> None:
        c = RuntimeController()
        tr = c.feed(LivenessSignal.CONNECT, now=0.0)
        self.assertEqual(c.state, RuntimeState.ACTIVE)
        self.assertTrue(c.should_renew(tr.action))

    def test_frames_stop_past_grace_freezes_and_holds(self) -> None:
        c = RuntimeController()
        c.feed(LivenessSignal.CONNECT, now=0.0)
        c.feed(LivenessSignal.BEAT, now=1.0)          # last valid signal at 1s
        tr = c.tick(now=42.0)                          # silence 41 >= grace
        self.assertEqual(tr.state, RuntimeState.FROZEN)
        self.assertEqual(tr.action, SessionAction.HOLD)
        self.assertTrue(c.should_renew(tr.action))

    def test_beat_while_frozen_recovers_active(self) -> None:
        c = RuntimeController()
        c.feed(LivenessSignal.CONNECT, now=0.0)
        c.feed(LivenessSignal.BEAT, now=1.0)
        c.tick(now=42.0)                               # -> FROZEN
        tr = c.feed(LivenessSignal.BEAT, now=43.0)
        self.assertEqual(c.state, RuntimeState.ACTIVE)
        self.assertEqual(tr.action, SessionAction.RENEW)

    def test_socket_close_stops_renew(self) -> None:
        c = RuntimeController()
        c.feed(LivenessSignal.CONNECT, now=0.0)
        tr = c.feed(LivenessSignal.SOCKET_CLOSE, now=5.0, socket_open=False)
        self.assertEqual(c.state, RuntimeState.LOST)
        self.assertFalse(c.should_renew(tr.action))

    def test_recycle_after_ceiling_silence_in_lost(self) -> None:
        c = RuntimeController()
        c.feed(LivenessSignal.CONNECT, now=0.0)
        c.feed(LivenessSignal.SOCKET_CLOSE, now=5.0, socket_open=False)
        tr = c.tick(now=51.0)                          # silence since last signal 46 >= 45
        self.assertEqual(tr.action, SessionAction.RECYCLE)

    def test_ui_derives_background_while_frozen(self) -> None:
        c = RuntimeController()
        c.feed(LivenessSignal.CONNECT, now=0.0)
        c.feed(LivenessSignal.BEAT, now=1.0)
        c.tick(now=42.0)
        self.assertEqual(c.ui(now=42.0), 'background')


if __name__ == '__main__':
    unittest.main()
