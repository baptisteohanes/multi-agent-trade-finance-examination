from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from mcp_adapters.backends import BackendRefused, BackendUnavailable, DocsClient, ServiceClient
from mcp_adapters.lease import SqlLeaseStore


class Resp:
    def __init__(self, status: int, body=None) -> None:
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class Session:
    def __init__(self, *responses) -> None:
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def client(*responses):
    s = Session(*responses)
    return DocsClient(ServiceClient("https://docs.invalid/", lambda: "app-token", session=s, sleep=lambda _s: None)), s


def test_the_adapter_calls_docs_service_with_its_own_token_and_the_documented_routes():
    c, s = client(Resp(200, {"ok": 1}), Resp(200, {"ok": 2}), Resp(200, {"ok": 3}))
    c.documents("PRS-1")
    c.layout("PRS-1", "d1", 1, 5)
    c.save_extraction("PRS-1", {"x": 1})
    assert [(m, u) for m, u, _ in s.calls] == [("GET", "https://docs.invalid/docs/presentations/PRS-1/documents"), ("GET", "https://docs.invalid/docs/documents/d1/layout"),
                                               ("PUT", "https://docs.invalid/docs/presentations/PRS-1/extraction")]
    assert all(kw["headers"] == {"Authorization": "Bearer app-token"} for _, _, kw in s.calls)
    assert s.calls[1][2]["params"] == {"presentation_ref": "PRS-1", "page_from": 1, "page_to": 5}


def test_error_mapping():
    c, _ = client(Resp(409, {"error": "DOCUMENT_QUARANTINED"}))
    with pytest.raises(BackendRefused) as e:
        c.documents("PRS-1")
    assert (e.value.status, e.value.code) == (409, "DOCUMENT_QUARANTINED")
    c, _ = client(Resp(401, {"error": "INVALID_TOKEN"}))
    with pytest.raises(BackendRefused) as e:
        c.documents("PRS-1")
    assert e.value.status == 403                                  # a backend auth failure is never relayed as the caller's 401
    for bad in ((Resp(503), Resp(503)), (ConnectionError("down"), ConnectionError("down")), (Resp(200),)):      # a read is retried once (twice for the first two); a 200 that is not JSON is not
        c, _ = client(*bad)
        with pytest.raises(BackendUnavailable):
            c.documents("PRS-1")


DDL = "CREATE TABLE step_lease (presentation_ref TEXT, step_id TEXT, agent_name TEXT, agent_version TEXT, mode TEXT, corpus_snapshot TEXT, opened_at TEXT, expires_at TEXT, closed_at TEXT)"


class Cur:
    def __init__(self, c): self.c = c
    def execute(self, sql, p=()): self.c.execute(sql.replace("tf.", ""), p); return self
    def fetchone(self): return self.c.fetchone()
    def close(self): self.c.close()


class Conn:
    def __init__(self, raw): self.raw = raw
    def cursor(self): return Cur(self.raw.cursor())
    def close(self): pass


def test_sql_lease_store_reads_only_an_open_unexpired_lease_of_that_agent():
    raw = sqlite3.connect(":memory:")
    raw.execute(DDL)
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    f = lambda d: (now + d).strftime("%Y-%m-%d %H:%M:%S.%f")
    rows = [("P1", "S1", "tf-extraction", "2", "live", "rb-demo-2026-11", f(timedelta(minutes=-5)), f(timedelta(minutes=40)), None),
            ("P2", "S1", "tf-extraction", "2", "live", None, f(timedelta(minutes=-90)), f(timedelta(minutes=-45)), None),      # expired
            ("P3", "S1", "tf-extraction", "2", "live", None, f(timedelta(minutes=-5)), f(timedelta(minutes=40)), f(timedelta(minutes=-1))),   # closed
            ("P4", "S1", "tf-examination", "2", "live", "rb-demo-2026-11", f(timedelta(minutes=-5)), f(timedelta(minutes=40)), None)]     # another agent
    raw.executemany("INSERT INTO step_lease VALUES (?,?,?,?,?,?,?,?,?)", rows)
    store = SqlLeaseStore(lambda **kw: Conn(raw), clock=lambda: now)
    lease = store.active("P1", "tf-extraction")
    assert lease and (lease.step_id, lease.agent_version, lease.mode, lease.corpus_snapshot) == ("S1", "2", "live", "rb-demo-2026-11")
    assert store.active("P4", "tf-examination").corpus_snapshot == "rb-demo-2026-11"
    assert store.active("P2", "tf-extraction") is None and store.active("P3", "tf-extraction") is None and store.active("P4", "tf-extraction") is None
    assert store.active("P1", "tf-examination") is None


# ---------------------------------------------------------------------------------------------- the clients of the other backends (wave 2)
from mcp_adapters.backends import CoreBankingClient, PaymentClient, ScreeningClient, TradeFinanceClient
from mcp_adapters.data import SqlReader


def test_every_client_uses_the_documented_route_method_and_body_with_the_adapters_own_token():
    s = Session(*[Resp(200, {"ok": i}) for i in range(14)])
    base = ServiceClient("https://x.invalid", lambda: "app-token", session=s, sleep=lambda _s: None)
    tf, scr, cbs, pay, docs = TradeFinanceClient(base), ScreeningClient(base), CoreBankingClient(base), PaymentClient(base), DocsClient(base)
    tf.credit("DLC-26-0001"); tf.contracts("DLC-26-0001"); tf.events("MUR-26-0001"); tf.approved_case("PRS-1"); tf.fee_quote("PRS-1", "STL-PRS-1")
    scr.submit({"a": 1}); scr.reference("country_risk", "XQ"); scr.classify({"b": 2}); scr.goods("PRS-1")
    cbs.place_hold({"c": 3}); cbs.raise_alert({"d": 4}); pay.submit({"e": 5}); docs.fields("PRS-1", ""); docs.review_status("PRS-1")
    seen = [(m, u.removeprefix("https://x.invalid"), kw.get("json"), kw.get("params")) for m, u, kw in s.calls]
    assert seen == [
        ("GET", "/tf/credits/DLC-26-0001", None, None), ("GET", "/tf/credits/DLC-26-0001/contracts", None, None), ("GET", "/tf/contracts/MUR-26-0001/events", None, None),
        ("GET", "/tf/approved-cases/PRS-1", None, None), ("POST", "/tf/fee-quotes", {"presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1"}, None),
        ("POST", "/scr/runs", {"a": 1}, None), ("GET", "/scr/reference/country_risk", None, {"key": "XQ"}), ("POST", "/scr/goods/classify", {"b": 2}, None), ("GET", "/scr/goods/PRS-1", None, None),
        ("POST", "/cbs/holds", {"c": 3}, None), ("POST", "/aml/alerts", {"d": 4}, None), ("POST", "/pay/instructions", {"e": 5}, None),
        ("GET", "/docs/presentations/PRS-1/fields", None, {"document_id": ""}), ("GET", "/docs/presentations/PRS-1/review-status", None, None)]
    assert all(kw["headers"] == {"Authorization": "Bearer app-token"} for _, _, kw in s.calls)


def test_a_path_segment_from_a_table_or_the_model_cannot_add_segments_or_a_query():
    s = Session(Resp(200, {}), Resp(200, {}))
    base = ServiceClient("https://x.invalid", lambda: "t", session=s)
    TradeFinanceClient(base).credit("A/../B?x=1")
    ScreeningClient(base).goods("PRS-1/../../admin")
    assert [u for _, u, _ in s.calls] == ["https://x.invalid/tf/credits/A%2F..%2FB%3Fx%3D1", "https://x.invalid/scr/goods/PRS-1%2F..%2F..%2Fadmin"]


def test_a_failing_sql_read_is_a_backend_error_that_does_not_carry_sql_text():
    class Boom:
        def __call__(self, **kw):
            raise RuntimeError("Login failed for user 'x' with password 'secret-value'")

    with pytest.raises(BackendUnavailable) as e:
        SqlReader(Boom()).query("SELECT 1")
    assert "secret-value" not in str(e.value) and str(e.value) == "RuntimeError"


# ---------------------------------------------------------------------------------------------------------------- one transport retry (CS22 rerun SH-6: keep-alive reset)
import requests

from mcp_adapters.backends import RETRY_DELAY_SECONDS, RETRY_WINDOW_SECONDS


def retrying(*responses, jitter=None):
    s = Session(*responses)
    pauses: list[float] = []
    base = ServiceClient("https://x.invalid", lambda: "t", session=s, sleep=pauses.append, jitter=jitter or (lambda lo, hi: (lo + hi) / 2))
    return base, s, pauses


SAVE_BODY = {"document_id": "d1"}


def test_a_connection_reset_then_success_is_retried_once_and_the_answer_is_returned():
    base, s, pauses = retrying(requests.ConnectionError("Connection reset by peer"), Resp(200, {"saved": True}))
    assert DocsClient(base).save_extraction("PRS-1", SAVE_BODY) == {"saved": True}
    assert len(s.calls) == 2 and s.calls[0][:2] == s.calls[1][:2] and s.calls[0][2]["json"] == s.calls[1][2]["json"]            # the same request twice
    assert pauses == [pytest.approx(0.65)] and RETRY_DELAY_SECONDS == (0.3, 1.0)                                          # a short pause between the two


def test_the_pause_is_drawn_from_the_jitter_range():
    seen = []
    base, _, pauses = retrying(ConnectionResetError(), Resp(200, {"ok": 1}), jitter=lambda lo, hi: seen.append((lo, hi)) or 0.5)
    DocsClient(base).documents("PRS-1")
    assert seen == [(0.3, 1.0)] and pauses == [0.5]


def test_a_reset_twice_is_backend_unavailable_after_exactly_one_retry():
    base, s, pauses = retrying(requests.ConnectionError("reset"), requests.ConnectionError("reset"), Resp(200, {"never": 1}))
    with pytest.raises(BackendUnavailable) as e:
        DocsClient(base).save_extraction("PRS-1", SAVE_BODY)
    assert str(e.value) == "ConnectionError" and len(s.calls) == 2 and len(pauses) == 1


@pytest.mark.parametrize("status", [502, 503, 504])
def test_a_gateway_error_then_success_is_retried_once(status):
    base, s, _ = retrying(Resp(status), Resp(200, {"ok": 1}))
    assert DocsClient(base).documents("PRS-1") == {"ok": 1} and len(s.calls) == 2


def test_503_twice_is_backend_unavailable_with_the_same_message_as_before():
    base, s, _ = retrying(Resp(503), Resp(503))
    with pytest.raises(BackendUnavailable) as e:
        DocsClient(base).documents("PRS-1")
    assert str(e.value) == "HTTP 503" and len(s.calls) == 2


@pytest.mark.parametrize("status", [500, 501])
def test_other_server_errors_are_not_retried(status):
    base, s, _ = retrying(Resp(status), Resp(200, {"ok": 1}))
    with pytest.raises(BackendUnavailable):
        DocsClient(base).documents("PRS-1")
    assert len(s.calls) == 1


def test_a_refusal_or_a_malformed_answer_is_not_retried_and_keeps_its_mapping():
    base, s, _ = retrying(Resp(409, {"error": "DOCUMENT_QUARANTINED"}), Resp(200, {"ok": 1}))
    with pytest.raises(BackendRefused) as e:
        DocsClient(base).documents("PRS-1")
    assert (e.value.status, e.value.code) == (409, "DOCUMENT_QUARANTINED") and len(s.calls) == 1
    base, s, _ = retrying(Resp(200), Resp(200, {"ok": 1}))
    with pytest.raises(BackendUnavailable):
        DocsClient(base).documents("PRS-1")
    assert len(s.calls) == 1


@pytest.mark.parametrize("exc", [requests.ReadTimeout("slow"), TimeoutError("slow"), ValueError("bug")])
def test_a_timeout_or_an_unknown_error_is_not_retried(exc):
    base, s, _ = retrying(exc, Resp(200, {"ok": 1}))
    with pytest.raises(BackendUnavailable):
        DocsClient(base).documents("PRS-1")
    assert len(s.calls) == 1


def test_a_failure_that_took_long_is_not_retried(monkeypatch):
    ticks = iter([0.0, RETRY_WINDOW_SECONDS + 1.0, RETRY_WINDOW_SECONDS + 2.0])
    monkeypatch.setattr("mcp_adapters.backends.time.monotonic", lambda: next(ticks))
    base, s, _ = retrying(Resp(504), Resp(200, {"ok": 1}))
    with pytest.raises(BackendUnavailable):
        DocsClient(base).documents("PRS-1")
    assert len(s.calls) == 1


BAD = requests.ConnectionError("reset")


def post_clients(*responses):
    base, s, pauses = retrying(*responses)
    return TradeFinanceClient(base), ScreeningClient(base), CoreBankingClient(base), PaymentClient(base), s, pauses


def test_the_payment_instruction_is_never_retried():
    *_, pay, s, pauses = post_clients(BAD, Resp(200, {"status": "accepted"}))
    with pytest.raises(BackendUnavailable):
        pay.submit({"presentation_ref": "PRS-1"})
    assert len(s.calls) == 1 and pauses == []
    *_, pay, s, _ = post_clients(Resp(503), Resp(200, {"status": "accepted"}))
    with pytest.raises(BackendUnavailable):
        pay.submit({"presentation_ref": "PRS-1"})
    assert len(s.calls) == 1


def test_a_screening_run_without_a_run_id_starts_a_new_run_and_is_not_retried_but_one_with_a_run_id_is():
    _, scr, _, _, s, _ = post_clients(BAD, Resp(200, {"run_id": "SR-1"}))
    with pytest.raises(BackendUnavailable):
        scr.submit({"presentation_ref": "PRS-1", "run_id": "", "screening_moment": "presentation"})
    assert len(s.calls) == 1
    _, scr, _, _, s, _ = post_clients(BAD, Resp(200, {"run_id": "SR-1"}))
    assert scr.submit({"presentation_ref": "PRS-1", "run_id": "SR-1", "screening_moment": "presentation"}) == {"run_id": "SR-1"} and len(s.calls) == 2


def test_the_holds_and_alerts_keyed_by_run_are_retried_and_one_without_a_key_is_not():
    for call in ("place_hold", "raise_alert"):
        _, _, cbs, _, s, _ = post_clients(Resp(502), Resp(200, {"hold_ref": "H1"}))
        assert getattr(cbs, call)({"presentation_ref": "PRS-1", "run_id": "SR-1"}) == {"hold_ref": "H1"} and len(s.calls) == 2
        _, _, cbs, _, s, _ = post_clients(Resp(502), Resp(200, {"hold_ref": "H1"}))
        with pytest.raises(BackendUnavailable):
            getattr(cbs, call)({"presentation_ref": "PRS-1"})
        assert len(s.calls) == 1


def test_the_fee_quote_and_the_goods_classification_are_retried_and_a_get_is_retried_by_default():
    tf, scr, _, _, s, _ = post_clients(BAD, Resp(200, {"fee_quote_id": "FQ-1"}))
    assert tf.fee_quote("PRS-1", "STL-PRS-1") == {"fee_quote_id": "FQ-1"} and len(s.calls) == 2
    tf, scr, _, _, s, _ = post_clients(BAD, Resp(200, {"classification_version": "v"}))
    assert scr.classify({"presentation_ref": "PRS-1", "goods": []}) == {"classification_version": "v"} and len(s.calls) == 2
    tf, _, _, _, s, _ = post_clients(Resp(503), Resp(200, {"credit_ref": "C"}))
    assert tf.credit("DLC-1") == {"credit_ref": "C"} and len(s.calls) == 2


def test_a_post_without_an_explicit_decision_is_not_retried_and_a_put_is():
    base, s, _ = retrying(BAD, Resp(200, {"ok": 1}))
    with pytest.raises(BackendUnavailable):
        base.request("POST", "/x", json={})
    assert len(s.calls) == 1
    base, s, _ = retrying(BAD, Resp(200, {"ok": 1}))
    assert base.request("PUT", "/x", json={}) == {"ok": 1} and len(s.calls) == 2


def test_the_adapter_answers_502_backend_unavailable_only_after_the_retry_failed(env, contract):
    from conftest import headers
    from test_all_tools import EXAMPLES

    base, s, _ = retrying(requests.ConnectionError("reset"), requests.ConnectionError("reset"))
    env.tf.credit = TradeFinanceClient(base).credit
    tool = contract.tools["mcp-tf-examination/get_credit_terms"]
    r = env.client().post(tool.path, json=EXAMPLES["mcp-tf-examination/get_credit_terms"], headers=headers(agent=tool.agent))
    assert (r.status_code, r.json()) == (502, {"error": "BACKEND_UNAVAILABLE"}) and len(s.calls) == 2
