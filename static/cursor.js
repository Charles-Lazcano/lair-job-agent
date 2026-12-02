/* Lair cursor (original code). A small dot plus four corner brackets
   that trail the pointer with spring easing, slowly spin while idle, snap around buttons/links/inputs on
   hover (matching their rounded corners), and squeeze on click. Active only while the computer UI is open
   and the device has a real mouse. */
(() => {
  if (!matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  const TARGETS = 'button, a, select, input, textarea, label.toggle, [data-cursor], .jobs tbody tr, .card';
  const SIZE = 30, ARM = 9, TH = 2, PAD = 5;
  const root = document.createElement('div');
  root.setAttribute('aria-hidden', 'true');
  root.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;mix-blend-mode:difference;opacity:0;transition:opacity .2s';
  const corners = [0, 1, 2, 3].map(() => {
    const c = document.createElement('i');
    c.style.cssText = `position:absolute;left:0;top:0;width:${ARM}px;height:${ARM}px;border:${TH}px solid #fff;will-change:transform;box-sizing:border-box`;
    root.appendChild(c); return c;
  });
  // each corner shows two sides of its border: top-left, top-right, bottom-right, bottom-left
  const sides = [['borderRight', 'borderBottom'], ['borderLeft', 'borderBottom'], ['borderLeft', 'borderTop'], ['borderRight', 'borderTop']];
  corners.forEach((c, i) => sides[i].forEach(s => { c.style[s] = '0'; }));
  const dot = document.createElement('i');
  dot.style.cssText = 'position:absolute;left:0;top:0;width:4px;height:4px;border-radius:50%;background:#fff;will-change:transform';
  root.appendChild(dot);
  document.addEventListener('DOMContentLoaded', () => document.body.appendChild(root));

  const m = { x: innerWidth / 2, y: innerHeight / 2, down: false, seen: false };
  const S = () => ({ x: 0, v: 0 });
  const cx = S(), cy = S(), hw = S(), hh = S(), rad = S(), spin = S(), press = S(), lock = S();
  let target = null, angle = 0, last = 0;
  const spring = (s, goal, k, d, dt) => { for (let i = 0; i < 2; i++) { const h = dt / 2; s.v += (k * (goal - s.x) - d * s.v) * h; s.x += s.v * h; } };
  const active = () => document.body.classList.contains('ui-open');

  addEventListener('mousemove', e => {
    m.x = e.clientX; m.y = e.clientY;
    if (!m.seen) { cx.x = m.x; cy.x = m.y; hw.x = hh.x = SIZE / 2; m.seen = true; }
    const t = e.target.closest?.(TARGETS);
    target = t && document.getElementById('ui')?.contains(t) || (t && t.closest('.drawer, .modal')) ? t : null;
  }, { passive: true });
  addEventListener('mousedown', () => { m.down = true; });
  addEventListener('mouseup', () => { m.down = false; });
  document.addEventListener('mouseleave', () => { m.seen = false; });

  function frame(now) {
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60; last = now;
    const on = active() && m.seen;
    document.body?.classList.toggle('has-cursor', on);
    root.style.opacity = on ? '1' : '0';
    if (on) {
      const r = target && target.isConnected ? target.getBoundingClientRect() : null;
      let gx = m.x, gy = m.y, gw = SIZE / 2, gh = SIZE / 2, gr = 2;
      if (r && r.width < innerWidth * 0.9) {
        const tx = r.left + r.width / 2, ty = r.top + r.height / 2;
        gx = tx + (m.x - tx) * 0.07; gy = ty + (m.y - ty) * 0.07;        // slight parallax toward the pointer
        gw = r.width / 2 + PAD; gh = r.height / 2 + PAD;
        gr = Math.min(parseFloat(getComputedStyle(target).borderTopLeftRadius) || 0, 14);
      }
      spring(lock, r ? 1 : 0, 220, 26, dt);
      spring(cx, gx, 520, 38, dt); spring(cy, gy, 520, 38, dt);
      spring(hw, gw, 380, 32, dt); spring(hh, gh, 380, 32, dt); spring(rad, gr, 300, 30, dt);
      spring(press, m.down ? 1 : 0, 900, 42, dt);
      // idle spin, eased out while locked on a target
      angle += dt * (1 - lock.x) * 2.4;
      const goalSpin = r ? Math.round(angle / (Math.PI / 2)) * (Math.PI / 2) : angle;
      spring(spin, goalSpin, 260, 30, dt);
      const sq = 1 - press.x * 0.22;
      // rotation relative to the nearest quarter turn: the idle square looks the same every 90deg,
      // and when locked it settles to 0 so the brackets sit square on the target's corners
      const Q = Math.PI / 2, W = hw.x * sq, H = hh.x * sq, a = (spin.x - Q * Math.round(spin.x / Q)) * (1 - lock.x);
      const cos = Math.cos(a), sin = Math.sin(a);
      const pts = [[-W, -H], [W, -H], [W, H], [-W, H]];
      corners.forEach((c, i) => {
        const [px, py] = pts[i];
        const x = cx.x + px * cos - py * sin, y = cy.x + px * sin + py * cos;
        const ox = i === 1 || i === 2 ? -ARM : 0, oy = i >= 2 ? -ARM : 0;
        c.style.transform = `translate(${x + ox}px, ${y + oy}px) rotate(${a}rad)`;
        c.style.transformOrigin = `${-ox}px ${-oy}px`;
        const rr = Math.max(0, rad.x) + 'px';
        c.style.borderRadius = ['', '', '', ''].map((_, k) => (k === i ? rr : '0')).join(' ');
      });
      dot.style.transform = `translate(${m.x - 2}px, ${m.y - 2}px) scale(${1 + press.x * 0.8})`;
      dot.style.opacity = String(1 - lock.x * 0.6);
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
