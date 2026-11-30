#requires -Version 7.0
<#
.SYNOPSIS
    Helpers of the deployment service principal bootstrap and removal (New-DeploymentPrincipal.ps1, Remove-DeploymentPrincipal.ps1). Dot-source after EntraCommon.ps1 (which loads DemoAuth.ps1). Functions only.
.DESCRIPTION
    Nothing in this file calls Azure or Entra on its own: the pure functions (bodies, matching, command text, manifest) are unit-tested by tests/Test-Identity.ps1 and the two scripts call Graph and ARM
    through the shared wrappers (Invoke-Graph, Invoke-AzRest). The private key is written once, to an owner-only file outside the repository, and is never returned, logged or passed to a function.
#>
Set-StrictMode -Version Latest

$script:DeployerMarkerPrefix = 'cs22-demo-deployer'   # NOT `cs22-demo:<env>`: the demo's Entra removal (marker discovery) must never find, and so never delete, its own deployment identity
$script:UserAdministratorTemplateId = 'fe930be7-5e62-47db-91af-98c3a49a38b1'

function Get-DeployerAppName { param([Parameter(Mandatory)][string]$Environment) return "tf-demo-deployer-$(Assert-EnvironmentName $Environment)" }
function Get-DeployerMarker { param([Parameter(Mandatory)][string]$Environment) return "$($script:DeployerMarkerPrefix):$(Assert-EnvironmentName $Environment)" }

# ---------------------------------------------------------------------------------------------------------------
# Manifest: `.azure/<env>/deployer-principal.manifest.json` (gitignored twice: `.azure/` and `*.manifest.json`). IDs, thumbprint and PATHS only: never a key, password or token.
# ---------------------------------------------------------------------------------------------------------------
function Get-DeployerManifestPath {
    param([Parameter(Mandatory)][string]$Environment, [switch]$Removed)
    $name = if ($Removed) { 'deployer-principal.removed.manifest.json' } else { 'deployer-principal.manifest.json' }
    return (Join-Path (Get-AzdEnvDir $Environment) $name)
}

function Read-DeployerManifest {
    param([Parameter(Mandatory)][string]$Environment)
    $p = Get-DeployerManifestPath -Environment $Environment
    if (Test-Path $p) { return (Get-Content $p -Raw | ConvertFrom-Json -AsHashtable -Depth 20) }
    return @{ schemaVersion = 1; environment = $Environment; marker = (Get-DeployerMarker $Environment); tenantId = $script:DemoConst.TenantId; subscriptionId = $script:DemoConst.SubscriptionId
        application = @{}; servicePrincipal = @{}; certificate = @{}; azureRoleAssignments = @(); graphAppRoleAssignments = @(); directoryRoleAssignments = @(); ownershipsAdopted = @() }
}

function Save-DeployerManifest {
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][hashtable]$Manifest, [switch]$Removed)
    $p = Get-DeployerManifestPath -Environment $Environment -Removed:$Removed
    $dir = Split-Path $p -Parent
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $Manifest.updatedUtc = Get-UtcStamp
    $json = $Manifest | ConvertTo-Json -Depth 20
    if ($json -match '(?i)BEGIN [A-Z ]*PRIVATE KEY|"(password|secret|clientSecret)"') { throw 'ABORT: the deployer manifest would contain key or secret material.' }
    $tmp = "$p.tmp"
    Set-Content -Path $tmp -Value $json -Encoding utf8
    Move-Item -Path $tmp -Destination $p -Force
}

# ---------------------------------------------------------------------------------------------------------------
# Graph application bodies and matching (pure)
# ---------------------------------------------------------------------------------------------------------------
function Resolve-GraphAppRoleIds {
    <# `appRoles` of the Microsoft Graph service principal -> @{ name = id } for the required application permission names. Throws for a name Graph does not know (a typo must not become a silent gap). #>
    param([Parameter(Mandatory)][object[]]$GraphAppRoles, [Parameter(Mandatory)][string[]]$Names)
    $map = [ordered]@{}
    foreach ($n in $Names) {
        $hit = @($GraphAppRoles | Where-Object { [string](Get-Prop $_ 'value') -eq $n -and @(Get-Prop $_ 'allowedMemberTypes' @()) -contains 'Application' -and (Get-Prop $_ 'isEnabled' $true) }) | Select-Object -First 1
        if (-not $hit) { throw "Microsoft Graph has no enabled application permission named '$n'." }
        $map[$n] = [string]$hit.id
    }
    return $map
}

function Get-DeployerPermissionDelta {
    <#
    .SYNOPSIS Pure. Which of the required Graph application permissions the deployer already holds and which a (re-)run of the bootstrap ADDS.
    .PARAMETER GrantedAppRoleIds appRoleId of every Microsoft Graph app role assignment the service principal has now (empty for a principal that does not exist yet).
    .OUTPUTS  @{ present = @(names); missing = @(names) } in the order of -Names. Nothing is ever removed by the bootstrap: a permission the principal holds beyond -Names stays.
    #>
    param([Parameter(Mandatory)][object[]]$GraphAppRoles, [Parameter(Mandatory)][string[]]$Names, [AllowEmptyCollection()][string[]]$GrantedAppRoleIds = @())
    $ids = Resolve-GraphAppRoleIds -GraphAppRoles $GraphAppRoles -Names $Names
    $have = @($GrantedAppRoleIds | ForEach-Object { ([string]$_).ToLowerInvariant() })
    $present = [System.Collections.Generic.List[string]]::new(); $missing = [System.Collections.Generic.List[string]]::new()
    foreach ($n in $Names) { if ($have -contains $ids[$n].ToLowerInvariant()) { $present.Add($n) } else { $missing.Add($n) } }
    return @{ present = $present.ToArray(); missing = $missing.ToArray() }
}

function Get-DeployerKeyCredential {
    param([Parameter(Mandatory)][string]$PublicCertBase64, [Parameter(Mandatory)][string]$DisplayName)
    return @{ type = 'AsymmetricX509Cert'; usage = 'Verify'; key = $PublicCertBase64; displayName = $DisplayName }
}

function Get-DeployerAppBody {
    <# The application body. keyCredentials carry the PUBLIC certificate only; passwordCredentials never appear. requiredResourceAccess DECLARES the Graph application permissions (consent is separate). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][System.Collections.IDictionary]$RoleIds, [string]$PublicCertBase64, [string]$KeyDisplayName)
    $marker = Get-DeployerMarker $Environment
    $body = @{
        displayName = (Get-DeployerAppName $Environment); signInAudience = 'AzureADMyOrg'; tags = @($marker)
        notes = "CS22 demo deployment identity ($marker): certificate credential only, no client secret. Removed by Demo/scripts/identity/Remove-DeploymentPrincipal.ps1."
        requiredResourceAccess = @(@{ resourceAppId = $script:DemoGraphAppId; resourceAccess = @($RoleIds.Keys | ForEach-Object { @{ id = $RoleIds[$_]; type = 'Role' } }) })
    }
    if ($PublicCertBase64) { $body.keyCredentials = @(Get-DeployerKeyCredential -PublicCertBase64 $PublicCertBase64 -DisplayName $KeyDisplayName) }
    return $body
}

function Test-DeployerKeyIdentifierMatches {
    <#
    .SYNOPSIS Pure. True when a Graph `customKeyIdentifier` identifies the certificate with this SHA-1 thumbprint.
    .DESCRIPTION
        Graph documents the property as "a 40-character binary type, Base64 encoded", and the encodings seen in practice differ: base64 of the 20 raw thumbprint bytes, base64 of the 40 ASCII hex characters (the
        "40-character binary"), or the plain 40-character hex string (what az prints). All three are accepted; the earlier code knew only the first, which is why a live re-run never recognised its own certificate.
    #>
    param([AllowEmptyString()][string]$Identifier, [Parameter(Mandatory)][string]$Thumbprint)
    $id = ([string]$Identifier).Trim()
    if (-not $id) { return $false }
    $t = ($Thumbprint -replace '\s', '')
    if ($id -ieq $t) { return $true }                                   # plain hex
    $bytes = $null
    try { $bytes = [Convert]::FromBase64String($id) } catch { return $false }
    if ([Convert]::ToHexString($bytes) -ieq $t) { return $true }        # base64 of the 20 raw bytes
    if ($bytes.Length -eq 40 -and ([Text.Encoding]::ASCII.GetString($bytes) -ieq $t)) { return $true }   # base64 of the 40 ASCII hex characters
    return $false
}

function Test-DeployerKeyCredentialPresent {
    <#
    .SYNOPSIS True when the application already carries the certificate with this SHA-1 thumbprint and it is still valid for at least $MinDays days.
    .DESCRIPTION
        Match 1: `customKeyIdentifier` in any encoding (Test-DeployerKeyIdentifierMatches).
        Match 2 (only when -NotAfterUtc, the end date of the LOCAL certificate, is given): Graph returns `customKeyIdentifier` null for anything but a single-object `$select=keyCredentials` read, so a credential of
        type AsymmetricX509Cert whose `endDateTime` equals the local certificate's NotAfter (within 2 minutes; Graph truncates to the second) is accepted as the same certificate.
    #>
    param([object[]]$KeyCredentials = @(), [Parameter(Mandatory)][string]$Thumbprint, [int]$MinDays = 7, [datetime]$NowUtc = ([datetime]::UtcNow), $NotAfterUtc = $null)
    foreach ($k in @($KeyCredentials)) {
        $end = ConvertTo-DateTimeOffset (Get-Prop $k 'endDateTime')
        if (-not $end -or $end.UtcDateTime -le $NowUtc.AddDays($MinDays)) { continue }
        if (Test-DeployerKeyIdentifierMatches -Identifier ([string](Get-Prop $k 'customKeyIdentifier' '')) -Thumbprint $Thumbprint) { return $true }
        if ($null -ne $NotAfterUtc -and [string](Get-Prop $k 'type' 'AsymmetricX509Cert') -eq 'AsymmetricX509Cert' -and [Math]::Abs(($end - [DateTimeOffset]$NotAfterUtc).TotalSeconds) -le 120) { return $true }
    }
    return $false
}

function Get-DeployerCertReuseDecision {
    <#
    .SYNOPSIS Pure. Decides whether a re-run of the bootstrap keeps the certificate it already has (a permissions-only re-run must) or creates a new one, and says WHY in a sentence the operator can read.
    .OUTPUTS  @{ reuse = $bool; reason = 'text' }. A new certificate replaces the application's key credentials (the old thumbprint stops working) and deletes the old PEM, so every "no" names its cause.
    .PARAMETER PemInfo @{ Thumbprint; NotAfterUtc; DaysLeft } read from the PEM, or $null when the file does not exist / holds no usable key.
    #>
    param(
        [switch]$Rotate, [string]$ManifestThumbprint, [string]$ManifestPemPath, [bool]$AppFound = $false, [object[]]$KeyCredentials = @(),
        $PemInfo = $null, [int]$MinDays = 7, [datetime]$NowUtc = ([datetime]::UtcNow)
    )
    if ($Rotate) { return @{ reuse = $false; reason = '-RotateCertificate was given.' } }
    if (-not $ManifestThumbprint -or -not $ManifestPemPath) { return @{ reuse = $false; reason = 'the manifest records no certificate yet.' } }
    if (-not $PemInfo) { return @{ reuse = $false; reason = "the recorded PEM '$ManifestPemPath' is missing or unreadable." } }
    if ([string]$PemInfo.Thumbprint -ne $ManifestThumbprint.ToUpperInvariant()) { return @{ reuse = $false; reason = "the PEM holds certificate $($PemInfo.Thumbprint), not the recorded $ManifestThumbprint." } }
    if ($PemInfo.DaysLeft -le $MinDays) { return @{ reuse = $false; reason = ('the certificate has {0:N1} days left (a reuse needs more than {1}).' -f $PemInfo.DaysLeft, $MinDays) } }
    if (-not $AppFound) { return @{ reuse = $false; reason = 'the application does not exist in Entra yet.' } }
    if (-not (Test-DeployerKeyCredentialPresent -KeyCredentials $KeyCredentials -Thumbprint $ManifestThumbprint -MinDays $MinDays -NowUtc $NowUtc -NotAfterUtc ([DateTimeOffset]$PemInfo.NotAfterUtc))) {
        return @{ reuse = $false; reason = "Entra does not hold certificate $($ManifestThumbprint.Substring(0, 8))... on the application (or it expires within $MinDays days)." }
    }
    return @{ reuse = $true; reason = 'valid, held by Entra, PEM present.' }
}

# ---------------------------------------------------------------------------------------------------------------
# Certificate and private file
# ---------------------------------------------------------------------------------------------------------------
function Write-DemoPrivateFile {
    <# Creates the file EMPTY, restricts it to the current user (Windows: protected ACL with one rule; Unix: mode 600), and only then writes the text. The key is never in a file other users can read. #>
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$Text)
    $dir = Split-Path -Path $Path -Parent
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
    New-Item -ItemType File -Path $Path -Force | Out-Null
    if ($IsWindows) {
        $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = [System.Security.AccessControl.FileSecurity]::new()
        $acl.SetOwner($user)
        $acl.SetAccessRuleProtection($true, $false)   # no inherited rules
        $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($user, [System.Security.AccessControl.FileSystemRights]::FullControl, [System.Security.AccessControl.AccessControlType]::Allow))
        Set-Acl -LiteralPath $Path -AclObject $acl
    }
    else { [IO.File]::SetUnixFileMode($Path, ([IO.UnixFileMode]::UserRead -bor [IO.UnixFileMode]::UserWrite)) }
    [IO.File]::WriteAllText($Path, $Text, [Text.UTF8Encoding]::new($false))
}

function New-DemoDeployerCertificate {
    <#
    .SYNOPSIS Generates a self-signed RSA certificate for the deployer, writes the PEM (key + certificate) to an owner-only file, and imports a NON-EXPORTABLE copy into Cert:\CurrentUser\My (Windows).
    .OUTPUTS  @{ Thumbprint; NotBefore; NotAfter; PublicCertBase64; PemPath; StoreImported; KeyLength } . The private key is not part of the result.
    #>
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$PemPath,
        [ValidateRange(1, 365)][int]$ValidityDays = 30,
        [ValidateSet(2048, 3072, 4096)][int]$KeyLength = 3072,
        [switch]$SkipStore
    )
    $rsa = [System.Security.Cryptography.RSA]::Create($KeyLength)
    $cert = $null; $imported = $null
    try {
        $req = [System.Security.Cryptography.X509Certificates.CertificateRequest]::new([System.Security.Cryptography.X509Certificates.X500DistinguishedName]::new("CN=$Name"), $rsa, [System.Security.Cryptography.HashAlgorithmName]::SHA256, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
        $req.CertificateExtensions.Add([System.Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new([System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature, $true))
        $nb = [DateTimeOffset]::UtcNow.AddMinutes(-5); $na = [DateTimeOffset]::UtcNow.AddDays($ValidityDays)
        $cert = $req.CreateSelfSigned($nb, $na)
        Write-DemoPrivateFile -Path $PemPath -Text (($rsa.ExportPkcs8PrivateKeyPem()) + "`n" + ($cert.ExportCertificatePem()) + "`n")
        $stored = $false
        if (-not $SkipStore -and $IsWindows) {
            $pw = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(18))   # in memory only, for this one hand-over
            $pfx = $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Pfx, $pw)
            $flags = [System.Security.Cryptography.X509Certificates.X509KeyStorageFlags]::PersistKeySet -bor [System.Security.Cryptography.X509Certificates.X509KeyStorageFlags]::UserKeySet   # NOT Exportable
            $loader = ('System.Security.Cryptography.X509Certificates.X509CertificateLoader' -as [type])
            $imported = if ($loader) { $loader::LoadPkcs12($pfx, $pw, $flags) } else { [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($pfx, $pw, $flags) }
            $pw = $null; $pfx = $null
            $store = [System.Security.Cryptography.X509Certificates.X509Store]::new('My', 'CurrentUser')
            try { $store.Open('ReadWrite'); $store.Add($imported); $stored = $true } finally { $store.Close() }
        }
        return @{ Thumbprint = $cert.Thumbprint.ToUpperInvariant(); NotBefore = $nb; NotAfter = $na; PublicCertBase64 = [Convert]::ToBase64String($cert.RawData); PemPath = $PemPath; StoreImported = $stored; KeyLength = $KeyLength }
    }
    finally { if ($imported) { $imported.Dispose() }; if ($cert) { $cert.Dispose() }; $rsa.Dispose() }
}

function Remove-DemoDeployerCertificate {
    <# Removes the certificate of $Thumbprint from Cert:\CurrentUser\My and shreds + deletes the PEM. Idempotent. Returns @{ storeRemoved; pemRemoved }. #>
    param([Parameter(Mandatory)][string]$Thumbprint, [string]$PemPath)
    $r = @{ storeRemoved = $false; pemRemoved = $false }
    if ($IsWindows) {
        $store = [System.Security.Cryptography.X509Certificates.X509Store]::new('My', 'CurrentUser')
        try {
            $store.Open('ReadWrite')
            foreach ($c in @($store.Certificates.Find([System.Security.Cryptography.X509Certificates.X509FindType]::FindByThumbprint, $Thumbprint, $false))) { $store.Remove($c); $r.storeRemoved = $true; $c.Dispose() }
        }
        finally { $store.Close() }
    }
    if ($PemPath -and (Test-Path -LiteralPath $PemPath)) {
        $len = (Get-Item -LiteralPath $PemPath).Length
        try { [IO.File]::WriteAllBytes($PemPath, (New-Object byte[] $len)) } catch { Write-Verbose "overwrite of the PEM failed: $($_.Exception.Message)" }
        Remove-Item -LiteralPath $PemPath -Force
        $r.pemRemoved = $true
    }
    return $r
}

# ---------------------------------------------------------------------------------------------------------------
# What the operator copies after the bootstrap (pure text: IDs, thumbprint and a path; no secret)
# ---------------------------------------------------------------------------------------------------------------
function Get-DeployerRunCommands {
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ClientId, [Parameter(Mandatory)][string]$Thumbprint, [Parameter(Mandatory)][string]$PemPath)
    $s = @{ ClientId = $ClientId; Thumbprint = $Thumbprint; TenantId = $script:DemoConst.TenantId; PemPath = $PemPath }
    $q = { param($a) if ([string]$a -match '\s') { '"' + $a + '"' } else { [string]$a } }   # the profile path may contain a space
    $az = ((Get-DemoAzLoginArgs -Settings $s) | ForEach-Object { & $q $_ }) -join ' '
    $azd = ((Get-DemoAzdLoginArgs -Settings $s) | ForEach-Object { & $q $_ }) -join ' '
    return @(
        '# 1. in the PowerShell window that will run the deployment (nothing here is a secret):',
        "`$env:DEMO_AUTH_MODE = 'Spn'",
        "`$env:DEMO_DEPLOYER_CLIENT_ID = '$ClientId'",
        "`$env:DEMO_DEPLOYER_CERT_THUMBPRINT = '$Thumbprint'",
        '# 2. sign in (the demo scripts also do this by themselves in Spn mode; azd needs it before `azd provision` / `azd up`):',
        "az $az",
        "az account set --subscription $($script:DemoConst.SubscriptionId)",
        "azd $azd",
        '# 3. tell azd who deploys (the preprovision hook also writes these values):',
        "azd env set AZURE_PRINCIPAL_TYPE ServicePrincipal -e $Environment",
        '# 4. run, for example:  pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -Phase Preflight'
    )
}

function Get-DeployerAdoptableObjects {
    <# Application and service principal object IDs recorded in the Entra manifests (`.azure/*/entra-objects.json`) that the deployer should own, so that Application.ReadWrite.OwnedBy reaches objects an operator created earlier. #>
    param([Parameter(Mandatory)][string[]]$ManifestPaths)
    $out = [System.Collections.Generic.List[hashtable]]::new()
    $seen = @{}
    foreach ($p in $ManifestPaths) {
        if (-not (Test-Path -LiteralPath $p)) { continue }
        $m = Get-Content -LiteralPath $p -Raw | ConvertFrom-Json -AsHashtable -Depth 20
        foreach ($e in @(Get-Prop $m 'entries' @())) {
            $kind = [string](Get-Prop $e 'kind' '')
            if ($kind -notin 'application', 'servicePrincipal') { continue }
            $id = [string](Get-Prop $e 'id' '')
            if (-not $id -or $seen.ContainsKey("$kind/$id")) { continue }
            $seen["$kind/$id"] = $true
            $out.Add(@{ collection = $(if ($kind -eq 'application') { 'applications' } else { 'servicePrincipals' }); id = $id; displayName = [string](Get-Prop $e 'displayName' '') })
        }
    }
    return $out.ToArray()
}
