#requires -Version 7.0
<#
.SYNOPSIS
    Entra helpers for the CS22 probes: rights check (PR-01), throwaway app registrations, probe user, app-role grants.
.DESCRIPTION
    Dot-source after ProbeCommon.ps1. Every object created is tagged `cs22-probe:<runId>` (apps and service principals: `tags`;
    user: `employeeType`) and its object ID is appended to the gitignored manifest (security S7). Removal works from those IDs only
    (Remove-ProbeResources.ps1); nothing here matches by display name or UPN prefix to DELETE anything.
    Passwords are generated at run time and kept only in a DPAPI-protected file under %LOCALAPPDATA%\cs22-probe (never in Key Vault, the repo, out/ or a log).
#>
Set-StrictMode -Version Latest

$script:WorkbenchRoles = @(
    @{ value = 'TradeOps.Officer'; name = 'Trade operations officer' }, @{ value = 'Examiner'; name = 'Document examiner' },
    @{ value = 'ExamTeamLead'; name = 'Examination team lead' }, @{ value = 'HeadTradeOps'; name = 'Head of trade operations' },
    @{ value = 'ShariaBoard'; name = 'Sharia board member' }, @{ value = 'Compliance.Officer'; name = 'Compliance officer' },
    @{ value = 'SecondApprover'; name = 'Second approver' }, @{ value = 'PaymentsOps'; name = 'Payments operations officer' },
    @{ value = 'Auditor.ReadOnly'; name = 'Internal / Sharia auditor' }, @{ value = 'RelationshipManager'; name = 'Relationship manager' },
    @{ value = 'ModelOwner'; name = 'Model owner' }
)
$script:ToolsRoles = 'Tools.Extraction', 'Tools.Examination', 'Tools.Sharia', 'Tools.Screening', 'Tools.Release', 'Tools.Supervisor'
$script:SvcRoles = 'Svc.Apim', 'Svc.Adapters', 'Svc.Workflow', 'Svc.Workbench', 'Svc.Approval', 'Svc.Docs'

function Get-ProbeMarker { return "$($script:Const.Marker):$(Get-StateValue 'runId')" }

function Test-EntraRights {
    <# PR-01 (read-only): can the operator create users and app registrations and assign app roles, and create Azure role assignments? #>
    $evidence = @{}
    $roles = Invoke-Graph -Method GET -Path '/me/transitiveMemberOf/microsoft.graph.directoryRole?$select=displayName,roleTemplateId' -AllowFail -Headers @('ConsistencyLevel=eventual')
    $names = @()
    if (-not (Test-AzFailed $roles)) { $names = @($roles.value | ForEach-Object { $_.displayName }) }
    $evidence.directoryRoles = $names
    $appCapable = [bool]($names | Where-Object { $_ -in @('Global Administrator', 'Application Administrator', 'Cloud Application Administrator') })
    $userCapable = [bool]($names | Where-Object { $_ -in @('Global Administrator', 'User Administrator') })
    $evidence.canCreateAppRegistrations = $appCapable
    $evidence.canCreateUsers = $userCapable
    $evidence.canAssignAppRoles = [bool]($names | Where-Object { $_ -in @('Global Administrator', 'Application Administrator', 'Cloud Application Administrator', 'Privileged Role Administrator') })
    # Tenants may also allow any member to register apps (default). Report that, do not assume it.
    # D1 (G0 report): Graph returns /policies/authorizationPolicy as a SINGLE object (no `value` array); a plain `.value` throws under StrictMode. Read both shapes with Get-Prop.
    $authz = Invoke-Graph -Method GET -Path '/policies/authorizationPolicy?$select=defaultUserRolePermissions' -AllowFail
    if (-not (Test-AzFailed $authz)) {
        $items = Get-Prop $authz 'value'
        $policy = if ($items) { @($items)[0] } else { $authz }
        $evidence.membersMayRegisterApps = Get-Prop (Get-Prop $policy 'defaultUserRolePermissions') 'allowedToCreateApps'
    }
    else { $evidence.membersMayRegisterApps = "unreadable: $($authz.Error)" }
    $subRoles = Invoke-Az -ArgList @('role', 'assignment', 'list', '--assignee', (Get-StateValue 'operator.oid'), '--include-inherited', '--all', '--query', "[?contains(scope,'$($script:Const.SubscriptionId)') || scope=='/'].roleDefinitionName", '-o', 'json') -AllowFail
    $evidence.azureRoles = if (Test-AzFailed $subRoles) { @("unreadable: $($subRoles.Error)") } else { @($subRoles | Sort-Object -Unique) }
    $evidence.canCreateRoleAssignments = [bool]($evidence.azureRoles | Where-Object { $_ -in @('Owner', 'User Access Administrator', 'Role Based Access Control Administrator') })
    $evidence.canDeployAtSubscription = [bool]($evidence.azureRoles | Where-Object { $_ -in @('Owner', 'Contributor') })
    $evidence.note = 'Directory-role membership is a read-only heuristic; the creation steps of the provisioning stage are the proof. PIM-eligible (not active) roles do not show here.'
    return $evidence
}

function Get-TenantVerifiedDomain {
    $d = Invoke-Graph -Method GET -Path '/domains?$select=id,isDefault,isVerified' -AllowFail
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

function Assert-NoExistingApp {
    param([string]$DisplayName, [string[]]$IdentifierUris)
    $f = [uri]::EscapeDataString("displayName eq '$DisplayName'")
    $e = Invoke-Graph -Method GET -Path "/applications?`$filter=$f&`$select=id,appId,displayName"
    if (@($e.value).Count -gt 0) { throw "ABORT: an application named '$DisplayName' already exists in the shared tenant. The probe never touches or reuses existing objects. Remove it deliberately (not by this script) or rename the probe app." }
    foreach ($u in $IdentifierUris) {
        $f2 = [uri]::EscapeDataString("identifierUris/any(x:x eq '$u')")
        $e2 = Invoke-Graph -Method GET -Path "/applications?`$filter=$f2&`$select=id,displayName" -AllowFail -Headers @('ConsistencyLevel=eventual')
        if (-not (Test-AzFailed $e2) -and @($e2.value).Count -gt 0) { throw "ABORT: identifier URI $u is already used by '$($e2.value[0].displayName)'." }
    }
}

function New-ProbeApplication {
    <#
    .SYNOPSIS Creates an app registration and its service principal; records both IDs in the manifest. Tries the planned identifier URI first,
              then the tenant-qualified form (api://<tenantId>/name) if the tenant's app policy rejects the plain api:// form.
    #>
    param(
        [Parameter(Mandatory)][string]$DisplayName,
        [string]$IdentifierName,   # e.g. tf-agent-tools-demo (omit for the public client)
        [Parameter(Mandatory)][hashtable]$Body
    )
    $tenantId = Get-StateValue 'tenantId'
    $candidates = @()
    if ($IdentifierName) { $candidates = @("api://$IdentifierName", "api://$tenantId/$IdentifierName") }
    Assert-NoExistingApp -DisplayName $DisplayName -IdentifierUris $candidates
    $marker = Get-ProbeMarker
    $Body.displayName = $DisplayName
    $Body.signInAudience = 'AzureADMyOrg'
    $Body.tags = @($marker)
    $Body.notes = "CS22 phase-0 probe object ($marker). Safe to delete after probes; removed by Remove-ProbeResources.ps1 by object ID."
    $created = $null; $usedUri = $null; $errors = @()
    if ($candidates.Count -eq 0) { $created = Invoke-Graph -Method POST -Path '/applications' -Body $Body }
    else {
        foreach ($uri in $candidates) {
            $Body.identifierUris = @($uri)
            $r = Invoke-Graph -Method POST -Path '/applications' -Body $Body -AllowFail
            if (-not (Test-AzFailed $r)) { $created = $r; $usedUri = $uri; break }
            $errors += (Hide-Secrets $r.Error)
            if ($r.Error -notmatch '(?i)identifier|verified domain|HostNameNotOnVerifiedDomain|ApplicationIdUri|uri') { break }
        }
    }
    if (-not $created) { throw "Creating application '$DisplayName' failed: $($errors -join ' | ')" }
    Add-ManifestEntry -Kind application -Id $created.id -DisplayName $DisplayName -Extra @{ appId = $created.appId; identifierUri = $usedUri }
    $sp = Invoke-Graph -Method POST -Path '/servicePrincipals' -Body @{ appId = $created.appId; tags = @($marker, 'WindowsAzureActiveDirectoryIntegratedApp') }
    Add-ManifestEntry -Kind servicePrincipal -Id $sp.id -DisplayName $DisplayName -Extra @{ appId = $created.appId }
    return @{ objectId = $created.id; appId = $created.appId; spId = $sp.id; identifierUri = $usedUri; usedFallbackUri = ($usedUri -and $usedUri -ne $candidates[0]) }
}

function New-ProbeEntraApps {
    <# Creates the smoke client, the three audience apps (Details section 3) and records IDs in state. Idempotent per run through state. #>
    if (Get-StateValue 'entra.toolsAppId') { Write-Step 'Entra apps already created in this run; reusing recorded IDs.'; return }
    $tenantId = Get-StateValue 'tenantId'
    $newId = { [guid]::NewGuid().ToString() }

    Write-Step 'Creating probe app registration tf-demo-smoke (public client; PR-09).'
    $smoke = New-ProbeApplication -DisplayName 'tf-demo-smoke' -Body @{
        isFallbackPublicClient = $true
        publicClient = @{ redirectUris = @('http://localhost') }
    }

    Write-Step 'Creating probe app registration tf-workbench-demo (11 User roles, access_as_user scope, auth_time optional claim).'
    $scopeId = & $newId
    $wbRoles = @($script:WorkbenchRoles | ForEach-Object { @{ allowedMemberTypes = @('User'); displayName = $_.name; description = "Probe copy of persona role $($_.value)"; isEnabled = $true; value = $_.value; id = (& $newId) } })
    $wb = New-ProbeApplication -DisplayName 'tf-workbench-demo' -IdentifierName 'tf-workbench-demo' -Body @{
        api = @{
            requestedAccessTokenVersion = 2
            oauth2PermissionScopes = @(@{ id = $scopeId; adminConsentDisplayName = 'Access the demo workbench'; adminConsentDescription = 'Probe scope'; userConsentDisplayName = 'Access the demo workbench'; userConsentDescription = 'Probe scope'; isEnabled = $true; type = 'User'; value = 'access_as_user' })
            preAuthorizedApplications = @(@{ appId = $smoke.appId; delegatedPermissionIds = @($scopeId) })
        }
        appRoles = $wbRoles
        optionalClaims = @{ accessToken = @(@{ name = 'auth_time'; essential = $false }); idToken = @(@{ name = 'auth_time'; essential = $false }) }
    }

    Write-Step 'Creating probe app registration tf-agent-tools-demo (6 Tools.* application roles; pack identity file shape, v2 tokens).'
    $toolsRoles = @($script:ToolsRoles | ForEach-Object { @{ allowedMemberTypes = @('Application'); displayName = $_; description = "Probe copy of $_"; isEnabled = $true; value = $_; id = (& $newId) } })
    $tools = New-ProbeApplication -DisplayName 'tf-agent-tools-demo' -IdentifierName 'tf-agent-tools-demo' -Body @{ api = @{ requestedAccessTokenVersion = 2 }; appRoles = $toolsRoles }

    Write-Step 'Creating probe app registration tf-platform-demo (6 Svc.* application roles).'
    $svcRoles = @($script:SvcRoles | ForEach-Object { @{ allowedMemberTypes = @('Application'); displayName = $_; description = "Probe copy of $_"; isEnabled = $true; value = $_; id = (& $newId) } })
    $plat = New-ProbeApplication -DisplayName 'tf-platform-demo' -IdentifierName 'tf-platform-demo' -Body @{ api = @{ requestedAccessTokenVersion = 2 }; appRoles = $svcRoles }

    # The planned sign-in policy has appRoleAssignmentRequired=true; the probe leaves it false on the workbench SP only so the operator can run the
    # interactive prompt=login test with their own account (labelled deviation, probe-only). Tools and platform SPs keep it true.
    $null = Invoke-Graph -Method PATCH -Path "/servicePrincipals/$($wb.spId)" -Body @{ appRoleAssignmentRequired = $false }
    $null = Invoke-Graph -Method PATCH -Path "/servicePrincipals/$($tools.spId)" -Body @{ appRoleAssignmentRequired = $true }
    $null = Invoke-Graph -Method PATCH -Path "/servicePrincipals/$($plat.spId)" -Body @{ appRoleAssignmentRequired = $true }

    foreach ($pair in @(@('smoke', $smoke), @('workbench', $wb), @('tools', $tools), @('platform', $plat))) {
        Set-StateValue -Path "entra.$($pair[0])AppId" -Value $pair[1].appId
        Set-StateValue -Path "entra.$($pair[0])ObjectId" -Value $pair[1].objectId
        Set-StateValue -Path "entra.$($pair[0])SpId" -Value $pair[1].spId
        if ($pair[1].identifierUri) { Set-StateValue -Path "entra.$($pair[0])Audience" -Value $pair[1].identifierUri }
    }
    Set-StateValue -Path 'entra.workbenchScopeId' -Value $scopeId
    Set-StateValue -Path 'entra.usedTenantQualifiedAudience' -Value ([bool]($wb.usedFallbackUri -or $tools.usedFallbackUri -or $plat.usedFallbackUri))
    Write-Step "Entra apps created. Audiences: tools=$(Get-StateValue 'entra.toolsAudience') platform=$(Get-StateValue 'entra.platformAudience')"
}

function Get-SpAppRoleId {
    param([Parameter(Mandatory)][string]$SpId, [Parameter(Mandatory)][string]$RoleValue)
    $sp = Invoke-Graph -Method GET -Path "/servicePrincipals/$SpId?`$select=id,appRoles"
    $role = $sp.appRoles | Where-Object { $_.value -eq $RoleValue } | Select-Object -First 1
    if (-not $role) { throw "App role $RoleValue not found on service principal $SpId." }
    return $role.id
}

function Grant-ProbeAppRole {
    <# Assigns an application role of a resource SP to a principal (managed identity SP). Recorded by assignment ID. #>
    param(
        [Parameter(Mandatory)][string]$PrincipalSpId,
        [Parameter(Mandatory)][string]$ResourceSpId,
        [Parameter(Mandatory)][string]$RoleValue
    )
    $roleId = Get-SpAppRoleId -SpId $ResourceSpId -RoleValue $RoleValue
    $r = Invoke-Graph -Method POST -Path "/servicePrincipals/$ResourceSpId/appRoleAssignedTo" -Body @{ principalId = $PrincipalSpId; resourceId = $ResourceSpId; appRoleId = $roleId } -AllowFail
    if (Test-AzFailed $r) {
        if ($r.Error -match '(?i)already exists|Permission being assigned already exists') { return $true }
        Write-Warn "App role $RoleValue grant to $PrincipalSpId failed: $($r.Error)"
        return $false
    }
    Add-ManifestEntry -Kind appRoleAssignment -Id $r.id -DisplayName "$RoleValue->$PrincipalSpId" -Extra @{ resourceId = $ResourceSpId; principalId = $PrincipalSpId }
    return $true
}

function New-ProbeUser {
    <#
    .SYNOPSIS Creates one throwaway probe user with a run-time generated password kept ONLY in a DPAPI-protected file under %LOCALAPPDATA%\cs22-probe (outside the repo).
    .NOTES    Never Key Vault (private in this shape and unreachable from the operator machine), never out/, never a log. Removed by Remove-ProbeResources.ps1.
    #>
    param([Parameter(Mandatory)][string]$NotifyEmail)
    if (Get-StateValue 'entra.probeUserOid') { return }
    $run = Get-StateValue 'runId'
    $domain = Get-TenantVerifiedDomain
    $upn = "cs22probe$run@$domain"
    $password = New-RandomPassword
    $body = @{
        accountEnabled = $true; displayName = "CS22 probe user $run"; mailNickname = "cs22probe$run"; userPrincipalName = $upn
        employeeType = (Get-ProbeMarker); otherMails = @($NotifyEmail)
        passwordProfile = @{ password = $password; forceChangePasswordNextSignIn = $false }
    }
    $r = Invoke-BearerRest -Method POST -Url 'https://graph.microsoft.com/v1.0/users' -Resource 'https://graph.microsoft.com' -Body $body
    if ($r.status -ne 201) { $password = $null; throw "Creating the probe user failed (HTTP $($r.status)): $(Get-RestErrorText -Result $r)" }
    $oid = $r.body.id
    Add-ManifestEntry -Kind user -Id $oid -DisplayName $upn
    Set-StateValue -Path 'entra.probeUserOid' -Value $oid
    Set-StateValue -Path 'entra.probeUserUpn' -Value $upn
    $secretName = "probe-user-$run"
    try { $secretPath = Set-ProbeSecret -Name $secretName -Value $password }
    finally { $password = $null }
    Set-StateValue -Path 'entra.probeUserSecretName' -Value $secretName
    # Give the probe user the TradeOps role on the workbench app so the password-flow probe has a role claim to read.
    $roleId = Get-SpAppRoleId -SpId (Get-StateValue 'entra.workbenchSpId') -RoleValue 'TradeOps.Officer'
    $a = Invoke-Graph -Method POST -Path "/users/$oid/appRoleAssignments" -Body @{ principalId = $oid; resourceId = (Get-StateValue 'entra.workbenchSpId'); appRoleId = $roleId } -AllowFail
    if (-not (Test-AzFailed $a)) { Add-ManifestEntry -Kind appRoleAssignment -Id $a.id -DisplayName "TradeOps.Officer->$upn" -Extra @{ principalId = $oid } }
    Write-Step "Probe user created ($upn); password stored only in the DPAPI-protected local file $secretPath (outside the repo)."
}
