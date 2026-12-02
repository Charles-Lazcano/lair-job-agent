"""Autopilot: an asyncio background task that works while you're away.

Away = you toggled Away, OR no mouse/keyboard input for `idle_minutes`, OR the app window has been closed
(no heartbeat for 90s). Every cycle (60s) while away and not paused:
  1. ingest every `ingest_every_hours`
  2. score unscored jobs (Claude fit 0-100)
  3. tailor + auto-apply to jobs >= fit_threshold (Greenhouse/Lever/Ashby; everything else -> Needs me)
  4. outreach emails (verified addresses only, quiet hours, caps, one email per person, opt-outs honored)
  5. check Gmail for replies
DRY_RUN=true (default) logs what it would do without submitting or sending.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import db, llm
from .config import BASE_RESUMES, env, settings
from .notify import notify

log = logging.getLogger("jobbot.autopilot")
HEARTBEAT_GRACE = 90

state = {"running": False, "doing": "idle", "last_cycle": 0, "last_error": None}
presence = {"last_input": time.time(), "last_seen": time.time()}


# ---------------- switches ----------------

def cfg() -> dict:
    return settings().get("autopilot", {}) or {}


def dry_run() -> bool:
    return (env("DRY_RUN", "true") or "true").lower() != "false"


def paused() -> bool:
    return db.kv_get("autopilot_paused") == "1"


def set_paused(v: bool) -> None:
    db.kv_set("autopilot_paused", "1" if v else "0")
    db.log("control", "autopilot paused" if v else "autopilot resumed")


def away_toggle() -> bool:
    return db.kv_get("away_toggle") == "1"


def set_away_toggle(v: bool) -> None:
    db.kv_set("away_toggle", "1" if v else "0")
    _update_away()


def is_away() -> bool:
    now = time.time()
    idle = float(cfg().get("idle_minutes", 10)) * 60
    return away_toggle() or (now - presence["last_input"] > idle) or (now - presence["last_seen"] > HEARTBEAT_GRACE)


def _update_away() -> None:
    """Track away periods so the UI can show 'while you were away'."""
    away, since = is_away(), db.kv_get("away_since")
    if away and not since:
        db.kv_set("away_since", str(int(time.time())))
        db.log("presence", "you went away: autopilot active" + (" (dry run)" if dry_run() else ""))
    elif not away and since:
        db.kv_set("away_since", "")
        db.kv_set("last_away", f"{since}-{int(time.time())}")
        db.log("presence", "welcome back")


def heartbeat(last_input: float | None) -> dict:
    presence["last_seen"] = time.time()
    if last_input:
        presence["last_input"] = max(presence["last_input"], min(float(last_input), time.time()))
    _update_away()
    return status()


def status() -> dict:
    c = cfg()
    return {"paused": paused(), "away": is_away(), "away_toggle": away_toggle(), "dry_run": dry_run(),
            "doing": state["doing"], "last_cycle": state["last_cycle"], "last_error": state["last_error"],
            "idle_minutes": c.get("idle_minutes", 10), "fit_threshold": c.get("fit_threshold", 70),
            "today": today_counts(), "caps": c.get("caps", {}), "quiet_ok": in_quiet_window(),
            "needs_me": db.rows("SELECT count(*) n FROM needs_me WHERE resolved=0")[0]["n"],
            "away_since": int(db.kv_get("away_since") or 0), "last_away": db.kv_get("last_away") or "",
            "keep_awake": keep_awake_wanted(), "score_batch": db.kv_get("score_batch_id") or "",
            "last_score_batch": int(db.kv_get("last_score_batch") or 0)}


# ---------------- caps / windows ----------------

def _midnight() -> int:
    d = datetime.now()
    return int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def today_counts() -> dict:
    m = _midnight()
    q = lambda kind, extra="": db.rows(f"SELECT count(*) n FROM autopilot_log WHERE kind=? AND at>=? AND ok=1 {extra}", (kind, m))[0]["n"]
    # only real submissions and real sends count toward the daily caps; dry runs never use them up
    return {"applications": q("apply", "AND what LIKE 'submitted%'"),
            "emails": q("email", "AND what LIKE 'sent%'"), "linkedin": 0}


def under_cap(kind: str) -> bool:
    if dry_run():          # no daily cap while DRY_RUN is on: nothing is submitted or sent
        return True
    return today_counts()[kind] < int(cfg().get("caps", {}).get(kind, 0))


def in_quiet_window() -> bool:
    q = cfg().get("quiet_hours", {}) or {}
    now = datetime.now(ZoneInfo(q.get("timezone", "America/Chicago")))
    if q.get("weekdays_only", True) and now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return q.get("start", "08:00") <= hm < q.get("end", "18:00")


def blocked(company: str) -> bool:
    bl = {c.strip().lower() for c in cfg().get("blocklist", []) or []}
    return company.strip().lower() in bl


def _active() -> bool:
    return not paused() and is_away()


def _doing(s: str) -> None:
    state["doing"] = s


# ---------------- the cycle ----------------

async def _ingest_if_due() -> None:
    from .ingest import run_all
    last = int(db.kv_get("last_ingest") or 0)
    if time.time() - last < float(cfg().get("ingest_every_hours", 2)) * 3600:
        return
    _doing("ingesting jobs")
    rep = await run_all(include_browser=False)
    db.log("ingest", f"ingest: +{rep['new']} new jobs" + (f", errors: {', '.join(rep['errors'])}" if rep["errors"] else ""),
           ok=not rep["errors"])


async def _nightly_batch() -> None:
    """Fit scoring runs as one Haiku Message Batches job per night (50% off), whether or not you're away."""
    from .llm import BudgetExceeded
    from .scoring import poll_batch, submit_batch
    if db.kv_get("score_batch_id"):
        await poll_batch()
        return
    now = datetime.now()
    if now.hour < int(cfg().get("batch_hour", 2)) or db.kv_get("score_batch_day") == f"{now:%Y-%m-%d}":
        return
    db.kv_set("score_batch_day", f"{now:%Y-%m-%d}")
    _doing("submitting nightly scoring batch")
    try:
        await submit_batch()
    except BudgetExceeded as e:
        db.log("score", f"nightly batch skipped: {e}", ok=False)


# ---------------- keep awake ----------------
_awake = {"on": False, "proc": None}


def keep_awake_wanted() -> bool:
    v = db.kv_get("keep_awake")
    return (v == "1") if v is not None else bool(cfg().get("keep_awake", False))


def apply_keep_awake() -> None:
    """Windows: SetThreadExecutionState from the server's main loop thread. macOS: caffeinate."""
    import os
    import subprocess
    import sys
    want = keep_awake_wanted() and not paused()
    if sys.platform == "win32":
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED if want else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    elif sys.platform == "darwin":
        p = _awake["proc"]
        if want and (p is None or p.poll() is not None):
            _awake["proc"] = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        elif not want and p is not None:
            p.terminate(); _awake["proc"] = None
    _awake["on"] = want


async def _apply_some() -> None:
    from .submit import auto_apply, submission_key
    from .tailor import tailor
    thr = int(cfg().get("fit_threshold", 70))
    from .answer_sheet import load as sheet
    ft_only = sheet().get("internships") == "Full-time only"   # Answers page: skip internship postings
    # newest postings only (2026-12-01): a job needs a real posted date inside max_post_age_days, and the
    # newest go first; fit only breaks ties. Jobs with no posted date are never auto-applied.
    import time
    max_age = int(cfg().get("max_post_age_days", 14))
    cutoff = int(time.time()) - max_age * 86400
    cands = db.rows("SELECT * FROM jobs WHERE fit >= ? AND status IN ('new','saved','tailored') AND auto_state IS NULL "
                    "AND posted_at IS NOT NULL AND posted_at >= ? "
                    + ("AND kind <> 'intern' " if ft_only else "") +
                    "ORDER BY posted_at DESC, fit DESC LIMIT 40", (thr, cutoff))
    for j in cands:
        if not _active() or not under_cap("applications"):
            return
        if blocked(j["company"]) or db.rows("SELECT 1 FROM submissions WHERE key=? AND dry_run=0", (submission_key(j),)):
            db.update_job(j["id"], auto_state="skipped")
            continue
        # check the application site BEFORE spending anything: Workday, iCIMS and company career sites can't be
        # filled automatically, so no resume decision or tailoring for them. They're marked "manual" (board filter
        # "Apply yourself") instead of flooding Needs me.
        # the same posting from another job list is already in progress or done: skip this copy
        if db.rows("SELECT 1 FROM jobs WHERE posting_key = ? AND id <> ? AND auto_state IN ('dry_run','submitted','needs_me','review_hold')",
                   (db.posting_key(j["url"]), j["id"])):
            db.update_job(j["id"], auto_state="duplicate")
            continue
        from .apply import detect_ats
        ats = detect_ats(j["url"])
        if ats not in cfg().get("auto_submit_ats", ["greenhouse", "lever", "ashby"]):
            db.update_job(j["id"], auto_state="manual")
            db.add_event(j["id"], f"apply yourself: {ats} applications aren't automated")
            continue
        if not j.get("tailored_pdf"):
            from . import resume
            from .tailor import decide
            want = resume.mode() == "always"
            if resume.mode() == "when_needed":
                _doing(f"checking if {j['company']} needs a tailored resume")
                try:
                    want, why = await decide(j["id"])
                    db.log("tailor", f"{'tailoring' if want else 'base resume'} for {j['company']}: {why}", j["id"])
                except Exception as e:
                    db.log("tailor", f"resume check failed, using base resume: {e}", j["id"], ok=False)
            if want:
                _doing(f"tailoring for {j['company']}")
                try:
                    await tailor(j["id"])
                    db.log("tailor", f"tailored resume for {j['company']} - {j['title']}", j["id"])
                except Exception as e:
                    db.log("tailor", f"tailoring failed, using base resume: {e}", j["id"], ok=False)
        from .codex_review import resume_gate
        ok, why = resume_gate(j["id"], live=not dry_run())
        if not ok:
            db.update_job(j["id"], auto_state="review_hold")
            db.log("review", f"held {j['company']}: {why}", j["id"], ok=False)
            db.add_needs(j["id"], "review", f"Codex flagged the resume for {j['company']}", why, [])
            continue
        _doing(f"applying to {j['company']}" + (" (dry run)" if dry_run() else ""))
        try:
            res = await auto_apply(j["id"], dry_run())
            if res["status"] == "needs" and res.get("reason") in ("captcha", "captcha after submit", "login wall"):
                notify("Lair autopilot needs you", f"{res['reason']}: {j['company']} - {j['title']}")
        except Exception as e:
            db.update_job(j["id"], auto_state="error")
            db.log("apply", f"error: {type(e).__name__}: {e}", j["id"], j["url"], ok=False)
            db.add_needs(j["id"], "error", f"Autopilot error on {j['company']}", str(e)[:400], [])


async def _outreach_some() -> None:
    from . import mailer
    from .people import SearchBlocked, find_people
    from .tailor import base_resume_text
    if not in_quiet_window():
        return
    if not dry_run() and not mailer.TOKEN.exists():
        return
    roles = set(cfg().get("outreach_roles", ["recruiter", "engineer", "leader"]))
    per_job = int(cfg().get("emails_per_job", 3))
    thr = int(cfg().get("fit_threshold", 70))
    jobs = db.rows("SELECT * FROM jobs WHERE auto_state IN ('submitted','dry_run') AND fit >= ? ORDER BY applied_at DESC, fit DESC LIMIT 20", (thr,))
    for j in jobs:
        if not _active() or not in_quiet_window() or not under_cap("emails") or blocked(j["company"]):
            return
        people = db.rows("SELECT * FROM people WHERE job_id=?", (j["id"],))
        if not people and not db.kv_get(f"people_tried:{j['id']}"):
            db.kv_set(f"people_tried:{j['id']}", "1")
            _doing(f"finding people at {j['company']}")
            try:
                await find_people(j["id"])
            except SearchBlocked as e:
                db.log("people", f"people search blocked: {e}", j["id"], ok=False)
                return
            except Exception as e:
                db.log("people", f"people search failed: {e}", j["id"], ok=False)
                continue
            people = db.rows("SELECT * FROM people WHERE job_id=?", (j["id"],))
        sent_here = 0
        for p in people:
            if sent_here >= per_job or not under_cap("emails") or not in_quiet_window():
                break
            if p["role_type"] not in roles or p.get("contacted"):
                continue
            email, src = await asyncio.to_thread(mailer.find_email, p)
            if not email:
                continue
            if mailer.already_contacted(email):
                continue
            _doing(f"writing to {p['name']}")
            try:
                bg = base_resume_text(j["kind"])
                e = await asyncio.to_thread(mailer.draft_email, j, p, bg)
            except Exception as ex:
                db.log("email", f"draft failed for {p['name']}: {ex}", j["id"], email, ok=False)
                continue
            ok, e, why = await _codex_check_email(j, p, e, bg)
            if not ok:
                db.log("review", f"not emailing {p['name']}: {why}", j["id"], email, ok=False)
                continue
            if dry_run():
                db.log("email", f"DRY RUN: would email {p['name']} <{email}> ({src}): {e.subject}", j["id"], email, dry_run=True)
            else:
                try:
                    r = await asyncio.to_thread(mailer.send, email, e.subject, e.body)
                except Exception as ex:
                    db.log("email", f"send failed to {email}: {ex}", j["id"], email, ok=False)
                    notify("Lair autopilot: email error", str(ex)[:200])
                    return
                db.execute("INSERT OR REPLACE INTO email_contacts (email, person_id, job_id, name, source, sent_at, thread_id, message_id) "
                           "VALUES (?,?,?,?,?,?,?,?)", (email, p["id"], j["id"], p["name"], src, int(time.time()), r.get("threadId"), r.get("id")))
                db.update_person(p["id"], contacted=1)
                db.add_event(j["id"], f"autopilot emailed {p['name']} <{email}>")
                db.log("email", f"sent to {p['name']} <{email}>: {e.subject}", j["id"], email)
            sent_here += 1


async def _codex_check_email(j: dict, p: dict, e, bg: str):
    """Codex reviews the draft; on "fix"/"block" Claude redrafts once with the notes and Codex checks again.
    Returns (ok to send, email, reason when not)."""
    from . import codex_review as cx, mailer
    if not cx.enabled():
        return True, e, ""
    _doing(f"Codex is reviewing the email to {p['name']}")
    r = await asyncio.to_thread(cx.review_email, j, p, e.subject, e.body, bg, 1)
    if r["verdict"] in ("fix", "block") and r["issues"] and cx.cfg().get("revise", True):
        try:
            e2 = await asyncio.to_thread(mailer.draft_email, j, p, bg, e, cx.notes_text(r))
            r = await asyncio.to_thread(cx.review_email, j, p, e2.subject, e2.body, bg, 2)
            e = e2
        except Exception as ex:
            db.log("email", f"Codex-guided redraft failed for {p['name']}: {ex}", j["id"], ok=False)
    if not cx.cfg().get("gate", True):
        return True, e, ""
    if r["verdict"] == "block":
        return False, e, "Codex blocked it: " + (r["summary"] or "")[:160]
    if r["verdict"] in cx.cfg().get("hold_on", []):
        return False, e, f"Codex verdict {r['verdict']}: " + (r["summary"] or "")[:160]
    if r["verdict"] == "error" and not dry_run() and cx.cfg().get("on_error", "hold") == "hold":
        return False, e, "Codex review could not run: " + (r["summary"] or "")[:160]
    return True, e, ""


async def _replies_if_due() -> None:
    from . import mailer
    last = int(db.kv_get("last_reply_check") or 0)
    if time.time() - last < 1800 or not mailer.TOKEN.exists():
        return
    db.kv_set("last_reply_check", str(int(time.time())))
    _doing("checking replies")
    new = await asyncio.to_thread(mailer.check_replies)
    if new:
        notify("Lair: new replies", ", ".join(r["name"] for r in new)[:200])


async def cycle() -> None:
    from .llm import spend
    _update_away()
    apply_keep_awake()
    if paused():
        _doing("paused"); return
    ready = llm.has_claude() and (BASE_RESUMES / "swe_resume.pdf").exists()
    if ready:
        await _nightly_batch()
    if not is_away():
        _doing("waiting (you're here)"); return
    state["last_cycle"] = int(time.time())
    await _ingest_if_due()
    await _replies_if_due()
    if not llm.has_claude():
        db.add_needs(None, "setup", "Connect Claude: run ant auth login (or add ANTHROPIC_API_KEY to .env)", "Scoring, tailoring and emails need it.", [])
        _doing("blocked: no API key"); return
    if not (BASE_RESUMES / "swe_resume.pdf").exists():
        db.add_needs(None, "setup", "Add resumes/base/swe_resume.pdf", "", [])
        _doing("blocked: no base resume"); return
    if spend()["over"]:
        _doing("blocked: over budget"); return
    await _apply_some()
    await _outreach_some()
    _doing("idle (away)")


async def run_forever() -> None:
    state["running"] = True
    await asyncio.sleep(5)
    while True:
        try:
            await cycle()
            state["last_error"] = None
        except Exception as e:
            log.exception("autopilot cycle failed")
            state["last_error"] = f"{type(e).__name__}: {e}"
            db.log("error", f"autopilot error: {state['last_error']}", ok=False)
            if db.kv_get("last_error_notified") != state["last_error"]:
                db.kv_set("last_error_notified", state["last_error"])
                notify("Lair autopilot error", state["last_error"][:200])
        await asyncio.sleep(60)


def report(since: int, until: int | None = None) -> dict:
    until = until or int(time.time())
    logs = db.rows("SELECT * FROM autopilot_log WHERE at BETWEEN ? AND ? ORDER BY at DESC", (since, until))
    applied = db.rows("SELECT j.id, j.company, j.title, j.url, s.screenshot, s.dry_run, s.at FROM submissions s "
                      "JOIN jobs j ON j.id=s.job_id WHERE s.at BETWEEN ? AND ? ORDER BY s.at DESC", (since, until))
    return {
        "since": since, "until": until, "applied": applied,
        "emails": [l for l in logs if l["kind"] == "email" and l["ok"]],
        "replies": [l for l in logs if l["kind"] == "reply"],
        "needs_me": db.rows("SELECT * FROM needs_me WHERE resolved=0 ORDER BY at DESC"),
        "errors": [l for l in logs if not l["ok"]],
        "scored": len([l for l in logs if l["kind"] == "score" and l["ok"]]),
    }
