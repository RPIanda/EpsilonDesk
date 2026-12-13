// node tests/js/liveness_vectors.test.mjs
// The front-end mirror must hit every shared vector the same as the back end.
// Node 24 auto-detects the ESM syntax in liveness.js even without a
// package.json `type` field, so a `.mjs` test can import the `.js` directly
// (verified against node v24.18); no build step, no npm, red line intact.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import assert from 'node:assert/strict';
import { advance, uiHint, THRESHOLDS } from '../../web/desk/js/liveness.js';

const here = dirname(fileURLToPath(import.meta.url));
const data = JSON.parse(readFileSync(join(here, '..', 'liveness_vectors.json'), 'utf8'));

// the shared thresholds block is the contract; the mirror must equal it.
assert.deepEqual(THRESHOLDS, data.thresholds);


let fails = 0;
for (const [i, v] of data.vectors.entries()) {
  const got = advance(v.state, v.signal, { socketOpen: v.socket_open, silence: Number(v.silence) });
  if (got.state !== v.expect_state || got.action !== v.expect_action) {
    fails++;
    console.error(`vector ${i} ${JSON.stringify(v)} -> got ${JSON.stringify(got)}`);
  }
}

// a few ui-hint checks to pin the derived display
assert.equal(uiHint('lost', { silence: 0 }), 'lost');
assert.equal(uiHint('frozen', { silence: 999 }), 'background');
assert.equal(uiHint('active', { silence: 15 }), 'alive');
assert.equal(uiHint('active', { silence: 31 }), 'missed');

if (fails) {
  console.error(`FAIL: ${fails} vector(s) diverged`);
  process.exit(1);
}
console.log(`OK: ${data.vectors.length} vectors match the front-end mirror`);
