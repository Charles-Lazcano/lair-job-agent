"""One wrapper for every Claude API call: model routing, prompt caching, token caps, usage logging, budget.

  cheap  -> MODEL_CHEAP (default claude-haiku-5-5): fit scoring (nightly batch, live fallback)
  main   -> MODEL_MAIN  (default claude-sonnet-5-5): tailoring, outreach drafts, form answers

Stable context (base resume, profile, answers bank, instructions) goes in `system` blocks, the last one marked
cache_control, so repeated calls read it from the prompt cache. Per-call content goes in the user message.
Thinking is turned off on both routes (these are short JSON tasks), so max_tokens caps the visible output.
"""
from __future__ import annotations

import contextvars
import json
import time
from datetime import datetime
from typing import Any

from . import db
from .config import env, settings

MAX_TOKENS = {"score": 300, "tailor": 2000, "draft": 400, "email": 400, "form": 500, "suggest": 1500}

DEFAULT_PRICES = {   # USD per million tokens (standard rates; batch = half)
    "claude-sonnet-5-5": {"in": 2.0, "out": 10.0},
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50},
}


class BudgetExceeded(RuntimeError):
    pass


# set per request when you click "run anyway" on an over-budget prompt (propagates into asyncio.to_thread)
FORCE = contextvars.ContextVar("llm_force", default=False)


def model_for(kind: str) -> str:
    return env("MODEL_CHEAP", "claude-haiku-5-5") if kind == "cheap" else env("MODEL_MAIN", env("JOBBOT_MODEL", "claude-sonnet-5-5"))


def _thinking_off(model: str) -> dict:
    # Sonnet 5.5 rejects {"type":"disabled"}; "between_tools" is its thinking-off mode. Haiku 5.5 accepts disabled.
    return {"type": "between_tools"} if "sonnet-5-5" in model else {"type": "disabled"}


def _ant_profile_ready() -> bool:
    """`ant auth login` saved an OAuth profile (AppData/Roaming/Anthropic/credentials/<profile>.json on Windows,
    ~/.config/anthropic elsewhere). The Anthropic SDK reads it on its own when no API key is set."""
    import os
    from pathlib import Path
    roots = [Path(os.environ.get("APPDATA", "")) / "Anthropic", Path.home() / ".config" / "anthropic"]
    prof = os.environ.get("ANTHROPIC_PROFILE") or "default"
    return any((r / "credentials" / f"{prof}.json").is_file() for r in roots if str(r))


def credential_source() -> str | None:
    """'api_key' (.env), 'ant' (ant auth login) or None."""
    if env("ANTHROPIC_API_KEY"):
        return "api_key"
    return "ant" if _ant_profile_ready() else None


def has_claude() -> bool:
    return credential_source() is not None


def client():
    import anthropic
    key = env("ANTHROPIC_API_KEY")
    if key:
        return anthropic.Anthropic(api_key=key)
    if _ant_profile_ready():
        return anthropic.Anthropic()    # resolves the `ant auth login` profile (OAuth, auto-refreshing)
    raise RuntimeError("No Claude credentials: run `ant auth login`, or add ANTHROPIC_API_KEY to .env, then restart.")


# ---------------- pricing / usage ----------------

def prices() -> dict:
    p = (settings().get("prices") or {})
    return {**DEFAULT_PRICES, **p}


def cost_usd(model: str, usage: dict, batch: bool = False) -> float:
    pr = prices().get(model) or next((v for k, v in prices().items() if k in model), {"in": 2.0, "out": 10.0})
    ip, op = pr["in"] / 1e6, pr["out"] / 1e6
    c = (usage.get("input_tokens", 0) * ip + usage.get("cache_creation_input_tokens", 0) * ip * 1.25 +
         usage.get("cache_read_input_tokens", 0) * ip * 0.1 + usage.get("output_tokens", 0) * op)
    return round(c * (0.5 if batch else 1.0), 6)


def log_usage(feature: str, model: str, usage: Any, batch: bool = False, job_id: str | None = None) -> float:
    u = usage if isinstance(usage, dict) else {
        "input_tokens": getattr(usage, "input_tokens", 0) or 0, "output_tokens": getattr(usage, "output_tokens", 0) or 0,
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0}
    c = cost_usd(model, u, batch)
    db.execute("INSERT INTO llm_usage (at, feature, model, input_tokens, output_tokens, cache_write_tokens, cache_read_tokens, "
               "batch, cost_usd, job_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (int(time.time()), feature, model, u.get("input_tokens", 0), u.get("output_tokens", 0),
                u.get("cache_creation_input_tokens", 0), u.get("cache_read_input_tokens", 0), 1 if batch else 0, c, job_id))
    check_budget_after()
    return c


def _since(ts: int) -> float:
    return db.rows("SELECT COALESCE(SUM(cost_usd),0) s FROM llm_usage WHERE at>=?", (ts,))[0]["s"]


def spend() -> dict:
    now = datetime.now()
    day0 = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    mon0 = int(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
    b = settings().get("budget", {}) or {}
    today, month = _since(day0), _since(mon0)
    dl, ml = float(b.get("daily_usd", 1.5)), float(b.get("monthly_usd", 20))
    return {"today": round(today, 4), "month": round(month, 4), "daily_usd": dl, "monthly_usd": ml,
            "daily_pct": today / dl if dl else 0, "monthly_pct": month / ml if ml else 0,
            "warn": (dl and today >= 0.8 * dl) or (ml and month >= 0.8 * ml),
            "over": (dl and today >= dl) or (ml and month >= ml)}


def check_budget(force: bool = False) -> None:
    if not (force or FORCE.get()) and spend()["over"]:
        raise BudgetExceeded("Over budget. Run anyway?")


def check_budget_after() -> None:
    """At 100% of either budget the autopilot pauses itself (once per day)."""
    s = spend()
    if s["over"]:
        from . import autopilot
        key = f"budget_paused:{datetime.now():%Y-%m-%d}"
        if not db.kv_get(key):
            db.kv_set(key, "1")
            autopilot.set_paused(True)
            db.log("budget", f"over budget (today ${s['today']:.2f}/{s['daily_usd']}, month ${s['month']:.2f}/{s['monthly_usd']}): autopilot paused", ok=False)
            from .notify import notify
            notify("Lair: over budget", "Autopilot paused itself. Raise the budget in Settings or wait.")


# ---------------- calls ----------------

def system_blocks(*parts: str) -> list[dict]:
    """Stable context first; cache_control on the last block caches the whole prefix."""
    blocks = [{"type": "text", "text": p} for p in parts if p]
    if blocks:
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
    return blocks


def parse(feature: str, kind: str, system: list[dict], user: str, output_format, *, force: bool = False,
          job_id: str | None = None, max_tokens: int | None = None):
    """Structured (Pydantic) call. Returns the parsed object."""
    check_budget(force)
    m = model_for(kind)
    resp = client().messages.parse(
        model=m, max_tokens=max_tokens or MAX_TOKENS.get(feature, 500), system=system,
        messages=[{"role": "user", "content": user}], output_format=output_format, thinking=_thinking_off(m))
    log_usage(feature, m, resp.usage, job_id=job_id)
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    if resp.parsed_output is None:
        raise RuntimeError(f"no structured output (stop_reason={resp.stop_reason}); try again or raise the token cap")
    return resp.parsed_output


def batch_request(custom_id: str, kind: str, system: list[dict], user: str, schema: dict, feature: str) -> dict:
    m = model_for(kind)
    return {"custom_id": custom_id, "params": {
        "model": m, "max_tokens": MAX_TOKENS.get(feature, 500), "system": system, "thinking": _thinking_off(m),
        "messages": [{"role": "user", "content": user}],
        "output_config": {"format": {"type": "json_schema", "schema": schema}}}}


def strict_schema(model_cls) -> dict:
    """Pydantic model -> JSON schema with additionalProperties false (required by structured outputs)."""
    s = model_cls.model_json_schema()

    def fix(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}).keys())
            for k in ("title", "default"):
                node.pop(k, None)
            for v in list(node.values()):
                fix(v)
        elif isinstance(node, list):
            for v in node:
                fix(v)
    fix(s)
    return s


def first_text_json(message) -> Any:
    t = next((b.text for b in message.content if getattr(b, "type", "") == "text"), "")
    return json.loads(t)
