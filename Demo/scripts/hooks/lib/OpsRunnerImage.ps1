#requires -Version 7.0
<#
.SYNOPSIS
    Registry image steps of the postprovision hook: stage and build the `ops-runner` image with `az acr build`, and point the job at it by digest. (ClamAV is imported by preprovision, DEV-065.)
    Dot-source after HookCommon.ps1.
.DESCRIPTION
    * The build context is STAGED under `Demo/.build/ops-runner/ctx` (gitignored) from read-only sources: `Demo/scripts/hooks/ops-runner/**` plus a copy of `Demo/data/schema/**`,
      `Demo/data/dataset/**`, `Demo/data/generator/**` (only what `Demo/data/generator/image-context.json` includes, minus its excludes: no tests, tools, dev or `.in` locks, README, caches),
      `Demo/scripts/seed/payload/**` and `Demo/src/common/**` (nothing of those phases is edited). The Dockerfile installs `payload/generator/requirements.lock` with `--require-hashes`
      (the seed modes import `tfdemo_dataset`), so staging refuses a tree without it. A seed payload that is absent is still reported as `not-built` by the runner.
    * G0 D11 / DEV-017: `az acr build` checks `--file` against the WORKING DIRECTORY (azd runs the hooks from `Demo/`). The build is therefore called with an explicit context path and an
      ABSOLUTE `--file` path to the staged Dockerfile, never relying on the working directory (`Get-OpsRunnerAcrBuildArgs`).
    * The image tag is a hash of the staged content (the PAYLOAD.json marker is written with a fixed key order), so an unchanged context is not rebuilt. The job is pointed at the image by DIGEST (`<acr>/ops-runner@sha256:...`).
    * No secret is in the image: the Dockerfile and the staged files contain none (a scan of the staged tree refuses `.env`, keys and obvious secret patterns).
    * ClamAV is imported by `az acr import` in PREPROVISION, by the pinned digest of Demo/infra/clamav-image.json (acr/AcrClamAv.ps1; no deployment script: a script needs a key-enabled storage account, which the inherited policy forbids; DEV-104).
#>
Set-StrictMode -Version Latest

$script:OpsRunnerRepo = 'ops-runner'

function Get-OpsRunnerSourceDir { return (Join-Path (Get-DemoRoot) 'scripts/hooks/ops-runner') }

function Copy-FilteredTree {
    <# Copies a folder, skipping caches, virtual environments, tests and compiled files. Returns the number of files copied (0 when the source does not exist). #>
    param([Parameter(Mandatory)][string]$Source, [Parameter(Mandatory)][string]$Destination, [switch]$IncludeTests)
    if (-not (Test-Path $Source)) { return 0 }
    $skipDir = '(^|[\\/])(__pycache__|\.venv|venv|\.pytest_cache|\.mypy_cache|\.ruff_cache|node_modules|\.git|\.build)([\\/]|$)'
    $skipFile = '\.(pyc|pyo)$|^\.env|\.(pem|key|pfx|p12)$|^local\.settings\.json$'
    $root = (Resolve-Path $Source).Path
    $n = 0
    foreach ($f in Get-ChildItem -Path $root -Recurse -File -Force) {
        $rel = [System.IO.Path]::GetRelativePath($root, $f.FullName)
        if ($rel -match $skipDir) { continue }
        if (-not $IncludeTests -and $rel -match '(^|[\\/])tests([\\/]|$)') { continue }
        if ($f.Name -match $skipFile) { continue }
        $dest = Join-Path $Destination $rel
        $dir = Split-Path $dest -Parent
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        Copy-Item -Path $f.FullName -Destination $dest -Force
        $n++
    }
    return $n
}

function Copy-GeneratorPayload {
    <#
    Stages the generator for the job image from Demo/data/generator/image-context.json (its `include` list, minus its `exclude` patterns), so tests, tools, dev and `.in` locks, README, `.gitignore`
    and caches stay out of the image. The manifest is read at staging time, so the two cannot drift. Without a manifest the whole generator is copied through Copy-FilteredTree (tests and caches
    skipped). Returns the number of files copied (0 when the generator does not exist).
    #>
    param([Parameter(Mandatory)][string]$Source, [Parameter(Mandatory)][string]$Destination)
    if (-not (Test-Path $Source)) { return 0 }
    $manifestPath = Join-Path $Source 'image-context.json'
    if (-not (Test-Path $manifestPath)) { return Copy-FilteredTree -Source $Source -Destination $Destination }
    $manifest = Get-Content -Raw -Path $manifestPath | ConvertFrom-Json
    $include = @($manifest.include)
    $exclude = @($manifest.exclude)
    if ($include.Count -eq 0) { throw "$manifestPath has an empty include list: the job image would hold no generator." }
    $root = (Resolve-Path $Source).Path
    $n = 0
    foreach ($entry in $include) {
        $p = Join-Path $root (([string]$entry).TrimEnd('/', '\'))
        if (-not (Test-Path $p)) { throw "image-context.json includes '$entry' but $p does not exist." }
        $files = if ((Get-Item $p).PSIsContainer) { @(Get-ChildItem -Path $p -Recurse -File -Force) } else { @(Get-Item $p) }
        foreach ($f in $files) {
            $rel = [System.IO.Path]::GetRelativePath($root, $f.FullName).Replace('\', '/')
            if ($rel -match '(^|/)(__pycache__|\.venv|venv|\.pytest_cache|\.mypy_cache|\.ruff_cache|node_modules|\.git|\.build)(/|$)') { continue }
            if ($f.Name -match '\.(pyc|pyo)$|^\.env|\.(pem|key|pfx|p12)$|^local\.settings\.json$') { continue }
            if (@($exclude | Where-Object { $rel -like $_ }).Count -gt 0) { continue }
            $dest = Join-Path $Destination $rel
            $dir = Split-Path $dest -Parent
            if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
            Copy-Item -Path $f.FullName -Destination $dest -Force
            $n++
        }
    }
    return $n
}

function Get-TreeHash {
    <# SHA-256 over relative paths and LF-normalised text (binary files byte-exact), so the tag does not change with the checkout's line endings. #>
    param([Parameter(Mandatory)][string]$Root)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $rootFull = (Resolve-Path $Root).Path
    foreach ($f in (Get-ChildItem -Path $rootFull -Recurse -File -Force | Sort-Object { [System.IO.Path]::GetRelativePath($rootFull, $_.FullName).Replace('\', '/') })) {
        $rel = [System.IO.Path]::GetRelativePath($rootFull, $f.FullName).Replace('\', '/')
        $bytes = [System.IO.File]::ReadAllBytes($f.FullName)
        if ($f.Extension -in '.py', '.sql', '.md', '.txt', '.json', '.yaml', '.yml', '.ps1', '.sh', '') {
            $text = [System.Text.Encoding]::UTF8.GetString($bytes).Replace("`r`n", "`n")
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($text)
        }
        $null = $sha.TransformBlock([System.Text.Encoding]::UTF8.GetBytes("$rel`n"), 0, [System.Text.Encoding]::UTF8.GetByteCount("$rel`n"), $null, 0)
        $null = $sha.TransformBlock($bytes, 0, $bytes.Length, $null, 0)
    }
    $null = $sha.TransformFinalBlock([byte[]]@(), 0, 0)
    return (($sha.Hash | ForEach-Object { $_.ToString('x2') }) -join '')
}

function Assert-NoSecretsInTree {
    <# The image holds no secret. Refuses key files and obvious secret patterns in the staged context. #>
    param([Parameter(Mandatory)][string]$Root)
    $pattern = '-----BEGIN [A-Z ]*PRIVATE KEY-----|(?i)\b(AccountKey|SharedAccessKey|ClientSecret)\s*=\s*[A-Za-z0-9+/=]{20,}|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}'
    foreach ($f in Get-ChildItem -Path $Root -Recurse -File -Force) {
        if ($f.Length -gt 5MB) { continue }
        if ($f.Name -match '^\.env|\.(pem|key|pfx|p12)$') { throw "Staged ops-runner context contains a secret-like file: $($f.Name)" }
        if ($f.Extension -in '.pdf', '.png', '.jpg', '.jpeg', '.ttf', '.otf', '.woff', '.woff2', '.zip', '.gz') { continue }
        $text = [System.IO.File]::ReadAllText($f.FullName)
        if ($text -match $pattern) { throw "Staged ops-runner context contains a secret-like string in $($f.Name). The image must hold no secret." }
    }
}

function New-OpsRunnerBuildContext {
    <# Stages the build context (read-only sources). Returns @{ Path; Hash; Files; Present = @{ schema; dataset; generator; seed; common } }. #>
    param([string]$Destination)
    $demo = Get-DemoRoot
    if (-not $Destination) { $Destination = Join-Path $demo '.build/ops-runner/ctx' }
    if (Test-Path $Destination) { Remove-Item -Recurse -Force $Destination }
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    $src = Get-OpsRunnerSourceDir
    $files = 0
    foreach ($item in @('Dockerfile', 'ops_runner')) {
        $p = Join-Path $src $item
        if (-not (Test-Path $p)) { throw "ops-runner source is incomplete: $p" }
        if ((Get-Item $p).PSIsContainer) { $files += Copy-FilteredTree -Source $p -Destination (Join-Path $Destination $item) }
        else { Copy-Item $p (Join-Path $Destination $item) -Force; $files++ }
    }
    $payload = Join-Path $Destination 'payload'
    $present = [ordered]@{}
    $present.schema = (Copy-FilteredTree -Source (Join-Path $demo 'data/schema') -Destination (Join-Path $payload 'schema')) -gt 0
    # the grants template is applied by the sql-users mode (rendered with the environment name); it is not a numbered schema file
    $tpl = Join-Path $demo 'data/schema/templates/grants.template.sql'
    if (Test-Path $tpl) {
        New-Item -ItemType Directory -Force -Path (Join-Path $payload 'grants') | Out-Null
        Copy-Item $tpl (Join-Path $payload 'grants/grants.template.sql') -Force
        Remove-Item -Recurse -Force (Join-Path $payload 'schema/templates') -ErrorAction SilentlyContinue
    }
    $present.dataset = (Copy-FilteredTree -Source (Join-Path $demo 'data/dataset') -Destination (Join-Path $payload 'dataset')) -gt 0
    $present.generator = (Copy-GeneratorPayload -Source (Join-Path $demo 'data/generator') -Destination (Join-Path $payload 'generator')) -gt 0
    $present.seed = (Copy-FilteredTree -Source (Join-Path $demo 'scripts/seed/payload') -Destination (Join-Path $payload 'seed')) -gt 0
    $present.common = (Copy-FilteredTree -Source (Join-Path $demo 'src/common') -Destination (Join-Path $payload 'common')) -gt 0
    if (-not $present.schema) { throw 'Demo/data/schema is missing: the ops-runner `schema` mode would have nothing to apply.' }
    if (-not $present.common) { throw 'Demo/src/common is missing: the ops-runner needs tfdemo_common.' }
    # the Dockerfile installs the generator's hash-locked dependencies (the seed modes import tfdemo_dataset): fail here with the reason instead of in the registry build
    if (-not (Test-Path (Join-Path $payload 'generator/requirements.lock'))) { throw 'Demo/data/generator/requirements.lock is missing: the ops-runner Dockerfile installs it (image-context.json lists it under include).' }
    # a marker that tells the runner which optional payload parts exist (the modes then report `not-built` instead of failing)
    Set-Content -Path (Join-Path $payload 'PAYLOAD.json') -Value ($present | ConvertTo-Json -Compress) -Encoding utf8 -NoNewline
    Assert-NoSecretsInTree -Root $Destination
    return @{ Path = $Destination; Hash = (Get-TreeHash -Root $Destination); Files = $files; Present = $present }
}

function New-OpsRunnerImagePatch {
    <# Pure: the ARM PATCH body that points the job at an image (the containers array is replaced, so name, resources and the full env are repeated; D16). #>
    param([Parameter(Mandatory)]$Template, [Parameter(Mandatory)][string]$Image)
    $body = New-OpsRunnerStartBody -Template $Template -ContainerArgs @()
    $c = $body.containers[0]
    $c.Remove('args')
    $c.image = $Image
    return @{ properties = @{ template = @{ containers = @($c) } } }
}

function Get-OpsRunnerAcrBuildArgs {
    <# Pure: the `az acr build` argument list. The Dockerfile is passed as an ABSOLUTE path inside the staged context, so the call does not depend on the working directory (DEV-017). #>
    param([Parameter(Mandatory)][string]$AcrName, [Parameter(Mandatory)][string]$Tag, [Parameter(Mandatory)][string]$ContextPath)
    $ctxFull = [System.IO.Path]::GetFullPath($ContextPath)
    return @('acr', 'build', '--registry', $AcrName, '--image', "$($script:OpsRunnerRepo):$Tag", '--file', (Join-Path $ctxFull 'Dockerfile'), $ctxFull, '--no-logs')
}

function Build-OpsRunnerImage {
    <#
    .SYNOPSIS Builds the ops-runner image in the demo ACR (skips the build when the content tag already exists) and returns @{ Image; Digest; Tag; Built; Context }.
    #>
    param([Parameter(Mandatory)][string]$AcrName, [Parameter(Mandatory)][string]$LoginServer, [switch]$Force, [int]$TimeoutSeconds = 1200)
    $ctx = New-OpsRunnerBuildContext
    $tag = "ctx-$($ctx.Hash.Substring(0, 12))"
    $have = Invoke-Az -ArgList @('acr', 'repository', 'show-tags', '--name', $AcrName, '--repository', $script:OpsRunnerRepo, '--output', 'json') -AllowFail
    $exists = (-not (Test-AzFailed $have)) -and (@($have) -contains $tag)
    $built = $false
    if ($Force -or -not $exists) {
        Write-Step "Building $($script:OpsRunnerRepo):$tag in $AcrName (az acr build; context $($ctx.Path), Dockerfile by absolute path; installs the ODBC driver, takes a few minutes)."
        # DEV-017: az 2.93 checks the --file value against the WORKING DIRECTORY (acr/build.py _check_local_docker_file), and azd runs the hooks from Demo/. A path relative to the
        # context therefore fails with "Unable to find 'Dockerfile'". An absolute path works from any directory (az copies the file into the uploaded tar).
        $b = Invoke-Az -ArgList (Get-OpsRunnerAcrBuildArgs -AcrName $AcrName -Tag $tag -ContextPath $ctx.Path) -AllowFail -Text
        if (Test-AzFailed $b) { throw "az acr build failed to queue: $($b.Error)" }
        $ok = Wait-Until -What "image $($script:OpsRunnerRepo):$tag in ACR" -TimeoutSeconds $TimeoutSeconds -IntervalSeconds 20 -Condition {
            $t = Invoke-Az -ArgList @('acr', 'repository', 'show-tags', '--name', $AcrName, '--repository', $script:OpsRunnerRepo, '--output', 'json') -AllowFail
            (-not (Test-AzFailed $t)) -and (@($t) -contains $tag)
        }
        if (-not $ok) { throw "The ops-runner image $($script:OpsRunnerRepo):$tag did not appear in $AcrName within $TimeoutSeconds s. Check the build with: az acr task list-runs --registry $AcrName --top 3" }
        $built = $true
    }
    $digest = Invoke-Az -ArgList @('acr', 'repository', 'show', '--name', $AcrName, '--image', "$($script:OpsRunnerRepo):$tag", '--query', 'digest', '--output', 'tsv') -Text
    if ($digest -notmatch '^sha256:[0-9a-f]{64}$') { throw "Unexpected image digest '$digest'." }
    return @{ Image = "$LoginServer/$($script:OpsRunnerRepo)@$digest"; Digest = $digest; Tag = $tag; Built = $built; Context = $ctx }
}

function Set-OpsRunnerJobImage {
    <# Points the job at the image (by digest) through ARM; a no-op when it already runs it. Returns $true when the job was changed. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$JobName, [Parameter(Mandatory)][string]$Image)
    $jobId = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.App/jobs/$JobName"
    $job = Invoke-Arm -Method GET -IdPath $jobId -ApiVersion $script:OpsApiVersion
    $template = Get-PropPath $job 'properties.template'
    $current = [string](Get-PropPath (@(Get-Prop $template 'containers' @()) | Select-Object -First 1) 'image')
    if ($current -eq $Image) { return $false }
    $null = Invoke-Arm -Method PATCH -IdPath $jobId -ApiVersion $script:OpsApiVersion -Body (New-OpsRunnerImagePatch -Template $template -Image $Image)
    $ok = Wait-Until -What 'job image update' -TimeoutSeconds 180 -IntervalSeconds 6 -Condition {
        $j = Invoke-Arm -Method GET -IdPath $jobId -ApiVersion $script:OpsApiVersion -AllowFail
        (-not (Test-AzFailed $j)) -and ([string](Get-PropPath (@(Get-PropPath $j 'properties.template.containers') | Select-Object -First 1) 'image') -eq $Image)
    }
    if (-not $ok) { throw 'The ops-runner job did not report the new image after the update.' }
    return $true
}

# ClamAV is NOT imported here any more (DEV-065): the preprovision hook imports the pinned digest (acr/AcrClamAv.ps1, pin Demo/infra/clamav-image.json);
# postprovision only verifies it with Assert-DemoClamAvPinned (read-only).
