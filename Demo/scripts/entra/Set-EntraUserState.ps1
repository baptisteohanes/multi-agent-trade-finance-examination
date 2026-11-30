#requires -Version 7.0
<#
.SYNOPSIS
    Switches the eleven CS22 demo persona accounts on or off between demonstrations (`accountEnabled`), by recorded object ID only.
.EXAMPLE
    ./Set-EntraUserState.ps1 -EnvironmentName dev -Disable
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$EnvironmentName,
    [Parameter(Mandatory, ParameterSetName = 'Enable')][switch]$Enable,
    [Parameter(Mandatory, ParameterSetName = 'Disable')][switch]$Disable
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/EntraCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraApps.ps1')
. (Join-Path $PSScriptRoot 'lib/EntraUsers.ps1')
$null = Assert-EnvironmentName $EnvironmentName
$null = Connect-DemoContext
$n = Set-DemoUserEnabled -Environment $EnvironmentName -Enabled ([bool]$Enable)
Write-Step "accountEnabled=$([bool]$Enable) set on $n recorded demo user(s)."
