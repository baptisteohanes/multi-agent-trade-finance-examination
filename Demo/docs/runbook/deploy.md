---
title: Deploy runbook
description: Step-by-step deployment of the demo estate with azd, from deployment identity to a warmed, seeded estate
author: demo team
ms.date: 2026-12-02
ms.topic: how-to
---

Every step below that creates, changes or deletes a cloud resource or a directory object makes a real change in your sandbox subscription (`AZURE_SUBSCRIPTION_ID`) and tenant (`AZURE_TENANT_ID`). Read what a script prints before you confirm it: each script prints its plan first, and most accept `-PlanOnly`.

What you should know before you start:

* Everything goes into one resource group, `rg-cs22demo-<env>-sdc`, in `swedencentral`, plus an infrastructure group that the Container Apps platform creates
* An inherited management-group policy forces Storage (blob, queue, table), Key Vault and SQL to be private. The templates create five private endpoints and five private DNS zones and set `publicNetworkAccess` to Disabled on all three, so there is nothing to configure by hand, and nothing on the operator machine can reach those data planes
* Foundry, API Management, Communication Services, Durable Task Scheduler and the container registry stay public behind Entra ID. If a policy ever forces the Foundry account private, stop and ask: that adds a private endpoint and three DNS zones (about USD 8.80 per month) and needs a decision
* There is no pipeline. You deploy either as the interactive MFA operator, or as the certificate service principal for unattended runs (step 2)
* The Foundry account name carries a random six-character salt per estate (`aif-cs22demo-<env>-<salt>`, azd value `FOUNDRY_NAME_SALT`). `preprovision` generates it and `postdown` clears it. Never set, change or clear it yourself while the estate exists
* The demo resource groups (not the resources) carry four tenant governance opt-out tags: `SecurityControl`, `TrustControl`, `Automation` and `CostControl` = `Ignore` (deviation O4). The templates set them; do not add them by hand
* One resource lives outside the estate: a Consumption-tier API Management in `rg-tfdemo-policyprobe`, which checks that the generated MCP policies compile before a provision (step 4). `azd down` leaves it alone; it is removed only in the final cleanup ([teardown guide](teardown.md#step-3-final-cleanup-of-the-demo-last))

## Step 0: Set the four values (once per azd environment)

The repository is not tied to any tenant. Four settings describe your sandbox. Every script and hook reads them from the process environment or from the azd environment file (`Demo/.azure/<env>/.env`, not committed). If a value is missing, malformed or still a `<placeholder>`, the script stops before its first Azure call and prints the exact command that fixes it.

| Variable | Meaning | Where it is read | How to set it | What fails if it is unset |
| --- | --- | --- | --- | --- |
| `AZURE_TENANT_ID` | ID of the sandbox tenant | tenant guard of every hook and script, `az login`, the e2e runner | `azd env set AZURE_TENANT_ID <TENANT_ID> -e demo` | hooks and Entra scripts stop at their first guard |
| `AZURE_SUBSCRIPTION_ID` | ID of the sandbox subscription | subscription guard, what-if, ARM validate, the budget and teardown checks | `azd env set AZURE_SUBSCRIPTION_ID <SUBSCRIPTION_ID> -e demo` | the same |
| `DEMO_TENANT_DOMAIN` | initial `<name>.onmicrosoft.com` domain | persona user names, smoke and e2e runners | `azd env set DEMO_TENANT_DOMAIN <TENANT_DOMAIN> -e demo` | the runners stop (or take `-UpnDomain` / `--upn-domain`); user creation uses the tenant's default domain when Graph answers |
| `NOTIFY_EMAIL` | mailbox for budget alerts and demo notices | the skeleton runner, `New-EntraUsers.ps1 -NotifyEmail` | `azd env set NOTIFY_EMAIL <NOTIFY_EMAIL> -e demo` | the skeleton `Env` phase stops |

If the azd environment does not exist yet, create it first (step 3), then set the four values. For the skeleton environment, repeat the commands with `-e skel`. For a single session you can export the same names instead (`$env:AZURE_TENANT_ID = '<TENANT_ID>'`). The automated tests inject fake values themselves and need none of this.

## Step 1: Check the machine and the tenant (read only)

```powershell
az login --tenant <TENANT_ID>
az account set --subscription <SUBSCRIPTION_ID>
az --version; azd version; pwsh --version; python --version; uv --version
az bicep install
$env:PATH = "$env:LOCALAPPDATA\Programs\azd;$env:PATH"     # only when azd is installed per user
```

Required versions: `az` 2.67 or later, `azd` 1.12 or later, `pwsh` 7.5 or later, Python 3.12, `uv` and Bicep. The read-only preflight checks the tools, the tenant, the resource providers, the model quota (family `OpenAI.GlobalStandard.gpt-5.1`; the need is `MODEL_CAPACITY_GENERAL` + `MODEL_CAPACITY_EXAM` of the session) and any leftovers of an earlier estate:

```powershell
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -EnvironmentName demo -Phase Preflight
```

If it reports a soft-deleted API Management, Key Vault or Cognitive Services account from an earlier estate, purge it first ([teardown guide](teardown.md), items 1 to 3).

### Model quota

The estate deploys `gpt-5.1` version `2025-11-13` (Global Standard only, no provisioned throughput) as `gpt-51-general` and `gpt-51-exam`. A fresh estate needs 750 (thousand tokens per minute) of unused `OpenAI.GlobalStandard.gpt-5.1` quota in `swedencentral`: 500K for `gpt-51-general` and 250K for `gpt-51-exam`, against a regional limit of 1,000. The `demo` environment needs the full 1,000 (750K for general). The skeleton preflight above checks this; to confirm the headroom yourself:

```powershell
az cognitiveservices usage list --location swedencentral --query "[?name.value=='OpenAI.GlobalStandard.gpt-5.1'].{limit:limit, used:currentValue}" -o table
```

* Why the general deployment is larger: the extraction step sends one large request (about 47K prompt tokens and up to 34K output tokens). A deployment also enforces a short-window allowance of capacity / 60 per second (about 4,166 per second at 250K), so at 250K a single extraction call hit rate limits (429) even on an idle deployment. Doubling the capacity doubles the allowance. The other calls (6K to 13K prompt tokens) see no 429s at 250K.
* With less quota: set `azd env set MODEL_CAPACITY_GENERAL <n>` to what is free (for example `250`; range 1 to 1000) before `azd provision`. The estate still works, but expect more extraction 429s. The workflow's rate-limit budget (`TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`, 600 s) absorbs some of them; the rest send the case to the manual queue with `MODEL_RATE_LIMITED`.
* With more quota (the `demo` environment): where the whole regional limit is free for this estate (nothing else on `gpt-5.1` Global Standard in `swedencentral`), set `azd env set MODEL_CAPACITY_GENERAL 750` (750 + 250 = 1,000). That lets two extraction calls (about 55K to 62K estimated tokens each) start in the same short window, which matters when the scenario runner runs two at a time. The repository default stays 500, so a subscription with a shared quota can still provision. With 750, any other `gpt-5.1` Global Standard deployment in the region (a second estate, for example) fails with `InsufficientQuota` until this one is lowered.
* Cost: Global Standard bills per token. Capacity is a rate ceiling with no fixed charge, so 500K costs nothing more than 250K for the same tokens.
* Output-token caps: the workflow sends each agent's output cap with every call (`TF_AGENT_SEND_MAX_OUTPUT_TOKENS` = `true`). The caps were measured for GPT-5.1, so keep `true`. A new model is measured first with `TF_AGENT_SEND_MAX_OUTPUT_TOKENS=false`; its caps are then set from the measured output and the key goes back to `true` (`azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS true`, `azd provision`; the Function app restarts).
* Changing the model: create the new deployments under new names, provision, redeploy the agents, run the smoke check, and only then delete the old pair; incremental deployment never deletes them.

### TLS on the operator machine

The operator-side Python clients (agent deployment, scenario runner, the `predown` agent delete) offer only the TLS key-exchange groups `X25519:P-256` by default, because the operator network failed most handshakes to the Foundry front end otherwise (deviation O6). The preflight prints the groups in its `python:tls` line. On a network that does not need this, `$env:TF_TLS_GROUPS = 'off'` restores the OpenSSL defaults. Certificate verification is never relaxed either way.

## Step 2: Create the deployment identity (once)

A Global Administrator runs this once. It creates the application and service principal `tf-demo-deployer-<env>` with a certificate (no client secret), the Owner role on the subscription, and the Microsoft Graph application permissions listed in [scripts/identity/README.md](../../scripts/identity/README.md). This identity has wide rights (deviation 15), so use it only in this sandbox tenant.

### Which principal to use

This repository's deployer principal is `tf-demo-deployer-skel`, created with `-EnvironmentName skel` (its manifest is `Demo/.azure/skel/deployer-principal.manifest.json`). It is reused for the `demo` environment: the principal does not belong to a deployment environment, and the sign-in below works for any azd environment. Always run the bootstrap with `-EnvironmentName skel`, including to add permissions or rotate the certificate. Running it with `-EnvironmentName demo` would create a second principal (`tf-demo-deployer-demo`) with its own Owner role, consent and certificate, which nobody removes at teardown unless you remember it.

```powershell
az login --tenant <TENANT_ID>          # as the Global Administrator, one MFA prompt
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel
```

### Sign in as the principal

Read the sign-in values from the manifest; do not copy them from an old message or from this page. The client ID, the thumbprint and the PEM path change when the certificate is rotated. They are in the gitignored manifest (IDs, thumbprint and a path, never key material), and the script also prints them when it ends:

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

Every hook and script reads `DEMO_AUTH_MODE=Spn`. The walking-skeleton harness has the same switch as a parameter, `Run-Skeleton.ps1 -AuthMode Spn`. The certificate is valid for 30 days by default.

Run the service-principal session in its own PowerShell window, with its own `az` and `azd` profile folders, so that your personal `az login` is neither used nor changed. Set the folders before the sign-in commands above, and sign the profiles out at the end:

```powershell
$env:AZURE_CONFIG_DIR = "$env:LOCALAPPDATA\cs22-demo\spn-az"
$env:AZD_CONFIG_DIR   = "$env:LOCALAPPDATA\cs22-demo\spn-azd"
# ... the az login and azd auth login commands printed by the script ...
az account show --query user.type -o tsv        # servicePrincipal
azd auth login --check-status                   # the same client ID
```

To deploy as the interactive MFA operator instead, skip this step, leave `DEMO_AUTH_MODE` unset, and expect an MFA prompt for each write and delete (the tenant policies `sys.mfa-write` and `sys.mfa-delete` apply to users, not to service principals). Persona sign-in stays interactive either way.

### Certificate reuse and rotation

Running the bootstrap again (for example, to add permissions) keeps the certificate when all of these hold: the PEM from the manifest exists, it is the certificate the manifest names, more than 7 days remain, and Entra holds it on the application. The script then prints `Reusing the certificate ...`. Otherwise it prints `A NEW certificate is created because <cause>`.

A new certificate replaces the application's key credentials: the previous thumbprint stops working at once, its PEM and store copy are deleted, and every window signed in with it must sign in again. `-RotateCertificate` does the same on purpose, before the 30 days end:

```powershell
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -RotateCertificate
```

After a permission change or a rotation, sign out and in again in the window that deploys. A token cached by the Azure CLI or azd keeps the old roles (or the old certificate) until it expires. Sign out of both, then repeat the sign-in block above (it reads the manifest again):

```powershell
az logout
azd auth logout
```

### Permissions for the persona Temporary Access Pass

Step 6 issues a Temporary Access Pass (TAP) for each persona, unattended, as this principal. That needs three more Graph permissions: `UserAuthenticationMethod.ReadWrite.All`, `Policy.ReadWrite.AuthenticationMethod` and `Group.ReadWrite.All` (the last one for the persona group). An existing principal gets them when the Global Administrator runs the same command again: it adds the missing application permissions, grants admin consent (an assignment by the administrator is the consent) and removes nothing. `-PlanOnly` lists exactly what it would add:

```powershell
az login --tenant <TENANT_ID>          # as the Global Administrator, in YOUR OWN az profile (not the service-principal window)
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly     # "THIS RUN ADDS (3)": the three permissions
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel               # adds and consents them; verifies the token roles (consent can take a few minutes)
```

If a later script reports that the deployer's token still lacks one of them right after the consent, wait a few minutes. Then run `az logout` and `azd auth logout` in the service-principal window and sign in again with the block above to get a new token.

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

Do not set `DEMO_CREATE_USERS` for a real deployment. The user-creation script shows each one-time password only in an interactive window (and says so when its output is redirected), so you create the users yourself in step 6, after `azd up`.

Optional values and their defaults:

| Value | Default | What it does |
| --- | --- | --- |
| `DEMO_AGENTS` | `all` | Which agents to deploy; deploy fewer only for a partial test |
| `MODEL_CAPACITY_GENERAL` | 500 (thousand tokens per minute; range 1 to 1000) | Capacity of `gpt-51-general`; see [Model quota](#model-quota) |
| `MODEL_CAPACITY_EXAM` | 250 (range 1 to 250) | Capacity of `gpt-51-exam` |
| `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S` | 600 (range 30 to 900; 180 without the setting) | How many seconds an agent step keeps retrying model rate limits, including holds inside Foundry |
| `TF_AGENT_STEP_MAX_CONCURRENCY` | 2 (`0` = no cap; range 0 to 20) | Agent steps in flight per model deployment, across all Function instances |
| `TF_AGENT_STEP_SLOT_WAIT_S` | 180 (range 0 to 900) | How many seconds a step waits for a free slot before it ends with `MODEL_CAPACITY_BUSY` |
| `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` | `true` | Sends each agent's `max_output_tokens` with every call. Must be `true` on GPT-5.1; set `false` only to measure a new model's output, then back to `true` |
| `WORKFLOW_PYTHON_THREADS` | 16 (range 1 to 32) | Becomes `PYTHON_THREADPOOL_THREAD_COUNT`: the worker threads for the synchronous workflow activities. An agent step blocks one thread for minutes, and the worker default is only about 5 on a 2048 MB Flex instance |
| `DEMO_WARM` | `false` | The warm demo window; see step 9 |
| `DEMO_SEED_ON_DEPLOY` | unset | Seeds for today's date, which must lie between 2026-08-31 and 2027-05-02 (the holiday calendar's coverage); outside that range the seed stops before writing anything |

The five `TF_AGENT_*` and `WORKFLOW_PYTHON_THREADS` values become Function app settings, so changing one restarts the Function app: set them before a scenario run, never while one is in flight. For a concurrent scenario run, such as the evaluation, raise the cap with `azd env set TF_AGENT_STEP_MAX_CONCURRENCY 4` (and, if steps queue longer, `azd env set TF_AGENT_STEP_SLOT_WAIT_S <seconds>`), then run `azd provision --preview` and `azd provision`. Setting 2 and 180 again restores the default behaviour at the next provision.

Leave `FOUNDRY_NAME_SALT` and `CLAMAV_IMAGE_DIGEST` alone: `preprovision` writes them.

## Step 4: Preview the provision (read only)

```powershell
azd provision --preview
```

On a fresh estate, the preview shows only creates. On an existing estate, every reported change must match a row of [Demo/infra/what-if-known-noise.md](../../infra/what-if-known-noise.md); any other change is real and needs an explanation before you go on. Most noise comes from `reference()` values that ARM what-if cannot resolve. Two kinds of change must never be applied: MCP policies going from `generated` back to `bootstrap`, and any change to `publicNetworkAccess`. A Create of the Foundry account on an existing estate means the salt was lost: stop, and do not apply.

Then check that the generated MCP policies compile, on the policy-check API Management. This writes only in `rg-tfdemo-policyprobe`. `-EnsureProbe` creates that instance if it is absent (up to 45 minutes the first time) and adds any missing governance tag. Without this check, a policy that API Management refuses would only show up in `postprovision`, after the long Developer-tier creation:

```powershell
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <SUBSCRIPTION_ID> -Location swedencentral `
    -PolicyDir Demo/src/agents/build/out/policies -EvidencePath Demo/.azure/demo/apim-policy-probe.json -EnsureProbe
```

Exit code 0 means every policy saved. `SKIPPED-TIER` for `rate-limit-by-key` and `quota-by-key` is expected: the Consumption tier has neither, and the Developer estate checks them. Any `FAIL` or `PROBE-ERROR` stops the deployment ([probe README](../../infra/probe/README.md)).

## Step 5: Provision, deploy and create the agents

```powershell
azd up
```

`azd up` runs the hooks in this order. You do not run them by hand, but the order tells you where a failure comes from.

1. `preprovision`: checks the tenant, the principal and soft-deleted API Management services; creates the three Entra app registrations (`tf-workbench-demo`, `tf-agent-tools-demo`, `tf-platform-demo`); writes the Foundry name salt `FOUNDRY_NAME_SALT`; creates the resource group and the container registry (subscription deployment `cs22demo-acr-<env>`); imports the pinned ClamAV image (`Demo/infra/clamav-image.json`) into that registry by digest; and sets the flag `APIM_KILLSWITCH_READY`. It creates the persona users only when `DEMO_CREATE_USERS` is `true`, which this runbook leaves off (step 6). The ClamAV import is the only contact with Docker Hub: if Docker Hub refuses it three times (anonymous rate limit), the provision stops; wait and run `azd up` again
2. Bicep provision (the Developer-tier API Management takes tens of minutes). Every MCP API starts with a fail-closed policy that answers 503 and calls no backend. The `docs-service` scanner sidecar runs from the registry copy from the first provision
3. `postprovision`: writes the 38 `bl-tipping-off` blocklist items; checks, read-only, that the pinned ClamAV image is in the registry; builds the `ops-runner` image and job; assigns the `Svc.*` and `Tools.*` roles; creates the SQL schema and users through the job; creates the six `tf-ks-<agent>` named values (only if absent, value `running`) and the writer role for `id-workflow`; then arms the generated MCP policies, and `APIM_POLICY_MODE` becomes `generated`
4. `predeploy`: a read-only gate that refuses to continue unless the policies are armed and the job image exists
5. `azd deploy` of the 8 Container Apps (images built in the registry) and the Function app. After each Container App, its own `postdeploy` service hook pins it by digest (next section)
6. `postdeploy`: waits for the Function app to be healthy, runs [Deploy-Agents.ps1](../../scripts/agents/README.md) (six agents, each with one connection to its MCP server, a 120-second propagation wait and one smoke call per agent), and seeds when `DEMO_SEED_ON_DEPLOY` is `true`

Checks when `azd up` ends:

```powershell
azd env get-value APIM_POLICY_MODE        # generated
azd env get-value APIM_KILLSWITCH_READY   # true
azd env get-value SERVICE_WORKBENCH_URI   # the workbench address
```

If `azd deploy workflow` fails, read the log first. A failure after "workflow: Done" is a hook failure: run `postdeploy` again and do not republish. Otherwise, publish the built package with the fallback, which never uses `az functionapp deploy`:

```powershell
pwsh -File Demo/scripts/hooks/Publish-WorkflowPackage.ps1 -EnvironmentName demo -Build
```

If only the agents need to be redone (a stale agent, a changed definition), run the agent deployment on its own:

```powershell
pwsh -File Demo/scripts/agents/Deploy-Agents.ps1 -EnvironmentName demo -Agents all
pwsh -File Demo/scripts/agents/Deploy-Agents.ps1 -EnvironmentName demo -VerifyOnly
```

### Service images by digest

`azd deploy <service>` points a Container App at a unique but mutable tag (`<acr>/cs22-demo/<service>-<env>:azd-deploy-<epoch>`). To make the running image immutable, each of the 8 Container App services in `Demo/azure.yaml` has a `postdeploy` service hook ([Pin-ServiceImages.ps1](../../scripts/hooks/Pin-ServiceImages.ps1)). azd runs it right after that service is deployed, from the service folder, so `azd deploy workbench` pins exactly `workbench`. The hook:

1. Reads the image the app runs now. If it is already `…@sha256:<digest>`, nothing changes (no new revision)
2. Locks the tag in the registry (`az acr repository update --image <repo>:<tag> --write-enabled false --delete-enabled false`), protects its manifest from deletion, and reads the digest of the locked tag
3. Runs `az containerapp update --container-name <service> --image <acr>/<repo>@sha256:<digest> --revision-suffix pin-<epoch>`, which creates one new revision with the same content. In single-revision mode, the previous revision keeps serving until the new one is ready
4. Waits (up to 600 s) until that revision is provisioned, healthy, active and the latest ready one
5. Runs `azd env set SERVICE_<SVC>_IMAGE_NAME <acr>/<repo>@sha256:<digest>`

`DEMO_DEFER_POSTDEPLOY` does not defer this hook; it defers only the project-level `postdeploy` (health wait, agents, seed). If the hook fails, azd stops with a message that says what the app runs and how to run the hook again. The Function app is not a Container App and is not pinned. `azd provision` keeps the live image of an existing app, so a later provision keeps the digest. The deploying identity needs metadata write on the registry; the deployer is subscription Owner and the registry uses "RBAC Registry Permissions", which covers it (no extra role).

To run the pin on its own (it is idempotent; an app already pinned is left alone):

```powershell
azd hooks run postdeploy --service workbench                                         # one service, through azd
pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -Service workbench
pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -All          # all 8, e.g. an estate deployed before an earlier revision (no rebuild, no provision)
pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -All -PlanOnly  # prints the plan, changes nothing
```

To roll back or forward, deploy again: `azd deploy <service>` from an older or newer commit builds and pushes a new unique tag, and the hook pins and locks it. To go back to an earlier image without a rebuild, point the app at that image's digest. It is still in the registry, and its tag is locked, so it cannot have changed: `az containerapp update -n ca-<service>-demo -g rg-cs22demo-demo-sdc --container-name <service> --image <acr>/<repo>@sha256:<old digest>`, then `azd env set SERVICE_<SVC>_IMAGE_NAME` to the same reference. The scripts never unlock a locked tag; `azd down` deletes the registry with them. To remove an old locked image by hand, unlock its tag and manifest first (`--write-enabled true --delete-enabled true` on both).

## Step 6: Create the persona users and sign in with a Temporary Access Pass

The personas must not get MFA prompts during a demonstration. The tenant's Microsoft-managed Conditional Access policies require MFA for every user, and one of them blocks the registration of security info, so a persona cannot register an authenticator. Each persona therefore signs in with a Temporary Access Pass (TAP). A TAP satisfies MFA in Conditional Access, needs no registration and no policy exclusion, and the script creates it: `New-EntraUsers.ps1 -IssueTap` (deviation O9). The tenant pass policy it may change and the permissions it needs are explained below.

### Prerequisites

* The deployment principal holds the three extra Graph permissions of [step 2](#step-2-create-the-deployment-identity-once) (`New-DeploymentPrincipal.ps1 -EnvironmentName skel`, run again once as the Global Administrator; the principal is `tf-demo-deployer-skel`, reused for `demo`)
* You run in the service-principal session of step 2 (`DEMO_AUTH_MODE=Spn`, client ID, thumbprint; its own PowerShell window). The Azure CLI's delegated token cannot read or write authentication-method policies, so `-IssueTap` refuses to run any other way, and says so before it creates anything
* The PowerShell window is interactive (not redirected, not a CI session), so the values can be shown once on the console. With `-MailCredentials`, the email works from any session
* If you use `-MailCredentials`, the email prerequisites below are met

### Run it

The first command only reads: it prints the plan, including the exact tenant policy change, and creates nothing.

```powershell
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <NOTIFY_EMAIL> -IssueTap -MailCredentials -PlanOnly
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <NOTIFY_EMAIL> -IssueTap -AllowTapPolicyChange -MailCredentials
```

What the script does, in order:

1. Reads the tenant's Temporary Access Pass policy and prints a plan. If the policy must change, it stops before creating anything unless you pass `-AllowTapPolicyChange`, and prints the exact change. These are tenant-level settings, each changed only when needed: enable the method if it is off (targeting only the persona group; inactive existing targets such as `all_users` are not switched on); add the persona group to `includeTargets` (existing targets are merged, never dropped); raise `maximumLifetimeInMinutes` to the requested lifetime (at most 43200, which is 30 days); and allow multi-use (`isUsableOnce = false`). A policy already enabled for all users, multi-use and long enough is left untouched and needs no consent. The original values are written to `.azure/<env>/entra-objects.json` and restored by `Remove-EntraObjects.ps1`, and therefore at teardown
2. Creates or updates the 11 persona users `tf.<short>@<tenant domain>` with their workbench app roles, and sets their contact address
3. Creates the security group `tf-demo-personas` holding the 11 personas (with the environment marker in its description, recorded in the manifest, removed at teardown)
4. Changes the tenant policy as planned (only with `-AllowTapPolicyChange`), then deletes each persona's existing pass and creates one multi-use pass per persona, valid for `-TapLifetimeDays` (default 30, capped at the policy maximum). A user created a moment ago may answer 404 for a short while (Graph replication); the script retries with a bounded backoff
5. Shows each pass once on the console, with its expiry. It writes directly to the console, not through a PowerShell stream, so a transcript or captured hook output never holds it. With `-MailCredentials`, it also emails the table (UPN, persona, roles, pass and expiry, plus the password of every user created or reset in the run) to the admin mailbox. The pass is never written to a log, an evidence file, the manifest or the azd environment; it goes to the DPAPI file only with `-IncludeSmokeClient`

These are accepted risks ([security posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled)): a pass is a multi-use credential valid for up to 30 days; the email holds all 11 in clear text until you delete it; the deployment principal holds wider, tenant-admin-level rights; and the tenant pass policy is changed for the duration of the demo.

Run `-IssueTap` again at any time to replace every pass (for example, when the 30 days run out or the mailbox may have been exposed). To issue a pass for one persona only, add `-OnlyPersonas <short>`. Without `-IssueTap`, the script creates passwords only, and each persona must register an MFA method.

### Emailing the credentials

Without `-MailCredentials`, the passwords and passes are only shown on the console. With it, the same values are also emailed in clear text to the admin mailbox: `-MailTo <other mailbox>`, or by default the `-NotifyEmail` address. This is an accepted demo risk (deviation O8, [security posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled)).

The script sends one message (environment, workbench URL from `SERVICE_WORKBENCH_URI`, a table of UPN, persona, app roles, password and pass with its expiry, and the sign-in steps below) through the estate's Communication Services Email resource (`ACS_ENDPOINT`, `ACS_SENDER_ADDRESS` from the azd environment), using the deployer's (or your) Entra token. It then polls the send until it reads `Succeeded` or `Failed`, and prints the status. If the send fails, the script says so and exits with code 1; the values printed on the console are your fallback, so copy them first. With redirected output, run again with `-ResetPasswords -IssueTap -MailCredentials`.

Email prerequisites:

* The recipient mailbox exists. A sandbox tenant may have no Exchange licence, so check that the `NOTIFY_EMAIL` mailbox exists, or pass `-MailTo` with a real one
* The signed-in identity may send through the Communication Services resource (role `Communication and Email Service Owner` on it). A 401 or 403 names the role, and the script never grants one. In service-principal mode, the sender is the deployment principal; its subscription Owner role should be enough, but this is unconfirmed for this estate until the first send. If the send answers 403, use the console values, grant the role once as an Owner, and run again:

  ```powershell
  $acs = az resource list -g rg-cs22demo-demo-sdc --resource-type Microsoft.Communication/communicationServices --query "[0].id" -o tsv
  az role assignment create --assignee <deployer client id> --assignee-principal-type ServicePrincipal --role "Communication and Email Service Owner" --scope $acs
  ```

* Mail from the Azure-managed sender domain (`DoNotReply@<guid>.azurecomm.net`) may land in the junk folder
* Delete the message (and empty Deleted Items) once the passwords and passes are in your password manager

If you lose a password, issue a new one with `-ResetPasswords -OnlyPersonas <short>` (add `-MailCredentials` to email it; the message then holds only the users issued again). In service-principal mode, an app-only password reset also needs the deployment identity to have been created with `-EnablePasswordReset`; otherwise, run that one command with `DEMO_AUTH_MODE=Interactive`. A lost or expired pass needs no password reset: run `-IssueTap -OnlyPersonas <short>` again.

### Signing in with the pass

Do this once per persona, each time in a separate private browser window or browser profile. Nothing is registered or installed.

1. Open the workbench address from step 5 and sign in as `tf.<short>@<tenant domain>`: type the user name and select Next
2. When the page asks for a password or for verification, choose Use a Temporary Access Pass instead (under *Other ways to sign in* or *Sign-in options*) and enter the pass from the console or the email. The pass satisfies the tenant's MFA requirement; the password is not needed
3. The pass is multi-use until it expires (30 days by default), so the same pass signs the persona in again later, and at every step-up: each gate signature, stop and re-arm opens a fresh sign-in pop-up (`prompt=login` with a positive `max_age`), and the demo needs a sign-in no older than 300 seconds. You enter the pass once per sign-in. If the sign-in returns to the pass prompt after you entered it, the workbench is an old build that still sends `max_age=0`; run `azd deploy workbench`
4. Sign out

A sign-in with a password alone does not complete: the tenant asks for MFA, and registering a method is blocked (for example, with `AADSTS50079`). Only the pass satisfies MFA for these users. The users, and their passes, are removed at teardown. The list of personas is in the [README](../../README.md#the-eleven-personas).

The scenario runner can also type the user name and the pass itself, at every sign-in and step-up: `Run-Scenarios.ps1 -AutoSignIn` ([scenario runner](scenario-runner.md#unattended-sign-in--autosignin)). It reads the passes from the DPAPI file that `New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient` writes. Manual sign-in, as described above, is unchanged.

### Persona handoff

The person who runs `azd up` is often not the person who presents. Hand the personas over like this:

1. Run `New-EntraUsers.ps1 -IssueTap` in the service-principal window with the presenter present, or with the presenter's password manager open. Each password and each pass is printed once on the console (not through a PowerShell stream, so a transcript or captured hook output never holds it). With redirected output or a CI variable, nothing is printed at all; run again interactively with `-IssueTap` (and `-ResetPasswords` for a password). Add `-MailCredentials` to also email the list (UPN, persona, roles, password, pass and expiry, sign-in steps) to the admin mailbox (`-MailTo`, default `-NotifyEmail`): `pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <NOTIFY_EMAIL> -IssueTap -AllowTapPolicyChange -MailCredentials`. The email works even from a redirected session, and the values then sit in that mailbox in clear text until the message is deleted (accepted risks O8 and O9, [security posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled))
2. The demo never stores the passwords and passes: not in Key Vault, the repository, the azd environment or a log (the emailed copy of step 1 is the accepted exception). The only other exception is the optional DPAPI file: with `-IncludeSmokeClient`, they are also written to the operator-only, DPAPI-protected file `%LOCALAPPDATA%\cs22-demo\<env>\demo-users.clixml` (passwords as `tf.<short>@...`, passes as `tap:<upn>`, their expiry as `tapexp:<upn>`), readable only by the same Windows account on the same machine and removed by `Remove-EntraObjects.ps1`. The scenario runner's `-AutoSignIn` reads the passes from that file to sign the personas in unattended (deviation O10; [scenario runner, unattended sign-in](scenario-runner.md#unattended-sign-in--autosignin)). The command to refresh the file is `pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <mailbox> -IssueTap -IncludeSmokeClient [-MailCredentials]`. `-IssueTap` replaces every existing pass of the personas it covers, so the old passes, including those in an earlier email, stop working. Leave `-IncludeSmokeClient` off unless you need it
3. The presenter keeps the 11 passes in their password manager and notes which persona is which, in their own notes, not in the repository
4. Confirm the handoff by signing in once per persona on the workbench with the pass, then disable the accounts until the demonstration (step 10)
5. Replace a lost or expired pass with `-IssueTap -OnlyPersonas <short>`; issue a lost password again with `-ResetPasswords -OnlyPersonas <short>`

No Conditional Access MFA exclusion is needed or requested: the pass satisfies the tenant's MFA policies as they are. The scripted password flow (`-SigningMethod ropc-optin -IHaveACaExclusion`, deviation 12) still needs an exclusion that does not exist, so it stays an inactive option. The scenario runner's default is an interactive sign-in per persona in a visible browser, using the pass ([scenario runner](scenario-runner.md)).

To show segregation of duties live (G4 signed by the same person, or G3 by the G2 signer), grant and then revoke an extra role:

```powershell
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <addr> -GrantExtraRole examiner:SecondApprover
pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName demo -NotifyEmail <addr> -RevokeExtraRole examiner:SecondApprover
```

## Step 7: Seed through the ops-runner

The seed, reset and directory sync run in the `ops-runner` job inside the virtual network, started from this machine by `Invoke-OpsRunner`. Never try to reach SQL or Blob directly.

```powershell
pwsh -File Demo/scripts/seed/Seed-Demo.ps1 -EnvironmentName demo -PlanOnly
pwsh -File Demo/scripts/seed/Seed-Demo.ps1 -EnvironmentName demo            # skip when DEMO_SEED_ON_DEPLOY already ran it today
pwsh -File Demo/scripts/seed/Sync-UserDirectory.ps1 -EnvironmentName demo   # needs the users of step 6
```

The seed loads the reference data, the baseline sanctions lists, the credit references of the run, and 45 document packs with dates relative to the run date. `Sync-UserDirectory.ps1` writes the 11 users' object IDs, UPNs and contact address into the user directory, which the notices need (`Seed-Demo.ps1 -SyncUsers` does both in one run). Run the seed again for a new run date; the packs are deterministic for a given date, so the layout cache keeps hitting. The EICAR test file of scenario INT-1 is left out unless you add `-IncludeEicar`. Each run writes a status-and-counts record under `Demo/.azure/<env>/`.

## Step 8: Smoke-check one presentation

Sign in as `tf.tradeops@<domain>`, open `#/intake`, enter the scenario pack `HP-1`, register it, and confirm that the case reaches `EXTRACTED` and then waits for the examiner. That single path proves the malware scan, Document Intelligence, the extraction agent, the tool call through API Management and the workflow. Then follow [demo-day.md](demo-day.md), or run the critical scenarios with the [scenario runner](scenario-runner.md).

## Step 9: Warm up before every demonstration

The demo runs warm during a demonstration window (deviation O1). Container Apps scale to zero, and the serverless database pauses after 60 minutes, so cold paths take minutes where warm paths take seconds. Measured warm, a registration reaches its first tool call in 33.5 seconds (the limit is 90). A first request after the database has auto-paused, without a warm-up, has not been tested, so never start a demonstration without this step.

```powershell
azd env set DEMO_WARM true
azd provision                      # minimum 1 replica for the six warm apps: docs-service, mcp-adapters and the four simulators
pwsh -File Demo/scripts/hooks/warm-up.ps1 -EnvironmentName demo
```

If the demonstration directly follows the first deployment, set `DEMO_WARM` to `true` in step 3, before `azd up`, and skip the extra provision here.

`warm-up.ps1` calls the apps' health routes cold and warm, starts the `ops-runner` job once with `sql-ping` (which resumes the database with a single query), and wakes `docs-service` last: its health route twice, then the ClamAV warm-up call. It prints and records the timings. From the operator machine, the ClamAV call answers 401, because the route needs a platform role; that is expected and reported as a note. A provision never re-arms a stopped agent. Run the warm-up again if more than an hour passes before the audience arrives, because SQL pauses again. After the demonstration, return to scale-to-zero:

```powershell
azd env set DEMO_WARM false
azd provision
```

The six warm replicas cost about USD 0.10 to 0.30 per hour on top of the idle rate, and SQL adds about USD 0.26 per hour while it is online ([cost-and-teardown §1c](../architecture/cost-and-teardown.md#1c-the-warm-demo-window)), so keep the window short. A teardown resets `DEMO_WARM` to `false` by itself.

## Step 10: Close the session

* Disable the persona accounts: `pwsh -File Demo/scripts/entra/Set-EntraUserState.ps1 -EnvironmentName demo -Disable` (use `-Enable` before the next demonstration)
* Decide whether to tear down now. The estate costs about USD 3.3 per day while idle. Tear down between demonstration sessions, and after 7 idle days at the latest ([teardown guide](teardown.md))

## Gate GS walking skeleton (reuse mode)

The walking skeleton (`Demo/scripts/skeleton/Run-Skeleton.ps1`, environment `skel`) tests the real templates and hooks with the extraction agent only. It is not part of a normal deployment, which uses the steps above. Use it to re-test a change to the templates or the hooks. It can keep its estate between runs (deviation O7); every switch is described in the [skeleton README](../../scripts/skeleton/README.md). Each command below writes to Azure behind the harness's own gates, and `-AssumeApproved` needs a recorded user approval as `-ApprovalRef`.

```powershell
# (a) fresh run that KEEPS the estate (provisioned warm from the start; no teardown at the end)
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -EnvironmentName skel -AssumeApproved -ApprovalRef <ref> -ReuseEstate
# (b) targeted re-run on the kept estate: the named checks, or without -Checks every check whose latest result is not pass
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -EnvironmentName skel -AssumeApproved -ApprovalRef <ref> -ReuseEstate -Checks GS-02,GS-04
# (c) final run: the remaining checks, then the teardown (GS-07) and the verdict
pwsh -NoProfile -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -EnvironmentName skel -AssumeApproved -ApprovalRef <ref> -ReuseEstate -Teardown
```

* The runner prints its plan first. It provisions again only when the hash of `infra/**` and the hooks has changed, deploys only the services whose sources changed, and runs again only what you named or what did not pass
* The verdict is the latest result of each check on the same estate; `Demo/scripts/skeleton/out/gate-gs-summary.md` says which run produced which result. A reuse run without `-Teardown` exits 0, with GS-07 "pending by design"
* `-AdoptInfraHash` skips a new provision after a hook change that does not alter what a provision writes (log reading, retries). Use it only after reading the diff
* A kept warm estate costs about USD 0.25 to 0.75 per hour. Run (c) as soon as the checks pass; `-Phase Cleanup` is the safety net after an aborted run
* After the final teardown, only `rg-tfdemo-policyprobe` and the deployment service principal remain, plus the resource-group budget if `postdown` could not delete it ([teardown guide, step 2](teardown.md#step-2-verify))
