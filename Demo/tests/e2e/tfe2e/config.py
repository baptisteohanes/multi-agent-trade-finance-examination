"""Run configuration. Values come from the azd environment (``.azure/<env>/.env``, the same keys the hooks use), the command line, or a JSON file; no secret is read or kept."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .personas import SettingsError, env_setting, missing_setting_message

DEMO_ROOT = Path(__file__).resolve().parents[3]            # Demo/
REPO_ROOT = DEMO_ROOT.parent
SCENARIO_DIR = DEMO_ROOT / "data" / "dataset" / "scenarios"
DEFAULT_OUT_DIR = Path(__file__).resolve().parents[1] / "out"      # Demo/tests/e2e/out (gitignored)

SIGNING_INTERACTIVE = "recorded-interactive"
SIGNING_ROPC = "ropc-optin"                                # only with an explicit flag, only after a Conditional Access exclusion for the demo-user group

STEPUP_MAX_AGE_MIN = 30                                    # below this a slow operator (TAP lookup, MFA) cannot finish before the request is unsatisfiable
STEPUP_MAX_AGE_MAX = 240                                   # the services accept auth_time <= 300 s (+60 s skew); 240 s leaves time to use the token


def stepup_max_age_from_env(value: str | None, default: int) -> int:
    """``TF_STEPUP_MAX_AGE``: seconds, or ``0``/``off``/``none`` to send ``prompt=login`` alone. Unset or empty keeps ``default``; anything else raises ``ValueError``."""
    if value is None or not value.strip():
        return default
    v = value.strip().lower()
    if v in ("off", "none"):
        return 0
    if not v.isdigit():
        raise ValueError(f"TF_STEPUP_MAX_AGE must be a number of seconds or 'off', not {value!r}")
    return int(v)


APPS = ("workbench", "approval-service", "docs-service", "mcp-adapters", "sim-trade-finance", "sim-core-banking", "sim-screening", "sim-payment-hub")


def require_tenant_id(cfg: "RunConfig") -> str:
    """The tenant ID of the run, or a ``SettingsError`` naming ``AZURE_TENANT_ID`` and the ``azd env set`` command."""
    if not cfg.tenant_id:
        raise SettingsError(missing_setting_message("AZURE_TENANT_ID"))
    return cfg.tenant_id


def require_upn_domain(cfg: "RunConfig") -> str:
    """The user-name domain of the run, or a ``SettingsError`` naming ``DEMO_TENANT_DOMAIN`` (or ``--upn-domain``) and the ``azd env set`` command."""
    if not cfg.upn_domain:
        raise SettingsError(missing_setting_message("DEMO_TENANT_DOMAIN") + " Or pass --upn-domain.")
    return cfg.upn_domain


def parse_dotenv(text: str) -> dict[str, str]:
    """``KEY="value"`` lines of an azd ``.env`` file. No ``${}`` expansion, no execution."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


@dataclass
class RunConfig:
    environment: str = "demo"
    tenant_id: str = field(default_factory=lambda: env_setting("AZURE_TENANT_ID"))   # AZURE_TENANT_ID; empty when unset (read it with require_tenant_id)
    workbench_url: str = ""                                   # https://ca-workbench-<env>....azurecontainerapps.io
    workbench_client_id: str = ""
    workbench_scope: str = "api://tf-workbench-demo/access_as_user"
    platform_audience: str = "api://tf-platform-demo"
    app_urls: dict[str, str] = field(default_factory=dict)    # service name -> base URL (from SERVICE_<APP>_URI)
    upn_domain: str = field(default_factory=lambda: env_setting("DEMO_TENANT_DOMAIN"))   # DEMO_TENANT_DOMAIN; empty when unset (read it with require_upn_domain)
    signing_method: str = SIGNING_INTERACTIVE
    auto_sign_in: bool = False                                # --auto-sign-in: the runner types the user name and the Temporary Access Pass into the Entra page; needs the passes on stdin
    pre_sign_in: bool = False                                 # --pre-sign-in: every persona of the selection signs in once before the first scenario (warm phase)
    smoke_client_id: str = ""                                 # tf-demo-smoke, only for the opt-in password mode
    run_date: str = ""                                        # YYYY-MM-DD used by the seed (decides the packs' credit references and presentation dates)
    concurrency: int = 1                                      # concurrent presentations. Default 1 until RC-2 (model 429 storm) is re-measured (CS22 the final deployment diagnosis); `--concurrency` / `-Concurrency` overrides, max 4
    rerun_settle_timeout: float = 300.0                       # seconds (x wait_scale) a rerun waits for the previous attempt's agent step to settle; after that the rerun is not started (RC-3)
    http_concurrency: int = 4
    extra_roles: tuple[str, ...] = ()                         # "examiner:SecondApprover", "sharia:Compliance.Officer": granted by New-EntraUsers -GrantExtraRole
    out_dir: Path = DEFAULT_OUT_DIR
    stepup_max_age: int = 180                                 # step-up authorize request: prompt=login + max_age=<this many seconds>; 0 = prompt=login alone (env TF_STEPUP_MAX_AGE; never max_age=0)
    wait_scale: float = 1.0                                   # multiplies every wait timeout (slow tenants / cold estate)
    rerun_model_dependent: int = 1                            # one rerun of a model-dependent failure (Details section 11)
    rerun_throttled: int = 1                                  # one rerun of a scenario that parked on a saturated model deployment (MODEL_RATE_LIMITED / MODEL_CAPACITY_BUSY), after the cool-down; 0 = never. Counts inside rerun_model_dependent (one rerun in all)
    throttled_cooldown_s: float = 180.0                       # seconds (x wait_scale) the runner waits after a throttled park before that rerun
    run_variants: bool = True
    include_eicar: bool = False                               # the seed withheld the EICAR file unless -IncludeEicar
    seed_ops: bool = True                                     # use Invoke-SeedOperation for hooks; off: scenarios that need a hook SKIP with the reason
    unit_evidence: bool = True                                # RL-5: run the payment hub's own tests as the evidence (``evidence: unit-test``); off: the scenario SKIPs with NO_DIRECT_SERVICE_ACCESS
    unit_python: str = ""                                     # interpreter for those tests (default: the service's own .venv, else this one)
    pwsh: str = "pwsh"
    log_level: str = "info"

    # ---- derived
    @property
    def workbench_redirect_uri(self) -> str:
        return self.workbench_url.rstrip("/")

    def has_extra_role(self, spec: str) -> bool:
        return spec.lower() in {e.lower() for e in self.extra_roles}

    def validate(self, *, need_estate: bool) -> list[str]:
        problems: list[str] = []
        if need_estate:
            if not self.tenant_id:
                problems.append(missing_setting_message("AZURE_TENANT_ID"))
            if not self.upn_domain:
                problems.append(missing_setting_message("DEMO_TENANT_DOMAIN") + " Or pass --upn-domain.")
            if not re.match(r"^https://[^/\s]+/?$", self.workbench_url or ""):
                problems.append("workbench_url must be the https origin of the workbench (SERVICE_WORKBENCH_URI)")
            if not re.match(r"^[0-9a-fA-F-]{36}$", self.workbench_client_id or ""):
                problems.append("workbench_client_id must be the client ID of tf-workbench-demo (ENTRA_WORKBENCH_CLIENT_ID)")
            if self.signing_method not in (SIGNING_INTERACTIVE, SIGNING_ROPC):
                problems.append(f"unknown signing method {self.signing_method}")
            if self.signing_method == SIGNING_ROPC and not self.smoke_client_id:
                problems.append("the opt-in password mode needs the tf-demo-smoke client ID")
            if self.auto_sign_in and self.signing_method != SIGNING_INTERACTIVE:
                problems.append("--auto-sign-in types the Temporary Access Pass into the interactive browser sign-in: it cannot be combined with the password flow (ropc-optin)")
        if self.stepup_max_age != 0 and not STEPUP_MAX_AGE_MIN <= self.stepup_max_age <= STEPUP_MAX_AGE_MAX:
            problems.append(f"stepup_max_age (TF_STEPUP_MAX_AGE) must be {STEPUP_MAX_AGE_MIN} to {STEPUP_MAX_AGE_MAX} seconds, or 0/off to send prompt=login without max_age")
        if self.concurrency < 1 or self.concurrency > 4:
            problems.append("concurrency must be 1 to 4 (model quota)")
        return problems

    @classmethod
    def from_azd_env(cls, env_name: str, *, azure_dir: Path | None = None, overrides: Mapping[str, Any] | None = None) -> "RunConfig":
        base = azure_dir or (DEMO_ROOT / ".azure")
        path = base / env_name / ".env"
        values = parse_dotenv(path.read_text(encoding="utf-8")) if path.exists() else {}
        cfg = cls(environment=env_name)
        if not cfg.tenant_id:                                 # the process environment wins; the azd environment file is the fallback
            cfg.tenant_id = values.get("AZURE_TENANT_ID", "").strip()
        if not cfg.upn_domain:
            cfg.upn_domain = values.get("DEMO_TENANT_DOMAIN", "").strip()
        cfg.workbench_url = values.get("SERVICE_WORKBENCH_URI", "").rstrip("/")
        cfg.workbench_client_id = values.get("ENTRA_WORKBENCH_CLIENT_ID", "")
        if values.get("ENTRA_WORKBENCH_APP_ID_URI"):
            cfg.workbench_scope = values["ENTRA_WORKBENCH_APP_ID_URI"].rstrip("/") + "/access_as_user"
        if values.get("ENTRA_PLATFORM_APP_ID_URI"):
            cfg.platform_audience = values["ENTRA_PLATFORM_APP_ID_URI"]
        for app in APPS:
            u = values.get("SERVICE_" + app.upper().replace("-", "_") + "_URI", "")
            if u:
                cfg.app_urls[app] = u.rstrip("/")
        if values.get("SERVICE_WORKFLOW_URI"):
            cfg.app_urls["workflow"] = values["SERVICE_WORKFLOW_URI"].rstrip("/")
        for k, v in (overrides or {}).items():
            if v is not None and hasattr(cfg, k):
                setattr(cfg, k, v)
        return cfg

    @classmethod
    def from_json(cls, path: Path) -> "RunConfig":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        cfg = cls()
        for k, v in data.items():
            if k == "out_dir":
                v = Path(v)
            elif k == "extra_roles":
                v = tuple(v)
            if hasattr(cfg, k):
                setattr(cfg, k, v)
        return cfg
