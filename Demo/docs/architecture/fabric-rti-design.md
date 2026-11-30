---
description: Design (documents only) for the opt-in Microsoft Fabric Real-Time Intelligence overlay of the demo, covering three goals, lifecycle, security, cost and spend guards
author: azure-architect
ms.date: 2026-11-29
ms.topic: concept
---

# Demo: Fabric Real-Time Intelligence overlay (design)

| Field | Value |
|---|---|
| Status | **Design only.** No code, Bicep, hook script, Fabric item definition or KQL file is written in this cycle; every build step is in the future build backlog (§11). Authored under the **user override of the review panel verdict Stop**: every review panel condition attaches (architecture A1 to A15, security S1 to S19, cost C1 to C14 as revised in plan an earlier revision, cost round 2 K1 to K11). [ADR-008](../adr/ADR-008-fabric-rti-integration.md) stays **Proposed** |
| Owner | azure-architect |
| Inputs | research F1 to F9 and lanes L1 to L4; observability plan (called "obs" below); review panel captures architecture, security, cost, cost round 2 |
| Region and scope | the existing resource group `rg-cs22demo-<env>-sdc` in **swedencentral**; one new Fabric workspace in the sandbox tenant; deviation from HLD D19 (proposed deviation item 16) |
| Default | **off**. Master switch and every per-goal sub-switch default off (A14); with the master off, what-if shows no change and the publisher is never constructed |
| Markers | **[verify]** = a claim the research or this design could not confirm (lab item or build-time check); **[user]** = a project decision still needed; "Decided-by-user", "Accepted-from-review panel", "Open" = decision statuses of §1 |

> [!IMPORTANT]
> Demo posture, synthetic data only. The overlay is an observation surface. The SQL journal and the workbench remain the source of truth; nothing in Fabric decides, notifies a persona or replaces a control. The overlay is not validated, not compliant and not approved for production data.

## 0. Scope

In scope, exactly three goals (user direction, 2026-11-29):

1. **Goal 1, platform telemetry (conditional).** Diagnostic settings to Event Hubs to Eventstream to Eventhouse, a Real-Time dashboard and Activator rules. Reduced to no-cost export categories behind default-off sub-switches (§5).
2. **Goal 2, direct KQL.** A Real-Time dashboard and KQL queryset that read the existing Log Analytics workspace and Application Insights in place (§3).
3. **Goal 3, live workflow events.** The workflow app publishes an allow-listed envelope for every committed journal entry to its own Event Hubs namespace, read by an Eventstream into an Eventhouse (§4).

Out of scope: SQL mirroring, SQL change event streaming, any read of already-stored SQL data into Fabric (including backfill), Fabric as an agent tool, Fabric Copilot, changes to the runbooks, requirements or HLD (listed in §11 only).

Build order (D12, Accepted-from-review panel): Goal 2 on an F2 candidate, then Goal 3 on F4 (or F2 if the lab holds), then Goal 1 only if R1 and R2 allow it. Each goal has its own sub-switch.

## 1. Decision and lab-item register

### 1.1 Decisions D6 to D22

| # | Decision | Status | Position in this design | Section |
|---|---|---|---|---|
| D6 | Teardown residue for Fabric | Accepted-from-review panel | labelled residue: soft-deleted workspace and workspace-identity service principal reported with `adminSteps`; three-state workspace check; `fabric-capacity-absent` hard FAIL; per-estate salt; residue growth stated; `deprovisionIdentity` tried first **[verify]** | §6.5, §6.6 |
| D7 | Diagnostic export and keys | **Decided-by-user** | Branch A keyless if R1 is positive; Branch B (labelled SAS rule on a diagnostics-only namespace, all of S8, proposed deviation item 17) if R1 is negative and policy allows local auth; Branch C (Goal 1 not built) otherwise. Goal 3 keyless in every branch (S7). The security lens preferred C on a negative R1; the user chose B | §5.3 |
| D8 | Capacity size and window | Accepted-from-review panel | F4 planning value, F2 measured in the lab; SKU per build step (C13); capacity life follows the estate (A11); 24-hour maximum continuous run (B2) | §6.3, §8 |
| D9 | Budget | **Decided-by-user** (supersedes "about USD 350" of plan an earlier revision) | standing budget **USD 500, or higher if needed**. The envelope is stated as a calendar month with the worst admissible configuration (K1) and is **not** claimed to fit before the lab measures it (K10); open item E-1 | §8.3, §8a.4 |
| D10 | Fabric viewer visibility | Accepted-from-review panel | every Fabric surface operator-only; no persona, group or Viewer role; totals-tier is a ceiling for a future decision only | §7.3 |
| D11 | Goal 3 coupling | Accepted-from-review panel | best-effort after commit; no outbox; no SQL poll or timer | §4.2 |
| D12 | Build order and gating | Accepted-from-review panel | Goal 2, then Goal 3, then Goal 1 conditional; "Goal 2 is near-free" is withdrawn (A15) | §0, §8.4 |
| D13 | Event Hubs shape | Accepted-from-review panel | Branch A: one namespace, two hubs, local auth off; Branch B: separate diagnostics namespace; Basic unless refused; Capture off; effective-policy read after create | §5.4 |
| D14 | Deviation numbering | Accepted-from-review panel | proposed item 16 (operational surface with per-case data beyond the reporting role of HLD D19; cross-references deviation 3), item 14 extended, O12, conditional item 17. Items 16 and 17 are numbered now but enter the register table only when built, because `test_build_and_locks.py` binds the register to the fifteen workbench labels | §7.5 |
| D15 | Tenant settings and provider | Accepted-from-review panel | manual one-time prerequisite by a Fabric administrator, scoped to an SPN-only group; read-only check in `preprovision` that fails closed for the Fabric steps; provider registration automated and retained | §6.2, §7.4 |
| D16 | Actor in events | Accepted-from-review panel | `actor_kind` only; no persona role, `oid` or hash | §4.5 |
| D17 | Schematic and lab | Accepted-from-review panel | Mermaid-only schematic 06; one user-run lab, USD 5 cap | §10 |
| D18 | ADR packaging | Accepted-from-review panel | one ADR-008, Proposed | [ADR-008](../adr/ADR-008-fabric-rti-integration.md) |
| D19 | Dead-man-switch mechanism and price | **Open** | design default: Logic App (Consumption) recurrence every 30 minutes, window-aware, least-privilege custom role, failure and heartbeat alerts (K4); alternative Azure Automation; price **[verify]** | §8a.2 |
| D20 | Goal 1 export option | **Open** | design default: restrict to "Costs to export: No" categories (flags read 2026-11-29, §5.1); billable add-on behind a second default-off sub-switch | §5.1, §8a.3 |
| D21 | Overage API version and GA-only fallback | **Open** | pin `2026-09-01-preview` (overage required there) with `state = Disabled` set explicitly (K6); GA-only fallback is an accepted risk citing the B2 controls as designed | §8a.1 |
| D22 | Overlay alert and the USD 300 threshold | **Open** | proposed: a USD 60 budget filtered on `component=fabric-rti` and an extra actual-spend alert at 60 % (USD 300) of the USD 500 standing budget; if dropped, ADR-008 records that the standing budget is the only alert (K9) | §8a.4 |

### 1.2 Research open items R1 to R6

| Item | Question | Disposition | Section |
|---|---|---|---|
| R1 | Does diagnostic export work to a namespace with `disableLocalAuth = true` (with and without firewall and trusted services)? | **[verify]** lab L-01, L-02; three branches designed so the design does not depend on the answer | §5.3, §10 |
| R2 | Can Activator rules be created unattended by the service principal (Reflex definition)? | **[verify]** lab L-04; fallback: Azure Monitor alert rules for the Azure-side alerts, Activator only for Goal 3 | §5.6, §6.3 |
| R3 | Soft-deleted workspace retention, billing, purge; workspace-identity residue | resolved by design (salted name, ordered hard delete, three-state check, `adminSteps`) plus **[verify]** retention minimum and REST versus portal purge (L-05) | §6.5, §6.6 |
| R4 | Certificate SPN token for the Fabric API; capacity admin format | **[verify]** lab L-03; fallback: separate operator script outside the azd hook chain (A8) | §6.2, §6.7 |
| R5 | `Microsoft.Fabric` NotRegistered; quota | resolved by design: `preprovision` registers it (idempotent) and runs a read-only quota check **[verify API]**; registration is retained metadata | §6.2 |
| R6 | ARM outputs at 64 of 64 | resolved by design: zero new outputs; names discovered by tag | §9 |

### 1.3 Observability plan open questions (obs §13)

| # | Question | Answer in this design |
|---|---|---|
| OQ-1 | Is `presentation_ref` re-registered after Reset-Demo? | accept the `incarnation` derivation in KQL (obs §6.2); no estate epoch in the envelope this cycle (code change). Whether refs are reused stays **[verify]** at build |
| OQ-2 | Clear the Eventhouse on Reset-Demo? | yes, as an operator step labelled "observation hygiene" (`.clear table WorkflowEvents data`, **[verify]** permission); backlog item B-H9 |
| OQ-3 | Drop `outcome` and `decision` for G2 as well? | yes (stricter than S5; no KPI needs them; G2 can carry `refer_to_HSA`) |
| OQ-4 | Screening agent step events operator-only, outcome fields dropped? | yes, confirmed as the intent of S5 |
| OQ-5 | `AWAITING_HSA_RULING`, `CLOSED_NO_RELEASE` screening-adjacent? | yes; operator-only, masked in any totals variant |
| OQ-6 | No stop or re-arm visible in Fabric? | accepted: the `SYS-KILLSWITCH` chain is excluded (A1); a stop is visible as APIM 403 (tile G2-01) and in the workbench. No separate hub is proposed |
| OQ-7 | `contextvars` scope on `Db.tx()` versus a cursor proxy | `contextvars` scope (changes no call site); behaviour under the Functions Python worker thread pool **[verify]** |
| OQ-8 | One-day raw Goal 1 landing table with caller address and URL? | accepted: operator-only, retention and cache 1 day, OneLake availability off, never charted; cheaper than an Eventstream processing node |
| OQ-9 | `retry_total = 1` instead of the SDK default 3 | accepted (A3: a slow send must not back up the queue) |
| OQ-10 | (for `privacy`) `presentation_ref` plus timing visible to an operator who is a workspace member | carried as open item P-1 for the `privacy` role; the operator already sees the same references in the workbench and in Log Analytics |

Obs plan threshold note: obs §6.1 proposes "FAIL above 6 GB, alert above 9 GB" for the Eventhouse hot cache; an alert above the FAIL line never fires first. This design sets **warn at 3 GB, FAIL at 6 GB** (K3, §8a.4).

## 2. Overview and data flows

![Fabric RTI data flows](../schematics/06-fabric-rti-flows.mermaid.svg)

Source: [06-fabric-rti-flows.mmd](../schematics/06-fabric-rti-flows.mmd).

| Flow | Path | Identity | Latency | Default |
|---|---|---|---|---|
| Goal 2 | Real-Time dashboard or KQL queryset → Azure Monitor data source → Log Analytics and Application Insights query endpoints (`ade.loganalytics.io`, `ade.applicationinsights.io`) | the viewer or a stored author identity **[verify]** (L-07); operator-only either way | about 10 s (agents) and 3 to 10 min (resource logs) plus query time | off (`fabricGoal2`) |
| Goal 3 | `EventRecorder.record` (inside the caller's SQL transaction, unchanged) → per-transaction buffer → after commit → publisher thread → Event Hubs hub `evh-workflow-events` (local auth off) → Eventstream (workspace identity) → Eventhouse `WorkflowEvents` → dashboard and Activator | `id-workflow` Data Sender at hub scope; workspace identity Data Receiver at hub scope | seconds **[verify]** (L-10 measures `ingestion_time() - occurred_at`) | off (`fabricGoal3`) |
| Goal 1 | diagnostic setting `diag-to-fabric` on APIM (`GatewayLogs`) and optionally the Function app (`FunctionAppLogs`) → hub `evh-diag` → Eventstream → Eventhouse `DiagRaw` → update policy → `ApimGatewayLogs`, `FunctionAppLogs_x` → dashboard and Activator | Azure Monitor (keyless in Branch A; SAS rule in Branch B); workspace identity Data Receiver | 3 to 10 min | off (`fabricGoal1Apim`, `fabricGoal1FunctionLogs`; billable add-on `fabricGoal1BillableAddOn`) |
| Guard | Logic App recurrence → ARM GET capacity → ARM POST suspend when outside the declared window or past 24 h | Logic App system-assigned identity, custom role `tf-fabric-suspender` at capacity scope | at most 45 min after window end | deployed whenever the capacity exists |

Fabric items are not ARM resources. Only the capacity, the Event Hubs namespaces, the diagnostic settings, the role assignments and the guard are in Bicep; the workspace and its items are created and removed by the azd hooks (§6).

## 3. Goal 2: direct KQL over Log Analytics and Application Insights

### 3.1 Design

* Items: one KQL queryset and one Real-Time dashboard page set ("Platform"), each with an **Azure Monitor** data source for the workspace `log-cs22demo-<env>-<tok>` and the component `appi-cs22demo-<env>` (research F5; queryset form `cluster('https://ade.loganalytics.io/subscriptions/<sub>/resourcegroups/<rg>/providers/microsoft.operationalinsights/workspaces/<ws>').database('<ws>')`).
* Tiles: obs §7.2 tiles **G2-01 to G2-07** (APIM refusals and throttles, `ops-runner` job failures, Foundry step failures without message text, Foundry platform errors, agent token usage, publisher health, Log Analytics daily-cap freshness banner). The KQL lives in the observability plan and is not repeated here.
* Retrieval only: no ingestion, no copy, **no Activator** (Activator does not run on Log Analytics, research F5). Goal 2 alone cannot alert; the alerting default for Azure-side signals is the Azure Monitor alert rules of §5.6.
* **Not near-free (A15).** A dashboard or queryset needs a running capacity. Goal 2 costs capacity hours and is sized as an **F2 candidate** (C13, §8.4).
* Dashboard auto-refresh **off by default**; the operator may set a manual 1-minute refresh in a live segment; platform minimum **[verify]** (C11).
* Every Goal 2 page carries tile G2-07: when the 1 GB per day Log Analytics cap is hit, a banner states that G2-01 to G2-06 are incomplete after that time (C9).

### 3.2 Identity, roles and network

* **Operator-only (S1, D10).** Goal 2 surfaces are visible to the workspace members of §7.2 only (deployer and operator). No `Log Analytics Reader` or any other role is granted to a non-operator; "operator-only query access" ([security-posture §1](security-posture.md)) is unchanged.
* The deployer and the operator already hold Owner and can query. Whether the Azure Monitor data source runs as the **viewer** or as a **stored author identity** is undocumented: lab **L-07** answers it. If it runs as the author, any workspace member inherits operator data, which is acceptable only because the member list is operator-only (§7.2); no other member may be added without re-deciding D10.
* Precondition: `publicNetworkAccessForQuery: Enabled` on the workspace and Application Insights (already true, resource-table rows 2 and 3). Private Link or IP restrictions would break the path (research F5); any future change there is a stop for Goal 2.
* Limits stated to the operator: default timeout 3 minutes (maximum 10), about 500,000 rows or 64 MB per result, single tenant, up to 100 workspaces per query.

### 3.3 Options

| Option | Disposition |
|---|---|
| 2a Real-Time dashboard and KQL queryset with Azure Monitor data source | **recommended**, first build step |
| 2b Eventhouse cross-service query to `ade.loganalytics.io` inside a KQL database | deferred **[verify]** (undocumented for Fabric KQL databases; no Activator on external clusters) |
| 2c Ingest Log Analytics into Eventhouse | rejected: duplicate of Goal 1 by another route; no documented connector |

## 4. Goal 3: live workflow events after commit

### 4.1 Publish path

* Own Event Hubs namespace `evhns-cs22demo-<env>-<tok>` (resource-table row 35), **`disableLocalAuth = true` in every branch** (S7), hub `evh-workflow-events` (row 36), consumer group `$Default` only.
* `id-workflow` holds **Azure Event Hubs Data Sender at hub scope** (S9), assigned in Bicep by role definition ID. The Fabric workspace identity holds **Azure Event Hubs Data Receiver at hub scope**, assigned by the `postprovision` hook (§6.3), because the identity exists only after the workspace. No workload or Fabric identity holds Owner, Contributor or Data Owner on a namespace.
* Eventstream source: Azure Event Hubs, "Extended" features with **workspace identity** authentication (research F4); destination: the Eventhouse KQL database, direct ingestion to the typed table `WorkflowEvents` with mapping `WorkflowEventsV1` (obs §6.2).
* **Rejected, explicitly (S7): "3a-SAS"** (Eventstream reading with a shared access key that a hook reads). If the workspace identity cannot be provisioned unattended, Goal 3 is not built; it does not fall back to a key.
* Other rejected or deferred options: 3b transactional outbox plus relay (a relay polls SQL, breaks review condition and nears the out-of-scope SQL read); 3c Eventstream custom endpoint with SAS (secret in the app); 3d custom endpoint with Entra (managed identity as caller undocumented, deferred **[verify]**); 3e Application Insights custom events (not Fabric streaming; baseline only).

### 4.2 After-commit coupling (A2, D11, K1)

`EventRecorder.record` keeps its signature, its `None` return and its contract: it inserts into `wf.workflow_event` and appends to `wf.journal` with the caller's cursor, and the caller's `Db.tx()` commits. The future build adds:

1. `Db.tx()` creates a **transaction scope** and binds it in a `contextvars.ContextVar` for the duration of the `with` block (pyodbc cursors cannot carry attributes; obs F-6).
2. `record` already receives the `JournalEntry` from `JournalWriter.append` (with `seq` and `at`); it passes `(entry, caught_up, foundry_run_id, a read-only snapshot of detail, a locally derived actor_kind)` to the scope's pending list **only if a scope is bound**.
3. **No bound scope means no publish** (scripts, workbench reads, unit tests).
4. After the `with` block commits, `Db.tx()` hands the pending list to `publisher.submit()`. On rollback or any exception the list is discarded: no phantom event.
5. The publisher never reads SQL, never runs inside the transaction and never polls (K1). A regression test enforces it (backlog B-W5).

Durable constraint: `record` is called from activities and HTTP functions, never from orchestrator code (research F6), so the no-I/O rule of orchestrators holds. The Durable Task Scheduler interplay is a research gap **[verify]**.

### 4.3 Publisher isolation (A3, A4, A6)

| Item | Value |
|---|---|
| Sender | one `EventHubProducerClient` per process (`azure-eventhub`, `ManagedIdentityCredential(client_id=<id-workflow client ID>)`) on **one background thread**; the 16 worker threads (`PYTHON_THREADPOOL_THREAD_COUNT`) never touch it (the client is not thread-safe) |
| Queue | bounded, 1,000 envelopes, `put_nowait`, **drop on full** (counted) |
| Batch | 100 envelopes or 1 s, whichever first |
| Send timeout | 5 s per batch; `retry_total = 1` on the sender thread |
| Circuit breaker | open after 5 consecutive failed sends; half-open probe after 60 s; while open, `submit()` drops and counts |
| Added latency on request and activity path | target about 0 ms; budget **p95 at most 1 ms, p99 at most 5 ms** per `submit()` (allow-list plus `put_nowait`), measured by `workflow.live_events.enqueue.duration` |
| Transport (A6) | **AMQP over WebSocket on port 443**, pinned; port 5671 only if lab L-09 proves that the `snet-func` NSG and default outbound access allow it |
| Shutdown | drain at most 2 s, then discard (shows as a tail loss) |
| Kill switch (A4) | the kill-switch path neither imports nor waits on the publisher; `SYS-` chains are dropped before the queue; [ADR-002](../adr/ADR-002-kill-switch-writer.md) is unchanged |
| Publisher kill switch | app setting `TF_LIVE_EVENTS_ENABLED` (default `false`); off = no client, `submit()` is a no-op. A Fabric or Event Hubs outage never changes a response, a journal entry or a transaction |

The settings are contracts in [interfaces §14](interfaces.md#14-configuration-keys-environment-variables).

### 4.4 Idempotency, gaps and failure modes (A1)

* Idempotency key `event_key = "{presentation_ref}:{seq}"`. Delivery is at-least-once; KQL deduplicates on `(presentation_ref, seq, occurred_at)` and derives an `incarnation` from `seq = 1` (obs §6.2, OQ-1).
* **Every journal entry is published**, all 18 `EVENT_TYPES`, as a minimal envelope when nothing is allow-listed (A1). A `seq` gap therefore always means **a lost envelope**, never a filtered type. The `SYS-KILLSWITCH` chain (and any `SYS-` reference) is excluded by rule and ignored by the gap function `StreamGaps()`.
* Stated limits: a lost tail event is invisible until a later event of the same case; switching the publisher on mid-case shows labelled gaps (no backfill); a pause longer than the Basic one-day retention **[verify]** shows as expected gaps.

| Failure | Effect on the workflow | Visible as |
|---|---|---|
| Event Hubs unreachable, auth error, throttling | none; batch fails, breaker opens after 5 | `live_events_send_failed`, breaker gauge, tile G2-06 |
| Queue full | none; envelope dropped | `dropped{queue_full}`, `seq` gap |
| Process exit between commit and send | none | tail loss or gap |
| Capacity paused | none; envelopes wait in the hub up to its retention | lag on G3-00; gaps if beyond retention |
| Eventstream inactive after resume | none | stale G3-00 until resumed (§6.4) |

### 4.5 Envelope and allow-list (S3, S4, S6, S11, S12)

The contract is [interfaces §16a](interfaces.md#16a-fabric-live-event-envelope-and-allow-list-new), copied from obs §2 and §3: versioned flat envelope (`schema_version`, `event_key`, `presentation_ref`, `seq`, `event_type`, `occurred_at`, `emitted_at`, `env`, `caught_up`, `foundry_run_id`, `actor_kind`, `attrs`), an explicit entry for each of the 18 types, value validators, the named exclusions of S3, `gate_decided` carrying `gate_id` (S4), and `actor_kind` only (S6). The allow-list is enforced **at the publisher**, not in KQL; an unlisted key is dropped and an unlisted type is not published. The publisher logs only through `tfdemo_common.redact` (counts, status, at DEBUG a case reference); it never logs the envelope, `detail`, a connection string or a token (S11).

### 4.6 Files a future build touches (not changed here)

`Demo/src/workflow/tf_workflow/services/events.py` (`EventRecorder.record`), the workflow `Db.tx()` implementation, a new publisher module under `Demo/src/workflow/`, `Demo/src/workflow/requirements.txt` (hash-locked; `azure-eventhub` added, lock regenerated, dependency audit re-run), `Demo/infra/**` (Function app settings, rows 34 to 47), and tests (§11).

## 5. Goal 1: platform telemetry (reduced, conditional)

### 5.1 Categories and dated export flags (B3, K7)

Flags read on **2026-11-29** from the Microsoft Learn "Supported log categories" pages. Billing for the remaining types activated on 15 June 2026 (research F4), so every flag is re-read at build time and recorded with its date.

| Resource | Category | "Costs to export" (page date) | Goal 1 |
|---|---|---|---|
| APIM `apim-cs22demo-<env>-<tok>` | `GatewayLogs` | **No** (Microsoft.ApiManagement/service page, 2026-08-21) | sub-switch `fabricGoal1Apim`, default off |
| Function app `func-cs22demo-wf-<env>-<tok>` | `FunctionAppLogs` | **No** (Microsoft.Web/sites page) | sub-switch `fabricGoal1FunctionLogs`, default off (optional; its volume is the unmeasured driver) |
| Container Apps environment | `ContainerAppConsoleLogs` | **Yes** (Microsoft.App/managedEnvironments page) | excluded; billable add-on only |
| Container Apps environment | `ContainerAppSystemLogs` | Yes (research L3; not re-read in this cycle **[verify]**) | excluded; billable add-on only |

The billable add-on (`fabricGoal1BillableAddOn`, default off) may be switched on only when (i) the per-byte export rate for the category and destination is captured with its date **[verify]**, (ii) GB per day and events per day are measured over a warm window (obs §10.3), and (iii) the priced figure is added to the envelope of §8.3. Without the add-on there is no Eventhouse `ops-runner` job-failure tile; the job-failure alert is Azure Monitor alert rule AM-02 (§5.6).

### 5.2 Enable gate (C9, K7)

Before any Goal 1 sub-switch is turned on, a dated record exists with the flag of each category, the measured GB per day and rows per day in Log Analytics (obs §10.3 query), the Event Hubs ingress line (USD 0.028 per million events, K7) and the ceiling: **0.2 GB per day** for all exported categories together (20 % of the 1 GB Log Analytics cap, which does not bound the export path). The obs estimate is under 0.1 GB per day at stress; `FunctionAppLogs` verbosity is the unknown.

### 5.3 Branches (R1, D7, A5)

| Branch | Condition | Shape | Keys |
|---|---|---|---|
| **A** | R1 positive: export works with `disableLocalAuth = true` | one namespace (row 35) with a second hub `evh-diag` (row 38); diagnostic setting references the namespace's Azure-managed path **[verify]** the exact property (the ARM schema documents only `eventHubAuthorizationRuleId`) | none; no deviation |
| **B** (user-accepted, D7) | R1 negative **and** the effective-policy read allows local auth on a new namespace | separate **diagnostics-only** namespace `evhns-cs22demo-diag-<env>-<tok>` (row 37) with local auth on, hub `evh-diag` (row 38), one authorization rule `diag-export` (row 39) with the narrowest rights the diagnostic setting accepts (Manage, Send, Listen documented) **[verify]** | one SAS rule, used only by Azure Monitor |
| **C** | R2 negative, or policy forces local auth off (Branch B impossible), or the user withdraws Goal 1 | Goal 1 not built | none |

**Branch B guardrails (S8, all mandatory):** the diagnostics namespace holds only diagnostic hubs; only Azure Monitor uses the rule (Bicep passes the rule's **resource ID**, never a key); Eventstream reads with the workspace identity, not with the rule; no script, hook, output, log, evidence file or document lists or prints a key or connection string; accepted-risk row in [security-posture §4](security-posture.md#4-demo-acceptable-risks-accepted-and-labelled) and proposed deviation item 17; the namespace is deleted with the resource group. Goal 3's namespace keeps local auth off.

**Effective-policy read (A5).** `postprovision` reads `publicNetworkAccess` and `disableLocalAuth` of every namespace after create, as ADR-006 does for the other services, and records the branch. If tenant governance forces a namespace **private**: Eventstream needs a managed private endpoint (approval required) and the Function app needs a private endpoint for the namespace in `snet-pe`; this is a **stop for user input**, not an automatic change. If tenant governance forces **local auth off**: Branch B is impossible and Branch C stands. A difference from the designed values is reported, never silently accepted.

### 5.4 Namespace shape and tier (D13, C8, C1, S10)

* **Basic** (1 throughput unit, 1 consumer group, 1-day retention, no Capture, no firewall or private link) unless the diagnostic setting refuses Basic **[verify]** (L-12); Standard adds about USD 10.80 per month per namespace (720 h) and is recorded in the envelope (§8.3).
* **Capture disabled** on every namespace (about USD 72 per month each if on).
* Tags on every namespace and the capacity: `workload=cs22-demo` (the budget filter), `component=fabric-rti`, `fabric-role=<capacity|events|diag|guard>`; confirmed by a read-only preflight in `postprovision` (C1).
* Public network access stays **Enabled** with **Entra-only** authentication on the events namespace (TLS 1.2 minimum assumed **[verify]**): a security-posture §1 endpoint row plus an accepted-risk row while private access is deferred (S10).
* Basic plus `disableLocalAuth = true` and the single-consumer-group fit (Eventstream as the only reader) are **[verify]** (L-12, L-13).
* Region swedencentral (a diagnostic setting needs a hub in the monitored resource's region). Diagnostic-setting limit: five per resource; the demo uses `diag-to-log` and the policy-added `setByPolicy-TenantGovernance` (known-noise N03), so `diag-to-fabric` is the third. Interaction with the policy's `existenceCondition` **[verify]**.

### 5.5 Eventhouse landing

`DiagRaw` (raw `{"records": [...]}`, retention and cache 1 day) and update policies into `ApimGatewayLogs` and `FunctionAppLogs_x` (retention 14 days, cache 3 days), with the projection allow-list of obs §6.3 (caller IP, URLs, user IDs, trace records and message text dropped). Eventhouse update policy preferred over an Eventstream Expand operator (no processing node). Property names under `properties.*` are **[verify]** against a captured record (L-14).

### 5.6 Alerts (R2, S17)

| Rule | Source | Default path |
|---|---|---|
| ACT-01 `breach_fired`, ACT-02 `escalation_fired`, ACT-03 stream gap | Eventhouse (Goal 3) | Activator, if R2 holds |
| ACT-04 APIM 401/403 burst | Eventhouse `ApimGatewayLogs` | Activator, only with `fabricGoal1Apim` on |
| AM-01 APIM 401/403 burst | Log Analytics `ApiManagementGatewayLogs` | **Azure Monitor scheduled query rule** (research option 1d), default for Azure-side alerts |
| AM-02 `ops-runner` job failure | Log Analytics `ContainerAppSystemLogs` **[verify]** columns | **Azure Monitor scheduled query rule** |
| AM-03 daily cap reached, AM-04 publisher breaker open | Log Analytics | optional |

Recipient: the operator only, through the action group of row 46 (`notifyEmail`); templates carry allow-listed fields only; every Activator message ends "Observation only; the workbench and ACS notices remain authoritative. This is not a compliance notification." Known noise: a declared kill-switch exercise trips ACT-04 and AM-01 (403 by design). Activator rule syntax, unattended creation (R2) and Teams versus e-mail delivery are **[verify]**.

### 5.7 Rejected options

* 1a Full set on all six existing settings: six settings, billable categories, larger surface; exceeds the alert need.
* 1c Real-Time hub "Azure Diagnostics" wizard: creates a namespace, setting and Eventstream outside Bicep and the teardown snapshot.
* 2c Ingest Log Analytics into Eventhouse: Goal 1 by another route.

Goal 1 duplicates Goal 2's data with a standing namespace and possibly a key; it earns its place only through Activator.

## 6. Capacity, workspace and item lifecycle

### 6.1 What exists where

| Object | Created by | Removed by | Residue |
|---|---|---|---|
| Fabric capacity (row 34) | Bicep (`azd provision`) | `azd down` with the group | none expected; `fabric-capacity-absent` is a hard FAIL |
| Event Hubs namespaces, hubs, SAS rule (rows 35 to 39) | Bicep | `azd down` | none documented; Event Hubs soft delete **[verify]** |
| Diagnostic settings `diag-to-fabric` (row 40) | Bicep | with their parent resources | none |
| Guard: Logic App, custom role, action group, alert rules (rows 41 to 46) | Bicep | `azd down`; the **custom role definition** by ID in `postdown` (K11) | none after `postdown` |
| Overlay budget (row 47, D22) | Bicep | `postdown` by ID (survives the group delete, like item 15) | none after `postdown` |
| Fabric workspace, items, workspace identity | `postprovision` hook (REST) | `predown` hook (REST, `hardDelete=true`) | soft-deleted workspace; workspace-identity service principal until purge |
| Hub-scope Data Receiver assignment of the workspace identity | `postprovision` hook (ARM) | with the hub | `verify-teardown` asserts none is left (S13) |
| `Microsoft.Fabric` provider registration | `preprovision` | never | retained metadata (informational) |
| Fabric tenant settings and the SPN-only group | Fabric administrator, once (D15) | administrator at `Remove-DeploymentPrincipal.ps1` | retained prerequisite with `adminSteps` |

### 6.2 `preprovision` (only when `FABRIC_RTI=true`)

* **F-PRE-1** register `Microsoft.Fabric` (and confirm `Microsoft.EventHub`, `Microsoft.Logic`) idempotently, poll until `Registered`.
* **F-PRE-2** read-only quota and usages check for Fabric capacity in swedencentral **[verify]** the API.
* **F-PRE-3** `FABRIC_NAME_SALT` generated if absent (six `[a-z0-9]`), refused if it would change under a live workspace (precedent `FOUNDRY_NAME_SALT`, deviation O3).
* **F-PRE-4** tenant settings read-only check, **fail closed for the Fabric steps** (S14, S15, C12): "Service principals can call Fabric public APIs" and "Service principals can create workspaces, connections, and deployment pipelines" scoped to the SPN-only security group (never the whole organisation); Copilot in Fabric **off**; cross-geo processing and storage **off**. If a setting is organisation-wide, on when it must be off, or unreadable, the Fabric steps are skipped with a warning and the base estate continues (A7). Reading the settings needs either the Fabric read-only admin API setting for the same group or an interactive Fabric administrator **[verify]**; the service principal gets **no** Fabric Administrator role.
* **F-PRE-5** record the capacity state before provision (for A11).

### 6.3 `postprovision` (after the base steps 0 to 8; each Fabric step is a warning on failure, never a stop, A7)

1. **F-POST-1** discover the overlay resources by tag (`component=fabric-rti`, `fabric-role`), read effective `publicNetworkAccess`, `disableLocalAuth` and tags; record the Goal 1 branch (A5, C1).
2. **F-POST-2** if the capacity state recorded by F-PRE-5 was `Paused` and no window is declared, suspend it again (A11; lab L-11 proves whether a provision resumes it).
3. **F-POST-3** Fabric token for `https://api.fabric.microsoft.com/.default` as the deployer (certificate SPN) **[verify]** (R4). If no token: skip the Fabric steps with a warning that names the operator script `Invoke-FabricSetup.ps1` (A8, §6.7).
4. **F-POST-4** workspace: look up by recorded ID (`FABRIC_WORKSPACE_ID`), else by salted name `ws-cs22demo-<env>-<fsalt>`; create only if absent; assign to the capacity. Re-runs create no duplicate.
5. **F-POST-5** workspace roles: the deployer is Admin by creation; add the operator as **Contributor** (in interactive mode the operator is the deployer); no other principal (S2).
6. **F-POST-6** workspace identity: provision it; record its service principal object ID.
7. **F-POST-7** ARM role assignment: workspace identity **Data Receiver** at `evh-workflow-events` (Goal 3) and `evh-diag` (Goal 1), hub scope only (S9).
8. **F-POST-8** items by switch, each looked up by recorded ID or name before create: Goal 2: KQL queryset and dashboard page set "Platform" with Azure Monitor data sources; Goal 3: Eventhouse (minimum capacity at the lowest option **[verify]**), KQL database (`parentEventhouseItemId`), tables, mappings, functions and policies (obs §6.1, §6.2: retention 30 d, cache 7 d, recoverability off, **OneLake availability off**, set at database and table level), Eventstream (source hub with workspace identity, destination `WorkflowEvents`), dashboard pages "Live" (tiles G3-00 to G3-10), Reflex with ACT-01 to ACT-03 if R2 holds; Goal 1: Eventstream source `evh-diag`, `DiagRaw`, update policies, ACT-04.
9. **F-POST-9** post-create check: read retention, cache, OneLake availability and hot-cache size (obs T-19, T-20); a mismatch is a FAIL of `verify` for the overlay.
10. **F-POST-10** record IDs in `.azure/<env>/fabric-items.json` and `FABRIC_WORKSPACE_ID`; then **suspend the capacity unless a window is declared** (§8a.2).

All Fabric REST output passes through `Hide-Secrets` (S18). No bearer or refresh token is written to azd values, the snapshot, transcripts or evidence files.

### 6.4 Window routine (the `warm-up.ps1` analogue)

* `Start-FabricWindow -Hours <n>` (n at most 24): ARM GET state; resume; set `FABRIC_WINDOW_START` and `FABRIC_WINDOW_END` (azd values, also the capacity tag `fabric-window-end` declared in Bicep from the same value, so a later provision causes no drift); append an entry to the window ledger `.azure/<env>/fabric-window-ledger.json`; resume an inactive Eventstream through its API **[verify]** (L-10).
* `Stop-FabricWindow`: suspend; close the ledger entry with the measured hours.
* A paused capacity makes dashboards and Eventstreams unavailable; inactive streams need a manual resume. Eventhouse, Activator and dashboard behaviour while paused is undocumented **[verify]** (L-10). Envelopes wait in the hub up to its retention.

### 6.5 `predown`, `azd down`, `postdown`

`predown` (failure is a warning, never a stop; item-0 rule):

1. **F-DOWN-1** if the capacity is `Paused`, resume it (A10), unless lab L-15 proved that the hard delete works while paused.
2. **F-DOWN-2** call `deprovisionIdentity` on the workspace **[verify]** (A12, S13).
3. **F-DOWN-3** delete items with `hardDelete=true`: Reflex, dashboards, queryset, Eventstreams, KQL database, Eventhouse.
4. **F-DOWN-4** delete the workspace (REST; a soft delete, retained 7 days by default).
5. **F-DOWN-5** snapshot: workspace ID, workspace-identity service principal object ID, custom role definition ID, overlay budget ID.
6. **F-DOWN-6** suspend the capacity so it does not bill during the group delete.

Order: items, workspace, then the capacity through ARM **[verify]** (research F3, an inference). `azd down` then deletes the capacity, namespaces, guard and alert rules with the group. `postdown`: delete the overlay budget by ID (step 0, before the group delete, like item 15), delete the custom role definition `tf-fabric-suspender (cs22demo-<env>)` by ID (K11), clear `FABRIC_NAME_SALT`, `FABRIC_WORKSPACE_ID`, `FABRIC_WINDOW_*`.

### 6.6 `verify-teardown` rows and residue

New rows under item 9 (the earlier revision convention of `budget-absent`; the twelve numbered items stay):

| Row ID | Pass | Warn | Fail |
|---|---|---|---|
| `fabric-capacity-absent` | capacity absent | never | **present (hard FAIL, C4)** |
| `fabric-workspace-absent` | workspace absent from the tenant | soft-deleted: `warn` plus `adminSteps` (tenant administrator purges it in the admin portal) | **still active** (for example orphaned after the capacity was deleted, A9) |
| `fabric-ws-identity-no-role` | no Azure role assignment for the workspace-identity service principal | never | any assignment left (S13) |
| `fabric-ws-identity-residue` | service principal absent | present: `warn` plus `adminSteps` | never |
| `fabric-budget-absent`, `fabric-switch-role-absent` | absent | unreadable | present, with ID and remedy |
| `fabric-tenant-settings` | informational | settings and SPN-only group present: `adminSteps` at deployer removal | never |

**Residue growth (A12).** Each up and down cycle adds one soft-deleted workspace (retained 7 days by default; the tenant minimum is read in L-05) and, unless `deprovisionIdentity` removes it, one workspace-identity service principal and app registration that persist until the workspace is purged. With the operating rule "tear down between demo sessions" and about two sessions a week, at most **three** soft-deleted workspaces coexist at 7-day retention; service principals accumulate **one per cycle** until a tenant administrator purges the workspaces (six over a three-week period of six sessions). Each soft-deleted workspace bills OneLake storage until purged (under 1 GB each at demo volume; cents). The per-estate salt means a retained workspace never blocks re-creation.

### 6.7 Token fallback (A8)

If the certificate service principal cannot obtain a Fabric token, the Fabric steps of §6.3 and §6.5 run from a **separate operator script** `Invoke-FabricSetup.ps1` / `Invoke-FabricTeardown.ps1` outside the azd hook chain, signed in interactively. An unattended `DEMO_AUTH_MODE=Spn` `azd up` and `azd down` still completes (the Fabric steps are skipped with a warning). The script writes no token anywhere and pipes output through `Hide-Secrets` (S18). If `predown` cannot delete the workspace, `verify-teardown` reports it as still active (FAIL) until the operator script has run.

## 7. Security, identity and residency

### 7.1 Identity and keys per goal

| Goal | Writer | Reader | Keys |
|---|---|---|---|
| Goal 2 | none | data source identity **[verify]** (L-07) | none |
| Goal 3 | `id-workflow`, Data Sender at hub scope | workspace identity, Data Receiver at hub scope | **none in every branch** (S7) |
| Goal 1 Branch A | Azure Monitor (trusted path **[verify]**) | workspace identity | none |
| Goal 1 Branch B | Azure Monitor with the SAS rule `diag-export` (resource ID only) | workspace identity | one SAS rule, labelled (S8, item 17) |
| Guard | Logic App system identity, `tf-fabric-suspender` (read and suspend) at capacity scope | n/a | none |
| Hooks | deployer (ADR-007) for ARM and Fabric REST | n/a | none; no token persisted (S18) |

No new Microsoft Graph application permission is requested for any identity. A workspace identity is a Fabric-managed Entra service principal, not a demo workload identity; it holds only the hub-scoped receiver role.

### 7.2 Workspace role map (S2)

| Principal | Workspace role |
|---|---|
| deployment service principal `tf-demo-deployer-<env>` (or the interactive operator in interactive mode) | Admin (from creation) |
| operator (when not the deployer) | Contributor |
| any group, persona, `tf-demo-personas`, Viewer | **none** |

Sharing items or links outside the workspace is not used. No persona gets a Fabric role in this cycle. The Pro or PPU licence point for Power BI content on SKUs below F64 does not apply to Real-Time dashboards (not Power BI items) **[verify]**.

### 7.3 Viewer model and tipping-off (D10, S1, S5, S17, AML-06)

* Every Fabric surface is **operator-only** today: Goal 1 and Goal 2 pages (journals, traces and gateway logs carry hold and screening context, S1) and Goal 3 per-case rows.
* Screening-related signals are operator-only **even as totals** (S5): `hold_placed`, `hold_released`, `breach_fired`, G3 and HSA gate events and notices, `AWAITING_HSA_RULING`, `CLOSED_NO_RELEASE`, `agent = screening` outcomes, hold clocks (published as `clock = "hold"`). The only alternative the design states is minimum-count suppression at 3 for a future totals-tier, which is a ceiling and not an exposure today.
* The stream carries references and codes only; hold-reason codes and all free text never leave the application (obs §9).
* Activator recipients are the operator only; templates use allow-listed fields only; no persona or external recipient (S17).
* FR-WBN-09, NFR-RES-11 and NFR-OBS-05 ("totals only" reporting) are therefore met by stricter means: nobody but the operator sees anything.

### 7.4 Tenant settings and the deployer (D15, S14, C12)

* Two Fabric tenant settings (service principals can call public APIs; service principals can create workspaces) scoped to a dedicated security group whose **only member is the deployer service principal**; set once by a Fabric administrator; `preprovision` fails closed for the Fabric steps if a scope is organisation-wide (§6.2).
* Honest note: the deployer already holds `Group.ReadWrite.All` ([ADR-007 amendment 1](../adr/ADR-007-deployment-identity.md)), so it could add itself or others to that group. Group scoping limits accidents, not a compromised deployer.
* Copilot in Fabric (on by default for F2 and above, consumes capacity) and the cross-geo processing and storage settings are checked **off** (C12, S15).
* The settings and the group are retained prerequisites, listed with `adminSteps` for revert when `Remove-DeploymentPrincipal.ps1` runs.

### 7.5 Residency (S15, D14)

The HLD places Fabric reporting in UAE North with cross-region settings off (HLD D19, FR-WBN-09, NFR-RES-11, DAT-01). The overlay runs in swedencentral, co-located with the demo (deviation 3 already records the single region). Proposed deviation item 16 frames the overlay as an **operational surface with per-case data beyond the reporting role of HLD D19**, cross-references deviation 3 for the region, and states: synthetic data only and not acceptable for production data; Copilot and cross-geo settings off with a read-only `preprovision` check; tenant metadata (permissions, credentials) stays in the tenant home region; Sweden in the EU Data Boundary for Copilot **[verify]** (moot while Copilot is off). Items 16 and 17 are numbered and labelled in [deviations.md](deviations.md#proposed-numbered-items-16-and-17-fabric-overlay-new), and move into the fifteen-row register (and `labels.json`, the README) only in the build (backlog B-D1). **Why item 16 is numbered and O12 is not (D14):** item 16 departs from a specific HLD decision (D19) and changes what a viewer of the overlay is told, so it needs a viewer-facing label; O12 changes only how the estate is built and operated (tenant settings, provider registration, hook lifecycle, window rule, overage fallback) and weakens no control a viewer relies on, which is the O-register's rule.

### 7.6 Data handling (S16, C10, K3)

* Eventhouse retention **30 days** for `WorkflowEvents` (14 days Goal 1 tables, 1 day `DiagRaw`), cache **7 days** (3 and 1), set explicitly at database and table level, never the default; retention never above the Log Analytics retention (`logRetentionDays`, 30).
* **OneLake availability and shortcuts off**, so no Delta copy outlives the hard delete.
* Hot cache warn at 3 GB, FAIL at 6 GB (K3, §8a.4).
* The Eventhouse is a **new operator-queryable data plane holding case state**. The posture otherwise closes operator data planes (T13), so this is an accepted-risk line in [security-posture §4](security-posture.md#4-demo-acceptable-risks-accepted-and-labelled). It is observation only, never a source of truth.

### 7.7 Agent-tool ban (S19)

`FORBIDDEN_TOOL_MARKERS` in `demo_profile.py` still contains `fabric`, and `containment_problems` is unchanged. Nothing in this design adds a Fabric or Event Hubs tool to any agent or changes an agent tool list. No agent identity has a role on the Eventhouse, the workspace or any namespace; platform monitoring and the workflow app's publisher are not agent tools.

### 7.8 Accepted-risk drafts (copied to security-posture §4)

* AR-F1 Event Hubs events namespace public with Entra-only auth (S10).
* AR-F2 SAS rule on the diagnostics-only namespace, Branch B only (D7, S8).
* AR-F3 Eventhouse as a new operator-queryable data plane with case state (S16).
* AR-F4 Retained soft-deleted workspace and workspace-identity service principal (D6).
* AR-F5 Best-effort event loss (D11).
* AR-F6 Overlay in swedencentral instead of UAE North (item 16).
* AR-F7 Overage portal default if only GA `2023-11-01` is usable (C2, K6).
* AR-F8 Tenant-setting group scoping limited by the deployer's `Group.ReadWrite.All` (S14).
* AR-F9 Goal 1 export billing if the billable add-on is ever enabled (B3).

## 8. Cost and pause policy

### 8.1 Unit prices and hours basis

One hours basis: **720 h** (30-day month) for every figure in this section; the cost document's 730 h idle figure is converted (USD 99 becomes USD 97.6). Prices: Fabric Compute Pool USD 0.19 per CU-hour in swedencentral (verified at the Azure Retail Prices API, research F2): F2 USD 0.38 per hour, F4 USD 0.76 per hour; Event Hubs Basic USD 0.015 and Standard USD 0.03 per throughput-unit hour (lane-reported), ingress USD 0.028 per million events (K7); Eventhouse cache USD 0.26 per GB-month and OneLake USD 0.023 per GB-month **[verify]**; Logic App Consumption actions, scheduled query rules and diagnostic export bytes **[verify]** (not captured).

| Capacity scenario | F2 | F4 |
|---|---|---|
| per running hour | 0.38 | 0.76 |
| one 8-hour window | 3.04 | 6.08 |
| four 8-hour windows (32 h) | 12.16 | 24.32 |
| monthly hour cap (F2 80 h, F4 40 h) | 30.40 | 30.40 |
| 24 hours (guard maximum per incident) | 9.12 | 18.24 |
| 720 h (forgotten, no guard) | 273.60 | 547.20 |

### 8.2 Base month (K2, C7)

The cost document's "three weeks, base, about USD 290" does not reconcile: the bottom-up three-week figure below is about USD 202 (about 253 with the environment meter), 30 % (13 %) under 290, outside the ±10 % test of K2. **The bottom-up figure replaces it for this decision (Basis 1)**; the cost-document basis is kept as a sensitivity (Basis 2), because the USD 290 may include undocumented items (SQL online time, Defender).

| Line | Calendar month, 720 h |
|---|---|
| B-1 fixed idle (APIM, private endpoints, zones, ACR, logs, SQL storage; USD 99 at 730 h) | 97.6 |
| B-2 Container Apps infrastructure group load balancer and public IP (upper) | 9.9 |
| B-3 warm windows, 4 × 8 h at USD 0.75 (upper) | 24.0 |
| B-4 two 52-scenario harness runs at USD 29 | 58.0 |
| B-5 live presentations, assumption 10 per demo day × 4 days at USD 1.13 | 45.2 |
| **Basis 1, environment meter off** | **234.7** |
| B-6 Container Apps environment meter if billed (USD 0.10 × 720) | 72.0 |
| **Basis 1, environment meter on** | **306.7** |
| Basis 2 (cost document: idle 97.6 plus three-week activity 290 − 68), meter state as in the source | 319.6 |
| Basis 2 with the meter added | 391.6 |

Environment-meter state: **unknown**. The cost document scheduled the read for 2026-11-25; no result is recorded. It is lab item L-19 and part of open item E-1.

### 8.3 Overlay month and totals (K1, K10)

| Overlay line | Planned, F4 | Planned, F2 | Worst admissible |
|---|---|---|---|
| capacity hours | 32 h: 24.32 | 32 h: 12.16 | hour cap: 30.40 |
| Event Hubs | 1 Basic: 10.80 | 1 Basic: 10.80 | 2 Standard: 43.20 |
| Eventstream and Activator meters if additive to the capacity charge | 0 (within the pool) | 0 | 48.61 (always-on upper bound of the cost lens, 720 h) |
| ingress | 0.05 | 0.05 | 0.05 |
| Eventhouse cache and OneLake | 0.28 | 0.28 | 1.58 (6 GB FAIL line) |
| guard (Logic App) | 1.00 **[verify]** | 1.00 | 1.00 |
| scheduled query rules AM-01, AM-02, guard heartbeat | 5.00 **[verify]** | 5.00 | 5.00 |
| Goal 1 export | 0 (no-cost categories) | 0 | 0 (billable add-on excluded until priced, §5.1) |
| **Overlay month** | **about 41** | **about 29** | **about 130** |
| Overlay idle, capacity paused (SC-06(b): Event Hubs plus guard; 2 Basic namespaces, cache at 6 GB) | | | about 24.2 (at most 25: pass with Basic; Standard fails) |

| Total month (base plus overlay) | F4 planned | F2 planned | Worst admissible | Headroom of the worst against USD 500 |
|---|---|---|---|---|
| Basis 1, meter off | 276 | 264 | 365 | 135 (27 %) |
| Basis 1, meter on | 348 | 336 | 437 | 63 (13 %) |
| Basis 2, meter off | 361 | 349 | 449 | 51 (10 %) |
| Basis 2, meter on | 433 | 421 | **521** | **−21 (−4 %)** |

Reading (K10): the planned overlay fits USD 500 on every basis. The **worst admissible configuration does not fit on Basis 2 with the environment meter on**, and the cost lens's 20 % headroom floor (worst at most USD 400) holds only on Basis 1 with the meter off. Per D9 ("or higher if needed") the recommended action is to read the environment meter and run the lab first; if Basis 2 with the meter on is confirmed, raise the standing budget to **USD 550** by project decision. **Open item E-1: the envelope is not established until the lab measures it.** The failure case "F4 left running a month with no guard" is about USD 800 on Basis 1 with the meter off and USD 870 with it on; the guard bounds an incident to at most about 25 hours (USD 19 on F4).

### 8.4 SKU staircase (C13)

| Step | Goals | SKU | Overlay month (planned) |
|---|---|---|---|
| 1 | Goal 2 only | F2 candidate | about 18 (12.16 capacity, guard and rules) |
| 2 | Goal 2 and Goal 3 | F4 (F2 if L-16 shows F2 holds with the Eventhouse minimum at its lowest) | 41 (F4) or 29 (F2) |
| 3 | add Goal 1 APIM (Branch A) | same | plus about 0.05 |
| 3b | Goal 1 Branch B | same | plus 10.80 |

### 8.5 Pause policy

The capacity's life follows the estate (cost-and-teardown §5: tear down between demo sessions, A11). Inside a session the capacity is paused outside declared windows (§6.4); the maximum continuous running time is **24 hours** (replaces the 7-day rule for the capacity, B2); running hours are capped at **40 F4 hours or 80 F2 hours per calendar month** and counted by the window ledger (K5). A paused capacity still leaves the Event Hubs standing charge and OneLake storage.

## 8a. Spend guards (review panel cost blockers B1 to B3, K4 to K11)

### 8a.1 B1 overage (C2, K6, D21)

* The capacity is declared at **`Microsoft.Fabric/capacities@2026-09-01-preview`**, where `properties.overage` is **required** (Bicep type reference, read 2026-11-29: `overage: { state: 'Disabled' | 'Enabled', thresholdCapacityUnitHours: int }`), with `state = 'Disabled'` set explicitly, so omission can never default silently (K6). Whether ARM requires `thresholdCapacityUnitHours` with `Disabled`, and whether the Bicep type resolves in the installed Bicep version, are **[verify]** at build. `2026-08-01-preview` (overage optional) is not used.
* The AVM module `avm/res/fabric/capacity:0.1.2` exists (registry read 2026-11-29); whether it exposes `overage` **[verify]**; if not, the capacity is a raw resource.
* Lab L-17 reads the stored value back.
* GA-only fallback (`2023-11-01` has no `overage`): the portal default (overage enabled, billed relative to pay-as-you-go, possibly above the set limit, billed at pause) is an **accepted risk** (AR-F7) whose compensating controls are the B2 controls as designed here: the window state check, the 24-hour maximum, the window ledger and the dead-man switch. If B2 is not built, the GA-only fallback is not acceptable.

### 8a.2 B2 forgotten capacity (C3, C4, K4, K5, A11, D19)

1. **Declared window.** Each session declares a window through `Start-FabricWindow` (start, end, at most 24 hours later), stored in azd values and in the capacity tag `fabric-window-end`.
2. **State check (read-only ARM GET of `properties.state`)** at window start and end, in the window routine, in `warm-up.ps1` and in `verify`: **`verify` FAILS when the capacity is `Active` outside a declared window** or more than 24 hours after the recorded start (start from the ledger, cross-checked with the Activity Log **[verify]**).
3. **Window ledger (K5).** `.azure/<env>/fabric-window-ledger.json` records each window's start, end and measured running hours; `verify` FAILS when the calendar-month total exceeds **40 F4 hours or 80 F2 hours**.
4. **Dead-man switch (K4).** A Logic App (Consumption) `logic-cs22demo-fabricguard-<env>` with a **recurrence every 30 minutes** reads the capacity and suspends it when it is `Active` and (no window tag, or now is past `fabric-window-end` plus a **15-minute grace**, or now is more than 24 hours after the window start). Fire rule: a suspend at most **45 minutes** after window end, and the same rule acts as the daily sweep. It is **window-aware**: it never suspends inside a declared window shorter than 24 hours. Suspending an already-paused capacity must be harmless (L-18).
5. **Missed or failed run (K4).** A metric alert on the Logic App `RunsFailed > 0` and a heartbeat scheduled query rule (no successful run in 2 hours, from the Logic App's diagnostic logs in Log Analytics) notify the operator through the action group; `verify` also reads the last successful run and FAILS if it is older than 2 hours while the capacity exists. Lab L-18 disables the trigger for one cycle and proves the miss is detected.
6. **Least privilege.** The Logic App's system-assigned identity holds the custom role `tf-fabric-suspender (cs22demo-<env>)` with `Microsoft.Fabric/capacities/read` and `Microsoft.Fabric/capacities/suspend/action` **[verify action names]** at **capacity scope**. The role definition survives the group delete, so `postdown` deletes it by ID and `verify-teardown` checks it (K11).
7. **Provision on a paused capacity (A11).** `preprovision` records the state; `postprovision` restores `Paused` when no window is declared; L-11 proves whether a provision resumes the capacity.
8. **Backstop, not control.** Budget alerts lag 8 to 24 hours and only notify. A capacity-running action group beyond the above is added only if the guard proves insufficient.
9. `fabric-capacity-absent` is a hard FAIL at teardown (C4).

Mechanism and price stay **Open (D19)**: Logic App Consumption is expected to cost cents per month (about 1,440 runs of a few built-in actions) **[verify]**; the alternative is an Azure Automation runbook with its free minutes tier **[verify]**.

### 8a.3 B3 Goal 1 export cost (C8, C9, K7, D20)

Goal 1 is restricted to the "Costs to export: No" categories of §5.1 (dated flags), behind `fabricGoal1Apim` and `fabricGoal1FunctionLogs`, default off; any "Yes" category only behind `fabricGoal1BillableAddOn`, default off, after the per-byte rate is captured **[verify]**, the GB per day ceiling is measured (C9, §5.2) and the priced figure is added to §8.3. Capture is off on every namespace and Basic is used unless refused (C8). The Log Analytics 1 GB per day cap does not bound the export path; tiles on Log Analytics carry the freshness caveat (G2-07). The `ops-runner` failure alert defaults to AM-02 outside Fabric.

### 8a.4 Budget structure and cost ceilings (D9, D22, K3, K9, K10, C5)

* **Standing budget `budget-cs22demo-<env>`: USD 500** (D9, Decided-by-user), actual alerts 50 %, 60 % (USD 300, the former budget, D22 proposal), 80 %, 100 %, forecast 100 %. If E-1 confirms Basis 2 with the meter on, raise to USD 550 by project decision.
* **Overlay budget (D22, Open):** `budget-cs22demo-fabric-<env>`, USD 60 per month, filtered on `component=fabric-rti`, actual 50, 80, 100 %, forecast 100 %. Planned F4 (about 41) uses 69 %; the worst admissible (about 130) crosses 100 %, which is the intended signal. **If D22 is dropped, ADR-008 records that no overlay-specific alert exists and the standing budget is the only alert (K9).**
* **Hot-cache ceiling (K3):** warn at 3 GB, FAIL at 6 GB for the whole Eventhouse, so the paused-overlay idle (two Basic namespaces, cache and OneLake, guard) stays at about USD 24.2, at most USD 25 (SC-06(b)).
* **Cost lens position recorded:** the cost lens recommended keeping USD 300 with a separate overlay budget (C5) and warned that a raised budget no longer alerts on base-estate drift; the 60 % threshold restores that signal.
* **ADR wording (K10):** ADR-008 does not say the overlay fits; it records E-1.

## 9. ARM outputs (R6, A13)

* **Zero new outputs**; `main.bicep` stays at 64 of 64 and `Test-DeploymentNames.ps1` keeps passing.
* **One source for names (A13).** Bicep holds the naming functions. Hooks do not re-derive names: they discover the overlay resources with `az resource list -g <rg> --tag component=fabric-rti` and select by `fabric-role`, then read properties with `az resource show`. A build test (B-T8) compiles the template and asserts that every overlay resource carries both tags and that the hook lookup returns exactly one resource per role.
* Capacity name `fab<envalnum><tok>` (pattern `^[a-z][a-z0-9]*$`, 3 to 63 characters; `<envalnum>` = `<env>` without non-alphanumerics). Capacity-name global uniqueness **[verify]** (L-20); `<tok>` is included in case it is.
* Fallback if a value cannot be discovered: fold it into an existing JSON map output (precedent `FOUNDRY_PROJECTS`); not expected.

## 10. Verification and lab plan

One user-run lab session on synthetic data, with its own teardown and residue check, **before ADR-008 acceptance**. **Cost cap USD 5 in total** (C14, K8): one F2 run and one F4 run, each at most 2 hours, capacity paused within 15 minutes of each run; the cap includes the standing Event Hubs charge for the lab day. Estimate: F4 2 h USD 1.52, F2 2 h USD 0.76, pause lag USD 0.29, two Basic namespaces for 8 hours USD 0.24, guard and rule cents: about **USD 2.9**.

| ID | Lab item | Settles |
|---|---|---|
| L-01 | diagnostic setting to a scratch namespace with and without `disableLocalAuth`, with and without firewall and trusted services | R1 |
| L-02 | **delivery check** with local auth off: generate a known 401 and confirm it arrives (a silent drop would look like "no 401s") | R1 |
| L-03 | certificate SPN token for the Fabric API; create workspace, assign capacity, create Eventhouse, delete; capacity `administration.members` format for an SPN | R4 |
| L-04 | Activator rule created by UI, exported, redeployed by the SPN | R2 |
| L-05 | REST workspace delete, tenant retention setting and minimum, portal purge | R3, D6 |
| L-06 | `deprovisionIdentity` before workspace delete removes the service principal | A12, S13 |
| L-07 | Azure Monitor data source identity: viewer or stored author | Goal 2, S1 |
| L-08 | publisher latency under 16 threads against a stalled sender (p95, p99) | A3 |
| L-09 | AMQP over WebSocket 443 versus 5671 from `snet-func` | A6 |
| L-10 | behaviour of Eventstream, Eventhouse, dashboard and Activator while paused; Eventstream resume API; commit-to-tile latency | A10, Goal 3 |
| L-11 | `azd provision` on a paused capacity: neither fails nor silently resumes | A11 |
| L-12 | diagnostic setting accepts Basic; Basic plus `disableLocalAuth` | D13 |
| L-13 | Basic single consumer group fits Eventstream as the only reader | D13 |
| L-14 | capture one `GatewayLogs` and one `FunctionAppLogs` record; confirm `properties.*` names | Goal 1 |
| L-15 | item hard delete while the capacity is paused | A10 |
| L-16 | F2 versus F4: Eventstream plus Eventhouse load; Eventhouse minimum capacity; whether the 2-CU minimum reserves billed capacity; whether Eventstream and Activator meters are additive | D8, C13, §8.3 |
| L-17 | overage stored value read back; Bicep type of `2026-09-01-preview` resolves | B1, K6 |
| L-18 | dead-man switch: suspend on an already-paused capacity is harmless; a disabled trigger for one cycle is detected; price | B2, K4, D19 |
| L-19 | Cost Management reconciliation **at least 24 hours after the runs**, on the 2-hour F4 figure (USD 1.52 ± 10 %); environment-meter state from Cost Management | C6d, K8, K1 |
| L-20 | capacity-name global uniqueness | A13 |
| L-21 | GB per day and events per day per candidate Goal 1 category over a warm window (before L-01 enables export) | C9, K7 |

## 11. Future build backlog (not executed in this cycle)

Listed, not planned. Every item is outside this cycle's write-set.

* **Bicep (`Demo/infra/**`):** B-I1 parameters of resource-table §5, all default off; B-I2 capacity (row 34) at `2026-09-01-preview` with overage Disabled; B-I3 namespaces, hubs, conditional SAS rule (rows 35 to 39) with tags and Capture off; B-I4 diagnostic settings `diag-to-fabric` (row 40); B-I5 `id-workflow` Data Sender at hub scope; B-I6 guard: Logic App, custom role, role assignment, action group, alert rules (rows 41 to 46); B-I7 overlay budget (row 47) and standing budget amount 500 with the 60 % threshold; B-I8 Function app settings `TF_LIVE_EVENTS_*`; B-I9 what-if known-noise entries (window tag, policy diagnostic settings).
* **Hooks (`Demo/scripts/hooks/**`):** B-H1 `preprovision` F-PRE-1 to F-PRE-5 (provider registration, quota, salt, tenant-setting check fail-closed, capacity state); B-H2 `postprovision` F-POST-1 to F-POST-10; B-H3 `Start-FabricWindow`, `Stop-FabricWindow`, the ledger; B-H4 `predown` F-DOWN-1 to F-DOWN-6; B-H5 `postdown` budget and role deletes, azd value resets; B-H6 `verify-teardown` rows of §6.6; B-H7 `verify` state, ledger and guard checks; B-H8 operator scripts `Invoke-FabricSetup.ps1`, `Invoke-FabricTeardown.ps1`; B-H9 Reset-Demo Eventhouse clear step.
* **Workflow code (`Demo/src/workflow/**`):** B-W1 transaction scope in `Db.tx()`; B-W2 `record` capture; B-W3 publisher (allow-list, validators, queue, batch, breaker, telemetry lines); B-W4 `azure-eventhub` in the hash-locked lock, lock regeneration, `Invoke-DependencyAudit.ps1`.
* **Tests:** B-T1 every type in `EVENT_TYPES` has an explicit allow-list entry (set equality); B-T2 unknown keys and unknown types dropped; B-T3 the S3 named exclusions never appear; B-W5 regression: the publisher never runs inside `Db.tx()` and never reads SQL (K1); B-T4 p99 `submit()` at most 5 ms under 16 threads; B-T5 kill-switch independence; B-T6 switches default off and inert; B-T7 log hygiene; B-T8 naming and tag lookup (A13); B-T9 KQL fixtures for `LiveEvents()`, `CaseState()`, `StreamGaps()`; obs T-01 to T-20 in full.
* **Fabric definitions and KQL (proposed folder `Demo/fabric/**`):** B-F1 Eventstream, Eventhouse, KQL database, dashboard and queryset definitions; B-F2 KQL management commands and functions from obs §6; B-F3 Reflex definitions ACT-01 to ACT-04.
* **Docs (`Demo/docs/**`, a later docs cycle):** B-D1 move proposed items 16 and 17 into the register with `labels.json` and the README; B-D2 runbooks `deploy.md`, `teardown.md`, `troubleshooting.md`, `demo-day.md`; B-D3 scenario-runner checks of the publisher counters.
* **Preprovision read-only checks:** tenant-setting scope, Copilot and cross-geo off, tags (C1), effective namespace policy (A5).

## 12. Traceability

### 12.1 Requirements

| Requirement | Where |
|---|---|
| FR-WBN-09 (Fabric reporting in UAE North, totals only) | §7.3, §7.5; proposed deviation item 16 |
| NFR-RES-11 (residency, cross-region off) | §7.5; item 16 cross-references deviation 3 |
| NFR-OBS-05 (totals only) | §7.3: stricter, operator-only |
| DAT-01 (data location) | §7.5, §7.6 |
| AML-06 (tipping-off) | §4.5, §7.3; obs §9 |
| FR-017 (one teardown path) | §6.5, §6.6; deviation 14 extended |
| NFR-004 (cost explicit) | §8, §8a |

### 12.2 Review panel conditions to sections

| Conditions | Section |
|---|---|
| A1 | §4.4; interfaces §16a |
| A2 | §4.2 |
| A3, A4, A6 | §4.3, §10 (L-08, L-09) |
| A5 | §5.3 |
| A7, A8 | §6.3, §6.7 |
| A9, A10 | §6.5, §6.6 |
| A11 | §6.3, §8.5, §8a.2 |
| A12 | §6.6 |
| A13 | §9 |
| A14 | §0, resource-table §5 |
| A15 | §3.1 |
| S1, S2, S5, S17 | §3.2, §7.2, §7.3 |
| S3, S4, S6, S11, S12 | §4.5, §11; interfaces §16a |
| S7, S8 | §4.1, §5.3 |
| S9, S10 | §4.1, §5.4, §7.1 |
| S13, S14, S18 | §6.3, §6.5, §6.6, §7.4 |
| S15, S16 | §7.5, §7.6 |
| S19 | §7.7 |
| C1, C8 | §5.4 |
| C2 | §8a.1 |
| C3, C4 | §8a.2, §6.6 |
| C5, C6, C7 | §8.2, §8.3, §8a.4 |
| C9, C10, C11 | §3.1, §5.2, §7.6 |
| C12 | §7.4 |
| C13 | §8.4 |
| C14 | §10 |
| K1, K2, K10 | §8.2, §8.3 |
| K3 | §8a.4 |
| K4, K5 | §8a.2 |
| K6 | §8a.1 |
| K7 | §5.1, §5.2 |
| K8 | §10 (L-19) |
| K9 | §8a.4 |
| K11 | §6.5, §8a.2 |

### 12.3 Open items

| ID | Open item | Owner |
|---|---|---|
| E-1 | Calendar-month envelope not established: environment-meter state, Basis 1 versus Basis 2, additive meters, F2 versus F4 (L-16, L-19) | user, cost lens |
| P-1 | `privacy` review of `presentation_ref` plus timing for a workspace member (OQ-10) | `privacy` |
| D19 to D22 | Open decisions of §1.1 | cost lens, user |
| Lab | L-01 to L-21 | user |
