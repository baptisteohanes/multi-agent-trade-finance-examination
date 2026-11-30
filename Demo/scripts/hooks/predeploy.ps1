#requires -Version 7.0
<#
.SYNOPSIS
    azd `predeploy` hook (extended): readiness gate before images and code ship. Read-only toward Azure and the azd environment; vendors the common code into the workflow package folder.
.DESCRIPTION
    Fails (and so stops azd) unless:
      * APIM_KILLSWITCH_READY is `true` and APIM_POLICY_MODE is `generated` (postprovision arrived at the end, so the MCP servers carry the generated policies);
      * OPS_RUNNER_EXISTS is `true` (the ops-runner image is built and the job points at it);
      * `python -B src/agents/build/build.py --check` passes: the committed agent build output is current (no stale policy, OpenAPI, instruction or manifest file);
      * (DEV-019) `python ./src/common/tools/locks.py check` passes: every hash-locked requirements file is sha256 only and public-index only;
      * `python ./src/workflow/build/vendor_common.py` succeeds (copies Demo/src/common/tfdemo_common into Demo/src/workflow/tfdemo_common, a git-ignored build product, so the Function package
        contains it) and `python ./src/workflow/build/sync_agent_assets.py --check` passes (runtime/schemas equals the agent build output). Both run from Demo/ and fail the hook on error.
    Nothing is created or changed in Azure or in the azd environment.
#>
[CmdletBinding()]
param([string]$EnvironmentName)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')

$h = Initialize-Hook -Hook 'predeploy' -Environment $EnvironmentName
Write-HookPlan -Hook 'predeploy' -Reads @('APIM_KILLSWITCH_READY, APIM_POLICY_MODE, OPS_RUNNER_EXISTS', 'Demo/src/agents/build/out (build.py --check)') -Items @('change nothing in Azure or the azd environment', 'vendor common code into src/workflow and check the workflow schemas (local build product)')
$problems = [System.Collections.Generic.List[string]]::new()
if ((Get-EnvValue -Name 'APIM_KILLSWITCH_READY' -Default 'false') -ne 'true') { $problems.Add('APIM_KILLSWITCH_READY is not true: the postprovision hook has not armed the MCP policies. Run `azd provision` (or the postprovision hook) first.') }
if ((Get-EnvValue -Name 'APIM_POLICY_MODE' -Default 'bootstrap') -ne 'generated') { $problems.Add('APIM_POLICY_MODE is not generated: the MCP servers still answer 503 (bootstrap policy).') }
if ((Get-EnvValue -Name 'OPS_RUNNER_EXISTS' -Default 'false') -ne 'true') { $problems.Add('OPS_RUNNER_EXISTS is not true: the ops-runner image has not been built. Run the postprovision hook.') }

$build = Join-Path (Get-DemoRoot) 'src/agents/build/build.py'
# DEV-021: the build scripts run with the managed, hash-locked hook venv (PyYAML, requests), never with whatever the system Python lacks
$py = $null
try { $py = [pscustomobject]@{ Source = (Initialize-HookPython) } }
catch { $problems.Add("the managed hook Python is not available: $($_.Exception.Message)") }
if (-not $py) { }
elseif (-not (Test-Path $build)) { $problems.Add("Agent build script not found: $build") }
else {
    $out = & $py.Source -B $build --check 2>&1
    if ($LASTEXITCODE -ne 0) {
        $tail = (@($out) | Select-Object -Last 8 | ForEach-Object { Hide-Secrets "$_" }) -join "`n"
        $hint = if ($tail -match "No module named 'yaml'") { "`nThe managed hook venv lacks PyYAML: delete Demo/.build/agents-venv and run the hook again (it reinstalls from scripts/agents/requirements.lock)." } else { '' }
        $problems.Add("build.py --check failed: the generated agent output is stale or missing. Run: python -B src/agents/build/build.py$hint`n$tail")
    }
    else { Write-Step 'build.py --check passed: the agent build output is current.' }
}
# Workflow package vendoring (packaging note): the Function package is built from Demo/src/workflow only, so the shared tfdemo_common code is vendored into it by a script (a git-ignored
# local build product) and the generated agent schemas are checked against the build output BEFORE azd packages the app. Both run from Demo/ and fail the hook on error.
if ($py) {
    Push-Location (Get-DemoRoot)
    try {
        # the lock rule (DEV-019): every hash-locked requirements file is sha256 only and uses the public index, or the image / Oryx build fails late with "Allowed hash algorithms ... sha256, sha384, sha512"
        foreach ($step in @(@('./src/common/tools/locks.py', 'check'), @('./src/workflow/build/vendor_common.py'), @('./src/workflow/build/sync_agent_assets.py', '--check'))) {
            if (-not (Test-Path $step[0])) { $problems.Add("Workflow build script not found: $($step[0])"); continue }
            $out = & $py.Source -B @step 2>&1
            if ($LASTEXITCODE -ne 0) {
                $tail = (@($out) | Select-Object -Last 8 | ForEach-Object { Hide-Secrets "$_" }) -join "`n"
                $problems.Add("$($step -join ' ') failed (exit $LASTEXITCODE): the workflow package would ship without the vendored common code or with stale schemas. Run it by hand from Demo/ and fix the cause.`n$tail")
            }
            else { Write-Step "$($step -join ' ') passed." }
        }
    }
    finally { Pop-Location }
}
if ($problems.Count -gt 0) { throw "predeploy gate failed:`n - $($problems -join "`n - ")" }
Write-Step 'predeploy gate passed.'
