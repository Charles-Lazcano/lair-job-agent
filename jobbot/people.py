"""Find recruiters / engineers / eng leaders for a job's company and DRAFT notes.

Never sends anything. You copy the draft and send it yourself.
"""
from __future__ import annotations

import asyncio
import random
import re
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from . import db, llm
from .config import env, settings
from .tailor import base_resume_text

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"}

QUERIES = {
    "recruiter": 'site:linkedin.com/in "{c}" (recruiter OR "talent acquisition" OR "university recruiter")',
    "engineer": 'site:linkedin.com/in "{c}" "software engineer" {area}',
    "leader": 'site:linkedin.com/in "{c}" (CTO OR "head of engineering" OR "engineering manager" OR "VP engineering")',
}
PER_ROLE = 3


def _area() -> str:
    """profile.people_search_area, e.g. '(Austin OR Texas)', narrows engineer searches to your area."""
    from .config import settings
    return str((settings().get("profile", {}) or {}).get("people_search_area") or "")


class SearchBlocked(RuntimeError):
    pass


def _clean_company(c: str) -> str:
    return re.sub(r",?\s+(inc\.?|llc|corp\.?|corporation|ltd\.?|co\.)$", "", c.strip(), flags=re.I)


def parse_title(title: str) -> tuple[str, str] | None:
    """'Jane Doe - Recruiter - Acme | LinkedIn' -> ('Jane Doe', 'Recruiter - Acme')."""
    t = re.sub(r"\s*[|\-–]\s*LinkedIn.*$", "", title).strip()
    parts = [p.strip() for p in re.split(r"\s+[-–|]\s+", t) if p.strip()]
    if not parts:
        return None
    name = re.sub(r"\s*\(.*?\)|,.*$", "", parts[0]).strip()
    if not name or len(name.split()) > 5 or any(ch.isdigit() for ch in name):
        return None
    return name, " - ".join(parts[1:])


def _ddg(client: httpx.Client, q: str) -> list[tuple[str, str, str]]:
    r = client.post("https://html.duckduckgo.com/html/", data={"q": q}, headers=UA)
    if r.status_code != 200 or "result__a" not in r.text:
        if r.status_code in (202, 403, 429) or "anomaly" in r.text.lower() or "email us" in r.text.lower():
            raise SearchBlocked("DuckDuckGo is rate-limiting automated searches from this network. "
                                "Add SERPAPI_KEY to .env, or use the search links in the drawer.")
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for res in soup.select(".result"):
        a = res.select_one("a.result__a")
        if not a:
            continue
        href = a.get("href", "")
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        snip = res.select_one(".result__snippet")
        out.append((a.get_text(" ", strip=True), href, snip.get_text(" ", strip=True) if snip else ""))
    return out


def _serp(client: httpx.Client, q: str) -> list[tuple[str, str, str]]:
    r = client.get("https://serpapi.com/search.json",
                   params={"engine": "google", "q": q, "api_key": env("SERPAPI_KEY"), "num": 10})
    return [(x.get("title", ""), x.get("link", ""), x.get("snippet", "")) for x in r.json().get("organic_results", [])]


def search_people(company: str) -> list[dict]:
    c = _clean_company(company)
    found, seen = [], set()
    from . import serp
    use_serp = False   # DuckDuckGo is the default; SerpAPI only if DDG blocks us and free searches remain
    with httpx.Client(timeout=25, follow_redirects=True) as client:
        for role, tmpl in QUERIES.items():
            try:
                if use_serp:
                    if not serp.allowed():
                        break
                    serp.count()
                    results = _serp(client, tmpl.format(c=c, area=_area()))
                else:
                    results = _ddg(client, tmpl.format(c=c, area=_area()))
            except httpx.HTTPError:
                results = []
            except SearchBlocked:
                if serp.allowed():
                    use_serp = True
                    serp.count()
                    results = _serp(client, tmpl.format(c=c, area=_area()))
                elif found:  # partial results are still useful
                    break
                else:
                    raise
            n = 0
            for title, url, snippet in results:
                if n >= PER_ROLE:
                    break
                if not re.search(r"linkedin\.com/in/", url):
                    continue
                url = url.split("?")[0].rstrip("/")
                url = re.sub(r"^https?://[a-z]{2,3}\.linkedin", "https://www.linkedin", url)
                if url in seen:
                    continue
                parsed = parse_title(title)
                if not parsed:
                    continue
                name, headline = parsed
                # make sure it is plausibly this company
                if c.lower().split()[0] not in (title + " " + snippet).lower():
                    continue
                seen.add(url)
                found.append({"company": company, "name": name, "headline": headline or snippet[:120],
                              "role_type": role, "url": url})
                n += 1
            if not use_serp:
                import time
                time.sleep(random.uniform(1.5, 3.0))  # be polite to DDG
    return found


class Draft(BaseModel):
    url: str
    note: str


class Drafts(BaseModel):
    drafts: list[Draft]


def draft_notes(job: dict, people: list[dict]) -> dict[str, str]:
    if not people:
        return {}
    try:
        base = base_resume_text(job["kind"])
    except FileNotFoundError:
        p = settings().get("profile", {})
        base = (f"{p.get('degree')} student at {p.get('school')}, graduating {p.get('graduation')}. "
                f"Built {p.get('website')} (tennis match prediction app). GitHub {p.get('github')}.")
    from . import llm
    listing = "\n".join(f"- {p['url']} | {p['name']} | {p['role_type']} | {p['headline']}" for p in people)
    instructions = """Write LinkedIn connection notes from me (the candidate), one per person in the user message.
Rules:
- Under 280 characters each (hard LinkedIn limit is 300).
- Address them by first name. Name the specific role.
- Mention ONE real, relevant thing from my background. Never invent anything.
- Recruiter: ask about the role/process. Engineer: ask a short question about their team or work. Leader: brief, respectful interest in the team.
- Friendly and specific, not generic. No em dashes. No "I hope this finds you well".
Return JSON only."""
    from .tailor import guidance
    g = guidance()
    if g:
        instructions += f"\n\nMy guidance (follow it, but never invent anything):\n{g}"
    # instructions + background are the cached prefix; the job and people change per call
    system = llm.system_blocks(instructions, "My background:\n" + base[:6000])
    user = (f"Role I'm applying for: {job['title']} at {job['company']} ({job.get('location') or ''}).\n\n"
            f"People (url | name | type | headline):\n{listing}")
    out = llm.parse("draft", "main", system, user, Drafts, job_id=job["id"], max_tokens=max(400, 110 * len(people)))
    return {d.url.rstrip("/"): d.note.strip()[:300] for d in out.drafts}


async def find_people(job_id: str) -> dict:
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    try:
        people = await asyncio.to_thread(search_people, job["company"])
    except SearchBlocked as e:
        db.add_event(job_id, f"people search blocked: {e}")
        raise
    note = ""
    if people and llm.has_claude():
        drafts = await asyncio.to_thread(draft_notes, job, people)
        for p in people:
            p["draft"] = drafts.get(p["url"])
    elif people:
        note = " (no drafts: Claude not connected)"
    db.replace_people(job_id, people)
    db.add_event(job_id, f"found {len(people)} people{note}")
    from . import codex_review as cx
    saved = db.get_job(job_id)
    if cx.enabled() and any((p.get("draft") or "").strip() for p in saved.get("people", [])):
        try:
            bg = base_resume_text(job["kind"])
        except FileNotFoundError:
            bg = ""
        await asyncio.to_thread(cx.review_notes, saved, saved["people"], bg)
    return db.get_job(job_id)
