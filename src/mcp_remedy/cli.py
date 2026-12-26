"""Command-line interface for mcp-remedy."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .backup import list_backups, restore_backup
from .diagnostics import diagnose_config, diagnose_drift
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
from .report import write_report
from .sync import execute_sync
from .tokens import audit_probes
from .ui import (
    Theme,
    format_audit,
    format_backups,
    format_check,
    format_fixes,
    format_scan,
    format_sync,
)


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

    if len(configs) > 1:
        issues.extend(diagnose_drift(configs))

    if args.server:
        issues = [
            i for i in issues if i.server_name is None or i.server_name == args.server
        ]

    audit_report = audit_probes(probes) if probes else None
    report_written: Path | None = None
    if getattr(args, "report", None):
        report_written = write_report(
            Path(args.report), configs, issues, probes, audit=audit_report
        )

    err_count = sum(1 for i in issues if i.severity == "error") + sum(
        1 for p in probes if not p.ok
    )
    warn_count = sum(1 for i in issues if i.severity == "warning")

    if args.json:
        payload: dict[str, Any] = {
            "configs": [c.to_dict() for c in configs],
            "issues": [i.to_dict() for i in issues],
            "probes": [p.to_dict() for p in probes],
            "audit": audit_report.to_dict() if audit_report else None,
            "report_path": str(report_written) if report_written else None,
            "summary": {
                "errors": err_count,
                "warnings": warn_count,
            },
        }
        _safe_print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        _safe_print(format_check(configs, issues, probes, theme))
        if report_written:
            _safe_print(f"\nRedacted report written to: {report_written}")

    if err_count > 0:
        return 1
    if args.strict and warn_count > 0:
        return 1
    return 0


def _cmd_audit(args: argparse.Namespace, theme: Theme) -> int:
    configs = _resolve_targets(args)
    if args.file and not configs[0].exists:
        _safe_print(f"Error: file not found: {args.file}")
        return 2

    probes: list[HandshakeResult] = []
    for cfg in configs:
        if cfg.parse_error:
            continue
        for spec in cfg.servers.values():
            if spec.disabled:
                continue
            if args.server and spec.name != args.server:
                continue
            probes.append(probe_server(cfg.client_id, spec, timeout=args.timeout))

    report = audit_probes(
        probes,
        budget=args.budget,
        heavy_tool_threshold=args.heavy_threshold,
    )

    if args.json:
        _safe_print(
            json.dumps(
                {
                    "audit": report.to_dict(),
                    "failed_probes": [p.to_dict() for p in probes if not p.ok],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        _safe_print(format_audit(report, theme))
        failed = [p for p in probes if not p.ok]
        if failed:
            _safe_print("")
            for fp in failed:
                _safe_print(
                    f"  {theme.red('[FAIL]')} {fp.client_id}/{fp.server_name}: {fp.error}"
                )

    if args.strict and (
        report.total_tokens > report.budget or bool(report.duplicate_tools)
    ):
        return 1
    return 0


def _cmd_restore(args: argparse.Namespace, theme: Theme) -> int:
    configs = _resolve_targets(args)
    if args.file and not configs[0].exists and not list_backups(configs):
        _safe_print(f"Error: file not found and no backups beside: {args.file}")
        return 2

    entries = list_backups(configs)
    if args.list or (not args.backup and not args.client and not args.file):
        if args.json:
            _safe_print(
                json.dumps(
                    {"backups": [e.to_dict() for e in entries]},
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            _safe_print(format_backups(entries, theme))
        return 0

    selected = None
    if args.backup:
        bp = Path(args.backup).expanduser()
        for entry in entries:
            if entry.backup_path.resolve() == bp.resolve():
                selected = entry
                break
        if selected is None:
            if not bp.is_file():
                _safe_print(f"Error: backup file not found: {bp}")
                return 2
            if not configs:
                _safe_print("Error: specify --client or --file as restore target.")
                return 2
            from .models import BackupEntry

            selected = BackupEntry(
                backup_path=bp,
                original_path=configs[0].path,
                client_id=configs[0].client_id,
                modified_at="",
                size_bytes=bp.stat().st_size,
            )
    else:
        if not entries:
            _safe_print("No backups found for the specified target.")
            return 2
        idx = args.index - 1
        if idx < 0 or idx >= len(entries):
            _safe_print(
                f"Error: backup index {args.index} out of range (1..{len(entries)})."
            )
            return 2
        selected = entries[idx]

    pre_snapshot = restore_backup(
        selected,
        dry_run=args.dry_run,
        snapshot_current=not args.no_snapshot,
    )

    if args.json:
        _safe_print(
            json.dumps(
                {
                    "dry_run": args.dry_run,
                    "restored_from": str(selected.backup_path),
                    "target": str(selected.original_path),
                    "pre_restore_snapshot": str(pre_snapshot) if pre_snapshot else None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        verb = "Would restore" if args.dry_run else "Restored"
        _safe_print(f"{verb}: {selected.original_path}")
        _safe_print(f"  from: {selected.backup_path}")
        if pre_snapshot:
            _safe_print(f"  pre-restore snapshot: {pre_snapshot}")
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
        p_check.add_argument(
            "--report",
            help="Export a redacted diagnostic report (.md or .html).",
        )
        p_check.add_argument("--json", action="store_true", help="Output JSON.")

    # audit
    p_audit = sub.add_parser(
        "audit",
        help="Audit MCP tool schema token usage, bloat, and duplicate tool names.",
    )
    p_audit.add_argument(
        "--client", choices=client_choices, help="Audit a specific AI client."
    )
    p_audit.add_argument(
        "--workspace", help="Also audit workspace-level MCP configs."
    )
    p_audit.add_argument("--file", help="Audit a specific config file.")
    p_audit.add_argument("--server", help="Filter to a single server name.")
    p_audit.add_argument(
        "--timeout",
        type=float,
        default=8.0,
        help="Timeout in seconds for each live probe (default: 8.0).",
    )
    p_audit.add_argument(
        "--budget",
        type=int,
        default=12000,
        help="Target context token budget for MCP tools (default: 12000).",
    )
    p_audit.add_argument(
        "--heavy-threshold",
        type=int,
        default=400,
        help="Flag individual tools above this estimated token count (default: 400).",
    )
    p_audit.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 1 if token budget is exceeded or duplicate tools exist.",
    )
    p_audit.add_argument("--json", action="store_true", help="Output JSON.")

    # restore
    p_restore = sub.add_parser(
        "restore",
        help="List or restore timestamped .bak config backups created by fix/sync.",
    )
    p_restore.add_argument(
        "--list", action="store_true", help="List available backups."
    )
    p_restore.add_argument(
        "--client", choices=client_choices, help="Client config to restore."
    )
    p_restore.add_argument(
        "--workspace", help="Include workspace-level configs when listing backups."
    )
    p_restore.add_argument("--file", help="Specific config file to restore.")
    p_restore.add_argument(
        "--index",
        type=int,
        default=1,
        help="1-based backup index from --list (default: 1 = most recent).",
    )
    p_restore.add_argument(
        "--backup", help="Explicit path to a .bak file to restore from."
    )
    p_restore.add_argument(
        "--dry-run", action="store_true", help="Preview restore without writing."
    )
    p_restore.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip creating a pre-restore safety snapshot of the current file.",
    )
    p_restore.add_argument("--json", action="store_true", help="Output JSON.")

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
        if args.command == "audit":
            return _cmd_audit(args, theme)
        if args.command == "fix":
            return _cmd_fix(args, theme)
        if args.command == "sync":
            return _cmd_sync(args, theme)
        if args.command == "restore":
            return _cmd_restore(args, theme)
    except ValueError as exc:
        _safe_print(f"Error: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
