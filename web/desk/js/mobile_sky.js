/* 星空壁纸：自原型抽取（程序化像素星空 + 星云 + 闪烁），手机/桌面共用。 */
const $ = (sel, root = document) => root.querySelector(sel);

  /* ---------------- starry sky (procedural pixel art) ---------------- */
  function mulberry32(a) {
    return function () {
      a |= 0; a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function hash2(ix, iy, seed) {
    let h = Math.imul(ix, 374761393) + Math.imul(iy, 668265263) + Math.imul(seed, 144665);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    h ^= h >>> 16;
    return (h >>> 0) / 4294967295;
  }
  function vnoise(x, y, seed) {
    const ix = Math.floor(x), iy = Math.floor(y);
    const fx = x - ix, fy = y - iy;
    const u = fx * fx * (3 - 2 * fx);
    const v = fy * fy * (3 - 2 * fy);
    const a = hash2(ix, iy, seed), b = hash2(ix + 1, iy, seed);
    const c = hash2(ix, iy + 1, seed), d = hash2(ix + 1, iy + 1, seed);
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
  }
  function fbm(x, y, seed, oct) {
    let v = 0, amp = 0.5, f = 1, tot = 0;
    for (let i = 0; i < oct; i++) {
      v += amp * vnoise(x * f, y * f, seed + i * 17);
      tot += amp; amp *= 0.5; f *= 2;
    }
    return v / tot;
  }

  const sky = (() => {
    const c1 = $('#sky');
    const c2 = $('#skyTwinkle');
    const desk = $('#desk') || (c1 && c1.parentElement);
    if (!c1 || !c2 || !desk) return { start() {} };
    const PIX = 3;
    const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
    const NEB = [
      null,
      [30, 36, 64], [40, 52, 94], [55, 78, 134], [76, 102, 172],
      [107, 114, 190], [156, 120, 188], [205, 140, 170], [242, 178, 176], [255, 224, 202]
    ];
    const RAMP = [0.15, 0.235, 0.32, 0.41, 0.50, 0.60, 0.70, 0.81, 0.92];
    const STAR_COLS = [
      [192, 202, 245], [192, 202, 245], [192, 202, 245],
      [122, 162, 247], [187, 154, 247], [125, 207, 255],
      [224, 175, 104], [247, 118, 142], [158, 206, 106]
    ];
    const CROSS = [
      [0.70, 0.76, 0, 3], [0.22, 0.83, 4, 2], [0.46, 0.90, 6, 3],
      [0.90, 0.54, 5, 2], [0.92, 0.88, 0, 2], [0.36, 0.72, 7, 2],
      [0.62, 0.965, 3, 2], [0.84, 0.72, 4, 2], [0.10, 0.94, 5, 2],
      [0.90, 0.30, 0, 2], [0.55, 0.80, 3, 2]
    ];
    let W = 0, H = 0;
    let twinkles = [];
    let rafId = 0;
    let lastTw = 0;
    const rnd = mulberry32(0xEDE5);
    const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    function nebulaValue(u, v) {
      const w1 = fbm(u * 2.6 + 1.7, v * 2.6 + 4.2, 7, 4);
      const w2 = fbm(u * 2.2 + 8.3, v * 2.2 + 1.1, 19, 4);
      const uu = u + (w1 - 0.5) * 0.55;
      const vv = v + (w2 - 0.5) * 0.55;
      const centerV = 0.62 + 0.15 * Math.sin(uu * 4.6 + 0.9) + 0.09 * Math.sin(uu * 9.0 + 2.2);
      const d = Math.abs(vv - centerV);
      let belt = Math.max(0, 1 - d / 0.30);
      belt = belt * belt * (3 - 2 * belt);
      const cloud = fbm(uu * 4.8 + 3.1, vv * 4.8 + 7.7, 53, 4);
      const field = fbm(u * 2.0 + 0.4, v * 2.0 + 5.6, 3, 3);
      const fine = fbm(u * 8.5, v * 7.0, 71, 3);
      return belt * (0.30 + 0.88 * cloud) + 0.26 * (cloud - 0.46) * field + 0.10 * (fine - 0.5);
    }

    function drawStatic() {
      const g = c1.getContext('2d');
      const img = g.createImageData(W, H);
      const data = img.data;
      for (let y = 0; y < H; y++) {
        const v = y / Math.max(1, H - 1);
        for (let x = 0; x < W; x++) {
          const u = x / Math.max(1, W - 1);
          let r = 15 + 10 * v + 3 * (1 - v);
          let gg = 16 + 10 * v + 3 * (1 - v);
          let b = 26 + 13 * v + 5 * (1 - v);
          const t = nebulaValue(u, v);
          const th = BAYER[((y & 3) << 2) | (x & 3)] / 16 - 0.5;
          const t2 = t + th * 0.095;
          let idx = 0;
          for (let k = 0; k < RAMP.length; k++) {
            if (t2 > RAMP[k]) idx = k + 1;
          }
          if (idx > 0) {
            const c = NEB[idx];
            r = c[0]; gg = c[1]; b = c[2];
          }
          const p = (y * W + x) * 4;
          data[p] = r; data[p + 1] = gg; data[p + 2] = b; data[p + 3] = 255;
        }
      }
      g.putImageData(img, 0, 0);

      const starCount = Math.round((W * H) / 62);
      for (let i = 0; i < starCount; i++) {
        const x = Math.floor(rnd() * W);
        const y = Math.floor(rnd() * H);
        const col = STAR_COLS[Math.floor(rnd() * STAR_COLS.length)];
        const a = 0.16 + rnd() * 0.62;
        g.fillStyle = 'rgba(' + col[0] + ',' + col[1] + ',' + col[2] + ',' + a.toFixed(2) + ')';
        const s = rnd() < 0.06 ? 2 : 1;
        g.fillRect(x, y, s, s);
      }
      for (let i = 0; i < 8; i++) {
        const x = Math.floor(rnd() * W);
        const y = Math.floor(rnd() * H);
        g.fillStyle = 'rgba(192,202,245,0.20)';
        g.fillRect(x, y, 1, 1);
        g.fillRect(x - 1, y, 1, 1);
        g.fillRect(x + 1, y, 1, 1);
        g.fillRect(x, y - 1, 1, 1);
        g.fillRect(x, y + 1, 1, 1);
      }
      for (const [cu, cv, ci, len] of CROSS) {
        const cx = Math.round(cu * (W - 1));
        const cy = Math.round(cv * (H - 1));
        const col = STAR_COLS[ci];
        g.fillStyle = 'rgba(' + col[0] + ',' + col[1] + ',' + col[2] + ',0.16)';
        g.fillRect(cx - 2, cy - 2, 5, 5);
        for (let k = 1; k <= len; k++) {
          const a = (1 - k / (len + 1)) * 0.85;
          g.fillStyle = 'rgba(' + col[0] + ',' + col[1] + ',' + col[2] + ',' + a.toFixed(2) + ')';
          g.fillRect(cx - k, cy, 1, 1);
          g.fillRect(cx + k, cy, 1, 1);
          g.fillRect(cx, cy - k, 1, 1);
          g.fillRect(cx, cy + k, 1, 1);
        }
        g.fillStyle = 'rgba(255,255,255,0.96)';
        g.fillRect(cx, cy, 1, 1);
        g.fillStyle = 'rgba(' + col[0] + ',' + col[1] + ',' + col[2] + ',0.9)';
        g.fillRect(cx - 1, cy, 1, 1);
        g.fillRect(cx + 1, cy, 1, 1);
        g.fillRect(cx, cy - 1, 1, 1);
        g.fillRect(cx, cy + 1, 1, 1);
      }
    }

    function makeTwinkles() {
      twinkles = [];
      for (let i = 0; i < 22; i++) {
        twinkles.push({
          x: Math.floor(rnd() * W),
          y: Math.floor(rnd() * H),
          c: STAR_COLS[Math.floor(rnd() * STAR_COLS.length)],
          ph: rnd() * Math.PI * 2,
          sp: 0.6 + rnd() * 1.5,
          cross: rnd() < 0.3
        });
      }
    }

    function drawTwinkle(ts) {
      const g = c2.getContext('2d');
      g.clearRect(0, 0, W, H);
      for (const s of twinkles) {
        const a = 0.14 + 0.55 * (0.5 + 0.5 * Math.sin(ts * 0.001 * s.sp + s.ph));
        const col = 'rgba(' + s.c[0] + ',' + s.c[1] + ',' + s.c[2] + ',' + a.toFixed(2) + ')';
        g.fillStyle = col;
        if (s.cross) {
          g.fillRect(s.x - 1, s.y, 1, 1);
          g.fillRect(s.x + 1, s.y, 1, 1);
          g.fillRect(s.x, s.y - 1, 1, 1);
          g.fillRect(s.x, s.y + 1, 1, 1);
        }
        g.fillRect(s.x, s.y, 1, 1);
        g.fillStyle = 'rgba(232,236,255,' + (a * 0.9).toFixed(2) + ')';
        g.fillRect(s.x, s.y, 1, 1);
      }
    }

    function loop(ts) {
      rafId = requestAnimationFrame(loop);
      if (ts - lastTw < 110) return;
      lastTw = ts;
      drawTwinkle(ts);
    }

    function resize() {
      const rect = desk.getBoundingClientRect();
      const w = Math.max(80, Math.round(rect.width / PIX));
      const h = Math.max(80, Math.round(rect.height / PIX));
      if (w === W && h === H) return;
      W = w; H = h;
      c1.width = W; c1.height = H;
      c2.width = W; c2.height = H;
      drawStatic();
      makeTwinkles();
      if (reduced) drawTwinkle(0);
    }

    function start() {
      resize();
      if (!reduced) {
        cancelAnimationFrame(rafId);
        rafId = requestAnimationFrame(loop);
      }
      if (window.ResizeObserver) {
        new ResizeObserver(resize).observe(desk);
      }
      window.addEventListener('resize', resize);
    }

    return { start };
  })();
  sky.start();
