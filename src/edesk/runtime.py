"""Service layer: turn liveness signals into session commands.

RuntimeController owns one authoritative state machine (from the domain) for a
single connection. It never touches a socket or a store; callers feed it
signals with their own monotonic clock and an explicit `socket_open` boolean
(ws passes `not ws.closed`), then act on the returned SessionAction. There is
no LivenessProof class family: the domain's signal vocabulary already unions
every evidence source, so a wrapper object would be a second source of truth
that nothing wires up (see the design plan's review B).
"""
from __future__ import annotations

from .liveness import (
    LIVENESS_DEFAULTS,
    LivenessSignal,
    LivenessThresholds,
    RuntimeState,
    SessionAction,
    Transition,
    advance,
    ui_hint,
)

__all__ = ['RuntimeController']


class RuntimeController:
    def __init__(self, thresholds: LivenessThresholds = LIVENESS_DEFAULTS) -> None:
        self._thresholds = thresholds
        self._state = RuntimeState.LOST  # nothing connected yet
        self._last_signal_at: float | None = None
        self._socket_open = True

    @property
    def state(self) -> RuntimeState:
        return self._state

    def _silence(self, now: float) -> float:
        if self._last_signal_at is None:
            return 0.0
        return now - self._last_signal_at

    def feed(
        self,
        signal: LivenessSignal,
        *,
        now: float,
        socket_open: bool | None = None,
    ) -> Transition:
        if socket_open is not None:
            self._socket_open = socket_open
        tr = advance(
            self._state,
            signal,
            socket_open=self._socket_open,
            silence=self._silence(now),
            thresholds=self._thresholds,
        )
        self._state = tr.state
        # A signal that proves the client is running resets the silence clock.
        if signal is not LivenessSignal.TICK:
            self._last_signal_at = now
        if tr.state is RuntimeState.LOST and self._last_signal_at is None:
            self._last_signal_at = now
        return tr

    def tick(self, *, now: float) -> Transition:
        return self.feed(LivenessSignal.TICK, now=now)

    def ui(self, *, now: float) -> str:
        return ui_hint(self._state, silence=self._silence(now), thresholds=self._thresholds)

    @staticmethod
    def should_renew(action: SessionAction) -> bool:
        return action in (SessionAction.RENEW, SessionAction.HOLD)
