#requires -Version 7.0
<#
.SYNOPSIS
    seed-demo: loads reference data and scenario data for a run date and uploads the scenario packs, all inside the VNet through the ops-runner job.
.DESCRIPTION
    Idempotent. Fails fast when the run date is outside the banking calendar coverage. Prepares packs only: registering presentations stays a workbench action of the trade operations officer.
    The EICAR test file of INT-1 is uploaded only with -IncludeEicar.
.EXAMPLE
    ./Seed-Demo.ps1 -RunDate 2026-11-23
    ./Seed-Demo.ps1 -Scenarios HP-1,SC-1 -SkipPacks
    ./Seed-Demo.ps1 -PlanOnly
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName,
    [string]$RunDate,
    [string[]]$Scenarios,
    [ValidateSet('reference', 'scenarios', 'switches', 'packs')][string[]]$Parts,
    [switch]$SkipPacks,
    [switch]$IncludeEicar,
    [switch]$SyncUsers,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot '../hooks/lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot 'lib/SeedCommon.ps1')

$h = Initialize-Hook -Hook 'seed-demo' -Environment $EnvironmentName -SkipContext:$PlanOnly
$r = Invoke-SeedDemo -Environment $h.Environment -RunDate $RunDate -Scenarios $Scenarios -Parts $Parts -SkipPacks:$SkipPacks -IncludeEicar:$IncludeEicar -PlanOnly:$PlanOnly
if ($SyncUsers) { $null = Invoke-SyncUserDirectory -Environment $h.Environment -PlanOnly:$PlanOnly }
return $r
