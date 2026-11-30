#requires -Version 7.0
<#
.SYNOPSIS  PR-04 Foundry -> APIM -> MCP Entra chain with per-project identity on APIM DEVELOPER, caller = the Function app managed identity (S F9).
.DESCRIPTION
    Uses the pack's generated policy (applied unmodified by Initialize-ProbeRuntime.ps1 -Phase Apim, see state azure.policyVariant). Checks, in order:
      0. Narrowest working data-plane role for the Function identity invoking an agent through Responses (ladder: Cognitive Services User, then Azure AI User),
         tested with a tool-less agent so MCP problems cannot be mistaken for role problems.
      1. Agent in project A (allow-listed identity) lists and calls the tool: 200, including one MCP approval round trip.
      2. Agent in project B (identity holds the right Tools.* role but is NOT allow-listed): refused with 403.
      3. Direct calls to the APIM MCP endpoint: no token -> 401; Function identity token without a Tools role -> 401.
      4. Kill switch: named value tf-ks-extraction != running -> 403; restored and read back.
      5. MCP exposure and quota-by-key (or the labelled rate-limit-by-key deviation) on the Developer tier.
#>
[CmdletBinding()]
param([string]$TenantId, [int]$PropagationSeconds = 120)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady)) { $null = Write-ProbeResult -Id 'PR-04' -Status blocked -Verdict 'Probe infrastructure is not provisioned yet.'; return }
$names = Get-StateValue 'names'; $az = Get-StateValue 'azure'
$sub = $script:Const.SubscriptionId; $rg = $script:Const.ResourceGroup
$aiScope = "/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.CognitiveServices/accounts/$($names.ai)"
$apimBase = "https://management.azure.com/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.ApiManagement/service/$($names.apim)"
$steps = [ordered]@{}
$permissionPattern = '(?i)401|403|PermissionDenied|AuthorizationFailed|does not have|Unauthorized|Forbidden'

if (-not (Get-StateValue 'azure.mcpSupported')) {
    $null = Write-ProbeResult -Id 'PR-04' -Status fail -Verdict 'APIM Developer did not accept an MCP server resource. G0 stops on this item and returns the Developer-versus-Basic v2 tier decision to the user (Basic v2 needs rate-limit-by-key).' `
        -Evidence @{ apimSku = $az.apimSku; mcpError = (Get-StateValue 'azure.mcpError') } -OnFailure 'Return the tier decision to the user; record in ADR-004.' -Fallback ''
    return
}

function Invoke-ProbeAgent {
    param([string]$Project, [string]$Agent, [string]$Text = 'Run the task.')
    return (Invoke-ProbeFunction -Route 'agent' -Body @{ project = $Project; agent = $Agent; input = $Text; approve = $true; maxRounds = 4 } -TimeoutSec 225)
}

function Get-AssignmentIds {
    param([string]$Role)
    $r = Invoke-Az -ArgList @('role', 'assignment', 'list', '--assignee', $az.funcPrincipalId, '--scope', $aiScope, '--role', $Role, '--query', '[].id', '-o', 'json') -AllowFail
    if (Test-AzFailed $r) { return @() }
    return @($r)
}

# ---------------------------------------------------------------- 0. role ladder (tool-less agent)
function Test-PlainInvoke {
    $r = Invoke-ProbeAgent -Project 'A' -Agent 'probe-agent-plain' -Text 'Reply with the single word OK.'
    $b = $r.body
    $status = Get-Prop $b 'status'
    $txt = (Get-Prop $b 'error' '') + ' ' + (Get-Prop $b 'exception' '') + ' ' + (Get-Prop $r 'error' '')
    return @{ ok = ($status -eq 'completed'); permission = ($txt -match $permissionPattern); status = $status; detail = (Hide-Secrets $txt); elapsedMs = $r.elapsedMs }
}
$ladder = @()
$winner = Get-StateValue 'azure.dataPlaneRole'   # a re-run reuses the recorded winner (re-testing with several roles assigned would mis-attribute it)
if ($winner) { Write-Step "Data-plane role ladder already decided in this run: $winner (delete azure.dataPlaneRole from state to re-test)." }
foreach ($rung in $(if ($winner) { @() } else { @('Cognitive Services User', 'Azure AI User') })) {
    if (-not (Get-AssignmentIds $rung)) {
        if ($rung -ne 'Cognitive Services User') { foreach ($other in 'Cognitive Services User') { foreach ($id in (Get-AssignmentIds $other)) { Remove-RoleAssignmentById $id } } }
        $a = Resolve-RoleAssignment -PrincipalId $az.funcPrincipalId -RoleName $rung -Scope $aiScope
        if (-not $a -and $rung -eq 'Azure AI User') { $rung = 'Foundry User'; $a = Resolve-RoleAssignment -PrincipalId $az.funcPrincipalId -RoleName $rung -Scope $aiScope }
    }
    $deadline = (Get-Date).AddSeconds(420)
    $res = $null
    do {
        $res = Test-PlainInvoke
        if ($res.ok -or -not $res.permission) { break }
        Write-Step "Role '$rung' not effective yet (propagation or insufficient); retrying in 40 s."
        Start-Sleep -Seconds 40
    } while ((Get-Date) -lt $deadline)
    $ladder += @{ role = $rung; scope = 'Foundry account'; worked = $res.ok; status = $res.status; detail = $res.detail }
    if ($res.ok) { $winner = $rung; break }
    if (-not $res.permission) { break }   # a non-permission failure will not be fixed by a broader role
}
$steps.dataPlaneRoleLadder = $ladder
if ($winner -and $winner -ne 'Cognitive Services User') { $null = Resolve-RoleAssignment -PrincipalId $az.funcPrincipalId -RoleName 'Cognitive Services User' -Scope $aiScope }  # docs-service role, needed by PR-03 and PR-06
Set-StateValue -Path 'azure.dataPlaneRole' -Value $winner
if (-not $winner) {
    $null = Write-ProbeResult -Id 'PR-04' -Status fail -Verdict 'The Function app identity could not invoke a Foundry agent through Responses with Cognitive Services User or Azure AI User; the chain cannot be tested.' -Evidence @{ steps = $steps; hint = 'Check the agent exists in project A, the model deployment is Succeeded, and that the project endpoint is reachable.' } `
        -OnFailure 'Investigate the data-plane role or agent creation before IaC starts.'
    return
}

# ---------------------------------------------------------------- 1. agent A (allow-listed): tool call 200 plus one approval round trip
$a = $null
for ($i = 1; $i -le 4; $i++) {
    $r = Invoke-ProbeAgent -Project 'A' -Agent 'probe-agent-a'
    $a = $r.body
    if ($a -and (Get-Prop $a 'toolCallSucceeded' $false) -and (Get-Prop $a 'approvalRequests' 0) -ge 1) { break }
    Write-Step "Agent A attempt $i did not complete a tool call yet (connection and role propagation takes about $PropagationSeconds s); waiting."
    Start-Sleep -Seconds $PropagationSeconds
}
$aOk = $a -and (Get-Prop $a 'toolCallSucceeded' $false) -and ((Get-Prop $a 'approvalRequests' 0) -ge 1)
$steps.agentA = @{ passed = [bool]$aOk; expected = 'tool call succeeds (200) after one MCP approval round trip'; observed = $a }

# ---------------------------------------------------------------- 2. agent B (right role, not allow-listed): 403
$b2 = $null
for ($i = 1; $i -le 2; $i++) {
    $r = Invoke-ProbeAgent -Project 'B' -Agent 'probe-agent-b'
    $b2 = $r.body
    if ($b2) { break }
}
$bSignals = @(Get-Prop $b2 'denialSignals' @())
$bRefused = $b2 -and (-not (Get-Prop $b2 'toolCallSucceeded' $false)) -and (@($bSignals | Where-Object { $_ -match '(?i)403|forbidden|caller not allowed' }).Count -gt 0)
$steps.agentB = @{ passed = [bool]$bRefused; expected = '403: identity holds Tools.Extraction but is not on the allow-list'; projectBHasToolsRole = $true; observed = $b2
    note = $(if ($b2 -and (Get-Prop $b2 'toolCallSucceeded' $false)) { 'Agent B succeeded: per-project identity separation is NOT enforced; fallback = APIM pass-through to a native MCP server on Container Apps (Details section 12), or Option C.' } elseif (-not $bRefused) { 'Agent B failed but without a 403 signal: the refusal is not proven to come from the allow-list.' } else { '' }) }

# ---------------------------------------------------------------- 3. direct calls (no token, token without a Tools role)
$d1 = (Invoke-ProbeFunction -Route 'apimdirect' -Body @{ mode = 'noauth' }).body
$d2 = (Invoke-ProbeFunction -Route 'apimdirect' -Body @{ mode = 'mi-no-role'; audience = (Get-StateValue 'entra.toolsAudience') }).body
$directOk = ((Get-Prop $d1 'httpStatus') -eq 401) -and ((Get-Prop $d2 'httpStatus') -eq 401)
$steps.directCalls = @{ passed = [bool]$directOk; expected = '401 for no token and for a Function-identity token that carries no Tools.* role'; noToken = $d1; tokenWithoutRole = $d2 }

# ---------------------------------------------------------------- 4. kill switch: non-running value -> 403, restored
$ksOk = $false; $ksObs = $null; $restored = $false
try {
    $null = Invoke-AzRest -Method PUT -Url "$apimBase/namedValues/tf-ks-extraction?api-version=2024-05-01" -Headers @('If-Match=*') -Body @{ properties = @{ displayName = 'tf-ks-extraction'; value = 'stopped'; secret = $false } }
    for ($i = 1; $i -le 4 -and -not $ksOk; $i++) {
        Start-Sleep -Seconds 30
        $ksObs = (Invoke-ProbeAgent -Project 'A' -Agent 'probe-agent-a').body
        $sig = @(Get-Prop $ksObs 'denialSignals' @())
        $ksOk = $ksObs -and (-not (Get-Prop $ksObs 'toolCallSucceeded' $false)) -and (@($sig | Where-Object { $_ -match '(?i)403|forbidden|agent stopped' }).Count -gt 0)
    }
}
finally {
    $null = Invoke-AzRest -Method PUT -Url "$apimBase/namedValues/tf-ks-extraction?api-version=2024-05-01" -Headers @('If-Match=*') -AllowFail -Body @{ properties = @{ displayName = 'tf-ks-extraction'; value = 'running'; secret = $false } }
    $rb = Invoke-AzRest -Method GET -Url "$apimBase/namedValues/tf-ks-extraction?api-version=2024-05-01" -AllowFail
    $restored = (-not (Test-AzFailed $rb)) -and ($rb.properties.value -eq 'running')
}
$steps.killSwitch = @{ passed = [bool]($ksOk -and $restored); expected = 'value != running -> 403 at APIM; restored to running'; restoredToRunning = $restored; observed = $ksObs }

# ---------------------------------------------------------------- 5. tier, MCP exposure, quota
$policyMode = Get-StateValue 'azure.policyMode'
$steps.developerTier = @{ apimSku = $az.apimSku; mcpServerCreated = [bool](Get-StateValue 'azure.mcpSupported'); policyApplied = (Get-StateValue 'azure.policyApplied'); policyVariant = (Get-StateValue 'azure.policyVariant')
    policyMode = $policyMode; policyErrors = (Get-StateValue 'azure.policyErrors'); packPolicySha256 = (Get-StateValue 'azure.policySha256Pack'); appliedPolicySha256 = (Get-StateValue 'azure.policySha256Applied') }
$obsTok = Get-StateValue 'azure.observedToolsToken'

$core = $aOk -and $bRefused -and $directOk -and $ksOk -and $restored -and (Get-StateValue 'azure.policyApplied')
$ev = @{
    apimTier = 'Developer'; policyMode = $policyMode
    quotaOutcome = $(if ($policyMode -eq 'quota-by-key') { 'quota-by-key supported on Developer and on the MCP API (policy saved and enforced without error)' } else { 'quota-by-key REJECTED: rate-limit-by-key used (labelled deviation)' })
    narrowestDataPlaneRole = $winner; observedToolsTokenAudienceAndVersion = $obsTok; callerIdentity = 'probe Function app system-assigned managed identity (Flex Consumption)'
    connection = 'project-managed-identity, audience = tools audience'; steps = $steps
}
if (-not $core) {
    $null = Write-ProbeResult -Id 'PR-04' -Status fail -Verdict 'The per-project identity chain is not proven on Developer. See steps for the failing check. Fallback within project decisions: APIM pass-through to a native MCP server on Container Apps; if Developer cannot expose MCP at all, G0 returns the Developer-versus-Basic v2 decision to the user.' `
        -Evidence $ev -OnFailure 'APIM pass-through to a native MCP server on Container Apps; record in ADR-004 and the architecture document.'
}
elseif ($policyMode -ne 'quota-by-key') {
    $null = Write-ProbeResult -Id 'PR-04' -Status fallback -Verdict 'Chain proven on Developer with the pack policy, except quota-by-key is not accepted: per-agent daily quota uses rate-limit-by-key (labelled deviation, record in deviations.md).' -Evidence $ev -Fallback 'rate-limit-by-key replaces quota-by-key'
}
else {
    $null = Write-ProbeResult -Id 'PR-04' -Status pass -Verdict "Chain proven on APIM Developer: agent A 200 with one approval round trip, project B 403, no-role callers 401, kill switch 403 and restored, quota-by-key accepted. Narrowest data-plane role: $winner." -Evidence $ev
}
