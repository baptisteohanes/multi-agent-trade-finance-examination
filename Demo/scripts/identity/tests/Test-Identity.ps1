#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the deployment service principal support (DEMO_AUTH_MODE, bootstrap and removal helpers). No Azure, Entra or network call is made: az, Graph and ARM helpers are replaced by in-memory fakes.
.DESCRIPTION
    Covers: auth mode selection (default Interactive, typo refused), Spn settings validation, the exact `az login` / `azd auth login` arguments, certificate generation (RSA >= 2048, 3072 default, public data only
    in the manifest, owner-only PEM ACL, NON-EXPORTABLE store copy, removal shreds the PEM), PEM-inside-repository refusal, expiry and thumbprint checks, the context guard in both modes (a user is refused in Spn mode, a
    service principal in Interactive mode, the wrong service principal in both), the deployer identity read from its own token, AZURE_PRINCIPAL_ID / AZURE_PRINCIPAL_TYPE synchronisation, self-ownership of created
    apps, relogin without a prompt, the minimal Graph permission list (no *.ReadWrite.All for applications, no directory-wide permission), Graph role ID resolution by name, application body (no secret, public key only,
    marker distinct from the demo marker), key credential matching, the manifest (refuses secret material), the printed commands, key redaction, and static rules.
    Run:  pwsh -NoProfile -File Demo/scripts/identity/tests/Test-Identity.ps1
#>
Set-StrictMode -Version Latest
$idRoot = Split-Path -Parent $PSScriptRoot
$scriptsRoot = Split-Path -Parent $idRoot
. (Join-Path $scriptsRoot 'testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
$demoDir = (Resolve-Path (Join-Path $scriptsRoot '..')).Path   # NOT $demoRoot: PowerShell variables are case-insensitive and EntraCommon owns $script:DemoRoot
. (Join-Path $scriptsRoot 'entra/lib/EntraCommon.ps1')
. (Join-Path $scriptsRoot 'entra/lib/EntraApps.ps1')
. (Join-Path $scriptsRoot 'hooks/lib/HookCommon.ps1')
. (Join-Path $idRoot 'lib/DeployerPrincipal.ps1')
. (Join-Path $scriptsRoot 'agents/Deploy-Agents.ps1')
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-id-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$script:DemoRoot = $tmp          # manifests go to a throw-away folder, never into the repo
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }
function New-FakeJwt([hashtable]$Claims) {
    $b = { param($o) [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($o | ConvertTo-Json -Compress))).TrimEnd('=').Replace('+', '-').Replace('/', '_') }
    return ((& $b @{ alg = 'RS256'; typ = 'JWT' }) + '.' + (& $b $Claims) + '.c2ln')
}
$envKeys = 'DEMO_AUTH_MODE', 'DEMO_DEPLOYER_CLIENT_ID', 'DEMO_DEPLOYER_CERT_THUMBPRINT', 'DEMO_DEPLOYER_CERT_PEM', 'AZURE_PRINCIPAL_ID', 'AZURE_PRINCIPAL_TYPE'
$savedEnv = @{}; foreach ($k in $envKeys) { $savedEnv[$k] = [Environment]::GetEnvironmentVariable($k) }
function Reset-Env { foreach ($k in $envKeys) { [Environment]::SetEnvironmentVariable($k, $null) } }
$CID = '11111111-2222-3333-4444-555555555555'
$SPOID = '99999999-8888-7777-6666-555555555555'

try {
    Reset-Env
    # ---- static: parse, secret rules ----------------------------------------------------------------------------------
    $files = @(Get-ChildItem $idRoot -Recurse -File -Include *.ps1)
    $bad = foreach ($f in $files) { $e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$null, [ref]$e); if ($e) { "$($f.Name): $($e[0].Message)" } }
    Assert 'every PowerShell file of the identity folder parses' (-not $bad) ($bad -join '; ')
    $src = ($files | Where-Object { $_.Name -ne 'Test-Identity.ps1' } | ForEach-Object { Get-Content $_.FullName -Raw }) -join "`n"
    Assert 'no client secret is ever created (no passwordCredentials, addPassword, ConvertTo-SecureString, az ad sp create-for-rbac)' ($src -notmatch '(?i)passwordCredentials\s*=|addPassword|ConvertTo-SecureString|create-for-rbac|client_secret')
    Assert 'the private key is never exported to a PFX file or written with Export-PfxCertificate' ($src -notmatch '(?i)Export-PfxCertificate|Export-Certificate|WriteAllBytes\(\s*\$\w+\s*,\s*\$pfx')
    Assert 'no ROPC or password sign-in anywhere' ($src -notmatch '(?i)grant_type=password|--use-device-code|username\s+.*--password\s+\$')
    $cs = Get-Content (Join-Path $scriptsRoot 'entra/lib/EntraApps.ps1') -Raw
    Assert 'the app flow confirms self-ownership after creating the application and the service principal (Spn mode)' (([regex]::Matches($cs, 'Confirm-DemoSelfOwnership')).Count -ge 3)

    # ---- mode ---------------------------------------------------------------------------------------------------------
    Assert 'default mode is Interactive (backward compatible)' ((Get-DemoAuthMode) -eq 'Interactive' -and -not (Test-DemoSpnMode))
    $env:DEMO_AUTH_MODE = 'spn'; Assert 'mode Spn is case-insensitive' ((Get-DemoAuthMode) -eq 'Spn' -and (Test-DemoSpnMode))
    $env:DEMO_AUTH_MODE = 'INTERACTIVE'; Assert 'mode Interactive is case-insensitive' ((Get-DemoAuthMode) -eq 'Interactive')
    $env:DEMO_AUTH_MODE = 'Spnn'; Assert 'a mistyped mode is refused (never a silent fallback to another identity)' ((Throws { Get-DemoAuthMode }) -match 'not valid')
    Reset-Env

    # ---- settings -----------------------------------------------------------------------------------------------------
    $m = Throws { Get-DemoDeployerSettings }
    Assert 'Spn settings: both missing values are named and the bootstrap is pointed to' ($m -match 'DEMO_DEPLOYER_CLIENT_ID and DEMO_DEPLOYER_CERT_THUMBPRINT' -and $m -match 'New-DeploymentPrincipal')
    $env:DEMO_DEPLOYER_CLIENT_ID = 'nope'; $env:DEMO_DEPLOYER_CERT_THUMBPRINT = 'AB' * 20
    Assert 'Spn settings: a non-GUID client ID is refused' ((Throws { Get-DemoDeployerSettings }) -match 'not a GUID')
    $env:DEMO_DEPLOYER_CLIENT_ID = $CID; $env:DEMO_DEPLOYER_CERT_THUMBPRINT = 'xyz'
    Assert 'Spn settings: a malformed thumbprint is refused' ((Throws { Get-DemoDeployerSettings }) -match '40 hex')
    $env:DEMO_DEPLOYER_CERT_THUMBPRINT = ('ab' * 20)
    $s = Get-DemoDeployerSettings
    Assert 'Spn settings: normalised (lower-case client ID, upper-case thumbprint), tenant is the sandbox constant' ($s.ClientId -eq $CID -and $s.Thumbprint -eq ('AB' * 20) -and $s.TenantId -eq $script:DemoConst.TenantId)
    Assert 'default PEM path is outside the repository, named after the thumbprint' ((-not (Test-DemoPathInsideRepository -Path $s.PemPath)) -and $s.PemPath.EndsWith(('AB' * 20) + '.pem'))
    Assert 'a path inside a git working tree is detected' (Test-DemoPathInsideRepository -Path (Join-Path $demoDir 'x.pem'))
    $azArgs = Get-DemoAzLoginArgs -Settings $s
    Assert 'az login arguments: service principal, client ID, PEM PATH via --certificate (not --password), sandbox tenant, no subscription required' (($azArgs -join ' ') -eq "login --service-principal --username $CID --certificate $($s.PemPath) --tenant $($script:DemoConst.TenantId) --allow-no-subscriptions")
    Assert 'azd login arguments use the certificate file' (((Get-DemoAzdLoginArgs -Settings $s) -join ' ') -eq "auth login --client-id $CID --client-certificate $($s.PemPath) --tenant-id $($script:DemoConst.TenantId)")
    Reset-Env

    # ---- certificate (default length, store copy, ACL, removal) -----------------------------------------------------------
    $pemPath = Join-Path $tmp 'deployer.pem'
    $isWin = [bool]$IsWindows
    $cert = New-DemoDeployerCertificate -Name 'tf-demo-deployer-tdev' -PemPath $pemPath -ValidityDays 30
    try {
        Assert 'default key length is 3072 (>= 2048)' ($cert.KeyLength -eq 3072)
        $text = Get-Content $pemPath -Raw
        Assert 'PEM holds one PKCS#8 private key and one certificate (what az and azd read)' (($text -match '-----BEGIN PRIVATE KEY-----') -and ($text -match '-----BEGIN CERTIFICATE-----'))
        $info = Get-DemoDeployerCertInfo -PemPath $pemPath
        Assert 'certificate info: thumbprint matches the created certificate, about 30 days left' (($info.Thumbprint -eq $cert.Thumbprint) -and ($info.DaysLeft -gt 29.9) -and ($info.DaysLeft -lt 30.1))
        Assert 'the result carries the PUBLIC certificate only (no key material)' (($cert.PublicCertBase64 -match '^[A-Za-z0-9+/=]+$') -and (($cert | ConvertTo-Json -Depth 5) -notmatch 'PRIVATE'))
        $rsaSize = ([System.Security.Cryptography.X509Certificates.X509Certificate2]::CreateFromPem(([regex]::Match($text, '-----BEGIN CERTIFICATE-----[\s\S]+?-----END CERTIFICATE-----').Value), ([regex]::Match($text, '-----BEGIN PRIVATE KEY-----[\s\S]+?-----END PRIVATE KEY-----').Value)))
        Assert 'the PEM key matches the certificate and is RSA-3072' ($rsaSize.HasPrivateKey -and [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($rsaSize).KeySize -eq 3072)
        $rsaSize.Dispose()
        if ($isWin) {
            $acl = Get-Acl -LiteralPath $pemPath
            $rules = @($acl.Access)
            Assert 'PEM ACL: inheritance removed, ONE rule, for the current user' ($acl.AreAccessRulesProtected -and $rules.Count -eq 1 -and $rules[0].IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value -eq [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
            Assert 'the store copy exists in Cert:\CurrentUser\My' ($cert.StoreImported -and (Test-Path "Cert:\CurrentUser\My\$($cert.Thumbprint)"))
            $sc = Get-Item "Cert:\CurrentUser\My\$($cert.Thumbprint)"
            $threw = $false; try { $null = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($sc).ExportParameters($true) } catch { $threw = $true }
            Assert 'the store copy is NON-EXPORTABLE (private parameters cannot be exported)' $threw
            Assert 'the store copy can still SIGN (a Windows-native tool can use it by thumbprint)' ($null -ne [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($sc).SignData([byte[]](1, 2, 3), [System.Security.Cryptography.HashAlgorithmName]::SHA256, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1))
        }
        # PEM checks
        $env:DEMO_DEPLOYER_CLIENT_ID = $CID; $env:DEMO_DEPLOYER_CERT_THUMBPRINT = $cert.Thumbprint; $env:DEMO_DEPLOYER_CERT_PEM = $pemPath
        $st = Get-DemoDeployerSettings
        $ci = Assert-DemoDeployerCert -Settings $st
        Assert 'Assert-DemoDeployerCert accepts the valid certificate' ($ci.DaysLeft -gt 29)
        $st2 = @{} + $st; $st2.Thumbprint = ('CD' * 20)
        Assert 'a PEM that does not match the thumbprint is refused' ((Throws { Assert-DemoDeployerCert -Settings $st2 }) -match 'differs')
        $st3 = @{} + $st; $st3.PemPath = (Join-Path $demoDir 'inside-repo.pem')
        Assert 'a PEM inside the git working tree is refused before it is read' ((Throws { Assert-DemoDeployerCert -Settings $st3 }) -match 'inside a git working tree')
        Assert 'a missing PEM is refused with the way out' ((Throws { Get-DemoDeployerCertInfo -PemPath (Join-Path $tmp 'absent.pem') }) -match 'does not exist')
        $short = New-DemoDeployerCertificate -Name 'tf-short' -PemPath (Join-Path $tmp 'short.pem') -ValidityDays 1 -KeyLength 2048 -SkipStore
        $stS = @{ ClientId = $CID; Thumbprint = $short.Thumbprint; TenantId = $script:DemoConst.TenantId; PemPath = (Join-Path $tmp 'short.pem') }
        $warn = Assert-DemoDeployerCert -Settings $stS 6>&1 | Out-String
        Assert 'a certificate with under 3 days left warns (2048-bit accepted)' (($warn -match 'expires in') -and $short.KeyLength -eq 2048)
    }
    finally {
        $rm = Remove-DemoDeployerCertificate -Thumbprint $cert.Thumbprint -PemPath $pemPath
    }
    Assert 'removal deletes the PEM and (Windows) the store copy; a second removal is a no-op' ((-not (Test-Path $pemPath)) -and $rm.pemRemoved -and ((-not $isWin) -or ($rm.storeRemoved -and -not (Test-Path "Cert:\CurrentUser\My\$($cert.Thumbprint)"))) -and -not (Remove-DemoDeployerCertificate -Thumbprint $cert.Thumbprint -PemPath $pemPath).pemRemoved)
    Reset-Env

    # ---- JWT claims, Graph roles -------------------------------------------------------------------------------------
    $tok = New-FakeJwt @{ oid = $SPOID; appid = $CID; roles = @('User.ReadWrite.All', 'Application.Read.All') }
    Assert 'JWT claims are decoded locally' ((Get-JwtClaim -Token $tok -Name 'oid') -eq $SPOID -and $null -eq (Get-JwtClaim -Token $tok -Name 'absent'))
    Assert 'Get-GraphRolesMissing names exactly the permissions absent from the roles claim' ((@(Get-GraphRolesMissing -Token $tok -Required @('User.ReadWrite.All', 'AppRoleAssignment.ReadWrite.All')) -join ',') -eq 'AppRoleAssignment.ReadWrite.All')
    Assert 'a token without a roles claim misses everything' ((@(Get-GraphRolesMissing -Token (New-FakeJwt @{ oid = $SPOID }) -Required @('A', 'B'))).Count -eq 2)

    # ---- minimal Graph permissions ------------------------------------------------------------------------------------
    $names = @(Get-DemoDeployerGraphRoles | ForEach-Object { $_.name })
    Assert 'the default Graph permission set is the documented set (8: the original 5, the two persona-TAP permissions, and Group.ReadWrite.All for the persona group)' (($names -join ',') -eq 'Application.ReadWrite.OwnedBy,Application.Read.All,AppRoleAssignment.ReadWrite.All,User.ReadWrite.All,User.DeleteRestore.All,UserAuthenticationMethod.ReadWrite.All,Policy.ReadWrite.AuthenticationMethod,Group.ReadWrite.All')
    Assert 'no tenant-wide application or directory write permission is requested; the only Policy and Group permissions are the TAP ones' (@($names | Where-Object { $_ -match '^(Application\.ReadWrite\.All|Directory\.|RoleManagement|Mail|Files|Sites|AgentIdentity)' }).Count -eq 0 -and @($names | Where-Object { $_ -match '^(Policy|Group)\.' }).Count -eq 2 -and ($names -contains 'Policy.ReadWrite.AuthenticationMethod') -and ($names -contains 'Group.ReadWrite.All'))
    Assert 'the two permissions the user named are in the set (UserAuthenticationMethod.ReadWrite.All, Policy.ReadWrite.AuthenticationMethod) and every TAP permission says why' (($names -contains 'UserAuthenticationMethod.ReadWrite.All') -and (@(Get-DemoDeployerGraphRoles | Where-Object { $_.name -match 'Authentication|Group\.' } | Where-Object { $_.why -match 'Temporary Access Pass|TAP|tf-demo-personas' }).Count -eq 3))
    Assert '-EnablePasswordReset adds exactly one permission; -Extra adds a named one once' ((@(Get-DemoDeployerGraphRoles -IncludePasswordReset).Count -eq 9) -and (@(Get-DemoDeployerGraphRoles -Extra @('Directory.Read.All', 'Directory.Read.All')).Count -eq 9))
    Assert 'every permission carries its reason' (@(Get-DemoDeployerGraphRoles | Where-Object { -not $_.why }).Count -eq 0)
    $graphRoles = @(@{ value = 'User.ReadWrite.All'; id = 'aaaaaaaa-0000-0000-0000-000000000001'; allowedMemberTypes = @('Application'); isEnabled = $true }, @{ value = 'User.Read'; id = 'bbbbbbbb-0000-0000-0000-000000000002'; allowedMemberTypes = @('User'); isEnabled = $true }, @{ value = 'Old.All'; id = 'cccccccc-0000-0000-0000-000000000003'; allowedMemberTypes = @('Application'); isEnabled = $false })
    $ids = Resolve-GraphAppRoleIds -GraphAppRoles $graphRoles -Names @('User.ReadWrite.All')
    Assert 'Graph role IDs are resolved by NAME' ($ids['User.ReadWrite.All'] -eq 'aaaaaaaa-0000-0000-0000-000000000001')
    Assert 'a delegated-only, disabled or unknown permission name is refused' (((Throws { Resolve-GraphAppRoleIds -GraphAppRoles $graphRoles -Names @('User.Read') }) -match 'no enabled application permission') -and ((Throws { Resolve-GraphAppRoleIds -GraphAppRoles $graphRoles -Names @('Old.All') }) -match 'no enabled') -and ((Throws { Resolve-GraphAppRoleIds -GraphAppRoles $graphRoles -Names @('Nope.All') }) -match 'no enabled'))

    # ---- re-running the bootstrap on an existing principal ADDS the missing Graph permissions (idempotent), and -PlanOnly lists exactly what is added ------------------------------------------
    $allGraph = @(foreach ($n in $names) { @{ value = $n; id = [guid]::NewGuid().ToString(); allowedMemberTypes = @('Application'); isEnabled = $true } })
    $idMap = Resolve-GraphAppRoleIds -GraphAppRoles $allGraph -Names $names
    $held5 = @($names | Select-Object -First 5 | ForEach-Object { $idMap[$_] })
    $d = Get-DeployerPermissionDelta -GraphAppRoles $allGraph -Names $names -GrantedAppRoleIds $held5
    Assert 'delta: a principal that holds the original 5 permissions is missing exactly the three new ones, in order' ((($d.missing -join ',') -eq 'UserAuthenticationMethod.ReadWrite.All,Policy.ReadWrite.AuthenticationMethod,Group.ReadWrite.All') -and ($d.present.Count -eq 5))
    $dAll = Get-DeployerPermissionDelta -GraphAppRoles $allGraph -Names $names -GrantedAppRoleIds @($names | ForEach-Object { $idMap[$_].ToUpperInvariant() })
    Assert 'delta: nothing is missing when everything is held (re-run is a no-op; id case does not matter)' (($dAll.missing.Count -eq 0) -and ($dAll.present.Count -eq 8))
    $dNone = Get-DeployerPermissionDelta -GraphAppRoles $allGraph -Names $names
    Assert 'delta: a principal that does not exist yet is missing all of them' (($dNone.missing.Count -eq 8) -and ($dNone.present.Count -eq 0))
    $dExtra = Get-DeployerPermissionDelta -GraphAppRoles $allGraph -Names $names -GrantedAppRoleIds @($held5 + 'ffffffff-0000-0000-0000-000000000009')
    Assert 'delta: a permission held beyond the required set is neither listed nor removed' (($dExtra.missing.Count -eq 3) -and (@($dExtra.present).Count -eq 5))
    $npSrc = Get-Content (Join-Path $idRoot 'New-DeploymentPrincipal.ps1') -Raw
    Assert 'bootstrap: the plan (also -PlanOnly) reads the existing assignments and prints THIS RUN ADDS before the PlanOnly return, with no write before it' (($npSrc.IndexOf('Get-DeployerPermissionDelta') -gt 0) -and ($npSrc.IndexOf('THIS RUN ADDS') -lt $npSrc.IndexOf('if ($PlanOnly) { Write-Step')) -and ($npSrc.IndexOf('Get-DeployerPermissionDelta') -lt $npSrc.IndexOf("-Method POST -Path '/applications'")))
    Assert 'bootstrap: the grant loop skips an assignment that exists (idempotent) and only POSTs the missing ones; nothing is ever removed' (($npSrc -match 'if \(\$hit\) \{ \$granted\.Add') -and ($npSrc -notmatch 'DELETE[^\r\n]*appRoleAssignments'))
    $rmSrc = Get-Content (Join-Path $idRoot 'Remove-DeploymentPrincipal.ps1') -Raw
    Assert 'removal does not enumerate Graph permissions (they disappear with the service principal): nothing to update for the new ones' ($rmSrc -notmatch 'UserAuthenticationMethod|Policy\.ReadWrite|Get-DemoDeployerGraphRoles')

    # ---- application body, marker, manifest, commands ---------------------------------------------------------------
    $body = Get-DeployerAppBody -Environment 'tdev' -RoleIds $ids -PublicCertBase64 'QUJD' -KeyDisplayName 'k'
    $json = $body | ConvertTo-Json -Depth 10
    Assert 'app body: certificate credential (public key) only, no password credential, tenant-only audience, roles declared' (($json -notmatch 'passwordCredentials|secretText|PRIVATE') -and $body.keyCredentials.Count -eq 1 -and $body.keyCredentials[0].type -eq 'AsymmetricX509Cert' -and $body.signInAudience -eq 'AzureADMyOrg' -and $body.requiredResourceAccess[0].resourceAppId -eq '00000003-0000-0000-c000-000000000000' -and $body.requiredResourceAccess[0].resourceAccess[0].type -eq 'Role')
    Assert 'app name tf-demo-deployer-<env>; marker differs from the demo marker (the demo Entra removal can never find or delete it)' ((Get-DeployerAppName 'tdev') -eq 'tf-demo-deployer-tdev' -and (Get-DeployerMarker 'tdev') -ne (Get-DemoMarker 'tdev') -and (Get-DeployerMarker 'tdev') -notlike 'cs22-demo:*')
    Assert 'a patch body without a certificate carries no keyCredentials' (-not (Get-DeployerAppBody -Environment 'tdev' -RoleIds $ids).ContainsKey('keyCredentials'))
    $thumb = ('AB' * 20)
    $kc = @(@{ customKeyIdentifier = [Convert]::ToBase64String([Convert]::FromHexString($thumb)); endDateTime = ([datetime]::UtcNow.AddDays(20).ToString('o')) })
    Assert 'key credential match: same thumbprint and valid > 7 days' (Test-DeployerKeyCredentialPresent -KeyCredentials $kc -Thumbprint $thumb)
    Assert 'key credential match: expiring within 7 days, other thumbprint, none -> false' ((-not (Test-DeployerKeyCredentialPresent -KeyCredentials @(@{ customKeyIdentifier = $kc[0].customKeyIdentifier; endDateTime = ([datetime]::UtcNow.AddDays(3).ToString('o')) }) -Thumbprint $thumb)) -and (-not (Test-DeployerKeyCredentialPresent -KeyCredentials $kc -Thumbprint ('CD' * 20))) -and (-not (Test-DeployerKeyCredentialPresent -KeyCredentials @() -Thumbprint $thumb)))
    # the live re-run created a NEW certificate because only ONE of Graph's encodings of customKeyIdentifier was understood
    $end20 = ([datetime]::UtcNow.AddDays(20).ToString('o'))
    $thumbL = '46F712862DADDD5A9382EDD3C696D0960AD5E0AC'
    Assert 'key identifier: base64 of the 20 raw bytes, base64 of the 40 ASCII hex characters (Graph "40-character binary") and plain hex all match; another thumbprint and garbage do not' (
        (Test-DeployerKeyIdentifierMatches -Identifier ([Convert]::ToBase64String([Convert]::FromHexString($thumbL))) -Thumbprint $thumbL) -and
        (Test-DeployerKeyIdentifierMatches -Identifier ([Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($thumbL))) -Thumbprint $thumbL) -and
        (Test-DeployerKeyIdentifierMatches -Identifier $thumbL.ToLowerInvariant() -Thumbprint $thumbL) -and
        (-not (Test-DeployerKeyIdentifierMatches -Identifier ([Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes(('AB' * 20)))) -Thumbprint $thumbL)) -and
        (-not (Test-DeployerKeyIdentifierMatches -Identifier 'not base64 !!' -Thumbprint $thumbL)) -and (-not (Test-DeployerKeyIdentifierMatches -Identifier '' -Thumbprint $thumbL)))
    Assert 'key credential match: the ASCII-hex encoding of customKeyIdentifier is recognised (the live case)' (Test-DeployerKeyCredentialPresent -KeyCredentials @(@{ customKeyIdentifier = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($thumbL)); endDateTime = $end20 }) -Thumbprint $thumbL)
    $naLocal = [DateTimeOffset]::UtcNow.AddDays(20)
    Assert 'key credential match: no identifier (collection read) -> accepted by the certificate end date (+/- 2 min) only when the local NotAfter is given; a different end date is refused' (
        (Test-DeployerKeyCredentialPresent -KeyCredentials @(@{ customKeyIdentifier = $null; type = 'AsymmetricX509Cert'; endDateTime = $naLocal.AddSeconds(-1).ToString('o') }) -Thumbprint $thumbL -NotAfterUtc $naLocal) -and
        (-not (Test-DeployerKeyCredentialPresent -KeyCredentials @(@{ customKeyIdentifier = $null; type = 'AsymmetricX509Cert'; endDateTime = $naLocal.AddSeconds(-1).ToString('o') }) -Thumbprint $thumbL)) -and
        (-not (Test-DeployerKeyCredentialPresent -KeyCredentials @(@{ customKeyIdentifier = $null; type = 'AsymmetricX509Cert'; endDateTime = $naLocal.AddDays(3).ToString('o') }) -Thumbprint $thumbL -NotAfterUtc $naLocal)))
    $pemOk = @{ Thumbprint = $thumbL; NotAfterUtc = $naLocal; DaysLeft = 20.0 }
    $kcLive = @(@{ customKeyIdentifier = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($thumbL)); type = 'AsymmetricX509Cert'; endDateTime = $naLocal.ToString('o') })
    $dReuse = Get-DeployerCertReuseDecision -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $true -KeyCredentials $kcLive -PemInfo $pemOk
    Assert 'reuse decision: a permissions-only re-run (valid PEM, held by Entra) REUSES the certificate' ($dReuse.reuse -and $dReuse.reason -match 'held by Entra')
    $dRot = Get-DeployerCertReuseDecision -Rotate -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $true -KeyCredentials $kcLive -PemInfo $pemOk
    Assert 'reuse decision: -RotateCertificate always creates a new one and says so' ((-not $dRot.reuse) -and ($dRot.reason -match 'RotateCertificate'))
    Assert 'reuse decision: every "no" names its cause (no manifest cert, PEM missing, PEM of another cert, <= 7 days left, no application, not held by Entra)' (
        ((Get-DeployerCertReuseDecision -ManifestThumbprint '' -ManifestPemPath '' -AppFound $true -KeyCredentials $kcLive -PemInfo $pemOk).reason -match 'no certificate yet') -and
        ((Get-DeployerCertReuseDecision -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $true -KeyCredentials $kcLive -PemInfo $null).reason -match 'missing or unreadable') -and
        ((Get-DeployerCertReuseDecision -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $true -KeyCredentials $kcLive -PemInfo @{ Thumbprint = ('AB' * 20); NotAfterUtc = $naLocal; DaysLeft = 20.0 }).reason -match 'not the recorded') -and
        ((Get-DeployerCertReuseDecision -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $true -KeyCredentials $kcLive -PemInfo @{ Thumbprint = $thumbL; NotAfterUtc = $naLocal; DaysLeft = 3.0 }).reason -match 'days left') -and
        ((Get-DeployerCertReuseDecision -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $false -KeyCredentials @() -PemInfo $pemOk).reason -match 'does not exist in Entra') -and
        ((Get-DeployerCertReuseDecision -ManifestThumbprint $thumbL -ManifestPemPath 'C:\x\a.pem' -AppFound $true -KeyCredentials @(@{ customKeyIdentifier = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes(('AB' * 20))); type = 'AsymmetricX509Cert'; endDateTime = $naLocal.AddDays(9).ToString('o') }) -PemInfo $pemOk).reason -match 'does not hold'))
    $srcNdp = Get-Content (Join-Path $idRoot 'New-DeploymentPrincipal.ps1') -Raw
    Assert 'bootstrap: the certificate decision goes through Get-DeployerCertReuseDecision, a by-name application is re-read as ONE object (Graph returns customKeyIdentifier null on a collection read), and a new certificate is announced with its cause' (($srcNdp -match 'Get-DeployerCertReuseDecision') -and ($srcNdp -match 're-read the ONE object') -and ($srcNdp -match 'A NEW certificate is created because'))
    $cmds = (Get-DeployerRunCommands -Environment 'tdev' -ClientId $CID -Thumbprint $thumb -PemPath 'C:\Users\x\AppData\Local\cs22-demo\deployer\X.pem') -join "`n"
    Assert 'printed commands: env vars, az login, azd auth login, azd env set principal type; no key material' (($cmds -match "DEMO_AUTH_MODE = 'Spn'") -and ($cmds -match "DEMO_DEPLOYER_CLIENT_ID = '$CID'") -and ($cmds -match "DEMO_DEPLOYER_CERT_THUMBPRINT = '$thumb'") -and ($cmds -match 'az login --service-principal') -and ($cmds -match 'azd auth login --client-id') -and ($cmds -match 'AZURE_PRINCIPAL_TYPE ServicePrincipal') -and ($cmds -notmatch 'BEGIN|PRIVATE|clientsecret') -and ((Get-DeployerRunCommands -Environment 'tdev' -ClientId $CID -Thumbprint $thumb -PemPath 'C:\Users\John Doe\x.pem') -join "`n") -match '--certificate "C:\\Users\\John Doe\\x\.pem"')
    $man = Read-DeployerManifest -Environment 'tdev'
    $man.application = @{ objectId = 'o'; appId = $CID }; $man.certificate = @{ thumbprint = $thumb; pemPath = 'p' }
    Save-DeployerManifest -Environment 'tdev' -Manifest $man
    $back = Read-DeployerManifest -Environment 'tdev'
    Assert 'manifest round-trips under .azure/<env>/ with IDs, thumbprint and a path only' (($back.application.appId -eq $CID) -and (Get-DeployerManifestPath 'tdev').EndsWith('deployer-principal.manifest.json') -and ((Get-DeployerManifestPath 'tdev') -like "*$([IO.Path]::DirectorySeparatorChar).azure$([IO.Path]::DirectorySeparatorChar)tdev*"))
    $man.certificate.leak = "-----BEGIN PRIVATE KEY-----`nAAAA`n-----END PRIVATE KEY-----"
    Assert 'the manifest writer refuses key material' ((Throws { Save-DeployerManifest -Environment 'tdev' -Manifest $man }) -match 'key or secret')
    $gi = Get-Content (Join-Path $demoDir '.gitignore') -Raw
    Assert 'the manifest and the PEM are gitignored (.azure/, *.manifest.json, *.pem)' (($gi -match '(?m)^\.azure/') -and ($gi -match '(?m)^\*\.manifest\.json') -and ($gi -match '(?m)^\*\.pem'))
    $ep = Join-Path $tmp 'entra-objects.json'
    Set-Content $ep -Value (@{ entries = @(@{ kind = 'application'; id = 'a1'; displayName = 'x' }, @{ kind = 'servicePrincipal'; id = 's1'; displayName = 'x' }, @{ kind = 'user'; id = 'u1' }, @{ kind = 'application'; id = 'a1'; displayName = 'dup' }) } | ConvertTo-Json -Depth 5)
    $ad = @(Get-DeployerAdoptableObjects -ManifestPaths @($ep, (Join-Path $tmp 'missing.json')))
    Assert 'adoptable objects: applications and service principals once each, users excluded' (($ad.Count -eq 2) -and ($ad[0].collection -eq 'applications') -and ($ad[1].collection -eq 'servicePrincipals'))
    $hs = Hide-Secrets "x -----BEGIN PRIVATE KEY-----`nMIIEvQIBADANBg`n-----END PRIVATE KEY----- y"
    Assert 'Hide-Secrets redacts a PEM private key block' (($hs -match 'redacted-private-key') -and ($hs -notmatch 'MIIEv'))

    # ---- context guard in both modes (az mocked) ---------------------------------------------------------------------------
    $script:Acct = $null; $script:AcctAfterLogin = $null; $script:AzCalls = [System.Collections.Generic.List[string]]::new()
    function Invoke-Az {
        param([string[]]$ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin)
        $script:AzCalls.Add(($ArgList -join ' '))
        if ($ArgList[0] -eq 'account' -and $ArgList[1] -eq 'show') { if ($null -eq $script:Acct) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 1; Error = 'no login' } }; return $script:Acct }
        if ($ArgList[0] -eq 'login') { $script:Acct = $script:AcctAfterLogin; return '' }
        return $null
    }
    function New-Acct([string]$Type, [string]$Name) { return [pscustomobject]@{ id = $script:DemoConst.SubscriptionId; tenantId = $script:DemoConst.TenantId; user = @{ name = $Name; type = $Type } } }
    $pem2 = Join-Path $tmp 'ctx.pem'
    $c2 = New-DemoDeployerCertificate -Name 'tf-ctx' -PemPath $pem2 -ValidityDays 30 -KeyLength 2048 -SkipStore
    $env:DEMO_DEPLOYER_CLIENT_ID = $CID; $env:DEMO_DEPLOYER_CERT_THUMBPRINT = $c2.Thumbprint; $env:DEMO_DEPLOYER_CERT_PEM = $pem2
    $env:DEMO_AUTH_MODE = 'Spn'
    $script:Acct = New-Acct 'user' 'someone@x'; $script:AcctAfterLogin = New-Acct 'servicePrincipal' $CID
    $null = Connect-DemoContext 6>&1
    Assert 'Spn mode: a signed-in USER is replaced by a certificate login with the exact arguments' (@($script:AzCalls | Where-Object { $_ -eq ((Get-DemoAzLoginArgs -Settings (Get-DemoDeployerSettings)) -join ' ') }).Count -eq 1)
    $script:AzCalls.Clear()
    $null = Connect-DemoContext 6>&1
    Assert 'Spn mode: already signed in as the deployer -> no second login' (@($script:AzCalls | Where-Object { $_ -like 'login*' }).Count -eq 0)
    $script:Acct = New-Acct 'servicePrincipal' '99999999-0000-0000-0000-000000000000'; $script:AcctAfterLogin = New-Acct 'servicePrincipal' '99999999-0000-0000-0000-000000000000'
    Assert 'Spn mode: any OTHER service principal or managed identity is refused' ((Throws { Connect-DemoContext 6>&1 }) -match 'runs only as the deployer service principal')
    $script:Acct = New-Acct 'user' 'someone@x'
    Assert 'Spn mode -NoLogin: refuses without logging in' ((Throws { Connect-DemoContext -NoLogin }) -match 'not the deployer service principal')
    $env:DEMO_AUTH_MODE = 'Interactive'
    $script:Acct = New-Acct 'servicePrincipal' $CID
    $m = Throws { Connect-DemoContext 6>&1 }
    Assert 'Interactive mode: a service principal is still refused (plan D17) and the message names DEMO_AUTH_MODE=Spn' ($m -match 'interactive MFA operator' -and $m -match 'DEMO_AUTH_MODE=Spn')
    $script:Acct = New-Acct 'user' 'op@x'; $script:AzCalls.Clear()
    $a = Connect-DemoContext 6>&1
    Assert 'Interactive mode: an interactive user passes unchanged, no login call' (@($script:AzCalls | Where-Object { $_ -like 'login*' }).Count -eq 0)
    # Spn mode, no PEM
    $env:DEMO_AUTH_MODE = 'Spn'; $env:DEMO_DEPLOYER_CERT_PEM = (Join-Path $tmp 'gone.pem'); $script:Acct = $null
    Assert 'Spn mode without the PEM: a clear error, no az call that could prompt' ((Throws { Connect-DemoContext 6>&1 }) -match 'does not exist')
    $env:DEMO_DEPLOYER_CERT_PEM = $pem2

    # ---- Connect-DemoSpn, the REAL function with az and azd mocked (DEV-008: `$azd = Get-Command azd` used to overwrite the [switch]$Azd parameter) ------------
    $script:AzCalls.Clear(); $script:AzdCalls = [System.Collections.Generic.List[string]]::new(); $script:AzdExit = 0
    function azd { $script:AzdCalls.Add((@($args | ForEach-Object { $_ }) -join ' ')); $global:LASTEXITCODE = $script:AzdExit }   # a native azd receives the array flattened
    $env:DEMO_AUTH_MODE = 'Spn'; $script:Acct = $null
    $expAz = (Get-DemoAzLoginArgs -Settings (Get-DemoDeployerSettings)) -join ' '
    $expAzd = (Get-DemoAzdLoginArgs -Settings (Get-DemoDeployerSettings)) -join ' '
    $spnErr = Throws { Connect-DemoSpn -Azd 6>&1 }
    Assert 'Connect-DemoSpn -Azd (Spn login path) runs without error: the azd command variable no longer overwrites the -Azd switch' ($null -eq $spnErr) $spnErr
    Assert 'Connect-DemoSpn -Azd: the az certificate login happens with the exact arguments' (@($script:AzCalls | Where-Object { $_ -eq $expAz }).Count -eq 1)
    Assert 'Connect-DemoSpn -Azd: the subscription is selected after the az login' (@($script:AzCalls | Where-Object { $_ -eq "account set --subscription $($script:DemoConst.SubscriptionId)" }).Count -eq 1)
    Assert 'Connect-DemoSpn -Azd: the azd certificate login happens exactly once with the exact arguments' (($script:AzdCalls.Count -eq 1) -and ($script:AzdCalls[0] -eq $expAzd))
    $script:AzCalls.Clear(); $script:AzdCalls.Clear()
    $null = Connect-DemoSpn 6>&1
    Assert 'Connect-DemoSpn without -Azd: az login only, azd is not touched' ((@($script:AzCalls | Where-Object { $_ -eq $expAz }).Count -eq 1) -and ($script:AzdCalls.Count -eq 0))
    $script:AzdExit = 1; $script:AzdCalls.Clear()
    Assert 'Connect-DemoSpn -Azd: a failing azd login is reported (exit code named)' ((Throws { Connect-DemoSpn -Azd 6>&1 }) -match 'azd auth login as the deployer service principal failed \(exit 1\)')
    Remove-Item Function:\azd -ErrorAction SilentlyContinue
    $script:AzdExit = 0

    # ---- static: no function assigns a variable that equals one of its own parameters only by case (PowerShell variables are case-insensitive) ----------------------
    $shadow = foreach ($f in @(Get-ChildItem (Split-Path -Parent $idRoot) -Recurse -File -Include *.ps1 | Where-Object { $_.FullName -match '[\\/](identity|entra|skeleton)[\\/]' -and $_.FullName -notmatch '[\\/](out|tests)[\\/]' })) {
        $ast = [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$null, [ref]$null)
        foreach ($sb in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.ScriptBlockAst] }, $true)) {
            $pnames = @(if ($sb.ParamBlock) { $sb.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath } })
            if ($sb.Parent -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $sb.Parent.Parameters) { $pnames += @($sb.Parent.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath }) }
            if ($pnames.Count -eq 0) { continue }
            foreach ($a in $sb.FindAll({ param($n) ($n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left -is [System.Management.Automation.Language.VariableExpressionAst]) -or $n -is [System.Management.Automation.Language.ForEachStatementAst] }, $true)) {
                $nm = if ($a -is [System.Management.Automation.Language.ForEachStatementAst]) { $a.Variable.VariablePath.UserPath } else { $a.Left.VariablePath.UserPath }
                if ($pnames | Where-Object { $_ -ieq $nm -and $_ -cne $nm }) { "$($f.Name):$($a.Extent.StartLineNumber) `$$nm" }
            }
        }
    }
    Assert 'static: no variable shadows a parameter that differs only by case (identity, entra and skeleton trees)' (-not $shadow) ($shadow -join '; ')
    Assert 'static: no assignment to the automatic variable $profile (identity, entra and skeleton trees)' (-not (Get-ChildItem (Split-Path -Parent $idRoot) -Recurse -File -Include *.ps1 | Where-Object { $_.FullName -match '[\\/](identity|entra|skeleton)[\\/]' -and $_.FullName -notmatch '[\\/](out|tests)[\\/]' } | Select-String -Pattern '^\s*\$profile\s*=' -CaseSensitive:$false))
    # ---- relogin never prompts in Spn mode ----------------------------------------------------------------------------
    $script:Relogin = 0
    function Connect-DemoSpn { param([switch]$Azd) $script:Relogin++ }
    Invoke-DemoRelogin
    Assert 'Spn mode: a token that needs renewing triggers the certificate login, not an interactive one' ($script:Relogin -eq 1)

    # ---- the deployer identity from its own token ----------------------------------------------------------------------
    function Get-AzToken { param([string]$Resource, [switch]$Fresh) return (New-FakeJwt @{ oid = $SPOID; appid = $CID }) }
    $script:DemoOperatorCache = $null
    $op = Get-DemoOperator
    Assert 'Spn mode: operator = servicePrincipal, object ID from the oid claim, no Graph call' (($op.principalType -eq 'ServicePrincipal') -and ($op.oid -eq $SPOID) -and ($op.appId -eq $CID) -and ($op.upn -eq "spn:$CID"))
    $script:DemoOperatorCache = $null
    function Get-AzToken { param([string]$Resource, [switch]$Fresh) return (New-FakeJwt @{ oid = $SPOID; appid = '00000000-0000-0000-0000-00000000dead' }) }
    Assert 'Spn mode: a token of a different application is refused' ((Throws { Get-DemoOperator }) -match 'is not the deployer')
    $env:DEMO_AUTH_MODE = 'Interactive'; $script:DemoOperatorCache = $null
    function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail, $Headers) return [pscustomobject]@{ id = 'user-oid'; userPrincipalName = 'op@x'; displayName = 'Op' } }
    $op = Get-DemoOperator
    Assert 'Interactive mode: operator = User through /me (as before) and carries principalType' (($op.principalType -eq 'User') -and ($op.oid -eq 'user-oid') -and ($op.upn -eq 'op@x'))

    # ---- AZURE_PRINCIPAL_* sync ----------------------------------------------------------------------------------------
    $spnP = @{ oid = $SPOID; principalType = 'ServicePrincipal' }; $usrP = @{ oid = 'user-oid'; principalType = 'User' }
    $env:DEMO_AUTH_MODE = 'Spn'; $env:AZURE_PRINCIPAL_ID = 'user-oid'; $env:AZURE_PRINCIPAL_TYPE = 'User'
    $r = Sync-DemoPrincipalEnv -Principal $spnP 6>&1
    Assert 'Spn mode overrides a stale operator ID and type (process)' (($env:AZURE_PRINCIPAL_ID -eq $SPOID) -and ($env:AZURE_PRINCIPAL_TYPE -eq 'ServicePrincipal'))
    $script:Set = @{}
    function Set-AzdEnvValue { param([string]$Name, [string]$Value, [string]$Environment) $script:Set[$Name] = $Value }
    $env:AZURE_PRINCIPAL_ID = ''; $env:AZURE_PRINCIPAL_TYPE = ''
    $null = Sync-DemoPrincipalEnv -Principal $spnP -Environment 'tdev' -Persist 6>&1
    Assert '-Persist writes both values to the azd environment' (($script:Set['AZURE_PRINCIPAL_ID'] -eq $SPOID) -and ($script:Set['AZURE_PRINCIPAL_TYPE'] -eq 'ServicePrincipal'))
    $env:DEMO_AUTH_MODE = 'Interactive'; $env:AZURE_PRINCIPAL_ID = ''; $env:AZURE_PRINCIPAL_TYPE = ''
    $null = Sync-DemoPrincipalEnv -Principal $usrP 6>&1
    Assert 'Interactive mode fills blanks: user ID and type User' (($env:AZURE_PRINCIPAL_ID -eq 'user-oid') -and ($env:AZURE_PRINCIPAL_TYPE -eq 'User'))
    $env:AZURE_PRINCIPAL_ID = 'azd-set-id'; $env:AZURE_PRINCIPAL_TYPE = 'ServicePrincipal'
    $null = Sync-DemoPrincipalEnv -Principal $usrP 6>&1
    Assert 'Interactive mode keeps an ID azd set but resets a stale ServicePrincipal type' (($env:AZURE_PRINCIPAL_ID -eq 'azd-set-id') -and ($env:AZURE_PRINCIPAL_TYPE -eq 'User'))
    $n = Sync-DemoPrincipalEnv -Principal $usrP 6>&1
    Assert 'no change -> changed = false' (-not $n.changed)

    # ---- self-ownership ------------------------------------------------------------------------------------------------
    $script:GraphCalls = [System.Collections.Generic.List[string]]::new(); $script:OwnerPost = 'ok'; $script:Owners = @()
    function Get-DemoOperator { return @{ oid = $SPOID; principalType = 'ServicePrincipal'; upn = "spn:$CID"; appId = $CID } }
    function Invoke-Graph {
        param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
        $script:GraphCalls.Add("$Method $Path")
        if ($Method -eq 'GET') { return [pscustomobject]@{ value = @($script:Owners | ForEach-Object { [pscustomobject]@{ id = $_ } }) } }
        if ($script:OwnerPost -eq 'ok') { return $null }
        return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' }
    }
    $env:DEMO_AUTH_MODE = 'Interactive'; $script:GraphCalls.Clear()
    Assert 'Interactive mode: self-ownership is a no-op (no Graph call)' ((Confirm-DemoSelfOwnership -Collection applications -ObjectId 'a1') -and $script:GraphCalls.Count -eq 0)
    $env:DEMO_AUTH_MODE = 'Spn'; $script:Owners = @($SPOID); $script:GraphCalls.Clear()
    Assert 'Spn mode: already an owner -> one read, no write' ((Confirm-DemoSelfOwnership -Collection applications -ObjectId 'a1') -and $script:GraphCalls.Count -eq 1)
    $script:Owners = @(); $script:GraphCalls.Clear()
    Assert 'Spn mode: not an owner -> adds itself through owners/$ref' ((Confirm-DemoSelfOwnership -Collection servicePrincipals -ObjectId 's1') -and ($script:GraphCalls -contains 'POST /servicePrincipals/s1/owners/$ref'))
    $script:OwnerPost = 'denied'
    $w = $null; $okOwn = Confirm-DemoSelfOwnership -Collection applications -ObjectId 'a1' 6>&1 | Out-String
    Assert 'Spn mode: cannot become an owner -> a warning that names the fix (-AdoptExistingObjects)' ($okOwn -match 'AdoptExistingObjects')

    # ---- hook init in both modes, agent config -------------------------------------------------------------------------
    function Import-AzdEnvironment { param([string]$Environment) }
    function Connect-DemoContext { param([switch]$NoLogin) return [pscustomobject]@{ id = $script:DemoConst.SubscriptionId; tenantId = $script:DemoConst.TenantId } }
    $env:AZURE_ENV_NAME = 'tdev'
    $ctx = Initialize-Hook -Hook 'preprovision' -Environment 'tdev' 6>&1 | Where-Object { $_ -is [hashtable] } | Select-Object -Last 1
    Assert 'Initialize-Hook in Spn mode: the operator is the deployer service principal' (($ctx.Operator.principalType -eq 'ServicePrincipal') -and ($ctx.Operator.oid -eq $SPOID))
    $cfg = New-AgentDeployConfig -Values @{ ResourceGroup = 'rg'; FoundryAccountName = 'a'; Projects = @{}; ApimName = ''; ApimGatewayUrl = ''; ApimMcpEndpoints = @{} } -OperatorObjectId $ctx.Operator.oid -ToolsServicePrincipalId 't' -AppInsightsResourceId ''
    Assert 'agent deploy config carries the service principal object ID as operatorObjectId (Foundry User check by role ID)' ($cfg.operatorObjectId -eq $SPOID)
    Assert 'preprovision persists the principal values (static)' ((Get-Content (Join-Path $scriptsRoot 'hooks/preprovision.ps1') -Raw) -match 'Sync-DemoPrincipalEnv -Principal \$h\.Operator -Environment \$envName -Persist')
    Assert 'the skeleton what-if no longer hard-codes principalType User' ((Get-Content (Join-Path $scriptsRoot 'skeleton/lib/SkeletonProvision.ps1') -Raw) -notmatch "AZURE_PRINCIPAL_TYPE = 'User'")
}
finally {
    foreach ($k in $envKeys) { [Environment]::SetEnvironmentVariable($k, $savedEnv[$k]) }
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
Write-Host ''
Write-Host "Test-Identity: $pass passed, $fail failed" -ForegroundColor $(if ($fail -eq 0) { 'Green' } else { 'Red' })
if ($fail -gt 0) { exit 1 }




