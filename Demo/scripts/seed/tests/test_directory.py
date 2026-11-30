"""``sync-user-directory``: the 11 persona users from a non-secret list, validation, renames, users the demo no longer has."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest

import tfdemo_seed
from tfdemo_seed import directory
from tfdemo_seed.errors import ArgumentError

DOMAIN = "sandbox-tenant.onmicrosoft.com"
ENTRA = Path(__file__).resolve().parents[2] / "entra" / "lib" / "EntraApps.ps1"


def users(**over):
    out = []
    for short, roles in directory.PERSONAS.items():
        out.append({"persona": short, "upn": f"tf.{short}@{DOMAIN}", "oid": str(uuid.uuid5(uuid.NAMESPACE_DNS, short)), "displayName": f"Persona {short}", "roles": list(roles),
                    "notifyAddress": f"demo+{short}@example.test"})
    return out


def sync(payload=None, **args):
    return tfdemo_seed.main("sync-user-directory", {"users": users() if payload is None else payload, **args})


def test_the_personas_mirror_the_entra_script():
    text = ENTRA.read_text(encoding="utf-8")
    block = text[text.index("function Get-DemoPersonas"):text.index("function Get-DemoWorkbenchRoleDefs")]
    found = {m.group(1): tuple(re.findall(r"'([^']+)'", m.group(2))) for m in re.finditer(r"short = '(\w+)'.*?roles = @\(([^)]*)\)", block)}
    assert found == directory.PERSONAS and len(found) == 11


def test_eleven_users_are_written_with_roles_and_the_notify_address(rt):
    out = sync()
    assert out == {"status": "ok", "counts": {"users_synced": 11, "users_with_notify_address": 11, "users_renamed": 0, "users_disabled": 0}}
    rows = {r[0]: r for r in rt.rows("SELECT upn, oid, display_name, roles, notify_address, enabled, synced_at FROM dir.user_directory")}
    assert len(rows) == 11
    lead = rows[f"tf.examlead@{DOMAIN}"]
    assert json.loads(lead[3]) == ["ExamTeamLead", "Examiner"] and lead[4] == "demo+examlead@example.test" and lead[5] == 1 and lead[6] == "2026-11-23 09:30:00"


def test_a_second_sync_changes_nothing(rt):
    sync()
    first = rt.dump("dir.user_directory")
    sync()
    assert rt.dump("dir.user_directory") == first


def test_the_upn_is_stored_in_lower_case_and_the_oid_in_canonical_form(rt):
    payload = users()
    payload[0]["upn"] = f"TF.TRADEOPS@{DOMAIN.upper()}"
    payload[0]["oid"] = payload[0]["oid"].upper()
    sync(payload)
    assert rt.rows("SELECT upn, oid FROM dir.user_directory WHERE upn LIKE 'tf.tradeops%'") == [(f"tf.tradeops@{DOMAIN}", str(uuid.uuid5(uuid.NAMESPACE_DNS, "tradeops")))]


def test_an_optional_extra_role_is_kept_and_a_user_without_a_mailbox_has_no_address(rt):
    payload = users()
    next(u for u in payload if u["persona"] == "examiner")["roles"] = ["Examiner", "SecondApprover"]
    next(u for u in payload if u["persona"] == "rm")["notifyAddress"] = None
    out = sync(payload)
    assert out["counts"]["users_with_notify_address"] == 10
    assert json.loads(rt.rows("SELECT roles FROM dir.user_directory WHERE upn LIKE 'tf.examiner@%'")[0][0]) == ["Examiner", "SecondApprover"]
    assert rt.rows("SELECT notify_address FROM dir.user_directory WHERE upn LIKE 'tf.rm@%'") == [(None,)]


def test_a_user_who_changes_upn_keeps_one_row_per_object_id(rt):
    sync()
    payload = users()
    payload[0]["upn"] = "tf.tradeops@new-tenant.example.test"
    out = sync(payload)
    assert out["counts"]["users_renamed"] == 1 and out["counts"]["users_disabled"] == 0
    assert rt.count("dir.user_directory") == 11 and rt.rows("SELECT COUNT(*) FROM dir.user_directory WHERE upn LIKE 'tf.tradeops@sandbox%'") == [(0,)]


def test_a_complete_sync_disables_a_user_the_demo_no_longer_has_instead_of_deleting_it(rt):
    sync()
    rt.raw.execute("INSERT INTO dir.user_directory (upn, oid, display_name, roles, enabled) VALUES ('tf.old@x.test', ?, 'Old', '[\"Examiner\"]', 1)", (str(uuid.uuid4()),))
    rt.raw.commit()
    out = sync()
    assert out["counts"]["users_disabled"] == 1 and rt.rows("SELECT enabled FROM dir.user_directory WHERE upn = 'tf.old@x.test'") == [(0,)] and rt.count("dir.user_directory") == 12


def test_a_partial_sync_leaves_the_other_users_alone(rt):
    sync()
    out = sync([users()[0]], complete=False)
    assert out["counts"]["users_disabled"] == 0 and rt.rows("SELECT COUNT(*) FROM dir.user_directory WHERE enabled = 1") == [(11,)]


def _mutate(index, **kw):
    def make():
        p = users()
        p[index].update(kw)
        return p
    return make


@pytest.mark.parametrize("make", [
    lambda: [],
    lambda: "not a list",
    lambda: users()[:10],                                                          # complete means 11
    lambda: users() + [users()[0]],                                                # duplicates
    _mutate(0, persona="boss"),
    _mutate(0, upn="tf.examiner@x.test"),                                          # UPN of another persona
    _mutate(0, upn="someone@x.test"),
    _mutate(0, oid="not-a-guid"),
    _mutate(0, roles=["Global.Admin"]),
    _mutate(0, roles=["Examiner"]),                                                # persona's own role missing
    _mutate(0, roles=["TradeOps.Officer", "TradeOps.Officer"]),
    _mutate(0, notifyAddress="no-at-sign"),
    _mutate(0, displayName=""),
    _mutate(0, displayName="x\x00y"),
    _mutate(0, password="hunter2"),                                                # no unexpected field, in particular no secret
])
def test_invalid_user_lists_are_refused_before_any_write(rt, make):
    with pytest.raises(ArgumentError) as err:
        sync(make())
    assert err.value.exit_code == 2 and rt.statements == []


def test_the_same_object_id_twice_is_refused(rt):
    payload = users()
    payload[1]["oid"] = payload[0]["oid"]
    with pytest.raises(ArgumentError):
        sync(payload)


def test_complete_must_be_boolean(rt):
    with pytest.raises(ArgumentError):
        sync(complete="yes")


def test_a_driver_error_does_not_leak_the_values(rt):
    rt.raw.execute("DROP TABLE dir.user_directory")
    from tfdemo_seed.errors import SqlError

    with pytest.raises(SqlError) as err:
        sync()
    assert "tf.tradeops" not in str(err.value) and "demo+" not in str(err.value)
