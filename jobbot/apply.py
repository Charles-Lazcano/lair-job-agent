"""Open a posting in the headed bot browser, prefill what we can, upload the resume, and STOP.

This module contains NO code that clicks submit/apply/send buttons. You review and submit yourself.
"""
from __future__ import annotations

import re

from . import browser, db
from .config import TAILORED, settings
from .tailor import base_resume_path

ATS = [("greenhouse", r"greenhouse\.io|gh_jid="), ("lever", r"lever\.co"), ("ashby", r"ashbyhq\.com"),
       ("workday", r"myworkdayjobs\.com|workday"), ("icims", r"icims\.com")]


def detect_ats(url: str) -> str:
    for name, pat in ATS:
        if re.search(pat, url, re.I):
            return name
    return "generic"


def field_map(p: dict) -> list[tuple[str, str, str]]:
    """(regex over the field's LABEL, value). Specific first. Short-field patterns are anchored so a long
    question like 'What is your office location preference?' does not match 'location'."""
    full = f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()
    legal = p.get("legal_name") or " ".join(x for x in (p.get("first_name"), p.get("middle_name"), p.get("last_name")) if x)
    month = {"01": "January", "02": "February", "03": "March", "04": "April", "05": "May", "06": "June",
             "07": "July", "08": "August", "09": "September", "10": "October", "11": "November",
             "12": "December"}.get(str(p.get("graduation_month", "")).zfill(2), "")
    rows = [
        ("first name", r"^\W*(legal )?first.?name|given.?name|^fname", p.get("first_name")),
        ("middle initial", r"^\W*middle.?initial|^\W*m\.?i\.?\W*$", (p.get("middle_name") or "")[:1]),
        ("middle name", r"^\W*(legal )?middle.?name|^mname", p.get("middle_name")),
        ("last name", r"^\W*(legal )?last.?name|family.?name|surname|^lname", p.get("last_name")),
        ("preferred name", r"^\W*preferred (first )?name", p.get("first_name")),
        ("legal name", r"^\W*(full )?legal (full )?name|^\W*name \(as it appears|^\W*(full )?name \(legal\)", legal),
        ("full name", r"^\W*(full |your )?name\W*$", full),
        ("email", r"^\W*e-?mail", p.get("email")),
        ("phone", r"^\W*(phone|mobile|telephone)", p.get("phone")),
        ("linkedin", r"linkedin", p.get("linkedin")),
        ("github", r"github", p.get("github")),
        ("website", r"^\W*(website|portfolio|personal (site|website|url)|other (url|website))|^\W*url\W*$", p.get("website")),
        ("country", r"^\W*(current )?country( ?(/|or) ?region)?( of (residence|citizenship))?\W*$", "United States"),
        ("city", r"^\W*city\W*$", p.get("city")),
        ("location", r"^\W*(current )?location( \(city\))?\W*$|^\W*location \(city", p.get("location")),
        ("school", r"^\W*(school|university|college|institution)( name)?\W*$", p.get("school")),
        ("major", r"^\W*(major|discipline|field of study)\W*$", p.get("major")),
        ("degree", r"^\W*degree( type| level)?\W*$", p.get("degree_level") or p.get("degree")),
        ("grad month", r"^\W*end date month|^\W*graduation month", month),
        ("grad year", r"^\W*end date year|^\W*graduation year", p.get("graduation_year")),
        ("graduation", r"^\W*(expected )?graduation( date)?\W*$|^\W*grad(uation)? date", p.get("graduation")),
    ]
    return [(name, pat, val) for name, pat, val in rows if val]


YES_NO = [
    (r"authori[sz]ed to work|legally (authorized|eligible)|eligible to work", "work_authorized"),
    (r"sponsor|^\W*visa\W*$|(require|need)s? (a |an )?(work )?visa|visa (status|required|needed)", "sponsorship"),
]


# Runs inside the page: collect every visible fillable control and a description of it.
COLLECT_JS = r"""
() => {
  const out = [];
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return (r.width > 0 || r.height > 0) && s.visibility !== 'hidden' && s.display !== 'none'; };
  const labelFor = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t += l.innerText + ' '; }
    const wrap = el.closest('label'); if (wrap) t += wrap.innerText + ' ';
    const by = el.getAttribute('aria-labelledby');
    if (by) by.split(/\s+/).forEach(i => { const n = document.getElementById(i); if (n) t += n.innerText + ' '; });
    if (!t.trim()) { // nearest preceding text block (Workday / Ashby style)
      const box = el.closest('[data-automation-id], .field, .application-question, .form-group, fieldset, div');
      if (box) { const l = box.querySelector('label, legend, .label, [class*=label]'); if (l) t += l.innerText; }
    }
    return t;
  };
  let i = 0;
  document.querySelectorAll('input, textarea, select').forEach(el => {
    const type = (el.type || '').toLowerCase();
    if (['hidden','submit','button','image','reset','password'].includes(type)) return;
    if (type !== 'file' && !vis(el)) return;
    el.setAttribute('data-jobbot', String(i));
    out.push({ i, tag: el.tagName.toLowerCase(), type, value: el.value || '',
      role: el.getAttribute('role') || '', label: labelFor(el).replace(/\s+/g, ' ').replace(/\*/g, '').trim().slice(0, 300),
      desc: [labelFor(el), el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
             el.getAttribute('data-automation-id')].filter(Boolean).join(' | ').slice(0, 300),
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text) : [] });
    i++;
  });
  return out;
}
"""


async def _prefill(url: str, resume: str, profile: dict, job: dict | None = None) -> dict:
    page = await browser.headed_page(url)
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    # Many ATS pages hide the form behind an "Apply" link (Lever, Greenhouse embeds). Following a
    # link is not submitting, but we only follow anchors, never <button type=submit>.
    for sel in ["a:has-text('Apply for this job')", "a:has-text('Apply now')", "a.postings-btn:has-text('Apply')"]:
        loc = page.locator(sel).first
        try:
            if await loc.count() and await loc.is_visible():
                await loc.click()
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                await page.wait_for_timeout(1500)
                break
        except Exception:
            pass

    try:
        await page.wait_for_selector("input:not([type=hidden]), textarea", timeout=15000)
        await page.wait_for_timeout(800)
    except Exception:
        pass
    fields = await page.evaluate(COLLECT_JS)
    fmap = field_map(profile)
    filled, uploaded = [], False

    async def pick_option(el, want: str, yes_no: bool) -> bool:
        """For React comboboxes: type, then CLICK a matching option. Never presses Enter (could submit)."""
        await el.click()
        await el.fill(want if not yes_no else "")
        await page.wait_for_timeout(1500 if len(want) > 12 else 800)
        opts = page.locator('[role="option"]:visible')
        n = await opts.count()
        for k in range(min(n, 40)):
            txt = (await opts.nth(k).inner_text()).strip().lower()
            if (txt.startswith(want.lower()) if yes_no else want.lower() in txt):
                await opts.nth(k).click()
                return True
        await el.fill("")            # leave nothing half-typed
        await page.keyboard.press("Escape")
        return False

    for f in fields:
        label = (f.get("label") or "").lower().strip()
        h = len(label) // 2
        if h and label[:h].strip() == label[h:].strip():
            label = label[:h].strip()
        desc = f["desc"].lower()
        key_text = label or desc
        el = page.locator(f'[data-jobbot="{f["i"]}"]')
        combo = f.get("role") == "combobox"
        try:
            if f["type"] == "file":
                if not uploaded and re.search(r"resume|cv", desc) and not re.search(r"cover", desc):
                    await el.set_input_files(resume)
                    uploaded = True
                    filled.append("resume")
                continue
            if f["type"] in ("checkbox", "radio"):
                continue  # left for you: too easy to tick the wrong consent box
            yn = next((k for pat, k in YES_NO if re.search(pat, key_text)), None)
            if yn:
                want = str(profile.get(yn, ""))
                if f["tag"] == "select":
                    opt = next((o for o in f["options"] if o.strip().lower().startswith(want.lower())), None)
                    if opt:
                        await el.select_option(label=opt)
                        filled.append(yn)
                elif combo:
                    if await pick_option(el, want, True):
                        filled.append(yn)
                continue  # never free-type into a yes/no question
            if f["value"]:
                continue  # never overwrite something already there
            for name, pat, val in fmap:
                if not re.search(pat, key_text):
                    continue
                if f["tag"] == "select":
                    opt = next((o for o in f["options"] if val.lower() in o.lower() or o.lower() in val.lower() and o.strip()), None)
                    if opt:
                        await el.select_option(label=opt)
                        filled.append(name)
                elif combo:
                    if await pick_option(el, val, False):
                        filled.append(name)
                else:
                    await el.fill(str(val))
                    filled.append(name)
                break
        except Exception:
            continue
    if not uploaded:  # fall back to the first file input on the page
        try:
            fi = page.locator("input[type=file]").first
            if await fi.count():
                await fi.set_input_files(resume)
                uploaded = True
                filled.append("resume upload (first file input)")
        except Exception:
            pass
    await page.bring_to_front()
    if job:   # types in an emailed verification code if the site asks for one after you press Submit
        from .submit import _start_code_watch
        _start_code_watch(page, job)
    return {"filled": filled, "uploaded": uploaded, "fields_seen": len(fields)}


async def prefill(job_id: str) -> dict:
    job = db.get_job(job_id, full=False)
    if not job:
        raise KeyError(job_id)
    from . import resume as resumes
    resume, resume_label = resumes.upload_copy(job)              # uploaded as First_Last_Resume.pdf
    resumes.record(job_id, resume_label)
    ats = detect_ats(job["url"])
    profile = settings().get("profile", {})
    res = await browser.run(lambda: _prefill(job["url"], str(resume.resolve()), profile, job))
    db.add_event(job_id, f"prefilled ({ats}) with {resume_label} resume: {len(res['filled'])} fields"
                         f"{', resume uploaded' if res['uploaded'] else ', no resume input found'}. Review + submit yourself.")
    return {"ok": True, "ats": ats, **res}
