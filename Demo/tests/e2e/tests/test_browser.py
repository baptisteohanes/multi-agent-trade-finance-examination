"""The Playwright driver, exercised against a fake ``playwright.sync_api`` (no browser, no network): headed window, pop-ups allowed, redirect captured and aborted, one worker thread,
per-persona profiles outside the repository that are deleted at the end."""

from __future__ import annotations

import sys
import threading
import types
from pathlib import Path

import pytest

from tfe2e.auth import AuthError
from tfe2e.browser import PlaywrightDriver


class FakeRoute:
    def __init__(self):
        self.aborted = False

    def abort(self):
        self.aborted = True


class FakeRequest:
    def __init__(self, url):
        self.url = url


class FakePage:
    def __init__(self, ctx, redirect):
        self.ctx, self.redirect = ctx, redirect
        self.threads = set()
        self.titles = []

    def goto(self, url, wait_until=None):
        self.threads.add(threading.get_ident())
        self.ctx.gotos.append(url)
        if self.redirect:
            for pattern, handler in list(self.ctx.routes):
                if pattern.startswith("https://wb.example.test"):
                    route = FakeRoute()
                    self.ctx.routes_hit.append(route)
                    handler(route, FakeRequest(self.redirect))
                    break

    def evaluate(self, js, arg=None):
        self.titles.append(arg)

    def wait_for_timeout(self, ms):
        self.threads.add(threading.get_ident())

    def close(self):
        pass


class FakeCtx:
    def __init__(self, redirect):
        self.routes, self.routes_hit, self.gotos, self.redirect, self.closed, self.pages = [], [], [], redirect, False, []

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    def unroute(self, pattern, handler):
        self.routes = [r for r in self.routes if r != (pattern, handler)]

    def new_page(self):
        p = FakePage(self, self.redirect)
        self.pages.append(p)
        return p

    def close(self):
        self.closed = True


class FakePw:
    def __init__(self, redirect):
        self.redirect, self.launches, self.stopped = redirect, [], False
        outer = self

        class Chromium:
            def launch_persistent_context(self, profile, **kw):
                outer.launches.append((profile, kw))
                ctx = FakeCtx(outer.redirect)
                outer.ctx = ctx
                return ctx
        self.chromium = Chromium()

    def stop(self):
        self.stopped = True


@pytest.fixture
def fake_playwright(monkeypatch):
    state = {"redirect": "https://wb.example.test/?code=C1&state=S1", "pw": None}

    def sync_playwright():
        class Starter:
            def start(self_inner):
                state["pw"] = FakePw(state["redirect"])
                return state["pw"]
        return Starter()
    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = sync_playwright
    pkg = types.ModuleType("playwright")
    pkg.sync_api = mod
    monkeypatch.setitem(sys.modules, "playwright", pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", mod)
    return state


def test_the_redirect_is_captured_and_aborted_in_a_headed_window_with_popups_allowed(fake_playwright, tmp_path):
    d = PlaywrightDriver("demo", profile_root=tmp_path)
    url = d.authorize("examiner", "https://login.microsoftonline.com/x/oauth2/v2.0/authorize?client_id=1", "https://wb.example.test", "Sign in as tf.examiner", 5)
    assert url == "https://wb.example.test/?code=C1&state=S1"
    pw = fake_playwright["pw"]
    profile, kw = pw.launches[0]
    assert kw["headless"] is False and "--disable-popup-blocking" in kw["args"] and kw.get("channel") == "msedge"
    assert Path(profile).parent == tmp_path and Path(profile).name == "browser-examiner"
    assert pw.ctx.routes_hit and pw.ctx.routes_hit[0].aborted                              # the SPA never gets the code
    d.close()


def test_each_persona_has_its_own_profile_and_profiles_are_deleted_at_the_end(fake_playwright, tmp_path):
    d = PlaywrightDriver("demo", profile_root=tmp_path)
    d.authorize("examiner", "https://login.example/a", "https://wb.example.test", "m", 5)
    d.authorize("sharia", "https://login.example/b", "https://wb.example.test", "m", 5)
    pw = fake_playwright["pw"]
    assert {Path(p).name for p, _ in pw.launches} == {"browser-examiner", "browser-sharia"}
    assert all(Path(p).exists() for p, _ in pw.launches)
    d.close()
    assert not any(Path(p).exists() for p, _ in pw.launches) and pw.stopped


def test_all_browser_calls_run_on_one_worker_thread(fake_playwright, tmp_path):
    d = PlaywrightDriver("demo", profile_root=tmp_path)
    seen = set()

    def call(persona):
        d.authorize(persona, "https://login.example/a", "https://wb.example.test", "m", 5)
        seen.add(threading.get_ident())
    ts = [threading.Thread(target=call, args=(p,)) for p in ("examiner", "sharia")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    page_threads = set().union(*(pg.threads for pw in [fake_playwright["pw"]] for pg in pw.ctx.pages)) if fake_playwright["pw"].ctx.pages else set()
    assert len(page_threads) <= 1 and threading.get_ident() not in page_threads
    d.close()


def test_a_sign_in_the_operator_never_finishes_times_out_with_a_clear_error(fake_playwright, tmp_path):
    fake_playwright["redirect"] = None
    d = PlaywrightDriver("demo", profile_root=tmp_path)
    with pytest.raises(AuthError, match="timed out"):
        d.authorize("examiner", "https://login.example/a", "https://wb.example.test", "m", 0.2)
    d.close()


def test_a_missing_playwright_package_gives_an_actionable_message(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    d = PlaywrightDriver("demo", profile_root=tmp_path)
    with pytest.raises(AuthError, match="requirements-browser.in"):
        d.authorize("examiner", "https://login.example/a", "https://wb.example.test", "m", 1)
    d.close()


def test_profiles_live_outside_the_repository_by_default(monkeypatch):
    from tfe2e.browser import _profile_root
    from tfe2e.config import REPO_ROOT
    root = _profile_root("demo")
    assert REPO_ROOT not in root.parents and root.name == "demo" and root.parent.name == "cs22-demo"
