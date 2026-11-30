"""``sql-users`` mode: contained users by SID (type E, no Graph lookup) for the compute identities, then the grants file.

Rules (interfaces.md section 12.2 and 20.3):
* the job identity is the SQL Entra administrator; it creates ``CREATE USER [id-<service>-<env>] WITH SID = <client id as GUID in SQL byte order>, TYPE = E`` for every identity of the
  JSON argument (name -> client ID). No Graph call, no Directory Readers role. This is the G0-proven form (a hex SID literal inside ``EXEC(N'...')``), idempotent;
* a user that exists with a DIFFERENT SID (the managed identity was re-created) is dropped and created again; its grants are re-applied by the grants file;
* grants: ``/payload/grants/grants.template.sql`` (Demo/data/schema/templates, written by P04) rendered with the environment name, ``GO``-split, every statement guarded and
  idempotent. The template is rendered by ``tfdemo_common.sqlscript.render_template``, which refuses any value that is not a plain identifier.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, Mapping

from tfdemo_common.sqlscript import SqlScriptError, render_template, split_batches

from .context import ArgumentError, SqlError

_NAME = re.compile(r"^id-[a-z0-9]+(?:-[a-z0-9]+)+$")
_ENV = re.compile(r"^[a-z0-9][a-z0-9-]{1,14}$")
SERVICES = ("workbench", "approval-service", "docs-service", "mcp-adapters", "sim-trade-finance", "sim-core-banking", "sim-screening", "sim-payment-hub", "workflow")


def sid_literal(client_id: str) -> str:
    """The SID of an Entra application or managed identity: its client ID as a GUID in SQL Server byte order (little-endian first three groups), as a hex literal."""
    try:
        return "0x" + uuid.UUID(client_id).bytes_le.hex().upper()
    except ValueError:
        raise ArgumentError("an identity client ID is not a GUID") from None


def derive_env(names: list[str]) -> str:
    """`id-<service>-<env>` for every name: the environment is what follows the service (longest service name first). All names must agree."""
    envs = set()
    for n in names:
        for svc in sorted(SERVICES, key=len, reverse=True):
            prefix = f"id-{svc}-"
            if n.startswith(prefix):
                envs.add(n[len(prefix):])
                break
        else:
            raise ArgumentError(f"cannot derive the environment from identity '{n}': pass 'env' explicitly")
    if len(envs) != 1:
        raise ArgumentError("identities belong to different environments: pass 'env' explicitly")
    return envs.pop()


def validate(identities: Mapping[str, str]) -> None:
    if not identities:
        raise ArgumentError("'identities' is empty")
    for name, cid in identities.items():
        if not _NAME.match(name) or len(name) > 64:
            raise ArgumentError(f"identity name '{name[:40]}' is not of the form id-<service>-<env>")
        sid_literal(cid)


def create_user_batch(name: str, client_id: str) -> str:
    if not _NAME.match(name):
        raise ArgumentError("identity name is not valid")
    return f"IF DATABASE_PRINCIPAL_ID(N'{name}') IS NULL EXEC(N'CREATE USER [{name}] WITH SID = {sid_literal(client_id)}, TYPE = E')"


def apply_sql_users(conn: Any, identities: Mapping[str, str], env: str | None, grants_template: str, *, log: Any = None) -> dict[str, int]:
    validate(identities)
    env = env or derive_env(list(identities))
    if not _ENV.match(env):
        raise ArgumentError("environment name is not valid")
    cursor = conn.cursor()
    counts = {"identities": len(identities), "created": 0, "recreated": 0, "existing": 0, "grantBatches": 0}
    for name, cid in identities.items():
        expected = bytes.fromhex(sid_literal(cid)[2:])
        try:
            cursor.execute("SELECT sid FROM sys.database_principals WHERE name = ?", name)
            row = cursor.fetchone()
            if row is None:
                cursor.execute(create_user_batch(name, cid))
                counts["created"] += 1
            elif bytes(row[0]) != expected:
                cursor.execute(f"DROP USER [{name}]")
                cursor.execute(create_user_batch(name, cid))
                counts["recreated"] += 1
            else:
                counts["existing"] += 1
        except Exception as exc:  # noqa: BLE001
            raise SqlError(f"user {name}: {type(exc).__name__}: {str(exc)[:160]}") from None
        if log:
            log(f"user {name} ready")
    try:
        batches = split_batches(render_template(grants_template, {"ENV": env}))
    except SqlScriptError as exc:
        raise SqlError(f"grants template: {exc}") from None
    for i, batch in enumerate(batches, 1):
        try:
            cursor.execute(batch)
        except Exception as exc:  # noqa: BLE001
            raise SqlError(f"grants batch {i} of {len(batches)} failed: {type(exc).__name__}: {str(exc)[:160]}") from None
        counts["grantBatches"] += 1
    return counts


def load_grants_template(payload_dir: Path) -> str:
    p = payload_dir / "grants" / "grants.template.sql"
    if not p.is_file():
        raise ArgumentError("the grants template is not part of the image")
    return p.read_text(encoding="utf-8-sig")
