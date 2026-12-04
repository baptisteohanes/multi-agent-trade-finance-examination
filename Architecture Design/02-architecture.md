---
title: 02 Architecture
description: The six layers of the target design, the services chosen and set aside, and where the deployed prototype differs from the target
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - architecture
  - Microsoft Foundry
  - Durable Functions
  - API Management
estimated_reading_time: 8
---

## Agents propose, the workflow disposes

Five design decisions matter most:

* A workflow, not a supervisor agent. One Durable Functions orchestration per presentation, an explicit state graph and durable timers. A deadline can't be forgotten because it isn't in anyone's context window.
* Autonomy lives in identities. One Entra Agent ID per agent, and an agent reaches bank systems only through the MCP tools API Management gives it.
* People sign and systems verify. Each signature is a token from a hardware-held key, verified by the payment and hold-release APIs themselves.
* Code decides where the law needs one answer. Sanctions matching stays in the screening engine; the agent only normalises and explains.
* Every operation is verifiable. When the regulator asks "why?", the bank shows who proposed, who decided, when, on which evidence and under which versions.

> [!NOTE]
> The brief asks for a "transaction supervisor agent per letter of credit". There is one supervisor per letter of credit, but it's a deterministic orchestration, not a language model, because routing and legal clocks follow fixed rules. A read-only agent only narrates the case (see [03](03-workflow-agents-and-gates.md#case-summary-agent)).

## The design from above

Read the figure top-down, in six layers:

1. The people who decide, in one workbench
2. The deterministic workflow that owns state and clocks
3. The agents in Foundry Agent Service, standard setup, with state in bank-owned stores
4. The single tool door in API Management, with per-agent allow-lists, quotas and the kill switch
5. The bank's systems of record: trade finance, core banking, screening, payment hub
6. Data and evidence: journal, ledger and immutable storage, all in UAE North

![Logical architecture in six layers: people who decide, orchestration, specialist agents, AI and decision services, bank systems of record, and data and evidence, with security and governance services alongside](../Article/assets/figure-1-logical-architecture.drawio.png)

*Logical architecture of the target design.*

![Simplified architecture on Azure: evidence intake, a deterministic core with the transaction supervisor and approval service, AI-assisted examination in Microsoft Foundry, the tool gateway and MCP adapters, bank systems that act, and the accountable people](../Article/assets/figure-simplified-architecture.png)

*Simplified architecture on Azure: agents propose, a deterministic workflow disposes, accountable people sign, and the systems that move money check each signature against its evidence.*

## Services chosen, and what was set aside

Every choice has a named alternative and a reason.

| Component      | Service chosen                                                  | Why                                                          | Set aside                                  |
|----------------|-----------------------------------------------------------------|--------------------------------------------------------------|--------------------------------------------|
| Case workflow  | Durable Functions on zone-redundant Premium                     | Deterministic routing; clocks survive restarts               | A supervisor agent that plans the case     |
| Agents         | Foundry Agent Service, standard setup                           | Agent state in bank-owned stores, inside the bank's network  | Basic setup with Microsoft-managed storage |
| Agent identity | Microsoft Entra Agent ID, one per agent                         | The permission matrix becomes identities the gateway checks  | One shared application identity            |
| Tool door      | API Management with MCP tools, allow-lists, quotas, kill switch | One door, one log, one switch for every agent                | Agents calling bank systems directly       |
| Reading        | Document Intelligence via the Foundry resource                  | Fields with page positions: every finding points at the page | A vision model alone                       |
| Approvals      | Approval service, signing key in Key Vault Managed HSM          | The systems that act verify the signature themselves         | An "approved" flag in a database           |
| Models         | GPT-5.1, one shared Regional Provisioned deployment, UAE North  | Residency for inference; one 50-PTU block covers the load    | Global Standard and Data Zone Standard     |
| Evidence       | Hash-chained journal and immutable storage, sealed per case     | Each record can be verified, not only retrieved              | Application logs as the audit trail        |

## Scope

| In the design                                                                             | Deliberately out                                                                                 |
|-------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------|
| Five agents, their permissions and their controls                                         | Designing core banking, the screening engine or the payment hub: they stay the systems of record |
| The deterministic workflow, gates and legal clocks                                        | Model-based sanctions matching: the engine decides, models explain                               |
| Integration with trade finance, core banking, screening and the payment hub, through APIs | Any agent that sends a refusal, releases a hold or approves a structure                          |
| Evidence, security, operations and resilience                                             | Electronic presentations under eUCP, in the first release                                        |
| The model-risk lifecycle, from registration to retirement                                 | Customer onboarding, and the legal and contractual work (the platform produces their evidence)   |

## Target design and prototype

The prototype in [`Demo/`](../Demo/README.md) proves the control shape, not production readiness. Nothing is mocked in the control path: a static check in the build looks for any mock or stub in the service source, and tests check structured fields, never model prose.

| Real, in the control path                 | Not yet, and labelled on screen                |
|-------------------------------------------|------------------------------------------------|
| Malware scan and Document Intelligence    | Synthetic data, simulated bank systems         |
| Six GPT-5.1 agents, never scripted        | A paraphrased rulebook                         |
| Durable clocks and four human gates       | Inference in Sweden Central, not the UAE       |
| Signed tokens, verified where money moves | One region, no disaster recovery               |
| Kill switch at the gateway                | A software key, not an HSM                     |
| Hash-chained, replayable evidence         | Foundry project identities, not Entra Agent ID |

The prototype runs nine compute apps and one operations job: the workbench, the approval service, the workflow on Functions Flex with the Durable Task Scheduler, a documents service with a malware-scanning sidecar, MCP adapters, four simulated bank systems and an operations runner.
A Foundry account holds six projects, one agent each, on GPT-5.1 Global Standard deployments. API Management is the single tool door: 21 tools on 8 MCP servers, a per-agent allow-list, kill switch, rate limit and daily quota. The estate deploys with `azd up` into one resource group and is removed with `azd down`.

What changes between the prototype, the pilot and production:

| Dimension         | Prototype, today                        | Pilot (phases 1 and 2)                                  | Production (phase 3)                                                                                                                                           |
|-------------------|-----------------------------------------|---------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Data              | Synthetic only                          | One product and one corridor; shadow, then assist       | All corridors and products                                                                                                                                     |
| Region and models | Sweden Central; GPT-5.1 Global Standard | UAE North; GPT-5.1 Regional Provisioned                 | UAE North, with UAE Central for recovery; GPT-5.1's successor once it passes the whole-chain evaluation                                                        |
| Bank systems      | Simulated over one SQL database         | Real systems, agents beside examiners                   | Trade finance, core banking, screening and payment hub through APIs                                                                                            |
| Agent identity    | Foundry project managed identity        | Microsoft Entra Agent ID                                | Entra Agent ID, inventoried in Agent 365                                                                                                                       |
| Approval key      | Software key in Key Vault               | Key Vault Managed HSM                                   | Managed HSM, primary and replica                                                                                                                               |
| Kill switch       | Workflow and gateway layers             | All three layers tested                                 | Tested quarterly                                                                                                                                               |
| Recovery          | None                                    | Manual fallback rehearsed                               | Failover and failback tested                                                                                                                                   |
| Exit criteria     | Control shape proven                    | Thresholds met; CBUAE non-objection; under 4 h in scope | Volume per examiner doubled; in-scope AML control findings accepted by the assurance authority (and the regulator where it applies), alerts counted separately |

The prototype records fifteen deviations from the high-level design. The demo's own [Limitations](../README.md#limitations) section lists the ones that matter when you deploy it.
