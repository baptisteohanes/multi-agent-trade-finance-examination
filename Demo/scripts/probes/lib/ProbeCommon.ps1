#requires -Version 7.0
<#
.SYNOPSIS
    Shared helpers for the CS22 phase-0 probe scripts. Dot-source this file; it defines functions only.
.DESCRIPTION
    - Tenant and subscription guard (explicit `az login --tenant`, abort on mismatch).
    - `az` / ARM / Graph wrappers that never print secrets.
    - Result writer (one machine-readable JSON per probe under out/results/).
    - Run state (non-secret names, endpoints, principal IDs) and the Entra object-ID manifest (security S7).
    No secret, key, token or password is ever written by these helpers. Evidence is passed through Hide-Secrets.
#>
Set-StrictMode -Version Latest

$script:ProbeRoot   = Split-Path -Parent $PSScriptRoot
$script:RepoRoot    = (Resolve-Path (Join-Path $script:ProbeRoot '../../..')).Path
$script:OutDir      = Join-Path $script:ProbeRoot 'out'
$script:ResultsDir  = Join-Path $script:OutDir 'results'
$script:StatePath   = Join-Path $script:OutDir 'state.json'
$script:ManifestPath = Join-Path $script:OutDir 'manifest.json'
$script:PackRoot    = Join-Path $script:ProbeRoot 'pack'

$script:AzCmdCache = $null
$script:TokenCache = @{}   # resource -> @{ token; exp }, in memory only, refreshed before expiry (never written anywhere)

# D6 (G0): on Windows `az` crashes with UnicodeEncodeError '\ufeff' when a REST response starts with a UTF-8 BOM and the console code page is cp1252.
# Force UTF-8 for the az child process; REST calls below do not go through `az rest` at all and strip the BOM themselves.
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

# SubscriptionId, PlanTenantId, TenantPrefix and TenantDomain come from the operator's settings (AZURE_SUBSCRIPTION_ID, AZURE_TENANT_ID, DEMO_TENANT_DOMAIN; process environment, then the azd
# environment file) through Demo/scripts/identity/DemoSettings.ps1. They resolve at FIRST READ: a missing value stops the reader with the `azd env set` command that fixes it.
. (Join-Path $PSScriptRoot '../../identity/DemoSettings.ps1')
$script:Const = New-DemoSettingsBag -Fixed @{
    Location       = 'swedencentral'
    ResourceGroup  = 'rg-cs22probe-sdc'
    Marker         = 'cs22-probe'
    ToolsAudience  = 'api://tf-agent-tools-demo'
    PlatformAudience = 'api://tf-platform-demo'
    WorkbenchAudience = 'api://tf-workbench-demo'
    ApimHourlyUsd  = 0.0658
    PrivateEndpointHourlyUsd = 0.01
    NatGatewayHourlyUsd = 0.05
} -Setting @{ SubscriptionId = 'AZURE_SUBSCRIPTION_ID'; PlanTenantId = 'AZURE_TENANT_ID'; TenantDomain = 'DEMO_TENANT_DOMAIN' } -Derived @{ TenantPrefix = { (Get-DemoSetting -Name 'AZURE_TENANT_ID' -Required).Substring(0, 8) } }

# ---------------------------------------------------------------------------------------------------------------
# Secret hygiene
# ---------------------------------------------------------------------------------------------------------------
function Hide-Secrets {
    <# Redacts JWTs, bearer values, SAS signatures, keys and password-like assignments from any string. #>
    param([AllowNull()][object]$Text)
    if ($null -eq $Text) { return $null }
    $s = [string]$Text
    $s = [regex]::Replace($s, 'eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*', '[redacted-jwt]')
    $s = [regex]::Replace($s, '(?i)(bearer\s+)[A-Za-z0-9._\-~+/=]{12,}', '$1[redacted]')
    $s = [regex]::Replace($s, '(?i)([?&;]sig=)[^&\s"'';]{6,}', '$1[redacted]')
    $s = [regex]::Replace($s, '(?i)("?(?:password|pwd|secret|clientsecret|accountkey|sharedaccesskey|primarykey|secondarykey|x-functions-key|ocp-apim-subscription-key)"?\s*[:=]\s*"?)[^",;\s]{4,}', '$1[redacted]')
    return $s
}

function ConvertTo-SafeJson {
    param([Parameter(Mandatory)][object]$Value, [int]$Depth = 20)
    $json = $Value | ConvertTo-Json -Depth $Depth
    return (Hide-Secrets $json)
}

# ---------------------------------------------------------------------------------------------------------------
# Output, state, manifest
# ---------------------------------------------------------------------------------------------------------------
function Initialize-ProbeOut {
    foreach ($d in @($script:OutDir, $script:ResultsDir, (Join-Path $script:OutDir 'fixtures'), (Join-Path $script:OutDir 'build'))) {
        if (-not (Test-Path $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    }
}

function Write-Step { param([string]$Message) Write-Host ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message) -ForegroundColor Cyan }
function Write-Warn { param([string]$Message) Write-Host ("[{0}] WARN {1}" -f (Get-Date -Format 'HH:mm:ss'), (Hide-Secrets $Message)) -ForegroundColor Yellow }

function Write-ProbeResult {
    <#
    .SYNOPSIS  Writes out/results/<Id>.json with status, evidence, timestamp and a plain-language verdict.
    .PARAMETER Status  pass | fail | fallback | blocked | pending | skipped | info
    #>
    param(
        [Parameter(Mandatory)][string]$Id,
        [Parameter(Mandatory)][ValidateSet('pass', 'fail', 'fallback', 'blocked', 'pending', 'skipped', 'info')][string]$Status,
        [Parameter(Mandatory)][string]$Verdict,
        [hashtable]$Evidence = @{},
        [string]$OnFailure = '',
        [string]$Fallback = ''
    )
    Initialize-ProbeOut
    $result = [ordered]@{
        schemaVersion = 1
        id            = $Id
        status        = $Status
        timestamp     = (Get-Date).ToUniversalTime().ToString('o')
        verdict       = $Verdict
        evidence      = $Evidence
        onFailure     = $OnFailure
        fallbackUsed  = $Fallback
        runId         = (Get-StateValue 'runId')
    }
    $json = ConvertTo-SafeJson $result
    $path = Join-Path $script:ResultsDir ("{0}.json" -f $Id)
    Set-Content -Path $path -Value $json -Encoding utf8
    $color = switch ($Status) { 'pass' { 'Green' } 'fallback' { 'Yellow' } 'info' { 'Gray' } 'pending' { 'Yellow' } 'skipped' { 'Gray' } default { 'Red' } }
    Write-Host ("[{0}] {1}: {2} - {3}" -f (Get-Date -Format 'HH:mm:ss'), $Id, $Status.ToUpper(), $Verdict) -ForegroundColor $color
    return $result
}

function Read-ProbeResult {
    param([Parameter(Mandatory)][string]$Id)
    $path = Join-Path $script:ResultsDir ("{0}.json" -f $Id)
    if (Test-Path $path) { return (Get-Content $path -Raw | ConvertFrom-Json -AsHashtable -Depth 30) }
    return $null
}

function Get-State {
    if (Test-Path $script:StatePath) { return (Get-Content $script:StatePath -Raw | ConvertFrom-Json -AsHashtable -Depth 30) }
    return @{}
}

function Get-StateValue {
    <# Dotted path read, e.g. Get-StateValue 'azure.apimName'. Returns $null when missing. #>
    param([Parameter(Mandatory)][string]$Path)
    $cur = Get-State
    foreach ($seg in $Path.Split('.')) {
        if ($cur -is [System.Collections.IDictionary] -and $cur.Contains($seg)) { $cur = $cur[$seg] } else { return $null }
    }
    return $cur
}

function Set-StateValue {
    <# Dotted path write of a NON-SECRET value (names, endpoints, ids). #>
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][AllowNull()]$Value)
    Initialize-ProbeOut
    $state = Get-State
    $cur = $state
    $segs = $Path.Split('.')
    for ($i = 0; $i -lt $segs.Count - 1; $i++) {
        if (-not ($cur.Contains($segs[$i]) -and $cur[$segs[$i]] -is [System.Collections.IDictionary])) { $cur[$segs[$i]] = @{} }
        $cur = $cur[$segs[$i]]
    }
    $cur[$segs[-1]] = $Value
    Set-Content -Path $script:StatePath -Value ($state | ConvertTo-Json -Depth 30) -Encoding utf8
}

function Get-Manifest {
    if (Test-Path $script:ManifestPath) { return (Get-Content $script:ManifestPath -Raw | ConvertFrom-Json -AsHashtable -Depth 30) }
    return @{ schemaVersion = 1; entra = @(); azure = @() }
}

function Add-ManifestEntry {
    <# Records every object a probe creates, by object ID (S7). kind: user | application | servicePrincipal | appRoleAssignment | roleAssignment | roleDefinition #>
    param(
        [Parameter(Mandatory)][ValidateSet('user', 'application', 'servicePrincipal', 'appRoleAssignment', 'roleAssignment', 'roleDefinition')][string]$Kind,
        [Parameter(Mandatory)][string]$Id,
        [string]$DisplayName = '',
        [hashtable]$Extra = @{}
    )
    Initialize-ProbeOut
    $m = Get-Manifest
    $m.runId = Get-StateValue 'runId'
    $m.marker = "$($script:Const.Marker):$(Get-StateValue 'runId')"
    $m.tenantId = Get-StateValue 'tenantId'
    $m.subscriptionId = $script:Const.SubscriptionId
    $m.resourceGroup = $script:Const.ResourceGroup
    if (-not $m.ContainsKey('entra')) { $m.entra = @() }
    $bucket = if ($Kind -in @('roleAssignment', 'roleDefinition')) { 'azure' } else { 'entra' }
    if (-not $m.ContainsKey($bucket)) { $m[$bucket] = @() }
    if (-not ($m[$bucket] | Where-Object { $_.id -eq $Id -and $_.kind -eq $Kind })) {
        $m[$bucket] = @($m[$bucket]) + @(@{ kind = $Kind; id = $Id; displayName = $DisplayName; createdUtc = (Get-Date).ToUniversalTime().ToString('o'); extra = $Extra })
    }
    Set-Content -Path $script:ManifestPath -Value ($m | ConvertTo-Json -Depth 30) -Encoding utf8
}

# ---------------------------------------------------------------------------------------------------------------
# az / ARM / Graph wrappers
# ---------------------------------------------------------------------------------------------------------------
function Test-AzFailed { param($Result) return ($Result -is [pscustomobject] -and $null -ne $Result.PSObject.Properties['AzFailed']) }

function Get-AzCommand {
    <# On Windows `az` is a .cmd shim and cmd.exe would interpret & | ^ in URLs and JMESPath. Call the bundled Python directly instead. #>
    if ($script:AzCmdCache) { return $script:AzCmdCache }
    $cmd = Get-Command az -ErrorAction SilentlyContinue
    if (-not $cmd) { throw 'Azure CLI (az) is not on PATH.' }
    $resolved = @{ exe = 'az'; prefix = @() }
    if ($IsWindows -and $cmd.Source -like '*.cmd') {
        $py = Join-Path (Split-Path (Split-Path $cmd.Source -Parent) -Parent) 'python.exe'
        if (Test-Path $py) { $resolved = @{ exe = $py; prefix = @('-IBm', 'azure.cli') } }
    }
    $script:AzCmdCache = $resolved
    return $resolved
}

$script:AuthInteractionPattern = '(?i)AADSTS(50076|50079|50078|50074|53000|53003|70043|700082|50173|65001)|interaction_required|claims.?challenge|Please run .az login|refresh token (has )?expired|multi-factor|reauthenticat'

function Invoke-ProbeRelogin {
    <# The operator is an interactive MFA user: when a token needs a fresh interactive sign-in (sign-in frequency, claims challenge), sign in again once and drop cached tokens. #>
    if (-not [Environment]::UserInteractive) { throw 'The Azure CLI needs a fresh interactive sign-in (MFA or sign-in frequency) but this host is not interactive. Run az login --tenant <sandbox tenant> and re-run.' }
    Write-Warn 'The Azure CLI needs a fresh interactive sign-in (MFA or sign-in frequency). Sign in now as the operator.'
    $c = Get-AzCommand
    & $c.exe @($c.prefix) login --tenant $script:Const.PlanTenantId --allow-no-subscriptions --only-show-errors 1>$null
    if ($LASTEXITCODE -ne 0) { throw 'Interactive re-login failed.' }
    & $c.exe @($c.prefix) account set --subscription $script:Const.SubscriptionId --only-show-errors
    $script:TokenCache.Clear()
}

function Invoke-Az {
    <#
    .SYNOPSIS Runs az and returns parsed JSON (default) or trimmed text (-Text). Throws on failure unless -AllowFail.
    .NOTES    -AllowFail returns [pscustomobject]@{ AzFailed; ExitCode; Error } on failure (test with Test-AzFailed).
              A failure that asks for a fresh interactive sign-in (MFA, claims challenge) triggers ONE interactive re-login and a retry.
    #>
    param(
        [Parameter(Mandatory)][string[]]$ArgList,
        [switch]$AllowFail,
        [switch]$Text,
        [switch]$NoRelogin
    )
    $c = Get-AzCommand
    $attempt = 0
    do {
        $attempt++
        $errFile = [System.IO.Path]::GetTempFileName()
        try {
            $out = & $c.exe @($c.prefix) @ArgList --only-show-errors 2>$errFile
            $code = $LASTEXITCODE
            $stderr = Get-Content $errFile -Raw -ErrorAction SilentlyContinue
        }
        finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
        $retry = ($code -ne 0) -and ($attempt -eq 1) -and (-not $NoRelogin) -and ($ArgList[0] -ne 'login') -and ([string]$stderr -match $script:AuthInteractionPattern)
        if ($retry) { Invoke-ProbeRelogin }
    } while ($retry)
    if ($code -ne 0) {
        $msg = Hide-Secrets $stderr
        if ($AllowFail) { return [pscustomobject]@{ AzFailed = $true; ExitCode = $code; Error = $msg } }
        throw "az $($ArgList[0..([Math]::Min(2, $ArgList.Count - 1))] -join ' ') failed (exit $code): $msg"
    }
    $joined = (@($out) -join "`n")
    if ($Text) { return $joined.Trim() }
    if ([string]::IsNullOrWhiteSpace($joined)) { return $null }
    try { return ($joined | ConvertFrom-Json -Depth 50) } catch { return $joined }
}

function Get-RestResource {
    <# Token audience for a REST URL (ARM, Graph, Log Analytics query). Other URLs need an explicit -Resource. #>
    param([Parameter(Mandatory)][string]$Url)
    if ($Url -like 'https://management.azure.com*') { return 'https://management.azure.com' }
    if ($Url -like 'https://graph.microsoft.com*') { return 'https://graph.microsoft.com' }
    if ($Url -like 'https://api.loganalytics.io*') { return 'https://api.loganalytics.io' }
    throw "No token audience is known for $(($Url -split '\?')[0]); pass -Resource."
}

function Invoke-AzRest {
    <#
    .SYNOPSIS ARM or Graph call with a bearer token fetched (and refreshed before expiry) per call.
    .NOTES    D6 (G0 report): this no longer goes through `az rest`, whose stdout crashed on a UTF-8 BOM on Windows (cp1252). The response text is read as UTF-8 and the BOM is
              stripped here. Headers are passed as 'Name=Value' strings (as before). Returns the parsed body; with -AllowFail a failure returns the AzFailed object.
    #>
    param(
        [Parameter(Mandatory)][ValidateSet('GET', 'PUT', 'POST', 'PATCH', 'DELETE')][string]$Method,
        [Parameter(Mandatory)][string]$Url,
        [object]$Body,
        [string[]]$Headers = @(),
        [string]$Resource,
        [switch]$AllowFail
    )
    $res = if ($Resource) { $Resource } else { Get-RestResource -Url $Url }
    $hdr = @{}
    foreach ($h in $Headers) { $i = $h.IndexOf('='); if ($i -gt 0) { $hdr[$h.Substring(0, $i)] = $h.Substring($i + 1) } }
    $r = Invoke-BearerRest -Method $Method -Url $Url -Resource $res -Body $Body -Headers $hdr
    if ($r.status -ge 200 -and $r.status -lt 300) { return $r.body }
    $msg = Get-RestErrorText -Result $r
    if ($AllowFail) { return [pscustomobject]@{ AzFailed = $true; ExitCode = $r.status; Error = $msg } }
    throw "REST $Method $(($Url -split '\?')[0]) failed (HTTP $($r.status)): $msg"
}

function Get-RestErrorText {
    param([Parameter(Mandatory)]$Result)
    $b = Get-Prop $Result 'body'
    $err = Get-Prop $Result 'error'
    if ($err) { return (Hide-Secrets $err) }
    $e = Get-Prop $b 'error'
    $text = if ($e -is [string]) { "$e $(Get-Prop $b 'error_description' '')" }
    elseif ($e) { "$(Get-Prop $e 'code' ''): $(Get-Prop $e 'message' ($e | ConvertTo-Json -Depth 5 -Compress))" }
    elseif ($b -is [string]) { $b }
    elseif ($null -ne $b) { ($b | ConvertTo-Json -Depth 5 -Compress) }
    else { '' }
    $text = Hide-Secrets $text
    return $text.Substring(0, [Math]::Min(900, $text.Length))
}

function Invoke-Graph {
    param(
        [Parameter(Mandatory)][ValidateSet('GET', 'POST', 'PATCH', 'DELETE', 'PUT')][string]$Method,
        [Parameter(Mandatory)][string]$Path,
        [object]$Body,
        [switch]$AllowFail,
        [string[]]$Headers = @()
    )
    return (Invoke-AzRest -Method $Method -Url ("https://graph.microsoft.com/v1.0{0}" -f $Path) -Body $Body -AllowFail:$AllowFail -Headers $Headers)
}

function Get-Prop {
    <# StrictMode-safe property read for hashtables and objects (REST bodies vary by outcome). #>
    param($Obj, [string]$Name, $Default = $null)
    if ($null -eq $Obj) { return $Default }
    if ($Obj -is [System.Collections.IDictionary]) { if ($Obj.Contains($Name)) { return $Obj[$Name] } return $Default }
    $p = $Obj.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $Default
}

function Get-AzToken {
    <#
    .SYNOPSIS Access token for a resource, held in memory only. Cached until 5 minutes before expiry, then fetched again (so a long run with an interactive MFA operator never uses a stale token).
    .PARAMETER Fresh  Skip the cache (used after a 401).
    #>
    param([Parameter(Mandatory)][string]$Resource, [switch]$Fresh)
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if (-not $Fresh -and $script:TokenCache.ContainsKey($Resource) -and ($script:TokenCache[$Resource].exp - 300) -gt $now) { return $script:TokenCache[$Resource].token }
    $t = Invoke-Az -ArgList @('account', 'get-access-token', '--resource', $Resource, '-o', 'json')
    $exp = $now + 600
    if ($t.PSObject.Properties['expires_on'] -and $t.expires_on) { $exp = [long]$t.expires_on }
    elseif ($t.PSObject.Properties['expiresOn'] -and $t.expiresOn) { try { $exp = ([DateTimeOffset][datetime]::Parse([string]$t.expiresOn)).ToUnixTimeSeconds() } catch { $exp = $now + 600 } }
    $script:TokenCache[$Resource] = @{ token = [string]$t.accessToken; exp = $exp }
    return $script:TokenCache[$Resource].token
}

function Invoke-BearerRest {
    <#
    .SYNOPSIS Direct REST call with an in-memory bearer token (ARM, Graph, Key Vault, Storage, Log Analytics ...). Returns @{ status; body; headers }. Never logs the token or body.
    .NOTES    Pass -Token, or -Resource to have the token fetched per call (refreshed before expiry; one retry with a fresh token after a 401).
              The response text is decoded as UTF-8 and a leading BOM is stripped before JSON parsing (D6). A transport failure returns status -1 with an error text.
    #>
    param(
        [Parameter(Mandatory)][string]$Method,
        [Parameter(Mandatory)][string]$Url,
        [string]$Token,
        [string]$Resource,
        [object]$Body,
        [hashtable]$Headers = @{},
        [int]$TimeoutSec = 60
    )
    if (-not $Token -and -not $Resource) { throw 'Invoke-BearerRest needs -Token or -Resource.' }
    $bodyText = $null
    if ($null -ne $Body) { $bodyText = if ($Body -is [string]) { $Body } else { $Body | ConvertTo-Json -Depth 30 -Compress } }
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        $tok = if ($Token) { $Token } else { Get-AzToken -Resource $Resource -Fresh:($attempt -gt 1) }
        $h = @{ Authorization = "Bearer $tok" }
        foreach ($k in $Headers.Keys) { $h[$k] = $Headers[$k] }
        $p = @{ Uri = $Url; Method = $Method; Headers = $h; TimeoutSec = $TimeoutSec; SkipHttpErrorCheck = $true; SkipHeaderValidation = $true }
        if ($null -ne $bodyText) { $p.Body = $bodyText; if (-not ($h.Keys | Where-Object { $_ -ieq 'Content-Type' })) { $p.ContentType = 'application/json' } }
        try { $resp = Invoke-WebRequest @p }
        catch { return @{ status = -1; body = $null; headers = @{}; error = (Hide-Secrets $_.Exception.Message) } }
        if ([int]$resp.StatusCode -eq 401 -and $attempt -eq 1 -and -not $Token) { continue }
        $raw = $resp.Content
        if ($raw -is [byte[]]) { $raw = [Text.Encoding]::UTF8.GetString($raw) }
        $text = ([string]$raw).TrimStart([char]0xFEFF)
        $parsed = $null
        if (-not [string]::IsNullOrWhiteSpace($text)) { try { $parsed = $text | ConvertFrom-Json -Depth 50 } catch { $parsed = $text } }
        return @{ status = [int]$resp.StatusCode; body = $parsed; headers = $resp.Headers }
    }
}

function Wait-Until {
    <# Polls a scriptblock until it returns a truthy value or the cap expires. Returns the value or $null. #>
    param(
        [Parameter(Mandatory)][scriptblock]$Condition,
        [int]$TimeoutSeconds = 300,
        [int]$IntervalSeconds = 10,
        [string]$What = 'condition'
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        try { $v = & $Condition; if ($v) { return $v } } catch { Write-Verbose "Wait-Until($What): $($_.Exception.Message)" }
        Start-Sleep -Seconds $IntervalSeconds
    } while ((Get-Date) -lt $deadline)
    Write-Warn "Timed out after $TimeoutSeconds s waiting for $What."
    return $null
}

# ---------------------------------------------------------------------------------------------------------------
# Context guard (PR-01 core)
# ---------------------------------------------------------------------------------------------------------------
function Connect-ProbeContext {
    <#
    .SYNOPSIS Logs in explicitly to the sandbox tenant when needed, selects the subscription and aborts on any mismatch.
    .PARAMETER TenantId  Optional full tenant ID or domain. Default: the tenant ID from AZURE_TENANT_ID; the resolved full tenant ID must start with its first 8 characters.
    #>
    param([string]$TenantId, [switch]$NoLogin)
    $acct = Invoke-Az -ArgList @('account', 'show') -AllowFail
    $needLogin = (Test-AzFailed $acct) -or (-not ([string]$acct.tenantId).StartsWith($script:Const.TenantPrefix))
    if ($needLogin) {
        if ($NoLogin) { throw "Active az context is not tenant $($script:Const.TenantPrefix)*. Run: az login --tenant <sandbox tenant>" }
        $loginTenant = if ($TenantId) { $TenantId } else { $script:Const.PlanTenantId }
        Write-Step "Signing in explicitly to tenant $loginTenant (the CLI default tenant is not the sandbox tenant)."
        $c = Get-AzCommand
        & $c.exe @($c.prefix) login --tenant $loginTenant --allow-no-subscriptions --only-show-errors 1>$null
        if ($LASTEXITCODE -ne 0) { throw "az login --tenant $loginTenant failed." }
    }
    $null = Invoke-Az -ArgList @('account', 'set', '--subscription', $script:Const.SubscriptionId)
    $acct = Invoke-Az -ArgList @('account', 'show')
    if (-not ([string]$acct.tenantId).StartsWith($script:Const.TenantPrefix)) { throw "ABORT: active tenant $($acct.tenantId) is not the sandbox tenant ($($script:Const.TenantPrefix)*)." }
    if ($TenantId -and $TenantId -match '^[0-9a-fA-F-]{36}$' -and $acct.tenantId -ne $TenantId) { throw "ABORT: active tenant $($acct.tenantId) differs from -TenantId $TenantId." }
    if ($acct.id -ne $script:Const.SubscriptionId) { throw "ABORT: active subscription $($acct.id) is not $($script:Const.SubscriptionId)." }
    Set-StateValue -Path 'tenantId' -Value $acct.tenantId
    Set-StateValue -Path 'tenantMatchesPlanId' -Value ($acct.tenantId -eq $script:Const.PlanTenantId)
    return $acct
}

function Get-ProbeOperator {
    <# Signed-in operator (delegated Graph call). Object ID and UPN are not secrets. #>
    $me = Invoke-Graph -Method GET -Path '/me?$select=id,userPrincipalName,displayName,mail'
    return @{ oid = $me.id; upn = $me.userPrincipalName; displayName = $me.displayName }
}

function New-ProbeRunId { return (Get-Date -Format 'yyyyMMddHHmm') }

function Initialize-ProbeRun {
    <# Creates (or reuses) the run ID and the deterministic resource naming. #>
    param([Parameter(Mandatory)][string]$NotifyEmail)
    Initialize-ProbeOut
    if (-not (Get-StateValue 'runId')) { Set-StateValue -Path 'runId' -Value (New-ProbeRunId) }
    $sha = [System.Security.Cryptography.SHA1]::Create()
    $sfx = (($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes("$($script:Const.SubscriptionId)/$($script:Const.ResourceGroup)")) | ForEach-Object { $_.ToString('x2') }) -join '').Substring(0, 5)
    Set-StateValue -Path 'suffix' -Value $sfx
    $names = @{
        apim = "apim-cs22p-$sfx"; ai = "aifcs22p$sfx"; projA = 'proj-tf-extraction-a'; projB = 'proj-tf-extraction-b'
        deployment = 'gpt-51-general'; kv = "kvcs22p$sfx"; stFunc = "stfcs22p$sfx"
        sql = "sql-cs22p-$sfx"; db = 'sqldb-probe'; func = "func-cs22p-$sfx"; cae = "cae-cs22p-$sfx"; ca = "ca-echo-$sfx"
        acr = "acrcs22p$sfx"; acs = "acs-cs22p-$sfx"; email = "email-cs22p-$sfx"; dts = "dts-cs22p-$sfx"; hub = 'probehub'
        verifierUami = "id-cs22p-verifier-$sfx"; keyName = 'tf-approval-signing'; plan = "plan-cs22p-$sfx"; suffix = $sfx
        # private-network shape (an earlier revision decision)
        vnet = "vnet-cs22p-$sfx"; snetCae = 'snet-cae'; snetFlex = 'snet-flex'; snetPe = 'snet-pe'
        opsUami = "id-cs22p-ops-$sfx"; job = "job-ops-runner-$sfx"; law = "log-cs22p-$sfx"; natPip = "pip-cs22p-nat-$sfx"; nat = "nat-cs22p-$sfx"
    }
    # The evidence container (unlocked immutability policy) lives in the Function host storage account: five private endpoints, not six.
    $names.stImm = $names.stFunc
    Set-StateValue -Path 'names' -Value $names
    Set-StateValue -Path 'notifyEmail' -Value $NotifyEmail
    Set-StateValue -Path 'location' -Value $script:Const.Location
    return $names
}

# ---------------------------------------------------------------------------------------------------------------
# Python tooling venv (fixture generation and Foundry agent setup only; nothing is installed system-wide)
# ---------------------------------------------------------------------------------------------------------------
function Get-ProbePython {
    param([switch]$SkipInstall)
    $venv = Join-Path $script:OutDir '.venv'
    $py = if ($IsWindows) { Join-Path $venv 'Scripts/python.exe' } else { Join-Path $venv 'bin/python' }
    if (-not (Test-Path $py)) {
        if ($SkipInstall) { throw "Probe venv missing at $venv and -SkipPipInstall was set." }
        $sys = (Get-Command python -ErrorAction SilentlyContinue) ?? (Get-Command python3 -ErrorAction SilentlyContinue)
        if (-not $sys) { throw 'Python 3.10+ is required on PATH.' }
        Write-Step 'Creating the gitignored probe venv (out/.venv).'
        & $sys.Source -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'python -m venv failed.' }
    }
    $stamp = Join-Path $venv '.probe-deps-ok'
    if (-not (Test-Path $stamp)) {
        if ($SkipInstall) { throw 'Probe venv dependencies are not installed and -SkipPipInstall was set.' }
        Write-Step 'Installing probe tooling (reportlab, arabic-reshaper, python-bidi 0.4.2, requests) into out/.venv.'
        & $py -m pip install --quiet --disable-pip-version-check reportlab arabic-reshaper 'python-bidi==0.4.2' requests
        if ($LASTEXITCODE -ne 0) { throw 'pip install of the fixture tooling into the probe venv failed.' }
        # Optional: the Azure SDK needs a compiled cryptography wheel. When it cannot be installed (for example Windows ARM64 with Python 3.14) the agent
        # setup script falls back to plain REST calls, so this is a warning, not an error.
        & $py -m pip install --quiet --disable-pip-version-check azure-identity 'azure-ai-projects>=2.0.0' 2>$null
        if ($LASTEXITCODE -ne 0) { Write-Warn 'azure-ai-projects could not be installed here; agents will be created over REST (tools/foundry_setup.py reports the transport).' }
        $global:LASTEXITCODE = 0
        Set-Content -Path $stamp -Value (Get-Date -Format o)
    }
    return $py
}

# ---------------------------------------------------------------------------------------------------------------
# Calling the probe Function app (the production-shaped caller: its managed identity does the work, C4)
# ---------------------------------------------------------------------------------------------------------------
$script:FunctionKeyCache = $null

function Get-FunctionKey {
    <# Fetches the host default key at run time and keeps it in memory only (probe app only; never written, never printed). #>
    if ($script:FunctionKeyCache) { return $script:FunctionKeyCache }
    $names = Get-StateValue 'names'
    $k = Invoke-Az -ArgList @('functionapp', 'keys', 'list', '--resource-group', $script:Const.ResourceGroup, '--name', $names.func, '--query', 'functionKeys.default', '-o', 'tsv') -Text
    if ([string]::IsNullOrWhiteSpace($k)) { throw 'Could not read the Function app default key (is the app deployed and started?).' }
    $script:FunctionKeyCache = $k
    return $k
}

function Invoke-ProbeFunction {
    param(
        [Parameter(Mandatory)][string]$Route,
        [ValidateSet('GET', 'POST')][string]$Method = 'POST',
        [object]$Body,
        [int]$TimeoutSec = 225,
        [string]$Query = ''
    )
    $host_ = Get-StateValue 'azure.funcHost'
    if (-not $host_) { throw 'State azure.funcHost is missing: run the provisioning stage first.' }
    $uri = "https://$host_/api/$Route" + $(if ($Query) { "?$Query" } else { '' })
    $headers = @{ 'x-functions-key' = (Get-FunctionKey) }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        $params = @{ Uri = $uri; Method = $Method; Headers = $headers; TimeoutSec = $TimeoutSec; SkipHttpErrorCheck = $true; StatusCodeVariable = 'sc'; ContentType = 'application/json' }
        if ($null -ne $Body) { $params.Body = ($Body | ConvertTo-Json -Depth 20 -Compress) }
        $resp = Invoke-RestMethod @params
        return @{ httpStatus = $sc; body = $resp; elapsedMs = $sw.ElapsedMilliseconds }
    }
    catch { return @{ httpStatus = -1; body = $null; error = (Hide-Secrets $_.Exception.Message); elapsedMs = $sw.ElapsedMilliseconds } }
}

function Test-ProbeInfraReady {
    <# True when the provisioning stage has produced the state the probes need. If the state is empty (for example after a partially failed deployment) it is rebuilt from resource reads (D5). #>
    if (-not (Get-StateValue 'azure.funcHost') -and (Get-Command Sync-ProbeState -ErrorAction SilentlyContinue)) {
        try { $null = Sync-ProbeState } catch { Write-Warn "Could not rebuild state from resource reads: $($_.Exception.Message)" }
    }
    return [bool](Get-StateValue 'azure.funcHost')
}

function Get-PackFile {
    param([Parameter(Mandatory)][string]$RelativePath)
    $p = Join-Path $script:PackRoot $RelativePath
    if (-not (Test-Path $p)) { throw "LLD pack file not found (read-only source): $p" }
    return (Resolve-Path $p).Path
}

function Get-Sha256Hex {
    param([Parameter(Mandatory)][string]$Path)
    return (Get-FileHash -Algorithm SHA256 -Path $Path).Hash.ToLowerInvariant()
}

function New-RandomPassword {
    <# Cryptographically random, meets Entra complexity. Never logged; the caller stores it only through Set-ProbeSecret (DPAPI file outside the repo). #>
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    $core = [Convert]::ToBase64String($bytes).Replace('+', 'x').Replace('/', 'y').Replace('=', 'z')
    return "Aa1!$core"
}

# ---------------------------------------------------------------------------------------------------------------
# Local secret store (probe user password): DPAPI-protected file under %LOCALAPPDATA%, outside the repo. Never Key Vault, never out/, never a log.
# Key Vault is private in the final shape, so the operator machine cannot reach its data plane anyway.
# ---------------------------------------------------------------------------------------------------------------
function Get-ProbeSecretPath {
    param([Parameter(Mandatory)][string]$Name)
    if (-not $IsWindows -or -not $env:LOCALAPPDATA) { throw 'The DPAPI-protected local secret store needs Windows (%LOCALAPPDATA%). Run the probes from the operator Windows machine.' }
    $d = Join-Path $env:LOCALAPPDATA 'cs22-probe'
    if (-not (Test-Path $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    return (Join-Path $d "$Name.dpapi")
}

function Set-ProbeSecret {
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Value)
    $path = Get-ProbeSecretPath -Name $Name
    $ss = ConvertTo-SecureString -String $Value -AsPlainText -Force   # DPAPI (current user, this machine) when converted back to a string without a key
    Set-Content -Path $path -Value (ConvertFrom-SecureString -SecureString $ss) -Encoding ascii
    return $path
}

function Get-ProbeSecret {
    param([Parameter(Mandatory)][string]$Name)
    $path = Get-ProbeSecretPath -Name $Name
    if (-not (Test-Path $path)) { return $null }
    $ss = ConvertTo-SecureString -String ((Get-Content $path -Raw).Trim())
    return [System.Net.NetworkCredential]::new('', $ss).Password
}

function Remove-ProbeSecret {
    param([Parameter(Mandatory)][string]$Name)
    $path = Get-ProbeSecretPath -Name $Name
    if (Test-Path $path) { Remove-Item $path -Force; return $true }
    return $false
}

function Resolve-RoleAssignment {
    <# Creates a role assignment by role NAME (idempotent) and records its ID in the manifest. Returns the assignment ID or $null on failure. #>
    param(
        [Parameter(Mandatory)][string]$PrincipalId,
        [Parameter(Mandatory)][string]$RoleName,
        [Parameter(Mandatory)][string]$Scope,
        [ValidateSet('ServicePrincipal', 'User')][string]$PrincipalType = 'ServicePrincipal'
    )
    $r = Invoke-Az -ArgList @('role', 'assignment', 'create', '--assignee-object-id', $PrincipalId, '--assignee-principal-type', $PrincipalType, '--role', $RoleName, '--scope', $Scope) -AllowFail
    if (Test-AzFailed $r) {
        if ($r.Error -match 'already exists') {
            $existing = Invoke-Az -ArgList @('role', 'assignment', 'list', '--assignee', $PrincipalId, '--role', $RoleName, '--scope', $Scope, '--query', '[0].id', '-o', 'tsv') -Text -AllowFail
            return $(if (Test-AzFailed $existing) { $null } else { $existing })
        }
        Write-Warn "Role assignment $RoleName on $Scope failed: $($r.Error)"
        return $null
    }
    Add-ManifestEntry -Kind roleAssignment -Id $r.id -DisplayName "$RoleName@$Scope" -Extra @{ principalId = $PrincipalId }
    return $r.id
}

function Remove-RoleAssignmentById {
    param([Parameter(Mandatory)][string]$AssignmentId)
    $null = Invoke-Az -ArgList @('role', 'assignment', 'delete', '--ids', $AssignmentId) -AllowFail
}

# Azure-estate helpers (state rebuild from resource reads, ops-runner job wrapper, publicNetworkAccess snapshot). Same scope as this file.
. (Join-Path $PSScriptRoot 'ProbeAzure.ps1')
