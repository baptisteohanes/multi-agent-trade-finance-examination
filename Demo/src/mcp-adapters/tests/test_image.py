"""Supply chain and image rules (test T10) checked statically on the Dockerfile and the lock file."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_base_image_is_pinned_by_digest():
    froms = re.findall(r"^FROM\s+(\S+)", DOCKERFILE, re.M)
    assert froms and all(re.search(r"@sha256:[0-9a-f]{64}$", f) for f in froms), froms


def test_dependencies_come_from_the_hash_locked_file_only():
    assert "pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock" in DOCKERFILE
    assert not re.search(r"pip install(?!.*--require-hashes)", DOCKERFILE)
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    pins = re.findall(r"^[A-Za-z0-9_.\-]+(?:\[[^\]]+\])?==", lock, re.M)
    assert pins and lock.count("--hash=sha256:") >= len(pins)


def test_listens_on_port_8000_runs_unprivileged_and_copies_the_shared_library_from_the_context():
    assert "EXPOSE 8000" in DOCKERFILE and '"--port", "8000"' in DOCKERFILE
    assert re.search(r"^USER\s+10001", DOCKERFILE, re.M)
    assert "COPY common/tfdemo_common /app/tfdemo_common" in DOCKERFILE
    assert not re.search(r"(ARG|ENV)\s+\S*(PASSWORD|SECRET|KEY|TOKEN)", DOCKERFILE, re.I)


SERVICES = ("docs-service", "sim-trade-finance", "sim-payment-hub", "sim-core-banking", "sim-screening", "workbench", "approval-service", "mcp-adapters")


def test_every_service_image_keeps_idle_connections_open_longer_than_the_proxy_idle_time():
    """CS22 rerun diagnosis (SH-6): uvicorn closed an idle keep-alive connection after its default 5 s just as the EasyAuth sidecar reused it ("Connection reset by peer"). 75 s is above the
    usual 60 s proxy idle time, so the sidecar and the ingress always close first."""
    for name in SERVICES:
        text = (ROOT.parent / name / "Dockerfile").read_text(encoding="utf-8")
        cmd = re.search(r"^CMD\s+(\[.*\])\s*$", text, re.M)
        assert cmd, name
        args = json.loads(cmd.group(1))
        assert args[args.index("--timeout-keep-alive") + 1] == "75", name
        assert "--factory" in args and args[args.index("--port") + 1] == "8000", name


def test_every_copied_source_path_exists_in_the_build_context():
    context = ROOT.parent                                        # Demo/src is the build context
    for src in re.findall(r"^COPY\s+(\S+)\s+\S+", DOCKERFILE, re.M):
        assert (context / src).exists(), src


def test_the_image_carries_the_generated_tool_contract():
    assert "COPY agents/build/out/tool-catalogue.json /app/contract/tool-catalogue.json" in DOCKERFILE and "COPY agents/build/out/openapi /app/contract/openapi" in DOCKERFILE
