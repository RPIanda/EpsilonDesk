// node tests/js/runtime_bus.test.mjs
// Guards the review-A fix: blur must dispatch FROZEN to strategies even though
// advance() deliberately treats BLUR as a liveness no-op. Regression net for
// "predictBlur silently became a no-op".
import assert from 'node:assert/strict';
import {
  register, predictBlur, predictFocus, beatArrived, setServerState, currentState,
} from '../../web/desk/js/runtime.js';

const seen = [];
const sub = register({ name: 'probe', onEnter: (s) => seen.push(s) });

predictFocus();                       // advance path pins ACTIVE
seen.length = 0;
predictBlur();                        // optimistic: frozen WITHOUT advance()
assert.equal(currentState(), 'frozen');
assert.deepEqual(seen, ['frozen']);

predictFocus();                       // focus reconciles back to active
assert.equal(currentState(), 'active');

beatArrived();                        // beat pins active again (no throw)
assert.equal(currentState(), 'active');

setServerState('throttled');          // server broadcast overrides local view
assert.equal(currentState(), 'throttled');

setServerState('lost');               // socket down -> local mirror is LOST
predictBlur();                         // blur while disconnected must NOT fake "background"
assert.equal(currentState(), 'lost'); // guards the LOST early-return in predictBlur

sub();
console.log('OK: runtime bus optimistic-blur dispatch verified');
