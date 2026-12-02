"""SerpAPI usage counter: the free plan is 250 searches/month; we stop at `serpapi.stop_at` (240)."""
from __future__ import annotations

from datetime import datetime

from . import db
from .config import env, settings


def _key() -> str:
    return f"serp_used:{datetime.now():%Y-%m}"


def used() -> int:
    return int(db.kv_get(_key()) or 0)


def limit() -> int:
    return int((settings().get("serpapi") or {}).get("stop_at", 240))


def allowed() -> bool:
    """True when a key is set and this month's count is under the limit (missing key = silently skipped)."""
    return bool(env("SERPAPI_KEY")) and used() < limit()


def count(n: int = 1) -> None:
    db.kv_set(_key(), str(used() + n))
