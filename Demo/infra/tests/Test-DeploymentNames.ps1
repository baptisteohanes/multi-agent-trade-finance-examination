#requires -Version 7.0
<#
.SYNOPSIS
    Static check of the compiled CS22 demo template (DEV-011, an earlier run): nested deployment names, template size, output count. No Azure call.
.DESCRIPTION
    Compiles Demo/infra/main.bicep (az bicep build, into a temporary folder) unless -TemplatePath points at a compiled main.json, then walks every
    Microsoft.Resources/deployments resource, including the ones inside the AVM modules, and fails when:
      * two deployments with the same LITERAL name target the same scope (the DEV-011 defect: outer `sql` and inner `sql` -> DeploymentActive),
      * a literal name is longer than 64 characters or a name uses utcNow()/newGuid() (names must be deterministic),
      * main.bicep has more than 64 outputs, the template as azd sends it (compact, HTML-escaped) is larger than 4 MiB (ARM limit), or the
        indented template exceeds the 3.8 MB headroom budget (review M8).
    Expression names are listed by kind: derived from deployment().name (unique once the parents are unique) or other expressions (checked by
    reading; see the naming convention in resources.bicep).
    Run:  pwsh -NoProfile -File Demo/infra/tests/Test-DeploymentNames.ps1
#>
[CmdletBinding()]
param([string]$TemplatePath)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$infra = Split-Path -Parent $PSScriptRoot
if (-not $TemplatePath) {
    $out = Join-Path ([IO.Path]::GetTempPath()) ("cs22-infra-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    $TemplatePath = Join-Path $out 'main.json'
    & az bicep build --file (Join-Path $infra 'main.bicep') --outfile $TemplatePath --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'az bicep build failed.' }
}
$raw = [IO.File]::ReadAllText($TemplatePath)
if (Test-Path variable:out) { Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue }
$tpl = $raw | ConvertFrom-Json -AsHashtable -Depth 200
$rows = [System.Collections.Generic.List[hashtable]]::new()

function Get-TemplateResources { param($T) $r = $T['resources']; if ($null -eq $r) { return @() } if ($r -is [System.Collections.IDictionary]) { return @($r.Values) } return @($r) }
function Add-NestedDeployments {
    param($T, [string]$Path, [string]$Scope)
    if ($T -isnot [System.Collections.IDictionary]) { return }
    foreach ($r in (Get-TemplateResources $T)) {
        if ([string]$r['type'] -ne 'Microsoft.Resources/deployments') { continue }
        $name = [string]$r['name']
        $scope = $Scope
        if ($r.Contains('subscriptionId')) { $scope = "sub:$($r['subscriptionId'])" }
        if ($r.Contains('resourceGroup')) { $scope = "$scope/rg:$($r['resourceGroup'])" }
        if ($r.Contains('scope')) { $scope = "scope:$($r['scope'])" }
        $kind = if (-not $name.StartsWith('[')) { 'literal' } elseif ($name -match 'deployment\(\)\.name') { 'derived' } else { 'expression' }
        $rows.Add(@{ name = $name; scope = $scope; kind = $kind; path = $Path })
        $props = $r['properties']
        if ($props -is [System.Collections.IDictionary] -and $props.Contains('template')) { Add-NestedDeployments -T $props['template'] -Path "$Path > $($name.Substring(0, [Math]::Min(40, $name.Length)))" -Scope $scope }
    }
}
Add-NestedDeployments -T $tpl -Path 'main' -Scope 'deployment'

$pass = 0; $fail = 0
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }

$lit = @($rows | Where-Object { $_.kind -eq 'literal' })
$dups = @($lit | Group-Object { "$($_.scope)|$($_.name.ToLowerInvariant())" } | Where-Object Count -gt 1 | ForEach-Object { "$($_.Group[0].name) x$($_.Count)" })
Assert 'no two nested deployments with the same literal name in the same scope (DEV-011)' ($dups.Count -eq 0) ($dups -join ', ')
$long = @($lit | Where-Object { $_.name.Length -gt 64 } | ForEach-Object { $_.name })
Assert 'every literal deployment name is at most 64 characters' ($long.Count -eq 0) ($long -join ', ')
$nondet = @($rows | Where-Object { $_.name -match '(?i)utcNow|newGuid' } | ForEach-Object { $_.name })
Assert 'no deployment name uses utcNow() or newGuid() (deterministic names)' ($nondet.Count -eq 0) ($nondet -join ', ')
$outputs = @($tpl['outputs'].Keys).Count
Assert "main.bicep outputs: $outputs (ARM limit 64)" ($outputs -le 64)
$size = [Text.Encoding]::UTF8.GetByteCount($raw)
# compact size (what a client that minifies would send): System.Text.Json, because ConvertTo-Json stops at depth 100
$doc = [System.Text.Json.JsonDocument]::Parse($raw, [System.Text.Json.JsonDocumentOptions]@{ MaxDepth = 512 })
$ms = [IO.MemoryStream]::new()
$w = [System.Text.Json.Utf8JsonWriter]::new($ms, [System.Text.Json.JsonWriterOptions]@{ Indented = $false; MaxDepth = 512; Encoder = [System.Text.Encodings.Web.JavaScriptEncoder]::UnsafeRelaxedJsonEscaping })
$doc.WriteTo($w); $w.Flush(); $min = $ms.Length; $w.Dispose(); $doc.Dispose()
# azd sends the template as Go json.RawMessage inside the deployment body (pkg/azapi/standard_deployments.go,
# `Template: armTemplate`, type azure.RawArmTemplate = json.RawMessage): encoding/json compacts it AND escapes < > & as
# \u003c \u003e \u0026 (5 extra bytes each; the APIM policy XML is full of them). That is the size ARM receives from azd.
$compactText = [Text.Encoding]::UTF8.GetString($ms.ToArray())
$htmlChars = ([regex]::Matches($compactText, '[<>&\u2028\u2029]')).Count
$azd = $min + 5 * $htmlChars
Assert ([string]::Format([Globalization.CultureInfo]::InvariantCulture, 'compiled template {0:N0} bytes indented, {1:N0} bytes compact, {2:N0} bytes as azd sends it (ARM limit 4 MiB = 4,194,304, applied to the request)', $size, $min, $azd)) ($azd -le 4194304)
# Headroom budget (review M8): keep even the indented file under 3.8 MB, so the limit holds whatever client
# serializes the template (indented is the worst case) and a growing module set is caught long before ARM refuses it.
$budget = 3800000
Assert ([string]::Format([Globalization.CultureInfo]::InvariantCulture, 'indented template within the {0:N0}-byte budget ({1:N0} bytes headroom to 4 MiB)', $budget, 4194304 - $size)) ($size -le $budget)
if ($size -gt 4194304) { Write-Host 'WARN the indented file is over 4 MiB: deploy with a client that sends compact JSON (az and azd serialize the template).' -ForegroundColor Yellow }

$byKind = $rows | Group-Object { $_.kind } | ForEach-Object { "$($_.Name)=$($_.Count)" }
Write-Host ("nested deployments: {0} ({1})" -f $rows.Count, ($byKind -join ', '))
Write-Host ('literal names: ' + ((@($lit | ForEach-Object { $_.name }) | Sort-Object) -join ', '))
Write-Host 'other expression names (not derived from deployment().name):'
$rows | Where-Object { $_.kind -eq 'expression' } | Group-Object { $_.name } | ForEach-Object { Write-Host ("  x{0} {1}" -f $_.Count, $_.Name) }
Write-Host ("`n{0} passed, {1} failed" -f $pass, $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
exit $(if ($fail) { 1 } else { 0 })
