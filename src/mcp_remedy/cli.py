"""Command-line interface for mcp-remedy."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

from .arguments import build_parser
from .commands.audit import _cmd_audit
from .commands.auth import _cmd_auth
from .commands.call import call_tool, inspect_prompt, inspect_resource
from .commands.common import _error, _safe_print
from .commands.inspect import _cmd_check, _cmd_clients, _cmd_scan, _cmd_snapshot
from .commands.repair import _cmd_fix, _cmd_restore
from .commands.transfer import (
    _cmd_edit,
    _cmd_export,
    _cmd_lifecycle,
    _cmd_sync,
    _cmd_templates,
)
from .discovery import (
    discover_configs,
    load_custom_config,
    resolve_endpoint,
)
from .matrix import format_matrix, server_matrix
from .models import ClientConfig
from .policy import DEFAULT, load_policy
from .rules import list_rules
from .ui import (
    Theme,
    format_rules,
)


def _resolve_targets(args: argparse.Namespace) -> list[ClientConfig]:
    workspace_only = getattr(args, "workspace_only", None)
    if workspace_only == "" or args.workspace == "":
        raise ValueError("Expected a non-empty workspace directory.")
    if workspace_only is True:
        workspace_only = args.workspace or "."
    elif workspace_only and args.workspace:
        raise ValueError("Use either --workspace or --workspace-only.")
    if getattr(args, "file", None):
        if args.client or args.workspace or workspace_only:
            raise ValueError("--file cannot be combined with client or workspace selection.")
        return [load_custom_config(Path(args.file))]
    clients = [args.client] if getattr(args, "client", None) else None
    directory = workspace_only or args.workspace
    workspace = Path(directory).expanduser() if directory else None
    if workspace is not None and not workspace.is_dir():
        raise ValueError(f"Workspace directory not found: {workspace}")
    include_missing = args.command == "restore" or bool(getattr(args, "all", False))
    return discover_configs(
        clients=clients,
        workspace=workspace,
        include_missing=include_missing,
        workspace_only=bool(workspace_only),
        extra=args.policy.clients,
        overrides=args.policy.profile_overrides,
    )


def _targets(args: argparse.Namespace) -> list[ClientConfig]:
    configs = _resolve_targets(args)
    if not configs and args.client and args.command != "scan":
        raise ValueError(f"No configuration found for {args.client}.")
    if args.file and not configs[0].exists:
        raise ValueError(f"File not found: {args.file}")
    server = getattr(args, "server", None)
    if (
        server is not None
        and not any(server in cfg.servers for cfg in configs)
        and not any(cfg.parse_error for cfg in configs)
    ):
        raise ValueError(f"No matching server: {server}")
    if server is not None:
        configs = [
            replace(cfg, servers={k: v for k, v in cfg.servers.items() if k == server})
            for cfg in configs
            if cfg.parse_error or server in cfg.servers
        ]
    return configs


def main(argv: list[str] | None = None) -> int:
    # Read only an explicitly selected policy, before constructing dynamic client choices.
    options = list(sys.argv[1:] if argv is None else argv)
    first = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    first.add_argument("--config", action="append")
    paths = first.parse_known_args(options)[0].config or []
    try:
        if len(paths) > 1:
            raise ValueError("Pass --config only once.")
        policy = load_policy(Path(paths[0])) if paths else DEFAULT
    except (ValueError, OSError, RuntimeError) as exc:
        if "--json" in options:
            return _error(argparse.Namespace(json=True), str(exc))
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    ids = [c.client_id for c in policy.clients]
    parser = build_parser(ids)
    args = parser.parse_args(options)
    if hasattr(args, "config") and not paths:
        parser.error("Spell --config in full.")
    args.policy = policy
    endpoint = (
        partial(
            resolve_endpoint,
            extra=policy.clients,
            overrides=policy.profile_overrides,
        )
        if ids or policy.profile_overrides
        else resolve_endpoint
    )
    if args.command == "serve":
        from .mcp_server import serve

        return serve(policy, allow_writes=args.allow_writes)
    theme = Theme(use_color=False if args.no_color else None)

    try:
        if not 1 <= getattr(args, "jobs", 1) <= 32:
            return _error(args, "--jobs must be between 1 and 32.")
        if hasattr(args, "timeout") and not (
            math.isfinite(args.timeout) and 0 < args.timeout <= 86400
        ):
            return _error(args, "--timeout must be positive and at most 86400 seconds.")
        if getattr(args, "budget", 1) < 1 or getattr(args, "heavy_threshold", 1) < 1:
            return _error(args, "Budget and heavy threshold must be positive.")
        if args.command == "contract":
            _safe_print(
                (Path(__file__).with_name("contracts") / (args.name + ".json"))
                .read_text(encoding="utf8")
                .rstrip()
            )
            return 0
        if args.command in ("ui", "dashboard"):
            from .dashboard import run_dashboard

            return run_dashboard(args, lambda: _targets(args))
        if args.command == "completion":
            from .completion import generate_completion

            _safe_print(
                generate_completion(
                    parser,
                    args.shell,
                    extra_clients=ids,
                    extra_rules=[r.code for r in policy.rules],
                )
            )
            return 0
        if args.command == "rules":
            _safe_print(
                json.dumps(list_rules(args.code, policy.rules), indent=2)
                if args.json
                else format_rules(args.code, theme, policy.rules)
            )
            return 0
        if args.command == "clients":
            return _cmd_clients(args)
        if args.command == "snapshot-schema":
            return _cmd_snapshot(args, _targets(args))
        if args.command == "matrix":
            matrix = server_matrix(_resolve_targets(args))
            _safe_print(json.dumps(matrix, indent=2) if args.json else format_matrix(matrix))
            return 0
        if args.command == "scan":
            return _cmd_scan(args, theme, _targets(args))
        if args.command in ("check", "doctor"):
            return _cmd_check(args, theme, _targets(args))
        if args.command == "audit":
            return _cmd_audit(args, theme, [] if args.schema_file else _targets(args))
        if args.command == "fix":
            return _cmd_fix(args, theme, _targets(args))
        if args.command == "templates":
            return _cmd_templates(args)
        if args.command in ("enable", "disable", "remove"):
            return _cmd_lifecycle(args, endpoint(args.target))
        if args.command == "edit":
            return _cmd_edit(args, endpoint(args.target))
        if args.command == "call":
            return call_tool(args, endpoint(args.client))
        if args.command == "resource":
            return inspect_resource(args, endpoint(args.client))
        if args.command == "prompt":
            return inspect_prompt(args, endpoint(args.client))
        if args.command == "auth":
            if bool(args.url) == bool(args.client or args.server) or (
                bool(args.client) != bool(args.server)
            ):
                return _error(args, "Specify either --url URL or both --client and --server.")
            return _cmd_auth(args, endpoint)
        if args.command == "export":
            return _cmd_export(args, endpoint)
        if args.command in ("sync", "diff", "add", "import", "self-install"):
            return _cmd_sync(args, theme, endpoint)
        if args.command == "restore":
            return _cmd_restore(args, theme, _resolve_targets(args))
    except (ValueError, OSError, RuntimeError) as exc:
        return _error(args, str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
