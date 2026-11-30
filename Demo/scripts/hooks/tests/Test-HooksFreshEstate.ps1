#requires -Version 7.0
<#
.SYNOPSIS
    Fresh-estate and re-provision tests of the CS22 demo azd hooks (gs9-fix-dev; coordinator decision). No Azure, Entra, azd or network call is made.
.DESCRIPTION
    Why: an earlier walking-skeleton run crashed in preprovision.ps1 on a fresh estate (`$liveAccounts = if ($rgBefore) { @(...) } else { @() }` assigns $null; `$null.Count` throws under
    `Set-StrictMode -Version Latest`). Every earlier hook test mocked the library functions and none ran a hook against an estate that does not exist yet.
    What: each azd hook (preprovision, postprovision, predeploy, postdeploy, predown, postdown) and the library hooks/acr/AcrClamAv.ps1 is run as a REAL script in its own pwsh process, under
    Set-StrictMode -Version Latest, with az / azd / the HTTP exit stubbed (lib/Invoke-HookCase.ps1), for two sandboxes:
      (a) fresh        no resource group, no ACR, no pinned image, no salt, no Foundry account, no Entra object, no provision outputs, `az` answers empty;
      (b) reprovision  everything present as after a complete `azd up` (group, ACR with the pinned image, salt, Foundry account, apps, outputs, kill-switch values, job).
    Assertion for every case: the hook COMPLETES, or FAILS WITH AN INTENDED MESSAGE (a `throw "..."` of the hook or its library). A strict-mode or null exception (property not found, method on null,
    undefined variable, null array index, null argument binding, unknown command) or a runaway poll loop is a failure. preprovision and AcrClamAv also assert their effects.
    The hooks run from a temporary Demo tree whose scripts/, infra/, src/ and data/ are links to the real ones (read-only use), so `.azure/<env>` (Entra manifest, snapshots) and `.build` are
    written under the temp directory, never into the working tree.
    Run:  pwsh -NoProfile -File ./tests/Test-HooksFreshEstate.ps1        (also run by Test-Hooks.ps1)
    -Only         run only these targets (preprovision, postprovision, predeploy, postdeploy, predown, postdown, AcrClamAv).
    -ShowCalls    print every az / azd / REST call each case made, and the calls the fake had no rule for.
    -HooksSource  a directory holding another copy of scripts/hooks (for example `git archive <ref> Demo/scripts/hooks` unpacked): the temp tree uses it instead of the working copy, to show that the
                  tests FAIL on a baseline that still has a bug (the earlier-run pre-fix check). Nothing is written into it.
#>
[CmdletBinding()]
param([string[]]$Only, [switch]$ShowCalls, [string]$HooksSource)
Set-StrictMode -Version Latest
$testsDir = $PSScriptRoot
$Only = @($Only | ForEach-Object { $_ -split ',' } | Where-Object { $_ })   # `pwsh -File ... -Only a,b` arrives as one string
$demoRoot = (Resolve-Path (Join-Path $testsDir '../../..')).Path
. (Join-Path $demoRoot 'scripts/testing/DemoTestSettings.ps1')   # fake tenant settings for the child processes (each case also sets them itself)
Set-DemoTestSettings
$case = Join-Path $testsDir 'lib/Invoke-HookCase.ps1'
$pass = 0; $fail = 0
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }

# error identifiers and texts that mean "the hook code tripped over a null or an undefined name" (strict mode, null binding, missing command), not "the hook refused on purpose"
$script:UnintendedId = '(?i)PropertyNotFound|InvokeMethodOnNull|VariableIsUndefined|NullArray|IndexOnNull|CommandNotFound|ParameterArgumentValidationError|ParameterBinding|NullReference|NonExistingMember|MethodNotFound|InvalidCastFromNull|ArrayIndexExpression|InvalidArgument.*[Nn]ull'
$script:UnintendedText = '(?i)cannot be found on this object|null-valued expression|cannot be retrieved because it has not been set|Cannot index into a null array|is not recognized as a name of a cmdlet|Cannot bind argument to parameter|Cannot convert null|^HARNESS|You cannot call a method on a null'
function Get-ErrText { param($R) if ($R.error) { return "[$($R.error.line)] $($R.error.fqid): $($R.error.message)" } return '' }
function Pp { param($Obj, [string]$Name) if ($null -ne $Obj -and $Obj.PSObject.Properties[$Name]) { return $Obj.PSObject.Properties[$Name].Value } return $null }   # strict-mode-safe property read of a result
function Get-CaseOutcome {
    param($Result)
    if ($Result.completed) { return 'completed' }
    $e = $Result.error
    if ($null -eq $e) { return 'UNINTENDED (no result)' }
    if (([string]$e.fqid -match $script:UnintendedId) -or ([string]$e.message -match $script:UnintendedText)) { return 'UNINTENDED' }
    return 'intended'
}

# ---- a temporary Demo tree: read-only links to the real scripts/infra/src/data, a real .azure and .build under the temp directory -------------------------------------
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-fresh-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$tree = Join-Path $tmp 'Demo'
New-Item -ItemType Directory -Force -Path $tree | Out-Null
$linkType = if ($IsWindows) { 'Junction' } else { 'SymbolicLink' }
$links = @()
foreach ($d in 'infra', 'src', 'data') {
    $t = Join-Path $demoRoot $d
    if (Test-Path $t) { $null = New-Item -ItemType $linkType -Path (Join-Path $tree $d) -Target $t; $links += (Join-Path $tree $d) }
}
if ($HooksSource) {
    # scripts/ becomes a real directory of links, so `hooks` can point at another copy of the hook scripts
    New-Item -ItemType Directory -Force -Path (Join-Path $tree 'scripts') | Out-Null
    foreach ($c in Get-ChildItem (Join-Path $demoRoot 'scripts') -Directory -Force) {
        $target = if ($c.Name -eq 'hooks') { (Resolve-Path $HooksSource).Path } else { $c.FullName }
        $null = New-Item -ItemType $linkType -Path (Join-Path (Join-Path $tree 'scripts') $c.Name) -Target $target; $links += (Join-Path (Join-Path $tree 'scripts') $c.Name)
    }
}
else { $null = New-Item -ItemType $linkType -Path (Join-Path $tree 'scripts') -Target (Join-Path $demoRoot 'scripts'); $links += (Join-Path $tree 'scripts') }
# `python` of the hooks (the managed hook venv is created from it) must never reach a package index from a test: a shim that fails `-m venv` like a machine without Python
$shim = Join-Path $tmp 'shim'; New-Item -ItemType Directory -Force -Path $shim | Out-Null
if ($IsWindows) { foreach ($n in 'python.cmd', 'python3.cmd') { Set-Content -Path (Join-Path $shim $n) -Value "@echo off`r`nexit /b 9" -Encoding ascii } }
else { foreach ($n in 'python', 'python3') { $p = Join-Path $shim $n; Set-Content -Path $p -Value "#!/bin/sh`nexit 9" -Encoding ascii; & chmod +x $p } }
$savedPath = $env:PATH
$env:PATH = $shim + [IO.Path]::PathSeparator + $env:PATH

function Invoke-Case {
    param([string]$Hook, [string]$Scenario, [string]$Fault = 'none')
    $sandbox = Join-Path $tmp "sb-$Hook-$Scenario$(if ($Fault -ne 'none') { "-$Fault" })"; New-Item -ItemType Directory -Force -Path $sandbox | Out-Null
    $azureDir = Join-Path $tree '.azure'; if (Test-Path $azureDir) { Remove-Item $azureDir -Recurse -Force }   # a clean manifest area per case (a real directory, not a link)
    $out = Join-Path $sandbox 'result.json'; $log = Join-Path $sandbox 'console.log'
    $argList = @('-NoProfile', '-NonInteractive', '-File', $case, '-Hook', $Hook, '-Scenario', $Scenario, '-DemoTree', $tree, '-ResultPath', $out, '-SandboxDir', $sandbox, '-Fault', $Fault)
    $p = Start-Process -FilePath (Get-Command pwsh).Source -ArgumentList $argList -NoNewWindow -PassThru -RedirectStandardOutput $log -RedirectStandardError (Join-Path $sandbox 'err.log')
    if (-not $p.WaitForExit(300000)) { Stop-Process -Id $p.Id -Force; return [pscustomobject]@{ completed = $false; error = [pscustomobject]@{ message = 'HARNESS: the case did not finish within 300 s'; fqid = 'timeout'; type = ''; line = '' }; calls = @(); unhandled = @(); azdSets = $null; extra = $null } }
    if (-not (Test-Path $out)) {
        $e = (Get-Content (Join-Path $sandbox 'err.log') -Raw -ErrorAction SilentlyContinue); $c = (Get-Content $log -Raw -ErrorAction SilentlyContinue)
        return [pscustomobject]@{ completed = $false; error = [pscustomobject]@{ message = "HARNESS: no result file. stderr: $e | stdout tail: $(if ($c) { $c.Substring([Math]::Max(0, $c.Length - 600)) })"; fqid = 'harness'; type = ''; line = '' }; calls = @(); unhandled = @(); azdSets = $null; extra = $null }
    }
    return (Get-Content $out -Raw | ConvertFrom-Json)
}
function Show-Result {
    param([string]$Label, $R)
    $o = Get-CaseOutcome $R
    $msg = Get-ErrText $R
    Write-Host ("     {0}: {1} {2}" -f $Label, $o, $msg) -ForegroundColor DarkGray
    if ($ShowCalls) { foreach ($c in @($R.calls)) { Write-Host "       $c" -ForegroundColor DarkGray }; foreach ($c in @($R.unhandled)) { Write-Host "       UNHANDLED $c" -ForegroundColor DarkYellow } }
}
function Test-AzdSet { param($R, [string]$Name) return (@($R.calls | Where-Object { $_ -like "azd env set $Name *" }).Count -gt 0) }
function Get-AzdSet { param($R, [string]$Name) $c = @($R.calls | Where-Object { $_ -like "azd env set $Name *" }) | Select-Object -Last 1; if ($c) { return ([string]$c).Substring("azd env set $Name ".Length).Split(' ')[0] } return $null }
function Test-Called { param($R, [string]$Pattern) return (@($R.calls | Where-Object { $_ -like $Pattern }).Count -gt 0) }

$pin = Get-Content -Raw (Join-Path $demoRoot 'infra/clamav-image.json') | ConvertFrom-Json
$gitBefore = $null
try { $gitBefore = (& git -C $demoRoot status --porcelain -- . 2>$null) -join "`n" } catch { $gitBefore = $null }

try {
    $hooks = @('preprovision', 'postprovision', 'predeploy', 'postdeploy', 'predown', 'postdown', 'AcrClamAv')
    if ($Only.Count) { $hooks = @($hooks | Where-Object { $Only -contains $_ }) }
    $res = @{}
    foreach ($h in $hooks) {
        foreach ($s in 'fresh', 'reprovision') {
            $r = Invoke-Case -Hook $h -Scenario $s
            $res["$h/$s"] = $r
            $o = Get-CaseOutcome $r
            $label = if ($h -eq 'AcrClamAv') { 'acr/AcrClamAv.ps1' } else { "$h.ps1" }
            $what = if ($s -eq 'fresh') { 'fresh estate (no group, ACR, salt, Foundry account, Entra object or provision output; empty az answers)' } else { 're-provision (everything present)' }
            Assert "H219 $label under strict mode, $what : completes or fails with an intended message, never a strict-mode/null exception" ($o -in 'completed', 'intended') "-> $o $(Get-ErrText $r)"
            Show-Result "$h/$s" $r
        }
    }

    # ---- what preprovision and AcrClamAv must DO on each sandbox ---------------------------------------------------------------------------------------------------
    if ('preprovision' -in $hooks) {
        $f = $res['preprovision/fresh']; $p = $res['preprovision/reprovision']
        Assert 'H219 preprovision [fresh]: completes (the earlier-run crash was `$null.Count` of the empty Foundry account list at preprovision.ps1:106/113)' ($f.completed -eq $true) "-> $(Get-ErrText $f)"
        Assert 'H219 preprovision [fresh]: generates FOUNDRY_NAME_SALT (6 lower-case letters or digits), creates the group and ACR (az deployment sub create) and imports the pinned ClamAV digest' ((Get-AzdSet $f 'FOUNDRY_NAME_SALT') -cmatch '^[a-z0-9]{6}$' -and (Test-Called $f 'az deployment sub create*') -and (Test-Called $f 'az acr import*') -and ((Get-AzdSet $f 'CLAMAV_IMAGE_DIGEST') -eq $pin.digest))
        Assert 'H219 preprovision [fresh]: the Entra apps are created and published (six ENTRA_* values), and the flags of a fresh estate are false' ((@('ENTRA_WORKBENCH_CLIENT_ID', 'ENTRA_WORKBENCH_APP_ID_URI', 'ENTRA_PLATFORM_CLIENT_ID', 'ENTRA_PLATFORM_APP_ID_URI', 'ENTRA_TOOLS_CLIENT_ID', 'ENTRA_TOOLS_APP_ID_URI' | Where-Object { -not (Test-AzdSet $f $_) }).Count -eq 0) -and ((Get-AzdSet $f 'APIM_KILLSWITCH_READY') -eq 'false') -and ((Get-AzdSet $f 'OPS_RUNNER_EXISTS') -eq 'false'))
        Assert 'H219 preprovision [reprovision]: completes, keeps the salt, creates nothing (no deployment, no import) and leaves the true flags alone' (($p.completed -eq $true) -and -not (Test-AzdSet $p 'FOUNDRY_NAME_SALT') -and -not (Test-Called $p 'az deployment sub create*') -and -not (Test-Called $p 'az acr import*')) "-> $(Get-ErrText $p)"
        # DEV-069 (APIM scheduled maintenance): the estate is healthy and armed but the APIM management endpoint answers 500 ManagementApiRequestFailed
        Assert 'DEV-069 preprovision [fresh]: a DEFINITIVE absence (404 of the group / APIM) is still "not ready": APIM_KILLSWITCH_READY = false' ((Get-AzdSet $f 'APIM_KILLSWITCH_READY') -eq 'false')
        $q = Invoke-Case -Hook 'preprovision' -Scenario 'partial'; Show-Result 'preprovision/partial (404)' $q
        Assert 'DEV-069 preprovision [partial: group present, APIM absent (404)]: APIM_KILLSWITCH_READY = false' ((Get-AzdSet $q 'APIM_KILLSWITCH_READY') -eq 'false')
        $q = Invoke-Case -Hook 'preprovision' -Scenario 'reprovision' -Fault 'once'; Show-Result 'preprovision/reprovision (500 x3 then healthy)' $q
        Assert 'DEV-069 preprovision [reprovision, APIM management endpoint failing for 3 reads]: retried with back-off, completes, and NEVER sets APIM_KILLSWITCH_READY (the true flag stays true)' (($q.completed -eq $true) -and ((Pp $q.extra 'faultHits') -eq 3) -and -not (Test-AzdSet $q 'APIM_KILLSWITCH_READY')) "-> $(Get-ErrText $q)"
        $q = Invoke-Case -Hook 'preprovision' -Scenario 'reprovision' -Fault 'persistent'; Show-Result 'preprovision/reprovision (500 persistent)' $q
        Assert 'DEV-069 preprovision [reprovision, APIM management endpoint failing for good]: stops with its own clear message, never writes APIM_KILLSWITCH_READY=false, deploys nothing' (((Get-CaseOutcome $q) -eq 'intended') -and ([string](Get-ErrText $q) -match 'Cannot tell whether named value') -and ([string](Get-ErrText $q) -match 'APIM_KILLSWITCH_READY is NOT set to false') -and -not (Test-AzdSet $q 'APIM_KILLSWITCH_READY') -and -not (Test-Called $q 'az deployment sub create*')) "-> $(Get-ErrText $q)"
        # the retry after an interrupted first preprovision (group and ACR exist, nothing else) and a lost salt under a live account
        $q = Invoke-Case -Hook 'preprovision' -Scenario 'partial'; Show-Result 'preprovision/partial' $q
        Assert 'H219 preprovision [partial: group and ACR exist, no Foundry account, no salt, no pinned image]: completes, generates the salt and imports the pinned image (the group-present branch of the earlier-run bug: an empty account list from a group that exists)' (($q.completed -eq $true) -and ((Get-AzdSet $q 'FOUNDRY_NAME_SALT') -cmatch '^[a-z0-9]{6}$') -and (Test-Called $q 'az cognitiveservices account list*') -and (Test-Called $q 'az acr import*')) "-> $(Get-ErrText $q)"
        $q = Invoke-Case -Hook 'preprovision' -Scenario 'orphan'; Show-Result 'preprovision/orphan' $q
        Assert 'H219 preprovision [orphan: a Foundry account exists but the azd salt is lost]: stops with its own message (FOUNDRY_NAME_SALT is empty ... tear the estate down), not a null exception, and creates nothing' (((Get-CaseOutcome $q) -eq 'intended') -and ([string](Get-ErrText $q) -match 'FOUNDRY_NAME_SALT is empty') -and -not (Test-AzdSet $q 'FOUNDRY_NAME_SALT') -and -not (Test-Called $q 'az deployment sub create*')) "-> $(Get-ErrText $q)"
    }
    if ('AcrClamAv' -in $hooks) {
        $f = $res['AcrClamAv/fresh']; $p = $res['AcrClamAv/reprovision']
        Assert 'H219 AcrClamAv [fresh]: creates the registry (deployed), imports the pinned digest and reads it back (imported, same digest)' (($f.completed -eq $true) -and ((Pp $f.extra 'registryAction') -eq 'deployed') -and ((Pp $f.extra 'imageAction') -eq 'imported') -and ((Pp $f.extra 'digest') -eq $pin.digest) -and ((Pp $f.extra 'readDigest') -eq $pin.digest)) "-> $(Get-ErrText $f)"
        Assert 'H219 AcrClamAv [reprovision]: reuses the registry and finds the pinned digest present (no deployment, no import)' (($p.completed -eq $true) -and ((Pp $p.extra 'registryAction') -eq 'reused') -and ((Pp $p.extra 'imageAction') -eq 'present') -and -not (Test-Called $p 'az acr import*')) "-> $(Get-ErrText $p)"
    }
    # a fresh estate must not turn the gate hooks into a crash: they stop with the message that names what is missing
    foreach ($h in 'postprovision', 'predeploy', 'postdeploy') {
        if ($h -notin $hooks) { continue }
        $f = $res["$h/fresh"]
        Assert "H219 $h.ps1 [fresh]: stops with a message that names what is missing (azd value or gate), it does not pretend to succeed" (($f.completed -eq $false) -and ((Get-CaseOutcome $f) -eq 'intended') -and ([string](Get-ErrText $f) -match 'missing|not true|not generated|gate failed|set it|Provision first')) "-> $(Get-ErrText $f)"
    }
    foreach ($h in 'predown', 'postdown') {
        if ($h -notin $hooks) { continue }
        $f = $res["$h/fresh"]
        Assert "H219 $h.ps1 [fresh]: a teardown of an estate that does not exist completes (nothing to guard / nothing left to remove)" ($f.completed -eq $true) "-> $(Get-ErrText $f)"
    }
    # a re-provision / provisioned estate: the hooks get all the way through
    if ('postprovision' -in $hooks) {
        $p = $res['postprovision/reprovision']
        Assert 'H219 postprovision [reprovision]: runs all eight steps to the end (blocklist, ClamAV pin check, ops-runner build and job patch, app roles, SQL job, kill-switch values and writer roles) and imports nothing' (($p.completed -eq $true) -and (Test-Called $p 'PUT management.azure.com*raiBlocklistItems*') -and (Test-Called $p 'az acr build*') -and ((Pp $p.extra 'jobStarts') -ge 1) -and ((Pp $p.extra 'assignments') -ge 1) -and (Test-Called $p 'PUT management.azure.com*namedValues*') -and -not (Test-Called $p 'az acr import*')) "-> $(Get-ErrText $p)"
        # DEV-113: the fail-closed MCP tool-set check (step 0b) reads every server's tools (read-only) and passes when they equal the build output
        $toolReads = @($p.calls | Where-Object { $_ -like 'GET management.azure.com*/Microsoft.ApiManagement/service/*/apis/*/tools' })
        Assert 'DEV-113/06 postprovision [reprovision]: step 0b reads the tools of all 8 MCP servers (GET only, no tool or API write) and the hook goes on when every server exposes exactly its build-output tools, one entity each on its operation' (($p.completed -eq $true) -and ($toolReads.Count -eq 8) -and -not (Test-Called $p 'PUT management.azure.com*/apis/*') -and -not (Test-Called $p 'DELETE management.azure.com*/apis/*')) "-> $($toolReads.Count) tool reads; $(Get-ErrText $p)"
        $q = Invoke-Case -Hook 'postprovision' -Scenario 'reprovision' -Fault 'mcptools'; Show-Result 'postprovision/reprovision (the final deployment RC tool loss)' $q
        $qm = [string](Get-ErrText $q)
        Assert 'DEV-113 postprovision [reprovision, the final deployment RC state: 2 of 21 tools left]: FAILS with its own message that names every missing tool (save_extraction_result, submit_screening, ...), the unexpected one (legacy_tool) and the counts' (((Get-CaseOutcome $q) -eq 'intended') -and ($qm -match 'MCP tool sets of .* are NOT what the build output defines') -and ($qm -match '19 of 21 tools missing, 0 duplicate entities') -and ($qm -match 'mcp-tf-extraction live 2 entities for 3 tools; missing: save_extraction_result') -and ($qm -match 'submit_screening') -and ($qm -match 'submit_payment_instruction') -and ($qm -match 'unexpected: legacy_tool') -and ($qm -match 'Do NOT deploy the agents')) "-> $qm"
        Assert 'DEV-113 postprovision [reprovision, tools missing]: stops right after the blocklist (fail fast): no ops-runner build, no SQL job, no kill-switch write, no flag written, no APIM write' ((-not (Test-Called $q 'az acr build*')) -and ((Pp $q.extra 'jobStarts') -eq 0) -and -not (Test-Called $q 'PUT management.azure.com*namedValues*') -and -not (Test-AzdSet $q 'APIM_KILLSWITCH_READY') -and -not (Test-AzdSet $q 'APIM_POLICY_MODE') -and -not (Test-Called $q 'PUT management.azure.com*/apis/*')) "-> $(Get-ErrText $q)"
        # DEV-114: the earlier-revision state (19 tools each carried by a generated-ID entity AND a named twin) fails step 0b with the duplicates named, and stops fail-fast
        $d = Invoke-Case -Hook 'postprovision' -Scenario 'reprovision' -Fault 'mcpdup'; Show-Result 'postprovision/reprovision (earlier-revision duplicate tools)' $d
        $dm = [string](Get-ErrText $d)
        Assert 'DEV-114 postprovision [reprovision, the earlier-revision state: 19 duplicated tools]: FAILS with its own message (0 missing, 19 duplicate entities, each duplicated tool with both entities) and the clean-up remedy' (((Get-CaseOutcome $d) -eq 'intended') -and ($dm -match '0 of 21 tools missing, 19 duplicate entities, 8 of 8 servers differ') -and ($dm -match 'duplicated: save_extraction_result x2 \[6b06a0fc463461109c573e[0-9a-f]{2}, save_extraction_result\]') -and ($dm -notmatch 'get_layout_result x2') -and ($dm -match 'Remove-DemoMcpDuplicateTools\.ps1') -and ($dm -match 'Do NOT deploy the agents')) "-> $dm"
        Assert 'DEV-114 postprovision [reprovision, duplicated tools]: stops right after the blocklist (fail fast; GET only on the tools, no DELETE, no APIM write, no flag)' ((-not (Test-Called $d 'az acr build*')) -and ((Pp $d.extra 'jobStarts') -eq 0) -and -not (Test-Called $d 'PUT management.azure.com*/apis/*') -and -not (Test-Called $d 'DELETE management.azure.com*/apis/*') -and -not (Test-AzdSet $d 'APIM_KILLSWITCH_READY')) "-> $(Get-ErrText $d)"
    }
    if ('predeploy' -in $hooks) {
        $p = $res['predeploy/reprovision']
        Assert 'H219 predeploy [reprovision]: the three azd flags pass on a provisioned estate (the only gate left is the managed Python, which the harness makes unavailable on purpose: no package index from a test)' (($p.completed -eq $false) -and ((Get-CaseOutcome $p) -eq 'intended') -and ([string](Get-ErrText $p) -match 'managed hook Python') -and ([string](Get-ErrText $p) -notmatch 'APIM_KILLSWITCH_READY|APIM_POLICY_MODE|OPS_RUNNER_EXISTS')) "-> $(Get-ErrText $p)"
    }
    if ('postdeploy' -in $hooks) {
        $p = $res['postdeploy/reprovision']
        Assert 'H219 postdeploy [reprovision]: waits for the Function health route (answers 200) and reaches Deploy-Agents.ps1 (which stops at the managed Python the harness withholds)' ((Test-Called $p 'GET https://func-workflow.example.test/api/healthz') -and ((Get-CaseOutcome $p) -eq 'intended') -and ([string](Get-ErrText $p) -match 'python')) "-> $(Get-ErrText $p)"
    }
    if ('predown' -in $hooks) {
        $p = $res['predown/reprovision']
        Assert 'H219 predown [reprovision]: completes (snapshot written, Foundry agent delete attempted; a delete failure is a warning, never a stop)' ($p.completed -eq $true) "-> $(Get-ErrText $p)"
        Assert 'DEV-092 predown [reprovision]: the snapshot records the ARM id of the resource-group budget (it outlives the group), read-only (no budget write or delete)' ((@($p.extra.snapshotBudgetIds | Where-Object { $_ -match '(?i)^/subscriptions/[0-9a-f-]{36}/resourceGroups/rg-cs22demo-tfx1-sdc/providers/Microsoft\.Consumption/budgets/budget-cs22demo-tfx1$' }).Count -eq 1) -and (Test-Called $p 'GET management.azure.com*Microsoft.Consumption/budgets*') -and -not (Test-Called $p 'DELETE management.azure.com*budgets*') -and -not (Test-Called $p 'PUT management.azure.com*budgets*')) "-> ids: $(@($p.extra.snapshotBudgetIds) -join ', ')"
    }
    if ('postdown' -in $hooks) {
        foreach ($s in 'fresh', 'reprovision') {
            $p = $res["postdown/$s"]
            Assert "H219 postdown [$s]: completes and clears FOUNDRY_NAME_SALT (the next estate gets a new Foundry account name)" (($p.completed -eq $true) -and (Test-Called $p 'azd env set FOUNDRY_NAME_SALT  -e*')) "-> $(Get-ErrText $p)"
        }
        $p = $res['postdown/reprovision']
        Assert 'H219 postdown [reprovision]: deletes the resource group and removes the Entra objects it created' ((Test-Called $p 'DELETE management.azure.com*resourcegroups*') -and (Test-Called $p 'DELETE graph.microsoft.com*deletedItems*'))
        Assert 'DEV-092 postdown [reprovision]: the resource-group budget (which outlives the group) is deleted BY ID: the fake still held it after nothing else removed it, and it is gone at the end' ((Test-Called $p 'DELETE management.azure.com*/Microsoft.Consumption/budgets/budget-cs22demo-tfx1') -and ($p.extra.budgetStillThere -eq $false)) "-> $(Get-ErrText $p)"
        $f = $res['postdown/fresh']
        Assert 'DEV-092 postdown [fresh]: a budget that is not there (404) is absent: no budget DELETE is sent and the hook completes' (($f.completed -eq $true) -and -not (Test-Called $f 'DELETE management.azure.com*budgets*'))
    }
}
finally {
    $env:PATH = $savedPath
    foreach ($l in $links) { try { (Get-Item $l -Force).Delete() } catch { Write-Host "WARN could not remove the link $l" -ForegroundColor Yellow } }
    if (-not (@($links | Where-Object { Test-Path $_ })).Count) { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
    else { Write-Host "WARN the temp tree $tmp still holds links; it was left in place (delete the links first)." -ForegroundColor Yellow }
}
$gitAfter = $null
try { $gitAfter = (& git -C $demoRoot status --porcelain -- . 2>$null) -join "`n" } catch { $gitAfter = $null }
Assert 'H219 the fresh-estate runs changed nothing in the working tree (git status of Demo/ is the same before and after)' ($gitBefore -eq $gitAfter) "before/after differ"
Write-Host ("`n{0} passed, {1} failed" -f $pass, $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
exit $(if ($fail) { 1 } else { 0 })
