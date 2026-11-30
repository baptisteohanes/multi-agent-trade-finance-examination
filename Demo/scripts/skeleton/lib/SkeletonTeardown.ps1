#requires -Version 7.0
<#
.SYNOPSIS
    Teardown rehearsal of the walking skeleton (Gate GS check 7 / GS-07) and the safety-net cleanup. Dot-source after SkeletonCommon.ps1 and SkeletonClient.ps1.
.DESCRIPTION
    Invoke-SkelTeardown: removes the skeleton client job, runs `azd down --force --purge` (hooks predown and postdown: group delete with retry, APIM and Key Vault and Cognitive Services purge,
    Entra removal by recorded object IDs, flag reset, verify-teardown), then runs the STANDALONE Entra removal (`Remove-EntraObjects.ps1`, idempotent, marker discovery) and
    `verify-teardown.ps1 -Expect Gone` again, and records what the rehearsal must teach (does the evidence immutability policy block the group delete, does the APIM purge work, how many delete
    attempts the delegated subnets needed). Nothing is read from an English or French message: exit codes, JSON files and our own fixed strings only.
    Invoke-SkelCleanup: the safety net after an aborted run (job, throwaway agent B, temporary role, kill switch back to running).
#>
Set-StrictMode -Version Latest

function Get-DeleteAttemptsFromLog {
    <# Pure. The number of group delete attempts the postdown hook reports ("Resource group <rg> : <status> after N delete attempt(s)"; our own fixed string), or $null. #>
    param([string[]]$Lines)
    foreach ($l in @($Lines)) { $m = [regex]::Match([string]$l, 'after (\d+) delete attempt'); if ($m.Success) { return [int]$m.Groups[1].Value } }
    return $null
}

function Get-VerifyTeardownSubChecks {
    <# Pure. `Report` = out of verify-teardown (rows { id, item, title, status, detail } and summary). One sub-check per row that is not skipped or info, plus the summary. #>
    param($Report)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    if (-not $Report) { return @(New-SubCheck -Name 'verify-teardown report' -Status 'blocked' -Detail 'no verify-teardown.json') }
    foreach ($r in @(Get-Prop $Report 'rows' @())) {
        $st = [string](Get-Prop $r 'status' '')
        if ($st -in 'skipped', 'info') { continue }
        $subs.Add((New-SubCheck -Name "verify-teardown $(Get-Prop $r 'item' '-'): $(Get-Prop $r 'title' '')" -Status $(if ($st -eq 'pass') { 'pass' } elseif ($st -eq 'warn') { 'info' } else { 'fail' }) -Detail ([string](Get-Prop $r 'detail' ''))))
    }
    $sum = Get-Prop $Report 'summary'
    $subs.Add((New-SubCheck -Name 'verify-teardown summary: no failing check' -Status $(if ([int](Get-Prop $sum 'fail' 1) -eq 0 -and (Get-Prop $Report 'ok' $false)) { 'pass' } else { 'fail' }) -Detail "pass $(Get-Prop $sum 'pass' '?'), fail $(Get-Prop $sum 'fail' '?'), warn $(Get-Prop $sum 'warn' '?'), skipped $(Get-Prop $sum 'skipped' '?')"))
    return @($subs)
}

function Get-SkelAgentDeleteSubCheck {
    <# Pure (DEV-032). The predown hook records `.azure/<env>/agents-deleted.json`. pass: every demo agent of every project was deleted before the purge. info (never a fail of the teardown): the record is missing or reports a failure;
       the next Deploy-Agents run checks each stored agent's identity and re-creates it, so a same-named account cannot hand out a stale agent silently. #>
    param($Record)
    $name = 'predown deleted every demo Foundry agent (all versions, every project) before the account was purged'
    if (-not $Record) { return (New-SubCheck -Name $name -Status 'info' -Detail 'no .azure/<env>/agents-deleted.json record (predown did not run the agent deletion, or azd down was started with -SkipAgentDelete)') }
    $failed = [int](Get-Prop $Record 'failed' 0); $deleted = [int](Get-Prop $Record 'deleted' 0)
    if ([string](Get-Prop $Record 'status' '') -eq 'failed' -or $failed -gt 0) { return (New-SubCheck -Name $name -Status 'info' -Detail "the deletion reported a failure (failed $failed, $(Get-Prop $Record 'error' '')); stale agents are re-created by the next Deploy-Agents run (identity check)") }
    return (New-SubCheck -Name $name -Status 'pass' -Detail "deleted $deleted agent(s); projects: $(@(Get-Prop $Record 'projects' @()).Count)" -Evidence @{ deleted = $deleted })
}

function Get-SkelAgentIdentityResidueSubCheck {
    <# Pure (DEV-035). Foundry-created Entra Agent ID objects that remain after the teardown are REPORTED (info) with their exact IDs: the project decision is that the tenant administrator deletes them, so they never fail GS-07. #>
    param($Report)
    $items = @(Get-Prop $Report 'agentIdentityResidue' @())
    if ($items.Count -eq 0) { return $null }
    return (New-SubCheck -Name 'Foundry-created Entra Agent ID objects remain (tenant administrator action, not a teardown failure)' -Status 'info' -Detail "$($items.Count) object(s): $(($items | ForEach-Object { "$($_.role) $($_.kind) $($_.id)" }) -join '; ')" -Evidence @{ objects = @($items | ForEach-Object { @{ role = $_.role; kind = $_.kind; id = $_.id; appId = $_.appId; displayName = $_.displayName } }); adminSteps = @(Get-Prop $Report 'adminSteps' @()) })
}

function Invoke-SkelTeardown {
    param([Parameter(Mandatory)][string]$Environment)
    $subs = [System.Collections.Generic.List[hashtable]]::new(); $ev = [ordered]@{ environment = $Environment; startedUtc = (Get-SkelStamp) }
    $rg = Get-DemoResourceGroup -Environment $Environment
    Assert-SkelNotPolicyProbeGroup -ResourceGroup $rg -Action 'teardown'   # DEV-004: the standing APIM policy probe group must survive every teardown; this one only ever acts on the environment's own group
    $manifest = Read-EntraManifest -Environment $Environment
    $ev.recordedEntraObjects = @(@($manifest.entries) | Where-Object { $_.kind -ne 'appRoleAssignment' }).Count
    try { $ev.clientJobRemoved = [bool](Remove-SkelClientJob -Environment $Environment) } catch { $ev.clientJobRemoved = $false }
    $subs.Add((New-SubCheck -Name 'skeleton client job removed before the teardown' -Status $(if ($ev.clientJobRemoved) { 'pass' } else { 'info' }) -Detail "removed: $($ev.clientJobRemoved) (it is deleted with the resource group in any case)"))

    $down = Invoke-SkelNative -File 'azd' -Arguments @('down', '--force', '--purge', '--environment', $Environment, '--no-prompt') -LogName 'azd-down' -WorkingDirectory (Get-DemoRoot)
    $ev.azdDownExit = $down.ExitCode; $ev.azdDownMinutes = (Format-Inv ($down.Seconds / 60) '0.0')
    # DEMO_WARM goes back to false in the azd environment (postdown does it; this is the belt and braces of the earlier-revision decision: GS-05 no longer restores it, the estate stays warm until here)
    if ($down.ExitCode -eq 0) { try { Set-AzdEnvValue -Name 'DEMO_WARM' -Value 'false' -Environment $Environment; $ev.demoWarmReset = 'false' } catch { $ev.demoWarmReset = "not written: $(Hide-Secrets $_.Exception.Message)" } }
    $ev.deleteAttempts = Get-DeleteAttemptsFromLog -Lines $down.Lines
    $subs.Add((New-SubCheck -Name 'azd down --force --purge (predown and postdown hooks included) completed' -Status $(if ($down.ExitCode -eq 0) { 'pass' } else { 'fail' }) -Detail "exit $($down.ExitCode) after $($ev.azdDownMinutes) minutes; group delete attempts reported by postdown: $($ev.deleteAttempts)"))
    $gone = -not (Get-DemoResourceGroupExists -Name $rg)
    $subs.Add((New-SubCheck -Name "resource group $rg is gone" -Status $(if ($gone) { 'pass' } else { 'fail' }) -Detail "exists: $(-not $gone)"))
    $ev.immutabilityBlockedGroupDelete = $(if ($null -eq $ev.deleteAttempts) { 'unknown (no attempt count in the postdown log)' } elseif ($gone -and $ev.deleteAttempts -le 1) { $false } else { 'possible: more than one delete attempt was needed; read out/logs/azd-down.log (delegated subnets also cause retries)' })
    $subs.Add((New-SubCheck -Name 'recorded: the unlocked evidence immutability policy did not block the group delete' -Status 'info' -Detail "$($ev.immutabilityBlockedGroupDelete)"))

    $rep = $null
    try { $rep = & (Join-Path (Get-DemoRoot) 'scripts/entra/Remove-EntraObjects.ps1') -EnvironmentName $Environment -UseMarkerDiscovery -Confirm:$false; $ok = $true } catch { $ok = $false; $err = Hide-Secrets $_.Exception.Message }
    $ev.entraRemoval = if ($rep) { @{ removed = $rep.removed; softDeleted = $rep.softDeleted; absent = $rep.absent; failed = $rep.failed; hardDeleted = $rep.hardDeleted; residue = @($rep.residue).Count; ok = $rep.ok } } else { $null }
    $subs.Add((New-SubCheck -Name 'standalone Entra removal by recorded object IDs (idempotent; marker discovery on) finished without a failure and left no residue' -Status $(if ($ok -and $rep -and [int]$rep.failed -eq 0 -and $rep.ok) { 'pass' } else { 'fail' }) -Detail $(if ($ok -and $rep) { "removed $($rep.removed), already in deletedItems $($rep.softDeleted), confirmed absent $($rep.absent), permanently deleted $($rep.hardDeleted), residue $(@($rep.residue).Count)" } elseif ($ok) { 'no report returned' } else { $err })))
    $residue = @(Get-EntraResidue -Environment $Environment)
    $subs.Add((New-SubCheck -Name 'T7: zero recorded or marker-tagged Entra objects left, live or in deletedItems' -Status $(if ($residue.Count -eq 0) { 'pass' } else { 'fail' }) -Detail "residue: $($residue.Count) ($(@($residue | ForEach-Object { "$($_.kind)/$($_.where)" }) -join ', '))" -Evidence @{ recorded = $ev.recordedEntraObjects }))

    & (Join-Path (Get-DemoRoot) 'scripts/hooks/verify-teardown.ps1') -EnvironmentName $Environment -Expect Gone | Out-Null
    $ev.verifyExit = $LASTEXITCODE
    $vt = Read-SkelJson -Path (Join-Path (Get-AzdEnvDir $Environment) 'verify-teardown.json')
    foreach ($s in (Get-VerifyTeardownSubChecks -Report $vt)) { $subs.Add($s) }
    $idSub = Get-SkelAgentIdentityResidueSubCheck -Report $vt
    if ($idSub) { $subs.Add($idSub); $ev.agentIdentityResidue = $idSub.evidence }
    $subs.Add((Get-SkelAgentDeleteSubCheck -Record (Read-SkelJson -Path (Join-Path (Get-AzdEnvDir $Environment) 'agents-deleted.json'))))
    $ev.finishedUtc = Get-SkelStamp
    $null = Write-SkelEvidence -Name 'teardown' -Object $ev
    return (Write-CheckResult -Id 'GS-07' -SubChecks @($subs) -Owner 'developer (hooks) or iac-author (resources that block deletion)' -Evidence $ev -Limitations @(
        'After this check no estate exists: a failure here is fixed by re-running only the Teardown phase (every step is idempotent).'))
}

function Invoke-SkelCleanup {
    <# Safety net after an aborted run: job, throwaway agent B, temporary Tools.Extraction, kill switch back to running. Every step is best effort and reports. Needs the estate to exist. #>
    param([Parameter(Mandatory)][string]$Environment)
    $out = [ordered]@{}
    $rg = Get-DemoResourceGroup -Environment $Environment
    if (-not (Get-DemoResourceGroupExists -Name $rg)) { return @{ note = "resource group $rg does not exist: nothing to clean" } }
    $out.revokeB = try { Revoke-SkelBRole -Environment $Environment } catch { @{ error = (Hide-Secrets $_.Exception.Message) } }
    $out.removeDataRoles = try {   # the temporary GS-09 data roles of the caller (harness-named assignments only; an assignment that is already gone is fine)
        $pl = Get-SkelDataRolePlan -Principal (Get-DemoOperator) -ResourceGroup $rg -StorageAccount ([string](Get-EnvValue -Name 'STORAGE_DATA_ACCOUNT' -Default '')) -KeyVaultUri ([string](Get-EnvValue -Name 'KEY_VAULT_URI' -Default ''))
        @(Remove-SkelDataRoles -Plan $pl)
    } catch { @{ error = (Hide-Secrets $_.Exception.Message) } }
    $out.removeB = try { Invoke-SkelBTool -Command 'remove-b' -Environment $Environment -Variant 'norole' } catch { @{ error = (Hide-Secrets $_.Exception.Message) } }
    $out.removeC = try { Invoke-SkelBTool -Command 'remove-b' -Environment $Environment -Variant 'role' } catch { @{ error = (Hide-Secrets $_.Exception.Message) } }
    $out.killSwitch = try {
        $null = Initialize-SkelClientJob -Environment $Environment
        $r = Restore-SkelKillSwitch -Environment $Environment   # DEV-078: retried, verified by an ARM read of the named value (no Log Analytics), the operator ARM write as the last resort
        @{ status = $(if ($r.ok) { 'ok' } else { 'FAILED: tf-ks-extraction may still be stopped' }); after = $r.finalValue; method = $r.method; attempts = $r.attempts; detail = $r.detail }
    } catch { @{ error = (Hide-Secrets $_.Exception.Message) } }
    $out.clientJobRemoved = try { Remove-SkelClientJob -Environment $Environment } catch { $false }
    return $out
}
