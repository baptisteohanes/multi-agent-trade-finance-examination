#requires -Version 7.0
<#
.SYNOPSIS  PR-08 identity runtime in the PRIVATE-NETWORK shape. Callers are the production ones: the VNet-integrated Function app identity and the Container App identity.
.DESCRIPTION
    a. Key Vault (private endpoint): EC P-256 ES256 signing by the Function identity (Crypto User on the key); a verifier identity holding only a custom keys/read role reads the public key,
       verifies the signature and gets 403 when it tries to sign (S4). The role listing on the key is recorded. The ops-runner identity repeats a data-plane call from inside the VNet (informational).
    b. SQL (private endpoint, Entra-only): Container App identity (reached through Easy Auth from the Function identity) AND the Function identity connect with access tokens; users were created by the
       ops-runner with CREATE USER ... WITH SID. SQL ledger-table support on serverless is recorded (checked by the ops-runner as SQL administrator).
    c. Flex Consumption (VNet-integrated, private host storage) + Durable Task Scheduler (Consumption SKU, managed identity): orchestration with chained timers completes.
    d. Flex plan SKU, DTS SKU and the region quota outcome are read back.
    e. Immutability: policy state and the test blob (uploaded by the ops-runner through the Blob private endpoint) are recorded; whether deleting the resource group works is finalised by
       Remove-ProbeResources.ps1 (it writes evidence.immutabilityRgDelete).
#>
[CmdletBinding()]
param([string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady)) { $null = Write-ProbeResult -Id 'PR-08' -Status blocked -Verdict 'Probe infrastructure is not provisioned yet.'; return }
$names = Get-StateValue 'names'; $az = Get-StateValue 'azure'
$sub = $script:Const.SubscriptionId; $rg = $script:Const.ResourceGroup
$rgScope = "/subscriptions/$sub/resourceGroups/$rg"
$checks = [ordered]@{}

# ---- a. Key Vault sign / verify / verifier-cannot-sign
$k = $null
for ($i = 1; $i -le 6; $i++) {
    $k = (Invoke-ProbeFunction -Route 'keys' -Body @{} -TimeoutSec 120).body
    if ($k -and (Get-Prop $k 'ok' $false)) { break }
    Write-Step 'Key Vault roles still propagating (or a check failed); retrying in 40 s.'
    Start-Sleep -Seconds 40
}
$keyScope = "$rgScope/providers/Microsoft.KeyVault/vaults/$($names.kv)/keys/$($names.keyName)"
$ra = Invoke-Az -ArgList @('role', 'assignment', 'list', '--scope', $keyScope, '--query', '[].{principal:principalName,role:roleDefinitionName,type:principalType,scope:scope}', '-o', 'json') -AllowFail
# Second caller from INSIDE the VNet: the ops-runner identity (informational; the planned caller is the Function identity above).
$kvJob = Invoke-OpsRunner -Mode kv-sign-check -TimeoutSeconds 600
$checks.keyVault = @{ passed = [bool](Get-Prop $k 'ok' $false); reachedThrough = 'Key Vault private endpoint (publicNetworkAccess Disabled); key created through ARM'; observed = $k
    informationalFromOpsRunner = @{ ok = [bool]$kvJob.ok; result = $kvJob.result }; roleListingOnKeyAndInherited = $(if (Test-AzFailed $ra) { $ra.Error } else { $ra }) }

# ---- b. SQL through the PRIVATE ENDPOINT: Container App identity (via Easy Auth from the Function identity) and Function identity directly (Entra-only, token auth)
$s = $null
for ($i = 1; $i -le 3; $i++) {
    $s = (Invoke-ProbeFunction -Route 'echocheck' -Body @{ audience = (Get-StateValue 'entra.platformAudience') } -TimeoutSec 228).body
    if ($s -and ((Get-Prop (Get-Prop $s 'authenticated') 'status') -eq 200)) { break }
    Write-Step 'Echo/SQL check did not succeed yet (cold app, paused database or role propagation); retrying in 30 s.'
    Start-Sleep -Seconds 30
}
$authn = Get-Prop $s 'authenticated'; $body = Get-Prop $authn 'body'
$sqlOk = ((Get-Prop $authn 'status') -eq 200) -and (Get-Prop $body 'authenticatedWithManagedIdentityToken' $false)
$edgeOk = ((Get-Prop (Get-Prop $s 'unauthenticated') 'status') -eq 401)
$fsql = $null
for ($i = 1; $i -le 3; $i++) {
    $fsql = (Invoke-ProbeFunction -Route 'sqlcheck' -Body @{} -TimeoutSec 228).body
    if ($fsql -and (Get-Prop $fsql 'ok' $false)) { break }
    Write-Step 'Function-to-SQL check did not succeed yet (paused database, SQL user or driver); retrying in 30 s.'
    Start-Sleep -Seconds 30
}
$funcSqlOk = [bool](Get-Prop $fsql 'ok' $false)
$db = Invoke-Az -ArgList @('sql', 'db', 'show', '--resource-group', $rg, '--server', $names.sql, '--name', $names.db, '--query', '{minCapacity:minCapacity,autoPauseDelay:autoPauseDelay,status:status,sku:sku.name,family:sku.family,maxCapacity:sku.capacity}', '-o', 'json') -AllowFail
$ledger = Get-StateValue 'azure.ledgerCheck'
$ledgerSupported = [bool](Get-Prop $ledger 'ledgerTablesSupported' $false)
$checks.sql = @{ passed = [bool]($sqlOk -and $edgeOk -and $funcSqlOk); containerAppIdentityEntraOnlyTokenConnect = [bool]$sqlOk; functionIdentityEntraOnlyTokenConnect = $funcSqlOk; sqlDriverUsedByFunction = (Get-Prop $fsql 'driver')
    easyAuthRefusesUnauthenticated = [bool]$edgeOk; reachedThrough = 'SQL private endpoint (publicNetworkAccess Disabled; users created by the ops-runner with CREATE USER ... WITH SID, TYPE = E)'
    observedContainerApp = $s; observedFunction = $fsql
    database = $(if (Test-AzFailed $db) { $db.Error } else { $db }); ledgerTablesSupportedOnServerless = $ledgerSupported; ledgerCheckVia = 'ops-runner (SQL administrator)' }

# ---- c. Durable orchestration with chained timers on Flex + DTS (managed identity)
$seconds = 8
$st = (Invoke-ProbeFunction -Route 'durable/start' -Body @{ seconds = $seconds } -TimeoutSec 120)
$iid = Get-Prop $st.body 'instanceId'
$final = $null
if ($iid) {
    $final = Wait-Until -What 'orchestration completion' -TimeoutSeconds 180 -IntervalSeconds 6 -Condition {
        $q = Invoke-ProbeFunction -Route 'durable/status' -Method GET -Query "id=$iid" -TimeoutSec 60
        $rs = Get-Prop $q.body 'runtimeStatus'
        if ($rs -in 'Completed', 'Failed', 'Terminated') { $q.body } else { $null }
    }
}
$durOk = $final -and ((Get-Prop $final 'runtimeStatus') -eq 'Completed') -and ((Get-Prop (Get-Prop $final 'output') 'timersCompleted') -eq 2)
$checks.durable = @{ passed = [bool]$durOk; chainedTimers = 2; secondsEach = $seconds; instanceId = $iid; observed = $final; startHttpStatus = $st.httpStatus }

# ---- d. SKUs and quota outcome
$dts = Invoke-AzRest -Method GET -Url "https://management.azure.com$rgScope/providers/Microsoft.DurableTask/schedulers/$($names.dts)?api-version=2025-11-01" -AllowFail
$plan = Invoke-AzRest -Method GET -Url "https://management.azure.com$rgScope/providers/Microsoft.Web/serverfarms/$($names.plan)?api-version=2024-04-01" -AllowFail
$dtsSku = if (Test-AzFailed $dts) { $null } else { $dts.properties.sku.name }
$planSku = if (Test-AzFailed $plan) { $null } else { $plan.sku.name }
$checks.skus = @{ passed = ($dtsSku -eq 'Consumption' -and $planSku -eq 'FC1'); dtsSku = $dtsSku; flexPlanSku = $planSku
    flexQuota = 'Flex Consumption plan and app were created in the region without a quota error (deployment succeeded); no quota query API is used.'; maximumInstanceCount = 4 }
Set-StateValue -Path 'azure.dtsSku' -Value $dtsSku

# ---- e. Immutability policy state (RG deletion test is completed by Remove-ProbeResources.ps1)
$imm = Invoke-AzRest -Method GET -Url "https://management.azure.com$($az.stImmId)/blobServices/default/containers/evidence/immutabilityPolicies/default?api-version=2023-05-01" -AllowFail
$checks.immutability = @{ policyState = $(if (Test-AzFailed $imm) { $imm.Error } else { $imm.properties.state }); retentionDays = $(if (Test-AzFailed $imm) { $null } else { $imm.properties.immutabilityPeriodSinceCreationInDays })
    testBlobUploaded = (Get-StateValue 'azure.immutableBlobUploaded'); immutabilityRgDelete = 'pending: finalised by Remove-ProbeResources.ps1 (it deletes the resource group while the blob is protected and records the outcome here)' }

$allPassed = @($checks.Keys | Where-Object { $_ -ne 'immutability' -and -not $checks[$_].passed }).Count -eq 0
$ev = @{ checks = $checks; callers = 'Function app system identity (signer, DTS), verifier user-assigned identity (keys/read only), Container App system identity (SQL)' }
if ($allPassed) {
    $null = Write-ProbeResult -Id 'PR-08' -Status pass -Verdict "Identity runtime proven in the private-network shape: ES256 sign by one identity through the Key Vault private endpoint, verify by a keys/read-only identity that is refused when signing (403); Container App and Function identities reach Entra-only SQL through the SQL private endpoint (ledger tables via the ops-runner: $ledgerSupported); Flex (VNet-integrated) + DTS $dtsSku chained timers completed. Immutability deletion test is recorded at teardown." -Evidence $ev
}
else {
    $failed = @($checks.Keys | Where-Object { $_ -ne 'immutability' -and -not $checks[$_].passed })
    $null = Write-ProbeResult -Id 'PR-08' -Status fail -Verdict "Failing sub-checks: $($failed -join ', '). Adjust SKU or parameters; stop if Flex or DTS is unavailable." -Evidence $ev -OnFailure 'Adjust SKU/parameters; stop if Flex or DTS unavailable.'
}
