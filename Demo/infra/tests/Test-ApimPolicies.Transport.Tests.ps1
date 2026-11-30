#requires -Version 7.0
<#
.SYNOPSIS
    Offline unit tests (DEV-057) for the ARM transport and the error classifier of Test-ApimPolicies.ps1. Exit 0 = all pass.
.DESCRIPTION
    Loads the helper sections of Test-ApimPolicies.ps1 (from "# --- constants" to "# --- main") without running its main
    block, stubs Invoke-Az (no az call, no sign-in, no Azure), and serves scripted ARM-like responses from a loopback
    HttpListener on http://localhost:<free port>/. Proves:
      - a 2xx body that starts with a UTF-8 BOM decodes and parses (the az 2.93 crash case is gone: no az in the data path);
      - az crash text (UnicodeEncodeError traceback, no HTTP status) is classified probe-error / PROBE-ERROR, never refused;
      - a 400 ValidationError (BOM-prefixed) stays refused / FAIL with line and position;
      - 401 refreshes the token once; 429 / 5xx are retried; 403, 5xx after retries and a non-ARM 4xx are PROBE-ERROR;
      - the token is cached, refreshed near expiry, sent as a bearer header and redacted from messages.
    Run: pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.Transport.Tests.ps1
#>
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# --- load the helpers of the script under test -------------------------------------------------------------------------
$target = Join-Path $PSScriptRoot 'Test-ApimPolicies.ps1'
$src = [System.IO.File]::ReadAllText($target)
$i = $src.IndexOf('# --- constants'); $j = $src.IndexOf('# --- main')
if ($i -lt 0 -or $j -le $i) { throw "section markers not found in $target" }
$SubscriptionId = '00000000-0000-0000-0000-000000000000'
$PlaceholderValues = @{}
. ([scriptblock]::Create($src.Substring($i, $j - $i).Replace('$PSScriptRoot', "'" + $PSScriptRoot.Replace("'", "''") + "'")))
$script:ArmRetryBaseSeconds = 0

# --- az stub (replaces the real Invoke-Az loaded above) -----------------------------------------------------------------
$script:AzMode = 'ok'          # ok | crash
$script:AzTokenCalls = 0
$CrashText = @'
Traceback (most recent call last):
  File "D:\a\_work\1\s\build_scripts\windows\artifacts\cli\Lib\site-packages\knack\cli.py", line 233, in invoke
  File "encodings\cp1252.py", line 19, in encode
UnicodeEncodeError: 'charmap' codec can't encode character '\ufeff' in position 0: character maps to <undefined>
'@
function Invoke-Az([string[]]$Arguments) {
    if ($Arguments[0] -eq 'cloud') { return [pscustomobject]@{ ExitCode = 0; Stdout = 'https://management.azure.com/'; Stderr = '' } }
    if ($Arguments[0] -eq 'account' -and $Arguments[1] -eq 'get-access-token') {
        if ($script:AzMode -eq 'crash') { return [pscustomobject]@{ ExitCode = 1; Stdout = ''; Stderr = $CrashText } }
        $script:AzTokenCalls++
        $exp = [DateTimeOffset]::UtcNow.AddHours(1).ToUnixTimeSeconds()
        return [pscustomobject]@{ ExitCode = 0; Stdout = ('{{"accessToken":"unit-test-token-{0}","expires_on":{1},"tokenType":"Bearer"}}' -f $script:AzTokenCalls, $exp); Stderr = '' }
    }
    throw "unexpected az call in unit test: $($Arguments -join ' ')"
}

# --- assertions ---------------------------------------------------------------------------------------------------------
$script:Failed = 0; $script:Passed = 0
function Assert([string]$Name, [bool]$Condition, [string]$Detail = '') {
    if ($Condition) { $script:Passed++; Write-Host "  PASS  $Name" }
    else { $script:Failed++; Write-Host "  FAIL  $Name$(if ($Detail) { " :: $Detail" })" }
}

$Bom = [byte[]](0xEF, 0xBB, 0xBF)
$Val400 = '{"error":{"code":"ValidationError","message":"One or more fields contain incorrect values:","details":[{"code":"ValidationError","target":"validate-azure-ad-token","message":"Error in element ''validate-azure-ad-token'' on line 25, position 31: The explicit expression block is missing a closing \")\" character"}]}}'
$Ok201 = '{"id":"/subscriptions/x/policies/policy","type":"Microsoft.ApiManagement/service/apis/policies","name":"policy","properties":{"format":"rawxml","value":"<policies />"}}'

Write-Host 'pure helpers'
$dec = ConvertFrom-ArmBytes ([byte[]]($Bom + [System.Text.Encoding]::UTF8.GetBytes($Ok201)))
Assert 'BOM body: decoded text has no leading U+FEFF' ($dec.Length -gt 0 -and $dec[0] -eq '{')
$parsed = $null; try { $parsed = $dec | ConvertFrom-Json } catch { }
Assert 'BOM body: decoded text parses as JSON' ($null -ne $parsed -and $parsed.properties.format -eq 'rawxml')
Assert 'empty body decodes to empty string' ((ConvertFrom-ArmBytes ([byte[]]@())) -eq '')
Assert 'non-ASCII survives decoding' ((ConvertFrom-ArmBytes ([byte[]]($Bom + [System.Text.Encoding]::UTF8.GetBytes('{"m":"é"}')))) -eq '{"m":"é"}')

$azRestCrash = [pscustomobject]@{ Ok = $false; NotFound = $false; Status = $null; Json = $null; Body = ''; Stderr = $CrashText; TransportError = $CrashText }
Assert 'az crash text (no HTTP status) -> probe-error' ((Get-ArmOutcome $azRestCrash) -eq 'probe-error')
Assert 'az crash text with a 400 status but no ARM body -> probe-error' ((Get-ArmOutcome ([pscustomobject]@{ Status = 400; Body = $CrashText })) -eq 'probe-error')
Assert 'null response -> probe-error' ((Get-ArmOutcome $null) -eq 'probe-error')
Assert '201 -> saved' ((Get-ArmOutcome ([pscustomobject]@{ Status = 201; Body = $dec })) -eq 'saved')
Assert '400 ValidationError -> refused' ((Get-ArmOutcome ([pscustomobject]@{ Status = 400; Body = $Val400 })) -eq 'refused')
Assert '403 AuthorizationFailed -> probe-error' ((Get-ArmOutcome ([pscustomobject]@{ Status = 403; Body = '{"error":{"code":"AuthorizationFailed","message":"x"}}' })) -eq 'probe-error')
Assert '503 -> probe-error' ((Get-ArmOutcome ([pscustomobject]@{ Status = 503; Body = '{"error":{"code":"ServiceUnavailable","message":"x"}}' })) -eq 'probe-error')
Assert '429 -> probe-error' ((Get-ArmOutcome ([pscustomobject]@{ Status = 429; Body = '{"error":{"code":"TooManyRequests","message":"x"}}' })) -eq 'probe-error')
$ve = ConvertFrom-ArmError $Val400
Assert 'ValidationError: code, category expression, line 25, position 31' ($ve.code -eq 'ValidationError' -and $ve.category -eq 'expression' -and $ve.line -eq 25 -and $ve.position -eq 31) "$($ve.code) $($ve.category) $($ve.line) $($ve.position)"
foreach ($ex in 'pass', 'fail', 'diag') { Assert "probe-error -> PROBE-ERROR for expectation $ex" ((Get-ResultStatus $ex 'probe-error' $null) -eq 'PROBE-ERROR') }
Assert 'expect-fail refused with expression error -> PASS' ((Get-ResultStatus 'fail' 'refused' $ve) -eq 'PASS')
Assert 'expect-pass refused -> FAIL' ((Get-ResultStatus 'pass' 'refused' $ve) -eq 'FAIL')
Assert 'expect-pass saved -> PASS' ((Get-ResultStatus 'pass' 'saved' $null) -eq 'PASS')
Assert 'expect-fail saved -> FAIL' ((Get-ResultStatus 'fail' 'saved' $null) -eq 'FAIL')
Assert 'diag saved -> INFO-SAVED, refused -> INFO-REFUSED' ((Get-ResultStatus 'diag' 'saved' $null) -eq 'INFO-SAVED' -and (Get-ResultStatus 'diag' 'refused' $ve) -eq 'INFO-REFUSED')
Assert 'tier refusal -> SKIPPED-TIER' ((Get-ResultStatus 'pass' 'refused' ([ordered]@{ category = 'tier' })) -eq 'SKIPPED-TIER')
$red = Protect-Text 'Authorization: Bearer abc.def-ghi_jkl {"accessToken": "xyz123"} eyJhbGciOi.eyJzdWIiOi.sig'
Assert 'Protect-Text redacts Bearer, accessToken and JWT shapes' ($red -notmatch 'abc\.def|xyz123|eyJhbGciOi') $red

Write-Host 'token cache'
$script:AzMode = 'ok'; $script:AzTokenCalls = 0; $script:Arm.Token = $null
$t1 = Get-ArmToken; $t2 = Get-ArmToken
Assert 'token fetched once and cached' ($t1 -eq $t2 -and $script:AzTokenCalls -eq 1)
$script:Arm.ExpiresUtc = [DateTime]::UtcNow.AddMinutes(2)
$t3 = Get-ArmToken
Assert 'token refreshed when within 5 min of expiry' ($t3 -ne $t1 -and $script:AzTokenCalls -eq 2)
Assert 'expiry parsed from expires_on' ($script:Arm.ExpiresUtc -gt [DateTime]::UtcNow.AddMinutes(50))

# --- loopback server ----------------------------------------------------------------------------------------------------
$tcp = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0); $tcp.Start(); $port = $tcp.LocalEndpoint.Port; $tcp.Stop()
$listener = [System.Net.HttpListener]::new(); $listener.Prefixes.Add("http://localhost:$port/"); $listener.Start()
$state = [hashtable]::Synchronized(@{})
$job = Start-ThreadJob -ArgumentList $listener, $state, $Val400, $Ok201 -ScriptBlock {
    param($L, $S, $Val400, $Ok201)
    $bom = [byte[]](0xEF, 0xBB, 0xBF)
    while ($L.IsListening) {
        try { $ctx = $L.GetContext() } catch { break }
        try {
            $req = $ctx.Request; $res = $ctx.Response
            $path = $req.Url.AbsolutePath; $m = $req.HttpMethod
            $key = "$m $path"; $n = [int]$S["count:$key"] + 1; $S["count:$key"] = $n
            $S['lastAuth'] = [string]$req.Headers['Authorization']
            $rb = [System.IO.MemoryStream]::new(); $req.InputStream.CopyTo($rb); $S["body:$key"] = $rb.ToArray()
            $status = 200; $body = '{}'; $useBom = $false; $ctype = 'application/json; charset=utf-8'; $extra = @{}
            if ($path -eq '/bom201') { $status = 201; $useBom = $true; $body = $Ok201 }
            elseif ($path -eq '/v400') { $status = 400; $useBom = $true; $body = $Val400 }
            elseif ($path -eq '/r429') { if ($n -eq 1) { $status = 429; $extra['Retry-After'] = '0'; $body = '{"error":{"code":"TooManyRequests","message":"slow"}}' } }
            elseif ($path -eq '/e500') { $status = 500; $body = '{"error":{"code":"InternalServerError","message":"boom"}}' }
            elseif ($path -eq '/h403') { $status = 403; $body = '{"error":{"code":"AuthorizationFailed","message":"denied"}}' }
            elseif ($path -eq '/r401') { if ($n -eq 1) { $status = 401; $body = '{"error":{"code":"ExpiredAuthenticationToken","message":"expired"}}' } }
            elseif ($path -eq '/html400') { $status = 400; $ctype = 'text/html'; $body = '<html><body>proxy error</body></html>' }
            elseif ($path -match '^/svc-(\w+)/apis/[^/]+/policies/policy$') {
                $svc = $Matches[1]
                if ($m -eq 'PUT') {
                    switch ($svc) { 'bom' { $status = 201; $useBom = $true; $body = $Ok201 } 'val' { $status = 400; $useBom = $true; $body = $Val400 } 'e503' { $status = 503; $body = '{"error":{"code":"ServiceUnavailable","message":"busy"}}' } }
                }
                else { $status = 200; $useBom = $true; $body = $Ok201 }
            }
            elseif ($path -match '^/svc-\w+/apis/[^/]+$') { $status = @{ PUT = 201; GET = 200; DELETE = 200 }[$m] }
            else { $status = 404; $body = '{"error":{"code":"NotFound","message":"no route"}}' }
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($body)
            if ($useBom) { $bytes = [byte[]]($bom + $bytes) }
            $res.StatusCode = $status; $res.ContentType = $ctype
            foreach ($h in $extra.Keys) { $res.Headers.Add($h, $extra[$h]) }
            $res.ContentLength64 = $bytes.Length; $res.OutputStream.Write($bytes, 0, $bytes.Length)
        }
        catch { $S['serverError'] = $_.Exception.Message }
        finally { try { $ctx.Response.Close() } catch { } }
    }
}
$base = "http://localhost:$port"
try {
    Write-Host "loopback ARM ($base)"
    $script:Arm.Token = $null; $script:AzTokenCalls = 0

    $r = Invoke-Arm PUT "$base/bom201" @{ properties = @{ format = 'rawxml'; value = '<policies />' } }
    Assert '201 + BOM body: Ok, Status 201, Json parsed, outcome saved' ($r.Ok -and $r.Status -eq 201 -and $r.Json.properties.format -eq 'rawxml' -and (Get-ArmOutcome $r) -eq 'saved') "$($r.Status) $($r.Stderr)"
    Assert 'bearer token sent in the Authorization header' ($state['lastAuth'] -eq 'Bearer unit-test-token-1')
    $sent = [byte[]]$state['body:PUT /bom201']
    Assert 'request body is UTF-8 JSON without BOM' ($sent.Length -gt 0 -and $sent[0] -eq [byte][char]'{')

    $r = Invoke-Arm PUT "$base/v400" @{ properties = @{ format = 'rawxml'; value = 'x' } }
    $e = ConvertFrom-ArmError $r.Body
    Assert '400 ValidationError + BOM: refused, line 25 position 31, single attempt' ((Get-ArmOutcome $r) -eq 'refused' -and $e.line -eq 25 -and $e.position -eq 31 -and $r.Attempts -eq 1) "$($r.Status) $($e.line) $($e.position) attempts=$($r.Attempts)"

    $r = Invoke-Arm GET "$base/r429"
    Assert '429 then 200: retried, Ok after 2 attempts' ($r.Ok -and $r.Attempts -eq 2) "attempts=$($r.Attempts) status=$($r.Status)"

    $r = Invoke-Arm GET "$base/e500"
    Assert '500 x3: probe-error after 3 attempts' ((Get-ArmOutcome $r) -eq 'probe-error' -and $r.Attempts -eq 3 -and [int]$state['count:GET /e500'] -eq 3) "attempts=$($r.Attempts)"

    $r = Invoke-Arm GET "$base/h403"
    Assert '403: probe-error, not retried' ((Get-ArmOutcome $r) -eq 'probe-error' -and $r.Attempts -eq 1)

    $r = Invoke-Arm GET "$base/html400"
    Assert '400 without an ARM error body: probe-error' ((Get-ArmOutcome $r) -eq 'probe-error')

    $calls = $script:AzTokenCalls
    $r = Invoke-Arm GET "$base/r401"
    Assert '401: token refreshed once, then Ok' ($r.Ok -and $script:AzTokenCalls -eq $calls + 1) "status=$($r.Status) tokenCalls=$($script:AzTokenCalls)"

    $r = Invoke-Arm GET "$base/nothing-here"
    Assert '404: NotFound' ($r.NotFound -and -not $r.Ok)

    $closed = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0); $closed.Start(); $cport = $closed.LocalEndpoint.Port; $closed.Stop()
    $r = Invoke-Arm GET "http://localhost:$cport/x" -Retries 1
    Assert 'connection refused: TransportError, probe-error' ($null -eq $r.Status -and $r.TransportError -and (Get-ArmOutcome $r) -eq 'probe-error')

    $script:AzMode = 'crash'; $script:Arm.Token = $null
    $r = Invoke-Arm PUT "$base/bom201" @{ x = 1 } -Retries 1
    Assert 'az crash while getting the token: probe-error, crash text kept in Stderr, never refused' ((Get-ArmOutcome $r) -eq 'probe-error' -and $r.Stderr -match 'UnicodeEncodeError' -and $null -eq $r.Status)
    $script:AzMode = 'ok'

    Write-Host 'Test-OnePolicy end to end (loopback)'
    $tmpDir = Join-Path ([System.IO.Path]::GetTempPath()) "apim-probe-unit-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
    New-Item -ItemType Directory -Path $tmpDir | Out-Null
    try {
        $pf = Join-Path $tmpDir 'unit.policy.xml'
        [System.IO.File]::WriteAllText($pf, "<policies>`n  <inbound>`n    <base />`n  </inbound>`n</policies>`n")
        $an = Get-PolicyAnalysis (Get-Item $pf)
        $ff = Join-Path $tmpDir 'unit.expect-fail.xml'; Copy-Item $pf $ff
        $anFail = Get-PolicyAnalysis (Get-Item $ff)

        $res = Test-OnePolicy $an "$base/svc-bom" 1
        Assert 'BOM 201 policy save -> PASS, httpStatus 201, read back 200, API deleted' ($res.status -eq 'PASS' -and $res.httpStatus -eq 201 -and $res.readBackStatus -eq 200 -and $res.cleanup -like 'deleted*') "$($res.status) $($res.httpStatus) $($res.readBackStatus) $($res.cleanup) $($res.error | ConvertTo-Json -Compress)"

        $res = Test-OnePolicy $an "$base/svc-val" 2
        Assert '400 ValidationError -> FAIL with line 25 / position 31 (category expression)' ($res.status -eq 'FAIL' -and $res.error.code -eq 'ValidationError' -and $res.error.line -eq 25 -and $res.error.position -eq 31 -and $res.error.category -eq 'expression')
        $res = Test-OnePolicy $anFail "$base/svc-val" 3
        Assert 'expect-fail + 400 ValidationError -> PASS' ($res.status -eq 'PASS')

        $res = Test-OnePolicy $an "$base/svc-e503" 4
        Assert '503 x3 on the policy PUT -> PROBE-ERROR (category probe), not FAIL' ($res.status -eq 'PROBE-ERROR' -and $res.error.category -eq 'probe' -and $res.attempts -eq 3)

        $script:AzMode = 'crash'; $script:Arm.Token = $null
        $res = Test-OnePolicy $anFail "$base/svc-bom" 5
        Assert 'az crash -> PROBE-ERROR even for an expect-fail fixture (a crash can never look like a refusal)' ($res.status -eq 'PROBE-ERROR' -and $res.outcome -eq 'probe-error')
        $script:AzMode = 'ok'
    }
    finally { Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue }
    if ($state.ContainsKey('serverError')) { Assert 'loopback server had no internal error' $false ([string]$state['serverError']) }
}
finally {
    $listener.Stop(); $listener.Close()
    $null = $job | Wait-Job -Timeout 10; $job | Remove-Job -Force
    $script:Arm.Token = $null
}

Write-Host ("{0} passed, {1} failed" -f $script:Passed, $script:Failed)
if ($script:Failed -gt 0) { exit 1 }
exit 0
