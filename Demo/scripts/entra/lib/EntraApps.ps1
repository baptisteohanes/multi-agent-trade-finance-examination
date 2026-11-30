#requires -Version 7.0
<#
.SYNOPSIS
    App registration definitions and the idempotent create-or-update flow of the CS22 demo. Dot-source after EntraCommon.ps1.
.DESCRIPTION
    Authority: Demo/docs/architecture/interfaces.md section 2 and 3 (identifiers, token version, role member types, appRoleAssignmentRequired) and
    Details section 3 and 10. Where Details says six `Svc.*` roles, interfaces.md (the authority) adds `Svc.BankSystems`: seven roles are created.

    * `tf-workbench-demo`   api://tf-workbench-demo   11 persona roles, member type User only; scope access_as_user; optional claim auth_time; SPA redirect URIs
    * `tf-agent-tools-demo` api://tf-agent-tools-demo 6 Tools.* roles, Application only (role IDs equal the ones generates)
    * `tf-platform-demo`    api://tf-platform-demo    7 Svc.* roles, Application only
    * `tf-demo-smoke`       optional public client; only with -IncludeSmokeClient (dormant: PR-09 showed that MFA refuses the password flow)
    All use token version 2 and `appRoleAssignmentRequired = true` on their service principals. No client secret is created and no Microsoft Graph application
    permission is granted to any workload identity (review panel S F7). Every object carries the marker `cs22-demo:<env>` and is written to the manifest before anything else
    happens to it. Existing objects the demo did not create are never touched: a name clash without the marker aborts.
    G0 lessons applied: D17 `${}` after variables, D14 StrictMode-safe reads, D19 `appRoleAssignmentRequired=true` means a token request fails with invalid_scope until the role
    is granted (hooks grant before they test), and a stable role ID per role value so a re-run PATCH never recreates a role.
#>
Set-StrictMode -Version Latest

$script:ToolsIdBase = 'api://tf-agent-tools-demo'
$script:PlatformIdBase = 'api://tf-platform-demo'
$script:WorkbenchIdBase = 'api://tf-workbench-demo'

function Get-DemoAgentNames { return @('extraction', 'examination', 'sharia', 'screening', 'release', 'supervisor') }

function Get-DemoPersonas {
    <# Details section 10. `short` is the UPN part (tf.<short>@<domain>); the team lead also holds Examiner. #>
    return @(
        @{ short = 'tradeops'; displayName = 'Trade operations officer'; roles = @('TradeOps.Officer'); description = 'Registers presentations, uploads documents, records refusal issuance, attests manual handoff.' }
        @{ short = 'examiner'; displayName = 'Document examiner'; roles = @('Examiner'); description = 'Reviews extracted fields beside the page image, examines, signs gate G1.' }
        @{ short = 'examlead'; displayName = 'Examination team lead'; roles = @('ExamTeamLead', 'Examiner'); description = 'Queue by deadline, escalations, second checker for edited findings.' }
        @{ short = 'headops'; displayName = 'Head of trade operations'; roles = @('HeadTradeOps'); description = 'Queue, KPI, escalation inbox, stop and re-arm of agents.' }
        @{ short = 'sharia'; displayName = 'Sharia board member'; roles = @('ShariaBoard'); description = 'Board memo, gate G2, HSA ruling record.' }
        @{ short = 'compliance'; displayName = 'Compliance officer'; roles = @('Compliance.Officer'); description = 'Compliance view, gate G3 release.' }
        @{ short = 'approver2'; displayName = 'Second approver'; roles = @('SecondApprover'); description = 'Approval view, gate G4.' }
        @{ short = 'payments'; displayName = 'Payments operations officer'; roles = @('PaymentsOps'); description = 'Exception list, approved case, manual release subject to the same checks.' }
        @{ short = 'auditor'; displayName = 'Internal / Sharia auditor'; roles = @('Auditor.ReadOnly'); description = 'Read-only replay and export.' }
        @{ short = 'rm'; displayName = 'Relationship manager'; roles = @('RelationshipManager'); description = 'Neutral status only; never hold, screening or finding detail.' }
        @{ short = 'modelowner'; displayName = 'Model owner'; roles = @('ModelOwner'); description = 'Agent switches and stop.' }
    )
}

function Get-DemoWorkbenchRoleDefs {
    $roles = [ordered]@{}
    foreach ($p in Get-DemoPersonas) { foreach ($r in $p.roles) { if (-not $roles.Contains($r)) { $roles[$r] = $p } } }
    return @($roles.Keys | ForEach-Object {
            $v = $_
            # the display name of a role is the persona that owns it (Examiner is owned by the document examiner, not by the team lead)
            $owner = (Get-DemoPersonas | Where-Object { $_.roles[0] -eq $v } | Select-Object -First 1)
            if (-not $owner) { $owner = $roles[$v] }
            @{ value = $v; displayName = $owner.displayName; description = "Persona role $v of the CS22 demo workbench. $($owner.description)" }
        })
}

function Get-DemoToolsRoleDefs {
    <# Texts equal the ones generates (Demo/src/agents/build/out/identity/tf-agent-tools-demo.app-registration.json). #>
    return @(Get-DemoAgentNames | ForEach-Object {
            $a = $_
            $cap = $a.Substring(0, 1).ToUpperInvariant() + $a.Substring(1)
            @{ value = "Tools.$cap"; displayName = "Tools.$cap"; description = "Lets the managed identity of the Foundry project of tf-$a call the MCP servers of product tf-$a." }
        })
}

function Get-DemoPlatformRoleDefs {
    return @(
        @{ value = 'Svc.Apim'; displayName = 'Svc.Apim'; description = 'API Management (id-apim) calling mcp-adapters.' }
        @{ value = 'Svc.Adapters'; displayName = 'Svc.Adapters'; description = 'mcp-adapters calling docs-service and the simulated bank systems.' }
        @{ value = 'Svc.Workflow'; displayName = 'Svc.Workflow'; description = 'workflow calling approval-service, docs-service and the simulated bank systems.' }
        @{ value = 'Svc.Workbench'; displayName = 'Svc.Workbench'; description = 'workbench calling approval-service, docs-service, the console routes and workflow.' }
        @{ value = 'Svc.Approval'; displayName = 'Svc.Approval'; description = 'Reserved: approval-service calls no other app today.' }
        @{ value = 'Svc.Docs'; displayName = 'Svc.Docs'; description = 'Reserved: docs-service calls no other app today.' }
        @{ value = 'Svc.BankSystems'; displayName = 'Svc.BankSystems'; description = 'The four simulated bank systems calling each other and workflow (interfaces section 3).' }
    )
}

function New-DemoAppRoles {
    <# One role per definition with a stable ID (uuid5 of <idBase>/<value>), so a re-run PATCH keeps every role and never recreates one. #>
    param([Parameter(Mandatory)][hashtable[]]$Definitions, [Parameter(Mandatory)][ValidateSet('User', 'Application')][string]$MemberType, [Parameter(Mandatory)][string]$IdBase)
    return @($Definitions | ForEach-Object {
            @{ allowedMemberTypes = @($MemberType); displayName = $_.displayName; description = $_.description; isEnabled = $true; value = $_.value
                id = (New-DeterministicGuid -Name "$IdBase/$($_.value)") }
        })
}

function Merge-DemoAppRoles {
    <# Desired roles win; an existing role with the same value keeps its existing ID; an existing role the demo no longer lists is kept DISABLED (Graph refuses to drop an enabled role). #>
    param([object[]]$Existing = @(), [Parameter(Mandatory)][object[]]$Desired)
    $merged = [System.Collections.Generic.List[object]]::new()
    $desiredValues = @($Desired | ForEach-Object { $_.value })
    foreach ($d in $Desired) {
        $old = @($Existing | Where-Object { (Get-Prop $_ 'value') -eq $d.value }) | Select-Object -First 1
        $copy = @{} + $d
        if ($old -and (Get-Prop $old 'id')) { $copy.id = [string](Get-Prop $old 'id') }
        $merged.Add($copy)
    }
    foreach ($e in @($Existing)) {
        if ($desiredValues -notcontains (Get-Prop $e 'value')) {
            $merged.Add(@{ allowedMemberTypes = @(Get-Prop $e 'allowedMemberTypes' @('Application')); displayName = [string](Get-Prop $e 'displayName' ''); description = [string](Get-Prop $e 'description' '')
                    isEnabled = $false; value = [string](Get-Prop $e 'value' ''); id = [string](Get-Prop $e 'id') })
        }
    }
    return , @($merged)
}

function Get-DemoWorkbenchRedirectUris {
    <# Local development origins always; the deployed workbench origin is added by the postprovision hook once SERVICE_WORKBENCH_URI exists. #>
    param([string]$WorkbenchUri)
    $uris = [System.Collections.Generic.List[string]]::new()
    foreach ($u in @('http://localhost:5173/', 'http://localhost:8000/')) { $uris.Add($u) }
    if ($WorkbenchUri) {
        $base = $WorkbenchUri.TrimEnd('/')
        if ($base -notmatch '^https://[A-Za-z0-9.-]+$') { throw "Workbench URI '$WorkbenchUri' is not a plain https origin." }
        $uris.Add("$base/"); $uris.Add($base)
    }
    return @($uris | Select-Object -Unique)
}

function Get-DemoAppBody {
    <# The Graph application body for one logical app. Pure function (no Graph call). #>
    param(
        [Parameter(Mandatory)][ValidateSet('workbench', 'tools', 'platform', 'smoke')][string]$Kind,
        [Parameter(Mandatory)][string]$Environment,
        [string]$SmokeAppId,
        [string]$WorkbenchUri
    )
    $marker = Get-DemoMarker $Environment
    $common = @{ signInAudience = 'AzureADMyOrg'; tags = @($marker); notes = "CS22 demo object ($marker). Removed by Demo/scripts/entra/Remove-EntraObjects.ps1 by recorded object ID." }
    switch ($Kind) {
        'workbench' {
            $scopeId = New-DeterministicGuid -Name "$($script:WorkbenchIdBase)/scope/access_as_user"
            $api = @{
                requestedAccessTokenVersion = 2
                oauth2PermissionScopes      = @(@{ id = $scopeId; adminConsentDisplayName = 'Access the CS22 demo workbench'; adminConsentDescription = 'Lets the signed-in user call the demo workbench API.'
                        userConsentDisplayName = 'Access the CS22 demo workbench'; userConsentDescription = 'Lets you call the demo workbench API.'; isEnabled = $true; type = 'User'; value = 'access_as_user' })
            }
            if ($SmokeAppId) { $api.preAuthorizedApplications = @(@{ appId = $SmokeAppId; delegatedPermissionIds = @($scopeId) }) }
            return $common + @{
                displayName    = 'tf-workbench-demo'
                api            = $api
                appRoles       = (New-DemoAppRoles -Definitions (Get-DemoWorkbenchRoleDefs) -MemberType 'User' -IdBase $script:WorkbenchIdBase)
                optionalClaims = @{ accessToken = @(@{ name = 'auth_time'; essential = $false }); idToken = @(@{ name = 'auth_time'; essential = $false }) }
                spa            = @{ redirectUris = (Get-DemoWorkbenchRedirectUris -WorkbenchUri $WorkbenchUri) }
            }
        }
        'tools' {
            return $common + @{ displayName = 'tf-agent-tools-demo'; api = @{ requestedAccessTokenVersion = 2 }
                appRoles = (New-DemoAppRoles -Definitions (Get-DemoToolsRoleDefs) -MemberType 'Application' -IdBase $script:ToolsIdBase) }
        }
        'platform' {
            return $common + @{ displayName = 'tf-platform-demo'; api = @{ requestedAccessTokenVersion = 2 }
                appRoles = (New-DemoAppRoles -Definitions (Get-DemoPlatformRoleDefs) -MemberType 'Application' -IdBase $script:PlatformIdBase) }
        }
        'smoke' {
            return $common + @{ displayName = 'tf-demo-smoke'; isFallbackPublicClient = $true; publicClient = @{ redirectUris = @('http://localhost') } }
        }
    }
}

function Get-DemoIdentifierUriCandidates {
    param([Parameter(Mandatory)][ValidateSet('workbench', 'tools', 'platform', 'smoke')][string]$Kind)
    if ($Kind -eq 'smoke') { return @() }
    $name = "tf-$(if ($Kind -eq 'tools') { 'agent-tools' } else { $Kind })-demo"
    return @("api://$name", "api://$($script:DemoConst.TenantId)/$name")
}

function Get-DemoAppDisplayName {
    param([Parameter(Mandatory)][string]$Kind)
    switch ($Kind) { 'workbench' { 'tf-workbench-demo' } 'tools' { 'tf-agent-tools-demo' } 'platform' { 'tf-platform-demo' } 'smoke' { 'tf-demo-smoke' } }
}

function Find-DemoApplication {
    <# Returns the application object (id, appId, displayName, tags, identifierUris, appRoles) or $null. By recorded object ID first, then by display name (marker decides ownership). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Kind, [Parameter(Mandatory)][hashtable]$Manifest)
    $select = '$select=id,appId,displayName,tags,identifierUris,appRoles'
    $entry = Find-EntraManifestEntry -Manifest $Manifest -Kind 'application' -LogicalName $Kind
    if ($entry) {
        $app = Invoke-Graph -Method GET -Path "/applications/$($entry.id)?$select" -AllowFail
        if (-not (Test-AzFailed $app)) { return @{ app = $app; owned = $true; recorded = $true } }
        if ($app.ExitCode -ne 404) { throw "Reading application $($entry.id) failed: $($app.Error)" }
    }
    $name = Get-DemoAppDisplayName -Kind $Kind
    $f = [uri]::EscapeDataString("displayName eq '$name'")
    $found = Invoke-Graph -Method GET -Path "/applications?`$filter=$f&$select"
    $hit = @($found.value) | Select-Object -First 1
    if (-not $hit) { return $null }
    $marker = Get-DemoMarker $Environment
    if (@(Get-Prop $hit 'tags' @()) -contains $marker) { return @{ app = $hit; owned = $true; recorded = $false } }
    return @{ app = $hit; owned = $false; recorded = $false }
}

function Assert-IdentifierUrisFree {
    param([string[]]$Uris)
    foreach ($u in $Uris) {
        $f = [uri]::EscapeDataString("identifierUris/any(x:x eq '$u')")
        $e = Invoke-Graph -Method GET -Path "/applications?`$filter=$f&`$select=id,displayName,tags&`$count=true" -AllowFail -Headers @('ConsistencyLevel=eventual')
        if (-not (Test-AzFailed $e) -and @($e.value).Count -gt 0) { throw "ABORT: identifier URI $u is already used by '$($e.value[0].displayName)' (not created by this demo)." }
    }
}

function Set-DemoServicePrincipalPolicy {
    <# appRoleAssignmentRequired = true on the service principal of every demo app and the marker tag. Idempotent. #>
    param([Parameter(Mandatory)][string]$SpId, [Parameter(Mandatory)][string]$Environment, [switch]$AllowUnassigned)
    $marker = Get-DemoMarker $Environment
    $null = Invoke-GraphReplicated -Method PATCH -Path "/servicePrincipals/$SpId" -Body @{ appRoleAssignmentRequired = (-not $AllowUnassigned.IsPresent); tags = @($marker, 'WindowsAzureActiveDirectoryIntegratedApp')
        notes = "CS22 demo object ($marker)." }
}

function Start-EntraBackoff {
    <# The only sleep of the replication retries (replaced by the tests). #>
    param([Parameter(Mandatory)][double]$Seconds)
    Start-Sleep -Seconds $Seconds
}

function Test-GraphNotFoundYet {
    <# A Graph failure that is the replication lag of a just-created object: HTTP 404 or the `Request_ResourceNotFound` error code. #>
    param($Result)
    if (-not (Test-AzFailed $Result)) { return $false }
    return (([int]$Result.ExitCode -eq 404) -or ([string]$Result.Error -match 'Request_ResourceNotFound|ResourceNotFound|does not exist'))
}

function Invoke-GraphReplicated {
    <#
    .SYNOPSIS A Graph call on a freshly created object: retries HTTP 404 / Request_ResourceNotFound with a growing delay (2, 4, 6 ... capped at 15 s) until `TimeoutSeconds` is spent (DEV-016: right after
              `POST /servicePrincipals` the PATCH of the new object answered 404 for a few seconds). Any other failure is final. Throws like Invoke-Graph unless -AllowFail.
    #>
    param([Parameter(Mandatory)][string]$Method, [Parameter(Mandatory)][string]$Path, [object]$Body, [int]$TimeoutSeconds = 120, [switch]$AllowFail)
    $waited = 0.0; $attempt = 0
    while ($true) {
        $r = Invoke-Graph -Method $Method -Path $Path -Body $Body -AllowFail
        if (-not (Test-GraphNotFoundYet $r)) { break }
        $attempt++
        $delay = [math]::Min(15, 2 * $attempt)
        if ($waited + $delay -gt $TimeoutSeconds) { break }
        Write-Verbose "Graph $Method $Path answered not-found (replication); retry $attempt in $delay s."
        Start-EntraBackoff -Seconds $delay
        $waited += $delay
    }
    if (Test-AzFailed $r) {
        if ($AllowFail) { return $r }
        throw "Graph $Method $Path failed (HTTP $($r.ExitCode)) after $attempt replication retries: $(Hide-Secrets ([string]$r.Error))"
    }
    return $r
}

function Wait-GraphObject {
    <# Waits until `GET <path>?$select=id` answers 200 (a new application or service principal is readable). $true when it is; $false after `TimeoutSeconds` or on a failure that is not a replication 404. #>
    param([Parameter(Mandatory)][string]$Path, [int]$TimeoutSeconds = 120)
    $r = Invoke-GraphReplicated -Method GET -Path "${Path}?`$select=id" -TimeoutSeconds $TimeoutSeconds -AllowFail
    return (-not (Test-AzFailed $r))
}

function Initialize-DemoEntraApp {
    <# Creates or updates one app registration and its service principal; records both IDs in the manifest. Returns @{ objectId; appId; spId; identifierUri; created }. #>
    param(
        [Parameter(Mandatory)][ValidateSet('workbench', 'tools', 'platform', 'smoke')][string]$Kind,
        [Parameter(Mandatory)][string]$Environment,
        [string]$SmokeAppId,
        [string]$WorkbenchUri
    )
    $manifest = Read-EntraManifest -Environment $Environment
    $existing = Find-DemoApplication -Environment $Environment -Kind $Kind -Manifest $manifest
    $name = Get-DemoAppDisplayName -Kind $Kind
    if ($existing -and -not $existing.owned) { throw "ABORT: an application named '$name' already exists in the shared tenant and does not carry the marker $(Get-DemoMarker $Environment). The demo never touches or reuses objects it did not create. Remove or rename it deliberately." }
    $body = Get-DemoAppBody -Kind $Kind -Environment $Environment -SmokeAppId $SmokeAppId -WorkbenchUri $WorkbenchUri
    $created = $false
    if ($existing) {
        $app = $existing.app
        $body.appRoles = if ($body.ContainsKey('appRoles')) { Merge-DemoAppRoles -Existing @(Get-Prop $app 'appRoles' @()) -Desired $body.appRoles } else { $null }
        if ($null -eq $body.appRoles) { $body.Remove('appRoles') }
        $uris = @(Get-Prop $app 'identifierUris' @())
        if ($uris.Count -gt 0) { $body.identifierUris = $uris }
        # a manifest that was lost: adopt the object by its marker and record it now
        Add-EntraManifestEntry -Environment $Environment -Kind application -Id $app.id -DisplayName $name -Extra @{ appId = $app.appId; logicalName = $Kind }
        $null = Confirm-DemoSelfOwnership -Collection applications -ObjectId $app.id   # Spn mode: Application.ReadWrite.OwnedBy reaches owned objects only
        $null = Invoke-Graph -Method PATCH -Path "/applications/$($app.id)" -Body $body
        $objectId = $app.id; $appId = $app.appId
        $usedUri = if ($uris.Count -gt 0) { [string]$uris[0] } else { $null }
        Write-Step "Updated app registration $name ($appId)."
    }
    else {
        $candidates = @(Get-DemoIdentifierUriCandidates -Kind $Kind)
        Assert-IdentifierUrisFree -Uris $candidates
        $res = $null; $errors = @(); $usedUri = $null
        if ($candidates.Count -eq 0) { $res = Invoke-Graph -Method POST -Path '/applications' -Body $body }
        else {
            foreach ($uri in $candidates) {
                $body.identifierUris = @($uri)
                $r = Invoke-Graph -Method POST -Path '/applications' -Body $body -AllowFail
                if (-not (Test-AzFailed $r)) { $res = $r; $usedUri = $uri; break }
                $errors += (Hide-Secrets $r.Error)
                if ($r.Error -notmatch '(?i)identifier|verified domain|HostNameNotOnVerifiedDomain|ApplicationIdUri|uri') { break }
            }
        }
        if (-not $res) { throw "Creating application '$name' failed: $($errors -join ' | ')" }
        Add-EntraManifestEntry -Environment $Environment -Kind application -Id $res.id -DisplayName $name -Extra @{ appId = $res.appId; identifierUri = $usedUri; logicalName = $Kind }
        $objectId = $res.id; $appId = $res.appId; $created = $true
        Write-Step "Created app registration $name ($appId)."
    }
    # service principal (replication of a new app can take a few seconds)
    $spId = $null; $spCreated = $null
    $f = [uri]::EscapeDataString("appId eq '$appId'")
    $sp = Invoke-Graph -Method GET -Path "/servicePrincipals?`$filter=$f&`$select=id,appId,tags"
    $spHit = @($sp.value) | Select-Object -First 1
    if ($spHit) { $spId = $spHit.id }
    else {
        $spCreated = Wait-Until -What "service principal of $name" -TimeoutSeconds 90 -IntervalSeconds 5 -Condition {
            $r = Invoke-Graph -Method POST -Path '/servicePrincipals' -Body @{ appId = $appId; tags = @((Get-DemoMarker $Environment), 'WindowsAzureActiveDirectoryIntegratedApp') } -AllowFail
            if (Test-AzFailed $r) { return $null }
            return $r
        }
        if (-not $spCreated) { throw "Could not create the service principal of $name." }
        $spId = $spCreated.id
    }
    Add-EntraManifestEntry -Environment $Environment -Kind servicePrincipal -Id $spId -DisplayName $name -Extra @{ appId = $appId; logicalName = $Kind }
    # DEV-016: a new object is not readable everywhere at once; the ownership step and the policy PATCH below answered 404 right after the POST. Wait until Graph returns it.
    if ($created -or $spCreated) {
        if (-not (Wait-GraphObject -Path "/servicePrincipals/$spId")) { Write-Warn "The service principal of $name is not readable yet; the next calls retry." }
        if ($created -and -not (Wait-GraphObject -Path "/applications/$objectId")) { Write-Warn "The application $name is not readable yet; the next calls retry." }
    }
    # Spn mode only (no-op for the interactive operator): the deployer must OWN what it created before it can change it (Application.ReadWrite.OwnedBy)
    $null = Confirm-DemoSelfOwnership -Collection applications -ObjectId $objectId
    $null = Confirm-DemoSelfOwnership -Collection servicePrincipals -ObjectId $spId
    Set-DemoServicePrincipalPolicy -SpId $spId -Environment $Environment -AllowUnassigned:($Kind -eq 'smoke')
    return @{ objectId = $objectId; appId = $appId; spId = $spId; identifierUri = $usedUri; created = $created }
}

function Initialize-DemoEntraApps {
    <# The three audience apps (and, only with -IncludeSmokeClient, the dormant smoke client). Returns a hashtable keyed workbench | tools | platform | smoke. #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$IncludeSmokeClient, [string]$WorkbenchUri)
    $result = @{}
    $smokeId = $null
    # Preflight (read-only): a same-named object the demo did not create aborts BEFORE anything is created, so a clash never leaves a half-built set.
    $manifest = Read-EntraManifest -Environment $Environment
    foreach ($kind in @('workbench', 'tools', 'platform') + $(if ($IncludeSmokeClient) { 'smoke' } else { @() })) {
        $hit = Find-DemoApplication -Environment $Environment -Kind $kind -Manifest $manifest
        if ($hit -and -not $hit.owned) { throw "ABORT: an application named '$(Get-DemoAppDisplayName -Kind $kind)' already exists in the shared tenant and does not carry the marker $(Get-DemoMarker $Environment). The demo never touches or reuses objects it did not create. Remove or rename it deliberately." }
    }
    if ($IncludeSmokeClient) {
        Write-Warn 'tf-demo-smoke is DORMANT: PR-09 showed that the tenant MFA policy refuses the password flow (signingMethod = recorded-interactive). It is created only because -IncludeSmokeClient was given.'
        $result.smoke = Initialize-DemoEntraApp -Kind smoke -Environment $Environment
        $smokeId = $result.smoke.appId
    }
    $result.workbench = Initialize-DemoEntraApp -Kind workbench -Environment $Environment -SmokeAppId $smokeId -WorkbenchUri $WorkbenchUri
    $result.tools = Initialize-DemoEntraApp -Kind tools -Environment $Environment
    $result.platform = Initialize-DemoEntraApp -Kind platform -Environment $Environment
    return $result
}

function Get-DemoEntraEnvValues {
    <# azd environment keys the Bicep parameters and the hooks read (Demo/infra/main.bicepparam; interfaces section 2). Non-secret by nature. #>
    param([Parameter(Mandatory)][hashtable]$Apps)
    $v = [ordered]@{}
    $v.ENTRA_WORKBENCH_CLIENT_ID = $Apps.workbench.appId
    $v.ENTRA_WORKBENCH_APP_ID_URI = [string]$Apps.workbench.identifierUri
    $v.ENTRA_PLATFORM_CLIENT_ID = $Apps.platform.appId
    $v.ENTRA_PLATFORM_APP_ID_URI = [string]$Apps.platform.identifierUri
    $v.ENTRA_TOOLS_CLIENT_ID = $Apps.tools.appId
    $v.ENTRA_TOOLS_APP_ID_URI = [string]$Apps.tools.identifierUri
    return $v
}

function Set-DemoWorkbenchRedirectUris {
    <# Adds the deployed workbench origin to the SPA redirect URIs (after provisioning; the Container App FQDN is not known earlier). Idempotent. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$WorkbenchUri)
    $manifest = Read-EntraManifest -Environment $Environment
    $entry = Find-EntraManifestEntry -Manifest $manifest -Kind 'application' -LogicalName 'workbench'
    if (-not $entry) { throw 'The workbench app registration is not in the Entra manifest: run the preprovision hook (New-EntraApps.ps1) first.' }
    $null = Invoke-Graph -Method PATCH -Path "/applications/$($entry.id)" -Body @{ spa = @{ redirectUris = (Get-DemoWorkbenchRedirectUris -WorkbenchUri $WorkbenchUri) } }
    Write-Step "SPA redirect URIs of tf-workbench-demo now include $WorkbenchUri."
}

function Get-DemoPrincipalAppRoleAssignments {
    <#
    .SYNOPSIS The app role assignments GRANTED TO a service principal or managed identity, optionally only those on one resource service principal. Never throws.
    .DESCRIPTION `GET /servicePrincipals/{principal}/appRoleAssignments` (every page, `@odata.nextLink` followed) and the resource filter applied HERE: the `$filter` on `appRoleAssignedTo` that the
                 first version used is not supported by Graph (HTTP 400 `Request_UnsupportedQuery`, DEV-027).
    .OUTPUTS  @{ ok; status; error; items = @(@{ id; appRoleId; resourceId; principalId }) }  (`ok` is $false when the read failed; `items` is then empty)
    #>
    param([Parameter(Mandatory)][string]$PrincipalSpId, [string]$ResourceSpId)
    $all = Get-GraphAll -Path "/servicePrincipals/${PrincipalSpId}/appRoleAssignments" -AllowFail
    if (Test-AzFailed $all) { return @{ ok = $false; status = $all.ExitCode; error = (Hide-Secrets ([string]$all.Error)); items = @() } }
    $items = @(@($all) | Where-Object { $_ -and (-not $ResourceSpId -or ([string](Get-Prop $_ 'resourceId' '')) -ieq $ResourceSpId) } | ForEach-Object {
            @{ id = [string](Get-Prop $_ 'id' ''); appRoleId = [string](Get-Prop $_ 'appRoleId' ''); resourceId = [string](Get-Prop $_ 'resourceId' ''); principalId = [string](Get-Prop $_ 'principalId' '') } })
    return @{ ok = $true; status = 200; error = ''; items = @($items) }
}

function Grant-DemoAppRole {
    <#
    .SYNOPSIS Assigns an application role of a resource service principal to a principal (a managed identity). Idempotent; the assignment ID is recorded in the manifest.
    .OUTPUTS  $true when the assignment exists afterwards.
    #>
    param(
        [Parameter(Mandatory)][string]$Environment,
        [Parameter(Mandatory)][string]$ResourceSpId,
        [Parameter(Mandatory)][string]$PrincipalSpId,
        [Parameter(Mandatory)][string]$RoleValue
    )
    $sp = Invoke-Graph -Method GET -Path "/servicePrincipals/${ResourceSpId}?`$select=id,appRoles"
    $role = @($sp.appRoles) | Where-Object { $_.value -eq $RoleValue } | Select-Object -First 1
    if (-not $role) { throw "App role $RoleValue not found on service principal $ResourceSpId." }
    # DEV-027: `appRoleAssignedTo?$filter=principalId eq ...` is refused by Graph (HTTP 400 Request_UnsupportedQuery). The assignments GRANTED TO the principal are read from the principal
    # (`/servicePrincipals/{principal}/appRoleAssignments`, paged) and filtered here. A failed read never stops the grant: the POST below answers "already exists" for an existing one.
    $have = Get-DemoPrincipalAppRoleAssignments -PrincipalSpId $PrincipalSpId -ResourceSpId $ResourceSpId
    if ($have.ok) {
        $hit = @($have.items) | Where-Object { $_.appRoleId -ieq [string]$role.id } | Select-Object -First 1
        if ($hit) {
            Add-EntraManifestEntry -Environment $Environment -Kind appRoleAssignment -Id $hit.id -DisplayName "$RoleValue->${PrincipalSpId}" -Extra @{ resourceId = $ResourceSpId; principalId = $PrincipalSpId; principalType = 'ServicePrincipal'; roleValue = $RoleValue }
            return $true
        }
    }
    # DEV-090: the principal of a just-created throwaway agent (a project identity) can answer 404 for a few seconds (Graph replication): the grant is retried with backoff, any other failure is final
    $r = Invoke-GraphReplicated -Method POST -Path "/servicePrincipals/${ResourceSpId}/appRoleAssignedTo" -Body @{ principalId = $PrincipalSpId; resourceId = $ResourceSpId; appRoleId = $role.id } -TimeoutSeconds 90 -AllowFail
    if (Test-AzFailed $r) {
        if ($r.Error -match '(?i)already exists|Permission being assigned already exists') { return $true }
        Write-Warn "App role $RoleValue grant to ${PrincipalSpId} failed: $($r.Error)"
        return $false
    }
    Add-EntraManifestEntry -Environment $Environment -Kind appRoleAssignment -Id $r.id -DisplayName "$RoleValue->${PrincipalSpId}" -Extra @{ resourceId = $ResourceSpId; principalId = $PrincipalSpId; principalType = 'ServicePrincipal'; roleValue = $RoleValue }
    return $true
}
