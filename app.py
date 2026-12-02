"""FastAPI server for The Lair v2 (3D cave + autopilot). Run: python -m jobbot serve"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from jobbot import auth, autopilot, db
from jobbot.config import DATA, STATIC, STATUSES, TAILORED, BASE_RESUMES, env

log = logging.getLogger("jobbot")
db.init()


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(autopilot.run_forever())
    yield
    task.cancel()


app = FastAPI(title="Job Bot", lifespan=lifespan)
from fastapi.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=2000)   # /api/jobs is ~5 MB of JSON with 10k jobs
_ingest_lock = asyncio.Lock()
_activity: dict = {"busy": False, "what": "idle", "since": 0}

# ---------------- auth gate ----------------
PUBLIC = {"/login", "/api/login", "/api/setup", "/api/auth_state", "/favicon.ico", "/icon.png", "/login.css", "/login.js"}


@app.middleware("http")
async def gate(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC or auth.valid_session(request.cookies.get(auth.COOKIE)):
        resp = await call_next(request)
        if path == "/" or path.endswith((".html", ".js", ".css")):
            resp.headers["Cache-Control"] = "no-cache"   # always revalidate, so code edits show up on the next load
        return resp
    if path.startswith("/api/") or path.startswith("/files/") or path.startswith("/shots/"):
        return JSONResponse({"detail": "not logged in"}, status_code=401)
    if path.endswith((".js", ".css", ".png", ".jpg", ".mp3", ".ogg")):
        return JSONResponse({"detail": "not logged in"}, status_code=401)
    return RedirectResponse("/login")


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.post("/api/setup")
def setup(request: Request, body: dict = Body(...)):
    if auth.has_password():
        raise HTTPException(409, "password already set")
    if request.client and request.client.host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "setup only from this computer")
    try:
        auth.set_password(str(body.get("password", "")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    r = JSONResponse({"ok": True})
    r.set_cookie(auth.COOKIE, auth.make_session(), httponly=True, samesite="lax", max_age=auth.SESSION_DAYS * 86400)
    return r


@app.post("/api/login")
async def login(body: dict = Body(...)):
    if not auth.has_password():
        return JSONResponse({"detail": "setup", "setup": True}, status_code=409)
    if not auth.check_password(str(body.get("password", ""))):
        await asyncio.sleep(1.0)  # slow down guessing
        raise HTTPException(401, "wrong password")
    r = JSONResponse({"ok": True})
    r.set_cookie(auth.COOKIE, auth.make_session(), httponly=True, samesite="lax", max_age=auth.SESSION_DAYS * 86400)
    return r


@app.get("/api/auth_state")
def auth_state():
    return {"has_password": auth.has_password()}


@app.post("/api/logout")
def logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie(auth.COOKIE)
    return r


# ---------------- helpers ----------------
class _Busy:
    def __init__(self, what: str):
        self.what = what

    def __enter__(self):
        _activity.update(busy=True, what=self.what, since=int(time.time()))

    def __exit__(self, *exc):
        _activity.update(busy=False, what=("failed: " if exc[0] else "done: ") + self.what, since=int(time.time()))


def _job_or_404(job_id: str, full: bool = True) -> dict:
    j = db.get_job(job_id, full=full)
    if not j:
        raise HTTPException(404, "job not found")
    return j


async def _guard(what: str, coro, force: bool = False):
    from jobbot.llm import FORCE, BudgetExceeded
    token = FORCE.set(bool(force))
    with _Busy(what):
        try:
            return await coro
        except HTTPException:
            raise
        except BudgetExceeded as e:
            raise HTTPException(402, str(e))       # UI asks "over budget, run anyway?" and retries with ?force=1
        except KeyError:
            raise HTTPException(404, "job not found")
        except (FileNotFoundError, RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        except Exception as e:
            log.exception(what)
            raise HTTPException(500, f"{type(e).__name__}: {e}")
        finally:
            FORCE.reset(token)


# ---------------- jobs ----------------
@app.get("/api/jobs")
def jobs():
    # JSONResponse skips FastAPI's per-field jsonable_encoder pass (seconds with 10k jobs)
    return JSONResponse(db.list_jobs())


@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    return _job_or_404(job_id)


@app.patch("/api/jobs/{job_id}")
def patch_job(job_id: str, body: dict = Body(...)):
    cur = _job_or_404(job_id, full=False)
    fields = {}
    if "status" in body:
        st = body["status"]
        if st not in STATUSES:
            raise HTTPException(400, f"bad status {st!r}")
        if st != cur["status"]:
            fields["status"] = st
            db.add_event(job_id, f"status: {cur['status']} -> {st}")
            if st == "applied" and not cur.get("applied_at"):
                fields["applied_at"] = int(time.time())
    if "notes" in body and body["notes"] != cur.get("notes"):
        fields["notes"] = str(body["notes"])[:20000]
    db.update_job(job_id, **fields)
    return _job_or_404(job_id)


@app.post("/api/jobs/{job_id}/fetch_jd")
async def fetch_jd(job_id: str):
    from jobbot import tailor
    return await _guard("fetching job description", tailor.fetch_jd(job_id))


@app.post("/api/jobs/{job_id}/tailor")
async def tailor_job(job_id: str, force: bool = False):
    from jobbot import tailor
    return await _guard("tailoring resume", tailor.tailor(job_id, force), force)


@app.post("/api/jobs/{job_id}/review")
async def review_job(job_id: str):
    """Codex second opinion on the current tailored resume and LinkedIn note drafts."""
    import asyncio
    from jobbot import codex_review
    if not codex_review.codex_path():
        raise HTTPException(400, "Codex CLI not found. Install it (npm i -g @openai/codex) and run: codex login")
    return await _guard("Codex is reviewing", asyncio.to_thread(codex_review.review_job, job_id))


@app.post("/api/jobs/{job_id}/score")
async def score(job_id: str, force: bool = False):
    from jobbot import scoring
    return await _guard("scoring fit", scoring.score_job(job_id, force), force)


@app.post("/api/jobs/{job_id}/people")
async def people(job_id: str, force: bool = False):
    from jobbot import people as ppl
    return await _guard("finding people", ppl.find_people(job_id), force)


@app.post("/api/jobs/{job_id}/prefill")
async def prefill(job_id: str):
    from jobbot import apply
    return await _guard("prefilling application", apply.prefill(job_id))


@app.post("/api/jobs/{job_id}/autoapply")
async def autoapply(job_id: str, body: dict = Body(default={})):
    """Run the autopilot submitter on one job. Honors DRY_RUN unless body.dry_run is given (true only)."""
    from jobbot import submit
    dry = True if body.get("dry_run") else None
    keep = bool(body.get("keep_open"))   # fill it, leave the window open, never press Submit
    partial = bool(body.get("partial"))  # Needs me: fill what the bot can, leave the rest for you, never submit
    # No "submit now" from the UI: on the Ready list you always press Submit yourself in the opened form.
    return await _guard("auto-applying", submit.auto_apply(job_id, True if (keep or partial) else dry, keep_open=keep or partial,
                                                           partial=partial))


@app.post("/api/jobs/{job_id}/mark_submitted")
def mark_submitted(job_id: str):
    """You pressed Submit yourself in the filled form: move it to Applied (off the Ready list)."""
    cur = _job_or_404(job_id, full=False)
    fields = {"auto_state": "submitted", "status": "applied"}
    if not cur.get("applied_at"):
        fields["applied_at"] = int(time.time())
    db.update_job(job_id, **fields)
    db.execute("UPDATE needs_me SET resolved=1 WHERE job_id=? AND resolved=0", (job_id,))
    from jobbot.submit import submission_key   # the autopilot never applies to this company + role again
    db.execute("INSERT OR REPLACE INTO submissions (key, job_id, at, screenshot, dry_run) VALUES (?,?,?,NULL,0)",
               (submission_key(cur), job_id, int(time.time())))
    db.add_event(job_id, "you submitted it yourself: marked applied and done")
    return _job_or_404(job_id)


@app.delete("/api/jobs/{job_id}")
def remove_job(job_id: str):
    """Remove job: deletes it everywhere (board, Ready, Needs me) and keeps it from coming back on the next ingest."""
    _job_or_404(job_id, full=False)
    db.remove_job(job_id)
    return {"ok": True}


@app.patch("/api/people/{pid}")
def patch_person(pid: int, body: dict = Body(...)):
    fields = {k: body[k] for k in ("contacted", "draft", "email") if k in body}
    if "contacted" in fields:
        fields["contacted"] = 1 if fields["contacted"] else 0
    p = db.update_person(pid, **fields)
    if not p:
        raise HTTPException(404, "person not found")
    if fields.get("contacted"):
        db.add_event(p["job_id"], f"contacted {p['name']} ({p['role_type']})")
    return p


@app.post("/api/ingest")
async def ingest():
    from jobbot.ingest import run_all
    if _ingest_lock.locked():
        raise HTTPException(409, "ingest already running")
    async with _ingest_lock:
        with _Busy("ingesting jobs"):
            return await run_all()


# ---------------- status / autopilot ----------------
@app.get("/api/status")
def status():
    return {**_activity, "last_ingest": int(db.kv_get("last_ingest") or 0),
            "has_api_key": _has_claude(), "claude_auth": _claude_source(), "has_serpapi": bool(env("SERPAPI_KEY")),
            "has_hunter": bool(env("HUNTER_API_KEY")),
            "has_resumes": {"swe": (BASE_RESUMES / "swe_resume.pdf").exists(), "it": (BASE_RESUMES / "it_resume.pdf").exists()},
            "codex": _codex_state(),
            "autopilot": autopilot.status(), "spend": _spend(), "preferred": _preferred(),
            "upload_name": _upload_name(), "people_area": _people_area()}


def _has_claude():
    from jobbot.llm import has_claude
    return has_claude()


def _claude_source():
    from jobbot.llm import credential_source
    return credential_source()


def _codex_state():
    from jobbot import codex_review
    from jobbot.tailor import experience_notes, guidance
    c = codex_review.cfg()
    return {"installed": bool(codex_review.codex_path()), "enabled": codex_review.enabled(),
            "gate": bool(c.get("gate", True)), "on_error": c.get("on_error", "hold"),
            "guidance": bool(guidance()), "experience": bool(experience_notes()),
            "active": dict(codex_review.active), "last": codex_review.last_review()}


def _upload_name():
    from jobbot.resume import upload_name
    return upload_name()


def _people_area():
    from jobbot.config import settings
    return str((settings().get("profile", {}) or {}).get("people_search_area") or "")


def _preferred():
    from jobbot.config import settings
    return (settings().get("filters", {}) or {}).get("preferred_locations") or {}


def _spend():
    from jobbot import llm
    return llm.spend()


@app.post("/api/presence")
def presence(body: dict = Body(default={})):
    return autopilot.heartbeat(body.get("last_input"))


@app.post("/api/autopilot")
def autopilot_ctl(body: dict = Body(...)):
    if "paused" in body:
        autopilot.set_paused(bool(body["paused"]))
    if "away" in body:
        autopilot.set_away_toggle(bool(body["away"]))
    return autopilot.status()


@app.post("/api/autopilot/run_once")
async def autopilot_run_once():
    """Run one autopilot cycle now, as if you were away (still honors pause, caps, DRY_RUN)."""
    if autopilot.paused():
        raise HTTPException(409, "autopilot is paused")
    prev = autopilot.away_toggle()
    autopilot.set_away_toggle(True)
    try:
        await _guard("autopilot cycle", autopilot.cycle())
    finally:
        autopilot.set_away_toggle(prev)
    return autopilot.status()


@app.get("/api/autopilot/log")
def autopilot_log(limit: int = 200):
    return db.rows("SELECT * FROM autopilot_log ORDER BY at DESC, id DESC LIMIT ?", (min(limit, 1000),))


@app.get("/api/report")
def report(since: int | None = None):
    if since is None:
        last = db.kv_get("last_away") or ""
        since = int(last.split("-")[0]) if "-" in last else int(time.time()) - 86400
    return autopilot.report(since)


@app.get("/api/answer_sheet")
def answer_sheet_get():
    from jobbot import answer_sheet as A
    qs = [{k: v for k, v in q.items() if k != "rules"} for q in A.QUESTIONS]
    return {"questions": qs, "values": A.load(), "saved": A.SHEET.exists()}


@app.post("/api/answer_sheet")
def answer_sheet_save(body: dict = Body(...)):
    from jobbot import answer_sheet as A
    try:
        return A.save(body.get("values") or {})
    except Exception as e:
        raise HTTPException(400, f"could not save answers: {e}")


@app.get("/api/ready")
def ready():
    """Dry runs that filled every field: ready for you to review and submit (best fit first)."""
    return db.rows(
        "SELECT j.id, j.company, j.title, j.location, j.url, j.fit, j.fit_reason, j.kind, j.resume_used, j.tailored_pdf, "
        "(SELECT s.screenshot FROM submissions s WHERE s.job_id = j.id AND s.dry_run = 1 ORDER BY s.at DESC LIMIT 1) AS screenshot, "
        "(SELECT s.at FROM submissions s WHERE s.job_id = j.id AND s.dry_run = 1 ORDER BY s.at DESC LIMIT 1) AS filled_at "
        "FROM jobs j WHERE j.auto_state = 'dry_run' ORDER BY COALESCE(j.fit, 0) DESC, filled_at DESC")


@app.get("/api/needs")
def needs():
    import json
    out = db.rows("SELECT * FROM needs_me WHERE resolved=0 ORDER BY at DESC")
    for n in out:
        n["questions"] = json.loads(n.get("questions") or "[]")
        n["suggestions"] = json.loads(n.get("suggestions") or "{}")
    return out


@app.post("/api/needs/{nid}/suggest")
async def needs_suggest(nid: int, force: bool = False):
    """Suggested answers for a Needs-me item's questions (cheap model, cached on the item)."""
    import asyncio
    from jobbot import suggest
    return await _guard("suggesting answers", asyncio.to_thread(suggest.for_need, nid, force), force)


@app.post("/api/needs/{nid}/save")
def save_need_answers(nid: int, body: dict = Body(default={})):
    """Save the answers you typed (for next time) without closing the Needs-me item or re-queuing the job."""
    from jobbot.submit import save_answer
    if not db.rows("SELECT 1 FROM needs_me WHERE id=?", (nid,)):
        raise HTTPException(404, "not found")
    from jobbot import memory
    need = db.rows("SELECT job_id FROM needs_me WHERE id=?", (nid,))[0]
    job = db.get_job(need["job_id"], full=False) if need.get("job_id") else None
    n = 0
    for q, a in (body.get("answers") or {}).items():
        if str(a).strip():
            _keep_answer(q, str(a).strip(), job, save_answer, memory)
            n += 1
    return {"ok": True, "saved": n}


def _keep_answer(q: str, a: str, job, save_answer, memory) -> None:
    """Your Needs-me answer: remembered for future applications. Company-specific ones (naming this company,
    'why us') are kept as references for drafting, not auto-filled word for word elsewhere."""
    memory.remember(q.split(" (options:")[0], a, "you (Needs me)", job)   # generic ones also go into the answer bank


@app.post("/api/needs/{nid}")
def resolve_needs(nid: int, body: dict = Body(default={})):
    """Resolve a Needs-me item. body.answers = {question: answer} are saved to data/answers.yaml.
    If answers were given for an 'apply' item, the job is re-queued for the autopilot."""
    from jobbot.submit import save_answer
    rows = db.rows("SELECT * FROM needs_me WHERE id=?", (nid,))
    if not rows:
        raise HTTPException(404, "not found")
    n = rows[0]
    answers = body.get("answers") or {}
    from jobbot import memory
    job = db.get_job(n["job_id"], full=False) if n.get("job_id") else None
    for q, a in answers.items():
        if str(a).strip():
            _keep_answer(q, str(a).strip(), job, save_answer, memory)
    db.execute("UPDATE needs_me SET resolved=1 WHERE id=?", (nid,))
    if n["kind"] == "apply" and n["job_id"] and answers and body.get("retry", True):
        db.update_job(n["job_id"], auto_state=None)
    db.log("needs", f"resolved: {n['title']}" + (f" ({len(answers)} answers saved)" if answers else ""), n["job_id"])
    return {"ok": True}


@app.get("/api/people")
def all_people():
    return db.rows("SELECT p.*, j.title AS job_title FROM people p LEFT JOIN jobs j ON j.id=p.job_id ORDER BY p.id DESC LIMIT 500")


@app.get("/api/outreach")
def outreach():
    return {"log": db.rows("SELECT * FROM autopilot_log WHERE kind IN ('email','reply') ORDER BY at DESC LIMIT 200"),
            "contacts": db.rows("SELECT * FROM email_contacts ORDER BY sent_at DESC LIMIT 500")}


@app.get("/api/gmail")
def gmail_state():
    from jobbot import mailer
    return mailer.gmail_status()


@app.post("/api/gmail/connect")
async def gmail_connect():
    from jobbot import mailer
    return await _guard("connecting Gmail", asyncio.to_thread(mailer.connect_gmail))


@app.get("/api/costs")
def costs():
    """Spend today / this month / projected, by feature and model, cost per application, search + fallback counts."""
    import calendar
    from datetime import datetime
    from jobbot import llm, serp
    now = datetime.now()
    mon0 = int(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
    s = llm.spend()
    days = calendar.monthrange(now.year, now.month)[1]
    elapsed = max(1.0, (time.time() - mon0) / 86400)
    by = lambda col: db.rows(f"SELECT {col} k, COUNT(*) calls, SUM(input_tokens) inp, SUM(output_tokens) outp, "
                             f"SUM(cache_read_tokens) cache_read, SUM(cost_usd) cost FROM llm_usage WHERE at>=? "
                             f"GROUP BY {col} ORDER BY cost DESC", (mon0,))
    apps = db.rows("SELECT COUNT(*) n FROM jobs WHERE applied_at>=?", (mon0,))[0]["n"]
    return {
        **s, "projected": round(s["month"] / elapsed * days, 4), "days_in_month": days,
        "by_feature": by("feature"), "by_model": by("model"),
        "applications_this_month": apps, "cost_per_application": round(s["month"] / apps, 4) if apps else None,
        "serpapi": {"used": serp.used(), "stop_at": serp.limit(), "has_key": bool(env("SERPAPI_KEY"))},
        "vision_fallbacks": db.rows("SELECT COUNT(*) n FROM autopilot_log WHERE kind='vision_fallback' AND at>=?", (mon0,))[0]["n"],
        "recent": db.rows("SELECT * FROM llm_usage ORDER BY id DESC LIMIT 40"),
        "batch": {"running": db.kv_get("score_batch_id") or "", "last": int(db.kv_get("last_score_batch") or 0)},
        "models": {"cheap": llm.model_for("cheap"), "main": llm.model_for("main")},
    }


@app.post("/api/score_batch")
async def score_batch(force: bool = False):
    """Submit the scoring batch now instead of waiting for the night."""
    from jobbot import scoring
    return await _guard("submitting scoring batch", scoring.submit_batch(force=force), force)


@app.post("/api/score_batch/poll")
async def score_batch_poll():
    from jobbot import scoring
    return await _guard("checking scoring batch", scoring.poll_batch()) or {"status": "none"}


@app.post("/api/keep_awake")
def keep_awake(body: dict = Body(...)):
    db.kv_set("keep_awake", "1" if body.get("on") else "0")
    autopilot.apply_keep_awake()
    return autopilot.status()


# ---- guarded settings: only you, from the Settings page (the Claude bridge refuses to edit these) ----
GUARDED_BUDGET = ("monthly_usd", "daily_usd")
GUARDED_CAPS = ("applications", "emails", "linkedin")


@app.get("/api/settings/guarded")
def guarded_get():
    from jobbot.config import settings
    s = settings()
    return {"dry_run": autopilot.dry_run(), "budget": s.get("budget", {}),
            "caps": (s.get("autopilot", {}) or {}).get("caps", {}),
            "linkedin_enabled": False, "linkedin_note": "LinkedIn automation is not built into this app."}


@app.post("/api/settings/guarded")
def guarded_set(body: dict = Body(...)):
    """Line-level edits so settings.yaml keeps its comments."""
    import re as _re
    from jobbot.config import SETTINGS_PATH
    text = SETTINGS_PATH.read_text(encoding="utf-8")

    def set_num(section: str, key: str, val) -> None:
        nonlocal text
        v = float(val)
        if v < 0 or v > 10000:
            raise HTTPException(400, f"{key} out of range")
        num = int(v) if v.is_integer() else v
        pat = _re.compile(rf"(^\s*{section}:[^\n]*\n(?:^\s+.*\n)*?^\s+{key}:\s*)([0-9.]+)", _re.M)
        if not pat.search(text):
            raise HTTPException(400, f"{section}.{key} not found in settings.yaml")
        text = pat.sub(lambda m: m.group(1) + str(num), text, count=1)

    for k in GUARDED_BUDGET:
        if k in (body.get("budget") or {}):
            set_num("budget", k, body["budget"][k])
    for k in GUARDED_CAPS:
        if k in (body.get("caps") or {}):
            set_num("caps", k, body["caps"][k])
    SETTINGS_PATH.write_bytes(text.encode("utf-8"))   # keep LF line endings (write_text would add CRLF on Windows)
    if "dry_run" in body:
        auth._env_set("DRY_RUN", "true" if body["dry_run"] else "false")
        db.log("control", f"DRY_RUN set to {'true' if body['dry_run'] else 'false'} from the Settings page")
    if body.get("budget") or body.get("caps"):
        db.log("control", "budget/caps changed from the Settings page")
    return guarded_get()


@app.get("/api/settings")
def get_settings():
    from jobbot.config import ROOT, settings
    return {**settings(), "_root": str(ROOT)}


@app.post("/api/browser/login")
async def browser_login():
    from jobbot import browser

    async def go():
        await browser.headed_page("https://www.linkedin.com/login")
        await browser.headed_page("https://app.joinhandshake.com/login")
    await _guard("opening login window", browser.run(go))
    return {"ok": True}


# ---------------- files ----------------
@app.get("/files/{name}")
def files(name: str):
    if name == "__base__":   # the base resume, under the name recruiters see
        from jobbot.resume import upload_name
        from jobbot.tailor import base_resume_path
        b = base_resume_path("newgrad")
        if not b.exists():
            raise HTTPException(404, "file not found")
        return FileResponse(b, media_type="application/pdf", filename=upload_name(), content_disposition_type="inline")
    p = (TAILORED / name).resolve()
    if p.parent != TAILORED.resolve() or not p.exists():
        raise HTTPException(404, "file not found")
    if p.suffix == ".tex":
        return FileResponse(p, media_type="application/x-tex", filename=p.name)
    return FileResponse(p, media_type="application/pdf")


@app.get("/shots/{name}")
def shots(name: str):
    d = (DATA / "screenshots").resolve()
    p = (d / name).resolve()
    if p.parent != d or not p.exists():
        raise HTTPException(404, "file not found")
    return FileResponse(p, media_type="image/png")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/", StaticFiles(directory=STATIC), name="static")
