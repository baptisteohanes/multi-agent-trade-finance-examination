#requires -Version 7.0
<#
.SYNOPSIS
    Azure-estate helpers for the CS22 phase-0 probes (private-network shape): state rebuilt from resource reads (D5), the in-VNet `ops-runner` job wrapper,
    the `publicNetworkAccess` snapshot (PR-11) and the SQL SID helper. Dot-sourced by ProbeCommon.ps1; defines functions only.
.DESCRIPTION
    The operator machine cannot reach the private data planes (SQL, Key Vault, Blob). Everything that needs them runs inside the VNet in the
    Container Apps Job `ops-runner` (system of record: Details section 3, 4, 8): Invoke-OpsRunner starts one execution through the ARM REST API,
    polls it and reads its console output back from Log Analytics. The job prints one correlation-tagged JSON line and never a token or secret.
#>
Set-StrictMode -Version Latest

function Get-ProbeResource {
    <# GET a resource of the probe resource group by provider path (e.g. 'Microsoft.Web/sites/func-x'). Returns $null when it does not exist or cannot be read. #>
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$ApiVersion)
    $id = "/subscriptions/$($script:Const.SubscriptionId)/resourceGroups/$($script:Const.ResourceGroup)/providers/$Path"
    $r = Invoke-AzRest -Method GET -Url "https://management.azure.com${id}?api-version=$ApiVersion" -AllowFail
    if (Test-AzFailed $r) { return $null }
    return $r
}

function Get-PropPath {
    <# StrictMode-safe dotted property read ('properties.configuration.ingress.fqdn'); $null when any segment is missing (a failed or half-created resource). #>
    param($Obj, [Parameter(Mandatory)][string]$Path)
    $cur = $Obj
    foreach ($seg in $Path.Split('.')) {
        if ($null -eq $cur) { return $null }
        $cur = Get-Prop $cur $seg
    }
    return $cur
}

function Sync-ProbeState {
    <#
    .SYNOPSIS D5 (G0 report): rebuilds the non-secret `azure.*` state from resource READS, so a deployment in which one child operation failed does not leave state.json empty.
    .OUTPUTS  @{ found; missing; coreReady } . Resources that do not exist are listed under `missing`; nothing is created or changed.
    #>
    $names = Get-StateValue 'names'
    if (-not $names) { throw 'State has no resource names yet (Initialize-ProbeRun has not run).' }
    $found = [System.Collections.Generic.List[string]]::new()
    $missing = [System.Collections.Generic.List[string]]::new()
    function Put([string]$Key, $Value) {
        if ($null -ne $Value -and "$Value" -ne '') { Set-StateValue -Path "azure.$Key" -Value $Value; $found.Add($Key) } else { $missing.Add($Key) }
    }
    $sfxDomain = $names.sql + '.database.windows.net'

    $func = Get-ProbeResource -Path "Microsoft.Web/sites/$($names.func)" -ApiVersion '2024-04-01'
    Put 'funcName' $(if ($func) { $names.func })
    Put 'funcHost' (Get-PropPath $func 'properties.defaultHostName')
    Put 'funcPrincipalId' (Get-PropPath $func 'identity.principalId')
    $ver = Get-ProbeResource -Path "Microsoft.ManagedIdentity/userAssignedIdentities/$($names.verifierUami)" -ApiVersion '2023-01-31'
    Put 'verifierClientId' (Get-PropPath $ver 'properties.clientId')
    Put 'verifierPrincipalId' (Get-PropPath $ver 'properties.principalId')
    $ops = Get-ProbeResource -Path "Microsoft.ManagedIdentity/userAssignedIdentities/$($names.opsUami)" -ApiVersion '2023-01-31'
    Put 'opsId' (Get-PropPath $ops 'id')
    Put 'opsClientId' (Get-PropPath $ops 'properties.clientId')
    Put 'opsPrincipalId' (Get-PropPath $ops 'properties.principalId')
    $acr = Get-ProbeResource -Path "Microsoft.ContainerRegistry/registries/$($names.acr)" -ApiVersion '2023-07-01'
    Put 'acrName' $(if ($acr) { $names.acr })
    Put 'acrLoginServer' (Get-PropPath $acr 'properties.loginServer')
    $echo = Get-ProbeResource -Path "Microsoft.App/containerApps/$($names.ca)" -ApiVersion '2024-03-01'
    Put 'echoAppName' $(if ($echo) { $names.ca })
    Put 'echoFqdn' (Get-PropPath $echo 'properties.configuration.ingress.fqdn')
    Put 'echoPrincipalId' (Get-PropPath $echo 'identity.principalId')
    $cae = Get-ProbeResource -Path "Microsoft.App/managedEnvironments/$($names.cae)" -ApiVersion '2024-03-01'
    Put 'caeStaticIp' (Get-PropPath $cae 'properties.staticIp')
    Put 'caeDefaultDomain' (Get-PropPath $cae 'properties.defaultDomain')
    $job = Get-ProbeResource -Path "Microsoft.App/jobs/$($names.job)" -ApiVersion '2024-03-01'
    Put 'opsJobName' $(if ($job) { $names.job })
    Put 'opsJobId' (Get-PropPath $job 'id')
    $law = Get-ProbeResource -Path "Microsoft.OperationalInsights/workspaces/$($names.law)" -ApiVersion '2023-09-01'
    Put 'lawCustomerId' (Get-PropPath $law 'properties.customerId')
    $vnet = Get-ProbeResource -Path "Microsoft.Network/virtualNetworks/$($names.vnet)" -ApiVersion '2024-05-01'
    Put 'vnetId' (Get-PropPath $vnet 'id')
    $ai = Get-ProbeResource -Path "Microsoft.CognitiveServices/accounts/$($names.ai)" -ApiVersion '2025-06-01'
    Put 'aiEndpoint' $(if ($ai) { "https://$($names.ai).cognitiveservices.azure.com" })
    foreach ($p in @(@('A', $names.projA), @('B', $names.projB))) {
        $proj = Get-ProbeResource -Path "Microsoft.CognitiveServices/accounts/$($names.ai)/projects/$($p[1])" -ApiVersion '2025-06-01'
        Put "project$($p[0])Endpoint" $(if ($proj) { "https://$($names.ai).services.ai.azure.com/api/projects/$($p[1])" })
        Put "project$($p[0])PrincipalId" (Get-PropPath $proj 'identity.principalId')
    }
    $kv = Get-ProbeResource -Path "Microsoft.KeyVault/vaults/$($names.kv)" -ApiVersion '2023-07-01'
    Put 'kvUri' (Get-PropPath $kv 'properties.vaultUri')
    $key = Get-ProbeResource -Path "Microsoft.KeyVault/vaults/$($names.kv)/keys/$($names.keyName)" -ApiVersion '2023-07-01'
    Put 'keyId' (Get-PropPath $key 'id')
    $acs = Get-ProbeResource -Path "Microsoft.Communication/communicationServices/$($names.acs)" -ApiVersion '2023-04-01'
    Put 'acsHost' (Get-PropPath $acs 'properties.hostName')
    $dom = Get-ProbeResource -Path "Microsoft.Communication/emailServices/$($names.email)/domains/AzureManagedDomain" -ApiVersion '2023-04-01'
    $mailFrom = Get-PropPath $dom 'properties.mailFromSenderDomain'
    Put 'acsSender' $(if ($mailFrom) { "DoNotReply@$mailFrom" })
    $dts = Get-ProbeResource -Path "Microsoft.DurableTask/schedulers/$($names.dts)" -ApiVersion '2025-11-01'
    Put 'dtsEndpoint' (Get-PropPath $dts 'properties.endpoint')
    $st = Get-ProbeResource -Path "Microsoft.Storage/storageAccounts/$($names.stFunc)" -ApiVersion '2023-05-01'
    Put 'stFuncId' (Get-PropPath $st 'id')
    Put 'stImmId' (Get-PropPath $st 'id')   # same account: the evidence container lives with the Function host storage
    Put 'sqlFqdn' $(if (Get-ProbeResource -Path "Microsoft.Sql/servers/$($names.sql)" -ApiVersion '2023-08-01') { $sfxDomain })
    Set-StateValue -Path 'azure.connectionName' -Value 'conn-mcp-tf-extraction'
    Set-StateValue -Path 'azure.apimGateway' -Value "https://$($names.apim).azure-api.net"
    Set-StateValue -Path 'azure.stateSyncedUtc' -Value ((Get-Date).ToUniversalTime().ToString('o'))
    $coreReady = [bool](Get-StateValue 'azure.funcHost') -and [bool](Get-StateValue 'azure.kvUri') -and [bool](Get-StateValue 'azure.sqlFqdn') -and [bool](Get-StateValue 'azure.echoFqdn')
    return @{ found = $found.Count; missing = @($missing); coreReady = $coreReady }
}

function Get-PnaSnapshot {
    <#
    .SYNOPSIS Reads the effective public network access of every service PR-11 must record (after create and again at the end of the run).
    .NOTES    Properties differ per type; where a service has no such property the row says so instead of guessing. Policies (for example AzTB 16 on Foundry) can change these after create.
    #>
    param([Parameter(Mandatory)][string]$Label)
    $names = Get-StateValue 'names'
    $snap = [ordered]@{ label = $Label; readUtc = (Get-Date).ToUniversalTime().ToString('o'); services = [ordered]@{} }
    $rows = @(
        @{ k = 'storage'; p = "Microsoft.Storage/storageAccounts/$($names.stFunc)"; v = '2023-05-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess'); defaultAction = (Get-PropPath $r 'properties.networkAcls.defaultAction') } } },
        @{ k = 'keyVault'; p = "Microsoft.KeyVault/vaults/$($names.kv)"; v = '2023-07-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess'); defaultAction = (Get-PropPath $r 'properties.networkAcls.defaultAction') } } },
        @{ k = 'sql'; p = "Microsoft.Sql/servers/$($names.sql)"; v = '2023-08-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess') } } },
        @{ k = 'aiServices'; p = "Microsoft.CognitiveServices/accounts/$($names.ai)"; v = '2025-06-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess'); defaultAction = (Get-PropPath $r 'properties.networkAcls.defaultAction') } } },
        @{ k = 'acr'; p = "Microsoft.ContainerRegistry/registries/$($names.acr)"; v = '2023-07-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess') } } },
        @{ k = 'apim'; p = "Microsoft.ApiManagement/service/$($names.apim)"; v = '2024-05-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess') ?? 'not reported' } } },
        @{ k = 'functionApp'; p = "Microsoft.Web/sites/$($names.func)"; v = '2024-04-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess') ?? 'not reported'; vnetRouteAllEnabled = (Get-PropPath $r 'properties.vnetRouteAllEnabled'); virtualNetworkSubnetId = (Get-PropPath $r 'properties.virtualNetworkSubnetId') } } },
        @{ k = 'acs'; p = "Microsoft.Communication/communicationServices/$($names.acs)"; v = '2023-04-01'; prop = { param($r) @{ publicNetworkAccess = 'n/a: the resource has no public-network-access property (public endpoint, Entra token or managed identity only)' } } },
        @{ k = 'durableTaskScheduler'; p = "Microsoft.DurableTask/schedulers/$($names.dts)"; v = '2025-11-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess') ?? 'no property'; ipAllowlist = (Get-PropPath $r 'properties.ipAllowlist') } } },
        @{ k = 'containerAppsEnvironment'; p = "Microsoft.App/managedEnvironments/$($names.cae)"; v = '2024-03-01'; prop = { param($r) @{ publicNetworkAccess = (Get-PropPath $r 'properties.publicNetworkAccess') ?? 'not reported'; internalLoadBalancer = (Get-PropPath $r 'properties.vnetConfiguration.internal') } } }
    )
    foreach ($row in $rows) {
        $r = Get-ProbeResource -Path $row.p -ApiVersion $row.v
        $snap.services[$row.k] = if ($r) { & $row.prop $r } else { @{ publicNetworkAccess = 'resource not found' } }
    }
    Set-StateValue -Path "azure.pna.$Label" -Value $snap
    return $snap
}

function ConvertTo-SqlSidLiteral {
    <# SID literal of an Entra application or managed identity for `CREATE USER ... WITH SID = ..., TYPE = E` (no Graph lookup, no Directory Readers role). The SID is the client ID as a GUID in SQL byte order. #>
    param([Parameter(Mandatory)][string]$ClientId)
    $bytes = ([guid]::Parse($ClientId)).ToByteArray()
    return '0x' + (($bytes | ForEach-Object { $_.ToString('X2') }) -join '')
}

function Get-ProbeLogRows {
    <# Console lines of the job execution carrying a correlation tag, from Log Analytics (ingestion lags by a few minutes). #>
    param([Parameter(Mandatory)][string]$Corr)
    $cid = Get-StateValue 'azure.lawCustomerId'
    if (-not $cid) { return @() }
    $q = "union isfuzzy=true ContainerAppConsoleLogs_CL, ContainerAppConsoleLogs | where TimeGenerated > ago(2h) | extend L = coalesce(column_ifexists('Log_s',''), column_ifexists('Log','')) | where L startswith 'OPS[$Corr]' | order by TimeGenerated asc | project L"
    $r = Invoke-BearerRest -Method POST -Url "https://api.loganalytics.io/v1/workspaces/$cid/query" -Resource 'https://api.loganalytics.io' -Body @{ query = $q }
    if ($r.status -ne 200 -or -not $r.body) { return @() }
    $tbl = @($r.body.tables)[0]
    if (-not $tbl) { return @() }
    return @($tbl.rows | ForEach-Object { [string]$_[0] })
}

function Invoke-OpsRunner {
    <#
    .SYNOPSIS Runs one `ops-runner` Container Apps Job execution inside the VNet and returns its result (the operator cannot reach SQL, Key Vault or Blob).
    .PARAMETER Mode  ping | sql-exec | blob-put | kv-sign-check | net-check (see echo/ops.py).
    .PARAMETER Env   Extra non-secret environment variables for this execution (for example OPS_SQL_B64, OPS_TARGETS_B64).
    .OUTPUTS  @{ ok; status; executionName; requestToStartSec; durationSec; result; log; error }. `ok` needs a Succeeded execution AND result.ok = true.
    .NOTES    Start through ARM REST (no az extension needed); output comes from Log Analytics, so a result takes a few minutes. The job never prints tokens or secrets.
    #>
    param(
        [Parameter(Mandatory)][ValidateSet('ping', 'sql-exec', 'blob-put', 'kv-sign-check', 'net-check')][string]$Mode,
        [hashtable]$Env = @{},
        [int]$TimeoutSeconds = 900
    )
    $az = Get-StateValue 'azure'
    if (-not (Get-Prop $az 'opsJobId') -or -not (Get-Prop $az 'opsImage')) { return @{ ok = $false; status = 'not-ready'; error = 'ops-runner job or image is not provisioned (state azure.opsJobId / azure.opsImage).' } }
    $corr = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $envList = @(@{ name = 'OPS_MODE'; value = $Mode }, @{ name = 'OPS_CORR'; value = $corr })
    foreach ($k in $Env.Keys) { $envList += @{ name = $k; value = [string]$Env[$k] } }
    $apiVer = '2024-03-01'
    $body = @{ template = @{ containers = @(@{ name = 'ops'; image = $az.opsImage; command = @('python', '/app/ops.py'); env = $envList; resources = @{ cpu = 0.5; memory = '1Gi' } }) } }
    $requested = [DateTimeOffset]::UtcNow
    $start = Invoke-AzRest -Method POST -Url "$($az.opsJobId)/start?api-version=$apiVer" -Body $body -AllowFail
    if (Test-AzFailed $start) { return @{ ok = $false; status = 'start-failed'; error = $start.Error } }
    $execName = [string](Get-Prop $start 'name' '')
    if (-not $execName -and (Get-Prop $start 'id')) { $execName = ([string]$start.id).Split('/')[-1] }
    if (-not $execName) {
        $list = Invoke-AzRest -Method GET -Url "$($az.opsJobId)/executions?api-version=$apiVer" -AllowFail
        if (-not (Test-AzFailed $list)) { $execName = [string](@($list.value | Sort-Object { $_.properties.startTime } -Descending | Select-Object -First 1).name) }
    }
    $execUrl = "$($az.opsJobId)/executions/${execName}?api-version=$apiVer"
    $startedAt = $null; $final = $null
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 5
        $e = Invoke-AzRest -Method GET -Url $execUrl -AllowFail
        if (Test-AzFailed $e) { continue }
        $st = [string](Get-Prop $e.properties 'status' '')
        if (-not $startedAt -and (Get-Prop $e.properties 'startTime')) { $startedAt = [DateTimeOffset]::Parse([string]$e.properties.startTime) }
        if ($st -in 'Succeeded', 'Failed', 'Stopped', 'Degraded') { $final = $e; break }
    }
    if (-not $final) { return @{ ok = $false; status = 'timeout'; executionName = $execName; error = "Execution did not finish within $TimeoutSeconds s." } }
    $status = [string]$final.properties.status
    $ended = if (Get-Prop $final.properties 'endTime') { [DateTimeOffset]::Parse([string]$final.properties.endTime) } else { [DateTimeOffset]::UtcNow }
    $lines = @()
    $logDeadline = (Get-Date).AddSeconds(480)
    do {
        $lines = @(Get-ProbeLogRows -Corr $corr)
        if (@($lines | Where-Object { $_ -match '^OPS\[[0-9a-f]+\] RESULT ' }).Count -gt 0) { break }
        Start-Sleep -Seconds 20
    } while ((Get-Date) -lt $logDeadline)
    $resultLine = $lines | Where-Object { $_ -match '^OPS\[[0-9a-f]+\] RESULT ' } | Select-Object -Last 1
    $result = $null
    if ($resultLine) { try { $result = ($resultLine -replace '^OPS\[[0-9a-f]+\] RESULT ', '') | ConvertFrom-Json -AsHashtable -Depth 30 } catch { $result = @{ ok = $false; parseError = 'RESULT line is not valid JSON' } } }
    $ok = ($status -eq 'Succeeded') -and $result -and [bool](Get-Prop $result 'ok' $false)
    return @{
        ok = [bool]$ok; status = $status; executionName = $execName; mode = $Mode
        requestToStartSec = $(if ($startedAt) { [math]::Round(($startedAt - $requested).TotalSeconds, 1) } else { $null })
        durationSec = $(if ($startedAt) { [math]::Round(($ended - $startedAt).TotalSeconds, 1) } else { $null })
        result = $result; log = @($lines | Select-Object -First 40 | ForEach-Object { Hide-Secrets $_ })
        error = $(if (-not $resultLine) { 'No RESULT line was found in Log Analytics (ingestion delay, a missing image, or the job failed before printing).' } else { $null })
    }
}
