# Demo/scripts/seed: seed-demo, reset-demo, sync-user-directory

The operator machine cannot reach the private SQL, Blob or Key Vault endpoints, so every data step runs **inside the VNet in the `ops-runner` job** (ADR-006, `interfaces.md` section 20). Two parts:

| Part | Where | What |
|---|---|---|
| Operator side (PowerShell) | `Seed-Demo.ps1`, `Reset-Demo.ps1`, `Sync-UserDirectory.ps1`, `Invoke-SeedOperation.ps1`, `lib/SeedCommon.ps1` | non-secret arguments, `Invoke-OpsRunner`, result check, a record file `.azure/<env>/seed-<kind>-<UTC>.json` (status and counts only) |
| Job side (Python) | `payload/tfdemo_seed/` (staged into the image as `/payload/seed`) | `main(mode, args)` for the modes `seed`, `reset`, `sync-user-directory`; SQL and Blob only through `ops_runner.context` |

No firewall rule, no public access, no local call to SQL, Blob or Key Vault. The seed **prepares** packs; registering presentations stays a workbench action of the trade operations officer.

## Flows

**seed-demo** `./Seed-Demo.ps1 [-RunDate 2026-11-23] [-Scenarios HP-1,SC-1] [-SkipPacks] [-IncludeEicar] [-SyncUsers] [-PlanOnly]`

1. The run date (default today) is checked against the dataset's calendar coverage on this machine (run dates 2026-08-31 to 2027-05-02) and again in the job, before any write.
2. In the job: reference tables in `LOAD_ORDER` (upsert by `TABLE_KEYS`), `doc.field_catalogue` (insert-if-absent, as docs-service does), the baseline sanctions-list versions (a version a scenario added is removed), scenario-owned rows of the credit references of the run (what the run no longer defines is deleted, the rest upserted; other credit references are never touched), simulator switches at their defaults, `DEMO_RUN_DATE` and `DEMO_SEEDED_AT`, and the packs: `scenario-packs/<pack_id>/NN-<key>.pdf`, `<pack_id>/pack.json` and `_index/scenario-index.json` (run date, scenario to pack map, credit references, withheld files). Packs are deterministic for a run date, so the layout cache keeps hitting.
3. The EICAR file of INT-1 is **withheld** unless `-IncludeEicar` (`eicar: true`); the index names what was withheld.

**reset-demo** `./Reset-Demo.ps1 [-RunDate ...] [-NoReseed] [-SkipPacks] [-Force] [-SkipInstances] [-PurgeInstances] [-InstanceWaitSeconds n]` (asks for confirmation; the prompt names the number of workflow instances), and `./Reset-Demo.ps1 -InstancesOnly -Before <UTC> [-PurgeInstances] [-PlanOnly]` (instance cleanup only, no data reset)

* **Workflow (Durable Task Scheduler) instances, before the SQL reset:** lists the task hub (`DTS_ENDPOINT`, `TASK_HUB_NAME`) with the DTS dashboard API (`POST /v1/taskhubs/orchestrations/query`, header `x-taskhub`, token for resource `https://durabletask.io` from the current `az` context, role Durable Task Data Contributor), gracefully terminates every non-terminal instance (`POST .../orchestrations/addhistoryevents` with an `executionTerminated` event, reason `reset-demo <UTC stamp>`) and waits until each is terminal. A failure stops the run before any data is deleted unless `-Force`; a re-run only finds what is left. `-PlanOnly` lists and changes nothing.
* **After the SQL reset, with `-PurgeInstances`:** purges (`DELETE .../orchestrations/<id>`, one instance each) the terminal instances created before the reset started. Instances created later are never purged. This route is taken from the dashboard's own client and is not yet proven live, so it is opt-in. `-SkipInstances` leaves the instances alone.
* `-InstancesOnly -Before <UTC>`: only that instance step, for instances left by an earlier reset (older than `-Before`; a future time is refused). No job, no SQL.
* The record gains `instances_terminated`, `instances_purged`, `failures` (`seed-reset-<UTC>.json`; `seed-instances-<UTC>.json` for `-InstancesOnly` and for a run stopped before the data reset).
* Deletes the runtime data of the demo (children first; the list is `plan.RUNTIME`, tested against the foreign keys of the schema files), including the served-fault counter.
* **Never** touches: the ledger tables `apr.approval_token` and `wf.journal` (the database refuses it; `Store` refuses it first and a test proves no statement names them), the nonce stores (replay protection), `tf.agent_switch` (written only by the workflow), `dir.user_directory`, reference data, the `layout` blob container, infrastructure. Because the ledgers keep their history, presentations registered after a reset get **new references** (the workbench generates `PRS-<date>-<random>`).
* Restores switches and baseline lists, writes `DEMO_RESET_AT`, then re-seeds (relative dates, packs). Not transactional (autocommit job connection): after a failure run it again, every step is idempotent.

**sync-user-directory** `./Sync-UserDirectory.ps1 [-AllowMissingNotify]`: reads, on this machine, the object ID, UPN and `otherMails` of the 11 recorded persona users (Entra manifest written by `Demo/scripts/entra`), adds the persona roles and any optional live-demo extra role, and passes only those identifiers to the job. The job upserts `dir.user_directory` by UPN (one row per object ID; users the demo no longer has are disabled, not deleted). Needs `New-EntraUsers.ps1 -NotifyEmail` first.

## Scenario hooks (seed operations, not routes)

`./Invoke-SeedOperation.ps1 -Operation <op> ...` runs `seed` with an `operation`. Switches live in `dir.app_setting` and only the seed writes them.

| Scenario | Hook |
|---|---|
| SC-7 engine unavailable | `set-switch -Name SIM_SCR_ENGINE_AVAILABLE -Value false`, later `restore-switches` |
| RJ-11 refusal intake faults | `set-switch -Name SIM_TF_REFUSAL_FAULT -Value http_5xx` (or `rejected`), optional `SIM_TF_REFUSAL_FAULT_FIRST_N`; a new fault setting restarts the served-call count |
| RL-3 fee quote expired | `set-switch -Name SIM_TF_FEE_QUOTE_TTL_MINUTES -Value 0` (quotes are expired when issued) or `expire-fee-quote -PresentationRef <ref>` (an existing quote) |
| RL-3 hold open at payment time | no hook: place the hold with the existing core-banking route after a matched screening run |
| SC-8 list update | the existing admin route `POST /scr/admin/list-entries` (Compliance, step-up) adds the entry **and notifies the workflow, which re-screens**; `list-update -File SC-8` applies the same dataset file as data only (new version `2026.11.2`, old version inactive) with **no** notice, for a runner that needs the data alone; `restore-lists` undoes it |

## Tests

```powershell
# one-time: the union environment the cross-checks need (generator lock + the four simulator locks, Python 3.12, hash-pinned)
uv venv Demo/.build/seed-venv --python 3.12
uv pip install --python Demo/.build/seed-venv/Scripts/python.exe --require-hashes -r Demo/data/generator/requirements-dev.lock -r Demo/src/sim-payment-hub/requirements-dev.lock -r Demo/src/sim-screening/requirements-dev.lock -r Demo/src/sim-core-banking/requirements-dev.lock -r Demo/src/sim-trade-finance/requirements-dev.lock

cd Demo/scripts/seed
../../.build/seed-venv/Scripts/python.exe -m pytest        # payload, reset, sync, hooks, ops-runner contract, scenarios against the simulator engines
pwsh -NoProfile -File ./tests/Test-Seed.ps1                 # operator side, real stager, image layout
```

The Python tests use SQLite databases built from the real schema files (`tests/schema_catalog.py`); SQLite proves the behaviour of the writes, not the T-SQL itself (`IF EXISTS ... UPDATE ... ELSE INSERT`), which first runs in the job.

## What the job image needs (hooks owner; see `Demo/data/generator/image-context.json`)

1. `pip install --require-hashes -r /payload/generator/requirements.lock` in the Dockerfile **before** the seed modes can run (they import the generator: reportlab, pypdf, pillow, arabic-reshaper, python-bidi, PyYAML). Without it `seed`, `reset` and `sync-user-directory` stop with exit 6 and a message naming the missing module (the runner only reports `not-built` while this folder is absent).
2. Stage only what the runtime needs from the generator (`include` and `exclude` in `image-context.json`): the current `Copy-FilteredTree` already skips `tests` and `__pycache__` but still copies `tools/`, `pytest.ini`, the dev and `.in` lock files, the README and `.gitignore`.
