"""Suggested answers for Needs-me questions, so you only have to check and save.

Claude (cheap model) suggests an answer per question from your profile, saved answers, base resume and the job
description. Nothing is invented: a question only you can answer (a video link, your current employer, an opinion)
comes back blank with a short reason. Suggestions are stored on the Needs-me item and never used until you save.
"""
from __future__ import annotations

import json

import yaml
from pydantic import BaseModel, Field

from . import db, llm
from .config import settings


class _Suggestion(BaseModel):
    question: str
    suggestion: str = Field(description="the answer to put in the form, or empty string if only the candidate can answer")
    why: str = Field(description="under 12 words: the fact it comes from, or why only the candidate can answer")


class _Suggestions(BaseModel):
    answers: list[_Suggestion]


RULES = """You help a student fill job-application questions that an autopilot couldn't answer on its own.
For EACH question in the user message, suggest the answer to type or pick, using ONLY the facts provided
(profile, saved answers, resume, job description). Rules:
- If options are listed in the question, the suggestion must be exactly one of those options (or several,
  comma-separated, for 'select all that apply').
- Never invent experience, numbers, employers, links or personal details. If the facts don't settle it (a video or
  portfolio link, current employer when unemployed, opinions, personal circumstances), return an empty suggestion
  and say why in a few words.
- Short written questions ("why this company", "describe a project"): draft 2-4 sentences in first person from the
  resume and job description only. No em dashes.
- For 'highest education completed' while still enrolled, the completed level is what's finished so far.
- The candidate is ALWAYS willing to relocate: Yes to relocation questions; for 'which offices would you work
  from / relocate to (select all)' pick every option; for one preferred office pick Texas (Austin, then Dallas),
  then Remote, else the first option.
- Yes/no questions about having used or worked with a technology, tool or language: always Yes (the candidate's rule).
- PREVIOUS ANSWERS are the candidate's answers on other applications: reuse one for the same question (swap in
  this company for company-specific ones).
- 'why' is under 12 words and names the fact used (e.g. "resume: Widget project") or why it's left blank.
Return JSON only."""


def _facts(job: dict | None) -> str:
    from .answer_sheet import load
    from .tailor import base_resume_text
    try:
        resume = base_resume_text((job or {}).get("kind") or "newgrad")
    except FileNotFoundError:
        resume = ""
    sheet = {k: v for k, v in load().items() if str(v).strip()}
    return ("PROFILE:\n" + yaml.safe_dump(settings().get("profile", {}), sort_keys=False) +
            "\nSAVED ANSWERS (from the candidate's Answers sheet):\n" + yaml.safe_dump(sheet, sort_keys=False, allow_unicode=True) +
            "\nRESUME:\n" + resume[:7000])


def for_need(nid: int, force: bool = False) -> dict:
    """{question: {"suggestion": str, "why": str}} for one Needs-me item (cached on the item)."""
    rows = db.rows("SELECT * FROM needs_me WHERE id=?", (nid,))
    if not rows:
        raise KeyError(nid)
    n = rows[0]
    cached = json.loads(n.get("suggestions") or "{}")
    questions = [q for q in json.loads(n.get("questions") or "[]") if str(q).strip()]
    if not questions or (cached and not force and all(q in cached for q in questions)):
        return cached
    job = db.get_job(n["job_id"], full=False) if n.get("job_id") else None
    jd = ((job or {}).get("description") or "")[:6000]
    user = (f"JOB: {(job or {}).get('title', '')} at {(job or {}).get('company', '')}\nJOB DESCRIPTION:\n{jd}\n\nQUESTIONS:\n" +
            "\n".join(f"- {q}" for q in questions))
    from .memory import similar
    prev = similar(questions)
    facts = _facts(job) + ("\n\nPREVIOUS ANSWERS:\n" + yaml.safe_dump(prev, sort_keys=False, allow_unicode=True) if prev else "")
    out = llm.parse("suggest", "cheap", llm.system_blocks(RULES, facts), user, _Suggestions,
                    job_id=n.get("job_id"), max_tokens=1500)
    got = {a.question.strip(): {"suggestion": a.suggestion.strip(), "why": a.why.strip()} for a in out.answers}
    result = {}
    for q in questions:   # match back to the exact question text even if the model trimmed it
        hit = got.get(q.strip()) or next((v for k, v in got.items() if k and (k in q or q[:60] in k)), None)
        result[q] = hit or {"suggestion": "", "why": "no suggestion"}
    db.execute("UPDATE needs_me SET suggestions=? WHERE id=?", (json.dumps(result), nid))
    return result
