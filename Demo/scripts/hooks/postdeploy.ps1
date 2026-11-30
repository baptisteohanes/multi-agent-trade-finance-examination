#requires -Version 7.0
<#
.SYNOPSIS
    azd `postdeploy` hook: wait for the Function app to start, deploy the agents and their project connections, optional seed through the job.
.DESCRIPTION
    1. Role propagation wait: polls `<SERVICE_WORKFLOW_URI>/api/healthz` (excluded from Easy Auth, never touches SQL) for up to 10 minutes. Storage, Durable Task and Key Vault roles
       of `id-workflow` can take minutes to propagate, so the first start check is where that shows. A timeout is an error with the likely cause.
    2. Agents and connections: Demo/scripts/agents/Deploy-Agents.ps1 for DEMO_AGENTS (default `all`; the walking skeleton sets `azd env set DEMO_AGENTS extraction`). One connection per
       MCP server in the agent's own project, named conn-<agent>-<server> (account-wide unique, G0 D18), target = APIM_MCP_ENDPOINTS[server], ProjectManagedIdentity, audience
       api://tf-agent-tools-demo; agent versions created with GlobalStandard accepted.
    3. Seed on request (DEMO_SEED_ON_DEPLOY=true): `Invoke-SeedDemo` of Demo/scripts/seed for today's date: the real `seed` mode of the ops-runner (run date checked against the calendar
       coverage before a job starts, a seed record under .azure/<env>, `not-built` is an error because the image carries the seed payload and the generator lock).
#>
[CmdletBinding()]
param([string]$EnvironmentName, [int]$FunctionWaitSeconds = 600, [switch]$PlanOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot '../seed/lib/SeedCommon.ps1')

$h = Initialize-Hook -Hook 'postdeploy' -Environment $EnvironmentName
$envName = $h.Environment
$agents = Get-EnvValue -Name 'DEMO_AGENTS' -Default 'all'
$seed = (Get-EnvValue -Name 'DEMO_SEED_ON_DEPLOY' -Default 'false') -eq 'true'
Write-HookPlan -Hook 'postdeploy' -Reads @('SERVICE_WORKFLOW_URI', 'FOUNDRY_PROJECTS', 'APIM_MCP_ENDPOINTS') -Items @(
    "wait up to $FunctionWaitSeconds s for the Function app health route",
    "create or update Foundry project connections and agent versions for: $agents (Demo/scripts/agents/Deploy-Agents.ps1)",
    $(if ($seed) { 'seed through the ops-runner job (Invoke-SeedDemo, DEMO_SEED_ON_DEPLOY=true)' } else { 'no seed (azd env set DEMO_SEED_ON_DEPLOY true to seed on deploy)' })
)
if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }
# DEV-088: azd runs this PROJECT-level hook after EVERY `azd deploy <service>`. A caller that deploys several services one after the other (the walking-skeleton harness: workflow, docs-service, mcp-adapters)
# sets DEMO_DEFER_POSTDEPLOY=true for all but the last, so the health wait and the agent deployment run once, after the last service is out. Unset (the default) the hook always runs.
# S10: the digest pin of the Container Apps is NOT here; it is the per-service `postdeploy` hook (Pin-ServiceImages.ps1), which this flag never defers.
if ((Get-EnvValue -Name 'DEMO_DEFER_POSTDEPLOY' -Default 'false') -eq 'true') { Write-Step 'postdeploy deferred: this is not the last service of a multi-service deploy (DEMO_DEFER_POSTDEPLOY=true); it runs after the last one.'; return }

$wf = (Get-EnvValue -Name 'SERVICE_WORKFLOW_URI' -Required).TrimEnd('/')
$ok = Wait-Until -What 'Function app /api/healthz' -TimeoutSeconds $FunctionWaitSeconds -IntervalSeconds 20 -Condition {
    try { $r = Invoke-WebRequest -Uri "$wf/api/healthz" -SkipHttpErrorCheck -TimeoutSec 60; [int]$r.StatusCode -eq 200 } catch { $false }
}
if (-not $ok) { throw "The Function app did not answer $wf/api/healthz with 200 within $FunctionWaitSeconds s. Likely causes: role assignments of id-workflow still propagating (host storage, Durable Task), a failed package deployment (azd deploy workflow; fallback: Demo/scripts/hooks/Publish-WorkflowPackage.ps1), or a private-endpoint DNS problem." }
Write-Step 'Function app is up.'

& (Join-Path $PSScriptRoot '../agents/Deploy-Agents.ps1') -EnvironmentName $envName -Agents $agents

if ($seed) {
    $null = Invoke-SeedDemo -Environment $envName
}
Write-Step 'postdeploy done.'
