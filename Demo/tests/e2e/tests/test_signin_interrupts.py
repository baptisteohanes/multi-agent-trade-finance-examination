"""First-sign-in interrupts of the unattended sign-in (registration nudge / mandatory registration / security-info wizard, forced password change, a verification page without a Temporary
Access Pass option), the sign-in check (``tfe2e signin-check``) and the generic per-persona plumbing for all 11 personas. No browser, no network, no Azure."""

from __future__ import annotations

import io
import json
import time
import urllib.parse

import pytest

from conftest import FakeClock
from tfe2e import cli, signin
from tfe2e.auth import AuthError, InteractiveProvider
from tfe2e.http import ApiClient
from tfe2e.personas import GATE_ROLE, PERSONAS, effective_roles, step_up_personas
from tfe2e.scenarios import load_scenarios, personas_needed
from tfe2e.signin import (MFA_METHOD_NOT_TAP, PASSWORD_CHANGE_REQUIRED, REGISTRATION_REQUIRED, UNRECOGNISED_PAGE, AutoSignInRequest, EntraSignInAutomation, SignInFailure,
                          SignInSecret, TapSource, classify)
from tfe2e import signincheck
from tfe2e.signincheck import SignInRecord, reason_of, sign_in_personas, write_report
from fake_estate import make_jwt
from test_auth import CFG, TokenEndpoint
from test_autosignin import KMSI, OPTIONS, PASSWORD, TAP, TAPPAGE, UPN, USERNAME, ScriptedPage, automation, item, run_steps, snap, tap_json


@pytest.fixture(autouse=True)
def _clean_registry():
    yield
    from tfe2e.util import clear_registered_secrets
    clear_registered_secrets()


NUDGE = snap([item(1, "input", type="submit", id="idSIButton9", text="Next"), item(2, "a", id="btnAskLater", text="Skip for now (14 days until this is required)")],
             text="Keep your account secure Microsoft Authenticator", title="Keep your account secure")
NUDGE_FR = snap([item(1, "input", type="submit", id="idSIButton9", text="Suivant"), item(2, "a", text="Ignorer pour l’instant (14 jours)")], text="Protégez votre compte Microsoft Authenticator")
MORE_INFO_SKIPPABLE = snap([item(1, "input", type="submit", text="Next"), item(2, "a", id="btnAskLater", text="Skip for now (3 days until this is required)")],
                           text="More information required Your organization needs more information to keep your account secure")
MORE_INFO = snap([item(1, "input", type="submit", text="Next")], text="More information required Your organization needs more information to keep your account secure")
MORE_INFO_FR = snap([item(1, "input", type="submit", text="Suivant")], text="Plus d’informations requises Votre organisation a besoin de plus d’informations pour protéger votre compte")
PWCHANGE = snap([item(1, "input", type="password", name="oldPassword"), item(2, "input", type="password", name="newPassword"), item(3, "input", type="submit", text="Sign in")],
                text="Update your password You need to update your password because this is the first time you are signing in", title="Update your password")
APPROVE = snap([item(1, "div", text="Approve the request in your app")], text="Approve sign in request", title="Approve sign in request")
NUMBER = snap([item(1, "div", text="Didn't get the number?")], text="Open your Authenticator app and enter the number shown to sign in 42")


@pytest.mark.parametrize("snapshot,state", [
    (NUDGE, "reg_skip"), (NUDGE_FR, "reg_skip"), (MORE_INFO_SKIPPABLE, "reg_skip"),
    (snap([item(1, "input", type="submit", text="Next"), item(2, "a", text="Skip setup")], text="Let's keep your account secure Set up Microsoft Authenticator"), "reg_skip"),
    (snap([item(1, "a", text="Not now")], text="Améliorez vos connexions Configurer Microsoft Authenticator"), "reg_skip"),
    (snap([item(1, "a", text="Me le demander plus tard")], text="Sécuriser votre compte"), "reg_skip"),
    (snap([item(1, "a", text="Remind me later")], text="Improve your sign-ins"), "reg_skip"),
    (MORE_INFO, "registration_required"), (MORE_INFO_FR, "registration_required"),
    (snap([item(1, "input", type="submit", text="Next")], text="Keep your account secure Start by getting the app"), "registration_required"),
    (PWCHANGE, "password_change"),
    (snap([item(1, "input", type="password", name="oldPassword"), item(2, "input", type="submit", text="Se connecter")], text="Mettre à jour votre mot de passe"), "password_change"),
    (APPROVE, "mfa_method"), (NUMBER, "mfa_method"),
    (snap([item(1, "div", text="Texto au +33")], text="Vérifier votre identité"), "mfa_method"),
    (snap([item(1, "div", text="Enter code")], text="We've sent a text message to your phone"), "mfa_method"),
])
def test_the_new_interrupt_pages_are_classified_in_english_and_french(snapshot, state):
    assert classify(snapshot, UPN)[0] == state


def test_the_skip_control_found_is_the_one_to_click_and_known_id_is_enough():
    state, facts = classify(NUDGE, UPN)
    assert state == "reg_skip" and facts["skip"]["id"] == "btnAskLater"
    by_id = snap([item(1, "a", id="btnAskLater", text="Overlooked wording")], text="Keep your account secure")
    assert classify(by_id, UPN)[1]["skip"]["i"] == 1


def test_the_security_info_wizard_is_never_driven_even_when_it_offers_a_skip():
    wizard = dict(NUDGE, path="mysignins.microsoft.com/register")
    state, facts = classify(wizard, UPN)
    assert state == "registration_required" and facts["on_wizard"] and facts["skippable"]
    assert classify(snap([item(1, "div", text="Anything")], text="Hello"), UPN)[0] == "unknown"
    assert classify(dict(snap([item(1, "div", text="Anything")], text="Hello"), path="aka.ms/mfasetup"), UPN)[0] == "registration_required"


def test_a_french_set_up_a_different_method_link_on_a_nudge_is_not_mistaken_for_other_ways_to_sign_in():
    page = snap([item(1, "a", text="Je veux configurer une autre méthode"), item(2, "a", text="Ignorer la configuration")], text="Protégez votre compte")
    state, facts = classify(page, UPN)
    assert state == "reg_skip" and facts["skip"]["i"] == 2


@pytest.mark.parametrize("snapshot,state", [
    (USERNAME, "username"), (PASSWORD, "other_ways"), (OPTIONS, "chooser"), (TAPPAGE, "tap"), (KMSI, "kmsi"),
    (snap([item(1, "input", type="password", name="passwd")], text="Enter password"), "password"),
    (snap([item(1, "input", type="submit", text="Accept")], text="Permissions requested"), "consent"),
    (snap([item(1, "div", text="Anything")], text="Something new"), "unknown"),
    # a verification page that DOES list the pass is still the chooser (the pass is the way out), and a registration banner never hides the pass prompt
    (snap([item(1, role="button", text="Text +33 6"), item(2, role="button", text="Use a Temporary Access Pass")], text="Verify your identity"), "chooser"),
    (snap([item(1, "input", type="password", name="accesspass", aria="Temporary Access Pass"), item(2, "input", type="submit", text="Sign in")], text="Keep your account secure Enter your Temporary Access Pass"), "tap"),
    (snap([item(1, "a", text="I can't use my Microsoft Authenticator app right now")], text="Approve sign in request"), "other_ways"),
])
def test_existing_states_still_classify_the_same_way_and_a_way_out_beats_a_dead_end(snapshot, state):
    assert classify(snapshot, UPN)[0] == state


def test_an_error_text_still_wins_over_an_interrupt_page():
    assert classify(snap(NUDGE["items"], text="Keep your account secure", errors=["AADSTS50076 something"]), UPN)[0] == "error"


# ---------------------------------------------------------------------------------------------------------------- the state machine
def test_a_skippable_nudge_is_answered_with_its_skip_control_once_and_the_flow_goes_on():
    auto, _ = automation()
    page = ScriptedPage([TAPPAGE, NUDGE, KMSI])
    assert run_steps(auto, page, 3) == ["tap", "reg_skip", "kmsi"]
    assert page.actions == [("fill", 1, "<tap>"), ("click", 2), ("click", 2), ("click", 1)]       # the pass, Next of the pass page, SKIP (2) not Next (1), No
    assert auto.skips == 1 and auto.trace == ["tap", "reg_skip", "kmsi"]


def test_a_nudge_that_keeps_coming_back_fails_after_a_bounded_number_of_skips_with_the_registration_reason():
    auto, _ = automation(max_skips=3, max_actions=99)
    page = ScriptedPage([NUDGE])
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 20)
    assert e.value.reason == REGISTRATION_REQUIRED and e.value.final and "came back 3 times" in str(e.value)
    assert [a for a in page.actions if a == ("click", 2)] == [("click", 2)] * 3
    assert e.value.trace == ["reg_skip"] and UPN in str(e.value)


@pytest.mark.parametrize("snapshot", [MORE_INFO, MORE_INFO_FR, dict(NUDGE, path="mysignins.microsoft.com/register")])
def test_mandatory_registration_and_the_setup_wizard_fail_fast_with_an_actionable_message_and_register_nothing(snapshot):
    auto, _ = automation()
    page = ScriptedPage([snapshot])
    with pytest.raises(SignInFailure) as e:
        auto.step(page)
    msg = str(e.value)
    assert e.value.reason == REGISTRATION_REQUIRED and e.value.final and page.actions == []
    assert "never registers a method" in msg and UPN in msg and "Skip for now" in msg and "registration campaign" in msg and "EXCLUDE" in msg and TAP not in msg


def test_a_forced_password_change_fails_fast_and_types_nothing():
    auto, _ = automation()
    page = ScriptedPage([PWCHANGE])
    with pytest.raises(SignInFailure) as e:
        auto.step(page)
    assert e.value.reason == PASSWORD_CHANGE_REQUIRED and e.value.final and page.actions == [] and "never sets one" in str(e.value) and TAP not in str(e.value)


def test_a_verification_page_without_a_pass_option_fails_only_after_the_grace_so_a_list_that_is_still_rendering_is_not_a_verdict():
    auto, _ = automation(mfa_grace=10.0)                                     # the fixture's clock moves 3 s per step
    page = ScriptedPage([APPROVE, APPROVE, APPROVE, APPROVE, OPTIONS])
    assert run_steps(auto, page, 3) == ["mfa_method"] * 3
    page2 = ScriptedPage([APPROVE])
    auto2, _ = automation(mfa_grace=10.0)
    with pytest.raises(SignInFailure) as e:
        run_steps(auto2, page2, 10)
    assert e.value.reason == MFA_METHOD_NOT_TAP and e.value.final and page2.actions == [] and "Temporary Access Pass option" in str(e.value) and TAP not in str(e.value)


def test_a_verification_page_that_gains_a_pass_option_is_answered_as_the_chooser():
    auto, _ = automation(mfa_grace=10.0)
    page = ScriptedPage([APPROVE, snap([item(1, role="button", text="Use a Temporary Access Pass")], text="Verify your identity")])
    assert run_steps(auto, page, 2) == ["mfa_method", "chooser"]
    assert page.actions == [("click", 1)]


def test_the_unrecognised_page_reason_is_kept_for_pages_that_are_none_of_the_known_interrupts():
    auto, _ = automation(unknown_grace=6.0)
    page = ScriptedPage([snap([item(1, "div", text="Read the notice")], text="New corporate notice", title="Terms of use")])
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 10)
    assert e.value.reason == UNRECOGNISED_PAGE and e.value.trace[-1] == "unknown"


def test_every_failure_carries_the_state_names_it_went_through_and_nothing_else():
    auto, _ = automation()
    page = ScriptedPage([USERNAME, MORE_INFO])
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 5)
    assert e.value.trace == ["username", "registration_required"]


# ---------------------------------------------------------------------------------------------------------------- generic plumbing for all 11 personas
ALL = sorted(PERSONAS)


def test_the_critical_scenarios_need_all_eleven_personas_and_each_has_an_upn_and_a_role():
    crit = personas_needed(load_scenarios(critical_only=True))
    assert crit == ALL and len(ALL) == 11
    for p in ALL:
        assert PERSONAS[p].upn("example.test") == f"tf.{p}@example.test" and PERSONAS[p].roles


def test_the_step_up_personas_are_derived_from_the_gate_signer_and_kill_switch_roles():
    sp = step_up_personas()
    assert sp == ["approver2", "compliance", "examiner", "examlead", "headops", "modelowner", "sharia"]
    assert all(set(PERSONAS[g].roles) & (set(GATE_ROLE.values()) | {"HeadTradeOps", "ModelOwner"}) for g in sp)
    assert not {"tradeops", "payments", "rm", "auditor"} & set(sp)


def test_extra_roles_are_per_persona_and_never_special_cased():
    assert effective_roles("examiner", ("examiner:SecondApprover",)) == ("Examiner", "SecondApprover")
    assert effective_roles("sharia", ("examiner:SecondApprover",)) == ("ShariaBoard",)
    assert "Compliance.Officer" in effective_roles("sharia", ("sharia:Compliance.Officer",))


class AllPersonasDriver:
    """Plays the Entra page for any persona: records who was asked, answers with a redirect; ``fail`` maps a persona to the failure its page raises."""

    def __init__(self, current, fail=None, traces=None):
        self.current, self.fail, self.traces, self.calls, self.autos, self.closed = current, fail or {}, traces or {}, [], [], False

    def authorize(self, persona, url, redirect_prefix, message, timeout, *, auto=None):
        self.current["p"] = persona
        self.calls.append((persona, "max_age" in dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))))
        self.autos.append((persona, auto.upn if auto else None, auto.secret.reveal() if auto else None))
        if persona in self.fail:
            raise self.fail[persona]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        return f"{redirect_prefix}/?code=CODE123&state={q['state']}"

    def trace_of(self, persona):
        return list(self.traces.get(persona, ["username", "other_ways", "chooser", "tap", "kmsi"]))

    def close(self):
        self.closed = True


def all_provider(fail=None, expires=None, auth_time_offset=0.0):
    clock = FakeClock()
    current = {"p": "examiner"}
    ep = TokenEndpoint(clock, persona_for=lambda: current["p"], auth_time_offset=auth_time_offset)
    drv = AllPersonasDriver(current, fail)
    exp = time.time() + 10**7 if expires is None else expires
    taps = TapSource.from_json(tap_json(**{p: (f"Tap{p}Marker{i:02d}xx", exp) for i, p in enumerate(ALL)}))
    return InteractiveProvider(CFG, ApiClient(ep, clock=clock), drv, clock=clock, taps=taps), drv, clock


def test_all_eleven_personas_sign_in_through_the_same_generic_path_with_their_own_upn_and_pass():
    prov, drv, clock = all_provider()
    for p in ALL:
        assert prov.get(p).persona == p
    assert [a[0] for a in drv.autos] == ALL
    assert all(a[1] == f"tf.{a[0]}@example.test" and a[2].startswith(f"Tap{a[0]}Marker") for a in drv.autos)       # each persona gets its own pass, never another's
    assert all(not step_up for _, step_up in drv.calls)                                                         # a first sign-in carries no max_age


def test_a_step_up_for_each_gate_signer_sends_prompt_login_with_a_positive_max_age_and_checks_the_auth_time():
    prov, drv, clock = all_provider()
    for p in step_up_personas():
        prov.get(p)
        clock.t += 400
        tok = prov.get(p, step_up=True)
        assert tok.age_seconds(clock.now()) <= 200
    assert [c for c in drv.calls if c[1]] and len([c for c in drv.calls if c[1]]) == len(step_up_personas())


def test_reauthenticate_forces_a_real_second_sign_in_even_when_the_cached_token_is_fresh():
    prov, drv, clock = all_provider()
    prov.get("sharia")
    assert prov.get("sharia", step_up=True) is not None and len(drv.calls) == 1            # the normal path reuses a fresh token
    tok = prov.reauthenticate("sharia")
    assert len(drv.calls) == 2 and drv.calls[1] == ("sharia", True) and tok.age_seconds(clock.now()) <= 200


def test_a_final_failure_stops_reauthenticate_too_and_trace_of_comes_from_the_driver():
    boom = SignInFailure("sharia", signin.REGISTRATION_REQUIRED, "x")
    prov, drv, _ = all_provider(fail={"sharia": boom})
    with pytest.raises(SignInFailure):
        prov.get("sharia")
    with pytest.raises(SignInFailure):
        prov.reauthenticate("sharia")
    assert len(drv.calls) == 1 and prov.trace_of("sharia")[0] == "username"


def test_the_wrapper_json_for_all_eleven_personas_is_accepted_and_each_is_found():
    src = TapSource.from_json(tap_json(**{p: (f"T{p}-0123456789", time.time() + 10**6) for p in ALL}))
    assert src.personas() == ALL
    src.require(ALL)


# ---------------------------------------------------------------------------------------------------------------- the sign-in check
def test_every_persona_is_tried_a_failure_does_not_stop_the_others_and_the_report_names_the_reason():
    reg = SignInFailure("rm", REGISTRATION_REQUIRED, "Entra requires this user to register", trace=["username", "tap", "registration_required"])
    pwd = SignInFailure("payments", PASSWORD_CHANGE_REQUIRED, "set a new password")
    prov, drv, _ = all_provider(fail={"rm": reg, "payments": pwd})
    recs = sign_in_personas(prov, ALL, "example.test", step_up_for=step_up_personas())
    by = {r.persona: r for r in recs}
    assert [r.persona for r in recs] == ALL and sorted(p for p, r in by.items() if r.result == "FAIL") == ["payments", "rm"]
    assert by["rm"].reason == REGISTRATION_REQUIRED and by["rm"].pages == ["username", "tap", "registration_required"] and by["payments"].reason == PASSWORD_CHANGE_REQUIRED
    assert by["rm"].step_up.result == "" and by["rm"].upn == "tf.rm@example.test"
    assert all(by[p].step_up.checked and by[p].step_up.result == "PASS" and by[p].step_up.auth_age_s is not None and by[p].step_up.auth_age_s <= 200 for p in step_up_personas())
    assert not by["tradeops"].step_up.checked and by["tradeops"].result == "PASS" and by["tradeops"].pages[0] == "username"


def test_a_failed_step_up_fails_the_persona_with_its_own_reason_even_though_the_first_sign_in_passed():
    prov, drv, clock = all_provider(auth_time_offset=-1000.0)                    # every token Entra "issues" claims an auth_time 1000 s old: Entra reused the earlier sign-in
    recs = sign_in_personas(prov, ["sharia"], "example.test", step_up_for=["sharia"])
    assert recs[0].result == "PASS"                                              # a first sign-in is not age-checked; the step-up is
    assert recs[0].step_up.result == "FAIL" and recs[0].step_up.reason == "STEP_UP_NOT_FRESH"
    assert signincheck.failed(recs) == recs


def test_stop_on_failure_is_the_pre_sign_in_behaviour_and_reraises_the_original_error():
    reg = SignInFailure("rm", REGISTRATION_REQUIRED, "x")
    prov, drv, _ = all_provider(fail={"rm": reg})
    seen = []
    with pytest.raises(SignInFailure) as e:
        sign_in_personas(prov, ALL, "example.test", stop_on_failure=True, log=seen.append)
    assert e.value is reg and seen[-1] == "rm FAILED REGISTRATION_REQUIRED" and "payments ok" in seen and not any(s.startswith(("sharia", "tradeops")) for s in seen)


def test_reason_codes_of_generic_failures():
    assert reason_of(AuthError("the account signed in for persona 'rm' lacks the app role(s) ['X']")) == "ROLE_MISSING"
    assert reason_of(AuthError("token redemption failed: HTTP 400")) == "TOKEN_REDEMPTION_FAILED"
    assert reason_of(AuthError("the step-up token has an auth_time of 900 s")) == "STEP_UP_NOT_FRESH"
    assert reason_of(AuthError("timed out waiting for the operator")) == "TIMEOUT"
    assert reason_of(AuthError("something else")) == "AUTH_ERROR"
    assert reason_of(SignInFailure("x", signin.CA_BLOCK, "d")) == signin.CA_BLOCK


def test_the_report_is_written_as_markdown_and_json_with_no_secret_and_a_failing_verdict_names_the_persona(tmp_path):
    rec = SignInRecord("rm", "tf.rm@example.test", "FAIL", REGISTRATION_REQUIRED, f"register please {TAP}", 4.2, None, ["username", "tap", "registration_required"])
    ok = SignInRecord("auditor", "tf.auditor@example.test", "PASS", "", "", 9.1, 0.4, ["username", "tap", "kmsi"])
    from tfe2e.util import register_secret
    register_secret(TAP)
    rec.detail = signincheck.redact(rec.detail)
    payload = write_report([ok, rec], tmp_path, {"stamp": "S", "environment": "demo", "mode": "automatic (Temporary Access Pass)", "stepup_max_age": 180})
    md = (tmp_path / "signin-check.md").read_text(encoding="utf-8")
    js = json.loads((tmp_path / "signin-check.json").read_text(encoding="utf-8"))
    assert payload["verdict"] == "FAIL" and js["counts"] == {"personas": 2, "pass": 1, "fail": 1}
    assert "| rm | tf.rm@example.test | FAIL | REGISTRATION_REQUIRED |" in md and "username > tap > registration_required" in md and "Failures" in md
    assert TAP not in md and TAP not in json.dumps(js) and "error" not in js["personas"][0]


# ---------------------------------------------------------------------------------------------------------------- the command
def cfg_file(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"workbench_url": "https://wb.example.test", "workbench_client_id": "1" * 36, "smoke_client_id": "2" * 36, "upn_domain": "example.test", "out_dir": str(tmp_path / "out")}),
                 encoding="utf-8")
    return p


class FakeProvider:
    def __init__(self, bad=None, bad_step=None):
        self.bad, self.bad_step, self.calls, self.closed = bad or {}, bad_step or {}, [], False

    def get(self, persona, step_up=False):
        self.calls.append(("get", persona))
        if persona in self.bad:
            raise self.bad[persona]
        return None

    def reauthenticate(self, persona):
        self.calls.append(("step-up", persona))
        if persona in self.bad_step:
            raise self.bad_step[persona]
        return None

    def trace_of(self, persona):
        return ["username", "tap"]

    def close(self):
        self.closed = True


def run_check(tmp_path, monkeypatch, provider, *extra):
    seen = {}

    def fake_build(args, cfg, personas=None):
        seen["personas"] = personas
        return None, provider, None
    monkeypatch.setattr(cli, "build_estate", fake_build)
    rc = cli.main(["signin-check", "--config", str(cfg_file(tmp_path)), *extra])
    return rc, seen


def reports(tmp_path):
    files = sorted((tmp_path / "out").glob("*/signin-check.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def test_the_check_defaults_to_the_critical_actors_all_eleven_and_passes_when_everyone_signs_in(tmp_path, monkeypatch, capsys):
    prov = FakeProvider()
    rc, seen = run_check(tmp_path, monkeypatch, prov)
    out = capsys.readouterr().out
    assert rc == 0 and seen["personas"] == ALL and prov.closed
    assert [p for k, p in prov.calls if k == "get"] == ALL and sorted(p for k, p in prov.calls if k == "step-up") == step_up_personas()
    assert "signin-check: PASS" in out and "no presentation is registered, no estate route is called" in out
    rep = reports(tmp_path)
    assert rep["verdict"] == "PASS" and rep["counts"] == {"personas": 11, "pass": 11, "fail": 0} and (tmp_path / "out").glob("*/signin-check.md")


def test_the_check_exits_non_zero_and_names_each_failing_persona_and_reason(tmp_path, monkeypatch, capsys):
    prov = FakeProvider(bad={"rm": SignInFailure("rm", REGISTRATION_REQUIRED, "register")}, bad_step={"sharia": SignInFailure("sharia", signin.CA_BLOCK, "blocked")})
    rc, _ = run_check(tmp_path, monkeypatch, prov)
    cap = capsys.readouterr()
    assert rc == 1 and "FAIL rm: REGISTRATION_REQUIRED" in cap.err and "FAIL sharia step-up: CONDITIONAL_ACCESS_BLOCK" in cap.err
    rep = reports(tmp_path)
    assert rep["verdict"] == "FAIL" and rep["counts"]["fail"] == 2
    assert next(p for p in rep["personas"] if p["persona"] == "sharia")["step_up"]["reason"] == signin.CA_BLOCK


def test_an_explicit_persona_list_scenarios_and_no_step_up_are_honoured_and_an_unknown_persona_is_refused(tmp_path, monkeypatch, capsys):
    prov = FakeProvider()
    rc, seen = run_check(tmp_path, monkeypatch, prov, "--personas", "sharia,auditor", "--no-step-up")
    assert rc == 0 and seen["personas"] == ["auditor", "sharia"] and prov.calls == [("get", "auditor"), ("get", "sharia")]
    prov2 = FakeProvider()
    rc2, seen2 = run_check(tmp_path, monkeypatch, prov2, "-s", "HP-1")
    assert rc2 == 0 and seen2["personas"] == personas_needed(load_scenarios(ids=["HP-1"]))
    rc3, _ = run_check(tmp_path, monkeypatch, FakeProvider(), "--personas", "nobody")
    assert rc3 == 2 and "unknown persona" in capsys.readouterr().err


def test_the_check_stops_before_any_browser_when_a_pass_is_missing_and_never_prints_a_pass(tmp_path, monkeypatch, capsys):
    stdin = io.StringIO(tap_json(tradeops=(TAP, time.time() + 10**7)))
    stdin.isatty = lambda: False
    monkeypatch.setattr("sys.stdin", stdin)
    started = []
    monkeypatch.setattr("tfe2e.browser.PlaywrightDriver", lambda *a, **k: started.append(1))
    rc = cli.main(["signin-check", "--config", str(cfg_file(tmp_path)), "--auto-sign-in", "--personas", "tradeops,rm"])
    cap = capsys.readouterr()
    assert rc == 2 and started == [] and "no Temporary Access Pass for: rm" in cap.err and TAP not in cap.out + cap.err


def test_the_check_registers_no_presentation_and_calls_no_estate_route(tmp_path, monkeypatch):
    """The command builds the estate only to get the token provider; it never constructs the runner, the seed operations or a warm-up."""
    import tfe2e.runner as runner_mod
    import tfe2e.seedops as seedops_mod
    monkeypatch.setattr(runner_mod, "Runner", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the runner must not start")))
    monkeypatch.setattr(seedops_mod.SeedOps, "warm_up", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no warm-up")))
    rc, _ = run_check(tmp_path, monkeypatch, FakeProvider(), "--personas", "auditor", "--no-step-up")
    assert rc == 0
