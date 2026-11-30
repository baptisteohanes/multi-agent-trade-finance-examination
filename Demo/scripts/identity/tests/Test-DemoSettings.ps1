#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the settings resolver (Demo/scripts/identity/DemoSettings.ps1). No Azure call, no azd call: the azd environment is a temporary `.azure` tree.
.DESCRIPTION
    Covers: the process environment wins over the azd environment file; fallback to `.azure/<AZURE_ENV_NAME>/.env`; fallback to `defaultEnvironment` of `.azure/config.json`; missing, malformed and placeholder
    values are refused; the message names the `azd env set` command; every missing name is reported in one message; no value ever appears in a thrown text; and the lazy `$script:DemoConst` / `$script:Const` members
    of the Entra and probe libraries resolve through the same settings.
    Run:  pwsh -NoProfile -File Demo/scripts/identity/tests/Test-DemoSettings.ps1
#>
Set-StrictMode -Version Latest
$idRoot = Split-Path -Parent $PSScriptRoot
$scriptsRoot = Split-Path -Parent $idRoot
. (Join-Path $scriptsRoot 'testing/DemoTestSettings.ps1')
. (Join-Path $idRoot 'DemoSettings.ps1')
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }

$names = Get-DemoSettingNames
$saved = @{}; foreach ($k in ($names + 'AZURE_ENV_NAME')) { $saved[$k] = [Environment]::GetEnvironmentVariable($k) }
function Clear-All { foreach ($k in ($names + 'AZURE_ENV_NAME')) { [Environment]::SetEnvironmentVariable($k, $null) } }
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-settings-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path (Join-Path $tmp '.azure/envone') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $tmp '.azure/envtwo') | Out-Null
$script:DemoSettingsRoot = $tmp

$T1 = '00000000-0000-4000-8000-0000000000b1'
$S1 = '00000000-0000-4000-8000-0000000000b2'
$T2 = '00000000-0000-4000-8000-0000000000c1'
try {
    Clear-All
    Set-Content -LiteralPath (Join-Path $tmp '.azure/config.json') -Value '{"version":1,"defaultEnvironment":"envone"}' -Encoding utf8
    Set-Content -LiteralPath (Join-Path $tmp '.azure/envone/.env') -Value @("AZURE_TENANT_ID=`"$T1`"", "AZURE_SUBSCRIPTION_ID=$S1", 'DEMO_TENANT_DOMAIN="one-tenant.onmicrosoft.com"', 'NOTIFY_EMAIL="ops@example.test"', 'OTHER="x"') -Encoding utf8
    Set-Content -LiteralPath (Join-Path $tmp '.azure/envtwo/.env') -Value @("AZURE_TENANT_ID=`"$T2`"") -Encoding utf8

    # ---- fallbacks ---------------------------------------------------------------------------------------------------
    Assert 'default environment from .azure/config.json is used when AZURE_ENV_NAME is unset' ((Get-DemoSetting -Name AZURE_TENANT_ID -Required) -eq $T1)
    Assert 'unquoted KEY=value lines are read' ((Get-DemoSetting -Name AZURE_SUBSCRIPTION_ID -Required) -eq $S1)
    Assert 'domain and mailbox are read from the file' (((Get-DemoSetting -Name DEMO_TENANT_DOMAIN -Required) -eq 'one-tenant.onmicrosoft.com') -and ((Get-DemoSetting -Name NOTIFY_EMAIL -Required) -eq 'ops@example.test'))
    $env:AZURE_ENV_NAME = 'envtwo'
    Assert 'AZURE_ENV_NAME selects the azd environment file' ((Get-DemoSetting -Name AZURE_TENANT_ID -Required) -eq $T2)
    Assert 'a name missing from the selected file is not taken from another environment' ($null -eq (Get-DemoSetting -Name AZURE_SUBSCRIPTION_ID))
    $env:AZURE_ENV_NAME = 'envone'
    $env:AZURE_TENANT_ID = '00000000-0000-4000-8000-0000000000d1'
    Assert 'the process environment wins over the azd environment file' ((Get-DemoSetting -Name AZURE_TENANT_ID -Required) -eq '00000000-0000-4000-8000-0000000000d1')
    Remove-Item Env:\AZURE_TENANT_ID

    # ---- missing -------------------------------------------------------------------------------------------------------
    Clear-All
    $script:DemoSettingsRoot = Join-Path $tmp 'nowhere'
    Assert 'a missing optional setting returns $null' ($null -eq (Get-DemoSetting -Name AZURE_TENANT_ID))
    $m = Throws { Get-DemoSetting -Name AZURE_TENANT_ID -Required }
    Assert 'a missing required setting throws the azd env set command with its name' (($m -match 'AZURE_TENANT_ID is not set') -and ($m -match 'azd env set AZURE_TENANT_ID <value> -e <env>') -and ($m -match '\$env:AZURE_TENANT_ID'))
    $m = Throws { Assert-DemoSettings -Name AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID }
    Assert 'Assert-DemoSettings reports every missing name in one message' (($m -match 'AZURE_TENANT_ID is not set') -and ($m -match 'AZURE_SUBSCRIPTION_ID is not set'))
    Assert 'an unknown setting name is refused' ($null -ne (Throws { Get-DemoSetting -Name SOMETHING_ELSE -Required }))
    $script:DemoSettingsRoot = $tmp
    $env:AZURE_ENV_NAME = 'envone'
    Assert 'the message names the selected environment in the command' ((Throws { Get-DemoSetting -Name DEMO_TENANT_DOMAIN -Required }) -eq $null)
    Set-Content -LiteralPath (Join-Path $tmp '.azure/envone/.env') -Value @('OTHER="x"') -Encoding utf8
    Assert 'the message carries the environment name once one is selected' ((Throws { Get-DemoSetting -Name DEMO_TENANT_DOMAIN -Required }) -match 'azd env set DEMO_TENANT_DOMAIN <value> -e envone')

    # ---- malformed and placeholder values ------------------------------------------------------------------------------
    Clear-All
    $secretish = '11111111-2222-3333-4444-notaguid-value'
    foreach ($case in @(
            @('AZURE_TENANT_ID', $secretish), @('AZURE_TENANT_ID', '<TENANT_ID>'), @('AZURE_SUBSCRIPTION_ID', 'not-a-guid'),
            @('DEMO_TENANT_DOMAIN', 'example.com'), @('DEMO_TENANT_DOMAIN', '<TENANT_DOMAIN>'), @('NOTIFY_EMAIL', 'not-an-address'), @('NOTIFY_EMAIL', '<NOTIFY_EMAIL>'))) {
        [Environment]::SetEnvironmentVariable($case[0], $case[1])
        $m = Throws { Get-DemoSetting -Name $case[0] -Required }
        Assert "rejected: $($case[0]) = malformed or placeholder" (($m -match "$($case[0]) is not set") -and ($m -notmatch [regex]::Escape($case[1])))
        $m2 = Throws { Get-DemoSetting -Name $case[0] }
        Assert "rejected without -Required too: $($case[0])" ($null -ne $m2)
        [Environment]::SetEnvironmentVariable($case[0], $null)
    }
    Assert 'Test-DemoSettingValue accepts the shapes it should' ((Test-DemoSettingValue -Name AZURE_TENANT_ID -Value $T1) -and (Test-DemoSettingValue -Name DEMO_TENANT_DOMAIN -Value 'a-b.onmicrosoft.com') -and (Test-DemoSettingValue -Name NOTIFY_EMAIL -Value 'a@b.example'))

    # ---- no value leaks into a thrown text -----------------------------------------------------------------------------
    $env:AZURE_TENANT_ID = 'definitely-not-a-guid-12345'
    $m = Throws { Assert-DemoSettings -Name AZURE_TENANT_ID }
    Assert 'a rejected value is never echoed' ($m -notmatch 'definitely-not-a-guid')
    Remove-Item Env:\AZURE_TENANT_ID

    # ---- the libraries read the same settings (lazy: loading never throws, first read does) ---------------------------------
    Clear-All
    $probe = {
        param($libFile)
        $ErrorActionPreference = 'Stop'
        . $libFile
        $r = [ordered]@{ loaded = $true }
        try { $null = $script:DemoConst.TenantId; $r.read = 'no throw' } catch { $r.read = $_.Exception.Message }
        $r
    }
    $entra = Join-Path $scriptsRoot 'entra/lib/EntraCommon.ps1'
    $env:AZURE_ENV_NAME = 'no-such-env'   # the library dot-sources DemoSettings.ps1 again, which resets the root to the real Demo/ folder: a name with no `.env` keeps the developer's own file out of this test
    $r = & $probe $entra
    Assert 'EntraCommon loads with no setting; the first read of DemoConst.TenantId throws the azd env set command' (($r.loaded) -and ($r.read -match 'azd env set AZURE_TENANT_ID'))
    Set-DemoTestSettings
    $r = & { . $entra; @($script:DemoConst.TenantId, $script:DemoConst.SubscriptionId, $script:DemoConst.TenantDomain, $script:DemoConst.Location, $script:DemoConst.MarkerPrefix) }
    Assert 'EntraCommon DemoConst resolves the four settings and keeps the static members' (($r[0] -eq '00000000-0000-4000-8000-0000000000a1') -and ($r[1] -eq '00000000-0000-4000-8000-0000000000a2') -and ($r[2] -eq 'sandbox-tenant.onmicrosoft.com') -and ($r[3] -eq 'swedencentral') -and ($r[4] -eq 'cs22-demo'))
    $r = & { . (Join-Path $scriptsRoot 'probes/lib/ProbeCommon.ps1'); @($script:Const.SubscriptionId, $script:Const.PlanTenantId, $script:Const.TenantPrefix, $script:Const.TenantDomain, $script:Const.Location) }
    Assert 'ProbeCommon Const resolves the settings, TenantPrefix is the first 8 characters of the tenant ID' (($r[0] -eq '00000000-0000-4000-8000-0000000000a2') -and ($r[1] -eq '00000000-0000-4000-8000-0000000000a1') -and ($r[2] -eq '00000000') -and ($r[3] -eq 'sandbox-tenant.onmicrosoft.com') -and ($r[4] -eq 'swedencentral'))

    # ---- static: no tenant-looking literal is left in the resolver and helper -----------------------------------------------
    $src = (Get-Content (Join-Path $idRoot 'DemoSettings.ps1') -Raw) + (Get-Content (Join-Path $scriptsRoot 'testing/DemoTestSettings.ps1') -Raw)
    $guids = [regex]::Matches($src, '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}') | ForEach-Object { $_.Value }
    Assert 'the resolver and the test helper hold only the two all-zero fake GUIDs' (@($guids | Where-Object { $_ -notmatch '^00000000-0000-4000-8000-0000000000a[12]$' }).Count -eq 0)
}
finally {
    foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) }
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host ''
Write-Host "Test-DemoSettings: $pass passed, $fail failed"
if ($fail -gt 0) { exit 1 }
