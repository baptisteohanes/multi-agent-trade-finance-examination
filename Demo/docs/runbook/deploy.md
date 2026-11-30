---
title: Deploy runbook
description: Step-by-step deployment of the demo estate with azd, from deployment identity to a warmed, seeded estate
author: demo team
ms.date: 2026-11-24
ms.topic: how-to
---

Every step below that creates, changes or deletes a cloud resource or a directory object is a real change in your sandbox subscription (`AZURE_SUBSCRIPTION_ID`) and tenant (`AZURE_TENANT_ID`). Read what a script prints before you confirm it. Each script prints its plan first, and most accept `-PlanOnly`.

Facts that shape the procedure:

* One resource group `rg-cs22demo-<env>-sdc` in `swedencentral`, plus a Container Apps infrastructure group that the platform creates
* An inherited management-group policy forces Storage (blob, queue, table), Key Vault and SQL to be private. The IaC creates five private endpoints and five private DNS zones and sets `publicNetworkAccess` to Disabled on all three, so nothing needs configuring by hand and nothing on the operator machine can reach those data planes ([ADR-006](../adr/ADR-006-private-networking-under-mg-policy.md))
* Foundry, API Management, ACS, Durable Task Scheduler and the container registry stay public behind Entra ID. If a policy ever forces the Foundry account private, stop and ask: that adds a private endpoint and three zones (about USD 8.80 per month) and needs a decision
* There is no pipeline. You deploy as the interactive MFA operator, or as the certificate service principal for unattended runs (step 2)
* The Foundry account name carries a random six-character salt per estate (`aif-cs22demo-<env>-<salt>`, azd value `FOUNDRY_NAME_SALT`). `preprovision` generates it and `postdown` clears it; never set, change or clear it yourself while the estate exists ([deviations O3](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7))
* The demo resource groups, not the resources, carry the four tenant governance opt-out tags `SecurityControl`, `TrustControl`, `Automation` and `CostControl` = `Ignore` (project decision; deviations O4). The templates set them; do not add them by hand
* One standing resource lives outside the estate: the Consumption API Management in `rg-tfdemo-policyprobe`, used to compile the generated MCP policies before a provision (step 4). `azd down` leaves it alone; it goes only at the final cleanup ([teardown guide](teardown.md#step-3-final-cleanup-of-the-demo-last))

## Step 0: Set the four values (once per azd environment)

The demo carries no tenant of its own. Four settings describe your sandbox, and every script and hook reads them from the process environment or from the azd environment file (`Demo/.azure/<env>/.env`, not committed). A missing, malformed or `<placeholder>` value stops the script with the exact command that fixes it, before its first Azure call.

| Variable | Meaning | Where it is read | How to set it | What fails if it is unset |
|----------|---------|------------------|---------------|---------------------------|
| `AZURE_TENANT_ID` | ID of the sandbox tenant | tenant guard of every hook and script, `az login`, the e2e runner | `azd env set AZURE_TENANT_ID <TENANT_ID> -e demo` | hooks and Entra scripts stop at their first guard |
| `AZURE_SUBSCRIPTION_ID` | ID of the sandbox subscription | subscription guard, what-if, ARM validate, the budget and teardown checks | `azd env set AZURE_SUBSCRIPTION_ID <SUBSCRIPTION_ID> -e demo` | the same |
| `DEMO_TENANT_DOMAIN` | initial `<name>.onmicrosoft.com` domain | persona user names, smoke and e2e runners | `azd env set DEMO_TENANT_DOMAIN <TENANT_DOMAIN> -e demo` | the runners stop (or take `-UpnDomain` / `--upn-domain`); user creation uses the tenant's default domain when Graph answers |
| `NOTIFY_EMAIL` | mailbox for budget alerts and demo notices | the skeleton runner, `New-EntraUsers.ps1 -NotifyEmail` | `azd env set NOTIFY_EMAIL <NOTIFY_EMAIL> -e demo` | the skeleton `Env` phase stops |

If the azd environment does not exist yet, create it first (step 3) and then set the four values. Repeat the commands with `-e skel` for the skeleton environment. For a single session you can export the same names instead (`$env:AZURE_TENANT_ID = '<TENANT_ID>'`). The automated tests inject fake values themselves and need none of this.

## Step 1: Check the machine and the tenant (read only)

```powershell
az login --tenant <TENANT_ID>
az account set --subscription <SUBSCRIPTION_ID>
az --version; azd version; pwsh --version; python --version; uv --version
az bicep install
$env:PATH = "$env:LOCALAPPDATA\Programs\azd;$env:PATH"     # only when azd is installed per user
```

Versions required: `az` 2.67 or later, `azd` 1.12 or later, `pwsh` 7.5 or later, Python 3.12, `uv`, Bicep. The read-only preflight checks the tools, the tenant, the resource providers, the `gpt-5.1` Global Standard quota (family `OpenAI.GlobalStandard.gpt-5.1`, need = `MODEL_CAPACITY_GENERAL` + `MODEL_CAPACITY_EXAM` of the session) and leftovers of an earlier estate:

```powershell
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -EnvironmentName demo -Phase Preflight
```

If it reports a soft-deleted APIM, Key Vault or Cognitive Services account from an earlier estate, purge it first ([teardown guide](teardown.md), items 1 to 3).

**Model quota (changed, DEV-006; GPT-5.1 again since 2026-11-28, DEV-095).** The estate deploys **`gpt-5.1` `2025-11-13`** (Global Standard only, no PTU) as `gpt-51-general` and `gpt-51-exam`. **(2026-11-28)** GPT-6-sol (`gpt-6-sol-general` / `gpt-6-sol-exam`, DEV-094, [deviation O11](../architecture/deviations.md#build-and-operations-deviations-new-o1-to-o9), now withdrawn) was trialled on 2026-11-28 and rolled back by project decision to GPT-5.1 and its settings (model evaluation §4.7.md#47-gpt-6-sol-inside-the-agents)). A fresh estate needs **750** (thousand TPM) of unused `OpenAI.GlobalStandard.gpt-5.1` quota in `swedencentral` (`gpt-51-general` **500K**, `gpt-51-exam` 250K; regional limit 1,000); the `demo` environment needs **1,000** (general 750K). The skeleton preflight above checks this need; to confirm the headroom yourself:

```powershell
az cognitiveservices usage list --location swedencentral --query "[?name.value=='OpenAI.GlobalStandard.gpt-5.1'].{limit:limit, used:currentValue}" -o table
```

* **Why the general deployment is larger.** The extraction step sends one large request (about 47K prompt tokens, up to 34K output tokens with the A25 cap). A deployment also enforces a short-window allowance of capacity / 60 per second (measured 4,166 per second at 250K on GPT-5.1; diagnosis), so a single extraction call is large against it at 250K; at 250K it got 429s even on an idle deployment, and doubling the capacity doubles the allowance. The other calls (6 to 13K prompt tokens) saw no 429s at 250K.
* **GPT-5.1 and GPT-6-sol quota are separate families.** `OpenAI.GlobalStandard.gpt-5.1` and `OpenAI.GlobalStandard.gpt-6-sol` each have their own limit of 1,000 in swedencentral, so the GPT-5.1 pair can be created while the GPT-6-sol pair of the trial still exists (on `demo` the GPT-5.1 family read 0/1,000 after the GPT-5.1 deployments were deleted on 2026-11-28).
* **Fallback order for an estate on GPT-6-sol (2026-11-28, DEV-095).** (1) `azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS true` (GPT-5.1 needs its A25 caps sent per request), keep `MODEL_CAPACITY_GENERAL=750`, keep or set `TF_AGENT_STEP_MAX_CONCURRENCY` (2 by default), then `azd provision --preview` and `azd provision`: the what-if shows two **Create** rows for `gpt-51-general` / `gpt-51-exam` (they were deleted after the switch) and the app-setting change ([known noise](../../infra/what-if-known-noise.md)); nothing is deleted. (2) Redeploy the agents and the workflow on the GPT-5.1 definitions (`Deploy-Agents.ps1` / postdeploy, `azd deploy workflow`) and run the smoke. (3) Only after the GPT-5.1 smoke passes delete `gpt-6-sol-general` and `gpt-6-sol-exam` (`az cognitiveservices account deployment delete -g <rg> -n <FOUNDRY_ACCOUNT_NAME> --deployment-name gpt-6-sol-general`, then `gpt-6-sol-exam`); incremental mode never deletes them. The same order applies to any later model change: new deployment names, provision, agents, smoke, then delete the old pair.
* **Measure, then cap (for a new model only).** A new model is measured with `TF_AGENT_SEND_MAX_OUTPUT_TOKENS=false` on its first run; the agent caps are then re-set from the measured output and the key goes back to `true` (`azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS true`, `azd provision`; the Function app restarts). GPT-5.1 is already measured (A25): keep `true`.
* **Fallback with less quota.** Set `azd env set MODEL_CAPACITY_GENERAL <n>` to what is free (for example `250`, the previous default; range 1 to 1000) before `azd provision`. The estate then works, but expect more extraction 429s; the workflow's 429 budget (`TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`, 600 s) absorbs some of them, the rest park the case in the manual queue with `MODEL_RATE_LIMITED`.
* **More quota: the `demo` environment (DEV-007).** Where the whole regional limit is free for this estate (limit 1,000, nothing else on `gpt-5.1` Global Standard in `swedencentral`), set `azd env set MODEL_CAPACITY_GENERAL 750` (750 + 250 = 1,000). That room lets two extraction calls (about 55 to 62K estimated tokens each) start in the same short window, which matters from runner concurrency 2. The repo default stays 500 so that a customer subscription with a shared quota can still provision. With 750, any other `gpt-5.1` Global Standard deployment in the region (a second estate, a probe) fails with `InsufficientQuota` until this one is lowered.
* **Cost.** Global Standard bills per token. Capacity is a rate ceiling with **no fixed charge**, so 500K costs nothing more than 250K at the same token volume. No PTU is used.

The operator-side Python clients (agent deployment, scenario runner, the `predown` agent delete) offer only the TLS key-exchange groups `X25519:P-256` by default, because this operator network failed most handshakes to the Foundry front end otherwise. The preflight prints the groups in its `python:tls` line. On another network that does not need it, `$env:TF_TLS_GROUPS = 'off'` restores the OpenSSL defaults; certificate verification is never relaxed either way ([deviations O6](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7)).

## Step 2: Create the deployment identity (once)

A Global Administrator runs this once. It creates the application and service principal `tf-demo-deployer-<env>`, a certificate (no client secret), subscription Owner and the Graph application permissions listed in [scripts/identity/README.md](../../scripts/identity/README.md). Its blast radius is large (deviation 15), so use it only in this sandbox tenant.

**Which principal this repository uses.** The deployer principal of this repository is **`tf-demo-deployer-skel`**, created with `-EnvironmentName skel` (its manifest is `Demo/.azure/skel/deployer-principal.manifest.json`). It is **reused for the environment `demo`**: the principal is not per deployment environment, and the sign-in below works for any azd environment. Always run the bootstrap with **`-EnvironmentName skel`**, also to add permissions or rotate the certificate. Running it with `-EnvironmentName demo` would create a **second** principal (`tf-demo-deployer-demo`) with its own Owner role, consent and certificate, and nobody removes it at teardown unless you remember it.

```powershell
az login --tenant <TENANT_ID>          # as the Global Administrator, one MFA prompt
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel
```

**Read the sign-in values from the manifest; do not copy them from an old message or this page.** The client ID, the thumbprint and the PEM path change when the certificate is rotated. They are in the gitignored manifest (IDs, thumbprint and a path, never key material), and the script also prints them at its end:

```powershell
$m = Get-Content Demo/.azure/skel/deployer-principal.manifest.json -Raw | ConvertFrom-Json
$clientId = $m.application.appId; $thumbprint = $m.certificate.thumbprint; $pem = $m.certificate.pemPath
"$clientId  $thumbprint  $pem  (certificate until $($m.certificate.notAfterUtc))"

$env:DEMO_AUTH_MODE = 'Spn'
$env:DEMO_DEPLOYER_CLIENT_ID = $clientId
$env:DEMO_DEPLOYER_CERT_THUMBPRINT = $thumbprint
az login --service-principal --username $clientId --certificate $pem --tenant <TENANT_ID> --allow-no-subscriptions
az account set --subscription <SUBSCRIPTION_ID>
azd auth login --client-id $clientId --client-certificate $pem --tenant-id <TENANT_ID>
```

`DEMO_AUTH_MODE=Spn` is what every hook and script reads. The walking-skeleton harness has the same switch as a parameter, `Run-Skeleton.ps1 -AuthMode Spn`. The certificate lives 30 days by default.

**Certificate: reused unless you rotate it.** A re-run of the bootstrap (for example to add permissions) **keeps the certificate** when the PEM from the manifest exists, it is the certificate the manifest names, more than 7 days remain and Entra holds it on the application. It prints `Reusing the certificate ...`. If one of those is not true it prints `A NEW certificate is created because <cause>`. A new certificate **replaces the application's key credentials**: the previous thumbprint stops working at once, its PEM and store copy are deleted, and every window signed in with it must sign in again. `-RotateCertificate` does the same on purpose, before the 30 days end:

```powershell
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -RotateCertificate
```

**After a permission change or a rotation, sign out and in again** in the window that deploys. A token cached by the Azure CLI or azd keeps the old roles (or the old certificate) until it expires. Sign out of both, then repeat the sign-in block above (it re-reads the manifest):

```powershell
az logout
azd auth logout
```

**(new) Persona Temporary Access Pass: three more Graph permissions.** Step 6 issues a Temporary Access Pass (TAP) per persona unattended as this principal, which needs `UserAuthenticationMethod.ReadWrite.All`, `Policy.ReadWrite.AuthenticationMethod` and `Group.ReadWrite.All` (the third is implied by the persona group; [ADR-007 amendment 1](../adr/ADR-007-deployment-identity.md)). A principal that already exists gets them by **re-running the same command** as the Global Administrator: it adds the missing application permissions, admin-consents them (the assignment by the administrator is the consent) and removes nothing. `-PlanOnly` lists exactly what it adds before anything changes:

```powershell
az login --tenant <TENANT_ID>          # as the Global Administrator, in YOUR OWN az profile (not the service-principal window)
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly     # "THIS RUN ADDS (3)": the three permissions
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel               # adds and consents them; verifies the token roles (consent can take a few minutes)
```

If a later script reports that the deployer's token still lacks one of them straight after the consent, wait a few minutes, then `az logout` and `azd auth logout` in the service-principal window and sign in again with the block above to get a new token.

Run the service-principal session in its own PowerShell window with its own `az` and `azd` profile folders, so that your personal `az login` is neither used nor changed. Gate GS ran this way. Set them before the sign-in commands above, and sign the profiles out at the end:

```powershell
$env:AZURE_CONFIG_DIR = "$env:LOCALAPPDATA\cs22-demo\spn-az"
$env:AZD_CONFIG_DIR   = "$env:LOCALAPPDATA\cs22-demo\spn-azd"
# ... the az login and azd auth login commands printed by the script ...
az account show --query user.type -o tsv        # servicePrincipal
azd auth login --check-status                   # the same client ID
```

To deploy as the interactive MFA operator instead, skip this step, leave `DEMO_AUTH_MODE` unset and expect an MFA prompt for each write and delete (the tenant policies `sys.mfa-write` and `sys.mfa-delete` apply to users, not to service principals). Persona sign-in stays interactive either way.

## Step 3: Create the azd environment

```powershell
azd env new demo --subscription <SUBSCRIPTION_ID> --location swedencentral --no-prompt
azd env set AZURE_TENANT_ID <TENANT_ID>                # the four values of step 0
azd env set AZURE_SUBSCRIPTION_ID <SUBSCRIPTION_ID>
azd env set DEMO_TENANT_DOMAIN <TENANT_DOMAIN>
azd env set AZURE_PRINCIPAL_TYPE ServicePrincipal      # only when DEMO_AUTH_MODE=Spn
azd env set NOTIFY_EMAIL <NOTIFY_EMAIL>                # budget alerts, demo notices, the persona users' contact address
azd env set DEMO_SEED_ON_DEPLOY true                   # postdeploy runs the real seed for today's date
```

Do not set `DEMO_CREATE_USERS` for a real deployment. The user-creation script shows each one-time password only when it runs in an interactive window, and says so when output is redirected, so you create the users yourself in step 6 after `azd up`.

Optional values and their defaults:

* `DEMO_AGENTS` is `all`; deploy fewer only for a partial test
* `MODEL_CAPACITY_GENERAL` defaults to 500 (thousand TPM; range 1 to 1000; DEV-006) and `MODEL_CAPACITY_EXAM` to 250 (range 1 to 250); see the model quota note in step 1 for the fallback
* `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S` defaults to 600 (seconds an agent step keeps retrying model 429s, Foundry-internal holds included; range 30 to 900; the code default without the setting is 180). It becomes a Function app setting, so changing it restarts the Function app
* `TF_AGENT_STEP_MAX_CONCURRENCY` defaults to 2 (agent steps in flight per model deployment across all Function instances; `0` = no cap, range 0 to 20; same as the code default) and `TF_AGENT_STEP_SLOT_WAIT_S` to 180 (seconds a step waits for a free slot before it ends with `MODEL_CAPACITY_BUSY`; range 0 to 900; same as the code default). DEV-116 (project decision 2026-11-28): for a concurrent scenario run, such as the evaluation, raise the cap with `azd env set TF_AGENT_STEP_MAX_CONCURRENCY 4` (and, if steps queue longer, `azd env set TF_AGENT_STEP_SLOT_WAIT_S <seconds>`), then `azd provision --preview` and `azd provision`. Both become Function app settings, so changing either restarts the Function app: set them before the run, never while a scenario run is in flight. Setting 2 / 180 again returns to the default behaviour at the next provision
* `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` defaults to `true` (the workflow sends each agent's `max_output_tokens` with every Responses call, SC-10). **It must be `true` on GPT-5.1**: the GPT-5.1 caps were measured for it (A25). Set `false` only to measure a new model's output, as during the GPT-6-sol trial (an earlier revision-11-28), then back to `true`. It becomes a Function app setting, so changing it restarts the Function app
* `WORKFLOW_PYTHON_THREADS` defaults to 16 (range 1 to 32; DEV-007). It becomes the Function app setting `PYTHON_THREADPOOL_THREAD_COUNT`: the worker threads that run the synchronous workflow activities, of which an agent step blocks one for minutes. The worker default is about 5 on a 2048 MB Flex instance
* `DEMO_WARM` is `false`; see step 9. Leave `FOUNDRY_NAME_SALT` and `CLAMAV_IMAGE_DIGEST` alone: `preprovision` writes them
* `DEMO_SEED_ON_DEPLOY` seeds for today's date, which must lie in 2026-08-31 to 2027-05-02 (the holiday calendar coverage); outside that range the seed stops before it writes anything

## Step 4: Preview the provision (read only)

```powershell
azd provision --preview
```

On a fresh estate the preview shows only creates. On an estate that already exists, every reported change must match a row of [Demo/infra/what-if-known-noise.md](../../infra/what-if-known-noise.md); any other change is real and needs an explanation before you go on. Noise comes mostly from `reference()` values that ARM what-if cannot resolve. A change of the MCP policies from `generated` back to `bootstrap`, or of any `publicNetworkAccess`, never applies. A **Create** of the Foundry account on an existing estate means the salt was lost: stop, do not apply.

Then compile the generated MCP policies on the policy-probe API Management (a write in `rg-tfdemo-policyprobe` only; `-EnsureProbe` creates the probe if it is absent, which takes up to 45 minutes the first time, and merges any missing tenant governance tag). A policy that API Management refuses would otherwise surface only in `postprovision`, after the long Developer create:

```powershell
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <SUBSCRIPTION_ID> -Location swedencentral `
    -PolicyDir Demo/src/agents/build/out/policies -EvidencePath Demo/.azure/demo/apim-policy-probe.json -EnsureProbe
```

Exit 0 means every policy saved. `SKIPPED-TIER` for `rate-limit-by-key` and `quota-by-key` is expected (Consumption has neither; the Developer estate proves them). Any `FAIL` or `PROBE-ERROR` stops the deployment ([probe README](../../infra/probe/README.md)).

## Step 5: Provision, deploy and create the agents

```powershell
azd up
```

`azd up` runs the hook chain in this order. You do not run the hooks by hand, but the order explains where a failure comes from.

1. `preprovision`: tenant and principal checks, soft-deleted APIM check, the three Entra app registrations (`tf-workbench-demo`, `tf-agent-tools-demo`, `tf-platform-demo`), the Foundry name salt `FOUNDRY_NAME_SALT`, then the resource group and the container registry (subscription deployment `cs22demo-acr-<env>`) and the import of the pinned ClamAV image (`Demo/infra/clamav-image.json`) into that registry by digest, and the flag `APIM_KILLSWITCH_READY`; the persona users are created only when `DEMO_CREATE_USERS` is `true`, which this runbook leaves off (step 6). The ClamAV import is the only Docker Hub contact: if Docker Hub refuses it three times (anonymous rate limit), the provision stops; wait and run `azd up` again
2. Bicep provision (APIM Developer takes tens of minutes). Every MCP API starts with a fail-closed policy that answers 503 and calls no backend. The `docs-service` scanner sidecar runs from the registry copy from the first provision
3. `postprovision`: the 38 `bl-tipping-off` blocklist items, a read-only check that the pinned ClamAV image is in the registry, the `ops-runner` image and job, `Svc.*` and `Tools.*` role assignments, SQL schema and users through the job, the six `tf-ks-<agent>` named values (created only if absent, value `running`), the writer role for `id-workflow`, then the second APIM step: the generated MCP policies are armed and `APIM_POLICY_MODE` becomes `generated`
4. `predeploy`: read-only gate that refuses to ship unless the policies are armed and the job image exists
5. `azd deploy` of 8 Container Apps (images built in ACR) and the Function app. **After each Container App**, its service hook `postdeploy` pins it by digest (S10, next section)
6. `postdeploy`: waits for the Function health, runs [Deploy-Agents.ps1](../../scripts/agents/README.md) (six agents, one connection each to its MCP server, a 120-second propagation wait, one smoke call per agent), and seeds when `DEMO_SEED_ON_DEPLOY` is `true`

Checks when `azd up` ends:

```powershell
azd env get-value APIM_POLICY_MODE        # generated
azd env get-value APIM_KILLSWITCH_READY   # true
azd env get-value SERVICE_WORKBENCH_URI   # the workbench address
```

If `azd deploy workflow` fails, check the log first. A failure after "workflow: Done" is a hook failure, so re-run `postdeploy` and do not republish. Otherwise publish the built package with the fallback, which never uses `az functionapp deploy`:

```powershell
pwsh -File Demo/scripts/hooks/Publish-WorkflowPackage.ps1 -EnvironmentName demo -Build
```

If only the agents need to be redone (a stale agent, a changed definition), run the agent deployment on its own:

```powershell
pwsh -File Demo/scripts/agents/Deploy-Agents.ps1 -EnvironmentName demo -Agents all
pwsh -File Demo/scripts/agents/Deploy-Agents.ps1 -EnvironmentName demo -VerifyOnly
```

### Service images by digest (S10)

`azd deploy <service>` points a Container App at a unique but mutable tag (`<acr>/cs22-demo/<service>-<env>:azd-deploy-<epoch>`). Each of the 8 Container App services in `Demo/azure.yaml` therefore has a **service** hook `postdeploy` ([Pin-ServiceImages.ps1](../../scripts/hooks/Pin-ServiceImages.ps1)), which azd runs right after that service is deployed, from the service folder, so `azd deploy workbench` pins exactly `workbench`:

1. read the image the app runs now; if it is already `…@sha256:<digest>`, nothing changes (no new revision)
2. lock the tag in the registry (`az acr repository update --image <repo>:<tag> --write-enabled false --delete-enabled false`) and protect its manifest from deletion, then read the digest of the locked tag
3. `az containerapp update --container-name <service> --image <acr>/<repo>@sha256:<digest> --revision-suffix pin-<epoch>`: **one new revision** with the same content; in Single revision mode the previous revision keeps serving until the new one is ready
4. wait (up to 600 s) until that revision is Provisioned, Healthy, active and the latest ready one
5. `azd env set SERVICE_<SVC>_IMAGE_NAME <acr>/<repo>@sha256:<digest>`

It is **not** deferred by `DEMO_DEFER_POSTDEPLOY` (that flag defers only the project-level `postdeploy`: health wait, agents, seed). A failure stops azd with a message that says what the app runs and how to re-run. The Function app is not a Container App and is not pinned. `azd provision` keeps the live image of an existing app, so a later provision keeps the digest. The deploying identity needs metadata write on the registry; the deployer is subscription Owner and the registry uses "RBAC Registry Permissions", which covers it (no extra role).

Re-run the pin on its own (idempotent; a pinned app is left alone):

```powershell
azd hooks run postdeploy --service workbench                                         # one service, through azd
pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -Service workbench
pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -All          # all 8, e.g. an estate deployed before an earlier revision (no rebuild, no provision)
pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -All -PlanOnly  # prints the plan, changes nothing
```

**Roll back or roll forward:** deploy again. `azd deploy <service>` from an older or newer commit builds and pushes a new unique tag, and the hook pins and locks it. To go back to an earlier image without a rebuild, point the app at that image's digest (it is still in the registry; its tag is locked, so it cannot have changed): `az containerapp update -n ca-<service>-demo -g rg-cs22demo-demo-sdc --container-name <service> --image <acr>/<repo>@sha256:<old digest>`, then `azd env set SERVICE_<SVC>_IMAGE_NAME` to the same reference. Locked tags are never unlocked by the scripts; `azd down` deletes the registry with them. To remove an old locked image by hand, unlock its tag and manifest first (`--write-enabled true --delete-enabled true` on both).

## Step 6: Create the persona users and sign in with a Temporary Access Pass

**(changed; project decision: the personas must not get MFA prompts)** The tenant's Microsoft-managed Conditional Access policies require MFA for every user, and one of them **blocks the registration of security info**, so a persona cannot register an authenticator. Each persona therefore signs in with a **Temporary Access Pass (TAP)**: it satisfies MFA in Conditional Access, needs no registration and no policy exclusion, and the script creates it. The script is `New-EntraUsers.ps1 -IssueTap` ([deviations O9](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7)); the tenant TAP policy it may change and the deployer permissions it needs are explained below.

**Prerequisites**

* the deployment principal holds the three extra Graph permissions of [step 2](#step-2-create-the-deployment-identity-once) (`New-DeploymentPrincipal.ps1 -EnvironmentName skel`, re-run once as the Global Administrator; the principal is `tf-demo-deployer-skel`, reused for `demo`)
* the **service-principal session** of step 2 (`DEMO_AUTH_MODE=Spn`, client ID, thumbprint; its own PowerShell window): the Azure CLI's delegated token cannot read or write authentication-method policies, so `-IssueTap` refuses to run any other way, and says so before it creates anything
* an interactive PowerShell window (not redirected, not a CI session) so that the values can be shown once on the console device; with `-MailCredentials` the e-mail works from any session
* the mail prerequisites below, if you use `-MailCredentials`

**Run it** (the first command only reads: it prints the plan, including the exact tenant policy change, and creates nothing):

```powershell
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <NOTIFY_EMAIL> -IssueTap -MailCredentials -PlanOnly
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <NOTIFY_EMAIL> -IssueTap -AllowTapPolicyChange -MailCredentials
```

What the script does, in this order, and what it never does:

1. Reads the **tenant Temporary Access Pass policy** and prints a plan. If the policy must change, it stops **before it creates anything** unless you pass `-AllowTapPolicyChange`, and prints the exact change. These are **tenant-level settings**: enable the method if it is off (only the persona group is targeted; inactive existing targets such as `all_users` are not switched on), **add** the persona group to `includeTargets` (existing targets are merged and never dropped), raise `maximumLifetimeInMinutes` to the requested lifetime (at most 43200 = 30 days) and allow multi-use (`isUsableOnce = false`), each only when it is not already so. A policy already enabled for all users, multi-use and long enough is left untouched and needs no consent. The original values are written to `.azure/<env>/entra-objects.json` and **restored by `Remove-EntraObjects.ps1` and so at teardown**
2. Creates or updates the 11 persona users `tf.<short>@<tenant domain>` with their workbench app roles and sets the contact address, as before
3. Creates the group **`tf-demo-personas`** (security group, the environment marker in its description, recorded in the manifest, removed at teardown) holding the 11 personas
4. Changes the tenant policy as planned (only with `-AllowTapPolicyChange`), then deletes each persona's existing TAP and creates **one multi-use TAP per persona** of `-TapLifetimeDays` (default 30, capped at the policy maximum). A just-created user may answer 404 for a short while (Graph replication): the script retries with a bounded backoff
5. Shows each TAP **once** on the console device with its expiry (not through a PowerShell stream, so a transcript or a captured hook output never holds it), and with `-MailCredentials` e-mails the table (UPN, persona, roles, TAP and its expiry, plus the password of every user created or reset in the run) to the admin mailbox. The TAP is never written to a log, an evidence file, the manifest or the azd environment; it goes to the DPAPI file only with `-IncludeSmokeClient`

**(accepted risks, [security-posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled))** a TAP is a multi-use credential valid for up to 30 days; the e-mail holds all 11 in clear text until you delete it; the deployment principal holds wider tenant-admin-level rights ([ADR-007 amendment 1](../adr/ADR-007-deployment-identity.md)); and the tenant TAP policy is changed for the duration of the demo.

Run `-IssueTap` again at any time to replace every TAP (for example when the 30 days run out, or the mailbox may have been exposed). To issue a pass for one persona only, add `-OnlyPersonas <short>`. Without `-IssueTap` the script behaves as before (passwords only, and an MFA method to register).

Without `-MailCredentials` the passwords and passes are only shown on the console (the original behaviour); `-MailTo <other mailbox>` sends the mail somewhere other than `-NotifyEmail`. **(project decision)** With `-MailCredentials` the same values are **also e-mailed in clear text** to the admin mailbox (`-MailTo`, default `-NotifyEmail`); this is an accepted demo risk ([security-posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled), [deviations O8](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7)). The command sends **one** message (environment, workbench URL from `SERVICE_WORKBENCH_URI`, a table of UPN, persona, app roles, password and TAP with its expiry, and the sign-in steps below) through the estate's Azure Communication Services Email resource (`ACS_ENDPOINT`, `ACS_SENDER_ADDRESS` from the azd environment) with the deployer's (or your) Entra token, then polls the send to `Succeeded` or `Failed` and prints the status. If the send fails, the script says so, exits with code 1 and the values printed on the console are your fallback (copy them first); with redirected output re-run with `-ResetPasswords -IssueTap -MailCredentials`. Prerequisites:

* the recipient mailbox exists: a sandbox tenant may have no Exchange licence, so check that the `NOTIFY_EMAIL` mailbox exists, or pass `-MailTo` with a real one
* the signed-in identity may send through the ACS resource (role `Communication and Email Service Owner` on it; a 401 or 403 names the role, and the script never grants one). **In service-principal mode the sender is the deployment principal.** Its subscription Owner role was found sufficient by probe PR-07 (like Contributor and the custom `tf-acs-email-sender`), but it is unproven for this estate until the first send. If the mail answers 403, the console values are your fallback; grant the role once, as an Owner, and run again:

  ```powershell
  $acs = az resource list -g rg-cs22demo-demo-sdc --resource-type Microsoft.Communication/communicationServices --query "[0].id" -o tsv
  az role assignment create --assignee <deployer client id> --assignee-principal-type ServicePrincipal --role "Communication and Email Service Owner" --scope $acs
  ```
* the Azure-managed ACS sender domain (`DoNotReply@<guid>.azurecomm.net`) may land in the junk folder
* **delete the mail** (and empty Deleted Items) once the passwords and passes are in your password manager

If you lose a password, reissue it with `-ResetPasswords -OnlyPersonas <short>` (add `-MailCredentials` to e-mail the new one; the mail then holds only the re-issued users). In service-principal mode an app-only password reset also needs the deployment identity to be created with `-EnablePasswordReset`; otherwise switch that one command to `DEMO_AUTH_MODE=Interactive`. A lost or expired TAP needs no password reset: run `-IssueTap -OnlyPersonas <short>` again.

**Signing in with the TAP.** Once per persona, in a separate private browser window or browser profile each time (nothing is registered, nothing is installed):

1. Open the workbench address from step 5 and sign in as `tf.<short>@<tenant domain>`: type the **user name** and select Next
2. When the page asks for a password or for verification, choose **Use a Temporary Access Pass instead** (under *Other ways to sign in* / *Sign-in options*) and enter the pass from the console or the e-mail. The pass satisfies the tenant's MFA requirement; the password is not needed
3. The pass is multi-use until its expiry (30 days by default), so the same pass signs the persona in again later, and signs it in again at **every step-up** (each gate signature, stop and re-arm opens a fresh sign-in pop-up with `prompt=login` and a positive `max_age`; the demo only needs a sign-in age of at most 300 seconds). The pass is entered **once** per sign-in: if the sign-in returns to the pass prompt after you entered it, the workbench is an old build that still sends `max_age=0`; run `azd deploy workbench`
4. Sign out

** Unattended.** The scenario runner can type the user name and the pass itself at every sign-in and step-up: `Run-Scenarios.ps1 -AutoSignIn` ([scenario runner](scenario-runner.md#unattended-sign-in--autosignin)); it reads the passes from the DPAPI file that `New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient` writes. For the manual sign-in above nothing changes.
A password-only sign-in does not complete (the tenant asks for MFA, and the registration of a method is blocked, for example with `AADSTS50079`): only the TAP satisfies MFA for these users. The users go with the teardown, and their TAPs with them. The user list is in the [README](../../README.md#the-eleven-personas).

### Persona handoff

The person who runs `azd up` is often not the person who presents. Hand the personas over like this:

1. Run `New-EntraUsers.ps1 -IssueTap` in the service-principal window with the presenter present, or with the presenter's password manager open. Each password and each TAP is printed **once** on the console device (not through a PowerShell stream, so a transcript or a captured hook output never holds it); with redirected output or a CI variable it is not printed at all, and you re-run interactively with `-IssueTap` (and `-ResetPasswords` for a password). Add `-MailCredentials` to also e-mail the list (UPN, persona, roles, password, TAP and its expiry, sign-in steps) to the admin mailbox (`-MailTo`, default `-NotifyEmail`): `pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <NOTIFY_EMAIL> -IssueTap -AllowTapPolicyChange -MailCredentials`; the mail works even from a redirected session, and the values then sit in that mailbox in clear text until the mail is deleted (accepted risk, [deviations O8 and O9](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7))
2. The passwords and passes are never stored by the demo: not in Key Vault, the repository, the azd environment or a log (the mailbox copy of step 1 is the user-accepted exception). The only other exception is the dormant smoke-client opt-in: with `-IncludeSmokeClient` they are also written to an operator-only DPAPI-protected file `%LOCALAPPDATA%\cs22-demo\<env>\demo-users.clixml` (passwords as `tf.<short>@...`, passes as `tap:<upn>`, their expiry as `tapexp:<upn>`), readable only by the same Windows account on the same machine and removed by `Remove-EntraObjects.ps1`. **(deviation O10)** The scenario runner's `-AutoSignIn` reads the passes from that file to sign the personas in unattended ([scenario runner, unattended sign-in](scenario-runner.md#unattended-sign-in--autosignin)); the exact command to refresh it is `pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <mailbox> -IssueTap -IncludeSmokeClient [-MailCredentials]` (**`-IssueTap` replaces every existing pass of the personas it covers**, so the old ones, and the ones in the mail, stop working). Leave that switch off unless you need it
3. The presenter keeps the 11 passes in their password manager and notes which persona is which, in their own notes and not in the repository
4. Confirm the handoff by signing in once per persona on the workbench with the TAP, then disable the accounts until the demonstration (step 10)
5. A lost or expired TAP is replaced with `-IssueTap -OnlyPersonas <short>`; a lost password is reissued with `-ResetPasswords -OnlyPersonas <short>`

No **Conditional Access MFA exclusion** is needed or requested any more: the TAP satisfies the tenant's MFA policies as they are. The scripted password flow (`-SigningMethod ropc-optin -IHaveACaExclusion`, deviation 12) still presumes an exclusion that does not exist, so it stays a dormant opt-in; the scenario runner's default is a headed interactive sign-in per persona, now with the TAP ([scenario runner](scenario-runner.md)).

Optional live-demo roles for the segregation-of-duties demonstration (G4 by the same person, G3 by the G2 signer) are granted and reverted with:

```powershell
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <addr> -GrantExtraRole examiner:SecondApprover
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <addr> -RevokeExtraRole examiner:SecondApprover
```

## Step 7: Seed through the ops-runner

The seed, reset and directory sync run in the in-VNet `ops-runner` job, started from this machine by `Invoke-OpsRunner`. Never try to reach SQL or Blob directly.

```powershell
pwsh -File Demo/scripts/seed/Seed-Demo.ps1 -EnvironmentName demo -PlanOnly
pwsh -File Demo/scripts/seed/Seed-Demo.ps1 -EnvironmentName demo            # skip when DEMO_SEED_ON_DEPLOY already ran it today
pwsh -File Demo/scripts/seed/Sync-UserDirectory.ps1 -EnvironmentName demo   # needs the users of step 6
```

The seed loads reference data, the baseline sanctions lists, the credit references of the run and 45 document packs with relative dates for the run date. `Sync-UserDirectory.ps1` writes the 11 users' object IDs, UPNs and contact address into the user directory, which the notices need (`Seed-Demo.ps1 -SyncUsers` does both in one run). Run the seed again for a new run date; the packs are deterministic for a date, so the layout cache keeps hitting. The EICAR file of scenario INT-1 is withheld unless you add `-IncludeEicar`. Each run writes a status-and-counts record under `Demo/.azure/<env>/`.

## Step 8: Smoke-check one presentation

Sign in as `tf.tradeops@<domain>`, open `#/intake`, enter the scenario pack `HP-1`, register it and confirm that the case reaches `EXTRACTED` and then waits for the examiner. That single path proves the malware scan, Document Intelligence, the extraction agent, the tool call through APIM and the workflow. Then follow [demo-day.md](demo-day.md), or run the critical scenarios with the [scenario runner](scenario-runner.md).

## Step 9: Warm up before every demonstration

The demo runs **warm** during a demonstration window (project decision; [deviations O1](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7)). Container Apps scale to zero, and the serverless database pauses after 60 minutes. Cold paths cost minutes; warm paths cost seconds. Gate GS measured the warm path only: register to first tool call in 33.5 seconds (limit 90). The case of a first request after the database has auto-paused, without a warm-up, was **not** tested, so never start a demonstration without this step.

```powershell
azd env set DEMO_WARM true
azd provision                      # minimum 1 replica for the six warm apps: docs-service, mcp-adapters and the four simulators
pwsh -File Demo/scripts/hooks/warm-up.ps1 -EnvironmentName demo
```

If the demonstration follows the first deployment directly, set `DEMO_WARM` to `true` in step 3, before `azd up`, and skip the extra provision here.

`warm-up.ps1` calls the health routes of the apps cold and warm, starts the `ops-runner` job once with `sql-ping` (which resumes the database with a single query), and wakes `docs-service` **last**: its health route twice, then the ClamAV warm call. It prints and records the timings. From the operator machine the ClamAV call answers 401, because the route needs a platform role; that is expected and reported as a note. A provision never re-arms a stopped agent. Run the warm-up again if more than an hour passes before the audience arrives (SQL auto-pause). After the demonstration, return to scale-to-zero:

```powershell
azd env set DEMO_WARM false
azd provision
```

The six warm replicas cost about USD 0.10 to 0.30 per hour on top of the idle rate, and SQL adds about USD 0.26 per hour while it is online ([cost-and-teardown §1c](../architecture/cost-and-teardown.md#1c-reuse-mode-and-the-warm-demo-window)), so keep the window short. A teardown resets `DEMO_WARM` to `false` by itself.

## Step 10: Close the session

* Disable the persona accounts: `pwsh -File Demo/scripts/entra/Set-EntraUserState.ps1 -EnvironmentName demo -Disable` (use `-Enable` before the next demonstration)
* Decide whether to tear down now. The estate costs about USD 3.3 per day while idle. Tear down between demo sessions and after 7 idle days ([teardown guide](teardown.md))

## Gate GS walking skeleton (reuse mode)

The walking skeleton (`Demo/scripts/skeleton/Run-Skeleton.ps1`, environment `skel`) proves the real IaC with the extraction agent only. Gate GS passed 11 of 11 in an earlier run, and its estate is torn down, so the final deployment deploys with the steps above. Use the harness again only to re-prove a change to the IaC or the hooks. Since the project decisions it can keep its estate between runs ([deviations O7](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7); details and every switch in the [skeleton README](../../scripts/skeleton/README.md)). Each command below writes to Azure behind the harness's own gates; `-AssumeApproved` needs a recorded user approval as `-ApprovalRef`.

```powershell
# (a) fresh run that KEEPS the estate (provisioned warm from the start; no teardown at the end)
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -EnvironmentName skel -AssumeApproved -ApprovalRef <ref> -ReuseEstate
# (b) targeted re-run on the kept estate: the named checks, or without -Checks every check whose latest result is not pass
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -EnvironmentName skel -AssumeApproved -ApprovalRef <ref> -ReuseEstate -Checks GS-02,GS-04
# (c) final run: the remaining checks, then the teardown (GS-07) and the verdict
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -EnvironmentName skel -AssumeApproved -ApprovalRef <ref> -ReuseEstate -Teardown
```

* The runner prints its plan first: it provisions again only when the hash of `infra/**` and the hooks changed, deploys only the services whose sources changed, and re-runs only what you named or what did not pass
* The verdict is the latest result of each check **on the same estate**; `Demo/scripts/skeleton/out/gate-gs-summary.md` says which run produced which result. A reuse run without `-Teardown` exits 0 with GS-07 "pending by design"
* `-AdoptInfraHash` skips a re-provision after a hook change that does not alter what a provision writes (log reading, retries). It is a coordinator decision after reading the diff
* A kept warm estate costs about USD 0.25 to 0.75 per hour. Run (c) as soon as the checks pass; `-Phase Cleanup` is the safety net after an aborted run
* After the final teardown only `rg-tfdemo-policyprobe` and the deployment service principal remain, plus the resource-group budget until the teardown fix of DEV-092 has run live ([teardown guide, step 2](teardown.md#step-2-verify))
