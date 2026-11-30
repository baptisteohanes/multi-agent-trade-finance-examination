#requires -Version 7.0
<#
.SYNOPSIS  PR-09 step-up and smoke authentication; decides the gate-signing method BEFORE the implementation.
.DESCRIPTION
    1. Password flow (ROPC) for the probe user against the optional tf-demo-smoke public client (password read from the DPAPI-protected local file into memory only; Key Vault is private
       in this shape and never holds it). The sandbox tenant enforces MFA on writes and may enforce it on sign-in; the error codes are recorded, never the password or tokens.
    2. Interactive authorization-code + PKCE with prompt=login (loopback listener, opens a browser for the OPERATOR, who is an interactive MFA user and is present): the access token must carry
       auth_time and be fresh; the `amr` claims (for example `mfa`) are recorded. Skip with -SkipInteractive (result stays pending).
    3. If the password flow failed, an unattended scripted-browser sign-in is tried with -TryScriptedBrowser (needs Playwright, which this script does NOT install).
    G0 records signingMethod = password-flow | scripted-browser | recorded-interactive. If both automatic methods fail, gate scenarios are evidenced by recorded
    interactive runs, never skipped silently.
#>
[CmdletBinding()]
param([switch]$SkipInteractive, [switch]$TryScriptedBrowser, [int]$InteractiveTimeoutSeconds = 240, [string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$acct = Connect-ProbeContext -TenantId $TenantId
if (-not (Get-StateValue 'entra.probeUserOid')) { $null = Write-ProbeResult -Id 'PR-09' -Status blocked -Verdict 'Probe user and apps do not exist yet (provisioning stage).'; return }
$tenant = $acct.tenantId
$smoke = Get-StateValue 'entra.smokeAppId'
$wbAud = Get-StateValue 'entra.workbenchAudience'
$upn = Get-StateValue 'entra.probeUserUpn'
$az = Get-StateValue 'azure'
$scope = "$wbAud/access_as_user openid"
$tokenUrl = "https://login.microsoftonline.com/$tenant/oauth2/v2.0/token"

function Get-JwtClaims {
    param([string]$Jwt)
    $p = $Jwt.Split('.')[1].Replace('-', '+').Replace('_', '/')
    switch ($p.Length % 4) { 2 { $p += '==' } 3 { $p += '=' } }
    return ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($p)) | ConvertFrom-Json -AsHashtable)
}
function Get-SafeClaims {
    param([string]$Jwt)
    if (-not $Jwt) { return $null }
    $c = Get-JwtClaims $Jwt
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $authTime = if ($c.ContainsKey('auth_time')) { [long]$c['auth_time'] } else { $null }
    return @{
        aud = $c['aud']; ver = $c['ver']; roles = $c['roles']; amr = $c['amr']; claimNames = @($c.Keys | Sort-Object)
        authTimePresent = $c.ContainsKey('auth_time'); authTimeAgeSeconds = $(if ($authTime) { $now - $authTime } else { $null })
    }
}
function Get-ErrorSummary {
    param($Resp)
    $codes = Get-Prop $Resp 'error_codes' @()
    $desc = [string](Get-Prop $Resp 'error_description' '')
    $first = ($desc -split "`r?`n")[0]
    $mfa = ($codes -contains 50076) -or ($codes -contains 50074) -or ($codes -contains 50158)
    $ca = ($codes -contains 53000) -or ($codes -contains 53003) -or ($codes -contains 53002)
    return @{ error = (Get-Prop $Resp 'error'); errorCodes = $codes; mfaRequired = [bool]$mfa; conditionalAccessBlock = [bool]$ca; description = (Hide-Secrets $first) }
}

# ---------------------------------------------------------------- 1. password flow
$ropc = @{ attempted = $true }
$pw = $null
try {
    $pw = Get-ProbeSecret -Name (Get-StateValue 'entra.probeUserSecretName')
    if (-not $pw) { throw 'The probe user password is not in the local DPAPI-protected store (created at provisioning on this machine and by this Windows user).' }
    $resp = Invoke-RestMethod -Method POST -Uri $tokenUrl -SkipHttpErrorCheck -StatusCodeVariable sc -ContentType 'application/x-www-form-urlencoded' `
        -Body @{ client_id = $smoke; grant_type = 'password'; username = $upn; password = $pw; scope = $scope }
    $ropc.httpStatus = $sc
    if ($sc -eq 200 -and (Get-Prop $resp 'access_token')) {
        $ropc.ok = $true; $ropc.accessToken = Get-SafeClaims $resp.access_token
        $ropc.roleClaimPresent = [bool]($ropc.accessToken.roles)
        $ropc.idToken = Get-SafeClaims (Get-Prop $resp 'id_token')
    }
    else { $ropc.ok = $false; $ropc.failure = Get-ErrorSummary $resp }
}
catch { $ropc.ok = $false; $ropc.failure = @{ error = (Hide-Secrets $_.Exception.Message) } }
finally { $pw = $null }

# ---------------------------------------------------------------- 2. interactive prompt=login (operator signs in)
$inter = @{ attempted = (-not $SkipInteractive) }
if (-not $SkipInteractive) {
    $listener = $null
    try {
        $port = Get-Random -Minimum 49200 -Maximum 65000
        $listener = [System.Net.HttpListener]::new(); $listener.Prefixes.Add("http://localhost:$port/"); $listener.Start()
        $verBytes = New-Object byte[] 48; [Security.Cryptography.RandomNumberGenerator]::Fill($verBytes)
        $b64u = { param([byte[]]$b) [Convert]::ToBase64String($b).TrimEnd('=').Replace('+', '-').Replace('/', '_') }
        $verifier = & $b64u $verBytes
        $challenge = & $b64u ([Security.Cryptography.SHA256]::HashData([Text.Encoding]::ASCII.GetBytes($verifier)))
        $stBytes = New-Object byte[] 16; [Security.Cryptography.RandomNumberGenerator]::Fill($stBytes); $state = & $b64u $stBytes
        $redirect = "http://localhost:$port"
        $q = @{ client_id = $smoke; response_type = 'code'; redirect_uri = $redirect; response_mode = 'query'; scope = $scope; prompt = 'login'; state = $state; code_challenge = $challenge; code_challenge_method = 'S256' }
        $url = "https://login.microsoftonline.com/$tenant/oauth2/v2.0/authorize?" + (($q.GetEnumerator() | ForEach-Object { "$($_.Key)=$([uri]::EscapeDataString($_.Value))" }) -join '&')
        Write-Host ''
        Write-Host 'A browser window opens: sign in as YOURSELF (the operator); the password prompt is forced by prompt=login. Close the tab afterwards.' -ForegroundColor Yellow
        try { Start-Process $url } catch { Write-Host "Open this URL manually: $url" }
        $task = $listener.GetContextAsync()
        if (-not $task.Wait($InteractiveTimeoutSeconds * 1000)) { throw "No sign-in completed within $InteractiveTimeoutSeconds s." }
        $ctx = $task.Result
        $code = $ctx.Request.QueryString['code']; $gotState = $ctx.Request.QueryString['state']; $err = $ctx.Request.QueryString['error']
        $html = [Text.Encoding]::UTF8.GetBytes('<html><body>CS22 probe: sign-in received. You can close this tab.</body></html>')
        $ctx.Response.OutputStream.Write($html, 0, $html.Length); $ctx.Response.Close()
        if ($err) { throw "Authorization error: $err" }
        if ($gotState -ne $state) { throw 'State mismatch.' }
        $tok = Invoke-RestMethod -Method POST -Uri $tokenUrl -SkipHttpErrorCheck -StatusCodeVariable sc2 -ContentType 'application/x-www-form-urlencoded' `
            -Body @{ client_id = $smoke; grant_type = 'authorization_code'; code = $code; redirect_uri = $redirect; code_verifier = $verifier; scope = $scope }
        if ($sc2 -ne 200) { $inter.ok = $false; $inter.failure = Get-ErrorSummary $tok }
        else {
            $inter.ok = $true; $inter.accessToken = Get-SafeClaims $tok.access_token; $inter.idToken = Get-SafeClaims (Get-Prop $tok 'id_token')
            $age = $inter.accessToken.authTimeAgeSeconds
            $inter.accessTokenFreshWithin300s = ($null -ne $age -and $age -le 300)
        }
    }
    catch { $inter.ok = $false; $inter.failure = @{ error = (Hide-Secrets $_.Exception.Message) } }
    finally { if ($listener) { $listener.Close() } }
}

# ---------------------------------------------------------------- 3. scripted browser (only when the password flow failed)
$scripted = @{ attempted = $false }
if ($TryScriptedBrowser -and -not $ropc.ok) {
    $scripted.attempted = $true
    try {
        $py = Get-ProbePython
        $env:PROBE_USER_PASSWORD = Get-ProbeSecret -Name (Get-StateValue 'entra.probeUserSecretName')
        $o = & $py (Join-Path $script:ProbeRoot 'tools/scripted_signin.py') --tenant $tenant --client-id $smoke --scope $scope --upn $upn 2>&1
        $line = $o | Where-Object { $_ -like '{*' } | Select-Object -Last 1
        $scripted.result = if ($line) { $line | ConvertFrom-Json -AsHashtable } else { @{ output = (Hide-Secrets ($o -join ' ')) } }
        $scripted.ok = [bool](Get-Prop $scripted.result 'ok' $false)
    }
    catch { $scripted.ok = $false; $scripted.error = (Hide-Secrets $_.Exception.Message) }
    finally { Remove-Item Env:PROBE_USER_PASSWORD -ErrorAction SilentlyContinue }
}

# ---------------------------------------------------------------- decision
$signingMethod = if ($ropc.ok) { 'password-flow' } elseif ($scripted.ContainsKey('ok') -and $scripted.ok) { 'scripted-browser' } else { 'recorded-interactive' }
Set-StateValue -Path 'azure.signingMethod' -Value $signingMethod
$authTimeAccess = $inter.ContainsKey('ok') -and $inter.ok -and $inter.accessToken.authTimePresent
$authTimeId = $inter.ContainsKey('ok') -and $inter.ok -and $inter.idToken -and $inter.idToken.authTimePresent
$amr = if ($inter.ContainsKey('ok') -and $inter.ok) { @($inter.accessToken.amr) } else { @() }
$mfaObserved = [bool]($amr -contains 'mfa')
Set-StateValue -Path 'azure.operatorInteractiveMfa' -Value @{ interactiveStepRan = [bool]($inter.ContainsKey('ok')); amr = $amr; mfaObserved = $mfaObserved }
$ev = @{
    signingMethod = $signingMethod; passwordFlow = $ropc; interactivePromptLogin = $inter; scriptedBrowser = $scripted
    operatorInteractiveMfa = @{ operatorPresent = (-not $SkipInteractive); amr = $amr; mfaObserved = $mfaObserved
        signingApproach = 'The deployment identity and the demo signer are the interactive MFA operator: a fresh prompt=login sign-in (auth_time within 300 s) is the step-up evidence; unattended password flow is expected to fail under MFA.' }
    tenantNote = 'The sandbox tenant may enforce MFA or Conditional Access; mfaRequired / conditionalAccessBlock show whether that blocked the password flow.'
    stepUpFallback = 'If auth_time is missing from the access token, forward and validate the ID-token auth_time instead.'
    labelNote = 'prompt=login re-authentication shows the step-up pattern; it does not prove MFA or a production authentication assurance level.'
}
if ($SkipInteractive) {
    $null = Write-ProbeResult -Id 'PR-09' -Status pending -Verdict "Interactive prompt=login test skipped; signing method so far: $signingMethod. Re-run without -SkipInteractive." -Evidence $ev
}
elseif ($authTimeAccess -and $inter.accessTokenFreshWithin300s -and $signingMethod -ne 'recorded-interactive') {
    $null = Write-ProbeResult -Id 'PR-09' -Status pass -Verdict "prompt=login access token carries a fresh auth_time; signingMethod = $signingMethod." -Evidence $ev
}
elseif (($authTimeAccess -or $authTimeId) -and $signingMethod -eq 'recorded-interactive') {
    $null = Write-ProbeResult -Id 'PR-09' -Status fallback -Verdict 'auth_time works, but neither the password flow nor an unattended browser can sign in (MFA/Conditional Access?): gate scenarios are evidenced by recorded interactive runs, never skipped silently. signingMethod = recorded-interactive.' -Evidence $ev -Fallback 'recorded-interactive'
}
elseif (-not $authTimeAccess -and $authTimeId) {
    $null = Write-ProbeResult -Id 'PR-09' -Status fallback -Verdict "auth_time is only in the ID token: forward and validate the ID-token auth_time (step-up fallback). signingMethod = $signingMethod." -Evidence $ev -Fallback 'ID-token auth_time forwarded and validated'
}
else {
    $null = Write-ProbeResult -Id 'PR-09' -Status fail -Verdict 'No auth_time claim could be obtained after prompt=login (or the interactive step did not complete). Step-up cannot be proven yet.' -Evidence $ev -OnFailure 'Step-up fallback: ID-token auth_time forwarded and validated; if still absent, return to the user.'
}
