#requires -Version 7.0
<#
.SYNOPSIS
    Fake tenant settings for the PowerShell test suites. Dot-source this file BEFORE any library that reads the settings, then call Set-DemoTestSettings.
.DESCRIPTION
    The scripts read AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID, DEMO_TENANT_DOMAIN and NOTIFY_EMAIL through Demo/scripts/identity/DemoSettings.ps1. A test suite must not depend
    on what the developer's own environment holds, so every suite assigns these clearly fake values itself (reserved example domain, all-zero GUID prefixes) and clears
    AZURE_ENV_NAME so no `.azure/<env>/.env` file of the developer is read. Suites that check a live estate (for example Test-OpsRunnerIsolation.ps1) do not use this helper.
#>
Set-StrictMode -Version Latest

$script:DemoTestSettingValues = [ordered]@{
    AZURE_TENANT_ID       = '00000000-0000-4000-8000-0000000000a1'
    AZURE_SUBSCRIPTION_ID = '00000000-0000-4000-8000-0000000000a2'
    DEMO_TENANT_DOMAIN    = 'sandbox-tenant.onmicrosoft.com'
    NOTIFY_EMAIL          = 'admin@example.test'
}

function Set-DemoTestSettings {
    <# Assigns the fake values unconditionally (a value the developer exported is overwritten for this process) and clears AZURE_ENV_NAME. #>
    foreach ($k in $script:DemoTestSettingValues.Keys) { [Environment]::SetEnvironmentVariable($k, [string]$script:DemoTestSettingValues[$k]) }
    [Environment]::SetEnvironmentVariable('AZURE_ENV_NAME', $null)
}
