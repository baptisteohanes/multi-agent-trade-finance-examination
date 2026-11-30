#requires -Version 7.0
<#
.SYNOPSIS
    the implementation: creates or updates the CS22 demo app registrations in the sandbox tenant (idempotent) and publishes their IDs to the azd environment.
.DESCRIPTION
    Creates `tf-workbench-demo`, `tf-agent-tools-demo`, `tf-platform-demo` (and, only with -IncludeSmokeClient, the dormant `tf-demo-smoke`) with their roles, audiences and the
    optional `auth_time` claim; sets `appRoleAssignmentRequired = true` on the three service principals; marks every object `cs22-demo:<env>` and records every object ID in
    `.azure/<env>/entra-objects.json` before anything else happens to it. Needs the interactive MFA operator (Application Administrator or Global Administrator), or, with
    DEMO_AUTH_MODE=Spn, the certificate service principal `tf-demo-deployer-<env>` (Demo/scripts/identity; Application.ReadWrite.OwnedBy: it owns what it creates).
    No client secret is created and no Graph application permission is granted to any workload identity (review panel S F7).

    azd values written with -WriteAzdEnv (also done by the preprovision hook): ENTRA_WORKBENCH_CLIENT_ID, ENTRA_WORKBENCH_APP_ID_URI, ENTRA_PLATFORM_CLIENT_ID,
    ENTRA_PLATFORM_APP_ID_URI, ENTRA_TOOLS_CLIENT_ID (the client ID: the APIM named value tf-tools-audience, never the App ID URI), ENTRA_TOOLS_APP_ID_URI.
.PARAMETER PlanOnly
    Prints what would change and exits without a write (reads only).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [switch]$IncludeSmokeClient,
    [string]$WorkbenchUri,
    [switch]$WriteAzdEnv,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraApps.ps1')

$null = Assert-EnvironmentName $EnvironmentName
$acct = Connect-DemoContext
$op = Get-DemoOperator
Write-Step "$(if ($op.principalType -eq 'ServicePrincipal') { 'Deployment service principal' } else { 'Operator' }) $($op.upn) in tenant $($acct.tenantId), subscription $($acct.id)."

$names = @('tf-workbench-demo', 'tf-agent-tools-demo', 'tf-platform-demo') + $(if ($IncludeSmokeClient) { 'tf-demo-smoke (dormant)' } else { @() })
Write-Host "This will create or update (idempotent, marker $(Get-DemoMarker $EnvironmentName)): $($names -join ', ')." -ForegroundColor White
Write-Host '  roles: 11 persona (User) + 6 Tools.* (Application) + 7 Svc.* (Application); token version 2; appRoleAssignmentRequired = true; no client secret; no Graph application permission.' -ForegroundColor White
Write-Host "  manifest: $(Get-EntraManifestPath $EnvironmentName)" -ForegroundColor White
if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }

$apps = Initialize-DemoEntraApps -Environment $EnvironmentName -IncludeSmokeClient:$IncludeSmokeClient -WorkbenchUri $WorkbenchUri
$values = Get-DemoEntraEnvValues -Apps $apps
foreach ($k in $values.Keys) {
    if ($WriteAzdEnv) { Set-AzdEnvValue -Name $k -Value $values[$k] -Environment $EnvironmentName }
    Write-Host ("  {0} = {1}" -f $k, $values[$k])
}
Write-Step 'App registrations ready.'
return $apps
