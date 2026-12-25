"""Command-line interface for mcp-remedy."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .diagnostics import diagnose_config
from .discovery import (
    CLIENT_REGISTRY,
    discover_configs,
    get_primary_config_path,
    load_custom_config,
)
from .fixer import apply_fixes
from .handshake import probe_server
from .models import ClientConfig, DiagnosticIssue, FixAction, HandshakeResult
from .parsers import load_client_config
from .sync import execute_sync
from .ui import Theme, format_check, format_fixes, format_scan, format_sync


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def _resolve_targets(args: argparse.Namespace) -> list[ClientConfig]:
    if getattr(args, "file", None):
        return [load_custom_config(Path(args.file))]
    clients = [args.client] if getattr(args, "client", None) else None
    workspace = Path(args.workspace) if getattr(args, "workspace", None) else None
    include_missing = bool(getattr(args, "all", False))
    return discover_configs(
        clients=clients, workspace=workspace, include_missing=include_missing
    )


def _cmd_scan(args: argparse.Namespace, theme: Theme) -> int:
    configs = _resolve_targets(args)
    if args.json:
        _safe_print(
            json.dumps(
                {"configs": [c.to_dict() for c in configs]},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    _safe_print(format_scan(configs, theme))
    return 0


def _cmd_check(args: argparse.Namespace, theme: Theme) -> int:
    configs = _resolve_targets(args)
    if args.file and not configs[0].exists:
        _safe_print(f"Error: file not found: {args.file}")
        return 2

    issues: list[DiagnosticIssue] = []
    probes: list[HandshakeResult] = []

    for cfg in configs:
        issues.extend(diagnose_config(cfg))
        if args.probe and not cfg.parse_error:
            for spec in cfg.servers.values():
                if spec.disabled:
                    continue
                if args.server and spec.name != args.server:
                    continue
                probes.append(
                    probe_server(cfg.client_id, spec, timeout=args.timeout)
                )

    if args.server:
        issues = [
            i for i in issues if i.server_name is None or i.server_name == args.server
        ]

    err_count = sum(1 for i in issues if i.severity == "error") + sum(
        1 for p in probes if not p.ok
    )
    warn_count = sum(1 for i in issues if i.severity == "warning")

    if args.json:
        payload: dict[str, Any] = {
            "configs": [c.to_dict() for c in configs],
            "issues": [i.to_dict() for i in issues],
            "probes": [p.to_dict() for p in probes],
            "summary": {
                "errors": err_count,
                "warnings": warn_count,
            },
        }
        _safe_print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _safe_print(format_check(configs, issues, probes, theme))

    if err_count > 0:
        return 1
    if args.strict and warn_count > 0:
        return 1
    return 0


def _cmd_fix(args: argparse.Namespace, theme: Theme) -> int:
    configs = _resolve_targets(args)
    if args.file and not configs[0].exists:
        _safe_print(f"Error: file not found: {args.file}")
        return 2

    all_actions: list[FixAction] = []
    backups: list[Path] = []
    for cfg in configs:
        if not cfg.exists or cfg.parse_error:
            continue
        actions, bp = apply_fixes(
            cfg, dry_run=args.dry_run, backup=not args.no_backup
        )
        all_actions.extend(actions)
        if bp:
            backups.append(bp)

    if args.json:
        _safe_print(
            json.dumps(
                {
                    "dry_run": args.dry_run,
                    "actions": [a.to_dict() for a in all_actions],
                    "backups": [str(b) for b in backups],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        _safe_print(
            format_fixes(all_actions, backups, dry_run=args.dry_run, theme=theme)
        )
    return 0


def _resolve_sync_endpoint(value: str) -> ClientConfig:
    if value in CLIENT_REGISTRY:
        path, fmt, name = get_primary_config_path(value)
        cfg = ClientConfig(
            client_id=value,
            client_name=name,
            path=path,
            config_format=fmt,
            scope="global",
            exists=path.is_file(),
        )
        if cfg.exists:
            load_client_config(cfg)
        return cfg
    return load_custom_config(Path(value), client_id="custom")


def _cmd_sync(args: argparse.Namespace, theme: Theme) -> int:
    source = _resolve_sync_endpoint(args.source)
    if not source.exists:
        _safe_print(f"Error: source configuration not found: {source.path}")
        return 2
    if source.parse_error:
        _safe_print(f"Error: {source.parse_error}")
        return 1

    target = _resolve_sync_endpoint(args.target)
    if target.exists and target.parse_error:
        _safe_print(f"Error: target configuration has parse error: {target.parse_error}")
        return 1

    only = (
        {s.strip() for s in args.only.split(",") if s.strip()}
        if args.only
        else None
    )
    exclude = (
        {s.strip() for s in args.exclude.split(",") if s.strip()}
        if args.exclude
        else None
    )

    actions, backup_path = execute_sync(
        source,
        target,
        only=only,
        exclude=exclude,
        overwrite=args.overwrite,
        include_disabled=args.include_disabled,
        dry_run=args.dry_run,
        backup=not args.no_backup,
    )

    if args.json:
        _safe_print(
            json.dumps(
                {
                    "dry_run": args.dry_run,
                    "source": str(source.path),
                    "target": str(target.path),
                    "actions": [a.to_dict() for a in actions],
                    "backup": str(backup_path) if backup_path else None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        _safe_print(
            format_sync(
                f"{source.client_name} ({source.path})",
                f"{target.client_name} ({target.path})",
                actions,
                backup_path,
                dry_run=args.dry_run,
                theme=theme,
            )
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    client_choices = sorted(CLIENT_REGISTRY.keys())
    parser = argparse.ArgumentParser(
        prog="mcp-remedy",
        description=(
            "Diagnose, live-probe, auto-fix, and sync MCP server configs "
            "across AI coding clients."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"mcp-remedy {__version__}"
    )
    parser.add_argument(
        "--no-color", action="store_true", help="Disable ANSI color output."
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # scan
    p_scan = sub.add_parser("scan", help="Discover MCP config files on this machine.")
    p_scan.add_argument("--client", choices=client_choices, help="Limit to one client.")
    p_scan.add_argument("--workspace", help="Also scan workspace-level MCP configs.")
    p_scan.add_argument("--file", help="Inspect a specific config file.")
    p_scan.add_argument(
        "--all", action="store_true", help="Show missing default locations as well."
    )
    p_scan.add_argument("--json", action="store_true", help="Output JSON.")

    # check (also aliased as doctor)
    for cmd_name, help_text in (
        ("check", "Run static diagnostics and optional live MCP handshake probes."),
        ("doctor", "Alias for `check`."),
    ):
        p_check = sub.add_parser(cmd_name, help=help_text)
        p_check.add_argument(
            "--client", choices=client_choices, help="Check a specific AI client."
        )
        p_check.add_argument(
            "--workspace", help="Also check workspace-level MCP configs."
        )
        p_check.add_argument("--file", help="Check a specific config file.")
        p_check.add_argument("--server", help="Filter to a single server name.")
        p_check.add_argument(
            "--probe",
            action="store_true",
            help="Perform live MCP initialize + tools/list handshake.",
        )
        p_check.add_argument(
            "--timeout",
            type=float,
            default=8.0,
            help="Timeout in seconds for each live probe (default: 8.0).",
        )
        p_check.add_argument(
            "--strict",
            action="store_true",
            help="Exit with code 1 when warnings are present.",
        )
        p_check.add_argument("--json", action="store_true", help="Output JSON.")

    # fix
    p_fix = sub.add_parser("fix", help="Auto-fix safe MCP config issues with backup.")
    p_fix.add_argument("--client", choices=client_choices, help="Target one client.")
    p_fix.add_argument("--workspace", help="Also fix workspace-level MCP configs.")
    p_fix.add_argument("--file", help="Fix a specific config file.")
    p_fix.add_argument(
        "--dry-run", action="store_true", help="Preview fixes without writing files."
    )
    p_fix.add_argument(
        "--no-backup", action="store_true", help="Do not create .bak backup files."
    )
    p_fix.add_argument("--json", action="store_true", help="Output JSON.")

    # sync
    p_sync = sub.add_parser(
        "sync",
        help="Sync MCP servers between clients (with JSON/VS Code/Codex TOML translation).",
    )
    p_sync.add_argument(
        "--from",
        dest="source",
        required=True,
        help=f"Source client ID ({', '.join(client_choices)}) or config file path.",
    )
    p_sync.add_argument(
        "--to",
        dest="target",
        required=True,
        help=f"Target client ID ({', '.join(client_choices)}) or config file path.",
    )
    p_sync.add_argument(
        "--only", help="Comma-separated list of server names to sync."
    )
    p_sync.add_argument(
        "--exclude", help="Comma-separated list of server names to skip."
    )
    p_sync.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing servers in target.",
    )
    p_sync.add_argument(
        "--include-disabled",
        action="store_true",
        help="Also sync servers marked disabled in source.",
    )
    p_sync.add_argument(
        "--dry-run", action="store_true", help="Preview sync without writing files."
    )
    p_sync.add_argument(
        "--no-backup", action="store_true", help="Do not create a target backup file."
    )
    p_sync.add_argument("--json", action="store_true", help="Output JSON.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    theme = Theme(use_color=False if args.no_color else None)

    try:
        if args.command == "scan":
            return _cmd_scan(args, theme)
        if args.command in ("check", "doctor"):
            return _cmd_check(args, theme)
        if args.command == "fix":
            return _cmd_fix(args, theme)
        if args.command == "sync":
            return _cmd_sync(args, theme)
    except ValueError as exc:
        _safe_print(f"Error: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
