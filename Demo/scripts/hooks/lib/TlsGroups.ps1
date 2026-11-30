#requires -Version 7.0
<#
.SYNOPSIS
    DEV-005: TLS key-exchange groups for the OPERATOR-SIDE Python clients. Dot-source this file; it defines functions only.
.DESCRIPTION
    OpenSSL 3.5 (Python 3.14 on the operator machine) offers a hybrid post-quantum key share by default. Part of the regional Azure AI front end (`*.services.ai.azure.com`,
    `*.api.cognitive.microsoft.com`) drops that larger ClientHello: about 90 % of the handshakes of every Python client ended in `SSLEOFError: UNEXPECTED_EOF_WHILE_READING`,
    while the same Python limited to classical groups connected every time. TLS verification stays ON; only the key-exchange groups the client offers are restricted.

    Mechanism: `OPENSSL_CONF` points to the repo-shipped minimal config `Demo/scripts/agents/openssl-groups.cnf` (`Groups = $ENV::TF_TLS_GROUPS`). Every OpenSSL client of the Python child process
    (requests, urllib3, urllib, http.client, httpx, azure-core, azure-identity, msal) reads it when it creates its SSL context, so no per-library adapter is needed. The variables are set for the
    Python child process only (Set-TfTlsEnvironment / Restore-TfTlsEnvironment around the call): az, azd and every other tool keep their own TLS configuration.

    TF_TLS_GROUPS (operator environment variable): default `X25519:P-256`; `off`, `default`, `none` or `0` leaves OpenSSL at its defaults. Not applied inside Azure (container jobs, Functions): the
    images never receive this config and the helper does nothing when it runs where Container Apps / Functions / Kubernetes variables exist.
#>
Set-StrictMode -Version Latest

$script:TfTlsDefaultGroups = 'X25519:P-256'
$script:TfTlsConfigPath = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../agents/openssl-groups.cnf'))
$script:TfTlsVariables = @('OPENSSL_CONF', 'TF_TLS_GROUPS', 'TF_TLS_APPLIED')

function Get-TfTlsGroups {
    <# Pure. The groups to offer: TF_TLS_GROUPS from `Environment` (default: the process environment), the default `X25519:P-256` when it is unset or blank, '' when it says off / default / none / 0 / disabled.
       A value that is not a colon-separated list of group names (letters, digits, `_`, `-`, `.`) is rejected: it would be written into an OpenSSL config. #>
    param([System.Collections.IDictionary]$Environment)
    $raw = if ($Environment) { if ($Environment.Contains('TF_TLS_GROUPS')) { [string]$Environment['TF_TLS_GROUPS'] } else { '' } } else { [string][Environment]::GetEnvironmentVariable('TF_TLS_GROUPS') }
    $raw = $raw.Trim()
    if ($raw -eq '') { return $script:TfTlsDefaultGroups }
    if ($raw -in @('off', 'default', 'none', '0', 'disabled', 'false')) { return '' }
    if ($raw -notmatch '^[A-Za-z0-9_.\-]+(:[A-Za-z0-9_.\-]+)*$') { throw "TF_TLS_GROUPS '$raw' is not a colon-separated list of TLS group names (for example X25519:P-256), or off." }
    return $raw
}

function Test-TfRunningInAzure {
    <# Pure over the variables Azure compute sets: Container Apps (jobs), Functions / App Service, Kubernetes. #>
    param([System.Collections.IDictionary]$Environment)
    foreach ($n in 'CONTAINER_APP_NAME', 'CONTAINER_APP_JOB_NAME', 'CONTAINER_APP_REPLICA_NAME', 'FUNCTIONS_WORKER_RUNTIME', 'WEBSITE_SITE_NAME', 'KUBERNETES_SERVICE_HOST') {
        $v = if ($Environment) { if ($Environment.Contains($n)) { [string]$Environment[$n] } else { '' } } else { [string][Environment]::GetEnvironmentVariable($n) }
        if ($v) { return $true }
    }
    return $false
}

function Get-TfTlsEnvironment {
    <# Pure. The variables to set for a Python child process: OPENSSL_CONF, TF_TLS_GROUPS and a marker; an empty hashtable when the groups are off, when running in Azure, or when the operator already
       set an OPENSSL_CONF of their own (it is respected, never replaced). #>
    param([System.Collections.IDictionary]$Environment)
    if (Test-TfRunningInAzure -Environment $Environment) { return @{} }
    $groups = Get-TfTlsGroups -Environment $Environment
    if (-not $groups) { return @{} }
    $own = if ($Environment) { if ($Environment.Contains('OPENSSL_CONF')) { [string]$Environment['OPENSSL_CONF'] } else { '' } } else { [string][Environment]::GetEnvironmentVariable('OPENSSL_CONF') }
    if ($own -and ([System.IO.Path]::GetFullPath($own) -ne $script:TfTlsConfigPath)) { return @{} }
    if (-not (Test-Path -LiteralPath $script:TfTlsConfigPath)) { throw "The TLS groups config is missing: $script:TfTlsConfigPath" }
    return [ordered]@{ OPENSSL_CONF = $script:TfTlsConfigPath; TF_TLS_GROUPS = $groups; TF_TLS_APPLIED = '1' }
}

function Set-TfTlsEnvironment {
    <# Sets the variables of Get-TfTlsEnvironment in the current process and returns what Restore-TfTlsEnvironment needs. Call it just before the Python child process and restore in `finally`. #>
    $new = Get-TfTlsEnvironment
    $previous = @{}
    foreach ($n in $script:TfTlsVariables) { $previous[$n] = [Environment]::GetEnvironmentVariable($n) }
    foreach ($k in @($new.Keys)) { Set-Item -Path "Env:$k" -Value ([string]$new[$k]) }
    return @{ Previous = $previous; Applied = (@($new.Keys).Count -gt 0); Groups = $(if ($new.Contains('TF_TLS_GROUPS')) { [string]$new['TF_TLS_GROUPS'] } else { '' }) }
}

function Restore-TfTlsEnvironment {
    param($State)
    if (-not $State -or -not $State.Applied) { return }
    foreach ($n in $script:TfTlsVariables) {
        $prev = $State.Previous[$n]
        # a variable that was not set is REMOVED (an empty OPENSSL_CONF in a child process would be read as "this file")
        if ([string]::IsNullOrEmpty($prev)) { Remove-Item -Path "Env:$n" -ErrorAction SilentlyContinue } else { Set-Item -Path "Env:$n" -Value $prev }
    }
}
