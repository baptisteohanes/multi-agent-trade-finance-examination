#requires -Version 7.0
<#
.SYNOPSIS  Repeatable dependency audit of the CS22 demo: pip-audit over every hash-locked Python requirements file, npm audit over the workbench SPA. Reads and reports only.
.DESCRIPTION
    Creates (once, from the hash-locked Demo/scripts/audit/requirements.lock) the gitignored tool venv Demo/.build/audit-venv with pip-audit, then runs Demo/scripts/audit/dependency_audit.py:
      * every lock of Demo/src/common/tools/locks.py SPECS (all services, hooks venv, dataset generator, e2e browser driver, this tool) plus src/agents/build/requirements.txt,
        each with `pip-audit -r <file> --require-hashes --no-deps --disable-pip`; severities come from OSV (pip-audit gives none); an unclassifiable finding is UNKNOWN and blocks;
      * `npm audit` and `npm audit --omit=dev` in Demo/src/workbench/web (package-lock.json only; nothing is installed). When npm cannot reach an advisory endpoint (the configured internal mirror
        rate-limits it with 429, the public registry can fail the TLS handshake on a managed machine) the same lock file is checked against OSV's npm ecosystem and the report says so.
    Output: Demo/.build/audit/audit-results.json and audit-results.md. Exit 1 when a High or Critical (default; -FailOn) finding exists in a RUNTIME set; findings in dev tooling only are reported.
    No Azure, Entra or Foundry call is made. The network is the public package registries, OSV and, only when you pass them, a mirror.
.PARAMETER OutDir        Report folder (default Demo/.build/audit).
.PARAMETER FailOn        moderate | high | critical (default high).
.PARAMETER PipIndex      A mirror simple index, ONLY when pypi.org / files.pythonhosted.org is blocked (the documented mirror: https://packagefeedproxy.microsoft.io/pypi/simple/). Recorded in the report.
.PARAMETER NpmRegistry   A mirror registry, ONLY when registry.npmjs.org is blocked. Recorded in the report.
.PARAMETER SkipPython    Skip the Python locks.
.PARAMETER SkipNpm       Skip the npm audit.
.PARAMETER NoOsvFallback Do not fall back to OSV when npm audit cannot reach an advisory endpoint (the run then fails on npm).
.EXAMPLE   pwsh -NoProfile -File Demo/scripts/audit/Invoke-DependencyAudit.ps1
.EXAMPLE   pwsh -NoProfile -File Demo/scripts/audit/Invoke-DependencyAudit.ps1 -PipIndex https://packagefeedproxy.microsoft.io/pypi/simple/
#>
[CmdletBinding()]
param(
    [string]$OutDir,
    [ValidateSet('moderate', 'high', 'critical')][string]$FailOn = 'high',
    [string]$PipIndex,
    [string]$NpmRegistry,
    [switch]$SkipPython,
    [switch]$SkipNpm,
    [switch]$NoOsvFallback
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:AuditRoot = $PSScriptRoot
$script:DemoRoot = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path

function Get-AuditPython {
    <# The interpreter that creates the tool venv: `python` or `python3` from PATH that really runs 3.10 or newer (pip-audit's own requirement). The Windows Store alias stub is skipped because it cannot run. #>
    foreach ($name in 'python', 'python3') {
        foreach ($c in @(Get-Command $name -All -ErrorAction SilentlyContinue)) {
            if ($c.Source -match 'WindowsApps') { continue }
            $v = & $c.Source -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null
            if ($LASTEXITCODE -eq 0 -and $v -match '^3\.(\d+)$' -and [int]$Matches[1] -ge 10) { return $c.Source }
        }
    }
    throw 'Python 3.10 or newer is required on PATH (it creates the audit tool venv Demo/.build/audit-venv).'
}

function Get-AuditVenvPath {
    param([string]$Root = $script:DemoRoot)
    $venv = Join-Path $Root '.build/audit-venv'
    $py = if ($IsWindows) { Join-Path $venv 'Scripts/python.exe' } else { Join-Path $venv 'bin/python' }
    $pa = if ($IsWindows) { Join-Path $venv 'Scripts/pip-audit.exe' } else { Join-Path $venv 'bin/pip-audit' }
    return [pscustomobject]@{ Venv = $venv; Python = $py; PipAudit = $pa }
}

function Get-AuditToolArguments {
    <# Pure: the argument list of dependency_audit.py for the switches given (unit-tested without any network). #>
    param([string]$Script, [string]$Out, [string]$PipAudit, [string]$FailOn = 'high', [string]$PipIndex, [string]$NpmRegistry, [switch]$SkipPython, [switch]$SkipNpm, [switch]$NoOsvFallback)
    $a = @('-B', $Script, '--out', $Out, '--pip-audit', $PipAudit, '--fail-on', $FailOn)
    if ($PipIndex) { $a += @('--pip-index', $PipIndex) }
    if ($NpmRegistry) { $a += @('--npm-registry', $NpmRegistry) }
    if ($SkipPython) { $a += '--skip-python' }
    if ($SkipNpm) { $a += '--skip-npm' }
    if ($NoOsvFallback) { $a += '--no-osv-fallback' }
    return , $a
}

function Initialize-AuditVenv {
    <# Creates Demo/.build/audit-venv and installs pip-audit from the hash-locked scripts/audit/requirements.lock (--require-hashes). Re-run safe: a stamp of the lock hash skips a current venv. #>
    param([string]$Root = $script:DemoRoot, [string]$SystemPython, [string]$Index)
    $paths = Get-AuditVenvPath -Root $Root
    $lock = Join-Path $Root 'scripts/audit/requirements.lock'
    if (-not (Test-Path $lock)) { throw "The audit lock is missing: $lock (python Demo/src/common/tools/locks.py regenerate --only audit)." }
    $stamp = Join-Path $paths.Venv ".lock-$((Get-FileHash $lock -Algorithm SHA256).Hash.Substring(0, 12))"
    if (-not (Test-Path $paths.Python)) {
        Write-Host 'Creating the gitignored audit venv (Demo/.build/audit-venv).'
        & $SystemPython -m venv $paths.Venv
        if ($LASTEXITCODE -ne 0) { throw 'python -m venv failed.' }
    }
    if (-not ((Test-Path $stamp) -and (Test-Path $paths.PipAudit))) {
        Write-Host 'Installing pip-audit from the hash-locked requirements (pip --require-hashes).'
        $pipArgs = @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--require-hashes', '-r', $lock)
        if ($Index) { $pipArgs += @('--index-url', $Index) }
        & $paths.Python @pipArgs
        if ($LASTEXITCODE -ne 0) { throw 'pip install of the audit tool failed (behind a blocked network pass -PipIndex with the documented mirror).' }
        Get-ChildItem -Path $paths.Venv -Filter '.lock-*' -File -ErrorAction SilentlyContinue | Remove-Item -Force
        Set-Content -Path $stamp -Value 'installed' -Encoding utf8
    }
    return $paths
}

if ($MyInvocation.InvocationName -ne '.') {
    $out = if ($OutDir) { $OutDir } else { Join-Path $script:DemoRoot '.build/audit' }
    $paths = if ($SkipPython) { Get-AuditVenvPath } else { Initialize-AuditVenv -SystemPython (Get-AuditPython) -Index $PipIndex }
    $toolArgs = Get-AuditToolArguments -Script (Join-Path $script:AuditRoot 'dependency_audit.py') -Out $out -PipAudit $paths.PipAudit -FailOn $FailOn -PipIndex $PipIndex -NpmRegistry $NpmRegistry `
        -SkipPython:$SkipPython -SkipNpm:$SkipNpm -NoOsvFallback:$NoOsvFallback
    $py = if (Test-Path $paths.Python) { $paths.Python } else { Get-AuditPython }
    & $py @toolArgs
    $code = $LASTEXITCODE
    Write-Host ("Report: {0}" -f (Join-Path $out 'audit-results.md'))
    exit $code
}
