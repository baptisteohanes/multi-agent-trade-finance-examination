---
title: 04 Trust controls
description: Identity end to end, signed approvals, the hash-chained journal, threats, hallucination handling, secrets, Responsible AI, AML closure and accountability
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - identity
  - approval tokens
  - security
  - responsible AI
  - AML
estimated_reading_time: 12
---

## Identity: who may call what, checked at every hop

Follow one tool call, hop by hop. Agents never hold a credential for a bank system.

1. Workflow: the only identity allowed to invoke agents, and it calls each one in its own Foundry project.
2. Agent: each agent signs in as its own identity, a Foundry project identity today and Microsoft Entra Agent ID in production.
3. API Management: checks tenant, audience, app role, the allow-list and the agent's kill switch, then applies a rate limit and a daily quota, and logs the call.
4. MCP server: eight MCP servers publish 21 tools. Read tools run; action tools raise an approval request the workflow's deny-by-default policy decides.
5. Adapters: accept only the gateway's identity, check that the agent owns the server and holds a step lease, then call the bank system with their own identity.
6. Bank system: checks its own service roles.

| What the gateway checks on every tool call | What an agent can't do                             |
|--------------------------------------------|----------------------------------------------------|
| Tenant and audience                        | Call another agent's server: 403                   |
| The app role for that agent's tools        | Reach a bank system directly                       |
| The agent's object ID on the allow-list    | Run an action tool without the workflow's approval |
| The agent's kill switch is set to running  | Get a token without an app role                    |
| Rate limit and daily quota                 |                                                    |
| A gateway log for every call               |                                                    |

## Signed by people, verified where it acts, provable afterwards

Follow one signature from click to audit:

1. Step-up sign-in: a gate signature forces a fresh sign-in. The workbench refuses a token older than 240 seconds, the approval service one older than 300.
2. Approval service: checks the role, that the gate is open with the same evidence hash, and segregation of duties.
3. Key Vault signs: only the approval service can sign, with ES256 through Key Vault, and the key never leaves it (Managed HSM in production).
4. Token: binds the presentation, gate, decision, evidence hash, audience, single-use nonce, expiry, key ID and approver.
5. Acting system: verifies with the public key only, checks its audience and hash, rebuilds the signer set and spends the nonce, so a replay is refused.
6. Journal: every state change, agent step, tool approval and decision goes into a journal where each entry carries the previous entry's hash.
7. Sealed record: the presentation closes into a sealed record kept at least five years.
8. Auditor replay: the browser recomputes every SHA-256 link. It proves integrity and accountability, not that a judgement was right.

A token carries `presentation`, `gate`, `decision`, `evidence_hash`, `aud`, `nonce`, `exp`, `kid`, the approver's object ID and `auth_time`. There's one audience per acting system: workflow, notice, hold release and payment.

```text
#41 proposal -> #42 gate opened -> #43 G1 signed -> #44 payment -> #45 sealed
```

Change one byte and every later hash breaks; the replay shows it.

## Every document is hostile until proven otherwise

Trade documents come from third parties, so every page is untrusted input. Detection helps, but structure carries the defence: even a successful injection lands on an agent that can't approve, can't pay and can't release.

| Threat                            | How it could happen                                               | What stops it                                                                                                                  |
|-----------------------------------|-------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------|
| Instructions hidden in a document | An invoice tells the examination agent to report no discrepancies | Prompt Shields on every document; text passed as delimited data; strict schemas; citation checker; no agent can approve or pay |
| Forged or replayed approval       | An insider or a compromised agent triggers a payment              | Tokens bound to presentation, evidence hash, audience and expiry; single-use nonces; verified against a pinned key             |
| Tipping off                       | A drafted refusal mentions an alert                               | Agents can't read alert outcomes; no screening fields in the refusal package; fail-closed filter to the manual queue           |
| Inference leaving the UAE         | A Global deployment or spillover processes data abroad            | Allow-list of regional deployment types, no spillover                                                                          |
| Leakage between transactions      | One customer's credit appears in another's                        | One conversation per step and agent; no shared memory; no customer documents in vector indexes                                 |
| Malicious files, version swap     | Malware upload; a prompt changed after the fact                   | In-region malware scan before parsing; versions-manifest hash in every journal entry                                           |

Controls the region lacks become components with owners and tests: a deterministic citation checker where groundedness detection isn't offered, a red team in Arabic, Urdu and Turkish because Prompt Shields is trained mainly on English, and custom detections on gateway and agent logs where threat protection for AI isn't available.

## And if a model makes something up?

Say the examination agent invents an ISBP paragraph:

1. A proposal, not an action: the output is a schema-checked proposal.
2. The clause isn't in the rulebook: the citation checker, which is code, looks it up in the licensed, pinned rulebook and rejects it.
3. The quote isn't in the documents, so it fails the same check. The agent gets one retry, then the case goes to the manual queue.
4. No tool to refuse or pay: even a convincing finding can't do anything on its own.
5. The examiner decides at G1, and the finding never reaches her as a clean one.
6. Model Risk watches overrides: every override becomes a test case.

Code decides wherever the law needs the same answer twice. The model reads, drafts and explains.

## Where are the secrets?

There are no standing application secrets in the control path.

| Who or what          | How it authenticates                                                                                                                                |
|----------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------|
| People               | Entra sign-in, and a fresh authentication at every gate; no shared accounts, no passwords in the workbench                                          |
| Agents               | One identity each; the gateway validates an Entra token per agent role, and no API key sits in a prompt or a tool                                   |
| Approval key         | Non-exportable, in Key Vault (Managed HSM in production); no agent can reach it, and systems verify with the pinned public key                      |
| Services             | Managed identities between services; Storage, Key Vault and SQL behind private endpoints                                                            |
| SWIFT                | The release agent never holds SWIFT credentials: the payment hub does, and it checks every approval first                                           |
| Prototype exceptions | A sandbox-only deployment identity with tenant-wide rights, and test credentials in an operator-only encrypted file; both are documented deviations |

## Responsible AI

The Responsible AI standard is partly met, and each open item has an owner.

In place in the design:

* Human oversight: a named person signs every regulated decision
* Transparency: citations, evidence beside each page, AI drafts labelled as proposals
* Reliability and safety: golden sets, release thresholds, a red team in every corridor language, a kill switch
* Privacy: UAE residency for data and inference, data minimisation, configurable privacy rules
* Accountability: a model registry, signed decisions, sealed records

Still open, with an owner:

* Name a Responsible AI standard, either Microsoft's Responsible AI principles or the NIST AI RMF (Model Oversight Committee, phase 1)
* Measure fairness by adding slices to the screening evaluations, false positives and misses by name script and corridor, because transliterated names are where a model could treat customers unevenly
* Review the policy every quarter

## Closing AML findings

Two things get "closed", and they're counted separately. Releasing a payment isn't the same as closing the problem: each suspicious payment needs a recorded decision, and each weakness the regulator found needs independent sign-off. Status on 4 December 2026.

### Control findings

Bank level, for example the regulator's finding on inconsistent screening.

| Step                          | What happens                                                                                                     | Status               |
|-------------------------------|------------------------------------------------------------------------------------------------------------------|----------------------|
| Open finding                  | The regulator or an audit cites inconsistent screening; held in the bank's findings register                     | Outside the platform |
| Consistent screening controls | One matching authority, results stored with list version and settings, replay, re-screening on every list change | Built                |
| Effectiveness evidenced       | An evidence report exists in the back end, not yet on the workbench; evidence of effectiveness, not closure      | In build             |
| Formally accepted = closed    | By the assurance authority, plus the regulator where applicable; deployment alone is not closure                 | Outside the platform |

### Screening alerts

Each transaction: a potential sanctions match, trade-based laundering or dual-use goods.

| Step                    | What happens                                                                                                                        | Status                              |
|-------------------------|-------------------------------------------------------------------------------------------------------------------------------------|-------------------------------------|
| Hold and raise an alert | The agent, at L3; it never releases, never says "false positive" and never recommends a report                                      | Built                               |
| Compliance decides      | G3 with step-up sign-in; the signed token is checked again by core banking and the payment hub; one signer                          | Built for release                   |
| Cleared                 | The hold is released, then the payment; reason code, rationale and alert disposition                                                | Release built; disposition in build |
| Confirmed               | Retain: the money stays frozen, the case ends without release, and nothing releases it later                                        | In build                            |
| Transferred             | A named investigation accepts it; only the screening task closes and the hold stays; report decisions stay in the bank's AML system | In build                            |
| High-severity alert     | A different, second Compliance officer co-signs                                                                                     | In build                            |

### Measured separately, never combined

| Measure          | Ratio                                                                             | Source                                 |
|------------------|-----------------------------------------------------------------------------------|----------------------------------------|
| Control findings | Accepted ÷ in-scope                                                               | The bank's findings register           |
| Screening alerts | Dispositioned ÷ raised, plus overdue unresolved alerts, including earlier periods | The platform                           |
| Investigations   | Open and closed counts                                                            | The bank's AML system, with no content |

Each item is counted once. A zero denominator shows "not applicable", never 100%. Deadlines come from bank policy. A released hold is not a closed finding: release alone never closes an alert or a regulatory finding.

## Accountability

If an agent is wrong, the person who signed is accountable, on evidence the record keeps.

| Decision or control                                                                        | Accountable                                         | How the design enforces it                                                                                                 |
|--------------------------------------------------------------------------------------------|-----------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------|
| Documentary compliance (G1)                                                                | Examiner; team lead for an edited finding           | Only the Examiner role signs G1; an editor can't approve their own edit                                                    |
| Murabaha structure (G2) and the HSA ruling                                                 | Sharia board                                        | No agent holds an approval tool                                                                                            |
| Hold release (G3, built); retain (target)                                                  | Compliance officer, one signer                      | The hold-release API accepts only a Compliance token bound to the hold; a released hold never closes an alert or a finding |
| Alert disposition, second signer for high severity (target); suspicious-transaction report | Compliance officers; the MLRO files the report      | A different second Compliance user co-signs; the report stays in the bank's AML system                                     |
| Control-finding closure (outside the platform)                                             | Assurance authority; the regulator where applicable | Independent sign-off in the bank's own systems; deployment or evidence alone never closes it                               |
| Payment above the limit (G4)                                                               | Second approver                                     | The payment hub refuses any earlier signer                                                                                 |
| Stop an agent, re-arm it                                                                   | Model owner, head of trade operations               | Separate roles, each with a fresh sign-in, both journalled                                                                 |
| Agent validation and release thresholds                                                    | Model Risk, Model Oversight Committee               | Registry, pinned versions, golden sets                                                                                     |
| The six guardrails at 100%                                                                 | Chief Compliance Officer (proposed)                 | Pass or fail per phase; a breach is an incident                                                                            |
| Success measures                                                                           | Head of Wholesale Banking                           | The scorecard, from the first phase                                                                                        |
| Platform operations and policy exemptions                                                  | Head of cloud platform                              | Operating model and RACI before phase 1                                                                                    |
