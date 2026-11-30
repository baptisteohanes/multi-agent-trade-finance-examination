#requires -Version 7.0
<#
.SYNOPSIS
    End-of-demo removal of the deployment service principal `tf-demo-deployer-<env>`: its Azure role assignments, its directory role, the service principal and its app registration (also permanently from deletedItems), the local certificate and PEM.
.DESCRIPTION
    Run it LAST, as the interactive user (Global Administrator): after `azd down`, the postdown hook and the Entra removal have finished, because those runs use this identity. It refuses to run while the resource group
    rg-cs22demo-<env>-sdc still exists (use -Force to override: the teardown would then lose its identity).
    Order: Azure role assignments (every assignment of the principal at subscription scope or below, plus the recorded ones), directory role assignment, application and service principal (soft delete, then permanent
    delete from deletedItems so the name can be reused), the certificate in Cert:\CurrentUser\My and the PEM (overwritten with zeros, then deleted), the az account entry of the service principal, and the manifest
    (archived as deployer-principal.removed.manifest.json). Idempotent: an object that is already gone counts as removed. Graph permission grants and the Owner assignment disappear with the service principal; the
    role assignments are deleted FIRST so no orphaned "identity not found" assignment is left behind.
    Objects the deployer CREATED (the demo apps, SPs and users) are not touched here: they belong to Remove-EntraObjects.ps1 (run it BEFORE this script).
.EXAMPLE
    pwsh -File Demo/scripts/identity/Remove-DeploymentPrincipal.ps1 -EnvironmentName skel -WhatIf
    pwsh -File Demo/scripts/identity/Remove-DeploymentPrincipal.ps1 -EnvironmentName skel -Confirm:$false
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [switch]$Force,
    [switch]$KeepLocalCertificate
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../entra/lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/DeployerPrincipal.ps1')

$null = Assert-EnvironmentName $EnvironmentName
$prevMode = $env:DEMO_AUTH_MODE
$env:DEMO_AUTH_MODE = 'Interactive'   # the removal is the interactive administrator by definition
try {
    $acct = Connect-DemoContext
    $me = Get-DemoOperator
    $appName = Get-DeployerAppName $EnvironmentName; $marker = Get-DeployerMarker $EnvironmentName
    $subScope = "/subscriptions/$($script:DemoConst.SubscriptionId)"
    $manifest = Read-DeployerManifest -Environment $EnvironmentName
    $rg = Get-DemoResourceGroup -Environment $EnvironmentName
    if ((Get-DemoResourceGroupExists -Name $rg) -and -not $Force) { throw "ABORT: resource group $rg still exists. Run azd down, the postdown hook and Remove-EntraObjects.ps1 first: they use this identity. (-Force overrides.)" }

    # identify the objects: recorded IDs first, then name + marker (a foreign object of the same name is never touched)
    $appId = [string](Get-Prop $manifest.application 'objectId' ''); $clientId = [string](Get-Prop $manifest.application 'appId' '')
    $spId = [string](Get-Prop $manifest.servicePrincipal 'objectId' '')
    if (-not $appId) {
        $f = [uri]::EscapeDataString("displayName eq '$appName'")
        $hit = @((Invoke-Graph -Method GET -Path "/applications?`$filter=$f&`$select=id,appId,tags").value) | Where-Object { @(Get-Prop $_ 'tags' @()) -contains $marker } | Select-Object -First 1
        if ($hit) { $appId = [string]$hit.id; $clientId = [string]$hit.appId }
    }
    if (-not $spId -and $clientId) {
        $f = [uri]::EscapeDataString("appId eq '$clientId'")
        $s = @((Invoke-Graph -Method GET -Path "/servicePrincipals?`$filter=$f&`$select=id,tags").value) | Select-Object -First 1
        if ($s) { $spId = [string]$s.id }
    }
    $thumb = [string](Get-Prop $manifest.certificate 'thumbprint' ''); $pem = [string](Get-Prop $manifest.certificate 'pemPath' '')

    $assignments = [System.Collections.Generic.List[string]]::new()
    foreach ($ra in @($manifest.azureRoleAssignments)) { if ($ra -and (Get-Prop $ra 'id')) { $assignments.Add([string]$ra.id) } }
    if ($spId) {
        $pf = [uri]::EscapeDataString("principalId eq '$spId'")
        $list = Invoke-AzRest -Method GET -Url "https://management.azure.com$subScope/providers/Microsoft.Authorization/roleAssignments?`$filter=$pf&api-version=2022-04-01" -AllowFail
        if (-not (Test-AzFailed $list)) { foreach ($x in @(Get-Prop $list 'value' @())) { if ($assignments -notcontains [string]$x.id) { $assignments.Add([string]$x.id) } } }
        else { Write-Warn "Could not list the role assignments of $spId ($($list.Error)); only the recorded ones are removed." }
    }
    Write-HookPlan -Hook 'Remove-DeploymentPrincipal' -Reads @("tenant $($acct.tenantId), subscription $($acct.id), signed in as $($me.upn)", ".azure/$EnvironmentName/deployer-principal.manifest.json") -Items @(
        "delete $($assignments.Count) Azure role assignment(s) of the principal",
        "delete $($manifest.directoryRoleAssignments.Count) directory role assignment(s)",
        "delete application $appName ($(if ($appId) { $appId } else { 'not found' })) and service principal ($(if ($spId) { $spId } else { 'not found' })), then delete both permanently from deletedItems",
        $(if ($KeepLocalCertificate) { 'keep the local certificate and PEM (-KeepLocalCertificate)' } else { "remove certificate $(if ($thumb) { $thumb.Substring(0, 8) + '...' } else { '(none recorded)' }) from Cert:\CurrentUser\My and overwrite + delete the PEM $pem" }),
        'sign the service principal out of the Azure CLI; archive the manifest'
    )
    if (-not $PSCmdlet.ShouldProcess("$appName (service principal $spId)", 'Remove the deployment principal, its role assignments and its local certificate')) { Write-Step 'Nothing was changed.'; return }

    $report = [ordered]@{ roleAssignmentsRemoved = 0; directoryRolesRemoved = 0; servicePrincipal = 'absent'; application = 'absent'; hardDeleted = 0; certificate = @{}; failed = 0 }
    foreach ($id in $assignments) {
        $r = Invoke-AzRest -Method DELETE -Url "https://management.azure.com${id}?api-version=2022-04-01" -AllowFail
        if (-not (Test-AzFailed $r) -or $r.ExitCode -eq 404) { $report.roleAssignmentsRemoved++ } else { $report.failed++; Write-Warn "Removing role assignment ${id} failed: $($r.Error)" }
    }
    foreach ($d in @($manifest.directoryRoleAssignments)) {
        if (-not $d -or -not (Get-Prop $d 'id')) { continue }
        $r = Invoke-Graph -Method DELETE -Path "/roleManagement/directory/roleAssignments/$($d.id)" -AllowFail
        if (-not (Test-AzFailed $r) -or $r.ExitCode -eq 404) { $report.directoryRolesRemoved++ } else { $report.failed++; Write-Warn "Removing directory role assignment $($d.id) failed: $($r.Error)" }
    }
    foreach ($pair in @(@('servicePrincipal', '/servicePrincipals', $spId), @('application', '/applications', $appId))) {
        if (-not $pair[2]) { continue }
        $r = Invoke-Graph -Method DELETE -Path "$($pair[1])/$($pair[2])" -AllowFail
        if (-not (Test-AzFailed $r)) { $report[$pair[0]] = 'removed' } elseif ($r.ExitCode -eq 404) { $report[$pair[0]] = 'absent' } else { $report[$pair[0]] = 'failed'; $report.failed++; Write-Warn "Removing $($pair[0]) $($pair[2]) failed: $($r.Error)" }
    }
    Start-Sleep -Seconds 2
    foreach ($id in @($spId, $appId) | Where-Object { $_ }) {
        $h = Invoke-Graph -Method DELETE -Path "/directory/deletedItems/$id" -AllowFail
        if (-not (Test-AzFailed $h) -or $h.ExitCode -eq 404) { $report.hardDeleted++ } else { Write-Warn "Permanent delete of $id failed: $($h.Error)" }
    }
    if ($clientId) { $null = Invoke-Az -ArgList @('logout', '--username', $clientId) -AllowFail -NoRelogin -Text }   # drops the service principal entry from the az profile; azd: run `azd auth logout` if you signed it in
    if (-not $KeepLocalCertificate -and ($thumb -or $pem)) { $report.certificate = Remove-DemoDeployerCertificate -Thumbprint $thumb -PemPath $pem }
    if ($report.failed -eq 0) {
        $manifest.removedUtc = Get-UtcStamp; $manifest.removalReport = $report
        Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest -Removed
        $mp = Get-DeployerManifestPath -Environment $EnvironmentName
        if (Test-Path $mp) { Remove-Item $mp -Force }
    }
    Write-Host ''
    Write-Host "== Deployment principal removal: $($report.failed) failure(s) ==" -ForegroundColor $(if ($report.failed -eq 0) { 'Green' } else { 'Yellow' })
    Write-Host ("  role assignments removed {0}; directory roles removed {1}; service principal {2}; application {3}; permanently deleted {4}; certificate store removed {5}; PEM removed {6}" -f $report.roleAssignmentsRemoved, $report.directoryRolesRemoved, $report.servicePrincipal, $report.application, $report.hardDeleted, (Get-Prop $report.certificate 'storeRemoved' $false), (Get-Prop $report.certificate 'pemRemoved' $false))
    Write-Host '  Also run, if azd was signed in with the certificate:  azd auth logout' -ForegroundColor Gray
    if ($report.failed -gt 0) { throw "$($report.failed) removal step(s) failed: re-run this script (it is idempotent)." }
    return $report
}
finally {
    [Environment]::SetEnvironmentVariable('DEMO_AUTH_MODE', $prevMode)   # not Remove-Item: -WhatIf must not leave the forced mode behind
}
