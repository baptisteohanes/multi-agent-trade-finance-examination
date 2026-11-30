#requires -Version 7.0
<#
.SYNOPSIS  Offline self-test of the S10 digest pin (lib/ServiceImagePin.ps1, Pin-ServiceImages.ps1, the azure.yaml service hooks). No Azure call: az and azd are mocked by a small
           simulated estate (Container Apps, revisions, ACR tags and manifests).
.DESCRIPTION
    Covers: image reference parsing, target resolution (service folder, -Service, -All), tag -> digest pin (lock BEFORE the digest read and BEFORE the app update, the update arguments,
    one revision, Healthy wait, azd value), the already-pinned no-op (no revision, completes an unfinished tag lock, never locks a tag of another digest), the failure paths (lock refused,
    update refused, revision unhealthy until the timeout, revision Failed, placeholder or foreign registry, malformed digest), the multi-service run (a failure does not stop the others,
    one message at the end), the non-zero exit of the script, and static rules (azure.yaml has one service postdeploy hook per Container App service and none for the Function app, the
    pin ignores DEMO_DEFER_POSTDEPLOY, container-app.bicep keeps the live image on re-provision).
    Run:  pwsh -NoProfile -File Demo/scripts/hooks/tests/Test-ServiceImagePin.ps1
#>
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$hooksRoot = Split-Path -Parent $PSScriptRoot
$demoRoot = (Resolve-Path (Join-Path $hooksRoot '../..')).Path
. (Join-Path $hooksRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $hooksRoot 'lib/HookCommon.ps1')
. (Join-Path $hooksRoot 'lib/ServiceImagePin.ps1')

$pass = 0; $fail = 0
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }
function Fail([int]$Code, [string]$Msg = 'err') { return [pscustomobject]@{ AzFailed = $true; ExitCode = $Code; Error = $Msg } }

$LOGIN = 'crtest.azurecr.io'; $ACR = 'crtest'; $RG = 'rg-cs22demo-tdev-sdc'; $ENVN = 'tdev'
$D1 = 'sha256:' + ('a' * 64); $D2 = 'sha256:' + ('b' * 64)

# ---------------------------------------------------------------------------------------------------------------
# Simulated estate
# ---------------------------------------------------------------------------------------------------------------
function New-World {
    $w = @{
        apps = @{}; revisions = @{}; tags = @{}; manifests = @{}; calls = [System.Collections.Generic.List[string]]::new()
        failLock = $false; failUpdate = $false; updateAppliesAnyway = $false; health = 'Healthy'; prov = 'Provisioned'; badDigest = $false
    }
    return $w
}
function Add-App([string]$Svc, [string]$Image, [switch]$Sidecar) {
    $name = "ca-$Svc-$ENVN"; $rev = "$name--azd-1"
    $script:W.apps[$name] = @{ svc = $Svc; image = $Image; latest = $rev; ready = $rev; sidecar = [bool]$Sidecar }
    $script:W.revisions[$rev] = @{ image = $Image; active = $true; health = 'Healthy'; prov = 'Provisioned'; running = 'Running' }
}
function Add-Tag([string]$Repo, [string]$Tag, [string]$Digest, [bool]$Write = $true, [bool]$Delete = $true) { $script:W.tags["${Repo}:$Tag"] = @{ digest = $Digest; write = $Write; delete = $Delete } }
function Get-ArgAfter($List, [string]$Name) { $i = [array]::IndexOf([string[]]$List, $Name); if ($i -ge 0 -and $i + 1 -lt $List.Count) { return $List[$i + 1] } return $null }
function Get-AppJson([string]$Name) {
    $a = $script:W.apps[$Name]
    $containers = @([pscustomobject]@{ name = $a.svc; image = $a.image })
    if ($a.sidecar) { $containers += [pscustomobject]@{ name = 'clamav'; image = "$LOGIN/clamav/clamav@$D2" } }
    return [pscustomobject]@{ properties = [pscustomobject]@{ latestRevisionName = $a.latest; latestReadyRevisionName = $a.ready; template = [pscustomobject]@{ containers = $containers } } }
}
function Invoke-Az {
    param([string[]]$ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin, [switch]$SafeToRepeat)
    $script:W.calls.Add(($ArgList -join ' '))
    $head = ($ArgList[0..2] -join ' ')
    if ($head -eq 'containerapp show --name') { return (Get-AppJson (Get-ArgAfter $ArgList '--name')) }
    if ($head -eq 'containerapp revision show') {
        $rev = $script:W.revisions[(Get-ArgAfter $ArgList '--revision')]; if (-not $rev) { return (Fail 3 'ResourceNotFound') }
        $app = $script:W.apps[(Get-ArgAfter $ArgList '--name')]
        return [pscustomobject]@{ properties = [pscustomobject]@{ active = $rev.active; healthState = $rev.health; provisioningState = $rev.prov; runningState = $rev.running; template = [pscustomobject]@{ containers = @([pscustomobject]@{ name = $app.svc; image = $rev.image }) } } }
    }
    if ($head -eq 'containerapp update --name') {
        $name = Get-ArgAfter $ArgList '--name'; $img = Get-ArgAfter $ArgList '--image'; $sfx = Get-ArgAfter $ArgList '--revision-suffix'
        if ($script:W.failUpdate -and -not $script:W.updateAppliesAnyway) { return (Fail 1 'ContainerAppOperationError: simulated refusal') }
        $a = $script:W.apps[$name]; $old = $a.latest; $rev = "$name--$sfx"
        $a.image = $img; $a.latest = $rev
        $script:W.revisions[$rev] = @{ image = $img; active = $true; health = $script:W.health; prov = $script:W.prov; running = 'Running' }
        if ($script:W.health -eq 'Healthy' -and $script:W.prov -eq 'Provisioned') { $a.ready = $rev; $script:W.revisions[$old].active = $false }
        if ($script:W.failUpdate) { return (Fail 1 'transport: connection reset after the request was sent') }
        return ''
    }
    if ($head -eq 'acr repository update') {
        if ($script:W.failLock) { return (Fail 1 "unauthorized: authentication required (403 Forbidden)") }
        $img = Get-ArgAfter $ArgList '--image'
        $we = Get-ArgAfter $ArgList '--write-enabled'; $de = Get-ArgAfter $ArgList '--delete-enabled'
        if ($img -match '@') { $m = $script:W.manifests[$img]; if (-not $m) { $m = @{ write = $true; delete = $true }; $script:W.manifests[$img] = $m } }
        else { $m = $script:W.tags[$img]; if (-not $m) { return (Fail 1 'MANIFEST_UNKNOWN') } }
        if ($we) { $m.write = ($we -eq 'true') }; if ($de) { $m.delete = ($de -eq 'true') }
        return ''
    }
    if ($head -eq 'acr repository show') {
        $t = $script:W.tags[(Get-ArgAfter $ArgList '--image')]; if (-not $t) { return (Fail 1 'MANIFEST_UNKNOWN') }
        $dg = if ($script:W.badDigest) { 'sha256:short' } else { $t.digest }
        return [pscustomobject]@{ digest = $dg; changeableAttributes = [pscustomobject]@{ writeEnabled = $t.write; deleteEnabled = $t.delete; readEnabled = $true; listEnabled = $true } }
    }
    throw "unexpected az call: $($ArgList -join ' ')"
}
$script:azdCalls = [System.Collections.Generic.List[string]]::new()
function azd { $script:azdCalls.Add(($args -join ' ')); $global:LASTEXITCODE = 0 }
function Start-Sleep { param([Parameter(Position = 0)][double]$Seconds = 0, [int]$Milliseconds = 0) [System.Threading.Thread]::Sleep(20) }
function Reset-Case { $script:W = New-World; $script:azdCalls.Clear(); Get-ChildItem Env: | Where-Object { $_.Name -like 'SERVICE_*_IMAGE_NAME' } | ForEach-Object { Remove-Item "Env:$($_.Name)" } }
function Pin([string]$Svc, [int]$Timeout = 30) { return (Invoke-ServiceImagePin -Service $Svc -Environment $ENVN -ResourceGroup $RG -AcrName $ACR -LoginServer $LOGIN -HealthTimeoutSeconds $Timeout -PollSeconds 1 -UnixSeconds 1800000000) }
function Count-Calls([string]$Prefix) { return @($script:W.calls | Where-Object { $_.StartsWith($Prefix) }).Count }
function Index-Of([string]$Prefix) { for ($i = 0; $i -lt $script:W.calls.Count; $i++) { if ($script:W.calls[$i].StartsWith($Prefix)) { return $i } } return -1 }

# ---------------------------------------------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------------------------------------------
$r = ConvertFrom-ImageReference "$LOGIN/cs22-demo/workbench-tdev:azd-deploy-1795723833"
Assert 'parse: tag reference (registry, nested repository, tag; not a digest)' (($r.Registry -eq $LOGIN) -and ($r.Repository -eq 'cs22-demo/workbench-tdev') -and ($r.Tag -eq 'azd-deploy-1795723833') -and (-not $r.IsDigest))
$r = ConvertFrom-ImageReference "$LOGIN/cs22-demo/workbench-tdev@$D1"
Assert 'parse: digest reference' (($r.IsDigest) -and ($r.Digest -eq $D1) -and ($null -eq $r.Tag) -and ($r.Repository -eq 'cs22-demo/workbench-tdev'))
$r = ConvertFrom-ImageReference "$LOGIN/cs22-demo/workbench-tdev:t1@$D1"
Assert 'parse: tag plus digest counts as a digest reference' (($r.IsDigest) -and ($r.Tag -eq 't1') -and ($r.Digest -eq $D1))
Assert 'parse: the provision placeholder parses with its own registry' ((ConvertFrom-ImageReference 'mcr.microsoft.com/dotnet/samples:aspnetapp-10.0').Registry -eq 'mcr.microsoft.com')
Assert 'parse: no registry host, no tag or digest, malformed digest, empty -> $null' (($null -eq (ConvertFrom-ImageReference 'library/python:3.12')) -and ($null -eq (ConvertFrom-ImageReference "$LOGIN/cs22-demo/x")) -and ($null -eq (ConvertFrom-ImageReference "$LOGIN/cs22-demo/x@sha256:abc")) -and ($null -eq (ConvertFrom-ImageReference '')))
Assert 'azd key and app name follow azd and azure.yaml' (((Get-DemoServiceImageEnvKey 'sim-trade-finance') -eq 'SERVICE_SIM_TRADE_FINANCE_IMAGE_NAME') -and ((Get-DemoServiceAppName -Service 'docs-service' -Environment 'demo') -eq 'ca-docs-service-demo'))
Assert 'revision suffix pin-<epoch> (azd uses azd-<epoch>); revision name fits' (((New-PinRevisionSuffix -UnixSeconds 1800000000) -eq 'pin-1800000000') -and (("ca-sim-trade-finance-demo--" + (New-PinRevisionSuffix)).Length -le 54))
Assert 'targets: -All is the 8 Container App services (no workflow)' ((@(Resolve-PinTargets -All).Count -eq 8) -and ('workflow' -notin @(Resolve-PinTargets -All)))
Assert 'targets: the service folder azd runs the hook from' ((@(Resolve-PinTargets -Location (Join-Path $demoRoot 'src/sim-screening')) -join ',') -eq 'sim-screening')
Assert 'targets: -Service accepted, unknown or workflow refused, a non-service folder refused' (((@(Resolve-PinTargets -Service 'workbench', 'docs-service') -join ',') -eq 'workbench,docs-service') -and ((Throws { Resolve-PinTargets -Service 'workflow' }) -match 'unknown service') -and ((Throws { Resolve-PinTargets -Location $demoRoot }) -match 'Pass -Service'))

# ---------------------------------------------------------------------------------------------------------------
# Tag -> digest pin (happy path)
# ---------------------------------------------------------------------------------------------------------------
Reset-Case
Add-App 'docs-service' "$LOGIN/cs22-demo/docs-service-tdev:azd-deploy-1" -Sidecar
Add-Tag 'cs22-demo/docs-service-tdev' 'azd-deploy-1' $D1
$env:SERVICE_DOCS_SERVICE_IMAGE_NAME = "$LOGIN/cs22-demo/docs-service-tdev:azd-deploy-1"
$res = Pin 'docs-service'
$want = "$LOGIN/cs22-demo/docs-service-tdev@$D1"
Assert 'pin: tag resolved to its digest and the app runs <acr>/<repo>@sha256 (Action pinned)' (($res.Action -eq 'pinned') -and ($res.Image -eq $want) -and ($script:W.apps['ca-docs-service-tdev'].image -eq $want))
Assert 'pin: exactly ONE containerapp update, on the main container (sidecar untouched), suffix pin-<epoch>' ((Count-Calls 'containerapp update') -eq 1) "$($script:W.calls -join ' | ')"
$upd = @($script:W.calls | Where-Object { $_.StartsWith('containerapp update') })[0]
Assert 'pin: update arguments: --container-name docs-service --image <digest ref> --revision-suffix pin-1800000000' (($upd -match '--container-name docs-service ') -and ($upd -match [regex]::Escape("--image $want ")) -and ($upd -match '--revision-suffix pin-1800000000'))
Assert 'pin: tag locked (write and delete disabled) and its manifest delete-protected' ((-not $script:W.tags['cs22-demo/docs-service-tdev:azd-deploy-1'].write) -and (-not $script:W.tags['cs22-demo/docs-service-tdev:azd-deploy-1'].delete) -and (-not $script:W.manifests["cs22-demo/docs-service-tdev@$D1"].delete) -and $res.TagLocked)
Assert 'pin: the lock comes BEFORE the digest read and BEFORE the app update (the tag cannot move in between)' (((Index-Of 'acr repository update') -lt (Index-Of 'acr repository show')) -and ((Index-Of 'acr repository show') -lt (Index-Of 'containerapp update')))
Assert 'pin: the Healthy check read the new revision' (((Count-Calls 'containerapp revision show') -ge 1) -and ($res.Revision -eq 'ca-docs-service-tdev--pin-1800000000'))
Assert 'pin: azd env SERVICE_DOCS_SERVICE_IMAGE_NAME = the digest reference' ((@($script:azdCalls | Where-Object { $_ -eq "env set SERVICE_DOCS_SERVICE_IMAGE_NAME $want -e tdev --no-prompt" }).Count -eq 1) -and ($env:SERVICE_DOCS_SERVICE_IMAGE_NAME -eq $want))

# ---------------------------------------------------------------------------------------------------------------
# Idempotence: already pinned
# ---------------------------------------------------------------------------------------------------------------
$callsBefore = $script:W.calls.Count; $script:azdCalls.Clear()
$res2 = Pin 'docs-service'
$after = @($script:W.calls | Select-Object -Skip $callsBefore)
Assert 'idempotent: a second run is a no-op (already-pinned, no update, no ACR write, no azd write)' (($res2.Action -eq 'already-pinned') -and (@($after | Where-Object { $_ -match '^(containerapp update|acr repository update)' }).Count -eq 0) -and ($script:azdCalls.Count -eq 0)) "$($after -join ' | ')"

Reset-Case
Add-App 'workbench' "$LOGIN/cs22-demo/workbench-tdev@$D1"
Add-Tag 'cs22-demo/workbench-tdev' 'azd-deploy-9' $D1   # an earlier run pinned the app but stopped before the lock
$env:SERVICE_WORKBENCH_IMAGE_NAME = "$LOGIN/cs22-demo/workbench-tdev:azd-deploy-9"
$res3 = Pin 'workbench'
Assert 'already pinned + azd still names the tag of THAT digest: the unfinished lock is completed, no revision, azd value aligned' (($res3.Action -eq 'already-pinned') -and ((Count-Calls 'containerapp update') -eq 0) -and (-not $script:W.tags['cs22-demo/workbench-tdev:azd-deploy-9'].write) -and $res3.TagLocked -and ($env:SERVICE_WORKBENCH_IMAGE_NAME -eq "$LOGIN/cs22-demo/workbench-tdev@$D1"))

Reset-Case
Add-App 'workbench' "$LOGIN/cs22-demo/workbench-tdev@$D1"
Add-Tag 'cs22-demo/workbench-tdev' 'azd-deploy-10' $D2
$env:SERVICE_WORKBENCH_IMAGE_NAME = "$LOGIN/cs22-demo/workbench-tdev:azd-deploy-10"
$res4 = Pin 'workbench'
Assert 'already pinned + azd names a tag of ANOTHER digest: that tag is not locked, the app is not touched' (($res4.Action -eq 'already-pinned') -and $script:W.tags['cs22-demo/workbench-tdev:azd-deploy-10'].write -and ((Count-Calls 'acr repository update') -eq 0) -and ((Count-Calls 'containerapp update') -eq 0))

# ---------------------------------------------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------------------------------------------
Reset-Case
Add-App 'mcp-adapters' "$LOGIN/cs22-demo/mcp-adapters-tdev:azd-deploy-2"; Add-Tag 'cs22-demo/mcp-adapters-tdev' 'azd-deploy-2' $D1
$script:W.failLock = $true
$e = Throws { Pin 'mcp-adapters' }
Assert 'lock refused (403): throws with the role hint, the app is NOT updated, no azd write' (($e -match 'tag lock') -and ($e -match 'AcrPush') -and ((Count-Calls 'containerapp update') -eq 0) -and ($script:azdCalls.Count -eq 0)) $e

Reset-Case
Add-App 'mcp-adapters' "$LOGIN/cs22-demo/mcp-adapters-tdev:azd-deploy-2"; Add-Tag 'cs22-demo/mcp-adapters-tdev' 'azd-deploy-2' $D1
$script:W.failUpdate = $true
$e = Throws { Pin 'mcp-adapters' }
Assert 'update refused: throws FAILED, says the app still runs the tag (now locked) and how to re-run; no azd write' (($e -match 'FAILED') -and ($e -match 'still runs') -and ($e -match 'azd hooks run postdeploy --service mcp-adapters') -and ($script:W.apps['ca-mcp-adapters-tdev'].image -match ':azd-deploy-2$') -and ($script:azdCalls.Count -eq 0)) $e

Reset-Case
Add-App 'mcp-adapters' "$LOGIN/cs22-demo/mcp-adapters-tdev:azd-deploy-2"; Add-Tag 'cs22-demo/mcp-adapters-tdev' 'azd-deploy-2' $D1
$script:W.failUpdate = $true; $script:W.updateAppliesAnyway = $true
$res5 = Pin 'mcp-adapters'
Assert 'update reported an error but went through (transport reset): the health check decides, the pin completes' (($res5.Action -eq 'pinned') -and ($script:W.apps['ca-mcp-adapters-tdev'].image -eq "$LOGIN/cs22-demo/mcp-adapters-tdev@$D1"))

Reset-Case
Add-App 'sim-screening' "$LOGIN/cs22-demo/sim-screening-tdev:azd-deploy-3"; Add-Tag 'cs22-demo/sim-screening-tdev' 'azd-deploy-3' $D1
$script:W.health = 'Unhealthy'; $script:W.prov = 'Provisioning'
$e = Throws { Pin 'sim-screening' -Timeout 1 }
Assert 'revision never Healthy: throws after the timeout with the observed state; no azd write' (($e -match 'did not reach a Healthy revision') -and ($e -match 'health Unhealthy') -and ($e -match 'revision list') -and ($script:azdCalls.Count -eq 0)) $e

Reset-Case
Add-App 'sim-screening' "$LOGIN/cs22-demo/sim-screening-tdev:azd-deploy-3"; Add-Tag 'cs22-demo/sim-screening-tdev' 'azd-deploy-3' $D1
$script:W.health = 'None'; $script:W.prov = 'Failed'
$t0 = Get-Date
$e = Throws { Pin 'sim-screening' -Timeout 60 }
Assert 'revision provisioning Failed: throws at once (does not wait for the timeout)' (($e -match 'provisioning Failed') -and (((Get-Date) - $t0).TotalSeconds -lt 20)) $e

Reset-Case
Add-App 'sim-core-banking' 'mcr.microsoft.com/dotnet/samples:aspnetapp-10.0'
$e = Throws { Pin 'sim-core-banking' }
Assert 'placeholder image: refused before any write ("run azd deploy first")' (($e -match 'not from the estate registry') -and ($e -match 'azd deploy sim-core-banking') -and ((Count-Calls 'acr repository update') -eq 0) -and ((Count-Calls 'containerapp update') -eq 0)) $e

Reset-Case
Add-App 'sim-core-banking' "otherregistry.azurecr.io/x/y:1"
Assert 'foreign registry: refused, nothing changed' (((Throws { Pin 'sim-core-banking' }) -match 'not from the estate registry') -and ($script:W.calls.Count -eq 1))

Reset-Case
Add-App 'sim-payment-hub' "$LOGIN/cs22-demo/sim-payment-hub-tdev:azd-deploy-4"; Add-Tag 'cs22-demo/sim-payment-hub-tdev' 'azd-deploy-4' $D1
$script:W.badDigest = $true
Assert 'malformed digest from ACR: throws, the app is not updated' (((Throws { Pin 'sim-payment-hub' }) -match 'unexpected digest') -and ((Count-Calls 'containerapp update') -eq 0))

# ---------------------------------------------------------------------------------------------------------------
# Multi-service run (the one-off -All)
# ---------------------------------------------------------------------------------------------------------------
Reset-Case
Add-App 'workbench' "$LOGIN/cs22-demo/workbench-tdev:azd-deploy-5"; Add-Tag 'cs22-demo/workbench-tdev' 'azd-deploy-5' $D1
Add-App 'approval-service' 'mcr.microsoft.com/dotnet/samples:aspnetapp-10.0'
Add-App 'sim-trade-finance' "$LOGIN/cs22-demo/sim-trade-finance-tdev@$D2"
$e = Throws { Invoke-DemoImagePinRun -Services @('workbench', 'approval-service', 'sim-trade-finance') -Environment $ENVN -ResourceGroup $RG -AcrName $ACR -LoginServer $LOGIN -HealthTimeoutSeconds 30 -PollSeconds 1 }
Assert 'run: a failing service does not stop the others; one message names only the failed one' (($e -match 'FAILED for 1 of 3') -and ($e -match 'approval-service') -and ($e -notmatch 'workbench ->') -and ($script:W.apps['ca-workbench-tdev'].image -eq "$LOGIN/cs22-demo/workbench-tdev@$D1")) $e

# ---------------------------------------------------------------------------------------------------------------
# Script exit code and static rules
# ---------------------------------------------------------------------------------------------------------------
$pwshExe = (Get-Process -Id $PID).Path
$null = & $pwshExe -NoProfile -NonInteractive -File (Join-Path $hooksRoot 'Pin-ServiceImages.ps1') -Service 'workflow' 2>&1
Assert 'Pin-ServiceImages.ps1 exits non-zero on failure (unknown service, before any sign-in)' ($LASTEXITCODE -ne 0)
Push-Location -LiteralPath $demoRoot
try { $null = & $pwshExe -NoProfile -NonInteractive -File (Join-Path $hooksRoot 'Pin-ServiceImages.ps1') 2>&1; $code = $LASTEXITCODE } finally { Pop-Location }
Assert 'Pin-ServiceImages.ps1 run from a non-service folder without -Service/-All exits non-zero' ($code -ne 0)

$azy = Get-Content (Join-Path $demoRoot 'azure.yaml') -Raw
$hooked = [regex]::Matches($azy, '(?ms)^  (?<svc>[a-z-]+):\r?\n    project: \./src/\k<svc>\r?\n(?:(?!^  [a-z]).)*?^    hooks:\r?\n(?:(?!^  [a-z]).)*?postdeploy:\r?\n        shell: pwsh\r?\n        run: \.\./\.\./scripts/hooks/Pin-ServiceImages\.ps1\r?\n        interactive: true\r?\n        continueOnError: false') | ForEach-Object { $_.Groups['svc'].Value }
Assert 'azure.yaml: exactly the 8 Container App services carry the S10 service postdeploy hook (continueOnError false); the Function app does not' (((@($hooked | Sort-Object) -join ',') -eq (@(Get-DemoServiceNames | Sort-Object) -join ',')) -and ($hooked -notcontains 'workflow')) "$($hooked -join ',')"
Assert 'azure.yaml: the hook path resolves from each service folder' (@(Get-DemoServiceNames | Where-Object { -not (Test-Path (Join-Path (Join-Path $demoRoot "src/$_") '../../scripts/hooks/Pin-ServiceImages.ps1')) }).Count -eq 0)
$pinSrc = (Get-Content (Join-Path $hooksRoot 'Pin-ServiceImages.ps1') -Raw) + (Get-Content (Join-Path $hooksRoot 'lib/ServiceImagePin.ps1') -Raw)
$pinCode = $pinSrc -replace '(?s)<#.*?#>', '' -replace '(?m)^\s*#.*$', ''
Assert 'the pin never reads DEMO_DEFER_POSTDEPLOY (it runs after every service deploy) and the project postdeploy still defers only itself' (($pinCode -notmatch 'DEMO_DEFER_POSTDEPLOY') -and ((Get-Content (Join-Path $hooksRoot 'postdeploy.ps1') -Raw) -match "DEMO_DEFER_POSTDEPLOY' -Default 'false'\) -eq 'true'\) \{ Write-Step 'postdeploy deferred"))
Assert 'the pin never deploys, provisions or deletes (no what-if, no azd command but `env set`, no acr build/delete, no containerapp delete/up)' (($pinCode -notmatch "'(what-if|delete|purge|up)'|'acr', 'build'|&\s*azd\b") -and ($pinCode -notmatch '(?m)^\s*azd\s'))
$bicep = Get-Content (Join-Path $demoRoot 'infra/modules/compute/container-app.bicep') -Raw
Assert 'container-app.bicep keeps the LIVE image of an existing app on re-provision (the digest stays), and the header no longer claims azd deploys by digest' (($bicep -match "var image = exists \? existingApp!\.properties\.template\.containers\[0\]\.image : placeholderImage") -and ($bicep -notmatch 'by digest after\s*\r?\n?//\s*`azd deploy`'))

Write-Host ''
Write-Host "Test-ServiceImagePin: $pass passed, $fail failed" -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail -gt 0) { exit 1 }
