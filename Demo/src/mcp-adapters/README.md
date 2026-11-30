# `mcp-adapters`: the tool adapter layer behind API Management

Container App (`ca-mcp-adapters-<env>`), port 8000, one route per tool `POST /mcp-tf-<server>/{operationId}` for all 21 tools of the generated catalogue, Easy Auth caller `id-apim` only, in-code allow-list `Svc.Apim` only.
Plan tasks **the implementation** (all eight servers) and **the implementation** (deterministic modules). Contracts: `interfaces.md` sections 4.3, 9, 10.3.

## Request path (generic; `app.py`)

1. `AuthMiddleware` (platform token, role `Svc.Apim`; app tokens only). 2. `x-tf-agent` (set by APIM from the verified token, trusted only from `Svc.Apim`) must be the agent that owns the server (`AGENT_MISMATCH`). 3. Arguments validated against the generated input schema (`INVALID_ARGUMENTS`; schemas are strict, and every limit a backend enforces is a keyword of the schema: `maxLength`, `minLength`, `pattern`, `maxItems`, `minItems`, `minimum`, `maximum`, so a value over a limit is refused here with the 422 body `{"error": "INVALID_ARGUMENTS", "path": "goods/0/origin_country", "rule": "maxLength"}`: the field and the rule, never the value, and no backend call. A backend that refuses with a 422 `INVALID_ARGUMENTS` of its own (sim-screening names `path` and `rule` too) has both passed on after a strict character check, A21). 4. The step lease: `tf.step_lease` must hold an active lease for that presentation and agent (`NO_LEASE`); the lease also carries the pinned `corpus_snapshot`. 5. The handler runs under a deadline (`TF_TOOL_DEADLINE_SECONDS`, default 80 s); a slower call answers `{"status": "pending"}`, including a serverless SQL resume that outlasts it. 6. The answer is validated against the generated output schema before it is returned (`OUTPUT_CONTRACT`). A defect in a handler answers `500 INTERNAL` with no detail.

Backends are called with the adapters' **own** managed identity (`Svc.Adapters`). `mcp-adapters` owns no schema and writes nothing to SQL; every write goes through a service API. Handlers shape every backend answer to the output schema (`servers/base.py::conform`): a key the contract does not name (for example `overall_outcome` of the screening simulator) never leaves through a tool, and a `null` where the contract says string becomes `""`.

## The 21 tools and their backends

| Server (agent) | Tool | Backend and rule |
|---|---|---|
| `mcp-tf-extraction` (tf-extraction) | `get_presentation_documents`, `get_layout_result`, `save_extraction_result` | `docs-service`; the step and agent version of a save come from the lease; a field's `bbox` arrives as the string `x1 y1 x2 y2` (the Foundry MCP import drops number arrays, HP-1) and is parsed back to `list[float]` before docs-service is called (empty string = no box; a malformed one is a 422 `INVALID_ARGUMENTS` naming `fields/<i>/bbox`) |
| `mcp-tf-examination` (tf-examination) | `get_credit_terms` | `sim-trade-finance` `GET /tf/credits/{credit}`; the credit comes from `wf.v_case_state` |
| | `get_extracted_fields` | `docs-service` `GET /docs/presentations/{ref}/fields`: **reviewed fields only**, pending ones as ids in `blocked_by_pending_fields` |
| | `search_rulebook` | rulebook module: `tfs.rulebook_passage`, corpus `rulebook`, snapshot from the lease |
| | `check_citations` | citation checker (`deterministic/citations.py`) over the pinned snapshot, the presentation's documents, their layout text and reviewed field values |
| `mcp-tf-sharia` (tf-sharia) | `get_transaction_events`, `get_contract_terms` | `sim-trade-finance` (`/tf/credits/{credit}/contracts`, `/tf/contracts/{id}/events`) |
| | `check_murabaha_sequence` | sequence rules (`deterministic/murabaha.py`) evaluated over `tfs.murabaha_rule` rows and the recorded events |
| | `search_sharia_corpus` | rulebook module, corpus `sharia` |
| | `get_goods_classification` | `sim-screening` `GET /scr/goods/{ref}` |
| `mcp-tf-screening` (tf-screening) | `read_reference_data`, `classify_goods`, `submit_screening` | `sim-screening` (`/scr/reference/{dataset}`, `/scr/goods/classify`, `/scr/runs`) |
| `mcp-tf-screening-actions` (tf-screening, approval always) | `place_hold`, `raise_aml_alert` | `sim-core-banking` (`POST /cbs/holds`, `POST /aml/alerts`) |
| `mcp-tf-release` (tf-release) | `get_approved_case`, `get_sharia_fees` | `sim-trade-finance` (`/tf/approved-cases/{ref}`, `POST /tf/fee-quotes`) |
| `mcp-tf-release-actions` (tf-release, approval always) | `submit_payment_instruction` | `sim-payment-hub` `POST /pay/instructions` |
| `mcp-tf-supervisor` (tf-supervisor) | `get_case_state` | case-state module (`deterministic/casestate.py`) over `wf.v_case_state`, `apr.v_gate_status`, the banking calendar, `tf.step_lease`, finding counts, and `docs-service` `review-status` |

## Deterministic modules (`deterministic/`, no I/O)

* **Murabaha sequence.** Rules are rows of `tfs.murabaha_rule` (active, highest version of each id) in the grammar of the dataset (`required`, `before` with `when_present`). Strictly-before by calendar date; a `before` rule whose event was never recorded is "not evaluated" and the `required` rule reports the missing event (if no rule of the set does, the overall result is `incomplete`, never `passed`). `failed` beats `incomplete` beats `passed`. `rule_set_version` is `murabaha-rules-v<n>-<digest>` and changes when a rule row changes. An unreadable rule is `incomplete`.
* **Rulebook search.** The snapshot is the lease's `corpus_snapshot`; a lease without a pin uses the only snapshot of the table, and with several snapshots the call is refused (`NO_CORPUS_SNAPSHOT`). `search_rulebook` serves the corpus `rulebook` (UCP600, ISBP821, EUCP21, BANK_POLICY); `search_sharia_corpus` the corpus `sharia` (AAOIFI_SS8, AAOIFI_SS14, AAOIFI_OTHER, HSA, BANK_FATWA, BANK_POLICY). Citation codes are derived from the passage source label (`data.py::source_code`). The text returned is the stored **paraphrase** and `licence_ref` always carries the label "demo paraphrase" (the tool descriptions speak of licensed text, which the demo does not hold). **Search mode:** SQL full-text (`FREETEXTTABLE` over `title` and `passage_text`, index of `011_fulltext.sql`, ranked) when `TF_RULEBOOK_FULLTEXT` is on (default); if the full-text query fails, or the setting is off, a ranked keyword search (BM25 over title, clause and text) answers and the mode is logged (`rulebook_search`, `rulebook_fulltext_unavailable`).
* **Citation checker.** `CLAUSE_NOT_IN_SNAPSHOT`, `PASSAGE_CLAUSE_MISMATCH`, `DOCUMENT_NOT_IN_PRESENTATION`, `QUOTE_NOT_FOUND`, `MISSING_UCP`, `MISSING_ISBP` (see the module docstring). A quote matches after Unicode folding, case folding, removal of bidi marks and whitespace collapsing; digits and scripts are not converted. Details never repeat the quoted text.
* **Case state.** Clocks come from `tfdemo_common.calendar` with the settings the workflow uses; escalations "sent" are those whose instant has passed (the workflow fires every past instant at start). It reports no hold overlay and no screening or alert state, no names and no document text (BR-16). A gate is reported once opened (`applicable`); `G3` is reported like the others.

## Configuration

`AZURE_CLIENT_ID`, `TF_TENANT_ID`, `TF_PLATFORM_AUDIENCES`, `TF_PLATFORM_SCOPE`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_CONTRACT_DIR` (default `/app/contract`), and one URL per backend, all required (a missing one stops the service at start): `TF_URL_DOCS`, `TF_URL_TF`, `TF_URL_SCR`, `TF_URL_CBS` (holds and AML alerts), `TF_URL_PAY`. Optional: `TF_TOOL_DEADLINE_SECONDS` (80), `TF_RULEBOOK_FULLTEXT` (`true`).

## SQL reads (demo shortcuts, all SELECT; `data.py`, `lease.py`)

`tf.step_lease`; `wf.v_case_state` (credit of a presentation, case state); `apr.v_gate_status`; `wf.v_case_findings` (finding counts of `get_case_state`: ids, category, severity and the latest decision, no text and no identity); `tfs.rulebook_passage`; `tfs.murabaha_rule`; `dir.calendar_place`, `dir.holiday_calendar`, `dir.app_setting`. All of them are in `grants.template.sql` (the views conditionally, once the schema extension that creates them has run); the adapters hold no grant on `wf.finding_decision` or `tf.agent_proposal`.

## Adding a server

1. `mcp_adapters/servers/<name>.py` with `build(<backend clients>) -> ServerModule({tool name: handler})`; a handler gets a `ToolCall(contract, args, lease)`, returns the dict of the generated output schema through `call.shape(...)` (document text only in `untrusted_*` fields).
2. One line in `servers/__init__.py::build_modules`; a client class in `backends.py` for each new backend route.
3. The route registry, guards, validation, deadline and response check are generic. `tests/test_all_tools.py` compares the example arguments with the catalogue and runs every tool through the whole request path.

## Tests

```powershell
cd Demo/src/mcp-adapters
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

`tests/test_contract.py` reads `Demo/src/agents/build/out` (route list = OpenAPI paths, input and output schemas equal, `x-tf-agent` in each APIM policy = the catalogue agent, manifest tool lists). `tests/test_all_tools.py`: all 21 tools, 200 and the output schema, then the guards for every tool. `tests/test_deterministic.py` and `tests/test_servers.py` load the reference data (`Demo/data/dataset`: rulebook paraphrase, Murabaha rules, holiday calendar, scenario expectations of SH-1 and SH-2) into SQLite. The image copies `tool-catalogue.json` and `openapi/` into `/app/contract`.
