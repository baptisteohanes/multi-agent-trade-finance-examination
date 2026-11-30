#requires -Version 7.0
<#
.SYNOPSIS  Removes everything the phase-0 probes created: the probe resource group (and its soft-deleted leftovers) and the Entra objects, BY RECORDED OBJECT ID ONLY (security S7).
.DESCRIPTION
    Azure:  FIRST (private-network shape) removes the network-dependent resources in dependency order and records what delayed each step into PR-11.json evidence.deletionOrder:
            APIM delete is started (slow), then the ops-runner job, the echo Container App, the Container Apps environment, the Log Analytics workspace (force, so its name is reusable),
            the Function app and its plan (their delegated subnet keeps a service association link until then), the five private endpoints, the private DNS virtual-network links and zones,
            and finally the VNet (retried while a subnet service association link lingers). Use -SkipOrderedNetworkTeardown to rely on the resource group delete alone.
            THEN deletes rg-cs22probe-sdc (APIM Developer stops billing only when this completes; tens of minutes) while the immutability-protected blob exists and records whether
            deletion succeeded (PR-08 evidence). If the policy blocks deletion it removes the unlocked policy and the blob and retries, recording that a `predown` hook is required.
            The immutability conclusion is only drawn when a protected blob was actually uploaded and the evidence account is in state (D7); otherwise it says NOT PROVEN.
            Then purges the soft-deleted Key Vault, Cognitive Services account and APIM so the final estate can reuse the names, and verifies (no VNet, private endpoint, private DNS zone, NSG or
            Container Apps infrastructure group remains).
    Entra:  reads out/manifest.json. For each recorded application, service principal and user it first CHECKS the object still carries the probe marker, deletes it by object ID,
            then permanently deletes it from deletedItems and verifies. It never matches by display name or UPN prefix. If the manifest is missing it stops and tells you why.
            The DPAPI-protected local password file of the probe user is deleted too.
    Use -WhatIf to see what would happen. Run this in the SAME session as the probes.
.NOTES
    D8: the script has ConfirmImpact = High, so a NON-INTERACTIVE host (CI, the deployer's agent shell, pwsh -NonInteractive) cannot answer the confirmation prompts and fails.
    Run it as:  ./Remove-ProbeResources.ps1 -Confirm:$false        (and first, optionally, ./Remove-ProbeResources.ps1 -WhatIf)
    The script stops early with this message when it detects a non-interactive host without -Confirm:$false.
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [string]$TenantId,
    [switch]$AzureOnly,
    [switch]$EntraOnly,
    [switch]$SkipPurge,
    [switch]$SkipOrderedNetworkTeardown,
    [int]$DeleteTimeoutMinutes = 120
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/ProbeCommon.ps1')

# D8 (G0 report): fail with an explanation instead of an obscure "cannot prompt" error.
$nonInteractive = (-not [Environment]::UserInteractive) -or ([Environment]::GetCommandLineArgs() | Where-Object { $_ -match '^-(NonInteractive|noni)' })
if ($nonInteractive -and $ConfirmPreference -ne 'None' -and -not $WhatIfPreference) {
    throw 'Non-interactive host: Remove-ProbeResources.ps1 has ConfirmImpact=High and cannot prompt here. Re-run with -Confirm:$false (or -WhatIf to preview).'
}

Initialize-ProbeOut
$acct = Connect-ProbeContext -TenantId $TenantId
$sub = $script:Const.SubscriptionId; $rg = $script:Const.ResourceGroup; $loc = $script:Const.Location
$names = Get-StateValue 'names'
$manifest = Get-Manifest
$report = [ordered]@{ startedUtc = (Get-Date).ToUniversalTime().ToString('o'); azure = [ordered]@{}; entra = [ordered]@{} }
$armRg = "https://management.azure.com/subscriptions/$sub/resourceGroups/$rg"

function Save-Report { Set-Content -Path (Join-Path $script:OutDir 'teardown-report.json') -Value (ConvertTo-SafeJson $report) -Encoding utf8 }

function Remove-ArmResource {
    <# DELETE one resource and (optionally) wait until it is gone. Returns @{ result; seconds; detail }. 404 on the DELETE means already gone. #>
    param([Parameter(Mandatory)][string]$Url, [switch]$NoWait, [int]$TimeoutMinutes = 30)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $d = Invoke-AzRest -Method DELETE -Url $Url -AllowFail
    if (Test-AzFailed $d) {
        if ($d.ExitCode -eq 404) { return @{ result = 'already gone'; seconds = 0 } }
        return @{ result = 'delete-failed'; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1); detail = $d.Error }
    }
    if ($NoWait) { return @{ result = 'delete-started (not awaited)'; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) } }
    $deadline = (Get-Date).AddMinutes($TimeoutMinutes)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 15
        $g = Invoke-AzRest -Method GET -Url $Url -AllowFail
        if ((Test-AzFailed $g) -and $g.ExitCode -eq 404) { return @{ result = 'deleted'; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) } }
    }
    return @{ result = 'timeout'; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1); detail = "still present after $TimeoutMinutes min" }
}

function Remove-NetworkFirst {
    <# PR-11 deletion order evidence. Every step records its duration and outcome; a timeout never stops the sequence (the resource group delete retries what is left). #>
    $rec = [System.Collections.Generic.List[object]]::new()
    function Add-Step([string]$Step, $Outcome) { $rec.Add([ordered]@{ step = $Step; result = $Outcome.result; seconds = $Outcome.seconds; detail = (Get-Prop $Outcome 'detail'); atUtc = (Get-Date).ToUniversalTime().ToString('o') }); Write-Step "teardown: $Step -> $($Outcome.result) ($($Outcome.seconds) s)" }
    $n = $names
    # APIM first and NOT awaited: it is the slowest delete, so it runs in parallel with the network steps.
    Add-Step 'apim (start delete, not awaited)' (Remove-ArmResource -Url "$armRg/providers/Microsoft.ApiManagement/service/$($n.apim)?api-version=2024-05-01" -NoWait)
    Add-Step 'container apps job (ops-runner)' (Remove-ArmResource -Url "$armRg/providers/Microsoft.App/jobs/$($n.job)?api-version=2024-03-01")
    Add-Step 'echo container app' (Remove-ArmResource -Url "$armRg/providers/Microsoft.App/containerApps/$($n.ca)?api-version=2024-03-01")
    Add-Step 'container apps environment (frees the delegated environment subnet)' (Remove-ArmResource -Url "$armRg/providers/Microsoft.App/managedEnvironments/$($n.cae)?api-version=2024-03-01" -TimeoutMinutes 45)
    Add-Step 'log analytics workspace (force, name reusable)' (Remove-ArmResource -Url "$armRg/providers/Microsoft.OperationalInsights/workspaces/$($n.law)?api-version=2023-09-01&force=true")
    Add-Step 'function app (frees the Flex integration subnet association)' (Remove-ArmResource -Url "$armRg/providers/Microsoft.Web/sites/$($n.func)?api-version=2024-04-01")
    Add-Step 'flex plan' (Remove-ArmResource -Url "$armRg/providers/Microsoft.Web/serverfarms/$($n.plan)?api-version=2024-04-01")
    $pes = Invoke-AzRest -Method GET -Url "$armRg/providers/Microsoft.Network/privateEndpoints?api-version=2024-05-01" -AllowFail
    if (-not (Test-AzFailed $pes)) { foreach ($pe in @(Get-Prop $pes 'value' @())) { Add-Step "private endpoint $($pe.name)" (Remove-ArmResource -Url "$armRg/providers/Microsoft.Network/privateEndpoints/$($pe.name)?api-version=2024-05-01") } }
    $zones = Invoke-AzRest -Method GET -Url "$armRg/providers/Microsoft.Network/privateDnsZones?api-version=2020-06-01" -AllowFail
    if (-not (Test-AzFailed $zones)) {
        foreach ($z in @(Get-Prop $zones 'value' @())) {
            $links = Invoke-AzRest -Method GET -Url "$armRg/providers/Microsoft.Network/privateDnsZones/$($z.name)/virtualNetworkLinks?api-version=2020-06-01" -AllowFail
            if (-not (Test-AzFailed $links)) { foreach ($l in @(Get-Prop $links 'value' @())) { Add-Step "dns link $($z.name)/$($l.name)" (Remove-ArmResource -Url "$armRg/providers/Microsoft.Network/privateDnsZones/$($z.name)/virtualNetworkLinks/$($l.name)?api-version=2020-06-01") } }
            Add-Step "private dns zone $($z.name)" (Remove-ArmResource -Url "$armRg/providers/Microsoft.Network/privateDnsZones/$($z.name)?api-version=2020-06-01")
        }
    }
    # Delegated subnets can keep a service association link after their app is gone; record it and retry the VNet delete.
    $vnetUrl = "$armRg/providers/Microsoft.Network/virtualNetworks/$($n.vnet)?api-version=2024-05-01"
    $links = @(); $firstTry = $null
    for ($attempt = 1; $attempt -le 20; $attempt++) {
        $v = Invoke-AzRest -Method GET -Url $vnetUrl -AllowFail
        if (Test-AzFailed $v) { if ($v.ExitCode -eq 404) { Add-Step 'vnet' @{ result = 'already gone'; seconds = 0 }; break } else { Start-Sleep -Seconds 30; continue } }
        $links = @(@(Get-Prop (Get-Prop $v 'properties') 'subnets' @()) | ForEach-Object { $sp = Get-Prop $_ 'properties'; @{ subnet = $_.name; serviceAssociationLinks = @(Get-Prop $sp 'serviceAssociationLinks' @() | ForEach-Object { $_.name }); delegations = @(Get-Prop $sp 'delegations' @() | ForEach-Object { Get-PropPath $_ 'properties.serviceName' }); privateEndpoints = @(Get-Prop $sp 'privateEndpoints' @()).Count }
            })
        if ($attempt -eq 1) { $firstTry = $links }
        $res = Remove-ArmResource -Url $vnetUrl -TimeoutMinutes 5
        if ($res.result -in 'deleted', 'already gone') { $res.detail = "attempt $attempt"; Add-Step 'vnet' $res; break }
        $res.detail = "attempt ${attempt}: $(Get-Prop $res 'detail' '')"
        Add-Step 'vnet (retry)' $res
        if ($attempt -eq 20) { break }
        Start-Sleep -Seconds 60
    }
    return @{ steps = @($rec); subnetStateBeforeVnetDelete = $firstTry; note = 'Order that worked: job, app, environment, workspace, Function app and plan, private endpoints, DNS links and zones, VNet. Lingering service association links are listed under subnetStateBeforeVnetDelete.' }
}

# ======================================================================================================== Azure
if (-not $EntraOnly) {
    $exists = (Invoke-Az -ArgList @('group', 'exists', '--name', $rg) -Text) -eq 'true'
    $report.azure.resourceGroupExistedAtStart = $exists
    if ($exists -and -not $SkipOrderedNetworkTeardown -and $PSCmdlet.ShouldProcess($rg, 'Delete network-dependent resources in dependency order (job, apps, environment, Function app, private endpoints, DNS zones, VNet)')) {
        $deletionOrder = Remove-NetworkFirst
        $report.azure.deletionOrder = $deletionOrder
        $r11 = Read-ProbeResult -Id 'PR-11'
        if ($r11 -and (Get-PropPath $r11 'evidence.checks')) {
            $r11.evidence.checks.deletionOrder = @{ passed = (@($deletionOrder.steps | Where-Object { $_.step -like 'vnet*' -and $_.result -in 'deleted', 'already gone' }).Count -gt 0); recordedAtTeardown = $deletionOrder }
            $r11.evidence.deletionOrder = $deletionOrder
            Set-Content -Path (Join-Path $script:ResultsDir 'PR-11.json') -Value (ConvertTo-SafeJson $r11) -Encoding utf8
        }
        Save-Report
    }
    $imm = @{ attempted = $false }
    if ($exists -and $PSCmdlet.ShouldProcess($rg, 'Delete the probe resource group (APIM, Foundry, SQL, Key Vault, ...)')) {
        $immState = $null
        if ($names -and (Get-StateValue 'azure.stImmId')) {
            $i = Invoke-AzRest -Method GET -Url "https://management.azure.com$(Get-StateValue 'azure.stImmId')/blobServices/default/containers/evidence/immutabilityPolicies/default?api-version=2023-05-01" -AllowFail
            $immState = if (Test-AzFailed $i) { 'unreadable' } else { $i.properties.state }
        }
        $imm = @{ attempted = $true; policyStateBeforeDelete = $immState; blobPresent = (Get-StateValue 'azure.immutableBlobUploaded') }
        Write-Step "Deleting resource group $rg (the immutability-protected blob still exists). This takes tens of minutes because of APIM Developer."
        $null = Invoke-Az -ArgList @('group', 'delete', '--name', $rg, '--yes', '--no-wait') -AllowFail
        $deadline = (Get-Date).AddMinutes($DeleteTimeoutMinutes)
        $outcome = 'timeout'
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 60
            $still = (Invoke-Az -ArgList @('group', 'exists', '--name', $rg) -Text) -eq 'true'
            if (-not $still) { $outcome = 'deleted'; break }
            $ps = Invoke-Az -ArgList @('group', 'show', '--name', $rg, '--query', 'properties.provisioningState', '-o', 'tsv') -Text -AllowFail
            if (-not (Test-AzFailed $ps) -and $ps -notin 'Deleting') { $outcome = "stopped-in-state-$ps"; break }
        }
        $imm.firstAttempt = $outcome
        if ($outcome -ne 'deleted') {
            $fails = Invoke-Az -ArgList @('monitor', 'activity-log', 'list', '--resource-group', $rg, '--status', 'Failed', '--offset', '6h', '--query', '[].{op:operationName.value,msg:properties.statusMessage}', '-o', 'json') -AllowFail
            $failText = if (Test-AzFailed $fails) { $fails.Error } else { Hide-Secrets ($fails | ConvertTo-Json -Depth 5 -Compress) }
            $imm.failedOperationsExcerpt = $failText.Substring(0, [Math]::Min(1500, $failText.Length))
            $imm.blockedByImmutability = [bool]($failText -match '(?i)immutab|retention|legal hold')
            if ($imm.blockedByImmutability -or $outcome -like 'stopped*') {
                Write-Step 'Deletion blocked: removing the unlocked immutability policy and the blob, then retrying (a predown hook is therefore REQUIRED in the final estate).'
                $imm.predownHookRequired = $true
                $etag = Invoke-Az -ArgList @('storage', 'container', 'immutability-policy', 'show', '--account-name', $names.stImm, '--container-name', 'evidence', '--resource-group', $rg, '--query', 'etag', '-o', 'tsv') -Text -AllowFail
                $null = Invoke-Az -ArgList @('storage', 'container', 'immutability-policy', 'delete', '--account-name', $names.stImm, '--container-name', 'evidence', '--resource-group', $rg, '--if-match', $(if (Test-AzFailed $etag) { '*' } else { $etag })) -AllowFail
                # The blob itself cannot be deleted from the operator machine (Blob data plane is private); removing the unlocked policy through ARM is what lets the account delete.
                $null = Invoke-Az -ArgList @('group', 'delete', '--name', $rg, '--yes', '--no-wait') -AllowFail
                $d2 = (Get-Date).AddMinutes($DeleteTimeoutMinutes); $o2 = 'timeout'
                while ((Get-Date) -lt $d2) { Start-Sleep -Seconds 60; if ((Invoke-Az -ArgList @('group', 'exists', '--name', $rg) -Text) -ne 'true') { $o2 = 'deleted'; break } }
                $imm.secondAttemptAfterPolicyRemoval = $o2
            }
        }
        else { $imm.predownHookRequired = $false; $imm.blockedByImmutability = $false }
        # D7 (G0 report): only draw the immutability conclusion when a protected blob really existed. G0 said "a protected blob existed" although the blob was never uploaded.
        $protectedBlobExisted = ($imm.blobPresent -eq $true) -and [bool](Get-StateValue 'azure.stImmId') -and ($immState -in 'Unlocked', 'Locked')
        $imm.protectedBlobExisted = [bool]$protectedBlobExisted
        $imm.conclusionProven = [bool]$protectedBlobExisted
        if (-not $protectedBlobExisted) {
            $imm.predownHookRequired = $null
            $imm.conclusion = "NOT PROVEN: no protected blob existed at delete time (blob upload recorded: $($imm.blobPresent); evidence account in state: $([bool](Get-StateValue 'azure.stImmId')); policy state: $immState). The delete outcome says nothing about immutability; whether a predown hook is needed stays open."
        }
        elseif ($imm.firstAttempt -eq 'deleted') { $imm.conclusion = 'Deleting the resource group succeeded while an UNLOCKED time-based retention policy and a protected blob existed: no predown hook is needed for this reason.' }
        else { $imm.conclusion = 'The immutability policy (or another resource) blocked deletion: a predown hook that removes the policy is required.' }
        $r8 = Read-ProbeResult -Id 'PR-08'
        if ($r8 -and (Get-PropPath $r8 'evidence.checks.immutability')) {
            $r8.evidence.checks.immutability.immutabilityRgDelete = $imm
            Set-Content -Path (Join-Path $script:ResultsDir 'PR-08.json') -Value (ConvertTo-SafeJson $r8) -Encoding utf8
        }
    }
    $report.azure.immutabilityRgDelete = $imm

    # ---- purge soft-deleted leftovers so the final estate can reuse the names and the probe APIM stops billing
    $purge = [ordered]@{}
    if (-not $SkipPurge -and $names -and $PSCmdlet.ShouldProcess('soft-deleted Key Vault, Cognitive Services account and APIM', 'Purge')) {
        $kvDel = Invoke-Az -ArgList @('keyvault', 'list-deleted', '--query', "[?name=='$($names.kv)'].{name:name,purgeProtection:properties.purgeProtectionEnabled,scheduledPurge:properties.scheduledPurgeDate}", '-o', 'json') -AllowFail
        if (-not (Test-AzFailed $kvDel) -and @($kvDel).Count -gt 0) {
            $p = Invoke-Az -ArgList @('keyvault', 'purge', '--name', $names.kv, '--location', $loc) -AllowFail
            $purge.keyVault = if (Test-AzFailed $p) { @{ purged = $false; error = $p.Error; detail = $kvDel } } else { @{ purged = $true } }
        } else { $purge.keyVault = @{ purged = 'nothing soft-deleted' } }
        $csDel = Invoke-Az -ArgList @('cognitiveservices', 'account', 'list-deleted', '--query', "[?name=='$($names.ai)']", '-o', 'json') -AllowFail
        if (-not (Test-AzFailed $csDel) -and @($csDel).Count -gt 0) {
            $p = Invoke-Az -ArgList @('cognitiveservices', 'account', 'purge', '--name', $names.ai, '--resource-group', $rg, '--location', $loc) -AllowFail
            $purge.cognitiveServices = if (Test-AzFailed $p) { @{ purged = $false; error = $p.Error } } else { @{ purged = $true } }
        } else { $purge.cognitiveServices = @{ purged = 'nothing soft-deleted' } }
        $apDel = Invoke-Az -ArgList @('apim', 'deletedservice', 'list', '--query', "[?name=='$($names.apim)'].name", '-o', 'json') -AllowFail
        if (-not (Test-AzFailed $apDel) -and @($apDel).Count -gt 0) {
            $p = Invoke-Az -ArgList @('apim', 'deletedservice', 'purge', '--service-name', $names.apim, '--location', $loc) -AllowFail
            $purge.apim = if (Test-AzFailed $p) { @{ purged = $false; error = $p.Error } } else { @{ purged = $true } }
        } else { $purge.apim = @{ purged = 'nothing soft-deleted (the installed az/azd flow may purge it, or deletion is still in progress)' } }
    }
    $report.azure.purge = $purge

    # ---- custom role definitions recorded in the manifest (they live in the RG scope and normally vanish with it)
    $leftRoles = @()
    foreach ($e in @($manifest.azure | Where-Object { $_.kind -eq 'roleDefinition' })) {
        $chk = Invoke-Az -ArgList @('role', 'definition', 'list', '--name', $e.displayName, '--query', '[0].id', '-o', 'tsv') -Text -AllowFail
        if (-not (Test-AzFailed $chk) -and -not [string]::IsNullOrWhiteSpace($chk)) {
            if ($PSCmdlet.ShouldProcess($e.displayName, 'Delete custom role definition by recorded ID')) { $null = Invoke-Az -ArgList @('role', 'definition', 'delete', '--name', $e.displayName) -AllowFail }
            $leftRoles += $e.displayName
        }
    }
    $report.azure.customRolesLeftBehindAndDeleted = $leftRoles

    # ---- verification
    $v = [ordered]@{}
    $v.resourceGroupGone = ((Invoke-Az -ArgList @('group', 'exists', '--name', $rg) -Text) -ne 'true')
    # No VNet, private endpoint, private DNS zone, NSG or Container Apps infrastructure group may remain (plan cleanup proof).
    $left = [ordered]@{}
    foreach ($t in @(@('virtualNetworks', 'Microsoft.Network/virtualNetworks', '2024-05-01'), @('privateEndpoints', 'Microsoft.Network/privateEndpoints', '2024-05-01'), @('privateDnsZones', 'Microsoft.Network/privateDnsZones', '2020-06-01'), @('networkSecurityGroups', 'Microsoft.Network/networkSecurityGroups', '2024-05-01'))) {
        if ($v.resourceGroupGone) { $left[$t[0]] = 0; continue }
        $lr = Invoke-AzRest -Method GET -Url "$armRg/providers/$($t[1])?api-version=$($t[2])" -AllowFail
        $left[$t[0]] = if (Test-AzFailed $lr) { if ($lr.ExitCode -eq 404) { 0 } else { "unreadable: $($lr.Error)" } } else { @(Get-Prop $lr 'value' @()).Count }
    }
    $v.networkResourcesRemaining = $left
    $rgList = Invoke-AzRest -Method GET -Url "https://management.azure.com/subscriptions/$sub/resourcegroups?api-version=2021-04-01" -AllowFail
    $infraGroups = if (Test-AzFailed $rgList) { @('unreadable') } else { @(@(Get-Prop $rgList 'value' @()) | Where-Object { $names -and ([string]$_.name) -like "ME_$($names.cae)_*" } | ForEach-Object { $_.name }) }
    $v.containerAppsInfrastructureGroupsRemaining = $infraGroups
    $v.networkClean = (@($left.Values | Where-Object { $_ -ne 0 }).Count -eq 0) -and (@($infraGroups).Count -eq 0)
    if ($names) {
        $kvLeft = Invoke-Az -ArgList @('keyvault', 'list-deleted', '--query', "[?name=='$($names.kv)'].name", '-o', 'json') -AllowFail
        $v.softDeletedKeyVaultRemaining = $(if (Test-AzFailed $kvLeft) { 'unreadable' } else { @($kvLeft).Count })
        $csLeft = Invoke-Az -ArgList @('cognitiveservices', 'account', 'list-deleted', '--query', "[?name=='$($names.ai)'].name", '-o', 'json') -AllowFail
        $v.softDeletedCognitiveServicesRemaining = $(if (Test-AzFailed $csLeft) { 'unreadable' } else { @($csLeft).Count })
        $apLeft = Invoke-Az -ArgList @('apim', 'deletedservice', 'list', '--query', "[?name=='$($names.apim)'].name", '-o', 'json') -AllowFail
        $v.softDeletedApimRemaining = $(if (Test-AzFailed $apLeft) { 'unreadable' } else { @($apLeft).Count })
    }
    $orphans = @()
    foreach ($e in @($manifest.azure | Where-Object { $_.kind -eq 'roleAssignment' })) {
        $chk = Invoke-Az -ArgList @('role', 'assignment', 'list', '--all', '--query', "[?id=='$($e.id)'].id", '-o', 'json') -AllowFail
        if (-not (Test-AzFailed $chk) -and @($chk).Count -gt 0) { $orphans += $e.id }
    }
    $v.recordedRoleAssignmentsStillPresent = $orphans
    $report.azure.verification = $v
    Save-Report
}

# ======================================================================================================== Entra (recorded object IDs only)
if (-not $AzureOnly) {
    if (-not (Test-Path $script:ManifestPath) -or @($manifest.entra).Count -eq 0) {
        $report.entra.skipped = 'No manifest of recorded object IDs found. This script never matches by display name or UPN in the shared tenant (S7); remove any leftovers by their IDs in the Entra portal.'
        Write-Warn $report.entra.skipped
    }
    else {
        $marker = $manifest.marker
        $results = @()
        $order = @('appRoleAssignment', 'servicePrincipal', 'application', 'user')   # app-role assignments disappear with their SP; the rest are deleted in dependency order
        foreach ($kind in $order) {
            foreach ($e in @($manifest.entra | Where-Object { $_.kind -eq $kind })) {
                $row = [ordered]@{ kind = $kind; id = $e.id; displayName = $e.displayName }
                if ($kind -eq 'appRoleAssignment') { $row.action = 'removed together with its service principal or identity'; $results += $row; continue }
                $path = switch ($kind) { 'application' { "/applications/$($e.id)" } 'servicePrincipal' { "/servicePrincipals/$($e.id)" } 'user' { "/users/$($e.id)" } }
                $sel = if ($kind -eq 'user') { '?$select=id,employeeType' } else { '?$select=id,tags' }
                $o = Invoke-Graph -Method GET -Path "$path$sel" -AllowFail
                if (Test-AzFailed $o) { $msg = [string](Hide-Secrets $o.Error); $row.action = 'already gone (404) or unreadable'; $row.detail = $msg.Substring(0, [Math]::Min(120, $msg.Length)) }
                else {
                    $has = if ($kind -eq 'user') { [string](Get-Prop $o 'employeeType' '') -eq $marker } else { @(Get-Prop $o 'tags' @()) -contains $marker }
                    if (-not $has) { $row.action = 'SKIPPED: object no longer carries the probe marker; not deleted'; $results += $row; continue }
                    if ($PSCmdlet.ShouldProcess("$kind $($e.id)", 'Delete Entra object by recorded object ID')) {
                        $d = Invoke-Graph -Method DELETE -Path $path -AllowFail
                        $row.deleted = -not (Test-AzFailed $d)
                        Start-Sleep -Seconds 3
                        $pd = Invoke-Graph -Method DELETE -Path "/directory/deletedItems/$($e.id)" -AllowFail
                        $row.permanentlyDeleted = -not (Test-AzFailed $pd)
                    }
                }
                $results += $row
            }
        }
        $verify = @()
        foreach ($e in @($manifest.entra | Where-Object { $_.kind -in 'application', 'servicePrincipal', 'user' })) {
            $path = switch ($e.kind) { 'application' { "/applications/$($e.id)" } 'servicePrincipal' { "/servicePrincipals/$($e.id)" } 'user' { "/users/$($e.id)" } }
            $live = Invoke-Graph -Method GET -Path $path -AllowFail
            $del = Invoke-Graph -Method GET -Path "/directory/deletedItems/$($e.id)" -AllowFail
            $verify += @{ kind = $e.kind; id = $e.id; stillLive = (-not (Test-AzFailed $live)); stillInDeletedItems = (-not (Test-AzFailed $del)) }
        }
        $report.entra.results = $results
        $report.entra.verification = $verify
        $report.entra.allGone = (@($verify | Where-Object { $_.stillLive -or $_.stillInDeletedItems }).Count -eq 0)
    }
    # The probe user's DPAPI-protected password file lives outside the repo; it goes with the user.
    $secretName = Get-StateValue 'entra.probeUserSecretName'
    if ($secretName -and $PSCmdlet.ShouldProcess("local secret $secretName", 'Delete the DPAPI-protected probe user password file')) {
        $report.entra.localPasswordFileRemoved = try { Remove-ProbeSecret -Name $secretName } catch { "not removed: $($_.Exception.Message)" }
    }
    Save-Report
}

$report.finishedUtc = (Get-Date).ToUniversalTime().ToString('o')
Save-Report
$ok = ($report.azure.Count -eq 0 -or ((Get-Prop (Get-Prop $report.azure 'verification') 'resourceGroupGone' $false) -and (Get-Prop (Get-Prop $report.azure 'verification') 'networkClean' $true))) -and ($report.entra.Count -eq 0 -or (Get-Prop $report.entra 'allGone' $false))
$status = if ($WhatIfPreference) { 'info' } elseif ($ok) { 'pass' } else { 'fail' }
$null = Write-ProbeResult -Id 'T04-CLEANUP' -Status $status -Verdict $(if ($WhatIfPreference) { 'WhatIf: nothing was deleted.' } elseif ($ok) { 'Probe resource group deleted, soft-deleted leftovers purged and probe Entra objects removed by recorded ID and permanently deleted.' } else { 'Cleanup incomplete: read out/teardown-report.json and re-run (it is idempotent).' }) -Evidence @{ report = $report }
