#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the probe helpers. No Azure or Entra call is made: every network helper is mocked; state goes to a throw-away temp folder.
.DESCRIPTION
    Covers: D1 (authorizationPolicy singleton under StrictMode), D6 (UTF-8 BOM response; az child process encoding), the REST wrapper (headers, audience, error mapping),
    the SQL SID helper, the DPAPI secret store, D5 (state rebuilt from resource reads when one resource is missing) and the ops-runner job wrapper (start body, result parsing).
    Run:  pwsh -NoProfile -File ./tests/Test-ProbeHelpers.ps1
#>
Set-StrictMode -Version Latest
$probeRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $probeRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $probeRoot 'lib/ProbeCommon.ps1')
. (Join-Path $probeRoot 'lib/ProbeEntra.ps1')
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22t05-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
function Set-TempPaths { $script:OutDir = $tmp; $script:ResultsDir = Join-Path $tmp 'results'; $script:StatePath = Join-Path $tmp 'state.json'; $script:ManifestPath = Join-Path $tmp 'manifest.json' }
Set-TempPaths
Initialize-ProbeOut
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'   # an exception while evaluating an assertion is a test failure, not a skipped check
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }

# ---- D1: authorizationPolicy singleton (no `value`) under StrictMode, and the older array shape
function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
    if ($Path -like '/me/transitiveMemberOf*') { return [pscustomobject]@{ value = @([pscustomobject]@{ displayName = 'Global Administrator' }) } }
    if ($Path -like '/policies/authorizationPolicy*') { return $script:authzShape } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) return @('Owner') }
Set-StateValue -Path 'operator' -Value @{ oid = '00000000-0000-0000-0000-000000000001' }
$script:authzShape = '{"@odata.context":"x","defaultUserRolePermissions":{"allowedToCreateApps":true}}' | ConvertFrom-Json
$r = $null; try { $r = Test-EntraRights; Assert 'D1 singleton authorizationPolicy does not throw' $true } catch { Assert 'D1 singleton authorizationPolicy does not throw' $false $_.Exception.Message }
Assert 'D1 singleton value read' ($r.membersMayRegisterApps -eq $true) "got $($r.membersMayRegisterApps)"
$script:authzShape = '{"value":[{"defaultUserRolePermissions":{"allowedToCreateApps":false}}]}' | ConvertFrom-Json
$r2 = Test-EntraRights
Assert 'D1 array shape still read' ($r2.membersMayRegisterApps -eq $false) "got $($r2.membersMayRegisterApps)"
Remove-Item Function:\Invoke-Graph, Function:\Invoke-Az
. (Join-Path $probeRoot 'lib/ProbeCommon.ps1'); Set-TempPaths

# ---- D6: UTF-8 BOM response through Invoke-BearerRest (no `az rest`)
$port = Get-Random -Minimum 49500 -Maximum 60000
$l = [System.Net.HttpListener]::new(); $l.Prefixes.Add("http://localhost:$port/"); $l.Start()
$job = Start-ThreadJob { param($l) $c = $l.GetContext(); $bytes = [byte[]](0xEF, 0xBB, 0xBF) + [Text.Encoding]::UTF8.GetBytes('{"name":"caf' + [char]0xE9 + '","value":[1,2]}'); $c.Response.ContentType = 'application/json'; $c.Response.OutputStream.Write($bytes, 0, $bytes.Length); $c.Response.Close() } -ArgumentList $l
$resp = Invoke-BearerRest -Method GET -Url "http://localhost:$port/x" -Token 'dummy-token-value'
Assert 'D6 BOM JSON parsed to an object' (($resp.status -eq 200) -and ($resp.body -is [pscustomobject]) -and ($resp.body.name -eq "caf$([char]0xE9)")) ($resp | ConvertTo-Json -Depth 3 -Compress)
Assert 'D6 body arrays survive' (@($resp.body.value).Count -eq 2)
$l.Stop(); $job | Stop-Job -ErrorAction SilentlyContinue; $job | Remove-Job -Force -ErrorAction SilentlyContinue
Assert 'D6 az child process runs with UTF-8' (($env:PYTHONIOENCODING -eq 'utf-8') -and ($env:PYTHONUTF8 -eq '1'))

# ---- Invoke-AzRest: headers, audience, error mapping (mocked transport)
function Invoke-BearerRest { param($Method, $Url, $Token, $Resource, $Body, $Headers, $TimeoutSec) $script:lastHdr = $Headers; $script:lastRes = $Resource
    if ($Url -like '*missing*') { return @{ status = 404; body = ([pscustomobject]@{ error = [pscustomobject]@{ code = 'ResourceNotFound'; message = 'nope' } }) } }
    return @{ status = 200; body = [pscustomobject]@{ ok = $true } } }
$ok = Invoke-AzRest -Method PUT -Url 'https://management.azure.com/x?api-version=1' -Body @{ a = 1 } -Headers @('If-Match=*', 'ConsistencyLevel=eventual')
Assert 'AzRest headers parsed and ARM audience chosen' (($script:lastHdr['If-Match'] -eq '*') -and ($script:lastRes -eq 'https://management.azure.com') -and $ok.ok)
$bad = Invoke-AzRest -Method GET -Url 'https://graph.microsoft.com/v1.0/missing' -AllowFail
Assert 'AzRest AllowFail returns AzFailed with the HTTP code' ((Test-AzFailed $bad) -and $bad.ExitCode -eq 404 -and $bad.Error -match 'ResourceNotFound')
$threw = $false; try { Invoke-AzRest -Method GET -Url 'https://graph.microsoft.com/v1.0/missing' } catch { $threw = $true }
Assert 'AzRest throws without AllowFail' $threw
Remove-Item Function:\Invoke-BearerRest
. (Join-Path $probeRoot 'lib/ProbeCommon.ps1'); Set-TempPaths

# ---- SQL SID helper (client ID as a GUID in SQL byte order)
$sid = ConvertTo-SqlSidLiteral -ClientId '00112233-4455-6677-8899-aabbccddeeff'
Assert 'SQL SID literal is the mixed-endian GUID byte string' ($sid -eq '0x33221100554477668899AABBCCDDEEFF') $sid

# ---- DPAPI secret store round trip (Windows only)
if ($IsWindows) {
    $p = Set-ProbeSecret -Name 'cs22t05-selftest' -Value 'Aa1!selftest-value'
    Assert 'DPAPI file does not contain the plain secret' (-not (Get-Content $p -Raw).Contains('selftest-value'))
    Assert 'DPAPI round trip' ((Get-ProbeSecret -Name 'cs22t05-selftest') -eq 'Aa1!selftest-value')
    Assert 'DPAPI removal' ((Remove-ProbeSecret -Name 'cs22t05-selftest') -and -not (Test-Path $p))
}

# ---- D5: state is rebuilt from resource reads even when a child resource is missing (the G0 case: all but one resource exist)
$null = Initialize-ProbeRun -NotifyEmail 'a@b.invalid'
$n = Get-StateValue 'names'
Assert 'names include network, job, workspace; evidence account = host storage' (($n.vnet -like 'vnet-cs22p-*') -and $n.job -and $n.opsUami -and $n.law -and ($n.stImm -eq $n.stFunc) -and $n.suffix)
$script:fake = @{
    "Microsoft.Web/sites/$($n.func)" = @{ properties = @{ defaultHostName = 'f.azurewebsites.net' }; identity = @{ principalId = 'p-func' } }
    "Microsoft.ManagedIdentity/userAssignedIdentities/$($n.verifierUami)" = @{ properties = @{ clientId = 'c-ver'; principalId = 'p-ver' } }
    "Microsoft.ManagedIdentity/userAssignedIdentities/$($n.opsUami)" = @{ id = '/subs/x/ops'; properties = @{ clientId = 'c-ops'; principalId = 'p-ops' } }
    "Microsoft.ContainerRegistry/registries/$($n.acr)" = @{ properties = @{ loginServer = 'acr.azurecr.io' } }
    "Microsoft.App/containerApps/$($n.ca)" = @{ properties = @{ configuration = @{ ingress = @{ fqdn = 'echo.example.io' } } }; identity = @{ principalId = 'p-echo' } }
    "Microsoft.App/managedEnvironments/$($n.cae)" = @{ properties = @{ staticIp = '1.2.3.4'; defaultDomain = 'x.io' } }
    "Microsoft.App/jobs/$($n.job)" = @{ id = '/subs/x/job' }
    "Microsoft.KeyVault/vaults/$($n.kv)" = @{ properties = @{ vaultUri = "https://$($n.kv).vault.azure.net/" } }
    "Microsoft.Sql/servers/$($n.sql)" = @{ properties = @{} }
    "Microsoft.Storage/storageAccounts/$($n.stFunc)" = @{ id = '/subs/x/st' }
    "Microsoft.CognitiveServices/accounts/$($n.ai)" = @{ properties = @{} }
    # the signing key resource is MISSING (a failed child operation): state must still be written for everything else
}
function Get-ProbeResource { param($Path, $ApiVersion) if ($script:fake.ContainsKey($Path)) { return ([pscustomobject]($script:fake[$Path] | ConvertTo-Json -Depth 6 | ConvertFrom-Json)) } return $null }
$sync = Sync-ProbeState
Assert 'D5 partial failure still writes funcHost' ((Get-StateValue 'azure.funcHost') -eq 'f.azurewebsites.net')
Assert 'D5 core ready although the key is missing; the miss is listed' ($sync.coreReady -and ($sync.missing -contains 'keyId'))
Assert 'D5 ops identity and job recorded' (((Get-StateValue 'azure.opsClientId') -eq 'c-ops') -and ((Get-StateValue 'azure.opsJobId') -eq '/subs/x/job'))
Assert 'D5 Test-ProbeInfraReady true' (Test-ProbeInfraReady)
Remove-Item Function:\Get-ProbeResource

# ---- ops-runner wrapper with mocked ARM and Log Analytics
Set-StateValue -Path 'azure.opsImage' -Value 'acr.azurecr.io/probe-echo:v2'
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail)
    if ($Method -eq 'POST' -and $Url -like '*/start?*') { $script:startBody = $Body; return [pscustomobject]@{ name = 'job-exec1'; id = '/x/executions/job-exec1' } }
    if ($Url -like '*/executions/job-exec1*') { return [pscustomobject]@{ properties = [pscustomobject]@{ status = 'Succeeded'; startTime = (Get-Date).ToUniversalTime().AddSeconds(30).ToString('o'); endTime = (Get-Date).ToUniversalTime().AddSeconds(50).ToString('o') } } }
    return $null }
function Get-ProbeLogRows { param($Corr) return @("OPS[$Corr] LOG mode started", "OPS[$Corr] RESULT {""ok"":true,""mode"":""ping"",""identity"":{""oid"":""x""}}") }
function Start-Sleep { param($Seconds, $Milliseconds) }
$ops = Invoke-OpsRunner -Mode ping -Env @{ OPS_X = 'y' } -TimeoutSeconds 30
Assert 'ops-runner result parsed' ($ops.ok -and $ops.result.mode -eq 'ping' -and $ops.status -eq 'Succeeded')
$c0 = $script:startBody.template.containers[0]
Assert 'ops-runner start body carries image, command, mode and env' (($c0.image -eq 'acr.azurecr.io/probe-echo:v2') -and (@($c0.env | Where-Object { $_.name -eq 'OPS_MODE' -and $_.value -eq 'ping' }).Count -eq 1) -and (@($c0.env | Where-Object { $_.name -eq 'OPS_X' }).Count -eq 1))
Assert 'ops-runner reports the start latency' ($null -ne $ops.requestToStartSec)
Remove-Item Function:\Start-Sleep, Function:\Invoke-AzRest, Function:\Get-ProbeLogRows

Write-Host "`nSelf-test: $pass passed, $fail failed" -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
exit $(if ($fail) { 1 } else { 0 })
