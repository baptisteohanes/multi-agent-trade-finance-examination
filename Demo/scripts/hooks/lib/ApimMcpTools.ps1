#requires -Version 7.0
<#
.SYNOPSIS
    DEV-113: the MCP tool sets of API Management, checked statically against the build output and live after a provision. Dot-source after HookCommon.ps1
    (the live check needs Invoke-Arm, Test-AzFailed, Get-Prop and $script:ApimMcpApiVersion; the static functions need nothing else and are also used by Demo/infra/tests/Test-ArmValidate.ps1).
.DESCRIPTION
    Why: the final deployment RC redeploy failed on ONE tool description longer than 1000 characters. The MCP server PUT had already emptied
    the tool sets (the API contract carries `mcpTools`; see Demo/infra/modules/apim/apim.bicep), so 19 of 21 tools stayed missing, and neither the what-if nor any check said so.
      * Static (offline): Read-DemoMcpToolContract + Test-DemoMcpToolContract. Source = Demo/src/agents/build/out: tool-catalogue.json (servers and tool names, the agents' contract) and
        openapi/<server>.openapi.json (operationId and description: what apim.bicep writes). Limits = Get-DemoMcpToolLimits (Learn ARM reference, apis/tools@2025-09-01-preview).
      * Live (read-only, postprovision): Assert-DemoMcpToolSets reads `apis/<server>/tools` of every server and FAILS the hook when a server does not expose EXACTLY its expected tool set,
        listing the missing and unexpected tools. Nothing is written; the remedy is a provision with a valid build output (the agents must not be deployed against an incomplete server).
      * DEV-114: the server's `mcpTools` (apim.bicep) is the ONLY writer of the tools. The RP creates a new tool under a resource name it generates, so the live check compares
        tool ENTITIES by displayName (the MCP tool name) and operation, and a tool carried by two entities fails (the former `tools` child loop added a named twin of every new tool).
        Invoke-DemoMcpDuplicateToolCleanup (wrapper lib/Remove-DemoMcpDuplicateTools.ps1) is the one-time, gated clean-up of such twins; plan only unless -Apply -ApprovalRef.
#>
Set-StrictMode -Version Latest

function Get-DemoMcpToolLimits {
    <# The limits APIM enforces on an MCP tool and its server (Microsoft.ApiManagement/service/apis/tools and service/apis, 2025-09-01-preview, Learn ARM template reference). Lengths are
       .NET string lengths (UTF-16 code units), as the RP counts them. The final deployment RC failure message: "MCP tool description must be 1000 characters or less." #>
    return [ordered]@{
        DescriptionMax  = 1000
        NameMax         = 80
        NamePattern     = '^(\w+|\w[\w\-]+\w)$'   # apis/tools name pattern `(^[\w]+$)|(^[\w][\w\-]+[\w]$)`; the displayName (= name here) must be letters, digits, `_` and `-` (max 300)
        DisplayNameMax  = 300
        ServerNameMax   = 80                      # apis name (2025-09-01-preview)
        ServerPathMax   = 400                     # apis path
    }
}

function Read-DemoMcpToolContract {
    <#
    .SYNOPSIS Pure read of the build output. Returns @{ servers = [ordered]@{ <server> = @( @{ name; description; catalogueDescription; inOpenApi; inCatalogue } ) }; problems = @(<text>) }.
    .NOTES    A server or tool present on one side only is a problem (apim.bicep derives the tools from the OpenAPI; the agents allow-list the catalogue names).
    #>
    param([Parameter(Mandatory)][string]$OutDir)
    $problems = [System.Collections.Generic.List[string]]::new()
    $catPath = Join-Path $OutDir 'tool-catalogue.json'
    if (-not (Test-Path -LiteralPath $catPath)) { throw "DEV-113: $catPath not found (run the build: python Demo/src/agents/build/build.py)." }
    $cat = [IO.File]::ReadAllText($catPath) | ConvertFrom-Json -AsHashtable -Depth 100
    $servers = [ordered]@{}
    foreach ($s in @($cat['servers'])) {
        $sn = [string]$s['server']
        if ($servers.Contains($sn)) { $problems.Add("server $sn appears twice in tool-catalogue.json"); continue }
        $tools = [ordered]@{}
        foreach ($t in @($s['tools'])) {
            $tn = [string]$t['name']
            if ($tools.Contains($tn)) { $problems.Add("$sn/$tn appears twice in tool-catalogue.json"); continue }
            $tools[$tn] = [ordered]@{ name = $tn; description = $null; catalogueDescription = [string]$t['description']; inOpenApi = $false; inCatalogue = $true }
        }
        $oaPath = Join-Path (Join-Path $OutDir 'openapi') "$sn.openapi.json"
        if (-not (Test-Path -LiteralPath $oaPath)) { $problems.Add("openapi/$sn.openapi.json is missing (apim.bicep loads it)") }
        else {
            $oa = [IO.File]::ReadAllText($oaPath) | ConvertFrom-Json -AsHashtable -Depth 100
            foreach ($p in @($oa['paths'].Keys)) {
                $op = $oa['paths'][$p]['post']
                if ($null -eq $op) { $problems.Add("openapi/$sn.openapi.json path $p has no POST operation (every adapter operation is POST)"); continue }
                $tn = [string]$op['operationId']
                if (-not $tools.Contains($tn)) { $tools[$tn] = [ordered]@{ name = $tn; description = $null; catalogueDescription = $null; inOpenApi = $false; inCatalogue = $false } }
                if ($tools[$tn].inOpenApi) { $problems.Add("$sn/$tn is two operations of openapi/$sn.openapi.json"); continue }
                $tools[$tn].inOpenApi = $true; $tools[$tn].description = [string]$op['description']
            }
        }
        $servers[$sn] = @($tools.Values)
    }
    $oaDir = Join-Path $OutDir 'openapi'
    if (Test-Path -LiteralPath $oaDir) {
        foreach ($f in @(Get-ChildItem -LiteralPath $oaDir -Filter '*.openapi.json' -File)) { $sn = $f.Name -replace '\.openapi\.json$', ''; if (-not $servers.Contains($sn)) { $problems.Add("openapi/$($f.Name) has no server in tool-catalogue.json") } }
    }
    return @{ servers = $servers; problems = @($problems) }
}

function Test-DemoMcpToolContract {
    <#
    .SYNOPSIS Pure. The APIM MCP limits and the catalogue/OpenAPI agreement for every server and tool. Returns the list of violations (empty = pass).
    .PARAMETER ExpectedServers  The server names the estate deploys (Get-DemoAgentServers); a server missing from or added to the build output is a violation.
    #>
    param([Parameter(Mandatory)]$Contract, [string[]]$ExpectedServers)
    $L = Get-DemoMcpToolLimits
    $v = [System.Collections.Generic.List[string]]::new()
    foreach ($p in @($Contract.problems)) { $v.Add([string]$p) }
    if ($ExpectedServers) {
        foreach ($s in $ExpectedServers) { if (-not $Contract.servers.Contains($s)) { $v.Add("server $s (deployed by apim.bicep and the agents) is not in the build output") } }
        foreach ($s in @($Contract.servers.Keys)) { if ($s -notin $ExpectedServers) { $v.Add("server $s of the build output is not one of the deployed servers ($($ExpectedServers -join ', '))") } }
    }
    foreach ($sn in @($Contract.servers.Keys)) {
        if ($sn.Length -gt $L.ServerNameMax) { $v.Add("server name $sn is $($sn.Length) characters (APIM API name max $($L.ServerNameMax))") }
        if ($sn.Length -gt $L.ServerPathMax) { $v.Add("server path $sn is $($sn.Length) characters (APIM API path max $($L.ServerPathMax))") }
        $tools = @($Contract.servers[$sn])
        if ($tools.Count -eq 0) { $v.Add("server $sn has no tool") }
        foreach ($t in $tools) {
            $id = "$sn/$($t.name)"
            if (-not $t.inCatalogue) { $v.Add("$id is an OpenAPI operation but not a tool of tool-catalogue.json") }
            if (-not $t.inOpenApi) { $v.Add("$id is a catalogue tool but not an operation of openapi/$sn.openapi.json (APIM would not create it)"); continue }
            if (-not $t.name -or $t.name.Length -gt $L.NameMax -or $t.name -cnotmatch $L.NamePattern) { $v.Add("$id`: tool name must be 1-$($L.NameMax) characters of letters, digits, '_' and '-' (not starting or ending with '-')") }
            $len = if ($null -eq $t.description) { 0 } else { $t.description.Length }
            if ($len -eq 0) { $v.Add("$id`: empty description") }
            elseif ($len -gt $L.DescriptionMax) { $v.Add("$id`: description is $len characters; APIM refuses more than $($L.DescriptionMax) (`"MCP tool description must be $($L.DescriptionMax) characters or less.`")") }
            if ($t.inCatalogue -and $null -ne $t.catalogueDescription -and $t.catalogueDescription -cne $t.description) { $v.Add("$id`: the OpenAPI description (what APIM serves to the model) differs from the tool-catalogue.json description; regenerate the build output") }
        }
    }
    return @($v)
}

function Get-DemoMcpExpectedToolSets {
    <# Pure. [ordered]@{ <server> = sorted tool names } from a contract (catalogue names that are also OpenAPI operations). #>
    param([Parameter(Mandatory)]$Contract)
    $out = [ordered]@{}
    foreach ($sn in @($Contract.servers.Keys)) { $out[$sn] = @(@($Contract.servers[$sn]) | Where-Object { $_.inCatalogue -and $_.inOpenApi } | ForEach-Object { [string]$_.name } | Sort-Object) }
    return $out
}

function Compare-DemoMcpToolSet {
    <# Pure. Expected and live tool sets per server. Returns one entry per server that differs: @{ server; expected; live; missing = @(); unexpected = @() } (empty array = all servers exact). #>
    param([Parameter(Mandatory)][System.Collections.IDictionary]$Expected, [Parameter(Mandatory)][System.Collections.IDictionary]$Live)
    $diff = [System.Collections.Generic.List[object]]::new()
    foreach ($sn in @($Expected.Keys)) {
        $exp = @($Expected[$sn] | ForEach-Object { [string]$_ })
        $liv = @(if ($Live.Contains($sn)) { @($Live[$sn] | ForEach-Object { [string]$_ }) })   # @(if ...): an empty array returned by `if` unrolls to $null (strict mode)
        $missing = @($exp | Where-Object { $_ -cnotin $liv } | Sort-Object)
        $unexpected = @($liv | Where-Object { $_ -cnotin $exp } | Sort-Object)
        if ($missing.Count -or $unexpected.Count) { $diff.Add([pscustomobject]@{ server = $sn; expected = $exp.Count; live = $liv.Count; missing = $missing; unexpected = $unexpected }) }
    }
    return @($diff)
}

function ConvertTo-DemoMcpOperationKey {
    <# Pure. `<api>/<operation>` (lower case) of an operation resource ID (`…/apis/<api>/operations/<op>`), or '' when the value is not one. ARM IDs are case-insensitive; the RP may normalise the casing (A05). #>
    param([AllowNull()][AllowEmptyString()][string]$OperationId)
    if ([string]::IsNullOrEmpty($OperationId)) { return '' }
    $m = [regex]::Match($OperationId, '(?i)/apis/([^/]+)/operations/([^/?]+)$')
    if (-not $m.Success) { return '' }
    return ('{0}/{1}' -f $m.Groups[1].Value, $m.Groups[2].Value).ToLowerInvariant()
}

function Get-DemoMcpExpectedOperationKey {
    <# Pure. The operation apim.bicep links a tool to: `<server>-rest/<tool>` (the REST API imported from openapi/<server>.openapi.json; operation name = operationId = tool name, GS-02). #>
    param([Parameter(Mandatory)][string]$Server, [Parameter(Mandatory)][string]$Tool)
    return ('{0}-rest/{1}' -f $Server, $Tool).ToLowerInvariant()
}

function Get-DemoMcpLiveTools {
    <#
    .SYNOPSIS Read-only. The tool ENTITIES of one MCP server (`GET apis/<server>/tools`, 2025-09-01-preview, following nextLink): @( [pscustomobject]@{ name; displayName; operation } ), sorted by
              displayName then name. `name` is the resource name (the tool name, or an ID the RP generated: DEV-114), `displayName` is the MCP tool name, `operation` = ConvertTo-DemoMcpOperationKey.
              A transient failure is retried; a 404 (server missing) or a persistent failure THROWS: an unreadable server is never reported as "no tools" or as "complete".
    #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [Parameter(Mandatory)][string]$Server, [int]$Attempts = 4, [int]$BaseDelaySeconds = 5)
    $tools = [System.Collections.Generic.List[object]]::new()
    $path = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service/$ApimName/apis/$Server/tools"
    $pages = 0
    while ($path -and $pages -lt 20) {
        $pages++
        $r = $null
        for ($i = 1; $i -le $Attempts; $i++) {
            $r = Invoke-Arm -Method GET -IdPath $path -ApiVersion $script:ApimMcpApiVersion -AllowFail
            if (-not (Test-AzFailed $r)) { break }
            if ($r.ExitCode -eq 404) { throw "DEV-113: MCP server $Server does not exist in $ApimName (HTTP 404 on its tools). The provision did not create it; nothing can use it." }
            if ($i -lt $Attempts) { $d = $BaseDelaySeconds * [math]::Pow(2, $i - 1); Write-Warn "Reading the tools of $Server failed (HTTP $($r.ExitCode)); attempt $i of $Attempts, retrying in $d s."; if ($d -gt 0) { Start-Sleep -Seconds $d } }
        }
        if (Test-AzFailed $r) { throw "DEV-113: cannot read the tools of MCP server $Server in $ApimName after $Attempts attempts (last HTTP $($r.ExitCode): $(([string]$r.Error).Split("`n")[0])). The tool sets are NOT verified; re-run the hook once API Management answers." }
        foreach ($t in @(Get-Prop $r 'value' @())) {
            $n = [string](Get-Prop $t 'name' '')
            if (-not $n) { continue }
            $props = Get-Prop $t 'properties' $null
            $dn = if ($null -ne $props) { [string](Get-Prop $props 'displayName' '') } else { '' }
            $op = if ($null -ne $props) { [string](Get-Prop $props 'operationId' '') } else { '' }
            $tools.Add([pscustomobject]@{ name = $n; displayName = $dn; operation = (ConvertTo-DemoMcpOperationKey -OperationId $op) })
        }
        $next = [string](Get-Prop $r 'nextLink' '')
        $path = if ($next) { ([uri]$next).PathAndQuery -replace '([?&])api-version=[^&]*&?', '$1' -replace '[?&]$', '' } else { $null }
    }
    return @($tools | Sort-Object -Property @{ Expression = { $_.displayName } }, @{ Expression = { $_.name } })
}

function Get-DemoMcpServerToolNames {
    <# Read-only. The tool names the MCP server's own contract lists (`GET apis/<server>`, `properties.mcpTools[].name`, 2025-09-01-preview): what the single writer (apim.bicep `mcpTools`) set. Throws on failure. #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [Parameter(Mandatory)][string]$Server)
    $path = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service/$ApimName/apis/$Server"
    $r = Invoke-Arm -Method GET -IdPath $path -ApiVersion $script:ApimMcpApiVersion -AllowFail
    if (Test-AzFailed $r) { throw "DEV-114: cannot read MCP server $Server in $ApimName (HTTP $($r.ExitCode): $(([string]$r.Error).Split("`n")[0]))." }
    $props = Get-Prop $r 'properties' $null
    $mt = if ($null -ne $props) { @(Get-Prop $props 'mcpTools' @()) } else { @() }
    return @($mt | ForEach-Object { [string](Get-Prop $_ 'name' '') } | Where-Object { $_ } | Sort-Object)
}

function Compare-DemoMcpToolEntities {
    <#
    .SYNOPSIS Pure (DEV-114). Expected tool names per server against the live tool ENTITIES per server (Get-DemoMcpLiveTools shape). The MCP tool a client sees is the entity's displayName, so the
              comparison is by displayName AND operation, and every tool must be exactly ONE entity. Returns one entry per server that differs:
              @{ server; expected; live; missing = @(); unexpected = @(); duplicates = @( @{ tool; entities = @(<resource names>) } ); wrongOperation = @(<text>) } (empty array = all servers exact).
    .NOTES    missing: no entity carries the tool's displayName. unexpected: an entity whose displayName (or, when it has none, resource name) is not a tool of the build output. duplicates: a tool
              carried by more than one entity (the earlier-revision state: a generated-ID entity of the server PUT plus a named one of the former `tools` child loop). wrongOperation: an entity of an expected
              tool linked to another operation than `<server>-rest/<tool>`.
    #>
    param([Parameter(Mandatory)][System.Collections.IDictionary]$Expected, [Parameter(Mandatory)][System.Collections.IDictionary]$Live)
    $diff = [System.Collections.Generic.List[object]]::new()
    foreach ($sn in @($Expected.Keys)) {
        $exp = @($Expected[$sn] | ForEach-Object { [string]$_ })
        $ents = @(if ($Live.Contains($sn)) { @($Live[$sn]) })   # @(if ...): an empty array returned by `if` unrolls to $null (strict mode)
        $byTool = [ordered]@{}
        foreach ($e in $ents) {
            $key = if ([string]$e.displayName) { [string]$e.displayName } else { [string]$e.name }
            if (-not $byTool.Contains($key)) { $byTool[$key] = [System.Collections.Generic.List[object]]::new() }
            $byTool[$key].Add($e)
        }
        $missing = @($exp | Where-Object { -not $byTool.Contains($_) } | Sort-Object)
        $unexpected = @(@($byTool.Keys) | Where-Object { $_ -cnotin $exp } | Sort-Object)
        $dups = @(@($byTool.Keys) | Where-Object { $byTool[$_].Count -gt 1 } | Sort-Object | ForEach-Object { [pscustomobject]@{ tool = $_; entities = @($byTool[$_] | ForEach-Object { [string]$_.name } | Sort-Object) } })
        $wrongOp = [System.Collections.Generic.List[string]]::new()
        foreach ($tn in @($exp | Where-Object { $byTool.Contains($_) })) {
            $want = Get-DemoMcpExpectedOperationKey -Server $sn -Tool $tn
            foreach ($e in $byTool[$tn]) { if ([string]$e.operation -ne $want) { $wrongOp.Add("$tn (entity $($e.name)) -> $(if ($e.operation) { $e.operation } else { 'no operation' }), expected $want") } }
        }
        if ($missing.Count -or $unexpected.Count -or $dups.Count -or $wrongOp.Count) {
            $diff.Add([pscustomobject]@{ server = $sn; expected = $exp.Count; live = $ents.Count; missing = $missing; unexpected = $unexpected; duplicates = $dups; wrongOperation = @($wrongOp) })
        }
    }
    return @($diff)
}

function Get-DemoMcpDuplicateToolPlan {
    <#
    .SYNOPSIS Pure (DEV-114). The one-time clean-up of duplicate tool entities: per server and tool, KEEP one entity and list the others for deletion. Returns
              @{ delete = @( @{ server; name; displayName; operation; keep } ); keep = @( @{ server; tool; name } ); blocked = @(<text>); untouched = @(<text>) }.
    .NOTES    Keep rule (the shape the earlier-revision server PUT provably matched and left alone: extraction's get_layout_result / get_presentation_documents): the entity whose resource name IS the tool
              name (name = displayName = the server's mcpTools name) with the expected operation; otherwise the first by resource name with the expected operation. A group with no entity on the
              expected operation is BLOCKED (nothing deleted there: the next provision rewrites it). An entity whose resource name the server's own `mcpTools` lists is never deleted (BLOCKED).
              Tools the build output does not define are left alone (untouched: the single writer removes them on the next server PUT; step 0b fails until then). Nothing is deleted for a server
              that has a missing tool (BLOCKED: provision first).
    .PARAMETER Referenced  [ordered]@{ <server> = @(<mcpTools names of the server GET>) }.
    #>
    param([Parameter(Mandatory)][System.Collections.IDictionary]$Expected, [Parameter(Mandatory)][System.Collections.IDictionary]$Live, [System.Collections.IDictionary]$Referenced = @{})
    $delete = [System.Collections.Generic.List[object]]::new(); $keep = [System.Collections.Generic.List[object]]::new()
    $blocked = [System.Collections.Generic.List[string]]::new(); $untouched = [System.Collections.Generic.List[string]]::new()
    foreach ($sn in @($Expected.Keys)) {
        $exp = @($Expected[$sn] | ForEach-Object { [string]$_ })
        $ents = @(if ($Live.Contains($sn)) { @($Live[$sn]) })
        $refs = @(if ($Referenced.Contains($sn)) { @($Referenced[$sn] | ForEach-Object { [string]$_ }) })
        $groups = [ordered]@{}
        foreach ($e in $ents) {
            $key = if ([string]$e.displayName) { [string]$e.displayName } else { [string]$e.name }
            if (-not $groups.Contains($key)) { $groups[$key] = [System.Collections.Generic.List[object]]::new() }
            $groups[$key].Add($e)
        }
        $missing = @($exp | Where-Object { -not $groups.Contains($_) })
        if ($missing.Count) { $blocked.Add("$sn`: tools missing ($($missing -join ', ')); nothing is deleted on this server, provision first"); continue }
        foreach ($tn in @($groups.Keys | Sort-Object)) {
            $g = @($groups[$tn] | Sort-Object -Property name)
            if ($tn -cnotin $exp) { $untouched.Add("$sn/$tn ($(@($g | ForEach-Object { $_.name }) -join ', ')): not a tool of the build output; the next server PUT removes it"); continue }
            $want = Get-DemoMcpExpectedOperationKey -Server $sn -Tool $tn
            $ok = @($g | Where-Object { [string]$_.operation -eq $want })
            if ($ok.Count -eq 0) { $blocked.Add("$sn/$tn`: no entity on operation $want ($(@($g | ForEach-Object { "$($_.name) -> $($_.operation)" }) -join ', ')); nothing deleted, provision first"); continue }
            $k = @($ok | Where-Object { [string]$_.name -ceq $tn })
            $kept = if ($k.Count) { $k[0] } else { $ok[0] }
            $keep.Add([pscustomobject]@{ server = $sn; tool = $tn; name = [string]$kept.name })
            foreach ($e in $g) {
                if ([object]::ReferenceEquals($e, $kept)) { continue }
                if ([string]$e.name -cin $refs) { $blocked.Add("$sn/$tn`: entity $($e.name) is listed by the server's mcpTools; it is never deleted"); continue }
                $delete.Add([pscustomobject]@{ server = $sn; name = [string]$e.name; displayName = [string]$e.displayName; operation = [string]$e.operation; keep = [string]$kept.name })
            }
        }
    }
    return @{ delete = @($delete); keep = @($keep); blocked = @($blocked); untouched = @($untouched) }
}

function Get-DemoMcpExpectedFromBuild {
    <# The expected tool sets from the build output, after the limit and consistency check (throws on a violation). Shared by Assert-DemoMcpToolSets and Invoke-DemoMcpDuplicateToolCleanup. #>
    param([string]$OutDir, [string[]]$ExpectedServers)
    if (-not $OutDir) { $OutDir = Join-Path (Get-DemoRoot) 'src/agents/build/out' }
    if (-not $ExpectedServers) { $ExpectedServers = @((Get-DemoAgentServers).Values | ForEach-Object { $_ }) }
    $contract = Read-DemoMcpToolContract -OutDir $OutDir
    $violations = @(Test-DemoMcpToolContract -Contract $contract -ExpectedServers $ExpectedServers)
    if ($violations.Count) { throw "DEV-113: the build output $OutDir breaks the APIM MCP limits or is inconsistent ($($violations.Count)): $($violations -join '; '). Fix Demo/src/agents/build (build.py --check), regenerate out/ and provision again." }
    return (Get-DemoMcpExpectedToolSets -Contract $contract)
}

function Assert-DemoMcpToolSets {
    <#
    .SYNOPSIS Fail-closed check after a provision (read-only): every MCP server exposes EXACTLY the tools of the build output, each as ONE entity (displayName = tool name) on its operation
              `<server>-rest/<tool>`. Throws with the missing, unexpected, duplicated and mis-linked tools listed per server. Returns @{ servers; tools; entities } on success.
    .NOTES    The build output is checked against the APIM limits first (a violation there means the provision that just ran could not have written the tools: fix the build, not APIM).
              DEV-114: compared by displayName and operation, not by resource name: the single writer (the server's `mcpTools`, apim.bicep) creates a new tool under a resource
              name the RP generates. A tool carried by two entities FAILS (the earlier-revision state); the remedy is lib/Remove-DemoMcpDuplicateTools.ps1 (plan, then -Apply under approval).
    #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [string]$OutDir, [string[]]$ExpectedServers, [int]$Attempts = 4, [int]$BaseDelaySeconds = 5)
    $expected = Get-DemoMcpExpectedFromBuild -OutDir $OutDir -ExpectedServers $ExpectedServers
    $live = [ordered]@{}
    foreach ($sn in @($expected.Keys)) { $live[$sn] = @(Get-DemoMcpLiveTools -ResourceGroup $ResourceGroup -ApimName $ApimName -Server $sn -Attempts $Attempts -BaseDelaySeconds $BaseDelaySeconds) }
    $diff = @(Compare-DemoMcpToolEntities -Expected $expected -Live $live)
    $total = (@($expected.Values | ForEach-Object { @($_).Count }) | Measure-Object -Sum).Sum
    $entities = (@($live.Values | ForEach-Object { @($_).Count }) | Measure-Object -Sum).Sum
    if ($diff.Count) {
        $lines = foreach ($d in $diff) {
            $parts = @("$($d.server) live $($d.live) entities for $($d.expected) tools")
            if ($d.missing.Count) { $parts += "missing: $($d.missing -join ', ')" }
            if ($d.unexpected.Count) { $parts += "unexpected: $($d.unexpected -join ', ')" }
            if ($d.duplicates.Count) { $parts += "duplicated: $(@($d.duplicates | ForEach-Object { "$($_.tool) x$($_.entities.Count) [$($_.entities -join ', ')]" }) -join ', ')" }
            if ($d.wrongOperation.Count) { $parts += "wrong operation: $($d.wrongOperation -join ', ')" }
            $parts -join '; '
        }
        $missingTotal = (@($diff | ForEach-Object { $_.missing.Count }) | Measure-Object -Sum).Sum
        $dupTotal = (@($diff | ForEach-Object { @($_.duplicates | ForEach-Object { $_.entities.Count - 1 }) } ) | Measure-Object -Sum).Sum
        $remedy = if ($dupTotal -gt 0) { "Duplicates: run scripts/hooks/lib/Remove-DemoMcpDuplicateTools.ps1 -EnvironmentName <env> (plan), then with -Apply -ApprovalRef <approval> under the gate, then azd provision again." } else { 'Fix the cause (the provision log names the refused tool) and run azd provision again; it rewrites every server with its complete tool set.' }
        throw "DEV-113: MCP tool sets of $ApimName are NOT what the build output defines ($missingTotal of $total tools missing, $dupTotal duplicate entities, $(@($diff).Count) of $(@($expected.Keys).Count) servers differ): $($lines -join ' | '). Do NOT deploy the agents (they would be created against incomplete or ambiguous servers). $remedy"
    }
    return @{ servers = @($expected.Keys).Count; tools = $total; entities = $entities }
}

function Invoke-DemoMcpDuplicateToolCleanup {
    <#
    .SYNOPSIS DEV-114 one-time clean-up. Reads every MCP server (`GET apis/<server>` for its mcpTools, `GET apis/<server>/tools`), builds Get-DemoMcpDuplicateToolPlan and prints it.
              PLAN ONLY unless -Apply. With -Apply (needs -ApprovalRef): refuses when anything is BLOCKED, re-reads each entity right before deleting it (same displayName and operation, and the kept
              entity still present), deletes it (`DELETE apis/<server>/tools/<name>`, If-Match *), then re-reads every server and verifies with Compare-DemoMcpToolEntities.
              Returns @{ mode; approvalRef; plan; deleted = @(); verified }.
    #>
    param([Parameter(Mandatory)][string]$ResourceGroup, [Parameter(Mandatory)][string]$ApimName, [switch]$Apply, [string]$ApprovalRef, [string]$OutDir, [string[]]$ExpectedServers, [int]$BaseDelaySeconds = 5)
    if ($Apply -and [string]::IsNullOrWhiteSpace($ApprovalRef)) { throw 'DEV-114: -Apply deletes APIM tool entities (an APIM write): it needs -ApprovalRef <the gate approval reference>. Run without -Apply for the plan.' }
    $expected = Get-DemoMcpExpectedFromBuild -OutDir $OutDir -ExpectedServers $ExpectedServers
    $live = [ordered]@{}; $refs = [ordered]@{}
    foreach ($sn in @($expected.Keys)) {
        $refs[$sn] = @(Get-DemoMcpServerToolNames -ResourceGroup $ResourceGroup -ApimName $ApimName -Server $sn)
        $live[$sn] = @(Get-DemoMcpLiveTools -ResourceGroup $ResourceGroup -ApimName $ApimName -Server $sn -BaseDelaySeconds $BaseDelaySeconds)
    }
    $plan = Get-DemoMcpDuplicateToolPlan -Expected $expected -Live $live -Referenced $refs
    foreach ($sn in @($expected.Keys)) {
        $d = @($plan.delete | Where-Object { $_.server -eq $sn })
        Write-Host ("  {0,-26} mcpTools {1,2} | entities {2,2} | delete {3,2} | keep {4,2}" -f $sn, @($refs[$sn]).Count, @($live[$sn]).Count, $d.Count, @($plan.keep | Where-Object { $_.server -eq $sn }).Count)
        foreach ($x in $d) { Write-Host ("      DELETE apis/{0}/tools/{1}  (displayName {2}, operation {3}; keeps {4})" -f $sn, $x.name, $x.displayName, $x.operation, $x.keep) }
    }
    foreach ($b in $plan.blocked) { Write-Warn "BLOCKED $b" }
    foreach ($u in $plan.untouched) { Write-Host "  untouched: $u" -ForegroundColor Gray }
    $result = [ordered]@{ mode = $(if ($Apply) { 'apply' } else { 'plan' }); approvalRef = $ApprovalRef; plan = $plan; deleted = @(); verified = $null }
    if (-not $Apply) { return $result }
    if (@($plan.blocked).Count) { throw "DEV-114: the clean-up is BLOCKED ($(@($plan.blocked).Count)): $($plan.blocked -join ' | '). Nothing was deleted." }
    $deleted = [System.Collections.Generic.List[string]]::new()
    foreach ($x in $plan.delete) {
        $base = "/subscriptions/$($script:DemoConst.SubscriptionId)/resourceGroups/$ResourceGroup/providers/Microsoft.ApiManagement/service/$ApimName/apis/$($x.server)/tools"
        $cur = Invoke-Arm -Method GET -IdPath "$base/$($x.name)" -ApiVersion $script:ApimMcpApiVersion -AllowFail
        if ((Test-AzFailed $cur) -and $cur.ExitCode -eq 404) { Write-Warn "$($x.server)/$($x.name) is already gone."; continue }
        if (Test-AzFailed $cur) { throw "DEV-114: cannot re-read $($x.server)/$($x.name) before deleting it (HTTP $($cur.ExitCode)); stopped after $($deleted.Count) deletions." }
        $cp = Get-Prop $cur 'properties' $null
        $curDn = if ($null -ne $cp) { [string](Get-Prop $cp 'displayName' '') } else { '' }
        $curOp = ConvertTo-DemoMcpOperationKey -OperationId $(if ($null -ne $cp) { [string](Get-Prop $cp 'operationId' '') } else { '' })
        if ($curDn -cne $x.displayName -or $curOp -ne $x.operation) { throw "DEV-114: $($x.server)/$($x.name) changed since the plan (displayName $curDn, operation $curOp); stopped after $($deleted.Count) deletions. Re-run the plan." }
        $kp = Invoke-Arm -Method GET -IdPath "$base/$($x.keep)" -ApiVersion $script:ApimMcpApiVersion -AllowFail
        if (Test-AzFailed $kp) { throw "DEV-114: the entity to keep, $($x.server)/$($x.keep), is not readable (HTTP $($kp.ExitCode)); $($x.name) is NOT deleted. Stopped after $($deleted.Count) deletions." }
        $null = Invoke-Arm -Method DELETE -IdPath "$base/$($x.name)" -ApiVersion $script:ApimMcpApiVersion -Headers @('If-Match=*')
        $deleted.Add("$($x.server)/$($x.name)")
        Write-Step "deleted apis/$($x.server)/tools/$($x.name) ($($x.displayName); kept $($x.keep)); approval $ApprovalRef"
    }
    $result.deleted = @($deleted)
    $after = [ordered]@{}
    foreach ($sn in @($expected.Keys)) { $after[$sn] = @(Get-DemoMcpLiveTools -ResourceGroup $ResourceGroup -ApimName $ApimName -Server $sn -BaseDelaySeconds $BaseDelaySeconds) }
    $diff = @(Compare-DemoMcpToolEntities -Expected $expected -Live $after)
    $result.verified = ($diff.Count -eq 0)
    if ($diff.Count) { Write-Warn "after the clean-up $($diff.Count) server(s) still differ: $(@($diff | ForEach-Object { $_.server }) -join ', '). The next azd provision (single writer) rewrites them; step 0b verifies." }
    else { Write-Step "clean-up verified: every tool of the build output is exactly one entity on its operation ($(@($after.Values | ForEach-Object { @($_).Count }) | Measure-Object -Sum | Select-Object -ExpandProperty Sum) entities on $(@($after.Keys).Count) servers)." }
    return $result
}
