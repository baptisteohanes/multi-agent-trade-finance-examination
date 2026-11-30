#requires -Version 7.0
<#
.SYNOPSIS
    Persona Temporary Access Pass (TAP) for the eleven demo personas (project decision: persona users must not get MFA prompts). Dot-source after EntraCommon.ps1 and EntraApps.ps1.
.DESCRIPTION
    Why a TAP: the tenant's Microsoft-managed Conditional Access policies require MFA for every user and BLOCK the registration of security info, so a persona cannot register an authenticator.
    A Temporary Access Pass satisfies MFA in Conditional Access, needs no registration and is created by Graph, so the scenario runner's and the presenter's browser sign-ins use it.

    What this file does (all through Microsoft Graph, app-only as the deployer service principal; the az CLI delegated token cannot read or write authentication-method policies):
      1. the persona group `tf-demo-personas` (marker-tagged in its description, recorded in the Entra manifest, removed with the other demo objects) holding the 11 personas;
      2. the tenant TAP policy (`/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass`): read, planned, and only with the caller's explicit consent changed:
         enabled, the persona group ADDED to includeTargets (existing targets are merged, never dropped), maximumLifetimeInMinutes raised to the requested lifetime, isUsableOnce set to false
         (a multi-use TAP) - each only when it is not already so. The ORIGINAL values are recorded in the Entra manifest BEFORE the change, and Restore-DemoTapPolicy (called by the removal) puts back
         exactly what this run changed;
      3. one multi-use TAP per persona (existing TAPs are deleted first, a user holds one at a time), lifetime = min(requested, policy maximum), with a bounded retry while Graph replicates a just-created user.

    Secret hygiene (same rules as the passwords): a TAP is returned IN MEMORY to the caller only, shown once on the console device, optionally e-mailed (opt-in) and optionally written to the DPAPI file with
    -IncludeSmokeClient. It is never written to a stream, log, transcript, evidence file, manifest or azd value; Hide-Secrets redacts `temporaryAccessPass` values in any message.
#>
Set-StrictMode -Version Latest

$script:TapPolicyPath = '/policies/authenticationMethodsPolicy/authenticationMethodConfigurations/TemporaryAccessPass'
$script:TapPolicyODataType = '#microsoft.graph.temporaryAccessPassAuthenticationMethodConfiguration'
$script:TapGroupName = 'tf-demo-personas'
$script:TapMaxLifetimeMinutes = 43200   # 30 days: the ceiling of Graph and of the policy
$script:TapRequiredGraphRoles = @('UserAuthenticationMethod.ReadWrite.All', 'Policy.ReadWrite.AuthenticationMethod', 'Group.ReadWrite.All')

function Get-DemoPersonaGroupName { return $script:TapGroupName }

function Get-DemoTapRequestedMinutes {
    <# Days -> minutes, capped at the Graph / policy ceiling (43200 = 30 days). #>
    param([Parameter(Mandatory)][ValidateRange(1, 30)][int]$Days)
    return [Math]::Min($Days * 1440, $script:TapMaxLifetimeMinutes)
}

function Assert-DemoTapPrerequisites {
    <#
    .SYNOPSIS Refuses -IssueTap unless the run is the deployer service principal AND its Graph token carries the three permissions. Reads only the `roles` claim of its own token (no Graph call).
    #>
    param([string]$Environment = '<env>')
    if (-not (Test-DemoSpnMode)) {
        throw "-IssueTap needs DEMO_AUTH_MODE=Spn (the certificate service principal). The az CLI's delegated Graph token has no permission to read or change authentication-method policies or to create a Temporary Access Pass. Set DEMO_AUTH_MODE=Spn and the deployer values printed by New-DeploymentPrincipal.ps1, then run again."
    }
    $tok = Get-AzToken -Resource 'https://graph.microsoft.com'
    $missing = @(Get-GraphRolesMissing -Token $tok -Required $script:TapRequiredGraphRoles)
    $tok = $null
    if ($missing.Count -gt 0) {
        throw "The deployer service principal's Graph token lacks: $($missing -join ', '). Grant them once, as the Global Administrator: pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName $Environment (re-running adds the missing application permissions and admin-consents them; -PlanOnly shows what it adds). Consent can take a few minutes to reach a new token."
    }
}

# ---------------------------------------------------------------------------------------------------------------
# Tenant TAP policy: read, plan (pure), apply, restore
# ---------------------------------------------------------------------------------------------------------------
function ConvertTo-DemoTapTargets {
    <# Graph targets -> plain @{ targetType; id; isRegistrationRequired } (annotations such as @odata.type are not sent back). #>
    param($Targets)
    $out = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($t in @($Targets | Where-Object { $null -ne $_ })) {
        $out.Add(@{ targetType = [string](Get-Prop $t 'targetType' 'group'); id = [string](Get-Prop $t 'id' ''); isRegistrationRequired = [bool](Get-Prop $t 'isRegistrationRequired' $false) })
    }
    return $out.ToArray()   # callers wrap the call in @() (a single target would otherwise come back as a bare hashtable)
}

function Get-DemoTapPolicy {
    <# Reads the tenant TAP configuration and returns it normalised. Throws a message that says what is missing on a 401 or 403. #>
    $r = Invoke-Graph -Method GET -Path $script:TapPolicyPath -AllowFail
    if (Test-AzFailed $r) {
        if ($r.ExitCode -in 401, 403) { throw "Reading the tenant Temporary Access Pass policy was refused (HTTP $($r.ExitCode)): the deployer service principal needs the Graph application permission Policy.ReadWrite.AuthenticationMethod (New-DeploymentPrincipal.ps1 adds it). $($r.Error)" }
        throw "Reading the tenant Temporary Access Pass policy failed (HTTP $($r.ExitCode)): $($r.Error)"
    }
    return @{
        state                     = [string](Get-Prop $r 'state' 'disabled')
        isUsableOnce              = [bool](Get-Prop $r 'isUsableOnce' $false)
        minimumLifetimeInMinutes  = [int](Get-Prop $r 'minimumLifetimeInMinutes' 60)
        maximumLifetimeInMinutes  = [int](Get-Prop $r 'maximumLifetimeInMinutes' 480)
        defaultLifetimeInMinutes  = [int](Get-Prop $r 'defaultLifetimeInMinutes' 60)
        includeTargets            = @(ConvertTo-DemoTapTargets (Get-Prop $r 'includeTargets' @()))
        excludeTargets            = @(ConvertTo-DemoTapTargets (Get-Prop $r 'excludeTargets' @()))
    }
}

function Get-DemoTapPolicyPlan {
    <#
    .SYNOPSIS Pure. What must change in the tenant TAP policy so that the persona group can use a multi-use TAP of the requested lifetime. Nothing is called or changed here.
    .PARAMETER Policy   The normalised policy (Get-DemoTapPolicy).
    .PARAMETER GroupId  Object ID of the persona group; empty when the group does not exist yet (the plan then names it by its display name).
    .OUTPUTS  @{ needsChange; changes (text lines); patch (the PATCH body, or $null); original (the values to restore); changedFields; effectiveMinutes; applied (what the patch sets) }
    .NOTES    Merge rule: when the policy is ENABLED the persona group is ADDED to the existing includeTargets (every existing target is kept; nothing is added when `all_users` is already a target).
              When the policy is DISABLED its targets are inactive configuration: enabling it would switch them ALL on (typically `all_users`), so only the persona group is targeted and the
              inactive targets are not activated; the plan says so, and the restore puts the original state and targets back.
    #>
    param([Parameter(Mandatory)][hashtable]$Policy, [string]$GroupId = '', [Parameter(Mandatory)][int]$RequestedMinutes)
    $gid = if ($GroupId) { $GroupId } else { '' }
    $label = if ($gid) { "group $script:TapGroupName ($gid)" } else { "group $script:TapGroupName (created by this run)" }
    $changes = [System.Collections.Generic.List[string]]::new()
    $patch = @{ '@odata.type' = $script:TapPolicyODataType }
    $fields = [System.Collections.Generic.List[string]]::new()
    $applied = @{}
    $enabled = ($Policy.state -eq 'enabled')
    $existing = @($Policy.includeTargets)
    $allUsers = @($existing | Where-Object { $_.id -eq 'all_users' }).Count -gt 0
    $hasGroup = $gid -and (@($existing | Where-Object { $_.id -eq $gid }).Count -gt 0)
    $groupTarget = @{ targetType = 'group'; id = $(if ($gid) { $gid } else { '<id of tf-demo-personas>' }); isRegistrationRequired = $false }
    $original = @{ state = $Policy.state; isUsableOnce = $Policy.isUsableOnce; maximumLifetimeInMinutes = $Policy.maximumLifetimeInMinutes; includeTargets = @($existing) }

    if (-not $enabled) {
        $patch.state = 'enabled'; $fields.Add('state'); $applied.state = 'enabled'
        $patch.includeTargets = @($groupTarget); $fields.Add('includeTargets'); $applied.includeTargets = @($groupTarget)
        $changes.Add("state: $($Policy.state) -> enabled (a tenant-wide setting: the Temporary Access Pass method is switched on)")
        $inactive = @($existing | ForEach-Object { $_.id }) -join ', '
        $changes.Add("includeTargets: only the $label$(if ($inactive) { "; the inactive existing targets ($inactive) are NOT activated" })")
    }
    elseif (-not $allUsers -and -not $hasGroup) {
        $merged = @($existing) + @($groupTarget)
        $patch.includeTargets = @($merged); $fields.Add('includeTargets'); $applied.includeTargets = @($merged)
        $changes.Add("includeTargets: ADD the $label; the $($existing.Count) existing target(s) ($(@($existing | ForEach-Object { $_.id }) -join ', ')) are kept")
    }
    if ($Policy.isUsableOnce) {
        $patch.isUsableOnce = $false; $fields.Add('isUsableOnce'); $applied.isUsableOnce = $false
        $changes.Add('isUsableOnce: true -> false (the policy allows only one-time passes; the personas need a multi-use TAP for the demonstration)')
    }
    if ($Policy.maximumLifetimeInMinutes -lt $RequestedMinutes) {
        $patch.maximumLifetimeInMinutes = $RequestedMinutes; $fields.Add('maximumLifetimeInMinutes'); $applied.maximumLifetimeInMinutes = $RequestedMinutes
        $changes.Add("maximumLifetimeInMinutes: $($Policy.maximumLifetimeInMinutes) -> $RequestedMinutes (the requested lifetime)")
    }
    $effective = [Math]::Min($RequestedMinutes, $(if ($patch.ContainsKey('maximumLifetimeInMinutes')) { [int]$patch.maximumLifetimeInMinutes } else { [int]$Policy.maximumLifetimeInMinutes }))
    return @{ needsChange = ($fields.Count -gt 0); changes = $changes.ToArray(); patch = $(if ($fields.Count -gt 0) { $patch } else { $null }); original = $original; changedFields = $fields.ToArray(); effectiveMinutes = $effective; applied = $applied }
}

function Format-DemoTapPolicyPlan {
    <# Pure. The text the operator reads BEFORE anything is created or changed. #>
    param([Parameter(Mandatory)][hashtable]$Policy, [Parameter(Mandatory)][hashtable]$Plan, [Parameter(Mandatory)][int]$RequestedMinutes)
    $lines = [System.Collections.Generic.List[string]]::new()
    $targets = @($Policy.includeTargets | ForEach-Object { $_.id }) -join ', '
    $lines.Add("tenant Temporary Access Pass policy now: state $($Policy.state), multi-use allowed $(-not $Policy.isUsableOnce), lifetime $($Policy.minimumLifetimeInMinutes) to $($Policy.maximumLifetimeInMinutes) min, targets [$targets]")
    if ($Plan.needsChange) {
        $lines.Add('TENANT-LEVEL CHANGE REQUIRED (applied only with -AllowTapPolicyChange; the original values are recorded and restored by Remove-EntraObjects.ps1 / teardown):')
        foreach ($c in $Plan.changes) { $lines.Add("  - $c") }
    }
    else { $lines.Add('no policy change needed: the persona group can already use a multi-use TAP of the requested lifetime.') }
    $lines.Add("each persona gets one multi-use TAP of $($Plan.effectiveMinutes) minutes (requested $RequestedMinutes; capped at the policy maximum when it is not raised)")
    return $lines.ToArray()
}

function Set-EntraManifestValue {
    <# One top-level value of the gitignored Entra manifest (IDs and policy values only, never a secret). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)]$Value)
    $m = Read-EntraManifest -Environment $Environment
    $m[$Name] = $Value
    Save-EntraManifest -Environment $Environment -Manifest $m
}

function Set-DemoTapPolicyForPersonas {
    <#
    .SYNOPSIS Applies a policy plan. The ORIGINAL values are written to the Entra manifest BEFORE the PATCH, so a failure in between still leaves the restore information on disk. Verifies by reading back.
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][hashtable]$Plan, [Parameter(Mandatory)][string]$GroupId)
    if (-not $Plan.needsChange) { return @{ changed = $false } }
    $m = Read-EntraManifest -Environment $Environment
    $prev = Get-Prop $m 'tapPolicy'
    # a second change keeps the FIRST original (what the tenant had before the demo touched it)
    $original = if ($prev -and -not (Get-Prop $prev 'restored' $false) -and (Get-Prop $prev 'original')) { Get-Prop $prev 'original' } else { $Plan.original }
    $fields = @(@(Get-Prop $prev 'changedFields' @()) + @($Plan.changedFields) | Select-Object -Unique)
    if ($prev -and (Get-Prop $prev 'restored' $false)) { $fields = @($Plan.changedFields) }
    $m['tapPolicy'] = @{ original = $original; applied = $Plan.applied; changedFields = $fields; groupId = $GroupId; changedUtc = (Get-UtcStamp); restored = $false }
    Save-EntraManifest -Environment $Environment -Manifest $m
    $r = Invoke-Graph -Method PATCH -Path $script:TapPolicyPath -Body $Plan.patch -AllowFail
    if (Test-AzFailed $r) {
        if ($r.ExitCode -in 401, 403) { throw "Changing the tenant Temporary Access Pass policy was refused (HTTP $($r.ExitCode)): the deployer service principal needs Policy.ReadWrite.AuthenticationMethod. $($r.Error)" }
        throw "Changing the tenant Temporary Access Pass policy failed (HTTP $($r.ExitCode)): $($r.Error)"
    }
    $after = Get-DemoTapPolicy
    $bad = @()
    if ($Plan.patch.ContainsKey('state') -and $after.state -ne $Plan.patch.state) { $bad += 'state' }
    if ($Plan.patch.ContainsKey('isUsableOnce') -and $after.isUsableOnce -ne $Plan.patch.isUsableOnce) { $bad += 'isUsableOnce' }
    if ($Plan.patch.ContainsKey('maximumLifetimeInMinutes') -and $after.maximumLifetimeInMinutes -ne $Plan.patch.maximumLifetimeInMinutes) { $bad += 'maximumLifetimeInMinutes' }
    if ($Plan.patch.ContainsKey('includeTargets') -and @($after.includeTargets | Where-Object { $_.id -eq $GroupId }).Count -eq 0) { $bad += 'includeTargets' }
    if ($bad.Count -gt 0) { throw "The Temporary Access Pass policy was patched but the read-back differs for: $($bad -join ', '). Check Protection > Authentication methods > Temporary Access Pass in the Entra admin centre." }
    return @{ changed = $true; policy = $after }
}

function Get-DemoTapPolicyRestoreText {
    <# Pure read of the manifest (no Graph): what the removal will restore. $null when this environment changed nothing. #>
    param([Parameter(Mandatory)][string]$Environment)
    $tp = Get-Prop (Read-EntraManifest -Environment $Environment) 'tapPolicy'
    if (-not $tp -or (Get-Prop $tp 'restored' $false) -or @(Get-Prop $tp 'changedFields' @()).Count -eq 0) { return $null }
    $o = Get-Prop $tp 'original'
    return "restore the tenant Temporary Access Pass policy (changed by this environment: $(@(Get-Prop $tp 'changedFields' @()) -join ', '); original state $(Get-Prop $o 'state'), multi-use allowed $(-not (Get-Prop $o 'isUsableOnce' $false)), maximum lifetime $(Get-Prop $o 'maximumLifetimeInMinutes') min)"
}

function Restore-DemoTapPolicy {
    <#
    .SYNOPSIS Puts back what Set-DemoTapPolicyForPersonas changed, from the manifest record. Only the fields this environment changed; a field that somebody else changed since is left alone.
    .OUTPUTS  @{ status = 'none' | 'planned' | 'restored' | 'failed'; detail }. -DryRun reads the manifest only (no Graph call).
    #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$DryRun)
    $m = Read-EntraManifest -Environment $Environment
    $tp = Get-Prop $m 'tapPolicy'
    $fields = @(Get-Prop $tp 'changedFields' @())
    if (-not $tp -or (Get-Prop $tp 'restored' $false) -or $fields.Count -eq 0) { return @{ status = 'none'; detail = 'This environment changed no tenant Temporary Access Pass policy value (or it is already restored).' } }
    if ($DryRun) { return @{ status = 'planned'; detail = (Get-DemoTapPolicyRestoreText -Environment $Environment) } }
    $orig = Get-Prop $tp 'original'; $applied = Get-Prop $tp 'applied' @{}; $gid = [string](Get-Prop $tp 'groupId' '')
    $manual = 'Fix it by hand in the Entra admin centre (Protection > Authentication methods > Temporary Access Pass), or run Remove-EntraObjects.ps1 again as the deployer (DEMO_AUTH_MODE=Spn).'
    try { $cur = Get-DemoTapPolicy } catch { return @{ status = 'failed'; detail = "The current policy could not be read, so it was NOT restored: $(Hide-Secrets $_.Exception.Message) $manual" } }
    $patch = @{ '@odata.type' = $script:TapPolicyODataType }
    if ($fields -contains 'state') {
        $patch.state = [string](Get-Prop $orig 'state' 'disabled')
        $patch.includeTargets = @(ConvertTo-DemoTapTargets (Get-Prop $orig 'includeTargets' @()))
    }
    elseif ($fields -contains 'includeTargets') {
        $patch.includeTargets = @(@($cur.includeTargets) | Where-Object { $_.id -ne $gid })
    }
    if ($fields -contains 'isUsableOnce') { $patch.isUsableOnce = [bool](Get-Prop $orig 'isUsableOnce' $false) }
    if ($fields -contains 'maximumLifetimeInMinutes' -and [int]$cur.maximumLifetimeInMinutes -eq [int](Get-Prop $applied 'maximumLifetimeInMinutes' -1)) { $patch.maximumLifetimeInMinutes = [int](Get-Prop $orig 'maximumLifetimeInMinutes' 480) }
    $r = Invoke-Graph -Method PATCH -Path $script:TapPolicyPath -Body $patch -AllowFail
    if (Test-AzFailed $r) { return @{ status = 'failed'; detail = "Restoring the tenant Temporary Access Pass policy failed (HTTP $($r.ExitCode)): $($r.Error) $manual" } }
    $tp['restored'] = $true; $tp['restoredUtc'] = Get-UtcStamp
    $m['tapPolicy'] = $tp
    Save-EntraManifest -Environment $Environment -Manifest $m
    return @{ status = 'restored'; detail = "Tenant Temporary Access Pass policy restored (fields: $($fields -join ', '))." }
}

# ---------------------------------------------------------------------------------------------------------------
# The persona group
# ---------------------------------------------------------------------------------------------------------------
function Find-DemoPersonaGroup {
    <# Read-only. The group's object ID: the recorded one, else the group named tf-demo-personas WHEN its description carries this environment's marker. A same-named foreign group aborts. $null when absent. #>
    param([Parameter(Mandatory)][string]$Environment)
    $marker = Get-DemoMarker $Environment
    $entry = Find-EntraManifestEntry -Manifest (Read-EntraManifest -Environment $Environment) -Kind 'group' -LogicalName 'personas'
    $sel = '$select=id,displayName,description'
    if ($entry) {
        $g = Invoke-Graph -Method GET -Path "/groups/$($entry.id)?$sel" -AllowFail
        if (-not (Test-AzFailed $g)) { return [string]$g.id }
        if ($g.ExitCode -ne 404) { throw "Reading group $($entry.id) failed (HTTP $($g.ExitCode)): $($g.Error)" }
    }
    $f = [uri]::EscapeDataString("displayName eq '$script:TapGroupName'")
    $r = Invoke-Graph -Method GET -Path "/groups?`$filter=$f&$sel" -AllowFail
    if (Test-AzFailed $r) { throw "Looking up group $script:TapGroupName failed (HTTP $($r.ExitCode)): $($r.Error)" }
    $hit = @(@($r.value) | Where-Object { $null -ne $_ }) | Select-Object -First 1
    if (-not $hit) { return $null }
    if ([string](Get-Prop $hit 'description' '') -ne $marker) { throw "ABORT: a group named '$script:TapGroupName' already exists and does not carry the marker $marker in its description. The demo never touches groups it did not create." }
    return [string]$hit.id
}

function Initialize-DemoPersonaGroup {
    <#
    .SYNOPSIS Creates (or finds) the group `tf-demo-personas`, records it in the Entra manifest BEFORE anything else happens to it, and makes the given users members (idempotent; a lagging Graph is retried).
    .PARAMETER Members @(@{ upn; oid }) - the persona users.
    .OUTPUTS  @{ id; created; added; total }
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][object[]]$Members)
    $marker = Get-DemoMarker $Environment
    $id = Find-DemoPersonaGroup -Environment $Environment
    $created = $false
    if (-not $id) {
        $body = @{ displayName = $script:TapGroupName; description = $marker; mailEnabled = $false; mailNickname = $script:TapGroupName; securityEnabled = $true; groupTypes = @() }
        $g = Invoke-Graph -Method POST -Path '/groups' -Body $body
        $id = [string]$g.id; $created = $true
    }
    Add-EntraManifestEntry -Environment $Environment -Kind group -Id $id -DisplayName $script:TapGroupName -Extra @{ logicalName = 'personas' }
    $have = @{}
    $cur = Invoke-GraphReplicated -Method GET -Path "/groups/$id/members?`$select=id&`$top=999" -AllowFail
    if (-not (Test-AzFailed $cur)) { foreach ($x in @(Get-Prop $cur 'value' @())) { $have[[string]$x.id] = $true } }
    $added = 0
    foreach ($mem in $Members) {
        $oid = [string](Get-Prop $mem 'oid' '')
        if (-not $oid -or $have.ContainsKey($oid)) { continue }
        $r = Invoke-GraphReplicated -Method POST -Path "/groups/$id/members/`$ref" -Body @{ '@odata.id' = "https://graph.microsoft.com/v1.0/directoryObjects/$oid" } -AllowFail
        if (-not (Test-AzFailed $r)) { $added++; continue }
        if ([string]$r.Error -match '(?i)already exist') { continue }
        throw "Adding $(Get-Prop $mem 'upn' $oid) to group $script:TapGroupName failed (HTTP $($r.ExitCode)): $($r.Error)"
    }
    return @{ id = $id; created = $created; added = $added; total = @($Members).Count }
}

# ---------------------------------------------------------------------------------------------------------------
# One TAP per persona (secrets in memory only)
# ---------------------------------------------------------------------------------------------------------------
function New-DemoPersonaTap {
    <#
    .SYNOPSIS Deletes the user's existing TAP(s) and creates one multi-use TAP. Returns @{ tap; startUtc; expiresUtc; lifetimeMinutes } - the `tap` value is a secret: the caller shows it once and drops it.
    .NOTES    A just-created user answers 404 for a while (Graph replication): every call retries it with the bounded backoff of Invoke-GraphReplicated. -PolicyJustChanged also retries a 400 that names the
              policy a few times (the policy change takes a moment to reach the issuing service). No error text ever carries the TAP.
    #>
    param([Parameter(Mandatory)][string]$UserId, [Parameter(Mandatory)][string]$Upn, [Parameter(Mandatory)][int]$LifetimeMinutes, [switch]$PolicyJustChanged)
    $base = "/users/$UserId/authentication/temporaryAccessPassMethods"
    $list = Invoke-GraphReplicated -Method GET -Path $base -AllowFail
    if (Test-AzFailed $list) { throw "Listing the Temporary Access Pass of $Upn failed (HTTP $($list.ExitCode)): $(Hide-Secrets $list.Error)" }
    foreach ($old in @(Get-Prop $list 'value' @())) {
        $d = Invoke-GraphReplicated -Method DELETE -Path "$base/$($old.id)" -AllowFail
        if ((Test-AzFailed $d) -and $d.ExitCode -ne 404) { throw "Deleting the previous Temporary Access Pass of $Upn failed (HTTP $($d.ExitCode)): $(Hide-Secrets $d.Error)" }
    }
    $r = $null
    for ($try = 1; $try -le 5; $try++) {
        $r = Invoke-GraphReplicated -Method POST -Path $base -Body @{ isUsableOnce = $false; lifetimeInMinutes = $LifetimeMinutes } -AllowFail
        if (-not (Test-AzFailed $r)) { break }
        if ($PolicyJustChanged -and $r.ExitCode -eq 400 -and ([string]$r.Error -match '(?i)policy|not (enabled|allowed)|isUsableOnce|Temporary Access Pass') -and $try -lt 5) { Start-EntraBackoff -Seconds 15; continue }
        break
    }
    if (Test-AzFailed $r) {
        $hint = if ($r.ExitCode -in 401, 403) { ' The deployer needs UserAuthenticationMethod.ReadWrite.All (New-DeploymentPrincipal.ps1 adds it).' } elseif ($r.ExitCode -eq 400) { ' Check the tenant TAP policy (enabled, multi-use allowed, maximum lifetime, the persona group as target).' } else { '' }
        throw "Creating the Temporary Access Pass of $Upn failed (HTTP $($r.ExitCode)): $(Hide-Secrets $r.Error)$hint"
    }
    $tap = [string](Get-Prop $r 'temporaryAccessPass' '')
    if (-not $tap) { throw "Graph created the Temporary Access Pass of $Upn but returned no value." }
    $start = [DateTimeOffset]::UtcNow
    $startText = [string](Get-Prop $r 'startDateTime' '')
    if ($startText) { try { $start = ConvertTo-DateTimeOffset $startText } catch { $start = [DateTimeOffset]::UtcNow } }
    $life = [int](Get-Prop $r 'lifetimeInMinutes' $LifetimeMinutes)
    return @{ tap = $tap; startUtc = $start.ToUniversalTime().ToString('o', [System.Globalization.CultureInfo]::InvariantCulture); expiresUtc = $start.AddMinutes($life).ToUniversalTime().ToString('o', [System.Globalization.CultureInfo]::InvariantCulture); lifetimeMinutes = $life }
}

function Assert-DemoTapPolicyChangeAllowed {
    <# The consent gate: a needed tenant-level policy change stops the run (nothing changed) unless the caller passed -AllowTapPolicyChange. Throws the exact change that is needed. #>
    param([Parameter(Mandatory)][hashtable]$Plan, [switch]$Allow)
    if ($Plan.needsChange -and -not $Allow) {
        throw "The tenant Temporary Access Pass policy must change (a tenant-level setting). NOTHING was created or changed. Needed: $($Plan.changes -join ' | '). Re-run with -AllowTapPolicyChange to apply it (the original values are recorded and restored by Remove-EntraObjects.ps1 / teardown), or make that change yourself in the Entra admin centre (Protection > Authentication methods > Temporary Access Pass) and run again."
    }
}

function Invoke-DemoPersonaTapStage {
    <#
    .SYNOPSIS The whole TAP stage after the users exist: group and membership, policy re-check (and, with consent, change), one multi-use TAP per persona.
    .OUTPUTS  @{ group; plan; policyChanged; taps (SECRETS, in memory); failed }
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][object[]]$Users, [Parameter(Mandatory)][int]$RequestedMinutes, [switch]$AllowPolicyChange)
    $grp = Initialize-DemoPersonaGroup -Environment $Environment -Members $Users
    $plan = Get-DemoTapPolicyPlan -Policy (Get-DemoTapPolicy) -GroupId $grp.id -RequestedMinutes $RequestedMinutes
    $changed = $false
    if ($plan.needsChange) {
        Assert-DemoTapPolicyChangeAllowed -Plan $plan -Allow:$AllowPolicyChange
        $null = Set-DemoTapPolicyForPersonas -Environment $Environment -Plan $plan -GroupId $grp.id
        $changed = $true
    }
    $r = Initialize-DemoPersonaTaps -Users $Users -LifetimeMinutes $plan.effectiveMinutes -PolicyJustChanged:$changed
    return @{ group = $grp; plan = $plan; policyChanged = $changed; taps = $r.taps; failed = $r.failed }
}

function Get-DemoPersonaTapSummary {
    <# Pure. Non-secret facts about a set of issued TAPs (count, earliest expiry); never the values. #>
    param([Parameter(Mandatory)][hashtable]$Taps)
    $exp = @($Taps.Values | ForEach-Object { [string](Get-Prop $_ 'expiresUtc' '') } | Where-Object { $_ } | Sort-Object)
    return @{ count = $Taps.Count; earliestExpiryUtc = $(if ($exp.Count) { $exp[0] } else { '' }) }
}

function Initialize-DemoPersonaTaps {
    <#
    .OUTPUTS  @{ taps = @{ upn = @{ tap; startUtc; expiresUtc; lifetimeMinutes } }; failed = @(@{ upn; error }) } . `taps` holds the secrets: the caller shows them once and clears the table.
              A failure for one persona does not stop the others; the caller reports `failed` (the messages carry no TAP).
    #>
    param([Parameter(Mandatory)][object[]]$Users, [Parameter(Mandatory)][int]$LifetimeMinutes, [switch]$PolicyJustChanged)
    $taps = @{}; $failed = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($u in $Users) {
        $upn = [string](Get-Prop $u 'upn' ''); $oid = [string](Get-Prop $u 'oid' '')
        try { $taps[$upn] = New-DemoPersonaTap -UserId $oid -Upn $upn -LifetimeMinutes $LifetimeMinutes -PolicyJustChanged:$PolicyJustChanged }
        catch { $failed.Add(@{ upn = $upn; error = (Hide-Secrets $_.Exception.Message) }) }
    }
    return @{ taps = $taps; failed = $failed.ToArray() }
}
