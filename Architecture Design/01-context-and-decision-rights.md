---
title: 01 Context and decision rights
description: Why the bank should act, who asks what, the options considered, the non-negotiable rules and what each agent may and can never do
author: Baptiste Ohanes
ms.date: 2026-12-04
ms.topic: concept
keywords:
  - trade finance
  - decision rights
  - permissions
  - autonomy levels
estimated_reading_time: 8
---

## A documentary credit in five steps

A letter of credit replaces trust between a buyer and a seller who may never meet. The bank promises to pay against documents, not goods, and the clock starts the day they are presented.

1. The buyer asks its bank to issue a letter of credit in favour of the seller.
2. The bank promises to pay the seller against documents that comply with the credit.
3. The seller ships the goods and presents the documents: bill of lading, invoice, certificates.
4. The bank examines the documents, with at most five banking days to decide.
5. The bank pays, or refuses once, listing every discrepancy in a single notice.

In Islamic trade finance the bank doesn't lend: it buys the goods and sells them on at cost plus a disclosed profit (Murabaha). You can only sell what you own, so the order matters: promise, purchase, possession, sale. The design checks that sequence in code, not with a model. [Know before you go](https://baptisteohanes.github.io/knowbeforeyougo/) covers the background.

## One courier pack, three owners

Mariam, a fictional examiner, works in a team that handles 150,000 trade documents a year across four corridors: the UAE, Saudi Arabia, Pakistan and Türkiye. On one Monday file, three questions surface, and the law gives each one to a different person.

| Question on the file                                                                    | Who decides      |
|-----------------------------------------------------------------------------------------|------------------|
| "Rice" on one document, "Basmati rice 1121" on another                                  | The examiner     |
| The consignee's name appears with two spellings: one man or two?                        | Compliance       |
| The Murabaha sale contract is dated a day before the bill of lading to the bank's order | The Sharia board |

One file, three people the law says must decide. That division shapes the whole design.

## The problem

The bank has the customers. What holds back fee income is how fast people can read. At three to four days per file, routine work already uses most of the five banking days that UCP 600 allows.

| Figure                                       | Value    | Label    |
|----------------------------------------------|----------|----------|
| Documents a year (about 600 per banking day) | 150,000  | Fact     |
| Examination time per transaction             | 3–4 days | Fact     |
| Transactions with at least one discrepancy   | 20%      | Fact     |
| Fee-income ceiling a year                    | AED 900m | Fact     |
| Fee income at stake per month of delay       | ≈AED 33m | Estimate |

Sharia board reviews add delay, and Compliance findings already cite inconsistent AML screening.

## The answer in one table

Specialist agents on Microsoft Foundry in UAE North; a workflow, not a model, that holds the case and its legal clocks; and named people who keep every regulated decision. Proved in shadow mode first.

| Measure           | Today    | Target                                     |
|-------------------|----------|--------------------------------------------|
| Time per file     | 72–96 h  | Under 4 h (18 to 24 times faster)          |
| Volume, same team | 1×       | 2× (about 1,200 documents per banking day) |
| Fee income        | AED 900m | AED 1.3bn (+AED 400m a year, +44%)         |

All three are targets to validate in the pilot, not a forecast.

## Each sponsor asks a different question

A single green "compliant" light would hide too much. Each person in the governance room judges a different number and gets their own evidence.

| Who                       | Their question                                                                   | What the design gives them                                                                                                                                                |
|---------------------------|----------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Head of Wholesale Banking | Twice the volume, same team, same-day service?                                   | An exception queue instead of every page; under four hours per file (target)                                                                                              |
| Chief Compliance Officer  | Does this fix the AML findings? Are holds fast? Does nothing tip off a customer? | One matching authority, replayable results with list versions, re-screening on every list change, a tipping-off filter; alerts and findings closed and counted separately |
| Sharia board              | Do memos carry the evidence we need, and do we still decide?                     | Memos with the sequence check and AAOIFI citations; approval stays with the board, always                                                                                 |
| Model Risk                | Can we stop any agent at once, and show it was validated?                        | A registry, release thresholds, override rates by language and corridor, a tested kill switch                                                                             |
| Chief Financial Officer   | What does one correctly examined presentation cost?                              | Platform, model capacity and staff time per presentation, not per agent run                                                                                               |
| Document examiners        | Less routine reading, more judgement?                                            | Evidence assembled beside every page                                                                                                                                      |

## Why agents

Five features make this an agent problem rather than a reporting, automation or staffing problem:

* Unstructured inputs: bills of lading, invoices and certificates from four corridors, each issuer with its own layout and language
* Written rules: UCP 600, ISBP 821, AAOIFI Standards 8 and 14, and every call must cite the rule it rests on
* Parallel checks: examination, Sharia and screening run side by side and must meet before a decision
* Hard clocks: five banking days under UCP 600, a sanctions freeze within 24 hours, an EOCN report in five days
* Actions, not answers: a hold, a memo, a refusal or a payment, and some are reserved for named people

The last one matters most. Because the outcomes are actions, autonomy must be designed, not prompted.

## Options considered

The useful question isn't "how autonomous could it be?" but "where does autonomy fit in a process the law has already divided?"

| Option                                                      | What it gives                                                               | Why it was set aside                                                                                                             |
|-------------------------------------------------------------|-----------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------|
| Hire more examiners                                         | Capacity in line with headcount                                             | Misses the same-team goal; consistency still varies by examiner                                                                  |
| Templates, rules and RPA                                    | Fixed fields and deterministic checks                                       | Breaks on varied multilingual layouts and can't judge ISBP consistency; rules stay where they're strong, in the screening engine |
| A chat assistant                                            | Faster reading for one examiner                                             | One person, one question at a time; no parallel checks, clocks or approvals                                                      |
| A specialist UCP product                                    | A quick route to UCP 600 checks                                             | Must prove AAOIFI coverage and UAE residency; can still plug in as a tool behind the gateway                                     |
| One capable autonomous agent                                | Simplest to demo                                                            | The law already names who decides each call, and the Central Bank treats every agent as a model in its own right                 |
| Specialist agents, a deterministic workflow and human gates | Parallel checks, enforced clocks and permissions, people on every exception | Recommended. Needs model-risk governance, in-country model capacity and the Central Bank's non-objection                         |

## Each rule closes off a tempting design

Before choosing a single service, the design lists what the bank can't negotiate. Each row rules out at least one tempting design, and the agents follow from the list.

| Rule                                                                                     | Source                                                              | Design excluded                                                          |
|------------------------------------------------------------------------------------------|---------------------------------------------------------------------|--------------------------------------------------------------------------|
| An examiner decides compliance; one refusal within five banking days                     | ICC UCP 600, incorporated in the credit                             | An agent that sends a refusal; a clock that lives in a model's context   |
| The Sharia board approves structures, against AAOIFI                                     | UAE Federal Decree-Law 6 of 2025                                    | An agent that approves a Murabaha sequence                               |
| Only Compliance releases a sanctions hold; only the MLRO decides on a suspicious report  | UAE Decree-Law 10 of 2025; Cabinet Decision 74 of 2020              | A screening agent with a release tool; a status message that tips off    |
| Every agent is a model: registered, validated, monitored, switchable off at once         | CBUAE Model Management Standards                                    | Models that update themselves; a prompt change without a validation gate |
| Confidential customer data stays in the UAE, including what a model reads                | CBUAE Outsourcing Regulation Art 6; PDPL; bank policy for inference | Global and Data Zone model deployments                                   |
| A sealed trail of every proposal, decision and evidence version, kept five years or more | UAE AML law; bank policy for the hash chain                         | Logs an administrator can rewrite                                        |

Law goes into the structure, where no prompt can reach it: an identity that lacks a tool, a check in code. Policy goes into configuration, which the bank can change without a release.

## What each agent may do, and can never do

A level is only a label until it becomes a permission. The "never" column is what no instruction, injected or genuine, can make an agent do, because its identity has no tool for it.

| Agent                         | Level                                    | It may                                                                            | It can never                                                             | Who decides                                     |
|-------------------------------|------------------------------------------|-----------------------------------------------------------------------------------|--------------------------------------------------------------------------|-------------------------------------------------|
| Document Extraction           | L4 once thresholds are met; L2 otherwise | Read its own presentation; write fields with confidence and page position         | Read another presentation, call bank systems, see screening or approvals | The examiner reviews fields under the threshold |
| UCP 600 Examination           | L2                                       | Read the credit and fields; search the licensed rulebook; run the citation check  | Read screening data, send messages or approve                            | The examiner                                    |
| Sharia Structuring            | L2                                       | Read contracts and events; search AAOIFI and HSA texts; run the sequence check    | Approve a structure, change fee rules or templates                       | The Sharia board                                |
| Sanctions and Goods Screening | L3                                       | Submit parties, vessels and goods to the engine; place a hold; raise an AML alert | Release a hold, read alert outcomes, contact the customer                | Compliance and the MLRO                         |
| Release and Settlement        | L3                                       | Read the approved case; get fees; submit to the payment API                       | Hold SWIFT credentials, submit without valid approvals, change amounts   | The signers, verified by the payment hub        |

L2 recommends and a person decides. L3 acts within limits set in code and by signed approvals. L4 acts within automated checks, and its output still feeds a decision a person signs.

> [!NOTE]
> A hidden instruction can override a prompt. It can't conjure a missing permission.
