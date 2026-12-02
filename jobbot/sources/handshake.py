"""Handshake: read-only search in your logged-in bot browser. Harvests job links + card text."""
from __future__ import annotations

import random
import re
from urllib.parse import quote

from .. import browser
from ..filters import Filters

CARD_JS = r"""
() => [...document.querySelectorAll('a[href*="/jobs/"], a[href*="/job-search/"]')].map(a => {
  const card = a.closest('[data-hook], li, div[role=button], div') || a;
  return { href: a.href, text: (card.innerText || a.innerText || '').trim().slice(0, 400),
           label: (a.getAttribute('aria-label') || '').trim() };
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
            if len(out) >= cap:
                break
            await page.goto(f"https://app.joinhandshake.com/job-search?query={quote(kw)}&per_page=25",
                            wait_until="domcontentloaded")
            if "login" in page.url:
                raise RuntimeError("Handshake is not logged in. Use 'Login window' in the dashboard first.")
            await page.wait_for_timeout(random.randint(2500, 5000))
            for c in await page.evaluate(CARD_JS):
                m = re.search(r"/(?:jobs|job-search)/(\d{5,})", c["href"])
                if not m or m.group(1) in seen:
                    continue
                seen.add(m.group(1))
                lines = [l.strip() for l in (c["label"] or c["text"]).split("\n") if l.strip()]
                if len(lines) < 2:
                    continue
                # Handshake cards are usually: Company / Title / Location ... (order varies a bit)
                company, title = lines[0], lines[1]
                location = next((l for l in lines[2:] if re.search(r", [A-Z]{2}\b|Remote|United States", l)), "")
                if not f.keep(title, [location or "United States"]):
                    continue
                out.append({
                    "id": f"hs-{m.group(1)}", "source": "handshake", "company": company, "title": title,
                    "location": location, "url": f"https://app.joinhandshake.com/jobs/{m.group(1)}",
                    "category": None, "kind": f.kind(title), "salary": None, "posted_at": None,
                })
            await page.wait_for_timeout(random.randint(2000, 5000))
    finally:
        await page.close()
    return out[:cap]


async def search(cfg: dict, f: Filters) -> list[dict]:
    return await browser.run(lambda: _search(cfg, f))
