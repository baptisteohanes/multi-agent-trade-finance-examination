"""Unit tests of the ops-runner (P10-T05). No Azure, no SQL Server, no network: SQL is a fake cursor, Blob is a fake opener.

Run (stdlib only; Python 3.12 or newer):
    python -B -m unittest discover -s Demo/scripts/hooks/ops-runner/tests -v
"""

from __future__ import annotations

import base64
import io
import json
import re
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve()
RUNNER_ROOT = HERE.parents[1]                     # Demo/scripts/hooks/ops-runner
DEMO = HERE.parents[4]                            # Demo
for p in (RUNNER_ROOT, DEMO / "src" / "common"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tfdemo_common.sqlscript import render_template, split_batches  # noqa: E402

from ops_runner import context as ctxmod  # noqa: E402
from ops_runner import modes, netcheck, schema, users  # noqa: E402
from ops_runner.context import (  # noqa: E402
    ArgumentError,
    BlobContainer,
    BlobError,
    Context,
    DependencyError,
    JobTimeout,
    Settings,
    SqlError,
)

RUN_ID = str(uuid.uuid4())
SCHEMA_DIR = DEMO / "data" / "schema"


class FakeDb:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.migrations: dict[str, str] = {}
        self.users: dict[str, bytes] = {}
        self.fail_when = None
        self.closed = False


class FakeCursor:
    def __init__(self, db: FakeDb) -> None:
        self.db = db
        self._rows: list[tuple] = []

    def execute(self, sql: str, *params):
        self.db.executed.append((sql, params))
        if self.db.fail_when and self.db.fail_when(sql):
            raise RuntimeError("simulated server error")
        s = sql.strip()
        self._rows = []
        if s.startswith("SELECT sha256 FROM dbo.schema_migration"):
            self._rows = [(self.db.migrations[params[0]],)] if params[0] in self.db.migrations else []
        elif s.startswith("INSERT INTO dbo.schema_migration"):
            self.db.migrations[params[0]] = params[1]
        elif s.startswith("SELECT sid FROM sys.database_principals"):
            self._rows = [(self.db.users[params[0]],)] if params[0] in self.db.users else []
        elif "CREATE USER [" in s:
            m = re.search(r"CREATE USER \[([^\]]+)\] WITH SID = (0x[0-9A-F]{32}), TYPE = E", s)
            assert m, s
            self.db.users[m.group(1)] = bytes.fromhex(m.group(2)[2:])
        elif s.startswith("DROP USER ["):
            self.db.users.pop(re.match(r"DROP USER \[([^\]]+)\]", s).group(1), None)  # type: ignore[union-attr]
        return self

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, db: FakeDb) -> None:
        self.db = db
        self.autocommit = False

    def cursor(self):
        return FakeCursor(self.db)

    def close(self):
        self.db.closed = True


class FakeFactory:
    def __init__(self, db: FakeDb, error: Exception | None = None) -> None:
        self.db, self.error, self.calls = db, error, []

    def connect(self, max_wait_seconds: float = 120.0):
        self.calls.append(max_wait_seconds)
        if self.error:
            raise self.error
        return FakeConn(self.db)


def make_ctx(tmp: Path | None = None, db: FakeDb | None = None, **kw):
    out = io.StringIO()
    settings = Settings(sql_server="sql-x.database.windows.net", sql_database="sqldb-tfdemo", storage_account="stcs22demodev1a2b3", client_id=str(uuid.uuid4()),
                        payload_dir=str(tmp / "payload") if tmp else "/payload", work_dir=str(tmp / "work") if tmp else "/tmp/ops-out")
    for k, v in list(kw.items()):
        if hasattr(settings, k):
            setattr(settings, k, v)
            kw.pop(k)
    ctx = Context(settings, RUN_ID, out=out, connection_factory=FakeFactory(db or FakeDb()), **kw)
    return ctx, out


def lines(out: io.StringIO) -> list[dict]:
    return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


def b64(obj) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


class SchemaFiles(unittest.TestCase):
    def test_every_numbered_file_in_name_order_and_no_templates(self):
        files = schema.discover(SCHEMA_DIR)
        names = [f.key for f in files if not f.key.startswith("ext/")]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), 12)
        self.assertEqual(names[0], "001_schemas.sql")
        self.assertEqual(names[-1], "012_defaults.sql")  # NOT only 001_*: Q-P04-1
        self.assertFalse(any("templates" in f.key for f in files))

    def test_ext_phases_after_base_in_phase_order(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "001_a.sql").write_text("SELECT 1")
            for ph, fn in (("p10", "002_b.sql"), ("p05", "010_x.sql"), ("p05", "002_y.sql"), ("p07", "001_z.sql")):
                (d / "ext" / ph).mkdir(parents=True, exist_ok=True)
                (d / "ext" / ph / fn).write_text("SELECT 1")
            (d / "ext" / "notes").mkdir()
            (d / "ext" / "notes" / "001_no.sql").write_text("SELECT 1")
            keys = [f.key for f in schema.discover(d)]
            self.assertEqual(keys, ["001_a.sql", "ext/p05/002_y.sql", "ext/p05/010_x.sql", "ext/p07/001_z.sql", "ext/p10/002_b.sql"])
            self.assertEqual([f.key for f in schema.discover(d, ["p07"])], ["001_a.sql", "ext/p07/001_z.sql"])
            with self.assertRaises(ArgumentError):
                schema.discover(d, ["../x"])

    def test_hash_ignores_line_endings_and_bom(self):
        a = "CREATE TABLE x (a int)\nGO\n"
        self.assertEqual(schema.sha256_of(a), schema.sha256_of(a.replace("\n", "\r\n")))
        self.assertEqual(schema.sha256_of(a), schema.sha256_of("\ufeff" + a))

    def test_real_schema_files_split_cleanly(self):
        for f in schema.discover(SCHEMA_DIR):
            self.assertGreater(len(split_batches(schema.normalize(f.path.read_text(encoding="utf-8-sig")))), 0, f.key)


class ApplySchema(unittest.TestCase):
    def test_applies_all_then_skips_then_refuses_a_changed_file(self):
        db = FakeDb()
        conn = FakeConn(db)
        discovered = list(schema.discover(SCHEMA_DIR))
        n_files = len(discovered)   # counted from the tree: the numbered files plus ext/p06, ext/p07 and whatever a later unit adds (never a hard-coded count)
        self.assertGreaterEqual(n_files, 12)
        expected_batches = sum(len(split_batches(schema.normalize(f.path.read_text(encoding="utf-8-sig")))) for f in discovered)
        c1 = schema.apply_schema(conn, SCHEMA_DIR)
        self.assertEqual((c1["files"], c1["applied"], c1["skipped"], c1["batches"]), (n_files, n_files, 0, expected_batches))
        self.assertTrue(db.executed[0][0].startswith("IF OBJECT_ID(N'dbo.schema_migration'"))
        self.assertEqual(len(db.migrations), n_files)
        c2 = schema.apply_schema(conn, SCHEMA_DIR)
        self.assertEqual((c2["applied"], c2["skipped"], c2["batches"]), (0, n_files, 0))
        db.migrations["003_tf_runtime.sql"] = "0" * 64
        with self.assertRaises(SqlError) as cm:
            schema.apply_schema(conn, SCHEMA_DIR)
        self.assertEqual(cm.exception.exit_code, 4)
        self.assertIn("different content", str(cm.exception))

    def test_sql_error_names_file_and_batch_and_stops(self):
        db = FakeDb()
        db.fail_when = lambda sql: "CREATE SCHEMA" in sql.upper() and "wf" in sql
        with self.assertRaises(SqlError) as cm:
            schema.apply_schema(FakeConn(db), SCHEMA_DIR)
        self.assertRegex(str(cm.exception), r"001_schemas\.sql batch \d+ of \d+ failed")
        self.assertEqual(db.migrations, {})  # nothing recorded for a file that did not finish

    def test_ext_files_are_applied_and_recorded_with_their_path(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "001_a.sql").write_text("SELECT 1\nGO\nSELECT 2")
            (d / "ext" / "p05").mkdir(parents=True)
            (d / "ext" / "p05" / "001_x.sql").write_text("SELECT 3")
            db = FakeDb()
            c = schema.apply_schema(FakeConn(db), d)
            self.assertEqual((c["applied"], c["batches"]), (2, 3))
            self.assertIn("ext/p05/001_x.sql", db.migrations)

    def test_time_budget_is_checked_per_file(self):
        calls = []
        with self.assertRaises(JobTimeout):
            schema.apply_schema(FakeConn(FakeDb()), SCHEMA_DIR, check_time=lambda: (calls.append(1), (_ for _ in ()).throw(JobTimeout("late")) if len(calls) > 2 else None))
        self.assertEqual(len(calls), 3)


class SqlUsers(unittest.TestCase):
    CID = "00112233-4455-6677-8899-aabbccddeeff"

    def test_sid_is_the_client_id_as_a_guid_in_sql_byte_order(self):
        self.assertEqual(users.sid_literal(self.CID), "0x33221100554477668899AABBCCDDEEFF")
        with self.assertRaises(ArgumentError):
            users.sid_literal("not-a-guid")

    def test_create_user_batch_is_guarded_and_typed_e(self):
        b = users.create_user_batch("id-workflow-dev", self.CID)
        self.assertIn("DATABASE_PRINCIPAL_ID(N'id-workflow-dev') IS NULL", b)
        self.assertIn("WITH SID = 0x33221100554477668899AABBCCDDEEFF, TYPE = E", b)

    def test_names_are_validated_against_injection(self):
        for bad in ("workflow", "id-x]; DROP TABLE y;--", "ID-Workflow-dev", "id-", "id-a b-dev"):
            with self.assertRaises(ArgumentError, msg=bad):
                users.validate({bad: self.CID})
        with self.assertRaises(ArgumentError):
            users.validate({})

    def test_env_is_derived_from_the_names_and_must_agree(self):
        self.assertEqual(users.derive_env(["id-workflow-dev", "id-sim-trade-finance-dev", "id-docs-service-dev"]), "dev")
        with self.assertRaises(ArgumentError):
            users.derive_env(["id-workflow-dev", "id-docs-service-test"])
        with self.assertRaises(ArgumentError):
            users.derive_env(["id-unknown-dev"])

    def test_creates_recreates_and_keeps_users_then_renders_the_real_grants_template(self):
        db = FakeDb()
        ids = {f"id-{s}-dev": str(uuid.uuid4()) for s in users.SERVICES}
        tpl = (SCHEMA_DIR / "templates" / "grants.template.sql").read_text(encoding="utf-8-sig")
        c1 = users.apply_sql_users(FakeConn(db), ids, None, tpl)
        self.assertEqual((c1["identities"], c1["created"], c1["recreated"], c1["existing"]), (9, 9, 0, 0))
        grants = [s for s, _ in db.executed if "GRANT" in s]
        self.assertTrue(grants)
        self.assertTrue(all("{{" not in s for s, _ in db.executed))
        self.assertTrue(any("id-workflow-dev" in s for s in grants))
        c2 = users.apply_sql_users(FakeConn(db), ids, "dev", tpl)
        self.assertEqual((c2["created"], c2["recreated"], c2["existing"]), (0, 0, 9))
        ids["id-workflow-dev"] = str(uuid.uuid4())  # the managed identity was re-created: another client ID, another SID
        c3 = users.apply_sql_users(FakeConn(db), ids, "dev", tpl)
        self.assertEqual((c3["created"], c3["recreated"], c3["existing"]), (0, 1, 8))
        self.assertTrue(any(s.startswith("DROP USER [id-workflow-dev]") for s, _ in db.executed))
        self.assertEqual(db.users["id-workflow-dev"], bytes.fromhex(users.sid_literal(ids["id-workflow-dev"])[2:]))

    def test_template_value_must_be_an_identifier(self):
        with self.assertRaises(ArgumentError):
            users.apply_sql_users(FakeConn(FakeDb()), {"id-workflow-dev": self.CID}, "dev'; DROP", "x")

    def test_real_template_has_only_the_env_placeholder(self):
        tpl = (SCHEMA_DIR / "templates" / "grants.template.sql").read_text(encoding="utf-8-sig")
        self.assertEqual(set(re.findall(r"\{\{([A-Z_]+)\}\}", tpl)), {"ENV"})
        self.assertNotIn("{{", render_template(tpl, {"ENV": "dev"}))


class Arguments(unittest.TestCase):
    def test_parse_rejects_bad_input(self):
        self.assertEqual(modes.parse_arguments(""), {})
        for bad in ("***", b64([1, 2]), base64.b64encode(b"x" * 20000).decode(), base64.b64encode(b"{not json").decode()):
            with self.assertRaises(ArgumentError):
                modes.parse_arguments(bad)

    def test_mode_specific_arguments_override_flat_keys(self):
        args = {"env": "dev", "schema": {"phases": ["p04"]}, "sql-users": {"env": "tst"}}
        self.assertEqual(modes.mode_arguments(args, "schema"), {"env": "dev", "phases": ["p04"]})
        self.assertEqual(modes.mode_arguments(args, "sql-users"), {"env": "tst"})
        self.assertEqual(modes.mode_arguments(args, "sql-ping"), {"env": "dev"})


class Dispatcher(unittest.TestCase):
    def test_ping_succeeds_and_prints_step_and_result_lines(self):
        ctx, out = make_ctx()
        code = modes.run(ctx, ["sql-ping"], {})
        ls = lines(out)
        self.assertEqual(code, 0)
        self.assertEqual([x["ops"] for x in ls], ["step", "result"])
        self.assertEqual(ls[-1]["status"], "ok")
        self.assertEqual(ls[-1]["exitCode"], 0)
        self.assertEqual(ls[-1]["runId"], RUN_ID)
        self.assertIn("sql-ping.resumeMs", ls[-1]["counts"])
        self.assertTrue(ctx._factory.calls and ctx._factory.calls[0] == 120.0)  # noqa: SLF001
        self.assertTrue(ctxmod._current is None)  # noqa: SLF001

    def test_connection_uses_autocommit(self):
        db = FakeDb()
        ctx, _ = make_ctx(db=db)
        conn = ctx.sql_connection()
        self.assertTrue(conn.autocommit)

    def test_unreachable_sql_is_exit_3(self):
        ctx, out = make_ctx()
        ctx._factory = FakeFactory(FakeDb(), RuntimeError("login timeout"))  # noqa: SLF001
        self.assertEqual(modes.run(ctx, ["sql-ping"], {}), 3)
        self.assertEqual(lines(out)[-1]["status"], "failed")

    def test_unknown_mode_is_exit_2_and_runs_nothing(self):
        ctx, out = make_ctx()
        self.assertEqual(modes.run(ctx, ["sql-ping", "format-disk"], {}), 2)
        self.assertEqual([x["ops"] for x in lines(out)], ["result"])

    def test_first_failure_stops_the_batch(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            (tmp / "payload").mkdir()
            db = FakeDb()
            ctx, out = make_ctx(tmp, db)  # payload has no schema folder: `schema` fails with an argument error
            code = modes.run(ctx, ["schema", "sql-users", "sql-ping"], {})
            ls = lines(out)
            self.assertEqual(code, 2)
            self.assertEqual([x["mode"] for x in ls if x["ops"] == "step"], ["schema"])
            self.assertEqual(ls[-1]["status"], "failed")

    def test_schema_users_ping_in_one_execution(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            payload = tmp / "payload"
            (payload / "schema").mkdir(parents=True)
            for f in SCHEMA_DIR.glob("*.sql"):
                (payload / "schema" / f.name).write_bytes(f.read_bytes())
            (payload / "grants").mkdir()
            (payload / "grants" / "grants.template.sql").write_bytes((SCHEMA_DIR / "templates" / "grants.template.sql").read_bytes())
            db = FakeDb()
            ctx, out = make_ctx(tmp, db)
            ids = {f"id-{s}-dev": str(uuid.uuid4()) for s in users.SERVICES}
            code = modes.run(ctx, ["schema", "sql-users", "sql-ping"], {"identities": ids, "schema": {"phases": ["p04"]}})
            ls = lines(out)
            self.assertEqual(code, 0, ls[-1])
            self.assertEqual([x["mode"] for x in ls if x["ops"] == "step"], ["schema", "sql-users", "sql-ping"])
            self.assertEqual(ls[-1]["counts"]["schema.applied"], 12)
            self.assertEqual(ls[-1]["counts"]["sql-users.created"], 9)
            self.assertTrue(db.closed)

    def test_seed_modes_report_not_built_without_the_payload(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            (tmp / "payload").mkdir()
            ctx, out = make_ctx(tmp)
            self.assertEqual(modes.run(ctx, ["seed", "reset", "sync-user-directory"], {"runDate": "2026-11-21"}), 0)
            ls = lines(out)
            self.assertEqual([x["status"] for x in ls if x["ops"] == "step"], ["not-built"] * 3)
            self.assertEqual(ls[-1]["status"], "not-built")

    def test_payload_entry_contract(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            seed = tmp / "payload" / "seed" / "tfdemo_seed"
            seed.mkdir(parents=True)
            (seed / "__init__.py").write_text(
                "from ops_runner.context import sql_connection, blob_container, logger\n"
                "def main(mode, args):\n"
                "    logger.info('seed %s for %s', mode, args.get('runDate'))\n"
                "    if args.get('boom'): raise RuntimeError('secret detail password=hunter2xx')\n"
                "    return {'status': 'ok', 'counts': {'dir.user_directory': 11}}\n")
            ctx, out = make_ctx(tmp)
            self.assertEqual(modes.run(ctx, ["seed"], {"runDate": "2026-11-21"}), 0)
            ls = lines(out)
            self.assertEqual(ls[-1]["counts"], {"seed.dir.user_directory": 11})
            self.assertTrue(any(x.get("level") == "info" for x in ls))
            ctx2, out2 = make_ctx(tmp)
            self.assertEqual(modes.run(ctx2, ["seed"], {"runDate": "2026-11-21", "boom": True}), 6)
            text = out2.getvalue()
            self.assertNotIn("hunter2xx", text)  # the exception text is never printed
            self.assertIn("payload seed raised RuntimeError", text)  # only the exception type is
            ctx3, out3 = make_ctx(tmp)
            self.assertEqual(modes.run(ctx3, ["seed"], {"runDate": "21/11/2026"}), 2)
            sys.modules.pop("tfdemo_seed", None)
            sys.path[:] = [p for p in sys.path if "payload" not in p]

    def test_time_budget(self):
        t = [0.0]
        ctx, out = make_ctx(clock=lambda: t[0], timeout_seconds=10)
        t[0] = 11.0
        self.assertEqual(modes.run(ctx, ["sql-ping"], {}), 7)

    def test_emit_redacts_secrets(self):
        ctx, out = make_ctx()
        ctx.log("x", "login password=Hunter2Hunter2 bearer abcdefghijklmnop12345 eyJabcdefgh.eyJabcdefgh.sigsigsig")
        text = out.getvalue()
        for secret in ("Hunter2Hunter2", "abcdefghijklmnop12345", "eyJabcdefgh"):
            self.assertNotIn(secret, text)

    def test_main_rejects_bad_arguments_with_a_result_line(self):
        from ops_runner import __main__ as entry

        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            code = entry.main(["--mode", "sql-ping", "--args-b64", "***", "--run-id", RUN_ID])
        finally:
            sys.stdout = old
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(buf.getvalue())["exitCode"], 2)


class Blob(unittest.TestCase):
    class Resp:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(self, calls):
        def open_(req, timeout=0):
            calls.append((req.full_url, req.get_method(), dict(req.header_items()), req.data))
            return self.Resp()

        return open_

    def test_only_the_two_containers_and_safe_names(self):
        for bad in ("evidence", "docs", "exports", "$web"):
            with self.assertRaises(BlobError):
                BlobContainer("stcs22demodev1a2b3", bad, lambda: "t")
        c = BlobContainer("stcs22demodev1a2b3", "layout", lambda: "t", self.opener([]))
        for bad in ("../x", "/abs", "a/../b", ""):
            with self.assertRaises(BlobError):
                c.put(bad, b"x")

    def test_put_request_shape(self):
        calls: list = []
        c = BlobContainer("stcs22demodev1a2b3", "scenario-packs", lambda: "tok", self.opener(calls))
        self.assertEqual(c.put("HP-1/lc 1.pdf", b"%PDF", "application/pdf"), 201)
        url, method, headers, data = calls[0]
        self.assertEqual((url, method, data), ("https://stcs22demodev1a2b3.blob.core.windows.net/scenario-packs/HP-1/lc%201.pdf", "PUT", b"%PDF"))
        self.assertEqual(headers["X-ms-blob-type"], "BlockBlob")
        self.assertEqual(headers["Authorization"], "Bearer tok")

    def test_blob_put_mode_uploads_generated_files_or_reports_not_built(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            (tmp / "payload").mkdir()
            ctx, out = make_ctx(tmp, blob_opener=self.opener([]))
            self.assertEqual(modes.run(ctx, ["blob-put"], {"source": "scenario-packs", "runDate": "2026-11-21"}), 0)
            self.assertEqual(lines(out)[-1]["status"], "not-built")
            gen = tmp / "work" / "scenario-packs" / "HP-1"
            gen.mkdir(parents=True)
            (gen / "a.pdf").write_bytes(b"%PDF-1")
            (gen / "b.pdf").write_bytes(b"%PDF-22")
            calls: list = []
            ctx2, out2 = make_ctx(tmp, blob_opener=self.opener(calls), credential=type("C", (), {"get_token": lambda self, s: type("T", (), {"token": "tok"})()})())
            self.assertEqual(modes.run(ctx2, ["blob-put"], {"source": "scenario-packs"}), 0)
            self.assertEqual(lines(out2)[-1]["counts"], {"blob-put.files": 2, "blob-put.bytes": 13})
            self.assertEqual(len(calls), 2)

    def test_blob_put_refuses_unlisted_sources_and_paths(self):
        ctx, out = make_ctx()
        for args in ({"source": "evidence"}, {"source": "../etc"}, {"source": "https://evil.example/x"}, {}):
            self.assertEqual(modes.run(make_ctx()[0], ["blob-put"], args), 2, args)


class NetCheck(unittest.TestCase):
    def test_targets_are_validated(self):
        ok = netcheck.validate_targets([{"name": "sql", "host": "sql-x.database.windows.net", "port": 1433}])
        self.assertEqual(ok[0]["port"], 1433)
        for bad in ({"host": "localhost", "port": 443}, {"host": "10.0.0.4", "port": 443}, {"host": "a.example.com", "port": 22}, {"host": "evil.example.com/x", "port": 443}):
            with self.assertRaises(ArgumentError):
                netcheck.validate_targets([bad])

    def test_default_targets_come_from_the_static_environment(self):
        s = Settings(sql_server="sql-x.database.windows.net", storage_account="stcs22demodev1a2b3")
        t = netcheck.default_targets(s, "kv-cs22demo-dev-abc12.vault.azure.net")
        self.assertEqual([x["name"] for x in t], ["sql", "blob", "queue", "table", "keyvault"])

    def test_egress_url_must_be_plain_https(self):
        with self.assertRaises(ArgumentError):
            netcheck.check_egress([{"url": "http://x.example.com"}])


class Packaging(unittest.TestCase):
    def test_dockerfile_rules(self):
        d = (RUNNER_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(d, r'ENTRYPOINT \["python", "-m", "ops_runner"\]')
        self.assertIn("--require-hashes", d)
        self.assertIn("msodbcsql18", d)
        self.assertIn("USER 10001", d)
        self.assertIn("COPY payload /payload", d)
        self.assertIsNone(re.search(r"(?im)^\s*(ENV|ARG)\s+\S*(SECRET|PASSWORD|KEY|TOKEN)\S*", d))

    def test_dockerfile_installs_the_generator_lock_with_hashes_before_the_payload_is_copied(self):
        """The seed modes import tfdemo_dataset: the image installs Demo/data/generator/requirements.lock (production lock, hashes required), never the dev lock."""
        d = (RUNNER_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY payload/generator/requirements.lock /tmp/generator.lock", d)
        self.assertRegex(d, r"pip install --no-cache-dir --require-hashes -r /tmp/generator\.lock && rm /tmp/generator\.lock")
        self.assertNotIn("requirements-dev", d)
        self.assertLess(d.index("/tmp/generator.lock"), d.index("COPY payload /payload"))
        lock = (DEMO / "data" / "generator" / "requirements.lock").read_text(encoding="utf-8")
        self.assertIn("--hash=sha256:", lock)
        self.assertNotRegex(lock, r"--hash=(md5|sha1):")

    def test_the_seed_payload_needs_only_what_the_image_installs(self):
        """Every third-party package the generator names in its lock is installed by the image; the seed payload itself imports only the standard library, tfdemo_common, ops_runner and the generator."""
        lock = (DEMO / "data" / "generator" / "requirements.lock").read_text(encoding="utf-8").lower()
        for package in ("reportlab", "pypdf", "pillow", "arabic-reshaper", "python-bidi", "pyyaml"):
            self.assertRegex(lock, rf"(?m)^{package}==", package)
        stdlib = set(sys.stdlib_module_names)
        allowed = {"tfdemo_common", "tfdemo_dataset", "tfdemo_seed", "ops_runner"}
        seed_root = DEMO / "scripts" / "seed" / "payload"
        for f in seed_root.rglob("*.py"):
            for m in re.finditer(r"(?m)^\s*(?:from|import)\s+([A-Za-z_][\w]*)", f.read_text(encoding="utf-8")):
                top = m.group(1)
                if top.startswith("_") or top in stdlib or top in allowed:
                    continue
                self.fail(f"{f.name} imports {top}, which the ops-runner image does not install")

    def test_no_module_prints_raw_exception_text_or_environment(self):
        for f in (RUNNER_ROOT / "ops_runner").glob("*.py"):
            src = f.read_text(encoding="utf-8")
            self.assertNotRegex(src, r"os\.environ\b.*print|print\(.*os\.environ", f.name)


if __name__ == "__main__":
    unittest.main()
