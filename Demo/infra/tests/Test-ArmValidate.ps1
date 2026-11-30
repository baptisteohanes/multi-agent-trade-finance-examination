#requires -Version 7.0
<#
.SYNOPSIS
    Read-only ARM checks of the CS22 demo IaC against the target subscription, with the azd parameter file. Creates nothing.
    Default: `az deployment sub validate` (Provider level: the preflight `azd provision` runs; the Gate A gate, DEV-049).
    -WhatIf: `az deployment sub what-if --validation-level Template` (the harness what-if form, DEV-053/DEV-054).
    Run both before Gate B, so an offline-approved IaC change is proven against both engines.
.DESCRIPTION
    Why: `az bicep build`, lint and Test-DeploymentNames.ps1 are offline. Some defects only show in ARM preflight, where every
    resource provider validates the resources of the nested deployments whose parameters ARM can evaluate before deployment
    (DEV-049: the Cognitive Services RP refused `rai-tf-strict-outbound` because its blocklist did not exist yet on an empty
    estate). The two engines do NOT share one preflight outcome (DEV-053, proven live on an empty estate):
      * validate (Provider level, what `azd provision` runs) cannot evaluate the `foundry-blocklist` output that `foundry-rai`
        receives, defers `foundry-rai` to deployment time and Succeeds. A failure here is a provision failure: Gate A gate.
      * what-if PREDICTS that output from the template, evaluates `foundry-rai`, and at the Provider level preflights the
        outbound policy against an account without the blocklist: `Resource has invalid blocklist reference` on every empty
        estate. The harness what-if therefore runs with `--validation-level Template` (template checks only, no RP
        preflight), which previews every resource including the blocklist, both RAI policies and both model deployments.
        -WhatIf runs exactly that form and fails if any of those five is missing from the preview.

    Steps:
      1. Static guard (offline, skip with -SkipStatic): compiles main.bicep and checks that the `foundry-rai` module receives
         `blocklistName` as a runtime value (`reference(...)` of the `foundry-blocklist` output). A literal there brings
         DEV-049 back. DEV-065: no container image of the template may reference Docker Hub, and the ClamAV sidecar must be the
         estate ACR copy by the pinned digest of Demo/infra/clamav-image.json. DEV-113: the MCP tools of the build output are within the APIM
         limits (description 1..1000 characters, name pattern, catalogue = OpenAPI, deployed servers), and modules/apim/apim.bicep carries
         its fail() tool-limit guard and declares `mcpTools` in each MCP server body (Demo/scripts/hooks/lib/ApimMcpTools.ps1). DEV-114: `mcpTools` is the
         only tool writer (no `Microsoft.ApiManagement/service/apis/tools` resource in the compiled template).
      2. Parameters: the SAME file azd uses (Demo/infra/main.bicepparam, readEnvironmentVariable). Values come from the
         current process environment, optionally loaded from an azd environment (-AzdEnvironment, `azd env get-values`).
         DEV-110: with -AzdEnvironment, SERVICE_<NAME>_RESOURCE_EXISTS is then recomputed from a live listing of the Container
         Apps (azd recomputes it at provision; the env file holds the previous provision's value); -UseEnvFileExistsFlags opts out.
         -PlaceholderEntra fills the ENTRA_* and NOTIFY_EMAIL variables that are still missing with placeholder values
         (all-zero GUIDs, `api://` URIs, noreply@example.com), and FOUNDRY_NAME_SALT with the sample salt `smpl16` (DEV-062;
         -FoundryNameSalt sets a given one), so the check can run before the preprovision hook has created the Entra apps. Placeholders are syntactically valid; no resource provider resolves them at preflight.
         DEV-067: main.bicepparam reads FOUNDRY_NAME_SALT with an empty default so `azd down` compiles without it; an
         empty or malformed salt is refused at ARM template validation by main.bicep foundryNameSaltChecked (fail(), 'DEV-067 guard').
         The static guard checks that wiring; -ExpectSaltGuard clears the salt and passes ONLY when ARM refuses with that message.
      3. Default: `az deployment sub validate --subscription <id> --location <region> --name <name> --parameters main.bicepparam`
         (falls back to `--template-file main.bicep --parameters main.bicepparam`, like the harness what-if).
         -WhatIf: `az deployment sub what-if --subscription <id> --location <region> --name <name> --validation-level Template
         --result-format FullResourcePayloads --no-pretty-print --output json --parameters main.bicepparam` (same fallback).
         NoChange/Ignore are NOT excluded here (the harness excludes them), so the foundry-rai preview check also holds on an
         existing estate; `actionable` = total minus NoChange and Ignore is the count the harness sees.

    Non-mutating: validate runs the preflight only and what-if only predicts. Neither creates a resource, a resource group or a
    deployment record, and the subscription argument is explicit (the caller's default subscription is never changed).
    Environment variables are set in this process only and restored on exit. No parameter VALUE is printed or written: only
    names, codes, messages, change types, resource TYPES, counts and tracking IDs (what-if payloads are parsed in memory and
    dropped; resource IDs, which embed the environment name, are not printed).

    Exit code 0 = the check succeeded (-WhatIf: status Succeeded AND blocklist, both RAI policies and both model deployments
    previewed); 1 = failed (codes and messages printed, and written to -EvidencePath).
    Needs: az >= 2.60 with Bicep, signed in as the operator or the deployer service principal (Reader on the subscription is
    enough for validate and what-if; the deployer SPN has more).

    Run (operator, before Gate B):
      pwsh -NoProfile -File Demo/infra/tests/Test-ArmValidate.ps1 -SubscriptionId <sub> -Location swedencentral -AzdEnvironment <env>
      pwsh -NoProfile -File Demo/infra/tests/Test-ArmValidate.ps1 -SubscriptionId <sub> -Location swedencentral -AzdEnvironment <env> -WhatIf
    Run on an empty estate before the preprovision hook (placeholders for the Entra values):
      pwsh -NoProfile -File Demo/infra/tests/Test-ArmValidate.ps1 -SubscriptionId <sub> -Location swedencentral -EnvironmentName <env> -PlaceholderEntra
      pwsh -NoProfile -File Demo/infra/tests/Test-ArmValidate.ps1 -SubscriptionId <sub> -Location swedencentral -EnvironmentName <env> -PlaceholderEntra -WhatIf
    Negative proof of the salt guard (DEV-067; exit 0 = ARM refused the empty salt with the guard message):
      pwsh -NoProfile -File Demo/infra/tests/Test-ArmValidate.ps1 -SubscriptionId <sub> -Location swedencentral -EnvironmentName <env> -PlaceholderEntra -ExpectSaltGuard [-WhatIf]
    -ValidationLevel overrides the level (diagnosis only; for example `-WhatIf -ValidationLevel Provider` reproduces DEV-053).
#>
[CmdletBinding()]
param(
    [string]$SubscriptionId = $env:AZURE_SUBSCRIPTION_ID,
    [string]$Location = $(if ($env:AZURE_LOCATION) { $env:AZURE_LOCATION } else { 'swedencentral' }),
    [string]$EnvironmentName,
    [string]$AzdEnvironment,
    [switch]$PlaceholderEntra,
    # DEV-062: sample or real Foundry account salt (6 lower-case letters or digits); sets FOUNDRY_NAME_SALT for this process only.
    [string]$FoundryNameSalt,
    # DEV-067: negative proof of the salt guard. Clears FOUNDRY_NAME_SALT for this process (never filled by -PlaceholderEntra) and
    # PASSES only when ARM refuses the deployment with the main.bicep 'DEV-067 guard' message (validate or what-if; read-only).
    [switch]$ExpectSaltGuard,
    [string]$DeploymentName,
    [string]$EvidencePath,
    [switch]$SkipStatic,
    # DEV-110: with -AzdEnvironment the SERVICE_<NAME>_RESOURCE_EXISTS flags are computed from the live estate (as azd does at provision); this switch sends the env-file values instead.
    [switch]$UseEnvFileExistsFlags,
    # Not the ShouldProcess common parameter (no SupportsShouldProcess): selects the what-if engine instead of validate.
    [switch]$WhatIf,
    [ValidateSet('Provider', 'ProviderNoRbac', 'Template')]
    [string]$ValidationLevel
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$infra = Split-Path -Parent $PSScriptRoot
$template = Join-Path $infra 'main.bicep'
$paramFile = Join-Path $infra 'main.bicepparam'
if (-not $SubscriptionId) { throw 'SubscriptionId is required (-SubscriptionId or AZURE_SUBSCRIPTION_ID).' }
if ($SubscriptionId -notmatch '^[0-9a-fA-F-]{36}$') { throw 'SubscriptionId must be a subscription GUID.' }
$op = if ($WhatIf) { 'what-if' } else { 'validate' }
if (-not $DeploymentName) { $DeploymentName = if ($WhatIf) { 'cs22demo-whatif-check' } else { 'cs22demo-validate' } }
# validate: az default (Provider), the level azd provision uses; what-if: Template, the harness form (DEV-053)
if (-not $ValidationLevel -and $WhatIf) { $ValidationLevel = 'Template' }

$saved = @{}
function Set-ProcessEnv { param([string]$Name, [string]$Value) if (-not $saved.ContainsKey($Name)) { $saved[$Name] = [Environment]::GetEnvironmentVariable($Name) } [Environment]::SetEnvironmentVariable($Name, $Value) }
$result = [ordered]@{ capturedUtc = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); subscriptionId = $SubscriptionId; location = $Location; deploymentName = $DeploymentName
    operation = $op; validationLevel = $(if ($ValidationLevel) { $ValidationLevel } else { 'Provider (az default)' })
    staticGuard = 'skipped'; mcpTools = $null; existsFlags = $null; placeholders = @(); form = $null; seconds = $null; result = $null; correlationId = $null; whatIf = $null; error = $null }
$exit = 1
try {
    # ------------------------------------------------------------ 1. static guard (offline)
    if (-not $SkipStatic) {
        $tmp = Join-Path ([IO.Path]::GetTempPath()) ('cs22-validate-' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.json')
        try {
            & az bicep build --file $template --outfile $tmp --only-show-errors
            if ($LASTEXITCODE -ne 0) { throw 'az bicep build failed.' }
            $tpl = [IO.File]::ReadAllText($tmp) | ConvertFrom-Json -AsHashtable -Depth 200
        } finally { Remove-Item $tmp -Force -ErrorAction SilentlyContinue }
        $found = [System.Collections.Generic.List[string]]::new()
        function Find-Module { param($T)
            if ($T -isnot [System.Collections.IDictionary]) { return }
            $rs = $T['resources']; if ($null -eq $rs) { return }
            foreach ($r in @($(if ($rs -is [System.Collections.IDictionary]) { $rs.Values } else { $rs }))) {
                if ([string]$r['type'] -ne 'Microsoft.Resources/deployments') { continue }
                $p = $r['properties']
                if ([string]$r['name'] -eq 'foundry-rai') { $found.Add([string]$p['parameters']['blocklistName']['value']) }
                if ($p -is [System.Collections.IDictionary] -and $p.Contains('template')) { Find-Module $p['template'] }
            }
        }
        Find-Module $tpl
        $ok = $found.Count -eq 1 -and $found[0] -match '^\[reference\(.+\)\.outputs\.name\.value\]$'
        $result.staticGuard = if ($ok) { 'pass' } else { 'fail' }
        if (-not $ok) { throw "Static guard failed (DEV-049): module foundry-rai must receive blocklistName from the foundry-blocklist output (runtime reference); found $($found.Count) module(s): $($found -join ', ')." }
        Write-Host 'PASS static guard: foundry-rai receives blocklistName from the foundry-blocklist output (validate defers it; what-if must run at Template level)' -ForegroundColor Green
        # DEV-065 guard: no container image of the template is pulled from Docker Hub at run time (the ClamAV sidecar is the
        # estate ACR copy by the pinned digest of clamav-image.json, imported by the preprovision hook).
        $images = [System.Collections.Generic.List[string]]::new()
        function Find-Images { param($N)
            if ($N -is [System.Collections.IDictionary]) { foreach ($k in @($N.Keys)) { if ($k -eq 'image' -and $N[$k] -is [string]) { $images.Add([string]$N[$k]) } else { Find-Images $N[$k] } } }
            elseif ($N -is [System.Collections.IEnumerable] -and $N -isnot [string]) { foreach ($i in $N) { Find-Images $i } }
        }
        Find-Images $tpl
        $hub = @($images | Where-Object { $_ -match '(?i)docker\.io|index\.docker|registry-1\.docker' })
        $pin = Get-Content -Raw (Join-Path $infra 'clamav-image.json') | ConvertFrom-Json
        $clamOk = $hub.Count -eq 0 -and $pin.digest -cmatch '^sha256:[0-9a-f]{64}$' -and ([IO.File]::ReadAllText((Join-Path $infra 'resources.bicep')) -match "var clamavImage = '\$\{registry\.outputs\.loginServer\}/\$\{clamavPin\.repository\}@\$\{clamavPin\.digest\}'")
        if (-not $clamOk) { $result.staticGuard = 'fail'; throw "Static guard failed (DEV-065): the ClamAV sidecar must be <acr>/<repository>@<pinned digest> and no image may reference Docker Hub; found $($hub.Count) Docker Hub image(s)." }
        Write-Host "PASS static guard: no Docker Hub image in the template; ClamAV sidecar = <acr>/$($pin.repository)@$($pin.digest.Substring(0, 19))... (DEV-065)" -ForegroundColor Green
        # DEV-067 guard: `azd down` compiles main.bicepparam, so the salt has an empty default there and no @minLength in main.bicep
        # (Bicep folds the empty default: BCP333); the provision-time refusal is the fail() of foundryNameSaltChecked, which the
        # resources module must receive instead of the raw parameter.
        $saltVar = [string]$tpl['variables']['foundryNameSaltChecked']
        $saltParam = $tpl['parameters']['foundryNameSalt']
        $rsAll = $tpl['resources']
        $saltFed = @(@($(if ($rsAll -is [System.Collections.IDictionary]) { $rsAll.Values } else { $rsAll })) |
            Where-Object { [string]$_['type'] -eq 'Microsoft.Resources/deployments' -and $_['properties']['parameters'] -is [System.Collections.IDictionary] -and $_['properties']['parameters'].Contains('foundryNameSalt') } |
            ForEach-Object { [string]$_['properties']['parameters']['foundryNameSalt']['value'] })
        $bicepparamText = [IO.File]::ReadAllText($paramFile)
        $saltOk = $saltVar -match "fail\('DEV-067 guard" -and -not $saltParam.Contains('minLength') -and $saltFed.Count -eq 1 -and $saltFed[0] -eq "[variables('foundryNameSaltChecked')]" -and
            $bicepparamText -match "param foundryNameSalt = readEnvironmentVariable\('FOUNDRY_NAME_SALT', ''\)"
        if (-not $saltOk) { $result.staticGuard = 'fail'; throw "Static guard failed (DEV-067): main.bicepparam must read FOUNDRY_NAME_SALT with an empty default, main.bicep foundryNameSalt must have no minLength, and the resources module must receive foundryNameSaltChecked (fail() guard); found $($saltFed.Count) module input(s): $($saltFed -join ', ')." }
        Write-Host 'PASS static guard: the parameter file compiles without FOUNDRY_NAME_SALT (azd down) and the resources module receives the fail() salt guard (DEV-067)' -ForegroundColor Green
        # DEV-113 guard: (a) the build output that apim.bicep loads is within the APIM MCP limits (description 1..1000 characters, tool name pattern, catalogue = OpenAPI,
        # the deployed server set); (b) the compiled APIM module carries the template guard (fail() on the same limits, before any APIM write) and declares the complete tool set in
        # the body of every MCP server (`mcpTools`), so a provision can no longer empty a server's tool set. ARM validate does not run the APIM tool preflight (the final deployment RC failure).
        . (Join-Path $infra '../scripts/hooks/lib/ApimMcpTools.ps1')
        $apimTpl = $null
        function Find-ApimTemplate { param($T)
            if ($T -isnot [System.Collections.IDictionary]) { return }
            if ($T['variables'] -is [System.Collections.IDictionary] -and $T['variables'].Contains('toolListChecked')) { $script:apimTplFound = $T; return }
            $rs = $T['resources']; if ($null -eq $rs) { return }
            foreach ($r in @($(if ($rs -is [System.Collections.IDictionary]) { $rs.Values } else { $rs }))) { if ([string]$r['type'] -eq 'Microsoft.Resources/deployments' -and $r['properties'] -is [System.Collections.IDictionary] -and $r['properties'].Contains('template')) { Find-ApimTemplate $r['properties']['template'] } }
        }
        $script:apimTplFound = $null; Find-ApimTemplate $tpl; $apimTpl = $script:apimTplFound
        if (-not $apimTpl) { $result.staticGuard = 'fail'; throw 'Static guard failed (DEV-113): the compiled template has no APIM module with variable toolListChecked (the tool-limit guard of modules/apim/apim.bicep).' }
        $mcpServerNames = @(@($apimTpl['variables']['servers']) | ForEach-Object { [string]$_['name'] })
        $aRes = @($(if ($apimTpl['resources'] -is [System.Collections.IDictionary]) { $apimTpl['resources'].Values } else { $apimTpl['resources'] }))
        $mcpRes = @($aRes | Where-Object { [string]$_['type'] -eq 'Microsoft.ApiManagement/service/apis' -and [string]$_['apiVersion'] -eq '2025-09-01-preview' })
        $wired = ([string]$apimTpl['variables']['toolListChecked'] -match "fail\(format\('DEV-113 guard") -and $mcpRes.Count -eq 1 -and $mcpRes[0]['properties'] -is [System.Collections.IDictionary] -and
            [string]$mcpRes[0]['properties']['mcpTools'] -match "variables\('mcpToolsByServer'\)" -and $mcpServerNames.Count -ge 1
        if (-not $wired) { $result.staticGuard = 'fail'; throw 'Static guard failed (DEV-113): modules/apim/apim.bicep must refuse tools over the APIM limits with fail() (toolListChecked) and declare mcpTools (mcpToolsByServer) in the MCP server body.' }
        # DEV-114: ONE writer of the tools. A `Microsoft.ApiManagement/service/apis/tools` resource next to `mcpTools` creates a second entity of every new tool (19 twins).
        $toolChildren = @([regex]::Matches(($tpl | ConvertTo-Json -Depth 100 -Compress), '"type":"Microsoft\.ApiManagement/service/apis/tools"', 'IgnoreCase'))
        if ($toolChildren.Count) { $result.staticGuard = 'fail'; throw "Static guard failed (DEV-114): the compiled template declares $($toolChildren.Count) Microsoft.ApiManagement/service/apis/tools resource(s) next to the servers' mcpTools: two writers create two entities per new tool. Keep mcpTools as the only writer." }
        $contract = Read-DemoMcpToolContract -OutDir (Join-Path $infra '../src/agents/build/out')
        $violations = @(Test-DemoMcpToolContract -Contract $contract -ExpectedServers $mcpServerNames)
        $expectedTools = Get-DemoMcpExpectedToolSets -Contract $contract
        $toolTotal = (@($expectedTools.Values | ForEach-Object { @($_).Count }) | Measure-Object -Sum).Sum
        $maxDesc = (@($contract.servers.Values | ForEach-Object { @($_) } | ForEach-Object { if ($_.description) { $_.description.Length } else { 0 } }) | Measure-Object -Maximum).Maximum
        $result.mcpTools = [ordered]@{ servers = $mcpServerNames.Count; tools = $toolTotal; maxDescriptionLength = $maxDesc; limit = (Get-DemoMcpToolLimits).DescriptionMax; violations = $violations }
        if ($violations.Count) { $result.staticGuard = 'fail'; throw "Static guard failed (DEV-113): the build output breaks the APIM MCP limits ($($violations.Count)): $($violations -join '; '). Fix Demo/src/agents/build and regenerate out/ (a provision would stop at the apim.bicep guard)." }
        Write-Host "PASS static guard: $toolTotal MCP tools on $($mcpServerNames.Count) servers within the APIM limits (longest description $maxDesc of $((Get-DemoMcpToolLimits).DescriptionMax) characters; names, catalogue = OpenAPI), and apim.bicep declares mcpTools with the fail() guard (DEV-113) as the ONLY tool writer (no apis/tools resource, DEV-114)" -ForegroundColor Green
    }

    # ------------------------------------------------------------ 2. parameters (process environment only)
    if ($AzdEnvironment) {
        $lines = & azd env get-values --environment $AzdEnvironment --no-prompt 2>$null
        if ($LASTEXITCODE -ne 0) { throw "azd env get-values failed for environment '$AzdEnvironment'." }
        foreach ($l in $lines) { if ($l -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { Set-ProcessEnv $Matches[1] ($Matches[2].Trim('"')) } }
        if (-not $EnvironmentName) { $EnvironmentName = $AzdEnvironment }
    }
    # DEV-110: azd RECOMPUTES SERVICE_<NAME>_RESOURCE_EXISTS at provision time (does the service's target resource exist?) and only then persists it, so the value in the
    # env file is the one of the PREVIOUS provision. Read from the file, a what-if between the provision that created the apps and the next one predicts the placeholder image on every app
    # (8 W30 mismatches) although `azd provision` would keep the images. Default with -AzdEnvironment: compute the flags like azd, from a live read-only listing of the Container Apps of the
    # resource group (an app named as its azure.yaml `resourceName` exists -> true). -UseEnvFileExistsFlags keeps the env-file values (to reproduce what a non-azd run would send).
    if ($AzdEnvironment -and -not $UseEnvFileExistsFlags) {
        $azureYaml = [IO.File]::ReadAllText((Join-Path $infra '../azure.yaml'))
        $svcApps = [ordered]@{}
        foreach ($m in [regex]::Matches($azureYaml, '(?m)^  ([a-z0-9-]+):[ \t]*\r?\n(?:    .*\r?\n)*?    host: containerapp[ \t]*\r?\n(?:    .*\r?\n)*?    resourceName: (\S+)', 'None', [TimeSpan]::FromSeconds(10))) {
            $svcApps[$m.Groups[1].Value] = $m.Groups[2].Value.Replace('${AZURE_ENV_NAME}', [string]$EnvironmentName)
        }
        if ($svcApps.Count -eq 0) { throw 'DEV-110: no containerapp service with a resourceName found in Demo/azure.yaml.' }
        $rgName = if ($env:AZURE_RESOURCE_GROUP) { $env:AZURE_RESOURCE_GROUP } else { "rg-cs22demo-$EnvironmentName-sdc" }
        $rgThere = (& az group exists --name $rgName --subscription $SubscriptionId --only-show-errors 2>$null)
        if ($LASTEXITCODE -ne 0) { throw "DEV-110: az group exists failed for $rgName (the exists flags are not guessed; use -UseEnvFileExistsFlags to send the env-file values)." }
        $liveApps = @()
        if ([string]$rgThere -match 'true') {
            $liveApps = @(& az resource list --resource-group $rgName --resource-type 'Microsoft.App/containerApps' --subscription $SubscriptionId --query '[].name' --output tsv --only-show-errors 2>$null)
            if ($LASTEXITCODE -ne 0) { throw "DEV-110: listing the Container Apps of $rgName failed (the exists flags are not guessed; use -UseEnvFileExistsFlags to send the env-file values)." }
        }
        $result.existsFlags = [ordered]@{ source = 'live (azd-faithful, DEV-110)'; resourceGroup = $rgName; flags = [ordered]@{}; changedFromEnvFile = @() }
        foreach ($svc in $svcApps.Keys) {
            $flag = 'SERVICE_' + $svc.ToUpperInvariant().Replace('-', '_') + '_RESOURCE_EXISTS'
            $val = if ($liveApps -contains $svcApps[$svc]) { 'true' } else { 'false' }
            $before = [Environment]::GetEnvironmentVariable($flag)
            if ([string]$before -ne $val) { $result.existsFlags.changedFromEnvFile += "$flag $(if ($before) { $before } else { '(unset)' })->$val" }
            Set-ProcessEnv $flag $val
            $result.existsFlags.flags[$flag] = $val
        }
        Write-Host ("exists flags (live, as azd computes them at provision; DEV-110): {0} of {1} apps exist{2}" -f @($result.existsFlags.flags.Values | Where-Object { $_ -eq 'true' }).Count, $svcApps.Count,
            $(if ($result.existsFlags.changedFromEnvFile.Count) { "; differs from the env file: $($result.existsFlags.changedFromEnvFile -join ', ')" } else { '; same as the env file' }))
    }
    elseif ($AzdEnvironment) { $result.existsFlags = [ordered]@{ source = 'env file (-UseEnvFileExistsFlags)' } }
    if ($EnvironmentName) { Set-ProcessEnv 'AZURE_ENV_NAME' $EnvironmentName }
    Set-ProcessEnv 'AZURE_LOCATION' $Location
    # DEV-062: the Foundry account salt (main.bicepparam FOUNDRY_NAME_SALT). -FoundryNameSalt wins; otherwise the azd value;
    # with -PlaceholderEntra a sample salt fills a missing value (the preprovision hook generates the real one).
    # DEV-067: the parameter file reads it with an empty default (so `azd down` compiles without it); an empty or malformed salt
    # is refused by ARM at template validation (main.bicep foundryNameSaltChecked, 'DEV-067 guard'). -ExpectSaltGuard proves that.
    if ($ExpectSaltGuard) {
        if ($FoundryNameSalt) { throw '-ExpectSaltGuard and -FoundryNameSalt are exclusive (the guard proof needs an empty salt).' }
        Set-ProcessEnv 'FOUNDRY_NAME_SALT' $null
        Write-Host 'ExpectSaltGuard: FOUNDRY_NAME_SALT cleared for this process; PASS only if ARM refuses with the DEV-067 guard message.'
    }
    if ($FoundryNameSalt) {
        if ($FoundryNameSalt -cnotmatch '^[a-z0-9]{6}$') { throw 'FoundryNameSalt must be 6 lower-case letters or digits.' }
        Set-ProcessEnv 'FOUNDRY_NAME_SALT' $FoundryNameSalt
    }
    if ($PlaceholderEntra) {
        $ph = [ordered]@{
            NOTIFY_EMAIL              = 'noreply@example.com'
            ENTRA_WORKBENCH_CLIENT_ID = '00000000-0000-0000-0000-000000000001'
            ENTRA_PLATFORM_CLIENT_ID  = '00000000-0000-0000-0000-000000000002'
            ENTRA_PLATFORM_APP_ID_URI = 'api://00000000-0000-0000-0000-000000000002'
            ENTRA_TOOLS_CLIENT_ID     = '00000000-0000-0000-0000-000000000003'
            ENTRA_TOOLS_APP_ID_URI    = 'api://00000000-0000-0000-0000-000000000003'
            FOUNDRY_NAME_SALT         = 'smpl16'
        }
        if ($ExpectSaltGuard) { $ph.Remove('FOUNDRY_NAME_SALT') }
        foreach ($k in $ph.Keys) { if (-not [Environment]::GetEnvironmentVariable($k)) { Set-ProcessEnv $k $ph[$k]; $result.placeholders += $k } }
        if ($result.placeholders.Count) { Write-Host "placeholders (missing values only): $($result.placeholders -join ', ')" }
    }

    # ------------------------------------------------------------ 3. ARM validate or what-if (read-only)
    $common = @('deployment', 'sub', $op, '--subscription', $SubscriptionId, '--location', $Location, '--name', $DeploymentName, '--only-show-errors', '--output', 'json')
    if ($ValidationLevel) { $common += @('--validation-level', $ValidationLevel) }
    if ($WhatIf) { $common += @('--result-format', 'FullResourcePayloads', '--no-pretty-print') }
    $levelText = if ($ValidationLevel) { $ValidationLevel } else { 'Provider' }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $forms = [ordered]@{ 'parameters-only' = @('--parameters', $paramFile); 'template-and-parameters' = @('--template-file', $template, '--parameters', $paramFile) }
    $stdout = $null; $stderr = $null; $code = 1
    foreach ($form in $forms.Keys) {
        $errFile = [IO.Path]::GetTempFileName()
        try { $stdout = & az @common @($forms[$form]) 2>$errFile; $code = $LASTEXITCODE; $stderr = Get-Content -Raw $errFile } finally { Remove-Item $errFile -Force -ErrorAction SilentlyContinue }
        $result.form = $form
        # fall back only when az rejected the argument form itself (not when ARM answered with a validation error)
        if ($code -eq 0 -or ($stderr -match 'InvalidTemplate|ValidationFailed|DeploymentPreflight|"code"')) { break }
    }
    $result.seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    $wiFail = $null
    if ($ExpectSaltGuard) {
        # DEV-067 negative proof: the only acceptable outcome is an ARM refusal carrying the guard message (no parameter value is printed)
        $result.expectSaltGuard = ($code -ne 0) -and ([string]$stderr -match 'DEV-067 guard')
        $guardLine = if ([string]$stderr -match '(DEV-067 guard: .*?Nothing was deployed)') { $Matches[1] } else { $null }
        if ($result.expectSaltGuard) {
            $result.result = 'GuardRefused'
            Write-Host "PASS az deployment sub $op ($levelText level, $($result.form), $($result.seconds) s) refused the empty salt: $guardLine" -ForegroundColor Green
            $exit = 0
        } else {
            $result.result = 'GuardNotSeen'
            $result.error = [ordered]@{ exitCode = $code; message = 'expected an ARM refusal with the DEV-067 guard message' }
            Write-Host "FAIL az deployment sub $op with an empty salt: exit $code, the DEV-067 guard message was not returned$(if ($code -eq 0) { ' (the deployment would have been accepted)' })." -ForegroundColor Red
            if ($code -ne 0) { Write-Host ([string]$stderr).Trim() }
        }
    }
    elseif ($code -eq 0 -and $WhatIf) {
        # Parsed in memory only: payloads (before/after/delta) and resource IDs are never printed or written.
        $wi = ($stdout | Out-String) | ConvertFrom-Json -Depth 100 -AsHashtable
        $changes = @(@($wi['changes']) | Where-Object { $null -ne $_ })
        $typeOf = {
            param([string]$Id)
            if ($Id.StartsWith('[')) { return @{ type = '(unevaluated expression)'; name = '' } }
            $tail = ($Id -split '(?i)/providers/')[-1].Trim('/').Split('/')
            if ($tail.Count -lt 3) { return @{ type = '(scope)'; name = '' } }
            $types = [System.Collections.Generic.List[string]]::new(); $types.Add($tail[0])
            for ($k = 1; $k -lt $tail.Count; $k += 2) { $types.Add($tail[$k]) }
            @{ type = ($types -join '/').ToLowerInvariant(); name = $tail[-1] }
        }
        $byChange = [ordered]@{}; $byType = @{}; $typesByChange = [ordered]@{}
        $expected = [ordered]@{   # template literals and parameter DEFAULTS (DEV-094 mechanism, DEV-095 GPT-5.1 values: main.bicep modelGeneral / modelExam) of foundry-blocklist.bicep and foundry-rai.bicep
            'microsoft.cognitiveservices/accounts/raiblocklists' = @('bl-tipping-off')
            'microsoft.cognitiveservices/accounts/raipolicies'   = @('rai-tf-strict', 'rai-tf-strict-outbound')
            'microsoft.cognitiveservices/accounts/deployments'   = @('gpt-51-general', 'gpt-51-exam') }
        $seen = @{}
        foreach ($c in $changes) {
            $ct = [string]$c['changeType']; $byChange[$ct] = 1 + [int]($byChange[$ct] ?? 0)
            $t = & $typeOf ([string]$c['resourceId'])
            $byType[$t.type] = 1 + [int]($byType[$t.type] ?? 0)
            if ($ct -ne 'Create') { if (-not $typesByChange.Contains($ct)) { $typesByChange[$ct] = @{} }; $typesByChange[$ct][$t.type] = 1 + [int]($typesByChange[$ct][$t.type] ?? 0) }
            if ($expected.Contains($t.type) -and $expected[$t.type] -contains $t.name) { $seen["$($t.type)/$($t.name)"] = $ct }
        }
        $foundryRai = [ordered]@{}
        foreach ($t in $expected.Keys) { foreach ($n in $expected[$t]) { $foundryRai["$($t.Split('/')[-1])/$n"] = if ($seen.ContainsKey("$t/$n")) { $seen["$t/$n"] } else { 'MISSING' } } }
        $diags = @(@($wi['diagnostics']) | Where-Object { $null -ne $_ } | ForEach-Object { [ordered]@{ level = [string]$_['level']; code = [string]$_['code']; target = ([string]$_['target']).TrimEnd('/').Split('/')[-1] } })
        $potential = @(@($wi['potentialChanges']) | Where-Object { $null -ne $_ }).Count
        $actionable = $changes.Count - [int]($byChange['NoChange'] ?? 0) - [int]($byChange['Ignore'] ?? 0)
        $result.whatIf = [ordered]@{ status = [string]$wi['status']; changes = $changes.Count; actionable = $actionable; byChangeType = $byChange
            byResourceType = [ordered]@{}; nonCreateTypes = [ordered]@{}; foundryRaiPreview = $foundryRai; diagnostics = $diags; potentialChanges = $potential }
        foreach ($k in ($byType.Keys | Sort-Object)) { $result.whatIf.byResourceType[$k] = $byType[$k] }
        foreach ($ct in $typesByChange.Keys) { $result.whatIf.nonCreateTypes[$ct] = [ordered]@{}; foreach ($k in ($typesByChange[$ct].Keys | Sort-Object)) { $result.whatIf.nonCreateTypes[$ct][$k] = $typesByChange[$ct][$k] } }
        $missing = @($foundryRai.Keys | Where-Object { $foundryRai[$_] -eq 'MISSING' })
        if ([string]$wi['status'] -ne 'Succeeded') { $wiFail = "what-if status '$($wi['status'])'" }
        elseif ($missing.Count) { $wiFail = "foundry-rai/foundry-blocklist resources not previewed: $($missing -join ', ')" }
        Write-Host ("what-if ($levelText level): status {0}; {1} change(s), {2} actionable (excluding NoChange/Ignore); {3}" -f $wi['status'], $changes.Count, $actionable, (($byChange.Keys | ForEach-Object { "$_ $($byChange[$_])" }) -join ', '))
        Write-Host ("  foundry preview: {0}" -f (($foundryRai.Keys | ForEach-Object { "$_=$($foundryRai[$_])" }) -join ', '))
        foreach ($ct in $result.whatIf.nonCreateTypes.Keys) { Write-Host ("  {0}: {1}" -f $ct, (($result.whatIf.nonCreateTypes[$ct].Keys | ForEach-Object { "$_ x$($result.whatIf.nonCreateTypes[$ct][$_])" }) -join ', ')) }
        Write-Host ("  diagnostics: {0}{1}; potentialChanges: {2}" -f $diags.Count, $(if ($diags.Count) { ' (' + (($diags | ForEach-Object { "$($_.level) $($_.code) $($_.target)" }) -join '; ') + ')' } else { '' }), $potential)
    }
    if ($ExpectSaltGuard) { }   # outcome decided above (DEV-067 negative proof)
    elseif ($code -eq 0 -and -not $wiFail) {
        $state = if ($WhatIf) { $result.whatIf.status } else {
            try { $v = ($stdout | Out-String) | ConvertFrom-Json -Depth 50; $result.correlationId = [string]$v.properties.correlationId; $v.properties.provisioningState } catch { $null } }
        $result.result = 'Succeeded'
        Write-Host "PASS az deployment sub $op ($levelText level, $($result.form), $($result.seconds) s): $(if ($state) { $state } else { 'Succeeded' })$(if ($result.correlationId) { ", correlation $($result.correlationId)" })" -ForegroundColor Green
        $exit = 0
    } elseif ($wiFail) {
        $result.result = 'Failed'
        $result.error = [ordered]@{ exitCode = $code; message = $wiFail }
        Write-Host "FAIL az deployment sub $op ($levelText level, $($result.form), $($result.seconds) s): $wiFail" -ForegroundColor Red
    } else {
        $result.result = 'Failed'
        $txt = [string]$stderr
        $json = $null; $i = $txt.IndexOf('{')
        if ($i -ge 0) { try { $json = $txt.Substring($i) | ConvertFrom-Json -Depth 50 -AsHashtable } catch { $json = $null } }
        $flat = [System.Collections.Generic.List[object]]::new()
        function Add-Detail { param($E, [int]$Depth)
            if ($E -isnot [System.Collections.IDictionary]) { return }
            $inner = if ($E.Contains('error')) { $E['error'] } else { $E }
            $flat.Add([ordered]@{ depth = $Depth; code = [string]$inner['code']; message = [string]$inner['message']; target = [string]$inner['target'] })
            foreach ($d in @($inner['details'])) { Add-Detail $d ($Depth + 1) }
        }
        if ($json) { Add-Detail $json 0 }
        $tracking = ([regex]::Matches($txt, '(?i)tracking id[^0-9a-f]*([0-9a-f-]{36})') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique)
        $result.error = [ordered]@{ exitCode = $code; trackingIds = @($tracking); details = $flat; raw = $(if ($flat.Count) { $null } else { $txt.Trim() }) }
        Write-Host "FAIL az deployment sub $op ($levelText level, $($result.form), $($result.seconds) s), exit $code" -ForegroundColor Red
        if ($flat.Count) { foreach ($d in $flat) { Write-Host ("  {0}{1}: {2}" -f ('  ' * $d.depth), $d.code, $d.message) } } else { Write-Host $txt.Trim() }
    }
} catch {
    $result.result = 'Error'
    $result.error = [ordered]@{ message = $_.Exception.Message }
    Write-Host "FAIL $($_.Exception.Message)" -ForegroundColor Red
} finally {
    foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) }
    if ($EvidencePath) { $result | ConvertTo-Json -Depth 20 | Set-Content -Path $EvidencePath -Encoding utf8NoBOM; Write-Host "evidence: $EvidencePath" }
}
exit $exit
