#requires -Version 7.0
<#
.SYNOPSIS
    the implementation: creates the Foundry project connections and deploys the agent versions to their own projects (operator side, no data-plane access to SQL, Key Vault or Blob).
.DESCRIPTION
    Builds a NON-SECRET config from the azd environment (FOUNDRY_PROJECTS map, FOUNDRY_ACCOUNT_NAME, APIM_NAME, APIM_MCP_ENDPOINTS, ...), prepares a gitignored Python venv under
    Demo/.build/agents-venv (PyYAML and requests only), and runs Demo/scripts/agents/deploy_agents.py. Called by the postdeploy hook with DEMO_AGENTS; the walking skeleton deploys
    only `extraction`:    ./Deploy-Agents.ps1 -EnvironmentName dev -Agents extraction

    Per agent: preflight (model deployment type GlobalStandard accepted, NoAutoUpgrade, guardrail exists, the deployment principal holds Foundry User by role ID, the project identity holds its Tools.*
    role), one connection per MCP server in the agent's own project (`conn-<agent>-<server>`, ProjectManagedIdentity, audience api://tf-agent-tools-demo), a 120 s propagation wait after a
    change, `create_version` only when the definition hash changed, tracing link to the shared Application Insights (unless -NoTracing), and a read-only verification of the APIM allow-list.
    The `tf-ks-*` named values are only read. Idempotent. Needs the interactive MFA operator, or (DEMO_AUTH_MODE=Spn) the certificate service principal tf-demo-deployer-<env>: the script signs
    it in itself, the Python helper then takes its tokens from `az account get-access-token`, and `operatorObjectId` is the service principal's object ID (Foundry User is assigned to it by Bicep with
    principalType ServicePrincipal). No key, token or secret is written to disk or output.
.PARAMETER DeleteAll
    DEV-032: deletes EVERY demo agent (all versions, so Foundry also removes the per-agent Entra Agent Identity) in EVERY project of the account and exits. The predown hook uses it BEFORE `azd down --purge`:
    a Foundry account re-created under the same name returns the old agents, whose identity is gone (403 AgentIdentityDisabled). -RecordPath writes the result (names and statuses only).
.PARAMETER NoSmoke
    Skip the one Responses call per agent after the deploy (it detects 403 AgentIdentityDisabled and re-creates the agent).
.PARAMETER NoSchemaSmoke
    RC-1/HP-1: skip the schema probe that follows the smoke call. For each agent tool with an array-of-objects parameter the deploy reads the imported tool schema (mcp_list_tools) in a no-tool-call Responses answer; if an element property is missing or a required name is undefined (Foundry dropped `fields[].bbox`), the deploy fails.
.PARAMETER Agents
    `all` or a comma-separated subset of: extraction, examination, sharia, screening, release, supervisor.
.PARAMETER NoReadyCheck
    DEV-062: skip the data-plane readiness gate. By default no connection or agent is written before the project's Foundry data plane has answered 5 reads in a row over at least 60 s (a re-created account
    flapped between ready and not ready for over an hour in an earlier run).
.PARAMETER ReadyWaitSeconds
    Longest wait for that gate and for "project not found" answers (default 900, or the operator's TF_AGENTS_READY_WAIT_S).
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName,
    [string]$Agents = 'all',
    [switch]$DryRun,
    [switch]$Force,
    [switch]$SkipConnections,
    [switch]$NoTracing,
    [switch]$VerifyOnly,
    [switch]$NoSmoke,
    [switch]$NoSchemaSmoke,
    [switch]$DeleteAll,
    [string]$RecordPath,
    [int]$PropagationSeconds = 120,
    [switch]$NoReadyCheck,
    [int]$ReadyWaitSeconds = 0
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')

function New-AgentDeployConfig {
    <# Pure shaping of the azd values into the config of deploy_agents.py (testable without Azure). #>
    param([Parameter(Mandatory)][hashtable]$Values, [string]$OperatorObjectId, [string]$ToolsServicePrincipalId, [string]$AppInsightsResourceId)
    $cfg = [ordered]@{
        subscriptionId = $script:DemoConst.SubscriptionId
        resourceGroup = [string]$Values.ResourceGroup
        foundryAccountName = [string]$Values.FoundryAccountName
        projects = $Values.Projects
        apimName = [string]$Values.ApimName
        apimGatewayUrl = [string]$Values.ApimGatewayUrl
        apimMcpEndpoints = $Values.ApimMcpEndpoints
        operatorObjectId = $OperatorObjectId
        toolsServicePrincipalId = $ToolsServicePrincipalId
        toolsAudience = $(if ($Values.ContainsKey('ToolsAudience')) { [string]$Values.ToolsAudience } else { '' })
        appInsightsResourceId = $AppInsightsResourceId
        # DEV-002: the CLIENT ID of the tools app joins the audience in the agent's tools-binding fingerprint (a stored agent or connection bound to another tools app is re-created)
        toolsClientId = $(if ($Values.ContainsKey('ToolsClientId')) { [string]$Values.ToolsClientId } else { '' })
        # workspace customer ID: lets a refused smoke call quote the APIM-side cause (ApiManagementGatewayLogs); optional
        logAnalyticsWorkspaceId = $(if ($Values.ContainsKey('LogAnalyticsWorkspaceId')) { [string]$Values.LogAnalyticsWorkspaceId } else { '' })
    }
    return $cfg
}

if ($MyInvocation.InvocationName -ne '.') {
    $h = Initialize-Hook -Hook 'Deploy-Agents' -Environment $EnvironmentName
    $envName = $h.Environment; $rg = $h.ResourceGroup
    $known = @((Get-DemoAgentServers).Keys)
    $names = if ($Agents -eq 'all') { $known } else { @($Agents.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
    foreach ($n in $names) { if ($n -notin $known) { throw "Unknown agent '$n'. Known: $($known -join ', ')." } }
    Write-HookPlan -Hook 'Deploy-Agents' -Reads @('FOUNDRY_PROJECTS, FOUNDRY_ACCOUNT_NAME, APIM_NAME, APIM_MCP_ENDPOINTS (azd outputs)', 'Demo/src/agents/build/out') -Items @(
        "agents: $($names -join ', ')$(if ($DryRun) { ' (DRY RUN: preflight and plan only)' } elseif ($VerifyOnly) { ' (verify only)' })",
        'one Foundry project connection per MCP server in each agent''s own project (conn-<agent>-<server>, ProjectManagedIdentity, audience = ENTRA_TOOLS_APP_ID_URI)',
        'a new agent version only if the definition changed; the tf-ks-* named values are only read',
        $(if ($NoTracing) { 'no tracing link (-NoTracing)' } else { 'link each project to the shared Application Insights (best effort)' })
    )
    if ($DeleteAll) { $names = @($known) }
    $projects = Get-EnvJson -Name 'FOUNDRY_PROJECTS' -Required
    $endpoints = Get-EnvJson -Name 'APIM_MCP_ENDPOINTS'
    $manifest = Read-EntraManifest -Environment $envName
    $toolsSp = Find-EntraManifestEntry -Manifest $manifest -Kind 'servicePrincipal' -LogicalName 'tools'
    $appi = ''
    $r = Invoke-Az -ArgList @('resource', 'list', '--resource-group', $rg, '--resource-type', 'microsoft.insights/components', '--query', '[0].id', '--output', 'tsv') -AllowFail -Text
    if (-not (Test-AzFailed $r)) { $appi = [string]$r }
    $cfg = New-AgentDeployConfig -Values @{
        ResourceGroup = $rg; FoundryAccountName = (Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME' -Required); Projects = $projects; ApimName = (Get-EnvValue -Name 'APIM_NAME' -Default '')
        ApimGatewayUrl = (Get-EnvValue -Name 'APIM_GATEWAY_URL' -Default ''); ApimMcpEndpoints = $endpoints
        ToolsAudience = (Get-EnvValue -Name 'ENTRA_TOOLS_APP_ID_URI' -Default '')
        ToolsClientId = (Get-EnvValue -Name 'ENTRA_TOOLS_CLIENT_ID' -Default '')
        LogAnalyticsWorkspaceId = (Get-EnvValue -Name 'LOG_ANALYTICS_WORKSPACE_ID' -Default '')
    } -OperatorObjectId $h.Operator.oid -ToolsServicePrincipalId $(if ($toolsSp) { [string]$toolsSp.id } else { '' }) -AppInsightsResourceId $appi

    # managed hook venv (PyYAML and requests, hash-locked; created on demand by Initialize-HookPython, DEV-021)
    $py = Initialize-HookPython
    $cfgFile = Join-Path ([IO.Path]::GetTempPath()) ("cs22-agents-" + [guid]::NewGuid().ToString('N') + '.json')
    try {
        Set-Content -Path $cfgFile -Value ($cfg | ConvertTo-Json -Depth 10) -Encoding utf8   # IDs and URLs only: no secret
        $pyArgs = @((Join-Path $PSScriptRoot 'deploy_agents.py'), '--config', $cfgFile, '--agents', ($names -join ','), '--propagation-seconds', "$PropagationSeconds")
        if ($DryRun) { $pyArgs += '--dry-run' }
        if ($Force) { $pyArgs += '--force' }
        if ($SkipConnections) { $pyArgs += '--skip-connections' }
        if ($VerifyOnly) { $pyArgs += '--verify-only' }
        if (-not $NoTracing) { $pyArgs += '--link-tracing' }
        if ($NoSmoke) { $pyArgs += '--no-smoke' }
        if ($NoSchemaSmoke) { $pyArgs += '--no-schema-smoke' }
        if ($DeleteAll) { $pyArgs = @((Join-Path $PSScriptRoot 'deploy_agents.py'), '--config', $cfgFile, '--delete-all'); if ($DryRun) { $pyArgs += '--dry-run' } }
        else {
            # DEV-062: the readiness gate (N consecutive good data-plane reads over a window) and its bounded wait; the Python default is 5 reads over 60 s, at most 900 s (TF_AGENTS_READY_WAIT_S)
            if ($NoReadyCheck) { $pyArgs += '--no-ready-check' }
            if ($ReadyWaitSeconds -gt 0) { $pyArgs += @('--ready-wait-seconds', "$ReadyWaitSeconds") }
        }
        # DEV-005: classical TLS key-exchange groups for this Python child process only (OPENSSL_CONF + TF_TLS_GROUPS); az, azd and the rest keep their own TLS configuration
        $tls = Set-TfTlsEnvironment
        try { $lines = & $py @pyArgs; $code = $LASTEXITCODE }
        finally { Restore-TfTlsEnvironment -State $tls }
    }
    finally { Remove-Item $cfgFile -Force -ErrorAction SilentlyContinue }
    foreach ($l in @($lines)) { Write-Host (Hide-Secrets $l) }
    if ($DeleteAll) {
        $rec = $null
        foreach ($l in @($lines)) { try { $j = $l | ConvertFrom-Json -AsHashtable -Depth 20; if ($j -is [hashtable] -and $j.ContainsKey('deleteAll')) { $rec = $j } } catch { } }
        if ($RecordPath -and $rec) {
            $rec.recordedUtc = Get-UtcStamp; $rec.environment = $envName
            $rd = Split-Path -Parent $RecordPath; if ($rd -and -not (Test-Path $rd)) { New-Item -ItemType Directory -Force -Path $rd | Out-Null }
            Set-Content -Path $RecordPath -Value ($rec | ConvertTo-Json -Depth 20) -Encoding utf8
        }
        if ($code -ne 0) { throw "deploy_agents.py --delete-all: $(if ($rec) { "$($rec.failed) agent(s) could not be deleted" } else { "exit $code" }). See the lines above." }
        Write-Step "Foundry agents deleted: $(if ($rec) { $rec.deleted } else { '?' }) (all versions, every project)."
        return
    }
    if ($code -ne 0) { throw "deploy_agents.py failed (exit $code). See the lines above." }
    Write-Step "Agents deployed or verified: $($names -join ', ')."
}
