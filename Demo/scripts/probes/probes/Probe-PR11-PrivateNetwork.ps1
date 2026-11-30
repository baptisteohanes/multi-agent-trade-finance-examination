#requires -Version 7.0
<#
.SYNOPSIS  PR-11 (new in an earlier revision): the private network path of the final estate (Details section 12, ADR-006).
.DESCRIPTION
    From INSIDE the VNet (the in-VNet ops-runner job, the VNet-integrated Flex Function app, the echo Container App) every private FQDN resolves to a private address and connects:
    Storage blob, queue, table (Functions host storage), Key Vault, SQL. Outbound internet egress reaches Entra, Foundry (and Document Intelligence on the same account) and ACS from
    all three vantage points with the explicit `defaultOutboundAccess` setting that was deployed (else the result is `fallback`: NAT gateway variant, re-run with -NatGateway).
    From the OPERATOR machine the same Storage and Key Vault data-plane calls are refused (403, with data roles assigned so the refusal comes from the network, not RBAC) while ARM calls
    succeed; SQL is shown through ARM (Disabled) because the operator machine has no SQL client.
    APIM (non-injected Developer) reaches the echo Container App through its external FQDN with Easy Auth (401 from the backend edge; the authorised path is PR-04 agent A).
    The Flex app deployed code through One Deploy and started its host while its storage is private (recorded by Initialize-ProbeRuntime.ps1).
    publicNetworkAccess of Storage, Key Vault, SQL, AIServices, ACR, ACS, DTS, APIM, the Function app and the environment is read after create and again now (azure.pna.*).
    A planned-public service forced private (policy AzTB 16 on Foundry or any other) and a failed Flex deploy or host start are STOP FOR USER INPUT (design-level), not fallbacks.
    The subnet and VNet deletion order is finalised by Remove-ProbeResources.ps1 (it writes evidence.deletionOrder into PR-11.json).
#>
[CmdletBinding()]
param([string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$acct = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady)) { $null = Write-ProbeResult -Id 'PR-11' -Status blocked -Verdict 'Probe infrastructure is not provisioned yet.'; return }
$names = Get-StateValue 'names'; $az = Get-StateValue 'azure'
$checks = [ordered]@{}
$stop = New-Object System.Collections.Generic.List[string]

# ---- what to check
$storageSuffix = 'core.windows.net'
$targets = @(
    @{ name = 'storage-blob'; host = "$($names.stFunc).blob.$storageSuffix"; port = 443 }
    @{ name = 'storage-queue'; host = "$($names.stFunc).queue.$storageSuffix"; port = 443 }
    @{ name = 'storage-table'; host = "$($names.stFunc).table.$storageSuffix"; port = 443 }
    @{ name = 'key-vault'; host = "$($names.kv).vault.azure.net"; port = 443 }
    @{ name = 'sql'; host = "$($names.sql).database.windows.net"; port = 1433 }
)
$egress = @(
    @{ name = 'entra-openid-config'; url = "https://login.microsoftonline.com/$($acct.tenantId)/v2.0/.well-known/openid-configuration" }
    @{ name = 'foundry-endpoint'; url = "$($az.aiEndpoint)/" }
    @{ name = 'document-intelligence'; url = "$($az.aiEndpoint)/documentintelligence/documentModels?api-version=2024-11-30" }
    @{ name = 'acs-endpoint'; url = "https://$($az.acsHost)/" }
)
$spec = @{ targets = $targets; egress = $egress }
$specB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($spec | ConvertTo-Json -Depth 6 -Compress)))

# ---- 1 and 2. from inside the VNet: ops-runner job, Flex Function app, echo Container App
$job = Invoke-OpsRunner -Mode net-check -Env @{ OPS_TARGETS_B64 = $specB64 } -TimeoutSeconds 900
$fn = (Invoke-ProbeFunction -Route 'netcheck' -Body $spec -TimeoutSec 200)
$ec = (Invoke-ProbeFunction -Route 'echonet' -Body @{ audience = (Get-StateValue 'entra.platformAudience'); spec = $spec } -TimeoutSec 225)

function Get-Vantage {
    param([string]$Name, $Summary, $Targets, $Egress, $Raw)
    $rowsT = @($Targets | Where-Object { $_ })
    $rowsE = @($Egress | Where-Object { $_ })
    $privOk = ($rowsT.Count -gt 0) -and (@($rowsT | Where-Object { -not ((Get-Prop $_ 'private' $false) -and (Get-Prop $_ 'tcpConnect' $false)) }).Count -eq 0)
    $egOk = ($rowsE.Count -gt 0) -and (@($rowsE | Where-Object { -not (Get-Prop $_ 'reachable' $false) }).Count -eq 0)
    return @{ vantage = $Name; privateResolutionAndConnect = [bool]$privOk; egressReachable = [bool]$egOk; targets = $rowsT; egress = $rowsE; raw = $Raw }
}
$jobRes = Get-Prop $job 'result'
$vJob = Get-Vantage -Name 'ops-runner job (Container Apps environment subnet)' -Targets (Get-Prop $jobRes 'targets') -Egress (Get-Prop $jobRes 'egress') -Raw @{ status = $job.status; requestToStartSec = Get-Prop $job 'requestToStartSec'; durationSec = Get-Prop $job 'durationSec'; error = Get-Prop $job 'error' }
$vFn = Get-Vantage -Name 'Flex Function app (Flex integration subnet)' -Targets (Get-Prop $fn.body 'targets') -Egress (Get-Prop $fn.body 'egress') -Raw @{ httpStatus = $fn.httpStatus; error = Get-Prop $fn 'error' }
$ecBody = Get-Prop $ec.body 'body'
$vEc = Get-Vantage -Name 'echo Container App (Container Apps environment subnet)' -Targets (Get-Prop $ecBody 'targets') -Egress (Get-Prop $ecBody 'egress') -Raw @{ httpStatus = $ec.httpStatus; echoStatus = Get-Prop $ec.body 'status'; error = Get-Prop $ec.body 'error' }
$checks.privateDns = @{ passed = [bool]($vJob.privateResolutionAndConnect -and $vFn.privateResolutionAndConnect -and $vEc.privateResolutionAndConnect)
    expected = 'every private FQDN (Storage blob, queue, table, Key Vault, SQL) resolves to a private address and accepts a TCP connection from all three vantage points'; vantages = @($vJob, $vFn, $vEc) }
$egressOk = $vJob.egressReachable -and $vFn.egressReachable -and $vEc.egressReachable
$checks.egress = @{ passed = [bool]$egressOk; expected = 'HTTPS answers (any status) from Entra, Foundry, Document Intelligence and ACS from the Flex app, the Container App and the job'
    defaultOutboundAccess = (Get-StateValue 'azure.defaultOutboundAccess'); natGatewayDeployed = (Get-StateValue 'azure.natGateway')
    perVantage = @(@{ v = 'job'; ok = $vJob.egressReachable }, @{ v = 'flex'; ok = $vFn.egressReachable }, @{ v = 'echo'; ok = $vEc.egressReachable })
    egressNeedsNatGateway = (-not $egressOk); remedy = $(if ($egressOk) { $null } else { 'Re-run New-ProbeInfra.ps1 -Apply -NatGateway (about USD 36 per month) and record the cost; the demo IaC keeps the NAT gateway module behind a parameter.' }) }

# ---- 3. from the OPERATOR machine: data planes refused while ARM works
function Get-ErrCode {
    param($R)
    $h = Get-Prop $R 'headers'
    $c = $null
    if ($h) { try { $c = @($h['x-ms-error-code'])[0] } catch { $c = $null } }
    if (-not $c) { $e = Get-Prop (Get-Prop $R 'body') 'error'; $c = Get-Prop $e 'code' }
    if (-not $c -and (Get-Prop $R 'body') -is [string]) { if ($R.body -match '<Code>([^<]+)</Code>') { $c = $Matches[1] } }
    return $c
}
$op = [ordered]@{}
$stV = @{ 'x-ms-version' = '2023-11-03' }
$r1 = Invoke-BearerRest -Method GET -Url "https://$($names.stFunc).blob.$storageSuffix/evidence?restype=container&comp=list" -Resource 'https://storage.azure.com/' -Headers $stV -TimeoutSec 30
$op.storageBlob = @{ status = $r1.status; errorCode = (Get-ErrCode $r1); refused = ($r1.status -in 403, -1) }
$r2 = Invoke-BearerRest -Method GET -Url "https://$($names.stFunc).queue.$storageSuffix/?comp=list" -Resource 'https://storage.azure.com/' -Headers $stV -TimeoutSec 30
$op.storageQueue = @{ status = $r2.status; errorCode = (Get-ErrCode $r2); refused = ($r2.status -in 403, -1) }
$r3 = Invoke-BearerRest -Method GET -Url "https://$($names.stFunc).table.$storageSuffix/Tables" -Resource 'https://storage.azure.com/' -Headers @{ 'x-ms-version' = '2023-11-03'; Accept = 'application/json;odata=nometadata' } -TimeoutSec 30
$op.storageTable = @{ status = $r3.status; errorCode = (Get-ErrCode $r3); refused = ($r3.status -in 403, -1) }
$r4 = Invoke-BearerRest -Method GET -Url "$($az.kvUri.TrimEnd('/'))/keys/$($names.keyName)?api-version=7.4" -Resource 'https://vault.azure.net' -TimeoutSec 30
$op.keyVault = @{ status = $r4.status; errorCode = (Get-ErrCode $r4); refused = ($r4.status -in 403, -1); expectedCode = 'ForbiddenByConnection (a plain Forbidden would mean RBAC, not the network)' }
$sqlHost = "$($names.sql).database.windows.net"
$sqlIps = try { @([System.Net.Dns]::GetHostAddresses($sqlHost) | ForEach-Object { $_.ToString() }) } catch { @() }
$tcp = try { $c = [Net.Sockets.TcpClient]::new(); $t = $c.ConnectAsync($sqlHost, 1433); $okc = $t.Wait(6000) -and $c.Connected; $c.Dispose(); $okc } catch { $false }
$sqlArm = Get-ProbeResource -Path "Microsoft.Sql/servers/$($names.sql)" -ApiVersion '2023-08-01'
$sqlPna = Get-PropPath $sqlArm 'properties.publicNetworkAccess'
$op.sql = @{ publicNetworkAccessFromArm = $sqlPna; operatorResolvesTo = $sqlIps; operatorTcp1433Reachable = [bool]$tcp
    loginRefusalObserved = 'not observed: the operator machine has no SQL client; ARM shows publicNetworkAccess and the in-VNet connections succeeded (PR-08)'; refused = ($sqlPna -eq 'Disabled') }
$arm1 = Get-ProbeResource -Path "Microsoft.Storage/storageAccounts/$($names.stFunc)" -ApiVersion '2023-05-01'
$arm2 = Get-ProbeResource -Path "Microsoft.KeyVault/vaults/$($names.kv)" -ApiVersion '2023-07-01'
$op.armControlPlane = @{ storageAccountRead = [bool]$arm1; keyVaultRead = [bool]$arm2; sqlServerRead = [bool]$sqlArm }
$opRefused = $op.storageBlob.refused -and $op.storageQueue.refused -and $op.storageTable.refused -and $op.keyVault.refused -and $op.sql.refused
$armOk = $op.armControlPlane.storageAccountRead -and $op.armControlPlane.keyVaultRead -and $op.armControlPlane.sqlServerRead
$checks.operatorRefusal = @{ passed = [bool]($opRefused -and $armOk); expected = 'operator data-plane calls refused (403 ForbiddenByConnection / AuthorizationFailure) while ARM reads succeed'
    note = 'The operator holds Storage Blob Data Contributor and Key Vault Crypto User on these resources, so a 403 comes from the private-endpoint rule, not RBAC.'; observed = $op }

# ---- 4. APIM (non-injected) to the echo Container App external FQDN with Easy Auth
$apimCall = $null
try {
    $opName = @(Get-StateValue 'azure.restOperations')[0]
    $base = "https://management.azure.com/subscriptions/$($script:Const.SubscriptionId)/resourceGroups/$($script:Const.ResourceGroup)/providers/Microsoft.ApiManagement/service/$($names.apim)"
    $opObj = if ($opName) { Invoke-AzRest -Method GET -Url "$base/apis/tf-extraction-rest/operations/${opName}?api-version=2024-05-01" -AllowFail } else { $null }
    if ($opObj -and -not (Test-AzFailed $opObj)) {
        $tmpl = ([string]$opObj.properties.urlTemplate) -replace '\{[^}]+\}', 'probe'
        $method = [string]$opObj.properties.method
        $url = "$($az.apimGateway.TrimEnd('/'))/tf-extraction-rest$tmpl"
        $p = @{ Uri = $url; Method = $method; SkipHttpErrorCheck = $true; TimeoutSec = 90 }
        if ($method -in 'POST', 'PUT', 'PATCH') { $p.Body = '{}'; $p.ContentType = 'application/json' }
        $resp = Invoke-WebRequest @p
        $www = try { [string]@($resp.Headers['WWW-Authenticate'])[0] } catch { '' }
        $apimCall = @{ operation = $opName; method = $method; httpStatus = [int]$resp.StatusCode; wwwAuthenticatePresent = [bool]$www; urlTemplate = $tmpl }
    }
}
catch { $apimCall = @{ error = (Hide-Secrets $_.Exception.Message) } }
$pr04 = Read-ProbeResult -Id 'PR-04'
$pr04AgentA = if ($pr04) { [bool](Get-Prop (Get-Prop (Get-Prop (Get-Prop $pr04 'evidence') 'steps') 'agentA') 'passed' $false) } else { $false }
$edgeReached = $apimCall -and ((Get-Prop $apimCall 'httpStatus') -in 401, 403)
$checks.apimToBackend = @{ passed = [bool]($edgeReached -or $pr04AgentA); apimIsNonInjected = $true; backend = "https://$($az.echoFqdn) (external ingress, Easy Auth)"
    anonymousCallThroughApim = $apimCall; expected = 'APIM reaches the backend over the public ingress: the unauthenticated call is answered 401 by the backend Easy Auth edge (a 5xx or timeout would be a network failure)'
    authorisedPathProvedByPr04AgentA = $pr04AgentA }

# ---- 5. Flex deploy with private storage (recorded while provisioning) and the Function host now
$fd = Get-StateValue 'azure.flexDeploy'
$ping = Invoke-ProbeFunction -Route 'ping' -Method GET -TimeoutSec 60
$hostUp = ($ping.httpStatus -eq 200)
$snapNow = Get-PnaSnapshot -Label 'atEnd'
$stPna = Get-PropPath $snapNow 'services.storage.publicNetworkAccess'
$deployOk = [bool](Get-Prop $fd 'deploySucceeded' $false) -and [bool](Get-Prop $fd 'hostStarted' $false) -and $hostUp -and ($stPna -eq 'Disabled')
$checks.flexDeployPrivateStorage = @{ passed = [bool]$deployOk; expected = 'One Deploy succeeded and the host started while the Functions host storage account has publicNetworkAccess Disabled'; recorded = $fd; hostAnswersNow = $hostUp; storagePublicNetworkAccessNow = $stPna
    vnetRouteAllEnabledOnFunction = (Get-PropPath $snapNow 'services.functionApp.vnetRouteAllEnabled'); functionSubnet = (Get-PropPath $snapNow 'services.functionApp.virtualNetworkSubnetId') }
if (-not $deployOk) { $stop.Add('Flex Consumption cannot deploy code or start its host with private storage (design-level)') }

# ---- 6. effective publicNetworkAccess per service, after create and now
$after = Get-StateValue 'azure.pna.afterCreate'
$planned = [ordered]@{ storage = 'Disabled'; keyVault = 'Disabled'; sql = 'Disabled'; aiServices = 'Enabled'; acr = 'Enabled'; apim = 'Enabled'; functionApp = 'Enabled' }
$rowsPna = @(); $forced = @(); $changed = @()
foreach ($k in $snapNow.services.Keys) {
    $now = Get-PropPath $snapNow "services.$k.publicNetworkAccess"
    $then = Get-PropPath $after "services.$k.publicNetworkAccess"
    $plan = if ($planned.Contains($k)) { $planned[$k] } else { 'n/a (not a plain public-access property)' }
    $rowsPna += [ordered]@{ service = $k; planned = $plan; afterCreate = $then; atEnd = $now; matchesPlan = $(if ($planned.Contains($k)) { ("$now" -eq $plan) } else { $null }) }
    if ($planned.Contains($k) -and $planned[$k] -eq 'Enabled' -and "$now" -eq 'Disabled') { $forced += $k }
    if ($null -ne $then -and "$then" -ne "$now") { $changed += $k }
}
$checks.publicNetworkAccess = @{ passed = [bool]($forced.Count -eq 0 -and ("$(Get-PropPath $snapNow 'services.storage.publicNetworkAccess')" -eq 'Disabled') -and ("$(Get-PropPath $snapNow 'services.keyVault.publicNetworkAccess')" -eq 'Disabled') -and ("$(Get-PropPath $snapNow 'services.sql.publicNetworkAccess')" -eq 'Disabled'))
    services = $rowsPna; plannedPublicServicesForcedPrivate = $forced; changedDuringRun = $changed
    foundryUnderPolicyAzTB16 = "AIServices observed: $(Get-PropPath $snapNow 'services.aiServices.publicNetworkAccess') (G0 run 1 stayed Enabled although AzTB 16 is a Modify policy; a forced-private account is a stop for user input)"
    policyEffectMatrix = 'see PR-10.json evidence.effectMatrix (Phase Final compares it with these observations)' }
foreach ($f in $forced) { $stop.Add("$f is forced private by policy although the plan keeps it public (design-level; Foundry under AzTB 16 or another policy)") }

# ---- 7. latency and the deletion-order placeholder
$checks.opsRunner = @{ passed = [bool]$job.ok -or [bool]$jobRes; firstPingStartLatencySec = (Get-StateValue 'azure.opsRunnerPing.requestToStartSec'); netCheckStartLatencySec = (Get-Prop $job 'requestToStartSec'); netCheckDurationSec = (Get-Prop $job 'durationSec')
    logRead = 'Log Analytics (ingestion adds a few minutes to every execution)' }
$checks.deletionOrder = @{ passed = $null; status = 'pending: finalised by Remove-ProbeResources.ps1 (ordered network teardown: job, app, environment, Function and plan, private endpoints, DNS links and zones, then the VNet; it records what delayed the subnet and VNet delete)' }

# ---- verdict
$hard = @('privateDns', 'operatorRefusal', 'apimToBackend', 'flexDeployPrivateStorage', 'publicNetworkAccess')
$failed = @($hard | Where-Object { -not $checks[$_].passed })
$ev = @{ checks = $checks; vantages = 'ops-runner job, Flex Function app, echo Container App (all VNet-integrated); operator machine (not integrated)'; deployedShape = @{ natGateway = (Get-StateValue 'azure.natGateway'); defaultOutboundAccess = (Get-StateValue 'azure.defaultOutboundAccess') }; stopForUser = @($stop) }
if ($stop.Count) {
    $null = Write-ProbeResult -Id 'PR-11' -Status fail -Verdict "STOP FOR USER INPUT (design-level): $($stop -join '; ')." -Evidence ($ev + @{ stopForUserInput = $true }) -OnFailure 'Return to the user: this is not a fallback (Details section 12 PR-11).'
}
elseif ($failed.Count) {
    $null = Write-ProbeResult -Id 'PR-11' -Status fail -Verdict "Failing private-network checks: $($failed -join ', '). Read the per-vantage rows (DNS zone links, subnet and PE state) and fix the IaC shape." -Evidence $ev -OnFailure 'Fix private DNS links, endpoints or subnet delegation and re-run PR-11.'
}
elseif (-not $egressOk) {
    $null = Write-ProbeResult -Id 'PR-11' -Status fallback -Verdict 'Private endpoints, DNS, operator refusal, APIM to backend and the Flex deploy are proven, but outbound egress fails from at least one VNet-integrated vantage with the deployed default-outbound setting: add the NAT gateway variant (about USD 36 per month) and record the cost.' -Evidence $ev -Fallback 'NAT gateway variant'
}
else {
    $null = Write-ProbeResult -Id 'PR-11' -Status pass -Verdict 'Private network path proven: private DNS resolution and connections from the job, the Flex app and the Container App; operator data-plane calls refused while ARM works; egress reaches Entra, Foundry, Document Intelligence and ACS; APIM reaches the backend; Flex deployed and started with private storage; publicNetworkAccess recorded. Deletion order is recorded at teardown.' -Evidence $ev
}
