---
title: Teardown guide
description: Step-by-step removal of the demo estate, its Entra objects and the deployment identity, with the verification checklist
author: demo team
ms.date: 2026-11-24
ms.topic: how-to
---

Run a real teardown only when you decide to. The estate costs about USD 3.3 per day while idle, API Management Developer cannot be paused, and a redeploy pays the slow API Management create again. Tear down between demo sessions and after 7 days with no demonstration, or record why you did not.

The authoritative checklist, with the deletion order proven in the Gate G0 re-run and the walking-skeleton attempts, is [Demo/docs/architecture/cost-and-teardown.md](../architecture/cost-and-teardown.md#6-teardown). This guide is the operator procedure and links back to it for the reasoning.

## Before you start

* Sign in as the same deployment identity that deployed (the MFA operator, or `DEMO_AUTH_MODE=Spn` with the certificate service principal). Interactive teardown needs you at the keyboard for MFA, because `sys.mfa-delete` applies to user sign-ins. **If you issued Temporary Access Passes and let the script change the tenant TAP policy, use `DEMO_AUTH_MODE=Spn`:** only the deployer holds the permission that restores the policy
* Disable the persona accounts if a demonstration is over: `Set-EntraUserState.ps1 -EnvironmentName demo -Disable`
* Keep the gitignored `Demo/.azure/<env>/` folder. It holds the recorded Entra object IDs and the teardown snapshot that the scripts need
* Allow 30 to 75 minutes. The Container Apps environment delete alone took about 26 minutes in the skeleton rehearsal

## Step 1: Remove the estate

```powershell
azd down --force --purge
```

The hooks around it do the work that ARM cannot:

1. `predown` checks the principal, subscription and resource group, snapshots the names that `postdown` needs after the group is gone, and deletes every demo Foundry agent (all versions) in every project before the account is purged, writing `.azure/<env>/agents-deleted.json`. Foundry removes each agent's Entra agent identity with it. A failure there is a warning, not a stop (`-SkipAgentDelete` skips it)
2. `azd down --force --purge` deletes the resource group and purges the soft-deleted Cognitive Services account
3. `postdown` makes sure the group and the Container Apps infrastructure group are gone (it retries the group delete every 60 seconds for up to 45 minutes while a delegated subnet still has a service association link), purges what soft delete holds (including the salted Foundry account `aif-cs22demo-<env>-<salt>`), removes the Entra objects by recorded object ID and permanently deletes them from `deletedItems`, resets the azd flags (`FOUNDRY_NAME_SALT` cleared, `DEMO_WARM` back to `false`, `APIM_POLICY_MODE` back to `bootstrap`), deletes the resource-group budget (item 15) and runs `verify-teardown`

Nothing in the evidence container's unlocked immutability policy blocks the delete (proven in the rehearsal), so nothing needs to be done for it.

If `azd down` stops part-way, run the pieces on their own and re-run them until they succeed; they are idempotent:

```powershell
pwsh -File Demo/scripts/hooks/postdown.ps1 -EnvironmentName demo
pwsh -File Demo/scripts/entra/Remove-EntraObjects.ps1 -EnvironmentName demo -WhatIf
pwsh -File Demo/scripts/entra/Remove-EntraObjects.ps1 -EnvironmentName demo
```

`Remove-EntraObjects.ps1` works by recorded object IDs, confirms each object's state and polls `deletedItems` until the permanent delete is visible. It ends with a read-back and exits non-zero if anything remains or cannot be read. If the manifest is lost, add `-UseMarkerDiscovery`.

**Tenant TAP policy.** If `New-EntraUsers.ps1 -IssueTap -AllowTapPolicyChange` changed the tenant Temporary Access Pass policy, `Remove-EntraObjects.ps1` **restores the recorded original values first** (and only the fields it changed: the persona group is taken out of `includeTargets`, a method it enabled is disabled again, and so on; a value somebody else changed since is left alone), then deletes the persona group `tf-demo-personas`. `-WhatIf` prints the restore in its plan. The restore needs the deployer's `Policy.ReadWrite.AuthenticationMethod` permission, so run the removal (and `azd down`, whose `postdown` calls it) with `DEMO_AUTH_MODE=Spn` **before** `Remove-DeploymentPrincipal.ps1`. If the restore fails (for example 403 from an interactive session), the removal fails, keeps the group, does not archive the manifest and prints how to fix it: re-run it as the service principal, or restore the policy by hand in the Entra admin centre (Protection > Authentication methods > Temporary Access Pass) from the values in `.azure/<env>/entra-objects.json` (`tapPolicy.original`). Afterwards check that the policy is back to its original state.

## Step 2: Verify

```powershell
pwsh -File Demo/scripts/hooks/verify-teardown.ps1 -EnvironmentName demo
pwsh -File Demo/scripts/hooks/verify-teardown.ps1 -EnvironmentName demo -FailOnResidue
```

The script is read only. It writes `verify-teardown.json` with the result of every item and, for item 6b, the list `adminSteps`. Use `-FailOnResidue` when you want a non-zero exit for any residue.

The resource-group budget is a separate resource that survives the group delete (item 15). Until the `postdown` budget delete has run in a live teardown, check it and, if it is still there, delete it (an ARM DELETE; 404 means it is already gone):

```powershell
$id = "/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/rg-cs22demo-demo-sdc/providers/Microsoft.Consumption/budgets/budget-cs22demo-demo"
az rest --method get    --url "https://management.azure.com$($id)?api-version=2023-05-01"   # 404 = absent
az rest --method delete --url "https://management.azure.com$($id)?api-version=2023-05-01"
```

## The checklist

The scripts automate every item. You confirm the result in the verification report.

1. Item 0, Foundry agents: `predown` deleted every demo agent in every project before the account purge. Evidence: `agents-deleted.json`
2. Item 1, APIM soft delete: `postdown` purges the service if `azd` did not. Evidence: no entry in `az apim deletedservice list`
3. Item 2, Log Analytics soft delete (14 days, name held): purged. Evidence: workspace absent
4. Item 3, Key Vault purge protection is off, and `postdown` purges the vault. Evidence: no soft-deleted vault. If a future policy forces purge protection, the vault and key remain for the retention period; record that exception
5. Item 4, the `evidence` container with unlocked time-based immutability: nothing to do, the group delete succeeds. Evidence: storage account absent
6. Item 5, ACS Email: the managed domain is unlinked or handled by the delete order. Evidence: ACS and the Email service absent
7. Item 6, Entra objects: the tenant Temporary Access Pass policy first restored to its recorded original (when this environment changed it), then the recorded objects, including the persona group `tf-demo-personas`, removed by recorded object IDs and users, service principals and applications permanently deleted from `deletedItems`; the persona users' TAPs and methods go with the users. Delete the operator's DPAPI password file under `%LOCALAPPDATA%\cs22-demo\<env>\` if it exists (it exists only if you used the optional smoke client; it then also holds the TAPs as `tap:<upn>`). Evidence: zero tagged or recorded objects, including in `deletedItems`, and the TAP policy back to its original values. Also delete the credentials e-mail from the admin mailbox (including Deleted Items) if you sent one
8. Item 6b, Foundry Agent ID residue: see [the administrator step](#administrator-step-for-foundry-agent-id-residue)
9. Item 7, orphaned role assignments of deleted identities (11 user-assigned and 6 project identities): listed and removed at subscription scope. Evidence: none with an unknown principal type for demo principals
10. Item 8, the probe resource group `rg-cs22probe-sdc`: deleted at the end of each probe run. Evidence: group absent
11. Item 9, final assertions: no main resource group and no Container Apps infrastructure group, no soft-deleted Key Vault, Cognitive Services account or API Management service, no orphan role assignment, no demo Entra object. The next day, Cost Management shows zero running meters, including Private Link and Private DNS (cost data lags 8 to 24 hours)
12. Item 10, VNet and delegated subnets: the order that releases them is the Container Apps and the `ops-runner` job, then the environment (about 26 minutes), Log Analytics, the Function app, the Flex plan, the five private endpoints, the private DNS links and zones, then the VNet. Evidence: VNet absent, no subnet with a service association link
13. Item 11, private endpoints, NICs, private DNS zones and links: removed with the group. A zone delete straight after its link delete fails, so leave the zones to the group delete. Evidence: none listed, and the Private Link meters read zero the next day
14. Item 12, the Container Apps infrastructure group `rg-cs22demo-<env>-sdc-cae` and the three NSGs: removed by the platform and the group. Evidence: `az group exists` is false for both groups, and no `nsg-*-<env>` remains
15. Item 13, the deployment service principal: see [Remove the deployment identity](#remove-the-deployment-identity)
16. Item 14, the policy-probe API Management `rg-tfdemo-policyprobe`: kept between estates; removed only at the final cleanup ([step 3](#remove-the-policy-probe-api-management)). Evidence: group absent, no soft-deleted `apim-tfdemo-pp-*`
17. Item 15, the resource-group budget `budget-cs22demo-<env>`: it survives the group delete. `postdown` deletes it and `verify-teardown` checks it (fix DEV-092, first live run at the teardown); until that run has proven it, check it by hand in [step 2](#step-2-verify). Evidence: no budget of that name
18. Item 16, subscription deployment records (`cs22demo-acr-<env>` and the azd records): metadata only, no cost, not deleted. Nothing to do

## Administrator step for Foundry Agent ID residue

Foundry creates Entra Agent ID objects: an `agentIdentityBlueprint` application and principal per project and an `agentIdentity` per agent version, named `aif-cs22demo-<env>-...`. Deleting the agents first makes Foundry remove the per-agent objects itself, so the usual leftovers come from an interrupted run.

The deployment service principal gets 403 on these objects and is deliberately not granted more (deviation 14, a project decision). `verify-teardown` discovers them read only, reports each as a warning with its object ID and app ID, and prints the exact steps. A Global Administrator or Agent ID Administrator then:

1. Deletes each blueprint, blueprint principal and agent identity in the Entra admin center (Agent ID), or with `az rest --method DELETE` on the object as `adminSteps` prints it. Confirm the route in the portal if Graph refuses
2. Purges each from `deletedItems`
3. Re-runs `verify-teardown.ps1`, which should then show an empty `adminSteps`, or the administrator acknowledges the remainder

The walking-skeleton rehearsal left one blueprint application and principal from an earlier run for the user (architecture section 13, question 19). Residue is information, not a failed teardown.

## Step 3: Final cleanup of the demo (last)

Do this only after the last teardown of the demo, never between sessions or between estates: both pieces outlive an estate on purpose.

### Remove the policy-probe API Management

The Consumption API Management `apim-tfdemo-pp-*` in `rg-tfdemo-policyprobe` compiles the generated MCP policies before a provision ([deviations O5](../architecture/deviations.md#build-and-operations-deviations-new-rev-6-o1-to-o7)). It costs about nothing while idle, and `azd down` never touches it. Remove it while the deployment identity still exists:

```powershell
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <SUBSCRIPTION_ID> -RemoveProbe
az group exists --name rg-tfdemo-policyprobe                         # false
az apim deletedservice list --query "[?starts_with(name,'apim-tfdemo-pp-')].name" -o tsv   # empty
```

The script deletes the group only if it carries the tag `purpose=policy-probe`, then purges the soft-deleted service, so the name is free for a later probe.

### Remove the deployment identity

Do this last: you would have to bootstrap it again, which needs a Global Administrator.

```powershell
pwsh -File Demo/scripts/identity/Remove-DeploymentPrincipal.ps1 -EnvironmentName skel -Confirm:$false   # the deployer principal of this repository is tf-demo-deployer-skel (its manifest is Demo/.azure/skel/), reused for demo
azd auth logout
```

The script refuses while `rg-cs22demo-<env>-sdc` still exists (unless `-Force`). It removes the subscription Owner assignment, any directory role, the service principal and the app registration (soft, then permanent delete), the certificate in `Cert:\CurrentUser\My`, the PEM under `%LOCALAPPDATA%\cs22-demo\deployer\` and the `az` account entry, and archives the manifest. `-KeepLocalCertificate` keeps the local certificate. The demo teardown never removes this identity, because it carries a separate tag (`cs22-demo-deployer:<env>`). Evidence: no object with that tag and no Owner assignment for it.

## Step 4: Clean the operator machine

* Delete `Demo/tests/e2e/out/` if you ran the scenario runner (statuses and identifiers only, gitignored)
* The runner deletes its per-persona browser profiles under `%LOCALAPPDATA%\cs22-demo\<env>\` at the end of a run; confirm the folder is gone
* Sign out of `az` and `azd` if you used the service principal
