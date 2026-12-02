"""Fit scoring (0-100 + one-line reason) on the cheap model.

* Nightly: one Message Batches job (50% off) for every unscored job.
* Live: a single Haiku call when you open a job that the batch hasn't scored yet.
The instructions + base resume are a cached system prefix; only the job changes per request.
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx
from pydantic import BaseModel, Field

from . import db, llm
from .config import settings
from .tailor import UA, _html_text, base_resume_text, fetch_jd


class Fit(BaseModel):
    score: int = Field(description="0-100 fit for this candidate")
    reason: str = Field(description="One sentence: the main reason for the score")


INSTRUCTIONS = """Score how well the candidate fits the job in the user message, 0-100.
Weigh: required skills they actually have, seniority (they are a student graduating {grad}; new grad, intern and
entry-level IT roles fit), location, and anything disqualifying (clearance, years of experience they lack,
degree they lack). Location: they will work anywhere in the US or US remote, and prefer {preferred}; give
roles in those areas a modest bump (about +5). Roles outside the US that are not US remote score under 40
(they need US jobs). Be strict: 70+ means a recruiter would likely take a look.
Return JSON only: {{"score": int, "reason": "one sentence"}}."""


def _system(kind: str) -> list[dict]:
    cfg = settings()
    grad = cfg.get("profile", {}).get("graduation", "")
    preferred = ", ".join((cfg.get("filters", {}).get("preferred_locations") or {}).keys()) or "no particular area"
    return llm.system_blocks(INSTRUCTIONS.format(grad=grad, preferred=preferred),
                             "CANDIDATE RESUME:\n" + base_resume_text(kind)[:8000])


def _user(job: dict) -> str:
    return (f"JOB: {job['title']} at {job['company']} ({job.get('location') or ''}), kind={job['kind']}\n"
            f"DESCRIPTION:\n{(job.get('description') or '(not available, judge from the title)')[:6000]}")


def _save(job_id: str, score: int, reason: str, how: str) -> None:
    score = max(0, min(100, int(score)))
    db.update_job(job_id, fit=score, fit_reason=reason)
    db.add_event(job_id, f"fit score {score} ({how}): {reason}")


async def score_job(job_id: str, force: bool = False) -> dict:
    """Live Haiku score for one job (used when you open a job before the nightly batch ran)."""
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    if not job.get("description") or len(job["description"]) < 200:
        try:
            job = await fetch_jd(job_id)
        except Exception:
            pass
    f = await asyncio.to_thread(llm.parse, "score", "cheap", _system(job["kind"]), _user(job), Fit, force=force, job_id=job_id)
    _save(job_id, f.score, f.reason, "live")
    return db.get_job(job_id)


# ---------------- nightly batch ----------------

async def _quick_jds(jobs: list[dict]) -> None:
    """Best-effort httpx-only JD fetch for the batch (no browser), 16 at a time."""
    sem = asyncio.Semaphore(16)
    async with httpx.AsyncClient(headers=UA, timeout=15, follow_redirects=True) as c:
        async def one(j):
            async with sem:
                try:
                    r = await c.get(j["url"])
                    t = _html_text(r.text) if r.status_code < 400 else ""
                    if len(t) >= 300:
                        db.update_job(j["id"], description=t[:30000])
                        j["description"] = t[:30000]
                except Exception:
                    pass
        await asyncio.gather(*(one(j) for j in jobs))


async def submit_batch(limit: int = 10000, force: bool = False) -> dict:
    """Queue every unscored job into one batch. Returns {"batch_id", "count"}."""
    if db.kv_get("score_batch_id"):
        return {"batch_id": db.kv_get("score_batch_id"), "count": 0, "note": "a batch is already running"}
    llm.client()                 # fail fast without an API key
    base_resume_text("swe")      # ...or without the base resume
    llm.check_budget(force)
    jobs = db.rows("SELECT * FROM jobs WHERE fit IS NULL AND status IN ('new','saved','tailored') "
                   "ORDER BY first_seen DESC LIMIT ?", (limit,))
    if not jobs:
        return {"batch_id": None, "count": 0}
    await _quick_jds([j for j in jobs if not j.get("description")])
    schema = llm.strict_schema(Fit)
    systems = {k: _system(k) for k in {j["kind"] if j["kind"] == "it" else "swe" for j in jobs}}
    reqs = [llm.batch_request(j["id"][:64], "cheap", systems["it" if j["kind"] == "it" else "swe"], _user(j), schema, "score")
            for j in jobs]
    b = await asyncio.to_thread(lambda: llm.client().messages.batches.create(requests=reqs))
    db.kv_set("score_batch_id", b.id)
    db.kv_set("score_batch_ids", json.dumps({r["custom_id"]: j["id"] for r, j in zip(reqs, jobs)}))
    db.log("score", f"submitted nightly scoring batch: {len(reqs)} jobs ({b.id})")
    return {"batch_id": b.id, "count": len(reqs)}


async def poll_batch() -> dict | None:
    """If a batch is running and has ended, store the scores and usage. Returns a summary when it finishes."""
    bid = db.kv_get("score_batch_id")
    if not bid:
        return None
    c = llm.client()
    b = await asyncio.to_thread(c.messages.batches.retrieve, bid)
    if b.processing_status != "ended":
        return {"batch_id": bid, "status": b.processing_status}
    idmap = json.loads(db.kv_get("score_batch_ids") or "{}")
    ok = bad = 0
    model = llm.model_for("cheap")
    for res in await asyncio.to_thread(lambda: list(c.messages.batches.results(bid))):
        jid = idmap.get(res.custom_id, res.custom_id)
        if res.result.type == "succeeded":
            msg = res.result.message
            llm.log_usage("score", msg.model or model, msg.usage, batch=True, job_id=jid)
            try:
                d = llm.first_text_json(msg)
                _save(jid, d["score"], d["reason"], "batch")
                ok += 1
            except Exception:
                bad += 1
        else:
            bad += 1
    db.kv_set("score_batch_id", "")
    db.kv_set("last_score_batch", str(int(time.time())))
    db.log("score", f"nightly scoring batch done: {ok} scored, {bad} failed", ok=bad == 0)
    return {"batch_id": bid, "status": "ended", "scored": ok, "failed": bad}
