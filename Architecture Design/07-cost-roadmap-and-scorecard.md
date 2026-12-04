---
title: 07 Cost, roadmap and scorecard
description: Target platform cost in AED, payback, cost assumptions, phases that end on evidence, the roadmap, the scorecard and the four decisions
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - cost
  - roadmap
  - KPIs
  - phases
estimated_reading_time: 8
---

## A few dirhams per document, against a fee in the thousands

Cost is set by the platform's shape, and the biggest line is reserved model capacity in the UAE. These are target-design figures; the sandbox demo's own cost is in the root [README](../README.md#cost).

| AED per month, list prices                  | 150,000 docs/yr | 300,000 docs/yr |
|---------------------------------------------|----------------:|----------------:|
| GPT-5.1 reserved deployment (50 → 100 PTUs) |          52,700 |         105,401 |
| Key Vault Managed HSM, primary and replica  |          17,158 |          17,158 |
| API Management and application gateway      |          16,798 |          16,798 |
| Document Intelligence                       |           8,263 |          16,526 |
| Hosting, databases, storage, logs           |          11,704 |          14,304 |
| **Indicative subtotal**                     |     **106,624** |     **170,187** |
| **Per document**                            |        **8.53** |        **6.81** |
| **Per presentation (≈9 documents)**         |       **76.77** |       **61.27** |

Against that, the bank earns about AED 6,000 of fee income per document today (AED 900m ÷ 150,000, fact).

The prices are illustrative Azure list prices for UAE North in USD, 23 November 2026, converted at the peg of 3.6725 AED per USD and rounded line by line. They exclude connectivity, security services, full log archiving, implementation and staff. Every price needs a quote.

* The CFO's number is the cost of one correctly examined presentation: platform, plus examiner and Sharia board time at loaded cost, plus the rework behind overridden findings, divided by presentations decided correctly, not by agent runs.
* The shared block is planned at about 38% at peak against a 60% ceiling. A burst of ten presentations in ten minutes clears in about 27 minutes, inside the 30-minute target, with little margin. Both still need validating on production documents in shadow mode.
* A one-day load test on the prototype processed 323 documents with no throttled calls (measured). It confirmed the per-document token estimate: extrapolated to 150,000 documents a year, peak load is about 38% of one 50-PTU block, and 300,000 needs two.

### Does it pay back?

| Figure                                        | Value    | Label    |
|-----------------------------------------------|----------|----------|
| Platform run cost a year, at double volume    | ≈AED 2m  | Estimate |
| Value at stake per month at full run rate     | ≈AED 33m | Estimate |
| One month of value against a year of run cost | ≈16×     | Estimate |

That is not a payback period. It leaves out the build, integration, connectivity, security services, staff and the non-objection work, and AED 400m is fee income, not margin. The build is priced in the discovery workshop, and the cost per correctly examined presentation is measured from the first week of the pilot. What would break the case: accuracy below the examiner baseline, people queues that cap volume before the agents do, or a regulatory timeline slower than the market.

### Assumptions to challenge first

Documents per presentation and the Murabaha share change the people load more than the platform cost.

| Assumption        | Value used                                                      | What moves if it's wrong                                                            |
|-------------------|-----------------------------------------------------------------|-------------------------------------------------------------------------------------|
| Volume            | 150,000 documents a year; 300,000 at double volume              | Reserved capacity and cost per document                                             |
| Presentation size | 9 documents on average (8, or 10 with Murabaha paperwork)       | Presentations a year and cost per presentation                                      |
| Murabaha share    | 50% (sensitivity 25% to 100%)                                   | Sharia board load: 18 to 60 approvals a banking day today; model capacity unchanged |
| Peak hour         | Twice the average                                               | Headroom on reserved capacity, burst delay                                          |
| Model capacity    | 50 PTUs at USD 3,444 per PTU-year reservation (term to confirm) | USD 172,200 a year; the same capacity paid by the hour costs about USD 1.03m        |
| Faster models     | GPT-5.6-sol provisions in steps of 5 PTUs instead of 50         | Could cut capacity cost, only if it passes the whole-chain evaluation               |
| Staff cost        | Held by the bank                                                | The CFO's number: cost per correctly examined presentation                          |

## Phases end on evidence, not dates

Three phases after a short preparation, so evidence of accuracy arrives before any customer is affected. Phase lengths are set in the discovery workshop, and production use needs the Central Bank's non-objection.

| Phase     | What happens                                                                                                                               | Exit                                   |
|-----------|--------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------|
| 0 Prepare | Baselines for examination time, discrepancy recall and staff cost; UAE North capacity requested                                            | Baselines and capacity                 |
| 1 Shadow  | Agents run beside examiners on one product and one corridor; they place no hold and send nothing, and record what they would have done     | Thresholds met and CBUAE non-objection |
| 2 Assist  | The exception queue opens in scope, memos go to the board, holds are released in the workflow, and all three kill-switch layers are tested | Under 4 h in scope                     |
| 3 Scale   | The release agent, then all corridors and products                                                                                         | 2× volume per examiner                 |

Six guardrails hold at 100% in every phase: the day-five deadline, the 24-hour freeze, screening, human approval, five-year evidence and UAE residency. Proposed owner: the Chief Compliance Officer. One breach is an incident, whatever the other numbers say.

## Six capabilities, each switched on by evidence

From the proof of concept to what gets built next, phase by phase. Each capability is switched on the way an agent earns its autonomy.

| Lane                      | Capability          | When       | What it is                                                                                                                                                                                  |
|---------------------------|---------------------|------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Trust the models          | Evaluation platform | Phases 0–1 | Golden sets per document type and language, the whole agentic chain rather than the bare model, every model version, and examiners adjudicating extra findings                              |
| Trust the models          | Model migration     | Phase 2    | GPT-5.1 retires in UAE North on 13 July 2027; both successors, GPT-6-sol and GPT-5.6-sol, are offered there as Regional Provisioned; nothing switches until the evaluation platform says so |
| Run it like a bank system | Advanced monitoring | Phase 2    | Traces per case and per agent, drift in confidence and precision, cost per document, and a guardrail breach pages someone as an incident                                                    |
| Reach people and systems  | Teams integration   | Phase 3    | The workbench as a Teams tab, notices and escalations in the activity feed; the signature stays in the workbench, never in a chat card                                                      |
| Reach people and systems  | MCP and APIs        | Phase 3    | Other bank systems and agents read a case's status and evidence through API Management, with the same identity checks; no gate or payment tool is ever exposed                              |
| Reach people and systems  | Embedded assistant  | Then       | One per role, inside the workbench, answering from the case and the rulebook; it explains and never signs, and its model runs in UAE North                                                  |

## What the programme is judged on

Examination time is reported as median and 90th percentile, because an average hides the slow files that put day five at risk.

| KPI (owner: Head of Wholesale Banking)                        | Today               | Target                                                                                                                       |
|---------------------------------------------------------------|---------------------|------------------------------------------------------------------------------------------------------------------------------|
| Examination time (median, p90)                                | 3–4 days            | Under 4 h                                                                                                                    |
| Discrepancy accuracy (misses, false calls)                    | Not measured        | Above examiner baseline                                                                                                      |
| AML control-finding closure (separate from alert disposition) | Findings open       | Each in-scope finding accepted by the assurance authority (and the regulator where it applies); deadlines set by bank policy |
| Screening-alert disposition                                   | Not measured        | Dispositioned ÷ raised; overdue counted separately                                                                           |
| Volume per examiner                                           | ≈600 docs/day, team | 2×, same team                                                                                                                |
| Fee income                                                    | AED 900m, capped    | +AED 400m (estimate)                                                                                                         |
| Cost per document                                             | Not measured        | Well below AED 2,700                                                                                                         |

AED 2,700 is AED 400m ÷ 150,000 added documents. The agent release thresholds are in [06](06-model-risk-and-evaluation.md#release-thresholds).

## Four decisions to start now

| Sponsor                   | Decision                                                                                                                                  |
|---------------------------|-------------------------------------------------------------------------------------------------------------------------------------------|
| Head of Wholesale Banking | Choose the pilot product and corridor, and own the success measures                                                                       |
| Chief Compliance Officer  | Sponsor the Central Bank non-objection file and the AML risk assessment of the platform; that file sets the pace, so it starts on day one |
| Sharia board              | Nominate one member to co-design the memo format and the evidence standard; the board's authority doesn't change                          |
| CRO and CIO               | Agree the validation plan and reserve UAE North capacity early, because it's finite                                                       |

The next step is a discovery workshop with all four sponsors, to set the scope, the phase lengths and the non-objection timeline. In the first 30 days: baselines for examination time, discrepancy recall and staff cost; open the non-objection file and the AML risk assessment; request UAE North model capacity and AI Search; price the build for the pilot scope.
