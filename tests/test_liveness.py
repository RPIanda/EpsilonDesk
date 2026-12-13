'''Tests for edesk.liveness: the pure liveness state machine.

Two layers of assertion: hand-written edge cases, plus the shared
golden-vector file that the front-end mirror is held to as well.
'''
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / 'src'
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.liveness import (  # noqa: E402
    LIVENESS_DEFAULTS, LivenessSignal, LivenessThresholds, RuntimeState,
    SessionAction, advance, ui_hint,
)

VECTORS = json.loads(
    (Path(__file__).resolve().parent / 'liveness_vectors.json').read_text('utf-8')
)


class TestContract(unittest.TestCase):
    def test_defaults_match_vector_table(self) -> None:
        # the vectors' `thresholds` block is the shared contract; the domain
        # defaults must equal it or a one-sided retune silently diverges.
        th = VECTORS['thresholds']
        self.assertEqual(LIVENESS_DEFAULTS.beat_interval, th['beat_interval'])
        self.assertEqual(LIVENESS_DEFAULTS.missed, th['missed'])
        self.assertEqual(LIVENESS_DEFAULTS.grace, th['grace'])
        self.assertEqual(LIVENESS_DEFAULTS.recycle, th['recycle'])


class TestThresholds(unittest.TestCase):
    def test_default_chain(self) -> None:
        t = LivenessThresholds()
        self.assertLess(t.beat_interval, t.missed)
        self.assertLess(t.missed, t.grace)
        self.assertLessEqual(t.grace, t.recycle)

    def test_bad_chain_raises(self) -> None:
        with self.assertRaises(ValueError):
            LivenessThresholds(beat_interval=10, missed=40, grace=30, recycle=45)

    def test_invariant1_beat_cannot_resurrect_closed_socket(self) -> None:
        tr = advance(RuntimeState.ACTIVE, LivenessSignal.BEAT, socket_open=False, silence=0)
        self.assertEqual(tr.state, RuntimeState.LOST)
        self.assertEqual(tr.action, SessionAction.STOP)


class TestGoldenVectors(unittest.TestCase):
    def test_every_vector_matches(self) -> None:
        self.assertEqual(len(VECTORS['vectors']), 18)
        for i, v in enumerate(VECTORS['vectors']):
            tr = advance(
                RuntimeState(v['state']),
                LivenessSignal(v['signal']),
                socket_open=v['socket_open'],
                silence=float(v['silence']),
            )
            self.assertEqual(tr.state.value, v['expect_state'], f'vector {i}: {v}')
            self.assertEqual(tr.action.value, v['expect_action'], f'vector {i}: {v}')


class TestUiHint(unittest.TestCase):
    def test_lost_beats_all(self) -> None:
        self.assertEqual(ui_hint(RuntimeState.LOST, silence=0), 'lost')

    def test_frozen_is_background_not_lost(self) -> None:
        self.assertEqual(ui_hint(RuntimeState.FROZEN, silence=999), 'background')

    def test_active_within_missed_is_alive(self) -> None:
        self.assertEqual(ui_hint(RuntimeState.ACTIVE, silence=15), 'alive')

    def test_active_past_missed_is_missed(self) -> None:
        self.assertEqual(ui_hint(RuntimeState.ACTIVE, silence=31), 'missed')


if __name__ == '__main__':
    unittest.main()
