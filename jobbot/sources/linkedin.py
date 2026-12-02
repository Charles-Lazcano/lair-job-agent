"""LinkedIn Jobs: read-only search in your logged-in bot browser. Harvests links + card text only."""
from __future__ import annotations

import random
import re
from urllib.parse import quote

from .. import browser
from ..filters import Filters

CARD_JS = r"""
() => [...document.querySelectorAll('a[href*="/jobs/view/"]')].map(a => {
  const card = a.closest('li, .job-card-container, [data-job-id]') || a;
  const txt = s => { const n = card.querySelector(s); return n ? n.innerText.trim() : ''; };
  return { href: a.href, title: (a.innerText || a.getAttribute('aria-label') || '').trim().split('\n')[0],
           company: txt('.artdeco-entity-lockup__subtitle, .job-card-container__primary-description, .base-search-card__subtitle'),
           location: txt('.job-card-container__metadata-item, .artdeco-entity-lockup__caption, .job-search-card__location'),
           posted: (card.querySelector('time') || {}).dateTime || '' };
})
"""


async def _search(cfg: dict, f: Filters) -> list[dict]:
    s = cfg.get("searches", {})
    cap = int(s.get("max_per_run", 50))
    ctx = await browser.W.headed_ctx()
    page = await ctx.new_page()
    out, seen = [], set()
    try:
        for kw in s.get("keywords", []):
            for loc in s.get("locations", []):
                if len(out) >= cap:
                    return out
                remote = "remote" in loc.lower()
                q = f"keywords={quote(kw)}&location={quote('United States' if remote else loc)}&f_E=1%2C2&f_TPR=r604800"
                if remote:
                    q += "&f_WT=2"
                await page.goto(f"https://www.linkedin.com/jobs/search/?{q}", wait_until="domcontentloaded")
                if "/login" in page.url or "authwall" in page.url:
                    raise RuntimeError("LinkedIn is not logged in. Use 'Login window' in the dashboard first.")
                await page.wait_for_timeout(random.randint(2000, 5000))
                for _ in range(3):  # scroll the results list a bit, like a person would
                    await page.mouse.wheel(0, 1200)
                    await page.wait_for_timeout(random.randint(800, 1600))
                for c in await page.evaluate(CARD_JS):
                    m = re.search(r"/jobs/view/(\d+)", c["href"])
                    if not m or m.group(1) in seen:
                        continue
                    seen.add(m.group(1))
                    title = c["title"] or ""
                    location = c["location"] or ("Remote" if remote else loc)
                    if not title or not f.keep(title, [location]):
                        continue
                    out.append({
                        "id": f"li-{m.group(1)}", "source": "linkedin", "company": c["company"] or "?",
                        "title": title, "location": location,
                        "url": f"https://www.linkedin.com/jobs/view/{m.group(1)}/", "category": None,
                        "kind": f.kind(title), "salary": None, "posted_at": None,
                    })
                await page.wait_for_timeout(random.randint(2000, 5000))
    finally:
        await page.close()
    return out[:cap]


async def search(cfg: dict, f: Filters) -> list[dict]:
    return await browser.run(lambda: _search(cfg, f))
