---
title: Agentic Trade Finance demo
description: What the demo is and is not, how it is built, how to deploy and present it, what it costs and how to tear it down
ms.topic: overview
keywords:
  - trade finance
  - agentic workflow
  - azure developer cli
  - foundry agent service
estimated_reading_time: 12
---

## What this demo is

A documentary-credit presentation is designed to pass through the control shape of the high-level design; the walking skeleton proves part of this (see the last section of this page, "Gaps and open items"). Documents are malware-scanned, checked for prompt injection and read by Document Intelligence. Six GPT-5.1 agents on Foundry Agent Service propose fields, discrepancy findings, a Sharia memo, a screening view, a payment instruction and a case summary. A deterministic Durable workflow owns states, gates and banking-day clocks. Humans review and sign in one workbench with eleven persona views. The systems that act (hold release, refusal intake, payment hub) verify ES256 approval tokens, signed through Key Vault, before they act. Evidence is hash-chained and replayable.

The estate deploys with `azd up` into one resource group in `swedencentral` and leaves with `azd down --force --purge` plus a standalone Entra removal.

> [!IMPORTANT]
> Demo posture, synthetic data only. Storage, Key Vault and SQL are reachable only through private endpoints (an organisational policy requires it). Foundry, API Management, Communication Services, Durable Task Scheduler, the container registry and the application ingress are public and protected by Entra ID and managed identity. The demo is not validated, not compliant and not production-ready, and it is never described that way.

## What this demo is not

* The bank systems are simulated. Trade finance, core banking, screening and the payment hub are real services with their own APIs, schemas and rules, driven by a synthetic dataset. They are data-driven adapters over one SQL database with one schema per system, not connections to a bank
* Nothing is mocked inside the control path. The malware scan, Document Intelligence, the models, Key Vault signing, the approval-token checks and the kill switch at the gateway are the real services, and a static cross-check (`X-no-mocks`) looks for any mock, stub or demo-clock marker in the service source
* Model output is never scripted. Scenario expectations are checked on structured fields (states, gates, finding categories and clauses, holds), never on model prose
* The rulebook is a demo paraphrase keyed to clause numbers, not the ICC or AAOIFI text, and the FX rates are synthetic fixed values
* A persona cannot be signed in by a script. Every human decision is signed in an interactive session, so the tenant's MFA requirement applies to each persona. The personas satisfy it with a **Temporary Access Pass** (a multi-use pass, 30 days by default, issued by `New-EntraUsers.ps1 -IssueTap`), not an authenticator: the tenant blocks the registration of security info, and no Conditional Access exclusion is needed ([deviations O9](docs/architecture/deviations.md))

### Fifteen deviations from the high-level design

The complete register, with the reason and the label text for each item, is [Demo/docs/architecture/deviations.md](docs/architecture/deviations.md). The labels are:

1. Agent threads are stored by Microsoft (Foundry Basic setup), not in bank-owned stores
2. The workflow runs on Flex Consumption: no zone redundancy, no always-ready instances
3. Single region, no zone redundancy, no disaster recovery
4. No Application Gateway, WAF, Firewall, ExpressRoute or PIM
5. API Management Developer tier: no SLA, not for production (the per-agent daily quota is implemented and proven)
6. Per-agent identity is a Foundry project managed identity, not Entra Agent ID
7. Bank systems are simulated systems of record in one SQL database with separate schemas
8. Kill switch layers 1 and 2 only (workflow flag and gateway named value); identity disable is not implemented
9. Private endpoints for Storage (blob, queue, table), Key Vault and SQL by policy; other services public behind Entra ID and managed identity
10. The approval key is software-protected, not HSM; evidence is not WORM-locked and not PDF/A; Global Standard inference runs outside the UAE
11. Malware signatures are as of the image build date, shown in the UI (ClamAV freshness label)
12. Dormant opt-in, off by default: a password-flow (ROPC) smoke client exists only when created with `-IncludeSmokeClient` and is used only with the `ropc-optin` signing method and a Conditional Access exclusion; the default estate has none. By default gate decisions in test runs are signed by a person in a recorded session
13. The refusal acknowledgement is a digest bound to the signed refusal decision, not a signature of the receiving system
14. Leftover Foundry agent identities are removed by a tenant administrator, not by the teardown scripts
15. The deployment can run as a certificate service principal with tenant-wide directory permissions, acceptable only in a sandbox tenant

Related honesty labels shown with them: bank-systems console data are role-scoped by the workbench and the simulated systems do not re-check the persona yet; some cross-system reads go through narrow database views; the `prompt=login` re-authentication shows the step-up pattern but does not prove MFA; Teams and Outlook are replaced by the workbench and real ACS email.

Seven build and operations deviations (O1 to O7, no workbench label) were decided during the walking skeleton and are listed in the same register: the demo runs warm during a demonstration window (O1), the ClamAV image is imported into the estate registry by pinned digest before the first provision (O2), the Foundry account name is salted per estate (O3), the resource groups carry the tenant governance policy opt-out tags (O4), a standing policy-probe API Management compiles the MCP policies before a provision (O5), the operator-side Python clients pin their TLS key-exchange groups (O6), and the skeleton harness can keep its estate between runs (O7).

## Architecture overview

![Logical and component view](docs/schematics/01-context-components.svg)

Nine compute apps and one operations job run in one VNet-integrated Container Apps environment and one Flex Functions app:

* `workbench`, the only place people decide (SPA and API, eleven persona projections, bank-systems console, notices, replay, stop and re-arm)
* `approval-service`, which checks step-up and segregation of duties and signs through Key Vault
* `workflow`, the Durable orchestration on Functions Flex with Durable Task Scheduler Consumption
* `docs-service` with a ClamAV sidecar, `mcp-adapters` (21 tools on 8 MCP servers) and four simulated bank systems
* `ops-runner`, a manual-trigger job and the operator's only path to the private SQL and Blob data planes
* a Foundry account with six projects (one agent each) and two GPT-5.1 Global Standard deployments at 250K TPM each
* API Management Developer, the single tool door with per-agent allow-list, kill switch, rate limit and daily quota

Read the architecture in this order:

* [architecture.md](docs/architecture/architecture.md), what the demo shows, flows, state machine, deployment, identity and what Gate G0 proved
* [interfaces.md](docs/architecture/interfaces.md), the authoritative contracts
* [resource-table.md](docs/architecture/resource-table.md), every Azure resource with its SKU and parameters
* [security-posture.md](docs/architecture/security-posture.md), endpoints, keys, roles and accepted demo risks
* [cost-and-teardown.md](docs/architecture/cost-and-teardown.md), the priced idle estate, guardrails and the teardown checklist
* [ADR-001 to ADR-007](docs/adr/README.md), the seven architecture decisions

The five schematics (draw.io and Mermaid sources and SVG exports, plus PNG exports of 01 and 02) are described in [docs/schematics/README.md](docs/schematics/README.md):

* [01 logical and component view](docs/schematics/01-context-components.svg)
* [02 tool call and auth chain](docs/schematics/02-tool-call-auth-chain.mermaid.svg)
* [03 presentation state machine](docs/schematics/03-presentation-state-machine.svg)
* [04 deployment and resources](docs/schematics/04-deployment-resources.svg)
* [05 identity, roles and trust](docs/schematics/05-identity-roles-trust.svg)

## The eleven personas

Each persona is an Entra user `tf.<short>@<tenant domain>` holding one workbench app role. Passwords are shown once on the console when the users are created and are never stored, except in the operator-only DPAPI-protected file that the dormant smoke-client opt-in (`-IncludeSmokeClient`) writes (and in the credentials e-mail you opt into with `-MailCredentials`). **Each persona signs in with a Temporary Access Pass** (`New-EntraUsers.ps1 -IssueTap`: one multi-use pass per persona, 30 days by default, shown once and optionally e-mailed with its expiry); the script creates the group `tf-demo-personas`, and only with `-AllowTapPolicyChange` changes the tenant TAP policy, which teardown restores ([deploy runbook, step 6](docs/runbook/deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass); [deviations O9](docs/architecture/deviations.md)). The handoff of the personas to the presenter is in the [deploy runbook](docs/runbook/deploy.md#persona-handoff).

| Persona    | Entra app role         | What the persona does in the demo                                      |
|------------|------------------------|------------------------------------------------------------------------|
| tradeops   | TradeOps.Officer       | Registers presentations, records refusal issuance                      |
| examiner   | Examiner               | Reviews every extracted field, signs gate G1                           |
| examlead   | ExamTeamLead, Examiner | Works the deadline queue, second checker for edited findings           |
| headops    | HeadTradeOps           | Sees queue and KPIs, stops and re-arms agents                          |
| sharia     | ShariaBoard            | Reads the board memo, signs gate G2, records the HSA ruling            |
| compliance | Compliance.Officer     | Reviews holds, signs gate G3 (hold release)                            |
| approver2  | SecondApprover         | Signs gate G4 for payments above USD 100,000                           |
| payments   | PaymentsOps            | Sees the exception list, attempts manual release under the same checks |
| auditor    | Auditor.ReadOnly       | Opens the replay and export, read only                                 |
| rm         | RelationshipManager    | Sees neutral status only                                               |
| modelowner | ModelOwner             | Stops an agent                                                         |

## Folder map

* [azure.yaml](azure.yaml), the azd project (8 Container Apps and 1 Function app, hooks in `scripts/hooks`)
* [infra/](infra/main.bicep), subscription-scoped Bicep and the [what-if known-noise list](infra/what-if-known-noise.md)
* [src/](src/), the services: `workbench`, `approval-service`, `docs-service`, `mcp-adapters`, `workflow`, `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub`, `common` and the six agents with their skills in `src/agents`
* [data/](data/dataset/README.md), the synthetic dataset, its [generator](data/generator/README.md) and the [SQL schema](data/schema/README.md)
* [scripts/](scripts/hooks/README.md), the operator scripts:
  * [identity](scripts/identity/README.md), the certificate deployment service principal
  * [entra](scripts/entra/README.md), app registrations, persona users, removal
  * [hooks](scripts/hooks/README.md), azd hooks, `ops-runner`, warm-up, `verify-teardown`
  * [agents](scripts/agents/README.md), Foundry agent deployment
  * [seed](scripts/seed/README.md), seed, reset and directory sync
  * [smoke](scripts/smoke/README.md), the scenario runner wrapper
  * [skeleton](scripts/skeleton/README.md) and [probes](scripts/probes/README.md), the walking-skeleton harness and the earlier Gate G0 probes
* [tests/e2e](tests/e2e/README.md), the end-to-end scenario runner
* the model benchmark that compares candidate models on this synthetic dataset lives outside the demo, in the separate model evaluation
* [docs/](docs/architecture/architecture.md), architecture, ADRs, schematics, the [runbook](docs/runbook/README.md) and the [scenario catalogue](docs/scenarios.md)

## Prerequisites

| Tool                      | Version       | Used for                                                                                                           |
|---------------------------|---------------|--------------------------------------------------------------------------------------------------------------------|
| Azure CLI (az)            | 2.67 or later | ARM, Graph and role calls; certificate login of the deployment identity needs 2.67 (interactive mode runs on 2.60) |
| Azure Developer CLI (azd) | 1.12 or later | azd up, azd down and the hooks (azure.yaml requires 1.12)                                                          |
| PowerShell (pwsh)         | 7.5 or later  | every script under Demo/scripts                                                                                    |
| Python                    | 3.12          | hook venv, seed and runner tests, dataset generator                                                                |
| uv                        | current       | hash-pinned virtual environments and the workflow package build                                                    |
| Node.js                   | 22 or later   | local SPA tests and builds only (the image build runs in ACR)                                                      |
| Bicep                     | current       | az bicep install, used by what-if and azd provision                                                                |

If `azd` is installed per user (for example under `%LOCALAPPDATA%\Programs\azd`), add that folder to `PATH` in the window that deploys. A non-English Windows locale can change number and date formats: the scripts format numbers and dates with the invariant culture, so do not change that.

You also need:

* a sandbox subscription (`AZURE_SUBSCRIPTION_ID`) in a sandbox tenant (`AZURE_TENANT_ID`), region `swedencentral`
* Owner on the subscription, and a Global Administrator once for the deployment identity bootstrap
* `OpenAI.GlobalStandard.gpt-5.1` quota of at least 500 (thousand TPM) free (two deployments at 250K each; the regional limit is 1,000)
* a mailbox for the budget alerts and the demo notices (`NOTIFY_EMAIL`), and the tenant's initial domain (`DEMO_TENANT_DOMAIN`, for the persona user names)

## Configuration variables

The demo carries no tenant ID, subscription ID, tenant domain or mailbox of its own. Four settings describe your sandbox. Every script reads them from the process environment first and then from the azd environment file (`Demo/.azure/<env>/.env`, which git ignores), and stops with the exact `azd env set` command when one is missing, malformed or still a `<placeholder>`.

| Variable | Meaning | Read by | Set it with | If it is unset |
|----------|---------|---------|-------------|----------------|
| `AZURE_TENANT_ID` | ID of the sandbox tenant (a GUID) | the hooks, the Entra and identity scripts, the probes, the skeleton and the e2e runner | `azd env set AZURE_TENANT_ID <TENANT_ID> -e <env>` | the tenant guard cannot run: hooks stop before their first Azure call |
| `AZURE_SUBSCRIPTION_ID` | ID of the sandbox subscription (a GUID) | the same scripts, plus `azd` itself | `azd env set AZURE_SUBSCRIPTION_ID <SUBSCRIPTION_ID> -e <env>` | the subscription guard cannot run: hooks stop before their first Azure call |
| `DEMO_TENANT_DOMAIN` | initial domain of the tenant, `<name>.onmicrosoft.com` | persona user names (`tf.<persona>@<domain>`), the smoke and e2e runners | `azd env set DEMO_TENANT_DOMAIN <TENANT_DOMAIN> -e <env>` | user creation falls back to the tenant's own default domain where Graph answers; the runners stop and ask for it (or `--upn-domain`) |
| `NOTIFY_EMAIL` | mailbox for budget alerts and the demo notices | the skeleton runner and the Entra user script | `azd env set NOTIFY_EMAIL <NOTIFY_EMAIL> -e <env>` | the runner stops in its `Env` phase |

Set them once per azd environment (`demo`, `skel`), or export the same names in the shell for one session. For example: `azd env set AZURE_TENANT_ID <TENANT_ID> -e demo`.

The automated tests need none of this. Each PowerShell suite dot-sources `scripts/testing/DemoTestSettings.ps1`, which assigns clearly fake values (reserved example domain, all-zero GUID prefixes), and the Python suites set fake values in their `conftest.py` before any import. `scripts/hooks/Test-OpsRunnerIsolation.ps1` is a live check and reads your own azd environment.

## Quick start

The full procedure, with checks after every step, is the [deploy runbook](docs/runbook/deploy.md). In short:

```powershell
# 1. One time, as the Global Administrator: the certificate deployment identity (details: scripts/identity/README.md). The deployer principal of this repository is tf-demo-deployer-skel and is reused for the environment demo, so ALWAYS pass -EnvironmentName skel (-EnvironmentName demo would create a second principal). Re-run it on an existing principal to ADD the three Graph permissions of the persona Temporary Access Pass (-PlanOnly lists them)
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel

# 2. In the window that deploys: sign in as that identity. Read appId, thumbprint and pemPath from Demo/.azure/skel/deployer-principal.manifest.json (the exact commands are in the deploy runbook, step 2; use separate AZURE_CONFIG_DIR and AZD_CONFIG_DIR folders to keep your own login), set DEMO_AUTH_MODE=Spn, then create the environment
azd env new demo --subscription <SUBSCRIPTION_ID> --location swedencentral --no-prompt
azd env set AZURE_TENANT_ID <TENANT_ID>
azd env set AZURE_SUBSCRIPTION_ID <SUBSCRIPTION_ID>
azd env set DEMO_TENANT_DOMAIN <TENANT_DOMAIN>
azd env set NOTIFY_EMAIL <NOTIFY_EMAIL>
azd env set DEMO_SEED_ON_DEPLOY true

# 3. Compile the generated MCP policies on the policy-probe API Management (creates it the first time), then provision, build, deploy, create the agents
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <SUBSCRIPTION_ID> -Location swedencentral -PolicyDir Demo/src/agents/build/out/policies -EvidencePath Demo/.azure/demo/apim-policy-probe.json -EnsureProbe
azd up

# 4. Create the 11 persona users and their Temporary Access Passes in the service-principal window (passes are shown once; -PlanOnly first prints the tenant TAP policy change), then sync, warm up, sign in
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <your mailbox> -IssueTap -PlanOnly
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <your mailbox> -IssueTap -AllowTapPolicyChange -MailCredentials
pwsh -File Demo/scripts/seed/Sync-UserDirectory.ps1 -EnvironmentName demo
azd env set DEMO_WARM true; azd provision          # the demonstration window runs warm (six apps at one replica)
pwsh -File Demo/scripts/hooks/warm-up.ps1 -EnvironmentName demo
azd env get-value SERVICE_WORKBENCH_URI
```

The deployment sign-in block in [deploy runbook, step 2](docs/runbook/deploy.md#step-2-create-the-deployment-identity-once) re-reads the manifest, so it survives a certificate rotation. `-MailCredentials` e-mails the persona table (passwords and passes, in clear text, an accepted demo risk) to the admin mailbox; without it the values are only shown on the console.

Plan the time: APIM Developer creates slowly (tens of minutes), so a first `azd up` takes about one to two hours. Each persona signs in with its Temporary Access Pass at its first sign-in and at every step-up ([deploy runbook](docs/runbook/deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass)). Then sign in to the workbench URL as `tf.tradeops@<domain>` (choose *Use a Temporary Access Pass instead* and enter the pass) and register a presentation with the prepared scenario pack `HP-1`. To run the scenario catalogue, create the runner environment once with `pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Bootstrap`; it also installs the hash-pinned Playwright browser driver for the headed persona sign-in ([scenario runner](docs/runbook/scenario-runner.md)). After the demonstration, `azd env set DEMO_WARM false` and `azd provision`, or tear down.

## Running a demonstration

* [Demo-day runbook](docs/runbook/demo-day.md): persona-by-persona script, rejection scenarios, stop and re-arm, replay, console, reset between demos
* [Scenario catalogue](docs/scenarios.md): all 52 scenarios with tier, persona path, data trigger, expected outcome and runner coverage
* [Scenario runner](docs/runbook/scenario-runner.md): `Run-Scenarios.ps1` modes, sign-in and the reading of results
* [Troubleshooting](docs/runbook/troubleshooting.md): masked APIM errors, 429, cold start, stale agents, Agent ID residue

## Cost

| Item                                                                           | Price basis                                   | Per month                            |
|--------------------------------------------------------------------------------|-----------------------------------------------|--------------------------------------|
| API Management Developer, 1 unit                                               | USD 0.0658 per hour, no SLA, cannot be paused | about USD 48                         |
| Five private endpoints                                                         | USD 0.01 per hour each                        | about USD 36.50                      |
| Five private DNS zones                                                         | USD 0.50 per zone per month                   | about USD 2.50                       |
| Container Registry Basic                                                       | USD 0.1666 per day                            | about USD 5                          |
| Log Analytics and Application Insights                                         | 1 GB daily cap                                | about USD 5                          |
| SQL serverless while paused, Key Vault, storage, ACS, Flex, scale-to-zero apps | per use                                       | about USD 2                          |
| Idle total                                                                     |                                               | about USD 99 (about USD 3.3 per day) |

* A presentation costs about USD 1 (low 0.54, base 1.13, high 3.30). A full 52-scenario run is about 26 presentation-equivalents, about USD 29 at base
* The model capacity of 250K TPM per deployment has no standing cost: Global Standard bills per token, so capacity is a rate ceiling
* SQL vCore time dominates a working session while the database is awake (it auto-pauses after 60 minutes); a session of a few hours adds a few dollars to the idle rate
* The demonstration window runs warm (`DEMO_WARM=true`): the six warm apps add about USD 0.10 to 0.30 per hour, about USD 70 to 220 a month if forgotten, so set it back to `false` after each window
* The policy-probe API Management in `rg-tfdemo-policyprobe` (Consumption, outside the estate) costs about nothing while idle, because it never receives a gateway call
* The development runs of the walking-skeleton harness (an estate kept between runs, then torn down) cost about USD 20 to 25 in total, read from Cost Management
* The Container Apps infrastructure resource group bills a load balancer, about USD 7 to 10 more per month. Two meters are still to be read at the preflight; if the Container Apps environment management meter bills a Consumption-only environment, idle rises by about USD 73 per month
* The resource-group budget is USD 300 per month with actual alerts at 50, 80 and 100 percent and a forecast alert at 100 percent. It notifies only and cost data lags 8 to 24 hours. With four demo days a month, expect the forecast alert
* Prices are Azure Retail list prices read on 2026-11-20, not a quote. The measured and estimated cost of the walking-skeleton attempts is in [cost-and-teardown.md](docs/architecture/cost-and-teardown.md)

APIM Developer, the private endpoints and the other fixed meters cannot be paused. Run the estate only while demonstrating: tear it down between demo sessions, and in any case after 7 days with no demo.

## Teardown

```powershell
azd down --force --purge          # predown deletes the Foundry agents, postdown purges and removes the Entra objects
pwsh -File Demo/scripts/hooks/verify-teardown.ps1 -EnvironmentName demo
```

If `azd down` stops part-way, run `Demo/scripts/entra/Remove-EntraObjects.ps1` on its own, then `verify-teardown.ps1`. Foundry-created Agent ID objects that remain need a Global Administrator or Agent ID Administrator. The resource-group budget survives the group delete; `postdown` deletes it (check it once by hand until that has run live, [teardown guide, step 2](docs/runbook/teardown.md#step-2-verify)). When the demo is finished for good, remove the policy-probe API Management with `Demo/infra/tests/Test-ApimPolicies.ps1 -RemoveProbe`, then the deployment identity with `Remove-DeploymentPrincipal.ps1`. The checklist and the order are in the [teardown guide](docs/runbook/teardown.md).

## Known limitations and open items

* The walking skeleton passed all eleven of its gate checks with the extraction agent only, on an estate that was kept between runs and then torn down. The final estate has not yet been deployed end to end with all six agents, and the scenario runner has not been run against a deployed estate
* Warm-up latency was measured on a warm estate only; the first request after a SQL auto-pause without a warm-up is not tested (deviation O1). The share of `needs_human` extraction outcomes is an extraction-quality item that still needs a measurement on the full estate
* The resource-group budget teardown and the live job-log stream token are implemented and unit-tested but not yet proven live
* RL-5 is evidenced by the payment hub's unit tests (`evidence: unit-test`: the scenario cannot run from outside the estate), so the critical scenario verdict can at best be PASS_WITH_GAPS, not PASS; the in-estate run stays open
* The extraction agent's output schema still accepts a null `extraction_result_id` with `processing_status: "saved"`; the workflow refuses that output as `NOT_SAVED` ([interfaces §6.2c](docs/architecture/interfaces.md#62c-extraction-output-rule-and-post-check-new-dev-079))
* Not every automated suite passes in every environment: some need Azure access, extra packages or parameters, and two end-to-end tests in `tests/e2e/tests/test_mapping.py` fail today (the pack catalogue gives every pack the same presentation date). The details are under "Known test status" in the [repository front page](../README.md)
