#requires -Version 7.0
<#
.SYNOPSIS
    Standalone removal of every Entra object the CS22 demo created, by recorded object ID. Also called by the postdown hook.
.DESCRIPTION
    Reads `.azure/<env>/entra-objects.json`, restores the tenant Temporary Access Pass policy when this environment changed it (before anything else, because the policy names the persona group), deletes app role
    assignments, users, the persona group `tf-demo-personas`, service principals and app registrations, then deletes users, service principals and apps permanently from `deletedItems`
    (so identifier URIs and UPNs can be reused), removes the operator's DPAPI password file and archives the manifest as `entra-objects.removed.json`. Idempotent; safe to run
    when `azd down` failed part-way. It never matches by display name or UPN prefix. Objects carrying the marker `cs22-demo:<env>` that are NOT in the manifest are removed only
    with -UseMarkerDiscovery (use it when the manifest was lost).
    Deletes need MFA (`sys.mfa-delete`) for a USER: run it in the operator's interactive session, or with DEMO_AUTH_MODE=Spn as the certificate service principal (the policies exempt service principals; no MFA).
.EXAMPLE
    ./Remove-EntraObjects.ps1 -EnvironmentName dev -WhatIf
    ./Remove-EntraObjects.ps1 -EnvironmentName dev -Confirm:$false
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [switch]$UseMarkerDiscovery,
    [switch]$KeepCredentialFile
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraApps.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraRemoval.ps1')

$null = Assert-EnvironmentName $EnvironmentName
$null = Connect-DemoContext
$plan = Remove-DemoEntraObjects -Environment $EnvironmentName -UseMarkerDiscovery:$UseMarkerDiscovery -DryRun
Write-Host "Entra objects to remove for '$EnvironmentName' ($(@($plan.items).Count)):" -ForegroundColor White
foreach ($i in $plan.items) { Write-Host ("  {0,-18} {1}  {2}  [{3}]" -f $i.kind, $i.id, $i.displayName, $i.source) }
if ($plan.tapPolicy -and $plan.tapPolicy.status -eq 'planned') { Write-Host "  tenant policy      $($plan.tapPolicy.detail)" -ForegroundColor Yellow }
if (-not $PSCmdlet.ShouldProcess("$(@($plan.items).Count) Entra object(s) of environment $EnvironmentName", 'Delete by recorded object ID and delete permanently')) { return }
$report = Remove-DemoEntraObjects -Environment $EnvironmentName -UseMarkerDiscovery:$UseMarkerDiscovery -KeepCredentialFile:$KeepCredentialFile
Write-Step "Removed $($report.removed), already in deletedItems $($report.softDeleted), confirmed absent $($report.absent), failed $($report.failed), permanently deleted $($report.hardDeleted), residue $(@($report.residue).Count); credential file removed: $($report.credentialFileRemoved); manifest archived: $($report.manifestArchived); TAP policy: $($report.tapPolicy.status)."
# DEV-035: Foundry-created Entra Agent ID objects are not in the manifest and the deployer cannot delete them (no Agent ID Graph permission, by design): DISCOVER and REPORT them with exact IDs.
try {
    $agentIds = Get-FoundryAgentIdentityObjects -Environment $EnvironmentName -AccountNames @($env:FOUNDRY_ACCOUNT_NAME)
    if (@($agentIds.items).Count) { foreach ($l in (Format-FoundryAgentIdentityAdminSteps -Items @($agentIds.items))) { Write-Warn $l } }
    elseif (@($agentIds.errors).Count) { Write-Warn "Foundry Agent ID objects could not be read, so they are not proven absent: $(@($agentIds.errors) -join ' | ')" }
    else { Write-Step 'No Foundry-created Entra Agent ID object of this environment is left.' }
    $report.agentIdentityResidue = @($agentIds.items)
}
catch { Write-Warn "Foundry Agent ID discovery failed: $(Hide-Secrets $_.Exception.Message)" }
if ($report.failed -gt 0 -or -not $report.ok) { throw "$($report.failed) Entra object(s) could not be removed or permanently deleted and $(@($report.residue).Count) residue item(s) remain (live or in deletedItems). The manifest was NOT archived. Fix the cause and run this script again (it is idempotent)." }
return $report
