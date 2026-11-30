"""Configuration of the workflow app (interfaces section 14 plus the keys below). Identifiers and limits only; nothing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

from tfdemo_common.config import ConfigError, Settings

AGENTS = ("extraction", "examination", "sharia", "screening", "release", "supervisor")      # one kill switch per agent (interfaces section 8)
ARM_API_VERSION = "2024-05-01"                                                              # as the hooks (Demo/scripts/hooks/lib/HookCommon.ps1)
ARM_SCOPE = "https://management.azure.com/.default"
DEFAULT_G4_MAX_REOPENS = 3                                                                  # TF_G4_MAX_REOPENS
DEFAULT_MANUAL_RESUME_MAX = 3                                                               # TF_MANUAL_RESUME_MAX


@dataclass(frozen=True)
class WorkflowConfig:
    settings: Settings
    project_endpoints: Mapping[str, str] = field(default_factory=dict)     # short agent name -> Foundry project endpoint (TF_PROJECT_ENDPOINT_<AGENT>)
    subscription_id: str = ""
    apim_name: str = ""
    apim_rg: str = ""
    lease_minutes: int = 45
    max_approval_rounds: int = 5
    ks_poll_seconds: float = 5.0
    ks_timeout_seconds: float = 90.0
    step_retry_attempts: int = 3
    kv_uri: str = ""                    # vault of the approval signing key: the workflow verifies tokens with the PUBLIC key (keys/read only)
    signing_key_name: str = "tf-approval-signing"
    acs_endpoint: str = ""              # ACS Email (notices); empty = the in-app feed only
    acs_sender: str = ""
    link_base: str = ""                 # https URL of the workbench for notice deep links (a relative path is used when unset)
    g4_max_reopens: int = 3             # TF_G4_MAX_REOPENS: how often an expired G4 fee quote re-opens the gate before the case goes to the manual queue (0 to 10)
    manual_resume_max: int = 3          # TF_MANUAL_RESUME_MAX: how many manual_resume requests one presentation accepts (1 to 10)
    agent_step_max_concurrency: int = 2          # TF_AGENT_STEP_MAX_CONCURRENCY: agent steps in flight per model deployment, across all instances (0 = no cap, 1 to 20)
    agent_step_rate_limit_budget_s: int = 180    # TF_AGENT_STEP_RATE_LIMIT_BUDGET_S: wall time from a step's first 429 to giving up (30 to 900)
    agent_step_slot_wait_s: int = 180            # TF_AGENT_STEP_SLOT_WAIT_S: longest a step waits for a concurrency slot (0 to 900)
    agent_stream_deadline_s: int = 480           # TF_AGENT_STREAM_DEADLINE_S: wall time of ONE streamed model call and its HTTP read timeout (60 to 1500; Foundry cuts a request at 1,500 s)
    agent_send_max_output_tokens: bool = True    # TF_AGENT_SEND_MAX_OUTPUT_TOKENS: send the agent's max_output_tokens with every Responses call (false = the call carries none; the runaway volume bound still uses the agent's configured cap)
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WorkflowConfig":
        env = os.environ if env is None else env
        settings = Settings.from_env(env)
        if not (settings.sql_server and settings.sql_database):
            raise ConfigError("TF_SQL_SERVER and TF_SQL_DATABASE are required")
        endpoints = {a: env[f"TF_PROJECT_ENDPOINT_{a.upper()}"].rstrip("/") for a in AGENTS if env.get(f"TF_PROJECT_ENDPOINT_{a.upper()}")}
        return cls(
            settings=settings,
            project_endpoints=endpoints,
            subscription_id=env.get("TF_SUBSCRIPTION_ID", ""),
            apim_name=env.get("TF_APIM_NAME", ""),
            apim_rg=env.get("TF_APIM_RG", ""),
            kv_uri=(env.get("TF_KV_URI") or "").strip(),
            signing_key_name=env.get("TF_SIGNING_KEY_NAME") or "tf-approval-signing",
            acs_endpoint=(env.get("TF_ACS_ENDPOINT") or "").strip(),
            acs_sender=(env.get("TF_ACS_SENDER") or "").strip(),
            link_base=(env.get("TF_WORKBENCH_URL") or "").strip(),
            g4_max_reopens=bounded_int(env, "TF_G4_MAX_REOPENS", DEFAULT_G4_MAX_REOPENS, 0, 10),
            manual_resume_max=bounded_int(env, "TF_MANUAL_RESUME_MAX", DEFAULT_MANUAL_RESUME_MAX, 1, 10),
            agent_step_max_concurrency=bounded_int(env, "TF_AGENT_STEP_MAX_CONCURRENCY", 2, 0, 20),
            agent_step_rate_limit_budget_s=bounded_int(env, "TF_AGENT_STEP_RATE_LIMIT_BUDGET_S", 180, 30, 900),
            agent_step_slot_wait_s=bounded_int(env, "TF_AGENT_STEP_SLOT_WAIT_S", 180, 0, 900),
            agent_stream_deadline_s=bounded_int(env, "TF_AGENT_STREAM_DEADLINE_S", 480, 60, 1500),
            agent_send_max_output_tokens=bool_setting(env, "TF_AGENT_SEND_MAX_OUTPUT_TOKENS", True),
        )


def bool_setting(env: Mapping[str, str], key: str, default: bool) -> bool:
    """A true/false setting; unset or empty gives the default, anything that is not true/false (also 1/0, yes/no, on/off) is a start-up error (never a silent default)."""
    raw = (env.get(key) or "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes", "on"):
        return True
    if raw in ("false", "0", "no", "off"):
        return False
    raise ConfigError(f"{key} must be true or false")


def bounded_int(env: Mapping[str, str], key: str, default: int, low: int, high: int) -> int:
    """A whole-number setting inside ``low`` to ``high``; unset or empty gives the default, anything else out of range is a start-up error (never a silent clamp)."""
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{key} must be a whole number from {low} to {high}") from None
    if not low <= value <= high:
        raise ConfigError(f"{key} must be a whole number from {low} to {high}")
    return value
