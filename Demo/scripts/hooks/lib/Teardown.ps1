#requires -Version 7.0
<#
.SYNOPSIS
    Teardown helpers of the postdown hook and the verification script. Dot-source after HookCommon.ps1.
.DESCRIPTION
    Twelve-item checklist: Demo/docs/architecture/cost-and-teardown.md section 6. This file implements the Azure parts:
      * soft-delete purges: API Management (`az apim deletedservice purge`), Key Vault (`az keyvault purge`), Cognitive Services (`az cognitiveservices account purge`);
      * Log Analytics soft delete: the workspace name carries the <tok> suffix, so a soft-deleted workspace (14 days) never clashes with a new one: it is REPORTED, not purged
        (a purge needs the group, which no longer exists);
      * the delegated-subnet retry (items 10 and 11): `azd down` deletes the group and ARM orders most of it; on `InUseSubnetCannotBeDeleted` or a service-association-link error the
        hook deletes the Function app and the Container Apps environment explicitly, unlinks an ACS Email domain if that is the blocker, waits (the environment delete alone took 25.7
        minutes in G0) and re-issues the group delete every 60 s for up to 45 minutes, then names the holder. A private DNS zone is never deleted explicitly straight after its VNet link
        (G0 D25): the group delete removes zones after the links.
#>
Set-StrictMode -Version Latest

$script:WebApiVersion = '2024-04-01'
$script:ContainerAppsApiVersion = '2024-03-01'

function Read-TeardownSnapshot {
    param([Parameter(Mandatory)][string]$Environment)
    $p = Join-Path (Get-AzdEnvDir $Environment) 'teardown-snapshot.json'
    if (Test-Path $p) { return (Get-Content $p -Raw | ConvertFrom-Json -AsHashtable -Depth 10) }
    return $null
}

function Get-SnapshotNames {
    <# Names of resources of a type (case-insensitive) from the snapshot; empty when there is no snapshot. #>
    param($Snapshot, [Parameter(Mandatory)][string]$Type)
    if (-not $Snapshot) { return @() }
    return @(@(Get-Prop $Snapshot 'resources' @()) | Where-Object { ([string]$_.type) -ieq $Type } | ForEach-Object { [string]$_.name })
}

function Get-DemoNamePatterns {
    <# Prefixes that identify the demo's own soft-deleted items when there is no snapshot (resource-table naming). #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$IncludeProbe)
    $p = [ordered]@{
        apim = @("apim-cs22demo-$Environment-")
        keyVault = @("kv-cs22demo-$Environment-", "kvcs22demo$Environment")
        cognitive = @("aif-cs22demo-$Environment-")
        logAnalytics = @("log-cs22demo-$Environment-")
    }
    if ($IncludeProbe) { $p.apim += 'apim-cs22p-'; $p.keyVault += 'kvcs22p'; $p.cognitive += 'aifcs22p'; $p.logAnalytics += 'log-cs22p-' }
    return $p
}

function Test-NameMatch { param([string]$Name, [string[]]$Prefixes, [string[]]$Exact = @()) return (($Exact -contains $Name) -or [bool]($Prefixes | Where-Object { $Name.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) })) }

function Get-FoundryAccountExactNames {
    <# DEV-062: the Foundry account name is no longer derivable from the environment alone (`aif-cs22demo-<env>-<salt>`): the exact names are the teardown snapshot, the snapshot's own `foundryAccountName` and
       FOUNDRY_ACCOUNT_NAME of the azd environment (the output of main.bicep). #>
    param($Snapshot)
    $n = [System.Collections.Generic.List[string]]::new()
    foreach ($x in (Get-SnapshotNames $Snapshot 'Microsoft.CognitiveServices/accounts')) { $n.Add($x) }
    if ($Snapshot) { $s = [string](Get-Prop $Snapshot 'foundryAccountName' ''); if ($s) { $n.Add($s) } }
    $e = [Environment]::GetEnvironmentVariable('FOUNDRY_ACCOUNT_NAME'); if ($e) { $n.Add($e) }
    return @($n | Select-Object -Unique)
}

function Test-FoundryAccountMatch {
    <# Pure (DEV-062). Is this (soft-deleted or live) Cognitive Services account one of this environment's? Yes when its name is a known exact name, starts with `aif-cs22demo-<env>-` (a salted name
       `aif-cs22demo-<env>-<salt>` included; also the probe prefix when asked), or it carries the tag `azd-env-name=<env>` and a demo name (`aif-cs22demo-`): the tag discovers an account whose name is not known
       any more (a lost snapshot, an old salt). A foreign account is never matched. `Item.tags` is a hashtable or an object. #>
    param([Parameter(Mandatory)]$Item, [Parameter(Mandatory)][string]$Environment, [string[]]$Prefixes = @(), [string[]]$Exact = @())
    $name = [string](Get-Prop $Item 'name' '')
    if (-not $name) { return $false }
    if (Test-NameMatch -Name $name -Prefixes (@("aif-cs22demo-$Environment-") + $Prefixes) -Exact $Exact) { return $true }
    $tag = [string](Get-Prop (Get-Prop $Item 'tags' $null) 'azd-env-name' '')
    return ($tag -ieq $Environment -and $name.StartsWith('aif-cs22demo-', [StringComparison]::OrdinalIgnoreCase))
}

function Get-SoftDeletedItems {
    <# Read-only. @{ apim = @(@{name; location}); keyVault = @(...); cognitive = @(@{name; resourceGroup; location}); logAnalytics = @(@{name}); errors = @() } #>
    $out = @{ apim = @(); keyVault = @(); cognitive = @(); logAnalytics = @(); errors = @() }
    $a = Invoke-Arm -Method GET -IdPath "/subscriptions/$($script:DemoConst.SubscriptionId)/providers/Microsoft.ApiManagement/deletedservices" -ApiVersion $script:ApimApiVersion -AllowFail
    if (Test-AzFailed $a) { $out.errors += "apim: $($a.Error)" } else { $out.apim = @(@(Get-Prop $a 'value' @()) | ForEach-Object { @{ name = [string]$_.name; location = [string](Get-PropPath $_ 'properties.location') } }) }
    $k = Invoke-Az -ArgList @('keyvault', 'list-deleted', '--output', 'json') -AllowFail
    if (Test-AzFailed $k) { $out.errors += "keyvault: $($k.Error)" } else { $out.keyVault = @(@($k) | Where-Object { $_ } | ForEach-Object { @{ name = [string]$_.name; location = [string](Get-PropPath $_ 'properties.location') } }) }
    $c = Invoke-Az -ArgList @('cognitiveservices', 'account', 'list-deleted', '--output', 'json') -AllowFail
    if (Test-AzFailed $c) { $out.errors += "cognitiveservices: $($c.Error)" }
    else {
        $out.cognitive = @(@($c) | Where-Object { $_ } | ForEach-Object {
                $rgName = if ([string]$_.id -match '/resourceGroups/([^/]+)/') { $Matches[1] } else { '' }
                @{ name = [string]$_.name; resourceGroup = $rgName; location = [string]$(if ($_.location) { $_.location } else { Get-PropPath $_ 'properties.location' }); tags = (Get-Prop $_ 'tags' $null) }
            })
    }
    $l = Invoke-Az -ArgList @('monitor', 'log-analytics', 'workspace', 'list-deleted-workspaces', '--output', 'json') -AllowFail
    if (Test-AzFailed $l) { $out.errors += "log-analytics: $($l.Error)" } else { $out.logAnalytics = @(@($l) | Where-Object { $_ } | ForEach-Object { @{ name = [string]$_.name } }) }
    return $out
}

function Invoke-SoftDeletePurge {
    <# Purges the demo's soft-deleted APIM, Key Vault and Cognitive Services items. Returns rows @{ item; name; status }. Log Analytics is reported (unique <tok> suffix, 14-day expiry). #>
    param([Parameter(Mandatory)][string]$Environment, $Snapshot, [switch]$IncludeProbe)
    $patterns = Get-DemoNamePatterns -Environment $Environment -IncludeProbe:$IncludeProbe
    $soft = Get-SoftDeletedItems
    $rows = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($e in $soft.errors) { $rows.Add(@{ item = 'list'; name = ''; status = "warn: $e" }) }
    $loc = $script:DemoConst.Location
    foreach ($i in $soft.apim) {
        if (-not (Test-NameMatch -Name $i.name -Prefixes $patterns.apim -Exact (Get-SnapshotNames $Snapshot 'Microsoft.ApiManagement/service'))) { continue }
        $r = Invoke-Az -ArgList @('apim', 'deletedservice', 'purge', '--service-name', $i.name, '--location', $loc) -AllowFail
        $rows.Add(@{ item = 'apim'; name = $i.name; status = $(if (Test-AzFailed $r) { "failed: $($r.Error)" } else { 'purged' }) })
    }
    foreach ($i in $soft.keyVault) {
        if (-not (Test-NameMatch -Name $i.name -Prefixes $patterns.keyVault -Exact (Get-SnapshotNames $Snapshot 'Microsoft.KeyVault/vaults'))) { continue }
        $l = if ($i.location) { $i.location } else { $loc }
        $r = Invoke-Az -ArgList @('keyvault', 'purge', '--name', $i.name, '--location', $l) -AllowFail
        $rows.Add(@{ item = 'keyvault'; name = $i.name; status = $(if (Test-AzFailed $r) { "failed: $($r.Error)" } else { 'purged' }) })
    }
    foreach ($i in $soft.cognitive) {
        # DEV-062: salted names (`aif-cs22demo-<env>-<salt>`) match the prefix; the tag azd-env-name finds an account whose name is not known any more
        if (-not (Test-FoundryAccountMatch -Item $i -Environment $Environment -Prefixes $patterns.cognitive -Exact (Get-FoundryAccountExactNames $Snapshot))) { continue }
        $l = if ($i.location) { $i.location } else { $loc }
        $r = Invoke-Az -ArgList @('cognitiveservices', 'account', 'purge', '--name', $i.name, '--resource-group', $i.resourceGroup, '--location', $l) -AllowFail
        $rows.Add(@{ item = 'cognitive-services'; name = $i.name; status = $(if (Test-AzFailed $r) { "failed: $($r.Error)" } else { 'purged' }) })
    }
    foreach ($i in $soft.logAnalytics) {
        if (Test-NameMatch -Name $i.name -Prefixes $patterns.logAnalytics -Exact (Get-SnapshotNames $Snapshot 'Microsoft.OperationalInsights/workspaces')) {
            $rows.Add(@{ item = 'log-analytics'; name = $i.name; status = 'soft-deleted (14 days); the <tok> suffix in the name prevents a clash; not purged' })
        }
    }
    return @($rows)
}

function Get-GroupDeleteBlocker {
    <# Classifies an error text of a failed group delete. 'subnet' | 'acs' | 'other'. #>
    param([string]$ErrorText)
    if ($ErrorText -match '(?i)InUseSubnetCannotBeDeleted|ServiceAssociationLink|subnet.*in use|SubnetIsInUse|delegat') { return 'subnet' }
    if ($ErrorText -match '(?i)linkedDomains|CommunicationServices|domain.*linked|EmailService') { return 'acs' }
    return 'other'
}

function Remove-ExplicitBlockers {
    <# Deletes, by name, the resources that hold the delegated subnets: the Function app and the Container Apps environment (snapshot names). ARM deletes are asynchronous (202). #>
    param([Parameter(Mandatory)][string]$ResourceGroup, $Snapshot)
    $rows = [System.Collections.Generic.List[string]]::new()
    $base = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers"
    foreach ($n in (Get-SnapshotNames $Snapshot 'Microsoft.Web/sites')) {
        $r = Invoke-Arm -Method DELETE -IdPath "$base/Microsoft.Web/sites/$n" -ApiVersion $script:WebApiVersion -AllowFail
        $rows.Add("function app ${n}: $(if (Test-AzFailed $r) { "HTTP $($r.ExitCode)" } else { 'delete requested' })")
    }
    foreach ($n in (Get-SnapshotNames $Snapshot 'Microsoft.App/managedEnvironments')) {
        $r = Invoke-Arm -Method DELETE -IdPath "$base/Microsoft.App/managedEnvironments/$n" -ApiVersion $script:ContainerAppsApiVersion -AllowFail
        $rows.Add("container apps environment ${n}: $(if (Test-AzFailed $r) { "HTTP $($r.ExitCode)" } else { 'delete requested (about 26 minutes)' })")
    }
    return @($rows)
}

function Remove-AcsDomainLinks {
    <# ACS Email: a communication service that still links the managed domain can block the delete. Unlinks every linked domain of every communication service in the group. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, $Snapshot)
    $n = 0
    foreach ($name in (Get-SnapshotNames $Snapshot 'Microsoft.Communication/CommunicationServices')) {
        $id = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.Communication/communicationServices/$name"
        $r = Invoke-Arm -Method PATCH -IdPath $id -ApiVersion '2023-04-01' -Body @{ properties = @{ linkedDomains = @() } } -AllowFail
        if (-not (Test-AzFailed $r)) { $n++ }
    }
    return $n
}

function Remove-GroupWithRetry {
    <#
    .SYNOPSIS Deletes a resource group and re-issues the delete when a delegated subnet or service association link lingers. Window 45 minutes, every 60 s (parameters for tests).
    .OUTPUTS  @{ Status = 'absent' | 'deleted' | 'timeout'; Attempts; Blockers = @(...); Holders = @(...) }
    #>
    param(
        [Parameter(Mandatory)][string]$ResourceGroup,
        $Snapshot,
        [int]$WindowMinutes = 45,
        [int]$IntervalSeconds = 60
    )
    $deadline = (Get-Date).AddMinutes($WindowMinutes)
    $attempts = 0; $blockers = [System.Collections.Generic.List[string]]::new(); $explicitDone = $false
    $rgId = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourcegroups/$ResourceGroup"
    do {
        if (-not (Get-DemoResourceGroupExists -Name $ResourceGroup)) { return @{ Status = $(if ($attempts -eq 0) { 'absent' } else { 'deleted' }); Attempts = $attempts; Blockers = @($blockers); Holders = @() } }
        $state = Invoke-Arm -Method GET -IdPath $rgId -ApiVersion '2021-04-01' -AllowFail
        $prov = if (Test-AzFailed $state) { '' } else { [string](Get-PropPath $state 'properties.provisioningState') }
        if ($prov -ne 'Deleting') {
            $attempts++
            $r = Invoke-Arm -Method DELETE -IdPath $rgId -ApiVersion '2021-04-01' -AllowFail
            if (Test-AzFailed $r) {
                $kind = Get-GroupDeleteBlocker -ErrorText $r.Error
                $blockers.Add("attempt ${attempts}: $kind ($(Hide-Secrets $r.Error))")
                if ($kind -eq 'acs') { $null = Remove-AcsDomainLinks -ResourceGroup $ResourceGroup -Snapshot $Snapshot }
                if ($kind -eq 'subnet' -and -not $explicitDone) { foreach ($m in (Remove-ExplicitBlockers -ResourceGroup $ResourceGroup -Snapshot $Snapshot)) { $blockers.Add($m) }; $explicitDone = $true }
            }
            elseif ($attempts -ge 2 -and -not $explicitDone) {
                # the previous delete ended without a deleting group: the failure is asynchronous (a lingering delegated subnet or service association link). Remove the holders explicitly, once.
                $blockers.Add("attempt ${attempts}: the previous delete ended without removing the group; removing the delegated-subnet holders explicitly")
                foreach ($m in (Remove-ExplicitBlockers -ResourceGroup $ResourceGroup -Snapshot $Snapshot)) { $blockers.Add($m) }
                $null = Remove-AcsDomainLinks -ResourceGroup $ResourceGroup -Snapshot $Snapshot
                $explicitDone = $true
            }
        }
        if ($IntervalSeconds -gt 0) { Start-Sleep -Seconds $IntervalSeconds }
    } while ((Get-Date) -lt $deadline)
    $left = @(Invoke-Az -ArgList @('resource', 'list', '--resource-group', $ResourceGroup, '--query', '[].{type:type,name:name}', '--output', 'json') -AllowFail)
    $holders = if ($left.Count -gt 0 -and -not (Test-AzFailed $left[0])) { @($left | ForEach-Object { "$($_.type)/$($_.name)" }) } else { @() }
    return @{ Status = 'timeout'; Attempts = $attempts; Blockers = @($blockers); Holders = $holders }
}

# ---------------------------------------------------------------------------------------------------------------
# DEV-092: the resource-group-scope budget (budget-cs22demo-<env>, infra/modules/governance/budget.bicep) is a Microsoft.Consumption/budgets resource that SURVIVES the delete of its group (proven live in GS run 12c:
# GET by id answered 200 with the group gone). `azd down` therefore never removes it. predown records its id (teardown snapshot `budgetIds`), postdown deletes it by id, verify-teardown looks for it by id.
# ---------------------------------------------------------------------------------------------------------------
function Get-DemoBudgetsLeft {
    <# Read-only. @{ ok; error; items = @(@{ id; name }) }: which of the estate's budgets still exist. By id: GET 200 = present, 404 = absent, anything else = could not tell (ok = $false, never a pass). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ResourceGroup, $Snapshot)
    $items = [System.Collections.Generic.List[hashtable]]::new(); $errors = [System.Collections.Generic.List[string]]::new()
    foreach ($id in (Get-DemoBudgetIds -Environment $Environment -ResourceGroup $ResourceGroup -Snapshot $Snapshot)) {
        $r = Invoke-Arm -Method GET -IdPath $id -ApiVersion $script:BudgetApiVersion -AllowFail
        if (Test-AzFailed $r) { if ([int]$r.ExitCode -ne 404) { $errors.Add("GET $id : HTTP $($r.ExitCode) $(Hide-Secrets ([string]$r.Error))") }; continue }
        $items.Add(@{ id = $id; name = $id.Split('/')[-1] })
    }
    return @{ ok = ($errors.Count -eq 0); error = ($errors -join ' | '); items = @($items) }
}

function Remove-DemoBudgets {
    <# Deletes the estate's budget(s) BY ID (the group may already be gone: the id still addresses the budget). Only ids that Test-DemoBudgetId accepts are touched (exactly budget-cs22demo-<env>).
       Returns rows @{ item = 'budget'; name; id; status } with status deleted | absent | failed: <why>. Idempotent: a budget that is not there is `absent`. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ResourceGroup, $Snapshot)
    $rows = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($id in (Get-DemoBudgetIds -Environment $Environment -ResourceGroup $ResourceGroup -Snapshot $Snapshot)) {
        $name = $id.Split('/')[-1]
        $g = Invoke-Arm -Method GET -IdPath $id -ApiVersion $script:BudgetApiVersion -AllowFail
        if ((Test-AzFailed $g) -and [int]$g.ExitCode -eq 404) { $rows.Add(@{ item = 'budget'; name = $name; id = $id; status = 'absent' }); continue }
        $d = Invoke-Arm -Method DELETE -IdPath $id -ApiVersion $script:BudgetApiVersion -AllowFail
        if (Test-AzFailed $d) { $rows.Add(@{ item = 'budget'; name = $name; id = $id; status = $(if ([int]$d.ExitCode -eq 404) { 'absent' } else { "failed: HTTP $($d.ExitCode) $(Hide-Secrets ([string]$d.Error))" }) }) }
        else { $rows.Add(@{ item = 'budget'; name = $name; id = $id; status = 'deleted' }) }
    }
    return @($rows)
}
