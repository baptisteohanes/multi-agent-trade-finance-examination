#requires -Version 7.0
<#
.SYNOPSIS
    Environment, what-if, provision, live cost guardrails and deploy steps of the walking skeleton (Gate GS check 1 and the deploy half of checks 3 and 4). Dot-source after SkeletonCommon.ps1.
.DESCRIPTION
    * Initialize-SkelEnv      azd environment with the skeleton parameters (subscription, swedencentral, NOTIFY_EMAIL, DEMO_AGENTS=extraction, persona users off, demoWarm true for a fresh estate (-Warm; GS-05 then needs no second provision)).
    * Invoke-SkelWhatIf       `az deployment sub what-if` of the REAL IaC with the azd environment values (the same parameter file azd uses), reduced to resource type, change type and property PATHS
                              (never values); classified against the known-noise list `Demo/infra/what-if-known-noise.md` (rule table below, one rule per row ID). Pass rule: every change
                              matches a rule; anything else, and every Create or Delete, is "unexplained".
    * Test-WhatIfGuardrails   cost guardrails K1, K2, K4 and the closed public network read from the what-if payload; Test-SkelLiveGuardrails reads the same facts from the live estate.
    * Invoke-SkelProvision    `azd provision` (hooks included: preprovision, postprovision), timed and logged.
    * Test-SkelWorkflowPackage / Invoke-SkelDeploy   proves that `azd package workflow` carries tfdemo_common/auth.py (plan note of the implementation), deploys the three skeleton-slice services, falls back to
                              `build_package.py` + `Publish-WorkflowPackage.ps1` (config-zip, never `az functionapp deploy`).
    Every step that changes Azure is called by Run-Skeleton.ps1 only after Confirm-SkelAction.
#>
Set-StrictMode -Version Latest

$script:SkeletonServices = @('workflow', 'docs-service', 'mcp-adapters')   # deployed by `azd deploy`; the other six apps keep the azd placeholder image
$script:RequiredPackageEntries = @('function_app.py', 'host.json', 'requirements.txt', 'tfdemo_common/auth.py', 'tf_workflow/api/routes.py', 'runtime/schemas/registry.json')

# ---------------------------------------------------------------------------------------------------------------
# azd environment
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelEnvValues {
    <# The skeleton values of the azd environment. DEV-084: -Warm sets DEMO_WARM=true (a fresh estate is provisioned warm from the start, so GS-05 needs no second provision); the default stays false. #>
    param([Parameter(Mandatory)][string]$NotifyEmail, [switch]$Warm)
    $cap = Get-SkelModelCapacity   # 500 general + 250 exam by default (project decision, raised for general in an earlier revision, unchanged through DEV-094 and DEV-095); an operator override (MODEL_CAPACITY_* in the process environment) is honoured
    return [ordered]@{
        NOTIFY_EMAIL = $NotifyEmail; DEMO_AGENTS = 'extraction'; DEMO_CREATE_USERS = 'false'; DEMO_WARM = $(if ($Warm) { 'true' } else { 'false' }); DEMO_SEED_ON_DEPLOY = 'false'
        MODEL_CAPACITY_GENERAL = [string]$cap.General; MODEL_CAPACITY_EXAM = [string]$cap.Exam   # written on every run, so an environment that still holds 250 (or 50) is reconciled with the Bicep default
    }
}

function Get-SkelRequiredAzdValues {
    <# Values `azd provision --no-prompt` cannot do without. Written to the environment EVERY time (DEV-009): an environment folder that already exists (created for a manifest, for example) is
       listed and selected by azd but holds none of them. #>
    param([Parameter(Mandatory)][string]$Environment)
    return [ordered]@{ AZURE_ENV_NAME = $Environment; AZURE_SUBSCRIPTION_ID = $script:DemoConst.SubscriptionId; AZURE_LOCATION = $script:DemoConst.Location }
}

function Get-SkelStaleExistsFlags {
    <# Pure. The `*_EXISTS` flags of an azd environment that say "this resource exists" while the resource group does NOT (a torn-down estate keeps the values of its last run): `OPS_RUNNER_EXISTS` and every
       `SERVICE_<NAME>_RESOURCE_EXISTS` whose value is true. The first provision of a fresh estate would otherwise try to read a job or an app that is not there. `Lines` = `azd env get-values` output. #>
    param([string[]]$Lines, [Parameter(Mandatory)][bool]$ResourceGroupExists)
    if ($ResourceGroupExists) { return @() }
    $keys = foreach ($l in @($Lines)) { if ([string]$l -match '^(OPS_RUNNER_EXISTS|SERVICE_[A-Z0-9_]+_RESOURCE_EXISTS)\s*=\s*"?true"?\s*$') { $Matches[1] } }
    return @($keys | Sort-Object -Unique)
}

function Reset-SkelExistsFlags {
    <# Sets the stale `*_EXISTS` flags (Get-SkelStaleExistsFlags) to false in the azd environment. Returns the names that were reset. Local files only (azd env). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][bool]$ResourceGroupExists)
    $lines = & azd env get-values -e $Environment 2>$null
    $reset = @(Get-SkelStaleExistsFlags -Lines @($lines) -ResourceGroupExists $ResourceGroupExists)
    foreach ($k in $reset) { Set-AzdEnvValue -Name $k -Value 'false' -Environment $Environment }
    if ($reset.Count -gt 0) { Write-Step "Resource group does not exist: reset $($reset -join ', ') to false (a fresh estate has no job or app to read)." }
    return $reset
}

function Initialize-SkelEnv {
    <# Creates or selects the azd environment and writes the required and the skeleton values (always, also into an environment that already existed). Local files only (no Azure call): the caller that knows
       whether the resource group exists passes -ResourceGroupExists, and the stale `*_EXISTS` flags are then reset when it does not (a fresh estate must not read a job or an app that is not there). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$NotifyEmail, [Nullable[bool]]$ResourceGroupExists = $null, [switch]$Warm)
    $null = Assert-EnvironmentName $Environment
    if ($NotifyEmail -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') { throw "NotifyEmail '$NotifyEmail' is not an e-mail address." }
    $list = & azd env list --output json 2>$null
    $known = @()
    if ($LASTEXITCODE -eq 0 -and $list) { try { $known = @(($list -join "`n") | ConvertFrom-Json | ForEach-Object { [string]$_.Name }) } catch { $known = @() } }
    if ($known -contains $Environment) {
        & azd env select $Environment
        if ($LASTEXITCODE -ne 0) { throw "azd env select $Environment failed." }
        Write-Step "azd environment '$Environment' exists and is selected."
    }
    else {
        & azd env new $Environment --subscription $script:DemoConst.SubscriptionId --location $script:DemoConst.Location --no-prompt
        if ($LASTEXITCODE -ne 0) { throw "azd env new $Environment failed." }
        Write-Step "azd environment '$Environment' created for subscription $($script:DemoConst.SubscriptionId) in $($script:DemoConst.Location)."
    }
    foreach ($kv in (Get-SkelRequiredAzdValues -Environment $Environment).GetEnumerator()) { Set-AzdEnvValue -Name $kv.Key -Value ([string]$kv.Value) -Environment $Environment }
    foreach ($kv in (Get-SkelEnvValues -NotifyEmail $NotifyEmail -Warm:$Warm).GetEnumerator()) { Set-AzdEnvValue -Name $kv.Key -Value ([string]$kv.Value) -Environment $Environment }
    if ($null -ne $ResourceGroupExists) { $null = Reset-SkelExistsFlags -Environment $Environment -ResourceGroupExists ([bool]$ResourceGroupExists) }
    return (Get-SkelEnvValues -NotifyEmail $NotifyEmail -Warm:$Warm)
}

# ---------------------------------------------------------------------------------------------------------------
# What-if and the known-noise rule table
# ---------------------------------------------------------------------------------------------------------------
function Get-ResourceTypeFromId {
    <# `/.../providers/Microsoft.ApiManagement/service/x/apis/y/policies/policy` -> `microsoft.apimanagement/service/apis/policies` (lower case). The LAST /providers/ segment wins (extension resources). #>
    param([Parameter(Mandatory)][string]$ResourceId)
    # An unevaluated ID expression (what-if "Unsupported": `[extensionResourceId('<scope>', 'Microsoft.Authorization/roleAssignments', guid(..., '.../roleDefinitions/<id>'))]`): the type is the first
    # quoted `Microsoft.*/...` literal. Reading the LAST /providers/ segment mislabelled every role assignment as `microsoft.authorization/roledefinitions` (GS3 report).
    if ($ResourceId.StartsWith('[')) {
        $m = [regex]::Match($ResourceId, "'(Microsoft\.[A-Za-z0-9.]+(?:/[A-Za-z0-9]+)+)'")
        if ($m.Success) { return $m.Groups[1].Value.ToLowerInvariant() }
    }
    $i = $ResourceId.LastIndexOf('/providers/', [StringComparison]::OrdinalIgnoreCase)
    if ($i -lt 0) { $parts = @($ResourceId.Trim('/').Split('/')); return ('microsoft.resources/' + ($parts[-2])).ToLowerInvariant() }
    $parts = @($ResourceId.Substring($i + 11).Split('/'))
    $types = for ($k = 1; $k -lt $parts.Count; $k += 2) { $parts[$k] }
    return (($parts[0] + '/' + ($types -join '/')).ToLowerInvariant())
}

function Get-WhatIfDeltaPaths {
    <# Leaf property paths of a what-if `delta` (paths only: never before/after values). #>
    param($Delta, [string]$Prefix = '')
    $out = [System.Collections.Generic.List[string]]::new()
    foreach ($d in @($Delta)) {
        if ($null -eq $d) { continue }
        $p = [string](Get-Prop $d 'path' '')
        $full = if ($Prefix -and $p) { if ($p -match '^\d+$') { "$Prefix[$p]" } else { "$Prefix.$p" } } elseif ($p) { $p } else { $Prefix }
        $kids = @(@(Get-Prop $d 'children' @()) | Where-Object { $null -ne $_ })
        if ($kids.Count -gt 0) { foreach ($x in (Get-WhatIfDeltaPaths -Delta $kids -Prefix $full)) { $out.Add($x) } } else { $out.Add($full) }
    }
    return @($out)
}

function Get-WhatIfNoiseRules {
    <# One rule per row of Demo/infra/what-if-known-noise.md (ID = the row ID). type = regex on the lower-case resource type; path = regex on the property path (case-insensitive).
       `confirm` is the "Confirm by" column: the deployer eyeballs it for every matched row (the harness cannot compare values it deliberately never stores). #>
    return @(
        @{ id = 'N01'; type = '^microsoft\.consumption/budgets$'; path = '^properties\.timePeriod\.startDate$'; confirm = 'value is the first day of the current month' }
        @{ id = 'N02'; type = '.*'; path = '^tags(\.|$)'; confirm = 'tag names match the policy assignment' }
        @{ id = 'N03'; type = '^microsoft\.insights/diagnosticsettings$'; path = '.*'; confirm = 'diag-to-log plus the policy setting exist' }
        @{ id = 'N04'; type = '^microsoft\.app/(containerapps|jobs)$'; path = '^properties\.(template\.(revisionSuffix|containers\[\d+\]\.probes.*)|latestRevisionName|latestReadyRevisionName|outboundIpAddresses|customDomainVerificationId|eventStreamEndpoint|configuration\.activeRevisionsMode)'; confirm = 'image digest equals the running revision' }
        @{ id = 'N05'; type = '^microsoft\.app/containerapps/authconfigs$'; path = '^properties\.(login|httpSettings|platform|identityProviders\.azureActiveDirectory\.login)'; confirm = 'allowedApplications and allowedAudiences unchanged' }
        @{ id = 'N06'; type = '^microsoft\.app/managedenvironments$'; path = '^properties\.(peerTrafficConfiguration|appLogsConfiguration|workloadProfiles|staticIp|defaultDomain|infrastructureResourceGroup)'; confirm = 'infrastructure group name unchanged' }
        @{ id = 'N07'; type = '^microsoft\.web/(sites|serverfarms)(/config|/basicpublishingcredentialspolicies)?$'; path = '^properties(\.(siteConfig|functionAppConfig\.deployment\.storage|functionAppScaleLimit|minimumElasticInstanceCount|ftpsState|http20Enabled|login|httpSettings).*)?$'; confirm = 'the app-setting names and values listed are the same' }
        @{ id = 'N08'; type = '^microsoft\.cognitiveservices/accounts/deployments$'; path = '^properties\.(currentCapacity|capabilities|rateLimits|raiPolicyName|versionUpgradeOption)'; confirm = 'sku.capacity and model version unchanged' }
        @{ id = 'N09'; type = '^microsoft\.cognitiveservices/accounts/(raipolicies|raiblocklists)$'; path = '^properties\.(contentFilters|mode|type|description)'; confirm = 'filter set equals modules/ai/guardrails/*.json; blocklist items are written by postprovision (not in the template, never in the what-if): the log line "blocklist bl-tipping-off: 38 items verified"' }
        @{ id = 'N10'; type = '^microsoft\.cognitiveservices/accounts(/projects)?$'; path = '^(properties\.(endpoints|internalId|dateCreated|networkAcls)|identity\.principalId)'; confirm = 'project principal IDs unchanged' }
        @{ id = 'N11'; type = '^microsoft\.storage/storageaccounts(/blobservices(/containers)?)?$'; path = '^properties\.(.*immutab.*|allowProtectedAppendWrites.*|hasImmutabilityPolicy|hasLegalHold|state)'; confirm = 'policy still Unlocked, same retention days' }
        @{ id = 'N12'; type = '^microsoft\.sql/servers(/databases)?$'; path = '^properties\.(currentSku|maxLogSizeBytes|requestedBackupStorageRedundancy|currentBackupStorageRedundancy|pausedDate|resumedDate|administrators\.sid)'; confirm = 'minCapacity, autoPauseDelay, maxSizeBytes unchanged' }
        @{ id = 'N13'; type = '^microsoft\.keyvault/vaults/keys$'; path = '^properties\.(attributes\.(created|updated)|keyUri.*|rotationPolicy)'; confirm = 'key version count unchanged' }
        @{ id = 'N14'; type = '^microsoft\.network/'; path = '(serviceAssociationLinks|ipConfigurations|privateEndpoints|customDnsConfigs|networkInterfaces|recordSets|virtualNetworkLinkState|resourceGuid|etag)'; confirm = 'address prefixes and delegations unchanged' }
        @{ id = 'N15'; type = '^microsoft\.(operationalinsights/workspaces|insights/components)$'; path = '^properties\.(workspaceCapping\.(dataIngestionStatus|quotaNextResetTime)|features\.legacy|connectionString|instrumentationKey)'; confirm = 'dailyQuotaGb = 1' }
        @{ id = 'N16'; type = '^microsoft\.communication/'; path = '(dataLocation|verificationStates|fromSenderDomain|mailFromSenderDomain)'; confirm = 'linked domain unchanged' }
        @{ id = 'N17'; type = '^microsoft\.authorization/roleassignments$'; path = '^properties\.(principalType|condition|conditionVersion|delegatedManagedIdentityResourceId)'; confirm = 'same principal, role and scope' }
        @{ id = 'N18'; type = '^microsoft\.durabletask/schedulers$'; path = '^(properties\.(endpoint|ipAllowlist)|properties\.sku\.(capacity|redundancyState)|sku\.redundancyState)'; confirm = 'SKU Consumption, sku.capacity 0 (K2 checks the SKU name)' }   # DEV-076: properties.sku.capacity is an RP echo (live {Consumption, capacity 0, redundancyState None}); the template sends only the name
        # W rows of the earlier-run/3 second what-if (Demo/infra/what-if-known-noise.md). ROWS ALREADY FIXED in the template (W04, W06, W20, W22, W23, the computed host names of W03/W09/W25) have no rule: if they come back they are real.
        # `idMatch` (optional) narrows a rule to resource IDs. The env-variable rule of W03/W09 cannot tell WHICH variable changed (a path holds an index, not a name): `confirm` asks the deployer to compare the runtime-valued ones.
        @{ id = 'W01'; type = '^microsoft\.authorization/roleassignments$'; path = '.*'; confirm = 'role assignment names are a guid over a runtime principal ID, so what-if cannot evaluate them (Unsupported, no path): same principal, role and scope in the live listing (GS-06 role listings)' }
        @{ id = 'W02'; type = '^microsoft\.managedidentity/userassignedidentities$'; path = '^properties$'; confirm = 'ID_*_CLIENT_ID / ID_*_PRINCIPAL_ID in the azd environment equal the live values' }
        @{ id = 'W03'; type = '^microsoft\.app/(containerapps|jobs)$'; path = '^properties\.template\.containers\[\d+\]\.env\[\d+\]\.value$'; confirm = 'runtime-valued variables only (AZURE_CLIENT_ID, TF_URL_*, APPLICATIONINSIGHTS_CONNECTION_STRING, TF_FOUNDRY_ENDPOINT): compare with ID_*_CLIENT_ID, SERVICE_*_URI in the azd environment' }
        @{ id = 'W05'; type = '^microsoft\.app/containerapps$'; path = '^properties\.configuration\.ingress\.traffic$'; confirm = 'one active revision per app' }
        @{ id = 'W07'; type = '^microsoft\.app/containerapps/authconfigs$'; path = '^properties\.identityProviders\.azureActiveDirectory\.isAutoProvisioned$'; confirm = 'allowedAudiences unchanged' }
        @{ id = 'W10'; type = '^microsoft\.app/managedenvironments$'; path = '^properties\.peerAuthentication$'; confirm = 'peerAuthentication.mtls.enabled false live' }
        @{ id = 'W11'; type = '^microsoft\.cognitiveservices/accounts$'; path = '^properties\.(associatedProjects|defaultProject|restore)$'; confirm = '6 projects listed live' }
        @{ id = 'W12'; type = '^microsoft\.cognitiveservices/accounts/projects$'; path = '^(kind|properties\.isDefault)$'; confirm = 'project principal IDs unchanged (FOUNDRY_PROJECTS)' }
        @{ id = 'W13'; type = '^microsoft\.cognitiveservices/accounts/raiblocklists$'; path = '^properties\.acsVersion$'; confirm = 'blocklist item count 38 (postprovision log)' }
        @{ id = 'W14'; type = '^microsoft\.consumption/budgets$'; path = '^properties\.timePeriod\.endDate$'; confirm = 'amount 300 unchanged (live K4)' }
        @{ id = 'W15'; type = '^microsoft\.containerregistry/registries$'; path = '^properties\.(encryption|roleAssignmentMode|networkRuleBypassAllowedForTasks)$'; confirm = 'sku Basic, adminUserEnabled false live' }
        @{ id = 'W16'; type = '^microsoft\.insights/components$'; path = '^properties\.(Flow_Type|Request_Source)$'; confirm = 'WorkspaceResourceId unchanged' }
        @{ id = 'W17'; type = '^microsoft\.keyvault/vaults$'; path = '^properties\.createMode$'; confirm = 'enablePurgeProtection, publicNetworkAccess unchanged (live)' }
        @{ id = 'W18'; type = '^microsoft\.sql/servers$'; path = '^properties\.(isIPv6Enabled|version)$'; confirm = 'publicNetworkAccess Disabled live' }
        @{ id = 'W19'; type = '^microsoft\.sql/servers/databases$'; path = '^properties\.(createMode|elasticPoolId|highAvailabilityReplicaCount)$'; confirm = 'live K1 rows: minCapacity 0.5, sku.capacity 2, autoPauseDelay 60' }
        @{ id = 'W21'; type = '^microsoft\.storage/storageaccounts/blobservices$'; path = '^properties$'; confirm = 'container count 8 live' }
        @{ id = 'W24'; type = '^microsoft\.network/privateendpoints/privatednszonegroups$'; path = '^properties\.privateDnsZoneConfigs\[\d+\]\.(id|etag|type|properties\.provisioningState)$'; confirm = 'privateDnsZoneId of each config unchanged; GS-08 net-check' }
        @{ id = 'W25'; type = '^microsoft\.web/sites$'; path = '^properties\.(clientAffinityPartitioningEnabled|hostNameSslStates|hostingEnvironmentProfile|hyperV)'; confirm = 'app setting names unchanged' }
        @{ id = 'W26'; type = '^microsoft\.apimanagement/service/apis$'; path = '^properties\.(isAgent|mcpTools|description)$'; confirm = '21 tools in total, operation names = tool names (GS-02)' }
        @{ id = 'W27'; type = '^microsoft\.apimanagement/service/apis$'; idMatch = '/apis/mcp-tf-[a-z-]+-rest$'; path = '^properties\.serviceUrl$'; confirm = 'live serviceUrl = SERVICE_MCP_ADAPTERS_URI + /<server>' }
        @{ id = 'W28'; type = '^microsoft\.apimanagement/service/namedvalues$'; idMatch = '/namedValues/(tf-agent-oid-[a-z]+|tf-apim-client-id)$'; path = '^properties\.value$'; confirm = 'values equal FOUNDRY_PROJECTS.<agent>.principalId and ID_APIM_CLIENT_ID (never print other named values)' }
        @{ id = 'A01'; type = '^microsoft\.apimanagement/service$'; path = '(customProperties|apiVersionConstraint|developerPortalStatus|legacyPortalStatus|natGatewayState|platformVersion|releaseChannel|hostnameConfigurations|publicIPAddresses|userAssignedIdentities)'; confirm = 'sku Developer/1, virtualNetworkType None' }
        @{ id = 'A02'; type = '^microsoft\.apimanagement/service/apis$'; path = '^properties\.(format|value)$'; confirm = 'same 21 operation names after the idempotent re-import' }
        @{ id = 'A03'; type = '^microsoft\.apimanagement/service/apis$'; path = '^properties\.(apiRevision|isCurrent|apiType|type|subscriptionKeyParameterNames|mcpProperties|mcpTools)'; confirm = 'serviceUrl = <SERVICE_MCP_ADAPTERS_URI>/<server>' }
        @{ id = 'A05'; type = '^microsoft\.apimanagement/service/apis/tools$'; path = '^properties\.operationId$'; confirm = '21 tools in total' }
        @{ id = 'A06'; type = '^microsoft\.apimanagement/service/apis/policies$'; path = '^properties\.(value|format)$'; confirm = 'normalised policy equals Demo/src/agents/build/out/policies' }
        @{ id = 'A07'; type = '^microsoft\.apimanagement/service/namedvalues$'; path = '^properties\.(secret|keyVault)'; confirm = 'values equal the inputs' }
        @{ id = 'A08'; type = '^microsoft\.apimanagement/service/(loggers|diagnostics)$'; path = '(credentials|resourceId|httpCorrelationProtocol|operationNameFormat|metrics|logClientIp)'; confirm = 'ApiManagementGatewayLogs receives rows' }
    )
}

function Get-WhatIfNeverNoise {
    <# Paths that are never noise whatever the rule table says (the "Not noise" table of the known-noise list: cost, network, identity, image). #>
    return '(?i)(publicNetworkAccess|minCapacity|maxCapacity|autoPauseDelay|\.amount$|dailyQuotaGb|retentionInDays|\.image$|allowedApplications|allowedAudiences|roleDefinitionId|^sku\.(name|capacity|tier)$)'
}

function Get-WhatIfValueCheckHint {
    <# Pure. A never-noise path that the known-noise list describes as a VALUE check. The second what-if compares W08 / W09 / W19 against the live estate (Resolve-WhatIfValueRows, DEV-058); a row that stays unexplained after that
       (or any what-if without a live estate) says what the deployer compares. #>
    param([string]$Type, [string]$Path)
    if ($Path -match 'allowedApplications') { return ' (W08 value check: live allowedApplications equal the ID_<caller>_CLIENT_ID values of the callers)' }
    if ($Type -eq 'microsoft.sql/servers/databases' -and $Path -match '^(properties\.minCapacity|sku\.capacity|sku\.tier)$') { return ' (W19 value check: the live K1 rows read minCapacity 0.5, sku.capacity 2, autoPauseDelay 60, GP_S_Gen5; a real change of these is never noise)' }
    if ($Type -eq 'microsoft.app/jobs' -and $Path -match '\.image$') { return ' (W09 value check: live job image = the hook''s ops-runner:ctx-<hash> tag in ACR)' }
    if ($Type -eq 'microsoft.app/containerapps' -and $Path -match '^properties\.template\.containers\[\d+\]\.image$') { return ' (W30 value check: the live Container App image = the placeholder before the first deploy, else SERVICE_<NAME>_IMAGE_NAME of the azd environment; the ClamAV sidecar = CLAMAV_SIDECAR_IMAGE)' }
    return ''
}

function Get-WhatIfRows {
    <# A what-if result -> rows { resourceId; type; changeType; paths; after }. Ignore, NoChange and Deploy are not changes. `after` is the predicted resource payload (FullResourcePayloads): it stays in MEMORY for the live value checks
       of W08 / W09 / W19 (DEV-058) and is never written to the evidence (the classification copies only id, type, change type, paths). #>
    param($Result)
    $rows = foreach ($c in @(Get-Prop $Result 'changes' @())) {
        $ct = [string](Get-Prop $c 'changeType' '')
        if ($ct -in 'Ignore', 'NoChange', 'Deploy') { continue }
        $id = [string](Get-Prop $c 'resourceId' '')
        [ordered]@{ resourceId = $id; type = (Get-ResourceTypeFromId $id); changeType = $ct; paths = @(Get-WhatIfDeltaPaths -Delta (Get-Prop $c 'delta' @())); after = (Get-Prop $c 'after' $null) }
    }
    return @(@($rows) | Where-Object { $null -ne $_ })   # a what-if without changes is an empty list, not one null row (`@($null)` has one element)
}

function Get-WhatIfClassification {
    <# Pure. Every row is `noise` (all paths matched a rule and none is a never-noise path) or `unexplained`. Create and Delete are always unexplained. Returns the lists and the rule IDs seen. #>
    param([object[]]$Rows)
    $rules = Get-WhatIfNoiseRules
    $never = Get-WhatIfNeverNoise
    $noise = [System.Collections.Generic.List[object]]::new(); $bad = [System.Collections.Generic.List[object]]::new(); $seen = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($r in @(@($Rows) | Where-Object { $null -ne $_ })) {
        $matched = [System.Collections.Generic.List[string]]::new(); $why = ''
        if ($r.changeType -in 'Create', 'Delete') { $why = "$($r.changeType) of a resource" }
        elseif (@($r.paths).Count -eq 0) {
            $byType = @($rules | Where-Object { $r.type -match $_.type -and $_.path -eq '.*' })
            if ($byType.Count -gt 0) { foreach ($x in $byType) { $matched.Add($x.id) } } elseif ($r.changeType -eq 'Unsupported' -and $r.type -match '^microsoft\.apimanagement/service/apis') { $matched.Add('A03') } else { $why = 'a change without a property path that no rule covers' }
        }
        else {
            foreach ($p in $r.paths) {
                if ($p -match $never) { $why = "never-noise path $p$(Get-WhatIfValueCheckHint -Type $r.type -Path $p)"; break }
                $hit = @($rules | Where-Object { $r.type -match $_.type -and $p -match $_.path -and (-not $_.ContainsKey('idMatch') -or $r.resourceId -match $_.idMatch) }) | Select-Object -First 1
                if (-not $hit) { $why = "path $p matches no rule for $($r.type)"; break }
                if (-not $matched.Contains($hit.id)) { $matched.Add($hit.id) }
            }
        }
        if ($why) { $bad.Add([ordered]@{ resourceId = $r.resourceId; type = $r.type; changeType = $r.changeType; paths = $r.paths; reason = $why }) }
        else { foreach ($m in $matched) { $null = $seen.Add($m) }; $noise.Add([ordered]@{ resourceId = $r.resourceId; type = $r.type; changeType = $r.changeType; rules = @($matched); paths = $r.paths }) }
    }
    $known = @($rules | ForEach-Object { $_.id } | Sort-Object -Unique)
    return @{ total = @($Rows).Count; noise = @($noise); unexplained = @($bad); observedRules = @($seen | Sort-Object); notSeenRules = @($known | Where-Object { -not $seen.Contains($_) }) }
}

# ---------------------------------------------------------------------------------------------------------------
# DEV-058: live value checks of the never-noise rows W08 / W09 / W19 (Demo/infra/what-if-known-noise.md, "Confirm by")
# ---------------------------------------------------------------------------------------------------------------
function Get-WhatIfValueCheckKind {
    <# Pure. The value check (W08 allowedApplications, W09 job image, W19 SQL K1 values) that can explain the NEVER-NOISE paths of a Modify row, or $null.
       Returns @{ kind; valuePaths; restPaths }: `restPaths` are the other paths of the row, which must be known noise by themselves. #>
    param([string]$Type, [string]$ChangeType, [string[]]$Paths)
    if ($ChangeType -ne 'Modify') { return $null }
    $defs = @(
        @{ kind = 'W08'; type = '^microsoft\.(app/containerapps/authconfigs|web/sites/config)$'; path = '\.defaultAuthorizationPolicy\.allowedApplications(\[\d+\])?$' }
        @{ kind = 'W09'; type = '^microsoft\.app/jobs$'; path = '^properties\.template\.containers\[\d+\]\.image$' }
        @{ kind = 'W30'; type = '^microsoft\.app/containerapps$'; path = '^properties\.template\.containers\[\d+\]\.image$' }
        @{ kind = 'W19'; type = '^microsoft\.sql/servers/databases$'; path = '^(properties\.minCapacity|sku\.capacity|sku\.tier)$' }
    )
    foreach ($d in $defs) {
        if ($Type -notmatch $d.type) { continue }
        $value = @(@($Paths) | Where-Object { $_ -match $d.path })
        if ($value.Count -eq 0) { continue }
        return @{ kind = $d.kind; valuePaths = @($value); restPaths = @(@($Paths) | Where-Object { $_ -notmatch $d.path }) }
    }
    return $null
}

function Get-WhatIfFirstContainerImage {
    <# Pure. properties.template.containers[0].image of a job body (what-if `after` or a live GET), or ''. #>
    param($Body)
    $c = @(Get-PropPath $Body 'properties.template.containers') | Where-Object { $null -ne $_ } | Select-Object -First 1
    return [string](Get-Prop $c 'image' '')
}

function Get-WhatIfContainerImageAt {
    <# Pure. properties.template.containers[<Index>].image of a Container App body (what-if `after` or a live GET), or '' (index out of range). #>
    param($Body, [int]$Index = 0)
    $cs = @(Get-PropPath $Body 'properties.template.containers') | Where-Object { $null -ne $_ }
    if ($Index -lt 0 -or $Index -ge $cs.Count) { return '' }
    return [string](Get-Prop $cs[$Index] 'image' '')
}

function Get-SkelAppImageEnvMap {
    <# The live-value facts of W30 from the azd environment (`Values` = name -> value; default: the process environment): `SERVICE_<NAME>_IMAGE_NAME` (the image azd deployed for a service) and `CLAMAV_SIDECAR_IMAGE`.
       Returns a hashtable name -> value (only non-empty ones). #>
    param($Values = $null)
    $src = if ($null -ne $Values) { $Values } else { $e = @{}; foreach ($i in Get-ChildItem Env:) { $e[$i.Name] = $i.Value }; $e }
    $out = @{}
    foreach ($k in @($src.Keys)) { if (([string]$k -match '^SERVICE_[A-Z0-9_]+_IMAGE_NAME$' -or [string]$k -eq 'CLAMAV_SIDECAR_IMAGE') -and [string]$src[$k]) { $out[[string]$k] = [string]$src[$k] } }
    return $out
}

function Compare-WhatIfValueCheck {
    <# Pure (DEV-058). Compares what the what-if PREDICTS (`After`) with the live resource (`Live`) for one value-check kind. Returns @{ match; detail } (detail: counts and names only, never a secret).
       W08: live allowedApplications. A predicted list of literal client IDs must equal the live set; an unevaluated expression (runtime `ID_<caller>_CLIENT_ID` values) is accepted when the live count equals the predicted count and EVERY live entry is one of
            the ID_*_CLIENT_ID values of the azd environment (`KnownClientIds`).
       W09: live job image. A predicted literal image equal to the live one, or (the image comes from an `existing` read that what-if does not resolve) a live `<acr>/ops-runner` image whose tag `ctx-<hash>` or digest exists in ACR (`ImageExists` $acrName $ref -> @{ ok; tags }); the quickstart placeholder never passes.
       W19: live K1 values (minCapacity 0.5, sku.capacity 2, autoPauseDelay 60, sku.name GP_S_Gen5) AND every predicted value of the row's paths equal to the live one. #>
    param([Parameter(Mandatory)][ValidateSet('W08', 'W09', 'W19', 'W30')][string]$Kind, $After, $Live, [string[]]$KnownClientIds = @(), [string]$AcrLoginServer = '', [scriptblock]$ImageExists, [string]$ResourceId = '', [string[]]$ValuePaths = @(), [hashtable]$AppImages = @{})
    if ($null -eq $Live) { return @{ match = $false; detail = 'the live resource could not be read' } }
    switch ($Kind) {
        'W30' {
            # DEV-075. Once the apps exist, azd sets SERVICE_<NAME>_RESOURCE_EXISTS=true and the template takes the image from an `existing` read that what-if leaves UNEVALUATED. The check compares the live image with what it must be:
            #   container 0 : `SERVICE_<NAME>_IMAGE_NAME` of the azd environment when azd deployed this service, else the placeholder (no deploy yet: the other six apps of the skeleton);
            #   container 1+ (the ClamAV sidecar of docs-service): `CLAMAV_SIDECAR_IMAGE`.
            # A predicted LITERAL image must equal the live one. The never-noise regex stays as it is: only this value check turns the row into noise.
            $placeholder = 'mcr.microsoft.com/dotnet/samples:aspnetapp-10.0'
            $appName = ($ResourceId.TrimEnd('/') -split '/')[-1]
            $svcKey = ''; $svcImage = ''
            foreach ($k in @($AppImages.Keys | Sort-Object { -([string]$_).Length })) {
                if ([string]$k -match '^SERVICE_(?<n>[A-Z0-9_]+)_IMAGE_NAME$') {
                    $kebab = $Matches['n'].ToLowerInvariant().Replace('_', '-')
                    if ($appName -match "(^|-)$([regex]::Escape($kebab))(-|$)") { $svcKey = [string]$k; $svcImage = [string]$AppImages[$k]; break }
                }
            }
            $idx = @(@($ValuePaths) | ForEach-Object { if ($_ -match 'containers\[(\d+)\]') { [int]$Matches[1] } } | Sort-Object -Unique)
            if ($idx.Count -eq 0) { $idx = @(0) }
            $notes = [System.Collections.Generic.List[string]]::new()
            foreach ($i in $idx) {
                $liveImg = Get-WhatIfContainerImageAt -Body $Live -Index $i
                if (-not $liveImg) { return @{ match = $false; detail = "the live app has no container $i" } }
                $predImg = Get-WhatIfContainerImageAt -Body $After -Index $i
                if ($predImg -and -not $predImg.StartsWith('[')) {
                    if ($predImg -ieq $liveImg) { $notes.Add("container ${i}: the predicted literal image equals the live image"); continue }
                    return @{ match = $false; detail = "container ${i}: the predicted image differs from the live image (a real image change)" }
                }
                if ($i -eq 0) {
                    if ($svcImage) {
                        if ($liveImg -ieq $svcImage) { $notes.Add("container 0: the live image equals $svcKey"); continue }
                        return @{ match = $false; detail = "container 0: the live image is not the image azd deployed ($svcKey)" }
                    }
                    if ($liveImg -ieq $placeholder) { $notes.Add('container 0: the live image is the placeholder (azd has not deployed this service)'); continue }
                    return @{ match = $false; detail = "container 0: the live image is neither the placeholder nor an image azd recorded for this service (no SERVICE_*_IMAGE_NAME matches '$appName')" }
                }
                $side = [string]$AppImages['CLAMAV_SIDECAR_IMAGE']
                if (-not $side) { return @{ match = $false; detail = "container ${i}: no CLAMAV_SIDECAR_IMAGE in the azd environment to compare the sidecar with" } }
                if ($liveImg -ieq $side) { $notes.Add("container ${i}: the live sidecar image equals CLAMAV_SIDECAR_IMAGE"); continue }
                return @{ match = $false; detail = "container ${i}: the live sidecar image is not CLAMAV_SIDECAR_IMAGE" }
            }
            return @{ match = $true; detail = ($notes -join '; ') }
        }
        'W08' {
            $ap = 'properties.identityProviders.azureActiveDirectory.validation.defaultAuthorizationPolicy.allowedApplications'
            $liveRaw = Get-PropPath $Live $ap
            if ($null -eq $liveRaw) { return @{ match = $false; detail = 'the live resource has no allowedApplications' } }
            $liveList = @(@($liveRaw) | ForEach-Object { ([string]$_).Trim().ToLowerInvariant() } | Where-Object { $_ })
            $predRaw = Get-PropPath $After $ap
            $predList = @(if ($null -ne $predRaw) { @($predRaw) | ForEach-Object { ([string]$_).Trim().ToLowerInvariant() } })
            $guid = '^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$'
            if ($liveList.Count -eq 0) { return @{ match = $false; detail = 'the live allowedApplications list is empty' } }
            if ($predList.Count -gt 0 -and @($predList | Where-Object { $_ -notmatch $guid }).Count -eq 0) {
                $same = ((@($predList | Sort-Object -Unique) -join ',') -eq (@($liveList | Sort-Object -Unique) -join ','))
                return @{ match = $same; detail = "predicted $($predList.Count) literal client ID(s), live $($liveList.Count): $(if ($same) { 'equal sets' } else { 'the sets differ' })" }
            }
            $known = @($KnownClientIds | Where-Object { $_ } | ForEach-Object { $_.Trim().ToLowerInvariant() })
            if ($known.Count -eq 0) { return @{ match = $false; detail = 'no ID_*_CLIENT_ID value in the azd environment to compare with' } }
            $foreign = @($liveList | Where-Object { $_ -notin $known })
            if ($foreign.Count -gt 0) { return @{ match = $false; detail = "$($foreign.Count) live allowedApplications entr$(if ($foreign.Count -eq 1) { 'y is' } else { 'ies are' }) not an ID_*_CLIENT_ID value of the environment" } }
            if ($predList.Count -gt 0 -and $predList.Count -ne $liveList.Count) { return @{ match = $false; detail = "predicted $($predList.Count) entries, live $($liveList.Count)" } }
            return @{ match = $true; detail = "$($liveList.Count) live entr$(if ($liveList.Count -eq 1) { 'y' } else { 'ies' }), each an ID_*_CLIENT_ID value of the environment$(if ($predList.Count -gt 0) { ', count equals the predicted one' })" }
        }
        'W09' {
            $liveImg = Get-WhatIfFirstContainerImage -Body $Live
            if (-not $liveImg) { return @{ match = $false; detail = 'the live job has no container image' } }
            if ($liveImg -match 'mcr\.microsoft\.com/k8se/quickstart-jobs') { return @{ match = $false; detail = 'the live job still runs the placeholder image' } }
            $predImg = Get-WhatIfFirstContainerImage -Body $After
            if ($predImg -and $predImg -notmatch '^\[' -and $predImg -ieq $liveImg) { return @{ match = $true; detail = 'the predicted literal image equals the live image' } }
            $m = [regex]::Match($liveImg, '^(?<reg>[^/]+)/(?<repo>[^:@/]+)(?<ref>[:@].+)?$')
            if (-not $m.Success -or $m.Groups['repo'].Value -ne 'ops-runner') { return @{ match = $false; detail = 'the live image is not an ops-runner image of the registry' } }
            if ($AcrLoginServer -and $m.Groups['reg'].Value -ine $AcrLoginServer) { return @{ match = $false; detail = 'the live image does not come from the estate registry' } }
            $ref = $m.Groups['ref'].Value
            if ($ref -notmatch '^(:ctx-[0-9a-f]+|@sha256:[0-9a-f]{64})$') { return @{ match = $false; detail = "the live image reference '$ref' is neither a ctx-<hash> tag nor a digest" } }
            if (-not $ImageExists) { return @{ match = $false; detail = 'no registry reader to confirm the image' } }
            $acrName = ($m.Groups['reg'].Value -split '\.')[0]
            $ex = & $ImageExists $acrName "ops-runner$ref"
            if (-not (Get-Prop $ex 'ok' $false)) { return @{ match = $false; detail = "ops-runner$ref was not found in registry $acrName" } }
            $tags = @(@(Get-Prop $ex 'tags' @()) | Where-Object { $_ })
            if ($ref.StartsWith('@') -and @($tags | Where-Object { $_ -like 'ctx-*' }).Count -eq 0) { return @{ match = $false; detail = "digest ops-runner$($ref.Substring(0, 15))... exists but carries no ctx-<hash> tag" } }
            return @{ match = $true; detail = "live image ops-runner$(if ($ref.StartsWith('@')) { ' by digest (tag ' + (@($tags | Where-Object { $_ -like 'ctx-*' }) -join ',') + ')' } else { $ref }) exists in ACR $acrName" }
        }
        'W19' {
            $k1 = @(
                @{ n = 'minCapacity'; p = 'properties.minCapacity'; e = 0.5 }, @{ n = 'sku.capacity'; p = 'sku.capacity'; e = 2 }, @{ n = 'autoPauseDelay'; p = 'properties.autoPauseDelay'; e = 60 }, @{ n = 'sku.name'; p = 'sku.name'; e = 'GP_S_Gen5' }
            )
            $bad = @($k1 | Where-Object { (Test-GuardrailValue -Resource $Live -Path $_.p -Expect $_.e) -ne 'pass' } | ForEach-Object { $_.n })
            if ($bad.Count -gt 0) { return @{ match = $false; detail = "live K1 value(s) differ from 0.5 / 2 / 60 / GP_S_Gen5: $($bad -join ', ')" } }
            $diff = [System.Collections.Generic.List[string]]::new()
            foreach ($p in @('properties.minCapacity', 'sku.capacity', 'sku.tier')) {
                $pv = Get-PropPath $After $p
                if ($null -eq $pv -or ($pv -is [string] -and $pv.StartsWith('['))) { continue }   # absent or unevaluated: the K1 constants above are the comparison
                $exp = if ($pv -is [string]) { [string]$pv } else { [double]$pv }
                if ((Test-GuardrailValue -Resource $Live -Path $p -Expect $exp) -ne 'pass') { $diff.Add($p) }
            }
            if ($diff.Count -gt 0) { return @{ match = $false; detail = "the predicted value differs from the live one: $($diff -join ', ')" } }
            return @{ match = $true; detail = 'live minCapacity 0.5, sku.capacity 2, autoPauseDelay 60, sku GP_S_Gen5; the predicted values equal the live ones' }
        }
    }
}

function Resolve-WhatIfValueRows {
    <# DEV-058. Re-classifies the `unexplained` rows of a classification whose only unexplained part is a W08 / W09 / W19 value path: the other paths must be known noise by themselves, and the predicted value must equal the live
       one (read-only GET through `ReadLive` $resourceId $type -> body or $null). A match becomes noise (rule W08 / W09 / W19); a mismatch or an unreadable resource stays unexplained and says why. The never-noise regex is NOT loosened.
       `Rows` carry the predicted payloads (`after`), which are only read here, never stored. Returns the classification plus `valueChecks` (rule, resource, result, detail: no payload). #>
    param([Parameter(Mandatory)]$Classification, [object[]]$Rows = @(), [Parameter(Mandatory)][scriptblock]$ReadLive, [string[]]$KnownClientIds = @(), [string]$AcrLoginServer = '', [scriptblock]$ImageExists, [hashtable]$AppImages = @{})
    $noise = [System.Collections.Generic.List[object]]::new(); foreach ($n in @($Classification.noise)) { $noise.Add($n) }
    $bad = [System.Collections.Generic.List[object]]::new()
    $checks = [System.Collections.Generic.List[object]]::new()
    $seen = [System.Collections.Generic.HashSet[string]]::new([string[]]@($Classification.observedRules))
    $newSeen = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($u in @($Classification.unexplained)) {
        $plan = Get-WhatIfValueCheckKind -Type ([string]$u.type) -ChangeType ([string]$u.changeType) -Paths @($u.paths)
        if (-not $plan) { $bad.Add($u); continue }
        $restRules = @()
        if (@($plan.restPaths).Count -gt 0) {
            $sub = Get-WhatIfClassification -Rows @([ordered]@{ resourceId = $u.resourceId; type = $u.type; changeType = $u.changeType; paths = @($plan.restPaths) })
            if (@($sub.unexplained).Count -gt 0) { $bad.Add($u); continue }
            $restRules = @(@($sub.noise)[0].rules)
        }
        $row = @(@($Rows) | Where-Object { $null -ne $_ -and $_.resourceId -eq $u.resourceId -and $_.changeType -eq $u.changeType }) | Select-Object -First 1
        $after = if ($row) { Get-Prop $row 'after' $null } else { $null }
        $liveBody = $null; $readErr = ''
        try { $liveBody = & $ReadLive ([string]$u.resourceId) ([string]$u.type) } catch { $readErr = (Hide-Secrets $_.Exception.Message) }
        $res = if ($null -eq $liveBody) { @{ match = $false; detail = "the live resource could not be read$(if ($readErr) { ': ' + $readErr })" } }
        else { try { Compare-WhatIfValueCheck -Kind $plan.kind -After $after -Live $liveBody -KnownClientIds $KnownClientIds -AcrLoginServer $AcrLoginServer -ImageExists $ImageExists -ResourceId ([string]$u.resourceId) -ValuePaths @($plan.valuePaths) -AppImages $AppImages } catch { @{ match = $false; detail = "the comparison failed: $(Hide-Secrets $_.Exception.Message)" } } }
        $checks.Add([ordered]@{ rule = $plan.kind; resource = ([string]$u.resourceId).Split('/')[-1]; type = $u.type; result = $(if ($res.match) { 'match' } else { 'mismatch' }); paths = @($plan.valuePaths); detail = [string]$res.detail })
        if ($res.match) {
            $rules = @($restRules + $plan.kind | Sort-Object -Unique)
            $noise.Add([ordered]@{ resourceId = $u.resourceId; type = $u.type; changeType = $u.changeType; rules = $rules; paths = $u.paths; valueCheck = "live: $($res.detail)" })
            foreach ($x in $rules) { $null = $seen.Add($x); $null = $newSeen.Add($x) }
        }
        else {
            $copy = [ordered]@{}; foreach ($k in @($u.Keys)) { $copy[$k] = $u[$k] }
            $copy.reason = "$($plan.kind) value check against the live estate failed: $($res.detail)"
            $bad.Add($copy)
        }
    }
    return @{ total = $Classification.total; noise = @($noise); unexplained = @($bad); observedRules = @($seen | Sort-Object); notSeenRules = @(@($Classification.notSeenRules) | Where-Object { -not $newSeen.Contains([string]$_) }); valueChecks = @($checks) }
}

function Get-SkelWarmApps {
    <# The Container Apps that carry `warm: true` in Demo/infra/resources.bicep (`appServices`): with DEMO_WARM=true they get minReplicas 1. Six: docs-service, mcp-adapters and the four simulators. The Azure name is `ca-<key>-<env>`. #>
    return @('docs-service', 'mcp-adapters', 'sim-trade-finance', 'sim-core-banking', 'sim-screening', 'sim-payment-hub')
}

function Test-SkelDemoWarm {
    <# True when DEMO_WARM=true in the azd environment (process values after Sync-SkelEnv). #>
    return ((Get-EnvValue -Name 'DEMO_WARM' -Default 'false') -eq 'true')
}

function Get-SkelWarmAppKey {
    <# Pure. The key of a warm app from a Container App name or resource id (`ca-docs-service-skel` -> `docs-service`), or '' when the app is not a warm one. #>
    param([Parameter(Mandatory)][string]$NameOrId)
    $name = ($NameOrId -split '/')[-1]
    foreach ($k in (Get-SkelWarmApps)) { if ($name -like "ca-$k-*") { return $k } }
    return ''
}

function Get-SkelGuardrailExpect {
    <# Pure (DEV-084). The value a guardrail row expects of one resource. A row with `warmExpect` (C7, Container Apps minimum replicas) expects that value of the warm apps while DEMO_WARM=true and `expect` otherwise. #>
    param([Parameter(Mandatory)]$Row, [string]$ResourceId = '', [bool]$Warm = $false)
    if ($Row.ContainsKey('warmExpect') -and $Warm -and $ResourceId -and (Get-SkelWarmAppKey -NameOrId $ResourceId)) { return $Row.warmExpect }
    if ($Row.ContainsKey('modelCapacity') -and $ResourceId) { $cap = Get-SkelModelCapacity; return $(if (($ResourceId -split '/')[-1] -ieq (Get-SkelModelDeployment -Role General).Deployment) { $cap.General } else { $cap.Exam }) }   # a model deployment row: general 500 / exam 250 unless the operator overrode them (DEV-095: gpt-51-general / gpt-51-exam)
    return $Row.expect
}

function Get-WhatIfGuardrailTable {
    <# Facts the what-if payload ('after') must show, with the review panel condition each protects. Missing value = informational here, verified live afterwards. #>
    return @(
        @{ name = 'K1 SQL minimum vCore 0.5'; type = '^microsoft\.sql/servers/databases$'; path = 'properties.minCapacity'; expect = 0.5; skipName = 'master' }
        @{ name = 'K1 SQL maximum vCore 2'; type = '^microsoft\.sql/servers/databases$'; path = 'sku.capacity'; expect = 2; skipName = 'master' }
        @{ name = 'K1 SQL auto-pause 60 minutes'; type = '^microsoft\.sql/servers/databases$'; path = 'properties.autoPauseDelay'; expect = 60; skipName = 'master' }
        @{ name = 'K2 DTS SKU Consumption'; type = '^microsoft\.durabletask/schedulers$'; path = 'properties.sku.name|sku.name'; expect = 'Consumption' }   # DEV-023: the scheduler keeps its SKU in properties.sku.name (the generic resource listing shows sku: null)
        @{ name = 'K4 budget USD 300'; type = '^microsoft\.consumption/budgets$'; path = 'properties.amount'; expect = 300 }
        @{ name = 'K4 Log Analytics daily cap 1 GB'; type = '^microsoft\.operationalinsights/workspaces$'; path = 'properties.workspaceCapping.dailyQuotaGb'; expect = 1 }
        @{ name = 'ADR-004 APIM Developer'; type = '^microsoft\.apimanagement/service$'; path = 'sku.name'; expect = 'Developer' }
        @{ name = 'ADR-004 APIM capacity 1'; type = '^microsoft\.apimanagement/service$'; path = 'sku.capacity'; expect = 1 }
        @{ name = 'C7 Container Apps minimum replicas 0 (1 for the six warm apps while DEMO_WARM=true)'; type = '^microsoft\.app/containerapps$'; path = 'properties.template.scale.minReplicas'; expect = 0; warmExpect = 1 }
        @{ name = 'K1 Container Apps maximum replicas 3'; type = '^microsoft\.app/containerapps$'; path = 'properties.template.scale.maxReplicas'; expect = 3 }
        @{ name = 'Models GlobalStandard'; type = '^microsoft\.cognitiveservices/accounts/deployments$'; path = 'sku.name'; expect = 'GlobalStandard' }
        @{ name = 'Models capacity (K TPM: general 500, exam 250)'; type = '^microsoft\.cognitiveservices/accounts/deployments$'; path = 'sku.capacity'; expect = 250; modelCapacity = $true }   # gpt-51-general expects MODEL_CAPACITY_GENERAL (default 500), every other deployment MODEL_CAPACITY_EXAM (default 250): Get-SkelGuardrailExpect
        @{ name = 'NFR-013 Storage public access Disabled'; type = '^microsoft\.storage/storageaccounts$'; path = 'properties.publicNetworkAccess'; expect = 'Disabled' }
        @{ name = 'NFR-013 Key Vault public access Disabled'; type = '^microsoft\.keyvault/vaults$'; path = 'properties.publicNetworkAccess'; expect = 'Disabled' }
        @{ name = 'NFR-013 SQL server public access Disabled'; type = '^microsoft\.sql/servers$'; path = 'properties.publicNetworkAccess'; expect = 'Disabled' }
    )
}

function Test-GuardrailValue {
    <# Pure: $Resource is a resource body (what-if `after` or a live GET). Returns 'pass' | 'fail' | 'absent'. Numbers compare with the invariant culture. #>
    param($Resource, [string]$Path, $Expect)
    # `a|b` = alternative paths: the first one that holds a value is read (the SKU of a scheduler is under properties.sku in a resource GET)
    $v = $null
    foreach ($candidate in @($Path -split '\|')) { $v = Get-PropPath $Resource $candidate; if ($null -ne $v) { break } }
    if ($null -eq $v) { return 'absent' }
    if ($Expect -is [string]) { return $(if ([string]$v -ieq $Expect) { 'pass' } else { 'fail' }) }
    $ok = $false
    try { $ok = ([double]::Parse([string]$v, $script:SkelInv) -eq [double]$Expect) } catch { $ok = $false }
    return $(if ($ok) { 'pass' } else { 'fail' })
}

function Test-WhatIfGuardrails {
    <# `Changes` = result.changes (with before/after payloads). One sub-check per table row and per resource carrying that type. A resource of that type whose `after` payload lacks the property is recorded as an
       `info` row with result `absent` and the reason (DEV-015: it used to be dropped silently); it is then verified on the live estate (Test-SkelLiveGuardrails).
       DEV-084: -Warm (default: DEMO_WARM of the azd environment) makes the C7 row expect minReplicas 1 of the six warm apps. #>
    param([object[]]$Changes, [Nullable[bool]]$Warm = $null)
    $warmNow = if ($null -ne $Warm) { [bool]$Warm } else { Test-SkelDemoWarm }
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($g in (Get-WhatIfGuardrailTable)) {
        $any = $false
        foreach ($c in @($Changes)) {
            $id = [string](Get-Prop $c 'resourceId' ''); if ((Get-ResourceTypeFromId $id) -notmatch $g.type) { continue }
            if ($g.ContainsKey('skipName') -and $id.EndsWith("/$($g.skipName)")) { continue }
            $after = Get-Prop $c 'after'; if ($null -eq $after) { continue }
            $any = $true
            $expect = Get-SkelGuardrailExpect -Row $g -ResourceId $id -Warm $warmNow
            $r = Test-GuardrailValue -Resource $after -Path $g.path -Expect $expect
            if ($r -eq 'absent') {
                $subs.Add((New-SubCheck -Name "whatif:$($g.name)" -Status 'info' -Detail "absent: $($id.Split('/')[-1]) is in the what-if payload but its 'after' state has no $($g.path) (the value is set by the platform, not by the template); verified on the live estate" -Evidence @{ resource = $id.Split('/')[-1]; path = $g.path; expected = $expect; result = 'absent'; reason = "no $($g.path) in the what-if 'after' payload" }))
                continue
            }
            $subs.Add((New-SubCheck -Name "whatif:$($g.name)" -Status $(if ($r -eq 'pass') { 'pass' } else { 'fail' }) -Detail "$($id.Split('/')[-1]): $($g.path) expected $expect" -Evidence @{ resource = $id.Split('/')[-1]; path = $g.path; expected = $expect; result = $r }))
        }
        if (-not $any) { $subs.Add((New-SubCheck -Name "whatif:$($g.name)" -Status 'info' -Detail 'not in the what-if payload (no change of that resource type): verified on the live estate' -Evidence @{ result = 'absent'; reason = 'no change of that resource type in the what-if payload' })) }
    }
    return @($subs)
}

function Get-WhatIfDiagnostics {
    <#
    .SYNOPSIS Pure. The `diagnostics` and `potentialChanges` of a what-if result, reduced to code, level, target (module name) and a short message (DEV-022).
    .DESCRIPTION A module whose parameters hold `reference()` or other runtime values is NOT evaluated (`NestedDeploymentShortCircuited`, `NestedDeploymentSkippedFromInternalExpansion`, aka.ms/WhatIfEvalStopped).
                 An earlier run: 36 diagnostics hid 19 skipped modules while 36 rows looked like a complete preview. `skippedModules` lists their names; they are NOT reviewed.
    .OUTPUTS  @{ count; byCode; items; skippedModules; skippedCount; potentialChangeCount; partial }
    #>
    param($Result)
    $items = @(@(Get-Prop $Result 'diagnostics' @()) | Where-Object { $_ } | ForEach-Object {
            $m = [string](Get-Prop $_ 'message' ''); if ($m.Length -gt 240) { $m = $m.Substring(0, 240) }
            [ordered]@{ code = [string](Get-Prop $_ 'code' ''); level = [string](Get-Prop $_ 'level' ''); target = [string](Get-Prop $_ 'target' ''); message = (Hide-Secrets $m) } })
    $byCode = [ordered]@{}
    foreach ($g in ($items | Group-Object { $_.code } | Sort-Object Name)) { $byCode[$g.Name] = $g.Count }
    $skipRows = @($items | Where-Object { $_.code -match '^NestedDeployment(ShortCircuited|SkippedFromInternalExpansion)$' })
    $skipped = @($skipRows | ForEach-Object { $_.target } | Where-Object { $_ } | Sort-Object -Unique)
    $potential = @(@(Get-Prop $Result 'potentialChanges' @()) | Where-Object { $_ -and (Get-Prop $_ 'resourceId' $null) }).Count
    return @{ count = $items.Count; byCode = $byCode; items = @($items); skippedModules = @($skipped); skippedCount = $skipRows.Count; potentialChangeCount = $potential; partial = ($skipRows.Count -gt 0) }
}

function Get-WhatIfExpectedSkippedModules {
    <# Pure (DEV-052, DEV-055). Modules that the what-if is DESIGNED not to evaluate, with the reason and the check that stands in for the preview. The list is EMPTY since DEV-053: the what-if runs at
       `--validation-level Template`, which evaluates `foundry-rai` (blocklist, both policies, both model deployments are previewed), so no module is assumed skipped. The function stays (expected-if-present):
       add a row here only for a module that is proven to be skipped by design. Returns @{ expected = names present and expected; unexpected = every other skipped module }. #>
    param($Diagnostics)
    $known = @{}
    $skipped = @(Get-Prop $Diagnostics 'skippedModules' @())
    return @{ expected = @($skipped | Where-Object { $known.ContainsKey([string]$_) }); unexpected = @($skipped | Where-Object { -not $known.ContainsKey([string]$_) }); reasons = $known }
}

function Get-SkelWhatIfValidationLevel { return 'Template' }

function Test-WhatIfArgumentError {
    <# Pure (DEV-055). $true only for an ARGUMENT or FORMAT error of the az call itself (unrecognised or missing argument, a bicepparam or template that az could not read), for which the
       template-and-parameters form is worth a second try. A deterministic ARM or resource-provider error (InvalidTemplateDeployment, a preflight rejection, auth) is NOT one: re-running it only costs another what-if. #>
    param([string]$Text)
    if (-not $Text) { return $false }
    return ($Text -match '(?i)unrecognized arguments|unrecognised arguments|the following arguments are required|expected one argument|invalid choice|unknown (option|argument)|argument --[\w-]+: |bicepparam|using declaration|parameter file|usage: az ')
}

function Invoke-SkelWhatIf {
    <# Runs the what-if of the real IaC, writes out/evidence/whatif-<label>.json (types, change types, PATHS and the validation level only) and returns @{ Rows; Classification; Changes }.
       DEV-053: `--validation-level Template` (both forms). At Provider level ARM what-if evaluates the nested-module outputs from their predicted state and fails with "invalid blocklist reference" on
       foundry-rai; Template level previews it. The resource-provider preflight stays covered by the Provider-level validate (Test-ArmValidate.ps1, Gate A) and by `azd provision` itself.
       DEV-055: the template-and-parameters form re-runs ONLY on an argument or format error (Test-WhatIfArgumentError); any other failure throws at once, and when both forms fail both errors are in the message and the evidence. #>
    param([Parameter(Mandatory)][ValidateSet('first', 'second')][string]$Label, [Parameter(Mandatory)][string]$Environment)
    Import-AzdEnvironment -Environment $Environment
    # the Bicep principalId / principalType describe whoever runs the deployment: the operator user or, in Spn mode, the deployer service principal (process only; the preprovision hook persists them)
    $null = Sync-DemoPrincipalEnv -Principal (Get-DemoOperator)
    $infra = Join-Path (Get-DemoRoot) 'infra'
    $common = @('--location', $script:DemoConst.Location, '--name', "cs22demo-whatif-$Label", '--result-format', 'FullResourcePayloads', '--exclude-change-types', 'NoChange', 'Ignore', '--validation-level', (Get-SkelWhatIfValidationLevel), '--no-pretty-print', '--output', 'json')
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $form = 'parameters-only'
        $firstError = ''
    $r = Invoke-Az -ArgList (@('deployment', 'sub', 'what-if') + $common + @('--parameters', (Join-Path $infra 'main.bicepparam'))) -AllowFail
    if (Test-AzFailed $r) {
            $firstError = Hide-Secrets ([string]$r.Error)
            if (-not (Test-WhatIfArgumentError -Text $firstError)) { throw "The what-if failed (exit $($r.ExitCode), form $form, validation level $(Get-SkelWhatIfValidationLevel); not an argument or format error, so no second form was tried): $firstError" }
        $form = 'template-and-parameters'
        $r = Invoke-Az -ArgList (@('deployment', 'sub', 'what-if') + $common + @('--template-file', (Join-Path $infra 'main.bicep'), '--parameters', (Join-Path $infra 'main.bicepparam'))) -AllowFail
            if (Test-AzFailed $r) { throw "The what-if failed in both forms (validation level $(Get-SkelWhatIfValidationLevel)). parameters-only: $firstError | template-and-parameters (exit $($r.ExitCode)): $(Hide-Secrets ([string]$r.Error))" }
    }
    $changes = @(Get-Prop $r 'changes' @())
    $rows = @(Get-WhatIfRows -Result $r)
    $cls = Get-WhatIfClassification -Rows $rows
    if ($Label -eq 'second' -and @($cls.unexplained).Count -gt 0) {
        # DEV-058: the never-noise rows W08 / W09 / W19 are explained by a read-only comparison of the predicted value with the live estate (an ARM GET per row, one ACR read for the job image)
        $acrServer = Get-EnvValue -Name 'AZURE_CONTAINER_REGISTRY_ENDPOINT' -Default ''
        $clientIds = @(Get-ChildItem Env: | Where-Object { $_.Name -match '^ID_[A-Z0-9_]+_CLIENT_ID$' -and $_.Value } | ForEach-Object { $_.Value })
        $readLive = {
            param($id, $type)
            $api = switch -Regex ($type) { '^microsoft\.sql/' { '2023-08-01' } '^microsoft\.web/' { '2023-12-01' } default { '2025-07-01' } }
            $b = Invoke-Arm -Method GET -IdPath $id -ApiVersion $api -AllowFail
            if (Test-AzFailed $b) { return $null }
            return $b
        }
        $imageExists = {
            param($acrName, $ref)
            $t = Invoke-Az -ArgList @('acr', 'manifest', 'show-metadata', '--registry', $acrName, '--name', $ref, '--query', 'tags', '--output', 'json') -AllowFail
            if (Test-AzFailed $t) { return @{ ok = $false; tags = @() } }
            return @{ ok = $true; tags = @($t) }
        }
        $cls = Resolve-WhatIfValueRows -Classification $cls -Rows $rows -ReadLive $readLive -KnownClientIds $clientIds -AcrLoginServer $acrServer -ImageExists $imageExists -AppImages (Get-SkelAppImageEnvMap)
    }
    $diag = Get-WhatIfDiagnostics -Result $r
    $byType = [System.Collections.Generic.List[hashtable]]::new()
    foreach ($r in $rows) {
        $hit = $byType | Where-Object { $_.type -eq $r.type -and $_.changeType -eq $r.changeType } | Select-Object -First 1
        if ($hit) { $hit.n++ } else { $byType.Add(@{ type = $r.type; changeType = $r.changeType; n = 1 }) }
    }
    $ev = [ordered]@{ label = $Label; capturedUtc = (Get-SkelStamp); form = $form; validationLevel = (Get-SkelWhatIfValidationLevel); fallbackReason = $(if ($firstError) { $firstError } else { $null }); seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1); changeCount = $rows.Count; byTypeAndChange = $byType
        noiseCount = $cls.noise.Count; unexplainedCount = $cls.unexplained.Count; observedRules = $cls.observedRules; notSeenRules = $cls.notSeenRules; noise = $cls.noise; unexplained = $cls.unexplained; valueChecks = @(Get-Prop $cls 'valueChecks' @())
        partialPreview = $diag.partial; diagnosticCount = $diag.count; diagnosticsByCode = $diag.byCode; skippedModuleCount = $diag.skippedCount; skippedModules = $diag.skippedModules; expectedSkippedModules = @((Get-WhatIfExpectedSkippedModules -Diagnostics $diag).expected); potentialChangeCount = $diag.potentialChangeCount; diagnostics = $diag.items
        note = 'Paths only: no before or after payload is stored. The deployer eyeballs the "confirm by" column of Demo/infra/what-if-known-noise.md for every matched rule, except W08 / W09 / W19 (never-noise paths), which the harness compares itself against the live estate (valueChecks: rule, resource, result, detail).' }
    $null = Write-SkelEvidence -Name "whatif-$Label" -Object $ev
    return @{ Rows = $rows; Classification = $cls; Changes = $changes; Evidence = $ev; Diagnostics = $diag }
}

function Get-SkelArmValidateScript {
    <# DEV-051: the read-only ARM preflight check of the IaC unit (Demo/infra/tests/Test-ArmValidate.ps1). Overridable for the self-test. #>
    return (Join-Path (Get-DemoRoot) 'infra/tests/Test-ArmValidate.ps1')
}

function New-ArmValidateRecord {
    <# Pure. status: pass (exit 0) | fail (any other exit code, or the script could not run) | not-run (the script is absent: the check is skipped with a clear message, never counted as a pass). Output lines are already redacted. #>
    param([Parameter(Mandatory)][ValidateSet('pass', 'fail', 'not-run')][string]$Status, [string]$Script = '', $ExitCode = $null, [double]$Seconds = 0, [string[]]$Lines = @(), [string]$Message = '', [string[]]$Parameters = @(), $Validate = $null)
    # `parameters` = the NAMES of the script parameters the harness passed (never values); `validate` = the script's own -EvidencePath JSON (static guard, form, result, error codes and messages; no parameter value)
    return [ordered]@{ status = $Status; script = $Script; exitCode = $ExitCode; seconds = $Seconds; capturedUtc = (Get-SkelStamp); message = (Hide-Secrets $Message); parameters = @($Parameters); tail = @($Lines | Select-Object -Last 25); validate = $Validate
        note = 'Read-only: az deployment sub validate of the real IaC with the azd parameters (the same ARM preflight azd provision runs). Nothing is created.' }
}

function New-ArmValidateSubCheck {
    <# Pure. The GS-01 sub-check of one arm-validate record. A missing or not-run validator is `info` (visible, not counted, never a pass); `fail` carries the exit code and the owner is the IaC author. #>
    param($Record)
    $name = 'ARM validate (read-only az deployment sub validate of the real IaC, before Gate B)'
    if ($null -eq $Record) { return (New-SubCheck -Name $name -Status 'info' -Detail 'no arm-validate.json: the validate step did not run') }
    $st = [string](Get-Prop $Record 'status' '')
    if ($st -eq 'pass') { return (New-SubCheck -Name $name -Status 'pass' -Detail "exit 0 after $(Get-Prop $Record 'seconds' '?') s" -Evidence @{ script = (Get-Prop $Record 'script' ''); exitCode = 0 }) }
    if ($st -eq 'fail') { return (New-SubCheck -Name $name -Status 'fail' -Detail "exit $(Get-Prop $Record 'exitCode' '?') after $(Get-Prop $Record 'seconds' '?') s: $(Get-Prop $Record 'message' '') (evidence out/evidence/arm-validate.json; owner iac-author)" -Evidence @{ script = (Get-Prop $Record 'script' ''); exitCode = (Get-Prop $Record 'exitCode' $null); tail = @(Get-Prop $Record 'tail' @()) }) }
    return (New-SubCheck -Name $name -Status 'info' -Detail "not run: $(Get-Prop $Record 'message' 'the validate script is absent')")
}

function Invoke-SkelArmValidate {
    <# DEV-051 / DEV-052: runs the IaC unit's read-only ARM validate (a child pwsh, so an `exit` inside it cannot end the harness) BEFORE the first what-if, and writes out/evidence/arm-validate.json. The script is
       called as the IaC handoff says: `-SubscriptionId <sub> -Location <loc> -AzdEnvironment <env> -FoundryNameSalt <salt> -EvidencePath <evidence>/arm-validate.json` (each passed only when the script declares it; an older script that
       declares only -EnvironmentName still gets that). Subscription and location come from this process (the azd values, Sync-SkelEnv) and fall back to the demo constants; the script always passes `--subscription`
       explicitly, so the default subscription of the signed-in az profile (the deployer service principal in Spn mode) is never read or changed. The child inherits the process environment, the az and the azd
       configuration directory, so it runs in the same az profile as the rest of the harness. No parameter VALUE is stored: the record keeps the NAMES of the passed parameters and the script's own evidence JSON
       (static guard, form, result, error codes and messages). The script's evidence file and the harness record share the path: the record is written last and embeds the script's JSON under `validate`.
       Absent script: a clear message and a `not-run` record, never a failure. #>
    param([Parameter(Mandatory)][string]$Environment, [string]$ScriptPath = '', [string]$SubscriptionId = '', [string]$Location = '')
    if (-not $ScriptPath) { $ScriptPath = Get-SkelArmValidateScript }
    $rel = 'Demo/infra/tests/Test-ArmValidate.ps1'
    if (-not (Test-Path -LiteralPath $ScriptPath)) {
        Write-Warning "ARM validate skipped: $rel is not present (the IaC unit has not delivered it). The what-if is the only preflight evidence of this run."
        $rec = New-ArmValidateRecord -Status 'not-run' -Script $rel -Message "$rel is not present: ARM validate not run"
        $null = Write-SkelEvidence -Name 'arm-validate' -Object $rec
        return $rec
    }
    if (-not $SubscriptionId) { $SubscriptionId = if ($env:AZURE_SUBSCRIPTION_ID) { $env:AZURE_SUBSCRIPTION_ID } else { [string]$script:DemoConst.SubscriptionId } }
    if (-not $Location) { $Location = if ($env:AZURE_LOCATION) { $env:AZURE_LOCATION } else { [string]$script:DemoConst.Location } }
    $evPath = Join-Path (Get-SkelDir 'evidence') 'arm-validate.json'
    Remove-Item -LiteralPath $evPath -Force -ErrorAction SilentlyContinue   # never read a stale file as this run's evidence
    $declared = @((Get-Command -Name $ScriptPath -ErrorAction SilentlyContinue).Parameters.Keys)
    $argList = @('-NoProfile', '-File', $ScriptPath)
    $passed = [System.Collections.Generic.List[string]]::new()
    # DEV-062 / DEV-065: at Gate A the preprovision hook has ALREADY generated FOUNDRY_NAME_SALT (and created the group, the ACR and the ClamAV import) and Sync-SkelEnv has loaded it, so the validate runs with the REAL salt of this estate,
    # passed explicitly (-FoundryNameSalt) and never replaced by -PlaceholderEntra or the sample salt. A missing or malformed salt means preprovision did not run: fail clearly here instead of letting the template stop with BCP427.
    $salt = [string]$env:FOUNDRY_NAME_SALT
    if (($declared -contains 'FoundryNameSalt') -and ($salt -cnotmatch '^[a-z0-9]{6}$')) {
        $rec = New-ArmValidateRecord -Status 'fail' -Script $rel -Message 'FOUNDRY_NAME_SALT is missing or malformed in the azd environment: the preprovision hook generates it and must run before the ARM validate (the harness never validates with a placeholder salt at Gate A)'
        $null = Write-SkelEvidence -Name 'arm-validate' -Object $rec
        return $rec
    }
    foreach ($p in @(@('SubscriptionId', $SubscriptionId), @('Location', $Location), @('AzdEnvironment', $Environment), @('FoundryNameSalt', $salt), @('EvidencePath', $evPath))) {
        if ($declared -contains $p[0]) { $argList += @("-$($p[0])", $p[1]); $passed.Add($p[0]) }
    }
    if (-not ($declared -contains 'AzdEnvironment') -and ($declared -contains 'EnvironmentName')) { $argList += @('-EnvironmentName', $Environment); $passed.Add('EnvironmentName') }
    Write-Step "ARM validate (read-only, before the first what-if): $rel ($($passed -join ', '))"
    try {
        $r = Invoke-SkelNative -File (Get-Process -Id $PID).Path -Arguments $argList -LogName 'arm-validate' -WorkingDirectory (Get-DemoRoot)
        $own = $null; try { $own = Read-SkelJson -Path $evPath } catch { $own = $null }
        $lastLines = @($r.Lines | Where-Object { $_ -and $_.Trim() } | Select-Object -Last 3)
        $rec = if ($r.ExitCode -eq 0) { New-ArmValidateRecord -Status 'pass' -Script $rel -ExitCode 0 -Seconds $r.Seconds -Lines $r.Lines -Parameters @($passed) -Validate $own }
        else { New-ArmValidateRecord -Status 'fail' -Script $rel -ExitCode $r.ExitCode -Seconds $r.Seconds -Lines $r.Lines -Message ($lastLines -join ' | ') -Parameters @($passed) -Validate $own }
    }
    catch { $rec = New-ArmValidateRecord -Status 'fail' -Script $rel -Message "could not run: $($_.Exception.GetType().Name)" -Parameters @($passed) }
    $null = Write-SkelEvidence -Name 'arm-validate' -Object $rec
    return $rec
}

function Get-SkelPolicyProbeResourceGroup {
    <# DEV-004: the standing probe API Management service the policy pre-check saves the generated policies on. It lives OUTSIDE every skeleton environment (rg-cs22demo-<env>-sdc) and must survive the teardown. #>
    return 'rg-tfdemo-policyprobe'
}

function Assert-SkelNotPolicyProbeGroup {
    <# DEV-004: the teardown and the leftover checks only ever act on the environment's own group; if the resolved group were ever the standing policy probe group (an overridden AZURE_RESOURCE_GROUP), stop before anything is deleted or flagged. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [string]$Action = 'teardown')
    if ($ResourceGroup -ieq (Get-SkelPolicyProbeResourceGroup)) { throw "Refusing the $Action of resource group ${ResourceGroup}: it is the standing APIM policy probe group (DEV-004), which must survive every skeleton teardown. Check AZURE_RESOURCE_GROUP of the azd environment." }
}

function Get-SkelApimPolicyCheckScript {
    <# DEV-004: the standing policy-syntax check owned by the IaC unit (Demo/infra/tests/Test-ApimPolicies.ps1). Overridable for the self-test. #>
    return (Join-Path (Get-DemoRoot) 'infra/tests/Test-ApimPolicies.ps1')
}

function Get-SkelApimPolicyDir {
    <# The generated MCP policies (Demo/src/agents/build/out/policies), exactly what postprovision step 7 sends to API Management. #>
    return (Join-Path (Get-DemoRoot) 'src/agents/build/out/policies')
}

function New-ApimPolicyCheckRecord {
    <# Pure. status: pass (exit 0: every policy saved on the probe APIM) | fail (any other exit code, an absent script, an absent or empty policy folder, or a script that could not run). There is no `not-run`: this check is permanent and Gate A
       fails closed without it (DEV-004). `tail` keeps the script's per-file results (already redacted). `parameters` = parameter NAMES only. #>
    param([Parameter(Mandatory)][ValidateSet('pass', 'fail')][string]$Status, [string]$Script = '', $ExitCode = $null, [double]$Seconds = 0, [string[]]$Lines = @(), [string]$Message = '', [string[]]$Parameters = @(), $Validate = $null, [string[]]$Files = @())
    return [ordered]@{ status = $Status; script = $Script; exitCode = $ExitCode; seconds = $Seconds; capturedUtc = (Get-SkelStamp); message = (Hide-Secrets $Message); parameters = @($Parameters); policyFiles = @($Files); tail = @($Lines | Select-Object -Last 60); validate = $Validate
        note = 'The generated MCP policies are saved on the standing probe API Management service (resource group rg-tfdemo-policyprobe, never the estate), so an expression error stops at Gate A instead of after a 28 minute APIM create.' }
}

function New-ApimPolicyCheckSubCheck {
    <# Pure. The GS-01 sub-check of one apim-policy-check record. A missing record is `info` (the step did not run: visible, never a pass); `fail` carries the exit code; the owner is the developer (policies) or the iac-author (probe script). #>
    param($Record)
    $name = 'APIM policy syntax: every generated MCP policy saves on the probe API Management service (Test-ApimPolicies.ps1, before Gate B)'
    if ($null -eq $Record) { return (New-SubCheck -Name $name -Status 'info' -Detail 'no apim-policy-check.json: the policy check did not run') }
    if ([string](Get-Prop $Record 'status' '') -eq 'pass') { return (New-SubCheck -Name $name -Status 'pass' -Detail "exit 0 after $(Get-Prop $Record 'seconds' '?') s, $(@(Get-Prop $Record 'policyFiles' @()).Count) policy file(s)" -Evidence @{ script = (Get-Prop $Record 'script' ''); exitCode = 0; policyFiles = @(Get-Prop $Record 'policyFiles' @()) }) }
    return (New-SubCheck -Name $name -Status 'fail' -Detail "exit $(Get-Prop $Record 'exitCode' '?') after $(Get-Prop $Record 'seconds' '?') s: $(Get-Prop $Record 'message' '') (evidence out/evidence/apim-policy-check.json; owner developer for the policy text, iac-author for the probe)" -Evidence @{ script = (Get-Prop $Record 'script' ''); exitCode = (Get-Prop $Record 'exitCode' $null); tail = @(Get-Prop $Record 'tail' @()) })
}

function Invoke-SkelApimPolicyCheck {
    <# DEV-004: Gate A pre-check, after the ARM validate and the first what-if and before Gate B. Runs (a child pwsh, so an `exit` inside it cannot end the harness)
         Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <sub> -Location <loc> -PolicyDir <Demo/src/agents/build/out/policies> -EnsureProbe -EvidencePath <evidence>/apim-policy-check.json
       exit 0 = every policy saved on the probe APIM, 1 = a failure (the script prints per-file results). The standing probe lives in rg-tfdemo-policyprobe and is created on first use (-EnsureProbe); the harness never deletes it.
       Subscription and location come from this process (azd values) and fall back to the demo constants. No parameter VALUE is stored (names only). An absent script, an absent policy folder or an unreadable run is a `fail`: the check is permanent. #>
    param([string]$ScriptPath = '', [string]$PolicyDir = '', [string]$SubscriptionId = '', [string]$Location = '')
    if (-not $ScriptPath) { $ScriptPath = Get-SkelApimPolicyCheckScript }
    if (-not $PolicyDir) { $PolicyDir = Get-SkelApimPolicyDir }
    $rel = 'Demo/infra/tests/Test-ApimPolicies.ps1'
    $evPath = Join-Path (Get-SkelDir 'evidence') 'apim-policy-check.json'
    Remove-Item -LiteralPath $evPath -Force -ErrorAction SilentlyContinue   # never read a stale file as this run's evidence
    if (-not (Test-Path -LiteralPath $ScriptPath)) {
        $rec = New-ApimPolicyCheckRecord -Status 'fail' -Script $rel -Message "$rel is not present: the policy pre-check is permanent, Gate A fails closed without it (owner iac-author)"
        $null = Write-SkelEvidence -Name 'apim-policy-check' -Object $rec
        return $rec
    }
    $files = @(Get-ChildItem -LiteralPath $PolicyDir -Filter '*.policy.xml' -File -ErrorAction SilentlyContinue | ForEach-Object { $_.Name } | Sort-Object)
    if ($files.Count -eq 0) {
        $rec = New-ApimPolicyCheckRecord -Status 'fail' -Script $rel -Message 'no *.policy.xml in Demo/src/agents/build/out/policies: run python -B Demo/src/agents/build/build.py first (owner developer)'
        $null = Write-SkelEvidence -Name 'apim-policy-check' -Object $rec
        return $rec
    }
    if (-not $SubscriptionId) { $SubscriptionId = if ($env:AZURE_SUBSCRIPTION_ID) { $env:AZURE_SUBSCRIPTION_ID } else { [string]$script:DemoConst.SubscriptionId } }
    if (-not $Location) { $Location = if ($env:AZURE_LOCATION) { $env:AZURE_LOCATION } else { [string]$script:DemoConst.Location } }
    $argList = @('-NoProfile', '-File', $ScriptPath, '-SubscriptionId', $SubscriptionId, '-Location', $Location, '-PolicyDir', $PolicyDir, '-EnsureProbe', '-EvidencePath', $evPath)
    $passed = @('SubscriptionId', 'Location', 'PolicyDir', 'EnsureProbe', 'EvidencePath')
    Write-Step "APIM policy check (before Gate B): $rel ($($passed -join ', ')); $($files.Count) generated policies; the probe lives in $(Get-SkelPolicyProbeResourceGroup) and is never deleted by the harness"
    try {
        $r = Invoke-SkelNative -File (Get-Process -Id $PID).Path -Arguments $argList -LogName 'apim-policy-check' -WorkingDirectory (Get-DemoRoot)
        $own = $null; try { $own = Read-SkelJson -Path $evPath } catch { $own = $null }
        $lastLines = @($r.Lines | Where-Object { $_ -and $_.Trim() } | Select-Object -Last 3)
        $rec = if ($r.ExitCode -eq 0) { New-ApimPolicyCheckRecord -Status 'pass' -Script $rel -ExitCode 0 -Seconds $r.Seconds -Lines $r.Lines -Parameters $passed -Validate $own -Files $files }
        else { New-ApimPolicyCheckRecord -Status 'fail' -Script $rel -ExitCode $r.ExitCode -Seconds $r.Seconds -Lines $r.Lines -Message ($lastLines -join ' | ') -Parameters $passed -Validate $own -Files $files }
    }
    catch { $rec = New-ApimPolicyCheckRecord -Status 'fail' -Script $rel -Message "could not run: $($_.Exception.GetType().Name)" -Parameters $passed -Files $files }
    $null = Write-SkelEvidence -Name 'apim-policy-check' -Object $rec
    return $rec
}

function Get-SkelGateASubChecks {
    <# Pure. The Gate A sub-checks of GS-01 in their fixed order: first what-if, ARM validate (when the record exists or -HasArmValidate), the what-if guardrails, the APIM policy check (when the record exists or -HasPolicyCheck).
       Shared by the finished GS-01 record (Get-ProvisionSubChecks) and the failed-provision record (DEV-056), so a failure after Gate A keeps what passed at Gate A. #>
    param($First, $ArmValidate = $null, [object[]]$WhatIfGuardrails = @(), $PolicyCheck = $null, [switch]$HasArmValidate, [switch]$HasPolicyCheck)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $subs.Add((New-SubCheck -Name 'first what-if of the real IaC reviewed at the Impactful-Action Gate (evidence written)' -Status $(if ($First) { 'pass' } else { 'blocked' }) -Detail $(if ($First) { "$($First.changeCount) change(s), $($First.noiseCount) known noise, $($First.unexplainedCount) other (creates are expected on a first provision; the resource group and the registry are NoChange since preprovision created them at Gate A, DEV-065)" } else { 'no whatif-first.json' })))
    if ($HasArmValidate -or $ArmValidate) { $subs.Add((New-ArmValidateSubCheck -Record $ArmValidate)) }   # DEV-051: only when the WhatIf phase of this harness version wrote (or should have written) arm-validate.json
    foreach ($g in $WhatIfGuardrails) { $subs.Add($g) }
    if ($HasPolicyCheck -or $PolicyCheck) { $subs.Add((New-ApimPolicyCheckSubCheck -Record $PolicyCheck)) }   # DEV-004
    return @($subs)
}

function Write-SkelGateAFailure {
    <# DEV-051: a failed ARM validate and/or a failed first what-if write a GS-01 `fail` record (as the Provision branch does for azd provision) so the summary shows the failure and its owner, not `not-run`.
       -WhatIfNotRun: the validate ran first (DEV-052) and failed, so the what-if was not started (an `info` row, never a pass).
       DEV-004: -PolicyCheck (the apim-policy-check record) and -WhatIfGuardrails add the later Gate A sub-checks when the what-if finished and the policy check failed. #>
    param([string]$WhatIfError = '', $ArmValidate = $null, [switch]$WhatIfNotRun, $PolicyCheck = $null, [object[]]$WhatIfGuardrails = @())
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $subs.Add((New-ArmValidateSubCheck -Record $ArmValidate))
    $wiName = 'first what-if of the real IaC (az deployment sub what-if)'
    if ($WhatIfNotRun) { $subs.Add((New-SubCheck -Name $wiName -Status 'info' -Detail 'not run: the ARM validate failed first (Gate A stops before the what-if)')) }
    else { $subs.Add((New-SubCheck -Name $wiName -Status $(if ($WhatIfError) { 'fail' } else { 'pass' }) -Detail $(if ($WhatIfError) { (Hide-Secrets $WhatIfError) } else { 'completed' }))) }
    foreach ($g in $WhatIfGuardrails) { $subs.Add($g) }
    $policyFailed = $PolicyCheck -and ([string](Get-Prop $PolicyCheck 'status' '') -eq 'fail')
    if ($PolicyCheck) { $subs.Add((New-ApimPolicyCheckSubCheck -Record $PolicyCheck)) }
    $owner = if ($policyFailed -and -not $WhatIfError -and -not $WhatIfNotRun -and [string](Get-Prop $ArmValidate 'status' '') -ne 'fail') { 'developer (generated MCP policy text: Demo/src/agents/build) or iac-author (probe script Test-ApimPolicies.ps1): out/evidence/apim-policy-check.json, out/logs/apim-policy-check.log' }
             else { 'iac-author (ARM preflight of the real IaC: out/evidence/arm-validate.json, out/logs/arm-validate.log)' }
    return (Write-CheckResult -Id 'GS-01' -SubChecks @($subs) -Owner $owner)
}

function Get-SkelPreprovisionStep {
    <# Pure (DEV-068). preprovision.ps1 EXECUTES its steps in another order than it PLANS them (the principal values come first, the flags last), so the planned step after the last finished one (what
       Get-SkelHookFailure does for postprovision) would name the wrong step. Execution order, the finished-message pattern of each step and how many such lines mean "finished":
       principal values (1), app registrations (3 Created/Updated lines), ENTRA_* values (6), persona users (only when planned), salt (1), group + ACR + ClamAV (1), flags (1).
       The failing step is the first planned step after the last one whose lines are complete. A re-run in which every azd value is unchanged prints no `azd value` line, so the step can read one too early there:
       the error text then decides, which is why the error is always reported next to the step. Returns @{ stepNumber; step } (position and text of the planned line; 0 and '' when the hook printed no plan). #>
    param([string[]]$Plan, [string[]]$Finished)
    $steps = @(
        @{ plan = '^write AZURE_PRINCIPAL_ID'; rx = '^azd values AZURE_PRINCIPAL_ID'; need = 1 },
        @{ plan = '^create or update app registrations'; rx = '^(Created|Updated) app registration'; need = 3 },
        @{ plan = '^write ENTRA_'; rx = '^azd value ENTRA_'; need = 6 },
        @{ plan = '^create or update the 11 persona users'; rx = '(?i)persona users ready|^No new password'; need = 1 },
        @{ plan = '^ensure FOUNDRY_NAME_SALT'; rx = '^azd value FOUNDRY_NAME_SALT'; need = 1 },
        @{ plan = '^create or adopt resource group'; rx = '^ClamAV |^azd value CLAMAV_IMAGE_DIGEST'; need = 1 },
        @{ plan = '^compute APIM_KILLSWITCH_READY'; rx = '^azd value (APIM_KILLSWITCH_READY|OPS_RUNNER_EXISTS)|^preprovision done'; need = 1 })
    $planned = @($Plan | ForEach-Object { [string]$_ })
    if ($planned.Count -eq 0) { return @{ stepNumber = 0; step = '' } }
    $last = -1; $prog = -1
    for ($i = 0; $i -lt $steps.Count; $i++) {
        $n = @(@($Finished) | Where-Object { [string]$_ -match $steps[$i].rx }).Count
        if ($n -ge $steps[$i].need) { $last = $i }
        if ($n -gt 0) { $prog = $i }
    }
    # a step with some but not all of its lines (two of three apps, four of six values) is the step in progress
    $from = if ($prog -gt $last) { $prog } else { $last + 1 }
    for ($i = $from; $i -lt $steps.Count; $i++) {
        for ($k = 0; $k -lt $planned.Count; $k++) { if ($planned[$k] -match $steps[$i].plan) { return @{ stepNumber = ($k + 1); step = $planned[$k] } } }   # a step without a plan line (persona users off) is skipped
    }
    return @{ stepNumber = 0; step = '' }
}

function Get-SkelHookFailure {
    <# Pure (DEV-056). Parses the text of a failed `azd provision` (lines already redacted) for the hook that failed and the step it was in. azd prints `ERROR: failed running (pre|post) hooks: '<hook>' hook failed with exit code: '<n>'`;
       the hook prints `== azd hook: <name> ==`, one `  will  : <step>` line per planned step and one timestamped `[hh:mm:ss] <message>` line per finished step. The failing step is the planned step after the last finished one
       (the finished-step messages of the known hooks are matched to their plan lines by keyword; an unknown message leaves `step` empty and only `lastFinished` and `error` are reported). `error` = the deepest `"message":"..."` of an
       ARM error, else the first indented error line of a PowerShell exception, else the ERROR line. Returns $null when no hook failure is in the text. #>
    param([string[]]$Lines)
    $text = @($Lines | ForEach-Object { [string]$_ })
    $hookLine = @($text | Where-Object { $_ -match "failed running (pre|post) hooks?: '([^']+)' hook failed with exit code: '(\d+)'" }) | Select-Object -First 1
    if (-not $hookLine) { return $null }
    $null = $hookLine -match "failed running (pre|post) hooks?: '([^']+)' hook failed with exit code: '(\d+)'"
    $hook = $Matches[2]; $exit = [int]$Matches[3]
    $start = -1
    for ($i = 0; $i -lt $text.Count; $i++) { if ($text[$i] -match "^==\s*azd hook:\s*$([regex]::Escape($hook))\s*==") { $start = $i } }
    $body = if ($start -ge 0 -and ($start + 1) -le ($text.Count - 1)) { @($text[($start + 1)..($text.Count - 1)]) } else { @() }
    $plan = @($body | Where-Object { $_ -match '^\s*will\s*:\s*(.+)$' } | ForEach-Object { ([regex]::Match($_, '^\s*will\s*:\s*(.+)$')).Groups[1].Value.Trim() })
    $finished = @($body | Where-Object { $_ -match '^\[\d{2}:\d{2}:\d{2}\]\s+(.+)$' } | ForEach-Object { ([regex]::Match($_, '^\[\d{2}:\d{2}:\d{2}\]\s+(.+)$')).Groups[1].Value.Trim() })
    $markers = @(   # finished-step message of postprovision.ps1 -> keyword of its plan line
        @('^blocklist ', 'blocklist'), @('^ClamAV pinned image ', 'clamav'), @('^ops-runner image ', 'ops-runner image'), @('app role assignments in place', 'grant Svc'), @('^SQL ready', 'start the ops-runner'),
        @('^kill switch values', 'six tf-ks'), @('^tf-killswitch-writer assigned', 'assign tf-killswitch-writer'), @('^MCP policies armed|already generated', 'deploy the generated MCP policies'))
    $done = -1
    foreach ($f in $finished) { foreach ($m in $markers) { if ($f -match $m[0]) { for ($k = 0; $k -lt $plan.Count; $k++) { if ($plan[$k] -match [regex]::Escape($m[1]) -and $k -gt $done) { $done = $k; break } } } } }
    $stepNo = if ($plan.Count -gt 0 -and $done -ge 0 -and ($done + 1) -lt $plan.Count) { $done + 2 } elseif ($plan.Count -gt 0 -and $done -lt 0 -and $finished.Count -eq 0) { 1 } else { 0 }
    $step = if ($stepNo -gt 0) { $plan[$stepNo - 1] } else { '' }
    if ($hook -eq 'preprovision') { $pre = Get-SkelPreprovisionStep -Plan $plan -Finished $finished; $stepNo = $pre.stepNumber; $step = $pre.step }   # DEV-068: its execution order is not its plan order
    $msgs = @([regex]::Matches(($text -join "`n"), '"message":"((?:[^"\\]|\\.)*)"') | ForEach-Object { $_.Groups[1].Value })
    $err = if ($msgs.Count -gt 0) { ($msgs[$msgs.Count - 1] -replace '\\"', '"' -replace '\s+', ' ').Trim() }
           else { $e = @($body | Where-Object { $_ -match '^\s*\|\s+\S' -and $_ -notmatch '~~~' } | ForEach-Object { ($_ -replace '^\s*\|\s+', '').Trim() }) | Select-Object -First 1; if ($e) { $e } else { ($hookLine -replace '^\s*ERROR:\s*', '').Trim() } }
    $corr = [regex]::Match(($text -join "`n"), '(?i)correlation id:?\s*([0-9a-f-]{36})')
    $cut = { param($s, $n) if ($s.Length -gt $n) { $s.Substring(0, $n - 3) + '...' } else { $s } }
    return @{ hook = $hook; exitCode = $exit; stepNumber = $stepNo; step = (& $cut $step 200); plannedSteps = $plan.Count; lastFinished = $(if ($finished.Count) { (& $cut $finished[$finished.Count - 1] 200) } else { '' }); error = (& $cut $err 400); correlationId = $(if ($corr.Success) { $corr.Groups[1].Value } else { '' }) }
}

function Format-SkelHookFailure {
    <# Pure. One sentence for the GS-01 detail. #>
    param($Failure)
    if (-not $Failure) { return '' }
    $where = if ($Failure.step) { "step $($Failure.stepNumber) of $($Failure.plannedSteps) ('$($Failure.step)')" } else { 'a step the harness could not match to the hook plan' }
    $after = if ($Failure.lastFinished) { "; last finished: '$($Failure.lastFinished)'" } else { '' }
    $corr = if ($Failure.correlationId) { "; correlation $($Failure.correlationId)" } else { '' }
    return "hook '$($Failure.hook)' failed (exit $($Failure.exitCode)) at $where$after; error: $($Failure.error)$corr"
}

function Write-SkelProvisionFailure {
    <# DEV-056: a failed provision writes GS-01 `fail` and KEEPS the Gate A sub-checks that passed (ARM validate, first what-if, what-if guardrails, APIM policy check) from out/evidence, then the failed
       `azd provision` sub-check that names the failing hook step (out/evidence/azd-provision.json `hookFailure`, written by Invoke-SkelProvision). Before this, only the single `azd provision` sub-check survived.
       DEV-068: -BeforeGateA -HookFailure -FailedName write the same record for a hook that failed BEFORE Gate A finished (the preprovision hook of the WhatIf phase): the Gate A sub-checks are not read from out/evidence
       (a record of an earlier run would pose as this run's), the first what-if is `blocked`, and the failed sub-check is the hook. #>
    param([Parameter(Mandatory)][string]$Message, [string]$ProvisionEvidence = 'azd-provision', [switch]$BeforeGateA, $HookFailure = $null, [string]$FailedName = '')
    if (-not $FailedName) { $FailedName = "azd provision completed with demoWarm=$(if (Test-SkelDemoWarm) { 'true' } else { 'false' })" }
    $ev = Get-SkelDir 'evidence'
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    if ($BeforeGateA) {
        $hf = $HookFailure
        foreach ($s in (Get-SkelGateASubChecks -First $null)) { $subs.Add($s) }
    }
    else {
        $first = Read-SkelJson -Path (Join-Path $ev 'whatif-first.json')
        $av = Read-SkelJson -Path (Join-Path $ev 'arm-validate.json')
        $pc = Read-SkelJson -Path (Join-Path $ev 'apim-policy-check.json')
        $wg = Read-SkelJson -Path (Join-Path $ev 'whatif-guardrails.json')
        $guard = @(if ($wg) { @($wg.subChecks | ForEach-Object { New-SubCheck -Name $_.name -Status $_.status -Detail $_.detail }) })
        $pe = Read-SkelJson -Path (Join-Path $ev "$ProvisionEvidence.json")
        $hf = if ($HookFailure) { $HookFailure } elseif ($pe) { Get-Prop $pe 'hookFailure' $null } else { $null }
        foreach ($s in (Get-SkelGateASubChecks -First $first -ArmValidate $av -WhatIfGuardrails $guard -PolicyCheck $pc -HasArmValidate -HasPolicyCheck)) { $subs.Add($s) }
    }
    $detail = Hide-Secrets $Message
    if ($hf) { $detail = "$(Format-SkelHookFailure -Failure $hf). $detail" }
    $subs.Add((New-SubCheck -Name $FailedName -Status 'fail' -Detail $detail -Evidence $(if ($hf) { @{ hookFailure = $hf } } else { $null })))
    $owner = if ($hf) { "iac-author or developer (hooks: $($hf.hook)); out/logs/$ProvisionEvidence.log" } else { "iac-author or developer (hooks); out/logs/$ProvisionEvidence.log" }
    if ($BeforeGateA) { $owner = $(if ($hf) { "iac-author or developer (hook: $($hf.hook), run by the WhatIf phase at Gate A); see the console output above" } else { 'iac-author or developer (preprovision hook, run by the WhatIf phase at Gate A)' }) }
    return (Write-CheckResult -Id 'GS-01' -SubChecks @($subs) -Owner $owner)
}

function Get-SkelHookExceptionFailure {
    <# Pure (DEV-068). The hook failure of a hook script that ran IN-PROCESS (the WhatIf phase runs preprovision.ps1 itself, not through azd): the console lines it printed (`== azd hook: <name> ==`, `  will  : <step>`,
       `[hh:mm:ss] <finished step>`) and the exception message are shaped like the text of a failed azd hook and parsed by Get-SkelHookFailure, so the record names the hook, the step and the error exactly as the
       provision record does. Never $null: when nothing can be parsed the hook, the message and an empty step are returned. #>
    param([Parameter(Mandatory)][string]$Hook, [Parameter(Mandatory)][AllowEmptyString()][string]$Message, [string[]]$Lines = @())
    $msg = Hide-Secrets $Message
    $err = @(([string]$msg -split "`r?`n") | Where-Object { $_.Trim() } | ForEach-Object { "     | $($_.Trim())" })
    $clean = @(@($Lines) | ForEach-Object { Hide-Secrets ([string]$_) })
    if (-not @($clean | Where-Object { $_ -match "^==\s*azd hook:\s*$([regex]::Escape($Hook))\s*==" })) { $clean = @("== azd hook: $Hook ==") + $clean }   # a hook that threw before it printed its plan still has a body for the parser
    $text = $clean + $err + "ERROR: failed running pre hooks: '$Hook' hook failed with exit code: '1'"
    $hf = Get-SkelHookFailure -Lines $text
    if ($hf) { return $hf }
    return @{ hook = $Hook; exitCode = 1; stepNumber = 0; step = ''; plannedSteps = 0; lastFinished = ''; error = $msg; correlationId = '' }
}

function Write-SkelPreprovisionFailure {
    <# DEV-068: a failed preprovision hook (WhatIf phase, Gate A) writes GS-01 `fail` with the hook, the step and the error. An earlier run: the hook threw on a fresh estate and the summary showed GS-01 `not-run`. #>
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Message, [string[]]$Lines = @())
    $hf = Get-SkelHookExceptionFailure -Hook 'preprovision' -Message $Message -Lines $Lines
    return (Write-SkelProvisionFailure -Message $(if ($Message) { $Message } else { 'preprovision failed without a message' }) -BeforeGateA -HookFailure $hf -FailedName 'preprovision hook completed (Entra apps, FOUNDRY_NAME_SALT, resource group, estate ACR, pinned ClamAV import)')
}

function Invoke-SkelPreprovision {
    <# DEV-068: runs the preprovision hook in-process (as the WhatIf phase always did) and, when it throws, writes the GS-01 `fail` record (hook, step, error) BEFORE the exception goes on, so the run stops exactly as before
       and the summary shows the failure and its owner instead of `not-run`. The hook's console lines are collected through -InformationVariable (Write-Host still prints them). -HookScript is for the tests. #>
    param([Parameter(Mandatory)][string]$Environment, [string]$HookScript = (Join-Path $PSScriptRoot '../../hooks/preprovision.ps1'))
    $info = $null
    try { & $HookScript -EnvironmentName $Environment -InformationVariable info }
    catch {
        $original = $_
        try {
            $lines = @(@($info) | Where-Object { $null -ne $_ } | ForEach-Object { $m = $_.MessageData; if ($null -ne $m -and $m.PSObject.Properties['Message']) { [string]$m.Message } else { [string]$m } })
            $null = Write-SkelPreprovisionFailure -Message $original.Exception.Message -Lines $lines
        }
        catch { Write-Warn "The GS-01 record of the failed preprovision hook could not be written: $($_.Exception.Message)" }
        throw $original
    }
}

function Format-WhatIfSummary {
    <# Console summary for the Impactful-Action Gate: what will be created, the slow and the costly resources, the cost line. #>
    param([Parameter(Mandatory)]$WhatIf)
    $creates = @($WhatIf.Rows | Where-Object { $_.changeType -eq 'Create' })
    $counts = @{}
    foreach ($c in $creates) { $counts[$c.type] = 1 + [int]($counts[$c.type] ?? 0) }
    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add("what-if: $($WhatIf.Rows.Count) change(s): $($creates.Count) create, $(@($WhatIf.Rows | Where-Object { $_.changeType -eq 'Modify' }).Count) modify, $(@($WhatIf.Rows | Where-Object { $_.changeType -eq 'Delete' }).Count) delete.")
    foreach ($k in ($counts.Keys | Sort-Object { -$counts[$_] } | Select-Object -First 14)) { $lines.Add(("  create {0,3} x {1}" -f $counts[$k], $k)) }
    # DEV-022: modules the what-if did NOT evaluate are not "reviewed": they are listed by name at the gate, and their guardrails are verified on the live estate only
    $diag = Get-Prop $WhatIf 'Diagnostics' $null
    if ($diag -and $diag.count -gt 0) {
        $codes = (@($diag.byCode.Keys) | ForEach-Object { "$_ x $($diag.byCode[$_])" }) -join ', '
        $lines.Add("WARNING: the what-if returned $($diag.count) diagnostic(s) ($codes).")
        if ($diag.skippedCount -gt 0) { $lines.Add("WARNING: $(@($diag.skippedModules).Count) module(s) were NOT evaluated and are NOT reviewed by this preview (reference() or runtime values in their parameters): $($diag.skippedModules -join ', ').") }
        $exp = Get-WhatIfExpectedSkippedModules -Diagnostics $diag
        foreach ($m in @($exp.expected)) { $lines.Add("expected: module '$m' is not evaluated ($($exp.reasons[$m]))") }
        if ($diag.potentialChangeCount -gt 0) { $lines.Add("WARNING: $($diag.potentialChangeCount) potential change(s) the what-if could not rule out (potentialChanges).") }
    }
    $lines.Add('slow: API Management Developer (30 to 60 minutes to create), private endpoints and DNS zones, Container Apps environment (VNet-integrated).')
    $lines.Add('cost: APIM Developer about USD 48 per month while it exists, SQL serverless 0.5 to 2 vCore with auto-pause, two gpt-5.1 GlobalStandard deployments (pay per token), private endpoints; the skeleton ends with teardown. Budget USD 300 with alerts.')
    return @($lines)
}

# ---------------------------------------------------------------------------------------------------------------
# Provision, live values
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelProvisionArguments {
    <# Pure. -NoState (DEV-043): without it azd compares the template with the last deployment ("Skipped: Didn't find new changes") and does NOT run ARM again, so a "no re-arm on re-provision" check would
       prove the postprovision hook only. `--no-state` makes azd run the ARM deployment for real. #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$NoState)
    $a = @('provision', '--environment', $Environment, '--no-prompt')
    if ($NoState) { $a += '--no-state' }
    return $a
}

function Invoke-SkelProvision {
    param([Parameter(Mandatory)][string]$Environment, [string]$LogName = 'azd-provision', [switch]$NoState)
    # DEV-090: the same approved provision is repeated (at most twice, after 60 s and 120 s) when it failed with a TRANSIENT platform error (API Management ServiceLocked, a throttle, a 503 / 5xx); every hook is idempotent
    $r = Invoke-SkelNativeRetry -File 'azd' -Arguments (Get-SkelProvisionArguments -Environment $Environment -NoState:$NoState) -LogName $LogName -WorkingDirectory (Get-DemoRoot)
    $rec = [ordered]@{ environment = $Environment; exitCode = $r.ExitCode; noState = [bool]$NoState; minutes = (Format-Inv ($r.Seconds / 60) '0.0'); log = "out/logs/$LogName.log"; capturedUtc = (Get-SkelStamp); transientRetries = [int]$r.Retries; demoWarm = $(if (Test-SkelDemoWarm) { 'true' } else { 'false' }) }
    # DEV-056: a failed run names the hook and the step it failed in (parsed from the azd output; redacted text only), in the evidence and in the message
    $hook = $null
    if ($r.ExitCode -ne 0) { $hook = Get-SkelHookFailure -Lines $r.Lines; if ($hook) { $rec.hookFailure = $hook } }
    $null = Write-SkelEvidence -Name $LogName -Object $rec
    if ($r.ExitCode -ne 0) { throw "azd provision failed (exit $($r.ExitCode))$(if ($hook) { ': ' + (Format-SkelHookFailure -Failure $hook) }); see Demo/scripts/skeleton/out/logs/$LogName.log. Fix the cause and re-run the phase: every hook is idempotent." }
    return $rec
}

function Get-SkelEstateResources {
    <# All resources of the group: id, name, type (lower case), sku. One listing, follows nextLink. #>
    param([Parameter(Mandatory)][string]$ResourceGroup)
    $url = "https://management.azure.com/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/resources?api-version=2021-04-01"
    $all = [System.Collections.Generic.List[object]]::new()
    for ($i = 0; $i -lt 20 -and $url; $i++) {
        $r = Invoke-AzRest -Method GET -Url $url
        foreach ($x in @(Get-Prop $r 'value' @())) { $all.Add([pscustomobject]@{ id = [string]$x.id; name = [string]$x.name; type = ([string]$x.type).ToLowerInvariant(); sku = (Get-Prop $x 'sku') }) }
        $url = [string](Get-Prop $r 'nextLink' '')
    }
    return @($all)
}

function Get-SkelLiveApiVersions {
    return @{
        'microsoft.sql/servers' = '2023-08-01'; 'microsoft.sql/servers/databases' = '2023-08-01'; 'microsoft.app/containerapps' = '2025-07-01'; 'microsoft.operationalinsights/workspaces' = '2023-09-01'
        'microsoft.apimanagement/service' = '2024-05-01'; 'microsoft.cognitiveservices/accounts' = '2025-06-01'; 'microsoft.cognitiveservices/accounts/deployments' = '2025-06-01'
        'microsoft.containerregistry/registries' = '2023-07-01'; 'microsoft.keyvault/vaults' = '2023-07-01'; 'microsoft.storage/storageaccounts' = '2023-05-01'; 'microsoft.durabletask/schedulers' = '2025-11-01'
    }
}

function Test-SkelLiveGuardrails {
    <# The same facts as the what-if table, read from the live estate (the authoritative result of GS-01). Container Apps: all eight; model deployments: both. #>
    param([Parameter(Mandatory)][string]$Environment)
    $rg = Get-DemoResourceGroup -Environment $Environment
    $res = Get-SkelEstateResources -ResourceGroup $rg
    $api = Get-SkelLiveApiVersions
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $evidence = [ordered]@{}
    $warmNow = Test-SkelDemoWarm
    foreach ($g in (Get-WhatIfGuardrailTable)) {
        $found = @($res | Where-Object { $_.type -match $g.type })
        if ($g.type -match 'databases') { $found = @(Get-SkelSqlDatabases -ResourceGroup $rg | Where-Object { $_.name -ne 'master' }) }
        if ($g.type -match 'accounts/deployments') { $found = @(Get-SkelModelDeployments -ResourceGroup $rg -Resources $res) }
        if ($g.type -match 'budgets') { $found = @(Get-SkelBudgets -Environment $Environment) }
        # DEV-023: the generic listing returns sku: null for a scheduler; the resource GET holds properties.sku.name (live: Consumption)
        if ($g.type -match 'schedulers') { $found = @($res | Where-Object { $_.type -eq 'microsoft.durabletask/schedulers' } | ForEach-Object { [pscustomobject]@{ id = $_.id; name = $_.name; type = $_.type } }) }
        if ($found.Count -eq 0) { $subs.Add((New-SubCheck -Name "live:$($g.name)" -Status 'fail' -Detail "no resource of type $($g.type) found in $rg")); continue }
        foreach ($m in $found) {
            $body = if ($m.PSObject.Properties['body']) { $m.body } else {
                $t = $m.type; $v = $api[$t]
                if (-not $v) { $null } else { $b = Invoke-Arm -Method GET -IdPath $m.id -ApiVersion $v -AllowFail; if (Test-AzFailed $b) { $null } else { $b } }
            }
            if ($null -eq $body) { $subs.Add((New-SubCheck -Name "live:$($g.name)" -Status 'blocked' -Detail "could not read $($m.name)")); continue }
            $expect = Get-SkelGuardrailExpect -Row $g -ResourceId ([string](Get-Prop $m 'id' '')) -Warm $warmNow
            $r = Test-GuardrailValue -Resource $body -Path $g.path -Expect $expect
            $subs.Add((New-SubCheck -Name "live:$($g.name)" -Status $(if ($r -eq 'pass') { 'pass' } else { 'fail' }) -Detail "$($m.name): $($g.path) expected $expect, $(if ($r -eq 'absent') { 'property absent' } else { 'read from ARM' })" -Evidence @{ resource = $m.name; path = $g.path; expected = $expect; result = $r }))
        }
    }
    return @($subs)
}

function Get-FoundryRaiSubChecks {
    <# Pure (DEV-052). What the what-if can no longer preview (module foundry-rai): the two RAI policies and the two model deployments, read live. `Policies` = items of GET <account>/raiPolicies, `Deployments` =
       items of GET <account>/deployments (null = the read failed -> `blocked`, never a pass). Names, capacity and the blocklist NAME only (no secret). Expected (Demo/infra/modules/ai/foundry-rai.bicep):
         raiPolicies rai-tf-strict and rai-tf-strict-outbound; the outbound one lists the blocklist `bl-tipping-off` in properties.customBlocklists;
         deployments gpt-51-general (raiPolicyName rai-tf-strict) and gpt-51-exam (raiPolicyName rai-tf-strict-outbound) (DEV-095; names, models and versions from $script:SkelModelDeployments), sku GlobalStandard,
         model gpt-5.1 2025-11-13, capacity = MODEL_CAPACITY_GENERAL / _EXAM (default 500 / 250). Other deployments of the account (for example the GPT-6-sol ones of the DEV-094 trial, left by incremental mode until the deployer
         deletes them) are ignored here. #>
    param($Policies, $Deployments, [int]$CapacityGeneral = 500, [int]$CapacityExam = 250, [string]$BlocklistName = 'bl-tipping-off')
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $pol = @{}; foreach ($p in @($Policies)) { if ($null -ne $p) { $pol[[string](Get-Prop $p 'name' '')] = $p } }
    $dep = @{}; foreach ($d in @($Deployments)) { if ($null -ne $d) { $dep[[string](Get-Prop $d 'name' '')] = $d } }
    foreach ($n in @('rai-tf-strict', 'rai-tf-strict-outbound')) {
        $nm = "live:foundry-rai policy $n exists"
        if ($null -eq $Policies) { $subs.Add((New-SubCheck -Name $nm -Status 'blocked' -Detail 'could not read raiPolicies of the Foundry account')); continue }
        $subs.Add((New-SubCheck -Name $nm -Status $(if ($pol.ContainsKey($n)) { 'pass' } else { 'fail' }) -Detail $(if ($pol.ContainsKey($n)) { 'present' } else { "absent (the foundry-rai deployment did not create it; owner iac-author)" }) -Evidence @{ policy = $n }))
    }
    if ($null -ne $Policies -and $pol.ContainsKey('rai-tf-strict-outbound')) {
        $lists = @(@(Get-Prop (Get-Prop $pol['rai-tf-strict-outbound'] 'properties' @{}) 'customBlocklists' @()) | Where-Object { $_ } | ForEach-Object { [string](Get-Prop $_ 'blocklistName' '') })
        $subs.Add((New-SubCheck -Name "live:foundry-rai policy rai-tf-strict-outbound references blocklist $BlocklistName" -Status $(if ($lists -contains $BlocklistName) { 'pass' } else { 'fail' }) -Detail "customBlocklists: $(if ($lists.Count) { $lists -join ', ' } else { 'none' })" -Evidence @{ policy = 'rai-tf-strict-outbound'; expected = $BlocklistName; found = $lists }))
    }
    foreach ($e in @(@((Get-SkelModelDeployment -Role General), $CapacityGeneral), @((Get-SkelModelDeployment -Role Exam), $CapacityExam))) {
        $spec = $e[0]; $n = $spec.Deployment; $nm = "live:foundry-rai deployment $n (model $($spec.Model) $($spec.Version), policy $($spec.RaiPolicy), GlobalStandard, capacity $($e[1]))"
        if ($null -eq $Deployments) { $subs.Add((New-SubCheck -Name $nm -Status 'blocked' -Detail 'could not read the deployments of the Foundry account')); continue }
        if (-not $dep.ContainsKey($n)) { $subs.Add((New-SubCheck -Name $nm -Status 'fail' -Detail 'deployment absent (the foundry-rai deployment did not create it; owner iac-author)' -Evidence @{ deployment = $n })); continue }
        $d = $dep[$n]; $sku = Get-Prop $d 'sku' @{}; $props = Get-Prop $d 'properties' @{}; $mdl = Get-Prop $props 'model' @{}
        $cap = Get-Prop $sku 'capacity' $null; $skuName = [string](Get-Prop $sku 'name' ''); $rai = [string](Get-Prop $props 'raiPolicyName' '')
        $mName = [string](Get-Prop $mdl 'name' ''); $mVer = [string](Get-Prop $mdl 'version' '')
        $ok = ($skuName -eq 'GlobalStandard') -and ($null -ne $cap) -and ([int]$cap -eq [int]$e[1]) -and ($rai -eq $spec.RaiPolicy) -and ($mName -eq $spec.Model) -and ($mVer -eq $spec.Version)
        $subs.Add((New-SubCheck -Name $nm -Status $(if ($ok) { 'pass' } else { 'fail' }) -Detail "model $mName $mVer, sku $skuName, capacity $cap, raiPolicyName $rai" -Evidence @{ deployment = $n; model = $mName; version = $mVer; sku = $skuName; capacity = $cap; raiPolicyName = $rai; expectedModel = $spec.Model; expectedVersion = $spec.Version; expectedCapacity = $e[1]; expectedPolicy = $spec.RaiPolicy }))
    }
    return @($subs)
}

function Test-SkelLiveFoundryRai {
    <# DEV-052: the live read of module foundry-rai (DEV-049; the Template-level what-if previews it since DEV-053, this reads the real estate): both RAI policies (with the blocklist reference of the outbound one) and both model deployments with their capacity.
       ARM GETs only (control plane, the same two list calls the live guardrails and the postprovision hook use). Capacity expectation = MODEL_CAPACITY_GENERAL / _EXAM of the azd environment (default 500 / 250). #>
    param([Parameter(Mandatory)][string]$Environment)
    $rg = Get-DemoResourceGroup -Environment $Environment
    $res = Get-SkelEstateResources -ResourceGroup $rg
    $acct = @($res | Where-Object { $_.type -eq 'microsoft.cognitiveservices/accounts' }) | Select-Object -First 1
    if (-not $acct) { return @(New-SubCheck -Name 'live:foundry-rai policies and deployments' -Status 'fail' -Detail "no Cognitive Services account found in $rg") }
    $api = Get-SkelFoundryRaiApiVersion
    $pl = Invoke-Arm -Method GET -IdPath "$($acct.id)/raiPolicies" -ApiVersion $api -AllowFail
    $dl = Invoke-Arm -Method GET -IdPath "$($acct.id)/deployments" -ApiVersion $api -AllowFail
    $pols = if (Test-AzFailed $pl) { $null } else { @(Get-Prop $pl 'value' @()) }
    $deps = if (Test-AzFailed $dl) { $null } else { @(Get-Prop $dl 'value' @()) }
    $capDefault = Get-SkelModelCapacity
    return @(Get-FoundryRaiSubChecks -Policies $pols -Deployments $deps -CapacityGeneral ([int](Get-EnvValue -Name 'MODEL_CAPACITY_GENERAL' -Default ([string]$capDefault.General))) -CapacityExam ([int](Get-EnvValue -Name 'MODEL_CAPACITY_EXAM' -Default ([string]$capDefault.Exam))))
}

function Get-SkelFoundryRaiApiVersion { return '2025-06-01' }   # the API version foundry-rai.bicep and foundry-blocklist.bicep use (also Get-SkelModelDeployments)

function Get-SkelSqlDatabases {
    param([Parameter(Mandatory)][string]$ResourceGroup)
    $server = (Get-EnvValue -Name 'SQL_SERVER_FQDN' -Required).Split('.')[0]
    $db = Get-EnvValue -Name 'SQL_DATABASE' -Required
    $id = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.Sql/servers/$server/databases/$db"
    $b = Invoke-Arm -Method GET -IdPath $id -ApiVersion '2023-08-01' -AllowFail
    if (Test-AzFailed $b) { return @() }
    return @([pscustomobject]@{ id = $id; name = $db; body = $b })
}

function Get-SkelModelDeployments {
    param([Parameter(Mandatory)][string]$ResourceGroup, [object[]]$Resources)
    $acct = @($Resources | Where-Object { $_.type -eq 'microsoft.cognitiveservices/accounts' }) | Select-Object -First 1
    if (-not $acct) { return @() }
    $l = Invoke-Arm -Method GET -IdPath "$($acct.id)/deployments" -ApiVersion '2025-06-01' -AllowFail
    if (Test-AzFailed $l) { return @() }
    $names = @((Get-SkelModelDeployment -Role General).Deployment, (Get-SkelModelDeployment -Role Exam).Deployment)   # DEV-094: exactly the estate's two deployments (a leftover GPT-6-sol deployment of the DEV-094 trial is not a guardrail row, DEV-095)
    return @(@(Get-Prop $l 'value' @()) | Where-Object { $names -contains ([string]$_.name) } | ForEach-Object { [pscustomobject]@{ id = [string]$_.id; name = [string]$_.name; body = $_ } })
}

function Get-SkelBudgets {
    param([Parameter(Mandatory)][string]$Environment)
    $l = Invoke-AzRest -Method GET -Url "https://management.azure.com/subscriptions/$($script:DemoConst.SubscriptionId)/providers/Microsoft.Consumption/budgets?api-version=2023-05-01" -AllowFail
    if (Test-AzFailed $l) { return @() }
    return @(@(Get-Prop $l 'value' @()) | Where-Object { ([string]$_.name).StartsWith("budget-cs22demo-$Environment") } | ForEach-Object { [pscustomobject]@{ id = [string]$_.id; name = [string]$_.name; body = $_ } })
}

# ---------------------------------------------------------------------------------------------------------------
# Deploy: package proof, azd deploy, fallback
# ---------------------------------------------------------------------------------------------------------------
function Test-ZipEntries {
    <# Pure over a zip file: which of the required entries are missing (names compared with `/` and case-sensitively, as the Python worker does). #>
    param([Parameter(Mandatory)][string]$ZipPath, [string[]]$Required = $script:RequiredPackageEntries)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $names = @($z.Entries | ForEach-Object { $_.FullName.Replace('\', '/') })
        $missing = @($Required | Where-Object { $r = $_; -not ($names | Where-Object { $_ -ceq $r -or $_.EndsWith("/$r", [StringComparison]::Ordinal) }) })
        return @{ entries = $names.Count; missing = $missing; ok = ($missing.Count -eq 0) }
    }
    finally { $z.Dispose() }
}

function Test-SkelWorkflowPackage {
    <# Plan note of the implementation: does `azd package workflow` carry the git-ignored tfdemo_common/? Vendors first (the same two commands the predeploy hook runs), then packages and looks inside. #>
    param([Parameter(Mandatory)][string]$Environment)
    $py = Get-SkelPython
    $root = Get-DemoRoot
    foreach ($a in @(@('./src/workflow/build/vendor_common.py'), @('./src/workflow/build/sync_agent_assets.py', '--check'))) {
        $r = Invoke-SkelNative -File $py -Arguments (@('-B') + $a) -LogName 'workflow-vendor' -WorkingDirectory $root -Quiet
        if ($r.ExitCode -ne 0) { return @{ ok = $false; reason = "$($a[0]) failed (exit $($r.ExitCode))"; missing = @(); entries = 0 } }
    }
    $zip = Join-Path $root '.build/skeleton/azd-workflow.zip'
    New-Item -ItemType Directory -Force -Path (Split-Path $zip -Parent) | Out-Null
    if (Test-Path $zip) { Remove-Item $zip -Force }
    $p = Invoke-SkelNative -File 'azd' -Arguments @('package', 'workflow', '--environment', $Environment, '--output-path', $zip) -LogName 'azd-package-workflow' -WorkingDirectory $root -Quiet
    if ($p.ExitCode -ne 0 -or -not (Test-Path $zip)) { return @{ ok = $false; reason = "azd package workflow failed (exit $($p.ExitCode))"; missing = @(); entries = 0 } }
    $t = Test-ZipEntries -ZipPath $zip
    return @{ ok = $t.ok; reason = $(if ($t.ok) { '' } else { "missing from the azd package: $($t.missing -join ', ')" }); missing = $t.missing; entries = $t.entries; zipSha256 = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant() }
}

function Get-SkelDeployFailureKind {
    <# Pure (DEV-041). `azd deploy <service>` exited non-zero: was it the PACKAGE (build or deployment failed: nothing deployed) or only a HOOK (the service deployed, "<service>: Done", and a post hook then failed:
       "failed running post hooks")? azd prints English whatever the locale. A hook-only failure must NOT trigger the config-zip fallback (it would overwrite the Oryx-built package that was just deployed);
       the hook is re-run instead. Returns 'hook' | 'package'. #>
    # DEV-063: azd output has blank lines; a Mandatory [string[]] rejects empty-string elements, so the parameter allows them (and null / an empty collection: no output at all is a 'package' failure)
    param([Parameter(Mandatory)][AllowNull()][AllowEmptyCollection()][AllowEmptyString()][string[]]$Lines, [Parameter(Mandatory)][string]$Service)
    $text = (@($Lines | Where-Object { $null -ne $_ }) -join "`n")
    $svc = [regex]::Escape($Service)
    $deployed = ($text -match "(?im)(\bDone:\s*Deploying service $svc\b|^\s*$svc\s*:\s*Done\b|\(.{0,3}\)\s*Done:\s*Deploying service $svc\b)")
    $hook = ($text -match '(?i)failed running post ?hooks?|error running postdeploy hook|postdeploy hook (failed|error)')
    if ($deployed -and $hook) { return 'hook' }
    return 'package'
}

function Invoke-SkelPostdeployRerun {
    <# Re-runs the postdeploy hook alone (agents, connections) after a hook-only failure of `azd deploy workflow`. Idempotent by design (hash and identity checks). Returns @{ ExitCode; Lines; Seconds }. #>
    param([Parameter(Mandatory)][string]$Environment)
    $root = Get-DemoRoot
    return (Invoke-SkelNative -File 'pwsh' -Arguments @('-NoProfile', '-File', (Join-Path $root 'scripts/hooks/postdeploy.ps1'), '-EnvironmentName', $Environment) -LogName 'azd-deploy-workflow-postdeploy-rerun' -WorkingDirectory $root)
}

function Invoke-SkelDeploy {
    <# azd deploy of the three skeleton-slice services. workflow first: the postdeploy hook waits for the Function health route and then deploys the agent (DEMO_AGENTS=extraction). If the azd package
       lacks tfdemo_common (or azd deploy of workflow fails and -AllowFallback is set) the config-zip fallback runs. Returns the deploy record.
       Reuse mode: -Services limits the deploy to the services whose source changed since their last recorded deploy (an empty list = all three, the default). #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$AllowFallback, [string[]]$Services = @())
    $root = Get-DemoRoot
    $Services = @($Services | Where-Object { $_ })   # DEV-080: $null (an unrolled empty array from a caller) means "none listed" like @(): all three services, never none
    $selected = @($script:SkeletonServices | Where-Object { @($Services).Count -eq 0 -or $_ -in $Services })
    $rec = [ordered]@{ environment = $Environment; services = @(); workflowPath = ''; package = $null; capturedUtc = (Get-SkelStamp); selectedServices = @($selected); partial = (@($selected).Count -lt @($script:SkeletonServices).Count) }
    $pkg = if ('workflow' -in $selected) { Test-SkelWorkflowPackage -Environment $Environment } else { $null }
    $rec.package = $pkg
    $useFallback = ($null -ne $pkg) -and -not $pkg.ok
    # DEV-088: azd runs the PROJECT-level postdeploy hook after every `azd deploy <service>`; with three services it ran three times (the agent deployment, about 2 minutes each, found nothing to change twice). The postdeploy hook
    # defers itself (DEMO_DEFER_POSTDEPLOY=true) for every azd deploy but the last one of this call, so the health wait and the agent deployment run once, after the last service is out.
    $azdServices = @($selected | Where-Object { -not ($_ -eq 'workflow' -and $useFallback) })
    $lastAzd = if ($azdServices.Count -gt 0) { [string]$azdServices[-1] } else { '' }
    foreach ($svc in $selected) {
        if ($svc -eq 'workflow' -and $useFallback) {
            if (-not $AllowFallback) { throw "The azd package of the workflow does not contain the vendored common code ($($pkg.reason)). Re-run with -AllowFallback to use build_package.py and Publish-WorkflowPackage.ps1 (config-zip), or fix the packaging first." }
            Write-Warn "azd package check failed ($($pkg.reason)): using the config-zip fallback for the workflow."
            Invoke-SkelWorkflowFallback -Environment $Environment
            $rec.workflowPath = 'config-zip fallback (build_package.py + Publish-WorkflowPackage.ps1)'
            $rec.services += @(@{ service = $svc; exitCode = 0; minutes = ''; path = 'fallback' })
            continue
        }
        $deferHook = ($svc -ne $lastAzd)
        $r = Invoke-SkelNativeRetry -File 'azd' -Arguments @('deploy', $svc, '--environment', $Environment, '--no-prompt') -LogName "azd-deploy-$svc" -WorkingDirectory $root -Environment $(if ($deferHook) { @{ DEMO_DEFER_POSTDEPLOY = 'true' } } else { @{} })
        $rec.services += @(@{ service = $svc; exitCode = $r.ExitCode; minutes = (Format-Inv ($r.Seconds / 60) '0.0'); path = 'azd'; postdeployDeferred = $deferHook; transientRetries = [int]$r.Retries })
        if ($r.ExitCode -ne 0 -and (Get-SkelDeployFailureKind -Lines @($r.Lines) -Service $svc) -eq 'hook') {
            # DEV-041: the service IS deployed; only a post hook failed (for example "Project not found" right after provisioning). Re-run the hook, do not re-publish the package.
            Write-Warn "azd deploy ${svc}: the package was deployed and only the postdeploy hook failed. Re-running the hook (no config-zip fallback)."
            $h = Invoke-SkelPostdeployRerun -Environment $Environment
            $rec.services[-1].hookRerunExitCode = $h.ExitCode
            if ($h.ExitCode -ne 0) { throw "azd deploy ${svc}: the package was deployed but the postdeploy hook failed twice (exit $($r.ExitCode), re-run exit $($h.ExitCode)); see out/logs/azd-deploy-$svc.log and azd-deploy-workflow-postdeploy-rerun.log. The package is NOT re-published." }
            if ($svc -eq 'workflow' -and -not $rec.workflowPath) { $rec.workflowPath = 'azd deploy (Oryx remote build); postdeploy hook re-run' }
            continue
        }
        if ($r.ExitCode -ne 0) {
            if ($svc -eq 'workflow' -and $AllowFallback) {
                Write-Warn 'azd deploy workflow failed: using the config-zip fallback (never az functionapp deploy).'
                Invoke-SkelWorkflowFallback -Environment $Environment
                $rec.workflowPath = 'config-zip fallback after an azd deploy failure'
                continue
            }
            throw "azd deploy $svc failed (exit $($r.ExitCode)); see out/logs/azd-deploy-$svc.log."
        }
        if ($svc -eq 'workflow' -and -not $rec.workflowPath) { $rec.workflowPath = 'azd deploy (Oryx remote build)' }
    }
    $null = Write-SkelEvidence -Name 'deploy' -Object $rec
    return $rec
}

function Invoke-SkelWorkflowFallback {
    param([Parameter(Mandatory)][string]$Environment)
    $root = Get-DemoRoot
    $zip = Join-Path $root '.build/workflow/workflow.zip'
    $b = Invoke-SkelNative -File (Get-SkelPython) -Arguments @('-B', './src/workflow/build/build_package.py', '--out', $zip) -LogName 'workflow-build-package' -WorkingDirectory $root
    if ($b.ExitCode -ne 0) { throw "build_package.py failed (exit $($b.ExitCode)); uv must be on PATH." }
    & (Join-Path $root 'scripts/hooks/Publish-WorkflowPackage.ps1') -PackagePath $zip -EnvironmentName $Environment
}

function Wait-SkelHealth {
    <# GET the public health routes of the three skeleton apps (Easy Auth excludes them; they touch nothing): 200 within the time limit. Returns @(@{ name; status; seconds }). #>
    param([int]$TimeoutSeconds = 420)
    $targets = [ordered]@{ 'docs-service' = "$((Get-EnvValue -Name 'SERVICE_DOCS_SERVICE_URI' -Required).TrimEnd('/'))/healthz"; 'mcp-adapters' = "$((Get-EnvValue -Name 'SERVICE_MCP_ADAPTERS_URI' -Required).TrimEnd('/'))/healthz"; 'workflow' = "$((Get-EnvValue -Name 'SERVICE_WORKFLOW_URI' -Required).TrimEnd('/'))/api/healthz" }
    $script:lastHealth = 0
    $rows = foreach ($n in $targets.Keys) {
        $sw = [Diagnostics.Stopwatch]::StartNew(); $st = 0
        $ok = Wait-Until -What "$n health" -TimeoutSeconds $TimeoutSeconds -IntervalSeconds 10 -Condition { try { $r = Invoke-WebRequest -Uri $targets[$n] -SkipHttpErrorCheck -TimeoutSec 60; $script:lastHealth = [int]$r.StatusCode; $script:lastHealth -eq 200 } catch { $false } }
        @{ name = $n; status = $(if ($ok) { 200 } else { $script:lastHealth }); seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) }
    }
    return @($rows)
}
