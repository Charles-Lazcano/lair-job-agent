/* The Lair v2: the computer UI (only visible while seated at the computer) + presence/autopilot glue. */
(() => {
  const STATUSES = ['new', 'saved', 'tailored', 'applied', 'interviewing', 'offer', 'rejected', 'skipped'];
  const APPLIED_LIKE = new Set(['applied', 'interviewing', 'offer', 'rejected']);
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const now = () => Math.floor(Date.now() / 1000);
  const when = t => t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '';
  const age = j => { const t = j.posted_at || j.first_seen; if (!t) return ''; const s = now() - t; return s < 3600 ? Math.max(1, s / 60 | 0) + 'm' : s < 86400 ? (s / 3600 | 0) + 'h' : (s / 86400 | 0) + 'd'; };

  let jobs = [], view = 'board', sort = { key: 'age', asc: true }, current = null, status = {}, reportShownFor = '';
  const liveScored = new Set();

  async function api(method, path, body) {
    const r = await fetch(path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
    if (r.status === 401) { location.href = '/login'; throw new Error('not logged in'); }
    if (!r.ok) { let m = r.status + ' ' + r.statusText; try { const j = await r.json(); m = j.detail || m; } catch (_) {} const err = new Error(m); err.status = r.status; throw err; }
    return r.json();
  }
  // Claude-backed buttons: if the budget is used up, ask before spending more
  async function apiBudget(method, path, body) {
    try { return await api(method, path, body); }
    catch (e) {
      if (e.status !== 402) throw e;
      if (!confirm('Over budget. Run anyway?')) throw new Error('Skipped: over budget.');
      return api(method, path + (path.includes('?') ? '&' : '?') + 'force=1', body);
    }
  }
  function toast(msg, err) { const t = $('#toast'); t.textContent = msg; t.className = 'toast show' + (err ? ' err' : ''); clearTimeout(toast.t); toast.t = setTimeout(() => t.className = 'toast', err ? 7000 : 3500); }

  // ---------------- shared state for the 3D screens ----------------
  const LairUI = window.LairUI = { stats: {}, topJobs: [], feed: [], agentBusy: false, away: false, needs: 0, open, close };

  // ---------------- open / close ----------------
  // deep link: localhost:8000/#answers (or #settings, #autopilot...) walks to the computer and opens that page
  let startView = decodeURIComponent((location.hash || '').slice(1));
  addEventListener('load', () => { if (startView) setTimeout(() => (window.Cave?.openNow || window.Cave?.focusComputer)?.(), 150); });
  function open() {
    document.body.classList.add('ui-open'); $('#ui').setAttribute('aria-hidden', 'false');
    if (startView && TITLES[startView]) { const v = startView; startView = ''; history.replaceState(null, '', location.pathname); loadJobs(); setView(v); return; }
    loadJobs(); refreshView();
    maybeReport();
  }
  function close() {
    closeDrawer(); $('#report').hidden = true;
    document.body.classList.remove('ui-open'); $('#ui').setAttribute('aria-hidden', 'true');
    document.activeElement?.blur?.();
    window.Cave?.leaveComputer();
  }
  addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !document.body.classList.contains('ui-open')) return;
    if (!$('#report').hidden) { $('#report').hidden = true; return; }
    if ($('#drawer').classList.contains('open')) { closeDrawer(); return; }
    close();
  });
  $('#btn-leave').addEventListener('click', close);

  // ---------------- nav ----------------
  const TITLES = {
    board: ['Board', 'Every job that matches your filters'], applied: ['Applied', 'Applications out, interviews and offers'],
    people: ['People', 'Recruiters, engineers and leaders found for your jobs'], outreach: ['Outreach', 'Emails the autopilot sent or would send, and replies'],
    autopilot: ['Autopilot', 'What runs while you are away, and what needs you'], settings: ['Settings', 'Keys, accounts and setup'],
    costs: ['Costs', 'Claude API spend by feature and model, against your budget'],
    answers: ['Answers', 'Application questions answered once, used on every application'],
  };
  $('#nav').addEventListener('click', e => { const b = e.target.closest('button[data-view]'); if (b) setView(b.dataset.view); });
  function setView(v) {
    view = v;
    document.querySelectorAll('#nav button').forEach(b => b.classList.toggle('active', b.dataset.view === v));
    $('#view-title').textContent = TITLES[v][0]; $('#view-sub').textContent = TITLES[v][1];
    $('#view-jobs').hidden = !(v === 'board' || v === 'applied');
    ['people', 'outreach', 'autopilot', 'settings', 'costs', 'answers'].forEach(k => { $('#view-' + k).hidden = v !== k; });
    $('#stats').hidden = v === 'settings' || v === 'costs' || v === 'answers';
    refreshView();
  }
  function refreshView() {
    if (view === 'board' || view === 'applied') render();
    if (view === 'people') renderPeople();
    if (view === 'outreach') renderOutreach();
    if (view === 'autopilot') renderAutopilot();
    if (view === 'settings') renderSettings();
    if (view === 'costs') renderCosts();
    if (view === 'answers') renderAnswers();
  }

  // ---------------- Answers sheet ----------------
  // common application questions, answered once; saving writes the autopilot's answer bank (data/answers.yaml)
  async function renderAnswers() {
    const el = $('#view-answers');
    let d; try { d = await api('GET', '/api/answer_sheet'); } catch (e) { el.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    const sections = [...new Set(d.questions.map(q => q.section))];
    const input = q => {
      const v = d.values[q.id] ?? '';
      if (q.kind === 'text') return `<input type="text" class="ans-in" data-id="${q.id}" value="${esc(v)}" placeholder="leave blank to skip">`;
      const opts = q.kind === 'yesno' ? ['Yes', 'No'] : q.options;
      return `<select class="ans-in" data-id="${q.id}"><option value="">(skip: send to Needs me)</option>${opts.map(o => `<option${o === v ? ' selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
    };
    el.innerHTML = `<div class="ans-top panel"><div><b>${d.saved ? 'Saved answers' : 'Suggested answers, not saved yet'}</b>
        <div class="hint">${d.saved ? 'The autopilot uses these on every application. Change anything and save again.' : 'Pre-filled with suggestions from your profile. Nothing is used until you press Save. Blank or "skip" means that question goes to Needs me.'}</div></div>
        <button class="btn primary" id="ans-save">Save answers</button></div>
      <div class="hint ans-fixed">Already answered from your profile (settings.yaml): name, email, phone, links, school, degree, major, graduation date, work authorization and sponsorship.</div>
      ${sections.map(s => `<div class="panel ans-sec"><h3>${esc(s)}</h3>${d.questions.filter(q => q.section === s).map(q => `
        <label class="ans-row"><span class="ans-q">${esc(q.q)}${q.help ? `<span class="hint">${esc(q.help)}</span>` : ''}</span>${input(q)}</label>`).join('')}</div>`).join('')}
      <div class="ans-bottom"><button class="btn primary" id="ans-save2">Save answers</button></div>`;
    const save = async b => {
      const values = {}; el.querySelectorAll('.ans-in').forEach(i => values[i.dataset.id] = i.value.trim());
      b.disabled = true;
      try { const r = await api('POST', '/api/answer_sheet', { values }); toast(`Saved. The autopilot now answers ${r.rules} kinds of questions from your sheet.`); renderAnswers(); }
      catch (e) { toast(e.message, true); } finally { b.disabled = false; }
    };
    $('#ans-save').onclick = e => save(e.currentTarget); $('#ans-save2').onclick = e => save(e.currentTarget);
  }

  // ---------------- jobs table ----------------
  async function loadJobs() {
    try { jobs = await api('GET', '/api/jobs'); } catch (e) { toast(e.message, true); return; }
    stats(); if (view === 'board' || view === 'applied') render();
  }
  function stats() {
    const day = now() - 86400, week = now() - 7 * 86400;
    const s = {
      total: jobs.length, new: jobs.filter(j => (j.first_seen || 0) >= day).length,
      tailored: jobs.filter(j => j.tailored_pdf || j.status === 'tailored').length,
      applied: jobs.filter(j => j.applied_at || APPLIED_LIKE.has(j.status)).length,
      interviewing: jobs.filter(j => j.status === 'interviewing').length, offers: jobs.filter(j => j.status === 'offer').length,
      week: jobs.filter(j => (j.applied_at || 0) >= week).length,
    };
    Object.entries(s).forEach(([k, v]) => { const el = $('#st-' + k); if (el) el.textContent = v; });
    LairUI.stats = s;
    LairUI.topJobs = [...jobs].filter(j => j.fit != null).sort((a, b) => b.fit - a.fit).slice(0, 8);
    if (!LairUI.topJobs.length) LairUI.topJobs = jobs.slice(0, 8);
  }
  // preferred areas come from settings.yaml (filters.preferred_locations) via /api/status
  let PREF = {}, prefKey = '';
  const LOC = { remote: /remote/i, us: /united states|\bUSA?\b|remote in (us|usa|united states)/i };
  const isPref = j => Object.values(PREF).some(r => r.test(j.location || ''));
  function setPreferred(p) {
    const k = JSON.stringify(p || {}); if (k === prefKey) return; prefKey = k;
    PREF = {}; Object.entries(p || {}).forEach(([n, rx]) => { try { PREF[n] = new RegExp(rx, 'i'); } catch (_) {} });
    const sel = $('#f-location'), cur = sel.value;
    sel.innerHTML = `<option value="">Anywhere</option>${Object.keys(PREF).length ? '<option value="preferred">Preferred areas</option>' : ''}`
      + Object.keys(PREF).map(n => `<option value="p:${esc(n)}">${esc(n)}</option>`).join('')
      + '<option value="remote">Remote</option><option value="us">United States</option>';
    sel.value = [...sel.options].some(o => o.value === cur) ? cur : '';
    render();
  }
  // pay as a yearly number for sorting ("$25/hr" -> 25 * 2080)
  const payNum = s => { const m = /\$\s?([\d,.]+)\s?([kK])?/.exec(s || ''); if (!m) return -1; let v = parseFloat(m[1].replace(/,/g, '')) * (m[2] ? 1000 : 1); if (/hr|hour/i.test(s) || v < 400) v *= 2080; return v; };
  function filtered() {
    const q = $('#f-search').value.trim().toLowerCase(), src = $('#f-source').value, kind = $('#f-kind').value, st = $('#f-status').value;
    const lv = $('#f-location').value;
    const loc = lv === 'preferred' ? { test: s => Object.values(PREF).some(r => r.test(s)) } : lv.startsWith('p:') ? PREF[lv.slice(2)] : LOC[lv];
    const days = +$('#f-posted').value, cut = days ? now() - days * 86400 : 0;
    let out = jobs.filter(j => (!q || (j.company + ' ' + j.title).toLowerCase().includes(q)) && (!src || j.source === src) && (!kind || j.kind === kind) &&
      (!st || (st === '__manual__' ? j.auto_state === 'manual' : st === '__needs__' ? j.auto_state === 'needs_me' : j.status === st)) && (!loc || loc.test(j.location || '')) && (!cut || (j.posted_at || j.first_seen || 0) >= cut) &&
      (view !== 'applied' || j.applied_at || APPLIED_LIKE.has(j.status)));
    const k = sort.key, d = sort.asc ? 1 : -1;
    out.sort((a, b) => k === 'age' ? d * ((b.posted_at || b.first_seen || 0) - (a.posted_at || a.first_seen || 0))
      : k === 'fit' ? d * ((b.fit ?? -1) - (a.fit ?? -1)) : k === 'pay' ? d * (payNum(b.salary) - payNum(a.salary)) : k === 'status' ? d * (STATUSES.indexOf(a.status) - STATUSES.indexOf(b.status))
      : d * String(a[k] || '').localeCompare(String(b[k] || '')));
    return out;
  }
  const statusSel = j => `<select class="status-sel" data-id="${esc(j.id)}" aria-label="status">${STATUSES.map(s => `<option${s === j.status ? ' selected' : ''}>${s}</option>`).join('')}</select>`;
  const fitCell = j => j.fit == null ? '<span class="fit lo">–</span>' : `<span class="fit ${j.fit >= 70 ? 'hi' : j.fit >= 50 ? 'mid' : 'lo'}" title="${esc(j.fit_reason)}">${j.fit}</span>`;
  function render() {
    const rows = filtered();
    $('#f-count').textContent = `${rows.length} of ${jobs.length}`;
    $('#empty').hidden = rows.length > 0;
    $('#job-rows').innerHTML = rows.slice(0, 600).map(j => `
      <tr data-id="${esc(j.id)}" class="${current && current.id === j.id ? 'active' : ''}">
        <td class="company" title="${esc(j.company)}">${esc(j.company)}</td>
        <td><span class="kind ${esc(j.kind)}">${j.kind === 'intern' ? 'Intern' : 'New grad'}</span>${esc(j.title)}${resumeChip(j)}</td>
        <td class="loc" title="${esc(j.location)}${isPref(j) ? ' (preferred area)' : ''}">${isPref(j) ? '<span class="pref">&#9733;</span>' : ''}${esc(j.location)}</td>
        <td class="pay">${j.salary ? esc(j.salary) : '<span class="muted">–</span>'}</td>
        <td>${fitCell(j)}</td><td class="age">${age(j)}</td><td>${statusSel(j)}</td></tr>`).join('');
    document.querySelectorAll('.jobs th').forEach(th => { th.classList.toggle('sorted', th.dataset.sort === sort.key); th.classList.toggle('asc', th.dataset.sort === sort.key && !sort.asc); });
  }
  ['#f-search', '#f-source', '#f-kind', '#f-status', '#f-location', '#f-posted'].forEach(s => $(s).addEventListener(s === '#f-search' ? 'input' : 'change', render));
  $('#f-status').innerHTML += STATUSES.map(s => `<option>${s}</option>`).join('');
  $('#f-status').innerHTML += '<option value="__manual__">Apply yourself (not automated)</option><option value="__needs__">Autopilot needs me</option>';
  document.querySelectorAll('.jobs th').forEach(th => th.addEventListener('click', () => { sort = { key: th.dataset.sort, asc: sort.key === th.dataset.sort ? !sort.asc : true }; render(); }));
  $('#job-rows').addEventListener('click', e => { if (e.target.closest('select')) return; const tr = e.target.closest('tr[data-id]'); if (tr) openJob(tr.dataset.id); });
  document.addEventListener('change', e => { if (e.target.classList.contains('status-sel')) setStatus(e.target.dataset.id, e.target.value); });

  function merge(j) { const i = jobs.findIndex(x => x.id === j.id); const l = { ...j }; delete l.description; delete l.people; delete l.events; if (i >= 0) jobs[i] = { ...jobs[i], ...l }; stats(); }
  async function setStatus(id, st) {
    try { const j = await api('PATCH', `/api/jobs/${encodeURIComponent(id)}`, { status: st }); merge(j); render(); if (current?.id === id) openJob(id); }
    catch (e) { toast(e.message, true); }
  }

  // ---------------- drawer ----------------
  const links = c => Object.entries({
    recruiters: `site:linkedin.com/in "${c}" (recruiter OR "talent acquisition" OR "university recruiter")`,
    engineers: `site:linkedin.com/in "${c}" "software engineer" ${status.people_area || ''}`,
    leaders: `site:linkedin.com/in "${c}" (CTO OR "head of engineering" OR "engineering manager" OR "VP engineering")`,
  }).map(([k, q]) => `<a href="https://www.google.com/search?q=${encodeURIComponent(q)}" target="_blank" rel="noopener">${k} ↗</a>`).join(' &middot; ');

  // the resume that went out with this application (base, or the tailored Jake's-format PDF), linked
  const resumeHref = j => `/files/${j.resume_used === 'base' ? '__base__' : encodeURIComponent(j.resume_used)}`;
  const resumeChip = j => j.resume_used ? `<a class="res-chip ${j.resume_used === 'base' ? 'base' : 'tailored'}" href="${resumeHref(j)}" target="_blank" title="Resume sent with this application: ${esc(j.resume_used === 'base' ? 'base resume' : j.resume_used)}" onclick="event.stopPropagation()">${j.resume_used === 'base' ? 'Base resume' : 'Tailored'}</a>` : '';
  function drawerHTML(j) {
    const people = j.people || [], ev = j.events || [], gaps = j.gaps || [];
    return `<h2>${esc(j.title)}</h2>
      <div class="meta">${esc(j.company)} &middot; ${esc(j.location)} &middot; ${esc(j.source)} &middot; ${age(j)} ago${j.salary ? ' &middot; ' + esc(j.salary) : ''}</div>
      <div class="row"><a href="${esc(j.url)}" target="_blank" rel="noopener">Open posting ↗</a>${statusSel(j)}
        ${j.fit != null ? `<span class="pill ${j.fit >= 70 ? 'ok' : j.fit >= 50 ? 'warn' : ''}">fit ${j.fit}</span>` : ''}${j.auto_state ? `<span class="pill">${esc(j.auto_state)}</span>` : ''}</div>
      ${j.fit_reason ? `<div class="hint" style="margin-top:6px">${esc(j.fit_reason)}</div>` : ''}
      <div class="actions">
        <button class="btn small" data-act="fetch_jd">Fetch JD</button>
        <button class="btn small" data-act="score">Score fit</button>
        <button class="btn small primary" data-act="tailor">Tailor resume</button>
        <button class="btn small" data-act="review"${status.codex?.installed ? '' : ' disabled title="Codex CLI not installed"'}>Review with Codex</button>
        <button class="btn small" data-act="people">Find people</button>
        <button class="btn small" data-act="prefill">Open &amp; prefill</button>
        <button class="btn small" data-act="autoapply">Auto-apply (dry run)</button>
        <button class="btn small" data-act="applied">Mark applied</button>
        <button class="btn small danger" data-act="remove">Remove job</button>
      </div>
      <div class="hint">Open &amp; prefill stops before Submit. Auto-apply here is always a dry run: it fills the form, screenshots it and logs what it would do.</div>
      <h3>Resume used</h3>
      ${j.resume_used ? `<a class="file-link" href="${resumeHref(j)}" target="_blank">${j.resume_used === 'base' ? `Base resume (${esc(status.upload_name || 'resume.pdf')})` : esc(j.resume_used)}</a> <span class="hint">sent with this application</span>` : '<div class="hint">Not applied yet. The autopilot sends your base resume unless this posting needs a tailored one.</div>'}
      <h3>Tailored resume</h3>
      ${j.tailored_pdf ? `<a class="file-link" href="/files/${encodeURIComponent(j.tailored_pdf)}" target="_blank">${esc(j.tailored_pdf)}</a> <a class="hint" href="/files/${encodeURIComponent(j.tailored_pdf.replace(/\.pdf$/, '.tex'))}" download>LaTeX for Overleaf</a>` : '<div class="hint">Not tailored yet.</div>'}
      ${reviewHTML(j.reviews?.resume, 'resume')}
      ${gaps.length ? `<div class="hint" style="margin-top:10px">Gaps: keywords from the posting that aren't on your resume (never added for you)</div><div class="gaps">${gaps.map(g => `<span>${esc(g)}</span>`).join('')}</div>` : ''}
      <h3>Notes</h3><textarea id="notes" placeholder="Saved automatically">${esc(j.notes || '')}</textarea>
      <h3>People (${people.length})</h3>
      ${people.map(p => personHTML(p)).join('') || '<div class="hint">No people yet. Find people, or search yourself:</div>'}
      <div class="hint" style="margin-top:6px">${links(j.company)}</div>
      <h3>Job description</h3>${j.description ? `<div class="jd">${esc(j.description)}</div>` : '<div class="hint">Not fetched yet.</div>'}
      <h3>Timeline</h3><ul class="timeline">${ev.map(e => `<li><time>${when(e.at)}</time>${esc(e.what)}</li>`).join('') || '<li>Nothing yet</li>'}</ul>`;
  }
  const VERDICT = { ok: ['ok', 'Codex approved'], fix: ['warn', 'Codex suggests fixes'], block: ['bad', 'Codex blocked'], error: ['bad', "Codex couldn't run"] };
  function reviewHTML(r, what) {
    if (!r) return '';
    const [cls, label] = VERDICT[r.verdict] || ['', r.verdict];
    const issues = r.issues || [];
    return `<details class="review ${cls}"${r.verdict !== 'ok' && what === 'resume' ? ' open' : ''}><summary><span class="pill ${cls}">${label}</span>${r.score != null ? `<span class="hint">score ${r.score}</span>` : ''}${r.round > 1 ? '<span class="hint">after one revision</span>' : ''}<span class="hint">${when(r.at)}</span></summary>
      ${r.summary ? `<p>${esc(r.summary)}</p>` : ''}
      ${issues.length ? `<ul>${issues.map(i => `<li><span class="sev ${esc(i.severity)}">${esc(i.severity)}</span> <b>${esc(i.where)}</b>: ${esc(i.problem)}${i.suggestion ? `<div class="sugg">${esc(i.suggestion)}</div>` : ''}</li>`).join('')}</ul>` : ''}</details>`;
  }
  const personHTML = p => `<div class="person ${p.contacted ? 'contacted' : ''}" data-pid="${p.id}">
      <div class="who"><span class="role ${esc(p.role_type)}">${esc(p.role_type)}</span><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.name)}</a>${p.company && view === 'people' ? `<span class="hint">${esc(p.company)}</span>` : ''}${p.contacted ? '<span class="pill ok">contacted</span>' : ''}</div>
      <div class="hl">${esc(p.headline)}</div>
      <textarea class="draft" maxlength="300" placeholder="(no draft)">${esc(p.draft || '')}</textarea>
      ${reviewHTML(current?.reviews?.note?.[String(p.id)], 'note')}
      <div class="row"><input type="email" class="p-email" placeholder="work email (optional)" value="${esc(p.email || '')}" style="flex:1">
        <button class="btn small" data-pact="copy">Copy</button><button class="btn small" data-pact="contacted"${p.contacted ? ' disabled' : ''}>Mark contacted</button>
        <span class="chars">${(p.draft || '').length}/300</span></div></div>`;

  async function openJob(id) {
    let j; try { j = await api('GET', `/api/jobs/${encodeURIComponent(id)}`); } catch (e) { toast(e.message, true); return; }
    current = j; $('#drawer-body').innerHTML = drawerHTML(j); $('#drawer').classList.add('open'); $('#drawer').setAttribute('aria-hidden', 'false'); render();
    // not scored by the nightly batch yet: one live Haiku call (fractions of a cent), skipped when over budget
    if (j.fit == null && status.has_api_key && status.has_resumes?.swe && !status.spend?.over && !liveScored.has(id)) {
      liveScored.add(id);
      api('POST', `/api/jobs/${encodeURIComponent(id)}/score`).then(r => { merge(r); if (current?.id === id) openJob(id); }).catch(() => {});
    }
  }
  function closeDrawer() { $('#drawer').classList.remove('open'); $('#drawer').setAttribute('aria-hidden', 'true'); current = null; if (view === 'board' || view === 'applied') render(); }
  $('#drawer-close').addEventListener('click', closeDrawer);

  const LABEL = { fetch_jd: 'Fetching job description', score: 'Scoring fit', tailor: 'Tailoring resume', people: 'Finding people', prefill: 'Opening and prefilling', autoapply: 'Auto-apply dry run', review: 'Codex is reviewing' };
  $('#drawer').addEventListener('click', async e => {
    const b = e.target.closest('[data-act]');
    if (b && current) {
      const id = current.id, act = b.dataset.act;
      if (act === 'applied') return setStatus(id, 'applied');
      if (act === 'remove') return removeJob(b, id, current.company);
      b.disabled = true; LairUI.agentBusy = true; pushFeed(LABEL[act] + ': ' + current.company);
      try {
        const res = await apiBudget('POST', `/api/jobs/${encodeURIComponent(id)}/${act}`, act === 'autoapply' ? { dry_run: true } : undefined);
        if (act === 'prefill') toast(`Opened ${res.ats} form: ${res.filled?.length || 0} fields filled. Review it and submit yourself.`);
        else if (act === 'autoapply') toast(res.status === 'dry_run' ? `Dry run: ${res.filled} fields filled, would submit. Screenshot saved.` : `${res.status}: ${res.reason || ''}`, res.status === 'needs');
        else { merge(res); toast(act === 'tailor' ? `Tailored: ${res.tailored_pdf}` : act === 'score' ? `Fit ${res.fit}: ${res.fit_reason}` : act === 'people' ? `Found ${res.people?.length || 0} people` : act === 'review' ? (VERDICT[res.reviews?.resume?.verdict]?.[1] || 'Codex reviewed the drafts') : 'Done'); }
      } catch (err) { toast(err.message, true); }
      finally { b.disabled = false; LairUI.agentBusy = false; if (current?.id === id) openJob(id); }
      return;
    }
    const pb = e.target.closest('[data-pact]'); if (!pb) return;
    personAction(pb);
  });
  async function personAction(pb) {
    const card = pb.closest('.person'), pid = +card.dataset.pid, draft = card.querySelector('.draft').value;
    if (pb.dataset.pact === 'copy') { await navigator.clipboard.writeText(draft).catch(() => {}); toast('Draft copied. Send it yourself.'); }
    else { try { await api('PATCH', `/api/people/${pid}`, { contacted: 1 }); card.classList.add('contacted'); pb.disabled = true; } catch (err) { toast(err.message, true); } }
  }
  let notesT;
  document.addEventListener('input', e => {
    if (e.target.id === 'notes' && current) { clearTimeout(notesT); const id = current.id, v = e.target.value; notesT = setTimeout(() => api('PATCH', `/api/jobs/${encodeURIComponent(id)}`, { notes: v }).then(merge).catch(err => toast(err.message, true)), 600); }
    if (e.target.classList.contains('draft')) { const c = e.target.closest('.person').querySelector('.chars'), n = e.target.value.length; c.textContent = `${n}/300`; c.classList.toggle('over', n > 300); }
  });
  document.addEventListener('focusout', e => {
    const card = e.target.closest?.('.person'); if (!card) return;
    if (e.target.classList.contains('draft')) api('PATCH', `/api/people/${card.dataset.pid}`, { draft: e.target.value }).catch(() => {});
    if (e.target.classList.contains('p-email')) api('PATCH', `/api/people/${card.dataset.pid}`, { email: e.target.value.trim() }).catch(err => toast(err.message, true));
  });

  // ---------------- people / outreach ----------------
  async function renderPeople() {
    const el = $('#view-people');
    try {
      const ppl = await api('GET', '/api/people');
      el.innerHTML = ppl.length ? `<div class="hint" style="margin-bottom:10px">${ppl.length} people. Add a work email you know to let the autopilot write to them.</div>` + ppl.map(personHTML).join('') : '<div class="empty">No people yet. Open a job and press Find people.</div>';
    } catch (e) { el.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  }
  $('#view-people').addEventListener('click', e => { const pb = e.target.closest('[data-pact]'); if (pb) personAction(pb); });

  async function renderOutreach() {
    const v = $('#view-outreach');
    try {
      const o = await api('GET', '/api/outreach');
      v.innerHTML = `<div class="grid2"><div><h3 class="hint" style="margin:0 0 8px">Emails</h3>${o.log.length ? o.log.map(l => `
        <div class="list-row"><span>${esc(l.what.replace(/^(DRY RUN: would email|sent to) /, ''))}</span><span class="muted">${when(l.at)}</span><span class="muted">${esc(l.target || '')}</span>
        <span class="pill ${l.ok ? (l.dry_run ? 'warn' : 'ok') : 'bad'}">${l.ok ? (l.dry_run ? 'dry run' : 'sent') : 'failed'}</span></div>`).join('') : '<div class="hint">Nothing yet. The autopilot writes emails during quiet hours (8am to 6pm Central, weekdays) for jobs it applied to.</div>'}</div>
        <div><h3 class="hint" style="margin:0 0 8px">Contacts</h3>${o.contacts.length ? o.contacts.map(c => `
        <div class="list-row"><span>${esc(c.name)}</span><span class="muted">${esc(c.email)}</span><span class="muted">${when(c.sent_at)}</span>
        <span class="pill ${c.opted_out ? 'bad' : c.replied ? 'ok' : ''}">${c.opted_out ? 'opted out' : c.replied ? 'replied' : 'sent'}</span></div>`).join('') : '<div class="hint">No one emailed yet.</div>'}</div></div>`;
    } catch (e) { v.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  }

  // ---------------- autopilot view ----------------
  let needs_cache = [];   // the Needs-me items last rendered (their job ids for the card buttons)
  async function renderAutopilot() {
    const v = $('#view-autopilot'), a = status.autopilot || {};
    let needs = [], log = [], ready = [];
    try { [needs, log, ready] = await Promise.all([api('GET', '/api/needs'), api('GET', '/api/autopilot/log?limit=120'), api('GET', '/api/ready')]); } catch (e) { toast(e.message, true); }
    needs_cache = needs;
    const c = a.caps || {}, t = a.today || {};
    v.innerHTML = `
      <div class="panel ready-panel"><div class="row" style="justify-content:space-between;margin:0"><b style="font-size:15px">Ready to submit (${ready.length})</b>
        <span class="hint">Filled out completely by the dry run, best fit first. "Open to submit" fills the form and leaves it open: you press Submit on the site yourself, then click "I submitted it".</span></div>
        <div id="ready">${ready.map(readyHTML).join('') || '<div class="hint" style="margin-top:10px">Nothing ready yet. Finished dry runs show up here.</div>'}</div></div>
      <div class="panel needs-panel"><b style="font-size:15px">Needs me (${needs.length})</b><div class="hint">Suggested answers are pre-filled from your resume, profile and saved answers. Check them, change anything, then save.</div><div style="margin-top:12px" id="needs">${needs.map(needHTML).join('') || '<div class="hint">Nothing needs you.</div>'}</div></div>
      <div class="grid2">
      <div class="panel">
        <div class="row" style="justify-content:space-between;margin:0 0 12px"><b style="font-size:15px">Status</b>
          <span class="pill ${a.paused ? 'warn' : a.away ? 'ok' : ''}">${a.paused ? 'paused' : a.away ? 'active (you are away)' : 'standing by (you are here)'}</span></div>
        <div class="kv">
          <span>Mode</span><b>${a.dry_run ? 'Dry run (nothing is submitted or sent)' : 'Live'}</b>
          <span>Doing</span><span style="color:var(--text)">${esc(a.doing || 'idle')}</span>
          <span>Applications today</span><span style="color:var(--text)">${t.applications ?? 0} / ${c.applications ?? 25}</span>
          <span>Emails today</span><span style="color:var(--text)">${t.emails ?? 0} / ${c.emails ?? 20} ${a.quiet_ok ? '' : '<span class="hint">(outside 8am to 6pm Central weekdays)</span>'}</span>
          <span>Fit threshold</span><span style="color:var(--text)">${a.fit_threshold ?? 70}</span>
          <span>Away after</span><span style="color:var(--text)">${a.idle_minutes ?? 10} min idle</span>
          <span>Last cycle</span><span style="color:var(--text)">${a.last_cycle ? when(a.last_cycle) : 'not yet'}</span>
          ${a.last_error ? `<span>Last error</span><span style="color:var(--danger)">${esc(a.last_error)}</span>` : ''}
        </div>
        <div class="row" style="margin-top:16px">
          <button class="btn small" id="ap-run">Run one cycle now</button>
          <button class="btn small" id="ap-report">Last away report</button>
        </div>
        <div class="hint" style="margin-top:8px">Settings live in <code>settings.yaml</code> under <code>autopilot:</code> (caps, quiet hours, threshold, blocklist). LinkedIn automation is not included.</div>
      </div>
    </div>
    <div class="panel" style="margin-top:16px"><b style="font-size:15px">Activity</b><div class="feed" style="margin-top:10px">${log.map(l => `<div class="fl"><time>${new Date(l.at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</time><span class="k">${esc(l.kind)}</span>
      <span class="${!l.ok ? 'bad' : l.dry_run ? 'dry' : ''}">${esc(l.what)}${l.screenshot ? ` <a href="/shots/${encodeURIComponent(l.screenshot)}" target="_blank">screenshot</a>` : ''}${!l.ok ? `<button class="fix-btn" data-fix="${l.id}">Fix this</button>` : ''}</span></div>`).join('') || '<div class="hint">No activity yet.</div>'}</div></div>`;
    v.querySelectorAll('[data-fix]').forEach(b => b.addEventListener('click', () => {
      const l = log.find(x => String(x.id) === b.dataset.fix); if (!l) return;
      window.LairChat?.ask(`Fix this autopilot error. Find the cause in the code and propose the smallest fix.\n\n[${l.kind}] ${l.what}${l.target ? '\ntarget: ' + l.target : ''}${l.job_id ? '\njob_id: ' + l.job_id : ''}`, true);
    }));
    fillSuggestions(needs);
  }
  // ---------------- remove job (two clicks: deletes it everywhere and it never comes back on ingest) ----------------
  async function removeJob(b, id, name) {
    if (!b.classList.contains('confirm')) {
      b.classList.add('confirm'); b.textContent = 'Click again to remove';
      setTimeout(() => { if (b.isConnected && !b.disabled) { b.classList.remove('confirm'); b.textContent = 'Remove job'; } }, 5000);
      return false;
    }
    b.disabled = true;
    try {
      await api('DELETE', `/api/jobs/${encodeURIComponent(id)}`);
      jobs = jobs.filter(j => j.id !== id); stats();
      if (current && current.id === id) closeDrawer();
      toast(`${name} removed. It won't come back on the next refresh.`);
      if (view === 'autopilot') renderAutopilot(); else render();
      poll(); return true;
    } catch (err) { toast(err.message, true); b.disabled = false; b.textContent = 'Remove job'; b.classList.remove('confirm'); return false; }
  }
  // ---------------- ready to submit ----------------
  const readyHTML = r => `<div class="ready-card" data-rid="${esc(r.id)}">
      <div class="ready-main"><div><b>${esc(r.company)}</b> <span class="kind ${esc(r.kind)}">${r.kind === 'intern' ? 'Intern' : 'New grad'}</span> ${r.fit != null ? `<span class="fit ${r.fit >= 70 ? 'hi' : 'mid'}" title="${esc(r.fit_reason)}">${r.fit}</span>` : ''}</div>
        <div class="ready-title">${esc(r.title)}</div><div class="hint">${esc(r.location || '')}${r.filled_at ? ' · filled ' + when(r.filled_at) : ''}</div></div>
      <div class="ready-actions">
        ${r.resume_used ? `<a class="res-chip ${r.resume_used === 'base' ? 'base' : 'tailored'}" href="/files/${r.resume_used === 'base' ? '__base__' : encodeURIComponent(r.resume_used)}" target="_blank">${r.resume_used === 'base' ? 'Base resume' : 'Tailored resume'}</a>` : ''}
        ${r.screenshot ? `<a class="btn small" href="/shots/${encodeURIComponent(r.screenshot)}" target="_blank">Screenshot</a>` : ''}
        <a class="btn small" href="${esc(r.url)}" target="_blank" rel="noopener">Posting ↗</a>
        <button class="btn small primary" data-ready="open">Open to submit</button>
        <button class="btn small" data-ready="done" title="You pressed Submit on the site: marks it applied and done">I submitted it</button>
        <button class="btn small danger" data-ready="remove">Remove job</button></div></div>`;
  $('#view-autopilot').addEventListener('click', async e => {
    const b = e.target.closest('[data-ready]'); if (!b) return;
    const card = b.closest('.ready-card'), id = card.dataset.rid, name = card.querySelector('b').textContent;
    if (b.dataset.ready === 'remove') { await removeJob(b, id, name); return; }
    if (b.dataset.ready === 'open') {   // fills the form and leaves it open; the app never presses Submit
      b.disabled = true; b.textContent = 'Filling...';
      try { const r = await api('POST', `/api/jobs/${encodeURIComponent(id)}/autoapply`, { dry_run: true, keep_open: true });
        toast(r.status === 'dry_run' ? `${name}: the filled form is open in the bot browser. Check it and press Submit there yourself, then click "I submitted it".` : `${name}: ${r.reason || r.status}`, r.status !== 'dry_run'); }
      catch (err) { toast(err.message, true); } finally { b.disabled = false; b.textContent = 'Open to submit'; }
      return;
    }
    if (b.dataset.ready === 'done') {   // you pressed Submit on the site: record it (two clicks so a misclick doesn't count)
      if (!b.classList.contains('confirm')) {
        b.classList.add('confirm'); b.textContent = 'Click again to confirm';
        setTimeout(() => { if (b.isConnected && !b.disabled) { b.classList.remove('confirm'); b.textContent = 'I submitted it'; } }, 5000);
        return;
      }
      b.disabled = true;
      try { await api('POST', `/api/jobs/${encodeURIComponent(id)}/mark_submitted`);
        toast(`${name}: marked applied and done. It's on your Applied list with the resume it used.`); renderAutopilot(); loadJobs(); poll(); }
      catch (err) { toast(err.message, true); b.disabled = false; b.textContent = 'I submitted it'; b.classList.remove('confirm'); }
    }
  });
  // suggested answers for Needs-me questions: fetched one card at a time and cached on the server
  async function fillSuggestions(needs) {
    for (const n of needs) {
      if (!(n.questions || []).length || (n.questions || []).every(q => (n.suggestions || {})[q])) continue;
      let sug; try { sug = await api('POST', `/api/needs/${n.id}/suggest`); } catch (e) { sug = null; }
      const card = document.querySelector(`.need[data-nid="${n.id}"]`); if (!card) continue;
      (n.questions || []).forEach((q, i) => {
        const s = sug && sug[q], inp = card.querySelector(`#nq-${n.id}-${i}`), why = card.querySelector(`[data-why="${n.id}-${i}"]`);
        if (!inp || !why) return;
        if (!s) { why.textContent = ''; return; }
        if (s.suggestion && !inp.value) { inp.value = s.suggestion; inp.classList.add('suggested'); }
        if (!s.suggestion) inp.placeholder = 'Only you can answer this';
        why.textContent = (s.suggestion ? 'Suggested: ' : '') + (s.why || '');
      });
    }
  }
  const needHTML = n => `<div class="need" data-nid="${n.id}"><h4>${esc(n.title)}</h4>
      ${n.detail ? `<div class="hint">${/^https?:/.test(n.detail) ? `<a href="${esc(n.detail)}" target="_blank" rel="noopener">${esc(n.detail)}</a>` : esc(n.detail)}</div>` : ''}
      ${(n.questions || []).map((q, i) => { const s = (n.suggestions || {})[q] || null;
        return `<label for="nq-${n.id}-${i}">${esc(q)}</label><input type="text" id="nq-${n.id}-${i}" data-q="${esc(q)}" value="${esc(s?.suggestion || '')}" placeholder="${s ? 'Only you can answer this' : 'Your answer (saved for next time)'}"${s?.suggestion ? ' class="suggested"' : ''}>
        <div class="hint sugg-why" data-why="${n.id}-${i}">${s ? (s.suggestion ? 'Suggested: ' : '') + esc(s.why || '') : ((n.questions || []).length ? '<span class="sugg-wait">getting a suggestion...</span>' : '')}</div>`; }).join('')}
      <div class="row">${(n.questions || []).length ? '<button class="btn small" data-need="answer" title="Saves your answers; the autopilot retries this job">Save answers + retry</button>' : ''}${n.job_id && n.kind === 'apply' ? `<button class="btn small primary" data-need="open" title="Saves what you typed, fills every field it can, and leaves the form open in the bot browser for you to review. It never presses Submit.">${(n.questions || []).length ? 'Save + fill form' : 'Fill form'}</button>` : ''}${n.job_id ? `<button class="btn small" data-need="submitted" title="You pressed Submit on the site: marks it applied and done">I submitted it</button><button class="btn small danger" data-need="remove">Remove job</button>` : '<button class="btn small" data-need="done">Dismiss</button>'}</div></div>`;
  $('#view-autopilot').addEventListener('click', async e => {
    if (e.target.id === 'ap-run') {
      e.target.disabled = true; e.target.textContent = 'Running...'; LairUI.agentBusy = true;
      try { await api('POST', '/api/autopilot/run_once'); toast('Cycle finished. See Activity.'); } catch (err) { toast(err.message, true); }
      finally { LairUI.agentBusy = false; poll(); renderAutopilot(); }
      return;
    }
    if (e.target.id === 'ap-report') { showReport(true); return; }
    const b = e.target.closest('[data-need]'); if (!b) return;
    const card = b.closest('.need'), answers = {};
    const need = needs_cache.find(x => String(x.id) === card.dataset.nid) || {};
    if (b.dataset.need === 'remove') { await removeJob(b, need.job_id, need.title ? need.title.split(' - ')[0] : 'Job'); return; }
    if (b.dataset.need === 'answer' || b.dataset.need === 'open') card.querySelectorAll('input[data-q]').forEach(i => { if (i.value.trim()) answers[i.dataset.q] = i.value.trim(); });
    if (b.dataset.need === 'open') {   // save answers, fill what the bot can, leave the form open for you; never submits
      b.disabled = true; const label = b.textContent; b.textContent = 'Filling...'; LairUI.agentBusy = true;
      try {
        if (Object.keys(answers).length) await api('POST', `/api/needs/${card.dataset.nid}/save`, { answers });
        const r = await api('POST', `/api/jobs/${encodeURIComponent(need.job_id)}/autoapply`, { partial: true });
        const left = (r.questions || []).length;
        toast(r.status === 'open_partial'
          ? `Filled and left open in the bot browser${left ? `. ${left} question${left > 1 ? 's' : ''} need${left > 1 ? '' : 's'} you` : ''}. Review it, press Submit there yourself, then click "I submitted it". Nothing was submitted.`
          : `${r.reason || r.status}`, r.status !== 'open_partial');
      } catch (err) { toast(err.message, true); }
      finally { b.disabled = false; b.textContent = label; LairUI.agentBusy = false; }
      return;
    }
    if (b.dataset.need === 'submitted') {   // two clicks so a misclick doesn't count
      if (!b.classList.contains('confirm')) {
        b.classList.add('confirm'); b.textContent = 'Click again to confirm';
        setTimeout(() => { if (b.isConnected && !b.disabled) { b.classList.remove('confirm'); b.textContent = 'I submitted it'; } }, 5000);
        return;
      }
      b.disabled = true;
      try { await api('POST', `/api/jobs/${encodeURIComponent(need.job_id)}/mark_submitted`);
        toast('Marked applied and done. It\'s on your Applied list.'); renderAutopilot(); loadJobs(); poll(); }
      catch (err) { toast(err.message, true); b.disabled = false; b.textContent = 'I submitted it'; b.classList.remove('confirm'); }
      return;
    }
    try { await api('POST', `/api/needs/${card.dataset.nid}`, { answers }); toast(Object.keys(answers).length ? 'Answers saved. The autopilot will retry this job.' : 'Done.'); renderAutopilot(); poll(); }
    catch (err) { toast(err.message, true); }
  });

  // ---------------- settings ----------------
  async function renderSettings() {
    const v = $('#view-settings');
    let gm = {}, cfg = {}, g = {};
    try { [gm, cfg, g] = await Promise.all([api('GET', '/api/gmail'), api('GET', '/api/settings'), api('GET', '/api/settings/guarded')]); } catch (e) { toast(e.message, true); }
    await renderSettingsInner(v, gm, cfg, g);
  }
  async function renderSettingsInner(v, gm, cfg, g) {
    const b = g.budget || {}, cp = g.caps || {}, ap = status.autopilot || {};
    const s = status, ok = b => `<span class="pill ${b ? 'ok' : 'warn'}">${b ? 'ready' : 'missing'}</span>`;
    const p = cfg.profile || {};
    v.innerHTML = `<div class="grid2"><div class="panel"><b style="font-size:15px">Setup</b><div class="kv" style="margin-top:12px;align-items:center">
        <span>Claude</span><span>${ok(s.has_api_key)} <span class="hint">${s.claude_auth === 'ant' ? 'signed in with ant auth login' : s.claude_auth === 'api_key' ? 'ANTHROPIC_API_KEY in .env' : 'run ant auth login (or set ANTHROPIC_API_KEY in .env)'}</span></span>
        <span>SWE resume</span><span>${ok(s.has_resumes?.swe)} <span class="hint">resumes/base/swe_resume.pdf</span></span>
        <span>Codex reviewer</span><span>${ok(s.codex?.installed)} <span class="hint">${s.codex?.installed ? (s.codex.enabled ? 'reviews every resume, email and note' : 'turned off in settings.yaml (codex.enabled)') : 'npm i -g @openai/codex, then codex login'}</span></span>
        <span>Guidance</span><span>${ok(s.codex?.guidance)} <span class="hint">resumes/guidance.md: how you want things written</span></span>
        <span>Extra experience</span><span>${ok(s.codex?.experience)} <span class="hint">optional: resumes/base/experience.md</span></span>
        <span>SerpAPI</span><span>${ok(s.has_serpapi)} <span class="hint">optional: Google Jobs + people search</span></span>
        <span>Hunter.io</span><span>${ok(s.has_hunter)} <span class="hint">optional: finds verified work emails</span></span>
        <span>Gmail</span><span>${ok(gm.connected)} ${gm.connected ? '' : gm.client_file ? '<button class="btn small" id="gm-connect">Connect Gmail</button>' : '<span class="hint">save an OAuth client JSON to data/gmail_client.json first</span>'}</span>
        <span>Job sites</span><span><button class="btn small" id="bt-login">Open login window</button> <span class="hint">log into LinkedIn / Handshake once</span></span>
      </div></div>
      <div class="panel"><b style="font-size:15px">Profile</b><div class="kv" style="margin-top:12px">
        ${Object.entries(p).map(([k, val]) => `<span>${esc(k.replace(/_/g, ' '))}</span><span style="color:var(--text)">${esc(val) || '<span class="hint">empty</span>'}</span>`).join('')}
      </div><div class="hint" style="margin-top:10px">Edit <code>settings.yaml</code> to change these.</div></div></div>
      <div class="grid2" style="margin-top:16px">
        <div class="panel"><b style="font-size:15px">Safety settings</b> <span class="hint">only you can change these here; Claude Code is blocked from editing them</span>
          <div class="kv" style="margin-top:12px;align-items:center">
            <span>Dry run</span><span><label class="toggle"><input type="checkbox" id="g-dry" ${g.dry_run ? 'checked' : ''}><span></span>${g.dry_run ? 'on: nothing is submitted or sent' : 'OFF: the autopilot submits and sends for real'}</label></span>
            <span>Monthly budget ($)</span><span><input type="text" id="g-mon" value="${esc(b.monthly_usd)}" style="width:90px"></span>
            <span>Daily budget ($)</span><span><input type="text" id="g-day" value="${esc(b.daily_usd)}" style="width:90px"></span>
            <span>Applications / day</span><span><input type="text" id="g-apps" value="${esc(cp.applications)}" style="width:90px"></span>
            <span>Emails / day</span><span><input type="text" id="g-emails" value="${esc(cp.emails)}" style="width:90px"></span>
            <span>LinkedIn automation</span><span class="hint">${esc(g.linkedin_note || 'off')}</span>
          </div>
          <div class="row" style="margin-top:12px"><button class="btn small primary" id="g-save">Save safety settings</button></div>
        </div>
        <div class="panel"><b style="font-size:15px">Uptime</b>
          <div style="margin-top:12px"><label class="toggle"><input type="checkbox" id="g-awake" ${ap.keep_awake ? 'checked' : ''}><span></span>Keep the PC awake while the autopilot is on</label></div>
          <div class="hint" style="margin-top:10px">Start the autopilot when you log in (Windows), run once in a terminal:<br>
            <code>schtasks /create /tn "Lair Autopilot" /sc onlogon /rl limited /tr "\\"${esc(cfg._root || 'C:\\path\\to\\jobbot')}\\run_autopilot.bat\\""</code><br>
            Remove it with <code>schtasks /delete /tn "Lair Autopilot" /f</code>. macOS: see README (launchd).</div>
        </div>
      </div>
      <div class="row" style="margin-top:16px"><button class="btn" id="bt-logout">Log out</button></div>`;
  }
  $('#view-settings').addEventListener('click', async e => {
    if (e.target.id === 'gm-connect') { toast('A Google consent page opened in your browser.'); try { await api('POST', '/api/gmail/connect'); toast('Gmail connected.'); renderSettings(); } catch (err) { toast(err.message, true); } }
    if (e.target.id === 'bt-login') { try { await api('POST', '/api/browser/login'); toast('Bot browser opened. Log in there once.'); } catch (err) { toast(err.message, true); } }
    if (e.target.id === 'bt-logout') { await api('POST', '/api/logout').catch(() => {}); location.href = '/login'; }
    if (e.target.id === 'g-save') {
      const dry = $('#g-dry').checked;
      if (!dry && !confirm('Turn dry run OFF? The autopilot will submit applications and send emails for real.')) return;
      try {
        await api('POST', '/api/settings/guarded', { dry_run: dry,
          budget: { monthly_usd: $('#g-mon').value, daily_usd: $('#g-day').value },
          caps: { applications: $('#g-apps').value, emails: $('#g-emails').value } });
        toast('Safety settings saved.'); poll(); renderSettings();
      } catch (err) { toast(err.message, true); }
    }
  });
  $('#view-settings').addEventListener('change', async e => {
    if (e.target.id === 'g-awake') { try { await api('POST', '/api/keep_awake', { on: e.target.checked }); toast(e.target.checked ? 'Keeping the PC awake while the autopilot is on.' : 'Normal sleep restored.'); poll(); } catch (err) { toast(err.message, true); } }
  });

  // ---------------- costs ----------------
  async function renderCosts() {
    const v = $('#view-costs');
    let c; try { c = await api('GET', '/api/costs'); } catch (e) { v.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    const usd = x => '$' + (x || 0).toFixed(x && x < 0.1 ? 4 : 2);
    const meter = (pct) => `<div class="meter"><i class="${pct >= 1 ? 'over' : pct >= 0.8 ? 'warn' : ''}" style="width:${Math.min(100, pct * 100)}%"></i></div>`;
    const tbl = rows => rows.length ? `<table class="mini"><tr><th>Name</th><th class="num">Calls</th><th class="num">In</th><th class="num">Out</th><th class="num">Cache read</th><th class="num">Cost</th></tr>${rows.map(r => `<tr><td>${esc(r.k)}</td><td class="num">${r.calls}</td><td class="num">${(r.inp || 0).toLocaleString()}</td><td class="num">${(r.outp || 0).toLocaleString()}</td><td class="num">${(r.cache_read || 0).toLocaleString()}</td><td class="num">${usd(r.cost)}</td></tr>`).join('')}</table>` : '<div class="hint">No Claude calls this month yet.</div>';
    v.innerHTML = `<div class="cost-grid">
        <div class="card"><span>Today</span><b>${usd(c.today)}</b><span>of ${usd(c.daily_usd)}</span>${meter(c.daily_pct)}</div>
        <div class="card"><span>This month</span><b>${usd(c.month)}</b><span>of ${usd(c.monthly_usd)}</span>${meter(c.monthly_pct)}</div>
        <div class="card"><span>Projected this month</span><b>${usd(c.projected)}</b><span>at the current pace</span></div>
        <div class="card"><span>Cost per application</span><b>${c.cost_per_application != null ? usd(c.cost_per_application) : '–'}</b><span>${c.applications_this_month} applied this month</span></div>
      </div>
      <div class="grid2">
        <div class="panel"><b style="font-size:15px">By feature</b><div style="margin-top:10px">${tbl(c.by_feature)}</div></div>
        <div class="panel"><b style="font-size:15px">By model</b><div style="margin-top:10px">${tbl(c.by_model)}</div>
          <div class="hint" style="margin-top:10px">Cheap: <code>${esc(c.models.cheap)}</code> (fit scoring, nightly batch at half price) · Main: <code>${esc(c.models.main)}</code> (tailoring, drafts, form answers)</div></div>
      </div>
      <div class="grid2" style="margin-top:16px">
        <div class="panel"><b style="font-size:15px">Scoring batch</b><div class="kv" style="margin-top:10px">
          <span>Running</span><span>${c.batch.running ? esc(c.batch.running) : 'no'}</span>
          <span>Last finished</span><span>${c.batch.last ? new Date(c.batch.last * 1000).toLocaleString() : 'never'}</span></div>
          <div class="row" style="margin-top:10px"><button class="btn small" id="c-batch">Score unscored jobs now (batch)</button><button class="btn small" id="c-poll">Check batch</button></div></div>
        <div class="panel"><b style="font-size:15px">Search + fallbacks</b><div class="kv" style="margin-top:10px">
          <span>SerpAPI this month</span><span>${c.serpapi.has_key ? `${c.serpapi.used} / ${c.serpapi.stop_at} (stops there)` : 'no key: skipped'}</span>
          <span>Vision fallbacks</span><span>${c.vision_fallbacks} this month</span></div></div>
      </div>`;
  }
  $('#view-costs').addEventListener('click', async e => {
    if (e.target.id === 'c-batch') { try { const r = await apiBudget('POST', '/api/score_batch'); toast(r.count ? `Batch submitted: ${r.count} jobs. Results usually land within an hour.` : (r.note || 'Nothing to score.')); renderCosts(); } catch (err) { toast(err.message, true); } }
    if (e.target.id === 'c-poll') { try { const r = await api('POST', '/api/score_batch/poll'); toast(r.status === 'ended' ? `Batch done: ${r.scored} scored.` : `Batch: ${r.status || 'none'}`); loadJobs(); renderCosts(); } catch (err) { toast(err.message, true); } }
  });
  $('#spend-pill').addEventListener('click', () => setView('costs'));

  // ---------------- top actions ----------------
  $('#btn-refresh').addEventListener('click', async e => {
    const b = e.currentTarget; b.disabled = true; b.textContent = 'Refreshing...'; LairUI.agentBusy = true; pushFeed('ingest: all sources');
    try { const r = await api('POST', '/api/ingest'); toast(`+${r.new} new jobs` + (Object.keys(r.errors || {}).length ? ` (errors: ${Object.keys(r.errors).join(', ')})` : '')); await loadJobs(); }
    catch (err) { toast(err.message, true); } finally { b.disabled = false; b.textContent = 'Refresh jobs'; LairUI.agentBusy = false; }
  });
  $('#btn-pause').addEventListener('click', async () => {
    const paused = !!status.autopilot?.paused;
    try { await api('POST', '/api/autopilot', { paused: !paused }); toast(paused ? 'Autopilot resumed.' : 'Autopilot paused. Nothing will run until you resume.'); poll(); } catch (e) { toast(e.message, true); }
  });
  $('#away-toggle').addEventListener('change', async e => {
    try { await api('POST', '/api/autopilot', { away: e.target.checked }); poll(); } catch (err) { toast(err.message, true); }
  });

  // ---------------- presence + polling ----------------
  let lastInput = Date.now() / 1000;
  ['mousemove', 'mousedown', 'keydown', 'wheel', 'touchstart'].forEach(ev => addEventListener(ev, () => { lastInput = Date.now() / 1000; }, { passive: true }));
  async function heartbeat() { try { await api('POST', '/api/presence', { last_input: lastInput }); } catch (_) {} }

  function pushFeed(s) { LairUI.feed = [s, ...LairUI.feed].slice(0, 12); }
  let wasAway = false;
  async function poll() {
    try { status = await api('GET', '/api/status'); } catch (_) { return; }
    setPreferred(status.preferred);
    const a = status.autopilot || {};
    $('#banner-key').hidden = !!status.has_api_key; $('#banner-dry').hidden = !a.dry_run;
    const sp = status.spend || {};
    const pill = $('#spend-pill'); pill.textContent = `$${(sp.month || 0).toFixed(2)} / $${sp.monthly_usd ?? 20}`;
    pill.className = 'spend-pill' + (sp.over ? ' over' : sp.warn ? ' warn' : '');
    const bb = $('#banner-budget'); bb.hidden = !sp.warn;
    if (sp.warn) bb.innerHTML = sp.over
      ? `<b>Over budget.</b> Today $${(sp.today || 0).toFixed(2)} of $${sp.daily_usd}, month $${(sp.month || 0).toFixed(2)} of $${sp.monthly_usd}. The autopilot paused itself; buttons that call Claude will ask first.`
      : `<b>80% of budget used.</b> Today $${(sp.today || 0).toFixed(2)} of $${sp.daily_usd}, month $${(sp.month || 0).toFixed(2)} of $${sp.monthly_usd}.`;
    $('#btn-pause').classList.toggle('paused', !!a.paused); $('#pause-label').textContent = a.paused ? 'Resume autopilot' : 'Pause autopilot';
    $('#away-toggle').checked = !!a.away_toggle;
    const nb = $('#needs-badge'); nb.hidden = !a.needs_me; nb.textContent = a.needs_me || 0;
    LairUI.needs = a.needs_me || 0; LairUI.status = status;
    LairUI.away = !!a.away && !a.paused;
    LairUI.agentBusy = LairUI.agentBusy || !!status.busy;
    const hs = $('#hud-state'); hs.textContent = a.paused ? 'autopilot paused' : a.away ? 'autopilot active' : 'online'; hs.className = 'hud-state' + (a.paused ? ' paused' : a.away ? ' away' : '');
    document.body.classList.toggle('is-away', LairUI.away);
    if (LairUI.away && !wasAway && !a.away_toggle) window.Cave?.sitForAutopilot();   // idle only: the Away toggle leaves you free to walk around
    if (!a.away && wasAway) { wasAway = false; maybeReport(true); }
    wasAway = !!a.away;
    try {
      const log = await api('GET', '/api/autopilot/log?limit=12');
      const lines = log.map(l => `${l.dry_run ? '[dry] ' : ''}${l.what}`);
      if (lines.length) LairUI.feed = lines;
    } catch (_) {}
    if (document.body.classList.contains('ui-open') && view === 'autopilot' && !document.activeElement?.matches?.('input, textarea')) renderAutopilot();
  }

  // ---------------- while you were away ----------------
  async function maybeReport(fromReturn) {
    const la = status.autopilot?.last_away || '';
    if (!la || la === reportShownFor || la === localStorage.getItem('lair-report-seen')) return;
    const [s, e] = la.split('-').map(Number);
    if (!e || e - s < 120) return;                  // ignore blips under 2 minutes
    if (fromReturn && !document.body.classList.contains('ui-open')) { window.Cave?.focusComputer(); }
    reportShownFor = la; localStorage.setItem('lair-report-seen', la);
    showReport(false, s);
  }
  async function showReport(manual, since) {
    let r; try { r = await api('GET', '/api/report' + (since ? `?since=${since}` : '')); } catch (e) { toast(e.message, true); return; }
    if (!manual && !r.applied.length && !r.emails.length && !r.replies.length && !r.errors.length && !r.needs_me.length && !r.scored) return;
    $('#report-range').textContent = `${when(r.since)} to ${when(r.until)}`;
    const sec = (t, items, fn) => `<div class="rep-sec"><h3>${t} (${items.length})</h3>${items.slice(0, 30).map(fn).join('') || '<div class="hint">None</div>'}</div>`;
    $('#report-body').innerHTML = `<div class="rep-grid">
        <div class="card"><span>Applied</span><b>${r.applied.filter(a => !a.dry_run).length}</b></div>
        <div class="card"><span>Dry runs</span><b>${r.applied.filter(a => a.dry_run).length}</b></div>
        <div class="card"><span>Emails</span><b>${r.emails.length}</b></div>
        <div class="card"><span>Replies</span><b>${r.replies.length}</b></div></div>
      ${sec('Applications', r.applied, a => `<div class="rep-item"><span><a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.company)} - ${esc(a.title)}</a> ${a.dry_run ? '<span class="pill warn">dry run</span>' : '<span class="pill ok">submitted</span>'}</span>${a.screenshot ? `<a href="/shots/${encodeURIComponent(a.screenshot)}" target="_blank">screenshot</a>` : ''}</div>`)}
      ${sec('Emails', r.emails, l => `<div class="rep-item"><span>${esc(l.what)}</span><span class="hint">${when(l.at)}</span></div>`)}
      ${sec('Replies', r.replies, l => `<div class="rep-item"><span>${esc(l.what)}</span></div>`)}
      ${sec('Needs you', r.needs_me, n => `<div class="rep-item"><span>${esc(n.title)}</span></div>`)}
      ${sec('Errors', r.errors, l => `<div class="rep-item"><span>${esc(l.what)}</span><span class="hint">${when(l.at)}</span></div>`)}
      <div class="hint" style="margin-top:12px">Scored ${r.scored} jobs.</div>`;
    $('#report').hidden = false;
  }
  $('#report-close').addEventListener('click', () => { $('#report').hidden = true; });

  heartbeat(); poll(); loadJobs();
  setInterval(heartbeat, 20000); setInterval(poll, 5000);
  addEventListener('beforeunload', () => { navigator.sendBeacon?.('/api/presence', new Blob([JSON.stringify({ last_input: lastInput })], { type: 'application/json' })); });
})();
