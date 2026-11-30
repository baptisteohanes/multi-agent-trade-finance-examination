# Demo/tests/e2e: end-to-end scenario runner and cross-service tests

Runs the **52 scenarios** of `Demo/data/dataset/scenarios/*.yaml` (23 `tier: critical`, 29 `best-effort`) against the **deployed** estate through its public API only, asserts each scenario's
`expected.runtime` block and its `verified_by_oracle` block on **structured fields** (states, gates, HTTP statuses, finding categories and clauses, holds, AML alerts, payments, notices, journal,
tipping-off terms; never model prose), and runs the security, edge and cost tests of Details section 17 that a machine outside the VNet can honestly run. Written by the developer (no Azure call was
made); **run by the deployer** (`Demo/scripts/smoke/Run-Scenarios.ps1`).

**Synthetic data only. Nothing here writes a token, a password or document text to a file, a log, a result or an environment variable.**

## Run it

```text
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Bootstrap                       once: creates Demo/.build/e2e-venv (uv, hash-pinned generator lock)
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Mode Dry                        no estate: every scenario maps to steps and checks; coverage summary (add -Markdown for the table)
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Mode CrossCheck                 static: tool list = catalogue, schema copies = agent schemas, no mock/stub/demo-clock marker
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -RunDate 2026-11-23 -Mode Run -Critical -SeedFirst
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Mode Run -Scenario HP-1,RJ-1 -ExtraRoles examiner:SecondApprover,sharia:Compliance.Officer
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Mode Security -RmRef PRS-20261123-AB12CD
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Mode All                                   cross-checks, security tests, then all 52 scenarios
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Mode Run -SigningMethod ropc-optin -IHaveACaExclusion   only after a Conditional Access exclusion
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Critical -AutoSignIn -SignInCheck          sign-in check: all 11 personas sign in once (+ a step-up for the gate signers); no scenario, no estate route; out/<stamp>/signin-check.md|json; exit 1 on any failure
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -AutoSignIn -SignInCheck -Personas rm,sharia -NoStepUp   only some personas, first sign-in only
```

Direct module use (what the wrapper calls): `python -m tfe2e <list|dry-run|packs|run|security|all|crosscheck> [--env demo] [--run-date YYYY-MM-DD] [--critical] [--scenario ID,ID]`, from `Demo/tests/e2e` in the e2e environment.
`-PlanOnly` prints the exact command and starts nothing. Results go to `Demo/tests/e2e/out/<UTC stamp>/` (gitignored): `results/<ID>.json`, `gates.jsonl`, `summary.json`, `summary.md`, `security.json`, `security.md`.

Order of a run: **warm-up first** (`Demo/scripts/hooks/warm-up.ps1`), then the scenarios. A pool of at most **1 concurrent presentation by default** (config `concurrency`, override `--concurrency` / `-Concurrency`, max 4; the default was 2 until the model 429 storm of the diagnosis, RC-2, is re-measured) runs the scenarios that change nothing global;
scenarios that change a simulator switch (SC-7, RL-3), the screening list (SC-8) or an agent kill switch (WF-2, WF-2b) run **alone** afterwards and restore what they changed after the snapshot.
429 and 5xx are retried with exponential backoff and jitter (`Retry-After` honoured; a POST is never re-sent after a 5xx). Every selected scenario runs in one pass: there is no per-day presentation
limit, no wave and no `Reset-Demo.ps1` between scenarios. **(changed, 2026-11-27)** The daily presentation ceiling of 48 was removed at the product owner's request, and with it the 46-presentation
waves, the reset between waves, `-DailyUsed`, and the `DAILY_BUDGET` and `DAILY_CEILING` skips. `summary.json` keeps `presentations_registered` as a plain count.

## Persona sign-in (`signingMethod`, decision D14)

| Mode | What happens | Rules |
|---|---|---|
| `recorded-interactive` (default) | A **headed Edge** (Playwright, `channel=msedge`) opens the Entra authorize endpoint of `tf-workbench-demo` (authorization code + PKCE, redirect = the workbench origin, which is a registered SPA redirect). **You** sign in as the demo user and complete MFA (by default; see the next row for the unattended variant). The runner aborts the redirect (so the SPA never consumes the code), reads the code and redeems it itself with an `Origin` header. First sign-in per persona uses `prompt=login`; every step-up uses `prompt=login` and a positive `max_age` (default 180 s, `TF_STEPUP_MAX_AGE`, `off` = none; never `max_age=0`, which makes Entra loop back to the credential prompt). A step-up token whose `auth_time` is older than 200 s is refused. | No password is typed or seen by the runner. A token is cached per persona **in memory** and reused for a step-up only while its `auth_time` is younger than 200 s (the services accept 300 s). The signed-in account's roles are checked against the persona (wrong account = error). Gate evidence records `auth_time_age_s`. Per-persona browser profiles live under `%LOCALAPPDATA%\cs22-demo\<env>\` and are deleted at the end. |
| `recorded-interactive` + `--auto-sign-in` (wrapper `-AutoSignIn`) | The same headed Edge window and the same authorize request, but the runner **types the user name and the Temporary Access Pass itself** (`tfe2e/signin.py`): user name or pre-filled `login_hint`, account picker, *Other ways to sign in* / *Sign-in options*, *Use a Temporary Access Pass* (English and French), the pass, **No** to *Stay signed in?*. Every step-up still opens a fresh `prompt=login` sign-in (server rule unchanged). `--pre-sign-in` signs every persona of the selection in once first. | The passes arrive **once on stdin** (the wrapper reads the DPAPI file of `New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient`, checks `expiresUtc` and names every persona without a pass or with an expired one before anything starts); they live in a masked, non-serialisable object, are registered with `redact()` so no message can carry them, are never an argument, environment variable, file, log, result, screenshot or trace, and are zeroed at the end of the run. Bounded loops, reason codes (`TAP_REJECTED`, `TAP_EXPIRED`, `CONDITIONAL_ACCESS_BLOCK`, `SIGNIN_LOOP`, `UNRECOGNISED_PAGE`, `REGISTRATION_REQUIRED`, `PASSWORD_CHANGE_REQUIRED`, `MFA_METHOD_NOT_TAP`, …); first-sign-in registration nudges are skipped (bounded), never filled in; a refused pass is never retried; no fallback to the operator. Cannot be combined with `ropc-optin`. |
| `ropc-optin` (flag `-IHaveACaExclusion`) | Password flow against the dormant `tf-demo-smoke` public client, **only** if the tenant owner granted a Conditional Access MFA exclusion for the demo-user group. | Passwords come from the operator-only DPAPI file of `New-EntraUsers.ps1 -IncludeSmokeClient` (outside the repo) or a SecureString prompt, are **piped** (stdin) to the runner and kept in memory only. Never a file, argument, environment variable or log. |

App-only (`Svc.*`) tokens are never used and never sign a gate: the runner holds none. A gate scenario with no evidence record is a failure, never a skip.

## What is automated, what is not

A check that cannot be evaluated from outside the VNet is a **SKIP with a reason code**, never a pass. Codes: `NOT_OBSERVABLE` (no public signal), `NO_DIRECT_SERVICE_ACCESS` (needs a `Svc.*` token, a signed JWS or
SQL), `NEEDS_EXTRA_ROLE` (needs `New-EntraUsers.ps1 -GrantExtraRole`), `NOT_AUTOMATED` (possible, not built: best-effort variants), `SEED_OP_UNAVAILABLE`, `EICAR_WITHHELD`.
A scenario is `PASS` (all checks pass; `coverage: full`, `partial` when some checks were recorded skips, or `unit-test` when a service's own tests are the evidence and nothing ran in the estate: `evidence: unit-test`, RL-5 only), `FAIL` (classified `model-dependent`, `timing`, `deterministic` or `harness`) or `SKIP` (with the code).
The critical verdict is `PASS`, `PASS_WITH_GAPS`, `BLOCKED` (a critical scenario skipped) or `FAIL`.

**Intake.** The workflow starts at registration but waits (state `RECEIVED`) for `intake_complete` before it analyses anything, so the runner registers the presentation, registers every pack document, and then calls
`POST /api/presentations/{ref}/submit` ("Submit for examination", TradeOps), exactly as the SPA does. (A pack's last document may instead carry `"complete_intake": true`, which raises the same event.) The five-banking-day
clock runs from registration and is not paused. The runner never waits for an extraction that was not requested; a refused submission fails the scenario at once with the server's code.

| Scenario | Tier | Automation | Needs | Recorded gaps |
|---|---|---|---|---|
| HP-1, HP-2, HP-4, RJ-1, RJ-9, RJ-12, SH-1, SH-6, SH-7, SC-1, SC-9, WF-5, WF-6, WF-8 | critical | automated | none | none (HP-1: the deletion of Foundry conversations is not observable; WF-3 below) |
| WF-3 | critical | automated, partial proxy | none | block-level confidence cap (proxy: lowest field confidence); XSS render in a browser (`NOT_OBSERVABLE`: API side asserts the string is carried as data, CSP in T8) |
| WF-1b | critical | automated | none | `pending_timers` (Durable timers are internal) |
| WF-2, WF-2b | critical | automated, runs alone | none | APIM 403 for the stopped agent (`NO_DIRECT_SERVICE_ACCESS`), the APIM named-value writer (`NOT_OBSERVABLE`; T5 role listing covers it) |
| SC-10 | critical | partial | extra role `sharia:Compliance.Officer` | wrong-audience token (`NO_DIRECT_SERVICE_ACCESS`); same-person G2/G3 is skipped without the extra role |
| RL-1b | critical | partial | extra role `examiner:SecondApprover` | tampered `apr.signer_history` and the payment hub / hold-release second checks (`NO_DIRECT_SERVICE_ACCESS`) |
| RL-4 | critical | partial | none | replay of a used G4 token (needs the JWS) |
| RL-5 | critical | **unit-test evidence** (`evidence: unit-test`, not run against the estate) | the payment hub's `.venv` (or `--unit-python`) | the live refusal is not reproduced: the hub fills the instruction from the approved case, so an evidence-hash mismatch needs a direct call to the hub with an altered instruction, and no workbench action or documented seed operation (`set-switch`, `list-update`, `expire-fee-quote`) can change the case after the G4 signature (the orchestration releases at once, and an expired quote re-opens G4 with a new quote, gate and token instead of mismatching). The runner runs `Demo/src/sim-payment-hub/tests/test_checks.py::test_rl5_a_g4_token_over_another_payment_is_refused` and `::test_a_g4_token_bound_to_an_older_fee_quote_does_not_authorise_a_new_quote` (both assert `EVIDENCE_MISMATCH`, no nonce spent, no instruction released) and reports `PASS` with `evidence: unit-test` and `coverage: unit-test`; the critical verdict is then at best `PASS_WITH_GAPS` and the summary lists `critical.unit_test_evidence: [RL-5]`. A failing test is `FAIL`; tests that cannot run here are `SKIP UNIT_EVIDENCE_UNAVAILABLE` (verdict `BLOCKED`); `--no-unit-evidence` restores the old `SKIP NO_DIRECT_SERVICE_ACCESS`. Proving the live refusal is left (a hub call from inside the VNet) |
| INT-1 | critical | automated | seed with `-IncludeEicar` and pass `-IncludeEicar` | `SKIP EICAR_WITHHELD` otherwise |
| 29 best-effort scenarios | best-effort | automated except RJ-11 (`fault_modes`, `investigation_term_variant`), SC-4 (`variant_ambiguous`), SH-5 (`variant_observations`), RL-3 (`hold open` and `rescreen hit` reasons), WF-1 (`chained_timer_to`) | SC-7 and RL-3 need the seed hook | listed in `python -m tfe2e dry-run --markdown` |

`python -m tfe2e dry-run --markdown` prints the live table for every scenario.

Steps the scenario files leave implicit are done by the runner and recorded as implied: the examiner's field review before any step that needs the examination phase (one action per field, no bulk), the
refusal issuance record when a scenario ends in `SEALED` after `REFUSED`, G2 before the G4 attempt of RL-1b.

## Security, edge and cost tests (`Mode Security`, Details section 17)

| Test | What it asserts | From where |
|---|---|---|
| T1-unauth, T1-wrong-role, T1-user-on-svc | generated from the **route registries of all 9 apps** (123 routes): no token = 401 on every route; a wrong role = 403 on every workbench route for every persona that is not allowed; unregistered routes = 403; a persona's user token is refused on every service route | public endpoints |
| T2-forged-approver, T2-stale-auth, T2-operator-no-role | an approver in the sign body is refused (422, fields named); a token older than 300 s (+60 s) is refused with `STALE_AUTH`; the operator cannot get a token for `tf-platform-demo` | persona tokens, `az` |
| T2-agent-mi, T3, T4, T5-apim-policy-put | agent/project MI token, tampered `signer_history`, verifier signing, workbench MI PUT of an APIM policy | **SKIP `NO_DIRECT_SERVICE_ACCESS`** (the implementation GS-06 and the services' own tests); T5-role-listing covers the workbench's absent APIM role through ARM |
| T6-password-grep, T6-user-roles | no password pattern in the repo, `.azure/` and run logs; the 11 users hold no Azure role | local files, `az` |
| T8-edge, T8-upload-allow-list | strict CSP, nosniff, no CORS; HTML, EXE and SVG uploads are refused | workbench |
| T9 (WF-5, WF-8, `-RmRef`) | the RM crawl of **every GET route of the registry** (reachable and refused) scanned with the multilingual `tfdemo_common.tipping_off` list, plus the notice feed, plus the RM projection `{presentation_ref, status}` | workbench |
| T10-image-digests, T10-pip-audit, T10-npm-audit, T10-log-jwt-prefix | `@sha256:` in every live image (Container Apps and jobs); no known pip advisory (pip-audit gives no severity) and no High/Critical npm advisory; zero JWT-shaped strings in the logs after the run | `az`, `pip-audit`, `npm`, `az rest` to Log Analytics (missing tool, timeout or no network = SKIP with the reason; see the runbook's security section) |
| T12 | a re-ingested pack shows `layout_status = cache_hit` (helper `layout_cache_hit`; run it on a second HP-1 presentation) | workbench |
| T13-blob, T13-keyvault, T13-sql | Blob (`AuthorizationFailure`) and Key Vault (`ForbiddenByConnection`) refused by the network; SQL is `inconclusive` without a TDS client (GS-09 covers it) | operator machine |
| X-tools, X-schemas, X-no-mocks | 21 tools on 8 servers equal in catalogue, OpenAPI and adapter routes; 6 output-schema copies equal the agent schemas; no mock, stub or demo-clock marker in 187 service source files | local files |

## Tests of the runner (no Azure, no network)

```text
cd Demo/tests/e2e
..\..\.build\e2e-venv\Scripts\python.exe -m pytest                       # 260 tests, about 85 s (17 of them drive a real headless Chromium against the fake Entra pages; the payment hub's own RL-5 tests run once too, when its .venv exists)
# optional, operator side only: the headed-browser sign-in driver, hash-pinned (requirements-browser.lock, generated by Demo/src/common/tools/locks.py)
uv pip install --python ..\..\.build\e2e-venv\Scripts\python.exe --require-hashes -r requirements-browser.lock
pwsh -NoProfile -File ../../scripts/smoke/tests/Test-Smoke.ps1           # wrapper: arguments, password rules, culture, DPAPI round trip
```

`tests/fake_estate.py` is an in-memory workbench behind the transport interface. It enforces the **real** workbench route registry (default deny, role allow-lists, step-up) and simulates the workflow from the
scenario files' own expectations; tests break one behaviour at a time (`mutations`) to prove the assertion engine and the runner notice (SoD removed, bulk confirm, RM leak, stuck case, stale-auth check removed,
unexpected finding, throttling). The fake is not evidence about the deployed estate: **the real run is.**

| File | Covers |
|---|---|
| `tests/test_checks.py` | the assertion engine family by family, pass and fail, skips with reason codes, model-dependent flags |
| `tests/test_mapping.py` | dry run: 52 files, 23 critical, every action and every `expected.runtime` key mapped, coverage table, packs, oracle inheritance |
| `tests/test_runner_fake.py` | full runs against the fake: critical set, hooks and restores, exclusivity, concurrency, rerun, one pass without a reset, results without tokens |
| `tests/test_security.py` | every T-test against closed, open and leaky fakes, registries, static cross-checks |
| `tests/test_auth.py`, `tests/test_browser.py` | PKCE, authorize URL, redirect parsing, step-up freshness, wrong account, opt-in password flow, the Playwright driver against a fake module |
| `tests/test_autosignin.py` | unattended sign-in (`--auto-sign-in`): the Temporary Access Pass source and its expiry check, the page state machine (English and French, loops, errors, bounded retries), the provider, the CLI (`actors`, `--pre-sign-in`) and secret hygiene (no pass in stdout, stderr, results, `gates.jsonl` or logs) |
| `tests/test_autosignin_browser.py` + `tests/fake_entra.py` | the same flow in a real headless Chromium against a local HTML fake of the Entra pages (user name, picker, "Other ways to sign in", "Use a Temporary Access Pass", "Stay signed in?", wrong and expired pass, Conditional Access block, loop, transient error, unknown page, consent, registration nudge skipped / mandatory registration / forced password change / verification page without a pass option). Skipped when no browser can start |
| `tests/test_signin_interrupts.py` | the first-sign-in interrupt states (English and French, bounded skips, fast-fail reason codes `REGISTRATION_REQUIRED`, `PASSWORD_CHANGE_REQUIRED`, `MFA_METHOD_NOT_TAP`, regression of the existing states), the generic per-persona plumbing for all 11 personas (pass, UPN, step-up), `reauthenticate`, and the `signin-check` command (report, exit code, no estate call, no secret) |
| `tests/test_http.py`, `tests/test_config_cli_hygiene.py` | backoff, 429/5xx, concurrency cap, redaction, configuration, hook command lines, CLI, secret hygiene |

## Layout

`tfe2e/`: `scenarios.py` (files, packs), `plan.py` (dry run, coverage), `steps.py` (actions), `checks.py` (assertion engine), `evidence.py` (run record, snapshot), `runner.py` (run, rerun, waves, results),
`api.py` (workbench client), `auth.py` and `browser.py` (sign-in), `signin.py` (unattended Entra sign-in with the Temporary Access Pass: TAP source, page state machine), `http.py`, `seedops.py` (hooks), `unit_evidence.py` (RL-5: the payment hub's own tests as `evidence: unit-test`), `security.py`, `crosschecks.py`, `suite.py`, `cli.py`. The pack catalogue (credit reference, presentation date,
amount, blob names per scenario) is resolved with the dataset generator (`tfdemo_dataset.packs.scenario_packs`, deterministic per run date, no PDF rendered), exactly as the seed does in the job;
`python -m tfe2e packs --run-date ... --out catalogue.json` writes it for a machine without the generator.
