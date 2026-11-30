#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the walking-skeleton harness. No Azure, Entra, Foundry, SQL or network call is made: every az, azd, REST and Log Analytics helper is mocked.
.DESCRIPTION
    Covers: result records and the Gate GS summary rules (PASS only when all eleven pass), approvals, culture safety (run under fr-FR), tool version rules, quota rows, resource-type extraction,
    what-if path flattening and the known-noise classification (never-noise paths, creates), guardrail evaluation, zip entry proof, azd environment values, the skeleton client job body and its start
    request (command override, environment repeated, no secret in the plan), the HP-1 pass rules, refusal evidence from gateway rows, cold-start metrics, role-listing rules, provision and teardown
    sub-checks, and static rules (no ROPC, no `az functionapp deploy`, no Key Vault secret read, no token written to disk, every GS check has a writer, DESIGN-NOTES.md, no edit of the probes).
    Run:  pwsh -NoProfile -File Demo/scripts/skeleton/tests/Test-Skeleton.ps1
#>
Set-StrictMode -Version Latest
$skelRoot = Split-Path -Parent $PSScriptRoot
$demoRoot = (Resolve-Path (Join-Path $skelRoot '../..')).Path
. (Join-Path $skelRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
foreach ($f in 'SkeletonCommon', 'SkeletonPreflight', 'SkeletonProvision', 'SkeletonClient', 'SkeletonChecks', 'SkeletonTeardown', 'SkeletonLanes', 'SkeletonReuse') { . (Join-Path $skelRoot "lib/$f.ps1") }
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-skel-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
Set-SkelOutRoot -Path (Join-Path $tmp 'out')
[System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::GetCultureInfo('fr-FR')   # D15: the operator machine
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }
function J($o) { return ($o | ConvertTo-Json -Depth 12 | ConvertFrom-Json -AsHashtable -Depth 12) }

# ======================================================================================================================
# static: parse, files, rules
# ======================================================================================================================
$files = @(Get-ChildItem $skelRoot -Recurse -File -Include *.ps1 | Where-Object { $_.FullName -notmatch '\\out\\' })
$bad = foreach ($f in $files) { $e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$null, [ref]$e); if ($e) { "$($f.Name): $($e[0].Message)" } }
Assert 'every PowerShell file of the harness parses' (-not $bad) ($bad -join '; ')
$all = ($files | Where-Object { $_.Name -ne 'Test-Skeleton.ps1' } | ForEach-Object { Get-Content $_.FullName -Raw }) -join "`n"
$py = (Get-ChildItem (Join-Path $skelRoot 'tools') -Filter *.py | ForEach-Object { Get-Content $_.FullName -Raw }) -join "`n"
Assert 'no password flow anywhere (signing method recorded-interactive): no ROPC grant, no username and password pair' (($all + $py) -notmatch '(?i)grant_type\s*=\s*password|--username|-Username|ConvertTo-SecureString|get_token_by_username_password|UsernamePasswordCredential')
Assert 'never az functionapp deploy (G0 D24): only config-zip' (($all -notmatch "'functionapp',\s*'deploy'") -and ($all -notmatch 'az functionapp deploy\s+--') -and ($all -match 'Publish-WorkflowPackage'))
Assert 'no Key Vault secret is read or written (the operator cannot, and no secret is needed)' (($all + $py) -notmatch "(?i)keyvault\s+secret|'keyvault',\s*'secret'|/secrets/|SecretClient")
Assert 'no az rest (G0 D6): REST goes through the token wrappers' ($all -notmatch "(?m)^\s*(&\s*)?az\s+rest\b|'rest',\s*'--")
Assert 'no token or password is written to disk by the harness: writers are Write-SkelJson (redacting), Add-SkelApproval and the redacting log appender' (($all -notmatch 'Export-Clixml|Set-Content|Out-File|Add-Content') -and ($all -match 'Hide-Secrets \(\$Object'))
Assert 'the Python client writes no file and prints only through the redacting emit' (($py -notmatch '(?<![a-z])open\(') -and ((Get-Content (Join-Path $skelRoot 'tools/skeleton_client.py') -Raw) -match 'def emit'))
Assert 'the probes are not edited: nothing in the harness writes under scripts/probes' ($all -notmatch '(?i)probes[\\/][^''"\r\n]*(Set-|Out-|WriteAll|Remove-Item|Copy-Item)')
Assert 'DESIGN-NOTES.md names the probe sources the harness copies' ((Test-Path (Join-Path $skelRoot 'DESIGN-NOTES.md')) -and ((Get-Content (Join-Path $skelRoot 'DESIGN-NOTES.md') -Raw) -match 'foundry_setup\.py') -and ((Get-Content (Join-Path $skelRoot 'DESIGN-NOTES.md') -Raw) -match 'Probe-PR04-McpChain\.ps1') -and ((Get-Content (Join-Path $skelRoot 'DESIGN-NOTES.md') -Raw) -match 'make_fixture\.py'))
Assert 'the output folder is gitignored' ((Get-Content (Join-Path $skelRoot '.gitignore') -Raw) -match '(?m)^out/')
foreach ($n in 1..11) {
    $id = 'GS-{0:00}' -f $n
    Assert "$id has a writer" ($all -match "Write-CheckResult -Id '$id'")
}
$run = Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw
Assert 'every phase of the runner is documented and every gate (A to F) asks for the operator' (($run -match 'GATE A') -and ($run -match 'GATE B') -and ($run -match 'GATE C') -and ($run -match 'GATE D') -and ($run -match 'GATE E') -and ($run -match 'GATE F') -and ([regex]::Matches($run, 'Confirm-Gate -Action').Count -ge 7))
Assert 'the runner reads no secret and takes no password parameter' ($run -notmatch '(?i)\[string\]\$(Password|Secret|Token)|SecureString')
Assert 'azd deploy is limited to the three skeleton-slice services' ($all -match "SkeletonServices = @\('workflow', 'docs-service', 'mcp-adapters'\)")

# ======================================================================================================================
# common: results, summary, approvals, culture
# ======================================================================================================================
Assert 'Format-Inv never uses the fr-FR decimal comma' ((Format-Inv 1.5 '0.0') -eq '1.5' -and (Format-Inv 0.5 '0.0') -eq '0.5')
Assert 'time stamps are invariant ISO 8601 with Z' ((Get-SkelStamp) -match '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$')
Assert 'ConvertTo-SkelStamp of a [datetime] from ConvertFrom-Json (local kind) is UTC' ((ConvertTo-SkelStamp (ConvertTo-DateTimeOffset ('{"t":"2026-11-21T10:00:00.250Z"}' | ConvertFrom-Json).t)) -eq '2026-11-21T10:00:00.250Z')
Assert 'version rules: azd >= 1.12, pwsh >= 7.5, python 3.14 >= 3.12, 1.9 < 1.12' ((Compare-SkelVersion '1.23.0' '1.12.0') -and (Compare-SkelVersion '7.7.0' '7.5.0') -and (Compare-SkelVersion 'Python 3.14.10' '3.12.0') -and -not (Compare-SkelVersion '1.9.9' '1.12.0') -and -not (Compare-SkelVersion 'x' '1.0'))
$r = New-SkelRun -Environment 'tskel' -ApprovalRef 'deployer-1'
Assert 'run record carries signingMethod recorded-interactive and no gate is signed' (($r.signingMethod -eq 'recorded-interactive') -and ($r.gateSigningInSkeleton -match 'no gate is signed'))
Assert 'the run record is reused for the same environment' ((New-SkelRun -Environment 'tskel').runId -eq $r.runId)
Assert 'Resolve-CheckStatus: fail beats blocked beats pass; info is not counted; nothing counted is blocked' (((Resolve-CheckStatus @(@{ status = 'pass' }, @{ status = 'blocked' }, @{ status = 'fail' })) -eq 'fail') -and ((Resolve-CheckStatus @(@{ status = 'pass' }, @{ status = 'blocked' })) -eq 'blocked') -and ((Resolve-CheckStatus @(@{ status = 'pass' }, @{ status = 'info' })) -eq 'pass') -and ((Resolve-CheckStatus @(@{ status = 'info' })) -eq 'blocked'))
$rec = Write-CheckResult -Id 'GS-04' -SubChecks @((New-SubCheck -Name 'a' -Status 'pass' -Detail 'Bearer abcdefghijklmnop12345 eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl')) -Owner 'developer' 6>$null
$text = Get-Content (Join-Path $tmp 'out/results/GS-04.json') -Raw
Assert 'a result record is written, secrets are redacted before the file is written' (($rec.status -eq 'pass') -and ($text -notmatch 'eyJhbGci') -and ($text -notmatch 'abcdefghijklmnop12345'))
$null = Write-CheckResult -Id 'GS-04' -SubChecks @((New-SubCheck -Name 'a' -Status 'fail')) -Owner 'developer' 6>$null
Assert 'a re-run keeps the previous record (a retry never hides an earlier result)' ((Read-SkelJson (Join-Path $tmp 'out/results/GS-04.previous.json')).status -eq 'pass')
$s = Get-GateSummary
Assert 'summary: FAIL while checks are missing or failing, with not-run named' (($s.verdict -eq 'FAIL') -and ($s.passed -eq 0) -and (@($s.checks | Where-Object { $_.status -eq 'not-run' }).Count -eq 10))
foreach ($n in 1..11) { $id = 'GS-{0:00}' -f $n; $null = Write-CheckResult -Id $id -SubChecks @((New-SubCheck -Name 'x' -Status 'pass')) 6>$null }
$s = Get-GateSummary
Assert 'summary: PASS only when all eleven checks pass' (($s.verdict -eq 'PASS') -and ($s.passed -eq 11) -and ($s.signingMethod -eq 'recorded-interactive'))
$null = Write-CheckResult -Id 'GS-09' -SubChecks @((New-SubCheck -Name 'x' -Status 'blocked')) 6>$null
Assert 'one blocked check keeps the gate at FAIL' ((Get-GateSummary).verdict -eq 'FAIL')
$null = Write-GateSummary 6>$null
Assert 'the summary files are written' ((Test-Path (Join-Path $tmp 'out/gate-gs-summary.json')) -and ((Get-Content (Join-Path $tmp 'out/gate-gs-summary.md') -Raw) -match 'Gate GS summary: FAIL'))
Assert 'Confirm-SkelAction: -AssumeApproved needs an approval reference' ((Throws { Confirm-SkelAction -Action 'x' -AssumeApproved 6>$null }) -match 'ApprovalRef')
$null = Confirm-SkelAction -Action 'azd provision' -ApprovalRef 'deployer-1' -AssumeApproved 6>$null
Assert 'the approval is recorded with its reference' ((Get-Content (Join-Path $tmp 'out/approvals.jsonl') -Raw) -match 'deployer-1')
Assert 'Confirm-SkelAction refuses a non-interactive host without a recorded approval (static rule)' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonCommon.ps1') -Raw) -match 'IsInputRedirected')

# ======================================================================================================================
# preflight
# ======================================================================================================================
$okProbe = { param($n) switch ($n) { 'azd' { @{ ExitCode = 0; Text = 'azd version 1.23.2 (commit abc)' } } 'az' { @{ ExitCode = 0; Text = '2.93.0' } } 'pwsh' { @{ ExitCode = 0; Text = '7.7.0' } } 'python' { @{ ExitCode = 0; Text = '3.14.10' } } 'uv' { @{ ExitCode = 127; Text = '' } } 'bicep' { @{ ExitCode = 0; Text = 'Bicep CLI version 0.40.2' } } } }
$rows = @(Get-SkelToolRows -Probe $okProbe)
Assert 'tool rows: six tools, all but a missing uv are ok' (($rows.Count -eq 6) -and (@($rows | Where-Object { -not $_.ok }).tool -join ',') -eq 'uv')
$old = { param($n) if ($n -eq 'azd') { @{ ExitCode = 0; Text = 'azd version 1.9.0' } } else { & $okProbe $n } }
Assert 'azd below 1.12 fails' ((@(Get-SkelToolRows -Probe $old) | Where-Object { $_.tool -eq 'azd' }).ok -eq $false)
$usage = @(@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-5.1' }; limit = 1000; currentValue = 100 }, @{ name = @{ value = 'OpenAI.GlobalStandard.gpt-4o' }; limit = 10; currentValue = 0 }) | ForEach-Object { [pscustomobject]$_ }
$q = Test-SkelQuotaRows -Usage $usage
Assert 'quota: 900 remaining (limit 1000, 100 used) covers 500 general + 250 exam = 750K (default need)' (($q.ok) -and ($q.remaining -eq 900) -and ($q.needed -eq 750) -and $q.found)
Assert 'quota: exactly 750 remaining covers it; 700 remaining does not; a missing entry does not' ((Test-SkelQuotaRows -Usage @([pscustomobject]@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-5.1' }; limit = 850; currentValue = 100 })).ok -and (-not (Test-SkelQuotaRows -Usage @([pscustomobject]@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-5.1' }; limit = 850; currentValue = 150 })).ok) -and (-not (Test-SkelQuotaRows -Usage @()).found))
$savedCap = @{ G = $env:MODEL_CAPACITY_GENERAL; E = $env:MODEL_CAPACITY_EXAM }
try {
    $env:MODEL_CAPACITY_GENERAL = $null; $env:MODEL_CAPACITY_EXAM = $null
    $capDef = Get-SkelModelCapacity
    $env:MODEL_CAPACITY_GENERAL = '250'
    $capLow = Get-SkelModelCapacity
    $lowUsage = @([pscustomobject]@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-5.1' }; limit = 600; currentValue = 100 })
    Assert 'model capacity: default 500 general + 250 exam = 750; the documented fallback MODEL_CAPACITY_GENERAL=250 gives 250 + 250 = 500' (($capDef.General -eq 500) -and ($capDef.Exam -eq 250) -and ($capDef.Total -eq 750) -and ($capLow.General -eq 250) -and ($capLow.Exam -eq 250) -and ($capLow.Total -eq 500))
    Assert 'quota headroom follows the configured value: 500 remaining fails the default need of 750 but covers the fallback need of 500' ((-not (Test-SkelQuotaRows -Usage $lowUsage -Needed $capDef.Total).ok) -and (Test-SkelQuotaRows -Usage $lowUsage -Needed $capLow.Total).ok)
    $vLow = Get-SkelEnvValues -NotifyEmail $env:NOTIFY_EMAIL
    Assert 'an operator override is written to the azd environment (general 250, exam 250) instead of the default' (($vLow.MODEL_CAPACITY_GENERAL -eq '250') -and ($vLow.MODEL_CAPACITY_EXAM -eq '250'))
    Assert 'the guardrail row expects gpt-51-general at the configured general capacity and every other deployment at the exam capacity' (((Get-SkelGuardrailExpect -Row @{ expect = 250; modelCapacity = $true } -ResourceId '/x/deployments/gpt-51-general') -eq 250) -and ((Get-SkelGuardrailExpect -Row @{ expect = 250; modelCapacity = $true } -ResourceId '/x/deployments/gpt-51-exam') -eq 250))
    $env:MODEL_CAPACITY_GENERAL = $null
    Assert 'the guardrail row expects 500 of gpt-51-general and 250 of gpt-51-exam by default' (((Get-SkelGuardrailExpect -Row @{ expect = 250; modelCapacity = $true } -ResourceId '/x/deployments/gpt-51-general') -eq 500) -and ((Get-SkelGuardrailExpect -Row @{ expect = 250; modelCapacity = $true } -ResourceId '/x/deployments/gpt-51-exam') -eq 250))
    $env:MODEL_CAPACITY_GENERAL = 'lots'
    Assert 'an invalid override is refused, never silently replaced by the default' ((Throws { Get-SkelModelCapacity }) -match 'not an integer from 1 to 1000')
    $env:MODEL_CAPACITY_GENERAL = '1001'
    Assert 'an override above the Bicep maximum (1000) is refused' ((Throws { Get-SkelModelCapacity }) -match 'not an integer from 1 to 1000')
}
finally { $env:MODEL_CAPACITY_GENERAL = $savedCap.G; $env:MODEL_CAPACITY_EXAM = $savedCap.E }
# DEV-094 mechanism with the GPT-5.1 values restored by DEV-095 (project decision 2026-11-28); one quota family, the demo environment's 750 + 250 needs the whole limit
$savedCap = @{ G = $env:MODEL_CAPACITY_GENERAL; E = $env:MODEL_CAPACITY_EXAM }
try {
    $env:MODEL_CAPACITY_GENERAL = $null; $env:MODEL_CAPACITY_EXAM = $null
    $gen = Get-SkelModelDeployment -Role General; $exm = Get-SkelModelDeployment -Role Exam
    Assert 'DEV-095: the harness expects gpt-51-general / gpt-51-exam, model gpt-5.1 2025-11-13, policies rai-tf-strict / rai-tf-strict-outbound, and the preflight quota family is gpt-5.1' (($gen.Deployment -eq 'gpt-51-general') -and ($exm.Deployment -eq 'gpt-51-exam') -and ($gen.Model -eq 'gpt-5.1') -and ($exm.Model -eq 'gpt-5.1') -and ($gen.Version -eq '2025-11-13') -and ($exm.Version -eq '2025-11-13') -and ($gen.RaiPolicy -eq 'rai-tf-strict') -and ($exm.RaiPolicy -eq 'rai-tf-strict-outbound') -and ($script:QuotaModel -eq 'gpt-5.1'))
    $needDef = Get-SkelQuotaNeeds -Capacity (Get-SkelModelCapacity)
    $env:MODEL_CAPACITY_GENERAL = '750'
    $needDemo = Get-SkelQuotaNeeds -Capacity (Get-SkelModelCapacity)
    $free = @([pscustomobject]@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-5.1' }; limit = 1000; currentValue = 0 })
    $evalLeft = @([pscustomobject]@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-5.1' }; limit = 1000; currentValue = 500 })
    Assert 'DEV-094: one quota family; default need 750, the demo environment (MODEL_CAPACITY_GENERAL=750) needs 1000: it fits a free limit of 1000 and fails while another deployment of the family holds 500' (($needDef.Count -eq 1) -and ($needDef['gpt-5.1'] -eq 750) -and ($needDemo['gpt-5.1'] -eq 1000) -and (Test-SkelQuotaRows -Usage $free -Model 'gpt-5.1' -Needed $needDemo['gpt-5.1']).ok -and -not (Test-SkelQuotaRows -Usage $evalLeft -Model 'gpt-5.1' -Needed $needDemo['gpt-5.1']).ok)
    Assert 'DEV-095: the GPT-6-sol quota family of the rolled-back trial does not count for the estate' (-not (Test-SkelQuotaRows -Usage @([pscustomobject]@{ name = @{ value = 'OpenAI.GlobalStandard.gpt-6-sol' }; limit = 1000; currentValue = 0 })).found)
    $env:MODEL_CAPACITY_GENERAL = $null
    $savedSpec = $script:SkelModelDeployments['Exam']
    try {
        $script:SkelModelDeployments['Exam'] = [pscustomobject]@{ Role = 'exam'; Deployment = 'other-exam'; Model = 'other-model'; Version = '1'; RaiPolicy = 'rai-tf-strict-outbound'; CapacityKey = 'MODEL_CAPACITY_EXAM' }
        $needMix = Get-SkelQuotaNeeds -Capacity (Get-SkelModelCapacity)
        Assert 'DEV-094: two different models are two quota families, each with its own need (500 and 250)' (($needMix.Count -eq 2) -and ($needMix['gpt-5.1'] -eq 500) -and ($needMix['other-model'] -eq 250))
    }
    finally { $script:SkelModelDeployments['Exam'] = $savedSpec }
}
finally { $env:MODEL_CAPACITY_GENERAL = $savedCap.G; $env:MODEL_CAPACITY_EXAM = $savedCap.E }

# ======================================================================================================================
# provision: env values, what-if, noise, guardrails, zip
# ======================================================================================================================
$v = Get-SkelEnvValues -NotifyEmail $env:NOTIFY_EMAIL
Assert 'azd values: extraction only, persona users off, demoWarm false, 500K general + 250K exam models (an old 50 or 250 is overwritten), notify address' (($v.DEMO_AGENTS -eq 'extraction') -and ($v.DEMO_CREATE_USERS -eq 'false') -and ($v.DEMO_WARM -eq 'false') -and ($v.MODEL_CAPACITY_GENERAL -eq '500') -and ($v.MODEL_CAPACITY_EXAM -eq '250') -and ($v.NOTIFY_EMAIL -match '^admin@'))
Assert 'Initialize-SkelEnv refuses a bad name and a bad address' (((Throws { Initialize-SkelEnv -Environment 'Bad Name' -NotifyEmail 'a@b.co' }) -match 'Invalid environment') -and ((Throws { Initialize-SkelEnv -Environment 'skel' -NotifyEmail 'nope' }) -match 'not an e-mail'))
Assert 'resource type from ids, nested and extension resources' (((Get-ResourceTypeFromId '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim/apis/mcp-x/policies/policy') -eq 'microsoft.apimanagement/service/apis/policies') -and ((Get-ResourceTypeFromId '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/s1/providers/Microsoft.Insights/diagnosticSettings/d') -eq 'microsoft.insights/diagnosticsettings') -and ((Get-ResourceTypeFromId '/subscriptions/s/providers/Microsoft.Consumption/budgets/b') -eq 'microsoft.consumption/budgets'))
function Node($path, $children = $null) { return [pscustomobject]@{ path = $path; children = $children } }
$probes = Node 'probes'
$n0 = Node '0' @($probes)
$containers = Node 'containers' @($n0)
$template = Node 'template' @($containers)
$propsNode = Node 'properties' @($template)
$delta = @($propsNode, (Node 'tags.x'))
$paths = @(Get-WhatIfDeltaPaths -Delta $delta)
Assert 'delta paths are flattened to leaves with array indexes' (($paths -contains 'properties.template.containers[0].probes') -and ($paths -contains 'tags.x'))
$rule = Get-WhatIfNoiseRules
Assert 'the rule table covers every row ID of the known-noise list (N01 to N18, A01 to A08 without A04 and A09)' (@($rule | ForEach-Object { $_.id } | Sort-Object -Unique).Count -ge 24)
$kn = Get-Content (Join-Path $demoRoot 'infra/what-if-known-noise.md') -Raw
Assert 'every rule ID exists in infra/what-if-known-noise.md' (@($rule | Where-Object { $kn -notmatch "\| $($_.id) \|" }).Count -eq 0)
$rows2 = @(
    [ordered]@{ resourceId = '/subscriptions/s/providers/Microsoft.Consumption/budgets/budget-cs22demo-skel'; type = 'microsoft.consumption/budgets'; changeType = 'Modify'; paths = @('properties.timePeriod.startDate') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-x'; type = 'microsoft.app/containerapps'; changeType = 'Modify'; paths = @('properties.template.revisionSuffix', 'properties.latestRevisionName', 'tags.setByPolicy') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim/apis/mcp-x/policies/policy'; type = 'microsoft.apimanagement/service/apis/policies'; changeType = 'Modify'; paths = @('properties.value') }
)
$c = Get-WhatIfClassification -Rows $rows2
Assert 'known noise is classified as noise with the rule IDs seen' (($c.unexplained.Count -eq 0) -and ($c.noise.Count -eq 3) -and ($c.observedRules -contains 'N01') -and ($c.observedRules -contains 'N04') -and ($c.observedRules -contains 'N02') -and ($c.observedRules -contains 'A06') -and ($c.notSeenRules.Count -gt 10))
$bad = @(
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/s/databases/d'; type = 'microsoft.sql/servers/databases'; changeType = 'Modify'; paths = @('properties.minCapacity') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-x'; type = 'microsoft.app/containerapps'; changeType = 'Modify'; paths = @('properties.template.containers[0].image') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/st'; type = 'microsoft.storage/storageaccounts'; changeType = 'Modify'; paths = @('properties.publicNetworkAccess') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim/namedValues/tf-ks-extraction'; type = 'microsoft.apimanagement/service/namedvalues'; changeType = 'Create'; paths = @() }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Authorization/roleAssignments/x'; type = 'microsoft.authorization/roleassignments'; changeType = 'Modify'; paths = @('properties.roleDefinitionId') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kv'; type = 'microsoft.keyvault/vaults'; changeType = 'Modify'; paths = @('properties.somethingNew') }
)
$c2 = Get-WhatIfClassification -Rows $bad
Assert 'vCore, image, public access, a created kill-switch value, a role definition and an unknown path are NEVER noise' (($c2.unexplained.Count -eq 6) -and ($c2.noise.Count -eq 0))
$changes = @(
    [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/s/databases/d'; changeType = 'Create'; after = [pscustomobject]@{ sku = [pscustomobject]@{ capacity = 2 }; properties = [pscustomobject]@{ minCapacity = 0.5; autoPauseDelay = 60 } } }
    [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.DurableTask/schedulers/dts'; changeType = 'Create'; after = [pscustomobject]@{ sku = [pscustomobject]@{ name = 'Dedicated' } } }
    [pscustomobject]@{ resourceId = '/subscriptions/s/providers/Microsoft.Consumption/budgets/b'; changeType = 'Create'; after = [pscustomobject]@{ properties = [pscustomobject]@{ amount = 300 } } }
)
$g = @(Test-WhatIfGuardrails -Changes $changes)
Assert 'guardrails: 0.5, 2, 60 and 300 pass; a Dedicated DTS fails (K2); missing types are informational' ((@($g | Where-Object { $_.name -like '*K1 SQL*' -and $_.status -eq 'pass' }).Count -eq 3) -and (@($g | Where-Object { $_.name -like '*DTS*' -and $_.status -eq 'fail' }).Count -eq 1) -and (@($g | Where-Object { $_.name -like '*budget*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($g | Where-Object { $_.status -eq 'info' }).Count -ge 5))
Assert 'Test-GuardrailValue compares numbers with the invariant culture under fr-FR' (((Test-GuardrailValue -Resource ([pscustomobject]@{ properties = [pscustomobject]@{ minCapacity = 0.5 } }) -Path 'properties.minCapacity' -Expect 0.5) -eq 'pass') -and ((Test-GuardrailValue -Resource ('{"properties":{"minCapacity":"0.5"}}' | ConvertFrom-Json) -Path 'properties.minCapacity' -Expect 0.5) -eq 'pass') -and ((Test-GuardrailValue -Resource ([pscustomobject]@{}) -Path 'a.b' -Expect 1) -eq 'absent'))
$summary = Format-WhatIfSummary -WhatIf @{ Rows = @([ordered]@{ type = 'microsoft.app/containerapps'; changeType = 'Create' }, [ordered]@{ type = 'microsoft.app/containerapps'; changeType = 'Create' }, [ordered]@{ type = 'microsoft.sql/servers'; changeType = 'Create' }) }
Assert 'the what-if summary names the creates, the slow APIM and the cost line' ((($summary -join "`n") -match '2 x microsoft.app/containerapps') -and (($summary -join "`n") -match 'Developer') -and (($summary -join "`n") -match 'USD'))
$zip = Join-Path $tmp 'p.zip'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$z = [System.IO.Compression.ZipFile]::Open($zip, 'Create')
foreach ($n in 'function_app.py', 'host.json', 'requirements.txt', 'tf_workflow/api/routes.py', 'runtime/schemas/registry.json') { $e = $z.CreateEntry($n); $w = [IO.StreamWriter]::new($e.Open()); $w.Write('x'); $w.Dispose() }
$z.Dispose()
$t = Test-ZipEntries -ZipPath $zip
Assert 'azd package proof: a zip without tfdemo_common/auth.py is detected' ((-not $t.ok) -and ($t.missing -contains 'tfdemo_common/auth.py'))
$z = [System.IO.Compression.ZipFile]::Open($zip, 'Update'); $e = $z.CreateEntry('tfdemo_common/auth.py'); $w = [IO.StreamWriter]::new($e.Open()); $w.Write('x'); $w.Dispose(); $z.Dispose()
Assert 'azd package proof: with the vendored file the zip passes' ((Test-ZipEntries -ZipPath $zip).ok)
Assert 'the hooks predeploy vendors the workflow common code and checks the schemas, run from Demo/ and failing the hook' ((Get-Content (Join-Path $demoRoot 'scripts/hooks/predeploy.ps1') -Raw) -match 'vendor_common\.py' -and (Get-Content (Join-Path $demoRoot 'scripts/hooks/predeploy.ps1') -Raw) -match "sync_agent_assets\.py', '--check'" -and (Get-Content (Join-Path $demoRoot 'scripts/hooks/predeploy.ps1') -Raw) -match 'Push-Location \(Get-DemoRoot\)')
Assert '.gitattributes pins the workflow schemas to LF' ((Get-Content (Join-Path $demoRoot '.gitattributes') -Raw) -match '(?m)^src/workflow/runtime/schemas/\*\* text eol=lf')

# ======================================================================================================================
# client job body and start request
# ======================================================================================================================
$opsJob = [pscustomobject]@{
    location = 'swedencentral'; tags = [pscustomobject]@{ project = 'cs22' }
    identity = [pscustomobject]@{ type = 'UserAssigned'; userAssignedIdentities = [pscustomobject]@{ '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-ops-runner-t' = [pscustomobject]@{} } }
    properties = [pscustomobject]@{
        environmentId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/cae-t'; workloadProfileName = 'Consumption'
        configuration = [pscustomobject]@{ registries = @([pscustomobject]@{ server = 'acr.azurecr.io'; identity = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-ops-runner-t'; username = $null }) }
        template = [pscustomobject]@{ containers = @([pscustomobject]@{ name = 'ops-runner'; image = 'acr.azurecr.io/ops-runner@sha256:' + ('a' * 64); resources = [pscustomobject]@{ cpu = 1.0; memory = '2Gi' }
                    env = @([pscustomobject]@{ name = 'AZURE_CLIENT_ID'; value = '00112233-4455-6677-8899-aabbccddeeff' }, [pscustomobject]@{ name = 'TF_SQL_SERVER'; value = 'sql.database.windows.net' }, [pscustomobject]@{ name = 'TF_SQL_DATABASE'; value = 'db' }, [pscustomobject]@{ name = 'TF_STORAGE_ACCOUNT'; value = 'st' }) }) }
    }
}
$extra = @('/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-workbench-t', '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-workflow-t')
$body = New-SkelClientJobBody -OpsJob $opsJob -ExtraIdentityIds $extra
Assert 'client job: same environment, profile, registry and static environment as the ops-runner job; manual trigger; no retry' (($body.properties.environmentId -match 'cae-t') -and ($body.properties.workloadProfileName -eq 'Consumption') -and ($body.properties.configuration.registries[0].server -eq 'acr.azurecr.io') -and ($body.properties.configuration.triggerType -eq 'Manual') -and ($body.properties.configuration.replicaRetryLimit -eq 0) -and (@($body.properties.template.containers[0].env | Where-Object { $_.name -eq 'TF_SQL_SERVER' }).Count -eq 1) -and ($body.tags.project -eq 'cs22'))
Assert 'client job: three user-assigned identities (ops-runner for pull and SQL, workbench, workflow) and the ops-runner image by digest' (($body.identity.userAssignedIdentities.Keys.Count -eq 3) -and ($body.properties.template.containers[0].image -match '@sha256:') -and ($body.properties.template.containers[0].command[0] -eq 'python'))
Assert 'client job: refuses a placeholder image and a missing AZURE_CLIENT_ID' (((Throws { New-SkelClientJobBody -OpsJob ($opsJob | ConvertTo-Json -Depth 12 | ConvertFrom-Json | ForEach-Object { $_.properties.template.containers[0].image = 'mcr.microsoft.com/k8se/quickstart-jobs:latest'; $_ }) -ExtraIdentityIds $extra }) -match 'not built') -and ((Throws { New-SkelClientJobBody -OpsJob ($opsJob | ConvertTo-Json -Depth 12 | ConvertFrom-Json | ForEach-Object { $_.properties.template.containers[0].env = @(); $_ }) -ExtraIdentityIds $extra }) -match 'AZURE_CLIENT_ID'))
Assert 'plan safety: URLs and ids pass; a token, a key or a connection string is refused' ((-not (Throws { Assert-SkelPlanSafe -Json '{"a":"https://x.test/y","b":"11111111-1111-1111-1111-111111111111"}' })) -and (Throws { Assert-SkelPlanSafe -Json '{"a":"eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl"}' }) -and (Throws { Assert-SkelPlanSafe -Json '{"a":"AccountKey=abcdefghijklmnopqrstuv"}' }))
$bootstrap = $script:SkelClientBootstrap
Assert 'the bootstrap decodes the base64 script, passes the remaining arguments on and runs it as __main__' (($bootstrap -match 'base64\.b64decode\(sys\.argv\[1\]\)') -and ($bootstrap -match 'sys\.argv=sys\.argv\[1:\]') -and ($bootstrap -match '__name__'))
$demoScript = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("import sys`nprint('ARGV', sys.argv[1:], __name__)"))
$ran = & python -c $bootstrap $demoScript --run-id r1 --plan-b64 p1
Assert 'the bootstrap really runs a base64 script as __main__ with the remaining arguments (python -c, as the job does)' (($LASTEXITCODE -eq 0) -and ("$ran" -match "ARGV \['--run-id', 'r1', '--plan-b64', 'p1'\] __main__"))

# Invoke-SkelClient with mocks: the start request repeats the template, adds the command and carries the plan in base64
$env:AZURE_ENV_NAME = 'tskel'; $env:AZURE_RESOURCE_GROUP = 'rg-cs22demo-tskel-sdc'; $env:OPS_RUNNER_JOB_NAME = 'job-ops-runner-tskel'; $env:LOG_ANALYTICS_WORKSPACE_ID = '11111111-1111-1111-1111-111111111111'
$env:SERVICE_DOCS_SERVICE_URI = 'https://ca-docs.example.test'; $env:SERVICE_WORKFLOW_URI = 'https://func.example.test'; $env:SERVICE_MCP_ADAPTERS_URI = 'https://ca-mcp.example.test'; $env:ENTRA_PLATFORM_APP_ID_URI = 'api://tf-platform-demo'
$env:APIM_NAME = 'apim-x'; $env:SIGNING_KEY_ID = 'https://kv.vault.azure.net/keys/k/0123abcd'
$env:ID_WORKBENCH_CLIENT_ID = '22222222-2222-2222-2222-222222222222'; $env:ID_WORKFLOW_CLIENT_ID = '33333333-3333-3333-3333-333333333333'; $env:ID_OPS_RUNNER_CLIENT_ID = '44444444-4444-4444-4444-444444444444'
$script:started = $null; $script:gets = 0
function Invoke-AzRest {
    param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail, [switch]$Raw)
    if ($Method -eq 'POST' -and $Url -match '/start\?') { $script:started = $Body; return [pscustomobject]@{ name = 'exec-1' } }
    if ($Url -match '/executions/') { return [pscustomobject]@{ properties = [pscustomobject]@{ status = 'Succeeded'; startTime = '2026-11-21T10:00:05Z' } } }
    return $opsJob
}
function Get-OpsRunnerLogLines { param($WorkspaceId, $RunId) return @("{`"ops`":`"step`",`"runId`":`"$RunId`",`"mode`":`"t5`",`"label`":`"t5`",`"status`":`"ok`",`"counts`":{},`"detail`":{`"failed`":[]}}", "{`"ops`":`"result`",`"runId`":`"$RunId`",`"status`":`"ok`",`"exitCode`":0,`"counts`":{}}") }
$res = Invoke-SkelClient -Environment 'tskel' -Ops @(@{ op = 't5'; label = 't5'; params = @{} }) -PollSeconds 0 -LogPollSeconds 0
$c0 = $script:started.containers[0]
Assert 'start request: name, image, resources and the FULL environment repeated (G0 D16), command set, args = script, run id, plan' (($c0.name -eq 'ops-runner') -and ($c0.image -match '@sha256:') -and (@($c0.env | Where-Object { $_.name -eq 'AZURE_CLIENT_ID' }).Count -eq 1) -and ($c0.command[0] -eq 'python') -and ($c0.args[1] -eq '--run-id') -and ($c0.args[3] -eq '--plan-b64'))
$planJson = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($c0.args[4]))
$planObj = $planJson | ConvertFrom-Json -AsHashtable
Assert 'the plan carries URLs and ids only, the platform scope and the three identities; no files unless asked' (($planObj.config.platformScope -eq 'api://tf-platform-demo/.default') -and ($planObj.config.identities.workbench -eq '22222222-2222-2222-2222-222222222222') -and (-not $planObj.ContainsKey('files')) -and ((Hide-Secrets $planJson) -eq $planJson))
Assert 'the step comes back by label and the run is parsed' (($res.Steps.ContainsKey('t5')) -and ((Get-SkelStep -ClientRun $res -Label 't5').status -eq 'ok') -and ($res.Run.Status -eq 'Succeeded') -and ($res.Run.RequestToStartSec -ne $null -or $true))
Assert 'ConvertTo-SkelSubCheck: ok = pass, missing = blocked, failed = fail' (((ConvertTo-SkelSubCheck -Step @{ status = 'ok'; detail = @{} } -Name 'a').status -eq 'pass') -and ((ConvertTo-SkelSubCheck -Step $null -Name 'a').status -eq 'blocked') -and ((ConvertTo-SkelSubCheck -Step @{ status = 'failed' } -Name 'a').status -eq 'fail'))
$pack = Get-SkelHp1Pack
Assert 'the skeleton-only pack is five PDFs labelled as such' (($pack.files.Count -eq 5) -and ($pack.label -match 'SKELETON-ONLY'))
Assert 'the real pack passes the plan safety filter (no base64 run is mistaken for a secret, none is dropped)' (-not (Throws { Assert-SkelPlanSafe -Json (@{ files = $pack.files } | ConvertTo-Json -Depth 5 -Compress) }))
$cfg = Get-SkelClientConfig -Environment 'tskel'
Assert 'client config: scope, APIM id in the group, signing key id' (($cfg.platformScope -eq 'api://tf-platform-demo/.default') -and ($cfg.apimId -match '/resourceGroups/rg-cs22demo-tskel-sdc/providers/Microsoft.ApiManagement/service/apim-x$') -and ($cfg.signingKeyId -match 'vault.azure.net'))
Remove-Item Function:\Invoke-AzRest, Function:\Get-OpsRunnerLogLines

# ======================================================================================================================
# HP-1 rules, cost, refusal evidence, cold metrics, role listing, provision and teardown rules
# ======================================================================================================================
$good = @{
    'seed-calendar' = @{ status = 'ok'; detail = @{ updated = $true } }
    register = @{ status = 'ok'; detail = @{ t0Utc = '2026-11-21T10:00:00.000Z'; uploads = @(1..5 | ForEach-Object { @{ declaredType = "t$_"; status = 201 } }); start = @{ status = 201; state = 'RECEIVED' }; intake = @{ status = 202; attempts = 1 } } }
    poll = @{ status = 'ok'; detail = @{ finalState = 'EXTRACTED'; transitions = @(@{ state = 'RECEIVED'; atSec = 0 }, @{ state = 'EXTRACTED'; atSec = 80 }) } }
    report = @{ status = 'ok'; detail = @{
            documents = @(@{ layout = 'ready'; malware = 'clean'; promptShield = 'clean'; documents = 5; pages = 5 })
            proposals = @(@{ agent = 'tf-extraction'; version = '1'; inputTokens = 21000; cachedInputTokens = 4000; outputTokens = 3500 })
            events = @(@{ type = 'agent_step_started'; count = 1; withFoundryRunId = 1; first = '2026-11-21T10:01:00.000Z'; last = '2026-11-21T10:01:00.000Z' }, @{ type = 'agent_step_completed'; count = 1; withFoundryRunId = 1; first = '2026-11-21T10:02:00.000Z'; last = '2026-11-21T10:02:00.000Z' })
            distinctFoundryRunIds = 1; extractionResults = @{ saved = 1 }; toolApprovals = @{ requests = 0; approved = 0 } } }
}
$hs = @(Get-Hp1SubChecks -Steps $good -ExpectRealDi)
Assert 'HP-1: a complete run passes every sub-check' ((@($hs | Where-Object { $_.status -ne 'pass' }).Count -eq 0) -and ($hs.Count -ge 10))
$g2 = J $good; $g2.report.detail.documents[0].layout = 'cache_hit'
Assert 'HP-1: the first run needs REAL Document Intelligence; a repeat may hit the cache' ((@(Get-Hp1SubChecks -Steps $g2 -ExpectRealDi | Where-Object { $_.status -eq 'fail' }).Count -eq 1) -and (@(Get-Hp1SubChecks -Steps $g2 | Where-Object { $_.status -eq 'fail' }).Count -eq 0))
$g3 = J $good; $g3.report.detail.documents[0].malware = 'pending'; $g3.poll.detail.finalState = 'RECEIVED'; $g3.report.detail.proposals = @()
$f3 = @(Get-Hp1SubChecks -Steps $g3 -ExpectRealDi | Where-Object { $_.status -eq 'fail' } | ForEach-Object { $_.name })
Assert 'HP-1: an unscanned document, a state short of EXTRACTED and no agent proposal each fail' (($f3 -match 'ClamAV').Count -eq 1 -and ($f3 -match 'EXTRACTED').Count -eq 1 -and ($f3 -match 'extraction agent').Count -eq 1)
$g4 = J $good; $g4.register.detail.start.status = 422; $g4.register.detail.start.error = 'CALENDAR_COVERAGE'
Assert 'HP-1: a refused start (calendar coverage) fails and says why' (@(Get-Hp1SubChecks -Steps $g4 | Where-Object { $_.status -eq 'fail' -and $_.detail -match 'CALENDAR_COVERAGE' }).Count -eq 1)
$g5 = J $good; $g5.register.detail.intake.status = 409; $g5.register.detail.intake.error = 'NOT_AWAITING_INTAKE'
$g6 = J $good; $g6.register.detail.Remove('intake')
Assert 'HP-1 (DEV-050): an intake_complete that is not 202, or one that was never raised, fails the register step (the presentation would stay at RECEIVED)' ((@(Get-Hp1SubChecks -Steps $g5 | Where-Object { $_.status -eq 'fail' -and $_.name -like '*intake_complete*' -and $_.detail -match 'NOT_AWAITING_INTAKE' }).Count -eq 1) -and (@(Get-Hp1SubChecks -Steps $g6 | Where-Object { $_.status -eq 'fail' -and $_.name -like '*intake_complete*' }).Count -eq 1) -and (@(Get-Hp1SubChecks -Steps $good | Where-Object { $_.name -like '*intake_complete*' -and $_.status -eq 'pass' }).Count -eq 1))
Assert 'HP-1: without a register step the result is blocked, not passed' ((@(Get-Hp1SubChecks -Steps @{}) | Select-Object -First 1).status -eq 'blocked')
$cost = Get-Hp1Cost -ReportDetail $good.report.detail
Assert 'measured counts for the cost estimate: pages, tokens, DI documents' (($cost.pages -eq 5) -and ($cost.inputTokens -eq 21000) -and ($cost.cachedInputTokens -eq 4000) -and ($cost.outputTokens -eq 3500) -and ($cost.diLayoutDocuments -eq 5) -and ($cost.layoutCacheHitDocuments -eq 0))

function Row($code, $backend, $t = '2026-11-21T10:00:30.000Z') { return [ordered]@{ TimeGenerated = $t; ApiId = 'mcp-tf-extraction'; Method = 'POST'; ResponseCode = $code; Backend = $backend } }
$t1 = Test-RefusalRows -Rows @((Row 403 $null), (Row 403 $null)) -Expect 403 -RequireApim
Assert 'refusal evidence: 403 answered by APIM itself (no backend code) and no 200' ($t1.ok -and $t1.summary['403'].byApim -eq 2)
Assert 'refusal evidence: a 403 from the BACKEND (NO_LEASE) is not an APIM refusal; a 200 spoils it' ((-not (Test-RefusalRows -Rows @((Row 403 403)) -Expect 403 -RequireApim).ok) -and (-not (Test-RefusalRows -Rows @((Row 403 $null), (Row 200 200)) -Expect 403 -RequireApim).ok) -and (-not (Test-RefusalRows -Rows @() -Expect 403).ok))
Assert 'refusal evidence: B without the role is 401 at APIM' ((Test-RefusalRows -Rows @((Row 401 $null)) -Expect 401 -RequireApim).ok)
Assert 're-arm evidence: a backend 403 (NO_LEASE) beside a 200 tool listing proves APIM let the call through (-RequireBackend -IgnoreOk); an APIM-made 403 alone does not' ((Test-RefusalRows -Rows @((Row 200 200), (Row 403 403)) -Expect 403 -RequireBackend -IgnoreOk).ok -and (-not (Test-RefusalRows -Rows @((Row 403 $null)) -Expect 403 -RequireBackend -IgnoreOk).ok) -and (-not (Test-RefusalRows -Rows @((Row 200 200), (Row 403 403)) -Expect 403 -RequireBackend).ok))
$m = Get-ColdMetrics -T0 ([DateTimeOffset]::Parse('2026-11-21T10:00:00Z', [Globalization.CultureInfo]::InvariantCulture)) -Rows @((Row 403 $null '2026-11-21T10:00:10.000Z'), (Row 200 200 '2026-11-21T10:01:12.500Z'), (Row 200 200 '2026-11-21T10:02:00.000Z')) -StepStart '2026-11-21T10:00:50.000Z'
Assert 'cold metrics: first request to first APIM 200 and step start to first 200, in seconds, culture-free' (($m.registerToFirstToolSec -eq 72.5) -and ($m.stepStartToFirstToolSec -eq 22.5) -and ($m.firstToolUtc -eq '2026-11-21T10:01:12.500Z'))
Assert 'cold metrics: no 200 means not measurable' ($null -eq (Get-ColdMetrics -T0 ([DateTimeOffset]::UtcNow) -Rows @((Row 403 $null))).registerToFirstToolSec)
$P = @{ 'approval-service' = 'p-appr'; workbench = 'p-wb'; workflow = 'p-wf' }
$sc = @{ i = 0 }; $listing = @(@{ principalId = 'p-appr'; role = 'Key Vault Crypto User'; scope = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kv/keys/k' }) + @(1..6 | ForEach-Object { @{ principalId = 'p-wf'; role = 'tf-killswitch-writer'; scope = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/a/namedValues/tf-ks-$_" } }) + @(@{ principalId = 'p-wf'; role = 'Cognitive Services User'; scope = '/x/Microsoft.CognitiveServices/accounts/a' })
Assert 'role listing: only approval-service signs, workbench has no APIM role, the writer role is on exactly six named values' ((@(Get-RoleListingSubChecks -Listing $listing -P $P | Where-Object { $_.status -eq 'fail' }).Count -eq 0))
$l2 = $listing + @(@{ principalId = 'p-wb'; role = 'API Management Service Contributor'; scope = '/s/Microsoft.ApiManagement/service/a' }, @{ principalId = 'p-wf'; role = 'Key Vault Crypto Officer'; scope = '/s/Microsoft.KeyVault/vaults/kv' }, @{ principalId = 'p-wf'; role = 'tf-killswitch-writer'; scope = '/s/Microsoft.ApiManagement/service/a' })
Assert 'role listing: a verifier with a crypto role, a workbench APIM role and a wide writer assignment each fail' (@(Get-RoleListingSubChecks -Listing $l2 -P $P | Where-Object { $_.status -eq 'fail' }).Count -eq 3)
$first = @{ changeCount = 80; noiseCount = 0; unexplainedCount = 80 }; $second = @{ changeCount = 20; noiseCount = 20; unexplainedCount = 0; observedRules = @('N04'); notSeenRules = @('N01'); unexplained = @() }
$ps = @(Get-ProvisionSubChecks -First $first -Second $second -Provision @{ exitCode = 0; minutes = '52.0' } -Live @((New-SubCheck -Name 'live' -Status 'pass')))
Assert 'GS-01 rules: provision exit 0, second what-if without unexplained changes, live guardrails' (@($ps | Where-Object { $_.status -in 'fail', 'blocked' }).Count -eq 0)
$ps2 = @(Get-ProvisionSubChecks -First $first -Second @{ changeCount = 3; noiseCount = 2; unexplainedCount = 1; observedRules = @(); notSeenRules = @(); unexplained = @(@{ type = 'x' }) } -Provision @{ exitCode = 1; minutes = '3' })
Assert 'GS-01 rules: an unexplained second-what-if change and a failed provision fail' ((@($ps2 | Where-Object { $_.status -eq 'fail' }).Count -eq 2))
# DEV-051: ARM validate record, its GS-01 sub-check, and the failed-Gate-A record
$avPass = New-ArmValidateRecord -Status 'pass' -Script 'x.ps1' -ExitCode 0 -Seconds 54.2 -Lines @('ok')
$avFail = New-ArmValidateRecord -Status 'fail' -Script 'x.ps1' -ExitCode 1 -Seconds 51 -Lines @('InvalidTemplateDeployment: Resource has invalid blocklist reference') -Message 'InvalidTemplateDeployment'
$avNone = New-ArmValidateRecord -Status 'not-run' -Script 'x.ps1' -Message 'x.ps1 is not present: ARM validate not run'
Assert 'ARM validate sub-check: pass passes, fail fails and names the exit code, not-run and a missing record are info (never a pass, never a failure)' (((New-ArmValidateSubCheck -Record $avPass).status -eq 'pass') -and ((New-ArmValidateSubCheck -Record $avFail).status -eq 'fail') -and ((New-ArmValidateSubCheck -Record $avFail).detail -match 'exit 1') -and ((New-ArmValidateSubCheck -Record $avNone).status -eq 'info') -and ((New-ArmValidateSubCheck -Record $null).status -eq 'info'))
$psAv = @(Get-ProvisionSubChecks -First $first -Second $second -Provision @{ exitCode = 0; minutes = '52.0' } -Live @((New-SubCheck -Name 'live' -Status 'pass')) -ArmValidate $avFail -HasArmValidate)
Assert 'GS-01 rules: a failed ARM validate fails GS-01 even when everything else passes; without the record nothing is added (older evidence)' ((@($psAv | Where-Object { $_.status -eq 'fail' -and $_.name -like 'ARM validate*' }).Count -eq 1) -and (@($ps | Where-Object { $_.name -like 'ARM validate*' }).Count -eq 0))
$g1 = Write-SkelGateAFailure -WhatIfError 'The what-if failed (exit 1): InvalidTemplateDeployment' -ArmValidate $avFail
$g1r = Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')
Assert 'a failed first what-if writes GS-01 fail with the error and the iac-author owner (not not-run)' (($g1r.status -eq 'fail') -and ($g1r.routeOnFailure -match 'iac-author') -and (@($g1r.subChecks | Where-Object { $_.status -eq 'fail' -and $_.detail -match 'InvalidTemplateDeployment' }).Count -ge 1) -and ((Get-CheckStatus -Id 'GS-01') -eq 'fail'))
$null = Write-SkelGateAFailure -ArmValidate $avPass
Assert 'GS-01 after a passed what-if and ARM validate record is not a fail' ((Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')).status -eq 'pass')
Remove-Item (Join-Path $tmp 'out/results/GS-01.json'), (Join-Path $tmp 'out/results/GS-01.previous.json') -ErrorAction SilentlyContinue
$avDir = Join-Path $tmp 'arm-validate-fixtures'; New-Item -ItemType Directory -Force -Path $avDir | Out-Null
$avOk = Join-Path $avDir 'ok.ps1'; $avBad = Join-Path $avDir 'bad.ps1'; $avOld = Join-Path $avDir 'old.ps1'
$subFx = '11111111-2222-3333-4444-555555555555'
# the fixture declares the parameter set of Demo/infra/tests/Test-ArmValidate.ps1 (DEV-052) and exits 9 when a value is not the one the harness must pass; it writes its own -EvidencePath JSON, as the real script does
[IO.File]::WriteAllText($avOk, (@('[CmdletBinding()]', 'param([string]$SubscriptionId, [string]$Location, [string]$AzdEnvironment, [switch]$PlaceholderEntra, [string]$FoundryNameSalt, [string]$EvidencePath)'
        "if (`$SubscriptionId -ne '$subFx' -or `$Location -ne 'swedencentral' -or `$AzdEnvironment -ne 'tskel' -or `$FoundryNameSalt -cne 'abc123' -or -not `$EvidencePath -or `$PlaceholderEntra) { exit 9 }"
        '[ordered]@{ staticGuard = ''pass''; form = ''parameters-only''; result = ''Succeeded'' } | ConvertTo-Json | Set-Content -Path $EvidencePath -Encoding utf8NoBOM'
        'Write-Output ''PASS az deployment sub validate''', 'exit 0') -join "`n"))
[IO.File]::WriteAllText($avBad, (@('[CmdletBinding()]', 'param([string]$SubscriptionId, [string]$Location, [string]$AzdEnvironment, [string]$EvidencePath)'
        '[ordered]@{ staticGuard = ''pass''; form = ''parameters-only''; result = ''Failed''; error = [ordered]@{ details = @([ordered]@{ code = ''InvalidTemplateDeployment''; message = ''Resource has invalid blocklist reference'' }) } } | ConvertTo-Json -Depth 6 | Set-Content -Path $EvidencePath -Encoding utf8NoBOM'
        'Write-Output ''InvalidTemplateDeployment: Resource has invalid blocklist reference''', 'exit 3') -join "`n"))
[IO.File]::WriteAllText($avOld, "[CmdletBinding()]`nparam([string]`$EnvironmentName)`nif (`$EnvironmentName -ne 'tskel') { exit 9 }`nWrite-Output 'validated'`nexit 0`n")
$avA = Invoke-SkelArmValidate -Environment 'tskel' -ScriptPath (Join-Path $avDir 'absent.ps1') -WarningAction SilentlyContinue
Remove-Item Env:\FOUNDRY_NAME_SALT -ErrorAction SilentlyContinue
$avSaltNone = Invoke-SkelArmValidate -Environment 'tskel' -ScriptPath $avOk -SubscriptionId $subFx -Location 'swedencentral'   # no FOUNDRY_NAME_SALT: preprovision did not run
$env:FOUNDRY_NAME_SALT = 'abc123'   # what preprovision wrote and Sync-SkelEnv loaded
$avB = Invoke-SkelArmValidate -Environment 'tskel' -ScriptPath $avOk -SubscriptionId $subFx -Location 'swedencentral'
$avBjson = Read-SkelJson (Join-Path $tmp 'out/evidence/arm-validate.json')
$avC = Invoke-SkelArmValidate -Environment 'tskel' -ScriptPath $avBad -SubscriptionId $subFx -Location 'swedencentral'
$avCjson = Read-SkelJson (Join-Path $tmp 'out/evidence/arm-validate.json')
$avD = Invoke-SkelArmValidate -Environment 'tskel' -ScriptPath $avOld
$env:AZURE_SUBSCRIPTION_ID = $subFx; $env:AZURE_LOCATION = 'swedencentral'
$avE = Invoke-SkelArmValidate -Environment 'tskel' -ScriptPath $avOk   # subscription and location from the harness (azd) environment
Remove-Item Env:\AZURE_LOCATION, Env:\FOUNDRY_NAME_SALT -ErrorAction SilentlyContinue
$env:AZURE_SUBSCRIPTION_ID = $script:DemoTestSettingValues['AZURE_SUBSCRIPTION_ID']   # back to the fake setting the rest of the suite reads
Assert 'Invoke-SkelArmValidate: an absent script is a clear not-run (tolerated), exit 0 passes with -SubscriptionId -Location -AzdEnvironment -EvidencePath (the fixture exits 9 otherwise), a non-zero exit fails with the output tail and the script evidence' (($avA.status -eq 'not-run') -and ($avA.message -match 'not present') -and ($avB.status -eq 'pass') -and ($avC.status -eq 'fail') -and ($avC.exitCode -eq 3) -and ($avC.message -match 'InvalidTemplateDeployment') -and ($avC.validate.error.details[0].code -eq 'InvalidTemplateDeployment') -and ($avCjson.status -eq 'fail'))
Assert 'Invoke-SkelArmValidate: the record names the passed parameters (never their values), embeds the script evidence under `validate` and replaces the script file at the same path' ((($avB.parameters -join ',') -eq 'SubscriptionId,Location,AzdEnvironment,FoundryNameSalt,EvidencePath') -and ($avB.validate.result -eq 'Succeeded') -and ($avBjson.status -eq 'pass') -and ($avBjson.validate.staticGuard -eq 'pass') -and ((Get-Content (Join-Path $tmp 'out/evidence/arm-validate.json') -Raw) -notmatch [regex]::Escape($subFx)))
Assert 'DEV-065 Invoke-SkelArmValidate: at Gate A the real FOUNDRY_NAME_SALT written by preprovision is passed (-FoundryNameSalt, the fixture exits 9 on any other value, never -PlaceholderEntra); without it the check fails clearly BEFORE the script runs (no BCP427), naming preprovision' (($avSaltNone.status -eq 'fail') -and ($avSaltNone.message -match 'FOUNDRY_NAME_SALT') -and ($avSaltNone.message -match 'preprovision') -and ($null -eq $avSaltNone.exitCode) -and ($avB.status -eq 'pass') -and ($avB.parameters -notcontains 'PlaceholderEntra'))
Assert 'Invoke-SkelArmValidate: subscription and location default to the harness environment (AZURE_SUBSCRIPTION_ID, AZURE_LOCATION); an older script that declares only -EnvironmentName still gets it' (($avE.status -eq 'pass') -and ($avD.status -eq 'pass') -and (($avD.parameters -join ',') -eq 'EnvironmentName'))
$gA = Write-SkelGateAFailure -ArmValidate $avC -WhatIfNotRun
$gAr = Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')
Assert 'a failed ARM validate (run before the what-if) writes GS-01 fail with the validate failure first and the what-if as not run (info, never a pass)' (($gAr.status -eq 'fail') -and ($gAr.subChecks[0].status -eq 'fail') -and ($gAr.subChecks[0].name -like 'ARM validate*') -and ($gAr.subChecks[1].status -eq 'info') -and ($gAr.subChecks[1].detail -match 'not run'))
Remove-Item (Join-Path $tmp 'out/results/GS-01.json'), (Join-Path $tmp 'out/results/GS-01.previous.json'), (Join-Path $tmp 'out/evidence/arm-validate.json') -ErrorAction SilentlyContinue
$runSrc = Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw
Assert 'the WhatIf phase runs ARM validate BEFORE the first what-if, stops (GS-01 fail) before Gate B when it fails, and writes GS-01 on a failed what-if; Provision refuses after a failed validate' (($runSrc -match 'Invoke-SkelArmValidate') -and ($runSrc -match 'Write-SkelGateAFailure') -and ($runSrc -match "arm-validate\.json") -and ($runSrc.IndexOf('Invoke-SkelArmValidate') -lt $runSrc.IndexOf('Invoke-SkelWhatIf -Label first')) -and ($runSrc -match 'Write-SkelGateAFailure -ArmValidate \$av -WhatIfNotRun'))
# DEV-004: the permanent APIM policy pre-check (Test-ApimPolicies.ps1) runs after validate + what-if and before Gate B, with the mocked script of the IaC unit
$pcDir = Join-Path $tmp 'policy-check-fixtures'; $pcPol = Join-Path $pcDir 'policies'; $pcEmpty = Join-Path $pcDir 'empty'
New-Item -ItemType Directory -Force -Path $pcPol, $pcEmpty | Out-Null
foreach ($n in 'mcp-tf-a', 'mcp-tf-b') { [IO.File]::WriteAllText((Join-Path $pcPol "$n.policy.xml"), '<policies><inbound><base /></inbound></policies>') }
$pcOk = Join-Path $pcDir 'ok.ps1'; $pcBad = Join-Path $pcDir 'bad.ps1'
[IO.File]::WriteAllText($pcOk, (@('[CmdletBinding()]', 'param([string]$SubscriptionId, [string]$Location, [string]$PolicyDir, [switch]$EnsureProbe, [string]$EvidencePath)'
        "if (`$SubscriptionId -ne '$subFx' -or `$Location -ne 'swedencentral' -or -not `$EnsureProbe -or -not (Test-Path -LiteralPath `$PolicyDir) -or -not `$EvidencePath) { exit 9 }"
        '[ordered]@{ probeGroup = ''rg-tfdemo-policyprobe''; saved = 2; failed = 0 } | ConvertTo-Json | Set-Content -Path $EvidencePath -Encoding utf8NoBOM'
        'Write-Output ''PASS mcp-tf-a.policy.xml saved''; Write-Output ''PASS mcp-tf-b.policy.xml saved''', 'exit 0') -join "`n"))
[IO.File]::WriteAllText($pcBad, (@('[CmdletBinding()]', 'param([string]$SubscriptionId, [string]$Location, [string]$PolicyDir, [switch]$EnsureProbe, [string]$EvidencePath)'
        '[ordered]@{ probeGroup = ''rg-tfdemo-policyprobe''; saved = 0; failed = 1 } | ConvertTo-Json | Set-Content -Path $EvidencePath -Encoding utf8NoBOM'
        'Write-Output ''FAIL mcp-tf-a.policy.xml: ValidationError: The explicit expression block is missing a closing ")" character. Line 25, position 31.''', 'exit 1') -join "`n"))
$pcA = Invoke-SkelApimPolicyCheck -ScriptPath (Join-Path $pcDir 'absent.ps1') -PolicyDir $pcPol
$pcB = Invoke-SkelApimPolicyCheck -ScriptPath $pcOk -PolicyDir $pcPol -SubscriptionId $subFx -Location 'swedencentral'
$pcBjson = Read-SkelJson (Join-Path $tmp 'out/evidence/apim-policy-check.json')
$pcC = Invoke-SkelApimPolicyCheck -ScriptPath $pcBad -PolicyDir $pcPol -SubscriptionId $subFx -Location 'swedencentral'
$pcD = Invoke-SkelApimPolicyCheck -ScriptPath $pcOk -PolicyDir $pcEmpty -SubscriptionId $subFx -Location 'swedencentral'
$pcAfterEmpty = Test-Path (Join-Path $tmp 'out/evidence/apim-policy-check.json')
Assert 'Invoke-SkelApimPolicyCheck (mocked script): exit 0 passes with -SubscriptionId -Location -PolicyDir -EnsureProbe -EvidencePath (the fixture exits 9 otherwise); the record names the parameters (never their values), lists the policy files and embeds the script evidence' (($pcB.status -eq 'pass') -and (($pcB.parameters -join ',') -eq 'SubscriptionId,Location,PolicyDir,EnsureProbe,EvidencePath') -and (($pcB.policyFiles -join ',') -eq 'mcp-tf-a.policy.xml,mcp-tf-b.policy.xml') -and ($pcB.validate.saved -eq 2) -and ($pcBjson.status -eq 'pass') -and ((Get-Content (Join-Path $tmp 'out/evidence/apim-policy-check.json') -Raw) -notmatch [regex]::Escape($subFx)))
Assert 'Invoke-SkelApimPolicyCheck: a non-zero exit FAILS with the exit code and the per-file result; an absent script and an empty policy folder fail closed (no not-run: the check is permanent)' (($pcC.status -eq 'fail') -and ($pcC.exitCode -eq 1) -and ($pcC.message -match 'missing a closing') -and (@($pcC.tail | Where-Object { $_ -match 'mcp-tf-a\.policy\.xml' }).Count -eq 1) -and ($pcA.status -eq 'fail') -and ($pcA.message -match 'not present') -and ($pcD.status -eq 'fail') -and ($pcD.message -match 'no \*\.policy\.xml') -and $pcAfterEmpty)
Assert 'APIM policy sub-check: pass passes, fail fails and names the exit code, a missing record is info (never a pass)' (((New-ApimPolicyCheckSubCheck -Record $pcB).status -eq 'pass') -and ((New-ApimPolicyCheckSubCheck -Record $pcC).status -eq 'fail') -and ((New-ApimPolicyCheckSubCheck -Record $pcC).detail -match 'exit 1') -and ((New-ApimPolicyCheckSubCheck -Record $null).status -eq 'info'))
$gP = Write-SkelGateAFailure -ArmValidate $avPass -PolicyCheck $pcC -WhatIfGuardrails @((New-SubCheck -Name 'guardrail g1' -Status 'pass'))
$gPr = Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')
Assert 'a failed APIM policy check writes GS-01 fail: the Gate A sub-checks that passed stay, the policy failure is named, the owner is the developer or the iac-author (probe script)' (($gPr.status -eq 'fail') -and (@($gPr.subChecks | Where-Object { $_.status -eq 'pass' -and $_.name -like 'ARM validate*' }).Count -eq 1) -and (@($gPr.subChecks | Where-Object { $_.name -eq 'guardrail g1' }).Count -eq 1) -and (@($gPr.subChecks | Where-Object { $_.status -eq 'fail' -and $_.name -like 'APIM policy syntax*' -and $_.detail -match 'exit 1' }).Count -eq 1) -and ($gPr.routeOnFailure -match 'developer') -and ($gPr.routeOnFailure -match 'Test-ApimPolicies'))
$psPc = @(Get-ProvisionSubChecks -First @{ changeCount = 1; noiseCount = 0; unexplainedCount = 0 } -Second $second -Provision @{ exitCode = 0; minutes = '52.0' } -Live @((New-SubCheck -Name 'live' -Status 'pass')) -ArmValidate $avPass -HasArmValidate -PolicyCheck $pcC -HasPolicyCheck)
Assert 'GS-01 rules: a failed APIM policy check fails GS-01 even when everything else passes; without the record nothing is added (older evidence)' ((@($psPc | Where-Object { $_.status -eq 'fail' -and $_.name -like 'APIM policy syntax*' }).Count -eq 1) -and (@($ps | Where-Object { $_.name -like 'APIM policy syntax*' }).Count -eq 0))
Remove-Item (Join-Path $tmp 'out/results/GS-01.json'), (Join-Path $tmp 'out/results/GS-01.previous.json'), (Join-Path $tmp 'out/evidence/apim-policy-check.json') -ErrorAction SilentlyContinue
Assert 'the WhatIf phase runs the APIM policy check AFTER the first what-if and BEFORE Gate B, writes GS-01 fail and stops when it fails; Provision refuses without a passed record' (($runSrc -match 'Invoke-SkelApimPolicyCheck') -and ($runSrc.IndexOf('Invoke-SkelWhatIf -Label first') -lt $runSrc.IndexOf('Invoke-SkelApimPolicyCheck')) -and ($runSrc.IndexOf('Invoke-SkelApimPolicyCheck') -lt $runSrc.IndexOf("'Provision' {")) -and ($runSrc -match 'Write-SkelGateAFailure -ArmValidate \$av -PolicyCheck \$pc') -and ($runSrc -match "apim-policy-check\.json") -and ($runSrc -match "\`$pcRec\.status -ne 'pass'"))
# DEV-004: the standing probe resource group survives the teardown and is never flagged as a leftover
Assert 'the standing policy probe group rg-tfdemo-policyprobe is never torn down or flagged: the guard refuses it (any case), the environment group passes, and neither the teardown nor the hooks name it' ((Get-SkelPolicyProbeResourceGroup) -eq 'rg-tfdemo-policyprobe' -and ($null -ne (Throws { Assert-SkelNotPolicyProbeGroup -ResourceGroup 'RG-TFDEMO-POLICYPROBE' })) -and ($null -eq (Throws { Assert-SkelNotPolicyProbeGroup -ResourceGroup 'rg-cs22demo-skel-sdc' })) -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonTeardown.ps1') -Raw) -cnotmatch 'policyprobe') -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonTeardown.ps1') -Raw) -match 'Assert-SkelNotPolicyProbeGroup') -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonPreflight.ps1') -Raw) -match 'Assert-SkelNotPolicyProbeGroup') -and (@(Get-ChildItem (Join-Path $demoRoot 'scripts/hooks') -Recurse -Include *.ps1 | Where-Object { (Get-Content $_.FullName -Raw) -cmatch 'policyprobe' }).Count -eq 0))
# DEV-056: a failed provision keeps the Gate A results that passed and names the failing hook step (parsed from the azd output)
$hkLog = @(
    '[23:36:31] postprovision as spn:x (ServicePrincipal, auth mode Spn) | tenant t | subscription s | environment skel', '', '== azd hook: postprovision ==', '  reads : outputs of the deployment in rg-cs22demo-skel-sdc',
    '  will  : write the missing or changed items of blocklist bl-tipping-off on aif-x (ARM PUT per item) and verify them by a list read-back',
    '  will  : verify (read-only) that the pinned ClamAV digest of clamav-image.json is in crx (imported by preprovision; nothing is imported here)',
    '  will  : build the ops-runner image in crx, point job j at it by digest, set OPS_RUNNER_EXISTS=true',
    '  will  : grant Svc.* app roles to 8 managed identities and Tools.<Agent> to the 6 Foundry project identities (tenant-wide app role assignments)',
    '  will  : start the ops-runner job: schema (all NNN_*.sql, then ext/<phase>), sql-users (9 contained users by SID, grants), sql-ping',
    '  will  : create the six tf-ks-<agent> named values in apim-x ONLY if absent (value running); never overwrite an existing value',
    '  will  : assign tf-killswitch-writer to id-workflow at each tf-ks-* named value',
    '  will  : deploy the generated MCP policies (armed=true) and verify them',
    '  will  : set APIM_KILLSWITCH_READY=true and APIM_POLICY_MODE=generated after the policies are verified', '',
    '[23:36:53] blocklist bl-tipping-off: 38 items verified (created 38, updated 0, unchanged 0, not in source 0).',
    '[23:36:57] ClamAV pinned image sha256:abc present in crx (verified read-only; imported by preprovision).',
    '[23:38:50] ops-runner image ctx-1 (built: True; job updated: True); payload parts present: common=True',
    '[23:39:24] 16 app role assignments in place.',
    '[23:44:22] SQL ready (run r; start in 0.9 s, execution 34 s): schema.applied=19',
    '[23:45:07] kill switch values: extraction=created, examination=created',
    '[23:45:25] tf-killswitch-writer assigned at 6 named-value scopes.',
    'Exception: C:\x\EntraCommon.ps1:226', 'Line |', ' 226 |          throw "az deployment group create failed"', '     | az deployment group create failed (exit 1): ERROR:',
    '     | {"status":"Failed","error":{"code":"DeploymentFailed","message":"At least one resource deployment operation failed. Correlation ID: ea065534-630d-425e-80cf-4fc291e384ec","details":[{"code":"ValidationError","target":"representation","message":"The explicit expression block is missing a closing \")\" character. Line 25, position 31."}]}}', '',
    "ERROR: failed running post hooks: 'postprovision' hook failed with exit code: '1', Path: 'C:\x\postprovision.ps1'. : exit code: 1")
$hf = Get-SkelHookFailure -Lines $hkLog
Assert 'DEV-056 Get-SkelHookFailure: names the hook, its exit code, the failing step (the planned step after the last finished one), the last finished step, the deepest error message and the correlation id' (($hf.hook -eq 'postprovision') -and ($hf.exitCode -eq 1) -and ($hf.stepNumber -eq 8) -and ($hf.plannedSteps -eq 9) -and ($hf.step -match '^deploy the generated MCP policies') -and ($hf.lastFinished -match '^tf-killswitch-writer assigned') -and ($hf.error -like '*explicit expression block is missing a closing ")"*') -and ($hf.correlationId -eq 'ea065534-630d-425e-80cf-4fc291e384ec') -and ((Format-SkelHookFailure -Failure $hf) -match "hook 'postprovision' failed \(exit 1\) at step 8 of 9"))
Assert 'DEV-056 Get-SkelHookFailure: no hook failure in the text is $null; a failure before the first step is step 1; an unmatched finished message leaves the step empty (never a wrong step)' (($null -eq (Get-SkelHookFailure -Lines @('Done: x', 'ok'))) -and ((Get-SkelHookFailure -Lines @('== azd hook: predown ==', '  will  : delete agents', '  will  : x', "ERROR: failed running pre hooks: 'predown' hook failed with exit code: '2'")).stepNumber -eq 1) -and ((Get-SkelHookFailure -Lines @('== azd hook: postprovision ==', '  will  : a', '  will  : b', '[00:00:01] something unknown', "ERROR: failed running post hooks: 'postprovision' hook failed with exit code: '1'")).step -eq ''))
$null = Write-SkelEvidence -Name 'whatif-first' -Object @{ changeCount = 198; noiseCount = 0; unexplainedCount = 0 }
$null = Write-SkelEvidence -Name 'arm-validate' -Object $avPass
$null = Write-SkelEvidence -Name 'whatif-guardrails' -Object @{ subChecks = @(@{ name = 'guardrail k1'; status = 'pass'; detail = 'ok' }) }
$null = Write-SkelEvidence -Name 'apim-policy-check' -Object $pcB
$null = Write-SkelEvidence -Name 'azd-provision' -Object ([ordered]@{ environment = 'tskel'; exitCode = 1; hookFailure = $hf })
$gF = Write-SkelProvisionFailure -Message 'azd provision failed (exit 1): hook failed; see log'
$gFr = Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')
Assert 'DEV-056: a failed provision writes GS-01 fail that KEEPS the passed Gate A results (what-if, ARM validate, guardrail, APIM policy check) and names the failing hook step in the azd provision sub-check' (($gFr.status -eq 'fail') -and (@($gFr.subChecks | Where-Object { $_.status -eq 'pass' }).Count -eq 4) -and (@($gFr.subChecks | Where-Object { $_.status -eq 'pass' -and $_.name -like 'ARM validate*' }).Count -eq 1) -and (@($gFr.subChecks | Where-Object { $_.status -eq 'pass' -and $_.name -like 'APIM policy syntax*' }).Count -eq 1) -and (@($gFr.subChecks | Where-Object { $_.status -eq 'fail' -and $_.name -like 'azd provision*' -and $_.detail -match "step 8 of 9 \('deploy the generated MCP policies" -and $_.detail -match 'missing a closing' }).Count -eq 1) -and ($gFr.routeOnFailure -match 'hooks: postprovision'))
Remove-Item (Join-Path $tmp 'out/results/GS-01.json'), (Join-Path $tmp 'out/results/GS-01.previous.json'), (Join-Path $tmp 'out/evidence/whatif-first.json'), (Join-Path $tmp 'out/evidence/arm-validate.json'), (Join-Path $tmp 'out/evidence/whatif-guardrails.json'), (Join-Path $tmp 'out/evidence/apim-policy-check.json'), (Join-Path $tmp 'out/evidence/azd-provision.json') -ErrorAction SilentlyContinue
Assert 'DEV-056: the Provision phase writes the failed record through Write-SkelProvisionFailure (not the single-sub-check record) and Invoke-SkelProvision records the hook failure' (($runSrc -match 'Write-SkelProvisionFailure -Message \$_\.Exception\.Message') -and ($runSrc -notmatch "New-SubCheck -Name 'azd provision' -Status 'fail'") -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw) -match 'Get-SkelHookFailure -Lines \$r\.Lines'))
# ---- DEV-068: a failed preprovision hook (WhatIf phase, Gate A) writes GS-01 `fail` with the hook, the step and the error. An earlier run: the hook threw on a fresh estate and GS-01 stayed `not-run`.
$ppLog = @('== azd hook: preprovision ==',
    '  will  : create or update app registrations tf-workbench-demo, tf-agent-tools-demo, tf-platform-demo (marker cs22-demo:tskel; no secret, no Graph application permission)',
    '  will  : write ENTRA_* values to the azd environment',
    '  will  : write AZURE_PRINCIPAL_ID and AZURE_PRINCIPAL_TYPE of the signed-in deployment principal (Interactive mode) to the azd environment (the Bicep operator role assignments use them)',
    '  will  : skip persona users (azd env set DEMO_CREATE_USERS true to create them)',
    '  will  : compute APIM_KILLSWITCH_READY and OPS_RUNNER_EXISTS from the live estate',
    '  will  : ensure FOUNDRY_NAME_SALT (Foundry account aif-cs22demo-tskel-<salt>; generated once per estate, DEV-062)',
    '  will  : create or adopt resource group rg-cs22demo-tskel-sdc (demo + tenant governance opt-out tags) and the estate ACR (Demo/infra/bootstrap/acr-bootstrap.bicep), import the pinned ClamAV image by digest and verify it (DEV-065)', '',
    '[10:00:01] azd values AZURE_PRINCIPAL_ID = 11111111-1111-1111-1111-111111111111, AZURE_PRINCIPAL_TYPE = User (the deployment principal is a User).',
    '[10:00:05] Created app registration tf-workbench-demo (a1).', '[10:00:09] Created app registration tf-agent-tools-demo (a2).', '[10:00:13] Created app registration tf-platform-demo (a3).',
    '[10:00:14] azd value ENTRA_WORKBENCH_CLIENT_ID = a1', '[10:00:14] azd value ENTRA_WORKBENCH_APP_ID_URI = api://tf-workbench-demo', '[10:00:14] azd value ENTRA_PLATFORM_CLIENT_ID = a3', '[10:00:14] azd value ENTRA_PLATFORM_APP_ID_URI = api://tf-platform-demo',
    '[10:00:14] azd value ENTRA_TOOLS_CLIENT_ID = a2', '[10:00:14] azd value ENTRA_TOOLS_APP_ID_URI = api://tf-agent-tools-demo')
$ppErr = "The property 'Count' cannot be found on this object. Verify that the property exists."
$ppHf = Get-SkelHookExceptionFailure -Hook 'preprovision' -Message $ppErr -Lines $ppLog
Assert 'DEV-068 Get-SkelHookExceptionFailure: an in-process preprovision failure names the hook, the failing step in EXECUTION order (the salt, plan line 6 of 7: the principal values, the three apps and the six ENTRA_* values are finished; persona users are not planned), the last finished step and the error' (($ppHf.hook -eq 'preprovision') -and ($ppHf.stepNumber -eq 6) -and ($ppHf.plannedSteps -eq 7) -and ($ppHf.step -match '^ensure FOUNDRY_NAME_SALT') -and ($ppHf.lastFinished -match '^azd value ENTRA_TOOLS_APP_ID_URI') -and ($ppHf.error -like "*property 'Count' cannot be found*") -and ((Format-SkelHookFailure -Failure $ppHf) -match "hook 'preprovision' failed \(exit 1\) at step 6 of 7 \('ensure FOUNDRY_NAME_SALT"))
$ppSteps = @{
    'only the principal values finished: the apps are next'           = @(@('azd values AZURE_PRINCIPAL_ID = x'), '^create or update app registrations')
    'two of three apps finished: still the apps (not the ENTRA values)' = @(@('Created app registration a', 'Created app registration b'), '^create or update app registrations')
    'salt finished: the group, ACR and ClamAV step is next'            = @(@('azd values AZURE_PRINCIPAL_ID = x', 'Created app registration a', 'Created app registration b', 'Created app registration c', 'azd value ENTRA_A_B = 1', 'azd value ENTRA_C_D = 1', 'azd value ENTRA_E_F = 1', 'azd value ENTRA_G_H = 1', 'azd value ENTRA_I_J = 1', 'azd value ENTRA_K_L = 1', 'azd value FOUNDRY_NAME_SALT = abc123'), '^create or adopt resource group')
    'ClamAV done: the flags are next'                                  = @(@('azd value FOUNDRY_NAME_SALT = abc123', 'ClamAV clamav/clamav@sha256:x imported in acr (registry deployed)'), '^compute APIM_KILLSWITCH_READY')
}
$ppPlan = @($ppLog | Where-Object { $_ -match '^\s*will\s*:' } | ForEach-Object { ([regex]::Match($_, '^\s*will\s*:\s*(.+)$')).Groups[1].Value.Trim() })
foreach ($k in $ppSteps.Keys) {
    $got = Get-SkelPreprovisionStep -Plan $ppPlan -Finished $ppSteps[$k][0]
    Assert "DEV-068 Get-SkelPreprovisionStep: $k" ($got.step -match $ppSteps[$k][1]) "-> '$($got.step)'"
}
Assert 'DEV-068 Get-SkelPreprovisionStep: no plan line printed is step 0 (nothing to name); persona users are named when they are planned and the ENTRA values are finished' ((Get-SkelPreprovisionStep -Plan @() -Finished @()).stepNumber -eq 0 -and ((Get-SkelPreprovisionStep -Plan @('create or update app registrations x', 'write ENTRA_* values', 'create or update the 11 persona users (passwords shown once)', 'ensure FOUNDRY_NAME_SALT y') -Finished @('Created app registration a', 'Created app registration b', 'Created app registration c', 'azd value ENTRA_A = 1', 'azd value ENTRA_B = 1', 'azd value ENTRA_C = 1', 'azd value ENTRA_D = 1', 'azd value ENTRA_E = 1', 'azd value ENTRA_F = 1')).step -match '^create or update the 11 persona users'))
Assert 'DEV-068 Get-SkelHookExceptionFailure: a failure before the plan is printed (no lines) still names the hook and the error; an ARM error body gives the deepest ARM message' (((Get-SkelHookExceptionFailure -Hook 'preprovision' -Message 'azd environment value NOTIFY_EMAIL is missing.' -Lines @()).error -match 'NOTIFY_EMAIL is missing') -and ((Get-SkelHookExceptionFailure -Hook 'preprovision' -Message 'az deployment sub create failed (exit 1): ERROR: {"status":"Failed","error":{"code":"DeploymentFailed","message":"At least one resource deployment operation failed","details":[{"code":"InvalidTemplate","message":"The registry name is already taken"}]}}' -Lines $ppLog).error -match 'registry name is already taken'))
$null = Write-SkelEvidence -Name 'whatif-first' -Object @{ changeCount = 198; noiseCount = 0; unexplainedCount = 0 }   # a first what-if of an EARLIER run must not pose as this run's
$null = Write-SkelPreprovisionFailure -Message $ppErr -Lines $ppLog
$g9 = Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')
Assert 'DEV-068: a failed preprovision writes GS-01 fail with the first what-if BLOCKED (an earlier run''s whatif-first.json is not read) and a failed preprovision sub-check that names the hook, step 6 of 7 (the salt) and the error' (($g9.status -eq 'fail') -and (@($g9.subChecks).Count -eq 2) -and (@($g9.subChecks | Where-Object { $_.status -eq 'blocked' -and $_.name -like 'first what-if*' }).Count -eq 1) -and (@($g9.subChecks | Where-Object { $_.status -eq 'fail' -and $_.name -like 'preprovision hook completed*' -and $_.detail -match "hook 'preprovision' failed \(exit 1\) at step 6 of 7 \('ensure FOUNDRY_NAME_SALT" -and $_.detail -match "property 'Count' cannot be found" }).Count -eq 1) -and ($g9.routeOnFailure -match 'hook: preprovision'))
Remove-Item (Join-Path $tmp 'out/results/GS-01.json'), (Join-Path $tmp 'out/results/GS-01.previous.json'), (Join-Path $tmp 'out/evidence/whatif-first.json') -ErrorAction SilentlyContinue
# the same through the in-process runner: a hook script that prints its plan and throws; the exception goes on unchanged (the run stops as before), the record is written first
$ppHook = Join-Path $tmp 'fake-preprovision.ps1'
Set-Content -Path $ppHook -Encoding utf8 -Value @'
[CmdletBinding()]
param([string]$EnvironmentName)
Write-Host '== azd hook: preprovision =='
Write-Host '  will  : create or update app registrations tf-workbench-demo, tf-agent-tools-demo, tf-platform-demo'
Write-Host '  will  : write ENTRA_* values to the azd environment'
Write-Host '  will  : ensure FOUNDRY_NAME_SALT (Foundry account aif-cs22demo-tskel-<salt>)'
Write-Host '[10:00:05] Created app registration tf-workbench-demo (a1).'
throw "Creating application 'tf-agent-tools-demo' failed: boom"
'@
$ppThrown = Throws { Invoke-SkelPreprovision -Environment 'tskel' -HookScript $ppHook 6>$null }
$g9b = Read-SkelJson (Join-Path $tmp 'out/results/GS-01.json')
Assert 'DEV-068 Invoke-SkelPreprovision: a throwing hook writes GS-01 fail (hook, step 1 of 3 = the apps, error) and the ORIGINAL exception goes on unchanged' (($ppThrown -eq "Creating application 'tf-agent-tools-demo' failed: boom") -and ($g9b.status -eq 'fail') -and (@($g9b.subChecks | Where-Object { $_.status -eq 'fail' -and $_.detail -match "step 1 of 3 \('create or update app registrations" -and $_.detail -match 'failed: boom' }).Count -eq 1))
Remove-Item (Join-Path $tmp 'out/results/GS-01.json'), (Join-Path $tmp 'out/results/GS-01.previous.json') -ErrorAction SilentlyContinue
$okHook = Join-Path $tmp 'ok-preprovision.ps1'
Set-Content -Path $okHook -Encoding utf8 -Value @'
[CmdletBinding()]
param([string]$EnvironmentName)
Write-Host '== azd hook: preprovision =='
Write-Host '[10:00:05] preprovision done.'
'@
$okThrown = Throws { Invoke-SkelPreprovision -Environment 'tskel' -HookScript $okHook 6>$null }
Assert 'DEV-068 Invoke-SkelPreprovision: a hook that succeeds writes no GS-01 record and throws nothing' (($null -eq $okThrown) -and -not (Test-Path (Join-Path $tmp 'out/results/GS-01.json')))
$runSrc9 = Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw
Assert 'DEV-068: the WhatIf phase runs the preprovision hook through Invoke-SkelPreprovision (a failure writes GS-01 fail) and no longer calls the hook script bare' (($runSrc9 -match 'Invoke-SkelPreprovision -Environment \$EnvironmentName') -and ($runSrc9 -notmatch "&\s*\(Join-Path \`$PSScriptRoot '\.\./hooks/preprovision\.ps1'\)") -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw) -match 'InformationVariable info'))
# DEV-055: no module is assumed skipped any more (foundry-rai is previewed at Template level); every skipped module is unexpected, the gate summary has no "expected:" line, and the Gate A text no longer says RAI cannot be previewed
$dgx = Get-WhatIfDiagnostics -Result @{ diagnostics = @(@{ code = 'NestedDeploymentShortCircuited'; level = 'Warning'; target = 'foundry-rai'; message = 'x' }, @{ code = 'NestedDeploymentShortCircuited'; level = 'Warning'; target = 'sql'; message = 'x' }) }
$exx = Get-WhatIfExpectedSkippedModules -Diagnostics $dgx
Assert 'DEV-055: the expected-skip list is empty: foundry-rai is NOT assumed skipped (if it ever is, it is reported as unexpected, never silently accepted); the gate summary has no "expected:" line' ((@($exx.expected).Count -eq 0) -and (($exx.unexpected -join ',') -eq 'foundry-rai,sql') -and (@(Format-WhatIfSummary -WhatIf @{ Rows = @(); Diagnostics = $dgx } | Where-Object { $_ -match '^expected: module' }).Count -eq 0) -and (@(Format-WhatIfSummary -WhatIf @{ Rows = @(); Diagnostics = $dgx } | Where-Object { $_ -match 'NOT evaluated and are NOT reviewed' -and $_ -match 'foundry-rai' }).Count -eq 1))
Assert 'DEV-055: the Gate A text no longer says the what-if cannot preview foundry-rai and names the Template validation level' (($runSrc -notmatch 'cannot preview the foundry-rai') -and ($runSrc -match '--validation-level Template'))
Assert 'DEV-055: only argument or format errors of az trigger the second what-if form; a resource-provider error does not' ((Test-WhatIfArgumentError -Text 'az: error: unrecognized arguments: --foo') -and (Test-WhatIfArgumentError -Text 'ERROR: the following arguments are required: --template-file') -and (Test-WhatIfArgumentError -Text 'ERROR: Unable to parse main.bicepparam') -and -not (Test-WhatIfArgumentError -Text '{"code":"InvalidTemplateDeployment","message":"Resource has invalid blocklist reference","target":"Microsoft.CognitiveServices/accounts (2025-06-01)"}') -and -not (Test-WhatIfArgumentError -Text '') -and -not (Test-WhatIfArgumentError -Text 'AuthorizationFailed'))
$rp = @(@{ name = 'rai-tf-strict'; properties = @{ customBlocklists = @() } }, @{ name = 'rai-tf-strict-outbound'; properties = @{ customBlocklists = @(@{ blocklistName = 'bl-tipping-off'; blocking = $true; source = 'Completion' }) } })
$rd = @(@{ name = 'gpt-51-general'; sku = @{ name = 'GlobalStandard'; capacity = 500 }; properties = @{ raiPolicyName = 'rai-tf-strict'; model = @{ format = 'OpenAI'; name = 'gpt-5.1'; version = '2025-11-13' } } }, @{ name = 'gpt-51-exam'; sku = @{ name = 'GlobalStandard'; capacity = 250 }; properties = @{ raiPolicyName = 'rai-tf-strict-outbound'; model = @{ format = 'OpenAI'; name = 'gpt-5.1'; version = '2025-11-13' } } })
$raiOk = @(Get-FoundryRaiSubChecks -Policies $rp -Deployments $rd)
$raiBad = @(Get-FoundryRaiSubChecks -Policies @($rp[0], @{ name = 'rai-tf-strict-outbound'; properties = @{ customBlocklists = @() } }) -Deployments @($rd[0], @{ name = 'gpt-51-exam'; sku = @{ name = 'GlobalStandard'; capacity = 50 }; properties = @{ raiPolicyName = 'rai-tf-strict'; model = @{ format = 'OpenAI'; name = 'gpt-5.1'; version = '2025-11-13' } } }))
$raiGone = @(Get-FoundryRaiSubChecks -Policies @() -Deployments @())
$raiBlk = @(Get-FoundryRaiSubChecks -Policies $null -Deployments $null)
Assert 'live Foundry RAI sub-checks: both policies, the blocklist reference and both deployments (policy, GlobalStandard, capacity 500 general / 250 exam) pass on the expected estate' (($raiOk.Count -eq 5) -and (@($raiOk | Where-Object { $_.status -ne 'pass' }).Count -eq 0))
Assert 'live Foundry RAI sub-checks: a missing blocklist reference, a wrong capacity or policy and absent resources fail; an unreadable account is blocked, never a pass' ((@($raiBad | Where-Object { $_.status -eq 'fail' }).Count -eq 2) -and (@($raiGone | Where-Object { $_.status -eq 'fail' }).Count -eq 4) -and (@($raiBlk | Where-Object { $_.status -eq 'blocked' }).Count -eq 4) -and (@($raiBlk | Where-Object { $_.status -eq 'pass' }).Count -eq 0) -and (@(Get-FoundryRaiSubChecks -Policies $rp -Deployments $rd -CapacityGeneral 100 | Where-Object { $_.status -eq 'fail' }).Count -eq 1))
$rdOld = @(@{ name = 'gpt-51-general'; sku = @{ name = 'GlobalStandard'; capacity = 500 }; properties = @{ raiPolicyName = 'rai-tf-strict'; model = @{ format = 'OpenAI'; name = 'gpt-6-sol'; version = '2026-09-22' } } }, $rd[1])
$rdLeft = @($rd + @(@{ name = 'gpt-6-sol-general'; sku = @{ name = 'GlobalStandard'; capacity = 750 }; properties = @{ raiPolicyName = 'rai-tf-strict'; model = @{ format = 'OpenAI'; name = 'gpt-6-sol'; version = '2026-09-22' } } }))
Assert 'DEV-094/DEV-095: a deployment with the expected name but another model or version fails; a leftover GPT-6-sol deployment of the rolled-back trial next to the GPT-5.1 ones is ignored (the deployer deletes it after the GPT-5.1 smoke)' ((@(Get-FoundryRaiSubChecks -Policies $rp -Deployments $rdOld | Where-Object { $_.status -eq 'fail' }).Count -eq 1) -and (@(Get-FoundryRaiSubChecks -Policies $rp -Deployments $rdLeft | Where-Object { $_.status -ne 'pass' }).Count -eq 0) -and (@(Get-FoundryRaiSubChecks -Policies $rp -Deployments $rdLeft).Count -eq 5))
Assert 'teardown: attempts are read from the postdown line; verify-teardown rows become sub-checks' (((Get-DeleteAttemptsFromLog -Lines @('x', '[10:00:00] Resource group rg : Deleted after 3 delete attempt(s).')) -eq 3) -and ($null -eq (Get-DeleteAttemptsFromLog -Lines @('x'))))
$vt = @{ ok = $true; summary = @{ pass = 3; fail = 0; warn = 1; skipped = 1 }; rows = @(@{ item = '1'; title = 'APIM'; status = 'pass'; detail = '' }, @{ item = '2'; title = 'LA'; status = 'warn'; detail = 'soft' }, @{ item = '3'; title = 'skip'; status = 'skipped' }) }
$vs = @(Get-VerifyTeardownSubChecks -Report $vt)
Assert 'verify-teardown: pass rows pass, warn is informational, skipped dropped, summary passes' ((@($vs | Where-Object { $_.status -eq 'fail' }).Count -eq 0) -and ($vs.Count -eq 3))
Assert 'verify-teardown: a failing row or a missing report is not a pass' ((@(Get-VerifyTeardownSubChecks -Report @{ ok = $false; summary = @{ fail = 1 }; rows = @(@{ item = '4'; title = 'x'; status = 'fail'; detail = 'residue' }) } | Where-Object { $_.status -eq 'fail' }).Count -eq 2) -and ((@(Get-VerifyTeardownSubChecks -Report $null))[0].status -eq 'blocked'))
$cases = Get-AuthMatrixCases
Assert 'auth matrix: unauthenticated cases expect 401, wrong-caller cases 403, health 200; routes of the three skeleton apps' ((@($cases | Where-Object { $_.identity -eq 'none' -and $_.method -eq 'POST' } | Where-Object { $_.expect -ne 401 }).Count -eq 0) -and (@($cases | Where-Object { $_.identity -ne 'none' } | Where-Object { $_.expect -ne 403 }).Count -eq 0) -and (@($cases | Where-Object { $_.url -match 'healthz' -and $_.expect -eq 200 }).Count -eq 2))
Assert 'egress targets: Entra always, Foundry and ACS when the azd values exist' ((@(Get-EgressTargets).name -contains 'entra'))
Assert 'gateway row summary separates APIM-answered rows (no backend code) from backend answers' ((Get-GatewayRowSummary -Rows @((Row 403 $null), (Row 403 403), (Row 200 200)))['403'].byApim -eq 1)
Assert 'extraction envelope carries a lease-less reference' ((Get-SkelExtractionEnvelope -Ref 'GS-X-1' | ConvertFrom-Json).presentation_ref -eq 'GS-X-1')
$env:FOUNDRY_ACCOUNT_NAME = 'acct-x'; $env:FOUNDRY_PROJECTS = '{"examination":{"name":"proj-tf-examination","endpoint":"https://acct-x.services.ai.azure.com/api/projects/proj-tf-examination","principalId":"55555555-5555-5555-5555-555555555555"},"extraction":{"name":"proj-tf-extraction","endpoint":"https://acct-x.services.ai.azure.com/api/projects/proj-tf-extraction","principalId":"66666666-6666-6666-6666-666666666666"}}'
$env:APIM_MCP_ENDPOINTS = '{"mcp-tf-extraction":"https://apim-x.azure-api.net/mcp-tf-extraction/mcp"}'
$bc = New-SkelBConfig -Environment 'tskel'
Assert 'project B config: throwaway agent in the examination project, bound to the EXTRACTION endpoint, account id in the group' (($bc.projectName -eq 'proj-tf-examination') -and ($bc.serverUrl -match '/mcp-tf-extraction/mcp$') -and ($bc.accountId -match '/resourceGroups/rg-cs22demo-tskel-sdc/providers/Microsoft.CognitiveServices/accounts/acct-x$') -and ($bc.connection -eq 'conn-skeleton-b-extraction') -and ($bc.agent -eq 'skeleton-agent-b'))
Assert 'agent calls address the project of the agent (extraction)' ((Get-SkelProjectEndpoint -Agent 'extraction') -match 'proj-tf-extraction$')

# ---- DEMO_AUTH_MODE=Spn: preflight context row, principal env, harness switch ------------------------------------------------------
function Get-SkelToolRows { return @([ordered]@{ tool = 'az'; minimum = '2.60.0'; found = '2.93.0'; ok = $true; why = 'test' }) }
function Connect-DemoContext { param([switch]$NoLogin) return [pscustomobject]@{ id = $script:DemoConst.SubscriptionId; tenantId = $script:DemoConst.TenantId } }
$origInitPy = ${function:Initialize-HookPython}
function Initialize-HookPython { return 'python-test' }   # the managed venv is created by the real function (see the earlier revision block); no venv, pip or network here
$savedMode = $env:DEMO_AUTH_MODE
$env:DEMO_AUTH_MODE = 'Spn'
function Get-DemoOperator { return @{ oid = '99999999-8888-7777-6666-555555555555'; upn = 'spn:11111111-2222-3333-4444-555555555555'; principalType = 'ServicePrincipal'; appId = '11111111-2222-3333-4444-555555555555'; displayName = 'x' } }
$pf = Invoke-SkelPreflight -Environment 'tskel' -SkipProviders
$pfRow = @($pf.subChecks | Where-Object { $_.name -like 'context:*' -and $_.name -ne 'context:tenant' -and $_.name -ne 'context:subscription' })
Assert 'Spn preflight: the context row is the deployment principal (service principal, certificate, no MFA), not an interactive operator' (($pfRow.Count -eq 1) -and ($pfRow[0].name -eq 'context:deployment-principal') -and ($pfRow[0].status -eq 'pass') -and ($pfRow[0].evidence.principalType -eq 'ServicePrincipal') -and ($pfRow[0].evidence.authMode -eq 'Spn'))
$env:DEMO_AUTH_MODE = 'Interactive'
function Get-DemoOperator { return @{ oid = 'user-oid'; upn = 'op@x'; principalType = 'User'; appId = ''; displayName = 'Op' } }
$pf2 = Invoke-SkelPreflight -Environment 'tskel' -SkipProviders
Assert 'Interactive preflight keeps the context:interactive-operator row (unchanged name)' (@($pf2.subChecks | Where-Object { $_.name -eq 'context:interactive-operator' -and $_.status -eq 'pass' }).Count -eq 1)
$pyRow = @($pf2.subChecks | Where-Object { $_.name -eq 'python:hook-packages' })
Assert 'DEV-021: the preflight creates / verifies the managed hook venv (PyYAML, requests) and records a pass row' (($pyRow.Count -eq 1) -and ($pyRow[0].status -eq 'pass') -and ($pyRow[0].evidence.python -eq 'python-test') -and ($pyRow[0].evidence.modules -contains 'yaml'))
function Initialize-HookPython { throw "The hook venv cannot import: yaml. Delete Demo/.build/agents-venv and run again." }
$pf3 = Invoke-SkelPreflight -Environment 'tskel' -SkipProviders
Assert 'DEV-021: a hook venv without PyYAML fails the preflight BEFORE anything is created (the earlier-run predeploy crash)' (@($pf3.subChecks | Where-Object { $_.name -eq 'python:hook-packages' -and $_.status -eq 'fail' -and $_.detail -match 'yaml' }).Count -eq 1)
${function:Initialize-HookPython} = $origInitPy
$runSrc = Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw
Assert 'Run-Skeleton: -AuthMode selects DEMO_AUTH_MODE and Spn signs az AND azd in with the certificate' (($runSrc -match "\[ValidateSet\('', 'Interactive', 'Spn'\)\]\[string\]\`$AuthMode") -and ($runSrc -match 'DEMO_AUTH_MODE = \$AuthMode') -and ($runSrc -match 'Connect-DemoSpn -Azd'))
$provSrc = Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw
Assert 'what-if sets AZURE_PRINCIPAL_ID and AZURE_PRINCIPAL_TYPE from the signed-in principal (never a fixed User)' (($provSrc -match 'Sync-DemoPrincipalEnv -Principal \(Get-DemoOperator\)') -and ($provSrc -notmatch "AZURE_PRINCIPAL_TYPE = 'User'"))

# ======================================================================================================================
# DEV-009, DEV-013, DEV-015, the raiblocklistitems rule, GS-09 with a temporary data role
# ======================================================================================================================
# ---- DEV-009: an azd environment that already exists still gets the required values -------------------------------------------------------------------
$origSetAzd = ${function:Set-AzdEnvValue}
$script:azdKnown = '[{"Name":"skel","IsDefault":false}]'; $script:azdCalls = [System.Collections.Generic.List[string]]::new(); $script:setCalls = [ordered]@{}
function azd { $script:azdCalls.Add((@($args | ForEach-Object { $_ }) -join ' ')); $global:LASTEXITCODE = 0; if (@($args)[0] -eq 'env' -and @($args)[1] -eq 'list') { return $script:azdKnown } }
function Set-AzdEnvValue { param($Name, $Value, $Environment) $script:setCalls[$Name] = $Value }
$null = Initialize-SkelEnv -Environment 'skel' -NotifyEmail 'a@b.co' 6>$null
Assert 'DEV-009: an EXISTING azd environment is selected AND gets AZURE_SUBSCRIPTION_ID, AZURE_LOCATION and AZURE_ENV_NAME' (($script:azdCalls -contains 'env select skel') -and (@($script:azdCalls | Where-Object { $_ -like 'env new*' }).Count -eq 0) -and ($script:setCalls['AZURE_SUBSCRIPTION_ID'] -eq $script:DemoConst.SubscriptionId) -and ($script:setCalls['AZURE_LOCATION'] -eq $script:DemoConst.Location) -and ($script:setCalls['AZURE_ENV_NAME'] -eq 'skel'))
Assert 'DEV-009: the skeleton values are written as well' (($script:setCalls['DEMO_AGENTS'] -eq 'extraction') -and ($script:setCalls['NOTIFY_EMAIL'] -eq 'a@b.co'))
$script:azdKnown = '[]'; $script:azdCalls.Clear(); $script:setCalls = [ordered]@{}
$null = Initialize-SkelEnv -Environment 'skel' -NotifyEmail 'a@b.co' 6>$null
Assert 'DEV-009: a NEW azd environment is created and gets the same values' ((@($script:azdCalls | Where-Object { $_ -like 'env new skel*' }).Count -eq 1) -and ($script:setCalls['AZURE_SUBSCRIPTION_ID'] -eq $script:DemoConst.SubscriptionId) -and ($script:setCalls['AZURE_LOCATION'] -eq $script:DemoConst.Location))
Remove-Item Function:\azd -ErrorAction SilentlyContinue; ${function:Set-AzdEnvValue} = $origSetAzd

# ---- stale `*_EXISTS` flags of a torn-down estate are reset when the resource group does not exist ----------------------------------------------------
$staleEnv = @('AZURE_ENV_NAME="skel"', 'OPS_RUNNER_EXISTS="true"', 'SERVICE_WORKFLOW_RESOURCE_EXISTS="true"', 'SERVICE_DOCS_SERVICE_RESOURCE_EXISTS=true', 'SERVICE_APPROVAL_SERVICE_RESOURCE_EXISTS="false"', 'CLAMAV_IMAGE_DIGEST="sha256:abc"', 'MODEL_CAPACITY_GENERAL="50"')
Assert 'fresh estate: OPS_RUNNER_EXISTS and every SERVICE_*_RESOURCE_EXISTS that is true are listed (quoted or not); false values and other keys are not' ((((Get-SkelStaleExistsFlags -Lines $staleEnv -ResourceGroupExists $false) -join ',') -eq 'OPS_RUNNER_EXISTS,SERVICE_DOCS_SERVICE_RESOURCE_EXISTS,SERVICE_WORKFLOW_RESOURCE_EXISTS') -and (@(Get-SkelStaleExistsFlags -Lines $staleEnv -ResourceGroupExists $true).Count -eq 0))
$origSetAzd2 = ${function:Set-AzdEnvValue}
$script:setCalls = [ordered]@{}; $script:staleLines = $staleEnv
function azd { $global:LASTEXITCODE = 0; if (@($args)[0] -eq 'env' -and @($args)[1] -eq 'get-values') { return $script:staleLines }; if (@($args)[0] -eq 'env' -and @($args)[1] -eq 'list') { return '[{"Name":"skel","IsDefault":false}]' } }
function Set-AzdEnvValue { param($Name, $Value, $Environment) $script:setCalls[$Name] = $Value }
$rst = @(Reset-SkelExistsFlags -Environment 'skel' -ResourceGroupExists $false 6>$null)
Assert 'Reset-SkelExistsFlags sets exactly the stale flags to false' (($rst.Count -eq 3) -and ($script:setCalls['OPS_RUNNER_EXISTS'] -eq 'false') -and ($script:setCalls['SERVICE_WORKFLOW_RESOURCE_EXISTS'] -eq 'false') -and ($script:setCalls['SERVICE_DOCS_SERVICE_RESOURCE_EXISTS'] -eq 'false') -and -not $script:setCalls.Contains('SERVICE_APPROVAL_SERVICE_RESOURCE_EXISTS') -and -not $script:setCalls.Contains('CLAMAV_IMAGE_DIGEST'))
$script:setCalls = [ordered]@{}
$null = Initialize-SkelEnv -Environment 'skel' -NotifyEmail 'a@b.co' -ResourceGroupExists $true 6>$null
Assert 'Env phase, resource group EXISTS: no flag is touched, and an old MODEL_CAPACITY value is overwritten with the 500 general / 250 exam defaults' (-not $script:setCalls.Contains('OPS_RUNNER_EXISTS') -and ($script:setCalls['MODEL_CAPACITY_GENERAL'] -eq '500') -and ($script:setCalls['MODEL_CAPACITY_EXAM'] -eq '250'))
$script:setCalls = [ordered]@{}
$null = Initialize-SkelEnv -Environment 'skel' -NotifyEmail 'a@b.co' -ResourceGroupExists $false 6>$null
Assert 'Env phase, resource group does NOT exist: OPS_RUNNER_EXISTS and the SERVICE_*_RESOURCE_EXISTS flags are reset to false' (($script:setCalls['OPS_RUNNER_EXISTS'] -eq 'false') -and ($script:setCalls['SERVICE_WORKFLOW_RESOURCE_EXISTS'] -eq 'false'))
Assert 'the Run-Skeleton Env phase passes the resource group existence to Initialize-SkelEnv' ((Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw) -match 'Initialize-SkelEnv -Environment \$EnvironmentName -NotifyEmail \$NotifyEmail -ResourceGroupExists \(Get-DemoResourceGroupExists')
Remove-Item Function:\azd -ErrorAction SilentlyContinue; ${function:Set-AzdEnvValue} = $origSetAzd2

# ---- DEV-015: guardrail rows absent from the what-if output are recorded, not dropped -----------------------------------------------------------------
$chAbs = @(
    [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/s/databases/d'; changeType = 'Create'; after = [pscustomobject]@{ sku = [pscustomobject]@{ capacity = 2 }; properties = [pscustomobject]@{ autoPauseDelay = 60 } } }
    [pscustomobject]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.DurableTask/schedulers/dts'; changeType = 'Create'; after = [pscustomobject]@{ properties = [pscustomobject]@{} } }
)
$ga = @(Test-WhatIfGuardrails -Changes $chAbs)
$minRow = @($ga | Where-Object { $_.name -eq 'whatif:K1 SQL minimum vCore 0.5' })
$dtsRow = @($ga | Where-Object { $_.name -eq 'whatif:K2 DTS SKU Consumption' })
Assert 'DEV-015: K1 minimum vCore absent from the what-if payload is recorded as absent with its reason (it used to vanish)' (($minRow.Count -eq 1) -and ($minRow[0].status -eq 'info') -and ($minRow[0].evidence.result -eq 'absent') -and ($minRow[0].detail -match '^absent: ') -and ($minRow[0].evidence.reason -match 'minCapacity'))
Assert 'DEV-015: K2 DTS SKU absent is recorded too; present values still pass (K1 capacity 2, auto-pause 60)' (($dtsRow.Count -eq 1) -and ($dtsRow[0].evidence.result -eq 'absent') -and (@($ga | Where-Object { $_.name -like '*K1 SQL maximum*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($ga | Where-Object { $_.name -like '*auto-pause*' -and $_.status -eq 'pass' }).Count -eq 1))
Assert 'DEV-015: every guardrail row has at least one sub-check (nothing dropped silently)' (@((Get-WhatIfGuardrailTable) | Where-Object { $n = $_.name; @($ga | Where-Object { $_.name -eq "whatif:$n" }).Count -eq 0 }).Count -eq 0)

# ---- known-noise rule N09: the blocklist items are no longer in the template, so no rule covers them ---------------------------------------------
$rulesNow = Get-WhatIfNoiseRules
$itemType = 'microsoft.cognitiveservices/accounts/raiblocklists/raiblocklistitems'
Assert 'N09 no longer matches raiblocklistitems (items are created by postprovision step 0 and never appear in the what-if)' ((@($rulesNow | Where-Object { $itemType -match $_.type -and $_.id -ne 'N02' }).Count -eq 0) -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw) -notmatch 'raiblocklistitems\)\?'))
$cN9 = Get-WhatIfClassification -Rows @(
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/a/raiPolicies/p'; type = 'microsoft.cognitiveservices/accounts/raipolicies'; changeType = 'Modify'; paths = @('properties.contentFilters[0].enabled') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/a/raiBlocklists/bl'; type = 'microsoft.cognitiveservices/accounts/raiblocklists'; changeType = 'Modify'; paths = @('properties.description') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/a/raiBlocklists/bl/raiBlocklistItems/t1'; type = $itemType; changeType = 'Modify'; paths = @('properties.isRegex') })
Assert 'N09: policy and blocklist echoes stay noise; a blocklist ITEM change is now unexplained' (($cN9.noise.Count -eq 2) -and ($cN9.unexplained.Count -eq 1) -and ($cN9.unexplained[0].type -eq $itemType))

# ---- sub-check statuses: inconclusive and not-run are never a pass -----------------------------------------------------------------------------------
Assert 'Resolve-CheckStatus: fail > blocked > inconclusive > not-run > pass, info not counted' (((Resolve-CheckStatus @(@{ status = 'pass' }, @{ status = 'not-run' }, @{ status = 'inconclusive' })) -eq 'inconclusive') -and ((Resolve-CheckStatus @(@{ status = 'pass' }, @{ status = 'not-run' })) -eq 'not-run') -and ((Resolve-CheckStatus @(@{ status = 'inconclusive' }, @{ status = 'blocked' })) -eq 'blocked') -and ((Resolve-CheckStatus @(@{ status = 'inconclusive' }, @{ status = 'fail' })) -eq 'fail') -and ((Resolve-CheckStatus @(@{ status = 'pass' }, @{ status = 'info' })) -eq 'pass'))
$null = Write-CheckResult -Id 'GS-09' -SubChecks @((New-SubCheck -Name 'a' -Status 'pass'), (New-SubCheck -Name 'b' -Status 'inconclusive' -Detail 'no data role')) 6>$null
Assert 'an inconclusive check is recorded as inconclusive and keeps Gate GS at FAIL' (((Read-SkelJson (Join-Path $tmp 'out/results/GS-09.json')).status -eq 'inconclusive') -and ((Get-GateSummary).verdict -eq 'FAIL'))

# ---- GS-09: what a refusal proves --------------------------------------------------------------------------------------------------------------------
Assert 'refusal class, Blob: AuthorizationFailure is a network refusal, AuthorizationPermissionMismatch an RBAC refusal, 200 reachable, anything else not a proof' (((Get-SkelRefusalClass -Service blob -Status 403 -Code 'AuthorizationFailure') -eq 'network') -and ((Get-SkelRefusalClass -Service blob -Status 403 -Code 'AuthorizationPermissionMismatch') -eq 'rbac') -and ((Get-SkelRefusalClass -Service blob -Status 200) -eq 'reachable') -and ((Get-SkelRefusalClass -Service blob -Status 403 -Code 'Other') -eq 'other') -and ((Get-SkelRefusalClass -Service blob -Status -1) -eq 'other'))
Assert 'refusal class, Key Vault: ForbiddenByConnection (or the client-address text) is network, ForbiddenByRbac (or the caller text) is RBAC, 500 is not a proof' (((Get-SkelRefusalClass -Service keyvault -Status 403 -Code 'ForbiddenByConnection') -eq 'network') -and ((Get-SkelRefusalClass -Service keyvault -Status 403 -Code 'Forbidden' -Detail 'Client address is not authorized and caller is not a trusted service') -eq 'network') -and ((Get-SkelRefusalClass -Service keyvault -Status 403 -Code 'ForbiddenByRbac') -eq 'rbac') -and ((Get-SkelRefusalClass -Service keyvault -Status 403 -Code 'Forbidden' -Detail 'Caller is not authorized to perform action on resource.') -eq 'rbac') -and ((Get-SkelRefusalClass -Service keyvault -Status 500) -eq 'other'))
function Start-SkelPause { param([double]$Seconds) $script:pauses += $Seconds }
$script:pauses = @(); $script:probeN = 0
$wn = Wait-SkelRefusal -Service blob -Probe { $script:probeN++; @{ status = 403; code = $(if ($script:probeN -le 3) { 'AuthorizationPermissionMismatch' } else { 'AuthorizationFailure' }); detail = '' } } -TimeoutSeconds 600 -IntervalSeconds 20
Assert 'the role wait polls while the answer is an RBAC refusal and stops at the first network refusal (3 pauses of 20 s)' (($wn.class -eq 'network') -and ($wn.tries -eq 4) -and ($wn.waitedSeconds -eq 60) -and ($script:pauses.Count -eq 3))
$script:pauses = @()
$wr = Wait-SkelRefusal -Service keyvault -Probe { @{ status = 403; code = 'ForbiddenByRbac'; detail = '' } } -TimeoutSeconds 100 -IntervalSeconds 20
Assert 'the role wait is capped: a role that never takes effect ends as rbac after the cap, never as a pass' (($wr.class -eq 'rbac') -and ($wr.waitedSeconds -eq 100) -and ($wr.tries -eq 6))

# ---- GS-09: the data role plan (scopes, names, least privilege) ------------------------------------------------------------------------------
$prin = @{ oid = '99999999-8888-7777-6666-555555555555'; principalType = 'ServicePrincipal' }
$pl = Get-SkelDataRolePlan -Principal $prin -ResourceGroup 'rg-x' -StorageAccount 'stdatax' -KeyVaultUri 'https://kv-x.vault.azure.net/'
$pl2 = Get-SkelDataRolePlan -Principal $prin -ResourceGroup 'rg-x' -StorageAccount 'stdatax' -KeyVaultUri 'https://kv-x.vault.azure.net/'
$plU = Get-SkelDataRolePlan -Principal @{ oid = 'user-oid'; principalType = 'User' } -ResourceGroup 'rg-x' -StorageAccount 'stdatax' -KeyVaultUri 'https://kv-x.vault.azure.net/'
$ib = @($pl.items | Where-Object { $_.key -eq 'blob' })[0]; $ik = @($pl.items | Where-Object { $_.key -eq 'keyvault' })[0]
Assert 'data role plan: Storage Blob Data Reader on ONE container and Key Vault Crypto User on the vault, nothing wider' (($pl.items.Count -eq 2) -and ($ib.role -eq 'Storage Blob Data Reader') -and ($ib.roleId -eq '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1') -and ($ib.scope -match '/resourceGroups/rg-x/providers/Microsoft\.Storage/storageAccounts/stdatax/blobServices/default/containers/scenario-packs$') -and ($ik.role -eq 'Key Vault Crypto User') -and ($ik.roleId -eq '12338af0-0e69-4776-bea7-57ae8d297424') -and ($ik.scope -match '/providers/Microsoft\.KeyVault/vaults/kv-x$'))
Assert 'data role plan: deterministic assignment names, different per principal, and every name is a GUID' (($ib.name -eq @($pl2.items)[0].name) -and ($ib.name -ne @($plU.items)[0].name) -and ($ib.name -match '^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$') -and ($ib.name -ne $ik.name) -and ($pl.principalType -eq 'ServicePrincipal') -and ($plU.principalType -eq 'User'))
Assert 'data role plan: a missing storage account or vault simply has no item' ((@((Get-SkelDataRolePlan -Principal $prin -ResourceGroup 'rg-x' -StorageAccount '' -KeyVaultUri '').items).Count -eq 0))

# ---- GS-09: the full data-plane flow with az, ARM and REST mocked ------------------------------------------------------------------------------
function Reset-Gs09 {
    $script:seq = [System.Collections.Generic.List[string]]::new(); $script:ra = @{}; $script:putBodies = [System.Collections.Generic.List[object]]::new()
    $script:putMode = 'ok'; $script:delMode = 'ok'; $script:blobMode = '403'; $script:kvMode = 'rbac-twice'; $script:kvCalls = 0; $script:pauses = @()
}
function Get-DemoOperator { return @{ oid = '99999999-8888-7777-6666-555555555555'; upn = 'spn:x'; principalType = 'ServicePrincipal'; appId = 'x'; displayName = 'x' } }
function Invoke-Arm {
    param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    if ($IdPath -match '/providers/Microsoft\.Authorization/roleAssignments/') {
        $script:seq.Add("$Method-ra")
        switch ($Method) {
            'PUT' {
                if ($script:putMode -eq 'fail') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'AuthorizationFailed' } }
                if ($script:putMode -eq 'exists') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 409; Error = 'RoleAssignmentExists' } }
                $script:ra[$IdPath] = $Body; $script:putBodies.Add($Body); return [pscustomobject]@{ id = $IdPath }
            }
            'DELETE' {
                if ($script:delMode -eq 'fail') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 500; Error = 'InternalServerError' } }
                if ($script:ra.ContainsKey($IdPath)) { $script:ra.Remove($IdPath); return $null }
                return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'RoleAssignmentNotFound' }
            }
            'GET' { if ($script:ra.ContainsKey($IdPath)) { return [pscustomobject]@{ id = $IdPath } } return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'RoleAssignmentNotFound' } }
        }
    }
    return [pscustomobject]@{ properties = [pscustomobject]@{ publicNetworkAccess = 'Disabled' }; value = @() }
}
function Invoke-BearerRest {
    param($Method, $Url, $Token, $Resource, $Body, $Headers, $TimeoutSec)
    if ($Url -like '*blob.core.windows.net*') {
        $script:seq.Add('probe-blob')
        if ($script:blobMode -eq 'throw') { throw 'boom blob' }
        if ($script:blobMode -eq '200') { return @{ status = 200; body = $null; headers = @{} } }
        return @{ status = 403; body = $null; headers = @{ 'x-ms-error-code' = 'AuthorizationFailure' } }
    }
    if ($Url -like '*vault.azure.net*') {
        $script:seq.Add('probe-kv'); $script:kvCalls++
        $rbac = ($script:kvMode -eq 'rbac-forever') -or ($script:kvMode -eq 'rbac-twice' -and $script:kvCalls -le 2)
        $inner = if ($rbac) { 'ForbiddenByRbac' } else { 'ForbiddenByConnection' }
        return @{ status = 403; body = [pscustomobject]@{ error = [pscustomobject]@{ code = 'Forbidden'; message = 'x'; innererror = [pscustomobject]@{ code = $inner } } }; headers = @{} }
    }
    throw "unexpected REST call $Url"
}
$env:STORAGE_DATA_ACCOUNT = 'stdatax'; $env:KEY_VAULT_URI = 'https://kv-tskel.vault.azure.net/'
Remove-Item Env:\SQL_SERVER_FQDN, Env:\SQL_DATABASE -ErrorAction SilentlyContinue
function Find-Sub($subs, $like) { return @($subs | Where-Object { $_.name -like $like }) }

Reset-Gs09
$s1 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 600)
$blobS = @(Find-Sub $s1 'T13 Blob*'); $kvS = @(Find-Sub $s1 'T13 Key Vault*'); $remS = @(Find-Sub $s1 'temporary data role * removed again*'); $grS = @(Find-Sub $s1 'temporary data role:*')
$lastPut = $script:seq.LastIndexOf('PUT-ra'); $firstProbe = [Math]::Min($script:seq.IndexOf('probe-blob'), $script:seq.IndexOf('probe-kv')); $lastProbe = [Math]::Max($script:seq.LastIndexOf('probe-blob'), $script:seq.LastIndexOf('probe-kv')); $firstDel = $script:seq.IndexOf('DELETE-ra')
Assert 'GS-09: both data roles are granted BEFORE the probes, removed AFTER them, and nothing is left behind' (($lastPut -ge 0) -and ($lastPut -lt $firstProbe) -and ($firstDel -gt $lastProbe) -and ($script:ra.Count -eq 0) -and ($script:putBodies.Count -eq 2))
Assert 'GS-09: the grant is made to the caller (principal type ServicePrincipal) with the Reader and Crypto User role definitions' ((@($script:putBodies | Where-Object { $_.properties.principalType -ne 'ServicePrincipal' -or $_.properties.principalId -ne '99999999-8888-7777-6666-555555555555' }).Count -eq 0) -and (@($script:putBodies | Where-Object { $_.properties.roleDefinitionId -match '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1$' }).Count -eq 1) -and (@($script:putBodies | Where-Object { $_.properties.roleDefinitionId -match '12338af0-0e69-4776-bea7-57ae8d297424$' }).Count -eq 1))
Assert 'GS-09: with the role effective, a network refusal (Blob AuthorizationFailure, Key Vault ForbiddenByConnection after two RBAC answers) passes; the wait paused twice' (($blobS.Count -eq 1) -and ($blobS[0].status -eq 'pass') -and ($kvS.Count -eq 1) -and ($kvS[0].status -eq 'pass') -and ($script:kvCalls -eq 3) -and ($script:pauses.Count -eq 2))
Assert 'GS-09: grant and removal are recorded (2 grant rows, 2 removal rows passing) and the absent SQL server is not-run with its reason' (($grS.Count -eq 2) -and ($remS.Count -eq 2) -and (@($remS | Where-Object { $_.status -ne 'pass' }).Count -eq 0) -and (@(Find-Sub $s1 'T13 SQL*' | Where-Object { $_.status -eq 'not-run' -and $_.detail -match 'not provisioned' }).Count -eq 1))

Reset-Gs09; $script:putMode = 'fail'
$s2 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 600)
Assert 'GS-09: if the data role cannot be granted the Blob and Key Vault refusals are inconclusive (no probe is trusted), never a pass' ((@(Find-Sub $s2 'T13 Blob*')[0].status -eq 'inconclusive') -and (@(Find-Sub $s2 'T13 Key Vault*')[0].status -eq 'inconclusive') -and (@(Find-Sub $s2 'T13 Blob*')[0].detail -match 'AuthorizationFailed') -and ((Resolve-CheckStatus $s2) -eq 'inconclusive') -and (@($script:seq | Where-Object { $_ -like 'probe-*' }).Count -eq 0))

Reset-Gs09; $script:kvMode = 'rbac-forever'
$s3 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 40)
Assert 'GS-09: a role that never takes effect (RBAC refusal for the whole wait) is inconclusive for Key Vault while Blob still passes' ((@(Find-Sub $s3 'T13 Key Vault*')[0].status -eq 'inconclusive') -and (@(Find-Sub $s3 'T13 Key Vault*')[0].detail -match 'never became effective') -and (@(Find-Sub $s3 'T13 Blob*')[0].status -eq 'pass') -and ((Resolve-CheckStatus $s3) -eq 'inconclusive') -and ($script:ra.Count -eq 0))

Reset-Gs09; $script:blobMode = '200'
$s4 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 600)
Assert 'GS-09: a data plane that ANSWERS (HTTP 200) fails' ((@(Find-Sub $s4 'T13 Blob*')[0].status -eq 'fail') -and ((Resolve-CheckStatus $s4) -eq 'fail'))

Reset-Gs09; $script:blobMode = 'throw'
$thrown = Throws { Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 600 }
Assert 'GS-09: an error in a probe still removes both temporary data roles (finally)' (($thrown -match 'boom blob') -and ($script:ra.Count -eq 0) -and ($script:seq.IndexOf('DELETE-ra') -gt $script:seq.IndexOf('probe-blob')))

Reset-Gs09; $script:delMode = 'fail'
$s5 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 600)
$rem5 = @(Find-Sub $s5 'temporary data role * removed again*')
Assert 'GS-09: a data role that CANNOT be removed fails the check loudly and names the leftover assignment' (($rem5.Count -eq 2) -and (@($rem5 | Where-Object { $_.status -eq 'fail' -and $_.detail -match 'STILL THERE' }).Count -eq 2) -and ((Resolve-CheckStatus $s5) -eq 'fail'))

Reset-Gs09; $script:putMode = 'exists'
$s6 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel' -RoleWaitSeconds 600)
Assert 'GS-09: a role the caller already held (409) counts as granted, is recorded as pre-existing and is not claimed as ours' ((@(Find-Sub $s6 'T13 Blob*')[0].status -eq 'pass') -and (@(Find-Sub $s6 'temporary data role:*' | Where-Object { $_.detail -like 'pre-existing*' }).Count -eq 2) -and ($script:putBodies.Count -eq 0))

Reset-Gs09; $env:STORAGE_DATA_ACCOUNT = ''; $env:KEY_VAULT_URI = ''
$s7 = @(Invoke-SkelDataPlaneRefusals -Environment 'tskel')
Assert 'GS-09: without storage account and vault values the refusals are not-run with a reason, and no role is granted' ((@(Find-Sub $s7 'T13 Blob*')[0].status -eq 'not-run') -and (@(Find-Sub $s7 'T13 Key Vault*')[0].status -eq 'not-run') -and ($script:seq.Count -eq 0))
$env:STORAGE_DATA_ACCOUNT = 'stdatax'; $env:KEY_VAULT_URI = 'https://kv-tskel.vault.azure.net/'

# ---- DEV-013: the Closed phase on a partial estate (no SQL server) --------------------------------------------------------------------------------
$stubRoot = Join-Path $tmp 'stubroot'; New-Item -ItemType Directory -Force -Path (Join-Path $stubRoot 'scripts/hooks') | Out-Null
Set-Content -Path (Join-Path $stubRoot 'scripts/hooks/Test-OpsRunnerIsolation.ps1') -Value 'param([string]$EnvironmentName)'
$savedDemoRoot = $script:DemoRoot; $script:DemoRoot = $stubRoot
function Get-SkelEstateResources { param($ResourceGroup) return @([pscustomobject]@{ id = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/stdatax'; name = 'stdatax'; type = 'microsoft.storage/storageaccounts'; sku = $null }, [pscustomobject]@{ id = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kv-tskel'; name = 'kv-tskel'; type = 'microsoft.keyvault/vaults'; sku = $null }) }
function Invoke-SkelLogQuery { param($Query, $WorkspaceId, $ProxyQuery) return @(@{ Count = 0 }) }
Reset-Gs09
$recP = $null; $crash = Throws { $script:recP = Invoke-SkelCheckClosedDataPlane -Environment 'tskel' 6>$null }
$nr = @($script:recP.subChecks | Where-Object { $_.status -eq 'not-run' })
Assert 'DEV-013: Closed phase with no SQL server does not crash: the SQL sub-checks (publicNetworkAccess, firewall, administrator, data plane) are not-run with a reason' (($null -eq $crash) -and ($nr.Count -eq 4) -and (@($nr | Where-Object { $_.detail -notmatch 'not provisioned|not in the azd environment' }).Count -eq 0) -and (@($script:recP.subChecks | Where-Object { $_.status -eq 'fail' }).Count -eq 0))
Assert 'DEV-013: the record is not-run (not pass, not fail) and the Storage and Key Vault facts still pass' (($script:recP.status -eq 'not-run') -and (@($script:recP.subChecks | Where-Object { $_.name -like 'Storage:*' -or $_.name -like 'Key Vault:*' } | Where-Object { $_.status -eq 'pass' }).Count -eq 2))
function Get-SkelEstateResources { param($ResourceGroup) throw 'ResourceGroupNotFound' }
$crash2 = Throws { $script:recP2 = Invoke-SkelCheckClosedDataPlane -Environment 'tskel' 6>$null }
Assert 'DEV-013: a resource group that does not exist does not crash either: not-run for the missing resources, ARM sub-check fails with the reason' (($null -eq $crash2) -and (@($script:recP2.subChecks | Where-Object { $_.status -eq 'not-run' -and $_.detail -match 'ResourceGroupNotFound' }).Count -ge 3) -and (@($script:recP2.subChecks | Where-Object { $_.name -like 'ARM works*' -and $_.status -eq 'fail' }).Count -eq 1))
$script:DemoRoot = $savedDemoRoot
$cleanSrc = Get-Content (Join-Path $skelRoot 'lib/SkeletonTeardown.ps1') -Raw
Assert 'the Closed phase asks for approval before it grants anything, and Cleanup removes the temporary data roles too' (($runSrc -match "'Closed' \{\s*\`$null = Confirm-Gate -Action 'GS-09") -and ($cleanSrc -match 'Remove-SkelDataRoles'))
Remove-Item Env:\STORAGE_DATA_ACCOUNT, Env:\KEY_VAULT_URI -ErrorAction SilentlyContinue

$env:DEMO_AUTH_MODE = $savedMode; if (-not $savedMode) { Remove-Item Env:\DEMO_AUTH_MODE -ErrorAction SilentlyContinue }

# ======================================================================================================================
# DEV-026, DEV-027, DEV-028, DEV-022, DEV-030, DEV-024, DEV-025, DEV-023
# ======================================================================================================================
# ---- DEV-026: Get-SkelHeader on the REAL header shapes ----------------------------------------------------------------------------------------------
# A loopback server answers 403 with `X-Ms-Error-Code: AuthorizationFailure`; the response goes through the real Invoke-BearerRest -> Invoke-WebRequest, so `.headers` has the shape that crashed GS-09.
$srv = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0); $srv.Start(); $port = $srv.LocalEndpoint.Port
$srvJob = Start-ThreadJob -ArgumentList $srv -ScriptBlock { param($l)
    $c = $l.AcceptTcpClient(); $s = $c.GetStream(); $buf = [byte[]]::new(8192); $null = $s.Read($buf, 0, $buf.Length)
    $b = [Text.Encoding]::ASCII.GetBytes("HTTP/1.1 403 Forbidden`r`nX-Ms-Error-Code: AuthorizationFailure`r`nx-ms-request-id: r1`r`nContent-Length: 0`r`nConnection: close`r`n`r`n")
    $s.Write($b, 0, $b.Length); $s.Flush(); Start-Sleep -Milliseconds 300; $c.Close() }
$prevBearer = ${function:Invoke-BearerRest}
$astE = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $demoRoot 'scripts/entra/lib/EntraCommon.ps1'), [ref]$null, [ref]$null)
Invoke-Expression (($astE.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-BearerRest' }, $true) | Select-Object -First 1).Extent.Text)   # the REAL function (an earlier section mocks it)
try { $real = Invoke-BearerRest -Method GET -Url "http://127.0.0.1:$port/scenario-packs?restype=container&comp=list" -Token 'test-token' -TimeoutSec 20 }
finally { $srv.Stop(); $null = Wait-Job $srvJob -Timeout 20; Remove-Job $srvJob -Force -ErrorAction SilentlyContinue; ${function:Invoke-BearerRest} = $prevBearer }
$crash = Throws { Get-SkelHeader -Headers $real.headers -Name 'x-ms-error-code' }
Assert 'DEV-026: the real Invoke-WebRequest header dictionary is read without an exception, whatever the case of the name' (($real.status -eq 403) -and ($null -eq $crash) -and ((Get-SkelHeader -Headers $real.headers -Name 'x-ms-error-code') -eq 'AuthorizationFailure') -and ((Get-SkelHeader -Headers $real.headers -Name 'X-MS-ERROR-CODE') -eq 'AuthorizationFailure') -and ((Get-SkelHeader -Headers $real.headers -Name 'x-absent') -eq ''))
Assert 'DEV-026: that real answer classifies as a NETWORK refusal for a caller holding a data role' ((Get-SkelRefusalClass -Service 'blob' -Status ([int]$real.status) -Code (Get-SkelHeader -Headers $real.headers -Name 'x-ms-error-code')) -eq 'network')
$msg = [System.Net.Http.HttpResponseMessage]::new(403); [void]$msg.Headers.TryAddWithoutValidation('x-ms-error-code', 'AuthorizationFailure'); [void]$msg.Headers.TryAddWithoutValidation('Via', 'a'); [void]$msg.Headers.TryAddWithoutValidation('Via', 'b')
$gd = [System.Collections.Generic.Dictionary[string, string[]]]::new([StringComparer]::OrdinalIgnoreCase); $gd['X-Ms-Error-Code'] = [string[]]@('ForbiddenByConnection'); $gd['Via'] = [string[]]@('a', 'b')
$cs = [System.Collections.Generic.Dictionary[string, string[]]]::new(); $cs['X-Ms-Error-Code'] = [string[]]@('CaseSensitiveDictionary')
Assert 'DEV-026: HttpResponseMessage headers (HttpHeaders), generic dictionaries, a case-sensitive dictionary, a Hashtable, KeyValuePair lists, header lines, one multi-line string and $null are all handled' (
    ((Get-SkelHeader -Headers $msg.Headers -Name 'X-MS-Error-Code') -eq 'AuthorizationFailure') -and ((Get-SkelHeader -Headers $msg.Headers -Name 'via') -eq 'a,b') -and
    ((Get-SkelHeader -Headers $gd -Name 'x-ms-error-code') -eq 'ForbiddenByConnection') -and ((Get-SkelHeader -Headers $gd -Name 'VIA') -eq 'a,b') -and ((Get-SkelHeader -Headers $cs -Name 'x-ms-error-code') -eq 'CaseSensitiveDictionary') -and
    ((Get-SkelHeader -Headers @{ 'X-MS-Error-Code' = 'H' } -Name 'x-ms-error-code') -eq 'H') -and ((Get-SkelHeader -Headers @($gd.GetEnumerator()) -Name 'x-ms-error-code') -eq 'ForbiddenByConnection') -and
    ((Get-SkelHeader -Headers @('HTTP/1.1 403 Forbidden', 'X-Ms-Error-Code: AuthorizationPermissionMismatch') -Name 'x-ms-error-code') -eq 'AuthorizationPermissionMismatch') -and
    ((Get-SkelHeader -Headers "HTTP/1.1 403`r`nx-ms-error-code:  AuthorizationFailure `r`n" -Name 'X-Ms-Error-Code') -eq 'AuthorizationFailure') -and ((Get-SkelHeader -Headers $null -Name 'x') -eq '') -and ((Get-SkelHeader -Headers @{} -Name 'x') -eq '') -and ((Get-SkelHeader -Headers @() -Name 'x') -eq ''))

# ---- DEV-027: the tools role assignments of a project identity (no appRoleAssignedTo $filter) --------------------------------------------------------
$sv = @{}; foreach ($fn in 'Invoke-Graph', 'Get-GraphAll', 'Read-EntraManifest', 'Find-EntraManifestEntry') { $sv[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:gp = [System.Collections.Generic.List[string]]::new(); $script:readFails = $false
function Read-EntraManifest { param($Environment) return @{ entries = @() } }
function Find-EntraManifestEntry { param($Manifest, $Kind, $LogicalName) return [pscustomobject]@{ id = 'tools-sp' } }
function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail, $Headers)
    $script:gp.Add("$Method $Path")
    if ($Method -eq 'GET' -and $Path -match 'select=id,appRoles') { return [pscustomobject]@{ id = 'tools-sp'; appRoles = @([pscustomobject]@{ id = 'ROLE-EXT'; value = 'Tools.Extraction' }) } }
    return $null }
function Get-GraphAll { param($Path, $Headers, [switch]$AllowFail)
    $script:gp.Add("GETALL $Path")
    if ($script:readFails) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'Authorization_RequestDenied' } }
    return @([pscustomobject]@{ id = 'as1'; appRoleId = 'role-ext'; resourceId = 'tools-sp' }, [pscustomobject]@{ id = 'as2'; appRoleId = 'other-role'; resourceId = 'TOOLS-SP' }, [pscustomobject]@{ id = 'as3'; appRoleId = 'role-ext'; resourceId = 'another-resource' }) }
$ra = Get-SkelToolsRoleAssignments -Environment 'tskel' -PrincipalId 'pid-1'
Assert 'DEV-027: Get-SkelToolsRoleAssignments reads /servicePrincipals/{principal}/appRoleAssignments (no $filter, no appRoleAssignedTo) and keeps only the assignments on the tools service principal' ($ra.ReadOk -and (@($ra.Assignments).Count -eq 2) -and ($ra.RoleId -eq 'ROLE-EXT') -and ($script:gp -contains 'GETALL /servicePrincipals/pid-1/appRoleAssignments') -and (@($script:gp | Where-Object { $_ -match 'filter|appRoleAssignedTo' }).Count -eq 0))
$script:readFails = $true
$raBad = Get-SkelToolsRoleAssignments -Environment 'tskel' -PrincipalId 'pid-1'
Assert 'DEV-027: a Graph read failure never throws in the check: ReadOk is false and the error is kept' ((-not $raBad.ReadOk) -and (@($raBad.Assignments).Count -eq 0) -and ($raBad.Error -match 'denied'))
$env:FOUNDRY_PROJECTS = '{"examination":{"name":"proj-tf-examination","endpoint":"https://acct-x.services.ai.azure.com/api/projects/proj-tf-examination","principalId":"55555555-5555-5555-5555-555555555555"},"sharia":{"name":"proj-tf-sharia","endpoint":"https://acct-x.services.ai.azure.com/api/projects/proj-tf-sharia","principalId":"77777777-7777-7777-7777-777777777777"},"extraction":{"name":"proj-tf-extraction","endpoint":"https://acct-x.services.ai.azure.com/api/projects/proj-tf-extraction","principalId":"66666666-6666-6666-6666-666666666666"}}'
$rvBad = Revoke-SkelBRole -Environment 'tskel'
Assert 'DEV-027: Revoke-SkelBRole reports stillAssigned = -1 (unknown) when the read-back fails; it never claims 0' ($rvBad.stillAssigned -eq -1)
$script:readFails = $false; $script:gp.Clear()
$rv = Revoke-SkelBRole -Environment 'tskel' -Variant 'role'
Assert 'DEV-027: Revoke-SkelBRole reads the identity of the role project (sharia) and deletes only its Tools.Extraction assignments (appRoleId compared case-insensitively)' (($rv.removed -eq 1) -and (@($script:gp | Where-Object { $_ -match 'DELETE /servicePrincipals/tools-sp/appRoleAssignedTo/as1' }).Count -eq 1) -and ($script:gp -contains 'GETALL /servicePrincipals/77777777-7777-7777-7777-777777777777/appRoleAssignments') -and ($rv.stillAssigned -eq 1))
foreach ($fn in $sv.Keys) { Set-Item "Function:\$fn" $sv[$fn] }

# ---- DEV-028: agent B 403 test design ---------------------------------------------------------------------------------------------------------
$env:FOUNDRY_ACCOUNT_NAME = 'acct-x'; $env:APIM_MCP_ENDPOINTS = '{"mcp-tf-extraction":"https://apim-x.azure-api.net/mcp-tf-extraction/mcp"}'
$cfgB = New-SkelBConfig -Environment 'tskel'; $cfgC = New-SkelBConfig -Environment 'tskel' -Variant 'role'
Assert 'DEV-028: two negative-test projects that never share a token: B = examination (never holds the role), C = sharia (holds it before its first token); both bound to the EXTRACTION endpoint' (($cfgB.projectName -eq 'proj-tf-examination') -and ($cfgB.agent -eq 'skeleton-agent-b') -and ($cfgC.projectName -eq 'proj-tf-sharia') -and ($cfgC.agent -eq 'skeleton-agent-c') -and ($cfgC.connection -eq 'conn-skeleton-c-extraction') -and ($cfgB.connection -ne $cfgC.connection) -and ($cfgC.serverUrl -match '/mcp-tf-extraction/mcp$') -and ($cfgC.endpoint -match 'proj-tf-sharia$'))
$sv2 = @{}; foreach ($fn in 'Grant-SkelBRole', 'Wait-SkelPropagation', 'Invoke-SkelBTool', 'Invoke-SkelRefusalAttempts', 'Revoke-SkelBRole') { $sv2[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:ord = [System.Collections.Generic.List[string]]::new(); $script:calls = [System.Collections.Generic.List[object]]::new(); $script:grantOk = $true; $script:createFails = ''; $script:refuseOk = @{ 403 = $true; 401 = $true }; $script:mockCalls = @()
function Grant-SkelBRole { param($Environment, $Variant) $script:ord.Add("grant:$Variant"); return $script:grantOk }
function Wait-SkelPropagation { param($Seconds, $What) $script:ord.Add("wait:$Seconds") }
function Invoke-SkelBTool { param($Command, $Environment, $Variant) $script:ord.Add("${Command}:$Variant"); if ($script:createFails -eq "${Command}:$Variant") { throw 'boom' }; return @{ created = $true; version = '1'; removed = $true; agentGone = $true; connectionGone = $true } }
function Invoke-SkelRefusalAttempts { param($Call, $Expect, [switch]$RequireApim, $Attempts, $WaitSeconds) $script:ord.Add("refuse:$Expect"); $script:calls.Add($Call.ToString())
    return @{ Test = @{ ok = [bool]$script:refuseOk[[int]$Expect]; summary = @{ "$Expect" = @{ total = 2; byApim = 2 } } }; Calls = @($script:mockCalls) } }
function Revoke-SkelBRole { param($Environment, $Variant) $script:ord.Add("revoke:$Variant"); return @{ removed = 1; stillAssigned = 0 } }
$neg = @(Invoke-SkelNegativeAgentChecks -Environment 'tskel' -RolePropagationSeconds 77)
$o = $script:ord -join ' > '
Assert 'DEV-028: the role is granted and given time to propagate BEFORE agent C exists and BEFORE its first call (403 case first), then the no-role case (401), then cleanup' ($o -eq 'grant:role > wait:77 > create-b:role > refuse:403 > create-b:norole > refuse:401 > revoke:all > remove-b:norole > remove-b:role') $o
Assert 'DEV-028: agent C runs in project sharia (the allow-list case) and agent B in project examination; every sub-check passes' (($script:calls[0] -match "skeleton-agent-c' -ProjectAgent 'sharia'") -and ($script:calls[1] -match "skeleton-agent-b' -ProjectAgent 'examination'") -and (@($neg | Where-Object { $_.status -ne 'pass' }).Count -eq 0) -and (@($neg | Where-Object { $_.name -match 'refused 403 by APIM \(the allow-list, not the role\)' }).Count -eq 1) -and (@($neg | Where-Object { $_.name -match 'WITHOUT the Tools.Extraction role.*401' }).Count -eq 1))
Assert 'DEV-028: the old "wait 150 s after a runtime grant" step is gone from the PR-04 check' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonChecks.ps1') -Raw) -notmatch 'Start-Sleep -Seconds 150|waiting 150 s for the token')
$script:ord.Clear(); $script:grantOk = $false
$neg2 = @(Invoke-SkelNegativeAgentChecks -Environment 'tskel')
Assert 'DEV-028: when the grant fails C is not created, the 401 case still runs, and the cleanup still revokes and removes' ((($script:ord -join ' > ') -eq 'grant:role > create-b:norole > refuse:401 > revoke:all > remove-b:norole > remove-b:role') -and (@($neg2 | Where-Object { $_.name -match 'temporary Tools.Extraction grant' -and $_.status -eq 'fail' }).Count -eq 1))
$script:ord.Clear(); $script:grantOk = $true; $script:createFails = 'create-b:norole'
$thrownNeg = Throws { Invoke-SkelNegativeAgentChecks -Environment 'tskel' | Out-Null }
Assert 'DEV-028: an exception in the middle still runs the cleanup (revoke, remove B and C)' (($null -ne $thrownNeg) -and (($script:ord -join ' ') -match 'revoke:all remove-b:norole remove-b:role$'))
$script:createFails = ''; $script:refuseOk = @{ 403 = $false; 401 = $true }; $script:ord.Clear()
$neg3 = @(Invoke-SkelNegativeAgentChecks -Environment 'tskel')
Assert 'DEV-028: a 401 where the 403 is expected is a FAIL of the allow-list case (never a silent pass)' (@($neg3 | Where-Object { $_.name -match 'NOT on the allow-list' -and $_.status -eq 'fail' }).Count -eq 1)
# DEV-064: a failed Foundry tool call (a TLS error) returns { error; message } WITHOUT `status`; the evidence rows read every property StrictMode-safely ("The property 'status' cannot be found on this object")
$script:refuseOk = @{ 403 = $true; 401 = $true }; $script:ord.Clear()
$script:mockCalls = @([pscustomobject]@{ error = 'SSLError'; message = 'UNEXPECTED_EOF_WHILE_READING Bearer abcdefghijklmnop12345' }, @{ error = 'NoOutput'; exitCode = 1 }, $null, 'text', [pscustomobject]@{ http = 200; status = 'completed'; mcpCalls = 1; mcpErrors = @() })
$neg4Err = Throws { $script:neg4 = @(Invoke-SkelNegativeAgentChecks -Environment 'tskel') }
$ev4 = @(ConvertTo-SkelFoundryCallEvidence -Calls $script:mockCalls)
Assert 'DEV-064: calls without a status property (a tool failure, a null, a string) do not crash the negative-agent checks; every sub-check still passes' (($null -eq $neg4Err) -and (@($script:neg4 | Where-Object { $_.status -ne 'pass' }).Count -eq 0))
Assert 'DEV-064: the evidence rows carry the error of a failed call (redacted) and the status of a good one' (($ev4.Count -eq 5) -and ($ev4[0].status -eq 'SSLError') -and ($ev4[0].error -eq 'SSLError') -and ($ev4[0].message -notmatch 'abcdefghijklmnop12345') -and ($ev4[1].status -eq 'NoOutput') -and ($ev4[4].status -eq 'completed') -and ($ev4[4].mcpCalls -eq 1))
Assert 'DEV-064: no bare `$_.status` / `$_.mcpCalls` property read of a tool call is left in SkeletonChecks.ps1' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonChecks.ps1') -Raw) -notmatch 'status = \$_\.status; mcpCalls')
$script:mockCalls = @()
foreach ($fn in $sv2.Keys) { Set-Item "Function:\$fn" $sv2[$fn] }

# ---- DEV-022: what-if diagnostics are recorded and the skipped modules are named ------------------------------------------------------------------
$mods = @('storage', 'keyvault', 'sql', 'foundry', 'container-environment', 'role-assignments', 'ops-runner', 'function-app', 'apim', 'app-workbench', 'app-approval-service', 'app-docs-service', 'app-mcp-adapters', 'app-sim-trade-finance', 'app-sim-core-banking', 'app-sim-screening', 'app-sim-payment-hub', 'network-vnet', 'communication-acs')
$diagRows = @($mods | ForEach-Object { [pscustomobject]@{ code = 'NestedDeploymentShortCircuited'; level = 'Warning'; target = $_ } }) + @(1..17 | ForEach-Object { [pscustomobject]@{ code = 'NestedDeploymentSkippedFromInternalExpansion'; level = 'Warning'; target = "nested-$_" } })
$wr = [pscustomobject]@{ changes = @(); diagnostics = $diagRows; potentialChanges = @([pscustomobject]@{ resourceId = $null; changeType = $null }) }
$wd = Get-WhatIfDiagnostics -Result $wr
Assert 'DEV-022: Get-WhatIfDiagnostics counts the 36 diagnostics by code and names every module that was not evaluated (the recorded earlier-run shape); an empty potentialChanges row is not counted' (($wd.count -eq 36) -and ($wd.byCode['NestedDeploymentShortCircuited'] -eq 19) -and ($wd.byCode['NestedDeploymentSkippedFromInternalExpansion'] -eq 17) -and ($wd.skippedCount -eq 36) -and ($wd.skippedModules -contains 'apim') -and ($wd.skippedModules -contains 'storage') -and $wd.partial -and ($wd.potentialChangeCount -eq 0))
Assert 'DEV-022: a clean what-if has no diagnostics and is not partial' ((Get-WhatIfDiagnostics -Result ([pscustomobject]@{ changes = @() })).partial -eq $false)
$lines = Format-WhatIfSummary -WhatIf @{ Rows = @([ordered]@{ type = 'microsoft.sql/servers'; changeType = 'Create' }); Diagnostics = $wd }
Assert 'DEV-022: the Gate A summary prints the diagnostics count and the module names as NOT reviewed' ((@($lines | Where-Object { $_ -match 'returned 36 diagnostic' }).Count -eq 1) -and (@($lines | Where-Object { $_ -match 'NOT evaluated and are NOT reviewed' -and $_ -match 'apim' -and $_ -match 'communication-acs' }).Count -eq 1))
$svW = @{}; foreach ($fn in 'Invoke-Az', 'Import-AzdEnvironment', 'Sync-DemoPrincipalEnv', 'Get-DemoOperator') { $svW[$fn] = (Get-Item "Function:\$fn" -ErrorAction SilentlyContinue).ScriptBlock }
function Import-AzdEnvironment { param($Environment) }
function Sync-DemoPrincipalEnv { param($Principal, $Environment, [switch]$Persist) return @{ id = 'x'; type = 'User'; changed = $false } }
function Get-DemoOperator { return @{ oid = 'o'; upn = 'u'; principalType = 'User' } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) $script:wiCalls.Add(($ArgList -join ' ')); return $wr }
$script:wiCalls = [System.Collections.Generic.List[string]]::new()
$wi = Invoke-SkelWhatIf -Label first -Environment 'tskel'
$ev = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'whatif-first.json')
Assert 'DEV-053: the what-if runs ONCE at --validation-level Template (parameters-only form) and the evidence records the level and no fallback' (($script:wiCalls.Count -eq 1) -and ($script:wiCalls[0] -match '--validation-level Template') -and ($script:wiCalls[0] -match '--parameters') -and ($script:wiCalls[0] -notmatch '--template-file') -and ($ev.validationLevel -eq 'Template') -and ($ev.form -eq 'parameters-only') -and ($null -eq $ev.fallbackReason))
# DEV-055: an RP error does not re-run; an argument error re-runs the other form (also at Template level) and records both errors when both fail
$script:wiMode = 'rp'; $script:wiCalls.Clear()
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) $script:wiCalls.Add(($ArgList -join ' '))
    if ($script:wiMode -eq 'rp') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 1; Error = 'InvalidTemplateDeployment: Resource has invalid blocklist reference' } }
    if ($script:wiMode -eq 'argboth') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 2; Error = $(if ($script:wiCalls.Count -eq 1) { 'az: error: unrecognized arguments: --parameters' } else { 'InvalidTemplateDeployment: second form error' }) } }
    if ($script:wiCalls.Count -eq 1) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 2; Error = 'unrecognized arguments: x' } }
    return $wr }
$rpErr = Throws { Invoke-SkelWhatIf -Label first -Environment 'tskel' | Out-Null }
$rpCalls = $script:wiCalls.Count
$script:wiMode = 'argboth'; $script:wiCalls.Clear()
$bothErr = Throws { Invoke-SkelWhatIf -Label first -Environment 'tskel' | Out-Null }
$bothCalls = @($script:wiCalls)
$script:wiMode = 'argok'; $script:wiCalls.Clear()
$null = Invoke-SkelWhatIf -Label first -Environment 'tskel'
$evFb = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'whatif-first.json')
$okCalls = @($script:wiCalls)
foreach ($fn in $svW.Keys) { if ($svW[$fn]) { Set-Item "Function:\$fn" $svW[$fn] } else { Remove-Item "Function:\$fn" -ErrorAction SilentlyContinue } }
Assert 'DEV-022: Invoke-SkelWhatIf keeps diagnostics and potentialChanges in the evidence file (partial preview, skipped module names, diagnostic list) and in its result' (($ev.partialPreview -eq $true) -and ($ev.diagnosticCount -eq 36) -and ($ev.skippedModuleCount -eq 36) -and ($ev.skippedModules -contains 'function-app') -and (@($ev.diagnostics).Count -eq 36) -and ($wi.Diagnostics.partial -eq $true))
Assert 'DEV-055: a resource-provider error (InvalidTemplateDeployment) fails at once with one az call; no second what-if' (($rpCalls -eq 1) -and ($rpErr -match 'invalid blocklist reference') -and ($rpErr -match 'not an argument or format error'))
Assert 'DEV-055: an argument error re-runs the template-and-parameters form (also at Template level); when both fail, both errors are in the message' (($bothCalls.Count -eq 2) -and ($bothCalls[1] -match '--template-file') -and ($bothCalls[0] -match '--validation-level Template') -and ($bothCalls[1] -match '--validation-level Template') -and ($bothErr -match 'unrecognized arguments') -and ($bothErr -match 'second form error'))
Assert 'DEV-055: a fallback that succeeds records the form, the validation level and why the first form was dropped' (($okCalls.Count -eq 2) -and ($evFb.form -eq 'template-and-parameters') -and ($evFb.validationLevel -eq 'Template') -and ($evFb.fallbackReason -match 'unrecognized arguments'))
$ps = @(Get-ProvisionSubChecks -First $ev -Second $null -Provision $null)
Assert 'DEV-022: GS-01 lists the modules the first what-if did not evaluate as an info row (they are not reviewed; the live guardrails are their proof)' (@($ps | Where-Object { $_.name -match 'first what-if diagnostics recorded: 36 module' -and $_.status -eq 'info' -and $_.detail -match 'apim' }).Count -eq 1)

# ---- DEV-030: the client log wait ---------------------------------------------------------------------------------------------------------------
$param = (Get-Command Invoke-SkelClient).ScriptBlock.Ast.Body.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'LogWaitSeconds' }
Assert 'DEV-030: the default log wait is at least 900 s (Log Analytics ingestion lag of 4 to 8 minutes measured) and progress is printed while waiting' (([int]$param.DefaultValue.Value -ge 900) -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonClient.ps1') -Raw) -match 'Waiting for the client run \$runId in Log Analytics'))

# ---- DEV-024 / DEV-025: role listing -------------------------------------------------------------------------------------------------------------
$items = @(
    @{ principalId = 'p1'; role = 'Owner'; roleDefinitionId = '/x/roleDefinitions/aaa'; scope = '/subscriptions/s/resourcegroups/RG-CS22DEMO-SKEL-SDC/providers/Microsoft.KeyVault/vaults/kv' },
    @{ principalId = 'p2'; role = 'Reader'; roleDefinitionId = '/x/roleDefinitions/bbb'; scope = '/subscriptions/s/resourceGroups/rg-cs22demo-skel-sdc-cae/providers/Microsoft.App/jobs/j' },
    @{ principalId = 'p3'; role = 'Reader'; roleDefinitionId = '/x/roleDefinitions/bbb'; scope = '/subscriptions/s/resourceGroups/rg-other/providers/Microsoft.App/jobs/j' })
$sel = @(Select-SkelRoleListing -Items $items -ResourceGroup 'rg-cs22demo-skel-sdc')
Assert 'DEV-024: the role listing keeps /resourcegroups/ and /resourceGroups/ scopes alike (any case) and the infrastructure group, and drops other groups' ((@($sel).Count -eq 2) -and (@($sel | Where-Object { $_.principalId -eq 'p3' }).Count -eq 0) -and ($sel[0].roleDefinitionId -match 'aaa'))
$wid = 'c419fea2-88eb-4695-8307-f8896428ba4c'; $wfRole = '5fd0c1a5-0000-4000-8000-000000000001'
$ks = 'extraction', 'examination', 'sharia', 'screening', 'release', 'supervisor' | ForEach-Object { @{ principalId = $wid; role = 'tf-killswitch-writer (cs22demo-skel)'; roleDefinitionId = "/subscriptions/s/providers/Microsoft.Authorization/roleDefinitions/$($wfRole.ToUpperInvariant())"; scope = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim/namedValues/tf-ks-$_" } }
$Pw = @{ 'approval-service' = 'appr'; workbench = 'wb'; workflow = $wid }
$s5 = @(Get-RoleListingSubChecks -Listing $ks -P $Pw -KillSwitchWriterRoleId $wfRole | Where-Object { $_.name -match '^S5' })
$s5bare = @(Get-RoleListingSubChecks -Listing $ks -P $Pw -KillSwitchWriterRoleId "/subscriptions/s/providers/Microsoft.Authorization/roleDefinitions/$wfRole" | Where-Object { $_.name -match '^S5' })
$s5wrong = @(Get-RoleListingSubChecks -Listing $ks -P $Pw -KillSwitchWriterRoleId '00000000-0000-4000-8000-000000000000' | Where-Object { $_.name -match '^S5' })
$s5name = @(Get-RoleListingSubChecks -Listing $ks -P $Pw | Where-Object { $_.name -match '^S5' })
Assert 'DEV-025: the kill-switch writer is matched by ROLE DEFINITION ID (bare GUID or full ID, any case), not by the display name "tf-killswitch-writer (<env>)"' (($s5[0].status -eq 'pass') -and ($s5bare[0].status -eq 'pass') -and ($s5wrong[0].status -eq 'fail') -and ($s5name[0].status -eq 'pass'))
$chk = Get-Content (Join-Path $skelRoot 'lib/SkeletonChecks.ps1') -Raw
Assert 'DEV-025: the security check passes KILLSWITCH_WRITER_ROLE_ID from the azd environment and lists without a case-sensitive JMESPath contains' (($chk -match "KillSwitchWriterRoleId \(Get-EnvValue -Name 'KILLSWITCH_WRITER_ROLE_ID'") -and ($chk -notmatch "\[\?contains\(scope"))

# ---- DEV-023: the DTS guardrail reads properties.sku.name -----------------------------------------------------------------------------------------
$dtsRow = (Get-WhatIfGuardrailTable | Where-Object { $_.name -match 'K2 DTS' })
$dtsGet = '{"name":"dts","properties":{"sku":{"name":"Consumption"}}}' | ConvertFrom-Json
$dtsList = '{"name":"dts","sku":null}' | ConvertFrom-Json
Assert 'DEV-023: the DTS SKU guardrail passes on the resource GET (properties.sku.name = Consumption), is absent (not a false fail) on the generic listing with sku: null, and fails on a wrong SKU' (((Test-GuardrailValue -Resource $dtsGet -Path $dtsRow.path -Expect $dtsRow.expect) -eq 'pass') -and ((Test-GuardrailValue -Resource $dtsList -Path $dtsRow.path -Expect $dtsRow.expect) -eq 'absent') -and ((Test-GuardrailValue -Resource ('{"properties":{"sku":{"name":"Dedicated"}}}' | ConvertFrom-Json) -Path $dtsRow.path -Expect $dtsRow.expect) -eq 'fail'))
Assert 'DEV-023: the live guardrail GETs the scheduler (it no longer builds the body from the listing sku) and has an API version for it' (((Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw) -notmatch 'body = @\{ sku = \$_\.sku \}') -and ((Get-SkelLiveApiVersions)['microsoft.durabletask/schedulers'] -match '^\d{4}-\d\d-\d\d'))
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
# ======================================================================================================================
# GS3 fixes of the harness (DEV-041, -09, -10, -11, -12, -13, -14)
# ======================================================================================================================
Assert 'DEV-043: the second provision is run with --no-state (so ARM really runs); the first provision is not' ((((Get-SkelProvisionArguments -Environment 'skel' -NoState) -join ' ') -eq 'provision --environment skel --no-prompt --no-state') -and (((Get-SkelProvisionArguments -Environment 'skel') -join ' ') -eq 'provision --environment skel --no-prompt'))
Assert 'DEV-043: the PR-04 re-provision passes -NoState' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonChecks.ps1') -Raw) -match "Invoke-SkelProvision -Environment \`$Environment -LogName 'azd-provision-rearm-check' -NoState")

$hookLog = @('== azd hook: predeploy ==', '  workflow: Done [1m6s]', '== azd hook: postdeploy ==', '{"agent": "tf-extraction", "error": "creating a version of tf-extraction failed: HTTP 404 Project not found"}',
    "ERROR: failed running post hooks: 'postdeploy' hook failed with exit code: '1', Path: 'C:\x\postdeploy.ps1'. : exit code: 1")
Assert 'DEV-041: "workflow: Done" followed by "failed running post hooks" is a HOOK failure (the package was deployed): no config-zip fallback' ((Get-SkelDeployFailureKind -Lines $hookLog -Service 'workflow') -eq 'hook')
Assert 'DEV-041: a build or deployment failure without "Done" is a PACKAGE failure (the fallback may run)' ((Get-SkelDeployFailureKind -Lines @('Packaging service workflow', 'ERROR: failed deploying service ''workflow'': oryx build failed') -Service 'workflow') -eq 'package')
Assert 'DEV-041: "Done" of ANOTHER service does not make a workflow failure a hook failure' ((Get-SkelDeployFailureKind -Lines @('  docs-service: Done [1m24s]', "ERROR: failed running post hooks: 'postdeploy' hook failed") -Service 'workflow') -eq 'package')
Assert 'DEV-041: a failed pre hook (no "Done") is not a hook-only failure of the deployed package' ((Get-SkelDeployFailureKind -Lines @("ERROR: failed running pre hooks: 'predeploy' hook failed") -Service 'workflow') -eq 'package')
# DEV-063: azd output has blank lines; a Mandatory [string[]] used to reject an empty element ("Cannot bind argument to parameter 'Lines' because it is an empty string": all 4 Deploy runs of an earlier run)
$blankLog = @('', 'Deploying services (azd deploy)', '', '  workflow: Done [1m4s]', '', "ERROR: failed running post hooks: 'postdeploy' hook failed with exit code: '1'", '', $null, '   ')
$blankErr = Throws { $script:blankKind = Get-SkelDeployFailureKind -Lines $blankLog -Service 'workflow' }
Assert 'DEV-063: blank, whitespace and null lines in the azd output do not crash the failure parser, and a hook-only failure is still recognised' (($null -eq $blankErr) -and ($script:blankKind -eq 'hook'))
Assert 'DEV-063: an output that is only blank lines, an empty array or $null is a package failure, never a crash' (((Get-SkelDeployFailureKind -Lines @('', '') -Service 'workflow') -eq 'package') -and ((Get-SkelDeployFailureKind -Lines @() -Service 'workflow') -eq 'package') -and ((Get-SkelDeployFailureKind -Lines $null -Service 'workflow') -eq 'package'))
$dp = Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw
Assert 'DEV-041: the deploy re-runs the postdeploy hook after a hook-only failure and never re-publishes the package' (($dp -match 'Invoke-SkelPostdeployRerun -Environment \$Environment') -and ($dp.IndexOf("Get-SkelDeployFailureKind -Lines @(`$r.Lines) -Service `$svc") -lt $dp.IndexOf("Write-Warn 'azd deploy workflow failed: using the config-zip fallback")))

$ncOk = Get-SkelNetCheckSubCheck -Counts @{ 'net-check.targets' = 5; 'net-check.private' = 5 }
$ncZero = Get-SkelNetCheckSubCheck -Counts @{}
$ncBad = Get-SkelNetCheckSubCheck -Counts @{ 'net-check.targets' = 5; 'net-check.private' = 3 }
Assert 'DEV-044: net-check counts 5 of 5 pass; 5 of 3 fail; a result WITHOUT the counts is blocked, never "targets 0, private 0" (fail)' (($ncOk.status -eq 'pass') -and ($ncBad.status -eq 'fail') -and ($ncZero.status -eq 'blocked') -and ($ncZero.detail -match 'no net-check counts') -and ((Get-SkelNetCheckSubCheck -Counts $null).status -eq 'blocked'))
Assert 'DEV-044: counts given as a PSCustomObject are read too' ((Get-SkelNetCheckSubCheck -Counts ([pscustomobject]@{ 'net-check.targets' = 6; 'net-check.private' = 6 })).status -eq 'pass')

$hpPass = [pscustomobject]@{ report = @{ events = @(@{ type = 'agent_step_started'; withFoundryRunId = 0 }, @{ type = 'agent_step_failed'; withFoundryRunId = 1 }); failures = @(@{ httpStatus = 429; errorCode = 'rate_limit_exceeded'; rateLimitRetries = 3 }); documents = @(@{ malware = 'clean'; documents = 5 }); leases = @(@{ agent = 'tf-extraction' }) } }
$fe1 = Get-SkelFunctionEgressStatus -Hp1 $hpPass
Assert 'DEV-046: Function subnet egress is proven by its OWN evidence: a Foundry HTTP 429 recorded on the failed agent step (path and token worked) even though GS-03 failed' (($fe1.status -eq 'pass') -and ($fe1.detail -match '429'))
$fe2 = Get-SkelFunctionEgressStatus -Hp1 ([pscustomobject]@{ report = @{ events = @(@{ type = 'agent_step_completed'; withFoundryRunId = 1 }); failures = @() } })
$fe3 = Get-SkelFunctionEgressStatus -Hp1 ([pscustomobject]@{ report = @{ events = @(@{ type = 'agent_step_started'; withFoundryRunId = 0 }); failures = @(@{ httpStatus = 401; errorCode = $null }) } })
$fe4 = Get-SkelFunctionEgressStatus -Hp1 ([pscustomobject]@{ report = @{ events = @(); failures = @() } })
Assert 'DEV-046: a completed step passes; a 401 is not proof; started without any answer is inconclusive; no step is blocked; no HP-1 evidence is blocked' (($fe2.status -eq 'pass') -and ($fe3.status -eq 'inconclusive') -and ($fe4.status -eq 'blocked') -and ((Get-SkelFunctionEgressStatus -Hp1 $null).status -eq 'blocked'))
$pp1 = Get-SkelPrivatePathEvidence -Hp1 $hpPass
$pp2 = Get-SkelPrivatePathEvidence -Hp1 ([pscustomobject]@{ report = @{ events = @(); leases = @(); documents = @(@{ malware = 'clean'; documents = 5 }) } })
$pp3 = Get-SkelPrivatePathEvidence -Hp1 ([pscustomobject]@{ report = @{ events = @(@{ type = 'x' }); leases = @(); documents = @(@{ malware = 'infected'; documents = 1 }, @{ malware = 'clean'; documents = 4 }) } })
Assert 'DEV-046: "apps work through the private endpoints" passes on docs-service documents plus Function workflow rows (own evidence), fails when one is missing, is blocked without evidence' (($pp1.status -eq 'pass') -and ($pp2.status -eq 'fail') -and ($pp3.status -eq 'fail') -and ((Get-SkelPrivatePathEvidence -Hp1 $null).status -eq 'blocked'))
$cks = Get-Content (Join-Path $skelRoot 'lib/SkeletonChecks.ps1') -Raw
Assert 'DEV-046: GS-08 and GS-10 no longer copy the status of GS-03 / GS-04' (($cks -notmatch "Get-CheckStatus -Id 'GS-03'") -and ($cks -notmatch "(?s)function Invoke-SkelCheckPrivateDataPath.*?Get-CheckStatus -Id 'GS-04'.*?function Get-SkelHeader"))

# cs22 cleanup-dev: the seed is real, so GS-08 holds the ops-runner `seed` step to the real result contract (ok + counts, exit 0) and `not-built` is a failure
$seedCounts = @{ reference_rows = 120; scenario_rows = 3400; scenario_rows_replaced = 0; credit_references = 45; packs = 45; pack_files = 210; pack_bytes = 5200000; pack_files_withheld = 1; switches_restored = 7 }
$seedOkRun = @{ RunId = 'r1'; Status = 'Succeeded'; ExitCode = 0; Result = @{ status = 'ok'; exitCode = 0 }; Steps = @(@{ mode = 'schema'; status = 'ok' }, @{ mode = 'seed'; status = 'ok'; counts = $seedCounts }) }
$sd1 = Get-SkelSeedSubCheck -Run $seedOkRun -RunDate '2026-11-21'
Assert 'seed contract: a Succeeded execution (exit 0) whose seed step is ok with reference_rows, scenario_rows, credit_references and packs is a pass and names the counts' (($sd1.status -eq 'pass') -and ($sd1.detail -match 'packs=45') -and ($sd1.detail -match '2026-11-21') -and ($sd1.evidence.counts.packs -eq 45))
$sdJson = ConvertFrom-Json '{"mode":"seed","status":"ok","counts":{"reference_rows":1,"scenario_rows":2,"credit_references":3,"packs":4}}'
Assert 'seed contract: a step parsed from the job log (a PSCustomObject, not a hashtable) is read the same way' ((Get-SkelSeedSubCheck -Run @{ Status = 'Succeeded'; ExitCode = 0; Result = $null; Steps = @($sdJson) } -RunDate '2026-11-21').status -eq 'pass')
$sdNb = Get-SkelSeedSubCheck -Run @{ Status = 'Succeeded'; ExitCode = 0; Result = @{ status = 'not-built' }; Steps = @(@{ mode = 'seed'; status = 'not-built'; counts = @{} }) }
Assert 'seed contract: not-built is a FAILURE now (the payload is in the image) and says to rebuild through the postprovision hook; it is no longer an info line' (($sdNb.status -eq 'fail') -and ($sdNb.detail -match 'not-built') -and ($sdNb.detail -match 'postprovision') -and ($sdNb.detail -notmatch 'expected\)'))
$sd6 = Get-SkelSeedSubCheck -Run @{ Status = 'Failed'; ExitCode = 6; Result = @{ status = 'failed'; exitCode = 6; error = 'the seed payload cannot import reportlab' }; Steps = @(@{ mode = 'schema'; status = 'ok' }) }
Assert 'seed contract: exit 6 (payload error, the module-missing case) fails, names the exit code and the error, and points at the generator lock' (($sd6.status -eq 'fail') -and ($sd6.detail -match 'exit 6') -and ($sd6.detail -match 'payload error') -and ($sd6.detail -match 'cannot import reportlab') -and ($sd6.detail -match 'generator lock'))
$sd7 = Get-SkelSeedSubCheck -Run @{ Status = 'Failed'; ExitCode = 7; Result = $null; Steps = @() }
$sd2 = Get-SkelSeedSubCheck -Run @{ Status = 'Failed'; ExitCode = 2; Result = $null; Steps = @() }
Assert 'seed contract: exit 7 (timeout) and exit 2 (argument, for example a run date outside the coverage) fail with their names; a zero exit without a seed step fails' (($sd7.status -eq 'fail') -and ($sd7.detail -match 'job timeout') -and ($sd2.status -eq 'fail') -and ($sd2.detail -match 'argument error') -and ((Get-SkelSeedSubCheck -Run @{ Status = 'Succeeded'; ExitCode = 0; Result = @{ status = 'ok' }; Steps = @() }).status -eq 'fail'))
$sdEmpty = Get-SkelSeedSubCheck -Run @{ Status = 'Succeeded'; ExitCode = 0; Result = @{ status = 'ok' }; Steps = @(@{ mode = 'seed'; status = 'ok'; counts = @{ reference_rows = 5; scenario_rows = 0; credit_references = 0; packs = 0 } }) }
Assert 'seed contract: ok with zero scenario rows, credit references or packs is not a full seed and fails naming what is missing' (($sdEmpty.status -eq 'fail') -and ($sdEmpty.detail -match 'scenario_rows') -and ($sdEmpty.detail -match 'packs'))
Assert 'seed contract: ok on the step but a non-Succeeded execution or a non-zero exit never passes' (((Get-SkelSeedSubCheck -Run @{ Status = 'Failed'; ExitCode = 0; Result = $null; Steps = @(@{ mode = 'seed'; status = 'ok'; counts = $seedCounts }) }).status -eq 'fail') -and ((Get-SkelSeedSubCheck -Run @{ Status = 'Succeeded'; ExitCode = 4; Result = $null; Steps = @(@{ mode = 'seed'; status = 'ok'; counts = $seedCounts }) }).status -eq 'fail'))
Assert 'seed contract: GS-08 uses Get-SkelSeedSubCheck and the run date of the seed calendar check, and no longer treats not-built as expected' (($cks -match '(?s)function Invoke-SkelCheckPrivateDataPath.*?Get-SkelSeedSubCheck -Run \$run.*?function Get-SkelHeader') -and ($cks -match 'Resolve-SkelSeedRunDate') -and ($cks -notmatch 'not built at the skeleton') -and ($cks -notmatch "expected' \} else \{ 'payload ran'"))

# ---- DEV-070: a Succeeded job whose log lines were not ingested yet is `blocked` (with the reason), never `fail`; the wait is 1200 s ---------------------------------------------------
$niRun = @{ RunId = 'r9'; ExecutionName = 'job-ops-runner-skel-qa1m1hq'; Status = 'Succeeded'; ExitCode = 0; Result = $null; Steps = @() }
$niSeed = Get-SkelSeedSubCheck -Run $niRun -RunDate '2026-11-23'
$niPre = Get-SkelOpsPrepareSubCheck -Run $niRun
Assert 'DEV-070: Succeeded, exit 0, no result line and no step line read (ingestion 7 min 41 s late): the seed sub-check is blocked, names the reason and the execution, and is not fail' (($niSeed.status -eq 'blocked') -and ($niSeed.detail -match 'not failed') -and ($niSeed.detail -match 'ingestion lags') -and ($niSeed.detail -match 'job-ops-runner-skel-qa1m1hq'))
Assert 'DEV-070: the schema / sql-users / sql-ping sub-check is blocked in the same case ("steps: " empty), with the reason' (($niPre.status -eq 'blocked') -and ($niPre.detail -match 'unknown, not failed') -and ($niPre.detail -match '0 of 3'))
Assert 'DEV-070: only some step lines ingested (schema ok), no result line, Succeeded: still blocked, not fail' ((Get-SkelOpsPrepareSubCheck -Run @{ RunId = 'r9'; Status = 'Succeeded'; ExitCode = 0; Result = $null; Steps = @(@{ mode = 'schema'; status = 'ok' }) }).status -eq 'blocked')
Assert 'DEV-070: the three steps read ok = pass; a step read with another status, or a result line without the steps, or a failed execution = fail (a real failure is never softened)' (((Get-SkelOpsPrepareSubCheck -Run @{ RunId = 'r1'; Status = 'Succeeded'; ExitCode = 0; Result = @{ status = 'ok' }; Steps = @(@{ mode = 'schema'; status = 'ok' }, @{ mode = 'sql-users'; status = 'ok' }, @{ mode = 'sql-ping'; status = 'ok' }, @{ mode = 'seed'; status = 'ok' }) }).status -eq 'pass') -and ((Get-SkelOpsPrepareSubCheck -Run @{ RunId = 'r1'; Status = 'Failed'; ExitCode = 4; Result = @{ status = 'failed'; exitCode = 4 }; Steps = @(@{ mode = 'schema'; status = 'ok' }, @{ mode = 'sql-users'; status = 'failed' }) }).status -eq 'fail') -and ((Get-SkelOpsPrepareSubCheck -Run @{ RunId = 'r1'; Status = 'Succeeded'; ExitCode = 0; Result = @{ status = 'ok' }; Steps = @() }).status -eq 'fail') -and ((Get-SkelOpsPrepareSubCheck -Run @{ RunId = 'r1'; Status = 'Failed'; ExitCode = 1; Result = $null; Steps = @() }).status -eq 'fail'))
Assert 'DEV-070: the Private phase waits 1200 s for the job log of the schema / seed run and of the net-check run, and uses the testable sub-check function' (($cks -match "(?s)Invoke-OpsRunner -Mode 'schema', 'sql-users', 'sql-ping', 'seed'.*?-LogWaitSeconds 1200") -and ($cks -match "Invoke-OpsRunner -Mode 'net-check'.*?-LogWaitSeconds 1200") -and ($cks -match 'Get-SkelOpsPrepareSubCheck -Run \$run'))

# ---- DEV-071 / DEV-072: GS-05 on the warm window (an earlier revision rule), the cold figure and needs_human --------------------------------------------------------------------------------
$tmCold = Get-SkelGs05TimingSubCheck -Name 'cold' -Metrics @{ registerToFirstToolSec = 120.1; stepStartToFirstToolSec = 5.6 } -ThresholdSeconds 90 -InformationOnly
Assert 'DEV-071: the fully cold figure (120.1 s) is recorded as info, compared in words, and never fails (Resolve-CheckStatus ignores info)' (($tmCold.status -eq 'info') -and ($tmCold.detail -match 'over 90 s') -and ($tmCold.detail -match 'never fails GS-05') -and ($tmCold.detail -match '120.1') -and ((Resolve-CheckStatus -SubChecks @($tmCold, (New-SubCheck -Name 'x' -Status 'pass'))) -eq 'pass'))
$tmW = @(90.0, 90.1, $null) | ForEach-Object { Get-SkelGs05TimingSubCheck -Name 'warm window' -Metrics @{ registerToFirstToolSec = $_; stepStartToFirstToolSec = 5.6 } -ThresholdSeconds 90 }
Assert 'DEV-071: the gating warm-window run passes at or under 90 s, fails over it and when it cannot be measured' (($tmW[0].status -eq 'pass') -and ($tmW[1].status -eq 'fail') -and ($tmW[2].status -eq 'fail') -and ($tmW[2].detail -match 'not measurable') -and ((Get-SkelGs05TimingSubCheck -Name 'w' -Metrics $null -ThresholdSeconds 90).status -eq 'fail'))
$stOk = @{ poll = @{ status = 'ok'; detail = @{ finalState = 'EXTRACTED'; overlays = @{ manual_queue = $false } } }; report = @{ detail = @{ events = @(@{ type = 'agent_step_completed' }) } } }
$stNh = @{ poll = @{ status = 'ok'; detail = @{ finalState = 'EXTRACTED'; overlays = @{ manual_queue = $true }; needsHuman = $true } } }
$stNhEvent = @{ poll = @{ status = 'ok'; detail = @{ finalState = 'EXTRACTED'; overlays = @{ manual_queue = $false } } }; report = @{ detail = @{ events = @(@{ type = 'agent_step_completed' }, @{ type = 'manual_queue_entered' }) } } }
Assert 'DEV-072: the extraction outcome is EXTRACTED, needs_human (overlay, needsHuman flag or a manual_queue_entered event), not-extracted or unknown' (((Get-SkelExtractionOutcome -Steps $stOk).outcome -eq 'EXTRACTED') -and ((Get-SkelExtractionOutcome -Steps $stNh).outcome -eq 'needs_human') -and ((Get-SkelExtractionOutcome -Steps $stNhEvent).outcome -eq 'needs_human') -and ((Get-SkelExtractionOutcome -Steps @{ poll = @{ status = 'failed'; detail = @{ finalState = 'RECEIVED' } } }).outcome -eq 'not-extracted') -and ((Get-SkelExtractionOutcome -Steps @{}).outcome -eq 'unknown'))
$dist = Get-SkelOutcomeDistribution -Outcomes @('EXTRACTED', 'needs_human', 'EXTRACTED', 'unknown')
$oc = New-SkelExtractionOutcomeSubCheck -Label 'warm window' -Outcome (Get-SkelExtractionOutcome -Steps $stNh)
Assert 'DEV-072: the outcome distribution and the per-run outcome are info sub-checks (the final deployment extraction-quality item), never counted' (($dist.EXTRACTED -eq 2) -and ($dist.needs_human -eq 1) -and ($dist.other -eq 1) -and ($dist.text -match 'EXTRACTED 2, needs_human 1') -and ($oc.status -eq 'info') -and ($oc.detail -match 'designed outcome') -and ($oc.name -match 'the final deployment'))
$inf = @(ConvertTo-SkelInformationSubChecks -SubChecks @((New-SubCheck -Name 'register: x' -Status 'pass' -Detail 'ok'), (New-SubCheck -Name 'workflow: presentation reached EXTRACTED' -Status 'fail' -Detail 'final state RECEIVED')) -Prefix 'cold run: ')
Assert 'DEV-071: the functional sub-checks of a run that only informs GS-05 keep a pass and turn a fail into info (with its own status in the text)' (($inf[0].status -eq 'pass') -and ($inf[1].status -eq 'info') -and ($inf[1].detail -match '^\(fail, information only\)') -and ($inf[1].name -match '^cold run: '))
Assert 'DEV-071: minReplicas is read from properties.template.scale (absent = 0)' (((Get-SkelMinReplicas -App ([pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ scale = [pscustomobject]@{ minReplicas = 1; maxReplicas = 3 } } } })) -eq 1) -and ((Get-SkelMinReplicas -App ([pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ scale = [pscustomobject]@{ maxReplicas = 3 } } } })) -eq 0) -and ((Get-SkelMinReplicas -App $null) -eq 0))
Assert 'DEV-072: GS-04 (HP-1) still requires EXTRACTED: it does not pass -AcceptNeedsHuman; only GS-05 (Measure-SkelPresentation) does' (($cks -notmatch "Invoke-SkelHp1Run -Environment \`$Environment -RefPrefix 'GS-HP1'[^\r\n]*AcceptNeedsHuman") -and ($cks -match 'Invoke-SkelHp1Run -Environment \$Environment -RefPrefix \$RefPrefix -AcceptNeedsHuman:\$AcceptNeedsHuman') -and ($cks -match 'acceptNeedsHuman = \$true'))

# the sequence of GS-05: the DEMO_WARM provision (skipped when the estate is already warm), warm-up.ps1, THEN the gating run. No cold run, no SQL-pause wait, DEMO_WARM is not restored.
$gsFake = Join-Path $tmp 'gs05root'; New-Item -ItemType Directory -Force -Path (Join-Path $gsFake 'scripts/hooks') | Out-Null
Set-Content -Path (Join-Path $gsFake 'scripts/hooks/warm-up.ps1') -Value 'param([string]$EnvironmentName) $global:GsSeq.Add("warmup:$EnvironmentName")' -Encoding utf8
$orig05 = @{}; foreach ($n in 'Get-DemoRoot', 'Measure-SkelPresentation', 'Invoke-SkelProvision', 'Get-SkelWarmState', 'Get-SkelLatestWarmup', 'Get-ApimGatewayRows', 'Set-AzdEnvValue', 'Sync-SkelEnv') { $orig05[$n] = (Get-Command $n -CommandType Function).ScriptBlock }
$global:GsSeq = [System.Collections.Generic.List[string]]::new()
$script:gsVal = @{ 'GS-WARMWIN' = 70.0 }; $script:gsOut = @{ 'GS-WARMWIN' = 'EXTRACTED' }; $script:gsProvFail = $false; $script:gsWarmAtStart = $false; $script:gsLogFailure = ''; $script:gsLatestWarmup = $null; $script:gsRows = $null
function Get-DemoRoot { return $gsFake }
function Measure-SkelPresentation { param($Environment, $RefPrefix, $Label, [switch]$AcceptNeedsHuman) $global:GsSeq.Add("run:$RefPrefix$(if ($AcceptNeedsHuman) { '+nh' })"); return @{ Hp1 = $null; Metrics = @{ registerToFirstToolSec = $script:gsVal[$RefPrefix]; stepStartToFirstToolSec = 5.6 }; Outcome = @{ outcome = $script:gsOut[$RefPrefix]; finalState = 'EXTRACTED' }; LogReadFailure = $script:gsLogFailure; Subs = @((New-SubCheck -Name "workflow: presentation reached EXTRACTED" -Status 'pass' -Detail 'x')) } }
function Invoke-SkelProvision { param($Environment, $LogName, [switch]$NoState) $global:GsSeq.Add("provision:$LogName$(if ($NoState) { '+nostate' })"); if ($script:gsProvFail) { throw 'azd provision failed (exit 1): ServiceLocked' } return [ordered]@{ exitCode = 0; minutes = '9.5' } }
function Get-SkelWarmState { param($Environment) $w = $script:gsWarmAtStart -or (@($global:GsSeq | Where-Object { $_ -like 'provision:*' }).Count -gt 0 -and -not $script:gsProvFail); $n = $(if ($w) { 1 } else { 0 }); $apps = [ordered]@{}; foreach ($k in (Get-SkelWarmApps)) { $apps[$k] = $n }; return @{ envWarm = $w; docsService = $n; mcpAdapters = $n; apps = $apps; notWarm = @(if (-not $w) { Get-SkelWarmApps }); warm = $w } }
function Get-SkelLatestWarmup { param($Environment) return $script:gsLatestWarmup }
function Get-ApimGatewayRows { param($Since, $ApiPrefix, $WorkspaceId) return $script:gsRows }
function Set-AzdEnvValue { param($Name, $Value, $Environment) $global:GsSeq.Add("azd:$Name=$Value") }
function Sync-SkelEnv { param($Environment) }
try {
    $g1 = Invoke-SkelCheckColdStart -Environment 'tskel' -ConfirmProvision { $true } 6>$null
    $seq = @($global:GsSeq)
    $ix = { param($s) [array]::IndexOf($seq, $s) }
    Assert 'GS-05 sequence on a cold estate: DEMO_WARM=true, azd provision (--no-state), warm-up.ps1, THEN the gating run; no cold run, no warm run, no run after the warm-up, no SQL-pause wait, and DEMO_WARM is NOT restored' (((& $ix 'azd:DEMO_WARM=true') -ge 0) -and ((& $ix 'azd:DEMO_WARM=true') -lt (& $ix 'provision:azd-provision-demowarm+nostate')) -and ((& $ix 'provision:azd-provision-demowarm+nostate') -lt (& $ix 'warmup:tskel')) -and ((& $ix 'warmup:tskel') -lt (& $ix 'run:GS-WARMWIN+nh')) -and ((& $ix 'run:GS-WARMWIN+nh') -eq ($seq.Count - 1)) -and (@($seq | Where-Object { $_ -like 'run:*' }).Count -eq 1) -and ($seq -notcontains 'wait-paused') -and ($seq -notcontains 'azd:DEMO_WARM=false')) ($seq -join ' > ')
    Assert 'GS-05: with the warm window at 70 s GS-05 PASSES; there is no cold-run sub-check, and the gating timing is a pass sub-check' (($g1.status -eq 'pass') -and (@($g1.subChecks | Where-Object { $_.name -like 'cold (replicas*' -or $_.name -like 'cold run:*' }).Count -eq 0) -and (@($g1.subChecks | Where-Object { $_.name -like 'warm window*first tool round trip*' -and $_.status -eq 'pass' }).Count -eq 1)) (($g1.subChecks | Where-Object { $_.status -in 'fail', 'blocked' } | ForEach-Object { "$($_.status): $($_.name) $($_.detail)" }) -join ' | ')
    Assert 'GS-05: the gating run accepts needs_human, and the outcome of the gating run is recorded as info (EXTRACTED 1)' ((@($g1.subChecks | Where-Object { $_.name -like 'extraction outcome of the GS-05 gating run*' -and $_.status -eq 'info' -and $_.detail -match 'EXTRACTED 1, needs_human 0' }).Count -eq 1) -and ($g1.evidence.extractionOutcomes.EXTRACTED -eq 1))
    Assert 'GS-05: the evidence carries the replicas read after the provision (all six warm apps), DEMO_WARM is not restored (the estate stays warm; postdown resets it), and the provision is by azd, never az containerapp update' (($g1.evidence.warmReplicas.docsService -eq 1) -and ($g1.evidence.warmReplicas.mcpAdapters -eq 1) -and (@($g1.evidence.warmReplicas.apps.Keys).Count -eq 6) -and (-not $g1.evidence.Contains('demoWarmRestored')) -and (@($g1.subChecks | Where-Object { $_.name -like 'DEMO_WARM stays true*' -and $_.status -eq 'info' }).Count -eq 1) -and (@($g1.subChecks | Where-Object { $_.name -like 'the estate is warm: minReplicas >= 1 on the six warm apps*' -and $_.status -eq 'pass' -and $_.detail -match 'sim-payment-hub 1' }).Count -eq 1) -and ($cks -notmatch "'containerapp',\s*'update'"))

    $global:GsSeq.Clear(); $script:gsVal['GS-WARMWIN'] = 95.0
    $g2 = Invoke-SkelCheckColdStart -Environment 'tskel' -ConfirmProvision { $true } 6>$null
    Assert 'GS-05: a warm window over 90 s FAILS GS-05' (($g2.status -eq 'fail') -and (@($g2.subChecks | Where-Object { $_.name -like 'warm window*first tool round trip*' -and $_.status -eq 'fail' }).Count -eq 1))

    $global:GsSeq.Clear(); $script:gsVal['GS-WARMWIN'] = 70.0; $script:gsOut['GS-WARMWIN'] = 'needs_human'
    $g3 = Invoke-SkelCheckColdStart -Environment 'tskel' -ConfirmProvision { $true } 6>$null
    Assert 'GS-05: needs_human in the gating run is a designed outcome: the timing passes and GS-05 passes' (($g3.status -eq 'pass') -and (@($g3.subChecks | Where-Object { $_.name -like 'extraction outcome of the GS-05 gating run*' -and $_.detail -match 'needs_human 1' }).Count -eq 1))

    $global:GsSeq.Clear(); $script:gsOut['GS-WARMWIN'] = 'EXTRACTED'
    $g4 = Invoke-SkelCheckColdStart -Environment 'tskel' 6>$null
    Assert 'GS-05: without the approval of the DEMO_WARM provision (estate not warm) nothing is changed (no azd value, no provision, no warm-up, no run) and GS-05 is blocked, never pass' (($g4.status -eq 'blocked') -and (@($global:GsSeq | Where-Object { $_ -like 'provision:*' -or $_ -like 'azd:*' -or $_ -like 'warmup:*' -or $_ -like 'run:*' }).Count -eq 0))
    $global:GsSeq.Clear()
    $g5 = Invoke-SkelCheckColdStart -Environment 'tskel' -SkipWarmupVariant 6>$null
    Assert 'GS-05: -SkipWarmupVariant leaves GS-05 blocked and changes nothing' (($g5.status -eq 'blocked') -and (@($global:GsSeq | Where-Object { $_ -like 'provision:*' -or $_ -like 'azd:*' -or $_ -like 'run:*' }).Count -eq 0))

    $global:GsSeq.Clear(); $script:gsProvFail = $true
    $g6 = Invoke-SkelCheckColdStart -Environment 'tskel' -ConfirmProvision { $true } 6>$null
    Assert 'GS-05: a failed DEMO_WARM provision is a failed sub-check, neither warm-up nor the gating run is made, and DEMO_WARM stays as it was set (not restored)' (($g6.status -eq 'fail') -and (@($g6.subChecks | Where-Object { $_.name -like 'azd provision with DEMO_WARM=true*' -and $_.status -eq 'fail' }).Count -eq 1) -and ($global:GsSeq -notcontains 'run:GS-WARMWIN+nh') -and ($global:GsSeq -notcontains 'warmup:tskel') -and ($global:GsSeq -notcontains 'azd:DEMO_WARM=false'))

    # the estate is ALREADY warm (reuse mode keeps it warm between runs): the provision is skipped, the confirmation is never asked
    $global:GsSeq.Clear(); $script:gsProvFail = $false; $script:gsWarmAtStart = $true; $script:askedProv = 0
    $g7 = Invoke-SkelCheckColdStart -Environment 'tskel' -ConfirmProvision { $script:askedProv++; $true } 6>$null
    Assert 'GS-05: an estate that is already warm (a fresh estate is provisioned warm from the start) skips the DEMO_WARM provision (no azd value, no provision, no question), only VERIFIES the six warm apps, runs warm-up.ps1 then the gating run, and passes' (($g7.status -eq 'pass') -and ($script:askedProv -eq 0) -and (@($global:GsSeq | Where-Object { $_ -like 'provision:*' -or $_ -like 'azd:*' }).Count -eq 0) -and (($global:GsSeq -join ' > ') -eq 'warmup:tskel > run:GS-WARMWIN+nh') -and (@($g7.subChecks | Where-Object { $_.name -like 'the estate is warm (DEMO_WARM=true, minReplicas >= 1 on the six warm apps*' -and $_.status -eq 'pass' -and $_.detail -match 'sim-screening 1' }).Count -eq 1)) ($global:GsSeq -join ' > ')
    $script:gsWarmAtStart = $false

    # the gateway logs cannot be read (Log Analytics refused on both routes): the gating timing is BLOCKED with the reason, not a failed timing
    $global:GsSeq.Clear(); $script:gsWarmAtStart = $true
    $savedMeasure = (Get-Command Measure-SkelPresentation -CommandType Function).ScriptBlock
    function Measure-SkelPresentation { param($Environment, $RefPrefix, $Label, [switch]$AcceptNeedsHuman) $global:GsSeq.Add("run:$RefPrefix+nh"); return @{ Hp1 = $null; Metrics = @{ registerToFirstToolSec = $null; stepStartToFirstToolSec = $null; firstToolUtc = $null }; Outcome = @{ outcome = 'EXTRACTED'; finalState = 'EXTRACTED' }; LogReadFailure = 'Log Analytics could not be read: the data API REFUSED the query (HTTP 403 InsufficientAccessError)'; Subs = @() } }
    $g8 = Invoke-SkelCheckColdStart -Environment 'tskel' 6>$null
    $tm = @($g8.subChecks | Where-Object { $_.name -like 'warm window*first tool round trip*' })
    Assert 'DEV-073 GS-05: an unreadable gateway log makes the gating timing blocked (with the 403), never fail' (($g8.status -eq 'blocked') -and ($tm.Count -eq 1) -and ($tm[0].status -eq 'blocked') -and ($tm[0].detail -match 'REFUSED'))
    Set-Item Function:\Measure-SkelPresentation $savedMeasure; $script:gsWarmAtStart = $false

    # the fully cold figure comes from the first HP-1 upload of the estate (information only, no wait): measured, not measurable, not available
    $firstP = Join-Path (Get-SkelDir 'evidence') 'hp1-estate-first.json'
    $null = Write-SkelEvidence -Name 'hp1-estate-first' -Object @{ estateId = ''; t0Utc = '2026-11-24T03:00:00.000Z'; stepStartUtc = '2026-11-24T03:00:05.000Z' }
    $script:gsRows = @(@{ TimeGenerated = '2026-11-24T03:01:52.000Z'; ApiId = 'mcp-tf-extraction'; ResponseCode = 200; Backend = 200 })
    $global:GsSeq.Clear(); $script:gsWarmAtStart = $true
    $g9 = Invoke-SkelCheckColdStart -Environment 'tskel' 6>$null
    $cs = @($g9.subChecks | Where-Object { $_.name -like 'the fully cold first tool round trip*' })
    Assert 'GS-05: the fully cold figure is taken from the first HP-1 upload (112 s here, over 90 s), recorded as info with its caveat, and never changes the verdict' (($cs.Count -eq 1) -and ($cs[0].status -eq 'info') -and ($cs[0].detail -match '112') -and ($cs[0].detail -match 'over 90 s') -and ($cs[0].detail -match 'not a controlled cold measurement') -and ($g9.status -eq 'pass'))
    $script:gsRows = $null
    $g10 = Invoke-SkelCheckColdStart -Environment 'tskel' 6>$null
    Assert 'GS-05: an unreadable gateway log makes the cold figure "not measurable" (info), and a missing HP-1 record makes it "not available" (info); neither fails GS-05' ((@($g10.subChecks | Where-Object { $_.name -like 'the fully cold first tool round trip*' -and $_.status -eq 'info' -and $_.detail -match 'not measurable' }).Count -eq 1) -and ($g10.status -eq 'pass'))
    Remove-Item $firstP -Force
    $g11 = Invoke-SkelCheckColdStart -Environment 'tskel' 6>$null
    Assert 'GS-05: without a first HP-1 record the cold figure is not available (info)' ((@($g11.subChecks | Where-Object { $_.name -like 'the fully cold first tool round trip*' -and $_.status -eq 'info' -and $_.detail -match 'not available' }).Count -eq 1) -and ($g11.status -eq 'pass'))
    $script:gsWarmAtStart = $false

    # the ClamAV warm call answers 401 from the operator machine: information, not a defect
    $cw401 = Get-SkelClamAvWarmSubCheck -Warmup @{ clamav = @{ status = 401; mode = 'unauthenticated'; ready = $false; attempts = 1; settleSec = 45 } }
    $cw200 = Get-SkelClamAvWarmSubCheck -Warmup @{ clamav = @{ status = 200; mode = 'authenticated'; ready = $true; attempts = 1; settleSec = 0 } }
    Assert 'GS-05: the ClamAV warm call 401 is an info sub-check that says it is expected and not a defect (never fail, never blocked); 200 says the daemon is ready; no report is info too' (($cw401.status -eq 'info') -and ($cw401.detail -match 'expected') -and ($cw401.detail -match 'Not a defect') -and ($cw200.status -eq 'info') -and ($cw200.detail -match 'ready') -and ((Get-SkelClamAvWarmSubCheck -Warmup $null).status -eq 'info') -and ((Resolve-CheckStatus -SubChecks @($cw401, (New-SubCheck -Name 'x' -Status 'pass'))) -eq 'pass'))
}
finally {
    foreach ($n in $orig05.Keys) { Set-Item -Path "Function:\$n" -Value $orig05[$n] }
    Remove-Variable GsSeq -Scope Global -ErrorAction SilentlyContinue
}
Assert 'DEV-071: Initialize-SkelEnv starts every run from DEMO_WARM=false (the default is restored on the next run), the Cold phase asks the operator for the DEMO_WARM provision, and postdown resets it' ((((Get-SkelEnvValues -NotifyEmail 'a@b.co').DEMO_WARM) -eq 'false') -and ((Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw) -match "(?s)'Cold' \{.*?Confirm-Gate -Action 'GS-05 warm window: azd env set DEMO_WARM true.*?-ConfirmProvision \`$confirmWarm") -and ((Get-Content (Join-Path $demoRoot 'scripts/hooks/postdown.ps1') -Raw) -match "@\('DEMO_WARM', 'false'\)"))
function Get-SkelToday { return '2026-11-21' }
$sdDate = Resolve-SkelSeedRunDate
Assert 'seed contract: the run date is checked against the dataset calendar coverage by the operator command Resolve-SeedRunDate (2026-11-21 accepted; a date outside the coverage throws before any job starts)' (($sdDate -eq '2026-11-21') -and (@(try { function Get-SkelToday { return '2031-01-01' }; Resolve-SkelSeedRunDate; 'accepted' } catch { $_.Exception.Message }) -match 'outside the banking calendar coverage'))
Remove-Item Function:\Get-SkelToday
. (Join-Path $skelRoot 'lib/SkeletonChecks.ps1')

$okTool = @{ removed = $true }
Assert 'DEV-042/14: cleanup is pass only when nothing is assigned and both agents are gone; fail when an assignment was READ and is still there; inconclusive (unknown) when the read-back or a tool call itself failed' (((Get-SkelCleanupStatus -StillAssigned 0 -ToolB $okTool -ToolC $okTool) -eq 'pass') -and ((Get-SkelCleanupStatus -StillAssigned 1 -ToolB $okTool -ToolC $okTool) -eq 'fail') -and ((Get-SkelCleanupStatus -StillAssigned -1 -ToolB $okTool -ToolC $okTool) -eq 'inconclusive') -and ((Get-SkelCleanupStatus -StillAssigned 0 -ToolB @{ removed = $false; error = 'SSLError' } -ToolC $okTool) -eq 'inconclusive') -and ((Get-SkelCleanupStatus -StillAssigned 0 -ToolB @{ removed = $false; agentGone = $false } -ToolC $okTool) -eq 'fail'))

# DEV-047: the read-back after the role delete backs off while Graph still shows the assignment
$script:rvBackoffs = [System.Collections.Generic.List[double]]::new(); $script:rvReads = 0; $script:rvLag = 3
function Start-SkelBackoff { param([double]$Seconds) $script:rvBackoffs.Add($Seconds) }
function Get-SkelNegativePrincipalId { param($Variant) return "pid-$Variant" }
function Get-SkelToolsRoleAssignments { param($Environment, $PrincipalId)
    $script:rvReads++
    $still = ($script:rvReads -le (1 + $script:rvLag))   # the first read finds the assignment; after the delete, `rvLag` stale reads follow
    return @{ ToolsSpId = 'tools-sp'; RoleId = 'role-1'; ReadOk = $true; Error = ''; Assignments = $(if ($still) { @(@{ id = 'a1'; appRoleId = 'role-1' }) } else { @() }) } }
function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail, $Headers) return $null }
$rv = Revoke-SkelBRole -Environment 'skel' -Variant 'norole'
Assert 'DEV-047: a role assignment that Graph still shows for 3 reads after its delete is NOT "still assigned": the read-back backs off (2, 4, 8 s) and the result is 0' (($rv.stillAssigned -eq 0) -and ($rv.removed -eq 1) -and (($script:rvBackoffs -join ',') -eq '2,4,8'))
$script:rvBackoffs.Clear(); $script:rvReads = 0; $script:rvLag = 100
$rv2 = Revoke-SkelBRole -Environment 'skel' -Variant 'norole'
Assert 'DEV-047: an assignment that never goes away stays visible after the bounded read-back (4 waits) and is reported as still assigned (1)' (($rv2.stillAssigned -eq 1) -and ($script:rvBackoffs.Count -eq 4))
Remove-Item Function:\Start-SkelBackoff, Function:\Get-SkelNegativePrincipalId, Function:\Get-SkelToolsRoleAssignments
. (Join-Path $skelRoot 'lib/SkeletonClient.ps1')

Assert 'DEV-045: GS-04 accepts a cache hit once real Document Intelligence was proven on this estate (marker hp1-real-di)' (($cks -match 'hp1-real-di') -and ($cks -match 'Get-Hp1SubChecks -Steps \$r\.Run\.Steps -ExpectRealDi:\$expectReal'))

# DEV-032 / DEV-035 in the harness teardown
Assert 'DEV-032: the agent-deletion record of predown is a pass when every agent was deleted, info (never fail) when it is missing or reports a failure' (((Get-SkelAgentDeleteSubCheck -Record ([pscustomobject]@{ deleteAll = $true; deleted = 12; failed = 0; projects = @(1, 2, 3, 4, 5, 6) })).status -eq 'pass') -and ((Get-SkelAgentDeleteSubCheck -Record $null).status -eq 'info') -and ((Get-SkelAgentDeleteSubCheck -Record ([pscustomobject]@{ status = 'failed'; error = 'Foundry unreachable' })).status -eq 'info') -and ((Get-SkelAgentDeleteSubCheck -Record ([pscustomobject]@{ deleted = 1; failed = 2 })).status -eq 'info'))
$idRep = [pscustomobject]@{ agentIdentityResidue = @([pscustomobject]@{ role = 'blueprint'; kind = 'application'; id = 'c6a14c1c-4f17-4420-bd7b-bdc868f82e48'; appId = 'x'; displayName = 'aif-cs22demo-skel-l3sas-tf-extraction-7425a-AgentIdentityBlueprint' }); adminSteps = @('ADMIN ACTION ...') }
$idSub = Get-SkelAgentIdentityResidueSubCheck -Report $idRep
Assert 'DEV-035: remaining Foundry Agent ID objects are reported as INFO with their exact IDs and the admin steps (a project decision: not a teardown failure)' (($idSub.status -eq 'info') -and ($idSub.detail -match 'c6a14c1c-4f17-4420-bd7b-bdc868f82e48') -and (@($idSub.evidence.adminSteps).Count -eq 1) -and ($null -eq (Get-SkelAgentIdentityResidueSubCheck -Report ([pscustomobject]@{ agentIdentityResidue = @() }))))
$vtRows = Get-VerifyTeardownSubChecks -Report ([pscustomobject]@{ rows = @([pscustomobject]@{ id = 'foundry-agent-identities'; item = '6'; title = 'No Foundry-created Entra Agent ID object left'; status = 'warn'; detail = 'RESIDUE ...' }); summary = @{ pass = 0; fail = 0; warn = 1; skipped = 0 }; ok = $true })
Assert 'DEV-035: the verify-teardown warn row for Agent ID objects is info in GS-07 and the summary still passes' ((@($vtRows | Where-Object { $_.name -like '*Agent ID*' })[0].status -eq 'info') -and (@($vtRows | Where-Object { $_.name -like 'verify-teardown summary*' })[0].status -eq 'pass'))
# ---- GS3: W rows of the known-noise list, role-assignment label, value checks ----------------------------------------------------------------
$raId = "[extensionResourceId('/subscriptions/s/resourceGroups/rg/providers/Microsoft.ContainerRegistry/registries/cr1', 'Microsoft.Authorization/roleAssignments', guid('/subscriptions/s/resourceGroups/rg/providers/Microsoft.ContainerRegistry/registries/cr1', reference('/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-x', '2024-11-30').principalId, '/subscriptions/s/providers/Microsoft.Authorization/roleDefinitions/7f951dda-4ed3-4680-a7ca-43fe172d538d'))]"
Assert 'GS3: an unevaluated role-assignment ID is labelled roleassignments, not roledefinitions' (((Get-ResourceTypeFromId $raId) -eq 'microsoft.authorization/roleassignments') -and ((Get-ResourceTypeFromId '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/x/databases/y') -eq 'microsoft.sql/servers/databases'))
$wRows = @(
    [ordered]@{ resourceId = $raId; type = (Get-ResourceTypeFromId $raId); changeType = 'Unsupported'; paths = @() }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-x'; type = 'microsoft.managedidentity/userassignedidentities'; changeType = 'Modify'; paths = @('properties') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/a/namedValues/tf-agent-oid-extraction'; type = 'microsoft.apimanagement/service/namedvalues'; changeType = 'Modify'; paths = @('properties.value') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/a/apis/mcp-tf-extraction-rest'; type = 'microsoft.apimanagement/service/apis'; changeType = 'Modify'; paths = @('properties.description', 'properties.isAgent', 'properties.serviceUrl', 'properties.subscriptionKeyParameterNames.header') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-x'; type = 'microsoft.app/containerapps'; changeType = 'Modify'; paths = @('properties.configuration.ingress.traffic', 'properties.template.containers[0].env[10].value') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/s/databases/d'; type = 'microsoft.sql/servers/databases'; changeType = 'Modify'; paths = @('properties.createMode', 'properties.minCapacity', 'sku.capacity', 'sku.tier') }
)
$wc = Get-WhatIfClassification -Rows $wRows
Assert 'GS3: the W01, W02, W03, W05, W26, W27, W28 rows of the earlier-run what-if are noise, and the K1 paths of W19 stay never-noise with the value check named (unevaluated role assignments, identities, runtime env values, traffic, RP-added API fields, runtime named values)' ((@($wc.unexplained).Count -eq 1) -and (@($wc.noise).Count -eq 5) -and (($wc.unexplained[0].reason) -match 'W19 value check') -and (($wc.unexplained[0].reason) -match 'never-noise') -and (@(@('W01', 'W02', 'W03', 'W05', 'W26', 'W27', 'W28') | Where-Object { $wc.observedRules -notcontains $_ }).Count -eq 0))
$nv = Get-WhatIfClassification -Rows @(
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/a/namedValues/tf-tools-audience'; type = 'microsoft.apimanagement/service/namedvalues'; changeType = 'Modify'; paths = @('properties.value') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/a/apis/mcp-tf-extraction'; type = 'microsoft.apimanagement/service/apis'; changeType = 'Modify'; paths = @('properties.serviceUrl') })
Assert 'GS3: the idMatch of W27 and W28 keeps a change of ANOTHER named value (tf-tools-audience) or of an MCP (non-REST) API serviceUrl unexplained' (@($nv.unexplained).Count -eq 2)
$wv = Get-WhatIfClassification -Rows @(
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-x/authConfigs/current'; type = 'microsoft.app/containerapps/authconfigs'; changeType = 'Modify'; paths = @('properties.identityProviders.azureActiveDirectory.validation.defaultAuthorizationPolicy.allowedApplications[0]') }
    [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/jobs/j'; type = 'microsoft.app/jobs'; changeType = 'Modify'; paths = @('properties.template.containers[0].image') })
Assert 'GS3 W08/W09: allowedApplications and the job image stay unexplained (never-noise) and the reason names the value check the deployer makes' ((@($wv.unexplained).Count -eq 2) -and (($wv.unexplained | ForEach-Object { $_.reason }) -join '|' -match 'W08 value check') -and (($wv.unexplained | ForEach-Object { $_.reason }) -join '|' -match 'W09 value check'))
Assert 'GS3: template rows that were FIXED (W04 registry server, W20 container scopes, W22 subnet policy, W23 link resolution) have no rule: if they come back they are real' ((@((Get-WhatIfClassification -Rows @(
        [ordered]@{ resourceId = '/x/providers/Microsoft.Storage/storageAccounts/s/blobServices/default/containers/c'; type = 'microsoft.storage/storageaccounts/blobservices/containers'; changeType = 'Modify'; paths = @('properties.defaultEncryptionScope') }
        [ordered]@{ resourceId = '/x/providers/Microsoft.Network/virtualNetworks/v/subnets/snet-cae'; type = 'microsoft.network/virtualnetworks/subnets'; changeType = 'Modify'; paths = @('properties.privateEndpointNetworkPolicies') })).unexplained).Count -eq 2))

# ---- DEV-058: W08 / W09 / W19 are compared with the live estate (read-only) and classified as noise on a match ----------------------------------------
$cidA = 'aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa'; $cidB = 'bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb'
$apPath = 'properties.identityProviders.azureActiveDirectory.validation.defaultAuthorizationPolicy.allowedApplications'
function New-AuthBody($list) { return [pscustomobject]@{ properties = [pscustomobject]@{ identityProviders = [pscustomobject]@{ azureActiveDirectory = [pscustomobject]@{ validation = [pscustomobject]@{ defaultAuthorizationPolicy = [pscustomobject]@{ allowedApplications = @($list) } } } } } } }
$w08Id = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-x/authConfigs/current'
$w08Path = "$apPath[0]"
$k = Get-WhatIfValueCheckKind -Type 'microsoft.app/containerapps/authconfigs' -ChangeType 'Modify' -Paths @($w08Path, 'properties.login.x')
Assert 'DEV-058: Get-WhatIfValueCheckKind names W08 for allowedApplications and keeps the other paths apart; Create rows, allowedAudiences and other types get no kind' (($k.kind -eq 'W08') -and (@($k.valuePaths).Count -eq 1) -and (@($k.restPaths) -contains 'properties.login.x') -and ($null -eq (Get-WhatIfValueCheckKind -Type 'microsoft.app/containerapps/authconfigs' -ChangeType 'Create' -Paths @($w08Path))) -and ($null -eq (Get-WhatIfValueCheckKind -Type 'microsoft.app/containerapps/authconfigs' -ChangeType 'Modify' -Paths @('properties.identityProviders.azureActiveDirectory.validation.allowedAudiences[0]'))) -and ($null -eq (Get-WhatIfValueCheckKind -Type 'microsoft.storage/storageaccounts' -ChangeType 'Modify' -Paths @($w08Path))))
$c08a = Compare-WhatIfValueCheck -Kind 'W08' -After (New-AuthBody @("[reference('x').clientId]", "[reference('y').clientId]")) -Live (New-AuthBody @($cidA, $cidB)) -KnownClientIds @($cidA, $cidB, 'cccccccc-3333-4333-8333-cccccccccccc')
$c08b = Compare-WhatIfValueCheck -Kind 'W08' -After (New-AuthBody @($cidA.ToUpperInvariant(), $cidB)) -Live (New-AuthBody @($cidB, $cidA))
$c08c = Compare-WhatIfValueCheck -Kind 'W08' -After (New-AuthBody @('[x]', '[y]')) -Live (New-AuthBody @($cidA, 'dddddddd-4444-4444-8444-dddddddddddd')) -KnownClientIds @($cidA, $cidB)
$c08d = Compare-WhatIfValueCheck -Kind 'W08' -After (New-AuthBody @('[x]', '[y]')) -Live (New-AuthBody @($cidA)) -KnownClientIds @($cidA)
$c08e = Compare-WhatIfValueCheck -Kind 'W08' -After (New-AuthBody @('[x]')) -Live (New-AuthBody @($cidA)) -KnownClientIds @()
Assert 'DEV-058 W08: runtime expressions match when the live entries are all ID_*_CLIENT_ID values and the counts agree; literal client IDs match as sets (case-insensitive); a foreign entry, a different count, an empty environment or an unreadable resource do not' ($c08a.match -and $c08b.match -and -not $c08c.match -and ($c08c.detail -match '1 live allowedApplications entry is not') -and -not $c08d.match -and -not $c08e.match -and -not (Compare-WhatIfValueCheck -Kind 'W08' -After $null -Live $null).match)
$acrOk = { param($acr, $ref) return @{ ok = $true; tags = @('ctx-36432e3bdb23') } }
$acrNoTag = { param($acr, $ref) return @{ ok = $true; tags = @('latest') } }
$acrMissing = { param($acr, $ref) return @{ ok = $false; tags = @() } }
function New-JobBody($img) { return [pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ containers = @([pscustomobject]@{ image = $img }) } } } }
$dg = 'sha256:' + ('a' * 64)
$c09a = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody 'mcr.microsoft.com/k8se/quickstart-jobs:latest') -Live (New-JobBody "acrx.azurecr.io/ops-runner@$dg") -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
$c09b = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody '[x]') -Live (New-JobBody 'acrx.azurecr.io/ops-runner:ctx-36432e3bdb23') -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
$c09c = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody '[x]') -Live (New-JobBody "acrx.azurecr.io/ops-runner@$dg") -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrNoTag
$c09d = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody '[x]') -Live (New-JobBody 'mcr.microsoft.com/k8se/quickstart-jobs:latest') -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
$c09e = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody '[x]') -Live (New-JobBody 'acrx.azurecr.io/ops-runner:ctx-1abc') -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrMissing
$c09f = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody '[x]') -Live (New-JobBody 'evil.azurecr.io/ops-runner:ctx-1abc') -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
$c09g = Compare-WhatIfValueCheck -Kind 'W09' -After (New-JobBody 'acrx.azurecr.io/other:1') -Live (New-JobBody 'acrx.azurecr.io/other:1') -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
Assert 'DEV-058 W09: a live ops-runner image (digest with a ctx- tag, or a ctx- tag) that exists in the estate registry matches; the placeholder, a digest without ctx- tag, a missing image and a foreign registry do not; an equal predicted literal image matches' ($c09a.match -and $c09b.match -and -not $c09c.match -and -not $c09d.match -and ($c09d.detail -match 'placeholder') -and -not $c09e.match -and -not $c09f.match -and $c09g.match)
function New-DbBody($min, $cap, $pause, $name, $tier) { return [pscustomobject]@{ sku = [pscustomobject]@{ name = $name; tier = $tier; capacity = $cap }; properties = [pscustomobject]@{ minCapacity = $min; autoPauseDelay = $pause } } }
$liveDb = New-DbBody 0.5 2 60 'GP_S_Gen5' 'GeneralPurpose'
$c19a = Compare-WhatIfValueCheck -Kind 'W19' -After (New-DbBody 0.5 2 60 'GP_S_Gen5' 'GeneralPurpose') -Live $liveDb
$c19b = Compare-WhatIfValueCheck -Kind 'W19' -After (New-DbBody 0.5 2 60 'GP_S_Gen5' 'GeneralPurpose') -Live (New-DbBody 1 2 60 'GP_S_Gen5' 'GeneralPurpose')
$c19c = Compare-WhatIfValueCheck -Kind 'W19' -After (New-DbBody 0.5 4 60 'GP_S_Gen5' 'GeneralPurpose') -Live $liveDb
$c19d = Compare-WhatIfValueCheck -Kind 'W19' -After $null -Live $liveDb
Assert 'DEV-058 W19: the live K1 values (0.5, 2, 60, GP_S_Gen5) with equal predicted values match under fr-FR; a live minCapacity of 1 or a predicted capacity that differs from the live one do not' ($c19a.match -and $c19d.match -and -not $c19b.match -and ($c19b.detail -match 'minCapacity') -and -not $c19c.match -and ($c19c.detail -match 'sku.capacity'))
$w08Row = [ordered]@{ resourceId = $w08Id; type = 'microsoft.app/containerapps/authconfigs'; changeType = 'Modify'; paths = @($w08Path); after = (New-AuthBody @('[a]')) }
$w08Row2 = [ordered]@{ resourceId = "$w08Id-2"; type = 'microsoft.app/containerapps/authconfigs'; changeType = 'Modify'; paths = @($w08Path, 'properties.identityProviders.azureActiveDirectory.login.x'); after = (New-AuthBody @('[a]')) }
$w08Row3 = [ordered]@{ resourceId = "$w08Id-3"; type = 'microsoft.app/containerapps/authconfigs'; changeType = 'Modify'; paths = @($w08Path, 'properties.somethingNew'); after = (New-AuthBody @('[a]')) }
$w09Row = [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/jobs/j'; type = 'microsoft.app/jobs'; changeType = 'Modify'; paths = @('properties.template.containers[0].image'); after = (New-JobBody '[x]') }
$w19Row = [ordered]@{ resourceId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.Sql/servers/s/databases/d'; type = 'microsoft.sql/servers/databases'; changeType = 'Modify'; paths = @('properties.createMode', 'properties.minCapacity', 'sku.capacity', 'sku.tier'); after = (New-DbBody 0.5 2 60 'GP_S_Gen5' 'GeneralPurpose') }
$vRows = @($w08Row, $w08Row2, $w08Row3, $w09Row, $w19Row)
$vCls = Get-WhatIfClassification -Rows $vRows
$liveMap = @{ $w08Id = (New-AuthBody @($cidA)); "$w08Id-2" = (New-AuthBody @($cidA)); "$w08Id-3" = (New-AuthBody @($cidA)); $w09Row.resourceId = (New-JobBody 'acrx.azurecr.io/ops-runner:ctx-36432e3bdb23'); $w19Row.resourceId = $liveDb }
$script:readIds = [System.Collections.Generic.List[string]]::new()
$readLive = { param($id, $type) $script:readIds.Add("$type"); return $liveMap[$id] }
$vRes = Resolve-WhatIfValueRows -Classification $vCls -Rows $vRows -ReadLive $readLive -KnownClientIds @($cidA) -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
Assert 'DEV-058: before the live check the five rows are unexplained (never-noise by design: the regex is not loosened)' (@($vCls.unexplained).Count -eq 5)
Assert 'DEV-058: a matching W08 (with a known-noise companion path), W09 and W19 row become noise with the rule IDs; a W08 row with an unknown extra path stays unexplained' ((@($vRes.noise).Count -eq 4) -and (@($vRes.unexplained).Count -eq 1) -and ($vRes.unexplained[0].resourceId -eq "$w08Id-3") -and (@($vRes.observedRules) -contains 'W08') -and (@($vRes.observedRules) -contains 'W09') -and (@($vRes.observedRules) -contains 'W19') -and (@($vRes.notSeenRules) -notcontains 'W19') -and (@($vRes.noise | Where-Object { $_.resourceId -eq "$w08Id-2" })[0].rules -contains 'W08'))
Assert 'DEV-058: the value checks are recorded without any payload (rule, resource, result, paths, detail) and every read was a GET of the changed resource' ((@($vRes.valueChecks).Count -eq 4) -and ((@($vRes.valueChecks | ForEach-Object { $_.Keys } | Sort-Object -Unique) -join ',') -eq 'detail,paths,resource,result,rule,type') -and (($vRes.valueChecks | ConvertTo-Json -Depth 5) -notmatch [regex]::Escape($cidA)) -and (@($script:readIds).Count -eq 4))
$liveMap[$w19Row.resourceId] = (New-DbBody 1 2 60 'GP_S_Gen5' 'GeneralPurpose'); $liveMap.Remove($w09Row.resourceId)
$vRes2 = Resolve-WhatIfValueRows -Classification $vCls -Rows $vRows -ReadLive $readLive -KnownClientIds @($cidA) -AcrLoginServer 'acrx.azurecr.io' -ImageExists $acrOk
Assert 'DEV-058: a live K1 value that differs, or a live resource that cannot be read, keeps the row unexplained with the value-check reason (never a silent pass)' ((@($vRes2.unexplained).Count -eq 3) -and (@($vRes2.unexplained | Where-Object { $_.reason -match 'W19 value check against the live estate failed.*minCapacity' }).Count -eq 1) -and (@($vRes2.unexplained | Where-Object { $_.reason -match 'W09 value check against the live estate failed.*could not be read' }).Count -eq 1))
$vRes3 = Resolve-WhatIfValueRows -Classification $vCls -Rows $vRows -ReadLive { throw 'ARM 503' } -KnownClientIds @($cidA)
Assert 'DEV-058: a read that throws is an unexplained row with the redacted message, not a crash' ((@($vRes3.unexplained).Count -eq 5) -and (@($vRes3.noise).Count -eq 0) -and (@($vRes3.unexplained | Where-Object { $_.reason -match 'ARM 503' }).Count -ge 1))
$provSrc = Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw
Assert 'DEV-058: Invoke-SkelWhatIf runs the live value checks on the SECOND what-if only, read-only (GET and an ACR read), and stores the comparison, not the payloads' (($provSrc -match "\`$Label -eq 'second' -and @\(\`$cls\.unexplained\)\.Count -gt 0") -and ($provSrc -match "-Method GET -IdPath \`$id -ApiVersion \`$api -AllowFail") -and ($provSrc -match "'manifest', 'show-metadata'") -and ($provSrc -match "valueChecks = @\(Get-Prop \`$cls 'valueChecks'"))

# ---- DEV-059: GS-03 with an HP-1 record that has no report step is `blocked`, never a crash ----------------------------------------------------------
$svG3 = @{}; foreach ($fn in 'Get-DemoIdentity', 'Get-RoleAssignmentsOf') { $svG3[$fn] = $(if (Test-Path "Function:\$fn") { (Get-Item "Function:\$fn").ScriptBlock } else { $null }) }
function Get-DemoIdentity { param($Service) return @{ principalId = 'pid-workflow' } }
function Get-RoleAssignmentsOf { param($PrincipalId) return @(@{ role = 'Cognitive Services User'; scope = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/acct-x' }) }
$env:FOUNDRY_ACCOUNT_NAME = 'acct-x'
$hp1File = Join-Path (Get-SkelDir 'evidence') 'hp1-first.json'
foreach ($variant in @(@{ name = 'report: null'; body = @{ presentationRef = 'GS-HP1-1'; report = $null } }, @{ name = 'no report property'; body = @{ presentationRef = 'GS-HP1-1' } })) {
    $null = Write-SkelEvidence -Name 'hp1-first' -Object $variant.body
    $g3 = $null; $g3Err = Throws { $script:g3 = Invoke-SkelCheckFunctionToResponses -Environment 'tskel' 6>$null }
    Assert "DEV-059: an HP-1 record with $($variant.name) gives a GS-03 record with a blocked sub-check, not a crash" (($null -eq $g3Err) -and ($script:g3.status -eq 'blocked') -and (@($script:g3.subChecks | Where-Object { $_.status -eq 'blocked' -and $_.name -eq 'HP-1 report' }).Count -eq 1) -and (Test-Path (Join-Path (Get-SkelDir 'results') 'GS-03.json'))) $g3Err
}
$null = Write-SkelEvidence -Name 'hp1-first' -Object @{ presentationRef = 'GS-HP1-1'; report = @{ distinctFoundryRunIds = 1; events = @(@{ type = 'agent_step_completed'; withFoundryRunId = 1 }); proposals = @(@{ agent = 'tf-extraction'; version = '1'; inputTokens = 10; outputTokens = 5 }); toolApprovals = @{ requests = 0 } } }
$g3ok = Invoke-SkelCheckFunctionToResponses -Environment 'tskel' 6>$null
Assert 'DEV-059: a complete HP-1 report still passes GS-03 (Get-Prop reads give the same result as the property reads did)' ($g3ok.status -eq 'pass')
Remove-Item $hp1File -Force
foreach ($fn in $svG3.Keys) { if ($svG3[$fn]) { Set-Item "Function:\$fn" $svG3[$fn] } else { Remove-Item "Function:\$fn" -ErrorAction SilentlyContinue } }

# ---- DEV-061: a failed second provision still writes GS-02 with the sub-checks gathered before it --------------------------------------------------
$svP = @{}; foreach ($fn in 'Get-ApimServiceId', 'Invoke-Arm', 'Invoke-WebRequest', 'Invoke-Az', 'Invoke-SkelNegativeAgentChecks', 'Invoke-SkelClient', 'Invoke-SkelRefusalAttempts', 'Get-SkelExtractionEnvelope', 'Invoke-SkelProvision', 'Start-SkelBackoff') { $svP[$fn] = $(if (Test-Path "Function:\$fn") { (Get-Item "Function:\$fn").ScriptBlock } else { $null }) }
$env:APIM_NAME = 'apim-x'; $env:APIM_MCP_ENDPOINTS = '{"mcp-tf-extraction":"https://apim-x.azure-api.net/mcp-tf-extraction/mcp"}'
$script:provMode = 'throw'; $script:clientLabels = [System.Collections.Generic.List[string]]::new()
$script:ksValue = 'running'; $script:ksClientBlind = $false; $script:ksClientWrites = $true; $script:ksRearmBlocked = $false; $script:ksArmPuts = 0; $script:ksArmEffective = $true; $script:backoffs = 0
function Get-ApimServiceId { param($ResourceGroup, $ApimName) return '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim-x' }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    if ($IdPath -match 'namedValues/tf-ks-extraction$') {   # the kill-switch named value: GET reads it, PUT (the operator safety net) writes it
        if ($Method -eq 'PUT') { $script:ksArmPuts++; if ($script:ksArmEffective) { $script:ksValue = [string]$Body.properties.value }; return $null }
        return [pscustomobject]@{ properties = [pscustomobject]@{ value = $script:ksValue } }
    }
    return [pscustomobject]@{ value = @($script:ToolNames | ForEach-Object { [pscustomobject]@{ name = $_ } }) } }
function Start-SkelBackoff { param($Seconds) $script:backoffs++ }
function Invoke-WebRequest { param($Uri, $Method, $ContentType, $Headers, $Body, [switch]$SkipHttpErrorCheck, $TimeoutSec) return [pscustomobject]@{ StatusCode = 401 } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) return [pscustomobject]@{ AzFailed = $true; Error = 'no token' } }
function Invoke-SkelNegativeAgentChecks { param($Environment, $RolePropagationSeconds) return @((New-SubCheck -Name 'negative agents (mock)' -Status 'pass')) }
function Invoke-SkelClient { param($Environment, $Ops, [switch]$WithFiles, $TimeoutSeconds)
    $steps = @{}
    foreach ($o in $Ops) {
        $script:clientLabels.Add($o.label)
        if ($o.op -eq 'ks' -and $o.params.ContainsKey('value') -and $script:ksClientWrites -and -not ($script:ksRearmBlocked -and $o.params.value -eq 'running')) { $script:ksValue = [string]$o.params.value }   # the client job really runs the op (the workflow writer identity)
        if (-not $script:ksClientBlind) { $steps[$o.label] = @{ status = 'ok'; detail = @{ confirmedSec = 1; before = $script:ksValue } } }   # blind = Log Analytics refused: no line is ever read
    }
    return @{ Steps = $steps; Warnings = @(); Run = @{ RunId = 'r1' } } }
function Invoke-SkelRefusalAttempts { param($Call, $Expect, [switch]$RequireApim, [switch]$RequireBackend, [switch]$IgnoreOk, $Attempts, $WaitSeconds) return @{ Test = @{ ok = $true; summary = @{ "$Expect" = @{ total = 1; byApim = 1 } } }; Calls = @() } }
function Get-SkelExtractionEnvelope { param($Ref) return '{}' }
function Invoke-SkelProvision { param($Environment, $LogName, [switch]$NoState) if ($script:provMode -eq 'throw') { throw 'azd provision failed (exit 1): hook postprovision, step blocklist: RequestConflict Another operation is being performed on the parent resource Bearer abcdefghijklmnop12345; see out/logs/azd-provision-rearm-check.log.' }; return [ordered]@{ exitCode = 0 } }
$null = Remove-Item (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json') -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path (Get-SkelDir 'results') 'GS-02.json') -Force -ErrorAction SilentlyContinue
$g2 = $null; $g2Err = Throws { $script:g2 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null }
$g2File = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json')
Assert 'DEV-061: a failed second provision does not escape: GS-02 is written (status fail) with the sub-checks gathered before it' (($null -eq $g2Err) -and $g2File -and ($g2File.status -eq 'fail') -and (@($g2File.subChecks | Where-Object { $_.name -like 'MCP tool names exposed*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($g2File.subChecks | Where-Object { $_.name -like 'no token at the MCP endpoint*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($g2File.subChecks | Where-Object { $_.name -like 'kill switch tf-ks-extraction set to stopped*' -and $_.status -eq 'pass' }).Count -eq 1)) $g2Err
$provFail = @($g2File.subChecks | Where-Object { $_.name -like 'second azd provision*' })
$noRearm = @($g2File.subChecks | Where-Object { $_.name -like 'provision does not re-arm*' })
Assert 'DEV-061: the provision failure is a fail sub-check with the (redacted) hook / ARM message, and the re-arm comparison is blocked, not missing' ((@($provFail).Count -eq 1) -and ($provFail[0].status -eq 'fail') -and ($provFail[0].detail -match 'RequestConflict') -and ($provFail[0].detail -notmatch 'abcdefghijklmnop12345') -and (@($noRearm).Count -eq 1) -and ($noRearm[0].status -eq 'blocked'))
Assert 'DEV-061: the finally still re-arms the kill switch and checks the call passes the APIM gate; ks-after-provision is not read after a failed provision' (($script:clientLabels -contains 'ks-rearm') -and ($script:clientLabels -notcontains 'ks-after-provision') -and (@($g2File.subChecks | Where-Object { $_.name -like 're-arm: tf-ks-extraction set back to running*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($g2File.subChecks | Where-Object { $_.name -like 'after the re-arm the call passes*' }).Count -eq 1))
$script:provMode = 'ok'; $script:clientLabels.Clear()
$g2b = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null
Assert 'DEV-061: a successful second provision still compares the kill switch (pass when it stays stopped)' ((@($g2b.subChecks | Where-Object { $_.name -like 'provision does not re-arm*' -and $_.status -eq 'pass' }).Count -eq 1) -and ($script:clientLabels -contains 'ks-after-provision') -and (@($g2b.subChecks | Where-Object { $_.name -like 'second azd provision*' }).Count -eq 0))
# ---- DEV-064: a crash in the throwaway-agent block is a fail sub-check; GS-02 is written and the kill switch and the second provision still run ---------------------------------
$script:provMode = 'ok'; $script:clientLabels.Clear()
function Invoke-SkelNegativeAgentChecks { param($Environment, $RolePropagationSeconds) throw "The property 'status' cannot be found on this object. Bearer abcdefghijklmnop12345" }
Remove-Item (Join-Path (Get-SkelDir 'results') 'GS-02.json') -Force -ErrorAction SilentlyContinue
$g8 = $null; $g8Err = Throws { $script:g8 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null }
$g8File = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json')
Assert 'DEV-064: a crash in the negative-agent block does not escape: GS-02 is written, the block is ONE fail sub-check with the redacted message' (($null -eq $g8Err) -and $g8File -and ($g8File.status -eq 'fail') -and (@($g8File.subChecks | Where-Object { $_.name -like 'negative-agent checks*' -and $_.status -eq 'fail' -and $_.detail -match "property 'status'" -and $_.detail -notmatch 'abcdefghijklmnop12345' }).Count -eq 1))
Assert 'DEV-064: the kill-switch part, the second provision and the re-arm still run after that crash' (($script:clientLabels -contains 'ks-stop') -and ($script:clientLabels -contains 'ks-after-provision') -and ($script:clientLabels -contains 'ks-rearm') -and (@($g8File.subChecks | Where-Object { $_.name -like 'provision does not re-arm*' -and $_.status -eq 'pass' }).Count -eq 1))
foreach ($fn in $svP.Keys) { if ($svP[$fn]) { Set-Item "Function:\$fn" $svP[$fn] } else { Remove-Item "Function:\$fn" -ErrorAction SilentlyContinue } }
Write-Host ''
Write-Host "Test-Skeleton (before the D-GS11 section): $pass passed, $fail failed"

# ======================================================================================================================
# DEV-073 .. DEV-078, estate reuse mode, GS-05 without the SQL resume
# ======================================================================================================================
$cks = Get-Content (Join-Path $skelRoot 'lib/SkeletonChecks.ps1') -Raw
$prvSrc = Get-Content (Join-Path $skelRoot 'lib/SkeletonProvision.ps1') -Raw
$runSrc = Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw
$reuseSrc = Get-Content (Join-Path $skelRoot 'lib/SkeletonReuse.ps1') -Raw

# ---- DEV-073: a Log Analytics 401 / 403 is a refusal that is reported, and the ARM query route is the fallback ---------------------------------------------------------------------------
. (Join-Path $demoRoot 'scripts/entra/lib/EntraCommon.ps1'); . (Join-Path $demoRoot 'scripts/hooks/lib/Invoke-OpsRunner.ps1')   # an earlier section removed its mocks of Invoke-AzRest and Get-OpsRunnerLogLines (and with them the real functions)
$astC = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $skelRoot 'lib/SkeletonCommon.ps1'), [ref]$null, [ref]$null)
Invoke-Expression (($astC.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-SkelLogQuery' }, $true) | Select-Object -First 1).Extent.Text)   # the REAL Invoke-SkelLogQuery (an earlier section mocks it); dot-sourcing the file would reset the output folder of the tests
$realAzRest = (Get-Command Invoke-AzRest -CommandType Function).ScriptBlock; $realSleep = $null
$script:laMode = 'ok'; $script:laUrls = [System.Collections.Generic.List[string]]::new(); $script:laProxyQueries = [System.Collections.Generic.List[string]]::new(); $script:laProxy400 = 0
$laWs = '11111111-2222-3333-4444-555555555555'
function Start-Sleep { param($Seconds, $Milliseconds) }   # no real waiting in these tests
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail, [switch]$Raw)
    $script:laUrls.Add("$Method $(($Url -split '\?')[0])")
    if ($Url -like 'https://api.loganalytics.io/*') {
        if ($script:laMode -eq 'ok') { return [pscustomobject]@{ tables = @([pscustomobject]@{ columns = @([pscustomobject]@{ name = 'L' }); rows = @(, @('line-1'), , @('line-2')) }) } }
        return [pscustomobject]@{ AzFailed = $true; ExitCode = 403; Error = 'InsufficientAccessError: The provided credentials have insufficient access to perform the requested operation' }
    }
    if ($Url -like '*/api/query?*') {
        $script:laProxyQueries.Add([string]$Body.query)
        if ($script:laMode -eq 'proxy-fails') { return [pscustomobject]@{ AzFailed = $true; ExitCode = 503; Error = 'ServiceUnavailable' } }
        if ($script:laMode -eq 'proxy-400-first' -and $script:laProxyQueries.Count -eq 1) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'SyntaxError: table ContainerAppConsoleLogs not found' } }
        return [pscustomobject]@{ tables = @([pscustomobject]@{ columns = @([pscustomobject]@{ name = 'L' }); rows = @(, @('proxy-line-1')) }) }
    }
    if ($Url -match '/providers/Microsoft\.OperationalInsights/workspaces\?') { return [pscustomobject]@{ value = @([pscustomobject]@{ id = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.OperationalInsights/workspaces/log-x'; properties = [pscustomobject]@{ customerId = $laWs } }) } }
    return $null }
$env:AZURE_RESOURCE_GROUP = 'rg-cs22demo-tskel-sdc'; $savedLaWs = $env:LOG_ANALYTICS_WORKSPACE_ID; $env:LOG_ANALYTICS_WORKSPACE_ID = $laWs
try {
    Reset-LogReadState; $script:laMode = 'refuse'
    $r1 = Invoke-LogAnalyticsQuery -WorkspaceId $laWs -Query 'print 1' -ProxyQuery 'print 2'
    Assert 'DEV-073: a 403 of the data API is NOT "no lines yet": the same query goes through the ARM query route (ARM RBAC), the workspace is resolved by its customerId, and the route answers' (($r1.Ok) -and ($r1.Source -eq 'arm-proxy') -and ($r1.Refused) -and ($r1.DataApiStatus -eq 403) -and (@($r1.Rows).Count -eq 1) -and ($script:laProxyQueries[0] -eq 'print 2') -and (($script:laUrls -join '|') -match 'api/query') -and (($script:laUrls -join '|') -match 'workspaces/log-x/api/query|OperationalInsights/workspaces/log-x/api/query'))
    Assert 'DEV-073: the read state records the refusal (HTTP status, the data API error text) even though the fallback worked' ((Get-LogReadState).ok -and ((Get-LogReadState).source -eq 'arm-proxy') -and ((Get-LogReadState).message -match '403') -and ((Get-LogReadState).message -match 'InsufficientAccessError'))
    Reset-LogReadState; $script:laMode = 'proxy-fails'
    $r2 = Invoke-LogAnalyticsQuery -WorkspaceId $laWs -Query 'print 1'
    Assert 'DEV-073: when the ARM route fails too the read FAILS with the refusal named (403, REFUSED, both routes) and the words that it is not "no lines yet"' ((-not $r2.Ok) -and $r2.Refused -and ($r2.Message -match 'REFUSED') -and ($r2.Message -match '403') -and ($r2.Message -match '503') -and ($r2.Message -match "not 'no lines yet'") -and ((Get-LogReadFailureText -State (Get-LogReadState)) -match 'REFUSED') -and ((Get-LogReadFailureText -State $null) -eq '') -and ((Get-LogReadFailureText -State @{ ok = $true }) -eq ''))
    # Get-OpsRunnerLogLines: union on the data API, the resource-specific table alone on the ARM route, and the `_CL` table when the first shape is a 400
    $script:laMode = 'ok'; Reset-LogReadState; $script:laProxyQueries.Clear(); $script:laUrls.Clear()
    $lines = @(Get-OpsRunnerLogLines -WorkspaceId $laWs -RunId '9bcb27e6-d582-464e-96a4-8543df50ab83')
    Assert 'DEV-073: Get-OpsRunnerLogLines with a working data API returns its lines and touches no ARM query route' (($lines.Count -eq 2) -and ($lines[0] -eq 'line-1') -and ($script:laProxyQueries.Count -eq 0) -and ((Get-LogReadState).source -eq 'data-api'))
    $script:laMode = 'refuse'; Reset-LogReadState; $script:laProxyQueries.Clear()
    $lines = @(Get-OpsRunnerLogLines -WorkspaceId $laWs -RunId '9bcb27e6-d582-464e-96a4-8543df50ab83')
    Assert 'DEV-073: with the data API refusing, the log lines are read through the ARM route with the resource-specific table (no `union` with a `_CL` table: it fails with a SyntaxError there)' (($lines.Count -eq 1) -and ($lines[0] -eq 'proxy-line-1') -and ($script:laProxyQueries[0] -match '^ContainerAppConsoleLogs \|') -and ($script:laProxyQueries[0] -notmatch 'union') -and ($script:laProxyQueries[0] -match '9bcb27e6-d582-464e-96a4-8543df50ab83'))
    $script:laMode = 'proxy-400-first'; Reset-LogReadState; $script:laProxyQueries.Clear()
    $lines = @(Get-OpsRunnerLogLines -WorkspaceId $laWs -RunId '9bcb27e6-d582-464e-96a4-8543df50ab83')
    Assert 'DEV-073: a 400 of the ARM route (another table shape) tries the `_CL` table next' (($lines.Count -eq 1) -and ($script:laProxyQueries.Count -eq 2) -and ($script:laProxyQueries[1] -match 'ContainerAppConsoleLogs_CL') -and ($script:laProxyQueries[1] -match 'Log_s'))
    $script:laMode = 'proxy-fails'; Reset-LogReadState
    $none = @(Get-OpsRunnerLogLines -WorkspaceId $laWs -RunId '9bcb27e6-d582-464e-96a4-8543df50ab83')
    Assert 'DEV-073: a failed read returns no lines AND leaves the failure in the read state (the callers no longer see an empty list that looks like ingestion lag)' (($none.Count -eq 0) -and ((Get-SkelLogReadFailure) -match 'REFUSED'))
    # the skeleton helpers
    $script:laMode = 'refuse'; Reset-LogReadState
    $q = @(Invoke-SkelLogQuery -Query 'ApiManagementGatewayLogs | take 1' -WorkspaceId $laWs)
    Assert 'DEV-073: Invoke-SkelLogQuery falls back to the ARM route and maps the columns' ((@($q).Count -eq 1) -and ($q[0]['L'] -eq 'proxy-line-1'))
    $script:laMode = 'proxy-fails'; Reset-LogReadState
    $qn = Invoke-SkelLogQuery -Query 'ApiManagementGatewayLogs | take 1' -WorkspaceId $laWs
    Assert 'DEV-073: Invoke-SkelLogQuery still returns $null when both routes fail (callers keep their contract) and the failure text is available' (($null -eq $qn) -and ((Get-SkelLogReadFailure) -match 'REFUSED'))
    $wg = Wait-ApimGatewayRows -Since ([DateTimeOffset]::UtcNow) -Until { param($r) $false } -TimeoutSeconds 600 -IntervalSeconds 30
    Assert 'DEV-073: Wait-ApimGatewayRows stops after three failed reads (it used to poll for the whole time limit) and returns the refusal text' ((-not $wg.Satisfied) -and ($wg.LogReadFailure -match 'REFUSED'))
    $script:laMode = 'ok'; Reset-LogReadState
    $wg2 = Wait-ApimGatewayRows -Since ([DateTimeOffset]::UtcNow) -Until { param($r) @($r).Count -ge 0 } -TimeoutSeconds 60 -IntervalSeconds 1
    Assert 'DEV-073: a working read satisfies the wait and carries no failure' ($wg2.Satisfied -and ($wg2.LogReadFailure -eq ''))
}
finally {
    Remove-Item Function:\Start-Sleep -ErrorAction SilentlyContinue
    Set-Item Function:\Invoke-AzRest $realAzRest; Remove-Item Env:\AZURE_RESOURCE_GROUP -ErrorAction SilentlyContinue; Reset-LogReadState
    if ($savedLaWs) { $env:LOG_ANALYTICS_WORKSPACE_ID = $savedLaWs } else { Remove-Item Env:\LOG_ANALYTICS_WORKSPACE_ID -ErrorAction SilentlyContinue }
}
# the refusal reaches the checks: blocked (with the text), never fail
$refusalText = 'Log Analytics could not be read: the data API REFUSED the query (HTTP 403 InsufficientAccessError) and the ARM query route failed too (HTTP 503). This is not ''no lines yet'': the outcome of the run is unknown, not failed'
$runRefused = @{ RunId = 'r9'; ExecutionName = 'job-ops-runner-skel-gipkyqv'; Status = 'Succeeded'; ExitCode = 0; Result = $null; Steps = @(); LogRead = @{ ok = $false; source = 'none'; refused = $true; status = 403; message = $refusalText } }
$rfPre = Get-SkelOpsPrepareSubCheck -Run $runRefused; $rfSeed = Get-SkelSeedSubCheck -Run $runRefused -RunDate '2026-11-24'
$rfNet = Get-SkelNetCheckSubCheck -Counts @{} -LogFailure (Get-SkelOpsLogRefusal -Run $runRefused)
Assert 'DEV-073: GS-08 sub-checks (schema / sql-users / sql-ping, seed, net-check) are BLOCKED with the refusal text (403, REFUSED), not "ingestion lag", not fail' (($rfPre.status -eq 'blocked') -and ($rfPre.detail -match 'REFUSED') -and ($rfPre.detail -notmatch 'ingestion lags') -and ($rfSeed.status -eq 'blocked') -and ($rfSeed.detail -match 'REFUSED') -and ($rfNet.status -eq 'blocked') -and ($rfNet.detail -match 'REFUSED'))
Assert 'DEV-073: without a refusal the old ingestion-lag text and status stay (blocked, "ingestion lags")' (((Get-SkelOpsPrepareSubCheck -Run @{ RunId = 'r9'; Status = 'Succeeded'; ExitCode = 0; Result = $null; Steps = @() }).detail -match 'ingestion lags') -and ((Get-SkelOpsLogRefusal -Run @{ RunId = 'r' }) -eq ''))
$refB = @(Get-SkelRefusalStatus -Test @{ ok = $false } -LogReadFailure $refusalText; Get-SkelRefusalStatus -Test @{ ok = $false }; Get-SkelRefusalStatus -Test @{ ok = $true } -LogReadFailure 'x'; Get-SkelRefusalStatus -Test $null)
Assert 'DEV-073: a refusal sub-check (gateway 401 / 403 evidence) is blocked when the gateway log could not be read, fail when it could and the rows are wrong, pass when the rows are right' (($refB -join ',') -eq 'blocked,fail,pass,fail')
Assert 'DEV-073: the GS-05 timing and the client run say blocked too (Get-SkelGs05TimingSubCheck -LogReadFailure; the client warning carries the refusal; no step line means blocked)' (((Get-SkelGs05TimingSubCheck -Name 't' -Metrics @{ registerToFirstToolSec = $null } -ThresholdSeconds 90 -LogReadFailure $refusalText).status -eq 'blocked') -and ((Get-SkelGs05TimingSubCheck -Name 't' -Metrics @{ registerToFirstToolSec = $null } -ThresholdSeconds 90).status -eq 'fail') -and ((Get-SkelGs05TimingSubCheck -Name 't' -Metrics @{ registerToFirstToolSec = 60 } -ThresholdSeconds 90 -LogReadFailure 'x').status -eq 'pass') -and ((ConvertTo-SkelSubCheck -Step $null -Name 's').status -eq 'blocked') -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonClient.ps1') -Raw) -match 'Get-LogReadFailureText -State \$logRead') -and ((Get-Content (Join-Path $demoRoot 'scripts/hooks/lib/Invoke-OpsRunner.ps1') -Raw) -match 'Get-LogReadFailureText -State \$logRead'))
Assert 'DEV-073: no caller reads the data API directly any more (only Invoke-LogAnalyticsQuery does, once); the token-scan query passes the ARM-route text' (((@($all -split "`n" | Where-Object { $_ -match 'api\.loganalytics\.io/v1/workspaces' -and $_ -notmatch '^\s*#' })).Count -eq 0) -and ((@((Get-Content (Join-Path $demoRoot 'scripts/hooks/lib/Invoke-OpsRunner.ps1')) | Where-Object { $_ -match 'api\.loganalytics\.io/v1/workspaces' -and $_ -notmatch '^\s*#|<#|\s\.DESCRIPTION|^\s+\d\.' })).Count -eq 1) -and ($cks -match "-ProxyQuery \`"ContainerAppConsoleLogs \| where TimeGenerated > ago\(12h\)"))

# ---- DEV-075: Container App image value check (W30); DEV-076: DTS sku.capacity in N18 ------------------------------------------------------------------------------------------------------
$placeholderImg = 'mcr.microsoft.com/dotnet/samples:aspnetapp-10.0'
function New-AppBody { param([string[]]$Images) return [pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ containers = @($Images | ForEach-Object { [pscustomobject]@{ name = 'c'; image = $_ } }) } } } }
$docsId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-docs-service-tskel'
$imgs = @{ SERVICE_DOCS_SERVICE_IMAGE_NAME = 'crx.azurecr.io/cs22-demo/docs-service-tskel:azd-1'; CLAMAV_SIDECAR_IMAGE = 'crx.azurecr.io/clamav/clamav@sha256:abc' }
$w30 = { param($after, $live, $id, $paths, $map) Compare-WhatIfValueCheck -Kind 'W30' -After $after -Live $live -ResourceId $id -ValuePaths $paths -AppImages $map }
$w30a = & $w30 (New-AppBody @('[x]', '[y]')) (New-AppBody @('crx.azurecr.io/cs22-demo/docs-service-tskel:azd-1', 'crx.azurecr.io/clamav/clamav@sha256:abc')) $docsId @('properties.template.containers[0].image', 'properties.template.containers[1].image') $imgs
$w30b = & $w30 (New-AppBody @('[x]')) (New-AppBody @($placeholderImg)) $docsId @('properties.template.containers[0].image') $imgs
$w30c = & $w30 (New-AppBody @('[x]')) (New-AppBody @($placeholderImg)) '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-sim-screening-tskel' @('properties.template.containers[0].image') $imgs
$w30d = & $w30 (New-AppBody @('[x]')) (New-AppBody @('crx.azurecr.io/other/thing:1')) '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-sim-screening-tskel' @('properties.template.containers[0].image') $imgs
$w30e = & $w30 (New-AppBody @('[x]', '[y]')) (New-AppBody @('crx.azurecr.io/cs22-demo/docs-service-tskel:azd-1', 'docker.io/other:1')) $docsId @('properties.template.containers[0].image', 'properties.template.containers[1].image') $imgs
$w30f = & $w30 (New-AppBody @('crx.azurecr.io/a:1')) (New-AppBody @('crx.azurecr.io/a:2')) $docsId @('properties.template.containers[0].image') $imgs
$w30g = & $w30 (New-AppBody @('crx.azurecr.io/a:1')) (New-AppBody @('CRX.azurecr.io/a:1')) '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-workbench-tskel' @('properties.template.containers[0].image') @{}
$w30h = & $w30 (New-AppBody @('[x]', '[y]')) (New-AppBody @('crx.azurecr.io/cs22-demo/docs-service-tskel:azd-1', 'x')) $docsId @('properties.template.containers[0].image', 'properties.template.containers[1].image') @{ SERVICE_DOCS_SERVICE_IMAGE_NAME = 'crx.azurecr.io/cs22-demo/docs-service-tskel:azd-1' }
Assert 'DEV-075 W30: an unevaluated image of an app azd deployed equals SERVICE_<NAME>_IMAGE_NAME, and the ClamAV sidecar equals CLAMAV_SIDECAR_IMAGE: noise' ($w30a.match -and ($w30a.detail -match 'SERVICE_DOCS_SERVICE_IMAGE_NAME') -and ($w30a.detail -match 'CLAMAV_SIDECAR_IMAGE'))
Assert 'DEV-075 W30: an app azd has not deployed (the other six of the skeleton) may still run the placeholder; the placeholder of an app azd DID deploy, or a foreign image of an undeployed app, is NOT noise' ($w30c.match -and ($w30c.detail -match 'placeholder') -and -not $w30b.match -and ($w30b.detail -match 'not the image azd deployed') -and -not $w30d.match)
Assert 'DEV-075 W30: a sidecar that is not CLAMAV_SIDECAR_IMAGE, a missing CLAMAV_SIDECAR_IMAGE, a predicted LITERAL image that differs from the live one are real changes; an equal literal (any case) matches' (-not $w30e.match -and -not $w30h.match -and ($w30h.detail -match 'no CLAMAV_SIDECAR_IMAGE') -and -not $w30f.match -and ($w30f.detail -match 'real image change') -and $w30g.match)
Assert 'DEV-075 W30: an unreadable live app is a mismatch, never a pass' (-not (Compare-WhatIfValueCheck -Kind 'W30' -After $null -Live $null).match)
$envMap = Get-SkelAppImageEnvMap -Values @{ SERVICE_DOCS_SERVICE_IMAGE_NAME = 'a'; SERVICE_WORKFLOW_IMAGE_NAME = ''; CLAMAV_SIDECAR_IMAGE = 'c'; OTHER = 'x'; SERVICE_DOCS_SERVICE_RESOURCE_EXISTS = 'true' }
Assert 'DEV-075: the live-value facts are SERVICE_*_IMAGE_NAME and CLAMAV_SIDECAR_IMAGE of the azd environment only (empty values and other names are left out)' (($envMap.Count -eq 2) -and ($envMap['SERVICE_DOCS_SERVICE_IMAGE_NAME'] -eq 'a') -and ($envMap['CLAMAV_SIDECAR_IMAGE'] -eq 'c'))
$appRows = @(1..3 | ForEach-Object { [ordered]@{ resourceId = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-sim-$_-tskel"; type = 'microsoft.app/containerapps'; changeType = 'Modify'; paths = @('properties.template.containers[0].image', 'properties.template.containers[0].env[8].value', 'properties.configuration.ingress.traffic'); after = (New-AppBody @('[x]')) } })
$appRows += [ordered]@{ resourceId = $docsId; type = 'microsoft.app/containerapps'; changeType = 'Modify'; paths = @('properties.template.containers[0].image'); after = (New-AppBody @('[x]')) }
$appCls = Get-WhatIfClassification -Rows $appRows
$liveByName = @{ 'ca-sim-1-tskel' = (New-AppBody @($placeholderImg)); 'ca-sim-2-tskel' = (New-AppBody @($placeholderImg)); 'ca-sim-3-tskel' = (New-AppBody @('crx.azurecr.io/surprise:9')); 'ca-docs-service-tskel' = (New-AppBody @('crx.azurecr.io/cs22-demo/docs-service-tskel:azd-1')) }
$appRes = Resolve-WhatIfValueRows -Classification $appCls -Rows $appRows -ReadLive { param($id, $type) $liveByName[($id -split '/')[-1]] } -AppImages $imgs
Assert 'DEV-075: before the value check the 4 Container App image rows are unexplained "never-noise path" rows whose reason names W30 (the never-noise regex is NOT loosened)' ((@($appCls.unexplained).Count -eq 4) -and ((@($appCls.unexplained)[0].reason) -match 'never-noise path') -and ((@($appCls.unexplained)[0].reason) -match 'W30 value check') -and ((Get-WhatIfNeverNoise) -match '\\\.image'))
Assert 'DEV-075: Resolve-WhatIfValueRows turns the rows whose live image is what it must be into noise (W30 plus the rules of the other paths: W03, W05) and keeps the surprise image unexplained with the reason' ((@($appRes.noise).Count -eq 3) -and (@($appRes.unexplained).Count -eq 1) -and ($appRes.unexplained[0].resourceId -like '*ca-sim-3-tskel') -and ($appRes.unexplained[0].reason -match 'W30 value check against the live estate failed') -and (@($appRes.observedRules) -contains 'W30') -and (@($appRes.valueChecks | Where-Object { $_.rule -eq 'W30' -and $_.result -eq 'match' }).Count -eq 3))
Assert 'DEV-075: the known-noise list documents the W30 row, and the harness records W30 as a value-check kind, not as a noise rule' (((Get-Content (Join-Path $demoRoot 'infra/what-if-known-noise.md') -Raw) -match '\| W30 \|') -and ($prvSrc -match "kind = 'W30'") -and (@(Get-WhatIfNoiseRules | Where-Object { $_.id -eq 'W30' }).Count -eq 0))
$dtsId = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.DurableTask/schedulers/dts-tskel'
$dtsCls = Get-WhatIfClassification -Rows @(
    [ordered]@{ resourceId = $dtsId; type = 'microsoft.durabletask/schedulers'; changeType = 'Modify'; paths = @('properties.sku.capacity') }
    [ordered]@{ resourceId = $dtsId; type = 'microsoft.durabletask/schedulers'; changeType = 'Modify'; paths = @('properties.sku.redundancyState', 'properties.endpoint') }
    [ordered]@{ resourceId = $dtsId; type = 'microsoft.durabletask/schedulers'; changeType = 'Modify'; paths = @('properties.sku.name') })
Assert 'DEV-076: DTS properties.sku.capacity (the RP echo of an earlier run) is noise N18; redundancyState and endpoint stay N18; a change of properties.sku.name (Consumption to Dedicated) is NOT noise' ((@($dtsCls.noise).Count -eq 2) -and (@($dtsCls.noise | Where-Object { $_.rules -contains 'N18' }).Count -eq 2) -and (@($dtsCls.unexplained).Count -eq 1) -and ($dtsCls.unexplained[0].paths -contains 'properties.sku.name'))
Assert 'DEV-076: what-if-known-noise.md names properties.sku.capacity in the N18 row with "capacity 0"' ((Get-Content (Join-Path $demoRoot 'infra/what-if-known-noise.md') -Raw) -match '(?m)^\| N18 \|[^\r\n]*properties\.sku\.capacity[^\r\n]*capacity 0')

# ---- DEV-077: GS-08 is blocked, not fail, when the HP-1 report is missing --------------------------------------------------------------------------------------------------------------------------
$pp1 = Get-SkelPrivatePathEvidence -Hp1 @{ presentationRef = 'x'; report = $null }
$pp2 = Get-SkelPrivatePathEvidence -Hp1 @{ presentationRef = 'x' }
$pp3 = Get-SkelPrivatePathEvidence -Hp1 @{ report = @{} }
$pp4 = Get-SkelPrivatePathEvidence -Hp1 $null
$pp5 = Get-SkelPrivatePathEvidence -Hp1 @{ report = @{ documents = @(@{ documents = 0; malware = 'clean' }); events = @(); leases = @() } }
$pp6 = Get-SkelPrivatePathEvidence -Hp1 @{ report = @{ documents = @(@{ documents = 5; malware = 'clean' }); events = @(@{ type = 'x' }); leases = @() } }
Assert 'DEV-077: an HP-1 record without a report step (null, absent, empty) or without a record at all is BLOCKED ("HP-1 report not read"), not fail' (($pp1.status -eq 'blocked') -and ($pp1.detail -match 'HP-1 report not read') -and ($pp2.status -eq 'blocked') -and ($pp3.status -eq 'blocked') -and ($pp4.status -eq 'blocked'))
Assert 'DEV-077: a REAL report with no documents is still a fail (a real finding), and a full report passes' (($pp5.status -eq 'fail') -and ($pp5.detail -match 'documents 0') -and ($pp6.status -eq 'pass'))

# ---- DEV-078: Pr04 never leaves tf-ks-extraction stopped ------------------------------------------------------------------------------------------------------------------------------------------
$svK = @{}; foreach ($fn in 'Get-ApimServiceId', 'Invoke-Arm', 'Invoke-WebRequest', 'Invoke-Az', 'Invoke-SkelNegativeAgentChecks', 'Invoke-SkelClient', 'Invoke-SkelRefusalAttempts', 'Get-SkelExtractionEnvelope', 'Invoke-SkelProvision', 'Start-SkelBackoff') { $svK[$fn] = $(if (Test-Path "Function:\$fn") { (Get-Item "Function:\$fn").ScriptBlock } else { $null }) }
$env:APIM_NAME = 'apim-x'; $env:APIM_MCP_ENDPOINTS = '{"mcp-tf-extraction":"https://apim-x.azure-api.net/mcp-tf-extraction/mcp"}'
$script:clientLabels = [System.Collections.Generic.List[string]]::new(); $script:provMode = 'ok'
function Get-ApimServiceId { param($ResourceGroup, $ApimName) return '/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim-x' }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail)
    if ($IdPath -match 'namedValues/tf-ks-extraction$') {
        if ($Method -eq 'PUT') { $script:ksArmPuts++; if ($script:ksArmEffective) { $script:ksValue = [string]$Body.properties.value }; return $null }
        if ($script:ksArmUnreadable) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 503; Error = 'ServiceUnavailable' } }
        return [pscustomobject]@{ properties = [pscustomobject]@{ value = $script:ksValue } }
    }
    return [pscustomobject]@{ value = @($script:ToolNames | ForEach-Object { [pscustomobject]@{ name = $_ } }) } }
function Start-SkelBackoff { param($Seconds) $script:backoffs++ }
function Invoke-WebRequest { param($Uri, $Method, $ContentType, $Headers, $Body, [switch]$SkipHttpErrorCheck, $TimeoutSec) return [pscustomobject]@{ StatusCode = 401 } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) return [pscustomobject]@{ AzFailed = $true; Error = 'no token' } }
function Invoke-SkelNegativeAgentChecks { param($Environment, $RolePropagationSeconds) return @((New-SubCheck -Name 'negative agents (mock)' -Status 'pass')) }
function Invoke-SkelClient { param($Environment, $Ops, [switch]$WithFiles, $TimeoutSeconds)
    $steps = @{}
    foreach ($o in $Ops) {
        $script:clientLabels.Add($o.label)
        if ($o.op -eq 'ks' -and $o.params.ContainsKey('value') -and $script:ksClientWrites -and -not ($script:ksRearmBlocked -and $o.params.value -eq 'running')) { $script:ksValue = [string]$o.params.value }
        if (-not $script:ksClientBlind) { $steps[$o.label] = @{ status = 'ok'; detail = @{ confirmedSec = 1; before = $script:ksValue } } }
    }
    return @{ Steps = $steps; Warnings = @(); Run = @{ RunId = 'r1' } } }
function Invoke-SkelRefusalAttempts { param($Call, $Expect, [switch]$RequireApim, [switch]$RequireBackend, [switch]$IgnoreOk, $Attempts, $WaitSeconds) return @{ Test = @{ ok = $true; summary = @{ "$Expect" = @{ total = 1; byApim = 1 } } }; Calls = @(); LogReadFailure = '' } }
function Get-SkelExtractionEnvelope { param($Ref) return '{}' }
function Invoke-SkelProvision { param($Environment, $LogName, [switch]$NoState) return [ordered]@{ exitCode = 0 } }
$null = Remove-Item (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json') -Force -ErrorAction SilentlyContinue
$reset = { $script:ksValue = 'running'; $script:ksClientBlind = $false; $script:ksClientWrites = $true; $script:ksRearmBlocked = $false; $script:ksArmPuts = 0; $script:ksArmEffective = $true; $script:ksArmUnreadable = $false; $script:clientLabels.Clear(); $script:backoffs = 0 }
try {
    # (1) an earlier run: the client wrote `stopped`, its line was NOT read (Log Analytics refused): the value is found stopped by an ARM read, and the finally re-arms and verifies by ARM
    & $reset; $script:ksClientBlind = $true
    $kErr = Throws { $script:kRec = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null }
    $kFile = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json')
    Assert 'DEV-078: the stop was requested but its client line was not read: the named value read from ARM confirms it, the re-arm runs anyway and ends VERIFIED by an ARM read (running); no exception' (($null -eq $kErr) -and ($script:ksValue -eq 'running') -and ($script:clientLabels -contains 'ks-stop') -and ($script:clientLabels -contains 'ks-rearm') -and (@($kFile.subChecks | Where-Object { $_.name -like 're-arm: tf-ks-extraction*verified by an ARM read*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($kFile.subChecks | Where-Object { $_.name -like 'kill switch tf-ks-extraction set to stopped*' -and $_.status -eq 'pass' -and $_.detail -match 'read from ARM' }).Count -eq 1)) $kErr
    Assert 'DEV-078: with the stop line unread the "still stopped after the provision" comparison also reads ARM (pass), not blocked' (@($kFile.subChecks | Where-Object { $_.name -like 'provision does not re-arm*' -and $_.status -eq 'pass' -and $_.detail -match 'read from ARM' }).Count -eq 1)
    # (2) the stop is not confirmed and the value reads running: no write at all, no exception
    & $reset; $script:ksClientBlind = $true; $script:ksClientWrites = $false
    $kErr2 = Throws { $script:kRec2 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null }
    Assert 'DEV-078: a stop that never took effect (value reads running) needs no re-arm write: the finally verifies and does not write (no ks-rearm client op, no ARM PUT)' (($null -eq $kErr2) -and ($script:clientLabels -notcontains 'ks-rearm') -and ($script:ksArmPuts -eq 0))
    # (3) the re-arm cannot be done: the client job runs the stop but ignores the re-arm, the operator PUT does not take: three attempts, a failing sub-check, GS-02 written, and the run STOPS LOUDLY
    & $reset; $script:ksRearmBlocked = $true; $script:ksArmEffective = $false
    $kErr3 = Throws { $script:kRec3 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null }
    $kFile3 = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json')
    $rearm3 = @($kFile3.subChecks | Where-Object { $_.name -like 're-arm: tf-ks-extraction*' })
    Assert 'DEV-078: a re-arm that cannot be verified fails LOUDLY: three attempts (client, client, operator ARM write), the failing sub-check is in GS-02 (written first), and the run throws a SAFETY message naming the Cleanup phase' (($kErr3 -match 'SAFETY') -and ($kErr3 -match 'Cleanup') -and ($kFile3.status -eq 'fail') -and ($rearm3.Count -eq 1) -and ($rearm3[0].status -eq 'fail') -and ($rearm3[0].detail -match 'NOT re-armed after 3') -and (@($script:clientLabels | Where-Object { $_ -eq 'ks-rearm' }).Count -eq 2) -and ($script:ksArmPuts -eq 1) -and ($script:backoffs -gt 0)) "$kErr3 | $($rearm3[0].detail)"
    # (4) the ARM read itself fails: unknown is never running
    & $reset; $script:ksArmUnreadable = $true
    $rs4 = Restore-SkelKillSwitch -Environment 'tskel'
    Assert 'DEV-078: when the named value cannot be READ the re-arm is NOT claimed (ok false, finalValue null): unknown is never running' ((-not $rs4.ok) -and ($null -eq $rs4.finalValue) -and ($rs4.detail -match 'unreadable'))
    # (5) the operator write is the last resort and works when the client route does not
    & $reset; $script:ksValue = 'stopped'; $script:ksRearmBlocked = $true
    $rs5 = Restore-SkelKillSwitch -Environment 'tskel'
    Assert 'DEV-078: Restore-SkelKillSwitch falls back to the operator ARM write when the client job cannot re-arm, and verifies the result by an ARM read' ($rs5.ok -and ($rs5.method -eq 'operator') -and ($rs5.attempts -eq 3) -and ($script:ksValue -eq 'running') -and ($script:ksArmPuts -eq 1))
    # (6) the normal path: stop confirmed by the client line, provision, re-arm by the client, verified
    & $reset
    $kErr6 = Throws { $script:kRec6 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } 6>$null }
    $kFile6 = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json')
    Assert 'DEV-078: the normal path still passes the re-arm sub-check (client op, ARM-verified) and the call-passes-the-gate check after it' (($null -eq $kErr6) -and (@($kFile6.subChecks | Where-Object { $_.name -like 're-arm:*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($kFile6.subChecks | Where-Object { $_.name -like 'after the re-arm the call passes*' -and $_.status -eq 'pass' }).Count -eq 1) -and ($script:ksArmPuts -eq 0))
    # (6b) DEV-087: the second provision is SKIPPED when the proof of an earlier run is valid (same content hash), the result is reused with its run id; run when there is none
    $savedHashFn = (Get-Item 'Function:\Get-SkelInfraHash').ScriptBlock; $savedProvFn = (Get-Item 'Function:\Invoke-SkelProvision').ScriptBlock
    function Get-SkelInfraHash { param($Root) return 'HASH-AT-PROVISION-0123456789' }
    $script:provCalls = 0; $script:beforeCalls = 0
    function Invoke-SkelProvision { param($Environment, $LogName, [switch]$NoState) $script:provCalls++; return [ordered]@{ exitCode = 0 } }
    try {
        $null = Write-SkelEstate -Record @{ schemaVersion = 1; estateId = 'e-rearm'; environment = 'tskel'; provision = @{ hash = 'HASH-AT-PROVISION-0123456789'; utc = '2026-11-24T01:00:00.000Z'; kind = 'fresh' }; services = @{}; clientJob = $null; warm = $null; rearmCheck = $null; tornDownUtc = '' }
        & $reset; $script:provCalls = 0; $script:beforeCalls = 0
        $kRec7 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } -BeforeProvision { $script:beforeCalls++ } 6>$null
        $est7 = Read-SkelEstate
        Assert 'DEV-087: a real second provision (no earlier proof) runs once, runs the BeforeProvision wait first, and a PASSING "does not re-arm" sub-check is recorded in the estate with the content hash it ran with and the invocation and run id' (($script:provCalls -eq 1) -and ($script:beforeCalls -eq 1) -and ($est7.rearmCheck.hash -eq 'HASH-AT-PROVISION-0123456789') -and ($est7.rearmCheck.source -eq 'second-provision') -and ($est7.rearmCheck.derived -eq $false) -and ($null -ne $est7.rearmCheck.invocationId))
        $reuse7 = Get-SkelRearmCheckReuse -Estate $est7 -InfraHash 'HASH-AT-PROVISION-0123456789'
        & $reset; $script:provCalls = 0; $script:beforeCalls = 0
        $script:askedProv2 = 0
        $kRec8 = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $script:askedProv2++; $true } -RearmReuse $reuse7 -BeforeProvision { $script:beforeCalls++ } 6>$null
        $kFile8 = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json')
        $sub8 = @($kFile8.subChecks | Where-Object { $_.name -like 'provision does not re-arm*' })
        Assert 'DEV-087: with the same content hash the second provision is SKIPPED (no azd provision, no gate question, no wait for the other lane), the sub-check PASSES with "REUSED, not re-run" and the run id of the earlier result, and the stop, the 403 and the re-arm still ran' (($script:provCalls -eq 0) -and ($script:askedProv2 -eq 0) -and ($script:beforeCalls -eq 0) -and ($sub8.Count -eq 1) -and ($sub8[0].status -eq 'pass') -and ($sub8[0].detail -match 'REUSED, not re-run') -and ($sub8[0].detail -match 'Result of run ') -and ($sub8[0].evidence.reused -eq $true) -and ($script:clientLabels -contains 'ks-stop') -and ($script:clientLabels -contains 'ks-rearm') -and (@($kFile8.subChecks | Where-Object { $_.name -like 're-arm:*' -and $_.status -eq 'pass' }).Count -eq 1))
        $reuseChanged = Get-SkelRearmCheckReuse -Estate $est7 -InfraHash 'ANOTHER-HASH-9876543210'
        & $reset; $script:provCalls = 0
        $null = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } -RearmReuse $reuseChanged 6>$null
        Assert 'DEV-087: a changed infra or hooks hash does NOT reuse the proof: the second provision runs' ((-not $reuseChanged.reuse) -and ($reuseChanged.reason -match 'changed') -and ($script:provCalls -eq 1))
        & $reset; $script:provCalls = 0
        $null = Invoke-SkelCheckPr04 -Environment 'tskel' -ConfirmProvision { $true } -RearmReuse $null 6>$null
        Assert 'DEV-087: without a reuse decision (a full run, a fresh estate) the second provision runs as before' ($script:provCalls -eq 1)
    }
    finally { Set-Item 'Function:\Get-SkelInfraHash' $savedHashFn; Set-Item 'Function:\Invoke-SkelProvision' $savedProvFn; Remove-Item (Get-SkelEstatePath) -Force -ErrorAction SilentlyContinue }
    # (7) the Cleanup phase uses the same verified re-arm
    Assert 'DEV-078: the Cleanup safety net uses Restore-SkelKillSwitch (retries, ARM-verified) and reports a failure plainly' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonTeardown.ps1') -Raw) -match 'Restore-SkelKillSwitch -Environment \$Environment')
    Assert 'DEV-078: the finally of Pr04 re-arms on `$stopRequested` (a stop was ASKED for), not on `$stopped` (confirmed by a read-back)' (($cks -match '\$stopRequested = \$true') -and ($cks -match 'if \(\$stopRequested\) \{\s*\$rearm = ') -and ($cks -notmatch 'finally \{\s*if \(\$stopped\) \{'))
}
finally { foreach ($fn in $svK.Keys) { if ($svK[$fn]) { Set-Item "Function:\$fn" $svK[$fn] } else { Remove-Item "Function:\$fn" -ErrorAction SilentlyContinue } } }

# ---- estate reuse mode (an earlier revision decision): content hashes -------------------------------------------------------------------------------------------------------------------------------------------
$hx = Join-Path $tmp 'hashroot'; New-Item -ItemType Directory -Force -Path (Join-Path $hx 'infra/tests'), (Join-Path $hx 'scripts/hooks/lib'), (Join-Path $hx 'scripts/hooks/__pycache__'), (Join-Path $hx 'src/docs-service/docs_service'), (Join-Path $hx 'src/common') | Out-Null
$wf = { param($rel, $text) [System.IO.File]::WriteAllText((Join-Path $hx $rel), $text) }
& $wf 'azure.yaml' 'name: x'; & $wf 'infra/main.bicep' 'param a int'; & $wf 'infra/tests/Test-X.ps1' 'test'; & $wf 'infra/README.md' 'doc'; & $wf 'scripts/hooks/postprovision.ps1' 'hook'; & $wf 'scripts/hooks/lib/HookCommon.ps1' 'lib'; & $wf 'scripts/hooks/__pycache__/x.pyc' 'bin'
& $wf 'src/docs-service/docs_service/app.py' 'app'; & $wf 'src/common/auth.py' 'auth'
$h0 = Get-SkelInfraHash -Root $hx
Assert 'reuse hash: the infra + hooks content hash is a 64-character hex digest and the same twice' (($h0 -match '^[0-9a-f]{64}$') -and ($h0 -eq (Get-SkelInfraHash -Root $hx)))
& $wf 'infra/tests/Test-X.ps1' 'test changed'; & $wf 'infra/README.md' 'doc changed'; & $wf 'scripts/hooks/__pycache__/x.pyc' 'bin2'; New-Item -ItemType Directory -Force -Path (Join-Path $hx 'scripts/hooks/tests') | Out-Null; & $wf 'scripts/hooks/tests/Test-Hooks.ps1' 'a test'
Assert 'reuse hash: a change to tests, caches or markdown does NOT change the hash (a documentation edit never triggers a provision)' ($h0 -eq (Get-SkelInfraHash -Root $hx))
& $wf 'infra/main.bicep' 'param a int = 2'; $h1 = Get-SkelInfraHash -Root $hx
& $wf 'infra/main.bicep' 'param a int'; $h1b = Get-SkelInfraHash -Root $hx
& $wf 'scripts/hooks/lib/HookCommon.ps1' 'lib2'; $h2 = Get-SkelInfraHash -Root $hx
& $wf 'scripts/hooks/lib/HookCommon.ps1' 'lib'
& $wf 'infra/new.bicep' 'x'; $h3 = Get-SkelInfraHash -Root $hx; Remove-Item (Join-Path $hx 'infra/new.bicep')
Assert 'reuse hash: a change to infra, to a hook, or a new infra file changes the hash; reverting restores it' (($h1 -ne $h0) -and ($h1b -eq $h0) -and ($h2 -ne $h0) -and ($h3 -ne $h0) -and ($h1 -ne $h2))
Assert 'reuse hash: a path that does not exist contributes nothing and does not throw; the digest does not depend on the culture (fr-FR here)' ((Get-SkelContentHash -Root $hx -Paths @('nope', 'infra/main.bicep')) -eq (Get-SkelContentHash -Root $hx -Paths @('infra/main.bicep', 'missing/dir')) -and (Get-SkelContentHash -Root $hx -Paths @('infra', 'azure.yaml')) -eq (Get-SkelContentHash -Root $hx -Paths @('azure.yaml', 'infra')))
$sh0 = Get-SkelServiceHashes -Root $hx
& $wf 'src/docs-service/docs_service/app.py' 'app v2'; $sh1 = Get-SkelServiceHashes -Root $hx
& $wf 'src/common/auth.py' 'auth v2'; $sh2 = Get-SkelServiceHashes -Root $hx
Assert 'reuse hash: a docs-service source change changes ONLY the docs-service hash; a change to src/common changes every service that vendors it (the services share it)' (($sh0['docs-service'] -ne $sh1['docs-service']) -and ($sh0['workflow'] -eq $sh1['workflow']) -and ($sh0['mcp-adapters'] -eq $sh1['mcp-adapters']) -and ($sh2['docs-service'] -ne $sh1['docs-service']) -and ($sh2['workflow'] -ne $sh1['workflow']) -and ($sh2['mcp-adapters'] -ne $sh1['mcp-adapters']) -and (@($sh0.Keys) -join ',') -eq 'workflow,docs-service,mcp-adapters')
$realHash = Get-SkelInfraHash -Root $demoRoot
Assert 'reuse hash: the real repository hashes (infra, hooks, entra lib, seed, generated policies are all readable)' ($realHash -match '^[0-9a-f]{64}$')

# ---- estate record, invocation and the verdict on the SAME estate ------------------------------------------------------------------------------------------------------------------------------------------------
$savedOut = $script:SkelOutOverride
Set-SkelOutRoot -Path (Join-Path $tmp 'out-reuse')
try {
    $null = New-SkelRun -Environment 'tskel'
    $e1 = Start-SkelEstate -Environment 'tskel' -ResourceGroupExists $false
    $e1b = Start-SkelEstate -Environment 'tskel' -ResourceGroupExists $true
    Assert 'estate record: a first call starts an estate (id <env>-<time>), and a retry of Gate A keeps the same estate' (($e1.estateId -match '^tskel-\d{12}$') -and ($e1b.estateId -eq $e1.estateId) -and ((Get-SkelEstateId) -eq $e1.estateId))
    $null = Set-SkelEstateSalt -Salt 'abc123'
    $null = Set-SkelEstateProvision -Hash 'hashA' -Kind fresh
    $null = Set-SkelEstateService -Service 'docs-service' -Hash 'svcHashA'
    $re = Read-SkelEstate
    Assert 'estate record: the salt, the provision hash (kind fresh) and a service hash are recorded and read back' (($re.salt -eq 'abc123') -and ($re.provision.hash -eq 'hashA') -and ($re.provision.kind -eq 'fresh') -and ($re.services['docs-service'].hash -eq 'svcHashA'))
    Assert 'estate record: the estate stays the same while its group exists, and starts a NEW one when the group is gone after a provision (deleted outside the harness)' ((Start-SkelEstate -Environment 'tskel' -ResourceGroupExists $true).estateId -eq $e1.estateId)
    # results of the verdict
    $null = Set-SkelInvocation -Mode 'full' -Id 'aaaa1111'
    foreach ($n in @(1, 2, 3, 5, 6, 8, 9, 10, 11)) { $id = 'GS-{0:00}' -f $n; $null = Write-CheckResult -Id $id -SubChecks @((New-SubCheck -Name 'x' -Status 'pass')) 6>$null }
    $null = Write-CheckResult -Id 'GS-04' -SubChecks @((New-SubCheck -Name 'x' -Status 'fail')) 6>$null
    $sm1 = Get-GateSummary
    Assert 'summary: the verdict is FAIL with 9 of 11 (GS-04 fails, GS-07 not run); each row names the invocation, the mode and the estate that produced it; GS-07 is announced as pending for the final run' (($sm1.verdict -eq 'FAIL') -and ($sm1.passed -eq 9) -and ((@($sm1.checks | Where-Object { $_.id -eq 'GS-01' })[0]).invocationId -eq 'aaaa1111') -and ((@($sm1.checks | Where-Object { $_.id -eq 'GS-01' })[0]).runMode -eq 'full') -and ((@($sm1.checks | Where-Object { $_.id -eq 'GS-01' })[0]).estateId -eq $e1.estateId) -and (@($sm1.pending).Count -eq 1) -and ($sm1.pending[0] -match 'final run'))
    $null = Set-SkelInvocation -Mode 'reuse' -Id 'bbbb2222'
    $null = Write-CheckResult -Id 'GS-04' -SubChecks @((New-SubCheck -Name 'x' -Status 'pass')) 6>$null
    $sm2 = Get-GateSummary; $g04 = @($sm2.checks | Where-Object { $_.id -eq 'GS-04' })[0]
    Assert 'summary: a re-run in reuse mode REPLACES the earlier result on the same estate (the latest wins): GS-04 is pass, from the reuse invocation bbbb2222; the history keeps both results with their invocations' (($g04.status -eq 'pass') -and ($g04.runMode -eq 'reuse') -and ($g04.invocationId -eq 'bbbb2222') -and ($sm2.passed -eq 10) -and (@($g04.history).Count -eq 2) -and ($g04.history[0].status -eq 'fail') -and ($g04.history[0].invocationId -eq 'aaaa1111') -and ($g04.history[1].status -eq 'pass'))
    Assert 'summary: GS-01 keeps its fresh-provision result (full run aaaa1111) while later reuse runs write other checks' ((@($sm2.checks | Where-Object { $_.id -eq 'GS-01' })[0]).invocationId -eq 'aaaa1111')
    $null = Write-GateSummary 6>$null
    $mdText = Get-Content (Join-Path (Get-SkelDir) 'gate-gs-summary.md') -Raw
    Assert 'summary: the markdown says which result came from which run (mode and invocation per check), lists the history of the re-run check and the pending GS-07' (($mdText -match 'Result from') -and ($mdText -match 'reuse #bbbb2222') -and ($mdText -match 'full #aaaa1111') -and ($mdText -match '## History on this estate') -and ($mdText -match 'GS-04: .*aaaa1111 fail; .*bbbb2222 pass') -and ($mdText -match 'Pending: GS-07'))
    $null = Write-CheckResult -Id 'GS-07' -SubChecks @((New-SubCheck -Name 'x' -Status 'pass')) 6>$null
    Assert 'summary: with GS-07 passing in the final run the verdict is PASS (11 of 11), no pending' ((Get-GateSummary).verdict -eq 'PASS' -and @((Get-GateSummary).pending).Count -eq 0)
    $null = Set-SkelEstateTornDown
    Assert 'estate record: after the teardown the record stays (the summary still matches the estate), and the NEXT estate is a new one with another id; results of the old estate are then `not-run`, with their estate named as stale' ((Get-GateSummary).verdict -eq 'PASS')
    Start-Sleep -Milliseconds 1100; $null = Set-SkelInvocation -Mode 'full' -Id 'cccc3333'
    $e2 = Start-SkelEstate -Environment 'tskel' -ResourceGroupExists $false
    $sm3 = Get-GateSummary; $stale = @($sm3.checks | Where-Object { $_.staleEstate })
    Assert 'estate record: a torn-down estate is never continued: a new estate id, the old results do not pass the new estate (not-run, staleEstate named), the verdict is FAIL with 0 of 11' (($e2.estateId -ne $e1.estateId) -and ($e2.previousEstateId -eq $e1.estateId) -and ($sm3.verdict -eq 'FAIL') -and ($sm3.passed -eq 0) -and ($stale.Count -eq 11) -and ($stale[0].staleEstate -eq $e1.estateId) -and ((Get-Content (Join-Path (Get-SkelDir 'history') 'GS-04.jsonl')).Count -eq 2))
    $null = Write-GateSummary 6>$null
    Assert 'summary: stale results are named in the markdown ("stale: measured on estate ...")' ((Get-Content (Join-Path (Get-SkelDir) 'gate-gs-summary.md') -Raw) -match "stale: measured on estate $($e1.estateId)")
    # a record written before reuse mode existed has no estate id and still matches an environment without an estate record
    Remove-Item (Get-SkelEstatePath) -Force
    Assert 'compatibility: without an estate record the estate id is empty, results carry no estate and are all counted by the summary (the behaviour of the full mode before reuse mode)' (((Get-SkelEstateId) -eq '') -and ((Get-GateSummary).passed -eq 0))
    $null = Write-CheckResult -Id 'GS-09' -SubChecks @((New-SubCheck -Name 'x' -Status 'pass')) 6>$null
    Assert 'compatibility: a result written without an estate is counted without one' ((Get-GateSummary).passed -eq 1)
}
finally { Set-SkelOutRoot -Path $savedOut; $null = Set-SkelInvocation -Mode 'full' -Id '' }

# ---- reuse assessment and plan (pure) ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
$recOk = @{ estateId = 'tskel-2611240100'; environment = 'tskel'; salt = 'abc123'; tornDownUtc = ''; provision = @{ hash = 'H1'; utc = '2026-11-24T01:00:00.000Z'; kind = 'fresh' }; services = @{ 'workflow' = @{ hash = 'W1' }; 'docs-service' = @{ hash = 'D1' }; 'mcp-adapters' = @{ hash = 'M1' } } }
$asOk = Get-SkelReuseAssessment -Record $recOk -ResourceGroupExists $true -AzdSalt 'abc123' -Environment 'tskel'
$asNoRg = Get-SkelReuseAssessment -Record $recOk -ResourceGroupExists $false -AzdSalt '' -Environment 'tskel'
$asNoRec = Get-SkelReuseAssessment -Record $null -ResourceGroupExists $true -AzdSalt 'abc123' -Environment 'tskel'
$asSalt = Get-SkelReuseAssessment -Record $recOk -ResourceGroupExists $true -AzdSalt 'zzz999' -Environment 'tskel'
function Copy-Rec { param($Base, $Over) $c = @{}; foreach ($k in $Base.Keys) { $c[$k] = $Base[$k] }; foreach ($k in $Over.Keys) { $c[$k] = $Over[$k] }; return $c }
$asTorn = Get-SkelReuseAssessment -Record (Copy-Rec $recOk @{ tornDownUtc = '2026-11-24T02:00:00.000Z' }) -ResourceGroupExists $true -AzdSalt 'abc123' -Environment 'tskel'
$asEnv = Get-SkelReuseAssessment -Record $recOk -ResourceGroupExists $true -AzdSalt 'abc123' -Environment 'other'
$asPart = Get-SkelReuseAssessment -Record @{ estateId = 'e'; environment = 'tskel'; salt = 'abc123'; tornDownUtc = ''; provision = $null } -ResourceGroupExists $true -AzdSalt 'abc123' -Environment 'tskel'
Assert 'reuse assessment: group + matching record = match (reusable); no group = absent (a fresh run); group without a record = mismatch (nothing adopted silently); other salt, other environment, a torn-down record = mismatch with the reason; no provision yet = partial' (($asOk.state -eq 'match') -and $asOk.reusable -and ($asNoRg.state -eq 'absent') -and ($asNoRec.state -eq 'mismatch') -and ($asNoRec.reason -match 'no record') -and ($asSalt.state -eq 'mismatch') -and ($asSalt.reason -match 'FOUNDRY_NAME_SALT') -and ($asEnv.state -eq 'mismatch') -and ($asTorn.state -eq 'mismatch') -and ($asTorn.reason -match 'torn down') -and ($asPart.state -eq 'partial'))
$allPass = @{}; foreach ($i in $script:GsIds) { $allPass[$i] = 'pass' }; $allPass['GS-07'] = 'not-run'
$planArgs = { param($assess, $rec, $infra, $svc, $st, $hp1, $req, $td, $fp, $fd) Get-SkelReusePlan -Assessment $assess -Record $rec -InfraHash $infra -ServiceHashes $svc -CheckStatus $st -Hp1Usable $hp1 -RequestedChecks $req -Teardown:$td -ForceProvision:$fp -ForceDeploy:$fd }
$unchangedSvc = @{ 'workflow' = 'W1'; 'docs-service' = 'D1'; 'mcp-adapters' = 'M1' }
$pBlock = & $planArgs $asNoRec $null '' @{} @{} $false @() $false $false $false
Assert 'reuse plan: a mismatch blocks (nothing runs) and says why' (($pBlock.mode -eq 'blocked') -and ($pBlock.reason -match 'no record') -and (@($pBlock.phases).Count -eq 0))
$pFresh = & $planArgs $asNoRg $null '' @{} @{} $false @() $false $false $false
$pFreshT = & $planArgs $asNoRg $null '' @{} @{} $false @() $true $false $false
Assert 'reuse plan: no estate yet = a fresh run that KEEPS the estate (Gate A, provision, deploy, all checks to GS-05, summary; no Teardown); with -Teardown the Teardown phase is added before the summary' (($pFresh.mode -eq 'fresh') -and ((@($pFresh.phases) -join ',') -eq 'Preflight,Env,WhatIf,Provision,WhatIf2,Deploy,Hp1,Function,Security,Private,Closed,Policy,Pr04,Cold,Summary') -and (@($pFresh.checks).Count -eq 10) -and ('GS-07' -notin $pFresh.checks) -and ($pFresh.provision.run) -and (@($pFresh.deploy.services).Count -eq 3) -and ((@($pFresh.notes) -join ' ') -match 'KEPT') -and ((@($pFreshT.phases) -join ',') -match 'Cold,Teardown,Summary$'))
$pPart = & $planArgs $asPart $recOk '' @{} @{} $false @() $false $false $false
Assert 'reuse plan: a group with no successful provision yet (Gate A done, or a failed provision) continues with the fresh sequence' (($pPart.mode -eq 'fresh') -and ($pPart.provision.run))
$st1 = @{} + $allPass; $st1['GS-02'] = 'blocked'
$pInc = & $planArgs $asOk $recOk 'H1' $unchangedSvc $st1 $true @() $false $false $false
Assert 'reuse plan: nothing changed since the last provision and deploy, GS-02 not passing: NO provision, NO deploy, only the failing check GS-02 re-runs, then the summary; GS-07 is not included' (($pInc.mode -eq 'incremental') -and -not $pInc.provision.run -and (@($pInc.deploy.services).Count -eq 0) -and ((@($pInc.checks) -join ',') -eq 'GS-02') -and ((@($pInc.phases) -join ',') -eq 'Pr04,Summary') -and ($pInc.provision.reason -match 'unchanged'))
$pProv = & $planArgs $asOk $recOk 'H2' $unchangedSvc $allPass $true @() $false $false $false
Assert 'reuse plan: infra or hooks changed (hash H2 differs from H1): an incremental provision runs, then the second what-if and GS-01 are re-run (even though every check passed); no service deploy' (($pProv.provision.run) -and ($pProv.provision.kind -eq 'incremental') -and ($pProv.provision.reason -match 'infra/\*\* or the hooks changed') -and ((@($pProv.phases) -join ',') -eq 'Reprovision,WhatIf2,Summary') -and ((@($pProv.checks) -join ',') -eq 'GS-01') -and ((@($pProv.notes) -join ' ') -match 'second what-if is repeated'))
$pSvc = & $planArgs $asOk $recOk 'H1' @{ 'workflow' = 'W1'; 'docs-service' = 'D2'; 'mcp-adapters' = 'M1' } $allPass $true @() $false $false $false
Assert 'reuse plan: only the docs-service source changed: only docs-service is deployed (workflow and mcp-adapters are skipped), no provision; the passing checks that exercise docs-service are named as older than the redeploy (a note, not an automatic re-run)' (($pSvc.deploy.services -contains 'docs-service') -and (@($pSvc.deploy.services).Count -eq 1) -and -not $pSvc.provision.run -and ((@($pSvc.phases) -join ',') -eq 'Deploy,Summary') -and (@($pSvc.checks).Count -eq 0) -and ((@($pSvc.notes) -join ' ') -match 'docs-service is redeployed: the passing results of GS-04, GS-05, GS-06, GS-08 predate it'))
$pForce = & $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $true @() $false $true $true
Assert 'reuse plan: -ForceProvision and -ForceDeploy run the provision (and GS-01) and all three services although nothing changed' ($pForce.provision.run -and ($pForce.provision.reason -eq '-ForceProvision') -and (@($pForce.deploy.services).Count -eq 3) -and ((@($pForce.phases) -join ',') -eq 'Reprovision,WhatIf2,Deploy,Summary'))
$pNoSvcRec = & $planArgs $asOk (Copy-Rec $recOk @{ services = @{ 'workflow' = @{ hash = 'W1' } } }) 'H1' $unchangedSvc $allPass $true @() $false $false $false
Assert 'reuse plan: a service with no recorded deploy is deployed; one without a recorded provision hash gets a provision' ((@($pNoSvcRec.deploy.services) -join ',') -eq 'docs-service,mcp-adapters' -and (& $planArgs $asOk (Copy-Rec $recOk @{ provision = @{ hash = '' } }) 'H1' $unchangedSvc $allPass $true @() $false $false $false).provision.run)
$pReq = & $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $true @('GS-05', 'GS-02', 'GS-04') $false $false $false
Assert 'reuse plan: -Checks re-runs exactly the requested checks (even passing ones), in the harness order of the phases: Hp1, Pr04, Cold' (((@($pReq.checks) -join ',') -eq 'GS-02,GS-04,GS-05') -and ((@($pReq.phases) -join ',') -eq 'Hp1,Pr04,Cold,Summary'))
$pDep = & $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $false @('GS-08', 'GS-03') $false $false $false
Assert 'reuse plan: GS-03 / GS-08 read the HP-1 evidence: when there is no usable one GS-04 is added (and runs first), with the reason; with a usable one it is not' (((@($pDep.checks) -join ',') -eq 'GS-03,GS-04,GS-08') -and ((@($pDep.phases) -join ',') -eq 'Hp1,Function,Private,Summary') -and ((@($pDep.notes) -join ' ') -match 'GS-04 re-runs because GS-03, GS-08') -and ((@((& $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $true @('GS-08', 'GS-03') $false $false $false).checks) -join ',') -eq 'GS-03,GS-08'))
$pTd = & $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $true @() $true $false $false
$pTd7 = & $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $true @('GS-07', 'GS-09') $false $false $false
Assert 'reuse plan: GS-07 runs only with -Teardown (the final run): with every check passing -Teardown plans Teardown and the summary only; GS-07 cannot be selected as a check' (((@($pTd.phases) -join ',') -eq 'Teardown,Summary') -and ((@($pTd.checks)).Count -eq 0) -and ((@($pTd7.checks) -join ',') -eq 'GS-09') -and ((@($pTd7.notes) -join ' ') -match 'GS-07 .* runs with -Teardown') -and ('Teardown' -notin $pTd7.phases))
$pIdle = & $planArgs $asOk $recOk 'H1' $unchangedSvc $allPass $true @() $false $false $false
Assert 'reuse plan: every check passes and nothing changed: the plan is only the summary and says "Nothing to do"' (((@($pIdle.phases) -join ',') -eq 'Summary') -and ((@($pIdle.notes) -join ' ') -match 'Nothing to do'))
$stNot = @{}; $pDef = & $planArgs $asOk $recOk 'H1' $unchangedSvc $stNot $true @() $false $false $false
Assert 'reuse plan: without a latest result for a check (a new estate, stale results) the check counts as not-run and re-runs: the default is the checks whose latest result on this estate is not pass' ((@($pDef.checks).Count -eq 10) -and ((@($pDef.phases) -join ',') -eq 'WhatIf2,Hp1,Function,Security,Private,Closed,Policy,Pr04,Cold,Summary'))
$fmt = (Format-SkelReusePlan -Plan $pSvc) -join "`n"
Assert 'reuse plan: the console block states the mode, the provision decision with its reason, the deploy list with reasons, the checks and the phase order' (($fmt -match 'mode incremental') -and ($fmt -match 'provision : skip') -and ($fmt -match 'docs-service \(its source changed') -and ($fmt -match 'phases    : Deploy > Summary'))
Assert 'reuse plan: check ids are normalised (GS-2, 4, gs11, "GS-02, GS-04") and an unknown id is refused' (((ConvertTo-SkelCheckIds -Checks @('GS-2', '4', 'gs11', 'GS-02, GS-04')) -join ',') -eq 'GS-02,GS-04,GS-11' -and ((Throws { ConvertTo-SkelCheckIds -Checks @('GS-12') }) -match 'Unknown check') -and ((Throws { ConvertTo-SkelCheckIds -Checks @('foo') }) -match 'Unknown check') -and (@(ConvertTo-SkelCheckIds -Checks @()).Count -eq 0))
Assert 'reuse plan: the HP-1 evidence is usable only with a report step and for this estate (a null report, an empty one, or another estate is not)' ((Test-SkelHp1Usable -Hp1 @{ estateId = 'e1'; report = @{ documents = @() } } -EstateId 'e1') -and -not (Test-SkelHp1Usable -Hp1 @{ estateId = 'e1'; report = $null } -EstateId 'e1') -and -not (Test-SkelHp1Usable -Hp1 @{ estateId = 'e1'; report = @{} } -EstateId 'e1') -and -not (Test-SkelHp1Usable -Hp1 @{ estateId = 'e0'; report = @{ documents = @() } } -EstateId 'e1') -and -not (Test-SkelHp1Usable -Hp1 $null -EstateId 'e1'))

Assert 'time stamps read back from JSON (a [datetime] under fr-FR) are written as invariant ISO UTC text in the summary and the estate comparisons' (((Format-SkelStampValue (('{"t":"2026-11-24T05:00:00.250Z"}' | ConvertFrom-Json).t)) -eq '2026-11-24T05:00:00.250Z') -and ((Format-SkelStampValue '2026-11-24T05:00:00.250Z') -eq '2026-11-24T05:00:00.250Z') -and ((Format-SkelStampValue $null) -eq ''))
# ---- GS-01 with an incremental provision; the runner wiring ---------------------------------------------------------------------------------------------------------------------------------------------------------
$gs1Inc = @(Get-ProvisionSubChecks -First $null -Second @{ unexplainedCount = 0; changeCount = 3; noiseCount = 3; observedRules = @('N01'); notSeenRules = @(); unexplained = @() } -Provision @{ exitCode = 0; minutes = '140.0' } -IncrementalProvision @{ exitCode = 0; minutes = '9.5'; capturedUtc = '2026-11-24T05:00:00.000Z' })
$gs1IncF = @(Get-ProvisionSubChecks -First $null -Second $null -Provision @{ exitCode = 0; minutes = '140.0' } -IncrementalProvision @{ exitCode = 1; minutes = '3.0'; capturedUtc = 'x' })
Assert 'GS-01 on a kept estate: the fresh provision result stays, the latest incremental provision is a pass (or fail) sub-check, and the second what-if is the one taken after it' ((@($gs1Inc | Where-Object { $_.name -like 'azd provision completed*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($gs1Inc | Where-Object { $_.name -like 'the latest incremental azd provision*' -and $_.status -eq 'pass' }).Count -eq 1) -and (@($gs1IncF | Where-Object { $_.name -like 'the latest incremental azd provision*' -and $_.status -eq 'fail' }).Count -eq 1))
Assert 'runner: -ReuseEstate, -Checks, -Teardown, -ForceProvision and -ForceDeploy exist, belong to -ReuseEstate, and -ReuseEstate alone means -Phase All; the default Phase is still Preflight and the full sequence (with Teardown) is unchanged' (($runSrc -match '\[switch\]\$ReuseEstate') -and ($runSrc -match '\[string\[\]\]\$Checks') -and ($runSrc -match '\[switch\]\$Teardown') -and ($runSrc -match '\[switch\]\$ForceProvision') -and ($runSrc -match '\[switch\]\$ForceDeploy') -and ($runSrc -match "\[string\[\]\]\`$Phase = @\('Preflight'\)") -and ($runSrc -match "-not \`$PSBoundParameters.ContainsKey\('Phase'\) -and \`$ReuseEstate") -and ($runSrc -match "'Cold', 'Teardown', 'Summary'\)\s*\}") -and ($runSrc -match '-Checks, -Teardown, -ForceProvision and -ForceDeploy belong to -ReuseEstate'))
Assert 'runner: the estate record is written by the phases (Start-SkelEstate and the salt at Gate A; the provision hash after Provision and Reprovision; a service hash after each Deploy; the client job; the torn-down mark after Teardown)' (($runSrc -match 'Start-SkelEstate -Environment') -and ($runSrc -match 'Set-SkelEstateSalt') -and ($runSrc -match 'Set-SkelEstateProvision -Hash \$provHash -Kind fresh') -and ($runSrc -match 'Set-SkelEstateProvision -Hash \$provHash -Kind incremental') -and ($runSrc -match 'Set-SkelEstateService -Service') -and ($runSrc -match 'Set-SkelEstateClientJob') -and ($runSrc -match 'Set-SkelEstateTornDown'))
Assert 'runner: the Reprovision phase is an incremental azd provision (log azd-provision-incremental, no --no-state, behind the gate) and a failure writes the GS-01 record from that evidence; Gate A and the fresh-estate parts are not in the incremental phases' (($runSrc -match "'Reprovision' \{") -and ($runSrc -match "-LogName 'azd-provision-incremental'") -and ($runSrc -match "Write-SkelProvisionFailure -Message \`$_.Exception.Message -ProvisionEvidence 'azd-provision-incremental'") -and ($reuseSrc -match "\`$phases.Add\('Reprovision'\)") -and ($reuseSrc -notmatch "\`$phases.Add\('WhatIf'\)") -and ($reuseSrc -notmatch "\`$phases.Add\('Provision'\)"))
Assert 'runner: Deploy takes the planned services in reuse mode and deploys the three otherwise; the client job is kept when it exists and is current; the reuse plan is printed before anything runs and a blocked plan stops the run' (($runSrc -match '-Services \$deployServices') -and ($prvSrc -match '\[string\[\]\]\$Services = @\(\)') -and ($runSrc -match 'not re-created \(reuse mode\)') -and ($runSrc -match 'Format-SkelReusePlan -Plan \$script:ReusePlan') -and ($runSrc -match "Reuse mode stopped:"))
Assert 'runner: the Teardown phase is in the plan only with -Teardown; the estate is kept otherwise (the summary says so and names the next commands)' (($reuseSrc -match 'if \(\$Teardown\) \{ \$phases.Add\(.Teardown.\) \}') -and ($runSrc -match 'The estate is KEPT\. Next:'))
Assert 'runner: GS-05 no longer waits for SQL to pause (no Wait-SkelCold, no cold run, no GS-COLD / GS-WARM / GS-WRMUP references), -SkipColdWait and -MaxColdMinutes are obsolete and ignored with a note' (($cks -notmatch 'Wait-SkelCold') -and ($cks -notmatch "GS-COLD|GS-WRMUP|'GS-WARM'") -and ($runSrc -match 'are obsolete') -and ($runSrc -notmatch '-SkipColdWait:\$SkipColdWait') -and ($runSrc -notmatch '-MaxColdMinutes \$MaxColdMinutes'))
Assert 'GS-05: the teardown writes DEMO_WARM=false after azd down (the estate was left warm)' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonTeardown.ps1') -Raw) -match "Set-AzdEnvValue -Name 'DEMO_WARM' -Value 'false'")
Assert 'GS-05: warm-up.ps1 reports the ClamAV 401 as a note (expected: the route needs a platform role), a warning only for another failure, and documents the docs-service /readyz option' (((Get-Content (Join-Path $demoRoot 'scripts/hooks/warm-up.ps1') -Raw) -match "if \(\`$clam\.mode -eq 'unauthenticated'\) \{ Write-Step") -and ((Get-Content (Join-Path $demoRoot 'scripts/hooks/warm-up.ps1') -Raw) -match 'GET /readyz'))

# ======================================================================================================================
# DEV-080 / DEV-081: PHASE-BODY SMOKE TEST. An earlier run stopped in the Deploy phase on `$null.Count` (an empty array returned from an `if` is unrolled to $null) that 376 green tests missed, because no test ran
# a phase body of Run-Skeleton.ps1. Here every phase runs, in a child pwsh (the runner ends with `exit`), under Set-StrictMode -Version Latest, from a temporary copy of the REAL Run-Skeleton.ps1 into which tests/SmokeMocks.ps1 is
# dot-sourced after the libraries: az, azd, REST, Log Analytics and the Azure-calling check/provision functions are mocked (built from the real parameter blocks); the phase bodies, the reuse planning, the estate record, the result
# records and the Gate GS summary are real. Modes: full, fresh reuse, targeted reuse (-Checks) and incremental reuse (provision skipped / deploy subset / deploy none).
# ======================================================================================================================
# ======================================================================================================================
# D-GS12B (gs12b-fix-dev): UNIT TESTS of the earlier run fix and the speed-ups
#   01  a log query with ZERO rows is "not ingested yet", not a failed read (late rows, permanent zero rows)      02a warm from the start (six warm apps)
#   02b live job results (the shared reader is tested in Test-Hooks.ps1; the client job here)                      02c parallel lanes (pure planning, state files, log splitting)
#   02d the second provision of GS-02 is reused      02e in-step retries of transient platform errors            03 the postdeploy hook runs once      04 the exit code
# ======================================================================================================================
$savedGs = @{}; foreach ($fn in 'Get-SkelNow', 'Start-SkelPoll', 'Get-ApimGatewayRows') { $savedGs[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z', [System.Globalization.CultureInfo]::InvariantCulture); $script:gwReads = 0; $script:gwScript = { param($n) @{ kind = 'empty' } }
function Get-SkelNow { return $script:vNow }
function Start-SkelPoll { param($Seconds) $script:vNow = $script:vNow.AddSeconds($Seconds) }
function Get-ApimGatewayRows { param($Since, $ApiPrefix, $WorkspaceId)
    $script:gwReads++
    $s = & $script:gwScript $script:gwReads
    $ok = @{ ok = $true; source = 'data-api'; refused = $false; status = 200; code = ''; message = ''; utc = '' }
    switch ($s.kind) {
        'empty' { $script:LogReadLast = $ok; return @() }   # what Invoke-SkelLogQuery does for a read that worked and found no row: an empty array, which the pipeline unrolls to $null
        'rows' { $script:LogReadLast = $ok; return $s.rows }
        'refused' { $script:LogReadLast = @{ ok = $false; source = 'none'; refused = $true; status = 403; code = 'refused'; message = "Log Analytics could not be read: the data API REFUSED the query (HTTP 403 InsufficientAccessError) and the ARM query route failed too (HTTP 503). This is not 'no lines yet': the outcome of the run is unknown, not failed"; utc = '' }; return $null }
        'error' { $script:LogReadLast = @{ ok = $false; source = 'none'; refused = $false; status = 503; code = 'error'; message = 'Log Analytics could not be read: the data API failed (HTTP 503) and the ARM query route failed too (HTTP 503)'; utc = '' }; return $null }
    }
}
$gw403 = @([ordered]@{ TimeGenerated = '2026-11-24T12:01:00.000Z'; ApiId = 'mcp-tf-extraction'; Method = 'POST'; ResponseCode = 403; Backend = $null })
$gw200 = @([ordered]@{ TimeGenerated = '2026-11-24T12:01:00.000Z'; ApiId = 'mcp-tf-extraction'; Method = 'POST'; ResponseCode = 200; Backend = 200 })
$until403 = { param($r) (Test-RefusalRows -Rows $r -Expect 403 -RequireApim).ok }
$origGwEnv = $env:SKEL_GATEWAY_LOG_WAIT_SECONDS; Remove-Item Env:\SKEL_GATEWAY_LOG_WAIT_SECONDS -ErrorAction SilentlyContinue
try {
    Assert 'DEV-083: the defect class is real: a function that returns an empty array returns NOTHING ($null at the caller), so "$null" cannot mean a failed read' ($null -eq (& { function f { return @() }; f }))
    Assert 'DEV-083: the four read states are told apart: refused, error, ok-empty (the read worked, no row yet), ok-rows; no recorded state means the read worked' ((Get-SkelLogReadKind -State @{ ok = $false; refused = $true } -RowCount 0) -eq 'refused' -and (Get-SkelLogReadKind -State @{ ok = $false; refused = $false } -RowCount 0) -eq 'error' -and (Get-SkelLogReadKind -State @{ ok = $true } -RowCount 0) -eq 'ok-empty' -and (Get-SkelLogReadKind -State @{ ok = $true } -RowCount 3) -eq 'ok-rows' -and (Get-SkelLogReadKind -State $null -RowCount 0) -eq 'ok-empty' -and (Get-SkelLogReadKind -State $null -RowCount 1) -eq 'ok-rows')
    # late rows: 5 empty reads, then the rows (75 s late, inside the 42 to 121 s of an earlier run)
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) if ($n -le 5) { @{ kind = 'empty' } } else { @{ kind = 'rows'; rows = $gw403 } } }
    $wLate = Wait-ApimGatewayRows -Since $script:vNow -Until $until403 -TimeoutSeconds 300 -IntervalSeconds 15
    Assert 'DEV-083: rows that arrive 75 s late are WAITED FOR: five empty reads (zero rows, no failure), then the rows satisfy the wait; no failure text, not "no rows"' ($wLate.Satisfied -and ($wLate.Reads -eq 6) -and ($wLate.EmptyReads -eq 5) -and ($wLate.WaitedSeconds -eq 75) -and ($wLate.LogReadFailure -eq '') -and ($wLate.BlockReason -eq '') -and (-not $wLate.NoRows))
    Assert 'DEV-083: the old behaviour (stop after three empty reads) would have ended this wait at 30 s: the wait kept going past the failed-read limit' (($wLate.Reads -gt $script:LogReadFailureLimit))
    # 121 s late with the DEFAULT window (420 s: at least 300)
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) if ($n -le 8) { @{ kind = 'empty' } } else { @{ kind = 'rows'; rows = $gw403 } } }
    $wDef = Wait-ApimGatewayRows -Since $script:vNow -Until $until403
    Assert 'DEV-083: the default window is Get-SkelGatewayWaitSeconds (420 s, at least 300): rows 121 s late are caught without a timeout argument' ($wDef.Satisfied -and ($wDef.WaitedSeconds -eq 120) -and ((Get-SkelGatewayWaitSeconds) -ge 300))
    $env:SKEL_GATEWAY_LOG_WAIT_SECONDS = '600'; $w600 = Get-SkelGatewayWaitSeconds; $env:SKEL_GATEWAY_LOG_WAIT_SECONDS = '10'; $w10 = Get-SkelGatewayWaitSeconds; $env:SKEL_GATEWAY_LOG_WAIT_SECONDS = 'abc'; $wBad = Get-SkelGatewayWaitSeconds; Remove-Item Env:\SKEL_GATEWAY_LOG_WAIT_SECONDS
    Assert 'DEV-083: the gateway log window is configurable (SKEL_GATEWAY_LOG_WAIT_SECONDS, 30 to 7200 s); a value that is too small or not a number is ignored' (($w600 -eq 600) -and ($w10 -eq 420) -and ($wBad -eq 420))
    # permanent zero rows: the window ends, BLOCKED with a reason, never fail
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) @{ kind = 'empty' } }
    $wZero = Wait-ApimGatewayRows -Since $script:vNow -Until $until403 -TimeoutSeconds 300 -IntervalSeconds 15
    $zeroTest = Test-RefusalRows -Rows $wZero.Rows -Expect 403 -RequireApim
    Assert 'DEV-083: permanent zero rows: the wait runs the WHOLE window (20+ reads, not 3), then returns NoRows with a BlockReason that says the outcome is unknown, not failed' ((-not $wZero.Satisfied) -and $wZero.NoRows -and ($wZero.Reads -ge 20) -and ($wZero.EmptyReads -eq $wZero.Reads) -and ($wZero.WaitedSeconds -ge 300) -and ($wZero.LogReadFailure -eq '') -and ($wZero.BlockReason -match 'no APIM gateway log row arrived') -and ($wZero.BlockReason -match 'unknown, not failed'))
    Assert 'DEV-083: the refusal sub-check of a window that ended with zero rows is BLOCKED (the reason in the detail), never fail; rows that arrived but are the wrong ones are still a fail' ((Get-SkelRefusalStatus -Test $zeroTest -LogReadFailure $wZero.BlockReason) -eq 'blocked' -and (Get-SkelRefusalStatus -Test $zeroTest -LogReadFailure '') -eq 'fail')
    # refusals and errors count toward the failed-read limit, and only they
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) @{ kind = 'refused' } }
    $wRef = Wait-ApimGatewayRows -Since $script:vNow -Until $until403 -TimeoutSeconds 600 -IntervalSeconds 30
    Assert 'DEV-083: a REFUSED read still stops after three failed reads and carries the refusal text; it is not "no rows"' ((-not $wRef.Satisfied) -and ($wRef.Reads -eq 3) -and ($wRef.LogReadFailure -match 'REFUSED') -and (-not $wRef.NoRows) -and ($wRef.BlockReason -eq $wRef.LogReadFailure))
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) @{ kind = 'error' } }
    $wErr = Wait-ApimGatewayRows -Since $script:vNow -Until $until403 -TimeoutSeconds 600 -IntervalSeconds 30
    Assert 'DEV-083: an ERROR read (both routes failed, no refusal) also counts toward the limit and is reported' (($wErr.Reads -eq 3) -and ($wErr.LogReadFailure -match 'HTTP 503') -and (-not $wErr.NoRows))
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) switch ($n) { 1 { @{ kind = 'refused' } } 2 { @{ kind = 'refused' } } 3 { @{ kind = 'empty' } } 4 { @{ kind = 'refused' } } 5 { @{ kind = 'refused' } } default { @{ kind = 'rows'; rows = $gw403 } } } }
    $wMix = Wait-ApimGatewayRows -Since $script:vNow -Until $until403 -TimeoutSeconds 600 -IntervalSeconds 15
    Assert 'DEV-083: only failures in a row count: two refusals, one working (empty) read, two more refusals do NOT reach the limit of three; the rows then satisfy the wait' ($wMix.Satisfied -and ($wMix.Reads -eq 6) -and ($wMix.LogReadFailure -eq ''))
    # rows that are not the expected ones: a real result (fail), not blocked
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) @{ kind = 'rows'; rows = $gw200 } }
    $wWrong = Wait-ApimGatewayRows -Since $script:vNow -Until $until403 -TimeoutSeconds 60 -IntervalSeconds 15
    Assert 'DEV-083: rows that arrived but are not the expected code (a 200 where 403 was expected) are a real result: no BlockReason, so the check says fail' ((-not $wWrong.Satisfied) -and (-not $wWrong.NoRows) -and ($wWrong.BlockReason -eq '') -and (@($wWrong.Rows).Count -eq 1) -and ((Get-SkelRefusalStatus -Test (Test-RefusalRows -Rows $wWrong.Rows -Expect 403 -RequireApim) -LogReadFailure $wWrong.BlockReason) -eq 'fail'))
    # the refusal attempts on top of the wait
    $script:callN = 0; $callFn = { $script:callN++; @{ status = 'called' } }
    $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) if ($n -le 5) { @{ kind = 'empty' } } else { @{ kind = 'rows'; rows = $gw403 } } }
    $aLate = Invoke-SkelRefusalAttempts -Call $callFn -Expect 403 -RequireApim -Attempts 3 -WaitSeconds 60
    Assert 'DEV-083: Invoke-SkelRefusalAttempts with rows 75 s late passes on the FIRST attempt (one call to the agent): the empty reads are waited out, not counted as failures' ($aLate.Test.ok -and ($script:callN -eq 1) -and ($aLate.LogReadFailure -eq '') -and ((Get-SkelRefusalStatus -Test $aLate.Test -LogReadFailure $aLate.LogReadFailure) -eq 'pass'))
    $script:callN = 0; $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) @{ kind = 'empty' } }
    $aZero = Invoke-SkelRefusalAttempts -Call $callFn -Expect 403 -RequireApim -Attempts 3 -WaitSeconds 60
    Assert 'DEV-083: Invoke-SkelRefusalAttempts with permanent zero rows stops after ONE call (calling again cannot help), is BLOCKED with the reason, and waited the whole default window' ((-not $aZero.Test.ok) -and ($script:callN -eq 1) -and ($aZero.LogReadFailure -match 'no APIM gateway log row arrived') -and ((Get-SkelRefusalStatus -Test $aZero.Test -LogReadFailure $aZero.LogReadFailure) -eq 'blocked') -and (($script:vNow - [DateTimeOffset]::Parse('2026-11-24T12:00:00Z')).TotalSeconds -ge 420))
    $script:callN = 0; $script:gwReads = 0; $script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:gwScript = { param($n) @{ kind = 'rows'; rows = $gw200 } }
    $aWrong = Invoke-SkelRefusalAttempts -Call $callFn -Expect 403 -RequireApim -Attempts 3 -WaitSeconds 60 -LogWaitSeconds 60
    Assert 'DEV-083: with rows that are the wrong ones the attempts go on (propagation) and the check ends fail, as before' ((-not $aWrong.Test.ok) -and ($script:callN -eq 3) -and ($aWrong.LogReadFailure -eq '') -and ((Get-SkelRefusalStatus -Test $aWrong.Test -LogReadFailure $aWrong.LogReadFailure) -eq 'fail'))
    Assert 'DEV-083: every caller of the gateway wait reads the BlockReason (the refusal sub-checks, agent A 200 of GS-02, the GS-05 first-tool timing) and none passes its own 30 s interval or 420/600 s limit' ((@([regex]::Matches($cks, "Wait-ApimGatewayRows -Since [^\r\n]*-TimeoutSeconds \d")).Count -eq 0) -and ($cks -match "Get-Prop \`$w 'BlockReason'") -and (@([regex]::Matches($cks, "Get-Prop \`$w 'BlockReason' \(Get-Prop \`$w 'LogReadFailure' ''\)")).Count -ge 3))
}
finally { foreach ($fn in $savedGs.Keys) { Set-Item "Function:\$fn" $savedGs[$fn] }; if ($origGwEnv) { $env:SKEL_GATEWAY_LOG_WAIT_SECONDS = $origGwEnv } else { Remove-Item Env:\SKEL_GATEWAY_LOG_WAIT_SECONDS -ErrorAction SilentlyContinue } }

# ---- DEV-090: in-step retries of transient platform errors (the pure classifier, Invoke-AzRest, the native azd steps) ---------------------------------------------------------------------------------------------------
$rp = { param($s, $t, $m, $u, $a, $ra, [switch]$nf, [switch]$sr) Get-RestRetryPlan -Status $s -Text $t -Method $m -Url $u -Attempt $a -RetryAfterSeconds $ra -RetryNotFound:$nf -SafeToRepeat:$sr }
$armUrl = 'https://management.azure.com/subscriptions/s/resourceGroups/rg/providers/Microsoft.Web/sites/x?api-version=1'
$apimUrl = 'https://management.azure.com/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim/namedValues/tf-ks-extraction?api-version=1'
$laUrl = 'https://api.loganalytics.io/v1/workspaces/w/query'; $graphUrl = 'https://graph.microsoft.com/v1.0/servicePrincipals/x/appRoleAssignedTo'
$p429 = & $rp 429 'TooManyRequests' 'GET' $armUrl 0 30; $p429b = & $rp 429 'TooManyRequests' 'PUT' $armUrl 0 0; $p429x = & $rp 429 '' 'GET' $armUrl 5 0
Assert 'DEV-090: HTTP 429 is retried for any method with bounded exponential backoff (2, 4, 8 ...), Retry-After is honoured (capped at 90 s), and after five retries it stops' ($p429.Retry -and ($p429.Kind -eq 'throttled') -and ($p429.DelaySeconds -eq 30) -and ($p429b.DelaySeconds -eq 2) -and ((& $rp 429 '' 'GET' $armUrl 2 0).DelaySeconds -eq 8) -and (-not $p429x.Retry) -and ((& $rp 429 '' 'GET' $armUrl 0 500).DelaySeconds -eq 90))
Assert 'DEV-090: 503 is retried for any method (nothing was processed); 500, 502, 504 and 408 only for GET, PUT, PATCH, DELETE, or a POST that is marked safe to repeat, or a Log Analytics query' ((& $rp 503 '' 'POST' $armUrl 0 0).Retry -and (& $rp 500 '' 'GET' $armUrl 0 0).Retry -and (& $rp 502 '' 'DELETE' $armUrl 0 0).Retry -and (& $rp 504 '' 'PUT' $armUrl 0 0).Retry -and (& $rp 408 '' 'GET' $armUrl 0 0).Retry -and (-not (& $rp 500 '' 'POST' $armUrl 0 0).Retry) -and (-not (& $rp 504 '' 'POST' $armUrl 0 0).Retry) -and (& $rp 500 '' 'POST' $armUrl 0 0 -sr).Retry -and (& $rp 502 '' 'POST' $laUrl 0 0).Retry -and (& $rp 500 '' 'POST' ($armUrl.Replace('/sites/x?', '/workspaces/w/api/query?')) 0 0).Retry)
$pLock = & $rp 409 '{"code":"ServiceLocked","message":"Service is locked"}' 'PUT' $apimUrl 0 0
Assert 'DEV-090: API Management ServiceLocked (409) and a 409 on an API Management resource that says maintenance / in progress / being updated are retried with the long delays 15, 30, 60, 90, 90, 90 s (six retries), then stop' ($pLock.Retry -and ($pLock.Kind -eq 'apim-busy') -and ($pLock.DelaySeconds -eq 15) -and ((& $rp 409 'ServiceLocked' 'PUT' $apimUrl 2 0).DelaySeconds -eq 60) -and ((& $rp 409 'ServiceLocked' 'PUT' $apimUrl 5 0).Retry) -and (-not (& $rp 409 'ServiceLocked' 'PUT' $apimUrl 6 0).Retry) -and (& $rp 409 'Another operation is in progress' 'PUT' $apimUrl 0 0).Retry -and (& $rp 409 'The service is being updated (maintenance)' 'POST' $apimUrl 0 0).Retry)
$never = @(@(400, 'InvalidTemplate'), @(401, 'Unauthorized'), @(403, 'AuthorizationFailed'), @(404, 'ResourceNotFound'), @(412, 'PreconditionFailed'), @(422, 'Unprocessable')) | ForEach-Object { (& $rp $_[0] $_[1] 'GET' $armUrl 0 0).Retry }
Assert 'DEV-090: validation and authorization errors are NEVER retried (400, 401, 403, 404, 412, 422), nor a 409 that is not a maintenance lock (a name conflict on API Management, any 409 elsewhere)' ((@($never | Where-Object { $_ }).Count -eq 0) -and (-not (& $rp 409 'Conflict: the named value already exists' 'PUT' $apimUrl 0 0).Retry) -and (-not (& $rp 409 'Conflict' 'PUT' $armUrl 0 0).Retry) -and (-not (& $rp 200 '' 'GET' $armUrl 0 0).Retry))
Assert 'DEV-090: a Graph 404 is retried only when the call site asks for it (replication lag of a just-created object); a 404 of ARM or without the flag is final' ((& $rp 404 'Request_ResourceNotFound' 'POST' $graphUrl 0 0 -nf).Retry -and ((& $rp 404 'Request_ResourceNotFound' 'POST' $graphUrl 0 0 -nf).Kind -eq 'replication') -and (-not (& $rp 404 'Request_ResourceNotFound' 'POST' $graphUrl 0 0).Retry) -and (-not (& $rp 404 'NotFound' 'GET' $armUrl 0 0 -nf).Retry) -and (-not (& $rp 404 'x' 'POST' $graphUrl 8 0 -nf).Retry))
Assert 'DEV-090: the text of the az CLI (no status) is classified too: a throttle, ServiceLocked, a gateway timeout retry; an authorization or validation text does not' (((& $rp 0 'ERROR: TooManyRequests: Rate limit' 'GET' '' 0 0).Kind -eq 'throttled') -and ((& $rp 0 '(ServiceLocked) The service is locked' 'GET' '' 0 0).Kind -eq 'apim-busy') -and ((& $rp 0 'GatewayTimeout' 'GET' '' 0 0).Kind -eq 'server-error') -and (-not (& $rp 0 'AuthorizationFailed: the client does not have authorization' 'GET' '' 0 0).Retry) -and (-not (& $rp 0 'InvalidTemplateDeployment: the template is not valid' 'GET' '' 0 0).Retry))
Assert 'DEV-093: a 5xx TEXT (status unknown) is retried only for an idempotent method (GET, PUT, PATCH, DELETE, HEAD), a repeat-safe call or a Log Analytics query: a POST / create text is final, whatever the text says' ((-not (& $rp 0 'GatewayTimeout' 'POST' '' 0 0).Retry) -and (-not (& $rp 0 'InternalServerError' 'POST' '' 0 0).Retry) -and (& $rp 0 'GatewayTimeout' 'POST' '' 0 0 -sr).Retry -and (& $rp 0 'BadGateway' 'PUT' '' 0 0).Retry -and (& $rp 0 'BadGateway' 'DELETE' '' 0 0).Retry -and (& $rp 0 'BadGateway' 'HEAD' '' 0 0).Retry -and (& $rp 0 'GatewayTimeout' 'POST' 'https://api.loganalytics.io/v1/workspaces/w/query' 0 0).Retry)
# Invoke-AzRest with a scripted sequence of answers (no real call, no real sleep)
$savedRest = @{}; foreach ($fn in 'Invoke-BearerRest', 'Start-RestBackoff') { $savedRest[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:brQueue = [System.Collections.Generic.Queue[object]]::new(); $script:brCalls = 0; $script:brDelays = [System.Collections.Generic.List[double]]::new()
function Invoke-BearerRest { param($Method, $Url, $Token, $Resource, $Body, $Headers, $TimeoutSec) $script:brCalls++; if ($script:brQueue.Count -gt 0) { return $script:brQueue.Dequeue() } return @{ status = 200; body = [pscustomobject]@{ ok = $true }; headers = @{} } }
function Start-RestBackoff { param($Seconds) $script:brDelays.Add([double]$Seconds) }
$answer = { param($status, $code, $headers) @{ status = $status; body = [pscustomobject]@{ error = [pscustomobject]@{ code = $code; message = "$code message" } }; headers = $(if ($headers) { $headers } else { @{} }) } }
try {
    $script:brQueue.Enqueue((& $answer 503 'ServiceUnavailable')); $script:brQueue.Enqueue((& $answer 503 'ServiceUnavailable'))
    $r1 = Invoke-AzRest -Method GET -Url $armUrl 6>$null
    Assert 'DEV-090: Invoke-AzRest retries two 503 answers (2 s, then 4 s) and returns the third, good one' (($r1.ok -eq $true) -and ($script:brCalls -eq 3) -and (($script:brDelays -join ',') -eq '2,4'))
    $script:brCalls = 0; $script:brDelays.Clear(); $script:brQueue.Enqueue((& $answer 429 'TooManyRequests' @{ 'Retry-After' = @('30') }))
    $r2 = Invoke-AzRest -Method PUT -Url $armUrl -Body @{ a = 1 } 6>$null
    Assert 'DEV-090: a 429 with Retry-After 30 waits 30 s (the header, a string[] of Invoke-WebRequest) before the next try' (($r2.ok -eq $true) -and (($script:brDelays -join ',') -eq '30') -and ((Get-RestRetryAfterSeconds -Headers @{ 'retry-after' = '12' }) -eq 12) -and ((Get-RestRetryAfterSeconds -Headers $null) -eq 0) -and ((Get-RestRetryAfterSeconds -Headers @{ 'Retry-After' = 'Wed, 21 Oct 2026 07:28:00 GMT' }) -eq 0))
    foreach ($st in 400, 401, 403, 404, 412) {
        $script:brCalls = 0; $script:brDelays.Clear(); $script:brQueue.Enqueue((& $answer $st 'SomeCode'))
        $r3 = Invoke-AzRest -Method GET -Url $armUrl -AllowFail 6>$null
        if (-not ((Test-AzFailed $r3) -and $r3.ExitCode -eq $st -and $script:brCalls -eq 1 -and $script:brDelays.Count -eq 0 -and $r3.Retries -eq 0)) { Assert "DEV-090: HTTP $st is final at once (1 call, no wait)" $false; break }
        if ($st -eq 412) { Assert 'DEV-090: 400, 401, 403, 404 and 412 through Invoke-AzRest are final at once: one call, no backoff, Retries 0' $true }
    }
    $script:brCalls = 0; $script:brDelays.Clear(); 1..3 | ForEach-Object { $script:brQueue.Enqueue((& $answer 409 'ServiceLocked')) }
    $r4 = Invoke-AzRest -Method PUT -Url $apimUrl -Body @{ properties = @{ value = 'running' } } 6>$null
    Assert 'DEV-090: an API Management ServiceLocked (409) is retried in the step (15, 30, 60 s) until the gateway is free' (($r4.ok -eq $true) -and (($script:brDelays -join ',') -eq '15,30,60'))
    $script:brCalls = 0; $script:brDelays.Clear(); 1..12 | ForEach-Object { $script:brQueue.Enqueue((& $answer 503 'ServiceUnavailable')) }
    $r5 = Invoke-AzRest -Method GET -Url $armUrl -AllowFail 6>$null; $thrown5 = Throws { 1..12 | ForEach-Object { $script:brQueue.Enqueue((& $answer 503 'ServiceUnavailable')) }; Invoke-AzRest -Method GET -Url $armUrl 6>$null }
    Assert 'DEV-090: the retries are BOUNDED: a platform that keeps answering 503 gets five retries (six calls, the delays 2 4 8 16 32), then the failure is returned with Retries 5, or thrown with the count' ((Test-AzFailed $r5) -and ($r5.Retries -eq 5) -and ($r5.ExitCode -eq 503) -and ($thrown5 -match 'failed \(HTTP 503\)') -and ($thrown5 -match 'after 5 retries'))
    $script:brQueue.Clear(); $script:brCalls = 0; $script:brDelays.Clear(); $script:brQueue.Enqueue((& $answer 404 'Request_ResourceNotFound')); $script:brQueue.Enqueue((& $answer 404 'Request_ResourceNotFound'))
    $r6 = Invoke-AzRest -Method POST -Url $graphUrl -Body @{ a = 1 } -RetryNotFound 6>$null
    $script:brQueue.Enqueue((& $answer 404 'Request_ResourceNotFound')); $script:brCalls = 0
    $r7 = Invoke-AzRest -Method POST -Url $graphUrl -Body @{ a = 1 } -AllowFail 6>$null
    Assert 'DEV-090: -RetryNotFound retries a Graph 404 (replication lag); the same 404 without the flag is final' (($r6.ok -eq $true) -and (Test-AzFailed $r7) -and ($r7.ExitCode -eq 404) -and ($script:brCalls -eq 1))
    $script:brQueue.Clear(); $script:brCalls = 0; $script:brQueue.Enqueue((& $answer 503 'ServiceUnavailable'))
    $r8 = Invoke-AzRest -Method GET -Url $armUrl -AllowFail -NoRetry 6>$null
    Assert 'DEV-090: -NoRetry switches the retries off' ((Test-AzFailed $r8) -and ($script:brCalls -eq 1))
    $script:brQueue.Clear(); $script:brCalls = 0; $script:brQueue.Enqueue((& $answer 500 'InternalServerError'))
    $r9 = Invoke-AzRest -Method POST -Url $armUrl -Body @{ a = 1 } -AllowFail 6>$null
    Assert 'DEV-090: a 500 of a POST that may already have been processed is NOT repeated (no duplicate execution of a start request)' ((Test-AzFailed $r9) -and ($script:brCalls -eq 1))
}
finally { foreach ($fn in $savedRest.Keys) { Set-Item "Function:\$fn" $savedRest[$fn] } }
# the Graph app role grant retries the replication 404 of a just-created principal
Assert 'DEV-090: Grant-DemoAppRole posts the assignment through Invoke-GraphReplicated (the project identity of a throwaway agent can answer 404 for a few seconds)' ((Get-Content (Join-Path $demoRoot 'scripts/entra/lib/EntraApps.ps1') -Raw) -match 'Invoke-GraphReplicated -Method POST -Path "/servicePrincipals/\$\{ResourceSpId\}/appRoleAssignedTo"')
# the native azd steps: the same approved command repeats after a transient platform failure
$savedNat = @{}; foreach ($fn in 'Invoke-SkelNative', 'Start-SkelPoll') { $savedNat[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:natScript = $null; $script:natCalls = 0; $script:natPauses = [System.Collections.Generic.List[double]]::new()
function Invoke-SkelNative { param($File, $Arguments, $LogName, $WorkingDirectory, [switch]$Quiet, $Environment) $script:natCalls++; return (& $script:natScript $script:natCalls) }
function Start-SkelPoll { param($Seconds) $script:natPauses.Add([double]$Seconds) }
try {
    $script:natScript = { param($n) if ($n -eq 1) { @{ ExitCode = 1; Lines = @('ERROR: deployment failed', '(ServiceLocked) The service is locked by another operation'); Seconds = 60.0 } } else { @{ ExitCode = 0; Lines = @(); Seconds = 240.0 } } }
    $n1 = Invoke-SkelNativeRetry -File 'azd' -Arguments @('provision') -LogName 'x' 6>$null 3>$null
    Assert 'DEV-090: azd provision that fails with ServiceLocked runs again after a 60 s pause and succeeds: Retries 1, the seconds of both runs add up, the kind is recorded' (($n1.ExitCode -eq 0) -and ($n1.Retries -eq 1) -and ($script:natCalls -eq 2) -and (($script:natPauses -join ',') -eq '60') -and ($n1.Seconds -eq 300) -and ($n1.RetryKinds -contains 'apim-busy'))
    $script:natCalls = 0; $script:natPauses.Clear(); $script:natScript = { param($n) @{ ExitCode = 1; Lines = @('ERROR: (ServiceLocked) The service is locked'); Seconds = 5.0 } }
    $n2 = Invoke-SkelNativeRetry -File 'azd' -Arguments @('provision') -LogName 'x' 6>$null 3>$null
    Assert 'DEV-090: the repeats are bounded (two, after 60 s and 120 s) and the last failure is returned unchanged' (($n2.ExitCode -eq 1) -and ($n2.Retries -eq 2) -and ($script:natCalls -eq 3) -and (($script:natPauses -join ',') -eq '60,120'))
    $script:natCalls = 0; $script:natPauses.Clear(); $script:natScript = { param($n) @{ ExitCode = 1; Lines = @('ERROR: AuthorizationFailed: the client does not have authorization to perform action'); Seconds = 5.0 } }
    $n3 = Invoke-SkelNativeRetry -File 'azd' -Arguments @('provision') -LogName 'x' 6>$null 3>$null; $calls3 = $script:natCalls
    $script:natCalls = 0; $script:natScript = { param($n) @{ ExitCode = 1; Lines = @("ERROR: hook 'postprovision' failed (exit 1)"); Seconds = 5.0 } }
    $n4 = Invoke-SkelNativeRetry -File 'azd' -Arguments @('provision') -LogName 'x' 6>$null 3>$null
    Assert 'DEV-090: an authorization error and a hook failure are final: one run each, no repeat, no pause' (($n3.Retries -eq 0) -and ($n4.Retries -eq 0) -and ($calls3 -eq 1) -and ($script:natCalls -eq 1) -and ($script:natPauses.Count -eq 0))
    # azd deploy: the postdeploy hook (agents) runs once, after the last service
    $savedDep = @{}; foreach ($fn in 'Test-SkelWorkflowPackage', 'Invoke-SkelWorkflowFallback', 'Get-DemoRoot') { $savedDep[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
    $script:depEnv = [System.Collections.Generic.List[string]]::new()
    function Test-SkelWorkflowPackage { param($Environment) return @{ ok = $script:pkgOk; reason = 'x'; missing = @(); entries = 1; zipSha256 = 'x' } }
    function Invoke-SkelWorkflowFallback { param($Environment) $script:depEnv.Add('fallback') }
    function Get-DemoRoot { return $tmp }
    $script:natScript = { param($n) $svc = $script:lastDeploySvc; @{ ExitCode = 0; Lines = @(); Seconds = 3.0 } }
    function Invoke-SkelNative { param($File, $Arguments, $LogName, $WorkingDirectory, [switch]$Quiet, $Environment) $script:depEnv.Add("$($Arguments[1])=$(if ($Environment.ContainsKey('DEMO_DEFER_POSTDEPLOY')) { 'deferred' } else { 'runs-hook' })"); return @{ ExitCode = 0; Lines = @(); Seconds = 3.0 } }
    try {
        $script:pkgOk = $true; $script:depEnv.Clear(); $null = Invoke-SkelDeploy -Environment 'tskel' 6>$null 3>$null
        $depAll = @($script:depEnv)
        $script:depEnv.Clear(); $null = Invoke-SkelDeploy -Environment 'tskel' -Services @('docs-service') 6>$null 3>$null; $depOne = @($script:depEnv)
        $script:depEnv.Clear(); $null = Invoke-SkelDeploy -Environment 'tskel' -Services @('workflow', 'mcp-adapters') 6>$null 3>$null; $depTwo = @($script:depEnv)
        $script:pkgOk = $false; $script:depEnv.Clear(); $null = Invoke-SkelDeploy -Environment 'tskel' -AllowFallback 6>$null 3>$null; $depFb = @($script:depEnv)
        Assert 'DEV-088: with three services azd runs the postdeploy hook once: workflow and docs-service defer it (DEMO_DEFER_POSTDEPLOY=true), mcp-adapters, the last, runs it' (($depAll -join ',') -eq 'workflow=deferred,docs-service=deferred,mcp-adapters=runs-hook')
        Assert 'DEV-088: a single service (reuse mode) always runs the hook; two services defer the first only; with the workflow on the config-zip fallback the last azd deploy (mcp-adapters) runs it' ((($depOne -join ',') -eq 'docs-service=runs-hook') -and (($depTwo -join ',') -eq 'workflow=deferred,mcp-adapters=runs-hook') -and (($depFb -join ',') -eq 'fallback,docs-service=deferred,mcp-adapters=runs-hook'))
    }
    finally { foreach ($fn in $savedDep.Keys) { Set-Item "Function:\$fn" $savedDep[$fn] } }
}
finally { foreach ($fn in $savedNat.Keys) { Set-Item "Function:\$fn" $savedNat[$fn] } }
Assert 'DEV-088: the postdeploy hook returns early only on DEMO_DEFER_POSTDEPLOY=true, after the plan, before the Function health wait and the agent deployment (unset: it always runs); azd.yaml still has one project-level postdeploy' ((($pdSrc = Get-Content (Join-Path $demoRoot 'scripts/hooks/postdeploy.ps1') -Raw) -match "DEMO_DEFER_POSTDEPLOY' -Default 'false'\) -eq 'true'\) \{[^\r\n]*return \}") -and ($pdSrc.IndexOf('DEMO_DEFER_POSTDEPLOY') -lt $pdSrc.IndexOf('Function app /api/healthz')) -and ($pdSrc.IndexOf('DEMO_DEFER_POSTDEPLOY') -gt $pdSrc.IndexOf('PlanOnly: nothing was changed')))

# ---- DEV-084: warm from the start (six warm apps), the estate `warm` field, the guardrail --------------------------------------------------------------------------------------------------------------------------
$warmApps = @(Get-SkelWarmApps)
Assert 'DEV-084: the warm apps are the six with `warm: true` in resources.bicep (docs-service, mcp-adapters and the four simulators); workbench and approval-service are not' (($warmApps.Count -eq 6) -and ($warmApps -contains 'sim-payment-hub') -and ($warmApps -contains 'sim-trade-finance') -and ($warmApps -contains 'sim-core-banking') -and ($warmApps -contains 'sim-screening') -and ($warmApps -notcontains 'workbench') -and ($warmApps -notcontains 'approval-service') -and ((Get-Content (Join-Path $demoRoot 'infra/resources.bicep') -Raw) -split 'warm: true').Count -eq 7)
Assert 'DEV-084: Get-SkelEnvValues -Warm sets DEMO_WARM=true; the default stays false; Initialize-SkelEnv takes -Warm and the Env phase passes it unless -NoWarmFromStart' (((Get-SkelEnvValues -NotifyEmail 'a@b.co' -Warm).DEMO_WARM -eq 'true') -and ((Get-SkelEnvValues -NotifyEmail 'a@b.co').DEMO_WARM -eq 'false') -and ($prvSrc -match '\[switch\]\$Warm\)') -and ($runSrc -match '-Warm:\(-not \$NoWarmFromStart\)') -and ($runSrc -match '\[switch\]\$NoWarmFromStart'))
Assert 'DEV-084: the gate texts of the Provision and Cold phases name the six warm apps (O-2: the old text said docs-service and mcp-adapters only) and the first provision says it is warm from the start' (($runSrc -notmatch 'docs-service and mcp-adapters minReplicas 1') -and ($runSrc -match 'six apps with warm: true') -and ($runSrc -match 'sim-trade-finance, sim-core-banking, sim-screening, sim-payment-hub') -and ($runSrc -match "demoWarm=\`$\(if \(Test-SkelDemoWarm\) \{ 'true: warm from the start'"))
$savedWs = @{}; foreach ($fn in 'Get-SkelEstateResources', 'Invoke-Arm') { $savedWs[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:minRep = @{}; $script:envDw = $env:DEMO_WARM
function Get-SkelEstateResources { param($ResourceGroup) return @(@('workbench', 'approval-service') + (Get-SkelWarmApps) | ForEach-Object { [pscustomobject]@{ id = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-$_-tskel"; name = "ca-$_-tskel"; type = 'microsoft.app/containerapps'; sku = $null } }) }
function Invoke-Arm { param($Method, $IdPath, $ApiVersion, $Body, $Headers, [switch]$AllowFail) $n = ($IdPath -split '/')[-1]; if ($script:minRep.ContainsKey($n) -and $null -eq $script:minRep[$n]) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 500; Error = 'x' } }; $m = $(if ($script:minRep.ContainsKey($n)) { $script:minRep[$n] } else { 0 }); return [pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ scale = [pscustomobject]@{ minReplicas = $m; maxReplicas = 3 } } } } }
try {
    foreach ($k in $warmApps) { $script:minRep["ca-$k-tskel"] = 1 }
    $env:DEMO_WARM = 'true'; $ws6 = Get-SkelWarmState -Environment 'tskel'
    Assert 'DEV-084: the estate is warm only when DEMO_WARM=true AND all SIX warm apps read minReplicas >= 1 from ARM (the four simulators included); the state names every app' ($ws6.warm -and $ws6.envWarm -and ($ws6.apps.Count -eq 6) -and (@($ws6.notWarm).Count -eq 0) -and ($ws6.docsService -eq 1) -and ($ws6.mcpAdapters -eq 1) -and ((Get-SkelWarmText -State $ws6) -match 'sim-payment-hub 1') -and ((Get-SkelWarmText -State $ws6) -match 'docs-service 1'))
    $script:minRep['ca-sim-screening-tskel'] = 0; $wsOne = Get-SkelWarmState -Environment 'tskel'
    Assert 'DEV-084: one simulator at minReplicas 0 means NOT warm (the old check read only docs-service and mcp-adapters and said warm), and it is named in notWarm' ((-not $wsOne.warm) -and (@($wsOne.notWarm) -contains 'sim-screening') -and (@($wsOne.notWarm).Count -eq 1) -and ($wsOne.docsService -eq 1))
    $script:minRep['ca-sim-screening-tskel'] = $null; $wsUnk = Get-SkelWarmState -Environment 'tskel'
    Assert 'DEV-084: an app that cannot be read is unknown, and unknown is not warm' ((-not $wsUnk.warm) -and ($null -eq $wsUnk.apps['sim-screening']) -and ((Get-SkelWarmText -State $wsUnk) -match 'sim-screening unreadable'))
    $script:minRep['ca-sim-screening-tskel'] = 1; $env:DEMO_WARM = 'false'; $wsEnv = Get-SkelWarmState -Environment 'tskel'
    Assert 'DEV-084: replicas at 1 but DEMO_WARM=false in the azd environment is not warm either (the next provision would scale them down)' ((-not $wsEnv.warm) -and (@($wsEnv.notWarm).Count -eq 0) -and (-not $wsEnv.envWarm))
}
finally { foreach ($fn in $savedWs.Keys) { Set-Item "Function:\$fn" $savedWs[$fn] }; if ($null -ne $script:envDw) { $env:DEMO_WARM = $script:envDw } else { Remove-Item Env:\DEMO_WARM -ErrorAction SilentlyContinue } }
$caDocs = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-docs-service-tskel'; $caWb = '/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/containerApps/ca-workbench-tskel'
$mkCa = { param($id, $n) [pscustomobject]@{ resourceId = $id; changeType = 'Create'; after = [pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ scale = [pscustomobject]@{ minReplicas = $n; maxReplicas = 3 } } } } } }
$c7 = { param($changes, $warm) @(Test-WhatIfGuardrails -Changes $changes -Warm $warm | Where-Object { $_.name -like 'whatif:C7*' }) }
$c7a = @(& $c7 @((& $mkCa $caDocs 1), (& $mkCa $caWb 0)) $true); $c7b = @(& $c7 @((& $mkCa $caDocs 0)) $true); $c7c = @(& $c7 @((& $mkCa $caDocs 1)) $false); $c7d = @(& $c7 @((& $mkCa $caDocs 0), (& $mkCa $caWb 0)) $false); $c7e = @(& $c7 @((& $mkCa $caWb 1)) $true)
Assert 'DEV-084: the C7 guardrail expects minReplicas 1 of a warm app while DEMO_WARM=true (the first what-if of a warm-from-start estate must not fail) and 0 of every other app; cold, every app expects 0' ((@($c7a | Where-Object { $_.status -eq 'pass' }).Count -eq 2) -and ($c7b[0].status -eq 'fail') -and ($c7c[0].status -eq 'fail') -and (@($c7d | Where-Object { $_.status -eq 'pass' }).Count -eq 2) -and ($c7e[0].status -eq 'fail') -and ((Get-SkelGuardrailExpect -Row @{ expect = 0; warmExpect = 1 } -ResourceId $caDocs -Warm $true) -eq 1) -and ((Get-SkelGuardrailExpect -Row @{ expect = 0; warmExpect = 1 } -ResourceId $caWb -Warm $true) -eq 0) -and ((Get-SkelGuardrailExpect -Row @{ expect = 3 } -ResourceId $caDocs -Warm $true) -eq 3) -and ($prvSrc -match 'Get-SkelGuardrailExpect -Row \$g -ResourceId \(\[string\]\(Get-Prop \$m'))
$null = Write-SkelEstate -Record @{ schemaVersion = 1; estateId = 'e-warm'; environment = 'tskel'; provision = @{ hash = 'H' }; warm = $null; rearmCheck = $null; tornDownUtc = '' }
$null = Set-SkelEstateWarm -Warm $true -State @{ envWarm = $true; apps = ([ordered]@{ 'docs-service' = 1; 'mcp-adapters' = 1; 'sim-screening' = 1 }) } -Source 'verified-by-gs05'
$ew = (Read-SkelEstate).warm
Assert 'DEV-084: the estate record now carries `warm` (it was initialised to null and never written): warm, DEMO_WARM, the minReplicas read per app, when, by which invocation and how' (($ew.warm -eq $true) -and ($ew.envWarm -eq $true) -and ($ew.apps['docs-service'] -eq 1) -and ($ew.source -eq 'verified-by-gs05') -and ($null -ne $ew.verifiedUtc) -and ($null -ne $ew.invocationId))
Remove-Item (Get-SkelEstatePath) -Force -ErrorAction SilentlyContinue
$pvWarm = @(Get-ProvisionSubChecks -First $null -Second $null -Provision @{ exitCode = 0; minutes = '9.0'; demoWarm = 'true' }); $pvOld = @(Get-ProvisionSubChecks -First $null -Second $null -Provision @{ exitCode = 0; minutes = '9.0' })
Assert 'DEV-084: the GS-01 provision sub-check says which demoWarm the first provision ran with (true for a warm-from-start estate; a record that predates it says false)' ((@($pvWarm | Where-Object { $_.name -eq 'azd provision completed with demoWarm=true' }).Count -eq 1) -and (@($pvOld | Where-Object { $_.name -eq 'azd provision completed with demoWarm=false' }).Count -eq 1))
Assert 'DEV-084: GS-05 verifies and records the warm state and keeps the DEMO_WARM provision for an estate that is not warm (Gate, azd env set, --no-state), and the Provision phase records `warm.requested` in the estate' (($cks -match "Set-SkelEstateWarm -Warm \`$true -State \`$ws -Source 'verified-by-gs05'") -and ($cks -match "Set-SkelEstateWarm -Warm \(\[bool\]\`$ws2.warm\) -State \`$ws2 -Source 'demo-warm-provision'") -and ($runSrc -match 'requested = \$true'))

# ---- DEV-087: the proof of "no re-arm" (pure) ----------------------------------------------------------------------------------------------------------------------------------------------------------------------
$estOk = @{ estateId = 'e1'; tornDownUtc = ''; provision = @{ hash = 'HASHAAAA11112222'; utc = '2026-11-24T01:00:00.000Z' }; rearmCheck = @{ hash = 'HASHAAAA11112222'; recordedUtc = '2026-11-24T02:00:00.000Z'; source = 'second-provision'; invocationId = 'inv1'; runId = 'run1'; derived = $false } }
$gs02Pass = @{ estateId = 'e1'; capturedUtc = '2026-11-24T11:31:35.000Z'; invocationId = 'd4eaefb4'; runId = 'c8a7cb5c'; subChecks = @(@{ name = 'provision does not re-arm a stopped agent: tf-ks-extraction is still stopped after a second azd provision (ADR-002)'; status = 'pass'; evidence = $null }, @{ name = 'agent C'; status = 'fail' }) }
$estNoRec = @{ estateId = 'e1'; tornDownUtc = ''; provision = @{ hash = 'HASHAAAA11112222'; utc = '2026-11-24T01:00:00.000Z' }; rearmCheck = $null }
$gs02Other = $gs02Pass.Clone(); $gs02Other.estateId = 'another-estate'
$gs02Reused = $gs02Pass.Clone(); $gs02Reused.subChecks = @(@{ name = 'provision does not re-arm a stopped agent: x'; status = 'pass'; evidence = @{ reused = $true } })
$rr1 = Get-SkelRearmCheckReuse -Estate $estOk -InfraHash 'HASHAAAA11112222'; $rr2 = Get-SkelRearmCheckReuse -Estate $estOk -InfraHash 'HASHBBBB33334444'
$rr3 = Get-SkelRearmCheckReuse -Estate $estNoRec -InfraHash 'HASHAAAA11112222' -Gs02 $gs02Pass; $rr4 = Get-SkelRearmCheckReuse -Estate $estNoRec -InfraHash 'HASHAAAA11112222' -Gs02 $null
$rr5 = Get-SkelRearmCheckReuse -Estate $estNoRec -InfraHash 'HASHAAAA11112222' -Gs02 $gs02Other
$rr6 = Get-SkelRearmCheckReuse -Estate $estNoRec -InfraHash 'HASHAAAA11112222' -Gs02 $gs02Reused
$rr7 = Get-SkelRearmCheckReuse -Estate @{ estateId = 'e1'; tornDownUtc = '2026-11-24T20:00:00Z'; rearmCheck = $estOk.rearmCheck } -InfraHash 'HASHAAAA11112222'
$estLater = @{ estateId = 'e1'; tornDownUtc = ''; provision = @{ hash = 'HASHBBBB33334444'; utc = '2026-11-24T12:30:00.000Z' }; rearmCheck = $null }
$rr8 = Get-SkelRearmCheckReuse -Estate $estLater -InfraHash 'HASHBBBB33334444' -Gs02 $gs02Pass
Assert 'DEV-087: the proof is reused only when the estate records a passing "no re-arm" check whose infra and hooks hash equals the current one (reuse, with the run id and invocation); a changed hash does not reuse it' ($rr1.reuse -and ($rr1.rearm.runId -eq 'run1') -and ($rr1.rearm.invocationId -eq 'inv1') -and ($rr1.reason -match 'unchanged since the second provision') -and (-not $rr2.reuse) -and ($rr2.reason -match 'changed') -and ($rr2.reason -match 'HASHAAAA') -and ($rr2.reason -match 'HASHBBBB'))
Assert 'DEV-087: an estate record that predates the field is read from the GS-02 record of THIS estate (invocation d4eaefb4 passed it): derived from the last provision hash, marked derived; no record, another estate, an already reused sub-check, a torn-down estate, or a provision recorded AFTER that result do not' ($rr3.reuse -and $rr3.rearm.derived -and ($rr3.rearm.invocationId -eq 'd4eaefb4') -and ($rr3.rearm.runId -eq 'c8a7cb5c') -and (-not $rr4.reuse) -and (-not $rr5.reuse) -and (-not $rr6.reuse) -and (-not $rr7.reuse) -and (-not $rr8.reuse) -and (-not (Get-SkelRearmCheckReuse -Estate $null -InfraHash 'x').reuse) -and (-not (Get-SkelRearmCheckReuse -Estate $estOk -InfraHash '').reuse))
$null = Write-SkelEstate -Record @{ schemaVersion = 1; estateId = 'e-adopt'; environment = 'tskel'; provision = @{ hash = 'OLDHASH0123456789'; utc = '2026-11-24T01:00:00.000Z'; kind = 'fresh' }; services = @{}; clientJob = @{ initializedUtc = 'x'; provisionHash = 'OLDHASH0123456789' }; warm = $null; rearmCheck = @{ hash = 'OLDHASH0123456789'; source = 'second-provision' }; tornDownUtc = '' }
$ad = Add-SkelEstateAdoptedHash -NewHash 'NEWHASH9876543210' -ApprovalRef 'user-approval-earlier-revision'
$adSame = Add-SkelEstateAdoptedHash -NewHash 'NEWHASH9876543210'; $est9 = Read-SkelEstate
$planAdopt = Get-SkelReusePlan -Assessment @{ state = 'match'; reusable = $true; reason = 'r' } -Record $est9 -InfraHash 'NEWHASH9876543210' -ServiceHashes @{ 'workflow' = 'W'; 'docs-service' = 'D'; 'mcp-adapters' = 'M' } -CheckStatus @{} -Hp1Usable $true -RequestedChecks @('GS-02')
Assert '-AdoptInfraHash: the new hash becomes the hash of the last provision WITHOUT provisioning, the old and the new hash, the time and the approval reference are kept in provisionAdopted, the client job and the "no re-arm" proof move to the new hash, a repeat adopts nothing, and the next plan has no provision' ($ad -and ($est9.provision.hash -eq 'NEWHASH9876543210') -and ($est9.provisionAdopted.Count -eq 1) -and ($est9.provisionAdopted[0].fromHash -eq 'OLDHASH0123456789') -and ($est9.provisionAdopted[0].toHash -eq 'NEWHASH9876543210') -and ($est9.provisionAdopted[0].approvalRef -eq 'user-approval-earlier-revision') -and ($est9.clientJob.provisionHash -eq 'NEWHASH9876543210') -and ($est9.rearmCheck.hash -eq 'NEWHASH9876543210') -and ($est9.rearmCheck.adoptedFrom -eq 'OLDHASH0123456789') -and ($null -eq $adSame) -and (-not $planAdopt.provision.run))
Remove-Item (Get-SkelEstatePath) -Force -ErrorAction SilentlyContinue
Assert '-AdoptInfraHash: Run-Skeleton.ps1 offers it only with -ReuseEstate, behind the gate, and hints at it when a provision is planned because of a changed hash; the full-mode gate text does not change' (($runSrc -match "-AdoptInfraHash belongs to -ReuseEstate") -and ($runSrc -match "Adopt the current infra and hooks content hash as the hash of the last provision \(NO provision runs\)") -and ($runSrc -match 'hint      : if this change does not alter what a provision does'))
Assert 'DEV-087: Pr04 reads the decision in reuse mode only and passes it to the check (and the wait for the independent lane in a parallel run); a full run never reuses' (($runSrc -match 'if \(\$ReuseEstate\) \{\s*\$rearmReuse = Get-SkelRearmCheckReuse') -and ($runSrc -match '-RearmReuse \$rearmReuse -BeforeProvision \$beforeProvision') -and ($cks -match 'Set-SkelEstateRearmCheck -Hash \$hashAtProvision'))

# ---- DEV-089 (O-1): the exit code carries the verdict ---------------------------------------------------------------------------------------------------------------------------------------------------------------
$mkSum = { param($statuses) @{ verdict = $(if (@($statuses.Values | Where-Object { $_ -ne 'pass' }).Count -eq 0) { 'PASS' } else { 'FAIL' }); passed = @($statuses.Values | Where-Object { $_ -eq 'pass' }).Count; total = 11; checks = @($script:GsIds | ForEach-Object { @{ id = $_; status = $statuses[$_] } }) } }
$allPass = [ordered]@{}; foreach ($i in $script:GsIds) { $allPass[$i] = 'pass' }
$only07 = [ordered]@{}; foreach ($i in $script:GsIds) { $only07[$i] = $(if ($i -eq 'GS-07') { 'not-run' } else { 'pass' }) }
$gs02f = [ordered]@{}; foreach ($i in $script:GsIds) { $gs02f[$i] = $(if ($i -eq 'GS-02') { 'fail' } elseif ($i -eq 'GS-07') { 'not-run' } else { 'pass' }) }
$e1 = Get-SkelRunExitCode -Summary (& $mkSum $allPass) -ReuseWithoutTeardown $true; $e2 = Get-SkelRunExitCode -Summary (& $mkSum $only07) -ReuseWithoutTeardown $true; $e3 = Get-SkelRunExitCode -Summary (& $mkSum $only07) -ReuseWithoutTeardown $false
$e4 = Get-SkelRunExitCode -Summary (& $mkSum $gs02f) -ReuseWithoutTeardown $true; $e5 = Get-SkelRunExitCode -Summary (& $mkSum $allPass) -ReuseWithoutTeardown $false
Assert 'DEV-089: exit 0 on PASS, and in a reuse run WITHOUT teardown when only GS-07 is pending (it runs in the final run); exit 2 when GS-07 is missing in a teardown or full run, and whenever any other check is not pass (GS-02 fail, GS-07 not-run)' (($e1.code -eq 0) -and ($e2.code -eq 0) -and ($e2.reason -match 'GS-07, which is pending by design') -and ($e3.code -eq 2) -and ($e3.reason -match 'GS-07 not-run') -and ($e4.code -eq 2) -and ($e4.reason -match 'GS-02 fail') -and ($e4.reason -match 'GS-07 not-run') -and ($e5.code -eq 0))
Assert 'DEV-089: the runner exits with that code after the Summary phase (1 stays "STOPPED on an error", 2 is "the Gate GS verdict is FAIL"), and documents it in .NOTES' (($runSrc -match 'exit \$exitInfo.code') -and ($runSrc -match 'EXIT CODE \(observation O-1') -and ($runSrc -match 'GateSummary = Write-GateSummary'))

# ---- DEV-086: parallel lanes (planning, command lines, state files, waits, log splitting) -------------------------------------------------------------------------------------------------------------------------
$seqPlan = @('WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Summary')
$lp1 = Get-SkelLanePlan -Phases $seqPlan -AssumeApproved $true
$lpFull = Get-SkelLanePlan -Phases @('Preflight', 'Env', 'WhatIf', 'Provision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Teardown', 'Summary') -AssumeApproved $true
Assert 'DEV-086: the plan splits the resolved phases into the sequential prefix, the chain lane (Hp1, Function, Pr04, Cold), the independent lane (Closed, Policy, Security, Private) and the sequential suffix; HP-1 is a dependency of the independent lane' ($lp1.parallel -and ((@($lp1.prefix) -join ',') -eq 'WhatIf2,Deploy') -and ((@($lp1.chain) -join ',') -eq 'Hp1,Function,Pr04,Cold') -and ((@($lp1.independent) -join ',') -eq 'Closed,Policy,Security,Private') -and ((@($lp1.suffix) -join ',') -eq 'Summary') -and $lp1.waitHp1 -and $lpFull.parallel -and ((@($lpFull.prefix) -join ',') -eq 'Preflight,Env,WhatIf,Provision,WhatIf2,Deploy') -and ((@($lpFull.suffix) -join ',') -eq 'Teardown,Summary'))
$lpSeq = Get-SkelLanePlan -Phases $seqPlan -Sequential -AssumeApproved $true; $lpNoAp = Get-SkelLanePlan -Phases $seqPlan -AssumeApproved $false
$lpOne = Get-SkelLanePlan -Phases @('Security', 'Summary') -AssumeApproved $true; $lpOne2 = Get-SkelLanePlan -Phases @('Hp1', 'Pr04', 'Summary') -AssumeApproved $true
$lpGap = Get-SkelLanePlan -Phases @('Hp1', 'Deploy', 'Security', 'Summary') -AssumeApproved $true; $lpNoHp1 = Get-SkelLanePlan -Phases @('Function', 'Security', 'Summary') -AssumeApproved $true
Assert 'DEV-086: no parallel run with -Sequential, without -AssumeApproved (a lane has no keyboard for the gates), when one lane has nothing to do, or when the lane phases are not one block; each says why' ((-not $lpSeq.parallel) -and ($lpSeq.reason -eq '-Sequential') -and (-not $lpNoAp.parallel) -and ($lpNoAp.reason -match 'AssumeApproved') -and (-not $lpOne.parallel) -and (-not $lpOne2.parallel) -and ($lpOne.reason -match 'only one lane') -and (-not $lpGap.parallel) -and ($lpGap.reason -match 'one block') -and $lpNoHp1.parallel -and (-not $lpNoHp1.waitHp1))
Assert 'DEV-086: the console block says what runs in parallel (and the dependencies), or why it is sequential' ((((Format-SkelLanePlan -Plan $lp1) -join "`n") -match 'PARALLEL') -and (((Format-SkelLanePlan -Plan $lp1) -join "`n") -match 'chain       : Hp1 > Function > Pr04 > Cold') -and (((Format-SkelLanePlan -Plan $lp1) -join "`n") -match 'Private starts after HP-1') -and (((Format-SkelLanePlan -Plan $lpSeq) -join "`n") -match 'sequential \(-Sequential\)'))
$la = Get-SkelLaneArguments -ScriptPath 'C:\path with space\Run-Skeleton.ps1' -Lane 'independent' -Phases @('Closed', 'Policy') -EnvironmentName 'skel' -InvocationId 'abcd1234' -AuthMode 'Spn' -NotifyEmail 'a@b.co' -ApprovalRef 'user-approval-earlier-revision' -ReuseEstate -ColdThresholdSeconds 90 -SkipProvisionAgain -WaitHp1
$laTxt = ($la | ForEach-Object { ConvertTo-SkelProcessArgument -Value $_ }) -join ' '
Assert 'DEV-086: a lane child is the same script with the phases of its lane, the parent invocation id and approval, no keyboard; the arguments are quoted when they hold a space; -LaneWaitHp1 only when asked' (($laTxt -match '-File "C:\\path with space\\Run-Skeleton.ps1"') -and ($laTxt -match '-Lane independent -LanePhases Closed,Policy -InvocationId abcd1234') -and ($laTxt -match '-EnvironmentName skel') -and ($laTxt -match '-AuthMode Spn') -and ($laTxt -match '-AssumeApproved -ApprovalRef user-approval-earlier-revision') -and ($laTxt -match '-ReuseEstate') -and ($laTxt -match '-SkipProvisionAgain') -and ($laTxt -match '-LaneWaitHp1') -and ($laTxt -match '-NonInteractive') -and (((Get-SkelLaneArguments -ScriptPath 'x.ps1' -Lane 'chain' -Phases @('Hp1') -EnvironmentName 'skel' -InvocationId 'i') -contains '-LaneWaitHp1') -eq $false) -and ((ConvertTo-SkelProcessArgument -Value '') -eq '""') -and ((ConvertTo-SkelProcessArgument -Value 'a"b') -eq '"a\"b"'))
# lane state files and the waits (a virtual clock: the second poll marks the phase done)
$savedLn = @{}; foreach ($fn in 'Get-SkelNow', 'Start-SkelPoll') { $savedLn[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$script:vNow = [DateTimeOffset]::Parse('2026-11-24T12:00:00Z'); $script:pollN = 0; $script:onPoll = $null
function Get-SkelNow { return $script:vNow }
function Start-SkelPoll { param($Seconds) $script:pollN++; $script:vNow = $script:vNow.AddSeconds($Seconds); if ($script:onPoll) { & $script:onPoll $script:pollN } }
try {
    $null = Initialize-SkelLaneState -Lane 'chain' -Phases @('Hp1', 'Function')
    $s0 = Read-SkelLaneState -Lane 'chain'
    Assert 'DEV-086: a lane state file lists its phases as pending, is written atomically (no .tmp left behind) and is read back' (($s0.status -eq 'running') -and (@($s0.phases).Count -eq 2) -and ($s0.phases[0].status -eq 'pending') -and (@(Get-ChildItem (Get-SkelLanesDir) -Filter '*.tmp').Count -eq 0))
    Set-SkelLanePhase -Lane 'chain' -Phase 'Hp1' -Status running; $s1 = Read-SkelLaneState -Lane 'chain'
    Assert 'DEV-086: Get-SkelLaneWaitState: waiting while the phase runs, absent without a file, done when it is done, failed when it failed or when the lane ended without it' (((Get-SkelLaneWaitState -State $s1 -Phase 'Hp1') -eq 'waiting') -and ((Get-SkelLaneWaitState -State $null -Phase 'Hp1') -eq 'absent') -and ((Get-SkelLaneWaitState -State $s1) -eq 'waiting') -and ((Get-SkelLaneWaitState -State @{ status = 'done'; phases = @(@{ name = 'Hp1'; status = 'done' }) } -Phase 'Hp1') -eq 'done') -and ((Get-SkelLaneWaitState -State @{ status = 'running'; phases = @(@{ name = 'Hp1'; status = 'failed' }) } -Phase 'Hp1') -eq 'failed') -and ((Get-SkelLaneWaitState -State @{ status = 'failed'; phases = @(@{ name = 'Hp1'; status = 'running' }) } -Phase 'Hp1') -eq 'failed') -and ((Get-SkelLaneWaitState -State @{ status = 'done'; phases = @() } -Phase 'Hp1') -eq 'failed') -and ((Get-SkelLaneWaitState -State @{ status = 'done'; phases = @() }) -eq 'done'))
    $script:onPoll = { param($n) if ($n -eq 2) { Set-SkelLanePhase -Lane 'chain' -Phase 'Hp1' -Status done } }
    $wd = Wait-SkelLanePhase -Lane 'chain' -Phase 'Hp1' -TimeoutSeconds 60 -PollSeconds 5 -Why 'test' 6>$null
    Assert 'DEV-086: Wait-SkelLanePhase polls the state file of the other lane until the phase is done (here at the second poll, 10 s)' (($wd -eq 'done') -and ($script:pollN -eq 2) -and (($script:vNow - [DateTimeOffset]::Parse('2026-11-24T12:00:00Z')).TotalSeconds -eq 10))
    Set-SkelLanePhase -Lane 'chain' -Phase 'Function' -Status running; $script:pollN = 0; $script:onPoll = $null
    $wt = Wait-SkelLanePhase -Lane 'chain' -Phase 'Function' -TimeoutSeconds 20 -PollSeconds 5 6>$null 3>$null
    $script:pollN = 0; $script:onPoll = { param($n) if ($n -eq 1) { Set-SkelLanePhase -Lane 'chain' -Phase 'Function' -Status failed -Error 'boom' } }
    $wf = Wait-SkelLanePhase -Lane 'chain' -Phase 'Function' -TimeoutSeconds 60 -PollSeconds 5 6>$null
    $wa = Wait-SkelLanePhase -Lane 'never-started' -TimeoutSeconds 10 -PollSeconds 5 6>$null 3>$null
    $script:pollN = 0; $script:onPoll = { param($n) Complete-SkelLane -Lane 'chain' -Status done }
    $wl = Wait-SkelLanePhase -Lane 'chain' -TimeoutSeconds 60 -PollSeconds 5 6>$null
    Assert 'DEV-086: a wait that never ends gives up after its time limit (timeout; absent when the lane never started), a failed phase ends the wait (failed: the caller goes on and its own check reports what it could not read), and a whole lane can be waited for' (($wt -eq 'timeout') -and ($wf -eq 'failed') -and ($wa -eq 'absent') -and ($wl -eq 'failed' -or $wl -eq 'done'))
    $st2 = Read-SkelLaneState -Lane 'chain'
    Assert 'DEV-086: a failed phase keeps its redacted error and a finished one its seconds' (((@($st2.phases | Where-Object { $_.name -eq 'Function' })[0]).error -eq 'boom') -and ($null -ne (@($st2.phases | Where-Object { $_.name -eq 'Hp1' })[0]).seconds))
}
finally { foreach ($fn in $savedLn.Keys) { Set-Item "Function:\$fn" $savedLn[$fn] }; Remove-Item (Join-Path (Get-SkelLanesDir) '*.json') -Force -ErrorAction SilentlyContinue }
$lanLog = Join-Path $tmp 'lane-x.log'
[System.IO.File]::WriteAllText($lanLog, "preamble line`n######## Phase Hp1 ########`nhp1 line a`nhp1 line b`n`n######## Phase Function ########`nfunction line`n######## Phase Pr04 ########`npr04 line`n")
$splitFiles = @(Split-SkelLaneLog -LogPath $lanLog -Lane 'chain')
Assert 'DEV-086: the lane log is split at its phase banners into out/logs/phase-<Phase>.log (banner included, nothing of another phase), the lane log stays whole' (($splitFiles.Count -eq 3) -and ((Get-Content (Join-Path (Get-SkelDir 'logs') 'phase-Hp1.log') -Raw) -match 'hp1 line a') -and ((Get-Content (Join-Path (Get-SkelDir 'logs') 'phase-Hp1.log') -Raw) -notmatch 'function line') -and ((Get-Content (Join-Path (Get-SkelDir 'logs') 'phase-Pr04.log') -Raw) -match '######## Phase Pr04') -and (Test-Path $lanLog) -and (@(Split-SkelLaneLog -LogPath (Join-Path $tmp 'nope.log') -Lane 'x').Count -eq 0))
$laneRes = @(
    [ordered]@{ lane = 'chain'; exitCode = 0; seconds = 120.5; state = @{ phases = @(@{ name = 'Hp1'; status = 'done'; seconds = 60; error = '' }, @{ name = 'Pr04'; status = 'done'; seconds = 60; error = '' }) } }
    [ordered]@{ lane = 'independent'; exitCode = 1; seconds = 30; state = @{ phases = @(@{ name = 'Closed'; status = 'done'; seconds = 20; error = '' }, @{ name = 'Policy'; status = 'failed'; seconds = 1; error = 'boom' }, @{ name = 'Security'; status = 'pending'; seconds = 0; error = '' }) } })
$laneSum = (Format-SkelLanesSummary -Results $laneRes) -join "`n"; $laneFail = @(Get-SkelLaneFailures -Results $laneRes)
Assert 'DEV-086: the merged summary has one line per lane and per phase (status, seconds, log); a lane that exited non-zero or left a phase unfinished is reported with the reason and its log files' (($laneSum -match 'lane chain\s+exit 0') -and ($laneSum -match 'lane independent\s+exit 1') -and ($laneSum -match 'Policy\s+failed\s+1 s\s+boom') -and ($laneSum -match 'phase-Hp1\.log') -and ($laneFail.Count -eq 1) -and ($laneFail[0] -match 'lane independent \(exit 1\): Policy failed: boom; Security pending') -and ($laneFail[0] -match 'lane-independent\.err\.log') -and (@(Get-SkelLaneFailures -Results @($laneRes[0])).Count -eq 0))
Assert 'DEV-086: the harness writes the results of both lanes without losing a line: the shared files (approvals, history, logs) are appended with sharing and a retry, and the estate record is written by the chain lane only' ((Get-Content (Join-Path $skelRoot 'lib/SkeletonCommon.ps1') -Raw) -match 'FileShare\]::ReadWrite' -and ($all -notmatch 'AppendAllText') -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonLanes.ps1') -Raw) -match 'estate record is written only by the chain lane'))
$apPath = Join-Path (Get-SkelDir) 'approvals-concurrent.jsonl'
$appendJobs = 1..4 | ForEach-Object -ThrottleLimit 4 -Parallel { . (Join-Path $using:skelRoot 'lib/SkeletonCommon.ps1'); Set-SkelOutRoot -Path $using:tmp; $p = $using:apPath; foreach ($k in 1..40) { Add-SkelTextLine -Path $p -Line "{`"w`":$_,`"k`":$k}" } }
Assert 'DEV-086: four processes-worth of writers appending 40 lines each to one file lose none and tear none' ((@(Get-Content $apPath).Count -eq 160) -and (@(Get-Content $apPath | Where-Object { $_ -notmatch '^\{"w":\d,"k":\d+\}$' }).Count -eq 0))
Assert 'DEV-086: Run-Skeleton.ps1 has -Sequential (opt-out), the internal lane parameters, the Lanes pseudo-phase, the wait for HP-1 in Security and Private, the wait for the independent lane before the second provision, and creates the client job once before the lanes start' (($runSrc -match '\[switch\]\$Sequential') -and ($runSrc -match "\[string\]\`$Lane = ''") -and ($runSrc -match "'Lanes' \{") -and ($runSrc -match "Wait-SkelLanePhase -Lane 'chain' -Phase 'Hp1'") -and ($runSrc -match "Wait-SkelLanePhase -Lane 'independent'") -and ($runSrc -match "-in 'Hp1', 'Security', 'Pr04', 'Cold' \}\) \{ Initialize-ClientOnce \}") -and ($runSrc -match "Get-SkelLanePlan -Phases \`$phaseList -Sequential:\`$Sequential"))

# ---- DEV-085: the client job reads its result from the live console stream; Log Analytics is the fallback --------------------------------------------------------------------------------------------------------
$savedCl = @{}; foreach ($fn in 'Invoke-AzRest', 'Get-SkelJobResource', 'Get-SkelClientConfig', 'Get-OpsRunnerLogLines', 'Invoke-JobLogStreamRequest') { $savedCl[$fn] = (Get-Item "Function:\$fn").ScriptBlock }
$env:LOG_ANALYTICS_WORKSPACE_ID = '11111111-2222-3333-4444-555555555555'; $liveWas = $env:OPS_RUNNER_LIVE_LOGS; Remove-Item Env:\OPS_RUNNER_LIVE_LOGS -ErrorAction SilentlyContinue
$script:clSim = @{ statusAfter = 1; polls = 0; streamMode = 'ok'; laCalls = 0; calls = [System.Collections.Generic.List[string]]::new(); streamLines = @() }
function Get-SkelJobResource { param($ResourceGroup, $JobName) return @{ Id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/$ResourceGroup/providers/Microsoft.App/jobs/$JobName"; Body = [pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ containers = @([pscustomobject]@{ name = 'skel-client'; image = 'crx.azurecr.io/ops@sha256:aaa'; resources = [pscustomobject]@{ cpu = 1.0; memory = '2Gi' }; env = @([pscustomobject]@{ name = 'AZURE_CLIENT_ID'; value = '00112233-4455-6677-8899-aabbccddeeff' }) }) } } } } }
function Get-SkelClientConfig { param($Environment) return [ordered]@{ docsUrl = 'https://docs.example' } }
function Get-OpsRunnerLogLines { param($WorkspaceId, $RunId, $ResourceGroup) $script:clSim.laCalls++; $script:LogReadLast = @{ ok = $true; source = 'data-api'; refused = $false; status = 200; code = ''; message = ''; utc = '' }; return @("{`"ops`":`"step`",`"runId`":`"$RunId`",`"label`":`"t5`",`"mode`":`"t5`",`"status`":`"ok`",`"detail`":{}}", "{`"ops`":`"result`",`"runId`":`"$RunId`",`"status`":`"ok`",`"exitCode`":0}") }
function Invoke-JobLogStreamRequest { param($Url, $Token) $script:clSim.calls.Add("STREAM $Url"); if ($script:clSim.streamMode -eq '404') { return @{ Status = 404; Text = '' } }; if ($script:clSim.streamMode -eq 'partial') { return @{ Status = 200; Text = "2026-11-24T12:00:01Z {`"ops`":`"step`",`"runId`":`"r`",`"label`":`"other`",`"mode`":`"other`",`"status`":`"ok`"}`n" } }; return @{ Status = 200; Text = ((@($script:clSim.streamLines) -join "`n") + "`n") } }
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail, [switch]$Raw, [switch]$RetryNotFound, [switch]$SafeToRepeat, [switch]$NoRetry)
    $script:clSim.calls.Add("$Method $(($Url -split '\?')[0])")
    if ($Method -eq 'POST' -and $Url -match '/start\?') { $rid = $Body.containers[0].args[2]; $script:clSim.streamLines = @("2026-11-24T12:00:01Z {`"ops`":`"step`",`"runId`":`"$rid`",`"label`":`"t5`",`"mode`":`"t5`",`"status`":`"ok`",`"detail`":{}}", "2026-11-24T12:00:02Z {`"ops`":`"result`",`"runId`":`"$rid`",`"status`":`"ok`",`"exitCode`":0}"); return [pscustomobject]@{ name = 'job-skel-client-tskel-ex1' } }
    # DEV-091: ARM answers 415 to a bodyless POST: the mock does too (the token POST must carry a JSON object body)
    if ($Method -eq 'POST' -and $Url -match '/getAuthToken\?') { if ($null -eq $Body) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 415; Error = 'UnsupportedMediaType' } }; return [pscustomobject]@{ properties = [pscustomobject]@{ token = 'stream-token-not-a-secret' } } }
    if ($Method -eq 'GET' -and $Url -match '/replicas\?') { return [pscustomobject]@{ value = @([pscustomobject]@{ name = 'job-skel-client-tskel-ex1-abc' }) } }
    if ($Method -eq 'GET' -and $Url -match '/executions/[^/?]+\?') { $script:clSim.polls++; $st = $(if ($script:clSim.polls -ge 2) { 'Succeeded' } else { 'Running' }); return [pscustomobject]@{ properties = [pscustomobject]@{ status = $st; startTime = '2026-11-24T12:00:00Z' } } }
    if ($Method -eq 'GET' -and $Url -match '/jobs/[^/?]+\?') { return [pscustomobject]@{ properties = [pscustomobject]@{ eventStreamEndpoint = 'https://eastus.azurecontainerapps.dev/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/containerApps/x' } } }
    throw "unexpected $Method $Url" }
try {
    $cl1 = Invoke-SkelClient -Environment 'tskel' -Ops @(@{ op = 't5'; label = 't5'; params = @{} }) -PollSeconds 0 -LivePollSeconds 0 -LogPollSeconds 0 -LogWaitSeconds 1 -TimeoutSeconds 30 6>$null
    Assert 'DEV-085: the client run is read from the LIVE console stream of the execution (stream token, replica, logstream URL with the execution, replica and container skel-client): no Log Analytics read, no 4 to 8 minute wait, the steps and the result parsed, no warning' (($cl1.LogSource -eq 'live-stream') -and ($script:clSim.laCalls -eq 0) -and ($cl1.Steps.ContainsKey('t5')) -and ($cl1.Steps['t5'].status -eq 'ok') -and ($null -ne $cl1.Result) -and ($cl1.Warnings.Count -eq 0) -and ($cl1.LogRead.source -eq 'live-stream') -and (@($script:clSim.calls | Where-Object { $_ -like 'STREAM https://eastus.azurecontainerapps.dev/subscriptions/*/jobs/job-skel-client-tskel/executions/job-skel-client-tskel-ex1/replicas/job-skel-client-tskel-ex1-abc/containers/skel-client/logstream?follow=false*' }).Count -ge 1) -and (@($script:clSim.calls | Where-Object { $_ -like 'POST *getAuthToken' }).Count -eq 1) -and ($cl1.Run.Status -eq 'Succeeded'))
    $script:clSim.polls = 0; $script:clSim.laCalls = 0; $script:clSim.streamMode = '404'; $script:clSim.calls.Clear()
    $cl2 = Invoke-SkelClient -Environment 'tskel' -Ops @(@{ op = 't5'; label = 't5'; params = @{} }) -PollSeconds 0 -LivePollSeconds 0 -LogPollSeconds 0 -LogWaitSeconds 1 -TimeoutSeconds 30 6>$null
    Assert 'DEV-085: when the stream is unavailable (HTTP 404) the run FALLS BACK to Log Analytics, with a note (not a warning: a warning would turn into a blocked sub-check), and the result is the same' (($cl2.LogSource -eq 'log-analytics') -and ($script:clSim.laCalls -ge 1) -and ($cl2.Steps['t5'].status -eq 'ok') -and ($cl2.Warnings.Count -eq 0) -and (@($cl2.Notes).Count -eq 1) -and ($cl2.Notes[0] -match 'live log stream') -and ($cl2.Notes[0] -match 'Log Analytics is read instead'))
    $script:clSim.polls = 0; $script:clSim.laCalls = 0; $script:clSim.streamMode = 'partial'
    $cl3 = Invoke-SkelClient -Environment 'tskel' -Ops @(@{ op = 't5'; label = 't5'; params = @{} }) -PollSeconds 0 -LivePollSeconds 0 -LogPollSeconds 0 -LogWaitSeconds 1 -TimeoutSeconds 30 6>$null
    Assert 'DEV-085: a stream that does not yet show the complete result (no result line) is not trusted: Log Analytics is read' (($cl3.LogSource -eq 'log-analytics') -and ($script:clSim.laCalls -ge 1) -and ($cl3.Steps['t5'].status -eq 'ok'))
    $script:clSim.polls = 0; $script:clSim.laCalls = 0; $script:clSim.streamMode = 'ok'; $script:clSim.calls.Clear(); $env:OPS_RUNNER_LIVE_LOGS = 'false'
    $cl4 = Invoke-SkelClient -Environment 'tskel' -Ops @(@{ op = 't5'; label = 't5'; params = @{} }) -PollSeconds 0 -LivePollSeconds 0 -LogPollSeconds 0 -LogWaitSeconds 1 -TimeoutSeconds 30 6>$null
    Assert 'DEV-085: OPS_RUNNER_LIVE_LOGS=false switches the stream off: no token, no replica, no stream call; Log Analytics as before' (($cl4.LogSource -eq 'log-analytics') -and (@($script:clSim.calls | Where-Object { $_ -like 'STREAM *' -or $_ -like '*getAuthToken' -or $_ -like '*replicas' }).Count -eq 0) -and (@($cl4.Notes).Count -eq 0))
}
finally { foreach ($fn in $savedCl.Keys) { Set-Item "Function:\$fn" $savedCl[$fn] }; Remove-Item Env:\LOG_ANALYTICS_WORKSPACE_ID -ErrorAction SilentlyContinue; if ($liveWas) { $env:OPS_RUNNER_LIVE_LOGS = $liveWas } else { Remove-Item Env:\OPS_RUNNER_LIVE_LOGS -ErrorAction SilentlyContinue } }
Assert 'DEV-085: the checks that need LOGGING itself or data that exists only in Log Analytics keep reading it (APIM gateway logs, the Log Analytics read states); only the Container Apps job runs (ops-runner, skeleton client) use the stream' (($cks -match 'Wait-ApimGatewayRows') -and ((Get-Content (Join-Path $skelRoot 'lib/SkeletonClient.ps1') -Raw) -match "New-JobLiveLogReader -JobId \`$job.Id -ExecutionName \`$execName -Container 'skel-client'") -and ((Get-Content (Join-Path $demoRoot 'scripts/hooks/lib/Invoke-OpsRunner.ps1') -Raw) -match 'New-JobLiveLogReader -JobId \$jobId -ExecutionName \$execName'))
$smokeDir = Join-Path $tmp 'smoke'; New-Item -ItemType Directory -Force -Path $smokeDir | Out-Null
$smokeMocks = Join-Path $skelRoot 'tests/SmokeMocks.ps1'
$smokeStub = Join-Path $smokeDir 'Deploy-Agents.stub.ps1'
[System.IO.File]::WriteAllText($smokeStub, 'param($EnvironmentName, $Agents, [switch]$VerifyOnly) Write-Host "SMOKE-AGENTS $EnvironmentName $Agents $VerifyOnly"' + "`n")
$smokeTpl = Get-Content (Join-Path $skelRoot 'Run-Skeleton.ps1') -Raw
$smokeAfterLibs = ". (Join-Path `$PSScriptRoot 'lib/SkeletonReuse.ps1')"
$smokeAgentsExpr = "(Join-Path `$PSScriptRoot '../agents/Deploy-Agents.ps1')"
Assert 'phase-body smoke: the injection point (after the last library) and the one external script of a phase body (Deploy-Agents.ps1) are where the test expects them' (($smokeTpl.Contains($smokeAfterLibs)) -and ($smokeTpl.Contains($smokeAgentsExpr)) -and (Test-Path $smokeMocks))
$smokeTpl = $smokeTpl.Replace($smokeAgentsExpr, "'$smokeStub'").Replace($smokeAfterLibs, "$smokeAfterLibs`n. '$smokeMocks' '{{SCENARIO}}'").Replace('$PSScriptRoot', "'$skelRoot'")

$smokeSvcSame = @{ 'workflow' = 'W1'; 'docs-service' = 'D1'; 'mcp-adapters' = 'M1' }
function New-SmokeEstateRecord {
    param([string]$ProvisionHash = 'H1', [bool]$Provisioned = $true, $ClientJobHash = 'H1', $RearmCheck = $null)
    return @{ schemaVersion = 1; estateId = 'skel-261124010000'; environment = 'skel'; createdUtc = '2026-11-24T01:00:00.000Z'; salt = 'smokesalt'; resourceGroup = 'rg-cs22demo-skel-sdc'
        provision = $(if ($Provisioned) { @{ hash = $ProvisionHash; utc = '2026-11-24T01:00:00.000Z'; kind = 'fresh'; invocationId = 'seed0001' } } else { $null })
        services = $(if ($Provisioned) { @{ 'workflow' = @{ hash = 'W1'; deployedUtc = '2026-11-24T01:10:00.000Z' }; 'docs-service' = @{ hash = 'D1'; deployedUtc = '2026-11-24T01:10:00.000Z' }; 'mcp-adapters' = @{ hash = 'M1'; deployedUtc = '2026-11-24T01:10:00.000Z' } } } else { @{} })
        clientJob = $(if ($ClientJobHash) { @{ initializedUtc = '2026-11-24T01:20:00.000Z'; provisionHash = $ClientJobHash } } else { $null }); warm = $null; rearmCheck = $RearmCheck; tornDownUtc = ''; previousEstateId = '' }
}
$smokeScenarios = [System.Collections.Generic.List[hashtable]]::new()
function Add-SmokeScenario {
    <# Name; Args = Run-Skeleton.ps1 arguments; Estate = $null (none) or a record; RgExists; JobExists; InfraHash; Svc = service hashes of the SOURCE tree; Salt = FOUNDRY_NAME_SALT of the azd environment; SeedPass = $true seeds a `pass` for the
       eleven checks on the estate; Run = the run record exists; Evidence = whatif / validate / policy evidence for a lone Provision; Match / NoMatch = regexes on the output; ExitCode; Estate checks after the run (After: output, estate, out folder).
       Delays = seconds a mocked check takes by phase name (parallel scenarios: the other lane has to wait for it); FailPhase = the phase whose mocked check throws; DemoWarm = DEMO_WARM of the azd environment; Gs02Rearm = seeds a GS-02 record whose
       "does not re-arm" sub-check passed (the estate record has no rearmCheck then). #>
    param([string]$Name, [string[]]$RunArgs, $Estate = $null, [bool]$RgExists = $false, [bool]$JobExists = $false, [string]$InfraHash = 'H1', $Svc = $null, [string]$Salt = 'smokesalt', [bool]$SeedPass = $false, [bool]$Run = $true,
        [bool]$Evidence = $false, [string[]]$Match = @(), [string[]]$NoMatch = @(), [int]$ExitCode = 0, [scriptblock]$After = $null, [hashtable]$Delays = @{}, [string]$FailPhase = '', [string]$DemoWarm = 'true', [bool]$Gs02Rearm = $false)
    $smokeScenarios.Add(@{ Name = $Name; Args = $RunArgs; Estate = $Estate; RgExists = $RgExists; JobExists = $JobExists; InfraHash = $InfraHash; Svc = $(if ($Svc) { $Svc } else { $smokeSvcSame }); Salt = $Salt; SeedPass = $SeedPass; Run = $Run; Evidence = $Evidence
            Match = $Match; NoMatch = $NoMatch; ExitCode = $ExitCode; After = $After; Delays = $Delays; FailPhase = $FailPhase; DemoWarm = $DemoWarm; Gs02Rearm = $Gs02Rearm })
}
$ap = @('-AssumeApproved', '-ApprovalRef', 'smoke-approval')
$est = New-SmokeEstateRecord
# ---- full mode: every phase alone, then the whole sequence (and the certificate service principal mode) ----------------------------------------------------------------------------------------------------------------
foreach ($p in 'Preflight', 'Env', 'WhatIf', 'Provision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Summary', 'Cleanup') {
    # O-1: the Summary phase of a run without results writes the verdict FAIL, so the exit code is 2 (a single phase that does not reach Summary exits 0)
    Add-SmokeScenario -Name "full-$p" -RunArgs (@('-Phase', $p) + $ap) -Evidence $true -ExitCode $(if ($p -eq 'Summary') { 2 } else { 0 }) -Match $(if ($p -eq 'Summary') { @('EXIT CODE 2: Gate GS FAIL \(0 of 11\)') } else { @() })
}
Add-SmokeScenario -Name 'full-Teardown' -RunArgs (@('-Phase', 'Teardown') + $ap) -RgExists $true -Evidence $true -Match @('SMOKE-CALL Invoke-SkelTeardown')
Add-SmokeScenario -Name 'full-Deploy-gate-text' -RunArgs (@('-Phase', 'Deploy') + $ap) -Match @('azd deploy of workflow, docs-service and mcp-adapters', 'every service of the slice', 'SMOKE-NATIVE azd deploy workflow', 'SMOKE-NATIVE azd deploy docs-service', 'SMOKE-NATIVE azd deploy mcp-adapters', 'SMOKE-AGENTS skel extraction')
Add-SmokeScenario -Name 'full-All' -RunArgs (@('-Phase', 'All') + $ap) -Match @('######## Phase Preflight', '######## Phase Teardown', '######## Phase Summary', 'SMOKE-NATIVE azd deploy mcp-adapters')
Add-SmokeScenario -Name 'full-All-spn' -RunArgs (@('-AuthMode', 'Spn', '-Phase', 'All') + $ap) -Match @('SMOKE-CALL Connect-DemoSpn')
# ---- fresh reuse mode: no estate yet (the case of an earlier run): the whole sequence keeping the estate, with the final teardown, a partial estate, and lone phases with -ReuseEstate -------------------------------------------------
Add-SmokeScenario -Name 'reuse-fresh-All' -RunArgs (@('-ReuseEstate') + $ap) -Match @('mode fresh', 'workflow \(fresh estate\); docs-service \(fresh estate\); mcp-adapters \(fresh estate\)', 'azd deploy of workflow, docs-service and mcp-adapters', 'The estate is KEPT') -NoMatch @('\(\)', '######## Phase Teardown')
Add-SmokeScenario -Name 'reuse-fresh-All-teardown' -RunArgs (@('-ReuseEstate', '-Teardown') + $ap) -Match @('######## Phase Teardown', 'mode fresh')
Add-SmokeScenario -Name 'reuse-fresh-partial' -RunArgs (@('-ReuseEstate') + $ap) -Estate (New-SmokeEstateRecord -Provisioned $false -ClientJobHash '') -RgExists $true -Match @('mode fresh')
foreach ($p in 'Deploy', 'Hp1', 'Function', 'Cold', 'Reprovision', 'Summary', 'Teardown') {
    Add-SmokeScenario -Name "reuse-lone-$p" -RunArgs (@('-ReuseEstate', '-Phase', $p) + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Evidence $true
}
Add-SmokeScenario -Name 'reuse-lone-Deploy-no-estate' -RunArgs (@('-ReuseEstate', '-Phase', 'Deploy') + $ap) -Match @('azd deploy of workflow, docs-service and mcp-adapters')
# ---- targeted reuse (-Checks): provision skipped, deploy none, only the phases of the requested checks -------------------------------------------------------------------------------------------------------------------
$ck = @('-ReuseEstate', '-Checks')
Add-SmokeScenario -Name 'reuse-checks-GS02-GS04' -RunArgs ($ck + @('GS-02,GS-04') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('mode incremental', 'provision : skip', 'skip: no service source changed', '######## Phase Hp1', '######## Phase Pr04') -NoMatch @('######## Phase Deploy', '######## Phase Reprovision', '######## Phase Cold', 'SMOKE-NATIVE azd deploy')
Add-SmokeScenario -Name 'reuse-checks-GS05' -RunArgs ($ck + @('GS-05') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('######## Phase Cold', 'SMOKE-COLD threshold=90') -NoMatch @('######## Phase Deploy')
Add-SmokeScenario -Name 'reuse-checks-GS06-GS10' -RunArgs ($ck + @('GS-06,GS-10') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('Security\s+done', 'PARALLEL')
Add-SmokeScenario -Name 'reuse-checks-GS01' -RunArgs ($ck + @('GS-01') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('######## Phase WhatIf2') -NoMatch @('######## Phase Deploy')
Add-SmokeScenario -Name 'reuse-checks-GS03-adds-GS04' -RunArgs ($ck + @('GS-03') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('######## Phase Hp1', '######## Phase Function')
Add-SmokeScenario -Name 'reuse-checks-GS08-GS09-GS11' -RunArgs ($ck + @('GS-08,GS-09,GS-11') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('Private\s+done', 'Closed\s+done', 'Policy\s+done', 'Hp1\s+done')
Add-SmokeScenario -Name 'reuse-checks-client-job-missing' -RunArgs ($ck + @('GS-04') + $ap) -Estate $est -RgExists $true -JobExists $false -SeedPass $true -Match @('Create the skeleton client job')
Add-SmokeScenario -Name 'reuse-checks-client-job-stale' -RunArgs ($ck + @('GS-04') + $ap) -Estate (New-SmokeEstateRecord -ClientJobHash 'OLD') -RgExists $true -JobExists $true -SeedPass $true -Match @('Create the skeleton client job')
Add-SmokeScenario -Name 'reuse-checks-client-job-current' -RunArgs ($ck + @('GS-04') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('not re-created \(reuse mode\)') -NoMatch @('Create the skeleton client job')
# ---- incremental reuse: provision skipped / deploy subset / deploy none / provision run / nothing to do / final run ---------------------------------------------------------------------------------------------------------
Add-SmokeScenario -Name 'reuse-inc-default-no-results-deploy-none' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -Match @('provision : skip', 'skip: no service source changed', '######## Phase WhatIf2', 'Cold\s+done', 'EXIT CODE 0: .*GS-07') -NoMatch @('######## Phase Deploy', '######## Phase Reprovision', 'SMOKE-NATIVE azd deploy')
$svcDocs = @{ 'workflow' = 'W1'; 'docs-service' = 'D2'; 'mcp-adapters' = 'M1' }
Add-SmokeScenario -Name 'reuse-inc-deploy-subset-docs-service' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Svc $svcDocs -Match @('azd deploy of docs-service \(skeleton slice\)', 'reuse mode: only the services whose source changed', 'docs-service \(its source changed since the last recorded deploy\)', 'SMOKE-NATIVE azd deploy docs-service') -NoMatch @('SMOKE-NATIVE azd deploy workflow', 'SMOKE-NATIVE azd deploy mcp-adapters', '######## Phase Reprovision') -After { param($o, $est2) ($est2.services['docs-service'].hash -eq 'D2') -and ($est2.services['workflow'].hash -eq 'W1') }
$svcTwo = @{ 'workflow' = 'W2'; 'docs-service' = 'D1'; 'mcp-adapters' = 'M2' }
Add-SmokeScenario -Name 'reuse-inc-deploy-subset-two-services' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Svc $svcTwo -Match @('azd deploy of workflow, mcp-adapters \(skeleton slice\)', 'SMOKE-NATIVE azd deploy workflow', 'SMOKE-NATIVE azd deploy mcp-adapters') -NoMatch @('SMOKE-NATIVE azd deploy docs-service') -After { param($o, $est2) ($est2.services['workflow'].hash -eq 'W2') -and ($est2.services['mcp-adapters'].hash -eq 'M2') -and ($est2.services['docs-service'].hash -eq 'D1') }
Add-SmokeScenario -Name 'reuse-inc-ForceDeploy' -RunArgs (@('-ReuseEstate', '-ForceDeploy') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('azd deploy of workflow, docs-service, mcp-adapters \(skeleton slice\)', '-ForceDeploy')
Add-SmokeScenario -Name 'reuse-inc-provision-changed-infra' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -InfraHash 'H2' -Match @('provision : RUN \(incremental\)', '######## Phase Reprovision', '######## Phase WhatIf2', 'SMOKE-PROVISION azd-provision-incremental', 'hint      : if this change does not alter what a provision does') -NoMatch @('######## Phase Deploy', 'Adopt the current infra and hooks content hash') -After { param($o, $est2) ($est2.provision.hash -eq 'H2') -and ($est2.provision.kind -eq 'incremental') }
Add-SmokeScenario -Name 'reuse-inc-ForceProvision-ForceDeploy-nothing-passing' -RunArgs (@('-ReuseEstate', '-ForceProvision', '-ForceDeploy') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -Match @('######## Phase Reprovision', '######## Phase Deploy', 'Cold\s+done', '######## Phase Summary')
Add-SmokeScenario -Name 'reuse-inc-nothing-to-do' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('phases    : Summary', 'Nothing to do', 'The estate is KEPT') -NoMatch @('######## Phase Deploy', '######## Phase Hp1')
Add-SmokeScenario -Name 'reuse-inc-final-teardown' -RunArgs (@('-ReuseEstate', '-Teardown') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('######## Phase Teardown', 'SMOKE-CALL Invoke-SkelTeardown') -After { param($o, $est2) [bool]$est2.tornDownUtc }
Add-SmokeScenario -Name 'reuse-inc-checks-and-teardown' -RunArgs ($ck + @('GS-02') + @('-Teardown') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('######## Phase Pr04', '######## Phase Teardown')
Add-SmokeScenario -Name 'reuse-inc-spn-deploy-subset' -RunArgs (@('-AuthMode', 'Spn', '-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Svc $svcDocs -Match @('SMOKE-CALL Connect-DemoSpn', 'SMOKE-NATIVE azd deploy docs-service')
Add-SmokeScenario -Name 'reuse-blocked-no-record' -RunArgs (@('-ReuseEstate') + $ap) -RgExists $true -ExitCode 1 -Match @('Reuse mode stopped:', 'no record') -NoMatch @('######## Phase')
Add-SmokeScenario -Name 'reuse-blocked-other-salt' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -Salt 'othersalt' -ExitCode 1 -Match @('Reuse mode stopped:', 'FOUNDRY_NAME_SALT') -NoMatch @('######## Phase')
# ---- D-GS12B: warm from the start ---------------------------------------------------------------------------------------------------------------------------------------------------------------------
Add-SmokeScenario -Name 'warm-start-Env-sets-DEMO_WARM-true' -RunArgs (@('-Phase', 'Env') + $ap) -Match @('DEMO_WARM=true') -NoMatch @('DEMO_WARM=false')
Add-SmokeScenario -Name 'warm-start-Env-opt-out' -RunArgs (@('-Phase', 'Env', '-NoWarmFromStart') + $ap) -DemoWarm 'false' -Match @('DEMO_WARM=false') -NoMatch @('DEMO_WARM=true')
Add-SmokeScenario -Name 'warm-start-Provision-gate-and-estate-record' -RunArgs (@('-Phase', 'Provision') + $ap) -Estate (New-SmokeEstateRecord -Provisioned $false -ClientJobHash '') -Evidence $true -Match @('azd provision \(real IaC, demoWarm=true: warm from the start\)', 'minReplicas 1 from the start', 'GS-05 needs no second provision') -After { param($o, $e, $dir) ($e.warm.requested -eq $true) -and ($e.warm.warm -eq $false) -and ($e.provision.kind -eq 'fresh') }
Add-SmokeScenario -Name 'warm-start-Provision-cold-opt-out-gate-text' -RunArgs (@('-Phase', 'Provision') + $ap) -DemoWarm 'false' -Evidence $true -Match @('azd provision \(real IaC, demoWarm=false\)', 'GS-05 later asks for a DEMO_WARM provision') -NoMatch @('warm from the start')
Add-SmokeScenario -Name 'warm-start-Cold-gate-names-the-six-apps' -RunArgs (@('-Phase', 'Cold') + $ap) -Evidence $true -Match @('SMOKE-COLD threshold=90', 'six apps with warm: true', 'sim-screening') -NoMatch @('docs-service and mcp-adapters minReplicas 1')
# ---- D-GS12B: the second provision of GS-02 is skipped when its earlier passing result is still valid ------------------------------------------------------------------------------------------------------------------
$estRearm = New-SmokeEstateRecord -RearmCheck @{ hash = 'H1'; recordedUtc = '2026-11-24T02:00:00.000Z'; source = 'second-provision'; invocationId = 'prev0001'; runId = 'run-prev'; derived = $false }
$estRearmOld = New-SmokeEstateRecord -RearmCheck @{ hash = 'OLD-HASH'; recordedUtc = '2026-11-24T02:00:00.000Z'; source = 'second-provision'; invocationId = 'prev0001'; runId = 'run-prev'; derived = $false }
Add-SmokeScenario -Name 'pr04-reuse-skips-the-second-provision' -RunArgs ($ck + @('GS-02') + $ap) -Estate $estRearm -RgExists $true -JobExists $true -SeedPass $true -Match @('Second azd provision of GS-02: SKIPPED, the earlier passing result is reused', 'unchanged since the second provision', 'SMOKE-PR04 reuse=True provision-skipped=yes')
Add-SmokeScenario -Name 'pr04-reuse-changed-hash-runs-the-second-provision' -RunArgs ($ck + @('GS-02') + $ap) -Estate $estRearmOld -RgExists $true -JobExists $true -SeedPass $true -Match @('Second azd provision of GS-02: RUNS', 'infra or the hooks changed since the provision whose result was recorded', 'SMOKE-PR04 reuse=False provision-skipped=no')
Add-SmokeScenario -Name 'pr04-reuse-no-proof-runs-the-second-provision' -RunArgs ($ck + @('GS-02') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('Second azd provision of GS-02: RUNS', 'no passing "does not re-arm" result is recorded', 'provision-skipped=no')
Add-SmokeScenario -Name 'pr04-reuse-reads-the-proof-from-the-gs02-record' -RunArgs ($ck + @('GS-02') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Gs02Rearm $true -Match @('Second azd provision of GS-02: SKIPPED', 'SMOKE-PR04 reuse=True provision-skipped=yes')
Add-SmokeScenario -Name 'pr04-full-mode-never-reuses' -RunArgs (@('-Phase', 'Pr04') + $ap) -Match @('SMOKE-PR04 reuse=none provision-skipped=no') -NoMatch @('Second azd provision of GS-02:')
# ---- D-GS12B: -AdoptInfraHash (a coordinator decision: the changed hooks do not alter what a provision does) -------------------------------------------------------------------------------------------------------------
Add-SmokeScenario -Name 'adopt-infra-hash-no-provision-and-proof-carried-over' -RunArgs (@('-ReuseEstate', '-AdoptInfraHash', '-Checks', 'GS-02') + $ap) -Estate $estRearm -RgExists $true -JobExists $true -SeedPass $true -InfraHash 'H2' -Match @('Adopt the current infra and hooks content hash as the hash of the last provision \(NO provision runs\)', 'Infra and hooks hash adopted: H1 -> H2', 'provision : skip', 'phases    : Hp1 > Pr04 > Summary', 'Second azd provision of GS-02: SKIPPED', 'SMOKE-PR04 reuse=True provision-skipped=yes') -NoMatch @('######## Phase Reprovision', 'SMOKE-PROVISION', 'hint      :') -After { param($o, $est2) ($est2.provision.hash -eq 'H2') -and ($est2.provisionAdopted.Count -eq 1) -and ($est2.provisionAdopted[0].fromHash -eq 'H1') -and ($est2.provisionAdopted[0].approvalRef -eq 'smoke-approval') -and ($est2.clientJob.provisionHash -eq 'H2') -and ($est2.rearmCheck.hash -eq 'H2') }
Add-SmokeScenario -Name 'adopt-infra-hash-unchanged-hash-adopts-nothing' -RunArgs (@('-ReuseEstate', '-AdoptInfraHash', '-Checks', 'GS-02') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('provision : skip') -NoMatch @('Adopt the current infra', 'hash adopted') -After { param($o, $est2) -not $est2.ContainsKey('provisionAdopted') }
Add-SmokeScenario -Name 'adopt-infra-hash-needs-ReuseEstate' -RunArgs (@('-AdoptInfraHash', '-Phase', 'Summary') + $ap) -ExitCode 1 -Match @('STOPPED: -AdoptInfraHash belongs to -ReuseEstate')
# ---- D-GS12B: parallel lanes (two pwsh children with their own logs), the opt-out, a failing lane, and the exit codes ---------------------------------------------------------------------------------------------------
$parAfter = { param($o, $e, $dir)
    $priv = Read-SkelJson -Path (Join-Path $dir 'evidence/order-private.json'); $egr = Read-SkelJson -Path (Join-Path $dir 'evidence/order-egress.json'); $p4 = Read-SkelJson -Path (Join-Path $dir 'evidence/order-pr04.json')
    $chain = Read-SkelJson -Path (Join-Path $dir 'lanes/chain.json'); $ind = Read-SkelJson -Path (Join-Path $dir 'lanes/independent.json')
    ($priv.hp1Evidence -eq $true) -and ($egr.hp1Evidence -eq $true) -and ($p4.independentLane -eq 'done') -and ((Format-SkelStampValue $p4.utc) -ge (Format-SkelStampValue $priv.doneUtc)) -and ($chain.status -eq 'done') -and ($ind.status -eq 'done') `
        -and (@($chain.phases | Where-Object { $_.status -eq 'done' }).Count -eq 4) -and (@($ind.phases | Where-Object { $_.status -eq 'done' }).Count -eq 4) `
        -and (Test-Path (Join-Path $dir 'logs/lane-chain.log')) -and (Test-Path (Join-Path $dir 'logs/lane-independent.log')) -and (Test-Path (Join-Path $dir 'logs/phase-Hp1.log')) -and (Test-Path (Join-Path $dir 'logs/phase-Pr04.log')) -and (Test-Path (Join-Path $dir 'logs/phase-Private.log')) `
        -and ((Get-Content (Join-Path $dir 'logs/phase-Pr04.log') -Raw) -match 'SMOKE-PR04') -and ((Get-Content (Join-Path $dir 'logs/phase-Hp1.log') -Raw) -notmatch 'SMOKE-PR04') `
        -and (@(@('GS-02', 'GS-03', 'GS-04', 'GS-05', 'GS-06', 'GS-08', 'GS-09', 'GS-10', 'GS-11') | ForEach-Object { (Read-SkelJson -Path (Join-Path $dir "results/$_.json")).invocationId } | Select-Object -Unique).Count -eq 1) }
Add-SmokeScenario -Name 'parallel-reuse-All-two-lanes' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -Delays @{ Hp1 = 6; Private = 6 } -After $parAfter `
    -Match @('Lanes     : PARALLEL', 'chain       : Hp1 > Function > Pr04 > Cold', 'independent : Closed > Policy > Security > Private', 'Lane chain started', 'Lane independent started', 'lane chain\s+exit 0', 'lane independent\s+exit 0', 'Hp1\s+done', 'Pr04\s+done', 'Private\s+done', 'Cold\s+done', 'EXIT CODE 0: ') -NoMatch @('######## Phase Hp1', '######## Phase Security', 'did not end well')
Add-SmokeScenario -Name 'parallel-full-All-two-lanes' -RunArgs (@('-Phase', 'All') + $ap) -Delays @{ Hp1 = 3 } -Match @('Lanes     : PARALLEL', '######## Phase Deploy', '######## Phase Lanes', 'lane chain\s+exit 0', 'lane independent\s+exit 0', '######## Phase Teardown', 'EXIT CODE 0: Gate GS PASS')
Add-SmokeScenario -Name 'parallel-opt-out-sequential' -RunArgs (@('-ReuseEstate', '-Sequential') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -Match @('Lanes     : sequential \(-Sequential\)', '######## Phase Hp1', '######## Phase Security', '######## Phase Private', '######## Phase Pr04', '######## Phase Cold') -NoMatch @('Lane chain started', '######## Phase Lanes')
Add-SmokeScenario -Name 'parallel-one-lane-only-is-sequential' -RunArgs ($ck + @('GS-06') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('######## Phase Security') -NoMatch @('Lane chain started')
Add-SmokeScenario -Name 'parallel-a-failing-lane-stops-the-run-before-the-teardown' -RunArgs (@('-ReuseEstate', '-Teardown') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -FailPhase 'Policy' -ExitCode 1 `
    -Match @('Lanes     : PARALLEL', 'lane independent \(exit 1\)|lane independent\s+exit 1', 'A parallel lane did not end well', 'Policy failed', 'lane chain\s+exit 0', 'STOPPED: A parallel lane') -NoMatch @('######## Phase Teardown', 'SMOKE-CALL Invoke-SkelTeardown')
# ---- DEV-089 (O-1): the exit code carries the Gate GS verdict -------------------------------------------------------------------------------------------------------------------------------------------------------
Add-SmokeScenario -Name 'exit-code-reuse-all-pass-except-GS07-is-0' -RunArgs (@('-ReuseEstate') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -Match @('EXIT CODE 0: Gate GS: all checks pass except GS-07')
Add-SmokeScenario -Name 'exit-code-reuse-a-check-not-run-is-2' -RunArgs ($ck + @('GS-06') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $false -ExitCode 2 -Match @('EXIT CODE 2: Gate GS FAIL', 'GS-01 not-run')
Add-SmokeScenario -Name 'exit-code-final-teardown-run-pass-is-0' -RunArgs (@('-ReuseEstate', '-Teardown') + $ap) -Estate $est -RgExists $true -JobExists $true -SeedPass $true -Match @('EXIT CODE 0: Gate GS PASS')

# prepare each scenario's output folder (run record, estate record, the verdict seeds) with the REAL helpers, then run the children in parallel
$smokeSavedOut = $script:SkelOutOverride
foreach ($sc in $smokeScenarios) {
    $sdir = Join-Path $smokeDir $sc.Name; $sout = Join-Path $sdir 'out'
    New-Item -ItemType Directory -Force -Path $sout | Out-Null
    Set-SkelOutRoot -Path $sout
    if ($sc.Run) { $null = New-SkelRun -Environment 'skel' -ApprovalRef 'smoke-approval' }
    if ($sc.Estate) { $null = Write-SkelEstate -Record $sc.Estate }
    if ($sc.SeedPass -and $sc.Estate) {
        $null = Set-SkelInvocation -Mode 'reuse' -Id 'seed0001'
        foreach ($i in $script:GsIds) { $null = Write-CheckResult -Id $i -SubChecks @((New-SubCheck -Name 'seed' -Status 'pass')) 6>$null }
    }
    if ($sc.Gs02Rearm -and $sc.Estate) {
        $null = Set-SkelInvocation -Mode 'reuse' -Id 'prev0002'
        $null = Write-CheckResult -Id 'GS-02' -SubChecks @((New-SubCheck -Name 'provision does not re-arm a stopped agent: tf-ks-extraction is still stopped after a second azd provision (ADR-002)' -Status 'pass' -Detail 'value after provision: stopped'), (New-SubCheck -Name 'agent C refused 403' -Status 'fail' -Detail 'gateway: ')) 6>$null
    }
    if ($sc.Evidence) { foreach ($n in 'whatif-first', 'arm-validate', 'apim-policy-check') { $null = Write-SkelEvidence -Name $n -Object @{ status = 'pass' } } }
    $sc.Out = $sout
    $sj = @{ out = $sout; rgExists = $sc.RgExists; jobExists = $sc.JobExists; infraHash = $sc.InfraHash; svcHashes = $sc.Svc; salt = $sc.Salt; delays = $sc.Delays; failPhase = $sc.FailPhase; demoWarm = $sc.DemoWarm }
    $sjPath = Join-Path $sdir 'scenario.json'
    [System.IO.File]::WriteAllText($sjPath, ($sj | ConvertTo-Json -Depth 6))
    $sc.Script = Join-Path $sdir 'Run-Skeleton.smoke.ps1'
    [System.IO.File]::WriteAllText($sc.Script, $smokeTpl.Replace('{{SCENARIO}}', $sjPath))
}
Set-SkelOutRoot -Path $smokeSavedOut; $null = Set-SkelInvocation -Mode 'full' -Id ''
$smokePwsh = (Get-Process -Id $PID).Path
$smokeFakeSettings = $script:DemoTestSettingValues   # the child runs with a scrubbed environment: it gets the fake tenant settings and nothing of the developer's own
$smokeRuns = @($smokeScenarios | ForEach-Object -ThrottleLimit 6 -Parallel {
        $sc = $_
        $psi = [System.Diagnostics.ProcessStartInfo]::new($using:smokePwsh)
        foreach ($a in (@('-NoProfile', '-NonInteractive', '-File', $sc.Script) + @($sc.Args))) { $psi.ArgumentList.Add([string]$a) }
        foreach ($k in @($psi.Environment.Keys)) { if ($k -match '^(AZURE_|APIM_|DEMO_|SERVICE_|FOUNDRY_|KEY_VAULT|LOG_ANALYTICS|OPS_RUNNER|ID_|NOTIFY_|MODEL_|CLAMAV|SKEL_)') { [void]$psi.Environment.Remove($k) } }
        foreach ($kv in ($using:smokeFakeSettings).GetEnumerator()) { $psi.Environment[[string]$kv.Key] = [string]$kv.Value }
        $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.UseShellExecute = $false
        $psi.Environment['SKEL_LANE_POLL_SECONDS'] = '1'   # the lanes of a parallel scenario poll each other once a second (5 s by default)
        $proc = [System.Diagnostics.Process]::Start($psi)
        $errTask = $proc.StandardError.ReadToEndAsync(); $text = $proc.StandardOutput.ReadToEnd()
        if (-not $proc.WaitForExit(240000)) { try { $proc.Kill($true) } catch { } ; $text += "`nSMOKE-TIMEOUT" }
        @{ Name = $sc.Name; ExitCode = $(if ($proc.HasExited) { $proc.ExitCode } else { -1 }); Output = ($text + "`n" + $errTask.Result) }
    })
$smokeBy = @{}; foreach ($r in $smokeRuns) { $smokeBy[$r.Name] = $r }
foreach ($sc in $smokeScenarios) {
    $res = $smokeBy[$sc.Name]
    $out = if ($res) { [string]$res.Output } else { '' }
    $stopped = @($out -split "`r?`n" | Where-Object { $_ -match '^STOPPED:' } | Select-Object -First 1)
    $why = [System.Collections.Generic.List[string]]::new()
    if (-not $res) { $why.Add('no result') }
    else {
        if ($res.ExitCode -ne $sc.ExitCode) { $why.Add("exit $($res.ExitCode), expected $($sc.ExitCode)") }
        if ($sc.ExitCode -eq 0 -and $stopped.Count -gt 0) { $why.Add($stopped[0]) }
        if ($out -match 'SMOKE: unmocked|SMOKE-TIMEOUT') { $why.Add(($out -split "`r?`n" | Where-Object { $_ -match 'SMOKE: unmocked|SMOKE-TIMEOUT' } | Select-Object -First 1)) }
        foreach ($m in $sc.Match) { if ($out -notmatch $m) { $why.Add("missing /$m/") } }
        foreach ($m in $sc.NoMatch) { if ($out -match $m) { $why.Add("unexpected /$m/") } }
        if ($sc.After) {
            $e2 = Read-SkelJson -Path (Join-Path $sc.Out 'estate.json')
            if (-not $e2 -or -not (& $sc.After $out $e2 $sc.Out)) { $why.Add('estate record or output folder after the run is not as expected') }
        }
    }
    Assert "phase-body smoke [$($sc.Name)]: $($sc.Args -join ' ' -replace '-AssumeApproved -ApprovalRef smoke-approval', '')  runs under Set-StrictMode -Version Latest without a strict-mode, null or binding error" ($why.Count -eq 0) ($why -join ' | ')
}
$smokeUncovered = @(foreach ($ph in 'Preflight', 'Env', 'WhatIf', 'Provision', 'Reprovision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Teardown', 'Summary', 'Cleanup') { $hit = @($smokeScenarios | Where-Object { ($_.Args -contains $ph) -or ($_.Name -like "*-$ph*") }); if ($hit.Count -eq 0) { $ph } })
Assert 'phase-body smoke: every phase of the runner (Preflight, Env, WhatIf = Gate A, Provision, Reprovision, WhatIf2, Deploy, Hp1, Function, Security, Private, Closed, Policy, Pr04, Cold, Teardown, Summary, Cleanup) is run alone in full mode or in a reuse mode' ($smokeUncovered.Count -eq 0) ($smokeUncovered -join ', ')
# DEV-081: the fresh plan gives a reason for each service (it printed `workflow ()` before)
$pFreshTxt = (Format-SkelReusePlan -Plan $pFresh) -join "`n"
Assert 'DEV-081: the fresh reuse plan prints a reason for every service of the deploy line ("fresh estate"), never empty parentheses' (($pFreshTxt -match 'deploy    : workflow \(fresh estate\); docs-service \(fresh estate\); mcp-adapters \(fresh estate\)') -and ($pFreshTxt -notmatch '\(\)'))
# DEV-080: the class of defect, as a unit rule: no assignment of a bare `if` expression whose branch can be an empty array is followed by `.Count` in the runner
Assert 'DEV-080: Run-Skeleton.ps1 reads `.Count` of the planned deploy services only through @(...) (an empty array returned by an `if` is $null under strict mode)' (($runSrc -match '\$deployServices = @\(if \(') -and ($runSrc -notmatch '\$deployServices = if \('))

# DEV-082 (found by the smoke test): `-RequestedChecks (ConvertTo-SkelCheckIds ...)` bound $null when no -Checks was given (a function that returns an empty array returns nothing), @($null) has ONE element, and the default reuse run planned no check at all
$pNullReq = Get-SkelReusePlan -Assessment $asOk -Record $recOk -InfraHash 'H1' -ServiceHashes $unchangedSvc -CheckStatus @{} -Hp1Usable $true -RequestedChecks $null
Assert 'DEV-082: a $null list of requested checks (no -Checks) is "none requested": the default run plans the checks whose latest result is not pass, and the fresh plan prints no "-Checks is ignored" note' ((@($pNullReq.checks).Count -eq 10) -and (@((Get-SkelReusePlan -Assessment $asNoRg -RequestedChecks $null).notes | Where-Object { $_ -match 'Checks is ignored' }).Count -eq 0) -and ($runSrc -match '-RequestedChecks @\(ConvertTo-SkelCheckIds -Checks \$Checks\)'))
Assert 'DEV-080: the same class is closed elsewhere: Invoke-SkelDeploy normalises $null / @() to "none listed" (all three services, never none), and the GS-02 tool list and the GS-09 SQL administrator list are wrapped in @(if ...)' (($prvSrc -match '\$Services = @\(\$Services \| Where-Object \{ \$_ \}\)') -and ($cks -match '\$names = @\(if \(Test-AzFailed') -and ($cks -match '\$adm = @\(if \(Test-AzFailed'))
Write-Host ''
Write-Host "Test-Skeleton: $pass passed, $fail failed" -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
