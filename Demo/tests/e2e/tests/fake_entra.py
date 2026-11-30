"""A local HTML fixture that mimics the Entra sign-in flow of a persona with a Temporary Access Pass (no network, no Azure): user name page, account picker, password page with the
"Other ways to sign in" link, the "Sign-in options" list with "Use a Temporary Access Pass", the pass page, "Stay signed in?" (English and French), and the error states (wrong or expired
pass, Conditional Access block, an endless loop, a transient error, a page the runner cannot answer, the consent page).

It is NOT Entra: it reproduces the structure the unattended sign-in matches on (element ids and names of the real page, visible text, hidden error containers), so the state machine and the
Playwright adapter are exercised end to end in a real browser. The "workbench origin" the flow redirects to is never served: the driver aborts that request (as in the real run).
"""

from __future__ import annotations

import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FR = {
    "signin": "Se connecter", "next": "Suivant", "pwd_title": "Entrer le mot de passe", "other": "Autres façons de se connecter", "options": "Options de connexion",
    "use_tap": "Utiliser un Pass d’accès temporaire", "tap_title": "Entrer votre Pass d’accès temporaire", "tap_label": "Pass d’accès temporaire", "kmsi": "Rester connecté ?",
    "yes": "Oui", "no": "Non", "pick": "Choisir un compte", "another": "Utiliser un autre compte", "bad_tap": "Votre Pass d’accès temporaire n’est pas valide. AADSTS500133",
}
EN = {
    "signin": "Sign in", "next": "Next", "pwd_title": "Enter password", "other": "Other ways to sign in", "options": "Sign-in options",
    "use_tap": "Use a Temporary Access Pass", "tap_title": "Enter your Temporary Access Pass", "tap_label": "Temporary Access Pass", "kmsi": "Stay signed in?",
    "yes": "Yes", "no": "No", "pick": "Pick an account", "another": "Use another account", "bad_tap": "Your Temporary Access Pass is incorrect. AADSTS500133",
}


def _page(title: str, body: str) -> bytes:
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title><style>body{{font-family:sans-serif}}</style></head><body>"
            f"<div id='lightbox'>{body}</div></body></html>").encode("utf-8")


class FakeEntra:
    """``flow`` selects the scenario: classic, classic_fr, direct_tap, picker, prefilled, wrong_tap, expired, ca_block, loop, transient, approve_only, consent, no_tap_option,
    kmsi_yes_only (a 'Stay signed in?' page without a No button), password_only, slow, and the first-sign-in interrupts after the pass: reg_nudge / reg_nudge_fr (a registration nudge with a skip
    link), reg_nudge_loop (it never goes away), reg_required (mandatory, no skip), password_change."""

    def __init__(self, flow: str, *, expected_tap: str, workbench_origin: str = "http://localhost:59999") -> None:
        self.flow, self.expected_tap, self.workbench_origin = flow, expected_tap, workbench_origin
        self.t = FR if flow.endswith("_fr") else EN
        self.typed_usernames: list[str] = []
        self.typed_taps: list[str] = []
        self.kmsi_answers: list[str] = []
        self.authorize_hits = 0
        self.tap_posts = 0
        self.skips = 0
        self.state = ""
        self.login_hint = ""
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    # ------------------------------------------------------------------ lifecycle
    def __enter__(self) -> "FakeEntra":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()

    def authorize_url(self, upn: str, state: str = "STATE1") -> str:
        q = urllib.parse.urlencode({"login_hint": upn, "state": state, "prompt": "login", "redirect_uri": self.workbench_origin})
        return f"{self.base}/authorize?{q}"

    # ------------------------------------------------------------------ pages
    def username_page(self, prefill: str = "") -> bytes:
        t = self.t
        return _page(t["signin"], f"<h1>{t['signin']}</h1><div id='usernameError' style='display:none'>That Microsoft account doesn't exist</div>"
                                  f"<form method='post' action='/username'><input type='hidden' name='ctx' value='x'>"
                                  f"<input type='email' name='loginfmt' id='i0116' value='{prefill}' placeholder='Email, phone, or Skype'>"
                                  f"<a href='/options' id='sso-options'>{t['options']}</a>"
                                  f"<input type='submit' id='idSIButton9' value='{t['next']}'></form>")

    def password_page(self, with_link: bool = True) -> bytes:
        t = self.t
        link = f"<a href='/options' id='signInAnotherWay'>{t['other']}</a>" if with_link else ""
        return _page(t["pwd_title"], f"<h1>{t['pwd_title']}</h1><form method='post' action='/password'><input type='password' name='passwd' id='i0118' aria-label='Password'>"
                                     f"{link}<input type='submit' id='idSIButton9' value='{t['signin']}'></form>")

    def options_page(self) -> bytes:
        t = self.t
        if self.flow == "plain_chooser":                                         # list entries that are plain styled boxes with a click handler: no role, no tabindex
            return _page(t["options"], f"<h1>{t['options']}</h1><div class='row' onclick=\"location='/fido'\"><div>Face, fingerprint, PIN or security key</div></div>"
                                       f"<div class='row' onclick=\"location='/tap'\"><div>{t['use_tap']}</div></div>")
        return _page(t["options"], f"<h1>{t['options']}</h1><div role='list'><div role='button' tabindex='0' data-test-id='fido' onclick=\"location='/fido'\">Face, fingerprint, PIN or security key</div>"
                                   f"<div role='button' tabindex='0' data-test-id='tap' onclick=\"location='/tap'\">{t['use_tap']}</div></div>")

    def tap_page(self, error: str = "") -> bytes:
        t = self.t
        err = f"<div id='idTD_Error' role='alert'>{error}</div>" if error else ""
        return _page(t["tap_title"], f"<h1>{t['tap_title']}</h1>{err}<form method='post' action='/tap'>"
                                     f"<input type='password' name='accesspass' id='idTxtBx_SAOTCC_OTC' aria-label='{t['tap_label']}' placeholder='{t['tap_label']}'>"
                                     f"<input type='submit' id='idSIButton9' value='{t['signin']}'></form>")

    def kmsi_page(self, with_no: bool = True) -> bytes:
        t = self.t
        no = f"<input type='submit' name='answer' id='idBtn_Back' value='{t['no']}'>" if with_no else ""
        return _page(t["kmsi"], f"<h1>{t['kmsi']}</h1><p>Do this to reduce the number of times you are asked to sign in.</p><form method='post' action='/kmsi'>"
                                f"<input type='checkbox' id='KmsiCheckboxField' name='dsa'> <label for='KmsiCheckboxField'>Don't show this again</label>"
                                f"{no}<input type='submit' name='answer' id='idSIButton9' value='{t['yes']}'></form>")

    def picker_page(self, upn: str) -> bytes:
        t = self.t
        return _page(t["pick"], f"<h1>{t['pick']}</h1><div role='listitem'><div role='button' tabindex='0' data-test-id='{upn}' onclick=\"location='/tap'\">{upn}</div></div>"
                                f"<div role='button' tabindex='0' id='otherTile' onclick=\"location='/username-page'\">{t['another']}</div>")

    def error_page(self, text: str) -> bytes:
        return _page("Sign in", f"<h1>Sign in</h1><div id='service_exception_message' role='alert'>{text}</div>")

    # ------------------------------------------------------------------ http
    def _redirect(self, handler: BaseHTTPRequestHandler) -> None:
        """The last step of ESTS is a page that navigates the browser to the redirect URI with a script (a navigation the driver's route sees; Playwright's Chromium does not surface a
        plain 302 hop of a continued request to ``route`` handlers, so the real Entra flow must be, and has been, of this kind)."""
        target = f"{self.workbench_origin}/?code=FAKECODE&state={self.state}"
        body = _page("Redirecting", f"<p>Redirecting...</p><script>location.replace({target!r})</script>")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def _after_tap(self) -> tuple[str, bytes | None]:
        """What follows an accepted pass: ``("page", html)`` or ``("redirect", None)``."""
        if self.flow in ("direct_tap", "picker", "prefilled"):
            return "redirect", None
        if self.flow in ("reg_nudge", "reg_nudge_fr", "reg_nudge_loop", "reg_required"):
            return "page", self.registration_page()
        if self.flow == "password_change":
            return "page", _page("Update your password", "<h1>Update your password</h1><p>You need to update your password because this is the first time you are signing in.</p>"
                                                          "<form method='post' action='/pwchange'><input type='password' name='oldPassword' aria-label='Current password'>"
                                                          "<input type='password' name='newPassword' aria-label='New password'><input type='submit' id='idSIButton9' value='Sign in'></form>")
        return "page", self.kmsi_page(with_no=self.flow != "kmsi_yes_only")

    def registration_page(self) -> bytes:
        """The authentication-methods registration interrupt: a nudge with a skip link (``btnAskLater`` as on the real page), or the mandatory page with no way out."""
        if self.flow == "reg_required":
            return _page("More information required", "<h1>More information required</h1><p>Your organization needs more information to keep your account secure</p>"
                                                      "<form method='post' action='/register'><input type='submit' id='idSubmit_ProofUp_Redirect' value='Next'></form>")
        fr = self.flow == "reg_nudge_fr"
        title = "Protégez votre compte" if fr else "Keep your account secure"
        skip = "Ignorer pour l’instant" if fr else "Skip for now"
        nxt = "Suivant" if fr else "Next"
        return _page(title, f"<h1>{title}</h1><p>Microsoft Authenticator</p><form method='post' action='/register'><input type='submit' id='idSIButton9' value='{nxt}'></form>"
                            f"<a href='/skip-get' id='btnAskLater'>{skip} (14 jours)</a>")

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                return

            def _send(self, body: bytes, status: int = 200) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _form(self) -> dict[str, str]:
                n = int(self.headers.get("Content-Length") or 0)
                return dict(urllib.parse.parse_qsl(self.rfile.read(n).decode("utf-8")))

            def do_GET(self) -> None:  # noqa: N802
                p = urllib.parse.urlparse(self.path)
                q = dict(urllib.parse.parse_qsl(p.query))
                with outer._lock:
                    if p.path == "/authorize":
                        outer.authorize_hits += 1
                        outer.state = q.get("state", "")
                        outer.login_hint = q.get("login_hint", "")
                        f = outer.flow
                        if f == "transient" and outer.authorize_hits == 1:
                            return self._send(outer.error_page("Something went wrong. Please try again later. AADSTS90033"))
                        if f == "picker":
                            return self._send(outer.picker_page(outer.login_hint))
                        if f == "consent":
                            return self._send(_page("Permissions requested", "<h1>Permissions requested</h1><p>needs permission to access resources</p><input type='submit' value='Accept'>"))
                        return self._send(outer.username_page(prefill=outer.login_hint if f == "prefilled" else ""))
                    if p.path == "/skip-get":
                        outer.skips += 1
                        return self._send(outer.registration_page() if outer.flow == "reg_nudge_loop" else outer.kmsi_page())
                    if p.path == "/username-page":
                        return self._send(outer.username_page())
                    if p.path == "/options":
                        return self._send(outer.options_page())
                    if p.path == "/tap":
                        return self._send(outer.tap_page())
                    if p.path == "/fido":
                        return self._send(outer.error_page("This method is not available"))
                self._send(_page("Not found", "nothing here"), 404)

            def do_POST(self) -> None:  # noqa: N802
                p = urllib.parse.urlparse(self.path)
                form = self._form()
                with outer._lock:
                    f = outer.flow
                    if p.path == "/username":
                        outer.typed_usernames.append(form.get("loginfmt", ""))
                        if f == "ca_block":
                            return self._send(outer.error_page("Access has been blocked by Conditional Access policies. AADSTS53003"))
                        if f == "approve_only":
                            return self._send(_page("Approve sign in request", "<h1>Approve sign in request</h1><p>Open your Authenticator app and approve the request.</p>"))
                        if f == "terms_of_use":
                            return self._send(_page("Terms of use", "<h1>Terms of use</h1><p>Please read the new corporate notice.</p>"))
                        if f == "slow":
                            return self._send(_page("Please wait", "<h1>Please wait</h1><script>setTimeout(()=>location='/tap',1500)</script>"))
                        if f in ("direct_tap", "prefilled"):
                            return self._send(outer.tap_page())
                        if f == "no_tap_option" or f == "password_only":
                            return self._send(outer.password_page(with_link=False))
                        return self._send(outer.password_page())
                    if p.path == "/tap":
                        outer.tap_posts += 1
                        outer.typed_taps.append(form.get("accesspass", ""))
                        if f == "loop":
                            return self._send(outer.username_page())
                        if f == "expired":
                            return self._send(outer.tap_page("Your Temporary Access Pass has expired. AADSTS500133"))
                        if form.get("accesspass") != outer.expected_tap:
                            return self._send(outer.tap_page(outer.t["bad_tap"]))
                        kind, html = outer._after_tap()
                        if kind == "redirect":
                            return outer._redirect(self)
                        return self._send(html or b"")
                    if p.path == "/kmsi":
                        outer.kmsi_answers.append(form.get("answer", ""))
                        return outer._redirect(self)
                self._send(_page("Not found", "nothing here"), 404)

        return H
