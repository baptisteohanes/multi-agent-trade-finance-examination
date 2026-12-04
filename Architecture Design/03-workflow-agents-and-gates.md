---
title: 03 Workflow, agents and gates
description: How one presentation moves through states, human gates and legal clocks, the binding of approvals to evidence, and what each of the six agents does
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - workflow
  - durable functions
  - human gates
  - agents
estimated_reading_time: 12
---

## Intake: the pack becomes evidence

Before any agent reads a word, the file becomes evidence. Anything the reader isn't sure of goes to the examiner before any check is built on it.

1. Sealed: every file is scanned for malware in the region, and the original is hashed.
2. Shielded: Prompt Shields checks every page for hidden instructions.
3. Read: Document Intelligence reads text, tables and word positions; an Urdu stamp stays beside its translation.
4. Structured: the extraction agent maps each document into a strict schema, and every field carries a confidence and its place on the page.
5. Checked: code checks formats, totals and Hijri dates; anything under the threshold goes to the examiner, one decision per field.

Extraction earns L4 per document type and language at a 99.5% lower bound (target). In the prototype, ten documents take about two minutes and produce 101 fields (measured).

## One file, several endings

The workflow of one presentation: the states it moves through, the human gates, and the clocks underneath. Agents only propose; deterministic code and signed human decisions drive every transition.

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> EXTRACTED: layout, Prompt Shields, fields
    EXTRACTED --> UNDER_EXAMINATION: fields reviewed
    UNDER_EXAMINATION --> AWAITING_DECISIONS: examination, Sharia and screening in parallel
    AWAITING_DECISIONS --> CLEARED: every required gate signed
    AWAITING_DECISIONS --> REFUSED: G1 refusal
    AWAITING_DECISIONS --> AWAITING_HSA_RULING: G2 refers to the HSA
    AWAITING_HSA_RULING --> AWAITING_DECISIONS: ruling endorsed
    AWAITING_HSA_RULING --> CLOSED_NO_RELEASE: ruling rejected
    CLEARED --> RELEASED: payment hub verifies, then pays
    RELEASED --> SEALED
    REFUSED --> SEALED
    CLOSED_NO_RELEASE --> [*]
    SEALED --> [*]
```

| Ending                 | Path                                                                                                                                                                                                                                                      |
|------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| A clean file           | Examination, Sharia and screening run side by side. The examiner signs G1, the board signs G2 for the Murabaha, a second approver signs G4 above USD 100,000. The payment hub verifies the signatures itself, pays, and the record is sealed.             |
| A discrepancy          | The examiner accepts the finding and signs G1 as a refusal. The notice goes out through TradeOps and the case is sealed. No payment instruction is ever created.                                                                                          |
| Sale before possession | The board refers the case to the Higher Sharia Authority. The case is parked, settlement blocked, clocks running. A rejected ruling closes the case and nothing is ever paid; an endorsed ruling returns it to the decisions with the ruling's reference. |
| A hold overnight       | After G1 and G2, a sanctions list changes and a hold goes into core banking. G4 is signed and still nothing is paid. Only when Compliance signs G3 does the payment go through.                                                                           |

### Gates

| Gate | Signer          | Decision                    | When it applies                            |
|------|-----------------|-----------------------------|--------------------------------------------|
| G1   | Examiner        | Compliant or refusal        | Every presentation                         |
| G2   | Sharia board    | Approve or refer to the HSA | Murabaha only                              |
| G3   | Compliance      | Release a hold              | Only when a hold is open                   |
| G4   | Second approver | Approve the payment         | Above USD 100,000; never an earlier signer |

### Clocks

| Day 0     | Day 1              | Days 2, 3 and 4  | Day 5          |
|-----------|--------------------|------------------|----------------|
| Presented | Examination starts | 09:00 escalation | 17:00 deadline |

Banking days follow the Dubai calendar. A hold, a stopped agent or the manual queue can interrupt any open state; the clocks never stop. The 24-hour sanctions freeze and the five-working-day EOCN report start at a potential match and never pause.

![Design view of one presentation: intake, three parallel checks, four human gates with their legal clocks, release or refusal, and a sealed decision record](../Article/assets/figure-3-presentation-workflow.png)

*Design view of the workflow. L2, L3 and L4 in the figure are the autonomy levels described in [01](01-context-and-decision-rights.md#what-each-agent-may-do-and-can-never-do).*

## Durable orchestration

One orchestration per presentation holds the state and the clocks. Routing and legal clocks follow fixed rules, so a deterministic orchestration is cheaper, testable and replayable.

1. Registration starts the orchestration and the five-banking-day clock at once. Nothing is analysed until TradeOps submits the documents.
2. Layout reading and extraction run; the examiner reviews every field below the threshold.
3. The orchestration fans out examination, Sharia and screening in parallel, and fans back in when all three return.
4. Gates open as records with an evidence hash. Decisions come back as external events (G1, G2, the HSA ruling, G3, G4, a list change, a manual resume), each verified as a signed token before it counts.
5. Cleared means every applicable approval is in and no hold is open.
6. G4 applies above USD 100,000, then the release agent and the payment hub, which verifies everything again.
7. The record is sealed and kept at least five years.

Overdue timers fire on start, marked "caught up". Every agent step follows the same pattern: check the kill switch flag, take a step lease, call the agent in its own project, require strict JSON and run post-checks, journal the step with the run ID, and after three failures park the case in the manual queue.

## Binding every approval to the evidence it saw

1. Monday afternoon, everyone signs. Each signature is bound to a hash of what that person saw: the examiner's to her sign-off, the board's to the memo, the payment approver's to the instruction and its fee quote.
2. Monday night, a sanctions list changes. The workflow re-screens every open presentation, the engine returns a potential match on the consignee, and a hold goes into core banking at once.
3. Tuesday morning, the release agent submits with Monday's approvals. Every signature is genuine, and the payment hub refuses anyway: it sees the open hold, and its own final screening returns the same match.
4. Had the list changed nothing, the payment would have gone through. If the fee quote expires overnight, the instruction changes, the hash no longer matches, and the approver signs a new one.

> [!IMPORTANT]
> An "approved" flag would have paid on Tuesday.

## The agents

Each agent proposes inside its lane; nothing it writes moves the case forward. Thresholds are proposals for Model Risk.

| Agent                      | On Mariam's file                                                                                   | Checked in code                                                                   | Measured by                                        | Who decides                                    |
|----------------------------|----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------|----------------------------------------------------|------------------------------------------------|
| Document Extraction, L4    | 101 fields from ten documents, each pointing to its page                                           | Schemas, totals, dates, cross-field rules                                         | ≥ 99.5% accepted-field accuracy before L4          | The examiner, on any field under the threshold |
| UCP 600 Examination, L2    | "Rice" against "Basmati rice 1121": no discrepancy, citing ISBP                                    | Citation checker: clause in the licensed rulebook, quote in the documents         | Recall ≥ examiners; precision ≥ 80%                | The examiner, at G1                            |
| Sharia Structuring, L2     | Sale contract dated before the bill of lading: a memo citing AAOIFI, deviation marked for referral | Sequence rules: promise, purchase, possession, sale                               | Sequence check 100%; memos accepted without rework | The Sharia board at G2; the HSA if referred    |
| Sanctions and Goods, L3    | Both spellings of the consignee normalised and sent to the bank's engine                           | The engine alone decides a match; every result stored with its list version       | Replay 100% identical; time to hold                | Compliance at G3; the MLRO on a report         |
| Release and Settlement, L3 | Waits, then prepares the instruction from approved data and the fee service                        | The payment hub checks every signature, open holds, and screens the final message | No release without approval; time to pay           | The signers of G1 to G4, verified by the hub   |

### Document Extraction agent

1. Only this presentation's documents, already scanned, hashed and checked by Prompt Shields.
2. Document Intelligence returns text, tables, word confidence and positions.
3. The agent maps each document into the schema for its type: value, original text, confidence and source position for every field.
4. The field catalogue rejects bad fields; rules check formats, totals and Hijri dates; the agent fixes and saves again.
5. The examiner confirms, edits or rejects each doubtful field.

MCP tools: `get_presentation_documents`, `get_layout_result`, `save_extraction_result`. It never reads another presentation, fills a field from another document, calls a bank system, or sees screening or approvals. In the prototype the agent runs at L2: every field goes to the examiner, one explicit decision each.

### UCP 600 Examination agent

1. Reads the credit and its amendments.
2. Uses only extracted fields a person has accepted.
3. Drafts one finding per discrepancy: what the credit requires, what the document shows (quoted), and why they conflict.
4. Looks up each passage in the pinned rulebook snapshot: UCP 600, ISBP 821, eUCP 2.1 and the bank's policy.
5. Code rejects a clause that isn't in the snapshot or a quote that isn't in the documents: one fix, then the manual queue.
6. The examiner accepts, edits or rejects each finding with a reason code, then signs G1. An edited finding needs a second examiner.

MCP tools: `get_credit_terms`, `get_extracted_fields`, `search_rulebook`, `check_citations`. It never uses screening, vessel or price data, decides the presentation as a whole, drafts a refusal or contacts anyone. Set aside: the model's own knowledge (no versioning), fine-tuning on the rulebooks, and web grounding.

### Sharia Structuring agent

1. The workflow records four dated events: the customer's promise, the bank's purchase, possession and the sale.
2. Code checks the order and its evidence, such as a bill of lading to the bank's order. Its verdict is final.
3. The agent explains the verdict, never reinterprets it, and drafts the board memo.
4. AAOIFI Shari'ah Standards 8 and 14, HSA resolutions and the bank's fatwas are cited at clause level from the pinned corpus.
5. Any deviation is marked for referral to the Higher Sharia Authority, never recommended for approval.
6. The board approves or refers; a referral parks the case, settlement blocked and clocks running, until the ruling is recorded with its reference.

MCP tools: `get_transaction_events`, `get_contract_terms`, `check_murabaha_sequence`, `search_sharia_corpus`, `get_goods_classification`. It never approves a structure, overrides the sequence check, recommends approving a deviation, or changes fees or templates. Fees come from a separate, Sharia-approved fee service. G2 stays per transaction: about 33 board approvals a banking day today if half the presentations are Murabaha (assumption to confirm).

### Sanctions and Goods Screening agent

1. Takes names, vessels, ports and goods from the extracted fields.
2. Writes every spelling across Arabic, Urdu, Turkish and English, and proposes HS codes for dual-use and Sharia-prohibited goods.
3. Sends everything to the bank's engine, the only matching authority. Each result is stored with its list version and settings, so any decision can be replayed.
4. A potential match places a hold in core banking at once, through an action tool the workflow approves. The 24-hour and EOCN clocks start.
5. Raises a write-only AML alert: the agent never sees what happens to it.
6. Only a Compliance officer releases the hold, with a signature bound to that hold.

MCP tools: `read_reference_data`, `classify_goods`, `submit_screening`, `place_hold`, `raise_aml_alert`. It never decides a match, drops a candidate, releases a hold, reads alert outcomes or contacts the customer. Screening reruns on every list change and on the final payment message. If the engine is down, the result is "pending" and the case can never be cleared.

### Release and Settlement agent

1. Blocked unless the case is cleared, every applicable approval is signed and no hold is open or unknown.
2. Gets a quote with an ID and an expiry from the Sharia-approved fee service; an expired quote means blocked.
3. Maps the settlement fields; it never computes or rounds fees.
4. Submits once, after the workflow approves the action call.
5. The payment hub verifies every token (audience, evidence hash, single-use nonce, signer set), confirms no hold is open, and screens the final message.
6. Paid and sealed, or blocked for a person. A refusal is never retried with changed data.

MCP tools: `get_approved_case`, `get_sharia_fees`, `submit_payment_instruction`. It never holds SWIFT credentials, computes or changes fees, resubmits with changed data or submits without valid approvals. The G4 token binds the instruction's hash and the fee-quote ID. In the prototype, release and seal take about 27 seconds (measured).

### Case-summary agent

The supervision (state, clocks, gates) is the deterministic orchestration. This sixth agent only narrates it, at L2 and read-only.

1. Reads the case state, gates and clocks only: no names and no screening detail.
2. Says where the case stands, what waits for whom and since when, and what blocks progress.
3. Rates deadline risk from the workflow's own clocks; it never computes dates itself.
4. When G3 is pending it writes only "awaiting Compliance decision".
5. A team lead reads it and chooses the next step.

MCP tool: `get_case_state`. It never changes state or approves, computes dates, mentions screening, holds or alerts, or names customers, amounts or goods.
