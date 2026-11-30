from __future__ import annotations

import io
import json
import time
import urllib.parse

import pytest

from fake_estate import TENANT, make_jwt, token_for
from tfe2e import auth
from tfe2e.auth import AuthError, InteractiveProvider, PromptCredentialSource, RopcProvider, StdinCredentialSource
from tfe2e.config import RunConfig, require_tenant_id, require_upn_domain
from tfe2e.personas import SettingsError, default_tenant_id, default_upn_domain
from tfe2e.http import ApiClient, Response
from conftest import FakeClock

CFG = RunConfig(environment="t", workbench_url="https://wb.example.test", workbench_client_id="11111111-1111-1111-1111-111111111111", smoke_client_id="22222222-2222-2222-2222-222222222222",
                upn_domain="example.test")


class TokenEndpoint:
    """The Entra token endpoint: records requests; answers with a token for the persona named in the last authorize call."""

    def __init__(self, clock, persona_for=lambda: "examiner", auth_time_offset=0.0, roles_missing=False):
        self.clock, self.persona_for, self.offset, self.roles_missing = clock, persona_for, auth_time_offset, roles_missing
        self.requests = []

    def request(self, method, url, headers, body, timeout):
        form = dict(urllib.parse.parse_qsl((body or b"").decode()))
        self.requests.append({"url": url, "headers": dict(headers), "form": form})
        p = self.persona_for()
        jwt = make_jwt(p, auth_time=self.clock.now() + self.offset, now=self.clock.now(), extra_roles=())
        if self.roles_missing:
            jwt = make_jwt("rm", auth_time=self.clock.now(), now=self.clock.now())
        return Response(200, {}, json.dumps({"access_token": jwt, "expires_in": 3599}).encode())


class FakeDriver:
    def __init__(self, cfg, clock):
        self.cfg, self.clock = cfg, clock
        self.urls, self.messages, self.closed = [], [], False
        self.state_override = None

    def authorize(self, persona, url, redirect_prefix, message, timeout):
        self.urls.append(url)
        self.messages.append(message)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        state = self.state_override or q["state"]
        return f"{redirect_prefix}/?code=CODE123&state={state}"

    def close(self):
        self.closed = True


def provider(persona="examiner", **kw):
    clock = FakeClock()
    ep = TokenEndpoint(clock, persona_for=lambda: persona, **kw)
    drv = FakeDriver(CFG, clock)
    http = ApiClient(ep, clock=clock)
    return InteractiveProvider(CFG, http, drv, clock=clock), ep, drv, clock


def test_pkce_challenge_matches_the_verifier():
    v, c = auth.pkce_pair()
    import base64
    import hashlib
    assert c == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    assert len(v) >= 43 and v != auth.pkce_pair()[0]


def test_unset_tenant_settings_raise_the_azd_env_set_message(monkeypatch):
    """The demo carries no tenant of its own: an unset AZURE_TENANT_ID or DEMO_TENANT_DOMAIN stops the reader with the variable name and the command that sets it, and never echoes a value."""
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    monkeypatch.delenv("DEMO_TENANT_DOMAIN", raising=False)
    cfg = RunConfig(environment="t", workbench_url="https://wb.example.test")
    assert cfg.tenant_id == "" and cfg.upn_domain == ""
    for fn, name in ((default_tenant_id, "AZURE_TENANT_ID"), (default_upn_domain, "DEMO_TENANT_DOMAIN"), (lambda: require_tenant_id(cfg), "AZURE_TENANT_ID"), (lambda: require_upn_domain(cfg), "DEMO_TENANT_DOMAIN")):
        with pytest.raises(SettingsError, match=f"azd env set {name}"):
            fn()
    problems = cfg.validate(need_estate=True)
    assert any("azd env set AZURE_TENANT_ID" in p for p in problems) and any("azd env set DEMO_TENANT_DOMAIN" in p for p in problems)
    monkeypatch.setenv("AZURE_TENANT_ID", "<TENANT_ID>")                  # a placeholder counts as unset
    with pytest.raises(SettingsError):
        default_tenant_id()
    monkeypatch.setenv("AZURE_TENANT_ID", TENANT)
    monkeypatch.setenv("DEMO_TENANT_DOMAIN", "x-tenant.onmicrosoft.com")
    assert default_tenant_id() == TENANT and RunConfig().upn_domain == "x-tenant.onmicrosoft.com" and RunConfig().tenant_id == TENANT


def test_authorize_url_forces_a_fresh_login_for_the_right_user():
    url = auth.authorize_url(CFG, upn="tf.examiner@example.test", challenge="CH", state="S", nonce="N")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    assert q["prompt"] == "login" and "max_age" not in q and q["login_hint"] == "tf.examiner@example.test"       # first sign-in: prompt=login alone
    assert q["redirect_uri"] == "https://wb.example.test" and q["code_challenge_method"] == "S256" and q["response_type"] == "code"
    assert q["scope"].startswith("api://tf-workbench-demo/access_as_user")
    assert url.startswith(f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/authorize?")


def test_step_up_authorize_url_has_a_positive_max_age_never_zero():
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(auth.authorize_url(CFG, upn="u@example.test", challenge="C", state="S", nonce="N", step_up=True)).query))
    assert q["prompt"] == "login" and q["max_age"] == "180" and int(q["max_age"]) > 0
    off = RunConfig(workbench_url="https://wb.example.test", stepup_max_age=0)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(auth.authorize_url(off, upn="u@example.test", challenge="C", state="S", nonce="N", step_up=True)).query))
    assert q["prompt"] == "login" and "max_age" not in q
    custom = RunConfig(workbench_url="https://wb.example.test", stepup_max_age=90)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(auth.authorize_url(custom, upn="u@example.test", challenge="C", state="S", nonce="N", step_up=True)).query))
    assert q["max_age"] == "90"


def test_stepup_max_age_setting_is_validated_and_read_from_the_environment():
    from tfe2e.config import stepup_max_age_from_env
    assert stepup_max_age_from_env(None, 180) == 180 and stepup_max_age_from_env("  ", 180) == 180
    assert stepup_max_age_from_env("120", 180) == 120 and stepup_max_age_from_env("off", 180) == 0 and stepup_max_age_from_env("NONE", 180) == 0
    with pytest.raises(ValueError):
        stepup_max_age_from_env("-5", 180)
    assert not any("stepup_max_age" in p for p in RunConfig(stepup_max_age=0).validate(need_estate=False))
    assert not any("stepup_max_age" in p for p in RunConfig(stepup_max_age=180).validate(need_estate=False))
    assert any("stepup_max_age" in p for p in RunConfig(stepup_max_age=5).validate(need_estate=False))
    assert any("stepup_max_age" in p for p in RunConfig(stepup_max_age=300).validate(need_estate=False))


def test_redirect_parsing_checks_origin_state_and_errors():
    ok = auth.parse_redirect("https://wb.example.test/?code=abc&state=S", expected_state="S", redirect_uri="https://wb.example.test")
    assert ok == "abc"
    with pytest.raises(AuthError, match="state"):
        auth.parse_redirect("https://wb.example.test/?code=abc&state=X", expected_state="S", redirect_uri="https://wb.example.test")
    with pytest.raises(AuthError, match="origin"):
        auth.parse_redirect("https://evil.example/?code=abc&state=S", expected_state="S", redirect_uri="https://wb.example.test")
    with pytest.raises(AuthError, match="AADSTS"):
        auth.parse_redirect("https://wb.example.test/?error=access_denied&error_description=AADSTS50079+MFA&state=S", expected_state="S", redirect_uri="https://wb.example.test")


def test_interactive_sign_in_redeems_the_code_with_pkce_and_an_origin_header():
    p, ep, drv, clock = provider()
    tok = p.get("examiner")
    req = ep.requests[0]
    assert req["form"]["grant_type"] == "authorization_code" and req["form"]["code"] == "CODE123" and req["form"]["code_verifier"]
    assert req["headers"]["Origin"] == "https://wb.example.test"
    assert "password" not in req["form"]
    assert tok.roles == ("Examiner",) and "tf.examiner@example.test" in drv.messages[0] and "first sign-in" in drv.messages[0]
    assert "Bearer" not in repr(tok) and tok.access_token not in repr(tok)


def test_a_cached_token_is_reused_until_a_step_up_needs_a_fresher_one():
    p, ep, drv, clock = provider()
    p.get("examiner")
    p.get("examiner")
    assert len(ep.requests) == 1                                           # plain reuse
    p.get("examiner", step_up=True)
    assert len(ep.requests) == 1                                           # still fresh enough for a step-up (age < 200 s)
    clock.sleep(auth.STEP_UP_FRESH_SECONDS + 5)
    p.get("examiner")
    assert len(ep.requests) == 1                                           # a plain call still reuses it
    t2 = p.get("examiner", step_up=True)
    assert len(ep.requests) == 2 and "step-up" in drv.messages[-1]         # now the operator signs in again (prompt=login, max_age=180)
    assert "max_age=180" in drv.urls[-1] and "max_age=0" not in drv.urls[-1] and "max_age" not in drv.urls[0]
    assert t2.age_seconds(clock.now()) < 5


def test_a_stale_step_up_token_is_refused_with_a_clear_message():
    p, ep, drv, clock = provider(auth_time_offset=-400)                    # Entra reused the old sign-in: auth_time 400 s old
    p.get("examiner")                                                      # first sign-in does not enforce freshness (a plain token)
    clock.sleep(auth.STEP_UP_FRESH_SECONDS + 5)
    with pytest.raises(AuthError, match=r"step-up token.*auth_time.*not used"):
        p.get("examiner", step_up=True)


def test_a_token_near_expiry_is_replaced():
    p, ep, drv, clock = provider()
    p.get("examiner")
    clock.sleep(3600 - auth.EXPIRY_MARGIN_SECONDS + 10)
    p.get("examiner")
    assert len(ep.requests) == 2


def test_the_wrong_account_is_detected_by_its_roles():
    p, ep, drv, clock = provider(roles_missing=True)
    with pytest.raises(AuthError, match="lacks the app role"):
        p.get("examiner")


def test_a_state_mismatch_stops_the_sign_in():
    p, ep, drv, clock = provider()
    drv.state_override = "forged"
    with pytest.raises(AuthError, match="state"):
        p.get("examiner")
    assert ep.requests == []


def test_the_password_flow_is_opt_in_only():
    clock = FakeClock()
    http = ApiClient(TokenEndpoint(clock), clock=clock)
    with pytest.raises(AuthError, match="opt-in"):
        RopcProvider(CFG, http, PromptCredentialSource("example.test", prompt=lambda p: "x"))
    cfg2 = RunConfig(workbench_url="https://wb.example.test", workbench_client_id="1" * 36)
    with pytest.raises(AuthError, match="tf-demo-smoke"):
        RopcProvider(cfg2, http, PromptCredentialSource("example.test", prompt=lambda p: "x"), acknowledged_ca_exclusion=True)


def test_the_password_flow_sends_the_password_once_to_entra_and_keeps_it_out_of_repr_and_logs():
    clock = FakeClock()
    ep = TokenEndpoint(clock, persona_for=lambda: "compliance")
    http = ApiClient(ep, clock=clock)
    asked = []
    creds = PromptCredentialSource("example.test", prompt=lambda p: (asked.append(p), "Sup3r-Secret-Pass!")[1])
    rp = RopcProvider(CFG, http, creds, clock=clock, acknowledged_ca_exclusion=True)
    t = rp.get("compliance")
    rp.get("compliance")
    assert len(ep.requests) == 1 and ep.requests[0]["form"]["grant_type"] == "password" and ep.requests[0]["form"]["client_id"] == CFG.smoke_client_id
    assert ep.requests[0]["form"]["username"] == "tf.compliance@example.test"
    assert len(asked) == 1 and "Sup3r-Secret-Pass!" not in repr(t) and "Sup3r" not in repr(rp.__dict__.get("_tokens"))
    assert "Sup3r-Secret-Pass!" not in redact_text(f"password=Sup3r-Secret-Pass! failed")


def redact_text(s):
    from tfe2e.util import redact
    return redact(s)


def test_stdin_credentials_come_from_a_pipe_and_unknown_personas_fail():
    src = StdinCredentialSource("example.test", io.StringIO(json.dumps({"examiner": "pw-1"})))
    assert src.get("examiner") == ("tf.examiner@example.test", "pw-1")
    with pytest.raises(AuthError):
        src.get("auditor")


def test_a_refused_password_flow_error_never_echoes_the_password():
    clock = FakeClock()

    class Refuse:
        def request(self, *a):
            return Response(400, {}, json.dumps({"error": "invalid_grant", "error_description": "AADSTS50079: MFA required for password=Hunter2!Hunter2"}).encode())
    rp = RopcProvider(CFG, ApiClient(Refuse(), clock=clock), StdinCredentialSource("example.test", io.StringIO('{"examiner":"Hunter2!Hunter2"}')), clock=clock, acknowledged_ca_exclusion=True)
    with pytest.raises(AuthError) as e:
        rp.get("examiner")
    assert "Hunter2" not in str(e.value) and "AADSTS50079" in str(e.value)


def test_token_age_uses_auth_time_not_issue_time():
    now = time.time()
    t = token_for("examiner", auth_time=now - 250, now=now)
    assert not t.fresh_for_step_up(now) and t.usable(now)
    assert token_for("examiner", auth_time=now - 10, now=now).fresh_for_step_up(now)
