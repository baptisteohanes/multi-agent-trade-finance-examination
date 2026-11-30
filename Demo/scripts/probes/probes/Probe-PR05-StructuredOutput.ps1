#requires -Version 7.0
<#
.SYNOPSIS  PR-05 model and structured output: Global Standard gpt-5.1, strict json_schema in the same run as an MCP tool call, round trip against the 90 s adapter budget.
.DESCRIPTION
    Re-runs probe agent A (strict schema without any/all-of composition, one allowed MCP tool, approval required) through the Function app identity and validates
    the structured answer. The deployment SKU and version are read back from ARM. Fallback on failure: model parameter gpt-5.4 (recorded, never silently applied).
#>
[CmdletBinding()]
param([string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady) -or -not (Get-StateValue 'azure.agents')) { $null = Write-ProbeResult -Id 'PR-05' -Status blocked -Verdict 'Probe infrastructure or agents are not ready (PR-04 prerequisites).'; return }
$names = Get-StateValue 'names'
$dep = Invoke-Az -ArgList @('cognitiveservices', 'account', 'deployment', 'show', '--resource-group', $script:Const.ResourceGroup, '--name', $names.ai, '--deployment-name', $names.deployment, '-o', 'json') -AllowFail
$depFacts = if (Test-AzFailed $dep) { @{ error = $dep.Error } } else { @{ sku = $dep.sku.name; capacityK = $dep.sku.capacity; model = $dep.properties.model.name; version = $dep.properties.model.version; versionUpgradeOption = $dep.properties.versionUpgradeOption; state = $dep.properties.provisioningState } }

$schemaSource = Get-Content (Join-Path $script:ProbeRoot 'tools/foundry_setup.py') -Raw
$schemaClean = $schemaSource -notmatch '(?i)anyOf|allOf|oneOf'

$r = Invoke-ProbeFunction -Route 'agent' -Body @{ project = 'A'; agent = 'probe-agent-a'; input = 'Run the task.'; approve = $true; maxRounds = 4 } -TimeoutSec 225
$b = $r.body
$parsed = $null; $schemaOk = $false
$txt = Get-Prop $b 'outputText'
if ($txt) { try { $parsed = $txt | ConvertFrom-Json -AsHashtable } catch { $parsed = $null } }
if ($parsed) {
    $schemaOk = ($parsed.Keys.Count -eq 3) -and ($parsed.status -in @('ok', 'tool_error')) -and ($parsed.document_count -is [int] -or $parsed.document_count -is [long]) -and ($parsed.tool_called -is [bool])
}
$elapsed = [int](Get-Prop $b 'elapsedMs' 0)
$toolOk = (Get-Prop $b 'toolCallSucceeded' $false) -and ((Get-Prop $b 'approvalRequests' 0) -ge 1)
$ev = @{
    deployment = $depFacts; schemaHasCompositionKeywords = (-not $schemaClean); toolCallInSameRun = [bool]$toolOk; structuredAnswerParsed = [bool]$parsed; structuredAnswerMatchesSchema = [bool]$schemaOk
    roundTripMs = $elapsed; adapterBudgetMs = 90000; withinBudget = ($elapsed -gt 0 -and $elapsed -lt 90000); usage = (Get-Prop $b 'usage'); outputTypes = (Get-Prop $b 'outputTypes')
    note = 'Round trip includes the model call, one approval round trip and the APIM -> echo tool call; a cold echo app and a paused SQL are not involved here.'
}
if ($toolOk -and $schemaOk -and $schemaClean -and $ev.withinBudget -and $depFacts.sku -eq 'GlobalStandard') {
    $null = Write-ProbeResult -Id 'PR-05' -Status pass -Verdict "gpt-5.1 Global Standard returned a strict json_schema answer in the same run as an MCP tool call, in $elapsed ms (budget 90000 ms)." -Evidence $ev
}
else {
    $null = Write-ProbeResult -Id 'PR-05' -Status fail -Verdict 'Structured output with an MCP tool in the same run did not meet the pass criteria (see evidence).' -Evidence $ev -OnFailure 'Fallback model parameter gpt-5.4; record in the architecture document.' -Fallback ''
}
