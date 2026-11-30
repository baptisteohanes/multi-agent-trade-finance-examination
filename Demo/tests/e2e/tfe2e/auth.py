"""Persona sign-in: how the runner obtains a user token for a persona (interfaces section 4.4; decision D14, ``signingMethod = recorded-interactive``).

Two providers:

* :class:`InteractiveProvider` (default). A **headed browser** opens the Entra authorize endpoint for the workbench registration (authorization code with PKCE, redirect URI =
  the workbench origin, which is the registered single-page-application redirect). The **operator completes sign-in and MFA** for that demo user at the keyboard; the runner
  intercepts the redirect back to the workbench origin (so the SPA never consumes the code), and redeems the code itself with an ``Origin`` header, as a browser would.
  A first sign-in uses ``prompt=login`` alone; a step-up uses ``prompt=login`` with a **positive** ``max_age`` (default 180 s, ``TF_STEPUP_MAX_AGE``; ``0``/``off`` = no ``max_age``), so ``auth_time``
  is fresh. ``max_age=0`` is never sent: it cannot be satisfied after the credential step, so Entra loops back to the credential prompt (observed with a Temporary Access Pass). The returned
  token's ``auth_time`` is checked (at most ``STEP_UP_FRESH_SECONDS``) and an old one is refused. The runner never types or sees a password. With ``--auto-sign-in`` the runner
  also types the user name and the persona's **Temporary Access Pass** into the Entra page itself, at the first sign-in and at every step-up (:mod:`tfe2e.signin`: the passes come over stdin
  from the operator-only DPAPI file, live in memory only and are masked everywhere); the server-side 300 s step-up rule is unchanged.
* :class:`RopcProvider` (opt-in only: ``--signing ropc-optin`` plus ``--i-have-a-ca-exclusion``). The password flow against the dormant ``tf-demo-smoke`` public client, usable only if
  the tenant owner granted a Conditional Access MFA exclusion for the demo-user group. Passwords come from a :class:`CredentialSource` (a SecureString prompt or a DPAPI file read
  by the PowerShell wrapper, handed over a pipe), live in memory only, and are never written, logged, put in an environment variable or on a command line.

Tokens are cached per persona for the run, in memory. A cached token is reused for a step-up only while its ``auth_time`` is younger than ``STEP_UP_FRESH_SECONDS``
(the services refuse anything older than 300 s; the margin covers the time between acquisition and use).
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from .config import RunConfig, require_tenant_id, require_upn_domain
from .http import ApiClient
from .personas import PERSONAS, Persona
from .util import Clock, jwt_claims, redact

STEP_UP_FRESH_SECONDS = 200          # services accept 300 s (+60 s skew); 200 s leaves time to use the token
EXPIRY_MARGIN_SECONDS = 120


class AuthError(RuntimeError):
    pass


@dataclass
class Token:
    persona: str
    access_token: str = field(repr=False)
    expires_at: float
    auth_time: float | None
    oid: str | None = None
    roles: tuple[str, ...] = ()
    acquired_at: float = 0.0

    def age_seconds(self, now: float) -> float | None:
        """Seconds since the user authenticated (``auth_time``); ``None`` when the token has no such claim."""
        return None if self.auth_time is None else max(0.0, now - self.auth_time)

    def fresh_for_step_up(self, now: float) -> bool:
        age = self.age_seconds(now)
        return age is not None and age <= STEP_UP_FRESH_SECONDS and now < self.expires_at - EXPIRY_MARGIN_SECONDS

    def usable(self, now: float) -> bool:
        return now < self.expires_at - EXPIRY_MARGIN_SECONDS

    def __repr__(self) -> str:                                      # never show the token value
        return f"Token(persona={self.persona!r}, oid={self.oid!r}, expires_at={self.expires_at:.0f}, auth_time={self.auth_time})"


def token_from_response(persona: str, payload: Mapping[str, object], now: float) -> Token:
    access = payload.get("access_token")
    if not isinstance(access, str) or access.count(".") != 2:
        raise AuthError("the token endpoint did not return an access token")
    claims = jwt_claims(access)
    expires_in = payload.get("expires_in")
    exp = float(claims["exp"]) if isinstance(claims.get("exp"), (int, float)) else now + (float(expires_in) if isinstance(expires_in, (int, float, str)) and str(expires_in).isdigit() else 3000)
    auth_time = claims.get("auth_time")
    if not isinstance(auth_time, (int, float)):
        iat = claims.get("iat")
        auth_time = float(iat) if isinstance(iat, (int, float)) else now          # a fresh token request: iat is the best available proxy; recorded as such in the evidence
    roles = claims.get("roles") or []
    return Token(persona, access, exp, float(auth_time), str(claims.get("oid") or "") or None, tuple(r for r in roles if isinstance(r, str)), now)


class TokenProvider(Protocol):
    mode: str

    def get(self, persona: str, *, step_up: bool = False) -> Token: ...


# ---------------------------------------------------------------------------------------------------------------- PKCE and the authorize URL
def pkce_pair(rng: Callable[[int], bytes] = secrets.token_bytes) -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(rng(48)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorize_url(cfg: RunConfig, *, upn: str, challenge: str, state: str, nonce: str, interactive_login: bool = True, step_up: bool = False) -> str:
    """The Entra authorize URL. ``prompt=login`` forces the credential step (and so a fresh ``auth_time``) for every interactive sign-in. ``max_age`` is sent only for a step-up
    and always as a *positive* number of seconds (``cfg.stepup_max_age``): ``max_age=0`` can never be satisfied once the user has authenticated, so Entra re-evaluates the request
    after the credential step (Temporary Access Pass, MFA, KMSI) and sends the user back to the credential prompt, endlessly. ``cfg.stepup_max_age == 0`` sends ``prompt=login`` alone."""
    q = {
        "client_id": cfg.workbench_client_id, "response_type": "code", "redirect_uri": cfg.workbench_redirect_uri, "response_mode": "query",
        "scope": f"{cfg.workbench_scope} openid profile", "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
        "login_hint": upn,
    }
    if interactive_login:
        q["prompt"] = "login"
        if step_up and cfg.stepup_max_age > 0:
            q["max_age"] = str(cfg.stepup_max_age)
    return f"https://login.microsoftonline.com/{require_tenant_id(cfg)}/oauth2/v2.0/authorize?" + urllib.parse.urlencode(q)


def parse_redirect(url: str, *, expected_state: str, redirect_uri: str) -> str:
    """The authorization code of the redirect the browser was sent to, after checking origin, state and error parameters."""
    parsed = urllib.parse.urlparse(url)
    target = urllib.parse.urlparse(redirect_uri)
    if (parsed.scheme, parsed.netloc) != (target.scheme, target.netloc):
        raise AuthError("the redirect did not return to the workbench origin")
    params = urllib.parse.parse_qs(parsed.query)
    if "error" in params:
        raise AuthError(redact(f"sign-in refused: {params['error'][0]} {params.get('error_description', [''])[0][:120]}"))
    if params.get("state", [""])[0] != expected_state:
        raise AuthError("state mismatch in the sign-in redirect")
    code = params.get("code", [""])[0]
    if not code:
        raise AuthError("no authorization code in the sign-in redirect")
    return code


class BrowserDriver(Protocol):
    """The headed browser. ``authorize`` shows ``url`` to the operator (``message`` explains whom to sign in as), waits until the browser is redirected to ``redirect_prefix`` and
    returns that URL without letting the page load it. With ``auto`` (an :class:`~tfe2e.signin.AutoSignInRequest`, only under ``--auto-sign-in``) the driver types the user name and the
    Temporary Access Pass itself instead of waiting for the operator. ``close`` ends every browser context and deletes its profile."""

    def authorize(self, persona: str, url: str, redirect_prefix: str, message: str, timeout: float, *, auto: Any = None) -> str: ...
    def close(self) -> None: ...


class InteractiveProvider:
    mode = "recorded-interactive"

    def __init__(self, cfg: RunConfig, http: ApiClient, driver: BrowserDriver, *, clock: Clock | None = None, notify: Callable[[str], None] | None = None,
                 sign_in_timeout: float = 600.0, taps: Any = None) -> None:
        self._cfg, self._http, self._driver = cfg, http, driver
        self._clock = clock or Clock()
        self._notify = notify or (lambda m: None)
        self._timeout = sign_in_timeout
        self._taps = taps                                    # a tfe2e.signin.TapSource under --auto-sign-in, else None (the operator signs in)
        self._failed: dict[str, AuthError] = {}              # persona -> final automatic sign-in failure: not retried (a wrong pass retried only risks a lockout)
        self._tokens: dict[str, Token] = {}
        self._lock = threading.Lock()
        self._operator_lock = threading.Lock()              # one operator, one sign-in at a time

    @property
    def automatic(self) -> bool:
        return self._taps is not None

    def personas_signed_in(self) -> list[str]:
        with self._lock:
            return sorted(self._tokens)

    def get(self, persona: str, *, step_up: bool = False) -> Token:
        now = self._clock.now()
        with self._lock:
            cached = self._tokens.get(persona)
            failed = self._failed.get(persona)
        if cached and ((step_up and cached.fresh_for_step_up(now)) or (not step_up and cached.usable(now))):
            return cached
        if failed is not None:
            raise failed
        with self._operator_lock:
            now = self._clock.now()
            with self._lock:
                cached = self._tokens.get(persona)
            if cached and ((step_up and cached.fresh_for_step_up(now)) or (not step_up and cached.usable(now))):      # another thread signed in while this one waited
                return cached
            return self._sign_in_and_cache(persona, step_up=step_up)

    def reauthenticate(self, persona: str) -> Token:
        """A real step-up sign-in (``prompt=login`` + positive ``max_age``) even when the cached token is still fresh: the sign-in check uses it to prove, per approver persona, that a
        fresh ``auth_time`` can be obtained. The token is cached like any other (a later step-up inside 200 s reuses it). A final failure is remembered like in :meth:`get`."""
        with self._lock:
            failed = self._failed.get(persona)
        if failed is not None:
            raise failed
        with self._operator_lock:
            return self._sign_in_and_cache(persona, step_up=True)

    def _sign_in_and_cache(self, persona: str, *, step_up: bool) -> Token:
        try:
            token = self._sign_in(persona, step_up=step_up)
        except AuthError as exc:
            if getattr(exc, "final", False):
                with self._lock:
                    self._failed[persona] = exc
            raise
        with self._lock:
            self._tokens[persona] = token
        return token

    def trace_of(self, persona: str) -> list[str]:
        """Page-state names of the persona's last unattended sign-in when the driver records them (names only); empty otherwise."""
        fn = getattr(self._driver, "trace_of", None)
        return list(fn(persona)) if callable(fn) else []

    def _sign_in(self, persona: str, *, step_up: bool) -> Token:
        p: Persona = PERSONAS[persona]
        upn = p.upn(require_upn_domain(self._cfg))
        verifier, challenge = pkce_pair()
        state, nonce = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        url = authorize_url(self._cfg, upn=upn, challenge=challenge, state=state, nonce=nonce, step_up=step_up)
        age_note = f"max_age={self._cfg.stepup_max_age}" if self._cfg.stepup_max_age > 0 else "no max_age"
        why = f"step-up re-authentication (prompt=login, {age_note})" if step_up else "first sign-in of the run (prompt=login)"
        if self._taps is not None:
            message = f"Signing in {upn} ({p.title}) automatically with its Temporary Access Pass: {why}."
            self._notify(message)
            request = self._taps.request(persona, upn)
            redirect = self._driver.authorize(persona, url, self._cfg.workbench_redirect_uri, message, self._timeout, auto=request)
        else:
            message = f"Sign in as {upn} ({p.title}) and complete MFA: {why}."
            self._notify(message)
            redirect = self._driver.authorize(persona, url, self._cfg.workbench_redirect_uri, message, self._timeout)
        code = parse_redirect(redirect, expected_state=state, redirect_uri=self._cfg.workbench_redirect_uri)
        body = urllib.parse.urlencode({
            "client_id": self._cfg.workbench_client_id, "grant_type": "authorization_code", "code": code, "redirect_uri": self._cfg.workbench_redirect_uri,
            "code_verifier": verifier, "scope": f"{self._cfg.workbench_scope} openid profile",
        }).encode("ascii")
        r = self._http.request("POST", f"https://login.microsoftonline.com/        {require_tenant_id(self._cfg)}/oauth2/v2.0/token", raw=body, content_type="application/x-www-form-urlencoded",
                               headers={"Origin": self._cfg.workbench_redirect_uri}, retry_5xx=True)
        if r.status != 200:
            data = r.json() if isinstance(r.json(), dict) else {}
            raise AuthError(redact(f"token redemption failed: HTTP {r.status} {data.get('error', '')} {str(data.get('error_description', ''))[:160]}"))
        token = token_from_response(persona, r.json() or {}, self._clock.now())
        self._check_identity(persona, token)
        if step_up:
            age = token.age_seconds(self._clock.now())
            if age is None or age > STEP_UP_FRESH_SECONDS:
                raise AuthError(f"the step-up token for persona '{persona}' has an auth_time of {'unknown age' if age is None else f'{age:.0f} s'} (limit {STEP_UP_FRESH_SECONDS} s; "
                                "the services refuse anything older than 300 s): Entra reused the earlier sign-in instead of asking for credentials again, so the token is not used")
        return token

    @staticmethod
    def _check_identity(persona: str, token: Token) -> None:
        """The operator may have signed in as the wrong account: the persona's roles must be on the token."""
        missing = [r for r in PERSONAS[persona].roles if r not in token.roles]
        if missing:
            raise AuthError(f"the account signed in for persona '{persona}' lacks the app role(s) {missing}: the wrong user, or the role assignment is missing")

    def close(self) -> None:
        try:
            self._driver.close()
        finally:
            if self._taps is not None:
                self._taps.clear()                          # the passes leave memory as soon as the run is over


# ---------------------------------------------------------------------------------------------------------------- opt-in password flow
class CredentialSource(Protocol):
    def get(self, persona: str) -> tuple[str, str]:
        """``(upn, password)`` of the persona. Implementations never persist the password."""
        ...


class RopcProvider:
    mode = "ropc-optin"

    def __init__(self, cfg: RunConfig, http: ApiClient, creds: CredentialSource, *, clock: Clock | None = None, acknowledged_ca_exclusion: bool = False) -> None:
        if not acknowledged_ca_exclusion:
            raise AuthError("the password flow is opt-in: pass --i-have-a-ca-exclusion only after the tenant owner granted a Conditional Access MFA exclusion for the demo-user group")
        if not cfg.smoke_client_id:
            raise AuthError("the password flow needs the tf-demo-smoke client ID (created with New-EntraApps -IncludeSmokeClient)")
        self._cfg, self._http, self._creds = cfg, http, creds
        self._clock = clock or Clock()
        self._tokens: dict[str, Token] = {}
        self._lock = threading.Lock()

    def get(self, persona: str, *, step_up: bool = False) -> Token:
        now = self._clock.now()
        with self._lock:
            cached = self._tokens.get(persona)
        if cached and ((step_up and cached.fresh_for_step_up(now)) or (not step_up and cached.usable(now))):
            return cached
        upn, password = self._creds.get(persona)
        body = urllib.parse.urlencode({
            "client_id": self._cfg.smoke_client_id, "grant_type": "password", "username": upn, "password": password,
            "scope": f"{self._cfg.workbench_scope} openid profile",
        }).encode("utf-8")
        del password
        r = self._http.request("POST", f"https://login.microsoftonline.com/        {require_tenant_id(self._cfg)}/oauth2/v2.0/token", raw=body, content_type="application/x-www-form-urlencoded",
                               retry_5xx=True)
        if r.status != 200:
            data = r.json() if isinstance(r.json(), dict) else {}
            raise AuthError(redact(f"password flow refused for '{persona}': HTTP {r.status} {data.get('error', '')} {str(data.get('error_description', ''))[:160]}"))
        token = token_from_response(persona, r.json() or {}, self._clock.now())
        InteractiveProvider._check_identity(persona, token)
        with self._lock:
            self._tokens[persona] = token
        return token

    def close(self) -> None:
        return None


class PromptCredentialSource:
    """Prompts for each persona's password once (``getpass``: nothing is echoed), keeps it in memory for the run."""

    def __init__(self, domain: str, prompt: Callable[[str], str] | None = None) -> None:
        import getpass
        self._domain = domain
        self._prompt = prompt or getpass.getpass
        self._cache: dict[str, str] = {}

    def get(self, persona: str) -> tuple[str, str]:
        upn = PERSONAS[persona].upn(self._domain)
        if persona not in self._cache:
            self._cache[persona] = self._prompt(f"Password for {upn}: ")
        return upn, self._cache[persona]


class StdinCredentialSource:
    """Reads ``{"<persona>": "<password>"}`` once from a pipe the PowerShell wrapper feeds (DPAPI file or SecureString prompt on its side). Never a file, argument or variable."""

    def __init__(self, domain: str, stream: object) -> None:
        import json
        raw = stream.read() if hasattr(stream, "read") else ""        # type: ignore[attr-defined]
        data = json.loads(raw) if raw and raw.strip() else {}
        self._domain = domain
        self._passwords: dict[str, str] = {str(k): str(v) for k, v in data.items()}

    def get(self, persona: str) -> tuple[str, str]:
        if persona not in self._passwords:
            raise AuthError(f"no credential was provided for persona '{persona}'")
        return PERSONAS[persona].upn(self._domain), self._passwords[persona]


class StaticProvider:
    """Test double: hands out pre-built tokens. Used by the unit tests and the fake estate only."""

    mode = "static"

    def __init__(self, tokens: Mapping[str, Token]) -> None:
        self._t = dict(tokens)
        self.step_up_requests: list[str] = []

    def get(self, persona: str, *, step_up: bool = False) -> Token:
        if step_up:
            self.step_up_requests.append(persona)
        return self._t[persona]

    def close(self) -> None:
        return None
