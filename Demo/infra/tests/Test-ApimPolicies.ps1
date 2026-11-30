#requires -Version 7.0
<#
.SYNOPSIS
    Policy-syntax pre-check (DEV-003 / DEV-004): proves that API Management SAVES every generated policy, on a small
    Consumption-tier probe service, before Gate B. Exit 0 = every policy saved; 1 = any failure.
.DESCRIPTION
    Why: the read-only gates (Test-ArmValidate.ps1 validate and what-if) only see the bootstrap policy. The generated MCP
    policies first reach API Management at postprovision step 7, after a ~28 min Developer-tier create, so a policy-expression
    error cost a full provision and teardown in gate an earlier run (DEV-003, DEV-004). API Management compiles policy
    expressions when a policy is saved; no offline tool does that. This script does the save on a throwaway API of a
    long-lived probe service (Demo/infra/probe/apim-policyprobe.bicep, resource group rg-tfdemo-policyprobe, Consumption,
    per-call billing, effectively zero idle cost).

    For each *.xml in -PolicyDir (and, with -SelfTest, the fixtures in Demo/infra/tests/fixtures/apim-probe):
      1. Offline analysis (also the whole of -DryRun): XML well-formedness (warning only: format=rawxml is more lenient than
         XML), named values {{name}} (outside XML comments), literal backend-id / fragment-id references, other references
         API Management may resolve on save (certificate-id, schema-id, logger-id, authorization-provider-id; reported, not
         created), elements that the Consumption tier does not offer (table below), and lint H1 (see Notes).
      2. Placeholders: every missing named value is created with a non-secret dummy value (secret=false), every missing
         backend with url https://policy-probe.invalid/<id>, every missing fragment as an empty <fragment/>. Existing ones are
         never changed. Placeholders are LEFT in the probe on purpose (no cost, faster next run); -RemoveProbe deletes them
         with the probe.
      3. Tier handling: each Consumption-unsupported element is replaced, in a copy of the text only, by a set-variable
         surrogate per expression-valued attribute (so its expressions still compile) and a comment padded with the same
         number of line breaks (so API Management line numbers still point at the original file). The element is reported
         SKIPPED-TIER with its line; the rest of the file is still validated.
      4. A throwaway API (id and path pp-<utc>-<rand>-<n>, https, no subscription, serviceUrl https://policy-probe.invalid)
         is created, the policy is PUT at API scope with format=rawxml over HTTPS to ARM (Invoke-WebRequest, see the ARM
         transport section: not `az rest`, DEV-057), the outcome is recorded (HTTP status, API Management error code,
         message, line and position; on a save the policy is read back), and the API is deleted (finally block). Leftover pp-* APIs
         of an interrupted run are deleted at the start of the next run: do not run two probe runs at the same time.

    Per-file status: PASS (saved), FAIL (refused by API Management: HTTP 400/422 with an ARM error body; message, line,
    position, category expression|reference|other), SKIPPED-TIER (refused for a tier reason that the element table does not
    cover: not validated, counts as a failure; add the element to $ConsumptionUnsupported), or PROBE-ERROR (the probe could
    not obtain a verdict: transport or token failure, client crash, 401/403/404/409/429, ARM 5xx after retries, or a 4xx
    without an ARM error body; never counted as a refusal, exit 1, fix the probe and re-run). Element-level SKIPPED-TIER
    entries do not fail a file. A failure outside the per-file loop (sign-in, listing, probe lifecycle) is also PROBE-ERROR.
    Fixture expectations by file name: *.expect-fail.xml must be REFUSED (PASS when refused), *.expect-pass.xml must be
    saved, *.diag.xml is informational (INFO-SAVED / INFO-REFUSED, never changes the exit code). Any other name must be saved.

    -EnsureProbe   creates rg-tfdemo-policyprobe (tags purpose=policy-probe, azd-env=none and the four tenant governance opt-out tags of
                   Demo/infra/mcaps-tags.json, resource-group level only) and the probe service if absent; on an existing group
                   it merges any missing tenant governance tag (az tag update --operation Merge)
                   (idempotent; purges a soft-deleted apim-tfdemo-pp-* first; waits for provisioningState Succeeded).
    -RemoveProbe   deletes rg-tfdemo-policyprobe (only if it carries tag purpose=policy-probe) and purges the soft-deleted
                   probe service, so a later -EnsureProbe can reuse the name. Runs after the tests when combined.
    -DryRun        offline only: no az call, no sign-in. Parses the policies and lists the placeholders it would create.
    -SelfTest      adds the bundled fixtures; d-gs6-01-issuer-pin.expect-fail.xml proves the probe reproduces the earlier-run
                   refusal (if it is saved, the probe's PASS results are not evidence).

    Never prints or writes a secret: placeholder values are dummies (names only are printed), the ARM bearer token
    (az account get-access-token, once per run, refreshed near expiry) is kept in memory only and cleared at exit, and every API Management message is passed through a redaction filter (JWT-shaped
    strings, Bearer values, sig=/key=/secret=/password=/token= values). Policy text is not written to the evidence (SHA-256 and line count).
    The subscription is passed explicitly to every call; the caller's default subscription is never changed.

    Needs: az >= 2.60 (Bicep for -EnsureProbe), signed in (operator or the deployer SPN). Rights: Contributor on
    rg-tfdemo-policyprobe for the tests; at subscription scope for -EnsureProbe (resource group create, purge of a
    soft-deleted service) and -RemoveProbe.

    Examples (run from the repository root or Demo/; paths are resolved as given):
      pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -PolicyDir Demo/src/agents/build/out/policies -DryRun
      pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <sub> -Location swedencentral `
          -PolicyDir Demo/src/agents/build/out/policies -EvidencePath Demo/scripts/skeleton/out/evidence/apim-policy-probe.json `
          -EnsureProbe -SelfTest
      pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <sub> -RemoveProbe
.NOTES
    Consumption-tier policy availability: "Azure API Management policy reference" (learn.microsoft.com, api-management-policies,
    page dated 2026-08-24). Of the elements the demo MCP policies use, only rate-limit-by-key and quota-by-key are "No" on
    Consumption; validate-azure-ad-token, authentication-managed-identity, trace, choose, set-variable, set-header,
    return-response and set-status are "Yes". Residual gap: those two elements are only proven on the Developer tier
    (G0 re-run) and their literal attributes are not validated here; their expression attributes are (surrogates).
    Other residual gaps: the probe API is an HTTP API, not an MCP-type API; the probe has no managed identity, so a save-time
    check of authentication-managed-identity client-id (not observed) would surface as FAIL category other.
    Lint H1 (hypothesis, unproven): with format=rawxml, an attribute expression that quotes its C# literals as &quot; and
    contains "//" (for example https://) may be scanned as a C# line comment, the DEV-003 shape. The fixtures
    h1-no-double-slash.diag.xml and fix-shape-multistatement.diag.xml test it on the probe.
#>
[CmdletBinding()]
param(
    [string]$SubscriptionId = $env:AZURE_SUBSCRIPTION_ID,
    [string]$Location = 'swedencentral',
    [string]$PolicyDir,
    [string]$EvidencePath,
    [switch]$EnsureProbe,
    [switch]$RemoveProbe,
    [switch]$DryRun,
    [switch]$SelfTest,
    # Override a placeholder value (name -> value). Values are stored as NON-secret named values: never pass a secret.
    [hashtable]$PlaceholderValues = @{},
    [ValidateRange(5, 120)]
    [int]$ProbeTimeoutMinutes = 45
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# --- constants ---------------------------------------------------------------------------------------------------------
$ResourceGroup = 'rg-tfdemo-policyprobe'          # must never match cs22demo* (the skeleton teardown scope)
$ProbePrefix = 'apim-tfdemo-pp-'
$ApiVersion = '2024-05-01'
$DeploymentName = 'apim-policyprobe'
$ProbeTemplate = Join-Path (Split-Path -Parent $PSScriptRoot) 'probe/apim-policyprobe.bicep'
# tenant governance tags (user): resource-group level only, single source Demo/infra/mcaps-tags.json.
$McapsTags = Get-Content -Raw (Join-Path (Split-Path -Parent $PSScriptRoot) 'mcaps-tags.json') | ConvertFrom-Json -AsHashtable
$McapsTagArgs = @($McapsTags.Keys | Sort-Object | ForEach-Object { "$_=$($McapsTags[$_])" })
$FixtureDir = Join-Path $PSScriptRoot 'fixtures/apim-probe'
# Policies the Consumption tier does not offer (policy reference, page dated 2026-08-24; azure-openai-* are the older names of
# the llm-* policies and share their availability). Keep in sync with that page.
$ConsumptionUnsupported = [ordered]@{
    'rate-limit-by-key'               = 'Limit call rate by key: Consumption No'
    'quota-by-key'                    = 'Set usage quota by key: Consumption No'
    'llm-token-limit'                 = 'Limit LLM API token usage: Consumption No'
    'azure-openai-token-limit'        = 'Limit Azure OpenAI token usage: Consumption No (llm-token-limit)'
    'llm-emit-token-metric'           = 'Emit LLM token metrics: Consumption No'
    'azure-openai-emit-token-metric'  = 'Emit Azure OpenAI token metrics: Consumption No (llm-emit-token-metric)'
    'send-service-bus-message'        = 'Send message to Service Bus (preview): classic only'
    'publish-to-dapr'                 = 'Dapr: self-hosted only'
    'invoke-dapr-binding'             = 'Dapr: self-hosted only'
    'sql-data-source'                 = 'GraphQL SQL resolver: Consumption No'
    'cosmosdb-data-source'            = 'GraphQL Cosmos DB resolver: Consumption No'
}
$OtherRefAttributes = @('certificate-id', 'schema-id', 'logger-id', 'authorization-provider-id')

if ($ResourceGroup -like '*cs22demo*') { throw 'Probe resource group must not match cs22demo* (skeleton teardown scope).' }

# --- helpers -----------------------------------------------------------------------------------------------------------
function Write-Step([string]$Message) { Write-Host ("[{0:HH:mm:ss}Z] {1}" -f [DateTime]::UtcNow, $Message) }

function Protect-Text([string]$Text) {
    if (-not $Text) { return $Text }
    $t = [regex]::Replace($Text, 'eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*', '<redacted-jwt>')
    $t = [regex]::Replace($t, '(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+', 'Bearer <redacted>')
    $t = [regex]::Replace($t, '(?i)("?access_?token"?\s*[:=]\s*"?)[^"\s,}]+', '$1<redacted>')
    $t = [regex]::Replace($t, '(?i)\b(sig|key|secret|password|token|client_secret)=([^&\s"'']+)', '$1=<redacted>')
    return $t
}

function Get-Prop($Object, [string]$Name) {
    if ($null -eq $Object) { return $null }
    $p = $Object.PSObject.Properties[$Name]
    if ($p) { return $p.Value } else { return $null }
}

function Get-LineOf([string]$Text, [int]$Index) {
    $line = 1
    for ($k = 0; $k -lt $Index -and $k -lt $Text.Length; $k++) { if ($Text[$k] -eq "`n") { $line++ } }
    return $line
}

function Get-ExpectationOf([string]$FileName) {
    if ($FileName -match '\.expect-fail\.xml$') { return 'fail' }
    if ($FileName -match '\.diag\.xml$') { return 'diag' }
    return 'pass'
}

function Get-PlaceholderValue([string]$Name) {
    if ($PlaceholderValues.ContainsKey($Name)) { return [string]$PlaceholderValues[$Name] }
    switch -Regex ($Name) {
        '(^|-)ks-' { return 'running' }
        '-uri$' { return 'api://00000000-0000-0000-0000-000000000000' }
        '-url$' { return 'https://policy-probe.invalid/' }
        '(^|-)oid(-|$)|tenant-id$|client-id$|-id$' { return '00000000-0000-0000-0000-000000000000' }
        'audience' { return 'api://policy-probe-placeholder' }
        default { return 'policy-probe-placeholder' }
    }
}

function Get-PlaceholderKind([string]$Value) {
    if ($Value -match '^[0-9a-fA-F-]{36}$') { return 'guid' }
    if ($Value -match '^(api|https?)://') { return 'uri' }
    return 'text'
}

# Offline analysis of one policy file. Indices of all matches refer to the original text (comments are blanked, not removed).
function Get-PolicyAnalysis([System.IO.FileInfo]$File) {
    $text = [System.IO.File]::ReadAllText($File.FullName)
    if ($text.Length -gt 0 -and $text[0] -eq [char]0xFEFF) { $text = $text.Substring(1) }
    $sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $File.FullName).Hash.ToLowerInvariant()
    $lineCount = ($text -split "`n").Count

    # Blank XML comments (keep line breaks and length) so references and elements inside comments are ignored.
    $scanChars = $text.ToCharArray()
    $commentSpans = [System.Collections.Generic.List[object]]::new()
    foreach ($m in [regex]::Matches($text, '(?s)<!--.*?-->')) {
        $commentSpans.Add(@($m.Index, ($m.Index + $m.Length)))
        for ($k = $m.Index; $k -lt $m.Index + $m.Length; $k++) { if ($scanChars[$k] -ne "`n" -and $scanChars[$k] -ne "`r") { $scanChars[$k] = ' ' } }
    }
    $scan = [string]::new($scanChars)

    $wellFormed = $true; $xmlError = $null; $rootName = $null
    try {
        $doc = [System.Xml.XmlDocument]::new(); $doc.XmlResolver = $null; $doc.LoadXml($text)
        $rootName = $doc.DocumentElement.LocalName
    }
    catch [System.Xml.XmlException] {
        $wellFormed = $false
        $xmlError = [ordered]@{ message = $_.Exception.Message; line = $_.Exception.LineNumber; position = $_.Exception.LinePosition }
    }

    $namedValues = @([regex]::Matches($scan, '\{\{\s*([^{}]+?)\s*\}\}') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
    $backends = [System.Collections.Generic.List[string]]::new()
    $fragments = [System.Collections.Generic.List[string]]::new()
    $otherRefs = [System.Collections.Generic.List[object]]::new()
    foreach ($m in [regex]::Matches($scan, '(?<![\w-])(backend-id|fragment-id|certificate-id|schema-id|logger-id|authorization-provider-id)\s*=\s*(?:"([^"]*)"|''([^'']*)'')')) {
        $attr = $m.Groups[1].Value
        $val = if ($m.Groups[2].Success) { $m.Groups[2].Value } else { $m.Groups[3].Value }
        if (-not $val -or $val.StartsWith('@') -or $val.Contains('{{')) { continue }   # runtime value: nothing to pre-create
        switch ($attr) {
            'backend-id' { if (-not $backends.Contains($val)) { $backends.Add($val) } }
            'fragment-id' { if (-not $fragments.Contains($val)) { $fragments.Add($val) } }
            default { $otherRefs.Add([ordered]@{ attribute = $attr; value = $val; line = (Get-LineOf $text $m.Index) }) }
        }
    }

    # Consumption-unsupported elements: locate the full element span, collect expression attributes for surrogates.
    $skips = [System.Collections.Generic.List[object]]::new()
    $spans = [System.Collections.Generic.List[object]]::new()
    $attrPattern = '(?:\s+[^\s=/>]+\s*=\s*(?:"[^"]*"|''[^'']*''))*\s*(/?)>'
    foreach ($el in $ConsumptionUnsupported.Keys) {
        $escaped = [regex]::Escape($el)
        $startRe = [regex]::new("<$escaped(?=[\s/>])")
        $tagRe = [regex]::new("\G<$escaped$attrPattern")
        foreach ($s in $startRe.Matches($scan)) {
            $tag = $tagRe.Match($scan, $s.Index)
            if (-not $tag.Success) { continue }
            $end = $tag.Index + $tag.Length
            if ($tag.Groups[1].Value -ne '/') {
                $close = [regex]::new("</$escaped\s*>").Match($scan, $end)
                if (-not $close.Success) { continue }
                $end = $close.Index + $close.Length
            }
            $exprAttrs = @()
            foreach ($a in [regex]::Matches($text.Substring($tag.Index, $tag.Length), '([^\s=/>]+)\s*=\s*(?:"([^"]*)"|''([^'']*)'')')) {
                $q = if ($a.Groups[2].Success) { '"' } else { "'" }
                $v = if ($a.Groups[2].Success) { $a.Groups[2].Value } else { $a.Groups[3].Value }
                if ($v.TrimStart().StartsWith('@')) { $exprAttrs += , @($a.Groups[1].Value, $q, $v) }
            }
            $line = Get-LineOf $text $tag.Index
            $skips.Add([ordered]@{ element = $el; line = $line; reason = $ConsumptionUnsupported[$el]; expressionAttributesCompiled = @($exprAttrs | ForEach-Object { $_[0] }) })
            $spans.Add([pscustomobject]@{ Start = $tag.Index; End = $end; Element = $el; ExprAttrs = $exprAttrs })
        }
    }
    # Build the probe text: replace spans from the end so earlier indices stay valid.
    $probeText = $text
    $n = 0
    foreach ($sp in ($spans | Sort-Object Start -Descending)) {
        $orig = $text.Substring($sp.Start, $sp.End - $sp.Start)
        $breaks = ([regex]::Matches($orig, "`n")).Count
        $sur = ''
        foreach ($ea in $sp.ExprAttrs) { $n++; $sur += "<set-variable name=`"policy-probe-surrogate-$n`" value=$($ea[1])$($ea[2])$($ea[1]) />" }
        $comment = "<!-- policy-probe: $($sp.Element) replaced (not on the Consumption tier)" + ("`n" * $breaks) + ' -->'
        $probeText = $probeText.Substring(0, $sp.Start) + $sur + $comment + $probeText.Substring($sp.End)
    }

    # Lint H1 (unproven hypothesis, see .NOTES): &quot;-quoted literals plus "//" inside one attribute expression.
    $lint = [System.Collections.Generic.List[object]]::new()
    foreach ($m in [regex]::Matches($scan, '([^\s=/>]+)\s*=\s*"(@[^"]*)"')) {
        $v = $m.Groups[2].Value
        if ($v.Contains('&quot;') -and $v.Contains('//')) {
            $lint.Add([ordered]@{ rule = 'H1-rawxml-quot-double-slash'; attribute = $m.Groups[1].Value; line = (Get-LineOf $text $m.Index); note = 'unproven hypothesis for DEV-003; confirm on the probe' })
        }
    }

    return [pscustomobject]@{
        File = $File.FullName; Name = $File.Name; Sha256 = $sha; Lines = $lineCount; Expectation = (Get-ExpectationOf $File.Name)
        WellFormed = $wellFormed; XmlError = $xmlError; Root = $rootName
        NamedValues = $namedValues; Backends = @($backends); Fragments = @($fragments); OtherRefs = @($otherRefs)
        TierSkips = @($skips); Lint = @($lint); ProbeText = $probeText
    }
}

# az wrapper: never throws on a non-zero exit; stderr captured separately; nothing echoed.
function Invoke-Az([string[]]$Arguments) {
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $all = & az @Arguments 2>&1; $code = $LASTEXITCODE } finally { $ErrorActionPreference = $prev }
    $out = @($all | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] }) -join "`n"
    $err = @($all | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { $_.ToString() }) -join "`n"
    return [pscustomobject]@{ ExitCode = $code; Stdout = $out; Stderr = $err }
}

# --- ARM transport (DEV-057) -----------------------------------------------------------------------------------------
# Every ARM call goes through Invoke-WebRequest with a bearer token, never `az rest`: az 2.93 on Windows (python -I, cp1252 stdout)
# crashes with UnicodeEncodeError when it prints the UTF-8 BOM that API Management puts in front of a 2xx policy PUT/GET body, and
# PYTHONIOENCODING cannot help (-I ignores PYTHON* variables). The token comes from `az account get-access-token` once per run,
# is refreshed 5 min before expiry or once on a 401, lives only in $script:Arm.Token, and is never printed or written.
# Response bodies are read as bytes and decoded as UTF-8 with a leading BOM removed. 429, 409 and 5xx (and a transport failure)
# are retried; Retry-After is honoured (capped at 60 s).
$script:Arm = @{ Endpoint = $null; Resource = $null; Token = $null; ExpiresUtc = [DateTime]::MinValue }
$script:ArmRetryBaseSeconds = 5
# Text of a client crash (Python traceback, encoding error). Never an API Management verdict.
$ClientCrashPattern = '(?i)Traceback \(most recent call last\)|UnicodeEncodeError|UnicodeDecodeError|''charmap'' codec|codec can''t (en|de)code'

function Get-ArmEndpoint {
    if (-not $script:Arm.Endpoint) {
        $r = Invoke-Az @('cloud', 'show', '--query', 'endpoints.resourceManager', '--only-show-errors', '--output', 'tsv')
        $ep = if ($r.ExitCode -eq 0 -and $r.Stdout -match '^https://\S+$') { $r.Stdout.Trim() } else { 'https://management.azure.com/' }
        $script:Arm.Endpoint = $ep.TrimEnd('/')
        $script:Arm.Resource = $script:Arm.Endpoint + '/'
    }
    return $script:Arm.Endpoint
}

function Get-ArmToken([switch]$Force) {
    if (-not $Force -and $script:Arm.Token -and [DateTime]::UtcNow.AddMinutes(5) -lt $script:Arm.ExpiresUtc) { return $script:Arm.Token }
    $null = Get-ArmEndpoint
    $r = Invoke-Az @('account', 'get-access-token', '--subscription', $SubscriptionId, '--resource', $script:Arm.Resource, '--only-show-errors', '--output', 'json')
    try {
        # stdout holds the token: only stderr (redacted) may reach a message.
        if ($r.ExitCode -ne 0) { throw "az account get-access-token failed (exit $($r.ExitCode)): $(Protect-Text $r.Stderr)" }
        $o = $null; try { $o = $r.Stdout | ConvertFrom-Json } catch { $o = $null }
        $tok = Get-Prop $o 'accessToken'
        if (-not $tok) { throw 'az account get-access-token returned no accessToken.' }
        $exp = [DateTime]::UtcNow.AddMinutes(30)
        $epoch = Get-Prop $o 'expires_on'
        $local = Get-Prop $o 'expiresOn'
        if ($epoch) { $exp = [DateTimeOffset]::FromUnixTimeSeconds([long]$epoch).UtcDateTime }
        elseif ($local) { $d = [DateTime]::MinValue; if ([DateTime]::TryParse([string]$local, [ref]$d)) { $exp = $d.ToUniversalTime() } }
        $script:Arm.Token = $tok; $script:Arm.ExpiresUtc = $exp
        return $tok
    }
    finally { $r = $null; $o = $null }
}

# BOM-tolerant decoding of a response body (UTF-8; a leading U+FEFF is removed).
function ConvertFrom-ArmBytes([byte[]]$Bytes) {
    if ($null -eq $Bytes -or $Bytes.Length -eq 0) { return '' }
    return [System.Text.UTF8Encoding]::new($false, $false).GetString($Bytes).TrimStart([char]0xFEFF)
}

# One HTTP exchange. Never throws: a failure without an HTTP status (token, DNS, TLS, timeout) is TransportError.
function Send-ArmRequest([string]$Method, [string]$Uri, [hashtable]$Headers, [byte[]]$Payload, [switch]$RefreshToken) {
    $h = $null
    try {
        $h = @{}; foreach ($k in $Headers.Keys) { $h[$k] = $Headers[$k] }
        $h['Authorization'] = 'Bearer ' + (Get-ArmToken -Force:$RefreshToken)
        $p = @{ Method = $Method; Uri = $Uri; Headers = $h; SkipHttpErrorCheck = $true; TimeoutSec = 120; ErrorAction = 'Stop' }
        if ($null -ne $Payload) { $p.Body = $Payload; $p.ContentType = 'application/json; charset=utf-8' }
        $prevProgress = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
        try { $resp = Invoke-WebRequest @p } finally { $ProgressPreference = $prevProgress }
        $bytes = if ($resp.RawContentStream) { $resp.RawContentStream.ToArray() } else { [byte[]]@() }
        $retryAfter = $null
        foreach ($k in @($resp.Headers.Keys)) {
            if ($k -ieq 'Retry-After') { $n = 0; if ([int]::TryParse([string](@($resp.Headers[$k])[0]), [ref]$n)) { $retryAfter = $n } }
        }
        return [pscustomobject]@{ Status = [int]$resp.StatusCode; Body = (ConvertFrom-ArmBytes $bytes); RetryAfter = $retryAfter; TransportError = $null }
    }
    catch {
        return [pscustomobject]@{ Status = $null; Body = ''; RetryAfter = $null; TransportError = (Protect-Text ("{0}: {1}" -f $_.Exception.GetType().Name, $_.Exception.Message)) }
    }
    finally { $h = $null; $p = $null }
}

# ARM REST call. Relative URLs get the ARM endpoint of the active cloud. Headers as KEY=VALUE strings. Never throws.
# Returns Ok (2xx), NotFound (404), Status (null on a transport failure), Json, Body (decoded), Stderr (a redacted one-line
# description of a failure, for messages), TransportError, Attempts.
function Invoke-Arm([string]$Method, [string]$Url, $Body, [string[]]$Headers = @(), [int]$Retries = 3) {
    $uri = if ($Url -match '^https?://') { $Url } else { (Get-ArmEndpoint) + '/' + $Url.TrimStart('/') }
    $hdr = @{}
    foreach ($kv in @($Headers)) { if ($kv) { $pair = $kv -split '=', 2; $hdr[$pair[0]] = $(if ($pair.Count -gt 1) { $pair[1] } else { '' }) } }
    $payload = $null
    if ($null -ne $Body) { $payload = [System.Text.UTF8Encoding]::new($false).GetBytes(($Body | ConvertTo-Json -Depth 20 -Compress)) }
    $refresh = $false; $refreshed = $false; $res = $null; $attempt = 0
    while ($true) {
        $attempt++
        $res = Send-ArmRequest -Method $Method -Uri $uri -Headers $hdr -Payload $payload -RefreshToken:$refresh
        $refresh = $false
        if ($res.Status -eq 401 -and -not $refreshed) { $refreshed = $true; $refresh = $true; continue }   # expired/revoked token: one refresh
        $transient = ($null -eq $res.Status) -or $res.Status -eq 429 -or $res.Status -eq 409 -or $res.Status -ge 500
        if (-not $transient -or $attempt -ge $Retries) { break }
        $delay = if ($null -ne $res.RetryAfter) { [Math]::Min(60, [Math]::Max(0, $res.RetryAfter)) } else { $script:ArmRetryBaseSeconds * $attempt }
        if ($delay -gt 0) { Start-Sleep -Seconds $delay }
    }
    $ok = ($null -ne $res.Status) -and $res.Status -ge 200 -and $res.Status -lt 300
    $json = $null
    if ($res.Body -and $res.Body.Trim()) { try { $json = $res.Body | ConvertFrom-Json -Depth 50 } catch { $json = $null } }
    $detail = if ($res.TransportError) { "transport error (no HTTP response): $($res.TransportError)" }
              elseif (-not $ok) { "HTTP $($res.Status): $(Protect-Text $res.Body)" } else { '' }
    return [pscustomobject]@{ Ok = $ok; NotFound = ($res.Status -eq 404); Status = $res.Status; Json = $json; Body = $res.Body; Stderr = $detail; TransportError = $res.TransportError; Attempts = $attempt }
}

# Classifier of a policy PUT response (unit-tested in Test-ApimPolicies.Transport.Tests.ps1):
#   saved        2xx
#   refused      400/422 with an ARM error body (API Management's verdict on the policy: ValidationError, line, position)
#   probe-error  everything else: no HTTP status (transport, token, client crash), crash text, 401/403/404/409/429, 5xx, or a
#                4xx without an ARM error body. A probe error is never reported as a policy refusal.
function Get-ArmOutcome($Response) {
    if ($null -eq $Response) { return 'probe-error' }
    $status = Get-Prop $Response 'Status'
    if ($null -eq $status -or [int]$status -le 0) { return 'probe-error' }
    $status = [int]$status
    if ($status -ge 200 -and $status -lt 300) { return 'saved' }
    if ($status -in @(400, 422)) {
        $o = $null; try { $o = [string](Get-Prop $Response 'Body') | ConvertFrom-Json -Depth 50 } catch { $o = $null }
        if ($o -and (Get-Prop $o 'error') -and (Get-Prop (Get-Prop $o 'error') 'code')) { return 'refused' }
    }
    return 'probe-error'
}

# Per-file status from expectation and outcome (see .DESCRIPTION). PROBE-ERROR is its own status for every expectation.
function Get-ResultStatus([string]$Expectation, [string]$Outcome, $Err) {
    if ($Outcome -notin @('saved', 'refused')) { return 'PROBE-ERROR' }
    switch ($Expectation) {
        'diag' { if ($Outcome -eq 'saved') { return 'INFO-SAVED' } else { return 'INFO-REFUSED' } }
        # A refusal proves the probe reproduces the DEV-003 class only when API Management names an expression problem.
        'fail' { if ($Outcome -eq 'refused' -and (Get-Prop ([pscustomobject]$Err) 'category') -eq 'expression') { return 'PASS' } else { return 'FAIL' } }
        default {
            if ($Outcome -eq 'saved') { return 'PASS' }
            if ((Get-Prop ([pscustomobject]$Err) 'category') -eq 'tier') { return 'SKIPPED-TIER' }
            return 'FAIL'
        }
    }
}
function ConvertFrom-ArmError([string]$Stderr) {
    $code = $null; $msgs = [System.Collections.Generic.List[string]]::new(); $targets = [System.Collections.Generic.List[string]]::new()
    $i = $Stderr.IndexOf('{'); $j = $Stderr.LastIndexOf('}')
    if ($i -ge 0 -and $j -gt $i) {
        try {
            $o = $Stderr.Substring($i, $j - $i + 1) | ConvertFrom-Json -Depth 50
            $e = Get-Prop $o 'error'; if (-not $e) { $e = $o }
            $code = Get-Prop $e 'code'
            $m = Get-Prop $e 'message'; if ($m) { $msgs.Add([string]$m) }
            $t = Get-Prop $e 'target'; if ($t) { $targets.Add([string]$t) }
            foreach ($d in @(Get-Prop $e 'details')) {
                if ($null -eq $d) { continue }
                $dm = Get-Prop $d 'message'; if ($dm -and -not $msgs.Contains([string]$dm)) { $msgs.Add([string]$dm) }
                $dt = Get-Prop $d 'target'; if ($dt -and -not $targets.Contains([string]$dt)) { $targets.Add([string]$dt) }
            }
        }
        catch { }
    }
    if ($msgs.Count -eq 0) { $msgs.Add(($Stderr -replace '^\s*ERROR:\s*', '').Trim()) }
    $all = ($msgs -join ' | ')
    $line = $null; $pos = $null
    $lp = [regex]::Match($all, '(?i)Line\s+(\d+),\s*position\s+(\d+)')
    if ($lp.Success) { $line = [int]$lp.Groups[1].Value; $pos = [int]$lp.Groups[2].Value }
    $category = 'other'
    if ($all -match '(?i)(not (supported|allowed|available)|unsupported)[^|]{0,120}(sku|tier|consumption)|consumption[^|]{0,120}(not (supported|allowed|available)|unsupported)') { $category = 'tier' }
    elseif ($all -match '(?i)(named value|property|backend|fragment|certificate|logger|schema)[^|]{0,80}(not found|does not exist|doesn''t exist|cannot be found|could not be found)') { $category = 'reference' }
    elseif ($all -match '(?i)expression') { $category = 'expression' }
    return [ordered]@{ code = $code; category = $category; message = (Protect-Text $all); targets = @($targets); line = $line; position = $pos }
}

function Wait-Until([scriptblock]$Condition, [int]$TimeoutSeconds, [int]$IntervalSeconds = 5, [string]$What = 'condition') {
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ($true) {
        if (& $Condition) { return }
        if ([DateTime]::UtcNow -gt $deadline) { throw "Timed out after $TimeoutSeconds s waiting for $What." }
        Start-Sleep -Seconds $IntervalSeconds
    }
}

# --- probe lifecycle ---------------------------------------------------------------------------------------------------
function Get-ProbeGroup {
    $r = Invoke-Arm GET "/subscriptions/$SubscriptionId/resourcegroups/$($ResourceGroup)?api-version=2021-04-01"
    if ($r.Ok) { return $r.Json }
    if ($r.NotFound) { return $null }
    throw "Reading resource group $ResourceGroup failed: $(Protect-Text $r.Stderr)"
}

function Assert-ProbeGroupTag($Group) {
    $tags = Get-Prop $Group 'tags'
    if ((Get-Prop $tags 'purpose') -ne 'policy-probe') { throw "Resource group $ResourceGroup exists without tag purpose=policy-probe: refusing to use or delete it." }
}

function Get-ProbeService {
    $r = Invoke-Arm GET "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service?api-version=$ApiVersion"
    if (-not $r.Ok) { if ($r.NotFound) { return $null }; throw "Listing API Management services failed: $(Protect-Text $r.Stderr)" }
    $svc = @(@(Get-Prop $r.Json 'value') | Where-Object { $_ -and $_.name -like "$ProbePrefix*" })
    if ($svc.Count -gt 1) { throw "More than one $ProbePrefix* service in $ResourceGroup." }
    if ($svc.Count -eq 1) { return $svc[0] } else { return $null }
}

function Get-DeletedProbeServices {
    $r = Invoke-Arm GET "/subscriptions/$SubscriptionId/providers/Microsoft.ApiManagement/deletedservices?api-version=$ApiVersion"
    if (-not $r.Ok) { if ($r.NotFound) { return @() }; throw "Listing soft-deleted API Management services failed: $(Protect-Text $r.Stderr)" }
    return @(@(Get-Prop $r.Json 'value') | Where-Object { $_ -and $_.name -like "$ProbePrefix*" })
}

function Remove-DeletedProbeServices {
    $purged = @()
    foreach ($d in (Get-DeletedProbeServices)) {
        Write-Step "purging soft-deleted $($d.name)"
        $r = Invoke-Arm DELETE "$($d.id)?api-version=$ApiVersion"
        if (-not $r.Ok -and -not $r.NotFound) { throw "Purge of $($d.name) failed: $(Protect-Text $r.Stderr)" }
        $id = $d.id
        Wait-Until -TimeoutSeconds 900 -IntervalSeconds 15 -What "purge of $($d.name)" -Condition { (Invoke-Arm GET "$($id)?api-version=$ApiVersion" -Retries 1).NotFound }
        $purged += $d.name
    }
    return $purged
}

function Wait-ProbeSucceeded([string]$Name) {
    $url = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service/$($Name)?api-version=$ApiVersion"
    Wait-Until -TimeoutSeconds ($ProbeTimeoutMinutes * 60) -IntervalSeconds 20 -What "probe $Name provisioningState Succeeded" -Condition {
        $s = Invoke-Arm GET $url
        $state = Get-Prop (Get-Prop $s.Json 'properties') 'provisioningState'
        if ($state -in @('Failed', 'Canceled')) { throw "Probe $Name provisioningState $state." }
        $state -eq 'Succeeded'
    }
}

function Initialize-Probe {
    $actions = [System.Collections.Generic.List[string]]::new()
    $grp = Get-ProbeGroup
    if (-not $grp) {
        Write-Step "creating resource group $ResourceGroup ($Location)"
        $r = Invoke-Az (@('group', 'create', '--subscription', $SubscriptionId, '--name', $ResourceGroup, '--location', $Location, '--tags', 'purpose=policy-probe', 'azd-env=none') + $McapsTagArgs + @('--only-show-errors', '--output', 'none'))
        if ($r.ExitCode -ne 0) { throw "Resource group create failed: $(Protect-Text $r.Stderr)" }
        $actions.Add("created $ResourceGroup")
    }
    else {
        Assert-ProbeGroupTag $grp
        # tenant governance opt-out tags on a group created before an earlier revision: merge the missing ones (never removes or changes other tags)
        $tags = Get-Prop $grp 'tags'
        $missing = @($McapsTags.Keys | Where-Object { (Get-Prop $tags $_) -ne $McapsTags[$_] })
        if ($missing.Count) {
            Write-Step "adding tenant governance opt-out tags $($missing -join ', ') to $ResourceGroup (merge)"
            $r = Invoke-Az (@('tag', 'update', '--resource-id', "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup", '--operation', 'Merge', '--tags') + $McapsTagArgs + @('--only-show-errors', '--output', 'none'))
            if ($r.ExitCode -ne 0) { throw "tenant governance tag merge on $ResourceGroup failed: $(Protect-Text $r.Stderr)" }
            $actions.Add("merged tenant governance opt-out tags on $ResourceGroup")
        }
    }
    $svc = Get-ProbeService
    if (-not $svc) {
        foreach ($p in (Remove-DeletedProbeServices)) { $actions.Add("purged soft-deleted $p") }
        Write-Step "deploying probe (Consumption) from $ProbeTemplate"
        $t0 = [DateTime]::UtcNow
        $r = Invoke-Az @('deployment', 'group', 'create', '--subscription', $SubscriptionId, '--resource-group', $ResourceGroup, '--name', $DeploymentName,
            '--template-file', $ProbeTemplate, '--parameters', "location=$Location", '--only-show-errors', '--output', 'json')
        if ($r.ExitCode -ne 0) { throw "Probe deployment failed: $(Protect-Text $r.Stderr)" }
        $name = Get-Prop (Get-Prop (Get-Prop (Get-Prop ($r.Stdout | ConvertFrom-Json -Depth 50) 'properties') 'outputs') 'apimName') 'value'
        Wait-ProbeSucceeded $name
        $actions.Add(("deployed {0} in {1:N0} s" -f $name, ([DateTime]::UtcNow - $t0).TotalSeconds))
    }
    else {
        $state = Get-Prop (Get-Prop $svc 'properties') 'provisioningState'
        if ($state -ne 'Succeeded') { Write-Step "probe $($svc.name) is $state; waiting"; Wait-ProbeSucceeded $svc.name }
        $actions.Add("reused $($svc.name)")
    }
    return @($actions)
}

function Remove-Probe {
    $actions = [System.Collections.Generic.List[string]]::new()
    $grp = Get-ProbeGroup
    if ($grp) {
        Assert-ProbeGroupTag $grp
        Write-Step "deleting resource group $ResourceGroup (waits)"
        $r = Invoke-Az @('group', 'delete', '--subscription', $SubscriptionId, '--name', $ResourceGroup, '--yes', '--only-show-errors', '--output', 'none')
        if ($r.ExitCode -ne 0) { throw "Resource group delete failed: $(Protect-Text $r.Stderr)" }
        $actions.Add("deleted $ResourceGroup")
    }
    else { $actions.Add("$ResourceGroup absent") }
    foreach ($p in (Remove-DeletedProbeServices)) { $actions.Add("purged soft-deleted $p") }
    return @($actions)
}

# --- placeholders and the per-file probe -------------------------------------------------------------------------------
$script:Ensured = @{}        # "kind/name" -> 'existing' | 'created' | 'invalid' | 'error'
$script:Created = [ordered]@{ namedValues = [System.Collections.Generic.List[string]]::new(); backends = [System.Collections.Generic.List[string]]::new(); fragments = [System.Collections.Generic.List[string]]::new() }

function Confirm-Placeholder([string]$Kind, [string]$Name, [string]$ServiceBase) {
    $key = "$Kind/$Name"
    if ($script:Ensured.ContainsKey($key)) { return $script:Ensured[$key] }
    if ($Name -notmatch '^[A-Za-z0-9._-]{1,80}$') { $script:Ensured[$key] = 'invalid'; return 'invalid' }
    $collection = @{ namedValues = 'namedValues'; backends = 'backends'; fragments = 'policyFragments' }[$Kind]
    $url = "$ServiceBase/$collection/$($Name)?api-version=$ApiVersion"
    $g = Invoke-Arm GET $url
    if ($g.Ok) { $script:Ensured[$key] = 'existing'; return 'existing' }
    if (-not $g.NotFound) { $script:Ensured[$key] = 'error'; Write-Step "  WARN reading $key failed: $(Protect-Text $g.Stderr)"; return 'error' }
    $body = switch ($Kind) {
        'namedValues' { @{ properties = @{ displayName = $Name; value = (Get-PlaceholderValue $Name); secret = $false } } }
        'backends' { @{ properties = @{ protocol = 'http'; url = "https://policy-probe.invalid/$Name"; description = 'policy-probe placeholder' } } }
        'fragments' { @{ properties = @{ format = 'rawxml'; value = '<fragment></fragment>'; description = 'policy-probe placeholder' } } }
    }
    $p = Invoke-Arm PUT $url $body
    if (-not $p.Ok) { $script:Ensured[$key] = 'error'; Write-Step "  WARN creating $key failed: $(Protect-Text $p.Stderr)"; return 'error' }
    Wait-Until -TimeoutSeconds 180 -IntervalSeconds 5 -What "placeholder $key" -Condition { (Invoke-Arm GET $url -Retries 1).Ok }
    $script:Created[$Kind].Add($Name)
    $script:Ensured[$key] = 'created'
    return 'created'
}

function Test-OnePolicy($Analysis, [string]$ServiceBase, [int]$Index) {
    $started = [DateTime]::UtcNow
    $refs = [ordered]@{}
    foreach ($nv in $Analysis.NamedValues) { $refs["namedValue:$nv"] = Confirm-Placeholder 'namedValues' $nv $ServiceBase }
    foreach ($b in $Analysis.Backends) { $refs["backend:$b"] = Confirm-Placeholder 'backends' $b $ServiceBase }
    foreach ($f in $Analysis.Fragments) { $refs["fragment:$f"] = Confirm-Placeholder 'fragments' $f $ServiceBase }

    $apiId = 'pp-{0:yyyyMMddHHmmss}-{1}-{2}' -f [DateTime]::UtcNow, ([guid]::NewGuid().ToString('N').Substring(0, 6)), $Index
    $apiUrl = "$ServiceBase/apis/$($apiId)?api-version=$ApiVersion"
    $outcome = $null; $err = $null; $cleanup = $null; $httpStatus = $null; $readBack = $null; $attempts = $null
    try {
        $a = Invoke-Arm PUT $apiUrl @{ properties = @{ displayName = "policy-probe $apiId"; path = $apiId; protocols = @('https'); serviceUrl = 'https://policy-probe.invalid'; subscriptionRequired = $false; type = 'http' } }
        if (-not $a.Ok) { throw "throwaway API create failed: $(Protect-Text $a.Stderr)" }
        Wait-Until -TimeoutSeconds 180 -IntervalSeconds 5 -What "API $apiId" -Condition { (Invoke-Arm GET $apiUrl -Retries 1).Ok }
        $policyUrl = "$ServiceBase/apis/$apiId/policies/policy?api-version=$ApiVersion"
        $p = Invoke-Arm PUT $policyUrl @{ properties = @{ format = 'rawxml'; value = $Analysis.ProbeText } } -Retries 3
        $httpStatus = $p.Status; $attempts = $p.Attempts
        $outcome = Get-ArmOutcome $p
        switch ($outcome) {
            'saved' { $readBack = (Invoke-Arm GET "$policyUrl&format=rawxml" -Retries 2).Status }   # proves persistence (evidence only)
            'refused' { $err = ConvertFrom-ArmError $p.Body }
            default {
                $err = [ordered]@{ code = 'ProbeError'; category = 'probe'; message = "not an API Management verdict: $(Protect-Text $p.Stderr)"; targets = @(); line = $null; position = $null }
            }
        }
    }
    catch {
        $outcome = 'probe-error'; $err = [ordered]@{ code = 'ProbeError'; category = 'probe'; message = (Protect-Text $_.Exception.Message); targets = @(); line = $null; position = $null }
    }
    finally {
        $d = Invoke-Arm DELETE $apiUrl $null @('If-Match=*')
        $cleanup = if ($d.Ok -or $d.NotFound) { "deleted (HTTP $($d.Status))" } else { "delete failed: $(Protect-Text $d.Stderr)" }
    }

    $status = Get-ResultStatus $Analysis.Expectation $outcome $err
    return [ordered]@{
        file = $Analysis.Name; path = $Analysis.File; sha256 = $Analysis.Sha256; lines = $Analysis.Lines; expectation = $Analysis.Expectation
        status = $status; outcome = $outcome; httpStatus = $httpStatus; attempts = $attempts; readBackStatus = $readBack
        error = $err; skippedTier = $Analysis.TierSkips; lint = $Analysis.Lint
        wellFormedXml = $Analysis.WellFormed; references = $refs; otherReferences = $Analysis.OtherRefs
        throwawayApi = $apiId; cleanup = $cleanup; durationSeconds = [math]::Round(([DateTime]::UtcNow - $started).TotalSeconds, 1)
    }
}

function Format-Result($R) {
    $s = '{0,-13} {1}' -f $R.status, $R.file
    if ($R.error) {
        $where = if ($R.error.line) { " line $($R.error.line), position $($R.error.position)" } else { '' }
        $s += " [$($R.error.code); $($R.error.category)$where] $($R.error.message)"
    }
    elseif ($R.expectation -eq 'fail' -and $R.outcome -eq 'saved') { $s += ' (expected a refusal: the probe did NOT reproduce DEV-003)' }
    $sk = @($R.skippedTier)
    if ($sk.Count -gt 0) { $s += ' | SKIPPED-TIER ' + (($sk | ForEach-Object { "$($_.element)@L$($_.line)" }) -join ', ') }
    return $s
}

# --- main --------------------------------------------------------------------------------------------------------------
$started = [DateTime]::UtcNow
$files = [System.Collections.Generic.List[System.IO.FileInfo]]::new()
if ($SelfTest) { foreach ($f in (Get-ChildItem -LiteralPath $FixtureDir -Filter '*.xml' -File | Sort-Object Name)) { $files.Add($f) } }
if ($PolicyDir) {
    if (-not (Test-Path -LiteralPath $PolicyDir -PathType Container)) { throw "PolicyDir not found: $PolicyDir" }
    foreach ($f in (Get-ChildItem -LiteralPath $PolicyDir -Filter '*.xml' -File | Sort-Object Name)) { $files.Add($f) }
}
$testing = ($PolicyDir -or $SelfTest)
if (-not $testing -and -not $EnsureProbe -and -not $RemoveProbe) { throw 'Nothing to do: give -PolicyDir and/or -SelfTest, -EnsureProbe or -RemoveProbe.' }
if ($testing -and $files.Count -eq 0) { Write-Step 'FAIL no *.xml policy found'; exit 1 }

$analyses = @($files | ForEach-Object { Get-PolicyAnalysis $_ })

if ($DryRun) {
    Write-Step "DRY RUN: offline analysis of $($analyses.Count) file(s); no az call"
    foreach ($a in $analyses) {
        Write-Host ("  {0}  sha256 {1}  {2} lines  expect {3}  xml {4}{5}" -f $a.Name, $a.Sha256.Substring(0, 12), $a.Lines, $a.Expectation, $(if ($a.WellFormed) { 'well-formed' } else { "NOT well-formed (L$($a.XmlError.line):$($a.XmlError.position))" }), $(if ($a.Root -and $a.Root -ne 'policies') { " root=$($a.Root) (expected policies)" } else { '' }))
        Write-Host ("      named values ({0}): {1}" -f $a.NamedValues.Count, ($a.NamedValues -join ', '))
        if ($a.Backends.Count) { Write-Host ("      backends: {0}" -f ($a.Backends -join ', ')) }
        if ($a.Fragments.Count) { Write-Host ("      fragments: {0}" -f ($a.Fragments -join ', ')) }
        foreach ($o in $a.OtherRefs) { Write-Host ("      reference not pre-created: {0}={1} (L{2})" -f $o.attribute, $o.value, $o.line) }
        foreach ($k in $a.TierSkips) { Write-Host ("      SKIPPED-TIER {0} L{1} ({2}); surrogate for: {3}" -f $k.element, $k.line, $k.reason, $(if (@($k.expressionAttributesCompiled).Count) { $k.expressionAttributesCompiled -join ', ' } else { 'none (literal attributes)' })) }
        foreach ($l in $a.Lint) { Write-Host ("      LINT {0} attribute {1} L{2} ({3})" -f $l.rule, $l.attribute, $l.line, $l.note) }
        $probeLines = ($a.ProbeText -split "`n").Count
        if ($probeLines -ne $a.Lines) { Write-Host "      ERROR probe text has $probeLines lines (expected $($a.Lines))"; $script:dryRunError = $true }
    }
    $nvAll = @($analyses | ForEach-Object { $_.NamedValues } | Sort-Object -Unique)
    $beAll = @($analyses | ForEach-Object { $_.Backends } | Sort-Object -Unique)
    $frAll = @($analyses | ForEach-Object { $_.Fragments } | Sort-Object -Unique)
    Write-Step "placeholders the probe would create if missing: named values $($nvAll.Count), backends $($beAll.Count), fragments $($frAll.Count)"
    foreach ($nv in $nvAll) { Write-Host ("  named value {0} = <{1} placeholder, secret=false>" -f $nv, (Get-PlaceholderKind (Get-PlaceholderValue $nv))) }
    foreach ($b in $beAll) { Write-Host "  backend $b -> https://policy-probe.invalid/$b" }
    foreach ($f in $frAll) { Write-Host "  fragment $f -> <fragment></fragment>" }
    $dry = [ordered]@{
        check = 'apim-policy-probe'; mode = 'dry-run'; startedUtc = $started.ToString('o'); files = @($analyses | ForEach-Object {
                [ordered]@{ file = $_.Name; sha256 = $_.Sha256; lines = $_.Lines; expectation = $_.Expectation; wellFormedXml = $_.WellFormed; xmlError = $_.XmlError
                    namedValues = $_.NamedValues; backends = $_.Backends; fragments = $_.Fragments; otherReferences = $_.OtherRefs; skippedTier = $_.TierSkips; lint = $_.Lint } })
        placeholders = [ordered]@{ namedValues = $nvAll; backends = $beAll; fragments = $frAll }
    }
    if ($EvidencePath) {
        $dir = Split-Path -Parent ([System.IO.Path]::GetFullPath($EvidencePath)); if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
        [System.IO.File]::WriteAllText([System.IO.Path]::GetFullPath($EvidencePath), ($dry | ConvertTo-Json -Depth 10), [System.Text.UTF8Encoding]::new($false))
    }
    if ((Get-Variable -Name dryRunError -Scope Script -ErrorAction SilentlyContinue)) { exit 1 }
    exit 0
}

# Live run.
if (-not $SubscriptionId) { throw 'SubscriptionId is required (-SubscriptionId or AZURE_SUBSCRIPTION_ID) unless -DryRun.' }
if ($SubscriptionId -notmatch '^[0-9a-fA-F-]{36}$') { throw 'SubscriptionId must be a subscription GUID.' }
if ($testing -and -not $EvidencePath) { throw 'EvidencePath is required for a live test run.' }
if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw 'az CLI not found.' }
$acct = Invoke-Az @('account', 'show', '--subscription', $SubscriptionId, '--only-show-errors', '--output', 'json')
if ($acct.ExitCode -ne 0) { throw "Not signed in for subscription $SubscriptionId (az login first): $(Protect-Text $acct.Stderr)" }
$identityType = Get-Prop (Get-Prop ($acct.Stdout | ConvertFrom-Json) 'user') 'type'
Write-Step "signed in as a $identityType; subscription $SubscriptionId; probe group $ResourceGroup"

$evidence = [ordered]@{
    check = 'apim-policy-probe'; mode = 'live'; startedUtc = $started.ToString('o'); subscriptionId = $SubscriptionId; identityType = $identityType
    probe = [ordered]@{ resourceGroup = $ResourceGroup; name = $null; sku = 'Consumption'; location = $Location; actions = @() }
    policyDir = $PolicyDir; selfTest = [bool]$SelfTest; results = @(); placeholdersCreated = $script:Created; placeholdersKept = $true
    summary = $null; exitCode = 1; error = $null
}
$exitCode = 1
$results = [System.Collections.Generic.List[object]]::new()
try {
    if ($EnsureProbe) { $evidence.probe.actions += Initialize-Probe }
    if ($testing) {
        $svc = Get-ProbeService
        if (-not $svc) { throw "No $ProbePrefix* service in $ResourceGroup. Run again with -EnsureProbe." }
        $state = Get-Prop (Get-Prop $svc 'properties') 'provisioningState'
        if ($state -ne 'Succeeded') { throw "Probe $($svc.name) provisioningState is $state (use -EnsureProbe to wait)." }
        $evidence.probe.name = $svc.name
        $evidence.probe.sku = Get-Prop (Get-Prop $svc 'sku') 'name'
        $base = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service/$($svc.name)"

        # Sweep leftover throwaway APIs of an interrupted run.
        $list = Invoke-Arm GET "$base/apis?api-version=$ApiVersion"
        if (-not $list.Ok) { throw "Listing APIs on $($svc.name) failed: $(Protect-Text $list.Stderr)" }
        foreach ($old in @(@(Get-Prop $list.Json 'value') | Where-Object { $_ -and $_.name -like 'pp-*' })) {
            Write-Step "deleting leftover throwaway API $($old.name)"
            $null = Invoke-Arm DELETE "$base/apis/$($old.name)?api-version=$ApiVersion" $null @('If-Match=*')
        }

        Write-Step "probing $($analyses.Count) policy file(s) on $($svc.name) ($($evidence.probe.sku))"
        $i = 0
        foreach ($a in $analyses) {
            $i++
            $r = Test-OnePolicy $a $base $i
            $results.Add($r)
            Write-Host (Format-Result $r)
        }
        $counted = @($results | Where-Object { $_.expectation -ne 'diag' })
        $bad = @($counted | Where-Object { $_.status -ne 'PASS' })
        $diagBad = @($results | Where-Object { $_.expectation -eq 'diag' -and $_.status -in @('FAIL', 'PROBE-ERROR') })
        $probeErrors = @($results | Where-Object { $_.status -eq 'PROBE-ERROR' })
        $evidence.summary = [ordered]@{
            files = $results.Count; pass = @($counted | Where-Object { $_.status -eq 'PASS' }).Count
            fail = @($counted | Where-Object { $_.status -eq 'FAIL' }).Count; skippedTierFiles = @($counted | Where-Object { $_.status -eq 'SKIPPED-TIER' }).Count
            probeError = $probeErrors.Count
            skippedTierElements = @($results | ForEach-Object { @($_.skippedTier) } | Where-Object { $_ }).Count
            diagnostic = @($results | Where-Object { $_.expectation -eq 'diag' } | ForEach-Object { "$($_.file)=$($_.status)" })
            placeholdersCreated = [ordered]@{ namedValues = $script:Created.namedValues.Count; backends = $script:Created.backends.Count; fragments = $script:Created.fragments.Count }
        }
        $exitCode = if ($bad.Count -eq 0 -and $diagBad.Count -eq 0) { 0 } else { 1 }
        $verdict = if ($exitCode -eq 0) { 'PASS' } elseif ($probeErrors.Count -gt 0) { 'PROBE-ERROR' } else { 'FAIL' }
        $evidence.verdict = $verdict
        Write-Step ("{0}: {1} counted file(s), {2} pass, {3} fail, {4} skipped-tier file(s), {5} probe error(s); {6} element(s) SKIPPED-TIER; placeholders created: {7} named values, {8} backends, {9} fragments (kept)" -f `
            $verdict, $counted.Count, $evidence.summary.pass, $evidence.summary.fail, $evidence.summary.skippedTierFiles, $probeErrors.Count, $evidence.summary.skippedTierElements,
            $script:Created.namedValues.Count, $script:Created.backends.Count, $script:Created.fragments.Count)
        if ($probeErrors.Count -gt 0) { Write-Step 'PROBE-ERROR means the probe itself failed (transport, token, client, throttling, ARM 5xx): those files were NOT judged by API Management. Fix the probe, then re-run.' }
    }
    else { $exitCode = 0; $evidence.verdict = 'PASS' }
}
catch {
    # Anything that escapes the per-file loop is a probe failure (sign-in, token, listing, probe lifecycle), not a policy verdict.
    $evidence.error = Protect-Text $_.Exception.Message
    $evidence.verdict = 'PROBE-ERROR'
    Write-Step "PROBE-ERROR $($evidence.error)"
    $exitCode = 1
}
finally {
    if ($RemoveProbe) {
        try { $evidence.probe.actions += Remove-Probe }
        catch { $evidence.error = (@($evidence.error, (Protect-Text $_.Exception.Message)) | Where-Object { $_ }) -join ' | '; Write-Step "FAIL remove: $(Protect-Text $_.Exception.Message)"; $exitCode = 1 }
    }
    $evidence.results = @($results)
    $evidence.exitCode = $exitCode
    $evidence.finishedUtc = [DateTime]::UtcNow.ToString('o')
    foreach ($act in $evidence.probe.actions) { Write-Step "probe: $act" }
    $script:Arm.Token = $null; $script:Arm.ExpiresUtc = [DateTime]::MinValue   # the bearer token never outlives the run
    if ($EvidencePath) {
        $full = [System.IO.Path]::GetFullPath($EvidencePath)
        $dir = Split-Path -Parent $full; if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
        [System.IO.File]::WriteAllText($full, ($evidence | ConvertTo-Json -Depth 12), [System.Text.UTF8Encoding]::new($false))
        Write-Step "evidence: $full"
    }
}
exit $exitCode
