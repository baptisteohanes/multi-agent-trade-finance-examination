#requires -Version 7.0
<#
.SYNOPSIS
    sync-user-directory: writes dir.user_directory (the 11 persona users, roles, notify address) through the ops-runner job.
.DESCRIPTION
    Reads each recorded persona user's object ID, UPN and `otherMails` from Entra on THIS machine (the job holds no Graph permission) and passes only non-secret identifiers, role values and the
    notify address to the job. Run New-EntraUsers.ps1 first (it records the users in the Entra manifest).
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName,
    [switch]$AllowMissingNotify,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot '../hooks/lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot 'lib/SeedCommon.ps1')

$h = Initialize-Hook -Hook 'sync-user-directory' -Environment $EnvironmentName
return (Invoke-SyncUserDirectory -Environment $h.Environment -AllowMissingNotify:$AllowMissingNotify -PlanOnly:$PlanOnly)
