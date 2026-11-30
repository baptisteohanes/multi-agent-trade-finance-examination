"""Unattended Entra sign-in: the Temporary Access Pass source, the page state machine (no browser), the provider and the command line. The browser itself is exercised in
``test_autosignin_browser.py`` against a local fake of the Entra pages."""

from __future__ import annotations

import io
import json
import pickle
import re
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

from conftest import FakeClock
from fake_estate import make_jwt
from test_auth import CFG, TokenEndpoint
from tfe2e import cli, signin
from tfe2e.auth import AuthError, InteractiveProvider
from tfe2e.http import ApiClient
from tfe2e.personas import PERSONAS
from tfe2e.scenarios import load_scenarios, personas_needed
from tfe2e.signin import (CA_BLOCK, CONSENT_REQUIRED, NO_TAP_OPTION, SIGNIN_LOOP, TAP_EXPIRED, TAP_MISSING, TAP_REJECTED, UNRECOGNISED_PAGE, AutoSignInRequest, EntraSignInAutomation,
                          SignInFailure, SignInSecret, TapSource, classify, classify_error)
from tfe2e.util import redact

TAP = "Qz7WpLm3Xk9TapMarker"
UPN = "tf.examiner@example.test"
NOW = 1_800_000_000.0                                                       # a fixed "now" for expiry maths


def iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def tap_json(**personas) -> str:
    """personas: name -> (tap, epoch|None)"""
    return json.dumps({p: ({"tap": t, "expiresUtc": iso(e)} if e is not None else {"tap": t}) for p, (t, e) in personas.items()})


@pytest.fixture(autouse=True)
def _clean_registry():
    yield
    from tfe2e.util import clear_registered_secrets
    clear_registered_secrets()


# ---------------------------------------------------------------------------------------------------------------- the secret and the source
def test_a_secret_is_masked_everywhere_it_could_be_printed_and_cannot_be_pickled_or_read_after_clear():
    s = SignInSecret(TAP)
    assert TAP not in repr(s) and TAP not in str(s) and TAP not in f"{s!r}{s}" and TAP not in repr(AutoSignInRequest("examiner", UPN, s))
    with pytest.raises(TypeError):
        pickle.dumps(s)
    assert s.reveal() == TAP and bool(s)
    s.clear()
    assert not s
    with pytest.raises(AuthError):
        s.reveal()


def test_a_registered_secret_is_masked_by_redact_until_it_is_cleared():
    s = SignInSecret(TAP)
    assert redact(f"call log: fill('{TAP}') on #i0118") == "call log: fill('[redacted]') on #i0118"
    s.clear()
    assert TAP in redact(f"fill('{TAP}')")                                   # forgotten once cleared (a short or ordinary word must never be masked forever)


def test_the_source_parses_the_wrapper_json_and_lists_every_persona_without_a_pass_or_with_an_expired_one():
    src = TapSource.from_json(tap_json(tradeops=("A" * 12, NOW + 86400), examiner=("B" * 12, NOW - 60), auditor=("C" * 12, NOW + 300), sharia=("D" * 12, None)), now=lambda: NOW)
    assert src.personas() == ["auditor", "examiner", "sharia", "tradeops"]
    with pytest.raises(SignInFailure) as e:
        src.require(["tradeops", "examiner", "auditor", "sharia", "rm", "headops"])
    msg = str(e.value)
    assert e.value.reason == TAP_MISSING
    assert "no Temporary Access Pass for: headops, rm" in msg and "expired: examiner (expired" in msg and "expiring within 20 minutes: auditor" in msg and "no recorded expiry" in msg and "sharia" in msg
    assert "-IssueTap -IncludeSmokeClient" in msg
    assert "A" * 12 not in msg and "B" * 12 not in msg                          # the message never carries a pass
    src.require(["tradeops"])                                                  # a persona in order passes


def test_an_expired_pass_alone_is_reported_as_expired():
    src = TapSource.from_json(tap_json(examiner=("B" * 12, NOW - 5)), now=lambda: NOW)
    with pytest.raises(SignInFailure) as e:
        src.require(["examiner"])
    assert e.value.reason == TAP_EXPIRED
    with pytest.raises(SignInFailure) as e2:
        src.request("examiner", UPN)
    assert e2.value.reason == TAP_EXPIRED


def test_invalid_input_never_echoes_its_content_and_a_terminal_is_refused():
    with pytest.raises(AuthError) as e:
        TapSource.from_json('{"examiner": {"tap": "' + TAP)
    assert TAP not in str(e.value) and "valid JSON" in str(e.value)
    with pytest.raises(AuthError):
        TapSource.from_json("[1, 2]")

    class Tty(io.StringIO):
        def isatty(self):
            return True
    with pytest.raises(AuthError, match="pipe"):
        TapSource.from_stream(Tty("{}"))
    assert TapSource.from_stream(io.StringIO(tap_json(examiner=(TAP, NOW + 10_000_000)))).personas() == ["examiner"]


def test_unknown_personas_and_empty_passes_are_ignored_and_clear_wipes_everything():
    src = TapSource.from_json(json.dumps({"nobody": {"tap": TAP}, "examiner": {"tap": "   "}, "rm": {"tap": "E" * 10, "expiresUtc": iso(NOW + 9999)}}), now=lambda: NOW)
    assert src.personas() == ["rm"]
    assert TAP not in repr(src)
    entry = src.request("rm", "tf.rm@example.test").secret
    src.clear()
    assert not entry and src.personas() == []


# ---------------------------------------------------------------------------------------------------------------- the page state machine (no browser)
def item(i, tag="div", **kw):
    base = {"i": i, "tag": tag, "type": "", "id": "", "name": "", "role": "", "text": "", "aria": "", "placeholder": "", "label": "", "testid": "", "filled": False, "value": ""}
    base.update(kw)
    return base


def snap(items, text="", title="", errors=()):
    return {"path": "login.example/path", "title": title, "text": text, "errors": list(errors), "items": items}


USERNAME = snap([item(1, "input", type="email", name="loginfmt", id="i0116"), item(2, "input", type="submit", id="idSIButton9", text="Next")], text="Sign in")
PASSWORD = snap([item(1, "input", type="password", name="passwd"), item(2, "a", id="signInAnotherWay", text="Other ways to sign in"), item(3, "input", type="submit", id="idSIButton9", text="Sign in")],
                text="Enter password")
OPTIONS = snap([item(1, role="button", text="Face, fingerprint, PIN or security key"), item(2, role="button", text="Use a Temporary Access Pass")], text="Sign-in options")
TAPPAGE = snap([item(1, "input", type="password", name="accesspass", aria="Temporary Access Pass"), item(2, "input", type="submit", id="idSIButton9", text="Sign in")], text="Enter your Temporary Access Pass")
KMSI = snap([item(1, "input", type="submit", id="idBtn_Back", text="No"), item(2, "input", type="submit", id="idSIButton9", text="Yes")], text="Stay signed in?")


@pytest.mark.parametrize("snapshot,state", [
    (USERNAME, "username"), (PASSWORD, "other_ways"), (OPTIONS, "chooser"), (TAPPAGE, "tap"), (KMSI, "kmsi"),
    # French
    (snap([item(1, "input", type="submit", id="idBtn_Back", text="Non"), item(2, "input", type="submit", id="idSIButton9", text="Oui")], text="Rester connecté ?"), "kmsi"),
    (snap([item(1, "input", type="password", name="passwd"), item(2, "a", text="Autres façons de se connecter")], text="Entrer le mot de passe"), "other_ways"),
    (snap([item(1, "a", text="Options de connexion")], text="Entrer le mot de passe"), "other_ways"),
    (snap([item(1, role="button", text="Utiliser un Pass d’accès temporaire")], text="Options de connexion"), "chooser"),
    (snap([item(1, "input", type="password", name="otc", placeholder="Pass d’accès temporaire"), item(2, "input", type="submit", text="Se connecter")], text="Entrer votre Pass d’accès temporaire"), "tap"),
    # the TAP field found by the page heading when the input carries no label of its own
    (snap([item(1, "input", type="text", name="otc"), item(2, "input", type="submit", text="Sign in")], title="Enter your Temporary Access Pass"), "tap"),
    (snap([item(1, "input", type="password", name="passwd")], text="Enter password"), "password"),
    (snap([item(1, "div", text="Approve the request in your app")], text="Approve sign in request"), "mfa_method"),       # was "unknown" before the MFA_METHOD_NOT_TAP state
    (snap([item(1, "input", type="submit", text="Accept")], text="Permissions requested"), "consent"),
    (snap([item(1, role="button", testid=UPN, text=UPN), item(2, role="button", id="otherTile", text="Use another account")], text="Pick an account"), "picker"),
])
def test_the_page_is_classified_from_its_text_and_attributes_in_english_and_french(snapshot, state):
    assert classify(snapshot, UPN)[0] == state


def test_visible_error_texts_win_over_everything_else():
    assert classify(snap(TAPPAGE["items"], text="Enter your Temporary Access Pass", errors=["Your Temporary Access Pass is incorrect. AADSTS500133"]), UPN)[0] == "error"


@pytest.mark.parametrize("errors,after_tap,expired,reason", [
    (["Access has been blocked by Conditional Access policies. AADSTS53003"], True, False, CA_BLOCK),
    (["Votre accès a été bloqué. AADSTS53003"], False, False, CA_BLOCK),
    (["Your account is temporarily locked to prevent unauthorized use. AADSTS50053"], True, False, signin.ACCOUNT_LOCKED),
    (["We couldn't find an account with that user name. AADSTS50034"], False, False, signin.USER_NOT_FOUND),
    (["Your Temporary Access Pass is incorrect. AADSTS500133"], True, False, TAP_REJECTED),
    (["Votre Pass d’accès temporaire n’est pas valide."], True, False, TAP_REJECTED),
    (["Your Temporary Access Pass has expired."], True, False, TAP_EXPIRED),
    (["incorrect"], True, True, TAP_EXPIRED),
    (["Something went wrong"], False, False, signin.SIGNIN_ERROR),
])
def test_error_texts_map_to_stable_reasons_naming_the_aadsts_code(errors, after_tap, expired, reason):
    r, detail, _ = classify_error(errors, after_tap=after_tap, expired_by_clock=expired)
    assert r == reason
    m = re.search(r"AADSTS\d+", errors[0])
    assert (m.group(0) in detail) if m else ("no AADSTS code" in detail)


class ScriptedPage:
    """A page adapter that plays back snapshots; clicks and fills are recorded."""

    def __init__(self, snapshots):
        self.snaps = list(snapshots)
        self.actions = []
        self.restarts = 0
        self.fail_actions = None

    def snapshot(self):
        return self.snaps.pop(0) if len(self.snaps) > 1 else (self.snaps[0] if self.snaps else None)

    def _do(self, what):
        if self.fail_actions is not None:
            raise self.fail_actions
        self.actions.append(what)

    def click(self, ref):
        self._do(("click", ref))

    def fill(self, ref, text):
        self._do(("fill", ref, "<tap>" if text == TAP else text))

    def press_enter(self, ref):
        self._do(("enter", ref))

    def restart(self):
        self.restarts += 1


def automation(expires=None, **kw):
    t = {"now": 0.0}

    def clock():
        t["now"] += 3.0                                                       # every step is 3 s later: past the settle guard
        return t["now"]
    req = AutoSignInRequest("examiner", UPN, SignInSecret(TAP), expires)
    return EntraSignInAutomation(req, clock=clock, epoch=lambda: NOW, **kw), req


def run_steps(auto, page, n):
    return [auto.step(page) for _ in range(n)]


def test_the_classic_flow_is_walked_one_action_per_step_and_the_pass_is_typed_once_then_no_to_stay_signed_in():
    auto, _ = automation()
    page = ScriptedPage([USERNAME, PASSWORD, OPTIONS, TAPPAGE, KMSI])
    assert run_steps(auto, page, 5) == ["username", "other_ways", "chooser", "tap", "kmsi"]
    assert page.actions == [("fill", 1, UPN), ("click", 2), ("click", 2), ("click", 2), ("fill", 1, "<tap>"), ("click", 2), ("click", 1)]
    assert [a for a in page.actions if a[0] == "fill" and a[2] == "<tap>"] == [("fill", 1, "<tap>")]      # the pass is typed once
    assert page.actions[-1] == ("click", 1)                                   # 'No' on 'Stay signed in?'


def test_a_prefilled_user_name_is_not_typed_again():
    auto, _ = automation()
    prefilled = json.loads(json.dumps(USERNAME))
    prefilled["items"][0]["value"] = UPN.upper()
    page = ScriptedPage([prefilled])
    auto.step(page)
    assert page.actions == [("click", 2)]


def test_the_same_page_is_not_acted_on_again_until_it_has_had_time_to_react():
    t = {"now": 0.0}
    req = AutoSignInRequest("examiner", UPN, SignInSecret(TAP))
    auto = EntraSignInAutomation(req, clock=lambda: t["now"], settle=2.5)
    page = ScriptedPage([USERNAME])
    assert auto.step(page) == "username"
    t["now"] += 0.4
    assert auto.step(page) == "waiting" and len(page.actions) == 2           # fill + click, nothing more
    t["now"] += 3.0
    assert auto.step(page) == "username"


def test_a_pass_prompt_that_keeps_coming_back_is_a_loop_with_a_clear_reason_after_a_bounded_number_of_submits():
    auto, _ = automation(max_tap_submits=3)
    page = ScriptedPage([TAPPAGE])
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 10)
    assert e.value.reason == SIGNIN_LOOP and "max_age=0" in str(e.value)
    assert sum(1 for a in page.actions if a[0] == "fill" and a[2] == "<tap>") == 3
    assert TAP not in str(e.value)


@pytest.mark.parametrize("errors,reason", [(["Your Temporary Access Pass is incorrect. AADSTS500133"], TAP_REJECTED), (["Access has been blocked by Conditional Access. AADSTS53003"], CA_BLOCK)])
def test_a_refused_pass_or_a_block_is_final_and_never_retried(errors, reason):
    auto, _ = automation()
    page = ScriptedPage([TAPPAGE, snap(TAPPAGE["items"], text="Enter your Temporary Access Pass", errors=errors)])
    auto.step(page)
    with pytest.raises(SignInFailure) as e:
        auto.step(page)
    assert e.value.reason == reason and e.value.final and "AADSTS" in str(e.value)
    assert page.restarts == 0 and sum(1 for a in page.actions if a[0] == "fill" and a[2] == "<tap>") == 1


def test_a_transient_error_restarts_the_authorize_request_a_bounded_number_of_times():
    auto, _ = automation(max_restarts=2)
    err = snap([], text="Sign in", errors=["Something went wrong. Please try again later. AADSTS90033"])
    page = ScriptedPage([err])
    auto.step(page)
    auto.step(page)
    assert page.restarts == 2
    with pytest.raises(SignInFailure) as e:
        auto.step(page)
    assert e.value.reason == signin.SIGNIN_ERROR


def test_a_page_the_runner_cannot_answer_ends_after_the_grace_with_the_page_name_but_never_its_content():
    auto, _ = automation(unknown_grace=10.0)
    page = ScriptedPage([snap([item(1, "div", text="Read the notice")], text="New corporate notice " + TAP, title="Terms of use")])
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 10)
    assert e.value.reason == UNRECOGNISED_PAGE and "login.example/path" in str(e.value) and TAP not in str(e.value) and "MFA" in str(e.value)


def test_consent_and_a_password_page_without_a_way_out_have_their_own_reasons():
    auto, _ = automation()
    with pytest.raises(SignInFailure) as e:
        auto.step(ScriptedPage([snap([item(1, "input", type="submit", text="Accept")], text="Permissions requested")]))
    assert e.value.reason == CONSENT_REQUIRED
    auto2, _ = automation()
    with pytest.raises(SignInFailure) as e2:
        auto2.step(ScriptedPage([snap([item(1, "input", type="password", name="passwd")], text="Enter password")]))
    assert e2.value.reason == NO_TAP_OPTION


def test_too_many_actions_without_reaching_the_workbench_end_in_a_loop_failure():
    auto, _ = automation(max_actions=5, max_tap_submits=99, max_username_submits=99)
    page = ScriptedPage([USERNAME])
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 20)
    assert e.value.reason == SIGNIN_LOOP and "5 actions" in str(e.value)


def test_a_browser_error_that_repeats_is_reported_with_the_pass_masked_even_if_the_library_echoes_it():
    auto, _ = automation(max_action_errors=2)
    page = ScriptedPage([TAPPAGE])
    page.fail_actions = RuntimeError(f"Timeout 4000ms exceeded.\nCall log:\n  - fill(\"{TAP}\")")
    with pytest.raises(SignInFailure) as e:
        run_steps(auto, page, 10)
    assert e.value.reason == signin.BROWSER_ERROR and TAP not in str(e.value) and "Call log" not in str(e.value)


def test_a_failed_snapshot_is_just_a_page_that_is_loading():
    auto, _ = automation()

    class Gone(ScriptedPage):
        def snapshot(self):
            return None
    assert auto.step(Gone([])) == "loading"


# ---------------------------------------------------------------------------------------------------------------- the provider
class AutoDriver:
    def __init__(self, clock, fail=None):
        self.clock, self.fail = clock, fail
        self.calls = []
        self.closed = False

    def authorize(self, persona, url, redirect_prefix, message, timeout, *, auto=None):
        self.calls.append({"persona": persona, "auto": auto, "message": message, "timeout": timeout, "url": url})
        if self.fail:
            raise self.fail
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        return f"{redirect_prefix}/?code=CODE123&state={q['state']}"

    def close(self):
        self.closed = True


def auto_provider(persona="examiner", *, fail=None, expires=NOW + 10**7):
    clock = FakeClock()
    ep = TokenEndpoint(clock, persona_for=lambda: persona)
    drv = AutoDriver(clock, fail)
    taps = TapSource.from_json(tap_json(**{persona: (TAP, expires)}), now=lambda: NOW)
    notes = []
    prov = InteractiveProvider(CFG, ApiClient(ep, clock=clock), drv, clock=clock, taps=taps, notify=notes.append)
    return prov, drv, taps, notes, clock


def test_under_auto_sign_in_the_driver_gets_a_request_with_the_pass_and_no_message_or_note_mentions_it():
    prov, drv, taps, notes, _ = auto_provider()
    token = prov.get("examiner")
    call = drv.calls[0]
    assert token.persona == "examiner" and call["auto"].upn == UPN and call["auto"].secret.reveal() == TAP
    assert TAP not in call["message"] and TAP not in call["url"] and all(TAP not in n for n in notes) and "automatically" in call["message"]
    assert prov.automatic


def test_every_step_up_signs_in_again_automatically_through_the_same_path():
    prov, drv, taps, notes, clock = auto_provider()
    prov.get("examiner")
    clock.t += 400                                                           # the first token is no longer fresh enough for a step-up (200 s)
    prov.get("examiner", step_up=True)
    assert len(drv.calls) == 2 and "step-up" in drv.calls[1]["message"] and all(c["auto"] is not None for c in drv.calls)
    assert "max_age=180" in drv.calls[1]["url"] or "max_age" in urllib.parse.urlparse(drv.calls[1]["url"]).query


def test_a_final_failure_is_remembered_so_a_wrong_pass_is_not_retried_but_a_timeout_is():
    final = SignInFailure("examiner", TAP_REJECTED, "refused")
    prov, drv, *_ = auto_provider(fail=final)
    for _ in range(3):
        with pytest.raises(SignInFailure):
            prov.get("examiner")
    assert len(drv.calls) == 1
    soft = SignInFailure("examiner", signin.TIMEOUT, "slow", final=False)
    prov2, drv2, *_ = auto_provider(fail=soft)
    for _ in range(2):
        with pytest.raises(SignInFailure):
            prov2.get("examiner")
    assert len(drv2.calls) == 2


def test_a_persona_without_a_pass_or_with_an_expired_one_fails_before_the_browser_is_asked():
    prov, drv, *_ = auto_provider(expires=NOW - 1)
    with pytest.raises(SignInFailure) as e:
        prov.get("examiner")
    assert e.value.reason == TAP_EXPIRED and drv.calls == []
    prov2, drv2, *_ = auto_provider()
    with pytest.raises(SignInFailure) as e2:
        prov2.get("sharia")
    assert e2.value.reason == TAP_MISSING and drv2.calls == []


def test_closing_the_provider_clears_the_passes_from_memory():
    prov, drv, taps, *_ = auto_provider()
    secret = taps.request("examiner", UPN).secret
    prov.close()
    assert drv.closed and not secret and taps.personas() == []


def test_without_auto_sign_in_the_driver_is_called_exactly_as_before():
    from test_auth import provider
    prov, ep, drv, clock = provider()
    prov.get("examiner")
    assert "auto" not in drv.__dict__ and "Sign in as" in drv.messages[0] and not prov.automatic


# ---------------------------------------------------------------------------------------------------------------- scenarios -> personas, command line
def test_the_personas_of_a_selection_are_its_actors_plus_the_baseline_and_everyone_for_the_security_suite():
    hp1 = personas_needed(load_scenarios(ids=["HP-1"]))
    assert {"tradeops", "auditor"} <= set(hp1) and set(hp1) < set(PERSONAS) and "examiner" in hp1
    assert personas_needed([], everyone=True) == sorted(PERSONAS)
    crit = personas_needed(load_scenarios(critical_only=True))
    assert set(crit) <= set(PERSONAS) and len(crit) >= len(hp1)


def test_the_actors_command_prints_a_comma_list(capsys):
    assert cli.main(["actors", "-s", "HP-1"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == ",".join(personas_needed(load_scenarios(ids=["HP-1"])))
    assert cli.main(["actors", "--everyone"]) == 0
    assert capsys.readouterr().out.strip().split(",") == sorted(PERSONAS)


def cfg_file(tmp_path, **extra):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"workbench_url": "https://wb.example.test", "workbench_client_id": "1" * 36, "smoke_client_id": "2" * 36, "upn_domain": "example.test", **extra}), encoding="utf-8")
    return p


def test_auto_sign_in_cannot_be_combined_with_the_password_flow(tmp_path):
    args = cli.build_parser().parse_args(["run", "--config", str(cfg_file(tmp_path)), "--signing", "ropc-optin", "--i-have-a-ca-exclusion", "--auto-sign-in"])
    cfg = cli.make_config(args)
    with pytest.raises(SystemExit) as e:
        cli.build_estate(args, cfg)
    assert "--auto-sign-in" in str(e.value) and "ropc" in str(e.value)


def test_the_run_stops_before_any_browser_or_estate_call_when_a_needed_persona_has_no_pass_and_never_prints_a_pass(tmp_path, monkeypatch, capsys):
    stdin = io.StringIO(tap_json(tradeops=(TAP, time.time() + 10**7), auditor=("Z" * 12, time.time() - 100)))
    stdin.isatty = lambda: False
    monkeypatch.setattr(sys, "stdin", stdin)
    started = []
    monkeypatch.setattr("tfe2e.browser.PlaywrightDriver", lambda *a, **k: started.append(1))
    rc = cli.main(["run", "--config", str(cfg_file(tmp_path)), "--auto-sign-in", "-s", "HP-1", "--run-date", "2026-11-23"])
    cap = capsys.readouterr()
    assert rc == 2 and started == []
    assert "sign-in problem" in cap.err and "no Temporary Access Pass for:" in cap.err and "expired: auditor" in cap.err
    assert TAP not in cap.out + cap.err and "Z" * 12 not in cap.out + cap.err


def test_pre_sign_in_signs_every_persona_in_before_the_first_scenario_and_close_runs(tmp_path, monkeypatch, capsys):
    order = []

    class P:
        def get(self, persona, step_up=False):
            order.append(persona)

        def close(self):
            order.append("closed")
    monkeypatch.setattr(cli, "build_estate", lambda args, cfg, personas=None: (None, P(), None))
    monkeypatch.setattr("tfe2e.suite.run_suite", lambda *a, **k: [])
    monkeypatch.setattr("tfe2e.suite.write_suite", lambda results, out: {"verdict": "PASS", "counts": {"fail": 0}})
    rc = cli.main(["security", "--config", str(cfg_file(tmp_path, out_dir=str(tmp_path))), "--pre-sign-in", "--auto-sign-in"])
    out = capsys.readouterr().out
    assert rc == 0 and order[:-1] == sorted(PERSONAS) and order[-1] == "closed"
    assert "pre-sign-in: first sign-in of 11 persona(s)" in out and "automatic, Temporary Access Pass" in out


# ---------------------------------------------------------------------------------------------------------------- secret hygiene
def test_no_pass_reaches_stdout_stderr_results_gates_or_logs_even_when_an_error_carries_it(world, capsys):
    """The estate run of HP-1 with a sign-in provider whose step-up error text carries the pass (as a Playwright call log would): every file and every printed line stays clean."""
    w = world()
    SignInSecret(TAP)                                                         # registered, as the provider does when the table is parsed

    class Leaky:
        mode = "static"

        def get(self, persona, *, step_up=False):
            if step_up:
                raise SignInFailure(persona, signin.BROWSER_ERROR, f"the page said: fill('{TAP}') failed")
            return w.provider.get(persona, step_up=step_up)

        def close(self):
            return None
    w.api._tokens = Leaky()                                                   # noqa: SLF001
    r = w.runner(["HP-1"])
    printed = []
    r._log = lambda m: printed.append(redact(m))                              # noqa: SLF001
    summary = r.run()
    blob = ""
    for p in Path(w.cfg.out_dir).rglob("*"):
        if p.is_file():
            blob += p.read_text(encoding="utf-8", errors="replace")
    cap = capsys.readouterr()
    assert summary["counts"]["FAIL"] >= 1                                     # the failed sign-in is a failed scenario, not a silent skip
    assert TAP not in blob and TAP not in cap.out + cap.err and TAP not in " ".join(printed)
    assert (Path(w.cfg.out_dir).rglob("gates.jsonl"))


def test_the_sign_in_code_never_takes_a_screenshot_writes_a_file_or_reads_the_environment():
    sources = {n: (Path(signin.__file__).parent / n).read_text(encoding="utf-8") for n in ("signin.py", "browser.py")}
    for src in sources.values():
        assert not re.search(r"\.screenshot\(|\.tracing|start_tracing|record_video|record_har|open\(|write_text|write_bytes|subprocess", src)
    assert not re.search(r"os\.environ|getenv", sources["signin.py"])                  # (browser.py reads LOCALAPPDATA for the profile folder only, as before)
    src = "".join(sources.values())
    assert not re.search(r"print\([^)]*(reveal|secret|tap)\b", src)
