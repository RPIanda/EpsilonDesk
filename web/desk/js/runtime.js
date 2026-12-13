/* Front-end runtime bus: mirrors the back-end RuntimeState, lets each pipeline
   register a strategy, and predicts locally so blur/focus react before a
   round-trip. The state machine itself lives in liveness.js (shared vectors). */
import {
  advance, uiHint, RuntimeState, LivenessSignal, SessionAction,
} from './liveness.js';

const strategies = new Set();
let state = RuntimeState.LOST;
let lastSignalAt = 0;
let serverState = null;

function now() { return performance.now() / 1000; }

function transition(next, prev) {
  state = next;
  for (const s of strategies) {
    try { s.onEnter(next, prev); }
    catch (err) { console.error('[runtime] strategy', s.name, err); }
  }
}

export function register(strategy) {
  strategies.add(strategy);
  strategy.onEnter(state, null);      // late subscriber sees current state
  return () => strategies.delete(strategy);
}

export function currentState() { return state; }
export function currentHint() { return uiHint(state, { silence: now() - lastSignalAt }); }

function feed(signal) {
  const t = now();
  const { state: next } = advance(state, signal, { socketOpen: true, silence: t - lastSignalAt });
  if (signal !== LivenessSignal.TICK) lastSignalAt = t;
  if (next !== state) transition(next, state);
}

/* local pre-freeze prediction. focus/hide/show/beat go through advance()
   because each of them changes state; BLUR does NOT (invariant 2 pins it as a
   liveness no-op, and the vectors lock advance(ACTIVE,BLUR)=ACTIVE). So blur
   takes a frontend-only optimistic path below. */
export const predictFocus = () => feed(LivenessSignal.FOCUS);
export const predictHide = () => feed(LivenessSignal.HIDE);
export const predictShow = () => feed(LivenessSignal.SHOW);
export const beatArrived = () => feed(LivenessSignal.BEAT);

/* Optimistic FROZEN on blur (review A): the OS freezes this JS long before a
   grace-tick (40s) would ever drive FROZEN through advance(), so to stop the
   pipelines *in time* we dispatch FROZEN straight to the strategies, bypassing
   advance(). This is the single sanctioned divergence from the authoritative
   machine: it only drives pipeline dispatch, never touches the socket, is
   corrected by the next focus/beat (which pin ACTIVE) or the server's state
   broadcast, and a mispredict merely pauses a pipeline a moment early.
   Guard: if we're already LOST (socket down), blur must NOT repaint FROZEN —
   otherwise a disconnected client shows "background" and masks the real LOST. */
export function predictBlur() {
  if (state === RuntimeState.LOST) return;   // disconnected: keep LOST, don't fake "background"
  if (state !== RuntimeState.FROZEN) transition(RuntimeState.FROZEN, state);
}

/* authoritative broadcast from the server wins over local prediction */
export function setServerState(nextState) {
  if (!Object.values(RuntimeState).includes(nextState)) return;
  serverState = nextState;
  if (nextState !== state) transition(nextState, state);
}

export function markConnected() { lastSignalAt = now(); feed(LivenessSignal.CONNECT); }
