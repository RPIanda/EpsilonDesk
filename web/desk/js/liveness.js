/* Domain mirror of edesk/liveness.py. Pure, no DOM, so `node` can import
   it and assert it against tests/liveness_vectors.json — the same table the
   back end is held to. Keep the string literals byte-identical to the Python
   enums; divergence is a bug the vectors will catch. */

export const RuntimeState = {
  ACTIVE: 'active', THROTTLED: 'throttled', FROZEN: 'frozen', LOST: 'lost',
};
export const LivenessSignal = {
  CONNECT: 'connect', BEAT: 'beat', BLUR: 'blur', FOCUS: 'focus',
  HIDE: 'hide', SHOW: 'show', SOCKET_CLOSE: 'socket_close', TICK: 'tick',
};
export const SessionAction = {
  RENEW: 'renew', HOLD: 'hold', STOP: 'stop', RECYCLE: 'recycle',
};
export const THRESHOLDS = { beat_interval: 10, missed: 30, grace: 40, recycle: 45 };

export function advance(state, signal, { socketOpen, silence }) {
  // Invariant 1: only a closed socket reaches LOST. Past the recycle ceiling
  // while parked in LOST, escalate to RECYCLE (recycle never fires from the
  // TICK branch below, since LOST implies a closed socket).
  if (!socketOpen || signal === LivenessSignal.SOCKET_CLOSE) {
    if (state === RuntimeState.LOST && silence >= THRESHOLDS.recycle) {
      return { state: RuntimeState.LOST, action: SessionAction.RECYCLE };
    }
    return { state: RuntimeState.LOST, action: SessionAction.STOP };
  }
  if (signal === LivenessSignal.CONNECT || signal === LivenessSignal.BEAT
      || signal === LivenessSignal.SHOW || signal === LivenessSignal.FOCUS) {
    return { state: RuntimeState.ACTIVE, action: SessionAction.RENEW };
  }
  if (signal === LivenessSignal.BLUR) {
    return { state, action: SessionAction.RENEW };
  }
  if (signal === LivenessSignal.HIDE) {
    return { state: RuntimeState.THROTTLED, action: SessionAction.RENEW };
  }
  if (signal === LivenessSignal.TICK) {
    if (state === RuntimeState.FROZEN) {
      return { state: RuntimeState.FROZEN, action: SessionAction.HOLD };
    }
    if (silence >= THRESHOLDS.grace) {
      return { state: RuntimeState.FROZEN, action: SessionAction.HOLD };
    }
    return { state, action: SessionAction.RENEW };
  }
  return { state, action: SessionAction.RENEW };
}

export function uiHint(state, { silence }) {
  if (state === RuntimeState.LOST) return 'lost';
  if (state === RuntimeState.FROZEN) return 'background';
  if (silence >= THRESHOLDS.missed) return 'missed';
  return 'alive';
}
