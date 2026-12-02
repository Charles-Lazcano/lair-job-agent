"""Playwright, run on a dedicated thread with its own event loop.

- headed persistent context at data/browser-profile (you log into LinkedIn/Handshake once)
- separate headless browser for JD fetching and PDF rendering
No passwords are ever stored or typed by the bot.
"""
from __future__ import annotations

import asyncio
import sys
import threading
from concurrent.futures import Future
from typing import Any, Awaitable, Callable

from .config import BROWSER_PROFILE

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


class _Worker:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self.pw = None
        self.headed = None     # persistent BrowserContext
        self.headless = None   # Browser

    def start(self) -> None:
        if self.loop:
            return
        t = threading.Thread(target=self._run, name="playwright", daemon=True)
        t.start()
        self._ready.wait()

    def _run(self) -> None:
        if sys.platform == "win32":
            self.loop = asyncio.ProactorEventLoop()  # needed for subprocesses on Windows
        else:
            self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        self.loop.run_forever()

    def submit(self, fn: Callable[[], Awaitable[Any]]) -> Future:
        self.start()
        return asyncio.run_coroutine_threadsafe(fn(), self.loop)

    # ---- runs on the worker loop ----
    async def _pw(self):
        if self.pw is None:
            from playwright.async_api import async_playwright
            self.pw = await async_playwright().start()
        return self.pw

    async def headed_ctx(self):
        """The bot browser (your visible window, profile in data/browser-profile).

        It runs as its OWN process and the app connects to it over the DevTools port (localhost only), so a server
        restart (uvicorn --reload after a code edit, the watchdog) never closes a form you're reviewing. Closing the
        window yourself ends it; the next action starts a fresh one."""
        if self.headed is not None:
            return self.headed  # reset to None when the browser goes away
        pw = await self._pw()
        browser = await _connect(pw)
        if browser is None:
            _launch_detached(pw.chromium.executable_path)
            for _ in range(60):
                await asyncio.sleep(0.25)
                browser = await _connect(pw)
                if browser:
                    break
        if browser is None:
            raise RuntimeError(f"the bot browser didn't start (DevTools port {CDP_PORT})")
        self.headed = browser.contexts[0] if browser.contexts else await browser.new_context(viewport=None)
        browser.on("disconnected", lambda *_: setattr(self, "headed", None))
        return self.headed

    async def headless_browser(self):
        if self.headless is None or not self.headless.is_connected():
            pw = await self._pw()
            self.headless = await pw.chromium.launch(headless=True)
        return self.headless


CDP_PORT = 9333   # DevTools port of the bot browser, bound to 127.0.0.1 only


async def _connect(pw):
    """Attach to an already-running bot browser, or None."""
    try:
        return await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}", timeout=3000)
    except Exception:
        return None


def _launch_detached(exe: str) -> None:
    """Start Chromium as an independent process that outlives the app (and its --reload restarts)."""
    import subprocess
    BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
    args = [exe, f"--user-data-dir={BROWSER_PROFILE}", f"--remote-debugging-port={CDP_PORT}",
            "--remote-debugging-address=127.0.0.1", "--start-maximized", "--no-first-run",
            "--no-default-browser-check", "--disable-blink-features=AutomationControlled", "about:blank"]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB
    try:
        subprocess.Popen(args, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
    except OSError:   # some job objects forbid breakaway: start it without that flag
        subprocess.Popen(args, creationflags=flags & ~getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


W = _Worker()


async def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    """Await a coroutine factory on the Playwright thread from any event loop."""
    return await asyncio.wrap_future(W.submit(fn))


def run_sync(fn: Callable[[], Awaitable[Any]], timeout: float = 300) -> Any:
    return W.submit(fn).result(timeout)


# ---------- helpers (call through run / run_sync) ----------

async def page_text(url: str, wait_ms: int = 2500) -> str:
    b = await W.headless_browser()
    ctx = await b.new_context(user_agent=UA)
    try:
        page = await ctx.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            await page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass
        await page.wait_for_timeout(wait_ms)
        return await page.evaluate("() => document.body ? document.body.innerText : ''")
    finally:
        await ctx.close()


async def html_to_pdf(html: str, out_path: str, scale: float = 1.0, margin: dict | None = None) -> None:
    b = await W.headless_browser()
    ctx = await b.new_context()
    try:
        page = await ctx.new_page()
        await page.set_content(html, wait_until="load")
        await page.evaluate("document.fonts.ready")
        await page.pdf(path=out_path, format="Letter", print_background=True, scale=scale,
                       margin=margin or {"top": "0.4in", "bottom": "0.4in", "left": "0.5in", "right": "0.5in"})
    finally:
        await ctx.close()


async def headed_page(url: str | None = None):
    ctx = await W.headed_ctx()
    page = await ctx.new_page()
    if url:
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await page.bring_to_front()
    return page


async def login_window() -> None:
    """CLI: open LinkedIn + Handshake in the bot profile so you can log in once."""
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(str(BROWSER_PROFILE), headless=False, viewport=None)
        p1 = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await p1.goto("https://www.linkedin.com/login")
        p2 = await ctx.new_page()
        await p2.goto("https://app.joinhandshake.com/login")
        print("Log into LinkedIn and Handshake in the window, then close it.")
        closed = asyncio.Event()
        ctx.on("close", lambda *_: closed.set())
        await closed.wait()
