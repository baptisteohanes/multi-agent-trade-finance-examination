<h1 align="center">Agentic Trade Finance Accelerator</h1>

<p align="center">
  <strong>Agents propose. Deterministic code decides states. Humans sign. The systems that act verify.</strong>
</p>

<p align="center">
  A sandbox reference implementation of an agent-assisted trade-finance documentary-credit control flow on Azure.<br>
  Synthetic data only. Not production-ready.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-blue?style=flat" alt="License: MIT">
  <img src="https://img.shields.io/badge/status-sandbox%20demo-orange?style=flat" alt="Status: sandbox demo">
  <img src="https://img.shields.io/badge/Azure%20Developer%20CLI-azd-0078D4?style=flat" alt="Deployed with the Azure Developer CLI">
  <img src="https://img.shields.io/badge/Foundry-Agent%20Service-blueviolet?style=flat" alt="Built on Foundry Agent Service">
</p>

<p align="center">
  <a href="#what-is-this">What is this</a> ·
  <a href="#why-this-design">Why this design</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#design-documentation">Design documentation</a> ·
  <a href="#scenarios">Scenarios</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#cost">Cost</a> ·
  <a href="#limitations">Limitations</a> ·
  <a href="#more">More</a>
</p>

This repo is the companion to the article [Autonomy is a permission, not a prompt](https://techcommunity.microsoft.com/blog/azurearchitectureblog/autonomy-is-a-permission-not-a-prompt/4577802) on the Microsoft Tech Community.

* [Agentic Trade Finance](https://baptisteohanes.github.io/agentictradefinance/) tells the story, the design, the proof and the trust case as a visual site, with the recorded journeys.
* [Know before you go](https://baptisteohanes.github.io/knowbeforeyougo/) gives the trade finance, Islamic finance and UAE regulation context to read first.
* [Architecture Design](Architecture%20Design/README.md) holds the target design as Markdown files.

## What is this?

**A documentary-credit presentation is designed to pass through a control shape in which agents only propose and people and deterministic code decide.** The demo builds that shape on Azure, with simulated bank systems and a synthetic dataset. The full six-agent estate has not yet been deployed end to end (see [Limitations](#limitations)).

* Six agents on Foundry Agent Service (GPT-5.1) propose fields, discrepancy findings, a Sharia memo, a screening view, a payment instruction and a case summary
* A deterministic Durable workflow owns the states, the gates and the banking-day clocks
* Humans review and sign in one workbench with eleven persona views
* The systems that act (hold release, refusal intake, payment hub) verify signed approval tokens before they act
* Evidence is hash-chained and replayable

**How do I get started?** Read the [Quick start](#quick-start), then follow the deploy runbook.

**Is this production-ready?** No. See [Limitations](#limitations).

The word Accelerator means a starting point to study and adapt. It is not a product to run in production.

> [!WARNING]
> This is a demo for a sandbox tenant. All data is synthetic: companies, people, vessels, accounts, sanctions entries, prices and the FX table are fictional. It is not validated, not compliant and not production-ready, and it must not be deployed into a production tenant or used with real data. The full six-agent estate has not been deployed end to end. The rulebook is an original paraphrase, not a published standard. Nothing here is financial, legal, regulatory or compliance advice. It comes with no warranty and no support commitment (see [LICENSE](LICENSE)).

## The story behind: grow trade finance without delegating trust

![1796202913920](image/README/1796202913920.png)Consider a trade-finance examiner on a Monday morning. A documentary pack arrives: an invoice, a bill of lading, a certificate of origin and Murabaha contracts. The customer needs the transaction to move. The examiner must reconcile the documents. Compliance must investigate a possible name match. The Sharia board must establish whether the sequence supports the proposed structure.

Each question matters. Yet highly qualified people spend much of their time finding and assembling the evidence before they can exercise their judgement. That is the constraint this project addresses.

### A faster path to a human decision

We propose an agent-assisted trade-finance workbench that reads documents, cross-checks information and prepares evidence for the people authorised to decide.

- For the examiner, it brings discrepancies alongside the source passages and relevant rule references.
- For Compliance, it assembles screening evidence and routes potential matches for investigation. The proposed controls allow automation to place a hold—not to release one.
- For the Sharia board, it prepares a transaction-sequence analysis and a referenced memo. It does not issue a Sharia ruling.

The change is straightforward: less time assembling the file; more time judging what the file means.

### Growth and control must advance together

**For Wholesale Banking, the ambition is a same-day service and greater capacity without a proportional increase in examination headcount**. The design targets examination in under four hours and, ultimately, twice the volume with the same team. These are hypotheses to validate—not benefits we can book today.

**For the Chief Compliance Officer, speed must not create a less visible process.** The design binds approvals to the evidence reviewed, records decisions for replay and requires renewed checks when relevant evidence changes. A sanctions-list update must be able to stop a previously approved transaction.

**For the Sharia board, efficiency must strengthen—not dilute—oversight.** The board receives the supporting evidence and retains its decision-making authority. An agent’s recommendation cannot become approval simply because it sounds convincing.

Autonomy is a permission, not a prompt. The boundary must be enforced by what the system can do, not merely by what the model is told.

### Sponsor the proof, not the promise

This demo is a working proof of concept using synthetic data and simulated bank systems. It demonstrates the workflow and approval pattern; it does not establish production readiness, regulatory compliance or realised financial returns. Its current deployment also does not meet the proposed UAE production-residency requirements.

The sponsorship request is therefore for a bounded, stage-gated validation programme, jointly owned by Wholesale Banking, Compliance, Sharia governance, Technology and Model Risk.

### Success should be measured in banking terms

* Shorter end-to-end turnaround, including human review
* Discrepancy detection at least as reliable as the agreed examiner baseline
* Useful, traceable evidence for Compliance and Sharia decisions
* Demonstrated prevention of unauthorised releases and stale approvals
* A credible cost per correctly examined presentation

Progression to live use should depend on those results and the bank’s required approvals—not on the quality of a demonstration.

### The decision

**We are not asking the bank to trust AI with its judgement. We are asking it to test whether AI can make that judgement better informed, faster to exercise and easier to evidence.**

Sponsor a controlled path to greater trade-finance capacity—while keeping the authority to approve, refuse, release and rule exactly where it belongs.

## Why this design

A documentary credit must be examined within five banking days of presentation, and the rules a bank works under already say who decides each call: the examiner decides whether documents comply, the Sharia board approves structures, and only Compliance releases a sanctions hold. So the agents here only propose. A deterministic workflow holds the case and the clocks. People sign through an approval service whose key no agent can reach. The systems that move money or release holds check each signature against the evidence it covers.

**Autonomy is a permission, not a prompt.** What an agent can do is set by its identity and by the tools the gateway publishes to it, not by its instructions. An instruction hidden in a document can override a prompt. It cannot add a tool the agent does not hold.

The rules named here are a fictional scenario's reading of them, not regulatory advice.

| Agent              | Tools it holds in the demo                                                                                                                                       | It can never                                                                                       |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `tf-extraction`  | Read its own presentation's documents and layout; save extracted fields                                                                                          | Call a bank system or read another presentation (a step lease ties every call to one presentation) |
| `tf-examination` | Read the credit terms and extracted fields; search the rulebook; check citations                                                                                 | Approve or refuse: G1 is signed by the Examiner                                                    |
| `tf-sharia`      | Read transaction events and contract terms; search the Sharia corpus; check the Murabaha sequence; read goods classification                                     | Approve a structure: G2 is signed by the Sharia board                                              |
| `tf-screening`   | Read reference data; classify goods; submit to the screening engine; place a hold and raise an AML alert (each action only after the workflow's approval policy) | Release a hold: no such tool exists, and G3 is signed by the Compliance Officer                    |
| `tf-release`     | Read the approved case and the Sharia fees; submit a payment instruction (only after the workflow's approval policy)                                             | Move money itself: the payment hub verifies the signed approvals before it acts                    |
| `tf-supervisor`  | Read a case-state summary: state, gate status, clocks, counts of findings by status, pending field reviews and agent step status                                 | See names, holds, screening or alert state                                                         |

The six agents are five specialists and `tf-supervisor`, which summarises a case from a read-only projection. The case itself is run by the deterministic workflow, not by an agent.

Each agent version is meant to be treated as a model: registered, pinned, validated, run in shadow, monitored through examiner overrides, with a kill switch. The figure shows that design. The demo implements the per-agent stop and re-arm control (two of three kill-switch layers; identity disable is not implemented) and the `modelowner` persona. It does not claim the registry, the evaluation pipeline, shadow runs or periodic tests (see [Target design and prototype](Architecture%20Design/02-architecture.md#target-design-and-prototype) and [Model risk and evaluation](Architecture%20Design/06-model-risk-and-evaluation.md)).

![Workflow for one presentation, with parallel checks, four human gates and legal clocks](Article/assets/figure-3-presentation-workflow.png)

## Architecture

![Proof-of-concept deployment architecture](Article/assets/figure-simplified-architecture.png)

The Azure icons in the figure are Microsoft material. They are not covered by the MIT licence; see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

| Component                                                                                                              | What it does                                                                                                                              |
| ---------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `workbench`                                                                                                          | The only place people decide: one web app and API with eleven persona views, a bank-systems console, notices, replay, and stop and re-arm |
| `approval-service`                                                                                                   | Checks re-authentication and segregation of duties, signs approval tokens through Key Vault                                               |
| `workflow`                                                                                                           | Durable orchestration, one per presentation: states, gates, clocks, retries, agent steps and the kill switch                              |
| `docs-service`                                                                                                       | Document intake with a malware scan before any parser, Prompt Shields and Document Intelligence                                           |
| `mcp-adapters`                                                                                                       | Backend of the 8 MCP servers and 21 tools that the agents call                                                                            |
| `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub`                                    | Four simulated bank systems of record; the hold-release API, refusal intake and payment hub verify approval tokens themselves             |
| Six agents (`tf-extraction`, `tf-examination`, `tf-sharia`, `tf-screening`, `tf-release`, `tf-supervisor`) | One agent per Foundry project, on Foundry Agent Service with GPT-5.1; they propose and hold no approval                                   |
| `ops-runner`                                                                                                         | Manual-trigger job and the operator's only path to the private SQL and Blob data planes                                                   |
| API Management Developer                                                                                               | The single tool door: per-agent allow-list, kill switch, rate limit and daily quota                                                       |

Details: [architecture.md](Demo/docs/architecture/architecture.md) and the [schematics](Demo/docs/schematics/README.md).

<details>
<summary><strong>How a presentation moves</strong></summary>

<br>

A presentation moves through these states: `RECEIVED → EXTRACTED → UNDER_EXAMINATION → AWAITING_DECISIONS → CLEARED → RELEASED | REFUSED → SEALED`. Four human gates sit on the path, and each decision is signed in the workbench and verified by the system that acts on it.

| Gate | Signer             | Decision                        | What it signs off                                                                                  | Why a person                                                                                                   |
| ---- | ------------------ | ------------------------------- | -------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| G1   | Examiner           | `approve` or `refuse`       | Documentary examination, after review of every extracted field                                     | The examiner, not an agent, decides whether documents comply and approves any refusal within five banking days |
| G2   | ShariaBoard        | `approve` or `refer_to_HSA` | The Sharia board memo (Murabaha)                                                                   | Structures are approved by the Sharia board, not by an agent                                                   |
| G3   | Compliance.Officer | `release`                     | Release of a hold                                                                                  | Only Compliance can release a sanctions hold                                                                   |
| G4   | SecondApprover     | `approve`                     | Payment above USD 100,000 equivalent; the signer must not be an earlier signer of the presentation | Segregation of duties on large payments: the signer is never an earlier signer (a control the demo applies)    |

Each signature is a token bound to a hash of the evidence its signer saw, and the system that acts verifies it again. The payment hub is designed to refuse a release even when every signature is genuine if the fee quote has expired, a hold is open or its final re-screen returns a match, and the case then waits for a person. Scenario RL-3 covers this only as a partial proxy; the payment-hub check itself is not yet automated. When a fee quote expires, G4 is reopened with a fresh quote. A stored "approved" flag would not catch these cases.

The endings, the clocks and each agent's tools are described in [Workflow, agents and gates](Architecture%20Design/03-workflow-agents-and-gates.md).

</details>

## Design documentation

The target design, of which the demo implements a part, is in [Architecture Design](Architecture%20Design/README.md). The same content is on the [Agentic Trade Finance](https://baptisteohanes.github.io/agentictradefinance/) site.

| File                                                                                      | What it covers                                                                                                    |
|-------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------|
| [01 Context and decision rights](Architecture%20Design/01-context-and-decision-rights.md) | The five-day clock, who asks what, options considered, non-negotiable rules, what each agent may and can never do |
| [02 Architecture](Architecture%20Design/02-architecture.md)                               | The six layers, services chosen and set aside, target design compared with the prototype                          |
| [03 Workflow, agents and gates](Architecture%20Design/03-workflow-agents-and-gates.md)    | States, gates and clocks, approvals bound to evidence, one section per agent                                      |
| [04 Trust controls](Architecture%20Design/04-trust-controls.md)                           | Identity, signed approvals, the journal, threats, secrets, Responsible AI, AML closure, accountability            |
| [05 Resilience and operations](Architecture%20Design/05-resilience-and-operations.md)     | Zone resilience, residency, recovery options, operations targets                                                  |
| [06 Model risk and evaluation](Architecture%20Design/06-model-risk-and-evaluation.md)     | Model-risk lifecycle, evaluation results, release thresholds                                                      |
| [07 Cost, roadmap and scorecard](Architecture%20Design/07-cost-roadmap-and-scorecard.md)  | Target platform cost, payback, phases, roadmap, KPIs, decisions to start                                          |
| [08 Decisions](Architecture%20Design/08-decisions.md)                                     | The twenty design decisions and the prototype's own decision records                                              |
| [09 Reuse, lessons and sources](Architecture%20Design/09-reuse-lessons-and-sources.md)    | Where the pattern travels, lessons, risks, sources                                                                |

## Scenarios

The demo carries 52 scenarios, 23 critical and 29 best-effort. A scenario is a prepared document pack with an expected outcome that is checked on structured fields (states, gates, finding categories, holds), never on model prose.

* [Scenario catalogue](Demo/docs/scenarios.md) with tier, persona path, data trigger and expected outcome for every scenario
* [Demo-day runbook](Demo/docs/runbook/demo-day.md) with the persona-by-persona script
* [Scenario runner](Demo/docs/runbook/scenario-runner.md) for how a run is bootstrapped and read
* [Scenario definitions](Demo/data/dataset/scenarios/) that drive the dataset and the runner

The eleven personas are `tradeops`, `examiner`, `examlead`, `headops`, `sharia`, `compliance`, `approver2`, `payments`, `auditor`, `rm` and `modelowner`.

After the demo is deployed, the examiner's experience looks like this:

![HP-2 scenario - examiner experience](Assets/HP-2-user-journey.gif)

## What was measured

After having deployed the POC in Sweden Central, backed by GPT-5.1 deployments as Global, and from the dataset embedded in the repository, that you can use yourself if needed, we get the following results from a few sets of runs. They are prototype figures on synthetic data, from one run per scenario, not results from a production deployment, and they don't predict the performance of any other deployment.

![Stacked horizontal bars for scenarios HP-1, HP-2 and HP-4 showing extraction, examination and release time in seconds, with human gate sign-off shown as an open-ended green tail that is not counted](Article/assets/prototype-phase-chart.png)

*Figure 2.3. Measured agent and system time per scenario in the prototype, one run each on synthetic documents; human sign-off at the gates comes on top.*

## Quick start

You need a sandbox subscription and tenant in `swedencentral`, subscription Owner, a Global Administrator once for the deployment identity, and `OpenAI.GlobalStandard.gpt-5.1` quota of at least 750 thousand TPM free (500K for `gpt-51-general` and 250K for `gpt-51-exam`, the defaults; the regional limit is 1,000). Tools: Azure CLI 2.67 or later, Azure Developer CLI 1.12 or later, PowerShell 7.5 or later, Python 3.12, `uv`, Bicep, and Node.js 22 or later for local web tests only. See [Prerequisites](Demo/README.md#prerequisites). A first `azd up` takes about one to two hours.

> [!CAUTION]
> `azd up` against a real tenant creates billable Azure resources and real directory objects. Use a sandbox.

```powershell
# Run the pwsh lines from the repository root. Run the azd lines with -C Demo,
# because azure.yaml is in the Demo folder (or run them from inside Demo).

# Once, as the Global Administrator: preview the deployment identity, then create it
# (remove -PlanOnly). Always pass -EnvironmentName skel: the deployer principal is
# named for it and is reused for the demo environment; "demo" would create a second one.
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly

# Sign in as that identity with DEMO_AUTH_MODE=Spn (deploy runbook, step 2), then create
# the azd environment and set the values for your sandbox. Use separate Azure CLI and azd
# config folders so your own login is kept (see the runbook)
azd env new demo --subscription <SUBSCRIPTION_ID> --location swedencentral --no-prompt -C Demo
azd env set AZURE_TENANT_ID <TENANT_ID> -C Demo
azd env set AZURE_SUBSCRIPTION_ID <SUBSCRIPTION_ID> -C Demo
azd env set DEMO_TENANT_DOMAIN <TENANT_DOMAIN> -C Demo
azd env set NOTIFY_EMAIL <NOTIFY_EMAIL> -C Demo
azd env set AZURE_PRINCIPAL_TYPE ServicePrincipal -C Demo   # only when DEMO_AUTH_MODE=Spn
azd env set DEMO_SEED_ON_DEPLOY true -C Demo   # seeds for today's date: only 2026-08-31 to 2027-05-02, else the seed stops before it writes

# Compile the generated API Management policies on the policy-probe instance first
# (deploy runbook, step 4), then provision, build, deploy and create the agents
# (about 1 to 2 hours the first time; creating the policy probe can add up to 45 minutes)
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <SUBSCRIPTION_ID> -Location swedencentral -PolicyDir Demo/src/agents/build/out/policies -EvidencePath Demo/.azure/demo/apim-policy-probe.json -EnsureProbe
azd up -C Demo

# Create the scenario runner environment once, then do a dry run (no estate needed)
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Bootstrap
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Mode Dry
```

This block is a short form, not the procedure. The [deploy runbook](Demo/docs/runbook/deploy.md) has the sign-in values, the optional settings and the checks between steps. After `azd up`, the runbook creates the persona users with Temporary Access Passes, seeds the data if the deploy did not, and warms the estate. The four variables are described in [Configuration variables](Demo/README.md#configuration-variables), and the first runbook step is [step 0](Demo/docs/runbook/deploy.md#step-0-set-the-four-values-once-per-azd-environment).

Tear down with `azd down --force --purge -C Demo`, then run `Demo/scripts/hooks/verify-teardown.ps1 -EnvironmentName demo`. Details: [Teardown](Demo/README.md#teardown).

## Cost

* The idle estate costs about USD 99 per month (about USD 3.3 per day). The fixed meters, such as API Management Developer and the private endpoints, cannot be paused. The figure excludes the load balancer of the Container Apps infrastructure group (about USD 7 to 10 per month), a Container Apps environment meter that may add about USD 73 per month, and any warm demonstration window (USD 70 to 220 per month if left on).
* One presentation costs about USD 1.
* The resource-group budget is USD 300 per month. It notifies only and does not stop spending.
* Prices are Azure Retail list prices read on 2026-11-20. They are not a quote.
* Run the estate only while you demonstrate. Tear it down between sessions, and in any case after 7 days with no demo.

Details: [Cost](Demo/README.md#cost) and [cost and teardown](Demo/docs/architecture/cost-and-teardown.md).

## Repository layout

```text
Demo/                       the demo
  azure.yaml                the azd project
  infra/                    Bicep infrastructure
  src/                      services, six agents and the workbench
  data/                     synthetic dataset, generator and SQL schema
  scripts/                  operator scripts (identity, Entra, hooks, agents, seed, smoke)
  tests/                    end-to-end scenario runner
  docs/                     architecture, decision records, runbooks, schematics, scenarios
LICENSE                     MIT licence for the original code, scripts and text
SECURITY.md                 how to report a vulnerability
THIRD-PARTY-NOTICES.md      terms of bundled third-party material
```

The [folder map](Demo/README.md#folder-map) lists every part in more detail.

## Limitations

* Warm-up latency was measured on a warm estate only.
* The resource-group budget teardown and the live job-log stream token are implemented and unit-tested only.
* One critical scenario (RL-5) is evidenced by unit tests only.
* Disaster recovery is not built yet
* A Fabric Real-Time Intelligence overlay is design only and not built yet.

**Where the demo differs from the target design.** The design targets a bank in the UAE. This demo differs from it in these ways, which [Target design and prototype](Architecture%20Design/02-architecture.md#target-design-and-prototype) and [Known limitations and open items](Demo/README.md#known-limitations-and-open-items) record in full:

* Inference runs on Global Standard deployments in Sweden Central, outside the UAE, not on regional provisioned capacity
* The approval key is software-protected in Key Vault, not HSM-backed
* Evidence storage is not write-once locked yet, and records are JSON, not PDF/A
* API Management is the Developer tier, with no SLA
* The estate is one region, with no zone redundancy, no disaster recovery and no backup beyond the SQL default point-in-time restore

Do not use it with real customer data, in any production or regulated setting, or to claim compliance.

<details>
<summary><strong>Test status and documentation notes</strong></summary>

<br>

Test status, as seen in the authors' environment. Do not read "the repository is tested" as "every suite passes anywhere".

* Passing, using existing virtual environments (the locked install was not proven on Windows ARM64): the service test suites under `Demo/src/` (Python), the dataset generator tests, the PowerShell suites, the Bicep build of `Demo/infra/main.bicep` and the workbench web tests.
* Two tests in `Demo/tests/e2e/tests/test_mapping.py` fail. They assert different presentation dates, and the pack catalogue gives every pack the same date.
* One of 94 tests in `Demo/scripts/agents` fails without the `requests` package.
* `test_dual_use_policy` in `Demo/src/agents/tests` needs the workflow runtime and `tfdemo_common` on the module path.
* `Demo/infra/tests/Test-ApimPolicies.ps1` and `Demo/infra/tests/Test-ArmValidate.ps1` are Azure-facing and need parameters.
* `Demo/scripts/hooks/Test-OpsRunnerIsolation.ps1` is a live check that needs a provisioned estate.

Documentation notes:

* Model evaluation results are summarised in [Model risk and evaluation](Architecture%20Design/06-model-risk-and-evaluation.md).

</details>

## More

| What you need                          | Start here                                                                                                                                                                 |
|----------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Deploy the estate                      | [Deploy runbook](Demo/docs/runbook/deploy.md)                                                                                                                              |
| Run a demonstration                    | [Demo-day runbook](Demo/docs/runbook/demo-day.md)                                                                                                                          |
| Run the scenarios                      | [Scenario runner](Demo/docs/runbook/scenario-runner.md)                                                                                                                    |
| Fix a problem                          | [Troubleshooting](Demo/docs/runbook/troubleshooting.md)                                                                                                                    |
| Tear down                              | [Teardown guide](Demo/docs/runbook/teardown.md)                                                                                                                            |
| Understand why it is designed this way | [Why this design](#why-this-design)                                                                                                                                        |
| Read the target design                 | [Architecture Design](Architecture%20Design/README.md) and the [Agentic Trade Finance site](https://baptisteohanes.github.io/agentictradefinance/)                         |
| Understand the design                  | [Architecture](Demo/docs/architecture/architecture.md), [interfaces](Demo/docs/architecture/interfaces.md), [security posture](Demo/docs/architecture/security-posture.md) |
| Browse the scenarios                   | [Scenario catalogue](Demo/docs/scenarios.md)                                                                                                                               |
| Report a vulnerability                 | [SECURITY.md](SECURITY.md)                                                                                                                                                 |

To contribute or ask a question, open an issue or pull request on [the project repository](https://github.com/baptisteohanes/multi-agent-trade-finance-examination). Contributions are handled on a best-effort basis, and there is no support commitment.

## Built on and attribution

The Microsoft Azure architecture icons in the schematics are Microsoft material and are not covered by the MIT licence. Their terms are on the [Azure icons page](https://learn.microsoft.com/azure/architecture/icons/). The other bundled third-party material (DejaVu fonts and Fluent UI System Icons) and ClamAV (GPL-2.0, imported by image digest and not redistributed) are described in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). Azure and Foundry Agent Service are names of their owners.

## Licence

[MIT](LICENSE) for original code, scripts and text. Third-party material is excluded, see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
