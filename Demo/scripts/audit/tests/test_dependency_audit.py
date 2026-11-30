"""Unit tests of the dependency audit tool (no network, no pip-audit run): CVSS maths, severity choice, threshold logic, file discovery.

Run:  python -B -m unittest discover -s Demo/scripts/audit/tests -p "test_*.py"
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
TOOL = HERE.parents[1] / "dependency_audit.py"
spec = importlib.util.spec_from_file_location("dependency_audit", TOOL)
A = importlib.util.module_from_spec(spec)                       # type: ignore[arg-type]
sys.modules["dependency_audit"] = A
spec.loader.exec_module(A)                                      # type: ignore[union-attr]


class Cvss(unittest.TestCase):
    def test_known_vectors(self):
        self.assertEqual(A.cvss3_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"), 9.8)
        self.assertEqual(A.cvss3_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H"), 10.0)
        self.assertEqual(A.cvss3_score("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N"), 5.5)
        self.assertEqual(A.cvss3_score("CVSS:3.0/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N"), 6.1)
        self.assertEqual(A.cvss3_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N"), 0.0)

    def test_not_a_v3_vector_is_none_and_bands(self):
        self.assertIsNone(A.cvss3_score("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"))
        self.assertIsNone(A.cvss3_score("garbage"))
        self.assertEqual([A.band(s) for s in (9.0, 7.0, 4.0, 0.1, 0)], ["CRITICAL", "HIGH", "MODERATE", "LOW", "NONE"])


class Severity(unittest.TestCase):
    def setUp(self):
        self.records = {}
        A._CACHE.clear()
        A._CACHE.update(self.records)

    def put(self, ident, rec):
        A._CACHE[ident] = rec

    def test_ghsa_text_wins_and_the_highest_of_id_and_aliases_is_taken(self):
        self.put("PYSEC-1", {"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N"}]})
        self.put("GHSA-x", {"database_specific": {"severity": "HIGH"}})
        self.assertEqual(A.severity_of("PYSEC-1", ["GHSA-x"])[0], "HIGH")

    def test_cvss_is_used_when_no_text_severity_exists(self):
        self.put("CVE-1", {"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]})
        self.assertEqual(A.severity_of("CVE-1", [])[0], "CRITICAL")

    def test_nothing_found_is_unknown_never_low(self):
        A._CACHE["X-1"] = None
        A._CACHE["Y-1"] = None
        self.assertEqual(A.severity_of("X-1", ["Y-1"])[0], "UNKNOWN")
        self.assertGreater(A.SEVERITY_ORDER["UNKNOWN"], A.SEVERITY_ORDER["CRITICAL"])


class Verdict(unittest.TestCase):
    def report(self, findings, runtime=True, npm=None):
        return {"python": [{"file": "src/x/requirements.lock", "runtime": runtime, "error": None, "findings": findings}], "npm": npm or {}, "blocking": [], "verdict": ""}

    def test_high_in_a_runtime_set_blocks_and_moderate_does_not(self):
        r = self.report([{"package": "p", "version": "1", "id": "I", "severity": "HIGH", "fix_versions": ["2"]}])
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "FAIL")
        r = self.report([{"package": "p", "version": "1", "id": "I", "severity": "MODERATE", "fix_versions": []}])
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "PASS")

    def test_a_dev_only_set_never_blocks_but_unknown_in_runtime_does(self):
        r = self.report([{"package": "p", "version": "1", "id": "I", "severity": "CRITICAL", "fix_versions": []}], runtime=False)
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "PASS")
        r = self.report([{"package": "p", "version": "1", "id": "I", "severity": "UNKNOWN", "fix_versions": []}])
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "FAIL")

    def test_an_npm_runtime_finding_blocks_and_an_unreadable_audit_blocks(self):
        npm = {"runs": {"omit-dev": {"findings": [{"package": "q", "severity": "CRITICAL", "fix": True}]}}}
        r = self.report([], npm=npm)
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "FAIL")
        r = self.report([], npm={"runs": {"omit-dev": {"error": "429"}}})
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "FAIL")

    def test_a_file_pip_audit_could_not_read_blocks(self):
        r = self.report([])
        r["python"][0]["error"] = "no output"
        A.evaluate(r, A.SEVERITY_ORDER["HIGH"])
        self.assertEqual(r["verdict"], "FAIL")


class Discovery(unittest.TestCase):
    def test_every_hash_locked_file_of_the_demo_is_audited(self):
        demo = HERE.parents[3]
        audited = {p.resolve() for p, _ in A.python_files()}
        skip = re.compile(r"[\\/](\.venv|node_modules|\.build|out)[\\/]")
        locked = {p.resolve() for p in demo.rglob("requirements*") if p.is_file() and not skip.search(str(p)) and "--hash=sha256:" in p.read_text(encoding="utf-8", errors="ignore")}
        self.assertFalse(locked - audited, sorted(str(p) for p in locked - audited))
        self.assertTrue((demo / "scripts" / "audit" / "requirements.lock").resolve() in audited)
        self.assertTrue({p.name for p, runtime in A.python_files() if not runtime} == {"requirements-dev.lock"})

    def test_the_report_renders_without_a_network(self):
        r = {"generated_utc": "t", "pip_audit": "pip-audit 2", "npm_version": "11", "fail_on": "high", "python": [{"file": "f", "runtime": True, "hashed": True, "packages": 1, "findings": [], "error": None, "index": "i"}],
             "npm": {"runs": {"omit-dev": {"counts": {}, "exit": 0, "findings": []}}}, "blocking": [], "verdict": "PASS"}
        self.assertIn("Verdict: **PASS**", A.render(r))
        json.dumps(r)


if __name__ == "__main__":
    unittest.main()
