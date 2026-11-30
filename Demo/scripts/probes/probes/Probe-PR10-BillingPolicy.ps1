#requires -Version 7.0
<#
.SYNOPSIS  PR-10 subscription billing model and Azure Policy findings. STRICTLY READ-ONLY. Rewritten (G0 defects D3 and D4).
.DESCRIPTION
    Billing: offer quota ID, spending limit and state, visible billing account, budgets.
    Policy (D4): `az policy assignment list --disable-scope-strict-match` MISSED management-group assignments (3 returned versus 14 effective at G0). This script enumerates assignments
    through the ARM REST API three ways and merges them by ID: (1) the subscription `atScope()` filter, which includes inherited ones, (2) an explicit walk of EVERY management-group ancestor
    of the subscription (ancestor chain from Azure Resource Graph) with `atExactScope()`, (3) the subscription itself. Set and policy definitions are resolved at their real scope
    (management-group custom definitions included) with StrictMode-safe property access (D3: set definitions without `parameters` no longer throw).
    Output: an EFFECT MATRIX per planned resource type (Storage, Key Vault, SQL, Cosmos, AIServices, ACR, Container Apps, APIM, Function, ACS, DTS) with resource type, effect, assignment,
    scope, category and whether it enforces; in Phase Final it is compared with the `publicNetworkAccess` actually observed after create (state azure.pna.*).
    Hard stops (design-level, stop for user input): a Deny on region or SKU for a planned type, and (Final) a planned-public service (Foundry AIServices, APIM, ACR, Function, ...) whose observed
    publicNetworkAccess is Disabled although the plan keeps it public. Public-access policies on Storage, Key Vault and SQL are ACCOMMODATED by the private-networking design.
    Nothing is created or changed.
#>
[CmdletBinding()]
param(
    [string]$TenantId,
    [int]$MaxListed = 80,
    [ValidateSet('Check', 'Final')][string]$Phase = 'Check'
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
$sub = $script:Const.SubscriptionId
$arm = 'https://management.azure.com'
$ev = @{ readOnly = $true; phase = $Phase }

# ---- billing model
$s = Invoke-AzRest -Method GET -Url "$arm/subscriptions/${sub}?api-version=2022-12-01" -AllowFail
if (Test-AzFailed $s) { $ev.subscription = @{ error = $s.Error } }
else {
    $pol = Get-Prop $s 'subscriptionPolicies'
    $ev.subscription = @{
        state = Get-Prop $s 'state'; quotaId = Get-Prop $pol 'quotaId'; spendingLimit = Get-Prop $pol 'spendingLimit'
        authorizationSource = Get-Prop $s 'authorizationSource'; displayName = Get-Prop $s 'displayName'
    }
}
$ba = Invoke-Az -ArgList @('billing', 'account', 'list', '--query', '[].{name:name,displayName:displayName,agreementType:agreementType,accountType:accountType,accountStatus:accountStatus}', '-o', 'json') -AllowFail
$ev.billingAccounts = if (Test-AzFailed $ba) { "unreadable by this operator: $($ba.Error)" } else { @($ba | Select-Object -First 5) }
$bud = Invoke-Az -ArgList @('consumption', 'budget', 'list', '--query', '[].{name:name,amount:amount,timeGrain:timeGrain}', '-o', 'json') -AllowFail
$ev.budgets = if (Test-AzFailed $bud) { "unreadable: $($bud.Error)" } else { @($bud) }
$billingKnown = (-not (Test-AzFailed $s)) -and [bool]$ev.subscription.quotaId
$limitOn = $billingKnown -and ($ev.subscription.spendingLimit -eq 'On')
$ev.billingInterpretation = if (-not $billingKnown) { 'Billing model could not be read: ask the user (offer, credits, spending limit).' }
elseif ($limitOn) { 'A spending limit is ON: resources are disabled when credits run out; the demo budget alert is notify-only and cannot prevent that. Tell the user.' }
else { "Offer quota ID $($ev.subscription.quotaId); no spending limit reported. Credit balance is not readable through the subscription API: confirm credits with the user if the offer is a sponsorship or credit-based one." }

# ---- D4: enumerate policy assignments at EVERY scope that applies to the subscription
function Get-AllPages {
    param([Parameter(Mandatory)][string]$Url)
    $items = @(); $next = $Url; $guard = 0
    while ($next -and $guard -lt 40) {
        $r = Invoke-AzRest -Method GET -Url $next -AllowFail
        if (Test-AzFailed $r) { return @{ ok = $false; error = $r.Error; items = $items } }
        $items += @(Get-Prop $r 'value' @())
        $next = Get-Prop $r 'nextLink'
        $guard++
    }
    return @{ ok = $true; items = $items }
}

$enum = [ordered]@{}
$atScope = Get-AllPages -Url "$arm/subscriptions/$sub/providers/Microsoft.Authorization/policyAssignments?api-version=2022-06-01&`$filter=atScope()"
$enum.viaSubscriptionAtScope = @{ ok = $atScope.ok; count = @($atScope.items).Count; error = $(if ($atScope.ok) { $null } else { $atScope.error }) }

$chainQ = Invoke-AzRest -Method POST -Url "$arm/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01" -AllowFail `
    -Body @{ subscriptions = @($sub); options = @{ resultFormat = 'objectArray' }; query = "resourcecontainers | where type =~ 'microsoft.resources/subscriptions' and subscriptionId == '$sub' | project chain = properties.managementGroupAncestorsChain" }
$ancestors = @()
if (-not (Test-AzFailed $chainQ)) {
    $row = @(Get-Prop $chainQ 'data' @())[0]
    foreach ($m in @(Get-Prop $row 'chain' @())) { $n = Get-Prop $m 'name'; if ($n) { $ancestors += [string]$n } }
}
$enum.managementGroupAncestors = $ancestors
$enum.ancestorChainReadable = (-not (Test-AzFailed $chainQ))
if (Test-AzFailed $chainQ) { $enum.ancestorChainError = $chainQ.Error }

$walk = @{}
foreach ($mg in $ancestors) {
    $r = Get-AllPages -Url "$arm/providers/Microsoft.Management/managementGroups/$mg/providers/Microsoft.Authorization/policyAssignments?api-version=2022-06-01&`$filter=atExactScope()"
    $walk[$mg] = $r
}
$enum.perManagementGroup = [ordered]@{}
foreach ($mg in $ancestors) { $enum.perManagementGroup[$mg] = @{ ok = $walk[$mg].ok; count = @($walk[$mg].items).Count; error = $(if ($walk[$mg].ok) { $null } else { $walk[$mg].error }) } }

$subExact = Get-AllPages -Url "$arm/subscriptions/$sub/providers/Microsoft.Authorization/policyAssignments?api-version=2022-06-01&`$filter=atExactScope()"
$enum.viaSubscriptionExactScope = @{ ok = $subExact.ok; count = @($subExact.items).Count }

$all = @{}
foreach ($a in @($atScope.items) + @($subExact.items) + @($ancestors | ForEach-Object { @($walk[$_].items) })) { if ($a -and (Get-Prop $a 'id')) { $all[([string]$a.id).ToLowerInvariant()] = $a } }
$atScopeIds = @{}; foreach ($a in @($atScope.items)) { if ($a) { $atScopeIds[([string]$a.id).ToLowerInvariant()] = $true } }
$enum.mergedCount = $all.Count
$enum.foundOnlyByExplicitWalk = @($all.Keys | Where-Object { -not $atScopeIds.ContainsKey($_) }).Count
$enum.note = 'The legacy `az policy assignment list --disable-scope-strict-match` is not used (it returned 3 of 14 at G0).'
$ev.enumeration = $enum
$enumerationOk = $atScope.ok -and ($enum.ancestorChainReadable ? (@($ancestors | Where-Object { -not $walk[$_].ok }).Count -eq 0) : $true)
if (-not $atScope.ok -and $all.Count -eq 0) {
    $null = Write-ProbeResult -Id 'PR-10' -Status fail -Verdict 'Azure Policy assignments could not be read; unknown policy state blocks until the user decides.' -Evidence ($ev + @{ policyError = $atScope.error }) -OnFailure 'Stop for user input.'
    return
}

# ---- resolve effects (set definitions at their real scope; StrictMode-safe, D3)
function Resolve-ParamValue {
    param($Value, $AssignmentParams, $SetParams)
    if ($Value -is [string] -and $Value -match "^\[parameters\('(?<p>[^']+)'\)\]$") {
        $p = $Matches.p
        $ap = Get-Prop $AssignmentParams $p
        if ($null -ne $ap -and $null -ne (Get-Prop $ap 'value')) { return (Get-Prop $ap 'value') }
        $sp = Get-Prop $SetParams $p
        if ($null -ne $sp -and $null -ne (Get-Prop $sp 'defaultValue')) { return (Get-Prop $sp 'defaultValue') }
        return $null
    }
    return $Value
}
$defCache = @{}
function Get-PolicyObject {
    param([Parameter(Mandatory)][string]$Id)
    $k = $Id.ToLowerInvariant()
    if (-not $defCache.ContainsKey($k)) {
        $r = Invoke-AzRest -Method GET -Url "$arm${Id}?api-version=2021-06-01" -AllowFail
        $defCache[$k] = if (Test-AzFailed $r) { $null } else { $r }
    }
    return $defCache[$k]
}
function Get-Category {
    param([string]$Text)
    $cats = @()
    if ($Text -match '(?i)"field":"tags|tags\[') { $cats += 'requiredTags' }
    if ($Text -match '(?i)enablePurgeProtection|enableSoftDelete') { $cats += 'keyVaultPurgeProtection' }
    if ($Text -match '(?i)allowedLocations|"field":"location"') { $cats += 'regionLimit' }
    if ($Text -match '(?i)listOfAllowedSKUs|skuName|"field":"[^"]*\.sku|"field":"sku|vmSize') { $cats += 'skuLimit' }
    if ($Text -match '(?i)publicNetworkAccess|networkAcls|defaultAction|privateEndpoint') { $cats += 'publicAccessDeny' }
    if ($Text -match '(?i)disableLocalAuth|allowSharedKeyAccess|localAuth') { $cats += 'localAuthDeny' }
    if ($cats.Count -eq 0) { return 'other' }
    return ($cats -join '+')
}
$enforcingEffects = '(?i)^(deny|modify|append|deployIfNotExists|denyAction)$'
$rows = New-Object System.Collections.Generic.List[object]
$auditOnly = 0; $notEnforced = @(); $excluded = @(); $unresolved = 0
$subScope = "/subscriptions/$sub"

foreach ($a in $all.Values) {
    $p = Get-Prop $a 'properties'
    $aName = [string](Get-Prop $p 'displayName' (Get-Prop $a 'name' ''))
    $aScope = [string](Get-Prop $p 'scope' '')
    if ((Get-Prop $p 'enforcementMode' 'Default') -eq 'DoNotEnforce') { $notEnforced += $aName; continue }
    if (@(Get-Prop $p 'notScopes' @()) | Where-Object { ([string]$_).ToLowerInvariant() -eq $subScope }) { $excluded += $aName; continue }
    $paramObj = Get-Prop $p 'parameters'
    $defId = [string](Get-Prop $p 'policyDefinitionId' '')
    if (-not $defId) { continue }
    if ($defId -like '*/policySetDefinitions/*') {
        $set = Get-PolicyObject -Id $defId
        if (-not $set) { $unresolved++; continue }
        $setProps = Get-Prop $set 'properties'
        $setParams = Get-Prop $setProps 'parameters'          # D3: absent on sets without parameters
        foreach ($ref in @(Get-Prop $setProps 'policyDefinitions' @())) {
            $refParams = Get-Prop $ref 'parameters'              # D3: same pattern for references
            $eff = $null
            $effNode = Get-Prop $refParams 'effect'
            if ($effNode) { $eff = Resolve-ParamValue -Value (Get-Prop $effNode 'value') -AssignmentParams $paramObj -SetParams $setParams }
            if ($eff -and "$eff" -match '(?i)^(audit|auditIfNotExists|disabled|manual)$') { $auditOnly++; continue }
            $d = Get-PolicyObject -Id ([string](Get-Prop $ref 'policyDefinitionId' ''))
            if (-not $d) { $unresolved++; continue }
            $dp = Get-Prop $d 'properties'
            $then = Get-PropPath $dp 'policyRule.then'
            if (-not $eff) {
                $eff = Get-Prop $then 'effect'
                if ("$eff" -match '^\[parameters\(') { $eff = Resolve-ParamValue -Value $eff -AssignmentParams $null -SetParams (Get-Prop $dp 'parameters'); if ($null -eq $eff) { $eff = Get-PropPath $dp 'parameters.effect.defaultValue' } }
            }
            if ("$eff" -match $enforcingEffects) {
                $ifText = (Get-PropPath $dp 'policyRule.if') | ConvertTo-Json -Depth 30 -Compress
                $thenText = $then | ConvertTo-Json -Depth 30 -Compress
                $rows.Add([pscustomobject]@{ assignment = $aName; scope = $aScope; policy = [string](Get-Prop $dp 'displayName' (Get-Prop $d 'name')); effect = "$eff"; ifText = $ifText; thenText = $thenText; category = (Get-Category "$ifText $thenText"); paramsText = [string]($paramObj | ConvertTo-Json -Depth 8 -Compress) })
            }
            else { $auditOnly++ }
        }
    }
    else {
        $d = Get-PolicyObject -Id $defId
        if (-not $d) { $unresolved++; continue }
        $dp = Get-Prop $d 'properties'
        $then = Get-PropPath $dp 'policyRule.then'
        $eff = Get-Prop $then 'effect'
        if ("$eff" -match '^\[parameters\(') { $eff = Resolve-ParamValue -Value $eff -AssignmentParams $paramObj -SetParams (Get-Prop $dp 'parameters'); if ($null -eq $eff) { $eff = Get-PropPath $dp 'parameters.effect.defaultValue' } }
        if ("$eff" -match $enforcingEffects) {
            $ifText = (Get-PropPath $dp 'policyRule.if') | ConvertTo-Json -Depth 30 -Compress
            $thenText = $then | ConvertTo-Json -Depth 30 -Compress
            $rows.Add([pscustomobject]@{ assignment = $aName; scope = $aScope; policy = [string](Get-Prop $dp 'displayName' (Get-Prop $d 'name')); effect = "$eff"; ifText = $ifText; thenText = $thenText; category = (Get-Category "$ifText $thenText"); paramsText = [string]($paramObj | ConvertTo-Json -Depth 8 -Compress) })
        }
        else { $auditOnly++ }
    }
}

# ---- effect matrix per planned resource type
$types = @(
    @{ label = 'Storage'; type = 'Microsoft.Storage/storageAccounts'; pna = 'storage'; planned = 'Disabled (private endpoints)' }
    @{ label = 'Key Vault'; type = 'Microsoft.KeyVault/vaults'; pna = 'keyVault'; planned = 'Disabled (private endpoint)' }
    @{ label = 'SQL'; type = 'Microsoft.Sql/servers'; pna = 'sql'; planned = 'Disabled (private endpoint)' }
    @{ label = 'Cosmos'; type = 'Microsoft.DocumentDB/databaseAccounts'; pna = $null; planned = 'not used by the demo' }
    @{ label = 'AIServices (Foundry)'; type = 'Microsoft.CognitiveServices/accounts'; pna = 'aiServices'; planned = 'Enabled (Entra only)' }
    @{ label = 'ACR'; type = 'Microsoft.ContainerRegistry/registries'; pna = 'acr'; planned = 'Enabled' }
    @{ label = 'Container Apps'; type = 'Microsoft.App/'; pna = 'containerAppsEnvironment'; planned = 'external ingress, Easy Auth' }
    @{ label = 'APIM'; type = 'Microsoft.ApiManagement/service'; pna = 'apim'; planned = 'Enabled (non-injected Developer)' }
    @{ label = 'Function'; type = 'Microsoft.Web/'; pna = 'functionApp'; planned = 'Enabled (key or Easy Auth)' }
    @{ label = 'ACS'; type = 'Microsoft.Communication/'; pna = 'acs'; planned = 'public endpoint, Entra' }
    @{ label = 'DTS'; type = 'Microsoft.DurableTask/'; pna = 'durableTaskScheduler'; planned = 'Enabled (Entra, MI)' }
)
$privateTypes = 'Storage', 'Key Vault', 'SQL', 'Cosmos'
$observed = Get-StateValue 'azure.pna'
$matrix = @(); $watch = @(); $hard = @(); $forcedPrivate = @(); $accommodated = @()
foreach ($t in $types) {
    $hits = @($rows | Where-Object { $_.ifText -match [regex]::Escape($t.type) -or ($_.ifText -notmatch 'Microsoft\.\w+/' -and $_.category -ne 'other') })
    $obsAfter = Get-PropPath $observed "afterCreate.services.$($t.pna).publicNetworkAccess"
    $obsEnd = Get-PropPath $observed "atEnd.services.$($t.pna).publicNetworkAccess"
    if ($hits.Count -eq 0) {
        $matrix += [ordered]@{ resourceType = $t.type; label = $t.label; effect = 'none found'; assignment = ''; scope = ''; category = ''; enforcing = 'no'; plannedPublicNetworkAccess = $t.planned; observedAfterCreate = $obsAfter; observedAtEnd = $obsEnd }
    }
    foreach ($h in $hits) {
        $matrix += [ordered]@{ resourceType = $t.type; label = $t.label; effect = $h.effect; assignment = $h.assignment; scope = ($h.scope -replace '^/providers/Microsoft.Management/managementGroups/', 'MG:'); policy = $h.policy; category = $h.category; enforcing = 'yes'
            plannedPublicNetworkAccess = $t.planned; observedAfterCreate = $obsAfter; observedAtEnd = $obsEnd }
        $isPublicCat = $h.category -match 'publicAccessDeny'
        if ($t.label -in $privateTypes -and $isPublicCat) { $accommodated += "$($t.label): $($h.policy) ($($h.effect))" }
        elseif ($t.label -notin $privateTypes -and $isPublicCat) { $watch += "$($t.label): $($h.policy) ($($h.effect), $($h.assignment)) targets public network access of a planned-public service" }
        if ($h.effect -match '(?i)^deny$' -and $h.category -match 'regionLimit') {
            if ($h.paramsText -match '(?i)swedencentral') { $impl2 = "$($t.label): location Deny ($($h.policy)) lists swedencentral: allowed" ; $accommodated += $impl2 }
            else { $hard += "$($t.label): $($h.policy) (Deny on location; swedencentral is not listed in the assignment parameters)" }
        }
        elseif ($h.effect -match '(?i)^deny$' -and $h.category -match 'skuLimit') { $watch += "$($t.label): $($h.policy) (Deny on SKU; confirm the planned SKU is allowed)" }
    }
    # Final: observed value contradicts the plan (a planned-public service forced private)
    foreach ($o in @($obsAfter, $obsEnd)) { if ($t.label -notin $privateTypes -and $t.pna -and ("$o" -eq 'Disabled')) { $forcedPrivate += "$($t.label): publicNetworkAccess observed Disabled" } }
}
$forcedPrivate = @($forcedPrivate | Sort-Object -Unique)
$ev.effectMatrix = $matrix
$ev.matrixHeader = 'resourceType, effect, assignment, scope, category, enforcing, planned vs observed publicNetworkAccess. Matching is a heuristic on the policy rule text: a row means the rule mentions the type, read the policy before relying on it.'
$ev.enforcingPolicyCount = $rows.Count
$ev.enforcingPolicies = @($rows | Select-Object -First $MaxListed | ForEach-Object { [pscustomobject]@{ assignment = $_.assignment; scope = $_.scope; policy = $_.policy; effect = $_.effect; category = $_.category } })
$ev.auditOrDisabledPolicyCount = $auditOnly
$ev.assignmentsDoNotEnforce = $notEnforced
$ev.assignmentsExcludingThisSubscription = $excluded
$ev.unresolvedDefinitions = $unresolved
$cats = @($rows | ForEach-Object { $_.category -split '\+' } | Sort-Object -Unique)
$ev.categoriesFound = $cats
$ev.accommodatedByPrivateNetworking = @($accommodated | Sort-Object -Unique)
$ev.watchPublicServicesTargetedByPolicy = @($watch | Sort-Object -Unique)
$ev.policyForcedPrivateServices = $forcedPrivate
$ev.observedPublicNetworkAccess = $observed
$impl = @{}
if ($cats -contains 'requiredTags') { $impl.requiredTags = 'A policy forces or modifies tags: add the required tags in the IaC and the probe RG.' }
if ($cats -contains 'keyVaultPurgeProtection') { $impl.keyVaultPurgeProtection = 'Purge protection may be forced: the vault name stays reserved after teardown for the retention period (teardown checklist item 3).' }
if ($cats -contains 'regionLimit') { $impl.regionLimit = 'A location policy exists: verify swedencentral is allowed (a Deny here blocks every planned resource).' }
if ($cats -contains 'skuLimit') { $impl.skuLimit = 'A SKU policy exists: verify APIM Developer, FC1, GP_S_Gen5 and the Container Apps Consumption profile are allowed.' }
if ($accommodated.Count) { $impl.publicAccessOnPrivateTypes = 'Public network access on Storage, Key Vault and SQL is forced off by policy: the private-networking design (VNet, private endpoints, in-VNet ops-runner) is the accommodation.' }
if ($watch.Count) { $impl.publicAccessOnPublicTypes = 'A public-network-access policy targets a service the plan keeps public (see watchPublicServicesTargetedByPolicy). Phase Final compares with the observed value; a forced-private Foundry account is a stop for user input.' }
if ($cats -contains 'localAuthDeny') { $impl.localAuthDeny = 'A local-auth policy exists: the design is identity-only, so it is expected to be compatible.' }
$ev.iacCostTeardownImplications = $impl
$ev.legacyListingNote = 'Effects are resolved from the real definitions at their scope; assignments are merged from atScope(), an explicit management-group walk and the subscription (D4).'

if (-not $billingKnown) {
    $null = Write-ProbeResult -Id 'PR-10' -Status fail -Verdict 'Subscription billing model unknown: stop for user input.' -Evidence $ev -OnFailure 'Unknown billing model: stop for user input.'
}
elseif (-not $enumerationOk) {
    $null = Write-ProbeResult -Id 'PR-10' -Status fail -Verdict 'The policy enumeration is incomplete (a management-group scope or the subscription listing could not be read): the effect matrix cannot be trusted. Stop for user input.' -Evidence $ev -OnFailure 'Stop for user input.'
}
elseif ($hard.Count -or $forcedPrivate.Count) {
    $why = @($hard) + @($forcedPrivate | ForEach-Object { "FORCED PRIVATE: $_" })
    $null = Write-ProbeResult -Id 'PR-10' -Status fail -Verdict "STOP FOR USER INPUT (design-level): $($why -join '; '). Deployer must confirm against the planned resource types." -Evidence ($ev + @{ stopForUser = $true; blockers = $why }) -OnFailure 'A deny policy blocks a planned resource or forces a planned-public service private: stop for user input.'
}
elseif ($Phase -eq 'Check' -and $watch.Count) {
    $null = Write-ProbeResult -Id 'PR-10' -Status info -Verdict "Billing read (quota $($ev.subscription.quotaId), spending limit $($ev.subscription.spendingLimit)); $($rows.Count) enforcing policy item(s) from $($all.Count) assignment(s) at all scopes. WATCH: $($watch.Count) policy item(s) target a planned-public service; PR-10 -Phase Final decides after create." -Evidence $ev
}
else {
    $null = Write-ProbeResult -Id 'PR-10' -Status pass -Verdict "Billing read (quota $($ev.subscription.quotaId), spending limit $($ev.subscription.spendingLimit)); $($rows.Count) enforcing policy item(s) from $($all.Count) assignment(s) at all scopes (explicit management-group walk included), categories: $(if ($cats) { $cats -join ', ' } else { 'none' }). Public-access policies on Storage, Key Vault and SQL are accommodated by private networking. Apply the implications in the evidence." -Evidence $ev
}
