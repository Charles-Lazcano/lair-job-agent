"""Answer memory: every answer that goes into an application (yours from Needs me, or one the bot drafted) is
remembered, so the same question on a later application is answered the same way.

- Generic questions ("What is your GPA?", "Will you be able to work full-time during the program?") are also added
  to the answer bank (data/answers.yaml), so they're filled automatically next time, no Claude call needed.
- Company-specific ones ("Why do you want to work at Acme?", anything naming the company) are kept only as
  references: the next form's drafting step sees your most similar earlier answers and adapts them.
Stored in data/learned_answers.json (gitignored with the rest of data/).
"""
from __future__ import annotations

import json
import re
import threading
import time

from .config import DATA

PATH = DATA / "learned_answers.json"
_lock = threading.Lock()
SPECIFIC = re.compile(r"\bwhy\b.{0,60}\b(us|our|this (company|team|role|position|internship|job)|here|join|work (at|for|with))\b|"
                      r"\b(our|this) (company|team|mission|product|role|position|internship)\b|cover letter|"
                      r"interest(s|ed)? you|excite[sd]? you|about (us|our)", re.I)
STOP = set("a an the of to in for on at and or your you are is be do did does have has with what which how why "
           "please provide describe tell us this that if any".split())


def _key(q: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (q or "").lower()).strip()


def _tokens(q: str) -> set[str]:
    return {w for w in _key(q).split() if w not in STOP and len(w) > 2}


def load() -> list[dict]:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []


def is_specific(question: str, answer: str, company: str = "") -> bool:
    """True when the question or answer is about one company, so it must not be reused word for word."""
    c = re.sub(r",?\s*\b(inc|llc|ltd|corp|corporation|co|company|technologies|labs)\b\.?", "", company or "", flags=re.I).strip()
    return bool(SPECIFIC.search(question or "")) or bool(c and len(c) > 2 and c.lower() in f"{question} {answer}".lower())


def remember(question: str, answer: str, source: str, job: dict | None = None) -> None:
    """Store an answer that went into an application. Generic answers also go into the answer bank."""
    q, a = (question or "").split(" (options:")[0].strip(), str(answer or "").strip()
    if not q or not a or len(q) > 500:
        return
    company = (job or {}).get("company") or ""
    specific = is_specific(q, a, company)
    with _lock:
        items = [x for x in load() if not (x["key"] == _key(q) and (not specific or x.get("company") == company))]
        items.insert(0, {"q": q, "key": _key(q), "answer": a, "source": source, "company": company,
                         "job_id": (job or {}).get("id"), "specific": specific, "at": int(time.time())})
        PATH.write_text(json.dumps(items[:2000], indent=1, ensure_ascii=False), encoding="utf-8")
    if not specific and len(a) <= 300:
        from .submit import answer_for, load_answers, save_answer
        if (answer_for(q, {}, load_answers()) or "").strip() != a:   # new, or a newer answer than the bank's
            save_answer(q, a)


def reuse(question: str, company: str = "") -> str | None:
    """A remembered generic answer to this exact question, if there is one."""
    k = _key(question.split(" (options:")[0])
    for x in load():
        if x["key"] == k and not x.get("specific") and not is_specific(question, x["answer"], company):
            return x["answer"]
    return None


def similar(questions: list[str], n: int = 12) -> list[dict]:
    """Earlier answers to the most similar questions (by shared words), for the drafting step to adapt."""
    items, out, seen = load(), [], set()
    for q in questions:
        tq = _tokens(q)
        if not tq:
            continue
        scored = sorted(((len(tq & _tokens(x["q"])) / len(tq | _tokens(x["q"])), x) for x in items if _tokens(x["q"])),
                        key=lambda s: -s[0])
        for score, x in scored[:3]:
            if score >= 0.34 and id(x) not in seen:
                seen.add(id(x))
                out.append({"question": x["q"], "answer": x["answer"], "company": x.get("company", ""),
                            "company_specific": bool(x.get("specific"))})
    return out[:n]
