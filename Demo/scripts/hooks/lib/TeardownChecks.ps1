#requires -Version 7.0
<#
.SYNOPSIS
    The twelve-item teardown verification (Demo/docs/architecture/cost-and-teardown.md section 6) plus the budget row (DEV-092, item 9). Dot-source after HookCommon.ps1 and Teardown.ps1. READ-ONLY.
.DESCRIPTION
    Invoke-TeardownVerification returns one row per check: pass | fail | warn | skipped | info.
      -Expect Gone     (after azd down): nothing of the demo may be left: no resource group (main and Container Apps infrastructure group), no soft-deleted Key Vault, Cognitive
                       Services or APIM, no orphan role assignment, no tagged or recorded Entra object (live or in deletedItems), no VNet, private endpoint, private DNS zone, NSG or
                       infrastructure group, the operator's DPAPI file gone.
      -Expect Present  (read-only mode, while the estate is up): the "absent" checks are skipped, but the probe resource group and any soft-deleted item that could block
                       the next create are still checked.
    The probe resource group `rg-cs22probe-sdc` and its soft-deleted items are covered by default. Nothing is ever deleted here.
#>
Set-StrictMode -Version Latest

function New-CheckRow {
    param([string]$Id, [string]$Item, [string]$Title, [ValidateSet('pass', 'fail', 'warn', 'skipped', 'info')][string]$Status, [string]$Detail = '')
    return @{ id = $Id; item = $Item; title = $Title; status = $Status; detail = $Detail }
}

function Get-SubscriptionResources {
    <# One subscription-wide listing (names, types, groups only). #>
    # DEV-062: tags are read too: a resource tagged azd-env-name=<env> belongs to the estate whatever its name (salted Foundry account, a group outside the usual naming)
    $r = Invoke-Az -ArgList @('resource', 'list', '--query', '[].{name:name,type:type,rg:resourceGroup,tags:tags}', '--output', 'json') -AllowFail
    if (Test-AzFailed $r) { return @{ ok = $false; error = $r.Error; items = @() } }
    return @{ ok = $true; error = ''; items = @(@($r) | Where-Object { $_ }) }
}

function Invoke-TeardownVerification {
    param(
        [Parameter(Mandatory)][string]$Environment,
        [ValidateSet('Gone', 'Present')][string]$Expect = 'Gone',
        [switch]$SkipProbe,
        [switch]$StrictLogAnalytics
    )
    $rows = [System.Collections.Generic.List[hashtable]]::new()
    $gone = ($Expect -eq 'Gone')
    $rg = "rg-cs22demo-$Environment-sdc"
    $snap = Read-TeardownSnapshot -Environment $Environment
    $patterns = Get-DemoNamePatterns -Environment $Environment -IncludeProbe:(-not $SkipProbe)
    $soft = Get-SoftDeletedItems
    foreach ($e in $soft.errors) { $rows.Add((New-CheckRow 'listing' '-' 'Listing soft-deleted items' 'warn' $e)) }

    # 1 APIM soft delete
    $hit = @($soft.apim | Where-Object { Test-NameMatch -Name $_.name -Prefixes $patterns.apim -Exact (Get-SnapshotNames $snap 'Microsoft.ApiManagement/service') } | ForEach-Object { $_.name })
    $rows.Add((New-CheckRow 'apim-soft-delete' '1' 'No soft-deleted API Management service' $(if ($hit.Count) { 'fail' } else { 'pass' }) $(if ($hit.Count) { "soft-deleted: $($hit -join ', '). Purge: az apim deletedservice purge --service-name <name> --location $($script:DemoConst.Location)" } else { '' })))
    # 2 Log Analytics soft delete
    $hit = @($soft.logAnalytics | Where-Object { Test-NameMatch -Name $_.name -Prefixes $patterns.logAnalytics -Exact (Get-SnapshotNames $snap 'Microsoft.OperationalInsights/workspaces') } | ForEach-Object { $_.name })
    $rows.Add((New-CheckRow 'law-soft-delete' '2' 'No soft-deleted Log Analytics workspace (or accepted: unique <tok> suffix)' $(if ($hit.Count) { if ($StrictLogAnalytics) { 'fail' } else { 'warn' } } else { 'pass' }) $(if ($hit.Count) { "soft-deleted for 14 days: $($hit -join ', '); the name carries the <tok> suffix, so a new deployment does not clash" } else { '' })))
    # 3 Key Vault and Cognitive Services soft delete
    $hit = @($soft.keyVault | Where-Object { Test-NameMatch -Name $_.name -Prefixes $patterns.keyVault -Exact (Get-SnapshotNames $snap 'Microsoft.KeyVault/vaults') } | ForEach-Object { $_.name })
    $rows.Add((New-CheckRow 'keyvault-soft-delete' '3' 'No soft-deleted Key Vault' $(if ($hit.Count) { 'fail' } else { 'pass' }) $(if ($hit.Count) { "soft-deleted: $($hit -join ', '). Purge: az keyvault purge --name <name> --location $($script:DemoConst.Location)" } else { '' })))
    $hit = @($soft.cognitive | Where-Object { Test-FoundryAccountMatch -Item $_ -Environment $Environment -Prefixes $patterns.cognitive -Exact (Get-FoundryAccountExactNames $snap) } | ForEach-Object { $_.name })
    $rows.Add((New-CheckRow 'cognitive-soft-delete' '3' 'No soft-deleted Cognitive Services account' $(if ($hit.Count) { 'fail' } else { 'pass' }) $(if ($hit.Count) { "soft-deleted: $($hit -join ', ')" } else { '' })))

    # 8 probe resource group
    $probeGone = -not (Get-DemoResourceGroupExists -Name 'rg-cs22probe-sdc')
    $rows.Add((New-CheckRow 'probe-rg' '8' 'Probe resource group rg-cs22probe-sdc is absent' $(if ($SkipProbe) { 'skipped' } elseif ($probeGone) { 'pass' } else { 'fail' }) $(if (-not $SkipProbe -and -not $probeGone) { 'rg-cs22probe-sdc still exists: run Demo/scripts/probes/Remove-ProbeResources.ps1' } else { '' })))

    if (-not $gone) {
        foreach ($x in @(@('storage-absent', '4', 'Storage account absent'), @('acs-absent', '5', 'ACS and Email service absent'), @('entra-clean', '6', 'No demo Entra object left'), @('foundry-agent-identities', '6', 'No Foundry-created Entra Agent ID object left'), @('role-assignments', '7', 'No orphan role assignments'),
                @('groups-absent', '9', 'Resource groups absent'), @('budget-absent', '9', 'Resource-group budget absent'), @('vnet-absent', '10', 'VNet absent'), @('pe-dns-absent', '11', 'Private endpoints, NICs, DNS zones and links absent'), @('nsg-infra-absent', '12', 'NSGs and Container Apps infrastructure group absent'))) {
            $rows.Add((New-CheckRow $x[0] $x[1] $x[2] 'skipped' 'Expect Present: the estate is up (read-only mode)'))
        }
    }
    else {
        $res = Get-SubscriptionResources
        $items = @($res.items)
        $envRx = [regex]::Escape($Environment)
        $mine = { param($i) ([string]$i.rg) -ieq $rg -or ([string]$i.rg) -ieq "$rg-cae" -or ([string]$i.name) -match "cs22demo-?$envRx" -or ([string](Get-Prop (Get-Prop $i 'tags' $null) 'azd-env-name' '')) -ieq $Environment }   # prefix match: also covers kvcs22demo<env><tok> and stcs22demo<env><tok>; the tag azd-env-name finds the salted Foundry account (aif-cs22demo-<env>-<salt>) and anything else the estate tagged
        $left = @($items | Where-Object { & $mine $_ })
        $listWarn = if ($res.ok) { '' } else { "resource listing failed: $($res.error)" }
        # 4 storage, 5 ACS
        $x = @($left | Where-Object { $_.type -ieq 'Microsoft.Storage/storageAccounts' } | ForEach-Object { $_.name })
        $rows.Add((New-CheckRow 'storage-absent' '4' 'Storage account absent (immutability policy did not block the delete)' $(if (-not $res.ok) { 'warn' } elseif ($x.Count) { 'fail' } else { 'pass' }) $(if ($x.Count) { "left: $($x -join ', ')" } else { $listWarn })))
        $x = @($left | Where-Object { $_.type -imatch '^Microsoft\.Communication/' } | ForEach-Object { "$($_.type)/$($_.name)" })
        $rows.Add((New-CheckRow 'acs-absent' '5' 'ACS and Email service absent' $(if (-not $res.ok) { 'warn' } elseif ($x.Count) { 'fail' } else { 'pass' }) $(if ($x.Count) { "left: $($x -join ', ')" } else { $listWarn })))
        # 6 Entra
        $residue = @(Get-EntraResidue -Environment $Environment)
        $dpapi = $false; try { $dpapi = Test-Path (Get-DemoSecretDir -Environment $Environment) } catch { }
        $rows.Add((New-CheckRow 'entra-clean' '6' 'No tagged or recorded Entra object (live or in deletedItems); DPAPI file gone' $(if ($residue.Count -or $dpapi) { 'fail' } else { 'pass' }) $(if ($residue.Count -or $dpapi) { "left: $(($residue | ForEach-Object { "$($_.kind) $($_.id) in $($_.where)" }) -join '; ')$(if ($dpapi) { ' ; DPAPI folder present' })" } else { '' })))
        # 6b Foundry-created Entra Agent ID objects (DEV-035): not in the manifest, the deployer cannot delete them (project decision). REPORTED with exact IDs for the tenant administrator, never a failure of the SPN's teardown.
        $acctNames = @(@(Get-SnapshotNames $snap 'Microsoft.CognitiveServices/accounts') + @([Environment]::GetEnvironmentVariable('FOUNDRY_ACCOUNT_NAME')) | Where-Object { $_ })
        try { $agentIds = Get-FoundryAgentIdentityObjects -Environment $Environment -AccountNames $acctNames }
        catch { $agentIds = @{ items = @(); errors = @("discovery failed: $(Hide-Secrets $_.Exception.Message)"); checked = $false } }
        $agentIdItems = @(@($agentIds.items) | Where-Object { $_ })
        $agentIdErrors = @(@($agentIds.errors) | Where-Object { $_ })
        $agentIdDetail = if ($agentIdItems.Count) { "RESIDUE (tenant administrator action, the deployer cannot delete Agent ID objects): $(($agentIdItems | ForEach-Object { "$($_.role) $($_.kind) $($_.id) '$($_.displayName)'" }) -join '; ')"  } elseif ($agentIdErrors.Count) { "could not be read, so not proven clean: $($agentIdErrors -join ' | ')" } else { '' }
        $rows.Add((New-CheckRow 'foundry-agent-identities' '6' 'No Foundry-created Entra Agent ID object left (blueprints, blueprint principals, agent identities)' $(if ($agentIdItems.Count -or $agentIdErrors.Count) { 'warn' } else { 'pass' }) $agentIdDetail))
        # 7 role assignments
        $ra = Invoke-Az -ArgList @('role', 'assignment', 'list', '--all', '--query', '[].{id:id,scope:scope,principalId:principalId,principalType:principalType}', '--output', 'json') -AllowFail
        if (Test-AzFailed $ra) { $rows.Add((New-CheckRow 'role-assignments' '7' 'No orphan role assignments' 'warn' "listing failed: $($ra.Error)")) }
        else {
            $pids = @(); if ($snap -and (Get-Prop $snap 'principals')) { $pids = @($snap.principals.Values | ForEach-Object { [string]$_ }) }
            $orphans = @(@($ra) | Where-Object { $_ -and (([string]$_.scope) -imatch "/resourceGroups/$([regex]::Escape($rg))(/|$)" -or ($pids -contains [string]$_.principalId)) })
            $rows.Add((New-CheckRow 'role-assignments' '7' 'No orphan role assignments' $(if ($orphans.Count) { 'fail' } else { 'pass' }) $(if ($orphans.Count) { "$($orphans.Count) assignment(s) still reference the demo group or its identities: $(($orphans | Select-Object -First 5 | ForEach-Object { $_.id }) -join '; ')" } else { '' })))
        }
        # 9 groups
        $groupsLeft = [System.Collections.Generic.List[string]]::new()
        if (Get-DemoResourceGroupExists -Name $rg) { $groupsLeft.Add($rg) }
        if (Get-DemoResourceGroupExists -Name "$rg-cae") { $groupsLeft.Add("$rg-cae") }
        $mg = Invoke-Az -ArgList @('group', 'list', '--query', "[?starts_with(name,'ME_') && contains(name,'cs22demo-$Environment')].name", '--output', 'json') -AllowFail
        if (-not (Test-AzFailed $mg)) { foreach ($n in @($mg)) { if ($n) { $groupsLeft.Add([string]$n) } } }
        $rows.Add((New-CheckRow 'groups-absent' '9' 'Resource group and Container Apps infrastructure group absent' $(if ($groupsLeft.Count) { 'fail' } else { 'pass' }) $(if ($groupsLeft.Count) { "left: $($groupsLeft -join ', ')" } else { '' })))
        # 9b budget (DEV-092): the resource-group-scope budget outlives its group, so the group check alone never sees it; looked up BY ID (recorded in the snapshot, or the deterministic id)
        $bl = Get-DemoBudgetsLeft -Environment $Environment -ResourceGroup $rg -Snapshot $snap
        $rows.Add((New-CheckRow 'budget-absent' '9' "Resource-group budget $(Get-DemoBudgetName -Environment $Environment) absent (it outlives the group: it is deleted by id)" $(if (@($bl.items).Count) { 'fail' } elseif (-not $bl.ok) { 'warn' } else { 'pass' }) $(if (@($bl.items).Count) { "left: $((@($bl.items) | ForEach-Object { $_.id }) -join ', '). Re-run postdown, or ARM DELETE <id>?api-version=$($script:BudgetApiVersion)" } elseif (-not $bl.ok) { "could not be read, so not proven absent: $($bl.error)" } else { '' })))
        # 10 VNet, 11 PE / NIC / zones / links, 12 NSG
        $x = @($left | Where-Object { $_.type -ieq 'Microsoft.Network/virtualNetworks' } | ForEach-Object { $_.name })
        $rows.Add((New-CheckRow 'vnet-absent' '10' 'VNet absent (no delegated subnet or service association link left)' $(if (-not $res.ok) { 'warn' } elseif ($x.Count) { 'fail' } else { 'pass' }) $(if ($x.Count) { "left: $($x -join ', ')" } else { $listWarn })))
        $x = @($left | Where-Object { $_.type -imatch '^Microsoft\.Network/(privateEndpoints|networkInterfaces|privateDnsZones)' } | ForEach-Object { "$($_.type)/$($_.name)" })
        $rows.Add((New-CheckRow 'pe-dns-absent' '11' 'Private endpoints, NICs, private DNS zones and links absent' $(if (-not $res.ok) { 'warn' } elseif ($x.Count) { 'fail' } else { 'pass' }) $(if ($x.Count) { "left: $($x -join ', ')" } else { $listWarn })))
        $x = @($left | Where-Object { $_.type -ieq 'Microsoft.Network/networkSecurityGroups' } | ForEach-Object { $_.name })
        $rows.Add((New-CheckRow 'nsg-infra-absent' '12' 'NSGs absent (the infrastructure group is item 9)' $(if (-not $res.ok) { 'warn' } elseif ($x.Count) { 'fail' } else { 'pass' }) $(if ($x.Count) { "left: $($x -join ', ')" } else { $listWarn })))
        $others = @($left | Where-Object { $_.type -inotmatch '^Microsoft\.(Storage/storageAccounts|Communication/|Network/)' })
        if ($others.Count) { $rows.Add((New-CheckRow 'other-resources' '9' 'No other demo resource left' 'fail' "left: $(($others | Select-Object -First 10 | ForEach-Object { "$($_.type)/$($_.name)" }) -join ', ')")) }
    }
    $rows.Add((New-CheckRow 'cost-meters' '9' 'Cost Management shows zero running meters the next day (Private Link and Private DNS included)' 'info' 'Manual: check the Cost analysis view the day after the teardown.'))
    $summary = @{ pass = 0; fail = 0; warn = 0; skipped = 0; info = 0 }
    foreach ($r in $rows) { $summary[$r.status]++ }
    $adminSteps = @(); $idResidue = @()
    if ($gone -and (Test-Path variable:agentIdItems) -and $agentIdItems.Count) { $idResidue = @($agentIdItems); $adminSteps = @(Format-FoundryAgentIdentityAdminSteps -Items $agentIdItems) }
    return @{ environment = $Environment; expect = $Expect; generatedUtc = (Get-UtcStamp); rows = @($rows); summary = $summary; ok = ($summary.fail -eq 0); agentIdentityResidue = $idResidue; adminSteps = $adminSteps }
}
