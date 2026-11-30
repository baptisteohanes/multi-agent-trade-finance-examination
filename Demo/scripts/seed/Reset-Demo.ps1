#requires -Version 7.0
<#
.SYNOPSIS
    reset-demo: deletes the demo runtime data, restores switches and lists, and re-seeds the relative dates, all inside the VNet through the ops-runner job.
.DESCRIPTION
    Never deletes a ledger table (apr.approval_token, wf.journal: the database refuses it), the nonce stores, the agent kill switches, dir.user_directory, the layout cache or any infrastructure.
    Presentations registered after a reset get NEW references. Asks for confirmation unless -Force.

    Workflow (Durable Task Scheduler) instances: before the SQL reset, the non-terminal instances of the task hub are listed and gracefully terminated (reason "reset-demo <UTC stamp>"), and the run
    waits until they are terminal. The count is in the confirmation prompt. If an instance cannot be terminated the run stops BEFORE any data is deleted (re-run it; -Force goes on anyway).
    -PurgeInstances then purges, after the SQL reset, the terminal instances created before the reset started (never a later one). -SkipInstances leaves the instances alone.
    -PlanOnly lists the instances (read-only, with the current az session) and changes nothing.
    -InstancesOnly -Before <UTC instant> runs only that instance step, with NO data reset (one-off orphan cleanup): it terminates the non-terminal instances created before the instant and, with
    -PurgeInstances, purges the terminal ones created before it. It needs the operator's az context (DEMO_AUTH_MODE=Spn or the signed-in user) with the Durable Task Data Contributor role on the task hub.
.EXAMPLE
    Reset-Demo.ps1 -EnvironmentName demo -InstancesOnly -Before 2026-11-26T21:44:00Z -PlanOnly
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [string]$EnvironmentName,
    [string]$RunDate,
    [string[]]$Scenarios,
    [switch]$NoReseed,
    [switch]$SkipPacks,
    [switch]$IncludeEicar,
    [switch]$Force,
    [switch]$PlanOnly,
    [switch]$SkipInstances,
    [switch]$PurgeInstances,
    [switch]$InstancesOnly,
    [string]$Before,
    [int]$InstanceWaitSeconds = 180
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot '../hooks/lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot 'lib/SeedCommon.ps1')

$h = Initialize-Hook -Hook 'reset-demo' -Environment $EnvironmentName -SkipContext:$PlanOnly
return (Invoke-ResetDemo -Environment $h.Environment -RunDate $RunDate -Scenarios $Scenarios -NoReseed:$NoReseed -SkipPacks:$SkipPacks -IncludeEicar:$IncludeEicar -Force:$Force -PlanOnly:$PlanOnly `
        -SkipInstances:$SkipInstances -PurgeInstances:$PurgeInstances -InstancesOnly:$InstancesOnly -Before $Before -InstanceWaitSeconds $InstanceWaitSeconds)
