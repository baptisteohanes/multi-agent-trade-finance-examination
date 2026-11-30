#requires -Version 7.0
<#
.SYNOPSIS
    azd `postprovision` hook: Foundry blocklist items, ClamAV pin check, ops-runner image, app roles, SQL through the in-VNet job, kill-switch values and roles, MCP policy arming, flags.
.DESCRIPTION
    Order (the contract and Demo/azure.yaml; every step idempotent; fresh `az` token per call so the MFA session cannot expire mid-hook):
      0. Foundry blocklist items (DEV-012): one ARM PUT per item of infra/modules/ai/guardrails/bl-tipping-off.json that is missing or differs, then a
         list read-back. Bicep declares the blocklist and the RAI policies but not the items (what-if cannot read them). FIRST, so the guardrail is
         complete before anything else runs and long before postdeploy deploys the agents.
      0b. MCP tool sets (DEV-113): READ-ONLY, fail-closed. Every MCP server must expose exactly the tools of src/agents/build/out (tool-catalogue.json and openapi/*);
         otherwise the hook stops with the missing and unexpected tools listed, before postdeploy can create agents against an incomplete server (lib/ApimMcpTools.ps1).
         DEV-114: compared by displayName and operation (the server's mcpTools is the only writer; the RP may generate a tool's resource name), and a tool carried by two
         entities fails too (remedy: lib/Remove-DemoMcpDuplicateTools.ps1, plan then -Apply under the gate).
      1. ClamAV (DEV-065): READ-ONLY check that the pinned digest of infra/clamav-image.json is in the estate ACR (`az acr repository show --image clamav/clamav@<digest>`).
         The import itself is done by PREPROVISION before the first provision; this hook imports nothing, never pulls Docker Hub and never rewrites CLAMAV_IMAGE_DIGEST.
      2. ops-runner: stage the context, `az acr build` (explicit context and --file relative to it, G0 D11), point the job at the image BY DIGEST, OPS_RUNNER_EXISTS=true.
      3. App roles (Graph, by the operator): Svc.* to the identities of interfaces section 3 (Svc.Apim to ID_APIM_PRINCIPAL_ID) and Tools.<Agent> to each FOUNDRY_PROJECTS[agent].principalId.
         Also adds the deployed workbench origin to the SPA redirect URIs.
      4. SQL through Invoke-OpsRunner -Mode schema,sql-users,sql-ping: EVERY NNN_*.sql in name order then ext/<phase>, contained users by SID (type E) for the nine compute identities,
         grants, one warm ping. No operator IP firewall rule exists or is added; nothing opens a public path to SQL, Key Vault or Storage.
      5. Kill switch values tf-ks-<agent> x6: GET, create ONLY if absent with the value `running`, poll every 5 s up to 90 s (G0 D22). An existing `stopped` value is never touched.
      6. KILLSWITCH_WRITER_ROLE_ID (tf-killswitch-writer) to ID_WORKFLOW_PRINCIPAL_ID at each of the six named-value scopes.
      7. If APIM_POLICY_MODE is `bootstrap`: deploy infra/modules/apim/apim-mcp-policies.bicep with armed=true and verify validate-azure-ad-token on every MCP API.
      8. Only after step 7: APIM_KILLSWITCH_READY=true and APIM_POLICY_MODE=generated.
    The first MCP calls answer 503 (bootstrap) until step 7 has run, so agent tests run after this hook.
#>
[CmdletBinding()]
param([string]$EnvironmentName, [switch]$PlanOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/ApimKillSwitch.ps1')
. (Join-Path $PSScriptRoot 'lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot 'lib/OpsRunnerImage.ps1')
. (Join-Path $PSScriptRoot 'lib/FoundryGuardrails.ps1')
. (Join-Path $PSScriptRoot 'lib/ApimMcpTools.ps1')
. (Join-Path $PSScriptRoot 'acr/AcrClamAv.ps1')

$h = Initialize-Hook -Hook 'postprovision' -Environment $EnvironmentName
$envName = $h.Environment; $rg = $h.ResourceGroup
$acr = Get-EnvValue -Name 'AZURE_CONTAINER_REGISTRY_NAME' -Required
$loginServer = Get-EnvValue -Name 'AZURE_CONTAINER_REGISTRY_ENDPOINT' -Required
$jobName = Get-EnvValue -Name 'OPS_RUNNER_JOB_NAME' -Required
$apim = Get-EnvValue -Name 'APIM_NAME' -Required
$policyMode = Get-EnvValue -Name 'APIM_POLICY_MODE' -Default 'bootstrap'
$writerRole = Get-EnvValue -Name 'KILLSWITCH_WRITER_ROLE_ID' -Required
$projects = Get-EnvJson -Name 'FOUNDRY_PROJECTS' -Required
$foundryAccount = Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME' -Required
$blocklistSource = Read-FoundryBlocklistSource

Write-HookPlan -Hook 'postprovision' -Reads @("outputs of the deployment in $rg", 'the Entra manifest', "infra/modules/ai/guardrails/bl-tipping-off.json ($(@($blocklistSource.items).Count) items)") -Items @(
    "write the missing or changed items of blocklist $($blocklistSource.name) on $foundryAccount (ARM PUT per item) and verify them by a list read-back",
    "verify (read-only, fail-closed) that every MCP server of $apim exposes exactly the tools of src/agents/build/out, one entity per tool (DEV-113, DEV-114)",
    "verify (read-only) that the pinned ClamAV digest of clamav-image.json is in $acr (imported by preprovision; nothing is imported here)",
    "build the ops-runner image in $acr (az acr build), point job $jobName at it by digest, set OPS_RUNNER_EXISTS=true",
    'grant Svc.* app roles to 8 managed identities and Tools.<Agent> to the 6 Foundry project identities (tenant-wide app role assignments)',
    'start the ops-runner job: schema (all NNN_*.sql, then ext/<phase>), sql-users (9 contained users by SID, grants), sql-ping',
    "create the six tf-ks-<agent> named values in $apim ONLY if absent (value running); never overwrite an existing value",
    "assign tf-killswitch-writer to id-workflow at each tf-ks-* named value",
    $(if ($policyMode -eq 'bootstrap') { 'deploy the generated MCP policies (armed=true) and verify them' } else { 'MCP policies already generated: verify only' }),
    'set APIM_KILLSWITCH_READY=true and APIM_POLICY_MODE=generated after the policies are verified'
)
if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }

# ---- 0. Foundry blocklist items (DEV-012; before anything else and before postdeploy deploys the agents) ------------------------------
$bl = Set-FoundryBlocklistItems -ResourceGroup $rg -AccountName $foundryAccount
Write-Step "blocklist $($bl.blocklist): $($bl.total) items verified (created $($bl.created), updated $($bl.updated), unchanged $($bl.unchanged), not in source $(@($bl.extra).Count))."

# ---- 0b. MCP tool sets (DEV-113; read-only, fail-closed, before anything can deploy agents against an incomplete server) --------------
$mt = Assert-DemoMcpToolSets -ResourceGroup $rg -ApimName $apim
Write-Step "MCP tool sets verified: $($mt.tools) tools on $($mt.servers) servers, exactly the build output (src/agents/build/out); one entity per tool ($($mt.entities) entities, no duplicate)."

# ---- 1. ClamAV pin check (read-only; preprovision imported it, DEV-065) ----------------------------------------------------------
$clam = Assert-DemoClamAvPinned -AcrName $acr
Write-Step "ClamAV pinned image $($clam.digest) present in $acr (verified read-only; imported by preprovision)."

# ---- 2. ops-runner image ----------------------------------------------------------------------------------------------------------
$img = Build-OpsRunnerImage -AcrName $acr -LoginServer $loginServer
$changed = Set-OpsRunnerJobImage -ResourceGroup $rg -JobName $jobName -Image $img.Image
Write-Step "ops-runner image $($img.Tag) (built: $($img.Built); job updated: $changed); payload parts present: $(($img.Context.Present.GetEnumerator() | Sort-Object Name | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ', ')"
if ((Get-EnvValue -Name 'OPS_RUNNER_EXISTS' -Default 'false') -ne 'true') { Set-AzdEnvValue -Name 'OPS_RUNNER_EXISTS' -Value 'true' -Environment $envName }

# ---- 3. app roles -----------------------------------------------------------------------------------------------------------------
$manifest = Read-EntraManifest -Environment $envName
$platformSp = Find-EntraManifestEntry -Manifest $manifest -Kind 'servicePrincipal' -LogicalName 'platform'
$toolsSp = Find-EntraManifestEntry -Manifest $manifest -Kind 'servicePrincipal' -LogicalName 'tools'
if (-not $platformSp -or -not $toolsSp) { throw "The Entra manifest $(Get-EntraManifestPath $envName) has no platform or tools service principal. Run the preprovision hook first." }
$grants = [System.Collections.Generic.List[hashtable]]::new()
foreach ($role in (Get-DemoSvcRoleMap).Keys) {
    foreach ($svc in (Get-DemoSvcRoleMap)[$role]) {
        $id = Get-DemoIdentity -Service $svc
        if (-not $id.principalId) { throw "ID_$($svc.ToUpperInvariant().Replace('-', '_'))_PRINCIPAL_ID is missing from the azd environment (deployment output)." }
        $grants.Add(@{ resource = $platformSp.id; principal = $id.principalId; role = $role; label = "$role -> id-$svc" })
    }
}
foreach ($agent in (Get-DemoAgentServers).Keys) {
    $p = Get-Prop $projects $agent
    if (-not $p -or -not (Get-Prop $p 'principalId')) { throw "FOUNDRY_PROJECTS has no principalId for agent '$agent'." }
    $cap = $agent.Substring(0, 1).ToUpperInvariant() + $agent.Substring(1)
    $grants.Add(@{ resource = $toolsSp.id; principal = [string]$p.principalId; role = "Tools.$cap"; label = "Tools.$cap -> proj-tf-$agent" })
}
foreach ($g in $grants) {
    # a freshly created managed identity can take a minute to appear in the directory: retry the grant
    $ok = Wait-Until -What $g.label -TimeoutSeconds 240 -IntervalSeconds 15 -Condition { Grant-DemoAppRole -Environment $envName -ResourceSpId $g.resource -PrincipalSpId $g.principal -RoleValue $g.role }
    if (-not $ok) { throw "App role grant failed: $($g.label)" }
}
Write-Step "$($grants.Count) app role assignments in place."
$wbUri = Get-EnvValue -Name 'SERVICE_WORKBENCH_URI' -Default ''
if ($wbUri) { Set-DemoWorkbenchRedirectUris -Environment $envName -WorkbenchUri $wbUri }

# ---- 4. SQL through the in-VNet job -----------------------------------------------------------------------------------------------
$identities = [ordered]@{}
foreach ($svc in (Get-DemoSqlIdentityNames)) {
    $id = Get-DemoIdentity -Service $svc
    if (-not $id.clientId) { throw "ID_$($svc.ToUpperInvariant().Replace('-', '_'))_CLIENT_ID is missing from the azd environment." }
    $identities["id-$svc-$envName"] = $id.clientId
}
$run = $null
for ($attempt = 1; $attempt -le 3; $attempt++) {
    try {
        $run = Invoke-OpsRunner -Mode 'schema', 'sql-users', 'sql-ping' -Arguments @{ env = $envName; identities = $identities } -TimeoutSeconds 1200
        if ($run.Status -eq 'Succeeded' -and $run.Result) { break }
        $logFail = Get-LogReadFailureText -State (Get-Prop $run 'LogRead')   # DEV-073: a refused Log Analytics read is named, not reported as ingestion delay
        Write-Warn "ops-runner attempt $attempt did not produce a result (status $($run.Status)): $(if ($logFail) { $logFail } else { 'the first run can wait for AcrPull and Log Analytics' }). Retrying in 60 s."
    }
    catch { Write-Warn "ops-runner attempt $attempt failed: $($_.Exception.Message)" ; if ($attempt -eq 3) { throw } }
    Start-Sleep -Seconds 60
}
$result = Assert-OpsResult -Run $run -What 'ops-runner schema,sql-users,sql-ping'
if (-not $result) { throw "The ops-runner execution succeeded but its result line could not be read from Log Analytics (run $($run.RunId)). $(Get-LogReadFailureText -State (Get-Prop $run 'LogRead')) Re-run the hook after the ingestion delay; it is idempotent." }
$counts = Get-Prop $result 'counts' @{}
Write-Step "SQL ready (run $($run.RunId); start in $($run.RequestToStartSec) s, execution $($run.DurationSec) s): $(($counts.GetEnumerator() | Sort-Object Name | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ', ')"

# ---- 5. kill switch values ---------------------------------------------------------------------------------------------------------
$ks = Initialize-KillSwitchValues -ResourceGroup $rg -ApimName $apim
Write-Step "kill switch values: $(($ks.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ', ')"

# ---- 6. writer role ----------------------------------------------------------------------------------------------------------------
$wfPrincipal = (Get-DemoIdentity -Service 'workflow').principalId
if (-not $wfPrincipal) { throw 'ID_WORKFLOW_PRINCIPAL_ID is missing from the azd environment.' }
$n = Grant-KillSwitchWriterRoles -ResourceGroup $rg -ApimName $apim -WorkflowPrincipalId $wfPrincipal -RoleId $writerRole
Write-Step "tf-killswitch-writer assigned at $n named-value scopes."

# ---- 7. arm the MCP policies --------------------------------------------------------------------------------------------------------
if ($policyMode -eq 'bootstrap') { $verified = Enable-ApimMcpPolicies -ResourceGroup $rg -ApimName $apim; Write-Step "MCP policies armed and verified on $(@($verified).Count) MCP APIs." }
else { Write-Step 'APIM_POLICY_MODE is already generated: policies come from Bicep.' }

# ---- 8. flags (only after the policies were verified) ---------------------------------------------------------------------------------
if ((Get-EnvValue -Name 'APIM_KILLSWITCH_READY' -Default 'false') -ne 'true') { Set-AzdEnvValue -Name 'APIM_KILLSWITCH_READY' -Value 'true' -Environment $envName }
if ((Get-EnvValue -Name 'APIM_POLICY_MODE' -Default '') -ne 'generated') { Set-AzdEnvValue -Name 'APIM_POLICY_MODE' -Value 'generated' -Environment $envName }
Write-Step 'postprovision done.'
