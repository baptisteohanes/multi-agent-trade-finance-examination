"""The unattended sign-in in a REAL (headless Chromium) browser against the local fake of the Entra pages (``fake_entra.py``): the whole path from the authorize URL to the captured redirect,
through the Playwright adapter, with the TAP option, "Stay signed in?", English and French, and the error states. Skipped when Playwright or a browser is not installed."""

from __future__ import annotations

import urllib.parse

import pytest

from fake_entra import FakeEntra
from tfe2e import signin
from tfe2e.signin import AutoSignInRequest, SignInFailure, SignInSecret
from tfe2e.util import clear_registered_secrets

TAP = "Kd83TapBrowserMarker"
UPN = "tf.examiner@example.test"
ORIGIN = "http://localhost:59999"


@pytest.fixture(scope="module")
def browser_ok(tmp_path_factory):
    pytest.importorskip("playwright.sync_api")
    from tfe2e.browser import PlaywrightDriver
    d = PlaywrightDriver("demo", channel=None, headless=True, profile_root=tmp_path_factory.mktemp("probe"))
    try:
        with FakeEntra("direct_tap", expected_tap=TAP, workbench_origin=ORIGIN) as fe:
            d.authorize("examiner", fe.authorize_url(UPN), ORIGIN, "probe", 20, auto=AutoSignInRequest("examiner", UPN, SignInSecret(TAP)))
    except SignInFailure:
        raise                                                                    # the browser started: a failing flow is a real failure, not a reason to skip
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no headless Chromium available for Playwright: {str(exc).splitlines()[0][:120]}")
    finally:
        d.close()
        clear_registered_secrets()
    return True


@pytest.fixture(autouse=True)
def _clean_registry():
    yield
    clear_registered_secrets()


def sign_in(flow, tmp_path, *, tap=TAP, timeout=40.0, options=None, expected=TAP):
    from tfe2e.browser import PlaywrightDriver
    d = PlaywrightDriver("demo", channel=None, headless=True, profile_root=tmp_path, automation_options=options or {})
    secret = SignInSecret(tap)
    try:
        with FakeEntra(flow, expected_tap=expected, workbench_origin=ORIGIN) as fe:
            try:
                url = d.authorize("examiner", fe.authorize_url(UPN), ORIGIN, "msg", timeout, auto=AutoSignInRequest("examiner", UPN, secret))
                return fe, url, None
            except SignInFailure as exc:
                return fe, None, exc
    finally:
        d.close()


def code_of(url):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    return q.get("code"), q.get("state")


@pytest.mark.parametrize("flow", ["classic", "classic_fr"])
def test_the_full_flow_other_ways_then_the_pass_then_no_to_stay_signed_in(browser_ok, tmp_path, flow):
    fe, url, err = sign_in(flow, tmp_path)
    assert err is None, str(err)
    assert code_of(url) == ("FAKECODE", "STATE1")                                # the redirect was captured, the workbench origin never served
    assert fe.typed_usernames == [UPN] and fe.typed_taps == [TAP] and fe.tap_posts == 1
    assert fe.kmsi_answers == ["No" if flow == "classic" else "Non"]             # 'Stay signed in?' is answered No, never Yes


@pytest.mark.parametrize("flow,usernames", [("direct_tap", [UPN]), ("picker", []), ("prefilled", [UPN]), ("plain_chooser", [UPN])])
def test_the_other_page_orders_reach_the_pass_too(browser_ok, tmp_path, flow, usernames):
    fe, url, err = sign_in(flow, tmp_path)
    assert err is None, str(err)
    assert code_of(url)[0] == "FAKECODE" and fe.typed_usernames == usernames and fe.typed_taps == [TAP]


def test_a_wrong_pass_is_refused_once_with_a_clear_reason_and_is_not_retried(browser_ok, tmp_path):
    fe, url, err = sign_in("classic", tmp_path, tap="WrongTapValue123", expected=TAP)
    assert url is None and err.reason == signin.TAP_REJECTED and err.final
    assert fe.tap_posts == 1 and "AADSTS500133" in str(err)
    assert "WrongTapValue123" not in str(err)


def test_an_expired_pass_is_reported_as_expired(browser_ok, tmp_path):
    fe, url, err = sign_in("expired", tmp_path)
    assert err.reason == signin.TAP_EXPIRED and fe.tap_posts == 1 and TAP not in str(err)


def test_a_conditional_access_block_is_named(browser_ok, tmp_path):
    fe, url, err = sign_in("ca_block", tmp_path)
    assert err.reason == signin.CA_BLOCK and "AADSTS53003" in str(err) and fe.tap_posts == 0


def test_an_endless_loop_is_cut_after_a_bounded_number_of_attempts(browser_ok, tmp_path):
    fe, url, err = sign_in("loop", tmp_path, options={"settle": 0.5})
    assert err.reason == signin.SIGNIN_LOOP and fe.tap_posts <= 3 and TAP not in str(err)


def test_a_transient_error_is_retried_by_restarting_the_authorize_request(browser_ok, tmp_path):
    fe, url, err = sign_in("transient", tmp_path)
    assert err is None, str(err)
    assert fe.authorize_hits == 2 and fe.typed_taps == [TAP]


def test_a_page_with_no_known_step_fails_after_the_grace_naming_the_page(browser_ok, tmp_path):
    fe, url, err = sign_in("terms_of_use", tmp_path, options={"unknown_grace": 2.0})
    assert err.reason == signin.UNRECOGNISED_PAGE and "Terms of use" in str(err) and fe.tap_posts == 0


def test_a_verification_page_without_a_pass_option_is_an_mfa_method_failure(browser_ok, tmp_path):
    fe, url, err = sign_in("approve_only", tmp_path, options={"mfa_grace": 2.0})
    assert err.reason == signin.MFA_METHOD_NOT_TAP and err.final and "Approve sign in request" in str(err) and fe.tap_posts == 0 and "mfa_method" in err.trace


@pytest.mark.parametrize("flow,label", [("reg_nudge", "No"), ("reg_nudge_fr", "Non")])
def test_a_registration_nudge_is_skipped_and_the_flow_goes_on(browser_ok, tmp_path, flow, label):
    fe, url, err = sign_in(flow, tmp_path)
    assert err is None, str(err)
    assert code_of(url)[0] == "FAKECODE" and fe.skips == 1 and fe.typed_taps == [TAP] and fe.kmsi_answers == [label]      # skipped once; nothing was registered (no POST to /register)


def test_a_registration_nudge_that_keeps_coming_back_fails_after_a_bounded_number_of_skips(browser_ok, tmp_path):
    fe, url, err = sign_in("reg_nudge_loop", tmp_path, options={"settle": 0.5})
    assert err.reason == signin.REGISTRATION_REQUIRED and err.final and fe.skips == 3 and "came back" in str(err)


def test_a_mandatory_registration_page_fails_fast_and_registers_nothing(browser_ok, tmp_path):
    fe, url, err = sign_in("reg_required", tmp_path)
    assert err.reason == signin.REGISTRATION_REQUIRED and err.final and "never registers a method" in str(err) and fe.skips == 0 and "registration_required" in err.trace


def test_a_forced_password_change_fails_fast(browser_ok, tmp_path):
    fe, url, err = sign_in("password_change", tmp_path)
    assert err.reason == signin.PASSWORD_CHANGE_REQUIRED and err.final and TAP not in str(err)


def test_a_password_page_without_a_way_to_the_pass_says_so(browser_ok, tmp_path):
    fe, url, err = sign_in("password_only", tmp_path)
    assert err.reason == signin.NO_TAP_OPTION and fe.tap_posts == 0


def test_stay_signed_in_without_a_no_button_is_not_answered_yes(browser_ok, tmp_path):
    fe, url, err = sign_in("kmsi_yes_only", tmp_path)
    assert err.reason == signin.UNRECOGNISED_PAGE and fe.kmsi_answers == [] and fe.tap_posts == 1


def test_the_consent_page_is_named(browser_ok, tmp_path):
    fe, url, err = sign_in("consent", tmp_path)
    assert err.reason == signin.CONSENT_REQUIRED


def test_a_sign_in_that_never_reaches_the_workbench_times_out_with_the_last_state(browser_ok, tmp_path):
    fe, url, err = sign_in("slow", tmp_path, timeout=2.0, options={"unknown_grace": 60.0})
    assert err.reason == signin.TIMEOUT and not err.final and "last state" in str(err)


def test_nothing_the_browser_session_leaves_behind_holds_the_pass(browser_ok, tmp_path, capfd):
    fe, url, err = sign_in("classic", tmp_path)
    cap = capfd.readouterr()
    assert TAP not in cap.out + cap.err
    leftovers = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert leftovers == []                                                       # the per-persona profile (cookies, local storage) is deleted at close
