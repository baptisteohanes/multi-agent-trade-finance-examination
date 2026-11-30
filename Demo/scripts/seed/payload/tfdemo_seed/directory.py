"""``sync-user-directory``: writes ``dir.user_directory`` (the 11 persona users, their roles and the notice recipient address) from a non-secret list the operator machine read from Entra.

The job holds no Graph permission, so the operator side (``Demo/scripts/seed/Sync-UserDirectory.ps1``) reads each user's object ID and ``otherMails`` and passes only identifiers, role values and
the notify address. The persona names, UPN pattern and role sets below mirror ``Get-DemoPersonas`` in ``Demo/scripts/entra/lib/EntraApps.ps1`` (a test compares the two). Identity itself always
comes from Entra (the token's ``oid``); this table only maps users for separation-of-duties checks and notice recipients.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Mapping

from . import runtime
from .errors import ArgumentError
from .store import Store

PERSONAS: dict[str, tuple[str, ...]] = {
    "tradeops": ("TradeOps.Officer",),
    "examiner": ("Examiner",),
    "examlead": ("ExamTeamLead", "Examiner"),
    "headops": ("HeadTradeOps",),
    "sharia": ("ShariaBoard",),
    "compliance": ("Compliance.Officer",),
    "approver2": ("SecondApprover",),
    "payments": ("PaymentsOps",),
    "auditor": ("Auditor.ReadOnly",),
    "rm": ("RelationshipManager",),
    "modelowner": ("ModelOwner",),
}
KNOWN_ROLES = frozenset(r for roles in PERSONAS.values() for r in roles)
_UPN = re.compile(r"^tf\.([a-z0-9]+)@([a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,})$")
_MAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_FIELDS = {"persona", "upn", "oid", "displayName", "roles", "notifyAddress"}


def validate_users(users: Any, *, complete: bool) -> list[dict[str, Any]]:
    if not isinstance(users, list) or not users or len(users) > 20:
        raise ArgumentError("'users' must be a list of 1 to 20 users")
    out: list[dict[str, Any]] = []
    for i, u in enumerate(users):
        where = f"users[{i}]"
        if not isinstance(u, dict) or not _FIELDS >= set(u) or not {"persona", "upn", "oid", "displayName", "roles"} <= set(u):
            raise ArgumentError(f"{where} must hold persona, upn, oid, displayName, roles and optionally notifyAddress")
        persona = u["persona"]
        if persona not in PERSONAS:
            raise ArgumentError(f"{where}: unknown persona")
        upn = str(u["upn"]).strip().lower()
        m = _UPN.match(upn)
        if not m or m.group(1) != persona:
            raise ArgumentError(f"{where}: the UPN must be tf.{persona}@<domain>")
        try:
            oid = str(uuid.UUID(str(u["oid"])))
        except ValueError:
            raise ArgumentError(f"{where}: the object ID is not a GUID") from None
        name = str(u["displayName"]).strip()
        if not name or len(name) > 128 or any(ord(c) < 32 for c in name):
            raise ArgumentError(f"{where}: the display name is empty, too long or has control characters")
        roles = u["roles"]
        if not isinstance(roles, list) or not all(isinstance(r, str) and r in KNOWN_ROLES for r in roles) or len(set(roles)) != len(roles):
            raise ArgumentError(f"{where}: roles must be distinct persona role values")
        if not set(PERSONAS[persona]) <= set(roles):
            raise ArgumentError(f"{where}: the persona's own roles are missing")
        notify = u.get("notifyAddress") or None
        if notify is not None and (not isinstance(notify, str) or not _MAIL.match(notify) or len(notify) > 256):
            raise ArgumentError(f"{where}: the notify address is not an e-mail address")
        out.append({"persona": persona, "upn": upn, "oid": oid, "display_name": name, "roles": roles, "notify_address": notify})
    for key in ("upn", "oid", "persona"):
        values = [u[key] for u in out]
        if len(set(values)) != len(values):
            raise ArgumentError(f"two users share a {key}")
    if complete and {u["persona"] for u in out} != set(PERSONAS):
        raise ArgumentError("the list must hold exactly one user for each of the 11 personas (or pass complete=false)")
    return out


def run_sync(args: Mapping[str, Any]) -> dict[str, Any]:
    complete = args.get("complete", True)
    if not isinstance(complete, bool):
        raise ArgumentError("'complete' must be true or false")
    users = validate_users(args.get("users"), complete=complete)
    rt = runtime.get()
    store = Store(rt.sql_connection(), getattr(rt, "dialect", "tsql"))
    now = runtime.now().strftime("%Y-%m-%d %H:%M:%S")
    renamed = 0
    try:
        for u in users:
            cur = store.execute("DELETE FROM dir.user_directory WHERE oid = ? AND upn <> ?", (u["oid"], u["upn"]))    # the same person under a new UPN: one row per object ID
            renamed += max(int(cur.rowcount or 0), 0)
            store.upsert("dir.user_directory", ["upn"], {"upn": u["upn"], "oid": u["oid"], "display_name": u["display_name"], "roles": json.dumps(u["roles"]),
                                                          "notify_address": u["notify_address"], "enabled": 1, "synced_at": now})
        disabled = 0
        if complete:                                                  # a user the demo no longer has is disabled, never deleted (separation-of-duties history stays readable)
            marks = ", ".join("?" for _ in users)
            cur = store.execute(f"UPDATE dir.user_directory SET enabled = 0, synced_at = ? WHERE enabled = 1 AND upn NOT IN ({marks})", [now, *[u["upn"] for u in users]])
            disabled = max(int(cur.rowcount or 0), 0)
    finally:
        store.close()
    return {"status": "ok", "counts": {"users_synced": len(users), "users_with_notify_address": sum(1 for u in users if u["notify_address"]), "users_renamed": renamed, "users_disabled": disabled}}
