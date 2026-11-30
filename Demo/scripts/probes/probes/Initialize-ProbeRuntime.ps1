#requires -Version 7.0
<#
.SYNOPSIS  the implementation-T01/T02: configures the deployed probe estate so the probes can run (roles, image, Function code, APIM MCP chain, Foundry connections and agents).
.DESCRIPTION
    -Phase Core     role assignments by name (each recorded by ID), custom verifier role, echo + ops-runner image build, Container App update, in-VNet SQL users, ledger check and
                    evidence blob through the ops-runner job, Function package build and One Deploy (private host storage), Entra app-role grants for the Function and project identities,
                    probe user (password only in a DPAPI-protected local file).
    -Phase Apim     waits for APIM Developer, grants Svc.Apim to its identity, learns the real token `aud`, creates named values, imports the pack's extraction OpenAPI,
                    creates the MCP server (Developer tier check) with its tools and applies the pack's GENERATED policy unmodified (falls back to rate-limit-by-key only if
                    quota-by-key is rejected, labelled as a deviation).
    -Phase Foundry  project connections (project-managed-identity, tools audience) in projects A and B and the three probe agents.
    Every step is idempotent. Run only behind the Impactful-Action Gate (it creates resources and Entra grants).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Core', 'Apim', 'Foundry')][string]$Phase,
    [switch]$SkipPipInstall,
    [string]$TenantId
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')
. (Join-Path $PSScriptRoot '../lib/ProbeEntra.ps1')

Initialize-ProbeOut
$acct = Connect-ProbeContext -TenantId $TenantId
$sub = $script:Const.SubscriptionId
$rg = $script:Const.ResourceGroup
$rgScope = "/subscriptions/$sub/resourceGroups/$rg"
$names = Get-StateValue 'names'
$az = Get-StateValue 'azure'
if (-not $names -or -not $az) { throw 'State is incomplete: run New-ProbeInfra.ps1 -Apply first.' }
$arm = 'https://management.azure.com'

function Wait-RoleReady {
    <# Role assignments take minutes to propagate. Runs a probe scriptblock until it succeeds. #>
    param([scriptblock]$Test, [string]$What, [int]$Seconds = 420)
    return (Wait-Until -Condition $Test -TimeoutSeconds $Seconds -IntervalSeconds 20 -What $What)
}

# ===================================================================================================================
function Initialize-CoreRoles {
    Write-Step 'Assigning roles by name (each assignment ID is recorded in the manifest).'
    $op = Get-StateValue 'operator'
    $funcMi = $az.funcPrincipalId
    $ids = @{}
    foreach ($role in 'Storage Blob Data Owner', 'Storage Queue Data Contributor', 'Storage Table Data Contributor') { $ids["func:$role"] = Resolve-RoleAssignment -PrincipalId $funcMi -RoleName $role -Scope $az.stFuncId }
    $ids['func:dts'] = Resolve-RoleAssignment -PrincipalId $funcMi -RoleName 'Durable Task Data Contributor' -Scope "$rgScope/providers/Microsoft.DurableTask/schedulers/$($names.dts)"
    $keyScope = "$rgScope/providers/Microsoft.KeyVault/vaults/$($names.kv)/keys/$($names.keyName)"
    $ids['func:keySign'] = Resolve-RoleAssignment -PrincipalId $funcMi -RoleName 'Key Vault Crypto User' -Scope $keyScope
    $ids['op:ai'] = Resolve-RoleAssignment -PrincipalId $op.oid -RoleName 'Azure AI User' -Scope "$rgScope/providers/Microsoft.CognitiveServices/accounts/$($names.ai)" -PrincipalType User
    # The operator holds data roles on Storage and Key Vault ONLY so PR-11 can show that the PRIVATE ENDPOINT, not RBAC, refuses the operator machine
    # (403 ForbiddenByConnection / AuthorizationFailure with a valid role). The operator cannot use them: the data planes are private.
    $ids['op:blob'] = Resolve-RoleAssignment -PrincipalId $op.oid -RoleName 'Storage Blob Data Contributor' -Scope $az.stFuncId -PrincipalType User
    $ids['op:kv'] = Resolve-RoleAssignment -PrincipalId $op.oid -RoleName 'Key Vault Crypto User' -Scope "$rgScope/providers/Microsoft.KeyVault/vaults/$($names.kv)" -PrincipalType User
    # The ops-runner identity (SQL administrator through Bicep) also does the in-VNet Blob upload and Key Vault data-plane check.
    $ids['ops:blob'] = Resolve-RoleAssignment -PrincipalId $az.opsPrincipalId -RoleName 'Storage Blob Data Contributor' -Scope $az.stFuncId
    $ids['ops:keySign'] = Resolve-RoleAssignment -PrincipalId $az.opsPrincipalId -RoleName 'Key Vault Crypto User' -Scope $keyScope

    # Custom role for the verifier identity: public key read only (security S4: a verifier can never sign).
    $roleName = "tf-key-public-reader-probe-$(Get-StateValue 'suffix')"
    $existing = Invoke-Az -ArgList @('role', 'definition', 'list', '--name', $roleName, '--scope', $rgScope, '--query', '[0].id', '-o', 'tsv') -Text -AllowFail
    if ((Test-AzFailed $existing) -or [string]::IsNullOrWhiteSpace($existing)) {
        $defFile = Join-Path $script:OutDir 'build/verifier-role.json'
        Set-Content -Path $defFile -Encoding utf8 -Value (@{ Name = $roleName; IsCustom = $true; Description = 'CS22 probe: read the public part of the approval-signing key only.'
                Actions = @(); DataActions = @('Microsoft.KeyVault/vaults/keys/read'); AssignableScopes = @($rgScope) } | ConvertTo-Json -Depth 5)
        $def = Invoke-Az -ArgList @('role', 'definition', 'create', '--role-definition', "@$defFile")
        Add-ManifestEntry -Kind roleDefinition -Id $def.id -DisplayName $roleName
    }
    Set-StateValue -Path 'azure.verifierRoleName' -Value $roleName
    $ids['verifier:keyRead'] = Wait-RoleReady -What 'custom role visible' -Test { Resolve-RoleAssignment -PrincipalId $az.verifierPrincipalId -RoleName $roleName -Scope $keyScope } 
    $failed = @($ids.Keys | Where-Object { -not $ids[$_] })
    if ($failed.Count) { Write-Warn "Role assignments not confirmed: $($failed -join ', ')" }
    return $failed
}

function Publish-EchoImage {
    $acrScope = "$rgScope/providers/Microsoft.ContainerRegistry/registries/$($az.acrName)"
    $null = Resolve-RoleAssignment -PrincipalId $az.echoPrincipalId -RoleName 'AcrPull' -Scope $acrScope
    $tag = 'probe-echo:v2'
    $ver = 'v2'
    $have = Invoke-Az -ArgList @('acr', 'repository', 'show-tags', '--name', $az.acrName, '--repository', 'probe-echo', '-o', 'json') -AllowFail
    if ((Test-AzFailed $have) -or (@($have) -notcontains $ver)) {
        Write-Step 'Building the echo + ops-runner image in the probe ACR (az acr build; includes the Microsoft ODBC driver, takes a few minutes).'
        $b = Invoke-Az -ArgList @('acr', 'build', '--registry', $az.acrName, '--image', $tag, '--file', 'Dockerfile', (Join-Path $script:ProbeRoot 'echo'), '--no-logs') -AllowFail -Text
        $ok = Wait-Until -What 'image tag in ACR' -TimeoutSeconds 900 -IntervalSeconds 20 -Condition {
            $t = Invoke-Az -ArgList @('acr', 'repository', 'show-tags', '--name', $az.acrName, '--repository', 'probe-echo', '-o', 'json') -AllowFail
            (-not (Test-AzFailed $t)) -and (@($t) -contains $ver)
        }
        if (-not $ok) {
            $docker = Get-Command docker -ErrorAction SilentlyContinue
            if ($docker) {
                Write-Warn 'ACR build did not produce the image; trying local docker build and push.'
                $null = Invoke-Az -ArgList @('acr', 'login', '--name', $az.acrName) -AllowFail -Text
                & docker build -t "$($az.acrLoginServer)/$tag" (Join-Path $script:ProbeRoot 'echo'); if ($LASTEXITCODE -eq 0) { & docker push "$($az.acrLoginServer)/$tag" }
            }
            else { throw "Echo image build failed (ACR Tasks unavailable and no local docker). az said: $(if (Test-AzFailed $b) { $b.Error })" }
        }
    }
    Set-StateValue -Path 'azure.opsImage' -Value "$($az.acrLoginServer)/$tag"
    Write-Step 'Pointing the Container App at the built image (registry authentication with its managed identity; waits for AcrPull to propagate).'
    $set = Wait-Until -What 'containerapp registry set' -TimeoutSeconds 420 -IntervalSeconds 30 -Condition {
        $r = Invoke-Az -ArgList @('containerapp', 'registry', 'set', '--name', $az.echoAppName, '--resource-group', $rg, '--server', $az.acrLoginServer, '--identity', 'system') -AllowFail
        -not (Test-AzFailed $r)
    }
    if (-not $set) { throw 'Could not configure registry identity on the Container App.' }
    $null = Invoke-Az -ArgList @('containerapp', 'update', '--name', $az.echoAppName, '--resource-group', $rg, '--image', "$($az.acrLoginServer)/$tag", '--min-replicas', '0', '--max-replicas', '1')
    $unauth = Wait-Until -What 'echo app answering 401 at the Easy Auth edge' -TimeoutSeconds 300 -IntervalSeconds 15 -Condition {
        try { $r = Invoke-WebRequest -Uri "https://$($az.echoFqdn)/healthz" -SkipHttpErrorCheck -TimeoutSec 60; $r.StatusCode }
        catch { $null }
    }
    Set-StateValue -Path 'azure.echoEdgeStatusUnauthenticated' -Value $unauth
    if ($unauth -ne 401) { Write-Warn "Unauthenticated request to the echo app returned $unauth (expected 401 from Easy Auth)." }
}

function Publish-ProbeFunction {
    $py = Get-ProbePython -SkipInstall:$SkipPipInstall
    $src = Join-Path $script:ProbeRoot 'functionapp'
    $stage = Join-Path $script:OutDir 'build/func'
    $zip = Join-Path $script:OutDir 'build/probe-func.zip'
    Remove-Item -Recurse -Force $stage, $zip -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    Copy-Item (Join-Path $src '*') $stage -Recurse
    Write-Step 'Building the Function package (linux x86_64, Python 3.12 wheels; no remote build).'
    & $py -m pip install --quiet --disable-pip-version-check -r (Join-Path $stage 'requirements.txt') --target (Join-Path $stage '.python_packages/lib/site-packages') --platform manylinux2014_x86_64 --python-version 3.12 --implementation cp --only-binary=:all:
    if ($LASTEXITCODE -ne 0) { throw 'pip could not resolve linux wheels for the Function package.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    Write-Step 'Deploying the package to the VNet-integrated Flex Consumption app (One Deploy; its host storage is PRIVATE, so this is the PR-11 deploy proof).'
    $deployWatch = [Diagnostics.Stopwatch]::StartNew()
    $method = 'az functionapp deploy --type zip (One Deploy)'
    $d = Invoke-Az -ArgList @('functionapp', 'deploy', '--resource-group', $rg, '--name', $names.func, '--src-path', $zip, '--type', 'zip') -AllowFail -Text
    $deployErr = $null
    if (Test-AzFailed $d) {
        $deployErr = $d.Error
        Write-Warn "az functionapp deploy failed ($($d.Error)); trying config-zip."
        $method = 'az functionapp deployment source config-zip (fallback after One Deploy failed)'
        $cz = Invoke-Az -ArgList @('functionapp', 'deployment', 'source', 'config-zip', '--resource-group', $rg, '--name', $names.func, '--src', $zip) -AllowFail -Text
        if (Test-AzFailed $cz) { $deployErr = "$deployErr | config-zip: $($cz.Error)" } else { $deployErr = $null }
    }
    $deploySeconds = [math]::Round($deployWatch.Elapsed.TotalSeconds, 1)
    $script:FunctionKeyCache = $null
    $alive = Wait-Until -What 'Function host answering /api/ping' -TimeoutSeconds 420 -IntervalSeconds 20 -Condition {
        $script:FunctionKeyCache = $null
        $r = Invoke-ProbeFunction -Route 'ping' -Method GET -TimeoutSec 60
        if ($r.httpStatus -eq 200) { $r } else { $null }
    }
    # PR-11 evidence: did a code deploy and a host start work while the host storage account is private?
    Set-StateValue -Path 'azure.flexDeploy' -Value @{ method = $method; deploySucceeded = ($null -eq $deployErr); deploySeconds = $deploySeconds; error = $(if ($deployErr) { Hide-Secrets $deployErr }); hostStarted = [bool]$alive; storagePublicNetworkAccess = (Get-StateValue 'azure.pna.afterCreate.services.storage.publicNetworkAccess') }
    if (-not $alive) { throw 'The Function app did not start (private host storage). Check: the five private endpoints and DNS links, the Function MI storage roles, Flex quota in the region, the package build. This is a stop for user input at G0 (design-level), not a fallback.' }
    Set-StateValue -Path 'azure.funcPingSystemOid' -Value $alive.body.systemIdentity.oid
    Set-StateValue -Path 'azure.funcPingMatchesPrincipal' -Value ($alive.body.systemIdentity.oid -eq $az.funcPrincipalId)
}

function Grant-CoreAppRoles {
    Write-Step 'Granting Entra app roles to the managed identities (Function: Svc.Workflow; projects A and B: Tools.Extraction).'
    $plat = Get-StateValue 'entra.platformSpId'; $tools = Get-StateValue 'entra.toolsSpId'
    $grants = @(
        @{ p = $az.funcPrincipalId; r = $plat; v = 'Svc.Workflow' }, @{ p = $az.projectAPrincipalId; r = $tools; v = 'Tools.Extraction' }, @{ p = $az.projectBPrincipalId; r = $tools; v = 'Tools.Extraction' }
    )
    foreach ($g in $grants) {
        $ok = Wait-Until -What "app role $($g.v) grant" -TimeoutSeconds 240 -IntervalSeconds 15 -Condition { Grant-ProbeAppRole -PrincipalSpId $g.p -ResourceSpId $g.r -RoleValue $g.v }
        if (-not $ok) { throw "App role $($g.v) could not be granted (operator Entra rights? identity replication?)." }
    }
}

function Initialize-SqlBlobAndUser {
    <# Everything that needs a PRIVATE data plane runs in the in-VNet ops-runner job (the operator machine cannot reach SQL, Key Vault or Blob). #>
    $az2 = Get-StateValue 'azure'
    $op = Get-StateValue 'operator'

    # 1. ops-runner reachable (image pull with AcrPull propagating, job start, Log Analytics ingestion)
    Write-Step 'Starting the ops-runner job (first execution: image pull, identity and Log Analytics ingestion take a few minutes).'
    $ping = $null
    for ($i = 1; $i -le 3; $i++) {
        $ping = Invoke-OpsRunner -Mode ping -TimeoutSeconds 600
        if ($ping.ok) { break }
        Write-Warn "ops-runner ping attempt $i failed: status=$($ping.status) $(Get-Prop $ping 'error' '')"
        Start-Sleep -Seconds 60
    }
    Set-StateValue -Path 'azure.opsRunnerPing' -Value @{ ok = [bool]$ping.ok; requestToStartSec = $ping.requestToStartSec; durationSec = $ping.durationSec; status = $ping.status }
    if (-not $ping.ok) { throw "The ops-runner job could not run (status $($ping.status)). The in-VNet data-plane path is down; see the job executions and Log Analytics. $(Get-Prop $ping 'error' '')" }

    # 2. SQL users for the other identities (WITH SID, no Graph lookup in SQL) plus the ledger-table check, as the SQL administrator
    $funcSp = Invoke-Graph -Method GET -Path "/servicePrincipals/$($az2.funcPrincipalId)?`$select=appId"
    $echoSp = Invoke-Graph -Method GET -Path "/servicePrincipals/$($az2.echoPrincipalId)?`$select=appId"
    $sidFunc = ConvertTo-SqlSidLiteral -ClientId $funcSp.appId
    $sidEcho = ConvertTo-SqlSidLiteral -ClientId $echoSp.appId
    $sql = @"
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'$($names.func)') EXEC(N'CREATE USER [$($names.func)] WITH SID = $sidFunc, TYPE = E');
GO
ALTER ROLE db_datareader ADD MEMBER [$($names.func)];
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'$($names.ca)') EXEC(N'CREATE USER [$($names.ca)] WITH SID = $sidEcho, TYPE = E');
GO
ALTER ROLE db_datareader ADD MEMBER [$($names.ca)];
GO
IF OBJECT_ID(N'dbo.probe_ledger_append') IS NULL CREATE TABLE dbo.probe_ledger_append (id int NOT NULL, note nvarchar(40) NULL) WITH (LEDGER = ON (APPEND_ONLY = ON));
GO
INSERT INTO dbo.probe_ledger_append (id, note) VALUES (1, N'probe');
GO
SELECT COUNT(*) AS ledgerAppendOnlyTables FROM sys.tables WHERE name = N'probe_ledger_append' AND ledger_type_desc LIKE N'APPEND_ONLY%';
GO
SELECT name, type_desc FROM sys.database_principals WHERE name IN (N'$($names.func)', N'$($names.ca)');
"@
    $r = Invoke-OpsRunner -Mode sql-exec -Env @{ OPS_SQL_B64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($sql)) } -TimeoutSeconds 900
    $ledgerRow = $null
    if ($r.result) { $ledgerRow = @(@(Get-Prop $r.result 'batches' @()) | Where-Object { (Get-Prop $_ 'columns') -contains 'ledgerAppendOnlyTables' }) | Select-Object -First 1 }
    $ledgerSupported = $ledgerRow -and (@(Get-Prop $ledgerRow 'rows' @())[0][0] -eq '1')
    Set-StateValue -Path 'azure.sqlUsersCreated' -Value ([bool]$r.ok)
    Set-StateValue -Path 'azure.ledgerCheck' -Value @{ ledgerTablesSupported = [bool]$ledgerSupported; viaOpsRunner = $true; ok = [bool]$r.ok; executionName = $r.executionName; error = $(if ($r.ok) { $null } else { "$(Get-Prop $r 'error' '') $(Hide-Secrets (($r.result | ConvertTo-Json -Depth 6 -Compress)))" }) }
    if (-not $r.ok) { Write-Warn 'Creating the SQL users or the ledger check failed (see azure.ledgerCheck in state); PR-08 will report it.' }

    # 3. immutability test blob through the Blob private endpoint (the job identity holds Storage Blob Data Contributor; roles may still be propagating)
    $blob = $null
    for ($i = 1; $i -le 3; $i++) {
        $blob = Invoke-OpsRunner -Mode blob-put -TimeoutSeconds 600
        if ($blob.ok) { break }
        Write-Step 'Blob upload from the job failed (role propagation?); retrying in 90 s.'
        Start-Sleep -Seconds 90
    }
    Set-StateValue -Path 'azure.immutableBlobUploaded' -Value ([bool]$blob.ok)
    Set-StateValue -Path 'azure.immutableBlobEvidence' -Value @{ ok = [bool]$blob.ok; result = $blob.result; executionName = $blob.executionName }

    # 4. the probe user (password only in a DPAPI-protected local file)
    New-ProbeUser -NotifyEmail (Get-StateValue 'notifyEmail')
}

# ===================================================================================================================
function Wait-ProbeApim {
    Write-Step 'Waiting for the APIM Developer deployment (typically 30 to 60 minutes).'
    $s = Wait-Until -What 'APIM deployment' -TimeoutSeconds 5400 -IntervalSeconds 60 -Condition {
        $d = Invoke-Az -ArgList @('deployment', 'sub', 'show', '--name', 'cs22probe-apim', '-o', 'json') -AllowFail
        if (Test-AzFailed $d) { return $null }
        if ($d.properties.provisioningState -eq 'Succeeded') { return 'Succeeded' }
        if ($d.properties.provisioningState -in 'Failed', 'Canceled') { return 'Failed' }
        return $null
    }
    if ($s -ne 'Succeeded') { throw "APIM deployment did not succeed (state: $s). Check az deployment operation sub list --name cs22probe-apim." }
    $o = Invoke-Az -ArgList @('deployment', 'sub', 'show', '--name', 'cs22probe-apim', '--query', 'properties.outputs.apimOutputs.value', '-o', 'json')
    Set-StateValue -Path 'azure.apimPrincipalId' -Value $o.apimPrincipalId
    Set-StateValue -Path 'azure.apimGateway' -Value $o.apimGateway
}

function Invoke-ApimPut {
    param([string]$Path, [hashtable]$Body, [string]$ApiVersion = '2024-05-01', [switch]$AllowFail)
    $base = "$arm$rgScope/providers/Microsoft.ApiManagement/service/$($names.apim)"
    return (Invoke-AzRest -Method PUT -Url "$base/${Path}?api-version=$ApiVersion" -Body $Body -Headers @('If-Match=*') -AllowFail:$AllowFail)
}

function Initialize-ApimChain {
    $base = "$arm$rgScope/providers/Microsoft.ApiManagement/service/$($names.apim)"
    $apim = Invoke-AzRest -Method GET -Url "${base}?api-version=2024-05-01"
    Set-StateValue -Path 'azure.apimSku' -Value $apim.sku.name
    if ($apim.sku.name -ne 'Developer') { throw "APIM tier is $($apim.sku.name), expected Developer." }
    $apimMi = $apim.identity.principalId
    Set-StateValue -Path 'azure.apimPrincipalId' -Value $apimMi

    Write-Step 'Granting Svc.Apim to the APIM managed identity.'
    $null = Wait-Until -What 'Svc.Apim grant' -TimeoutSeconds 240 -IntervalSeconds 15 -Condition { Grant-ProbeAppRole -PrincipalSpId $apimMi -ResourceSpId (Get-StateValue 'entra.platformSpId') -RoleValue 'Svc.Apim' }

    # The pack's app registration uses v2 access tokens, whose `aud` is the client ID, not the api:// URI. The policy checks ONE audience named value,
    # so learn what the managed identity token really carries instead of assuming (finding).
    $toolsUri = Get-StateValue 'entra.toolsAudience'
    $cl = Invoke-ProbeFunction -Route 'claims' -Body @{ resource = $toolsUri } -TimeoutSec 120
    $obs = if ($cl.body -and $cl.body.ok) { $cl.body.claims } else { $null }
    $toolsAud = if ($obs -and $obs.aud) { $obs.aud } else { $toolsUri }
    Set-StateValue -Path 'azure.observedToolsToken' -Value @{ aud = $toolsAud; ver = $(if ($obs) { $obs.ver } else { $null }); iss = $(if ($obs) { $obs.iss } else { $null }); requestedResource = $toolsUri }
    Write-Step "Tools token as issued to a managed identity: aud=$toolsAud ver=$(if ($obs) { $obs.ver })."

    Write-Step 'Creating APIM named values (tenant, audiences, project A object ID on the allow-list, kill switch = running).'
    $values = [ordered]@{
        'tf-tenant-id' = $acct.tenantId; 'tf-tools-audience' = $toolsAud; 'tf-adapters-audience' = (Get-StateValue 'entra.platformAudience')
        'tf-agent-oid-extraction' = $az.projectAPrincipalId; 'tf-ks-extraction' = 'running'
    }
    foreach ($k in $values.Keys) { $null = Invoke-ApimPut -Path "namedValues/$k" -Body @{ properties = @{ displayName = $k; value = $values[$k]; secret = $false } } }

    Write-Step "Importing the pack's mcp-tf-extraction OpenAPI as the REST API behind the MCP server (servers[] points at the echo app)."
    $oa = Get-Content (Get-PackFile 'tools/openapi/mcp-tf-extraction.openapi.json') -Raw | ConvertFrom-Json -Depth 50
    $oa.servers = @(@{ url = "https://$($az.echoFqdn)/mcp-tf-extraction" })
    $oaText = $oa | ConvertTo-Json -Depth 50
    $null = Invoke-ApimPut -Path 'apis/tf-extraction-rest' -Body @{ properties = @{ displayName = 'tf-extraction-rest (probe)'; path = 'tf-extraction-rest'; protocols = @('https'); subscriptionRequired = $false
                serviceUrl = "https://$($az.echoFqdn)/mcp-tf-extraction"; format = 'openapi+json'; value = $oaText } }
    $ops = (Invoke-AzRest -Method GET -Url "$base/apis/tf-extraction-rest/operations?api-version=2024-05-01").value
    Set-StateValue -Path 'azure.restOperations' -Value @($ops | ForEach-Object { $_.name })

    Write-Step 'Creating the MCP server (API type mcp, 2025-09-01-preview) on the Developer tier.'
    $mcp = Invoke-ApimPut -Path 'apis/mcp-tf-extraction' -ApiVersion '2025-09-01-preview' -AllowFail -Body @{ properties = @{ type = 'mcp'; path = 'mcp-tf-extraction'; displayName = 'mcp-tf-extraction (probe)'
                description = 'CS22 probe MCP server backed by the extraction REST API'; protocols = @('https'); subscriptionRequired = $false } }
    if (Test-AzFailed $mcp) {
        Set-StateValue -Path 'azure.mcpSupported' -Value $false
        Set-StateValue -Path 'azure.mcpError' -Value $mcp.Error
        Write-Warn "APIM Developer refused the MCP server resource: $($mcp.Error)"
        return
    }
    Set-StateValue -Path 'azure.mcpSupported' -Value $true
    $null = Wait-Until -What 'MCP server provisioned' -TimeoutSeconds 180 -IntervalSeconds 10 -Condition {
        $g = Invoke-AzRest -Method GET -Url "$base/apis/mcp-tf-extraction?api-version=2025-09-01-preview" -AllowFail
        (-not (Test-AzFailed $g)) -and ($g.properties.PSObject.Properties['provisioningState'] -eq $null -or $g.properties.provisioningState -ne 'InProgress')
    }
    foreach ($op in $ops) {
        $t = Invoke-ApimPut -Path "apis/mcp-tf-extraction/tools/$($op.name)" -ApiVersion '2025-09-01-preview' -AllowFail -Body @{ properties = @{ displayName = $op.name; description = "Probe tool $($op.name)"
                    operationId = "$rgScope/providers/Microsoft.ApiManagement/service/$($names.apim)/apis/tf-extraction-rest/operations/$($op.name)" } }
        if (Test-AzFailed $t) { Write-Warn "Tool $($op.name) failed: $($t.Error)" }
    }

    Write-Step "Applying the pack's generated policy for mcp-tf-extraction (unmodified; named values are substituted by APIM)."
    $policyPath = Get-PackFile 'apim/policies/mcp-tf-extraction.policy.xml'
    $orig = Get-Content $policyPath -Raw
    Set-StateValue -Path 'azure.policySha256Pack' -Value (Get-Sha256Hex $policyPath)
    $attempts = @(@{ label = 'unmodified'; text = $orig })
    $applied = $null; $errors = @()
    $queue = [System.Collections.Generic.Queue[hashtable]]::new(); $queue.Enqueue($attempts[0])
    while ($queue.Count -gt 0 -and -not $applied) {
        $a = $queue.Dequeue()
        $r = Invoke-ApimPut -Path 'apis/mcp-tf-extraction/policies/policy' -ApiVersion '2025-09-01-preview' -AllowFail -Body @{ properties = @{ format = 'rawxml'; value = $a.text } }
        if (-not (Test-AzFailed $r)) { $applied = $a; break }
        $errors += "$($a.label): $(Hide-Secrets $r.Error)"
        if ($r.Error -match '(?i)quota' -and $a.label -notlike '*rate-limit*') {
            $v = [regex]::Replace($a.text, '<quota-by-key[^>]*/>', '<rate-limit-by-key calls="100000" renewal-period="86400" counter-key="tf-extraction" />')
            $queue.Enqueue(@{ label = 'DEVIATION rate-limit-by-key replaces quota-by-key'; text = $v })
        }
        elseif ($r.Error -match '(?i)comment|xml|unexpected|invalid' -and $a.label -eq 'unmodified') {
            $queue.Enqueue(@{ label = 'DEVIATION leading XML comment removed'; text = ([regex]::Replace($a.text, '^\s*<!--.*?-->\s*', '', 'Singleline')) })
        }
    }
    if (-not $applied) { Set-StateValue -Path 'azure.policyApplied' -Value $false; Set-StateValue -Path 'azure.policyErrors' -Value $errors; Write-Warn "Policy not applied: $($errors -join ' | ')"; return }
    Set-StateValue -Path 'azure.policyApplied' -Value $true
    Set-StateValue -Path 'azure.policyVariant' -Value $applied.label
    Set-StateValue -Path 'azure.policyMode' -Value $(if ($applied.text -match '<quota-by-key') { 'quota-by-key' } else { 'rate-limit-by-key' })
    Set-StateValue -Path 'azure.policyErrors' -Value $errors
    $tmp = Join-Path $script:OutDir 'build/applied-policy.xml'
    Set-Content -Path $tmp -Value $applied.text -Encoding utf8 -NoNewline
    Set-StateValue -Path 'azure.policySha256Applied' -Value (Get-Sha256Hex $tmp)
}

# ===================================================================================================================
function New-FoundryConnections {
    $toolsUri = Get-StateValue 'entra.toolsAudience'
    $target = "$($az.apimGateway.TrimEnd('/'))/mcp-tf-extraction/mcp"
    $conn = $az.connectionName
    $attempts = @(
        @{ api = '2025-04-01-preview'; meta = @{ ApiType = 'Azure' } }, @{ api = '2025-06-01'; meta = @{ ApiType = 'Azure' } },
        @{ api = '2025-04-01-preview'; meta = @{ type = 'custom_MCP' } }, @{ api = '2025-10-01-preview'; meta = @{ ApiType = 'Azure' } }
    )
    $result = @{}
    foreach ($proj in @(@('A', $names.projA), @('B', $names.projB))) {
        $done = $false; $errs = @()
        foreach ($a in $attempts) {
            $url = "$arm$rgScope/providers/Microsoft.CognitiveServices/accounts/$($names.ai)/projects/$($proj[1])/connections/${conn}?api-version=$($a.api)"
            $r = Invoke-AzRest -Method PUT -Url $url -AllowFail -Body @{ properties = @{ category = 'RemoteTool'; target = $target; authType = 'ProjectManagedIdentity'; isSharedToAll = $false; audience = $toolsUri; metadata = $a.meta } }
            if (-not (Test-AzFailed $r)) { $done = $true; $result[$proj[0]] = @{ apiVersion = $a.api; metadata = ($a.meta.Keys -join ','); authType = $r.properties.authType; audience = $r.properties.audience }; break }
            $errs += "$($a.api)/$($a.meta.Keys -join ','): $(Hide-Secrets $r.Error)"
        }
        if (-not $done) {
            $azd = Get-Command azd -ErrorAction SilentlyContinue
            if ($azd) {
                $null = & azd ai project set "$($az["project$($proj[0])Endpoint"])" 2>&1
                $c = & azd ai connection create $conn --kind remote-tool --target $target --auth-type project-managed-identity --audience $toolsUri --no-prompt 2>&1
                if ($LASTEXITCODE -eq 0) { $done = $true; $result[$proj[0]] = @{ via = 'azd ai connection create' } }
            }
        }
        if (-not $done) { $result[$proj[0]] = @{ failed = $true; errors = $errs }; Write-Warn "Connection in project $($proj[0]) failed: $($errs -join ' | ')" }
    }
    Set-StateValue -Path 'azure.connections' -Value $result
    return $result
}

function New-ProbeAgents {
    $py = Get-ProbePython -SkipInstall:$SkipPipInstall
    Write-Step 'Creating the three probe agents (retries while the operator Azure AI User role propagates).'
    $out = $null
    $ok = Wait-Until -What 'agent creation' -TimeoutSeconds 600 -IntervalSeconds 45 -Condition {
        $o = & $py (Join-Path $script:ProbeRoot 'tools/foundry_setup.py') --state $script:StatePath 2>&1
        if ($LASTEXITCODE -eq 0) { $script:agentOut = $o; $true } else { Write-Verbose (Hide-Secrets ($o -join ' ')); $script:lastAgentErr = (Hide-Secrets (($o | Select-Object -Last 3) -join ' ')); $false }
    }
    if (-not $ok) { throw "Agent creation failed: $($script:lastAgentErr)" }
    $agents = @($script:agentOut | Where-Object { $_ -like '{*' } | ForEach-Object { $_ | ConvertFrom-Json })
    Set-StateValue -Path 'azure.agents' -Value @($agents | ForEach-Object { @{ agent = $_.agent; project = $_.project; version = $_.version } })
}

switch ($Phase) {
    'Core' {
        $null = Initialize-CoreRoles
        $az = Get-StateValue 'azure'
        Publish-EchoImage
        $az = Get-StateValue 'azure'
        Initialize-SqlBlobAndUser
        Publish-ProbeFunction
        Grant-CoreAppRoles
        $null = Get-PnaSnapshot -Label 'afterRuntime'
        Write-Step 'Core runtime configuration complete.'
    }
    'Apim' {
        Wait-ProbeApim
        Initialize-ApimChain
        Write-Step "APIM chain configured: MCP supported=$(Get-StateValue 'azure.mcpSupported'), policy mode=$(Get-StateValue 'azure.policyMode')."
    }
    'Foundry' {
        if (-not (Get-StateValue 'azure.mcpSupported')) { throw 'APIM MCP server was not created; the Foundry connection has nothing to target. See PR-04 verdict.' }
        $c = New-FoundryConnections
        New-ProbeAgents
        Write-Step 'Foundry connections and agents ready. Connection updates take about 120 s to propagate (Foundry caches connection details).'
        Start-Sleep -Seconds 120
    }
}
