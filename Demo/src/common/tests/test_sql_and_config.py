"""SQL client helpers, platform-token provider, settings and the GO-batch splitter."""

from __future__ import annotations

import sqlite3
import struct

import pytest

from tfdemo_common.appsettings import get_int, load_settings
from tfdemo_common.config import ConfigError, Settings, parse_audiences
from tfdemo_common.platform_token import PlatformTokenProvider
from tfdemo_common.sql import SQL_COPT_SS_ACCESS_TOKEN, SQL_SCOPE, SqlConnectionError, SqlConnectionFactory, build_connection_string, is_integrity_error, is_transient, rows_as_dicts, token_struct
from tfdemo_common.sqlscript import SqlScriptError, apply_script, iter_numbered_files, render_template, split_batches


# ------------------------------------------------------------------ SQL client (interfaces section 10.1)
def test_token_struct_is_length_prefixed_utf16le():
    blob = token_struct("abc")
    assert blob == struct.pack("<I6s", 6, "abc".encode("utf-16-le")) and len(blob) == 10


def test_connection_string_has_encryption_and_no_credentials():
    cs = build_connection_string("sql-x.database.windows.net", "sqldb-tfdemo")
    assert "Driver={ODBC Driver 18 for SQL Server}" in cs and "Encrypt=yes" in cs and "TrustServerCertificate=no" in cs
    assert "Server=tcp:sql-x.database.windows.net,1433" in cs and "Database=sqldb-tfdemo" in cs
    lowered = cs.lower()
    assert not any(word in lowered for word in ("password", "pwd", "uid", "user id", "authentication"))
    for bad in ("x;Encrypt=no", "x}", "{x"):
        with pytest.raises(ValueError):
            build_connection_string(bad, "db")
    with pytest.raises(ValueError):
        build_connection_string("", "db")


class FakeAccess:
    def __init__(self, token="tok", expires_on=10_000):
        self.token, self.expires_on = token, expires_on


class FakeCredential:
    def __init__(self):
        self.scopes, self.n = [], 0

    def get_token(self, scope):
        self.scopes.append(scope)
        self.n += 1
        return FakeAccess(f"tok-{self.n}", 10_000 + self.n * 3600)


class FakePyodbc:
    def __init__(self, failures=()):
        self.failures, self.calls = list(failures), []

    def connect(self, cs, attrs_before=None, autocommit=None):
        self.calls.append((cs, attrs_before, autocommit))
        if self.failures:
            raise self.failures.pop(0)
        return "connection"


def test_connect_passes_the_entra_token_and_keeps_autocommit_off():
    cred, odbc = FakeCredential(), FakePyodbc()
    factory = SqlConnectionFactory("s.database.windows.net", "db", credential=cred, pyodbc_module=odbc)
    assert factory.connect() == "connection"
    cs, attrs, autocommit = odbc.calls[0]
    assert cred.scopes == [SQL_SCOPE] and autocommit is False
    assert attrs == {SQL_COPT_SS_ACCESS_TOKEN: token_struct("tok-1")} and SQL_COPT_SS_ACCESS_TOKEN == 1256


def test_serverless_resume_is_retried_with_a_fresh_token_each_time():
    cred = FakeCredential()
    odbc = FakePyodbc([Exception("40613", "Database is not currently available"), Exception("HYT00", "Login timeout expired")])
    sleeps, now = [], [0.0]

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    factory = SqlConnectionFactory("s", "db", credential=cred, pyodbc_module=odbc, sleep=sleep, clock=lambda: now[0])
    assert factory.connect(max_wait_seconds=60, retry_delay_seconds=5) == "connection"
    assert sleeps == [5, 5] and cred.n == 3


def test_non_transient_error_fails_at_once_and_a_resume_that_never_ends_stops():
    odbc = FakePyodbc([Exception("28000", "Login failed for user")])
    factory = SqlConnectionFactory("s", "db", credential=FakeCredential(), pyodbc_module=odbc, sleep=lambda s: None)
    with pytest.raises(SqlConnectionError):
        factory.connect()
    assert len(odbc.calls) == 1
    now = [0.0]
    stuck = FakePyodbc([Exception("40613", "unavailable")] * 50)
    factory = SqlConnectionFactory("s", "db", credential=FakeCredential(), pyodbc_module=stuck, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
    with pytest.raises(SqlConnectionError):
        factory.connect(max_wait_seconds=20, retry_delay_seconds=5)
    assert len(stuck.calls) <= 5


def test_error_classification_and_rows_as_dicts():
    assert is_transient(Exception("08S01", "link failure")) and not is_transient(Exception("42000", "syntax"))
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (a TEXT PRIMARY KEY, b INT)")
    conn.execute("INSERT INTO t VALUES ('x', 1)")
    with pytest.raises(sqlite3.IntegrityError) as info:
        conn.execute("INSERT INTO t VALUES ('x', 2)")
    assert is_integrity_error(info.value) and is_integrity_error(Exception("23000", "duplicate key")) and not is_integrity_error(Exception("42S02", "no table"))
    cur = conn.execute("SELECT a, b FROM t")
    assert rows_as_dicts(cur) == [{"a": "x", "b": 1}]


# ------------------------------------------------------------------ platform token
def test_platform_token_is_cached_and_refreshed_before_expiry():
    cred, now = FakeCredential(), [1000.0]
    provider = PlatformTokenProvider("api://tf-platform-demo/.default", credential=cred, clock=lambda: now[0])
    assert provider.get_token() == "tok-1" and provider.get_token() == "tok-1" and cred.n == 1
    now[0] = 10_000 + 3600 - 301                       # one second outside the 5-minute refresh margin: still cached
    assert provider.get_token() == "tok-1"
    now[0] = 10_000 + 3600 - 300                       # inside the margin: refreshed
    assert provider.get_token() == "tok-2"
    assert cred.scopes == ["api://tf-platform-demo/.default"] * 2


def test_platform_headers_forward_the_user_assertion_unchanged():
    provider = PlatformTokenProvider("api://tf-platform-demo/.default", credential=FakeCredential(), clock=lambda: 0)
    assert provider.headers() == {"Authorization": "Bearer tok-1"}
    assert provider.headers("user.access.token") == {"Authorization": "Bearer tok-1", "X-TF-User-Assertion": "user.access.token"}
    with pytest.raises(ValueError):
        PlatformTokenProvider("api://tf-platform-demo")


# ------------------------------------------------------------------ configuration
TENANT = "11111111-2222-3333-4444-555555555555"


def test_settings_from_env():
    env = {
        "TF_TENANT_ID": TENANT, "AZURE_CLIENT_ID": "cid", "TF_PLATFORM_AUDIENCES": "guid-1, api://tf-platform-demo",
        "TF_WORKBENCH_AUDIENCES": "guid-2,api://tf-workbench-demo", "TF_SQL_SERVER": "s.database.windows.net", "TF_SQL_DATABASE": "sqldb-tfdemo",
        "TF_URL_APPROVAL": "https://approval.example.test/", "TF_URL_DOCS": "https://docs.example.test",
    }
    s = Settings.from_env(env)
    assert s.platform_audiences == {"guid-1", "api://tf-platform-demo"} and s.workbench_audiences == {"guid-2", "api://tf-workbench-demo"}
    assert s.url("approval") == "https://approval.example.test" and s.url("DOCS") == "https://docs.example.test"
    with pytest.raises(ConfigError):
        s.url("pay")


@pytest.mark.parametrize("env", [{}, {"TF_TENANT_ID": "not-a-guid"}, {"TF_TENANT_ID": TENANT}, {"TF_TENANT_ID": TENANT, "TF_PLATFORM_AUDIENCES": " , "}])
def test_settings_fail_closed(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_audience_parsing():
    assert parse_audiences("a,b , a") == {"a", "b"}
    with pytest.raises(ConfigError):
        parse_audiences(None)
    assert Settings.from_env({"TF_TENANT_ID": TENANT}, require_platform_audiences=False).platform_audiences == frozenset()


# ------------------------------------------------------------------ app settings
@pytest.fixture
def dirdb():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("ATTACH DATABASE ':memory:' AS dir")
    conn.execute("CREATE TABLE dir.app_setting (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL)")
    conn.execute("INSERT INTO dir.app_setting VALUES ('G4_LIMIT_USD', '100000'), ('DEFAULT_PLACE', 'Dubai')")
    return conn


def test_load_settings(dirdb):
    settings = load_settings(dirdb.cursor())
    assert get_int(settings, "G4_LIMIT_USD", 1) == 100000 and get_int(settings, "MISSING", 7) == 7


# ------------------------------------------------------------------ GO batches (shared rule with the ops-runner `schema` mode)
def test_split_batches():
    script = "-- header\nCREATE TABLE a (x int);\nGO\n\n  go  -- end of first\nSELECT 1;\nGo\nSELECT 2;\nSELECT 3;\n"
    assert split_batches(script) == ["-- header\nCREATE TABLE a (x int);", "SELECT 1;", "SELECT 2;\nSELECT 3;"]


def test_go_inside_a_block_comment_or_a_word_is_not_a_separator():
    script = "SELECT 1;\n/*\nGO\n*/\nSELECT 2;\nGOTO label;\n-- GO\nSELECT 3;"
    assert split_batches(script) == [script]


def test_comment_only_batches_are_dropped_and_bad_input_refused():
    assert split_batches("-- only a comment\nGO\nSELECT 1;\nGO\n/* block */\nGO") == ["SELECT 1;"]
    with pytest.raises(SqlScriptError):
        split_batches("SELECT 1;\nGO 5\n")
    with pytest.raises(SqlScriptError):
        split_batches("SELECT 1; /* never closed")


def test_apply_script_runs_each_batch_in_order():
    ran = []

    class Cur:
        def execute(self, sql, *params):
            ran.append(sql)

    assert apply_script(Cur(), "A;\nGO\nB;\nGO\nC;") == 3 and ran == ["A;", "B;", "C;"]


def test_template_rendering_refuses_missing_or_unsafe_values():
    assert render_template("[id-workflow-{{ENV}}]", {"ENV": "dev1"}) == "[id-workflow-dev1]"
    with pytest.raises(SqlScriptError):
        render_template("{{ENV}} {{OTHER}}", {"ENV": "dev"})
    for unsafe in ("dev]; DROP USER x; --", "", "a b", "x" * 41):
        with pytest.raises(SqlScriptError):
            render_template("{{ENV}}", {"ENV": unsafe})


def test_numbered_files_sort_and_filter():
    names = ["012_defaults.sql", "README.md", "001_schemas.sql", "grants.template.sql", "02_bad.sql", "003_tf_runtime.sql", "ext"]
    assert iter_numbered_files(names) == ["001_schemas.sql", "003_tf_runtime.sql", "012_defaults.sql"]
