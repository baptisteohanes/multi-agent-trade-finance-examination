#requires -Version 7.0
<#
.SYNOPSIS  Mocks for the phase-body smoke test of Test-Skeleton.ps1 (DEV-080). Dot-sourced by a temporary copy of Run-Skeleton.ps1 right after its libraries, in the SAME scope, under Set-StrictMode -Version Latest.
.DESCRIPTION
    No Azure, Entra, Foundry, SQL or network call is made. Every function that would call az, azd, REST or Log Analytics is replaced; the runner's own phase bodies, the reuse planning, the estate record, the result records and the
    Gate GS summary stay REAL, so a strict-mode error in them (a null `.Count`, a missing property, an unrolled empty array) surfaces here and not in front of the deployer.
    Each mock is built from the REAL function's parameter block (New-SmokeMockBlock), so a call site that no longer matches the real signature fails to bind. Anything that is not mocked and would reach Azure throws `SMOKE: unmocked ...`
    (az, azd, Invoke-WebRequest, Invoke-RestMethod, Invoke-Arm, Invoke-AzRest, Invoke-LogAnalyticsQuery, Invoke-Graph).
    The scenario (JSON) gives the output folder, whether the resource group exists, whether the client job exists, the infra and service hashes and the FOUNDRY_NAME_SALT of the azd environment.
#>
param([Parameter(Mandatory)][string]$ScenarioPath)
Set-StrictMode -Version Latest
$script:Smoke = Get-Content -LiteralPath $ScenarioPath -Raw | ConvertFrom-Json -AsHashtable -Depth 12
Set-SkelOutRoot -Path ([string]$script:Smoke.out)

function New-SmokeMockBlock {
    <# A scriptblock with the parameter block of the real function `Name` (or `ParamText`) and `Body`, preceded by a trace line. #>
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Body, [string]$ParamText = '')
    if (-not $ParamText) {
        $real = Get-Command -Name $Name -CommandType Function -ErrorAction Stop
        $pb = $real.ScriptBlock.Ast.Body.ParamBlock
        $ParamText = if ($pb) { $pb.Extent.Text } else { 'param()' }
    }
    return [scriptblock]::Create("$ParamText`nWrite-Host 'SMOKE-CALL $Name'`n$Body")
}

$smokePass = { param($Id) $null = Write-CheckResult -Id $Id -SubChecks @((New-SubCheck -Name 'smoke mock' -Status 'pass')) 6>$null }
function Wait-SmokeDelay {
    <# The scenario can make a mocked check take a few seconds (parallel lanes: the other lane has to wait for it). #>
    param([Parameter(Mandatory)][string]$Name)
    if ($script:Smoke.delays.ContainsKey($Name)) { Start-Sleep -Seconds ([int]$script:Smoke.delays[$Name]) }
}

# name -> @{ Body = <text>; Params = <optional parameter block text> }
$mocks = [ordered]@{
    # ---- context, environment, native tools --------------------------------------------------------------------------------------------------------------------------------------------------
    'Connect-DemoContext'          = @{ Body = 'return [pscustomobject]@{ id = ''smoke-sub''; tenantId = ''smoke-tenant'' }' }
    'Connect-DemoSpn'              = @{ Body = 'return' }
    'Get-DemoOperator'             = @{ Body = 'return @{ oid = ''smoke-oid''; upn = ''smoke@x''; principalType = ''User''; appId = ''''; displayName = ''Smoke'' }' }
    'Sync-DemoPrincipalEnv'        = @{ Body = 'return' }
    'Import-AzdEnvironment'        = @{ Body = 'return' }
    'Get-DemoResourceGroupExists'  = @{ Body = 'return [bool]$script:Smoke.rgExists' }
    'Sync-SkelEnv'                 = @{ Body = '$env:AZURE_ENV_NAME = $Environment; $env:FOUNDRY_NAME_SALT = [string]$script:Smoke.salt; $env:DEMO_WARM = [string]$script:Smoke.demoWarm; $env:SERVICE_DOCS_SERVICE_URI = ''https://docs.smoke.example/''; $env:SERVICE_MCP_ADAPTERS_URI = ''https://mcp.smoke.example/''; $env:SERVICE_WORKFLOW_URI = ''https://wf.smoke.example/''' }
    'Invoke-SkelNative'            = @{ Body = 'Write-Host "SMOKE-NATIVE $File $($Arguments -join '' '')"; return @{ ExitCode = 0; Lines = @(); Seconds = 1.5 }' }
    'Test-SkelWorkflowPackage'     = @{ Body = 'return @{ ok = $true; reason = ''''; missing = @(); entries = 3; zipSha256 = ''smoke'' }' }
    'Get-SkelInfraHash'            = @{ Params = 'param([string]$Root = '''')'; Body = 'return [string]$script:Smoke.infraHash' }
    'Get-SkelServiceHashes'        = @{ Params = 'param([string]$Root = '''')'; Body = '$h = [ordered]@{}; foreach ($k in ''workflow'', ''docs-service'', ''mcp-adapters'') { $h[$k] = [string]$script:Smoke.svcHashes[$k] }; return $h' }
    'Invoke-Az'                    = @{ Body = @'
$a = @($ArgList) -join ' '
if ($a -like 'deployment sub what-if*') {
    Write-Host "SMOKE-AZ $a"
    if ($a -like '*cs22demo-whatif-first*') {
        return [pscustomobject]@{ status = 'Succeeded'; changes = @(
                [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/stsmoke'; changeType = 'Create'; after = [pscustomobject]@{ properties = [pscustomobject]@{ publicNetworkAccess = 'Disabled' } } }
                [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kvsmoke'; changeType = 'Create'; after = $null }
                [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/stsmoke2'; changeType = 'NoChange'; after = $null }) }
    }
    return [pscustomobject]@{ status = 'Succeeded'; changes = @([pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/stsmoke'; changeType = 'Modify'; delta = @([pscustomobject]@{ path = 'tags.x'; propertyChangeType = 'Modify' }) }) }
}
throw "SMOKE: unmocked az call: $a"
'@ }
    'Invoke-Arm'                   = @{ Body = 'throw "SMOKE: unmocked ARM call: $Method $IdPath"' }
    'Invoke-AzRest'                = @{ Body = 'throw "SMOKE: unmocked REST call: $Method $Url"' }
    'Invoke-LogAnalyticsQuery'     = @{ Body = 'throw ''SMOKE: unmocked Log Analytics query''' }
    'Invoke-Graph'                 = @{ Body = 'throw "SMOKE: unmocked Graph call: $Method $Path"' }
    'Invoke-WebRequest'            = @{ Params = 'param($Uri, $Method, $ContentType, $Headers, $Body, [switch]$SkipHttpErrorCheck, $TimeoutSec)'; Body = 'if ([string]$Uri -match ''\.smoke\.example/'') { return [pscustomobject]@{ StatusCode = 200 } }; throw "SMOKE: unmocked web request: $Uri"' }
    'Invoke-RestMethod'            = @{ Params = 'param($Uri, $Method, $ContentType, $Headers, $Body, $TimeoutSec)'; Body = 'throw "SMOKE: unmocked REST call: $Uri"' }
    'az'                           = @{ Params = 'param()'; Body = 'throw "SMOKE: unmocked az CLI: $($args -join '' '')"' }
    'azd'                          = @{ Params = 'param()'; Body = 'throw "SMOKE: unmocked azd CLI: $($args -join '' '')"' }
    # ---- provision and deploy boundary (their internals have their own tests) ------------------------------------------------------------------------------------------------------------------
    'Get-SkelJobResource'          = @{ Body = 'if ($script:Smoke.jobExists) { return @{ Id = ''/job''; Body = [pscustomobject]@{ properties = [pscustomobject]@{ x = 1 } } } }; return @{ Id = ''/job''; Body = [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = ''not found'' } }' }
    'Initialize-SkelClientJob'     = @{ Body = 'return @{ Name = "job-skel-client-$Environment"; Id = ''/job'' }' }
    'Initialize-SkelEnv'           = @{ Body = 'return (Get-SkelEnvValues -NotifyEmail $NotifyEmail -Warm:$Warm)' }
    'Invoke-SkelPreflight'         = @{ Body = 'return @{ status = ''pass''; subChecks = @() }' }
    'Invoke-SkelPreprovision'      = @{ Params = 'param([Parameter(Mandatory)][string]$Environment, [string]$HookScript = '''')'; Body = '$env:FOUNDRY_NAME_SALT = [string]$script:Smoke.salt' }
    'Invoke-SkelArmValidate'       = @{ Body = '$null = Write-SkelEvidence -Name ''arm-validate'' -Object @{ status = ''pass'' }; return @{ status = ''pass''; exitCode = 0; message = '''' }' }
    'Invoke-SkelApimPolicyCheck'   = @{ Body = '$null = Write-SkelEvidence -Name ''apim-policy-check'' -Object @{ status = ''pass'' }; return [ordered]@{ status = ''pass''; exitCode = 0; message = ''''; policyFiles = @(''a.xml'', ''b.xml'') }' }
    'Invoke-SkelProvision'         = @{ Body = 'Write-Host "SMOKE-PROVISION $LogName"; return [ordered]@{ exitCode = 0 }' }
    'Complete-SkelGs01'            = @{ Body = '& $smokePass ''GS-01''' }
    # ---- the checks: each writes the REAL result record of its check(s) ---------------------------------------------------------------------------------------------------------------------------
    'Invoke-SkelCheckHp1'          = @{ Body = 'Wait-SmokeDelay ''Hp1''; $null = Write-SkelEvidence -Name ''hp1-first'' -Object @{ estateId = (Get-SkelEstateId); capturedUtc = (Get-SkelStamp); invocationId = [string](Get-SkelInvocation).id; report = @{ documents = @(@{ documents = 5 }) } }; & $smokePass ''GS-04''' }
    'Invoke-SkelCheckFunctionToResponses' = @{ Body = '& $smokePass ''GS-03''' }
    'Invoke-SkelPrepare'           = @{ Body = 'return @{ Steps = @{}; Warnings = @() }' }
    'Invoke-SkelCheckSecurity'     = @{ Body = '& $smokePass ''GS-06''' }
    'Invoke-SkelCheckEgress'       = @{ Body = '$null = Write-SkelEvidence -Name ''order-egress'' -Object @{ hp1Evidence = (Test-Path (Join-Path (Get-SkelDir ''evidence'') ''hp1-first.json'')) }; & $smokePass ''GS-10''' }
    'Invoke-SkelCheckPrivateDataPath' = @{ Body = '$seen = Test-Path (Join-Path (Get-SkelDir ''evidence'') ''hp1-first.json''); Wait-SmokeDelay ''Private''; $null = Write-SkelEvidence -Name ''order-private'' -Object @{ hp1Evidence = $seen; doneUtc = (Get-SkelStamp) }; & $smokePass ''GS-08''' }
    'Invoke-SkelCheckClosedDataPlane' = @{ Body = '& $smokePass ''GS-09''' }
    'Invoke-SkelCheckPolicyReread' = @{ Body = 'if ([string]$script:Smoke.failPhase -eq ''Policy'') { throw ''SMOKE: injected failure of the Policy phase'' }; & $smokePass ''GS-11''' }
    'Invoke-SkelCheckPr04'         = @{ Body = '$null = & $ConfirmProvision; & $BeforeProvision; $lane = Read-SkelLaneState -Lane ''independent''; $null = Write-SkelEvidence -Name ''order-pr04'' -Object @{ independentLane = $(if ($lane) { [string]$lane.status } else { ''no-lane'' }); utc = (Get-SkelStamp) }; Write-Host "SMOKE-PR04 reuse=$(if ($RearmReuse) { [string]$RearmReuse.reuse } else { ''none'' }) provision-skipped=$(if ($RearmReuse -and $RearmReuse.reuse) { ''yes'' } else { ''no'' })"; & $smokePass ''GS-02''' }
    'Invoke-SkelCheckColdStart'    = @{ Body = '$null = & $ConfirmProvision; Write-Host "SMOKE-COLD threshold=$ThresholdSeconds"; & $smokePass ''GS-05''' }
    'Invoke-SkelTeardown'          = @{ Body = '$script:Smoke.rgExists = $false; & $smokePass ''GS-07''' }
    'Invoke-SkelCleanup'           = @{ Body = 'return [ordered]@{ environment = $Environment; ok = $true }' }
}
foreach ($name in $mocks.Keys) {
    $m = $mocks[$name]
    $pt = if ($m.ContainsKey('Params')) { [string]$m.Params } else { '' }
    Set-Item -Path "Function:$name" -Value (New-SmokeMockBlock -Name $name -Body ([string]$m.Body) -ParamText $pt)
}
