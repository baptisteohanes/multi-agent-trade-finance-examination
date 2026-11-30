#requires -Version 7.0
<#
.SYNOPSIS
    Kill-switch named values and MCP policy arming (ADR-002, interfaces.md section 8 and 13). Dot-source after HookCommon.ps1.
.DESCRIPTION
    * `tf-ks-<agent>` (six) are created ONLY when absent, with the value `running`, by ARM calls from the operator machine. An existing value (`stopped` or anything else) is never
      touched, so a re-run of provisioning never re-arms a stopped agent and what-if never flags a stopped switch. Bicep never declares them.
    * G0 D22: an APIM named-value PUT returns 202 and completes asynchronously; a GET straight after can still return the old value. Every writer polls: every 5 s, at most 90 s.
    * The custom role `tf-killswitch-writer` (namedValues read and write) is assigned to `id-workflow` at each named-value scope once the value exists (a role assignment cannot
      target a resource that does not exist yet, so this cannot be in Bicep).
    * DEV-118: Bicep deploys a fail-closed bootstrap policy (503) on every MCP server until `tf-ks-*` exist, because APIM refuses a policy that references a missing named value.
      After the values exist the hook deploys `infra/modules/apim/apim-mcp-policies.bicep` with `armed=true` (the generated policies of the implementation) and only then sets the flags.
#>
Set-StrictMode -Version Latest

function Get-ApimServiceId {
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName)
    return "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service/$ApimName"
}

function Get-KillSwitchNamedValueId {
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [Parameter(Mandatory)][string]$Agent)
    if ($Agent -notin (Get-DemoAgentServers).Keys) { throw "Unknown agent '$Agent'." }
    return "$(Get-ApimServiceId -ResourceGroup $ResourceGroup -ApimName $ApimName)/namedValues/tf-ks-$Agent"
}

function Get-NamedValueState {
    <# @{ exists; value } . A 404 means absent; any other failure is an error (never guess). #>
    param([Parameter(Mandatory)][string]$NamedValueId)
    $r = Invoke-Arm -Method GET -IdPath $NamedValueId -ApiVersion $script:ApimApiVersion -AllowFail
    if (Test-AzFailed $r) {
        if ($r.ExitCode -eq 404) { return @{ exists = $false; value = $null } }
        throw "Reading the named value failed (HTTP $($r.ExitCode)): $($r.Error)"
    }
    return @{ exists = $true; value = [string](Get-PropPath $r 'properties.value') }
}

function Initialize-KillSwitchValue {
    <#
    .SYNOPSIS Create-if-absent with the value `running`, then poll until the value reads back (5 s interval, 90 s cap by default). Returns 'created' or 'existing:<value>'.
    .NOTES    An existing value is NEVER written. The PUT happens only after a GET returned 404.
    #>
    param([Parameter(Mandatory)][string]$NamedValueId, [int]$PollSeconds = 5, [int]$TimeoutSeconds = 90)
    $state = Get-NamedValueState -NamedValueId $NamedValueId
    if ($state.exists) { return "existing:$($state.value)" }
    $name = $NamedValueId.Split('/')[-1]
    $null = Invoke-Arm -Method PUT -IdPath $NamedValueId -ApiVersion $script:ApimApiVersion -Body @{ properties = @{ displayName = $name; value = 'running'; secret = $false } }
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        if ($PollSeconds -gt 0) { Start-Sleep -Seconds $PollSeconds }
        $s = Get-NamedValueState -NamedValueId $NamedValueId
        if ($s.exists -and $s.value -eq 'running') { return 'created' }
    } while ((Get-Date) -lt $deadline)
    throw "Named value $name did not read back as 'running' within $TimeoutSeconds s (the PUT is asynchronous, G0 D22). Re-run the hook: an existing value is never overwritten."
}

function Initialize-KillSwitchValues {
    <# Six values, create-if-absent. Returns @{ <agent> = 'created' | 'existing:<value>' }. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [int]$PollSeconds = 5, [int]$TimeoutSeconds = 90)
    $out = [ordered]@{}
    foreach ($agent in (Get-DemoAgentServers).Keys) {
        $id = Get-KillSwitchNamedValueId -ResourceGroup $ResourceGroup -ApimName $ApimName -Agent $agent
        $out[$agent] = Initialize-KillSwitchValue -NamedValueId $id -PollSeconds $PollSeconds -TimeoutSeconds $TimeoutSeconds
    }
    return $out
}

function Grant-KillSwitchWriterRoles {
    <# `tf-killswitch-writer` (KILLSWITCH_WRITER_ROLE_ID) to id-workflow at each of the six named-value scopes. Idempotent. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [Parameter(Mandatory)][string]$WorkflowPrincipalId, [Parameter(Mandatory)][string]$RoleId)
    $n = 0
    foreach ($agent in (Get-DemoAgentServers).Keys) {
        $scope = Get-KillSwitchNamedValueId -ResourceGroup $ResourceGroup -ApimName $ApimName -Agent $agent
        if (Grant-DemoAzureRole -PrincipalId $WorkflowPrincipalId -RoleId $RoleId -Scope $scope) { $n++ }
    }
    return $n
}

function Read-ApimResourceStrict {
    <#
    .SYNOPSIS DEV-069: one ARM GET of an APIM resource with a three-way outcome. Returns @{ exists = $true; body } on success and @{ exists = $false } ONLY for a definitive HTTP 404.
              Any other failure (5xx, `ManagementApiRequestFailed` while a Developer-tier service is in scheduled maintenance, 409 `ServiceLocked`, 429, a network error, an auth error) is
              retried with a back-off (BaseDelaySeconds, doubling, capped at MaxDelaySeconds; 0 = no sleep, for tests) and, if it still fails after Attempts reads, THROWS. It never reports
              "absent" for an error: a caller that read "absent" would replace the live MCP policies by the fail-closed bootstrap ones on a healthy estate.
    #>
    param([Parameter(Mandatory)][string]$IdPath, [Parameter(Mandatory)][string]$What, [int]$Attempts = 6, [int]$BaseDelaySeconds = 5, [int]$MaxDelaySeconds = 60)
    $last = $null
    for ($i = 1; $i -le $Attempts; $i++) {
        $r = Invoke-Arm -Method GET -IdPath $IdPath -ApiVersion $script:ApimApiVersion -AllowFail
        if (-not (Test-AzFailed $r)) { return @{ exists = $true; body = $r } }
        if ($r.ExitCode -eq 404) { return @{ exists = $false; body = $null } }
        $last = $r
        if ($i -lt $Attempts) {
            $delay = [math]::Min($MaxDelaySeconds, $BaseDelaySeconds * [math]::Pow(2, $i - 1))
            Write-Warn "Reading $What failed (HTTP $($r.ExitCode): $(([string]$r.Error).Split("`n")[0])); attempt $i of $Attempts, retrying in $delay s (a transient APIM management error is NOT read as 'absent')."
            if ($delay -gt 0) { Start-Sleep -Seconds $delay }
        }
    }
    throw "Cannot tell whether $What exists: $Attempts reads failed (last HTTP $($last.ExitCode): $(([string]$last.Error).Split("`n")[0])). The API Management management endpoint is probably unavailable (Developer tier scheduled maintenance, ServiceLocked, throttling). The hook stops here and changes nothing: APIM_KILLSWITCH_READY is NOT set to false (that would deploy the fail-closed bootstrap MCP policies over a healthy estate). Wait until the service reports Succeeded and run the hook again."
}

function Test-ApimKillSwitchReady {
    <#
    .SYNOPSIS True only if the APIM service exists in the group AND all six tf-ks-* named values exist (read-only; used by preprovision to compute APIM_KILLSWITCH_READY).
    .NOTES    DEV-069: `false` means DEFINITIVELY absent (HTTP 404 of the service, of the list, or of a named value). A transient or unknown read failure is retried (Read-ApimResourceStrict) and, if it
              persists, throws: the hook stops with a clear message instead of computing `false` for an estate that is healthy but momentarily unreadable.
    #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [string]$ApimName, [int]$Attempts = 6, [int]$BaseDelaySeconds = 5)
    $read = @{ Attempts = $Attempts; BaseDelaySeconds = $BaseDelaySeconds }
    if (-not $ApimName) {
        $l = Read-ApimResourceStrict -IdPath "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service" -What "the API Management services of $ResourceGroup" @read
        if (-not $l.exists) { return $false }
        $first = @(Get-Prop $l.body 'value' @()) | Select-Object -First 1
        if (-not $first) { return $false }
        $ApimName = [string]$first.name
    }
    $svc = Read-ApimResourceStrict -IdPath (Get-ApimServiceId -ResourceGroup $ResourceGroup -ApimName $ApimName) -What "API Management service $ApimName" @read
    if (-not $svc.exists) { return $false }
    foreach ($agent in (Get-DemoAgentServers).Keys) {
        $s = Read-ApimResourceStrict -IdPath (Get-KillSwitchNamedValueId -ResourceGroup $ResourceGroup -ApimName $ApimName -Agent $agent) -What "named value tf-ks-$agent of $ApimName" @read
        if (-not $s.exists) { return $false }
    }
    return $true
}

function Enable-ApimMcpPolicies {
    <#
    .SYNOPSIS Deploys the generated MCP policies (`armed=true`) with the policies module and verifies that each MCP API carries `validate-azure-ad-token`. Returns the verified server names.
    .NOTES    An apply: it runs inside the approved `azd up`. Only after it succeeded may the caller set APIM_KILLSWITCH_READY=true.
    #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName)
    $tpl = Join-Path (Get-DemoRoot) 'infra/modules/apim/apim-mcp-policies.bicep'
    if (-not (Test-Path $tpl)) { throw "Policies module not found: $tpl" }
    $null = Invoke-Az -ArgList @('deployment', 'group', 'create', '--resource-group', $ResourceGroup, '--name', 'apim-mcp-policies-arm', '--template-file', $tpl, '--parameters', "apimName=$ApimName", 'armed=true', '--output', 'none')
    $verified = [System.Collections.Generic.List[string]]::new()
    foreach ($agent in (Get-DemoAgentServers).Keys) {
        foreach ($server in (Get-DemoAgentServers)[$agent]) {
            $p = Invoke-Arm -Method GET -IdPath "$(Get-ApimServiceId -ResourceGroup $ResourceGroup -ApimName $ApimName)/apis/$server/policies/policy?format=rawxml" -ApiVersion $script:ApimMcpApiVersion
            $xml = if ($p -is [string]) { $p } else { [string](Get-PropPath $p 'properties.value') }
            if ($xml -notmatch 'validate-azure-ad-token') { throw "MCP API $server does not carry the generated policy (no validate-azure-ad-token) after arming." }
            $verified.Add($server)
        }
    }
    return @($verified)
}
