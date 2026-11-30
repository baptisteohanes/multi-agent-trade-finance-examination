# Demo/scripts/smoke: wrapper of the end-to-end scenario runner

Settings: the wrapper reads `DEMO_TENANT_DOMAIN` (the persona user-name domain; `-UpnDomain` overrides it) from your environment or the azd environment file and stops with the `azd env set` command when neither is given. See [Demo/README.md](../../README.md#configuration-variables).

`Run-Scenarios.ps1` is the operator entry point for `Demo/tests/e2e` (documentation: [Demo/tests/e2e/README.md](../../tests/e2e/README.md)). Written by the developer, **run by the deployer** as the
interactive MFA operator. It makes no Azure call itself; the runner it starts talks to the deployed workbench and, through `Seed-Demo.ps1`, `Invoke-SeedOperation.ps1`, `Reset-Demo.ps1` and `warm-up.ps1`, to the `ops-runner` job.

```text
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -Mode Dry                                    # no estate
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -RunDate 2026-11-23 -Mode Run -Critical -SeedFirst
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Mode All -ExtraRoles examiner:SecondApprover,sharia:Compliance.Officer
pwsh -NoProfile -File Demo/scripts/smoke/Run-Scenarios.ps1 -EnvironmentName demo -Mode Run -PlanOnly   # prints the command, starts nothing
```

| Parameter | Meaning |
|---|---|
| `-Mode Dry / Run / Security / All / Packs / CrossCheck / List` | what to run (`Dry`, `CrossCheck`, `List`, `Packs` need no estate) |
| `-EnvironmentName`, `-RunDate` | azd environment (reads `Demo/.azure/<env>/.env`, the keys the hooks use); the run date the seed used (default: today, invariant culture); must be inside the calendar coverage |
| `-Critical`, `-Scenario HP-1,RJ-1` | filters: the 23 demo-critical scenarios, or explicit ids (an unknown id is an error) |
| `-SeedFirst`, `-IncludeEicar`, `-ResetFirst` | run `Seed-Demo.ps1` first (the EICAR file of INT-1 is withheld unless `-IncludeEicar` in the seed AND here); `Reset-Demo.ps1 -Force` before the run |
| `-SigningMethod recorded-interactive` (default) | headed browser, you sign in and complete MFA per persona and per step-up |
| `-SigningMethod ropc-optin -IHaveACaExclusion` | only after a Conditional Access MFA exclusion; passwords from the DPAPI file or a SecureString prompt, piped to the runner, never stored |
| `-AutoSignIn` | **unattended** (opt-in): the runner types the user name and the Temporary Access Pass itself, at the first sign-in and at every step-up. The passes come from the operator-only DPAPI file written by `New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient`; the wrapper checks every persona of the selection (missing, expired, expiring within 20 minutes: nothing is started) and pipes them to the runner on stdin only. Cannot be combined with `ropc-optin` |
| `-PreSignIn` | warm phase: every persona of the selected scenarios signs in once before the first scenario (automatic with `-AutoSignIn`, by you otherwise) |
| `-ExtraRoles examiner:SecondApprover,sharia:Compliance.Officer` | the optional live-demo roles granted by `New-EntraUsers.ps1 -GrantExtraRole` (RL-1b and SC-10 need them; the console and wrong-role matrices account for them) |
| `-Concurrency`, `-WaitScale`, `-NoRerun`, `-NoSeedOps`, `-SkipWarmup` | concurrent presentations (**default 1** until the model 429 storm of the diagnosis, RC-2, is re-measured; override 1 to 4, the old default was 2); multiplies every wait; no model-dependent rerun; no scenario hooks; no warm-up |

Fail-fast rules of the runner (RC-3 of the diagnosis): the wait for the extraction stops at once with `EXTRACTION_EMPTY` when the case is EXTRACTED with no extracted field (certain with the `EXTRACTION_NEEDS_HUMAN` overlay, after three polls without it)
and with `EXTRACTION_BLOCKED` (reason quoted) when the case parks in the manual queue with any other reason; `MODEL_RATE_LIMITED` and `MODEL_CAPACITY_BUSY` are classed `throttled`. Neither is rerun. A model-dependent or timing rerun is only started after the previous attempt's agent step has settled
(waits at most `rerun_settle_timeout`, 300 s x `-WaitScale`; otherwise the rerun is not started and the scenario reports `RERUN_NOT_STARTED`).
| `-RmRef` | a seeded SC-1 presentation for the standalone RM crawl of `-Mode Security` |
| `-Ref` | a `tradeops` case still at intake (state `RECEIVED`) for the T8 upload allow-list test of `-Mode Security`; without it the first such case `tradeops` can list is used, else the test SKIPs (`NEEDS_PRESENTATION`) |
| `-Bootstrap` | create `Demo/.build/e2e-venv` with `uv` from the hash-pinned generator lock (the pack catalogue needs the generator's libraries) and install the hash-pinned browser lock `Demo/tests/e2e/requirements-browser.lock` (Playwright, for the interactive sign-in); on an existing environment it installs the browser lock only if Playwright is missing |

Passwords and Temporary Access Passes: the wrapper refuses to put one in an argument (a test asserts the command line cannot carry a secret), never writes one, never sets an environment variable for one, and never logs one. Every date and
number is formatted with the invariant culture (a non-English Windows locale can change number formats). Unattended run: [scenario runner runbook](../../docs/runbook/scenario-runner.md#unattended-sign-in--autosignin).

Tests: `pwsh -NoProfile -File Demo/scripts/smoke/tests/Test-Smoke.ps1` (41 checks, no network).
