#requires -Version 7.0
<#
.SYNOPSIS
    Runs one scenario hook as an ops-runner seed operation: simulator switches (SC-7, RJ-11, RL-3), the SC-8 list update, fee-quote expiry (RL-3), and the restores. No public route is involved.
.EXAMPLE
    ./Invoke-SeedOperation.ps1 -Operation set-switch -Name SIM_SCR_ENGINE_AVAILABLE -Value false      # SC-7
    ./Invoke-SeedOperation.ps1 -Operation set-switch -Name SIM_TF_REFUSAL_FAULT -Value http_5xx        # RJ-11
    ./Invoke-SeedOperation.ps1 -Operation set-switch -Name SIM_TF_FEE_QUOTE_TTL_MINUTES -Value 0       # RL-3, new quotes are expired when issued
    ./Invoke-SeedOperation.ps1 -Operation expire-fee-quote -PresentationRef PRS-20261123-AB12CD         # RL-3, an existing quote
    ./Invoke-SeedOperation.ps1 -Operation list-update -File SC-8                                        # SC-8 data change (no workflow notice; see the README)
    ./Invoke-SeedOperation.ps1 -Operation restore-switches
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName,
    [Parameter(Mandatory)][ValidateSet('set-switch', 'restore-switches', 'list-update', 'restore-lists', 'expire-fee-quote')][string]$Operation,
    [string]$Name,
    [string]$Value,
    [string]$File = 'SC-8',
    [string]$PresentationRef,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot '../hooks/lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot 'lib/SeedCommon.ps1')

$h = Initialize-Hook -Hook 'seed-operation' -Environment $EnvironmentName -SkipContext:$PlanOnly
return (Invoke-SeedOperation -Environment $h.Environment -Operation $Operation -Name $Name -Value $Value -File $File -PresentationRef $PresentationRef -PlanOnly:$PlanOnly)
