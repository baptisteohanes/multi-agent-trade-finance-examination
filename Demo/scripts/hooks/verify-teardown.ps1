#requires -Version 7.0
<#
.SYNOPSIS
    verify-teardown: READ-ONLY verification of the twelve-item teardown checklist (cost-and-teardown.md section 6).
.DESCRIPTION
    -Expect Gone (default, after `azd down` + postdown): asserts that nothing of the demo is left: no resource group (main and Container Apps infrastructure group), no soft-deleted
    Key Vault, Cognitive Services or APIM, no orphan role assignment, no tagged or recorded Entra object in the directory or in deletedItems, no VNet, private endpoint, NIC,
    private DNS zone or NSG, no DPAPI password file. -Expect Present is the read-only mode (the estate is up): the absence checks are skipped, the probe resource group and
    blocking soft-deleted items are still checked. The probe resource group rg-cs22probe-sdc is covered unless -SkipProbe. Never deletes anything.
    Writes `.azure/<env>/verify-teardown.json` (names and statuses only). Exit code 1 when a check fails (or throws with -FailOnResidue when called from postdown).
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName,
    [ValidateSet('Gone', 'Present')][string]$Expect = 'Gone',
    [switch]$SkipProbe,
    [switch]$StrictLogAnalytics,
    [switch]$FailOnResidue
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/Teardown.ps1')
. (Join-Path $PSScriptRoot 'lib/TeardownChecks.ps1')

$h = Initialize-Hook -Hook 'verify-teardown' -Environment $EnvironmentName
Write-HookPlan -Hook 'verify-teardown' -Reads @('subscription resources, role assignments, soft-deleted items, Entra manifest and deletedItems') -Items @("change nothing (read-only); expectation: $Expect")
$report = Invoke-TeardownVerification -Environment $h.Environment -Expect $Expect -SkipProbe:$SkipProbe -StrictLogAnalytics:$StrictLogAnalytics
foreach ($r in $report.rows) {
    $color = switch ($r.status) { 'pass' { 'Green' } 'fail' { 'Red' } 'warn' { 'Yellow' } default { 'Gray' } }
    Write-Host ("[{0,-7}] {1,-2} {2}{3}" -f $r.status.ToUpper(), $r.item, $r.title, $(if ($r.detail) { "  -> $($r.detail)" } else { '' })) -ForegroundColor $color
}
$dir = Get-AzdEnvDir $h.Environment
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
Set-Content -Path (Join-Path $dir 'verify-teardown.json') -Value ($report | ConvertTo-Json -Depth 8) -Encoding utf8
if (@($report.adminSteps).Count) { Write-Host ''; foreach ($l in $report.adminSteps) { Write-Host $l -ForegroundColor Yellow } Write-Host '' }
Write-Step "verify-teardown ($Expect): $($report.summary.pass) pass, $($report.summary.fail) fail, $($report.summary.warn) warn, $($report.summary.skipped) skipped."
if (-not $report.ok) {
    if ($FailOnResidue) { throw "verify-teardown found residue ($($report.summary.fail) failing check(s)). Fix it and run verify-teardown.ps1 again." }
    exit 1
}
