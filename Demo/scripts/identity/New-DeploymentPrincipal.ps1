#requires -Version 7.0
<#
.SYNOPSIS
    ONE-TIME bootstrap, run by the user (Global Administrator, MFA once): creates the certificate service principal `tf-demo-deployer-<env>` that runs the demo's Azure AND Entra automation without MFA prompts.
.DESCRIPTION
    Why it exists: the inherited Azure Policies `sys.mfa-write` / `sys.mfa-delete` require MFA for USER resource writes and deletes only; service principals are unaffected. One service principal does
    everything, with these mitigations:
      * CERTIFICATE credential only (RSA, key length >= 2048, default 3072): no client secret is ever created; only the PUBLIC key is uploaded to Entra;
      * short life: -ValidityDays (default 30);
      * the private key lives in an owner-only PEM under %LOCALAPPDATA%\cs22-demo\deployer (outside the repository) because az and azd need a PEM file, plus a NON-EXPORTABLE copy in
        Cert:\CurrentUser\My (see Demo/scripts/identity/DemoAuth.ps1 for why the store copy alone cannot drive az/azd);
      * least Graph application permissions that actually work (Get-DemoDeployerGraphRoles): Application.ReadWrite.OwnedBy, Application.Read.All, AppRoleAssignment.ReadWrite.All, User.ReadWrite.All,
        User.DeleteRestore.All, and (ADR-007 amendment 2: persona Temporary Access Pass) UserAuthenticationMethod.ReadWrite.All, Policy.ReadWrite.AuthenticationMethod and
        Group.ReadWrite.All (the persona group that scopes the TAP policy); -EnablePasswordReset adds User-PasswordProfile.ReadWrite.All AND the User Administrator directory role;
        -ExtraGraphRoles adds named ones. RE-RUNNING on an existing principal ADDS the permissions it does not hold yet (an app role assignment by the signed-in Global Administrator IS the admin consent) and removes none;
      * Owner at subscription scope (AZURE_SUBSCRIPTION_ID: main.bicep is subscription-scoped and creates the resource group, custom roles and role assignments);
      * Remove-DeploymentPrincipal.ps1 deletes all of it at the end.
    Steps (each idempotent; every object ID is written to the gitignored manifest `.azure/<env>/deployer-principal.manifest.json` as soon as it exists):
      1. context guard (sandbox tenant and subscription; this script ALWAYS runs as the interactive user)   2. resolve the Graph permission IDs by NAME from the tenant's Graph service principal
      3. certificate (new, or reuse the local one that Entra already holds and that is valid >= 7 more days; -RotateCertificate forces a new one)   4. application + service principal (tag cs22-demo-deployer:<env>)
      5. Owner on the subscription   6. Graph application permissions + admin consent   7. optional: User Administrator role, -AdoptExistingObjects (ownership of earlier operator-created demo apps)
      8. verification in an ISOLATED az profile (certificate login, Graph `roles` claim, one read per area), unless -SkipVerify   9. the exact commands to run next.
    No Azure or Entra change happens before the plan is printed; -PlanOnly stops there. The plan lists the Graph permissions this run ADDS (a read-only comparison with the existing principal). The script never prints a key or token.
.PARAMETER EnvironmentName
    The azd environment name (2 to 15 characters: lower-case letters, digits, hyphen). The identity is `tf-demo-deployer-<env>`.
.PARAMETER ValidityDays
    Certificate life in days (1 to 180, default 30). Re-run with -RotateCertificate before it expires.
.EXAMPLE
    pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly
    pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -AdoptExistingObjects
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [ValidateRange(1, 180)][int]$ValidityDays = 30,
    [ValidateSet(2048, 3072, 4096)][int]$KeyLength = 3072,
    [switch]$RotateCertificate,
    [switch]$EnablePasswordReset,
    [string[]]$ExtraGraphRoles = @(),
    [switch]$AdoptExistingObjects,
    [switch]$SkipVerify,
    [int]$VerifyTimeoutMinutes = 6,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../entra/lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/DeployerPrincipal.ps1')

function Wait-GraphObject {
    param([scriptblock]$Get, [string]$What, [int]$TimeoutSeconds = 90)
    $v = Wait-Until -What $What -TimeoutSeconds $TimeoutSeconds -IntervalSeconds 5 -Condition $Get
    if (-not $v) { throw "Timed out waiting for $What." }
    return $v
}

function Invoke-DeployerVerification {
    <# Certificate login in a THROW-AWAY az profile (AZURE_CONFIG_DIR), so the administrator's own az session is untouched. Retries while Graph consent propagates. #>
    param([Parameter(Mandatory)][hashtable]$Settings, [Parameter(Mandatory)][string[]]$RequiredRoles, [int]$TimeoutMinutes = 6)
    $prev = $env:AZURE_CONFIG_DIR
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-verify-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
    $deadline = (Get-Date).AddMinutes($TimeoutMinutes)
    $result = @{ login = $false; missingRoles = @($RequiredRoles); graphReads = @{} ; arm = $false }
    try {
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        $env:AZURE_CONFIG_DIR = $tmp
        $script:TokenCache.Clear()
        do {
            $r = Invoke-Az -ArgList (Get-DemoAzLoginArgs -Settings $Settings) -AllowFail -NoRelogin -Text
            if (-not (Test-AzFailed $r)) {
                $result.login = $true
                $tok = Invoke-Az -ArgList @('account', 'get-access-token', '--resource', 'https://graph.microsoft.com', '--query', 'accessToken', '--output', 'tsv') -AllowFail -Text -NoRelogin
                if (-not (Test-AzFailed $tok)) {
                    $result.missingRoles = @(Get-GraphRolesMissing -Token $tok -Required $RequiredRoles)
                    if ($result.missingRoles.Count -eq 0) {
                        foreach ($probe in @(@('applications', '/applications?$top=1&$select=id'), @('users', '/users?$top=1&$select=id'), @('servicePrincipals', '/servicePrincipals?$top=1&$select=id'))) {
                            $g = Invoke-BearerRest -Method GET -Url "https://graph.microsoft.com/v1.0$($probe[1])" -Token $tok
                            $result.graphReads[$probe[0]] = $g.status
                        }
                        $tok = $null
                        break
                    }
                }
                $tok = $null
            }
            if ((Get-Date) -lt $deadline) { Write-Step "Waiting for the Graph consent to propagate (missing in the token: $($result.missingRoles -join ', ')) ..."; Start-Sleep -Seconds 20 }
        } while ((Get-Date) -lt $deadline)
        if ($result.login) {
            $armTok = Invoke-Az -ArgList @('account', 'get-access-token', '--resource', 'https://management.azure.com', '--query', 'accessToken', '--output', 'tsv') -AllowFail -Text -NoRelogin
            if (-not (Test-AzFailed $armTok)) {
                $g = Invoke-BearerRest -Method GET -Url "https://management.azure.com/subscriptions/$($script:DemoConst.SubscriptionId)/resourcegroups?api-version=2021-04-01" -Token $armTok
                $result.arm = ($g.status -eq 200); $armTok = $null
            }
        }
    }
    finally {
        $env:AZURE_CONFIG_DIR = $prev
        if ($null -eq $prev) { Remove-Item Env:AZURE_CONFIG_DIR -ErrorAction SilentlyContinue }
        $script:TokenCache.Clear(); $script:DemoOperatorCache = $null
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }
    return $result
}

# ---------------------------------------------------------------------------------------------------------------
$null = Assert-EnvironmentName $EnvironmentName
$prevMode = $env:DEMO_AUTH_MODE
$env:DEMO_AUTH_MODE = 'Interactive'   # the bootstrap is the interactive administrator by definition, whatever the shell says
try {
    $acct = Connect-DemoContext
    $me = Get-DemoOperator
    $appName = Get-DeployerAppName $EnvironmentName; $marker = Get-DeployerMarker $EnvironmentName
    $roles = @(Get-DemoDeployerGraphRoles -IncludePasswordReset:$EnablePasswordReset -Extra $ExtraGraphRoles)
    $roleNames = @($roles | ForEach-Object { $_.name })
    $pemDefault = Get-DemoDeployerPemPath -Thumbprint ('0' * 40)   # directory only
    $subScope = "/subscriptions/$($script:DemoConst.SubscriptionId)"

    Write-HookPlan -Hook 'New-DeploymentPrincipal' -Reads @("tenant $($acct.tenantId), subscription $($acct.id), signed in as $($me.upn) (must be a Global Administrator, or Privileged Role Administrator plus Application Administrator)", 'the tenant Microsoft Graph service principal (permission IDs by name)') -Items @(
        "create or reuse application $appName (tag $marker) and its service principal; manifest .azure/$EnvironmentName/deployer-principal.manifest.json",
        "generate a self-signed RSA-$KeyLength certificate valid $ValidityDays days: PEM (key + certificate, owner-only ACL) in $(Split-Path $pemDefault -Parent), NON-EXPORTABLE copy in Cert:\CurrentUser\My; upload the PUBLIC key only",
        "grant the service principal Owner on $subScope (principalType ServicePrincipal)",
        "grant and admin-consent Microsoft Graph application permissions: $($roleNames -join ', ')",
        $(if ($EnablePasswordReset) { 'assign the User Administrator directory role (needed for app-only password reset)' } else { 'no directory role (password reset stays an interactive-only step; add -EnablePasswordReset to change that)' }),
        $(if ($AdoptExistingObjects) { 'add the service principal as owner of the apps and service principals recorded in .azure/*/entra-objects.json' } else { 'no ownership adoption (add -AdoptExistingObjects if demo apps were created earlier by an operator)' }),
        $(if ($SkipVerify) { 'skip the verification login' } else { 'verify by a certificate login in an isolated az profile (Graph roles claim, three Graph reads, one ARM read)' })
    )
    # Read-only: what does a (re-)run ADD to the permissions the principal holds now? (shown in -PlanOnly and in a real run, before anything changes)
    $planManifest = Read-DeployerManifest -Environment $EnvironmentName
    $planSpId = [string](Get-Prop $planManifest.servicePrincipal 'objectId' '')
    $planGraphSp = Invoke-Graph -Method GET -Path "/servicePrincipals(appId='$($script:DemoGraphAppId)')?`$select=id,appRoles"
    $grantedIds = @(); $principalKnown = $false
    if ($planSpId) {
        $ph = [uri]::EscapeDataString("resourceId eq $($planGraphSp.id)")
        $pg = Invoke-Graph -Method GET -Path "/servicePrincipals/$planSpId/appRoleAssignments?`$filter=$ph&`$select=id,appRoleId" -AllowFail
        if (-not (Test-AzFailed $pg)) { $grantedIds = @(@($pg.value) | ForEach-Object { [string]$_.appRoleId }); $principalKnown = $true }
        elseif ($pg.ExitCode -ne 404) { Write-Warn "Could not read the current Graph permissions of the principal $planSpId ($($pg.Error)); the list below assumes none are held." }
    }
    $delta = Get-DeployerPermissionDelta -GraphAppRoles @($planGraphSp.appRoles) -Names $roleNames -GrantedAppRoleIds $grantedIds
    Write-Host ''
    if ($principalKnown) {
        Write-Host "  Graph application permissions the principal holds already ($($delta.present.Count)): $(if ($delta.present.Count) { $delta.present -join ', ' } else { 'none' })" -ForegroundColor Gray
        if ($delta.missing.Count) {
            Write-Host "  THIS RUN ADDS ($($delta.missing.Count)) and admin-consents them (the app role assignment by you, the Global Administrator, is the consent):" -ForegroundColor Yellow
            foreach ($n in $delta.missing) { Write-Host ("    + {0}: {1}" -f $n, (@($roles | Where-Object { $_.name -eq $n })[0].why)) -ForegroundColor Yellow }
        }
        else { Write-Host '  This run adds no Graph permission (all are held already).' -ForegroundColor Green }
    }
    else {
        Write-Host "  The principal does not exist yet: this run grants all $($delta.missing.Count) permissions listed above." -ForegroundColor Yellow
    }
    Write-Host ''
    if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }

    $manifest = Read-DeployerManifest -Environment $EnvironmentName

    # 2. Graph permission IDs by NAME (read-only)
    $graphSp = Invoke-Graph -Method GET -Path "/servicePrincipals(appId='$($script:DemoGraphAppId)')?`$select=id,appRoles"
    $roleIds = Resolve-GraphAppRoleIds -GraphAppRoles @($graphSp.appRoles) -Names $roleNames

    # 3./4. application: by recorded ID, else by name (the marker decides ownership; a foreign object of the same name aborts)
    $app = $null
    $recorded = [string](Get-Prop $manifest.application 'objectId' '')
    $sel = '$select=id,appId,displayName,tags,keyCredentials'
    if ($recorded) { $a = Invoke-Graph -Method GET -Path "/applications/${recorded}?$sel" -AllowFail; if (-not (Test-AzFailed $a)) { $app = $a } elseif ($a.ExitCode -ne 404) { throw "Reading application $recorded failed: $($a.Error)" } }
    if (-not $app) {
        $f = [uri]::EscapeDataString("displayName eq '$appName'")
        $hit = @((Invoke-Graph -Method GET -Path "/applications?`$filter=$f&$sel").value) | Select-Object -First 1
        if ($hit) {
            if (@(Get-Prop $hit 'tags' @()) -notcontains $marker) { throw "ABORT: an application named '$appName' already exists and does not carry the marker $marker. This script never touches objects it did not create." }
            $app = $hit
            # a collection read returns customKeyIdentifier as null (Graph): re-read the ONE object so the certificate can be recognised
            $one = Invoke-Graph -Method GET -Path "/applications/$($hit.id)?$sel" -AllowFail
            if (-not (Test-AzFailed $one)) { $app = $one }
        }
    }

    # certificate: new unless the local one is still what Entra holds and has >= 7 days left
    $cert = $null
    $thumb = [string](Get-Prop $manifest.certificate 'thumbprint' '')
    $pem = [string](Get-Prop $manifest.certificate 'pemPath' '')
    $oldThumb = $thumb; $oldPem = $pem   # kept to retire the previous certificate once Entra holds the new one
    $pemInfo = $null
    if ($pem -and (Test-Path -LiteralPath $pem)) { try { $pemInfo = Get-DemoDeployerCertInfo -PemPath $pem } catch { Write-Verbose "PEM not usable: $($_.Exception.Message)" } }
    $decision = Get-DeployerCertReuseDecision -Rotate:$RotateCertificate -ManifestThumbprint $thumb -ManifestPemPath $pem -AppFound ([bool]$app) -KeyCredentials @(Get-Prop $app 'keyCredentials' @()) -PemInfo $pemInfo
    $reuse = $decision.reuse
    if ($reuse) { Write-Step "Reusing the certificate $($thumb.Substring(0, 8))... ($($decision.reason))" }
    else {
        Write-Warn "A NEW certificate is created because $($decision.reason) Its public key REPLACES the application's key credentials: the previous thumbprint$(if ($thumb) { " $($thumb.Substring(0, 8))..." }) stops working and its PEM is deleted."
        $tmpThumbPath = Join-Path (Get-DemoDeployerDir) ("pending-{0}.pem" -f [guid]::NewGuid().ToString('N').Substring(0, 8))
        $cert = New-DemoDeployerCertificate -Name $appName -PemPath $tmpThumbPath -ValidityDays $ValidityDays -KeyLength $KeyLength
        $final = Get-DemoDeployerPemPath -Thumbprint $cert.Thumbprint
        if ($final -ne $tmpThumbPath) { Move-Item -LiteralPath $tmpThumbPath -Destination $final -Force; $cert.PemPath = $final }   # the file keeps its owner-only ACL when moved within the profile
        Write-Step "Certificate $($cert.Thumbprint.Substring(0, 8))... created (RSA-$($cert.KeyLength), until $($cert.NotAfter.ToString('u')); non-exportable store copy: $($cert.StoreImported)). PEM: $($cert.PemPath)"
        $thumb = $cert.Thumbprint; $pem = $cert.PemPath
        $manifest.certificate = @{ thumbprint = $thumb; pemPath = $pem; notAfterUtc = $cert.NotAfter.ToString('o'); keyLength = $cert.KeyLength; storeImported = $cert.StoreImported; createdUtc = (Get-UtcStamp) }
        Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest
    }

    $keyName = "$appName $([DateTimeOffset]::UtcNow.ToString('yyyyMMdd'))"
    if (-not $app) {
        $body = Get-DeployerAppBody -Environment $EnvironmentName -RoleIds $roleIds -PublicCertBase64 $cert.PublicCertBase64 -KeyDisplayName $keyName
        $app = Invoke-Graph -Method POST -Path '/applications' -Body $body
        Write-Step "Created application $appName ($($app.appId))."
    }
    else {
        $patch = Get-DeployerAppBody -Environment $EnvironmentName -RoleIds $roleIds -PublicCertBase64 $(if ($cert) { $cert.PublicCertBase64 } else { '' }) -KeyDisplayName $keyName
        $patch.Remove('displayName'); $patch.Remove('signInAudience')
        if (-not $cert) { $patch.Remove('keyCredentials') }   # unchanged certificate: do not rewrite the credential
        $null = Invoke-Graph -Method PATCH -Path "/applications/$($app.id)" -Body $patch
        Write-Step "Updated application $appName ($($app.appId))$(if ($cert) { ': certificate replaced (the old one is gone from Entra)' })."
    }
    if ($cert -and $oldThumb -and $oldThumb -ne $cert.Thumbprint) {   # rotation: the old certificate is gone from Entra (keyCredentials were replaced); retire its local copies too
        $old = Remove-DemoDeployerCertificate -Thumbprint $oldThumb -PemPath $(if ($oldPem -ne $cert.PemPath) { $oldPem } else { '' })   # never the file that now holds the NEW key (DEMO_DEPLOYER_CERT_PEM override)
        Write-Step "Previous certificate $($oldThumb.Substring(0, 8))... retired (store removed: $($old.storeRemoved), PEM removed: $($old.pemRemoved))." 
    }
    $manifest.application = @{ objectId = [string]$app.id; appId = [string]$app.appId; displayName = $appName; marker = $marker }
    Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest

    # service principal (replication of a new app can take seconds)
    $f = [uri]::EscapeDataString("appId eq '$($app.appId)'")
    $sp = @((Invoke-Graph -Method GET -Path "/servicePrincipals?`$filter=$f&`$select=id,appId,tags").value) | Select-Object -First 1
    if (-not $sp) {
        $sp = Wait-GraphObject -What "service principal of $appName" -Get {
            $r = Invoke-Graph -Method POST -Path '/servicePrincipals' -Body @{ appId = $app.appId; tags = @($marker) } -AllowFail
            if (Test-AzFailed $r) { return $null }
            return $r
        }
        Write-Step "Created service principal $($sp.id)."
    }
    $manifest.servicePrincipal = @{ objectId = [string]$sp.id; appId = [string]$app.appId }
    Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest

    # 5. Owner on the subscription (deterministic assignment name: idempotent)
    $ownerDef = Resolve-RoleDefinitionId -RoleId $script:AzureSubscriptionOwnerRoleId
    $assignName = New-DeterministicGuid -Name "$subScope|$($sp.id)|$ownerDef"
    $null = Grant-DemoAzureRole -PrincipalId $sp.id -RoleId $script:AzureSubscriptionOwnerRoleId -Scope $subScope -PrincipalType 'ServicePrincipal'
    $manifest.azureRoleAssignments = @(@{ id = "$subScope/providers/Microsoft.Authorization/roleAssignments/$assignName"; scope = $subScope; role = 'Owner'; roleDefinitionId = $ownerDef })
    Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest
    Write-Step "Owner on $subScope granted to $($sp.id)."

    # 6. Graph application permissions + admin consent
    $hf = [uri]::EscapeDataString("resourceId eq $($graphSp.id)")
    $have = @((Invoke-Graph -Method GET -Path "/servicePrincipals/$($sp.id)/appRoleAssignments?`$filter=$hf&`$select=id,appRoleId").value)
    $granted = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($n in $roleIds.Keys) {
        $hit = $have | Where-Object { [string]$_.appRoleId -eq $roleIds[$n] } | Select-Object -First 1
        if ($hit) { $granted.Add(@{ id = [string]$hit.id; role = $n; appRoleId = $roleIds[$n] }); continue }
        $a = Invoke-Graph -Method POST -Path "/servicePrincipals/$($sp.id)/appRoleAssignments" -Body @{ principalId = $sp.id; resourceId = $graphSp.id; appRoleId = $roleIds[$n] }
        $granted.Add(@{ id = [string]$a.id; role = $n; appRoleId = $roleIds[$n] })
        Write-Step "Graph application permission $n granted and admin-consented."
    }
    $manifest.graphAppRoleAssignments = @($granted)
    Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest

    # 7a. User Administrator directory role (only for -EnablePasswordReset)
    if ($EnablePasswordReset) {
        $f = [uri]::EscapeDataString("principalId eq '$($sp.id)' and roleDefinitionId eq '$($script:UserAdministratorTemplateId)'")
        $ra = @((Invoke-Graph -Method GET -Path "/roleManagement/directory/roleAssignments?`$filter=$f").value) | Select-Object -First 1
        if (-not $ra) { $ra = Invoke-Graph -Method POST -Path '/roleManagement/directory/roleAssignments' -Body @{ principalId = $sp.id; roleDefinitionId = $script:UserAdministratorTemplateId; directoryScopeId = '/' } }
        $manifest.directoryRoleAssignments = @(@{ id = [string]$ra.id; role = 'User Administrator'; roleDefinitionId = $script:UserAdministratorTemplateId })
        Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest
        Write-Step 'User Administrator directory role assigned.'
    }

    # 7b. ownership of demo objects an operator created earlier
    if ($AdoptExistingObjects) {
        $paths = @(Get-ChildItem -Path (Join-Path (Get-DemoRoot) '.azure') -Filter 'entra-objects.json' -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
        $adopted = [System.Collections.Generic.List[hashtable]]::new()
        foreach ($o in @(Get-DeployerAdoptableObjects -ManifestPaths $paths)) {
            $r = Invoke-Graph -Method POST -Path "/$($o.collection)/$($o.id)/owners/`$ref" -Body @{ '@odata.id' = "https://graph.microsoft.com/v1.0/directoryObjects/$($sp.id)" } -AllowFail
            if (-not (Test-AzFailed $r) -or $r.Error -match '(?i)already exist') { $adopted.Add(@{ collection = $o.collection; id = $o.id; displayName = $o.displayName }) }
            elseif ($r.ExitCode -eq 404) { Write-Verbose "$($o.collection)/$($o.id) no longer exists." }
            else { Write-Warn "Could not add the deployer as owner of $($o.collection)/$($o.id) ($($o.displayName)): $($r.Error)" }
        }
        $manifest.ownershipsAdopted = @($adopted)
        Save-DeployerManifest -Environment $EnvironmentName -Manifest $manifest
        Write-Step "Deployer is owner of $($adopted.Count) existing demo object(s)."
    }

    # 8. verification
    $settings = @{ ClientId = ([string]$app.appId).ToLowerInvariant(); Thumbprint = $thumb; TenantId = $script:DemoConst.TenantId; PemPath = $pem }
    if (-not $SkipVerify) {
        Write-Step 'Verifying the certificate login in an isolated az profile (Owner and consent can take a few minutes to propagate) ...'
        $v = Invoke-DeployerVerification -Settings $settings -RequiredRoles $roleNames -TimeoutMinutes $VerifyTimeoutMinutes
        $ok = $v.login -and $v.missingRoles.Count -eq 0 -and (@($v.graphReads.Values | Where-Object { $_ -ne 200 }).Count -eq 0) -and $v.arm
        Write-Host ("  certificate login: {0}; Graph permissions missing from the token: {1}; Graph reads: {2}; ARM read: {3}" -f $v.login, $(if ($v.missingRoles.Count) { $v.missingRoles -join ', ' } else { 'none' }), (($v.graphReads.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ' '), $v.arm) -ForegroundColor $(if ($ok) { 'Green' } else { 'Yellow' })
        if (-not $ok) { Write-Warn 'Verification incomplete: wait a few minutes and re-run this script (it is idempotent), or check the failing item above.' }
    }

    # 9. next steps
    Write-Host ''
    Write-Host "== Deployment principal ready: $appName ==" -ForegroundColor White
    Write-Host "  client ID  $($settings.ClientId)`n  thumbprint $thumb (expires $($manifest.certificate.notAfterUtc))`n  PEM        $pem (owner-only; never copy it into the repository)`n  manifest   $(Get-DeployerManifestPath $EnvironmentName)"
    Write-Host ''
    foreach ($l in (Get-DeployerRunCommands -Environment $EnvironmentName -ClientId $settings.ClientId -Thumbprint $thumb -PemPath $pem)) { Write-Host $l }
    Write-Host ''
    Write-Host "  At the very end: pwsh -File Demo/scripts/identity/Remove-DeploymentPrincipal.ps1 -EnvironmentName $EnvironmentName" -ForegroundColor Gray
    return @{ clientId = $settings.ClientId; objectId = [string]$sp.id; thumbprint = $thumb; pemPath = $pem }
}
finally {
    [Environment]::SetEnvironmentVariable('DEMO_AUTH_MODE', $prevMode)   # not Remove-Item: -WhatIf must not leave the forced mode behind
}
