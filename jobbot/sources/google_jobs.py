"""Google Jobs via SerpAPI (only when SERPAPI_KEY is set)."""
from __future__ import annotations

import hashlib
import re
import time

import httpx

from ..config import env
from ..filters import Filters


def enabled() -> bool:
    from .. import serp
    return serp.allowed()   # no key, or monthly free searches used up -> skipped silently


def _posted(ext: dict) -> int | None:
    s = (ext or {}).get("posted_at") or ""
    m = re.search(r"(\d+)\s+(hour|day|week|month)", s)
    if not m:
        return None
    mult = {"hour": 3600, "day": 86400, "week": 604800, "month": 2592000}[m.group(2)]
    return int(time.time()) - int(m.group(1)) * mult


def search(cfg: dict, f: Filters) -> list[dict]:
    key = env("SERPAPI_KEY")
    s = cfg.get("searches", {})
    cap = int(s.get("max_per_run", 50))
    out: list[dict] = []
    with httpx.Client(timeout=40) as c:
        for kw in s.get("keywords", []):
            for loc in s.get("locations", []):
                from .. import serp
                if len(out) >= cap or not serp.allowed():
                    return out
                serp.count()
                params = {"engine": "google_jobs", "q": kw, "api_key": key, "hl": "en"}
                if "remote" in loc.lower():
                    params["q"] = f"{kw} remote"
                    params["location"] = "United States"
                else:
                    params["location"] = loc
                r = c.get("https://serpapi.com/search.json", params=params)
                if r.status_code != 200:
                    continue
                for x in r.json().get("jobs_results", []):
                    title, location = x.get("title", ""), x.get("location", "")
                    if "remote" in str(x.get("detected_extensions", {})).lower() and not location:
                        location = "Remote"
                    if not f.keep(title, [location]):
                        continue
                    opts = x.get("apply_options") or []
                    url = (opts[0].get("link") if opts else None) or x.get("share_link")
                    if not url:
                        continue
                    jid = "g-" + hashlib.sha1(f"{x.get('company_name')}|{title}|{location}".encode()).hexdigest()[:16]
                    out.append({
                        "id": jid, "source": "google", "company": x.get("company_name", ""),
                        "title": title, "location": location, "url": url, "category": None,
                        "kind": f.kind(title), "salary": (x.get("detected_extensions") or {}).get("salary"),
                        "posted_at": _posted(x.get("detected_extensions")),
                    })
    return out[:cap]
