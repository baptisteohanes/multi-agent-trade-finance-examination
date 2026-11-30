#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of Invoke-DependencyAudit.ps1. No network call, nothing is installed: the pure helpers and the static rules only.
    Run:  pwsh -NoProfile -File ./tests/Test-DependencyAudit.ps1
#>
Set-StrictMode -Version Latest
$auditRoot = Split-Path -Parent $PSScriptRoot
$demoRoot = (Resolve-Path (Join-Path $auditRoot '../..')).Path
. (Join-Path $auditRoot 'Invoke-DependencyAudit.ps1')
$pass = 0; $fail = 0
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }

$a = Get-AuditToolArguments -Script 'S.py' -Out 'O' -PipAudit 'pa'
Assert 'default arguments: no mirror, no skip, high threshold' (($a -join ' ') -eq '-B S.py --out O --pip-audit pa --fail-on high')
$b = Get-AuditToolArguments -Script 'S.py' -Out 'O' -PipAudit 'pa' -FailOn critical -PipIndex 'https://m/simple/' -NpmRegistry 'https://m/npm/' -SkipPython -SkipNpm -NoOsvFallback
Assert 'every switch reaches the tool' (($b -join ' ') -eq '-B S.py --out O --pip-audit pa --fail-on critical --pip-index https://m/simple/ --npm-registry https://m/npm/ --skip-python --skip-npm --no-osv-fallback')

$v = Get-AuditVenvPath -Root $demoRoot
Assert 'the tool venv is Demo/.build/audit-venv (git-ignored)' (($v.Venv -replace '\\', '/') -match '/Demo/\.build/audit-venv$' -and (Select-String -Path (Join-Path $demoRoot '.gitignore') -Pattern '^\.build/' -Quiet))
$lock = Get-Content (Join-Path $auditRoot 'requirements.lock') -Raw
Assert 'the pip-audit lock is sha256 only and pins pip-audit' (($lock -match '(?m)^pip-audit==') -and ($lock -notmatch '--hash=(?!sha256:)'))
$src = Get-Content (Join-Path $auditRoot 'Invoke-DependencyAudit.ps1') -Raw
Assert 'the tool is installed with --require-hashes and nothing else is installed' (($src -match "'--require-hashes'") -and ($src -notmatch '(?m)^\s*&\s+\S+\s+-m\s+pip\s+install\s+(?!\@)(?!.*--require-hashes)'))
$code = [regex]::Replace($src, '(?s)<#.*?#>', '') -replace '(?m)^\s*#.*$', ''
Assert 'no Azure, Entra, azd or Foundry call' ($code -notmatch '(?i)\baz\s|\bazd\b|Invoke-Az|Invoke-Arm|graph\.microsoft|management\.azure')
$py = Get-Content (Join-Path $auditRoot 'dependency_audit.py') -Raw
Assert 'pip-audit runs with --require-hashes, --no-deps and --disable-pip on the locked pins' (($py -match '"--require-hashes"') -and ($py -match '"--no-deps"') -and ($py -match '"--disable-pip"'))
Assert 'both npm audit runs are made (all dependencies and --omit=dev)' (($py -match '"omit-dev", \["--omit=dev"\]') -and ($py -match '\("all", \[\]\)'))
$locksSpecs = Get-Content (Join-Path $demoRoot 'src/common/tools/locks.py') -Raw
Assert 'locks.py lists the audit lock, so `locks.py check` and the audit itself cover it' ($locksSpecs -match '"\.\./scripts/audit", \["requirements\.txt"\], "requirements\.lock"')
$errs = $null; $tokens = $null; [void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $auditRoot 'Invoke-DependencyAudit.ps1'), [ref]$tokens, [ref]$errs)
Assert 'the script parses' ($errs.Count -eq 0)

Write-Host ("`n{0} passed, {1} failed" -f $pass, $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
exit $(if ($fail) { 1 } else { 0 })
