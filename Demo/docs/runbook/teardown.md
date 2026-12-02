---
title: Teardown guide
description: Step-by-step removal of the demo estate, its Entra objects and the deployment identity, with the verification checklist
author: demo team
ms.date: 2026-12-02
ms.topic: how-to
---

Run a real teardown only when you decide to. The estate costs about USD 3.3 per day while idle, API Management Developer cannot be paused, and a new deployment waits again for the slow API Management creation. Tear down between demonstration sessions, and after 7 days without a demonstration at the latest, or record why you did not.

The reference checklist, with the proven deletion order and the reasons behind it, is in [cost and teardown §6](../architecture/cost-and-teardown.md#6-teardown). This guide is the operator procedure.

## Before you start

* Sign in as the same deployment identity that deployed: the MFA operator, or `DEMO_AUTH_MODE=Spn` with the certificate service principal. An interactive teardown needs you at the keyboard for MFA, because `sys.mfa-delete` applies to user sign-ins
* If you issued Temporary Access Passes and let the script change the tenant pass policy, use `DEMO_AUTH_MODE=Spn`: only the deployer holds the permission that restores the policy (see [Tenant pass policy](#tenant-pass-policy))
* If a demonstration is over, disable the persona accounts: `Set-EntraUserState.ps1 -EnvironmentName demo -Disable`
* Keep the gitignored `Demo/.azure/<env>/` folder. It holds the recorded Entra object IDs and the teardown snapshot that the scripts need
* Allow 30 to 75 minutes. Deleting the Container Apps environment alone takes about 26 minutes

## Step 1: Remove the estate

```powershell
azd down --force --purge
```

The hooks around it do the work that ARM cannot:

1. `predown` checks the principal, subscription and resource group, and saves the names that `postdown` needs after the group is gone. It then deletes every demo Foundry agent (all versions) in every project before the account is purged, and writes `.azure/<env>/agents-deleted.json`. Foundry removes each agent's Entra agent identity with it. A failure here is a warning, not a stop (`-SkipAgentDelete` skips this step)
2. `azd down --force --purge` deletes the resource group and purges the soft-deleted Cognitive Services account
3. `postdown`:
   * Makes sure the resource group and the Container Apps infrastructure group are gone. While a delegated subnet still has a service association link, it retries the group delete every 60 seconds for up to 45 minutes
   * Purges what soft delete keeps, including the salted Foundry account `aif-cs22demo-<env>-<salt>`
   * Removes the Entra objects by recorded object ID and deletes them permanently from `deletedItems`
   * Resets the azd values: clears `FOUNDRY_NAME_SALT`, sets `DEMO_WARM` back to `false` and `APIM_POLICY_MODE` back to `bootstrap`
   * Deletes the resource-group budget (item 15) and runs `verify-teardown`

The unlocked immutability policy on the `evidence` container does not block the delete, so it needs no action.

If `azd down` stops part-way, run the pieces on their own, and repeat them until they succeed; they are idempotent:

```powershell
pwsh -File Demo/scripts/hooks/postdown.ps1 -EnvironmentName demo
pwsh -File Demo/scripts/entra/Remove-EntraObjects.ps1 -EnvironmentName demo -WhatIf
pwsh -File Demo/scripts/entra/Remove-EntraObjects.ps1 -EnvironmentName demo
```

`Remove-EntraObjects.ps1` works from the recorded object IDs, confirms each object's state and polls `deletedItems` until the permanent delete is visible. It ends with a read-back and exits non-zero if anything remains or cannot be read. If the manifest is lost, add `-UseMarkerDiscovery`.

### Tenant pass policy

If `New-EntraUsers.ps1 -IssueTap -AllowTapPolicyChange` changed the tenant's Temporary Access Pass policy, `Remove-EntraObjects.ps1` restores the recorded original values first, then deletes the persona group `tf-demo-personas`. `-WhatIf` shows the restore in its plan.

* It restores only the fields it changed: for example, it removes the persona group from `includeTargets` and disables the method if it enabled it. A value that someone else has changed since is left alone
* The restore needs the deployer's `Policy.ReadWrite.AuthenticationMethod` permission. Run the removal (and `azd down`, whose `postdown` calls it) with `DEMO_AUTH_MODE=Spn`, and before `Remove-DeploymentPrincipal.ps1`
* If the restore fails (for example, with a 403 in an interactive session), the removal fails, keeps the group, does not archive the manifest, and prints how to fix it: run it again as the service principal, or restore the policy by hand in the Entra admin center (Protection > Authentication methods > Temporary Access Pass) using the values in `.azure/<env>/entra-objects.json` (`tapPolicy.original`)
* Afterwards, check that the policy is back to its original state

## Step 2: Verify

```powershell
pwsh -File Demo/scripts/hooks/verify-teardown.ps1 -EnvironmentName demo
pwsh -File Demo/scripts/hooks/verify-teardown.ps1 -EnvironmentName demo -FailOnResidue
```

The script only reads. It writes `verify-teardown.json` with the result of every item and, for item 6b, the list `adminSteps`. Use `-FailOnResidue` when you want a non-zero exit code for any residue.

The resource-group budget is a separate resource that survives the group delete (item 15). `postdown` deletes it; if the report still lists it, check it and delete it by hand with an ARM DELETE (a 404 means it is already gone):

```powershell
$id = "/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/rg-cs22demo-demo-sdc/providers/Microsoft.Consumption/budgets/budget-cs22demo-demo"
az rest --method get    --url "https://management.azure.com$($id)?api-version=2023-05-01"   # 404 = absent
az rest --method delete --url "https://management.azure.com$($id)?api-version=2023-05-01"
```

## The checklist

The scripts handle every item; you confirm the result in the verification report. Item numbers match [cost and teardown §6](../architecture/cost-and-teardown.md#6-teardown).

| Item | What happens | Evidence |
| --- | --- | --- |
| 0 | Foundry agents: `predown` deletes every demo agent in every project before the account is purged | `agents-deleted.json` |
| 1 | API Management soft delete: `postdown` purges the service if `azd` did not | No entry in `az apim deletedservice list` |
| 2 | Log Analytics soft delete (kept 14 days, with the name held): purged | Workspace absent |
| 3 | Key Vault: purge protection is off, and `postdown` purges the vault. If a future policy forces purge protection, the vault and key remain for the retention period; record that exception | No soft-deleted vault |
| 4 | The `evidence` container with unlocked time-based immutability: nothing to do, the group delete succeeds | Storage account absent |
| 5 | Communication Services Email: the managed domain is unlinked, or the delete order handles it | Communication Services and the Email service absent |
| 6 | Entra objects: see the detail below the table | No tagged or recorded object, including in `deletedItems`; the pass policy back to its original values |
| 6b | Foundry agent identities left behind: see [the administrator step](#administrator-step-for-foundry-agent-id-residue) | `adminSteps` empty, or acknowledged |
| 7 | Orphaned role assignments of deleted identities (11 user-assigned and 6 project identities): listed and removed at subscription scope | None with an unknown principal type for demo principals |
| 8 | The probe resource group `rg-cs22probe-sdc`, left from the feasibility probes: must be absent | Group absent |
| 9 | Final assertions: no main resource group and no Container Apps infrastructure group; no soft-deleted Key Vault, Cognitive Services account or API Management service; no orphaned role assignment; no demo Entra object | The next day, Cost Management shows no running meter, including Private Link and Private DNS (cost data lags 8 to 24 hours) |
| 10 | Virtual network and delegated subnets, released in this order: the Container Apps and the `ops-runner` job, the environment (about 26 minutes), Log Analytics, the Function app, the Flex plan, the five private endpoints, the private DNS links and zones, then the network | Network absent; no subnet with a service association link |
| 11 | Private endpoints, NICs, private DNS zones and links: removed with the group. A zone delete right after its link delete fails, so leave the zones to the group delete | None listed; the Private Link meters read zero the next day |
| 12 | The Container Apps infrastructure group `rg-cs22demo-<env>-sdc-cae` and the three NSGs: removed by the platform and with the group | `az group exists` is false for both groups, and no `nsg-*-<env>` remains |
| 13 | The deployment service principal: see [Remove the deployment identity](#remove-the-deployment-identity) | No object with its tag, and no Owner assignment for it |
| 14 | The policy-check API Management in `rg-tfdemo-policyprobe`: kept between estates and removed only in the final cleanup ([step 3](#remove-the-policy-probe-api-management)) | Group absent; no soft-deleted `apim-tfdemo-pp-*` |
| 15 | The resource-group budget `budget-cs22demo-<env>`: it survives the group delete; `postdown` deletes it and `verify-teardown` checks it (see [step 2](#step-2-verify)) | No budget of that name |
| 16 | Subscription deployment records (`cs22demo-acr-<env>` and the azd records): metadata only, no cost, not deleted | Nothing to do |

Item 6 in detail:

* If this environment changed the tenant's Temporary Access Pass policy, the policy is first restored to its recorded original ([Tenant pass policy](#tenant-pass-policy))
* The recorded objects, including the persona group `tf-demo-personas`, are removed by recorded object ID, and the users, service principals and applications are deleted permanently from `deletedItems`. The persona users' passes and sign-in methods go with the users
* Delete the operator's DPAPI file under `%LOCALAPPDATA%\cs22-demo\<env>\` if it exists. It exists only if you used the optional smoke client, and then it also holds the passes, as `tap:<upn>`
* If you sent the credentials email, delete it from the admin mailbox, including Deleted Items

## Administrator step for Foundry Agent ID residue

Foundry creates Entra Agent ID objects: an `agentIdentityBlueprint` application and principal per project, and an `agentIdentity` per agent version, named `aif-cs22demo-<env>-...`. Deleting the agents first makes Foundry remove the per-agent objects itself, so leftovers usually come from an interrupted run.

The deployment service principal gets 403 on these objects and is deliberately not given more rights (deviation 14). `verify-teardown` finds them read-only, reports each as a warning with its object ID and app ID, and prints the exact steps. A Global Administrator or Agent ID Administrator then:

1. Deletes each blueprint, blueprint principal and agent identity in the Entra admin center (Agent ID), or with `az rest --method DELETE` on the object, as `adminSteps` prints it. Confirm the route in the portal if Graph refuses
2. Purges each from `deletedItems`
3. Runs `verify-teardown.ps1` again, which should then show an empty `adminSteps`, or acknowledges what remains

Residue is information, not a failed teardown.

## Step 3: Final cleanup of the demo (last)

Do this only after the last teardown of the demo, never between sessions or between estates: both pieces are meant to outlive an estate.

### Remove the policy-probe API Management

The Consumption-tier API Management `apim-tfdemo-pp-*` in `rg-tfdemo-policyprobe` checks that the generated MCP policies compile before a provision (deviation O5, [security posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled)). It costs next to nothing while idle, and `azd down` never touches it. Remove it while the deployment identity still exists:

```powershell
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <SUBSCRIPTION_ID> -RemoveProbe
az group exists --name rg-tfdemo-policyprobe                         # false
az apim deletedservice list --query "[?starts_with(name,'apim-tfdemo-pp-')].name" -o tsv   # empty
```

The script deletes the group only if it carries the tag `purpose=policy-probe`, then purges the soft-deleted service, so the name is free for a later instance.

### Remove the deployment identity

Do this last: recreating it needs a Global Administrator.

```powershell
pwsh -File Demo/scripts/identity/Remove-DeploymentPrincipal.ps1 -EnvironmentName skel -Confirm:$false   # the deployer principal of this repository is tf-demo-deployer-skel (its manifest is Demo/.azure/skel/), reused for demo
azd auth logout
```

The script refuses to run while `rg-cs22demo-<env>-sdc` still exists (unless you pass `-Force`). It removes:

* The subscription Owner assignment and any directory role
* The service principal and the app registration (soft delete, then permanent delete)
* The certificate in `Cert:\CurrentUser\My` and the PEM file under `%LOCALAPPDATA%\cs22-demo\deployer\` (`-KeepLocalCertificate` keeps the local certificate)
* The `az` account entry

It then archives the manifest. The demo teardown never removes this identity, because it carries a separate tag (`cs22-demo-deployer:<env>`). Evidence: no object with that tag and no Owner assignment for it.

## Step 4: Clean the operator machine

* Delete `Demo/tests/e2e/out/` if you ran the scenario runner (it holds only statuses and identifiers, and is gitignored)
* The runner deletes its per-persona browser profiles under `%LOCALAPPDATA%\cs22-demo\<env>\` at the end of a run; confirm the folder is gone
* Sign out of `az` and `azd` if you used the service principal
