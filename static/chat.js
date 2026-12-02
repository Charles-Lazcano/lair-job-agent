/* Claude Code chat panel. Talks to bridge/claude_bridge.py (ws://localhost:8766/ws/claude) with the same login cookie. */
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const PORT = 8766;
  const log = $('#chat-log'), input = $('#chat-text');
  let ws = null, busy = false, streamEl = null, thinkingEl = null, retry = 0, pendingReload = false;
  const tools = {};   // tool_use id -> element

  // ---------------- panel ----------------
  function open() {
    if (!document.body.classList.contains('ui-open')) window.Cave?.focusComputer();
    $('#chat').classList.add('open'); $('#chat').setAttribute('aria-hidden', 'false'); document.body.classList.add('chat-open');
    setTimeout(() => input.focus(), 50);
    if (!ws || ws.readyState > 1) connect();
  }
  function close() { $('#chat').classList.remove('open'); $('#chat').setAttribute('aria-hidden', 'true'); document.body.classList.remove('chat-open'); }
  const isOpen = () => $('#chat').classList.contains('open');
  $('#nav-claude').addEventListener('click', () => isOpen() ? close() : open());
  $('#chat-close').addEventListener('click', close);
  addEventListener('keydown', e => {
    if (e.ctrlKey && (e.key === '`' || e.code === 'Backquote')) { e.preventDefault(); isOpen() ? close() : open(); return; }
    if (e.key === 'Escape' && isOpen()) {
      e.stopImmediatePropagation(); e.preventDefault();
      if (busy) send({ t: 'interrupt' }); else close();
    }
  }, true);

  // ---------------- move + resize ----------------
  // drag the header to move, drag any edge or corner to resize, double-click the header to dock it back
  const panel = $('#chat'), GEO = 'lair-chat-geo', MIN_W = 340, MIN_H = 280;
  ['n', 's', 'e', 'w', 'nw', 'ne', 'sw', 'se'].forEach(d => { const g = document.createElement('div'); g.className = 'chat-grip ' + d; g.dataset.grip = d; panel.appendChild(g); });
  const clampGeo = g => {
    const w = Math.min(Math.max(MIN_W, g.w), innerWidth - 16), h = Math.min(Math.max(MIN_H, g.h), innerHeight - 16);
    return { w, h, x: Math.min(Math.max(8, g.x), innerWidth - w - 8), y: Math.min(Math.max(8, g.y), innerHeight - h - 8) };
  };
  function applyGeo(g) {
    if (!g) { panel.classList.remove('floating'); ['left', 'top', 'width', 'height', 'right', 'bottom'].forEach(p => panel.style[p] = ''); document.body.classList.add('chat-docked'); return; }
    g = clampGeo(g);
    Object.assign(panel.style, { left: g.x + 'px', top: g.y + 'px', width: g.w + 'px', height: g.h + 'px', right: 'auto', bottom: 'auto' });
    panel.classList.add('floating'); document.body.classList.remove('chat-docked');
    return g;
  }
  let geo = null; try { geo = JSON.parse(localStorage.getItem(GEO)); } catch (_) {}
  geo = applyGeo(geo) || null;
  panel.addEventListener('pointerdown', e => {
    const grip = e.target.dataset?.grip;
    const head = !grip && e.target.closest('.chat-head') && !e.target.closest('button, input, label, a');
    if (e.button !== 0 || (!grip && !head)) return;
    e.preventDefault();
    const r = panel.getBoundingClientRect(), sx = e.clientX, sy = e.clientY, start = { x: r.left, y: r.top, w: r.width, h: r.height };
    panel.classList.add('dragging'); panel.setPointerCapture(e.pointerId);
    let raf = 0, cur = start;
    const move = ev => {
      const dx = ev.clientX - sx, dy = ev.clientY - sy; let { x, y, w, h } = start;
      if (head) { x += dx; y += dy; }
      else {
        if (grip.includes('e')) w += dx;
        if (grip.includes('s')) h += dy;
        if (grip.includes('w')) { w = Math.max(MIN_W, w - dx); x = start.x + start.w - w; }
        if (grip.includes('n')) { h = Math.max(MIN_H, h - dy); y = start.y + start.h - h; }
      }
      cur = { x, y, w, h };
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; applyGeo(cur); });
    };
    const up = () => {
      panel.removeEventListener('pointermove', move); panel.removeEventListener('pointerup', up); panel.removeEventListener('pointercancel', up);
      cancelAnimationFrame(raf); geo = applyGeo(cur); panel.classList.remove('dragging');
      if (cur !== start) localStorage.setItem(GEO, JSON.stringify(geo));
    };
    panel.addEventListener('pointermove', move); panel.addEventListener('pointerup', up); panel.addEventListener('pointercancel', up);
  });
  panel.querySelector('.chat-head').addEventListener('dblclick', e => { if (e.target.closest('button')) return; geo = null; localStorage.removeItem(GEO); applyGeo(null); });
  addEventListener('resize', () => { if (geo) geo = applyGeo(geo); });

  // ---------------- connection ----------------
  function setState(s) { const el = $('#chat-state'); el.textContent = s; el.className = 'chat-state' + (s === 'working' ? ' busy' : s === 'online' ? ' on' : ''); }
  function connect() {
    try { ws = new WebSocket(`ws://${location.hostname}:${PORT}/ws/claude`); } catch (_) { return schedule(); }
    ws.onopen = () => { retry = 0; setState(busy ? 'working' : 'online'); };
    ws.onclose = ev => {
      setState('offline');
      if (ev.code === 4401) { add('err', 'The chat bridge refused the connection (not logged in). Reload the page.'); return; }
      schedule();
    };
    ws.onmessage = m => { try { handle(JSON.parse(m.data)); } catch (e) { console.error(e); } };
  }
  function schedule() { if (retry === 3) add('note', 'Chat bridge not reachable. It starts with The Lair (bridge/claude_bridge.py on port 8766). Retrying...'); setTimeout(connect, Math.min(15000, 1000 * 2 ** retry++)); }
  function send(obj) { if (ws && ws.readyState === 1) { ws.send(JSON.stringify(obj)); return true; } add('err', 'Not connected to the chat bridge.'); return false; }

  // ---------------- rendering ----------------
  function scroll() { log.scrollTop = log.scrollHeight; }
  function add(cls, text, html) { const d = document.createElement('div'); d.className = 'msg ' + cls; if (html) d.innerHTML = html; else d.textContent = text; log.appendChild(d); scroll(); return d; }
  function md(t) {   // tiny, safe markdown: code fences, inline code, bold
    return esc(t).replace(/```[a-z]*\n([\s\S]*?)```/g, (_, c) => `<pre class="tool-pre">${c}</pre>`).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  }
  function diffHTML(d) {
    return esc(d).split('\n').map(l => l.startsWith('+') && !l.startsWith('+++') ? `<span class="add">${l}</span>` : l.startsWith('-') && !l.startsWith('---') ? `<span class="del">${l}</span>` : l.startsWith('@@') ? `<span class="hunk">${l}</span>` : l).join('\n');
  }
  function stopThinking() { thinkingEl?.remove(); thinkingEl = null; }
  function thinking() { if (thinkingEl) return; thinkingEl = document.createElement('div'); thinkingEl.className = 'thinking'; thinkingEl.innerHTML = '<i></i><i></i><i></i> thinking…'; log.appendChild(thinkingEl); scroll(); }
  function toolLabel(name, inp) { return inp.file_path || inp.path || inp.command || inp.pattern || inp.url || inp.query || ''; }

  function handle(ev) {
    switch (ev.t) {
      case 'history': log.innerHTML = ''; Object.keys(tools).forEach(k => delete tools[k]); (ev.events || []).forEach(e => handle({ ...e, _replay: true })); break;
      case 'status':
        busy = !!ev.busy; setState(ws?.readyState === 1 ? (busy ? 'working' : 'online') : 'offline');
        $('#chat-session').textContent = ev.session_id ? `session ${ev.session_id.slice(0, 8)}` : 'new session';
        $('#chat-auto').checked = !!ev.auto_edits; $('#chat-undo').disabled = !ev.can_undo;
        if (window.LairUI) window.LairUI.claudeBusy = busy;
        if (!busy) { stopThinking(); streamEl = null; if (pendingReload) { pendingReload = false; reloadPage(); } }
        else if (!ev._replay) thinking();
        break;
      case 'user': stopThinking(); add('user', ev.text); streamEl = null; if (!ev._replay) thinking(); break;
      case 'thinking': thinking(); break;
      case 'delta': stopThinking(); if (!streamEl) streamEl = add('assistant', ''); streamEl.textContent += ev.text; scroll(); break;
      case 'text':
        stopThinking();
        if (streamEl) { streamEl.innerHTML = md(ev.text); streamEl = null; } else add('assistant', '', md(ev.text));
        break;
      case 'tool_use': {
        stopThinking(); streamEl = null;
        const d = document.createElement('details'); d.className = 'tool';
        d.innerHTML = `<summary><b>${esc(ev.name)}</b> <span>${esc(String(toolLabel(ev.name, ev.input || {})).slice(0, 90))}</span><span class="st run">running</span></summary>` +
          (ev.diff ? `<pre class="diff">${diffHTML(ev.diff)}</pre>` : '') + `<pre class="out" hidden></pre>`;
        log.appendChild(d); tools[ev.id] = d; scroll(); break;
      }
      case 'tool_result': {
        const d = tools[ev.id]; if (!d) break;
        const st = d.querySelector('.st'); st.textContent = ev.is_error ? 'error' : 'done'; st.className = 'st ' + (ev.is_error ? 'bad' : 'ok');
        const out = d.querySelector('.out'); if (ev.content) { out.hidden = false; out.textContent = ev.content; }
        if (ev.is_error) d.open = true;
        if (!ev._replay && busy) thinking();
        break;
      }
      case 'approval': approval(ev); break;
      case 'approval_done': {
        const c = log.querySelector(`.approval[data-id="${ev.id}"]`);
        if (c) { c.classList.add('done'); c.querySelector('.row').innerHTML = `<span class="hint">${ev.allow ? 'Approved' : 'Denied'}${ev.why ? ' (' + esc(ev.why) + ')' : ''}</span>`; }
        break;
      }
      case 'result': stopThinking(); add('note', `done · ${ev.turns || 0} turns · ${((ev.duration_ms || 0) / 1000).toFixed(1)}s${ev.cost_usd != null ? ` · ~$${ev.cost_usd.toFixed(3)} equivalent (billed to your Claude plan)` : ''}`); break;
      case 'commit': add('note', `committed ${ev.sha.slice(0, 7)} (${(ev.files || []).length} file${(ev.files || []).length === 1 ? '' : 's'}). Undo last change reverts it.`); break;
      case 'note': add('note', ev.text); break;
      case 'error': stopThinking(); add('err', ev.text); break;
      case 'cleared': log.innerHTML = ''; add('note', 'New session started.'); break;
      case 'files_changed': if (!ev._replay) hotReload(ev.paths || []); break;
    }
  }

  function approval(ev) {
    stopThinking();
    const kinds = { edit: 'Edit a file', bash: 'Run a command', install: 'Install a package', delete: 'Delete files', tool: `Use ${ev.tool}` };
    const c = document.createElement('div'); c.className = 'approval'; c.dataset.id = ev.id;
    const inp = ev.input || {};
    c.innerHTML = `<div class="what">${esc(kinds[ev.kind] || 'Approve')}: ${esc(inp.file_path || inp.description || ev.tool)}</div>` +
      (ev.diff ? `<pre class="diff">${diffHTML(ev.diff)}</pre>` : '') +
      (inp.command ? `<pre>${esc(inp.command)}</pre>` : '') +
      (!ev.diff && !inp.command ? `<pre>${esc(JSON.stringify(inp, null, 2)).slice(0, 2000)}</pre>` : '') +
      `<div class="row"><button class="btn small primary" data-ok="1">Approve</button><button class="btn small" data-ok="0">Deny</button></div>`;
    c.addEventListener('click', e => { const b = e.target.closest('[data-ok]'); if (b) send({ t: 'approve', id: ev.id, allow: b.dataset.ok === '1' }); });
    log.appendChild(c); scroll();
  }

  // ---------------- hot reload ----------------
  function reloadPage() {
    sessionStorage.setItem('lair-reopen', JSON.stringify({ chat: isOpen(), view: document.querySelector('#nav button.active')?.dataset.view || 'board' }));
    location.reload();
  }
  function hotReload(paths) {
    let css = false, page = false, py = false;
    paths.forEach(p => { if (/^static\/.*\.css$/.test(p)) css = true; else if (/^static\/.*\.(js|html)$/.test(p) || p === 'loading.html') page = true; else if (/\.py$/.test(p)) py = true; });
    if (css) document.querySelectorAll('link[rel=stylesheet]').forEach(l => { if (/ui\.css/.test(l.href)) l.href = 'ui.css?v=' + Date.now(); });
    if (py) add('note', 'Python changed: the app is restarting (uvicorn --reload). It reconnects by itself.');
    if (page) { if (busy) { pendingReload = true; add('note', 'Page code changed: reloading when Claude finishes.'); } else reloadPage(); }
  }

  // ---------------- input ----------------
  function submit() {
    const t = input.value.trim(); if (!t) return;
    if (busy) { add('err', 'Claude is still working. Esc interrupts.'); return; }
    if (send({ t: 'send', text: t })) { input.value = ''; autosize(); }
  }
  function autosize() { input.style.height = 'auto'; input.style.height = Math.min(180, input.scrollHeight) + 'px'; }
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } });
  $('#chat-send').addEventListener('click', submit);
  $('#chat-new').addEventListener('click', () => send({ t: 'new_session' }));
  $('#chat-undo').addEventListener('click', () => send({ t: 'undo' }));
  $('#chat-auto').addEventListener('change', e => send({ t: 'auto_edits', on: e.target.checked }));
  document.querySelector('.chat-quick').addEventListener('click', async e => {
    const q = e.target.closest('[data-quick]')?.dataset.quick; if (!q) return;
    if (q === 'restyle') { input.value = 'Restyle the computer UI: '; input.focus(); autosize(); return; }
    try {
      const rows = await fetch('/api/autopilot/log?limit=300').then(r => r.json());
      const err = rows.find(r => !r.ok);
      if (!err) { add('note', 'No errors in the autopilot log.'); return; }
      ask(`Explain this error from the autopilot log and suggest a fix. Don't change anything yet.\n\n[${err.kind}] ${err.what}${err.target ? '\ntarget: ' + err.target : ''}`, true);
    } catch (_) { add('err', 'Could not read the autopilot log.'); }
  });

  function ask(text, sendNow) { open(); input.value = text; autosize(); if (sendNow) setTimeout(submit, 150); }
  window.LairChat = { open, close, ask, get busy() { return busy; } };

  // reopen after a hot reload
  const re = sessionStorage.getItem('lair-reopen');
  if (re) {
    sessionStorage.removeItem('lair-reopen');
    const st = JSON.parse(re);
    const t = setInterval(() => { if (window.Cave && window.LairUI) { clearInterval(t); window.Cave.seatInstant?.(); if (st.view) document.querySelector(`#nav button[data-view="${st.view}"]`)?.click(); if (st.chat) open(); } }, 200);
  }
  connect();
})();
