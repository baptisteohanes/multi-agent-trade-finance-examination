#requires -Version 7.0
<#
.SYNOPSIS
    The eleven demo persona users and their app role assignments. Dot-source after EntraCommon.ps1 and EntraApps.ps1.
.DESCRIPTION
    UPN pattern `tf.<short>@<tenant primary domain>`, roles per Details section 10 (the team lead also holds Examiner), `otherMails` from the notify address (optional
    plus-addressing per persona), `employeeType` = marker `cs22-demo:<env>`. Users hold no Entra directory role and no Azure RBAC. Passwords are random, handed back to the
    CALLER IN MEMORY and never touched here: they never go to Key Vault (its data plane is private), the repo, azd env files, transcripts, logs or job arguments.
#>
Set-StrictMode -Version Latest

function Test-NotifyAddress { param([string]$Address) return [bool]($Address -match '^[^@\s]+@[^@\s]+\.[^@\s]+$') }

function Get-DemoNotifyAddress {
    <# Plus-addressing per persona (`name+short@domain`) is optional; otherwise every persona notifies the same mailbox. #>
    param([Parameter(Mandatory)][string]$NotifyEmail, [Parameter(Mandatory)][string]$Short, [switch]$PlusAddressing)
    if (-not (Test-NotifyAddress $NotifyEmail)) { throw "NotifyEmail '$NotifyEmail' is not an e-mail address." }
    if (-not $PlusAddressing) { return $NotifyEmail }
    $at = $NotifyEmail.LastIndexOf('@')
    $local = $NotifyEmail.Substring(0, $at); $domain = $NotifyEmail.Substring($at + 1)
    $local = ($local -split '\+')[0]
    return "$local+$Short@$domain"
}

function ConvertFrom-ExtraRoleSpec {
    <# `examiner:SecondApprover` -> @{ short; role }. Both parts are validated against Details section 10 (no free text reaches Graph). #>
    param([Parameter(Mandatory)][string]$Spec)
    $parts = $Spec.Split(':')
    if ($parts.Count -ne 2) { throw "Extra role '$Spec' must look like <persona>:<role>, for example examiner:SecondApprover." }
    $persona = Get-DemoPersonas | Where-Object { $_.short -eq $parts[0] } | Select-Object -First 1
    if (-not $persona) { throw "Unknown persona '$($parts[0])'." }
    if (-not (Get-DemoWorkbenchRoleDefs | Where-Object { $_.value -eq $parts[1] })) { throw "Unknown workbench role '$($parts[1])'." }
    return @{ short = $parts[0]; role = $parts[1] }
}

function Get-DemoUserAssignments {
    param([Parameter(Mandatory)][string]$UserId)
    $r = Invoke-Graph -Method GET -Path "/users/${UserId}/appRoleAssignments?`$select=id,appRoleId,resourceId" -AllowFail
    if (Test-AzFailed $r) { return @() }
    return @($r.value)
}

function Grant-DemoUserRole {
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$UserId, [Parameter(Mandatory)][string]$Upn, [Parameter(Mandatory)][string]$WorkbenchSpId,
        [Parameter(Mandatory)][string]$RoleValue, [switch]$OptionalExtra)
    $sp = Invoke-Graph -Method GET -Path "/servicePrincipals/${WorkbenchSpId}?`$select=id,appRoles"
    $role = @($sp.appRoles) | Where-Object { $_.value -eq $RoleValue } | Select-Object -First 1
    if (-not $role) { throw "App role $RoleValue not found on the workbench service principal." }
    $have = Get-DemoUserAssignments -UserId $UserId | Where-Object { $_.appRoleId -eq $role.id -and $_.resourceId -eq $WorkbenchSpId } | Select-Object -First 1
    $id = $null
    if ($have) { $id = $have.id }
    else {
        $a = Invoke-Graph -Method POST -Path "/users/${UserId}/appRoleAssignments" -Body @{ principalId = $UserId; resourceId = $WorkbenchSpId; appRoleId = $role.id }
        $id = $a.id
    }
    Add-EntraManifestEntry -Environment $Environment -Kind appRoleAssignment -Id $id -DisplayName "$RoleValue->$Upn" -Extra @{ principalId = $UserId; principalType = 'User'; resourceId = $WorkbenchSpId; roleValue = $RoleValue; optionalExtra = [bool]$OptionalExtra }
    return $id
}

function Initialize-DemoUsers {
    <#
    .OUTPUTS  @{ users = @(@{ upn; oid; created; passwordIssued }); passwords = @{ upn = password } } . `passwords` holds ONLY users created or reset in this call; the caller shows
              them once and clears the table. Nothing here writes a password anywhere.
    #>
    param(
        [Parameter(Mandatory)][string]$Environment,
        [Parameter(Mandatory)][string]$NotifyEmail,
        [switch]$PlusAddressing,
        [switch]$ResetPasswords,
        [string]$GrantExtraRole,
        [string[]]$OnlyPersonas
    )
    $marker = Get-DemoMarker $Environment
    $manifest = Read-EntraManifest -Environment $Environment
    $wb = Find-EntraManifestEntry -Manifest $manifest -Kind 'servicePrincipal' -LogicalName 'workbench'
    if (-not $wb) { throw 'The workbench service principal is not in the Entra manifest: run New-EntraApps.ps1 (preprovision) first.' }
    $domain = Get-TenantVerifiedDomain
    $extra = if ($GrantExtraRole) { ConvertFrom-ExtraRoleSpec -Spec $GrantExtraRole } else { $null }
    $passwords = @{}
    $users = [System.Collections.Generic.List[object]]::new()
    foreach ($p in (Get-DemoPersonas)) {
        if ($OnlyPersonas -and ($OnlyPersonas -notcontains $p.short)) { continue }
        $upn = "tf.$($p.short)@$domain"
        $notify = Get-DemoNotifyAddress -NotifyEmail $NotifyEmail -Short $p.short -PlusAddressing:$PlusAddressing
        $entry = Find-EntraManifestEntry -Manifest $manifest -Kind 'user' -LogicalName $p.short
        $user = $null
        if ($entry) {
            $u = Invoke-Graph -Method GET -Path "/users/$($entry.id)?`$select=id,userPrincipalName,employeeType" -AllowFail
            if (-not (Test-AzFailed $u)) { $user = $u } elseif ($u.ExitCode -ne 404) { throw "Reading user $($entry.id) failed: $($u.Error)" }
        }
        if (-not $user) {
            $u = Invoke-Graph -Method GET -Path "/users/$([uri]::EscapeDataString($upn))?`$select=id,userPrincipalName,employeeType" -AllowFail
            if (-not (Test-AzFailed $u)) {
                if ([string](Get-Prop $u 'employeeType' '') -ne $marker) { throw "ABORT: user $upn already exists and does not carry the marker $marker. The demo never touches users it did not create." }
                $user = $u   # manifest lost: adopt by marker
            }
        }
        $created = $false; $issued = $false
        if (-not $user) {
            $pw = New-RandomPassword
            $body = @{ accountEnabled = $true; displayName = "CS22 demo - $($p.displayName)"; mailNickname = "tf.$($p.short)"; userPrincipalName = $upn; employeeType = $marker
                otherMails = @($notify); passwordProfile = @{ password = $pw; forceChangePasswordNextSignIn = $false } }
            $r = Invoke-BearerRest -Method POST -Url 'https://graph.microsoft.com/v1.0/users' -Resource 'https://graph.microsoft.com' -Body $body
            $body = $null
            if ($r.status -ne 201) { $pw = $null; throw "Creating user $upn failed (HTTP $($r.status)): $(Get-RestErrorText -Result $r)" }
            $user = @{ id = $r.body.id; userPrincipalName = $upn }
            $passwords[$upn] = $pw; $pw = $null
            $created = $true; $issued = $true
        }
        Add-EntraManifestEntry -Environment $Environment -Kind user -Id $user.id -DisplayName $upn -Extra @{ logicalName = $p.short; upn = $upn }
        if ($ResetPasswords -and -not $created) {
            $pw = New-RandomPassword
            $rp = Invoke-Graph -Method PATCH -Path "/users/$($user.id)" -Body @{ passwordProfile = @{ password = $pw; forceChangePasswordNextSignIn = $false } } -AllowFail
            if (Test-AzFailed $rp) {
                $pw = $null
                if ((Test-DemoSpnMode) -and $rp.ExitCode -in 401, 403) { throw "Resetting the password of $upn is refused for the deployer service principal (HTTP $($rp.ExitCode)). An app-only password reset needs User-PasswordProfile.ReadWrite.All AND the User Administrator directory role: run New-DeploymentPrincipal.ps1 -EnablePasswordReset once as the Global Administrator, or do this one step with DEMO_AUTH_MODE=Interactive." }
                throw "Resetting the password of $upn failed (HTTP $($rp.ExitCode)): $($rp.Error)"
            }
            $passwords[$upn] = $pw; $pw = $null; $issued = $true
        }
        $null = Invoke-Graph -Method PATCH -Path "/users/$($user.id)" -Body @{ otherMails = @($notify) }
        foreach ($role in $p.roles) { $null = Grant-DemoUserRole -Environment $Environment -UserId $user.id -Upn $upn -WorkbenchSpId $wb.id -RoleValue $role }
        if ($extra -and $extra.short -eq $p.short) {
            $null = Grant-DemoUserRole -Environment $Environment -UserId $user.id -Upn $upn -WorkbenchSpId $wb.id -RoleValue $extra.role -OptionalExtra
            Write-Warn "Optional extra role $($extra.role) granted to $upn (live same-person refusal demo). Journal its use through the workbench; Revoke-DemoExtraRole (or the removal script) reverts it."
        }
        $users.Add(@{ upn = $upn; oid = $user.id; created = $created; passwordIssued = $issued })
    }
    return @{ users = @($users); passwords = $passwords }
}

function Revoke-DemoExtraRole {
    <# Removes the optional live-demo role by the recorded assignment ID (never by name). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Spec)
    $x = ConvertFrom-ExtraRoleSpec -Spec $Spec
    $m = Read-EntraManifest -Environment $Environment
    $removed = 0
    foreach ($e in @($m.entries | Where-Object { $_.kind -eq 'appRoleAssignment' })) {
        $ex = Get-Prop $e 'extra'
        if ((Get-Prop $ex 'optionalExtra' $false) -and (Get-Prop $ex 'roleValue') -eq $x.role -and ([string]$e.displayName) -like "*tf.$($x.short)@*") {
            $r = Invoke-Graph -Method DELETE -Path "/users/$(Get-Prop $ex 'principalId')/appRoleAssignments/$($e.id)" -AllowFail
            if (-not (Test-AzFailed $r) -or $r.ExitCode -eq 404) { $removed++ }
        }
    }
    return $removed
}

function Set-DemoUserEnabled {
    <# Switch for the 11 recorded accounts between demonstrations (`accountEnabled`). By recorded object ID only. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][bool]$Enabled)
    $m = Read-EntraManifest -Environment $Environment
    $n = 0
    foreach ($e in @($m.entries | Where-Object { $_.kind -eq 'user' })) {
        $r = Invoke-Graph -Method PATCH -Path "/users/$($e.id)" -Body @{ accountEnabled = $Enabled } -AllowFail
        if (-not (Test-AzFailed $r)) { $n++ } else { Write-Warn "Could not set accountEnabled=$Enabled for $($e.displayName): $($r.Error)" }
    }
    return $n
}
