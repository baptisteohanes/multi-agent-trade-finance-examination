"""The G1 refusal token is verified with the Key Vault public key read through the SDK's real types (HP-1 diagnosis: ``UNKNOWN_KID`` on every live verification)."""

from __future__ import annotations

from conftest import Env

import support
from kv_double import sdk_key_provider
from refusal_support import intake, package, refusal_token


def _post(env):
    client = env.client()
    pkg = package()
    token, _ = refusal_token(env, pkg)
    return intake(client, support.bearer(support.app_token("Svc.Workflow")), pkg, token)


def test_a_g1_notice_token_verifies_against_an_sdk_jsonwebkey_with_enum_kty_and_crv():
    r = _post(Env(keys=sdk_key_provider(support.APPROVAL_KEY)))
    assert r.status_code == 201 and r.json()["status"] == "accepted", r.text


def test_a_key_that_is_not_the_signing_key_is_still_refused_through_the_sdk_types():
    r = _post(Env(keys=sdk_key_provider(support.OTHER_APPROVAL_KEY)))
    assert r.json() == {"status": "rejected", "reason_code": "BAD_SIGNATURE"}, r.text


def test_a_non_p256_sdk_key_is_refused_as_an_unknown_kid():
    from azure.keyvault.keys import KeyCurveName

    r = _post(Env(keys=sdk_key_provider(support.APPROVAL_KEY, crv=KeyCurveName.p_384)))
    assert r.json() == {"status": "rejected", "reason_code": "UNKNOWN_KID"}, r.text
