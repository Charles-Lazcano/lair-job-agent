/* The Lair: HD 2D side-view cave (640x360 internal, integer-scaled, pixelated).
   Everything is drawn in code at startup (rock with cellular facets + ordered dithering, bridge, computer,
   character sprite sheets) and cached on offscreen canvases. Per frame: parallax layers, animated water,
   particles, and a Canvas 2D lighting pass (dark ambient with light holes + additive glows + light shafts).
   Exposes window.Cave with the same API the computer UI uses. ?debug shows layer bounds and FPS. */
(() => {
  const W = 640, H = 360, PAD = 56;
  const LW = W + PAD * 2;
  const DEBUG = new URLSearchParams(location.search).has('debug');
  const view = document.getElementById('cave');
  const vctx = view.getContext('2d');
  view.width = W; view.height = H; vctx.imageSmoothingEnabled = false;
  const S = mk(W, H), sctx = S.getContext('2d');                       // scene canvas (pre-zoom)
  const LIGHT = mk(W, H), lctx = LIGHT.getContext('2d');               // lighting overlay

  // ---------------- utils ----------------
  function mk(w, h) { const c = document.createElement('canvas'); c.width = w; c.height = h; return c; }
  function mulberry(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
  const rand = mulberry(20261129);
  const hash = (x, y) => { let h = (x | 0) * 374761393 + (y | 0) * 668265263; h = Math.imul(h ^ (h >>> 13), 1274126177); return ((h ^ (h >>> 16)) >>> 0) / 4294967295; };
  function vnoise(x, y) {
    const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi, u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
    const a = hash(xi, yi), b = hash(xi + 1, yi), c = hash(xi, yi + 1), d = hash(xi + 1, yi + 1);
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
  }
  const fbm = (x, y, o = 4) => { let s = 0, a = 0.5, f = 1, n = 0; for (let i = 0; i < o; i++) { s += a * vnoise(x * f, y * f); n += a; a *= 0.5; f *= 2.03; } return s / n; };
  function worley(x, y, cell) {
    const cx = Math.floor(x / cell), cy = Math.floor(y / cell);
    let f1 = 1e9, f2 = 1e9, px = 0, py = 0, id = 0;
    for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) {
      const gx = cx + i, gy = cy + j, fx = (gx + hash(gx, gy * 3 + 1)) * cell, fy = (gy + hash(gx * 7 + 2, gy)) * cell;
      const d = Math.hypot(x - fx, y - fy);
      if (d < f1) { f2 = f1; f1 = d; px = fx; py = fy; id = gx * 131 + gy * 7919; } else if (d < f2) f2 = d;
    }
    return { f1, f2, px, py, id };
  }
  const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5].map(v => v / 16 - 0.47);
  const rgb = h => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
  const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
  const lerp = (a, b, t) => a + (b - a) * t;

  // ---------------- palette (hue-shifted ramps: shadows lean blue/purple, lights lean teal) ----------------
  const ROCK = ['#05070d', '#090d19', '#0f1526', '#151e34', '#1b2a40', '#24384f', '#2f4a61', '#3e6072', '#55808a'];
  const ROCK_WARM = ['#07070d', '#0f0d17', '#1a1520', '#272029', '#352b30', '#4a3a38', '#5f4b40', '#7a6048'];
  const FAR = ['#04060b', '#070b15', '#0b111f', '#10182a', '#152137', '#1b2a42'];
  const IRON = ['#141113', '#1f1a1b', '#2c2524', '#3d332f', '#55463d', '#76604e', '#9a7a5c'];
  const CRYSTAL = ['#0b3b3c', '#117068', '#1fa596', '#4fe3d1', '#b8fff4'];
  const LEAF = ['#0f2420', '#183a2c', '#24553a', '#3a7444', '#5a9450', '#86b45c'];
  const TEAL = '#4fe3d1', AMBER = '#ffb347';

  // ---------------- procedural painting helpers ----------------
  function mask(w, h, draw) { const c = mk(w, h), g = c.getContext('2d'); g.fillStyle = '#fff'; draw(g); return c; }
  // cellular-faceted rock with dithering; light from upper-left, rim highlight on top edges, fade with depth
  function texturize(maskCanvas, ramp, o = {}) {
    const { cell = 22, light = [-0.55, -0.83], base = 0.48, contrast = 1.15, depthFade = 0.25, ox = 0, oy = 0, rim = 0.3, cracks = 0.12, noise = 0.34, stretch = 2.6 } = o;
    const w = maskCanvas.width, h = maskCanvas.height, md = maskCanvas.getContext('2d').getImageData(0, 0, w, h).data;
    const out = mk(w, h), g = out.getContext('2d'), img = g.createImageData(w, h), d = img.data, cols = ramp.map(rgb), n = ramp.length;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4; if (md[i + 3] < 100) continue;
      // cells stretched horizontally -> layered ledges/strata instead of cobblestones; edges warped by noise
      const wx = x + ox + (fbm(x * 0.05, y * 0.05, 2) - 0.5) * 10, wy = (y + oy) * stretch, c = worley(wx, wy, cell);
      let v = base + (hash(c.id, 7) - 0.5) * 0.34;
      const lx = (wx - c.px) / cell, ly = (wy - c.py) / cell;
      v += -(lx * light[0] + ly * light[1]) * 0.36 * contrast;                     // facet bevel
      if (ly < -0.25) v += 0.12;                                                   // lit top face of each ledge
      if (ly > 0.45) v -= 0.14;                                                    // shadowed underside
      const gap = c.f2 - c.f1;
      if (gap < 1.4 && hash(c.id, 3) < 0.7) v -= cracks;                          // some cracks, not every seam
      v += (fbm(wx * 0.08, wy * 0.04, 3) - 0.5) * noise;
      if (y > 1 && md[i - w * 8 + 3] < 100) v += rim;                            // top rim
      if (y < h - 2 && md[i + w * 8 + 3] < 100) v -= 0.18;                       // underside
      if (x > 1 && md[i - 8 + 3] < 100) v += rim * 0.5;                          // left rim (light side)
      v -= (y / h) * depthFade;
      v += BAYER[(y & 3) * 4 + (x & 3)] * 0.16;
      const k = cols[clamp(Math.round(v * (n - 1)), 0, n - 1)];
      d[i] = k[0]; d[i + 1] = k[1]; d[i + 2] = k[2]; d[i + 3] = 255;
    }
    g.putImageData(img, 0, 0);
    return out;
  }
  // jagged polygon edge helper: returns points along a line with noise displacement
  function jag(x0, y0, x1, y1, step, amp, seed = 1) {
    const pts = [], n = Math.max(2, Math.round(Math.hypot(x1 - x0, y1 - y0) / step));
    const nx = -(y1 - y0), ny = x1 - x0, nl = Math.hypot(nx, ny) || 1;
    for (let i = 0; i <= n; i++) {
      const t = i / n, off = (fbm(t * n * 0.35 + seed * 9.1, seed, 3) - 0.5) * 2 * amp;
      pts.push([lerp(x0, x1, t) + nx / nl * off, lerp(y0, y1, t) + ny / nl * off]);
    }
    return pts;
  }
  function poly(g, pts) { g.beginPath(); pts.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.closePath(); g.fill(); }
  function stalactite(g, x, y, w, len, seed) {
    g.beginPath(); g.moveTo(x - w / 2, y);
    const steps = 7;
    for (let i = 1; i <= steps; i++) { const t = i / steps, ww = (1 - t) ** 1.25 * w / 2; g.lineTo(x - ww + (hash(seed, i) - 0.5) * 2, y + len * t); }
    for (let i = steps; i >= 0; i--) { const t = i / steps, ww = (1 - t) ** 1.25 * w / 2; g.lineTo(x + ww + (hash(seed + 5, i) - 0.5) * 2, y + len * t); }
    g.closePath(); g.fill();
  }
  function dither(g, x, y, w, h, c1, c2, mix) {   // ordered-dither blend of two colors over a rect
    for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
      const t = typeof mix === 'function' ? mix(i, j) : mix;
      g.fillStyle = (t + BAYER[((y + j) & 3) * 4 + ((x + i) & 3)] > 0.5) ? c2 : c1; g.fillRect(x + i, y + j, 1, 1);
    }
  }
  function crystal(g, x, y, s, seed) {   // faceted crystal cluster
    const r = mulberry(seed);
    for (let k = 0; k < 4 + (r() * 3 | 0); k++) {
      const a = -Math.PI / 2 + (r() - 0.5) * 1.3, len = s * (0.6 + r() * 0.8), wd = s * (0.18 + r() * 0.12);
      const bx = x + (r() - 0.5) * s * 0.8, by = y, tx = bx + Math.cos(a) * len, ty = by + Math.sin(a) * len;
      const px = Math.cos(a + Math.PI / 2) * wd, py = Math.sin(a + Math.PI / 2) * wd;
      g.fillStyle = CRYSTAL[1]; poly(g, [[bx - px, by - py], [tx, ty], [bx + px, by + py]]);
      g.fillStyle = CRYSTAL[2]; poly(g, [[bx, by], [tx, ty], [bx + px, by + py]]);
      g.fillStyle = CRYSTAL[3]; poly(g, [[bx + px * 0.3, by + py * 0.3], [tx, ty], [bx + px * 0.7, by + py * 0.7]]);
      g.fillStyle = CRYSTAL[4]; g.fillRect(Math.round(tx), Math.round(ty), 1, 1);
    }
  }
  function vine(g, x, y, len, seed) {
    const r = mulberry(seed); let cx = x;
    for (let i = 0; i < len; i++) {
      cx += Math.sin(i * 0.35 + seed) * 0.4;
      g.fillStyle = LEAF[1]; g.fillRect(Math.round(cx), y + i, 1, 1);
      if (i % 3 === 0) { const side = r() < 0.5 ? -1 : 1; g.fillStyle = LEAF[2 + (r() * 3 | 0)]; g.fillRect(Math.round(cx) + side, y + i, 2, 1); g.fillStyle = LEAF[3]; g.fillRect(Math.round(cx) + side * 2, y + i - 1, 1, 1); }
    }
  }
  function fern(g, x, y, s, seed) {
    const r = mulberry(seed);
    for (let k = 0; k < 6; k++) {
      const a = -Math.PI / 2 + (k - 2.5) * 0.38 + (r() - 0.5) * 0.2, len = s * (0.6 + r() * 0.5);
      for (let i = 0; i < len; i++) {
        const t = i / len, px = x + Math.cos(a) * i + Math.cos(a) * t * t * 3, py = y + Math.sin(a) * i + t * t * len * 0.35;
        g.fillStyle = LEAF[clamp(4 - (t * 3 | 0), 1, 5)]; g.fillRect(Math.round(px), Math.round(py), 1, 1);
        if (i % 2 === 0 && t > 0.15) { g.fillStyle = LEAF[3]; g.fillRect(Math.round(px + Math.cos(a + 1.4) * 2), Math.round(py + Math.sin(a + 1.4) * 2), 1, 1); g.fillRect(Math.round(px + Math.cos(a - 1.4) * 2), Math.round(py + Math.sin(a - 1.4) * 2), 1, 1); }
      }
    }
  }

  // ---------------- tiny 3x5 pixel font for the screens ----------------
  const FONT = {
    '0': '111101101101111', '1': '010110010010111', '2': '111001111100111', '3': '111001111001111', '4': '101101111001001',
    '5': '111100111001111', '6': '111100111101111', '7': '111001010010010', '8': '111101111101111', '9': '111101111001111',
    A: '010101111101101', B: '110101110101110', C: '011100100100011', D: '110101101101110', E: '111100110100111',
    F: '111100110100100', G: '011100101101011', H: '101101111101101', I: '111010010010111', J: '001001001101010',
    K: '101101110101101', L: '100100100100111', M: '101111111101101', N: '110101101101101', O: '010101101101010',
    P: '110101110100100', Q: '010101101110011', R: '110101110101101', S: '011100010001110', T: '111010010010010',
    U: '101101101101111', V: '101101101101010', W: '101101111111101', X: '101101010101101', Y: '101101010010010',
    Z: '111001010100111', ':': '000010000010000', '$': '011110010011110', '.': '000000000000010', '/': '001001010100100',
    '-': '000000111000000', '%': '101001010100101', '!': '010010010000010', '>': '100010001010100', ',': '000000000010100', ' ': '000000000000000',
  };
  function text(g, s, x, y, color) {
    g.fillStyle = color;
    [...String(s).toUpperCase()].forEach((ch, k) => {
      const f = FONT[ch] || FONT[' '];
      for (let j = 0; j < 5; j++) for (let i = 0; i < 3; i++) if (f[j * 3 + i] === '1') g.fillRect(x + k * 4 + i, y + j, 1, 1);
    });
  }

  // ---------------- scene geometry (main-plane coordinates, 0..640) ----------------
  const DECK = 216, BRIDGE_END = 436, PLAT_X = 428;
  const LAMPS = [44, 152, 262, 372];
  const SCREEN = { x: 498, y: 120, w: 86, h: 50 };                     // center monitor
  const SIDE_SCREENS = [[458, 126, 34, 24], [462, 154, 32, 22], [588, 126, 34, 24], [590, 154, 32, 22]];
  const CHAIR_X = 541, DESK_Y = 186;
  const HANG_LANTERN = { x: 616, y: 100 };
  const FALL = { x: 104, w: 26, top: 30, bottom: 300 };                // waterfall (mid layer coords)

  // ---------------- build layers ----------------
  const L = {};
  function buildFar() {
    const c = mk(LW, H), g = c.getContext('2d');
    g.fillStyle = FAR[0]; g.fillRect(0, 0, LW, H);
    const m = mask(LW, H, g2 => {
      for (let i = 0; i < 9; i++) {                       // distant columns and stalagmites
        const x = 30 + i * 85 + hash(i, 3) * 40, w = 40 + hash(i, 4) * 50, top = 40 + hash(i, 5) * 80;
        poly(g2, [[x - w, H], ...jag(x - w * 0.5, H * 0.75, x - w * 0.2, top, 10, 6, i), [x + w * 0.15, top - 10], ...jag(x + w * 0.25, top, x + w * 0.55, H * 0.75, 10, 6, i + 50), [x + w, H]]);
      }
      g2.fillRect(0, 0, LW, 34);
      for (let i = 0; i < 40; i++) stalactite(g2, i * 19 + hash(i, 9) * 12, 30, 8 + hash(i, 10) * 14, 20 + hash(i, 11) * 55, i);
    });
    g.drawImage(texturize(m, FAR, { cell: 26, base: 0.62, rim: 0.2, depthFade: 0.45, cracks: 0.12 }), 0, 0);
    g.fillStyle = 'rgba(22,48,70,.32)'; g.fillRect(0, 0, LW, H);  // atmospheric haze
    const hz = g.createRadialGradient(PAD + 330, 150, 10, PAD + 330, 150, 260);     // cooler, brighter depth near the shafts
    hz.addColorStop(0, 'rgba(60,130,150,.35)'); hz.addColorStop(1, 'rgba(60,130,150,0)'); g.fillStyle = hz; g.fillRect(0, 0, LW, H);
    return c;
  }
  function buildMid() {
    const c = mk(LW, H), g = c.getContext('2d');
    const ox = PAD;   // draw in 0..640 coords + PAD
    const m = mask(LW, H, g2 => {
      g2.translate(ox, 0);
      // left wall + waterfall cliff
      poly(g2, [[-PAD, 0], [150, 0], ...jag(150, 0, 165, 70, 9, 5, 2), ...jag(165, 70, 140, 150, 9, 6, 3), ...jag(140, 150, 175, 250, 9, 7, 4), ...jag(175, 250, 150, 310, 9, 5, 5), [150, H], [-PAD, H]]);
      // ceiling band with crack for the light shafts
      poly(g2, [[-PAD, 0], [LW, 0], [LW, 30], ...jag(W + PAD, 34, 360, 26, 10, 6, 7), [362, 10], [300, 12], ...jag(298, 28, 150, 38, 10, 6, 8)]);
      for (let i = 0; i < 22; i++) { const x = 160 + i * 21 + hash(i, 21) * 10; if (x > 296 && x < 366) continue; stalactite(g2, x, 26, 10 + hash(i, 22) * 16, 18 + hash(i, 23) * 60, i + 100); }
      // alcove back wall behind the computer
      poly(g2, [[PLAT_X + 6, H], ...jag(PLAT_X + 6, 236, 452, 140, 10, 6, 11), ...jag(452, 140, 470, 70, 10, 5, 12), [W + PAD, 50], [W + PAD, H]]);
      // rock ledge under the waterfall pool
      poly(g2, [[-PAD, 318], ...jag(-PAD, 318, 230, 326, 12, 4, 13), [250, H], [-PAD, H]]);
    });
    g.drawImage(texturize(m, ROCK, { cell: 21, base: 0.42, depthFade: 0.3 }), 0, 0);
    g.translate(ox, 0);
    // mineral veins that catch teal light
    for (let i = 0; i < 26; i++) {
      let x = 20 + hash(i, 31) * 600, y = 60 + hash(i, 32) * 220;
      if (x > 180 && x < PLAT_X) continue;
      g.fillStyle = i % 3 ? '#1b5a5a' : '#2a8f86';
      for (let k = 0; k < 10 + hash(i, 33) * 16; k++) { g.fillRect(Math.round(x), Math.round(y), 1, 1); x += 1; y += (hash(i, k) - 0.5) * 2.4; }
    }
    crystal(g, 62, 150, 16, 5); crystal(g, 30, 236, 12, 6); crystal(g, 168, 116, 11, 7); crystal(g, 476, 80, 10, 8);
    vine(g, 150, 30, 46, 3); vine(g, 158, 34, 30, 4); vine(g, 470, 60, 40, 5);
    return c;
  }
  function buildMain() {
    const c = mk(LW, H), g = c.getContext('2d');
    g.translate(PAD, 0);
    // platform rock + alcove overhang
    const m = mask(LW, H, g2 => {
      g2.translate(PAD, 0);
      poly(g2, [[PLAT_X, DECK - 2], [W + PAD, DECK - 4], [W + PAD, H], [404, H], ...jag(404, H, 418, 300, 9, 6, 21), ...jag(418, 300, PLAT_X, DECK + 4, 9, 5, 22)]);
      poly(g2, [[454, 0], [W + PAD, 0], [W + PAD, 92], ...jag(W + PAD, 92, 560, 78, 9, 7, 23), ...jag(560, 78, 470, 60, 9, 7, 24), [452, 30]]);
      for (let i = 0; i < 9; i++) stalactite(g2, 480 + i * 22 + hash(i, 41) * 10, 66 + hash(i, 43) * 10, 8 + hash(i, 42) * 10, 10 + hash(i, 44) * 26, i + 200);
    });
    g.drawImage(texturize(m, ROCK, { cell: 18, base: 0.46, depthFade: 0.32, ox: 3, oy: 5 }), -PAD, 0);
    // platform floor: worn stone slabs
    for (let x = PLAT_X; x < W + PAD; x += 14) {
      const w = 13, y = DECK - 3;
      g.fillStyle = '#26324a'; g.fillRect(x, y, w, 5); g.fillStyle = '#35445e'; g.fillRect(x, y, w, 1); g.fillStyle = '#121a2a'; g.fillRect(x + w, y, 1, 5);
      if (hash(x, 3) < 0.4) { g.fillStyle = '#18213a'; g.fillRect(x + 3 + (hash(x, 4) * 6 | 0), y + 2, 3, 1); }
    }
    // cables running down into the chasm
    g.lineCap = 'round';
    [[606, DECK, 572, H + 10, 4, '#14161d'], [614, DECK, 600, H + 10, 3, '#1a1c25'], [598, DECK, 548, H + 10, 3, '#101219'], [622, DECK, 630, H + 10, 4, '#161820']].forEach(([x0, y0, x1, y1, lw, col], k) => {
      g.strokeStyle = col; g.lineWidth = lw; g.beginPath(); g.moveTo(x0, y0); g.bezierCurveTo(x0 - 30 + k * 6, y0 + 50, x1 + 20, y1 - 70, x1, y1); g.stroke();
      g.strokeStyle = '#2b3140'; g.lineWidth = 1; g.beginPath(); g.moveTo(x0 - 1, y0); g.bezierCurveTo(x0 - 31 + k * 6, y0 + 50, x1 + 19, y1 - 70, x1 - 1, y1); g.stroke();
    });
    [[588, 268], [604, 302]].forEach(([x, y]) => { g.fillStyle = '#20242e'; g.fillRect(x - 4, y - 3, 9, 7); g.fillStyle = '#3a4152'; g.fillRect(x - 4, y - 3, 9, 1); });
    // ferns + crystals on the platform rock
    fern(g, 438, 236, 14, 9); fern(g, 624, 252, 16, 10); fern(g, 470, 214, 10, 11); crystal(g, 452, 312, 13, 12); crystal(g, 612, 334, 10, 13);
    vine(g, 520, 80, 30, 14); vine(g, 566, 84, 22, 15); vine(g, 600, 90, 14, 16);

    // ---- bridge ----
    const iron = (x, y, w, h, light = true) => {
      g.fillStyle = IRON[2]; g.fillRect(x, y, w, h);
      if (light) { g.fillStyle = IRON[4]; g.fillRect(x, y, w, 1); g.fillStyle = IRON[3]; g.fillRect(x, y, 1, h); }
      g.fillStyle = IRON[1]; g.fillRect(x, y + h - 1, w, 1);
    };
    // arches + pier under the deck
    const arch = (x0, x1) => {
      const mid = (x0 + x1) / 2, half = (x1 - x0) / 2;
      for (let x = Math.ceil(x0); x <= x1; x++) {
        const t = (x - mid) / half, y = DECK + 16 + 44 * t * t;
        g.fillStyle = IRON[2]; g.fillRect(x, Math.round(y), 1, 5); g.fillStyle = IRON[4]; g.fillRect(x, Math.round(y), 1, 1); g.fillStyle = IRON[0]; g.fillRect(x, Math.round(y) + 5, 1, 1);
        if (x % 14 === 0) { iron(x - 1, DECK + 12, 2, Math.round(y) - DECK - 12, false); g.fillStyle = IRON[6]; g.fillRect(x, Math.round(y) + 2, 1, 1); }
      }
    };
    arch(-PAD - 40, 232); arch(232, BRIDGE_END + 4);
    iron(224, DECK + 12, 16, H - DECK);                                  // pier
    for (let y = DECK + 20; y < H; y += 10) { g.fillStyle = IRON[6]; g.fillRect(226, y, 1, 1); g.fillRect(237, y, 1, 1); }
    g.strokeStyle = IRON[2]; g.lineWidth = 2;                             // cross bracing at the pier
    [[196, DECK + 14, 224, DECK + 56], [268, DECK + 14, 240, DECK + 56], [196, DECK + 56, 224, DECK + 14], [268, DECK + 56, 240, DECK + 14]].forEach(([a, b, c2, d]) => { g.beginPath(); g.moveTo(a, b); g.lineTo(c2, d); g.stroke(); });
    // sagging cables under the deck
    g.strokeStyle = '#0d0e14'; g.lineWidth = 1;
    [[-20, 150], [60, 230], [250, 420]].forEach(([a, b]) => { g.beginPath(); g.moveTo(a, DECK + 14); g.quadraticCurveTo((a + b) / 2, DECK + 40, b, DECK + 14); g.stroke(); });
    // deck: planks over an iron beam with rivets
    for (let x = -PAD; x < BRIDGE_END; x += 9) { g.fillStyle = hash(x, 1) < 0.5 ? '#4a3a31' : '#433429'; g.fillRect(x, DECK, 9, 4); g.fillStyle = '#6a5242'; g.fillRect(x, DECK, 9, 1); g.fillStyle = '#2a201a'; g.fillRect(x + 8, DECK, 1, 4); }
    iron(-PAD, DECK + 4, BRIDGE_END + PAD, 9);
    for (let x = -PAD + 4; x < BRIDGE_END; x += 12) { g.fillStyle = IRON[6]; g.fillRect(x, DECK + 7, 1, 1); g.fillStyle = IRON[0]; g.fillRect(x + 1, DECK + 8, 1, 1); }
    for (let x = -PAD; x < BRIDGE_END; x += 48) { iron(x, DECK + 4, 10, 9); g.fillStyle = IRON[6]; [[2, 2], [7, 2], [2, 6], [7, 6]].forEach(([a, b]) => g.fillRect(x + a, DECK + 4 + b, 1, 1)); }
    // railing
    iron(-PAD, DECK - 27, BRIDGE_END + PAD - 4, 3); iron(-PAD, DECK - 14, BRIDGE_END + PAD - 4, 2);
    for (let x = -PAD + 6; x < BRIDGE_END - 2; x += 30) { iron(x, DECK - 27, 3, 27); g.fillStyle = IRON[5]; g.fillRect(x, DECK - 28, 3, 1); }
    for (let x = -PAD + 21; x < BRIDGE_END - 4; x += 30) { g.fillStyle = IRON[2]; g.fillRect(x, DECK - 24, 1, 24); g.fillStyle = IRON[3]; g.fillRect(x, DECK - 12, 1, 12); }
    // lantern posts
    LAMPS.forEach(x => {
      iron(x - 2, DECK - 44, 4, 44); g.fillStyle = IRON[5]; g.fillRect(x - 3, DECK - 30, 6, 2);
      g.fillStyle = IRON[1]; g.fillRect(x - 5, DECK - 58, 10, 2); g.fillRect(x - 4, DECK - 46, 8, 2);
      g.fillStyle = '#ffcf80'; g.fillRect(x - 3, DECK - 56, 6, 10); g.fillStyle = '#fff1c9'; g.fillRect(x - 1, DECK - 54, 2, 6);
      g.fillStyle = IRON[1]; g.fillRect(x - 4, DECK - 56, 1, 10); g.fillRect(x + 3, DECK - 56, 1, 10); g.fillRect(x - 1, DECK - 56, 1, 10);
      g.fillStyle = IRON[3]; poly(g, [[x - 5, DECK - 58], [x, DECK - 63], [x + 5, DECK - 58]]); g.fillStyle = IRON[5]; g.fillRect(x, DECK - 64, 1, 2);
    });

    // ---- computer alcove ----
    // hanging lantern
    g.fillStyle = IRON[3]; for (let y = 78; y < HANG_LANTERN.y; y += 2) g.fillRect(HANG_LANTERN.x, y, 1, 1);
    const hx = HANG_LANTERN.x, hy = HANG_LANTERN.y;
    g.fillStyle = IRON[1]; g.fillRect(hx - 5, hy, 11, 2); g.fillRect(hx - 5, hy + 15, 11, 2);
    g.fillStyle = '#ffcf80'; g.fillRect(hx - 4, hy + 2, 9, 13); g.fillStyle = '#fff1c9'; g.fillRect(hx - 1, hy + 4, 3, 8);
    g.fillStyle = IRON[1]; [hx - 4, hx, hx + 4].forEach(x => g.fillRect(x, hy + 2, 1, 13));
    g.fillStyle = IRON[3]; poly(g, [[hx - 6, hy], [hx, hy - 5], [hx + 6, hy]]);
    // monitor stands, frames
    const frame = (x, y, w, h) => { g.fillStyle = '#0c1018'; g.fillRect(x - 2, y - 2, w + 4, h + 4); g.fillStyle = '#1e2636'; g.fillRect(x - 2, y - 2, w + 4, 1); g.fillStyle = '#2a3346'; g.fillRect(x - 2, y - 2, 1, h + 4); g.fillStyle = '#04110f'; g.fillRect(x, y, w, h); };
    g.fillStyle = '#141924'; g.fillRect(SCREEN.x + SCREEN.w / 2 - 3, SCREEN.y + SCREEN.h, 6, DESK_Y - SCREEN.y - SCREEN.h);
    SIDE_SCREENS.forEach(([x, y, w, h]) => { g.fillStyle = '#141924'; g.fillRect(x + w / 2 - 1, y + h, 3, 6); frame(x, y, w, h); });
    frame(SCREEN.x, SCREEN.y, SCREEN.w, SCREEN.h);
    g.fillStyle = '#1b2232'; g.fillRect(SCREEN.x - 4, SCREEN.y - 4, SCREEN.w + 8, 2); g.fillStyle = '#4fe3d1'; g.fillRect(SCREEN.x + 6, SCREEN.y - 4, SCREEN.w - 12, 1);
    // desk with drawers
    g.fillStyle = '#3b3029'; g.fillRect(452, DESK_Y, 178, 4); g.fillStyle = '#5c4a3c'; g.fillRect(452, DESK_Y, 178, 1); g.fillStyle = '#1d1714'; g.fillRect(452, DESK_Y + 4, 178, 1);
    [[456, 30], [596, 30]].forEach(([x, w]) => {
      g.fillStyle = '#272327'; g.fillRect(x, DESK_Y + 5, w, DECK - DESK_Y - 8); g.fillStyle = '#353036'; g.fillRect(x, DESK_Y + 5, 1, DECK - DESK_Y - 8);
      for (let y = DESK_Y + 9; y < DECK - 4; y += 8) { g.fillStyle = '#16131a'; g.fillRect(x + 2, y + 5, w - 4, 1); g.fillStyle = '#8a6a4a'; g.fillRect(x + w / 2 - 2, y + 2, 4, 1); }
    });
    g.fillStyle = '#232a38'; g.fillRect(527, DESK_Y - 3, 30, 3); for (let x = 528; x < 556; x += 2) { g.fillStyle = '#3e4a5e'; g.fillRect(x, DESK_Y - 3, 1, 1); }   // keyboard
    g.fillStyle = '#232a38'; g.fillRect(562, DESK_Y - 2, 5, 2);                                                                                          // mouse
    g.fillStyle = '#5a4a3e'; g.fillRect(472, DESK_Y - 6, 4, 6); g.fillStyle = '#c9a055'; g.fillRect(472, DESK_Y - 6, 4, 1);                                 // mug
    // server rack
    g.fillStyle = '#12151d'; g.fillRect(628, 134, 26, DECK - 134); g.fillStyle = '#272d3c'; g.fillRect(628, 134, 26, 1); g.fillStyle = '#20252f'; g.fillRect(628, 134, 1, DECK - 134);
    for (let y = 140; y < DECK - 6; y += 8) { g.fillStyle = '#1b2029'; g.fillRect(631, y, 20, 6); g.fillStyle = '#262c38'; g.fillRect(631, y, 20, 1); }
    // crates
    [[440, 202, 14, 12], [604, 196, 20, 18]].forEach(([x, y, w, h]) => { g.fillStyle = '#2b2a30'; g.fillRect(x, y, w, h); g.fillStyle = '#3c3a42'; g.fillRect(x, y, w, 1); g.fillStyle = '#1b1a20'; g.fillRect(x, y + h / 2, w, 1); g.fillStyle = '#c87a2a'; g.fillRect(x + w - 4, y + 3, 2, 1); });
    return c;
  }
  function buildChair() {   // seen from behind (the chair faces the monitors)
    const c = mk(30, 46), g = c.getContext('2d');
    g.fillStyle = '#0d0f15'; g.fillRect(4, 43, 22, 2); [4, 14, 24].forEach(x => g.fillRect(x, 44, 3, 2));
    g.fillStyle = '#1a1e28'; g.fillRect(14, 30, 3, 13);
    g.fillStyle = '#20242f'; g.fillRect(3, 26, 24, 5); g.fillStyle = '#2f3545'; g.fillRect(3, 26, 24, 1);
    // low back so the seated character's shoulders, scarf and hair stay visible
    g.fillStyle = '#1c2029'; g.fillRect(6, 14, 18, 13); g.fillStyle = '#2c3242'; g.fillRect(6, 14, 18, 1); g.fillRect(6, 14, 1, 13); g.fillStyle = '#12151c'; g.fillRect(23, 14, 1, 13);
    g.fillStyle = '#262b38'; for (let y = 18; y < 26; y += 4) g.fillRect(9, y, 12, 1);
    g.fillStyle = '#4fe3d1'; g.globalAlpha = 0.35; g.fillRect(6, 14, 18, 1); g.globalAlpha = 1;   // screen rim light
    return c;
  }
  function buildFore() {
    const c = mk(LW, H), g = c.getContext('2d');
    const m = mask(LW, H, g2 => {
      g2.translate(PAD, 0);
      poly(g2, [[-PAD, 0], [120, 0], ...jag(120, 0, 40, 30, 8, 6, 61), ...jag(40, 30, -PAD, 70, 8, 6, 62)]);
      for (let i = 0; i < 6; i++) stalactite(g2, -30 + i * 26, 10, 14 + hash(i, 71) * 16, 30 + hash(i, 72) * 60, i + 300);
      poly(g2, [[520, 0], [W + PAD, 0], [W + PAD, 46], ...jag(W + PAD, 46, 600, 16, 8, 5, 63)]);
      for (let i = 0; i < 4; i++) stalactite(g2, 600 + i * 24, 14, 12 + hash(i, 73) * 12, 20 + hash(i, 74) * 40, i + 400);
      poly(g2, [[-PAD, H], ...jag(-PAD, 300, 30, 320, 8, 6, 64), ...jag(30, 320, 90, H, 8, 6, 65)]);
      poly(g2, [[W + PAD, H], ...jag(W + PAD, 296, 600, 330, 8, 6, 66), ...jag(600, 330, 560, H, 8, 6, 67)]);
    });
    const t = texturize(m, ['#020306', '#05070d', '#090d17', '#0f1624', '#172435', '#22384a'], { cell: 22, base: 0.3, rim: 0.55, depthFade: 0 });
    g.filter = 'blur(0.5px)'; g.drawImage(t, 0, 0); g.filter = 'none';
    g.translate(PAD, 0); fern(g, 20, 330, 22, 81); fern(g, 590, 336, 20, 82);
    return c;
  }

  // ---------------- character sprite sheets (original hooded figure, red scarf, ~52px) ----------------
  const HERO = { coat: '#2a2f45', coatDk: '#1b1f30', coatHi: '#3e4766', hood: '#30364f', hoodHi: '#454f70', face: '#0e1018', skin: '#c98f6c',
    hair: '#b8442c', hairHi: '#e0663e', scarf: '#b3304a', scarfHi: '#e0556c', scarfDk: '#7a1f33', pants: '#20222f', boot: '#5a3a26', bootHi: '#7a5236', glove: '#3a2a22', belt: '#15151c', buckle: '#c9a055' };
  function outline(c, color = '#06070c') {   // selective dark outline around the character only
    const g = c.getContext('2d'), w = c.width, h = c.height, src = g.getImageData(0, 0, w, h), d = src.data, out = g.createImageData(w, h), o = out.data, k = rgb(color);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      if (d[i + 3] > 0) { o[i] = d[i]; o[i + 1] = d[i + 1]; o[i + 2] = d[i + 2]; o[i + 3] = d[i + 3]; continue; }
      const near = (x > 0 && d[i - 1] > 0) || (x < w - 1 && d[i + 7] > 0) || (y > 0 && d[i - w * 4 + 3] > 0) || (y < h - 1 && d[i + w * 4 + 3] > 0);
      if (near) { o[i] = k[0]; o[i + 1] = k[1]; o[i + 2] = k[2]; o[i + 3] = 255; }
    }
    g.putImageData(out, 0, 0);
    return c;
  }
  function limb(g, x0, y0, x1, y1, w, col) { g.strokeStyle = col; g.lineWidth = w; g.lineCap = 'round'; g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke(); }
  function scarfTail(g, x, y, t, speed) {
    const pts = [];
    for (let k = 0; k <= 6; k++) pts.push([x - k * (3 + speed * 2.2), y + k * (1.6 - speed * 1.3) + Math.sin(t * 1.0 + k * 0.9) * (0.6 + k * 0.35) * (0.4 + speed)]);
    for (let k = 0; k < pts.length - 1; k++) {
      const wdt = 3.2 - k * 0.35;
      limb(g, pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1], wdt, HERO.scarf);
      limb(g, pts[k][0], pts[k][1] - wdt * 0.35, pts[k + 1][0], pts[k + 1][1] - wdt * 0.35, 1, HERO.scarfHi);
    }
    g.fillStyle = HERO.scarfDk; g.fillRect(Math.round(pts[6][0]) - 1, Math.round(pts[6][1]), 2, 2);
  }
  // pose: {legA, legB (foot dx), liftA, liftB, arm (swing), bob, sway, speed, phase}
  function drawHero(p) {
    const c = mk(64, 64), g = c.getContext('2d'), H2 = HERO, cx = 30, by = 60 + 0, b = p.bob;
    // back arm + back leg (behind the coat)
    limb(g, cx + 1, 22 + b, cx - 1 - p.arm, 36 + b, 4, H2.coatDk); g.fillStyle = H2.glove; g.fillRect(Math.round(cx - 2 - p.arm), 35 + b, 3, 3);
    limb(g, cx - 1, 40 + b, cx - 1 + p.legB, by - 4 - p.liftB, 5, '#181a25');
    g.fillStyle = H2.boot; g.fillRect(Math.round(cx - 3 + p.legB), by - 5 - p.liftB, 7, 5); g.fillStyle = H2.bootHi; g.fillRect(Math.round(cx - 3 + p.legB), by - 5 - p.liftB, 7, 1);
    // scarf tail flows behind
    scarfTail(g, cx - 3, 21 + b, p.phase, p.speed);
    // front leg
    limb(g, cx + 1, 40 + b, cx + 1 + p.legA, by - 4 - p.liftA, 5, H2.pants);
    g.fillStyle = H2.boot; g.fillRect(Math.round(cx - 1 + p.legA), by - 5 - p.liftA, 8, 5); g.fillStyle = H2.bootHi; g.fillRect(Math.round(cx - 1 + p.legA), by - 5 - p.liftA, 8, 1);
    // long coat: torso + flared skirt with swaying hem
    g.fillStyle = H2.coat;
    poly(g, [[cx - 6, 20 + b], [cx + 6, 20 + b], [cx + 8, 38 + b], [cx + 11 + p.sway * 0.4, 51 + b], [cx + 2, 53 + b], [cx - 9 + p.sway, 52 + b], [cx - 8, 38 + b]]);
    g.fillStyle = H2.coatDk; poly(g, [[cx - 8, 38 + b], [cx - 9 + p.sway, 52 + b], [cx - 3 + p.sway * 0.6, 52 + b], [cx - 3, 38 + b]]);
    g.fillStyle = H2.coatHi; poly(g, [[cx + 3, 21 + b], [cx + 6, 21 + b], [cx + 8, 37 + b], [cx + 5, 37 + b]]);
    g.fillStyle = H2.coatHi; g.fillRect(cx + 7, 39 + b, 1, 11);                                   // front edge highlight
    g.fillStyle = '#4fe3d1'; g.globalAlpha = 0.45; g.fillRect(cx - 9 + Math.round(p.sway), 40 + b, 1, 11); g.globalAlpha = 1;   // teal rim on the back
    g.fillStyle = H2.belt; g.fillRect(cx - 7, 37 + b, 15, 2); g.fillStyle = H2.buckle; g.fillRect(cx + 4, 37 + b, 2, 2);
    // front arm
    limb(g, cx + 3, 23 + b, cx + 4 + p.arm, 37 + b, 4, H2.coat); limb(g, cx + 3, 23 + b, cx + 3 + p.arm * 0.6, 30 + b, 2, H2.coatHi);
    g.fillStyle = H2.glove; g.fillRect(Math.round(cx + 3 + p.arm), 36 + b, 3, 3);
    // scarf wrap
    g.fillStyle = H2.scarf; g.fillRect(cx - 5, 18 + b, 11, 4); g.fillStyle = H2.scarfHi; g.fillRect(cx - 4, 18 + b, 9, 1); g.fillStyle = H2.scarfDk; g.fillRect(cx - 5, 21 + b, 11, 1);
    // red hair escaping the hood at the back
    g.fillStyle = H2.hair; g.fillRect(cx - 7, 14 + b, 3, 7); g.fillRect(cx - 9, 17 + b, 2, 5); g.fillStyle = H2.hairHi; g.fillRect(cx - 7, 15 + b, 1, 4);
    // hood with face in shadow
    g.fillStyle = H2.hood; g.beginPath(); g.ellipse(cx, 12 + b, 7.5, 8.5, 0, 0, Math.PI * 2); g.fill();
    poly(g, [[cx - 6, 6 + b], [cx - 9, 2 + b], [cx - 2, 4 + b]]);                                  // hood peak
    g.fillStyle = H2.hoodHi; g.beginPath(); g.ellipse(cx - 1, 9 + b, 4, 4, 0, Math.PI, Math.PI * 1.8); g.fill();
    g.fillStyle = H2.face; g.beginPath(); g.ellipse(cx + 3.5, 13 + b, 4, 5, 0, 0, Math.PI * 2); g.fill();
    g.fillStyle = H2.skin; g.fillRect(cx + 5, 15 + b, 2, 3); g.fillRect(cx + 6, 14 + b, 1, 1);
    g.fillStyle = '#9fe4ff'; g.fillRect(cx + 5, 12 + b, 1, 1);                                     // eye glint
    return outline(c);
  }
  function drawHeroSit(f) {   // from behind, seated, typing
    const c = mk(64, 64), g = c.getContext('2d'), H2 = HERO, cx = 32, ty = [0, 1, 0, 1][f], tz = [1, 0, 1, 0][f];
    limb(g, cx - 7, 30, cx - 14, 25 - ty, 4, H2.coat); limb(g, cx + 7, 30, cx + 14, 25 - tz, 4, H2.coat);   // elbows out, hands on keys
    g.fillStyle = H2.glove; g.fillRect(cx - 16, 23 - ty, 3, 3); g.fillRect(cx + 13, 23 - tz, 3, 3);
    g.fillStyle = H2.coat; poly(g, [[cx - 9, 26], [cx + 9, 26], [cx + 11, 50], [cx - 11, 50]]);
    g.fillStyle = H2.coatDk; poly(g, [[cx - 9, 26], [cx - 3, 26], [cx - 4, 50], [cx - 11, 50]]);
    g.fillStyle = '#4fe3d1'; g.globalAlpha = 0.5; g.fillRect(cx - 9, 26, 18, 1); g.globalAlpha = 1;      // screen light on the shoulders
    g.fillStyle = H2.scarf; g.fillRect(cx - 6, 23, 12, 4); limb(g, cx + 2, 26, cx + 3 + Math.sin(f) * 0.5, 40, 3, H2.scarf); g.fillStyle = H2.scarfHi; g.fillRect(cx - 5, 23, 10, 1);
    // red hair spilling out from under the hood
    g.fillStyle = H2.hair; g.fillRect(cx - 8, 16, 3, 10); g.fillRect(cx + 5, 16, 3, 10); g.fillRect(cx - 5, 20, 10, 6);
    g.fillStyle = H2.hairHi; g.fillRect(cx - 7, 17, 1, 7); g.fillRect(cx + 6, 18, 1, 6); g.fillRect(cx - 2, 21, 1, 4);
    // hood from behind: darker cloth, pointed peak, folds
    g.fillStyle = '#20253a'; g.beginPath(); g.ellipse(cx, 15, 7.5, 8, 0, 0, Math.PI * 2); g.fill();
    poly(g, [[cx - 4, 8], [cx, 1], [cx + 4, 8]]);
    g.fillStyle = '#151927'; g.fillRect(cx - 1, 6, 2, 14);                                           // centre seam
    g.fillStyle = '#323a56'; g.fillRect(cx - 6, 11, 1, 7); g.fillRect(cx - 4, 8, 1, 3);
    g.fillStyle = '#4fe3d1'; g.globalAlpha = 0.45; g.fillRect(cx - 3, 3, 1, 4); g.fillRect(cx + 2, 3, 1, 4); g.globalAlpha = 1;   // screen rim light
    return outline(c);
  }
  const SPR = { idle: [], walk: [], run: [], sit: [] };
  function buildHero() {
    for (let i = 0; i < 4; i++) { const ph = i / 4 * Math.PI * 2; SPR.idle.push(drawHero({ legA: 2, legB: -2, liftA: 0, liftB: 0, arm: 0, bob: i >= 2 ? 1 : 0, sway: Math.sin(ph) * 0.8, speed: 0, phase: ph })); }
    for (let i = 0; i < 8; i++) {
      const ph = i / 8 * Math.PI * 2, s = Math.sin(ph);
      SPR.walk.push(drawHero({ legA: s * 6, legB: -s * 6, liftA: Math.max(0, Math.cos(ph)) * 2, liftB: Math.max(0, -Math.cos(ph)) * 2, arm: -s * 3, bob: Math.abs(Math.cos(ph)) > 0.7 ? 0 : 1, sway: -1 - Math.abs(s) * 1.5, speed: 0.45, phase: ph }));
      SPR.run.push(drawHero({ legA: s * 10, legB: -s * 10, liftA: Math.max(0, Math.cos(ph)) * 5, liftB: Math.max(0, -Math.cos(ph)) * 5, arm: -s * 5, bob: Math.abs(Math.cos(ph)) > 0.7 ? 1 : 0, sway: -3 - Math.abs(s) * 2, speed: 1, phase: ph }));
    }
    for (let f = 0; f < 4; f++) SPR.sit.push(drawHeroSit(f));
  }

  // ---------------- state ----------------
  const hero = { x: 70, dir: 1, anim: 0, mode: 'idle', speed: 0 };
  const state = { mode: 'walk', auto: null, openUI: false };      // walk | sit | focus
  const cam = { x: 0, zoom: 1, tz: 1 };
  const keys = new Set();
  let quality = localStorage.getItem('lair-quality-2d') || 'high', t0 = performance.now(), last = t0, time = 0;
  const parts = { dust: [], mist: [], drips: [], splash: [], flies: [], fog: [] };
  let nextFly = 20 + Math.random() * 20;

  for (let i = 0; i < 70; i++) parts.dust.push({ x: 180 + Math.random() * 200, y: Math.random() * 300, v: 2 + Math.random() * 5, ph: Math.random() * 6 });
  for (let i = 0; i < 7; i++) parts.fog.push({ x: Math.random() * W, y: 290 + Math.random() * 60, r: 60 + Math.random() * 70, v: 3 + Math.random() * 5, a: 0.05 + Math.random() * 0.06 });
  const DRIP_TIPS = [[204, 92], [262, 110], [392, 96], [520, 102]];

  // ---------------- input ----------------
  const typing = () => /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '');
  const inUI = () => document.body.classList.contains('ui-open');
  addEventListener('keydown', e => {
    if (typing() || inUI()) return;
    const k = e.key.toLowerCase();
    if (['arrowleft', 'arrowright', ' '].includes(k)) e.preventDefault();
    if (k === 'e' && state.mode === 'walk' && nearDesk()) { autoWalk(true); return; }
    keys.add(k);
  });
  addEventListener('keyup', e => keys.delete(e.key.toLowerCase()));
  addEventListener('blur', () => keys.clear());
  view.addEventListener('click', e => {
    if (inUI() || state.mode !== 'walk') return;
    const r = view.getBoundingClientRect(), sx = (e.clientX - r.left) / r.width * W, sy = (e.clientY - r.top) / r.height * H;
    const wx = sx + cam.x;
    if (wx > SCREEN.x - 50 && wx < SCREEN.x + SCREEN.w + 50 && sy > SCREEN.y - 10 && sy < SCREEN.y + SCREEN.h + 10) autoWalk(true);
  });
  const nearDesk = () => hero.x > 480 && hero.x < 610;

  // ---------------- behaviour ----------------
  function autoWalk(openUI) {
    if (state.mode !== 'walk') { if (openUI) focus(); return; }
    state.auto = CHAIR_X; state.openUI = openUI;
  }
  function sit(openUI) {
    state.mode = 'sit'; state.auto = null; hero.x = CHAIR_X; keys.clear();
    if (openUI) focus();
  }
  function focus() { state.mode = 'focus'; cam.tz = 3.6; setTimeout(() => { if (state.mode === 'focus') window.LairUI?.open(); }, 650); }
  function standUp() { state.mode = 'walk'; cam.tz = 1; hero.x = CHAIR_X - 22; hero.dir = -1; }

  function update(dt) {
    time += dt;
    if (state.mode === 'walk') {
      let dx = 0, run = keys.has('shift');
      if (state.auto != null) {
        const d = state.auto - hero.x;
        if (Math.abs(d) < 1.5) { sit(state.openUI); } else { dx = Math.sign(d); run = Math.abs(d) > 140; }
      } else if (!inUI()) {
        if (keys.has('a') || keys.has('arrowleft')) dx -= 1;
        if (keys.has('d') || keys.has('arrowright')) dx += 1;
      }
      const sp = dx ? (run ? 96 : 48) : 0;
      hero.speed += (sp - hero.speed) * Math.min(1, dt * 10);
      if (dx) hero.dir = dx;
      hero.x = clamp(hero.x + dx * hero.speed * dt, 16, 612);
      hero.mode = !dx ? 'idle' : run ? 'run' : 'walk';
      hero.anim += dt * (hero.mode === 'idle' ? 5 : hero.mode === 'run' ? 14 : 11);
    } else {
      hero.mode = 'sit';
      hero.anim += dt * (window.LairUI?.away || window.LairUI?.agentBusy || window.LairUI?.claudeBusy || state.mode === 'focus' ? 9 : 2);
    }
    // camera: gentle drift + follow, smooth zoom
    const follow = state.mode === 'walk' ? (hero.x - W / 2) * 0.05 : (CHAIR_X - W / 2) * 0.05;
    cam.x += ((Math.sin(time * 0.11) * 7 + follow) - cam.x) * Math.min(1, dt * 2);
    cam.zoom += (cam.tz - cam.zoom) * Math.min(1, dt * 3.2);
    // particles
    if (quality === 'high') updateParticles(dt);
  }

  function updateParticles(dt) {
    parts.dust.forEach(p => { p.y += p.v * dt; p.x += Math.sin(time * 0.6 + p.ph) * 4 * dt - 1.5 * dt; if (p.y > 300) { p.y = 0; p.x = 200 + Math.random() * 200; } });
    if (parts.mist.length < 70) for (let i = 0; i < 2; i++) parts.mist.push({ x: FALL.x + Math.random() * FALL.w, y: FALL.bottom - 2, vx: (Math.random() - 0.5) * 18, vy: -8 - Math.random() * 14, life: 1 + Math.random() * 1.4, age: 0, r: 2 + Math.random() * 3 });
    parts.mist = parts.mist.filter(p => { p.age += dt; p.x += p.vx * dt; p.y += p.vy * dt; p.vy *= 0.98; return p.age < p.life; });
    if (Math.random() < dt * 0.9) { const [x, y] = DRIP_TIPS[(Math.random() * DRIP_TIPS.length) | 0]; parts.drips.push({ x, y, vy: 0 }); }
    parts.drips = parts.drips.filter(d => { d.vy += 260 * dt; d.y += d.vy * dt; const floor = d.x < BRIDGE_END ? DECK : DECK - 2; if (d.y >= floor) { for (let i = 0; i < 4; i++) parts.splash.push({ x: d.x, y: floor, vx: (Math.random() - 0.5) * 40, vy: -20 - Math.random() * 30, age: 0 }); return false; } return true; });
    parts.splash = parts.splash.filter(s => { s.age += dt; s.vy += 200 * dt; s.x += s.vx * dt; s.y += s.vy * dt; return s.age < 0.35; });
    parts.fog.forEach(f => { f.x += f.v * dt; if (f.x - f.r > W + 40) f.x = -f.r - 40; });
    nextFly -= dt;
    if (nextFly <= 0) { nextFly = 30 + Math.random() * 30; const dir = Math.random() < 0.5 ? 1 : -1; for (let i = 0; i < 2 + (Math.random() * 3 | 0); i++) parts.flies.push({ x: dir > 0 ? -20 - i * 14 : W + 20 + i * 14, y: 40 + Math.random() * 50, dir, ph: Math.random() * 6 }); }
    parts.flies = parts.flies.filter(b => { b.x += b.dir * 16 * dt; b.y += Math.sin(time * 1.4 + b.ph) * 8 * dt; return b.x > -60 && b.x < W + 60; });
  }

  // ---------------- per-frame drawing ----------------
  function drawWaterfall(g, ox) {
    const x0 = FALL.x + ox;
    for (let x = 0; x < FALL.w; x++) {
      const edge = Math.min(x, FALL.w - 1 - x), sp = 70 + (x * 37 % 23) * 2, off = hash(x, 5) * 40;
      for (let y = FALL.top; y < FALL.bottom; y++) {
        const v = ((y - time * sp + off) % 18 + 18) % 18, streak = hash(x, Math.floor((y - time * sp) / 40)) > 0.82;
        let col = v < 1.2 ? '#f2fdff' : v < 2.6 ? '#bfeeff' : v < 5.5 ? '#6cc3ec' : v < 11 ? '#3a9fd8' : '#24709f';
        if (streak && v < 9) col = '#d8f6ff';                                            // white water streaks
        if (y < FALL.top + 18 && v < 9) col = '#e8fbff';                                  // aerated where it leaves the crack
        if (edge === 0) col = v < 3 ? '#5fb4e2' : '#174f78';
        else if (edge === 1 && v > 8) col = '#1c5f8e';
        g.fillStyle = col; g.fillRect(x0 + x, y, 1, 1);
      }
    }
    // spill at the crack and foam at the base
    g.fillStyle = '#9fe4ff'; g.fillRect(x0 - 2, FALL.top - 1, FALL.w + 4, 2);
    const pulse = 0.5 + 0.5 * Math.sin(time * 4);
    for (let i = 0; i < 26; i++) { const fx = x0 - 8 + ((i * 17 + time * 40) % (FALL.w + 16)), fy = FALL.bottom - 3 + ((i * 7) % 5); g.fillStyle = i % 3 ? '#cdf3ff' : '#ffffff'; g.globalAlpha = 0.6 + pulse * 0.4; g.fillRect(Math.round(fx), fy, 2 + (i % 2), 1); }
    g.globalAlpha = 1;
  }
  function drawPool(g, ox, mainOx) {
    const y0 = 300;
    g.fillStyle = '#04131c'; g.fillRect(ox - PAD, y0, 300 + PAD, H - y0);
    g.fillStyle = '#0a2a3a'; g.fillRect(ox - PAD, y0, 300 + PAD, 1);
    for (let i = 0; i < 40; i++) {                                         // shimmer lines
      const x = ox - PAD + ((i * 53 + time * (8 + i % 5)) % (300 + PAD)), y = y0 + 3 + (i * 11) % (H - y0 - 4), w = 3 + i % 6;
      g.fillStyle = i % 4 ? '#0d3346' : '#1b5a74'; g.fillRect(Math.round(x), y, w, 1);
    }
    for (let y = y0 + 2; y < H; y += 2) {                                 // waterfall + lamp reflections
      const wob = Math.sin(y * 0.7 + time * 3) * 1.5;
      g.fillStyle = 'rgba(80,190,240,.18)'; g.fillRect(Math.round(FALL.x + ox + 4 + wob), y, FALL.w - 8, 1);
      LAMPS.forEach(lx => { const rx = lx + mainOx; if (rx < 300 + ox) { g.fillStyle = 'rgba(255,179,71,.16)'; g.fillRect(Math.round(rx - 1 + wob), y, 3, 1); } });
    }
  }
  function drawScreens(g, ox) {
    const U = window.LairUI || {}, st = U.status || {}, ap = st.autopilot || {}, s = U.stats || {};
    const sx = SCREEN.x + ox, sy = SCREEN.y;
    g.fillStyle = '#04110f'; g.fillRect(sx, sy, SCREEN.w, SCREEN.h);
    g.fillStyle = 'rgba(79,227,209,.06)'; for (let y = 0; y < SCREEN.h; y += 2) g.fillRect(sx, sy + y, SCREEN.w, 1);
    const apTxt = ap.paused ? 'PAUSED' : ap.away ? 'WORKING' : 'ON';
    g.fillStyle = TEAL; g.fillRect(sx + 4, sy + 6, 1, 4); g.fillRect(sx + 6, sy + 4, 1, 6); g.fillRect(sx + 8, sy + 2 + 0, 1, 8);
    text(g, `APPLIED: ${s.applied ?? 0}`, sx + 12, sy + 4, '#e9fffb');
    g.fillStyle = ap.paused ? '#ffcf6b' : '#6be3a0'; g.fillRect(sx + 5, sy + 15, 3, 3);
    text(g, 'AUTOPILOT:', sx + 12, sy + 14, '#bff7ee'); text(g, apTxt, sx + 52, sy + 14, ap.paused ? '#ffcf6b' : '#6be3a0');
    text(g, `COST: $${(st.spend?.month ?? 0).toFixed(2)}/MO`, sx + 4, sy + 24, '#bff7ee');
    text(g, `JOBS ${s.total ?? 0}  NEW ${s.new ?? 0}`, sx + 4, sy + 32, '#7fdcd0');
    g.strokeStyle = TEAL; g.lineWidth = 1; g.beginPath();                    // live sparkline
    for (let i = 0; i < SCREEN.w - 8; i++) { const v = Math.sin(i * 0.35 + time * (U.agentBusy || ap.away ? 3 : 0.8)) * 2 + Math.sin(i * 0.11) * 2; g.lineTo(sx + 4 + i, sy + 44 + v); }
    g.stroke();
    // side screens: scrolling text, bar chart, graph
    SIDE_SCREENS.forEach(([x, y, w, h], k) => {
      x += ox; g.fillStyle = '#04110f'; g.fillRect(x, y, w, h);
      if (k % 2 === 0) for (let r = 0; r < h / 3 - 1; r++) { const len = 4 + ((r * 7 + k * 5 + Math.floor(time * (U.agentBusy ? 6 : 1.5))) * 13) % (w - 6); g.fillStyle = r % 3 ? '#1fa596' : TEAL; g.fillRect(x + 2, y + 2 + r * 3, len, 1); }
      else if (k === 1) for (let b = 0; b < 7; b++) { const bh = 3 + ((b * 5 + Math.floor(time)) % (h - 6)); g.fillStyle = '#1fa596'; g.fillRect(x + 2 + b * 4, y + h - 2 - bh, 3, bh); }
      else { g.fillStyle = TEAL; for (let i = 0; i < w - 4; i++) g.fillRect(x + 2 + i, Math.round(y + h / 2 + Math.sin(i * 0.4 + time * 2) * (h / 3)), 1, 1); }
    });
    for (let y = 0; y < 9; y++) { const on = ((y * 3 + Math.floor(time * (U.agentBusy || ap.away ? 6 : 2))) % 5) < 2; g.fillStyle = on ? (y % 3 ? TEAL : '#7cf07c') : '#0e1218'; g.fillRect(648 + ox - 0, 142 + y * 8, 1, 1); g.fillStyle = on && y % 4 === 0 ? AMBER : '#0e1218'; g.fillRect(645 + ox, 142 + y * 8, 1, 1); }
  }
  function drawHeroSprite(g, ox) {
    const f = Math.max(0, Math.floor(hero.anim));
    if (hero.mode === 'sit') {
      const img = SPR.sit[f % 4];
      g.drawImage(img, Math.round(CHAIR_X + ox - 32), DECK - 60);
      g.drawImage(CHAIR, Math.round(CHAIR_X + ox - 15), DECK - 46);
      return;
    }
    g.drawImage(CHAIR, Math.round(CHAIR_X + ox - 15), DECK - 46);
    const set = SPR[hero.mode], img = set[f % set.length], x = Math.round(hero.x + ox), y = DECK - 60;
    if (hero.dir > 0) g.drawImage(img, x - 30, y);
    else { g.save(); g.translate(x + 30, y); g.scale(-1, 1); g.drawImage(img, 0, 0); g.restore(); }
  }
  function glow(g, x, y, r, color, a) {
    const gr = g.createRadialGradient(x, y, 0, x, y, r);
    gr.addColorStop(0, color.replace('A', a)); gr.addColorStop(1, color.replace('A', 0));
    g.fillStyle = gr; g.fillRect(x - r, y - r, r * 2, r * 2);
  }
  function lightingPass(mainOx, midOx) {
    const flick = i => 0.85 + 0.15 * (0.6 * Math.sin(time * 11 + i * 3) + 0.4 * Math.sin(time * 23 + i * 7)) - (i === 2 && Math.sin(time * 0.7) > 0.97 ? 0.4 : 0);
    // 1) darkness with light holes
    lctx.globalCompositeOperation = 'source-over'; lctx.clearRect(0, 0, W, H);
    lctx.fillStyle = 'rgba(4,6,18,0.5)'; lctx.fillRect(0, 0, W, H);
    lctx.globalCompositeOperation = 'destination-out';
    LAMPS.forEach((x, i) => glow(lctx, x + mainOx, DECK - 52, 72 * flick(i), 'rgba(0,0,0,A)', 0.95));
    glow(lctx, HANG_LANTERN.x + mainOx, HANG_LANTERN.y + 8, 90, 'rgba(0,0,0,A)', 0.95);
    glow(lctx, SCREEN.x + SCREEN.w / 2 + mainOx, SCREEN.y + 30, 130, 'rgba(0,0,0,A)', 1);
    for (let y = FALL.top; y < FALL.bottom; y += 40) glow(lctx, FALL.x + FALL.w / 2 + midOx, y, 62, 'rgba(0,0,0,A)', 0.8);
    [[62, 140], [30, 228], [168, 108], [476, 72]].forEach(([x, y]) => glow(lctx, x + midOx, y, 34, 'rgba(0,0,0,A)', 0.8));
    shafts(lctx, midOx, 'rgba(0,0,0,A)', 0.55);
    sctx.drawImage(LIGHT, 0, 0);
    // 2) additive colored light
    sctx.globalCompositeOperation = 'lighter';
    LAMPS.forEach((x, i) => {
      glow(sctx, x + mainOx, DECK - 52, 46 * flick(i), 'rgba(255,170,70,A)', 0.42);
      sctx.save(); sctx.translate(x + mainOx, DECK + 1); sctx.scale(1, 0.22);                      // warm pool on the deck
      glow(sctx, 0, 0, 52 * flick(i), 'rgba(255,160,60,A)', 0.5); sctx.restore();
      glow(sctx, x + mainOx, DECK - 24, 30, 'rgba(255,170,80,A)', 0.18);                            // railing catch-light
    });
    sctx.save(); sctx.translate(CHAIR_X + mainOx, DECK); sctx.scale(1, 0.25);                        // screen light on the platform floor
    glow(sctx, 0, 0, 90, 'rgba(79,227,209,A)', 0.3); sctx.restore();
    glow(sctx, HANG_LANTERN.x + mainOx, HANG_LANTERN.y + 8, 60, 'rgba(255,170,70,A)', 0.45);
    glow(sctx, SCREEN.x + SCREEN.w / 2 + mainOx, SCREEN.y + 34, 110, 'rgba(79,227,209,A)', 0.26);
    SIDE_SCREENS.forEach(([x, y, w, h]) => glow(sctx, x + w / 2 + mainOx, y + h / 2, 34, 'rgba(79,227,209,A)', 0.18));
    for (let y = FALL.top + 20; y < FALL.bottom; y += 50) glow(sctx, FALL.x + FALL.w / 2 + midOx, y, 46, 'rgba(70,170,240,A)', 0.2);
    glow(sctx, FALL.x + FALL.w / 2 + midOx, FALL.bottom, 60, 'rgba(150,230,255,A)', 0.22);
    [[62, 140], [30, 228], [168, 108], [476, 72]].forEach(([x, y]) => glow(sctx, x + midOx, y, 26, 'rgba(79,227,209,A)', 0.3));
    [[452, 306], [612, 328]].forEach(([x, y]) => glow(sctx, x + mainOx, y, 24, 'rgba(79,227,209,A)', 0.28));
    shafts(sctx, midOx, 'rgba(150,235,230,A)', 0.17 + 0.03 * Math.sin(time * 0.8));
    sctx.globalCompositeOperation = 'source-over';
  }
  function shafts(g, ox, color, a) {
    [[300, 330, 150, 230, 1], [330, 352, 214, 290, 0.8], [346, 364, 266, 330, 0.6]].forEach(([x0, x1, bx0, bx1, k]) => {
      const gr = g.createLinearGradient(0, 0, 0, 300);
      gr.addColorStop(0, color.replace('A', a * k)); gr.addColorStop(1, color.replace('A', 0));
      g.fillStyle = gr; g.beginPath(); g.moveTo(x0 + ox, 8); g.lineTo(x1 + ox, 8); g.lineTo(bx1 + ox, 300); g.lineTo(bx0 + ox, 300); g.closePath(); g.fill();
    });
  }
  function drawParticles(g, mainOx, midOx) {
    g.fillStyle = '#cfefff';
    parts.dust.forEach(p => { const tw = 0.4 + 0.6 * Math.abs(Math.sin(time * 1.3 + p.ph)); g.globalAlpha = tw * 0.7; g.fillRect(Math.round(p.x + midOx * 0.5 + (300 - p.y) * -0.35), Math.round(p.y), 1, 1); });
    g.globalAlpha = 1;
    parts.mist.forEach(p => { g.globalAlpha = (1 - p.age / p.life) * 0.35; g.fillStyle = '#dff6ff'; g.beginPath(); g.arc(p.x + midOx, p.y, p.r + p.age * 4, 0, 7); g.fill(); });
    g.globalAlpha = 1;
    g.fillStyle = '#9fe4ff'; parts.drips.forEach(d => g.fillRect(Math.round(d.x + mainOx), Math.round(d.y), 1, 2));
    parts.splash.forEach(s => g.fillRect(Math.round(s.x + mainOx), Math.round(s.y), 1, 1));
    parts.flies.forEach(b => {
      const x = Math.round(b.x), y = Math.round(b.y), a = 0.45 + 0.55 * Math.abs(Math.sin(time * 2.6 + b.ph));
      g.fillStyle = '#c8ffb0'; g.globalAlpha = a * 0.3; g.fillRect(x - 1, y - 1, 4, 4);
      g.globalAlpha = a; g.fillRect(x, y, 2, 2); g.globalAlpha = 1;
    });
    parts.fog.forEach(f => { const gr = g.createRadialGradient(f.x, f.y, 0, f.x, f.y, f.r); gr.addColorStop(0, `rgba(120,170,200,${f.a})`); gr.addColorStop(1, 'rgba(120,170,200,0)'); g.fillStyle = gr; g.fillRect(f.x - f.r, f.y - f.r * 0.4, f.r * 2, f.r * 0.8); });
  }

  let fpsAcc = 0, fpsN = 0, fps = 60;
  function render() {
    const g = sctx, hi = quality === 'high';
    const ox0 = Math.round(-cam.x * 0.1) - PAD, ox1 = Math.round(-cam.x * 0.3) - PAD, ox2 = Math.round(-cam.x) - PAD, ox3 = Math.round(-cam.x * 1.4) - PAD;
    const midOx = ox1 + PAD, mainOx = ox2 + PAD;
    g.drawImage(L.far, ox0, 0);
    g.drawImage(L.mid, ox1, 0);
    drawPool(g, midOx, mainOx);
    drawWaterfall(g, midOx);
    // chasm depth fog between the pool and the platform
    const ch = g.createLinearGradient(0, DECK + 20, 0, H); ch.addColorStop(0, 'rgba(5,8,16,0)'); ch.addColorStop(1, 'rgba(5,8,16,.75)');
    g.fillStyle = ch; g.fillRect(250 + midOx, DECK + 20, 200, H - DECK);
    g.drawImage(L.main, ox2, 0);
    drawScreens(g, mainOx);
    drawHeroSprite(g, mainOx);
    if (hi) { drawParticles(g, mainOx, midOx); lightingPass(mainOx, midOx); }
    else { g.fillStyle = 'rgba(3,5,14,0.35)'; g.fillRect(0, 0, W, H); }
    g.drawImage(L.fore, ox3, 0);
    // camera zoom toward the center screen
    const z = cam.zoom, k = clamp((z - 1) / 2.6, 0, 1);
    const fx = lerp(W / 2, SCREEN.x + SCREEN.w / 2 + mainOx, k), fy = lerp(H / 2, SCREEN.y + SCREEN.h / 2, k);
    const sw = W / z, sh = H / z, sx = clamp(fx - sw / 2, 0, W - sw), sy = clamp(fy - sh / 2, 0, H - sh);
    vctx.drawImage(S, sx, sy, sw, sh, 0, 0, W, H);
    if (DEBUG) {
      vctx.font = '8px monospace'; vctx.fillStyle = '#ff0'; vctx.fillText(`${fps} fps  zoom ${z.toFixed(2)}  ${quality}`, 4, 10);
      [[ox0, 'far 0.1x'], [ox1, 'mid 0.3x'], [ox2, 'main 1x'], [ox3, 'fore 1.4x']].forEach(([o, n], i) => { vctx.strokeStyle = ['#f0f', '#0ff', '#0f0', '#f80'][i]; vctx.strokeRect(o + 0.5, 12 + i * 3 + 0.5, LW - 1, H - 14 - i * 6); vctx.fillStyle = vctx.strokeStyle; vctx.fillText(n, 6, 22 + i * 10); });
    }
  }

  function frame(now) {
    const dt = Math.max(0, Math.min(0.05, (now - last) / 1000)); last = now;
    update(dt); render();
    document.getElementById('use-prompt')?.classList.toggle('show', state.mode === 'walk' && state.auto == null && nearDesk());
    fpsAcc += dt; fpsN++; if (fpsAcc >= 1) { fps = Math.round(fpsN / fpsAcc); window.LairFPS = fps; fpsAcc = 0; fpsN = 0; }
    requestAnimationFrame(frame);
  }

  // ---------------- integer scaling ----------------
  function fit() {
    const s = Math.max(1, Math.floor(Math.min(innerWidth / W, innerHeight / H)));
    const fill = Math.min(innerWidth / W, innerHeight / H);
    const scale = fill - s > 0.6 && fill >= 1 ? fill : s;   // allow a non-integer fill only when bars would be huge
    view.style.width = Math.round(W * scale) + 'px'; view.style.height = Math.round(H * scale) + 'px';
  }
  addEventListener('resize', fit);

  // ---------------- HUD buttons ----------------
  const qBtn = document.getElementById('btn-quality');
  function applyQuality() { qBtn.textContent = quality === 'high' ? 'Quality: High' : 'Quality: Low'; }
  qBtn.addEventListener('click', () => { quality = quality === 'high' ? 'low' : 'high'; localStorage.setItem('lair-quality-2d', quality); applyQuality(); });
  let audio = null;
  document.getElementById('btn-sound').addEventListener('click', e => {
    if (!audio) {
      const ac = new AudioContext(), len = ac.sampleRate * 4, buf = ac.createBuffer(2, len, ac.sampleRate);
      for (let chn = 0; chn < 2; chn++) { const d = buf.getChannelData(chn); let lst = 0; for (let i = 0; i < len; i++) { const w = Math.random() * 2 - 1; lst = (lst + 0.035 * w) / 1.035; d[i] = lst * 3.2 + w * 0.05; } }
      const src = ac.createBufferSource(); src.buffer = buf; src.loop = true;
      const lp = ac.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 1300;
      const gain = ac.createGain(); gain.gain.value = 0;
      src.connect(lp).connect(gain).connect(ac.destination); src.start();
      audio = { ac, gain, on: false };
    }
    audio.on = !audio.on; audio.ac.resume();
    audio.gain.gain.setTargetAtTime(audio.on ? 0.5 : 0, audio.ac.currentTime, 0.3);
    e.currentTarget.textContent = audio.on ? 'Sound: On' : 'Sound: Off';
  });

  // ---------------- build + start ----------------
  let CHAIR;
  const tb = performance.now();
  L.far = buildFar(); L.mid = buildMid(); L.main = buildMain(); L.fore = buildFore(); CHAIR = buildChair(); buildHero();
  window.LairBuildMs = Math.round(performance.now() - tb);
  fit(); applyQuality();
  requestAnimationFrame(frame);

  // ---------------- API used by the computer UI ----------------
  window.Cave = {
    focusComputer() { if (state.mode === 'walk') autoWalk(true); else focus(); },
    leaveComputer() {
      if (state.mode !== 'focus') return;
      state.mode = 'sit'; cam.tz = 1;
      const tryStand = () => { if (window.LairUI?.claudeBusy) setTimeout(tryStand, 1500); else if (state.mode === 'sit' && !window.LairUI?.away) standUp(); };
      setTimeout(tryStand, 900);
    },
    sitForAutopilot() { if (state.mode === 'walk') autoWalk(false); },
    seatInstant() { hero.x = CHAIR_X; state.mode = 'focus'; state.auto = null; cam.zoom = cam.tz = 3.6; window.LairUI?.open(); },
    standUp,
    get mode() { return state.mode; },
    _hero: hero,
  };
})();
