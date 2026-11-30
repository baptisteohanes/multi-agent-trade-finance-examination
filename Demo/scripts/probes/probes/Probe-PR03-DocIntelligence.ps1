#requires -Version 7.0
<#
.SYNOPSIS  PR-03 Document Intelligence go/no-go (Details section 12). HARD STOP on failure: no Content Understanding or pdf-text fallback exists.
.DESCRIPTION
    Generates a synthetic bilingual (English/Arabic) PDF, sends it to `prebuilt-layout` through the Foundry AIServices account endpoint in swedencentral and reads
    pages, lines and confidence. The caller is the probe Function app MANAGED IDENTITY (Cognitive Services User), not the operator.
#>
[CmdletBinding()]
param([switch]$SkipPipInstall, [string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady)) { $null = Write-ProbeResult -Id 'PR-03' -Status blocked -Verdict 'Probe infrastructure is not provisioned yet.' ; return }
$names = Get-StateValue 'names'; $az = Get-StateValue 'azure'
$aiScope = "/subscriptions/$($script:Const.SubscriptionId)/resourceGroups/$($script:Const.ResourceGroup)/providers/Microsoft.CognitiveServices/accounts/$($names.ai)"

# Cognitive Services User is the planned docs-service role; the Function identity holds it for this probe (also used for Prompt Shields).
$null = Resolve-RoleAssignment -PrincipalId $az.funcPrincipalId -RoleName 'Cognitive Services User' -Scope $aiScope

$py = Get-ProbePython -SkipInstall:$SkipPipInstall
$pdf = Join-Path $script:OutDir 'fixtures/probe-bilingual-layout.pdf'
$gen = & $py (Join-Path $script:ProbeRoot 'tools/make_fixture.py') --out $pdf
if ($LASTEXITCODE -ne 0) { $null = Write-ProbeResult -Id 'PR-03' -Status blocked -Verdict 'Fixture generation failed (missing Arabic-capable font or dependency); this is not a Document Intelligence result.' -Evidence @{ output = (Hide-Secrets ($gen -join ' ')) }; return }
$fx = $gen | Where-Object { $_ -like '{*' } | Select-Object -Last 1 | ConvertFrom-Json
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($pdf))

$feature = Read-ProbeResult -Id 'PR-02'
$r = $null
$deadline = (Get-Date).AddMinutes(8)
do {
    $r = Invoke-ProbeFunction -Route 'pr03' -Body @{ pdf_b64 = $b64 } -TimeoutSec 225
    $b = $r.body
    $txt0 = (Get-Prop $b 'errorBody' '') + ' ' + (Get-Prop $b 'error' '') + ' ' + (Get-Prop $r 'error' '')
    $auth = ($r.httpStatus -eq 200) -and $b -and (-not (Get-Prop $b 'ok' $false)) -and ($txt0 -match '(?i)401|403|PermissionDenied|AuthorizationFailed|principal')
    if ($auth -and (Get-Date) -lt $deadline) { Write-Step 'Role assignment still propagating; retrying in 45 s.'; Start-Sleep -Seconds 45 } else { break }
} while ($true)

$ev = @{
    fixture = @{ sha256 = $fx.sha256; pages = $fx.pages; font = $fx.font; bilingual = 'English and Arabic' }
    caller = 'probe Function app system-assigned managed identity (role: Cognitive Services User)'
    endpoint = "https://$($names.ai).cognitiveservices.azure.com (Foundry AIServices account, swedencentral)"
    api = 'documentintelligence 2024-11-30 prebuilt-layout'
    pr02FeatureState = $(if ($feature) { $feature.evidence.documentIntelligenceFeature.state } else { 'PR-02 not run' })
    functionHttpStatus = $r.httpStatus; response = $r.body
}
$b = $r.body
if ($b -and (Get-Prop $b 'ok' $false) -and $b.pages -ge 1 -and $b.lineCount -ge 1 -and $null -ne (Get-Prop $b 'avgWordConfidence')) {
    $null = Write-ProbeResult -Id 'PR-03' -Status pass -Verdict "Document Intelligence prebuilt-layout works through the AIServices account with managed identity: $($b.pages) pages, $($b.lineCount) lines ($($b.arabicLineCount) Arabic, $($b.latinLineCount) Latin), average word confidence $($b.avgWordConfidence)." -Evidence $ev
}
else {
    $txt = ((Get-Prop $b 'errorBody' '') + ' ' + (Get-Prop $b 'error' '') + ' ' + (Get-Prop $r 'error' ''))
    $featureLike = $txt -match '(?i)feature|not registered|FormRecognizer|not available in|region'
    $status = if ($featureLike -and $ev.pr02FeatureState -notin @('Registered', 'NotFound')) { 'pending' } else { 'fail' }
    $v = if ($status -eq 'pending') { 'Document Intelligence refused the call and the regional feature registration is not complete. Wait for the feature to reach Registered, then re-run. Do NOT start any build phase until this passes.' }
    else { 'Document Intelligence prebuilt-layout did not work through the AIServices account with managed identity. STOP THE WHOLE DEMO BUILD: no Content Understanding or pdf-text fallback exists; escalate to the user.' }
    $null = Write-ProbeResult -Id 'PR-03' -Status $status -Verdict $v -Evidence $ev -OnFailure 'STOP the whole demo build; no fallback; escalate to the user (project decision, Details section 12).'
}
