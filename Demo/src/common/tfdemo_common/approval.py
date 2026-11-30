"""Approval-token verification library (interfaces section 7; Details section 6).

The signer is ``approval-service`` (ES256 through Key Vault ``keys/sign``). Every acting system (``workflow``, ``sim-core-banking``,
``sim-payment-hub``, ``sim-trade-finance``) verifies independently with this module and holds the **public key only** (``keys/read``): the
provider returns public keys and nothing here can sign.

Order of the acting system's check (interfaces section 7.4):

1. signature with the cached public key of the token's ``kid`` (algorithm ``ES256`` only; a ``kid`` outside ``tf-approval-signing`` is refused);
2. ``aud`` equals the system's own audience;  3. ``exp``;  4. ``presentation_ref``;  5. ``role`` matches the gate;  6. ``evidence_hash`` equals the
   system's own recomputation;
7. segregation of duties from the signer set the system **rebuilds itself** from every verified token of the presentation in ``apr.approval_token``
   (never from ``apr.signer_history`` alone), compared by ``oid`` and never by UPN;
8. the nonce is inserted into the system's own ``used_nonce`` table **in the same transaction as the action**; a replay is ``NONCE_USED``.

:meth:`ApprovalTokenVerifier.authorise` runs the whole chain. Tokens of other gates of the same presentation are verified for signature, gate,
role and presentation only (they are evidence, not the authorisation of this action).
"""

from __future__ import annotations

import hmac
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

import jwt

from .hashing import is_sha256_hex
from .sql import is_integrity_error

GATES = ("G1", "G2", "G3", "G4", "HSA")
GATE_ROLE: Mapping[str, str] = {"G1": "Examiner", "G2": "ShariaBoard", "HSA": "ShariaBoard", "G3": "Compliance.Officer", "G4": "SecondApprover"}
AUDIENCES = ("workflow", "notice", "hold-release", "payment")
SIGNING_KEY_NAME = "tf-approval-signing"
NONCE_TABLES = frozenset({"cbs.used_nonce", "pay.used_nonce", "tfs.used_nonce", "wf.used_nonce"})
_VERSION = re.compile(r"^[0-9a-fA-F]{32}$")


class ApprovalError(Exception):
    """Verification failed. ``code`` is one of the stable reason codes below; the message never contains token content."""

    CODES = (
        "MALFORMED", "BAD_ALGORITHM", "UNKNOWN_KID", "BAD_SIGNATURE", "AUDIENCE_MISMATCH", "EXPIRED", "PRESENTATION_MISMATCH",
        "GATE_MISMATCH", "ROLE_MISMATCH", "EVIDENCE_MISMATCH", "EXP_EXCEEDS_QUOTE", "LEDGER_TOKEN_INVALID", "TOKEN_NOT_IN_LEDGER",
        "SELF_APPROVAL", "PRIOR_SIGNER", "SAME_PERSON_G2_G3", "NONCE_USED",
    )

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class UnknownKid(KeyError):
    pass


# ------------------------------------------------------------------ claims
def _norm_oid(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value))).lower()
    except (ValueError, AttributeError, TypeError):
        raise ApprovalError("MALFORMED") from None


@dataclass(frozen=True)
class ApprovalClaims:
    v: int
    jti: str
    gate: str
    aud: str
    presentation_ref: str
    decision: str
    evidence_hash: str
    approver_upn: str
    approver_oid: str
    role: str
    nonce: str
    kid: str
    iat: int
    exp: int
    auth_time: int

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ApprovalClaims":
        try:
            def text(name: str) -> str:
                value = raw[name]
                if not isinstance(value, str) or not value:
                    raise ApprovalError("MALFORMED")
                return value

            def integer(name: str) -> int:
                value = raw[name]
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ApprovalError("MALFORMED")
                return value

            gate, aud = text("gate"), text("aud")
            evidence = text("evidence_hash").lower()
            if raw.get("v") != 1 or gate not in GATES or aud not in AUDIENCES or not is_sha256_hex(evidence):
                raise ApprovalError("MALFORMED")
            return cls(
                v=1, jti=_norm_oid(text("jti")), gate=gate, aud=aud, presentation_ref=text("presentation_ref"), decision=text("decision"),
                evidence_hash=evidence, approver_upn=text("approver_upn"), approver_oid=_norm_oid(text("approver_oid")), role=text("role"),
                nonce=_norm_oid(text("nonce")), kid=text("kid"), iat=integer("iat"), exp=integer("exp"), auth_time=integer("auth_time"),
            )
        except KeyError:
            raise ApprovalError("MALFORMED") from None


@dataclass(frozen=True)
class Signer:
    token_id: str
    gate: str
    approver_oid: str
    role: str
    decision: str


# ------------------------------------------------------------------ public-key providers (verifiers never receive a signing capability)
class PublicKeyProvider(Protocol):
    def get_public_key(self, kid: str) -> Any:
        """Public key for ``kid``; raises :class:`UnknownKid` when the ``kid`` is not a version of the approval signing key."""


class StaticPublicKeyProvider:
    def __init__(self, keys: Mapping[str, Any]) -> None:
        self._keys = dict(keys)

    def get_public_key(self, kid: str) -> Any:
        try:
            return self._keys[kid]
        except KeyError:
            raise UnknownKid(kid) from None


class KeyVaultPublicKeyProvider:
    """Reads the public JWK of ``tf-approval-signing`` by version (``keys/read`` only) and caches it per ``kid`` for the process lifetime.

    A ``kid`` that is not ``<vault>/keys/tf-approval-signing/<32 hex>`` is refused without any Key Vault call; an unknown version triggers
    exactly one Key Vault read."""

    def __init__(self, vault_uri: str, key_name: str = SIGNING_KEY_NAME, *, credential: Any = None, client: Any = None) -> None:
        self._vault = vault_uri.rstrip("/")
        self._key_name = key_name
        self._credential = credential
        self._client = client
        self._cache: dict[str, Any] = {}

    def _version(self, kid: str) -> str:
        prefix = f"{self._vault}/keys/{self._key_name}/"
        if not kid.lower().startswith(prefix.lower()):
            raise UnknownKid("kid is not under the approval signing key")
        version = kid[len(prefix):]
        if not _VERSION.match(version):
            raise UnknownKid("kid has no valid key version")
        return version

    def _kv(self) -> Any:
        if self._client is None:
            from azure.keyvault.keys import KeyClient

            from .sql import build_credential

            self._client = KeyClient(vault_url=self._vault, credential=self._credential or build_credential())
        return self._client

    def get_public_key(self, kid: str) -> Any:
        if kid in self._cache:
            return self._cache[kid]
        version = self._version(kid)
        jwk = self._kv().get_key(self._key_name, version).key
        key = ec_public_key_from_jwk(jwk)
        self._cache[kid] = key
        return key


def ec_public_key_from_jwk(jwk: Any) -> Any:
    """P-256 public key from a Key Vault ``JsonWebKey`` (attributes ``kty``, ``crv``, ``x``, ``y``) or a plain dict."""
    from cryptography.hazmat.primitives.asymmetric import ec

    def attr(name: str) -> Any:
        value = jwk.get(name) if isinstance(jwk, Mapping) else getattr(jwk, name, None)
        # azure-keyvault-keys returns ``kty`` / ``crv`` as ``str``-mixin enums (``KeyType`` / ``KeyCurveName``) whose ``str()`` is ``'KeyType.ec'``:
        # compare the wire value (``.value``), never ``str(enum)``. Plain strings (dicts, test doubles) have no ``.value`` and pass through.
        return getattr(value, "value", value)

    kty = str(attr("kty") or "")
    crv = str(attr("crv") or "")
    x, y = attr("x"), attr("y")
    if not kty.upper().startswith("EC") or crv != "P-256" or not x or not y:
        raise UnknownKid("the key is not an EC P-256 public key")
    return ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()


# ------------------------------------------------------------------ nonce stores
class NonceStore(Protocol):
    def record(self, *, nonce: str, token_id: str, presentation_ref: str, gate: str) -> None:
        """Record a nonce; raise ``ApprovalError('NONCE_USED')`` when it was recorded before."""


class InMemoryNonceStore:
    def __init__(self) -> None:
        self._seen: set[str] = set()

    def record(self, *, nonce: str, token_id: str, presentation_ref: str, gate: str) -> None:
        if nonce in self._seen:
            raise ApprovalError("NONCE_USED")
        self._seen.add(nonce)


class SqlNonceStore:
    """Inserts into the acting system's own ``<schema>.used_nonce`` table (primary key on ``nonce``) on the caller's cursor, so the insert is
    in the same transaction as the action it authorises. Columns: ``nonce, token_id, presentation_ref, gate`` (``used_at`` defaults)."""

    def __init__(self, cursor: Any, table: str) -> None:
        if table not in NONCE_TABLES:
            raise ValueError(f"unexpected nonce table {table!r}")
        self._cursor = cursor
        self._table = table

    def record(self, *, nonce: str, token_id: str, presentation_ref: str, gate: str) -> None:
        try:
            self._cursor.execute(
                f"INSERT INTO {self._table} (nonce, token_id, presentation_ref, gate) VALUES (?, ?, ?, ?)",
                (nonce, token_id, presentation_ref, gate),
            )
        except Exception as exc:
            if is_integrity_error(exc):
                raise ApprovalError("NONCE_USED") from None
            raise


# ------------------------------------------------------------------ segregation of duties
def check_sod(
    *,
    gate: str,
    approver_oid: str,
    signers: Iterable[Signer],
    finding_editor_oids: Iterable[str] = (),
    exclude_token_id: str | None = None,
) -> None:
    """Raise ``ApprovalError`` when the approver breaks a segregation-of-duties rule. All comparisons are by ``oid``, never by UPN.

    * G1: the editor of a finding is not its approver (``SELF_APPROVAL``);
    * G2 and G3: the same person cannot sign both (``SAME_PERSON_G2_G3``);
    * G4: the approver is none of the earlier signers of the presentation (``PRIOR_SIGNER``).

    ``exclude_token_id`` removes the token being authorised from the signer set (it is in the ledger already)."""
    oid = _norm_oid(approver_oid)
    others = [s for s in signers if s.token_id != exclude_token_id]
    if gate == "G1" and oid in {_norm_oid(e) for e in finding_editor_oids}:
        raise ApprovalError("SELF_APPROVAL")
    if gate in ("G2", "G3"):
        other_gate = "G3" if gate == "G2" else "G2"
        if any(s.gate == other_gate and s.approver_oid == oid for s in others):
            raise ApprovalError("SAME_PERSON_G2_G3")
    if gate == "G4" and any(s.approver_oid == oid for s in others):
        raise ApprovalError("PRIOR_SIGNER")


# ------------------------------------------------------------------ verifier
class ApprovalTokenVerifier:
    def __init__(self, key_provider: PublicKeyProvider, *, audience: str, clock: Callable[[], float] = time.time, skew_seconds: int = 0) -> None:
        if audience not in AUDIENCES:
            raise ValueError(f"audience must be one of {AUDIENCES}")
        if not 0 <= skew_seconds <= 60:
            raise ValueError("skew_seconds must be between 0 and 60")
        self._keys = key_provider
        self._audience = audience
        self._clock = clock
        self._skew = skew_seconds

    # -- signature and structure
    def _signed_claims(self, compact: str) -> ApprovalClaims:
        try:
            header = jwt.get_unverified_header(compact)
        except jwt.PyJWTError:
            raise ApprovalError("MALFORMED") from None
        if header.get("alg") != "ES256":
            raise ApprovalError("BAD_ALGORITHM")
        kid = header.get("kid")
        if header.get("typ") != "JWT" or not isinstance(kid, str) or not kid:
            raise ApprovalError("MALFORMED")
        try:
            key = self._keys.get_public_key(kid)
        except (UnknownKid, KeyError):
            raise ApprovalError("UNKNOWN_KID") from None
        try:
            raw = jwt.decode(
                compact, key, algorithms=["ES256"],
                options={"verify_exp": False, "verify_nbf": False, "verify_iat": False, "verify_aud": False, "verify_iss": False, "verify_sub": False, "verify_jti": False},
            )
        except jwt.InvalidSignatureError:
            raise ApprovalError("BAD_SIGNATURE") from None
        except jwt.PyJWTError:
            raise ApprovalError("MALFORMED") from None
        claims = ApprovalClaims.from_dict(raw)
        if claims.kid != kid:
            raise ApprovalError("MALFORMED")
        return claims

    def verify_evidence_token(self, compact: str, *, presentation_ref: str) -> ApprovalClaims:
        """Signature, gate, role and presentation only (a token of another gate of the same presentation)."""
        claims = self._signed_claims(compact)
        if claims.presentation_ref != presentation_ref:
            raise ApprovalError("PRESENTATION_MISMATCH")
        if claims.role != GATE_ROLE[claims.gate]:
            raise ApprovalError("ROLE_MISMATCH")
        return claims

    def verify(self, compact: str, *, presentation_ref: str, expected_evidence_hash: str, gate: str | None = None) -> ApprovalClaims:
        """Checks 1 to 6 of the acting system's chain. ``expected_evidence_hash`` is the system's own recomputation."""
        claims = self._signed_claims(compact)
        if claims.aud != self._audience:
            raise ApprovalError("AUDIENCE_MISMATCH")
        if self._clock() >= claims.exp + self._skew:
            raise ApprovalError("EXPIRED")
        if claims.presentation_ref != presentation_ref:
            raise ApprovalError("PRESENTATION_MISMATCH")
        if gate is not None and claims.gate != gate:
            raise ApprovalError("GATE_MISMATCH")
        if claims.role != GATE_ROLE[claims.gate]:
            raise ApprovalError("ROLE_MISMATCH")
        if not hmac.compare_digest(claims.evidence_hash, str(expected_evidence_hash).lower()):
            raise ApprovalError("EVIDENCE_MISMATCH")
        return claims

    def rebuild_signer_set(self, stored_tokens: Iterable[str], *, presentation_ref: str) -> list[Signer]:
        """Signers of the presentation from every stored token, each verified for signature, gate, role and presentation. A stored token that
        fails verification fails the whole check (fail closed): silently skipping it could weaken a segregation-of-duties rule."""
        signers: list[Signer] = []
        for compact in stored_tokens:
            try:
                c = self.verify_evidence_token(compact, presentation_ref=presentation_ref)
            except ApprovalError:
                raise ApprovalError("LEDGER_TOKEN_INVALID") from None
            signers.append(Signer(c.jti, c.gate, c.approver_oid, c.role, c.decision))
        return signers

    def authorise(
        self,
        compact: str,
        *,
        presentation_ref: str,
        gate: str,
        expected_evidence_hash: str,
        stored_tokens: Iterable[str],
        nonce_store: NonceStore,
        finding_editor_oids: Iterable[str] = (),
        quote_expires_at: int | None = None,
        require_in_ledger: bool = True,
    ) -> ApprovalClaims:
        """The full chain of section 7.4. Call it inside the transaction of the action: the nonce insert commits or rolls back with it.

        ``quote_expires_at`` (epoch seconds) enforces ``exp`` <= fee-quote expiry for G4."""
        claims = self.verify(compact, presentation_ref=presentation_ref, expected_evidence_hash=expected_evidence_hash, gate=gate)
        if quote_expires_at is not None and claims.exp > quote_expires_at:
            raise ApprovalError("EXP_EXCEEDS_QUOTE")
        signers = self.rebuild_signer_set(stored_tokens, presentation_ref=presentation_ref)
        if require_in_ledger and not any(s.token_id == claims.jti for s in signers):
            raise ApprovalError("TOKEN_NOT_IN_LEDGER")
        check_sod(gate=claims.gate, approver_oid=claims.approver_oid, signers=signers, finding_editor_oids=finding_editor_oids, exclude_token_id=claims.jti)
        nonce_store.record(nonce=claims.nonce, token_id=claims.jti, presentation_ref=claims.presentation_ref, gate=claims.gate)
        return claims


def signer_oids(signers: Sequence[Signer]) -> frozenset[str]:
    return frozenset(s.approver_oid for s in signers)
