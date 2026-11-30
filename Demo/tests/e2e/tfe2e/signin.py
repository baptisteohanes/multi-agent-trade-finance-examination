"""Unattended Entra sign-in with a Temporary Access Pass (project decision, option A).

Opt-in (``--auto-sign-in`` / ``Run-Scenarios.ps1 -AutoSignIn``). The runner types the persona's user name and **Temporary Access Pass (TAP)** into the Entra sign-in page of the headed Edge
window itself, at the first sign-in and at every step-up. The server side is unchanged: every gate still gets a real, fresh sign-in (``prompt=login`` + positive ``max_age``; the services
refuse an ``auth_time`` older than 300 s). Only the typing moves from the operator to the runner.

Secrets: the TAPs reach this process once, as one JSON object on **stdin** (the PowerShell wrapper reads them from the operator-only DPAPI file; see ``SmokeCommon.ps1``). They are never an
argument, an environment variable, a file, a log line, a result or a screenshot (this code never takes one). A TAP is kept in a :class:`SignInSecret` (masked ``repr``/``str``, not picklable,
zeroed by ``clear``) and registered with :func:`tfe2e.util.register_secret` so :func:`tfe2e.util.redact` masks it even in a browser-library exception message. Python cannot promise to scrub
every copy of a string it handed to the browser; the process lives only for the run.

The sign-in page is driven by a small state machine over a **snapshot** of the page (:data:`SNAPSHOT_JS`: visible inputs and clickable items, the visible error texts, the page text), so the
matching is text/attribute based with English and French fallbacks and does not depend on one element id. States: user name, account picker, "Other ways to sign in" / "Sign-in options",
the method list ("Use a Temporary Access Pass"), the TAP field, "Stay signed in?" (answered **No**), the consent page and the error pages. First-sign-in interrupts of a user that never signed in
before: the authentication-methods registration nudge ("Keep your account secure", answered with its *Skip* / *Ask later* control, a bounded number of times), mandatory registration and the
security-info setup wizard (``REGISTRATION_REQUIRED``: the runner never registers a method), a forced password change (``PASSWORD_CHANGE_REQUIRED``) and a verification page with no TAP option
(``MFA_METHOD_NOT_TAP``). Every loop is bounded (actions, submits of the
same page, restarts, time on an unrecognised page) and ends in a :class:`SignInFailure` with a stable reason code. A wrong, used or expired TAP is final (no retry: a retry only risks a lockout).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Protocol

from .auth import AuthError
from .personas import PERSONAS
from .util import MASK, forget_secret, redact, register_secret

MIN_REMAINING_SECONDS = 1200            # a TAP must stay valid for at least this long after the start of the run (a critical run takes well under that; the margin covers a slow estate)

# Stable failure reasons (the message of a SignInFailure starts with one of them).
TAP_MISSING = "TAP_MISSING"
TAP_EXPIRED = "TAP_EXPIRED"
TAP_REJECTED = "TAP_REJECTED"
CA_BLOCK = "CONDITIONAL_ACCESS_BLOCK"
ACCOUNT_LOCKED = "ACCOUNT_LOCKED"
USER_NOT_FOUND = "USER_NOT_FOUND"
SIGNIN_ERROR = "SIGNIN_ERROR"
SIGNIN_LOOP = "SIGNIN_LOOP"
UNRECOGNISED_PAGE = "UNRECOGNISED_PAGE"
CONSENT_REQUIRED = "CONSENT_REQUIRED"
NO_TAP_OPTION = "NO_TAP_OPTION"
BROWSER_ERROR = "BROWSER_ERROR"
TIMEOUT = "TIMEOUT"
REGISTRATION_REQUIRED = "REGISTRATION_REQUIRED"          # first-sign-in interrupt: Entra insists on registering an authentication method (no way to skip); the runner never registers one
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"    # first-sign-in interrupt: Entra insists on a new password
MFA_METHOD_NOT_TAP = "MFA_METHOD_NOT_TAP"                # a verification page (approve a request, a number, a code) with no Temporary Access Pass option


class SignInFailure(AuthError):
    """An unattended sign-in that cannot continue. ``reason`` is one of the module's codes; ``final`` failures (a refused credential, a block) are not retried for the persona.
    ``trace`` is the list of page-state names the sign-in went through (names only: no text, no value)."""

    def __init__(self, persona: str, reason: str, detail: str, *, final: bool = True, trace: Iterable[str] = ()) -> None:
        who = "automatic sign-in cannot start" if persona == "*" else f"automatic sign-in of persona '{persona}' failed"
        super().__init__(redact(f"{who}: {reason}: {detail}"))
        self.persona, self.reason, self.final = persona, reason, final
        self.trace: list[str] = list(trace)


# ---------------------------------------------------------------------------------------------------------------- the secret and the TAP source
class SignInSecret:
    """A Temporary Access Pass in memory. Masked everywhere it could be printed; zeroed by :meth:`clear`."""

    __slots__ = ("_buf", "_plain")

    def __init__(self, value: str) -> None:
        self._plain = value
        self._buf = bytearray(value.encode("utf-8"))
        register_secret(value)

    def reveal(self) -> str:
        if not self._buf:
            raise AuthError("the Temporary Access Pass was already cleared from memory")
        return bytes(self._buf).decode("utf-8")

    def clear(self) -> None:
        forget_secret(self._plain)
        for i in range(len(self._buf)):
            self._buf[i] = 0
        self._buf = bytearray()
        self._plain = ""

    def __repr__(self) -> str:
        return "SignInSecret(" + MASK + ")"

    __str__ = __repr__

    def __reduce__(self) -> Any:                                    # never pickled, copied into a report or sent to another process
        raise TypeError("a SignInSecret cannot be serialised")

    def __bool__(self) -> bool:
        return bool(self._buf)


@dataclass(frozen=True)
class TapEntry:
    persona: str
    secret: SignInSecret
    expires_at: float | None                                        # epoch seconds (UTC) or None when the file carried no expiry

    def __repr__(self) -> str:
        return f"TapEntry(persona={self.persona!r}, expires_at={self.expires_at})"


@dataclass(frozen=True)
class AutoSignInRequest:
    """What the browser driver needs to sign one persona in. Passed per call; never stored by the driver."""
    persona: str
    upn: str
    secret: SignInSecret
    expires_at: float | None = None

    def __repr__(self) -> str:
        return f"AutoSignInRequest(persona={self.persona!r}, upn={self.upn!r}, secret={MASK})"


def _parse_expiry(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?$", text)
    if not m:
        return None
    base = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    off = m.group(3)
    epoch = base.timestamp()
    if off and off != "Z":
        sign = 1 if off[0] == "+" else -1
        epoch -= sign * (int(off[1:3]) * 3600 + int(off[4:6]) * 60)
    return epoch


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class TapSource:
    """The persona -> TAP table of the run, in memory only."""

    def __init__(self, entries: Mapping[str, TapEntry], *, now: Callable[[], float] = time.time) -> None:
        self._entries = dict(entries)
        self._now = now

    @classmethod
    def from_json(cls, raw: str, *, now: Callable[[], float] = time.time) -> "TapSource":
        """``{"<persona>": {"tap": "...", "expiresUtc": "2026-12-01T10:00:00Z"}}`` (what the PowerShell wrapper pipes in). A parse error never echoes the content."""
        try:
            data = json.loads(raw) if raw and raw.strip() else {}
        except ValueError:
            raise AuthError("the Temporary Access Pass input is not valid JSON (it must come from Run-Scenarios.ps1 -AutoSignIn)") from None
        if not isinstance(data, dict):
            raise AuthError("the Temporary Access Pass input must be a JSON object of persona -> {tap, expiresUtc}")
        entries: dict[str, TapEntry] = {}
        for persona, item in data.items():
            if persona not in PERSONAS or not isinstance(item, dict):
                continue
            tap = item.get("tap")
            if not isinstance(tap, str) or not tap.strip():
                continue
            entries[persona] = TapEntry(persona, SignInSecret(tap.strip()), _parse_expiry(item.get("expiresUtc")))
        return cls(entries, now=now)

    @classmethod
    def from_stream(cls, stream: Any, *, now: Callable[[], float] = time.time) -> "TapSource":
        if hasattr(stream, "isatty") and stream.isatty():
            raise AuthError("--auto-sign-in reads the Temporary Access Passes from a pipe: start the runner with Run-Scenarios.ps1 -AutoSignIn (it reads the operator-only DPAPI file)")
        return cls.from_json(stream.read() if hasattr(stream, "read") else "", now=now)

    def personas(self) -> list[str]:
        return sorted(self._entries)

    def problems(self, personas: Iterable[str], *, min_remaining: float = MIN_REMAINING_SECONDS) -> dict[str, list[str]]:
        now = self._now()
        out: dict[str, list[str]] = {"missing": [], "expired": [], "expiring": [], "no_expiry": []}
        for p in sorted(set(personas)):
            e = self._entries.get(p)
            if e is None or not e.secret:
                out["missing"].append(p)
            elif e.expires_at is None:
                out["no_expiry"].append(p)
            elif e.expires_at <= now:
                out["expired"].append(f"{p} (expired {_iso(e.expires_at)})")
            elif e.expires_at < now + min_remaining:
                out["expiring"].append(f"{p} (expires {_iso(e.expires_at)})")
        return {k: v for k, v in out.items() if v}

    def require(self, personas: Iterable[str], *, min_remaining: float = MIN_REMAINING_SECONDS) -> None:
        """Raise one :class:`AuthError` listing every persona without a TAP or with an expired one (before any browser or estate call)."""
        bad = self.problems(personas, min_remaining=min_remaining)
        if not bad:
            return
        parts = []
        if "missing" in bad:
            parts.append("no Temporary Access Pass for: " + ", ".join(bad["missing"]))
        if "expired" in bad:
            parts.append("expired: " + ", ".join(bad["expired"]))
        if "expiring" in bad:
            parts.append(f"expiring within {int(min_remaining // 60)} minutes: " + ", ".join(bad["expiring"]))
        if "no_expiry" in bad:
            parts.append("no recorded expiry (the DPAPI file predates this feature): " + ", ".join(bad["no_expiry"]))
        raise SignInFailure("*", TAP_MISSING if "missing" in bad else TAP_EXPIRED,
                            "; ".join(parts) + ". Re-issue them into the DPAPI file: New-EntraUsers.ps1 -EnvironmentName <env> -NotifyEmail <mailbox> -IssueTap -IncludeSmokeClient "
                                               "(it replaces every existing pass; add -OnlyPersonas to limit it)")

    def request(self, persona: str, upn: str) -> AutoSignInRequest:
        e = self._entries.get(persona)
        if e is None or not e.secret:
            raise SignInFailure(persona, TAP_MISSING, "no Temporary Access Pass was provided for this persona")
        if e.expires_at is not None and e.expires_at <= self._now():
            raise SignInFailure(persona, TAP_EXPIRED, f"its Temporary Access Pass expired {_iso(e.expires_at)}; re-issue it with New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient")
        return AutoSignInRequest(persona, upn, e.secret, e.expires_at)

    def clear(self) -> None:
        for e in self._entries.values():
            e.secret.clear()
        self._entries.clear()

    def __repr__(self) -> str:
        return f"TapSource(personas={self.personas()})"


# ---------------------------------------------------------------------------------------------------------------- the page: snapshot, matching, actions
SNAPSHOT_JS = r"""() => {
  const visible = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  document.querySelectorAll('[data-tfe2e]').forEach((e) => e.removeAttribute('data-tfe2e'));
  const clean = (t, n) => (t || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const items = [];
  let n = 0;
  const sel = 'input, button, a, select, [role=button], [role=link], [role=option], [role=radio], [role=menuitem], [role=listitem], [role=tab], [tabindex], [data-test-id]';
  for (const e of document.querySelectorAll(sel)) {
    if (!visible(e)) continue;
    const tag = e.tagName.toLowerCase();
    const type = (e.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'hidden') continue;
    n += 1;
    e.setAttribute('data-tfe2e', String(n));
    const isInput = tag === 'input';
    const labels = isInput && e.labels ? Array.from(e.labels).map((l) => l.innerText).join(' ') : '';
    items.push({
      i: n, tag, type, id: e.id || '', name: e.getAttribute('name') || '', role: e.getAttribute('role') || '',
      text: clean(isInput ? (['submit', 'button'].includes(type) ? e.value : '') : (e.innerText || e.textContent), 160),
      aria: clean(e.getAttribute('aria-label'), 120), placeholder: clean(e.getAttribute('placeholder'), 120), label: clean(labels, 120),
      testid: e.getAttribute('data-test-id') || '', filled: isInput ? (e.value || '').length > 0 : false,
      value: (isInput && (e.getAttribute('name') === 'loginfmt' || type === 'email')) ? clean(e.value, 120) : '',
    });
  }
  const tapRe = /temporary access pass|acc[eè]s temporaire/i;
  for (const e of document.querySelectorAll('div, span, li, td, p')) {         // fallback: a list entry that is only a styled box with a click handler (no role, no tabindex)
    if (e.hasAttribute('data-tfe2e') || e.closest('[data-tfe2e]') || !visible(e) || e.children.length > 3) continue;
    if (Array.from(e.children).some((c) => tapRe.test(c.innerText || ''))) continue;       // the deepest box that holds the text, not a container around the whole list
    const t = clean(e.innerText || e.textContent, 160);
    if (!t || t.length > 100 || !tapRe.test(t)) continue;
    n += 1;
    e.setAttribute('data-tfe2e', String(n));
    items.push({ i: n, tag: e.tagName.toLowerCase(), type: '', id: e.id || '', name: '', role: 'fallback', text: t, aria: '', placeholder: '', label: '', testid: '', filled: false, value: '' });
  }
  const errors = [];
  for (const e of document.querySelectorAll('[role=alert], [id*="error" i], .alert-error')) {
    if (!visible(e)) continue;
    const t = clean(e.innerText || e.textContent, 2000);
    if (!t || t.length > 300 || errors.includes(t)) continue;      // a container that holds the whole page is not a message
    errors.push(t);
  }
  return { path: location.hostname + location.pathname, title: clean(document.title, 120), text: clean(document.body ? document.body.innerText : '', 3000), errors: errors.slice(0, 5), items };
}"""


class PageAdapter(Protocol):
    """What the state machine needs from a page. The Playwright implementation lives in :mod:`tfe2e.browser`; the tests bring their own."""

    def snapshot(self) -> dict[str, Any] | None: ...
    def click(self, ref: int) -> None: ...
    def fill(self, ref: int, text: str) -> None: ...
    def press_enter(self, ref: int) -> None: ...
    def restart(self) -> None: ...


def _rx(p: str) -> "re.Pattern[str]":
    return re.compile(p, re.IGNORECASE)


TAP_RE = _rx(r"temporary access pass|acc[eè]s temporaire")
OTHER_WAYS_RE = _rx(r"other ways to sign in|sign[- ]in options|sign in another way|sign in with another|use a different (method|way)|try another way|i can.?t use my|"
                    r"autres? (fa[cç]ons?|moyens?) de (se|vous) connecter|options de connexion|(se|vous) connecter autrement|utiliser une autre m[eé]thode|essayer une autre|"
                    r"je ne peux pas utiliser|autres? m[eé]thodes?")
NEXT_RE = _rx(r"^(next|suivant|sign in|se connecter|connexion|verify|v[eé]rifier|continue|continuer|submit|envoyer)$")
KMSI_RE = _rx(r"stay signed in|keep me signed in|rester connect[eé]|garder.{0,20}connect|maintenir la connexion")
NO_RE = _rx(r"^(no|non)$")
PICKER_RE = _rx(r"pick an account|choose an account|choisir un compte|s[eé]lectionner un compte")
USE_ANOTHER_RE = _rx(r"use another account|utiliser un autre compte")
CONSENT_RE = _rx(r"permissions requested|needs permission to|autorisations demand[eé]es|r[eé]viser les autorisations")
ACCEPT_RE = _rx(r"^(accept|accepter)$")
AADSTS_RE = re.compile(r"AADSTS(\d{4,7})")
CA_RE = _rx(r"AADSTS53\d{3}|conditional access|acc[eè]s conditionnel|has been blocked|a [eé]t[eé] bloqu[eé]|acc[eè]s bloqu[eé]|access has been blocked")
LOCKED_RE = _rx(r"AADSTS50053|account is locked|compte est verrouill[eé]|temporarily locked|too many")
NOT_FOUND_RE = _rx(r"AADSTS50034|AADSTS50020|couldn.?t find an account|doesn.?t exist|n.existe pas|introuvable")
EXPIRED_RE = _rx(r"expired|expir[eé]")
TRANSIENT_RE = _rx(r"something went wrong|try again later|r[eé]essayer plus tard|une erreur s.est produite|temporarily unavailable|AADSTS(90033|90100|90300|90114)")

PASSWORD_NAMES = {"passwd", "password", "passwordinput"}
SKIP_INPUT_TYPES = {"checkbox", "radio", "submit", "button", "image", "reset", "hidden", "email"}

# First-sign-in interrupts (a user that never completed an Entra sign-in before): authentication-methods registration and a forced password change.
PASSWORD_CHANGE_RE = _rx(r"update your password|change your password|you need to (update|change) your password|mettre [àa] jour votre mot de passe|modifier votre mot de passe|changer votre mot de passe")
REG_REQUIRED_RE = _rx(r"more information required|(needs|need|requires) more information to keep your account secure|more information is required|plus d.informations requises|a besoin de plus d.informations|informations suppl[eé]mentaires requises")
REG_NUDGE_RE = _rx(r"keep your account secure|improve your sign-?ins?|set up microsoft authenticator|prot[eé]gez votre compte|s[eé]curiser votre compte|garder votre compte s[eé]curis[eé]|"
                   r"am[eé]liorez vos connexions|configur(er|ez) microsoft authenticator")
SKIP_RE = _rx(r"^(skip\b|not now|ask me later|ask later|remind me later|maybe later|ignorer\b|pas maintenant|me le demander plus tard|me rappeler plus tard|plus tard)")
SKIP_IDS = {"btnAskLater"}                                       # the "Skip for now (N days until this is required)" link of the registration interrupt (text matching stays the primary rule)
WIZARD_PATH_RE = _rx(r"mysignins\.microsoft\.com|aka\.ms/mfasetup|mfasetup|proofup|/securityinfo")      # the security-info setup wizard (never driven: the runner does not register methods)
MFA_RE = _rx(r"approve sign.?in request|approve a request on my|check your (authenticator|phone|app)|open your authenticator|enter the number|number you see|verify your identity|"
             r"v[eé]rifier votre identit[eé]|approuv\w+ la demande|consultez votre application|ouvrez votre application|(entrez|saisissez) le num[eé]ro|we.?ve sent (a )?(text|code)|enter code|saisir le code")


def _norm(s: str) -> str:
    return s.replace("\u2019", "'").replace("\u2018", "'")


def _item_text(it: Mapping[str, Any]) -> str:
    return _norm(" ".join(str(it.get(k) or "") for k in ("text", "aria", "label", "placeholder"))).strip()


def _is_input(it: Mapping[str, Any]) -> bool:
    return it.get("tag") == "input"


def classify(snap: Mapping[str, Any], upn: str) -> tuple[str, dict[str, Any]]:
    """The state of the sign-in page and what to act on: ``(state, facts)``. States: ``error``, ``kmsi``, ``consent``, ``password_change``, ``picker``, ``tap``, ``username``, ``chooser``,
    ``reg_skip`` (a skippable registration nudge), ``registration_required``, ``other_ways``, ``password`` (a password page with no way out), ``mfa_method`` (a verification page with no
    Temporary Access Pass option) and ``unknown``. Pure: a dict in, a verdict out."""
    items: list[Mapping[str, Any]] = list(snap.get("items") or [])
    text = _norm(str(snap.get("text") or ""))
    title = _norm(str(snap.get("title") or ""))
    errors = [_norm(str(e)) for e in (snap.get("errors") or []) if str(e).strip()]
    head = title + " " + text[:500]
    if errors:
        return "error", {"errors": errors}
    clickables = [it for it in items if not _is_input(it) or it.get("type") in ("submit", "button")]
    if KMSI_RE.search(head) or any(it.get("id") == "KmsiCheckboxField" for it in items):
        no = next((it for it in clickables if NO_RE.match(_item_text(it))), None) or next((it for it in clickables if it.get("id") == "idBtn_Back"), None)
        return "kmsi", {"no": no}
    if CONSENT_RE.search(head):
        return "consent", {}
    if PASSWORD_CHANGE_RE.search(head):
        return "password_change", {}
    if PICKER_RE.search(head):
        mine = next((it for it in clickables if upn.lower() in (_item_text(it) + " " + str(it.get("testid") or "")).lower()), None)
        other = next((it for it in clickables if USE_ANOTHER_RE.search(_item_text(it)) or it.get("id") == "otherTile"), None)
        return "picker", {"mine": mine, "other": other}
    text_inputs = [it for it in items if _is_input(it) and it.get("type") not in SKIP_INPUT_TYPES and it.get("name") != "loginfmt"]
    tap_input = None
    for it in text_inputs:
        attrs = " ".join(str(it.get(k) or "") for k in ("name", "aria", "placeholder", "label", "id"))
        if str(it.get("name")) == "accesspass" or TAP_RE.search(_norm(attrs)):
            tap_input = it
            break
    if tap_input is None:
        for it in text_inputs:
            if str(it.get("name")).lower() not in PASSWORD_NAMES and TAP_RE.search(head):
                tap_input = it
                break
    if tap_input is not None:
        return "tap", {"input": tap_input, "next": _next_button(clickables)}
    username = next((it for it in items if _is_input(it) and (it.get("name") == "loginfmt" or it.get("type") == "email")), None)
    if username is not None:
        return "username", {"input": username, "next": _next_button(clickables)}
    chooser = next(iter(sorted((it for it in clickables if TAP_RE.search(_item_text(it))), key=lambda it: it.get("role") == "fallback")), None)
    if chooser is not None:
        return "chooser", {"item": chooser}
    reg = _registration(snap, title, text, clickables)
    if reg is not None:
        return reg
    other = next((it for it in clickables if it.get("id") in ("signInAnotherWay", "idA_PWD_SwitchToCredPicker") or OTHER_WAYS_RE.search(_item_text(it))), None)
    if other is not None:
        return "other_ways", {"item": other, "has_password": any(str(it.get("name")).lower() in PASSWORD_NAMES for it in text_inputs)}
    if any(str(it.get("name")).lower() in PASSWORD_NAMES for it in text_inputs):
        return "password", {}
    if MFA_RE.search(head):
        return "mfa_method", {}
    return "unknown", {}


def _registration(snap: Mapping[str, Any], title: str, text: str, clickables: list[Mapping[str, Any]]) -> tuple[str, dict[str, Any]] | None:
    """The authentication-methods registration interrupts. ``reg_skip`` when the page offers a way to skip (the runner clicks it); ``registration_required`` when it does not, or on the security-info
    setup wizard (``mysignins`` / ``aka.ms/mfasetup``), which the runner never drives. ``None`` for any other page. Evaluated after the TAP prompt and the TAP option, so it never hides them."""
    on_wizard = bool(WIZARD_PATH_RE.search(str(snap.get("path") or "")))
    body = title + " " + text[:800]
    if not (on_wizard or REG_REQUIRED_RE.search(body) or REG_NUDGE_RE.search(body)):
        return None
    skip = next((it for it in clickables if it.get("id") in SKIP_IDS or SKIP_RE.match(_item_text(it))), None)
    if skip is not None and not on_wizard:
        return "reg_skip", {"skip": skip}
    return "registration_required", {"on_wizard": on_wizard, "skippable": skip is not None}


def _next_button(clickables: list[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    for it in clickables:
        if it.get("id") == "idSIButton9":
            return it
    for it in clickables:
        if it.get("type") == "submit":
            return it
    for it in clickables:
        if NEXT_RE.match(_item_text(it)):
            return it
    return None


def classify_error(errors: list[str], *, after_tap: bool, expired_by_clock: bool) -> tuple[str, str, bool]:
    """``(reason, detail, transient)`` of the visible error texts. The AADSTS code is always named; the page text is kept short (and masked) for the diagnosis."""
    joined = " | ".join(errors)
    code = AADSTS_RE.search(joined)
    code_s = f"AADSTS{code.group(1)}" if code else "no AADSTS code on the page"
    snippet = redact(joined)[:160]
    if CA_RE.search(joined):
        return CA_BLOCK, f"Conditional Access refused the sign-in ({code_s}): '{snippet}'", False
    if LOCKED_RE.search(joined):
        return ACCOUNT_LOCKED, f"the account is locked or throttled ({code_s}): '{snippet}'; wait before retrying and check the pass", False
    if NOT_FOUND_RE.search(joined) and not after_tap:
        return USER_NOT_FOUND, f"Entra does not know this user name ({code_s}): '{snippet}'", False
    if TRANSIENT_RE.search(joined):
        return SIGNIN_ERROR, f"Entra answered with a transient error ({code_s}): '{snippet}'", True
    if after_tap:
        if expired_by_clock or EXPIRED_RE.search(joined):
            return TAP_EXPIRED, f"the Temporary Access Pass is expired or already used up ({code_s}): '{snippet}'; re-issue it with New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient", False
        return TAP_REJECTED, f"the sign-in page refused the Temporary Access Pass ({code_s}): '{snippet}'; it is wrong, replaced by a later -IssueTap, or not yet valid", False
    return SIGNIN_ERROR, f"the sign-in page shows an error ({code_s}): '{snippet}'", False


# ---------------------------------------------------------------------------------------------------------------- the state machine
class EntraSignInAutomation:
    """Drives one authorize round trip for one persona. ``step`` is called every few hundred milliseconds by the browser driver until the redirect to the workbench is captured; it
    acts at most once per call, never blocks, and raises :class:`SignInFailure` when the flow cannot continue."""

    def __init__(self, req: AutoSignInRequest, *, clock: Callable[[], float] = time.monotonic, epoch: Callable[[], float] = time.time, settle: float = 2.5, unknown_grace: float = 30.0,
                 max_actions: int = 30, max_tap_submits: int = 3, max_username_submits: int = 3, max_restarts: int = 2, max_action_errors: int = 8, max_skips: int = 3,
                 mfa_grace: float = 8.0) -> None:
        self._req, self._clock, self._epoch = req, clock, epoch
        self._settle, self._grace, self._mfa_grace = settle, unknown_grace, mfa_grace
        self._max_actions, self._max_tap, self._max_user, self._max_restarts, self._max_errors, self._max_skips = (max_actions, max_tap_submits, max_username_submits, max_restarts,
                                                                                                                      max_action_errors, max_skips)
        self.actions = 0
        self.tap_submits = 0
        self.username_submits = 0
        self.restarts = 0
        self.action_errors = 0
        self.skips = 0
        self.last_state = "start"
        self.trace: list[str] = []                                   # state names only: no text, no value
        self._unknown_since: float | None = None
        self._mfa_since: float | None = None
        self._last_sig: tuple[Any, ...] | None = None
        self._last_at = -1e9

    # -------------------------------------------------------------- helpers
    def _fail(self, reason: str, detail: str, *, final: bool = True) -> SignInFailure:
        return SignInFailure(self._req.persona, reason, detail, final=final, trace=self.trace)

    def _note(self, state: str) -> None:
        self.last_state = state
        if not self.trace or self.trace[-1] != state:
            self.trace.append(state)
            del self.trace[:-40]

    def _act(self, fn: Callable[[], None], what: str) -> None:
        self.actions += 1
        if self.actions > self._max_actions:
            raise self._fail(SIGNIN_LOOP, f"{self._max_actions} actions on the sign-in pages without reaching the workbench (last state '{self.last_state}', states {self.trace[-8:]}): "
                                         "Entra keeps asking again, check the authorize request (max_age) and the account")
        try:
            fn()
        except SignInFailure:
            raise
        except Exception as exc:  # noqa: BLE001 - the page changed under the action: the next snapshot decides
            self.action_errors += 1
            first = (str(exc).splitlines() or [""])[0]
            if self.action_errors > self._max_errors:
                raise self._fail(BROWSER_ERROR, f"the browser rejected {what} {self.action_errors} times: {redact(first)[:160]}") from None

    # -------------------------------------------------------------- one step
    def step(self, page: PageAdapter) -> str:
        snap = page.snapshot()
        if not snap:
            self._note("loading")
            return "loading"
        state, facts = classify(snap, self._req.upn)
        now = self._clock()
        if state == "mfa_method":
            self._note("mfa_method")
            self._unknown_since = None
            if self._mfa_since is None:
                self._mfa_since = now
            elif now - self._mfa_since > self._mfa_grace:                 # a list that is still rendering is not yet a verdict
                raise self._fail(MFA_METHOD_NOT_TAP, f"the sign-in asks for a verification step ('{redact(str(snap.get('title') or ''))[:80]}' on '{snap.get('path')}') and offers no Temporary "
                                                     "Access Pass option: the runner cannot approve a request or type a code. Is the Temporary Access Pass method enabled for this user "
                                                     "(tenant Authentication methods policy, TAP-allowed persona group) and was the pass issued with New-EntraUsers.ps1 -IssueTap?")
            return "mfa_method"
        self._mfa_since = None
        if state == "unknown":
            self._note("unknown")
            if self._unknown_since is None:
                self._unknown_since = now
            elif now - self._unknown_since > self._grace:
                raise self._fail(UNRECOGNISED_PAGE, f"no known sign-in step on '{snap.get('path')}' (title '{redact(str(snap.get('title') or ''))[:80]}') for {self._grace:.0f} s; "
                                                    "this is probably an MFA method or a registration page the runner cannot answer")
            return "unknown"
        self._unknown_since = None
        self._note(state)
        if state == "error":
            self._on_error(page, facts["errors"])
            return "error"
        sig = (snap.get("path"), state, tuple(i.get("id") or i.get("name") or i.get("text") for i in snap.get("items", []))[:12])
        if sig == self._last_sig and now - self._last_at < self._settle:
            return "waiting"                                         # the page has not reacted to the last action yet
        self._last_sig, self._last_at = sig, now
        getattr(self, f"_do_{state}")(page, facts)
        return state

    # -------------------------------------------------------------- states
    def _submit(self, page: PageAdapter, nxt: Mapping[str, Any] | None, field: Mapping[str, Any]) -> None:
        if nxt is not None:
            self._act(lambda: page.click(int(nxt["i"])), "the Next/Sign in button")
        else:
            self._act(lambda: page.press_enter(int(field["i"])), "Enter")

    def _do_username(self, page: PageAdapter, f: dict[str, Any]) -> None:
        self.username_submits += 1
        if self.username_submits > self._max_user:
            raise self._fail(SIGNIN_LOOP, f"the user name page came back {self.username_submits - 1} times after the user name was entered (states {self.trace[-8:]})")
        field = f["input"]
        if str(field.get("value") or "").strip().lower() != self._req.upn.lower():
            self._act(lambda: page.fill(int(field["i"]), self._req.upn), "the user name field")
        self._submit(page, f["next"], field)

    def _do_picker(self, page: PageAdapter, f: dict[str, Any]) -> None:
        target = f["mine"] or f["other"]
        if target is None:
            raise self._fail(UNRECOGNISED_PAGE, "the account picker lists neither this user nor 'Use another account'")
        self._act(lambda: page.click(int(target["i"])), "the account tile")

    def _do_other_ways(self, page: PageAdapter, f: dict[str, Any]) -> None:
        self._act(lambda: page.click(int(f["item"]["i"])), "'Other ways to sign in'")

    def _do_chooser(self, page: PageAdapter, f: dict[str, Any]) -> None:
        self._act(lambda: page.click(int(f["item"]["i"])), "'Use a Temporary Access Pass'")

    def _do_password(self, page: PageAdapter, f: dict[str, Any]) -> None:
        raise self._fail(NO_TAP_OPTION, "the page asks for a password and offers no 'Other ways to sign in' / 'Sign-in options' link or Temporary Access Pass option: "
                                        "is the Temporary Access Pass method enabled for this user (tenant TAP policy, persona group)?")

    def _do_tap(self, page: PageAdapter, f: dict[str, Any]) -> None:
        self.tap_submits += 1
        if self.tap_submits > self._max_tap:
            raise self._fail(SIGNIN_LOOP, f"the Temporary Access Pass prompt came back after the pass was entered ({self.tap_submits - 1} times) without an error: Entra loops (a request "
                                          "with max_age=0 can never be satisfied) or the pass was not accepted silently")
        field = f["input"]
        secret = self._req.secret
        self._act(lambda: page.fill(int(field["i"]), secret.reveal()), "the Temporary Access Pass field")
        self._submit(page, f["next"], field)

    def _do_kmsi(self, page: PageAdapter, f: dict[str, Any]) -> None:
        no = f["no"]
        if no is None:
            raise self._fail(UNRECOGNISED_PAGE, "'Stay signed in?' has no 'No' button the runner can find")
        self._act(lambda: page.click(int(no["i"])), "'No' on 'Stay signed in?'")

    def _do_consent(self, page: PageAdapter, f: dict[str, Any]) -> None:
        raise self._fail(CONSENT_REQUIRED, "Entra asks this user to consent to the workbench's permissions: an administrator must grant the consent (New-EntraApps.ps1) before the runner can sign in")

    def _do_reg_skip(self, page: PageAdapter, f: dict[str, Any]) -> None:
        self.skips += 1
        if self.skips > self._max_skips:
            raise self._fail(REGISTRATION_REQUIRED, self._registration_help(f"the authentication-methods registration prompt came back {self.skips - 1} times after 'skip' was chosen"))
        skip = f["skip"]
        self._act(lambda: page.click(int(skip["i"])), "'Skip for now' on the registration prompt")

    def _do_registration_required(self, page: PageAdapter, f: dict[str, Any]) -> None:
        what = ("the security-info setup wizard (mysignins / aka.ms/mfasetup) is open" if f.get("on_wizard")
                else "Entra requires this user to register an authentication method and offers no way to skip")
        raise self._fail(REGISTRATION_REQUIRED, self._registration_help(what))

    def _registration_help(self, what: str) -> str:
        return (f"{what}. The runner never registers a method. Either sign in once as {self._req.upn} by hand (without -AutoSignIn) and choose 'Skip for now' / 'Ask later', or have the tenant administrator "
                "put the persona group in the Temporary Access Pass-allowed group and EXCLUDE it from the registration campaign (Entra > Protection > Authentication methods > Registration campaign) "
                "and from any 'require MFA registration' / 'Register security information' policy (security defaults or Conditional Access)")

    def _do_password_change(self, page: PageAdapter, f: dict[str, Any]) -> None:
        raise self._fail(PASSWORD_CHANGE_REQUIRED, f"Entra asks {self._req.upn} to set a new password. A Temporary Access Pass sign-in should not meet this page (New-EntraUsers.ps1 creates the "
                                                    "users with forceChangePasswordNextSignIn=false): an administrator reset or a tenant password policy forced it. Check the user in Entra "
                                                    "(clear the forced change) or sign in once by hand (without -AutoSignIn) to set a password. The runner never sets one")

    # -------------------------------------------------------------- errors
    def _on_error(self, page: PageAdapter, errors: list[str]) -> None:
        after_tap = self.tap_submits > 0
        exp = self._req.expires_at
        reason, detail, transient = classify_error(errors, after_tap=after_tap, expired_by_clock=exp is not None and exp <= self._epoch())
        if transient and self.restarts < self._max_restarts:
            self.restarts += 1
            self._last_sig = None
            self._act(page.restart, "the restart of the authorize request")
            return
        raise self._fail(reason, detail)
