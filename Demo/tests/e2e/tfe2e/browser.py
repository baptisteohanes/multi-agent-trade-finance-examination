"""The headed browser behind the interactive sign-in (Playwright, optional dependency).

All Playwright calls run on ONE worker thread (its sync API is bound to the thread that started it, and the runner is multi-threaded). Each persona gets its own browser context
with its own profile directory under ``%LOCALAPPDATA%\\cs22-demo\\<env>\\browser-<persona>`` (outside the repository; deleted at the end of the run), so the sessions of two personas never mix.
Pop-ups are allowed (the workbench's own step-up uses one). The redirect back to the workbench origin is intercepted and aborted: the runner reads the authorization code from the URL and
redeems it itself.

By default no credential is typed by this code: the operator signs in. With an :class:`~tfe2e.signin.AutoSignInRequest` (``--auto-sign-in``) the driver types the user name and the
Temporary Access Pass itself through :class:`~tfe2e.signin.EntraSignInAutomation`; the pass is never logged, screenshotted or kept (this module takes no screenshot and no trace).
"""

from __future__ import annotations

import os
import queue
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .auth import AuthError
from .signin import BROWSER_ERROR, SNAPSHOT_JS, TIMEOUT, AutoSignInRequest, EntraSignInAutomation, SignInFailure
from .util import redact

POLL_SECONDS = 0.4


class PlaywrightPage:
    """The :class:`~tfe2e.signin.PageAdapter` over a Playwright page: elements are addressed by the ``data-tfe2e`` index the snapshot stamped on them."""

    def __init__(self, page: Any, authorize_url: str) -> None:
        self._page, self._url = page, authorize_url

    def snapshot(self) -> dict[str, Any] | None:
        try:
            snap = self._page.evaluate(SNAPSHOT_JS)
        except Exception:  # noqa: BLE001 - mid-navigation: the context is gone; the next poll sees the new page
            return None
        return snap if isinstance(snap, dict) else None

    def _loc(self, ref: int) -> Any:
        return self._page.locator(f'[data-tfe2e="{int(ref)}"]').first

    def click(self, ref: int) -> None:
        self._loc(ref).click(timeout=4000)

    def fill(self, ref: int, text: str) -> None:
        self._loc(ref).fill(text, timeout=4000)

    def press_enter(self, ref: int) -> None:
        self._loc(ref).press("Enter", timeout=4000)

    def restart(self) -> None:
        self._page.goto(self._url, wait_until="domcontentloaded")


def _profile_root(environment: str) -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "cs22-demo" / environment


class PlaywrightDriver:
    def __init__(self, environment: str, *, channel: str | None = "msedge", headless: bool = False, profile_root: Path | None = None, automation_options: dict[str, Any] | None = None) -> None:
        self._automation_options = dict(automation_options or {})                  # tests only: shorter graces for the unattended sign-in
        self._env = environment
        self._channel = channel
        self._headless = headless                                   # tests only; the operator needs a visible window for MFA
        self._root = profile_root or _profile_root(environment)
        self._q: "queue.Queue[tuple[Callable[[], Any], queue.Queue] | None]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._pw: Any = None
        self._contexts: dict[str, Any] = {}
        self._profiles: list[Path] = []
        self._traces: dict[str, list[str]] = {}                     # persona -> page-state names of its last unattended sign-in (names only)

    def trace_of(self, persona: str) -> list[str]:
        """The page-state names the last unattended sign-in of ``persona`` went through (no text, no value)."""
        return list(self._traces.get(persona, []))
    # ------------------------------------------------------------------ worker thread plumbing
    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="playwright-driver", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            fn, out = item
            try:
                out.put((True, fn()))
            except BaseException as exc:  # noqa: BLE001 - handed back to the caller
                out.put((False, exc))

    def _call(self, fn: Callable[[], Any]) -> Any:
        self._ensure_thread()
        out: queue.Queue = queue.Queue()
        self._q.put((fn, out))
        ok, value = out.get()
        if not ok:
            raise value
        return value

    # ------------------------------------------------------------------ BrowserDriver
    def authorize(self, persona: str, url: str, redirect_prefix: str, message: str, timeout: float, *, auto: AutoSignInRequest | None = None) -> str:
        return self._call(lambda: self._authorize(persona, url, redirect_prefix, message, timeout, auto))

    def _context(self, persona: str) -> Any:
        if persona in self._contexts:
            return self._contexts[persona]
        if self._pw is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:
                raise AuthError("Playwright is not installed: see Demo/tests/e2e/requirements-browser.in (the runner then starts the Microsoft Edge already installed on the machine), "
                                "or use --signing ropc-optin after a Conditional Access exclusion") from exc
            self._pw = sync_playwright().start()
        profile = self._root / f"browser-{persona}"
        profile.mkdir(parents=True, exist_ok=True)
        self._profiles.append(profile)
        kwargs: dict[str, Any] = {"headless": self._headless, "args": ["--disable-popup-blocking"], "viewport": {"width": 1100, "height": 800}}
        if self._channel:
            kwargs["channel"] = self._channel
        ctx = self._pw.chromium.launch_persistent_context(str(profile), **kwargs)
        self._contexts[persona] = ctx
        return ctx

    def _authorize(self, persona: str, url: str, redirect_prefix: str, message: str, timeout: float, auto: AutoSignInRequest | None = None) -> str:
        ctx = self._context(persona)
        captured: dict[str, str] = {}
        done = threading.Event()
        prefix = redirect_prefix.rstrip("/")

        def handler(route: Any, request: Any) -> None:
            captured["url"] = request.url
            done.set()
            route.abort()                                           # the SPA must not consume the code

        ctx.route(f"{prefix}/**", handler)
        ctx.route(f"{prefix}?**", handler)
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded")
            try:
                page.evaluate("(m) => { document.title = m }", message)
            except Exception:  # noqa: BLE001 - cosmetic only
                pass
            if auto is not None:
                self._drive_automatically(persona, page, url, done, timeout, auto)
            else:
                deadline = timeout
                while deadline > 0 and not done.is_set():
                    page.wait_for_timeout(500)
                    deadline -= 0.5
            if not done.is_set():
                raise AuthError(f"timed out waiting for the operator to finish signing in persona '{persona}'")
            return captured["url"]
        finally:
            try:
                ctx.unroute(f"{prefix}/**", handler)
                ctx.unroute(f"{prefix}?**", handler)
                page.close()
            except Exception:  # noqa: BLE001
                pass

    def _drive_automatically(self, persona: str, page: Any, url: str, done: threading.Event, timeout: float, auto: AutoSignInRequest) -> None:
        """Types the user name and the Temporary Access Pass into the Entra pages until the redirect to the workbench is captured. Raises :class:`SignInFailure` (reason code) otherwise."""
        automation = EntraSignInAutomation(auto, **self._automation_options)
        adapter = PlaywrightPage(page, url)
        remaining = timeout
        try:
            self._drive_loop(persona, page, done, timeout, automation, adapter, remaining)
        finally:
            self._traces[persona] = list(automation.trace)                          # state names only: for the sign-in check report

    def _drive_loop(self, persona: str, page: Any, done: threading.Event, timeout: float, automation: EntraSignInAutomation, adapter: PlaywrightPage, remaining: float) -> None:
        while remaining > 0 and not done.is_set():
            started = time.monotonic()
            try:
                automation.step(adapter)
                page.wait_for_timeout(int(POLL_SECONDS * 1000))
            except SignInFailure:
                raise
            except Exception as exc:  # noqa: BLE001 - e.g. the window was closed; the message is masked and never carries the page
                first = (str(exc).splitlines() or [""])[0]
                raise SignInFailure(persona, BROWSER_ERROR, f"the browser stopped while signing in (state '{automation.last_state}'): {redact(first)[:160]}") from None
            remaining -= max(POLL_SECONDS, time.monotonic() - started)
        if not done.is_set():
            raise SignInFailure(persona, TIMEOUT, f"no redirect to the workbench after {timeout:.0f} s (last state '{automation.last_state}', states {automation.trace[-8:]})", final=False)

    def close(self) -> None:
        def _close() -> None:
            for ctx in self._contexts.values():
                try:
                    ctx.close()
                except Exception:  # noqa: BLE001
                    pass
            self._contexts.clear()
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:  # noqa: BLE001
                    pass
                self._pw = None
            for p in self._profiles:                                # session cookies of the demo users do not outlive the run
                shutil.rmtree(p, ignore_errors=True)
            self._profiles.clear()
        if self._thread is not None:
            try:
                self._call(_close)
            finally:
                self._q.put(None)
                self._thread = None
        else:
            _close()
