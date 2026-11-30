#requires -Version 7.0
<#
.SYNOPSIS
    S10 digest pin: azd SERVICE hook `postdeploy` of each of the 8 Container App services, and the one-off pin of an estate already deployed.
.DESCRIPTION
    After `azd deploy <service>` the app runs a mutable tag. This script, per service (lib/ServiceImagePin.ps1):
      1. reads the app's live image; a digest reference is a no-op (no new revision);
      2. locks the tag in ACR (write and delete disabled) and protects its manifest from deletion, then reads the digest of the locked tag;
      3. `az containerapp update --container-name <service> --image <acr>/<repo>@sha256:<digest> --revision-suffix pin-<epoch>` (ONE new revision, same content);
      4. waits until that revision is Provisioned, Healthy, active and the latest ready one, on exactly the digest reference;
      5. `azd env set SERVICE_<SVC>_IMAGE_NAME <acr>/<repo>@sha256:<digest>`.
    Any failure stops with a non-zero exit and a message that says what state the app is in (azure.yaml: continueOnError false).

    Which service: azd runs a service hook from the service project folder (Demo/src/<service>), so with no argument the service is the name of the working folder. By hand:
      pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -All                 # the one-off pin of every live app (no rebuild, no provision)
      pwsh -File Demo/scripts/hooks/Pin-ServiceImages.ps1 -EnvironmentName demo -Service workbench
      azd hooks run postdeploy --service workbench                                                     # the same through azd
    DEMO_DEFER_POSTDEPLOY does NOT apply here: it defers only the project-level postdeploy.ps1 (Function health wait, agents, seed). The pin of the service just deployed always runs.
#>
[CmdletBinding()]
param(
    [string[]]$Service,
    [switch]$All,
    [string]$EnvironmentName,
    [int]$HealthTimeoutSeconds = 600,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/ServiceImagePin.ps1')

# Resolve the targets BEFORE any sign-in: a wrong service name or folder fails at once, with nothing read or changed.
$targets = @(Resolve-PinTargets -Service $Service -All:$All -Location (Get-Location).Path)
$hookName = if ($targets.Count -eq 1) { "postdeploy:$($targets[0])" } else { 'postdeploy:pin-images' }

$h = Initialize-Hook -Hook $hookName -Environment $EnvironmentName
$envName = $h.Environment
$rg = $h.ResourceGroup
$acr = Get-EnvValue -Name 'AZURE_CONTAINER_REGISTRY_NAME' -Required
$login = Get-EnvValue -Name 'AZURE_CONTAINER_REGISTRY_ENDPOINT' -Required
Write-HookPlan -Hook $hookName -Reads @('AZURE_CONTAINER_REGISTRY_NAME', 'AZURE_CONTAINER_REGISTRY_ENDPOINT', 'SERVICE_<SVC>_IMAGE_NAME') -Items @(
    "S10 digest pin of: $($targets -join ', ') (Container Apps ca-<service>-$envName in $rg)",
    "for an app on a tag: lock the tag in $acr (write and delete disabled), delete-protect its manifest, update the app to $login/<repo>@sha256:<digest> (one new revision pin-<epoch>), wait for Healthy",
    'for an app already on a digest: no new revision (only an unfinished tag lock is completed)',
    'azd env set SERVICE_<SVC>_IMAGE_NAME to the digest reference'
)
if ($PlanOnly) { Write-Step 'PlanOnly: nothing was changed.'; return }

$null = Invoke-DemoImagePinRun -Services $targets -Environment $envName -ResourceGroup $rg -AcrName $acr -LoginServer $login -HealthTimeoutSeconds $HealthTimeoutSeconds
Write-Step "$hookName done."
