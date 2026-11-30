#requires -Version 7.0
<#
.SYNOPSIS
    Warm-up for demo windows: app health routes, SQL resume through the in-VNet job, then docs-service LAST with the ClamAV daemon warm call, per-hop timing.
.DESCRIPTION
    Used together with the `demoWarm` Bicep parameter (minReplicas 1 for mcp-adapters, docs-service and the sim-* apps; `azd env set DEMO_WARM true` then `azd provision`). `DEMO_WARM=true` is the
    demo-window configuration (project decision, DEV-071); `postdown` resets it to false.
    Order (DEV-071: an earlier walking-skeleton run showed KEDA scaling docs-service to zero while the SQL resume was still running, so the next run paid docs-service plus ClamAV startup):
    1. Calls the `/healthz` route of every app EXCEPT docs-service twice (first call = cold start, second = warm) and the Function app's `/api/healthz`; times each hop. The health routes never touch SQL.
    2. Resumes the serverless SQL database with ONE non-polling query through `Invoke-OpsRunner -Mode sql-ping` (the operator machine cannot reach SQL) and records the job start latency
       (`requestToStartSec`) and the execution time. Never run this on a timer.
    3. docs-service LAST, so its replica (and the ClamAV sidecar) is freshly up when the run starts: `/healthz` twice, then the ClamAV warm call -ClamAvPath (default `GET /docs/scan/status`, which asks clamd for
       its version, so the daemon has loaded its signatures). That route needs a platform token of the workflow or workbench identity: the script sends the operator's token for ENTRA_PLATFORM_APP_ID_URI when it can get one
       and retries a 503 SCAN_UNAVAILABLE (sidecar not ready) every 10 s up to -ClamAvTimeoutSeconds. When the route answers 401 or 403 (the operator holds no such role) the daemon cannot be proven ready from here: the
       script then waits -ClamAvSettleSeconds (default 45) after a COLD docs-service start (the first hop took more than 3 s) and records `mode = unauthenticated`. That 401 is EXPECTED from the operator machine (project decision
): it is reported as a note, never a defect; the skeleton harness records it as an information sub-check. docs-service has no anonymous readiness route today (only `/healthz`, which touches nothing); an anonymous
       `GET /readyz` that asks clamd `PING` (no SQL, no scan) would let this script prove the daemon ready: a docs-service change, listed for its owner in the earlier-revision record. Start the run right after the script: with
       DEMO_WARM=true the replica stays up, without it KEDA scales it to zero again after about 10 idle minutes.
    Writes `.azure/<env>/warmup-<UTC timestamp>.json` (timings and statuses only). The cold and warm TOOL round trips (an agent step through APIM) are measured by the skeleton harness;
    this script records the hop times they are made of.
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName,
    [string]$ClamAvPath = '/docs/scan/status',
    [int]$TimeoutSeconds = 150,
    [int]$ClamAvTimeoutSeconds = 150,
    [int]$ClamAvSettleSeconds = 45,
    [switch]$SkipSql
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/Invoke-OpsRunner.ps1')

function Measure-Hop {
    <# One GET (health routes are excluded from Easy Auth and need no token; -Token adds a bearer for an authenticated route). Returns @{ name; url; status; ms; error }. #>
    param([string]$Name, [string]$Url, [int]$TimeoutSeconds = 150, [string]$Token)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $hdr = @{}; if ($Token) { $hdr.Authorization = "Bearer $Token" }
    try { $r = Invoke-WebRequest -Uri $Url -Headers $hdr -SkipHttpErrorCheck -TimeoutSec $TimeoutSeconds; return @{ name = $Name; url = $Url; status = [int]$r.StatusCode; ms = [int]$sw.ElapsedMilliseconds; error = $null } }
    catch { return @{ name = $Name; url = $Url; status = -1; ms = [int]$sw.ElapsedMilliseconds; error = (Hide-Secrets $_.Exception.GetType().Name) } }
}

function Invoke-ClamAvWarm {
    <# The ClamAV warm call (DEV-071). 200 = clamd answered VERSION (ready); 503 = SCAN_UNAVAILABLE, the sidecar is not ready yet: retried every 10 s up to TimeoutSeconds; 401 or 403 = the route needs a role the
       operator does not hold: not provable from here (mode `unauthenticated`), after a cold docs-service start the caller waits SettleSeconds instead. Returns @{ name; url; status; ms; error; mode; ready; attempts; settleSec }. #>
    param([Parameter(Mandatory)][string]$Url, [string]$Token, [int]$TimeoutSeconds = 150, [int]$SettleSeconds = 45, [bool]$DocsWasCold = $false)
    $sw = [Diagnostics.Stopwatch]::StartNew(); $attempts = 0; $settled = 0
    do {
        $attempts++
        $m = Measure-Hop -Name 'docs-service clamav' -Url $Url -TimeoutSeconds 60 -Token $Token
        if ($m.status -eq 200) { $m.mode = $(if ($Token) { 'authenticated' } else { 'anonymous' }); $m.ready = $true; break }
        if ($m.status -in 401, 403) { $m.mode = 'unauthenticated'; $m.ready = $false; break }
        $m.mode = $(if ($Token) { 'authenticated' } else { 'anonymous' }); $m.ready = $false
        if ($sw.Elapsed.TotalSeconds -lt $TimeoutSeconds) { Start-Sleep -Seconds 10 }
    } while ($sw.Elapsed.TotalSeconds -lt $TimeoutSeconds)
    if ($m.mode -eq 'unauthenticated' -and $DocsWasCold -and $SettleSeconds -gt 0) { $settled = $SettleSeconds; Start-Sleep -Seconds $SettleSeconds }
    $m.attempts = $attempts; $m.settleSec = $settled; $m.ms = [int]$sw.ElapsedMilliseconds
    return $m
}

$h = Initialize-Hook -Hook 'warm-up' -Environment $EnvironmentName
$envName = $h.Environment
$apps = [ordered]@{
    'workbench' = 'SERVICE_WORKBENCH_URI'; 'approval-service' = 'SERVICE_APPROVAL_SERVICE_URI'; 'mcp-adapters' = 'SERVICE_MCP_ADAPTERS_URI'
    'sim-trade-finance' = 'SERVICE_SIM_TRADE_FINANCE_URI'; 'sim-core-banking' = 'SERVICE_SIM_CORE_BANKING_URI'; 'sim-screening' = 'SERVICE_SIM_SCREENING_URI'; 'sim-payment-hub' = 'SERVICE_SIM_PAYMENT_HUB_URI'
}   # docs-service is deliberately NOT here: it is woken LAST (DEV-071)
Write-HookPlan -Hook 'warm-up' -Reads @('SERVICE_*_URI values of the azd environment') -Items @(
    'GET /healthz of 7 apps (not docs-service) and /api/healthz of the Function app, twice each (cold, then warm), timing every hop',
    $(if ($SkipSql) { 'skip the SQL resume (-SkipSql)' } else { 'start the ops-runner job once: sql-ping (resumes the serverless database; one query, no polling)' }),
    "wake docs-service LAST (after the SQL resume): /healthz twice, then $ClamAvPath to warm the ClamAV daemon"
)
if ((Get-EnvValue -Name 'DEMO_WARM' -Default 'false') -ne 'true') { Write-Warn 'DEMO_WARM is not true: replicas scale to zero between calls. For a demo window run: azd env set DEMO_WARM true; azd provision.' }

$hops = [System.Collections.Generic.List[hashtable]]::new()
$targets = [ordered]@{}
foreach ($a in $apps.Keys) { $u = Get-EnvValue -Name $apps[$a] -Default ''; if ($u) { $targets[$a] = "$($u.TrimEnd('/'))/healthz" } else { Write-Warn "$($apps[$a]) is not set: $a skipped." } }
$wf = Get-EnvValue -Name 'SERVICE_WORKFLOW_URI' -Default ''
if ($wf) { $targets['workflow'] = "$($wf.TrimEnd('/'))/api/healthz" }
foreach ($pass in 'cold', 'warm') {
    foreach ($n in $targets.Keys) {
        $m = Measure-Hop -Name $n -Url $targets[$n] -TimeoutSeconds $TimeoutSeconds
        $m.pass = $pass; $hops.Add($m)
        Write-Host ("  {0,-5} {1,-18} {2,4} {3,7} ms" -f $pass, $n, $m.status, $m.ms)
    }
}
$sql = $null
if (-not $SkipSql) {
    $run = Invoke-OpsRunner -Mode 'sql-ping' -TimeoutSeconds 600
    $null = Assert-OpsResult -Run $run -What 'ops-runner sql-ping'
    $sql = @{ jobStartLatencySec = $run.RequestToStartSec; executionSec = $run.DurationSec; resumeMs = (Get-Prop (Get-Prop $run.Result 'counts' @{}) 'sql-ping.resumeMs') }
    Write-Step "sql-ping: job start $($sql.jobStartLatencySec) s, execution $($sql.executionSec) s, resume $($sql.resumeMs) ms."
}
# docs-service LAST (DEV-071): after the SQL resume, so that the replica and the ClamAV sidecar are freshly up when the run starts
$clam = $null
$docs = Get-EnvValue -Name 'SERVICE_DOCS_SERVICE_URI' -Default ''
if ($docs) {
    if ($ClamAvPath -notmatch '^/[A-Za-z0-9._/-]*$') { throw 'ClamAvPath must be a plain absolute path.' }
    $docsCold = $false
    foreach ($pass in 'cold', 'warm') {
        $m = Measure-Hop -Name 'docs-service' -Url "$($docs.TrimEnd('/'))/healthz" -TimeoutSeconds $TimeoutSeconds
        $m.pass = $pass; $hops.Add($m)
        if ($pass -eq 'cold' -and $m.ms -gt 3000) { $docsCold = $true }
        Write-Host ("  {0,-5} {1,-18} {2,4} {3,7} ms" -f $pass, 'docs-service', $m.status, $m.ms)
    }
    $token = $null
    $aud = Get-EnvValue -Name 'ENTRA_PLATFORM_APP_ID_URI' -Default ''
    if ($aud) {
        # -NoRelogin: a consent or role problem must not open an interactive sign-in from a warm-up; the call then runs without a token and reports `unauthenticated`
        $t = Invoke-Az -ArgList @('account', 'get-access-token', '--resource', $aud, '--query', 'accessToken', '--output', 'tsv') -AllowFail -Text -NoRelogin
        if (-not (Test-AzFailed $t) -and $t) { $token = [string]$t }
    }
    $clam = Invoke-ClamAvWarm -Url "$($docs.TrimEnd('/'))$ClamAvPath" -Token $token -TimeoutSeconds $ClamAvTimeoutSeconds -SettleSeconds $ClamAvSettleSeconds -DocsWasCold $docsCold
    $token = $null
    Write-Host ("  clamav {0,4} {1,7} ms (mode {2}, ready {3}, attempts {4}, settle {5} s)" -f $clam.status, $clam.ms, $clam.mode, $clam.ready, $clam.attempts, $clam.settleSec)
}
else { Write-Warn 'SERVICE_DOCS_SERVICE_URI is not set: docs-service and the ClamAV warm call were skipped.' }
$report = [ordered]@{ environment = $envName; capturedUtc = (Get-UtcStamp); demoWarm = (Get-EnvValue -Name 'DEMO_WARM' -Default 'false'); hops = @($hops); clamav = $clam; sql = $sql }
$dir = Get-AzdEnvDir $envName
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
$file = Join-Path $dir ("warmup-{0}.json" -f ([DateTimeOffset]::UtcNow.ToString('yyyyMMddTHHmmssZ', [System.Globalization.CultureInfo]::InvariantCulture)))
Set-Content -Path $file -Value ($report | ConvertTo-Json -Depth 6) -Encoding utf8
$bad = @($hops | Where-Object { $_.status -ne 200 })
Write-Step "warm-up written to $file ($($bad.Count) hop(s) did not answer 200)."
if ($bad.Count -gt 0) { Write-Warn "Not 200: $(($bad | ForEach-Object { "$($_.name)=$($_.status)" }) -join ', ')" }
if ($clam -and -not $clam.ready) {
    # project decision: a 401 / 403 is the EXPECTED answer from the operator machine (the route needs a platform role of the workflow or workbench identity): a note, not a warning, and not a defect
    $why = "docs-service answered $($clam.status) on $ClamAvPath (mode $($clam.mode)): the daemon could not be proven loaded from this machine$(if ($clam.settleSec) { "; waited $($clam.settleSec) s after the cold start" })"
    if ($clam.mode -eq 'unauthenticated') { Write-Step "ClamAV warm call: $why. Expected: the route needs a platform role the operator does not hold." } else { Write-Warn "ClamAV warm call: $why." }
}
