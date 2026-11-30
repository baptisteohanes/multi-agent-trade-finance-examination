#requires -Version 7.0
<#
.SYNOPSIS
    Runbook fallback (not a hook): deploy the workflow Function package with `az functionapp deployment source config-zip` when `azd deploy workflow` fails.
.DESCRIPTION
    G0 D24: `az functionapp deploy` (the SCM `onedeploy` endpoint) returned 502 on the probe Flex app before any deployment record existed; `config-zip` is the fallback that worked, and the
    only one this demo uses (architecture §12.5). This script deploys a BUILT package zip: the package must contain its dependencies (`.python_packages/lib/site-packages`) and the command
    passes `--build-remote false` (DEV-020: az sets `remoteBuild: True` on Flex otherwise, and Oryx re-runs pip over the lock). `-Build` creates the zip first with `src/workflow/build/build_package.py`
    (vendors tfdemo_common, installs the hash-locked Linux x86_64 / Python 3.12 wheels with uv). It never calls `az functionapp deploy`.
    Needs the interactive MFA operator (or DEMO_AUTH_MODE=Spn). The Function app name is the azd output SERVICE_WORKFLOW_NAME.
#>
[CmdletBinding()]
param([string]$PackagePath, [string]$EnvironmentName, [switch]$Build)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/HookCommon.ps1')

if ($Build) {
    if (-not $PackagePath) { $PackagePath = Join-Path (Get-DemoRoot) '.build/workflow/workflow.zip' }
    $PackagePath = [IO.Path]::GetFullPath($PackagePath)
    $null = New-Item -ItemType Directory -Force -Path (Split-Path $PackagePath -Parent)
    $pkgPy = Initialize-HookPython
    Push-Location (Get-DemoRoot)
    try { & $pkgPy -B ./src/workflow/build/build_package.py --out $PackagePath; if ($LASTEXITCODE -ne 0) { throw "build_package.py failed (exit $LASTEXITCODE); uv must be on PATH." } }
    finally { Pop-Location }
}
if (-not $PackagePath -or -not (Test-Path $PackagePath -PathType Leaf) -or [IO.Path]::GetExtension($PackagePath) -ne '.zip') { throw "PackagePath must be an existing .zip file (or use -Build): $PackagePath" }
$h = Initialize-Hook -Hook 'Publish-WorkflowPackage' -Environment $EnvironmentName
$func = Get-EnvValue -Name 'SERVICE_WORKFLOW_NAME' -Required
Write-HookPlan -Hook 'Publish-WorkflowPackage' -Reads @('SERVICE_WORKFLOW_NAME', $PackagePath) -Items @("deploy the zip to Function app $func in $($h.ResourceGroup) with az functionapp deployment source config-zip (never az functionapp deploy)")
$null = Invoke-Az -ArgList (Get-ConfigZipArgs -ResourceGroup $h.ResourceGroup -FunctionName $func -PackagePath (Resolve-Path $PackagePath).Path)
Write-Step "Package deployed to $func. Run postdeploy (or wait for /api/healthz) to confirm the host started."
