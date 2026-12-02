"""Community job lists on GitHub: Simplify / vanshb03 listings.json files and speedyapply markdown tables."""
from __future__ import annotations

import hashlib
import re
import time

import httpx
from bs4 import BeautifulSoup

from ..filters import Filters

RAW = "https://raw.githubusercontent.com/"
SIMPLIFY_URL = RAW + "SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
SIMPLIFY_INTERN_URL = RAW + "SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json"
VANSH = {"newgrad": RAW + "vanshb03/New-Grad-2027/dev/.github/scripts/listings.json",
         "intern": RAW + "vanshb03/Summer2027-Internships/dev/.github/scripts/listings.json"}
SPEEDY = {
    "intern": RAW + "speedyapply/2027-SWE-College-Jobs/HEAD/README.md",
    "newgrad": RAW + "speedyapply/2027-SWE-College-Jobs/HEAD/NEW_GRAD_USA.md",
}
SPEEDY_AI = {   # AI/ML internships + new grad roles
    "intern": RAW + "speedyapply/2027-AI-College-Jobs/HEAD/README.md",
    "newgrad": RAW + "speedyapply/2027-AI-College-Jobs/HEAD/NEW_GRAD_USA.md",
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) jobbot/1.0"}


def _listings(url: str, source: str, prefix: str, default_kind: str, f: Filters, uncategorized: bool = False) -> list[dict]:
    """A Simplify-format listings.json. uncategorized=True: the list has no categories, so titles must match
    filters.include_titles (software / AI / ML / data roles) instead."""
    r = httpx.get(url, headers=UA, timeout=60, follow_redirects=True)
    r.raise_for_status()
    out = []
    for x in r.json():
        if not (x.get("active") and x.get("is_visible", True)):
            continue
        title, locs, cat = x.get("title") or "", x.get("locations") or [], x.get("category")
        if uncategorized:
            if not (f.include_ok(title) and f.title_ok(title) and f.location_ok(locs)):
                continue
        elif not f.keep(title, locs, cat):
            continue
        out.append({
            "id": f"{prefix}-{x['id']}", "source": source,
            "company": (x.get("company_name") or "").strip(), "title": title.strip(),
            "location": "; ".join(locs), "url": x.get("url"), "category": cat,
            "kind": f.kind(title, default_kind), "salary": None,
            "posted_at": x.get("date_posted"),
        })
    return out


def simplify(f: Filters) -> list[dict]:
    return _listings(SIMPLIFY_URL, "simplify", "s", "newgrad", f)


def simplify_interns(f: Filters) -> list[dict]:
    return _listings(SIMPLIFY_INTERN_URL, "simplify", "si", "intern", f)


def vansh(f: Filters) -> list[dict]:
    return [j for kind, url in VANSH.items() for j in _listings(url, "vanshb03", f"v{kind[0]}", kind, f, uncategorized=True)]


def _cell_text(cell: str) -> str:
    return BeautifulSoup(cell, "html.parser").get_text(" ", strip=True)


def _cell_href(cell: str) -> str | None:
    a = BeautifulSoup(cell, "html.parser").find("a", href=True)
    return a["href"] if a else None


def _age_to_unix(age: str) -> int | None:
    m = re.match(r"\s*(\d+)\s*([dhwmo]+)", age or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    secs = {"h": 3600, "d": 86400, "w": 604800, "mo": 2592000, "m": 2592000}.get(unit, 86400)
    return int(time.time()) - n * secs


def parse_speedy_md(md: str, default_kind: str, f: Filters) -> list[dict]:
    out, header, section = [], None, ""
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("### "):
            section, header = s[4:].strip(), None
            continue
        if not s.startswith("|"):
            header = None if not s else header
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            if "Company" in cells and "Position" in cells:
                header = [c.lower() for c in cells]
            continue
        if all(re.fullmatch(r":?-+:?", c) for c in cells if c):
            continue
        row = dict(zip(header, cells))
        company = _cell_text(row.get("company", ""))
        title = _cell_text(row.get("position", ""))
        url = _cell_href(row.get("posting", "")) or _cell_href(row.get("position", ""))
        loc_html = row.get("location", "")
        locs = [_cell_text(p) for p in re.split(r"<br\s*/?>|</?details>|<summary>.*?</summary>", loc_html) if _cell_text(p)]
        if not (company and title and url):
            continue
        if not f.keep(title, locs or [_cell_text(loc_html)]):
            continue
        hid = hashlib.sha1(f"{company}|{title}|{url}".encode()).hexdigest()[:16]
        salary = _cell_text(row["salary"]) if row.get("salary") else None
        out.append({
            "id": f"y-{hid}", "source": "speedyapply", "company": company, "title": title,
            "location": "; ".join(locs), "url": url, "category": section or None,
            "kind": f.kind(title, default_kind), "salary": salary or None,
            "posted_at": _age_to_unix(_cell_text(row.get("age", ""))),
        })
    return out


def speedyapply(f: Filters, lists: dict | None = None) -> list[dict]:
    out = []
    for kind, url in (lists or SPEEDY).items():
        r = httpx.get(url, headers=UA, timeout=60, follow_redirects=True)
        r.raise_for_status()
        out += parse_speedy_md(r.text, kind, f)  # both files are USA-only tables
    return out


def speedyapply_ai(f: Filters) -> list[dict]:
    jobs = speedyapply(f, SPEEDY_AI)
    for j in jobs:
        j["id"] = "ya-" + j["id"][2:]
        j["category"] = "AI/ML/Data"
    return jobs
