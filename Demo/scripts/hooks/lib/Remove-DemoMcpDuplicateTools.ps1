#requires -Version 7.0
<#
.SYNOPSIS
    DEV-114: one-time clean-up of duplicate MCP tool entities in API Management. PLAN ONLY by default; -Apply deletes, and needs -ApprovalRef.
.DESCRIPTION
    The earlier-revision provision of `demo` wrote every new tool twice: the server PUT (`mcpTools`, apim.bicep) created it under a resource name the RP generated, then the former `tools` child loop created a
    second entity under the tool name, for the same operation. apim.bicep now has ONE writer (the server's `mcpTools`); this script removes the surplus entities so each tool is ONE entity again.
    Keep rule (Get-DemoMcpDuplicateToolPlan, lib/ApimMcpTools.ps1): per server and tool, keep the entity whose resource name is the tool name (name = displayName = the server's mcpTools name, the
    shape the earlier-revision server PUT matched and left alone), delete the others. It never deletes an entity the server's mcpTools lists by resource name, never deletes on a server with a missing
    tool, never touches a tool outside the build output, and re-reads each entity right before deleting it. Read-only Azure unless -Apply.
    Order for the deployer: this script (plan) -> gate -> this script -Apply -ApprovalRef <ref> -> azd provision -> postprovision step 0b `MCP tool sets verified: 21 tools on 8 servers`.
.EXAMPLE
    pwsh -NoProfile -File Demo/scripts/hooks/lib/Remove-DemoMcpDuplicateTools.ps1 -EnvironmentName demo
    pwsh -NoProfile -File Demo/scripts/hooks/lib/Remove-DemoMcpDuplicateTools.ps1 -EnvironmentName demo -Apply -ApprovalRef 'earlier-revision owner approval'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [switch]$PlanOnly,
    [switch]$Apply,
    [string]$ApprovalRef,
    [string]$EvidencePath
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'HookCommon.ps1')
. (Join-Path $PSScriptRoot 'ApimMcpTools.ps1')

if ($PlanOnly -and $Apply) { throw 'Use -PlanOnly (the default) OR -Apply, not both.' }
if ($Apply -and [string]::IsNullOrWhiteSpace($ApprovalRef)) { throw 'DEV-114: -Apply deletes APIM tool entities (an APIM write): it needs -ApprovalRef <the gate approval reference>. Run without -Apply for the plan.' }
$h = Initialize-Hook -Hook 'mcp-tool-dedup (DEV-114)' -Environment $EnvironmentName
$apim = Get-EnvValue -Name 'APIM_NAME' -Required
Write-HookPlan -Hook 'mcp-tool-dedup (DEV-114)' -Reads @("GET apis/<server> and apis/<server>/tools of the 8 MCP servers of $apim", 'src/agents/build/out (tool-catalogue.json, openapi/*)') -Items @(
    $(if ($Apply) { "DELETE the duplicate tool entities listed below (approval: $ApprovalRef), then re-read and verify" } else { 'nothing: plan only (add -Apply -ApprovalRef <ref> to delete)' })
)
$r = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup $h.ResourceGroup -ApimName $apim -Apply:$Apply -ApprovalRef $ApprovalRef
$summary = [ordered]@{
    environment = $h.Environment; resourceGroup = $h.ResourceGroup; apim = $apim; mode = $r.mode; approvalRef = $r.approvalRef; utc = (Get-Date).ToUniversalTime().ToString('o')
    delete = @($r.plan.delete); keep = @($r.plan.keep); blocked = @($r.plan.blocked); untouched = @($r.plan.untouched); deleted = @($r.deleted); verified = $r.verified
}
if ($EvidencePath) { $summary | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $EvidencePath -Encoding utf8; Write-Step "evidence written to $EvidencePath" }
Write-Step ("{0}: {1} entities to delete on {2} servers, {3} kept, {4} blocked, {5} untouched{6}." -f $r.mode, @($r.plan.delete).Count, @($r.plan.delete | ForEach-Object { $_.server } | Sort-Object -Unique).Count, @($r.plan.keep).Count, @($r.plan.blocked).Count, @($r.plan.untouched).Count, $(if ($r.mode -eq 'apply') { "; deleted $(@($r.deleted).Count), verified $($r.verified)" } else { '' }))
if (-not $Apply) { Write-Step 'PlanOnly: nothing was changed.' }
