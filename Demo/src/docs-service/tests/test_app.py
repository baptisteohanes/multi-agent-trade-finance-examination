from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import support
from conftest import Env
from docs_service.app import create_app
from docs_service.routes import build_registry
from support import PDF, app_token, bearer, user_token


class ExplodingDb:
    """Any use of SQL fails the test: /healthz must touch nothing."""

    def connect(self):
        raise AssertionError("SQL was touched")


def test_healthz_is_anonymous_and_touches_nothing(env):
    env.repo = None
    env.deps.pipeline = None            # any attribute access would raise
    env.deps.extraction = None
    env.deps.clam = None
    r = TestClient(create_app(env.deps)).get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_auth_matrix_unauthenticated_401_wrong_role_or_token_type_403(env):
    """T1 for every route of the app, generated from the exported registry."""
    client = env.client()
    routes = build_registry().export()
    assert len(routes) >= 15
    for r in routes:
        if r["token_type"] == "public":
            continue
        path = r["path"].replace("{ref}", "PRS-1").replace("{document_id}", "00000000-0000-0000-0000-000000000000").replace("{field_id}", "00000000-0000-0000-0000-000000000000").replace("{page}", "1")
        none = client.request(r["method"], path)
        assert none.status_code == 401, r
        wrong_role = client.request(r["method"], path, headers=bearer(app_token("Svc.Apim")))
        assert wrong_role.status_code == 403, r
        user = client.request(r["method"], path, headers=bearer(user_token("Examiner", aud=support.PLATFORM_CLIENT)))     # a user token on an app route
        assert user.status_code == 403, r
        wrong_audience = client.request(r["method"], path, headers=bearer(user_token("Examiner")))                        # the workbench audience is not this app's
        assert wrong_audience.status_code == 401, r


def test_routes_not_in_the_registry_are_denied(env):
    client = env.client()
    for method, path in (("DELETE", "/docs/presentations/PRS-1/files"), ("POST", "/docs/fields/abc/review"), ("GET", "/docs/documents/x/pages/1/original"),
                         ("PUT", "/docs/presentations/PRS-1/fields"), ("GET", "/docs/presentations/PRS-1/other")):
        assert client.request(method, path, headers=bearer(app_token("Svc.Workbench"))).status_code == 403


def test_only_the_documented_callers_reach_each_route(env):
    client = env.client()
    ok = {
        ("POST", "/docs/presentations/PRS-1/files"): "Svc.Workbench",
        ("POST", "/docs/presentations/PRS-1/analyse"): "Svc.Workflow",
        ("GET", "/docs/presentations/PRS-1/documents"): "Svc.Adapters",
        ("GET", "/docs/scan/status"): "Svc.Workflow",
    }
    for (method, path), role in ok.items():
        r = client.request(method, path, headers=bearer(app_token(role)))
        assert r.status_code not in (401, 403), (method, path, r.status_code)
    assert client.post("/docs/presentations/PRS-1/analyse", headers=bearer(app_token("Svc.Workbench"))).status_code == 403
    assert client.get("/docs/presentations/PRS-1/documents", headers=bearer(app_token("Svc.Workflow"))).status_code == 403


def upload(client, body=PDF, ctype="application/pdf", ref="PRS-1", declared="commercial_invoice", extra=""):
    return client.post(f"/docs/presentations/{ref}/files?declared_type={declared}{extra}", content=body, headers={**bearer(app_token("Svc.Workbench")), "Content-Type": ctype})


def test_upload_register_analyse_and_tool_reads_over_http(env):
    client = env.client()
    r = upload(client)
    assert r.status_code == 201 and r.json()["malware_scan"] == "clean"
    doc_id = r.json()["document_id"]
    assert upload(client).status_code == 200                                    # same file again: idempotent
    a = client.post("/docs/presentations/PRS-1/analyse", headers=bearer(app_token("Svc.Workflow")))
    assert a.status_code == 200 and a.json()["complete"] is True
    docs = client.get("/docs/presentations/PRS-1/documents", headers=bearer(app_token("Svc.Adapters"))).json()
    assert docs["documents"][0]["document_id"] == doc_id and docs["documents"][0]["page_count"] == 2
    lay = client.get(f"/docs/documents/{doc_id}/layout?presentation_ref=PRS-1&page_from=1&page_to=2", headers=bearer(app_token("Svc.Adapters")))
    assert lay.status_code == 200 and len(lay.json()["pages"]) == 2
    assert client.get(f"/docs/documents/{doc_id}/layout?presentation_ref=PRS-1&page_from=1&page_to=9", headers=bearer(app_token("Svc.Adapters"))).status_code == 422


def test_upload_refusals_over_http(env):
    client = env.client()
    assert upload(client, ctype="text/html").status_code == 415
    assert upload(client, body=b"MZ\x90 executable").status_code == 415
    r = client.post("/docs/presentations/PRS-1/files?declared_type=commercial_invoice", content=PDF + b"0" * (env.config.max_upload_bytes + 10),
                    headers={**bearer(app_token("Svc.Workbench")), "Content-Type": "application/pdf"})
    assert r.status_code == 413 and r.json()["error"] == "TOO_LARGE"
    assert env.clam.scans == [] and env.blobs.data == {}                        # refused before storage and before the scan
    assert upload(client, declared="Bad Type").status_code == 422
    assert upload(client, ref="x" * 40).status_code == 422


def test_json_body_registers_a_scenario_pack_file(env):
    env.blobs.put("scenario-packs", "HP-1/invoice.pdf", PDF, content_type="application/pdf")
    client = env.client()
    body = {"source": "scenario-pack", "blob_name": "HP-1/invoice.pdf", "declared_type": "commercial_invoice"}
    r = client.post("/docs/presentations/PRS-9/files", json=body, headers=bearer(app_token("Svc.Workbench")))
    assert r.status_code == 201 and r.json()["malware_scan"] == "clean"
    bad = client.post("/docs/presentations/PRS-9/files", json={**body, "extra": 1}, headers=bearer(app_token("Svc.Workbench")))
    assert bad.status_code == 422
    traversal = client.post("/docs/presentations/PRS-9/files", json={**body, "blob_name": "../secret.pdf"}, headers=bearer(app_token("Svc.Workbench")))
    assert traversal.status_code == 422


def test_save_extraction_over_http_and_the_scan_status_route(env):
    client = env.client()
    doc_id = upload(client).json()["document_id"]
    client.post("/docs/presentations/PRS-1/analyse", headers=bearer(app_token("Svc.Workflow")))
    body = {"step_id": "STEP-EXT-01", "agent_version": "1", "run_id": None, "document_id": doc_id, "document_type": "commercial_invoice", "detected_type": "commercial_invoice",
            "catalogue_version": "fields-v1", "notes": "", "fields": [{"field_id": "invoice_number", "present": True, "value": "INV-1", "value_type": "code", "currency": "", "unit": "",
            "calendar": "none", "original_text": "INV-1", "translation": "", "transliteration": "", "page": 1, "bbox": [1, 1, 5, 5], "confidence": 0.9, "reason_codes": ""}]}
    r = client.put("/docs/presentations/PRS-1/extraction", json=body, headers=bearer(app_token("Svc.Adapters")))
    assert r.status_code == 200 and r.json()["saved"] is True
    q = client.get(f"/docs/presentations/PRS-1/extraction-saved?document_id={doc_id}&extraction_result_id={r.json()['extraction_result_id']}", headers=bearer(app_token("Svc.Workflow")))
    assert q.json() == {"saved": True}
    assert client.put("/docs/presentations/PRS-1/extraction", json={**body, "unexpected": 1}, headers=bearer(app_token("Svc.Adapters"))).status_code == 422
    status = client.get("/docs/scan/status", headers=bearer(app_token("Svc.Workflow")))
    assert status.status_code == 200 and status.json()["signature_date"] == "Fri Nov 14 08:21:03 2026"
    assert client.get("/docs/presentations/PRS-1/field-rules", headers=bearer(app_token("Svc.Workflow"))).json()["findings"] == []


def test_extraction_saved_refuses_a_missing_or_malformed_identifier_as_422_in_the_services_error_shape(env):
    """DEV-079: the 422 the workflow met had FastAPI's default body (no ``error`` key); every 422 now names its code and the parameter, never the submitted value."""
    client = env.client()
    h = bearer(app_token("Svc.Workflow"))
    base = "/docs/presentations/PRS-1/extraction-saved"
    missing = client.get(f"{base}?document_id=00000000-0000-4000-8000-000000000001", headers=h)           # a None query value is dropped by the HTTP client: the parameter is missing
    assert missing.status_code == 422 and missing.json()["error"] == "BAD_REQUEST" and "query.extraction_result_id" in missing.json()["detail"]
    assert client.get(base, headers=h).json()["detail"].count("Field required") == 2
    guid = "00000000-0000-4000-8000-000000000001"
    for query, named in ((f"document_id={guid}&extraction_result_id=", "extraction_result_id"), (f"document_id={guid}&extraction_result_id=zzz-secret", "extraction_result_id"),
                         (f"document_id=not-a-guid&extraction_result_id={guid}", "document_id")):
        r = client.get(f"{base}?{query}", headers=h)
        assert r.status_code == 422 and r.json() == {"error": "BAD_ID", "detail": f"{named} is not a GUID"}, query
        assert "zzz-secret" not in r.text
    assert client.get(f"/docs/presentations/{'x' * 40}/extraction-saved?document_id={guid}&extraction_result_id={guid}", headers=h).json()["error"] == "BAD_PRESENTATION_REF"
    assert client.get(f"{base}?document_id={guid}&extraction_result_id={guid}", headers=h).json() == {"saved": False}          # well-formed ids that name nothing: a plain answer, not an error


def test_every_validation_failure_answers_in_the_services_error_shape(env):
    r = env.client().get("/docs/documents/00000000-0000-4000-8000-000000000001/layout", headers=bearer(app_token("Svc.Adapters")))       # presentation_ref, page_from, page_to missing
    assert r.status_code == 422 and r.json()["error"] == "BAD_REQUEST" and "query.page_from" in r.json()["detail"] and "input" not in r.text

def test_no_response_or_log_carries_a_token_or_document_text(env, caplog):
    client = env.client()
    with caplog.at_level("DEBUG"):
        upload(client)
        client.post("/docs/presentations/PRS-1/analyse", headers=bearer(app_token("Svc.Workflow")))
    text = "\n".join(r.getMessage() + json.dumps(getattr(r, "__dict__", {}), default=str) for r in caplog.records)
    assert "eyJ" not in text and "INVOICE 123" not in text
