# Dependency audit

Repeatable, read-only audit of everything the demo installs.

```
pwsh -NoProfile -File Demo/scripts/audit/Invoke-DependencyAudit.ps1                 # public registries (pypi.org, registry.npmjs.org, OSV)
pwsh -NoProfile -File Demo/scripts/audit/Invoke-DependencyAudit.ps1 -PipIndex https://packagefeedproxy.microsoft.io/pypi/simple/   # when files.pythonhosted.org is blocked
```

| What | How |
|---|---|
| Python | `pip-audit -r <lock> --require-hashes --no-deps --disable-pip` for every lock of `Demo/src/common/tools/locks.py` `SPECS` (all services, hooks venv, dataset generator, e2e browser driver, this tool) and `src/agents/build/requirements.txt` |
| Severity | pip-audit has none, so each finding is looked up in OSV (GHSA severity, else a CVSS v3 score); no answer = `UNKNOWN`, which blocks |
| npm | `npm audit` and `npm audit --omit=dev` in `Demo/src/workbench/web`; if npm cannot reach an advisory endpoint (429 from the mirror, TLS failure on the public registry) the same `package-lock.json` is checked against OSV's npm ecosystem and the report says so |
| Gate | exit 1 on a High or Critical (`-FailOn`) finding in a **runtime** set (non-dev lock, `npm audit --omit=dev`); dev-only findings are reported |
| Output | `Demo/.build/audit/audit-results.json` and `audit-results.md` (git-ignored) |

The tool venv `Demo/.build/audit-venv` is built from `requirements.lock` here (sha256 only, `--require-hashes`). Fixing a finding: raise the bound in the service's `requirements.in`, run
`python Demo/src/common/tools/locks.py regenerate [--mirror <index>]`, then `check`, `verify-public` and the service tests, and run the audit again. Tests:
`python -B -m unittest discover -s Demo/scripts/audit/tests` and `pwsh -NoProfile -File Demo/scripts/audit/tests/Test-DependencyAudit.ps1`.
