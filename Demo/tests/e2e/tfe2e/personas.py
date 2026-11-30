"""The 11 demo personas (Details section 10, interfaces section 3): short name, UPN pattern and app roles of the demo user."""

from __future__ import annotations

import os
from dataclasses import dataclass


class SettingsError(ValueError):
    """A tenant setting (AZURE_TENANT_ID, DEMO_TENANT_DOMAIN) is not configured. The message names the variable and the ``azd env set`` command."""


def missing_setting_message(name: str) -> str:
    return f"{name} is not set. Set it once per azd environment: azd env set {name} <value> -e <env>   (or set the {name} environment variable for this session)."


def env_setting(name: str) -> str:
    """The value of a tenant setting from the process environment, or ``""`` when it is unset or still a ``<placeholder>``."""
    v = os.environ.get(name, "").strip()
    return "" if (not v or "<" in v) else v


def default_tenant_id() -> str:
    """``AZURE_TENANT_ID`` from the environment. Raises ``SettingsError`` when it is unset: the demo carries no tenant of its own."""
    v = env_setting("AZURE_TENANT_ID")
    if not v:
        raise SettingsError(missing_setting_message("AZURE_TENANT_ID"))
    return v


def default_upn_domain() -> str:
    """``DEMO_TENANT_DOMAIN`` (the tenant's ``<name>.onmicrosoft.com`` domain) from the environment. Raises ``SettingsError`` when it is unset."""
    v = env_setting("DEMO_TENANT_DOMAIN")
    if not v:
        raise SettingsError(missing_setting_message("DEMO_TENANT_DOMAIN"))
    return v


@dataclass(frozen=True)
class Persona:
    short: str
    roles: tuple[str, ...]
    title: str

    def upn(self, domain: str) -> str:
        """The persona's user name on ``domain``. The domain is always explicit: there is no default tenant."""
        if not domain:
            raise SettingsError(missing_setting_message("DEMO_TENANT_DOMAIN"))
        return f"tf.{self.short}@{domain}"


PERSONAS: dict[str, Persona] = {p.short: p for p in (
    Persona("tradeops", ("TradeOps.Officer",), "Trade operations officer"),
    Persona("examiner", ("Examiner",), "Document examiner"),
    Persona("examlead", ("ExamTeamLead", "Examiner"), "Examination team lead"),
    Persona("headops", ("HeadTradeOps",), "Head of trade operations"),
    Persona("sharia", ("ShariaBoard",), "Sharia board member"),
    Persona("compliance", ("Compliance.Officer",), "Compliance officer"),
    Persona("approver2", ("SecondApprover",), "Second approver"),
    Persona("payments", ("PaymentsOps",), "Payments operations officer"),
    Persona("auditor", ("Auditor.ReadOnly",), "Internal / Sharia auditor"),
    Persona("rm", ("RelationshipManager",), "Relationship manager"),
    Persona("modelowner", ("ModelOwner",), "Model owner"),
)}

# The workbench's persona roles the user is expected to hold (gate -> signer role). Used by the dry run and the auth tests, never to sign on behalf of anyone.
GATE_ROLE = {"G1": "Examiner", "G2": "ShariaBoard", "HSA": "ShariaBoard", "G3": "Compliance.Officer", "G4": "SecondApprover"}

# Decision words a gate accepts (interfaces section 6.2) and how a scenario file names them.
GATE_DECISIONS = {"G1": ("approve", "refuse"), "G2": ("approve", "refer_to_HSA"), "HSA": ("endorsed", "rejected"), "G3": ("release",), "G4": ("approve",)}
SCENARIO_DECISION = {
    ("G1", "compliant"): "approve", ("G1", "refusal"): "refuse",
    ("G2", "approve"): "approve", ("G2", "refer_to_HSA"): "refer_to_HSA",
    ("G3", "release"): "release", ("G4", "approve"): "approve",
}


def roles_of(persona: str) -> tuple[str, ...]:
    return PERSONAS[persona].roles


def effective_roles(persona: str, extra_roles: tuple[str, ...] | list[str] = ()) -> tuple[str, ...]:
    """The persona's roles including an optional live-demo role granted with ``New-EntraUsers -GrantExtraRole`` (``examiner:SecondApprover``). A user holding an extra role legitimately sees more."""
    roles = list(PERSONAS[persona].roles)
    for spec in extra_roles:
        who, _, role = str(spec).partition(":")
        if who == persona and role and role not in roles:
            roles.append(role)
    return tuple(roles)


def personas_with_role(role: str) -> list[str]:
    return [p.short for p in PERSONAS.values() if role in p.roles]


# Roles whose holders are asked for a step-up (fresh ``auth_time``): the gate signers (GATE_ROLE) and the agent kill-switch / re-arm operators (steps.stop_agent / rearm_agent).
STEP_UP_ROLES = frozenset(GATE_ROLE.values()) | {"HeadTradeOps", "ModelOwner"}


def step_up_personas() -> list[str]:
    """Personas that sign with a step-up token somewhere in the scenarios (derived from their roles, never a hand-kept list of names)."""
    return sorted(p.short for p in PERSONAS.values() if STEP_UP_ROLES & set(p.roles))
