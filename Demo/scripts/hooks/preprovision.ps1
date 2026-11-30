#requires -Version 7.0
<#
.SYNOPSIS
    azd `preprovision` hook: tenant and MFA session check, Entra apps, NOTIFY_EMAIL check, computed flags for the Bicep parameters.
.DESCRIPTION
    Contract: an internal project record "What the hooks must provide" (Demo/azure.yaml `hooks.preprovision`).
      1. Aborts in the wrong tenant or subscription; needs the interactive MFA operator (plan D17) or, with DEMO_AUTH_MODE=Spn, the certificate service principal tf-demo-deployer-<env>.
         Writes AZURE_PRINCIPAL_ID and AZURE_PRINCIPAL_TYPE (User | ServicePrincipal) of that principal to the azd environment.
      2. Checks NOTIFY_EMAIL (required; also the APIM publisher e-mail).
      3. Aborts when a soft-deleted APIM named apim-cs22demo-<env>-* is pending purge (the create would fail) and prints the purge command.
      4. Creates or updates the three app registrations and publishes ENTRA_WORKBENCH_CLIENT_ID, ENTRA_WORKBENCH_APP_ID_URI, ENTRA_PLATFORM_CLIENT_ID, ENTRA_PLATFORM_APP_ID_URI,
         ENTRA_TOOLS_CLIENT_ID (the CLIENT ID: APIM named value tf-tools-audience, never the App ID URI) and ENTRA_TOOLS_APP_ID_URI to the azd environment.
      5. Optional (DEMO_CREATE_USERS=true): the 11 persona users (passwords shown once on the console, never stored in Key Vault).
      6. Computes APIM_KILLSWITCH_READY from the live estate: `true` only if APIM exists in rg-cs22demo-<env>-sdc AND all six tf-ks-<agent> named values exist; otherwise `false`
         (so Bicep deploys the fail-closed bootstrap policy and never a policy that references a missing named value). DEV-069: `false` needs a DEFINITIVE absence (HTTP 404);
         a transient read error (5xx, ManagementApiRequestFailed, ServiceLocked, 429, network) is retried with back-off and, if it persists, the hook STOPS with a clear message
         and never writes `false` over a healthy, armed estate. Reconciles OPS_RUNNER_EXISTS with the estate
         (a flag that says an image exists when it does not would fail the first revision).
      7. DEV-062: FOUNDRY_NAME_SALT, the per-estate salt of the Foundry account name aif-cs22demo-<env>-<salt> (Bicep foundryNameSalt). Generated when
         absent (6 lower-case letters or digits, crypto-random); never changed while an estate exists (aborts when the group holds an aif-cs22demo-<env>-* account
         with another name). Cleared by postdown after a full teardown.
      8. DEV-065 (ACR-first ClamAV): creates or adopts the resource group (demo + tenant governance opt-out tags) and the estate ACR exactly as main.bicep declares them
         (Demo/infra/bootstrap/acr-bootstrap.bicep), imports the pinned ClamAV image (Demo/infra/clamav-image.json) by digest and verifies it, so the docs-service
         sidecar `<acr>/clamav/clamav@<digest>` exists before the first provision creates the app (acr/AcrClamAv.ps1). Writes CLAMAV_IMAGE_DIGEST (informational).
    Idempotent. Never touches SQL, Blob or Key Vault data planes.
#>
[CmdletBinding()]
param([string]$EnvironmentName, [switch]$PlanOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/ApimKillSwitch.ps1')
. (Join-Path $PSScriptRoot 'lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot 'lib/OpsRunnerImage.ps1')
. (Join-Path $PSScriptRoot 'acr/AcrClamAv.ps1')
. (Join-Path $PSScriptRoot '../entra/lib/EntraUsers.ps1')

function New-FoundryNameSalt {
    <# 6 lower-case letters or digits from the OS CSPRNG (DEV-062). Not a secret: it becomes part of a public host name. #>
    $alphabet = 'abcdefghijklmnopqrstuvwxyz0123456789'
    return (-join (1..6 | ForEach-Object { $alphabet[[System.Security.Cryptography.RandomNumberGenerator]::GetInt32(0, $alphabet.Length)] }))
}

function Get-DemoFoundryAccountNames {
    <# Names of the Cognitive Services accounts aif-cs22demo-<env>-* in the group (read-only; empty when the group is absent). #>
    param([string]$ResourceGroup, [string]$Environment)
    $r = Invoke-Az -ArgList @('cognitiveservices', 'account', 'list', '--subscription', $script:DemoConst.SubscriptionId, '--resource-group', $ResourceGroup, '--query', '[].name', '--output', 'json') -AllowFail
    if (Test-AzFailed $r) { return @() }
    # `[]` parses to nothing and `["x"]` to a bare string (ConvertFrom-Json enumerates): @() + the $null filter cover 0, 1 and n names.
    # Callers MUST wrap the call in @(...): a function returns its array unrolled ($null for none, a string for one).
    return @(@($r) | Where-Object { $null -ne $_ -and ([string]$_).StartsWith("aif-cs22demo-$Environment-") } | ForEach-Object { [string]$_ })
}

function Set-AzdValueIfChanged {
    param([string]$Name, [string]$Value, [string]$Environment)
    if ((Get-EnvValue -Name $Name -Default '') -ne $Value) { Set-AzdEnvValue -Name $Name -Value $Value -Environment $Environment; Write-Step "azd value $Name = $(if ($Value) { $Value } else { '(empty)' })" }
}

function Get-OpsRunnerJobState {
    <# @{ exists; builtImage } of the ops-runner job; absent resource group or job reads as not existing. #>
    param([string]$ResourceGroup, [string]$JobName)
    $r = Invoke-Arm -Method GET -IdPath "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.App/jobs/$JobName" -ApiVersion $script:OpsApiVersion -AllowFail
    if (Test-AzFailed $r) { return @{ exists = $false; builtImage = $false } }
    $img = [string](Get-PropPath (@(Get-PropPath $r 'properties.template.containers') | Select-Object -First 1) 'image')
    return @{ exists = $true; builtImage = ($img -and -not $img.StartsWith($script:OpsPlaceholderImage)) }
}

$h = Initialize-Hook -Hook 'preprovision' -Environment $EnvironmentName
$envName = $h.Environment; $rg = $h.ResourceGroup
$notify = Get-EnvValue -Name 'NOTIFY_EMAIL' -Required
if (-not (Test-NotifyAddress $notify)) { throw "NOTIFY_EMAIL '$notify' is not an e-mail address. Set it with: azd env set NOTIFY_EMAIL <address>" }

Write-HookPlan -Hook 'preprovision' -Reads @('NOTIFY_EMAIL', "resource group $rg (read-only checks)", 'soft-deleted API Management services') -Items @(
    "create or update app registrations tf-workbench-demo, tf-agent-tools-demo, tf-platform-demo (marker $(Get-DemoMarker $envName); no secret, no Graph application permission)",
    'write ENTRA_* values to the azd environment',
    "write AZURE_PRINCIPAL_ID and AZURE_PRINCIPAL_TYPE of the signed-in deployment principal ($(Get-DemoAuthMode) mode) to the azd environment (the Bicep operator role assignments use them)",
    $(if ((Get-EnvValue -Name 'DEMO_CREATE_USERS' -Default 'false') -eq 'true') { 'create or update the 11 persona users (passwords shown once)' } else { 'skip persona users (azd env set DEMO_CREATE_USERS true to create them)' }),
    'compute APIM_KILLSWITCH_READY and OPS_RUNNER_EXISTS from the live estate',
    "ensure FOUNDRY_NAME_SALT (Foundry account aif-cs22demo-$envName-<salt>; generated once per estate, DEV-062)",
    "create or adopt resource group $rg (demo + tenant governance opt-out tags) and the estate ACR (Demo/infra/bootstrap/acr-bootstrap.bicep), import the pinned ClamAV image by digest and verify it (DEV-065)"
)
if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }

# the Bicep `principalId` / `principalType` must describe whoever runs the deployment (a service principal needs principalType ServicePrincipal, else the role assignment fails)
$null = Sync-DemoPrincipalEnv -Principal $h.Operator -Environment $envName -Persist

# 3. a soft-deleted APIM with our name makes the create fail after a long wait
$deleted = Invoke-Arm -Method GET -IdPath "/subscriptions/$($script:DemoConst.SubscriptionId)/providers/Microsoft.ApiManagement/deletedservices" -ApiVersion $script:ApimApiVersion -AllowFail
if (-not (Test-AzFailed $deleted)) {
    $hits = @(@(Get-Prop $deleted 'value' @()) | Where-Object { ([string]$_.name).StartsWith("apim-cs22demo-$envName-") })
    if ($hits.Count -gt 0) {
        $cmds = ($hits | ForEach-Object { "az apim deletedservice purge --service-name $($_.name) --location $($script:DemoConst.Location)" }) -join "`n  "
        throw "A soft-deleted API Management service is pending purge and would make the create fail:`n  $cmds`nRun the purge (it needs MFA), then re-run."
    }
}
else { Write-Warn "Could not list soft-deleted API Management services: $($deleted.Error)" }

# 4. Entra apps
$apps = Initialize-DemoEntraApps -Environment $envName
foreach ($kv in (Get-DemoEntraEnvValues -Apps $apps).GetEnumerator()) { Set-AzdValueIfChanged -Name $kv.Key -Value ([string]$kv.Value) -Environment $envName }

# 5. persona users on request
if ((Get-EnvValue -Name 'DEMO_CREATE_USERS' -Default 'false') -eq 'true') {
    & (Join-Path $PSScriptRoot '../entra/New-EntraUsers.ps1') -EnvironmentName $envName -NotifyEmail $notify | Out-Null
}

# 7. DEV-062: per-estate Foundry account name salt (before anything is created; never changed under a live account)
$rgBefore = Get-DemoResourceGroupExists -Name $rg
$salt = Get-EnvValue -Name 'FOUNDRY_NAME_SALT' -Default ''
# DEV-066: `@(...)` OUTSIDE the `if`. An `if` used as an expression unrolls an empty array to $null (group absent,
# or group present without an account), and `.Count` on $null throws under StrictMode Latest: every fresh estate crashed here.
$liveAccounts = @(if ($rgBefore) { Get-DemoFoundryAccountNames -ResourceGroup $rg -Environment $envName })
if ($salt) {
    if ($salt -cnotmatch '^[a-z0-9]{6}$') { throw "FOUNDRY_NAME_SALT '$salt' is not 6 lower-case letters or digits. Fix it (azd env set FOUNDRY_NAME_SALT <value>) or, with no estate left, remove it so preprovision generates one." }
    $other = @($liveAccounts | Where-Object { $_ -ne "aif-cs22demo-$envName-$salt" })
    if ($other.Count -gt 0) { throw "Resource group $rg holds Foundry account(s) $($other -join ', '), not aif-cs22demo-$envName-$salt. The salt changed under a live estate: restore the salt of that account or tear the estate down (azd down) first." }
}
else {
    if ($liveAccounts.Count -gt 0) { throw "Resource group $rg already holds Foundry account(s) $($liveAccounts -join ', ') but FOUNDRY_NAME_SALT is empty (an estate provisioned before DEV-062, or a lost azd value). Tear the estate down (azd down --force --purge) or set the salt of the live account, then re-run." }
    $salt = New-FoundryNameSalt
    Set-AzdEnvValue -Name 'FOUNDRY_NAME_SALT' -Value $salt -Environment $envName
    Write-Step "azd value FOUNDRY_NAME_SALT = $salt (new estate: Foundry account aif-cs22demo-$envName-$salt)"
}

# 8. DEV-065: resource group + estate ACR (as main.bicep declares them), pinned ClamAV image by digest, verified
$location = Get-EnvValue -Name 'AZURE_LOCATION' -Default $script:DemoConst.Location
$clam = Initialize-DemoClamAvRegistry -Environment $envName -ResourceGroup $rg -Location $location -SubscriptionId $script:DemoConst.SubscriptionId
Set-AzdValueIfChanged -Name 'CLAMAV_IMAGE_DIGEST' -Value $clam.digest -Environment $envName

# 6. flags computed from the estate
$rgExists = Get-DemoResourceGroupExists -Name $rg
$ready = $rgExists -and (Test-ApimKillSwitchReady -ResourceGroup $rg)
Set-AzdValueIfChanged -Name 'APIM_KILLSWITCH_READY' -Value $(if ($ready) { 'true' } else { 'false' }) -Environment $envName
$jobName = Get-EnvValue -Name 'OPS_RUNNER_JOB_NAME' -Default "job-ops-runner-$envName"
# (a hashtable is never unrolled by an `if` expression, unlike the array of step 7)
$job = if ($rgExists) { Get-OpsRunnerJobState -ResourceGroup $rg -JobName $jobName } else { @{ exists = $false; builtImage = $false } }
Set-AzdValueIfChanged -Name 'OPS_RUNNER_EXISTS' -Value $(if ($job.exists -and $job.builtImage) { 'true' } else { 'false' }) -Environment $envName
Write-Step 'preprovision done.'
