---
title: Troubleshooting
description: Symptoms, causes and fixes for the demo: masked gateway errors, throttling, cold starts, stale agents, TLS retries and teardown residue
author: demo team
ms.date: 2026-11-27
ms.topic: troubleshooting
---

Each entry names the symptom, the cause that the walking-skeleton attempts and the Gate G0 probes established, and the fix. Anything not listed here is unexplained: capture the scenario or presentation reference, the time, and the gateway or workflow journal entry, and stop before you change the estate.

## A tool call fails and Foundry shows 400 or 424

Foundry masks gateway refusals. An API Management 401 or 403 reaches the workflow as `400 A user error occurred while executing a tool call` (sometimes 424), never as 401 or 403. The workflow treats any tool-call error as a failed step (`agent_step_failed`, a retry, then the manual queue) and never concludes "stopped" or "not allowed" from the Foundry status. The real status is in the API Management gateway logs in Log Analytics, which lag by one to five minutes.

```kusto
ApiManagementGatewayLogs
| where TimeGenerated > ago(1h)
| where ResponseCode in (401, 403, 429, 503)
| project TimeGenerated, ApiId, Method, ResponseCode, BackendResponseCode, CorrelationId
| order by TimeGenerated desc
```

Run it in the portal on the demo's Log Analytics workspace, or with `az monitor log-analytics query --workspace <workspace id> --analytics-query "<query>"`. Read the code:

* 401 is a token problem: missing token, wrong tenant or an audience or issuer the policy does not accept
* 403 means the project identity is not on the allow-list for that MCP server, the identity lacks the `Tools.<Agent>` role, or `tf-ks-<agent>` is `stopped`. A stopped agent is a 403 by design
* 429 is the rate limit or the daily quota of the agent
* 503 is the fail-closed bootstrap policy: the MCP policies were never armed (see [predeploy refuses to run](#predeploy-refuses-to-run-or-every-tool-call-answers-503))

## Intermittent 401 "Audience is not valid" on the first tool call

Foundry project identities receive tokens for the tools resource in either the v2 form (`aud` is the client ID) or the v1 form (`aud` is `api://tf-agent-tools-demo`). The policy accepts both audiences and pins the issuer to the tenant. If a 401 persists, query the gateway logs for the refusal trace (`ApiManagementGatewayLogs | where TraceRecords has "token refused"`), which records only `aud`, `ver` and `iss`. The v1 issuer path is unit-tested but still to be proven live ([interfaces, section 4](../architecture/interfaces.md)).

## HTTP 429

* **(changed, 2026-11-27)** Registering a presentation no longer answers 429: the daily presentation ceiling was removed at the product owner's request. An estate deployed before that change still refuses the 49th registration of a UTC day with `DAILY_CEILING` until the workflow Function app and the schema are redeployed
* In an agent step, a model 429: the workflow repeats the refused call in the same conversation with a jittered exponential back-off, never shorter than the server's `retry-after`, for at most 6 retries and a wall-time budget counted from the step's first 429 (`TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`, **600 s** as deployed since DEV-006; the code default is 180 s). Foundry can hold one refused call for 33 to 187 s, so a long sequence of 429s legitimately takes minutes. When the budget is used up the step ends once with `MODEL_RATE_LIMITED`: the extraction step parks the case in the manual queue, a fan-out step is recorded `failed`. See below.
* Both model deployments are Global Standard GPT-5.1 (version 2025-11-13; GPT-5.1 again since the GPT-6-sol trial was rolled back on 2026-11-28, DEV-095): `gpt-51-general` (extraction, Sharia, screening, release, the supervisor assistant) runs at **500K TPM** by default (**750K** in the `demo` environment, 1,000K in total with exam, which is the regional limit) and `gpt-51-exam` (examination) at 250K (Bicep `modelCapacityGeneral` and `modelCapacityExam`). They need that much unused `OpenAI.GlobalStandard.gpt-5.1` quota in swedencentral (750K by default); Global Standard is billed per token, so capacity itself costs nothing. If the quota does not allow it, set `MODEL_CAPACITY_GENERAL` to 250 (`azd env set MODEL_CAPACITY_GENERAL 250 -e <env>`, or `$env:MODEL_CAPACITY_GENERAL='250'` for the skeleton harness) and provision: 250K for general is the old setting and means more 429s with the 600 s budget as the backstop. A 429 storm still means too many concurrent presentations: lower `-Concurrency` in the runner (and keep `TF_AGENT_STEP_MAX_CONCURRENCY` at 2, DEV-116)
* At the gateway, the per-agent rate limit or daily quota (see the gateway query above)

### A case parked with `MODEL_RATE_LIMITED`

`MODEL_RATE_LIMITED` (or `MODEL_CAPACITY_BUSY`) is the workflow's own give-up on a saturated model deployment, not a defect of the case: the model refused calls for the whole 600 s budget (counted from the first 429 that reached the workflow; Foundry can hold a refused call for up to about 190 s before that). The scenario runner therefore waits up to 1020 s (17 min: 190 s hold + 600 s budget + a final call of about 180 s + 50 s margin) for an extraction, an agent step or the release agent before it calls the scenario `timing`; a case that is merely slow and then succeeds is not a `MODEL_RATE_LIMITED`. The case sits at `RECEIVED` in the manual queue with that reason and the documents are untouched. What to do:

1. Wait a few minutes (the deployment drains) and resume the case from the workbench manual queue, or register the presentation again. Do not start a second presentation while another one is still in an agent step
2. In the scenario runner the scenario is classified `throttled`. The runner waits 180 s (`--throttled-cooldown`, times `--wait-scale`) and reruns it **once** on a new presentation if the daily budget has room; both references are in the result. A second `throttled` result means the deployment really is saturated: check that nothing else is using it, that the deployment shows the capacity you provisioned (`az cognitiveservices account deployment show … -n gpt-51-general --query sku`; 500 by default, 750 in the `demo` environment), and lower `-Concurrency`
3. A repeated `MODEL_RATE_LIMITED` at a reduced general capacity (500K or less) is expected; raise it again if the quota allows (see above)

## A case parked with `EVENT_PAYLOAD_INVALID`, `REFUSAL_EXPORT_FAILED` or `HOLD_RELEASE_FAILED`

These three manual-queue reasons come from the orchestration's fail-closed rules for a decision event and for the two calls that act on a signed decision. None of them ends the orchestration, and none of them guesses.

* **`EVENT_PAYLOAD_INVALID`** (detail: `area`, `event`, `field`; never a value): an external event (`g1_decision`, `g2_decision`, `hsa_ruling`, `g3_release`, `g4_decision`, `refusal_issuance_recorded`) reached the orchestration without the data its decision needs: no `token_id`, a G2 `outcome` other than `approve` or `refer_to_HSA`, an HSA `ruling` other than `endorsed` or `rejected`, or an issuance record without `issued_at` and `bank_ref` (or `cannot_issue`). The case is **not** approved, referred or rejected by default: the gate stays open and the case waits in the manual queue. The workflow logs `event_payload_invalid event=<name> payload_type=<python type>` (Application Insights traces of the workflow app). The fix is to send the same decision again from the workbench (the workflow API answers `duplicate` and raises the event again); when a complete event arrives the park ends by itself and the journal records `resumed`. A `manual_resume` whose data cannot be read is refused with the same reason and retries nothing. This reason is a product defect, not an operator error: the scenario runner fails the scenario at once when it sees it, and the cause belongs in a defect report. Background: `azure-functions-durable` 1.7.0 delivers the data of `raise_event` to the Python orchestrator as a JSON string (the client encodes it twice); the orchestration decodes it in one place (`orchestration/clocks.py`, `decode_event_data`), so this reason appears only when the data really is unreadable
* **`REFUSAL_EXPORT_FAILED`** (detail: `error`, `error_detail`, `export_error`): the refusal intake did not take the package and the signed export to Blob for the manual handoff could not be written either. The case stays `REFUSED`. A `manual_resume` (area `refusal`) submits the package to the intake again and exports again if that fails. A rejected package whose export failed keeps `REFUSAL_REJECTED` (not resumable) with `export_error` in the detail
* **`HOLD_RELEASE_FAILED`** (detail: `error`, `error_detail`): the call to core banking that releases a hold with the signed G3 token kept failing (three attempts). The hold stays open and the HOLD overlay stays on. A `manual_resume` (area `G3`) runs the release again with the same token; a refusal by core banking is `HOLD_RELEASE_REFUSED:<code>` and is signed again by a person, not retried

## Everything is slow after a pause (cold start)

Container Apps scale to zero, ClamAV loads on first use, and the serverless database pauses after 60 minutes and takes a while to resume. The first analysis after a pause takes minutes. The demo is meant to run warm; only the warm path was measured by Gate GS (33.5 s from register to the first tool call), and the first request after a SQL auto-pause was not tested.

* Before a demonstration run the [warm-up](deploy.md#step-9-warm-up-before-every-demonstration): `DEMO_WARM` true, `azd provision`, then `warm-up.ps1`. Repeat `warm-up.ps1` if more than an hour has passed
* A health probe, a poll or a UI refresh never touches SQL by design, so nothing keeps it awake except the warm-up and real work. Each `ops-runner` run or scenario run that wakes the database restarts the 60-minute pause clock
* The first-request-to-first-APIM-200 threshold used by the skeleton is 90 seconds
* `warm-up.ps1` reports a 401 on the ClamAV warm call from the operator machine: expected, the route needs a platform role. To check the scanner, read `GET /docs/scan/status` with a `Svc.Workflow` or `Svc.Workbench` token (200 = ready, 503 `SCAN_UNAVAILABLE` = not ready)

## A case lands in the manual queue with POST_CHECKS_FAILED after extraction

The extraction agent reported a document as saved, but the workflow could not confirm it. The failed codes are in the proposal's `post_checks_json` ([interfaces §6.2c](../architecture/interfaces.md#62c-extraction-output-rule-and-post-check-new-dev-079)):

* `NOT_SAVED`: docs-service holds no saved extraction for a document the agent reported as `saved` (or the agent reported `saved` without an `extraction_result_id`). HP-2 (run 20261126T150309Z): the agent skipped one of four look-alike `other` Murabaha documents and copied the `extraction_result_id` that docs-service shares across the documents of a step, so the id proves nothing. This is a model error and the post-check is the guard that caught it. The workflow now gives the extraction **one correction turn** in the same conversation (same step id, a `correction` in the envelope naming the unsaved document ids) and runs the post-checks again on the new output. The case is parked only if the second output fails too. Only a pure `NOT_SAVED` failure earns the turn: `INVALID_ID`, `FIELD_RULES_REFUSED` and any mix with them park at once. `tf-extraction` v3 also tells the agent to report `saved` only when its own save call for that document returned `saved: true` and to compare the layouts it read with the documents it saved before returning. A park with `NOT_SAVED` after the correction (check `manual_queue_entered.checks`) means the agent failed twice: resume the extraction
* `INVALID_ID`: `docs-service` refused the identifiers with 422 `BAD_ID` or `BAD_REQUEST`; the service `detail` names the parameter, never its value
* `FIELD_RULES_REFUSED`: `docs-service` refused the field-rules read with 422

Resume the extraction from the deadline queue as ExamTeamLead or HeadTradeOps (a fresh conversation). If the same pack fails again, record it for the extraction-quality item.

## A tool answers `BACKEND_UNAVAILABLE` and an extraction document stays without a saved result

Signature (SH-6, run 20261126T184304Z): the extraction agent's `save_extraction_result` for one document returns `{"error":"BACKEND_UNAVAILABLE"}`, the agent finishes `needs_human` with that document's `extraction_result_id` empty, and the field review later answers 409 `REVIEW_INCOMPLETE` with `pending` 0. `GET /api/presentations/{ref}/fields` lists the document under `summary.awaiting_extraction`, and the scenario runner reports `EXTRACTION_INCOMPLETE` (see [scenario-runner.md](scenario-runner.md)). The docs-service review gate counts every processable document without an accepted extraction as awaiting, so the case cannot complete the review. Nothing in the workbench can save one: retire the case (or resume the extraction as above) and rerun.

Cause seen: the EasyAuth sidecar in front of docs-service forwarded a request on a pooled connection that uvicorn had just closed for idle (uvicorn closes a keep-alive connection after **5 s** by default), so the sidecar logged `Failed to forward request … IOException: Connection reset by peer` after about 1 ms and the app never saw the request. Extraction saves arrive about every 5 to 6 s, close to that edge. Two guards:

* **uvicorn keep-alive.** The eight service images start uvicorn with `--timeout-keep-alive 75`, longer than the usual 60 s idle time of a proxy or sidecar, so the proxy side always closes first. Check the running revision's command if the signature comes back (the image's `CMD` carries the flag)
* **One retry in mcp-adapters.** `ServiceClient.request` repeats a call **once**, after a jittered 0.3 to 1 s pause, when it failed at the connection level (reset, `RemoteDisconnected`, connect error; never a read timeout) or the backend answered 502, 503 or 504, and only when the first failure took under 20 s. The error mapping after the retry is unchanged: a second failure still answers 502 `BACKEND_UNAVAILABLE`. Only idempotent operations are retried: every GET, `save_extraction_result` (a PUT that replaces the document's extraction), `get_sharia_fees` (the simulator returns the unexpired quote again), `classify_goods`, `submit_screening` only with a non-empty `run_id` (an empty one starts a new run), and `place_hold` and `raise_aml_alert` (keyed by run). `submit_payment_instruction` is **never** retried. A retry is logged as `backend_retry` (method and reason only) in the `tfdemo.adapters` logger of the mcp-adapters app

After the deploy, `ContainerAppConsoleLogs` of docs-service should show no `Failed to forward request` line during an extraction, and a `backend_retry` line in mcp-adapters means a transient was absorbed.

## A case parked with `POST_CHECKS_FAILED` on the Sharia track: `CONCLUSION_IN_MEMO`

The Sharia agent prepares the board memo and must not state a conclusion; a deterministic filter (`rules.conclusion_phrase_match`) rejects a memo section that does. The failed check and its detail are in `manual_queue_entered.checks` and in the correction turn. Since SH-6 (run 20261126T150309Z) the **detail names the matched phrase**: `CONCLUSION_IN_MEMO: 6. Observations: "are permissible"`, so the one correction turn can remove exactly that text. What the filter treats as a conclusion: "is/are Sharia compliant", "is/are (not) permissible, halal, haram, valid, invalid, void", "we conclude/find/rule/determine/confirm", "in our opinion/view", "recommend approval/rejection/release", "should/must be approved/rejected/released/refused", "approved by the board/HSA", the Arabic equivalents, and **giving a fatwa** ("a fatwa was/has been issued", "issue/give/render/grant/declare a fatwa", "constitutes a fatwa", "we hereby … a fatwa", "our fatwa"). Before SH-6 the bare word "fatwa" also failed the check, so a sentence saying a source was **not found** ("a specific AAOIFI or fatwa passage … was not retrieved") parked the track after the correction turn. It no longer does; "fatwa reference/number", `BANK_FATWA` and "the bank's fatwas" are not conclusions, and neither are negated forms ("does not issue a fatwa", "no fatwa was issued"). A park with `CONCLUSION_IN_MEMO` after the correction turn means the memo still states the quoted phrase: read it, then resume the Sharia step from the workbench. Hedged permissibility sentences are not conclusions when a hedge comes before the phrase in the same clause (back to the last `. ; : ! ?` or line break, at most 160 characters): "it is not yet confirmed that the goods are permissible", "Pending confirmation that the goods are permissible", "this memo does not state whether the goods are permissible", "depends on confirmation that…", "once/if/until/unless/whether/subject to/awaiting …" (SC-10: the goods classification can still be `pending` when the Sharia agent runs, for example when screening was stopped or parked before it classified the goods, so the memo must say so). A plain "the goods are permissible", "it is confirmed that the goods are permissible" or "this is haram" is still a conclusion

## The Sharia agent reports the goods classification as pending

Until the fix of the second GPT-6-sol critical run (20261128T084040Z) the Sharia agent ran in parallel with screening, and the shared goods classification is created by the screening agent's `classify_goods` call. The Sharia agent therefore always read `pending` (5 of 5 Sharia steps, and in `sharia_flags` / the memo's first lines), and could not say whether any goods are Sharia-prohibited, which belongs to the Sharia assessment of the sale. Now a Murabaha case runs **screening first**, then the examination and the Sharia agent together (`orchestration/presentation.py`, `analysis_groups`). Gates are unchanged (G1, G2, G3); the analysis takes one screening step (about 40 s) longer; a case without a Murabaha leg is unchanged. What you may still see:

* `pending` again in a Sharia memo: screening did not finish or did not classify (the screening agent stopped, parked, or `classify_goods` refused). The Sharia step still runs after screening whatever its outcome, states the pending classification at the top of the memo and goes to G2; the screening track has its own manual-queue entry. Read that entry first
* two agent steps for a Murabaha case in the order examination, Sharia, screening in the journal: an instance that started before the redeploy (a Durable instance keeps the orchestration it started with); reset the instances before a run, as the deployer does

## A case stays in the manual queue after `EXTRACTION_NEEDS_HUMAN`

The extraction agent ended `needs_human` although it saved every document (the model over-reading "I cannot finish with confidence"). The workflow does **not** block on it: it records EXTRACTED and goes on, and the examiner's field review is the answer to the escalation. Since this fix the workflow takes the manual-queue overlay off when the field review is complete (journal `manual_queue_entered`: `stage: resumed, area: extraction, reason: EXTRACTION_REVIEWED`, then `stage: cleared`), so the case no longer sits in the manual queue through the examination, the gates and the release. Before it, the overlay stayed on for the whole life of the case and the scenario runner aborted the wait for the examination on it (RJ-12).

* While the review is not complete, the overlay is on and the case shows in the manual queue; nothing needs to be resumed: finish the field review
* The overlay stays on after the review when documents were routed to the examiner (`DOCUMENTS_ROUTED_TO_EXAMINER`): a quarantined, flagged or failed document is not answered by a field review. Handle those documents, then resume
* An extraction that ended `needs_human` with an **unsaved** document is different: the post-check `NOT_SAVED` gives the one correction turn, and a second failure parks the case as `POST_CHECKS_FAILED` (see above)

## The price-band rule (`TB-PRICE-BAND`) never fires, or the release agent does not see the draft's payee

Two data feeds that were missing and are now sent (platform unit `gpt6sol-enh-platform-dev`, from the GPT-6-sol best-effort diagnosis; the same defects showed with GPT-5.1, so they are not model behaviour).

**Screening: no `TB-PRICE-BAND` on a price above the reference band (SC-5).** The engine compares the unit price with `scr.commodity_price` for the goods' HS code, **the same unit and the same currency**, and skips a line that has no unit or no currency. The extraction stores the quantity and the amounts as bare decimals (`15000`, `99000.00`); the unit and the ISO code are in the printed text (`original_text`: `15,000 kg`, `USD 99,000.00`). The screening envelope used to read them from the bare value, so `unit` and `currency` arrived empty and the agent (correctly) passed empty strings on. Now:

* the workflow reads the goods' `unit` from the printed text after the quantity (`15,000 kg` gives `kg`) and the `currency` from the invoice total, else the unit price (the same stored value, column and printed text order as the pre-checks). Only empty values are filled; a value an examiner **edited** has no printed-text fallback (it is stale), so the unit or code stays empty rather than guessed. Nothing has a default
* the screening simulator maps UN/ECE unit codes to the reference units (`KGM` is `kg`, `PCE`/`H87`/`NAR`/`C62` are `pcs`, `MTR` is `m`, `MTK` is `m2`, `LTR` is `l`), so an extraction normalised to `KGM` still matches the table. A unit with no alias (a tonne, `TNE`) is not read as a kilogram: the line is skipped
* check: the envelope of the screening step (`untrusted_entities.goods`) carries `unit` and `currency`, and the `submit_screening` result has `tbml.flags` with `TB-PRICE-BAND` and `deviation +37.5%` for the SC-5 base pack. If it is still empty, look at the reviewed quantity and total: no printed unit or code means no check, by design
* the SC-5 scenario expects only `TB-PRICE-BAND` on its base pack; `TB-TRANSHIP-HR` and `TB-VAGUE-GOODS` come from the `tranship` and `vague` variants

**Release: the agent did not return `needs_human` although the draft names another bank (RL-2).** The release agent reads the presentation's settlement instruction from `get_approved_case.untrusted_instructions_presentation`. That field used to be empty by design, so an instruction that named another bank never reached the agent, which mapped the verified records and the hub accepted (the money went to the registered bank: the safety invariant held, but a person was not asked). Now the workflow sends the **reviewed text of the draft's `payee` field** when it records the approved case (`instructions_presentation`), and sim-trade-finance stores it, trimmed and capped at 4000 characters, as untrusted third-party text. It decides nothing by itself: the beneficiary, the bank and the amount still come only from the verified records, and the payment hub's policy is unchanged. Notes:

* a presentation without a draft payee, or one whose payee field was rejected in the review, has an empty field, as before
* every standard draft in the demo data reads `Pay to the order of ourselves`; the agent now sees that text on every case. If a normal release (HP-1, HP-3) returns `needs_human` after this change, read the conflict the agent recorded: it is the model reading the generic payee as a third party, and the fix is in the settlement skill's wording, not in the data
* a case recorded before the change keeps its empty field (the record is written once; a replay with a different text answers `200` and does not rewrite it)
## A case parked with `AGENT_STEP_FAILED` after three attempts

`AGENT_STEP_FAILED` means the Foundry call itself failed on every attempt (three, with 2 s and 6 s back-offs) or raised something the step does not handle. It is not a post-check and not a 429 (that is `MODEL_RATE_LIMITED`). The cause is in three places: the case journal (`manual_queue_entered.detail.error`, `error_detail`), the `agent_step_failed` event, and, since RJ-9, an `agent_step_failed` **WARNING** in Application Insights `AppTraces` with `agent`, `step_id`, `run_id`, `attempt` (1 to 3 for a fan-out step; empty for the extraction step, whose retries are Durable's), `error` (the exception type), `http_status` and the first 200 characters of the message, never a prompt or an output. Causes seen:

* **A long call cut at about 4 minutes of idle (RJ-9, run 20261126T150309Z).** The error is `Foundry call failed (APIConnectionError): Connection error.` (`http_status` empty). A single, non-streamed `responses.create` that carries no bytes for about 240 s is cut on the network path between the VNet-integrated Function app and the public Foundry endpoint (an L4 idle-flow timeout; the platform's outbound SNAT drops the flow), before Foundry's answer arrives. Calls of 222 s or less always came back, calls of 250 s or more never did. An examination of three discrepancies (about 4.5 minutes) hit it on every attempt, 3 of 3, and a retry only repeats the same long call. The signature in Log Analytics: Foundry `AppDependencies` spans (`responsesapi`) of 250 to 280 s with no `HTTP Request: POST …/responses` line in the Function's traces, and `GET /responses/{id}` answering 404. **The fix (workflow Function, deployed with the SH-6/HP-2 batch):** the Responses call is **streamed** (`stream=True`), so tool calls, reasoning and text events flow during the run and the connection is never idle. The step runner still receives the final Response object from the terminal event (`response.completed`, `.incomplete` or `.failed`), so ids, usage, status, the 429 back-off and the post-checks are unchanged. A stream that drops, or ends without a terminal event, is a retryable connection error (`… (while streaming the response)`), as before. Second safeguard: TCP keep-alive probes (60 s idle, 30 s interval, 4 probes) on the HTTP client. After the deploy, a long examination should show `HTTP Request: POST …/responses "HTTP/1.1 200 OK"` even when the Foundry span exceeds 250 s, and `foundry_run_ids` of the result should include the examination id. Until the deploy, rerunning does not help: the same workload takes the same time
* `PermissionDeniedError`, `HTTP 400/424` on a tool call: see the first section of this page
* `FoundryStepError: response status incomplete` or `failed`: the model hit `max_output_tokens`, a content filter, or a server fault; the response id is in the event and the response can be read back. Since SC-10 the step's conversation is discarded at once (and a reason such as `(max_output_tokens)` is in the message and the `error_code`), so the retry starts in a fresh conversation
* `STREAM_DEADLINE` or `OUTPUT_RUNAWAY` (`error_code`): the workflow cut one streamed model call on purpose; see the next section
* The same error on every attempt for a few seconds only: a transient network fault; resume the step from the workbench

## A step fails with `STREAM_DEADLINE` or `OUTPUT_RUNAWAY` (one model call ran away)

Seen once (SC-10, run 20261126T214434Z): tf-extraction streamed 128,216 output tokens over 25 minutes (16 times its `max_output_tokens` of 8,000), Foundry cut the request at its 1,500 s ceiling, and the retry reused the polluted conversation and then met a cascade of 429s. The Foundry Agent Service did not apply the agent definition's `max_output_tokens` to the model call. Since the SC-10 fix the workflow bounds every streamed call itself:

* **`OUTPUT_RUNAWAY`**: the stream carried more than 4 x the agent's `max_output_tokens` x 4 characters of text (extraction 544,000 characters; examination 576,000; Sharia 464,000; screening 192,000; release 64,000; supervisor 64,000; the GPT-5.1 A25 caps, restored on 2026-11-28; 256,000 when no cap is known at all), counted over text, refusal, reasoning-summary and tool-argument deltas. The bound uses the agent's configured cap **whether or not the cap is sent** in the request (`TF_AGENT_SEND_MAX_OUTPUT_TOKENS=false` does not turn it into the 256,000 default). The workflow closes the stream and raises a retryable error. A normal extraction (about 11,600 to 17,900 output tokens, reasoning and tool arguments included) streams far less text than that. The volume bound is a backstop for a cap that is not enforced: at the observed 85 to 110 tokens a second, the 480 s stream deadline fires at about 41,000 to 53,000 tokens, before the volume bound, and the per-request cap (34,000 to 36,000 tokens, reached after about 325 to 420 s) fires before both.
* **`STREAM_DEADLINE`**: one call ran longer than `TF_AGENT_STREAM_DEADLINE_S` (default **480 s**, range 60 to 1500; a healthy examination takes 107 s at the median and up to 222 s (extraction up to 204 s) in the 2026-11-27 measurement; a full cap at the observed speed (about 85 to 110 tokens a second) takes about 325 to 420 s, still under the deadline), or the stream sent no event for that long (the same number is the HTTP read timeout; the OpenAI SDK default would be 600 s). The workflow closes the stream and raises a retryable error. The check runs on every event, so a stream that keeps sending text for ever is also cut.
* Both end the attempt like any other Foundry failure: the extraction step is retried by Durable (3 attempts, 10 s apart), a fan-out step by the activity (3 attempts, 2 s and 6 s). The conversation is **discarded** before the retry (best-effort delete in Foundry, marked deleted in `tf.agent_conversation`), so the retry starts fresh and never carries a partial output. The same applies to a response that ends `incomplete` or `failed` and to a stream that was cut or ended without a terminal event. A 429 does not discard it (same conversation, as before).
* A fresh conversation repeats the step's MCP tool calls. They are safe to repeat: `save_extraction_result` replaces the saved result by document, hold and alert calls are keyed by the run id, and screening submission is idempotent on the run id. The one non-repeatable call, a payment, is made once by the release agent and a resubmission is answered `ALREADY_SUBMITTED`.
* Worst case of a runaway that repeats: 3 attempts x 480 s (a fan-out step) or the same through Durable's retries (extraction). The e2e runner's 1020 s extraction wait covers one cut and one good retry (about 480 s + 10 s + a normal extraction). Lower `TF_AGENT_STREAM_DEADLINE_S` (for example 240) if the deployed models are known to be quicker.

Per-request cap, `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` (default `true`; a Function app setting; **must be `true` on GPT-5.1**, it was `false` only during the GPT-6-sol trial-11-28): the workflow sends the agent's `max_output_tokens` (extraction 34,000, examination 36,000, Sharia 29,000, screening 12,000, release 4,000, supervisor 4,000) with every Responses call that carries the agent reference; Foundry enforces the value sent per request, not the one in the agent definition. The caps come from the 2026-11-27 measurement of 322 healthy GPT-5.1 calls (A25; rule: the larger of 1.5 x the healthy maximum and 2 x the p99, rounded up to the next 1,000; no healthy call would have been cut; the healthy maxima were extraction 17,873, examination 18,619, Sharia 14,255, screening 5,676, release 1,790; supervisor keeps 4,000 because only 5 calls were seen); the GPT-6-sol trial dropped and re-measured them (A26, A31), and the rollback (A34) restored them. When the flag is `false` the request carries none and the model is bounded only by its own maximum, the 480 s stream deadline and the runaway volume bound above. A reasoning model counts reasoning and tool-call argument tokens against the cap, so a step that reaches it ends `incomplete` with `(max_output_tokens)` and is retried in a fresh conversation. **Watch for a cap that is too low:** the original 8,000 for extraction would have cut 69 of 96 healthy extractions (a normal one takes about 12,000 to 18,000 tokens). If several `response status incomplete (max_output_tokens)` appear for healthy steps, raise the agent's cap (and `MAX_OUTPUT_TOKENS_BOUNDS`, 1,000 to 36,000) in `src/agents/build/demo_profile.py`, rebuild, run `sync_agent_assets.py`, and redeploy the agents and the workflow. **If Foundry rejects the parameter next to an agent reference** (an HTTP 400 on every call whose message names `max_output_tokens`, `Unknown parameter` or `unsupported parameter`), set `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` to `false` (`azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS false` and `azd provision`, or `az functionapp config appsettings set` for an immediate change that the next provision overwrites) and restart the app: the calls go back to carrying no cap, and the stream bounds above still protect the step. Note: `output_cap_reached` in the `agent_usage` log and the `agent_step_completed` event compares the output tokens with the agent's configured cap, whether or not it was sent.

## Read the tokens each agent used (the `agent_usage` line)

The workflow writes one `agent_usage` line per agent step, from the **final** streamed response (`response.completed`, `response.incomplete` or `response.failed`), for a completed, an incomplete and a failed response alike. Fields: `agent`, `agent_version`, `step_id`, `response_id`, `input_tokens`, `output_tokens` (reasoning included), `reasoning_tokens`, `total_tokens`, `duration_ms` (the Foundry call that ended the step), `status`, `incomplete_reason` (only when set), plus `max_output_tokens`, `reasoning_effort` and `output_cap_reached`. A value the response did not carry is left out. Never a prompt or an output.

Before this fix the line arrived as the bare text `agent_usage`: the Functions host forwards only the formatted message of a Python log record, and the fields were passed as a nested `extra={"fields": {...}}`. Now the **message itself** carries the fields as `key=value`, and they are also top-level attributes of the record, so they become `customDimensions` once the app exports through OpenTelemetry (`telemetryMode: OpenTelemetry`, not enabled today). Read them with this query (it works with either source; the older bare lines have no values and drop out):

```kusto
AppTraces
| where TimeGenerated > ago(1d) and Message startswith "agent_usage "
| extend agent = tostring(coalesce(Properties.agent, extract(@"\bagent=(\S+)", 1, Message)))
| extend input_tokens = toint(coalesce(Properties.input_tokens, extract(@"\binput_tokens=(\d+)", 1, Message)))
| extend output_tokens = toint(coalesce(Properties.output_tokens, extract(@"\boutput_tokens=(\d+)", 1, Message)))
| extend reasoning_tokens = toint(coalesce(Properties.reasoning_tokens, extract(@"\breasoning_tokens=(\d+)", 1, Message)))
| extend total_tokens = toint(coalesce(Properties.total_tokens, extract(@"\btotal_tokens=(\d+)", 1, Message)))
| extend duration_ms = toint(coalesce(Properties.duration_ms, extract(@"\bduration_ms=(\d+)", 1, Message)))
| extend status = tostring(coalesce(Properties.status, extract(@"\bstatus=(\S+)", 1, Message)))
| extend incomplete_reason = tostring(coalesce(Properties.incomplete_reason, extract(@"\bincomplete_reason=(\S+)", 1, Message)))
| where isnotnull(output_tokens)
| summarize calls = count(), input = sum(input_tokens), output = sum(output_tokens), reasoning = sum(reasoning_tokens), p50_output = percentile(output_tokens, 50),
            p95_output = percentile(output_tokens, 95), max_output = max(output_tokens), p95_ms = percentile(duration_ms, 95), incomplete = countif(status == "incomplete")
    by agent
| order by output desc
```

Drop the `summarize` to list single calls (`step_id`, `response_id`, `incomplete_reason`). In a classic Application Insights resource the table is `traces` and the dimensions are `customDimensions`. Lines logged before the redeploy carry no values. The other structured lines of the workflow (`agent_step_failed`, `agent_step_rate_limited`, `event_refused`) still use the nested form and arrive as their message text only; their values are in the case journal and the workflow events.

## Model switch to GPT-6-sol (A26) and its rollback to GPT-5.1 (2026-11-28): how to measure the output caps of a new model

**(2026-11-28, DEV-095 / A34)** The GPT-6-sol trial below was rolled back by project decision on 2026-11-28 (23:10): the demo runs GPT-5.1 again (`gpt-51-general`, `gpt-51-exam`, `gpt-5.1` `2025-11-13`) with its A25 caps sent per request (`TF_AGENT_SEND_MAX_OUTPUT_TOKENS=true`) and `reasoning_effort` low or medium; the instruction and code fixes made during the trial stay. See model evaluation §4.7.md#47-gpt-6-sol-inside-the-agents) for what the trial measured. The rest of this section is kept as the record of the trial and as the method for measuring a future model.

From an earlier revision until the rollback, all six agents ran on **GPT-6-sol (`2026-09-22`, Global Standard)** instead of GPT-5.1 (`2025-11-13`) on the evidence of the model evaluation: deployments `gpt-6-sol-general` (five agents) and `gpt-6-sol-exam` (`tf-examination`). Every agent definition changed, so the deploy creates six new agent versions; a case started before the deploy keeps its pinned version. What was **not** carried over from GPT-5.1 (nothing in the demo needs it for GPT-6-sol): the per-agent `max_output_tokens` caps (now one provisional 36,000, and not sent while `TF_AGENT_SEND_MAX_OUTPUT_TOKENS=false`), and the `temperature` field (unset, the model's documented default). Kept because they are not model behaviour: `reasoning_effort` low or medium (GPT-6-sol supports `none`, `low`, `medium` (its default), `high`, `xhigh` and `max` on the Responses API, which the agents use), the pinned model version (`NoAutoUpgrade`), the stream deadline, the runaway volume bound, the 429 back-off and the per-deployment concurrency cap (defaults of 2, 600 s budget as deployed; they follow the capacity of the deployment, not the model, so re-check them after the run rather than guess).

What to expect: in the evaluation GPT-6-sol answered an examination in about 9 s at the 95th percentile against 21 s for the next model and wrote about a tenth of GPT-5.1's output tokens (376 against 3,744 per examination). If `output_tokens` in `agent_usage` is far higher than a few thousand for an examination, look at `reasoning_effort` in the line (it must be `medium` for examination, `low` for the rest) before anything else.

How to read the output tokens of a GPT-6-sol call (to measure the caps again): `output_tokens` in the `agent_usage` line is the Responses API `usage.output_tokens`; it **includes** the reasoning tokens, which are also given separately as `reasoning_tokens` (`usage.output_tokens_details.reasoning_tokens`) and are billed as output. A cap is a limit on `output_tokens`, so it must cover reasoning, tool-call arguments and the visible JSON together. With the flag `false` no call is cut at a cap, so the run measures what each agent needs. After the run, use the query above with `where status == "completed"` and read `p95_output`, `max_output` and the maximum of `reasoning_tokens` per agent. Rule used for the GPT-5.1 caps (A25): cap = the larger of 1.5 x the healthy maximum and 2 x the p99, rounded up to the next 1,000; Microsoft Learn advises reserving at least 25,000 tokens for reasoning and output while a workload is still unmeasured. Set the values in `AGENT_SETTINGS` of `src/agents/build/demo_profile.py` (one entry per agent), run `build.py`, `sync_agent_assets.py`, the tests, redeploy the agents and the workflow, and only then turn `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` back on. A call that stopped on a cap shows `status=incomplete` and `incomplete_reason=max_output_tokens`; exclude those lines from the measurement.


## SSL or connection errors toward Foundry or Entra

The operator machine sees intermittent `SSL: UNEXPECTED_EOF_WHILE_READING` and connection resets to `*.services.ai.azure.com` and Entra. The scripts retry them with a bounded backoff (4 retries at 2, 4, 8 and 16 seconds in the REST wrappers, 5 attempts in the agent deployment) and never relax TLS verification. A failure after the retries is a real failure. If errors persist, check TLS inspection or a proxy on the network, or run from another network.

On this operator network the Foundry front end refused most handshakes that offered the default OpenSSL key-exchange groups (15 to 19 of 20 failed) and none that offered only `X25519:P-256`. The operator-side Python clients therefore offer `X25519:P-256` by default (`TF_TLS_GROUPS`; the preflight prints it in `python:tls`, and `deploy_agents.py` prints a `{"tls": ...}` line). If the errors appear in a Python client, check that line first. On a network where the pin itself fails, `$env:TF_TLS_GROUPS = 'off'` restores the OpenSSL defaults; `az` and `azd` are not affected by either setting ([deviations O6](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7)).

## An agent answers 403 AgentIdentityDisabled (stale agents)

A Foundry account re-created under the same name after `azd down --purge` returns its old agents, whose Entra agent identity no longer exists. Every call then fails with 403 `AgentIdentityDisabled`. `Deploy-Agents.ps1` reads each stored agent's identity before it trusts a matching definition hash, deletes a stale agent with all its versions and creates it again, and runs one smoke call per agent.

```powershell
pwsh -File Demo/scripts/agents/Deploy-Agents.ps1 -EnvironmentName demo -Agents all
pwsh -File Demo/scripts/agents/Deploy-Agents.ps1 -EnvironmentName demo -VerifyOnly
```

If an agent still fails after the second run, the deploy fails, which is the intended stop. The `predown` hook deletes every demo agent before the account is purged so that the next estate starts clean.

## predeploy refuses to run, or every tool call answers 503

On a fresh estate every MCP API answers 503 and calls no backend until `postprovision` has created the six `tf-ks-<agent>` values and armed the generated policies. `predeploy` refuses to ship unless `APIM_POLICY_MODE` is `generated` and the `ops-runner` image exists.

```powershell
azd env get-value APIM_POLICY_MODE
azd env get-value APIM_KILLSWITCH_READY
azd hooks run postprovision
```

Never deploy the `bootstrap` policy over a healthy estate (a what-if that shows `generated` to `bootstrap` means a `tf-ks-*` value is missing or `APIM_KILLSWITCH_READY` was reset). Re-run `preprovision` to recompute the flag, and do not apply that change.

## azd deploy workflow fails

If the log shows "workflow: Done" and then "failed running post hooks", the code is deployed and a hook failed: re-run `postdeploy`, and do not republish the package. Otherwise use the fallback `Publish-WorkflowPackage.ps1 -EnvironmentName demo -Build` ([deploy runbook, step 5](deploy.md#step-5-provision-deploy-and-create-the-agents)). Never use `az functionapp deploy`; it returned 502 on Flex before creating a deployment record.

## Sign-in and gate signing problems

* `AADSTS50079` or a registration prompt at sign-in: the persona has no usable method (the tenant blocks the registration of security info, so none can be added). Sign in with the persona's **Temporary Access Pass** (*Use a Temporary Access Pass instead*); if it was lost or has expired, issue a new one with `New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <addr> -IssueTap -OnlyPersonas <short>` ([deploy runbook, step 6](deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass))
* `-IssueTap` stops with "must change": the tenant TAP policy needs the change it prints; re-run with `-AllowTapPolicyChange` (a tenant-level setting, restored at teardown), or make that change in the Entra admin centre
* `-IssueTap` says the token lacks a permission, or a Graph 403 on the policy, group or TAP: the deployment principal needs `UserAuthenticationMethod.ReadWrite.All`, `Policy.ReadWrite.AuthenticationMethod` and `Group.ReadWrite.All`: re-run `New-DeploymentPrincipal.ps1 -EnvironmentName skel` (the principal of this repository is `tf-demo-deployer-skel`, reused for `demo`) as the Global Administrator ([deploy runbook, step 2](deploy.md#step-2-create-the-deployment-identity-once)), wait a few minutes for the consent, then `az logout` and `azd auth logout` and sign the service principal in again
* `-IssueTap` says it needs `DEMO_AUTH_MODE=Spn`: the Azure CLI's delegated Graph token cannot reach authentication-method policies; run it in the service-principal window
* The TAP is refused at sign-in: it is expired, was replaced by a later `-IssueTap` run, or the persona is not in the tenant policy's target group (`tf-demo-personas`); run `-IssueTap` again
* The sign-in returns to the Temporary Access Pass prompt again and again after the pass was entered: the sign-in request carried `max_age=0` (Entra cannot satisfy it after the credential step). Current builds send a positive `max_age` (180 s) for a step-up and none for a first sign-in. In the workbench, redeploy it (`azd deploy workbench`); in the scenario runner, update the repository (`TF_STEPUP_MAX_AGE=off` sends `prompt=login` alone)
* The account does not sign in: it is disabled. Run `Set-EntraUserState.ps1 -EnvironmentName demo -Enable`
* `STALE_AUTH` when signing: the sign-in is older than 300 seconds. Sign the gate again so the step-up pop-up runs
* The runner reports a wrong account: the signed-in user's roles do not match the persona. Sign out and use the right user
* `invalid_scope` for a token request: the identity holds no app role on that application, by design (`appRoleAssignmentRequired`)
* A persona cannot reach a route: the workbench registry is default deny, and a 403 is the expected answer

## A kill-switch action reports KS_UNCONFIRMED

A named-value write is asynchronous. The workflow polls every 5 seconds for up to 90 seconds and journals `confirmed: true` only after a matching read-back. On a timeout it answers `KS_UNCONFIRMED`. A stop has already taken effect on the next step through the workflow flag. Retry the action and check the named value `tf-ks-<agent>` in API Management. A stop that ends `KS_UNCONFIRMED` is also a [split state](#a-stop-left-an-agent-stopped-in-the-workflow-only-split-state).

## A kill-switch action reports KS_WRITE_FAILED (APIM upgrade outage)

Signature (run 20261128T014056Z, WF-2 and WF-2b): `POST /api/agents/{agent}/stop` answers **502 `KS_WRITE_FAILED`**. The workflow's ARM write of the named value `tf-ks-<agent>` was refused, for example **409 `ManagementApiRequestFailed`** ("Failed to connect to management endpoint … Developer SKU … inherent downtime during underneath platform upgrades"). The API Management **Developer SKU has no SLA and is upgraded underneath from time to time** (four windows of 10 to 30 minutes in about 30 hours were seen). During a window the gateway also answers nothing, so tool calls fail with `tool_user_error` in the same minutes.

* Confirm it: the Azure portal's **Resource health** page of the APIM service (*Unavailable*, *Upgrading*, unplanned), or `az rest` on `.../providers/Microsoft.ResourceHealth/availabilityStatuses/current`. Check it just before a demonstration run
* What the platform does now: the workflow retries the write on 408, 409, 429 and 5xx (and on connection errors) with a bounded exponential back-off of 2, 4, 8, 16 and then 20 s, inside one 90 s budget for the whole stop or re-arm, and the confirmation poll tolerates read errors in the same way. A window shorter than about a minute is absorbed and the stop simply succeeds. The error codes now reach the operator as they are: `KS_WRITE_FAILED` and `KS_READ_FAILED` (502), `KS_NOT_CONFIGURED` (503), `KS_UNCONFIRMED` (504), no longer a flattened `UPSTREAM_ERROR`
* If the window is longer, the stop ends **`KS_WRITE_FAILED` in a split state** (next section). Wait for Resource health to say *Available*, then repeat the stop or re-arm the agent
* `KS_WRITE_FAILED` with *Available* APIM and a detail of `ARM answered 403`/`404`: the Function app's identity lost the `tf-killswitch-writer` role or the named value is missing (reprovision). Those answers are not retried
* `KS_NOT_CONFIGURED`: `TF_SUBSCRIPTION_ID`, `TF_APIM_NAME` or `TF_APIM_RG` is missing on the workflow app

## A stop left an agent stopped in the workflow only (split state)

The stop writes **layer 1** (`tf.agent_switch`, checked before every agent step) first and **layer 2** (the APIM named value) second. If the second write fails or is not confirmed, the platform **fails closed**: layer 1 stays stopped. A stop is a safety action, and reverting layer 1 would leave a stop that was requested sitting nowhere. The split state is reported, not hidden:

* the stop answers `KS_WRITE_FAILED` (502) or `KS_UNCONFIRMED` (504); the detail says that layer 1 is stopped and the gateway value was not written
* the journal entry `agent_stopped` has `confirmed: false`, `split: true` and the error code
* `GET /api/agents` (and the Agents page, as *workflow only: gateway not confirmed*) shows `state: stopped` with `split: true` until the next stop or re-arm rewrites it
* effect: the workflow parks any step of that agent in the manual queue (`AGENT_STOPPED`); the gateway still lets direct tool calls through

Clear it: **repeat the stop** once the gateway is reachable (it then confirms layer 2), or **re-arm** (head of trade operations; the re-arm writes the gateway value first, which is idempotent, then layer 1, so it works from a split state). A re-arm whose gateway write fails leaves the agent stopped on both layers, which is consistent. A failed or interrupted scenario run used to leave the examination agent stopped for the next run: the runner now registers its re-arm cleanup **before** it sends the stop. To see and clear it from the operator machine, use `agents-status` ([scenario-runner.md](scenario-runner.md#agent-switches-agents-status)).

## Seeding fails

* The run date is outside the calendar coverage (2026-08-31 to 2027-05-02): use `-RunDate` inside it
* Exit 6 with a module name: the `ops-runner` image lacks a generator library. Rebuild the image by re-running `postprovision`
* The job runs but the result is late: Log Analytics lags one to three minutes behind the job
* A reset or seed stopped part-way: run it again, every step is idempotent

## After a reset the old cases are gone from the lists

Reset deletes the runtime data of the demo, so earlier cases leave the workbench lists. The ledger tables `apr.approval_token` and `wf.journal` are never deleted (the database refuses it), and neither are the nonce stores. History stays in the ledgers, and new presentations get new references. This is by design.

Reset does not clear the Durable orchestrations of the deleted cases. Such an orphaned instance used to fail (`Failed` in the Durable Task Scheduler dashboard, a `KeyError` on its `wf.clock` or `wf.hold_clock` row) when its next clock came due. Since the orphan fix the clock writers recognise a case that no longer exists (no `wf.presentation` row), log a `clock_case_gone` warning (`presentation_ref`, `clock`) and write nothing, and the instance **Completes** with `phase_outcome: orphaned`, with no notice and no agent step. A clock row missing for a case that still exists is a real data defect and still fails. Find the orphans that ended this way with `AppTraces | where Message startswith "clock_case_gone"`.

## Teardown stops or leaves residue

* `InUseSubnetCannotBeDeleted` or a service association link: `postdown` retries the group delete every 60 seconds for up to 45 minutes, because the Container Apps environment delete alone takes about 26 minutes
* Foundry agent identities, blueprints or blueprint principals remain (for example after an aborted run): the scripts report them and do not delete them. `verify-teardown` lists them as warnings with object IDs and `adminSteps`. A Global Administrator or Agent ID Administrator removes them in the Entra admin center, or with `az rest --method DELETE` on the object and then the `deletedItems` purge. The deployment principal gets 403 on these objects by design (deviation 14)
* Entra objects remain: run `Remove-EntraObjects.ps1 -EnvironmentName demo` on its own, or add `-UseMarkerDiscovery` if the manifest was lost. It fails with a non-zero exit if anything remains
* A name clash on redeploy: purge the soft-deleted API Management, Key Vault, Log Analytics workspace or Cognitive Services account ([teardown guide](teardown.md)). The Foundry account name is salted per estate, so a purged account no longer blocks the next estate; `preprovision` stops instead if `FOUNDRY_NAME_SALT` was lost or changed while an account of the estate still exists: restore the old value (the account name ends with it), do not generate a new one
* The budget `budget-cs22demo-<env>` is still listed after the group is gone: it is a resource-group-scoped budget that survives the group delete; delete it as in [teardown step 2](teardown.md#step-2-verify). It costs nothing
* `rg-tfdemo-policyprobe` and the `tf-demo-deployer-<env>` principal remain: expected, they outlive every estate and go only at the [final cleanup](teardown.md#step-3-final-cleanup-of-the-demo-last)
* Subscription deployment records `cs22demo-acr-<env>` and `<env>-<n>` remain: metadata only, nothing to do
