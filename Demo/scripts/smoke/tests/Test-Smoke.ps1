#requires -Version 7.0
<#
.SYNOPSIS
    Tests of the scenario-runner wrapper (no Azure, no network, no estate): argument construction, the password rules, the opt-in gate, culture independence, the DPAPI file round trip, the dry run.
.EXAMPLE
    pwsh -NoProfile -File Demo/scripts/smoke/tests/Test-Smoke.ps1
#>
[CmdletBinding()]
param([switch]$SkipPython)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $PSScriptRoot '../lib/SmokeCommon.ps1')
$wrapper = Join-Path $PSScriptRoot '../Run-Scenarios.ps1'

$script:Failed = 0
$script:Passed = 0
function Assert { param([string]$Name, [bool]$Condition, [string]$Detail = '')
    if ($Condition) { $script:Passed++; Write-Host "  ok   $Name" } else { $script:Failed++; Write-Host "  FAIL $Name $Detail" -ForegroundColor Red }
}

function Throws { param([scriptblock]$Block) try { & $Block | Out-Null; return $false } catch { return $true } }

Write-Host 'syntax'
foreach ($f in @($wrapper, (Join-Path $PSScriptRoot '../lib/SmokeCommon.ps1'), $PSCommandPath)) {
    $errs = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $f).Path, [ref]$null, [ref]$errs)
    Assert "parses: $(Split-Path $f -Leaf)" ($errs.Count -eq 0) ($errs | Out-String)
}

Write-Host 'argument construction'
$a = New-SmokeArguments -Command 'run' -Environment 'demo' -RunDate '2026-11-23' -Critical -Scenario @('HP-1', 'RJ-1') -ExtraRoles @('examiner:SecondApprover', 'sharia:Compliance.Officer') -Concurrency 2 -ResetFirst -IncludeEicar
$joined = $a -join ' '
Assert 'module call' ($a[0] -eq '-m' -and $a[1] -eq 'tfe2e' -and $a[2] -eq 'run')
Assert 'filters and flags present' ($joined -match '--critical' -and $joined -match '--scenario HP-1' -and $joined -match '--scenario RJ-1' -and $joined -match '--reset-first' -and $joined -match '--include-eicar')
Assert 'extra roles are one comma list' ($joined -match '--extra-roles examiner:SecondApprover,sharia:Compliance.Officer')
Assert 'signing defaults to recorded-interactive' ($joined -match '--signing recorded-interactive' -and $joined -notmatch 'credentials-stdin')
Assert 'no secret can be in the command line' (Test-SmokeArgumentsHaveNoSecret -Arguments $a)
Assert 'bad run date is refused' (Throws { New-SmokeArguments -Command 'run' -Environment 'demo' -RunDate '23/11/2026' })
Assert 'bad environment name is refused' (Throws { New-SmokeArguments -Command 'run' -Environment 'Demo; rm -rf' })
$d = New-SmokeArguments -Command 'dry-run' -Environment 'demo'
Assert 'dry run takes no signing options' (($d -join ' ') -notmatch '--signing')

Write-Host 'culture independence (fr-FR machine)'
$old = [System.Threading.Thread]::CurrentThread.CurrentCulture
[System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::GetCultureInfo('fr-FR')
try {
    $fr = New-SmokeArguments -Command 'run' -Environment 'demo' -RunDate '2026-11-23' -WaitScale 1.5 -Concurrency 2
    Assert 'decimal point stays a point' (($fr -join ' ') -match '--wait-scale 1\.5')
    Assert 'date is ISO regardless of culture' ((Get-SmokeInvariantDate -Date ([datetime]'2026-11-23')) -eq '2026-11-23')
} finally { [System.Threading.Thread]::CurrentThread.CurrentCulture = $old }

Write-Host 'wrapper plan (PlanOnly starts nothing)'
$plan = & $wrapper -EnvironmentName demo -RunDate 2026-11-23 -Mode Run -Critical -SeedFirst -PlanOnly 6>$null
Assert 'plan returned' ($plan.Plan -eq $true -and $plan.Command -eq 'run' -and $plan.SeedFirst -eq $true)
$sec = & $wrapper -EnvironmentName demo -Mode Security -RmRef PRS-20261123-AB12CD -PlanOnly 6>$null
Assert 'security plan carries the RM reference' (($sec.Arguments -join ' ') -match '--rm-ref PRS-20261123-AB12CD' -and $sec.Command -eq 'security')
$secRef = & $wrapper -EnvironmentName demo -Mode Security -RmRef PRS-20261123-AB12CD -Ref PRS-20261127-CD34EF -PlanOnly 6>$null
Assert 'security plan carries the T8 intake case (-Ref)' (($secRef.Arguments -join ' ') -match '--ref PRS-20261127-CD34EF' -and ($secRef.Arguments -join ' ') -match '--rm-ref PRS-20261123-AB12CD')
Assert 'no -Ref, no --ref argument' (($sec.Arguments -join ' ') -notmatch '--ref ')
$badRef = $false
try { & $wrapper -EnvironmentName demo -Mode Security -Ref 'x; rm -rf' -PlanOnly 6>$null | Out-Null } catch { $badRef = $true }
Assert 'a malformed -Ref is refused' $badRef

Write-Host 'password rules'
$threw = $false
try { & $wrapper -EnvironmentName demo -Mode Run -SigningMethod ropc-optin -PlanOnly 6>$null } catch { $threw = $_.Exception.Message -match 'opt-in' }
Assert 'the password flow needs -IHaveACaExclusion' $threw
$ok = & $wrapper -EnvironmentName demo -Mode Run -SigningMethod ropc-optin -IHaveACaExclusion -SmokeClientId 22222222-2222-2222-2222-222222222222 -PlanOnly 6>$null
Assert 'opt-in pipes credentials, never passes them' (($ok.Arguments -join ' ') -match '--credentials-stdin' -and (Test-SmokeArgumentsHaveNoSecret -Arguments $ok.Arguments))
$src = ((Get-Content (Join-Path $PSScriptRoot '../Run-Scenarios.ps1'), (Join-Path $PSScriptRoot '../lib/SmokeCommon.ps1') -Raw) -join "`n")
Assert 'no password is written to a file, variable or environment' ($src -notmatch 'Set-Content|Out-File|Add-Content|\$env:[A-Za-z_]*PASS|ConvertFrom-SecureString|Export-Clixml')

Write-Host 'DPAPI file round trip (a temporary file, a made-up password)'
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("tfsmoke-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $creds = foreach ($p in @('tradeops', 'examiner')) { [pscredential]::new("tf.$p@example.test", (ConvertTo-SecureString "Tmp-$p-9!x" -AsPlainText -Force)) }
    $file = Join-Path $tmp 'demo-users.clixml'
    $creds | Export-Clixml -Path $file
    Assert 'file holds no plaintext password' ((Get-Content $file -Raw) -notmatch 'Tmp-tradeops-9')
    $json = Read-PersonaCredentialsJson -Environment demo -Personas @('tradeops', 'examiner') -DpapiPath $file
    $map = $json | ConvertFrom-Json
    Assert 'passwords are mapped to personas by UPN' ($map.tradeops -eq 'Tmp-tradeops-9!x' -and $map.examiner -eq 'Tmp-examiner-9!x')
    $json = $null
} finally { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }

Write-Host 'auto sign-in: arguments, plan, the DPAPI reading and the expiry check (temporary files, made-up passes)'
$auto = New-SmokeArguments -Command 'run' -Environment 'demo' -RunDate '2026-11-23' -Scenario @('HP-1') -AutoSignIn -PreSignIn
Assert 'the flags are passed, and only the flags (no pass, no file name)' ((($auto -join ' ') -match '--auto-sign-in') -and (($auto -join ' ') -match '--pre-sign-in') -and (Test-SmokeArgumentsHaveNoSecret -Arguments $auto))
Assert 'without the switches the runner is called as before' ((($a -join ' ') -notmatch 'auto-sign-in') -and (($a -join ' ') -notmatch 'pre-sign-in'))
$act = New-SmokeArguments -Command 'actors' -Environment 'demo' -Scenario @('HP-1') -Everyone
Assert 'the actors command asks for the personas of the selection (and everyone for the security suite)' ((($act -join ' ') -match '-m tfe2e actors --env demo') -and (($act -join ' ') -match '--scenario HP-1') -and (($act -join ' ') -match '--everyone'))
$planA = & $wrapper -EnvironmentName demo -RunDate 2026-11-23 -Mode Run -Scenario HP-1 -AutoSignIn -PreSignIn -PlanOnly 6>$null
Assert 'plan: auto sign-in and pre-sign-in are reported, the arguments carry the flags' (($planA.AutoSignIn -eq $true) -and ($planA.PreSignIn -eq $true) -and (($planA.Arguments -join ' ') -match '--auto-sign-in --pre-sign-in'))
$threwA = $false
try { & $wrapper -EnvironmentName demo -Mode Run -SigningMethod ropc-optin -IHaveACaExclusion -AutoSignIn -PlanOnly 6>$null } catch { $threwA = $_.Exception.Message -match 'cannot be combined' }
Assert '-AutoSignIn cannot be combined with the password flow' $threwA

Write-Host 'sign-in check (-SignInCheck): arguments and plan (nothing is started)'
$chk = New-SmokeArguments -Command 'signin-check' -Environment 'demo' -Critical -AutoSignIn -Personas @('RM', 'sharia') -NoStepUp
Assert 'signin-check carries the sign-in flags, the persona list (lower-cased) and --no-step-up, and no secret' ((($chk -join ' ') -match '-m tfe2e signin-check --env demo --critical') -and (($chk -join ' ') -match '--auto-sign-in') -and (($chk -join ' ') -match '--personas rm,sharia') -and (($chk -join ' ') -match '--no-step-up') -and (Test-SmokeArgumentsHaveNoSecret -Arguments $chk))
Assert 'an unknown persona is refused before anything starts' (Throws { New-SmokeArguments -Command 'signin-check' -Environment 'demo' -Personas @('nobody') })
Assert 'the persona list is not passed to other commands' (((New-SmokeArguments -Command 'run' -Environment 'demo' -RunDate '2026-11-23' -Personas @('rm')) -join ' ') -notmatch '--personas')
$planC = & $wrapper -EnvironmentName demo -Mode Run -Critical -AutoSignIn -PreSignIn -SignInCheck -PlanOnly 6>$null
Assert 'plan: -SignInCheck replaces the mode by the signin-check command and needs no run date' (($planC.SignInCheck -eq $true) -and ($planC.Command -eq 'signin-check') -and (($planC.Arguments -join ' ') -notmatch '--run-date') -and (($planC.Arguments -join ' ') -match '--auto-sign-in'))
$planD = & $wrapper -EnvironmentName demo -SignInCheck -Personas rm, sharia, payments -NoStepUp -SeedFirst -PlanOnly 6>$null
Assert 'plan: -Personas and -NoStepUp are passed to the check' ((($planD.Arguments -join ' ') -match '--personas rm,sharia,payments') -and (($planD.Arguments -join ' ') -match '--no-step-up') -and ($planD.Command -eq 'signin-check'))
$threwC = $false
try { & $wrapper -EnvironmentName demo -SignInCheck -SigningMethod ropc-optin -IHaveACaExclusion -AutoSignIn -PlanOnly 6>$null } catch { $threwC = $_.Exception.Message -match 'cannot be combined' }
Assert '-SignInCheck -AutoSignIn cannot be combined with the password flow either' $threwC
Assert 'every persona of the wrapper is a persona of the runner (the wrapper list is the 11 of tfe2e.personas)' ((($script:PersonaShorts | Sort-Object) -join ',') -eq 'approver2,auditor,compliance,examiner,examlead,headops,modelowner,payments,rm,sharia,tradeops')
$allCreds = foreach ($p in $script:PersonaShorts) {
    [pscredential]::new("tap:tf.$p@example.test", (ConvertTo-SecureString "TapAll-$p-1" -AsPlainText -Force))
    [pscredential]::new("tapexp:tf.$p@example.test", (ConvertTo-SecureString '2026-12-25T12:00:00Z' -AsPlainText -Force))
}
$allMap = ConvertTo-PersonaTapMap -Credentials @($allCreds)
$allProb = Get-PersonaTapProblems -TapMap $allMap -Personas $script:PersonaShorts -Now ([DateTimeOffset]::Parse('2026-11-25T12:00:00Z', [System.Globalization.CultureInfo]::InvariantCulture))
Assert 'the pass table maps and checks all 11 personas the same way (no persona is special-cased)' (($allMap.Count -eq 11) -and (($allProb.Values | ForEach-Object { @($_).Count } | Measure-Object -Sum).Sum -eq 0) -and ($allMap['headops'].tap -eq 'TapAll-headops-1') -and ($allMap['approver2'].tap -eq 'TapAll-approver2-1'))

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("tfsmoke-tap-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $now = [DateTimeOffset]::Parse('2026-11-25T12:00:00Z', [System.Globalization.CultureInfo]::InvariantCulture)
    $dom = 'example.test'
    function New-TapCred([string]$Kind, [string]$Short, [string]$Value) { [pscredential]::new("${Kind}:tf.$Short@$dom", (ConvertTo-SecureString $Value -AsPlainText -Force)) }
    $file = Join-Path $tmp 'demo-users.clixml'
    $creds = @(
        (New-TapCred 'tap' 'tradeops' 'TapMarkerTradeops1'), (New-TapCred 'tapexp' 'tradeops' '2026-12-25T12:00:00Z'),
        (New-TapCred 'tap' 'examiner' 'TapMarkerExaminer2'), (New-TapCred 'tapexp' 'examiner' '2026-11-25T11:59:00Z'),     # expired a minute ago
        (New-TapCred 'tap' 'sharia' 'TapMarkerSharia3'), (New-TapCred 'tapexp' 'sharia' '2026-11-25T12:10:00Z'),            # expires in 10 minutes: inside the 20-minute margin
        (New-TapCred 'tap' 'auditor' 'TapMarkerAuditor4'),                                                                   # no recorded expiry
        (New-TapCred 'tap' 'rm' 'System.Collections.Hashtable'), (New-TapCred 'tapexp' 'rm' '2026-12-25T12:00:00Z'),        # what the pre-255 New-EntraUsers.ps1 stored
        [pscredential]::new("tf.headops@$dom", (ConvertTo-SecureString 'Aa1!PasswordOnlyMarker' -AsPlainText -Force))      # a password entry is never read as a pass
    )
    $creds | Export-Clixml -Path $file
    Assert 'the file holds no plaintext pass' ((Get-Content $file -Raw) -notmatch 'TapMarker')
    $map = ConvertTo-PersonaTapMap -Credentials @(Import-Clixml -Path $file)
    Assert 'passes and expiries are mapped to personas; a password entry is not a pass' (($map.tradeops.tap -eq 'TapMarkerTradeops1') -and ($map.tradeops.expiresUtc -eq '2026-12-25T12:00:00Z') -and (-not $map.ContainsKey('headops')))
    $prob = Get-PersonaTapProblems -TapMap $map -Personas @('tradeops', 'examiner', 'sharia', 'auditor', 'rm', 'headops', 'payments') -Now $now
    Assert 'problems: missing' (($prob.Missing -join ',') -eq 'headops,payments')
    Assert 'problems: expired, with the time' (($prob.Expired.Count -eq 1) -and ($prob.Expired[0] -match '^examiner \(expired 2026-11-25 11:59 UTC\)$'))
    Assert 'problems: expiring inside the 20-minute margin' (($prob.Expiring.Count -eq 1) -and ($prob.Expiring[0] -match '^sharia \(expires 2026-11-25 12:10 UTC\)$'))
    Assert 'problems: no recorded expiry, and the pass an older version stored wrongly' (($prob.NoExpiry -join ',') -eq 'auditor' -and ($prob.Invalid -join ',') -eq 'rm')
    $okJson = Read-PersonaTapJson -Environment demo -Personas @('tradeops') -DpapiPath $file -Now $now
    $okMap = $okJson | ConvertFrom-Json
    Assert 'the JSON for the pipe holds exactly the requested personas, with pass and expiry (as text: no date conversion)' ((@($okMap.PSObject.Properties.Name) -join ',') -eq 'tradeops' -and ($okMap.tradeops.tap -eq 'TapMarkerTradeops1') -and ($okJson -match '"expiresUtc":"2026-12-25T12:00:00Z"'))
    $okJson = $null
    $msg = ''
    try { $null = Read-PersonaTapJson -Environment demo -Personas @('tradeops', 'examiner', 'sharia', 'auditor', 'rm', 'headops') -DpapiPath $file -Now $now } catch { $msg = $_.Exception.Message }
    Assert 'one message names every persona that cannot sign in unattended, with the reason' (($msg -match 'no Temporary Access Pass for: headops') -and ($msg -match 'expired: examiner \(expired') -and ($msg -match 'expiring within 20 minutes: sharia') -and ($msg -match 'no recorded expiry for: auditor') -and ($msg -match 'stored wrongly.*: rm'))
    Assert 'the message says how to re-issue, and never contains a pass' (($msg -match '-IssueTap -IncludeSmokeClient') -and ($msg -notmatch 'TapMarker'))
    $none = ''
    try { $null = Read-PersonaTapJson -Environment demo -Personas @('tradeops') -DpapiPath (Join-Path $tmp 'absent.clixml') -Now $now } catch { $none = $_.Exception.Message }
    Assert 'a missing DPAPI file is refused with the re-issue command' (($none -match 'not found') -and ($none -match '-IssueTap -IncludeSmokeClient'))
    $future = $now.AddDays(40)
    Assert 'a persona set that is all in order passes once the time is inside every pass lifetime' (-not (Throws { $null = Read-PersonaTapJson -Environment demo -Personas @('tradeops') -DpapiPath $file -Now $now }))
    Assert 'the same pass is refused once its expiry has passed' (Throws { $null = Read-PersonaTapJson -Environment demo -Personas @('tradeops') -DpapiPath $file -Now $future })
} finally { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
$srcAll = ((Get-Content (Join-Path $PSScriptRoot '../Run-Scenarios.ps1'), (Join-Path $PSScriptRoot '../lib/SmokeCommon.ps1') -Raw) -join "`n")
Assert 'no pass is written to a file, variable of the environment or log by the wrapper' (($srcAll -notmatch 'Set-Content|Out-File|Add-Content|Start-Transcript|\$env:[A-Za-z_]*TAP') -and ($srcAll -notmatch 'Write-(Host|Output|Verbose|Warning)[^\r\n]*\$(tapJson|map\.|okJson)'))

if (-not $SkipPython) {
    Write-Host 'python dry run (no estate)'
    $py = $null
    try { $py = Get-SmokePython } catch { Write-Host "  skip (e2e environment missing: $($_.Exception.Message))" }
    if ($py) {
        Push-Location (Join-Path $PSScriptRoot '../../../tests/e2e')
        try {
            $out = & $py -m tfe2e dry-run 2>&1 | Out-String
            Assert 'dry run reports 52 scenarios and 23 critical' ($out -match '52 scenario\(s\), 23 critical' -and $out -match 'dry run: OK')
            $actors = (& $py @act | Out-String).Trim()
            Assert 'the actors command lists all 11 personas for the security suite' (($actors -split ',').Count -eq 11)
            $hp1Args = New-SmokeArguments -Command 'actors' -Environment 'demo' -Scenario @('HP-1')
            $hp1 = (& $py @hp1Args | Out-String).Trim()
            Assert 'the actors command lists the personas of HP-1 (baseline included)' ((($hp1 -split ',') -contains 'tradeops') -and (($hp1 -split ',') -contains 'auditor') -and (($hp1 -split ',').Count -lt 11))
        } finally { Pop-Location }
    }
}

Write-Host ''
Write-Host "passed: $script:Passed, failed: $script:Failed"
if ($script:Failed -gt 0) { exit 1 }
