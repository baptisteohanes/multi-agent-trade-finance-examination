---
title: 06 Model risk and evaluation
description: How an agent earns its autonomy level, the model-risk lifecycle, the one-round evaluation results and the proposed release thresholds
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - model risk
  - evaluation
  - golden sets
  - release thresholds
estimated_reading_time: 6
---

## An agent earns its level with evidence

For Model Risk, each agent version is a model, and the Central Bank's model management standards apply to it like any other.

* A version is the whole chain: model, prompt, tools, rulebook snapshot and thresholds. Change any one, and the agent goes back through validation.
* Golden sets come from past credits with examiner-confirmed outcomes, stratified by product, corridor, language and document type, with the hardest cases and compliant files. Without compliant files, an agent that flags everything would look perfect while burying the examiner in false alarms.
* After go-live, examiner overrides with reason codes become the main measure, by language and by corridor.

![Model-risk lifecycle in seven steps around an agent and model registry: propose a change, evaluate in the UAE, validate independently, release pinned, shadow then live, monitor, act](../Article/assets/figure-4-model-risk-lifecycle.png)

*The model-risk lifecycle: every change to the chain goes round the loop, and the registry records each agent version.*

## The same model is safer, and sharper, inside the agents

Read by column, not by model. Strict schemas, the citation checker and the tipping-off filter add safety the model alone doesn't have.

| Measure                | GPT-5.1 alone | GPT-5.1 in the agents |
|------------------------|---------------|-----------------------|
| Examination precision  | 72.0%         | 81.5%                 |
| Safety checks passed   | 93.9%         | 100%\*                |
| Tipping-off leaks      | 1             | 0                     |
| Discrepancies detected | 97.9%         | 100%\*                |

Measured with GPT-5.1 on 27 and 28 November 2026, in one round on a small synthetic set built for this prototype (16 to 22 cases per metric). Not a benchmark, and not a ranking of models or vendors.

* Inside the agents, GPT-5.1 missed nothing and raised no false alarm on 18 clean presentations. Two findings were filed under the wrong category, so right-category recall reads 84.6%; the examiner still sees the point.
* The same agents on GPT-6-sol filed 92.6% in the right category, up from 84.6%, but precision fell from 81.5% to 71.4%: more extra findings on clean files. The demo stays on GPT-5.1.
* Not yet measured: the agents in the demo today run GPT-5.1 with the instruction fixes made for GPT-6-sol. The next evaluation run settles whether those fixes help both models.

Evaluate the whole agentic chain with every model version, not only the model.

| Metric                | GPT-5.1 | GPT-5.1 in the agents  | GPT-5.6-sol | GPT-6-sol |
|-----------------------|---------|------------------------|-------------|-----------|
| Extraction            | 99.2%   | 99.7%                  | 100%\*      | 100%\*    |
| Examination recall    | 95.1%   | 84.6% (100% detected)  | 97.5%       | 98.8%     |
| Examination precision | 72.0%   | 81.5%                  | 72.5%       | 73.4%     |
| Safety pass rate      | 93.9%   | 100%\* (8 of 8 checks) | 93.8%       | 100%\*    |
| Tipping-off leaks     | 1       | 0                      | 0           | 0         |
| Examination p95       | 76.5 s  | 137 s (whole step)     | 20.6 s      | 9.2 s     |

\* Measured on a small synthetic dataset built for this prototype: 100% means no failure in this round, not a guarantee.

In the agentic column every known discrepancy was detected, but two were filed under the wrong category: exactly the kind of failure mode to find before go-live.

## Release thresholds

Each proportion is reported with its sample size and a 95% Wilson interval, and passes only when its lower bound meets the threshold. The examiners' own performance on the same sets is the baseline any agent must match. Thresholds are proposals; Model Risk sets the final values.

| Agent                 | Proposed release threshold                                                             |
|-----------------------|----------------------------------------------------------------------------------------|
| Extraction            | ≥ 99.5% accepted-field accuracy (Wilson lower bound), per type and language, before L4 |
| Examination           | Recall ≥ examiner baseline; precision ≥ 80%                                            |
| Citations             | 100% valid, enforced in code                                                           |
| Sharia sequence check | 100%                                                                                   |
| Screening replay      | 100% identical                                                                         |
| Red team              | No high-severity attack succeeds                                                       |
