#requires -Version 7.0
<#
.SYNOPSIS
    Estate reuse mode of the walking-skeleton harness (project decision): iterate Gate GS on a KEPT estate instead of paying a fresh provision (2 h and more with API Management) for every attempt.
    Dot-source after SkeletonCommon.ps1 (the estate record and the invocation live there).
.DESCRIPTION
    Run-Skeleton.ps1 -ReuseEstate [-Checks GS-02,GS-04] [-Teardown] [-ForceProvision] [-ForceDeploy]:

      * The estate is REUSABLE when its resource group `rg-cs22demo-<env>-sdc` exists AND `out/estate.json` records it (same environment, same FOUNDRY_NAME_SALT, not torn down). When the group does not exist the run is
        a normal fresh one that keeps the estate (no teardown unless -Teardown). A group that exists without a matching record stops the run with the reason (nothing is destroyed or adopted silently).
      * Gate A (Entra apps, group, ACR, what-if, ARM validate, APIM policy check) and the fresh-estate parts are skipped.
      * `azd provision` runs again only when the content hash of infra + hooks differs from the one recorded at the last successful provision (`Get-SkelInfraHash`), or with -ForceProvision. It then re-runs the
        second what-if and GS-01.
      * `azd deploy` runs only for the services whose source hash (their folder, `src/common`, and for the workflow the agent sources) differs from the recorded one (`Get-SkelServiceHashes`), or with -ForceDeploy.
      * Only the requested checks run (-Checks), or, without -Checks, the checks whose latest result on this estate is not `pass`. Checks that need the HP-1 evidence re-run GS-04 when that evidence is missing.
      * GS-07 (teardown) runs only with -Teardown (the final run).
      * The Gate GS verdict is the latest result of each check on the same estate: every result record carries the estate id and the invocation that wrote it (SkeletonCommon: Write-CheckResult, Get-GateSummary).

    Everything here is local: hashes, the estate record, and pure planning functions that the self-test covers. Nothing calls Azure.
#>
Set-StrictMode -Version Latest

$script:ReuseExclude = '(^|/)(tests?|__pycache__|node_modules|\.venv|\.build|\.pytest_cache|\.mypy_cache)(/|$)|\.(md|pyc)$'
$script:ReuseInfraPaths = @('azure.yaml', 'infra', 'scripts/hooks', 'scripts/entra/lib', 'scripts/seed', 'src/agents/build/out/openapi', 'src/agents/build/out/policies')
$script:ReuseServicePaths = [ordered]@{
    'workflow'     = @('src/workflow', 'src/common', 'src/agents')   # the postdeploy hook deploys the agents with the workflow
    'docs-service' = @('src/docs-service', 'src/common')
    'mcp-adapters' = @('src/mcp-adapters', 'src/common')
}
# which checks exercise which service (a note for results that predate a redeploy; never an automatic re-run)
$script:ReuseServiceChecks = @{ 'workflow' = @('GS-03', 'GS-04', 'GS-05', 'GS-08', 'GS-10'); 'docs-service' = @('GS-04', 'GS-05', 'GS-06', 'GS-08'); 'mcp-adapters' = @('GS-02', 'GS-04', 'GS-05', 'GS-06') }
$script:ReuseCheckPhase = [ordered]@{ 'GS-01' = 'WhatIf2'; 'GS-04' = 'Hp1'; 'GS-03' = 'Function'; 'GS-06' = 'Security'; 'GS-10' = 'Security'; 'GS-08' = 'Private'; 'GS-09' = 'Closed'; 'GS-11' = 'Policy'; 'GS-02' = 'Pr04'; 'GS-05' = 'Cold' }
$script:ReusePhaseOrder = @('Reprovision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Teardown', 'Summary')
$script:ReuseHp1Dependent = @('GS-02', 'GS-03', 'GS-08', 'GS-10')

# ---------------------------------------------------------------------------------------------------------------
# Content hashes
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelContentHash {
    <# SHA-256 over the relative paths and the SHA-256 of every file under `Paths` (files or folders, relative to `Root`), in a stable order. A folder is walked recursively; a file whose path RELATIVE TO ITS INCLUDE ROOT matches
       `ExcludeRegex` (tests, caches, markdown) is left out. A path that does not exist contributes nothing, so a missing optional folder never throws. Returns the lower-case hex digest, or the digest of nothing for no files. #>
    param([Parameter(Mandatory)][string]$Root, [Parameter(Mandatory)][string[]]$Paths, [string]$ExcludeRegex = $script:ReuseExclude)
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($p in @($Paths | Sort-Object)) {
        $full = Join-Path $Root $p
        if (Test-Path -LiteralPath $full -PathType Leaf) { $lines.Add("$p|$((Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant())"); continue }
        if (-not (Test-Path -LiteralPath $full -PathType Container)) { continue }
        $base = (Resolve-Path -LiteralPath $full).Path.TrimEnd('\', '/')
        foreach ($f in @(Get-ChildItem -LiteralPath $full -Recurse -File -Force)) {
            $rel = $f.FullName.Substring($base.Length).TrimStart('\', '/').Replace('\', '/')
            if ($ExcludeRegex -and $rel -match $ExcludeRegex) { continue }
            $lines.Add("$p/$rel|$((Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash.ToLowerInvariant())")
        }
    }
    $uniq = [System.Collections.Generic.HashSet[string]]::new($lines)
    $sorted = [string[]]::new($uniq.Count); $uniq.CopyTo($sorted); [Array]::Sort($sorted, [System.StringComparer]::Ordinal)   # ordinal: the digest never depends on the culture of the machine (fr-FR)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return (($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes(($sorted -join "`n"))) | ForEach-Object { $_.ToString('x2') }) -join '') }
    finally { $sha.Dispose() }
}

function Get-SkelInfraHash {
    <# The content hash of what `azd provision` consumes: `azure.yaml`, `infra/**`, the hooks (`scripts/hooks/**`), the Entra library the hooks use, the seed payload staged into the ops-runner image, and the generated APIM
       policies and OpenAPI documents that the Bicep loads. Tests, caches and markdown are not part of it, so a documentation edit never triggers a provision. #>
    param([string]$Root = (Get-DemoRoot))
    return (Get-SkelContentHash -Root $Root -Paths $script:ReuseInfraPaths)
}

function Get-SkelServiceHashes {
    <# service -> content hash of the source that `azd deploy <service>` builds (see ReuseServicePaths). #>
    param([string]$Root = (Get-DemoRoot))
    $h = [ordered]@{}
    foreach ($s in $script:ReuseServicePaths.Keys) { $h[$s] = Get-SkelContentHash -Root $Root -Paths @($script:ReuseServicePaths[$s]) }
    return $h
}

# ---------------------------------------------------------------------------------------------------------------
# Estate record (out/estate.json)
# ---------------------------------------------------------------------------------------------------------------
function Start-SkelEstate {
    <# A new estate begins when there is no record, the record is of another environment, it was torn down, or its group is gone after a recorded provision. Otherwise the current record continues (a retry of Gate A keeps its estate).
       The id is `<env>-<yyMMddHHmmss>`: it differs from the id of an earlier estate even when the Foundry name salt was kept. Returns the record. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][bool]$ResourceGroupExists)
    $cur = Read-SkelEstate
    $provisioned = [bool]($cur -and $cur.ContainsKey('provision') -and $cur.provision)
    $torn = [bool]($cur -and [string]$cur.tornDownUtc)
    $new = (-not $cur) -or ([string]$cur.environment -ne $Environment) -or $torn -or ($provisioned -and -not $ResourceGroupExists)
    if (-not $new) { return $cur }
    $rec = [ordered]@{
        schemaVersion = 1; estateId = ("{0}-{1}" -f $Environment, [DateTimeOffset]::UtcNow.ToString('yyMMddHHmmss', $script:SkelInv)); environment = $Environment; createdUtc = (Get-SkelStamp)
        salt = ''; resourceGroup = (Get-DemoResourceGroup -Environment $Environment); provision = $null; services = [ordered]@{}; clientJob = $null; warm = $null; rearmCheck = $null; tornDownUtc = ''
        previousEstateId = $(if ($cur) { [string]$cur.estateId } else { '' })
    }
    return (Write-SkelEstate -Record $rec)
}

function Update-SkelEstate {
    <# Merges `Changes` (name -> value) into the current estate record and writes it. No record = nothing to update ($null). #>
    param([Parameter(Mandatory)][hashtable]$Changes)
    $cur = Read-SkelEstate
    if (-not $cur) { return $null }
    foreach ($k in $Changes.Keys) { $cur[$k] = $Changes[$k] }
    return (Write-SkelEstate -Record $cur)
}

function Set-SkelEstateSalt {
    param([Parameter(Mandatory)][string]$Salt)
    return (Update-SkelEstate -Changes @{ salt = $Salt })
}

function Set-SkelEstateProvision {
    <# Records a SUCCESSFUL provision: the content hash of infra and hooks it ran with, when, and whether it was the first (`fresh`) or a later one (`incremental`). #>
    param([Parameter(Mandatory)][string]$Hash, [ValidateSet('fresh', 'incremental')][string]$Kind = 'fresh')
    return (Update-SkelEstate -Changes @{ provision = [ordered]@{ hash = $Hash; utc = (Get-SkelStamp); kind = $Kind; invocationId = [string](Get-SkelInvocation).id } })
}

function Set-SkelEstateService {
    <# Records a SUCCESSFUL deploy of one service with the content hash of its source. #>
    param([Parameter(Mandatory)][string]$Service, [Parameter(Mandatory)][string]$Hash)
    $cur = Read-SkelEstate
    if (-not $cur) { return $null }
    $svc = if ($cur.ContainsKey('services') -and $cur.services) { $cur.services } else { [ordered]@{} }
    $svc[$Service] = [ordered]@{ hash = $Hash; deployedUtc = (Get-SkelStamp); invocationId = [string](Get-SkelInvocation).id }
    $cur.services = $svc
    return (Write-SkelEstate -Record $cur)
}

function Set-SkelEstateClientJob {
    param([string]$ProvisionHash = '')
    return (Update-SkelEstate -Changes @{ clientJob = [ordered]@{ initializedUtc = (Get-SkelStamp); provisionHash = $ProvisionHash } })
}

function Set-SkelEstateTornDown {
    return (Update-SkelEstate -Changes @{ tornDownUtc = (Get-SkelStamp) })
}

function Set-SkelEstateWarm {
    <# DEV-084. Records the warm state of the estate as GS-05 verified it (it was never written before): `warm` (minReplicas >= 1 on all six warm apps and DEMO_WARM=true), the minReplicas read per app, when, by which
       invocation, and how (`verified-by-gs05`, `demo-warm-provision`). The live state is always read from ARM; this record says what the last verification found. #>
    param([Parameter(Mandatory)][bool]$Warm, $State = $null, [string]$Source = '')
    $apps = [ordered]@{}
    $m = Get-Prop $State 'apps'
    if ($m) { foreach ($k in @($m.Keys)) { $apps[[string]$k] = $m[$k] } }
    return (Update-SkelEstate -Changes @{ warm = [ordered]@{ warm = $Warm; envWarm = [bool](Get-Prop $State 'envWarm' $false); apps = $apps; verifiedUtc = (Get-SkelStamp); source = $Source; invocationId = [string](Get-SkelInvocation).id } })
}

function Set-SkelEstateRearmCheck {
    <# DEV-087. Records that a second `azd provision` left a stopped agent stopped (the GS-02 sub-check `provision does not re-arm a stopped agent` PASSED) with infra and hooks of this content hash, by this run and
       invocation. A later run on the same estate whose infra and hooks hash is the same reuses the result instead of provisioning again (Get-SkelRearmCheckReuse). #>
    param([Parameter(Mandatory)][string]$Hash, [string]$Source = 'second-provision')
    $run = Get-SkelRun
    return (Update-SkelEstate -Changes @{ rearmCheck = [ordered]@{ hash = $Hash; recordedUtc = (Get-SkelStamp); source = $Source; invocationId = [string](Get-SkelInvocation).id; runId = $(if ($run) { [string]$run.runId } else { '' }); derived = $false } })
}

function Format-SkelShortHash {
    <# Pure. The first 8 characters of a content hash with an ellipsis (a shorter text as it is). #>
    param([string]$Hash)
    if ($Hash.Length -gt 8) { return ($Hash.Substring(0, 8) + '...') }
    return $Hash
}

function Get-SkelRearmCheckReuse {
    <#
    .SYNOPSIS Pure (DEV-087). May the second provision of GS-02 be skipped because its "does not re-arm" sub-check already passed on this estate with the same infra and hooks?
    .DESCRIPTION
        `Estate` = out/estate.json; `InfraHash` = Get-SkelInfraHash now; `Gs02` = the latest GS-02 result record (out/results/GS-02.json) or $null.
        reuse = $true when the estate records a passing check (`rearmCheck`) whose hash equals `InfraHash`. An estate record that predates this field is read from the GS-02 record of THIS estate: when its sub-check passed and the
        last recorded provision (`provision.hash`, `provision.utc`) is not later than that result, the provision that result ran with had that hash (derived = $true).
        A changed hash, a fresh estate (no record, torn down, no passing check) or `-ForceProvision`-style callers that do not pass an estate run the second provision. Returns @{ reuse; reason; rearm }.
    #>
    param($Estate, [string]$InfraHash = '', $Gs02 = $null)
    $no = { param($why) return @{ reuse = $false; reason = $why; rearm = $null } }
    if (-not $Estate) { return (& $no 'no estate record: a fresh estate runs the second provision.') }
    if ([string](Get-Prop $Estate 'tornDownUtc' '')) { return (& $no 'the estate record is of a torn-down estate.') }
    if (-not $InfraHash) { return (& $no 'the infra and hooks content hash is not known.') }
    $rec = Get-Prop $Estate 'rearmCheck'
    if (-not $rec -or -not [string](Get-Prop $rec 'hash' '')) {
        $prov = Get-Prop $Estate 'provision'
        $sub = if ($Gs02) { @(@(Get-Prop $Gs02 'subChecks' @()) | Where-Object { [string](Get-Prop $_ 'name' '') -like 'provision does not re-arm a stopped agent*' -and [string](Get-Prop $_ 'status' '') -eq 'pass' -and -not [bool](Get-PropPath $_ 'evidence.reused') }) | Select-Object -First 1 } else { $null }
        if ($sub -and $prov -and [string](Get-Prop $prov 'hash' '') -and [string](Get-Prop $Gs02 'estateId' '') -eq [string](Get-Prop $Estate 'estateId' '') -and (Format-SkelStampValue (Get-Prop $prov 'utc' '')) -le (Format-SkelStampValue (Get-Prop $Gs02 'capturedUtc' ''))) {
            $rec = [ordered]@{ hash = [string]$prov.hash; recordedUtc = (Format-SkelStampValue (Get-Prop $Gs02 'capturedUtc' '')); source = 'gs02-record'; invocationId = [string](Get-Prop $Gs02 'invocationId' ''); runId = [string](Get-Prop $Gs02 'runId' ''); derived = $true }
        }
        else { return (& $no 'no passing "does not re-arm" result is recorded for this estate: the second provision runs.') }
    }
    $h = [string](Get-Prop $rec 'hash' '')
    if ($h -ne $InfraHash) { return (& $no "infra or the hooks changed since the provision whose result was recorded (content hash $(Format-SkelShortHash $h) is now $(Format-SkelShortHash $InfraHash)): the second provision runs.") }
    return @{ reuse = $true; reason = "infra and hooks (content hash $(Format-SkelShortHash $h)) are unchanged since the second provision whose 'no re-arm' result passed on this estate."; rearm = $rec }
}

function Add-SkelEstateAdoptedHash {
    <# Reuse mode, explicit operator decision (-AdoptInfraHash): records the CURRENT infra and hooks content hash as the hash of the last provision WITHOUT provisioning, for a change that does not alter what a provision does to the estate
       (for example a hook library that only changed how it reads logs). The old hash, the new one, when and by which invocation go into `provisionAdopted` (never silent); the client job and the passing "no re-arm" proof are carried
       over to the new hash. Returns $null when there is nothing to adopt. #>
    param([Parameter(Mandatory)][string]$NewHash, [string]$ApprovalRef = '')
    $cur = Read-SkelEstate
    if (-not $cur -or -not $cur.ContainsKey('provision') -or -not $cur.provision) { return $null }
    $old = [string]$cur.provision.hash
    if ($old -eq $NewHash) { return $null }
    $adopted = @(if ($cur.ContainsKey('provisionAdopted') -and $cur.provisionAdopted) { @($cur.provisionAdopted) })
    $adopted += @([ordered]@{ fromHash = $old; toHash = $NewHash; adoptedUtc = (Get-SkelStamp); invocationId = [string](Get-SkelInvocation).id; approvalRef = $ApprovalRef })
    $cur.provision.hash = $NewHash
    $cur.provisionAdopted = $adopted
    if ($cur.ContainsKey('clientJob') -and $cur.clientJob -and [string]$cur.clientJob.provisionHash -eq $old) { $cur.clientJob.provisionHash = $NewHash }
    if ($cur.ContainsKey('rearmCheck') -and $cur.rearmCheck -and [string]$cur.rearmCheck.hash -eq $old) { $cur.rearmCheck.hash = $NewHash; $cur.rearmCheck.adoptedFrom = $old }
    return (Write-SkelEstate -Record $cur)
}

# ---------------------------------------------------------------------------------------------------------------
# Planning (pure)
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelReuseAssessment {
    <# Pure. Can the estate be reused? state: `absent` (no resource group: a fresh run), `partial` (group and a record, but no successful provision yet: continue with the fresh sequence), `match` (reuse), `mismatch` (stop: the group
       exists but the record does not describe it). `Record` = out/estate.json (or $null); `AzdSalt` = FOUNDRY_NAME_SALT of the azd environment. #>
    param($Record, [Parameter(Mandatory)][bool]$ResourceGroupExists, [string]$AzdSalt = '', [Parameter(Mandatory)][string]$Environment)
    if (-not $ResourceGroupExists) { return @{ state = 'absent'; reusable = $false; reason = "the resource group of environment '$Environment' does not exist: the run is a fresh one (and keeps the estate)" } }
    if (-not $Record) { return @{ state = 'mismatch'; reusable = $false; reason = "the resource group exists but out/estate.json has no record of it (an estate made before reuse mode, or out/ was removed). Nothing is adopted silently: finish it with the full sequence (-Phase All without -ReuseEstate) or tear it down (-Phase Teardown)" } }
    if ([string]$Record.environment -ne $Environment) { return @{ state = 'mismatch'; reusable = $false; reason = "out/estate.json describes environment '$($Record.environment)', not '$Environment'" } }
    if ([string]$Record.tornDownUtc) { return @{ state = 'mismatch'; reusable = $false; reason = "out/estate.json records this estate as torn down ($(Format-SkelStampValue $Record.tornDownUtc)) but the group exists again (an interrupted teardown, or another estate): re-run Gate A with the full sequence" } }
    $prov = if ($Record.ContainsKey('provision')) { $Record.provision } else { $null }
    if (-not $prov) { return @{ state = 'partial'; reusable = $false; reason = 'the estate record has no successful provision yet (Gate A done, or a failed provision): the run continues with the fresh sequence' } }
    if ($AzdSalt -and [string]$Record.salt -and [string]$Record.salt -ne $AzdSalt) { return @{ state = 'mismatch'; reusable = $false; reason = "FOUNDRY_NAME_SALT of the azd environment ($AzdSalt) differs from the recorded one ($($Record.salt)): the azd environment does not belong to this estate" } }
    return @{ state = 'match'; reusable = $true; reason = "estate $($Record.estateId) exists and matches the record (salt, environment); provisioned $(Format-SkelStampValue $prov.utc)" }
}

function ConvertTo-SkelCheckIds {
    <# Pure. `GS-2`, `gs02`, `2` and `GS-02` -> `GS-02`; an unknown id throws. Comma and space separated lists are accepted. #>
    param([string[]]$Checks = @())
    $out = [System.Collections.Generic.List[string]]::new()
    foreach ($c in @($Checks)) {
        foreach ($t in ([string]$c -split '[,\s;]+' | Where-Object { $_ })) {
            if ($t -notmatch '^(?i:gs)?-?(\d{1,2})$') { throw "Unknown check '$t': use GS-01 to GS-11." }
            $id = 'GS-{0:00}' -f [int]$Matches[1]
            if ($id -notin $script:GsIds) { throw "Unknown check '$t': use GS-01 to GS-11." }
            if (-not $out.Contains($id)) { $out.Add($id) }
        }
    }
    return @($out | Sort-Object)
}

function Test-SkelHp1Usable {
    <# Pure. Can the checks that read out/evidence/hp1-first.json use it? It must exist, belong to this estate and have a `report` (a run that never reached the report proves nothing, DEV-077). #>
    param($Hp1, [string]$EstateId = '')
    if (-not $Hp1) { return $false }
    $rep = Get-Prop $Hp1 'report'
    if ($null -eq $rep -or ($rep -is [System.Collections.IDictionary] -and $rep.Count -eq 0)) { return $false }
    $he = [string](Get-Prop $Hp1 'estateId' '')
    return ($he -eq $EstateId)
}

function Get-SkelReusePlan {
    <#
    .SYNOPSIS Pure. What a Run-Skeleton.ps1 -ReuseEstate invocation will do. Returns @{ mode; reason; provision; deploy; checks; phases; notes }.
    .DESCRIPTION
        mode `fresh`        no estate yet (or Gate A only): the full sequence up to the Cold phase, keeping the estate (Teardown only with -Teardown).
        mode `incremental`  the estate matches its record: no Gate A, no fresh-estate parts. `provision.run` when the infra + hooks hash changed (or -ForceProvision); `deploy.services` = the services whose source hash changed
                            (or all with -ForceDeploy); `checks` = the requested ones, or those whose latest result on this estate is not `pass`; a provision adds GS-01 (the second what-if re-runs); checks that read the HP-1
                            evidence add GS-04 when that evidence is unusable. GS-07 only with -Teardown.
        mode `blocked`      the estate exists but the record does not describe it: nothing runs.
        Inputs: Assessment (Get-SkelReuseAssessment), Record (out/estate.json), InfraHash, ServiceHashes (name -> hash), CheckStatus (id -> latest status on this estate), Hp1Usable, RequestedChecks (ids, may be empty).
    #>
    param(
        [Parameter(Mandatory)]$Assessment, $Record = $null, [string]$InfraHash = '', $ServiceHashes = @{}, $CheckStatus = @{}, [bool]$Hp1Usable = $false,
        [string[]]$RequestedChecks = @(), [switch]$Teardown, [switch]$ForceProvision, [switch]$ForceDeploy
    )
    $notes = [System.Collections.Generic.List[string]]::new()
    $countable = @($script:GsIds | Where-Object { $_ -ne 'GS-07' })
    $requested = @($RequestedChecks | Where-Object { $_ })   # DEV-082: a $null (a caller that passed the output of a function that returned an empty array) is no request: @($null) has ONE element
    if ('GS-07' -in $requested) { $notes.Add('GS-07 (teardown) is not a check to select: it runs with -Teardown, as the final run.'); $requested = @($requested | Where-Object { $_ -ne 'GS-07' }) }
    $plan = [ordered]@{ mode = ''; reason = [string]$Assessment.reason; provision = @{ run = $false; kind = 'none'; reason = '' }; deploy = @{ services = @(); reasons = [ordered]@{} }; checks = @(); phases = @(); notes = $notes }
    switch ([string]$Assessment.state) {
        'mismatch' { $plan.mode = 'blocked'; return $plan }
        { $_ -in 'absent', 'partial' } {
            $plan.mode = 'fresh'
            $plan.provision = @{ run = $true; kind = 'fresh'; reason = 'no provisioned estate' }
            # DEV-081: a reason for every service (the console line prints reasons[<service>]; it printed `workflow ()` when the only key was `all`)
            $freshWhy = [ordered]@{}; foreach ($s in @($script:SkeletonServices)) { $freshWhy[$s] = 'fresh estate' }
            $plan.deploy = @{ services = @($script:SkeletonServices); reasons = $freshWhy }
            $plan.checks = $countable
            $plan.phases = @('Preflight', 'Env', 'WhatIf', 'Provision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold') + $(if ($Teardown) { @('Teardown') } else { @() }) + @('Summary')
            if ($requested.Count -gt 0) { $notes.Add('-Checks is ignored on a fresh estate: every check needs it.') }
            if (-not $Teardown) { $notes.Add('The estate is KEPT (no Teardown): iterate with -ReuseEstate [-Checks ...]; run the final teardown with -ReuseEstate -Teardown (GS-07).') }
            return $plan
        }
    }
    # ---- incremental ----
    $plan.mode = 'incremental'
    $recHash = if ($Record -and $Record.ContainsKey('provision') -and $Record.provision) { [string]$Record.provision.hash } else { '' }
    if ($ForceProvision) { $plan.provision = @{ run = $true; kind = 'incremental'; reason = '-ForceProvision' } }
    elseif (-not $recHash) { $plan.provision = @{ run = $true; kind = 'incremental'; reason = 'no content hash was recorded at the last provision' } }
    elseif ($recHash -ne $InfraHash) { $plan.provision = @{ run = $true; kind = 'incremental'; reason = 'infra/** or the hooks changed since the last recorded provision' } }
    else { $plan.provision = @{ run = $false; kind = 'none'; reason = 'infra and hooks are unchanged since the last recorded provision' } }
    $recServices = if ($Record -and $Record.ContainsKey('services') -and $Record.services) { $Record.services } else { @{} }
    $svc = [System.Collections.Generic.List[string]]::new(); $why = [ordered]@{}
    foreach ($s in @($script:SkeletonServices)) {
        $recorded = if ($recServices.Contains($s) -and $recServices[$s]) { [string]$recServices[$s].hash } else { '' }
        $current = [string]$ServiceHashes[$s]
        if ($ForceDeploy) { $svc.Add($s); $why[$s] = '-ForceDeploy' }
        elseif (-not $recorded) { $svc.Add($s); $why[$s] = 'no deploy of this service was recorded' }
        elseif ($recorded -ne $current) { $svc.Add($s); $why[$s] = 'its source changed since the last recorded deploy' }
    }
    $plan.deploy = @{ services = @($svc); reasons = $why }
    $set = [System.Collections.Generic.List[string]]::new()
    if ($requested.Count -gt 0) { foreach ($c in $requested) { if ($c -in $countable -and -not $set.Contains($c)) { $set.Add($c) } } }
    else { foreach ($c in $countable) { $st = if ($CheckStatus.Contains($c) -and $CheckStatus[$c]) { [string]$CheckStatus[$c] } else { 'not-run' }; if ($st -ne 'pass') { $set.Add($c) } } }
    if ($plan.provision.run -and -not $set.Contains('GS-01')) { $set.Add('GS-01'); $notes.Add('GS-01 re-runs because a provision runs: the second what-if is repeated on the changed estate.') }
    $needsHp1 = @($set | Where-Object { $_ -in $script:ReuseHp1Dependent } | Sort-Object)
    if ($needsHp1.Count -gt 0 -and -not $Hp1Usable -and -not $set.Contains('GS-04')) { $set.Add('GS-04'); $notes.Add("GS-04 re-runs because $($needsHp1 -join ', ') read its HP-1 evidence and there is no usable one for this estate (missing, another estate, or no report step).") }
    $plan.checks = @($set | Sort-Object)
    foreach ($s in @($svc)) {
        $stale = @($script:ReuseServiceChecks[$s] | Where-Object { $_ -notin $plan.checks -and $CheckStatus.Contains($_) -and [string]$CheckStatus[$_] -eq 'pass' })
        if ($stale.Count -gt 0) { $notes.Add("$s is redeployed: the passing results of $($stale -join ', ') predate it. Re-run them with -Checks $($stale -join ',') if the change touches what they prove.") }
    }
    $phases = [System.Collections.Generic.List[string]]::new()
    if ($plan.provision.run) { $phases.Add('Reprovision') }
    if ($plan.provision.run -or 'GS-01' -in $plan.checks) { $phases.Add('WhatIf2') }
    if (@($svc).Count -gt 0) { $phases.Add('Deploy') }
    foreach ($ph in @('Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold')) { if (@($plan.checks | Where-Object { $script:ReuseCheckPhase[$_] -eq $ph }).Count -gt 0) { $phases.Add($ph) } }
    if ($Teardown) { $phases.Add('Teardown') }
    $phases.Add('Summary')
    $plan.phases = @($phases)
    if (@($plan.checks).Count -eq 0 -and -not $plan.provision.run -and @($svc).Count -eq 0 -and -not $Teardown) { $notes.Add('Nothing to do: every check passes on this estate and nothing changed. Use -Checks to repeat one, or -Teardown for the final run (GS-07).') }
    return $plan
}

function Format-SkelReusePlan {
    <# One block of console lines that says what the run will do and why (printed before anything runs). #>
    param([Parameter(Mandatory)]$Plan)
    $l = [System.Collections.Generic.List[string]]::new()
    $l.Add("Reuse plan: mode $($Plan.mode). $($Plan.reason)")
    if ($Plan.mode -eq 'blocked') { return @($l) }
    $l.Add("  provision : $(if ($Plan.provision.run) { "RUN ($($Plan.provision.kind)): $($Plan.provision.reason)" } else { "skip: $($Plan.provision.reason)" })")
    $l.Add("  deploy    : $(if (@($Plan.deploy.services).Count -gt 0) { (@($Plan.deploy.services) | ForEach-Object { $why = [string]$Plan.deploy.reasons[$_]; if (-not $why -and $Plan.deploy.reasons.Contains('all')) { $why = [string]$Plan.deploy.reasons['all'] }; "$_ ($(if ($why) { $why } else { 'planned' }))" }) -join '; ' } else { 'skip: no service source changed' })")
    $l.Add("  checks    : $(if (@($Plan.checks).Count -gt 0) { @($Plan.checks) -join ', ' } else { 'none' })")
    $l.Add("  phases    : $(@($Plan.phases) -join ' > ')")
    foreach ($n in @($Plan.notes)) { $l.Add("  note      : $n") }
    return @($l)
}
