"""Job-description fetch + resume tailoring + one-page PDF rendering.

HARD RULE: tailoring only reorders / re-emphasizes / rewords real experience.
Enforced in code, not just in the prompt:
  * every experience company + dates must appear in the base resume text, else the result is rejected
  * every project name must appear in the base resume, else rejected
  * every skill must appear in the base resume; unknown ones are dropped and moved to gaps
  * numbers in bullets must appear in the base resume, else rejected (no invented metrics)
"""
from __future__ import annotations

import html
import json
import re
import time
import unicodedata
from pathlib import Path

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from . import browser, db
from .config import BASE_RESUMES, DATA, TAILORED, TEMPLATES, env, model, settings

UA = {"User-Agent": browser.UA, "Accept-Language": "en-US,en;q=0.9"}


# ---------------- job description ----------------

def _clean_text(s: str) -> str:
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


def _html_text(markup: str) -> str:
    soup = BeautifulSoup(markup, "html.parser")
    # JSON-LD JobPosting is the cleanest source when present (Greenhouse, Lever, many ATSs)
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (TypeError, ValueError):
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and it.get("@type") == "JobPosting" and it.get("description"):
                return _clean_text(BeautifulSoup(it["description"], "html.parser").get_text("\n"))
    for t in soup(["script", "style", "noscript", "svg", "header", "footer", "nav"]):
        t.decompose()
    main = soup.find("main") or soup.find(id=re.compile("content|job", re.I)) or soup.body or soup
    return _clean_text(main.get_text("\n"))


async def fetch_jd(job_id: str) -> dict:
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    text, how = "", "httpx"
    try:
        async with httpx.AsyncClient(headers=UA, timeout=30, follow_redirects=True) as c:
            r = await c.get(job["url"])
            if r.status_code < 400:
                text = _html_text(r.text)
    except httpx.HTTPError:
        text = ""
    if len(text) < 500:
        how = "browser"
        text = _clean_text(await browser.run(lambda: browser.page_text(job["url"])))
    text = text[:30000]
    db.update_job(job_id, description=text)
    db.add_event(job_id, f"fetched job description ({len(text)} chars, {how})")
    return db.get_job(job_id)


# ---------------- base resumes ----------------

def base_resume_path(kind: str) -> Path:
    return BASE_RESUMES / ("it_resume.pdf" if kind == "it" else "swe_resume.pdf")


EXPERIENCE_NOTES = BASE_RESUMES / "experience.md"   # extra TRUE facts (old jobs, project details, LinkedIn) you add
GUIDANCE = BASE_RESUMES.parent / "guidance.md"     # how you want resumes and messages written (Claude + Codex read it)


def _pdf_text(pdf: Path) -> str:
    cache = DATA / f"{pdf.stem}.txt"
    if cache.exists() and cache.stat().st_mtime >= pdf.stat().st_mtime:
        return cache.read_text(encoding="utf-8")
    from pypdf import PdfReader
    text = "\n".join((p.extract_text() or "") for p in PdfReader(str(pdf)).pages)
    cache.write_text(text, encoding="utf-8")
    return text


def base_resume_text(kind: str) -> str:
    """The source of truth for tailoring: the base resume PDF plus resumes/base/experience.md if present.
    Anything not in here can't appear on a tailored resume (validate() checks)."""
    pdf = base_resume_path(kind)
    if not pdf.exists():
        raise FileNotFoundError(f"Missing base resume: {pdf}. Drop your PDF there.")
    text = _pdf_text(pdf)
    extra = experience_notes()
    if extra:
        text += "\n\nADDITIONAL EXPERIENCE AND DETAILS (also true, written by the candidate):\n" + extra
    return text


def experience_notes() -> str:
    """resumes/base/experience.md without <!-- comments --> (so the starter text never counts as a fact)."""
    if not EXPERIENCE_NOTES.exists():
        return ""
    return re.sub(r"<!--.*?-->", "", EXPERIENCE_NOTES.read_text(encoding="utf-8"), flags=re.S).strip()


def guidance() -> str:
    """resumes/guidance.md minus comments and unfilled "(fill in ...)" placeholder lines."""
    if not GUIDANCE.exists() and GUIDANCE.with_name("guidance.example.md").exists():
        GUIDANCE.write_bytes(GUIDANCE.with_name("guidance.example.md").read_bytes())
    if not GUIDANCE.exists():
        return ""
    s = re.sub(r"<!--.*?-->", "", GUIDANCE.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(l for l in s.splitlines() if "(fill in" not in l).strip()


# ---------------- Claude ----------------

class Experience(BaseModel):
    role: str
    company: str
    location: str = Field(description="City, ST exactly as in the base resume, or empty string if not given")
    dates: str
    bullets: list[str]


class Project(BaseModel):
    name: str
    tech: list[str] = Field(description="Technologies used, each literally present in the base resume")
    dates: str = Field(description="Date range exactly as in the base resume, or empty string")
    bullets: list[str]


class SkillGroup(BaseModel):
    label: str = Field(description="One of: Languages, Frameworks, Developer Tools, Libraries, Cloud, Databases, Other")
    items: list[str]


class Tailored(BaseModel):
    experience: list[Experience]
    projects: list[Project]
    skills: list[SkillGroup]
    gaps: list[str] = Field(description="Important JD keywords/skills that are NOT in the base resume")


SYSTEM = """You tailor a student's resume to a job description. The output is rendered in Jake's Resume format
(Education, Experience, Projects, Technical Skills; no summary or objective section).

ABSOLUTE RULES (violations make the output unusable):
- Use ONLY facts in the BASE RESUME (including any additional experience notes under it). You may reorder,
  re-emphasize, shorten and reword.
- Never invent or add skills, tools, employers, job titles, projects, degrees, dates, numbers or metrics.
- Copy every company name, project name, location and date range EXACTLY as written in the base resume.
- Only include a number in a bullet if that exact number is in the base resume.
- skills: grouped like Jake's resume (Languages, Frameworks, Developer Tools, Libraries; add Cloud or Databases
  only if useful). Only skills literally present in the base resume, most relevant to the JD first in each group.
- project tech: only technologies the base resume says that project used.
- gaps: important skills/keywords from the JD the base resume does not show (the candidate will review these).

JAKE'S RESUME STYLE:
- Every bullet starts with a strong action verb (past tense; present tense only for a current role). No "I",
  no "Responsible for", no "Helped with".
- Bullets say what you did, how (tools), and the result when the base resume gives one. Aim for one line
  (about 100 characters), never more than two.
- Most relevant experience and projects first within each section. Drop items that don't help for this role.
- Every job and every project you keep has 3 or 4 bullets, never fewer than 3 and never more than 4
  (the candidate's rule). Keep all jobs and projects from the base resume; reorder bullets, don't drop below 3.
- One page: the base resume's 2 jobs and 2 projects at 3-4 bullets each fit on one page.
- No em dashes. Consistent date style.
- Follow the CANDIDATE'S GUIDANCE when it is given, but it never overrides the no-invention rules."""


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).lower()
    s = re.sub(r"[‐-―\-–—]", "-", s)
    return re.sub(r"[^a-z0-9+#./-]+", " ", s).strip()


def _in_base(needle: str, base_n: str) -> bool:
    n = _norm(needle)
    if not n:
        return True
    if n in base_n:
        return True
    # tolerate pypdf joining/splitting words: compare without spaces
    return n.replace(" ", "") in base_n.replace(" ", "")


def _date_ok(dates: str, base_n: str) -> bool:
    # each year/month token in the date string must exist in the base resume
    toks = re.findall(r"(?:19|20)\d\d|jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*|present|current", dates.lower())
    return all(_in_base(t[:3] if t[0].isalpha() and t not in ("present", "current") else t, base_n) for t in toks)


def validate(t: Tailored, base: str) -> tuple[Tailored, list[str]]:
    """Returns (cleaned result, list of hard violations)."""
    base_n = _norm(base)
    problems: list[str] = []
    # the candidate's rule: every job and project has 3 or 4 bullets
    for name, bullets in [(e.company, e.bullets) for e in t.experience] + [(p.name, p.bullets) for p in t.projects]:
        if not 3 <= len(bullets) <= 4:
            problems.append(f"{name!r} has {len(bullets)} bullets; every job and project needs 3 or 4")
    for e in t.experience:
        if not _in_base(e.company, base_n):
            problems.append(f"company not in base resume: {e.company!r}")
        if not _date_ok(e.dates, base_n):
            problems.append(f"dates not in base resume: {e.dates!r} ({e.company})")
        if e.location and not _in_base(e.location, base_n):
            e.location = ""          # a location we can't find is dropped, not guessed
    for p in t.projects:
        if not _in_base(p.name, base_n):
            problems.append(f"project not in base resume: {p.name!r}")
        if p.dates and not _date_ok(p.dates, base_n):
            problems.append(f"dates not in base resume: {p.dates!r} ({p.name})")
    base_nums = set(re.findall(r"\d+(?:\.\d+)?", base))
    for b in [b for e in t.experience for b in e.bullets] + [b for p in t.projects for b in p.bullets]:
        for num in re.findall(r"\d+(?:\.\d+)?", b):
            if num not in base_nums:
                problems.append(f"number {num} not in base resume: {b[:60]!r}")
    dropped: list[str] = []
    for p in t.projects:
        keep = [x for x in p.tech if _in_base(x, base_n)]
        dropped += [x for x in p.tech if x not in keep]
        p.tech = keep
    groups = []
    for g in t.skills:
        keep = [s for s in g.items if _in_base(s, base_n)]
        dropped += [s for s in g.items if s not in keep]
        if keep:
            groups.append(SkillGroup(label=g.label, items=keep))
    gaps = list(dict.fromkeys(t.gaps + dropped))
    return t.model_copy(update={"skills": groups, "gaps": gaps}), problems


def _client():   # kept for older imports; new code goes through jobbot.llm
    from . import llm
    return llm.client()


def _ask_claude(base: str, jd: str, job: dict, feedback: str | None, force: bool = False,
                previous: Tailored | None = None, review_notes: str | None = None) -> Tailored:
    from . import llm
    # stable prefix (instructions + guidance + base resume) is cached; the job description changes per call
    g = guidance()
    system = llm.system_blocks(SYSTEM + (f"\n\nCANDIDATE'S GUIDANCE:\n{g}" if g else ""), "BASE RESUME:\n" + base)
    user = (f"ROLE: {job['title']} at {job['company']} ({job.get('location') or ''})\n\n"
            f"JOB DESCRIPTION:\n{jd[:15000]}")
    if feedback:
        user += f"\n\nYOUR PREVIOUS ATTEMPT WAS REJECTED FOR THESE REASONS, fix them:\n{feedback}"
    if previous is not None and review_notes:
        user += ("\n\nYOUR PREVIOUS VERSION:\n" + previous.model_dump_json(indent=1) +
                 "\n\nA SECOND REVIEWER (Codex) LEFT THESE NOTES. Apply the ones that are correct. Ignore any note "
                 "that would need a fact not in the base resume:\n" + review_notes)
    user += "\n\nReturn JSON only."
    return llm.parse("tailor", "main", system, user, Tailored, force=force, job_id=job["id"])


# ---------------- rendering (Jake's Resume format) ----------------

def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:50] or "job"


def _short_url(u: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", u or "").rstrip("/")


def _contact_items(profile: dict) -> list[tuple[str, str | None]]:
    """(display text, link) in Jake's order: phone | email | linkedin | github | website."""
    out: list[tuple[str, str | None]] = []
    if profile.get("phone"):
        out.append((profile["phone"], None))
    if profile.get("email"):
        out.append((profile["email"], "mailto:" + profile["email"]))
    for k in ("linkedin", "github", "website"):
        if profile.get(k):
            out.append((_short_url(profile[k]), profile[k]))
    return out


def _edu_dates(profile: dict) -> str:
    start, grad = profile.get("education_start", ""), profile.get("graduation", "")
    if start and grad:
        return f"{start} -- {grad}"
    return f"Expected {grad}" if grad else ""


def _degree_line(profile: dict) -> str:
    d = profile.get("degree", "")
    return d + (f", GPA: {profile['gpa']}" if profile.get("gpa") else "")


_FONT_CSS: str | None = None


def _font_css() -> str:
    """CMU Serif (Computer Modern, OFL) embedded as data URIs: the PDF page is set_content() so it can't load files."""
    global _FONT_CSS
    if _FONT_CSS is None:
        import base64
        faces = []
        for f, weight, style in (("cmunrm", 400, "normal"), ("cmunbx", 700, "normal"),
                                 ("cmunti", 400, "italic"), ("cmunbi", 700, "italic")):
            p = TEMPLATES / "fonts" / f"{f}.woff"
            if p.exists():
                b64 = base64.b64encode(p.read_bytes()).decode()
                faces.append(f'@font-face {{ font-family: "CMU Serif"; src: url(data:font/woff;base64,{b64}) format("woff"); '
                             f"font-weight: {weight}; font-style: {style}; }}")
        _FONT_CSS = "\n".join(faces)
    return _FONT_CSS


def render_html(t: Tailored, profile: dict, kind: str = "") -> str:
    tpl = (TEMPLATES / "resume.html").read_text(encoding="utf-8")
    e = html.escape
    dt = lambda s: e(re.sub(r"\s*-{2,3}\s*", " – ", s or ""))   # LaTeX-style "--" -> en dash, like Jake's PDF
    sep = '<span class="sep">|</span>'
    contact = sep.join(f'<a class="nw" href="{e(link)}">{e(text)}</a>' if link else f'<span class="nw">{e(text)}</span>'
                       for text, link in _contact_items(profile))
    # wrap hyphenated words so a line break never lands on the hyphen (PDF text would read "coursebased")
    nw = lambda s: re.sub(r"(\S+-\S+)", r'<span class="nw">\1</span>', e(s))
    bullets = lambda bs: f'<ul>{"".join(f"<li>{nw(b)}</li>" for b in bs)}</ul>' if bs else ""
    edu = (f'<div class="sub"><div class="line"><b>{e(profile.get("school", ""))}</b><span>{e(profile.get("school_location", ""))}</span></div>'
           f'<div class="line line2"><span>{e(_degree_line(profile))}</span><span>{dt(_edu_dates(profile))}</span></div>'
           + (bullets([f"Relevant Coursework: {profile['coursework']}"]) if profile.get("coursework") else "") + "</div>")
    exp = "".join(
        f'<div class="sub"><div class="line"><b>{e(x.role)}</b><span>{dt(x.dates)}</span></div>'
        f'<div class="line line2"><span>{e(x.company)}</span><span>{e(x.location)}</span></div>{bullets(x.bullets)}</div>'
        for x in t.experience)
    proj = "".join(
        f'<div class="sub"><div class="line proj"><span><b>{e(p.name)}</b>'
        f'{" | <i>" + e(", ".join(p.tech)) + "</i>" if p.tech else ""}</span><span>{dt(p.dates)}</span></div>{bullets(p.bullets)}</div>'
        for p in t.projects)
    skills = "<br>".join(f"<b>{e(g.label)}</b>: {e(', '.join(g.items))}" for g in t.skills)
    return (tpl.replace("{{FONTS}}", _font_css())
               .replace("{{NAME}}", e(f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()))
               .replace("{{CONTACT}}", contact).replace("{{EDUCATION}}", edu)
               .replace("{{EXPERIENCE}}", exp).replace("{{PROJECTS}}", proj).replace("{{SKILLS}}", skills)
               .replace("{{EXP_HIDE}}", "" if t.experience else "hide")
               .replace("{{PROJ_HIDE}}", "" if t.projects else "hide")
               .replace("{{SKILL_HIDE}}", "" if t.skills else "hide"))


_TEX = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
        "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "–": "--", "—": "--"}


def _tex(s: str) -> str:
    return "".join(_TEX.get(c, c) for c in str(s or ""))


def render_tex(t: Tailored, profile: dict) -> str:
    """The same resume filled into Jake's actual LaTeX template, for Overleaf."""
    tpl = (TEMPLATES / "jake_resume.tex").read_text(encoding="utf-8")
    contact = " $|$ ".join((rf"\href{{{_tex(link)}}}{{\underline{{{_tex(text)}}}}}" if link else _tex(text))
                           for text, link in _contact_items(profile))
    items = lambda bs: ("      \\resumeItemListStart\n" + "".join(f"        \\resumeItem{{{_tex(b)}}}\n" for b in bs) +
                        "      \\resumeItemListEnd\n") if bs else ""
    edu = (f"    \\resumeSubheading\n      {{{_tex(profile.get('school', ''))}}}{{{_tex(profile.get('school_location', ''))}}}\n"
           f"      {{{_tex(_degree_line(profile))}}}{{{_tex(_edu_dates(profile))}}}\n"
           + (items([f"Relevant Coursework: {profile['coursework']}"]) if profile.get("coursework") else ""))
    exp = ""
    if t.experience:
        exp = "%-----------EXPERIENCE-----------\n\\section{Experience}\n  \\resumeSubHeadingListStart\n" + "".join(
            f"    \\resumeSubheading\n      {{{_tex(x.role)}}}{{{_tex(x.dates)}}}\n      {{{_tex(x.company)}}}{{{_tex(x.location)}}}\n"
            + items(x.bullets) for x in t.experience) + "  \\resumeSubHeadingListEnd\n"
    proj = ""
    if t.projects:
        proj = "%-----------PROJECTS-----------\n\\section{Projects}\n    \\resumeSubHeadingListStart\n" + "".join(
            f"      \\resumeProjectHeading\n          {{\\textbf{{{_tex(p.name)}}}"
            + (f" $|$ \\emph{{{_tex(', '.join(p.tech))}}}" if p.tech else "") + f"}}{{{_tex(p.dates)}}}\n"
            + items(p.bullets) for p in t.projects) + "    \\resumeSubHeadingListEnd\n"
    skills = " \\\\\n".join(f"     \\textbf{{{_tex(g.label)}}}{{: {_tex(', '.join(g.items))}}}" for g in t.skills)
    return (tpl.replace("{{NAME}}", _tex(f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()))
               .replace("{{CONTACT}}", contact).replace("{{EDUCATION}}", edu)
               .replace("{{EXPERIENCE}}", exp).replace("{{PROJECTS}}", proj).replace("{{SKILLS}}", skills))


def render_text(t: Tailored, profile: dict) -> str:
    """Plain-text view of the rendered resume, for the Codex reviewer."""
    lines = [f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip(),
             " | ".join(text for text, _ in _contact_items(profile)), "", "EDUCATION",
             f"{profile.get('school', '')}    {profile.get('school_location', '')}",
             f"{_degree_line(profile)}    {_edu_dates(profile)}"]
    if profile.get("coursework"):
        lines.append(f"  - Relevant Coursework: {profile['coursework']}")
    if t.experience:
        lines += ["", "EXPERIENCE"]
        for x in t.experience:
            lines += [f"{x.role}    {x.dates}", f"{x.company}    {x.location}"] + [f"  - {b}" for b in x.bullets]
    if t.projects:
        lines += ["", "PROJECTS"]
        for p in t.projects:
            lines += [f"{p.name}" + (f" | {', '.join(p.tech)}" if p.tech else "") + f"    {p.dates}"] + [f"  - {b}" for b in p.bullets]
    if t.skills:
        lines += ["", "TECHNICAL SKILLS"] + [f"{g.label}: {', '.join(g.items)}" for g in t.skills]
    return "\n".join(lines)


async def render_pdf(t: Tailored, job: dict) -> str:
    from pypdf import PdfReader
    profile = settings().get("profile", {})
    name = f"{_safe(job['company'])}_{_safe(job['title'])}.pdf"
    out = TAILORED / name
    page_html = render_html(t, profile, job.get("kind", "newgrad"))
    margin = {"top": "0.5in", "bottom": "0.5in", "left": "0.5in", "right": "0.5in"}   # Jake's margins
    pages = 1
    for scale in (1.0, 0.95, 0.9, 0.85):
        await browser.run(lambda: browser.html_to_pdf(page_html, str(out), scale, margin))
        pages = len(PdfReader(str(out)).pages)
        if pages <= 1:
            break
    if pages > 1:
        db.add_event(job["id"], f"resume is {pages} pages even at 85% scale: trim bullets")
    out.with_suffix(".tex").write_text(render_tex(t, profile), encoding="utf-8")
    return name


class TailorDecision(BaseModel):
    tailor: bool = Field(description="true only if reordering or re-emphasizing existing experience would clearly improve the match")
    reason: str = Field(description="one short sentence")


DECIDE = """You decide whether a student's base resume should be tailored for one job before applying.
The base resume is already strong and in Jake's Resume format. Tailoring can ONLY reorder, re-emphasize, shorten and
reword what is already on it; it can never add skills or experience. So answer tailor=true only when the job focuses
on something the base resume has but buries or underplays (for example an ML/data role where the ML project should
lead, or a frontend role where React work should come first), so that reordering would clearly help. If the base
resume already leads with what this job wants, or the job is a general SWE role, answer tailor=false."""


async def decide(job_id: str) -> tuple[bool, str]:
    """Does this job need a tailored resume, or is the base resume the right one? (cheap Haiku call)"""
    import asyncio
    from . import llm
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    if not job.get("description") or len(job["description"]) < 200:
        job = await fetch_jd(job_id)
    base = base_resume_text(job["kind"])
    system = llm.system_blocks(DECIDE, "BASE RESUME:\n" + base)
    user = f"JOB: {job['title']} at {job['company']}\n\nJOB DESCRIPTION:\n{(job.get('description') or '')[:8000]}\n\nReturn JSON only."
    d = await asyncio.to_thread(llm.parse, "tailor_decide", "cheap", system, user, TailorDecision, job_id=job_id, max_tokens=200)
    db.add_event(job_id, f"resume choice: {'tailor' if d.tailor else 'base resume'} ({d.reason})")
    return d.tailor, d.reason


async def tailor(job_id: str, force: bool = False) -> dict:
    import asyncio
    from . import codex_review as cx
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    if not job.get("description") or len(job["description"]) < 200:
        job = await fetch_jd(job_id)
    base = base_resume_text(job["kind"])
    feedback, result, problems = None, None, []
    for _ in range(2):
        raw = await asyncio.to_thread(_ask_claude, base, job["description"], job, feedback, force)
        result, problems = validate(raw, base)
        if not problems:
            break
        feedback = "\n".join(problems)
    if problems:
        db.add_event(job_id, "tailoring rejected: " + "; ".join(problems[:3]))
        raise ValueError("Tailored resume failed the no-fabrication check: " + "; ".join(problems[:5]))

    # Codex second opinion -> one Claude revision with its notes -> Codex checks the revision
    if cx.enabled():
        profile = settings().get("profile", {})
        review = await asyncio.to_thread(cx.review_resume, job, base, render_text(result, profile), 1)
        if review["verdict"] in ("fix", "block") and review["issues"] and cx.cfg().get("revise", True):
            try:
                raw = await asyncio.to_thread(_ask_claude, base, job["description"], job, None, force,
                                              result, cx.notes_text(review))
                revised, problems = validate(raw, base)
                if problems:
                    db.add_event(job_id, "Codex-guided revision failed the no-fabrication check; kept the first version")
                else:
                    result = revised
                    await asyncio.to_thread(cx.review_resume, job, base, render_text(result, profile), 2)
            except Exception as e:
                db.add_event(job_id, f"Codex-guided revision failed ({type(e).__name__}: {e}); kept the first version")

    pdf = await render_pdf(result, job)
    fields = {"tailored_pdf": pdf, "gaps": result.gaps, "tailored_json": result.model_dump()}
    if job["status"] in ("new", "saved"):
        fields["status"] = "tailored"
    db.update_job(job_id, **fields)
    db.add_event(job_id, f"tailored resume -> {pdf} ({len(result.gaps)} gaps)")
    return db.get_job(job_id)


