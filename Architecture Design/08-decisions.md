---
title: 08 Decisions
description: The twenty design decisions of the target architecture and the decision records the prototype adds
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: reference
keywords:
  - architecture decisions
  - ADR
estimated_reading_time: 3
---

## Twenty design decisions

Each decision was recorded with the alternatives considered and what the bank accepts in return. The files in this folder explain the reasoning behind the ones that shape the design most; the last column points to them.

| #   | Decision                                                              | Where it's explained                                                                           |
|-----|-----------------------------------------------------------------------|------------------------------------------------------------------------------------------------|
| 1   | Keep every store and every inference in the UAE                       | [05 Residency](05-resilience-and-operations.md#residency-covers-inference-not-only-data)       |
| 2   | Models only on Regional Provisioned in UAE North, versions pinned     | [02 Services](02-architecture.md#services-chosen-and-what-was-set-aside)                       |
| 3   | Foundry Agent Service, standard setup, inside the bank's network      | [02 Services](02-architecture.md#services-chosen-and-what-was-set-aside)                       |
| 4   | A deterministic workflow owns state, clocks and gates                 | [03 Orchestration](03-workflow-agents-and-gates.md#durable-orchestration)                      |
| 5   | Every human decision is a signed approval that systems verify         | [04 Signing](04-trust-controls.md#signed-by-people-verified-where-it-acts-provable-afterwards) |
| 6   | One identity per agent, only the tools its autonomy allows            | [04 Identity](04-trust-controls.md#identity-who-may-call-what-checked-at-every-hop)            |
| 7   | Extraction earns L4 with confidence routing, schemas and sampling     | [03 Extraction](03-workflow-agents-and-gates.md#document-extraction-agent)                     |
| 8   | A licensed, versioned rulebook; every citation verified in code       | [03 Examination](03-workflow-agents-and-gates.md#ucp-600-examination-agent)                    |
| 9   | Sanctions matching stays deterministic; models explain                | [03 Screening](03-workflow-agents-and-gates.md#sanctions-and-goods-screening-agent)            |
| 10  | Murabaha sequencing in code; the agent drafts, never decides          | [03 Sharia](03-workflow-agents-and-gates.md#sharia-structuring-agent)                          |
| 11  | Payments released outside the SWIFT zone, through a verifying API     | [03 Release](03-workflow-agents-and-gates.md#release-and-settlement-agent)                     |
| 12  | Evidence as a product: one sealed record per presentation             | [04 Signing](04-trust-controls.md#signed-by-people-verified-where-it-acts-provable-afterwards) |
| 13  | Private endpoints only, one controlled exit                           | [04 Secrets](04-trust-controls.md#where-are-the-secrets)                                       |
| 14  | Keys, operator access and support under the bank's control            | [04 Secrets](04-trust-controls.md#where-are-the-secrets)                                       |
| 15  | Minimise personal data; privacy rules configurable                    | [04 Responsible AI](04-trust-controls.md#responsible-ai)                                       |
| 16  | Run every agent as a governed model                                   | [06 Model risk](06-model-risk-and-evaluation.md#an-agent-earns-its-level-with-evidence)        |
| 17  | Zone failure, in-country recovery, a manual fallback with live clocks | [05 Resilience](05-resilience-and-operations.md#three-zones-under-every-box)                   |
| 18  | Outsourcing evidence and an exit path built in                        | [05 Residency](05-resilience-and-operations.md#residency-covers-inference-not-only-data)       |
| 19  | People decide only in the workbench, inside Teams                     | [07 Roadmap](07-cost-roadmap-and-scorecard.md#six-capabilities-each-switched-on-by-evidence)   |
| 20  | Make every operation provable                                         | [04 Signing](04-trust-controls.md#signed-by-people-verified-where-it-acts-provable-afterwards) |

## Decisions the prototype adds

The prototype adds seven architecture decision records of its own:

* Per-agent Foundry projects
* One kill-switch writer
* The app boundary
* The gateway tier and quota
* The approval-token trust model
* Private networking under policy
* The deployment identity
