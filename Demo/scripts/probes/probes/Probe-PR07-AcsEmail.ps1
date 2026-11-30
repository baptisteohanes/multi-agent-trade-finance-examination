#requires -Version 7.0
<#
.SYNOPSIS  PR-07 ACS Email: send from the Azure-managed domain with the Function app managed identity to the operator-supplied NotifyEmail. No connection string.
.DESCRIPTION
    Finds the narrowest sufficient role by a ladder (recorded): custom role with CommunicationServices Read+Write, then the same plus EmailServices write,
    then Contributor on the ACS resource. Each rung is tested end to end. The operator confirms receipt in the mailbox (the API reports acceptance, not mailbox delivery).
#>
[CmdletBinding()]
param([string]$NotifyEmail, [string]$TenantId)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
if (-not (Test-ProbeInfraReady)) { $null = Write-ProbeResult -Id 'PR-07' -Status blocked -Verdict 'Probe infrastructure is not provisioned yet.'; return }
if (-not $NotifyEmail) { $NotifyEmail = Get-StateValue 'notifyEmail' }
if (-not $NotifyEmail -or $NotifyEmail -like '*example.invalid') { $null = Write-ProbeResult -Id 'PR-07' -Status blocked -Verdict 'No -NotifyEmail supplied: stop for user input on the mailbox.' -OnFailure 'Stop for user input on mailbox / domain.'; return }
$names = Get-StateValue 'names'; $az = Get-StateValue 'azure'
$sub = $script:Const.SubscriptionId; $rg = $script:Const.ResourceGroup
$acsScope = "/subscriptions/$sub/resourceGroups/$rg/providers/Microsoft.Communication/communicationServices/$($names.acs)"
$sfx = Get-StateValue 'suffix'
$masked = ($NotifyEmail -replace '^(.).*(@.*)$', '$1***$2')

function Set-CustomRole {
    param([string]$Name, [string[]]$Actions)
    $existing = Invoke-Az -ArgList @('role', 'definition', 'list', '--name', $Name, '--scope', "/subscriptions/$sub/resourceGroups/$rg", '--query', '[0].id', '-o', 'tsv') -Text -AllowFail
    if ((Test-AzFailed $existing) -or [string]::IsNullOrWhiteSpace($existing)) {
        $f = Join-Path $script:OutDir "build/$Name.json"
        Set-Content -Path $f -Encoding utf8 -Value (@{ Name = $Name; IsCustom = $true; Description = 'CS22 probe: send email through ACS with a managed identity.'; Actions = $Actions; DataActions = @(); AssignableScopes = @("/subscriptions/$sub/resourceGroups/$rg") } | ConvertTo-Json -Depth 5)
        $d = Invoke-Az -ArgList @('role', 'definition', 'create', '--role-definition', "@$f")
        Add-ManifestEntry -Kind roleDefinition -Id $d.id -DisplayName $Name
    }
}

$rungs = @(
    @{ name = "tf-acs-email-send-probe-$sfx"; custom = $true; actions = @('Microsoft.Communication/CommunicationServices/Read', 'Microsoft.Communication/CommunicationServices/Write'); label = 'custom: CommunicationServices Read + Write' },
    @{ name = "tf-acs-email-send-probe2-$sfx"; custom = $true; actions = @('Microsoft.Communication/CommunicationServices/Read', 'Microsoft.Communication/CommunicationServices/Write', 'Microsoft.Communication/EmailServices/write'); label = 'custom: CommunicationServices Read + Write + EmailServices write' },
    @{ name = 'Contributor'; custom = $false; actions = @(); label = 'built-in Contributor on the ACS resource' }
)
$ladder = @(); $winner = $null; $final = $null
foreach ($rung in $rungs) {
    if ($rung.custom) { Set-CustomRole -Name $rung.name -Actions $rung.actions; Start-Sleep -Seconds 20 }
    $assignmentId = $null
    $assignmentId = Wait-Until -What "role $($rung.name) assignable" -TimeoutSeconds 180 -IntervalSeconds 20 -Condition { Resolve-RoleAssignment -PrincipalId $az.funcPrincipalId -RoleName $rung.name -Scope $acsScope }
    $deadline = (Get-Date).AddSeconds(420)
    $res = $null
    do {
        $r = Invoke-ProbeFunction -Route 'email' -Body @{ to = $NotifyEmail } -TimeoutSec 120
        $res = $r.body
        $ok = Get-Prop $res 'ok' $false
        $text = (Get-Prop $res 'errorBody' '') + ' ' + (Get-Prop $res 'error' '')
        $perm = ((Get-Prop $res 'sendStatus') -in 401, 403) -or ($text -match '(?i)401|403|forbidden|unauthorized|AuthorizationFailed')
        if ($ok -or -not $perm) { break }
        Write-Step "Role '$($rung.label)' not effective yet (propagation or insufficient); retrying in 40 s."
        Start-Sleep -Seconds 40
    } while ((Get-Date) -lt $deadline)
    $ladder += @{ role = $rung.label; worked = [bool]$ok; sendStatus = (Get-Prop $res 'sendStatus'); operationStatus = (Get-Prop $res 'operationStatus'); detail = (Hide-Secrets $text) }
    if ($ok) { $winner = $rung; $final = $res; break }
    if (-not $perm) { break }
    if ($assignmentId) { Remove-RoleAssignmentById $assignmentId }
}
$ev = @{
    sender = (Get-Prop $final 'sender' $az.acsSender); recipientMasked = $masked; domain = 'Azure-managed domain'; auth = 'managed identity (no connection string)'
    ladder = $ladder; narrowestRole = $(if ($winner) { $winner.label } else { $null }); acsHost = $az.acsHost
    deliveryNote = 'operationStatus Succeeded means ACS accepted and handed off the message. The operator must confirm the mail arrived in the mailbox (junk folder included) and note it in the G0 record.'
}
if ($winner) {
    Set-StateValue -Path 'azure.acsRole' -Value $winner.label
    $null = Write-ProbeResult -Id 'PR-07' -Status pass -Verdict "ACS Email send with managed identity succeeded (operation $($final.operationStatus)) with role: $($winner.label). Operator: confirm the message reached $masked." -Evidence $ev
}
else {
    $null = Write-ProbeResult -Id 'PR-07' -Status fail -Verdict 'ACS Email send with managed identity failed with every tested role. Stop for user input on mailbox / domain.' -Evidence $ev -OnFailure 'Stop for user input on mailbox / domain.'
}
