"""CLI: python -m jobbot ingest | serve | login"""
from __future__ import annotations

import asyncio
import json
import logging
import sys


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("watchfiles").setLevel(logging.WARNING)   # db writes under data/ are noise, not reloads
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "ingest":
        from .ingest import run_all
        no_browser = "--no-browser" in sys.argv
        print(json.dumps(asyncio.run(run_all(include_browser=not no_browser)), indent=2))
    elif cmd == "serve":
        import uvicorn
        from .config import ROOT
        # --reload: when Claude Code (or you) edits Python, the app restarts and the UI reconnects.
        # Only *.py under jobbot/ and app.py are watched; the chat bridge is a separate process.
        reload = "--no-reload" not in sys.argv
        uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=reload,
                    reload_dirs=[str(ROOT / "jobbot"), str(ROOT)] if reload else None,
                    reload_excludes=["bridge/*", "data/*", "static/*", "resumes/*"] if reload else None)
    elif cmd == "login":
        from .browser import login_window
        asyncio.run(login_window())
    elif cmd in ("pause", "resume"):
        from . import autopilot, db
        db.init()
        autopilot.set_paused(cmd == "pause")
        print("autopilot", "PAUSED" if cmd == "pause" else "resumed")
    elif cmd == "build-resume":
        from .master import build
        out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
        r = asyncio.run(build(out))
        print(r["text"], "\n")
        print(json.dumps({k: v for k, v in r.items() if k != "text"}, indent=2))
    elif cmd == "set-password":
        import getpass
        from . import auth
        pw = getpass.getpass("New Lair password: ")
        if pw != getpass.getpass("Again: "):
            print("Passwords don't match."); sys.exit(1)
        auth.set_password(pw)
        print("Password saved (hash in .env).")
    else:
        print("usage: python -m jobbot [ingest [--no-browser] | serve | login | pause | resume | build-resume [--out DIR] | set-password]")
        sys.exit(2)


if __name__ == "__main__":
    main()
