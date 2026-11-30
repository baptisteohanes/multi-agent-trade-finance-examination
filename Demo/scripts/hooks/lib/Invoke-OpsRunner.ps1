#requires -Version 7.0
<#
.SYNOPSIS
    Invoke-OpsRunner: starts one execution of the in-VNet `ops-runner` Container Apps Job from the operator machine, waits for it and returns its result.
.DESCRIPTION
    The operator machine cannot reach the private data planes (SQL, Key Vault, Blob). Every SQL or Blob step of the demo (schema, SQL users, seed, reset, directory sync,
    warm-up ping, pack upload) therefore runs in the job, and this function is the ONLY way other phases reach those data planes (interfaces.md section 20, ADR-006).

    ORIGIN: adapted from Demo/scripts/probes/lib/ProbeAzure.ps1 `Invoke-OpsRunner` (G0-proven) with the fixes the G0 re-run recorded:
      D12  the start request goes to the FULL ARM URL `https://management.azure.com<job id>/start?api-version=...` (a bare resource ID has no token audience)
      D13  the body is `{ "containers": [ ... ] }`, never `{ "template": { ... } }` (ARM rejects it)
      D16  an execution override REPLACES the container definition: the container entry repeats name, image (by digest), resources and the FULL static env of the template,
           including AZURE_CLIENT_ID (without it a user-assigned token request returns HTTP 400), and adds `args`. The current template is read from ARM and only `args` change.
      D15  every timestamp (ConvertFrom-Json already yields [datetime]) is converted with the invariant culture, so the fr-FR operator machine cannot break it
      D14  every property read of a REST body goes through Get-Prop / Get-PropPath, so a failed start cannot mask its own error
      D17  `${name}` before `?` and `:` in strings
      D8   the console output is read back from Log Analytics (`ContainerAppConsoleLogs`; the `_CL` name of the probe is accepted too) filtered on the run ID.
           DEV-085: the LIVE console stream of the running execution (see Update-JobLiveLogs) is read first, so the result does not wait 4 to 8 minutes for ingestion; Log Analytics is the fallback.
    Arguments are NON-SECRET JSON of at most 16 KB; the helper refuses anything that looks like a secret. Output lines carry counts and statuses only and are redacted again here.
.NOTES
    Needs the azd environment (or the parameters): OPS_RUNNER_JOB (or OPS_RUNNER_JOB_NAME), OPS_RUNNER_RG (or AZURE_RESOURCE_GROUP), LOG_ANALYTICS_WORKSPACE_ID.
    Dot-source after HookCommon.ps1 (it uses the REST wrappers of EntraCommon.ps1).
#>
Set-StrictMode -Version Latest

$script:OpsApiVersion = '2024-03-01'
$script:OpsModes = @('schema', 'sql-users', 'sql-ping', 'seed', 'reset', 'sync-user-directory', 'blob-put', 'net-check')
$script:OpsPlaceholderImage = 'mcr.microsoft.com/k8se/'
$script:OpsMaxArgumentBytes = 16384

function Test-OpsArgumentsSafe {
    <# Throws when the JSON is larger than 16 KB or looks like it carries a secret (interfaces section 20.2). Returns the JSON text unchanged. #>
    param([Parameter(Mandatory)][string]$Json)
    if ([Text.Encoding]::UTF8.GetByteCount($Json) -gt $script:OpsMaxArgumentBytes) { throw "ops-runner arguments exceed $($script:OpsMaxArgumentBytes) bytes: pass identifiers and counts, never data." }
    $obj = $Json | ConvertFrom-Json -Depth 30 -DateKind String   # strings stay strings: a runDate must not become a [datetime]
    $badName = '^(password|passwd|pwd|secret|client_?secret|token|access_?token|refresh_?token|api_?key|account_?key|shared_?access_?key|connection_?string|sas|sas_?token|private_?key|authorization)$'
    $badValue = 'eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}|(?i)bearer\s+[A-Za-z0-9._\-~+/=]{12,}|(?i)[?&;]sig=[^&\s]{6,}|(?i)(accountkey|sharedaccesskey|password|pwd)\s*=\s*\S{4,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|(?i)\bDefaultEndpointsProtocol='
    $walk = {
        param($node, $path)
        if ($null -eq $node) { return }
        if ($node -is [string]) { if ($node -match $badValue) { throw "ops-runner argument '$path' looks like a secret (token, key, password or connection string). Arguments are non-secret by contract." } return }
        if ($node -is [System.Collections.IEnumerable] -and $node -isnot [pscustomobject]) { $i = 0; foreach ($x in $node) { & $walk $x "$path[$i]"; $i++ }; return }
        if ($node -is [pscustomobject]) {
            foreach ($p in $node.PSObject.Properties) {
                if ($p.Name -match $badName) { throw "ops-runner argument name '$($p.Name)' is not allowed: arguments are non-secret by contract." }
                & $walk $p.Value "$path.$($p.Name)"
            }
        }
    }
    & $walk $obj '$'
    return $Json.Trim()   # the caller's own compact JSON, unchanged (no round trip through objects)
}

function New-OpsRunnerStartBody {
    <#
    .SYNOPSIS Pure function: the body of the job start request from the job's current template (D13, D16). Only `args` are new; everything else is repeated from the template.
    .PARAMETER Template  properties.template of the job resource (containers with name, image, resources, env).
    #>
    param([Parameter(Mandatory)]$Template, [Parameter(Mandatory)][AllowEmptyCollection()][string[]]$ContainerArgs)
    $containers = @(Get-Prop $Template 'containers' @())
    if ($containers.Count -lt 1) { throw 'The ops-runner job has no container in its template.' }
    $c = $containers[0]
    $envList = @(Get-Prop $c 'env' @() | ForEach-Object { $e = @{ name = [string](Get-Prop $_ 'name') }; if ($null -ne (Get-Prop $_ 'value')) { $e.value = [string](Get-Prop $_ 'value') } elseif ($null -ne (Get-Prop $_ 'secretRef')) { $e.secretRef = [string](Get-Prop $_ 'secretRef') }; $e })
    if (-not ($envList | Where-Object { $_.name -eq 'AZURE_CLIENT_ID' })) { throw 'The ops-runner job template carries no AZURE_CLIENT_ID: a user-assigned token request would fail (G0 D16).' }
    $res = Get-Prop $c 'resources'
    $entry = [ordered]@{
        name      = [string](Get-Prop $c 'name' 'ops-runner')
        image     = [string](Get-Prop $c 'image')
        resources = @{ cpu = [double](Get-Prop $res 'cpu' 1); memory = [string](Get-Prop $res 'memory' '2Gi') }
        env       = $envList
        args      = @($ContainerArgs)
    }
    return @{ containers = @($entry) }
}

function ConvertFrom-OpsLogLines {
    <# Parses the JSON lines of the job (`{"ops":"step"...}` and the final `{"ops":"result"...}`). Non-JSON lines are kept as plain text. Everything passes Hide-Secrets again. #>
    param([string[]]$Lines)
    $steps = [System.Collections.Generic.List[object]]::new()
    $result = $null
    $tail = [System.Collections.Generic.List[string]]::new()
    foreach ($l in @($Lines)) {
        if ([string]::IsNullOrWhiteSpace($l)) { continue }
        $clean = Hide-Secrets $l
        $tail.Add($clean)
        $t = $clean.Trim()
        $i = $t.IndexOf('{')
        if ($i -lt 0) { continue }
        try { $o = $t.Substring($i) | ConvertFrom-Json -AsHashtable -Depth 20 } catch { continue }
        if ($o -isnot [System.Collections.IDictionary]) { continue }
        if ((Get-Prop $o 'ops') -eq 'result') { $result = $o }
        elseif ((Get-Prop $o 'ops') -eq 'step') { $steps.Add($o) }
    }
    $last = @($tail | Select-Object -Last 50)
    return @{ result = $result; steps = @($steps); logTail = $last }
}

$script:LaProxyApiVersion = '2020-08-01'
$script:LaWorkspaceListApiVersion = '2023-09-01'
$script:LaResourceIdCache = @{}
$script:LogReadLast = $null
$script:LogReadFailureLimit = 3   # consecutive failed reads (both routes) after which a polling loop stops waiting: a refusal or an error is not ingestion lag. Zero rows from a read that WORKED is "not ingested yet" and never counts.
$script:JobLogApiVersion = '2023-11-02-preview'   # the API version of the job log stream (`az containerapp job logs show` uses it: getAuthToken, replicas, eventStreamEndpoint)

# ---------------------------------------------------------------------------------------------------------------
# DEV-085: the LIVE console of a Container Apps job execution (the log stream of the replica), so a result does not wait 4 to 8 minutes for Log Analytics ingestion.
#   ARM:  POST <job>/getAuthToken            -> a short-lived stream token (properties.token)
#         GET  <job>                         -> properties.eventStreamEndpoint (the host that serves the stream)
#         GET  <job>/executions/<e>/replicas -> the replica name
#   HTTP: GET  <endpoint>/subscriptions/<s>/resourceGroups/<g>/jobs/<j>/executions/<e>/replicas/<r>/containers/<c>/logstream?follow=false&tailLines=300&output=text   (Bearer <stream token>)
# This is what `az containerapp job logs show` calls, without needing the containerapp CLI extension. The stream exists while the replica runs (a finished replica may be gone), so the reader is polled WHILE the
# execution is Running and once more at the end. Anything that goes wrong (no endpoint, no replica, 4xx, timeout, no result line in the lines) is a quiet fallback to Log Analytics: the stream never makes a run fail.
# OPS_RUNNER_LIVE_LOGS=false switches it off. The token and the stream text never leave this process; every line passes Hide-Secrets in ConvertFrom-OpsLogLines.
# ---------------------------------------------------------------------------------------------------------------
function Test-JobLiveLogsEnabled {
    $v = [string](Get-EnvValue -Name 'OPS_RUNNER_LIVE_LOGS' -Default 'true')
    return ($v -notmatch '^(?i:false|0|no|off)$')
}

function New-JobLiveLogReader {
    <# State of one live reader. `JobId` = the ARM id of the job; `Container` = the container name of the template. #>
    param([Parameter(Mandatory)][string]$JobId, [Parameter(Mandatory)][string]$ExecutionName, [Parameter(Mandatory)][string]$Container)
    return @{ JobId = $JobId; Execution = $ExecutionName; Container = $Container; Token = ''; Base = ''; Replica = ''; Lines = [System.Collections.Generic.List[string]]::new(); Seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal); Failures = 0; Reads = 0; Disabled = $false; LastError = '' }
}

function Invoke-JobLogStreamRequest {
    <# The one HTTP read of the stream (the tests replace it). Returns @{ Status; Text } or, for a transport failure, @{ Status = -1; Text = ''; Error }. #>
    param([Parameter(Mandatory)][string]$Url, [Parameter(Mandatory)][string]$Token)
    try {
        $r = Invoke-WebRequest -Uri $Url -Method GET -Headers @{ Authorization = "Bearer $Token" } -SkipHttpErrorCheck -SkipHeaderValidation -TimeoutSec 30
        $raw = $r.Content
        if ($raw -is [byte[]]) { $raw = [Text.Encoding]::UTF8.GetString($raw) }
        return @{ Status = [int]$r.StatusCode; Text = [string]$raw }
    }
    catch { return @{ Status = -1; Text = ''; Error = (Hide-Secrets $_.Exception.Message) } }
}

function Update-JobLiveLogs {
    <# One read of the stream into the reader (`Lines`). Returns $true when lines were read. A step that is merely "not yet" (no replica yet) is not a failure; four consecutive failures disable the reader (`Disabled`, `LastError`). Never throws. #>
    param([Parameter(Mandatory)]$Reader)
    if ($Reader.Disabled) { return $false }
    try {
        $m = [regex]::Match([string]$Reader.JobId, '(?i)^/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft\.App/jobs/([^/]+)$')
        if (-not $m.Success) { throw "the job id '$($Reader.JobId)' is not a Container Apps job resource id" }
        $sub = $m.Groups[1].Value; $rg = $m.Groups[2].Value; $job = $m.Groups[3].Value
        if (-not $Reader.Token -or -not $Reader.Base) {
            $j = Invoke-AzRest -Method GET -Url "$($script:ArmBase)$($Reader.JobId)?api-version=$($script:JobLogApiVersion)" -AllowFail
            $ep = [string](Get-PropPath $j 'properties.eventStreamEndpoint')
            if ((Test-AzFailed $j) -or -not $ep -or $ep.IndexOf('/subscriptions/') -lt 0) { throw "the job has no log stream endpoint (HTTP $(if (Test-AzFailed $j) { $j.ExitCode } else { 200 }))" }
            # DEV-091: ARM answers HTTP 415 to a POST without a body and a Content-Type; `{}` with application/json issues the token (proven read-only on a live job)
            $t = Invoke-AzRest -Method POST -Url "$($script:ArmBase)$($Reader.JobId)/getAuthToken?api-version=$($script:JobLogApiVersion)" -Body @{} -AllowFail
            $tok = [string](Get-PropPath $t 'properties.token')
            if ((Test-AzFailed $t) -or -not $tok) { throw "the log stream token was not issued (HTTP $(if (Test-AzFailed $t) { $t.ExitCode } else { 200 }))" }
            $Reader.Base = $ep.Substring(0, $ep.IndexOf('/subscriptions/')); $Reader.Token = $tok
        }
        if (-not $Reader.Replica) {
            $rep = Invoke-AzRest -Method GET -Url "$($script:ArmBase)$($Reader.JobId)/executions/$($Reader.Execution)/replicas?api-version=$($script:JobLogApiVersion)" -AllowFail
            if (Test-AzFailed $rep) { throw "the replicas of the execution could not be listed (HTTP $($rep.ExitCode))" }
            $first = @(Get-Prop $rep 'value' @()) | Select-Object -First 1
            if (-not $first -or -not [string](Get-Prop $first 'name' '')) { return $false }   # the replica is not there yet: not a failure
            $Reader.Replica = [string](Get-Prop $first 'name' '')
        }
        $url = "$($Reader.Base)/subscriptions/$sub/resourceGroups/$rg/jobs/$job/executions/$($Reader.Execution)/replicas/$($Reader.Replica)/containers/$($Reader.Container)/logstream?follow=false&tailLines=300&output=text"
        $resp = Invoke-JobLogStreamRequest -Url $url -Token $Reader.Token
        $status = [int](Get-Prop $resp 'Status' -1)
        if ($status -eq 200) {
            $new = @(([string](Get-Prop $resp 'Text' '')) -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
            # the stream returns the last 300 lines: lines already read stay, new ones are appended (a long run keeps its early step lines)
            foreach ($l in $new) { if ($Reader.Seen.Add([string]$l)) { $Reader.Lines.Add([string]$l) } }
            $Reader.Reads++; $Reader.Failures = 0
            return ($new.Count -gt 0)
        }
        if ($status -in 401, 403) { $Reader.Token = '' }   # the stream token expired: fetch a new one on the next read
        if ($status -eq 404) { $Reader.Replica = '' }       # the replica is gone or not registered yet
        throw "the log stream answered HTTP $status$(if (Get-Prop $resp 'Error') { ' ' + (Get-Prop $resp 'Error') })"
    }
    catch {
        $Reader.Failures++; $Reader.LastError = Hide-Secrets $_.Exception.Message
        if ($Reader.Failures -ge 4) { $Reader.Disabled = $true }
        return $false
    }
}

function Get-LogReadState {
    <# DEV-073. The outcome of the LAST Log Analytics read (Invoke-LogAnalyticsQuery): @{ ok; source ('data-api' | 'arm-proxy' | 'none'); refused; status; code; message; utc } or $null when nothing was read since Reset-LogReadState. #>
    return $script:LogReadLast
}

function Reset-LogReadState { $script:LogReadLast = $null }

function Get-LogReadFailureText {
    <# Pure. The one-line text of a FAILED read state (a refusal or an error, never "no lines yet"), or '' when the state is $null or ok. #>
    param($State)
    if ($null -eq $State -or [bool](Get-Prop $State 'ok' $true)) { return '' }
    return [string](Get-Prop $State 'message' 'Log Analytics could not be read')
}

function Get-LogAnalyticsResourceId {
    <# ARM resource ID of the workspace whose customerId is $WorkspaceId (read-only listing, first the group, then the subscription); '' when not found. Cached per process. #>
    param([Parameter(Mandatory)][string]$WorkspaceId, [string]$ResourceGroup = '')
    if ($script:LaResourceIdCache.ContainsKey($WorkspaceId)) { return [string]$script:LaResourceIdCache[$WorkspaceId] }
    $sub = $script:DemoConst.SubscriptionId
    $scopes = @()
    if ($ResourceGroup) { $scopes += "$($script:ArmBase)/subscriptions/$sub/resourceGroups/$ResourceGroup/providers/Microsoft.OperationalInsights/workspaces?api-version=$($script:LaWorkspaceListApiVersion)" }
    $scopes += "$($script:ArmBase)/subscriptions/$sub/providers/Microsoft.OperationalInsights/workspaces?api-version=$($script:LaWorkspaceListApiVersion)"
    foreach ($url in $scopes) {
        $r = Invoke-AzRest -Method GET -Url $url -AllowFail
        if (Test-AzFailed $r) { continue }
        $hit = @(@(Get-Prop $r 'value' @()) | Where-Object { [string](Get-PropPath $_ 'properties.customerId') -ieq $WorkspaceId }) | Select-Object -First 1
        if ($hit) { $script:LaResourceIdCache[$WorkspaceId] = [string]$hit.id; return [string]$hit.id }
    }
    return ''
}

function ConvertFrom-LogAnalyticsResponse {
    <# Pure. A Log Analytics query response -> @{ Columns = names; Rows = arrays } (first table). #>
    param($Response)
    $t = @(Get-Prop $Response 'tables' @()) | Select-Object -First 1
    if (-not $t) { return @{ Columns = @(); Rows = @() } }
    return @{ Columns = @(@(Get-Prop $t 'columns' @()) | ForEach-Object { [string](Get-Prop $_ 'name' '') }); Rows = @(@(Get-Prop $t 'rows' @()) | ForEach-Object { , @($_) }) }
}

function Invoke-LogAnalyticsQuery {
    <#
    .SYNOPSIS DEV-073: one KQL query with a REFUSAL that is reported, and the ARM query route as a fallback.
    .DESCRIPTION
        1. The data API (`https://api.loganalytics.io/v1/workspaces/<customerId>/query`). Success: returned.
        2. Any failure (401 / 403 `InsufficientAccessError`, 5xx, a transport error) is NOT "no lines yet": the HTTP status and code are recorded, and the same query is sent through the ARM query route
           `POST https://management.azure.com/<workspace resource id>/api/query?api-version=2020-08-01`, which is authorized by ARM RBAC (the data API answered 403 to the Owner service
           principal for this workspace for hours while the ARM route answered 200 every time).
           `ProxyQuery` is the text for the ARM route when it must differ (on that route `union isfuzzy=true ContainerAppConsoleLogs_CL, ContainerAppConsoleLogs` fails with a SyntaxError when the `_CL` table does not exist,
           so the resource-specific table is queried alone); `ProxyFallbackQueries` are tried after a 400 of the route (another table shape).
        3. Both routes failed: `Ok` is $false and `Message` says so, with the data API status and code. The caller decides (blocked, never "ingestion lag").
       Returns @{ Ok; Source; Columns; Rows; Refused; Status; Code; Message; DataApiStatus; ProxyStatus } and records it as the last read state (Get-LogReadState).
    #>
    param([Parameter(Mandatory)][string]$WorkspaceId, [Parameter(Mandatory)][string]$Query, [string]$ProxyQuery = '', [string[]]$ProxyFallbackQueries = @(), [string]$ResourceGroup = '')
    $res = @{ Ok = $false; Source = 'none'; Columns = @(); Rows = @(); Refused = $false; Status = 0; Code = ''; Message = ''; DataApiStatus = 0; ProxyStatus = 0 }
    $record = {
        $script:LogReadLast = @{ ok = $res.Ok; source = $res.Source; refused = $res.Refused; status = $res.Status; code = $res.Code; message = $res.Message; utc = [DateTimeOffset]::UtcNow.ToString('o') }
        return $res
    }
    $r = Invoke-AzRest -Method POST -Url "https://api.loganalytics.io/v1/workspaces/$WorkspaceId/query" -Resource 'https://api.loganalytics.io' -Body @{ query = $Query } -AllowFail
    if (-not (Test-AzFailed $r)) {
        $p = ConvertFrom-LogAnalyticsResponse -Response $r
        $res.Ok = $true; $res.Source = 'data-api'; $res.Columns = @($p.Columns); $res.Rows = @($p.Rows)
        return (& $record)
    }
    $res.DataApiStatus = [int]$r.ExitCode
    $res.Refused = ($res.DataApiStatus -in 401, 403)
    $dataText = "HTTP $($r.ExitCode)$(if ($r.Error) { ' ' + (([string]$r.Error) -replace '\s+', ' ').Trim() })"
    if ($dataText.Length -gt 240) { $dataText = $dataText.Substring(0, 237) + '...' }
    $proxyText = ''
    $rid = ''
    try { $rid = Get-LogAnalyticsResourceId -WorkspaceId $WorkspaceId -ResourceGroup $ResourceGroup } catch { $proxyText = "the workspace could not be resolved: $(Hide-Secrets $_.Exception.Message)" }
    if ($rid) {
        $queries = @($(if ($ProxyQuery) { $ProxyQuery } else { $Query })) + @($ProxyFallbackQueries | Where-Object { $_ })
        foreach ($q in $queries) {
            $pr = Invoke-AzRest -Method POST -Url "$($script:ArmBase)${rid}/api/query?api-version=$($script:LaProxyApiVersion)" -Body @{ query = $q } -AllowFail
            if (-not (Test-AzFailed $pr)) {
                $p = ConvertFrom-LogAnalyticsResponse -Response $pr
                $res.Ok = $true; $res.Source = 'arm-proxy'; $res.Columns = @($p.Columns); $res.Rows = @($p.Rows); $res.ProxyStatus = 200
                $res.Status = $res.DataApiStatus; $res.Message = "the Log Analytics data API failed ($dataText); the ARM query route answered"
                return (& $record)
            }
            $res.ProxyStatus = [int]$pr.ExitCode
            $proxyText = "HTTP $($pr.ExitCode)$(if ($pr.Error) { ' ' + (([string]$pr.Error) -replace '\s+', ' ').Trim() })"
            if ($proxyText.Length -gt 240) { $proxyText = $proxyText.Substring(0, 237) + '...' }
            if ($pr.ExitCode -ne 400) { break }   # a 400 is a query problem of that table shape: try the next one; anything else is the route itself failing
        }
    }
    elseif (-not $proxyText) { $proxyText = 'the workspace resource ID was not found (no read access to the workspace listing)' }
    $res.Status = $res.DataApiStatus
    $res.Code = $(if ($res.Refused) { 'refused' } else { 'error' })
    $res.Message = "Log Analytics could not be read: the data API $(if ($res.Refused) { 'REFUSED the query' } else { 'failed' }) ($dataText) and the ARM query route failed too ($proxyText). This is not 'no lines yet': the outcome of the run is unknown, not failed"
    return (& $record)
}

function Get-OpsRunnerLogLines {
    <# Console lines of one run from Log Analytics (ingestion lags by 1 to 3 minutes; up to about 5). $RunId is a GUID (validated), so it is safe inside the query.
       DEV-073: a refused or failed read is no longer an empty list that looks like "not ingested yet": it falls back to the ARM query route and, when that fails too, the state is recorded (Get-LogReadState). #>
    param([Parameter(Mandatory)][string]$WorkspaceId, [Parameter(Mandatory)][string]$RunId, [string]$ResourceGroup = '')
    if ($RunId -notmatch '^[0-9a-fA-F-]{36}$') { throw 'RunId must be a GUID.' }
    if ($WorkspaceId -notmatch '^[0-9a-fA-F-]{36}$') { throw 'LOG_ANALYTICS_WORKSPACE_ID must be the workspace customer ID (GUID).' }
    $q = "union isfuzzy=true ContainerAppConsoleLogs_CL, ContainerAppConsoleLogs | where TimeGenerated > ago(3h) | extend L = coalesce(column_ifexists('Log_s',''), column_ifexists('Log','')) | where L contains '$RunId' | order by TimeGenerated asc | project L"
    $proxy = "ContainerAppConsoleLogs | where TimeGenerated > ago(3h) | where Log contains '$RunId' | order by TimeGenerated asc | project L = Log"
    $proxyCl = "ContainerAppConsoleLogs_CL | where TimeGenerated > ago(3h) | where Log_s contains '$RunId' | order by TimeGenerated asc | project L = Log_s"
    if (-not $ResourceGroup) { $ResourceGroup = Get-EnvValue -Name 'AZURE_RESOURCE_GROUP' -Default '' }
    $r = Invoke-LogAnalyticsQuery -WorkspaceId $WorkspaceId -Query $q -ProxyQuery $proxy -ProxyFallbackQueries @($proxyCl) -ResourceGroup $ResourceGroup
    if (-not $r.Ok) { return @() }
    return @(@($r.Rows) | ForEach-Object { [string]@($_)[0] })
}

function Invoke-OpsRunner {
    <#
    .SYNOPSIS Runs the in-VNet ops-runner job and returns @{ RunId; ExecutionName; Status; ExitCode; Result; LogTail; RequestToStartSec; DurationSec; Warnings }.
    .PARAMETER Mode      One or more of: schema, sql-users, sql-ping, seed, reset, sync-user-directory, blob-put, net-check. Several modes run in order in ONE execution and stop at the first failure.
    .PARAMETER Arguments Hashtable or JSON string. Non-secret, at most 16 KB. Flat keys are shared by all modes; a key named like a mode (for example "schema") holds arguments for that mode only.
    .NOTES    Throws when the job or its image is missing, when the start request fails and on timeout. A failed execution is RETURNED (Status Failed); use Assert-OpsResult to turn it into an error.
    #>
    param(
        [Parameter(Mandatory)][string[]]$Mode,
        $Arguments = @{},
        [int]$TimeoutSeconds = 900,
        [string]$JobName,
        [string]$ResourceGroup,
        [string]$WorkspaceId,
        [int]$PollSeconds = 10,
        # DEV-070: Log Analytics ingestion of the Container Apps console lines lagged the job by 7 min 41 s in an earlier walking-skeleton run (the old 480 s window ended before the lines arrived).
        # Default 1200 s, the wait of the skeleton client job (SkeletonClient.ps1). Configurable: pass -LogWaitSeconds, or set OPS_RUNNER_LOG_WAIT_SECONDS (seconds) when the parameter is not passed.
        [int]$LogWaitSeconds = 1200,
        [int]$LogPollSeconds = 20,
        # DEV-085: while the execution runs, the live console stream is read this often (seconds); the status poll keeps PollSeconds
        [int]$LivePollSeconds = 4
    )
    if (-not $PSBoundParameters.ContainsKey('LogWaitSeconds')) {
        $configuredWait = Get-EnvValue -Name 'OPS_RUNNER_LOG_WAIT_SECONDS' -Default ''
        if ($configuredWait -match '^[0-9]{1,5}$' -and [int]$configuredWait -ge 1) { $LogWaitSeconds = [int]$configuredWait }
    }
    foreach ($m in $Mode) { if ($m -notin $script:OpsModes) { throw "Unknown ops-runner mode '$m'. Known: $($script:OpsModes -join ', ')." } }
    if (-not $JobName) { $JobName = Get-EnvValue -Name 'OPS_RUNNER_JOB' -Default (Get-EnvValue -Name 'OPS_RUNNER_JOB_NAME') }
    if (-not $ResourceGroup) { $ResourceGroup = Get-EnvValue -Name 'OPS_RUNNER_RG' -Default (Get-EnvValue -Name 'AZURE_RESOURCE_GROUP') }
    if (-not $WorkspaceId) { $WorkspaceId = Get-EnvValue -Name 'LOG_ANALYTICS_WORKSPACE_ID' }
    if (-not $JobName -or -not $ResourceGroup) { throw 'The ops-runner job is not known: set OPS_RUNNER_JOB_NAME and AZURE_RESOURCE_GROUP (azd provision outputs) or pass -JobName and -ResourceGroup.' }
    $json = if ($Arguments -is [string]) { $Arguments } else { ($Arguments | ConvertTo-Json -Depth 30 -Compress) }
    if ([string]::IsNullOrWhiteSpace($json) -or $json -eq 'null') { $json = '{}' }
    $json = Test-OpsArgumentsSafe -Json $json

    $jobId = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.App/jobs/$JobName"
    $job = Invoke-AzRest -Method GET -Url "$($script:ArmBase)${jobId}?api-version=$($script:OpsApiVersion)" -AllowFail
    if (Test-AzFailed $job) {
        if ($job.ExitCode -eq 404) { throw "The ops-runner job '$JobName' does not exist in $ResourceGroup. Provision first (azd provision)." }
        throw "Reading the ops-runner job failed: $($job.Error)"
    }
    $template = Get-PropPath $job 'properties.template'
    $image = [string](Get-PropPath (@(Get-Prop $template 'containers' @()) | Select-Object -First 1) 'image')
    if (-not $image -or $image.StartsWith($script:OpsPlaceholderImage)) { throw "The ops-runner image is not built yet (the job still runs the placeholder '$image'). Run the postprovision hook, which builds it with 'az acr build'." }

    $runId = [guid]::NewGuid().ToString()
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
    $body = New-OpsRunnerStartBody -Template $template -ContainerArgs @('--mode', ($Mode -join ','), '--args-b64', $b64, '--run-id', $runId)
    $requested = [DateTimeOffset]::UtcNow
    $start = Invoke-AzRest -Method POST -Url "$($script:ArmBase)${jobId}/start?api-version=$($script:OpsApiVersion)" -Body $body -AllowFail
    if (Test-AzFailed $start) { throw "Starting the ops-runner job failed (HTTP $($start.ExitCode)): $($start.Error)" }
    $execName = [string](Get-Prop $start 'name' '')
    if (-not $execName -and (Get-Prop $start 'id')) { $execName = ([string]$start.id).Split('/')[-1] }
    if (-not $execName) { throw 'The start request returned no execution name.' }
    $execUrl = "$($script:ArmBase)${jobId}/executions/${execName}?api-version=$($script:OpsApiVersion)"

    # DEV-085: the live console of the execution (read while it runs and once more at the end); Log Analytics stays the fallback
    $live = $null
    if (Test-JobLiveLogsEnabled) { $live = New-JobLiveLogReader -JobId $jobId -ExecutionName $execName -Container ([string](Get-PropPath (@(Get-Prop $template 'containers' @()) | Select-Object -First 1) 'name')) }
    $startedAt = $null; $final = $null; $running = $false
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $nextStatus = Get-Date
    while ((Get-Date) -lt $deadline) {
        $step = if ($live -and $running -and -not $live.Disabled -and $PollSeconds -gt 0) { [math]::Min($PollSeconds, $LivePollSeconds) } else { $PollSeconds }
        if ($step -gt 0) { Start-Sleep -Seconds $step }
        if ((Get-Date) -lt $nextStatus) { if ($live -and $running) { $null = Update-JobLiveLogs -Reader $live }; continue }
        $nextStatus = (Get-Date).AddSeconds($PollSeconds)
        $e = Invoke-AzRest -Method GET -Url $execUrl -AllowFail
        if (Test-AzFailed $e) { continue }
        $st = [string](Get-PropPath $e 'properties.status')
        if (-not $startedAt -and (Get-PropPath $e 'properties.startTime')) { $startedAt = ConvertTo-DateTimeOffset (Get-PropPath $e 'properties.startTime') }
        if ($st -eq 'Running') { $running = $true; if ($live) { $null = Update-JobLiveLogs -Reader $live } }
        if ($st -in 'Succeeded', 'Failed', 'Stopped', 'Degraded') { $final = $e; break }
    }
    if (-not $final) { throw "The ops-runner execution $execName did not finish within $TimeoutSeconds s (run $runId)." }
    $status = [string](Get-PropPath $final 'properties.status')
    $ended = if (Get-PropPath $final 'properties.endTime') { ConvertTo-DateTimeOffset (Get-PropPath $final 'properties.endTime') } else { [DateTimeOffset]::UtcNow }

    $warnings = [System.Collections.Generic.List[string]]::new()
    $parsed = @{ result = $null; steps = @(); logTail = @() }
    $logRead = $null; $logSource = 'none'; $liveNote = ''
    if ($live) {
        if (-not $live.Disabled) { $null = Update-JobLiveLogs -Reader $live }   # the last lines of the replica, when the stream still answers after the exit
        $liveParsed = ConvertFrom-OpsLogLines -Lines @($live.Lines)
        if ($liveParsed.result) {
            $parsed = $liveParsed; $logSource = 'live-stream'
            $logRead = @{ ok = $true; source = 'live-stream'; refused = $false; status = 200; code = ''; message = ''; utc = [DateTimeOffset]::UtcNow.ToString('o') }
        }
        else { $liveNote = "the live log stream gave no result line ($(if ($live.LastError) { $live.LastError } elseif (@($live.Lines).Count -gt 0) { "$(@($live.Lines).Count) line(s) read, the job had not printed its result yet" } else { 'no line read' })): Log Analytics is read instead" }
    }
    if ($logSource -eq 'live-stream') { }   # the result came from the live stream: Log Analytics is not waited for
    elseif ($WorkspaceId) {
        $logSource = 'log-analytics'
        $logDeadline = (Get-Date).AddSeconds($LogWaitSeconds)
        $failedReads = 0
        do {
            Reset-LogReadState
            $lines = @(Get-OpsRunnerLogLines -WorkspaceId $WorkspaceId -RunId $runId)
            $logRead = Get-LogReadState
            $parsed = ConvertFrom-OpsLogLines -Lines $lines
            if ($parsed.result) { break }
            # DEV-073: a refused or failed read (both routes) is NOT ingestion lag. After a few consecutive failures the wait stops (it used to burn the whole 1 200 s) and the refusal is reported.
            # DEV-083: a read that WORKED and returned no line yet is "not ingested yet": it keeps waiting up to LogWaitSeconds and never counts as a failed read.
            if ($logRead -and -not [bool](Get-Prop $logRead 'ok' $true)) { $failedReads++; if ($failedReads -ge $script:LogReadFailureLimit) { break } } else { $failedReads = 0 }
            if ($LogPollSeconds -gt 0) { Start-Sleep -Seconds $LogPollSeconds } else { break }
        } while ((Get-Date) -lt $logDeadline)
        if (-not $parsed.result) {
            $failure = Get-LogReadFailureText -State $logRead
            if ($failure) { $warnings.Add("$failure (ops-runner run $runId, execution $execName; the execution status is $status).") }
            else { $warnings.Add("No result line was found in Log Analytics after waiting $LogWaitSeconds s (ingestion lags the job by 4 to 8 minutes, 7 min 41 s measured; or the job failed before it printed). The execution status is $status.") }
        }
        elseif ($logRead -and [string](Get-Prop $logRead 'source' '') -eq 'arm-proxy') { $warnings.Add("The console lines were read through the ARM query route: $(Get-Prop $logRead 'message' '')") }
    }
    else { $warnings.Add('LOG_ANALYTICS_WORKSPACE_ID is not set: the console output of the job could not be read; only the execution status is known.') }
    $result = $parsed.result
    if ($result -and (Get-Prop $result 'status') -eq 'not-built') { $warnings.Add('A seed payload mode reported not-built: the seed payload (Demo/scripts/seed/payload) is not in the image. Run the postprovision hook to stage it and rebuild the image.') }
    $exit = if ($result -and $null -ne (Get-Prop $result 'exitCode')) { [int]$result.exitCode } elseif ($status -eq 'Succeeded') { 0 } else { 1 }
    return [pscustomobject]@{
        RunId = $runId; ExecutionName = $execName; Status = $status; ExitCode = $exit; Result = $result; Steps = @($parsed.steps); LogTail = @($parsed.logTail)
        RequestToStartSec = $(if ($startedAt) { [math]::Round(($startedAt - $requested).TotalSeconds, 1) } else { $null })
        DurationSec = $(if ($startedAt) { [math]::Round(($ended - $startedAt).TotalSeconds, 1) } else { $null })
        Warnings = @($warnings)
        LogRead = $logRead
        LogSource = $logSource
        LiveLogNote = $liveNote
    }
}

function Assert-OpsResult {
    <# Throws (with the redacted log tail) unless the execution Succeeded AND the final line says ok or not-built. Returns the result object otherwise. #>
    param([Parameter(Mandatory)]$Run, [string]$What = 'ops-runner')
    $st = [string](Get-Prop (Get-Prop $Run 'Result') 'status')
    if ($Run.Status -ne 'Succeeded' -or ($Run.Result -and $st -notin @('ok', 'not-built')) -or (-not $Run.Result -and $Run.ExitCode -ne 0)) {
        $tail = (@($Run.LogTail) | Select-Object -Last 12) -join "`n"
        throw "$What failed (status $($Run.Status), exit $($Run.ExitCode), result '$st', run $($Run.RunId)).`n$tail"
    }
    return $Run.Result
}
