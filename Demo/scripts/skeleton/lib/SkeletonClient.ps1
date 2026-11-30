#requires -Version 7.0
<#
.SYNOPSIS
    The skeleton client job and the Foundry helper wrappers of the walking skeleton. Dot-source after SkeletonCommon.ps1.
.DESCRIPTION
    Three things of Gate GS cannot be done from the operator machine (private data planes; Easy Auth admits only named identities), so a small, labelled, SKELETON-ONLY Container Apps job
    runs `tools/skeleton_client.py` inside the estate (see that file and README.md for the exact list of what it may do):

      job-skel-client-<env>    manual-trigger job in the same Container Apps environment, the ops-runner image (Python, ODBC 18, requests, azure-identity), user-assigned identities
                               id-ops-runner (image pull and SQL), id-workbench (stand-in for the unbuilt workbench) and id-workflow (the kill-switch writer and the "verifier" of T4 and T5).
                               Created by `New-SkelClientJobBody` from the ops-runner job's own definition (same environment, registry and static environment), deleted by Remove-SkelClientJob
                               and, in any case, with the resource group at teardown.
      Start                    ARM `start` with a container override that repeats name, image, resources and the full environment of the template (G0 D16), sets `command`
                               (`python -c <bootstrap>`) and passes the client script and the plan as arguments. DEV-085: the console lines come back from the LIVE log stream of the running execution (Update-JobLiveLogs of the hook library),
                               with Log Analytics (the same envelope as the ops-runner) as the fallback.

    Adapted from `Invoke-OpsRunner` (hooks/lib): the start body comes from the same pure function (`New-OpsRunnerStartBody`); the polling is a copy because a `command` override is needed and
    `Invoke-OpsRunner` repeats only `args`. Nothing under Demo/scripts/hooks is edited.
#>
Set-StrictMode -Version Latest

$script:SkelClientBootstrap = 'import base64,sys;s=base64.b64decode(sys.argv[1]).decode();sys.argv=sys.argv[1:];exec(compile(s,"skeleton_client","exec"),{"__name__":"__main__"})'
$script:SkelClientExtraIdentities = @('workbench', 'workflow')

function Get-SkelClientJobName { param([Parameter(Mandatory)][string]$Environment) return "job-skel-client-$Environment" }

function Get-SkelToolsDir { return (Join-Path (Get-SkelRoot) 'tools') }

function Get-SkelIdentityId {
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Service)
    return (Get-ArmId -Rg $ResourceGroup -Provider 'Microsoft.ManagedIdentity' -Path "userAssignedIdentities/id-$Service-$Environment")
}

function New-SkelClientJobBody {
    <# Pure. The job definition from the ops-runner job resource (`$OpsJob`, an ARM GET body): same location, tags, environment, workload profile, registry (identity pull) and static environment;
       identities = the ops-runner identity (pull and SQL) plus the extra ones; `command` runs the bootstrap; the container name is `skel-client`. #>
    param([Parameter(Mandatory)]$OpsJob, [Parameter(Mandatory)][string[]]$ExtraIdentityIds)
    $props = Get-Prop $OpsJob 'properties'
    $tpl = Get-Prop $props 'template'
    $c = @(Get-Prop $tpl 'containers' @()) | Select-Object -First 1
    if (-not $c) { throw 'The ops-runner job has no container: provision first.' }
    $image = [string](Get-Prop $c 'image')
    if (-not $image -or $image.StartsWith($script:OpsPlaceholderImage)) { throw 'The ops-runner image is not built yet (placeholder): run the postprovision hook first.' }
    $envList = @(@(Get-Prop $c 'env' @()) | Where-Object { $null -ne (Get-Prop $_ 'value') } | ForEach-Object { @{ name = [string]$_.name; value = [string]$_.value } })
    if (-not ($envList | Where-Object { $_.name -eq 'AZURE_CLIENT_ID' })) { throw 'The ops-runner job template has no AZURE_CLIENT_ID (G0 D16).' }
    $ids = [ordered]@{}
    $own = Get-Prop $OpsJob 'identity'
    $uai = Get-Prop $own 'userAssignedIdentities'
    if ($uai) { foreach ($k in $(if ($uai -is [System.Collections.IDictionary]) { $uai.Keys } else { $uai.PSObject.Properties.Name })) { $ids[[string]$k] = @{} } }
    foreach ($e in $ExtraIdentityIds) { $ids[$e] = @{} }
    $registries = @(@(Get-PropPath $props 'configuration.registries') | Where-Object { $_ } | ForEach-Object { @{ server = [string]$_.server; identity = [string]$_.identity } })
    $workloadProfile = Get-Prop $props 'workloadProfileName'   # not `$profile`: that is an automatic variable
    $propsOut = [ordered]@{
        environmentId = [string](Get-Prop $props 'environmentId')
        configuration = [ordered]@{ triggerType = 'Manual'; replicaTimeout = 1800; replicaRetryLimit = 0; manualTriggerConfig = @{ parallelism = 1; replicaCompletionCount = 1 }; registries = $registries }
        template = @{ containers = @(@{ name = 'skel-client'; image = $image; command = @('python', '-c', $script:SkelClientBootstrap); resources = @{ cpu = 1.0; memory = '2Gi' }; env = $envList }) }
    }
    if ($workloadProfile) { $propsOut.workloadProfileName = [string]$workloadProfile }
    $body = [ordered]@{ location = [string](Get-Prop $OpsJob 'location'); identity = @{ type = 'UserAssigned'; userAssignedIdentities = $ids }; properties = $propsOut }
    $tags = Get-Prop $OpsJob 'tags'
    if ($tags) { $body.tags = $tags }
    return $body
}

function Get-SkelJobResource {
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$JobName)
    $id = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.App/jobs/$JobName"
    return @{ Id = $id; Body = (Invoke-AzRest -Method GET -Url "$($script:ArmBase)${id}?api-version=$($script:OpsApiVersion)" -AllowFail) }
}

function Initialize-SkelClientJob {
    <# Creates (or updates) the skeleton client job from the ops-runner job. Idempotent. Returns @{ Name; Id }. An Impactful action: the caller has the operator's approval. #>
    param([Parameter(Mandatory)][string]$Environment)
    $rg = Get-DemoResourceGroup -Environment $Environment
    $ops = Get-SkelJobResource -ResourceGroup $rg -JobName (Get-EnvValue -Name 'OPS_RUNNER_JOB_NAME' -Required)
    if (Test-AzFailed $ops.Body) { throw "Reading the ops-runner job failed: $($ops.Body.Error)" }
    $extra = @($script:SkelClientExtraIdentities | ForEach-Object { Get-SkelIdentityId -ResourceGroup $rg -Environment $Environment -Service $_ })
    $body = New-SkelClientJobBody -OpsJob $ops.Body -ExtraIdentityIds $extra
    $name = Get-SkelClientJobName -Environment $Environment
    $id = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$rg/providers/Microsoft.App/jobs/$name"
    $r = Invoke-AzRest -Method PUT -Url "$($script:ArmBase)${id}?api-version=$($script:OpsApiVersion)" -Body $body -AllowFail
    if (Test-AzFailed $r) { throw "Creating the skeleton client job failed (HTTP $($r.ExitCode)): $($r.Error)" }
    $ready = Wait-Until -What 'skeleton client job provisioned' -TimeoutSeconds 240 -IntervalSeconds 8 -Condition {
        $g = Invoke-AzRest -Method GET -Url "$($script:ArmBase)${id}?api-version=$($script:OpsApiVersion)" -AllowFail
        (-not (Test-AzFailed $g)) -and ([string](Get-PropPath $g 'properties.provisioningState') -eq 'Succeeded')
    }
    if (-not $ready) { throw 'The skeleton client job did not reach provisioningState Succeeded.' }
    return @{ Name = $name; Id = $id }
}

function Remove-SkelClientJob {
    <# Deletes the job (404 is fine) and waits until it is gone. #>
    param([Parameter(Mandatory)][string]$Environment)
    $rg = Get-DemoResourceGroup -Environment $Environment
    $id = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$rg/providers/Microsoft.App/jobs/$(Get-SkelClientJobName -Environment $Environment)"
    $r = Invoke-AzRest -Method DELETE -Url "$($script:ArmBase)${id}?api-version=$($script:OpsApiVersion)" -AllowFail
    if ((Test-AzFailed $r) -and $r.ExitCode -ne 404) { Write-Warn "Deleting the skeleton client job failed (HTTP $($r.ExitCode)): $($r.Error)"; return $false }
    $gone = Wait-Until -What 'skeleton client job deleted' -TimeoutSeconds 180 -IntervalSeconds 8 -Condition { $g = Invoke-AzRest -Method GET -Url "$($script:ArmBase)${id}?api-version=$($script:OpsApiVersion)" -AllowFail; (Test-AzFailed $g) -and $g.ExitCode -eq 404 }
    return [bool]$gone
}

function Get-SkelClientConfig {
    <# The non-secret configuration of the client (URLs, IDs). Everything comes from the azd environment. #>
    param([Parameter(Mandatory)][string]$Environment)
    $rg = Get-DemoResourceGroup -Environment $Environment
    return [ordered]@{
        docsUrl = (Get-EnvValue -Name 'SERVICE_DOCS_SERVICE_URI' -Required).TrimEnd('/'); workflowUrl = (Get-EnvValue -Name 'SERVICE_WORKFLOW_URI' -Required).TrimEnd('/')
        platformScope = "$((Get-EnvValue -Name 'ENTRA_PLATFORM_APP_ID_URI' -Required).TrimEnd('/'))/.default"
        apimId = (Get-ApimServiceId -ResourceGroup $rg -ApimName (Get-EnvValue -Name 'APIM_NAME' -Required)); signingKeyId = (Get-EnvValue -Name 'SIGNING_KEY_ID' -Default '')
        identities = [ordered]@{ workbench = (Get-DemoIdentity -Service 'workbench').clientId; workflow = (Get-DemoIdentity -Service 'workflow').clientId; opsRunner = (Get-DemoIdentity -Service 'ops-runner').clientId }
    }
}

function Get-SkelHp1Pack {
    <# The skeleton-only synthetic pack as {label, pages, files[{declared_type, filename, sha256, b64}]}, from the stdlib generator. #>
    $out = & (Get-SkelPython) -B (Join-Path (Get-SkelToolsDir) 'make_hp1_pack.py') --json
    if ($LASTEXITCODE -ne 0) { throw 'make_hp1_pack.py failed.' }
    return (($out -join '') | ConvertFrom-Json -AsHashtable -Depth 6)
}

function Assert-SkelPlanSafe {
    <# The plan carries URLs, IDs and synthetic PDFs only. Refuses anything that looks like a token, key or connection string. #>
    param([Parameter(Mandatory)][string]$Json)
    if ((Hide-Secrets $Json) -ne $Json) { throw 'The skeleton plan contains something that looks like a secret; it is never sent to a job.' }
    if ($Json -match '(?i)DefaultEndpointsProtocol=|AccountKey=|-----BEGIN [A-Z ]*PRIVATE KEY-----') { throw 'The skeleton plan contains a connection string or key.' }
}

function Invoke-SkelClient {
    <#
    .SYNOPSIS Runs ONE execution of the skeleton client job with a list of ops and returns @{ Run; Steps; Result; Warnings } .
    .PARAMETER Ops  @(@{ op = 'register'; label = 'hp1-register'; params = @{...} }, ...). `Steps` is a hashtable label (or op) -> the step line (status, counts, detail, durationMs).
    #>
    param(
        [Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][object[]]$Ops, [switch]$WithFiles, [int]$TimeoutSeconds = 1500, [int]$PollSeconds = 10, [int]$LogWaitSeconds = 1200, [int]$LogPollSeconds = 20, [int]$LivePollSeconds = 4,
        [string]$WorkspaceId
    )
    if (-not $WorkspaceId) { $WorkspaceId = Get-EnvValue -Name 'LOG_ANALYTICS_WORKSPACE_ID' -Required }
    $rg = Get-DemoResourceGroup -Environment $Environment
    $name = Get-SkelClientJobName -Environment $Environment
    $job = Get-SkelJobResource -ResourceGroup $rg -JobName $name
    if (Test-AzFailed $job.Body) { throw "The skeleton client job '$name' does not exist (HTTP $($job.Body.ExitCode)): run Initialize-SkelClientJob first." }
    $template = Get-PropPath $job.Body 'properties.template'
    $plan = [ordered]@{ config = (Get-SkelClientConfig -Environment $Environment); ops = @($Ops) }
    if ($WithFiles) { $plan.files = @((Get-SkelHp1Pack).files) }
    $planJson = $plan | ConvertTo-Json -Depth 12 -Compress
    Assert-SkelPlanSafe -Json $planJson
    $scriptB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes((Join-Path (Get-SkelToolsDir) 'skeleton_client.py')))
    $runId = [guid]::NewGuid().ToString()
    $body = New-OpsRunnerStartBody -Template $template -ContainerArgs @($scriptB64, '--run-id', $runId, '--plan-b64', [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($planJson)))
    $body.containers[0]['command'] = @('python', '-c', $script:SkelClientBootstrap)
    $requested = [DateTimeOffset]::UtcNow
    $start = Invoke-AzRest -Method POST -Url "$($script:ArmBase)$($job.Id)/start?api-version=$($script:OpsApiVersion)" -Body $body -AllowFail
    if (Test-AzFailed $start) { throw "Starting the skeleton client job failed (HTTP $($start.ExitCode)): $($start.Error)" }
    $execName = [string](Get-Prop $start 'name' '')
    if (-not $execName -and (Get-Prop $start 'id')) { $execName = ([string]$start.id).Split('/')[-1] }
    if (-not $execName) { throw 'The start request returned no execution name.' }
    $execUrl = "$($script:ArmBase)$($job.Id)/executions/${execName}?api-version=$($script:OpsApiVersion)"
    # DEV-085: the result is read from the LIVE console stream of the execution while it runs (the status and the exit are the execution's own); Log Analytics (ingestion lags by 4 to 8 minutes) is the fallback
    $live = $null
    if (Test-JobLiveLogsEnabled) { $live = New-JobLiveLogReader -JobId $job.Id -ExecutionName $execName -Container 'skel-client' }
    $final = $null; $startedAt = $null; $running = $false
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
    if (-not $final) { throw "The skeleton client execution $execName did not finish within $TimeoutSeconds s (run $runId)." }
    $parsed = @{ result = $null; steps = @(); logTail = @() }
    $logRead = $null; $logSource = 'none'; $notes = @()
    if ($live) {
        if (-not $live.Disabled) { $null = Update-JobLiveLogs -Reader $live }
        $lp = ConvertFrom-OpsLogLines -Lines @($live.Lines)
        $liveComplete = $lp.result -and (@($lp.steps).Count -ge @($Ops).Count -or (Get-Prop $lp.result 'status') -eq 'failed')
        if ($liveComplete) {
            $parsed = $lp; $logSource = 'live-stream'
            $logRead = @{ ok = $true; source = 'live-stream'; refused = $false; status = 200; code = ''; message = ''; utc = [DateTimeOffset]::UtcNow.ToString('o') }
            Write-Step "The client run $runId was read from the live console stream of the execution ($(@($lp.steps).Count) of $(@($Ops).Count) step line(s)): no wait for Log Analytics."
        }
        else {
            $why = if ($live.LastError) { $live.LastError } elseif (@($live.Lines).Count -gt 0) { "$(@($live.Lines).Count) line(s) read, $(@($lp.steps).Count) of $(@($Ops).Count) step line(s), no complete result" } else { 'no line read' }
            $notes += "the live log stream did not give the complete result ($why): Log Analytics is read instead"
            Write-Step "Live console stream of the client run: $why. Reading Log Analytics instead (ingestion lags the job by 4 to 8 minutes)."
        }
    }
    # DEV-030: ContainerAppConsoleLogs reach Log Analytics 4 to 8 minutes after the job printed them (client lines after 6 m 45 s were measured): the default wait is 1200 s, and progress is printed
    # DEV-073: a refused read (401 / 403 of the data API, then the ARM query route failing too) is reported as such; after a few consecutive failed reads the wait stops (an earlier run burnt 1 200 s per read on a 403)
    # DEV-083: a read that worked and returned no line yet is "not ingested yet": it keeps waiting up to LogWaitSeconds and is never counted as a failed read
    $logStart = Get-Date; $logDeadline = $logStart.AddSeconds($LogWaitSeconds); $nextNote = $logStart.AddSeconds(60)
    $failedReads = 0
    if ($logSource -ne 'live-stream') {
        $logSource = 'log-analytics'
        do {
            Reset-LogReadState
            $parsed = ConvertFrom-OpsLogLines -Lines @(Get-OpsRunnerLogLines -WorkspaceId $WorkspaceId -RunId $runId)
            $logRead = Get-LogReadState
            $complete = $parsed.result -and (@($parsed.steps).Count -ge @($Ops).Count -or (Get-Prop $parsed.result 'status') -eq 'failed')
            if ($complete) { break }
            if ($logRead -and -not [bool](Get-Prop $logRead 'ok' $true)) { $failedReads++; if ($failedReads -ge $script:LogReadFailureLimit) { break } } else { $failedReads = 0 }
            if ((Get-Date) -ge $nextNote) {
                Write-Step "Waiting for the client run $runId in Log Analytics: $([int]((Get-Date) - $logStart).TotalSeconds) s of $LogWaitSeconds s, $(@($parsed.steps).Count) of $(@($Ops).Count) step line(s), result line $(if ($parsed.result) { 'seen' } else { 'not yet' }) (ingestion lags the job by 4 to 8 minutes)."
                $nextNote = (Get-Date).AddSeconds(60)
            }
            if ($LogPollSeconds -gt 0) { Start-Sleep -Seconds $LogPollSeconds } else { break }
        } while ((Get-Date) -lt $logDeadline)
    }
    $steps = @{}
    foreach ($s in @($parsed.steps)) { $key = [string](Get-Prop $s 'label' ''); if (-not $key) { $key = [string](Get-Prop $s 'mode' '') }; $steps[$key] = $s }
    $warn = @()
    if (-not $parsed.result) {
        $failure = Get-LogReadFailureText -State $logRead
        if ($failure) { $warn += "$failure (skeleton client run $runId, execution $execName; its status is $([string](Get-PropPath $final 'properties.status')): read the lines by execution name or run the check again)." }
        else { $warn += "No result line in Log Analytics (ingestion delay of 4 to 8 minutes measured, waited $LogWaitSeconds s; or the client failed before it printed)." }
    }
    elseif ($logRead -and [string](Get-Prop $logRead 'source' '') -eq 'arm-proxy') { Write-Step "The client lines were read through the ARM query route (the data API failed: $(Get-Prop $logRead 'message' ''))." }
    return [pscustomobject]@{
        Run = @{ RunId = $runId; ExecutionName = $execName; Status = [string](Get-PropPath $final 'properties.status'); RequestedUtc = (ConvertTo-SkelStamp $requested); RequestToStartSec = $(if ($startedAt) { [math]::Round(($startedAt - $requested).TotalSeconds, 1) } else { $null }) }
        Steps = $steps; Result = $parsed.result; Warnings = @($warn); LogTail = @($parsed.logTail); LogRead = $logRead; LogSource = $logSource; Notes = @($notes)
    }
}

function Get-SkelStep {
    <# One step of a client run, or $null; `status` is 'ok' only for a step that ran and passed. #>
    param($ClientRun, [Parameter(Mandatory)][string]$Label)
    if ($null -eq $ClientRun -or -not $ClientRun.Steps.ContainsKey($Label)) { return $null }
    return $ClientRun.Steps[$Label]
}

function ConvertTo-SkelSubCheck {
    <# A client step -> a sub-check: pass when the step ran and reported ok, blocked when it never reported (log read refused or ingestion lag, or job failure), fail otherwise. #>
    param($Step, [Parameter(Mandatory)][string]$Name, [string]$Detail = '')
    if ($null -eq $Step) { return (New-SubCheck -Name $Name -Status 'blocked' -Detail 'the client run produced no line for this step (Log Analytics refused the read, or its ingestion is late, or the job failed: see the client run warning): re-run the check') }
    $st = [string](Get-Prop $Step 'status' '')
    return (New-SubCheck -Name $Name -Status $(if ($st -eq 'ok') { 'pass' } else { 'fail' }) -Detail $(if ($Detail) { $Detail } else { "step status $st" }) -Evidence (Get-Prop $Step 'detail'))
}

# ---------------------------------------------------------------------------------------------------------------
# Foundry (operator side): invoke an agent, the throwaway agent of project B, the temporary Tools.Extraction grant
# ---------------------------------------------------------------------------------------------------------------
function Invoke-SkelFoundryTool {
    <# Runs tools/skeleton_foundry.py in the agents venv; returns the parsed JSON line (hashtable). A failure is returned as @{ error }, never thrown. #>
    param([Parameter(Mandatory)][string[]]$Arguments)
    $py = Get-SkelAgentsPython
    # DEV-005: classical TLS key-exchange groups for this Python child process only (the SSLEOFError of an earlier run broke every operator-side Foundry call)
    $tls = Set-TfTlsEnvironment
    try { $out = & $py -B (Join-Path (Get-SkelToolsDir) 'skeleton_foundry.py') @Arguments 2>$null }
    finally { Restore-TfTlsEnvironment -State $tls }
    $code = $LASTEXITCODE
    $line = @($out) | Where-Object { $_ -match '^\s*\{' } | Select-Object -Last 1
    if (-not $line) { return @{ error = 'NoOutput'; exitCode = $code } }
    try { return ($line | ConvertFrom-Json -AsHashtable -Depth 8) } catch { return @{ error = 'BadJson' } }
}

function Get-SkelProjectEndpoint {
    param([Parameter(Mandatory)][string]$Agent)
    $p = (Get-EnvJson -Name 'FOUNDRY_PROJECTS' -Required)
    if (-not $p.ContainsKey($Agent)) { throw "FOUNDRY_PROJECTS has no project for '$Agent'." }
    return [string]$p[$Agent].endpoint
}

function Invoke-SkelAgentCall {
    <# Operator-side Responses call of an agent in its project (the operator holds Foundry User). Text goes through a temp file (non-secret input). #>
    param([Parameter(Mandatory)][string]$Agent, [Parameter(Mandatory)][string]$ProjectAgent, [Parameter(Mandatory)][string]$Text, [switch]$Approve)
    $f = Join-Path ([IO.Path]::GetTempPath()) ("cs22-skel-" + [guid]::NewGuid().ToString('N') + '.txt')
    try {
        [IO.File]::WriteAllText($f, $Text, [Text.UTF8Encoding]::new($false))
        $a = @('invoke', '--endpoint', (Get-SkelProjectEndpoint -Agent $ProjectAgent), '--agent', $Agent, '--text-file', $f)
        if ($Approve) { $a += '--approve' }
        return (Invoke-SkelFoundryTool -Arguments $a)
    }
    finally { Remove-Item $f -Force -ErrorAction SilentlyContinue }
}

function Get-SkelExtractionEnvelope {
    <# The extraction input example of the build output with a presentation reference that has NO lease: any tool call is refused (by API Management when stopped or not allowed, by the backend otherwise). #>
    param([string]$Ref = 'GS-NOLEASE-1')
    $p = Join-Path (Get-DemoRoot) 'src/agents/build/out/agents/tf-extraction/input.example.json'
    $j = Get-Content $p -Raw | ConvertFrom-Json -AsHashtable -Depth 10
    $j.presentation_ref = $Ref
    return ($j | ConvertTo-Json -Depth 10)
}

function Get-SkelNegativeVariants {
    <#
    .SYNOPSIS The two throwaway agents of the PR-04 replay and the project each one runs in (DEV-028).
    .DESCRIPTION A Foundry project identity gets its access token once and Foundry caches it for the lifetime of the token: an app role granted AFTER the first call is not in the cached token, so the old
                 test ("B without the role: 401", then grant, then "B with the role: 403") never reached 403. The two cases therefore use two projects that never share a token:
                   norole  project `examination`: never holds Tools.Extraction  -> APIM answers 401 (the role check)
                   role    project `sharia`     : holds Tools.Extraction BEFORE its first token is issued (the grant happens, and propagates, before the throwaway agent exists; no agent of the
                           skeleton ever calls from that project) -> the role check passes and the allow-list (NOT the role) answers 403.
                 Cleanup removes the grant and both agents. A token issued with the role stays valid for its lifetime (at most about 24 h): the role project must not be used for the full demo within that window
                 without a fresh token (documented residual; the tokens are not read or stored by the harness).
    #>
    return [ordered]@{
        norole = @{ project = 'examination'; connection = 'conn-skeleton-b-extraction'; agent = 'skeleton-agent-b' }
        role   = @{ project = 'sharia'; connection = 'conn-skeleton-c-extraction'; agent = 'skeleton-agent-c' }
    }
}

function New-SkelBConfig {
    <# Non-secret config of a throwaway agent: `norole` (default) = project B = proj-tf-examination, `role` = project C = proj-tf-sharia; both bound to the EXTRACTION MCP endpoint. #>
    param([Parameter(Mandatory)][string]$Environment, [ValidateSet('norole', 'role')][string]$Variant = 'norole')
    $v = (Get-SkelNegativeVariants)[$Variant]
    $rg = Get-DemoResourceGroup -Environment $Environment
    $projects = Get-EnvJson -Name 'FOUNDRY_PROJECTS' -Required
    $endpoints = Get-EnvJson -Name 'APIM_MCP_ENDPOINTS' -Required
    if (-not $projects.ContainsKey($v.project)) { throw "FOUNDRY_PROJECTS has no $($v.project) project (negative-test project, variant $Variant)." }
    # DEV-094 (GPT-5.1 values restored by DEV-095): the general deployment name comes from the azd key FOUNDRY_MODEL_DEPLOYMENTS (main.bicep output) when the estate has it, else the harness default (gpt-51-general).
    $models = Get-EnvJson -Name 'FOUNDRY_MODEL_DEPLOYMENTS'
    $deployment = if ($models -and $models.ContainsKey('general') -and $models['general'].deploymentName) { [string]$models['general'].deploymentName } else { (Get-SkelModelDeployment -Role General).Deployment }
    return [ordered]@{
        accountId = (Get-ArmId -Rg $rg -Provider 'Microsoft.CognitiveServices' -Path "accounts/$(Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME' -Required)")
        projectName = [string]$projects[$v.project].name; endpoint = [string]$projects[$v.project].endpoint; deployment = $deployment
        serverUrl = [string]$endpoints['mcp-tf-extraction']; connection = $v.connection; agent = $v.agent
        toolsAudience = (Get-EnvValue -Name 'ENTRA_TOOLS_APP_ID_URI' -Default '')
    }
}

function Invoke-SkelBTool {
    param([Parameter(Mandatory)][ValidateSet('create-b', 'remove-b')][string]$Command, [Parameter(Mandatory)][string]$Environment, [ValidateSet('norole', 'role')][string]$Variant = 'norole')
    $f = Join-Path ([IO.Path]::GetTempPath()) ("cs22-skel-b-" + [guid]::NewGuid().ToString('N') + '.json')
    try {
        [IO.File]::WriteAllText($f, ((New-SkelBConfig -Environment $Environment -Variant $Variant) | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
        return (Invoke-SkelFoundryTool -Arguments @($Command, '--config', $f))
    }
    finally { Remove-Item $f -Force -ErrorAction SilentlyContinue }
}

function Get-SkelToolsRoleAssignments {
    <#
    .SYNOPSIS The tools app role assignments of one principal: @{ ToolsSpId; RoleId; Assignments = @(@{ id; appRoleId }); ReadOk; Error }.
    .DESCRIPTION DEV-027: reads `/servicePrincipals/{principal}/appRoleAssignments` (paged) and filters on the tools service principal here; the `$filter` on `appRoleAssignedTo` is refused by Graph (HTTP 400).
                 A failed read does not throw: `ReadOk` is $false and `Assignments` is empty, so a caller can report "unknown" instead of crashing in the middle of a check.
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$PrincipalId)
    $toolsSp = Find-EntraManifestEntry -Manifest (Read-EntraManifest -Environment $Environment) -Kind 'servicePrincipal' -LogicalName 'tools'
    if (-not $toolsSp) { throw 'The tools service principal is not in the Entra manifest.' }
    $sp = Invoke-Graph -Method GET -Path "/servicePrincipals/$($toolsSp.id)?`$select=id,appRoles"
    $role = @($sp.appRoles) | Where-Object { $_.value -eq 'Tools.Extraction' } | Select-Object -First 1
    $have = Get-DemoPrincipalAppRoleAssignments -PrincipalSpId $PrincipalId -ResourceSpId ([string]$toolsSp.id)
    return @{ ToolsSpId = [string]$toolsSp.id; RoleId = [string]$role.id; ReadOk = [bool]$have.ok; Error = [string]$have.error; Assignments = @(@($have.items) | ForEach-Object { @{ id = [string]$_.id; appRoleId = [string]$_.appRoleId } }) }
}

function Get-SkelNegativePrincipalId {
    param([Parameter(Mandatory)][ValidateSet('norole', 'role')][string]$Variant)
    $key = (Get-SkelNegativeVariants)[$Variant].project
    $p = (Get-EnvJson -Name 'FOUNDRY_PROJECTS' -Required)
    if (-not $p.ContainsKey($key)) { throw "FOUNDRY_PROJECTS has no $key project." }
    return [string]$p[$key].principalId
}

function Grant-SkelBRole {
    <# Gives the identity of the `role` project (default) the Tools.Extraction role BEFORE its first token is issued (recorded in the Entra manifest by Grant-DemoAppRole, removed by Revoke-SkelBRole): "the right role, not on the allow-list". #>
    param([Parameter(Mandatory)][string]$Environment, [ValidateSet('norole', 'role')][string]$Variant = 'role')
    $pid_ = Get-SkelNegativePrincipalId -Variant $Variant
    $ra = Get-SkelToolsRoleAssignments -Environment $Environment -PrincipalId $pid_
    return (Grant-DemoAppRole -Environment $Environment -ResourceSpId $ra.ToolsSpId -PrincipalSpId $pid_ -RoleValue 'Tools.Extraction')
}

function Start-SkelBackoff {
    <# The only sleep of the read-back retries; a function so the tests can replace it. #>
    param([Parameter(Mandatory)][double]$Seconds)
    Start-Sleep -Seconds $Seconds
}

function Revoke-SkelBRole {
    <# Removes Tools.Extraction from the project identity of a variant (both by default). `stillAssigned` is -1 when the read-back failed (unknown, never silently 0). #>
    param([Parameter(Mandatory)][string]$Environment, [ValidateSet('norole', 'role', 'all')][string]$Variant = 'all')
    $removed = 0; $still = 0
    foreach ($vn in @($(if ($Variant -eq 'all') { 'norole', 'role' } else { $Variant }))) {
        $pid_ = Get-SkelNegativePrincipalId -Variant $vn
        $ra = Get-SkelToolsRoleAssignments -Environment $Environment -PrincipalId $pid_
        if (-not $ra.ReadOk) { $still = -1; continue }
        foreach ($a in @($ra.Assignments | Where-Object { $_.appRoleId -ieq $ra.RoleId })) {
            $r = Invoke-Graph -Method DELETE -Path "/servicePrincipals/$($ra.ToolsSpId)/appRoleAssignedTo/$($a.id)" -AllowFail
            if (-not (Test-AzFailed $r) -or $r.ExitCode -eq 404) { $removed++ }
        }
        # DEV-047: Graph replicates a delete with a lag; a read-back that still shows the assignment is repeated with backoff (2, 4, 8, 15 s) before it counts as "still assigned"
        $left = 0; $readable = $true
        for ($try = 0; $try -le 4; $try++) {
            if ($try -gt 0) { Start-SkelBackoff -Seconds ([Math]::Min(15, [Math]::Pow(2, $try))) }
            $after = Get-SkelToolsRoleAssignments -Environment $Environment -PrincipalId $pid_
            if (-not $after.ReadOk) { $readable = $false; continue }
            $readable = $true
            $left = @($after.Assignments | Where-Object { $_.appRoleId -ieq $after.RoleId }).Count
            if ($left -eq 0) { break }
        }
        if (-not $readable) { $still = -1 } elseif ($still -ge 0) { $still += $left }
    }
    return @{ removed = $removed; stillAssigned = $still }
}