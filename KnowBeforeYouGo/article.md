# Know before you go

## Trade finance, Islamic finance and UAE regulation: the context an architect needs before designing agentic trade finance

*About this article. This briefing is written from the author's perspective as a cloud solution architect, and the views expressed are the author's own. It isn't official Microsoft documentation, product guidance, legal advice or regulatory advice. The bank described here is fictional, and the scenario uses synthetic data only.*

*Regulatory positions were checked against public sources in October and November 2026. Treat them as a design aid, and confirm each one with your own Legal, Compliance and Sharia functions. Please read the legal notice at the end before you rely on any part of it.*

![Aerial view of a container port at sunrise with gantry cranes loading a container ship and the Dubai skyline in the background](assets/dubai-port-cover.jpeg)

*AI-generated illustration. It has no documentary value.*

> [!TIP]
> For an animated, illustrated version of this briefing, open [know-before-you-go.html](./know-before-you-go.html) in a browser.

Before you defend an architecture for agentic trade finance, you need to understand the business it serves and the rules that constrain it. A bank isn't a typical cloud customer. It holds a licence, it answers to a supervisor that can audit its suppliers, and it must be able to replay every decision years after the fact.

This briefing covers the context behind the companion article, [Autonomy is a permission, not a prompt](../Article/article.md), and the proof of concept in this repository. It explains, in order, how a bank reasons, how a letter of credit works, what Islamic finance adds, which UAE regulations apply, and which architecture principles follow from all of them. It ends with the open questions to raise with the bank and the questions a design review is most likely to ask.

## The essentials

The goal is to read faster without losing control.

| Topic                   | In short                                                                                                                                                                                  |
|-------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| The client and sponsors | A fictional Islamic bank in Dubai trading across four corridors: the UAE, Saudi Arabia, Pakistan and Türkiye. Sponsors: Head of Wholesale Banking, Chief Compliance Officer, Sharia board |
| The business            | Examining the documents of every letter of credit and Murabaha transaction against ICC rules, Sharia and sanctions                                                                        |
| The project             | Five specialised agents prepare the work; examiners, the Sharia board and Compliance keep the decisions                                                                                   |
| The constraints         | Data and inference stay in the UAE, every agent is treated as a regulated model, and every decision is provable                                                                           |

The scenario rests on four figures.

| Figure     | Meaning                                                                    |
|------------|----------------------------------------------------------------------------|
| 150,000    | Documents a year, across letters of credit and Murabaha transactions       |
| Under 4 h  | Target examination time per presentation, against three to four days today |
| 20%        | Share of transactions with at least one discrepancy                        |
| AED +400 M | Additional annual revenue if capacity doubles                              |

In the scenario, fee income is capped at about AED 900 million a year by how fast examiners can read. Doubling capacity without hiring would add roughly AED 400 million, or about 44%.

A few derived figures help frame the business case: about AED 6,000 of fees per document, an examination 18 to 24 times faster (under 4 hours against 72 to 96 hours), and roughly AED 33 million of revenue foregone for every month of delay. All of these are hypothetical assumptions of the fictional scenario, not projections.

Three forces make the timing pressing. The implementing regulations of the UAE Personal Data Protection Law (PDPL) are expected, the Central Bank of the UAE (CBUAE) has stepped up its anti-money-laundering (AML) scrutiny of trade finance since 2025, and same-day examination has become the regional benchmark.

## How a bank thinks: risk and proof

For an architect coming from other industries, a bank is first a risk-management business that operates under licence. Four traits shape every technical choice.

* The bank is regulated. Its licence comes from the CBUAE, which can audit the bank and its service providers, cloud providers included.
* The bank stays accountable. Outsourcing doesn't transfer responsibility: the bank answers for the cloud services and AI models it uses.
* The bank separates roles. The business takes the risk, Risk and Compliance control it, and Internal Audit verifies. Whoever prepares a step never approves it.
* The bank proves everything. Each decision must be explainable and replayable, with its evidence, for at least five years.

This separation is known as the three lines of defence: the business (here, trade-finance operations), the control functions (Risk, Compliance and Sharia control) and internal audit. The CBUAE generally prohibits outsourcing control functions (Outsourcing Regulation, Art 8.2) and requires access to the service provider (Art 5). The four-eyes rule means no one prepares and approves the same step. Records must be kept for at least five years (Cabinet Resolution No. 134 of 2025, Art 25).

> [!IMPORTANT]
> Every technical choice must hold up in front of an auditor. Who decided? With which version? On what evidence?

## Trade finance: the letter of credit replaces trust

A seller and a buyer far apart don't trust each other. The buyer's bank commits to paying the seller if the documents presented comply with the terms of the credit. That commitment is the letter of credit (LC), also called a documentary credit, and it's the central instrument of trade finance.

```mermaid
flowchart LR
    A["1. Contract<br/>Buyer and seller agree<br/>to pay by LC"] --> B["2. Issuance<br/>The bank issues the LC<br/>(SWIFT MT700)"]
    B --> C["3. Shipment<br/>The seller ships and receives<br/>the bill of lading"]
    C --> D["4. Presentation<br/>The seller presents B/L,<br/>invoice and certificates"]
    D --> E["5. Examination<br/>The bank checks compliance<br/>within 5 banking days"]
    E --> F["6. Payment<br/>Compliant: the bank pays<br/>Otherwise: a single refusal notice"]
    style E stroke-width:3px
```

The project acts at step 5, examination.

The vocabulary matters because the rules use it:

* The buyer is the *applicant*.
* The seller is the *beneficiary*.
* Our bank, the client, is the *issuing bank*.
* The SWIFT message that issues the credit is the MT700.

The bill of lading (B/L) is both the carrier's receipt and the title that lets its holder collect the goods. The bank can use it as collateral or, in Islamic finance, to prove that it owns the goods. For a public example of AI in this space, the proof of concept presented by Microsoft, ANZ, HSBC and Lloyds at Sibos 2025 analysed an MT700 and flagged currency and amount mismatches.

## The core of the business: documents, not goods

The examiner compares each document with the letter of credit and with the other documents presented.

| Document             | What it carries                     |
|----------------------|-------------------------------------|
| Bill of lading (B/L) | Shipment and ownership of the goods |
| Commercial invoice   | Amount, currency and description    |
| Certificates         | Origin, inspection and quality      |

A *discrepancy* is any inconsistency. Typical examples are an amount or currency that differs from the credit, a shipment after the latest permitted date, or a description that conflicts across documents. These examples come from common practice, not from the bank's statistics.

Today, 20% of transactions carry at least one discrepancy, so one transaction in five needs an examiner's judgement. That's the most delicate step to get right, and the slowest.

UCP 600 frames the examination. Under Art 5, banks deal with documents, not goods. Under Art 14(a), examination is based on the documents alone, on their face. Under Art 14(d), data doesn't have to be identical but must not conflict. ISBP 821 (2023) describes examination practice and replaces ISBP 745.

## Five ICC rules, five design requirements

Each rule from the International Chamber of Commerce (ICC) translates into a concrete design requirement.

| Rule                         | What it says                                                     | What it imposes on the design                                                                    |
|------------------------------|------------------------------------------------------------------|--------------------------------------------------------------------------------------------------|
| UCP 600, Arts 5 and 14(a)    | The bank decides on the documents alone, as they appear          | The examination agent sees only the credit and the documents; vessels and prices go to screening |
| UCP 600, Art 14(d); ISBP 821 | Data may differ but must never conflict                          | Every discrepancy cites a UCP article and an ISBP paragraph, verified in code                    |
| UCP 600, Art 14(b)           | At most five banking days after presentation                     | One clock per presentation, a calendar per place, and escalation on days 2, 3 and 4              |
| UCP 600, Art 16              | A single refusal notice listing every discrepancy, or preclusion | A complete list in one pass; the notice is sent only after the examiner agrees                   |
| ICC copyright                | No AI mining of ICC texts without written permission             | ICC and AAOIFI licences obtained before indexing the search corpus                               |

*Preclusion* (UCP 600, Art 16(f)) is the key risk. If the bank doesn't meet Art 16, either the deadline or the single-notice rule, it can no longer claim that the documents don't comply. eUCP 2.1, in force since 1 July 2023, governs electronic presentations; they're out of scope for the first version of the design.

Two design decisions follow: a deterministic workflow owns the clocks and approval gates, and the rule corpus is licensed, versioned and cited with citations checked in code.

## Islamic finance: selling instead of lending

Interest (*riba*) is prohibited, and financing must be backed by real assets. A Murabaha finances a purchase through a sale: the bank discloses its cost and margin, and the customer pays later. The Accounting and Auditing Organization for Islamic Financial Institutions (AAOIFI) defines it in Shari'ah Standard No. 8.

In an import Murabaha financed by a letter of credit (AAOIFI Standard No. 14, 3/5/2), the sequence is strict.

```mermaid
flowchart LR
    A["1. Promise to buy<br/>The customer promises to buy<br/>the goods from the bank"] --> B["2. Purchase by the bank<br/>The bank buys from the supplier<br/>and pays through the LC"]
    B --> C["3. Ownership and risk<br/>The bank owns the goods<br/>and bears their risk"]
    C --> D["4. Murabaha sale<br/>The bank sells to the customer<br/>at cost plus margin, paid later"]
```

The system checks the order of dated events. Selling before owning makes the structure non-compliant, so the check runs in code, not in a model. A bill of lading made out to the bank's order is one way to prove possession. The data model must therefore timestamp each event: promise, purchase, ownership and sale. In the design, the sequence is checked in code, the agent drafts the memo, and the Sharia board decides.

## Sharia governance: the Sharia board has the last word

Sharia governance in the UAE is layered.

| Level                            | Role                                                                                                                         |
|----------------------------------|------------------------------------------------------------------------------------------------------------------------------|
| Higher Sharia Authority (HSA)    | Attached to the CBUAE (Federal Decree-Law No. 6 of 2025, Art 24); its resolutions and fatwas bind Islamic banks              |
| AAOIFI standards                 | Mandatory minimum in the UAE since 1 September 2018 (HSA Resolution No. 18/3/2018); any deviation goes to the HSA            |
| The bank's internal Sharia board | Issues fatwas and approves every structure; internal Sharia control and internal and external Sharia audit verify afterwards |

Any deviation from AAOIFI standards goes through the HSA before the internal board approves it, and the annual Sharia report confirms compliance.

AAOIFI Standard No. 14, which covers documentary credits, sets four constraints that reach the design.

| Clause         | Requirement                                                                                     |
|----------------|-------------------------------------------------------------------------------------------------|
| 3/1/3          | No prohibited goods and no interest, even implicit (discounting)                                |
| 3/3/1          | Fees cover actual costs; the guarantee itself isn't priced                                      |
| 3/7/2 to 3/7/4 | No discounting of accepted bills and no negotiation below face value                            |
| 3/7/1          | Any credit subject to UCP carries a clause stating that Sharia prevails and no interest applies |

For the design, this means a versioned AAOIFI and HSA corpus, an agent that drafts the memo while the board signs it, and fees calculated in code without pricing the guarantee.

## The regulatory landscape: seven families of rules

Seven families of rules apply, with different legal force. Some are binding regulations (central bank, AML, PDPL). Some are standards made mandatory (AAOIFI, through the HSA). Some are contractual rules (ICC, incorporated into every credit). Others are supervisory guidance that sets expectations (the February 2026 AI guidance note, the trade-based money laundering guidance).

| Family                       | Main texts                                                                               | What it imposes                                 |
|------------------------------|------------------------------------------------------------------------------------------|-------------------------------------------------|
| Central bank and outsourcing | Decree-Law No. 6 of 2025; Outsourcing Regulation (Circular No. 14 of 2021)               | Cloud, localisation, contracts, prior approval  |
| Model risk and AI            | Model Management Standards (2022); AI guidance note of 11 February 2026                  | Inventory, validation, human oversight          |
| AML/CFT and sanctions        | Decree-Law No. 10 of 2025; Resolutions No. 134 of 2025 and No. 74 of 2020; TBML guidance | Screening, freezes, reporting, records          |
| Sharia governance            | Decree-Law No. 6 of 2025, Art 24; HSA 18/3/2018; AAOIFI Nos. 8 and 14                    | Who decides, prohibited structures              |
| ICC trade rules              | UCP 600; ISBP 821; eUCP 2.1                                                              | Examination standard, deadlines, refusal notice |
| Personal data                | PDPL (Decree-Law No. 45 of 2021); CBUAE confidentiality rules                            | Region, deployment type, logs, DPIA             |
| Payments and resilience      | AML rules for wire transfers; SWIFT CSCF; CBUAE operational risk                         | Payment controls, continuity, recovery          |

> [!WARNING]
> The law changed in 2025. Federal Decree-Law No. 6 of 2025 replaced the Central Bank law (No. 14 of 2018) from 16 September 2025, and Federal Decree-Law No. 10 of 2025 replaced the AML law (No. 20 of 2018) from 14 October 2025. Don't cite the 2018 decree-laws anymore.

A few other points are worth keeping in mind. The PDPL excludes banking data governed by its own legislation, and most sources reported its implementing regulations as still unpublished in mid-2026. The UAE Data Office was folded into the new AI and Data Authority in June 2026. The design assumes an onshore bank licensed by the CBUAE; an entity in the Dubai International Financial Centre (DIFC) or Abu Dhabi Global Market (ADGM) would change both the regulator and the data protection law.

## Central bank and cloud: a material outsourcing

The Outsourcing Regulation for Banks (Circular No. 14 of 2021, in force since 15 July 2021) almost certainly classifies the Azure platform and its models as a material outsourcing. Each requirement maps to a design response.

| Requirement           | What the regulation says                                                                                  | Design response                                                                       |
|-----------------------|-----------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------|
| Prior approval        | Material outsourcing needs board approval and the CBUAE's prior non-objection                             | The non-objection file sits on the critical path to production                        |
| Data in the UAE       | The system of record and confidential data stay in the UAE (Arts 6.1 and 6.3)                             | UAE North, with UAE Central for recovery, enforced by Azure Policy                    |
| Non-delegable control | Risk, Compliance and audit can't be outsourced (Art 8.2)                                                  | The bank operates the agents and decides; Microsoft provides the platform             |
| Right to audit        | The CBUAE has access to data and to the provider, and incidents must be notified (Arts 4 and 5)           | Financial Services Amendment, outsourcing register, alerts routed to incident process |
| Exit                  | Three exits: another provider, back in-house, or stop; on-premises isn't mandated (Standards 2.1 and 2.2) | Open formats, a model gateway, and a manual fallback inside the UAE                   |

Customer data leaving the UAE would require the CBUAE's approval and the customer's written consent (Art 6.3). On the contract side, the Microsoft Financial Services Amendment grants the regulator examination and audit rights, alongside the Data Protection Addendum. For an Islamic bank, the outsourcing itself must stay Sharia-compliant (Art 10).

### Exit strategy

The CBUAE doesn't require a return to on-premises. The Outsourcing Standards for Banks require that an outsourced activity can be transferred to another provider or back to the bank without undue delay, or stopped without significant disruption (§ 2.1, point 3), with contingency plans prepared before outsourcing (§ 2.2).

The contract guarantees access to all data, including on termination (Art 5.2), and the CBUAE can require the end of a non-compliant or overly risky outsourcing (Art 11.3). The Enabling Technologies guidelines (principle 2.19, §§ 3.66 to 3.69) expect an exit plan for each material cloud outsourcing, including a forced exit. Whatever the route, data stays in the UAE (Art 6.1).

The design answers with exports in open formats, portable Agent Framework code, models called through standard APIs, a corpus kept in source form, and an exit procedure rehearsed on a sample. Hosting open-weight models at the bank remains an exit option.

## Data residency: data and inference stay in the UAE

Residency rules translate into Azure choices.

| Region                  | Role                  | What runs there                                                                                                                               |
|-------------------------|-----------------------|-----------------------------------------------------------------------------------------------------------------------------------------------|
| UAE North (Dubai)       | Production on 3 zones | Agents on Foundry Agent Service; models on Regional Provisioned deployments; the bank's storage and indexes; immutable evidence kept 5+ years |
| UAE Central (Abu Dhabi) | Recovery only         | Copies of the data, no AI model; recovery falls back to manual examination                                                                    |

Azure Policy denies the deployment types and features that could take data out of the country:

* Global deployments
* Data Zone deployments
* Batch deployments
* Web search (Bing grounding) with customer data

Only regional deployments keep prompts and responses in the resource's geography. Global and Data Zone deployments can process them elsewhere, Batch is a Global type, and no Data Zone covers the UAE.

Abuse monitoring can store flagged prompts for human review by Microsoft. Modified abuse monitoring removes that storage (`ContentLogging=false`), and the design verifies the setting every day, so no review happens outside the UAE. The standard setup of Foundry Agent Service keeps agent state in the bank's own resources, with customer-managed keys and private networking.

> [!NOTE]
> Findings as of 5 November 2026: in UAE North, chat models were available only as Regional Provisioned deployments (GPT-4.1, GPT-5.1 and others); UAE Central had no Foundry model deployment; and creating new Azure AI Search services in UAE North was temporarily unavailable. Recheck all three before signing off the design.

## Model risk and AI: every agent is a regulated model

The CBUAE applies its Model Management Standards (2022) to every model used to make decisions: governance, data management, independent validation, performance monitoring and a model oversight committee.

The AI guidance note of 11 February 2026 adds an inventory of AI systems (including those hosted by third parties), no model outside the bank's control, updates tested before use, continuous monitoring, an immediate human stop capability (6.f), human oversight proportionate to risk (7.a and 7.b), explainability and traceability, and no excessive dependence on a single provider.

The scenario grades agent autonomy on three levels.

| Level | Meaning            | Agents                                                                                             |
|-------|--------------------|----------------------------------------------------------------------------------------------------|
| L4    | Autonomous         | Document extraction, admitted only with confidence thresholds, strict schemas and sampling         |
| L3    | Acts within limits | Sanctions screening (places freezes, never lifts them); settlement (pays after the examiner signs) |
| L2    | Recommends         | UCP 600 examination and Sharia structuring: a person approves every proposal                       |

The CBUAE expects six things of every agent:

* An inventory of all models and AI systems, with their risk level
* Independent validation before go-live and at every change
* Pinned versions, with no untested automatic updates
* Continuous monitoring of drift, bias and correction rates
* An immediate kill switch per agent, without losing the legal deadlines
* Operation outside the human loop only for low risk, which must be justified for L4

The extraction agent is L4, so the design must explicitly justify that its risk is low. Its outputs only feed decisions that people approve.

## AML/CFT and sanctions: a high money-laundering risk

Trade finance is a known channel for money laundering, and four obligations dominate.

| Obligation                     | What it requires                                                                                                                                    |
|--------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------|
| Targeted financial sanctions   | Screen against the UAE and UN lists at every update and before every transaction; freeze within 24 hours; report to the EOCN within 5 business days |
| Trade-based money laundering   | Controls on prices, quantities, routes, transshipments and dual-use goods, expected since 7 November 2025                                           |
| Suspicious transaction reports | The MLRO decides and reports to the financial intelligence unit; tipping off the customer is prohibited                                             |
| Traceability                   | Replayable results, records kept for at least 5 years, and the AML risk of new technologies assessed before launch                                  |

The 2025 AML framework rests on Federal Decree-Law No. 10 of 2025 (in force since 14 October 2025) and Cabinet Resolution No. 134 of 2025: Arts 18, 19 and 22 on reporting and tipping off, Art 23 on high-risk countries, Art 24 on new technologies and Art 25 on records.

Targeted sanctions follow Cabinet Decision No. 74 of 2020 and the EOCN and CBUAE guidance, covering the UAE local list and the UN consolidated list; the bank's policy may add the OFAC, EU and UK lists. Dual-use goods fall under Decree-Law No. 43 of 2021. The CBUAE guidance on trade-based money laundering and illicit transshipment has applied since 7 November 2025.

Enforcement is real. On 30 October 2026, the CBUAE fined the branch of a foreign bank AED 200 million and personally fined its chief executive (AED 500,000) and its MLRO (AED 300,000). In June 2026, another branch was fined AED 20 million. Neither case concerns the bank in this scenario.

## The legal deadlines: four clocks drive every file

Four clocks run on every presentation. They're workflow requirements, not model requirements.

| Clock                 | Deadline                   | Starts at                                  | If missed                                                |
|-----------------------|----------------------------|--------------------------------------------|----------------------------------------------------------|
| Examination target    | Under 4 hours              | Presentation; measured and published daily | Capacity and revenue; it's the promise made to customers |
| Asset freeze          | 24 hours at most           | A potential sanctions match                | Breach of targeted financial sanctions                   |
| Report to the EOCN    | 5 business days            | A potential sanctions match                | Regulatory breach                                        |
| Decision on documents | 5 banking days (Art 14(b)) | The day after presentation                 | No refusal possible anymore (Art 16(f))                  |

The banking-day clock uses a calendar per place of presentation. The sanctions freeze must happen without delay, within 24 hours at most.

> [!IMPORTANT]
> The clocks live in the deterministic workflow (Durable Functions), escalate on days 2, 3 and 4, and survive both a regional failover and a fallback to manual examination in UAE Central.

## Who decides what: agents prepare, people decide

Each letter of credit gets a transaction supervisor that launches the checks and tracks the clocks but never approves anything. The extraction agent structures the fields, then three specialised agents work in parallel, each handing its result to the person who owns the decision.

```mermaid
flowchart TD
    DOC["Documents presented<br/>B/L, invoice, certificates"] --> EXT["Extraction agent<br/>L4, autonomous"]
    EXT -. "Uncertain fields" .-> HUM["Human review"]
    EXT --> UCP["UCP 600 examination<br/>L2, recommends"]
    EXT --> SHA["Sharia structuring<br/>L2, recommends"]
    EXT --> SCR["Sanctions screening<br/>L3, places freezes"]
    UCP --> EXM["Examiner<br/>Approves each discrepancy"]
    SHA --> BRD["Sharia board<br/>Approves the structure"]
    SCR --> CMP["Compliance<br/>Lifts freezes (the MLRO reports)"]
    EXM --> SET["Settlement agent, L3<br/>Pays only after the examiner signs"]
```

The design defines four approval gates:

1. Gate G1: discrepancies and the refusal notice, owned by the examiner
2. Gate G2: the Murabaha structure, owned by the Sharia board
3. Gate G3: lifting a freeze, owned by Compliance
4. Gate G4: a second approval above a threshold

The suspicious transaction report stays in the AML case-management tool, out of the agents' reach and owned by the MLRO. Approvals are signed with the approver's identity and verified by the systems that act on them. No agent identity holds an approval right.

## Six architecture principles that follow from the context

Each principle answers a family of requirements and opens the high-level design.

1. Data and inference stay in the UAE. The system of record and confidential data don't leave the country.
2. Agents propose, the workflow disposes. UCP and sanctions deadlines can't depend on a model.
3. People decide, and permissions prove it. Control functions can't be delegated, not even to an AI.
4. Deterministic where the law demands consistency. Screening, the Murabaha sequence and citations are verified in code.
5. Every agent is a governed model. Inventory, validation, pinned versions and a kill switch apply to each one.
6. Evidence is a product. Each presentation produces a sealed file kept for at least five years.

These principles structure eighteen design decisions and a traceability matrix covering fifty requirements. When you defend the design, be ready to link each principle to the rule that imposes it and to the alternative you rejected.

## What remains to confirm with the bank

Eight questions change the design and belong in the discovery workshop, before the architecture is frozen.

| # | Question                                 | Why it matters                                                                                   |
|---|------------------------------------------|--------------------------------------------------------------------------------------------------|
| 1 | Which legal entity?                      | An onshore licence is assumed; a DIFC or ADGM entity would change the regulator and the data law |
| 2 | Where does the non-objection stand?      | Status with the CBUAE for Microsoft cloud, and the expected timeline for this new use of AI      |
| 3 | Which sanctions lists?                   | Beyond the UAE and UN lists: OFAC, EU, UK and the corridor countries                             |
| 4 | What does the Sharia board expect?       | Format, evidence and signature of AI-drafted memos                                               |
| 5 | Are the ICC and AAOIFI licences secured? | UCP 600, ISBP 821 and AAOIFI standards in the search index                                       |
| 6 | Which Azure capacity?                    | AI Search, provisioned model capacity and access to UAE Central                                  |
| 7 | What is the PDPL scope?                  | Data under the PDPL or under banking law, and who owns the impact assessment                     |
| 8 | Which exit strategy?                     | The CBUAE doesn't require on-premises; does the bank's own policy go further?                    |

Other open points affect sizing and integration: the number of documents per presentation and the hourly load profile, the screening engine's interface (list-version timestamps and replay), whether the payment hub and core banking can verify signed approvals, second-approval thresholds, the existing SIEM, retention beyond five years, and electronic presentations (eUCP) and electronic bills of lading.

> [!TIP]
> In front of any reviewer, separate what is established from what is assumed, and say how you'll verify it.

## Six questions you should be able to answer

A design review will probe the choices that the context forces. Prepare short answers.

### Why not a cheaper Global deployment?

Inference could leave the UAE. That would require the CBUAE's approval and the written consent of every customer. As of November 2026, a Global deployment cost roughly USD 1 per PTU-hour against about USD 2 for a regional one, but the saving doesn't survive the residency rule.

### Why doesn't AI decide on sanctions?

Sanctions results must be consistent and replayable. The deterministic screening engine decides; the model normalises names and explains matches.

### What happens after five banking days?

The bank can no longer rely on the discrepancies (UCP 600, Art 16(f)) and must honour the presentation.

### Why must the bank own the goods?

A Murabaha is a sale, and you can only sell what you own (AAOIFI Standards No. 8 and No. 14, 3/5/2).

### Does an L4 agent comply with the AI guidance note?

Yes, provided its risk stays low: confidence thresholds, strict schemas and sampling, and its outputs only feed decisions that people approve.

### What if UAE North goes down?

Availability zones absorb a zone failure, and data is recovered in UAE Central. With no model there, examination continues manually with the clocks intact.

### Bonus: must the bank be able to return on-premises?

No. The CBUAE requires a documented, executable exit: to another provider, back to the bank, or by stopping the activity without disruption, with data staying in the UAE (Outsourcing Standards for Banks, §§ 2.1 and 2.2; Outsourcing Regulation, Art 6.1). The immediate fallback is manual examination; after that, portable code and data allow the platform to be rehosted.

If pressed, recall that the CBUAE can require the end of an outsourcing (Art 11.3), which is why the exit plan is rehearsed and not only written. The design aims for a feasible exit, not a free one.

> [!TIP]
> Rephrase the question before answering it, separate the known from the assumed, and prefer "I don't know, here is how I would verify it" to bluffing.

## Glossary

| Term        | Meaning                                                                                                         |
|-------------|-----------------------------------------------------------------------------------------------------------------|
| AAOIFI      | Accounting and Auditing Organization for Islamic Financial Institutions; its standards are mandatory in the UAE |
| ADGM        | Abu Dhabi Global Market, a financial free zone with its own regulator                                           |
| B/L         | Bill of lading: proof of shipment and title to the goods                                                        |
| CBUAE       | Central Bank of the UAE, the bank's supervisor                                                                  |
| DIFC        | Dubai International Financial Centre, a financial free zone with its own regulator                              |
| Discrepancy | A document's non-compliance with the letter of credit                                                           |
| EOCN        | Executive Office for Control and Non-Proliferation, the UAE body in charge of targeted sanctions                |
| eUCP        | Supplement to UCP for electronic presentations                                                                  |
| FIU         | Financial intelligence unit, which receives suspicious transaction reports                                      |
| HSA         | Higher Sharia Authority, attached to the Central Bank                                                           |
| ISBP 821    | International Standard Banking Practice for the examination of documents (2023)                                 |
| L2, L3, L4  | Agent autonomy levels: recommends, acts within limits, autonomous                                               |
| LC          | Letter of credit (documentary credit): the bank's promise to pay                                                |
| MLRO        | Money Laundering Reporting Officer, who files suspicious transaction reports with the FIU                       |
| MT700       | SWIFT message that issues a letter of credit                                                                    |
| Murabaha    | A sale at disclosed cost plus margin, paid later                                                                |
| PDPL        | UAE Federal Personal Data Protection Law (2021)                                                                 |
| PTU         | Provisioned throughput unit for Azure models                                                                    |
| Riba        | Interest, prohibited in Islamic finance                                                                         |
| STR         | Suspicious transaction report                                                                                   |
| TBML        | Trade-based money laundering                                                                                    |
| TFS         | Targeted financial sanctions: freezing assets without delay                                                     |
| UCP 600     | ICC rules for documentary credits (2007 revision)                                                               |
| WORM        | Write once, read many: storage that can't be modified                                                           |

## Legal notice

This article describes the context of a fictional scenario. It isn't legal, regulatory, Sharia or other professional advice, and it doesn't represent Microsoft's view of how any regulation applies. The bank and every figure attributed to it are fictional and don't represent any real customer or deployment.

References to UAE law, CBUAE regulation, ICC rules and AAOIFI standards summarise the author's reading of public sources in October and November 2026. Confirm every regulatory point with your own Legal, Compliance and Sharia functions before you rely on it. Azure facts, regional availability and prices change often; recheck them before any decision.

Microsoft, Azure and the other Microsoft product names are trademarks of the Microsoft group of companies. Other product names are the trademarks of their respective owners. The cover illustration is AI-generated and has no documentary value.

## References

1. ICC, Uniform Customs and Practice for Documentary Credits (UCP 600), Arts 5, 14 and 16; International Standard Banking Practice (ISBP 821, 2023); eUCP 2.1.
2. UAE Federal Decree-Law No. 6 of 2025, Art 24; Higher Sharia Authority Resolution No. 18/3/2018; AAOIFI Shari'ah Standards No. 8 (Murabahah) and No. 14 (Documentary Credit).
3. UAE Federal Decree-Law No. 10 of 2025; Cabinet Resolution No. 134 of 2025, Arts 18, 19, 22 to 25; Cabinet Decision No. 74 of 2020 on targeted financial sanctions; Federal Decree-Law No. 43 of 2021 on dual-use goods; CBUAE Guidance on Trade-Based Money Laundering and Illicit Transshipment (2025).
4. CBUAE, Model Management Standards (2022): <https://rulebook.centralbank.ae/en/entiresection/4893>; CBUAE AI Guidance Note (11 February 2026).
5. CBUAE, Outsourcing Regulation for Banks (Circular No. 14 of 2021) and Outsourcing Standards for Banks: <https://rulebook.centralbank.ae/en/rulebook/outsourcing-regulation-banks>
6. WAM news agency, CBUAE enforcement announcement, 30 October 2026: <https://www.wam.ae/en/article/c3051du-cbuae-imposes-financial-penalty-aed200000000>
7. UAE Federal Decree-Law No. 45 of 2021 on the Protection of Personal Data (PDPL).
8. Microsoft Learn, Deployment types for Microsoft Foundry Models: <https://learn.microsoft.com/azure/foundry/foundry-models/concepts/deployment-types>
9. Microsoft Learn, Durable Functions overview: <https://learn.microsoft.com/azure/azure-functions/durable/durable-functions-overview>
