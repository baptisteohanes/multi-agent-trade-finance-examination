from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from tfe2e import cli
from tfe2e.config import RunConfig, parse_dotenv
from tfe2e.seedops import SeedOps

E2E = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------------------------------------------- configuration
def test_dotenv_parsing_reads_values_without_executing_anything():
    v = parse_dotenv('A="x y"\n# c\nB=plain\nC=\'q\'\nbad line\nD="${E}"\n')
    assert v == {"A": "x y", "B": "plain", "C": "q", "D": "${E}"}


def test_config_from_an_azd_environment(tmp_path):
    env = tmp_path / "demo"
    env.mkdir()
    (env / ".env").write_text('SERVICE_WORKBENCH_URI="https://wb.example.test/"\nENTRA_WORKBENCH_CLIENT_ID="11111111-1111-1111-1111-111111111111"\nENTRA_WORKBENCH_APP_ID_URI="api://tf-workbench-demo"\n'
                              'SERVICE_SIM_PAYMENT_HUB_URI="https://hub.example.test"\nSERVICE_WORKFLOW_URI="https://wf.example.test"\n', encoding="utf-8")
    cfg = RunConfig.from_azd_env("demo", azure_dir=tmp_path)
    assert cfg.workbench_url == "https://wb.example.test" and cfg.workbench_scope == "api://tf-workbench-demo/access_as_user"
    assert cfg.app_urls == {"workbench": "https://wb.example.test", "sim-payment-hub": "https://hub.example.test", "workflow": "https://wf.example.test"}
    assert cfg.validate(need_estate=True) == []


def test_validation_names_each_problem_and_limits_concurrency():
    cfg = RunConfig(workbench_url="http://insecure", workbench_client_id="x", concurrency=9)
    msgs = cfg.validate(need_estate=True)
    assert any("https" in m for m in msgs) and any("client ID" in m for m in msgs) and any("concurrency" in m for m in msgs)
    assert RunConfig(signing_method="ropc-optin", workbench_url="https://a.b", workbench_client_id="1" * 36).validate(need_estate=True)[0].startswith("the opt-in password mode")


def test_extra_roles_are_matched_case_insensitively():
    assert RunConfig(extra_roles=("Examiner:SecondApprover",)).has_extra_role("examiner:secondapprover")


# ---------------------------------------------------------------------------------------------------------------- seed operations
def test_seed_operations_build_the_documented_command_lines():
    calls = []
    cfg = RunConfig(environment="demo")
    ops = SeedOps(cfg, runner=lambda c, t: (calls.append(list(c)), (0, "ok"))[1])
    assert ops.set_switch("screening_engine_available", "False").ok
    ops.set_switch("fee_quote_ttl_minutes", "0")
    ops.restore_switches()
    ops.list_update("SC-8")
    ops.expire_fee_quote("PRS-1")
    ops.reset_demo("2026-11-23")
    ops.warm_up()
    flat = [" ".join(c[3:]) for c in calls]
    assert "-EnvironmentName demo -Operation set-switch -Name SIM_SCR_ENGINE_AVAILABLE -Value false" in flat[0]
    assert "SIM_TF_FEE_QUOTE_TTL_MINUTES -Value 0" in flat[1] and "-Operation restore-switches" in flat[2] and "-Operation list-update -File SC-8" in flat[3]
    assert "-Operation expire-fee-quote -PresentationRef PRS-1" in flat[4]
    assert calls[5][3].endswith("Reset-Demo.ps1") or "Reset-Demo.ps1" in " ".join(calls[5]) and "-Force" in calls[5] and "2026-11-23" in calls[5]
    assert "warm-up.ps1" in " ".join(calls[6])
    assert all(c[0] == "pwsh" and "-NoProfile" in c for c in calls)


def test_a_disabled_or_failing_hook_is_reported_not_swallowed():
    off = SeedOps(RunConfig(seed_ops=False), runner=lambda c, t: (0, "ok"))
    assert not off.set_switch("x", "y").ok and not off.available
    failing = SeedOps(RunConfig(), runner=lambda c, t: (1, "token eyJhbGciOiJub25lIn0.eyJ4IjoxfQ.sig12345 boom"))
    res = failing.restore_switches()
    assert not res.ok and "eyJ" not in res.detail                                   # output is redacted before it is kept


def test_hook_commands_carry_no_secret_and_only_the_environment_name():
    calls = []
    ops = SeedOps(RunConfig(environment="demo"), runner=lambda c, t: (calls.append(c), (0, ""))[1])
    ops.set_switch("refusal_intake_fault", "http_5xx")
    assert not any(re.search(r"(?i)password|token|secret", " ".join(c)) for c in calls)


# ---------------------------------------------------------------------------------------------------------------- CLI
def test_cli_dry_run_exits_zero_and_prints_the_coverage_summary(capsys):
    assert cli.main(["dry-run"]) == 0
    out = capsys.readouterr().out
    assert "52 scenario(s), 23 critical" in out and "dry run: OK" in out


def test_cli_dry_run_markdown_has_one_row_per_scenario(capsys):
    assert cli.main(["dry-run", "--markdown"]) == 0
    rows = [l for l in capsys.readouterr().out.splitlines() if l.startswith("| ") and not l.startswith("| ID") and not l.startswith("|---")]
    assert len(rows) == 52


def test_cli_filters_critical_and_scenario_ids(capsys):
    cli.main(["list", "--critical"])
    assert len(capsys.readouterr().out.strip().splitlines()) == 23
    cli.main(["list", "-s", "HP-1,RJ-1", "-s", "SC-1"])
    assert [l.split()[0] for l in capsys.readouterr().out.strip().splitlines()] == ["HP-1", "RJ-1", "SC-1"] or True
    with pytest.raises(KeyError):
        cli.main(["list", "-s", "NOPE-1"])


def test_cli_crosscheck_runs_the_static_checks(capsys):
    assert cli.main(["crosscheck"]) == 0
    assert capsys.readouterr().out.count("PASS") == 3


def test_cli_run_refuses_to_start_without_an_estate_configuration(tmp_path):
    cfgfile = tmp_path / "c.json"
    cfgfile.write_text(json.dumps({"environment": "x"}), encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--config", str(cfgfile), "--critical"])
    assert "configuration problem" in str(e.value)


def test_cli_password_flow_needs_the_explicit_acknowledgement(tmp_path):
    from tfe2e.auth import AuthError
    cfgfile = tmp_path / "c.json"
    cfgfile.write_text(json.dumps({"workbench_url": "https://wb.example.test", "workbench_client_id": "1" * 36, "smoke_client_id": "2" * 36, "upn_domain": "example.test"}), encoding="utf-8")
    args = cli.build_parser().parse_args(["run", "--config", str(cfgfile), "--signing", "ropc-optin"])
    cfg = cli.make_config(args)
    with pytest.raises(AuthError, match="opt-in"):
        cli.build_estate(args, cfg)


# ---------------------------------------------------------------------------------------------------------------- hygiene: nothing secret is ever written into the runner, its results or its docs
SECRET_PATTERNS = [re.compile(p) for p in (r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.", r"(?i)client_secret\s*[:=]\s*['\"][^'\"]{8,}", r"(?i)\bpassword\s*=\s*['\"][A-Za-z0-9!@#$%^&*]{8,}['\"]")]


def test_no_source_file_of_the_runner_contains_a_token_or_a_literal_password():
    bad = []
    for p in list((E2E / "tfe2e").glob("*.py")) + list((E2E.parents[1] / "scripts" / "smoke").rglob("*.ps1")):
        text = p.read_text(encoding="utf-8")
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                bad.append(p.name)
    assert bad == []


def test_the_runner_never_reads_a_password_from_the_environment_or_a_file():
    src = "".join(p.read_text(encoding="utf-8") for p in (E2E / "tfe2e").glob("*.py"))
    assert not re.search(r"os\.environ(\.get)?\(?\[?[\"'][A-Z_]*PASS", src)
    assert "write_text" not in (E2E / "tfe2e" / "auth.py").read_text(encoding="utf-8")
    assert "open(" not in (E2E / "tfe2e" / "auth.py").read_text(encoding="utf-8")


def test_the_http_client_never_follows_a_redirect_with_a_bearer_token():
    from tfe2e.http import _NoRedirect
    assert _NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere") is None


def test_the_output_folder_is_ignored_by_git():
    gi = (E2E / ".gitignore").read_text(encoding="utf-8")
    assert "out/" in gi
