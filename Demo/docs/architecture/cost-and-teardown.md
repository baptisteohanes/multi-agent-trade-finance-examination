---
title: Demo cost and teardown
description: What the agentic trade finance demo costs while idle and in use, the guardrails that keep spend low, and how to remove the estate completely
ms.topic: reference
---

Most of the demo's cost is fixed: it accrues while the estate exists, whether or not anyone uses it. Tear the estate down between demonstration sessions.

| Figure               | Value                                                                                                        |
| -------------------- | ------------------------------------------------------------------------------------------------------------ |
| Idle estate          | About USD 99 per month (USD 3.3 per day), plus about USD 7 to 10 for the Container Apps infrastructure group |
| Warm demo window     | About USD 0.25 to 0.75 per hour on top of the idle cost                                                      |
| One presentation     | About USD 1.13 (range USD 0.54 to 3.30)                                                                      |
| Full 52-scenario run | About USD 29                                                                                                 |
| Budget               | USD 300 per month, with email alerts                                                                         |
| Teardown             | About 45 minutes, one command, then an automated verification                                                |

Prices are Azure Retail list prices in USD, read in November 2026. They are not a quote or a negotiated price. Budgets only send alerts: nothing stops spending automatically, so the guardrails in [§4](#4-guardrails) and the teardown rule in [§5](#5-operating-rule) matter.

## 1. Fixed cost while the estate exists

| Item                                   | Price                   | Per month (730 h) | Note                                                                                                                                 |
| -------------------------------------- | ----------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| API Management Developer, 1 unit       | USD 0.0658 per hour     | USD 48.03         | The largest fixed cost. No SLA; cannot be paused; creating or deleting it takes tens of minutes                                      |
| Private endpoints (5)                  | USD 0.01 per hour each  | USD 36.50         | Blob, queue, table, Key Vault and SQL. Data processed costs USD 0.01 per GB, negligible here                                         |
| Private DNS zones (5)                  | USD 0.50 per zone       | USD 2.50          | Queries are negligible                                                                                                               |
| Container Registry Basic               | USD 0.1666 per day      | USD 5.07          | Plus storage beyond the included amount                                                                                              |
| Log Analytics and Application Insights | About 2 GB per month    | About USD 5       | Capped at 1 GB per day                                                                                                               |
| SQL serverless, paused                 | Storage and backup only | About USD 1.30    | Only while auto-pause works; see [§4](#4-guardrails)                                                                                 |
| Virtual network, subnets, NSGs         | No charge               | USD 0             |                                                                                                                                      |
| Everything else at rest                | Per use                 | Under USD 1       | Key Vault, storage, Communication Services, Durable Task Scheduler, Functions, Container Apps at zero replicas, the `ops-runner` job |
| Idle total                             |                         | About USD 99      | API Management is about 48 %; private endpoints and DNS zones about 39 %                                                             |

A few things live outside the estate and cost nothing or almost nothing: the Consumption-tier API Management that checks the tool policies before each deployment (it receives no traffic, so it costs about USD 0; see the [probe README](../../infra/probe/README.md)), the deployment service principal, and the subscription's deployment records.

### 1a. Optional settings that add cost

Two Bicep parameters would add standing cost. Both are off by default because the demo works without them.

| Setting                       | Adds                                                                | Per month       | When you would need it                                                    |
| ----------------------------- | ------------------------------------------------------------------- | --------------- | ------------------------------------------------------------------------- |
| `natGateway=true`             | NAT gateway and a static public IP, plus USD 0.045 per GB processed | About USD 36.50 | Only if the platform or a policy removes default outbound internet access |
| `foundryPrivateEndpoint=true` | One more private endpoint and three DNS zones                       | About USD 8.80  | Only if a policy forces the Foundry account to be private                 |

### 1b. Charges to watch

* The infrastructure resource group that the Container Apps platform creates (`rg-cs22demo-<env>-sdc-cae`) holds a load balancer and a public IP. They bill to the subscription, adding about USD 7 to 10 per month. The platform deletes the group with the environment.
* Azure publishes a Container Apps "Environment Management Hour" meter at USD 0.10 per hour. Microsoft documentation says it applies only to Dedicated workload profiles, and the demo uses the Consumption profile only. If it nevertheless bills this environment, idle cost rises by about USD 73 per month. Check Cost Management the day after a deployment.
* Microsoft Defender for Cloud plans are set at subscription level, not by the demo. They add a few cents per day while the estate exists.
* The Container Apps "Environment Private Endpoint" meter applies only to a private endpoint on the environment itself. The demo has none, so this meter must read zero.

### 1c. The warm demo window

Before a demonstration, the operator sets `DEMO_WARM=true` and runs the warm-up script. Six apps (`docs-service`, `mcp-adapters` and the four simulated bank systems) then keep one replica running, so nothing has to start from cold during a tool call.

| State                              | Cost on top of the idle estate          |
| ---------------------------------- | --------------------------------------- |
| Six warm apps                      | About USD 0.10 to 0.30 per hour         |
| SQL online (until it pauses again) | About USD 0.26 to 0.29 per hour         |
| Warm estate, SQL paused            | About USD 0.25 to 0.45 per hour, all in |
| Warm estate, SQL online            | About USD 0.50 to 0.75 per hour, all in |

Left warm for a whole month, the warm apps alone would add about USD 70 to 220. Set `DEMO_WARM=false` and run `azd provision` at the end of each demonstration window, or tear down. A teardown resets the setting by itself.

During a working session, SQL compute time is the main cost: about two thirds of a session's spend. Every run that touches the database restarts its 60-minute auto-pause timer.

### 1d. Fabric overlay (optional, not built)

The Fabric Real-Time Intelligence overlay described in the [architecture](architecture.md#12-optional-extension-fabric-real-time-intelligence) is a design, off by default. These figures are design estimates on a 720-hour month, and several meters are still to be confirmed by a lab test.

| Item                                             | While the capacity is paused | While it runs             | Note                                                                      |
| ------------------------------------------------ | ---------------------------- | ------------------------- | ------------------------------------------------------------------------- |
| Fabric capacity, F2 or F4 (USD 0.19 per CU-hour) | Storage only                 | USD 0.38 or 0.76 per hour | Left running for a month by mistake: about USD 274 (F2) or 547 (F4)       |
| Event Hubs namespace, Basic                      | USD 10.80 per month each     | USD 0.015 per hour        | Keeps billing while the capacity is paused. Standard tier would double it |
| Event Hubs Capture                               | USD 72 per month if on       |                           | Always off                                                                |
| Eventhouse hot cache                             | USD 0.26 per GB-month        |                           | Expected under 1 GB                                                       |
| Guard Logic App and alert rules                  | About USD 6 per month        |                           | Suspends a forgotten capacity                                             |

| Scenario                                              | Extra cost per month         |
| ----------------------------------------------------- | ---------------------------- |
| Overlay idle (capacity paused, two namespaces, guard) | About USD 24                 |
| Planned use (32 running hours)                        | About USD 29 (F2) or 41 (F4) |
| Worst case allowed by the guardrails                  | About USD 130                |

Even the dashboard alone needs a running capacity, so the overlay is never free.

## 2. Variable cost

| Item                            | Price basis                                                                                      | Per presentation (low / base / high) |
| ------------------------------- | ------------------------------------------------------------------------------------------------ | ------------------------------------ |
| GPT-5.1 tokens, Global Standard | Per million tokens: USD 1.25 input, 0.12 cached input, 10 output (reasoning bills as output)     | Included in the total                |
| Document Intelligence layout    | About USD 10 per 1,000 pages; results are cached by document hash, so a rerun does not pay again | Included in the total                |
| Runtime                         | SQL compute, containers, Functions, Durable Task Scheduler, logs, email, private endpoint data   | USD 0.02 / 0.05 / 0.15               |
| Total per presentation          |                                                                                                  | USD 0.54 / 1.13 / 3.30               |

A full run of the 52 test scenarios is about 26 presentations' worth of work, so about USD 29 at the base estimate. These are estimates; a complete presentation has not yet been measured end to end.

The model deployments have a throughput limit (`gpt-51-general` 500K tokens per minute, 750K in the `demo` environment; `gpt-51-exam` 250K), but Global Standard bills per token. A higher limit therefore costs nothing while idle; it only prevents rate-limit errors on large calls. Together the two deployments use the whole regional quota of 1,000K tokens per minute.

## 3. Estimates for a demonstration period

| Period                                                             | Estimate                                                                                                  |
| ------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| Idle month                                                         | About USD 99, plus USD 7 to 10 for the infrastructure group, plus USD 73 if the environment meter applies |
| Warm demo window                                                   | About USD 0.25 to 0.75 per hour                                                                           |
| Three weeks, low (idle, few runs)                                  | About USD 150                                                                                             |
| Three weeks, base (idle, four demo days, two full scenario runs)   | About USD 200 to 290                                                                                      |
| Three weeks, stress (environment meter on, 48 presentations a day) | About USD 940, plus about USD 1.13 for each further presentation                                          |
| Add a full 52-scenario run                                         | About USD 29                                                                                              |
| Add the NAT gateway (three weeks)                                  | About USD 25 (not expected)                                                                               |
| Add the Fabric overlay (per month)                                 | About USD 29 to 41 planned; up to about USD 130                                                           |

The base case, counted item by item for 21 days:

| Item                                             | USD                                                    |
| ------------------------------------------------ | ------------------------------------------------------ |
| Idle estate                                      | 68.3                                                   |
| Infrastructure group load balancer and public IP | 6.9                                                    |
| Four warm windows of 8 hours                     | 24.0                                                   |
| Two full scenario runs                           | 58.0                                                   |
| 40 live presentations (10 per demo day)          | 45.2                                                   |
| Total                                            | About 202 (about 253 if the environment meter applies) |

The higher figure of USD 290 leaves room for items this count does not include, such as extra SQL online time and Defender for Cloud.

The resource-group budget is USD 300 per month. It sends email alerts at 50, 80 and 100 % of actual cost and at 100 % of forecast cost, and cost data lags 8 to 24 hours. A month with four demo days can reach the forecast alert, especially if the environment meter applies. The Fabric design proposes raising the budget to USD 500 when the overlay is built, keeping an alert at USD 300, and adding a separate USD 60 budget for the overlay. Even then, its worst case would not fit under USD 500 if both the higher base estimate and the environment meter apply, which is why the overlay's cost must be measured before it is built.

## 4. Guardrails

All guardrails are Bicep parameters, listed in the [resource table](resource-table.md#5-parameters-mainbicepparam-defaults).

| Guardrail              | Setting                                                                                                                                   | What it prevents                                         |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| SQL serverless         | 0.5 to 2 vCores, pauses after 60 minutes idle, 10 GB maximum. Health checks, timers and the UI never touch SQL; only the warm-up wakes it | USD 209 to 419 per month if SQL never pauses             |
| Container Apps         | Zero to three replicas, Consumption profile only; six apps stay at one replica only during a warm window                                  | Replicas running all month                               |
| `ops-runner` job       | Started by hand only, 30-minute timeout, no schedule                                                                                      | A forgotten scheduled job keeping SQL awake              |
| Functions              | Flex Consumption, no always-ready instances, at most four                                                                                 | A permanently running baseline                           |
| Durable Task Scheduler | Consumption tier                                                                                                                          | The Dedicated tier, about USD 650 per month              |
| Network                | No NAT gateway and no Foundry private endpoint by default                                                                                 | Standing meters with no purpose                          |
| Layout cache           | Document Intelligence results stored by document hash                                                                                     | Paying again for layout on a reseed or rerun             |
| Token caps             | A maximum output per agent call: extraction 34,000, examination 36,000, Sharia 29,000, screening 12,000, release 4,000, summary 4,000     | A single runaway call consuming a large number of tokens |
| Tracing                | Foundry content capture off or sampled                                                                                                    | Log volume                                               |
| Logs                   | Log Analytics capped at 1 GB per day                                                                                                      | Ingestion spikes                                         |
| Budget                 | USD 300 per month at resource-group scope, with alerts                                                                                    | Overspend going unnoticed                                |

Nothing limits the number of presentations per day. Spend on agents is bounded per call by the token caps and watched overall by the budget alerts. The scenario runner processes one presentation at a time by default.

The Fabric overlay, when built, adds its own guardrails:

* Every Fabric setting is off by default; with the master switch off, nothing is deployed
* Capacity overage is disabled, so the capacity cannot bill beyond its size
* The capacity runs only in declared windows of at most 24 hours and at most 40 F4 hours (or 80 F2 hours) per month. A Logic App checks every 30 minutes and suspends a capacity left running, and `verify` fails if the capacity runs outside a window
* Event Hubs uses the Basic tier with Capture off
* Only free log categories are exported to Event Hubs
* Eventhouse retention and cache are set explicitly (30 days and 7 days), with a warning at 3 GB and a failure at 6 GB of hot cache
* Dashboard auto-refresh and Copilot in Fabric are off
* All overlay resources carry a `component=fabric-rti` tag, with their own USD 60 budget

## 5. Operating rule

Run the estate only while demonstrating. Tear it down between sessions, and in any case when it has been up for 7 days or more without a demonstration. API Management, the private endpoints and the other fixed meters cannot be paused, and a new deployment waits again for API Management to be created, which takes tens of minutes, so plan for it.

In interactive mode, every `azd up` and `azd down` needs the operator at the keyboard for MFA. With the certificate-based deployment service principal they run unattended, but the operator still decides when to tear down.

If the Fabric overlay is built, its capacity runs only inside declared windows (`Start-FabricWindow` and `Stop-FabricWindow`, at most 24 hours) and is deleted with the estate. The Event Hubs namespaces keep billing while the capacity is paused, so tear the estate down when the session ends.

## 6. Teardown

The teardown runs in four steps:

1. `predown` checks that it runs against the right subscription and resource group, saves the resource names that later steps need, and deletes every demo Foundry agent
2. `azd down --force --purge` deletes the resource group and purges the soft-deleted services
3. `postdown` deletes the budget, retries the group delete if a subnet is still in use, removes the Entra objects and resets the azd settings
4. `verify-teardown` checks, read-only, that nothing is left

A full teardown takes about 45 minutes, of which `azd down` takes about 39. The Container Apps environment alone takes about 26 minutes to delete. The Entra objects can also be removed on their own with `Remove-EntraObjects.ps1`, so the cleanup still works when `azd down` fails part-way. A real teardown runs only when the user asks for it. The operator procedure is in the [teardown runbook](../runbook/teardown.md).

The checklist below keeps fixed item numbers, which the scripts and other documents refer to. `verify-teardown` checks items 1 to 12. The other items are actions, a final cleanup done once at the end of the demo, or information.

| #   | Item                                         | How it is removed                                                                                                                                                                                                                                                                                    | How it is checked                                                              |
| --- | -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| 0   | Foundry agents                               | `predown` deletes every demo agent in every project before the account is purged, which also removes each agent's Entra identity. A failure is only a warning. Without this step, an account re-created under the same name brings back the old agents with disabled identities                      | The list of deleted agents in `.azure/<env>/agents-deleted.json`; item 6b      |
| 1   | API Management soft delete                   | `postdown` purges the soft-deleted service                                                                                                                                                                                                                                                           | No entry in the deleted-services list                                          |
| 2   | Log Analytics soft delete                    | Purged. The workspace name carries a random suffix, so a held name never blocks a new deployment                                                                                                                                                                                                     | Workspace absent                                                               |
| 3   | Key Vault and Foundry soft delete            | Purge protection is off, so `postdown` purges the vault; `azd down --purge` purges the Foundry account                                                                                                                                                                                               | No soft-deleted vault or Cognitive Services account                            |
| 4   | Evidence container with immutability         | Nothing to do: the immutability policy is unlocked and does not block the group delete                                                                                                                                                                                                               | Storage account absent                                                         |
| 5   | Communication Services Email                 | Deleted with the group                                                                                                                                                                                                                                                                               | Communication Services and Email service absent                                |
| 6   | Entra objects                                | Removed by recorded object ID (with a marker check), then deleted permanently. The script first restores the tenant's Temporary Access Pass policy; if that fails, it stops. Users take their sign-in methods with them; the persona group and the operator's local credentials file are deleted too | No tagged or recorded object, live or deleted; file absent                     |
| 6b  | Foundry agent identities left behind         | Reported, never deleted by the scripts: a Global Administrator or Agent ID Administrator deletes them by hand, following the steps the report lists                                                                                                                                                  | `verify-teardown` reports no administrator step, or the administrator confirms |
| 7   | Orphaned role assignments                    | Listed and removed at subscription scope                                                                                                                                                                                                                                                             | No assignment left for a deleted demo identity                                 |
| 8   | Probe resource group `rg-cs22probe-sdc`      | Left from the early feasibility probes; removed with `Remove-ProbeResources.ps1` if it exists                                                                                                                                                                                                        | Group absent                                                                   |
| 9   | Final assertions                             | No demo resource group, soft-deleted service, orphaned role assignment, Entra object or budget remains, and no meter (Private Link and Private DNS included) runs the next day                                                                                                                       | `verify-teardown` report; Cost Management the next day                         |
| 10  | Virtual network and delegated subnets        | Deleted in a proven order: job and apps, then the Container Apps environment, Log Analytics, the Function app and its plan, the private endpoints, the DNS links and zones, and finally the network. If a subnet is still in use, `postdown` retries every 60 seconds for up to 45 minutes           | Network absent                                                                 |
| 11  | Private endpoints, DNS zones and links       | Deleted with the group. A DNS zone can be deleted only once its network link is gone, so any manual cleanup waits for the link delete to finish                                                                                                                                                      | None listed; Private Link meters read zero the next day                        |
| 12  | Container Apps infrastructure group and NSGs | The platform deletes the infrastructure group with the environment; the NSGs go with the resource group                                                                                                                                                                                              | Both groups absent; no demo NSG left                                           |
| 13  | Deployment service principal                 | Only after the last teardown of the demo: `Remove-DeploymentPrincipal.ps1` removes its role assignments, the service principal and app, and its certificate on the operator machine. It refuses while the resource group still exists                                                                | No object or Owner assignment left for it                                      |
| 14  | Policy-check API Management                  | Final cleanup only: `Test-ApimPolicies.ps1 -RemoveProbe` deletes `rg-tfdemo-policyprobe` and purges the service. The demo teardown leaves it alone                                                                                                                                                   | Group absent and nothing soft-deleted                                          |
| 15  | Resource-group budget                        | A budget survives the deletion of its group, so `postdown` deletes it separately, by its ID                                                                                                                                                                                                          | The `budget-absent` row of item 9                                              |
| 16  | Subscription deployment records              | Left in place: they are free metadata, and Azure trims old records by itself                                                                                                                                                                                                                         | Information only                                                               |

When the Fabric overlay is built, its teardown adds these items. `predown` deletes the Fabric items and workspace while the capacity still exists, and `azd down` deletes the capacity with the group. Two kinds of residue cannot be removed by the scripts and are reported for a tenant administrator instead: the soft-deleted workspace and its workspace identity.

| #   | Item                                        | How it is removed                                                                                                                   | How it is checked                                          |
| --- | ------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| 17  | Fabric items                                | `predown` deletes each item by recorded ID, resuming the capacity first if needed. A failure is only a warning                      | Covered by the workspace check                             |
| 18  | Fabric workspace                            | `predown` deletes it after its items, then suspends the capacity                                                                    | Absent passes; soft-deleted warns; still active fails      |
| 19  | Soft-deleted workspace                      | Reported, not deleted: kept for at least 7 days by tenant setting, then purged by a tenant administrator in the Fabric admin portal | Warning with administrator steps                           |
| 20  | Workspace identity                          | Removed with the workspace if possible; otherwise reported for a tenant administrator                                               | Fails if it still holds an Azure role; otherwise a warning |
| 21  | Fabric capacity                             | Deleted with the resource group                                                                                                     | Fails if present                                           |
| 22  | Event Hubs, guard Logic App and alert rules | Deleted with the resource group                                                                                                     | Group absent; meters read zero the next day                |
| 23  | Overlay budget and the guard's custom role  | Both survive the group delete; `postdown` deletes them by ID                                                                        | Fails if either is present                                 |
| 24  | `Microsoft.Fabric` provider registration    | Kept: free                                                                                                                          | Information only                                           |
| 25  | Fabric tenant settings and security group   | Kept during the demo; an administrator reverts them when the deployment service principal is removed (item 13)                      | Information with administrator steps                       |

Tenant policy requires MFA for deletions by users. In interactive mode, `azd down`, `postdown` and the Entra removal run in the operator's MFA session. With `DEMO_AUTH_MODE=Spn`, they run unattended as the deployment service principal, which the MFA policy does not cover.
