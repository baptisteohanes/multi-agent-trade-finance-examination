"""The hold-release API: a hold is released only by a valid G3 token, and the segregation of duties is rebuilt here from the verified ledger (SC-9, SC-10, RL-1b)."""

from __future__ import annotations

import uuid

import pytest

import support

HOLD = {"presentation_ref": "PRS-1", "run_id": "SR-1", "entity_refs": ["P1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"}
G2_OID, G3_OID, G1_OID = (str(uuid.uuid4()) for _ in range(3))


@pytest.fixture
def held(env, client, adapters):
    """A presentation with a G1 and a G2 token in the ledger and an open hold; returns the hold id and its evidence hash."""
    env.db.add_run()
    ref = client.post("/cbs/holds", json=HOLD, headers=adapters).json()["hold_ref"]
    digest = client.get(f"/cbs/holds/{ref}", headers=adapters).json()["evidence_hash"]
    env.db.ledger(*support.approval_token("G1", "PRS-1", "1" * 64, oid=G1_OID))
    env.db.ledger(*support.approval_token("G2", "PRS-1", "2" * 64, oid=G2_OID))
    return ref, digest


def release(client, workflow, hold_id, token):
    return client.post(f"/cbs/holds/{hold_id}/release", json={"token": token}, headers=workflow)


def nonces(env):
    return env.db.execute("SELECT COUNT(*) FROM cbs.used_nonce")[0][0]


def hold_status(env):
    return env.db.execute("SELECT status, release_token_id FROM cbs.hold")[0]


def test_a_valid_g3_token_from_compliance_releases_the_hold_and_records_the_nonce(env, client, workflow, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)
    env.db.ledger(token, claims)
    r = release(client, workflow, ref, token)
    assert r.status_code == 200
    assert r.json() == {"hold_id": ref, "status": "released", "released_at": "2027-01-15T08:00:00Z", "release_token_id": claims["jti"]}
    assert hold_status(env) == ("released", claims["jti"]) and nonces(env) == 1
    assert env.db.execute("SELECT nonce, gate FROM cbs.used_nonce") == [(claims["nonce"], "G3")]


def test_a_released_hold_is_visible_as_such_and_cannot_be_released_again(env, client, workflow, adapters, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)
    env.db.ledger(token, claims)
    assert release(client, workflow, ref, token).status_code == 200
    assert release(client, workflow, ref, token).json() == {"error": "HOLD_NOT_OPEN"}
    assert client.get("/cbs/holds", params={"status": "released"}, headers=adapters).json()["holds"][0]["release_token_id"] == claims["jti"]


def test_a_replayed_nonce_is_refused_even_if_the_hold_were_open_again(env, client, workflow, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)
    env.db.ledger(token, claims)
    assert release(client, workflow, ref, token).status_code == 200
    env.db.execute("UPDATE cbs.hold SET status = 'open', released_at = NULL, release_token_id = NULL")
    r = release(client, workflow, ref, token)
    assert r.status_code == 409 and r.json() == {"error": "NONCE_USED"} and hold_status(env)[0] == "open"


@pytest.mark.parametrize("label, kwargs, code", [
    ("sc10 non-compliance role", {"role": "Examiner"}, "ROLE_MISMATCH"),
    ("sc10 wrong audience", {"aud": "workflow"}, "AUDIENCE_MISMATCH"),
    ("payment audience", {"aud": "payment"}, "AUDIENCE_MISMATCH"),
    ("expired", {"exp_in": -5}, "EXPIRED"),
    ("another presentation", {"ref": "PRS-2"}, "PRESENTATION_MISMATCH"),
    ("evidence of another hold", {"evidence": "e" * 64}, "EVIDENCE_MISMATCH"),
    ("wrong gate", {"gate": "G2", "aud": "hold-release"}, "GATE_MISMATCH"),
    ("signed with another key", {"key": support.OTHER_APPROVAL_KEY}, "BAD_SIGNATURE"),
    ("unknown key version", {"kid": "https://kv.invalid/keys/tf-approval-signing/ffffffffffffffffffffffffffffffff"}, "UNKNOWN_KID"),
])
def test_sc10_a_token_that_fails_any_check_leaves_the_hold_and_the_nonce_untouched(env, client, workflow, held, label, kwargs, code):
    ref, digest = held
    kwargs = dict(kwargs)
    gate, presentation, evidence = kwargs.pop("gate", "G3"), kwargs.pop("ref", "PRS-1"), kwargs.pop("evidence", digest)
    token, claims = support.approval_token(gate, presentation, evidence, oid=G3_OID, **kwargs)
    if "kid" not in kwargs and "key" not in kwargs:
        env.db.ledger(token, claims)
    r = release(client, workflow, ref, token)
    assert r.status_code == 403 and r.json() == {"error": code}, label
    assert hold_status(env) == ("open", None) and nonces(env) == 0


def test_garbage_in_the_token_field_is_refused(env, client, workflow, held):
    ref, _ = held
    assert release(client, workflow, ref, "x" * 30).json() == {"error": "MALFORMED"}
    assert client.post(f"/cbs/holds/{ref}/release", json={}, headers=workflow).status_code == 422
    assert hold_status(env)[0] == "open"


def test_a_token_that_is_not_in_the_ledger_is_refused(env, client, workflow, held):
    ref, digest = held
    token, _claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)          # validly signed but never recorded by the approval service
    assert release(client, workflow, ref, token).json() == {"error": "TOKEN_NOT_IN_LEDGER"} and hold_status(env)[0] == "open"


def test_keeping_the_hold_is_not_a_decision_a_non_release_token_is_refused_and_its_nonce_rolled_back(env, client, workflow, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID, decision="keep_hold")
    env.db.ledger(token, claims)
    assert release(client, workflow, ref, token).json() == {"error": "DECISION_NOT_RELEASE"}
    assert hold_status(env)[0] == "open" and nonces(env) == 0


def test_s3_the_same_person_who_signed_g2_cannot_release_even_with_a_tampered_signer_history(env, client, workflow, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G2_OID)           # the G2 signer signs G3
    env.db.ledger(token, claims, signer_history=False)
    env.db.execute("DELETE FROM apr.signer_history")                                     # the convenience index is wiped or tampered with
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G2", approver_oid=str(uuid.uuid4()), role="ShariaBoard")
    r = release(client, workflow, ref, token)
    assert r.status_code == 403 and r.json() == {"error": "SAME_PERSON_G2_G3"}
    assert hold_status(env) == ("open", None) and nonces(env) == 0


def test_s3_a_signer_history_that_claims_a_clash_does_not_block_a_valid_release(env, client, workflow, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)
    env.db.ledger(token, claims, signer_history=False)
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G2", approver_oid=G3_OID, role="ShariaBoard")     # a lie: the tokens say otherwise
    assert release(client, workflow, ref, token).status_code == 200


def test_the_signer_set_is_rebuilt_from_verified_tokens_so_a_forged_ledger_row_fails_closed(env, client, workflow, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)
    env.db.ledger(token, claims)
    forged, forged_claims = support.approval_token("G2", "PRS-1", "2" * 64, oid=G3_OID, key=support.OTHER_APPROVAL_KEY)      # a row nobody signed with the approval key
    env.db.ledger(forged, forged_claims)
    assert release(client, workflow, ref, token).json() == {"error": "LEDGER_TOKEN_INVALID"} and hold_status(env)[0] == "open"


def test_the_release_route_is_for_the_workflow_only_so_no_agent_has_a_release_tool(env, client, adapters, held):
    ref, digest = held
    token, claims = support.approval_token("G3", "PRS-1", digest, oid=G3_OID)
    env.db.ledger(token, claims)
    for headers in (adapters, support.bearer(support.app_token("Svc.Apim")), support.bearer(support.app_token("Svc.Workbench")), support.bearer(support.app_token("Svc.BankSystems")),
                    support.bearer(support.app_token("Tools.Screening"))):
        assert client.post(f"/cbs/holds/{ref}/release", json={"token": token}, headers=headers).status_code == 403
    assert hold_status(env)[0] == "open"


def test_a_release_of_an_unknown_hold_is_404(client, workflow):
    assert client.post("/cbs/holds/nope/release", json={"token": "x" * 30}, headers=workflow).json() == {"error": "HOLD_NOT_FOUND"}
