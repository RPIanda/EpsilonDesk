"""Domain: the authoritative liveness state machine and its session verdict.

Pure logic. No I/O, no clock read here (the caller feeds `silence`, seconds
since the last liveness-proving signal, from its own monotonic clock), no
framework. The front end mirrors these exact rules in web/desk/js/liveness.js;
both are pinned to tests/liveness_vectors.json.

Three invariants (from the design) are encoded structurally:
1. Only a closed socket opens the road to LOST/recycle. Every branch first
   checks socket_open; a beat with a dead socket still yields LOST.
2. beat/visibility/blur only *refine* state and renew; none can kill a live
   connection.
3. MISSED/LOST on screen are pure derivations (ui_hint), never cause a close.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    'LIVENESS_DEFAULTS',
    'LivenessSignal',
    'LivenessThresholds',
    'RuntimeState',
    'SessionAction',
    'Transition',
    'advance',
    'ui_hint',
]


class RuntimeState(str, Enum):
    ACTIVE = 'active'
    THROTTLED = 'throttled'
    FROZEN = 'frozen'
    LOST = 'lost'


class LivenessSignal(str, Enum):
    CONNECT = 'connect'        # socket freshly opened / hello seen
    BEAT = 'beat'              # a beat frame arrived
    BLUR = 'blur'              # attention{visible:true, focused:false}
    FOCUS = 'focus'            # attention{focused:true}
    HIDE = 'hide'              # attention{visible:false}
    SHOW = 'show'              # attention{visible:true}
    SOCKET_CLOSE = 'socket_close'
    TICK = 'tick'              # periodic clock pulse


class SessionAction(str, Enum):
    RENEW = 'renew'      # bump the session's recycle clock now
    HOLD = 'hold'        # keep renewing while the socket is open (frozen)
    STOP = 'stop'        # stop renewing; let the clock run toward recycle
    RECYCLE = 'recycle'  # silence past the ceiling -> validate() marks expired


@dataclass(frozen=True, slots=True)
class LivenessThresholds:
    beat_interval: float = 10.0
    missed: float = 30.0
    grace: float = 40.0
    recycle: float = 45.0

    def __post_init__(self) -> None:
        if not 0 < self.beat_interval < self.missed < self.grace <= self.recycle:
            raise ValueError('require 0 < beat_interval < missed < grace <= recycle')


LIVENESS_DEFAULTS = LivenessThresholds()


@dataclass(frozen=True, slots=True)
class Transition:
    state: RuntimeState
    action: SessionAction


def advance(
    state: RuntimeState,
    signal: LivenessSignal,
    *,
    socket_open: bool,
    silence: float,
    thresholds: LivenessThresholds | None = None,
) -> Transition:
    t = thresholds or LIVENESS_DEFAULTS

    # Invariant 1: a closed socket (or an explicit close) is the ONLY path to LOST.
    # Once parked in LOST past the recycle ceiling, escalate STOP->RECYCLE so the
    # sweeper lets validate() expire the session. (Recycle only ever fires from
    # here: LOST implies a closed socket, so the TICK branch below never sees it.)
    if (not socket_open) or signal is LivenessSignal.SOCKET_CLOSE:
        if state is RuntimeState.LOST and silence >= t.recycle:
            return Transition(RuntimeState.LOST, SessionAction.RECYCLE)
        return Transition(RuntimeState.LOST, SessionAction.STOP)

    # Any signal that *proves the client is running* pins us ACTIVE and renews.
    if signal in (
        LivenessSignal.CONNECT,
        LivenessSignal.BEAT,
        LivenessSignal.SHOW,
        LivenessSignal.FOCUS,
    ):
        return Transition(RuntimeState.ACTIVE, SessionAction.RENEW)

    # blur is an accelerator only: never changes liveness, keeps renewing.
    if signal is LivenessSignal.BLUR:
        return Transition(state, SessionAction.RENEW)

    # hidden-but-still-beating -> THROTTLED (JS alive, just backgrounded).
    if signal is LivenessSignal.HIDE:
        return Transition(RuntimeState.THROTTLED, SessionAction.RENEW)

    if signal is LivenessSignal.TICK:
        if state is RuntimeState.FROZEN:
            # socket open + already frozen: unbounded hold (批㊴ as a general rule).
            return Transition(RuntimeState.FROZEN, SessionAction.HOLD)
        # ACTIVE / THROTTLED: frames stopped past grace while socket open -> FROZEN.
        if silence >= t.grace:
            return Transition(RuntimeState.FROZEN, SessionAction.HOLD)
        return Transition(state, SessionAction.RENEW)

    # Unrecognised signal: stay put, keep the connection alive.
    return Transition(state, SessionAction.RENEW)


def ui_hint(
    state: RuntimeState,
    *,
    silence: float,
    thresholds: LivenessThresholds | None = None,
) -> str:
    t = thresholds or LIVENESS_DEFAULTS
    if state is RuntimeState.LOST:
        return 'lost'
    if state is RuntimeState.FROZEN:
        return 'background'
    if silence >= t.missed:
        return 'missed'
    return 'alive'
