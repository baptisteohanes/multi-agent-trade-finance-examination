---
title: 05 Resilience and operations
description: Zone resilience inside UAE North, residency for inference, recovery options without a model in the recovery region, and how the platform is run
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - resilience
  - availability zones
  - disaster recovery
  - data residency
  - operations
estimated_reading_time: 7
---

## Three zones under every box

The everyday failure is a datacentre, not a region. Every component the bank configures runs across UAE North's three availability zones. Foundry's agents, models and Document Intelligence are managed by Microsoft inside the region, and Entra ID is global.

### People decide, money moves (in series)

| Component              | Role                                      | Zones   | SLA     |
|------------------------|-------------------------------------------|---------|---------|
| Application Gateway v2 | Entry for people                          | 3 zones | 99.95%  |
| Examiner workbench     | App Service, Premium v3                   | 3 zones | 99.95%  |
| Approval service       | Container Apps                            | 3 zones | 99.95%  |
| Key Vault Managed HSM  | Approval keys                             | 3 zones | 99.99%  |
| Case orchestration     | Durable Functions, Premium                | 3 zones | 99.95%  |
| Azure SQL Database     | Business Critical, case state and journal | 3 zones | 99.995% |
| Evidence vault         | Blob Storage, ZRS                         | 3 zones | 99.9%   |
| Microsoft Entra ID     | Sign-in and step-up                       | Global  | 99.99%  |

### AI-assisted examination (can fail without stopping a decision)

| Component             | Role                             | Zones              | SLA    |
|-----------------------|----------------------------------|--------------------|--------|
| API Management        | Premium, intake and tool gateway | 3 zones            | 99.99% |
| Foundry Agent Service | Five agents                      | In-region, managed | 99.9%  |
| Foundry Models        | GPT-5.1, Regional Provisioned    | In-region, managed | 99.9%  |
| Document Intelligence | OCR and Prompt Shields           | In-region, managed | 99.9%  |
| Azure AI Search       | 3 replicas, the rulebook         | 3 zones            | 99.9%  |

### The arithmetic

* In series, availabilities multiply: `A = A1 × A2 × … × An`.
* Three zones in parallel give `A = 1 − (1 − a)³`. One zone at 99.9% gives 99.9999999% in theory; zones aren't fully independent, so the SLA is what counts.

| Path                                | Availability           | What it means                                                                                                |
|-------------------------------------|------------------------|--------------------------------------------------------------------------------------------------------------|
| Decision path, 8 SLAs multiplied    | 99.68%                 | A contractual floor of about 28 hours a year, at most                                                        |
| With the AI path in series, 13 SLAs | 99.27%                 | But an AI outage parks the step in the manual queue, the examiner works by hand, and the clocks keep running |
| Design target                       | 99.9% in banking hours | Measured as a service-level objective in the pilot, not inherited from SLAs                                  |

The SLAs are published Azure figures for the zone-redundant configuration (fact), to confirm against the SLA for Online Services at contract time. The 99.9% target comes from the design's non-functional requirements. Not in the chain: the network (hub firewall, ExpressRoute with two circuits) and the bank's own systems, which add their own figures.

## Residency covers inference, not only data

The Central Bank's outsourcing regulation keeps confidential customer data in the UAE, and the bank extends that rule to what a model reads. Data zones don't cover the Gulf, so production runs in UAE North and a policy allows only regional deployment types. That also limits which models the bank can choose.

| Option               | What it means                                                                                                                                                                                                                  |
|----------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| UAE North only       | Regional deployments, enforced by policy. Containers wouldn't change the picture: they move the agent loop, not the model.                                                                                                     |
| Recovery is people   | Without an in-country model in the recovery region, a named incident authority declares recovery mode, agents stop at the workflow flag, and examiners decide on a recovery workbench with the clocks still running. Untested. |
| Or AI on Azure Local | Agents and inference in the bank's own UAE data centre: a real alternative, and a second platform to run and validate. Only the bank's own assessment can tell whether it's worth it.                                          |

![Recovery alternatives for a UAE North outage: option A, a manual failover to UAE Central where examiners work without AI, and option B, agents and inference on AKS on Azure Local in the bank's UAE data centre](../Article/assets/figure-dr-1-recovery-alternatives.png)

*Two recovery alternatives for a UAE North outage.*

![Option A in six phases: declare, fail over, recovery mode, UAE North returns, fail back, re-arm and close, showing what the incident authority, platform team, examiners and data do in each phase](assets/figure-dr-2-failover-and-failback.webp)

*Option A: declare, fail over, work in recovery mode, fail back. The clocks never stop.*

## Run it like a bank system

The legal limits are non-negotiable; the other targets come from the high-level design and are to be confirmed with the bank.

| Measure                       | Target       | Basis  |
|-------------------------------|--------------|--------|
| Examination, per presentation | Under 4 h    | Target |
| Agent preparation, p95        | ≤ 30 min     | Target |
| Decision deadline             | Day 5        | Law    |
| Sanctions freeze              | ≤ 24 h       | Law    |
| Kill switch takes effect      | Next step    | Target |
| Availability in banking hours | 99.9%        | Target |
| Recovery point                | Under 15 min | Target |
| Evidence retention            | 5+ years     | Target |

Telemetry:

* Application logs carry no prompt or response content and stay in UAE North.
* Foundry agent tracing goes to Application Insights, and every journal entry carries the Foundry run ID.
* Security signals go to a separate Sentinel workspace.
* API Management gateway logs are mandatory, because Foundry reports a gateway 401 or 403 as a 400 or 424.

Incidents:

* A guardrail breach is investigated as an incident.
* When a model is unavailable or saturated, work queues or goes to the manual queue, never to another region.
* The prototype already proves the per-agent daily quota, the gateway kill switch, and clocks that keep running when an agent stops.
