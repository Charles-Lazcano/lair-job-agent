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
        if self.headed is not None:
            return self.headed  # reset to None by the close handler below
        pw = await self._pw()
        BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
        self.headed = await pw.chromium.launch_persistent_context(
            str(BROWSER_PROFILE), headless=False, viewport=None,
            args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        )
        self.headed.on("close", lambda *_: setattr(self, "headed", None))
        return self.headed

    async def headless_browser(self):
        if self.headless is None or not self.headless.is_connected():
            pw = await self._pw()
            self.headless = await pw.chromium.launch(headless=True)
        return self.headless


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
