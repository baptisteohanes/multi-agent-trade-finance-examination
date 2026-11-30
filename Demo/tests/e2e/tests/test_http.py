from __future__ import annotations

import json
import random

from tfe2e.http import ApiClient, Response, RetryPolicy
from tfe2e.util import backoff_delays, jwt_claims, redact, redact_obj
from conftest import FakeClock


class Script:
    """A transport that answers from a list and records every request."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []

    def request(self, method, url, headers, body, timeout):
        self.requests.append((method, url, dict(headers), body))
        a = self.answers.pop(0) if self.answers else Response(200, {}, b"{}")
        return a(method) if callable(a) else a


def client(answers, **kw):
    clock = FakeClock()
    t = Script(answers)
    return ApiClient(t, clock=clock, rng=random.Random(1), retry=RetryPolicy(max_attempts=kw.pop("attempts", 4)), **kw), t, clock


def test_backoff_is_exponential_jittered_and_capped():
    d = backoff_delays(8, base=1.0, cap=30.0, rng=random.Random(3))
    assert all(x <= 30.0 for x in d)
    assert d[0] <= 1.0 and 4.0 <= d[3] <= 8.0 and d[7] >= 15.0
    assert backoff_delays(3, rng=random.Random(1)) == backoff_delays(3, rng=random.Random(1))


def test_429_is_retried_with_retry_after_and_counted():
    c, t, clock = client([Response(429, {"Retry-After": "7"}, b"{}"), Response(200, {}, b'{"ok":true}')])
    r = c.request("POST", "https://x.test/a", json_body={})
    assert r.status == 200 and len(t.requests) == 2
    assert c.stats.throttled_429 == 1 and c.stats.retries == 1
    assert clock.slept and clock.slept[0] >= 7


def test_5xx_is_retried_for_get_and_not_for_a_post():
    c, t, _ = client([Response(503), Response(503), Response(200)])
    assert c.request("GET", "https://x.test/a").status == 200 and len(t.requests) == 3
    c2, t2, _ = client([Response(503), Response(200)])
    assert c2.request("POST", "https://x.test/a", json_body={}).status == 503 and len(t2.requests) == 1       # a registration must not be sent twice
    c3, t3, _ = client([Response(503), Response(200)])
    assert c3.request("POST", "https://x.test/a", json_body={}, retry_5xx=True).status == 200


def test_retries_stop_after_max_attempts_and_return_the_last_answer():
    c, t, _ = client([Response(500)] * 10, attempts=3)
    assert c.request("GET", "https://x.test").status == 500 and len(t.requests) == 3


def test_transport_failure_before_any_answer_is_retried_for_get_but_a_post_timeout_is_not():
    c, t, _ = client([Response(0, error="TimeoutError"), Response(200)])
    assert c.request("GET", "https://x.test").status == 200
    c2, t2, _ = client([Response(0, error="TimeoutError"), Response(201)])
    assert c2.request("POST", "https://x.test", json_body={}).status == 0 and len(t2.requests) == 1
    c3, t3, _ = client([Response(0, error="ConnectionRefusedError"), Response(201)])
    assert c3.request("POST", "https://x.test", json_body={}).status == 201                              # nothing was sent: safe to retry


def test_bearer_token_is_added_only_by_the_client_and_never_stored_in_stats():
    c, t, _ = client([Response(200)])
    c.request("GET", "https://x.test", token="abc.def.ghi")
    assert t.requests[0][2]["Authorization"] == "Bearer abc.def.ghi"
    assert "abc.def.ghi" not in json.dumps(c.stats.__dict__)


def test_concurrency_is_capped():
    import threading
    import time

    class Slow:
        def __init__(self):
            self.now = 0
            self.peak = 0
            self.lock = threading.Lock()

        def request(self, *a):
            with self.lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            time.sleep(0.02)
            with self.lock:
                self.now -= 1
            return Response(200)

    s = Slow()
    c = ApiClient(s, max_concurrency=2)
    ts = [threading.Thread(target=lambda: c.request("GET", "https://x.test")) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert s.peak <= 2 and c.stats.max_in_flight <= 2


def test_response_code_reads_the_machine_code():
    assert Response(403, {}, b'{"error":"SELF_APPROVAL"}').code == "SELF_APPROVAL"
    assert Response(403, {}, b"not json").code is None


def test_redaction_removes_tokens_passwords_and_secret_parameters():
    jwt = "eyJhbGciOiJub25lIn0.eyJvaWQiOiIxIn0.sig12345"
    text = f"Authorization: Bearer {jwt} password=Hunter2!Hunter2 https://x/?code=abcdef&state=1 client_secret: s3cr3tvalue {jwt}"
    out = redact(text)
    assert "eyJ" not in out and "Hunter2" not in out and "abcdef" not in out and "s3cr3tvalue" not in out
    assert "state=1" in out
    assert redact_obj({"a": ["x" * 900]})["a"][0].endswith("[truncated]")


def test_jwt_claims_reads_the_payload_without_verifying():
    from fake_estate import make_jwt
    c = jwt_claims(make_jwt("examiner", auth_time=1000))
    assert c["auth_time"] == 1000 and "Examiner" in c["roles"]
    assert jwt_claims("garbage") == {}
