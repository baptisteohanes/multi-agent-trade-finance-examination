---
title: 09 Reuse, lessons and sources
description: Where the pattern travels and where it doesn't, what to tell another architect, eight risks with their treatments, and the sources
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: reference
keywords:
  - reuse
  - lessons learned
  - risks
  - sources
estimated_reading_time: 5
---

## Where the pattern travels

Other desks with a clock and a signature:

| Desk                    | Code decides                   | Who signs          |
|-------------------------|--------------------------------|--------------------|
| Insurance claims        | Policy limits and exclusions   | Claims handler     |
| Customs brokerage       | Tariff classification and duty | Licensed broker    |
| Onboarding and KYC      | Sanctions and PEP matching     | Compliance officer |
| Supply-chain finance    | Eligibility and concentration  | Credit officer     |
| Guarantees and standbys | Expiry and amount checks       | Guarantee officer  |

When it doesn't fit:

* No regulation or policy names who decides, so an assistant that drafts is enough
* The checks can't be written down as a rulebook passage or a rule in code
* A team already meets the deadline with a checklist at low volume
* Residency rules out every model you can reach
* The answer is needed in milliseconds, as in instant-payment screening

## What we would tell another architect on Monday

1. Map decision rights before you draw agents: who decides, under which clock?
2. Write autonomy as a permission matrix, one identity per agent, with an "it can never" column.
3. Give time to a deterministic workflow: legal deadlines belong in durable timers.
4. Bind every approval to the evidence it saw, and let the system that acts verify it.
5. Enforce residency with allow-lists, and query the model catalogue in each subscription.
6. Budget for the controls your region lacks: they're components with owners and tests.
7. Plan recovery around the model, not the runtime: without an in-country model, recovery is people.

## Eight risks, each with a treatment

| Risk                      | Treatment                                                             |
|---------------------------|-----------------------------------------------------------------------|
| A wrong discrepancy call  | Examiners approve every call; releases gated on proven accuracy       |
| Hidden instructions       | Prompt Shields, strict schemas, least-privilege tools, no internet    |
| In-country model capacity | Reserve early, size for peak, rehearse the manual fallback            |
| Regulatory timeline       | Start the Central Bank non-objection file at launch: it sets the pace |
| Content licences          | License ICC and AAOIFI texts before they enter the search index       |
| Sharia board acceptance   | Co-design the memo format and evidence standard with the board        |
| Examiner skills fade      | Keep sampling checks and complex files with examiners                 |
| Reliance on one provider  | A model gateway, open export formats and a documented exit plan       |

## How it was built

A squad of agents built the prototype (researcher, lead, implementor, reviewer, Azure architect, infrastructure-as-code author, deployer, cost, security, Responsible AI and observability planners, a challenger and a scribe), governed like the solution.
Every deployment sat behind an impactful-action gate, and each decision was logged with its owner over more than 400 squad turns. It produced 364 source files, 136 test files, 52 scenario definitions checked by an oracle and 28 Bicep files. Agents propose, people approve: nothing was deployed, and nothing is paid, without a human decision.

## Sources

1. ICC, UCP 600, Arts 5, 14 and 16; ISBP 821 (2023)
2. UAE Federal Decree-Law 6 of 2025, Art 24; HSA Resolution 18/3/2018; AAOIFI Shari'ah Standards 8 and 14
3. UAE Federal Decree-Law 10 of 2025; Cabinet Resolution 134 of 2025; Cabinet Decision 74 of 2020; FATF Recommendations; CBUAE guidance on trade-based money laundering (2025)
4. CBUAE Model Management Standards, [rulebook.centralbank.ae](https://rulebook.centralbank.ae/en/entiresection/4893); CBUAE AI Guidance Note (11 February 2026)
5. CBUAE Outsourcing Regulation for Banks, Art 6, [rulebook.centralbank.ae](https://rulebook.centralbank.ae/en/rulebook/outsourcing-regulation-banks)
6. WAM news agency, CBUAE enforcement announcements, 24 June and 30 October 2026, [wam.ae](https://www.wam.ae/en/article/c3051du-cbuae-imposes-financial-penalty-aed200000000)
7. Microsoft Learn, [deployment types for Foundry Models](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/deployment-types); provisioned throughput sizing; model retirements
8. Microsoft Learn, Prompt Shields; Content Safety and Defender for Cloud regional availability
9. Microsoft Learn, [Durable Functions overview](https://learn.microsoft.com/azure/azure-functions/durable/durable-functions-overview); AI agent orchestration patterns
10. Microsoft Learn, Foundry Local on Azure Local
11. UAE Federal Decree-Law 45 of 2021 (PDPL), Arts 2, 18 and 22

Azure facts, availability and prices were checked between 3 and 29 November 2026. Regulatory points summarise the author's reading; confirm them with your Legal, Compliance and Sharia functions. Fictional scenario; not legal, regulatory or Sharia advice.
