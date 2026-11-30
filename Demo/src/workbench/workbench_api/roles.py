"""Persona roles, the gate to role map and the role scopes used by the route registry and the projections (interfaces section 3; Details section 10)."""

from __future__ import annotations

from typing import Mapping

TRADEOPS = "TradeOps.Officer"
EXAMINER = "Examiner"
TEAM_LEAD = "ExamTeamLead"
HEAD = "HeadTradeOps"
SHARIA = "ShariaBoard"
COMPLIANCE = "Compliance.Officer"
APPROVER2 = "SecondApprover"
PAYMENTS = "PaymentsOps"
AUDITOR = "Auditor.ReadOnly"
RM = "RelationshipManager"
MODEL_OWNER = "ModelOwner"

ALL_PERSONAS = (TRADEOPS, EXAMINER, TEAM_LEAD, HEAD, SHARIA, COMPLIANCE, APPROVER2, PAYMENTS, AUDITOR, RM, MODEL_OWNER)

# gate -> the only role that may sign it (approval.GATE_ROLE; the approval service and the acting systems enforce it again)
GATE_ROLE: Mapping[str, str] = {"G1": EXAMINER, "G2": SHARIA, "HSA": SHARIA, "G3": COMPLIANCE, "G4": APPROVER2}
GATES = tuple(GATE_ROLE)

# decisions a gate view may offer (the approval token's `decision` claim); G3 offers release only (SH-6, SH-7, Details section 9)
GATE_DECISIONS: Mapping[str, tuple[str, ...]] = {
    "G1": ("approve", "refuse"),
    "G2": ("approve", "refer_to_HSA"),
    "HSA": ("endorsed", "rejected"),
    "G3": ("release",),
    "G4": ("approve",),
}

# the workflow event that carries a signed gate decision (interfaces section 6.2)
GATE_EVENT: Mapping[str, str] = {"G1": "g1_decision", "G2": "g2_decision", "HSA": "hsa_ruling", "G3": "g3_release", "G4": "g4_decision"}

# bank-systems console scope (Details section 9; WF-8): Auditor sees all, the RM none
CONSOLE_ROLES: Mapping[str, tuple[str, ...]] = {
    "tf": (TRADEOPS, EXAMINER, TEAM_LEAD, AUDITOR),
    "cbs": (COMPLIANCE, AUDITOR),
    "aml": (COMPLIANCE, AUDITOR),
    "pay": (PAYMENTS, AUDITOR),
    "scr": (AUDITOR,),
}

AGENTS = ("extraction", "examination", "sharia", "screening", "release", "supervisor")

# who may see which section of a case (the role projection, interfaces section 6.4). The relationship manager is not listed anywhere: it only ever gets the neutral status.
SECTION_ROLES: Mapping[str, tuple[str, ...]] = {
    "documents": (TRADEOPS, EXAMINER, TEAM_LEAD, HEAD, AUDITOR),
    "findings": (EXAMINER, TEAM_LEAD, HEAD, AUDITOR),
    "memo": (SHARIA, HEAD, AUDITOR),
    "compliance": (COMPLIANCE, AUDITOR),
    "signers": (APPROVER2, COMPLIANCE, SHARIA, HEAD, AUDITOR),
    "payment": (PAYMENTS, APPROVER2, HEAD, AUDITOR),
    "clocks": (TRADEOPS, EXAMINER, TEAM_LEAD, HEAD, SHARIA, COMPLIANCE, APPROVER2, PAYMENTS, AUDITOR, MODEL_OWNER),
    "overlays": (TRADEOPS, EXAMINER, TEAM_LEAD, HEAD, SHARIA, COMPLIANCE, APPROVER2, PAYMENTS, AUDITOR, MODEL_OWNER),
}

# navigation entries the SPA offers per role (server-side list, so the SPA never decides what a role may open; every route is still checked on its own)
CAPABILITIES: Mapping[str, tuple[str, ...]] = {
    TRADEOPS: ("cases", "intake", "console:tf", "notices"),
    EXAMINER: ("cases", "review", "examination", "console:tf", "notices"),
    TEAM_LEAD: ("cases", "queue", "escalations", "console:tf", "notices"),      # the team lead's user also holds Examiner, so the token's roles add the examiner pages
    HEAD: ("cases", "queue", "escalations", "kpi", "agents", "notices"),
    SHARIA: ("cases", "sharia", "notices"),
    COMPLIANCE: ("cases", "compliance", "console:cbs", "console:aml", "lists", "notices"),
    APPROVER2: ("cases", "approver", "notices"),
    PAYMENTS: ("cases", "payments", "console:pay", "notices"),
    AUDITOR: ("cases", "replay", "console:tf", "console:cbs", "console:aml", "console:pay", "console:scr", "notices"),
    RM: ("cases",),
    MODEL_OWNER: ("cases", "agents", "notices"),
}
