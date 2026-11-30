# `sim-screening`: screening engine, TBML rules, goods classification and reference data

Container App `ca-sim-screening-<env>`, port 8000, route prefix `/scr/**`, schema `scr` (owner). Plan task **the implementation**. Contracts: `interfaces.md` sections 4.3, 9, 10.1.
Synthetic data only. Every answer is computed from rows (list entries and versions, thresholds, TBML rules, commodity prices, country risk, vessel registry, port codes, goods rules).

## Routes (default deny: the registry in `routes.py` is the only list; `GET /healthz` is the single anonymous route)

| Method and path | Caller (`roles`) | Tool or purpose |
|---|---|---|
| `POST /scr/runs` | `Svc.Adapters` | `submit_screening` (body and answer are the generated tool contract); idempotent on `run_id`; an unknown `run_id` is 404 |
| `GET /scr/reference/{dataset}?key=` | `Svc.Adapters` | `read_reference_data` (`vessel_registry`, `port_codes`, `country_risk`, `commodity_prices`) |
| `POST /scr/goods/classify` | `Svc.Adapters` | `classify_goods`; stores the result per presentation and goods line |
| `GET /scr/goods/{presentation_ref}` | `Svc.Adapters` | `get_goods_classification` (Sharia server); `pending` until classified |
| `POST /scr/rescreen` | `Svc.Workflow`, `Svc.BankSystems` | list change (`moment=list_change`, stored inputs of the last run) and the payment hub's final message (`moment=final`, explicit `subjects`); answer = tool shape plus `overall_outcome`, `moment` |
| `POST /scr/admin/list-entries` | `Svc.Workbench` + forwarded `Compliance.Officer`, step-up 300 s | SC-8: adds an entry as a **new list version** (old version kept, inactive), then tells the workflow (`POST /api/screening/list-changed`) |
| `GET /scr/console/**` | `Svc.Workbench` (+ forwarded persona only when `TF_CONSOLE_USER_SCOPE=true`) | read-only lists, versions, entries, runs with explain data, config, reference data, goods results. Role scope: **`Auditor.ReadOnly` only** (workbench enforces it) |

## How a verdict is made

* **Matching** (`names.py`): documented normalisation (case, accents, Arabic letter variants, Arabic/Persian/Urdu transliteration, dotted legal-form abbreviations such as `F.Z.E.` joined, legal forms and name particles dropped), then the maximum of `exact`, `token_jw` (token-aligned Jaro-Winkler: words paired one to one, pairs below 0.85 do not count, divided by the length of the longer name, so unrelated names score near zero instead of near 0.7), `skeleton_jw` (the same alignment over consonant skeletons, vowels dropped, voiced consonants folded: *Mohammed*, *Muhammad*, *Mehmet* and the Arabic spelling share one skeleton; discounted 0.97), `subset` (0.88) and `identifier` (an identical identifier is `confirmed_match`). Every component is stored (`scr.screening_result.explain_json`) so the compliance view shows why a match occurred. Calibrated against the dataset (thresholds 0.85 / 0.70): no clean party scores above 0.4, every listed variant at least 0.95 (`tests/test_p11_dataset.py`).
* **Thresholds** are `scr.screening_config.match_threshold` / `review_threshold`. A score at or above the review threshold is reported to the agent as `potential_match` (the tool enum has no review level); the database keeps `review` vs `potential_match` and the run's `overall_outcome`.
* **Engine switch**: `scr.screening_config.engine_available = 0`, or `dir.app_setting` `SIM_SCR_ENGINE_AVAILABLE = false` (writable by the workbench), makes every run `pending` (stored as `running`); re-reading the run with the engine back completes it from its stored inputs. Never a pass.
* **TBML rules** are rows (`scr.tbml_rule.predicate_json`): the `kind` grammar documented in `engine.py` and the dataset's `op`/`params` grammar (`canonical_predicate` maps it; `unknown_predicates` lists a rule the engine cannot evaluate): unit price band (with `band_multiplier`; the unit is compared after mapping UN/ECE codes to the reference units: `KGM`=`kg`, `PCE`/`H87`/`NAR`/`C62`=`pcs`, `MTR`=`m`, `MTK`=`m2`, `LTR`=`l`; an unmapped unit such as `TNE` matches only an equal reference unit, so the line is skipped rather than guessed), transhipment risk, vague description, description terms, vessel identity, vessel owner on a list, high-risk corridor, dual-use goods. Country risk (`route_to_edd`) comes from `scr.country_risk`. Goods rules: for one code and class the most specific HS rule decides (`GR-DU-001` over `GR-DU-002`).
* **Goods classification** (`goods.py`): rules by HS prefix or keyword; `needs_human` when a rule says so, when HS codes disagree, when the description disagrees with the HS evidence, or when only a keyword matched.

## Configuration

`AZURE_CLIENT_ID`, `TF_TENANT_ID`, `TF_PLATFORM_AUDIENCES`, `TF_WORKBENCH_AUDIENCES`, `TF_PLATFORM_SCOPE`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_URL_WORKFLOW` (list-change notice; unset = the notice is reported as not delivered), `TF_CONSOLE_USER_SCOPE` (optional). No secret.

## Schema and grants

`Demo/data/schema/ext/p05/001_bank_systems_support.sql` adds `scr.run_input` and the columns `value_amount`, `value_currency`, `entity_ref`, `entity_type`, `explain_json` and the goods result columns. The SQL user needs `SELECT, INSERT, UPDATE, DELETE` on `scr` and `SELECT` on `dir`.

## Tests

```powershell
cd Demo/src/sim-screening
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

Offline: SQLite with attached databases named `scr` and `dir`, locally generated keys. The locks are generated with `Demo/src/common/tools/locks.py` (its `SPECS` list does not yet name the `sim-*` services; see the change record).
