/* The Lair: third-person pixel cave (640x360 internal, integer-scaled, pixelated).
   The camera follows behind the hooded hero down a stone bridge to the computer; a giant screen hangs above
   the desk. Pseudo-3D in Canvas 2D: a per-pixel floor pass (bridge + platform, lamp light, contact shadow, fog,
   ordered dither) plus depth-sorted billboards (rock pillars, stalactites, lamps, rails, desk, screens, hero).
   Everything is drawn in code at startup. Exposes window.Cave with the API the computer UI uses.
   ?debug shows FPS and camera numbers. ?side loads the old side-view cave (cave2d.js). */
(() => {
  const W = 640, H = 360, F = 280;                 // F: focal length in pixels
  const SPU = 54;                                  // sprite pixels per world unit (hero/chair art scale)
  const DEBUG = new URLSearchParams(location.search).has('debug');
  const view = document.getElementById('cave');
  const vctx = view.getContext('2d');
  view.width = W; view.height = H; vctx.imageSmoothingEnabled = false;
  const S = mk(W, H), sctx = S.getContext('2d'); sctx.imageSmoothingEnabled = false;
  const FLOOR = mk(W, H), fctx = FLOOR.getContext('2d'), fimg = fctx.createImageData(W, H);

  // ---------------- utils ----------------
  function mk(w, h) { const c = document.createElement('canvas'); c.width = w; c.height = h; return c; }
  function mulberry(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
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

  // ---------------- palette ----------------
  const ROCK = ['#05070d', '#090d19', '#0f1526', '#151e34', '#1b2a40', '#24384f', '#2f4a61', '#3e6072', '#55808a'];
  const BACKR = ['#030509', '#060a13', '#0a101d', '#0e1627', '#131d32', '#18263e', '#1f3049'];
  const CRYSTAL = ['#0b3b3c', '#117068', '#1fa596', '#4fe3d1', '#b8fff4'];
  const LEAF = ['#0f2420', '#183a2c', '#24553a', '#3a7444', '#5a9450', '#86b45c'];
  const TEAL = '#4fe3d1', AMBER = '#ffb347', FOGC = [10, 16, 30];
  // hero: a hooded hacker in a long charcoal coat, dark jeans, white-soled sneakers, teal headphones, laptop backpack
  const SUIT = ['#151b27', '#1f2738', '#2b364d', '#3c4a66', '#55658a'];
  const COAT = ['#0a0d0c', '#121816', '#1b2421', '#25322d', '#30413b', '#3f554d', '#526e64'];
  const SHOE = ['#8d96a1', '#1a1f29', '#2c3443', '#d7dde5'];
  const PHONE = ['#0d1416', '#1fa596', '#4fe3d1'];
  const PACK = ['#07090c', '#14181f', '#1e2430', '#2c3444'];
  const HAND = ['#6e4a32', '#a8775a', '#c99a7c'];

  // ---------------- painting helpers ----------------
  function mask(w, h, draw) { const c = mk(w, h), g = c.getContext('2d'); g.fillStyle = '#fff'; draw(g); return c; }
  function texturize(maskCanvas, ramp, o = {}) {
    const { cell = 22, light = [-0.55, -0.83], base = 0.48, contrast = 1.15, depthFade = 0.25, ox = 0, oy = 0, rim = 0.3, cracks = 0.12, noise = 0.34, stretch = 2.6 } = o;
    const w = maskCanvas.width, h = maskCanvas.height, md = maskCanvas.getContext('2d').getImageData(0, 0, w, h).data;
    const out = mk(w, h), g = out.getContext('2d'), img = g.createImageData(w, h), d = img.data, cols = ramp.map(rgb), n = ramp.length;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4; if (md[i + 3] < 100) continue;
      const wx = x + ox + (fbm(x * 0.05, y * 0.05, 2) - 0.5) * 10, wy = (y + oy) * stretch, c = worley(wx, wy, cell);
      let v = base + (hash(c.id, 7) - 0.5) * 0.34;
      const lx = (wx - c.px) / cell, ly = (wy - c.py) / cell;
      v += -(lx * light[0] + ly * light[1]) * 0.36 * contrast;
      if (ly < -0.25) v += 0.12;
      if (ly > 0.45) v -= 0.14;
      if (c.f2 - c.f1 < 1.4 && hash(c.id, 3) < 0.7) v -= cracks;
      v += (fbm(wx * 0.08, wy * 0.04, 3) - 0.5) * noise;
      if (y > 1 && md[i - w * 8 + 3] < 100) v += rim;
      if (y < h - 2 && md[i + w * 8 + 3] < 100) v -= 0.18;
      const side = light[0] < 0 ? -8 : 8;                                       // rim on the lit side
      if (x > 1 && x < w - 2 && md[i + side + 3] < 100) v += rim * 0.6;
      v -= (y / h) * depthFade;
      v += BAYER[(y & 3) * 4 + (x & 3)] * 0.16;
      const k = cols[clamp(Math.round(v * (n - 1)), 0, n - 1)];
      d[i] = k[0]; d[i + 1] = k[1]; d[i + 2] = k[2]; d[i + 3] = 255;
    }
    g.putImageData(img, 0, 0);
    return out;
  }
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
    const steps = 9;
    for (let i = 1; i <= steps; i++) { const t = i / steps, ww = (1 - t) ** 1.25 * w / 2; g.lineTo(x - ww + (hash(seed, i) - 0.5) * 2, y + len * t); }
    for (let i = steps; i >= 0; i--) { const t = i / steps, ww = (1 - t) ** 1.25 * w / 2; g.lineTo(x + ww + (hash(seed + 5, i) - 0.5) * 2, y + len * t); }
    g.closePath(); g.fill();
  }
  function crystal(g, x, y, s, seed) {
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
      if (i % 3 === 0) { const side = r() < 0.5 ? -1 : 1; g.fillStyle = LEAF[2 + (r() * 3 | 0)]; g.fillRect(Math.round(cx) + side, y + i, 2, 1); }
    }
  }
  function fogged(c, levels = [0, 0.3, 0.55, 0.75]) {   // pre-fogged copies for depth
    return levels.map(a => {
      if (!a) return c;
      const o = mk(c.width, c.height), g = o.getContext('2d');
      g.drawImage(c, 0, 0); g.globalCompositeOperation = 'source-atop';
      g.fillStyle = `rgba(${FOGC[0]},${FOGC[1]},${FOGC[2]},${a})`; g.fillRect(0, 0, o.width, o.height);
      return o;
    });
  }
  function glow(g, x, y, r, color, a) {
    if (r < 1) return;
    const gr = g.createRadialGradient(x, y, 0, x, y, r);
    gr.addColorStop(0, color.replace('A', a)); gr.addColorStop(1, color.replace('A', 0));
    g.fillStyle = gr; g.fillRect(x - r, y - r, r * 2, r * 2);
  }

  // ---------------- 3x5 pixel font ----------------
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
  function text(g, s, x, y, color, sc = 1) {
    g.fillStyle = color;
    [...String(s).toUpperCase()].forEach((ch, k) => {
      const f = FONT[ch] || FONT[' '];
      for (let j = 0; j < 5; j++) for (let i = 0; i < 3; i++) if (f[j * 3 + i] === '1') g.fillRect(x + (k * 4 + i) * sc, y + j * sc, sc, sc);
    });
  }

  // ---------------- world (units ~ meters; +z is away from the camera, +y up) ----------------
  const BR = { half: 1.95, z1: 36.4, thick: 0.5 };                 // bridge from z=0 to z1
  const PLAT = { cz: 46, rx: 9, rz: 10.5, z0: 35.6, thick: 0.9 };  // elliptical platform
  const DESK = { z0: 48.2, z1: 49.3, hw: 2.6, top: 0.92 };
  const CHAIR_Z = 47.15, SEAT_Z = 47.35, STAND_Z = 46.5;
  const GS = { z: 51.5, x0: -8, x1: 8, y0: 2.4, y1: 9.4 };          // the giant screen above the computer
  const LAMPS = [[-2.2, 6], [2.2, 13], [-2.2, 20], [2.2, 27], [-2.2, 34], [-6.6, 40.5], [6.6, 40.5]];
  const LX = LAMPS.map(l => l[0]), LZ = LAMPS.map(l => l[1]);
  const TOWERS = [-4.4, 4.4];
  const FALL = { x: -16.5, z: 27, w: 3.2, y0: -16, y1: 13 };
  const BACK_Z = 62;

  // ---------------- camera + projection ----------------
  const cam = { x: 0, z: -3.7, h: 2.6, hor: 118 };
  function proj(x, y, z) {
    const dz = z - cam.z; if (dz < 0.3) return null;
    const s = F / dz; return [W / 2 + (x - cam.x) * s, cam.hor + (cam.h - y) * s, s, dz];
  }
  // billboard: image whose bottom-center sits at (x, y, z), size in world units
  function bb(g, img, x, y, z, wu, hu) {
    const p = proj(x, y, z); if (!p) return null;
    const w = wu * p[2], h = hu * p[2], l = p[0] - w / 2, t = p[1] - h;
    if (l > W || l + w < 0 || t > H || t + h < 0) return null;
    g.drawImage(img, Math.round(l), Math.round(t), Math.round(w), Math.round(h));
    return p;
  }

  // ---------------- build: backdrop, rock, stalactites ----------------
  const ART = {};
  function buildBack() {   // far wall plane at z=BACK_Z, x -80..80, y 40..-30 (4 px per unit)
    const w = 640, h = 280;
    const m = mask(w, h, g => g.fillRect(0, 0, w, h));
    const c = texturize(m, BACKR, { cell: 18, stretch: 2.2, depthFade: 0.1, base: 0.5, rim: 0, noise: 0.4 });
    const g = c.getContext('2d');
    // dark recess behind the giant screen
    let gr = g.createRadialGradient(320, 140, 10, 320, 140, 170);
    gr.addColorStop(0, 'rgba(1,2,6,.85)'); gr.addColorStop(1, 'rgba(1,2,6,0)'); g.fillStyle = gr; g.fillRect(0, 0, w, h);
    // abyss below, ceiling above
    gr = g.createLinearGradient(0, 168, 0, h); gr.addColorStop(0, 'rgba(2,3,8,0)'); gr.addColorStop(1, 'rgba(2,3,8,.95)'); g.fillStyle = gr; g.fillRect(0, 168, w, h - 168);
    gr = g.createLinearGradient(0, 0, 0, 70); gr.addColorStop(0, 'rgba(2,3,8,.8)'); gr.addColorStop(1, 'rgba(2,3,8,0)'); g.fillStyle = gr; g.fillRect(0, 0, w, 70);
    ART.backCrystals = [[96, 150], [548, 140], [186, 208], [470, 214], [40, 96], [610, 104]];
    ART.backCrystals.forEach(([x, y], i) => crystal(g, x, y, 9, 40 + i));
    for (let i = 0; i < 26; i++) vine(g, 20 + i * 24 + (hash(i, 9) * 10 | 0), 0, 18 + (hash(i, 4) * 40 | 0), i + 3);
    return c;
  }
  function buildPillar(seed, lightFromRight) {   // 70 x 280 px, 6.5u x 26u
    const w = 70, h = 280;
    const m = mask(w, h, g => {
      const L = [], R = [];
      for (let i = 0; i <= 32; i++) {
        const t = i / 32, y = t * h, prof = 0.5 + 0.5 * Math.min(1, Math.pow(Math.abs(t - 0.46) * 2.1, 1.7));
        const half = (w / 2 - 3) * prof;
        L.push([w / 2 - half + (fbm(t * 7, seed) - 0.5) * 12, y]);
        R.unshift([w / 2 + half + (fbm(t * 7, seed + 11) - 0.5) * 12, y]);
      }
      poly(g, L.concat(R));
    });
    const c = texturize(m, ROCK, { cell: 13, stretch: 1.5, light: lightFromRight ? [0.6, -0.8] : [-0.6, -0.8], ox: seed * 37, depthFade: 0.5, base: 0.46 });
    const g = c.getContext('2d'), r = mulberry(seed);
    if (r() < 0.6) crystal(g, w / 2 + (r() - 0.5) * 20, 150 + r() * 40, 8, seed + 3);
    for (let i = 0; i < 3; i++) if (r() < 0.6) vine(g, 12 + r() * 46, 0, 20 + r() * 50, seed * 7 + i);
    return fogged(c);
  }
  function buildStal(seed) {   // 28 x 96 px, 2.6u x 9u
    const w = 28, h = 96, m = mask(w, h, g => stalactite(g, w / 2, 0, w - 2, h - 2, seed));
    return fogged(texturize(m, ROCK, { cell: 7, stretch: 0.7, ox: seed * 13, depthFade: -0.25, base: 0.44 }));
  }
  function buildMass(side) {   // rock wall flanking the platform: plane at z=37.5, |x| 13..63, y 40..-30 (4 px/u)
    const w = 200, h = 280;
    const m = mask(w, h, g => {
      const inner = jag(side < 0 ? w - 4 : 4, 0, side < 0 ? w - 4 : 4, h, 10, 14, side < 0 ? 3 : 8);
      const pts = inner.map(([x, y]) => [x + (side < 0 ? -1 : 1) * 12 * Math.sin(y / h * Math.PI * 1.4), y]);
      poly(g, side < 0 ? [[0, 0], ...pts, [0, h]] : [[w, 0], ...pts, [w, h]]);
    });
    const c = texturize(m, ROCK, { cell: 16, stretch: 2, light: side < 0 ? [0.6, -0.8] : [-0.6, -0.8], ox: side * 91, depthFade: 0.6, base: 0.42 });
    const g = c.getContext('2d');
    crystal(g, side < 0 ? 168 : 32, 150, 10, side < 0 ? 71 : 72);
    return fogged(c);
  }

  // ---------------- build: hero (seen from behind, backlit by the screens) ----------------
  function rect(g, x, y, w, h, c) { if (w <= 0 || h <= 0) return; g.fillStyle = c; g.fillRect(Math.round(x), Math.round(y), Math.round(w), Math.round(h)); }
  function finish(c) {
    // teal rim light from the screens ahead (top edges + sides), then a 1px dark outline
    const g = c.getContext('2d'), w = c.width, h = c.height, img = g.getImageData(0, 0, w, h), d = img.data, src = new Uint8ClampedArray(d);
    const A = (x, y) => (x < 0 || y < 0 || x >= w || y >= h) ? 0 : src[(y * w + x) * 4 + 3];
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4; if (!src[i + 3]) continue;
      let k = 0;
      if (!A(x, y - 1)) k = 0.6; else if (!A(x - 1, y) || !A(x + 1, y)) k = 0.38; else if (!A(x, y - 2)) k = 0.22;
      if (k) { d[i] += (120 - d[i]) * k; d[i + 1] += (245 - d[i + 1]) * k; d[i + 2] += (228 - d[i + 2]) * k; }
    }
    g.putImageData(img, 0, 0);
    const o = mk(w, h), og = o.getContext('2d'); og.fillStyle = '#04050a';
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (!A(x, y) && (A(x - 1, y) || A(x + 1, y) || A(x, y - 1) || A(x, y + 1))) og.fillRect(x, y, 1, 1);
    og.drawImage(c, 0, 0);
    return o;
  }
  function drawHood(g, hx, hy) {   // back of the head: a rounded hoodie hood with a teal headphone band over it
    g.fillStyle = COAT[3];
    g.beginPath(); g.ellipse(hx, hy + 7, 7.5, 9, 0, 0, Math.PI * 2); g.fill();
    poly(g, [[hx - 7, hy + 9], [hx, hy - 3], [hx + 7, hy + 9]]);                // soft point at the back of the hood
    rect(g, hx - 6, hy + 13, 12, 5, COAT[3]);
    g.fillStyle = COAT[4]; g.beginPath(); g.ellipse(hx - 2, hy + 5, 3.5, 5, 0, 0, Math.PI * 2); g.fill();
    rect(g, hx + 3, hy + 6, 3, 8, COAT[2]);                                       // shadow side
    rect(g, hx - 1, hy + 2, 2, 14, COAT[2]);                                      // center seam
    // headphones: band over the top, ear cups on both sides
    rect(g, hx - 8, hy + 3, 16, 2, PHONE[1]); rect(g, hx - 8, hy + 3, 16, 1, PHONE[2]);
    rect(g, hx - 10, hy + 5, 3, 7, PHONE[0]); rect(g, hx + 7, hy + 5, 3, 7, PHONE[0]);
    rect(g, hx - 10, hy + 6, 1, 4, PHONE[2]); rect(g, hx + 9, hy + 6, 1, 4, PHONE[1]);
  }
  function drawCoat(g, p, tx, cx) {   // long coat: straight hem, back vent, teal piping
    const top = 18 + p.bob, sh = 25 + p.bob, bot = p.capeBot + p.bob;
    const flare = p.flare * 0.35, lw = 8, sw2 = 17, waist = 14, bw = 17 + flare;
    for (let y = top; y <= bot; y++) {
      let half, center;
      if (y < sh) { const t = (y - top) / (sh - top); half = lerp(lw, sw2, Math.sqrt(t)); center = tx; }
      else {
        const t = (y - sh) / Math.max(1, bot - sh);
        half = t < 0.4 ? lerp(sw2, waist, t / 0.4) : lerp(waist, bw, (t - 0.4) / 0.6);
        center = lerp(tx, cx - p.sway * 1.2 + Math.sin(p.ph + t * 2) * p.wave * 0.6, t);
      }
      const L = center - half, R = center + half, vent = y > bot - 16 ? 1 + (y - (bot - 16)) * 0.12 * (1 + p.wave * 0.3) : 0;
      for (let x = Math.floor(L); x <= Math.ceil(R); x++) {
        const u = (x - L) / (R - L); if (u < 0 || u > 1) continue;
        if (vent && Math.abs(x - center) < vent) continue;                       // the back vent opens as he walks
        const fold = Math.sin(u * Math.PI * 3 + 0.4 + p.sway * 0.4 + Math.sin(p.ph) * 0.3 * p.wave);
        let k = fold > 0.6 ? 4 : fold > 0 ? 3 : fold < -0.6 ? 1 : 2;
        if (y < sh + 3) k = y < top + 2 ? 4 : 5;                                 // light across the shoulders
        if (u < 0.06 || u > 0.94) k = Math.max(0, k - 1);
        g.fillStyle = COAT[k]; g.fillRect(x, y, 1, 1);
      }
      if (y >= bot - 1) { g.fillStyle = y === bot ? CRYSTAL[2] : CRYSTAL[1]; for (let x = Math.ceil(L); x <= Math.floor(R); x++) if (!vent || Math.abs(x - center) >= vent) g.fillRect(x, y, 1, 1); }
    }
  }
  function drawPack(g, tx, ty) {   // laptop backpack with a teal status strip
    rect(g, tx - 9, ty + 6, 18, 20, PACK[1]); rect(g, tx - 9, ty + 6, 18, 2, PACK[2]); rect(g, tx + 5, ty + 8, 4, 18, PACK[0]);
    rect(g, tx - 7, ty + 13, 14, 1, PACK[0]); rect(g, tx - 6, ty + 18, 12, 6, PACK[2]); rect(g, tx - 6, ty + 18, 12, 1, PACK[3]);
    rect(g, tx - 4, ty + 10, 8, 1, TEAL);
  }
  function drawHeroBack(p) {   // 72 x 112, feet at y=110
    const c = mk(72, 112), g = c.getContext('2d'), cx = 36, gy = 110, tx = cx + Math.round(p.sway), bob = p.bob;
    // legs (dark jeans) + sneakers
    [-1, 1].forEach(s => {
      const lift = s < 0 ? p.liftL : p.liftR, lx = cx + s * 6 + Math.round(p.sway * 0.4);
      const kneeY = 80 + bob - lift * 0.6;
      rect(g, lx - 4, 52 + bob, 9, gy - 6 - lift - 52 - bob, SUIT[2]);
      rect(g, s < 0 ? lx - 4 : lx + 3, 52 + bob, 2, gy - 6 - lift - 52 - bob, SUIT[1]);
      rect(g, lx - 2, kneeY - 4, 2, 6, SUIT[3]);
      rect(g, lx - 5, gy - 6 - lift, 11, 5, SHOE[1]); rect(g, lx - 5, gy - 6 - lift, 11, 1, SHOE[2]);
      rect(g, lx - 5, gy - 2 - lift, 11, 2, lift > 1 ? SHOE[3] : SHOE[0]);           // white sole shows when the heel lifts
    });
    // hoodie torso + sleeves (mostly under the coat)
    const ty = 22 + bob;
    g.fillStyle = SUIT[2]; poly(g, [[tx - 14, ty], [tx + 14, ty], [tx + 11, ty + 30], [tx - 11, ty + 30]]);
    [-1, 1].forEach(s => {
      const a = p.arm * s, ax = tx + s * 16;
      rect(g, ax - 3, ty + 2 + a, 7, 26, COAT[2]); rect(g, s < 0 ? ax - 3 : ax + 2, ty + 2 + a, 2, 26, COAT[1]);
      rect(g, ax - 2, ty + 27 + a, 5, 5, HAND[1]); rect(g, ax - 2, ty + 27 + a, 5, 1, HAND[2]);
    });
    drawCoat(g, p, tx, cx);
    drawPack(g, tx, ty);
    drawHood(g, tx, 5 + bob);
    return finish(c);
  }
  function drawHeroSit(f) {   // 72 x 84, floor at y=84; seated, typing, seen from behind
    const c = mk(72, 84), g = c.getContext('2d'), cx = 36, tap = [0, 1, 0, -1][f];
    [-1, 1].forEach(s => {
      const k = s * tap;
      g.strokeStyle = COAT[2]; g.lineWidth = 6; g.lineCap = 'round';
      g.beginPath(); g.moveTo(cx + s * 13, 27); g.lineTo(cx + s * 23, 44 + k); g.stroke();
      g.strokeStyle = COAT[3]; g.lineWidth = 5;
      g.beginPath(); g.moveTo(cx + s * 23, 44 + k); g.lineTo(cx + s * 16, 37 + k); g.stroke();
      rect(g, cx + s * 16 - 1, 36 + k, 3, 3, HAND[1]);
    });
    drawCoat(g, { bob: 0, capeBot: 64, flare: 0, sway: 0, ph: f, wave: 0 }, cx, cx);
    drawPack(g, cx, 22);
    drawHood(g, cx + (f === 2 ? 1 : 0), 7);
    return finish(c);
  }
  function buildChair() {   // 72 x 84 (same frame as the seated sprite), seen from behind
    const c = mk(72, 84), g = c.getContext('2d');
    rect(g, 10, 57, 52, 6, '#10131c'); rect(g, 10, 57, 52, 1, '#262c3c');                 // seat edge
    rect(g, 34, 63, 4, 13, '#0c0e14'); rect(g, 34, 63, 1, 13, '#2a3040');                  // gas post
    g.fillStyle = '#0c0e14'; poly(g, [[36, 75], [12, 80], [12, 82], [36, 78], [60, 82], [60, 80]]);
    [[12, 81], [60, 81], [24, 82], [48, 82]].forEach(([x, y]) => rect(g, x - 2, y, 4, 2, '#05060a'));
    g.fillStyle = '#141824'; g.beginPath(); g.roundRect(15, 30, 42, 30, 6); g.fill();        // low back
    g.fillStyle = '#1d2333'; g.beginPath(); g.roundRect(15, 30, 42, 4, [6, 6, 0, 0]); g.fill();
    for (let x = 24; x <= 48; x += 8) rect(g, x, 35, 1, 22, '#0d1019');                     // tufted stitching
    rect(g, 15, 44, 42, 1, '#0d1019');
    rect(g, 17, 31, 38, 1, '#3a6a72');                                                      // teal piping catching the screen light
    return finish(c);
  }
  const SPR = { idle: [[], [], []], walk: [[], [], []], run: [[], [], []], sit: [] };
  function buildHero() {
    [-1, 0, 1].forEach(lean => {
      const L = lean + 1, sway = lean * 2;
      for (let i = 0; i < 4; i++) { const ph = i / 4 * Math.PI * 2; SPR.idle[L].push(drawHeroBack({ ph, liftL: 0, liftR: 0, bob: i >= 2 ? 1 : 0, sway, arm: 0, capeBot: 97, flare: 0, wave: 0.5 })); }
      for (let i = 0; i < 8; i++) {
        const ph = i / 8 * Math.PI * 2, s = Math.sin(ph);
        SPR.walk[L].push(drawHeroBack({ ph, liftL: Math.max(0, s) * 4, liftR: Math.max(0, -s) * 4, bob: Math.abs(Math.cos(ph)) > 0.7 ? 1 : 0, sway, arm: s * 2, capeBot: 92 + Math.round(Math.abs(s)), flare: 2 + Math.abs(s), wave: 1.3 }));
        SPR.run[L].push(drawHeroBack({ ph, liftL: Math.max(0, s) * 7, liftR: Math.max(0, -s) * 7, bob: Math.abs(Math.cos(ph)) > 0.7 ? 2 : 0, sway: sway * 1.5, arm: s * 4, capeBot: 74 + Math.round(Math.sin(ph * 2) * 3), flare: 9, wave: 2.6 }));
      }
    });
    for (let f = 0; f < 4; f++) SPR.sit.push(drawHeroSit(f));
  }

  // ---------------- the robot sidekick (= Codex, the second reviewer) ----------------
  // boxy steel-blue robot: antenna with an amber tip, dark visor with teal eyes, chest screen, amber claw hands.
  // 56 x 92, feet at y=90.
  const METAL = ['#151c28', '#253043', '#3a485e', '#56677f', '#7f91aa', '#b6c4d8'];
  const ORNG = ['#5e2c06', '#a9540d', '#f08a24', '#ffc27a'];
  const VOID = '#05070c';
  function drawSidekick(p) {   // p: { back, ph, liftL, liftR, bob, arm, type }
    const c = mk(56, 92), g = c.getContext('2d'), cx = 28, gy = 90, b = p.bob, blink = Math.sin(p.ph * 2) > 0.2;
    // legs: piston thighs, knee joints, wide feet
    [-1, 1].forEach(s => {
      const lift = s < 0 ? p.liftL : p.liftR, lx = cx + s * 6, knee = 70 + b - lift * 0.5, foot = gy - 4 - lift;
      rect(g, lx - 2, 55 + b, 4, knee - 55 - b, METAL[1]); rect(g, lx - 2, 55 + b, 1, knee - 55 - b, METAL[3]);
      g.fillStyle = METAL[4]; g.beginPath(); g.arc(lx, knee, 3, 0, Math.PI * 2); g.fill();
      rect(g, lx - 3, knee + 2, 6, foot - knee - 2, METAL[3]); rect(g, s < 0 ? lx - 3 : lx + 2, knee + 2, 1, foot - knee - 2, METAL[2]);
      rect(g, lx - 5, foot, 10, 4, METAL[2]); rect(g, lx - 5, foot, 10, 1, ORNG[2]);
    });
    rect(g, cx - 9, 50 + b, 18, 6, METAL[1]); rect(g, cx - 9, 50 + b, 18, 1, METAL[3]);   // hip block
    // torso
    const ty = 26 + b;
    g.fillStyle = METAL[3]; g.beginPath(); g.roundRect(cx - 12, ty, 24, 25, 4); g.fill();
    rect(g, cx - 11, ty + 1, 22, 2, METAL[5]); rect(g, cx - 12, ty + 4, 2, 18, METAL[4]); rect(g, cx + 7, ty + 4, 5, 19, METAL[2]);
    if (!p.back) {   // chest screen with a review progress bar, amber status light
      rect(g, cx - 8, ty + 6, 14, 9, VOID); rect(g, cx - 8, ty + 6, 14, 1, METAL[1]);
      rect(g, cx - 6, ty + 8, 4 + (Math.round(p.ph * 2) % 6), 1, TEAL); rect(g, cx - 6, ty + 11, 8, 1, CRYSTAL[2]);
      rect(g, cx + 7, ty + 17, 2, 2, blink ? ORNG[3] : ORNG[1]);
      for (let i = 0; i < 3; i++) rect(g, cx - 7 + i * 4, ty + 19, 2, 2, METAL[1]);
    } else {         // vents and a battery pack on the back
      for (let i = 0; i < 4; i++) rect(g, cx - 7, ty + 6 + i * 3, 14, 1, METAL[1]);
      rect(g, cx - 5, ty + 18, 10, 5, METAL[1]); rect(g, cx - 4, ty + 19, 3, 3, TEAL);
    }
    // arms: shoulder balls, steel arms, amber claws
    [-1, 1].forEach(s => {
      const ax = cx + s * 15, a = p.type ? 0 : p.arm * s;
      g.fillStyle = METAL[4]; g.beginPath(); g.arc(cx + s * 13, ty + 4, 4, 0, Math.PI * 2); g.fill();
      if (p.type) {   // reaching forward to the console keyboard (seen from behind)
        rect(g, ax - 2, ty + 4, 5, 9, METAL[2]); rect(g, cx + s * 9 - 3, ty + 11 + (s * p.ph > 0 ? 1 : 0), 6, 4, ORNG[1]);
      } else {
        rect(g, ax - 2, ty + 5 + a, 5, 17, METAL[s < 0 ? 3 : 2]); rect(g, ax - 2, ty + 12 + a, 5, 1, METAL[1]);
        rect(g, ax - 3, ty + 21 + a, 6, 3, ORNG[1]); rect(g, ax - 3, ty + 21 + a, 6, 1, ORNG[2]);
        rect(g, ax - 3, ty + 24 + a, 2, 2, ORNG[1]); rect(g, ax + 1, ty + 24 + a, 2, 2, ORNG[1]);
      }
    });
    // neck + head
    const hx = cx, hy = 6 + b;
    rect(g, hx - 2, hy + 18, 4, 3, METAL[1]);
    rect(g, hx, hy - 3, 1, 7, METAL[4]);                                                   // antenna
    g.fillStyle = blink ? ORNG[3] : ORNG[2]; g.beginPath(); g.arc(hx + 0.5, hy - 3, 2, 0, Math.PI * 2); g.fill();
    g.fillStyle = METAL[3]; g.beginPath(); g.roundRect(hx - 10, hy + 3, 20, 16, 3); g.fill();
    rect(g, hx - 9, hy + 4, 18, 2, METAL[5]); rect(g, hx + 6, hy + 6, 4, 12, METAL[2]);
    rect(g, hx - 12, hy + 8, 2, 7, METAL[1]); rect(g, hx + 10, hy + 8, 2, 7, METAL[1]);    // ear bolts
    if (!p.back) {
      rect(g, hx - 8, hy + 8, 16, 6, VOID);                                                  // visor
      rect(g, hx - 6, hy + 10, 3, 2, blink ? TEAL : CRYSTAL[3]); rect(g, hx + 3, hy + 10, 3, 2, blink ? TEAL : CRYSTAL[3]);
      for (let i = 0; i < 3; i++) rect(g, hx - 4 + i * 3, hy + 16, 2, 1, METAL[1]);          // speaker grille
    } else {
      rect(g, hx - 6, hy + 9, 12, 6, METAL[2]); rect(g, hx - 5, hy + 10, 1, 1, METAL[4]); rect(g, hx + 4, hy + 10, 1, 1, METAL[4]);
    }
    return finish(c);
  }
  const RSPR = { idle: [], walk: [], walkBack: [], type: [] };
  function buildSidekick() {
    for (let i = 0; i < 2; i++) RSPR.idle.push(drawSidekick({ back: false, ph: i * 3, liftL: 0, liftR: 0, bob: i, arm: 0 }));
    for (let i = 0; i < 6; i++) {
      const ph = i / 6 * Math.PI * 2, s = Math.sin(ph), q = { ph, liftL: Math.max(0, s) * 3, liftR: Math.max(0, -s) * 3, bob: Math.abs(Math.cos(ph)) > 0.7 ? 1 : 0, arm: s * 2 };
      RSPR.walk.push(drawSidekick({ ...q, back: false })); RSPR.walkBack.push(drawSidekick({ ...q, back: true }));
    }
    for (let i = 0; i < 2; i++) RSPR.type.push(drawSidekick({ back: true, ph: i ? 1 : -1, liftL: 0, liftR: 0, bob: 0, arm: 0, type: true }));
  }

  // ---------------- screens (painted every frame into small canvases) ----------------
  const GSC = mk(256, 112), gsx = GSC.getContext('2d');
  const MON = mk(48, 28), monx = MON.getContext('2d');
  const LOG = ['SCAN SIMPLIFY LIST', 'SCORE FIT 0-100', 'TAILOR RESUME', 'CHECK ATS FORM', 'QUEUE NEEDS ME', 'DRAFT EMAIL', 'WAIT QUIET HOURS', 'CHECK REPLIES', 'INGEST EVERY 2H', 'SNAPSHOT SAVED'];
  function paintScreens() {
    const g = gsx, U = window.LairUI || {}, st = U.status || {}, ap = st.autopilot || {}, s = U.stats || {};
    const busy = U.agentBusy || ap.away || U.claudeBusy;
    g.fillStyle = '#03100f'; g.fillRect(0, 0, 256, 112);
    g.fillStyle = 'rgba(79,227,209,.05)';
    for (let x = 0; x < 256; x += 12) g.fillRect(x, 0, 1, 112);
    for (let y = 0; y < 112; y += 12) g.fillRect(0, y, 256, 1);
    g.fillStyle = '#0b2a27'; g.fillRect(0, 0, 256, 11);
    text(g, 'THE LAIR', 5, 3, TEAL); text(g, busy ? 'AUTOPILOT WORKING' : 'COMPUTER ONLINE', 46, 3, '#7fdcd0');
    const d = new Date(), pad = n => String(n).padStart(2, '0');
    text(g, `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`, 256 - 36, 3, '#e9fffb');
    const apTxt = ap.paused ? 'PAUSED' : ap.away ? 'WORKING' : 'ON', apCol = ap.paused ? '#ffcf6b' : '#6be3a0';
    text(g, 'APPLIED', 8, 17, '#7fdcd0'); text(g, String(s.applied ?? 0), 8, 25, '#e9fffb', 3);
    text(g, 'AUTOPILOT', 8, 47, '#7fdcd0'); text(g, apTxt, 8, 55, apCol, 2);
    g.fillStyle = apCol; if ((time * 2 | 0) % 2 || !busy) g.fillRect(48, 47, 3, 3);
    text(g, 'COST / MONTH', 8, 71, '#7fdcd0'); text(g, `$${(st.spend?.month ?? 0).toFixed(2)}`, 8, 79, '#e9fffb', 2);
    text(g, `JOBS ${s.total ?? 0}  NEW ${s.new ?? 0}`, 8, 99, '#7fdcd0');
    g.fillStyle = '#0d3a35'; g.fillRect(100, 16, 1, 90);
    // live graph
    g.fillStyle = '#062421'; g.fillRect(108, 17, 140, 44);
    const sp = busy ? 3 : 0.8;
    for (let i = 0; i < 140; i++) {
      const v = Math.sin(i * 0.09 + time * sp) * 7 + Math.sin(i * 0.23 + time * sp * 1.7) * 4 + Math.sin(i * 0.031) * 6;
      const y = Math.round(40 - v);
      g.fillStyle = 'rgba(79,227,209,.18)'; g.fillRect(108 + i, y, 1, 60 - y);
      g.fillStyle = TEAL; g.fillRect(108 + i, y, 1, 1);
    }
    text(g, 'ACTIVITY', 111, 19, '#7fdcd0');
    // scrolling log
    const step = Math.floor(time * (busy ? 2.2 : 0.6));
    for (let r = 0; r < 6; r++) {
      const line = LOG[(step + r) % LOG.length], y = 66 + r * 7;
      text(g, '>', 108, y, r === 5 ? '#e9fffb' : '#1fa596'); text(g, line, 116, y, r === 5 ? '#e9fffb' : '#1fa596');
      if (r === 5 && (time * 3 | 0) % 2) { g.fillStyle = '#e9fffb'; g.fillRect(116 + line.length * 4, y, 3, 5); }
    }
    g.fillStyle = 'rgba(0,0,0,.2)'; for (let y = 0; y < 112; y += 2) g.fillRect(0, y, 256, 1);
    const sweep = (time * 30) % 140 - 14; g.fillStyle = 'rgba(180,255,245,.05)'; g.fillRect(0, sweep, 256, 6);
    // desk monitor
    const m = monx; m.fillStyle = '#04110f'; m.fillRect(0, 0, 48, 28);
    for (let r = 0; r < 7; r++) { const len = 6 + ((r * 7 + Math.floor(time * (busy ? 6 : 1.5))) * 13) % 34; m.fillStyle = r % 3 ? '#1fa596' : TEAL; m.fillRect(3, 3 + r * 3, len, 1); }
  }

  // ---------------- state ----------------
  const hero = { x: 0, z: 1.5, vx: 0, vz: 0, anim: 0, mode: 'idle', lean: 0 };
  const state = { mode: 'walk', auto: null, openUI: false, opened: false };   // walk | sit | focus
  // Sidekick = Codex: follows you around, runs to his console (right tower) while Codex reviews, then reports the verdict
  const sidekick = { x: 1.3, z: 2.4, vx: 0, vz: 0, anim: 0, mode: 'idle', back: false, say: '', sayUntil: 0, lastAt: null, quipAt: 25 };
  const SIDEKICK_DESK = { x: 4.4, z: 48.75 }, SIDEKICK_WAIT = { x: 3.7, z: 46.4 };
  const VERDICT_LINE = { ok: 'LOOKS GOOD!', fix: 'FOUND SOME FIXES', block: 'BLOCKED IT!', error: 'CODEX IS DOWN' };
  const QUIPS = ['READY WHEN YOU ARE', 'I CHECK EVERY RESUME', 'NO MADE-UP FACTS', 'ATS SCORE 90+'];
  const keys = new Set();
  let quality = localStorage.getItem('lair-quality-2d') || 'high', last = performance.now(), time = 0;
  let giantRect = null, deskRect = null;
  const parts = { dust: [], flies: [], mist: [] };
  for (let i = 0; i < 90; i++) parts.dust.push({ x: (Math.random() - 0.5) * 14, y: Math.random() * 6, z: 1 + Math.random() * 26, ph: Math.random() * 6 });
  for (let i = 0; i < 8; i++) parts.mist.push({ x: Math.random() * W, y: 0.55 + Math.random() * 0.4, r: 70 + Math.random() * 80, v: 3 + Math.random() * 6, a: 0.05 + Math.random() * 0.05 });
  let nextFly = 8;

  function pose() {
    if (state.mode === 'focus') return { x: 0, z: GS.z - 7.47, h: (GS.y0 + GS.y1) / 2, hor: 180 };
    if (state.mode === 'sit') return { x: 0, z: SEAT_Z - 6.3, h: 3.0, hor: 192 };
    const a = clamp((hero.z - 28) / 16, 0, 1), e = a * a * (3 - 2 * a);    // tilt up toward the giant screen near the platform
    return { x: hero.x * 0.7, z: hero.z - 5.2, h: 2.6 + e * 0.5, hor: 118 + e * 42 };
  }

  // ---------------- input ----------------
  const typing = () => /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '');
  const inUI = () => document.body.classList.contains('ui-open');
  addEventListener('keydown', e => {
    if (typing() || inUI()) return;
    const k = e.key.toLowerCase();
    if (['arrowleft', 'arrowright', 'arrowup', 'arrowdown', ' '].includes(k)) e.preventDefault();
    if (k === 'e' && state.mode === 'walk' && nearDesk()) { autoWalk(true); return; }
    keys.add(k);
  });
  addEventListener('keyup', e => keys.delete(e.key.toLowerCase()));
  addEventListener('blur', () => keys.clear());
  view.addEventListener('click', e => {
    if (inUI() || state.mode !== 'walk') return;
    const r = view.getBoundingClientRect(), sx = (e.clientX - r.left) / r.width * W, sy = (e.clientY - r.top) / r.height * H;
    const hit = q => q && sx >= q.x && sx <= q.x + q.w && sy >= q.y && sy <= q.y + q.h;
    if (hit(giantRect) || hit(deskRect)) autoWalk(true);
  });
  const nearDesk = () => Math.hypot(hero.x, hero.z - STAND_Z) < 3.4;

  // ---------------- behaviour ----------------
  function autoWalk(openUI) {
    if (state.mode !== 'walk') { if (openUI) focus(); return; }
    state.auto = true; state.openUI = openUI;
  }
  function sit(openUI) {
    state.mode = 'sit'; state.auto = null; hero.x = 0; hero.z = SEAT_Z; hero.vx = hero.vz = 0; hero.mode = 'sit'; keys.clear();
    if (openUI) focus();
  }
  function focus() { state.mode = 'focus'; state.opened = false; }
  function standUp() { state.mode = 'walk'; hero.x = 0; hero.z = STAND_Z - 0.2; hero.mode = 'idle'; }

  function blocked(x, z) {
    if (Math.abs(x) < DESK.hw + 0.45 && z > STAND_Z + 0.12) return true;                   // desk + chair
    if (TOWERS.some(t => Math.abs(x - t) < 0.95) && z > 49.2) return true;
    return false;
  }
  function moveHero(dx, dz) {
    let nx = hero.x + dx, nz = clamp(hero.z + dz, 0.5, 50.6);
    if (blocked(nx, nz)) { if (!blocked(hero.x, nz)) nx = hero.x; else if (!blocked(nx, hero.z)) nz = hero.z; else { nx = hero.x; nz = hero.z; } }
    if (nz < 36.8) nx = clamp(nx, -1.45, 1.45);
    else { const k = (nz - PLAT.cz) / (PLAT.rz - 0.9), lim = (PLAT.rx - 0.9) * Math.sqrt(Math.max(0, 1 - k * k)); nx = clamp(nx, -lim, lim); }
    hero.x = nx; hero.z = nz;
  }

  function clampWalk(nx, nz) {   // same walkable area as the hero: narrow bridge, elliptical platform, desk + towers blocked
    nz = clamp(nz, 0.5, 50.6);
    if (nz < 36.8) nx = clamp(nx, -1.45, 1.45);
    else { const k = (nz - PLAT.cz) / (PLAT.rz - 0.9), lim = (PLAT.rx - 0.9) * Math.sqrt(Math.max(0, 1 - k * k)); nx = clamp(nx, -lim, lim); }
    return [nx, nz];
  }
  function updateSidekick(dt) {
    const cx = (window.LairUI?.status || {}).codex || {}, active = !!(cx.active && cx.active.what);
    // the verdict of a review that finished while the Lair was open
    const la = cx.last && cx.last.at;
    if (sidekick.lastAt === null) sidekick.lastAt = la || 0;
    else if (la && la !== sidekick.lastAt) { sidekick.lastAt = la; sidekick.say = VERDICT_LINE[cx.last.verdict] || 'DONE'; sidekick.sayUntil = time + 6; }
    if (active && time > sidekick.sayUntil - 5.5) { sidekick.say = ['CHECKING FACTS...', 'ATS KEYWORDS...', String(cx.active.what).slice(0, 24)][Math.floor(time / 2.2) % 3]; sidekick.sayUntil = time + 0.6; }
    // where to go
    let tgt, side = hero.x > 0.2 ? -1 : 1;
    if (active) tgt = SIDEKICK_DESK;
    else if (state.mode !== 'walk') tgt = SIDEKICK_WAIT;
    else tgt = { x: hero.x + side * 1.15, z: hero.z + 1.1 };
    [tgt.x, tgt.z] = clampWalk(tgt.x, tgt.z);
    const dx = tgt.x - sidekick.x, dz = tgt.z - sidekick.z, d = Math.hypot(dx, dz);
    const sp = d > 5 ? 6.6 : 3.3, k = Math.min(1, dt * 8);
    const want = d > 0.25 ? 1 : 0;
    sidekick.vx += ((want ? dx / d : 0) * sp * Math.min(1, d) - sidekick.vx) * k;
    sidekick.vz += ((want ? dz / d : 0) * sp * Math.min(1, d) - sidekick.vz) * k;
    let nx = sidekick.x + sidekick.vx * dt, nz = sidekick.z + sidekick.vz * dt;
    if (Math.abs(nx) < DESK.hw + 0.45 && nz > STAND_Z + 0.12) nz = Math.min(nz, STAND_Z + 0.12);   // never through the desk
    [sidekick.x, sidekick.z] = clampWalk(nx, nz);
    const speed = Math.hypot(sidekick.vx, sidekick.vz), atDesk = active && Math.hypot(sidekick.x - SIDEKICK_DESK.x, sidekick.z - SIDEKICK_DESK.z) < 0.3;
    sidekick.mode = atDesk ? 'type' : speed > 0.4 ? 'walk' : 'idle';
    sidekick.back = sidekick.mode === 'type' || (sidekick.mode === 'walk' && sidekick.vz > Math.abs(sidekick.vx) * 0.6);
    sidekick.anim += dt * (sidekick.mode === 'walk' ? (speed > 4 ? 13 : 9) : sidekick.mode === 'type' ? 7 : 1.6);
    // an occasional line when you stand near him
    if (!active && time > sidekick.quipAt && time > sidekick.sayUntil && Math.hypot(hero.x - sidekick.x, hero.z - sidekick.z) < 2.6 && sidekick.mode === 'idle') {
      sidekick.say = QUIPS[Math.floor(time) % QUIPS.length]; sidekick.sayUntil = time + 3.2; sidekick.quipAt = time + 30 + Math.random() * 30;
    }
  }

  function update(dt) {
    time += dt;
    updateSidekick(dt);
    if (state.mode === 'walk') {
      let ix = 0, iz = 0, run = keys.has('shift');
      if (state.auto) {
        const tgt = (Math.abs(hero.x) > DESK.hw + 0.3 && hero.z > STAND_Z - 0.6) ? { x: hero.x, z: STAND_Z - 0.8 } : { x: 0, z: STAND_Z };
        const ddx = tgt.x - hero.x, ddz = tgt.z - hero.z, dist = Math.hypot(ddx, ddz), fin = Math.hypot(hero.x, hero.z - STAND_Z);
        if (fin < 0.12) { sit(state.openUI); }
        else { ix = ddx / (dist || 1); iz = ddz / (dist || 1); run = fin > 9; if (dist < 0.6) { ix *= dist / 0.6 + 0.15; iz *= dist / 0.6 + 0.15; } }
      } else if (!inUI()) {
        if (keys.has('a') || keys.has('arrowleft')) ix -= 1;
        if (keys.has('d') || keys.has('arrowright')) ix += 1;
        if (keys.has('w') || keys.has('arrowup')) iz += 1;
        if (keys.has('s') || keys.has('arrowdown')) iz -= 1;
        const n = Math.hypot(ix, iz); if (n > 1) { ix /= n; iz /= n; }
      }
      if (state.mode === 'walk') {
        const sp = run ? 6.4 : 3.2;
        hero.vx += (ix * sp * 0.85 - hero.vx) * Math.min(1, dt * 10);
        hero.vz += (iz * sp - hero.vz) * Math.min(1, dt * 10);
        moveHero(hero.vx * dt, hero.vz * dt);
        const speed = Math.hypot(hero.vx, hero.vz);
        hero.mode = speed < 0.35 ? 'idle' : (run && speed > 4) ? 'run' : 'walk';
        hero.lean = Math.abs(hero.vx) > 0.9 ? Math.sign(hero.vx) : 0;
        hero.anim += dt * (hero.mode === 'idle' ? 4 : hero.mode === 'run' ? 13 : 9);
      }
    } else if (state.mode === 'sit' && !inUI() && ['w', 'a', 's', 'd', 'arrowup', 'arrowdown', 'arrowleft', 'arrowright'].some(k => keys.has(k))) {
      standUp();   // seated (e.g. auto-sat while you were idle): any movement key gets you up
    } else {
      hero.mode = 'sit';
      hero.anim += dt * (window.LairUI?.away || window.LairUI?.agentBusy || window.LairUI?.claudeBusy || state.mode === 'focus' ? 9 : 2);
    }
    // camera eases toward the pose for the current mode
    const P = pose(), k = Math.min(1, dt * (state.mode === 'walk' ? 6 : 2.4));
    cam.x += (P.x - cam.x) * k; cam.z += (P.z - cam.z) * k; cam.h += (P.h - cam.h) * k; cam.hor += (P.hor - cam.hor) * k;
    if (state.mode === 'focus' && !state.opened && Math.abs(cam.z - P.z) < 0.35 && Math.abs(cam.h - P.h) < 0.25) { state.opened = true; window.LairUI?.open(); }
    if (quality === 'high') updateParticles(dt);
  }

  function updateParticles(dt) {
    parts.dust.forEach(p => {
      p.y += Math.sin(time * 0.7 + p.ph) * 0.08 * dt - 0.05 * dt; p.x += Math.cos(time * 0.4 + p.ph) * 0.1 * dt;
      if (p.z < cam.z + 0.8 || p.z > cam.z + 28) { p.z = p.z < cam.z + 0.8 ? cam.z + 20 + Math.random() * 8 : cam.z + 1 + Math.random() * 4; p.x = cam.x + (Math.random() - 0.5) * 14; p.y = Math.random() * 6; }
      if (p.y < 0) p.y = 6;
    });
    parts.mist.forEach(f => { f.x += f.v * dt; if (f.x - f.r > W + 40) f.x = -f.r - 40; });
    nextFly -= dt;
    if (nextFly <= 0) { nextFly = 25 + Math.random() * 30; const dir = Math.random() < 0.5 ? 1 : -1; for (let i = 0; i < 2 + (Math.random() * 3 | 0); i++) parts.flies.push({ x: dir > 0 ? -20 - i * 14 : W + 20 + i * 14, y: 30 + Math.random() * 40, dir, ph: Math.random() * 6 }); }
    parts.flies = parts.flies.filter(b => { b.x += b.dir * 18 * dt; b.y += Math.sin(time * 1.4 + b.ph) * 8 * dt; return b.x > -60 && b.x < W + 60; });
  }

  // ---------------- floor pass (bridge + platform, per pixel) ----------------
  function surf(x, z) {
    if (z >= PLAT.z0) { const ex = x / PLAT.rx, ez = (z - PLAT.cz) / PLAT.rz; if (ex * ex + ez * ez < 1) return 2; }
    if (z >= 0 && z <= BR.z1 && x > -BR.half && x < BR.half) return 1;
    return 0;
  }
  let LR = 0, LG = 0, LB = 0, NACT = 0;
  const ACT = new Int8Array(LAMPS.length);
  function lightAt(x, z, pulse) {
    LR = 0.34; LG = 0.4; LB = 0.58;
    for (let k = 0; k < NACT; k++) { const i = ACT[k], dx = x - LX[i], dz = z - LZ[i], v = 1.9 / (1 + (dx * dx + dz * dz) * 0.7); LR += v; LG += v * 0.62; LB += v * 0.26; }
    const dz = z - 50.5, v = 2.6 * pulse / (1 + (x * x * 0.35 + dz * dz) * 0.045); LR += v * 0.25; LG += v * 0.85; LB += v * 0.8;
  }
  const LS = 8, NL = W / LS + 2;                                    // lighting is sampled every 4 px and interpolated
  const LRA = new Float32Array(NL), LGA = new Float32Array(NL), LBA = new Float32Array(NL);
  function xSpan(z, a) {   // half-width of walkable surface at depth z on a plane (for column culling); returns [x0,x1] or null
    let x0 = 1e9, x1 = -1e9;
    if (z >= 0 && z <= BR.z1) { x0 = -BR.half; x1 = BR.half; }
    if (z >= PLAT.z0) { const ez = (z - PLAT.cz) / PLAT.rz; if (ez * ez < 1) { const hw = PLAT.rx * Math.sqrt(1 - ez * ez); x0 = Math.min(x0, -hw); x1 = Math.max(x1, hw); } }
    if (x0 > x1) return a;
    a[0] = Math.min(a[0], x0); a[1] = Math.max(a[1], x1); return a;
  }
  const d32 = new Uint32Array(fimg.data.buffer);
  const HT = new Float32Array(4096); for (let i = 0; i < 4096; i++) HT[i] = hash(i, 77);
  const th = (a, b) => HT[((a * 73) ^ (b * 151)) & 4095];          // cheap tile hash for the floor pass
  function drawFloor() {
    d32.fill(0);
    const hor = cam.hor, step = quality === 'high' && !slowFloor ? 1 : 2, pulse = 0.92 + 0.08 * Math.sin(time * 2.1);
    const hx = hero.x, hz = hero.z, zMax = PLAT.cz + PLAT.rz, span = [0, 0];
    for (let r = Math.max(0, Math.floor(hor) + 1); r < H; r++) {
      const den = r + 0.5 - hor; if (den <= 0) continue;
      const dzt = cam.h * F / den, zt = cam.z + dzt;
      const dzb = (cam.h + PLAT.thick) * F / den, zb = cam.z + dzb;
      if (zt > zMax || zb < 0 || dzt > 95) continue;
      const dzs = (cam.h + BR.thick) * F / den, zs = cam.z + dzs, kt = dzt / F, ks = dzs / F, kb = dzb / F;
      // which columns can hold floor on this row (top surface or either edge face)
      span[0] = 1e9; span[1] = -1e9; xSpan(zt, span); xSpan(zs, span); xSpan(zb, span);
      if (span[0] > span[1]) continue;
      const kMin = Math.min(kt, ks, kb);
      const c0 = Math.max(0, Math.floor(W / 2 + (span[0] - cam.x) / (span[0] < cam.x ? kMin : kb) - 2));
      const c1 = Math.min(W - 1, Math.ceil(W / 2 + (span[1] - cam.x) / (span[1] > cam.x ? kMin : kb) + 2));
      if (c0 > c1) continue;
      const fog = Math.pow(Math.min(1, dzt / 80), 1.2), nf = 1 - fog, fr = FOGC[0] * fog, fg = FOGC[1] * fog, fb2 = FOGC[2] * fog;
      NACT = 0; for (let i = 0; i < LZ.length; i++) if (Math.abs(zb - LZ[i]) < 9 || Math.abs(zt - LZ[i]) < 9) ACT[NACT++] = i;
      // light samples across the row at the top-surface depth (includes the hero's contact shadow)
      const l0 = c0 >> 3, l1 = (c1 >> 3) + 1;
      for (let j = l0; j <= l1; j++) {
        const x = cam.x + (j * LS + 0.5 - W / 2) * kt;
        lightAt(x, zt, pulse);
        const sdx = x - hx, sdz = (zt - hz) * 1.3, sd = sdx * sdx + sdz * sdz, sh = sd < 0.5 ? 0.35 + 1.3 * sd : 1;
        LRA[j] = LR * sh; LGA[j] = LG * sh; LBA[j] = LB * sh;
      }
      const rowB = (r & 3) * 4, rowP = r * W;
      // per-row constants: everything that depends only on depth
      const IRX2 = 1 / (PLAT.rx * PLAT.rx);
      const ezt = (zt - PLAT.cz) / PLAT.rz, ezt2 = zt >= PLAT.z0 ? ezt * ezt : 9, ezb = (zb - PLAT.cz) / PLAT.rz, ezb2 = zb >= PLAT.z0 ? ezb * ezb : 9;
      const brT = zt >= 0 && zt <= BR.z1, brS = zs >= 0 && zs <= BR.z1;
      const pgz = zt * 0.8, piz = Math.floor(pgz), pfz = pgz - piz, pzSeam = pfz < 0.05 ? 1 : pfz > 0.93 ? 2 : 0;
      const rz = zt - 48.7, rz2 = rz * rz, tol = 0.06 * (1 + dzt * 0.02), ring2 = zt < 52;
      const bsz = zt / 0.9, brow = Math.floor(bsz), bfz = bsz - brow, bodd = (brow & 1) * 0.5, bseamZ = bfz < 0.07, bhi = bfz > 0.88 ? 0.07 : 0, bz9 = Math.floor(zt * 9);
      const curbV = 0.24 + (((zt * 2) % 1) < 0.12 ? 0.2 : 0), sideV = 0.15 + (((zs * 1.1) % 1) < 0.1 ? 0.05 : 0), pz3 = Math.floor(zb * 3);
      const er = 70, eg = 235 * pulse, eb = 215 * pulse;
      for (let c = c0; c <= c1; c += step) {
        const off = c + 0.5 - W / 2, x = cam.x + off * kt;
        let R = 0, G = 0, B = 0, emis = false;
        const pe = x * x * IRX2 + ezt2;
        if (pe < 1) {                                                         // platform
          const gx = (x + 30) * 0.8, ix = Math.floor(gx), fx = gx - ix;
          let v = 0.36 + (th(ix, piz) - 0.5) * 0.08;
          if (fx < 0.05 || pzSeam === 1) v = 0.17; else if (fx > 0.93 || pzSeam === 2) v = 0.45;
          if (pe > 0.9) v = pe > 0.965 ? 0.22 : 0.52;
          const rr = Math.sqrt(x * x + rz2), a1 = rr - 3.6, a2 = rr - 6.4;
          if ((a1 < tol && a1 > -tol) || (ring2 && a2 < tol && a2 > -tol)) { R = er; G = eg; B = eb; emis = true; }
          else { R = v * 150; G = v * 164; B = v * 190; }
        } else if (brT && x > -BR.half && x < BR.half) {                      // bridge
          const ax = x < 0 ? -x : x;
          if (ax > 1.72) { R = curbV * 160; G = curbV * 135; B = curbV * 120; }
          else {
            const sx = (x + 1.72) / 1.15 + bodd, col = Math.floor(sx), fx = sx - col;
            let v = 0.4 + (th(brow, col) - 0.5) * 0.14 + (th(Math.floor(x * 9), bz9) - 0.5) * 0.06;
            if (bseamZ || fx < 0.045) v = 0.13; else v += bhi;
            R = v * 158; G = v * 166; B = v * 190;
          }
        } else {                                                              // edge faces
          const xs = cam.x + off * ks, xb = cam.x + off * kb;
          if (brS && xs > -BR.half && xs < BR.half) { R = sideV * 150; G = sideV * 150; B = sideV * 172; }
          else if (xb * xb * IRX2 + ezb2 < 1) { const v = 0.13 + th(Math.floor(xb * 3), pz3) * 0.04; R = v * 150; G = v * 155; B = v * 180; }
          else continue;
        }
        if (!emis) {
          const j = c >> 3, t = (c & 7) / 8, u = 1 - t;
          R *= LRA[j] * u + LRA[j + 1] * t; G *= LGA[j] * u + LGA[j + 1] * t; B *= LBA[j] * u + LBA[j + 1] * t;
        }
        const dt = BAYER[rowB + (c & 3)] * 12;
        let qr = ((R * nf + fr + dt) / 12 + 0.5 | 0) * 12, qg = ((G * nf + fg + dt) / 12 + 0.5 | 0) * 12, qb = ((B * nf + fb2 + dt) / 12 + 0.5 | 0) * 12;
        if (qr > 255) qr = 255; if (qg > 255) qg = 255; if (qb > 255) qb = 255;
        const px = 0xff000000 | (qb << 16) | (qg << 8) | qr;
        d32[rowP + c] = px; if (step === 2 && c + 1 < W) d32[rowP + c + 1] = px;
      }
    }
    fctx.putImageData(fimg, 0, 0);
    sctx.drawImage(FLOOR, 0, 0);
  }

  // ---------------- world objects ----------------
  const fogIdx = dz => Math.min(3, Math.floor(dz / 13));
  const PILLARS = [], STALS = [];
  function placeRock() {
    const r = mulberry(77);
    for (let z = 1.5; z < 34; z += 3.1) [-1, 1].forEach(s => PILLARS.push({ x: s * (11.6 + r() * 2.6), z: z + r() * 1.2, w: 6.4 + r() * 2.2, h: 26, y: -14 + r() * 2, v: (r() * 4) | 0, s }));
    for (let i = 0; i < 30; i++) {
      const z = 2 + r() * 52; let x = (r() - 0.5) * 22;
      if (z > 44 && Math.abs(x) < 9.5) x = Math.sign(x || 1) * (9.5 + r() * 2);
      STALS.push({ x, z, len: 3 + r() * 5, v: (r() * 3) | 0 });
    }
  }
  function fillQuad(g, pts, color) { if (pts.some(p => !p)) return; g.fillStyle = color; g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.closePath(); g.fill(); }
  function prect(g, x0, y0, x1, y1, z, color) {   // axis-aligned rect facing the camera, world corners
    const a = proj(x0, y1, z), b = proj(x1, y0, z); if (!a || !b) return null;
    g.fillStyle = color; g.fillRect(Math.round(a[0]), Math.round(a[1]), Math.max(1, Math.round(b[0] - a[0])), Math.max(1, Math.round(b[1] - a[1])));
    return [a, b];
  }
  function drawLamp(g, lx, lz) {
    const side = Math.sign(lx), p0 = proj(lx, 0, lz), p1 = proj(lx, 2.35, lz); if (!p0 || !p1) return;
    const s = p0[2], pw = Math.max(1, Math.round(0.1 * s));
    g.fillStyle = '#17120f'; g.fillRect(Math.round(p0[0] - pw / 2), Math.round(p1[1]), pw, Math.round(p0[1] - p1[1]));
    const ax = lx - side * 0.42, a = proj(ax, 2.33, lz);
    g.fillRect(Math.round(Math.min(a[0], p1[0])), Math.round(a[1]), Math.max(1, Math.round(Math.abs(a[0] - p1[0]))), Math.max(1, Math.round(0.06 * s)));
    prect(g, ax - 0.13, 1.9, ax + 0.13, 2.28, lz, '#2c2016');
    prect(g, ax - 0.08, 1.95, ax + 0.08, 2.22, lz, '#ffcf7a');
  }
  function drawPost(g, x, z) {
    const r = prect(g, x - 0.05, 0, x + 0.05, 1.02, z, '#2b231e'); if (r) prect(g, x - 0.07, 0.98, x + 0.07, 1.06, z, '#4a3c30');
  }
  function drawRail(g, x, za, zb) {
    za = Math.max(za, cam.z + 0.45); if (zb <= za) return;
    [[1.02, '#3d3128'], [0.52, '#2b231e']].forEach(([y, col]) => {
      const a = proj(x, y, za), b = proj(x, y, zb); if (!a || !b) return;
      g.strokeStyle = col; g.lineWidth = Math.max(1, 0.05 * a[2]); g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke();
    });
  }
  function drawWaterfall(g) {
    const a = proj(FALL.x - FALL.w / 2, FALL.y1, FALL.z), b = proj(FALL.x + FALL.w / 2, FALL.y0, FALL.z); if (!a || !b) return;
    const x0 = Math.round(a[0]), w = Math.max(2, Math.round(b[0] - a[0])), y0 = Math.round(a[1]), h = Math.round(b[1] - a[1]);
    if (x0 > W || x0 + w < 0) return;
    const cell = Math.max(1, Math.round(w / 14));
    for (let x = 0; x < w; x += cell) {
      const col = Math.floor(x / cell), sp = 60 + (col * 37 % 23) * 3, off = hash(col, 5) * 40, edge = x === 0 || x + cell >= w;
      for (let y = Math.max(0, -y0); y < Math.min(h, H - y0); y += cell) {
        const v = ((y / cell * 3 - time * sp + off) % 18 + 18) % 18;
        let c = v < 1.5 ? '#e6fbff' : v < 3 ? '#a9e6ff' : v < 7 ? '#5fb8e6' : v < 12 ? '#3a8fc8' : '#235f8c';
        if (edge) c = v < 4 ? '#4c9cc8' : '#163f60';
        g.fillStyle = c; g.fillRect(x0 + x, y0 + y, cell, cell);
      }
    }
    const t = 1 - Math.min(1, (b[3] - 10) / 40);
    g.fillStyle = `rgba(${FOGC.join(',')},${0.55 - t * 0.35})`; g.fillRect(x0, Math.max(0, y0), w, Math.min(h, H));
  }
  function drawDesk(g) {
    const { z0, z1, hw, top } = DESK;
    // towers either side, under the giant screen
    TOWERS.forEach((tx, k) => {
      const r = prect(g, tx - 0.55, 0, tx + 0.55, 2.2, 50.4, '#0b0e16'); if (!r) return;
      const [a, b] = r, s = a[2], w = b[0] - a[0], h = b[1] - a[1];
      g.fillStyle = '#161b28'; g.fillRect(Math.round(a[0]), Math.round(a[1]), Math.round(w), Math.max(1, Math.round(0.05 * s)));
      for (let i = 0; i < 9; i++) for (let j = 0; j < 3; j++) {
        const on = ((i * 3 + j + k * 5 + Math.floor(time * (window.LairUI?.agentBusy ? 6 : 2))) % 7) < 3;
        g.fillStyle = on ? ((i + j) % 4 ? TEAL : AMBER) : '#141821';
        g.fillRect(Math.round(a[0] + w * (0.22 + j * 0.25)), Math.round(a[1] + h * (0.1 + i * 0.09)), Math.max(1, Math.round(0.07 * s)), Math.max(1, Math.round(0.04 * s)));
      }
    });
    // desk top + front
    fillQuad(g, [proj(-hw, top, z1), proj(hw, top, z1), proj(hw, top, z0), proj(-hw, top, z0)], '#1a2030');
    const fr = prect(g, -hw, 0, hw, top, z0, '#0c0f17'); if (!fr) return;
    const [fa, fb] = fr, s = fa[2];
    g.fillStyle = TEAL; g.globalAlpha = 0.85; g.fillRect(Math.round(fa[0]), Math.round(fa[1]), Math.round(fb[0] - fa[0]), Math.max(1, Math.round(0.035 * s))); g.globalAlpha = 1;
    for (let i = 0; i < 14; i++) { const on = ((i * 5 + Math.floor(time * 3)) % 9) < 4; g.fillStyle = on ? (i % 5 ? '#1fa596' : AMBER) : '#151a24'; g.fillRect(Math.round(lerp(fa[0], fb[0], 0.08 + i * 0.06)), Math.round(lerp(fa[1], fb[1], 0.55)), Math.max(1, Math.round(0.05 * s)), Math.max(1, Math.round(0.05 * s))); }
    // keyboard
    fillQuad(g, [proj(-0.7, top + 0.01, 48.68), proj(0.7, top + 0.01, 48.68), proj(0.7, top + 0.01, 48.36), proj(-0.7, top + 0.01, 48.36)], '#0a0e16');
    // side monitors (angled toward the chair)
    [-1, 1].forEach(sd => {
      const q = [proj(sd * 2.35, 1.85, 48.45), proj(sd * 1.02, 1.85, 48.95), proj(sd * 1.02, 0.98, 48.95), proj(sd * 2.35, 0.98, 48.45)];
      fillQuad(g, q, '#0f141f'); if (q.some(p => !p)) return;
      const inset = (p, c, t) => [lerp(p[0], c[0], t), lerp(p[1], c[1], t)];
      const ctr = [(q[0][0] + q[2][0]) / 2, (q[0][1] + q[2][1]) / 2], qi = q.map(p => inset(p, ctr, 0.1));
      g.fillStyle = '#04110f'; g.beginPath(); qi.forEach((p, i) => i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])); g.closePath(); g.fill();
      for (let r = 0; r < 6; r++) {
        const t = 0.14 + r * 0.13, L = inset(qi[0], qi[3], t), R = inset(qi[1], qi[2], t), len = 0.3 + ((r * 7 + sd + Math.floor(time * 1.5)) * 13 % 60) / 100;
        g.strokeStyle = r % 3 ? '#1fa596' : TEAL; g.lineWidth = 1; g.beginPath(); g.moveTo(L[0] + (R[0] - L[0]) * 0.08, L[1] + (R[1] - L[1]) * 0.08); g.lineTo(L[0] + (R[0] - L[0]) * len, L[1] + (R[1] - L[1]) * len); g.stroke();
      }
    });
    // center monitor + stand
    prect(g, -0.08, top, 0.08, 1.05, 48.98, '#0b0e16');
    const mr = prect(g, -0.88, 0.98, 0.88, 1.98, 48.95, '#0f141f');
    if (mr) {
      const a = proj(-0.8, 1.92, 48.95), b = proj(0.8, 1.04, 48.95);
      g.drawImage(MON, Math.round(a[0]), Math.round(a[1]), Math.max(1, Math.round(b[0] - a[0])), Math.max(1, Math.round(b[1] - a[1])));
      deskRect = { x: mr[0][0] - 20, y: mr[0][1] - 10, w: mr[1][0] - mr[0][0] + 40, h: fb[1] - mr[0][1] + 10 };
    }
  }
  function drawGiant(g) {
    const a = proj(GS.x0, GS.y1, GS.z), b = proj(GS.x1, GS.y0, GS.z); if (!a || !b) { giantRect = null; return; }
    const s = a[2], bez = Math.max(1, Math.round(0.22 * s));
    [-6, 6].forEach(x => { const t = proj(x, 22, GS.z + 0.2), u = proj(x, GS.y1, GS.z + 0.2); if (t && u) { g.fillStyle = '#090b12'; const w = Math.max(1, Math.round(0.14 * s)); g.fillRect(Math.round(t[0] - w / 2), Math.round(t[1]), w, Math.round(u[1] - t[1])); } });
    const x0 = Math.round(a[0]), y0 = Math.round(a[1]), w = Math.round(b[0] - a[0]), h = Math.round(b[1] - a[1]);
    g.fillStyle = '#0e121b'; g.fillRect(x0 - bez, y0 - bez, w + bez * 2, h + bez * 2);
    g.fillStyle = '#232b3b'; g.fillRect(x0 - bez, y0 - bez, w + bez * 2, Math.max(1, Math.round(bez / 3)));
    g.drawImage(GSC, x0, y0, w, h);
    g.fillStyle = TEAL; g.globalAlpha = 0.6; g.fillRect(x0 - bez, y0 + h + bez - 1, w + bez * 2, 1); g.globalAlpha = 1;
    giantRect = { x: x0 - bez, y: y0 - bez, w: w + bez * 2, h: h + bez * 2 };
  }
  function drawHero(g) {
    const f = Math.max(0, Math.floor(hero.anim));
    if (hero.mode === 'sit') { bb(g, SPR.sit[f % 4], hero.x, 0, hero.z, 72 / SPU, 84 / SPU); return; }
    const set = SPR[hero.mode][hero.lean + 1];
    bb(g, set[f % set.length], hero.x, -2 / SPU, hero.z, 72 / SPU, 112 / SPU);
  }

  function drawSidekickNPC(g) {
    const f = Math.max(0, Math.floor(sidekick.anim));
    const set = sidekick.mode === 'type' ? RSPR.type : sidekick.mode === 'walk' ? (sidekick.back ? RSPR.walkBack : RSPR.walk) : RSPR.idle;
    if (sidekick.mode === 'type') {   // his console screen on the tower glows while Codex works
      const p = proj(SIDEKICK_DESK.x, 1.55, SIDEKICK_DESK.z + 0.55);
      if (p) { const w = Math.round(0.9 * p[2]), h = Math.round(0.55 * p[2]); g.fillStyle = '#0a2a2a'; g.fillRect(Math.round(p[0] - w / 2), Math.round(p[1] - h / 2), w, h);
        g.fillStyle = TEAL; for (let r = 0; r < 4; r++) g.fillRect(Math.round(p[0] - w / 2 + 2), Math.round(p[1] - h / 2 + 2 + r * h / 5), Math.round((w - 4) * (0.3 + 0.7 * hash(r, Math.floor(time * 5)))), 1); }
    }
    bb(g, set[f % set.length], sidekick.x, -2 / SPU, sidekick.z, 56 / SPU, 92 / SPU);
  }
  function drawSidekickTalk(g) {
    const p = proj(sidekick.x, 92 / SPU + 0.1, sidekick.z); if (!p || p[3] > 30) return;
    const near = Math.hypot(hero.x - sidekick.x, hero.z - sidekick.z) < 3 || sidekick.mode === 'type';
    if (near && !(sidekick.say && time < sidekick.sayUntil)) { text(g, 'CODEX', Math.round(p[0] - 9), Math.round(p[1] - 8), 'rgba(79,227,209,.75)'); return; }
    if (!(sidekick.say && time < sidekick.sayUntil)) return;
    const s = sidekick.say, sc = 1, tw = s.length * 4 * sc - 1, bw = tw + 8, bh = 5 * sc + 7;
    const bx = Math.round(clamp(p[0] - bw / 2, 2, W - bw - 2)), by = Math.round(Math.max(2, p[1] - bh - 8));
    g.fillStyle = 'rgba(6,14,18,.88)'; g.fillRect(bx, by, bw, bh);
    g.fillStyle = 'rgba(79,227,209,.7)'; g.fillRect(bx, by, bw, 1); g.fillRect(bx, by + bh - 1, bw, 1); g.fillRect(bx, by, 1, bh); g.fillRect(bx + bw - 1, by, 1, bh);
    const tx = Math.round(clamp(p[0], bx + 4, bx + bw - 5)); g.fillStyle = 'rgba(6,14,18,.88)'; g.fillRect(tx - 1, by + bh, 3, 2); g.fillRect(tx, by + bh + 2, 1, 2);
    text(g, s, bx + 4, by + 4, '#d8fff8', sc);
  }

  // ---------------- render ----------------
  function render() {
    const g = sctx, hi = quality === 'high';
    paintScreens();
    g.fillStyle = '#030509'; g.fillRect(0, 0, W, H);
    // far wall
    const ba = proj(-80, 40, BACK_Z), bs = ba[2];
    g.drawImage(ART.back, Math.round(ba[0]), Math.round(ba[1]), Math.round(160 * bs), Math.round(70 * bs));
    // abyss below the horizon + low mist
    const ab = g.createLinearGradient(0, cam.hor, 0, H); ab.addColorStop(0, 'rgba(3,5,10,0)'); ab.addColorStop(1, 'rgba(2,3,7,.85)');
    g.fillStyle = ab; g.fillRect(0, cam.hor, W, H - cam.hor);
    if (hi) parts.mist.forEach(f => { const y = cam.hor + (H - cam.hor) * f.y, gr = g.createRadialGradient(f.x, y, 0, f.x, y, f.r); gr.addColorStop(0, `rgba(110,160,190,${f.a})`); gr.addColorStop(1, 'rgba(110,160,190,0)'); g.fillStyle = gr; g.fillRect(f.x - f.r, y - f.r * 0.35, f.r * 2, f.r * 0.7); });
    const tf = performance.now(); drawFloor(); floorMs = floorMs * 0.9 + (performance.now() - tf) * 0.1;
    // depth-sorted objects
    const items = [];
    items.push({ z: 37.5, f: () => { [-1, 1].forEach(s => { const p = proj(s < 0 ? -63 : 13, 40, 37.5); if (p) { const set = s < 0 ? ART.massL : ART.massR; g.drawImage(set[Math.min(3, fogIdx(p[3]) + 1)], Math.round(p[0]), Math.round(p[1]), Math.round(50 * p[2]), Math.round(70 * p[2])); } }); } });
    PILLARS.forEach(p => items.push({ z: p.z, f: () => { const dz = p.z - cam.z; if (dz > 0.3) bb(g, ART.pillars[p.v][p.s < 0 ? 0 : 1][fogIdx(dz)], p.x, p.y, p.z, p.w, p.h); } }));
    STALS.forEach(st => items.push({ z: st.z, f: () => { const dz = st.z - cam.z; if (dz > 0.3) bb(g, ART.stals[st.v][fogIdx(dz)], st.x, 12 - st.len * 1.25 - 0.5, st.z, st.len * 0.32, st.len * 1.25); } }));
    items.push({ z: FALL.z, f: () => drawWaterfall(g) });
    LAMPS.forEach(([x, z]) => items.push({ z, f: () => drawLamp(g, x, z) }));
    for (let z = 0.6; z < BR.z1; z += 1.5) [-1.95, 1.95].forEach(x => {
      if (LAMPS.some(l => Math.abs(l[1] - z) < 0.5 && Math.sign(l[0]) === Math.sign(x))) return;
      items.push({ z, f: () => drawPost(g, x, z) });
      items.push({ z: z + 0.75, f: () => drawRail(g, x, z, Math.min(z + 1.5, BR.z1)) });
    });
    items.push({ z: GS.z, f: () => drawGiant(g) });
    items.push({ z: DESK.z0 + 0.01, f: () => drawDesk(g) });
    items.push({ z: CHAIR_Z, f: () => bb(g, ART.chair, 0, 0, CHAIR_Z, 72 / SPU, 84 / SPU) });
    items.push({ z: hero.z + (hero.mode === 'sit' ? 0 : 0.02), f: () => drawHero(g) });
    items.push({ z: sidekick.z + 0.01, f: () => drawSidekickNPC(g) });
    items.sort((a, b) => b.z - a.z).forEach(it => { if (it.z - cam.z > -3) it.f(); });
    if (hi) { drawParticles(g); lighting(g); }
    drawSidekickTalk(g);
    // vignette
    const vg = g.createRadialGradient(W / 2, H / 2, H * 0.35, W / 2, H / 2, H * 0.95); vg.addColorStop(0, 'rgba(2,3,8,0)'); vg.addColorStop(1, 'rgba(2,3,8,.6)');
    g.fillStyle = vg; g.fillRect(0, 0, W, H);
    vctx.drawImage(S, 0, 0);
    if (DEBUG) { vctx.font = '8px monospace'; vctx.fillStyle = '#ff0'; vctx.fillText(`${fps} fps  floor ${floorMs.toFixed(1)}ms  ${quality}  hero ${hero.x.toFixed(1)},${hero.z.toFixed(1)}  cam z ${cam.z.toFixed(1)} h ${cam.h.toFixed(1)} hor ${cam.hor | 0}  ${state.mode}`, 4, 10); }
  }
  function drawParticles(g) {
    g.fillStyle = '#cfefff';
    parts.dust.forEach(p => { const q = proj(p.x, p.y, p.z); if (!q) return; const tw = 0.3 + 0.5 * Math.abs(Math.sin(time * 1.3 + p.ph)); g.globalAlpha = tw * Math.min(1, 6 / q[3]); const sz = q[3] < 4 ? 2 : 1; g.fillRect(Math.round(q[0]), Math.round(q[1]), sz, sz); });
    g.globalAlpha = 1;
    parts.flies.forEach(b => {
      const x = Math.round(b.x), y = Math.round(b.y), a = 0.45 + 0.55 * Math.abs(Math.sin(time * 2.6 + b.ph));
      g.fillStyle = '#c8ffb0'; g.globalAlpha = a * 0.3; g.fillRect(x - 1, y - 1, 4, 4);
      g.globalAlpha = a; g.fillRect(x, y, 2, 2); g.globalAlpha = 1;
    });
  }
  function lighting(g) {
    const flick = i => 0.85 + 0.15 * (0.6 * Math.sin(time * 11 + i * 3) + 0.4 * Math.sin(time * 23 + i * 7));
    g.globalCompositeOperation = 'lighter';
    LAMPS.forEach(([lx, lz], i) => { const p = proj(lx - Math.sign(lx) * 0.42, 2.08, lz); if (p) { glow(g, p[0], p[1], 1.3 * p[2] * flick(i), 'rgba(255,170,70,A)', 0.42); glow(g, p[0], p[1], 0.35 * p[2], 'rgba(255,220,150,A)', 0.5); } });
    if (giantRect) {
      const p = proj(0, (GS.y0 + GS.y1) / 2, GS.z), pulse = 0.9 + 0.1 * Math.sin(time * 2.1);
      if (p) { glow(g, p[0], p[1], 11 * p[2], 'rgba(79,227,209,A)', 0.2 * pulse); glow(g, p[0], giantRect.y + giantRect.h, 6 * p[2], 'rgba(79,227,209,A)', 0.14); }
    }
    const m = proj(0, 1.45, 48.95); if (m) glow(g, m[0], m[1], 2.2 * m[2], 'rgba(79,227,209,A)', 0.2);
    TOWERS.forEach(tx => { const p = proj(tx, 1.2, 50.4); if (p) glow(g, p[0], p[1], 1.4 * p[2], 'rgba(79,227,209,A)', 0.1); });
    const wf = proj(FALL.x, 2, FALL.z); if (wf) for (let y = -8; y < 12; y += 5) { const q = proj(FALL.x, y, FALL.z); glow(g, q[0], q[1], 3 * q[2], 'rgba(70,170,240,A)', 0.12); }
    ART.backCrystals.forEach(([tx, ty]) => { const p = proj(tx / 4 - 80, 40 - ty / 4, BACK_Z); if (p) glow(g, p[0], p[1] - 4, 2.5 * p[2], 'rgba(79,227,209,A)', 0.25); });
    // light shaft from a crack in the ceiling onto the bridge
    const sa = proj(0.2, 13, 17.6), sb = proj(1.4, 13, 17.6), sc = proj(1.8, 0, 19.6), sd = proj(-0.4, 0, 19.6);
    if (sa && sb && sc && sd) {
      const gr = g.createLinearGradient(0, sa[1], 0, sc[1]); const sa2 = 0.07 + 0.02 * Math.sin(time * 0.8); gr.addColorStop(0, 'rgba(150,235,230,0)'); gr.addColorStop(0.65, `rgba(150,235,230,${sa2})`); gr.addColorStop(1, 'rgba(150,235,230,0)');
      g.fillStyle = gr; g.beginPath(); g.moveTo(sa[0], sa[1]); g.lineTo(sb[0], sb[1]); g.lineTo(sc[0], sc[1]); g.lineTo(sd[0], sd[1]); g.closePath(); g.fill();
    }
    g.globalCompositeOperation = 'source-over';
  }

  let fpsAcc = 0, fpsN = 0, fps = 60, floorMs = 0, slowFloor = false;
  let uiSince = 0;
  function frame(now) {
    const dt = Math.max(0, Math.min(0.05, (now - last) / 1000)); last = now;
    // the computer UI covers the cave with blurred glass; once it has faded in, stop redrawing the cave so
    // the browser is not recomputing every backdrop blur 60 times a second (that made the UI laggy)
    if (inUI() && state.mode === 'focus') { if (!uiSince) uiSince = now; if (now - uiSince > 1200) { requestAnimationFrame(frame); return; } } else uiSince = 0;
    update(dt); render();
    document.getElementById('use-prompt')?.classList.toggle('show', state.mode === 'walk' && !state.auto && nearDesk());
    fpsAcc += dt; fpsN++; if (fpsAcc >= 1) { fps = Math.round(fpsN / fpsAcc); window.LairFPS = fps; window.LairFloorMs = +floorMs.toFixed(1); if (!slowFloor && fps < 50 && floorMs > 9) slowFloor = true; fpsAcc = 0; fpsN = 0; }
    requestAnimationFrame(frame);
  }

  // ---------------- integer scaling ----------------
  function fit() {
    const s = Math.max(1, Math.floor(Math.min(innerWidth / W, innerHeight / H)));
    const fill = Math.min(innerWidth / W, innerHeight / H);
    const scale = fill - s > 0.6 && fill >= 1 ? fill : s;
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
  const tb = performance.now();
  ART.back = buildBack();
  ART.pillars = [0, 1, 2, 3].map(i => [buildPillar(11 + i * 17, true), buildPillar(23 + i * 19, false)]);
  ART.stals = [0, 1, 2].map(i => buildStal(5 + i * 9));
  ART.massL = buildMass(-1); ART.massR = buildMass(1);
  ART.chair = buildChair();
  buildHero(); buildSidekick(); placeRock();
  window.LairBuildMs = Math.round(performance.now() - tb);
  Object.assign(cam, pose());
  fit(); applyQuality();
  requestAnimationFrame(frame);

  // ---------------- API used by the computer UI ----------------
  window.Cave = {
    focusComputer() { if (state.mode === 'walk') autoWalk(true); else focus(); },
    // deep links: skip the walk, sit at the desk and open the computer right away
    openNow() { sit(true); Object.assign(cam, pose()); state.opened = true; window.LairUI?.open(); },
    leaveComputer() {
      if (state.mode !== 'focus') return;
      state.mode = 'sit';
      const tryStand = () => { if (state.mode === 'sit') standUp(); };   // autopilot keeps running in the background either way
      setTimeout(tryStand, 1100);
    },
    sitForAutopilot() { if (state.mode === 'walk') autoWalk(false); },
    seatInstant() { sit(false); state.mode = 'focus'; state.opened = true; Object.assign(cam, pose()); window.LairUI?.open(); },
    standUp,
    get mode() { return state.mode; },
    _hero: hero,
  };
})();
