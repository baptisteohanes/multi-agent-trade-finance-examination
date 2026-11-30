#requires -Version 7.0
<#
.SYNOPSIS
    azd `predown` hook: guard, snapshot, and (DEV-032) deletion of every Foundry agent BEFORE the account is purged. Operator, subscription and group check, plus a snapshot of the names `postdown` needs after the group is gone.
.DESCRIPTION
    Deviation DEV-120 (declared in the record): architecture §12.5 and cost-and-teardown item 4 say "no predown hook" because the evidence immutability policy does NOT block
    deletion (PR-08, G0 re-run: the group delete succeeded with the unlocked policy and a protected blob present). This hook therefore does NOT touch the immutability policy and
    deletes nothing. It exists because `postdown` runs after the group is deleted and cannot read names from a group that no longer exists:
      * the deployment principal (the interactive MFA operator, `sys.mfa-delete`; or the certificate service principal with DEMO_AUTH_MODE=Spn), the sandbox subscription, and the group's existence are checked;
      *       every resource name and type of the two groups, the Container Apps infrastructure group name, the managed-identity principal IDs and (DEV-092) the ARM id of the resource-group-scope budget
      (it survives the group delete, so postdown deletes it by id) are written to the gitignored
        `.azure/<env>/teardown-snapshot.json` (names and IDs only, no secret).
    DEV-032 (an earlier walking skeleton run): a Foundry account re-created under the SAME deterministic name after `azd down --purge` returned the OLD agents, whose Entra Agent Identity was gone (every call:
    403 AgentIdentityDisabled). So, after the snapshot, this hook deletes EVERY demo agent (all versions) in EVERY project of the account through `Deploy-Agents.ps1 -DeleteAll` (Foundry removes the per-agent
    Entra Agent Identity and blueprint with the agent) and records the result in `.azure/<env>/agents-deleted.json`. A failure is a WARNING, never a stop (the teardown must still run; the next
    Deploy-Agents verifies each stored agent's identity and re-creates it when it is gone). Nothing else is deleted here.
    If the immutability policy ever does block deletion, add the removal here (ARM, unlocked policy only) and record it; the rehearsal decides.
#>
[CmdletBinding()]
param([string]$EnvironmentName, [switch]$SkipAgentDelete)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')

function New-TeardownSnapshot {
    <# Pure shaping of the resource lists into the snapshot object (testable without Azure). #>
    param([string]$Environment, [string]$ResourceGroup, [object[]]$Resources, [object[]]$InfraResources = @(), [string]$InfraGroup, [hashtable]$Principals = @{}, [string]$FoundryAccountName = '', [string[]]$BudgetIds = @())
    return [ordered]@{
        schemaVersion = 1; environment = $Environment; capturedUtc = (Get-UtcStamp); subscriptionId = $script:DemoConst.SubscriptionId; location = $script:DemoConst.Location
        resourceGroup = $ResourceGroup; infrastructureGroup = $InfraGroup
        foundryAccountName = $FoundryAccountName   # DEV-062: the salted account name (FOUNDRY_ACCOUNT_NAME); postdown purges and verifies it by this exact name as well as by prefix and tag
        budgetIds = @($BudgetIds | Where-Object { $_ })   # DEV-092: the ARM id(s) of the resource-group-scope budget, which SURVIVES the group delete; postdown deletes it by id, verify-teardown looks for it by id
        resources = @($Resources | ForEach-Object { [ordered]@{ type = [string]$_.type; name = [string]$_.name } })
        infrastructureResources = @($InfraResources | ForEach-Object { [ordered]@{ type = [string]$_.type; name = [string]$_.name } })
        principals = $Principals
    }
}

function Invoke-PredownAgentDelete {
    <# DEV-032. Deletes every demo agent of every project through Deploy-Agents.ps1 -DeleteAll and records the outcome. Never throws: returns @{ status = 'deleted' | 'none' | 'failed'; detail; recordPath }. #>
    param([Parameter(Mandatory)][string]$Environment, [string]$RecordPath, [string]$DeployAgentsScript = (Join-Path $PSScriptRoot '../agents/Deploy-Agents.ps1'), $Projects)
    $res = @{ status = 'none'; detail = ''; recordPath = $RecordPath }
    if (-not $Projects -or @($Projects.Keys).Count -eq 0) { $res.detail = 'FOUNDRY_PROJECTS is not set in the azd environment: no agent could be listed'; $res.status = 'failed'; Write-Warn "predown: $($res.detail). Stale agents are re-created by the next Deploy-Agents run (identity check)."; return $res }
    try {
        & $DeployAgentsScript -EnvironmentName $Environment -DeleteAll -RecordPath $RecordPath
        $res.status = 'deleted'; $res.detail = 'every demo agent of every project was deleted (all versions)'
    }
    catch {
        $res.status = 'failed'; $res.detail = (Hide-Secrets $_.Exception.Message)
        Write-Warn "predown: deleting the Foundry agents failed: $($res.detail). The teardown goes on. The account will be purged, and a same-named account may return stale agents: the next Deploy-Agents run checks each agent's identity and re-creates it (DEV-033)."
        if ($RecordPath) {
            try { Set-Content -Path $RecordPath -Value (@{ deleteAll = $true; status = 'failed'; error = $res.detail; recordedUtc = (Get-UtcStamp); environment = $Environment } | ConvertTo-Json -Depth 5) -Encoding utf8 } catch { Write-Verbose "agent delete record not written: $($_.Exception.Message)" }
        }
    }
    return $res
}

if ($MyInvocation.InvocationName -ne '.') {
    $h = Initialize-Hook -Hook 'predown' -Environment $EnvironmentName
    $envName = $h.Environment; $rg = $h.ResourceGroup
    Write-HookPlan -Hook 'predown' -Reads @("resource group $rg and its Container Apps infrastructure group", 'managed identity principal IDs (azd environment)') -Items @(
        'delete every demo Foundry agent (all versions) in every project BEFORE the account is purged (DEV-032); nothing else is changed (the immutability policy is not touched, PR-08)',
        "write names, principal IDs and the ARM id of the resource-group budget (it outlives the group) to $(Join-Path (Get-AzdEnvDir $envName) 'teardown-snapshot.json') for postdown"
    )
    if (Test-DemoSpnMode) { Write-Warn 'Deletes run as the certificate service principal: no MFA prompt (sys.mfa-delete covers users only). APIM and the Container Apps environment take tens of minutes to delete.' }
    else { Write-Warn 'Deletes need MFA (sys.mfa-delete): stay at the keyboard. APIM and the Container Apps environment take tens of minutes to delete.' }
    if (-not (Get-DemoResourceGroupExists -Name $rg)) { Write-Step "Resource group $rg does not exist: nothing to guard (postdown will still purge soft-deleted items)."; return }
    $res = @(Invoke-Az -ArgList @('resource', 'list', '--resource-group', $rg, '--query', '[].{type:type,name:name}', '--output', 'json'))
    $infraRg = Get-EnvValue -Name 'CAE_INFRASTRUCTURE_RG' -Default ''
    $infra = @()
    if ($infraRg -and (Get-DemoResourceGroupExists -Name $infraRg)) { $infra = @(Invoke-Az -ArgList @('resource', 'list', '--resource-group', $infraRg, '--query', '[].{type:type,name:name}', '--output', 'json')) }
    $principals = @{}
    foreach ($svc in @(Get-DemoServiceNames) + @('workflow', 'apim', 'ops-runner')) { $p = (Get-DemoIdentity -Service $svc).principalId; if ($p) { $principals["id-$svc"] = $p } }
    $fp = Get-EnvJson -Name 'FOUNDRY_PROJECTS'
    if ($fp) { foreach ($a in $fp.Keys) { $pp = Get-Prop $fp[$a] 'principalId'; if ($pp) { $principals["proj-tf-$a"] = [string]$pp } } }
    $snap = New-TeardownSnapshot -Environment $envName -ResourceGroup $rg -Resources $res -InfraResources $infra -InfraGroup $infraRg -Principals $principals -FoundryAccountName (Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME' -Default '') -BudgetIds (Get-DemoBudgetIds -Environment $envName -ResourceGroup $rg)
    $dir = Get-AzdEnvDir $envName
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    Set-Content -Path (Join-Path $dir 'teardown-snapshot.json') -Value ($snap | ConvertTo-Json -Depth 8) -Encoding utf8
    Write-Step "Snapshot written: $($snap.resources.Count) resources in $rg, $($snap.infrastructureResources.Count) in the infrastructure group, $($principals.Count) principal IDs."
    if ($SkipAgentDelete) { Write-Step 'predown: -SkipAgentDelete: the Foundry agents are left (the next Deploy-Agents run re-creates any whose identity is gone).' }
    else {
        $ad = Invoke-PredownAgentDelete -Environment $envName -RecordPath (Join-Path $dir 'agents-deleted.json') -Projects $fp
        Write-Step "predown: Foundry agents: $($ad.status) ($($ad.detail))."
    }
}
