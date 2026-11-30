#requires -Version 7.0
<#
.SYNOPSIS
    Child-process harness of Test-HooksFreshEstate.ps1: runs ONE azd hook (or the acr/AcrClamAv.ps1 library) under `Set-StrictMode -Version Latest` against a FAKE Azure, and writes what happened to a JSON file.
.DESCRIPTION
    an earlier revision (gs9-fix-dev), after an earlier walking-skeleton run crashed in preprovision on a fresh estate (`$null.Count` under strict mode) because no hook test ran a hook against an estate that does not exist yet.
    Nothing here reaches Azure, Entra, azd or the network. The fakes sit BELOW the hook code, at the process boundary the hooks really use, so the real hook and library code runs unchanged:
      * `az`    a global function (the hooks call `& az ...`): a small in-memory subscription (resource group, ACR, pinned image, Foundry accounts, ops-runner tags) driven by the scenario;
      * `azd`   a global function: `env set` is recorded (and exported to the process like the real azd does), `env get-values` lists the recorded values;
      * `Invoke-WebRequest` a global function that shadows the cmdlet: the one HTTP exit of the REST wrappers (Invoke-BearerRest). A tiny Microsoft Graph (applications, service principals, app role
        assignments), an ARM store (GET/PUT/PATCH/DELETE of resource IDs) and a Log Analytics answer for the ops-runner run;
      * `Start-Sleep` a global function that never sleeps and fails the case after a budget of calls (a hook that polls for something the fake never provides would otherwise spin).
    The hook runs with the environment of the scenario only (azd puts the azd environment values into the hook process the same way):
      fresh        a sandbox with NO estate: resource group absent, no ACR, no pinned image, no salt, no Foundry account, no Entra object, no provision outputs, empty `az` answers;
      reprovision  everything present as after a complete `azd up`: group, ACR with the pinned image, salt and its Foundry account, apps, all azd outputs, kill-switch values, ops-runner job;
      partial      (preprovision only) the re-run after an interrupted first preprovision: group and ACR exist, the pinned image and the salt do not, no Foundry account, no azd output;
      orphan       (preprovision only) group with a Foundry account but no salt in the azd environment (a lost azd value): preprovision must stop with its own message.
    The result file holds: completed, error { message, fqid, type, line }, azdSets (name -> value), calls (az / REST summary), unhandled (calls the fake had no rule for), sleeps.
    Usage (by the orchestrator only):  pwsh -NoProfile -File Invoke-HookCase.ps1 -Hook preprovision -Scenario fresh -DemoTree <tmp>/Demo -ResultPath <file> -SandboxDir <dir>
#>
param(
    [Parameter(Mandatory)][ValidateSet('preprovision', 'postprovision', 'predeploy', 'postdeploy', 'predown', 'postdown', 'AcrClamAv')][string]$Hook,
    [Parameter(Mandatory)][ValidateSet('fresh', 'reprovision', 'partial', 'orphan')][string]$Scenario,
    [Parameter(Mandatory)][string]$DemoTree,
    [Parameter(Mandatory)][string]$ResultPath,
    [Parameter(Mandatory)][string]$SandboxDir,
    [string]$EnvName = 'tfx1',
    # DEV-069: the APIM management endpoint of a Developer-tier service fails during scheduled maintenance. `persistent`: every read of a tf-ks-* named value answers 500
    # ManagementApiRequestFailed; `once`: the first three reads do, then the service is healthy again. Only meaningful with -Scenario reprovision.
    # DEV-113: `mcptools` = the live state the final deployment RC redeploy left (mcp-tf-extraction keeps 2 of its 3 tools, the other servers expose none) plus one tool the build output
    # does not define (`legacy_tool` on mcp-tf-sharia). Only meaningful with -Scenario reprovision.
    # DEV-114: `mcpdup` = the earlier-revision state (every tool new at that provision is two entities: a generated-ID one and a named twin). Only meaningful with -Scenario reprovision.
    [ValidateSet('none', 'persistent', 'once', 'mcptools', 'mcpdup')][string]$Fault = 'none'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$InformationPreference = 'SilentlyContinue'
$hooksDir = Join-Path $DemoTree 'scripts/hooks'
. (Join-Path $DemoTree 'scripts/testing/DemoTestSettings.ps1')   # fake tenant settings (no real identifier in this harness)
$sub = $script:DemoTestSettingValues['AZURE_SUBSCRIPTION_ID']
$tenant = $script:DemoTestSettingValues['AZURE_TENANT_ID']
$rg = "rg-cs22demo-$EnvName-sdc"
$salt = 'abc123'
$acrName = "acrcs22demo$EnvName"
$acrLogin = "$acrName.azurecr.io"
$account = "aif-cs22demo-$EnvName-$salt"
$apimName = "apim-cs22demo-$EnvName-$salt"
$jobName = "job-ops-runner-$EnvName"
$opsDigestOld = 'sha256:' + ('b' * 64)
$opsDigestNew = 'sha256:' + ('a' * 64)

# ---- a clean process environment: only what the scenario sets reaches the hook (the operator machine may hold real azd values) -----------------------------------
foreach ($n in @(Get-ChildItem Env: | Where-Object { $_.Name -match '^(AZURE_|ENTRA_|DEMO_|APIM_|OPS_RUNNER|FOUNDRY_|ID_[A-Z]|SERVICE_|CLAMAV_|KILLSWITCH_|CAE_|NOTIFY_|LOG_ANALYTICS|AZD_)' } | ForEach-Object { $_.Name })) { Remove-Item "Env:$n" -ErrorAction SilentlyContinue }
$env:LOCALAPPDATA = Join-Path $SandboxDir 'localappdata'
Set-DemoTestSettings   # after the clean-up above: the fake tenant, subscription, domain and mailbox are the only tenant values the hook can see
New-Item -ItemType Directory -Force -Path $env:LOCALAPPDATA | Out-Null

# ---- the fake world ------------------------------------------------------------------------------------------------------------------------------------
$global:FX = @{
    scenario = $Scenario; sub = $sub; tenant = $tenant; rg = $rg; env = $EnvName; salt = $salt
    # names the fake functions use: kept IN the world, never as script variables (PowerShell variable lookup is dynamic and case-insensitive: a hook's `$ApimName` parameter shadows `$apimName`)
    nApim = $apimName; nAccount = $account; nAcr = $acrName; nLogin = $acrLogin; nOpsDigest = $opsDigestNew; tree = $DemoTree
    rgExists = ($Scenario -in 'reprovision', 'partial', 'orphan'); infraRgExists = $false
    acr = $(if ($Scenario -in 'reprovision', 'partial', 'orphan') { $acrName } else { '' }); clam = ($Scenario -eq 'reprovision')
    accounts = $(if ($Scenario -eq 'reprovision') { @($account) } elseif ($Scenario -eq 'orphan') { @("aif-cs22demo-$EnvName-zzz999") } else { @() })
    opsTags = [System.Collections.Generic.List[string]]::new()
    azd = [ordered]@{}; calls = [System.Collections.Generic.List[string]]::new(); unhandled = [System.Collections.Generic.List[string]]::new(); sleeps = 0
    apps = @{}; sps = @{}; deleted = @{}; arm = @{}; assignments = 0
    jobStartBodies = 0
    fault = $Fault; faultLeft = 3; faultHits = 0
}

function global:FxLog([string]$Line) { if ($global:FX.calls.Count -lt 400) { $global:FX.calls.Add($Line) } }
function global:FxUnhandled([string]$Line) { if ($global:FX.unhandled.Count -lt 200) { $global:FX.unhandled.Add($Line) } }
function global:FxId { return [guid]::NewGuid().ToString() }

function global:Start-Sleep {
    param([Parameter(Position = 0)][double]$Seconds = 0, [int]$Milliseconds = 0)
    $global:FX.sleeps++
    if ($global:FX.sleeps -gt 400) { throw 'HARNESS: the hook polled more than 400 times for something the fake Azure never provides (add a rule to Invoke-HookCase.ps1 or fix the hook loop).' }
}

function global:azd {
    $a = @($args)
    FxLog ('azd ' + ($a -join ' '))
    $global:LASTEXITCODE = 0
    if ($a.Count -ge 4 -and $a[0] -eq 'env' -and $a[1] -eq 'set') { $global:FX.azd[[string]$a[2]] = [string]$a[3]; return }
    if ($a.Count -ge 2 -and $a[0] -eq 'env' -and $a[1] -eq 'get-values') {
        foreach ($k in $global:FX.azd.Keys) { "$k=""$($global:FX.azd[$k])""" }
        return
    }
}

# ---- az -----------------------------------------------------------------------------------------------------------------------------------------------
function global:FxAzFail([int]$Code, [string]$Message) { $global:LASTEXITCODE = $Code; Write-Error -Message $Message -ErrorAction Continue }
function global:FxOpt([object[]]$A, [string]$Name) { $i = [array]::IndexOf(@($A), $Name); if ($i -ge 0 -and $i + 1 -lt @($A).Count) { return [string]@($A)[$i + 1] } return '' }

function global:az {
    # `& $c.exe @($c.prefix) @ArgList` passes the (empty) prefix ARRAY as an argument to a function (an external az would drop it): flatten one level
    $a = @($args | ForEach-Object { $_ })
    $global:LASTEXITCODE = 0
    $j = ($a -join ' ')
    FxLog ('az ' + $j)
    $w = $global:FX
    $k2 = if ($a.Count -ge 2) { "$($a[0]) $($a[1])" } else { [string]$a[0] }
    switch ($k2) {
        'account show' { return (@{ tenantId = $w.tenant; id = $w.sub; name = 'sandbox'; user = @{ type = 'user'; name = 'operator@example.com' } } | ConvertTo-Json -Compress) }
        'account set' { return }
        'account get-access-token' { return (@{ accessToken = 'fake-token-not-a-secret'; expires_on = ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + 3600) } | ConvertTo-Json -Compress) }
        'group exists' {
            $n = FxOpt $a '--name'
            if ($n -eq $w.rg) { return $(if ($w.rgExists) { 'true' } else { 'false' }) }
            if ($n -eq "$($w.rg)-cae") { return $(if ($w.infraRgExists) { 'true' } else { 'false' }) }
            return 'false'
        }
        'group list' { return '[]' }
        'group delete' { if ((FxOpt $a '--name') -eq $w.rg) { $w.rgExists = $false }; return }
        'resource list' {
            if ((FxOpt $a '--resource-group') -eq $w.rg -and $w.rgExists -and $w.scenario -eq 'reprovision') {
                return (@(@{ type = 'Microsoft.ContainerRegistry/registries'; name = $w.acr }, @{ type = 'Microsoft.CognitiveServices/accounts'; name = $w.nAccount }, @{ type = 'Microsoft.ApiManagement/service'; name = $w.nApim }) | ConvertTo-Json -Compress -AsArray)
            }
            return '[]'
        }
        'role assignment' { return '[]' }
        'keyvault list-deleted' { return '[]' }
        'monitor log-analytics' { return '[]' }
        'apim deletedservice' { return }
        'keyvault purge' { return }
        'deployment group' { return }
        'cognitiveservices account' {
            if ($a[2] -eq 'list') {
                if ((FxOpt $a '--resource-group') -eq $w.rg -and $w.rgExists) { return (@($w.accounts) | ConvertTo-Json -Compress -AsArray) }
                return (FxAzFail 3 "ERROR: (ResourceGroupNotFound) Resource group '$($w.rg)' could not be found.")
            }
            if ($a[2] -eq 'list-deleted') { return '[]' }
            if ($a[2] -eq 'purge') { return }
        }
        'deployment sub' {
            $w.rgExists = $true; $w.acr = $w.nAcr
            return (@{ properties = @{ outputs = @{ resourceGroupName = @{ value = $w.rg }; acrName = @{ value = $w.nAcr }; acrLoginServer = @{ value = $w.nLogin } } } } | ConvertTo-Json -Compress -Depth 6)
        }
        'acr show' {
            if ($w.acr -and (FxOpt $a '--name') -eq $w.acr -and $w.rgExists) { return $w.nLogin }
            return (FxAzFail 3 "ERROR: (ResourceNotFound) The Resource 'Microsoft.ContainerRegistry/registries/$(FxOpt $a '--name')' under resource group '$($w.rg)' was not found.")
        }
        'acr import' { $w.clam = $true; return }
        'acr build' {
            $img = FxOpt $a '--image'
            if ($img -match '^ops-runner:(.+)$') { $w.opsTags.Add($Matches[1]) }
            return
        }
        'acr repository' {
            if ($a[2] -eq 'show-tags') { return (@($w.opsTags) | ConvertTo-Json -Compress -AsArray) }
            if ($a[2] -eq 'show') {
                $img = FxOpt $a '--image'
                if ($img -match '^clamav/clamav[@:]') {
                    if ($w.clam) { $pin = Get-Content -Raw (Join-Path $w.tree 'infra/clamav-image.json') | ConvertFrom-Json; return [string]$pin.digest }
                    return (FxAzFail 3 'ERROR: manifest unknown')
                }
                if ($img -match '^ops-runner:(.+)$' -and $w.opsTags.Contains($Matches[1])) { return $w.nOpsDigest }
                return (FxAzFail 3 "ERROR: manifest unknown ($img)")
            }
        }
    }
    FxUnhandled "az $j"
    # an az answer nobody scripted is an EMPTY answer with exit code 0 (what `az ... --query '[]'` prints for nothing): the hook must cope
    return
}

# ---- REST: Graph, ARM, Log Analytics -------------------------------------------------------------------------------------------------------------------
function global:FxJson($Obj) { return ($Obj | ConvertTo-Json -Depth 30 -Compress) }

function global:FxGraphCreate([string]$Kind, $Body) {
    $w = $global:FX
    $o = @{}
    foreach ($k in $Body.Keys) { $o[$k] = $Body[$k] }
    $o.id = FxId
    if ($Kind -eq 'applications') { $o.appId = FxId; $w.apps[$o.id] = $o }
    else {
        $app = @($w.apps.Values | Where-Object { $_.appId -eq $o.appId }) | Select-Object -First 1
        $o.appRoles = $(if ($app -and $app.ContainsKey('appRoles')) { $app.appRoles } else { @() })
        $o.displayName = $(if ($app) { $app.displayName } else { 'sp' })
        $w.sps[$o.id] = $o
    }
    return $o
}

function global:FxRest {
    param([string]$Method, [string]$Uri, [string]$BodyText)
    $w = $global:FX
    $u = [uri]$Uri
    $path = [uri]::UnescapeDataString($u.AbsolutePath); $query = [uri]::UnescapeDataString($u.Query)
    $body = $null
    if ($BodyText) { try { $body = $BodyText | ConvertFrom-Json -AsHashtable -Depth 30 } catch { $body = $null } }
    FxLog "$Method $($u.Host)$path"
    $notFound = @{ code = 404; text = (FxJson @{ error = @{ code = 'ResourceNotFound'; message = "fake Azure: $Method $path not found" } }) }

    if ($u.Host -eq 'graph.microsoft.com') {
        $p = $path -replace '^/(v1\.0|beta)', ''
        if ($Method -eq 'GET' -and $p -eq '/me') { return @{ code = 200; text = (FxJson @{ id = '00000000-0000-0000-0000-0000000000aa'; userPrincipalName = 'operator@example.com'; displayName = 'Operator' }) } }
        if ($p -match '^/(applications|servicePrincipals)$') {
            $kind = $Matches[1]
            if ($Method -eq 'GET') {
                $store = if ($kind -eq 'applications') { $w.apps } else { $w.sps }
                $hits = @($store.Values)
                if ($query -match "displayName eq '([^']+)'") { $n = $Matches[1]; $hits = @($hits | Where-Object { $_.displayName -eq $n }) }
                elseif ($query -match "appId eq '([^']+)'") { $n = $Matches[1]; $hits = @($hits | Where-Object { $_.appId -eq $n }) }
                elseif ($query -match 'identifierUris/any') { $hits = @() }
                return @{ code = 200; text = (FxJson @{ value = @($hits) }) }
            }
            if ($Method -eq 'POST') { return @{ code = 201; text = (FxJson (FxGraphCreate $kind $body)) } }
        }
        if ($p -match '^/(applications|servicePrincipals)/([^/]+)$') {
            $kind = $Matches[1]; $id = $Matches[2]
            $store = if ($kind -eq 'applications') { $w.apps } else { $w.sps }
            if (-not $store.ContainsKey($id)) { return @{ code = 404; text = (FxJson @{ error = @{ code = 'Request_ResourceNotFound'; message = 'fake Graph: not found' } }) } }
            if ($Method -eq 'GET') { return @{ code = 200; text = (FxJson $store[$id]) } }
            if ($Method -eq 'PATCH') { foreach ($k in $body.Keys) { $store[$id][$k] = $body[$k] }; return @{ code = 204; text = '' } }
            if ($Method -eq 'DELETE') { $w.deleted[$id] = $store[$id]; $store.Remove($id); return @{ code = 204; text = '' } }
        }
        if ($p -match '^/directory/deletedItems/(microsoft\.graph\.[A-Za-z]+)$' -and $Method -eq 'GET') { return @{ code = 200; text = (FxJson @{ value = @() }) } }
        if ($p -match '^/directory/deletedItems/([^/]+)$') {
            $id = $Matches[1]
            if (-not $w.deleted.ContainsKey($id)) { return @{ code = 404; text = (FxJson @{ error = @{ code = 'Request_ResourceNotFound'; message = 'fake Graph: not in deletedItems' } }) } }
            if ($Method -eq 'GET') { return @{ code = 200; text = (FxJson @{ id = $id }) } }
            if ($Method -eq 'DELETE') { $w.deleted.Remove($id); return @{ code = 204; text = '' } }
        }
        if ($p -match '^/servicePrincipals/([^/]+)/appRoleAssignments$' -and $Method -eq 'GET') { return @{ code = 200; text = (FxJson @{ value = @() }) } }
        if ($p -match '^/servicePrincipals/([^/]+)/appRoleAssignedTo$' -and $Method -eq 'POST') { $w.assignments++; return @{ code = 201; text = (FxJson @{ id = (FxId) }) } }
        if ($p -match '/(owners|memberOf)') { return @{ code = 200; text = (FxJson @{ value = @() }) } }
        if ($p -match '^/(users|directory|domains|groups|directoryObjects)') { return @{ code = 200; text = (FxJson @{ value = @() }) } }
        FxUnhandled "$Method graph $p"
        return @{ code = 404; text = (FxJson @{ error = @{ code = 'Request_ResourceNotFound'; message = "fake Graph: $Method $p" } }) }
    }

    if ($u.Host -eq 'api.loganalytics.io') {
        $runId = if ($BodyText -match "contains '([0-9a-fA-F-]{36})'") { $Matches[1] } else { '' }
        $line = (FxJson @{ ops = 'result'; runId = $runId; modes = @('schema', 'sql-users', 'sql-ping'); status = 'ok'; exitCode = 0; counts = @{ 'schema.applied' = 12 } })
        return @{ code = 200; text = (FxJson @{ tables = @(@{ name = 'PrimaryResult'; columns = @(@{ name = 'L'; type = 'string' }); rows = @(, @($line)) }) }) }
    }

    if ($u.Host -eq 'management.azure.com') {
        $key = $path.TrimEnd('/')
        if ($key -match '/providers/Microsoft\.ApiManagement/deletedservices$' -and $Method -eq 'GET') { return @{ code = 200; text = (FxJson @{ value = @() }) } }
        # DEV-092: Microsoft.Consumption/budgets. A resource-group-scope budget is NOT removed with its group (the fake keeps it in the arm store until it is deleted by id): GET by id answers
        # 200 or 404, the list of a scope answers the budgets stored under it (an empty list for a scope that holds none)
        if ($key -match '/providers/Microsoft\.Consumption/budgets$' -and $Method -eq 'GET') {
            $kids = @($w.arm.Keys | Where-Object { $_.StartsWith("$key/", [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { $w.arm[$_] })
            return @{ code = 200; text = (FxJson @{ value = @($kids) }) }
        }
        if ($key -match '/providers/Microsoft\.Consumption/budgets/[^/]+$' -and $Method -eq 'GET') {
            if ($w.arm.ContainsKey($key)) { return @{ code = 200; text = (FxJson $w.arm[$key]) } }
            return $notFound
        }
        if ($key -match '^/subscriptions/[^/]+/resourceGroups/[^/]+$') {
            $name = $key.Split('/')[-1]
            if ($Method -eq 'GET') { if ($name -eq $w.rg -and $w.rgExists) { return @{ code = 200; text = (FxJson @{ name = $name; properties = @{ provisioningState = 'Succeeded' } }) } } return $notFound }
            if ($Method -eq 'DELETE') { if ($name -eq $w.rg) { $w.rgExists = $false }; return @{ code = 200; text = '{}' } }
        }
        if ($Method -eq 'POST' -and $key -match '/jobs/[^/]+/start$') {
            $w.jobStartBodies++
            return @{ code = 202; text = (FxJson @{ name = 'exec-1'; id = "$($key -replace '/start$', '')/executions/exec-1" }) }
        }
        if ($Method -eq 'GET' -and $key -match '/jobs/[^/]+/executions/') { return @{ code = 200; text = (FxJson @{ name = 'exec-1'; properties = @{ status = 'Succeeded'; startTime = '2026-11-23T10:00:00Z'; endTime = '2026-11-23T10:01:00Z' } }) } }
        if ($Method -eq 'PUT') {
            $o = @{ id = $key; name = $key.Split('/')[-1] }
            if ($body) { foreach ($k in $body.Keys) { $o[$k] = $body[$k] } }
            $w.arm[$key] = $o
            return @{ code = 200; text = (FxJson $o) }
        }
        if ($Method -eq 'PATCH') {
            if ($w.arm.ContainsKey($key) -and $body) {
                if ($key -match '/jobs/') { $w.arm[$key] = @{ id = $key; name = $key.Split('/')[-1]; properties = @{ template = $body.properties.template } } }
                else { foreach ($k in $body.Keys) { $w.arm[$key][$k] = $body[$k] } }
                return @{ code = 200; text = (FxJson $w.arm[$key]) }
            }
            return $notFound
        }
        if ($Method -eq 'DELETE') { $null = $w.arm.Remove($key); return @{ code = 200; text = '{}' } }
        if ($Method -eq 'GET') {
            if ($w.fault -in 'persistent', 'once' -and $key -match '/Microsoft\.ApiManagement/service/[^/]+/namedValues/tf-ks-' -and ($w.fault -eq 'persistent' -or $w.faultLeft -gt 0)) {
                $w.faultLeft--; $w.faultHits++
                return @{ code = 500; text = (FxJson @{ error = @{ code = 'ManagementApiRequestFailed'; message = 'Failed to connect to management endpoint. Developer SKU service which will have inherent downtime during underneath platform upgrades' } }) }
            }
            if ($w.arm.ContainsKey($key)) { return @{ code = 200; text = (FxJson $w.arm[$key]) } }
            $children = @($w.arm.Keys | Where-Object { $_.StartsWith("$key/", [StringComparison]::OrdinalIgnoreCase) -and $_.Substring($key.Length + 1) -notmatch '/' })
            if ($children.Count -gt 0) { return @{ code = 200; text = (FxJson @{ value = @($children | ForEach-Object { $w.arm[$_] }) }) } }
            if ($key -match '/raiBlocklistItems$') { return @{ code = 200; text = (FxJson @{ value = @() }) } }
            if ($w.scenario -eq 'reprovision') {
                if ($key -match '/raiBlocklists/[^/]+$' -or $key -match '/Microsoft\.ApiManagement/service/[^/]+/namedValues/tf-ks-' -or $key -match '/Microsoft\.ApiManagement/service/[^/]+$') {
                    return @{ code = 200; text = (FxJson @{ name = $key.Split('/')[-1]; properties = @{ displayName = $key.Split('/')[-1]; value = 'running' } }) }
                }
                if ($key -match '/Microsoft\.ApiManagement/service$') { return @{ code = 200; text = (FxJson @{ value = @(@{ name = $w.nApim }) }) } }
                if ($key -match '/apis/[^/]+/policies/policy$') { return @{ code = 200; text = '<policies><inbound><validate-azure-ad-token /></inbound></policies>' } }
                # DEV-113: the tools of an MCP server = the build output (tool-catalogue.json of the linked src/), unless the `mcptools` fault applies
                if ($key -match '/Microsoft\.ApiManagement/service/[^/]+/apis/([^/]+)/tools$') {
                    $server = $Matches[1]
                    $cat = Get-Content -Raw (Join-Path $w.tree 'src/agents/build/out/tool-catalogue.json') | ConvertFrom-Json
                    $names = @(@($cat.servers | Where-Object { $_.server -eq $server }) | ForEach-Object { @($_.tools) } | ForEach-Object { [string]$_.name })
                    if ($w.fault -eq 'mcptools') {
                        $names = @(if ($server -eq 'mcp-tf-extraction') { @($names | Where-Object { $_ -in 'get_presentation_documents', 'get_layout_result' }) } elseif ($server -eq 'mcp-tf-sharia') { @('legacy_tool') })
                    }
                    # DEV-114: entities as the RP returns them (displayName = MCP tool name, operationId = <server>-rest/<tool>); mcpdup = the earlier-revision state, every tool except
                    # extraction's two old ones ALSO carried by a generated-ID entity (the server PUT) next to its named twin (the former tools loop)
                    $opOf = { param($n) $key -replace '/apis/[^/]+/tools$', "/apis/$server-rest/operations/$n" }
                    $ents = @($names | ForEach-Object { @{ name = $_; properties = @{ displayName = $_; operationId = (& $opOf $_) } } })
                    if ($w.fault -eq 'mcpdup') { $g = 0; $ents += @($names | Where-Object { $_ -notin 'get_presentation_documents', 'get_layout_result' } | ForEach-Object { $g++; @{ name = ('6b06a0fc463461109c573e{0:x2}' -f $g); properties = @{ displayName = $_; operationId = (& $opOf $_) } } }) }
                    return @{ code = 200; text = (FxJson @{ value = @($ents) }) }
                }
            }
        }
        FxUnhandled "$Method arm $key"
        return $notFound
    }
    FxUnhandled "$Method $Uri"
    return @{ code = 404; text = '{}' }
}

function global:Invoke-WebRequest {
    param($Uri, $Method = 'GET', $Headers, $TimeoutSec, [switch]$SkipHttpErrorCheck, [switch]$SkipHeaderValidation, $Body, $ContentType, [switch]$UseBasicParsing)
    $host1 = ([uri]$Uri).Host
    if ($host1 -notmatch '^(graph\.microsoft\.com|management\.azure\.com|api\.loganalytics\.io)$') {
        # the Function app health route and other service URLs of the estate (postdeploy)
        FxLog "$Method $Uri"
        return [pscustomobject]@{ StatusCode = 200; Content = '{"status":"ok"}'; Headers = @{} }
    }
    $r = FxRest -Method ([string]$Method) -Uri ([string]$Uri) -BodyText $(if ($null -ne $Body) { [string]$Body } else { '' })
    FxLog ("   -> {0} {1}" -f $r.code, $(if ($r.text.Length -gt 110) { $r.text.Substring(0, 110) } else { $r.text }))
    return [pscustomobject]@{ StatusCode = [int]$r.code; Content = [string]$r.text; Headers = @{} }
}

# ---- the scenario's environment (what azd puts into the hook process) -----------------------------------------------------------------------------------
function Set-FxEnv([string]$Name, [string]$Value) { Set-Item -Path "Env:$Name" -Value $Value; $global:FX.azd[$Name] = $Value }
Set-FxEnv 'AZURE_ENV_NAME' $EnvName
Set-FxEnv 'NOTIFY_EMAIL' 'ops@example.com'
$idServices = @('workbench', 'approval-service', 'docs-service', 'mcp-adapters', 'sim-trade-finance', 'sim-core-banking', 'sim-screening', 'sim-payment-hub', 'workflow', 'apim', 'ops-runner')
$agents = @('extraction', 'examination', 'sharia', 'screening', 'release', 'supervisor')
if ($Scenario -eq 'reprovision') {
    Set-FxEnv 'FOUNDRY_NAME_SALT' $salt
    Set-FxEnv 'AZURE_RESOURCE_GROUP' $rg
    Set-FxEnv 'AZURE_CONTAINER_REGISTRY_NAME' $acrName
    Set-FxEnv 'AZURE_CONTAINER_REGISTRY_ENDPOINT' $acrLogin
    Set-FxEnv 'OPS_RUNNER_JOB_NAME' $jobName
    Set-FxEnv 'OPS_RUNNER_EXISTS' 'true'
    Set-FxEnv 'APIM_NAME' $apimName
    Set-FxEnv 'APIM_POLICY_MODE' 'generated'
    Set-FxEnv 'APIM_KILLSWITCH_READY' 'true'
    Set-FxEnv 'KILLSWITCH_WRITER_ROLE_ID' '11111111-2222-3333-4444-555555555555'
    Set-FxEnv 'FOUNDRY_ACCOUNT_NAME' $account
    Set-FxEnv 'LOG_ANALYTICS_WORKSPACE_ID' '22222222-3333-4444-5555-666666666666'
    Set-FxEnv 'SERVICE_WORKFLOW_URI' 'https://func-workflow.example.test'
    Set-FxEnv 'SERVICE_WORKBENCH_URI' 'https://workbench.example.test'
    Set-FxEnv 'CAE_INFRASTRUCTURE_RG' "$rg-cae"
    Set-FxEnv 'CLAMAV_IMAGE_DIGEST' ((Get-Content -Raw (Join-Path $DemoTree 'infra/clamav-image.json') | ConvertFrom-Json).digest)
    Set-FxEnv 'DEMO_AGENTS' 'extraction'
    Set-FxEnv 'APIM_MCP_ENDPOINTS' (FxJson @{ 'mcp-tf-extraction' = 'https://apim.example.test/mcp-tf-extraction' })
    $projects = [ordered]@{}; foreach ($ag in $agents) { $projects[$ag] = @{ name = "proj-tf-$ag"; principalId = (FxId) } }
    Set-FxEnv 'FOUNDRY_PROJECTS' (FxJson $projects)
    foreach ($s in $idServices) { $key = 'ID_' + $s.ToUpperInvariant().Replace('-', '_'); Set-FxEnv "${key}_CLIENT_ID" (FxId); Set-FxEnv "${key}_PRINCIPAL_ID" (FxId) }
    # the ops-runner job (an older image, so the hook patches it), as `azd provision` left it
    $jobKey = "/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.App/jobs/$jobName"
    $global:FX.arm[$jobKey] = @{ id = $jobKey; name = $jobName; properties = @{ template = @{ containers = @(@{ name = 'ops-runner'; image = "$acrLogin/ops-runner@$opsDigestOld"; resources = @{ cpu = 1.0; memory = '2Gi' }
                        env = @(@{ name = 'AZURE_CLIENT_ID'; value = (FxId) }, @{ name = 'TF_SQL_SERVER'; value = 'sql-x.database.windows.net' }) }) } } }
    # DEV-092: the resource-group budget of the earlier provision (it outlives the group delete, so predown records its id and postdown deletes it by id)
    $budgetKey = "/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.Consumption/budgets/budget-cs22demo-$EnvName"
    $global:FX.arm[$budgetKey] = @{ id = $budgetKey; name = "budget-cs22demo-$EnvName"; properties = @{ amount = 300; category = 'Cost' } }
    # the apps of the earlier provision, created through the REAL Initialize-DemoEntraApps against the fake Graph (so the manifest and the app roles are the real ones)
    & {
        . (Join-Path $hooksDir 'lib/HookCommon.ps1')
        $null = Initialize-DemoEntraApps -Environment $EnvName 6>$null 3>$null
    }
    $global:FX.calls.Clear(); $global:FX.unhandled.Clear(); $global:FX.assignments = 0
}

# ---- run the hook / library -------------------------------------------------------------------------------------------------------------------------------
$result = [ordered]@{ hook = $Hook; scenario = $Scenario; completed = $false; error = $null; azdSets = $null; calls = @(); unhandled = @(); sleeps = 0; extra = [ordered]@{} }
try {
    if ($Hook -eq 'AcrClamAv') {
        . (Join-Path $hooksDir 'lib/HookCommon.ps1')
        . (Join-Path $hooksDir 'acr/AcrClamAv.ps1')
        $pin = Get-DemoClamAvPin
        $r = Initialize-DemoClamAvRegistry -Environment $EnvName -ResourceGroup $rg -Location 'swedencentral' -SubscriptionId $sub
        $check = Assert-DemoClamAvPinned -AcrName $r.acrName -Pin $pin
        $dg = Get-DemoAcrDigest -AcrName $r.acrName -Image "$($pin.repository)@$($pin.digest)"
        $result.extra = [ordered]@{ acrName = $r.acrName; registryAction = $r.registryAction; imageAction = $r.imageAction; digest = $r.digest; checkDigest = $check.digest; readDigest = $dg }
    }
    else {
        $script = Join-Path $hooksDir "$Hook.ps1"
        $null = & $script *>&1
    }
    $result.completed = $true
}
catch {
    $ir = $_.InvocationInfo
    $result.error = [ordered]@{ message = [string]$_.Exception.Message; fqid = [string]$_.FullyQualifiedErrorId; type = [string]$_.Exception.GetType().FullName
        line = $(if ($_.ScriptStackTrace) { (([string]$_.ScriptStackTrace -split "`r?`n")[0]).Trim() } else { '' }) }
}
$result.azdSets = $global:FX.azd
$result.calls = @($global:FX.calls)
$result.unhandled = @($global:FX.unhandled)
$result.sleeps = $global:FX.sleeps
$result.extra.rgExistsAfter = $global:FX.rgExists
$result.extra.acrAfter = $global:FX.acr
$result.extra.clamAfter = $global:FX.clam
$result.extra.assignments = $global:FX.assignments
$result.extra.jobStarts = $global:FX.jobStartBodies
$result.extra.faultHits = $global:FX.faultHits
$result.extra.budgetStillThere = [bool]@($global:FX.arm.Keys | Where-Object { $_ -match '/Microsoft\.Consumption/budgets/' }).Count
$snapFile = Join-Path $DemoTree ".azure/$EnvName/teardown-snapshot.json"
$result.extra.snapshotBudgetIds = $(if (Test-Path $snapFile) { @((Get-Content $snapFile -Raw | ConvertFrom-Json).budgetIds) } else { @() })
Set-Content -Path $ResultPath -Value ($result | ConvertTo-Json -Depth 8) -Encoding utf8
exit 0
