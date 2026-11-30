# `tfdemo_common`: shared library of the demo services

Python 3.12 package used by every service (the build context is `Demo/src/`, so a Dockerfile does `COPY common/ /build/common/` and installs it). It holds no
service-specific logic and no secret.

| Module | Purpose |
|---|---|
| `routes` | default-deny **route registry** (`RouteRegistry.add(method, path, token_type=, roles=, forwarded_user_roles=, step_up_seconds=)`), exportable with `registry.export()` for the auth-matrix test |
| `auth` | `Authenticator.authenticate(method, path, headers)` → `AuthContext` or `AuthError(status, code)`: signature (tenant JWKS, RS256), `iss`, `tid`, `aud` set `{clientId, appIdUri}`, `exp`, `nbf`; app vs user token; role allow-list; forwarded user token (`X-TF-User-Assertion`); step-up `auth_time` |
| `asgi` | `AuthMiddleware` for FastAPI/Starlette; `get_auth(scope)` in handlers. The Function app calls `authenticate` directly |
| `approval` | `ApprovalTokenVerifier` (ES256, public key only), `KeyVaultPublicKeyProvider`, signer-set rebuild, `check_sod`, `SqlNonceStore` / `InMemoryNonceStore` |
| `calendar` | `BankingCalendar`, `compute_clock_plan`, `catch_up`, `next_timer`, `freeze_deadline`, `eocn_deadline`, `precheck_presentation`, coverage check |
| `fx` | `FxTable` (synthetic AED, EUR, USD) and exact `requires_g4` |
| `tipping_off` | multilingual filter (`find_terms`, `assert_clean`, `scrub_value`), `neutral_status`, `rm_projection`, `build_notice` |
| `journal` | hash-chained `JournalWriter`, `verify_chain` |
| `redact` | `configure_logging`, `log_event`, `DocText`, `redact_text`, `safe_headers` |
| `sql`, `sqlscript` | pyodbc + Entra token connection factory, `transaction`, `split_batches` (the `GO` rule shared with the ops-runner) |
| `platform_token` | `PlatformTokenProvider` for service-to-service calls |
| `appsettings` | `dir.app_setting` loader (`load_settings`, `get_int`) |
| `config` | `Settings.from_env` (interfaces section 14) |

## Wiring an app (sketch)

```python
settings = Settings.from_env()
registry = RouteRegistry("approval-service")          # GET /healthz is registered as the only public route
registry.add("POST", "/approvals/sign", token_type=APP, roles=["Svc.Workbench"],
             forwarded_user_roles=["Examiner", "ShariaBoard", "Compliance.Officer", "SecondApprover"], step_up_seconds=300)
auth = Authenticator(AuthConfig(settings.tenant_id, settings.platform_audiences, settings.workbench_audiences),
                     registry, JwksSigningKeyProvider(settings.tenant_id))
app.add_middleware(AuthMiddleware, authenticator=auth)
configure_logging()
```

`/healthz` must answer from memory and never touch SQL.

## Tests and dependencies

```powershell
cd Demo/src/common
uv venv .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

`requirements.in` lists the direct runtime dependencies and `requirements.lock` is the hash-pinned resolution for Python 3.12 (`python tools/locks.py regenerate`, which runs `uv pip compile --universal --python-version 3.12 --generate-hashes --default-index https://pypi.org/simple` and keeps **sha256 only**; `python tools/locks.py verify-public` and the offline `check` (run by `tests/test_locks.py`) prove it. DEV-019: md5 hashes from an internal package proxy break pip and Oryx). Tests are offline and generate their own keys at run time.
