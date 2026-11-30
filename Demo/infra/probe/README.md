<!-- markdownlint-disable-file -->
# Policy-syntax probe (Consumption API Management)

an earlier revision (iac-author). Closes the design gap behind **DEV-004**: the read-only gates (`Test-ArmValidate.ps1` validate and what-if) only see the bootstrap policy, so a generated MCP policy first reached API Management at postprovision step 7, after a ~28 min Developer-tier create (gate an earlier run, **DEV-003**, correlation `ea065534-630d-425e-80cf-4fc291e384ec`). API Management compiles policy expressions when a policy is **saved**; no offline tool does that. The probe lets the harness save every generated policy on a small, long-lived service **before Gate B**.

| Item | Value |
|---|---|
| Template | `apim-policyprobe.bicep` (+ `apim-policyprobe.bicepparam`), resource-group scope, one resource |
| Service | `apim-tfdemo-pp-<uniqueString(subscription().id)>`, SKU `Consumption`, capacity 0, default region `swedencentral` |
| Resource group | `rg-tfdemo-policyprobe`, tags `purpose=policy-probe`, `azd-env=none` (on the group and the service) and the four tenant governance opt-out tags `SecurityControl`, `TrustControl`, `Automation`, `CostControl` = `Ignore` (group only, from `Demo/infra/mcaps-tags.json`) |
| Not included | no VNet, no Application Insights, no managed identity, no named value, no API (the test script creates what it needs) |
| Relation to the estate | not referenced by `Demo/infra/main.bicep`; the group does not match `cs22demo*`, so `azd down` and the skeleton teardown leave it alone |
| Cost | Consumption bills **per gateway call** (see the API Management pricing page; a monthly free grant applies). The probe receives **no** gateway call: the test only does management-plane writes (named values, APIs, policies). Idle cost is effectively zero; the named values, backends and throwaway APIs are free |
| Lifetime | long-lived between gate attempts; removed teardown or the final cleanup with `-RemoveProbe` |

## Test script: `Demo/infra/tests/Test-ApimPolicies.ps1`

Interface for the harness (exit **0** = every policy saved, **1** = any failure):

```powershell
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <sub> -Location swedencentral `
    -PolicyDir Demo/src/agents/build/out/policies -EvidencePath <out>/evidence/apim-policy-probe.json [-EnsureProbe] [-RemoveProbe] [-SelfTest]
# offline (no az call, no sign-in): parse the policies and list the placeholders it would create
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -PolicyDir Demo/src/agents/build/out/policies -DryRun [-SelfTest]
# remove the probe (the final deployment teardown or final cleanup)
pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId <sub> -RemoveProbe
```

| Switch | Effect |
|---|---|
| `-EnsureProbe` | creates the group and the service if absent (idempotent), purges a soft-deleted `apim-tfdemo-pp-*` first (API Management soft-deletes on group delete and keeps the name reserved), waits for `provisioningState` `Succeeded` (`-ProbeTimeoutMinutes`, default 45). Refuses a group of that name without tag `purpose=policy-probe`. Merges any missing tenant governance tag into an existing group (`az tag update --operation Merge`; other tags untouched) |
| `-RemoveProbe` | deletes the group (tag-guarded) and purges the soft-deleted service. With a test run, runs **after** the tests (finally block) |
| `-SelfTest` | adds the fixtures in `Demo/infra/tests/fixtures/apim-probe/` (below) |
| `-DryRun` | offline analysis only |
| `-PlaceholderValues @{ name = 'value' }` | overrides a placeholder value. Stored as a **non-secret** named value: never pass a secret |

Per file: offline analysis, placeholders, a throwaway API (`pp-<utc>-<rand>-<n>`, unique path, `https`, no subscription key, service URL `https://policy-probe.invalid`), `PUT …/apis/<id>/policies/policy` with `format=rawxml` over HTTPS to ARM (`Invoke-WebRequest` with a bearer token from `az account get-access-token`, obtained once per run and refreshed near expiry; not `az rest`, see DEV-057 below), result (on a save the policy is read back), `DELETE` of the API (finally; leftovers of an interrupted run are swept at the next start, so do not run two probe runs at once). Statuses: `PASS`, `FAIL` (HTTP 400/422 refusal by API Management: code, message, line, position, category `expression` / `reference` / `other`), `SKIPPED-TIER` (see below), `PROBE-ERROR` (no verdict was obtained: transport or token failure, client crash, 401/403/404/409/429, ARM 5xx after retries, or a 4xx without an ARM error body; never counted as a refusal; exit 1). Nothing secret is printed or written: placeholder values are dummies (only names printed), the bearer token stays in memory and is cleared at exit, messages go through a redaction filter (JWT, `Bearer`, `accessToken`, `key=`/`sig=`…), and the evidence holds the SHA-256 and line count of each file, not its text.

### Transport (DEV-057)

`az rest` is not used for ARM data calls. On Windows, az 2.93 (`python -IBm azure.cli`, cp1252 stdout) crashes with `UnicodeEncodeError` when it prints the UTF-8 BOM that API Management puts in front of a **2xx** policy PUT/GET body, and `PYTHONIOENCODING` has no effect (`-I`). Before the fix every successful save was recorded as a refusal. The script now sends every ARM call with `Invoke-WebRequest -SkipHttpErrorCheck`, decodes the body as UTF-8 with the BOM removed, retries 429 / 409 / 5xx and transport failures (Retry-After honoured, capped at 60 s), and refreshes the token once on a 401. `az` is still used for `account show`, `account get-access-token`, `cloud show`, and the `group create` / `deployment group create` / `group delete` of `-EnsureProbe` / `-RemoveProbe`. Offline unit tests: `pwsh -NoProfile -File Demo/infra/tests/Test-ApimPolicies.Transport.Tests.ps1` (stubbed az plus a loopback HTTP server: BOM bodies, the crash text, retries, 401 refresh, end-to-end `Test-OnePolicy`).
### Placeholders (left in the probe on purpose)

API Management refuses a policy that references a missing named value (and, on save, a missing backend or fragment). For each file the script discovers `{{name}}` outside XML comments, literal `backend-id` and `fragment-id`, and creates what is missing: named values with a dummy value (`secret=false`; GUID shape for `*-id`, `*oid*`; `api://…` for `*-uri`, `*audience*`; `running` for `*ks-*`; otherwise text), backends with `https://policy-probe.invalid/<id>`, fragments as an empty `<fragment></fragment>`. Existing ones are never changed. They are **kept** (no cost, faster next run, no stale value to protect: they are dummies) and go with `-RemoveProbe`. `certificate-id`, `schema-id`, `logger-id` and `authorization-provider-id` references are reported, not created (a probe certificate or logger is out of scope; none is used by the demo policies).

### Consumption tier: policy availability

Source: *Azure API Management policy reference* (`learn.microsoft.com/azure/api-management/api-management-policies`, page dated 2026-08-24, Consumption column).

| Element in the demo MCP policies | Consumption | Probe handling |
|---|---|---|
| `validate-azure-ad-token`, `authentication-managed-identity`, `trace`, `choose` / `when`, `set-variable`, `set-header`, `return-response`, `set-status`, `base` | Yes | saved as is |
| `rate-limit-by-key` | **No** | `SKIPPED-TIER` (element level) |
| `quota-by-key` | **No** | `SKIPPED-TIER` (element level) |

A Consumption-unsupported element (table `$ConsumptionUnsupported` in the script: also `llm-token-limit`, `llm-emit-token-metric`, their `azure-openai-*` names, Service Bus, Dapr and GraphQL SQL / Cosmos resolvers) is replaced **in a copy of the text only** by one `set-variable` surrogate per expression-valued attribute (so its expressions still compile) plus a comment padded with the same number of line breaks (so API Management line numbers still point at the original file). The rest of the file is still validated; the file can still `PASS`. If API Management refuses a file for a tier reason the table does not cover, the file is `SKIPPED-TIER` and **counts as a failure** (not validated): add the element to the table.

**Residual gap:** the literal attributes of `rate-limit-by-key` and `quota-by-key` (`calls`, `renewal-period`, `counter-key`) are not validated by the probe; they are only proven on the Developer tier (G0 re-run, `quota-by-key` kept). Other gaps: the throwaway API is an HTTP API, not an MCP-type API; the probe has no managed identity (a save-time check of the `authentication-managed-identity` `client-id`, not observed so far, would show as `FAIL` category `other`).

### Self-test fixtures (`-SelfTest`)

| File | Expectation | Meaning |
|---|---|---|
| `d-gs6-01-issuer-pin.expect-fail.xml` | must be **refused** with an expression error (then `PASS`) | the exact earlier-run construct, kept on line 25. If it is saved, the probe does not reproduce DEV-003 and its `PASS` results are not evidence |
| `minimal.expect-pass.xml` | must be saved | named value in a plain attribute, one simple expression, both Consumption-unsupported elements (one with an expression attribute, so the surrogate path is exercised). If it fails, the probe itself is broken |
| `h1-no-double-slash.diag.xml` | informational | hypothesis H1 below: the earlier-run condition without `//` |
| `fix-shape-multistatement.diag.xml` | informational | the fix shape proposed in report 6 (plain-attribute tenant, concatenated issuers, `@{ … return …; }`, raw quotes in a single-quoted attribute) |

`*.diag.xml` results (`INFO-SAVED` / `INFO-REFUSED`) never change the exit code.

**Hypothesis H1 (unproven):** with `format=rawxml`, API Management scans an attribute expression before XML decoding; with C# literals written as `&quot;`, the scanner does not see string delimiters and the `//` of `https://` starts a C# line comment that swallows the closing parentheses (position 31 = the `(` of `@(`). The dry run flags this shape as lint `H1-rawxml-quot-double-slash` (warning only). The two diagnostic fixtures confirm or refute H1 on the first live run.

## Rights

Contributor on `rg-tfdemo-policyprobe` for the tests; subscription scope for `-EnsureProbe` (group create, purge) and `-RemoveProbe`. The deployer SPN `tf-demo-deployer-skel` creates the azd resource group at subscription scope, so it is expected to have both; the deployer confirms on the first `-EnsureProbe` (an authorization failure is reported as `FAIL` with the ARM message).
