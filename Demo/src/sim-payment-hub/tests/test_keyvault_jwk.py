"""The G4 token is verified with the Key Vault public key read through the SDK's real types (HP-1 diagnosis: ``UNKNOWN_KID`` on every live verification)."""

from __future__ import annotations

from conftest import G1_OID, Env, request

import support
from kv_double import sdk_key_provider


def _submit(env):
    client = env.client()
    adapters = support.bearer(support.app_token("Svc.Adapters"))
    workflow = support.bearer(support.app_token("Svc.Workflow"))
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign_g4(client, workflow)
    return client.post("/pay/instructions", json=request(), headers=adapters)


def test_a_g4_token_verifies_against_an_sdk_jsonwebkey_with_enum_kty_and_crv():
    r = _submit(Env(keys=sdk_key_provider(support.APPROVAL_KEY)))
    assert r.status_code == 200 and r.json()["status"] == "accepted", r.text


def test_a_key_that_is_not_the_signing_key_is_still_refused_through_the_sdk_types():
    r = _submit(Env(keys=sdk_key_provider(support.OTHER_APPROVAL_KEY)))
    body = r.json()
    assert body["status"] == "refused" and body["refusal_reason_code"] == "LEDGER_TOKEN_INVALID", r.text


def test_a_non_p256_sdk_key_is_refused_not_accepted():
    from azure.keyvault.keys import KeyCurveName

    body = _submit(Env(keys=sdk_key_provider(support.APPROVAL_KEY, crv=KeyCurveName.p_384))).json()
    assert body["status"] == "refused" and body["refusal_reason_code"] == "LEDGER_TOKEN_INVALID", body
