"""Codex as a second reviewer of everything Claude writes before it's used: tailored resumes, cold emails
and LinkedIn notes.

Runs the Codex CLI you're already logged into (`codex exec`, your ChatGPT plan, no API key, no per-token bill):
read-only sandbox, ephemeral session, your personal ~/.codex config ignored, JSON answer forced by a schema.
Everything Codex needs goes in the prompt, so it never has to open files.

Verdicts:  ok    = ready to use
           fix   = usable, but Codex has concrete improvements (Claude gets one revision pass with the notes)
           block = something false or wrong (invented fact, wrong company/person): never sent or submitted
           error = Codex couldn't run; the autopilot treats this per settings.yaml codex.on_error
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import db
from .config import settings

SEVERITY = {"type": "string", "enum": ["blocker", "major", "minor"]}
ISSUE = {"type": "object", "additionalProperties": False, "required": ["severity", "where", "problem", "suggestion"],
         "properties": {"severity": SEVERITY, "where": {"type": "string"}, "problem": {"type": "string"},
                        "suggestion": {"type": "string"}}}
VERDICT = {"type": "string", "enum": ["ok", "fix", "block"]}
ONE = {"type": "object", "additionalProperties": False, "required": ["verdict", "score", "summary", "issues"],
       "properties": {"verdict": VERDICT, "score": {"type": "integer"}, "summary": {"type": "string"},
                      "issues": {"type": "array", "items": ISSUE}}}
MANY = {"type": "object", "additionalProperties": False, "required": ["items"],
        "properties": {"items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", *ONE["required"]],
            "properties": {"id": {"type": "integer"}, **ONE["properties"]}}}}}

COMMON = """You are the second reviewer in a job-application tool. Claude wrote the text below for a student; you check
it before it is submitted or sent. Be specific and brief. You only review: do not run commands or open files.

Verdict: "ok" if it's ready; "fix" if it's usable but your changes would clearly help; "block" only if it states
something false or unsupported by the source of truth, names the wrong company/person/role, or would embarrass the
candidate. Every "blocker" issue means verdict "block".
Score 0-100 = how ready it is. Suggestions must use ONLY facts in the source of truth: if the fix needs a fact that
isn't there, say what's missing instead of making it up. No em dashes in suggestions.
Follow the CANDIDATE'S GUIDANCE when given."""

RESUME_CHECKS = """Check the TAILORED RESUME (Jake's Resume format: Education, Experience, Projects, Technical Skills):
1. Truth: every employer, title, date, project, technology, number and claim must be supported by the BASE RESUME.
   Anything unsupported is a blocker.
2. Fit: does it lead with what this job asks for? Are the most relevant items first, irrelevant ones dropped?
   Name important job keywords the resume could truthfully use but doesn't.
3. Jake's style: bullets start with strong action verbs (past tense, present only for a current role), say what
   + how + result, about one line each, no "I"/"Responsible for"/"Helped", consistent dates, skills grouped
   (Languages, Frameworks, Developer Tools, Libraries). Must fit on one page (roughly 3 jobs x 4 bullets, 3
   projects x 4 bullets at most). Every job and project must have 3 or 4 bullets: fewer than 3 is a major issue.
4. Typos, grammar, awkward wording, repeated verbs, em dashes.
In "where" name the section and item (e.g. "Experience > Acme > bullet 2")."""

MESSAGE_CHECKS = """Check the MESSAGE(S) the candidate will send:
1. Truth: every claim about the candidate's skills, experience, projects, employers and results must be supported
   by the BACKGROUND. Unsupported claims are blockers. Context the tool supplies is true and fine to mention: the
   candidate has applied (or is applying) to this role, and their school, degree and graduation date.
2. Right target: correct person name, company and role. Wrong ones are blockers.
3. Specific to this person and role, not generic. One clear ask. No flattery, no "I hope this finds you well".
4. Length: emails 90-140 words before the sign-off; LinkedIn connection notes 300 characters max (hard limit).
5. Tone: friendly and direct, plain text, no em dashes, typos or grammar mistakes.
In "where" name the line or sentence."""


active = {"what": "", "since": 0}   # what Codex is reviewing right now (the sidekick walks to his console while set)


def cfg() -> dict:
    return settings().get("codex", {}) or {}


def last_review() -> dict | None:
    r = db.rows("SELECT r.at, r.target, r.verdict, r.score, j.company FROM reviews r LEFT JOIN jobs j ON j.id = r.job_id "
                "ORDER BY r.id DESC LIMIT 1")
    return r[0] if r else None


def codex_path() -> str | None:
    return shutil.which("codex")


def enabled() -> bool:
    return bool(cfg().get("enabled", True)) and codex_path() is not None


def _guidance() -> str:
    from .tailor import guidance
    g = guidance()
    return f"\n\nCANDIDATE'S GUIDANCE:\n{g}" if g else ""


def _run(prompt: str, schema: dict, what: str = "") -> dict:
    active.update(what=what or "reviewing", since=int(time.time()))
    try:
        return _run_inner(prompt, schema)
    finally:
        active.update(what="", since=0)


def _run_inner(prompt: str, schema: dict) -> dict:
    exe = codex_path()
    if not exe:
        raise RuntimeError("Codex CLI not found (npm i -g @openai/codex, then codex login)")
    with tempfile.TemporaryDirectory(prefix="lair-codex-") as d:
        Path(d, "schema.json").write_text(json.dumps(schema), encoding="utf-8")
        cmd = [exe, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
               "--color", "never", "--output-schema", "schema.json", "-o", "out.json", "-C", d]
        if cfg().get("model"):
            cmd += ["-m", str(cfg()["model"])]
        if cfg().get("reasoning_effort"):
            cmd += ["-c", f'model_reasoning_effort="{cfg()["reasoning_effort"]}"']
        cmd.append("-")
        r = subprocess.run(cmd, input=prompt, text=True, encoding="utf-8", errors="replace", capture_output=True,
                           cwd=d, timeout=int(cfg().get("timeout_seconds", 300)),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = Path(d, "out.json")
        if r.returncode != 0 or not out.exists():
            tail = (r.stderr or r.stdout or "").strip()[-300:]
            raise RuntimeError(f"codex exited {r.returncode}: {tail}")
        return json.loads(out.read_text(encoding="utf-8"))


def _clean(res: dict) -> dict:
    issues = [i for i in res.get("issues", []) if isinstance(i, dict)]
    verdict = res.get("verdict", "fix")
    if any(i.get("severity") == "blocker" for i in issues):
        verdict = "block"
    return {"verdict": verdict, "score": max(0, min(100, int(res.get("score") or 0))),
            "summary": str(res.get("summary", ""))[:600], "issues": issues[:20]}


def _save(job_id: str | None, target: str, ref: str, rnd: int, res: dict, ms: int) -> dict:
    db.execute("INSERT INTO reviews (at, job_id, target, ref, round, verdict, score, summary, issues, ms) "
               "VALUES (?,?,?,?,?,?,?,?,?,?)",
               (int(time.time()), job_id, target, ref, rnd, res["verdict"], res.get("score"), res.get("summary", ""),
                json.dumps(res.get("issues", [])), ms))
    label = {"ok": "approved", "fix": "suggested fixes", "block": "BLOCKED", "error": "could not run"}[res["verdict"]]
    if job_id:
        db.add_event(job_id, f"Codex review of {target}{' (round ' + str(rnd) + ')' if rnd > 1 else ''}: {label}"
                             + (f", score {res['score']}" if res["verdict"] != "error" else f": {res['summary'][:120]}"))
    return {**res, "target": target, "ref": ref, "round": rnd}


def _error(e: Exception) -> dict:
    return {"verdict": "error", "score": None, "summary": f"{type(e).__name__}: {e}"[:600], "issues": []}


def notes_text(review: dict) -> str:
    return "\n".join(f"- [{i['severity']}] {i['where']}: {i['problem']} -> {i['suggestion']}" for i in review["issues"])


# ---------------- what gets reviewed ----------------

def review_resume(job: dict, base: str, resume_text: str, rnd: int = 1) -> dict:
    prompt = (f"{COMMON}{_guidance()}\n\n{RESUME_CHECKS}\n\n"
              f"JOB: {job['title']} at {job['company']} ({job.get('location') or ''})\n"
              f"JOB DESCRIPTION:\n{(job.get('description') or '')[:12000]}\n\n"
              f"BASE RESUME (source of truth):\n{base[:14000]}\n\n"
              f"TAILORED RESUME (as rendered):\n{resume_text}")
    t0 = time.time()
    try:
        res = _clean(_run(prompt, ONE, f"resume for {job['company']}"))
    except Exception as e:
        res = _error(e)
    return _save(job["id"], "resume", job.get("tailored_pdf") or "", rnd, res, int((time.time() - t0) * 1000))


def review_email(job: dict, person: dict, subject: str, body: str, background: str, rnd: int = 1) -> dict:
    prompt = (f"{COMMON}{_guidance()}\n\n{MESSAGE_CHECKS}\n\n"
              f"BACKGROUND (source of truth about the candidate):\n{background[:8000]}\n\n"
              f"JOB: {job['title']} at {job['company']}. Posting: {job.get('url', '')}\n"
              f"RECIPIENT: {person['name']} ({person.get('role_type', '')}, \"{person.get('headline', '')}\")\n\n"
              f"EMAIL\nSubject: {subject}\n\n{body}")
    t0 = time.time()
    try:
        res = _clean(_run(prompt, ONE, f"email to {person['name']}"))
    except Exception as e:
        res = _error(e)
    return _save(job["id"], "email", str(person.get("id", "")), rnd, res, int((time.time() - t0) * 1000))


def review_notes(job: dict, people: list[dict], background: str) -> dict[int, dict]:
    """All LinkedIn connection-note drafts for one job in a single Codex run. Returns {person id: review}."""
    drafts = [p for p in people if (p.get("draft") or "").strip()]
    if not drafts:
        return {}
    listing = "\n\n".join(f"id {p['id']}: to {p['name']} ({p.get('role_type', '')}, \"{p.get('headline', '')}\")\n"
                          f"NOTE ({len(p['draft'])} chars): {p['draft']}" for p in drafts)
    prompt = (f"{COMMON}{_guidance()}\n\n{MESSAGE_CHECKS}\n\nThese are LinkedIn connection notes. Return one item per id.\n\n"
              f"BACKGROUND (source of truth about the candidate):\n{background[:8000]}\n\n"
              f"JOB: {job['title']} at {job['company']}\n\n{listing}")
    t0 = time.time()
    try:
        items = {int(i["id"]): _clean(i) for i in _run(prompt, MANY, f"LinkedIn notes for {job['company']}").get("items", [])}
    except Exception as e:
        items = {p["id"]: _error(e) for p in drafts}
    ms = int((time.time() - t0) * 1000)
    return {p["id"]: _save(job["id"], "note", str(p["id"]), 1, items.get(p["id"]) or _error(RuntimeError("no review returned")), ms)
            for p in drafts}


def review_job(job_id: str) -> dict:
    """Manual "Review with Codex" button: the current tailored resume plus any LinkedIn note drafts."""
    from .tailor import Tailored, base_resume_text, render_text
    job = db.get_job(job_id)
    if not job:
        raise KeyError(job_id)
    base = base_resume_text(job["kind"])
    tj = db.get_tailored_json(job_id)
    if not tj and not any((p.get("draft") or "").strip() for p in job.get("people", [])):
        raise ValueError("Nothing to review yet: tailor the resume or find people first.")
    if tj:
        try:
            t = Tailored.model_validate(tj)
        except Exception:
            raise ValueError("This resume was tailored in the old format. Tailor it again, then review.")
        review_resume(job, base, render_text(t, settings().get("profile", {})))
    review_notes(job, job.get("people", []), base)
    return db.get_job(job_id)


# ---------------- reading ----------------

def latest(job_id: str) -> dict:
    """{'resume': review|None, 'email': {person id: review}, 'note': {person id: review}} newest per target."""
    out: dict = {"resume": None, "email": {}, "note": {}}
    for r in db.rows("SELECT * FROM reviews WHERE job_id=? ORDER BY at, id", (job_id,)):
        r["issues"] = json.loads(r.get("issues") or "[]")
        if r["target"] == "resume":
            out["resume"] = r
        else:
            out.setdefault(r["target"], {})[r["ref"]] = r
    return out


def resume_gate(job_id: str, live: bool) -> tuple[bool, str]:
    """May the autopilot submit this job's tailored resume? (ok, reason when not)."""
    if not cfg().get("gate", True) or not enabled():
        return True, ""
    r = latest(job_id)["resume"]
    if r is None:
        return True, ""          # tailoring failed earlier and the base resume is used: nothing of Claude's to gate
    if r["verdict"] == "block":
        return False, "Codex blocked the tailored resume: " + (r["summary"] or "")[:200]
    if r["verdict"] in cfg().get("hold_on", []):
        return False, f"Codex verdict {r['verdict']}: " + (r["summary"] or "")[:200]
    if r["verdict"] == "error" and live and cfg().get("on_error", "hold") == "hold":
        return False, "Codex review could not run: " + (r["summary"] or "")[:200]
    return True, ""
