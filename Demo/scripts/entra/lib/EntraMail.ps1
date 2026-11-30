#requires -Version 7.0
<#
.SYNOPSIS
    Credentials e-mail for the persona users (project decision with explicit risk acceptance). Dot-source after EntraCommon.ps1, EntraApps.ps1 and EntraUsers.ps1.
.DESCRIPTION
    Sends ONE HTML + plain-text message through the demo's Azure Communication Services Email resource (Demo/infra/modules/messaging/communication.bicep; azd outputs ACS_ENDPOINT and
    ACS_SENDER_ADDRESS, plus SERVICE_WORKBENCH_URI) with the Entra token of the current `az` context (deployer service principal or interactive user), audience
    https://communication.azure.com: `POST {endpoint}/emails:send?api-version=2023-03-31`, then polls `/emails/operations/{id}` until Succeeded or Failed. No connection string, no key.

    This deliberately supersedes review condition / decision D18 for the demo only: the passwords of the users created or reset in this run are mailed in clear text to the admin mailbox
    (docs/architecture/security-posture.md section 4, deviations O8). Secret hygiene still holds for everything else:
      * the body is built in memory, handed to the REST wrapper and dropped; it is never written to a PowerShell stream, a log, a transcript, an evidence file or the azd environment;
      * every message this file prints is free of the body (counts, host names, status and operation id only);
      * a failed send never throws a password and never clears the caller's table: the caller keeps the console output as the fallback.
    This file never grants a role. A 401 or 403 is reported with the role the operator needs on the ACS resource.
    an earlier revision: the same message also carries the persona Temporary Access Passes (EntraTap.ps1) and their expiry when -Taps is given; the same hygiene rules apply to them.
#>
Set-StrictMode -Version Latest

$script:AcsEmailApiVersion = '2023-03-31'
$script:AcsEmailResource = 'https://communication.azure.com'

function Read-DemoAzdValues {
    <# `azd env get-values -e <env>` as a hashtable (non-secret outputs only), or $null when azd is missing or the environment is unknown. A function so the tests can replace it. #>
    param([Parameter(Mandatory)][string]$Environment)
    if (-not (Get-Command azd -ErrorAction SilentlyContinue)) { return $null }
    # DEV-108: azd finds the project (azure.yaml) from the CURRENT folder; run it from the Demo/ project root so the script works from any folder.
    $lines = $null; $exit = 0
    Push-Location -LiteralPath (Get-DemoRoot)
    try { $lines = & azd env get-values -e $Environment 2>$null; $exit = $LASTEXITCODE } finally { Pop-Location }
    if ($exit -ne 0) { return $null }
    $vals = @{}
    foreach ($l in @($lines)) {
        if ($l -match '^([A-Z][A-Z0-9_]*)=(.*)$') {
            $k = $Matches[1]; $v = $Matches[2]
            if ($v.StartsWith('"')) { try { $v = $v | ConvertFrom-Json } catch { $v = $v.Trim('"') } }
            $vals[$k] = [string]$v
        }
    }
    return $vals
}

function Get-DemoMailSettings {
    <#
    .SYNOPSIS The ACS Email endpoint, the sender address and the workbench URL of an environment, from the azd outputs (ACS_ENDPOINT, ACS_SENDER_ADDRESS, SERVICE_WORKBENCH_URI).
    .NOTES    Process environment values are used only when `AZURE_ENV_NAME` names the same environment (never another environment's stale values). Throws when the ACS values are missing or malformed.
    #>
    param([Parameter(Mandatory)][string]$Environment)
    $vals = @{}
    $fromAzd = Read-DemoAzdValues -Environment $Environment
    if ($fromAzd) { $vals = $fromAzd }
    foreach ($k in 'ACS_ENDPOINT', 'ACS_SENDER_ADDRESS', 'SERVICE_WORKBENCH_URI') {
        if (-not $vals.ContainsKey($k) -or [string]::IsNullOrWhiteSpace([string]$vals[$k])) {
            if ($env:AZURE_ENV_NAME -eq $Environment) { $e = [Environment]::GetEnvironmentVariable($k); if ($e) { $vals[$k] = $e } }
        }
    }
    $ep = ([string](Get-Prop $vals 'ACS_ENDPOINT' '')).Trim().TrimEnd('/')
    $sender = ([string](Get-Prop $vals 'ACS_SENDER_ADDRESS' '')).Trim()
    if (-not $ep -or -not $sender) { throw "The azd environment '$Environment' has no ACS_ENDPOINT or ACS_SENDER_ADDRESS (outputs of Demo/infra/main.bicep): provision first, then run this script again, or leave out -MailCredentials." }
    if ($ep -notmatch '^(?i)https://[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*\.communication\.azure\.com$') { throw "ACS_ENDPOINT '$ep' is not an Azure Communication Services endpoint (https://<name>.<region>.communication.azure.com); the Entra token is never sent anywhere else." }
    if (-not (Test-NotifyAddress $sender)) { throw "ACS_SENDER_ADDRESS '$sender' is not an e-mail address." }
    $wb = ([string](Get-Prop $vals 'SERVICE_WORKBENCH_URI' '')).Trim()
    if ($wb -and $wb -notmatch '^(?i)https://[^\s<>"]+$') { $wb = '' }
    return @{ endpoint = $ep; sender = $sender; workbenchUrl = $wb; host = ([uri]$ep).Host }
}

function New-DemoCredentialMail {
    <#
    .SYNOPSIS Builds the credentials message (subject, plain text, HTML) in memory for the users that were issued a password OR a Temporary Access Pass in this run. Returns @{ subject; plainText; html; count }.
    .NOTES    The result holds the passwords and TAPs: the caller sends it and drops it. Nothing here prints, logs or stores it. `count` is 0 when no user holds a new password or TAP.
              With -Taps the table gains the TAP and its expiry and the sign-in steps are the TAP steps (no authenticator registration); without it the text is the password text.
    #>
    param(
        [Parameter(Mandatory)][string]$Environment,
        [string]$WorkbenchUrl,
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Users,
        [Parameter(Mandatory)][AllowEmptyCollection()][hashtable]$Passwords,
        [AllowEmptyCollection()][hashtable]$Taps = @{}
    )
    $enc = { param($s) [System.Net.WebUtility]::HtmlEncode([string]$s) }
    $personas = @{}; foreach ($p in (Get-DemoPersonas)) { $personas[$p.short] = $p }
    $rows = [System.Collections.Generic.List[object]]::new()
    foreach ($u in @($Users)) {
        $upn = [string]$u.upn
        $hasPw = ([bool](Get-Prop $u 'passwordIssued' $false)) -and $Passwords.ContainsKey($upn)
        $hasTap = $Taps.ContainsKey($upn)
        if (-not $hasPw -and -not $hasTap) { continue }
        $short = if ($upn -match '^tf\.([^@]+)@') { $Matches[1] } else { '' }
        $p = $personas[$short]
        $until = ''
        if ($hasTap) { try { $until = (ConvertTo-DateTimeOffset ([string](Get-Prop $Taps[$upn] 'expiresUtc' ''))).UtcDateTime.ToString('yyyy-MM-dd HH:mm', [System.Globalization.CultureInfo]::InvariantCulture) + ' UTC' } catch { $until = '(see the console)' } }
        $rows.Add(@{ upn = $upn; persona = $(if ($p) { $p.displayName } else { $short }); roles = $(if ($p) { ($p.roles -join ', ') } else { '' })
            password = $(if ($hasPw) { [string]$Passwords[$upn] } else { '(unchanged, not re-issued)' }); tap = $(if ($hasTap) { [string](Get-Prop $Taps[$upn] 'tap' '') } else { '' }); tapUntil = $until })
    }
    $anyTap = @($rows | Where-Object { $_.tap }).Count -gt 0
    $dash = [string][char]0x2013
    $subject = "CS22 demo $dash persona accounts ($Environment)"
    $url = if ($WorkbenchUrl) { $WorkbenchUrl } else { '(not in the azd environment yet: see Demo/docs/runbook/deploy.md, step 5)' }

    if ($anyTap) {
        $steps = @(
            'Open the workbench address above and sign in as tf.<short>@<tenant domain>.',
            'When the sign-in asks for a password or for verification, choose "Use a Temporary Access Pass instead" (under "Other ways to sign in" or "Sign-in options") and enter the pass from the table. The pass satisfies the tenant MFA requirement: nothing is registered and no authenticator is involved.',
            'The pass is multi-use until the date in the table. Every gate signature, stop and re-arm opens a fresh sign-in pop-up (prompt=login): enter the same pass again there.',
            'Use a separate private browser window or browser profile for each persona, and sign out when you are done.'
        )
        $intro = 'The tenant requires MFA and blocks the registration of authentication methods, so the personas sign in with a Temporary Access Pass (TAP) instead of an authenticator: no registration and no MFA prompt to answer. Sign in once per persona like this:'
        $handling = 'This message contains Temporary Access Passes (and, for new accounts, passwords) in clear text (accepted demo risk, project decisions). A TAP is a multi-use credential valid until the date shown: delete this message from the mailbox, including Deleted Items, as soon as the values are in your password manager. Running New-EntraUsers.ps1 -IssueTap again replaces every pass. The accounts hold low-privilege workbench roles only (no Azure RBAC, no directory role) and are removed with the environment teardown.'
        $heading = 'Signing in with the Temporary Access Pass (Demo/docs/runbook/deploy.md, step 6)'
    }
    else {
        $steps = @(
            'Open the workbench address above and sign in as tf.<short>@<tenant domain> with the password from the table.',
            'Complete the registration prompt with an authenticator method you control (an authenticator app on one phone can hold all 11 accounts).',
            'Write down which device holds which user, in your own notes and not in the repository.',
            'Sign out.'
        )
        $intro = 'The tenant requires MFA, and a brand-new user is asked to register a method at the first interactive sign-in (the password flow alone is refused with AADSTS50079, and no script can complete the registration). Do this once per user, in a separate private browser window or browser profile each time:'
        $handling = 'This message contains passwords in clear text (accepted demo risk, project decision). Delete it from the mailbox, including Deleted Items, as soon as the passwords are in your password manager. The accounts hold low-privilege workbench roles only (no Azure RBAC, no directory role) and are removed with the environment teardown.'
        $heading = 'First sign-in and MFA registration (Demo/docs/runbook/deploy.md, step 6)'
    }

    $t = [System.Text.StringBuilder]::new()
    [void]$t.AppendLine("CS22 demo persona accounts, environment: $Environment")
    [void]$t.AppendLine("Workbench: $url")
    [void]$t.AppendLine("Accounts created or re-issued in this run: $($rows.Count) of $(@($Users).Count)")
    [void]$t.AppendLine('')
    foreach ($r in $rows) {
        [void]$t.AppendLine("UPN: $($r.upn)`n  Persona: $($r.persona)`n  App roles: $($r.roles)`n  Password: $($r.password)")
        if ($r.tap) { [void]$t.AppendLine("  Temporary Access Pass: $($r.tap)`n  Valid until: $($r.tapUntil)") }
    }
    [void]$t.AppendLine('')
    [void]$t.AppendLine($heading)
    [void]$t.AppendLine($intro)
    $i = 1; foreach ($s in $steps) { [void]$t.AppendLine("$i. $s"); $i++ }
    [void]$t.AppendLine('')
    [void]$t.AppendLine($handling)

    $h = [System.Text.StringBuilder]::new()
    [void]$h.Append('<html><body style="font-family:Segoe UI,Arial,sans-serif;font-size:14px">')
    [void]$h.Append("<h2>CS22 demo persona accounts</h2><p>Environment: <b>$(& $enc $Environment)</b><br/>Workbench: $(& $enc $url)<br/>Accounts created or re-issued in this run: $($rows.Count) of $(@($Users).Count)</p>")
    $tapHead = if ($anyTap) { '<th align="left">Temporary Access Pass</th><th align="left">Valid until</th>' } else { '' }
    [void]$h.Append("<table style=""border-collapse:collapse"" cellpadding=""6"" border=""1""><tr><th align=""left"">UPN</th><th align=""left"">Persona</th><th align=""left"">App roles</th><th align=""left"">Password</th>$tapHead</tr>")
    foreach ($r in $rows) {
        $tapCells = if ($anyTap) { "<td style=""font-family:Consolas,monospace"">$(& $enc $r.tap)</td><td>$(& $enc $r.tapUntil)</td>" } else { '' }
        [void]$h.Append("<tr><td>$(& $enc $r.upn)</td><td>$(& $enc $r.persona)</td><td>$(& $enc $r.roles)</td><td style=""font-family:Consolas,monospace"">$(& $enc $r.password)</td>$tapCells</tr>")
    }
    [void]$h.Append('</table>')
    $headTitle = $heading.Substring(0, $heading.IndexOf(' ('))
    [void]$h.Append("<h3>$(& $enc $headTitle)</h3><p>$(& $enc $intro)</p><ol>")
    foreach ($s in $steps) { [void]$h.Append("<li>$(& $enc $s)</li>") }
    [void]$h.Append("</ol><p><i>Source: Demo/docs/runbook/deploy.md, step 6.</i></p><p><b>$(& $enc $handling)</b></p></body></html>")

    return @{ subject = $subject; plainText = $t.ToString(); html = $h.ToString(); count = $rows.Count }
}

function Get-DemoMailPermissionHelp {
    param([Parameter(Mandatory)][string]$HostName, [int]$Status)
    return "HTTP $Status from Azure Communication Services ($HostName): the signed-in identity is not allowed to send through this resource. It needs the role 'Communication and Email Service Owner' (or Contributor, Owner, or the custom role tf-acs-email-sender, proven by probe PR-07) assigned on the ACS resource of this environment. This script never grants roles: ask a subscription Owner, or have the IaC author add the assignment to Demo/infra (a role assignment on the ACS resource for the operator or deployer principal), then run it again. Role assignments can take a few minutes to take effect."
}

function Send-DemoMail {
    <#
    .SYNOPSIS One ACS Email send with the Entra token of the current az context, then a poll of the long-running operation until Succeeded or Failed.
    .OUTPUTS  @{ ok; status; operationId; detail } . `status` is Succeeded, Failed, Canceled, Timeout, Unverified, Denied or Error. `detail` never contains the message body.
    #>
    param(
        [Parameter(Mandatory)][hashtable]$Settings,
        [Parameter(Mandatory)][string]$To,
        [Parameter(Mandatory)][hashtable]$Message,
        [int]$PollTimeoutSeconds = 180,
        [int]$PollIntervalSeconds = 4
    )
    if (-not (Test-NotifyAddress $To)) { return @{ ok = $false; status = 'Error'; operationId = ''; detail = "Recipient '$To' is not an e-mail address." } }
    $ep = ([string]$Settings.endpoint).TrimEnd('/')
    $api = $script:AcsEmailApiVersion
    $body = @{ senderAddress = [string]$Settings.sender; content = @{ subject = $Message.subject; plainText = $Message.plainText; html = $Message.html }
        recipients = @{ to = @(@{ address = $To }) }; userEngagementTrackingDisabled = $true }
    try {
        $r = $null
        for ($try = 1; $try -le 3; $try++) {
            $r = Invoke-BearerRest -Method POST -Url "$ep/emails:send?api-version=$api" -Resource $script:AcsEmailResource -Body $body -TimeoutSec 60
            $st = [int](Get-Prop $r 'status' -1)
            if (($st -in 429, 503) -and ($try -lt 3)) {
                $d = Get-RestRetryAfterSeconds -Headers (Get-Prop $r 'headers')
                if ($d -le 0) { $d = 10 * $try }
                Start-RestBackoff -Seconds ([Math]::Min(60.0, [double]$d)); continue   # not processed: safe to send again
            }
            break
        }
    }
    finally { $body = $null }
    $st = [int](Get-Prop $r 'status' -1)
    if ($st -in 401, 403) { return @{ ok = $false; status = 'Denied'; operationId = ''; detail = (Get-DemoMailPermissionHelp -HostName $Settings.host -Status $st) } }
    if ($st -eq -1) { return @{ ok = $false; status = 'Error'; operationId = ''; detail = "The request to Azure Communication Services failed before an answer ($(Get-RestErrorText -Result $r)). The message may or may not have been sent: check the mailbox before sending again." } }
    if ($st -notin 200, 202) { return @{ ok = $false; status = 'Error'; operationId = ''; detail = "Azure Communication Services refused the message (HTTP $st): $(Get-RestErrorText -Result $r)" } }

    $opId = [string](Get-Prop (Get-Prop $r 'body') 'id' '')
    if (-not $opId) {
        $hdrs = Get-Prop $r 'headers'
        if ($hdrs) { try { foreach ($k in @($hdrs.Keys)) { if ([string]$k -ieq 'Operation-Location') { $loc = [string]@($hdrs[$k])[0]; if ($loc -match '/emails/operations/([^?/]+)') { $opId = $Matches[1] } } } } catch { $opId = '' } }
    }
    if ($opId -notmatch '^[A-Za-z0-9-]{8,64}$') { return @{ ok = $false; status = 'Unverified'; operationId = ''; detail = "ACS accepted the request (HTTP $st) but returned no operation id to poll. Check the mailbox before sending again." } }

    $deadline = (Get-Date).AddSeconds($PollTimeoutSeconds)
    $getFails = 0; $last = 'Running'
    do {
        $g = Invoke-BearerRest -Method GET -Url "$ep/emails/operations/${opId}?api-version=$api" -Resource $script:AcsEmailResource -TimeoutSec 30
        if ([int](Get-Prop $g 'status' -1) -eq 200) {
            $getFails = 0
            $last = [string](Get-Prop (Get-Prop $g 'body') 'status' 'Running')
            if ($last -eq 'Succeeded') { return @{ ok = $true; status = 'Succeeded'; operationId = $opId; detail = "ACS accepted the message and handed it off for delivery (operation $opId, status Succeeded). This is not proof that it reached the mailbox: check the inbox and the junk folder." } }
            if ($last -in 'Failed', 'Canceled') {
                $e = Get-Prop (Get-Prop $g 'body') 'error'
                $txt = if ($e) { "$(Get-Prop $e 'code' ''): $(Get-Prop $e 'message' '')" } else { 'no error text' }
                return @{ ok = $false; status = $last; operationId = $opId; detail = "ACS reports the send operation $opId as ${last}: $(Hide-Secrets $txt)" }
            }
        }
        else {
            $getFails++
            if ($getFails -ge 3) { return @{ ok = $false; status = 'Unverified'; operationId = $opId; detail = "The status of operation $opId could not be read (HTTP $(Get-Prop $g 'status' -1)). Check the mailbox before sending again." } }
        }
        Start-RestBackoff -Seconds $PollIntervalSeconds
    } while ((Get-Date) -lt $deadline)
    return @{ ok = $false; status = 'Timeout'; operationId = $opId; detail = "ACS did not report a final status for operation $opId within $PollTimeoutSeconds s (last status $last). The message may still arrive: check the mailbox before sending again." }
}

function Invoke-DemoCredentialMail {
    <#
    .SYNOPSIS Builds and sends the credentials mail for the users issued a password in this run. NEVER throws and NEVER clears or alters `$Passwords`: the caller keeps its console fallback.
    .OUTPUTS  @{ ok; status; operationId; detail; count } . When no password was issued: ok = $true, status = 'NothingToSend', count = 0.
    #>
    param(
        [Parameter(Mandatory)][string]$Environment,
        [Parameter(Mandatory)][string]$To,
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Users,
        [Parameter(Mandatory)][AllowEmptyCollection()][hashtable]$Passwords,
        [Parameter(Mandatory)][hashtable]$Settings,
        [AllowEmptyCollection()][hashtable]$Taps = @{}
    )
    $msg = $null
    try {
        $msg = New-DemoCredentialMail -Environment $Environment -WorkbenchUrl ([string]$Settings.workbenchUrl) -Users $Users -Passwords $Passwords -Taps $Taps
        if ($msg.count -eq 0) { return @{ ok = $true; status = 'NothingToSend'; operationId = ''; detail = 'No password was issued in this run (and no Temporary Access Pass), so no credentials e-mail was sent.'; count = 0 } }
        $res = Send-DemoMail -Settings $Settings -To $To -Message $msg
        $res.count = $msg.count
        return $res
    }
    catch { return @{ ok = $false; status = 'Error'; operationId = ''; detail = (Hide-Secrets "Building or sending the credentials e-mail failed: $($_.Exception.Message)"); count = 0 } }
    finally { $msg = $null }
}
