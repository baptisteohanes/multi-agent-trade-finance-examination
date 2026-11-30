#requires -Version 7.0
<#
.SYNOPSIS
    the implementation: creates the eleven CS22 demo persona users and their app role assignments (idempotent). Passwords are shown once and never stored in Key Vault.
.DESCRIPTION
    Users `tf.<short>@<primary domain>` with the workbench app roles of Details section 10 (the team lead also holds `Examiner`), `otherMails` from -NotifyEmail, no Entra
    directory role, no Azure RBAC. Run New-EntraApps.ps1 first (the preprovision hook does).

    Passwords (decision D18): random per user, shown ONCE on the console device (not through a PowerShell stream, so a transcript or a captured hook output never
    holds them). When stdout is redirected or a CI variable is set the password is NOT shown at all and the script says so: re-run interactively with -ResetPasswords.
    With -IncludeSmokeClient they are also written to an operator-only DPAPI-protected file `$env:LOCALAPPDATA\cs22-demo\<env>\demo-users.clixml` (outside the repo; deleted by the
    removal script). That mode is dormant: signingMethod = recorded-interactive, so no scripted password sign-in is needed.

    Credentials e-mail (opt-in; project decision with explicit risk acceptance, supersedes S6 / D18 for the demo only): with -MailCredentials ONE HTML + text
    message with environment, workbench URL, a table of UPN, persona, app roles and password, and the first-sign-in / MFA registration steps is sent through the demo's Azure
    Communication Services Email resource (azd outputs ACS_ENDPOINT, ACS_SENDER_ADDRESS) with the Entra token of the current az context, and the send operation is polled to
    Succeeded or Failed. It covers the users created or reset in this run (-ResetPasswords included). The console output and the DPAPI file are unchanged; if the send fails the
    console passwords are the fallback and the script says so (exit code 1). The body is built in memory and never printed, logged or stored. Prerequisites: the recipient mailbox
    exists, and the signed-in identity may send through the ACS resource (role `Communication and Email Service Owner` on it; this script grants nothing).

    Persona Temporary Access Pass (opt-in -IssueTap, project decision: the personas must not get MFA prompts). The tenant's Conditional Access policies require MFA for every
    user and block the registration of security info, so a persona cannot register an authenticator; a Temporary Access Pass (TAP) satisfies MFA, needs no registration and is created by Graph. With -IssueTap:
      * the group `tf-demo-personas` (marker in its description, removed by Remove-EntraObjects.ps1) is created or found and holds the 11 personas;
      * the tenant TAP policy is read and its PLAN printed first. If the policy must change (enable the method, add the persona group to includeTargets WITHOUT dropping existing targets, raise the maximum
        lifetime, allow multi-use) these are tenant-level settings: nothing changes unless -AllowTapPolicyChange is given; without it the script stops, before it creates anything, and prints the exact change.
        The original policy values are recorded in the Entra manifest and restored by the removal / teardown;
      * every persona gets ONE multi-use TAP (existing ones are deleted first) of -TapLifetimeDays (default 30, capped at the tenant maximum). Like the passwords it is shown once on the console device, is included
        in the -MailCredentials e-mail (with its expiry), and goes to the DPAPI file only with -IncludeSmokeClient; it is never written to a stream, log or evidence.
      * it needs DEMO_AUTH_MODE=Spn and the deployer's Graph permissions UserAuthenticationMethod.ReadWrite.All, Policy.ReadWrite.AuthenticationMethod and Group.ReadWrite.All (New-DeploymentPrincipal.ps1).
.PARAMETER MailCredentials
    Opt-in: e-mail the persona list with passwords (see above). Passwords are then also in the admin mailbox: delete the mail after use.
.PARAMETER MailTo
    Recipient of the credentials e-mail; defaults to -NotifyEmail. Needs -MailCredentials.
.PARAMETER IssueTap
    Opt-in: create the persona group, check the tenant TAP policy and issue one multi-use Temporary Access Pass per persona (see above). Re-running replaces every pass.
.PARAMETER TapLifetimeDays
    Lifetime of the passes in days (1 to 30, default 30), capped at the tenant policy maximum. Needs -IssueTap.
.PARAMETER AllowTapPolicyChange
    Consent to the tenant-level TAP policy change the plan shows. Without it a needed change stops the script before anything is created. Needs -IssueTap.
.PARAMETER GrantExtraRole
    `<persona>:<role>`, for example `examiner:SecondApprover`: optional live-demo role (off by default; revert with -RevokeExtraRole or the removal script).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [Parameter(Mandatory)][string]$NotifyEmail,
    [switch]$PlusAddressing,
    [switch]$ResetPasswords,
    [switch]$MailCredentials,
    [string]$MailTo,
    [switch]$IssueTap,
    [ValidateRange(1, 30)][int]$TapLifetimeDays = 30,
    [switch]$AllowTapPolicyChange,
    [string]$GrantExtraRole,
    [string]$RevokeExtraRole,
    [switch]$IncludeSmokeClient,
    [string[]]$OnlyPersonas,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraApps.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraUsers.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraMail.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraTap.ps1')

$null = Assert-EnvironmentName $EnvironmentName
if (-not (Test-NotifyAddress $NotifyEmail)) { throw "NotifyEmail '$NotifyEmail' is not an e-mail address." }
if ($MailTo -and -not $MailCredentials) { throw '-MailTo needs -MailCredentials.' }
if (-not $IssueTap -and ($AllowTapPolicyChange -or $PSBoundParameters.ContainsKey('TapLifetimeDays'))) { throw '-TapLifetimeDays and -AllowTapPolicyChange need -IssueTap.' }
$mailRecipient = if ($MailTo) { $MailTo } else { $NotifyEmail }
if ($MailCredentials -and -not (Test-NotifyAddress $mailRecipient)) { throw "MailTo '$mailRecipient' is not an e-mail address." }
$acct = Connect-DemoContext
Write-Step "Operator context ok (tenant $($acct.tenantId))."

if ($RevokeExtraRole) {
    $n = Revoke-DemoExtraRole -Environment $EnvironmentName -Spec $RevokeExtraRole
    Write-Step "Removed $n assignment(s) of the optional role $RevokeExtraRole (by recorded ID)."
    return
}

Write-Host "This will create or update the 11 persona users of environment '$EnvironmentName' (marker $(Get-DemoMarker $EnvironmentName)) and their workbench app role assignments." -ForegroundColor White
Write-Host "  notify address: $NotifyEmail$(if ($PlusAddressing) { ' (plus-addressed per persona)' })" -ForegroundColor White
if ($GrantExtraRole) { Write-Host "  optional extra role (off by default): $GrantExtraRole" -ForegroundColor Yellow }
Write-Host '  passwords: random, shown once, never stored in Key Vault, the repo, azd env or logs.' -ForegroundColor White
$tapPlan = $null; $tapRequested = 0
if ($IssueTap) {
    # Read-only: the policy plan is printed BEFORE any user, group or policy is created or changed.
    Assert-DemoTapPrerequisites -Environment $EnvironmentName
    $tapRequested = Get-DemoTapRequestedMinutes -Days $TapLifetimeDays
    $tapPolicyNow = Get-DemoTapPolicy
    $tapGroupNow = Find-DemoPersonaGroup -Environment $EnvironmentName
    $tapPlan = Get-DemoTapPolicyPlan -Policy $tapPolicyNow -GroupId $(if ($tapGroupNow) { $tapGroupNow } else { '' }) -RequestedMinutes $tapRequested
    Write-Host "  Temporary Access Pass (decision: no MFA prompts for the personas): group $(Get-DemoPersonaGroupName) with the 11 personas, then one multi-use TAP per persona, shown once, e-mailed only with -MailCredentials." -ForegroundColor White
    foreach ($l in (Format-DemoTapPolicyPlan -Policy $tapPolicyNow -Plan $tapPlan -RequestedMinutes $tapRequested)) { Write-Host "    $l" -ForegroundColor $(if ($l -like 'TENANT-LEVEL*') { 'Yellow' } else { 'White' }) }
}
$mailSettings = $null
if ($MailCredentials) {
    # Resolved BEFORE any user is created: a missing ACS output or token must not cost a set of passwords.
    $mailSettings = Get-DemoMailSettings -Environment $EnvironmentName
    try { $null = Get-AzToken -Resource 'https://communication.azure.com' } catch { throw "No Entra token for Azure Communication Services (https://communication.azure.com) from the current az context: $(Hide-Secrets $_.Exception.Message)" }
    Write-Host "  credentials e-mail: the passwords will ALSO be e-mailed in clear text to $mailRecipient through ACS $($mailSettings.host) (sender $($mailSettings.sender)). Accepted demo risk (project decision): delete the mail after use." -ForegroundColor Yellow
    Write-Host '  the recipient mailbox must exist (a tenant without an Exchange licence has none) and an Azure-managed ACS sender domain may land in junk.' -ForegroundColor Yellow
}
if ($PlanOnly) {
    if ($IssueTap -and $tapPlan.needsChange -and -not $AllowTapPolicyChange) { Write-Warn 'The tenant TAP policy change above is applied only with -AllowTapPolicyChange (a real run without it stops before it creates anything).' }
    Write-Step 'PlanOnly: nothing was changed.'; return
}
if ($IssueTap -and $tapPlan.needsChange -and -not $AllowTapPolicyChange) { Assert-DemoTapPolicyChangeAllowed -Plan $tapPlan }   # throws the exact change; NOTHING has been created or changed yet

$res = Initialize-DemoUsers -Environment $EnvironmentName -NotifyEmail $NotifyEmail -PlusAddressing:$PlusAddressing -ResetPasswords:$ResetPasswords -GrantExtraRole $GrantExtraRole -OnlyPersonas $OnlyPersonas
# Temporary Access Pass stage. A failure here must not cost the passwords just issued: it is captured, the passwords are still shown below, and the script fails at the end.
$tapRes = $null; $tapStageError = ''; $tapTable = @{}
if ($IssueTap) {
    try {
        $tapRes = Invoke-DemoPersonaTapStage -Environment $EnvironmentName -Users @($res.users) -RequestedMinutes $tapRequested -AllowPolicyChange:$AllowTapPolicyChange
        $tapTable = $tapRes.taps
        Write-Step "Persona group $(Get-DemoPersonaGroupName) ($($tapRes.group.id)): $(if ($tapRes.group.created) { 'created' } else { 'found' }); $($tapRes.group.added) member(s) added, $($tapRes.group.total) persona(s) in scope."
        if ($tapRes.policyChanged) { Write-Step "Tenant Temporary Access Pass policy changed ($($tapRes.plan.changedFields -join ', ')); the original values are recorded in the Entra manifest and restored at teardown." }
    }
    catch { $tapStageError = Hide-Secrets $_.Exception.Message; Write-Warn "Temporary Access Pass step failed: $tapStageError" }
}
$consoleShown = $false; $mailFailed = $false
try {
    $issued = @($res.users | Where-Object { $_.passwordIssued })
    if ($issued.Count -gt 0) {
        [Console]::Out.WriteLine('One-time passwords (shown once; they are not stored anywhere unless -IncludeSmokeClient):')
        $shown = $true
        foreach ($u in $issued) { if (-not (Write-OneTimeSecret -Label $u.upn -Secret $res.passwords[$u.upn])) { $shown = $false; break } }
        $consoleShown = $shown
        if (-not $shown) { Write-Warn 'Output is redirected or this is a CI session: the passwords were NOT shown. Re-run in an interactive window with -ResetPasswords to issue new ones.' }
    }
    else { Write-Step 'No new password was issued (all users already existed). Use -ResetPasswords to issue new ones.' }
    $tapCount = $tapTable.Count
    if ($tapCount -gt 0) {
        [Console]::Out.WriteLine('Temporary Access Passes (multi-use until the time shown, UTC; shown once; not stored anywhere unless -IncludeSmokeClient):')
        $shownTap = $true
        foreach ($u in @($res.users)) {
            if (-not $tapTable.ContainsKey($u.upn)) { continue }
            $until = try { (ConvertTo-DateTimeOffset ([string]$tapTable[$u.upn].expiresUtc)).UtcDateTime.ToString('yyyy-MM-dd HH:mm', [System.Globalization.CultureInfo]::InvariantCulture) } catch { '?' }
            if (-not (Write-OneTimeSecret -Label "$($u.upn) [until $until]" -Secret $tapTable[$u.upn].tap)) { $shownTap = $false; break }
        }
        if ($shownTap) { $consoleShown = $true }
        else { Write-Warn 'Output is redirected or this is a CI session: the Temporary Access Passes were NOT shown. Re-run in an interactive window with -IssueTap (it replaces every pass) or use -MailCredentials.' }
    }
    if ($IncludeSmokeClient -and ($issued.Count -gt 0 -or $tapCount -gt 0)) {
        $path = Save-DemoCredentialFile -Environment $EnvironmentName -PasswordsByUpn $res.passwords -TapsByUpn $tapTable
        Write-Step "Operator-only DPAPI file written: $path (outside the repo; removed by Remove-EntraObjects.ps1)$(if ($tapCount -gt 0) { '. It holds the Temporary Access Passes and their expiry: Run-Scenarios.ps1 -AutoSignIn signs the personas in with them, unattended' })."
    }
    if ($MailCredentials) {
        if ($issued.Count -gt 0 -or $tapCount -gt 0) {
            Write-Step "Sending the credentials e-mail for $(@($res.users | Where-Object { $_.passwordIssued -or $tapTable.ContainsKey($_.upn) }).Count) user(s) to $mailRecipient through ACS $($mailSettings.host) (the body is never printed)."
            $mail = Invoke-DemoCredentialMail -Environment $EnvironmentName -To $mailRecipient -Users @($res.users) -Passwords $res.passwords -Settings $mailSettings -Taps $tapTable
            if ($mail.ok) { Write-Step "Credentials e-mail: $($mail.detail) The mail holds $(if ($tapCount -gt 0) { 'Temporary Access Passes and passwords' } else { 'passwords' }) in clear text: delete it after use." }
            else {
                $mailFailed = $true
                Write-Warn "Credentials e-mail NOT sent or not confirmed (status $($mail.status)): $($mail.detail)"
                if ($consoleShown) { Write-Warn 'The passwords and passes shown above on the console are your fallback: copy them now.' }
                else { Write-Warn 'The passwords were NOT shown on the console either, so they are not available: re-run in an interactive window with -ResetPasswords (and -MailCredentials once the cause above is fixed).' }
            }
        }
        else { Write-Step 'No password or Temporary Access Pass was issued, so no credentials e-mail was sent. Use -ResetPasswords or -IssueTap together with -MailCredentials to issue and mail new ones.' }
    }
}
finally { $res.passwords.Clear(); $tapTable.Clear() }
Write-Step "$(@($res.users).Count) persona users ready."
$tapFailedNow = @(if ($tapRes) { @($tapRes.failed) })   # the outer @() is required: an if-expression that yields an empty array unrolls to $null, and .Count on $null throws under Set-StrictMode
foreach ($f in $tapFailedNow) { Write-Warn "No Temporary Access Pass for $($f.upn): $($f.error)" }
if ($tapStageError -or $tapFailedNow.Count -gt 0) { throw "The persona users are ready, but the Temporary Access Pass step did not complete ($(if ($tapStageError) { $tapStageError } else { "$($tapFailedNow.Count) persona(s) without a pass: see the warnings above" })). Fix the cause and run again with -IssueTap (it replaces every pass)." }
if ($mailFailed) { throw 'The persona users are ready, but the credentials e-mail was not sent or not confirmed (see the warnings above).' }
return @($res.users | ForEach-Object { @{ upn = $_.upn; oid = $_.oid; created = $_.created } })
