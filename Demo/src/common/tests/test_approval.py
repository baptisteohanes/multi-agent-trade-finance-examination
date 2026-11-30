"""Approval-token verification (interfaces section 7; scenarios RL-4 and RL-5)."""

from __future__ import annotations

import sqlite3
import uuid

import jwt
import pytest
from conftest import NOW

from tfdemo_common.approval import (
    GATE_ROLE, ApprovalError, ApprovalTokenVerifier, InMemoryNonceStore, KeyVaultPublicKeyProvider, Signer, SqlNonceStore,
    StaticPublicKeyProvider, UnknownKid, check_sod, ec_public_key_from_jwk,
)
from tfdemo_common.hashing import evidence_hash
from tfdemo_common.sql import transaction

VAULT = "https://kv-example.vault.azure.net"
KID = f"{VAULT}/keys/tf-approval-signing/{'a' * 32}"
REF = "TF-2026-0001"
EVIDENCE = {"payment": "instruction-1", "fee_quote_id": "FQ-1"}
EVIDENCE_HASH = evidence_hash(EVIDENCE)


def make_token(ec_key, *, gate="G4", aud="payment", ref=REF, oid=None, upn="approver@example.test", role=None, evidence=EVIDENCE_HASH,
               exp_in=600, nonce=None, jti=None, kid=KID, header_kid=None, alg="ES256", drop=(), extra=None, decision="approve"):
    claims = {
        "v": 1, "jti": jti or str(uuid.uuid4()), "gate": gate, "aud": aud, "presentation_ref": ref, "decision": decision,
        "evidence_hash": evidence, "approver_upn": upn, "approver_oid": oid or str(uuid.uuid4()), "role": role or GATE_ROLE[gate],
        "nonce": nonce or str(uuid.uuid4()), "kid": kid, "iat": int(NOW - 5), "exp": int(NOW + exp_in), "auth_time": int(NOW - 30),
    }
    claims.update(extra or {})
    for name in drop:
        claims.pop(name, None)
    return jwt.encode(claims, ec_key, algorithm=alg, headers={"kid": header_kid or kid, "typ": "JWT"})


@pytest.fixture
def verifier(ec_key):
    return ApprovalTokenVerifier(StaticPublicKeyProvider({KID: ec_key.public_key()}), audience="payment", clock=lambda: NOW)


def code_of(fn, *args, **kwargs):
    with pytest.raises(ApprovalError) as info:
        fn(*args, **kwargs)
    return info.value.code


# ------------------------------------------------------------------ single token
def test_valid_token(verifier, ec_key):
    claims = verifier.verify(make_token(ec_key), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH, gate="G4")
    assert claims.gate == "G4" and claims.role == "SecondApprover" and claims.aud == "payment"


def test_expired_token(verifier, ec_key):
    assert code_of(verifier.verify, make_token(ec_key, exp_in=-1), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "EXPIRED"
    assert code_of(verifier.verify, make_token(ec_key, exp_in=0), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "EXPIRED"


def test_wrong_audience(verifier, ec_key):
    token = make_token(ec_key, gate="G3", aud="hold-release")
    assert code_of(verifier.verify, token, presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "AUDIENCE_MISMATCH"


def test_wrong_evidence_hash_rl5(verifier, ec_key):
    tampered = evidence_hash({**EVIDENCE, "amount": "999999"})
    assert code_of(verifier.verify, make_token(ec_key, evidence=tampered), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "EVIDENCE_MISMATCH"
    # the comparison is on the recomputation the acting system supplies, in either letter case
    assert verifier.verify(make_token(ec_key), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH.upper())


def test_wrong_presentation_gate_and_role(verifier, ec_key):
    assert code_of(verifier.verify, make_token(ec_key), presentation_ref="TF-OTHER", expected_evidence_hash=EVIDENCE_HASH) == "PRESENTATION_MISMATCH"
    assert code_of(verifier.verify, make_token(ec_key), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH, gate="G3") == "GATE_MISMATCH"
    assert code_of(verifier.verify, make_token(ec_key, role="Examiner"), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "ROLE_MISMATCH"


def test_signature_algorithm_and_kid_checks(verifier, ec_key, other_ec_key):
    assert code_of(verifier.verify, make_token(other_ec_key), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "BAD_SIGNATURE"
    assert code_of(verifier.verify, make_token(ec_key, kid=f"{VAULT}/keys/other-key/{'b' * 32}"), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "UNKNOWN_KID"
    assert code_of(verifier.verify, make_token(ec_key, header_kid=KID, extra={"kid": f"{VAULT}/keys/tf-approval-signing/{'c' * 32}"}), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "MALFORMED"
    hs = jwt.encode({"v": 1}, "a-shared-secret-of-sufficient-length-0123456789", algorithm="HS256", headers={"kid": KID, "typ": "JWT"})
    assert code_of(verifier.verify, hs, presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "BAD_ALGORITHM"
    none = jwt.encode({"v": 1}, None, algorithm="none", headers={"kid": KID, "typ": "JWT"})
    assert code_of(verifier.verify, none, presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "BAD_ALGORITHM"
    assert code_of(verifier.verify, "not-a-jws", presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "MALFORMED"


@pytest.mark.parametrize("drop", ["jti", "gate", "aud", "evidence_hash", "approver_oid", "nonce", "exp", "auth_time", "role", "kid"])
def test_missing_claims_are_malformed(verifier, ec_key, drop):
    token = make_token(ec_key, drop=(drop,), header_kid=KID)
    assert code_of(verifier.verify, token, presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "MALFORMED"


def test_malformed_values(verifier, ec_key):
    for extra in ({"gate": "G9"}, {"aud": "anyone"}, {"v": 2}, {"approver_oid": "not-a-guid"}, {"evidence_hash": "xyz"}, {"exp": "tomorrow"}):
        token = make_token(ec_key, extra=extra)
        assert code_of(verifier.verify, token, presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH) == "MALFORMED"


def test_audience_must_be_a_known_audience(ec_key):
    with pytest.raises(ValueError):
        ApprovalTokenVerifier(StaticPublicKeyProvider({}), audience="everyone")


# ------------------------------------------------------------------ nonce (per acting system)
def test_replayed_nonce_is_refused_in_memory(verifier, ec_key):
    token = make_token(ec_key)
    store = InMemoryNonceStore()
    ledger = [token]
    kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=ledger, nonce_store=store)
    assert verifier.authorise(token, **kwargs).gate == "G4"
    assert code_of(verifier.authorise, token, **kwargs) == "NONCE_USED"          # RL-4


@pytest.fixture
def sql():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("ATTACH DATABASE ':memory:' AS pay")
    conn.execute("CREATE TABLE pay.used_nonce (nonce TEXT PRIMARY KEY, token_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, used_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    return conn


def test_nonce_recorded_in_the_actions_transaction(verifier, ec_key, sql):
    token = make_token(ec_key)
    cur = sql.cursor()
    kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=[token])
    cur.execute("BEGIN")
    verifier.authorise(token, nonce_store=SqlNonceStore(cur, "pay.used_nonce"), **kwargs)
    cur.execute("ROLLBACK")                                               # the action failed: the nonce is not burnt
    assert sql.execute("SELECT COUNT(*) FROM pay.used_nonce").fetchone()[0] == 0
    cur.execute("BEGIN")
    verifier.authorise(token, nonce_store=SqlNonceStore(cur, "pay.used_nonce"), **kwargs)
    cur.execute("COMMIT")
    assert sql.execute("SELECT COUNT(*) FROM pay.used_nonce").fetchone()[0] == 1
    assert code_of(verifier.authorise, token, nonce_store=SqlNonceStore(sql.cursor(), "pay.used_nonce"), **kwargs) == "NONCE_USED"


def test_sql_nonce_store_only_writes_the_four_acting_system_tables(sql):
    for table in ("cbs.used_nonce", "pay.used_nonce", "tfs.used_nonce", "wf.used_nonce"):
        SqlNonceStore(sql.cursor(), table)
    with pytest.raises(ValueError):
        SqlNonceStore(sql.cursor(), "apr.approval_token; DROP TABLE x")


def test_transaction_helper_rolls_back_on_error(sql):
    class Conn:
        def __init__(self, inner):
            self.inner = inner
        def cursor(self):
            return self.inner.cursor()
        def commit(self):
            self.inner.execute("COMMIT")
        def rollback(self):
            self.inner.execute("ROLLBACK")

    conn = Conn(sql)
    sql.execute("BEGIN")
    with pytest.raises(RuntimeError):
        with transaction(conn) as cur:
            cur.execute("INSERT INTO pay.used_nonce (nonce, token_id, presentation_ref, gate) VALUES ('n', 't', 'r', 'G4')")
            raise RuntimeError("action failed")
    assert sql.execute("SELECT COUNT(*) FROM pay.used_nonce").fetchone()[0] == 0


# ------------------------------------------------------------------ segregation of duties (by oid, never by UPN)
def signer(gate, oid, token_id=None):
    return Signer(token_id or str(uuid.uuid4()), gate, oid, GATE_ROLE[gate], "approve")


def test_g4_approver_must_not_be_an_earlier_signer():
    oid = str(uuid.uuid4())
    with pytest.raises(ApprovalError) as info:
        check_sod(gate="G4", approver_oid=oid, signers=[signer("G1", str(uuid.uuid4())), signer("G2", oid)])
    assert info.value.code == "PRIOR_SIGNER"
    check_sod(gate="G4", approver_oid=str(uuid.uuid4()), signers=[signer("G1", oid), signer("G2", str(uuid.uuid4()))])


def test_same_person_cannot_sign_g2_and_g3():
    oid = str(uuid.uuid4())
    for gate, other in (("G3", "G2"), ("G2", "G3")):
        with pytest.raises(ApprovalError) as info:
            check_sod(gate=gate, approver_oid=oid, signers=[signer(other, oid)])
        assert info.value.code == "SAME_PERSON_G2_G3"
    check_sod(gate="G3", approver_oid=oid, signers=[signer("G1", oid)])    # G1 and G3 by one person is not this rule


def test_finding_editor_cannot_approve_g1():
    editor = str(uuid.uuid4())
    with pytest.raises(ApprovalError) as info:
        check_sod(gate="G1", approver_oid=editor, signers=[], finding_editor_oids=[editor, str(uuid.uuid4())])
    assert info.value.code == "SELF_APPROVAL"
    check_sod(gate="G1", approver_oid=str(uuid.uuid4()), signers=[], finding_editor_oids=[editor])


def test_sod_compares_oid_not_upn_and_normalises_guid_case(verifier, ec_key):
    shared_upn = "same.person@example.test"
    first_oid, second_oid = str(uuid.uuid4()), str(uuid.uuid4())
    g2 = make_token(ec_key, gate="G2", aud="workflow", oid=first_oid, upn=shared_upn)
    g4 = make_token(ec_key, oid=second_oid, upn=shared_upn)               # same UPN, different oid: a different person for SoD
    kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=[g2, g4], nonce_store=InMemoryNonceStore())
    assert verifier.authorise(g4, **kwargs).approver_oid == second_oid
    # same oid, different UPN and upper-case GUID text: the same person
    g2b = make_token(ec_key, gate="G2", aud="workflow", oid=first_oid.upper(), upn="other.name@example.test")
    g4b = make_token(ec_key, oid=first_oid, upn="a.third.name@example.test")
    kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=[g2b, g4b], nonce_store=InMemoryNonceStore())
    assert code_of(verifier.authorise, g4b, **kwargs) == "PRIOR_SIGNER"


# ------------------------------------------------------------------ signer set rebuilt from the stored tokens
def test_other_gates_are_checked_for_signature_gate_role_and_presentation_only(verifier, ec_key):
    expired_g1 = make_token(ec_key, gate="G1", aud="workflow", exp_in=-10_000)      # expiry and audience do not matter for evidence tokens
    signers = verifier.rebuild_signer_set([expired_g1], presentation_ref=REF)
    assert [s.gate for s in signers] == ["G1"]


def test_a_bad_stored_token_fails_the_check(verifier, ec_key, other_ec_key):
    good = make_token(ec_key)
    forged = make_token(other_ec_key, gate="G2", aud="workflow")
    foreign_case = make_token(ec_key, gate="G2", aud="workflow", ref="TF-OTHER")
    wrong_role = make_token(ec_key, gate="G2", aud="workflow", role="Examiner")
    for bad in (forged, foreign_case, wrong_role):
        kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=[good, bad], nonce_store=InMemoryNonceStore())
        assert code_of(verifier.authorise, good, **kwargs) == "LEDGER_TOKEN_INVALID"


def test_presented_token_must_be_in_the_ledger(verifier, ec_key):
    token = make_token(ec_key)
    kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, nonce_store=InMemoryNonceStore())
    assert code_of(verifier.authorise, token, stored_tokens=[], **kwargs) == "TOKEN_NOT_IN_LEDGER"


def test_g4_exp_must_not_exceed_the_fee_quote(verifier, ec_key):
    token = make_token(ec_key, exp_in=600)
    kwargs = dict(presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=[token], nonce_store=InMemoryNonceStore())
    assert code_of(verifier.authorise, token, quote_expires_at=int(NOW + 599), **kwargs) == "EXP_EXCEEDS_QUOTE"
    assert verifier.authorise(token, quote_expires_at=int(NOW + 600), **kwargs)


def test_a_failed_check_does_not_burn_the_nonce(verifier, ec_key):
    token = make_token(ec_key)
    store = InMemoryNonceStore()
    assert code_of(verifier.authorise, token, presentation_ref=REF, gate="G4", expected_evidence_hash="0" * 64, stored_tokens=[token], nonce_store=store) == "EVIDENCE_MISMATCH"
    assert verifier.authorise(token, presentation_ref=REF, gate="G4", expected_evidence_hash=EVIDENCE_HASH, stored_tokens=[token], nonce_store=store)


# ------------------------------------------------------------------ key access: public key only
class FakeKeyClient:
    """Returns what ``KeyClient.get_key`` returns: the SDK's own ``JsonWebKey`` whose ``kty`` / ``crv`` are ``KeyType`` / ``KeyCurveName`` enums (``str(KeyType.ec)`` is ``'KeyType.ec'``,
    not ``'EC'``) and whose coordinates are ``bytes``. HP-1 failed live (``UNKNOWN_KID``) because an earlier double returned plain strings."""

    def __init__(self, ec_key, *, kty=None, crv=None):
        from azure.keyvault.keys import JsonWebKey, KeyCurveName, KeyType

        self.calls = []
        numbers = ec_key.public_key().public_numbers()
        self._jwk = JsonWebKey(kty=kty or KeyType.ec, crv=crv or KeyCurveName.p_256, x=numbers.x.to_bytes(32, "big"), y=numbers.y.to_bytes(32, "big"))

    def get_key(self, name, version):
        self.calls.append((name, version))
        return type("Key", (), {"key": self._jwk})()


def test_the_fake_key_client_really_returns_sdk_enums(ec_key):
    """Guards the guard: if the SDK ever returned plain strings this double would stop reproducing the live shape."""
    from enum import Enum

    jwk = FakeKeyClient(ec_key).get_key("tf-approval-signing", "a" * 32).key
    assert isinstance(jwk.kty, Enum) and isinstance(jwk.crv, Enum) and isinstance(jwk.x, bytes)
    assert str(jwk.crv) != "P-256" and str(jwk.kty) != "EC"


def test_key_vault_provider_reads_the_public_key_once_per_kid(ec_key):
    client = FakeKeyClient(ec_key)
    provider = KeyVaultPublicKeyProvider(VAULT, client=client)
    verifier = ApprovalTokenVerifier(provider, audience="payment", clock=lambda: NOW)
    token = make_token(ec_key)
    for _ in range(3):
        verifier.verify(token, presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH)
    assert client.calls == [("tf-approval-signing", "a" * 32)]


@pytest.mark.parametrize(
    "kid",
    [
        "https://evil.vault.azure.net/keys/tf-approval-signing/" + "a" * 32,
        f"{VAULT}/keys/another-key/" + "a" * 32,
        f"{VAULT}/keys/tf-approval-signing/",
        f"{VAULT}/keys/tf-approval-signing/not-a-version",
        f"{VAULT}/keys/tf-approval-signing/{'a' * 32}/extra",
        "tf-approval-signing",
    ],
)
def test_key_vault_provider_refuses_foreign_kids_without_a_vault_call(ec_key, kid):
    client = FakeKeyClient(ec_key)
    with pytest.raises(UnknownKid):
        KeyVaultPublicKeyProvider(VAULT, client=client).get_public_key(kid)
    assert client.calls == []


def test_jwk_conversion_refuses_non_p256_keys(ec_key):
    with pytest.raises(UnknownKid):
        ec_public_key_from_jwk({"kty": "RSA", "crv": "", "x": b"", "y": b""})
    with pytest.raises(UnknownKid):
        ec_public_key_from_jwk({"kty": "EC", "crv": "P-384", "x": b"\x01", "y": b"\x01"})


@pytest.mark.parametrize("kty_name", ["ec", "ec_hsm"])
def test_the_sdk_jsonwebkey_with_enum_kty_and_crv_is_converted_and_verifies_a_token(ec_key, kty_name):
    from azure.keyvault.keys import KeyType

    client = FakeKeyClient(ec_key, kty=getattr(KeyType, kty_name))
    public = KeyVaultPublicKeyProvider(VAULT, client=client).get_public_key(KID)
    assert public.public_numbers() == ec_key.public_key().public_numbers()
    verifier = ApprovalTokenVerifier(KeyVaultPublicKeyProvider(VAULT, client=client), audience="payment", clock=lambda: NOW)
    assert verifier.verify(make_token(ec_key), presentation_ref=REF, expected_evidence_hash=EVIDENCE_HASH)


def test_jwk_conversion_accepts_the_enum_and_the_plain_string_forms_alike(ec_key):
    from azure.keyvault.keys import JsonWebKey, KeyCurveName, KeyType

    n = ec_key.public_key().public_numbers()
    x, y = n.x.to_bytes(32, "big"), n.y.to_bytes(32, "big")
    for jwk in (JsonWebKey(kty=KeyType.ec, crv=KeyCurveName.p_256, x=x, y=y), JsonWebKey(kty="EC", crv="P-256", x=x, y=y), {"kty": KeyType.ec, "crv": KeyCurveName.p_256, "x": x, "y": y},
                {"kty": "EC", "crv": "P-256", "x": bytearray(x), "y": bytearray(y)}):
        assert ec_public_key_from_jwk(jwk).public_numbers() == n


def test_jwk_conversion_refuses_non_p256_enum_keys(ec_key):
    from azure.keyvault.keys import JsonWebKey, KeyCurveName, KeyType

    with pytest.raises(UnknownKid):
        ec_public_key_from_jwk(JsonWebKey(kty=KeyType.ec, crv=KeyCurveName.p_384, x=b"\x01", y=b"\x01"))
    with pytest.raises(UnknownKid):
        ec_public_key_from_jwk(JsonWebKey(kty=KeyType.rsa, crv=KeyCurveName.p_256, x=b"\x01", y=b"\x01"))
    with pytest.raises(UnknownKid):
        KeyVaultPublicKeyProvider(VAULT, client=FakeKeyClient(ec_key, crv=KeyCurveName.p_521)).get_public_key(KID)


def test_the_library_cannot_sign():
    import tfdemo_common.approval as module

    assert not any(hasattr(module, name) for name in ("sign", "sign_token", "create_token", "encode"))
