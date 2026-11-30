#requires -Version 7.0
<#
.SYNOPSIS
    ACR-first ClamAV (DEV-065, project decision "ACR-first"): the preprovision step that makes the pinned ClamAV image
    available in the estate ACR, by digest, BEFORE `azd provision` creates the docs-service Container App. Dot-source; functions only.
.DESCRIPTION
    Why: the docs-service sidecar runs `<acr>/clamav/clamav@<digest>` from the first provision on (Demo/infra/resources.bicep). On a fresh
    estate the ACR does not exist before `azd provision`, so this step creates it first, then imports the image:
      1. Get-DemoClamAvPin reads the single pin, Demo/infra/clamav-image.json (sourceRegistry, repository, digest, tag); Bicep reads the
         same file, so the hook and the template can never disagree.
      2. Initialize-DemoEstateRegistry deploys Demo/infra/bootstrap/acr-bootstrap.bicep at subscription scope (`az deployment sub create`,
         as the signed-in deploying identity): the resource group rg-cs22demo-<env>-sdc with the demo and tenant governance opt-out tags, and the registry
         through the SAME naming functions and the SAME registry module as main.bicep (Basic, public, network default Allow, admin user
         and anonymous pull off). Idempotent; the full provision then adopts both without drift. Skipped when the registry already exists
         (AZURE_CONTAINER_REGISTRY_NAME of the last provision, still present in the group).
      3. Import-DemoClamAvPinned: `az acr import --source <registry>/<repository>@<digest> --image <repository>:<tag>` only when the digest
         is not in ACR yet (the registry service pulls Docker Hub once, here; Docker Hub is never pulled at run time), then a read-back
         `az acr repository show --image <repository>@<digest>` that must return the same digest, else the hook aborts (no provision with
         a sidecar image that does not exist).
    Rights: the deploying identity (interactive operator or tf-demo-deployer-<env>, Owner on the subscription) needs
    Microsoft.Resources/deployments/write at subscription scope, resourceGroups/write, Microsoft.ContainerRegistry/registries/write
    and registries/importImage/action: all within Contributor. Network: Basic has no firewall (default Allow, decision DEV-010), so the
    import and the identity pulls need no network rule. No secret is read, written or printed (anonymous Docker Hub source).
#>
Set-StrictMode -Version Latest

$script:AcrBootstrapTemplate = Join-Path $PSScriptRoot '../../../infra/bootstrap/acr-bootstrap.bicep'
$script:ClamAvPinFile = Join-Path $PSScriptRoot '../../../infra/clamav-image.json'

function Get-DemoClamAvPin {
    <# The reviewed ClamAV pin (Demo/infra/clamav-image.json), validated: plain registry and repository, sha256 digest, plain tag. #>
    param([string]$Path = $script:ClamAvPinFile)
    $p = Get-Content -Raw -Path $Path | ConvertFrom-Json -AsHashtable
    foreach ($k in 'sourceRegistry', 'repository', 'digest', 'tag') { if (-not $p.ContainsKey($k) -or [string]::IsNullOrWhiteSpace([string]$p[$k])) { throw "clamav-image.json: '$k' is missing." } }
    if ($p.sourceRegistry -notmatch '^[a-z0-9.-]+$') { throw "clamav-image.json: sourceRegistry '$($p.sourceRegistry)' is not a plain registry host." }
    if ($p.repository -notmatch '^[a-z0-9]+([._-][a-z0-9]+)*(/[a-z0-9]+([._-][a-z0-9]+)*)*$') { throw "clamav-image.json: repository '$($p.repository)' is not a plain repository name." }
    if ($p.digest -cnotmatch '^sha256:[0-9a-f]{64}$') { throw "clamav-image.json: digest must be sha256:<64 lower-case hex>." }
    if ($p.tag -notmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$') { throw "clamav-image.json: tag '$($p.tag)' is not a valid tag." }
    return @{ sourceRegistry = [string]$p.sourceRegistry; repository = [string]$p.repository; digest = [string]$p.digest; tag = [string]$p.tag
        source = "$($p.sourceRegistry)/$($p.repository)@$($p.digest)" }
}

function Get-DemoAcrDigest {
    <# Digest of <repository>@<digest> (or :<tag>) in the registry, or '' when absent. Read-only. #>
    param([Parameter(Mandatory)][string]$AcrName, [Parameter(Mandatory)][string]$Image)
    $d = Invoke-Az -ArgList @('acr', 'repository', 'show', '--name', $AcrName, '--image', $Image, '--query', 'digest', '--output', 'tsv') -AllowFail -Text
    if (Test-AzFailed $d) { return '' }
    return [string]$d
}

function Initialize-DemoEstateRegistry {
    <#
    .SYNOPSIS Ensures the resource group and the estate ACR exist exactly as main.bicep declares them. Returns @{ resourceGroup; acrName; loginServer; action }.
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$Location, [Parameter(Mandatory)][string]$SubscriptionId)
    $known = Get-EnvValue -Name 'AZURE_CONTAINER_REGISTRY_NAME' -Default ''
    if ($known) {
        $r = Invoke-Az -ArgList @('acr', 'show', '--subscription', $SubscriptionId, '--resource-group', $ResourceGroup, '--name', $known, '--query', 'loginServer', '--output', 'tsv') -AllowFail -Text
        if (-not (Test-AzFailed $r) -and $r) { return @{ resourceGroup = $ResourceGroup; acrName = $known; loginServer = [string]$r; action = 'reused' } }
    }
    $tpl = (Resolve-Path $script:AcrBootstrapTemplate).Path
    $name = "cs22demo-acr-$Environment"
    Write-Step "Deploying $([IO.Path]::GetFileName($tpl)) ($name, subscription scope): resource group $ResourceGroup and the estate ACR, as main.bicep declares them."
    $out = Invoke-Az -ArgList @('deployment', 'sub', 'create', '--subscription', $SubscriptionId, '--location', $Location, '--name', $name, '--template-file', $tpl,
        '--parameters', "environmentName=$Environment", "location=$Location", '--output', 'json')
    $o = Get-PropPath $out 'properties.outputs'
    $rgOut = [string](Get-PropPath $o 'resourceGroupName.value'); $acr = [string](Get-PropPath $o 'acrName.value'); $login = [string](Get-PropPath $o 'acrLoginServer.value')
    if ($rgOut -ne $ResourceGroup) { throw "ACR bootstrap returned resource group '$rgOut', expected '$ResourceGroup' (AZURE_RESOURCE_GROUP and the Bicep name differ)." }
    if ($acr -notmatch '^[a-z0-9]{5,50}$' -or -not $login) { throw 'ACR bootstrap returned no registry name.' }
    return @{ resourceGroup = $rgOut; acrName = $acr; loginServer = $login; action = 'deployed' }
}

function Import-DemoClamAvPinned {
    <#
    .SYNOPSIS Imports the pinned ClamAV image into the ACR by digest (only when absent) and verifies it. Returns @{ digest; image; action }.
    #>
    param([Parameter(Mandatory)][string]$AcrName, [Parameter(Mandatory)][hashtable]$Pin, [int]$Attempts = 3, [int]$BackoffSeconds = 30)
    $byDigest = "$($Pin.repository)@$($Pin.digest)"
    if ((Get-DemoAcrDigest -AcrName $AcrName -Image $byDigest) -eq $Pin.digest) {
        return @{ digest = $Pin.digest; image = $byDigest; action = 'present' }
    }
    $target = "$($Pin.repository):$($Pin.tag)"
    for ($i = 1; $i -le $Attempts; $i++) {
        Write-Step "Importing $($Pin.source) into $AcrName as $target (az acr import by digest; attempt $i of $Attempts)."
        $r = Invoke-Az -ArgList @('acr', 'import', '--name', $AcrName, '--source', $Pin.source, '--image', $target, '--force', '--output', 'none') -AllowFail -Text
        if (-not (Test-AzFailed $r)) { break }
        if ($i -eq $Attempts) { throw "az acr import of the pinned ClamAV image failed $Attempts times (last: $($r.Error)). Docker Hub may be throttling anonymous pulls; re-run preprovision later. The provision is stopped so docs-service is never created with a missing sidecar image." }
        Write-Warn "az acr import failed ($($r.Error)); retrying in $BackoffSeconds s."
        Start-Sleep -Seconds $BackoffSeconds
    }
    $have = Get-DemoAcrDigest -AcrName $AcrName -Image $byDigest
    if ($have -cne $Pin.digest) { throw "ClamAV digest check failed after import: ACR has '$have' for $byDigest, expected $($Pin.digest)." }
    $tagDigest = Get-DemoAcrDigest -AcrName $AcrName -Image $target
    if ($tagDigest -cne $Pin.digest) { throw "ClamAV tag check failed after import: $target -> '$tagDigest', expected $($Pin.digest)." }
    return @{ digest = $Pin.digest; image = $byDigest; action = 'imported' }
}

function Assert-DemoClamAvPinned {
    <#
    .SYNOPSIS Read-only check (postprovision, gs8b): the pinned ClamAV digest of clamav-image.json is in the ACR. Imports nothing, writes nothing,
    never touches Docker Hub and never overwrites CLAMAV_IMAGE_DIGEST (preprovision wrote it). Returns @{ digest; image }; throws when the digest is absent.
    #>
    param([Parameter(Mandatory)][string]$AcrName, [hashtable]$Pin)
    if (-not $Pin) { $Pin = Get-DemoClamAvPin }
    $byDigest = "$($Pin.repository)@$($Pin.digest)"
    $have = Get-DemoAcrDigest -AcrName $AcrName -Image $byDigest
    if ($have -cne $Pin.digest) { throw "The pinned ClamAV image $byDigest is not in registry $AcrName (found '$have'). Run the preprovision hook (it imports the pin by digest); postprovision never imports." }
    return @{ digest = $Pin.digest; image = $byDigest }
}

function Initialize-DemoClamAvRegistry {
    <#
    .SYNOPSIS The whole preprovision step: registry (bootstrap) + pinned import + verify. Returns @{ acrName; loginServer; digest; registryAction; imageAction }.
    #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$Location, [Parameter(Mandatory)][string]$SubscriptionId)
    $pin = Get-DemoClamAvPin
    $reg = Initialize-DemoEstateRegistry -Environment $Environment -ResourceGroup $ResourceGroup -Location $Location -SubscriptionId $SubscriptionId
    $img = Import-DemoClamAvPinned -AcrName $reg.acrName -Pin $pin
    Write-Step "ClamAV $($img.image) $($img.action) in $($reg.acrName) (registry $($reg.action)); the docs-service sidecar uses $($reg.loginServer)/$($img.image)."
    return @{ acrName = $reg.acrName; loginServer = $reg.loginServer; digest = $img.digest; registryAction = $reg.action; imageAction = $img.action }
}
