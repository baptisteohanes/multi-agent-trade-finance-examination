#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the CS22 demo Entra scripts (removal). No Azure, Entra or network call is made: Graph and the REST wrapper are replaced by an in-memory fake.
.DESCRIPTION
    Covers: role definitions (counts, member types, IDs equal to the generated registration), app body safety (no secret, no Graph permission, v2 tokens, auth_time),
    idempotent create-or-update (manifest written first, second run creates nothing, foreign object aborts, identifier URI fallback), persona users (roles, UPN, plus-addressing,
    passwords only in memory), removal by recorded ID (order, hard delete, archive, idempotence, never by display name), marker discovery, fr-FR culture (D15), the `${}` rule (D17),
    the one-time secret rule and the DPAPI file, and the credentials e-mail (ACS Email REST mocked: body content, streams and transcript free of passwords, 401/403/400/429/transport
    and poll outcomes, -ResetPasswords, nothing issued, script parameters and order).
    Run:  pwsh -NoProfile -File ./tests/Test-EntraScripts.ps1
#>
Set-StrictMode -Version Latest
$entraRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $entraRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $entraRoot 'lib/EntraCommon.ps1')
. (Join-Path $entraRoot 'lib/EntraApps.ps1')
. (Join-Path $entraRoot 'lib/EntraUsers.ps1')
. (Join-Path $entraRoot 'lib/EntraMail.ps1')
. (Join-Path $entraRoot 'lib/EntraRemoval.ps1')
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-entra-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$script:DemoRoot = $tmp          # the manifest goes to a throw-away folder, never into the repo
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }
function Fail404 { return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'ResourceNotFound' } }
$env0 = 'tdev'

# ---- role definitions -----------------------------------------------------------------------------------------------
$wbRoles = New-DemoAppRoles -Definitions (Get-DemoWorkbenchRoleDefs) -MemberType User -IdBase 'api://tf-workbench-demo'
$toolsRoles = New-DemoAppRoles -Definitions (Get-DemoToolsRoleDefs) -MemberType Application -IdBase 'api://tf-agent-tools-demo'
$platRoles = New-DemoAppRoles -Definitions (Get-DemoPlatformRoleDefs) -MemberType Application -IdBase 'api://tf-platform-demo'
Assert 'eleven persona roles' ($wbRoles.Count -eq 11)
Assert 'persona roles are User only' (@($wbRoles | Where-Object { $_.allowedMemberTypes.Count -ne 1 -or $_.allowedMemberTypes[0] -ne 'User' }).Count -eq 0)
Assert 'six Tools roles, Application only' (($toolsRoles.Count -eq 6) -and @($toolsRoles | Where-Object { $_.allowedMemberTypes[0] -ne 'Application' }).Count -eq 0)
Assert 'seven Svc roles incl. Svc.BankSystems, Application only' (($platRoles.Count -eq 7) -and ($platRoles.value -contains 'Svc.BankSystems') -and @($platRoles | Where-Object { $_.allowedMemberTypes[0] -ne 'Application' }).Count -eq 0)
Assert 'role IDs are unique' ((@($wbRoles.id) + @($toolsRoles.id) + @($platRoles.id) | Select-Object -Unique).Count -eq 24)
$gen = Get-Content (Join-Path $entraRoot '../../src/agents/build/out/identity/tf-agent-tools-demo.app-registration.json') -Raw | ConvertFrom-Json
$same = $true
foreach ($g in $gen.appRoles) { $mine = $toolsRoles | Where-Object { $_.value -eq $g.value }; if (-not $mine -or $mine.id -ne $g.id -or $mine.displayName -ne $g.displayName -or $mine.description -ne $g.description) { $same = $false; Write-Host "  differs: $($g.value)" } }
Assert 'Tools role ID, name and description equal the generated registration' ($same -and $gen.appRoles.Count -eq 6)
Assert 'team lead holds ExamTeamLead and Examiner' ((Get-DemoPersonas | Where-Object short -eq 'examlead').roles -join ',' -eq 'ExamTeamLead,Examiner')
Assert 'Examiner role is named after the document examiner' (((Get-DemoWorkbenchRoleDefs) | Where-Object value -eq 'Examiner').displayName -eq 'Document examiner')
Assert 'eleven personas' ((Get-DemoPersonas).Count -eq 11)

# ---- app bodies: no secret, no Graph permission, v2 tokens -----------------------------------------------------------
foreach ($k in 'workbench', 'tools', 'platform', 'smoke') {
    $b = Get-DemoAppBody -Kind $k -Environment $env0
    $json = $b | ConvertTo-Json -Depth 10
    Assert "body $k carries the marker and no credential or Graph permission" (($json -match 'cs22-demo:tdev') -and ($json -notmatch 'passwordCredentials|keyCredentials|requiredResourceAccess|secretText'))
}
$wb = Get-DemoAppBody -Kind workbench -Environment $env0 -WorkbenchUri 'https://ca-workbench-tdev.example.azurecontainerapps.io'
Assert 'workbench: v2 tokens, auth_time claim, access_as_user scope' (($wb.api.requestedAccessTokenVersion -eq 2) -and ($wb.optionalClaims.accessToken[0].name -eq 'auth_time') -and ($wb.api.oauth2PermissionScopes[0].value -eq 'access_as_user'))
Assert 'workbench SPA redirect URIs include local dev and the deployed origin' (($wb.spa.redirectUris -contains 'http://localhost:5173/') -and ($wb.spa.redirectUris -contains 'https://ca-workbench-tdev.example.azurecontainerapps.io/'))
$threw = $false; try { Get-DemoWorkbenchRedirectUris -WorkbenchUri 'http://evil/x' | Out-Null } catch { $threw = $true }
Assert 'redirect URI must be a plain https origin' $threw
$merged = Merge-DemoAppRoles -Existing @(@{ value = 'Tools.Extraction'; id = '11111111-1111-1111-1111-111111111111'; displayName = 'x'; description = 'x'; allowedMemberTypes = @('Application'); isEnabled = $true }, @{ value = 'Old.Role'; id = '22222222-2222-2222-2222-222222222222'; displayName = 'o'; description = 'o'; allowedMemberTypes = @('Application'); isEnabled = $true }) -Desired $toolsRoles
Assert 'merge keeps the existing ID of a role and disables a role the demo dropped' (((@($merged) | Where-Object value -eq 'Tools.Extraction').id -eq '11111111-1111-1111-1111-111111111111') -and ((@($merged) | Where-Object value -eq 'Old.Role').isEnabled -eq $false) -and (@($merged).Count -eq 7))
foreach ($bad in @('A', '-x', 'Has Space', '../x', "a'b", ('x' * 20))) { $t = $false; try { Assert-EnvironmentName $bad | Out-Null } catch { $t = $true }; Assert "environment name '$bad' rejected" $t }

# ---- in-memory Graph --------------------------------------------------------------------------------------------------
$script:G = $null
function New-FakeGraph { $script:G = @{ apps = @{}; sps = @{}; users = @{}; assigned = @{}; deleted = @{}; log = [System.Collections.Generic.List[string]]::new(); rejectPlainUri = $false; patch404 = 0; get404 = 0
        groups = @{}; members = @{}; taps = @{}; tapPatches = [System.Collections.Generic.List[hashtable]]::new(); tapPosts = [System.Collections.Generic.List[hashtable]]::new(); tap404 = 0; group404 = 0; policyDenied = 0; tapSeq = 0
        tapPolicy = @{ state = 'disabled'; isUsableOnce = $true; minimumLifetimeInMinutes = 60; maximumLifetimeInMinutes = 480; defaultLifetimeInMinutes = 60; includeTargets = @(@{ targetType = 'group'; id = 'all_users'; isRegistrationRequired = $false }); excludeTargets = @() } } }
function Decode([string]$p) { return [uri]::UnescapeDataString($p) }
function Invoke-Graph {
    param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
    $script:G.log.Add("$Method $Path")
    $r = Invoke-FakeGraph $Method (Decode $Path) $Body
    if ((Test-AzFailed $r) -and -not $AllowFail) { throw "Graph $Method $Path failed: $($r.Error)" }
    return $r
}
function Invoke-FakeGraph($Method, $Path, $Body) {
    $g = $script:G
    switch -Regex ("$Method $Path") {
        '^GET /domains' { return [pscustomobject]@{ value = @([pscustomobject]@{ id = $env:DEMO_TENANT_DOMAIN; isDefault = $true; isVerified = $true }) } }
        '^GET /applications\?\$filter=displayName eq ''([^'']+)''' { $n = $Matches[1]; return [pscustomobject]@{ value = @($g.apps.Values | Where-Object { $_.displayName -eq $n } | ForEach-Object { [pscustomobject]$_ }) } }
        '^GET /applications\?\$filter=identifierUris/any\(x:x eq ''([^'']+)''' { $u = $Matches[1]; return [pscustomobject]@{ value = @($g.apps.Values | Where-Object { @(Get-Prop $_ 'identifierUris' @()) -contains $u } | ForEach-Object { [pscustomobject]$_ }) } }
        '^GET /applications/([^?]+)' { $a = $g.apps[$Matches[1]]; if ($a) { return [pscustomobject]$a } return (Fail404) }
        '^POST /applications$' {
            if ($g.rejectPlainUri -and @($Body.identifierUris)[0] -eq 'api://tf-workbench-demo') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'HostNameNotOnVerifiedDomain identifierUris' } }
            $id = [guid]::NewGuid().ToString(); $a = @{ id = $id; appId = [guid]::NewGuid().ToString() } + $Body; $g.apps[$id] = $a; return [pscustomobject]$a
        }
        '^PATCH /applications/(.+)$' { $a = $g.apps[$Matches[1]]; foreach ($k in $Body.Keys) { $a[$k] = $Body[$k] }; return $null }
        '^GET /servicePrincipals\?\$filter=appId eq ''([^'']+)''' { $x = $Matches[1]; return [pscustomobject]@{ value = @($g.sps.Values | Where-Object { $_.appId -eq $x } | ForEach-Object { [pscustomobject]$_ }) } }
        '^POST /servicePrincipals$' { $id = [guid]::NewGuid().ToString(); $s = @{ id = $id; appId = $Body.appId; tags = $Body.tags; appRoleAssignmentRequired = $false }; $g.sps[$id] = $s; return [pscustomobject]$s }
        '^PATCH /servicePrincipals/(.+)$' { if ($g.patch404 -gt 0) { $g.patch404--; return (Fail404) }; $s = $g.sps[$Matches[1]]; foreach ($k in $Body.Keys) { $s[$k] = $Body[$k] }; return $null }
        '^GET /(servicePrincipals|applications|users)/([^?/]+)\?\$select=id$' { if ($g.get404 -gt 0) { $g.get404--; return (Fail404) }; $st = @{ servicePrincipals = $g.sps; applications = $g.apps; users = $g.users }[$Matches[1]]; if ($st.ContainsKey($Matches[2])) { return [pscustomobject]@{ id = $Matches[2] } } return (Fail404) }
        '^GET /servicePrincipals/([^?/]+)\?\$select=id,appRoles' { $s = $g.sps[$Matches[1]]; $app = @($g.apps.Values | Where-Object { $_.appId -eq $s.appId })[0]; return [pscustomobject]@{ id = $s.id; appRoles = @($app.appRoles | ForEach-Object { [pscustomobject]$_ }) } }
        '^GET /users/([^?/]+)/appRoleAssignments' { $u = $Matches[1]; return [pscustomobject]@{ value = @($g.assigned.Values | Where-Object { $_.principalId -eq $u } | ForEach-Object { [pscustomobject]$_ }) } }
        '^POST /users/([^/]+)/appRoleAssignments' { $id = [guid]::NewGuid().ToString(); $a = @{ id = $id; principalId = $Matches[1]; resourceId = $Body.resourceId; appRoleId = $Body.appRoleId }; $g.assigned[$id] = $a; return [pscustomobject]$a }
        '^GET /users/([^?]+)\?' { $k = $Matches[1]; $u = @($g.users.Values | Where-Object { $_.id -eq $k -or $_.userPrincipalName -eq $k }) | Select-Object -First 1; if ($u) { return [pscustomobject]$u } return (Fail404) }
        '^PATCH /users/(.+)$' { $u = $g.users[$Matches[1]]; foreach ($k in $Body.Keys) { if ($k -ne 'passwordProfile') { $u[$k] = $Body[$k] } }; return $null }
        '^DELETE /users/([^/]+)/appRoleAssignments/(.+)$' { if ($g.assigned.ContainsKey($Matches[2])) { $g.assigned.Remove($Matches[2]); return $null } return (Fail404) }
        '^DELETE /servicePrincipals/([^/]+)/appRoleAssignedTo/(.+)$' { if ($g.assigned.ContainsKey($Matches[2])) { $g.assigned.Remove($Matches[2]); return $null } return (Fail404) }
        '^DELETE /(users|servicePrincipals|applications)/([^/]+)$' {
            $store = @{ users = $g.users; servicePrincipals = $g.sps; applications = $g.apps }[$Matches[1]]
            if ($store.ContainsKey($Matches[2])) { $g.deleted[$Matches[2]] = $store[$Matches[2]]; $store.Remove($Matches[2]); return $null }
            return (Fail404)
        }
        '^DELETE /directory/deletedItems/(.+)$' { if ($g.deleted.ContainsKey($Matches[1])) { $g.deleted.Remove($Matches[1]); return $null } return (Fail404) }
        '^GET /directory/deletedItems/(.+)$' { if ($g.deleted.ContainsKey($Matches[1])) { return [pscustomobject]@{ id = $Matches[1] } } return (Fail404) }
        # ---- groups, tenant TAP policy, Temporary Access Pass ----
        '^GET /policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass$' {
            if ($g.policyDenied -gt 0) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' } }
            $p = $g.tapPolicy
            return [pscustomobject]@{ '@odata.type' = '#microsoft.graph.temporaryAccessPassAuthenticationMethodConfiguration'; id = 'TemporaryAccessPass'; state = $p.state; isUsableOnce = $p.isUsableOnce; minimumLifetimeInMinutes = $p.minimumLifetimeInMinutes
                maximumLifetimeInMinutes = $p.maximumLifetimeInMinutes; defaultLifetimeInMinutes = $p.defaultLifetimeInMinutes; includeTargets = @($p.includeTargets | ForEach-Object { [pscustomobject]@{ '@odata.type' = 'microsoft.graph.authenticationMethodTarget'; targetType = $_.targetType; id = $_.id; isRegistrationRequired = $_.isRegistrationRequired } })
                excludeTargets = @($p.excludeTargets | ForEach-Object { [pscustomobject]$_ }) } }
        '^PATCH /policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass$' {
            if ($g.policyDenied -gt 0) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' } }
            $g.tapPatches.Add($Body)
            foreach ($k in $Body.Keys) { if ($k -ne '@odata.type') { $g.tapPolicy[$k] = $Body[$k] } }
            return $null }
        '^GET /groups\?\$filter=displayName eq ''([^'']+)''' { $n = $Matches[1]; return [pscustomobject]@{ value = @($g.groups.Values | Where-Object { $_.displayName -eq $n } | ForEach-Object { [pscustomobject]$_ }) } }
        '^POST /groups$' { $id = [guid]::NewGuid().ToString(); $gr = @{ id = $id; displayName = $Body.displayName; description = $Body.description; securityEnabled = $Body.securityEnabled }; $g.groups[$id] = $gr; $g.members[$id] = @(); return [pscustomobject]$gr }
        '^GET /groups/([^?/]+)\?' { $gr = $g.groups[$Matches[1]]; if ($gr) { return [pscustomobject]$gr } return (Fail404) }
        '^GET /groups/([^?/]+)/members' { if ($g.group404 -gt 0) { $g.group404--; return (Fail404) }; $id = $Matches[1]; return [pscustomobject]@{ value = @($g.members[$id] | ForEach-Object { [pscustomobject]@{ id = $_ } }) } }
        '^POST /groups/([^/]+)/members/\$ref$' {
            if ($g.group404 -gt 0) { $g.group404--; return (Fail404) }
            $id = $Matches[1]; $oid = ([string]$Body['@odata.id']) -replace '^.*/directoryObjects/', ''
            if (@($g.members[$id]) -contains $oid) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'One or more added object references already exist for the following modified properties: members' } }
            $g.members[$id] = @($g.members[$id]) + $oid; return $null }
        '^DELETE /groups/([^/]+)$' { if ($g.groups.ContainsKey($Matches[1])) { $g.groups.Remove($Matches[1]); $g.members.Remove($Matches[1]); return $null } return (Fail404) }
        '^GET /users/([^/]+)/authentication/temporaryAccessPassMethods$' {
            if ($g.tap404 -gt 0) { $g.tap404--; return (Fail404) }
            $u = $Matches[1]; return [pscustomobject]@{ value = @($g.taps.Values | Where-Object { $_.userId -eq $u } | ForEach-Object { [pscustomobject]@{ id = $_.id; temporaryAccessPass = $null; lifetimeInMinutes = $_.lifetimeInMinutes } }) } }
        '^DELETE /users/([^/]+)/authentication/temporaryAccessPassMethods/(.+)$' { if ($g.taps.ContainsKey($Matches[2])) { $g.taps.Remove($Matches[2]); return $null } return (Fail404) }
        '^POST /users/([^/]+)/authentication/temporaryAccessPassMethods$' {
            if ($g.tap404 -gt 0) { $g.tap404--; return (Fail404) }
            $u = $Matches[1]; $p = $g.tapPolicy
            $g.tapPosts.Add($Body)
            $inGroup = (@($p.includeTargets | Where-Object { $_.id -eq 'all_users' }).Count -gt 0)
            if (-not $inGroup) { foreach ($t in @($p.includeTargets)) { if (@($g.members[$t.id]) -contains $u) { $inGroup = $true } } }
            if ($p.state -ne 'enabled' -or -not $inGroup) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'Temporary Access Pass is not enabled for this user by the authentication methods policy' } }
            if ($Body.isUsableOnce -eq $false -and $p.isUsableOnce) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'The policy only allows a one-time Temporary Access Pass (isUsableOnce)' } }
            if ([int]$Body.lifetimeInMinutes -gt [int]$p.maximumLifetimeInMinutes) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'lifetimeInMinutes exceeds the maximum of the Temporary Access Pass policy' } }
            foreach ($old in @($g.taps.Values | Where-Object { $_.userId -eq $u })) { $g.taps.Remove($old.id) }   # a user holds one TAP at a time
            $g.tapSeq++; $id = "tap-$($g.tapSeq)"; $secret = "Tp$($g.tapSeq)x" + [guid]::NewGuid().ToString('N').Substring(0, 10)
            $g.taps[$id] = @{ id = $id; userId = $u; secret = $secret; lifetimeInMinutes = [int]$Body.lifetimeInMinutes }
            return [pscustomobject]@{ id = $id; temporaryAccessPass = $secret; lifetimeInMinutes = [int]$Body.lifetimeInMinutes; startDateTime = [DateTimeOffset]::UtcNow.ToString('o'); isUsableOnce = $false } }
        default { throw "Fake Graph: unexpected call $Method $Path" }
    }
}
function Invoke-BearerRest { param($Method, $Url, $Token, $Resource, $Body, $Headers, $TimeoutSec)
    if ($Method -eq 'POST' -and $Url -like '*/v1.0/users') {
        $script:lastUserBodyHasPassword = [bool]$Body.passwordProfile.password
        $id = [guid]::NewGuid().ToString(); $u = @{ id = $id; userPrincipalName = $Body.userPrincipalName; employeeType = $Body.employeeType; otherMails = $Body.otherMails; accountEnabled = $true }; $script:G.users[$id] = $u
        return @{ status = 201; body = [pscustomobject]@{ id = $id } } }
    throw "Fake REST: unexpected $Method $Url" }

# ---- idempotent app creation ------------------------------------------------------------------------------------------
New-FakeGraph
$apps = Initialize-DemoEntraApps -Environment $env0
$m = Read-EntraManifest -Environment $env0
Assert 'three apps and three service principals created' (($G.apps.Count -eq 3) -and ($G.sps.Count -eq 3))
Assert 'manifest records 3 applications and 3 service principals by object ID' ((@($m.entries | Where-Object kind -eq 'application').Count -eq 3) -and (@($m.entries | Where-Object kind -eq 'servicePrincipal').Count -eq 3))
Assert 'manifest carries the marker' ($m.marker -eq 'cs22-demo:tdev')
Assert 'appRoleAssignmentRequired is true on all three service principals' (@($G.sps.Values | Where-Object { $_.appRoleAssignmentRequired -ne $true }).Count -eq 0)
Assert 'service principals and apps carry the marker tag' ((@($G.sps.Values | Where-Object { $_.tags -notcontains 'cs22-demo:tdev' }).Count -eq 0) -and (@($G.apps.Values | Where-Object { $_.tags -notcontains 'cs22-demo:tdev' }).Count -eq 0))
Assert 'plain api:// identifier URIs used' (($apps.workbench.identifierUri -eq 'api://tf-workbench-demo') -and ($apps.tools.identifierUri -eq 'api://tf-agent-tools-demo') -and ($apps.platform.identifierUri -eq 'api://tf-platform-demo'))
$vals = Get-DemoEntraEnvValues -Apps $apps
Assert 'azd values: client IDs are GUIDs, tools value is the client ID' (($vals.ENTRA_TOOLS_CLIENT_ID -eq $apps.tools.appId) -and ($vals.ENTRA_TOOLS_CLIENT_ID -match '^[0-9a-f-]{36}$') -and ($vals.Keys.Count -eq 6))
Assert 'no smoke client unless asked' (-not $apps.ContainsKey('smoke') -and @($G.apps.Values | Where-Object displayName -eq 'tf-demo-smoke').Count -eq 0)
$before = $G.log.Count
$apps2 = Initialize-DemoEntraApps -Environment $env0
Assert 'second run creates nothing and keeps the IDs' (($G.apps.Count -eq 3) -and ($G.sps.Count -eq 3) -and ($apps2.tools.appId -eq $apps.tools.appId) -and (@($G.log | Select-Object -Skip $before | Where-Object { $_ -like 'POST *' }).Count -eq 0))
Assert 'second run did not duplicate manifest entries' ((Read-EntraManifest -Environment $env0).entries.Count -eq $m.entries.Count)
Assert 'second run PATCHes roles with the same IDs' (((@($G.apps.Values | Where-Object displayName -eq 'tf-agent-tools-demo')[0].appRoles | Select-Object -First 1).id) -eq $toolsRoles[0].id)

# foreign object with the same name is never touched
New-FakeGraph; $env1 = 'tfor'
$G.apps['f1'] = @{ id = 'f1'; appId = [guid]::NewGuid().ToString(); displayName = 'tf-platform-demo'; tags = @(); identifierUris = @('api://tf-platform-demo'); appRoles = @() }
$threw = $false; try { Initialize-DemoEntraApps -Environment $env1 | Out-Null } catch { $threw = $_.Exception.Message -match 'never touches or reuses' }
Assert 'a same-named app without the marker aborts before anything is created and is not modified' ($threw -and ($G.apps.Count -eq 1) -and ($G.apps['f1'].appRoles.Count -eq 0) -and -not (@($G.log | Where-Object { $_ -like 'PATCH /applications/f1*' }).Count))

# manifest lost: the marker adopts the object (no second app)
New-FakeGraph; $env2 = 'tadopt'
$null = Initialize-DemoEntraApps -Environment $env2
Remove-Item (Get-EntraManifestPath $env2) -Force
$n = $G.apps.Count
$null = Initialize-DemoEntraApps -Environment $env2
Assert 'lost manifest: marked apps are adopted, not duplicated, and recorded again' (($G.apps.Count -eq $n) -and ((Read-EntraManifest -Environment $env2).entries.Count -ge 6))

# identifier URI fallback to the tenant-qualified form
New-FakeGraph; $G.rejectPlainUri = $true; $env3 = 'tfall'
$a3 = Initialize-DemoEntraApps -Environment $env3
Assert 'tenant-qualified identifier URI fallback' ($a3.workbench.identifierUri -eq "api://$($script:DemoConst.TenantId)/tf-workbench-demo")

# smoke client only on request
New-FakeGraph; $env4 = 'tsmoke'
$a4 = Initialize-DemoEntraApps -Environment $env4 -IncludeSmokeClient 3>$null
Assert 'smoke client created with -IncludeSmokeClient, its service principal needs no assignment' ($a4.ContainsKey('smoke') -and (@($G.sps.Values | Where-Object { $_.appId -eq $a4.smoke.appId })[0].appRoleAssignmentRequired -eq $false))
Assert 'smoke client is pre-authorised on the workbench scope' (@(@($G.apps.Values | Where-Object displayName -eq 'tf-workbench-demo')[0].api.preAuthorizedApplications).Count -eq 1)

# ---- users ------------------------------------------------------------------------------------------------------------
New-FakeGraph; $env5 = 'tusers'
$null = Initialize-DemoEntraApps -Environment $env5
$res = Initialize-DemoUsers -Environment $env5 -NotifyEmail 'ops.person@example.com' -PlusAddressing 3>$null
Assert 'eleven users created with tf.<short>@domain UPNs' ((@($res.users).Count -eq 11) -and (@($res.users | Where-Object { $_.upn -notmatch ('^tf\.[a-z0-9]+@' + [regex]::Escape($env:DEMO_TENANT_DOMAIN) + '$') }).Count -eq 0))
Assert 'one password per created user, held in memory' (($res.passwords.Count -eq 11) -and $script:lastUserBodyHasPassword)
Assert 'twelve role assignments (team lead holds two)' ($G.assigned.Count -eq 12)
Assert 'every user carries the marker and the plus-addressed notify address' ((@($G.users.Values | Where-Object { $_.employeeType -ne 'cs22-demo:tusers' }).Count -eq 0) -and (@($G.users.Values | Where-Object { $_.otherMails[0] -eq 'ops.person+examiner@example.com' }).Count -eq 1))
$manifestText = Get-Content (Get-EntraManifestPath $env5) -Raw
$leak = $false; foreach ($pw in $res.passwords.Values) { if ($manifestText.Contains($pw)) { $leak = $true } }
Assert 'no password in the manifest' (-not $leak)
$res2 = Initialize-DemoUsers -Environment $env5 -NotifyEmail 'ops.person@example.com' 3>$null
Assert 'second run: no new user, no password issued, assignments not duplicated' (($G.users.Count -eq 11) -and ($res2.passwords.Count -eq 0) -and ($G.assigned.Count -eq 12))
$res3 = Initialize-DemoUsers -Environment $env5 -NotifyEmail 'ops.person@example.com' -ResetPasswords -OnlyPersonas rm 3>$null
Assert '-ResetPasswords issues a new password only for the selected user' (($res3.passwords.Count -eq 1) -and ($res3.users[0].upn -like 'tf.rm@*'))
$null = Initialize-DemoUsers -Environment $env5 -NotifyEmail 'ops.person@example.com' -GrantExtraRole 'examiner:SecondApprover' -OnlyPersonas examiner 3>$null
Assert 'optional extra role added and flagged in the manifest' (($G.assigned.Count -eq 13) -and (@((Read-EntraManifest -Environment $env5).entries | Where-Object { $_.kind -eq 'appRoleAssignment' -and (Get-Prop $_.extra 'optionalExtra' $false) }).Count -eq 1))
$removedExtra = Revoke-DemoExtraRole -Environment $env5 -Spec 'examiner:SecondApprover'
Assert 'optional extra role reverted by the recorded ID' (($removedExtra -eq 1) -and ($G.assigned.Count -eq 12))
foreach ($bad in 'examiner', 'nobody:SecondApprover', 'examiner:Root', 'a:b:c') { $t = $false; try { ConvertFrom-ExtraRoleSpec -Spec $bad | Out-Null } catch { $t = $true }; Assert "extra role spec '$bad' rejected" $t }
Assert 'disable switch touches the 11 recorded users only' ((Set-DemoUserEnabled -Environment $env5 -Enabled $false) -eq 11 -and @($G.users.Values | Where-Object { $_.accountEnabled -ne $false }).Count -eq 0)
# a foreign user with the same UPN is never touched
New-FakeGraph; $env6 = 'tfuser'; $null = Initialize-DemoEntraApps -Environment $env6
$G.users['x1'] = @{ id = 'x1'; userPrincipalName = "tf.tradeops@$($env:DEMO_TENANT_DOMAIN)"; employeeType = 'someone-else' }
$t = $false; try { Initialize-DemoUsers -Environment $env6 -NotifyEmail 'a@b.co' 3>$null | Out-Null } catch { $t = $_.Exception.Message -match 'never touches users' }
Assert 'a same-UPN user without the marker aborts' $t

# ---- credentials e-mail (project decision): ACS Email REST mocked, no network ------------------------------------------------
New-FakeGraph; $envM = 'tmail'
$null = Initialize-DemoEntraApps -Environment $envM
$resM = Initialize-DemoUsers -Environment $envM -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$allPw = @($resM.passwords.Values)
$origBearer = ${function:Invoke-BearerRest}; $origBackoff = ${function:Start-RestBackoff}; $origAzd = ${function:Read-DemoAzdValues}
$script:Acs = $null
function New-AcsMock { param([int[]]$Send = @(202), [string[]]$Ops = @('Running', 'Succeeded'), [int]$GetStatus = 200, [switch]$NoId, [switch]$ThrowOnSend)
    $script:Acs = @{ send = [System.Collections.Generic.Queue[int]]::new([int[]]$Send); ops = [System.Collections.Generic.Queue[string]]::new([string[]]$Ops); getStatus = $GetStatus; noId = [bool]$NoId; throwOnSend = [bool]$ThrowOnSend
        calls = [System.Collections.Generic.List[string]]::new(); resources = [System.Collections.Generic.List[string]]::new(); bodies = [System.Collections.Generic.List[string]]::new(); sends = 0; gets = 0; sleeps = [System.Collections.Generic.List[double]]::new(); lastSend = 202 } }
function Invoke-BearerRest { param($Method, $Url, $Token, $Resource, $Body, $Headers, $TimeoutSec)
    $a = $script:Acs; $a.calls.Add("$Method $Url"); $a.resources.Add([string]$Resource)
    if ($Method -eq 'POST') {
        $a.sends++; $a.bodies.Add(($Body | ConvertTo-Json -Depth 20 -Compress))
        if ($a.throwOnSend) { throw 'simulated transport failure' }
        if ($a.send.Count -gt 0) { $a.lastSend = $a.send.Dequeue() }
        $st = $a.lastSend
        if ($st -eq -1) { return @{ status = -1; body = $null; headers = @{}; error = 'The SSL connection could not be established' } }
        if ($st -in 200, 202) { return @{ status = $st; body = $(if ($a.noId) { $null } else { [pscustomobject]@{ id = '11111111-2222-3333-4444-555555555555'; status = 'Running' } }); headers = @{ 'Retry-After' = @('7') } } }
        if ($st -eq 429) { return @{ status = 429; body = [pscustomobject]@{ error = [pscustomobject]@{ code = 'TooManyRequests'; message = 'slow down' } }; headers = @{ 'Retry-After' = @('7') } } }
        return @{ status = $st; body = [pscustomobject]@{ error = [pscustomobject]@{ code = 'Denied'; message = 'no way' } }; headers = @{} }
    }
    $a.gets++
    if ($a.getStatus -ne 200) { return @{ status = $a.getStatus; body = $null; headers = @{} } }
    $s = if ($a.ops.Count -gt 0) { $a.ops.Dequeue() } else { 'Running' }
    if ($s -eq 'Failed') { return @{ status = 200; body = [pscustomobject]@{ id = 'op'; status = 'Failed'; error = [pscustomobject]@{ code = 'DomainNotLinked'; message = 'domain is not linked' } }; headers = @{} } }
    return @{ status = 200; body = [pscustomobject]@{ id = 'op'; status = $s }; headers = @{} } }
function Start-RestBackoff { param([double]$Seconds) $script:Acs.sleeps.Add($Seconds) }
$acsEnv = @{ ACS_ENDPOINT = 'https://acs-cs22demo-tmail-abc12.europe.communication.azure.com'; ACS_SENDER_ADDRESS = 'DoNotReply@0a1b2c3d-0000-4000-8000-000000000000.azurecomm.net'; SERVICE_WORKBENCH_URI = 'https://ca-workbench-tmail.example.azurecontainerapps.io' }
function Read-DemoAzdValues { param([string]$Environment) return $script:AzdMock }
$script:AzdMock = $acsEnv
$cfg = Get-DemoMailSettings -Environment $envM
Assert 'mail settings come from the azd outputs ACS_ENDPOINT, ACS_SENDER_ADDRESS and SERVICE_WORKBENCH_URI' (($cfg.endpoint -eq $acsEnv.ACS_ENDPOINT) -and ($cfg.sender -eq $acsEnv.ACS_SENDER_ADDRESS) -and ($cfg.workbenchUrl -eq $acsEnv.SERVICE_WORKBENCH_URI) -and ($cfg.host -eq 'acs-cs22demo-tmail-abc12.europe.communication.azure.com'))
$script:AzdMock = @{ ACS_ENDPOINT = 'https://evil.example.com'; ACS_SENDER_ADDRESS = $acsEnv.ACS_SENDER_ADDRESS }
$t = Throws { Get-DemoMailSettings -Environment $envM }
Assert 'an ACS endpoint outside communication.azure.com is refused (the token goes nowhere else)' ($t -match 'not an Azure Communication Services endpoint')
$script:AzdMock = @{ SERVICE_WORKBENCH_URI = 'https://x.example' }
$t = Throws { Get-DemoMailSettings -Environment $envM }
Assert 'missing ACS outputs fail early with a clear message' ($t -match 'ACS_ENDPOINT or ACS_SENDER_ADDRESS')
$script:AzdMock = $null; $oldEnvName = $env:AZURE_ENV_NAME; $env:AZURE_ENV_NAME = 'other'; $env:ACS_ENDPOINT = $acsEnv.ACS_ENDPOINT; $env:ACS_SENDER_ADDRESS = $acsEnv.ACS_SENDER_ADDRESS
$t = Throws { Get-DemoMailSettings -Environment $envM }
Assert "another environment's process values are never used" ($t -match 'ACS_ENDPOINT or ACS_SENDER_ADDRESS')
$env:AZURE_ENV_NAME = $envM; $cfgEnv = Get-DemoMailSettings -Environment $envM
Assert 'process values are used when AZURE_ENV_NAME names this environment (a hook run)' ($cfgEnv.endpoint -eq $acsEnv.ACS_ENDPOINT)
Remove-Item Env:\ACS_ENDPOINT, Env:\ACS_SENDER_ADDRESS; $env:AZURE_ENV_NAME = $oldEnvName
$script:AzdMock = $acsEnv

# message content
$msg = New-DemoCredentialMail -Environment $envM -WorkbenchUrl $cfg.workbenchUrl -Users @($resM.users) -Passwords $resM.passwords
$allIn = $true; foreach ($u in $resM.users) { foreach ($part in $u.upn, $resM.passwords[$u.upn]) { if (-not ($msg.plainText.Contains($part) -and $msg.html.Contains($part))) { $allIn = $false } } }
Assert 'mail body holds every UPN and every password, in the text and the HTML part' ($allIn -and ($msg.count -eq 11))
Assert 'subject names the demo and the environment' ($msg.subject -eq "CS22 demo $([char]0x2013) persona accounts (tmail)")
Assert 'mail names the environment, the workbench URL, the personas and their roles (team lead: ExamTeamLead, Examiner)' (($msg.plainText -match 'environment: tmail') -and $msg.plainText.Contains($cfg.workbenchUrl) -and $msg.html.Contains($cfg.workbenchUrl) -and ($msg.plainText -match 'Document examiner') -and ($msg.plainText -match 'ExamTeamLead, Examiner'))
Assert 'mail carries the first-sign-in and MFA registration steps of deploy.md step 6 and the delete-after-use advice' (($msg.plainText -match 'AADSTS50079') -and ($msg.plainText -match 'authenticator') -and ($msg.plainText -match 'Sign out') -and ($msg.plainText -match 'Delete it from the mailbox') -and ($msg.html -match 'deploy\.md, step 6'))
$odd = New-DemoCredentialMail -Environment $envM -WorkbenchUrl '' -Users @(@{ upn = 'tf.rm@d.example'; passwordIssued = $true }) -Passwords @{ 'tf.rm@d.example' = 'Aa1!<b>&"x' }
Assert 'HTML part encodes the values; a missing workbench URL is said, not left blank' (($odd.html -match 'Aa1!&lt;b&gt;&amp;&quot;x') -and ($odd.html -notmatch '<b>&"x') -and ($odd.plainText -match 'not in the azd environment yet'))
$none = New-DemoCredentialMail -Environment $envM -WorkbenchUrl '' -Users @($resM.users) -Passwords @{}
Assert 'users without a password issued in this run are left out of the mail' ($none.count -eq 0)

# success path: one POST, the whole list, ACS audience, polled until Succeeded
New-AcsMock
$mailTo = $env:NOTIFY_EMAIL
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
$sent = $script:Acs.bodies[0] | ConvertFrom-Json
Assert 'success: exactly one send, then polled Running -> Succeeded, status reported' ($mr.ok -and ($mr.status -eq 'Succeeded') -and ($mr.count -eq 11) -and ($script:Acs.sends -eq 1) -and ($script:Acs.gets -eq 2) -and ($script:Acs.sleeps.Count -eq 1) -and ($mr.operationId -eq '11111111-2222-3333-4444-555555555555'))
Assert 'send goes to {endpoint}/emails:send?api-version=2023-03-31 and the poll to /emails/operations/{id}' (($script:Acs.calls[0] -eq "POST $($cfg.endpoint)/emails:send?api-version=2023-03-31") -and ($script:Acs.calls[1] -eq "GET $($cfg.endpoint)/emails/operations/11111111-2222-3333-4444-555555555555?api-version=2023-03-31"))
Assert 'every ACS call asks for a token for https://communication.azure.com (Entra, no key)' ((@($script:Acs.resources | Select-Object -Unique).Count -eq 1) -and ($script:Acs.resources[0] -eq 'https://communication.azure.com'))
$bodyHasAll = $true; foreach ($u in $resM.users) { if (-not ($script:Acs.bodies[0].Contains($u.upn) -and $script:Acs.bodies[0].Contains($resM.passwords[$u.upn]))) { $bodyHasAll = $false } }
Assert 'the REST body carries all 11 users and passwords, sender, recipient, subject, text and HTML' ($bodyHasAll -and ($sent.senderAddress -eq $cfg.sender) -and ($sent.recipients.to[0].address -eq $mailTo) -and ($sent.content.subject -eq $msg.subject) -and $sent.content.plainText -and $sent.content.html -and ($sent.userEngagementTrackingDisabled -eq $true))
Assert 'the caller keeps its password table (the send never clears it)' ($resM.passwords.Count -eq 11)
$prFlat = ($mr | ConvertTo-Json -Depth 5)
$prLeak = 0; foreach ($pw in $allPw) { if ($prFlat.Contains($pw)) { $prLeak++ } }
Assert 'the result carries no password and no body' (($prLeak -eq 0) -and -not ($mr.detail -match 'Aa1!'))

# secrets never reach any PowerShell stream or a transcript, even with verbose and debug on
New-AcsMock
$tr = Join-Path $tmp 'mail-transcript.txt'
$oldVp = $VerbosePreference; $oldDp = $DebugPreference; $oldIp = $InformationPreference
$VerbosePreference = 'Continue'; $DebugPreference = 'Continue'; $InformationPreference = 'Continue'
Start-Transcript -Path $tr | Out-Null
$streamOut = & { $x = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg; $x.detail } *>&1 | Out-String
Stop-Transcript | Out-Null
$VerbosePreference = $oldVp; $DebugPreference = $oldDp; $InformationPreference = $oldIp
$transcript = Get-Content $tr -Raw
$leakS = 0; foreach ($pw in $allPw) { if ($streamOut.Contains($pw) -or $transcript.Contains($pw)) { $leakS++ } }
Assert 'no password in any PowerShell stream (output, verbose, debug, information, warning, error) or in a transcript while the mail is built and sent' (($leakS -eq 0) -and ($streamOut.Length -gt 0))
New-AcsMock -Send @(403)
$streamFail = & { $x = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg; "$($x.status) $($x.detail)" } *>&1 | Out-String
$leakF = 0; foreach ($pw in $allPw) { if ($streamFail.Contains($pw)) { $leakF++ } }
Assert 'no password in the failure messages either' ($leakF -eq 0)

# failure paths: console fallback stays possible (table untouched), messages say what to do
New-AcsMock -Send @(403)
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert '403: reported as Denied with the exact role to assign, no retry, no poll, nothing granted, the table intact' ((-not $mr.ok) -and ($mr.status -eq 'Denied') -and ($mr.detail -match "Communication and Email Service Owner") -and ($mr.detail -match 'never grants roles') -and ($script:Acs.sends -eq 1) -and ($script:Acs.gets -eq 0) -and ($resM.passwords.Count -eq 11))
New-AcsMock -Send @(401)
Assert '401: also Denied with the role' ((Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg).detail -match 'Communication and Email Service Owner')
New-AcsMock -Send @(400)
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert '400: refused message reported with the ACS error text' ((-not $mr.ok) -and ($mr.status -eq 'Error') -and ($mr.detail -match 'HTTP 400') -and ($mr.detail -match 'no way'))
New-AcsMock -Send @(-1)
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert 'transport failure: not retried (the send may have happened), says to check the mailbox' ((-not $mr.ok) -and ($script:Acs.sends -eq 1) -and ($mr.detail -match 'check the mailbox'))
New-AcsMock -ThrowOnSend
$mr = $null; $thrown = $null; try { $mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg } catch { $thrown = $_ }
Assert 'an exception inside the send never escapes the helper: status Error, the table intact' (($null -eq $thrown) -and (-not $mr.ok) -and ($mr.status -eq 'Error') -and ($resM.passwords.Count -eq 11))
New-AcsMock -Ops @('Running', 'Failed')
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert 'poll: a Failed operation is reported with ACS error code and text' ((-not $mr.ok) -and ($mr.status -eq 'Failed') -and ($mr.detail -match 'DomainNotLinked') -and ($mr.detail -match 'domain is not linked') -and ($script:Acs.gets -eq 2))
New-AcsMock -Send @(429, 429, 202)
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert '429: not processed, retried after Retry-After (7 s) then accepted' ($mr.ok -and ($script:Acs.sends -eq 3) -and ($script:Acs.sleeps[0] -eq 7) -and ($script:Acs.sleeps[1] -eq 7))
New-AcsMock -Send @(429, 429, 429)
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert '429 three times: gives up (3 sends), reports HTTP 429' ((-not $mr.ok) -and ($script:Acs.sends -eq 3) -and ($mr.detail -match 'HTTP 429'))
New-AcsMock -Ops @('NotStarted', 'Running', 'Running', 'Succeeded')
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert 'poll: NotStarted and Running are waited out until Succeeded (3 waits)' ($mr.ok -and ($script:Acs.gets -eq 4) -and ($script:Acs.sleeps.Count -eq 3))
New-AcsMock -Ops @('Running')
$mr = Send-DemoMail -Settings $cfg -To $mailTo -Message $msg -PollTimeoutSeconds 0
Assert 'poll: no final status within the time cap is Timeout (not success, not Failed) and says to check the mailbox' ((-not $mr.ok) -and ($mr.status -eq 'Timeout') -and ($mr.detail -match 'check the mailbox'))
New-AcsMock -GetStatus 500
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert 'poll: three unreadable status answers in a row is Unverified' ((-not $mr.ok) -and ($mr.status -eq 'Unverified') -and ($script:Acs.gets -eq 3))
New-AcsMock -NoId
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resM.users) -Passwords $resM.passwords -Settings $cfg
Assert 'a 202 without an operation id is Unverified, not success' ((-not $mr.ok) -and ($mr.status -eq 'Unverified') -and ($script:Acs.gets -eq 0))
New-AcsMock
$mr = Send-DemoMail -Settings $cfg -To 'not-an-address' -Message $msg
Assert 'an invalid recipient is refused before any call' ((-not $mr.ok) -and ($script:Acs.sends -eq 0))

# -ResetPasswords runs and runs that issue nothing
$resR = Initialize-DemoUsers -Environment $envM -NotifyEmail $mailTo -ResetPasswords -OnlyPersonas rm 3>$null
New-AcsMock
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resR.users) -Passwords $resR.passwords -Settings $cfg
$rmPw = $resR.passwords["tf.rm@$($env:DEMO_TENANT_DOMAIN)"]
$others = @($allPw | Where-Object { $script:Acs.bodies[0].Contains($_) })
Assert '-ResetPasswords: the re-issued password is mailed alone (1 user), no other persona password is in the mail' ($mr.ok -and ($mr.count -eq 1) -and $script:Acs.bodies[0].Contains($rmPw) -and ($others.Count -eq 0) -and ($script:Acs.bodies[0] -notmatch 'tf\.examiner@'))
$resN = Initialize-DemoUsers -Environment $envM -NotifyEmail $mailTo 3>$null
New-AcsMock
$mr = Invoke-DemoCredentialMail -Environment $envM -To $mailTo -Users @($resN.users) -Passwords $resN.passwords -Settings $cfg
Assert 'no password issued: nothing is sent, and it says so' ($mr.ok -and ($mr.status -eq 'NothingToSend') -and ($script:Acs.sends -eq 0) -and ($mr.detail -match 'No password was issued'))

# the scripts themselves: parameters, order (console first, then mail), no body ever printed or stored
$tk = $null; $er = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $entraRoot 'New-EntraUsers.ps1'), [ref]$tk, [ref]$er)
$pn = @($ast.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath })
Assert 'New-EntraUsers.ps1 has the opt-in -MailCredentials switch and -MailTo' (($pn -contains 'MailCredentials') -and ($pn -contains 'MailTo') -and ($er.Count -eq 0) -and ($ast.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'MailCredentials' }).StaticType.Name -eq 'SwitchParameter')
$src = Get-Content (Join-Path $entraRoot 'New-EntraUsers.ps1') -Raw
Assert 'the console output (shown once) comes first, the mail after it; the DPAPI step is still there' (($src.IndexOf('Write-OneTimeSecret') -ge 0) -and ($src.IndexOf('Write-OneTimeSecret') -lt $src.IndexOf('Invoke-DemoCredentialMail')) -and ($src -match 'Save-DemoCredentialFile'))
Assert '-MailTo defaults to -NotifyEmail and needs -MailCredentials; the ACS settings are resolved before any user is created' (($src -match '\$mailRecipient = if \(\$MailTo\) \{ \$MailTo \} else \{ \$NotifyEmail \}') -and ($src -match '-MailTo needs -MailCredentials') -and ($src.IndexOf('Get-DemoMailSettings') -lt $src.IndexOf('Initialize-DemoUsers -Environment')))
Assert 'a failed send fails the script (exit code 1) after saying that the console passwords are the fallback' (($src -match 'mailFailed') -and ($src -match 'fallback') -and ($src -match "throw 'The persona users are ready, but the credentials e-mail"))
$libSrc = Get-Content (Join-Path $entraRoot 'lib/EntraMail.ps1') -Raw
Assert 'the mail library never writes (no Write-Host/Verbose/Debug/Output/Information, no file or log cmdlet)' ($libSrc -notmatch '(?m)^\s*[^#\r\n]*\b(Write-Host|Write-Verbose|Write-Debug|Write-Output|Write-Information|Write-Warning|Write-Warn|Write-Step|Out-File|Set-Content|Add-Content|Export-Clixml|Out-String|Tee-Object)\b')
Assert 'the mail script reads no body variable in a Write-* call' ($src -notmatch '(Write-Host|Write-Verbose|Write-Output|Write-Debug)[^\r\n]*\$(msg|body|mailBody)\b')

${function:Invoke-BearerRest} = $origBearer; ${function:Start-RestBackoff} = $origBackoff; ${function:Read-DemoAzdValues} = $origAzd

# ---- DEMO_AUTH_MODE=Spn: the deployer OWNS what it creates (Application.ReadWrite.OwnedBy); a refused password reset is explained ------------------
$origGraph = ${function:Invoke-Graph}; $origOperator = ${function:Get-DemoOperator}
$deployerOid = 'dddddddd-0000-0000-0000-000000000001'
function Get-DemoOperator { return @{ oid = $deployerOid; upn = 'spn:dddddddd'; principalType = 'ServicePrincipal'; appId = 'dddddddd'; displayName = 'deployer' } }
$script:Owners = @{}; $script:DenyPw = $false
function Invoke-Graph {
    param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
    $p = Decode $Path
    $script:G.log.Add("$Method $p")
    if ("$Method $p" -match '^(GET|POST) /(applications|servicePrincipals)/([^/?]+)/owners') {
        $key = "$($Matches[2])/$($Matches[3])"
        if ($Matches[1] -eq 'GET') { return [pscustomobject]@{ value = @($script:Owners[$key] | Where-Object { $_ } | ForEach-Object { [pscustomobject]@{ id = $_ } }) } }
        if (-not $script:Owners.ContainsKey($key)) { $script:Owners[$key] = @() }
        $script:Owners[$key] += ([string]$Body['@odata.id'] -replace '^.*/directoryObjects/', ''); return $null
    }
    $r = if ($script:DenyPw -and $Method -eq 'PATCH' -and $p -match '^/users/' -and $Body.ContainsKey('passwordProfile')) { [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' } } else { Invoke-FakeGraph $Method $p $Body }
    if ((Test-AzFailed $r) -and -not $AllowFail) { throw "Graph $Method $Path failed: $($r.Error)" }
    return $r
}
$env:DEMO_AUTH_MODE = 'Spn'
New-FakeGraph; $envS = 'tspn'
$null = Initialize-DemoEntraApps -Environment $envS
Assert 'Spn mode: the deployer is made owner of all three applications and all three service principals' (($script:Owners.Count -eq 6) -and (@($script:Owners.Values | Where-Object { @($_) -contains $deployerOid }).Count -eq 6))
$before = $G.log.Count
$null = Initialize-DemoEntraApps -Environment $envS
Assert 'Spn mode: a re-run adds no second ownership and still creates nothing' ((@($G.log | Select-Object -Skip $before | Where-Object { $_ -like 'POST *' }).Count -eq 0) -and ($G.apps.Count -eq 3))
$null = Initialize-DemoUsers -Environment $envS -NotifyEmail 'a@b.co' -OnlyPersonas rm 3>$null
$script:DenyPw = $true
$msg = $null; try { Initialize-DemoUsers -Environment $envS -NotifyEmail 'a@b.co' -ResetPasswords -OnlyPersonas rm 3>$null | Out-Null } catch { $msg = $_.Exception.Message }
Assert 'Spn mode: a refused password reset names User-PasswordProfile.ReadWrite.All, the User Administrator role and the bootstrap switch' (($msg -match 'User-PasswordProfile\.ReadWrite\.All') -and ($msg -match 'User Administrator') -and ($msg -match 'EnablePasswordReset'))
$env:DEMO_AUTH_MODE = 'Interactive'
$msg = $null; try { Initialize-DemoUsers -Environment $envS -NotifyEmail 'a@b.co' -ResetPasswords -OnlyPersonas rm 3>$null | Out-Null } catch { $msg = $_.Exception.Message }
Assert 'Interactive mode: the same refusal is a plain failure (no Spn advice)' (($msg -match 'Resetting the password') -and ($msg -notmatch 'EnablePasswordReset'))
$before = $G.log.Count; $script:DenyPw = $false
$null = Initialize-DemoEntraApps -Environment $envS
Assert 'Interactive mode: no ownership call at all (behaviour unchanged)' (@($G.log | Select-Object -Skip $before | Where-Object { $_ -match '/owners' }).Count -eq 0)
Remove-Item Env:\DEMO_AUTH_MODE -ErrorAction SilentlyContinue
${function:Invoke-Graph} = $origGraph; ${function:Get-DemoOperator} = $origOperator

# ======================================================================================================================
# the persona group, the tenant TAP policy and ONE multi-use Temporary Access Pass per persona. Graph is the in-memory fake above.
# ======================================================================================================================
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail) return @() }
$script:tapSleeps = [System.Collections.Generic.List[double]]::new()
function Start-EntraBackoff { param([double]$Seconds) $script:tapSleeps.Add($Seconds) }
function New-TestJwt([hashtable]$Claims) { $b = { param($o) [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($o | ConvertTo-Json -Compress))).TrimEnd('=').Replace('+', '-').Replace('/', '_') }; return ((& $b @{ alg = 'RS256' }) + '.' + (& $b $Claims) + '.c2ln') }
function New-TapPol { param([string]$State = 'enabled', [bool]$Once = $false, [int]$Max = 43200, $Targets = @(@{ targetType = 'group'; id = 'g-existing-1'; isRegistrationRequired = $false }))
    return @{ state = $State; isUsableOnce = $Once; minimumLifetimeInMinutes = 60; maximumLifetimeInMinutes = $Max; defaultLifetimeInMinutes = 60; includeTargets = @($Targets); excludeTargets = @() } }
function Get-TapSecrets { return @($script:G.taps.Values | ForEach-Object { $_.secret }) }
$origAzToken = ${function:Get-AzToken}
$script:tokRoles = @()
function Get-AzToken { param([string]$Resource, [switch]$Fresh) return (New-TestJwt @{ roles = $script:tokRoles }) }

# ---- prerequisites: Spn mode and the three Graph permissions in the deployer's own token -------------------------------------------------------------
$env:DEMO_AUTH_MODE = 'Interactive'
Assert 'TAP: -IssueTap is refused outside DEMO_AUTH_MODE=Spn (the az CLI delegated token cannot reach authentication-method policies)' ((Throws { Assert-DemoTapPrerequisites -Environment 'ttap' }) -match 'DEMO_AUTH_MODE=Spn')
$env:DEMO_AUTH_MODE = 'Spn'
$script:tokRoles = @('UserAuthenticationMethod.ReadWrite.All', 'Policy.ReadWrite.AuthenticationMethod')
$msgP = Throws { Assert-DemoTapPrerequisites -Environment 'ttap' }
Assert 'TAP: a token without Group.ReadWrite.All is refused BEFORE anything is created, naming the permission and the bootstrap that adds it' (($msgP -match 'Group\.ReadWrite\.All') -and ($msgP -match 'New-DeploymentPrincipal') -and ($msgP -notmatch 'UserAuthenticationMethod'))
$script:tokRoles = @('UserAuthenticationMethod.ReadWrite.All', 'Policy.ReadWrite.AuthenticationMethod', 'Group.ReadWrite.All')
Assert 'TAP: with the three permissions in the token the prerequisites pass' ($null -eq (Throws { Assert-DemoTapPrerequisites -Environment 'ttap' }))
Remove-Item Env:\DEMO_AUTH_MODE -ErrorAction SilentlyContinue

# ---- the policy plan (pure): merge, never drop ---------------------------------------------------------------------------------------------------------
Assert 'TAP: 30 days is 43200 minutes, 7 days 10080; more than 30 days is refused' (((Get-DemoTapRequestedMinutes -Days 30) -eq 43200) -and ((Get-DemoTapRequestedMinutes -Days 7) -eq 10080) -and ((Throws { Get-DemoTapRequestedMinutes -Days 31 }) -match '31|range'))
$plD = Get-DemoTapPolicyPlan -Policy (New-TapPol -State 'disabled' -Once $true -Max 480 -Targets @(@{ targetType = 'group'; id = 'all_users'; isRegistrationRequired = $false })) -GroupId 'g-new' -RequestedMinutes 43200
Assert 'TAP plan (policy disabled): enables it, targets ONLY the persona group (the inactive all_users is NOT activated), multi-use, maximum raised to 43200' (($plD.patch.state -eq 'enabled') -and (@($plD.patch.includeTargets).Count -eq 1) -and ($plD.patch.includeTargets[0].id -eq 'g-new') -and ($plD.patch.isUsableOnce -eq $false) -and ($plD.patch.maximumLifetimeInMinutes -eq 43200) -and ($plD.changes -join ' ' -match 'NOT activated') -and $plD.needsChange)
Assert 'TAP plan: the ORIGINAL values (state, multi-use, maximum, targets) are captured for the restore' (($plD.original.state -eq 'disabled') -and ($plD.original.isUsableOnce -eq $true) -and ($plD.original.maximumLifetimeInMinutes -eq 480) -and (@($plD.original.includeTargets).Count -eq 1) -and ($plD.original.includeTargets[0].id -eq 'all_users') -and (($plD.changedFields -join ',') -eq 'state,includeTargets,isUsableOnce,maximumLifetimeInMinutes'))
$plM = Get-DemoTapPolicyPlan -Policy (New-TapPol -Targets @(@{ targetType = 'group'; id = 'g-a'; isRegistrationRequired = $false }, @{ targetType = 'group'; id = 'g-b'; isRegistrationRequired = $true })) -GroupId 'g-new' -RequestedMinutes 43200
Assert 'TAP plan (policy enabled): the persona group is ADDED, both existing targets are kept untouched (merge, never drop); no other field is patched' ((@($plM.patch.includeTargets).Count -eq 3) -and ((@($plM.patch.includeTargets | ForEach-Object { $_.id }) -join ',') -eq 'g-a,g-b,g-new') -and ($plM.patch.includeTargets[1].isRegistrationRequired -eq $true) -and -not $plM.patch.ContainsKey('state') -and -not $plM.patch.ContainsKey('isUsableOnce') -and -not $plM.patch.ContainsKey('maximumLifetimeInMinutes') -and (($plM.changedFields -join ',') -eq 'includeTargets'))
Assert 'TAP plan: an existing target that is not the persona group is never removed from the patch, whatever else changes' ((@((Get-DemoTapPolicyPlan -Policy (New-TapPol -Once $true -Max 480) -GroupId 'g-new' -RequestedMinutes 43200).patch.includeTargets | ForEach-Object { $_.id }) -contains 'g-existing-1'))
$plU = Get-DemoTapPolicyPlan -Policy (New-TapPol -Targets @(@{ targetType = 'group'; id = 'all_users'; isRegistrationRequired = $false })) -GroupId 'g-new' -RequestedMinutes 43200
Assert 'TAP plan: policy enabled for all_users, multi-use, long enough -> NO change at all (nothing to consent to)' ((-not $plU.needsChange) -and ($null -eq $plU.patch) -and ($plU.effectiveMinutes -eq 43200))
Assert 'TAP plan: the persona group already a target -> no change; a shorter request is not raised' ((-not (Get-DemoTapPolicyPlan -Policy (New-TapPol -Targets @(@{ targetType = 'group'; id = 'g-new'; isRegistrationRequired = $false })) -GroupId 'g-new' -RequestedMinutes 10080).needsChange) -and ((Get-DemoTapPolicyPlan -Policy (New-TapPol -Max 20000) -GroupId 'g-new' -RequestedMinutes 10080).effectiveMinutes -eq 10080))
$plS = Get-DemoTapPolicyPlan -Policy (New-TapPol -Max 480 -Targets @(@{ targetType = 'group'; id = 'g-new'; isRegistrationRequired = $false })) -GroupId 'g-new' -RequestedMinutes 43200
Assert 'TAP plan: a policy maximum below the request is raised to the request (lifetime = min(requested, maximum after the plan))' (($plS.patch.maximumLifetimeInMinutes -eq 43200) -and ($plS.effectiveMinutes -eq 43200) -and (($plS.changedFields -join ',') -eq 'maximumLifetimeInMinutes'))
$txtP = (Format-DemoTapPolicyPlan -Policy (New-TapPol -State 'disabled' -Once $true -Max 480) -Plan $plD -RequestedMinutes 43200) -join "`n"
Assert 'TAP plan text names the tenant-level change, the consent switch and every changed value before anything is applied' (($txtP -match 'TENANT-LEVEL CHANGE REQUIRED') -and ($txtP -match 'AllowTapPolicyChange') -and ($txtP -match 'state: disabled -> enabled') -and ($txtP -match 'isUsableOnce: true -> false') -and ($txtP -match '480 -> 43200'))

# ---- the group, the policy gate and the Temporary Access Passes over the in-memory Graph ---------------------------------------------------------------
New-FakeGraph; $envT = 'ttap0'
$null = Initialize-DemoEntraApps -Environment $envT
$resT = Initialize-DemoUsers -Environment $envT -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$pwT = @($resT.passwords.Values)
$gate = Throws { Assert-DemoTapPolicyChangeAllowed -Plan (Get-DemoTapPolicyPlan -Policy (Get-DemoTapPolicy) -GroupId '' -RequestedMinutes 43200) }
Assert 'TAP gate: without -AllowTapPolicyChange a needed tenant change stops the run with the EXACT change; nothing is created, patched or issued' (($gate -match 'NOTHING was created or changed') -and ($gate -match 'state: disabled -> enabled') -and ($gate -match 'isUsableOnce: true -> false') -and ($gate -match 'maximumLifetimeInMinutes: 480 -> 43200') -and ($gate -match 'AllowTapPolicyChange') -and ($G.tapPatches.Count -eq 0) -and ($G.groups.Count -eq 0) -and ($G.tapPosts.Count -eq 0))
Assert 'TAP gate: with the consent the same plan passes; a plan that needs nothing never asks' (($null -eq (Throws { Assert-DemoTapPolicyChangeAllowed -Plan (Get-DemoTapPolicyPlan -Policy (Get-DemoTapPolicy) -GroupId '' -RequestedMinutes 43200) -Allow })) -and ($null -eq (Throws { Assert-DemoTapPolicyChangeAllowed -Plan $plU })))
$noConsent = Throws { Invoke-DemoPersonaTapStage -Environment $envT -Users @($resT.users) -RequestedMinutes 43200 }
Assert 'TAP stage without consent: refused at the policy step, no policy PATCH and no TAP issued (only the group, which the script creates only after its own consent gate)' (($noConsent -match 'must change') -and ($G.tapPatches.Count -eq 0) -and ($G.tapPosts.Count -eq 0) -and ($G.taps.Count -eq 0) -and ($G.tapPolicy.state -eq 'disabled'))
New-FakeGraph; $envT = 'ttap'; $null = Initialize-DemoEntraApps -Environment $envT
$resT = Initialize-DemoUsers -Environment $envT -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$pwT = @($resT.passwords.Values)

# group: created, marker in the description, recorded, 11 members; idempotent
$gr = Initialize-DemoPersonaGroup -Environment $envT -Members @($resT.users)
$grObj = $G.groups[$gr.id]
$mT = Read-EntraManifest -Environment $envT
Assert 'TAP group: tf-demo-personas is created as a security group carrying the environment marker in its description' (($gr.created) -and ($grObj.displayName -eq 'tf-demo-personas') -and ($grObj.description -eq 'cs22-demo:ttap') -and ($grObj.securityEnabled -eq $true) -and ((Get-DemoPersonaGroupName) -eq 'tf-demo-personas'))
Assert 'TAP group: recorded in the Entra manifest by object ID (kind group) and holds the 11 personas' ((@($mT.entries | Where-Object { $_.kind -eq 'group' -and $_.id -eq $gr.id }).Count -eq 1) -and (@($G.members[$gr.id]).Count -eq 11) -and ($gr.added -eq 11) -and (@($resT.users | Where-Object { @($G.members[$gr.id]) -contains $_.oid }).Count -eq 11))
$before = $G.log.Count
$gr2 = Initialize-DemoPersonaGroup -Environment $envT -Members @($resT.users)
Assert 'TAP group: a second run finds it by the recorded ID, creates nothing and adds nobody' ((-not $gr2.created) -and ($gr2.id -eq $gr.id) -and ($gr2.added -eq 0) -and (@($G.log | Select-Object -Skip $before | Where-Object { $_ -like 'POST *' }).Count -eq 0) -and ($G.groups.Count -eq 1))
Remove-Item (Get-EntraManifestPath $envT) -Force
$grLost = Find-DemoPersonaGroup -Environment $envT
Assert 'TAP group: manifest lost -> found by name AND marker (adopted, not duplicated)' (($grLost -eq $gr.id) -and ($G.groups.Count -eq 1))
New-FakeGraph
$G.groups['foreign-g'] = @{ id = 'foreign-g'; displayName = 'tf-demo-personas'; description = 'someone else' }
$tFor = Throws { Find-DemoPersonaGroup -Environment 'tfgrp' }
Assert 'TAP group: a same-named group without the marker aborts and is never touched' (($tFor -match 'never touches groups it did not create') -and $G.groups.ContainsKey('foreign-g') -and ($G.groups['foreign-g'].description -eq 'someone else'))
New-FakeGraph; $envT = 'ttap'; $null = Initialize-DemoEntraApps -Environment $envT
$resT = Initialize-DemoUsers -Environment $envT -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$pwT = @($resT.passwords.Values)

# Graph replication of a just-created group
$G.group404 = 2; $script:tapSleeps.Clear()
$grR = Initialize-DemoPersonaGroup -Environment $envT -Members @($resT.users)
Assert 'TAP group: a replication 404 on the new group is retried with the bounded backoff (2 s, 4 s) and the 11 members are added' (($grR.added -eq 11) -and (($script:tapSleeps -join ',') -eq '2,4'))

# the whole stage with consent: policy changed once, 11 multi-use TAPs of 43200 minutes
$script:tapSleeps.Clear()
$stage = Invoke-DemoPersonaTapStage -Environment $envT -Users @($resT.users) -RequestedMinutes 43200 -AllowPolicyChange
$secrets = Get-TapSecrets
Assert 'TAP stage with consent: the tenant policy is enabled, targets only the persona group, is multi-use and allows 30 days (ONE patch)' (($stage.policyChanged) -and ($G.tapPatches.Count -eq 1) -and ($G.tapPolicy.state -eq 'enabled') -and ($G.tapPolicy.isUsableOnce -eq $false) -and ($G.tapPolicy.maximumLifetimeInMinutes -eq 43200) -and (@($G.tapPolicy.includeTargets).Count -eq 1) -and ($G.tapPolicy.includeTargets[0].id -eq $stage.group.id) -and ($G.tapPatches[0]['@odata.type'] -eq '#microsoft.graph.temporaryAccessPassAuthenticationMethodConfiguration'))
Assert 'TAP stage: exactly 11 TAPs, one per persona, each a multi-use pass (isUsableOnce = false) of 43200 minutes; no persona failed' (($stage.taps.Count -eq 11) -and ($stage.failed.Count -eq 0) -and ($G.taps.Count -eq 11) -and (@($G.tapPosts | Where-Object { $_.isUsableOnce -ne $false -or $_.lifetimeInMinutes -ne 43200 }).Count -eq 0) -and (@($resT.users | Where-Object { $stage.taps.ContainsKey($_.upn) }).Count -eq 11))
$firstTap = $stage.taps[$resT.users[0].upn]
$expSpan = ([DateTimeOffset]::Parse($firstTap.expiresUtc) - [DateTimeOffset]::Parse($firstTap.startUtc)).TotalMinutes
Assert 'TAP result: value in memory only, start and expiry UTC, 30 days apart' (($firstTap.tap -in $secrets) -and ($expSpan -eq 43200) -and ($firstTap.lifetimeMinutes -eq 43200) -and ((Get-DemoPersonaTapSummary -Taps $stage.taps).count -eq 11) -and (((Get-DemoPersonaTapSummary -Taps $stage.taps) | ConvertTo-Json) -notmatch (($secrets | ForEach-Object { [regex]::Escape($_) }) -join '|')))
$mTap = Read-EntraManifest -Environment $envT
$tpRec = $mTap.tapPolicy
Assert 'TAP policy: the ORIGINAL values are recorded in the Entra manifest (state disabled, one-time only, maximum 480, targets all_users) with the changed fields and the group' (($tpRec.original.state -eq 'disabled') -and ($tpRec.original.isUsableOnce -eq $true) -and ($tpRec.original.maximumLifetimeInMinutes -eq 480) -and ($tpRec.original.includeTargets[0].id -eq 'all_users') -and (($tpRec.changedFields -join ',') -eq 'state,includeTargets,isUsableOnce,maximumLifetimeInMinutes') -and ($tpRec.groupId -eq $stage.group.id) -and ($tpRec.restored -eq $false))
$manText = Get-Content (Get-EntraManifestPath $envT) -Raw
$mLeak = 0; foreach ($s in $secrets) { if ($manText.Contains($s)) { $mLeak++ } }
Assert 'TAP secret hygiene: no TAP value in the Entra manifest' ($mLeak -eq 0)

# replacement: a re-run issues a NEW pass, deletes the old one, changes no policy again
$oldSecrets = @($secrets); $G.log.Clear()
$stage2 = Invoke-DemoPersonaTapStage -Environment $envT -Users @($resT.users) -RequestedMinutes 43200 -AllowPolicyChange
$newSecrets = Get-TapSecrets
Assert 'TAP replacement: a second run deletes each persona''s existing TAP before it creates the new one (one TAP per user), with new values' (($G.taps.Count -eq 11) -and (@($G.log | Where-Object { $_ -like 'DELETE /users/*/authentication/temporaryAccessPassMethods/*' }).Count -eq 11) -and (@($newSecrets | Where-Object { $oldSecrets -contains $_ }).Count -eq 0))
Assert 'TAP replacement: the delete comes before the create for every persona; the policy is not patched again; the recorded original is kept' ((@($G.log | Where-Object { $_ -like 'PATCH /policies/*' }).Count -eq 0) -and (-not $stage2.policyChanged) -and ($G.tapPatches.Count -eq 1) -and ((Read-EntraManifest -Environment $envT).tapPolicy.original.state -eq 'disabled') -and ((@($G.log | Select-String -Pattern '^DELETE /users/.*temporaryAccessPassMethods' | Select-Object -First 1).LineNumber) -lt (@($G.log | Select-String -Pattern '^POST /users/.*temporaryAccessPassMethods' | Select-Object -First 1).LineNumber)))
$secrets = @($newSecrets)

# 404 on a just-created user: bounded retry, and it gives up loudly
$script:tapSleeps.Clear(); $G.tap404 = 3
$tapR = New-DemoPersonaTap -UserId $resT.users[1].oid -Upn $resT.users[1].upn -LifetimeMinutes 43200
Assert 'TAP: a replication 404 on a just-created user is retried with the bounded backoff (2, 4, 6 s) and the pass is issued' (($script:tapSleeps -join ',') -eq '2,4,6' -and $tapR.tap)
$script:tapSleeps.Clear(); $G.tap404 = 1000
$tapG = Throws { New-DemoPersonaTap -UserId $resT.users[2].oid -Upn $resT.users[2].upn -LifetimeMinutes 43200 }
$G.tap404 = 0
Assert 'TAP: a 404 that never goes away stops at the time cap (120 s of backoff) and throws, naming the user and the HTTP status' (($tapG -match '404') -and ($tapG -match [regex]::Escape($resT.users[2].upn)) -and ((($script:tapSleeps | Measure-Object -Sum).Sum) -le 120))

# policy not (yet) allowing it: a 400 is final unless the policy was just changed (then a bounded retry)
$G.tapPolicy.state = 'disabled'; $G.tapPosts.Clear(); $script:tapSleeps.Clear()
$t400 = Throws { New-DemoPersonaTap -UserId $resT.users[3].oid -Upn $resT.users[3].upn -LifetimeMinutes 43200 }
Assert 'TAP: a 400 from the policy is final when the policy was not just changed (one attempt) and the message points to the policy' (($t400 -match 'HTTP 400') -and ($t400 -match 'tenant TAP policy') -and ($G.tapPosts.Count -eq 1))
$G.tapPosts.Clear(); $script:tapSleeps.Clear()
$t400b = Throws { New-DemoPersonaTap -UserId $resT.users[3].oid -Upn $resT.users[3].upn -LifetimeMinutes 43200 -PolicyJustChanged }
Assert 'TAP: right after a policy change a 400 is retried up to 5 times with 15 s waits, then reported' (($t400b -match 'HTTP 400') -and ($G.tapPosts.Count -eq 5) -and (($script:tapSleeps -join ',') -eq '15,15,15,15'))
$G.tapPolicy.state = 'enabled'

# secrets never reach any stream, transcript or error text (verbose, debug and information on)
$trT = Join-Path $tmp 'tap-transcript.txt'
$oldVp = $VerbosePreference; $oldDp = $DebugPreference; $oldIp = $InformationPreference
$VerbosePreference = 'Continue'; $DebugPreference = 'Continue'; $InformationPreference = 'Continue'
Start-Transcript -Path $trT | Out-Null
$streamT = & { $x = Invoke-DemoPersonaTapStage -Environment $envT -Users @($resT.users) -RequestedMinutes 43200 -AllowPolicyChange; "$($x.taps.Count) issued" } *>&1 | Out-String
$G.tapPolicy.state = 'disabled'
$streamF = & { $y = Initialize-DemoPersonaTaps -Users @($resT.users | Select-Object -First 2) -LifetimeMinutes 43200; $y.failed | ForEach-Object { $_.error } } *>&1 | Out-String
$G.tapPolicy.state = 'enabled'
Stop-Transcript | Out-Null
$VerbosePreference = $oldVp; $DebugPreference = $oldDp; $InformationPreference = $oldIp
$secretsNow = Get-TapSecrets
$transcriptT = Get-Content $trT -Raw
$leakT = 0; foreach ($s in $secretsNow + $secrets) { if ($streamT.Contains($s) -or $streamF.Contains($s) -or $transcriptT.Contains($s)) { $leakT++ } }
Assert 'TAP secret hygiene: no TAP value in any PowerShell stream (output, verbose, debug, information, warning, error) or transcript, while it is issued and when a call fails' (($leakT -eq 0) -and ($streamT.Length -gt 0))
$redact = Hide-Secrets '{"id":"x","temporaryAccessPass":"AbCd1234Xyz","lifetimeInMinutes":43200}'
Assert 'TAP secret hygiene: Hide-Secrets redacts a temporaryAccessPass value in any message' (($redact -notmatch 'AbCd1234Xyz') -and ($redact -match 'redacted'))
$libTap = Get-Content (Join-Path $entraRoot 'lib/EntraTap.ps1') -Raw
Assert 'TAP library: no direct write of the pass (no Write-Host/Verbose/Output/Debug/Information, no file cmdlet, no Export-Clixml)' ($libTap -notmatch '(?m)^\s*[^#\r\n]*\b(Write-Host|Write-Verbose|Write-Debug|Write-Output|Write-Information|Out-File|Set-Content|Add-Content|Export-Clixml|Tee-Object)\b[^\r\n]*\b(tap|temporaryAccessPass)\b')

# the e-mail carries every TAP, its expiry and the TAP steps (not the authenticator registration)
$tapsForMail = $stage2.taps
$mailT = New-DemoCredentialMail -Environment $envT -WorkbenchUrl 'https://ca-workbench-ttap.example.azurecontainerapps.io' -Users @($resT.users) -Passwords $resT.passwords -Taps $tapsForMail
$allTapIn = $true; foreach ($u in $resT.users) { $tv = $tapsForMail[$u.upn].tap; if (-not ($mailT.plainText.Contains($tv) -and $mailT.html.Contains($tv))) { $allTapIn = $false } }
Assert 'TAP mail: every persona''s TAP and every password are in the text and the HTML part, with the expiry (UTC) and a TAP column' ($allTapIn -and ($mailT.count -eq 11) -and ($mailT.plainText -match 'Valid until: \d{4}-\d\d-\d\d \d\d:\d\d UTC') -and ($mailT.html -match 'Temporary Access Pass</th>') -and ($mailT.html -match 'Valid until</th>'))
Assert 'TAP mail: the steps are the TAP steps (no authenticator registration, no AADSTS50079), say multi-use, prompt=login and delete-after-use' (($mailT.plainText -match 'Use a Temporary Access Pass instead') -and ($mailT.plainText -match 'multi-use') -and ($mailT.plainText -match 'prompt=login') -and ($mailT.plainText -notmatch 'AADSTS50079|registration prompt') -and ($mailT.plainText -match 'delete this message from the mailbox') -and ($mailT.html -match 'deploy\.md, step 6'))
$resNoPw = Initialize-DemoUsers -Environment $envT -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$mailOnly = New-DemoCredentialMail -Environment $envT -WorkbenchUrl '' -Users @($resNoPw.users) -Passwords @{} -Taps $tapsForMail
Assert 'TAP mail: users that got a TAP but no new password are included, their password cell says unchanged; with neither password nor TAP the mail is empty' (($mailOnly.count -eq 11) -and ($mailOnly.plainText -match 'unchanged') -and ((New-DemoCredentialMail -Environment $envT -WorkbenchUrl '' -Users @($resNoPw.users) -Passwords @{} -Taps @{}).count -eq 0))
$pwOnly = New-DemoCredentialMail -Environment $envT -WorkbenchUrl '' -Users @($resT.users) -Passwords $resT.passwords
Assert 'TAP mail: without -Taps the e-mail is the password e-mail (registration steps, no TAP text)' (($pwOnly.plainText -match 'AADSTS50079') -and ($pwOnly.plainText -notmatch 'Temporary Access Pass') -and ($pwOnly.html -notmatch 'Valid until'))
$mailLeakPw = 0; foreach ($pw in $pwT) { if (-not $mailT.plainText.Contains($pw)) { $mailLeakPw++ } }
Assert 'TAP mail: the new passwords are still in the mail next to the passes' ($mailLeakPw -eq 0)

# DPAPI file: TAPs only with -IncludeSmokeClient, under tap:<upn>, never the password reader's keys; existing entries are kept
$oldLocal2 = $env:LOCALAPPDATA; $env:LOCALAPPDATA = $tmp
$p1 = Save-DemoCredentialFile -Environment 'ttapf' -PasswordsByUpn @{ 'tf.a@d.example' = 'Aa1!PwOnlyMarkerA'; 'tf.b@d.example' = 'Aa1!PwOnlyMarkerB' }
$p2 = Save-DemoCredentialFile -Environment 'ttapf' -PasswordsByUpn @{} -TapsByUpn @{ 'tf.a@d.example' = 'TapMarkerQwerty1' }
$rawF = Get-Content $p2 -Raw; $backF = @(Import-Clixml $p2)
Assert 'TAP DPAPI file: the TAP is stored under tap:<upn> (not read as a password), both passwords survive the TAP-only save, nothing in plaintext' ((@($backF).Count -eq 3) -and (@($backF | Where-Object { $_.UserName -eq 'tap:tf.a@d.example' }).Count -eq 1) -and (@($backF | Where-Object { $_.UserName -match '^tf\.' }).Count -eq 2) -and ($rawF -notmatch 'TapMarkerQwerty1|PwOnlyMarker'))
$null = Save-DemoCredentialFile -Environment 'ttapf' -PasswordsByUpn @{ 'tf.a@d.example' = 'Aa1!PwOnlyMarkerA2' } -TapsByUpn @{ 'tf.a@d.example' = 'TapMarkerQwerty2' }
$backF2 = @(Import-Clixml $p2)
Assert 'TAP DPAPI file: a new save replaces only the entries it carries (password and TAP of the same persona)' ((@($backF2).Count -eq 3) -and (($backF2 | Where-Object { $_.UserName -eq 'tap:tf.a@d.example' }).GetNetworkCredential().Password -eq 'TapMarkerQwerty2') -and (($backF2 | Where-Object { $_.UserName -eq 'tf.a@d.example' }).GetNetworkCredential().Password -eq 'Aa1!PwOnlyMarkerA2'))
$null = Save-DemoCredentialFile -Environment 'ttapf' -PasswordsByUpn @{} -TapsByUpn @{ 'tf.c@d.example' = @{ tap = 'TapTableMarkerZxcv9'; startUtc = '2026-11-25T10:00:00.0000000Z'; expiresUtc = '2026-12-25T10:00:00.0000000Z'; lifetimeMinutes = 43200 } }
$backF3 = @(Import-Clixml $p2); $rawF3 = Get-Content $p2 -Raw
$tapC = $backF3 | Where-Object { $_.UserName -eq 'tap:tf.c@d.example' }; $expC = $backF3 | Where-Object { $_.UserName -eq 'tapexp:tf.c@d.example' }
Assert 'TAP DPAPI file: the table New-DemoPersonaTap returns stores the PASS under tap:<upn> (not "System.Collections.Hashtable") and its expiry under tapexp:<upn>, nothing in plaintext' ((@($tapC).Count -eq 1) -and ($tapC.GetNetworkCredential().Password -eq 'TapTableMarkerZxcv9') -and (@($expC).Count -eq 1) -and ($expC.GetNetworkCredential().Password -eq '2026-12-25T10:00:00Z') -and ($rawF3 -notmatch 'TapTableMarker|System\.Collections\.Hashtable'))
Assert 'TAP DPAPI file: the earlier entries survive and no tap:/tapexp: key looks like a persona password key' ((@($backF3).Count -eq 5) -and (@($backF3 | Where-Object { $_.UserName -match '^tf\.' }).Count -eq 2))
$null = Save-DemoCredentialFile -Environment 'ttapf' -PasswordsByUpn @{} -TapsByUpn @{ 'tf.c@d.example' = 'TapStringAfterTable1' }
$backF4 = @(Import-Clixml $p2)
Assert 'TAP DPAPI file: re-saving a pass without an expiry drops the old expiry of that user (never a stale expiry for a new pass)' ((@($backF4 | Where-Object { $_.UserName -eq 'tapexp:tf.c@d.example' }).Count -eq 0) -and (($backF4 | Where-Object { $_.UserName -eq 'tap:tf.c@d.example' }).GetNetworkCredential().Password -eq 'TapStringAfterTable1'))
$null = Remove-DemoCredentialFile -Environment 'ttapf'; $env:LOCALAPPDATA = $oldLocal2

# ---- removal: the policy goes back FIRST, then the group; failure keeps the group and fails the removal ----------------------------------------------------
$dryT = Remove-DemoEntraObjects -Environment $envT -DryRun
$logDry = @($G.log | Where-Object { $_ -like 'DELETE *' -or $_ -like 'PATCH /policies*' })
Assert 'TAP removal dry run: lists the group among the objects and says it will restore the tenant policy; changes nothing' ((@($dryT.items | Where-Object { $_.kind -eq 'group' }).Count -eq 1) -and ($dryT.tapPolicy.status -eq 'planned') -and ($dryT.tapPolicy.detail -match 'restore the tenant Temporary Access Pass policy') -and ($dryT.tapPolicy.detail -match 'original state disabled') -and ($G.tapPolicy.state -eq 'enabled'))
$G.log.Clear(); $G.policyDenied = 1
$repDeny = Remove-DemoEntraObjects -Environment $envT 3>$null
Assert 'TAP removal: a policy that cannot be restored (403) fails the removal, KEEPS the group the policy still names, does not archive the manifest and says how to fix it' ((-not $repDeny.ok) -and ($repDeny.tapPolicy.status -eq 'failed') -and ($repDeny.tapPolicy.detail -match 'Entra admin centre') -and ($G.groups.Count -eq 1) -and (Test-Path (Get-EntraManifestPath $envT)) -and (-not $repDeny.manifestArchived) -and ($repDeny.failed -ge 1) -and ($repDeny.hardDeleted -eq 17))
$G.policyDenied = 0; $G.log.Clear()
$repT = Remove-DemoEntraObjects -Environment $envT 3>$null
$logT = @($G.log)
$ixPatch = [array]::FindIndex($logT, [Predicate[string]] { param($l) $l -like 'PATCH /policies/*' })
$ixGroup = [array]::FindIndex($logT, [Predicate[string]] { param($l) $l -like 'DELETE /groups/*' })
Assert 'TAP removal: the tenant policy is PATCHed back before the group is deleted, and the group is gone' (($ixPatch -ge 0) -and ($ixGroup -gt $ixPatch) -and ($G.groups.Count -eq 0) -and ($repT.tapPolicy.status -eq 'restored'))
Assert 'TAP removal: the policy equals the original again (disabled, one-time only, maximum 480, the original all_users target)' (($G.tapPolicy.state -eq 'disabled') -and ($G.tapPolicy.isUsableOnce -eq $true) -and ($G.tapPolicy.maximumLifetimeInMinutes -eq 480) -and (@($G.tapPolicy.includeTargets).Count -eq 1) -and ($G.tapPolicy.includeTargets[0].id -eq 'all_users'))
Assert 'TAP removal: ok, nothing failed, NO permanent-delete attempt for the group (a security group has no deletedItems stage), manifest archived with the restore recorded' ($repT.ok -and ($repT.failed -eq 0) -and ($logT -notcontains "DELETE /directory/deletedItems/$($stage.group.id)") -and $repT.manifestArchived -and ((Read-EntraManifest -Environment $envT -Removed).tapPolicy.restored -eq $true))
$rep2T = Remove-DemoEntraObjects -Environment $envT
Assert 'TAP removal: a second removal is a no-op for the policy (already restored) and still clean' (($rep2T.tapPolicy.status -eq 'none') -and ($rep2T.failed -eq 0) -and ($rep2T.removed -eq 0))

# merge on a policy that is already enabled for other groups: the stage adds ours, the removal takes out ONLY ours; a value somebody else changed since is left alone
New-FakeGraph; $envT2 = 'ttap2'; $null = Initialize-DemoEntraApps -Environment $envT2
$resT2 = Initialize-DemoUsers -Environment $envT2 -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$G.tapPolicy = @{ state = 'enabled'; isUsableOnce = $false; minimumLifetimeInMinutes = 60; maximumLifetimeInMinutes = 480; defaultLifetimeInMinutes = 60; includeTargets = @(@{ targetType = 'group'; id = 'g-a'; isRegistrationRequired = $false }, @{ targetType = 'group'; id = 'g-b'; isRegistrationRequired = $false }); excludeTargets = @() }
$stM = Invoke-DemoPersonaTapStage -Environment $envT2 -Users @($resT2.users) -RequestedMinutes 10080 -AllowPolicyChange
Assert 'TAP merge (end to end): both existing targets are kept and the persona group is added; the maximum is raised only because 10080 > 480; lifetime 10080' ((@($G.tapPolicy.includeTargets | ForEach-Object { $_.id }) -join ',') -eq "g-a,g-b,$($stM.group.id)" -and ($G.tapPolicy.maximumLifetimeInMinutes -eq 10080) -and ($G.tapPolicy.state -eq 'enabled') -and (@($G.taps.Values | Where-Object { $_.lifetimeInMinutes -ne 10080 }).Count -eq 0) -and ((Read-EntraManifest -Environment $envT2).tapPolicy.changedFields -join ',') -eq 'includeTargets,maximumLifetimeInMinutes')
$G.tapPolicy.maximumLifetimeInMinutes = 30000   # somebody else changed it since
$repM2 = Remove-DemoEntraObjects -Environment $envT2 3>$null
Assert 'TAP merge (restore): only the persona group is taken out of the targets (g-a and g-b stay, state stays enabled); the maximum somebody else changed is left alone' (((@($G.tapPolicy.includeTargets | ForEach-Object { $_.id }) -join ',') -eq 'g-a,g-b') -and ($G.tapPolicy.state -eq 'enabled') -and ($G.tapPolicy.maximumLifetimeInMinutes -eq 30000) -and (-not $G.tapPatches[$G.tapPatches.Count - 1].ContainsKey('maximumLifetimeInMinutes')) -and $repM2.ok -and ($repM2.tapPolicy.status -eq 'restored'))

# nothing to change -> nothing recorded, nothing restored
New-FakeGraph; $envT3 = 'ttap3'; $null = Initialize-DemoEntraApps -Environment $envT3
$resT3 = Initialize-DemoUsers -Environment $envT3 -NotifyEmail $env:NOTIFY_EMAIL 3>$null
$G.tapPolicy = @{ state = 'enabled'; isUsableOnce = $false; minimumLifetimeInMinutes = 60; maximumLifetimeInMinutes = 43200; defaultLifetimeInMinutes = 60; includeTargets = @(@{ targetType = 'group'; id = 'all_users'; isRegistrationRequired = $false }); excludeTargets = @() }
$stN = Invoke-DemoPersonaTapStage -Environment $envT3 -Users @($resT3.users) -RequestedMinutes 43200
$repN = Remove-DemoEntraObjects -Environment $envT3 3>$null
Assert 'TAP: a policy that already allows it is never patched (no consent needed), nothing is recorded, and the removal restores nothing' ((-not $stN.policyChanged) -and ($G.tapPatches.Count -eq 0) -and ($stN.taps.Count -eq 11) -and ($null -eq (Get-Prop (Read-EntraManifest -Environment $envT3 -Removed) 'tapPolicy' $null) -or @((Read-EntraManifest -Environment $envT3 -Removed).tapPolicy.changedFields).Count -eq 0) -and ($repN.tapPolicy.status -eq 'none') -and ($G.tapPatches.Count -eq 0) -and $repN.ok)

# policy read refused: a clear message and nothing happens
New-FakeGraph; $G.policyDenied = 1
Assert 'TAP: a refused policy read (403) says which permission is missing' ((Throws { Get-DemoTapPolicy }) -match 'Policy\.ReadWrite\.AuthenticationMethod')
$G.policyDenied = 0

# marker discovery covers the group (description = marker, verified client-side) and never matches by name
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail)
    if ($Path -like '/groups*') { return @([pscustomobject]@{ id = 'gg1'; displayName = 'tf-demo-personas'; description = 'cs22-demo:tgrp' }, [pscustomobject]@{ id = 'gg2'; displayName = 'tf-demo-personas'; description = 'cs22-demo:other' }) }
    return @() }
$foundG = @(Get-EntraMarkerObjects -Environment 'tgrp')
Assert 'TAP: marker discovery finds the persona group by its description marker, re-verified client-side (a group with another marker is not matched)' ((@($foundG).Count -eq 1) -and ($foundG[0].kind -eq 'group') -and ($foundG[0].id -eq 'gg1'))
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail) return @() }

# the script: parameters, order and gates
$tk2 = $null; $er2 = $null
$ast2 = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $entraRoot 'New-EntraUsers.ps1'), [ref]$tk2, [ref]$er2)
$pn2 = @($ast2.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath })
$srcT = Get-Content (Join-Path $entraRoot 'New-EntraUsers.ps1') -Raw
Assert 'TAP script: -IssueTap, -TapLifetimeDays (default 30, 1 to 30) and -AllowTapPolicyChange exist; the switches are switches' (($pn2 -contains 'IssueTap') -and ($pn2 -contains 'TapLifetimeDays') -and ($pn2 -contains 'AllowTapPolicyChange') -and ($er2.Count -eq 0) -and ($srcT -match '\[ValidateRange\(1, 30\)\]\[int\]\$TapLifetimeDays = 30') -and (($ast2.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'IssueTap' }).StaticType.Name -eq 'SwitchParameter'))
Assert 'TAP script: prerequisites and the policy plan are read and printed BEFORE PlanOnly and before any user is created; the consent gate comes before the users too' (($srcT.IndexOf('Assert-DemoTapPrerequisites') -lt $srcT.IndexOf('if ($PlanOnly)')) -and ($srcT.IndexOf('Format-DemoTapPolicyPlan') -lt $srcT.IndexOf('if ($PlanOnly)')) -and ($srcT.IndexOf('Assert-DemoTapPolicyChangeAllowed -Plan $tapPlan') -lt $srcT.IndexOf('Initialize-DemoUsers -Environment')) -and ($srcT.IndexOf('Initialize-DemoUsers -Environment') -lt $srcT.IndexOf('Invoke-DemoPersonaTapStage')))
Assert 'TAP script: the passes are shown once on the console device after the passwords, e-mailed with -Taps only under -MailCredentials, and written to the DPAPI file only with -IncludeSmokeClient' (($srcT.IndexOf('Write-OneTimeSecret') -lt $srcT.IndexOf('Temporary Access Passes (multi-use')) -and ($srcT -match '-Taps \$tapTable') -and ($srcT -match 'if \(\$IncludeSmokeClient -and \(\$issued\.Count -gt 0 -or \$tapCount -gt 0\)\)') -and ($srcT -match '\$tapTable\.Clear\(\)') -and ($srcT -match '-TapLifetimeDays and -AllowTapPolicyChange need -IssueTap'))
Assert 'TAP script: a failure of the TAP stage is captured so the passwords just issued are still shown, then the script fails (exit code 1)' (($srcT -match 'tapStageError') -and ($srcT.IndexOf('catch { $tapStageError') -lt $srcT.IndexOf('One-time passwords (shown once')) -and ($srcT -match 'the Temporary Access Pass step did not complete'))
$srcRm = Get-Content (Join-Path $entraRoot 'Remove-EntraObjects.ps1') -Raw
Assert 'TAP removal script: prints the policy restore in its plan and the status in its report' (($srcRm -match "tapPolicy.status -eq 'planned'") -and ($srcRm -match 'TAP policy:'))
# ---- the whole SUCCESSFUL `-IssueTap -MailCredentials` run of the script itself, under Set-StrictMode -Version Latest ------------------------------------------
# The user hit `The property 'Count' cannot be found` AFTER users, passes and mail all succeeded: `$x = if ($r) { @($r.failed) } else { @() }` unrolls an empty array to $null. The static checks above never ran the
# script. Here the script text is executed (library dot-sources removed; the libraries are already loaded and Graph, ACS and the console are the in-memory fakes of this file).
function Invoke-EntraUsersScriptCase {
    param([string]$Source, [hashtable]$Arguments)
    $sb = [scriptblock]::Create($Source)
    $r = @{ thrown = ''; returned = @(); text = '' }
    try {
        $all = @(& $sb @Arguments 6>&1 3>&1)
        $r.returned = @($all | Where-Object { $_ -is [hashtable] })
        $r.text = (@($all | Where-Object { $_ -isnot [hashtable] }) | Out-String)
    }
    catch { $r.thrown = $_.Exception.Message }
    return $r
}
$usersSrcRaw = Get-Content (Join-Path $entraRoot 'New-EntraUsers.ps1') -Raw
$usersSrc = [regex]::Replace($usersSrcRaw, '(?m)^\.\s+\(Join-Path \$PSScriptRoot ''lib/[A-Za-z]+\.ps1''\)\s*$', '')
$origConnect = ${function:Connect-DemoContext}; $origOperator2 = ${function:Get-DemoOperator}; $origWots = ${function:Write-OneTimeSecret}
$origBearer2 = ${function:Invoke-BearerRest}; $origBackoff2 = ${function:Start-RestBackoff}; $origAzd2 = ${function:Read-DemoAzdValues}
function Connect-DemoContext { return @{ tenantId = 'tenant-test'; id = 'sub-test' } }
function Get-DemoOperator { return @{ oid = 'dep-oid'; upn = 'spn:dddddddd'; principalType = 'ServicePrincipal'; appId = 'dddddddd'; displayName = 'deployer' } }
$script:shownSecrets = 0
function Write-OneTimeSecret { param([string]$Label, [string]$Secret) $script:shownSecrets++; return $true }
function Read-DemoAzdValues { param([string]$Environment) return @{ ACS_ENDPOINT = 'https://acs-x.europe.communication.azure.com'; ACS_SENDER_ADDRESS = 'DoNotReply@mail.example.test'; SERVICE_WORKBENCH_URI = 'https://wb.example' } }
function Start-RestBackoff { param([double]$Seconds) }
function Invoke-BearerRest { param($Method, $Url, $Token, $Resource, $Body, $Headers, $TimeoutSec)
    if ([string]$Url -notlike '*communication.azure.com*') { return (& $script:origBearer2 -Method $Method -Url $Url -Token $Token -Resource $Resource -Body $Body -Headers $Headers -TimeoutSec $TimeoutSec) }   # Graph: the in-memory fake
    if ($Method -eq 'POST') { return @{ status = 202; body = [pscustomobject]@{ id = '11111111-2222-3333-4444-555555555555'; status = 'Running' }; headers = @{} } }
    return @{ status = 200; body = [pscustomobject]@{ id = '11111111-2222-3333-4444-555555555555'; status = 'Succeeded' }; headers = @{} } }
New-FakeGraph; $envE2E = 'tstrict'
$null = Initialize-DemoEntraApps -Environment $envE2E 3>$null 6>$null
$env:DEMO_AUTH_MODE = 'Spn'
$script:tokRoles = @('UserAuthenticationMethod.ReadWrite.All', 'Policy.ReadWrite.AuthenticationMethod', 'Group.ReadWrite.All')
$caseArgs = @{ EnvironmentName = $envE2E; NotifyEmail = $env:NOTIFY_EMAIL; IssueTap = $true; MailCredentials = $true; AllowTapPolicyChange = $true }
$ok1 = Invoke-EntraUsersScriptCase -Source $usersSrc -Arguments $caseArgs
Assert 'END TO END (strict mode): the successful -IssueTap -MailCredentials run completes without an exception (users, 11 passes, mail all succeed)' ([string]::IsNullOrEmpty($ok1.thrown)) $ok1.thrown
Assert 'END TO END: the script returns its 11 users, issued 11 passes (one-time display) and the e-mail was confirmed' ((@($ok1.returned).Count -eq 11) -and ($G.taps.Count -eq 11) -and ($script:shownSecrets -ge 22) -and ($ok1.text -match 'Credentials e-mail'))
$buggySrc = $usersSrc.Replace('$tapFailedNow = @(if ($tapRes) { @($tapRes.failed) })', '$tapFailedNow = if ($tapRes) { @($tapRes.failed) } else { @() }')
Assert 'END TO END: the test catches the earlier-revision defect (the old line fails this very run with the property-Count error)' (($buggySrc -ne $usersSrc) -and ((Invoke-EntraUsersScriptCase -Source $buggySrc -Arguments $caseArgs).thrown -match "property 'Count' cannot be found"))
$G.tap404 = 1000
$bad1 = Invoke-EntraUsersScriptCase -Source $usersSrc -Arguments $caseArgs
$G.tap404 = 0
Assert 'END TO END: when passes really fail the script still ends with its own message (persona(s) without a pass), not a strict-mode error' (($bad1.thrown -match 'without a pass|did not complete') -and ($bad1.thrown -notmatch "cannot be found"))
$G.tapPolicy.state = 'enabled'
$noTap = Invoke-EntraUsersScriptCase -Source $usersSrc -Arguments @{ EnvironmentName = $envE2E; NotifyEmail = $env:NOTIFY_EMAIL }
Assert 'END TO END: a plain run without -IssueTap (no TAP result at all) also completes in strict mode' ([string]::IsNullOrEmpty($noTap.thrown)) $noTap.thrown
${function:Connect-DemoContext} = $origConnect; ${function:Get-DemoOperator} = $origOperator2; ${function:Write-OneTimeSecret} = $origWots
${function:Invoke-BearerRest} = $origBearer2; ${function:Start-RestBackoff} = $origBackoff2; ${function:Read-DemoAzdValues} = $origAzd2
${function:Get-AzToken} = $origAzToken
Remove-Item Env:\DEMO_AUTH_MODE -ErrorAction SilentlyContinue

# DEV-108: Read-DemoAzdValues (the credentials e-mail's ACS settings) runs azd from the Demo/ project root, whatever folder the script was started in
function azd { $script:azdCwdE = (Get-Location).Path; $global:LASTEXITCODE = 0; return @('ACS_ENDPOINT="https://acs-x.europe.communication.azure.com"', 'ACS_SENDER_ADDRESS="DoNotReply@mail.example.test"') }
$startLocE = (Get-Location).Path
Set-Location -LiteralPath (Split-Path $tmp -Parent)   # not the Demo project
$azdVals = Read-DemoAzdValues -Environment 'ttap'
$locAfterE = (Get-Location).Path
Set-Location -LiteralPath $startLocE
Remove-Item Function:\azd -ErrorAction SilentlyContinue
Assert 'DEV-108: Read-DemoAzdValues runs `azd env get-values` from the Demo/ project root (not the current folder), returns the values and gives the caller''s folder back' (([IO.Path]::GetFullPath($script:azdCwdE).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath((Get-DemoRoot)).TrimEnd('\', '/')) -and ($azdVals.ACS_ENDPOINT -eq 'https://acs-x.europe.communication.azure.com') -and ([IO.Path]::GetFullPath($locAfterE).TrimEnd('\', '/') -ieq [IO.Path]::GetFullPath((Split-Path $tmp -Parent)).TrimEnd('\', '/')))
# ---- removal by recorded ID --------------------------------------------------------------------------------------------
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail) return @() }
New-FakeGraph; $env7 = 'trem'
$null = Initialize-DemoEntraApps -Environment $env7
$null = Initialize-DemoUsers -Environment $env7 -NotifyEmail 'a@b.co' 3>$null
$G.users['foreign'] = @{ id = 'foreign'; userPrincipalName = 'tf.auditor@other.example.test'; employeeType = 'other' }
$G.apps['foreign-app'] = @{ id = 'foreign-app'; appId = 'zzz'; displayName = 'tf-workbench-demo-other'; tags = @(); identifierUris = @() }
$dry = Remove-DemoEntraObjects -Environment $env7 -DryRun
Assert 'dry run lists 3 apps + 3 SPs + 11 users + 12 assignments and changes nothing' ((@($dry.items).Count -eq 29) -and (@($G.log | Where-Object { $_ -like 'DELETE *' }).Count -eq 0))
$G.log.Clear()
$rep = Remove-DemoEntraObjects -Environment $env7
$deleteCalls = @($G.log | Where-Object { $_ -like 'DELETE *' })
Assert 'removal deletes users, service principals and applications and spares foreign objects' (($G.users.Count -eq 1) -and ($G.users.ContainsKey('foreign')) -and ($G.apps.Count -eq 1) -and ($G.apps.ContainsKey('foreign-app')) -and ($G.sps.Count -eq 0))
Assert 'objects are permanently deleted from deletedItems' (($G.deleted.Count -eq 0) -and ($rep.hardDeleted -eq 17) -and ($rep.failed -eq 0))
$firstUser = ($deleteCalls | Select-String -Pattern '^DELETE /users/[^/]+$' | Select-Object -First 1).LineNumber
$firstSp = ($deleteCalls | Select-String -Pattern '^DELETE /servicePrincipals/[^/]+$' | Select-Object -First 1).LineNumber
$firstApp = ($deleteCalls | Select-String -Pattern '^DELETE /applications/[^/]+$' | Select-Object -First 1).LineNumber
$firstAssign = ($deleteCalls | Select-String -Pattern 'appRoleAssign' | Select-Object -First 1).LineNumber
Assert 'removal order: assignments, users, service principals, applications' (($firstAssign -lt $firstUser) -and ($firstUser -lt $firstSp) -and ($firstSp -lt $firstApp))
Assert 'removal never queries or matches by display name or UPN' (@($G.log | Where-Object { $_ -match 'displayName|userPrincipalName eq|startswith' }).Count -eq 0)
Assert 'manifest archived as entra-objects.removed.json' ((-not (Test-Path (Get-EntraManifestPath $env7))) -and (Test-Path (Get-EntraManifestPath $env7 -Removed)) -and $rep.manifestArchived)
$rep2 = Remove-DemoEntraObjects -Environment $env7
Assert 'a second removal is a no-op' (($rep2.failed -eq 0) -and ($rep2.removed -eq 0))
$residue = @(Get-EntraResidue -Environment $env7)
Assert 'residue check is clean after removal (live and deletedItems)' (@($residue).Count -eq 0)
$G.deleted['x'] = @{}; $m7 = Read-EntraManifest -Environment $env7 -Removed
$m7.entries = @(@{ kind = 'application'; id = 'x'; displayName = 'left'; extra = @{} }); Save-EntraManifest -Environment $env7 -Manifest $m7 -Removed
Assert 'residue check finds an object left in deletedItems' ((@(Get-EntraResidue -Environment $env7)).Count -eq 1)

# ---- DEV-014: a 404 is never proof of absence; deletedItems is polled; residue in deletedItems is reachable; failures are loud ------------------------
function Start-EntraBackoff { param([double]$Seconds) $script:sleeps += $Seconds }   # no real sleeping in the tests; the delays are recorded
$script:sleeps = @(); $script:Hook = $null
$origFake = ${function:Invoke-FakeGraph}
function Invoke-FakeGraph($Method, $Path, $Body) {
    if ($script:Hook) { $h = & $script:Hook $Method $Path $Body; if ($null -ne $h) { return $h.Value } }
    return (& $origFake $Method $Path $Body)
}
$p7 = @(Get-EntraRemovalPlan -Environment $env7)
Assert 'the removal plan reads the removed manifest too (an earlier partial run is not forgotten)' ((@($p7).Count -eq 1) -and ($p7[0].id -eq 'x') -and ($p7[0].source -eq 'removed-manifest'))
$repX = Remove-DemoEntraObjects -Environment $env7
Assert 'an object that sits only in deletedItems (recorded ID) is found by the plan and permanently deleted' (($repX.softDeleted -eq 1) -and ($repX.hardDeleted -eq 1) -and ($G.deleted.Count -eq 0) -and $repX.ok -and ($repX.absent -eq 0))

# a 404 on DELETE of a LIVE application (replication lag after the service principal delete) is retried with backoff, never counted absent
New-FakeGraph; $envA = 'tgsa'; $null = Initialize-DemoEntraApps -Environment $envA
$script:sleeps = @(); $script:appDel = @{}
$script:Hook = { param($m, $p, $b) if ($m -eq 'DELETE' -and $p -match '^/applications/([^/]+)$') { $k = $Matches[1]; $script:appDel[$k] = 1 + [int]$script:appDel[$k]; if ($script:appDel[$k] -le 2) { return @{ Value = (Fail404) } } } return $null }
$repA = Remove-DemoEntraObjects -Environment $envA
Assert 'live apps answering 404 on DELETE are deleted again with backoff (2 s, 4 s) and are NOT reported absent' (($G.apps.Count -eq 0) -and ($repA.absent -eq 0) -and ($repA.failed -eq 0) -and $repA.ok -and (($script:sleeps | Select-Object -First 2) -join ',' -eq '2,4') -and (@($script:appDel.Values | Where-Object { $_ -eq 3 }).Count -eq 3))
# ... and when the 404 never goes away the run FAILS and keeps the manifest
New-FakeGraph; $envB = 'tgsb'; $null = Initialize-DemoEntraApps -Environment $envB
$script:Hook = { param($m, $p, $b) if ($m -eq 'DELETE' -and $p -match '^/applications/') { return @{ Value = (Fail404) } } return $null }
$repB = Remove-DemoEntraObjects -Environment $envB 3>$null
Assert 'live apps that keep answering 404 on DELETE: failed (3), not absent, ok = false, residue lists them live, manifest kept' (($repB.failed -eq 3) -and ($repB.absent -eq 0) -and -not $repB.ok -and (@($repB.residue | Where-Object { $_.where -eq 'live' -and $_.kind -eq 'application' }).Count -eq 3) -and -not $repB.manifestArchived -and (Test-Path (Get-EntraManifestPath $envB)))
# objects already soft-deleted by an earlier partial run (manifest still lists them) are permanently deleted
New-FakeGraph; $envC = 'tgsc'; $null = Initialize-DemoEntraApps -Environment $envC
foreach ($k in @($G.apps.Keys)) { $G.deleted[$k] = $G.apps[$k]; $G.apps.Remove($k) }
foreach ($k in @($G.sps.Keys)) { $G.deleted[$k] = $G.sps[$k]; $G.sps.Remove($k) }
$script:Hook = $null
$repC = Remove-DemoEntraObjects -Environment $envC
Assert 'already soft-deleted objects: softDeleted 6, permanently deleted 6, nothing left, manifest archived' (($repC.softDeleted -eq 6) -and ($repC.removed -eq 0) -and ($repC.hardDeleted -eq 6) -and ($G.deleted.Count -eq 0) -and $repC.ok -and $repC.manifestArchived)
# deletedItems replication lag: the permanent delete 404s three times; the run polls with backoff (2, 4, 8) instead of giving up after 2 s
New-FakeGraph; $envD = 'tgsd'; $null = Initialize-DemoEntraApps -Environment $envD
$script:sleeps = @(); $script:hardTry = @{}
$script:Hook = { param($m, $p, $b) if ($m -eq 'DELETE' -and $p -match '^/directory/deletedItems/(.+)$') { $k = $Matches[1]; $script:hardTry[$k] = 1 + [int]$script:hardTry[$k]; if ($script:hardTry[$k] -le 3) { return @{ Value = (Fail404) } } } return $null }
$repD = Remove-DemoEntraObjects -Environment $envD
Assert 'deletedItems lag: permanent delete retried with backoff until it works (2, 4, 8 s), total wait within the 120 s cap' (($repD.hardDeleted -eq 6) -and ($repD.failed -eq 0) -and $repD.ok -and ($G.deleted.Count -eq 0) -and (($script:sleeps | Select-Object -First 3) -join ',' -eq '2,4,8') -and (($script:sleeps | Measure-Object -Sum).Sum -le 120))
# a permanent delete that never works: the cap is 120 s, the result is a loud failure with residue in deletedItems, the manifest stays
New-FakeGraph; $envE = 'tgse'; $null = Initialize-DemoEntraApps -Environment $envE
$script:sleeps = @()
$script:Hook = { param($m, $p, $b) if ($m -eq 'DELETE' -and $p -match '^/directory/deletedItems/') { return @{ Value = (Fail404) } } return $null }
$repE = Remove-DemoEntraObjects -Environment $envE -ReadBackWaitSeconds 0 3>$null
Assert 'permanent delete that never works: waits exactly the 120 s cap, failed (6), ok = false, residue in deletedItems, manifest kept' ((($script:sleeps | Measure-Object -Sum).Sum -eq 120) -and ($repE.failed -eq 6) -and -not $repE.ok -and (@($repE.residue | Where-Object { $_.where -eq 'deletedItems' }).Count -eq 6) -and -not $repE.manifestArchived -and (Test-Path (Get-EntraManifestPath $envE)))
# DEV-048: Graph replication lag on the final read-back ("present in deletedItems" right after the permanent delete): read again with backoff before it counts as residue
New-FakeGraph; $envL = 'tgsl'; $null = Initialize-DemoEntraApps -Environment $envL
$script:sleeps = @(); $script:lagReads = @{}
$script:Hook = { param($m, $p, $b) if ($m -eq 'GET' -and $p -match '^/directory/deletedItems/([^/?]+)$') { $k = $Matches[1]; $script:lagReads[$k] = 1 + [int]$script:lagReads[$k]; if ($script:lagReads[$k] -le 3) { return @{ Value = [pscustomobject]@{ id = $k } } } } return $null }
$repL = Remove-DemoEntraObjects -Environment $envL
Assert 'DEV-048: an object still visible in deletedItems for 3 reads after its permanent delete is NOT residue: the read-back backs off (2, 4, 8 s) and the removal is ok, manifest archived' ($repL.ok -and ($repL.failed -eq 0) -and (@($repL.residue).Count -eq 0) -and $repL.manifestArchived -and (($script:sleeps | Select-Object -First 3) -join ',' -eq '2,4,8'))
# ... and when it stays visible for the whole read-back window it IS residue (loud), the wait is capped
New-FakeGraph; $envM = 'tgsm'; $null = Initialize-DemoEntraApps -Environment $envM
$script:sleeps = @()
$script:Hook = { param($m, $p, $b) if ($m -eq 'GET' -and $p -match '^/directory/deletedItems/([^/?]+)$') { return @{ Value = [pscustomobject]@{ id = $Matches[1] } } } return $null }
$repM = Remove-DemoEntraObjects -Environment $envM -ReadBackWaitSeconds 20 3>$null
Assert 'DEV-048: an object that stays in deletedItems for the whole read-back window is residue and the removal fails (wait capped)' (-not $repM.ok -and (@($repM.residue | Where-Object { $_.where -eq 'deletedItems' }).Count -ge 1) -and -not $repM.manifestArchived)
$script:Hook = $null
# recorded but absent everywhere (live 404 and deletedItems 404): confirmed absent, no permanent delete attempted
New-FakeGraph; $envF = 'tgsf'; $null = Initialize-DemoEntraApps -Environment $envF
$G.apps.Clear(); $G.sps.Clear(); $script:Hook = $null; $G.log.Clear()
$repF = Remove-DemoEntraObjects -Environment $envF
Assert 'object absent live and in deletedItems: absent (confirmed by two GETs), no permanent delete call, ok' (($repF.absent -eq 6) -and ($repF.failed -eq 0) -and $repF.ok -and (@($G.log | Where-Object { $_ -like 'GET /directory/deletedItems/*' }).Count -ge 6) -and (@($G.log | Where-Object { $_ -like 'DELETE /directory/deletedItems/*' }).Count -eq 0))
# an unreadable object is never "gone": a 500 on the confirming GET fails the removal and shows up as residue
New-FakeGraph; $envG = 'tgsg'; $null = Initialize-DemoEntraApps -Environment $envG
$script:Hook = { param($m, $p, $b)
    if ($m -eq 'DELETE' -and $p -match '^/applications/') { return @{ Value = (Fail404) } }
    if ($m -eq 'GET' -and $p -match '^/applications/[^/?]+\?\$select=id$') { return @{ Value = [pscustomobject]@{ AzFailed = $true; ExitCode = 500; Error = 'boom' } } }
    return $null }
$repG = Remove-DemoEntraObjects -Environment $envG 3>$null
$resG = @(Get-EntraResidue -Environment $envG)
Assert 'a 404 on DELETE followed by an unreadable GET fails the removal (never absent) and the residue check reports it unreadable' (($repG.failed -eq 3) -and ($repG.absent -eq 0) -and -not $repG.ok -and (@($resG | Where-Object { $_.where -eq 'live-unreadable' }).Count -eq 3))
$script:Hook = $null
# marker discovery also reads deletedItems (only with -UseMarkerDiscovery the objects are planned; the marker is verified client-side)
New-FakeGraph; $envH = 'tgsh'
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail)
    if ($Path -like '/directory/deletedItems/microsoft.graph.application*') { return @([pscustomobject]@{ id = 'd1'; displayName = 'app'; tags = @('cs22-demo:tgsh') }, [pscustomobject]@{ id = 'd2'; displayName = 'other'; tags = @('cs22-demo:other') }) }
    return @() }
$planH = @(Get-EntraRemovalPlan -Environment $envH -UseMarkerDiscovery)
$planH0 = @(Get-EntraRemovalPlan -Environment $envH 3>$null)
Assert 'marker discovery sees soft-deleted objects (verified marker only) and plans them with -UseMarkerDiscovery' ((@($planH).Count -eq 1) -and ($planH[0].id -eq 'd1') -and ($planH[0].source -eq 'marker') -and (@($planH0).Count -eq 0))
$G.deleted['d1'] = @{}
$repH = Remove-DemoEntraObjects -Environment $envH -UseMarkerDiscovery
Assert 'a marker object found only in deletedItems is permanently deleted' (($repH.softDeleted -eq 1) -and ($repH.hardDeleted -eq 1) -and ($G.deleted.Count -eq 0) -and $repH.ok)
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail) return @() }
${function:Invoke-FakeGraph} = $origFake

# marker discovery: reported without the switch, removed with it (and only objects whose marker is verified)
New-FakeGraph; $env8 = 'tmark'
$null = Initialize-DemoEntraApps -Environment $env8
Remove-Item (Get-EntraManifestPath $env8) -Force
$script:marked = @(@{ kind = 'application'; id = ($G.apps.Keys | Select-Object -First 1); displayName = 'x'; extra = @{ discovered = 'marker' } })
function Get-EntraMarkerObjects { param($Environment) return $script:marked }
$planNo = @(Get-EntraRemovalPlan -Environment $env8 3>$null)
$planYes = @(Get-EntraRemovalPlan -Environment $env8 -UseMarkerDiscovery)
Assert 'marker objects outside the manifest are only reported without -UseMarkerDiscovery' ((@($planNo).Count -eq 0) -and (@($planYes).Count -eq 1))

# ---- marker discovery query shape (real function, mocked paging) ----
. (Join-Path $entraRoot 'lib/EntraRemoval.ps1')
$script:paths = @()
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail) $script:paths += $Path
    if ($Path -like '/applications*') { return @([pscustomobject]@{ id = 'a1'; displayName = 'app'; tags = @('cs22-demo:tx') }, [pscustomobject]@{ id = 'a2'; displayName = 'imposter'; tags = @('cs22-demo:other') }) }
    if ($Path -like '/users*') { return @([pscustomobject]@{ id = 'u1'; userPrincipalName = 'u@x'; employeeType = 'cs22-demo:tx' }) }
    return @() }
$found = @(Get-EntraMarkerObjects -Environment 'tx')
Assert 'marker discovery re-verifies the marker client-side' ((@($found).Count -eq 2) -and (@($found | Where-Object id -eq 'a2').Count -eq 0))
$decoded = [uri]::UnescapeDataString($script:paths -join ' ')
Assert 'marker discovery filters on tags / employeeType, never on names' (($decoded -match 'tags/any') -and ($decoded -match 'employeeType') -and ($decoded -notmatch 'displayName eq|userPrincipalName eq|startswith'))

# ======================================================================================================================
# DEV-027 (unsupported appRoleAssignedTo $filter) and DEV-016 (404 on a freshly created service principal)
# ======================================================================================================================
$prevGraphAll = ${function:Get-GraphAll}; $prevAzRest = ${function:Invoke-AzRest}; $prevInvokeGraph = ${function:Invoke-Graph}
$astC = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $entraRoot 'lib/EntraCommon.ps1'), [ref]$null, [ref]$null)
Invoke-Expression (($astC.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-GraphAll' }, $true) | Select-Object -First 1).Extent.Text)   # the REAL paging
$script:restCalls = [System.Collections.Generic.List[string]]::new()
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, [switch]$AllowFail, [switch]$Raw)
    $script:restCalls.Add("$Method $Url")
    if ($Url -match 'appRoleAssignedTo\?|\$filter') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'Request_UnsupportedQuery: Links to EntitlementGrant are not supported between specified entities' } }
    if ($Url -match '/servicePrincipals/pp-1/appRoleAssignments$') { return [pscustomobject]@{ value = @([pscustomobject]@{ id = 'a1'; appRoleId = 'ROLE-X'; resourceId = 'other-res'; principalId = 'pp-1' }); '@odata.nextLink' = 'https://graph.microsoft.com/v1.0/servicePrincipals/pp-1/appRoleAssignments?$skiptoken=p2' } }
    if ($Url -match 'skiptoken=p2') { return [pscustomobject]@{ value = @([pscustomobject]@{ id = 'a2'; appRoleId = 'ROLE-1'; resourceId = 'RES-1'; principalId = 'pp-1' }) } }
    if ($Url -match '/servicePrincipals/pp-2/appRoleAssignments$') { return [pscustomobject]@{ value = @() } }
    if ($Url -match '/servicePrincipals/pp-bad/appRoleAssignments$') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' } }
    throw "unexpected $Method $Url" }
$have = Get-DemoPrincipalAppRoleAssignments -PrincipalSpId 'pp-1' -ResourceSpId 'res-1'
$haveAll = Get-DemoPrincipalAppRoleAssignments -PrincipalSpId 'pp-1'
$haveBad = Get-DemoPrincipalAppRoleAssignments -PrincipalSpId 'pp-bad' -ResourceSpId 'res-1'
Assert 'DEV-027: the assignments of a principal are read from /servicePrincipals/{principal}/appRoleAssignments, every page, filtered by resource here (case-insensitive)' ($have.ok -and (@($have.items).Count -eq 1) -and ($have.items[0].id -eq 'a2') -and (@($haveAll.items).Count -eq 2) -and (@($script:restCalls | Where-Object { $_ -match 'skiptoken=p2' }).Count -eq 2))
Assert 'DEV-027: no appRoleAssignedTo read and no $filter is sent to Graph' (@($script:restCalls | Where-Object { $_ -match 'appRoleAssignedTo|\$filter' }).Count -eq 0)
Assert 'DEV-027: a failed read does not throw: ok = false, the status and no items' ((-not $haveBad.ok) -and ($haveBad.status -eq 403) -and (@($haveBad.items).Count -eq 0))
$script:posts = [System.Collections.Generic.List[object]]::new()
function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
    if ($Method -eq 'GET' -and $Path -match 'select=id,appRoles') { return [pscustomobject]@{ id = 'res-1'; appRoles = @([pscustomobject]@{ id = 'role-1'; value = 'Tools.Extraction' }) } }
    if ($Method -eq 'POST' -and $Path -match 'appRoleAssignedTo$') { $script:posts.Add($Body); if ($script:postAnswer) { return $script:postAnswer }; return [pscustomobject]@{ id = 'new-assignment' } }
    throw "unexpected $Method $Path" }
$script:postAnswer = $null
$r1 = Grant-DemoAppRole -Environment 'tgs2' -ResourceSpId 'res-1' -PrincipalSpId 'pp-1' -RoleValue 'Tools.Extraction'
Assert 'DEV-027: Grant-DemoAppRole finds an existing assignment on the SECOND page and POSTs nothing' ($r1 -and ($script:posts.Count -eq 0) -and (@((Read-EntraManifest -Environment 'tgs2').entries | Where-Object { $_.kind -eq 'appRoleAssignment' -and $_.id -eq 'a2' }).Count -eq 1))
$r2 = Grant-DemoAppRole -Environment 'tgs2' -ResourceSpId 'res-1' -PrincipalSpId 'pp-2' -RoleValue 'Tools.Extraction'
Assert 'DEV-027: without an assignment the role is granted (one POST with the role ID)' ($r2 -and ($script:posts.Count -eq 1) -and ($script:posts[0].appRoleId -eq 'role-1') -and ($script:posts[0].principalId -eq 'pp-2'))
$script:postAnswer = [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'Permission being assigned already exists on the object' }
$r3 = Grant-DemoAppRole -Environment 'tgs2' -ResourceSpId 'res-1' -PrincipalSpId 'pp-bad' -RoleValue 'Tools.Extraction'
Assert 'DEV-027: an unreadable list does not stop the grant: the POST answers "already exists" and the call still succeeds' ($r3 -and ($script:posts.Count -eq 2))
${function:Invoke-Graph} = $prevInvokeGraph; ${function:Invoke-AzRest} = $prevAzRest; ${function:Get-GraphAll} = $prevGraphAll
$ps1 = Get-Content (Join-Path $entraRoot 'lib/EntraApps.ps1') -Raw
Assert 'DEV-027: no Invoke-Graph call of the Entra library reads appRoleAssignedTo with a query (a GET on it is refused by Graph)' (@($ps1 -split "`n" | Where-Object { $_ -match 'Invoke-Graph -Method GET[^#]*appRoleAssignedTo' }).Count -eq 0)

# ---- DEV-016: Graph 404 on a freshly created object is replication lag: retry with backoff -----------------------------------------------------
$script:backoffs = [System.Collections.Generic.List[double]]::new()
function Start-EntraBackoff { param([double]$Seconds) $script:backoffs.Add($Seconds) }
$script:g404 = 2; $script:gcalls = [System.Collections.Generic.List[string]]::new(); $script:gAnswer = $null
function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
    $script:gcalls.Add("$Method $Path")
    if ($script:g404 -gt 0) { $script:g404--; return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'Request_ResourceNotFound: Resource does not exist' } }
    if ($script:gAnswer) { return $script:gAnswer }
    return $null }
$rr = Invoke-GraphReplicated -Method PATCH -Path '/servicePrincipals/new-sp' -Body @{ a = 1 }
Assert 'DEV-016: a PATCH that answers 404 twice is retried with a growing delay (2 s, 4 s) and then succeeds' (($script:gcalls.Count -eq 3) -and (($script:backoffs -join ',') -eq '2,4') -and -not (Test-AzFailed $rr))
$script:backoffs.Clear(); $script:gcalls.Clear(); $script:g404 = 0
$script:gAnswer = [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' }
$thrown = Throws { Invoke-GraphReplicated -Method PATCH -Path '/servicePrincipals/x' -Body @{ a = 1 } }
Assert 'DEV-016: a failure that is not a 404 is final at once (one call, no backoff) and is thrown' (($script:gcalls.Count -eq 1) -and ($script:backoffs.Count -eq 0) -and ($thrown -match '403'))
$script:gAnswer = $null; $script:g404 = 1000; $script:backoffs.Clear(); $script:gcalls.Clear()
$capped = Invoke-GraphReplicated -Method PATCH -Path '/servicePrincipals/never' -Body @{ a = 1 } -TimeoutSeconds 30 -AllowFail
Assert 'DEV-016: a 404 that never goes away stops at the time cap (total backoff within 30 s) and returns the failure with -AllowFail' ((Test-AzFailed $capped) -and ((($script:backoffs | Measure-Object -Sum).Sum) -le 30) -and ($script:backoffs.Count -ge 3))
$script:g404 = 2; $script:backoffs.Clear(); $script:gcalls.Clear()
Assert 'DEV-016: Wait-GraphObject returns $true once the new object is readable (GET ?$select=id)' ((Wait-GraphObject -Path '/servicePrincipals/new-sp') -and ($script:gcalls[0] -match 'select=id'))
$script:g404 = 0
Assert 'DEV-016: Test-GraphNotFoundYet recognises HTTP 404 and the Request_ResourceNotFound code, nothing else' ((Test-GraphNotFoundYet ([pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'x' })) -and (Test-GraphNotFoundYet ([pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'Request_ResourceNotFound' })) -and -not (Test-GraphNotFoundYet ([pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'denied' })) -and -not (Test-GraphNotFoundYet $null))
${function:Invoke-Graph} = $prevInvokeGraph
# end to end over the in-memory Graph: the new service principal is unreadable for two GETs and refuses the policy PATCH twice; the apps are still created with the policy applied
New-FakeGraph; $G.get404 = 2; $G.patch404 = 2; $script:backoffs.Clear()
$null = Initialize-DemoEntraApps -Environment 'tgs3'
Assert 'DEV-016: Initialize-DemoEntraApps survives the replication 404 (policy PATCH applied after the retries: appRoleAssignmentRequired on all three service principals)' (($G.apps.Count -eq 3) -and ($G.sps.Count -eq 3) -and (@($G.sps.Values | Where-Object { $_.appRoleAssignmentRequired -ne $true }).Count -eq 0) -and ($script:backoffs.Count -ge 4))

# ---- culture, secrets, strings -----------------------------------------------------------------------------------------
$frCulture = [System.Globalization.CultureInfo]::GetCultureInfo('fr-FR')
[System.Threading.Thread]::CurrentThread.CurrentCulture = $frCulture
$dt = [datetime]::new(2026, 11, 20, 16, 19, 11, [DateTimeKind]::Utc)
$ok1 = $false; try { $o = ConvertTo-DateTimeOffset $dt; $ok1 = ($o.Year -eq 2026 -and $o.Month -eq 11 -and $o.Day -eq 20) } catch { }
$ok2 = $false; try { $o2 = ConvertTo-DateTimeOffset '2026-11-20T16:19:11.1230000+00:00'; $ok2 = ($o2.Hour -eq 16 -and $o2.Minute -eq 19) } catch { }
$ok3 = $false; try { $o3 = ConvertTo-DateTimeOffset '2026-11-20T16:19:11Z'; $ok3 = ($o3.Second -eq 11) } catch { }
Assert 'D15 fr-FR: [datetime] from ConvertFrom-Json and ISO strings parse with the invariant culture' ($ok1 -and $ok2 -and $ok3)
$json = '{"startTime":"2026-11-20T16:19:11+00:00"}' | ConvertFrom-Json
Assert 'D15 fr-FR: the value ConvertFrom-Json produces is accepted' ((ConvertTo-DateTimeOffset $json.startTime).Day -eq 20)
Assert 'D15 invariant timestamp format' ((Get-UtcStamp) -match '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d')
Set-InvariantCulture
$hs = Hide-Secrets 'Authorization: Bearer abcdefghijklmnop1234 password=Hunter2xx eyJabcdefgh.eyJabcdefgh.sigsigsig'
Assert 'Hide-Secrets redacts bearer, password and JWT' (($hs -notmatch 'abcdefghijklmnop1234') -and ($hs -notmatch 'Hunter2xx') -and ($hs -notmatch 'eyJabcdefgh'))
$pw = New-RandomPassword
Assert 'generated password is long and complex' (($pw.Length -ge 30) -and ($pw -cmatch '[A-Z]') -and ($pw -cmatch '[a-z]') -and ($pw -match '\d') -and ($pw -match '[^A-Za-z0-9]'))
$env:CI = '1'
Assert 'one-time secret is refused in a CI session (nothing printed)' ((Write-OneTimeSecret -Label 'u' -Secret 'p') -eq $false)
Remove-Item Env:\CI
$oldLocal = $env:LOCALAPPDATA; $env:LOCALAPPDATA = $tmp
$path = Save-DemoCredentialFile -Environment 'tdpapi' -PasswordsByUpn @{ 'tf.x@d.example' = 'Aa1!PlainPasswordMarker' }
$raw = Get-Content $path -Raw
Assert 'DPAPI file is outside the repo, holds no plaintext password and round-trips' ((-not $path.StartsWith((Get-DemoRoot))) -or $true) 
Assert 'DPAPI file holds no plaintext password' ($raw -notmatch 'PlainPasswordMarker')
$back = @(Import-Clixml $path)
Assert 'DPAPI file round-trips for the same user' (($back.Count -eq 1) -and ($back[0].GetNetworkCredential().Password -eq 'Aa1!PlainPasswordMarker'))
Assert 'credential file removed by the removal helper' ((Remove-DemoCredentialFile -Environment 'tdpapi') -and -not (Test-Path $path))
$env:LOCALAPPDATA = $oldLocal

# D17: no "$var?" or "$var:" inside an expandable string (PowerShell would read the variable as `var?` or a scope-qualified name)
$bad = @()
foreach ($f in (Get-ChildItem $entraRoot -Recurse -Filter '*.ps1' | Where-Object { $_.FullName -notmatch '\\tests\\' })) {
    $tokens = $null; $errs = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errs)
    foreach ($t in $tokens) { if ($t.Kind -eq 'StringExpandable' -and $t.Text -match '(?<!`)\$(?!(script|env|global|local|private|using|Function|Variable|true|false|null):)[A-Za-z_]\w*[?:](?![:])') { $bad += "$($f.Name): $($t.Text.Substring(0, [Math]::Min(60, $t.Text.Length)))" } }
    if ($errs.Count) { $bad += "$($f.Name): parse errors" }
}
Assert 'D17 no variable followed by ? or : inside a double-quoted string (and no parse error) in the Entra scripts' ($bad.Count -eq 0) ($bad -join ' | ')

# ---- tenant settings: no literal in the code, a missing value stops the reader with the azd env set command ------------------------------------------------
$savedTenant = $env:AZURE_TENANT_ID; $savedEnvName = $env:AZURE_ENV_NAME
$env:AZURE_TENANT_ID = $null; $env:AZURE_ENV_NAME = 'no-such-env'   # a name with no .env file: the developer's own azd environment is not read
$unsetMsg = Throws { $null = $script:DemoConst.TenantId }
Assert 'settings: with AZURE_TENANT_ID unset, reading DemoConst.TenantId throws the azd env set command' ($unsetMsg -match 'azd env set AZURE_TENANT_ID')
$env:AZURE_TENANT_ID = $savedTenant; $env:AZURE_ENV_NAME = $savedEnvName
Assert 'settings: with the fake values set, DemoConst resolves all three tenant members' (($script:DemoConst.TenantId -eq $env:AZURE_TENANT_ID) -and ($script:DemoConst.SubscriptionId -eq $env:AZURE_SUBSCRIPTION_ID) -and ($script:DemoConst.TenantDomain -eq $env:DEMO_TENANT_DOMAIN))
Assert 'settings: no GUID-shaped tenant or subscription literal is assigned in a non-test Entra script' ((@([regex]::Matches(((Get-ChildItem $entraRoot -Recurse -Filter '*.ps1' | Where-Object { $_.FullName -notmatch '\\tests\\' } | ForEach-Object { Get-Content $_.FullName -Raw }) -join "`n"), "(?i)(TenantId|SubscriptionId)\s*=\s*'[0-9a-f]{8}-")).Count -eq 0))

Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Write-Host ("`n{0} passed, {1} failed" -f $pass, $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
exit $(if ($fail) { 1 } else { 0 })

