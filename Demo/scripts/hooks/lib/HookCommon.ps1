#requires -Version 7.0
<#
.SYNOPSIS
    Shared helpers of the CS22 demo azd hooks. Dot-source this file; it defines functions only.
.DESCRIPTION
    Builds on Demo/scripts/entra/lib (tenant guard, REST wrappers, Entra manifest). Every hook:
      * runs as the interactive MFA operator (plan D17) by default, or as the certificate service principal `tf-demo-deployer-<env>` with DEMO_AUTH_MODE=Spn (no MFA prompt; Demo/scripts/identity);
        a fresh `az` token is requested per call, so a long hook never outlives the session (Get-AzToken),
      * refuses to run in the wrong tenant or subscription (Connect-DemoContext),
      * prints what it will change BEFORE it changes anything (Write-HookPlan),
      * is idempotent, and
      * never reaches SQL, Blob or Key Vault data planes from this machine: those steps go through Invoke-OpsRunner (the in-VNet job).
    The hook contract (environment keys, outputs, order) is the "What the hooks must provide" section of
    an internal project record; the ops-runner contract is Demo/docs/architecture/interfaces.md section 20.
#>
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../../entra/lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot '../../entra/lib/EntraApps.ps1')
. (Join-Path $PSScriptRoot '../../entra/lib/EntraRemoval.ps1')
. (Join-Path $PSScriptRoot 'TlsGroups.ps1')   # DEV-005: Set-TfTlsEnvironment / Restore-TfTlsEnvironment around every operator-side Python client
$script:ArmBase = 'https://management.azure.com'
$script:ApimApiVersion = '2024-05-01'
$script:ApimMcpApiVersion = '2025-09-01-preview'
$script:RbacApiVersion = '2022-04-01'
$script:BudgetApiVersion = '2023-05-01'

function Get-DemoServiceNames { return @('workbench', 'approval-service', 'docs-service', 'mcp-adapters', 'sim-trade-finance', 'sim-core-banking', 'sim-screening', 'sim-payment-hub') }

function Get-DemoAgentServers {
    <# Agent -> its MCP servers (interfaces section 9). One kill switch per agent covers all of the agent's servers. #>
    return [ordered]@{
        extraction  = @('mcp-tf-extraction')
        examination = @('mcp-tf-examination')
        sharia      = @('mcp-tf-sharia')
        screening   = @('mcp-tf-screening', 'mcp-tf-screening-actions')
        release     = @('mcp-tf-release', 'mcp-tf-release-actions')
        supervisor  = @('mcp-tf-supervisor')
    }
}

function Get-DemoSvcRoleMap {
    <# interfaces section 3: which identity holds which Svc.* role on tf-platform-demo (logical identity names = `id-<name>-<env>`). #>
    return [ordered]@{
        'Svc.Apim'        = @('apim')
        'Svc.Adapters'    = @('mcp-adapters')
        'Svc.Workflow'    = @('workflow')
        'Svc.Workbench'   = @('workbench')
        'Svc.BankSystems' = @('sim-trade-finance', 'sim-core-banking', 'sim-screening', 'sim-payment-hub')
        'Svc.Approval'    = @('approval-service')
        'Svc.Docs'        = @('docs-service')
    }
}

function Get-DemoSqlIdentityNames {
    <# The nine compute identities that get a contained SQL user (interfaces section 12.2, row "all 9 compute identities"). APIM has no SQL access; id-ops-runner is the SQL admin. #>
    return @('workbench', 'approval-service', 'docs-service', 'mcp-adapters', 'sim-trade-finance', 'sim-core-banking', 'sim-screening', 'sim-payment-hub', 'workflow')
}

# ---------------------------------------------------------------------------------------------------------------
# azd environment
# ---------------------------------------------------------------------------------------------------------------
function Import-AzdEnvironment {
    <# azd puts the environment values into the hook process. When a hook script is run by hand, load them with `azd env get-values` (only keys that are not set yet). #>
    param([string]$Environment)
    if ($env:AZURE_ENV_NAME -and $env:AZURE_ENV_NAME.Length -gt 0 -and -not $Environment) { return }
    $azd = Get-Command azd -ErrorAction SilentlyContinue
    if (-not $azd) { if ($Environment) { $env:AZURE_ENV_NAME = $Environment; return } throw 'AZURE_ENV_NAME is not set and azd is not on PATH. Run the hook through azd, or set AZURE_ENV_NAME and the azd values.' }
    $a = @('env', 'get-values'); if ($Environment) { $a += @('-e', $Environment) }
    # DEV-108: azd finds the project (azure.yaml) from the CURRENT folder, so a script started from the repository root or any other folder failed. Run it from the Demo/ project root.
    $lines = $null; $exit = 0
    Push-Location -LiteralPath (Get-DemoRoot)
    try { $lines = & azd @a 2>$null; $exit = $LASTEXITCODE } finally { Pop-Location }
    if ($exit -ne 0) { throw 'azd env get-values failed: is an azd environment selected? (azd is run from the Demo/ project folder, whatever the current folder is.)' }
    foreach ($l in @($lines)) {
        if ($l -match '^([A-Z][A-Z0-9_]*)=(.*)$') {
            $k = $Matches[1]; $v = $Matches[2]
            if ($v.StartsWith('"')) { try { $v = $v | ConvertFrom-Json } catch { $v = $v.Trim('"') } }
            if (-not [Environment]::GetEnvironmentVariable($k)) { Set-Item -Path "Env:$k" -Value ([string]$v) }
        }
    }
}

function Get-EnvValue {
    param([Parameter(Mandatory)][string]$Name, [string]$Default, [switch]$Required)
    $v = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrEmpty($v)) {
        if ($Required) { throw "azd environment value $Name is missing. Provision first, or set it with 'azd env set $Name <value>'." }
        return $Default
    }
    return $v
}

function Get-EnvJson {
    <# azd stores object outputs (FOUNDRY_PROJECTS, APIM_MCP_ENDPOINTS) as JSON strings. #>
    param([Parameter(Mandatory)][string]$Name, [switch]$Required)
    $v = Get-EnvValue -Name $Name -Required:$Required
    if ([string]::IsNullOrEmpty($v)) { return $null }
    try { return ($v | ConvertFrom-Json -AsHashtable -Depth 20) } catch { throw "azd environment value $Name is not valid JSON." }
}

function Get-DemoResourceGroup {
    param([Parameter(Mandatory)][string]$Environment)
    return (Get-EnvValue -Name 'AZURE_RESOURCE_GROUP' -Default "rg-cs22demo-$Environment-sdc")
}

function Get-DemoIdentity {
    <# `id-<service>-<env>` outputs of the deployment: ID_<SERVICE>_CLIENT_ID / _PRINCIPAL_ID. #>
    param([Parameter(Mandatory)][string]$Service)
    $key = 'ID_' + $Service.ToUpperInvariant().Replace('-', '_')
    return @{ name = $Service; clientId = (Get-EnvValue -Name "${key}_CLIENT_ID"); principalId = (Get-EnvValue -Name "${key}_PRINCIPAL_ID") }
}

# ---------------------------------------------------------------------------------------------------------------
# Hook lifecycle
# ---------------------------------------------------------------------------------------------------------------
function Write-HookPlan {
    <# "print what they will change before changing it". Plain text, no values of any secret (there are none in a hook's plan). #>
    param([Parameter(Mandatory)][string]$Hook, [Parameter(Mandatory)][string[]]$Items, [string[]]$Reads = @())
    Write-Host ''
    Write-Host "== azd hook: $Hook ==" -ForegroundColor White
    foreach ($r in $Reads) { Write-Host "  reads : $r" -ForegroundColor Gray }
    foreach ($i in $Items) { Write-Host "  will  : $i" -ForegroundColor White }
    Write-Host ''
}

function Initialize-Hook {
    <# Common start of every hook: culture, azd values, tenant and subscription guard (aborts on mismatch), interactive operator. Returns @{ Environment; ResourceGroup; Subscription; Operator }. #>
    param([Parameter(Mandatory)][string]$Hook, [string]$Environment, [switch]$SkipContext)
    Set-InvariantCulture
    Import-AzdEnvironment -Environment $Environment
    $envName = if ($Environment) { $Environment } else { Get-EnvValue -Name 'AZURE_ENV_NAME' -Required }
    $null = Assert-EnvironmentName $envName
    Assert-DemoSettings -Name 'AZURE_TENANT_ID', 'AZURE_SUBSCRIPTION_ID'   # a hook fails here, with the `azd env set` command, before its first Azure call
    $ctx = @{ Environment = $envName; ResourceGroup = (Get-DemoResourceGroup -Environment $envName); Subscription = $script:DemoConst.SubscriptionId; Hook = $Hook; Operator = $null }
    if (-not $SkipContext) {
        $acct = Connect-DemoContext
        $ctx.Operator = Get-DemoOperator
        Write-Step "$Hook as $($ctx.Operator.upn) ($($ctx.Operator.principalType), auth mode $(Get-DemoAuthMode)) | tenant $($acct.tenantId) | subscription $($acct.id) | environment $envName"
    }
    return $ctx
}

function Sync-DemoPrincipalEnv {
    <#
    .SYNOPSIS Makes AZURE_PRINCIPAL_ID and AZURE_PRINCIPAL_TYPE (the Bicep parameters `principalId` and `principalType`: the operator Foundry User role and DTS dashboard role) match the signed-in
              deployment principal. Spn mode: ALWAYS the deployer service principal (object ID, `ServicePrincipal`), even if a stale `User` value is set from an earlier interactive run.
              Interactive mode: fills blanks only and resets a stale `ServicePrincipal` type left by an earlier Spn run (azd normally sets the ID itself).
    .PARAMETER Persist  also writes the values to the azd environment (`azd env set`); otherwise only this process is changed (what-if, tests).
    .OUTPUTS  @{ id; type; changed }
    #>
    param([Parameter(Mandatory)][hashtable]$Principal, [string]$Environment, [switch]$Persist)
    $wantId = [string]$Principal.oid; $wantType = [string]$Principal.principalType
    if (-not $wantType) { $wantType = 'User' }
    $curId = [string](Get-EnvValue -Name 'AZURE_PRINCIPAL_ID' -Default ''); $curType = [string](Get-EnvValue -Name 'AZURE_PRINCIPAL_TYPE' -Default '')
    $newId = $curId; $newType = $curType
    if ((Test-DemoSpnMode) -or $wantType -eq 'ServicePrincipal') { $newId = $wantId; $newType = $wantType }
    else {
        if (-not $curId) { $newId = $wantId }
        if (-not $curType -or $curType -eq 'ServicePrincipal') { $newType = 'User' }
    }
    $changed = ($newId -ne $curId) -or ($newType -ne $curType)
    if ($changed) {
        if ($Persist) { Set-AzdEnvValue -Name 'AZURE_PRINCIPAL_ID' -Value $newId -Environment $Environment; Set-AzdEnvValue -Name 'AZURE_PRINCIPAL_TYPE' -Value $newType -Environment $Environment }
        else { $env:AZURE_PRINCIPAL_ID = $newId; $env:AZURE_PRINCIPAL_TYPE = $newType }
        Write-Step "azd values AZURE_PRINCIPAL_ID = $newId, AZURE_PRINCIPAL_TYPE = $newType (the deployment principal is a $wantType)."
    }
    return @{ id = $newId; type = $newType; changed = $changed }
}

function Get-ConfigZipArgs {
    <# Pure: the `az functionapp deployment source config-zip` argument list. `--build-remote false`: the zip already holds the dependencies, and az would otherwise set remoteBuild on Flex and let Oryx re-run pip (DEV-020). #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$FunctionName, [Parameter(Mandatory)][string]$PackagePath)
    return @('functionapp', 'deployment', 'source', 'config-zip', '--resource-group', $ResourceGroup, '--name', $FunctionName, '--src', $PackagePath, '--build-remote', 'false', '--output', 'none')
}

# ---------------------------------------------------------------------------------------------------------------
# Managed Python for the hooks (DEV-021)
# ---------------------------------------------------------------------------------------------------------------
function Get-SystemPythonPath {
    <# The Python of the PATH that creates the managed venv (3.12 or newer is checked by the skeleton preflight). #>
    $c = (Get-Command python -ErrorAction SilentlyContinue) ?? (Get-Command python3 -ErrorAction SilentlyContinue)
    if (-not $c) { throw 'Python 3.12 or newer is required on PATH (it creates the managed hook venv Demo/.build/agents-venv).' }
    return $c.Source
}

function Get-HookPythonModules { <# The imports the hook Python scripts need: PyYAML (src/agents/build/build.py), requests (deploy_agents.py). #> return @('yaml', 'requests') }

function Test-HookPythonModules {
    <# Returns the modules of `Modules` that the interpreter `Python` cannot import (an empty array means all are present). #>
    param([Parameter(Mandatory)][string]$Python, [string[]]$Modules = (Get-HookPythonModules))
    $missing = [System.Collections.Generic.List[string]]::new()
    foreach ($m in $Modules) {
        if ($m -notmatch '^[A-Za-z_][A-Za-z0-9_.]*$') { throw "Invalid module name '$m'." }
        $null = & $Python -c "import $m" 2>&1
        if ($LASTEXITCODE -ne 0) { $missing.Add($m) }
    }
    return @($missing)
}

function Initialize-HookPython {
    <#
    .SYNOPSIS The managed Python of the hooks: a gitignored venv `Demo/.build/agents-venv` created from the system Python and filled from the hash-locked `Demo/scripts/agents/requirements.lock`
              (sha256 only, `pip install --require-hashes`). predeploy, the skeleton harness and Deploy-Agents run every hook Python script with it, so a machine without PyYAML (the earlier-run
              `No module named 'yaml'`) needs no manual `pip install`. Returns the venv interpreter path; throws with the missing module names when the install did not give a working interpreter.
    #>
    param([string]$Root = (Get-DemoRoot), [string]$SystemPython)
    $venv = Join-Path $Root '.build/agents-venv'
    $py = if ($IsWindows) { Join-Path $venv 'Scripts/python.exe' } else { Join-Path $venv 'bin/python' }
    $lock = Join-Path $Root 'scripts/agents/requirements.lock'
    if (-not (Test-Path $lock)) { throw "The hook Python lock is missing: $lock" }
    $stamp = Join-Path $venv ".lock-$((Get-FileHash $lock -Algorithm SHA256).Hash.Substring(0, 12))"
    if (-not (Test-Path $py)) {
        if (-not $SystemPython) { $SystemPython = Get-SystemPythonPath }
        Write-Step 'Creating the gitignored hook venv (Demo/.build/agents-venv).'
        & $SystemPython -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'python -m venv failed.' }
    }
    if (-not (Test-Path $stamp)) {
        Write-Step 'Installing the hash-locked hook Python packages (Demo/scripts/agents/requirements.lock, sha256 only).'
        & $py -m pip install --quiet --disable-pip-version-check --require-hashes -r $lock
        if ($LASTEXITCODE -ne 0) { throw 'pip install --require-hashes of Demo/scripts/agents/requirements.lock failed (is a package index reachable? is the lock current: python Demo/src/common/tools/locks.py check).' }
        Get-ChildItem -Path $venv -Filter '.deps-*' -File -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
        Set-Content -Path $stamp -Value (Get-UtcStamp)
    }
    $missing = @(Test-HookPythonModules -Python $py)
    if ($missing.Count -gt 0) { throw "The hook venv cannot import: $($missing -join ', '). Delete Demo/.build/agents-venv and run again, or install them from Demo/scripts/agents/requirements.lock." }
    return $py
}

# ---------------------------------------------------------------------------------------------------------------
# ARM helpers
# ---------------------------------------------------------------------------------------------------------------
function Get-ArmId { param([string]$Rg, [string]$Provider, [string]$Path) return "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$Rg/providers/$Provider/$Path" }

function Invoke-Arm {
    <# ARM call: the URL is the resource ID path plus api-version; a fresh token per call. Returns the body, or AzFailed with -AllowFail. #>
    param([Parameter(Mandatory)][string]$Method, [Parameter(Mandatory)][string]$IdPath, [Parameter(Mandatory)][string]$ApiVersion, [object]$Body, [string[]]$Headers = @(), [switch]$AllowFail)
    $sep = if ($IdPath.Contains('?')) { '&' } else { '?' }
    return (Invoke-AzRest -Method $Method -Url "$($script:ArmBase)${IdPath}${sep}api-version=$ApiVersion" -Body $Body -Headers $Headers -AllowFail:$AllowFail)
}

function Get-DemoBudgetName { param([Parameter(Mandatory)][string]$Environment) return "budget-cs22demo-$Environment" }

function Get-DemoBudgetId {
    <# DEV-092. The ARM id of the estate's budget: a resource-group-scope Microsoft.Consumption/budgets (infra/modules/governance/budget.bicep). The id is addressable BY ITSELF after the group is deleted
       (the budget survives the group delete: GET and DELETE by this id work with the group gone), so predown records it and postdown / verify-teardown use it. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ResourceGroup)
    return "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.Consumption/budgets/$(Get-DemoBudgetName -Environment $Environment)"
}

function Test-DemoBudgetId {
    <# Pure. Is this id THIS environment's demo budget (a subscription or resource-group scope id whose name is exactly budget-cs22demo-<env>)? A recorded id that is anything else is never deleted. #>
    param([string]$Id, [Parameter(Mandatory)][string]$Environment)
    if (-not $Id) { return $false }
    return ($Id -match ('(?i)^/subscriptions/[0-9a-f-]{36}(/resourceGroups/[^/]+)?/providers/Microsoft\.Consumption/budgets/' + [regex]::Escape((Get-DemoBudgetName -Environment $Environment)) + '$'))
}

function Get-DemoBudgetIds {
    <# DEV-092. The ids of the estate's budget(s): the deterministic resource-group-scope id, plus every id of this environment's budget read from the group (while it exists) and from the subscription scope,
       plus the ids already recorded in the teardown snapshot. Read-only; a failed listing adds nothing (the deterministic id is always there). Only exact names budget-cs22demo-<env> are returned. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ResourceGroup, $Snapshot, [switch]$SkipListing)
    $ids = [System.Collections.Generic.List[string]]::new()
    $ids.Add((Get-DemoBudgetId -Environment $Environment -ResourceGroup $ResourceGroup))
    if ($Snapshot) { foreach ($s in @(Get-Prop $Snapshot 'budgetIds' @())) { if (Test-DemoBudgetId -Id ([string]$s) -Environment $Environment) { $ids.Add([string]$s) } } }
    if (-not $SkipListing) {
        foreach ($scope in @("/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup", "/subscriptions/$($script:DemoConst.SubscriptionId)")) {
            $l = Invoke-Arm -Method GET -IdPath "$scope/providers/Microsoft.Consumption/budgets" -ApiVersion $script:BudgetApiVersion -AllowFail
            if (Test-AzFailed $l) { continue }
            foreach ($b in @(Get-Prop $l 'value' @())) { $bid = [string](Get-Prop $b 'id' ''); if (Test-DemoBudgetId -Id $bid -Environment $Environment) { $ids.Add($bid) } }
        }
    }
    return @($ids | Select-Object -Unique)
}

function Get-DemoResourceGroupExists {
    param([Parameter(Mandatory)][string]$Name)
    $r = Invoke-Az -ArgList @('group', 'exists', '--name', $Name) -Text
    return ($r -eq 'true')
}

function Resolve-RoleDefinitionId {
    <# Accepts a bare GUID (built-in or custom) or the full ID output by Bicep; always returns the subscription-level full ID (role assignment rule of interfaces section 12.2: by ID, never by name). #>
    param([Parameter(Mandatory)][string]$RoleId)
    if ($RoleId -match '^[0-9a-fA-F-]{36}$') { return "/subscriptions/$($script:DemoConst.SubscriptionId)/providers/Microsoft.Authorization/roleDefinitions/$RoleId" }
    if ($RoleId -match '^/subscriptions/[0-9a-fA-F-]{36}/providers/Microsoft.Authorization/roleDefinitions/[0-9a-fA-F-]{36}$') { return $RoleId }
    throw "Role definition '$RoleId' is neither a GUID nor a full role definition ID."
}

function Grant-DemoAzureRole {
    <# Idempotent Azure role assignment by role definition ID at a scope (PUT with a deterministic assignment name). Retries PrincipalNotFound for a freshly created identity. $true when it exists afterwards. #>
    param([Parameter(Mandatory)][string]$PrincipalId, [Parameter(Mandatory)][string]$RoleId, [Parameter(Mandatory)][string]$Scope, [string]$PrincipalType = 'ServicePrincipal', [int]$RetrySeconds = 300)
    $roleDef = Resolve-RoleDefinitionId -RoleId $RoleId
    $name = New-DeterministicGuid -Name "$Scope|$PrincipalId|$roleDef"
    $body = @{ properties = @{ roleDefinitionId = $roleDef; principalId = $PrincipalId; principalType = $PrincipalType } }
    $deadline = (Get-Date).AddSeconds($RetrySeconds)
    do {
        $r = Invoke-Arm -Method PUT -IdPath "$Scope/providers/Microsoft.Authorization/roleAssignments/$name" -ApiVersion $script:RbacApiVersion -Body $body -AllowFail
        if (-not (Test-AzFailed $r)) { return $true }
        if ($r.ExitCode -eq 409 -or $r.Error -match 'RoleAssignmentExists') { return $true }
        if ($r.Error -match 'PrincipalNotFound' -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 10; continue }
        throw "Role assignment on $Scope failed: $($r.Error)"
    } while ($true)
}

# ---------------------------------------------------------------------------------------------------------------
# Output hygiene
# ---------------------------------------------------------------------------------------------------------------
function Write-HookResultTable {
    param([Parameter(Mandatory)][object[]]$Rows, [string[]]$Columns)
    foreach ($r in $Rows) { Write-Host ("  " + (($Columns | ForEach-Object { "{0}={1}" -f $_, (Hide-Secrets (Get-Prop $r $_ '')) }) -join '  ')) }
}
