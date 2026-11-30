#requires -Version 7.0
<#
.SYNOPSIS
    Authentication mode helper of the CS22 demo scripts: `Interactive` (the MFA operator, as before) or `Spn` (the certificate service principal `tf-demo-deployer-<env>`). Functions only.
.DESCRIPTION
    Dot-sourced by Demo/scripts/entra/lib/EntraCommon.ps1, so every hook, Entra script, agent deploy and the skeleton harness share ONE implementation.

    Mode: environment variable DEMO_AUTH_MODE = `Spn` | `Interactive` (default `Interactive`: nothing changes for an operator who sets nothing).
    Spn mode needs:
      DEMO_DEPLOYER_CLIENT_ID        application (client) ID of tf-demo-deployer-<env>      (not a secret)
      DEMO_DEPLOYER_CERT_THUMBPRINT  SHA-1 thumbprint of its certificate                    (not a secret)
      DEMO_DEPLOYER_CERT_PEM         optional: path of the PEM (key + certificate); default %LOCALAPPDATA%\cs22-demo\deployer\<THUMBPRINT>.pem
      the tenant is AZURE_TENANT_ID of the azd environment (see DemoSettings.ps1), never the tenant of the current `az` context.

    CREDENTIAL MECHANISM:
      * `az login --service-principal` and `azd auth login --client-certificate` both read a PEM/PKCS12 FILE that contains the private key. Neither can sign with a
        non-exportable key held in Cert:\CurrentUser\My. Graph REST, ARM REST and the Python helpers all take their tokens from `az account get-access-token`, so they need no extra code.
      * A client assertion signed from the store and handed to `az login --federated-token` yields a session that CANNOT renew (az keeps no certificate to sign a new assertion), so a long
        `azd provision` or a two-hour demo window would fail halfway. Rejected.
      * Therefore: the bootstrap writes the PEM to a user-profile path OUTSIDE the repository with an ACL for the current user only, and ALSO imports a NON-EXPORTABLE copy into
        Cert:\CurrentUser\My (thumbprint identity, and the route for Windows-native tools such as Connect-MgGraph -CertificateThumbprint). The PEM is deleted by Remove-DeploymentPrincipal.ps1.
    No secret is ever written to the repository, to an env file, to `azd env` or to a log: only the client ID, the thumbprint and a PATH are configuration.
#>
Set-StrictMode -Version Latest

$script:DemoGraphAppId = '00000003-0000-0000-c000-000000000000'
$script:AzureSubscriptionOwnerRoleId = '8e3af657-a8ff-443c-a75c-2fe8c4bcb635'

function Get-DemoAuthMode {
    <# `Interactive` (default) or `Spn`. Anything else is an error: a typo must never silently fall back to a different identity. #>
    $m = [string][Environment]::GetEnvironmentVariable('DEMO_AUTH_MODE')
    if ([string]::IsNullOrWhiteSpace($m)) { return 'Interactive' }
    if ($m -ieq 'Spn') { return 'Spn' }
    if ($m -ieq 'Interactive') { return 'Interactive' }
    throw "DEMO_AUTH_MODE '$m' is not valid: use 'Spn' (certificate service principal) or 'Interactive' (MFA operator)."
}

function Test-DemoSpnMode { return ((Get-DemoAuthMode) -eq 'Spn') }

function Get-DemoDeployerDir {
    <# Operator-only folder OUTSIDE the repository. #>
    if ($IsWindows -and $env:LOCALAPPDATA) { return (Join-Path (Join-Path $env:LOCALAPPDATA 'cs22-demo') 'deployer') }
    return (Join-Path (Join-Path ([Environment]::GetFolderPath('UserProfile')) '.cs22-demo') 'deployer')
}

function Get-DemoDeployerPemPath {
    param([Parameter(Mandatory)][string]$Thumbprint)
    $override = [string][Environment]::GetEnvironmentVariable('DEMO_DEPLOYER_CERT_PEM')
    if (-not [string]::IsNullOrWhiteSpace($override)) { return $override }
    return (Join-Path (Get-DemoDeployerDir) ("{0}.pem" -f $Thumbprint.ToUpperInvariant()))
}

function Test-DemoPathInsideRepository {
    <# The PEM must never live in a git working tree. True when $Path is under a folder that contains a `.git` entry. #>
    param([Parameter(Mandatory)][string]$Path)
    $dir = Split-Path -Path ([IO.Path]::GetFullPath($Path)) -Parent
    while ($dir) {
        if (Test-Path -LiteralPath (Join-Path $dir '.git')) { return $true }
        $parent = Split-Path -Path $dir -Parent
        if (-not $parent -or $parent -eq $dir) { break }
        $dir = $parent
    }
    return $false
}

function Get-DemoDeployerSettings {
    <# The Spn-mode configuration from the environment, validated. Throws a message that says exactly what is missing. Returns @{ ClientId; Thumbprint; TenantId; PemPath }. #>
    $cid = [string][Environment]::GetEnvironmentVariable('DEMO_DEPLOYER_CLIENT_ID')
    $thumb = [string][Environment]::GetEnvironmentVariable('DEMO_DEPLOYER_CERT_THUMBPRINT')
    $missing = @()
    if ([string]::IsNullOrWhiteSpace($cid)) { $missing += 'DEMO_DEPLOYER_CLIENT_ID' }
    if ([string]::IsNullOrWhiteSpace($thumb)) { $missing += 'DEMO_DEPLOYER_CERT_THUMBPRINT' }
    if ($missing.Count -gt 0) { throw "DEMO_AUTH_MODE=Spn needs $($missing -join ' and '). Run Demo/scripts/identity/New-DeploymentPrincipal.ps1 once (it prints the exact values), or set DEMO_AUTH_MODE=Interactive." }
    $cid = $cid.Trim(); $thumb = ($thumb -replace '\s', '').ToUpperInvariant()
    if ($cid -notmatch '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$') { throw 'DEMO_DEPLOYER_CLIENT_ID is not a GUID.' }
    if ($thumb -notmatch '^[0-9A-F]{40}$') { throw 'DEMO_DEPLOYER_CERT_THUMBPRINT must be the 40 hex characters of the SHA-1 thumbprint.' }
    return @{ ClientId = $cid.ToLowerInvariant(); Thumbprint = $thumb; TenantId = $script:DemoConst.TenantId; PemPath = (Get-DemoDeployerPemPath -Thumbprint $thumb) }
}

function Get-DemoDeployerCertInfo {
    <# Reads ONLY the certificate block of the PEM (never the key). Returns @{ Thumbprint; NotAfterUtc; NotBeforeUtc; DaysLeft }. #>
    param([Parameter(Mandatory)][string]$PemPath)
    if (-not (Test-Path -LiteralPath $PemPath)) { throw "The deployer certificate PEM '$PemPath' does not exist. Run New-DeploymentPrincipal.ps1 (or restore the file); the key is never stored in the repository." }
    $text = Get-Content -LiteralPath $PemPath -Raw
    $m = [regex]::Match($text, '-----BEGIN CERTIFICATE-----[\s\S]+?-----END CERTIFICATE-----')
    if (-not $m.Success) { throw "The PEM '$PemPath' holds no certificate block." }
    if ($text -notmatch '-----BEGIN (RSA |EC |ENCRYPTED )?PRIVATE KEY-----') { throw "The PEM '$PemPath' holds no private key: az and azd cannot sign with it." }
    $cert = [System.Security.Cryptography.X509Certificates.X509Certificate2]::CreateFromPem($m.Value)
    try {
        $na = [DateTimeOffset]$cert.NotAfter.ToUniversalTime()
        return @{ Thumbprint = $cert.Thumbprint.ToUpperInvariant(); NotAfterUtc = $na; NotBeforeUtc = [DateTimeOffset]$cert.NotBefore.ToUniversalTime(); DaysLeft = ($na - [DateTimeOffset]::UtcNow).TotalDays }
    }
    finally { $cert.Dispose() }
}

function Assert-DemoDeployerCert {
    <# Refuses an expired certificate, a PEM inside a git working tree, or a PEM that does not match the configured thumbprint; warns when fewer than 3 days remain. Returns the cert info. #>
    param([Parameter(Mandatory)][hashtable]$Settings)
    if (Test-DemoPathInsideRepository -Path $Settings.PemPath) { throw "ABORT: the deployer PEM '$($Settings.PemPath)' is inside a git working tree. A private key never lives in a repository: move it to $(Get-DemoDeployerDir)." }
    $info = Get-DemoDeployerCertInfo -PemPath $Settings.PemPath
    if ($info.Thumbprint -ne $Settings.Thumbprint) { throw "The PEM certificate thumbprint ($($info.Thumbprint)) differs from DEMO_DEPLOYER_CERT_THUMBPRINT ($($Settings.Thumbprint))." }
    if ($info.DaysLeft -le 0) { throw "The deployer certificate expired on $($info.NotAfterUtc.ToString('u')). Re-run New-DeploymentPrincipal.ps1 -RotateCertificate." }
    if ($info.DaysLeft -lt 3) { Write-Warn ("The deployer certificate expires in {0:N1} days ({1}). Plan -RotateCertificate before the next run." -f $info.DaysLeft, $info.NotAfterUtc.ToString('u')) }
    return $info
}

function Get-DemoAzLoginArgs {
    <# The exact `az login` argument list of Spn mode. `--certificate` takes the PATH of the PEM (key + certificate); since az 2.67 `--password` no longer accepts a certificate. Pure: unit-tested. #>
    param([Parameter(Mandatory)][hashtable]$Settings)
    return @('login', '--service-principal', '--username', $Settings.ClientId, '--certificate', $Settings.PemPath, '--tenant', $Settings.TenantId, '--allow-no-subscriptions')
}

function Get-DemoAzdLoginArgs {
    param([Parameter(Mandatory)][hashtable]$Settings)
    return @('auth', 'login', '--client-id', $Settings.ClientId, '--client-certificate', $Settings.PemPath, '--tenant-id', $Settings.TenantId)
}

function Connect-DemoSpn {
    <#
    .SYNOPSIS Signs the Azure CLI in as the deployer service principal with its certificate (no MFA, no prompt) and selects the sandbox subscription. -Azd also signs azd in.
    .NOTES    Used at the first call of a script and again by Invoke-DemoRelogin when a token needs renewing. Tenant and subscription are fixed constants.
    #>
    param([switch]$Azd)
    $s = Get-DemoDeployerSettings
    $null = Assert-DemoDeployerCert -Settings $s
    Write-Step "Signing in as the deployer service principal $($s.ClientId) (certificate $($s.Thumbprint.Substring(0, 8))..., tenant $($s.TenantId))."
    $r = Invoke-Az -ArgList (Get-DemoAzLoginArgs -Settings $s) -AllowFail -NoRelogin -Text
    if (Test-AzFailed $r) { throw "az login as the deployer service principal failed (exit $($r.ExitCode)): $($r.Error)" }
    $null = Invoke-Az -ArgList @('account', 'set', '--subscription', $script:DemoConst.SubscriptionId) -NoRelogin
    $script:TokenCache.Clear()
    $script:DemoOperatorCache = $null
    if ($Azd) {
        # NOT `$azd`: PowerShell variables are case-insensitive, so that would overwrite the [switch]$Azd parameter (defect DEV-008)
        $azdCmd = Get-Command azd -ErrorAction SilentlyContinue
        if (-not $azdCmd) { throw 'azd is not on PATH.' }
        & azd @(Get-DemoAzdLoginArgs -Settings $s) 1>$null
        if ($LASTEXITCODE -ne 0) { throw "azd auth login as the deployer service principal failed (exit $LASTEXITCODE)." }
    }
}

# ---------------------------------------------------------------------------------------------------------------
# Token claims (decoded locally; the signature is NOT verified: these are the caller's own tokens, used for guards and diagnostics only)
# ---------------------------------------------------------------------------------------------------------------
function ConvertFrom-JwtPayload {
    param([Parameter(Mandatory)][string]$Token)
    $parts = $Token.Split('.')
    if ($parts.Count -lt 2) { throw 'Not a JWT.' }
    $p = $parts[1].Replace('-', '+').Replace('_', '/')
    switch ($p.Length % 4) { 2 { $p += '==' } 3 { $p += '=' } 1 { throw 'Not a JWT payload.' } }
    return ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($p)) | ConvertFrom-Json -AsHashtable -Depth 20)
}

function Get-JwtClaim {
    param([Parameter(Mandatory)][string]$Token, [Parameter(Mandatory)][string]$Name)
    $c = ConvertFrom-JwtPayload -Token $Token
    if ($c.ContainsKey($Name)) { return $c[$Name] }
    return $null
}

function Get-GraphRolesMissing {
    <# `roles` claim of an app-only Graph token versus the required permission names. Returns the MISSING names (empty = all granted). #>
    param([Parameter(Mandatory)][string]$Token, [Parameter(Mandatory)][string[]]$Required)
    $have = @(Get-JwtClaim -Token $Token -Name 'roles')
    return @($Required | Where-Object { $have -notcontains $_ })
}

# ---------------------------------------------------------------------------------------------------------------
# What the deployer needs from Microsoft Graph (single source: the bootstrap grants it, the verification and the docs read it)
# ---------------------------------------------------------------------------------------------------------------
function Get-DemoDeployerGraphRoles {
    <#
    .OUTPUTS Application permission names (Microsoft Graph) and why each is needed. Sources: change record cs22-demo-spn-changes.md section "Minimal Graph permissions".
    #>
    param([switch]$IncludePasswordReset, [string[]]$Extra = @())
    $roles = [System.Collections.Generic.List[hashtable]]::new()
    $roles.Add(@{ name = 'Application.ReadWrite.OwnedBy'; why = 'create, update and delete the app registrations and service principals the deployer CREATED (it owns them): app roles, identifier URIs, appRoleAssignmentRequired, tags; permanent delete of those from deletedItems' })
    $roles.Add(@{ name = 'Application.Read.All'; why = 'read applications and service principals the deployer does not own: name-clash and identifier-URI checks, managed-identity service principals, appRoleAssignedTo lists, marker discovery' })
    $roles.Add(@{ name = 'AppRoleAssignment.ReadWrite.All'; why = 'assign and remove app roles: Svc.* and Tools.* to managed identities, persona roles to users' })
    $roles.Add(@{ name = 'User.ReadWrite.All'; why = 'create, read, update (otherMails, accountEnabled) and delete the 11 persona users' })
    $roles.Add(@{ name = 'User.DeleteRestore.All'; why = 'permanent delete of the persona users from deletedItems (DELETE /directory/deletedItems/{id} on a user)' })
    # Persona Temporary Access Pass (project decision: no MFA prompts for the personas). Tenant-admin-level rights: see the ADR-007 amendment 1.
    $roles.Add(@{ name = 'UserAuthenticationMethod.ReadWrite.All'; why = 'create and replace the Temporary Access Pass of the 11 persona users (POST/DELETE /users/{id}/authentication/temporaryAccessPassMethods)' })
    $roles.Add(@{ name = 'Policy.ReadWrite.AuthenticationMethod'; why = 'read and, with -AllowTapPolicyChange, change the tenant Temporary Access Pass policy (lifetime, multi-use, target group); restored at teardown' })
    $roles.Add(@{ name = 'Group.ReadWrite.All'; why = 'NOT in the two permissions the user named, but implied by the decided group `tf-demo-personas` (the TAP policy target): create it, manage its 11 members, delete it at teardown. App-only group writes need it' })
    if ($IncludePasswordReset) { $roles.Add(@{ name = 'User-PasswordProfile.ReadWrite.All'; why = 'only for -ResetPasswords: PATCH passwordProfile of an existing persona user (app-only also needs the User Administrator directory role)' }) }
    foreach ($e in $Extra) { if ($e -and -not ($roles | Where-Object { $_.name -eq $e })) { $roles.Add(@{ name = $e; why = 'extra permission requested by the operator' }) } }
    return $roles.ToArray()
}

function Confirm-DemoSelfOwnership {
    <#
    .SYNOPSIS In Spn mode: makes sure the deployer service principal OWNS an application or service principal it created (Application.ReadWrite.OwnedBy reaches owned objects only). No-op in Interactive mode.
    .OUTPUTS  $true when the deployer is an owner afterwards; $false (with a warning that says how to fix it) when it is not.
    #>
    param([Parameter(Mandatory)][ValidateSet('applications', 'servicePrincipals')][string]$Collection, [Parameter(Mandatory)][string]$ObjectId)
    if (-not (Test-DemoSpnMode)) { return $true }
    $self = (Get-DemoOperator).oid
    $owners = Invoke-Graph -Method GET -Path "/$Collection/$ObjectId/owners?`$select=id" -AllowFail
    if (-not (Test-AzFailed $owners) -and @(@(Get-Prop $owners 'value' @()) | Where-Object { [string]$_.id -eq $self }).Count -gt 0) { return $true }
    $r = Invoke-Graph -Method POST -Path "/$Collection/$ObjectId/owners/`$ref" -Body @{ '@odata.id' = "https://graph.microsoft.com/v1.0/directoryObjects/$self" } -AllowFail
    if (-not (Test-AzFailed $r) -or ([string](Get-Prop $r 'Error' '') -match '(?i)already exist')) { return $true }
    Write-Warn "The deployer is not an owner of $Collection/$ObjectId and could not add itself ($($r.Error)). Application.ReadWrite.OwnedBy reaches owned objects only: run New-DeploymentPrincipal.ps1 -AdoptExistingObjects as the Global Administrator (or add -ExtraGraphRoles Directory.Read.All)."
    return $false
}
