"""Review with check. Regenerate intentionally using write after compatibility review."""

import argparse
import json
from pathlib import Path

from mcp_remedy.arguments import build_parser
from mcp_remedy.mcp_server import TOOLS

ROOT = Path(__file__).resolve().parents[1] / "src" / "mcp_remedy" / "contracts"


def options(parser):
    return [
        {
            "name": a.dest,
            "flags": a.option_strings,
            "required": a.required,
            "choices": list(a.choices) if a.choices is not None else None,
            "nargs": a.nargs,
            "default": a.default if a.default != argparse.SUPPRESS else None,
            "type": a.type.__name__ if a.type else ("boolean" if a.nargs == 0 else "str"),
            "repeatable": isinstance(a, argparse._AppendAction),
        }
        for a in parser._actions
        if not isinstance(a, argparse._SubParsersAction) and a.dest != "help"
    ]


def snapshots():
    parser = build_parser()
    commands = next(
        a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    return {
        "cli": {
            "version": 1,
            "global": options(parser),
            "commands": {k: options(p) for k, p in commands.items()},
        },
        "tools": {
            "version": 1,
            "tools": list(TOOLS.values()),
            "results": {
                "scan_configs": "scan",
                "list_rules": "rules",
                "check_configs": "mcpCheck",
                "explain_configs": "explain",
                "audit_tokens": "mcpAudit",
                "diff_configs": "diff",
                "list_backups": "backups",
                "server_matrix": "matrix",
                "inspect_client_capabilities": "clients",
                "plan_edit": "planEdit",
                "plan_fix": "fix",
                "plan_sync": "sync",
                "snapshot_schema": "snapshot-schema",
            },
        },
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["check", "write"], default="check", nargs="?")
    for key, data in snapshots().items():
        path = ROOT / f"{key}.json"
        if p.parse_args().mode == "write":
            path.write_text(
                json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf8", newline="\n"
            )
        elif data != json.loads(path.read_bytes()):
            raise SystemExit(f"{key} contract drift detected")
