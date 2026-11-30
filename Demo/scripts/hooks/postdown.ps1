#requires -Version 7.0
<#
.SYNOPSIS
    azd `postdown` hook: finish the teardown after `azd down --force --purge`.
.DESCRIPTION
    Runs in the operator's interactive MFA session (deletes by a USER need MFA, `sys.mfa-delete`; a service principal, DEMO_AUTH_MODE=Spn, is exempt). In this order:
      0. Delete the resource-group-scope budget `budget-cs22demo-<env>` BY ITS ARM ID (DEV-092: a Microsoft.Consumption/budgets resource survives the delete of its group; predown records the id in the snapshot).
      1. If the resource group still exists (azd down failed part-way or a delegated subnet lingers): delete it again, explicitly removing the Function app and the Container Apps
         environment when a delegated subnet or service association link is the holder, unlinking an ACS Email domain if that is the blocker, retrying every 60 s for up to 45 minutes
         (the environment delete alone took 25.7 minutes in G0), then naming the holder. Private DNS zones are never deleted straight after their link (G0 D25).
      2. Purge soft-deleted API Management (`az apim deletedservice purge`), Key Vault and Cognitive Services; report a soft-deleted Log Analytics workspace (unique <tok> suffix).
      3. Remove the Entra objects BY RECORDED OBJECT ID (and delete them permanently from deletedItems), delete the operator's DPAPI password file, archive the manifest
         (the same removal as the standalone Demo/scripts/entra/Remove-EntraObjects.ps1, which also works when azd down failed).
      4. Reset the azd values: APIM_KILLSWITCH_READY=false, APIM_POLICY_MODE=bootstrap, OPS_RUNNER_EXISTS=false, CLAMAV_IMAGE_DIGEST empty, FOUNDRY_NAME_SALT empty (DEV-062: the next estate gets a new Foundry account name),
         DEMO_WARM=false (DEV-071: the demo-window setting is not carried into the next estate).
      5. Run verify-teardown.ps1 (the twelve-item checklist) and fail if anything is left.
    The names come from `.azure/<env>/teardown-snapshot.json` written by `predown`; without it the demo's own name prefixes are used.
.PARAMETER SkipEntra
    Leave the Entra objects (for example to keep the app registrations for a quick re-deploy). Default is to remove them (S7).
#>
[CmdletBinding()]
param([string]$EnvironmentName, [switch]$SkipEntra, [int]$RetryWindowMinutes = 45, [switch]$PlanOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/Teardown.ps1')

$h = Initialize-Hook -Hook 'postdown' -Environment $EnvironmentName
$envName = $h.Environment; $rg = $h.ResourceGroup
$snap = Read-TeardownSnapshot -Environment $envName
Write-HookPlan -Hook 'postdown' -Reads @($(if ($snap) { "teardown snapshot of $($snap.capturedUtc)" } else { 'no teardown snapshot: using the demo name prefixes' }), "resource group $rg") -Items @(
    "make sure resource group $rg (and its Container Apps infrastructure group) is gone; retry the delete up to $RetryWindowMinutes minutes if a delegated subnet lingers",
    "delete the resource-group budget $(Get-DemoBudgetName -Environment $envName) by its ARM id (it survives the group delete)",
    'purge soft-deleted API Management, Key Vault and Cognitive Services; report Log Analytics',
    $(if ($SkipEntra) { 'leave the Entra objects (-SkipEntra)' } else { "delete the Entra objects of $(Get-DemoMarker $envName) by recorded object ID, permanently; delete the operator DPAPI file" }),
    'reset APIM_KILLSWITCH_READY, APIM_POLICY_MODE, OPS_RUNNER_EXISTS, CLAMAV_IMAGE_DIGEST, FOUNDRY_NAME_SALT (the next estate gets a new Foundry account name) and DEMO_WARM (back to false) in the azd environment',
    'run verify-teardown (twelve-item checklist)'
)
if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }

# 0. the budget: a resource-group-scope Microsoft.Consumption/budgets resource outlives the group delete (DEV-092), so it is deleted by the id predown recorded (or the deterministic id) whether or not the group is still there
foreach ($row in (Remove-DemoBudgets -Environment $envName -ResourceGroup $rg -Snapshot $snap)) {
    Write-Step "budget $($row.name): $($row.status)"
    if ($row.status -like 'failed*') { Write-Warn "The budget $($row.id) could not be deleted ($($row.status)). Delete it by id (ARM DELETE <id>?api-version=$($script:BudgetApiVersion)) or re-run postdown; verify-teardown reports it." }
}

# 1. the group
$g = Remove-GroupWithRetry -ResourceGroup $rg -Snapshot $snap -WindowMinutes $RetryWindowMinutes
Write-Step "Resource group $rg : $($g.Status) after $($g.Attempts) delete attempt(s)."
foreach ($b in $g.Blockers) { Write-Warn $b }
if ($g.Status -eq 'timeout') { throw "Resource group $rg is still there after $RetryWindowMinutes minutes. Remaining: $($g.Holders -join ', '). Fix the holder and re-run postdown (it is idempotent)." }
$infra = if ($snap) { [string](Get-Prop $snap 'infrastructureGroup' '') } else { '' }
if (-not $infra) { $infra = Get-EnvValue -Name 'CAE_INFRASTRUCTURE_RG' -Default "$rg-cae" }
if ($infra -and (Get-DemoResourceGroupExists -Name $infra)) {
    $gone = Wait-Until -What "Container Apps infrastructure group $infra" -TimeoutSeconds 600 -IntervalSeconds 30 -Condition { -not (Get-DemoResourceGroupExists -Name $infra) }
    if (-not $gone) { Write-Warn "The Container Apps infrastructure group $infra still exists; the platform removes it with the environment. verify-teardown will report it." }
}

# 2. soft-deleted items
foreach ($row in (Invoke-SoftDeletePurge -Environment $envName -Snapshot $snap)) { Write-Step "purge $($row.item) $($row.name): $($row.status)" }

# 3. Entra
if (-not $SkipEntra) {
    $rep = Remove-DemoEntraObjects -Environment $envName
    Write-Step "Entra: removed $($rep.removed), absent $($rep.absent), failed $($rep.failed), permanently deleted $($rep.hardDeleted); DPAPI file removed: $($rep.credentialFileRemoved)."
    if ($rep.failed -gt 0) { throw "$($rep.failed) Entra object(s) could not be removed. Run Demo/scripts/entra/Remove-EntraObjects.ps1 -EnvironmentName $envName after fixing the cause." }
}

# 4. azd values
# DEV-062: FOUNDRY_NAME_SALT is cleared after a full teardown (the group is gone, or this point is not reached), so the next estate gets a new Foundry account name and custom subdomain (preprovision generates a new salt)
foreach ($kv in @(@('APIM_KILLSWITCH_READY', 'false'), @('APIM_POLICY_MODE', 'bootstrap'), @('OPS_RUNNER_EXISTS', 'false'), @('CLAMAV_IMAGE_DIGEST', ''), @('FOUNDRY_NAME_SALT', ''), @('DEMO_WARM', 'false'))) {
    Set-AzdEnvValue -Name $kv[0] -Value $kv[1] -Environment $envName
}
Write-Step 'azd values reset (ENTRA_* are left: the next preprovision rewrites them; FOUNDRY_NAME_SALT is cleared: the next estate gets a new Foundry account name; DEMO_WARM is back to its default false: a demo window sets it again, DEV-071).'

# 5. verification
& (Join-Path $PSScriptRoot 'verify-teardown.ps1') -EnvironmentName $envName -Expect Gone -FailOnResidue
Write-Step 'postdown done.'
