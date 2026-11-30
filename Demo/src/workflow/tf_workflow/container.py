"""Wiring of the workflow app from the environment (lazy: the Functions host imports ``function_app`` without any configuration, and ``GET /api/healthz`` never builds this).

Identity: every Azure call (SQL, Foundry, ARM, docs-service, Blob later) uses the Function app's user-assigned managed identity ``id-workflow`` (``AZURE_CLIENT_ID``). Nothing here reads a
secret: there is none.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from runtime.foundry import ProjectFoundryGateway
from runtime.invoke_agent import AgentStepRunner
from runtime.registry import AgentRegistry
from runtime.runtime_store import RuntimeStore
from tfdemo_common.approval import ApprovalTokenVerifier, KeyVaultPublicKeyProvider
from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.platform_token import PlatformTokenProvider
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .activities.handlers import WorkflowActivities
from .api.events import EventService
from .api.routes import build_registry
from .api.service import WorkflowApi
from .config import AGENTS, ARM_SCOPE, WorkflowConfig
from .services.casedata import CaseData
from .services.caseops import CaseOps
from .services.clients import ApprovalClient, BankClient, BlobStore, EmailSender, Reply, ServiceHttp
from .services.db import Db
from .services.docs_client import DocsClient
from .services.events import EventRecorder
from .services.facts import CaseFacts
from .services.gates import GateStore
from .services.killswitch import ApimNamedValues, KillSwitchService
from .services.notices import NoticeService
from .services.presentations import PresentationRepo

ACS_SCOPE = "https://communication.azure.com/.default"
STORAGE_SCOPE = "https://storage.azure.com/.default"


@dataclass
class Container:
    config: WorkflowConfig
    api: WorkflowApi
    activities: WorkflowActivities


class _LazyHttp:
    """A callee's HTTP client built on first use: a missing ``TF_URL_<SERVICE>`` only affects the operations that call that service (503 ``NOT_CONFIGURED``-style failure of that step), never start or status."""

    def __init__(self, cfg: WorkflowConfig, service: str, token: Any) -> None:
        self._cfg, self._service, self._token, self._inner = cfg, service, token, None

    def request(self, method: str, path: str, **kwargs: Any) -> Reply:
        if self._inner is None:
            self._inner = ServiceHttp(self._cfg.settings.url(self._service), self._token)
        return self._inner.request(method, path, **kwargs)


def build_container(env: Any = None) -> Container:
    environ = os.environ if env is None else env
    cfg = WorkflowConfig.from_env(environ)
    s = cfg.settings
    credential = build_credential(s.client_id)
    db = Db(SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential).connect)
    events = EventRecorder(s.client_id or "workflow")
    presentations = PresentationRepo(db, events)
    platform = PlatformTokenProvider(s.platform_scope or "", client_id=s.client_id, credential=credential)
    docs = DocsClient(s.url("docs"), platform.get_token)
    registry = AgentRegistry.load()
    data = CaseData(db)
    gates = GateStore(db, events)
    bank = BankClient(_LazyHttp(cfg, "cbs", platform.get_token), _LazyHttp(cfg, "tf", platform.get_token), _LazyHttp(cfg, "pay", platform.get_token))      # type: ignore[arg-type]
    approvals = ApprovalClient(_LazyHttp(cfg, "approval", platform.get_token))                                                                          # type: ignore[arg-type]
    keys = KeyVaultPublicKeyProvider(cfg.kv_uri, cfg.signing_key_name, credential=credential) if cfg.kv_uri else None
    verifier = ApprovalTokenVerifier(keys, audience="workflow") if keys else None
    facts = CaseFacts(data, gates, bank, verifier) if verifier else None
    store = RuntimeStore(db, docs, registry, facts=facts)
    gateway = ProjectFoundryGateway(cfg.project_endpoints, client_id=s.client_id, credential=credential, stream_deadline_s=float(cfg.agent_stream_deadline_s))

    def emit(ref: str, event_type: str, run_id: str | None, detail: Any) -> None:
        with db.tx() as cur:
            events.record(cur, ref, event_type, foundry_run_id=run_id, detail=detail)

    runner = AgentStepRunner(store, gateway, registry, emit, max_rounds=cfg.max_approval_rounds, lease_minutes=cfg.lease_minutes, max_concurrency=cfg.agent_step_max_concurrency,
                             rate_limit_budget_s=float(cfg.agent_step_rate_limit_budget_s), slot_wait_s=float(cfg.agent_step_slot_wait_s), send_max_output_tokens=cfg.agent_send_max_output_tokens)
    arm_credential = credential
    killswitch = KillSwitchService(db, events, _LazyApim(cfg, lambda: arm_credential.get_token(ARM_SCOPE).token), poll_seconds=cfg.ks_poll_seconds, timeout_seconds=cfg.ks_timeout_seconds)
    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences, forwarded_audiences=s.workbench_audiences),
        build_registry(), JwksSigningKeyProvider(s.tenant_id),
    )
    versions = {f"tf-{a}": environ[f"TF_AGENT_VERSION_{a.upper()}"] for a in AGENTS if environ.get(f"TF_AGENT_VERSION_{a.upper()}")}
    email = EmailSender(cfg.acs_endpoint, cfg.acs_sender, lambda: credential.get_token(ACS_SCOPE).token) if cfg.acs_endpoint and cfg.acs_sender else None
    notices = NoticeService(db, events, email, link_base=cfg.link_base)
    blobs = BlobStore(s.storage_account, lambda: credential.get_token(STORAGE_SCOPE).token) if s.storage_account else None
    ops = CaseOps(db=db, data=data, gates=gates, presentations=presentations, events=events, bank=bank, approvals=approvals, notices=notices, blobs=blobs, versions=versions,
                  g4_max_reopens=cfg.g4_max_reopens)
    event_service = EventService(db, data, gates, events, docs, bank, keys, manual_resume_max=cfg.manual_resume_max) if keys else None
    return Container(cfg, WorkflowApi(authenticator, presentations, killswitch, agent_versions=versions, events=event_service), WorkflowActivities(runner, docs, presentations, ops))


class _LazyApim:
    """Builds the ARM client on first use, so a missing APIM setting only affects stop and re-arm (503 ``KS_NOT_CONFIGURED``), never start or status."""

    def __init__(self, cfg: WorkflowConfig, token: Any) -> None:
        self._cfg, self._token, self._inner = cfg, token, None

    def _apim(self) -> ApimNamedValues:
        if self._inner is None:
            self._inner = ApimNamedValues(self._cfg, self._token)
        return self._inner

    def put(self, agent: str, value: str) -> None:
        self._apim().put(agent, value)

    def get(self, agent: str) -> str | None:
        return self._apim().get(agent)


@lru_cache(maxsize=1)
def get_container() -> Container:
    return build_container()
