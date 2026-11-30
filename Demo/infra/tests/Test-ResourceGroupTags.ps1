#requires -Version 7.0
<#
.SYNOPSIS
    Static check (no Azure call): every resource group that a CS22 demo template or script creates carries the four tenant governance opt-out tags
    SecurityControl, TrustControl, Automation and CostControl = Ignore, at resource-group level only (project decision).
.DESCRIPTION
    Single source of the tag set: Demo/infra/mcaps-tags.json (loaded by Bicep through modules/naming.bicep, read by the scripts).
    1. Templates. Every *.bicep under Demo/ (outside out/, node_modules/, .venv/) that declares `Microsoft.Resources/resourceGroups` is
       compiled (az bicep build, temporary folder) and every resource-group resource in it, nested templates included, is checked:
       its `tags` are resolved statically (literal objects, variables(), union(), createObject() and the Bicep user functions of the
       compiled template) and the four tags must be present with value Ignore and must win the merge (no later, unresolvable
       layer may override them).
    2. RG-level only. The `tags` a template hands to its resource modules (parameter `tags` of every top-level nested deployment)
       must NOT contain the tenant governance opt-out tags: resources inherit them through the tenant policy (known-noise N02).
    3. Scripts. Every PowerShell line under Demo/ that creates a resource group (`group create`, `New-AzResourceGroup`, a PUT on
       `.../resourcegroups/<name>`) must pass the tenant governance opt-out tags on that line (a variable or call whose name contains `Mcaps`), and the
       file must read mcaps-tags.json. The preprovision hook creates the demo group through bootstrap/acr-bootstrap.bicep
       (step 1 covers it); the hook must reference that template.
    Known gaps are listed as PENDING with an owner (not counted as pass; -Strict turns them into failures). Platform-managed groups
    (the Container Apps infrastructure group `<rg>-cae` / `ME_*`) are created by Azure, not by a template, and are reported as INFO.
    Run:  pwsh -NoProfile -File Demo/infra/tests/Test-ResourceGroupTags.ps1 [-Strict]
#>
[CmdletBinding()]
param([switch]$Strict)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$infra = Split-Path -Parent $PSScriptRoot
$demo = Split-Path -Parent $infra
$repo = Split-Path -Parent $demo
$tagFile = Join-Path $infra 'mcaps-tags.json'
$required = Get-Content -Raw $tagFile | ConvertFrom-Json -AsHashtable
$pass = 0; $fail = 0; $pendingCount = 0
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Get-Rel { param([string]$Path) return [IO.Path]::GetRelativePath($repo, $Path).Replace('\', '/') }

# Known gaps outside the earlier-revision iac-author write-set (owner, reason). Remove an entry once the file carries the tags.
$pending = @{
}
function Write-Pending { param([string]$Rel, [string]$What)
    if ($Strict) { $script:fail++; Write-Host "FAIL (strict) $What [$Rel]: $($pending[$Rel])" -ForegroundColor Red }
    else { $script:pendingCount++; Write-Host "PENDING $What [$Rel]: $($pending[$Rel])" -ForegroundColor Yellow } }

Assert "mcaps-tags.json holds exactly SecurityControl, TrustControl, Automation, CostControl = Ignore" ((@($required.Keys | Sort-Object) -join ',') -eq 'Automation,CostControl,SecurityControl,TrustControl' -and @($required.Values | Where-Object { $_ -ne 'Ignore' }).Count -eq 0)

# ---------------------------------------------------------------- ARM expression resolver (static, tags only)
function Split-ArmArgs {
    <# Splits the argument list of an ARM function call at top-level commas (quotes '' and nested () [] respected). #>
    param([string]$Text)
    $out = [System.Collections.Generic.List[string]]::new(); $depth = 0; $inQ = $false; $sb = [Text.StringBuilder]::new()
    for ($i = 0; $i -lt $Text.Length; $i++) {
        $c = $Text[$i]
        if ($inQ) { [void]$sb.Append($c); if ($c -eq "'") { if ($i + 1 -lt $Text.Length -and $Text[$i + 1] -eq "'") { [void]$sb.Append("'"); $i++ } else { $inQ = $false } }; continue }
        switch ($c) {
            "'" { $inQ = $true; [void]$sb.Append($c) }
            { $_ -in '(', '[' } { $depth++; [void]$sb.Append($c) }
            { $_ -in ')', ']' } { $depth--; [void]$sb.Append($c) }
            ',' { if ($depth -eq 0) { $out.Add($sb.ToString().Trim()); [void]$sb.Clear() } else { [void]$sb.Append($c) } }
            default { [void]$sb.Append($c) }
        }
    }
    if ($sb.Length) { $out.Add($sb.ToString().Trim()) }
    return @($out)
}

function Resolve-TagLayers {
    <# Returns the ordered merge layers of a tags value: hashtables (known keys) or the string 'OPAQUE' (cannot be resolved statically). #>
    param($Value, [hashtable]$Tpl, [int]$Depth = 0)
    if ($Depth -gt 20) { return @('OPAQUE') }
    if ($Value -is [System.Collections.IDictionary]) { return @(, [hashtable]$Value) }
    if ($Value -isnot [string]) { return @('OPAQUE') }
    $e = $Value.Trim()
    if ($e.StartsWith('[') -and $e.EndsWith(']') -and -not $e.StartsWith('[[')) { $e = $e.Substring(1, $e.Length - 2).Trim() }
    if ($e -match "^variables\('([^']+)'\)$") {
        $n = $Matches[1]
        if ($Tpl['variables'] -and $Tpl['variables'].Contains($n)) { return (Resolve-TagLayers -Value $Tpl['variables'][$n] -Tpl $Tpl -Depth ($Depth + 1)) }
        return @('OPAQUE')
    }
    if ($e -match '^(?<fn>[A-Za-z_][\w.]*)\((?<args>.*)\)$') {
        $fn = $Matches['fn']; $argList = Split-ArmArgs $Matches['args']
        if ($fn -ieq 'union') { $layers = @(); foreach ($a in $argList) { $layers += @(Resolve-TagLayers -Value "[$a]" -Tpl $Tpl -Depth ($Depth + 1)) }; return $layers }
        if ($fn -ieq 'createObject') {
            $h = @{}
            for ($i = 0; $i + 1 -lt $argList.Count; $i += 2) {
                if ($argList[$i] -notmatch "^'(.*)'$") { return @('OPAQUE') }
                $key = $Matches[1]
                $val = if ($argList[$i + 1] -match "^'(.*)'$") { $Matches[1] } else { 'EXPR' }
                $h[$key] = $val
            }
            return @(, $h)
        }
        if ($fn -match '^(?<ns>[^.]+)\.(?<member>.+)$' -and $Tpl['functions']) {
            foreach ($nsDef in @($Tpl['functions'])) {
                if ([string]$nsDef['namespace'] -ne $Matches['ns']) { continue }
                $m = $nsDef['members'][$Matches['member']]
                if ($m) { return (Resolve-TagLayers -Value $m['output']['value'] -Tpl $Tpl -Depth ($Depth + 1)) }
            }
        }
    }
    if ($e -match "^'(.*)'$") { return @('OPAQUE') }
    return @('OPAQUE')
}

function Test-McapsLayers {
    <# Every required tag: the LAST layer that is opaque or names the tag must be a known layer with value Ignore. #>
    param([object[]]$Layers)
    $bad = @()
    foreach ($k in $required.Keys) {
        $winner = $null
        for ($i = $Layers.Count - 1; $i -ge 0; $i--) { $l = $Layers[$i]; if ($l -is [string] -or $l.ContainsKey($k)) { $winner = $l; break } }
        if ($null -eq $winner) { $bad += "$k missing" } elseif ($winner -is [string]) { $bad += "$k may be overridden by an unresolvable layer" } elseif ([string]$winner[$k] -ne [string]$required[$k]) { $bad += "$k = '$($winner[$k])'" }
    }
    return $bad
}

function Get-Resources { param($T) $r = $T['resources']; if ($null -eq $r) { return @() } if ($r -is [System.Collections.IDictionary]) { return @($r.Values) } return @($r) }

$found = [System.Collections.Generic.List[object]]::new()
function Find-ResourceGroups {
    param($T, [string]$Path)
    if ($T -isnot [System.Collections.IDictionary]) { return }
    foreach ($r in (Get-Resources $T)) {
        if ([string]$r['type'] -eq 'Microsoft.Resources/resourceGroups') { $found.Add(@{ path = $Path; name = [string]$r['name']; tags = $r['tags']; tpl = $T }) }
        if ([string]$r['type'] -eq 'Microsoft.Resources/deployments' -and $r['properties'] -is [System.Collections.IDictionary] -and $r['properties'].Contains('template')) {
            Find-ResourceGroups -T $r['properties']['template'] -Path "$Path > $([string]$r['name'])"
        }
    }
}

# ---------------------------------------------------------------- 1 + 2. templates
$exclude = '[\\/](out|node_modules|\.venv|\.terraform|bin|obj)[\\/]'
$bicepFiles = @(Get-ChildItem -Path $demo -Recurse -Filter '*.bicep' -File | Where-Object { $_.FullName -notmatch $exclude -and (Select-String -Path $_.FullName -Pattern "Microsoft\.Resources/resourceGroups@" -Quiet) })
Assert "templates that declare a resource group found: $(@($bicepFiles | ForEach-Object { Get-Rel $_.FullName }) -join ', ')" (@($bicepFiles | Where-Object { (Get-Rel $_.FullName) -in @('Demo/infra/main.bicep', 'Demo/infra/bootstrap/acr-bootstrap.bicep') }).Count -eq 2)
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('cs22-rgtags-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
try {
    foreach ($f in $bicepFiles) {
        $rel = Get-Rel $f.FullName
        $json = Join-Path $tmp ([IO.Path]::GetFileNameWithoutExtension($f.Name) + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.json')
        & az bicep build --file $f.FullName --outfile $json --only-show-errors
        if ($LASTEXITCODE -ne 0) { Assert "$rel compiles" $false; continue }
        $tpl = [IO.File]::ReadAllText($json) | ConvertFrom-Json -AsHashtable -Depth 200
        $found.Clear(); Find-ResourceGroups -T $tpl -Path 'root'
        foreach ($g in $found) {
            $bad = @(Test-McapsLayers -Layers @(Resolve-TagLayers -Value $g.tags -Tpl $g.tpl))
            $what = "resource group $($g.name) ($($g.path)) carries the four tenant governance opt-out tags = Ignore, last in the merge"
            if ($bad.Count -and $pending.ContainsKey($rel)) { Write-Pending $rel $what } else { Assert "$what [$rel]" ($bad.Count -eq 0) ($bad -join '; ') }
        }
        # RG level only: the tags handed to the resource modules must not carry the tenant governance opt-out tags
        foreach ($d in @(Get-Resources $tpl | Where-Object { [string]$_['type'] -eq 'Microsoft.Resources/deployments' })) {
            $p = $d['properties']['parameters']
            if ($p -isnot [System.Collections.IDictionary] -or -not $p.Contains('tags')) { continue }
            $layers = @(Resolve-TagLayers -Value $p['tags']['value'] -Tpl $tpl)
            $leak = @($required.Keys | Where-Object { $k = $_; @($layers | Where-Object { $_ -isnot [string] -and $_.ContainsKey($k) }).Count -gt 0 })
            Assert "module $([string]$d['name']) gets resource tags without the tenant governance opt-out tags (RG level only) [$rel]" ($leak.Count -eq 0) ($leak -join ', ')
        }
    }
} finally { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }

# ---------------------------------------------------------------- 3. scripts
$createPattern = "(?i)((?<!'deployment'\s*,\s*)'group'\s*,\s*'create')|(\baz\s+group\s+create\b)|(New-AzResourceGroup)|(\bPUT\b.*resourcegroups/[^/'""]+\?api-version)"
$scriptHits = @(Get-ChildItem -Path $demo -Recurse -Include '*.ps1', '*.psm1' -File | Where-Object { $_.FullName -notmatch $exclude -and $_.FullName -ne $PSCommandPath } |
    ForEach-Object { Select-String -Path $_.FullName -Pattern $createPattern } | Where-Object { $_.Line.TrimStart() -notmatch '^#' })
foreach ($h in $scriptHits) {
    $rel = Get-Rel $h.Path
    $fileText = Get-Content -Raw $h.Path
    $ok = ($h.Line -match '(?i)mcaps') -and ($fileText -match 'mcaps-tags\.json')
    Assert "script resource-group create passes the tenant governance opt-out tags from mcaps-tags.json [${rel}:$($h.LineNumber)]" $ok
}
Write-Host ("script resource-group creates found: {0}" -f $scriptHits.Count)
$hook = Join-Path $demo 'scripts/hooks/acr/AcrClamAv.ps1'
Assert 'the preprovision hook creates the demo group only through bootstrap/acr-bootstrap.bicep (covered above)' ((Test-Path $hook) -and ((Get-Content -Raw $hook) -match 'bootstrap[\\/]+acr-bootstrap\.bicep') -and ((Get-Content -Raw (Join-Path $demo 'scripts/hooks/preprovision.ps1')) -match 'acr[\\/]AcrClamAv\.ps1'))

Write-Host 'INFO platform-managed groups (Container Apps infrastructure group <rg>-cae, ME_* of the environment) are created by Azure, not by a template or script; the tenant governance opt-out tags cannot be set there by the demo.' -ForegroundColor Gray
Write-Host ("`n{0} passed, {1} failed, {2} pending" -f $pass, $fail, $pendingCount) -ForegroundColor $(if ($fail) { 'Red' } elseif ($pendingCount) { 'Yellow' } else { 'Green' })
exit $(if ($fail) { 1 } else { 0 })
