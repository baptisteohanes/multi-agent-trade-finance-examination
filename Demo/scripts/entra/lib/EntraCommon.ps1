#requires -Version 7.0
<#
.SYNOPSIS
    Shared helpers for the CS22 demo Entra scripts and the azd hooks. Dot-source this file; it defines functions only.
.DESCRIPTION
    ORIGIN: adapted from the G0-proven probe helpers Demo/scripts/probes/lib/ProbeCommon.ps1, ProbeEntra.ps1 and ProbeAzure.ps1 (all of them read-only sources).
    What changed, and which G0 defect each change answers:
      * no probe state file: the demo has no `state.json`; values come from the azd environment (outputs of the Bicep deployment) and the Entra manifest
      * manifest is `.azure/<env>/entra-objects.json` with the marker `cs22-demo:<env>`, not `cs22-probe:<runId>`
      * the tenant guard compares the FULL tenant ID, requires an interactive USER (the MFA operator, plan D17) in the default `Interactive` mode and never logs in unattended there;
        with DEMO_AUTH_MODE=Spn it requires the certificate service principal `tf-demo-deployer-<env>` instead (Demo/scripts/identity/DemoAuth.ps1): no MFA prompt, Graph calls use its app-only token
      * D6  responses are read as UTF-8 and the BOM is stripped (`az rest` is never used for REST)
      * D15 every timestamp is parsed and written with the invariant culture (the operator machine may run a non-English locale; ConvertFrom-Json already returns [datetime])
      * D17 `${name}` is used wherever a variable is followed by `?` or `:`
      * D14 every property read of a REST body goes through Get-Prop (StrictMode safe), so a failed call cannot mask its own error
      * a fresh `az` access token is requested per call (cached only until 5 minutes before expiry) and one interactive re-login is offered when MFA or a
        sign-in-frequency challenge is raised, because `sys.mfa-write` and `sys.mfa-delete` apply to this tenant
    No secret, token, key or password is ever written to disk or to the output stream by these helpers (Hide-Secrets is applied to every error text).
#>
Set-StrictMode -Version Latest

$script:DemoRoot = (Resolve-Path (Join-Path $PSScriptRoot '../../..')).Path

# D6: `az` crashes with UnicodeEncodeError on Windows when a response starts with a UTF-8 BOM and the console code page is cp1252.
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

# The tenant ID, subscription ID and tenant domain are not constants of this repository: they come from the operator's settings (AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID,
# DEMO_TENANT_DOMAIN; process environment, then the azd environment file) through Demo/scripts/identity/DemoSettings.ps1. The three members resolve at FIRST READ, so a script
# that never needs them (help text, a test of another unit) still loads; a missing value stops the reader with the `azd env set` command that fixes it.
. (Join-Path $PSScriptRoot '../../identity/DemoSettings.ps1')
$script:DemoConst = New-DemoSettingsBag -Fixed @{ Location = 'swedencentral'; MarkerPrefix = 'cs22-demo' } -Setting @{ TenantId = 'AZURE_TENANT_ID'; SubscriptionId = 'AZURE_SUBSCRIPTION_ID'; TenantDomain = 'DEMO_TENANT_DOMAIN' }
$script:AzCmdCache = $null
$script:TokenCache = @{}   # resource -> @{ token; exp }, in memory only
$script:DemoOperatorCache = $null   # Spn mode: the deployer identity decoded from its own token (no Graph call), reset at every sign-in

# Authentication mode (DEMO_AUTH_MODE = Spn | Interactive) and the certificate service principal helpers (functions only). One implementation for hooks, Entra scripts, agents and skeleton.
. (Join-Path $PSScriptRoot '../../identity/DemoAuth.ps1')

function Set-InvariantCulture {
    <# D15: the operator machine may run a non-English locale. Every parse and every number or date format of the hooks uses the invariant culture. #>
    $inv = [System.Globalization.CultureInfo]::InvariantCulture
    [System.Threading.Thread]::CurrentThread.CurrentCulture = $inv
    [System.Threading.Thread]::CurrentThread.CurrentUICulture = $inv
    [System.Globalization.CultureInfo]::DefaultThreadCurrentCulture = $inv
    [System.Globalization.CultureInfo]::DefaultThreadCurrentUICulture = $inv
}
Set-InvariantCulture

function ConvertTo-DateTimeOffset {
    <# D15: accepts [datetime] (what ConvertFrom-Json returns for ISO strings), [DateTimeOffset] or an ISO 8601 string; always the invariant culture. $null for empty input. #>
    param([AllowNull()]$Value)
    if ($null -eq $Value -or "$Value" -eq '') { return $null }
    if ($Value -is [DateTimeOffset]) { return $Value }
    if ($Value -is [datetime]) { return [DateTimeOffset]::new($Value.ToUniversalTime()) }
    return [DateTimeOffset]::Parse([string]$Value, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal)
}

function Get-UtcStamp { return [DateTimeOffset]::UtcNow.ToString('o', [System.Globalization.CultureInfo]::InvariantCulture) }

# ---------------------------------------------------------------------------------------------------------------
# Secret hygiene and small helpers
# ---------------------------------------------------------------------------------------------------------------
function Hide-Secrets {
    <# Redacts JWTs, bearer values, SAS signatures, keys and password-like assignments from any string. #>
    param([AllowNull()][object]$Text)
    if ($null -eq $Text) { return $null }
    $s = [string]$Text
    $s = [regex]::Replace($s, '-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)', '[redacted-private-key]')
    $s = [regex]::Replace($s, 'eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*', '[redacted-jwt]')
    $s = [regex]::Replace($s, '(?i)(bearer\s+)[A-Za-z0-9._\-~+/=]{12,}', '$1[redacted]')
    $s = [regex]::Replace($s, '(?i)([?&;]sig=)[^&\s"'';]{6,}', '$1[redacted]')
    $s = [regex]::Replace($s, '(?i)("?(?:password|pwd|secret|clientsecret|accountkey|sharedaccesskey|primarykey|secondarykey|x-functions-key|ocp-apim-subscription-key|temporaryaccesspass)"?\s*[:=]\s*"?)[^",;\s]{4,}', '$1[redacted]')
    return $s
}

function Get-Prop {
    <# StrictMode-safe property read for hashtables and objects (REST bodies vary by outcome; D14). #>
    param($Obj, [string]$Name, $Default = $null)
    if ($null -eq $Obj) { return $Default }
    if ($Obj -is [System.Collections.IDictionary]) { if ($Obj.Contains($Name)) { return $Obj[$Name] } return $Default }
    $p = $Obj.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $Default
}

function Get-PropPath {
    <# Dotted, StrictMode-safe read ('properties.template.containers'); $null when any segment is missing. #>
    param($Obj, [Parameter(Mandatory)][string]$Path)
    $cur = $Obj
    foreach ($seg in $Path.Split('.')) {
        if ($null -eq $cur) { return $null }
        $cur = Get-Prop $cur $seg
    }
    return $cur
}

function Test-AzFailed { param($Result) return ($Result -is [pscustomobject] -and $null -ne $Result.PSObject.Properties['AzFailed']) }

function Assert-EnvironmentName {
    <# The environment name ends up in resource names, a file path and an OData filter: allow only what the Bicep naming accepts. #>
    param([Parameter(Mandatory)][string]$Name)
    if ($Name -notmatch '^[a-z0-9][a-z0-9-]{1,14}$') { throw "Invalid environment name '$Name': use 2 to 15 characters, lower-case letters, digits and hyphens (it is part of resource names, a folder name and a Graph filter)." }
    return $Name
}

function Get-DemoMarker { param([Parameter(Mandatory)][string]$Environment) return "$($script:DemoConst.MarkerPrefix):$(Assert-EnvironmentName $Environment)" }

function New-DeterministicGuid {
    <# RFC 4122 version-5 UUID (SHA-1 of namespace + name). Same algorithm as Python's uuid.uuid5, so app-role IDs equal the ones generates for tf-agent-tools-demo. #>
    param([Parameter(Mandatory)][string]$Name, [string]$Namespace = '6ba7b811-9dad-11d1-80b4-00c04fd430c8')
    $ns = ([guid]$Namespace).ToByteArray()
    [Array]::Reverse($ns, 0, 4); [Array]::Reverse($ns, 4, 2); [Array]::Reverse($ns, 6, 2)   # .NET stores the first three groups little-endian
    $data = [byte[]]($ns + [System.Text.Encoding]::UTF8.GetBytes($Name))
    $hash = [System.Security.Cryptography.SHA1]::HashData($data)
    $b = [byte[]]($hash[0..15])
    $b[6] = ($b[6] -band 0x0F) -bor 0x50
    $b[8] = ($b[8] -band 0x3F) -bor 0x80
    [Array]::Reverse($b, 0, 4); [Array]::Reverse($b, 4, 2); [Array]::Reverse($b, 6, 2)
    return ([guid]::new($b)).ToString()
}

function Write-Step { param([string]$Message) Write-Host ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), (Hide-Secrets $Message)) -ForegroundColor Cyan }
function Write-Warn { param([string]$Message) Write-Host ("[{0}] WARN {1}" -f (Get-Date -Format 'HH:mm:ss'), (Hide-Secrets $Message)) -ForegroundColor Yellow }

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
        try { $v = & $Condition; if ($v) { return $v } } catch { Write-Verbose "Wait-Until(${What}): $($_.Exception.Message)" }
        Start-Sleep -Seconds $IntervalSeconds
    } while ((Get-Date) -lt $deadline)
    Write-Warn "Timed out after $TimeoutSeconds s waiting for $What."
    return $null
}

# ---------------------------------------------------------------------------------------------------------------
# az / ARM / Graph wrappers (a bearer token per call, one interactive re-login on an MFA challenge)
# ---------------------------------------------------------------------------------------------------------------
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

# DEV-042: intermittent TLS / connection errors from the operator machine ("SSL: UNEXPECTED_EOF_WHILE_READING", connection reset). Bounded retries with exponential backoff (2, 4, 8, 16 s);
# TLS verification is NEVER relaxed: only the failed attempt is repeated.
$script:TransientTransportPattern = '(?i)SSLError|UNEXPECTED_EOF|EOF occurred in violation|ConnectionResetError|Connection aborted|forcibly closed|connection was closed|SSL connection could not be established|The SSL connection|authentication failed because the remote party|Unable to read data from the transport|Connection reset|name resolution|No such host is known|ConnectTimeout|ReadTimeout|Read timed out|connection attempt failed|did not properly respond|failed to respond|connect timeout|Connection to \S+ timed out|WinError (10053|10054|10060|10061|11001)|Errno (104|110|111)'
$script:PreSendTransportPattern = '(?i)SSLError|UNEXPECTED_EOF|EOF occurred in violation|SSL connection could not be established|The SSL connection|authentication failed because the remote party|name resolution|No such host is known|ConnectTimeout|actively refused|connect timeout|Connection to \S+ timed out|WinError (10060|10061|11001)|Errno (110|111)'
$script:TransportRetries = 4

# DEV-074: the message of a .NET exception is LOCALIZED (a fr-FR operator machine printed "Une tentative de connexion a échoué car le parti connecté n'a pas répondu convenablement" for a connect
# timeout, WSAETIMEDOUT 10060, and no text pattern matched, so no retry ran after a 2 h 37 min provision). The classification therefore reads the exception TYPES and codes, never the message.
$script:PreSendSocketErrors = @(10049, 10050, 10051, 10061, 10065, 11001, 11002, 11004)   # address not available, network down / unreachable, connection refused, host unreachable, host not found, try again, no data: nothing was sent
$script:TransientSocketErrors = @(10052, 10053, 10054, 10057, 10058, 10060)                # network reset, connection aborted / reset, not connected, shutdown, TIMED OUT
$script:PreSendHttpRequestErrors = @('ConnectionError', 'NameResolutionError', 'SecureConnectionError', 'ProxyTunnelError')   # System.Net.Http.HttpRequestError: failed while the connection was being made
$script:MidFlightHttpRequestErrors = @('ResponseEnded', 'InvalidResponse')

function Get-TransportExceptionKind {
    <# Locale-independent (DEV-074). Walks an exception and everything inside it (InnerException, AggregateException) and returns
         'pre-send'   the failure happened before the request was sent (DNS, connect refused or unreachable, the TLS handshake, HttpRequestError ConnectionError and friends): safe to repeat for any method;
         'transient'  a timeout, a reset or a broken stream (SocketException 10053 / 10054 / 10060, IOException, TimeoutException, TaskCanceledException, HttpRequestError ResponseEnded): safe to repeat for GET, PUT, PATCH, DELETE;
         'none'       anything else (not a transport failure, or unknown).
       Only types, enum values and numeric codes are read, never a message, so it behaves the same on an English and a French machine. #>
    param($Exception)
    $pre = $false; $transient = $false
    $queue = [System.Collections.Generic.Queue[object]]::new()
    if ($null -ne $Exception) { $queue.Enqueue($Exception) }
    $visited = 0
    while ($queue.Count -gt 0 -and $visited -lt 24) {
        $e = $queue.Dequeue(); $visited++
        if ($null -eq $e) { continue }
        if ($e -is [System.AggregateException]) { foreach ($i in $e.InnerExceptions) { $queue.Enqueue($i) } }
        elseif ($null -ne $e.InnerException) { $queue.Enqueue($e.InnerException) }
        if ($e -is [System.Net.Sockets.SocketException]) {
            $code = [int]$e.SocketErrorCode
            if ($code -in $script:PreSendSocketErrors) { $pre = $true } elseif ($code -in $script:TransientSocketErrors) { $transient = $true }
        }
        elseif ($e -is [System.Security.Authentication.AuthenticationException]) { $pre = $true }
        elseif ($e -is [System.Net.Http.HttpRequestException]) {
            $hre = $e.PSObject.Properties['HttpRequestError']
            $kind = if ($hre) { [string]$hre.Value } else { '' }
            if ($kind -in $script:PreSendHttpRequestErrors) { $pre = $true } elseif ($kind -in $script:MidFlightHttpRequestErrors) { $transient = $true }
        }
        elseif ($e.GetType().FullName -eq 'System.IO.IOException') { $transient = $true }   # a broken stream; the exact type only (FileNotFoundException is not a transport error)
        elseif ($e -is [System.TimeoutException] -or $e -is [System.OperationCanceledException]) { $transient = $true }   # HttpClient.Timeout surfaces as TaskCanceledException with a TimeoutException inside
    }
    if ($pre) { return 'pre-send' }
    if ($transient) { return 'transient' }
    return 'none'
}

function Start-RestBackoff {
    <# The only sleep of the transport retries; a function so the tests can replace it. #>
    param([Parameter(Mandatory)][double]$Seconds)
    Start-Sleep -Seconds $Seconds
}

function Get-TransportBackoffSeconds { param([int]$Attempt) return [Math]::Min(30.0, 2.0 * [Math]::Pow(2, $Attempt - 1)) }

function Test-TransientTransportError {
    <# $true for an error text that is a transient transport failure. A POST that may already have been processed is retried only for errors that happen BEFORE the request is sent (TLS handshake, connect, DNS);
       GET, PUT, PATCH and DELETE are also retried when they time out or the stream breaks. #>
    param([string]$Text, [string]$Method = 'GET', $Exception = $null)
    # DEV-074: the exception (types and codes, locale-independent) decides first; the English text patterns stay as a second opinion for az CLI text and for exceptions without a useful type
    $kind = Get-TransportExceptionKind -Exception $Exception
    if ($kind -eq 'pre-send') { return $true }
    if ($Method -eq 'POST') { return (-not [string]::IsNullOrWhiteSpace($Text)) -and ($Text -match $script:PreSendTransportPattern) }
    if ($kind -eq 'transient') { return $true }
    if ([string]::IsNullOrWhiteSpace($Text)) { return $false }
    return ($Text -match $script:TransientTransportPattern) -or ($Text -match '(?i)HttpClient\.Timeout|The operation was canceled|The request was canceled|timed out')
}

$script:AuthInteractionPattern = '(?i)AADSTS(50076|50079|50078|50074|53000|53003|70043|700082|50173|65001)|interaction_required|claims.?challenge|Please run .az login|refresh token (has )?expired|multi-factor|reauthenticat'

function Invoke-DemoRelogin {
    <# Interactive mode: the operator is an MFA user, so a token that needs a fresh sign-in means one interactive login. Spn mode: sign the deployer in again with its certificate (no prompt, works in a non-interactive host). #>
    if (Test-DemoSpnMode) { Connect-DemoSpn; return }
    if (-not [Environment]::UserInteractive) { throw 'The Azure CLI needs a fresh interactive sign-in (MFA or sign-in frequency) but this host is not interactive. Run `az login --tenant <AZURE_TENANT_ID>` and re-run.' }
    Write-Warn 'The Azure CLI needs a fresh interactive sign-in (MFA or sign-in frequency). Sign in now as the operator.'
    $c = Get-AzCommand
    & $c.exe @($c.prefix) login --tenant $script:DemoConst.TenantId --allow-no-subscriptions --only-show-errors 1>$null
    if ($LASTEXITCODE -ne 0) { throw 'Interactive re-login failed.' }
    & $c.exe @($c.prefix) account set --subscription $script:DemoConst.SubscriptionId --only-show-errors
    $script:TokenCache.Clear()
}

function Test-AzArgsIdempotent {
    <#
    Pure (DEV-093). Is it safe to run this az command AGAIN after a transport or platform failure whose outcome is unknown (the request may have been processed)?
    Yes for the read and the idempotent verbs: the leaf command word is show, list, get, exists, set, update, delete, remove, purge, wait, what-if, validate, query, check-*, list-*, get-* or show-*
    (az GET / PUT / DELETE). `az rest` follows its --method (GET, PUT, PATCH, DELETE, HEAD). A named ARM deployment (`az deployment <scope> create --name <n>`) is a PUT by name: repeating it is the same deployment, so
    that is the one `create` with an idempotency guard. Everything else (create, import, build, start, deploy, add, assign ...) is NOT repeated unless the caller opts in with -SafeToRepeat on Invoke-Az.
    #>
    param([string[]]$ArgList)
    $a = @($ArgList | Where-Object { $null -ne $_ } | ForEach-Object { [string]$_ })
    if ($a.Count -eq 0) { return $false }
    if ($a[0] -ieq 'rest') {
        $m = 'GET'
        for ($i = 1; $i -lt $a.Count - 1; $i++) { if ($a[$i] -in '--method', '-m') { $m = $a[$i + 1].ToUpperInvariant(); break } }
        return ($m -in 'GET', 'PUT', 'PATCH', 'DELETE', 'HEAD')
    }
    $words = [System.Collections.Generic.List[string]]::new()
    foreach ($t in $a) { if ($t.StartsWith('-')) { break }; $words.Add($t.ToLowerInvariant()) }
    if ($words.Count -eq 0) { return $false }
    $leaf = $words[$words.Count - 1]
    if ($leaf -match '^(show|list|get|exists|set|update|delete|remove|purge|wait|what-if|validate|query)$' -or $leaf -match '^(check|list|get|show)-[a-z0-9-]+$') { return $true }
    if ($leaf -eq 'create' -and $words.Count -ge 2 -and $words[0] -eq 'deployment' -and ($a -contains '--name' -or $a -contains '-n')) { return $true }
    return $false
}

function Invoke-Az {
    <#
    .SYNOPSIS Runs az and returns parsed JSON (default) or trimmed text (-Text). Throws on failure unless -AllowFail.
    .NOTES    -AllowFail returns [pscustomobject]@{ AzFailed; ExitCode; Error } on failure (test with Test-AzFailed). A failure that asks for a fresh interactive
              sign-in triggers ONE interactive re-login and a retry (the command had not run: it needed a sign-in).
              DEV-093: the transport and platform retries (SSL EOF, reset, timeout, throttle, 5xx text) run only for a command that is safe to repeat (Test-AzArgsIdempotent: read verbs,
              set / update / delete, a named deployment) or when the caller says so with -SafeToRepeat. A create, import, build, start or deploy is never repeated on its own: the failure
              is returned, because the first attempt may have been processed.
    #>
    param([Parameter(Mandatory)][string[]]$ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin, [switch]$SafeToRepeat)
    $c = Get-AzCommand
    $repeatable = ($SafeToRepeat.IsPresent -or (Test-AzArgsIdempotent -ArgList $ArgList))
    $attempt = 0; $transient = 0; $platform = 0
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
        if ($retry) { Invoke-DemoRelogin }
        elseif ($repeatable -and ($code -ne 0) -and ($transient -lt $script:TransportRetries) -and ($ArgList[0] -ne 'login') -and ([string]$stderr -match $script:TransientTransportPattern) -and ([string]$stderr -notmatch $script:AuthInteractionPattern)) {
            $transient++; Start-RestBackoff -Seconds (Get-TransportBackoffSeconds -Attempt $transient); $retry = $true   # DEV-042
        }
        elseif ($repeatable -and ($code -ne 0) -and ($ArgList[0] -ne 'login') -and ([string]$stderr -notmatch $script:AuthInteractionPattern)) {
            # DEV-090: a throttle, an API Management ServiceLocked or a 5xx text of the CLI (status unknown: the text decides; validation and authorization texts match nothing here)
            # DEV-093: only for a command that is safe to repeat (above); the method handed to the classifier says so (PUT = idempotent write, GET = read)
            $plan = Get-RestRetryPlan -Status 0 -Text ([string]$stderr) -Method $(if ($ArgList[0] -ieq 'rest') { 'PUT' } else { 'GET' }) -Attempt $platform -SafeToRepeat:$SafeToRepeat
            if ($plan.Retry) { $platform++; Write-Step "az $($ArgList[0]) answered a transient platform error ($($plan.Kind)): retry $platform of $($plan.Max) in $([int]$plan.DelaySeconds) s."; Start-RestBackoff -Seconds $plan.DelaySeconds; $retry = $true }
        }
    } while ($retry)
    if ($code -ne 0) {
        $msg = Hide-Secrets $stderr
        if ($AllowFail) { return [pscustomobject]@{ AzFailed = $true; ExitCode = $code; Error = $msg } }
        throw "az $($ArgList[0..([Math]::Min(2, $ArgList.Count - 1))] -join ' ') failed (exit ${code}): $msg"
    }
    $joined = (@($out) -join "`n")
    if ($Text) { return $joined.Trim() }
    if ([string]::IsNullOrWhiteSpace($joined)) { return $null }
    try { return ($joined | ConvertFrom-Json -Depth 50) } catch { return $joined }
}

function Get-RestResource {
    <# Token audience for a REST URL. Other URLs need an explicit -Resource (D12: a bare resource ID has no known audience). #>
    param([Parameter(Mandatory)][string]$Url)
    if ($Url -like 'https://management.azure.com*') { return 'https://management.azure.com' }
    if ($Url -like 'https://graph.microsoft.com*') { return 'https://graph.microsoft.com' }
    if ($Url -like 'https://api.loganalytics.io*') { return 'https://api.loganalytics.io' }
    throw "No token audience is known for $(($Url -split '\?')[0]); pass -Resource."
}

function Get-AzToken {
    <# Access token for a resource, held in memory only. Cached until 5 minutes before expiry, then fetched again, so a long hook never uses a stale MFA token. #>
    param([Parameter(Mandatory)][string]$Resource, [switch]$Fresh)
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if (-not $Fresh -and $script:TokenCache.ContainsKey($Resource) -and ($script:TokenCache[$Resource].exp - 300) -gt $now) { return $script:TokenCache[$Resource].token }
    $t = Invoke-Az -ArgList @('account', 'get-access-token', '--resource', $Resource, '-o', 'json')
    $exp = $now + 600
    if ((Get-Prop $t 'expires_on')) { $exp = [long](Get-Prop $t 'expires_on') }
    elseif ((Get-Prop $t 'expiresOn')) { try { $exp = (ConvertTo-DateTimeOffset (Get-Prop $t 'expiresOn')).ToUnixTimeSeconds() } catch { $exp = $now + 600 } }
    $script:TokenCache[$Resource] = @{ token = [string]$t.accessToken; exp = $exp }
    return $script:TokenCache[$Resource].token
}

function Invoke-BearerRest {
    <#
    .SYNOPSIS Direct REST call with an in-memory bearer token. Returns @{ status; body; headers }. Never logs the token or body.
    .NOTES    -Resource fetches the token per call (refreshed before expiry; one retry with a fresh token after a 401). The response is decoded as UTF-8 and a leading
              BOM is stripped before JSON parsing (D6). A transport failure returns status -1 with an error text.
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
        elseif ($Method -in 'POST', 'PUT', 'PATCH') {
            # DEV-091: ARM answers 415 Unsupported Media Type to a bodyless POST without a Content-Type (getAuthToken of a Container Apps job). A write without a body now says application/json with an empty body
            # (Invoke-WebRequest would otherwise send application/x-www-form-urlencoded); a caller whose API needs a JSON object passes -Body @{}.
            $p.Body = ''; if (-not ($h.Keys | Where-Object { $_ -ieq 'Content-Type' })) { $p.ContentType = 'application/json' }
        }
        $transport = 0
        while ($true) {
            try { $resp = Invoke-WebRequest @p; break }
            catch {
                $ex = $_.Exception
                $innerMsg = if ($null -ne $ex.InnerException) { [string]$ex.InnerException.Message } else { '' }   # StrictMode-safe: an exception without an inner one (DEV-074 tests found it)
                $msg = Hide-Secrets (@($ex.Message, $innerMsg) -join ' ')
                if ($transport -lt $script:TransportRetries -and (Test-TransientTransportError -Text $msg -Method $Method -Exception $ex)) { $transport++; Start-RestBackoff -Seconds (Get-TransportBackoffSeconds -Attempt $transport); continue }
                return @{ status = -1; body = $null; headers = @{}; error = (Hide-Secrets ((@($ex.Message, $innerMsg) | Where-Object { $_ } | Select-Object -Unique) -join ' | ')); transportRetries = $transport }
            }
        }
        if ([int]$resp.StatusCode -eq 401 -and $attempt -eq 1 -and -not $Token) { continue }
        $raw = $resp.Content
        if ($raw -is [byte[]]) { $raw = [Text.Encoding]::UTF8.GetString($raw) }
        $text = ([string]$raw).TrimStart([char]0xFEFF)
        $parsed = $null
        if (-not [string]::IsNullOrWhiteSpace($text)) { try { $parsed = $text | ConvertFrom-Json -Depth 50 } catch { $parsed = $text } }
        return @{ status = [int]$resp.StatusCode; body = $parsed; headers = $resp.Headers }
    }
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

# ---------------------------------------------------------------------------------------------------------------
# DEV-090: in-step retries of TRANSIENT PLATFORM errors. One shared, pure classifier (`Get-RestRetryPlan`) and one bounded exponential backoff, used by Invoke-AzRest (ARM, Graph, Log Analytics) and Invoke-Az (az CLI text),
# so a phase no longer fails on a maintenance window or a throttle that the next attempt passes. What is retried (and only this):
#   apim-busy     API Management `ServiceLocked`, or HTTP 409 on an API Management resource whose text says locked / maintenance / in progress / being updated (a gateway that is busy with another operation):
#                 15, 30, 60, 90, 90, 90 s (6 retries);
#   throttled     HTTP 429, any method (Retry-After is honoured, capped at 90 s);
#   unavailable   HTTP 503, any method (the request was not processed);
#   server-error  HTTP 408, 500, 502, 504 for GET, PUT, PATCH, DELETE, and for POST only when the call says it is safe to repeat (-SafeToRepeat) or it is a Log Analytics query (read-only);
#   replication   HTTP 404 on Microsoft Graph, only when the call site asks for it (-RetryNotFound): the replication lag of a just-created object (a 404 is a normal answer elsewhere).
# Everything else (400, 401, 403, any other 404 or 409, 412, 422) is final: validation and authorization errors are never retried. Transport errors (reset, TLS, timeout) keep their own retries in Invoke-BearerRest.
# ---------------------------------------------------------------------------------------------------------------
$script:RestRetryMax = 5
$script:ApimBusyDelays = @(15, 30, 60, 90, 90, 90)

function Get-RestRetryAfterSeconds {
    <# Pure. The Retry-After header (seconds) of a response, or 0. The header collection can be a dictionary of string[] (Invoke-WebRequest) or of strings. #>
    param($Headers)
    if ($null -eq $Headers) { return 0 }
    $v = $null
    try { foreach ($k in @($Headers.Keys)) { if ([string]$k -ieq 'Retry-After') { $v = $Headers[$k]; break } } } catch { return 0 }
    if ($null -eq $v) { return 0 }
    $s = [string]@($v)[0]
    $n = 0.0
    if ([double]::TryParse($s, [System.Globalization.NumberStyles]::Float, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$n) -and $n -gt 0) { return $n }
    return 0
}

function Get-RestRetryPlan {
    <#
    Pure. Decides whether one failed REST answer is worth another attempt. `Attempt` = the retries already made for this call (0 on the first failure). Returns @{ Retry; Kind; DelaySeconds; Max }.
    `Status` is the HTTP status (0 when only a text is known, as for the az CLI); `Text` is the error text (code and message). No call, no sleep here.
    #>
    param([int]$Status = 0, [string]$Text = '', [string]$Method = 'GET', [string]$Url = '', [int]$Attempt = 0, [double]$RetryAfterSeconds = 0, [switch]$RetryNotFound, [switch]$SafeToRepeat)
    $none = @{ Retry = $false; Kind = ''; DelaySeconds = 0; Max = 0 }
    $isApim = $Url -match '(?i)/providers/Microsoft\.ApiManagement/'
    $isGraph = $Url -like 'https://graph.microsoft.com*'
    $isLogAnalytics = ($Url -like 'https://api.loganalytics.io*') -or ($Url -match '/api/query(\?|$)')
    $idempotent = $Method -in 'GET', 'PUT', 'PATCH', 'DELETE', 'HEAD'
    $kind = ''
    if ($Text -match '(?i)\bServiceLocked\b' -or ($Status -eq 409 -and ($isApim -or $Text -match '(?i)ApiManagement|API Management') -and $Text -match '(?i)locked|maintenance|in progress|being updated|another operation|ServiceBusy')) { $kind = 'apim-busy' }
    elseif ($Status -eq 429 -or ($Status -eq 0 -and $Text -match '(?i)TooManyRequests|\bHTTP 429\b|\(429\)')) { $kind = 'throttled' }
    elseif ($Status -eq 503 -or ($Status -eq 0 -and $Text -match '(?i)ServiceUnavailable|\bHTTP 503\b')) { $kind = 'unavailable' }
    elseif ($Status -in 408, 500, 502, 504 -or ($Status -eq 0 -and $Text -match '(?i)GatewayTimeout|BadGateway|InternalServerError|\bHTTP 50[024]\b')) {
        if ($idempotent -or $SafeToRepeat -or $isLogAnalytics) { $kind = 'server-error' }   # DEV-093: a text-only answer (Status 0) is no longer retried for a non-idempotent method: the request may have been processed
    }
    elseif ($Status -eq 404 -and $isGraph -and $RetryNotFound) { $kind = 'replication' }
    if (-not $kind) { return $none }
    $max = $script:RestRetryMax
    $backoff = [Math]::Min(60.0, 2.0 * [Math]::Pow(2, $Attempt))
    switch ($kind) {
        'apim-busy' { $max = $script:ApimBusyDelays.Count; $delay = [double]$script:ApimBusyDelays[[Math]::Min($Attempt, $script:ApimBusyDelays.Count - 1)] }
        'replication' { $max = 8; $delay = [Math]::Min(15.0, 2.0 * ($Attempt + 1)) }
        'throttled' { $delay = [Math]::Min(90.0, [Math]::Max($backoff, $RetryAfterSeconds)) }
        default { $delay = $backoff }
    }
    return @{ Retry = ($Attempt -lt $max); Kind = $kind; DelaySeconds = $delay; Max = $max }
}

function Invoke-AzRest {
    <#
    .SYNOPSIS ARM, Graph or Log Analytics call with a bearer token per call. Returns the parsed body; with -AllowFail a failure returns the AzFailed object
              (ExitCode = HTTP status, Retries = how many in-step retries ran). With -Raw the full @{ status; body; headers } is returned.
    .NOTES    DEV-090: transient platform errors are retried in the step (Get-RestRetryPlan: API Management ServiceLocked / 409 maintenance, 429, 503, 5xx of idempotent calls, Log Analytics 5xx), with bounded
              exponential backoff; validation and authorization errors never are. -RetryNotFound also retries a Graph 404 (replication lag of a just-created object). -SafeToRepeat marks a POST that may be repeated.
              -NoRetry turns it all off.
    #>
    param(
        [Parameter(Mandatory)][ValidateSet('GET', 'PUT', 'POST', 'PATCH', 'DELETE')][string]$Method,
        [Parameter(Mandatory)][string]$Url,
        [object]$Body,
        [string[]]$Headers = @(),
        [string]$Resource,
        [switch]$AllowFail,
        [switch]$Raw,
        [switch]$RetryNotFound,
        [switch]$SafeToRepeat,
        [switch]$NoRetry
    )
    $res = if ($Resource) { $Resource } else { Get-RestResource -Url $Url }
    $hdr = @{}
    foreach ($h in $Headers) { $i = $h.IndexOf('='); if ($i -gt 0) { $hdr[$h.Substring(0, $i)] = $h.Substring($i + 1) } }
    $retries = 0
    while ($true) {
        $r = Invoke-BearerRest -Method $Method -Url $Url -Resource $res -Body $Body -Headers $hdr
        if ($r.status -ge 200 -and $r.status -lt 300) { if ($Raw) { return $r } return $r.body }
        $msg = Get-RestErrorText -Result $r
        if (-not $NoRetry) {
            $plan = Get-RestRetryPlan -Status ([int]$r.status) -Text $msg -Method $Method -Url $Url -Attempt $retries -RetryAfterSeconds (Get-RestRetryAfterSeconds -Headers (Get-Prop $r 'headers')) -RetryNotFound:$RetryNotFound -SafeToRepeat:$SafeToRepeat
            if ($plan.Retry) {
                $retries++
                Write-Step "$Method $(($Url -split '\?')[0]) answered HTTP $($r.status) ($($plan.Kind)): retry $retries of $($plan.Max) in $([int]$plan.DelaySeconds) s."
                Start-RestBackoff -Seconds $plan.DelaySeconds
                continue
            }
        }
        break
    }
    if ($AllowFail) { return [pscustomobject]@{ AzFailed = $true; ExitCode = $r.status; Error = $msg; Retries = $retries } }
    throw "REST $Method $(($Url -split '\?')[0]) failed (HTTP $($r.status)): $msg$(if ($retries) { " (after $retries retries)" })"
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

function Get-GraphAll {
    <# Follows @odata.nextLink. Returns every item of a collection (or an AzFailed object when a page fails and -AllowFail is set). #>
    param([Parameter(Mandatory)][string]$Path, [string[]]$Headers = @(), [switch]$AllowFail, [string]$BaseUrl = 'https://graph.microsoft.com/v1.0')
    $items = [System.Collections.Generic.List[object]]::new()
    $url = "$BaseUrl$Path"
    for ($page = 0; $page -lt 50 -and $url; $page++) {
        $r = Invoke-AzRest -Method GET -Url $url -Headers $Headers -AllowFail:$AllowFail
        if (Test-AzFailed $r) { return $r }
        foreach ($i in @(Get-Prop $r 'value' @())) { $items.Add($i) }
        $url = [string](Get-Prop $r '@odata.nextLink' '')
    }
    return $items.ToArray()
}

# ---------------------------------------------------------------------------------------------------------------
# Context guard: tenant, subscription, interactive operator
# ---------------------------------------------------------------------------------------------------------------
function Connect-DemoContext {
    <#
    .SYNOPSIS Selects the sandbox subscription and ABORTS on any tenant or subscription mismatch. Signs in only when needed.
    .NOTES    Interactive mode (default): the deployment identity is the interactive MFA user (plan D17); a service principal or managed identity is refused, `az login --tenant` is the sign-in.
              Spn mode (DEMO_AUTH_MODE=Spn): the identity must be the certificate service principal DEMO_DEPLOYER_CLIENT_ID; any user, any other service principal or managed identity is refused,
              and the sign-in is `az login --service-principal` with the PEM (no prompt). Returns the `az account show` object.
    #>
    param([switch]$NoLogin)
    $mode = Get-DemoAuthMode
    $acct = Invoke-Az -ArgList @('account', 'show') -AllowFail -NoRelogin
    if ($mode -eq 'Spn') {
        $cfg = Get-DemoDeployerSettings
        $isDeployer = (-not (Test-AzFailed $acct)) -and ([string](Get-Prop $acct 'tenantId') -eq $script:DemoConst.TenantId) -and ([string](Get-PropPath $acct 'user.type') -eq 'servicePrincipal') -and ([string](Get-PropPath $acct 'user.name') -ieq $cfg.ClientId)
        if (-not $isDeployer) {
            if ($NoLogin) { throw "Active az context is not the deployer service principal $($cfg.ClientId) in tenant $($script:DemoConst.TenantId). Run: az login --service-principal --username $($cfg.ClientId) --certificate <pem> --tenant $($script:DemoConst.TenantId)" }
            Connect-DemoSpn
        }
    }
    else {
        $needLogin = (Test-AzFailed $acct) -or ([string](Get-Prop $acct 'tenantId') -ne $script:DemoConst.TenantId)
        if ($needLogin) {
            if ($NoLogin) { throw "Active az context is not tenant $($script:DemoConst.TenantId). Run: az login --tenant $($script:DemoConst.TenantId)" }
            Write-Step "Signing in explicitly to tenant $($script:DemoConst.TenantId) (the CLI default tenant is not the sandbox tenant)."
            $c = Get-AzCommand
            & $c.exe @($c.prefix) login --tenant $script:DemoConst.TenantId --allow-no-subscriptions --only-show-errors 1>$null
            if ($LASTEXITCODE -ne 0) { throw "az login --tenant $($script:DemoConst.TenantId) failed." }
        }
    }
    $null = Invoke-Az -ArgList @('account', 'set', '--subscription', $script:DemoConst.SubscriptionId)
    $acct = Invoke-Az -ArgList @('account', 'show')
    if ([string]$acct.tenantId -ne $script:DemoConst.TenantId) { throw "ABORT: active tenant $($acct.tenantId) is not the sandbox tenant $($script:DemoConst.TenantId)." }
    if ([string]$acct.id -ne $script:DemoConst.SubscriptionId) { throw "ABORT: active subscription $($acct.id) is not $($script:DemoConst.SubscriptionId)." }
    $userType = [string](Get-PropPath $acct 'user.type')
    if ($mode -eq 'Spn') {
        $cfg = Get-DemoDeployerSettings
        if ($userType -ne 'servicePrincipal' -or [string](Get-PropPath $acct 'user.name') -ine $cfg.ClientId) { throw "ABORT: DEMO_AUTH_MODE=Spn runs only as the deployer service principal $($cfg.ClientId), not as '$userType' $(Get-PropPath $acct 'user.name')." }
    }
    elseif ($userType -ne 'user') { throw "ABORT: the demo hooks run as the interactive MFA operator (a user), not as '$userType' (plan D17; sys.mfa-write and sys.mfa-delete). To run unattended as the certificate service principal set DEMO_AUTH_MODE=Spn." }
    return $acct
}

function Get-DemoOperator {
    <#
    .SYNOPSIS The signed-in deployment principal. Object ID, UPN or client ID are not secrets.
    .OUTPUTS  @{ oid; upn; displayName; principalType = 'User' | 'ServicePrincipal'; appId } . `upn` is the user principal name, or `spn:<clientId>` for the deployer (existing callers print it).
    .NOTES    Interactive: delegated Graph /me. Spn: the object ID is the `oid` claim of the deployer's own ARM token (no Graph permission or call needed), cross-checked against the client ID (`appid`).
    #>
    if (Test-DemoSpnMode) {
        if ($script:DemoOperatorCache) { return $script:DemoOperatorCache }
        $cfg = Get-DemoDeployerSettings
        $tok = Get-AzToken -Resource 'https://management.azure.com'
        $oid = [string](Get-JwtClaim -Token $tok -Name 'oid')
        $app = [string](Get-JwtClaim -Token $tok -Name 'appid')
        if (-not $app) { $app = [string](Get-JwtClaim -Token $tok -Name 'azp') }
        $tok = $null
        if (-not $oid) { throw 'The deployer token carries no oid claim.' }
        if ($app -and $app -ine $cfg.ClientId) { throw "ABORT: the signed-in application $app is not the deployer $($cfg.ClientId)." }
        $script:DemoOperatorCache = @{ oid = $oid; upn = "spn:$($cfg.ClientId)"; displayName = 'deployment service principal'; principalType = 'ServicePrincipal'; appId = $cfg.ClientId }
        return $script:DemoOperatorCache
    }
    $me = Invoke-Graph -Method GET -Path '/me?$select=id,userPrincipalName,displayName'
    return @{ oid = $me.id; upn = $me.userPrincipalName; displayName = $me.displayName; principalType = 'User'; appId = '' }
}

function Get-TenantVerifiedDomain {
    <# The initial `*.onmicrosoft.com` domain unless the tenant says otherwise; demo UPNs are tf.<short>@<this domain>. #>
    $d = Invoke-Graph -Method GET -Path '/domains?$select=id,isDefault,isVerified,isInitial' -AllowFail
    # DEMO_TENANT_DOMAIN is a preference (and the only source when Graph cannot answer); without it the tenant's own default domain is used.
    $configured = Get-DemoSetting -Name 'DEMO_TENANT_DOMAIN'
    if (Test-AzFailed $d) { if ($configured) { return $configured }; return (Get-DemoSetting -Name 'DEMO_TENANT_DOMAIN' -Required) }
    $ids = @($d.value | Where-Object { $_.isVerified } | ForEach-Object { $_.id })
    if ($configured -and ($ids -contains $configured)) { return $configured }
    $def = $d.value | Where-Object { $_.isDefault } | Select-Object -First 1
    if ($def) { return $def.id }
    if ($configured) { return $configured }
    return (Get-DemoSetting -Name 'DEMO_TENANT_DOMAIN' -Required)
}

# ---------------------------------------------------------------------------------------------------------------
# Paths, azd environment values, Entra manifest
# ---------------------------------------------------------------------------------------------------------------
function Get-DemoRoot { return $script:DemoRoot }

function Get-AzdEnvDir {
    param([Parameter(Mandatory)][string]$Environment)
    return (Join-Path (Join-Path $script:DemoRoot '.azure') (Assert-EnvironmentName $Environment))
}

function Set-AzdEnvValue {
    <# Writes one NON-SECRET value to the azd environment (`azd env set`) and to this process, so later steps of the same hook see it. #>
    param([Parameter(Mandatory)][string]$Name, [AllowEmptyString()][Parameter(Mandatory)][string]$Value, [string]$Environment)
    if ($Name -cnotmatch '^[A-Z][A-Z0-9_]*$') { throw "Invalid azd value name '$Name'." }
    if ($Value -match "[\r\n]") { throw "Value of $Name contains a line break." }
    $envArg = if ($Environment) { @('-e', $Environment) } else { @() }
    $exit = 0
    Push-Location -LiteralPath $script:DemoRoot   # DEV-108: azd resolves the project from the current folder
    try { & azd env set $Name $Value @envArg --no-prompt 2>&1 | Out-Null; $exit = $LASTEXITCODE } finally { Pop-Location }
    if ($exit -ne 0) { throw "azd env set $Name failed (exit $exit). Is azd on PATH and the environment selected?" }
    Set-Item -Path "Env:$Name" -Value $Value
}

function Get-EntraManifestPath {
    param([Parameter(Mandatory)][string]$Environment, [switch]$Removed)
    $name = if ($Removed) { 'entra-objects.removed.json' } else { 'entra-objects.json' }
    return (Join-Path (Get-AzdEnvDir $Environment) $name)
}

function Read-EntraManifest {
    <# The gitignored manifest `.azure/<env>/entra-objects.json`. Returns an empty manifest when the file does not exist. #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$Removed)
    $p = Get-EntraManifestPath -Environment $Environment -Removed:$Removed
    if (Test-Path $p) { return (Get-Content $p -Raw | ConvertFrom-Json -AsHashtable -Depth 30) }
    return @{ schemaVersion = 1; environment = $Environment; marker = (Get-DemoMarker $Environment); tenantId = $script:DemoConst.TenantId; entries = @() }
}

function Save-EntraManifest {
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][hashtable]$Manifest, [switch]$Removed)
    $p = Get-EntraManifestPath -Environment $Environment -Removed:$Removed
    $dir = Split-Path $p -Parent
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $tmp = "$p.tmp"
    Set-Content -Path $tmp -Value ($Manifest | ConvertTo-Json -Depth 30) -Encoding utf8
    Move-Item -Path $tmp -Destination $p -Force
}

function Add-EntraManifestEntry {
    <# Records every Entra object the demo creates, by object ID, BEFORE anything else happens to it (S7). kind: user | application | servicePrincipal | appRoleAssignment | roleAssignment | group #>
    param(
        [Parameter(Mandatory)][string]$Environment,
        [Parameter(Mandatory)][ValidateSet('user', 'application', 'servicePrincipal', 'appRoleAssignment', 'roleAssignment', 'group')][string]$Kind,
        [Parameter(Mandatory)][string]$Id,
        [string]$DisplayName = '',
        [hashtable]$Extra = @{}
    )
    $m = Read-EntraManifest -Environment $Environment
    $m.environment = $Environment
    $m.marker = Get-DemoMarker $Environment
    $m.tenantId = $script:DemoConst.TenantId
    $m.subscriptionId = $script:DemoConst.SubscriptionId
    $entries = @($m.entries)
    if (-not ($entries | Where-Object { $_.id -eq $Id -and $_.kind -eq $Kind })) {
        $entries += @(@{ kind = $Kind; id = $Id; displayName = $DisplayName; createdUtc = (Get-UtcStamp); extra = $Extra })
    }
    $m.entries = $entries
    Save-EntraManifest -Environment $Environment -Manifest $m
}

function Find-EntraManifestEntry {
    param([Parameter(Mandatory)][hashtable]$Manifest, [Parameter(Mandatory)][string]$Kind, [Parameter(Mandatory)][string]$LogicalName)
    foreach ($e in @($Manifest.entries)) {
        if ($e.kind -eq $Kind -and (Get-Prop (Get-Prop $e 'extra') 'logicalName') -eq $LogicalName) { return $e }
    }
    return $null
}

# ---------------------------------------------------------------------------------------------------------------
# Passwords: generated at run time, shown once, optionally kept in an operator-only DPAPI file (decision D18)
# ---------------------------------------------------------------------------------------------------------------
function New-RandomPassword {
    <# Cryptographically random, meets Entra complexity. Never logged. #>
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    $core = [Convert]::ToBase64String($bytes).Replace('+', 'x').Replace('/', 'y').Replace('=', 'z')
    return "Aa1!$core"
}

function Get-DemoSecretDir {
    param([Parameter(Mandatory)][string]$Environment)
    if (-not $IsWindows -or -not $env:LOCALAPPDATA) { throw 'The DPAPI-protected operator file needs Windows (%LOCALAPPDATA%). Run this from the operator Windows machine.' }
    return (Join-Path (Join-Path $env:LOCALAPPDATA 'cs22-demo') (Assert-EnvironmentName $Environment))
}

function Save-DemoCredentialFile {
    <#
    Operator-only file outside the repo: Export-Clixml of PSCredential objects is DPAPI-protected for the current Windows user and machine. Only with -IncludeSmokeClient.
    -TapsByUpn adds the Temporary Access Passes under the user name `tap:<upn>` (never `tf.<short>@...`, so the smoke client's password reader does not pick one up). A value is the pass itself (a string) or
    the table New-DemoPersonaTap returns (`@{ tap; startUtc; expiresUtc; lifetimeMinutes }`, what New-EntraUsers.ps1 passes): the pass is stored under `tap:<upn>` and its expiry, when known, as
    `tapexp:<upn>` (an ISO 8601 UTC string; not a secret, but kept in the same protected file) so the scenario runner's -AutoSignIn can refuse an expired pass before it opens a browser.
    (Before an earlier revision the table itself was cast to a string and "System.Collections.Hashtable" was stored instead of the pass.)
    Entries of an existing file for other users are KEPT (a partial run no longer drops the other personas); the entries of this call replace their own.
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][AllowEmptyCollection()][hashtable]$PasswordsByUpn, [AllowEmptyCollection()][hashtable]$TapsByUpn = @{})
    $dir = Get-DemoSecretDir -Environment $Environment
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $path = Join-Path $dir 'demo-users.clixml'
    $creds = [System.Collections.Generic.List[object]]::new()
    $replace = @{}
    foreach ($upn in $PasswordsByUpn.Keys) { $replace[[string]$upn] = $true }
    foreach ($upn in $TapsByUpn.Keys) { $replace["tap:$upn"] = $true; $replace["tapexp:$upn"] = $true }
    if (Test-Path $path) { try { foreach ($old in @(Import-Clixml -Path $path)) { if (-not $replace.ContainsKey([string]$old.UserName)) { $creds.Add($old) } } } catch { Write-Verbose 'The existing credential file could not be read; it is replaced.' } }
    foreach ($upn in $PasswordsByUpn.Keys) { $creds.Add([pscredential]::new($upn, (ConvertTo-SecureString -String $PasswordsByUpn[$upn] -AsPlainText -Force))) }
    foreach ($upn in $TapsByUpn.Keys) {
        $entry = $TapsByUpn[$upn]
        $isTable = $entry -is [System.Collections.IDictionary]
        $tapValue = if ($isTable) { [string]$entry['tap'] } else { [string]$entry }
        if (-not $tapValue) { continue }
        $creds.Add([pscredential]::new("tap:$upn", (ConvertTo-SecureString -String $tapValue -AsPlainText -Force)))
        $expiry = ''
        if ($isTable -and $entry['expiresUtc']) { try { $expiry = (ConvertTo-DateTimeOffset ([string]$entry['expiresUtc'])).UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ssZ', [System.Globalization.CultureInfo]::InvariantCulture) } catch { $expiry = '' } }
        if ($expiry) { $creds.Add([pscredential]::new("tapexp:$upn", (ConvertTo-SecureString -String $expiry -AsPlainText -Force))) }
        $tapValue = $null
    }
    @($creds) | Export-Clixml -Path $path
    return $path
}

function Remove-DemoCredentialFile {
    param([Parameter(Mandatory)][string]$Environment)
    try { $dir = Get-DemoSecretDir -Environment $Environment } catch { return $false }
    if (Test-Path $dir) { Remove-Item -Path $dir -Recurse -Force; return $true }
    return $false
}

function Write-OneTimeSecret {
    <#
    .SYNOPSIS Shows a secret ONCE, straight to the console device ([Console]::Out), so it is not part of any PowerShell output stream, transcript or captured hook output.
    .NOTES    Refused (returns $false and prints nothing) when stdout is redirected or a CI variable is set: the caller then tells the operator to re-run with -ResetPasswords in an interactive window.
    #>
    param([Parameter(Mandatory)][string]$Label, [Parameter(Mandatory)][string]$Secret)
    if ([Console]::IsOutputRedirected -or $env:CI -or $env:TF_BUILD -or $env:GITHUB_ACTIONS) { return $false }
    [Console]::Out.WriteLine(("    {0}  {1}" -f $Label, $Secret))
    return $true
}
