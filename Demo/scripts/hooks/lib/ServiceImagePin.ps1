#requires -Version 7.0
<#
.SYNOPSIS
    S10 digest pin of the 8 service Container Apps (project decision; diagnosis T10-image-digests). Dot-source after HookCommon.ps1; it defines functions only.
.DESCRIPTION
    `azd deploy <service>` points the Container App at a mutable tag (`<acr>/cs22-demo/<service>-<env>:azd-deploy-<epoch>`). A replica restart or scale-out pulls that tag again, so a later
    push to the same tag would run new content. After each deploy, per service (azure.yaml service hook `postdeploy` -> ../Pin-ServiceImages.ps1):
      1. read the LIVE image of the app's main container (container name = azd service name); a digest reference means already pinned (no new revision);
      2. lock the tag in ACR (`az acr repository update --image <repo>:<tag> --write-enabled false --delete-enabled false`) and protect its manifest from deletion
         (`--image <repo>@<digest> --delete-enabled false`), THEN read the digest the locked tag names (`az acr repository show`), so the tag cannot move between the read and the update;
      3. `az containerapp update --container-name <service> --image <acr>/<repo>@<digest> --revision-suffix pin-<epoch>`: ONE new revision with the same content (Single revision mode);
      4. wait until the latest revision runs exactly that digest reference, is Provisioned, Healthy, active and the app's latest READY revision;
      5. `azd env set SERVICE_<SVC>_IMAGE_NAME <acr>/<repo>@<digest>`.
    A re-run is a no-op for an app that already runs a digest (it only finishes a tag lock an interrupted run left undone, and aligns the azd value). Any failure throws a message that says
    what state the app is in. The pin is NOT affected by DEMO_DEFER_POSTDEPLOY (that flag defers only the project-level postdeploy: Function health wait, agents, seed).
    Re-provision: container-app.bicep keeps the live image of an existing app (azd "exists" pattern), so `azd provision` keeps the digest; it never writes the tag back.
#>
Set-StrictMode -Version Latest

$script:PinDigestPattern = '^sha256:[0-9a-f]{64}$'

function Get-DemoServiceImageEnvKey {
    <# azd service name -> the azd environment key azd writes after a deploy (SERVICE_<NAME>_IMAGE_NAME, hyphens become underscores). #>
    param([Parameter(Mandatory)][string]$Service)
    return 'SERVICE_' + $Service.ToUpperInvariant().Replace('-', '_') + '_IMAGE_NAME'
}

function Get-DemoServiceAppName {
    <# azure.yaml resourceName: ca-<service>-<env>. #>
    param([Parameter(Mandatory)][string]$Service, [Parameter(Mandatory)][string]$Environment)
    return "ca-$Service-$Environment"
}

function ConvertFrom-ImageReference {
    <#
    Pure: '<registry>/<repository>:<tag>', '<registry>/<repository>@sha256:<64 hex>' or '<registry>/<repository>:<tag>@sha256:<64 hex>'
    -> [pscustomobject]@{ Registry; Repository; Tag; Digest; IsDigest }, or $null for anything else (no registry part, no tag and no digest, malformed digest).
    #>
    param([AllowEmptyString()][AllowNull()][string]$Image)
    if ([string]::IsNullOrWhiteSpace($Image)) { return $null }
    $rx = '^(?<reg>[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?)/(?<repo>[a-z0-9]+(?:(?:[._]|__|-+|/)[a-z0-9]+)*)(?::(?<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}))?(?:@(?<digest>[^@]+))?$'
    if ($Image -notmatch $rx) { return $null }
    $reg = $Matches['reg']; $repo = $Matches['repo']
    $tag = if ($Matches.ContainsKey('tag')) { $Matches['tag'] } else { $null }
    $digest = if ($Matches.ContainsKey('digest')) { $Matches['digest'] } else { $null }
    if ($reg -notmatch '\.' -and $reg -notmatch ':' -and $reg -ne 'localhost') { return $null }   # 'library/x:1' has no registry host
    if ($digest -and $digest -notmatch $script:PinDigestPattern) { return $null }
    if (-not $tag -and -not $digest) { return $null }
    return [pscustomobject]@{ Registry = $reg.ToLowerInvariant(); Repository = $repo; Tag = $tag; Digest = $digest; IsDigest = [bool]$digest }
}

function New-PinRevisionSuffix {
    <# Pure: the revision suffix of the pin revision, `pin-<unix seconds>` (same shape as azd's `azd-<unix seconds>`; revision name ca-<service>-<env>--pin-<epoch>, at most 41 characters here). #>
    param([long]$UnixSeconds = 0)
    if ($UnixSeconds -le 0) { $UnixSeconds = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
    return "pin-$UnixSeconds"
}

function Resolve-PinTargets {
    <#
    Pure: which services to pin. -All -> the 8 Container App services; -Service -> those (each must be one of the 8); neither -> the leaf of -Location, because azd runs a SERVICE hook with
    the service project folder (Demo/src/<service>) as the working directory. Anything else throws (the Function app `workflow` is not a Container App and is never pinned here).
    #>
    param([string[]]$Service, [switch]$All, [string]$Location)
    $known = @(Get-DemoServiceNames)
    if ($All) { return $known }
    if ($Service -and @($Service).Count -gt 0) {
        $bad = @($Service | Where-Object { $_ -notin $known })
        if ($bad.Count -gt 0) { throw "S10 pin: unknown service(s) $($bad -join ', '). Container App services: $($known -join ', ')." }
        return @($Service | Select-Object -Unique)
    }
    $leaf = if ($Location) { Split-Path -Leaf ($Location.TrimEnd('\', '/')) } else { '' }
    if ($leaf -in $known) { return @($leaf) }
    throw "S10 pin: no service given and the working folder '$leaf' is not a service folder (azd runs this hook from Demo/src/<service>). Pass -Service <name> or -All."
}

function Get-ContainerAppPinState {
    <# Live read of the app: image of the main container (named after the azd service), latest and latest-ready revision names. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$AppName, [Parameter(Mandatory)][string]$Container)
    $app = Invoke-Az -ArgList @('containerapp', 'show', '--name', $AppName, '--resource-group', $ResourceGroup, '--output', 'json') -AllowFail
    if (Test-AzFailed $app) { throw "S10 pin: cannot read Container App $AppName in $ResourceGroup ($($app.Error)). Nothing was changed." }
    $main = @(Get-PropPath $app 'properties.template.containers') | Where-Object { $null -ne $_ -and [string](Get-Prop $_ 'name') -eq $Container } | Select-Object -First 1
    if (-not $main) { throw "S10 pin: Container App $AppName has no container named '$Container' (the main container carries the azd service name). Nothing was changed." }
    return [pscustomobject]@{
        Image               = [string](Get-Prop $main 'image')
        LatestRevision      = [string](Get-PropPath $app 'properties.latestRevisionName')
        LatestReadyRevision = [string](Get-PropPath $app 'properties.latestReadyRevisionName')
    }
}

function Get-ContainerAppRevisionState {
    <# Live read of one revision; $null when it cannot be read (yet). #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$AppName, [Parameter(Mandatory)][string]$Revision, [Parameter(Mandatory)][string]$Container)
    if ([string]::IsNullOrEmpty($Revision)) { return $null }
    $r = Invoke-Az -ArgList @('containerapp', 'revision', 'show', '--name', $AppName, '--resource-group', $ResourceGroup, '--revision', $Revision, '--output', 'json') -AllowFail
    if (Test-AzFailed $r) { return $null }
    $main = @(Get-PropPath $r 'properties.template.containers') | Where-Object { $null -ne $_ -and [string](Get-Prop $_ 'name') -eq $Container } | Select-Object -First 1
    return [pscustomobject]@{
        Name              = $Revision
        Image             = if ($main) { [string](Get-Prop $main 'image') } else { '' }
        Active            = [bool](Get-PropPath $r 'properties.active')
        HealthState       = [string](Get-PropPath $r 'properties.healthState')
        ProvisioningState = [string](Get-PropPath $r 'properties.provisioningState')
        RunningState      = [string](Get-PropPath $r 'properties.runningState')
    }
}

function Test-PinnedRevisionReady {
    <# Pure: the pin is done when the app and its latest revision run exactly the digest reference, and that revision is Provisioned, Healthy, active and the latest READY one. #>
    param($App, $Revision, [Parameter(Mandatory)][string]$ExpectedImage)
    if ($null -eq $App -or $null -eq $Revision) { return $false }
    return (($App.Image -eq $ExpectedImage) -and ($Revision.Image -eq $ExpectedImage) -and ($ExpectedImage -match '@sha256:[0-9a-f]{64}$') -and
        ($Revision.Name -eq $App.LatestRevision) -and ($App.LatestReadyRevision -eq $Revision.Name) -and $Revision.Active -and
        ($Revision.ProvisioningState -eq 'Provisioned') -and ($Revision.HealthState -eq 'Healthy'))
}

function Get-AcrPermissionHint {
    return 'The deploying identity needs metadata write on the registry: Owner, Contributor or AcrPush with the registry in "RBAC Registry Permissions" mode (this estate; the deployer is subscription Owner), or Container Registry Repository Writer in ABAC mode.'
}

function Get-AcrTagState {
    <# `az acr repository show --image <repo>:<tag>` -> @{ Digest; WriteEnabled; DeleteEnabled }. Throws when the tag cannot be read or the digest is malformed. #>
    param([Parameter(Mandatory)][string]$AcrName, [Parameter(Mandatory)][string]$Repository, [Parameter(Mandatory)][string]$Tag)
    $s = Invoke-Az -ArgList @('acr', 'repository', 'show', '--name', $AcrName, '--image', "${Repository}:$Tag", '--output', 'json') -AllowFail
    if (Test-AzFailed $s) { throw "S10 pin: cannot read ${Repository}:$Tag in $AcrName ($($s.Error)). $(Get-AcrPermissionHint)" }
    $digest = [string](Get-Prop $s 'digest')
    if ($digest -notmatch $script:PinDigestPattern) { throw "S10 pin: ${Repository}:$Tag in $AcrName returned the unexpected digest '$digest'." }
    $attrs = Get-Prop $s 'changeableAttributes'
    return [pscustomobject]@{ Digest = $digest; WriteEnabled = [bool](Get-Prop $attrs 'writeEnabled' $true); DeleteEnabled = [bool](Get-Prop $attrs 'deleteEnabled' $true) }
}

function Lock-AcrImageTag {
    <#
    Locks <repo>:<tag> (write and delete disabled), then reads the digest the LOCKED tag names and protects that manifest from deletion (write stays enabled on the manifest so a later build
    with identical content can still be tagged). Idempotent. Returns the digest. Throws with the role hint when ACR refuses.
    #>
    param([Parameter(Mandatory)][string]$AcrName, [Parameter(Mandatory)][string]$Repository, [Parameter(Mandatory)][string]$Tag)
    $u = Invoke-Az -ArgList @('acr', 'repository', 'update', '--name', $AcrName, '--image', "${Repository}:$Tag", '--write-enabled', 'false', '--delete-enabled', 'false', '--output', 'none') -AllowFail -Text
    if (Test-AzFailed $u) { throw "S10 pin: the tag lock of ${Repository}:$Tag in $AcrName failed ($($u.Error)). $(Get-AcrPermissionHint)" }
    $state = Get-AcrTagState -AcrName $AcrName -Repository $Repository -Tag $Tag
    if ($state.WriteEnabled -or $state.DeleteEnabled) { throw "S10 pin: ${Repository}:$Tag in $AcrName still reports writeEnabled=$($state.WriteEnabled), deleteEnabled=$($state.DeleteEnabled) after the lock." }
    $m = Invoke-Az -ArgList @('acr', 'repository', 'update', '--name', $AcrName, '--image', "$Repository@$($state.Digest)", '--delete-enabled', 'false', '--output', 'none') -AllowFail -Text
    if (Test-AzFailed $m) { throw "S10 pin: the delete protection of manifest $Repository@$($state.Digest) in $AcrName failed ($($m.Error)). $(Get-AcrPermissionHint)" }
    return $state.Digest
}

function Invoke-ServiceImagePin {
    <#
    .SYNOPSIS Pins one service Container App to the digest of the image it runs (see the file header). Returns [pscustomobject]@{ Service; App; Action; Image; Digest; Tag; Revision; TagLocked; EnvUpdated }.
    .NOTES    Action: 'pinned' (one new revision) or 'already-pinned' (no revision). Throws on any failure, saying what state the app is in.
    #>
    param(
        [Parameter(Mandatory)][string]$Service,
        [Parameter(Mandatory)][string]$Environment,
        [Parameter(Mandatory)][string]$ResourceGroup,
        [Parameter(Mandatory)][string]$AcrName,
        [Parameter(Mandatory)][string]$LoginServer,
        [int]$HealthTimeoutSeconds = 600,
        [int]$PollSeconds = 10,
        [long]$UnixSeconds = 0
    )
    if ($Service -notin @(Get-DemoServiceNames)) { throw "S10 pin: '$Service' is not one of the 8 Container App services." }
    $login = $LoginServer.ToLowerInvariant().TrimEnd('/')
    $appName = Get-DemoServiceAppName -Service $Service -Environment $Environment
    $envKey = Get-DemoServiceImageEnvKey -Service $Service
    $res = [pscustomobject]@{ Service = $Service; App = $appName; Action = ''; Image = ''; Digest = ''; Tag = ''; Revision = ''; TagLocked = $false; EnvUpdated = $false }

    $state = Get-ContainerAppPinState -ResourceGroup $ResourceGroup -AppName $appName -Container $Service
    $live = ConvertFrom-ImageReference $state.Image
    if (-not $live) { throw "S10 pin ($Service): $appName runs '$($state.Image)', which is not a registry image reference this hook understands. Nothing was changed." }
    if ($live.Registry -ne $login) { throw "S10 pin ($Service): $appName runs '$($state.Image)', which is not from the estate registry $login (still the provision placeholder? run 'azd deploy $Service' first). Nothing was changed." }
    $envRef = ConvertFrom-ImageReference ([string](Get-EnvValue -Name $envKey -Default ''))

    if ($live.IsDigest) {
        # Idempotent path: no new revision. Finish a tag lock an interrupted run left undone, but only for the tag azd recorded AND only when it names the digest the app runs.
        $target = "$login/$($live.Repository)@$($live.Digest)"
        $res.Action = 'already-pinned'; $res.Image = $target; $res.Digest = $live.Digest; $res.Revision = $state.LatestRevision
        if ($envRef -and -not $envRef.IsDigest -and $envRef.Registry -eq $login -and $envRef.Repository -eq $live.Repository) {
            $res.Tag = $envRef.Tag
            $t = $null
            try { $t = Get-AcrTagState -AcrName $AcrName -Repository $live.Repository -Tag $envRef.Tag } catch { Write-Warn "S10 ${Service}: the recorded tag $($envRef.Tag) cannot be read ($($_.Exception.Message)); the app is pinned, the tag is not checked." }
            if ($t -and $t.Digest -eq $live.Digest) {
                if ($t.WriteEnabled -or $t.DeleteEnabled) { $null = Lock-AcrImageTag -AcrName $AcrName -Repository $live.Repository -Tag $envRef.Tag; Write-Step "S10 ${Service}: tag $($envRef.Tag) locked (left unlocked by an earlier run)." }
                $res.TagLocked = $true
            }
            elseif ($t) { Write-Warn "S10 ${Service}: azd value $envKey names tag $($envRef.Tag) (digest $($t.Digest)), not the digest $appName runs; that tag is left as it is." }
        }
        if ((Get-EnvValue -Name $envKey -Default '') -ne $target) { Set-AzdEnvValue -Name $envKey -Value $target -Environment $Environment; $res.EnvUpdated = $true }
        Write-Step "S10 ${Service}: $appName already runs $target (no new revision)."
        return $res
    }

    if ($envRef -and -not $envRef.IsDigest -and ($envRef.Repository -ne $live.Repository -or $envRef.Tag -ne $live.Tag)) {
        Write-Warn "S10 ${Service}: azd value $envKey is '$(Get-EnvValue -Name $envKey)' but $appName runs '$($state.Image)'; the LIVE image is pinned."
    }
    $res.Tag = $live.Tag
    # Lock first, then read the digest of the locked tag: the tag cannot move between the read and the update.
    $digest = Lock-AcrImageTag -AcrName $AcrName -Repository $live.Repository -Tag $live.Tag
    $res.TagLocked = $true
    $target = "$login/$($live.Repository)@$digest"
    $res.Image = $target; $res.Digest = $digest
    $suffix = New-PinRevisionSuffix -UnixSeconds $UnixSeconds
    Write-Step "S10 ${Service}: $appName $($live.Tag) -> $target (new revision $appName--$suffix)."
    $u = Invoke-Az -ArgList @('containerapp', 'update', '--name', $appName, '--resource-group', $ResourceGroup, '--container-name', $Service, '--image', $target, '--revision-suffix', $suffix, '--output', 'none') -AllowFail -Text
    if (Test-AzFailed $u) {
        $again = Get-ContainerAppPinState -ResourceGroup $ResourceGroup -AppName $appName -Container $Service
        if ($again.Image -ne $target) {
            throw "S10 pin ($Service) FAILED: az containerapp update was refused ($($u.Error)). $appName still runs $($state.Image); that tag is now locked, so its content cannot change. Re-run: azd hooks run postdeploy --service $Service (or pwsh Demo/scripts/hooks/Pin-ServiceImages.ps1 -Service $Service)."
        }
        Write-Warn "S10 ${Service}: az containerapp update returned an error ($($u.Error)) but $appName already shows $target; checking the revision health."
    }

    $pinObs = @{ App = $null; Rev = $null; Failed = $false }
    $ok = Wait-Until -What "$appName on $target, Healthy" -TimeoutSeconds $HealthTimeoutSeconds -IntervalSeconds $PollSeconds -Condition {
        $pinObs.App = Get-ContainerAppPinState -ResourceGroup $ResourceGroup -AppName $appName -Container $Service
        $pinObs.Rev = Get-ContainerAppRevisionState -ResourceGroup $ResourceGroup -AppName $appName -Revision $pinObs.App.LatestRevision -Container $Service
        if ($pinObs.Rev -and $pinObs.Rev.Image -eq $target -and $pinObs.Rev.ProvisioningState -eq 'Failed') { $pinObs.Failed = $true; return $true }
        Test-PinnedRevisionReady -App $pinObs.App -Revision $pinObs.Rev -ExpectedImage $target
    }
    $seen = if ($pinObs.Rev) { "latest revision $($pinObs.Rev.Name): image $($pinObs.Rev.Image), provisioning $($pinObs.Rev.ProvisioningState), health $($pinObs.Rev.HealthState), running $($pinObs.Rev.RunningState), active $($pinObs.Rev.Active); latest ready $($pinObs.App.LatestReadyRevision)" } else { 'the latest revision could not be read' }
    if ($pinObs.Failed -or -not $ok) {
        throw "S10 pin ($Service) FAILED: $appName did not reach a Healthy revision on $target within $HealthTimeoutSeconds s ($seen). Single revision mode keeps the previous ready revision serving until the new one is ready. Inspect: az containerapp revision list -n $appName -g $ResourceGroup -o table. Re-run the pin, or roll forward with azd deploy $Service."
    }
    $res.Revision = $pinObs.Rev.Name
    Set-AzdEnvValue -Name $envKey -Value $target -Environment $Environment
    $res.EnvUpdated = $true
    $res.Action = 'pinned'
    Write-Step "S10 ${Service}: $appName runs $target on revision $($res.Revision) (Healthy); tag $($live.Tag) locked; $envKey updated."
    return $res
}

function Invoke-DemoImagePinRun {
    <# Pins each service in turn; a failure does not stop the others. Returns the results; throws ONE message naming every failed service at the end. #>
    param(
        [Parameter(Mandatory)][string[]]$Services,
        [Parameter(Mandatory)][string]$Environment,
        [Parameter(Mandatory)][string]$ResourceGroup,
        [Parameter(Mandatory)][string]$AcrName,
        [Parameter(Mandatory)][string]$LoginServer,
        [int]$HealthTimeoutSeconds = 600,
        [int]$PollSeconds = 10
    )
    $results = [System.Collections.Generic.List[object]]::new()
    $failures = [System.Collections.Generic.List[string]]::new()
    foreach ($s in $Services) {
        try { $results.Add((Invoke-ServiceImagePin -Service $s -Environment $Environment -ResourceGroup $ResourceGroup -AcrName $AcrName -LoginServer $LoginServer -HealthTimeoutSeconds $HealthTimeoutSeconds -PollSeconds $PollSeconds)) }
        catch { $failures.Add("$s -> $($_.Exception.Message)") }
    }
    foreach ($r in $results) { Write-Host ("  {0,-18} {1,-15} {2}" -f $r.Service, $r.Action, $r.Image) }
    if ($failures.Count -gt 0) { throw ("S10 digest pin FAILED for $($failures.Count) of $(@($Services).Count) service(s):`n  " + ($failures -join "`n  ")) }
    return $results.ToArray()
}
