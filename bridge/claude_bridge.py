"""Claude Code chat bridge for The Lair (separate process, 127.0.0.1:8766).

Runs Claude Code (Claude Agent SDK) with cwd = this project, streams events to the in-cave computer UI over a
WebSocket, and routes every risky tool call to Approve/Deny cards in the UI. Survives main-app restarts.

  python bridge/claude_bridge.py          (start-lair.ps1 starts it for you)

Auth: the same session cookie as the app. Claude Code uses your installed login (subscription); this process
removes ANTHROPIC_API_KEY from its environment so chat never bills the API key.

Guardrails enforced here in code (not just in the prompt):
  * paths must stay inside the project; .env*, data/browser-profile, Gmail/session secrets are off limits
  * no edits that change DRY_RUN, budget, prices, autopilot caps or linkedin_enabled
  * Bash commands touching those, `git push`, or paths outside the project are refused
  * every Bash command and (unless you tick auto-approve) every file edit needs your click
  * a git commit is made before Claude edits; each Claude turn becomes one commit you can Undo (git revert)
"""
from __future__ import annotations

import asyncio
import difflib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobbot import auth  # noqa: E402  (loads .env for JOBBOT_SECRET)

os.environ.pop("ANTHROPIC_API_KEY", None)   # chat uses your Claude Code login, not the API key

import yaml  # noqa: E402
from fastapi import FastAPI, WebSocket, WebSocketDisconnect  # noqa: E402

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, PermissionResultAllow,
    PermissionResultDeny, ResultMessage, StreamEvent, SystemMessage, TextBlock, ThinkingBlock, ToolResultBlock,
    ToolUseBlock, UserMessage,
)

PORT = int(os.environ.get("LAIR_BRIDGE_PORT", "8766"))
DATA = ROOT / "data"
SESSION_FILE = DATA / "claude_session.json"
COMMITS_FILE = DATA / "claude_commits.json"
ORIGINS = {"http://localhost:8000", "http://127.0.0.1:8000"} | {o for o in os.environ.get("LAIR_EXTRA_ORIGINS", "").split(",") if o}

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SAFE_TOOLS = {"Read", "Glob", "Grep", "LS", "TodoWrite", "NotebookRead", "WebSearch", "Skill", "ToolSearch"}
BLOCKED = [re.compile(p, re.I) for p in (r"(^|/)\.env(\..*)?$", r"^data/browser-profile(/|$)", r"^data/gmail_(client|token)\.json$",
                                           r"^data/claude_session\.json$", r"^\.git(/|$)")]
BASH_DENY = re.compile(r"\.env\b|browser-profile|gmail_(token|client)|DRY_RUN|settings\.ya?ml|\bgit\s+push\b|"
                       r"\bgit\s+(reset\s+--hard|clean\s+-f)|claude_session|\brm\s+-rf?\s+[/~]", re.I)

APPEND = f"""You are working inside The Lair job bot project ({ROOT}). The user is talking to you from a chat panel
inside the app's in-cave computer UI. Stack: FastAPI (app.py, jobbot/), Three.js cave (static/cave.js), computer UI
(static/ui.js, static/ui.css), autopilot (jobbot/autopilot.py, jobbot/submit.py). Static edits hot-reload; Python
edits restart the app automatically (uvicorn --reload).
Hard limits enforced by the bridge (requests will be refused): you cannot read .env or data/browser-profile, cannot
change DRY_RUN, budgets, prices, autopilot caps or linkedin_enabled (the user changes those on the Settings page),
cannot git push, cannot touch files outside the project. Every Bash command and file edit is shown to the user for
approval, so keep changes focused and explain them briefly. No em dashes in UI copy."""

app = FastAPI()
PREFS = ROOT / "data" / "bridge_prefs.json"   # remembers the auto-approve-edits toggle (default on)


def _load_auto_edits() -> bool:
    try:
        return bool(json.loads(PREFS.read_text()).get("auto_edits", True))
    except Exception:
        return True


def _save_auto_edits(on: bool) -> None:
    try:
        PREFS.parent.mkdir(exist_ok=True)
        PREFS.write_text(json.dumps({"auto_edits": on}))
    except Exception:
        pass


S: dict = {"client": None, "busy": False, "sockets": set(), "pending": {}, "auto_edits": _load_auto_edits(),
           "transcript": [], "turn_paths": set(), "tool_paths": {}, "prompt": "", "lock": asyncio.Lock()}


# ---------------- helpers ----------------

def rel(p: str | None) -> str | None:
    if not p:
        return None
    path = Path(p)
    if not path.is_absolute():
        path = ROOT / path
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return None   # outside the project


def blocked_rel(r: str) -> bool:
    return any(b.search(r) for b in BLOCKED)


def git(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=check)


def ensure_repo() -> None:
    if not (ROOT / ".git").exists():
        git("init")
        git("add", "-A")
        git("commit", "-m", "Initial snapshot of the job bot")


def dirty() -> bool:
    return bool(git("status", "--porcelain").stdout.strip())


def snapshot(msg: str) -> str | None:
    if not dirty():
        return None
    git("add", "-A")
    git("commit", "-m", msg)
    return git("rev-parse", "HEAD").stdout.strip()


def load_commits() -> list:
    try:
        return json.loads(COMMITS_FILE.read_text())
    except Exception:
        return []


def save_commits(c: list) -> None:
    COMMITS_FILE.write_text(json.dumps(c[-50:]))


def session_id() -> str | None:
    try:
        return json.loads(SESSION_FILE.read_text()).get("session_id")
    except Exception:
        return None


def save_session(sid: str | None) -> None:
    SESSION_FILE.write_text(json.dumps({"session_id": sid, "at": int(time.time())}))


GUARDED_ENV = {"DRY_RUN"}


def guarded_view(text: str) -> dict:
    try:
        s = yaml.safe_load(text) or {}
    except Exception:
        return {"_unparseable": True}
    ap = s.get("autopilot", {}) or {}
    return {"budget": s.get("budget"), "prices": s.get("prices"), "caps": ap.get("caps"),
            "linkedin_enabled": ap.get("linkedin_enabled")}


def proposed_content(tool: str, inp: dict, path: Path) -> str | None:
    cur = path.read_text(encoding="utf-8") if path.exists() else ""
    if tool == "Write":
        return inp.get("content", "")
    if tool == "Edit":
        old, new = inp.get("old_string", ""), inp.get("new_string", "")
        return cur.replace(old, new) if inp.get("replace_all") else cur.replace(old, new, 1)
    if tool == "MultiEdit":
        out = cur
        for e in inp.get("edits", []):
            out = out.replace(e.get("old_string", ""), e.get("new_string", ""), -1 if e.get("replace_all") else 1)
        return out
    return None


def diff_for(tool: str, inp: dict) -> str:
    r = rel(inp.get("file_path") or inp.get("notebook_path"))
    if not r:
        return ""
    path = ROOT / r
    new = proposed_content(tool, inp, path)
    if new is None:
        return ""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    d = difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{r}", f"b/{r}", lineterm="", n=2)
    return "\n".join(list(d)[:400])


# ---------------- broadcast ----------------

async def send(ev: dict, keep: bool = True) -> None:
    ev.setdefault("at", time.time())
    if keep:
        S["transcript"].append(ev)
        S["transcript"] = S["transcript"][-600:]
    dead = []
    for ws in list(S["sockets"]):
        try:
            await ws.send_json(ev)
        except Exception:
            dead.append(ws)
    for ws in dead:
        S["sockets"].discard(ws)


async def status() -> None:
    await send({"t": "status", "busy": S["busy"], "session_id": session_id(), "auto_edits": S["auto_edits"],
                "can_undo": bool(load_commits())}, keep=False)


# ---------------- guardrails (PreToolUse hook: fires for every tool) ----------------

def deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": f"Blocked by the Lair bridge: {reason}"}}


async def guard_hook(inp, tool_use_id, ctx) -> dict:
    tool, ti = inp.get("tool_name", ""), inp.get("tool_input", {}) or {}
    for key in ("file_path", "path", "notebook_path"):
        if ti.get(key):
            r = rel(ti[key])
            if r is None:
                return deny(f"{ti[key]} is outside the project folder")
            if blocked_rel(r):
                return deny(f"{r} is off limits")
    if tool == "Grep" and not ti.get("glob"):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {**ti, "glob": "!**/.env*"}}}
    if tool == "Bash":
        cmd = ti.get("command", "")
        if BASH_DENY.search(cmd):
            return deny("that command touches protected settings, secrets, or git push")
        # absolute paths (C:\..., /c/..., ~/...) at the start of an argument must point inside the project
        for m in re.finditer(r"(?:^|(?<=[\s'\"=]))((?:[A-Za-z]:[\\/]|/[a-z]/|~/)[^\s'\"]*)", cmd):
            p = m.group(1)
            p = (p[1].upper() + ":/" + p[3:]) if re.match(r"/[a-z]/", p) else os.path.expanduser(p)
            if rel(p) is None:
                return deny(f"{m.group(1)} is outside the project folder")
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}   # -> can_use_tool
    if tool in EDIT_TOOLS:
        r = rel(ti.get("file_path") or ti.get("notebook_path"))
        if r and r.endswith((".yaml", ".yml")) and Path(r).name.startswith("settings"):
            path = ROOT / r
            new = proposed_content(tool, ti, path)
            if new is not None and guarded_view(path.read_text(encoding="utf-8") if path.exists() else "") != guarded_view(new):
                return deny("DRY_RUN, budgets, prices, caps and LinkedIn can only be changed by you on the Settings page")
        if tool == "Write" and r and Path(r).name.startswith(".env"):
            return deny(".env is off limits")
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}       # -> can_use_tool
    return {}


# ---------------- approvals (can_use_tool) ----------------

async def ask_ui(kind: str, tool: str, inp: dict, extra: dict | None = None, timeout: float = 900) -> bool:
    aid = uuid.uuid4().hex[:10]
    fut = asyncio.get_running_loop().create_future()
    S["pending"][aid] = fut
    await send({"t": "approval", "id": aid, "kind": kind, "tool": tool, "input": inp, **(extra or {})})
    try:
        return await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        await send({"t": "approval_done", "id": aid, "allow": False, "why": "timed out"})
        return False
    finally:
        S["pending"].pop(aid, None)


async def can_use_tool(tool: str, inp: dict, ctx):
    if tool in SAFE_TOOLS:
        return PermissionResultAllow()
    if tool in EDIT_TOOLS:
        r = rel(inp.get("file_path") or inp.get("notebook_path")) or "?"
        ok = S["auto_edits"] or await ask_ui("edit", tool, {"file_path": r}, {"diff": diff_for(tool, inp)})
        if not ok:
            return PermissionResultDeny(message="The user denied this edit.")
        sha = await asyncio.to_thread(snapshot, "Snapshot before Claude Code edit")
        if sha:
            await send({"t": "note", "text": f"saved a snapshot commit {sha[:7]} before editing"})
        S["turn_paths"].add(r)
        return PermissionResultAllow()
    if tool == "Bash":
        cmd = inp.get("command", "")
        risky = "install" if re.search(r"\b(pip|npm|pnpm|yarn|choco|winget)\b.*\binstall\b", cmd) else \
                "delete" if re.search(r"\b(rm|del|rmdir|Remove-Item)\b", cmd) else "bash"
        ok = await ask_ui(risky, tool, {"command": cmd, "description": inp.get("description", "")})
        return PermissionResultAllow() if ok else PermissionResultDeny(message="The user denied this command.")
    ok = await ask_ui("tool", tool, inp)
    return PermissionResultAllow() if ok else PermissionResultDeny(message="The user denied this tool call.")


# ---------------- the session ----------------

def options() -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        cwd=str(ROOT), resume=session_id(), permission_mode="default", include_partial_messages=True,
        system_prompt={"type": "preset", "preset": "claude_code", "append": APPEND},
        can_use_tool=can_use_tool,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[guard_hook], timeout=30, on_failure="block")]},
        disallowed_tools=["Task", "Agent"],
    )


async def get_client() -> ClaudeSDKClient:
    if S["client"] is None:
        c = ClaudeSDKClient(options=options())
        await c.connect()
        S["client"] = c
    return S["client"]


async def drop_client() -> None:
    c, S["client"] = S["client"], None
    if c:
        try:
            await c.disconnect()
        except Exception:
            pass


def _short(x, n=6000) -> str:
    if isinstance(x, list):
        x = "\n".join(b.get("text", json.dumps(b)) if isinstance(b, dict) else str(b) for b in x)
    s = str(x or "")
    return s if len(s) <= n else s[:n] + f"\n... ({len(s) - n} more chars)"


async def run_turn(text: str) -> None:
    async with S["lock"]:
        S["busy"], S["turn_paths"], S["prompt"] = True, set(), text
        await status()
        await send({"t": "user", "text": text})
        try:
            await asyncio.to_thread(ensure_repo)
            c = await get_client()
            await c.query(text)
            async for msg in c.receive_response():
                await handle(msg)
        except Exception as e:
            await send({"t": "error", "text": f"{type(e).__name__}: {e}"})
            await drop_client()
        finally:
            await finish_turn()


async def handle(msg) -> None:
    if isinstance(msg, StreamEvent):
        ev = msg.event or {}
        if ev.get("type") == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
            await send({"t": "delta", "text": ev["delta"]["text"]}, keep=False)
        elif ev.get("type") == "content_block_start" and (ev.get("content_block") or {}).get("type") == "thinking":
            await send({"t": "thinking"}, keep=False)
        return
    if isinstance(msg, AssistantMessage):
        for b in msg.content:
            if isinstance(b, TextBlock) and b.text.strip():
                await send({"t": "text", "text": b.text})
            elif isinstance(b, ToolUseBlock):
                path = rel(b.input.get("file_path") or b.input.get("notebook_path") or "") if b.name in EDIT_TOOLS else None
                if path:
                    S["tool_paths"][b.id] = path
                show = {k: v for k, v in b.input.items() if k not in ("content", "old_string", "new_string", "edits")}
                await send({"t": "tool_use", "id": b.id, "name": b.name, "input": show,
                            "diff": diff_for(b.name, b.input) if b.name in EDIT_TOOLS else ""})
        return
    if isinstance(msg, UserMessage) and isinstance(msg.content, list):
        for b in msg.content:
            if isinstance(b, ToolResultBlock):
                await send({"t": "tool_result", "id": b.tool_use_id, "content": _short(b.content), "is_error": bool(b.is_error)})
                p = S["tool_paths"].pop(b.tool_use_id, None)
                if p and not b.is_error:
                    await send({"t": "files_changed", "paths": [p]}, keep=False)   # hot reload as soon as a file lands
        return
    if isinstance(msg, ResultMessage):
        if msg.session_id:
            save_session(msg.session_id)
        await send({"t": "result", "cost_usd": msg.total_cost_usd, "duration_ms": msg.duration_ms,
                    "turns": msg.num_turns, "is_error": msg.is_error, "usage": msg.usage or {}})
        return
    if isinstance(msg, SystemMessage) and msg.subtype == "init":
        sid = (msg.data or {}).get("session_id")
        if sid:
            save_session(sid)


async def finish_turn() -> None:
    changed = [l[3:] for l in (await asyncio.to_thread(git, "status", "--porcelain")).stdout.splitlines() if l.strip()]
    sha = await asyncio.to_thread(snapshot, "Claude Code: " + re.sub(r"\s+", " ", S["prompt"])[:70])
    if sha:
        c = load_commits(); c.append({"sha": sha, "prompt": S["prompt"][:200], "at": int(time.time())}); save_commits(c)
        await send({"t": "commit", "sha": sha, "files": changed})
    S["busy"] = False
    await status()


# ---------------- websocket ----------------

@app.websocket("/ws/claude")
async def ws_claude(ws: WebSocket):
    origin = ws.headers.get("origin", "")
    if origin not in ORIGINS or not auth.valid_session(ws.cookies.get(auth.COOKIE)):
        await ws.close(code=4401)
        return
    await ws.accept()
    S["sockets"].add(ws)
    await ws.send_json({"t": "history", "events": S["transcript"][-300:]})
    await status()
    for aid, fut in S["pending"].items():   # re-show approvals that are still waiting
        ev = next((e for e in reversed(S["transcript"]) if e.get("t") == "approval" and e.get("id") == aid), None)
        if ev and not fut.done():
            await ws.send_json(ev)
    try:
        while True:
            m = await ws.receive_json()
            t = m.get("t")
            if t == "send" and (m.get("text") or "").strip():
                if S["busy"]:
                    await ws.send_json({"t": "error", "text": "Claude is still working. Press Esc to interrupt first."})
                else:
                    asyncio.create_task(run_turn(m["text"].strip()))
            elif t == "approve":
                fut = S["pending"].get(m.get("id"))
                if fut and not fut.done():
                    fut.set_result(bool(m.get("allow")))
                    await send({"t": "approval_done", "id": m.get("id"), "allow": bool(m.get("allow"))})
            elif t == "auto_edits":
                S["auto_edits"] = bool(m.get("on")); _save_auto_edits(S["auto_edits"]); await status()
            elif t == "interrupt":
                for fut in list(S["pending"].values()):
                    if not fut.done():
                        fut.set_result(False)
                if S["client"] and S["busy"]:
                    try:
                        await S["client"].interrupt()
                        await send({"t": "note", "text": "interrupted"})
                    except Exception as e:
                        await send({"t": "error", "text": f"interrupt failed: {e}"})
            elif t == "new_session":
                if S["busy"]:
                    await ws.send_json({"t": "error", "text": "Wait for the current run to finish (or interrupt it)."})
                    continue
                await drop_client(); save_session(None); S["transcript"] = []
                await send({"t": "cleared"}, keep=False); await status()
            elif t == "undo":
                await undo()
    except WebSocketDisconnect:
        pass
    finally:
        S["sockets"].discard(ws)


async def undo() -> None:
    if S["busy"]:
        await send({"t": "error", "text": "Can't undo while Claude is working."}, keep=False); return
    c = load_commits()
    if not c:
        await send({"t": "error", "text": "Nothing to undo."}, keep=False); return
    last = c[-1]
    await asyncio.to_thread(snapshot, "Snapshot before undo")
    files = git("show", "--name-only", "--pretty=format:", last["sha"]).stdout.split()
    r = await asyncio.to_thread(git, "revert", "--no-edit", last["sha"])
    if r.returncode != 0:
        await asyncio.to_thread(git, "revert", "--abort")
        await send({"t": "error", "text": f"Undo failed (later changes touch the same lines): {r.stderr.strip()[:300]}"})
        return
    c.pop(); save_commits(c)
    await send({"t": "note", "text": f"undid {last['sha'][:7]}: {last['prompt'][:80]}"})
    await send({"t": "files_changed", "paths": files}, keep=False)
    await status()


@app.get("/health")
def health():
    return {"ok": True, "busy": S["busy"], "session_id": session_id()}


if __name__ == "__main__":
    import uvicorn
    DATA.mkdir(exist_ok=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
