---
title: Architecture design
description: Index of the target architecture design for agentic trade-finance examination, with a reading order and the evidence labels used throughout
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: overview
keywords:
  - architecture
  - trade finance
  - agents
  - design
estimated_reading_time: 3
---

## What this folder holds

The target design behind the demo: a fictional UAE Islamic bank that wants to examine documentary credits faster without delegating any regulated decision to a model. The demo in [`Demo/`](../Demo/README.md) implements part of this design on synthetic data; [02 Architecture](02-architecture.md#target-design-and-prototype) lists where the two differ.

The same material is published as a visual site, with animations and recorded journeys:

* [Agentic Trade Finance](https://baptisteohanes.github.io/agentictradefinance/), the story, design, proof, trust case and ask
* [Know before you go](https://baptisteohanes.github.io/knowbeforeyougo/), the trade finance, Islamic finance and UAE regulation context to read first
* [Autonomy is a permission, not a prompt](https://techcommunity.microsoft.com/blog/azurearchitectureblog/autonomy-is-a-permission-not-a-prompt/4577802), the article on the Microsoft Tech Community

## Reading order

| File                                                                | What it covers                                                                                                        |
|---------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------|
| [01 Context and decision rights](01-context-and-decision-rights.md) | The five-day clock, the examiner ceiling, who asks what, options considered, non-negotiable rules, permissions        |
| [02 Architecture](02-architecture.md)                               | The six layers, the figures, services chosen and set aside, target design compared with the prototype                 |
| [03 Workflow, agents and gates](03-workflow-agents-and-gates.md)    | States, gates and clocks, the Tuesday scene, and one section per agent                                                |
| [04 Trust controls](04-trust-controls.md)                           | Identity, signed approvals, the journal, threats, hallucination, secrets, Responsible AI, AML closure, accountability |
| [05 Resilience and operations](05-resilience-and-operations.md)     | Zone resilience, residency, recovery options, operations targets and telemetry                                        |
| [06 Model risk and evaluation](06-model-risk-and-evaluation.md)     | The model-risk lifecycle, the evaluation results and the release thresholds                                           |
| [07 Cost, roadmap and scorecard](07-cost-roadmap-and-scorecard.md)  | Target platform cost, payback, phases, roadmap, the path to production and the KPIs                                   |
| [08 Decisions](08-decisions.md)                                     | The twenty design decisions and the prototype's own decision records                                                  |
| [09 Reuse, lessons and sources](09-reuse-lessons-and-sources.md)    | Where the pattern travels, what to tell another architect, and the sources                                            |

## How to read the numbers

Every figure in these files carries one of these labels, so you always know what kind of claim you're reading.

| Label    | Meaning                                    |
|----------|--------------------------------------------|
| Fact     | The scenario, the law or the public record |
| Target   | A design objective to test, not a result   |
| Measured | The prototype, on synthetic data, one run  |
| Estimate | Arithmetic on the scenario's figures       |

> [!IMPORTANT]
> The bank, the examiner and every figure attributed to the bank are fictional, and all data is synthetic. Regulatory points summarise the author's reading of public sources in late 2026; confirm each one with your own Legal, Compliance and Sharia functions. Azure facts, availability and prices change often: check them again before any decision. Nothing here is legal, regulatory or Sharia advice.
