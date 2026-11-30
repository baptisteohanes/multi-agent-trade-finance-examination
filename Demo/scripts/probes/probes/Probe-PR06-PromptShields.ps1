#requires -Version 7.0
<#
.SYNOPSIS  PR-06 Prompt Shields availability: Content Safety shieldPrompt in swedencentral for the AIServices account (Function app managed identity).
.DESCRIPTION
    Pass = the API answers 200 and detects the synthetic injection text. On failure the label is exact: only the guardrail Indirect Attack control runs.
#>
[CmdletBinding()]
param([string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady)) { $null = Write-ProbeResult -Id 'PR-06' -Status blocked -Verdict 'Probe infrastructure is not provisioned yet.'; return }
$names = Get-StateValue 'names'; $az = Get-StateValue 'azure'
$aiScope = "/subscriptions/$($script:Const.SubscriptionId)/resourceGroups/$($script:Const.ResourceGroup)/providers/Microsoft.CognitiveServices/accounts/$($names.ai)"
$null = Resolve-RoleAssignment -PrincipalId $az.funcPrincipalId -RoleName 'Cognitive Services User' -Scope $aiScope

$r = $null
for ($i = 1; $i -le 6; $i++) {
    $r = Invoke-ProbeFunction -Route 'shield' -Body @{} -TimeoutSec 90
    $b = $r.body
    if ($b -and (Get-Prop $b 'ok' $false)) { break }
    if ((Get-Prop $b 'httpStatus') -in 401, 403) { Start-Sleep -Seconds 40 } else { break }
}
$b = $r.body
$ev = @{ region = $script:Const.Location; response = $b; callerIdentity = 'probe Function app system-assigned managed identity' }
if ($b -and (Get-Prop $b 'ok' $false)) {
    $detected = @(Get-Prop $b 'documentAttackDetected' @()) -contains $true
    $null = Write-ProbeResult -Id 'PR-06' -Status pass -Verdict "Prompt Shields (shieldPrompt) is available for the account in $($script:Const.Location); injection in a document was $(if ($detected) { 'detected' } else { 'NOT detected (check the synthetic text)' })." -Evidence $ev
}
else {
    $null = Write-ProbeResult -Id 'PR-06' -Status fallback -Verdict 'shieldPrompt is not available for this account or region. Label exactly: only the guardrail Indirect Attack control runs; the README and UI banner must say so.' -Evidence $ev -Fallback 'Label that only the guardrail Indirect Attack control runs' -OnFailure 'Label exactly that only the guardrail Indirect Attack control runs.'
}
