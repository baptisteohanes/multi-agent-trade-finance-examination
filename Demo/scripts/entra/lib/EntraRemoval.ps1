#requires -Version 7.0
<#
.SYNOPSIS
    Removal of every Entra object the CS22 demo created, by RECORDED OBJECT ID. Dot-source after EntraCommon.ps1.
.DESCRIPTION
    Order: app role assignments, users, service principals, applications, then a permanent delete from `deletedItems` so `identifierUris` and UPNs can be reused.
    Never matches by display name or UPN prefix in the shared tenant. If the manifest is missing or incomplete, objects that carry the marker `cs22-demo:<env>` (tags of apps and
    service principals, `employeeType` of users) can be added with -UseMarkerDiscovery; without that switch they are only reported. Idempotent. Runs standalone, also when `azd down`
    failed part-way. The operator's DPAPI password file is deleted as well.

    "Gone" is never inferred from a 404 alone (defect DEV-014: a 404 on DELETE of three live applications was counted `absent`, and a 404 on the permanent delete counted as done).
    A 404 is confirmed by a GET on the live object AND on `directory/deletedItems/{id}`; a live object that answers 404 on DELETE is retried with backoff and then reported `failed`.
    The permanent delete polls `deletedItems` with backoff (default cap 120 s: replication takes longer than a fixed 2 s). The plan also reads the removed manifest and, with
    -UseMarkerDiscovery, marker objects that already sit in `deletedItems`. At the end every recorded object is read back (live and deletedItems): anything that remains, or cannot be read,
    is reported in `residue`, counted as `failed`, and the manifest is NOT archived.
#>
Set-StrictMode -Version Latest

. (Join-Path $PSScriptRoot 'EntraTap.ps1')   # Restore-DemoTapPolicy: the removal gives the tenant TAP policy back before it deletes the persona group

$script:EntraKindOrder = @('appRoleAssignment', 'user', 'group', 'servicePrincipal', 'application')

function Start-EntraBackoff {
    <# The only sleep of the removal; a function so the tests can replace it. #>
    param([Parameter(Mandatory)][double]$Seconds)
    Start-Sleep -Seconds $Seconds
}

function Get-EntraLivePath {
    param([Parameter(Mandatory)][string]$Kind, [Parameter(Mandatory)][string]$Id)
    switch ($Kind) {
        'application' { return "/applications/$Id" }
        'servicePrincipal' { return "/servicePrincipals/$Id" }
        'user' { return "/users/$Id" }
        'group' { return "/groups/$Id" }
        default { return $null }
    }
}

function Get-EntraObjectState {
    <#
    .SYNOPSIS Confirming read of one recorded object: a GET of the live object and a GET of `directory/deletedItems/{id}`.
    .OUTPUTS  @{ live; deleted; error } where live and deleted are `present` | `absent` (HTTP 404) | `unknown` (any other failure: never treated as gone).
    #>
    param([Parameter(Mandatory)][string]$Kind, [Parameter(Mandatory)][string]$Id)
    $state = @{ live = 'absent'; deleted = 'unknown'; error = '' }
    $lp = Get-EntraLivePath -Kind $Kind -Id $Id
    if ($lp) {
        $r = Invoke-Graph -Method GET -Path "${lp}?`$select=id" -AllowFail
        if (-not (Test-AzFailed $r)) { $state.live = 'present' }
        elseif ($r.ExitCode -eq 404) { $state.live = 'absent' }
        else { $state.live = 'unknown'; $state.error = "live GET: $($r.Error)" }
    }
    $d = Invoke-Graph -Method GET -Path "/directory/deletedItems/$Id" -AllowFail
    if (-not (Test-AzFailed $d)) { $state.deleted = 'present' }
    elseif ($d.ExitCode -eq 404) { $state.deleted = 'absent' }
    else { $state.deleted = 'unknown'; $state.error = (@($state.error, "deletedItems GET: $($d.Error)") | Where-Object { $_ }) -join '; ' }
    return $state
}

function Get-EntraMarkerObjects {
    <# Read-only discovery of objects that carry the marker. Every hit is re-verified client-side (the marker must really be in tags / employeeType). #>
    param([Parameter(Mandatory)][string]$Environment)
    $marker = Get-DemoMarker $Environment
    $found = [System.Collections.Generic.List[object]]::new()
    $eventual = @('ConsistencyLevel=eventual')
    $f = [uri]::EscapeDataString("tags/any(t:t eq '$marker')")
    foreach ($pair in @(@('application', '/applications'), @('servicePrincipal', '/servicePrincipals'))) {
        $items = Get-GraphAll -Path "$($pair[1])?`$filter=$f&`$select=id,displayName,tags&`$count=true" -Headers $eventual -AllowFail
        if (Test-AzFailed $items) { Write-Warn "Marker discovery of $($pair[0]) objects failed: $($items.Error)"; continue }
        foreach ($i in $items) { if (@(Get-Prop $i 'tags' @()) -contains $marker) { $found.Add(@{ kind = $pair[0]; id = $i.id; displayName = [string](Get-Prop $i 'displayName' ''); extra = @{ discovered = 'marker' } }) } }
    }
    $fu = [uri]::EscapeDataString("employeeType eq '$marker'")
    $users = Get-GraphAll -Path "/users?`$filter=$fu&`$select=id,displayName,userPrincipalName,employeeType&`$count=true" -Headers $eventual -AllowFail
    if (Test-AzFailed $users) { Write-Warn "Marker discovery of users failed: $($users.Error)" }
    else { foreach ($i in $users) { if ([string](Get-Prop $i 'employeeType' '') -eq $marker) { $found.Add(@{ kind = 'user'; id = $i.id; displayName = [string](Get-Prop $i 'userPrincipalName' ''); extra = @{ discovered = 'marker' } }) } } }
    # the persona group has no tags or employeeType: its marker is its description (verified client-side as well)
    $fg = [uri]::EscapeDataString("description eq '$marker'")
    $groups = Get-GraphAll -Path "/groups?`$filter=$fg&`$select=id,displayName,description&`$count=true" -Headers $eventual -AllowFail
    if (Test-AzFailed $groups) { Write-Warn "Marker discovery of groups failed: $($groups.Error)" }
    else { foreach ($i in $groups) { if ([string](Get-Prop $i 'description' '') -eq $marker) { $found.Add(@{ kind = 'group'; id = $i.id; displayName = [string](Get-Prop $i 'displayName' ''); extra = @{ discovered = 'marker' } }) } } }
    return $found.ToArray()
}

function Get-EntraDeletedMarkerObjects {
    <# Read-only discovery of marker objects that already sit in `deletedItems` (soft-deleted by an earlier, partial run). Same client-side marker verification as the live discovery. #>
    param([Parameter(Mandatory)][string]$Environment)
    $marker = Get-DemoMarker $Environment
    $found = [System.Collections.Generic.List[object]]::new()
    foreach ($t in @(@('application', 'microsoft.graph.application', 'id,displayName,tags'), @('servicePrincipal', 'microsoft.graph.servicePrincipal', 'id,displayName,tags'), @('user', 'microsoft.graph.user', 'id,displayName,userPrincipalName,employeeType'))) {
        $items = Get-GraphAll -Path "/directory/deletedItems/$($t[1])?`$select=$($t[2])&`$top=999" -AllowFail
        if (Test-AzFailed $items) { Write-Warn "Marker discovery of soft-deleted $($t[0]) objects failed: $($items.Error)"; continue }
        foreach ($i in $items) {
            $hit = if ($t[0] -eq 'user') { [string](Get-Prop $i 'employeeType' '') -eq $marker } else { @(Get-Prop $i 'tags' @()) -contains $marker }
            if ($hit) { $found.Add(@{ kind = $t[0]; id = $i.id; displayName = [string](Get-Prop $i 'displayName' ''); extra = @{ discovered = 'marker-deletedItems' } }) }
        }
    }
    return $found.ToArray()
}

function Get-EntraRemovalPlan {
    <# Manifest entries (active and the removed copy of an earlier run, without assignments) plus, with -UseMarkerDiscovery, marker hits (live and already in deletedItems). De-duplicated by kind and ID. #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$UseMarkerDiscovery)
    $plan = [System.Collections.Generic.List[object]]::new()
    $seen = @{}
    foreach ($e in @((Read-EntraManifest -Environment $Environment).entries)) {
        $key = "$($e.kind)/$($e.id)"
        if (-not $seen.ContainsKey($key)) { $seen[$key] = $true; $plan.Add(@{ kind = [string]$e.kind; id = [string]$e.id; displayName = [string](Get-Prop $e 'displayName' ''); extra = (Get-Prop $e 'extra' @{}); source = 'manifest' }) }
    }
    foreach ($e in @((Read-EntraManifest -Environment $Environment -Removed).entries)) {
        if ($e.kind -in @('appRoleAssignment', 'roleAssignment')) { continue }   # they die with their parent; nothing to look up in deletedItems
        $key = "$($e.kind)/$($e.id)"
        if (-not $seen.ContainsKey($key)) { $seen[$key] = $true; $plan.Add(@{ kind = [string]$e.kind; id = [string]$e.id; displayName = [string](Get-Prop $e 'displayName' ''); extra = (Get-Prop $e 'extra' @{}); source = 'removed-manifest' }) }
    }
    $marked = @(@(Get-EntraMarkerObjects -Environment $Environment) + @(Get-EntraDeletedMarkerObjects -Environment $Environment))
    $notInManifest = @()
    foreach ($m in $marked) {
        $key = "$($m.kind)/$($m.id)"
        if ($seen.ContainsKey($key)) { continue }
        if ($UseMarkerDiscovery) { $seen[$key] = $true; $plan.Add(@{ kind = $m.kind; id = $m.id; displayName = $m.displayName; extra = $m.extra; source = 'marker' }) }
        else { $notInManifest += $m }
    }
    if ($notInManifest.Count -gt 0) { Write-Warn "$($notInManifest.Count) object(s) carry the marker $(Get-DemoMarker $Environment) but are not in the manifest. Re-run with -UseMarkerDiscovery to remove them as well." }
    return @($plan | Sort-Object { $script:EntraKindOrder.IndexOf($_.kind) })
}

function Get-EntraDeletePath {
    param([Parameter(Mandatory)]$Item)
    $ex = Get-Prop $Item 'extra' @{}
    switch ($Item.kind) {
        'appRoleAssignment' {
            $ptype = [string](Get-Prop $ex 'principalType' 'User')
            if ($ptype -eq 'User' -and (Get-Prop $ex 'principalId')) { return "/users/$(Get-Prop $ex 'principalId')/appRoleAssignments/$($Item.id)" }
            if (Get-Prop $ex 'resourceId') { return "/servicePrincipals/$(Get-Prop $ex 'resourceId')/appRoleAssignedTo/$($Item.id)" }
            return $null
        }
        'user' { return "/users/$($Item.id)" }
        'group' { return "/groups/$($Item.id)" }
        'servicePrincipal' { return "/servicePrincipals/$($Item.id)" }
        'application' { return "/applications/$($Item.id)" }
        default { return $null }
    }
}

function Remove-DemoEntraObjects {
    <#
    .SYNOPSIS Removes the planned objects. -DryRun lists them and changes nothing.
    .OUTPUTS  @{ items; removed; softDeleted; absent; failed; hardDeleted; residue; ok; credentialFileRemoved; manifestArchived }
              removed     DELETE succeeded now.               softDeleted  already in deletedItems (an earlier partial run).
              absent      404 on DELETE AND live GET 404 AND deletedItems GET 404 (confirmed, never assumed).
              failed      any object that could not be removed or permanently deleted, or was still found (live or deletedItems) or unreadable at the final read-back.
              ok          $true only when failed is 0 and residue is empty: callers must treat $false as a failed teardown.
    #>
    param(
        [Parameter(Mandatory)][string]$Environment, [switch]$UseMarkerDiscovery, [switch]$DryRun, [switch]$KeepCredentialFile,
        [ValidateRange(0, 3600)][int]$DeletedItemsWaitSeconds = 120,    # cap of the wait for an object to show up in deletedItems (and be permanently deletable)
        [ValidateRange(1, 10)][int]$ConfirmAttempts = 4,                 # DELETE retries for an object that answers 404 on DELETE but is still readable
        [ValidateRange(0, 600)][int]$ReadBackWaitSeconds = 60            # cap of the wait for Graph replication before an object that was just deleted still counts as residue (DEV-048)
    )
    $plan = @(Get-EntraRemovalPlan -Environment $Environment -UseMarkerDiscovery:$UseMarkerDiscovery)
    $report = @{ items = @(); removed = 0; softDeleted = 0; absent = 0; failed = 0; hardDeleted = 0; residue = @(); ok = $false; credentialFileRemoved = $false; manifestArchived = $false; tapPolicy = $null }
    # The tenant TAP policy goes back FIRST (it names the persona group as a target): a failed restore keeps the group, so the policy never points at a deleted group, and fails the removal.
    $report.tapPolicy = Restore-DemoTapPolicy -Environment $Environment -DryRun:$DryRun
    $keepGroup = $false
    if (-not $DryRun -and $report.tapPolicy.status -eq 'failed') { $keepGroup = $true; $report.failed++; Write-Warn $report.tapPolicy.detail }
    elseif (-not $DryRun -and $report.tapPolicy.status -eq 'restored') { Write-Step $report.tapPolicy.detail }
    $rows = [System.Collections.Generic.List[object]]::new()
    foreach ($item in $plan) {
        $row = @{ kind = $item.kind; id = $item.id; displayName = $item.displayName; source = $item.source; status = 'planned' }
        if ($DryRun) { $rows.Add($row); continue }
        if ($keepGroup -and $item.kind -eq 'group') { $row.status = 'skipped'; $row.error = 'kept: the tenant TAP policy could not be restored and still names this group'; $rows.Add($row); continue }
        $path = Get-EntraDeletePath -Item $item
        if (-not $path) { $row.status = 'skipped'; $rows.Add($row); continue }
        $r = Invoke-Graph -Method DELETE -Path $path -AllowFail
        if (-not (Test-AzFailed $r)) { $row.status = 'removed'; $report.removed++ }
        elseif ($r.ExitCode -eq 404 -and $item.kind -eq 'appRoleAssignment') { $row.status = 'absent'; $report.absent++ }   # dies with its parent; the parents are confirmed below
        elseif ($r.ExitCode -eq 404) {
            # a 404 is not proof: confirm with a GET of the live object and of deletedItems; a live object is deleted again with backoff (replication lag after the service principal delete)
            $delay = 2
            for ($attempt = 1; $attempt -le $ConfirmAttempts; $attempt++) {
                $st = Get-EntraObjectState -Kind $item.kind -Id $item.id
                if ($st.live -eq 'absent' -and $st.deleted -eq 'present') { $row.status = 'softDeleted'; $report.softDeleted++; break }
                if ($st.live -eq 'absent' -and $st.deleted -eq 'absent') { $row.status = 'absent'; $report.absent++; break }
                if ($st.live -eq 'unknown' -or $st.deleted -eq 'unknown') { $row.status = 'failed'; $row.error = "DELETE answered 404 and the confirming read failed: $($st.error)"; break }
                # live object that DELETE called "not found"
                if ($attempt -lt $ConfirmAttempts) {
                    Start-EntraBackoff -Seconds $delay; $delay = [Math]::Min($delay * 2, 30)
                    $r = Invoke-Graph -Method DELETE -Path $path -AllowFail
                    if (-not (Test-AzFailed $r)) { $row.status = 'removed'; $report.removed++; break }
                    if ($r.ExitCode -ne 404) { $row.status = 'failed'; $row.error = $r.Error; break }
                }
            }
            if ($row.status -eq 'planned') { $row.status = 'failed'; $row.error = "DELETE answered 404 $ConfirmAttempts time(s) but a GET still returns the live object" }
            if ($row.status -eq 'failed') { $report.failed++; Write-Warn "Removing $($item.kind) $($item.id) failed: $($row.error)" }
        }
        else { $row.status = 'failed'; $row.error = $r.Error; $report.failed++; Write-Warn "Removing $($item.kind) $($item.id) failed: $($r.Error)" }
        $rows.Add($row)
    }
    if (-not $DryRun) {
        # permanent delete: users, service principals and applications go to deletedItems for 30 days and keep their UPN or identifierUri reserved. deletedItems lags behind the delete
        # (observed: minutes), so poll with backoff until each object is permanently deleted or the cap expires. A 404 is "not there yet", never "done".
        $pending = [System.Collections.Generic.List[object]]::new()
        foreach ($row in @($rows | Where-Object { $_.kind -notin @('appRoleAssignment', 'group') -and $_.status -in @('removed', 'softDeleted') })) { $pending.Add($row) }   # a security group is deleted outright (no deletedItems stage)
        $waited = 0.0; $delay = 2.0
        while ($pending.Count -gt 0) {
            foreach ($row in @($pending)) {
                $h = Invoke-Graph -Method DELETE -Path "/directory/deletedItems/$($row.id)" -AllowFail
                if (-not (Test-AzFailed $h)) { $row.hardDeleted = $true; $report.hardDeleted++; $null = $pending.Remove($row); continue }
                $row.hardDeleteError = $h.Error; $row.hardDeleteHttp = $h.ExitCode
            }
            if ($pending.Count -eq 0 -or $waited -ge $DeletedItemsWaitSeconds) { break }
            $step = [Math]::Min($delay, $DeletedItemsWaitSeconds - $waited)
            Start-EntraBackoff -Seconds $step; $waited += $step; $delay = [Math]::Min($delay * 2, 15)
        }
        # whatever is left: a confirmed absence (live 404 and deletedItems 404 after the whole wait) is gone; everything else is a failure that stays visible
        foreach ($row in @($pending)) {
            $st = Get-EntraObjectState -Kind $row.kind -Id $row.id
            if ($st.live -eq 'absent' -and $st.deleted -eq 'absent') { $row.hardDeleted = $true; $row.note = "never appeared in deletedItems within $DeletedItemsWaitSeconds s; live and deletedItems GET both 404"; $null = $pending.Remove($row); continue }
            $row.hardDeleted = $false
            if (-not $row.ContainsKey('hardDeleteError') -or -not $row.hardDeleteError) { $row.hardDeleteError = "live $($st.live), deletedItems $($st.deleted) $($st.error)".Trim() }
            Write-Warn "Permanent delete of $($row.kind) $($row.id) did not complete within $DeletedItemsWaitSeconds s: $($row.hardDeleteError)"
            if ($row.status -ne 'failed') { $row.status = 'failed'; $report.failed++ }
        }
        # read back everything that was recorded or found: only what is gone from live AND deletedItems counts as clean
        $residue = [System.Collections.Generic.List[object]]::new()
        foreach ($row in @($rows | Where-Object { $_.kind -ne 'appRoleAssignment' -and $_.status -ne 'skipped' })) {
            $st = Get-EntraObjectState -Kind $row.kind -Id $row.id
            # DEV-048: Graph replicates a permanent delete with a lag (observed: "present in deletedItems" right after its delete, 404 five minutes later). Read again with backoff before it counts as residue.
            $readWaited = 0.0; $readDelay = 2.0
            while (($st.live -ne 'absent' -or $st.deleted -ne 'absent') -and $readWaited -lt $ReadBackWaitSeconds) {
                $step = [Math]::Min($readDelay, $ReadBackWaitSeconds - $readWaited)
                Start-EntraBackoff -Seconds $step; $readWaited += $step; $readDelay = [Math]::Min($readDelay * 2, 15)
                if ($st.deleted -eq 'present' -and $row.status -in @('removed', 'softDeleted')) { $null = Invoke-Graph -Method DELETE -Path "/directory/deletedItems/$($row.id)" -AllowFail }   # the permanent delete may not have been applied yet
                $st = Get-EntraObjectState -Kind $row.kind -Id $row.id
            }
            foreach ($w in @(@('live', $st.live), @('deletedItems', $st.deleted))) {
                if ($w[1] -ne 'absent') { $residue.Add(@{ where = $w[0]; state = $w[1]; kind = $row.kind; id = $row.id; displayName = $row.displayName }) }
            }
            if ($st.live -ne 'absent' -or $st.deleted -ne 'absent') {
                $row.hardDeleted = $false
                if ($row.status -ne 'failed') { $row.status = 'failed'; $row.error = "still found after removal (live $($st.live), deletedItems $($st.deleted))"; $report.failed++ }
            }
        }
        $report.residue = $residue.ToArray()
        foreach ($x in $report.residue) { Write-Warn "RESIDUE: $($x.kind) $($x.id) $($x.displayName) is $($x.state) $($x.where)." }
        if (-not $KeepCredentialFile) { $report.credentialFileRemoved = [bool](Remove-DemoCredentialFile -Environment $Environment) }
        $report.ok = ($report.failed -eq 0) -and ($report.residue.Count -eq 0)
        $mp = Get-EntraManifestPath -Environment $Environment
        if ($report.ok -and (Test-Path $mp)) {
            $m = Read-EntraManifest -Environment $Environment
            $m.removedUtc = Get-UtcStamp
            $m.removalReport = @($rows | ForEach-Object { @{ kind = $_.kind; id = $_.id; status = $_.status } })
            Save-EntraManifest -Environment $Environment -Manifest $m -Removed
            Remove-Item -Path $mp -Force
            $report.manifestArchived = $true
        }
    }
    $report.items = @($rows)
    return $report
}

function Get-EntraResidue {
    <# Read-only: every recorded object ID (active and removed manifest) and every marker object (live and in deletedItems) that still exists live or in deletedItems, or whose state cannot be read
       (an unreadable object is residue until proven gone). Empty = clean. #>
    param([Parameter(Mandatory)][string]$Environment)
    $ids = @{}
    foreach ($removed in @($false, $true)) {
        foreach ($e in @((Read-EntraManifest -Environment $Environment -Removed:$removed).entries)) { if ($e.kind -notin @('appRoleAssignment', 'roleAssignment')) { $ids["$($e.kind)/$($e.id)"] = @{ kind = [string]$e.kind; id = [string]$e.id; displayName = [string](Get-Prop $e 'displayName' '') } } }
    }
    foreach ($m in @(@(Get-EntraMarkerObjects -Environment $Environment) + @(Get-EntraDeletedMarkerObjects -Environment $Environment))) { $ids["$($m.kind)/$($m.id)"] = @{ kind = $m.kind; id = $m.id; displayName = $m.displayName } }
    $residue = [System.Collections.Generic.List[object]]::new()
    foreach ($v in $ids.Values) {
        $st = Get-EntraObjectState -Kind $v.kind -Id $v.id
        if ($st.live -eq 'present') { $residue.Add(@{ where = 'live'; kind = $v.kind; id = $v.id; displayName = $v.displayName }) }
        elseif ($st.live -eq 'unknown') { $residue.Add(@{ where = 'live-unreadable'; kind = $v.kind; id = $v.id; displayName = $v.displayName; error = $st.error }) }
        if ($st.deleted -eq 'present') { $residue.Add(@{ where = 'deletedItems'; kind = $v.kind; id = $v.id; displayName = $v.displayName }) }
        elseif ($st.deleted -eq 'unknown') { $residue.Add(@{ where = 'deletedItems-unreadable'; kind = $v.kind; id = $v.id; displayName = $v.displayName; error = $st.error }) }
    }
    return $residue.ToArray()
}

function Get-FoundryAgentIdentityObjects {
    <#
    .SYNOPSIS READ-ONLY discovery of the Entra Agent ID objects that Foundry created for the demo (DEV-035): `agentIdentityBlueprint` applications, their blueprint principals and `agentIdentity` service principals.
    .DESCRIPTION Foundry creates them per project and per agent, named `aif-cs22demo-<env>-<token>-...-AgentIdentity[Blueprint]` and tagged `accountName:<account>`. They are NOT recorded in the demo manifest and the deployer has no
              Graph permission to delete them (project decision: the Global Administrator removes them). Deleting the agents first (predown, `Deploy-Agents.ps1 -DeleteAll`) lets Foundry remove the per-agent objects itself.
              A hit needs the display-name prefix `aif-cs22demo-<env>-` OR the tag `accountName:<one of -AccountNames>`; both are verified client-side.
    .OUTPUTS  @{ items = @(@{ kind; id; appId; displayName; role; account }); errors = @(string); checked = $true }. An unreadable endpoint is an ERROR, never "clean".
    #>
    param([Parameter(Mandatory)][string]$Environment, [string[]]$AccountNames = @())
    $prefix = "aif-cs22demo-$Environment-"
    $accounts = @($AccountNames | Where-Object { $_ } | ForEach-Object { $_.ToLowerInvariant() })
    $found = @{}; $errors = [System.Collections.Generic.List[string]]::new()
    $f = [uri]::EscapeDataString("startswith(displayName,'$($prefix.Replace("'", "''"))')")
    foreach ($pair in @(@('application', '/applications'), @('servicePrincipal', '/servicePrincipals'))) {
        # Agent ID types are Graph beta subtypes of application / servicePrincipal: ask v1.0 and beta; an object is a hit from either, and only both failing is an error
        $failed = 0; $pairErrors = [System.Collections.Generic.List[string]]::new()
        foreach ($base in @('https://graph.microsoft.com/v1.0', 'https://graph.microsoft.com/beta')) {
            $items = Get-GraphAll -Path "$($pair[1])?`$filter=$f&`$select=id,appId,displayName,tags" -BaseUrl $base -AllowFail
            if (Test-AzFailed $items) { $failed++; $pairErrors.Add("$($pair[0]) ($(($base -split '/')[-1])): HTTP $($items.ExitCode) $($items.Error)"); continue }
            foreach ($i in $items) {
                $name = [string](Get-Prop $i 'displayName' ''); $tags = @(@(Get-Prop $i 'tags' @()) | ForEach-Object { [string]$_ })
                $acct = @($tags | Where-Object { $_ -like 'accountName:*' }) | Select-Object -First 1
                $acctName = if ($acct) { $acct.Substring('accountName:'.Length) } else { '' }
                $isMine = $name.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or ($acctName -and ($accounts -contains $acctName.ToLowerInvariant()))
                if (-not $isMine) { continue }
                $role = if ($name -match 'AgentIdentityBlueprint') { 'blueprint' } elseif ($name -match 'AgentIdentity') { 'agentIdentity' } else { 'other' }
                $found["$($pair[0])/$($i.id)"] = @{ kind = $pair[0]; id = [string]$i.id; appId = [string](Get-Prop $i 'appId' ''); displayName = $name; role = $role; account = $acctName }
            }
        }
        if ($failed -ge 2) { foreach ($x in $pairErrors) { $errors.Add($x) } }   # one endpoint answered: the other (beta) may simply not be reachable; both failing is an error
    }    return @{ items = @($found.Values | Sort-Object { $_.kind }, { $_.displayName }); errors = @($errors); checked = $true }
}

function Format-FoundryAgentIdentityAdminSteps {
    <# The exact IDs and the Graph / portal route for the tenant administrator (project decision: the deployer has no Agent ID Graph permission). Lines of text; no secret. #>
    param([Parameter(Mandatory)][object[]]$Items)
    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add("ADMIN ACTION (Global Administrator or Agent ID Administrator): $(@($Items).Count) Foundry-created Entra Agent ID object(s) of the demo remain. The deployer cannot delete them (HTTP 403, no Agent ID permission, by design).")
    foreach ($i in $Items) { $lines.Add("  - $($i.role) $($i.kind) $($i.id) appId $($i.appId) '$($i.displayName)'") }
    $lines.Add('  Portal: Microsoft Entra admin center > Agent ID (Agent identities, Agent identity blueprints) or App registrations / Enterprise applications, search the display name prefix above, delete, then Deleted applications > Delete permanently.')
    foreach ($i in $Items) {
        $path = if ($i.kind -eq 'application') { 'applications' } else { 'servicePrincipals' }
        $lines.Add("  Graph : az rest --method DELETE --url https://graph.microsoft.com/beta/$path/$($i.id)    then    az rest --method DELETE --url https://graph.microsoft.com/v1.0/directory/deletedItems/$($i.id)")
    }
    return @($lines)
}