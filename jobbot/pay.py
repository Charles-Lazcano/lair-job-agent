"""Pull a salary or hourly rate out of free text (job descriptions, listing cells). Returns a short display string
like "$120K-$150K/yr" or "$25-$32/hr", or None. Conservative: only matches dollar amounts that look like pay."""
from __future__ import annotations

import re

_NUM = r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?([kK])?"
_RANGE = re.compile(_NUM + r"(?:\s?(?:-|–|—|to)\s?" + _NUM + r")?"
                    r"(?:\s?(?:USD|usd))?\s*(?:/|per|an|a)?\s*(hour|hr|year|yr|annum|annually|annual)?", re.I)
_CONTEXT = re.compile(r"salary|compensation|pay|wage|base|hourly|per hour|/hr|/hour|range|annual", re.I)


def _val(n: str, k: str | None) -> float:
    v = float(n.replace(",", ""))
    return v * 1000 if k else v


def _fmt(v: float, hourly: bool) -> str:
    if hourly:
        return f"${v:.0f}" if v == int(v) else f"${v:.2f}"
    return f"${round(v / 1000)}K"


def extract(text: str | None) -> str | None:
    if not text:
        return None
    for m in _RANGE.finditer(text):
        lo = _val(m.group(1), m.group(2))
        hi = _val(m.group(3), m.group(4) or m.group(2)) if m.group(3) else None
        unit = (m.group(5) or "").lower()
        window = text[max(0, m.start() - 80): m.end() + 40]
        hourly = unit in ("hour", "hr") or (not unit and 10 <= lo <= 150 and (hi is None or hi <= 200))
        yearly = unit in ("year", "yr", "annum", "annually", "annual") or (not unit and 20_000 <= lo <= 600_000)
        if not (hourly or yearly):
            continue
        if hourly and not (10 <= lo <= 200):
            continue
        if yearly and not (20_000 <= lo <= 600_000):
            continue
        if not unit and not _CONTEXT.search(window):
            continue          # a bare "$50" with no pay words nearby is probably not pay
        if hi is not None and hi < lo:
            hi = None
        s = _fmt(lo, hourly) + (f"-{_fmt(hi, hourly)}" if hi and hi != lo else "")
        return s + ("/hr" if hourly else "/yr")
    return None
