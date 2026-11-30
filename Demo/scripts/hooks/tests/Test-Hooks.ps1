#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the CS22 demo azd hooks and the Invoke-OpsRunner helper. No Azure, Entra or network call is made: every REST, az and azd helper is mocked.
.DESCRIPTION
    Covers: ops-runner arguments safety, start request shape (D12, D13, D16) and culture handling (D15, run under fr-FR), polling, result parsing and failure modes, kill-switch
    create-if-absent with the asynchronous poll (D22), role assignment helper, MCP policy arming, build-context staging (read-only sources, no secret, stable hash), image patch,
    teardown (purge selection, group delete retry, snapshot), the twelve-item verification, the job-isolation check, the tenant guard, azd environment handling, hook order of
    postprovision, and static rules (no SQL firewall rule, no Key Vault or Blob data-plane call from the operator machine, no `${}` mistakes). an earlier revision adds the fresh-estate and re-provision runs of every
    hook under strict mode (Test-HooksFreshEstate.ps1, its own processes; run on its own with `pwsh -NoProfile -File ./tests/Test-HooksFreshEstate.ps1 [-Only preprovision] [-ShowCalls]`).
    Run:  pwsh -NoProfile -File ./tests/Test-Hooks.ps1
#>
Set-StrictMode -Version Latest
$hooksRoot = Split-Path -Parent $PSScriptRoot
$demoRoot = (Resolve-Path (Join-Path $hooksRoot '../..')).Path
. (Join-Path $hooksRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $hooksRoot 'lib/HookCommon.ps1')
. (Join-Path $hooksRoot 'lib/ApimKillSwitch.ps1')
. (Join-Path $hooksRoot 'lib/Invoke-OpsRunner.ps1')
. (Join-Path $hooksRoot 'lib/OpsRunnerImage.ps1')
. (Join-Path $hooksRoot 'lib/FoundryGuardrails.ps1')
. (Join-Path $hooksRoot 'lib/ApimMcpTools.ps1')
. (Join-Path $hooksRoot 'acr/AcrClamAv.ps1')
. (Join-Path $hooksRoot 'lib/Teardown.ps1')
. (Join-Path $hooksRoot 'lib/TeardownChecks.ps1')
. (Join-Path $hooksRoot 'predown.ps1')
. (Join-Path $hooksRoot 'Test-OpsRunnerIsolation.ps1')
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-hooks-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$realDemoRoot = $script:DemoRoot
# the real REST chain, kept so the Spn-mode blocklist test can run it end to end over a mocked Invoke-Az and Invoke-WebRequest
$script:realInvokeArm = ${function:Invoke-Arm}; $script:realInvokeAzRest = ${function:Invoke-AzRest}
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Fail([int]$Code, [string]$Msg = 'err') { return [pscustomobject]@{ AzFailed = $true; ExitCode = $Code; Error = $Msg } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }
$sub = $script:DemoConst.SubscriptionId

# ======================================================================================================================
# azd environment, guards, plan
# ======================================================================================================================
function azd { $script:azdCalls += , @($args); $script:azdCwd = (Get-Location).Path; $global:LASTEXITCODE = 0; if ($args[0] -eq 'env' -and $args[1] -eq 'get-values') { return $script:azdValues } }
$script:azdCalls = @()
Set-AzdEnvValue -Name 'APIM_KILLSWITCH_READY' -Value 'true' -Environment 'tdev'
Assert 'azd env set is called with name, value, environment and no prompt' ((($script:azdCalls[0] -join ' ') -eq 'env set APIM_KILLSWITCH_READY true -e tdev --no-prompt') -and ($env:APIM_KILLSWITCH_READY -eq 'true'))
foreach ($bad in @(@('bad name', 'x'), @('lower', 'x'), @('OK_NAME', "a`nb"))) { Assert "Set-AzdEnvValue rejects '$($bad[0])'" ($null -ne (Throws { Set-AzdEnvValue -Name $bad[0] -Value $bad[1] })) }
Set-AzdEnvValue -Name 'CLAMAV_IMAGE_DIGEST' -Value '' -Environment 'tdev'
Assert 'an empty value can be written (reset)' ((($script:azdCalls[-1])[3] -eq '') -and ($env:CLAMAV_IMAGE_DIGEST -eq ''))
Remove-Item Env:\APIM_KILLSWITCH_READY, Env:\CLAMAV_IMAGE_DIGEST -ErrorAction SilentlyContinue

$script:azdValues = @('AZURE_ENV_NAME="tqa"', 'AZURE_RESOURCE_GROUP="rg-cs22demo-tqa-sdc"', 'FOUNDRY_PROJECTS="{\"extraction\":{\"name\":\"proj-tf-extraction\",\"principalId\":\"11111111-1111-1111-1111-111111111111\"}}"', '# comment', 'PLAIN=value with spaces')
$saved = $env:AZURE_ENV_NAME; Remove-Item Env:\AZURE_ENV_NAME -ErrorAction SilentlyContinue
Import-AzdEnvironment
Assert 'azd get-values parsed (quotes, JSON object, comments)' (($env:AZURE_ENV_NAME -eq 'tqa') -and ((Get-EnvJson -Name 'FOUNDRY_PROJECTS').extraction.principalId -eq '11111111-1111-1111-1111-111111111111'))
Assert 'Get-EnvValue -Required names the missing key' ((Throws { Get-EnvValue -Name 'NOPE_NOT_SET' -Required }) -match 'NOPE_NOT_SET')
Assert 'resource group comes from the azd output, else the naming pattern' ((Get-DemoResourceGroup -Environment 'tqa') -eq 'rg-cs22demo-tqa-sdc')
Remove-Item Env:\AZURE_ENV_NAME, Env:\AZURE_RESOURCE_GROUP, Env:\FOUNDRY_PROJECTS, Env:\PLAIN -ErrorAction SilentlyContinue
Assert 'default resource group pattern' ((Get-DemoResourceGroup -Environment 'abc') -eq 'rg-cs22demo-abc-sdc')
# DEV-108: azd resolves the project (azure.yaml) from the CURRENT folder, so the helpers run it from the Demo/ project root, whatever folder the script was started in, and give the folder back
$startLoc = (Get-Location).Path
Set-Location -LiteralPath $tmp   # not the Demo project
$script:azdCwd = $null; Remove-Item Env:\AZURE_ENV_NAME -ErrorAction SilentlyContinue
Import-AzdEnvironment
$cwdAfterImport = (Get-Location).Path
Assert 'DEV-108: Import-AzdEnvironment runs `azd env get-values` from the Demo/ project root even when started from another folder, and restores the caller''s folder' (([IO.Path]::GetFullPath($script:azdCwd).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath($realDemoRoot).TrimEnd('\', '/')) -and ($cwdAfterImport -ieq (Get-Location -PSProvider FileSystem).Path) -and ([IO.Path]::GetFullPath($cwdAfterImport).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath($tmp).TrimEnd('\', '/')))
$script:azdCwd = $null
Set-AzdEnvValue -Name 'D_P14_01' -Value 'x' -Environment 'tdev'
Assert 'DEV-108: Set-AzdEnvValue (`azd env set`) also runs from the Demo/ project root' ([IO.Path]::GetFullPath($script:azdCwd).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath($realDemoRoot).TrimEnd('\', '/'))
Set-Location -LiteralPath $startLoc
Remove-Item Env:\AZURE_ENV_NAME, Env:\AZURE_RESOURCE_GROUP, Env:\FOUNDRY_PROJECTS, Env:\PLAIN, Env:\D_P14_01 -ErrorAction SilentlyContinue

# tenant guard
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin)
    if ($ArgList[0] -eq 'account' -and $ArgList[1] -eq 'show') { return $script:acct } return $null }
$script:acct = [pscustomobject]@{ tenantId = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'; id = $sub; user = [pscustomobject]@{ type = 'user' } }
Assert 'wrong tenant aborts (no login when -NoLogin)' ((Throws { Connect-DemoContext -NoLogin }) -match 'not tenant')
$script:acct = [pscustomobject]@{ tenantId = $script:DemoConst.TenantId; id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'; user = [pscustomobject]@{ type = 'user' } }
Assert 'wrong subscription aborts' ((Throws { Connect-DemoContext -NoLogin }) -match 'ABORT: active subscription')
$script:acct = [pscustomobject]@{ tenantId = $script:DemoConst.TenantId; id = $sub; user = [pscustomobject]@{ type = 'servicePrincipal' } }
Assert 'a service principal or managed identity is refused (interactive MFA operator only)' ((Throws { Connect-DemoContext -NoLogin }) -match 'interactive MFA operator')
$script:acct = [pscustomobject]@{ tenantId = $script:DemoConst.TenantId; id = $sub; user = [pscustomobject]@{ type = 'user' } }
Assert 'right tenant, subscription and an interactive user pass' ((Connect-DemoContext -NoLogin).id -eq $sub)

# DEMO_AUTH_MODE=Spn: the guard accepts ONLY the certificate service principal (the az account is the mock above; -NoLogin so nothing would sign in)
$spnId = '11111111-2222-3333-4444-555555555555'
$savedMode = $env:DEMO_AUTH_MODE; $savedCid = $env:DEMO_DEPLOYER_CLIENT_ID; $savedThumb = $env:DEMO_DEPLOYER_CERT_THUMBPRINT
$env:DEMO_AUTH_MODE = 'Spn'; $env:DEMO_DEPLOYER_CLIENT_ID = $spnId; $env:DEMO_DEPLOYER_CERT_THUMBPRINT = ('AB' * 20)
$script:acct = [pscustomobject]@{ tenantId = $script:DemoConst.TenantId; id = $sub; user = [pscustomobject]@{ type = 'servicePrincipal'; name = $spnId } }
Assert 'Spn mode: the deployer service principal passes' ((Connect-DemoContext -NoLogin).id -eq $sub)
$script:acct = [pscustomobject]@{ tenantId = $script:DemoConst.TenantId; id = $sub; user = [pscustomobject]@{ type = 'user'; name = 'op@x' } }
Assert 'Spn mode: an interactive user is not accepted (no silent mixing of identities)' ((Throws { Connect-DemoContext -NoLogin }) -match 'not the deployer service principal')
$script:acct = [pscustomobject]@{ tenantId = $script:DemoConst.TenantId; id = $sub; user = [pscustomobject]@{ type = 'servicePrincipal'; name = '99999999-0000-0000-0000-000000000000' } }
Assert 'Spn mode: another service principal or a managed identity is refused' ((Throws { Connect-DemoContext -NoLogin }) -match 'not the deployer service principal')
$env:DEMO_AUTH_MODE = $savedMode; $env:DEMO_DEPLOYER_CLIENT_ID = $savedCid; $env:DEMO_DEPLOYER_CERT_THUMBPRINT = $savedThumb
foreach ($k in 'DEMO_AUTH_MODE', 'DEMO_DEPLOYER_CLIENT_ID', 'DEMO_DEPLOYER_CERT_THUMBPRINT') { if (-not [Environment]::GetEnvironmentVariable($k)) { Remove-Item "Env:\$k" -ErrorAction SilentlyContinue } }
Assert 'Interactive stays the default: a service principal is refused again once the mode is unset' ((Throws { Connect-DemoContext -NoLogin }) -match 'interactive MFA operator')
$planOut = Write-HookPlan -Hook 'x' -Items @('do a thing', 'do another') -Reads @('a value') 6>&1 | Out-String
Assert 'the hook prints what it will change' (($planOut -match 'will  : do a thing') -and ($planOut -match 'reads : a value'))

# ======================================================================================================================
# Invoke-OpsRunner
# ======================================================================================================================
Assert 'safe arguments are returned unchanged (runDate stays a string)' ((Test-OpsArgumentsSafe -Json '{"runDate":"2026-11-21","env":"dev","identities":{"id-workflow-dev":"00112233-4455-6677-8899-aabbccddeeff"}}') -eq '{"runDate":"2026-11-21","env":"dev","identities":{"id-workflow-dev":"00112233-4455-6677-8899-aabbccddeeff"}}')
foreach ($case in @(
        @('JWT value', '{"x":"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk"}'), @('bearer value', '{"x":"Bearer abcdefghijklmnop12345"}'), @('password name', '{"password":"x"}'),
        @('nested secret name', '{"a":{"b":[{"clientSecret":"x"}]}}'), @('connection string', '{"x":"DefaultEndpointsProtocol=https;AccountName=a"}'), @('SAS', '{"x":"https://a.blob.core.windows.net/c?sv=1&sig=abcdefg123456"}'),
        @('account key', '{"x":"AccountKey=abcdefghijklmnopqrstuvwxyz0123456789"}'), @('private key', '{"x":"-----BEGIN PRIVATE KEY-----"}'), @('too large', ('{"x":"' + ('a' * 17000) + '"}')))) {
    Assert "arguments refused: $($case[0])" ($null -ne (Throws { Test-OpsArgumentsSafe -Json $case[1] }))
}

$template = [pscustomobject]@{ containers = @([pscustomobject]@{ name = 'ops-runner'; image = 'cr.azurecr.io/ops-runner@sha256:' + ('a' * 64); resources = [pscustomobject]@{ cpu = 1.0; memory = '2Gi' }
            env = @([pscustomobject]@{ name = 'AZURE_CLIENT_ID'; value = '00112233-4455-6677-8899-aabbccddeeff' }, [pscustomobject]@{ name = 'TF_SQL_SERVER'; value = 'sql-x.database.windows.net' }, [pscustomobject]@{ name = 'TF_SQL_DATABASE'; value = 'sqldb-tfdemo' }, [pscustomobject]@{ name = 'TF_STORAGE_ACCOUNT'; value = 'stx' }) }) }
$body = New-OpsRunnerStartBody -Template $template -ContainerArgs @('--mode', 'sql-ping', '--args-b64', 'e30=', '--run-id', 'r')
Assert 'D13 start body is { containers } with no template wrapper' (($body.Keys -join ',') -eq 'containers' -and -not $body.ContainsKey('template'))
$c = $body.containers[0]
Assert 'D16 the container entry repeats name, image by digest, resources and the FULL env including AZURE_CLIENT_ID' (($c.name -eq 'ops-runner') -and ($c.image -match '@sha256:') -and ($c.resources.cpu -eq 1) -and ($c.resources.memory -eq '2Gi') -and (@($c.env).Count -eq 4) -and (@($c.env | Where-Object name -eq 'AZURE_CLIENT_ID').Count -eq 1))
Assert 'start body carries only args as new content and no command override' (($c.args.Count -eq 6) -and -not $c.Contains('command'))
$noClient = [pscustomobject]@{ containers = @([pscustomobject]@{ name = 'x'; image = 'i'; resources = $null; env = @([pscustomobject]@{ name = 'A'; value = 'b' }) }) }
Assert 'D16 a template without AZURE_CLIENT_ID is refused' ($null -ne (Throws { New-OpsRunnerStartBody -Template $noClient -ContainerArgs @() }))
$patch = New-OpsRunnerImagePatch -Template $template -Image ('cr.azurecr.io/ops-runner@sha256:' + ('b' * 64))
Assert 'image patch keeps env and resources, drops args and sets the new image' ((@($patch.properties.template.containers).Count -eq 1) -and ($patch.properties.template.containers[0].image -eq ('cr.azurecr.io/ops-runner@sha256:' + ('b' * 64))) -and -not $patch.properties.template.containers[0].Contains('args') -and (@($patch.properties.template.containers[0].env).Count -eq 4))

$lines = @('2026-11-21 noise', '{"ops":"step","runId":"r","mode":"schema","status":"ok","counts":{"applied":12}}', 'login password=Hunter2Hunter2 bearer abcdefghijklmnop12345', '{"ops":"result","runId":"r","modes":["schema"],"status":"ok","exitCode":0,"counts":{"schema.applied":12}}')
$p = ConvertFrom-OpsLogLines -Lines $lines
Assert 'log parsing: result and steps picked, noise kept as text, secrets redacted' (($p.result.status -eq 'ok') -and ($p.steps.Count -eq 1) -and -not (($p.logTail -join ' ') -match 'Hunter2Hunter2|abcdefghijklmnop12345'))

# mocked ARM
$script:sim = @{ jobImage = ('cr.azurecr.io/ops-runner@sha256:' + ('a' * 64)); jobStatus = 'Succeeded'; log = $null; startFails = $false; jobMissing = $false; calls = [System.Collections.Generic.List[string]]::new(); bodies = @{}; running = $false; laRefuse = $false; proxyOk = $false; proxyCalls = 0; laCalls = 0; runningPolls = 0; liveCalls = [System.Collections.Generic.List[string]]::new(); liveNoToken = $false; liveNoReplica = $false; liveNoEndpoint = $false }
$env:OPS_RUNNER_LIVE_LOGS = 'false'   # the tests below this line are about Log Analytics; the live stream has its own tests after them
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail, [switch]$Raw)
    $s = $script:sim; $s.calls.Add("$Method $Url")
    if ($Url -like 'https://api.loganalytics.io/*') { $s.laCalls++; if ($s.laRefuse) { return (Fail 403 'InsufficientAccessError') }; $s.bodies.la = $Body; if ($s.log) { return [pscustomobject]@{ tables = @([pscustomobject]@{ rows = @($s.log | ForEach-Object { , @($_) }) }) } } return [pscustomobject]@{ tables = @([pscustomobject]@{ rows = @() }) } }
    if ($Url -match '/api/query\?') { $s.proxyCalls++; $s.bodies.proxy = $Body; if ($s.proxyOk -and $s.log) { return [pscustomobject]@{ tables = @([pscustomobject]@{ columns = @([pscustomobject]@{ name = 'L' }); rows = @($s.log | ForEach-Object { , @($_) }) }) } } return (Fail 503 'ServiceUnavailable') }
    if ($Url -match '/providers/Microsoft\.OperationalInsights/workspaces\?') { return [pscustomobject]@{ value = @([pscustomobject]@{ id = '/subscriptions/x/resourceGroups/rg-cs22demo-tfake-sdc/providers/Microsoft.OperationalInsights/workspaces/log-x'; properties = [pscustomobject]@{ customerId = $script:sim.wsId } }) } }
    if ($Url -notlike 'https://management.azure.com/*') { throw "D12 violated: URL '$Url' has no ARM host" }
    # DEV-085: the live console stream of a running execution (token, endpoint, replica)
    # DEV-091: real ARM answers 415 to a bodyless POST (no Content-Type): the mock does the same, so a missing `-Body @{}` fails the live-stream tests
    if ($Method -eq 'POST' -and $Url -match '/getAuthToken\?') { $s.liveCalls.Add('token'); $s.bodies.token = $Body; if ($null -eq $Body) { return (Fail 415 'UnsupportedMediaType: the content type is not supported') }; if ($s.liveNoToken) { return (Fail 403 'Forbidden') }; return [pscustomobject]@{ properties = [pscustomobject]@{ token = 'stream-token-not-a-secret' } } }
    if ($Method -eq 'GET' -and $Url -match '/replicas\?') { $s.liveCalls.Add('replicas'); if ($s.liveNoReplica) { return [pscustomobject]@{ value = @() } }; return [pscustomobject]@{ value = @([pscustomobject]@{ name = 'job-x-exec1-r1' }) } }
    if ($Method -eq 'GET' -and $Url -match '/jobs/[^/?]+\?api-version=2023-11-02-preview') { $s.liveCalls.Add('job-endpoint'); if ($s.liveNoEndpoint) { return [pscustomobject]@{ properties = [pscustomobject]@{ } } }; return [pscustomobject]@{ properties = [pscustomobject]@{ eventStreamEndpoint = 'https://swedencentral.azurecontainerapps.dev/subscriptions/x/resourceGroups/rg-cs22demo-tfake-sdc/containerApps/y' } } }
    if ($Method -eq 'GET' -and $Url -match '/jobs/[^/?]+\?') { if ($s.jobMissing) { return (Fail 404 'ResourceNotFound') }
        return [pscustomobject]@{ id = ($Url -replace '^https://management.azure.com', '' -replace '\?.*$', ''); properties = [pscustomobject]@{ template = [pscustomobject]@{ containers = @([pscustomobject]@{ name = 'ops-runner'; image = $s.jobImage; resources = [pscustomobject]@{ cpu = 1.0; memory = '2Gi' }
                                env = @([pscustomobject]@{ name = 'AZURE_CLIENT_ID'; value = '00112233-4455-6677-8899-aabbccddeeff' }) }) } } } }
    if ($Method -eq 'POST' -and $Url -match '/start\?') { $s.bodies.start = $Body; if ($s.startFails) { return (Fail 400 'BadRequest') } return [pscustomobject]@{ name = 'job-x-exec1'; id = '/subscriptions/x/jobs/j/executions/job-x-exec1' } }
    if ($Method -eq 'GET' -and $Url -match '/executions/') {
        if ($s.runningPolls -gt 0) { $s.runningPolls--; return [pscustomobject]@{ properties = [pscustomobject]@{ status = 'Running'; startTime = [datetime]::UtcNow } } }
        if ($s.running) { return [pscustomobject]@{ properties = [pscustomobject]@{ status = 'Running'; startTime = [datetime]::UtcNow } } }
        return ('{"properties":{"status":"' + $s.jobStatus + '","startTime":"' + ([DateTimeOffset]::UtcNow.AddSeconds(-30).ToString('o')) + '","endTime":"' + ([DateTimeOffset]::UtcNow.ToString('o')) + '"}}' | ConvertFrom-Json) }
    throw "unexpected $Method $Url" }
$good = @('{"ops":"step","runId":"x","mode":"sql-ping","status":"ok","counts":{"resumeMs":1200}}', '{"ops":"result","runId":"x","modes":["sql-ping"],"status":"ok","exitCode":0,"counts":{"sql-ping.resumeMs":1200}}')
$wsId = [guid]::NewGuid().ToString(); $script:sim.wsId = $wsId
$common = @{ JobName = 'job-ops-runner-tfake'; ResourceGroup = 'rg-cs22demo-tfake-sdc'; WorkspaceId = $wsId; PollSeconds = 0; LogPollSeconds = 0; LogWaitSeconds = 1 }
[System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::GetCultureInfo('fr-FR')   # D15: the operator machine
$script:sim.log = $good
$run = Invoke-OpsRunner -Mode 'sql-ping' -Arguments @{ runDate = '2026-11-21' } @common -TimeoutSeconds 5
Set-InvariantCulture
Assert 'D12 every ARM call uses the full https URL (job GET and start POST)' ((@($script:sim.calls | Where-Object { $_ -like 'GET https://management.azure.com/subscriptions/*/jobs/job-ops-runner-tfake?api-version=2024-03-01' }).Count -eq 1) -and (@($script:sim.calls | Where-Object { $_ -like 'POST https://management.azure.com/subscriptions/*/jobs/job-ops-runner-tfake/start?api-version=2024-03-01' }).Count -eq 1))
Assert 'D13/D16 the posted body is { containers } with args --mode, --args-b64, --run-id and the repeated env' (($script:sim.bodies.start.containers[0].args[0] -eq '--mode') -and ($script:sim.bodies.start.containers[0].args[1] -eq 'sql-ping') -and ($script:sim.bodies.start.containers[0].args[2] -eq '--args-b64') -and ($script:sim.bodies.start.containers[0].args[4] -eq '--run-id') -and (@($script:sim.bodies.start.containers[0].env).Count -eq 1))
Assert 'arguments travel as base64 of the JSON, runId equals the --run-id' (([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($script:sim.bodies.start.containers[0].args[3])) -eq '{"runDate":"2026-11-21"}') -and ($script:sim.bodies.start.containers[0].args[5] -eq $run.RunId))
Assert 'D15 fr-FR: timestamps parsed ([datetime] from ConvertFrom-Json and ISO strings); latency fields computed' (($run.Status -eq 'Succeeded') -and ($run.DurationSec -ge 29) -and ($null -ne $run.RequestToStartSec))
Assert 'result object: status, exit code, parsed result, redacted tail' (($run.ExitCode -eq 0) -and ($run.Result.status -eq 'ok') -and ($run.LogTail.Count -eq 2) -and ($run.Warnings.Count -eq 0))
Assert 'the Log Analytics query filters on the run ID and reads ContainerAppConsoleLogs' (($script:sim.bodies.la.query -match [regex]::Escape($run.RunId)) -and ($script:sim.bodies.la.query -match 'ContainerAppConsoleLogs'))
Assert 'Assert-OpsResult returns the result of a good run' ((Assert-OpsResult -Run $run).status -eq 'ok')

$script:sim.log = @('{"ops":"step","runId":"x","mode":"schema","status":"failed","error":"3 batch failed"}', '{"ops":"result","runId":"x","modes":["schema"],"status":"failed","exitCode":4,"counts":{}}'); $script:sim.jobStatus = 'Failed'
$failed = Invoke-OpsRunner -Mode 'schema' @common -TimeoutSeconds 5
Assert 'a failed execution is returned (Status Failed, exit 4) and Assert-OpsResult throws with the tail' (($failed.Status -eq 'Failed') -and ($failed.ExitCode -eq 4) -and ((Throws { Assert-OpsResult -Run $failed -What 'schema' }) -match 'status Failed, exit 4'))
$script:sim.jobStatus = 'Succeeded'; $script:sim.log = $null
$nolog = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 5
Assert 'missing log lines give a warning and exit code from the status, not a false success' (($nolog.Result -eq $null) -and ($nolog.Warnings.Count -eq 1) -and ($nolog.ExitCode -eq 0) -and ($nolog.Warnings[0] -match 'No result line') -and ($null -eq $nolog.LogRead -or $nolog.LogRead.ok))
# DEV-073: a Log Analytics 401 / 403 is a REFUSAL (reported, ARM query route as the fallback), not "not ingested yet"
$script:sim.log = $good; $script:sim.laRefuse = $true; $script:sim.proxyOk = $true; $script:sim.proxyCalls = 0; $script:sim.laCalls = 0
$viaProxy = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 5
Assert 'DEV-073: with the data API answering 403 the console lines are read through the ARM query route (resource-specific table, the run ID in the query): result parsed, exit 0, a warning names the route and the 403' (($viaProxy.Result.status -eq 'ok') -and ($viaProxy.ExitCode -eq 0) -and ($script:sim.proxyCalls -eq 1) -and ($script:sim.bodies.proxy.query -match '^ContainerAppConsoleLogs \|') -and ($script:sim.bodies.proxy.query -notmatch 'union') -and ($script:sim.bodies.proxy.query -match [regex]::Escape($viaProxy.RunId)) -and ($viaProxy.LogRead.source -eq 'arm-proxy') -and ($viaProxy.Warnings.Count -eq 1) -and ($viaProxy.Warnings[0] -match 'ARM query route') -and ($viaProxy.Warnings[0] -match '403'))
$script:sim.proxyOk = $false; $script:sim.proxyCalls = 0; $script:sim.laCalls = 0
$refused = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 5
Assert 'DEV-073: when the ARM route fails too the warning NAMES the refusal (HTTP 403 InsufficientAccessError, both routes) and does not say "No result line ... ingestion lag"; the execution status stays known' (($null -eq $refused.Result) -and ($refused.Warnings.Count -eq 1) -and ($refused.Warnings[0] -match 'REFUSED') -and ($refused.Warnings[0] -match '403') -and ($refused.Warnings[0] -match 'InsufficientAccessError') -and ($refused.Warnings[0] -notmatch 'No result line') -and ($refused.Warnings[0] -match 'Succeeded') -and ($refused.LogRead.refused -eq $true) -and (-not $refused.LogRead.ok) -and ($refused.ExitCode -eq 0))
$laFast = $common.Clone(); $laFast.LogPollSeconds = 1; $laFast.LogWaitSeconds = 300; $script:sim.laCalls = 0
$sw = [Diagnostics.Stopwatch]::StartNew(); $refusedLoop = Invoke-OpsRunner -Mode 'sql-ping' @laFast -TimeoutSeconds 5; $sw.Stop()
Assert 'DEV-073: a refused read stops the wait after three failed reads (it burnt the whole 1 200 s per read in an earlier run), with the refusal reported' (($script:sim.laCalls -eq 3) -and ($sw.Elapsed.TotalSeconds -lt 30) -and ($refusedLoop.Warnings[0] -match 'REFUSED'))
$script:sim.laRefuse = $false; $script:sim.proxyOk = $false
$script:sim.log = $null; $script:sim.proxyCalls = 0
$emptyOk = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 5
Assert 'DEV-073: an EMPTY answer of a working data API is still "No result line" (ingestion lag), not a refusal; no ARM route is used' (($emptyOk.Warnings[0] -match 'No result line') -and ($script:sim.proxyCalls -eq 0) -and ($emptyOk.LogRead.ok))
# DEV-070: the log wait covers the measured Log Analytics ingestion lag (7 min 41 s): default 1200 s like the client job, configurable by parameter or OPS_RUNNER_LOG_WAIT_SECONDS
$olwParam = (Get-Command Invoke-OpsRunner).ScriptBlock.Ast.Body.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'LogWaitSeconds' }
Assert 'DEV-070: Invoke-OpsRunner waits 1200 s for the result line by default (the observed ingestion lag was 461 s; the old default 480 s was at the edge)' (($olwParam.DefaultValue.Value -eq 1200) -and ((Get-Content (Join-Path $hooksRoot 'lib/Invoke-OpsRunner.ps1') -Raw) -notmatch '\$LogWaitSeconds = 480'))
$commonDefaultWait = $common.Clone(); $commonDefaultWait.Remove('LogWaitSeconds')
$nologDefault = Invoke-OpsRunner -Mode 'sql-ping' @commonDefaultWait -TimeoutSeconds 5
$env:OPS_RUNNER_LOG_WAIT_SECONDS = '777'; $nologEnv = Invoke-OpsRunner -Mode 'sql-ping' @commonDefaultWait -TimeoutSeconds 5
$nologParam = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 5; Remove-Item Env:\OPS_RUNNER_LOG_WAIT_SECONDS
Assert 'DEV-070: the wait is configurable: default 1200, OPS_RUNNER_LOG_WAIT_SECONDS overrides it, an explicit -LogWaitSeconds wins over the environment variable' (($nologDefault.Warnings -join ' ' -match 'after waiting 1200 s') -and ($nologEnv.Warnings -join ' ' -match 'after waiting 777 s') -and ($nologParam.Warnings -join ' ' -match 'after waiting 1 s'))
$script:sim.log = @('{"ops":"result","runId":"x","modes":["seed"],"status":"not-built","exitCode":0,"counts":{}}')
$nb = Invoke-OpsRunner -Mode 'seed' -Arguments @{ runDate = '2026-11-21' } @common -TimeoutSeconds 5
Assert 'not-built is accepted with a warning (skeleton tolerance)' (((Assert-OpsResult -Run $nb).status -eq 'not-built') -and ($nb.Warnings -join ' ' -match 'not-built'))
$script:sim.jobMissing = $true
Assert 'a missing job fails clearly' ((Throws { Invoke-OpsRunner -Mode 'sql-ping' @common }) -match 'does not exist')
$script:sim.jobMissing = $false; $script:sim.jobImage = 'mcr.microsoft.com/k8se/quickstart-jobs:latest'
Assert 'a placeholder image fails clearly (image not built yet)' ((Throws { Invoke-OpsRunner -Mode 'sql-ping' @common }) -match 'not built yet')
$script:sim.jobImage = 'cr.azurecr.io/ops-runner@sha256:' + ('a' * 64); $script:sim.startFails = $true
Assert 'a failed start fails clearly' ((Throws { Invoke-OpsRunner -Mode 'sql-ping' @common }) -match 'Starting the ops-runner job failed \(HTTP 400\)')
$script:sim.startFails = $false; $script:sim.running = $true
Assert 'a timeout fails (the execution never finishes)' ((Throws { Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 1 }) -match 'did not finish within 1 s')
$script:sim.running = $false
Assert 'unknown mode, bad workspace and secret arguments are refused before any call' (($null -ne (Throws { Invoke-OpsRunner -Mode 'format' @common })) -and ($null -ne (Throws { Invoke-OpsRunner -Mode 'sql-ping' -Arguments @{ token = 'x' } @common })))

# ---- DEV-085: the LIVE console stream of the running execution (a Container Apps job result without waiting 4 to 8 minutes for Log Analytics) ----------------------------------------------------------------------
Remove-Item Env:\OPS_RUNNER_LIVE_LOGS -ErrorAction SilentlyContinue
$script:realStreamFn = (Get-Item Function:\Invoke-JobLogStreamRequest).ScriptBlock
$script:streamCalls = [System.Collections.Generic.List[string]]::new(); $script:streamStatus = 200; $script:streamText = ''
function Invoke-JobLogStreamRequest { param($Url, $Token) $script:streamCalls.Add("$Url|$Token"); return @{ Status = $script:streamStatus; Text = $script:streamText } }
$liveStep = '2026-11-24T12:00:01.1234567Z {"ops":"step","runId":"live","mode":"sql-ping","label":"sql-ping","status":"ok","counts":{"resumeMs":900}}'
$liveResult = '2026-11-24T12:00:02.2345678Z {"ops":"result","runId":"live","modes":["sql-ping"],"status":"ok","exitCode":0,"counts":{"sql-ping.resumeMs":900}}'
$resetLive = { $script:sim.log = $null; $script:sim.running = $false; $script:sim.runningPolls = 2; $script:sim.laCalls = 0; $script:sim.proxyCalls = 0; $script:sim.liveCalls.Clear(); $script:sim.liveNoToken = $false; $script:sim.liveNoReplica = $false; $script:sim.liveNoEndpoint = $false; $script:streamCalls.Clear(); $script:streamStatus = 200; $script:streamText = "$liveStep`n$liveResult`n"; $script:sim.jobStatus = 'Succeeded'; $script:sim.calls.Clear() }
& $resetLive
$lv1 = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 30
Assert 'DEV-091: the stream-token POST (getAuthToken) carries a JSON object body ({}): a bodyless POST has no Content-Type and ARM answers HTTP 415 (the live stream then never started); the mock answers 415 to a bodyless POST' (($script:sim.bodies.token -is [System.Collections.IDictionary]) -and (@($script:sim.bodies.token.Keys).Count -eq 0) -and (($script:sim.bodies.token | ConvertTo-Json -Compress) -eq '{}') -and ((Get-Content (Join-Path $hooksRoot 'lib/Invoke-OpsRunner.ps1') -Raw) -match 'getAuthToken[^\r\n]*-Body @\{\} -AllowFail'))
Assert 'DEV-085: while the execution Runs its console is read from the LIVE stream (job endpoint, stream token and replica fetched ONCE and reused; the URL names the execution, replica and the container of the template): the result is parsed without a single Log Analytics read' (($lv1.LogSource -eq 'live-stream') -and ($lv1.Result.status -eq 'ok') -and ($lv1.ExitCode -eq 0) -and ($script:sim.laCalls -eq 0) -and ($lv1.Warnings.Count -eq 0) -and ($lv1.LogRead.source -eq 'live-stream') -and ($lv1.Steps.Count -eq 1) -and (@($script:sim.liveCalls | Where-Object { $_ -eq 'token' }).Count -eq 1) -and (@($script:sim.liveCalls | Where-Object { $_ -eq 'replicas' }).Count -eq 1) -and (@($script:sim.liveCalls | Where-Object { $_ -eq 'job-endpoint' }).Count -eq 1) -and ($script:streamCalls.Count -ge 2) -and ($script:streamCalls[0] -like 'https://swedencentral.azurecontainerapps.dev/subscriptions/*/resourceGroups/rg-cs22demo-tfake-sdc/jobs/job-ops-runner-tfake/executions/job-x-exec1/replicas/job-x-exec1-r1/containers/ops-runner/logstream?follow=false&tailLines=300&output=text|*'))
Assert 'DEV-085: the stream token is sent to the stream only (as its bearer) and never appears in the run result, its tail or its warnings' (($script:streamCalls[0] -match '\|stream-token-not-a-secret$') -and (($lv1 | ConvertTo-Json -Depth 8) -notmatch 'stream-token-not-a-secret'))
& $resetLive; $script:streamStatus = 404; $script:sim.log = $good
$lv2 = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 30
Assert 'DEV-085: an unavailable stream (HTTP 404) FALLS BACK to Log Analytics: same result, LogSource log-analytics, the reason in LiveLogNote (not a warning), the run does not fail' (($lv2.LogSource -eq 'log-analytics') -and ($lv2.Result.status -eq 'ok') -and ($script:sim.laCalls -ge 1) -and ($lv2.Warnings.Count -eq 0) -and ($lv2.LiveLogNote -match 'HTTP 404') -and ($lv2.LiveLogNote -match 'Log Analytics is read instead'))
foreach ($mode in 'liveNoEndpoint', 'liveNoToken', 'liveNoReplica') {
    & $resetLive; $script:sim[$mode] = $true; $script:sim.log = $good
    $lvx = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 30
    $want = switch ($mode) { 'liveNoEndpoint' { 'no log stream endpoint' } 'liveNoToken' { 'token was not issued' } 'liveNoReplica' { 'no line read' } }
    if (-not (($lvx.LogSource -eq 'log-analytics') -and ($lvx.Result.status -eq 'ok') -and ($lvx.LiveLogNote -match $want) -and ($script:streamCalls.Count -eq 0))) { Assert "DEV-085: $mode falls back quietly to Log Analytics" $false "$($lvx.LogSource) $($lvx.LiveLogNote)"; break }
    if ($mode -eq 'liveNoReplica') { Assert 'DEV-085: no job endpoint, a refused stream token (403) and a replica that is not there yet each fall back quietly to Log Analytics (the stream is never asked without them); the result is the same' $true }
}
& $resetLive; $script:streamText = "$liveStep`n"; $script:sim.log = $good
$lv3 = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 30
Assert 'DEV-085: a stream that shows the step but not the final result line is not trusted for the result: Log Analytics is read (the note says what the stream had)' (($lv3.LogSource -eq 'log-analytics') -and ($lv3.Result.status -eq 'ok') -and ($lv3.LiveLogNote -match '1 line\(s\) read') -and ($script:sim.laCalls -ge 1))
$env:OPS_RUNNER_LIVE_LOGS = 'false'; & $resetLive; $script:sim.log = $good
$lv4 = Invoke-OpsRunner -Mode 'sql-ping' @common -TimeoutSeconds 30
Assert 'DEV-085: OPS_RUNNER_LIVE_LOGS=false switches the stream off: no endpoint, token, replica or stream request; Log Analytics as before' (($lv4.LogSource -eq 'log-analytics') -and ($script:sim.liveCalls.Count -eq 0) -and ($script:streamCalls.Count -eq 0) -and ($lv4.LiveLogNote -eq '') -and ($lv4.Result.status -eq 'ok'))
$offVals = foreach ($v in 'false', 'FALSE', '0', 'no', 'off') { $env:OPS_RUNNER_LIVE_LOGS = $v; Test-JobLiveLogsEnabled }; Remove-Item Env:\OPS_RUNNER_LIVE_LOGS; $onDefault = Test-JobLiveLogsEnabled; $env:OPS_RUNNER_LIVE_LOGS = 'true'; $onTrue = Test-JobLiveLogsEnabled; Remove-Item Env:\OPS_RUNNER_LIVE_LOGS
Assert 'DEV-085: the live stream is on by default and off for false, FALSE, 0, no, off' ((@($offVals | Where-Object { $_ }).Count -eq 0) -and $onDefault -and $onTrue)
# the reader: lines accumulate without duplicates (the stream returns the last 300 lines), and four failures in a row disable it
$rd = New-JobLiveLogReader -JobId '/subscriptions/x/resourceGroups/rg-cs22demo-tfake-sdc/providers/Microsoft.App/jobs/job-ops-runner-tfake' -ExecutionName 'job-x-exec1' -Container 'ops-runner'
& $resetLive; $script:streamText = "a`nb`n"; $null = Update-JobLiveLogs -Reader $rd; $script:streamText = "a`nb`nc`n"; $null = Update-JobLiveLogs -Reader $rd; $null = Update-JobLiveLogs -Reader $rd
Assert 'DEV-085: the reader appends only new lines (a tail that repeats earlier lines adds nothing), in order' ((@($rd.Lines) -join ',') -eq 'a,b,c' -and ($rd.Reads -eq 3))
$script:streamStatus = 500; $before = $script:streamCalls.Count
foreach ($i in 1..6) { $null = Update-JobLiveLogs -Reader $rd }
Assert 'DEV-085: four failed reads in a row disable the reader (the stream is not asked a fifth time), the last error is kept, and Update-JobLiveLogs never throws' ($rd.Disabled -and ($script:streamCalls.Count - $before -eq 4) -and ($rd.LastError -match 'HTTP 500') -and ($rd.Lines.Count -eq 3))
Assert 'DEV-085: the stream helpers are in the shared hook library and Invoke-OpsRunner polls them while the execution Runs and once more after it ends (LivePollSeconds)' ((($opsSrc = Get-Content (Join-Path $hooksRoot 'lib/Invoke-OpsRunner.ps1') -Raw) -match 'function Update-JobLiveLogs') -and ($opsSrc -match 'function New-JobLiveLogReader') -and ($opsSrc -match '\[int\]\$LivePollSeconds = 4') -and ($opsSrc -match "if \(\`$st -eq 'Running'\) \{ \`$running = \`$true; if \(\`$live\)") -and ($opsSrc -match 'getAuthToken') -and ($opsSrc -match 'eventStreamEndpoint') -and ($opsSrc -match "logstream\?follow=false&tailLines=300&output=text"))
$env:OPS_RUNNER_LIVE_LOGS = 'false'; $script:sim.runningPolls = 0; $script:sim.log = $null; Set-Item Function:\Invoke-JobLogStreamRequest $script:realStreamFn

# ======================================================================================================================
# Kill switch (create-if-absent, async poll) and role helper
# ======================================================================================================================
$script:ks = @{ values = @{}; puts = [System.Collections.Generic.List[string]]::new(); lag = 0; pending = @{} }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $k = $script:ks
    if ($IdPath -match '/namedValues/(tf-ks-[a-z]+)$') {
        $n = $Matches[1]
        if ($Method -eq 'PUT') { $k.puts.Add("$n=$($Body.properties.value)"); $k.pending[$n] = @{ value = $Body.properties.value; left = $k.lag }; return $null }
        if ($Method -eq 'GET') {
            if ($k.pending.ContainsKey($n)) { if ($k.pending[$n].left -gt 0) { $k.pending[$n].left--; return (Fail 404) } $k.values[$n] = $k.pending[$n].value; $k.pending.Remove($n) }
            if ($k.values.ContainsKey($n)) { return [pscustomobject]@{ properties = [pscustomobject]@{ displayName = $n; value = $k.values[$n] } } }
            return (Fail 404 'NotFound') } }
    throw "unexpected ARM call $Method $IdPath" }
$ksRg = 'rg-cs22demo-tfake-sdc'; $ksApim = 'apim-cs22demo-tfake-abc12'
$id = Get-KillSwitchNamedValueId -ResourceGroup $ksRg -ApimName $ksApim -Agent 'extraction'
Assert 'named value ID is the ARM path of tf-ks-<agent>' ($id -eq "/subscriptions/$sub/resourceGroups/$ksRg/providers/Microsoft.ApiManagement/service/$ksApim/namedValues/tf-ks-extraction")
Assert 'an unknown agent is refused' ($null -ne (Throws { Get-KillSwitchNamedValueId -ResourceGroup $ksRg -ApimName $ksApim -Agent 'rogue' }))
$script:ks.values['tf-ks-extraction'] = 'stopped'
$r = Initialize-KillSwitchValue -NamedValueId $id -PollSeconds 0 -TimeoutSeconds 2
Assert 'an existing STOPPED value is never touched (no PUT)' (($r -eq 'existing:stopped') -and ($script:ks.puts.Count -eq 0) -and ($script:ks.values['tf-ks-extraction'] -eq 'stopped'))
$script:ks.values.Clear(); $script:ks.lag = 3
$r = Initialize-KillSwitchValue -NamedValueId $id -PollSeconds 0 -TimeoutSeconds 5
Assert 'an absent value is created as running once and polled until it reads back (D22: 202 then lag)' (($r -eq 'created') -and ($script:ks.puts.Count -eq 1) -and ($script:ks.puts[0] -eq 'tf-ks-extraction=running'))
$script:ks.values.Clear(); $script:ks.puts.Clear(); $script:ks.lag = 100000
$msg = Throws { Initialize-KillSwitchValue -NamedValueId $id -PollSeconds 0 -TimeoutSeconds 1 }
Assert 'when the value never reads back the hook fails after ONE put (an existing value is never overwritten on a re-run)' (($msg -match 'did not read back') -and ($script:ks.puts.Count -eq 1))
$script:ks.values.Clear(); $script:ks.puts.Clear(); $script:ks.pending.Clear(); $script:ks.lag = 1
$all = Initialize-KillSwitchValues -ResourceGroup $ksRg -ApimName $ksApim -PollSeconds 0 -TimeoutSeconds 5
Assert 'six values: extraction, examination, sharia, screening, release, supervisor' ((@($all.Keys) -join ',') -eq 'extraction,examination,sharia,screening,release,supervisor' -and (@($all.Values | Where-Object { $_ -eq 'created' }).Count -eq 6) -and ($script:ks.puts.Count -eq 6))
$script:ks.values['tf-ks-sharia'] = 'stopped'; $script:ks.puts.Clear()
$all2 = Initialize-KillSwitchValues -ResourceGroup $ksRg -ApimName $ksApim -PollSeconds 0 -TimeoutSeconds 5
Assert 're-running keeps a stopped agent stopped and writes nothing' (($all2.sharia -eq 'existing:stopped') -and ($script:ks.puts.Count -eq 0) -and ($script:ks.values['tf-ks-sharia'] -eq 'stopped'))

$script:armCalls = [System.Collections.Generic.List[hashtable]]::new(); $script:armMode = 'ok'
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $script:armCalls.Add(@{ m = $Method; p = $IdPath; b = $Body })
    if ($Method -eq 'PUT' -and $IdPath -match '/roleAssignments/') {
        switch ($script:armMode) { 'exists' { return (Fail 409 'RoleAssignmentExists') } 'notfound-once' { $script:armMode = 'ok'; return (Fail 400 'PrincipalNotFound: not replicated') } 'denied' { return (Fail 403 'AuthorizationFailed') } default { return [pscustomobject]@{ id = 'x' } } } }
    throw "unexpected ARM call $Method $IdPath" }
$scope = "/subscriptions/$sub/resourceGroups/$ksRg/providers/Microsoft.ApiManagement/service/$ksApim/namedValues/tf-ks-extraction"
$guid = '12345678-1234-1234-1234-123456789abc'
Assert 'role assignment by GUID uses the full subscription-level role definition ID and a deterministic assignment name' ((Grant-DemoAzureRole -PrincipalId $guid -RoleId $guid -Scope $scope) -and ($script:armCalls[0].b.properties.roleDefinitionId -eq "/subscriptions/$sub/providers/Microsoft.Authorization/roleDefinitions/$guid") -and ($script:armCalls[0].b.properties.principalType -eq 'ServicePrincipal'))
$null = Grant-DemoAzureRole -PrincipalId $guid -RoleId $guid -Scope $scope
Assert 'the assignment name is stable across runs (idempotent PUT)' ($script:armCalls[0].p -eq $script:armCalls[1].p)
$script:armMode = 'exists'; Assert 'RoleAssignmentExists (409) counts as success' (Grant-DemoAzureRole -PrincipalId $guid -RoleId $guid -Scope $scope)
$script:armMode = 'notfound-once'; Assert 'PrincipalNotFound is retried (identity replication)' (Grant-DemoAzureRole -PrincipalId $guid -RoleId "/subscriptions/$sub/providers/Microsoft.Authorization/roleDefinitions/$guid" -Scope $scope -RetrySeconds 60)
$script:armMode = 'denied'; Assert 'any other error is thrown' ($null -ne (Throws { Grant-DemoAzureRole -PrincipalId $guid -RoleId $guid -Scope $scope }))
Assert 'role IDs that are neither a GUID nor a full ID are refused (never by name)' (($null -ne (Throws { Resolve-RoleDefinitionId -RoleId 'Contributor' })) -and ($null -ne (Throws { Resolve-RoleDefinitionId -RoleId '/subscriptions/x/providers/Microsoft.Authorization/roleDefinitions/y' })))
$script:armMode = 'ok'; $script:armCalls.Clear()
$n = Grant-KillSwitchWriterRoles -ResourceGroup $ksRg -ApimName $ksApim -WorkflowPrincipalId $guid -RoleId "/subscriptions/$sub/providers/Microsoft.Authorization/roleDefinitions/$guid"
Assert 'tf-killswitch-writer is assigned at each of the six named-value scopes' (($n -eq 6) -and (@($script:armCalls | Where-Object { $_.p -match '/namedValues/tf-ks-[a-z]+/providers/Microsoft.Authorization/roleAssignments/' }).Count -eq 6))

# readiness and policy arming
$script:svc = @{ apim = $true; present = 6; faultLeft = 0; faultMatch = '.'; faultCode = 500; faultMsg = 'x'; getCalls = 0 }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $script:svc.getCalls++
    if ($script:svc.faultLeft -gt 0 -and $IdPath -match $script:svc.faultMatch) { $script:svc.faultLeft--; return (Fail $script:svc.faultCode $script:svc.faultMsg) }
    if ($IdPath -match '/service$') { return [pscustomobject]@{ value = @([pscustomobject]@{ name = 'apim-x' }) } }
    if ($IdPath -match '/service/[^/]+$') { if ($script:svc.apim) { return [pscustomobject]@{ name = 'apim-x' } } return (Fail 404) }
    if ($IdPath -match '/namedValues/tf-ks-(\w+)$') { $i = @((Get-DemoAgentServers).Keys).IndexOf($Matches[1]); if ($i -lt $script:svc.present) { return [pscustomobject]@{ properties = [pscustomobject]@{ value = 'running' } } } return (Fail 404) }
    if ($IdPath -match '/apis/(mcp-tf-[a-z-]+)/policies/policy') { $script:policyReads += $Matches[1]; return [pscustomobject]@{ properties = [pscustomobject]@{ value = $(if ($script:policyBad -eq $Matches[1]) { '<policies/>' } else { '<policies><inbound><validate-azure-ad-token /></inbound></policies>' }) } } }
    throw "unexpected ARM call $Method $IdPath" }
Assert 'APIM_KILLSWITCH_READY is true only if APIM exists and all six values exist' ((Test-ApimKillSwitchReady -ResourceGroup $ksRg -ApimName 'apim-x') -eq $true)
$script:svc.present = 5; Assert 'five of six values: not ready' ((Test-ApimKillSwitchReady -ResourceGroup $ksRg -ApimName 'apim-x') -eq $false)
$script:svc.present = 6; $script:svc.apim = $false; Assert 'no APIM: not ready' ((Test-ApimKillSwitchReady -ResourceGroup $ksRg -ApimName 'apim-x') -eq $false)
$script:svc.apim = $true
# DEV-069: only a definitive 404 means "not ready"; a transient error is retried and, if it persists, stops the hook (never `false` on a healthy estate)
$fast = @{ ResourceGroup = $ksRg; ApimName = 'apim-x'; BaseDelaySeconds = 0 }
foreach ($t in @(@(500, 'ManagementApiRequestFailed: Failed to connect to management endpoint (Developer SKU maintenance)'), @(409, 'ServiceLocked: The API Service is transitioning at this time'), @(429, 'TooManyRequests'), @(503, 'ServiceUnavailable'), @(-1, 'network: connection reset'), @(403, 'AuthorizationFailed'))) {
    $script:svc.present = 6; $script:svc.faultMatch = '/namedValues/tf-ks-sharia$'; $script:svc.faultCode = $t[0]; $script:svc.faultMsg = $t[1]; $script:svc.faultLeft = 2
    $r = $null; $thrown = Throws { $script:r = Test-ApimKillSwitchReady @fast }
    Assert "DEV-069: HTTP $($t[0]) on a named value twice, then healthy: retried and ready (true), not false" (($null -eq $thrown) -and ($script:r -eq $true) -and ($script:svc.faultLeft -eq 0))
}
$script:svc.faultMatch = '/service/apim-x$'; $script:svc.faultCode = 409; $script:svc.faultMsg = 'ServiceLocked'; $script:svc.faultLeft = 3
$r = Test-ApimKillSwitchReady @fast
Assert 'DEV-069: ServiceLocked on the service GET three times, then healthy: ready' (($r -eq $true) -and ($script:svc.faultLeft -eq 0))
$script:svc.faultMatch = '/namedValues/tf-ks-extraction$'; $script:svc.faultCode = 500; $script:svc.faultMsg = 'ManagementApiRequestFailed'; $script:svc.faultLeft = 100; $script:svc.getCalls = 0
$msg = Throws { $null = Test-ApimKillSwitchReady @fast -Attempts 4 }
Assert 'DEV-069: a persistent transient error stops the hook with a clear message (no false), after the bounded number of reads' (($msg -match 'Cannot tell whether named value tf-ks-extraction') -and ($msg -match 'APIM_KILLSWITCH_READY is NOT set to false') -and ($msg -match '4 reads failed') -and ($script:svc.faultLeft -eq 96))
$script:svc.faultLeft = 0
$script:svc.faultMatch = '/service$'; $script:svc.faultCode = 500; $script:svc.faultMsg = 'InternalServerError'; $script:svc.faultLeft = 100
$msg = Throws { $null = Test-ApimKillSwitchReady -ResourceGroup $ksRg -BaseDelaySeconds 0 -Attempts 3 }
Assert 'DEV-069: the service listing failing persistently also stops (it is not "no APIM")' (($msg -match 'Cannot tell whether the API Management services') -and ($script:svc.faultLeft -eq 97))
$script:svc.faultLeft = 0
$script:svc.faultMatch = '/namedValues/tf-ks-screening$'; $script:svc.faultCode = 404; $script:svc.faultMsg = 'NotFound'; $script:svc.faultLeft = 1; $script:svc.getCalls = 0
Assert 'DEV-069: a definitive 404 of a named value is "not ready" at once (no retry)' (((Test-ApimKillSwitchReady @fast) -eq $false) -and ($script:svc.faultLeft -eq 0))
$script:svc.faultLeft = 0
$ksSrc = Get-Content (Join-Path $hooksRoot 'lib/ApimKillSwitch.ps1') -Raw
$ksFn = [regex]::Match($ksSrc, '(?s)function Test-ApimKillSwitchReady.*?\nfunction Enable-ApimMcpPolicies').Value
Assert 'DEV-069: Test-ApimKillSwitchReady has no "if failed then false" shortcut left (only Read-ApimResourceStrict decides absence)' (($ksFn.Length -gt 100) -and ($ksFn -notmatch 'Test-AzFailed') -and ($ksFn -match 'Read-ApimResourceStrict'))
$script:svc.present = 6
$script:azCalls = @(); $script:policyReads = @(); $script:policyBad = ''
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) $script:azCalls += , @($ArgList); return $null }
$ver = Enable-ApimMcpPolicies -ResourceGroup $ksRg -ApimName 'apim-x'
$dep = ($script:azCalls[0] -join ' ')
Assert 'arming deploys the policies module with armed=true into the demo group' (($dep -match 'deployment group create') -and ($dep -match 'apim-mcp-policies\.bicep') -and ($dep -match 'armed=true') -and ($dep -match 'apimName=apim-x') -and ($dep -match "--resource-group $ksRg"))
Assert 'every one of the 8 MCP APIs is read back and carries validate-azure-ad-token' ((@($ver).Count -eq 8) -and (@($script:policyReads | Select-Object -Unique).Count -eq 8))
$script:policyBad = 'mcp-tf-sharia'
Assert 'an unarmed MCP API stops the hook before the flag is set' ((Throws { Enable-ApimMcpPolicies -ResourceGroup $ksRg -ApimName 'apim-x' }) -match 'mcp-tf-sharia')
Remove-Item Function:\Invoke-Az, Function:\Invoke-Arm, Function:\Invoke-AzRest

# ======================================================================================================================
# warm-up.ps1 (DEV-071): docs-service LAST (after the SQL resume), ClamAV warm call
# ======================================================================================================================
$wuPath = Join-Path $hooksRoot 'warm-up.ps1'
$wuSrc = Get-Content $wuPath -Raw
$wuAst = [System.Management.Automation.Language.Parser]::ParseFile($wuPath, [ref]$null, [ref]$null)
foreach ($fn in $wuAst.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) { . ([scriptblock]::Create($fn.Extent.Text)) }
$iSql = $wuSrc.IndexOf("Invoke-OpsRunner -Mode 'sql-ping'"); $iDocs = $wuSrc.IndexOf("-Name 'docs-service' -Url"); $iClam = $wuSrc.IndexOf('Invoke-ClamAvWarm -Url'); $iApps = $wuSrc.IndexOf('foreach ($a in $apps.Keys)')
Assert 'DEV-071 warm-up order: the other apps first, then the SQL resume, then docs-service (health twice), then the ClamAV warm call last' (($iApps -ge 0) -and ($iApps -lt $iSql) -and ($iSql -lt $iDocs) -and ($iDocs -lt $iClam) -and ($wuSrc -notmatch "'docs-service' = 'SERVICE_DOCS_SERVICE_URI'"))
Assert 'DEV-071 warm-up: the ClamAV warm call defaults to the daemon-version route GET /docs/scan/status (not /healthz, which never touches clamd) and has its own timeout and settle parameters' (($wuSrc -match "\[string\]\`$ClamAvPath = '/docs/scan/status'") -and ($wuSrc -match 'ClamAvTimeoutSeconds') -and ($wuSrc -match 'ClamAvSettleSeconds') -and ($wuSrc -match "'--resource', \`$aud") -and ($wuSrc -match '-NoRelogin'))
$script:wu = @{ queue = [System.Collections.Generic.Queue[int]]::new(); sleeps = [System.Collections.Generic.List[double]]::new(); auth = @() }
function Invoke-WebRequest { param($Uri, $Headers, [switch]$SkipHttpErrorCheck, $TimeoutSec, $Method)
    $script:wu.auth += [string]$Headers['Authorization']
    $code = if ($script:wu.queue.Count -gt 0) { $script:wu.queue.Dequeue() } else { 200 }
    return [pscustomobject]@{ StatusCode = $code } }
function Start-Sleep { param([Parameter(Position = 0)][double]$Seconds = 0, [int]$Milliseconds = 0) $script:wu.sleeps.Add($Seconds) }
$cw = Invoke-ClamAvWarm -Url 'https://docs.example.test/docs/scan/status' -Token 'tok-0123456789' -TimeoutSeconds 60
Assert 'DEV-071 ClamAV warm call: 200 at once = ready, one attempt, no wait, bearer sent' (($cw.ready -eq $true) -and ($cw.status -eq 200) -and ($cw.attempts -eq 1) -and ($cw.mode -eq 'authenticated') -and ($script:wu.sleeps.Count -eq 0) -and ($script:wu.auth[-1] -eq 'Bearer tok-0123456789'))
$script:wu.queue.Enqueue(503); $script:wu.queue.Enqueue(503)
$cw = Invoke-ClamAvWarm -Url 'https://docs.example.test/docs/scan/status' -Token 'tok-0123456789' -TimeoutSeconds 60
Assert 'DEV-071 ClamAV warm call: SCAN_UNAVAILABLE (503, sidecar still starting) is retried every 10 s until clamd answers' (($cw.ready -eq $true) -and ($cw.attempts -eq 3) -and (@($script:wu.sleeps).Count -eq 2) -and ($script:wu.sleeps[0] -eq 10))
$script:wu.sleeps.Clear(); $script:wu.queue.Enqueue(401)
$cw = Invoke-ClamAvWarm -Url 'https://docs.example.test/docs/scan/status' -TimeoutSeconds 60 -SettleSeconds 45 -DocsWasCold $true
Assert 'DEV-071 ClamAV warm call: 401 (the operator holds no platform role) is recorded as unauthenticated, and after a COLD docs-service start the script waits the settle time instead' (($cw.ready -eq $false) -and ($cw.mode -eq 'unauthenticated') -and ($cw.settleSec -eq 45) -and ($script:wu.sleeps[-1] -eq 45) -and ($script:wu.auth[-1] -eq ''))
$script:wu.sleeps.Clear(); $script:wu.queue.Enqueue(403)
$cw = Invoke-ClamAvWarm -Url 'https://docs.example.test/docs/scan/status' -TimeoutSeconds 60 -SettleSeconds 45 -DocsWasCold $false
Assert 'DEV-071 ClamAV warm call: 403 on an already warm docs-service waits nothing' (($cw.mode -eq 'unauthenticated') -and ($cw.settleSec -eq 0) -and ($script:wu.sleeps.Count -eq 0))
$script:wu.queue.Enqueue(503)
$cw = Invoke-ClamAvWarm -Url 'https://docs.example.test/docs/scan/status' -Token 'tok-0123456789' -TimeoutSeconds 0
Assert 'DEV-071 ClamAV warm call: a daemon that never answers ends at the timeout, not ready, with the last status' (($cw.ready -eq $false) -and ($cw.status -eq 503) -and ($cw.attempts -eq 1))
Remove-Item Function:\Invoke-WebRequest, Function:\Start-Sleep

# ======================================================================================================================
# Foundry blocklist items (DEV-012): out of Bicep, one PUT per item from the guardrail source, list read-back, never a single-item GET
# ======================================================================================================================
$blSrcPath = Join-Path $demoRoot 'infra/modules/ai/guardrails/bl-tipping-off.json'
$blRaw = Get-Content $blSrcPath -Raw | ConvertFrom-Json -Depth 20
$blSrc = Read-FoundryBlocklistSource
$fb = Get-Content (Join-Path $demoRoot 'infra/modules/ai/foundry-blocklist.bicep') -Raw   # DEV-049: the blocklist moved out of foundry.bicep
$fbAll = @('foundry.bicep', 'foundry-blocklist.bicep', 'foundry-rai.bicep') | ForEach-Object { Get-Content (Join-Path $demoRoot "infra/modules/ai/$_") -Raw }
Assert 'blocklist source: default path is the guardrail file Bicep loads, name and API version = the foundry-blocklist.bicep literals, every item read' (((Get-FoundryBlocklistSourcePath) -eq (Join-Path $realDemoRoot 'infra/modules/ai/guardrails/bl-tipping-off.json')) -and ($blSrc.name -eq 'bl-tipping-off') -and ($fb -match "(?m)^\s*name: 'bl-tipping-off'") -and ($fb -match "loadJsonContent\('guardrails/bl-tipping-off\.json'\)") -and ($fb -match ("raiBlocklists@" + [regex]::Escape($script:FoundryRaiApiVersion) + "'")) -and (@($blSrc.items).Count -eq @($blRaw.items).Count) -and (@($blSrc.items).Count -gt 0))
Assert 'foundry-blocklist.bicep declares the blocklist but no module under infra/modules/ai declares a raiBlocklistItems resource (what-if cannot GET a single item)' (($fb -match "resource blocklist 'Microsoft\.CognitiveServices/accounts/raiBlocklists@") -and (@($fbAll | Where-Object { $_ -match "(?m)^resource \w+ 'Microsoft\.CognitiveServices/accounts/raiBlocklists/raiBlocklistItems@" }).Count -eq 0))
foreach ($case in @(
        @{ n = 'duplicate item names'; j = '{"name":"x/bl-a","items":[{"name":"t1","properties":{"pattern":"a","isRegex":false}},{"name":"T1","properties":{"pattern":"b","isRegex":false}}]}'; m = 'duplicate' },
        @{ n = 'a non-boolean isRegex'; j = '{"name":"x/bl-a","items":[{"name":"t1","properties":{"pattern":"a","isRegex":"false"}}]}'; m = 'isRegex' },
        @{ n = 'an item name that is not URL-safe'; j = '{"name":"x/bl-a","items":[{"name":"t1/../x","properties":{"pattern":"a","isRegex":false}}]}'; m = 'invalid item name' },
        @{ n = 'an empty pattern'; j = '{"name":"x/bl-a","items":[{"name":"t1","properties":{"pattern":" ","isRegex":false}}]}'; m = 'no pattern' },
        @{ n = 'no items'; j = '{"name":"x/bl-a","items":[]}'; m = 'no items' })) {
    $p = Join-Path $tmp 'bl-bad.json'; Set-Content -Path $p -Value $case.j -Encoding utf8
    Assert "blocklist source with $($case.n) is refused before any call" ((Throws { Read-FoundryBlocklistSource -Path $p }) -match $case.m)
}

# simulated Cognitive Services RP: list GET works, single-item GET answers 400 (the DEV-012 behaviour), PUT upserts
$script:bl = @{ exists = $true; items = [ordered]@{}; calls = [System.Collections.Generic.List[string]]::new(); failLeft = 0; failCode = 409; dropOnPut = '' }
function Invoke-BlSim { param($Method, $IdPath, $ApiVersion, $Body)
    $s = $script:bl; $s.calls.Add("$Method $IdPath api-version=$ApiVersion")
    if ($IdPath -match '/accounts/aif-x/raiBlocklists/bl-tipping-off$' -and $Method -eq 'GET') { if ($s.exists) { return [pscustomobject]@{ name = 'bl-tipping-off' } } return (Fail 404 'NotFound') }
    if ($IdPath -match '/raiBlocklists/bl-tipping-off/raiBlocklistItems$' -and $Method -eq 'GET') {
        return [pscustomobject]@{ value = @($s.items.Keys | ForEach-Object { [pscustomobject]@{ name = $_; properties = [pscustomobject]@{ pattern = $s.items[$_].pattern; isRegex = $s.items[$_].isRegex } } }) } }
    if ($IdPath -match '/raiBlocklists/bl-tipping-off/raiBlocklistItems/([^/]+)$') {
        $n = $Matches[1]
        if ($Method -eq 'GET') { return (Fail 400 '') }
        if ($Method -eq 'PUT') {
            if ($s.failLeft -gt 0) { $s.failLeft--; return (Fail $s.failCode 'simulated failure') }
            if ($n -ne $s.dropOnPut) { $s.items[$n] = @{ pattern = $Body.properties.pattern; isRegex = $Body.properties.isRegex } }
            return [pscustomobject]@{ name = $n } } }
    return (Fail 500 "unexpected ARM call $Method $IdPath") }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $r = Invoke-BlSim -Method $Method -IdPath $IdPath -ApiVersion $ApiVersion -Body $Body
    if ((Test-AzFailed $r) -and -not $AllowFail) { throw "REST $Method failed (HTTP $($r.ExitCode))" }
    return $r }
$blArgs = @{ ResourceGroup = 'rg-cs22demo-tfake-sdc'; AccountName = 'aif-x'; RetrySeconds = 0 }
$n = @($blSrc.items).Count
$r = Set-FoundryBlocklistItems @blArgs
$puts = @($script:bl.calls | Where-Object { $_ -like 'PUT *' })
$first = $blSrc.items[0]
Assert 'empty blocklist: one PUT per source item, api 2025-06-01, path .../raiBlocklistItems/<name>, body = source pattern and isRegex' (($r.created -eq $n) -and ($puts.Count -eq $n) -and (@($puts | Where-Object { $_ -notmatch "^PUT /subscriptions/$sub/resourceGroups/rg-cs22demo-tfake-sdc/providers/Microsoft\.CognitiveServices/accounts/aif-x/raiBlocklists/bl-tipping-off/raiBlocklistItems/[A-Za-z0-9_.-]+ api-version=2025-06-01$" }).Count -eq 0) -and ($script:bl.items[$first.name].pattern -ceq $first.pattern) -and ($script:bl.items[$first.name].isRegex -eq $first.isRegex) -and ($script:bl.items.Count -eq $n))
Assert 'the hook never GETs a single blocklist item (only the list) and never deletes' ((@($script:bl.calls | Where-Object { $_ -match '^GET .*/raiBlocklistItems/' }).Count -eq 0) -and (@($script:bl.calls | Where-Object { $_ -like 'DELETE *' }).Count -eq 0))
$script:bl.calls.Clear()
$r = Set-FoundryBlocklistItems @blArgs
Assert 're-run on a complete list writes nothing (idempotent)' (($r.unchanged -eq $n) -and ($r.created -eq 0) -and ($r.updated -eq 0) -and (@($script:bl.calls | Where-Object { $_ -like 'PUT *' }).Count -eq 0))
$script:bl.items[$first.name] = @{ pattern = 'drifted'; isRegex = (-not $first.isRegex) }; $script:bl.items['zz-foreign'] = @{ pattern = 'keep me'; isRegex = $false }; $script:bl.calls.Clear()
$r = Set-FoundryBlocklistItems @blArgs 3>$null
Assert 'a drifted item is rewritten from the source; an item not in the source is reported and kept' (($r.updated -eq 1) -and (@($script:bl.calls | Where-Object { $_ -like 'PUT *' }).Count -eq 1) -and ($script:bl.items[$first.name].pattern -ceq $first.pattern) -and (@($r.extra) -contains 'zz-foreign') -and $script:bl.items.Contains('zz-foreign'))
$script:bl.items.Clear(); $script:bl.failLeft = 2; $script:bl.failCode = 409
$r = Set-FoundryBlocklistItems @blArgs 3>$null 6>$null
Assert '409 (another operation on the account) is retried, then the item is written' (($r.created -eq $n) -and ($script:bl.items.Count -eq $n))
$script:bl.items.Clear(); $script:bl.failLeft = 1; $script:bl.failCode = 403; $script:bl.calls.Clear()
Assert 'any other PUT error (403) stops the hook at once, with the item name' (((Throws { Set-FoundryBlocklistItems @blArgs }) -match "bl-tipping-off/$($first.name) could not be written \(HTTP 403, attempt 1\)") -and (@($script:bl.calls | Where-Object { $_ -like 'PUT *' }).Count -eq 1))
$script:bl.failLeft = 0; $script:bl.items.Clear(); $script:bl.dropOnPut = $blSrc.items[-1].name
Assert 'the list read-back fails the hook when an item is missing after the write' ((Throws { Set-FoundryBlocklistItems @blArgs }) -match "read-back: 1 item\(s\) missing or different after the write: $([regex]::Escape($blSrc.items[-1].name))")
$script:bl.dropOnPut = ''; $script:bl.exists = $false; $script:bl.calls.Clear()
Assert 'no blocklist (not provisioned): the hook stops with a clear message and writes nothing' (((Throws { Set-FoundryBlocklistItems @blArgs }) -match 'provision first') -and (@($script:bl.calls | Where-Object { $_ -like 'PUT *' }).Count -eq 0))
$script:bl.exists = $true; Remove-Item Function:\Invoke-Arm

# Spn mode end to end: the REAL Invoke-Arm -> Invoke-AzRest -> Invoke-BearerRest -> Get-AzToken chain; az (signed in as the certificate SPN) only mints the ARM token
${function:Invoke-Arm} = $script:realInvokeArm; ${function:Invoke-AzRest} = $script:realInvokeAzRest
$savedMode = $env:DEMO_AUTH_MODE; $env:DEMO_AUTH_MODE = 'Spn'; $script:TokenCache.Clear()
$script:tokCalls = @(); $script:authHeaders = [System.Collections.Generic.List[string]]::new(); $script:hosts = [System.Collections.Generic.HashSet[string]]::new()
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin)
    $script:tokCalls += , @($ArgList)
    if ($ArgList[0] -eq 'account' -and $ArgList[1] -eq 'get-access-token') { return [pscustomobject]@{ accessToken = 'spn-arm-token-0123456789'; expires_on = ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + 3600) } }
    throw "unexpected az call $($ArgList -join ' ')" }
function Invoke-WebRequest { param($Uri, $Method, $Headers, $TimeoutSec, [switch]$SkipHttpErrorCheck, [switch]$SkipHeaderValidation, $Body, $ContentType)
    $u = [uri]$Uri; [void]$script:hosts.Add($u.Host); $script:authHeaders.Add([string]$Headers.Authorization)
    $api = [regex]::Match($u.Query, 'api-version=([^&]+)').Groups[1].Value
    $b = if ($Body) { $Body | ConvertFrom-Json -Depth 20 } else { $null }
    $r = Invoke-BlSim -Method $Method -IdPath $u.AbsolutePath -ApiVersion $api -Body $b
    if (Test-AzFailed $r) { return [pscustomobject]@{ StatusCode = $r.ExitCode; Content = (@{ error = @{ code = 'Sim'; message = $r.Error } } | ConvertTo-Json -Compress); Headers = @{} } }
    return [pscustomobject]@{ StatusCode = 200; Content = ($r | ConvertTo-Json -Depth 20 -Compress); Headers = @{} } }
$script:bl.items.Clear(); $script:bl.calls.Clear()
$r = Set-FoundryBlocklistItems @blArgs
$tok = @($script:tokCalls | Where-Object { ($_ -join ' ') -eq 'account get-access-token --resource https://management.azure.com -o json' })
Assert 'Spn mode: the items are written through ARM with the az (service principal) token, ARM host only, no Graph, no interactive login' (($r.created -eq $n) -and ($script:bl.items.Count -eq $n) -and ($tok.Count -ge 1) -and ($script:tokCalls.Count -eq $tok.Count) -and ((@($script:hosts) -join ',') -eq 'management.azure.com') -and (@($script:authHeaders | Where-Object { $_ -ne 'Bearer spn-arm-token-0123456789' }).Count -eq 0))
$env:DEMO_AUTH_MODE = $savedMode; if (-not $savedMode) { Remove-Item Env:\DEMO_AUTH_MODE -ErrorAction SilentlyContinue }
$script:TokenCache.Clear()
Remove-Item Function:\Invoke-Az, Function:\Invoke-WebRequest, Function:\Invoke-Arm, Function:\Invoke-AzRest, Function:\Invoke-BlSim

# ======================================================================================================================
# Build context, hash, secrets
# ======================================================================================================================
$ctxDir = Join-Path $tmp 'ctx'
$ctx = New-OpsRunnerBuildContext -Destination $ctxDir
$rel = { param($p) Test-Path (Join-Path $ctxDir $p) }
Assert 'staged context has the Dockerfile, the ops_runner package, the schema files and the grants template' ((& $rel 'Dockerfile') -and (& $rel 'ops_runner/modes.py') -and (& $rel 'payload/schema/001_schemas.sql') -and (& $rel 'payload/schema/012_defaults.sql') -and (& $rel 'payload/grants/grants.template.sql'))
Assert 'staged schema holds the 12 numbered files and no templates folder (the template is under payload/grants)' (((Get-ChildItem (Join-Path $ctxDir 'payload/schema') -File | Where-Object Name -match '^\d{3}_').Count -eq 12) -and -not (& $rel 'payload/schema/templates'))
Assert 'staged tfdemo_common and its lock file for the hash-pinned install' ((& $rel 'payload/common/tfdemo_common/sqlscript.py') -and (& $rel 'payload/common/requirements.lock'))
Assert 'no tests, caches, virtual environments or secret-like files were staged' (-not (Get-ChildItem $ctxDir -Recurse -Force | Where-Object { $_.FullName -match '[\\/](tests|__pycache__|\.venv|\.pytest_cache)([\\/]|$)' -or $_.Name -match '^\.env|\.(pem|key|pfx|pyc)$' }))
Assert 'optional payload parts are recorded as absent when they do not exist yet (seed, dataset, generator)' (((Get-Content (Join-Path $ctxDir 'payload/PAYLOAD.json') -Raw | ConvertFrom-Json).schema -eq $true) -and ($ctx.Present.common -eq $true))
$ctx2 = New-OpsRunnerBuildContext -Destination (Join-Path $tmp 'ctx2')
$icm = Get-Content (Join-Path $demoRoot 'data/generator/image-context.json') -Raw | ConvertFrom-Json
$genStaged = @(Get-ChildItem (Join-Path $ctxDir 'payload/generator') -Recurse -File -Force | ForEach-Object { [IO.Path]::GetRelativePath((Join-Path $ctxDir 'payload/generator'), $_.FullName).Replace('\', '/') })
Assert 'generator staged from image-context.json: package, fonts and the production lock are in the context' (((& $rel 'payload/generator/requirements.lock') -and (& $rel 'payload/generator/tfdemo_dataset/seedtables.py') -and (& $rel 'payload/generator/fonts/DejaVuSans.ttf')) -and ($ctx.Present.generator -eq $true))
Assert 'generator staged from image-context.json: nothing its exclude list names (tests, tools, dev and .in locks, pytest.ini, README, .gitignore, caches) reaches the image' (@($genStaged | Where-Object { $p = $_; @($icm.exclude | Where-Object { $p -like $_ }).Count -gt 0 }).Count -eq 0 -and ($genStaged -notcontains 'requirements-dev.lock') -and ($genStaged -notcontains 'README.md'))
Assert 'generator staged from image-context.json: every include path exists in the context' (@($icm.include | Where-Object { -not (& $rel ('payload/generator/' + ([string]$_).TrimEnd('/'))) }).Count -eq 0)
Assert 'the seed payload is staged without tests or caches and PAYLOAD.json marks it present' (($ctx.Present.seed -eq $true) -and (& $rel 'payload/seed/tfdemo_seed/__init__.py') -and -not (Get-ChildItem (Join-Path $ctxDir 'payload/seed') -Recurse -Force | Where-Object { $_.FullName -match '[\\/](tests|__pycache__)([\\/]|$)|\.pyc$' }) -and ((Get-Content (Join-Path $ctxDir 'payload/PAYLOAD.json') -Raw | ConvertFrom-Json).seed -eq $true))
$noLock = Join-Path $tmp 'demo-nolock'
foreach ($d in 'data/schema', 'src/common') { New-Item -ItemType Directory -Force -Path (Join-Path $noLock $d) | Out-Null }
Set-Content (Join-Path $noLock 'data/schema/001_x.sql') 'SELECT 1'; Set-Content (Join-Path $noLock 'src/common/a.py') 'x = 1'
New-Item -ItemType Directory -Force -Path (Join-Path $noLock 'scripts/hooks') | Out-Null; Copy-Item (Join-Path $hooksRoot 'ops-runner') (Join-Path $noLock 'scripts/hooks/ops-runner') -Recurse
$keepRoot = $script:DemoRoot; $script:DemoRoot = $noLock
$noLockErr = Throws { New-OpsRunnerBuildContext -Destination (Join-Path $tmp 'ctx-nolock') }
$script:DemoRoot = $keepRoot
Assert 'staging refuses a tree without the generator lock (the Dockerfile installs it), naming the file' ($noLockErr -match 'requirements\.lock')
$dockerText = Get-Content (Join-Path $hooksRoot 'ops-runner/Dockerfile') -Raw
Assert 'the Dockerfile installs the generator lock with hashes, before the payload copy, and never the dev lock' (($dockerText -match 'pip install --no-cache-dir --require-hashes -r /tmp/generator\.lock') -and ($dockerText.IndexOf('/tmp/generator.lock') -lt $dockerText.IndexOf('COPY payload /payload')) -and ($dockerText -notmatch 'requirements-dev'))
$postdeployText = Get-Content (Join-Path $hooksRoot 'postdeploy.ps1') -Raw
Assert 'postdeploy seeds through Invoke-SeedDemo (the real seed mode, run-date check, record) and no longer calls the runner directly' (($postdeployText -match 'Invoke-SeedDemo -Environment \$envName') -and ($postdeployText -match "seed/lib/SeedCommon\.ps1") -and ($postdeployText -notmatch "Invoke-OpsRunner -Mode 'seed'"))
$pdErrors = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $hooksRoot 'postdeploy.ps1'), [ref]$null, [ref]$pdErrors)
Assert 'postdeploy.ps1 parses' ($pdErrors.Count -eq 0)
. (Join-Path $demoRoot 'scripts/seed/lib/SeedCommon.ps1')
Assert 'the seed operator functions postdeploy calls are defined (Invoke-SeedDemo, Resolve-SeedRunDate)' ((Get-Command Invoke-SeedDemo -ErrorAction SilentlyContinue) -and (Get-Command Resolve-SeedRunDate -ErrorAction SilentlyContinue))
Assert 'the content hash is stable across two stagings' ($ctx.Hash -eq $ctx2.Hash -and $ctx.Hash -match '^[0-9a-f]{64}$')
$crlf = Join-Path $tmp 'crlf'; Copy-Item $ctxDir $crlf -Recurse
Get-ChildItem $crlf -Recurse -Filter *.py | ForEach-Object { [IO.File]::WriteAllText($_.FullName, ([IO.File]::ReadAllText($_.FullName).Replace("`r`n", "`n").Replace("`n", "`r`n"))) }
Assert 'the content hash ignores line-ending differences of text files' ((Get-TreeHash -Root $crlf) -eq $ctx.Hash)
Add-Content -Path (Join-Path $crlf 'ops_runner/__init__.py') -Value '# changed'
Assert 'the content hash changes when content changes' ((Get-TreeHash -Root $crlf) -ne $ctx.Hash)
$leak = Join-Path $tmp 'leak'; New-Item -ItemType Directory -Force $leak | Out-Null
Set-Content (Join-Path $leak 'a.py') 'KEY = "-----BEGIN PRIVATE KEY-----"'
Assert 'a private key in the staged tree is refused' ($null -ne (Throws { Assert-NoSecretsInTree -Root $leak }))
Remove-Item (Join-Path $leak 'a.py'); Set-Content (Join-Path $leak '.env') 'X=1'
Assert 'a .env file in the staged tree is refused' ($null -ne (Throws { Assert-NoSecretsInTree -Root $leak }))
Assert 'the real staged tree passes the secret scan' ($null -eq (Throws { Assert-NoSecretsInTree -Root $ctxDir }))
Assert 'DEV-065: postprovision no longer imports ClamAV: Import-ClamAvImage is gone from the registry-image library and no az acr import / docker.io / :stable remains in postprovision or OpsRunnerImage' ((-not (Get-Command Import-ClamAvImage -ErrorAction SilentlyContinue)) -and ((Get-Content (Join-Path $hooksRoot 'lib/OpsRunnerImage.ps1') -Raw) -notmatch "'import'|docker\.io|:stable") -and ((Get-Content (Join-Path $hooksRoot 'postprovision.ps1') -Raw) -notmatch "'import'|az acr import|docker\.io/clamav|CLAMAV_SOURCE_IMAGE|Set-AzdEnvValue -Name 'CLAMAV_IMAGE_DIGEST'"))
$clamPin = Get-DemoClamAvPin
$savedInvokeAz = ${function:Invoke-Az}
$script:clamAzCalls = @()
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin)
    $script:clamAzCalls += , @($ArgList)
    if ($ArgList[0] -eq 'acr' -and $ArgList[1] -eq 'repository' -and $ArgList[2] -eq 'show') { if ($script:clamHave) { return $script:clamHave } return (Fail 3 'ERROR: manifest unknown') }
    throw "unexpected az call: $($ArgList -join ' ')" }
$script:clamHave = $clamPin.digest
$clamOk = Assert-DemoClamAvPinned -AcrName 'acrx'
Assert 'DEV-065: Assert-DemoClamAvPinned returns the pinned digest, reads by <repository>@<digest> and makes exactly one read-only az acr repository show call' (($clamOk.digest -eq $clamPin.digest) -and ($script:clamAzCalls.Count -eq 1) -and ($script:clamAzCalls[0] -contains "$($clamPin.repository)@$($clamPin.digest)") -and (@($script:clamAzCalls | Where-Object { $_ -contains 'import' }).Count -eq 0))
$script:clamHave = $null
Assert 'DEV-065: an absent pinned digest stops postprovision with a message naming preprovision, and still imports nothing' (((Throws { Assert-DemoClamAvPinned -AcrName 'acrx' }) -match 'preprovision') -and (@($script:clamAzCalls | Where-Object { $_ -contains 'import' }).Count -eq 0))
$script:clamHave = 'sha256:' + ('f' * 64)
Assert 'DEV-065: a different digest under the pinned reference is not accepted' ($null -ne (Throws { Assert-DemoClamAvPinned -AcrName 'acrx' }))
if ($savedInvokeAz) { ${function:Invoke-Az} = $savedInvokeAz } else { Remove-Item Function:\Invoke-Az -ErrorAction SilentlyContinue }
Assert 'DEV-065: the pin is a plain sha256 digest of docker.io clamav/clamav (the single source of Bicep and the hook)' (($clamPin.digest -cmatch '^sha256:[0-9a-f]{64}$') -and ($clamPin.repository -eq 'clamav/clamav') -and ($clamPin.sourceRegistry -eq 'docker.io') -and ($null -ne (Throws { Get-DemoClamAvPin -Path (Join-Path $tmp 'absent-pin.json') })))

# ======================================================================================================================
# Teardown
# ======================================================================================================================
Assert 'blocker classification' (((Get-GroupDeleteBlocker -ErrorText 'InUseSubnetCannotBeDeleted: Subnet snet-cae is in use') -eq 'subnet') -and ((Get-GroupDeleteBlocker -ErrorText 'serviceAssociationLink exists') -eq 'subnet') -and ((Get-GroupDeleteBlocker -ErrorText 'linkedDomains still reference') -eq 'acs') -and ((Get-GroupDeleteBlocker -ErrorText 'MFA required') -eq 'other'))
$p = Get-DemoNamePatterns -Environment 'tdev'
Assert 'name prefixes of the demo (and the probe on request)' (($p.apim -contains 'apim-cs22demo-tdev-') -and ($p.keyVault -contains 'kvcs22demotdev') -and ((Get-DemoNamePatterns -Environment 'tdev' -IncludeProbe).apim -contains 'apim-cs22p-'))
$snap = New-TeardownSnapshot -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Resources @(@{ type = 'Microsoft.Web/sites'; name = 'func-x' }, @{ type = 'Microsoft.App/managedEnvironments'; name = 'cae-x' }, @{ type = 'Microsoft.ApiManagement/service'; name = 'apim-cs22demo-tdev-abc12' }) -InfraGroup 'rg-cs22demo-tdev-sdc-cae' -Principals @{ 'id-workflow' = 'p1' }
Assert 'snapshot holds names, types and principal IDs only' (($snap.resources.Count -eq 3) -and ($snap.principals['id-workflow'] -eq 'p1') -and (($snap | ConvertTo-Json -Depth 5) -notmatch 'password|secret|token'))
$snapH = @{ resources = @($snap.resources | ForEach-Object { @{ type = $_.type; name = $_.name } }) }

# soft-delete purge selects only the demo's own items
$script:purged = @()
function Get-SoftDeletedItems { return @{ apim = @(@{ name = 'apim-cs22demo-tdev-abc12'; location = 'swedencentral' }, @{ name = 'apim-other-team'; location = 'swedencentral' }); keyVault = @(@{ name = 'kv-cs22demo-tdev-abc12'; location = 'swedencentral' }, @{ name = 'kv-someone-else'; location = 'swedencentral' })
        cognitive = @(@{ name = 'aif-cs22demo-tdev-abc12'; resourceGroup = 'rg-cs22demo-tdev-sdc'; location = 'swedencentral' }, @{ name = 'aif-foreign'; resourceGroup = 'rg-x'; location = 'swedencentral' }); logAnalytics = @(@{ name = 'log-cs22demo-tdev-abc12' }); errors = @() } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) $script:purged += , @($ArgList); return $null }
$rows = Invoke-SoftDeletePurge -Environment 'tdev' -Snapshot $snapH
Assert 'purge: APIM, Key Vault and Cognitive Services of the demo only; foreign items are never touched' ((@($script:purged).Count -eq 3) -and (($script:purged | ForEach-Object { $_ -join ' ' }) -join '|' -match 'apim deletedservice purge --service-name apim-cs22demo-tdev-abc12 --location swedencentral') -and (($script:purged | ForEach-Object { $_ -join ' ' }) -join '|' -match 'keyvault purge --name kv-cs22demo-tdev-abc12') -and (($script:purged | ForEach-Object { $_ -join ' ' }) -join '|' -match 'cognitiveservices account purge --name aif-cs22demo-tdev-abc12 --resource-group rg-cs22demo-tdev-sdc') -and -not (($script:purged | ForEach-Object { $_ -join ' ' }) -join '|' -match 'other-team|someone-else|foreign'))
Assert 'Log Analytics is reported as soft-deleted (unique suffix), not purged' (@($rows | Where-Object { $_.item -eq 'log-analytics' -and $_.status -match 'not purged' }).Count -eq 1)
Remove-Item Function:\Get-SoftDeletedItems, Function:\Invoke-Az

# DEV-062: the Foundry account name carries a per-estate salt (aif-cs22demo-<env>-<salt>): the prefix, the exact names (snapshot, FOUNDRY_ACCOUNT_NAME) and the tag azd-env-name discover it
$sx = @{ name = 'aif-cs22demo-tdev-k3x9qz'; tags = @{ 'azd-env-name' = 'tdev' } }
Assert 'DEV-062: a salted account name matches by the environment prefix' (Test-FoundryAccountMatch -Item @{ name = 'aif-cs22demo-tdev-k3x9qz' } -Environment 'tdev')
Assert 'DEV-062: a name that is not derivable is found by an exact name (snapshot or FOUNDRY_ACCOUNT_NAME) or by the tag azd-env-name with a demo name' ((Test-FoundryAccountMatch -Item @{ name = 'aif-lost' } -Environment 'tdev' -Exact @('aif-lost')) -and (Test-FoundryAccountMatch -Item @{ name = 'aif-cs22demo-old-abc123'; tags = [pscustomobject]@{ 'azd-env-name' = 'tdev' } } -Environment 'tdev'))
Assert 'DEV-062: a foreign account, another environment (prefix or tag) and a tagged non-demo account are never matched' (-not (Test-FoundryAccountMatch -Item @{ name = 'aif-foreign' } -Environment 'tdev') -and -not (Test-FoundryAccountMatch -Item @{ name = 'aif-cs22demo-tdevx-abc123' } -Environment 'tdev') -and -not (Test-FoundryAccountMatch -Item @{ name = 'aif-cs22demo-other-abc123'; tags = @{ 'azd-env-name' = 'other' } } -Environment 'tdev') -and -not (Test-FoundryAccountMatch -Item @{ name = 'aif-foreign'; tags = @{ 'azd-env-name' = 'tdev' } } -Environment 'tdev'))
$env:FOUNDRY_ACCOUNT_NAME = 'aif-exact-from-env'
Assert 'DEV-062: the exact names are the snapshot, its foundryAccountName and FOUNDRY_ACCOUNT_NAME' ((@(Get-FoundryAccountExactNames @{ foundryAccountName = 'aif-snap'; resources = @(@{ type = 'Microsoft.CognitiveServices/accounts'; name = 'aif-res' }) }) -join ',') -eq 'aif-res,aif-snap,aif-exact-from-env')
Remove-Item Env:\FOUNDRY_ACCOUNT_NAME
$snapF = New-TeardownSnapshot -Environment 'tdev' -ResourceGroup 'rg' -Resources @() -FoundryAccountName 'aif-cs22demo-tdev-k3x9qz'
Assert 'DEV-062: predown records the salted account name in the teardown snapshot' ($snapF.foundryAccountName -eq 'aif-cs22demo-tdev-k3x9qz')
$script:purged = @()
function Get-SoftDeletedItems { return @{ apim = @(); keyVault = @(); logAnalytics = @(); errors = @()
        cognitive = @(@{ name = 'aif-cs22demo-tdev-k3x9qz'; resourceGroup = 'rg-cs22demo-tdev-sdc'; location = 'swedencentral' }, @{ name = 'aif-cs22demo-gone-zzz999'; resourceGroup = 'rg-y'; location = 'swedencentral'; tags = @{ 'azd-env-name' = 'tdev' } }, @{ name = 'aif-cs22demo-tdevx-q'; resourceGroup = 'rg-z'; location = 'swedencentral' }) } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) $script:purged += , @($ArgList); return $null }
$null = Invoke-SoftDeletePurge -Environment 'tdev' -Snapshot @{ resources = @() }
$pj = ($script:purged | ForEach-Object { $_ -join ' ' }) -join '|'
Assert 'DEV-062: the purge removes the salted account and the tag-discovered one, never another environment''s' ((@($script:purged).Count -eq 2) -and ($pj -match 'account purge --name aif-cs22demo-tdev-k3x9qz') -and ($pj -match 'account purge --name aif-cs22demo-gone-zzz999') -and ($pj -notmatch 'tdevx'))
Remove-Item Function:\Get-SoftDeletedItems, Function:\Invoke-Az
$pd = Get-Content (Join-Path $hooksRoot 'postdown.ps1') -Raw
Assert 'DEV-062: postdown clears FOUNDRY_NAME_SALT after the group is gone (the next estate gets a new account name), after the verification inputs are final' (($pd -match "@\('FOUNDRY_NAME_SALT', ''\)") -and ($pd.IndexOf("@('FOUNDRY_NAME_SALT', '')") -gt $pd.IndexOf('Remove-GroupWithRetry')))
Assert 'DEV-071: postdown restores DEMO_WARM to its default (false) after the group is gone: the demo-window setting never leaks into the next estate' (($pd -match "@\('DEMO_WARM', 'false'\)") -and ($pd.IndexOf("@('DEMO_WARM', 'false')") -gt $pd.IndexOf('Remove-GroupWithRetry')))
$pdn = Get-Content (Join-Path $hooksRoot 'predown.ps1') -Raw
Assert 'DEV-062: predown passes FOUNDRY_ACCOUNT_NAME to the snapshot' ($pdn -match "-FoundryAccountName \(Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME'")

# DEV-005: classical TLS key-exchange groups, for the operator-side Python child process only
Assert 'DEV-005: the default groups are X25519:P-256; off, default, none and 0 leave OpenSSL alone; a malformed value is refused' (((Get-TfTlsGroups -Environment @{}) -eq 'X25519:P-256') -and ((Get-TfTlsGroups -Environment @{ TF_TLS_GROUPS = 'P-256' }) -eq 'P-256') -and ((@('off', 'OFF', 'default', 'none', '0') | Where-Object { (Get-TfTlsGroups -Environment @{ TF_TLS_GROUPS = $_ }) -ne '' } | Measure-Object).Count -eq 0) -and ($null -ne (Throws { Get-TfTlsGroups -Environment @{ TF_TLS_GROUPS = "P-256`n[x]" } })))
$tlsEnv = Get-TfTlsEnvironment -Environment @{}
Assert 'DEV-005: the environment of the Python child is OPENSSL_CONF (the repo-shipped config), TF_TLS_GROUPS and a marker' (($tlsEnv['TF_TLS_GROUPS'] -eq 'X25519:P-256') -and (Test-Path -LiteralPath $tlsEnv['OPENSSL_CONF']) -and ($tlsEnv['OPENSSL_CONF'] -match 'agents[\\/]openssl-groups\.cnf$') -and ($tlsEnv['TF_TLS_APPLIED'] -eq '1'))
Assert 'DEV-005: nothing is set when the groups are off, inside Azure (container jobs, Functions) or when the operator has an OPENSSL_CONF of their own' (((Get-TfTlsEnvironment -Environment @{ TF_TLS_GROUPS = 'off' }).Count -eq 0) -and ((Get-TfTlsEnvironment -Environment @{ CONTAINER_APP_JOB_NAME = 'j' }).Count -eq 0) -and ((Get-TfTlsEnvironment -Environment @{ FUNCTIONS_WORKER_RUNTIME = 'python' }).Count -eq 0) -and ((Get-TfTlsEnvironment -Environment @{ OPENSSL_CONF = 'C:\mine\openssl.cnf' }).Count -eq 0))
$before = @{ o = $env:OPENSSL_CONF; g = $env:TF_TLS_GROUPS; a = $env:TF_TLS_APPLIED }
$st = Set-TfTlsEnvironment
$during = @{ o = $env:OPENSSL_CONF; g = $env:TF_TLS_GROUPS }
$pyOut = & python -c "import os;print(os.environ.get('TF_TLS_GROUPS'), os.path.basename(os.environ.get('OPENSSL_CONF','')))" 2>$null
Restore-TfTlsEnvironment -State $st
Assert 'DEV-005: Set-TfTlsEnvironment sets the variables for the child process and Restore-TfTlsEnvironment puts the previous ones back' (($during.g -eq 'X25519:P-256') -and ($during.o -match 'openssl-groups\.cnf$') -and ($pyOut -eq 'X25519:P-256 openssl-groups.cnf') -and ($env:OPENSSL_CONF -eq $before.o) -and ($env:TF_TLS_GROUPS -eq $before.g) -and ($env:TF_TLS_APPLIED -eq $before.a)) "during=$($during.g)|$($during.o) py=$pyOut after=$($env:OPENSSL_CONF)|$($env:TF_TLS_GROUPS)|$($env:TF_TLS_APPLIED) before=$($before.o)|$($before.g)|$($before.a)"
$cnfText = Get-Content (Join-Path $demoRoot 'scripts/agents/openssl-groups.cnf') -Raw
Assert 'DEV-005: the shipped OpenSSL config restricts only the groups (system_default Groups = $ENV::TF_TLS_GROUPS) and never touches certificate verification' (($cnfText -match 'Groups = \$ENV::TF_TLS_GROUPS') -and ($cnfText -notmatch '(?i)verify|CipherString|MinProtocol'))
Assert 'DEV-005: Deploy-Agents, the skeleton Foundry tool and the smoke runner set the TLS environment around the Python child and restore it' (((Get-Content (Join-Path $demoRoot 'scripts/agents/Deploy-Agents.ps1') -Raw) -match 'Set-TfTlsEnvironment[\s\S]*Restore-TfTlsEnvironment') -and ((Get-Content (Join-Path $demoRoot 'scripts/skeleton/lib/SkeletonClient.ps1') -Raw) -match 'Set-TfTlsEnvironment[\s\S]*Restore-TfTlsEnvironment') -and ((Get-Content (Join-Path $demoRoot 'scripts/smoke/Run-Scenarios.ps1') -Raw) -match 'Set-TfTlsEnvironment[\s\S]*Restore-TfTlsEnvironment'))

# group delete retry
$script:g = @{ exists = $true; deletes = 0; failFirst = $true; calls = [System.Collections.Generic.List[string]]::new(); disappearAfter = 2; state = 'Succeeded' }
function Get-DemoResourceGroupExists { param($Name) return $script:g.exists }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $g = $script:g; $g.calls.Add("$Method $IdPath")
    if ($Method -eq 'GET') { return [pscustomobject]@{ properties = [pscustomobject]@{ provisioningState = $g.state } } }
    if ($Method -eq 'DELETE' -and $IdPath -match '/resourcegroups/[^/]+$') { $g.deletes++; if ($g.failFirst -and $g.deletes -eq 1) { return (Fail 409 'InUseSubnetCannotBeDeleted: Subnet snet-func is in use') } if ($g.deletes -ge $g.disappearAfter) { $g.exists = $false } return $null }
    if ($Method -eq 'DELETE') { return $null }
    if ($Method -eq 'PATCH') { return $null }
    throw "unexpected $Method $IdPath" }
$res = Remove-GroupWithRetry -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot $snapH -WindowMinutes 2 -IntervalSeconds 0
Assert 'a lingering delegated subnet: the Function app and the Container Apps environment are deleted explicitly, then the group delete is retried until it is gone' (($res.Status -eq 'deleted') -and ($res.Attempts -eq 2) -and (@($script:g.calls | Where-Object { $_ -match 'DELETE .*/Microsoft.Web/sites/func-x' }).Count -eq 1) -and (@($script:g.calls | Where-Object { $_ -match 'DELETE .*/Microsoft.App/managedEnvironments/cae-x' }).Count -eq 1))
$script:g = @{ exists = $false; deletes = 0; failFirst = $false; calls = [System.Collections.Generic.List[string]]::new(); disappearAfter = 1; state = 'Succeeded' }
Assert 'an absent group is reported as absent without any delete' ((Remove-GroupWithRetry -ResourceGroup 'rg-x' -Snapshot $snapH -WindowMinutes 1 -IntervalSeconds 0).Status -eq 'absent' -and $script:g.deletes -eq 0)
$script:g = @{ exists = $true; deletes = 0; failFirst = $false; calls = [System.Collections.Generic.List[string]]::new(); disappearAfter = 99999; state = 'Succeeded' }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text) return @([pscustomobject]@{ type = 'Microsoft.Network/virtualNetworks'; name = 'vnet-x' }) }
$res = Remove-GroupWithRetry -ResourceGroup 'rg-x' -Snapshot $snapH -WindowMinutes 0 -IntervalSeconds 0
Assert 'a group that cannot be deleted times out and names the holder' (($res.Status -eq 'timeout') -and ($res.Holders -contains 'Microsoft.Network/virtualNetworks/vnet-x'))
Assert 'the retry window defaults to 45 minutes and 60 s (cost-and-teardown item 10)' ((Get-Content (Join-Path $hooksRoot 'lib/Teardown.ps1') -Raw) -match '\$WindowMinutes = 45' -and (Get-Content (Join-Path $hooksRoot 'lib/Teardown.ps1') -Raw) -match '\$IntervalSeconds = 60')
Assert 'no explicit private DNS zone delete exists in the teardown code (D25)' ((Get-Content (Join-Path $hooksRoot 'lib/Teardown.ps1') -Raw) -notmatch '(?i)privateDnsZones/[^"]*"?\s*-ApiVersion[^\n]*DELETE|DELETE[^\n]*privateDnsZones')
Remove-Item Function:\Invoke-Az, Function:\Invoke-Arm, Function:\Get-DemoResourceGroupExists

# DEV-092: the resource-group budget survives the group delete (12c: GET by id 200 with the group gone): it is recorded by predown, deleted by id by postdown, and looked for by id by verify-teardown
$bid = "/subscriptions/$sub/resourceGroups/rg-cs22demo-tdev-sdc/providers/Microsoft.Consumption/budgets/budget-cs22demo-tdev"
Assert 'DEV-092: the budget id is the resource-group-scope id of budget-cs22demo-<env>; Test-DemoBudgetId accepts exactly that name (subscription or group scope) and nothing else (another environment, a prefix, a foreign budget, an empty id)' (((Get-DemoBudgetId -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc') -eq $bid) -and (Test-DemoBudgetId -Id $bid -Environment 'tdev') -and (Test-DemoBudgetId -Id "/subscriptions/$sub/providers/Microsoft.Consumption/budgets/budget-cs22demo-tdev" -Environment 'tdev') -and -not (Test-DemoBudgetId -Id $bid -Environment 'tdevx') -and -not (Test-DemoBudgetId -Id ($bid + '-old') -Environment 'tdev') -and -not (Test-DemoBudgetId -Id "/subscriptions/$sub/resourceGroups/rg/providers/Microsoft.Consumption/budgets/team-budget" -Environment 'tdev') -and -not (Test-DemoBudgetId -Id '' -Environment 'tdev'))
$snapB = New-TeardownSnapshot -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Resources @() -BudgetIds @($bid)
Assert 'DEV-092: predown records the budget id(s) in the teardown snapshot (ids only, schema unchanged for the other keys)' ((@($snapB.budgetIds).Count -eq 1) -and ($snapB.budgetIds[0] -eq $bid) -and (@((New-TeardownSnapshot -Environment 'tdev' -ResourceGroup 'rg' -Resources @()).budgetIds).Count -eq 0))
$script:bw = @{ store = @{}; calls = [System.Collections.Generic.List[string]]::new(); listFails = $false; deleteFails = 0 }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $w = $script:bw; $w.calls.Add("$Method $IdPath $ApiVersion")
    if ($Method -eq 'GET' -and $IdPath -match '/budgets$') { if ($w.listFails) { return (Fail 404 'ResourceGroupNotFound') }; $scope = $IdPath -replace '/providers/Microsoft\.Consumption/budgets$', ''; return [pscustomobject]@{ value = @($w.store.Keys | Where-Object { $_.StartsWith("$scope/providers/", [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { [pscustomobject]@{ id = $_; name = $_.Split('/')[-1] } }) } }
    if ($Method -eq 'GET') { if ($w.store.ContainsKey($IdPath)) { return [pscustomobject]@{ id = $IdPath } } return (Fail 404 'NotFound') }
    if ($Method -eq 'DELETE') { if ($w.deleteFails -gt 0) { return (Fail 403 'AuthorizationFailed') }; $w.store.Remove($IdPath); return $null }
    throw "unexpected $Method $IdPath" }
$script:bw.store[$bid] = @{ amount = 300 }; $script:bw.store["/subscriptions/$sub/resourceGroups/rg-other/providers/Microsoft.Consumption/budgets/team-budget"] = @{ amount = 5 }; $script:bw.store["/subscriptions/$sub/resourceGroups/rg-cs22demo-tdevx-sdc/providers/Microsoft.Consumption/budgets/budget-cs22demo-tdevx"] = @{ amount = 5 }
$left1 = Get-DemoBudgetsLeft -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot $null
Assert 'DEV-092: Get-DemoBudgetsLeft finds the budget BY ID (the group is gone: the id still answers) and ignores a foreign budget and another environment''s' (($left1.ok -eq $true) -and (@($left1.items).Count -eq 1) -and ($left1.items[0].id -eq $bid))
$rowsB = Remove-DemoBudgets -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot $null
Assert 'DEV-092: Remove-DemoBudgets deletes the budget by its id (api-version 2023-05-01) and touches no other budget' ((@($rowsB).Count -ge 1) -and (@($rowsB | Where-Object { $_.status -eq 'deleted' -and $_.id -eq $bid }).Count -eq 1) -and (-not $script:bw.store.ContainsKey($bid)) -and ($script:bw.store.Count -eq 2) -and (@($script:bw.calls | Where-Object { $_ -like "DELETE $bid 2023-05-01" }).Count -eq 1) -and (@($script:bw.calls | Where-Object { $_ -like 'DELETE *' }).Count -eq 1))
$script:bw.calls.Clear()
$rowsB2 = Remove-DemoBudgets -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot $null
Assert 'DEV-092: a second run is idempotent: the budget is absent (404), no DELETE is sent' ((@($rowsB2 | Where-Object { $_.status -eq 'absent' }).Count -ge 1) -and (@($rowsB2 | Where-Object { $_.status -ne 'absent' }).Count -eq 0) -and (@($script:bw.calls | Where-Object { $_ -like 'DELETE *' }).Count -eq 0))
$script:bw.store[$bid] = @{ amount = 300 }; $script:bw.deleteFails = 1
$rowsB3 = Remove-DemoBudgets -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot $null
Assert 'DEV-092: a delete that fails (403) is reported as failed with the status, never as deleted; the budget is then still found by the verification' ((@($rowsB3 | Where-Object { $_.status -like 'failed: HTTP 403*' }).Count -eq 1) -and ((Get-DemoBudgetsLeft -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot $null).items.Count -eq 1))
$script:bw.deleteFails = 0; $script:bw.store.Remove($bid); $script:bw.listFails = $true
$recId = "/subscriptions/$sub/providers/Microsoft.Consumption/budgets/budget-cs22demo-tdev"; $script:bw.store[$recId] = @{ amount = 300 }
$rowsB4 = Remove-DemoBudgets -Environment 'tdev' -ResourceGroup 'rg-cs22demo-tdev-sdc' -Snapshot @{ budgetIds = @($recId, "/subscriptions/$sub/resourceGroups/rg-x/providers/Microsoft.Consumption/budgets/not-ours") }
Assert 'DEV-092: a recorded id of the snapshot is deleted even when the listing fails (the group is gone); a recorded id that is not this estate''s budget is NEVER touched' ((@($rowsB4 | Where-Object { $_.id -eq $recId -and $_.status -eq 'deleted' }).Count -eq 1) -and (@($script:bw.calls | Where-Object { $_ -like '*not-ours*' }).Count -eq 0))
$ppd = Get-Content (Join-Path $hooksRoot 'postdown.ps1') -Raw
Assert 'DEV-092: postdown deletes the budget by id BEFORE the group step (it must go even when the group delete times out) and prints it in the plan; verify-teardown has the budget row' (($ppd -match 'Remove-DemoBudgets -Environment') -and ($ppd.IndexOf('Remove-DemoBudgets') -lt $ppd.IndexOf('Remove-GroupWithRetry')) -and ($ppd -match 'delete the resource-group budget') -and ((Get-Content (Join-Path $hooksRoot 'lib/TeardownChecks.ps1') -Raw) -match "'budget-absent'"))
Remove-Item Function:\Invoke-Arm

# ======================================================================================================================
# verify-teardown (twelve items)
# ======================================================================================================================
$script:world = @{ soft = @{ apim = @(); keyVault = @(); cognitive = @(); logAnalytics = @(); errors = @() }; resources = @(); roles = @(); groups = @(); residue = @(); probe = $false; dpapi = $false; agentIds = @{ items = @(); errors = @() }; budgets = @{ ok = $true; error = ''; items = @() } }
function Get-SoftDeletedItems { return $script:world.soft }
function Get-DemoBudgetsLeft { param($Environment, $ResourceGroup, $Snapshot) $script:budgetCall = @{ env = $Environment; rg = $ResourceGroup }; return $script:world.budgets }
function Get-SubscriptionResources { return @{ ok = $true; error = ''; items = $script:world.resources } }
function Get-EntraResidue { param($Environment) return $script:world.residue }
function Get-FoundryAgentIdentityObjects { param($Environment, $AccountNames) $script:agentIdCall = @{ env = $Environment; accounts = @($AccountNames) }; return $script:world.agentIds }
function Get-DemoResourceGroupExists { param($Name) return ($script:world.groups -contains $Name) }
function Read-TeardownSnapshot { param($Environment) return @{ principals = @{ 'id-workflow' = 'pid-1' } } }
function Get-DemoSecretDir { param($Environment) return (Join-Path $tmp ($(if ($script:world.dpapi) { 'exists' } else { 'absent' }))) }
New-Item -ItemType Directory -Force (Join-Path $tmp 'exists') | Out-Null
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text) if ($ArgList[0] -eq 'role') { return $script:world.roles } if ($ArgList[0] -eq 'group') { return @() } return $null }
$clean = Invoke-TeardownVerification -Environment 'tdev' -Expect Gone
Assert 'DEV-035: the Foundry Agent ID check passes when nothing is left and reads the account names of the snapshot' ((($clean.rows | Where-Object id -eq 'foundry-agent-identities').status -eq 'pass') -and ($script:agentIdCall.env -eq 'tdev') -and (@($clean.adminSteps).Count -eq 0) -and (@($clean.agentIdentityResidue).Count -eq 0))
Assert 'clean teardown: every check passes and the report is ok' ($clean.ok -and $clean.summary.fail -eq 0 -and (@($clean.rows | Where-Object { $_.item -in '1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '11', '12' } | ForEach-Object { $_.item } | Select-Object -Unique).Count -eq 12))
Assert 'DEV-092: a clean teardown passes the budget row too (item 9, looked up for this environment and its resource group)' ((($clean.rows | Where-Object id -eq 'budget-absent').status -eq 'pass') -and ($script:budgetCall.env -eq 'tdev') -and ($script:budgetCall.rg -eq 'rg-cs22demo-tdev-sdc'))
$script:world.budgets = @{ ok = $true; error = ''; items = @(@{ id = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/rg-cs22demo-tdev-sdc/providers/Microsoft.Consumption/budgets/budget-cs22demo-tdev"; name = 'budget-cs22demo-tdev' }) }
$script:world.soft.apim = @(@{ name = 'apim-cs22demo-tdev-abc12'; location = 'x' }); $script:world.soft.keyVault = @(@{ name = 'kv-cs22demo-tdev-abc12'; location = 'x' }); $script:world.soft.cognitive = @(@{ name = 'aif-cs22demo-tdev-abc12'; resourceGroup = 'r'; location = 'x' }); $script:world.soft.logAnalytics = @(@{ name = 'log-cs22demo-tdev-abc12' })
$script:world.groups = @('rg-cs22demo-tdev-sdc', 'rg-cs22demo-tdev-sdc-cae', 'rg-cs22probe-sdc')
$script:world.resources = @(@{ name = 'vnet-cs22demo-tdev'; type = 'Microsoft.Network/virtualNetworks'; rg = 'rg-cs22demo-tdev-sdc' }, @{ name = 'pe-sql-tdev'; type = 'Microsoft.Network/privateEndpoints'; rg = 'rg-cs22demo-tdev-sdc' }, @{ name = 'privatelink.database.windows.net'; type = 'Microsoft.Network/privateDnsZones'; rg = 'rg-cs22demo-tdev-sdc' },
    @{ name = 'nsg-cae-tdev'; type = 'Microsoft.Network/networkSecurityGroups'; rg = 'rg-cs22demo-tdev-sdc' }, @{ name = 'stcs22demotdevabc12'; type = 'Microsoft.Storage/storageAccounts'; rg = 'rg-cs22demo-tdev-sdc' }, @{ name = 'acs-cs22demo-tdev-abc12'; type = 'Microsoft.Communication/communicationServices'; rg = 'rg-cs22demo-tdev-sdc' }, @{ name = 'foreign'; type = 'Microsoft.Storage/storageAccounts'; rg = 'rg-other' })
$script:world.roles = @(@{ id = 'ra1'; scope = '/subscriptions/x/resourceGroups/rg-cs22demo-tdev-sdc/providers/x'; principalId = 'other' }, @{ id = 'ra2'; scope = '/subscriptions/x'; principalId = 'pid-1' })
$script:world.residue = @(@{ where = 'deletedItems'; kind = 'application'; id = 'a1'; displayName = 'x' }); $script:world.dpapi = $true
$script:world.agentIds = @{ items = @(@{ kind = 'application'; id = 'bbbb0000-0000-0000-0000-000000000001'; appId = 'cccc0000-0000-0000-0000-000000000001'; displayName = 'aif-cs22demo-tdev-abc12-tf-extraction-7425a-AgentIdentityBlueprint'; role = 'blueprint'; account = 'aif-cs22demo-tdev-abc12' },
        @{ kind = 'servicePrincipal'; id = 'bbbb0000-0000-0000-0000-000000000002'; appId = 'cccc0000-0000-0000-0000-000000000001'; displayName = 'aif-cs22demo-tdev-abc12-tf-extraction-7425a-AgentIdentityBlueprint'; role = 'blueprint'; account = 'aif-cs22demo-tdev-abc12' }); errors = @() }
$dirty = Invoke-TeardownVerification -Environment 'tdev' -Expect Gone
$aiRow = $dirty.rows | Where-Object id -eq 'foundry-agent-identities'
Assert 'DEV-035: Foundry-created Agent ID objects are REPORTED as residue (warn, not fail: the deployer cannot delete them) with their exact IDs, and the admin steps carry the Graph command' (($aiRow.status -eq 'warn') -and ($aiRow.detail -match 'bbbb0000-0000-0000-0000-000000000001') -and ($aiRow.detail -match 'bbbb0000-0000-0000-0000-000000000002') -and ($aiRow.detail -match 'administrator') -and (@($dirty.agentIdentityResidue).Count -eq 2) -and ((@($dirty.adminSteps) -join "`n") -match 'az rest --method DELETE --url https://graph.microsoft.com/beta/applications/bbbb0000-0000-0000-0000-000000000001') -and ((@($dirty.adminSteps) -join "`n") -match 'servicePrincipals/bbbb0000-0000-0000-0000-000000000002') -and ((@($dirty.adminSteps) -join "`n") -match 'Global Administrator'))
$script:world.agentIds = @{ items = @(); errors = @('application (v1.0): HTTP 403 Authorization_RequestDenied', 'application (beta): HTTP 403') }
$unk = (Invoke-TeardownVerification -Environment 'tdev' -Expect Gone).rows | Where-Object id -eq 'foundry-agent-identities'
Assert 'DEV-035: an unreadable Agent ID listing is a warning that says "not proven clean", never a pass' (($unk.status -eq 'warn') -and ($unk.detail -match 'not proven clean'))
$script:world.agentIds = @{ items = @(); errors = @() }
$st = @{}; foreach ($r in $dirty.rows) { $st[$r.id] = $r.status }
Assert 'residue is found on every one of the twelve items' (($st['apim-soft-delete'] -eq 'fail') -and ($st['keyvault-soft-delete'] -eq 'fail') -and ($st['cognitive-soft-delete'] -eq 'fail') -and ($st['storage-absent'] -eq 'fail') -and ($st['acs-absent'] -eq 'fail') -and ($st['entra-clean'] -eq 'fail') -and ($st['role-assignments'] -eq 'fail') -and ($st['probe-rg'] -eq 'fail') -and ($st['groups-absent'] -eq 'fail') -and ($st['vnet-absent'] -eq 'fail') -and ($st['pe-dns-absent'] -eq 'fail') -and ($st['nsg-infra-absent'] -eq 'fail') -and -not $dirty.ok)
Assert 'Log Analytics soft delete is a warning unless -StrictLogAnalytics' (($st['law-soft-delete'] -eq 'warn') -and ((Invoke-TeardownVerification -Environment 'tdev' -Expect Gone -StrictLogAnalytics).rows | Where-Object id -eq 'law-soft-delete').status -eq 'fail')
Assert 'foreign resources are not counted' ((($dirty.rows | Where-Object id -eq 'storage-absent').detail) -notmatch 'foreign')
$bRow = $dirty.rows | Where-Object id -eq 'budget-absent'
Assert 'DEV-092: a resource-group budget that outlived its group is a FAIL of the teardown check (item 9) that names its id and the remedy (this is what 12c found: verify-teardown passed without looking)' (($bRow.status -eq 'fail') -and ($bRow.item -eq '9') -and ($bRow.detail -match 'budget-cs22demo-tdev') -and ($bRow.detail -match 'postdown') -and ($bRow.detail -match 'api-version=2023-05-01'))
$script:world.budgets = @{ ok = $false; error = 'GET x : HTTP 403 AuthorizationFailed'; items = @() }
$bUnk = (Invoke-TeardownVerification -Environment 'tdev' -Expect Gone).rows | Where-Object id -eq 'budget-absent'
Assert 'DEV-092: a budget lookup that cannot be read is a warning ("not proven absent"), never a pass' (($bUnk.status -eq 'warn') -and ($bUnk.detail -match 'not proven absent'))
$script:world.budgets = @{ ok = $true; error = ''; items = @() }
$alive = Invoke-TeardownVerification -Environment 'tdev' -Expect Present
$sa = @{}; foreach ($r in $alive.rows) { $sa[$r.id] = $r.status }
Assert 'read-only mode: absence checks skipped, probe group and blocking soft-deleted items still checked' (($sa['groups-absent'] -eq 'skipped') -and ($sa['vnet-absent'] -eq 'skipped') -and ($sa['budget-absent'] -eq 'skipped') -and ($sa['probe-rg'] -eq 'fail') -and ($sa['apim-soft-delete'] -eq 'fail'))
Assert '-SkipProbe skips the probe resource group' (((Invoke-TeardownVerification -Environment 'tdev' -Expect Present -SkipProbe).rows | Where-Object id -eq 'probe-rg').status -eq 'skipped')
Assert 'DEV-035: Expect Present skips the Agent ID check (the estate is up)' (((Invoke-TeardownVerification -Environment 'tdev' -Expect Present).rows | Where-Object id -eq 'foundry-agent-identities').status -eq 'skipped')
Remove-Item Function:\Get-FoundryAgentIdentityObjects, Function:\Get-SoftDeletedItems, Function:\Get-SubscriptionResources, Function:\Get-EntraResidue, Function:\Get-DemoResourceGroupExists, Function:\Read-TeardownSnapshot, Function:\Get-DemoSecretDir, Function:\Invoke-Az
. (Join-Path $hooksRoot 'lib/Teardown.ps1'); . (Join-Path $demoRoot 'scripts/entra/lib/EntraCommon.ps1'); . (Join-Path $demoRoot 'scripts/entra/lib/EntraRemoval.ps1'); . (Join-Path $hooksRoot 'lib/HookCommon.ps1'); $script:DemoRoot = $realDemoRoot

# ======================================================================================================================
# GS3 fixes: transport retries (DEV-042), Foundry Agent ID discovery (DEV-035), predown agent deletion (DEV-032)
# ======================================================================================================================
$script:rbSleeps = [System.Collections.Generic.List[double]]::new()
function Start-RestBackoff { param([double]$Seconds) $script:rbSleeps.Add($Seconds) }
$script:wrCalls = 0; $script:wrFail = 0; $script:wrMessage = ''; $script:wrEx = $null
function Invoke-WebRequest { param($Uri, $Method, $Headers, $TimeoutSec, [switch]$SkipHttpErrorCheck, [switch]$SkipHeaderValidation, $Body, $ContentType)
    $script:wrCalls++
    $script:wrLast = @{ method = $Method; body = $Body; contentType = $ContentType; hasBody = ($PSBoundParameters.ContainsKey('Body')) }
    if ($script:wrCalls -le $script:wrFail) { if ($script:wrEx) { throw (& $script:wrEx) }; throw [System.Net.Http.HttpRequestException]::new('An error occurred while sending the request.', [System.IO.IOException]::new($script:wrMessage)) }
    return [pscustomobject]@{ StatusCode = 200; Content = '{"ok":true}'; Headers = @{} } }
$script:wrFail = 2; $script:wrMessage = 'The SSL connection could not be established, see inner exception. [SSL: UNEXPECTED_EOF_WHILE_READING]'
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-042: a transient SSL EOF on a GET is retried with exponential backoff (2 s, 4 s) and then succeeds' (($r.status -eq 200) -and ($script:wrCalls -eq 3) -and (($script:rbSleeps -join ',') -eq '2,4'))
$script:wrCalls = 0; $script:wrFail = 99; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-042: the retries are bounded (4 retries, 2/4/8/16 s) and the failure is returned as status -1 with its error, never as success' (($r.status -eq -1) -and ($script:wrCalls -eq 5) -and (($script:rbSleeps -join ',') -eq '2,4,8,16') -and ($r.error -match 'SSL'))
$script:wrCalls = 0; $script:wrFail = 99; $script:wrMessage = 'The operation timed out'; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
Assert 'DEV-042: a POST that timed out (it may have been processed) is NOT retried' (($r.status -eq -1) -and ($script:wrCalls -eq 1) -and ($script:rbSleeps.Count -eq 0))
$script:wrCalls = 0; $script:wrFail = 1; $script:wrMessage = 'SSL connection could not be established UNEXPECTED_EOF'; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
Assert 'DEV-042: a POST that failed in the TLS handshake (before it was sent) is retried' (($r.status -eq 200) -and ($script:wrCalls -eq 2))
Assert 'DEV-042: TLS verification is never relaxed in the REST wrappers (no SkipCertificateCheck, no certificate callback)' ((Get-Content (Join-Path $demoRoot 'scripts/entra/lib/EntraCommon.ps1') -Raw) -notmatch '(?i)SkipCertificateCheck|ServerCertificateValidationCallback|ServicePointManager')
# DEV-091: a write always says application/json (a bodyless POST without a Content-Type got HTTP 415 from ARM: getAuthToken of a Container Apps job)
$script:wrCalls = 0; $script:wrFail = 0; $script:wrLast = $null
$null = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x/getAuthToken' -Token 'tok-0123456789'
$ctNoBody = $script:wrLast
$null = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x/getAuthToken' -Token 'tok-0123456789' -Body @{}
$ctEmptyObj = $script:wrLast
$null = Invoke-BearerRest -Method PUT -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
$ctPut = $script:wrLast
$null = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
$ctGet = $script:wrLast
$null = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body 'a=b' -Headers @{ 'content-type' = 'application/x-www-form-urlencoded' }
$ctOwn = $script:wrLast
Assert 'DEV-091: a POST without a body is sent with Content-Type application/json (never the form-urlencoded default, never no type), an empty body' (($ctNoBody.method -eq 'POST') -and ($ctNoBody.contentType -eq 'application/json') -and ($ctNoBody.hasBody -eq $true) -and ([string]$ctNoBody.body -eq ''))
Assert 'DEV-091: -Body @{} is sent as the JSON text {} with application/json; a PUT body is JSON too; a GET carries no body and no type; a caller''s own Content-Type header is kept (no second type)' (($ctEmptyObj.body -eq '{}') -and ($ctEmptyObj.contentType -eq 'application/json') -and ($ctPut.body -eq '{"a":1}') -and ($ctPut.contentType -eq 'application/json') -and ($ctGet.hasBody -eq $false) -and ($null -eq $ctGet.contentType) -and ($ctOwn.body -eq 'a=b') -and ($null -eq $ctOwn.contentType))
# DEV-074: the retry classifies the exception TYPES and codes, never the (localized) message. The French text below is the real message of the earlier-run connect timeout (WSAETIMEDOUT, 10060).
$frTimeout = 'Une tentative de connexion a échoué car le parti connecté n''a pas répondu convenablement au-delà d''une certaine durée ou une connexion établie a échoué car l''hôte de connexion n''a pas répondu.'
$connTimeout = { $inner = [System.Net.Sockets.SocketException]::new(10060); [System.Net.Http.HttpRequestException]::new([System.Net.Http.HttpRequestError]::ConnectionError, $frTimeout, $inner, $null) }
$script:wrEx = $connTimeout; $script:wrCalls = 0; $script:wrFail = 2; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-074: the French connect timeout of an earlier run (SocketException 10060 inside HttpRequestException ConnectionError, no English word in the message) is retried on a GET (2 s, 4 s) and the call then succeeds' (($r.status -eq 200) -and ($script:wrCalls -eq 3) -and (($script:rbSleeps -join ',') -eq '2,4'))
$script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
Assert 'DEV-074: a POST whose CONNECT timed out (HttpRequestError ConnectionError: nothing was sent) is retried too' (($r.status -eq 200) -and ($script:wrCalls -eq 2))
$script:wrEx = { [System.Net.Http.HttpRequestException]::new($frTimeout, [System.Net.Sockets.SocketException]::new(10060)) }; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
Assert 'DEV-074: a POST that timed out WITHOUT proof that it never left (a timeout while reading) is NOT retried, whatever the language' (($r.status -eq -1) -and ($script:wrCalls -eq 1) -and ($script:rbSleeps.Count -eq 0))
$script:wrEx = { [System.Net.Http.HttpRequestException]::new([System.Net.Http.HttpRequestError]::NameResolutionError, 'Hôte inconnu.', [System.Net.Sockets.SocketException]::new(11001), $null) }; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
Assert 'DEV-074: a name-resolution failure (HttpRequestError NameResolutionError, SocketError 11001) is pre-send: a POST is retried' (($r.status -eq 200) -and ($script:wrCalls -eq 2))
$script:wrEx = { [System.Threading.Tasks.TaskCanceledException]::new('La tâche a été annulée.', [System.TimeoutException]::new('Délai dépassé')) }; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
$script:wrCalls2 = $script:wrCalls; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$rP = Invoke-BearerRest -Method POST -Url 'https://management.azure.com/x' -Token 'tok-0123456789' -Body @{ a = 1 }
Assert 'DEV-074: an HttpClient timeout (TaskCanceledException with a TimeoutException, French text) is retried on a GET and not on a POST' (($r.status -eq 200) -and ($script:wrCalls2 -eq 2) -and ($rP.status -eq -1) -and ($script:wrCalls -eq 1))
$script:wrEx = { [System.Net.Http.HttpRequestException]::new('Échec de la lecture.', [System.IO.IOException]::new('Impossible de lire les données de la connexion de transport.', [System.Net.Sockets.SocketException]::new(10054))) }; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-074: a reset connection (IOException with SocketException 10054, French text) is retried on a GET' (($r.status -eq 200) -and ($script:wrCalls -eq 2))
$script:wrEx = { [System.ArgumentException]::new('Valeur non valide') }; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-074: an exception that is not a transport failure is not retried' (($r.status -eq -1) -and ($script:wrCalls -eq 1))
$script:wrEx = { [System.Net.Http.HttpRequestException]::new('A connection attempt failed because the connected party did not properly respond after a period of time, or established connection failed because connected host has failed to respond.') }; $script:wrCalls = 0; $script:wrFail = 1; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-074: the English text of the same failure (no useful exception type) is also retried: the text patterns now know "connection attempt failed / did not properly respond"' (($r.status -eq 200) -and ($script:wrCalls -eq 2))
$script:wrEx = $connTimeout; $script:wrCalls = 0; $script:wrFail = 99; $script:rbSleeps.Clear()
$r = Invoke-BearerRest -Method GET -Url 'https://management.azure.com/x' -Token 'tok-0123456789'
Assert 'DEV-074: the retries stay bounded (4 retries, 2/4/8/16 s): a persistent connect timeout is returned as status -1 with its error' (($r.status -eq -1) -and ($script:wrCalls -eq 5) -and (($script:rbSleeps -join ',') -eq '2,4,8,16'))
$kinds = @{
    preSock = (Get-TransportExceptionKind -Exception ([System.Net.Sockets.SocketException]::new(10061))); timedOut = (Get-TransportExceptionKind -Exception ([System.Net.Sockets.SocketException]::new(10060)))
    agg = (Get-TransportExceptionKind -Exception ([System.AggregateException]::new([System.Exception]::new('x'), [System.Net.Sockets.SocketException]::new(10054)))); none = (Get-TransportExceptionKind -Exception ([System.InvalidOperationException]::new('x'))); nul = (Get-TransportExceptionKind -Exception $null)
    tls = (Get-TransportExceptionKind -Exception ([System.Security.Authentication.AuthenticationException]::new('Échec de l''authentification'))); fnf = (Get-TransportExceptionKind -Exception ([System.IO.FileNotFoundException]::new('x')))
}
Assert 'DEV-074: Get-TransportExceptionKind: refused connection = pre-send, timed out = transient, an AggregateException is searched, TLS failure = pre-send, an unrelated exception, a FileNotFoundException and $null = none' (($kinds.preSock -eq 'pre-send') -and ($kinds.timedOut -eq 'transient') -and ($kinds.agg -eq 'transient') -and ($kinds.none -eq 'none') -and ($kinds.nul -eq 'none') -and ($kinds.tls -eq 'pre-send') -and ($kinds.fnf -eq 'none'))
$savedCulture = [System.Threading.Thread]::CurrentThread.CurrentCulture
[System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::GetCultureInfo('fr-FR')
$frKinds = @{ k = (Get-TransportExceptionKind -Exception ([System.Net.Sockets.SocketException]::new(10060))); t = (Test-TransientTransportError -Text $frTimeout -Method 'GET' -Exception (& $connTimeout)); tp = (Test-TransientTransportError -Text $frTimeout -Method 'POST' -Exception (& $connTimeout)); tx = (Test-TransientTransportError -Text $frTimeout -Method 'GET') }
[System.Threading.Thread]::CurrentThread.CurrentCulture = $savedCulture
Assert 'DEV-074: under fr-FR the same classification holds (the French message alone is NOT recognised: only the exception decides; the text is a second opinion for English az CLI output)' (($frKinds.k -eq 'transient') -and $frKinds.t -and $frKinds.tp -and -not $frKinds.tx)
Assert 'DEV-074: the az CLI text patterns also know the connect-phase errors (WinError 10060, Errno 110, ConnectTimeoutError, Connection to x timed out)' (@(@('WinError 10060', 'Errno 110', 'ConnectTimeoutError', 'Connection to management.azure.com timed out', 'Read timed out') | Where-Object { $_ -notmatch $script:TransientTransportPattern }).Count -eq 0)
$script:wrEx = $null
Remove-Item Function:\Invoke-WebRequest
# Invoke-Az: a fake az (a script) that fails with an SSL EOF twice, then answers
$fakeAz = Join-Path $tmp 'fake-az.ps1'; $cnt = Join-Path $tmp 'fake-az.count'; Set-Content $cnt '0'
Set-Content -Path $fakeAz -Encoding utf8 -Value @"
`$n = [int](Get-Content '$cnt') + 1; Set-Content '$cnt' `$n
if (`$n -le [int]`$env:FAKE_AZ_FAILS) { `$m = if (`$env:FAKE_AZ_ERR) { `$env:FAKE_AZ_ERR } else { 'ERROR: HTTPSConnectionPool: Max retries exceeded (Caused by SSLError(SSLEOFError(8, EOF occurred in violation of protocol)))' }; [Console]::Error.WriteLine(`$m); exit 1 }
Write-Output '{"ok":true}'; exit 0
"@
$savedAzCache = $script:AzCmdCache; $script:AzCmdCache = @{ exe = (Get-Command pwsh).Source; prefix = @('-NoProfile', '-File', $fakeAz) }
$env:FAKE_AZ_FAILS = '2'; $script:rbSleeps.Clear()
$azr = Invoke-Az -ArgList @('group', 'list')
Assert 'DEV-042: an az call that fails twice with an SSL EOF is retried (2 s, 4 s) and returns its result' (($azr.ok -eq $true) -and ((Get-Content $cnt) -eq '3') -and (($script:rbSleeps -join ',') -eq '2,4'))
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '99'; $script:rbSleeps.Clear()
$azf = Invoke-Az -ArgList @('group', 'list') -AllowFail
Assert 'DEV-042: an az call that keeps failing stops after 4 retries and returns the failure' ((Test-AzFailed $azf) -and ((Get-Content $cnt) -eq '5') -and ($azf.Error -match 'SSLError'))
# DEV-093: the az retries (transport and platform text) run only for a command that is safe to repeat; a create / import / build / start is never repeated on its own
$idem = @{
    show = (Test-AzArgsIdempotent -ArgList @('acr', 'show', '--name', 'x')); list = (Test-AzArgsIdempotent -ArgList @('resource', 'list', '--resource-group', 'rg')); get = (Test-AzArgsIdempotent -ArgList @('account', 'get-access-token', '--resource', 'r'))
    exists = (Test-AzArgsIdempotent -ArgList @('group', 'exists', '--name', 'rg')); set = (Test-AzArgsIdempotent -ArgList @('account', 'set', '--subscription', 's')); update = (Test-AzArgsIdempotent -ArgList @('containerapp', 'update', '--name', 'a'))
    delete = (Test-AzArgsIdempotent -ArgList @('group', 'delete', '--name', 'rg')); purge = (Test-AzArgsIdempotent -ArgList @('keyvault', 'purge', '--name', 'kv')); listDel = (Test-AzArgsIdempotent -ArgList @('keyvault', 'list-deleted')); whatIf = (Test-AzArgsIdempotent -ArgList @('deployment', 'sub', 'what-if', '--name', 'n'))
    create = (Test-AzArgsIdempotent -ArgList @('identity', 'create', '--name', 'id-x')); roleCreate = (Test-AzArgsIdempotent -ArgList @('role', 'assignment', 'create', '--role', 'r')); imp = (Test-AzArgsIdempotent -ArgList @('acr', 'import', '--name', 'a', '--force')); build = (Test-AzArgsIdempotent -ArgList @('acr', 'build', '--registry', 'a'))
    deploy = (Test-AzArgsIdempotent -ArgList @('functionapp', 'deploy', '--name', 'f')); depNamed = (Test-AzArgsIdempotent -ArgList @('deployment', 'sub', 'create', '--location', 'l', '--name', 'n')); depUnnamed = (Test-AzArgsIdempotent -ArgList @('deployment', 'sub', 'create', '--location', 'l'))
    restGet = (Test-AzArgsIdempotent -ArgList @('rest', '--url', 'u')); restPost = (Test-AzArgsIdempotent -ArgList @('rest', '--method', 'POST', '--url', 'u')); restPut = (Test-AzArgsIdempotent -ArgList @('rest', '--method', 'put', '--url', 'u')); none = (Test-AzArgsIdempotent -ArgList @())
}
Assert 'DEV-093: Test-AzArgsIdempotent: show, list, get-*, exists, set, update, delete, purge, list-*, what-if and a named deployment are safe to repeat' ($idem.show -and $idem.list -and $idem.get -and $idem.exists -and $idem.set -and $idem.update -and $idem.delete -and $idem.purge -and $idem.listDel -and $idem.whatIf -and $idem.depNamed -and $idem.restGet -and $idem.restPut)
Assert 'DEV-093: Test-AzArgsIdempotent: create, role assignment create, import, build, deploy, an UNNAMED deployment create, az rest POST and an empty command are NOT safe to repeat' ((-not $idem.create) -and (-not $idem.roleCreate) -and (-not $idem.imp) -and (-not $idem.build) -and (-not $idem.deploy) -and (-not $idem.depUnnamed) -and (-not $idem.restPost) -and (-not $idem.none))
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '2'; $script:rbSleeps.Clear()
$azc = Invoke-Az -ArgList @('identity', 'create', '--name', 'id-x') -AllowFail
Assert 'DEV-093: an az create that fails with an SSL EOF is NOT repeated (it may have been processed): one call, no wait, the failure is returned' ((Test-AzFailed $azc) -and ((Get-Content $cnt) -eq '1') -and ($script:rbSleeps.Count -eq 0) -and ($azc.Error -match 'SSLError'))
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '2'; $script:rbSleeps.Clear()
$azc2 = Invoke-Az -ArgList @('identity', 'create', '--name', 'id-x') -SafeToRepeat
Assert 'DEV-093: the caller can opt in with -SafeToRepeat (an idempotency guard of its own): the same create is then repeated (2 s, 4 s)' (($azc2.ok -eq $true) -and ((Get-Content $cnt) -eq '3') -and (($script:rbSleeps -join ',') -eq '2,4'))
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '2'; $script:rbSleeps.Clear()
$azd = Invoke-Az -ArgList @('deployment', 'sub', 'create', '--location', 'swedencentral', '--name', 'cs22demo-acr-x')
Assert 'DEV-093: a NAMED deployment (an ARM PUT by name) is repeated after the transport failure; the same without --name is not' (($azd.ok -eq $true) -and ((Get-Content $cnt) -eq '3'))
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '1'; $script:rbSleeps.Clear()
$azu = Invoke-Az -ArgList @('deployment', 'sub', 'create', '--location', 'swedencentral') -AllowFail
Assert 'DEV-093: an unnamed deployment create is not repeated' ((Test-AzFailed $azu) -and ((Get-Content $cnt) -eq '1'))
$env:FAKE_AZ_ERR = 'ERROR: (GatewayTimeout) The gateway did not receive a response in time.'
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '1'; $script:rbSleeps.Clear()
$azp = Invoke-Az -ArgList @('role', 'assignment', 'create', '--role', 'Reader') -AllowFail
Assert 'DEV-093: a platform 5xx TEXT (GatewayTimeout) of a create is not repeated either (status unknown: the request may have been processed)' ((Test-AzFailed $azp) -and ((Get-Content $cnt) -eq '1') -and ($script:rbSleeps.Count -eq 0))
Set-Content $cnt '0'; $env:FAKE_AZ_FAILS = '1'; $script:rbSleeps.Clear()
$azq = Invoke-Az -ArgList @('resource', 'list', '--resource-group', 'rg')
Assert 'DEV-093: the same platform text on a read (resource list) is repeated: 2 calls, one 2 s pause' (($azq.ok -eq $true) -and ((Get-Content $cnt) -eq '2') -and (($script:rbSleeps -join ',') -eq '2'))
Remove-Item Env:\FAKE_AZ_ERR -ErrorAction SilentlyContinue
$script:AzCmdCache = $savedAzCache; Remove-Item Env:\FAKE_AZ_FAILS -ErrorAction SilentlyContinue
Remove-Item Function:\Start-RestBackoff
. (Join-Path $demoRoot 'scripts/entra/lib/EntraCommon.ps1'); . (Join-Path $demoRoot 'scripts/entra/lib/EntraRemoval.ps1'); . (Join-Path $hooksRoot 'lib/HookCommon.ps1'); $script:DemoRoot = $realDemoRoot

# Foundry-created Entra Agent ID objects: discovered by name prefix or accountName tag, foreign objects ignored, both endpoints failing is an ERROR (not clean)
$script:gaPaths = [System.Collections.Generic.List[string]]::new(); $script:gaMode = 'ok'
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail, [string]$BaseUrl = 'https://graph.microsoft.com/v1.0')
    $script:gaPaths.Add("$BaseUrl$Path")
    if ($script:gaMode -eq 'fail') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' } }
    if ($script:gaMode -eq 'betaonly' -and $BaseUrl -like '*v1.0') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'unsupported' } }
    if ($Path -like '/applications*') { return @(
            [pscustomobject]@{ id = 'app-bp'; appId = 'appid-1'; displayName = 'aif-cs22demo-tdev-abc12-tf-extraction-7425a-AgentIdentityBlueprint'; tags = @('accountName:aif-cs22demo-tdev-abc12') },
            [pscustomobject]@{ id = 'app-tag'; appId = 'appid-2'; displayName = 'renamed-by-foundry'; tags = @('accountName:AIF-CS22DEMO-TDEV-ABC12') },
            [pscustomobject]@{ id = 'app-foreign'; appId = 'appid-3'; displayName = 'aif-someone-else-AgentIdentityBlueprint'; tags = @('accountName:aif-someone-else') },
            [pscustomobject]@{ id = 'app-other-env'; appId = 'appid-4'; displayName = 'aif-cs22demo-tdevx-zzz-AgentIdentityBlueprint'; tags = @() }) }
    return @([pscustomobject]@{ id = 'sp-agent'; appId = 'appid-5'; displayName = 'aif-cs22demo-tdev-abc12-tf-extraction-AgentIdentity'; tags = @() }) }
$fa = Get-FoundryAgentIdentityObjects -Environment 'tdev' -AccountNames @('aif-cs22demo-tdev-abc12')
Assert 'DEV-035: discovery finds the blueprint, the tag-only object and the agent identity of THIS environment, and nothing foreign' (((@($fa.items | ForEach-Object { $_.id } | Sort-Object) -join ',') -eq 'app-bp,app-tag,sp-agent') -and (@($fa.errors).Count -eq 0) -and (@($fa.items | Where-Object { $_.id -eq 'app-bp' })[0].role -eq 'blueprint') -and (@($fa.items | Where-Object { $_.id -eq 'sp-agent' })[0].role -eq 'agentIdentity'))
$erSrc = Get-Content (Join-Path $demoRoot 'scripts/entra/lib/EntraRemoval.ps1') -Raw
$discSrc = [regex]::Match($erSrc, '(?s)function Get-FoundryAgentIdentityObjects.*?\nfunction Format-FoundryAgentIdentityAdminSteps').Value
Assert 'DEV-035: discovery is read-only (listings only) on v1.0 and beta' ((@($script:gaPaths | Where-Object { $_ -like '*/beta/*' }).Count -ge 2) -and (@($script:gaPaths | Where-Object { $_ -like '*/v1.0/*' }).Count -ge 2) -and ($discSrc.Length -gt 200) -and ($discSrc -notmatch 'Invoke-Graph|-Method (DELETE|PATCH|POST|PUT)'))
$script:gaMode = 'betaonly'
$fb = Get-FoundryAgentIdentityObjects -Environment 'tdev' -AccountNames @('aif-cs22demo-tdev-abc12')
Assert 'DEV-035: when only the beta endpoint answers the objects are still found and there is no error' ((@($fb.items).Count -ge 3) -and (@($fb.errors).Count -eq 0))
$script:gaMode = 'fail'
$ff = Get-FoundryAgentIdentityObjects -Environment 'tdev' -AccountNames @()
Assert 'DEV-035: when v1.0 and beta both fail the result carries the errors (the caller reports "not proven clean")' ((@($ff.items).Count -eq 0) -and (@($ff.errors).Count -ge 2) -and ($ff.errors[0] -match '403'))
$steps = Format-FoundryAgentIdentityAdminSteps -Items @($fa.items)
Assert 'DEV-035: the admin steps name the role, every ID, the portal route and one Graph DELETE per object plus the deletedItems purge' ((($steps -join "`n") -match 'Global Administrator') -and (($steps -join "`n") -match 'app-bp') -and (($steps -join "`n") -match 'beta/servicePrincipals/sp-agent') -and (($steps -join "`n") -match 'directory/deletedItems/app-tag') -and (($steps -join "`n") -match 'Entra admin center'))
Remove-Item Function:\Get-GraphAll
. (Join-Path $demoRoot 'scripts/entra/lib/EntraCommon.ps1'); $script:DemoRoot = $realDemoRoot

# predown: every demo agent of every project is deleted before the account is purged; a failure is a warning, never a stop
$daScript = Join-Path $tmp 'fake-deploy-agents.ps1'; $daLog = Join-Path $tmp 'fake-deploy-agents.log'; Remove-Item $daLog -ErrorAction SilentlyContinue
Set-Content -Path $daScript -Encoding utf8 -Value @'
param([string]$EnvironmentName, [switch]$DeleteAll, [string]$RecordPath, [switch]$DryRun)
Add-Content -Path $env:FAKE_DA_LOG -Value "env=$EnvironmentName deleteAll=$($DeleteAll.IsPresent) record=$RecordPath"
if ($env:FAKE_DA_FAIL) { throw 'Foundry unreachable' }
'@
$env:FAKE_DA_LOG = $daLog; $recPath = Join-Path $tmp 'agents-deleted.json'
$pdRes = Invoke-PredownAgentDelete -Environment 'tdev' -RecordPath $recPath -DeployAgentsScript $daScript -Projects @{ extraction = @{ name = 'proj-tf-extraction' } }
Assert 'DEV-032: predown calls Deploy-Agents -DeleteAll with the environment and the record path' (($pdRes.status -eq 'deleted') -and ((Get-Content $daLog -Raw) -match 'env=tdev deleteAll=True record=') -and ((Get-Content $daLog -Raw) -match 'agents-deleted\.json'))
$env:FAKE_DA_FAIL = '1'
$pdFail = Invoke-PredownAgentDelete -Environment 'tdev' -RecordPath $recPath -DeployAgentsScript $daScript -Projects @{ extraction = @{ name = 'proj-tf-extraction' } } 3>$null 6>$null
Assert 'DEV-032: a failed agent deletion is a WARNING (status failed, recorded), never an exception: the teardown goes on' (($pdFail.status -eq 'failed') -and ($pdFail.detail -match 'unreachable') -and ((Get-Content $recPath -Raw | ConvertFrom-Json).status -eq 'failed'))
Remove-Item Env:\FAKE_DA_FAIL, Env:\FAKE_DA_LOG -ErrorAction SilentlyContinue
$pdNone = Invoke-PredownAgentDelete -Environment 'tdev' -RecordPath $recPath -DeployAgentsScript $daScript -Projects $null 3>$null 6>$null
Assert 'DEV-032: without FOUNDRY_PROJECTS no agent can be listed: status failed with the reason (the next Deploy-Agents run verifies each identity)' (($pdNone.status -eq 'failed') -and ($pdNone.detail -match 'FOUNDRY_PROJECTS'))
$pdSrc = Get-Content (Join-Path $hooksRoot 'predown.ps1') -Raw
Assert 'DEV-032: predown runs the agent deletion AFTER the snapshot is written, through Deploy-Agents.ps1 -DeleteAll' (($pdSrc.LastIndexOf('Invoke-PredownAgentDelete -Environment') -gt $pdSrc.IndexOf('teardown-snapshot.json')) -and ($pdSrc -match '-DeleteAll'))
$daSrc = Get-Content (Join-Path $demoRoot 'scripts/agents/Deploy-Agents.ps1') -Raw
Assert 'DEV-031: Deploy-Agents has -DeleteAll, -NoSmoke and -RecordPath' (($daSrc -match '\[switch\]\$DeleteAll') -and ($daSrc -match '\[switch\]\$NoSmoke') -and ($daSrc -match '\[string\]\$RecordPath') -and ($daSrc -match '--delete-all') -and ($daSrc -match '--no-smoke'))

# ======================================================================================================================
# Isolation of the job
# ======================================================================================================================
Assert 'RBAC wildcard matching' ((Test-ActionPattern -Pattern '*' -Action 'Microsoft.App/jobs/start/action') -and (Test-ActionPattern -Pattern 'Microsoft.App/*' -Action 'Microsoft.App/jobs/start/action') -and (Test-ActionPattern -Pattern 'microsoft.app/jobs/*/action' -Action 'Microsoft.App/jobs/start/action') -and -not (Test-ActionPattern -Pattern 'Microsoft.ApiManagement/*' -Action 'Microsoft.App/jobs/start/action'))
$job = "/subscriptions/$sub/resourceGroups/rg-x/providers/Microsoft.App/jobs/job-ops-runner-x"
$defs = @{
    'r-reader' = @{ roleName = 'Reader'; actions = @('*/read'); notActions = @() }
    'r-contrib' = @{ roleName = 'Contributor'; actions = @('*'); notActions = @('Microsoft.Authorization/*/Delete') }
    'r-writer' = @{ roleName = 'tf-killswitch-writer'; actions = @('Microsoft.ApiManagement/service/namedValues/read', 'Microsoft.ApiManagement/service/namedValues/write'); notActions = @() }
    'r-app' = @{ roleName = 'App admin'; actions = @('Microsoft.App/*'); notActions = @('Microsoft.App/jobs/*') }
    'r-jobs' = @{ roleName = 'Jobs operator'; actions = @('Microsoft.App/jobs/start/action'); notActions = @() } }
Assert 'Reader, the kill-switch writer and a role that excludes jobs do not control the job' ((@(Get-JobControlViolations -Principal 'p' -Assignments @(@{ roleDefinitionId = 'r-reader'; scope = "/subscriptions/$sub" }, @{ roleDefinitionId = 'r-writer'; scope = "/subscriptions/$sub/resourceGroups/rg-x" }, @{ roleDefinitionId = 'r-app'; scope = "/subscriptions/$sub" }) -RoleDefinitions $defs -JobId $job).Count -eq 0))
$v = @(Get-JobControlViolations -Principal 'p' -Assignments @(@{ roleDefinitionId = 'r-contrib'; scope = "/subscriptions/$sub/resourceGroups/rg-x" }, @{ roleDefinitionId = 'r-jobs'; scope = $job }) -RoleDefinitions $defs -JobId $job)
Assert 'Contributor on the group and a job-scoped start role are violations' ((@($v | Where-Object { $_.role -eq 'Contributor' -and $_.action -eq 'Microsoft.App/jobs/start/action' }).Count -eq 1) -and (@($v | Where-Object { $_.role -eq 'Jobs operator' }).Count -ge 1))
Assert 'a role at the scope of a named value or another group does not apply to the job' ((@(Get-JobControlViolations -Principal 'p' -Assignments @(@{ roleDefinitionId = 'r-contrib'; scope = "/subscriptions/$sub/resourceGroups/rg-other" }, @{ roleDefinitionId = 'r-contrib'; scope = "$job-sibling" }) -RoleDefinitions $defs -JobId $job)).Count -eq 0)
Assert 'the root and subscription scopes apply to the job' ((Test-ScopeAppliesToJob -Scope '/' -JobId $job) -and (Test-ScopeAppliesToJob -Scope "/subscriptions/$sub" -JobId $job) -and -not (Test-ScopeAppliesToJob -Scope '/subscriptions/other' -JobId $job))

# ======================================================================================================================
# Static rules over every script of this task
# ======================================================================================================================
$scripts = @(Get-ChildItem (Join-Path $demoRoot 'scripts/hooks') -Recurse -Filter '*.ps1' | Where-Object { $_.FullName -notmatch '[\\/]tests[\\/]' }) + @(Get-ChildItem (Join-Path $demoRoot 'scripts/entra') -Recurse -Filter '*.ps1' | Where-Object { $_.FullName -notmatch '[\\/]tests[\\/]' })
$all = ($scripts | ForEach-Object { Get-Content $_.FullName -Raw }) -join "`n"
$code = [regex]::Replace($all, '(?s)<#.*?#>', '') -replace '(?m)^\s*#.*$', ''
Assert 'no SQL firewall rule is created or touched' ($code -notmatch '(?i)firewall-?rule|firewallRules|New-AzSqlServerFirewallRule|Update-AzSqlServer')
Assert 'no operator-side data-plane call to SQL, Key Vault secrets or Blob' ($code -notmatch '(?i)sqlcmd|Invoke-Sqlcmd|\bpyodbc\b|az keyvault secret|keyvault secret (set|show)|az storage blob|az storage container|\.blob\.core\.windows\.net|\.vault\.azure\.net/(secrets|keys)')
Assert 'no key, SAS or connection-string retrieval' ($code -notmatch '(?i)list-keys|listKeys|generate-sas|\baz .* show-connection-string|--account-key|get-access-keys')
Assert 'the az functionapp deploy command is never used (D24)' ($code -notmatch '(?i)(?<!never )az functionapp deploy\b(?! \(never)|''functionapp'', ''deploy''')
Assert 'no password written to a file, azd value or stream by name' ($code -notmatch '(?i)Set-Content[^\n]*password|Out-File[^\n]*password|azd env set[^\n]*password|Write-Host[^\n]*\$pw\b')
$bad = @()
foreach ($f in $scripts) {
    $tokens = $null; $errs = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errs)
    foreach ($t in $tokens) { if ($t.Kind -eq 'StringExpandable' -and $t.Text -match '(?<!`)\$(?!(script|env|global|local|private|using|Function|Variable|true|false|null):)[A-Za-z_]\w*[?:](?![:])') { $bad += "$($f.Name): $($t.Text.Substring(0, [Math]::Min(60, $t.Text.Length)))" } }
    if ($errs.Count) { $bad += "$($f.Name): parse errors" }
}
Assert 'D17 no variable followed by ? or : inside a double-quoted string (and no parse error) in the hooks and Entra scripts' ($bad.Count -eq 0) ($bad -join ' | ')
$pp = [regex]::Replace((Get-Content (Join-Path $hooksRoot 'postprovision.ps1') -Raw), '(?s)<#.*?#>', '')
$order = @('Set-FoundryBlocklistItems -ResourceGroup', 'Assert-DemoMcpToolSets -ResourceGroup', 'Assert-DemoClamAvPinned', 'Build-OpsRunnerImage', 'Set-OpsRunnerJobImage', 'Grant-DemoAppRole', 'Invoke-OpsRunner -Mode', 'Initialize-KillSwitchValues', 'Grant-KillSwitchWriterRoles', 'Enable-ApimMcpPolicies', "-Name 'APIM_KILLSWITCH_READY' -Value 'true'") | ForEach-Object { $pp.IndexOf($_, [StringComparison]::Ordinal) }
$sorted = $order | Sort-Object
Assert 'postprovision order: Foundry blocklist items first (DEV-012, before the agents), MCP tool sets verified (DEV-113, read-only, fail-closed), ClamAV pin check (read-only), ops-runner build, app roles, SQL via the job, kill-switch values, writer roles, arming, flags last' ((($order -join ',') -eq ($sorted -join ',')) -and ($order -notcontains -1))
Assert 'postprovision reads the blocklist account from the FOUNDRY_ACCOUNT_NAME output and dot-sources the guardrail helper' (($pp -match "Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME' -Required") -and ($pp -match "lib/FoundryGuardrails\.ps1"))
Assert 'postprovision sets the readiness flag only after arming and the flags use the contract names (CLAMAV_IMAGE_DIGEST is written by preprovision only)' (($pp -match "APIM_POLICY_MODE' -Value 'generated'") -and ($pp -match 'OPS_RUNNER_EXISTS') -and ($pp -notmatch 'CLAMAV_IMAGE_DIGEST') -and ($pp -match 'KILLSWITCH_WRITER_ROLE_ID'))
$pe = Get-Content (Join-Path $hooksRoot 'predeploy.ps1') -Raw
Assert 'predeploy is read-only: it checks the flags and runs build.py --check and changes nothing' (($pe -match '--check') -and ($pe -match 'APIM_KILLSWITCH_READY') -and ($pe -match 'OPS_RUNNER_EXISTS') -and ($pe -notmatch 'Set-AzdEnvValue|azd env set|Invoke-AzRest -Method (PUT|POST|PATCH|DELETE)|Invoke-Arm -Method (PUT|POST|PATCH|DELETE)'))
$pd = Get-Content (Join-Path $hooksRoot 'predown.ps1') -Raw
Assert 'predown deletes only the Foundry agents (DEV-032): no ARM delete, no group delete, no immutability change' (($pd -replace '(?s)<#.*?#>', '' -notmatch '(?i)Invoke-Arm -Method (PUT|PATCH|DELETE)|Invoke-AzRest -Method (PUT|PATCH|DELETE)|az group delete|Remove-Az|az resource delete|immutab[^\n]*(PUT|PATCH|delete)') -and ($pd -match 'Deploy-Agents\.ps1'))
$azy = Get-Content (Join-Path $demoRoot 'azure.yaml') -Raw
$names = [regex]::Matches($azy, 'run: \./scripts/hooks/([a-z]+)\.ps1') | ForEach-Object { $_.Groups[1].Value }
Assert 'every hook of azure.yaml exists under scripts/hooks' (($names.Count -eq 6) -and (@($names | Where-Object { -not (Test-Path (Join-Path $hooksRoot "$_.ps1")) }).Count -eq 0))
Assert 'DEV-017: ops-runner build passes an ABSOLUTE Dockerfile path (az checks --file against the working directory), never `--file Dockerfile`' (((Get-Content (Join-Path $hooksRoot 'lib/OpsRunnerImage.ps1') -Raw) -match 'Get-OpsRunnerAcrBuildArgs -AcrName \$AcrName -Tag \$tag -ContextPath \$ctx\.Path') -and ((Get-Content (Join-Path $hooksRoot 'lib/OpsRunnerImage.ps1') -Raw) -notmatch "'--file', 'Dockerfile'"))

# ======================================================================================================================
# DEV-017, DEV-018, DEV-020, DEV-021, DEV-029 and the lock rule
# ======================================================================================================================
# ---- DEV-017: `az acr build` gets an absolute --file that exists, from ANY working directory --------------------------------------------------------
$origNewCtx = ${function:New-OpsRunnerBuildContext}; $prevAz = ${function:Invoke-Az}
function New-OpsRunnerBuildContext { param([string]$Destination) return (& $origNewCtx -Destination (Join-Path $tmp 'ctx-acr')) }
$script:acrCalls = [System.Collections.Generic.List[object]]::new()
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin)
    $script:acrCalls.Add(@($ArgList))
    $built = @($script:acrCalls | Where-Object { $_[0] -eq 'acr' -and $_[1] -eq 'build' })
    if ($ArgList[0] -eq 'acr' -and $ArgList[1] -eq 'repository' -and $ArgList[2] -eq 'show-tags') { if ($built.Count) { return @(([string]$built[0][5]).Split(':')[-1]) } return @() }
    if ($ArgList[0] -eq 'acr' -and $ArgList[1] -eq 'repository' -and $ArgList[2] -eq 'show') { return ('sha256:' + ('a' * 64)) }
    return $null }
$elsewhere = Join-Path $tmp 'elsewhere'; New-Item -ItemType Directory -Force -Path $elsewhere | Out-Null
Push-Location $elsewhere
try { $img = Build-OpsRunnerImage -AcrName 'acrx' -LoginServer 'acrx.azurecr.io' 6>$null } finally { Pop-Location }
$buildCall = @($script:acrCalls | Where-Object { $_[0] -eq 'acr' -and $_[1] -eq 'build' })[0]
$fi = [array]::IndexOf($buildCall, '--file'); $fileArg = [string]$buildCall[$fi + 1]; $ctxArg = [string]$buildCall[$fi + 2]
Assert 'DEV-017: az acr build is queued with --file = an absolute path of the staged Dockerfile, valid from a working directory that holds no Dockerfile' (($img.Built -eq $true) -and [IO.Path]::IsPathRooted($fileArg) -and (Test-Path $fileArg -PathType Leaf) -and ((Split-Path $fileArg -Leaf) -eq 'Dockerfile') -and -not (Test-Path (Join-Path $elsewhere 'Dockerfile')) -and ($fileArg -ne 'Dockerfile'))
Assert 'DEV-017: the context argument is the absolute staged context that contains that Dockerfile' ([IO.Path]::IsPathRooted($ctxArg) -and ((Split-Path $fileArg -Parent) -eq $ctxArg.TrimEnd('\', '/')) -and (Test-Path (Join-Path $ctxArg 'payload/schema')))
$pureArgs = Get-OpsRunnerAcrBuildArgs -AcrName 'acrx' -Tag 'ctx-1' -ContextPath '.'
Assert 'DEV-017: even a relative context path is made absolute (Get-OpsRunnerAcrBuildArgs is pure)' (([IO.Path]::IsPathRooted($pureArgs[$pureArgs.IndexOf('--file') + 1])) -and ($pureArgs -contains '--no-logs') -and ($pureArgs[5] -eq 'ops-runner:ctx-1'))
${function:New-OpsRunnerBuildContext} = $origNewCtx
if ($prevAz) { ${function:Invoke-Az} = $prevAz } else { Remove-Item Function:\Invoke-Az -ErrorAction SilentlyContinue }

# ---- DEV-018: the image tag is a content hash that does not depend on the process ---------------------------------------------------------------
$raw = Get-Content (Join-Path $ctxDir 'payload/PAYLOAD.json') -Raw
Assert 'DEV-018: PAYLOAD.json is written with a fixed key order (schema, dataset, generator, seed, common)' ((([regex]::Matches($raw, '"(\w+)":') | ForEach-Object { $_.Groups[1].Value }) -join ',') -eq 'schema,dataset,generator,seed,common')
$childCmd = ". '$hooksRoot/lib/HookCommon.ps1'; . '$hooksRoot/lib/OpsRunnerImage.ps1'; (New-OpsRunnerBuildContext -Destination '{0}').Hash"
$h1 = (& pwsh -NoProfile -Command ($childCmd -f (Join-Path $tmp 'proc1')) 2>&1 | Select-Object -Last 1)
$h2 = (& pwsh -NoProfile -Command ($childCmd -f (Join-Path $tmp 'proc2')) 2>&1 | Select-Object -Last 1)
Assert 'DEV-018: two separate PowerShell processes stage the same sources to the same content hash (so the same tag: an unchanged image is not rebuilt)' (($h1 -match '^[0-9a-f]{64}$') -and ($h1 -eq $h2) -and ($h1 -eq $ctx.Hash)) "$h1 / $h2 / $($ctx.Hash)"

# ---- DEV-020: config-zip passes --build-remote false -------------------------------------------------------------------------------------------
$cz = Get-ConfigZipArgs -ResourceGroup 'rg-x' -FunctionName 'func-x' -PackagePath 'C:\p\workflow.zip'
$bi = [array]::IndexOf($cz, '--build-remote')
Assert 'DEV-020: config-zip is called with --build-remote false (the zip carries its dependencies; Oryx must not re-run pip)' (($bi -ge 0) -and ($cz[$bi + 1] -eq 'false') -and (($cz[0..3] -join ' ') -eq 'functionapp deployment source config-zip') -and ($cz -contains '--src'))
$pub = Get-Content (Join-Path $hooksRoot 'Publish-WorkflowPackage.ps1') -Raw
Assert 'DEV-020: Publish-WorkflowPackage builds the zip itself with -Build (managed Python + build_package.py) and never calls az functionapp deploy' (($pub -match '\[switch\]\$Build') -and ($pub -match 'Initialize-HookPython') -and ($pub -match 'build_package\.py') -and ($pub -match 'Get-ConfigZipArgs') -and ($pub -notmatch "'functionapp', 'deploy'"))

# ---- DEV-029: a principal without role assignments is not an error ------------------------------------------------------------------------------
$jobId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/jobs/j'
$none = Throws { $script:viol = @(Get-JobControlViolations -Principal 'id-x' -Assignments @() -RoleDefinitions @{} -JobId $jobId) }
Assert 'DEV-029: Get-JobControlViolations accepts an empty assignment list (no binding error) and reports no violation' (($null -eq $none) -and ($script:viol.Count -eq 0))
Assert 'DEV-029: the isolation script no longer pipes an empty listing into a mandatory array parameter without AllowEmptyCollection' ((Get-Content (Join-Path $hooksRoot 'Test-OpsRunnerIsolation.ps1') -Raw) -match '\[AllowEmptyCollection\(\)\]\[object\[\]\]\$Assignments')

# ---- DEV-021: the hooks run their Python in a managed, hash-locked venv -----------------------------------------------------------------------
$sysPy = (Get-Command python -ErrorAction SilentlyContinue).Source
Assert 'DEV-021: Test-HookPythonModules reports exactly the modules an interpreter cannot import' ((@(Test-HookPythonModules -Python $sysPy -Modules 'json', 'os').Count -eq 0) -and (@(Test-HookPythonModules -Python $sysPy -Modules 'json', 'no_such_module_cs22') -contains 'no_such_module_cs22') -and (@(Test-HookPythonModules -Python $sysPy -Modules 'json', 'no_such_module_cs22').Count -eq 1))
Assert 'DEV-021: a module name that is not an identifier is refused (no code injection through the import probe)' ($null -ne (Throws { Test-HookPythonModules -Python $sysPy -Modules 'os; import evil' }))
$hr = Join-Path $tmp 'hookroot'; New-Item -ItemType Directory -Force -Path (Join-Path $hr 'scripts/agents') | Out-Null
Assert 'DEV-021: a missing lock file is an explicit error' ((Throws { Initialize-HookPython -Root $hr }) -match 'lock is missing')
$lockFile = Join-Path $hr 'scripts/agents/requirements.lock'; Set-Content -Path $lockFile -Value "pyyaml==6.0.3 \`n    --hash=sha256:$('a' * 64)`n"
$venvPy = if ($IsWindows) { Join-Path $hr '.build/agents-venv/Scripts/python.exe' } else { Join-Path $hr '.build/agents-venv/bin/python' }
New-Item -ItemType Directory -Force -Path (Split-Path $venvPy -Parent) | Out-Null; Set-Content -Path $venvPy -Value ''
Set-Content -Path (Join-Path $hr ".build/agents-venv/.lock-$((Get-FileHash $lockFile -Algorithm SHA256).Hash.Substring(0, 12))") -Value 'stamp'
$origTest = ${function:Test-HookPythonModules}
function Test-HookPythonModules { param($Python, $Modules) return @('yaml') }
$miss = Throws { Initialize-HookPython -Root $hr }
function Test-HookPythonModules { param($Python, $Modules) return @() }
$okPy = Initialize-HookPython -Root $hr
${function:Test-HookPythonModules} = $origTest
Assert 'DEV-021: an existing venv with the current lock stamp is reused (no install) and a missing import (PyYAML) fails before a hook runs' (($miss -match 'cannot import: yaml') -and ($okPy -eq $venvPy))
$lockText = Get-Content (Join-Path $demoRoot 'scripts/agents/requirements.lock') -Raw
Assert 'DEV-021: scripts/agents/requirements.lock pins PyYAML and requests with sha256 only' (($lockText -match '(?m)^pyyaml==') -and ($lockText -match '(?m)^requests==') -and ($lockText -notmatch '--hash=(?!sha256:)'))
$pdSrc = Get-Content (Join-Path $hooksRoot 'predeploy.ps1') -Raw; $daSrc = Get-Content (Join-Path $demoRoot 'scripts/agents/Deploy-Agents.ps1') -Raw
Assert 'DEV-021: predeploy and Deploy-Agents take their Python from Initialize-HookPython, not from the PATH' (($pdSrc -match 'Initialize-HookPython') -and ($pdSrc -notmatch 'Get-Command python') -and ($daSrc -match 'Initialize-HookPython') -and ($daSrc -notmatch 'Get-Command python'))
Assert 'DEV-019: predeploy runs the lock check (sha256 only, public index) before it lets images and code ship' (($pdSrc -match 'src/common/tools/locks\.py') -and ($pdSrc -match "'check'"))

Remove-Item Function:\Test-HookPythonModules -ErrorAction SilentlyContinue; ${function:Test-HookPythonModules} = $origTest

# ======================================================================================================================
# H2 (every image digest-pinned, the ODBC key and package version pinned) and M3 (no listKeys in committed IaC)
# ======================================================================================================================
$skipDirs = '[\\/](\.venv|node_modules|\.build|\.azure|__pycache__|\.git)[\\/]'
$dockerfiles = @(Get-ChildItem $demoRoot -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^Dockerfile(\..+)?$' -and $_.Extension -ne '.dockerignore' -and $_.Name -notmatch '\.dockerignore$' -and $_.FullName -notmatch $skipDirs })
$unpinned = @()
foreach ($d in $dockerfiles) {
    $stages = @()
    foreach ($line in (Get-Content $d.FullName)) {
        if ($line -match '^\s*FROM\s+(?:--\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*$') {
            $image = $Matches[1]; $alias = $Matches[2]
            $isStage = $stages -contains $image
            if (-not $isStage -and $image -ne 'scratch' -and $image -notmatch '@sha256:[0-9a-f]{64}$') { $unpinned += "$($d.Name) ($($d.Directory.Name)): $image" }
            if ($alias) { $stages += $alias }
        }
    }
}
Assert 'H2: every Dockerfile under Demo (services, ops-runner, probe image) has digest-pinned FROM lines (@sha256:<64 hex>; an earlier stage name is allowed)' (($dockerfiles.Count -ge 10) -and ($unpinned.Count -eq 0)) ("$($dockerfiles.Count) Dockerfiles; unpinned: " + ($unpinned -join ' | '))
Assert 'H2: the ops-runner base is the same digest as the service images (one reviewed base)' ((Get-Content (Join-Path $hooksRoot 'ops-runner/Dockerfile') -Raw) -match 'FROM python:3\.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df')
$orf = Get-Content (Join-Path $hooksRoot 'ops-runner/Dockerfile') -Raw
Assert 'H2: the Microsoft repository key is verified against a SHA-256 before use (a failed check stops the build) and is not piped straight into gpg' (($orf -match 'ARG MS_PKG_SIGNER_SHA256=[0-9a-f]{64}') -and ($orf -match 'sha256sum -c') -and ($orf -notmatch 'microsoft\.asc \| gpg'))
Assert 'H2: msodbcsql18 is installed at an exact version, not "latest"' (($orf -match 'ARG MSODBCSQL18_VERSION=\d+\.\d+\.\d+\.\d+-\d+') -and ($orf -match '"msodbcsql18=\$\{MSODBCSQL18_VERSION\}"') -and ($orf -notmatch 'install -y --no-install-recommends msodbcsql18\s'))
# the same key check and exact msodbcsql18 pin in EVERY Dockerfile that installs the ODBC driver (the eight service images and the ops-runner).
# The G0 probe image (scripts/probes/echo) is a throw-away diagnostic outside this rule's scope (it is only digest-pinned, above).
$odbcDockerfiles = @($dockerfiles | Where-Object { $_.FullName -notmatch '[\\/]scripts[\\/]probes[\\/]' -and ((Get-Content $_.FullName -Raw) -match 'msodbcsql18|packages\.microsoft\.com/keys') })
$odbcBad = @(); $odbcHashes = @{}; $odbcVersions = @{}
foreach ($d in $odbcDockerfiles) {
    $t = Get-Content $d.FullName -Raw
    $problems = @()
    if ($t -notmatch '(?m)^ARG MS_PKG_SIGNER_SHA256=[0-9a-f]{64}\s*$') { $problems += 'no ARG MS_PKG_SIGNER_SHA256=<64 hex>' }
    if ($t -notmatch 'sha256sum -c') { $problems += 'no sha256sum -c' }
    if ($t -match 'microsoft\.asc\s*\|\s*gpg') { $problems += 'key piped straight into gpg' }
    if ($t -notmatch '(?m)^ARG MSODBCSQL18_VERSION=\d+\.\d+\.\d+\.\d+-\d+\s*$') { $problems += 'no exact ARG MSODBCSQL18_VERSION' }
    if ($t -notmatch '"msodbcsql18=\$\{MSODBCSQL18_VERSION\}"') { $problems += 'msodbcsql18 not installed as "msodbcsql18=${MSODBCSQL18_VERSION}"' }
    if ($t -match 'install\b[^\r\n]*\bmsodbcsql18(?![=\w])') { $problems += 'unpinned msodbcsql18 install' }
    if ($t.IndexOf('sha256sum -c') -ge 0 -and $t.IndexOf('gpg --dearmor') -ge 0 -and $t.IndexOf('sha256sum -c') -gt $t.IndexOf('gpg --dearmor')) { $problems += 'key is dearmored before it is verified' }
    if ($problems.Count) { $odbcBad += "$($d.Directory.Name): $($problems -join '; ')" }
    if ($t -match '(?m)^ARG MS_PKG_SIGNER_SHA256=([0-9a-f]{64})') { $odbcHashes[$Matches[1]] = 1 }
    if ($t -match '(?m)^ARG MSODBCSQL18_VERSION=(\S+)') { $odbcVersions[$Matches[1]] = 1 }
}
Assert 'pin-dev: every Dockerfile that installs msodbcsql18 (8 service images + ops-runner) verifies the Microsoft key against a SHA-256 before use and pins msodbcsql18 to an exact version' (($odbcDockerfiles.Count -ge 9) -and ($odbcBad.Count -eq 0)) ("$($odbcDockerfiles.Count) Dockerfiles; " + ($odbcBad -join ' | '))
Assert 'pin-dev: all those Dockerfiles use ONE reviewed key hash and ONE msodbcsql18 version (no drift between images)' (($odbcHashes.Count -eq 1) -and ($odbcVersions.Count -eq 1)) ("hashes: $($odbcHashes.Count); versions: $($odbcVersions.Count)")
$listKeys = @()
foreach ($b in @(Get-ChildItem $demoRoot -Recurse -File -Force -Include '*.bicep', '*.bicepparam' -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notmatch $skipDirs })) {
    $bicep = [regex]::Replace([regex]::Replace((Get-Content $b.FullName -Raw), '(?s)/\*.*?\*/', ''), '(?m)//.*$', '')
    if ($bicep -match '(?i)\b(listKeys|listAccountSas|listServiceSas|listConnectionStrings|listCredentials|listSecrets)\s*\(') { $listKeys += $b.Name }
}
Assert 'M3: no Bicep file under Demo (estate, infra tests, probes) calls listKeys, listAccountSas, listConnectionStrings or another secret-returning list function' ($listKeys.Count -eq 0) ($listKeys -join ', ')

# ======================================================================================================================
# DEV-113: APIM MCP tool limits (static, from the build output) and the fail-closed live tool-set check of postprovision (Invoke-Arm mocked)
# ======================================================================================================================
$mcpServers = @((Get-DemoAgentServers).Values | ForEach-Object { $_ })
$realContract = Read-DemoMcpToolContract -OutDir (Join-Path $demoRoot 'src/agents/build/out')
$realViolations = @(Test-DemoMcpToolContract -Contract $realContract -ExpectedServers $mcpServers)
$realExpected = Get-DemoMcpExpectedToolSets -Contract $realContract
$realTotal = (@($realExpected.Values | ForEach-Object { @($_).Count }) | Measure-Object -Sum).Sum
Assert "DEV-113: the build output (src/agents/build/out) is within the APIM MCP limits (description <= 1000, name pattern, catalogue = OpenAPI) for the 8 deployed servers ($realTotal tools)" (($realViolations.Count -eq 0) -and (@($realExpected.Keys).Count -eq 8) -and ($realTotal -eq 21)) ($realViolations -join ' | ')
# a synthetic build output with every kind of defect
$mo = Join-Path $tmp 'mcp-out'; New-Item -ItemType Directory -Force -Path (Join-Path $mo 'openapi') | Out-Null
$long = 'x' * 1001
$catJ = @{ servers = @(@{ server = 'mcp-a'; tools = @(@{ name = 'ok_tool'; description = 'fine' }, @{ name = 'too_long'; description = $long }, @{ name = 'bad name'; description = 'd' }, @{ name = 'drift'; description = 'catalogue text' }, @{ name = 'only_in_catalogue'; description = 'c' }) }) }
Set-Content -Path (Join-Path $mo 'tool-catalogue.json') -Value ($catJ | ConvertTo-Json -Depth 10) -Encoding utf8
$oaJ = @{ paths = [ordered]@{ '/ok' = @{ post = @{ operationId = 'ok_tool'; description = 'fine' } }; '/long' = @{ post = @{ operationId = 'too_long'; description = $long } }; '/bad' = @{ post = @{ operationId = 'bad name'; description = 'd' } }; '/drift' = @{ post = @{ operationId = 'drift'; description = 'openapi text' } }; '/extra' = @{ post = @{ operationId = 'only_in_openapi'; description = 'e' } } } }
Set-Content -Path (Join-Path $mo 'openapi/mcp-a.openapi.json') -Value ($oaJ | ConvertTo-Json -Depth 10) -Encoding utf8
Set-Content -Path (Join-Path $mo 'openapi/mcp-orphan.openapi.json') -Value '{"paths":{}}' -Encoding utf8
$sv = @(Test-DemoMcpToolContract -Contract (Read-DemoMcpToolContract -OutDir $mo) -ExpectedServers @('mcp-a', 'mcp-b'))
$svText = $sv -join ' | '
Assert 'DEV-113: a description of 1001 characters is refused statically, with the APIM message (the final deployment RC failure: save_extraction_result 1196, submit_screening 1365)' ($svText -match 'mcp-a/too_long: description is 1001 characters; APIM refuses more than 1000') $svText
Assert 'DEV-113: a tool name outside the APIM pattern, catalogue/OpenAPI drift (description, a tool on one side only), a missing deployed server and an orphan OpenAPI file are each refused' (($svText -match "mcp-a/bad name: tool name must be") -and ($svText -match 'mcp-a/drift: the OpenAPI description') -and ($svText -match 'mcp-a/only_in_catalogue is a catalogue tool but not an operation') -and ($svText -match 'mcp-a/only_in_openapi is an OpenAPI operation but not a tool') -and ($svText -match 'server mcp-b \(deployed') -and ($svText -match 'openapi/mcp-orphan\.openapi\.json has no server')) $svText
Assert 'DEV-113: the valid tool of the same server raises nothing' ($svText -notmatch 'ok_tool')
$cmp = @(Compare-DemoMcpToolSet -Expected ([ordered]@{ s1 = @('a', 'b'); s2 = @('c'); s3 = @('d') }) -Live ([ordered]@{ s1 = @('a', 'b'); s2 = @(); s3 = @('d', 'zz') }))
Assert 'DEV-113: Compare-DemoMcpToolSet reports only the servers that differ, with the missing and the unexpected tools (exact set, both directions)' (($cmp.Count -eq 2) -and ($cmp[0].server -eq 's2') -and (($cmp[0].missing -join ',') -eq 'c') -and ($cmp[1].server -eq 's3') -and (($cmp[1].unexpected -join ',') -eq 'zz') -and ($cmp[1].missing.Count -eq 0))
# the live check over a mocked ARM: complete, the final deployment RC state, a missing server, an unreadable server. DEV-114: the mock serves tool ENTITIES
# (resource name, displayName, operationId) like `GET apis/<server>/tools`; a generated resource name (the single writer `mcpTools` on a fresh tool) is valid, a second entity of a tool is not.
function New-McpEnt([string]$Server, [string]$Tool, [string]$Name, [string]$Op) {
    if (-not $Name) { $Name = $Tool }
    if (-not $Op) { $Op = "$Server-rest/$Tool" }
    $api, $opn = $Op.Split('/')
    return [pscustomobject]@{ name = $Name; properties = [pscustomobject]@{ displayName = $Tool; description = 'd'; operationId = "/subscriptions/s/resourceGroups/rg-x/providers/Microsoft.ApiManagement/service/apim-x/apis/$api/operations/$opn" } }
}
function Set-McpLiveClean([switch]$Generated) {
    $script:mcpLive = @{}; $n = 0
    foreach ($s in $realExpected.Keys) { $script:mcpLive[$s] = @(@($realExpected[$s]) | ForEach-Object { $n++; New-McpEnt $s $_ $(if ($Generated) { '6b06a0fc463461109c573e{0:x2}' -f $n } else { $null }) }) }
}
function Set-McpLiveTurn240 {
    # the live state after the earlier-revision provision (read on `demo` at an earlier revision): every tool new at that provision is a generated-ID entity (server PUT) PLUS a named twin (former tools loop);
    # extraction's two tools that existed before are single
    Set-McpLiveClean; $n = 0
    foreach ($s in $realExpected.Keys) {
        foreach ($tn in @($realExpected[$s])) { if ($tn -in 'get_layout_result', 'get_presentation_documents') { continue }; $n++; $script:mcpLive[$s] = @($script:mcpLive[$s]) + (New-McpEnt $s $tn ('6b06a0fb463461109c573e{0:x2}' -f $n)) }
    }
}
$script:mcpArm = [System.Collections.Generic.List[string]]::new(); $script:mcpFail = $null; $script:mcpServer = @{}
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    $script:mcpArm.Add("$Method $IdPath @$ApiVersion$(if ($Headers) { ' ' + ($Headers -join ',') })")
    if ($script:mcpFail -eq 'http500') { return (Fail 500 'ManagementApiRequestFailed') }
    if ($IdPath -match '/apis/([^/]+)/tools$') {
        if ($Method -ne 'GET') { throw "the tool-set check must not write ($Method $IdPath)" }
        $s = $Matches[1]; if ($script:mcpFail -eq $s) { return (Fail 404 'ResourceNotFound') }
        return [pscustomobject]@{ value = @($script:mcpLive[$s]) }
    }
    if ($IdPath -match '/apis/([^/]+)/tools/([^/]+)$') {
        $s = $Matches[1]; $tn = $Matches[2]; $hit = @(@($script:mcpLive[$s]) | Where-Object { $_.name -ceq $tn })
        if ($Method -eq 'GET') { if ($hit.Count) { return $hit[0] } return (Fail 404 'ResourceNotFound') }
        if ($Method -eq 'DELETE') { $script:mcpLive[$s] = @(@($script:mcpLive[$s]) | Where-Object { $_.name -cne $tn }); return [pscustomobject]@{} }
        throw "unexpected $Method $IdPath"
    }
    if ($IdPath -match '/apis/(mcp-tf-[a-z-]+)$' -and $Method -eq 'GET') {
        $s = $Matches[1]; $names = if ($script:mcpServer.Contains($s)) { @($script:mcpServer[$s]) } else { @($realExpected[$s]) }
        return [pscustomobject]@{ name = $s; properties = [pscustomobject]@{ type = 'mcp'; mcpTools = @($names | ForEach-Object { [pscustomobject]@{ name = $_; description = 'd'; operationId = "x/apis/$s-rest/operations/$_" } }) } }
    }
    throw "unexpected $Method $IdPath"
}
Set-McpLiveClean
$okRun = Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0
Assert 'DEV-113: Assert-DemoMcpToolSets passes on a complete estate (8 servers, 21 tools), read-only GETs of apis/<server>/tools on 2025-09-01-preview' (($okRun.servers -eq 8) -and ($okRun.tools -eq 21) -and ($okRun.entities -eq 21) -and ($script:mcpArm.Count -eq 8) -and (@($script:mcpArm | Where-Object { $_ -notmatch '^GET .*/apis/mcp-tf-[a-z-]+/tools @2025-09-01-preview$' }).Count -eq 0)) ($script:mcpArm -join ' | ')
Set-McpLiveClean -Generated
$genRun = Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0
Assert 'DEV-114: a clean set whose resource names the RP generated (the single writer mcpTools on a fresh estate) passes: the check keys on displayName and operation, not on the resource name' (($genRun.tools -eq 21) -and ($genRun.entities -eq 21))
Set-McpLiveTurn240
$m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 }
Assert 'DEV-114: the earlier-revision state (19 tools carried by a generated-ID entity AND a named twin, 40 entities) FAILS with every duplicate named, both entities listed, the count and the clean-up remedy' (($m -match '0 of 21 tools missing, 19 duplicate entities, 8 of 8 servers differ') -and ($m -match 'mcp-tf-extraction live 4 entities for 3 tools; duplicated: save_extraction_result x2 \[6b06a0fb463461109c573e[0-9a-f]{2}, save_extraction_result\]') -and ($m -notmatch 'get_layout_result x2') -and ($m -match 'Remove-DemoMcpDuplicateTools\.ps1') -and ($m -match 'Do NOT deploy the agents')) $m
Set-McpLiveClean; $script:mcpLive['mcp-tf-supervisor'] = @(@($script:mcpLive['mcp-tf-supervisor']) + (New-McpEnt 'mcp-tf-supervisor' 'get_case_state' '6b06a101463461109c573e9f'))
$m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 }
Assert 'DEV-114: ONE duplicate on one server is enough to fail (the count is entities per tool, not the tool-name set)' (($m -match '1 duplicate entities, 1 of 8 servers differ') -and ($m -match 'get_case_state x2')) $m
Set-McpLiveClean; $script:mcpLive['mcp-tf-release'] = @(@($script:mcpLive['mcp-tf-release']) | ForEach-Object { if ($_.name -eq 'get_sharia_fees') { New-McpEnt 'mcp-tf-release' 'get_sharia_fees' $null 'mcp-tf-release-rest/get_approved_case' } else { $_ } })
$m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 }
Assert 'DEV-114: a tool linked to another operation than <server>-rest/<tool> fails (wrong operation named)' ($m -match 'wrong operation: get_sharia_fees \(entity get_sharia_fees\) -> mcp-tf-release-rest/get_approved_case, expected mcp-tf-release-rest/get_sharia_fees') $m
foreach ($s in @($script:mcpLive.Keys)) { $script:mcpLive[$s] = @() }; $script:mcpLive['mcp-tf-extraction'] = @((New-McpEnt 'mcp-tf-extraction' 'get_presentation_documents'), (New-McpEnt 'mcp-tf-extraction' 'get_layout_result'))
$m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 }
Assert 'DEV-113: the final deployment RC state (2 of 21 tools) fails the check with every missing tool named per server and the counts' (($m -match '19 of 21 tools missing, 0 duplicate entities, 8 of 8 servers differ') -and ($m -match 'mcp-tf-extraction live 2 entities for 3 tools; missing: save_extraction_result') -and ($m -match 'mcp-tf-screening live 0 entities for 3 tools; missing: classify_goods, read_reference_data, submit_screening') -and ($m -match 'Do NOT deploy the agents')) $m
Set-McpLiveClean; $script:mcpLive['mcp-tf-supervisor'] = @(@($script:mcpLive['mcp-tf-supervisor']) + (New-McpEnt 'mcp-tf-supervisor' 'stale_tool'))
$m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 }
Assert 'DEV-113: a tool the build output does not define also fails the check (exact set, not "at least")' (($m -match '0 of 21 tools missing, 0 duplicate entities, 1 of 8 servers differ') -and ($m -match 'unexpected: stale_tool')) $m
Set-McpLiveClean
$script:mcpFail = 'mcp-tf-release-actions'; $m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 }
Assert 'DEV-113: a missing MCP server (404) fails the check, naming the server' ($m -match 'MCP server mcp-tf-release-actions does not exist') $m
$script:mcpFail = 'http500'; $script:mcpArm.Clear(); $m = Throws { Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 -Attempts 3 }
Assert 'DEV-113: an unreadable server (500, retried 3 times) fails the check as NOT verified, never as complete or empty' (($m -match 'cannot read the tools of MCP server mcp-tf-extraction in apim-x after 3 attempts') -and ($m -match 'NOT verified') -and ($script:mcpArm.Count -eq 3)) $m
$script:mcpFail = $null
# DEV-114: the one-time clean-up (Invoke-DemoMcpDuplicateToolCleanup): plan by default, -Apply needs an approval reference, keeps the named entity, verifies afterwards
Set-McpLiveTurn240; $script:mcpArm.Clear()
$plan = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 6>$null
$planDel = @($plan.plan.delete)
Assert 'DEV-114 clean-up, plan (default): the earlier-revision state gives exactly 19 deletions, every one a generated-ID entity whose named twin is kept (name = displayName = the server mcpTools name), 21 kept, nothing blocked' (($plan.mode -eq 'plan') -and ($planDel.Count -eq 19) -and (@($planDel | Where-Object { $_.name -notmatch '^6b06a0fb' -or $_.keep -cne $_.displayName }).Count -eq 0) -and (@($plan.plan.keep).Count -eq 21) -and (@($plan.plan.keep | Where-Object { $_.name -cne $_.tool }).Count -eq 0) -and (@($plan.plan.blocked).Count -eq 0))
Assert 'DEV-114 clean-up, plan: read-only (GET apis/<server> and apis/<server>/tools only, no DELETE, no PUT)' ((@($script:mcpArm | Where-Object { $_ -notmatch '^GET ' }).Count -eq 0) -and (@($script:mcpArm).Count -eq 16)) ($script:mcpArm -join ' | ')
$m = Throws { Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -Apply -BaseDelaySeconds 0 6>$null }
Assert 'DEV-114 clean-up: -Apply without -ApprovalRef is refused before any call' (($m -match 'needs -ApprovalRef') -and (@($script:mcpArm | Where-Object { $_ -match '^DELETE ' }).Count -eq 0)) $m
$script:mcpArm.Clear()
$app = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -Apply -ApprovalRef 'test-approval' -BaseDelaySeconds 0 6>$null
$dels = @($script:mcpArm | Where-Object { $_ -match '^DELETE ' })
Assert 'DEV-114 clean-up, -Apply: deletes exactly the 19 planned generated-ID entities (If-Match *), never a named one, then re-reads and verifies 21 single entities' (($app.mode -eq 'apply') -and ($dels.Count -eq 19) -and (@($dels | Where-Object { $_ -notmatch '/tools/6b06a0fb[0-9a-f]+ @2025-09-01-preview If-Match=\*$' }).Count -eq 0) -and ($app.verified -eq $true)) ($dels -join ' | ')
$again = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -Apply -ApprovalRef 'test-approval' -BaseDelaySeconds 0 6>$null
Assert 'DEV-114 clean-up is idempotent: a second -Apply on the clean estate deletes nothing and verifies' ((@($again.plan.delete).Count -eq 0) -and (@($again.deleted).Count -eq 0) -and ($again.verified -eq $true))
Set-McpLiveTurn240; $exGen = [string](@($script:mcpLive['mcp-tf-examination'] | Where-Object { $_.name -match '^6b06' })[0].name); $script:mcpServer = @{ 'mcp-tf-examination' = @(@($realExpected['mcp-tf-examination']) + $exGen) }
$pb = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 6>$null
Assert 'DEV-114 clean-up: an entity whose resource name the server mcpTools lists is never planned for deletion (BLOCKED), and -Apply then refuses to delete anything' ((@($pb.plan.blocked | Where-Object { $_ -match "entity $exGen is listed by the server" }).Count -eq 1) -and (@($pb.plan.delete | Where-Object { $_.name -eq $exGen }).Count -eq 0) -and ((Throws { Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -Apply -ApprovalRef 'a' -BaseDelaySeconds 0 6>$null }) -match 'BLOCKED .*Nothing was deleted')) (@($pb.plan.blocked) -join ' | ')
$script:mcpServer = @{}
Set-McpLiveTurn240; $script:mcpLive['mcp-tf-sharia'] = @(@($script:mcpLive['mcp-tf-sharia']) | Where-Object { $_.properties.displayName -ne 'search_sharia_corpus' })
$pm = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 6>$null
Assert 'DEV-114 clean-up: nothing is planned on a server with a missing tool (BLOCKED: provision first); the other servers are still planned' ((@($pm.plan.delete | Where-Object { $_.server -eq 'mcp-tf-sharia' }).Count -eq 0) -and (@($pm.plan.blocked | Where-Object { $_ -match '^mcp-tf-sharia: tools missing \(search_sharia_corpus\)' }).Count -eq 1) -and (@($pm.plan.delete).Count -eq 14)) (@($pm.plan.blocked) -join ' | ')
Set-McpLiveClean; $script:mcpLive['mcp-tf-release'] = @(@($script:mcpLive['mcp-tf-release']) + (New-McpEnt 'mcp-tf-release' 'get_sharia_fees' '6b06a0ff463461109c573e98' 'mcp-tf-release-rest/get_approved_case')); $script:mcpLive['mcp-tf-supervisor'] = @(@($script:mcpLive['mcp-tf-supervisor']) + (New-McpEnt 'mcp-tf-supervisor' 'stale_tool'))
$pw = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0 6>$null
Assert 'DEV-114 clean-up: of two entities of a tool, the one on the expected operation is kept even when the other is named differently; an unexpected tool is left to the writer (untouched)' ((@($pw.plan.delete).Count -eq 1) -and ($pw.plan.delete[0].name -eq '6b06a0ff463461109c573e98') -and ($pw.plan.delete[0].keep -eq 'get_sharia_fees') -and (@($pw.plan.untouched | Where-Object { $_ -match '^mcp-tf-supervisor/stale_tool' }).Count -eq 1))
# DEV-114: repeated provisions with the single writer (mocked RP semantics observed live: a server PUT with mcpTools keeps an entity whose name/displayName is the mcpTools name, creates a
# missing tool under a generated name, and removes an entity it does not list). Two provisions from a clean, a earlier-revision cleaned and an empty estate must each end with the same 21 single entities.
function Invoke-McpWriterPut([hashtable]$Live, [int]$Seed) {
    $n = $Seed
    foreach ($s in $realExpected.Keys) {
        $cur = @($Live[$s]); $next = @()
        foreach ($tn in @($realExpected[$s])) {
            $hit = @($cur | Where-Object { $_.properties.displayName -ceq $tn } | Select-Object -First 1)
            $next += $(if ($hit.Count) { $hit[0] } else { $n++; New-McpEnt $s $tn ('6b06a1{0:x18}' -f $n) })
        }
        $Live[$s] = @($next)
    }
}
$idem = foreach ($start in 'clean', 'cleaned-turn240', 'empty') {
    if ($start -eq 'clean') { Set-McpLiveClean } elseif ($start -eq 'cleaned-turn240') { Set-McpLiveTurn240; $null = Invoke-DemoMcpDuplicateToolCleanup -ResourceGroup 'rg-x' -ApimName 'apim-x' -Apply -ApprovalRef 't' -BaseDelaySeconds 0 6>$null } else { foreach ($s in $realExpected.Keys) { $script:mcpLive[$s] = @() } }
    Invoke-McpWriterPut $script:mcpLive 0; $first = (@($script:mcpLive.Keys | Sort-Object | ForEach-Object { @($script:mcpLive[$_]) | ForEach-Object { $_.name } }) -join ',')
    $r1 = Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0
    Invoke-McpWriterPut $script:mcpLive 100; $second = (@($script:mcpLive.Keys | Sort-Object | ForEach-Object { @($script:mcpLive[$_]) | ForEach-Object { $_.name } }) -join ',')
    $r2 = Assert-DemoMcpToolSets -ResourceGroup 'rg-x' -ApimName 'apim-x' -BaseDelaySeconds 0
    [pscustomobject]@{ start = $start; ok = (($r1.entities -eq 21) -and ($r2.entities -eq 21) -and ($first -ceq $second)) }
}
Assert 'DEV-114: repeated provisions with the single writer are idempotent (mocked RP): from a clean, a cleaned earlier-revision and an empty estate, provision twice -> 21 single entities, same resource names, step 0b passes both times' (@($idem | Where-Object { -not $_.ok }).Count -eq 0) (@($idem | ForEach-Object { "$($_.start)=$($_.ok)" }) -join ', ')
${function:Invoke-Arm} = $script:realInvokeArm

# ======================================================================================================================
# every azd hook under Set-StrictMode -Version Latest on a FRESH estate and on a re-provision (az / azd / REST stubbed; its own processes)
# ======================================================================================================================
# An earlier run crashed in preprovision on a fresh estate (`$null.Count` of an `if`-unrolled empty array); no earlier test ran a hook against an estate that did not exist yet.
$freshLines = @(& (Get-Command pwsh).Source -NoProfile -File (Join-Path $PSScriptRoot 'Test-HooksFreshEstate.ps1') 2>&1 | ForEach-Object { [string]$_ })
$freshExit = $LASTEXITCODE
foreach ($l in @($freshLines | Where-Object { $_ -match '^FAIL |^\d+ passed, \d+ failed' })) { Write-Host "  [fresh-estate suite] $l" -ForegroundColor DarkGray }
$freshPassed = @($freshLines | Where-Object { $_ -match '^PASS ' }).Count
Assert "H219: the fresh-estate and re-provision suite (Test-HooksFreshEstate.ps1: preprovision, postprovision, predeploy, postdeploy, predown, postdown and acr/AcrClamAv.ps1, fresh and re-provision, strict mode) passes ($freshPassed assertions)" (($freshExit -eq 0) -and ($freshPassed -ge 30) -and (@($freshLines | Where-Object { $_ -match '^FAIL ' }).Count -eq 0)) "exit $freshExit"

# ======================================================================================================================
# (S10 digest pin): the per-service postdeploy hook Pin-ServiceImages.ps1 and lib/ServiceImagePin.ps1 (its own process; az and azd simulated)
# ======================================================================================================================
$pinLines = @(& (Get-Command pwsh).Source -NoProfile -File (Join-Path $PSScriptRoot 'Test-ServiceImagePin.ps1') 2>&1 | ForEach-Object { [string]$_ })
$pinExit = $LASTEXITCODE
foreach ($l in @($pinLines | Where-Object { $_ -match '^FAIL |^Test-ServiceImagePin: ' })) { Write-Host "  [digest-pin suite] $l" -ForegroundColor DarkGray }
$pinPassed = @($pinLines | Where-Object { $_ -match '^PASS ' }).Count
Assert "S10: the digest-pin suite (Test-ServiceImagePin.ps1: tag -> digest, already-pinned no-op, failure paths, tag lock, azure.yaml service hooks) passes ($pinPassed assertions)" (($pinExit -eq 0) -and ($pinPassed -ge 30) -and (@($pinLines | Where-Object { $_ -match '^FAIL ' }).Count -eq 0)) "exit $pinExit"

Set-Location $env:TEMP
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Write-Host ("`n{0} passed, {1} failed" -f $pass, $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
exit $(if ($fail) { 1 } else { 0 })
