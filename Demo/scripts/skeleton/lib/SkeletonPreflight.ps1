#requires -Version 7.0
<#
.SYNOPSIS
    Preflight of the walking skeleton: tools, operator context, resource providers, model quota, leftovers. READ-ONLY (no Azure change). Dot-source after SkeletonCommon.ps1.
.DESCRIPTION
    Checks, by exit code and JSON (never by localised text):
      * tools: azd >= 1.12, az, pwsh >= 7.5, python >= 3.12, uv, Bicep (az bicep or bicep);
      * python:hook-packages (DEV-021): the managed hook venv (Initialize-HookPython, hash-locked PyYAML and requests) is created if needed and must import them;
      * context: the sandbox tenant (the full ID of AZURE_TENANT_ID), the subscription, and the deployment principal: an interactive USER (the MFA operator; Connect-DemoContext refuses anything else) or,
        with DEMO_AUTH_MODE=Spn, the certificate service principal tf-demo-deployer-<env> (Demo/scripts/identity; no MFA prompt);
      * resource providers the estate needs are Registered (the command to register them is printed, never run);
      * quota: GlobalStandard of the estate's model (DEV-095: `gpt-5.1`, family OpenAI.GlobalStandard.gpt-5.1) in swedencentral must have at least general + exam (default 500 + 250 = 750 thousand TPM;
        the CS22 `demo` environment uses 750 + 250 = 1000, the whole regional limit) unused; the need follows MODEL_CAPACITY_GENERAL / _EXAM of the harness process (Get-SkelModelCapacity), so the documented
        low-quota fallback `MODEL_CAPACITY_GENERAL=250` needs 500. When the two deployments use different models, each family is checked for its own need (Get-SkelQuotaNeeds);
      * leftovers: no resource group of the environment and no soft-deleted APIM with its prefix (the next create would fail after a long wait).
    Writes out/results/GS-00-preflight.json (not one of the eleven gate checks: a failing preflight stops the run before anything is created).
#>
Set-StrictMode -Version Latest

$script:RequiredProviders = @('Microsoft.App', 'Microsoft.ApiManagement', 'Microsoft.CognitiveServices', 'Microsoft.Communication', 'Microsoft.ContainerRegistry', 'Microsoft.DurableTask', 'Microsoft.Insights',
    'Microsoft.KeyVault', 'Microsoft.ManagedIdentity', 'Microsoft.Network', 'Microsoft.OperationalInsights', 'Microsoft.Sql', 'Microsoft.Storage', 'Microsoft.Web', 'Microsoft.Consumption', 'Microsoft.Authorization')
$script:QuotaModel = (Get-SkelModelDeployment -Role General).Model   # 'gpt-5.1' (D7; restored by DEV-095 after the gpt-5.1 trial of DEV-094)
$script:QuotaNeeded = 750   # default general 500 + exam 250 (thousands of TPM); Invoke-SkelPreflight passes the need per family (Get-SkelQuotaNeeds) instead, so an operator override is followed

function Get-SkelToolRows {
    <# One row per tool: name, required, found version, ok. `Probe` is injectable for tests: scriptblock name -> @{ ExitCode; Text }. #>
    param([scriptblock]$Probe)
    if (-not $Probe) {
        $Probe = {
            param($Name)
            switch ($Name) {
                'azd' { $c = Get-Command azd -ErrorAction SilentlyContinue; if (-not $c) { return @{ ExitCode = 127; Text = '' } }; $o = & azd version 2>&1; return @{ ExitCode = $LASTEXITCODE; Text = (@($o) -join ' ') } }
                'az' { $c = Get-Command az -ErrorAction SilentlyContinue; if (-not $c) { return @{ ExitCode = 127; Text = '' } }; $v = Invoke-Az -ArgList @('version', '--output', 'json') -AllowFail; if (Test-AzFailed $v) { return @{ ExitCode = 1; Text = '' } }; return @{ ExitCode = 0; Text = [string](Get-Prop $v 'azure-cli' '') } }
                'pwsh' { return @{ ExitCode = 0; Text = $PSVersionTable.PSVersion.ToString() } }
                'python' { $c = (Get-Command python -ErrorAction SilentlyContinue) ?? (Get-Command python3 -ErrorAction SilentlyContinue); if (-not $c) { return @{ ExitCode = 127; Text = '' } }; $o = & $c.Source -c 'import sys;print("%d.%d.%d" % sys.version_info[:3])' 2>&1; return @{ ExitCode = $LASTEXITCODE; Text = (@($o) -join ' ') } }
                'uv' { $c = Get-Command uv -ErrorAction SilentlyContinue; if (-not $c) { return @{ ExitCode = 127; Text = '' } }; $o = & uv --version 2>&1; return @{ ExitCode = $LASTEXITCODE; Text = (@($o) -join ' ') } }
                'bicep' {
                    $c = Get-Command az -ErrorAction SilentlyContinue
                    if ($c) { $o = Invoke-Az -ArgList @('bicep', 'version') -AllowFail -Text; if (-not (Test-AzFailed $o)) { return @{ ExitCode = 0; Text = [string]$o } } }
                    $b = Get-Command bicep -ErrorAction SilentlyContinue; if (-not $b) { return @{ ExitCode = 127; Text = '' } }; $o = & bicep --version 2>&1; return @{ ExitCode = $LASTEXITCODE; Text = (@($o) -join ' ') }
                }
            }
        }
    }
    $spec = @(
        @{ name = 'azd'; min = '1.12.0'; why = 'azure.yaml requiredVersions' }, @{ name = 'az'; min = $(if (Test-DemoSpnMode) { '2.67.0' } else { '2.60.0' }); why = $(if (Test-DemoSpnMode) { 'REST wrappers, what-if, role and Graph calls; `az login --certificate` for the deployer service principal (--password no longer takes a certificate)' } else { 'REST wrappers, what-if, role and Graph calls' }) }, @{ name = 'pwsh'; min = '7.5.0'; why = 'ConvertFrom-Json -DateKind String (ops-runner argument safety)' },
        @{ name = 'python'; min = '3.12.0'; why = 'build scripts, Foundry helper, workflow package' }, @{ name = 'uv'; min = '0.4.0'; why = 'workflow package fallback (build_package.py)' }, @{ name = 'bicep'; min = '0.30.0'; why = 'infra/main.bicep and main.bicepparam' }
    )
    foreach ($s in $spec) {
        $r = & $Probe $s.name
        $found = ''
        if ($r.ExitCode -eq 0) { $m = [regex]::Match([string]$r.Text, '\d+(\.\d+){1,3}'); if ($m.Success) { $found = $m.Value } }
        $ok = ($r.ExitCode -eq 0) -and $found -and (Compare-SkelVersion -Actual $found -Minimum $s.min)
        [ordered]@{ tool = $s.name; minimum = $s.min; found = $(if ($found) { $found } else { 'not found' }); ok = [bool]$ok; why = $s.why }
    }
}

function Test-SkelQuotaRows {
    <# Pure: `Usage` = the items of `az cognitiveservices usage list`. Returns @{ found; limit; used; remaining; ok }. Remaining = limit - currentValue. #>
    param([object[]]$Usage, [string]$Model = $script:QuotaModel, [int]$Needed = $script:QuotaNeeded)
    $hit = @($Usage | Where-Object { $v = [string](Get-PropPath $_ 'name.value'); $v -ieq "OpenAI.GlobalStandard.$Model" }) | Select-Object -First 1
    if (-not $hit) { return @{ found = $false; limit = 0; used = 0; remaining = 0; needed = $Needed; ok = $false } }
    $limit = [double](Get-Prop $hit 'limit' 0); $used = [double](Get-Prop $hit 'currentValue' 0)
    return @{ found = $true; limit = $limit; used = $used; remaining = ($limit - $used); needed = $Needed; ok = (($limit - $used) -ge $Needed) }
}

function Invoke-SkelPreflight {
    param([Parameter(Mandatory)][string]$Environment, [switch]$SkipProviders)
    $subs = [System.Collections.Generic.List[hashtable]]::new()

    # tools
    foreach ($t in (Get-SkelToolRows)) { $subs.Add((New-SubCheck -Name "tool:$($t.tool)" -Status $(if ($t.ok) { 'pass' } else { 'fail' }) -Detail "found $($t.found), need >= $($t.minimum) ($($t.why))" -Evidence $t)) }
    # DEV-021: every Python package the hooks need (PyYAML for build.py, requests for the Foundry helper) comes from the managed, hash-locked venv; the preflight creates it, so predeploy never meets a bare system Python
    $hookPy = ''
    try {
        $hookPy = Initialize-HookPython
        $subs.Add((New-SubCheck -Name 'python:hook-packages' -Status 'pass' -Detail "managed hook venv ready ($((Get-HookPythonModules) -join ', ') import); created from Demo/scripts/agents/requirements.lock (sha256 only)" -Evidence @{ python = $hookPy; modules = @(Get-HookPythonModules) }))
    }
    catch { $subs.Add((New-SubCheck -Name 'python:hook-packages' -Status 'fail' -Detail (Hide-Secrets $_.Exception.Message))) }
    # DEV-005: which Python / OpenSSL the operator-side clients run on, and which TLS key-exchange groups they offer (OpenSSL 3.5's hybrid default is dropped by part of the Foundry front end). Informational, never a failure.
    try {
        $tlsEnv = Get-TfTlsEnvironment
        $ver = if ($hookPy -and (Test-Path -LiteralPath $hookPy)) { [string](@(& $hookPy -c 'import platform,ssl;print(platform.python_version(), ssl.OPENSSL_VERSION)' 2>$null) | Select-Object -First 1) } else { '' }
        $subs.Add((New-SubCheck -Name 'python:tls' -Status 'info' -Detail "hook Python $(if ($ver) { $ver } else { 'version not read' }); TLS key-exchange groups offered by the operator-side Python clients: $(if ($tlsEnv.Count) { $tlsEnv['TF_TLS_GROUPS'] } else { 'OpenSSL default (TF_TLS_GROUPS=off, a config of your own, or running in Azure)' })" -Evidence @{ python = $ver; groups = $(if ($tlsEnv.Count) { $tlsEnv['TF_TLS_GROUPS'] } else { '' }) }))
    }
    catch { $subs.Add((New-SubCheck -Name 'python:tls' -Status 'info' -Detail "not read: $(Hide-Secrets $_.Exception.Message)")) }
    if (@($subs | Where-Object { $_.name -eq 'tool:az' -and $_.status -eq 'fail' }).Count -gt 0) {
        return (Write-CheckResult -Id 'GS-00-preflight' -Title 'Preflight' -SubChecks @($subs) -Owner 'operator (install the missing tools)')
    }

    # context
    try {
        $acct = Connect-DemoContext
        $op = Get-DemoOperator
        $tenantOk = ([string]$acct.tenantId -eq $script:DemoConst.TenantId)
        $subs.Add((New-SubCheck -Name 'context:tenant' -Status $(if ($tenantOk) { 'pass' } else { 'fail' }) -Detail "tenant $($acct.tenantId)" -Evidence @{ tenantId = [string]$acct.tenantId }))
        $subs.Add((New-SubCheck -Name 'context:subscription' -Status $(if ([string]$acct.id -eq $script:DemoConst.SubscriptionId) { 'pass' } else { 'fail' }) -Detail "subscription $($acct.id)"))
        if ($op.principalType -eq 'ServicePrincipal') {
            $subs.Add((New-SubCheck -Name 'context:deployment-principal' -Status 'pass' -Detail "signed in as the deployer service principal $($op.appId) (object $($op.oid)); certificate, no MFA prompt; Connect-DemoContext (DEMO_AUTH_MODE=Spn) refuses users and any other service principal" -Evidence @{ oid = $op.oid; appId = $op.appId; principalType = $op.principalType; authMode = (Get-DemoAuthMode) }))
        }
        else {
            $subs.Add((New-SubCheck -Name 'context:interactive-operator' -Status 'pass' -Detail "signed in as $($op.upn) (a user; MFA at sign-in; Connect-DemoContext refuses service principals unless DEMO_AUTH_MODE=Spn)" -Evidence @{ oid = $op.oid; upn = $op.upn }))
        }
    }
    catch { $subs.Add((New-SubCheck -Name 'context' -Status 'fail' -Detail (Hide-Secrets $_.Exception.Message))) }

    # providers (read-only)
    if (-not $SkipProviders -and @($subs | Where-Object { $_.name -like 'context*' -and $_.status -eq 'fail' }).Count -eq 0) {
        $missing = [System.Collections.Generic.List[string]]::new()
        foreach ($p in $script:RequiredProviders) {
            $s = Invoke-Az -ArgList @('provider', 'show', '--namespace', $p, '--query', 'registrationState', '--output', 'tsv') -AllowFail -Text
            if ((Test-AzFailed $s) -or $s -ne 'Registered') { $missing.Add($p) }
        }
        $subs.Add((New-SubCheck -Name 'providers' -Status $(if ($missing.Count) { 'fail' } else { 'pass' }) -Detail $(if ($missing.Count) { "not registered: $($missing -join ', '). Register with: az provider register --namespace <name> --wait (a subscription change: your decision)" } else { 'all required resource providers are Registered' })))

        # quota (DEV-094: one sub-check per GlobalStandard model family; both deployments use gpt-5.1 by default, DEV-095)
        $u = Invoke-Az -ArgList @('cognitiveservices', 'usage', 'list', '--location', $script:DemoConst.Location, '--output', 'json') -AllowFail
        $cap = Get-SkelModelCapacity
        $needs = Get-SkelQuotaNeeds -Capacity $cap
        foreach ($model in $needs.Keys) {
            $qn = "quota:$model-globalstandard"
            if (Test-AzFailed $u) { $subs.Add((New-SubCheck -Name $qn -Status 'fail' -Detail "usage list failed: $($u.Error)")); continue }
            $q = Test-SkelQuotaRows -Usage @($u) -Model $model -Needed $needs[$model]
            $subs.Add((New-SubCheck -Name $qn -Status $(if ($q.ok) { 'pass' } else { 'fail' }) -Detail $(if ($q.found) { "OpenAI.GlobalStandard.$($model): limit $($q.limit), used $($q.used), remaining $($q.remaining); need $($q.needed) ($($cap.General)K general + $($cap.Exam)K exam TPM$(if ($needs.Count -gt 1) { ', this family only' }))$(if ($q.needed -gt $q.remaining) { '; free the quota (another deployment of this model in the region) or, for a low-quota subscription, set MODEL_CAPACITY_GENERAL=250 in this session (needs 500) and re-run' })" } else { "no OpenAI.GlobalStandard.$model usage entry in swedencentral: the model may not be available to this subscription" }) -Evidence $q))
        }

        # leftovers
        $rg = Get-DemoResourceGroup -Environment $Environment
        Assert-SkelNotPolicyProbeGroup -ResourceGroup $rg -Action 'leftover check'   # DEV-004: the standing policy probe group is never an environment's group, so it is never flagged as a leftover
        $exists = Get-DemoResourceGroupExists -Name $rg
        $subs.Add((New-SubCheck -Name 'leftover:resource-group' -Status 'info' -Detail $(if ($exists) { "$rg already exists (a re-run, or Gate A of this attempt: preprovision creates the group and the ACR before the first what-if, DEV-065; an abort after Gate A leaves them, and azd down removes them by the azd-env-name tag). The subscription deployment record cs22demo-acr-$Environment is metadata and expected" } else { "$rg does not exist yet" }) -Evidence @{ exists = [bool]$exists }))
        $deleted = Invoke-Arm -Method GET -IdPath "/subscriptions/$($script:DemoConst.SubscriptionId)/providers/Microsoft.ApiManagement/deletedservices" -ApiVersion $script:ApimApiVersion -AllowFail
        if (-not (Test-AzFailed $deleted)) {
            $hits = @(@(Get-Prop $deleted 'value' @()) | Where-Object { ([string]$_.name).StartsWith("apim-cs22demo-$Environment-") } | ForEach-Object { [string]$_.name })
            $subs.Add((New-SubCheck -Name 'leftover:soft-deleted-apim' -Status $(if ($hits.Count) { 'fail' } else { 'pass' }) -Detail $(if ($hits.Count) { "soft-deleted: $($hits -join ', '). Purge: az apim deletedservice purge --service-name <name> --location $($script:DemoConst.Location)" } else { 'no soft-deleted API Management service with this environment prefix' })))
        }
    }
    return (Write-CheckResult -Id 'GS-00-preflight' -Title 'Preflight (tools, context, providers, quota, leftovers)' -SubChecks @($subs) -Owner 'operator')
}
