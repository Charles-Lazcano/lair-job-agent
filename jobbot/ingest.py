"""Run every enabled source, filter, dedupe and upsert."""
from __future__ import annotations

import asyncio
import logging
import time

from . import db
from .config import settings
from .filters import Filters
from .sources import github_lists, google_jobs

log = logging.getLogger("jobbot.ingest")


async def run_all(include_browser: bool | None = None) -> dict:
    cfg = settings()
    src = cfg.get("sources", {})
    f = Filters(cfg)
    db.init()
    report: dict = {"new": 0, "by_source": {}, "errors": {}}

    async def take(name: str, fn):
        try:
            jobs = await fn()
            # dedupe within this batch
            seen, uniq = set(), []
            for j in jobs:
                if j["id"] not in seen and j.get("url"):
                    seen.add(j["id"])
                    uniq.append(j)
            n = db.upsert_jobs(uniq)
            report["by_source"][name] = {"matched": len(uniq), "new": n}
            report["new"] += n
        except Exception as e:  # one broken source must not kill the rest
            log.exception("source %s failed", name)
            report["errors"][name] = f"{type(e).__name__}: {e}"

    if src.get("simplify", True):
        await take("simplify", lambda: asyncio.to_thread(github_lists.simplify, f))
    if src.get("simplify_interns", True):
        await take("simplify_interns", lambda: asyncio.to_thread(github_lists.simplify_interns, f))
    if src.get("speedyapply", True):
        await take("speedyapply", lambda: asyncio.to_thread(github_lists.speedyapply, f))
    if src.get("speedyapply_ai", True):
        await take("speedyapply_ai", lambda: asyncio.to_thread(github_lists.speedyapply_ai, f))
    if src.get("vanshb03", True):
        await take("vanshb03", lambda: asyncio.to_thread(github_lists.vansh, f))
    if src.get("google_jobs", True) and google_jobs.enabled():
        await take("google_jobs", lambda: asyncio.to_thread(google_jobs.search, cfg, f))

    browser_ok = include_browser if include_browser is not None else True
    if browser_ok and (src.get("linkedin") or src.get("handshake")):
        from .sources import handshake, linkedin
        if src.get("linkedin"):
            await take("linkedin", lambda: linkedin.search(cfg, f))
        if src.get("handshake"):
            await take("handshake", lambda: handshake.search(cfg, f))

    db.kv_set("last_ingest", str(int(time.time())))
    return report
