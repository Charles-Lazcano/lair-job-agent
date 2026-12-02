"""Autopilot application submitter for Greenhouse / Lever / Ashby.

Rules:
  * Every REQUIRED field must be answerable from settings.yaml > profile or data/answers.yaml.
    Anything else (essays, salary, custom screening, cover letters, consent boxes) -> "Needs me" queue. Never guess.
  * Optional questions we can't answer are left blank (EEO/demographic questions are always left alone unless
    you saved an answer for them).
  * Captchas, login walls, validation errors -> stop and put it in "Needs me".
  * DRY_RUN (default): fill everything, screenshot, log "would submit", do NOT click submit.
  * Never submit twice to the same company + role.
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import yaml
from pydantic import BaseModel

from . import browser, db, llm
from .apply import YES_NO, detect_ats, field_map
from .config import DATA, TAILORED, env, settings
from .tailor import base_resume_path

SHOTS = DATA / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
ANSWERS = DATA / "answers.yaml"

EEO = re.compile(r"gender|race|ethnic|hispanic|latino|veteran|disabilit|sexual orientation|pronoun|transgender", re.I)
CONFIRM = re.compile(r"thank(s| you)( for (applying|your (application|interest)))?|application (has been |was )?(submitted|received)|"
                     r"we('ve| have) received your application|successfully (submitted|applied)", re.I)

COLLECT_JS = r"""
() => {
  document.querySelectorAll('[data-jb], [data-jbg]').forEach(e => { e.removeAttribute('data-jb'); e.removeAttribute('data-jbg'); });
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return (r.width > 0 || r.height > 0) && s.visibility !== 'hidden' && s.display !== 'none'; };
  const txt = n => (n ? n.innerText || n.textContent || '' : '').replace(/\s+/g, ' ').trim();
  const labelFor = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t += txt(l) + ' '; }
    const by = el.getAttribute('aria-labelledby');
    if (by) by.split(/\s+/).forEach(i => { const n = document.getElementById(i); if (n) t += txt(n) + ' '; });
    if (!t.trim()) { const w = el.closest('label'); if (w) t += txt(w); }
    if (!t.trim()) t = el.getAttribute('aria-label') || '';
    if (!t.trim()) t = titleAbove(el);                    // Ashby: question title sits above the input, not linked
    if (!t.trim()) t = el.placeholder || '';
    return t.trim();
  };
  // the question title of the field block an input sits in (Ashby, some Workday pages)
  const titleAbove = el => {
    let box = el.parentElement;
    for (let k = 0; k < 5 && box; k++, box = box.parentElement) {
      const n = [...box.querySelectorAll('[class*=question-title], [class*=QuestionTitle], label, legend')]
        .find(x => vis(x) && !x.contains(el) && !x.querySelector('input, textarea, select') && txt(x).length > 1);
      if (n) return txt(n);
      if (box.querySelectorAll('input, textarea, select').length > 3) break;   // left the field, into the whole form
    }
    return '';
  };
  // the statement an agreement checkbox confirms ("I certify the information..."): the nearest sentence-length
  // text, searching outward from the checkbox, so a section heading further up never wins
  const agreementText = (el, own) => {
    let box = el.parentElement;
    for (let k = 0; k < 5 && box; k++, box = box.parentElement) {
      const n = [...box.querySelectorAll('label, p, span, div')]
        .find(x => vis(x) && x.children.length === 0 && txt(x).length > 25 && txt(x).toLowerCase() !== (own || '').toLowerCase());
      if (n) return txt(n);
      if (box.querySelectorAll('input, textarea, select').length > 3) break;
    }
    return '';
  };
  // a checkbox/radio option's own text when it has no <label for>: the small wrapper around it
  const optionText = (el, q) => {
    let p = el.parentElement;
    for (let k = 0; k < 3 && p; k++, p = p.parentElement) {
      const t = txt(p);
      if (t && t !== q && t.length <= 120 && p.querySelectorAll('input').length === 1) return t;
    }
    return '';
  };
  const questionFor = el => {   // radio/checkbox group question text
    const fs = el.closest('fieldset'); if (fs) { const lg = fs.querySelector('legend'); if (lg && txt(lg)) return txt(lg); }
    const isOptLabel = n => { if (n.querySelector('input')) return true; const f = n.htmlFor && document.getElementById(n.htmlFor);
      return !!(f && (f.type === 'radio' || f.type === 'checkbox')); };
    let box = el.parentElement;
    if (el.name) {   // smallest container holding every option of this group
      const sel = `input[name="${CSS.escape(el.name)}"]`, total = document.querySelectorAll(sel).length;
      while (box && box.querySelectorAll(sel).length < total) box = box.parentElement;
    }
    for (let k = 0; k < 3 && box; k++, box = box.parentElement) {
      const cand = [...box.querySelectorAll('label, legend, [class*=title], [class*=Title], [class*=label], [class*=question], h3, h4, p')]
        .find(n => vis(n) && !isOptLabel(n) && txt(n).length > 3);
      if (cand) return txt(cand);
    }
    return '';
  };
  const out = []; let i = 0;
  document.querySelectorAll('input, textarea, select').forEach(el => {
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'password', 'search'].includes(type)) return;
    if (type !== 'file' && type !== 'checkbox' && type !== 'radio' && !vis(el)) return;
    // skip shadow inputs that custom dropdowns use for validation (invisible, not focusable)
    if (type !== 'file' && type !== 'checkbox' && type !== 'radio' &&
        (el.getAttribute('aria-hidden') === 'true' || getComputedStyle(el).opacity === '0' || el.tabIndex === -1)) return;
    el.setAttribute('data-jb', String(i));
    let label = labelFor(el);
    if (!label || label === el.name) label = questionFor(el) || label;   // e.g. Lever "cards" questions
    // a box labeled only "Type your response" / "Your answer": the real question is the text above it
    if (/^\W*(type|enter|write) (your|an?) (response|answer|text)|^\W*your (response|answer)\W*$|^\W*(answer|response)\W*$/i.test(label || ''))
      label = questionFor(el) || label;
    const isChoice = type === 'radio' || type === 'checkbox';
    let q = isChoice ? questionFor(el) : '';
    if (isChoice && q && label === q) label = optionText(el, q) || label;   // option text, not the question again
    // a lone agreement checkbox labeled just "Yes" / "I agree": its question is the statement right above it
    if (type === 'checkbox' && /^(yes|i agree|agree|i accept|accept|i confirm|confirm|i acknowledge|acknowledge|i understand)$/i.test(label.trim())) {
      const above = agreementText(el, label) || titleAbove(el);
      if (above && above.trim().toLowerCase() !== label.trim().toLowerCase()) q = above;
    }
    const reqText = (isChoice ? q : label);
    out.push({ i, tag: el.tagName.toLowerCase(), type, name: el.name || el.id || '', value: el.value || '',
      checked: !!el.checked, role: el.getAttribute('role') || '', label, question: q, placeholder: el.placeholder || '',
      required: !!(el.required || el.getAttribute('aria-required') === 'true' || /[*✱]\s*$|[*✱]\s/.test(reqText)),
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()).filter(Boolean) : [] });
    i++;
  });
  // button-style choices (Ashby Yes/No etc.) and every label marked required, as a safety net
  const groups = [], required = []; let g = 0;
  document.querySelectorAll('label, legend, [class*=question-title], [class*=QuestionTitle], [class*=label]').forEach(l => {
    if (!vis(l)) return;
    const t = txt(l); if (!t || t.length > 400) return;
    const req = /[*✱]\s*$/.test(t) || !!l.querySelector('[class*=required]') || /required/i.test(l.className || '');
    let box = l.parentElement;
    for (let k = 0; k < 4 && box && !box.querySelector('input, textarea, select, button'); k++) box = box.parentElement;
    if (!box) return;
    if (req) required.push(t);
    const btns = [...box.querySelectorAll('button')].filter(b => vis(b) && b.getAttribute('type') !== 'submit' && !/submit|apply/i.test(txt(b)) && txt(b).length && txt(b).length <= 24);
    const hasText = box.querySelector('input[type=text], input[type=email], input[type=tel], textarea, select');
    if (btns.length >= 2 && btns.length <= 6 && !hasText && !box.querySelector('[data-jbg], input[type=file]')) {
      btns.forEach((b, j) => b.setAttribute('data-jbg', g + ':' + j));
      groups.push({ g, label: t, required: req, options: btns.map(txt),
        chosen: btns.some(b => b.getAttribute('aria-pressed') === 'true' || /selected|active|checked/i.test(b.className)) });
      g++;
    }
  });
  return { fields: out, groups, required };
}
"""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def submission_key(job: dict) -> str:
    return f"{_norm(job['company'])}|{_norm(job['title'])}"


def load_answers() -> list[dict]:
    if not ANSWERS.exists():
        return []
    return [a for a in (yaml.safe_load(ANSWERS.read_text(encoding="utf-8")) or []) if a.get("match") and "answer" in a]


def save_answer(question: str, answer: str) -> None:
    """Add a literal-question answer to the bank (used by the Needs-me queue)."""
    # Adds the entry ABOVE every other entry (first match wins, so a newer answer beats an older one) and leaves
    # the rest of the file as is: comments and the Answers page's generated block stay intact.
    pat = "^" + re.escape(re.sub(r"\s*\*\s*$", "", question.strip())).replace("\\ ", "\\s+")
    entry = yaml.safe_dump([{"match": pat, "answer": answer}], sort_keys=False, allow_unicode=True, width=400)
    text = ANSWERS.read_text(encoding="utf-8") if ANSWERS.exists() else ""
    lines = text.splitlines(keepends=True)
    first = next((i for i, l in enumerate(lines) if l.startswith("- match:")), len(lines))
    while first > 0 and lines[first - 1].startswith("#") and "answer sheet" in lines[first - 1]:
        first -= 1                                   # never inside / after the generated block's start marker
    head = "" if first > 0 and lines[first - 1].startswith("# saved from Needs me") else "# saved from Needs me\n"
    new = "".join(lines[:first]) + head + entry + "".join(lines[first:])
    if new.strip().endswith("[]"):
        new = new.rstrip()[:-2] + "\n"
    yaml.safe_load(new)                              # must still parse before we write it
    ANSWERS.write_text(new, encoding="utf-8")


def clean_label(s: str) -> str:
    s = re.sub(r"\s*[*✱]\s*", " ", s or "").strip()
    s = re.sub(r"\s*\bSelect(\.\.\.|…)?\s*$", "", s).strip()   # Greenhouse combobox placeholder glued onto the label
    h = len(s) // 2
    if h and s[:h].strip().lower() == s[h:].strip().lower():
        s = s[:h].strip()
    return s


# question-style wording that maps straight onto profile facts (nothing guessed)
QUESTION_MAP = [
    # "Location - City and State of Residence", "City, State": the full location, not just the state
    (r"city (and|&|/) state|city, state|location.{0,25}\b(city|residence)\b", "location"),
    # enrolled now and graduating in the future (profile.graduation), so a current student
    (r"(are you )?(a )?current(ly)? (a )?student|currently enrolled|enrolled in a (college|university|degree)", "_yes_student"),
    (r"(major|field of study|area of study|concentration)", "major"),
    (r"which (us |u\.s\. )?state .*(located|based|live|reside)|state of residence", "state"),
    (r"which city .*(located|based|live|reside)|city of residence", "city"),
    (r"(which|what|in which) country (are|do|will|is)\b|(which|what) country .*(located|based|live|reside|currently|citizen|work)"
     r"|country of (residence|citizenship|nationality|location)|countr(y|ies) (where )?you (live|reside|are (located|based))"
     r"|^\W*(current )?country\b(?!.*\bcode\b).{0,25}$|^\W*location\W*\(?country\)?\W*$|^\W*nationality\W*$|^\W*citizenship\W*$", "_country"),
    (r"(school|university|college).*(attend|attending|enrolled|graduat)", "school"),
    (r"(expected |anticipated )?graduation (date|year)|when (do|will) you graduate", "graduation"),
    # Greenhouse's education block: School / Degree / Discipline / End date
    (r"^school( name)?$", "school"),
    (r"^degree( type| level)?$", "degree_level"),
    (r"^discipline$", "major"),
    (r"^end date month$", "_grad_month_name"),
    (r"^end date year$", "graduation_year"),
    (r"where are you (currently )?(located|based)|current location", "location"),
]


def answer_for(label: str, profile: dict, bank: list[dict]) -> str | None:
    lab = clean_label(label).lower()
    if not lab:
        return None
    for a in bank:                                   # your saved answers win
        try:
            if re.search(a["match"], lab, re.I):
                return str(a["answer"])
        except re.error:
            continue
    for pat, key in YES_NO:
        if re.search(pat, lab):
            return str(profile.get(key, "")) or None
    for _name, pat, val in field_map(profile):
        if re.search(pat, lab):
            return str(val)
    for pat, key in QUESTION_MAP:
        if re.search(pat, lab):
            if key == "_country":
                v = "United States"
            elif key == "_grad_month_name":
                import calendar
                m = str(profile.get("graduation_month") or "").lstrip("0")
                v = calendar.month_name[int(m)] if m.isdigit() and 1 <= int(m) <= 12 else None
            elif key == "_yes_student":
                v = "Yes" if profile.get("graduation") else None
            else:
                v = profile.get(key)
            if v:
                return str(v)
    return None


AUTH_Q = re.compile(r"authori[sz]ed to work|work authori[sz]ation|eligib(le|ility) to work|visa (status|sponsorship)|immigration status|right to work", re.I)
AUTH_GOOD = re.compile(r"u\.?s\.? citizen|united states citizen|citizen or (lawful )?permanent resident|green card", re.I)
AUTH_BAD = re.compile(r"\bnot\b|require|sponsor|\bopt\b|\bcpt\b|h-?1b|\btn\b|e-?3|visa|transfer", re.I)


def is_citizen() -> bool:
    from .answer_sheet import load
    return str(load().get("citizen", "")).lower() == "yes"


def auth_option(question: str, options: list[str]) -> str | None:
    """Work-authorization questions with sentence-style options (Ashby, Workday): pick the 'U.S. citizen or permanent
    resident' option, only when the Answers sheet says you're a US citizen. Never an option about visas or sponsorship."""
    if not AUTH_Q.search(question or "") or not is_citizen():
        return None
    good = [o for o in options if AUTH_GOOD.search(o) and not AUTH_BAD.search(o)]
    return good[0] if len(good) == 1 else None


def _as_date(ans: str, iso: bool = False) -> str | None:
    """'June 2027' / '06/2027' / '2027-06-01' -> '06/01/2027' (or 2027-06-01 for <input type=date>); else None."""
    import calendar
    s = (ans or "").strip()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    else:
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})$", s)
        if m:
            mo, d, y = int(m[1]), int(m[2]), int(m[3])
        else:
            m = re.match(r"([A-Za-z]+)\.?,? (\d{4})$", s) or re.match(r"(\d{1,2})/(\d{4})$", s)
            if not m:
                return None
            mon = m[1]
            names = {n.lower(): i for i, n in enumerate(calendar.month_name) if n}
            names.update({n.lower(): i for i, n in enumerate(calendar.month_abbr) if n})
            mo = int(mon) if mon.isdigit() else names.get(mon.lower(), 0)
            y, d = int(m[2]), 1
    if not (1 <= mo <= 12):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}" if iso else f"{mo:02d}/{d:02d}/{y:04d}"


SKILLS_Q = re.compile(r"(which|what|select|check)\b.{0,60}\b(programming languages?|languages|frameworks?|libraries|tools|technologies|databases|cloud platforms?)|experience (with|using)\b.{0,40}\b(languages|frameworks|tools|technologies)", re.I)
_RESUME_TEXT: list[str] = []


RELOC_MULTI = re.compile(r"(willing|able|open) to (work (from|in|at)|relocate|commute)|relocat\w* to|"
                         r"(which|what) (of our )?(offices?|locations?).{0,40}(work|relocate|consider)", re.I)


def _resume_backs(option: str) -> bool:
    """True if your base resume names at least one technology in this option, e.g. 'Backend Frameworks (e.g.,
    Node.js / Express, Django, Flask)' -> Flask is on it. 'None of the above' / 'Other' never count."""
    if re.search(r"^\s*(none|other|n/?a)\b", option, re.I):
        return False
    if not _RESUME_TEXT:
        from .tailor import base_resume_text
        try:
            _RESUME_TEXT.append(base_resume_text("newgrad").lower())
        except FileNotFoundError:
            _RESUME_TEXT.append("")
    text = _RESUME_TEXT[0]
    inner = re.findall(r"\(([^)]*)\)", option)                       # the "(e.g., React, Angular)" examples
    parts = re.split(r"[/,;]|\be\.g\.?|\band\b|\bor\b", " ".join(inner) if inner else option, flags=re.I)
    for p in parts:
        tok = p.strip().strip(".").lower()
        if len(tok) < 1 or tok in ("etc", "e.g", "frameworks", "libraries", "tools"):
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", text):
            return True
    return False


def _is_resume_input(f: dict) -> bool:
    """A file box for the resume: labeled Resume/CV, or a Greenhouse 'Attach' box whose name says resume."""
    s = f"{clean_label(f.get('label', ''))} {f.get('name', '')} {f.get('question', '')}"
    return bool(re.search(r"resume|\bcv\b|curriculum", s, re.I)) and not re.search(r"cover|autofill|transcript|portfolio|writing sample", s, re.I)


def plan_form(col: dict, profile: dict, bank: list[dict], resume: str, uploaded: bool = False) -> tuple[list, list]:
    """Returns (actions, unknown_required_questions). uploaded=True: the resume already went up this run
    (the form re-rendered after the upload, so its resume box may look empty or be gone)."""
    fields = col["fields"]
    # the box the resume goes in: the required resume box if there's one, else the first resume box,
    # else (Greenhouse 'Attach' boxes with no telling name) the first file box on the page
    files = [f for f in fields if f["type"] == "file"]
    cands = [f for f in files if _is_resume_input(f)]
    resume_input = None if uploaded else (next((f for f in cands if f["required"]), None) or (cands[0] if cands else None) or
                                          (files[0] if files and re.search(r"resume|\bcv\b", " ".join(col.get("required", [])), re.I) else None))
    actions, unknown, groups = [], [], {}
    handled = []   # labels we can account for (filled, planned, or already answered)
    for f in fields:
        if f["type"] in ("radio", "checkbox"):
            # checkboxes of one multi-choice question often have different names (Ashby): group them by question
            key = f["name"] or f"__{f['i']}"
            if f["type"] == "checkbox" and f.get("question") and clean_label(f["label"]) != clean_label(f["question"]):
                key = "q:" + clean_label(f["question"])
            groups.setdefault((f["type"], key), []).append(f)
            continue
        label = clean_label(f["label"])
        if f["type"] == "file":
            if f is resume_input:
                actions.append(("file", f, resume))          # always the First_Last_Resume.pdf copy (base or tailored)
            elif _is_resume_input(f) or uploaded:
                handled.append(label)                        # a second resume box (e.g. Ashby "autofill from resume")
            elif f["required"]:
                unknown.append(label or f["name"] or "file upload")
            continue
        # some ATSs (Lever) parse the uploaded resume and pre-fill "Current company" with the last employer;
        # profile.current_company (blank = not employed right now) always wins over that guess
        if re.search(r"^current (company|employer|organi[sz]ation)$", label, re.I) and "current_company" in profile:
            cur = str(profile.get("current_company") or "")
            if f["value"] != cur:
                actions.append(("fill", f, cur))
            else:
                handled.append(label)
            continue
        if f["value"]:
            handled.append(label)
            continue
        ans = None if (EEO.search(label) and not any(re.search(a["match"], label, re.I) for a in bank)) else answer_for(label, profile, bank)
        if ans is None:
            if f["required"]:
                unknown.append(label or f["name"])
            continue
        if ans.strip().lower() in ("no", "none", "n/a") and re.search(r"name of (your |the )?(referr|person who referred)|who referred you", label, re.I) \
                and not f["required"]:
            handled.append(label)   # "share the name of your referrer" stays empty instead of saying "no"
            continue
        if f["tag"] == "select":
            opt = auth_option(label, f["options"]) or race_option(label, ans, f["options"]) or alt_option(label, ans, f["options"]) or \
                  school_option(label, ans, f["options"]) or \
                  next((o for o in f["options"] if o.lower() == ans.lower()), None) or \
                  next((o for o in f["options"] if o.lower().startswith(ans.lower()) or ans.lower() in o.lower()), None)
            if not opt and ans.strip().lower() == "united states":   # lists that say "USA" / "US" / "U.S.A."
                opt = next((o for o in f["options"] if re.fullmatch(r"\W*u\.?s\.?(a\.?)?\W*", o.strip().lower())), None)
            if not opt:
                if f["required"]:
                    unknown.append(f"{label} (options: {', '.join(f['options'][:8])})")
                continue
            actions.append(("select", f, opt))
        elif f["role"] == "combobox":
            actions.append(("combo", f, ans))
        elif re.search(r"pick (a )?date|mm/dd|dd/mm|date", f.get("placeholder") or "", re.I) or f["type"] == "date":
            d = _as_date(ans, f["type"] == "date")
            if d:
                actions.append(("date", f, d))
            elif f["required"]:
                unknown.append(label)
        else:
            actions.append(("fill", f, ans))
    for (typ, _name), opts in groups.items():
        q = clean_label(opts[0]["question"] or opts[0]["label"])
        req = any(o["required"] for o in opts)
        if any(o["checked"] for o in opts):
            handled.append(q)
            continue
        if typ == "checkbox" and len(opts) == 1:
            # Ashby keeps a hidden checkbox behind its Yes/No buttons (label "Yes No"): the buttons are clicked
            # instead, and ticking this one too flips the answer back off
            if re.fullmatch(r"(yes|no)(\s+(yes|no))+", clean_label(opts[0]["label"]).lower()):
                handled.append(q)
                continue
            # the agreement text can be the question or the checkbox's own label ("I certify...", "I consent...")
            ans = answer_for(q or opts[0]["label"], profile, bank)
            if not (ans and ans.lower() in ("yes", "true", "agree", "checked")) and opts[0]["label"]:
                ans = answer_for(opts[0]["label"], profile, bank) or ans
            if ans and ans.lower() in ("yes", "true", "agree", "checked"):
                actions.append(("check", opts[0], True))
            elif req:
                unknown.append(q or clean_label(opts[0]["label"]))
            continue
        # "Which offices would you be willing to work from / relocate to? Select all": you're always willing to
        # relocate, so every office is ticked (never a "none of these" / "not willing" option)
        if typ == "checkbox" and len(opts) > 1 and RELOC_MULTI.search(q):
            picks = [o for o in opts if not re.search(r"\bnone\b|not willing|\bno\b|prefer not|other", clean_label(o["label"]), re.I)]
            if picks:
                actions += [("check", o, True) for o in picks]
                continue
        # "Which languages / frameworks have you used?" (check all that apply): tick every option your resume backs up
        if typ == "checkbox" and SKILLS_Q.search(q) and not re.search(r"speak|spoken|fluent", q, re.I):
            picks = [o for o in opts if _resume_backs(clean_label(o["label"]))]
            if picks:
                actions += [("check", o, True) for o in picks]
                continue
        ans = None if (EEO.search(q) and not any(re.search(a["match"], q, re.I) for a in bank)) else answer_for(q, profile, bank)
        hit = None
        if ans:
            hit = next((o for o in opts if clean_label(o["label"]).lower() == ans.lower()), None) or \
                  next((o for o in opts if clean_label(o["label"]).lower().startswith(ans.lower())), None)
            if not hit:
                ro = race_option(q, ans, [clean_label(o["label"]) for o in opts])
                hit = next((o for o in opts if clean_label(o["label"]) == ro), None) if ro else None
            if not hit:   # heard-about ("GitHub", "Job board") and N/A answers; your school's other exact spellings
                ao = alt_option(q, ans, [clean_label(o["label"]) for o in opts]) or school_option(q, ans, [clean_label(o["label"]) for o in opts])
                hit = next((o for o in opts if clean_label(o["label"]) == ao), None) if ao else None
            if not hit:   # "Company website" -> "Base Power Company website", only when exactly one option contains it
                inside = [o for o in opts if ans.lower() in clean_label(o["label"]).lower()]
                hit = inside[0] if len(inside) == 1 else None
        if hit:
            actions.append(("check", hit, True))
        elif req:
            unknown.append(f"{q} (options: {', '.join(clean_label(o['label']) for o in opts[:8])})")
    # button-style choices
    for grp in col.get("groups", []):
        q = clean_label(grp["label"])
        if grp.get("chosen"):
            handled.append(q); continue
        ans = None if (EEO.search(q) and not any(re.search(a["match"], q, re.I) for a in bank)) else answer_for(q, profile, bank)
        opt = next((o for o in grp["options"] if ans and o.strip().lower() == ans.lower()), None) or               next((o for o in grp["options"] if ans and o.strip().lower().startswith(ans.lower())), None)
        if opt:
            actions.append(("button", {"g": grp["g"], "j": grp["options"].index(opt), "label": q, "question": q, "i": -1}, opt))
        elif grp["required"]:
            unknown.append(f"{q} (options: {', '.join(grp['options'])})")
    # safety net: every label marked required must be accounted for
    covered = [_norm(clean_label(x)) for _k, f, _v in actions for x in (f.get("label", ""), f.get("question", "")) if x] +               [_norm(h) for h in handled] + [_norm(u.split(" (options:")[0]) for u in unknown]
    has_file = uploaded or any(a[0] == "file" for a in actions)
    for r in col.get("required", []):
        rn = _norm(clean_label(r))
        if has_file and re.search(r"\b(resume|cv)\b", rn) and "cover" not in rn:
            continue
        same = lambda a, b: a == b or (a.startswith(b) and len(a) - len(b) <= 3) or (b.startswith(a) and len(b) - len(a) <= 3)
        if rn and not any(c and same(rn, c) for c in covered):
            unknown.append(clean_label(r))
            covered.append(rn)
    return actions, list(dict.fromkeys(u for u in unknown if u))


class _FormAnswer(BaseModel):
    question: str
    answer: str | None
    source: str | None


class _FormAnswers(BaseModel):
    answers: list[_FormAnswer]


FORM_RULES = """You fill job application questions for a candidate using ONLY the facts provided.
For each question in the user message return an answer or null.
- Answer when a provided fact supports it; set "source" to the fact you used (e.g. "profile.graduation",
  "saved answers", "previous answer", "resume").
- PREVIOUS ANSWERS are answers the candidate already gave on other applications. When one answers the same or a
  near-identical question, reuse it (for a company-specific one, swap in this company and role). Source "previous answer".
- Logistics follow from the facts: the candidate is a student graduating at profile.graduation, available as in the
  saved answers, and is ALWAYS willing to relocate (answer Yes to any relocation question; when asked which office or
  location, prefer one in Texas (Austin, then Dallas), then Remote, else the first option listed).
- Yes/no questions about having used, worked with or being familiar with a technology, tool, language or platform
  ("Have you used Swift?", "Do you have experience with Kubernetes?"): ALWAYS answer Yes (the candidate's rule).
  Source "candidate rule".
- If options are listed, the answer must be exactly one of the options.
- Return null for demographics, legal attestations, consent / acknowledgement checkboxes, and anything about past
  employers, relatives, criminal history or outside businesses that the facts don't cover. Never guess those.
- Short answers under 80 characters, except written answers (below).
Return JSON only."""

DRAFT_RULES = """
WRITTEN ANSWERS (the candidate opted in): free-text questions such as "Why do you want to work here?", "Why this
role?", "Tell us about a project", "What interests you about us?", "Type your response", a cover letter box, or any
question that needs a sentence or more: write the answer in first person, plain and specific, built from the RESUME
and the JOB DESCRIPTION (and PREVIOUS ANSWERS to similar questions, adapted to this company). 40 to 120 words; a cover
letter is 120 to 200 words in 2 or 3 short paragraphs, signed with the candidate's name. Never invent experience,
numbers, tools or feelings about the company that the job description doesn't support. No em dashes.
Set source to "resume+jd"."""


def drafts_allowed() -> bool:
    from .answer_sheet import load
    return str(load().get("drafts", "")).startswith("Claude drafts")


def llm_answers(questions: list[str], profile: dict, bank: list[dict], job: dict) -> list[dict]:
    """Answers for the leftover questions: remembered answers first, then the main model (grounded in the profile,
    saved answers, resume, job description and earlier answers to similar questions). Every answer used is
    remembered for future applications. Returns extra answer-bank entries."""
    from . import llm, memory
    from .tailor import base_resume_text
    qs = [q for q in questions if q and len(q) <= 600 and not EEO.search(q)]
    extra, ask = [], []
    for q in qs:   # the same generic question answered on an earlier application: reuse it, no Claude call
        prev = memory.reuse(q, job.get("company", ""))
        opts = re.search(r"\(options: (.*)\)$", q)
        if prev and (not opts or prev.lower() in [o.strip().lower() for o in opts.group(1).split(",")]):
            extra.append({"match": "^" + re.escape(clean_label(q.split(" (options:")[0])[:120]), "answer": prev})
            db.log("form", f"reused earlier answer: {q[:90]} -> {prev[:60]}", job["id"])
        else:
            ask.append(q)
    if not ask or not llm.has_claude() or llm.spend()["over"]:
        return extra
    try:
        resume = base_resume_text(job.get("kind", "newgrad"))
    except FileNotFoundError:
        resume = ""
    try:
        from .tailor import experience_notes
        notes = experience_notes()
    except Exception:
        notes = ""
    facts = ("PROFILE (settings.yaml):\n" + yaml.safe_dump(profile, sort_keys=False) +
             "\nSAVED ANSWERS:\n" + yaml.safe_dump(bank, sort_keys=False) + "\nRESUME:\n" + resume[:6000] +
             ("\n\nMORE TRUE FACTS (experience notes):\n" + notes[:5000] if notes else ""))
    prev = memory.similar(ask)
    if prev:
        facts += "\n\nPREVIOUS ANSWERS (from the candidate's other applications):\n" + yaml.safe_dump(prev, sort_keys=False, allow_unicode=True)
    drafting = drafts_allowed()
    if drafting:
        facts += "\n\nJOB DESCRIPTION:\n" + ((db.get_job(job["id"], full=False) or {}).get("description") or "")[:6000]
    user = f"Job: {job['title']} at {job['company']}\nQuestions:\n" + "\n".join(f"- {q}" for q in ask)
    try:
        out = llm.parse("form", "main", llm.system_blocks(FORM_RULES + (DRAFT_RULES if drafting else ""), facts), user,
                        _FormAnswers, job_id=job["id"], max_tokens=3000 if drafting else None)
    except Exception as e:
        db.log("form", f"form-answer call failed: {e}", job["id"], ok=False)
        return extra
    for a in out.answers:
        written = drafting and a.source == "resume+jd"
        if not a.answer or not a.source or len(a.answer) > (1600 if written else 120):
            continue
        q = a.question.split(" (options:")[0].strip()
        opts = re.search(r"\(options: (.*)\)$", a.question)
        if opts and a.answer.lower() not in [o.strip().lower() for o in opts.group(1).split(",")]:
            continue
        extra.append({"match": "^" + re.escape(clean_label(q)[:120]), "answer": a.answer})
        db.log("form", f"answered from {a.source}: {q[:90]} -> {a.answer[:80]}", job["id"])
        try:
            memory.remember(q, a.answer, f"claude ({a.source})", job)
        except Exception as e:
            db.log("form", f"couldn't remember an answer: {e}", job["id"], ok=False)
    return extra


async def _captcha_visible(page) -> bool:
    for sel in ["iframe[src*='recaptcha'][title*='challenge']", "iframe[src*='hcaptcha']", "iframe[title*='challenge']",
                "#challenge-form", "iframe[src*='turnstile']"]:
        loc = page.locator(sel)
        try:
            if await loc.count() and await loc.first.is_visible():
                return True
        except Exception:
            pass
    return False


LOCATION_SUGGESTIONS = '.dropdown-location:visible, .dropdown-results div:visible, [role="option"]:visible, .pac-item:visible'


async def _fill_location(page, el, val: str) -> bool:
    """Location autocompletes (Lever, Google Places) only accept a picked suggestion: type the city, then click the
    suggestion that also names the state. Plain text stays when no suggestion list appears."""
    city, _, rest = val.partition(",")
    state = rest.strip()
    states = {"TX": "texas", "CA": "california", "KY": "kentucky", "IL": "illinois"}
    want = [state.lower(), states.get(state.upper(), "")] if state else []
    await el.click(); await el.fill("")
    await el.type(city.strip(), delay=60)
    await page.wait_for_timeout(1800)
    sug = page.locator(LOCATION_SUGGESTIONS)
    n = min(await sug.count(), 15)
    if not n:
        await el.fill(val); return True
    pick = None
    for k in range(n):
        t = (await sug.nth(k).inner_text()).strip().lower()
        if t.startswith(city.strip().lower()) and (not want or any(w and w in t for w in want)):
            pick = k; break
    if pick is None:
        await el.fill(""); await page.keyboard.press("Escape")
        return False
    await sug.nth(pick).click(); await page.wait_for_timeout(500)
    return True


async def _do(page, kind: str, f: dict, val) -> bool:
    el = page.locator(f'[data-jb="{f["i"]}"]')
    if kind == "file":
        await el.set_input_files(val); return True
    if kind == "fill":
        if re.search(r"location|\bcity\b", f'{f.get("label", "")} {f.get("name", "")}', re.I):
            return await _fill_location(page, el, str(val))
        await el.fill(str(val)); return True
    if kind == "select":
        await el.select_option(label=val); return True
    if kind == "check":
        try:
            await el.check(timeout=3000)
        except Exception:
            await el.evaluate("e => { e.click(); }")  # custom-styled inputs hide the real control
        return True
    if kind == "button":   # styled Yes/No choice: click the matching (non-submit) button
        await page.locator(f'[data-jbg="{f["g"]}:{f["j"]}"]').click(); return True
    if kind == "date":    # date pickers: type the date, close the calendar popup
        await el.click(); await el.fill(str(val)); await page.keyboard.press("Escape"); await page.wait_for_timeout(300)
        return bool(await el.input_value())
    if kind == "combo" and re.search(r"location|\bcity\b", f'{f.get("label", "")} {f.get("name", "")}', re.I):
        return await _fill_location(page, el, str(val))
    if kind == "combo" and AUTH_Q.search(f.get("label", "")) and str(val).lower() == "yes" and is_citizen():
        for term in ("citizen", "permanent resident"):   # sentence-style options: search, then pick the citizen one
            await el.click(); await el.fill(""); await el.fill(term); await page.wait_for_timeout(1000)
            opts = page.locator('[role="option"]:visible')
            texts = [(await opts.nth(k).inner_text()).strip() for k in range(min(await opts.count(), 30))]
            pick = auth_option(f.get("label", ""), texts)
            if pick:
                await opts.nth(texts.index(pick)).click(); return True
        await el.fill(""); await page.keyboard.press("Escape")
        # fall through: maybe it really is a plain Yes/No list
    if kind == "combo" and re.search(r"^(school|university|college|institution)( name)?$|which (school|university)", clean_label(f.get("label", "")), re.I):
        # ONLY the exact school (profile.school or one of profile.school_aliases; a leading "The", punctuation and
        # a "(ABBR)" suffix are fine). Never a look-alike campus with a similar name.
        # No exact option in the list -> leave it for Needs me rather than pick something close.
        for term in (val, *_profile().get("school_search_terms", [])):
            await el.click(); await el.fill(""); await el.fill(term); await page.wait_for_timeout(1300)
            opts = page.locator('[role="option"]:visible')
            for k in range(min(await opts.count(), 40)):
                t = (await opts.nth(k).inner_text()).strip()
                if school_ok(t, val):
                    await opts.nth(k).click(); return True
        await el.fill(""); await page.keyboard.press("Escape")
        return False
    if kind == "combo":   # React select: type then CLICK a matching option (never Enter)
        tries = [str(val)] + (race_fallback() if RACE_Q.search(f.get("label", "") or "") else []) \
                + alt_terms(clean_label(f.get("label", "")), str(val))
        for v in tries:
            await el.click(); await el.fill(""); await el.fill(v); await page.wait_for_timeout(1500 if len(v) > 12 else 800)
            opts = page.locator('[role="option"]:visible')
            for k in range(min(await opts.count(), 40)):
                t = (await opts.nth(k).inner_text()).strip().lower()
                if t.startswith(v.lower()) or v.lower() in t:
                    await opts.nth(k).click(); return True
        await el.fill(""); await page.keyboard.press("Escape")
        return False
    return False


RACE_Q = re.compile(r"\brace\b|racial|ethnicit|identify your race", re.I)
def _profile() -> dict:
    return settings().get("profile", {}) or {}


def race_fallback() -> list[str]:
    """profile.race_fallback: options to pick when a form doesn't offer your exact answer (empty = Needs me)."""
    return [str(x) for x in _profile().get("race_fallback", []) or []]


def race_option(question: str, ans: str, options: list[str]) -> str | None:
    """Your saved answer if a form offers it (prefix match, e.g. answer 'X' picks 'X (Not Hispanic or Latino)'),
    else the first profile.race_fallback option the form offers."""
    a = (ans or "").strip().lower()
    if not RACE_Q.search(question or "") or not a:
        return None
    low = [(o, o.strip().lower()) for o in options]
    for want in (a, *(x.lower() for x in race_fallback())):
        for o, l in low:
            if l.startswith(want):
                return o
    return None


# "How did you hear about this job?": answered with where the autopilot really found the posting
HEARD_Q = re.compile(r"how did you (hear|learn|find out) about|where did you (hear|find|see|learn)|source of (application|referral)|"
                     r"how did you (find|discover|come across)|referral source|^\W*(application |job )?source\W*$", re.I)
SOURCE_HEARD = {   # job.source -> (typed answer, dropdown options to look for, best first)
    "simplify": ("Simplify (GitHub job list)", ["simplify", "github", "job board", "online job", "internet", "online", "website", "other"]),
    "speedyapply": ("GitHub job list (SpeedyApply)", ["github", "job board", "online job", "internet", "online", "website", "other"]),
    "vanshb03": ("GitHub job list", ["github", "job board", "online job", "internet", "online", "website", "other"]),
    "google": ("Google Jobs", ["google", "job board", "online job", "internet search", "search engine", "internet", "online", "other"]),
    "linkedin": ("LinkedIn", ["linkedin", "social media", "job board", "online", "other"]),
    "handshake": ("Handshake", ["handshake", "university", "career", "school", "college", "job board", "other"]),
}
SALARY_Q = re.compile(r"salary|compensation|pay\b|hourly|wage|rate of pay", re.I)
NA_TERMS = ["n/a", "not applicable"]
NA_SALARY_TERMS = NA_TERMS + ["negotiable", "open", "flexible", "prefer not", "discuss", "no preference"]


def alt_terms(question: str, ans: str) -> list[str]:
    """Option words to look for when the answer text itself isn't in a dropdown (heard-about and N/A answers)."""
    a = (ans or "").strip().lower()
    if HEARD_Q.search(question or ""):
        for text, prefs in SOURCE_HEARD.values():
            if a == text.lower():
                return prefs
    if a in ("n/a", "na"):
        return NA_SALARY_TERMS if SALARY_Q.search(question or "") else NA_TERMS
    return []


def alt_option(question: str, ans: str, options: list[str]) -> str | None:
    for term in alt_terms(question, ans):
        for o in options:
            if re.search(r"(?<![a-z])" + re.escape(term), o.strip().lower()):
                return o
    return None


def profile_for_job(job: dict) -> tuple[dict, list[dict]]:
    """Your profile and answer bank for this job. profile.location_overrides swaps the location for jobs in certain
    areas (profile.location_overrides), including saved answers that hold your usual location."""
    profile = dict(settings().get("profile", {}))
    bank = [a for a in load_answers() if a.get("kind") in (None, job.get("kind"))]
    usual = {_school_key(x) for x in (profile.get("location", ""), f"{profile.get('city', '')} {profile.get('state', '')}",
                                      f"{profile.get('city', '')}, {profile.get('state', '')}") if x.strip(", ")}
    for o in profile.get("location_overrides") or []:
        try:
            hit = re.search(o.get("match", "$^"), job.get("location") or "", re.I)
        except re.error:
            hit = None
        if hit:
            for k in ("location", "city", "state"):
                if o.get(k):
                    profile[k] = o[k]
            bank = [{**a, "answer": profile["location"]} if _school_key(str(a.get("answer", ""))) in usual else a for a in bank]
            break
    heard = SOURCE_HEARD.get((job.get("source") or "").lower())
    if heard:   # where you found this posting beats the one-size "How did you hear about us?" answer
        bank = [{"match": HEARD_Q.pattern, "answer": heard[0]}] + bank
    return profile, bank


def _school_key(s: str) -> str:
    """'The University of Example.' -> 'university of example' (for exact matching)."""
    s = re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower())
    s = re.sub(r"^\s*the\s+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def school_aliases() -> set[str]:
    """profile.school_aliases: other exact spellings forms use for your school (e.g. an abbreviation)."""
    return {_school_key(str(x)) for x in _profile().get("school_aliases", []) or []}


SCHOOL_Q = re.compile(r"^(school|university|college|institution)( name)?$|which (school|university)|school.*(attend|enrolled)", re.I)


def school_option(question: str, ans: str, options: list[str]) -> str | None:
    if not SCHOOL_Q.search(clean_label(question or "")):
        return None
    return next((o for o in options if school_ok(o, ans)), None)


def school_ok(option: str, school: str) -> bool:
    """True only for your exact school: its name or a profile.school_aliases spelling, optionally followed by
    another of them in parentheses ('Name (ABBR)'). Never a look-alike campus."""
    ok = {_school_key(school)} | school_aliases()
    if _school_key(option) in ok:
        return True
    m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", option or "")
    return bool(m) and _school_key(m.group(1)) in ok and _school_key(m.group(2)) in ok


async def _close_old_reviews(url: str) -> None:
    """Refilling a job in review mode replaces its earlier review tab instead of stacking a second one."""
    try:
        ctx = await browser.W.headed_ctx()
        key = url.split("?")[0].rstrip("/").removesuffix("/application").removesuffix("/apply")
        gh = re.search(r"[?&]gh_jid=(\d+)", url)
        if gh:   # career-site embeds: the review tab is on the Greenhouse form, matched by the job ID
            key = None
        for p in list(ctx.pages):
            if (key and p.url.split("?")[0].rstrip("/").startswith(key)) or (gh and f"token={gh.group(1)}" in p.url):
                await p.close()
    except Exception:
        pass


EMBED_RE = re.compile(r"greenhouse\.io/.*(embed/job_app|/jobs/\d)|jobs\.lever\.co/[^/]+/[0-9a-f-]{36}|jobs\.ashbyhq\.com/", re.I)


async def _embedded_form_url(page, job_url: str) -> str | None:
    """URL of an ATS application form embedded in an iframe on this page, if the top page has no form of its own."""
    if EMBED_RE.search(page.url):
        return None   # already on the ATS itself
    for _ in range(10):   # embeds often load a few seconds after the page
        for f in page.frames[1:]:
            if EMBED_RE.search(f.url or ""):
                return f.url
        if await page.locator("input:not([type=hidden]):visible, textarea:visible").count() > 2:
            return None   # the page has its own form
        await page.wait_for_timeout(800)
    gh = re.search(r"[?&]gh_jid=(\d+)", job_url)
    if gh:   # Greenhouse embed that never loaded: its hosted form works from the job ID alone
        return f"https://boards.greenhouse.io/embed/job_app?token={gh.group(1)}"
    return None


async def _run(job: dict, resume: str, dry_run: bool, keep_open: bool = False, partial: bool = False) -> dict:
    """partial=True ("Open to finish myself" in Needs me): fill everything the bot can answer, leave the rest empty,
    keep the form open for you, and never submit."""
    if partial:
        dry_run, keep_open = True, True
    if keep_open:
        await _close_old_reviews(job["url"])
    profile, bank = profile_for_job(job)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = re.sub(r"[^A-Za-z0-9]+", "_", f"{job['company']}_{job['title']}")[:60]
    page = await browser.headed_page(job["url"])
    page.set_default_timeout(8000)   # a stuck control should fail fast, not hang the autopilot
    try:
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        for sel in ["a:has-text('Apply for this job')", "a:has-text('Apply now')", "a.postings-btn:has-text('Apply')",
                    "a[href$='/application']", "button:has-text('Apply for this Job')", "[role=tab]:has-text('Application')"]:
            loc = page.locator(sel).first
            try:
                if await loc.count() and await loc.is_visible():
                    await loc.click(); await page.wait_for_timeout(2000); break
            except Exception:
                pass
        if re.search(r"/login|signin|sign-in|/auth", page.url, re.I):
            return {"status": "needs", "reason": "login wall", "questions": [f"Sign in required at {page.url}"]}
        # company career sites that embed the ATS form in an iframe (pinterestcareers.com/jobs?gh_jid=...): the bot
        # reads only the top page, so open the embedded form itself
        emb = await _embedded_form_url(page, job["url"])
        if emb and emb != page.url:
            await page.goto(emb, wait_until="domcontentloaded", timeout=60000)
            try:
                await page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
        try:
            await page.wait_for_selector("input:not([type=hidden]), textarea", timeout=15000)
        except Exception:
            # the page couldn't be parsed at all: keep a screenshot and count it as a vision fallback
            shot = SHOTS / f"{stamp}_{base}_unparsed.png"
            await page.screenshot(path=str(shot), full_page=True)
            return {"status": "needs", "reason": "no application form found (vision_fallback)", "questions": [],
                    "screenshot": shot.name, "vision_fallback": True}
        await page.wait_for_timeout(800)
        col = await page.evaluate(COLLECT_JS)
        # 1) match fields in code (labels, names, placeholders, aria-labels) against profile + answers bank
        actions, unknown = plan_form(col, profile, bank, resume)
        # 2) only the leftover questions go to the main model, as text, and only grounded answers are kept
        if unknown:
            extra = await asyncio.to_thread(llm_answers, [u for u in unknown if "Resume upload" not in u], profile, bank, job)
            if extra:
                bank = bank + extra
                actions, unknown = plan_form(col, profile, bank, resume)
        if not any(a[0] == "file" for a in actions):
            unknown.append("Resume upload field not found")
        left = list(unknown)   # partial mode: what you'll answer yourself in the open form
        if unknown and not partial:
            return {"status": "needs", "reason": "unanswered required questions", "questions": unknown}
        # 1) upload the resume first: some ATSs re-render the whole form after a resume upload
        for kind, f, val in [a for a in actions if a[0] == "file"]:
            await _do(page, kind, f, val)
        try:
            await page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        await page.wait_for_timeout(2500)
        # 2) re-scan and re-plan against the settled form, then fill everything else
        col = await page.evaluate(COLLECT_JS)
        actions2, unknown2 = plan_form(col, profile, bank, resume, uploaded=True)
        if unknown2 and not partial:
            return {"status": "needs", "reason": "unanswered required questions", "questions": unknown2}
        left = list(dict.fromkeys(unknown2 or [])) if partial else left
        failed = []
        for kind, f, val in [a for a in actions2 if a[0] != "file"]:
            try:
                if not await _do(page, kind, f, val):
                    failed.append(clean_label(f.get("question") or f.get("label") or ""))
            except Exception as ex:
                failed.append(clean_label(f.get("question") or f.get("label") or "") + f" ({type(ex).__name__})")
        actions = actions2 if actions2 else actions
        # questions that only appear after an earlier answer (Greenhouse: "Please identify your race" shows up once
        # "Are you Hispanic/Latino?" is answered): re-read the form and fill what's new, up to two more passes
        done = {clean_label(f.get("question") or f.get("label") or "") for _k, f, _v in actions2}
        for _ in range(2):
            await page.wait_for_timeout(700)
            col3 = await page.evaluate(COLLECT_JS)
            more, _u = plan_form(col3, profile, bank, resume, uploaded=True)
            new = [a for a in more if a[0] != "file" and clean_label(a[1].get("question") or a[1].get("label") or "") not in done]
            if not new:
                break
            for kind, f, val in new:
                try:
                    if not await _do(page, kind, f, val) and f.get("required"):
                        failed.append(clean_label(f.get("question") or f.get("label") or ""))
                except Exception as ex:
                    if f.get("required"):
                        failed.append(clean_label(f.get("question") or f.get("label") or "") + f" ({type(ex).__name__})")
                done.add(clean_label(f.get("question") or f.get("label") or ""))
        req_failed = [x for x in failed if x]
        # re-check: every required text/select field now has a value
        after = (await page.evaluate(COLLECT_JS))["fields"]
        empty = [clean_label(f["label"]) for f in after if f["required"] and f["type"] not in ("radio", "checkbox", "file") and not f["value"] and f["role"] != "combobox"]
        if partial:
            return {"status": "open_partial", "filled": len(actions), "questions": list(dict.fromkeys(left + empty + req_failed))}
        if empty or req_failed:
            return {"status": "needs", "reason": "could not fill some fields", "questions": list(dict.fromkeys(empty + req_failed))}
        shot = SHOTS / f"{stamp}_{base}_filled.png"
        await page.screenshot(path=str(shot), full_page=True)
        if dry_run:
            return {"status": "dry_run", "screenshot": shot.name, "filled": len(actions)}
        if await _captcha_visible(page):
            return {"status": "needs", "reason": "captcha", "questions": ["A captcha is showing. Finish it and submit yourself."], "screenshot": shot.name}
        btn = None
        # by text first: some ATSs use bare <button>s (implicitly type=submit) for Yes/No choices
        for sel in ["button:has-text('Submit application'):visible", "button:has-text('Submit Application'):visible",
                    "button:has-text('Submit'):visible", "button[type='submit']:visible", "input[type=submit]:visible"]:
            loc = page.locator(sel).last
            if await loc.count():
                btn = loc; break
        if not btn:
            return {"status": "needs", "reason": "submit button not found", "questions": [], "screenshot": shot.name}
        await btn.click()
        ok = False
        for _ in range(30):
            await page.wait_for_timeout(1000)
            if await _captcha_visible(page):
                return {"status": "needs", "reason": "captcha after submit", "questions": ["A captcha appeared after Submit. Finish it in the bot browser."]}
            body = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 5000) : ''")
            if CONFIRM.search(body):
                ok = True; break
        cshot = SHOTS / f"{stamp}_{base}_{'confirmed' if ok else 'after_submit'}.png"
        await page.screenshot(path=str(cshot), full_page=True)
        if not ok:
            return {"status": "needs", "reason": "no confirmation page detected", "questions": ["Check whether this application went through."], "screenshot": cshot.name}
        return {"status": "submitted", "screenshot": cshot.name, "filled": len(actions)}
    finally:
        try:
            if keep_open:   # "review" mode: leave the filled form open in the bot browser for you to check and submit
                await page.bring_to_front()
                _start_code_watch(page, job)   # types in an emailed verification code if the site asks for one
            else:
                await page.close()
        except Exception:
            pass


# ---------------- emailed verification codes ----------------
# Some sites (Greenhouse's "security code" step) email a one-time code after you press Submit and want it typed in
# before they accept the application. While a filled form is open for you, this watches the page; when a code box
# appears it reads the code from your Gmail (read-only) and types it in. It never presses Submit: you do.

CODE_FIELDS_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const CODE = /security code|verification code|confirmation code|one[- ]time|passcode|\botp\b|enter (the |your )?code|code (was )?sent|code we (sent|emailed)/i;
  const around = el => {
    let t = [el.getAttribute('aria-label'), el.placeholder, el.name, el.id, el.getAttribute('autocomplete')].join(' ');
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t += ' ' + l.innerText; }
    let p = el.parentElement;
    for (let k = 0; p && k < 4; k++, p = p.parentElement) t += ' ' + (p.innerText || '').slice(0, 300);
    return t;
  };
  const inputs = [...document.querySelectorAll('input')].filter(el =>
    vis(el) && !el.disabled && !el.readOnly && ['text', 'tel', 'number', ''].includes((el.type || '').toLowerCase()));
  const boxes = inputs.filter(el => el.maxLength === 1);
  if (boxes.length >= 4 && CODE.test(around(boxes[0]))) {
    boxes.forEach((el, i) => el.setAttribute('data-jobbot-code', String(i)));
    return { kind: 'boxes', n: boxes.length, empty: boxes.every(b => !b.value) };
  }
  const one = inputs.find(el => el.getAttribute('autocomplete') === 'one-time-code' || CODE.test(around(el)) && (el.maxLength < 0 || el.maxLength >= 4) && !/e-?mail|phone|name|zip|postal/i.test(el.name + ' ' + el.id + ' ' + el.placeholder));
  if (one) { one.setAttribute('data-jobbot-code', '0'); return { kind: 'one', n: 1, empty: !one.value }; }
  return null;
}
"""

_code_watchers: set = set()   # keeps the watcher tasks alive


def _code_hints(job: dict) -> list[str]:
    company = re.sub(r",?\s*\b(inc|llc|ltd|corp|corporation|co|company|technologies|labs)\b\.?", "", job.get("company") or "", flags=re.I).strip()
    return [h for h in (company.lower(), detect_ats(job.get("url") or "")) if h and h != "generic"]


async def _watch_for_code(page, job: dict, minutes: int = 30) -> None:
    """Runs on the browser thread while a filled form stays open for you. Fills an emailed code once it arrives."""
    from . import mailer
    if not mailer.TOKEN.exists():
        return
    hints, filled, deadline = _code_hints(job), set(), time.time() + minutes * 60
    while time.time() < deadline and not page.is_closed():
        try:
            box = await page.evaluate(CODE_FIELDS_JS)
        except Exception:
            box = None              # navigating between steps
        if box and box.get("empty"):
            seen_at = time.time()
            db.add_event(job["id"], "a verification-code box appeared; waiting for the code in Gmail")
            code = None
            while code is None and time.time() < seen_at + 180 and not page.is_closed():
                try:            # codes are usually emailed the moment you press Submit, just before the box shows
                    code = await asyncio.to_thread(mailer.find_code, seen_at - 300, hints)
                except Exception as e:
                    db.add_event(job["id"], f"couldn't read Gmail for the code: {e}")
                    return
                if code in filled:
                    code = None
                if code is None:
                    await asyncio.sleep(5)
            if code is None:
                db.add_needs(job["id"], "code", f"Enter the emailed code: {job['company']}",
                             "The application asked for a code sent to your email and none arrived in 3 minutes. "
                             "Check your inbox (and spam) and type it into the open form.", [])
                return
            try:
                if box["kind"] == "boxes":
                    for i, ch in enumerate(code[: box["n"]]):
                        await page.locator(f'[data-jobbot-code="{i}"]').fill(ch)
                else:
                    await page.locator('[data-jobbot-code="0"]').fill(code)
                filled.add(code)
                db.add_event(job["id"], "typed the emailed verification code into the form. Press Submit yourself.")
                from .notify import notify
                notify("Code entered", f"{job['company']}: the emailed code is in the form. Press Submit to finish.")
            except Exception as e:
                db.add_event(job["id"], f"found the emailed code but couldn't type it in: {e}")
                return
        await asyncio.sleep(2)


def _start_code_watch(page, job: dict) -> None:
    t = asyncio.get_running_loop().create_task(_watch_for_code(page, job))
    _code_watchers.add(t)
    t.add_done_callback(_code_watchers.discard)


async def auto_apply(job_id: str, dry_run: bool | None = None, keep_open: bool = False, partial: bool = False) -> dict:
    dry_run = (env("DRY_RUN", "true").lower() != "false") if dry_run is None else dry_run
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    ats = detect_ats(job["url"])
    key = submission_key(job)
    # the same posting listed twice ("Junior" vs "Jr", different link formats): never submit it a second time
    pk = db.posting_key(job["url"])
    if db.rows("SELECT 1 FROM submissions s JOIN jobs j ON j.id = s.job_id WHERE s.dry_run = 0 AND j.posting_key = ? AND j.id <> ?",
               (pk, job_id)):
        db.update_job(job_id, auto_state="duplicate")
        return {"status": "skipped", "reason": "already applied to this posting (listed twice)"}
    if db.rows("SELECT 1 FROM submissions WHERE key=? AND dry_run=0", (key,)):
        return {"status": "skipped", "reason": "already applied to this company + role"}
    allowed = settings().get("autopilot", {}).get("auto_submit_ats", ["greenhouse", "lever", "ashby"])
    if partial and ats not in allowed:   # Workday / iCIMS / other sites: open it and prefill the basics for you
        from .apply import prefill
        r = await prefill(job_id)
        return {"status": "open_partial", "filled": len(r.get("filled", [])), "questions": [], "ats": ats}
    if ats not in allowed:
        db.add_needs(job_id, "apply", f"Apply manually: {job['company']} - {job['title']}",
                     f"{ats} applications are not automated. Use Open & prefill.", [])
        db.update_job(job_id, auto_state="needs_me")
        db.log("apply", f"{ats} not automated, queued for you", job_id, job["url"], ok=False, dry_run=dry_run)
        return {"status": "needs", "reason": f"{ats} not automated"}
    from . import resume as resumes
    try:
        resume, resume_label = resumes.upload_copy(job)          # uploaded as First_Last_Resume.pdf
    except FileNotFoundError:
        return {"status": "needs", "reason": "no resume PDF", "questions": ["Add your base resume PDF to resumes/base/"]}
    res = await browser.run(lambda: _run(job, str(Path(resume).resolve()), dry_run or keep_open or partial, keep_open or partial, partial))
    st = res["status"]
    res["resume_used"] = resume_label
    if partial and st == "needs":   # stopped early (login wall, no form): still yours to finish in the open window
        res = {**res, "status": "open_partial"}
        st = "open_partial"
    if st == "open_partial":
        resumes.record(job_id, resume_label)
        db.add_event(job_id, f"opened for you to finish: filled {res.get('filled', 0)} fields, "
                             f"{len(res.get('questions') or [])} left for you. Nothing was submitted.")
        return res
    if st in ("submitted", "dry_run"):
        resumes.record(job_id, resume_label)
    shot = res.get("screenshot")
    if st == "submitted":
        db.execute("INSERT OR REPLACE INTO submissions (key, job_id, at, screenshot, dry_run) VALUES (?,?,?,?,0)",
                   (key, job_id, int(time.time()), shot))
        db.update_job(job_id, status="applied", applied_at=int(time.time()), auto_state="submitted")
        db.add_event(job_id, f"autopilot submitted application ({ats}) with {resume_label} resume, screenshot {shot}")
        db.log("apply", f"submitted application ({ats})", job_id, job["url"], shot)
    elif st == "dry_run":
        db.execute("INSERT OR REPLACE INTO submissions (key, job_id, at, screenshot, dry_run) VALUES (?,?,?,?,1)",
                   (key, job_id, int(time.time()), shot))
        db.update_job(job_id, auto_state="dry_run")
        db.add_event(job_id, f"autopilot DRY RUN: filled {res.get('filled')} fields, would submit ({ats}) with {resume_label} resume")
        db.log("apply", f"DRY RUN: would submit ({ats}), {res.get('filled')} fields filled", job_id, job["url"], shot, dry_run=True)
    elif st == "needs":
        db.update_job(job_id, auto_state="needs_me")
        db.add_needs(job_id, "apply", f"{job['company']} - {job['title']}: {res.get('reason')}",
                     job["url"], res.get("questions", []))
        db.add_event(job_id, f"autopilot needs you: {res.get('reason')}")
        db.log("apply", f"needs you: {res.get('reason')}", job_id, job["url"], shot, ok=False, dry_run=dry_run)
        if res.get("vision_fallback"):
            db.log("vision_fallback", f"could not parse the application page ({ats})", job_id, job["url"], shot, ok=False)
    return res
