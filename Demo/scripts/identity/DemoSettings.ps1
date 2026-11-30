#requires -Version 7.0
<#
.SYNOPSIS
    Resolver for the four tenant-specific settings of the demo. Dot-source this file; it defines functions only.
.DESCRIPTION
    The demo does not carry a tenant ID, subscription ID, tenant domain or administrator mailbox in its source. Each script reads them from here:

      AZURE_TENANT_ID        GUID of the sandbox tenant
      AZURE_SUBSCRIPTION_ID  GUID of the sandbox subscription
      DEMO_TENANT_DOMAIN     initial domain of the sandbox tenant (<name>.onmicrosoft.com)
      NOTIFY_EMAIL           mailbox that receives budget and teardown notifications

    Resolution order: the process environment, then `.azure/<environment>/.env` of the azd environment (the environment named by AZURE_ENV_NAME, otherwise
    `defaultEnvironment` of `.azure/config.json`). Nothing runs `azd` and nothing echoes a value. A missing, malformed or placeholder (`<...>`) value stops the
    caller with the exact `azd env set` command that fixes it. Set the values once per azd environment:

      azd env set AZURE_TENANT_ID <tenant-guid> -e <env>
      azd env set AZURE_SUBSCRIPTION_ID <subscription-guid> -e <env>
      azd env set DEMO_TENANT_DOMAIN <name>.onmicrosoft.com -e <env>
      azd env set NOTIFY_EMAIL <mailbox> -e <env>

    Tests do not need real values: they dot-source Demo/scripts/testing/DemoTestSettings.ps1 and call Set-DemoTestSettings.
#>
Set-StrictMode -Version Latest

# Demo/ project root (holds `.azure/`). A test may point this at a temporary tree.
$script:DemoSettingsRoot = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path

$script:DemoSettingSpecs = [ordered]@{
    AZURE_TENANT_ID       = '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    AZURE_SUBSCRIPTION_ID = '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    DEMO_TENANT_DOMAIN    = '^[A-Za-z0-9][A-Za-z0-9-]*\.onmicrosoft\.com$'
    NOTIFY_EMAIL          = '^[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+$'
}

function Get-DemoSettingNames { return @($script:DemoSettingSpecs.Keys) }

function Test-DemoSettingValue {
    <# Pure: $true when the value has the shape of the named setting and is not a `<placeholder>`. #>
    param([Parameter(Mandatory)][string]$Name, [AllowNull()][string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return $false }
    if ($Value -match '<[^>]*>') { return $false }
    if (-not $script:DemoSettingSpecs.Contains($Name)) { throw "Unknown demo setting '$Name'." }
    return [bool]($Value -match $script:DemoSettingSpecs[$Name])
}

function Get-DemoSettingEnvironmentName {
    <# The azd environment whose `.env` file is read: AZURE_ENV_NAME, else `defaultEnvironment` of `.azure/config.json`, else $null. #>
    $n = $env:AZURE_ENV_NAME
    if ([string]::IsNullOrWhiteSpace($n)) {
        $cfg = Join-Path $script:DemoSettingsRoot '.azure/config.json'
        if (Test-Path -LiteralPath $cfg -PathType Leaf) {
            try { $n = [string](Get-Content -LiteralPath $cfg -Raw -Encoding utf8 | ConvertFrom-Json).defaultEnvironment } catch { $n = $null }
        }
    }
    if ([string]::IsNullOrWhiteSpace($n) -or $n -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]*$') { return $null }
    return $n
}

function Get-DemoSettingFromEnvFile {
    <# Reads one KEY from `.azure/<environment>/.env` (lines `KEY="value"` or `KEY=value`). $null when the file or the key is absent. #>
    param([Parameter(Mandatory)][string]$Name, [string]$EnvironmentName)
    if (-not $EnvironmentName) { return $null }
    $file = Join-Path $script:DemoSettingsRoot ".azure/$EnvironmentName/.env"
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { return $null }
    foreach ($line in Get-Content -LiteralPath $file -Encoding utf8) {
        if ($line -match "^\s*$([regex]::Escape($Name))\s*=\s*(.*?)\s*$") {
            $v = $Matches[1]
            if ($v.Length -ge 2 -and $v.StartsWith('"') -and $v.EndsWith('"')) { $v = $v.Substring(1, $v.Length - 2) }
            return $v
        }
    }
    return $null
}

function Get-DemoSettingFixText {
    <# The actionable message for one or more unset settings. Never contains a value. #>
    param([Parameter(Mandatory)][string[]]$Name)
    $envName = Get-DemoSettingEnvironmentName
    $e = if ($envName) { $envName } else { '<env>' }
    $lines = foreach ($n in $Name) { "$n is not set. Set it once per azd environment: azd env set $n <value> -e $e   (or set `$env:$n for this session)." }
    return ($lines -join [Environment]::NewLine)
}

function Get-DemoSetting {
    <#
    .SYNOPSIS Returns the value of one of the four demo settings (process environment first, then the azd environment file).
    .PARAMETER Required  throw the standard message when the setting is missing; otherwise return $null.
    A value that is present but malformed or a `<placeholder>` is rejected with the same message, with or without -Required.
    #>
    param([Parameter(Mandatory)][string]$Name, [switch]$Required)
    if (-not $script:DemoSettingSpecs.Contains($Name)) { throw "Unknown demo setting '$Name'." }
    $v = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrWhiteSpace($v)) { $v = Get-DemoSettingFromEnvFile -Name $Name -EnvironmentName (Get-DemoSettingEnvironmentName) }
    if ([string]::IsNullOrWhiteSpace($v)) {
        if ($Required) { throw (Get-DemoSettingFixText -Name @($Name)) }
        return $null
    }
    if (-not (Test-DemoSettingValue -Name $Name -Value $v)) { throw (Get-DemoSettingFixText -Name @($Name)) }
    return $v.Trim()
}

function Assert-DemoSettings {
    <# Stops with ONE message that names every missing or invalid setting and its `azd env set` command. #>
    param([Parameter(Mandatory)][string[]]$Name)
    $bad = [System.Collections.Generic.List[string]]::new()
    foreach ($n in $Name) {
        try { $null = Get-DemoSetting -Name $n -Required } catch { $bad.Add($n) }
    }
    if ($bad.Count) { throw (Get-DemoSettingFixText -Name $bad.ToArray()) }
}

# A bag of constants whose tenant-specific members resolve at FIRST READ and THROW when the setting is missing. A PowerShell ScriptProperty cannot do that (a ScriptProperty getter
# swallows a thrown error and returns $null), so the bag is a small dynamic .NET object: `$script:DemoConst.TenantId` keeps its call-site syntax and a missing value stops the reader.
if (-not ('DemoSettingsBag' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Dynamic;
public sealed class DemoSettingsBag : DynamicObject
{
    private readonly Dictionary<string, object> _fixed = new Dictionary<string, object>(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Func<object>> _lazy = new Dictionary<string, Func<object>>(StringComparer.OrdinalIgnoreCase);
    public DemoSettingsBag AddFixed(string name, object value) { _fixed[name] = value; return this; }
    public DemoSettingsBag AddLazy(string name, Func<object> getter) { _lazy[name] = getter; return this; }
    public override bool TryGetMember(GetMemberBinder binder, out object result)
    {
        Func<object> g;
        if (_lazy.TryGetValue(binder.Name, out g)) { result = g(); return true; }
        object v;
        if (_fixed.TryGetValue(binder.Name, out v)) { result = v; return true; }
        result = null;
        return false;
    }
    public override IEnumerable<string> GetDynamicMemberNames()
    {
        foreach (var k in _fixed.Keys) yield return k;
        foreach (var k in _lazy.Keys) yield return k;
    }
}
'@
}

function New-DemoSettingsBag {
    <#
    .SYNOPSIS Builds a constants bag: -Fixed members are plain values, -Setting members (member name -> setting name) resolve through Get-DemoSetting -Required at first read, and
              -Derived members (member name -> scriptblock) are computed at first read (they typically call Get-DemoSetting themselves).
    #>
    param([System.Collections.IDictionary]$Fixed = @{}, [System.Collections.IDictionary]$Setting = @{}, [System.Collections.IDictionary]$Derived = @{})
    $bag = [DemoSettingsBag]::new()
    foreach ($k in $Fixed.Keys) { [void]$bag.AddFixed([string]$k, $Fixed[$k]) }
    foreach ($k in $Setting.Keys) {
        $n = [string]$Setting[$k]
        if (-not $script:DemoSettingSpecs.Contains($n)) { throw "Unknown demo setting '$n'." }
        [void]$bag.AddLazy([string]$k, [Func[object]][scriptblock]::Create("Get-DemoSetting -Name '$n' -Required"))
    }
    foreach ($k in $Derived.Keys) { [void]$bag.AddLazy([string]$k, [Func[object]]([scriptblock]$Derived[$k])) }
    return $bag
}
