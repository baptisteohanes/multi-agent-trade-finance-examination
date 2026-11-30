"""Test support: Entra-shaped tokens signed with a key generated at test time, an in-memory SQLite database that mirrors the tables the workbench reads (columns taken from
``repository.READS``, schemas attached under their SQL Server names), and a recording fake of the downstream calls. No real tenant, client or user identifier appears here."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.journal import JournalWriter

from workbench_api import roles as R
from workbench_api.backends import Binary, UpstreamError
from workbench_api.repository import READS

TENANT = "11111111-2222-4333-8444-555555555555"
CLIENT_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
APP_URI = "api://tf-workbench-demo"
PLATFORM_CLIENT_ID = "99999999-8888-4777-8666-555555555555"
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
NOW_TS = 1_800_000_000
NOW = datetime.fromtimestamp(NOW_TS, tz=timezone.utc)
KID = "test-kid"

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def oid_for(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"cs22-test-{name}"))


class Tokens:
    def user(self, *roles: str, who: str | None = None, upn: str | None = None, auth_time_ago: float | None = 10, aud: str | None = None, exp_in: float = 3600, tid: str = TENANT,
             iss: str = ISSUER, key: Any = KEY, extra: Mapping[str, Any] | None = None, drop: tuple[str, ...] = ()) -> str:
        name = who or (roles[0] if roles else "norole")
        claims: dict[str, Any] = {"iss": iss, "tid": tid, "aud": aud or CLIENT_ID, "ver": "2.0", "exp": int(NOW_TS + exp_in), "nbf": NOW_TS - 10, "iat": NOW_TS - 10, "oid": oid_for(name),
                                  "preferred_username": upn or f"{name.lower().replace('.', '')}@example.test", "scp": "access_as_user", "roles": list(roles)}
        if auth_time_ago is not None:
            claims["auth_time"] = int(NOW_TS - auth_time_ago)
        claims.update(extra or {})
        for k in drop:
            claims.pop(k, None)
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KID})

    def app(self, *roles: str) -> str:
        claims = {"iss": ISSUER, "tid": TENANT, "aud": CLIENT_ID, "ver": "2.0", "exp": NOW_TS + 3600, "nbf": NOW_TS - 10, "idtyp": "app", "oid": oid_for("app"), "roles": list(roles)}
        return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": KID})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def make_authenticator(registry: Any) -> Authenticator:
    return Authenticator(AuthConfig(tenant_id=TENANT, audiences=frozenset({CLIENT_ID, APP_URI})), registry, StaticSigningKeyProvider({KID: KEY.public_key()}), clock=lambda: float(NOW_TS))


# ---------------------------------------------------------------------- database
class _Keep:
    """A connection whose close() does nothing, so the one in-memory database survives the per-request sessions."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    def cursor(self) -> Any:
        return self._c.cursor()

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


class Db:
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        schemas = sorted({t.split(".")[0] for t in READS})
        for s in schemas:
            self.conn.execute(f"ATTACH DATABASE ':memory:' AS {s}")
        for table, cols in READS.items():
            self.conn.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
        # doc.* also holds columns the workbench never selects; apr.v_token_public is the public view of the ledger (no token_jws, nonce or kid); the real DDL has both, the tests do not need them
        self.put("dir.calendar_place", place="Dubai", time_zone="Asia/Dubai", weekend_days="SAT,SUN", coverage_from="2026-01-01", coverage_to="2027-12-31")
        for ccy, rate in (("USD", "1"), ("AED", "3.6725"), ("EUR", "0.92")):
            self.put("dir.fx_rate", currency=ccy, units_per_usd=rate)
        self.put("dir.app_setting", setting_key="G4_LIMIT_USD", setting_value="100000")
        self.put("dir.app_setting", setting_key="LOW_CONFIDENCE_THRESHOLD", setting_value="0.8")

    def connect(self) -> _Keep:
        return _Keep(self.conn)

    def put(self, table: str, **row: Any) -> None:
        cols = READS[table]
        unknown = set(row) - set(cols)
        assert not unknown, f"{table}: unknown columns {unknown}"
        self.conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))

    # -- case fixtures
    def case(self, ref: str, state: str = "UNDER_EXAMINATION", *, amount: str = "250000.00", currency: str = "AED", received: str = "2026-11-18 08:00:00.000", presentation_date: str = "2026-11-18",
             hold: int = 0, stopped: int = 0, manual: int = 0, issue_by: str = "2026-11-25 13:00:00.000", risk: str = "normal", place: str = "Dubai") -> None:
        self.put("wf.presentation", presentation_ref=ref, credit_ref="LC-" + ref[-3:], presentation_date=presentation_date, place=place, amount=amount, currency=currency, scenario_id=None,
                 received_at=received, issue_by=issue_by, handoff_target_by="2026-11-25 09:00:00.000")
        self.put("wf.workflow_state", presentation_ref=ref, state=state, hold_overlay=hold, stopped_overlay=stopped, manual_queue_overlay=manual, supervisor_risk=risk, state_since=received)

    def gate(self, ref: str, gate: str, *, gate_id: str | None = None, status: str = "open") -> str:
        gid = gate_id or str(uuid.uuid4())
        self.put("apr.approval_gate", gate_id=gid, presentation_ref=ref, gate=gate, opened_at="2026-11-19 09:00:00.000", evidence_hash="a" * 64, required_role=R.GATE_ROLE[gate],
                 deadline="2026-11-24 09:00:00.000", status=status, closed_at=None)
        return gid

    def token(self, ref: str, gate: str, approver: str, *, decision: str = "approve", gate_id: str | None = None) -> str:
        tid = str(uuid.uuid4())
        self.put("apr.v_token_public", token_id=tid, gate_id=gate_id or str(uuid.uuid4()), presentation_ref=ref, gate=gate, aud="workflow", decision=decision, approver_oid=oid_for(approver),
                 approver_upn=f"{approver}@example.test", role=R.GATE_ROLE[gate], signed_at="2026-11-19 10:00:00.000")
        return tid

    def finding_decision(self, ref: str, finding: str, action: str, editor: str, *, at: str = "2026-11-19 10:30:00.000") -> None:
        self.put("wf.finding_decision", decision_id=str(uuid.uuid4()), presentation_ref=ref, finding_id=finding, action=action, editor_oid=oid_for(editor), editor_upn=f"{editor}@example.test",
                 reason_code="DISC_AMOUNT" if action != "accept" else None, edited_text="edited" if action == "edit" else None, decided_at=at)

    def proposal(self, ref: str, agent: str, output: Mapping[str, Any]) -> None:
        self.put("tf.agent_proposal", presentation_ref=ref, step_id=agent[:4], agent_name=agent, agent_version="1.0", output_json=json.dumps(output), post_checks_json="{}", created_at="2026-11-19 09:30:00.000")

    def clock(self, ref: str, kind: str, due: str, fired: str | None = None) -> None:
        self.put("wf.clock", presentation_ref=ref, clock_type=kind, due_at=due, fired_at=fired, caught_up=None)

    def notice(self, oid: str, ref: str, role: str, **kw: Any) -> None:
        self.put("wf.notice", notice_id=str(uuid.uuid4()), presentation_ref=ref, kind=kw.get("kind", "gate_opened"), gate=kw.get("gate", "G1"), recipient_role=role, subject=kw.get("subject", f"Action needed: case {ref}"),
                 body=kw.get("body", f"Case {ref}: decision G1 is due by 2026-11-24."), deadline_at="2026-11-24 09:00:00.000", deep_link=kw.get("deep_link", f"/#/cases/{ref}"), created_at="2026-11-19 09:05:00.000",
                 read_at=None, recipient_oid=oid)

    def document(self, ref: str, doc_id: str, *, dtype: str = "invoice", malware: str = "clean") -> None:
        self.put("doc.document", document_id=doc_id, presentation_ref=ref, sha256="b" * 64, declared_type=dtype, language_hint="en", content_type="application/pdf", size_bytes=1000, page_count=2,
                 malware_status=malware, prompt_shield_status="clean", layout_status="ready", intake_source="upload", created_at="2026-11-18 09:00:00.000", malware_signature="Test.Sig" if malware == "infected" else None,
                 shield_detail=None, layout_error=None)

    def field(self, ref: str, doc_id: str, field_id: str, *, value: str = "USD 1,000.00", confidence: float | None = 0.95, status: str = "pending", present: int = 1, row_id: str | None = None) -> str:
        rid = row_id or str(uuid.uuid4())
        self.put("doc.extracted_field", extracted_field_id=rid, presentation_ref=ref, document_id=doc_id, field_id=field_id, page_number=1, value_text=value, original_text=value, translation_text=None,
                 bbox_json=json.dumps([1.0, 2.0, 5.5, 2.4]), confidence=confidence, reason_codes="LOW_OCR" if (confidence or 1) < 0.8 else "", review_status=status, reviewed_at=None, present=present,
                 value_type="text", currency=None, unit=None, calendar=None, transliteration=None)
        self.put("doc.field_catalogue", catalogue_version="fields-v1", field_id=field_id, document_type=None or "invoice", label=f"Label {field_id}")
        return rid

    def page(self, doc_id: str, page: int = 1, *, width: float = 8.5, height: float = 11.0, unit: str = "inch") -> None:
        self.put("doc.layout_page", document_id=doc_id, page_number=page, width=width, height=height, unit=unit)

    def journal(self, ref: str, events: list[tuple[str, str]]) -> None:
        writer = JournalWriter(table="wf.journal", clock=iter_clock())
        cur = self.conn.cursor()
        for event_type, actor in events:
            writer.append(cur, ref, event_type, actor, {"n": 1})
        self.conn.commit()


def iter_clock():
    state = {"t": NOW - timedelta(hours=5)}

    def tick() -> datetime:
        state["t"] += timedelta(seconds=7)
        return state["t"]

    return tick


# ---------------------------------------------------------------------- fake downstream
class FakeBackends:
    """Records every call. ``responses`` maps a method name to a result (or a callable); ``fail`` maps a method name to the UpstreamError to raise."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.responses: dict[str, Any] = {}
        self.fail: dict[str, UpstreamError] = {}

    def _do(self, name: str, *args: Any, **kw: Any) -> Any:
        self.calls.append((name, args, kw))
        if name in self.fail:
            raise self.fail[name]
        value = self.responses.get(name, {})
        return value(*args, **kw) if callable(value) else value

    def named(self, name: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(a, k) for n, a, k in self.calls if n == name]

    def docs_upload(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("docs_upload", *a, **k) or {"created": True, "document_id": str(uuid.uuid4())}
    def docs_register_pack(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("docs_register_pack", *a, **k) or {"created": True}
    def docs_review(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("docs_review", *a, **k) or {"review_status": "confirmed"}
    def docs_review_fields(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("docs_review_fields", *a, **k)
    def docs_review_status(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("docs_review_status", *a, **k)
    def docs_page_boxes(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("docs_page_boxes", *a, **k)
    def docs_scan_status(self) -> dict[str, Any]: return self._do("docs_scan_status") or {"signature_date": "2026-11-20", "engine": "ClamAV test"}
    def docs_page_image(self, *a: Any, **k: Any) -> Binary:
        self.calls.append(("docs_page_image", a, k))
        if "docs_page_image" in self.fail:
            raise self.fail["docs_page_image"]
        return self.responses.get("docs_page_image") or Binary(b"\x89PNG\r\n\x1a\n" + b"0" * 16, "image/png")
    def workflow_start(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("workflow_start", *a, **k) or {"created": True, "state": "RECEIVED", "presentation_ref": a[0]["presentation_ref"]}
    def workflow_event(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("workflow_event", *a, **k) or {"accepted": True}
    def workflow_finding_decision(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("workflow_finding_decision", *a, **k) or {"recorded": True}
    def workflow_agents(self) -> dict[str, Any]: return self._do("workflow_agents") or {"agents": [{"agent": n, "state": "running"} for n in R.AGENTS]}
    def workflow_control(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("workflow_control", *a, **k) or {"agent": a[0], "state": "stopped" if a[1] == "stop" else "running", "confirmed": True}
    def workflow_manual_resume(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("workflow_manual_resume", *a, **k) or {"status": "accepted", "event": "manual_resume", "resume_no": 1, "remaining": 2}
    def approval_sign(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("approval_sign", *a, **k) or {"token_id": str(uuid.uuid4())}
    def sim_console(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("sim_console", *a, **k) or {"items": []}
    def sim_get(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("sim_get", *a, **k) or {"items": []}
    def pay_manual_release(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("pay_manual_release", *a, **k) or {"status": "released"}
    def screening_add_entry(self, *a: Any, **k: Any) -> dict[str, Any]: return self._do("screening_add_entry", *a, **k) or {"entry_ref": "ADM-1"}
