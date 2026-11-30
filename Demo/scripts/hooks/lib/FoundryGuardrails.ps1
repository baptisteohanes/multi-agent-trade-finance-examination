#requires -Version 7.0
<#
.SYNOPSIS
    Foundry blocklist items written by the postprovision hook (DEV-012, an earlier run). Dot-source after HookCommon.ps1; defines functions only.
.DESCRIPTION
    Demo/infra/modules/ai/foundry.bicep declares the account, the `bl-tipping-off` blocklist and the RAI policies that reference it, but NOT the
    blocklist items: ARM what-if reads each declared item with a single-item GET and the Cognitive Services RP answers HTTP 400 (empty body) to
    GET .../raiBlocklists/<list>/raiBlocklistItems/<item> (the list GET works), so every what-if of an existing estate failed.
    Set-FoundryBlocklistItems writes the items from the SAME source file the Bicep reads (Demo/infra/modules/ai/guardrails/bl-tipping-off.json,
    `items[].name`, `items[].properties.pattern`, `items[].properties.isRegex`):
      * one list GET (never a single-item GET), then one idempotent ARM PUT per item that is missing or differs (nothing is written when the live
        list already matches),
      * a read-back of the list: every source item must be present with the same pattern and isRegex, otherwise the hook stops,
      * live items that are not in the source are reported, never deleted.
    Control plane only (management.azure.com) with a fresh `az account get-access-token` per call (Invoke-Arm), so it works the same for the
    interactive operator and for DEMO_AUTH_MODE=Spn (the certificate service principal signed in to az). It must run before the agents are
    deployed (postdeploy) or used: postprovision step 0.
#>
Set-StrictMode -Version Latest

$script:FoundryRaiApiVersion = '2025-06-01'   # the API version Demo/infra/modules/ai/foundry-blocklist.bicep (raiBlocklists) and foundry-rai.bicep (raiPolicies, model deployments) use; foundry.bicep only calls them (DEV-049)

function Get-FoundryBlocklistSourcePath {
    return (Join-Path (Get-DemoRoot) 'infra/modules/ai/guardrails/bl-tipping-off.json')
}

function Read-FoundryBlocklistSource {
    <#
    .SYNOPSIS Reads and validates the blocklist source file. Returns @{ name; items = @(@{ name; pattern; isRegex }) }.
    .NOTES    The blocklist name is the last segment of the pack's `name` (`<account placeholder>/bl-tipping-off`), the same literal foundry.bicep uses.
              Item names go into a URL path, so they are restricted to [A-Za-z0-9_.-]{1,64}; duplicates, empty patterns and non-boolean isRegex are refused.
    #>
    param([string]$Path = (Get-FoundryBlocklistSourcePath))
    if (-not (Test-Path -LiteralPath $Path)) { throw "Blocklist source $Path does not exist." }
    $src = Get-Content -LiteralPath $Path -Raw -Encoding utf8 | ConvertFrom-Json -Depth 20
    $full = [string](Get-Prop $src 'name' '')
    $name = ($full -split '/')[-1]
    if ($name -notmatch '^[A-Za-z0-9_.-]{1,64}$') { throw "Blocklist source ${Path}: invalid blocklist name '$full'." }
    $items = [System.Collections.Generic.List[hashtable]]::new()
    $seen = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($i in @(Get-Prop $src 'items' @())) {
        $n = [string](Get-Prop $i 'name' '')
        $p = Get-Prop $i 'properties'
        $pattern = Get-Prop $p 'pattern'
        $isRegex = Get-Prop $p 'isRegex'
        if ($n -notmatch '^[A-Za-z0-9_.-]{1,64}$') { throw "Blocklist source ${Path}: invalid item name '$n'." }
        if (-not $seen.Add($n)) { throw "Blocklist source ${Path}: duplicate item name '$n'." }
        if ($pattern -isnot [string] -or [string]::IsNullOrWhiteSpace($pattern)) { throw "Blocklist source ${Path}: item '$n' has no pattern." }
        if ($isRegex -isnot [bool]) { throw "Blocklist source ${Path}: item '$n' has no boolean isRegex." }
        $items.Add(@{ name = $n; pattern = $pattern; isRegex = $isRegex })
    }
    if ($items.Count -eq 0) { throw "Blocklist source $Path has no items." }
    return @{ name = $name; items = $items.ToArray() }
}

function Get-FoundryBlocklistId {
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$AccountName, [Parameter(Mandatory)][string]$BlocklistName)
    return (Get-ArmId -Rg $ResourceGroup -Provider 'Microsoft.CognitiveServices' -Path "accounts/$AccountName/raiBlocklists/$BlocklistName")
}

function Get-FoundryBlocklistItems {
    <# The live items of a blocklist through the LIST call only (a single-item GET answers HTTP 400, DEV-012). Returns a name -> @{ pattern; isRegex } map (case-insensitive names). #>
    param([Parameter(Mandatory)][string]$BlocklistId, [string]$ApiVersion = $script:FoundryRaiApiVersion)
    $map = [ordered]@{}
    $page = Invoke-Arm -Method GET -IdPath "$BlocklistId/raiBlocklistItems" -ApiVersion $ApiVersion
    $guard = 0
    while ($null -ne $page) {
        foreach ($v in @(Get-Prop $page 'value' @())) {
            $p = Get-Prop $v 'properties'
            $map[[string](Get-Prop $v 'name')] = @{ pattern = (Get-Prop $p 'pattern'); isRegex = (Get-Prop $p 'isRegex') }
        }
        $next = [string](Get-Prop $page 'nextLink' '')
        if (-not $next -or ++$guard -gt 50) { break }
        $page = Invoke-AzRest -Method GET -Url $next
    }
    return $map
}

function Test-FoundryBlocklistItemEqual {
    param([Parameter(Mandatory)][hashtable]$Source, $Live)
    if ($null -eq $Live) { return $false }
    return (([string]$Live.pattern -ceq [string]$Source.pattern) -and ($Live.isRegex -is [bool]) -and ([bool]$Live.isRegex -eq [bool]$Source.isRegex))
}

function Set-FoundryBlocklistItems {
    <#
    .SYNOPSIS Idempotently writes the blocklist items of the source file to the live blocklist (ARM PUT per missing or different item) and verifies them by a list read-back.
    .OUTPUTS  @{ blocklist; total; created; updated; unchanged; extra = @(names) }
    .NOTES    Retries a PUT on 409 (another operation on the account), 429, 5xx and transport errors; any other failure stops the hook.
    #>
    param(
        [Parameter(Mandatory)][string]$ResourceGroup,
        [Parameter(Mandatory)][string]$AccountName,
        [string]$SourcePath = (Get-FoundryBlocklistSourcePath),
        [string]$ApiVersion = $script:FoundryRaiApiVersion,
        [int]$MaxAttempts = 5,
        [int]$RetrySeconds = 10
    )
    $src = Read-FoundryBlocklistSource -Path $SourcePath
    $blId = Get-FoundryBlocklistId -ResourceGroup $ResourceGroup -AccountName $AccountName -BlocklistName $src.name
    $bl = Invoke-Arm -Method GET -IdPath $blId -ApiVersion $ApiVersion -AllowFail
    if (Test-AzFailed $bl) { throw "Blocklist $($src.name) on account $AccountName cannot be read (HTTP $($bl.ExitCode)): $($bl.Error). It is created by Demo/infra/modules/ai/foundry.bicep: provision first." }

    $live = Get-FoundryBlocklistItems -BlocklistId $blId -ApiVersion $ApiVersion
    $result = @{ blocklist = $src.name; total = $src.items.Count; created = 0; updated = 0; unchanged = 0; extra = @() }
    foreach ($item in $src.items) {
        $cur = if ($live.Contains($item.name)) { $live[$item.name] } else { $null }
        if (Test-FoundryBlocklistItemEqual -Source $item -Live $cur) { $result.unchanged++; continue }
        $body = @{ properties = @{ pattern = $item.pattern; isRegex = $item.isRegex } }
        for ($attempt = 1; ; $attempt++) {
            $r = Invoke-Arm -Method PUT -IdPath "$blId/raiBlocklistItems/$($item.name)" -ApiVersion $ApiVersion -Body $body -AllowFail
            if (-not (Test-AzFailed $r)) { break }
            $retryable = ($r.ExitCode -in @(-1, 409, 429, 500, 502, 503, 504))
            if (-not $retryable -or $attempt -ge $MaxAttempts) { throw "Blocklist item $($src.name)/$($item.name) could not be written (HTTP $($r.ExitCode), attempt $attempt): $($r.Error)" }
            Write-Warn "Blocklist item $($item.name): HTTP $($r.ExitCode), retry $attempt of $($MaxAttempts - 1) in $RetrySeconds s."
            Start-Sleep -Seconds $RetrySeconds
        }
        if ($null -eq $cur) { $result.created++ } else { $result.updated++ }
    }

    # read-back through the list (never a single-item GET)
    $after = Get-FoundryBlocklistItems -BlocklistId $blId -ApiVersion $ApiVersion
    $bad = @($src.items | Where-Object { -not (Test-FoundryBlocklistItemEqual -Source $_ -Live $(if ($after.Contains($_.name)) { $after[$_.name] } else { $null })) } | ForEach-Object { $_.name })
    if ($bad.Count) { throw "Blocklist $($src.name) read-back: $($bad.Count) item(s) missing or different after the write: $($bad -join ', ')." }
    $srcNames = [System.Collections.Generic.HashSet[string]]::new([string[]]@($src.items | ForEach-Object { $_.name }), [StringComparer]::OrdinalIgnoreCase)
    $result.extra = @($after.Keys | Where-Object { -not $srcNames.Contains([string]$_) })
    if ($result.extra.Count) { Write-Warn "Blocklist $($src.name) holds $($result.extra.Count) item(s) that are not in the source (kept, not deleted): $($result.extra -join ', ')." }
    return $result
}
