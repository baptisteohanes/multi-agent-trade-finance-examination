# Phase-0 probes

Settings: the probes read `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` and `DEMO_TENANT_DOMAIN` from your environment or the azd environment file and stop with the `azd env set` command when one is missing. See [Demo/README.md](../../README.md#configuration-variables).

Executable evidence for the unproven Azure links before any feature build (Gate G0). Authored to T03, **reworked** for the private-network shape decided at an earlier revision (inherited management-group policy forces `publicNetworkAccess = Disabled` on Storage, Key Vault and SQL), and run by the deployer behind the Impactful-Action Gate (first run, re-run). These scripts create **temporary** resources in `rg-cs22probe-sdc` and **throwaway** Entra objects. Nothing here is the demo; the IaC is proven separately by the walking skeleton.

Fixed context: the sandbox subscription (`AZURE_SUBSCRIPTION_ID`), the sandbox tenant (`AZURE_TENANT_ID`) and its initial domain (`DEMO_TENANT_DOMAIN`), region `swedencentral`. Every script logs in with `az login --tenant` when needed and aborts if the active tenant or subscription is wrong.

## The probe estate (private-network shape)

```text
VNet 10.60.0.0/24 (swedencentral)
 ├─ snet-cae   /27  delegated Microsoft.App/environments   Container Apps environment (workload profiles, Consumption), echo app (external ingress, Easy Auth), ops-runner job
 ├─ snet-flex  /27  delegated Microsoft.App/environments   Flex Consumption Function app (VNet integrated, public inbound for deploy and probe calls)
 └─ snet-pe    /27  no delegation                          five private endpoints: Storage blob, queue, table (Functions host storage), Key Vault, SQL
Private DNS zones (linked to the VNet): privatelink.blob / queue / table.core.windows.net, privatelink.vaultcore.azure.net, privatelink.database.windows.net
Public with Entra or managed identity only: Foundry AIServices, APIM Developer (NOT injected, calls the echo app's public ingress), ACS, DTS Consumption, ACR
```

The operator machine **cannot** reach SQL, Key Vault or Blob data planes. Everything that needs them runs in the **`ops-runner` Container Apps Job** inside the VNet (manual trigger, user-assigned identity that is the SQL Entra administrator): SQL users (`CREATE USER … WITH SID = …, TYPE = E`, no Graph lookup), the ledger-table check, the immutability blob upload and a Key Vault data-plane check. `Invoke-OpsRunner` (`lib/ProbeAzure.ps1`) starts one execution through the ARM REST API and reads its correlation-tagged console output back from Log Analytics (ingestion adds a few minutes per execution). The job never prints tokens or secrets. Key Vault keys and storage containers are created through ARM in Bicep, not through data-plane calls.

## Run order for the deployer

The operator is an **interactive MFA user** and must be at the keyboard (PR-09 opens a browser; an expired token triggers one interactive re-login). Tokens are fetched per call and refreshed before expiry.

```powershell
# 1. Plan only. Read-only toward Azure and Entra: guard, PR-01, PR-02 (no registration), PR-10 (all policy scopes), bicep build, what-if, cost.
./Run-Probes.ps1 -NotifyEmail <your mailbox>

# 2. Show the plan output, the cost (APIM Developer about USD 0.0658 per hour + five private endpoints about USD 0.05 per hour) and the registrations to the user. Get explicit approval.

# 3. Provision and probe. Roughly 2 to 3 hours, dominated by APIM Developer and the Log Analytics ingestion lag of every job execution.
./Run-Probes.ps1 -NotifyEmail <your mailbox> -Stage All -Apply
#    Individual probes: -Stage Probes -Only PR-04,PR-08,PR-11     Skip the browser step: -SkipInteractive
#    Egress fallback (only if PR-11 reports that egress needs it): add -NatGateway      Stricter subnet setting: -DefaultOutboundAccess:$false

# 4. Same session: remove everything in dependency order (APIM bills hourly). Entra objects by recorded object ID only.
./Remove-ProbeResources.ps1 -WhatIf            # optional preview
./Remove-ProbeResources.ps1 -Confirm:$false    # REQUIRED in a non-interactive host (see below)
```

**`-Confirm:$false` (D8).** `Remove-ProbeResources.ps1` has `ConfirmImpact = High`; a non-interactive host (CI, an agent shell, `pwsh -NonInteractive`) cannot answer the prompts, so the script stops at once with an explicit message unless you pass `-Confirm:$false`. Interactive use shows a prompt per destructive step.

Requirements: PowerShell 7, Azure CLI signed in as an operator who can create users, app registrations and role assignments (decision D8 of the plan), Python 3.10+ on `PATH`, Windows (the probe user password is kept in a DPAPI-protected file). Run-time Python tooling goes into the gitignored `out/.venv`. Nothing is installed system-wide.

## What each probe proves (Details section 12)

| Script | Probe | Caller | Evidence file |
|---|---|---|---|
| `probes/Probe-PR01-Context.ps1` | PR-01 tenant, subscription, operator rights | operator | `out/results/PR-01.json` |
| `probes/Probe-PR02-Registrations.ps1` | PR-02 providers and `FormRecognizer.V03.SwedenCentral` request and state | operator | `PR-02.json` |
| `probes/Probe-PR03-DocIntelligence.ps1` | PR-03 `prebuilt-layout` through the AIServices endpoint, bilingual PDF, managed identity. **Hard stop on failure** | Function app MI (VNet integrated) | `PR-03.json` |
| `probes/Probe-PR04-McpChain.ps1` | PR-04 full chain: agent A 200 with one approval round trip, agent B 403, no-role MI 401, kill switch 403, observed token `aud`, narrowest data-plane role, `quota-by-key` | Function app MI invoking Foundry agents | `PR-04.json` |
| `probes/Probe-PR05-StructuredOutput.ps1` | PR-05 strict `json_schema` with an MCP tool in one run, round trip | Function app MI | `PR-05.json` |
| `probes/Probe-PR06-PromptShields.ps1` | PR-06 `shieldPrompt` availability | Function app MI | `PR-06.json` |
| `probes/Probe-PR07-AcsEmail.ps1` | PR-07 ACS Email with managed identity, narrowest role | Function app MI | `PR-07.json` |
| `probes/Probe-PR08-IdentityRuntime.ps1` | PR-08 Key Vault sign and verify through the PE (verifier MI refused when signing), SQL through the PE for the Container App MI and the Function MI, ledger tables, Flex + DTS Consumption chained timers, immutability | Function MI, verifier MI, Container App MI, ops-runner | `PR-08.json` (teardown outcome added by the removal script) |
| `probes/Probe-PR09-StepUpAuth.ps1` | PR-09 `auth_time` after `prompt=login`, `amr` (MFA) of the operator, password flow, `signingMethod` | probe user, operator browser | `PR-09.json` |
| `probes/Probe-PR10-BillingPolicy.ps1` | PR-10 billing model and Azure Policy at **every** scope (subscription `atScope()` plus an explicit management-group walk), effect matrix per planned resource type, comparison with the observed `publicNetworkAccess` (`-Phase Final`) | operator (read-only) | `PR-10.json` |
| `probes/Probe-PR11-PrivateNetwork.ps1` | PR-11 private DNS resolution and connections from the job, the Flex app and the echo app; operator data-plane calls refused while ARM works; egress to Entra, Foundry, Document Intelligence and ACS; APIM to the backend; Flex One Deploy with private storage; `publicNetworkAccess` per service after create and at the end; subnet and VNet deletion order (added at teardown) | job, Flex app, echo app, operator | `PR-11.json` |

`Run-Probes.ps1` also writes `out/g0-summary.json` (a suggested G0 verdict plus every value G0 must record) and `out/state.json` (non-secret names, endpoints, principal IDs). Probe results use `status` of `pass`, `fail`, `fallback`, `blocked`, `pending`, `skipped` or `info`; `blocked` means a script error, not a feature verdict. A **stop for user input** (a planned-public service such as Foundry forced private by policy, or a Flex app that cannot deploy or start with private storage) is a `fail` with `stopForUser` in the evidence, never a fallback; an egress failure is the `fallback` "NAT gateway variant".

## Defects fixed (G0 report D1 to D8)

| # | Fix |
|---|---|
| D1 | `lib/ProbeEntra.ps1` `Test-EntraRights` reads `authorizationPolicy` as a singleton (`Get-Prop`), array shape still accepted |
| D2 | `Run-Probes.ps1` runs PR-01, PR-02 and PR-10 through `Invoke-Guarded`: a script error is recorded as `blocked` and the stage continues |
| D3 | `Probe-PR10-BillingPolicy.ps1` reads `parameters` on set and reference definitions with `Get-Prop` |
| D4 | `Probe-PR10-BillingPolicy.ps1` enumerates assignments via REST `atScope()` **and** an explicit walk of every management-group ancestor (Resource Graph chain) and the subscription, resolves MG-scoped definitions, and emits the effect matrix |
| D5 | `New-ProbeInfra.ps1` rebuilds `state.json` from resource reads (`Sync-ProbeState`) after success or failure; `-Stage Probes` rebuilds it again when it is empty; templates set `publicNetworkAccess: 'Disabled'` for Storage, Key Vault and SQL and no longer create the SQL firewall rule |
| D6 | REST calls no longer use `az rest`: `Invoke-BearerRest` reads UTF-8, strips the BOM and fetches a token per call; the `az` child process runs with `PYTHONIOENCODING=utf-8` |
| D7 | `Remove-ProbeResources.ps1` concludes about immutability only when a protected blob was uploaded and the evidence account is in state, otherwise `NOT PROVEN` |
| D8 | `-Confirm:$false` is documented here and in the script help; a non-interactive host without it fails early with an explicit message |

## Safety rules built in

* No secret, key, token or password is written to the repo, to `out/`, to a log or to a result file (all evidence passes through `Hide-Secrets`). The probe user's password is generated at run time and kept **only in a DPAPI-protected file** under `%LOCALAPPDATA%\cs22-probe` (outside the repo; never Key Vault, which is private here). Cleanup deletes it.
* The Function app key used to call the probe routes is fetched at run time and kept in memory only. This is the probe app only; the final estate uses Easy Auth and no function keys.
* Every Entra object is tagged `cs22-probe:<runId>` and its object ID is appended to `out/manifest.json`. `Remove-ProbeResources.ps1` deletes by those IDs only, checks the marker first, then deletes permanently from `deletedItems`. It never matches by display name or UPN. A probe refuses to start if an application with the same display name or identifier URI already exists.
* The operator holds Storage Blob Data Contributor and Key Vault Crypto User on the probe resources only so PR-11 can show that the private endpoint (not RBAC) refuses the operator machine.
* `out/` is covered by this folder's own `.gitignore` (the folder-level `Demo/.gitignore` belongs and does not exist yet).

## Local static checks (no Azure call)

```powershell
az bicep build --file infra/main-core.bicep --stdout > $null ; az bicep build --file infra/main-apim.bicep --stdout > $null
pwsh -NoProfile -File ./tests/Test-ProbeHelpers.ps1   # D1, D5, D6, SID helper, DPAPI, REST wrapper, ops-runner wrapper (mocked)
pwsh -NoProfile -File ./tests/Test-PR10.ps1           # D3, D4 and the effect matrix against a synthetic tenant
pwsh -NoProfile -File ./tests/Test-Teardown.ps1       # D7, D8 and the teardown order against an in-memory ARM
```

## Folder map

```text
Run-Probes.ps1                orchestrator (Plan, Provision, Probes, All)
Remove-ProbeResources.ps1     ordered network teardown + RG delete + purge + Entra removal by recorded ID
lib/                          ProbeCommon.ps1 (guard, REST and az wrappers, results, state, manifest, DPAPI secrets),
                              ProbeAzure.ps1 (state rebuild, ops-runner wrapper, publicNetworkAccess snapshot), ProbeEntra.ps1 (apps, user, app roles)
probes/                       one script per probe (PR-01 to PR-11), New-ProbeInfra.ps1, Initialize-ProbeRuntime.ps1
infra/                        main-core.bicep, main-apim.bicep (subscription scope) and the two modules
functionapp/                  Flex Consumption probe app (Python v2 + Durable): the production-shaped caller (also netcheck, sqlcheck, echonet routes)
echo/                         one image: echo Container App (Easy Auth, pyodbc, ODBC 18, /netcheck) and the ops-runner job (ops.py), shared netcheck.py
tools/                        fixture generator, Foundry agent setup, optional scripted browser sign-in
tests/                        local self-tests with mocked network helpers
```

## Known limits

The estate has **never been applied to Azure** (this unit is static checks only); expect small fixes during the re-run. In particular unverified until then: the `python-tds` access-token login from the Flex app, Log Analytics table and column names for the job console output, the exact response shape of the job `start` call, Flex One Deploy with private host storage, and the VNet delete behaviour with delegated subnets (PR-11 records the order that works).
