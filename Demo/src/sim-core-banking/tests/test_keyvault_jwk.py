"""The G3 token is verified with the Key Vault public key read through the SDK's real types (HP-1 diagnosis: ``UNKNOWN_KID`` on every live verification)."""

from __future__ import annotations

import uuid

from conftest import Env

import support
from kv_double import sdk_key_provider

HOLD = {"presentation_ref": "PRS-1", "run_id": "SR-1", "entity_refs": ["P1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"}


def _held(env):
    client = env.client()
    adapters = support.bearer(support.app_token("Svc.Adapters"))
    env.db.add_run()
    ref = client.post("/cbs/holds", json=HOLD, headers=adapters).json()["hold_ref"]
    digest = client.get(f"/cbs/holds/{ref}", headers=adapters).json()["evidence_hash"]
    env.db.ledger(*support.approval_token("G1", "PRS-1", "1" * 64))
    env.db.ledger(*support.approval_token("G2", "PRS-1", "2" * 64))
    return client, ref, digest


def test_a_g3_token_verifies_against_an_sdk_jsonwebkey_with_enum_kty_and_crv():
    env = Env(keys=sdk_key_provider(support.APPROVAL_KEY))
    client, ref, digest = _held(env)
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=str(uuid.uuid4()))
    env.db.ledger(token, claims)
    r = client.post(f"/cbs/holds/{ref}/release", json={"token": token}, headers=support.bearer(support.app_token("Svc.Workflow")))
    assert r.status_code == 200 and r.json()["status"] == "released", r.text


def test_a_key_that_is_not_the_signing_key_is_still_refused_through_the_sdk_types():
    env = Env(keys=sdk_key_provider(support.OTHER_APPROVAL_KEY))
    client, ref, digest = _held(env)
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=str(uuid.uuid4()))
    env.db.ledger(token, claims)
    r = client.post(f"/cbs/holds/{ref}/release", json={"token": token}, headers=support.bearer(support.app_token("Svc.Workflow")))
    assert r.status_code in (401, 403) and r.json()["error"] == "BAD_SIGNATURE", r.text


def test_a_non_p256_sdk_key_is_refused_as_an_unknown_kid():
    from azure.keyvault.keys import KeyCurveName

    env = Env(keys=sdk_key_provider(support.APPROVAL_KEY, crv=KeyCurveName.p_384))
    client, ref, digest = _held(env)
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=str(uuid.uuid4()))
    env.db.ledger(token, claims)
    r = client.post(f"/cbs/holds/{ref}/release", json={"token": token}, headers=support.bearer(support.app_token("Svc.Workflow")))
    assert r.json()["error"] == "UNKNOWN_KID", r.text
