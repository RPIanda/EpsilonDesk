/* ============================================================================
   edesk · beat-worker.js — a throttle-resistant heartbeat ticker.

   Why this exists: the /ws `beat{seq}` is the ONLY thing that keeps the session
   alive server-side, and it used to live solely in a page setInterval. When
   Media was paused and the surface went idle, WebKit throttled the page's timer
   queue, the beats stopped, and the server declared `heartbeat LOST` at 40s —
   the whole desktop fell back to login. A dedicated worker's setInterval is not
   tied to the page's rendering activity, so it keeps ticking a beat through the
   freeze.

   It deliberately does NOT touch the WebSocket: the socket, the seq counter and
   the send all belong to conn.js (main-thread scope the worker cannot reach).
   The worker just rings the bell; the main thread answers by calling its beat.

   Classic worker, loaded same-origin by URL (see conn.js startBeatWorker), so
   it needs no build step and passes the CSP `default-src 'self'` fallback for
   worker-src.
   -------------------------------------------------------------------------- */

let timer = null;

self.onmessage = (event) => {
  const ms = event.data && event.data.ms;
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
  if (ms) {
    timer = setInterval(() => self.postMessage('beat'), ms);
  }
};
