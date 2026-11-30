#requires -Version 7.0
<#
.SYNOPSIS
    Negative check of the ops-runner isolation: no workload identity can start or alter the `ops-runner` job. READ-ONLY. Dot-sourceable (functions) or run as a script.
.DESCRIPTION
    Only the operator holds `Microsoft.App/jobs/start/action` (through Owner or Contributor on the group). This script lists, for every workload principal of the deployment (11 user-assigned
    identities and the 6 Foundry project identities), the Azure role assignments that apply to the job's scope (subscription, group, job), reads each role definition and reports every
    role whose Actions allow `Microsoft.App/jobs/start/action` or `Microsoft.App/jobs/write` (or `/delete`) and are not cancelled by NotActions. Expected result: none.
    A verifier or application identity that tries to start the job gets 403; this check proves the cause (no role) without starting anything.
#>
[CmdletBinding()]
param([string]$EnvironmentName)
Set-StrictMode -Version Latest

function Test-ActionPattern {
    <# Azure RBAC wildcard match: `*` matches any run of characters; case-insensitive. #>
    param([Parameter(Mandatory)][string]$Pattern, [Parameter(Mandatory)][string]$Action)
    $rx = '^' + ([regex]::Escape($Pattern).Replace('\*', '.*')) + '$'
    return [bool]($Action -match "(?i)$rx")
}

function Test-RoleGrantsAction {
    <# $Role has Actions and NotActions (strings). Returns $true when some Action matches and no NotAction does. #>
    param([Parameter(Mandatory)]$Role, [Parameter(Mandatory)][string]$Action)
    $allowed = @(@(Get-Prop $Role 'actions' @()) | Where-Object { $_ -and (Test-ActionPattern -Pattern $_ -Action $Action) }).Count -gt 0
    $denied = @(@(Get-Prop $Role 'notActions' @()) | Where-Object { $_ -and (Test-ActionPattern -Pattern $_ -Action $Action) }).Count -gt 0
    return ($allowed -and -not $denied)
}

function Test-ScopeAppliesToJob {
    param([Parameter(Mandatory)][string]$Scope, [Parameter(Mandatory)][string]$JobId)
    if ($Scope -eq '/') { return $true }
    return ($JobId.TrimEnd('/') -ieq $Scope.TrimEnd('/') -or $JobId.StartsWith($Scope.TrimEnd('/') + '/', [StringComparison]::OrdinalIgnoreCase))
}

function Get-JobControlViolations {
    <#
    .SYNOPSIS Returns @(@{ principal; role; scope; action }) for every assignment that lets the principal start, write or delete the job. Empty = isolated.
    .PARAMETER Assignments  @(@{ roleDefinitionId; scope }) of one principal.
    .PARAMETER RoleDefinitions  hashtable roleDefinitionId -> @{ roleName; actions; notActions }.
    #>
    param([Parameter(Mandatory)][string]$Principal, [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Assignments, [Parameter(Mandatory)][hashtable]$RoleDefinitions, [Parameter(Mandatory)][string]$JobId)
    $actions = @('Microsoft.App/jobs/start/action', 'Microsoft.App/jobs/write', 'Microsoft.App/jobs/delete')
    $out = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($a in $Assignments) {
        if (-not (Test-ScopeAppliesToJob -Scope ([string]$a.scope) -JobId $JobId)) { continue }
        $def = $RoleDefinitions[[string]$a.roleDefinitionId]
        if (-not $def) { continue }
        foreach ($act in $actions) { if (Test-RoleGrantsAction -Role $def -Action $act) { $out.Add(@{ principal = $Principal; role = [string]$def.roleName; scope = [string]$a.scope; action = $act }) } }
    }
    return @($out)
}

if ($MyInvocation.InvocationName -ne '.') {
    $ErrorActionPreference = 'Stop'
    . (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
    $h = Initialize-Hook -Hook 'Test-OpsRunnerIsolation' -Environment $EnvironmentName
    $jobName = Get-EnvValue -Name 'OPS_RUNNER_JOB_NAME' -Default "job-ops-runner-$($h.Environment)"
    $jobId = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$($h.ResourceGroup)/providers/Microsoft.App/jobs/$jobName"
    Write-HookPlan -Hook 'Test-OpsRunnerIsolation' -Reads @('role assignments and role definitions of the workload identities') -Items @('change nothing; report any role that lets a workload start or alter the ops-runner job')
    $principals = [ordered]@{}
    foreach ($svc in @(Get-DemoServiceNames) + @('workflow', 'apim', 'ops-runner')) { $p = (Get-DemoIdentity -Service $svc).principalId; if ($p) { $principals["id-$svc"] = $p } }
    $fp = Get-EnvJson -Name 'FOUNDRY_PROJECTS'
    if ($fp) { foreach ($a in $fp.Keys) { $pp = Get-Prop $fp[$a] 'principalId'; if ($pp) { $principals["proj-tf-$a"] = [string]$pp } } }
    if ($principals.Count -eq 0) { throw 'No workload principal IDs in the azd environment (ID_*_PRINCIPAL_ID, FOUNDRY_PROJECTS): provision first.' }
    $defs = @{}; $violations = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($name in $principals.Keys) {
        $ra = @(Invoke-Az -ArgList @('role', 'assignment', 'list', '--assignee', $principals[$name], '--all', '--include-inherited', '--query', '[].{roleDefinitionId:roleDefinitionId,scope:scope}', '--output', 'json') | Where-Object { $_ })
        foreach ($a in $ra) {
            $rid = [string]$a.roleDefinitionId
            if (-not $defs.ContainsKey($rid) -and (Test-ScopeAppliesToJob -Scope ([string]$a.scope) -JobId $jobId)) {
                $d = Invoke-Arm -Method GET -IdPath $rid -ApiVersion $script:RbacApiVersion
                $perm = @(Get-PropPath $d 'properties.permissions') | Select-Object -First 1
                $defs[$rid] = @{ roleName = [string](Get-PropPath $d 'properties.roleName'); actions = @(Get-Prop $perm 'actions' @()); notActions = @(Get-Prop $perm 'notActions' @()) }
            }
        }
        foreach ($v in (Get-JobControlViolations -Principal $name -Assignments $ra -RoleDefinitions $defs -JobId $jobId)) { $violations.Add($v) }
    }
    Write-Step "Checked $($principals.Count) workload principals against $jobName."
    if ($violations.Count -gt 0) {
        foreach ($v in $violations) { Write-Host "  VIOLATION $($v.principal): $($v.role) at $($v.scope) allows $($v.action)" -ForegroundColor Red }
        throw "$($violations.Count) workload role assignment(s) can control the ops-runner job. Remove them: only the deployment principal (the operator, or the deployer service principal that holds Owner, ADR-007) may start it."
    }
    Write-Step 'PASS: no workload identity holds a role that can start, alter or delete the ops-runner job.'
}
