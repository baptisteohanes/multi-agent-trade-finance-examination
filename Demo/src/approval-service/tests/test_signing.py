"""Signing rules of approval-service: identity binding, fresh authentication, role, gate, decisions, segregation of duties (interfaces section 18), the G4 limit and the
independent verification of what was signed."""

from __future__ import annotations

import json
import uuid

import jwt
import pytest

import support
from approval_service.service import DECISIONS, hsa_ruling_digest
from tfdemo_common.approval import ApprovalError, ApprovalTokenVerifier, SqlNonceStore, StaticPublicKeyProvider
from tfdemo_common.hashing import evidence_hash

OID_A, OID_B, OID_C = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())


def verifier(aud: str) -> ApprovalTokenVerifier:
    return ApprovalTokenVerifier(StaticPublicKeyProvider({support.KID: support.APPROVAL_KEY.public_key()}), audience=aud, clock=lambda: support.NOW)


def stored_jws(env, token_id: str) -> str:
    return env.db.q("SELECT token_jws FROM apr.approval_token WHERE token_id = ?", (token_id,))[0][0]


def open_and_sign(env, client, gate, decision, *, ref="PRS-1", oid=None, evidence=support.EVIDENCE, **extra):
    opened = env.open_gate(client, ref, gate, evidence=evidence, deadline="2027-01-15T09:00:00Z" if gate == "G4" else None)
    assert opened.status_code in (200, 201), opened.text
    return opened.json()["gate_id"], env.sign(client, ref, gate, opened.json()["gate_id"], decision, oid=oid, **extra)


# ------------------------------------------------------------------------------------------------------------------------- the happy path of every gate
@pytest.mark.parametrize("gate, decision, aud", [("G1", "approve", "workflow"), ("G1", "refuse", "notice"), ("G2", "approve", "workflow"), ("G2", "refer_to_HSA", "workflow"),
                                                  ("G3", "release", "hold-release"), ("G4", "approve", "payment")])
def test_a_signature_is_an_es256_token_that_an_acting_system_verifies_independently(env, client, gate, decision, aud):
    env.db.presentation("PRS-1", amount="250000", currency="USD")
    _, resp = open_and_sign(env, client, gate, decision, oid=OID_A)
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert set(out) == {"token_id", "gate", "decision", "aud", "exp"} and out["aud"] == aud           # the compact JWS is never returned to the caller
    compact = stored_jws(env, out["token_id"])
    header = jwt.get_unverified_header(compact)
    assert header == {"alg": "ES256", "typ": "JWT", "kid": support.KID}
    claims = verifier(aud).verify(compact, presentation_ref="PRS-1", expected_evidence_hash=support.EVIDENCE, gate=gate)
    assert claims.jti == out["token_id"] and claims.approver_oid == OID_A and claims.role == support.ROLE_FOR_GATE[gate] and claims.decision == decision
    assert claims.auth_time == int(support.NOW - 10) and claims.exp - claims.iat <= 1800 and claims.kid == support.KID
    assert env.db.q("SELECT status FROM apr.approval_gate")[0][0] == "signed"
    assert env.db.q("SELECT approver_oid, gate FROM apr.signer_history") == [(OID_A, gate)]


def test_the_ledger_row_carries_every_claim_and_the_nonce_is_unique(env, client):
    env.db.presentation("PRS-1")
    _, one = open_and_sign(env, client, "G1", "approve", oid=OID_A)
    env.db.q("DELETE FROM apr.approval_gate")
    _, two = open_and_sign(env, client, "G1", "approve", oid=OID_B)
    rows = env.db.q("SELECT nonce, token_id, aud, evidence_hash, approver_upn, kid FROM apr.approval_token")
    assert len({r[0] for r in rows}) == 2 and all(r[5] == support.KID and r[4] == "demo.user@example.test" for r in rows)


def test_an_acting_system_authorises_with_the_ledger_and_a_replay_is_refused(env, client):
    _, resp = open_and_sign(env, client, "G3", "release", oid=OID_A)
    compact = stored_jws(env, resp.json()["token_id"])
    stored = [r[0] for r in env.db.q("SELECT token_jws FROM apr.approval_token")]

    # the same chain the hold-release API runs: signature, audience, evidence, ledger signer set, SoD, nonce
    class Nonces:
        seen: set[str] = set()

        def record(self, *, nonce, token_id, presentation_ref, gate):
            if nonce in self.seen:
                raise ApprovalError("NONCE_USED")
            self.seen.add(nonce)

    n = Nonces()
    kwargs = dict(presentation_ref="PRS-1", gate="G3", expected_evidence_hash=support.EVIDENCE, stored_tokens=stored, nonce_store=n)
    verifier("hold-release").authorise(compact, **kwargs)
    with pytest.raises(ApprovalError) as exc:
        verifier("hold-release").authorise(compact, **kwargs)
    assert exc.value.code == "NONCE_USED"
    with pytest.raises(ApprovalError) as exc:
        verifier("workflow").verify(compact, presentation_ref="PRS-1", expected_evidence_hash=support.EVIDENCE)
    assert exc.value.code == "AUDIENCE_MISMATCH"


# ------------------------------------------------------------------------------------------------------------------------- identity binding
def test_a_body_that_names_an_approver_is_refused_and_nothing_is_signed(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    user = support.user_token("Examiner")
    for extra in ({"approver_oid": OID_A}, {"role": "Examiner"}, {"auth_time": 1}, {"approver_upn": "x@example.test"}):
        body = {"presentation_ref": "PRS-1", "gate": "G1", "gate_id": gate_id, "decision": "approve", **extra}
        resp = client.post("/approvals/sign", json=body, headers=support.with_user(support.app_token("Svc.Workbench"), user))
        assert resp.status_code == 422 and resp.json() == {"error": "INVALID_ARGUMENTS"}
    assert env.db.q("SELECT count(*) FROM apr.approval_token") == [(0,)]


def test_the_workbench_identity_alone_cannot_sign_a_forged_approver_never_reaches_the_service(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    resp = client.post("/approvals/sign", json={"presentation_ref": "PRS-1", "gate": "G1", "gate_id": gate_id, "decision": "approve"}, headers=support.bearer(support.app_token("Svc.Workbench")))
    assert resp.status_code == 401 and resp.json() == {"error": "MISSING_USER_ASSERTION"}
    assert env.db.q("SELECT count(*) FROM apr.approval_token") == [(0,)]


@pytest.mark.parametrize("assertion_role", ["Svc.Workbench", "Tools.Release", "Svc.Workflow"])
def test_an_app_only_token_in_the_user_assertion_is_refused(env, client, assertion_role):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    forged = support.app_token(assertion_role, aud=support.WORKBENCH_CLIENT)           # the workbench MI, an agent or a project identity, with the right audience
    resp = client.post("/approvals/sign", json={"presentation_ref": "PRS-1", "gate": "G1", "gate_id": gate_id, "decision": "approve"}, headers=support.with_user(support.app_token("Svc.Workbench"), forged))
    assert resp.status_code == 403 and resp.json() == {"error": "WRONG_TOKEN_TYPE"}
    assert env.db.q("SELECT count(*) FROM apr.approval_token") == [(0,)]


def test_an_agent_or_project_identity_as_the_calling_app_is_refused(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    user = support.user_token("Examiner")
    for role in ("Tools.Release", "Svc.Adapters", "Svc.Apim", "Svc.Workflow", "Svc.BankSystems"):
        resp = client.post("/approvals/sign", json={"presentation_ref": "PRS-1", "gate": "G1", "gate_id": gate_id, "decision": "approve"}, headers=support.with_user(support.app_token(role), user))
        assert resp.status_code == 403, role


def test_a_user_token_for_the_wrong_audience_or_without_an_upn_is_refused(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    body = {"presentation_ref": "PRS-1", "gate": "G1", "gate_id": gate_id, "decision": "approve"}
    other = client.post("/approvals/sign", json=body, headers=support.with_user(support.app_token("Svc.Workbench"), support.user_token("Examiner", aud=support.PLATFORM_CLIENT)))
    assert other.status_code == 401
    no_upn = client.post("/approvals/sign", json=body, headers=support.with_user(support.app_token("Svc.Workbench"), support.user_token("Examiner", upn=None)))
    assert no_upn.status_code == 403 and no_upn.json() == {"error": "IDENTITY_INCOMPLETE"}


# ------------------------------------------------------------------------------------------------------------------------- fresh authentication
def test_stale_authentication_is_refused_by_the_middleware_and_again_by_the_service(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    assert env.sign(client, "PRS-1", "G1", gate_id, "approve", auth_age=400).json() == {"error": "STALE_AUTH"}     # beyond the middleware's own skew
    between = env.sign(client, "PRS-1", "G1", gate_id, "approve", auth_age=330)                                      # inside the middleware's skew, beyond 300 s
    assert between.status_code == 403 and between.json() == {"error": "STALE_AUTH"}
    assert env.sign(client, "PRS-1", "G1", gate_id, "approve", auth_age=None).json() == {"error": "STALE_AUTH"}      # no auth_time claim at all
    assert env.db.q("SELECT count(*) FROM apr.approval_token") == [(0,)] and env.db.q("SELECT status FROM apr.approval_gate") == [("open",)]
    assert env.sign(client, "PRS-1", "G1", gate_id, "approve", auth_age=299).status_code == 201                      # fresh: signs


# ------------------------------------------------------------------------------------------------------------------------- role, gate, decision
@pytest.mark.parametrize("gate, wrong", [("G1", "ShariaBoard"), ("G2", "Examiner"), ("G3", "Examiner"), ("G4", "Compliance.Officer"), ("HSA", "Examiner")])
def test_the_user_must_hold_the_gates_role(env, client, gate, wrong):
    env.db.presentation("PRS-1", amount="250000")
    gate_id = env.open_gate(client, "PRS-1", gate, deadline="2027-01-15T09:00:00Z" if gate == "G4" else None).json()["gate_id"]
    decision = next(iter(DECISIONS[gate]))
    resp = env.sign(client, "PRS-1", gate, gate_id, decision, role=wrong, **({"hsa_reference": "HSA-2027-001"} if gate == "HSA" else {}))
    assert resp.status_code == 403 and resp.json() == {"error": "ROLE_MISMATCH"}


def test_a_gate_closes_with_its_first_signature_and_a_second_signature_is_refused(env, client):
    gate_id, first = open_and_sign(env, client, "G1", "approve", oid=OID_A)
    assert first.status_code == 201
    second = env.sign(client, "PRS-1", "G1", gate_id, "approve", oid=OID_B)
    assert second.status_code == 409 and second.json() == {"error": "GATE_NOT_OPEN"}
    assert env.db.q("SELECT count(*) FROM apr.approval_token") == [(1,)]


def test_unknown_gate_wrong_presentation_wrong_gate_and_disallowed_decisions(env, client):
    env.db.presentation("PRS-2")
    gate_id = env.open_gate(client, "PRS-1", "G1", allowed=["refuse"]).json()["gate_id"]
    assert env.sign(client, "PRS-1", "G1", str(uuid.uuid4()), "refuse").json() == {"error": "GATE_UNKNOWN"}
    assert env.sign(client, "PRS-2", "G1", gate_id, "refuse").json() == {"error": "GATE_MISMATCH"}
    assert env.sign(client, "PRS-1", "G1", gate_id, "approve").json() == {"error": "DECISION_NOT_ALLOWED"}           # the gate was opened for a refusal only
    assert env.sign(client, "PRS-1", "G1", gate_id, "anything").json() == {"error": "DECISION_NOT_ALLOWED"}
    assert env.sign(client, "PRS-1", "G1", gate_id, "refuse").status_code == 201


def test_an_hsa_ruling_token_covers_the_gate_evidence_and_optionally_binds_the_reference(env, client):
    gate_id = env.open_gate(client, "PRS-1", "HSA").json()["gate_id"]
    for bad in ({"hsa_reference": "x"}, {"hsa_reference": "!!!"}):
        assert env.sign(client, "PRS-1", "HSA", gate_id, "endorsed", **bad).json() == {"error": "HSA_REFERENCE_INVALID"}
    plain = env.sign(client, "PRS-1", "HSA", gate_id, "endorsed")                                  # the workbench's four-field body: the reference travels in the hsa_ruling event
    assert plain.status_code == 201
    claims = verifier("workflow").verify(stored_jws(env, plain.json()["token_id"]), presentation_ref="PRS-1", gate="HSA", expected_evidence_hash=support.EVIDENCE)
    assert claims.decision == "endorsed"


def test_an_hsa_reference_given_at_signing_is_bound_into_the_token(env, client):
    gate_id = env.open_gate(client, "PRS-1", "HSA").json()["gate_id"]
    ok = env.sign(client, "PRS-1", "HSA", gate_id, "endorsed", hsa_reference="HSA-2027-014")
    assert ok.status_code == 201
    claims = verifier("workflow").verify(stored_jws(env, ok.json()["token_id"]), presentation_ref="PRS-1", gate="HSA", expected_evidence_hash=hsa_ruling_digest(support.EVIDENCE, "endorsed", "HSA-2027-014"))
    assert claims.decision == "endorsed"
    with pytest.raises(ApprovalError) as exc:                       # the plain gate evidence does not match: the reference is bound into the token
        verifier("workflow").verify(stored_jws(env, ok.json()["token_id"]), presentation_ref="PRS-1", gate="HSA", expected_evidence_hash=support.EVIDENCE)
    assert exc.value.code == "EVIDENCE_MISMATCH"


def test_a_reference_on_any_other_gate_is_refused(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G2").json()["gate_id"]
    assert env.sign(client, "PRS-1", "G2", gate_id, "approve", hsa_reference="HSA-2027-014").json() == {"error": "HSA_REFERENCE_NOT_ALLOWED"}


def test_the_hsa_digest_formula_is_fixed_the_workflow_uses_the_same_vector():
    assert hsa_ruling_digest("A" * 64, "rejected", " HSA-1 ") == evidence_hash({"gate_evidence_hash": "a" * 64, "hsa_reference": "HSA-1", "ruling": "rejected"})


HSA_GOLDEN = "e56969a62f4c50ed9b90a50684bb3cc715263d3fa26b0b7ba291e1f9bc782424"        # pinned: the workflow's test_events.py asserts the same vector


def test_golden_hsa_vector():
    # the same vector is asserted in the workflow tests (tests/test_events.py::test_hsa_digest_golden): both sides must keep it
    digest = hsa_ruling_digest("a" * 64, "endorsed", "HSA-2027-014")
    assert digest == hsa_ruling_digest("A" * 64, "endorsed", "HSA-2027-014")
    assert digest == HSA_GOLDEN


# ------------------------------------------------------------------------------------------------------------------------- segregation of duties (by oid)
def test_g1_the_editor_of_a_finding_cannot_approve_it_but_another_examiner_can(env, client):
    """RJ-12: the Examiner edits a finding, then tries to approve it: refused SELF_APPROVAL (403); the team lead (also Examiner) approves; both identities are recorded."""
    env.db.raw.execute("INSERT INTO wf.finding_decision VALUES ('d1', 'PRS-1', 'F-01', 'edit', ?, 'ex@example.test', '2027-01-15 07:00:00')", (OID_A,))
    env.db.raw.commit()
    gate_id = env.open_gate(client, "PRS-1", "G1", allowed=["refuse"]).json()["gate_id"]
    refused = env.sign(client, "PRS-1", "G1", gate_id, "refuse", oid=OID_A)
    assert refused.status_code == 403 and refused.json() == {"error": "SELF_APPROVAL"}
    assert env.db.q("SELECT status FROM apr.approval_gate") == [("open",)]                                   # the gate stays open for the checker
    assert env.sign(client, "PRS-1", "G1", gate_id, "refuse", oid=OID_B, role="Examiner").status_code == 201
    assert env.db.q("SELECT approver_oid FROM apr.signer_history") == [(OID_B,)]
    assert env.db.q("SELECT editor_oid FROM wf.finding_decision") == [(OID_A,)]                                # maker and checker are both on record


def test_g1_comparison_is_by_oid_never_by_upn(env, client):
    env.db.raw.execute("INSERT INTO wf.finding_decision VALUES ('d1', 'PRS-1', 'F-01', 'edit', ?, 'same.upn@example.test', '2027-01-15 07:00:00')", (OID_A,))
    env.db.raw.commit()
    gate_id = env.open_gate(client, "PRS-1", "G1", allowed=["refuse"]).json()["gate_id"]
    assert env.sign(client, "PRS-1", "G1", gate_id, "refuse", oid=OID_B).status_code == 201                  # same UPN text, different oid: allowed


def test_a_rejection_or_acceptance_does_not_make_the_examiner_a_maker(env, client):
    env.db.raw.execute("INSERT INTO wf.finding_decision VALUES ('d1', 'PRS-1', 'F-01', 'reject', ?, 'ex@example.test', '2027-01-15 07:00:00')", (OID_A,))
    env.db.raw.commit()
    gate_id = env.open_gate(client, "PRS-1", "G1", allowed=["approve"]).json()["gate_id"]
    assert env.sign(client, "PRS-1", "G1", gate_id, "approve", oid=OID_A).status_code == 201


def test_g2_and_g3_cannot_be_signed_by_the_same_person_in_either_order(env, client):
    g3, ok = open_and_sign(env, client, "G3", "release", oid=OID_A)
    assert ok.status_code == 201
    g2 = env.open_gate(client, "PRS-1", "G2").json()["gate_id"]
    # one person holding both roles (an operator who was granted the extra role) is refused on the second gate
    refused = env.sign(client, "PRS-1", "G2", g2, "approve", oid=OID_A)
    assert refused.status_code == 403 and refused.json() == {"error": "SAME_PERSON_G2_G3"}
    assert env.sign(client, "PRS-1", "G2", g2, "approve", oid=OID_B).status_code == 201
    env.db.presentation("PRS-9")
    g2b, ok2 = open_and_sign(env, client, "G2", "approve", ref="PRS-9", oid=OID_C)
    g3b = env.open_gate(client, "PRS-9", "G3").json()["gate_id"]
    assert env.sign(client, "PRS-9", "G3", g3b, "release", oid=OID_C).json() == {"error": "SAME_PERSON_G2_G3"}


def test_g4_the_approver_is_none_of_the_earlier_signers(env, client):
    env.db.presentation("PRS-1", amount="250000", currency="USD")
    open_and_sign(env, client, "G1", "approve", oid=OID_A)
    open_and_sign(env, client, "G2", "approve", oid=OID_B)
    g4 = env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T09:00:00Z").json()["gate_id"]
    for prior in (OID_A, OID_B):
        refused = env.sign(client, "PRS-1", "G4", g4, "approve", oid=prior)
        assert refused.status_code == 403 and refused.json() == {"error": "PRIOR_SIGNER"}
    assert env.sign(client, "PRS-1", "G4", g4, "approve", oid=OID_C).status_code == 201


def test_the_first_sod_check_reads_the_ledger_so_a_missing_or_forged_history_row_changes_nothing(env, client):
    """the first check rebuilds the signer set from ``apr.approval_token`` (like the acting systems), not from the ``apr.signer_history`` index. Deleting the history rows does not let a
    prior signer sign G4; a forged history row does not block an honest approver. The acting systems still verify every stored JWS and rebuild the set themselves."""
    env.db.presentation("PRS-1", amount="250000")
    _, ok = open_and_sign(env, client, "G1", "approve", oid=OID_A)
    token_id = ok.json()["token_id"]
    env.db.raw.execute("DELETE FROM apr.signer_history")                                     # the index is gone ...
    env.db.raw.execute("INSERT INTO apr.signer_history (token_id, presentation_ref, gate, approver_oid, role, signed_at) VALUES (?, 'PRS-1', 'G3', ?, 'Compliance.Officer', '2027-01-15 08:00:00')",
                       (str(uuid.uuid4()), OID_C))                                            # ... and replaced by a forged row naming OID_C
    env.db.raw.commit()
    g4 = env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T09:00:00Z").json()["gate_id"]
    refused = env.sign(client, "PRS-1", "G4", g4, "approve", oid=OID_A)
    assert refused.status_code == 403 and refused.json() == {"error": "PRIOR_SIGNER"}         # ... the ledger still says OID_A signed G1
    assert env.sign(client, "PRS-1", "G4", g4, "approve", oid=OID_C).status_code == 201       # the forged index row does not count
    stored = [r[0] for r in env.db.q("SELECT token_jws FROM apr.approval_token ORDER BY signed_at")]
    claims_g4 = verifier("payment").verify(stored[1], presentation_ref="PRS-1", expected_evidence_hash=support.EVIDENCE)
    signers = verifier("payment").rebuild_signer_set(stored, presentation_ref="PRS-1")
    from tfdemo_common.approval import check_sod

    with pytest.raises(ApprovalError) as exc:                                                  # the acting system's own second check agrees on the earlier signer
        check_sod(gate="G4", approver_oid=OID_A, signers=signers, exclude_token_id=claims_g4.jti)
    assert exc.value.code == "PRIOR_SIGNER" and token_id in {s.token_id for s in signers}


def test_the_repository_reads_no_signer_history(env):
    import inspect
    import re

    from approval_service import repository

    code = re.sub(r'""".*?"""', "", inspect.getsource(repository.signers_of), flags=re.S)       # the SQL, not the docstring
    assert "signer_history" not in code and "apr.approval_token" in code


# ------------------------------------------------------------------------------------------------------------------------- G4: limit, FX, expiry
@pytest.mark.parametrize("amount, currency, required", [("100000.00", "USD", False), ("100000.01", "USD", True), ("367250.00", "AED", False), ("367250.01", "AED", True),
                                                          ("92000.00", "EUR", False), ("92000.01", "EUR", True), ("95000", "EUR", True), ("350000", "AED", False)])
def test_g4_applies_only_above_the_usd_limit_with_the_synthetic_fx_table(env, client, amount, currency, required):
    env.db.presentation("PRS-1", amount=amount, currency=currency)
    resp = env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T09:00:00Z")
    assert (resp.status_code == 201) is required
    if not required:
        assert resp.json() == {"error": "G4_NOT_REQUIRED"}


def test_the_limit_is_data_not_code(env, client):
    env.db.presentation("PRS-1", amount="60000", currency="USD")
    assert env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T09:00:00Z").status_code == 422
    env.db.raw.execute("UPDATE dir.app_setting SET setting_value = '50000' WHERE setting_key = 'G4_LIMIT_USD'")
    env.db.raw.commit()
    assert env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T09:00:00Z").status_code == 201


def test_g4_needs_a_deadline_and_the_token_never_outlives_the_fee_quote(env, client):
    env.db.presentation("PRS-1", amount="250000")
    assert env.open_gate(client, "PRS-1", "G4").json() == {"error": "DEADLINE_REQUIRED"}
    gate_id = env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T08:10:00Z").json()["gate_id"]          # quote expires 600 s after the (fixed) clock
    resp = env.sign(client, "PRS-1", "G4", gate_id, "approve", oid=OID_A)
    assert resp.status_code == 201 and resp.json()["exp"] == int(support.NOW) + 600                              # exp <= quote expiry (ttl would be 1800 s)


def test_g4_after_the_quote_expiry_nothing_is_signed(env, client):
    env.db.presentation("PRS-1", amount="250000")
    gate_id = env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T07:59:00Z").json()["gate_id"]
    assert env.sign(client, "PRS-1", "G4", gate_id, "approve").json() == {"error": "GATE_EXPIRED"}
    assert env.db.q("SELECT status FROM apr.approval_gate") == [("open",)]


def test_an_unknown_currency_cannot_open_a_g4_gate(env, client):
    env.db.presentation("PRS-1", amount="250000", currency="JPY")
    assert env.open_gate(client, "PRS-1", "G4", deadline="2027-01-15T09:00:00Z").json() == {"error": "CURRENCY_UNKNOWN"}


# ------------------------------------------------------------------------------------------------------------------------- opening gates
def test_opening_is_idempotent_for_the_same_evidence_and_refused_for_different_evidence(env, client):
    one = env.open_gate(client, "PRS-1", "G1")
    two = env.open_gate(client, "PRS-1", "G1")
    assert (one.status_code, two.status_code) == (201, 200) and one.json()["gate_id"] == two.json()["gate_id"]
    different = env.open_gate(client, "PRS-1", "G1", evidence="b" * 64)
    assert different.status_code == 409 and different.json() == {"error": "GATE_OPEN_DIFFERENT"}
    assert env.db.q("SELECT count(*) FROM apr.approval_gate") == [(1,)]


def test_an_unknown_presentation_and_malformed_bodies_cannot_open_a_gate(env, client):
    assert env.open_gate(client, "NOPE", "G1").json() == {"error": "PRESENTATION_UNKNOWN"}
    assert client.post("/approvals/gates", json={"presentation_ref": "PRS-1", "gate": "G1", "evidence_hash": "xyz"}, headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 422
    assert env.open_gate(client, "PRS-1", "G3", allowed=["approve"]).json() == {"error": "DECISION_NOT_ALLOWED"}


def test_gate_status_for_the_workflow_and_the_workbench_has_no_identity_and_no_token(env, client):
    gate_id, resp = open_and_sign(env, client, "G1", "approve", oid=OID_A)
    for role in ("Svc.Workflow", "Svc.Workbench"):
        out = client.get("/approvals/presentations/PRS-1/gates", headers=support.bearer(support.app_token(role)))
        assert out.status_code == 200
        gate = out.json()["gates"][0]
        assert gate["status"] == "signed" and gate["token_id"] == resp.json()["token_id"] and gate["decision"] == "approve"
        assert OID_A not in json.dumps(out.json()) and "token_jws" not in json.dumps(out.json())


# ------------------------------------------------------------------------------------------------------------------------- failures
def test_a_signing_failure_leaves_the_gate_open_and_records_nothing(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    env.signer.fail = True
    resp = env.sign(client, "PRS-1", "G1", gate_id, "approve", oid=OID_A)
    assert resp.status_code == 503 and resp.json() == {"error": "SIGNING_UNAVAILABLE"}
    assert env.db.q("SELECT status FROM apr.approval_gate") == [("open",)] and env.db.q("SELECT count(*) FROM apr.approval_token") == [(0,)] and env.db.q("SELECT count(*) FROM apr.signer_history") == [(0,)]
    env.signer.fail = False
    assert env.sign(client, "PRS-1", "G1", gate_id, "approve", oid=OID_A).status_code == 201            # a retry succeeds


def test_responses_never_echo_tokens_bodies_or_identities(env, client):
    gate_id = env.open_gate(client, "PRS-1", "G1").json()["gate_id"]
    resp = env.sign(client, "PRS-1", "G1", gate_id, "approve", role="ShariaBoard", oid=OID_A)
    assert resp.status_code == 403 and OID_A not in resp.text and "eyJ" not in resp.text
