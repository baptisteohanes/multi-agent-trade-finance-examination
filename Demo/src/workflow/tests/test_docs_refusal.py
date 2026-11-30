"""DEV-079: a 422 from docs-service on the extraction post-check is a typed refusal that ends the step with a failed check, never an unhandled exception that Durable retries.

Cold run GS-COLD-261124040030: ``GET .../extraction-saved`` answered 422 with FastAPI's default body (no ``error`` key, so the client could only say "422 ERROR"), the activity raised,
Durable retried it three times and the presentation went to the manual queue as ``AGENT_STEP_FAILED``. The 422 was a missing query parameter: ``requests`` drops a ``None`` value and the
output schema allows ``extraction_result_id: null`` for a document reported ``saved``.
"""

from __future__ import annotations

import json

import pytest

from runtime.errors import StoreRefused
from runtime.envelope import extraction_envelope, step_id_for
from runtime.post_checks import run_post_checks
from support import doc, message, sdk_response
from tf_workflow.services.docs_client import DocsClient, ServiceError, ServiceRefused
from test_runtime import DOC, REF, envelope, good_output, request


class _Response:
    def __init__(self, status: int, body) -> None:
        self.status_code, self._body = status, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class _Session:
    def __init__(self, response: _Response) -> None:
        self.response, self.calls = response, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("params")))
        return self.response


def client(status: int, body) -> tuple[DocsClient, _Session]:
    session = _Session(_Response(status, body))
    return DocsClient("https://docs.example", lambda: "t", session=session), session


# ---------------------------------------------------------------------------------------------- the client
def test_a_422_is_a_typed_refusal_that_carries_the_services_code_and_detail():
    c, _ = client(422, {"error": "BAD_ID", "detail": "extraction_result_id is not a GUID"})
    with pytest.raises(ServiceRefused) as exc:
        c.extraction_saved(REF, DOC, "x")
    assert isinstance(exc.value, ServiceError) and (exc.value.status, exc.value.code, exc.value.detail) == (422, "BAD_ID", "extraction_result_id is not a GUID")


def test_a_422_without_the_services_error_shape_is_still_a_refusal_with_no_invented_detail():
    c, _ = client(422, {"detail": [{"loc": ["query", "extraction_result_id"], "msg": "Field required"}]})      # FastAPI's default body, from a service not yet fixed
    with pytest.raises(ServiceRefused) as exc:
        c.extraction_saved(REF, DOC, "x")
    assert (exc.value.code, exc.value.detail) == ("ERROR", "")


@pytest.mark.parametrize("status", [401, 403, 404, 409, 500, 503])
def test_every_other_error_status_stays_a_plain_service_error(status):
    c, _ = client(status, {"error": "X", "detail": "d"})
    with pytest.raises(ServiceError) as exc:
        c.extraction_saved(REF, DOC, "x")
    assert not isinstance(exc.value, ServiceRefused) and exc.value.status == status


def test_a_connection_fault_stays_a_plain_service_error_for_the_retry_policy():
    class Boom:
        def request(self, *a, **k):
            raise ConnectionError("down")

    with pytest.raises(ServiceError) as exc:
        DocsClient("https://docs.example", lambda: "t", session=Boom()).extraction_saved(REF, DOC, "x")
    assert exc.value.status == 0 and not isinstance(exc.value, ServiceRefused)


# ---------------------------------------------------------------------------------------------- the store
def test_the_store_turns_a_docs_422_into_store_refused_and_leaves_other_failures_alone(world):
    world.docs.saved_error = ServiceRefused(422, "BAD_ID", "document_id is not a GUID")
    with pytest.raises(StoreRefused) as exc:
        world.store.extraction_saved(REF, DOC, "x")
    assert (exc.value.code, exc.value.detail) == ("BAD_ID", "document_id is not a GUID")
    world.docs.saved_error = ServiceError(503, "SCAN_UNAVAILABLE")                   # transient: not a refusal, so Durable's retry policy still applies
    with pytest.raises(ServiceError):
        world.store.extraction_saved(REF, DOC, "x")


# ---------------------------------------------------------------------------------------------- the post-check
def test_a_document_reported_saved_without_an_id_fails_not_saved_and_docs_service_is_not_asked(world):
    out = good_output()
    out["documents"][0]["extraction_result_id"] = None
    checks = run_post_checks("tf-extraction", envelope(), out, world.store)
    assert checks.passed is False and [f["code"] for f in checks.failures] == ["NOT_SAVED"] and DOC in checks.failures[0]["detail"]
    assert world.docs.saved_calls == []                                                # the request that used to 422 is never sent


def test_a_docs_422_is_an_invalid_id_failure_with_the_services_detail(world):
    world.docs.saved_error = ServiceRefused(422, "BAD_ID", "extraction_result_id is not a GUID")
    checks = run_post_checks("tf-extraction", envelope(), good_output(), world.store)
    assert [f["code"] for f in checks.failures] == ["INVALID_ID"] and "extraction_result_id is not a GUID" in checks.failures[0]["detail"]


def test_a_transient_docs_fault_still_raises_so_the_activity_retries(world):
    world.docs.saved_error = ServiceError(503, "UNAVAILABLE")
    with pytest.raises(ServiceError):
        run_post_checks("tf-extraction", envelope(), good_output(), world.store)


def test_a_saved_document_with_a_known_id_passes_and_a_document_outside_the_envelope_is_not_asked(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    assert run_post_checks("tf-extraction", envelope(), good_output(), world.store).passed is True
    # a quarantined / withheld document is never in the envelope (``processable``): the agent records it ``not_processed`` and nothing is asked or required for it
    quarantined = "22222222-0000-4000-8000-000000000002"
    out = good_output()
    out["documents"].append({**out["documents"][0], "document_id": quarantined, "processing_status": "not_processed", "extraction_result_id": None})
    env = extraction_envelope(REF, step_id_for("EXT"), [doc(DOC), doc(quarantined, malware="infected")])
    assert [d["document_id"] for d in env["documents"]] == [DOC]
    assert run_post_checks("tf-extraction", env, out, world.store).passed is True


def test_s1_a_document_of_the_envelope_the_agent_did_not_save_fails_not_saved_whatever_it_reported(world):
    """The envelope is the set docs-service gates on: ``not_processed`` or ``needs_human`` for one of its documents is an unsaved clean document (SH-6), and so is a document left out of the output."""
    world.docs.saved.add((REF, DOC, "ext-1"))
    for status in ("not_processed", "needs_human"):
        out = good_output(status="needs_human")
        out["documents"][0].update(processing_status=status, extraction_result_id=None)
        checks = run_post_checks("tf-extraction", envelope(), out, world.store)
        assert checks.passed is False and [f["code"] for f in checks.failures] == ["NOT_SAVED"] and checks.correction_items == checks.failures
        assert DOC in checks.failures[0]["detail"] and status in checks.failures[0]["detail"]
    left_out = good_output()
    left_out["documents"] = []
    checks = run_post_checks("tf-extraction", envelope(), left_out, world.store)
    assert [f["code"] for f in checks.failures] == ["NOT_SAVED"] and "not in the output" in checks.failures[0]["detail"]


# ---------------------------------------------------------------------------------------------- the step
def test_the_step_ends_with_a_failed_check_outcome_not_an_exception_when_docs_service_answers_422(world):
    world.docs.saved_error = ServiceRefused(422, "BAD_ID", "extraction_result_id is not a GUID")
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    out = world.runner.run(request(world))                                              # does not raise: no Durable retry, no AGENT_STEP_FAILED
    assert out["outcome"] == "proposal" and out["checks_passed"] is False and out["failed_checks"] == ["INVALID_ID"]
    assert [e[1] for e in world.emitted] == ["agent_step_started", "agent_step_completed"]
    saved = json.loads(world.sql.q("SELECT post_checks_json FROM agent_proposal")[0][0])
    assert saved["failures"][0]["code"] == "INVALID_ID"                                 # the proposal and the reason are kept for the examiner
