#requires -Version 7.0
<#
.SYNOPSIS  PR-01 tenant and subscription context (Details section 12). Read-only.
.DESCRIPTION
    Phase Check: explicit tenant sign-in guard, subscription match, operator identity, heuristic check of Entra and Azure rights.
    Phase Final: re-writes the result after the provisioning stage has actually created apps, a user and role assignments (the real proof).
.EXAMPLE
    ./Probe-PR01-Context.ps1 -NotifyEmail operator@example.com
#>
[CmdletBinding()]
param(
    [string]$NotifyEmail = 'not-set@example.invalid',
    [string]$TenantId,
    [ValidateSet('Check', 'Final')][string]$Phase = 'Check'
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')
. (Join-Path $PSScriptRoot '../lib/ProbeEntra.ps1')

Initialize-ProbeOut
$acct = Connect-ProbeContext -TenantId $TenantId
$null = Initialize-ProbeRun -NotifyEmail $NotifyEmail
$op = Get-ProbeOperator
Set-StateValue -Path 'operator' -Value $op

$ev = @{
    tenantId = $acct.tenantId; tenantMatchesPlannedId = ($acct.tenantId -eq $script:Const.PlanTenantId); tenantDomain = $script:Const.TenantDomain
    subscriptionId = $acct.id; subscriptionName = $acct.name; operatorUpn = $op.upn; operatorObjectId = $op.oid
    azVersion = (Invoke-Az -ArgList @('version', '-o', 'json')).'azure-cli'
}
$rights = Test-EntraRights
foreach ($k in $rights.Keys) { $ev[$k] = $rights[$k] }

if ($Phase -eq 'Final') {
    $ev.createdApps = [bool](Get-StateValue 'entra.toolsAppId')
    $ev.createdProbeUser = [bool](Get-StateValue 'entra.probeUserOid')
    $manifest = Get-Manifest
    $ev.manifestEntraObjects = @($manifest.entra).Count
    $ev.audiences = @{ tools = Get-StateValue 'entra.toolsAudience'; platform = Get-StateValue 'entra.platformAudience'; workbench = Get-StateValue 'entra.workbenchAudience' }
    $ev.usedTenantQualifiedAudience = Get-StateValue 'entra.usedTenantQualifiedAudience'
    if ($ev.createdApps -and $ev.createdProbeUser) {
        $v = if ($ev.usedTenantQualifiedAudience) { 'Operator created apps, users and app-role grants. NOTE: the tenant rejected plain api://<name> identifier URIs, so tenant-qualified audiences are in use; P03/P08/P10 must use the recorded audiences.' } else { 'Operator created apps with the planned identifier URIs, a user, and app-role grants.' }
        $null = Write-ProbeResult -Id 'PR-01' -Status pass -Verdict $v -Evidence $ev
    }
    else { $null = Write-ProbeResult -Id 'PR-01' -Status fail -Verdict 'The provisioning stage did not complete the Entra object creation.' -Evidence $ev -OnFailure 'Stop; ask the user for an operator with the needed Entra rights (Details section 12).' }
    return
}

$heuristic = $ev.canCreateAppRegistrations -and $ev.canCreateUsers -and $ev.canAssignAppRoles
if ($acct.tenantId.StartsWith($script:Const.TenantPrefix) -and $acct.id -eq $script:Const.SubscriptionId) {
    if ($heuristic -and $ev.canCreateRoleAssignments) {
        $null = Write-ProbeResult -Id 'PR-01' -Status info -Verdict 'Context correct and rights look sufficient (heuristic). Final proof comes from the provisioning stage.' -Evidence $ev
    }
    else {
        $null = Write-ProbeResult -Id 'PR-01' -Status pending -Verdict 'Context correct; Entra or Azure rights could not be confirmed from directory-role membership (PIM-eligible roles are invisible here). The provisioning stage is the real test; if it fails, ask the user for an operator with the needed Entra rights.' -Evidence $ev
    }
}
