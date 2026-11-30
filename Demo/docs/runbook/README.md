---
title: Demo runbook
description: Index of the operator runbooks for deploying, presenting, resetting, troubleshooting and tearing down the demo
author: demo team
ms.date: 2026-11-24
ms.topic: how-to
---

## Runbooks

| Runbook                                  | Use it when                                                                                      |
|------------------------------------------|--------------------------------------------------------------------------------------------------|
| [deploy.md](deploy.md)                   | You build the estate from nothing: identity, environment, policy pre-check, `azd up`, users and persona handoff, agents, seed, warm-up; Gate GS reuse-mode commands |
| [demo-day.md](demo-day.md)               | You present: persona script, rejection scenarios, stop and re-arm, replay, console, reset        |
| [scenario-runner.md](scenario-runner.md) | You run the 52 scenarios automatically and read the results                                      |
| [troubleshooting.md](troubleshooting.md) | Something fails: masked APIM errors, 429, cold start, stale agents, residue                      |
| [teardown.md](teardown.md)               | You remove the estate, the Entra objects and the deployment identity                             |

Related documents:

* [Demo README](../../README.md), what the demo is and is not, cost and prerequisites
* [Scenario catalogue](../scenarios.md), all 52 scenarios
* [Architecture](../architecture/architecture.md), [interfaces](../architecture/interfaces.md) and [cost and teardown](../architecture/cost-and-teardown.md), the authoritative design documents; the runbooks link to them and do not restate their contracts

## Operating rules

* Deploy as the interactive MFA operator (no pipeline exists) or as the certificate deployment service principal, which is the only way to run unattended. Both are the deployment identity of [ADR-007](../adr/ADR-007-deployment-identity.md)
* Run the estate only while demonstrating. Tear it down between demo sessions and after 7 idle days, because API Management Developer cannot be paused
* Seed, reset and directory sync run only through the provided scripts. The operator machine cannot reach SQL, Blob or Key Vault data planes; the in-VNet `ops-runner` job does
* Run the demonstration **warm**: `DEMO_WARM=true` and `azd provision`, then the warm-up, which also starts the `ops-runner` job to resume the serverless database. Only the warm path was measured; set `DEMO_WARM=false` again after the window
* Disable the 11 persona accounts between demonstrations
* No password, token, Temporary Access Pass or key is written to a file, a log or an environment variable by any script (the only exceptions are the DPAPI-protected persona file of the dormant smoke-client opt-in, and the credentials e-mail you opt into with `-MailCredentials`). Do not paste one into a ticket or a chat
* The personas sign in with a **Temporary Access Pass** (`New-EntraUsers.ps1 -IssueTap`, 30 days, multi-use; [deploy runbook, step 6](deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass)). It may change the **tenant** TAP policy (only with `-AllowTapPolicyChange`); teardown restores it, so tear down as the service principal
* `rg-tfdemo-policyprobe` (the policy-probe API Management) and the deployment service principal outlive every estate; remove them only at the final cleanup ([teardown guide, step 3](teardown.md#step-3-final-cleanup-of-the-demo-last))

## Time and cost at a glance

| Activity                 | Duration (planning figure)              | Cost                  |
|--------------------------|-----------------------------------------|-----------------------|
| First `azd up`           | 1 to 2 hours (APIM create is slow)      | idle rate starts      |
| Seed (45 packs)          | 1 to 3 minutes (measured at Gate G0)    | negligible            |
| Warm-up                  | a few minutes (SQL resume, health hops) | negligible            |
| Warm demonstration window | as long as you present                  | about USD 0.10 to 0.30 per hour for the six warm apps, plus SQL while online |
| One presentation         | set by model latency and your pace      | about USD 1           |
| Full 52-scenario run     | hours, with interactive sign-in         | about USD 29          |
| `azd down` with postdown | 30 to 75 minutes                        | stops the idle meters |
