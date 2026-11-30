# `docs-service`: intake, malware scan, layout and extraction store

Container App (`ca-docs-service-<env>`) with the ClamAV sidecar, port 8000, route prefix `/docs/**`, Easy Auth callers `id-workbench`, `id-workflow`, `id-mcp-adapters`. Plan tasks **the implementation**
(intake, scan, layout, page images) and **the implementation** (extraction store, per-field review, review gate). Contracts: `Demo/docs/architecture/interfaces.md` sections 1, 4.3, 9, 10.1, 10.2.

## Pipeline

```text
POST /docs/presentations/{ref}/files     validate type + size (headers, then bytes)  ->  SHA-256  ->  original stored as docs/<sha256>  ->  ClamAV INSTREAM  ->  row
POST /docs/presentations/{ref}/analyse   only clean documents  ->  layout cache layout/<sha256>  ->  Document Intelligence on a miss  ->  per-page rows  ->  Prompt Shields
```

* **Upload containment (S8, T8):** allow-list PDF, PNG, JPEG, TIFF by declared type **and** leading bytes; size cap `TF_UPLOAD_MAX_BYTES` (default 20 MiB, below the ClamAV stream limit). A raw body upload is cut off at the cap. `Content-Type: application/json` registers a file of `scenario-packs` instead (register-from-pack intake, Q9); the same checks and the same scan apply.
* **ClamAV (D5, C7, S10):** real `INSTREAM` to the sidecar at `127.0.0.1:3310` (`TF_CLAMAV_HOST`, `TF_CLAMAV_PORT`). Infected or unscannable (fail closed) documents are never read by Document Intelligence or any agent: the row says `infected` or `error`, the blob carries `quarantined=true`, no read path serves the bytes, and `get_layout_result` answers `DOCUMENT_QUARANTINED`. A flagged (Prompt Shields) document is routed to the examiner and not auto-processed.
* **Layout cache (K3, T12):** `layout/<sha256 of the source file>`; a re-ingest or re-seed of an identical file reads the cache and does not call Layout again. A corrupt entry is recomputed and overwritten.
* **Document Intelligence:** only `prebuilt-layout` through the Foundry endpoint `TF_FOUNDRY_ENDPOINT`, API `2024-11-30`, token for `https://cognitiveservices.azure.com/.default` (PR-03). No other extraction path exists in the code.
* **Prompt Shields:** `text:shieldPrompt` `2024-09-01` on the layout text (PR-06: available). Status is stated exactly: it runs, as an indirect-attack (document) check.
* **Layout to the tool:** at most five pages per call, fields named `untrusted_*`.

## Routes (default deny; `routes.py` is the registry, T1 generated from it)

| Route | Caller | Purpose |
|---|---|---|
| `GET /healthz` | anonymous | `{"status":"ok"}` from memory: no SQL, Blob, ClamAV or Document Intelligence call (K1) |
| `POST /docs/presentations/{ref}/files` | `Svc.Workbench` | register one file |
| `POST /docs/presentations/{ref}/analyse` | `Svc.Workflow` | layout and Prompt Shields for every registered document |
| `GET /docs/presentations/{ref}/documents` | `Svc.Adapters`, `Svc.Workbench` | `get_presentation_documents` |
| `GET /docs/documents/{id}/layout` | `Svc.Adapters` | `get_layout_result` |
| `PUT /docs/presentations/{ref}/extraction` | `Svc.Adapters` | `save_extraction_result` (validated against `fields-v1`) |
| `GET /docs/presentations/{ref}/field-rules`, `GET .../extraction-saved?document_id=&extraction_result_id=` | `Svc.Workflow` | post-check reads (new inside the prefix). `extraction-saved` answers `{saved}`; an identifier that is not a GUID is **422 `BAD_ID`** (`detail` names the parameter) |
| `GET /docs/scan/status` | `Svc.Workflow`, `Svc.Workbench` | ClamAV engine and **signature date** (the README freshness label: equals the image build date). It asks clamd `VERSION` on every call: **200 proves the scanner is loaded, 503 `SCAN_UNAVAILABLE` says it is not**. It is the readiness probe for a caller with a platform token; there is no anonymous scanner route (K1: `/healthz` is the only one) |
| `PUT /docs/fields/{field_id}/review` | `Svc.Workbench` + forwarded user `Examiner` (`x-tf-user-assertion`) | **one** review action on one field: body `{action: confirm \| edit \| reject, value?, currency?, unit?, calendar?, note?}`; the reviewer is the forwarded token (oid, upn), never the body |
| `GET /docs/presentations/{ref}/review-status` | `Svc.Workflow`, `Svc.Adapters`, `Svc.Workbench` | the review gate: `{complete, total, reviewed}` (what the workflow reads; `total` and `reviewed` count fields, `fields_total` and `fields_reviewed` repeat them), `fields_locked`, field counts by status, `pending_fields`, `awaiting_extraction`, `not_processed` |
| `GET /docs/presentations/{ref}/fields[?document_id=]` | `Svc.Adapters` | `get_extracted_fields`: **reviewed fields only** in the tool shape; pending ones as ids in `blocked_by_pending_fields` |
| `GET /docs/presentations/{ref}/review-fields[?document_id=]` | `Svc.Workbench` | review screen: every stored field with page, bounding box (layout unit), confidence, `low_confidence` (highlight only), reason codes, status and review count |
| `GET /docs/documents/{id}/pages/{n}/image[?dpi=&draw=fields&highlight=<field id>...]` | `Svc.Workbench` | PNG of one page (PDFium for PDF, Pillow for PNG, JPEG, TIFF frames), only for a clean, analysed document; headers `X-Page-Unit`, `X-Page-Width`, `X-Page-Height`, `X-Image-Dpi`, `X-Image-Width-Px`, `X-Image-Height-Px` |
| `GET /docs/documents/{id}/pages/{n}/boxes[?dpi=]` | `Svc.Workbench` | page size in the layout unit, image size in pixels and each field's box in both (`bbox`, `bbox_px`) |

### Review, the gate and the examination read

* **The examiner reviews every field, one request per field.** There is no bulk action, no list of fields and no confidence threshold that confirms anything; `low_confidence_threshold` (`TF_LOW_CONFIDENCE_THRESHOLD`, default 0.85) only marks a field for highlighting. An absent field (`present = false`) has a row too: the examiner confirms it as absent, or gives it a value (an edit makes it present).
* **Actions.** `confirm`; `edit` (format-checked against the catalogue type, never a no-op, `original_text` stays as read); `reject` (only a present field: the examination then sees the field as not present). Every action appends a `doc.field_review` row (reviewer oid and upn, SHA-256 of the value before, new value) and sets the field's status. A document whose field has been reviewed is no longer replaced by `save_extraction_result` (`EXTRACTION_LOCKED`).
* **The gate.** `review-status.complete` is true only when at least one field exists, every stored field has a review row, and every document that can be processed has an accepted extraction. Documents that are never auto-processed (infected, scan error, Prompt Shields flagged or errored, layout failed) are listed in `not_processed` and do not hold the gate. The workflow raises `fields_review_complete` only when it is true.
* **The lock.** When the workflow accepts `fields_review_complete` the examination input is frozen: `wf.v_case_state.fields_locked = 1`. From then on every review action answers **409 `FIELDS_LOCKED`** and writes nothing (checked before the body is validated, and again inside the transaction of the write, so a lock that arrives meanwhile wins). A presentation the workflow does not know has nothing to lock; an unreadable view fails the request (closed). `review-fields` and `review-status` also report `fields_locked` so the screen can stop offering the buttons. Grant needed (P04/P10): `GRANT SELECT ON OBJECT::wf.v_case_state TO [id-docs-service-{{ENV}}]`.
* **The examination read** serves reviewed fields in the tool vocabulary: `confirmed`, `corrected` (an edit, or a rejection, which is served as an absent field), `accepted` (an absent field the examiner confirmed as absent). Fields without a review row are never served.

### Page images

`pageimage.py` renders only after the malware scan said `clean` and the layout is ready, from the original re-hashed against its recorded SHA-256 (`ORIGINAL_MISMATCH` otherwise). Size: `target_size(unit, width, height, dpi)` (inch pages at `dpi`, pixel pages at their own pixels, longest side capped at 3000 px) sizes both the image and `boxes`, so `bbox_px = bbox * image px / page size` holds exactly. `dpi` 36 to 200 (default 110). `draw=fields` colours each box by review status, `highlight` marks chosen fields; stored boxes are never changed. Raster sources above 40 million pixels are refused (`IMAGE_TOO_LARGE`), unreadable files are `UNREADABLE_PDF` / `UNREADABLE_IMAGE`. PDFium is not thread-safe: one render at a time per process.

### ClamAV warm-up (answer to the open question)

There is no dedicated warm route and `warm-up.ps1 -ClamAvPath` stays at its default `/healthz`. The sidecar has a `tcpSocket` startup probe on port 3310 (30 x 10 s), so a replica is not Ready until `clamd` has loaded its signatures. Any request that scales the app from zero therefore loads the daemon, and the warm-up health hop to `docs-service` already does. The authenticated `GET /docs/scan/status` is for operators and the harness (it needs an app token, which the warm-up script does not hold).

## Build and test

```powershell
cd Demo/src/docs-service
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
az acr build ... --file <absolute path>/Demo/src/docs-service/Dockerfile Demo/src   # context Demo/src; absolute --file (DEV-017); base image by digest; --require-hashes (sha256 only locks)
```

Run: `uvicorn docs_service.main:create_production_app --factory --host 0.0.0.0 --port 8000`. Environment: interfaces section 14 plus `TF_FOUNDRY_ENDPOINT`, `TF_STORAGE_ACCOUNT`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, optional `TF_UPLOAD_MAX_BYTES`, `TF_CLAMAV_HOST`, `TF_CLAMAV_PORT`, `TF_LOW_CONFIDENCE_THRESHOLD` (0.85).

## Not built here

Nothing of the implementation or remains. Open for other units: the workbench screens that call the routes above (`Demo/src/workbench`), and the Umm al-Qura re-check of Hijri dates (`HIJRI_CONVERSION_NOT_VERIFIED` stays a finding in `field-rules`).
