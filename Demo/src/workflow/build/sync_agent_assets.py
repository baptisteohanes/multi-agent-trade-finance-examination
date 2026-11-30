"""Copies the six generated agent output schemas and the per-agent runtime settings out of the build output into ``runtime/schemas``.

    python build/sync_agent_assets.py            # (re)write runtime/schemas
    python build/sync_agent_assets.py --check    # exit 1 when runtime/schemas differs from Demo/src/agents/build/out

The schemas are byte copies (the test asserts hash equality with ``src/agents``). ``registry.json`` is derived from ``manifest.json`` and carries what the runtime needs
per agent: the Foundry agent name, the short name of its kill switch, the model settings that are baked into the agent definition (reasoning effort, output-token cap:
review condition) and the SHA-256 of its compiled instructions and output schema. Nothing here is hand-edited. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parent
OUT = WORKFLOW.parent / "agents" / "build" / "out"
TARGET = WORKFLOW / "runtime" / "schemas"


def build() -> dict[str, bytes]:
    manifest = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))
    files: dict[str, bytes] = {}
    registry = {"pack_version": manifest["pack_version"], "demo_profile": manifest["demo_profile"], "agents": {}}
    for agent in manifest["agents"]:
        name = agent["name"]
        files[f"{name}.output.schema.json"] = (OUT / "agents" / name / "output.schema.json").read_bytes()
        registry["agents"][name] = {
            "short": agent["short"], "registry_id": agent["registry_id"], "deployment": agent["deployment"], "model": agent["model"], "model_version": agent["model_version"],
            "deployment_sku": agent["deployment_sku"], "reasoning_effort": agent["reasoning_effort"], "max_output_tokens": agent["max_output_tokens"],
            "instructions_sha256": agent["instructions_sha256"], "output_schema_sha256": agent["output_schema_sha256"], "mcp_servers": agent["mcp_servers"], "tools": agent["tools"],
            "guardrail": agent["guardrail"],
        }
    files["registry.json"] = (json.dumps(registry, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    wanted = build()
    if args.check:
        stale = [n for n, data in wanted.items() if not (TARGET / n).exists() or (TARGET / n).read_bytes().replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n")]
        extra = sorted(p.name for p in TARGET.glob("*") if p.name not in wanted and p.is_file())
        if stale or extra:
            print(f"runtime/schemas is stale: {stale} extra: {extra}", file=sys.stderr)
            return 1
        print("runtime/schemas is current")
        return 0
    TARGET.mkdir(parents=True, exist_ok=True)
    for n, data in wanted.items():
        (TARGET / n).write_bytes(data)
    print(f"wrote {len(wanted)} files to {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
