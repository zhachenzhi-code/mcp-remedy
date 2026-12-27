"""Command-line interface for mcp-remedy."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import __version__, baseline
from .backup import list_backups, restore_backup
from .bundle import export_bundle, load_bundle
from .diagnostics import diagnose_configs
from .discovery import (
    CLIENT_REGISTRY,
    discover_configs,
    load_custom_config,
    resolve_endpoint,
)
from .fixer import apply_fixes
from .handshake import probe_configs
from .matrix import format_matrix, server_matrix
from .models import ClientConfig, FixAction
from .redaction import protected_values, scrub
from .report import validate_report_path, write_report
from .rules import list_rules
from .storage import validate_file_path
from .sync import compare_configs, execute_sync
from .templates import build_self, build_server, list_templates
from .tokens import audit_probes
from .tool_checks import probe_issues
from .ui import (
    Theme,
    format_audit,
    format_backups,
    format_check,
    format_fixes,
    format_rules,
    format_scan,
    format_sync,
)


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(text.encode(enc, errors="backslashreplace").decode(enc))


def _error(args: argparse.Namespace, message: str, status: int = 2) -> int:
    message = scrub(message)
    _safe_print(
        json.dumps({"error": message, "exit_code": status})
        if args.json
        else f"Error: {message}"
    )
    return status


def _json(data: Any, configs: list[ClientConfig] | None = None, **kwargs: Any) -> str:
    return json.dumps(scrub(data, protected_values(configs or [])), **kwargs)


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


def _cmd_scan(args: argparse.Namespace, theme: Theme) -> int:
    configs = _targets(args)
    if args.json:
        _safe_print(
            _json(
                {"configs": [c.to_dict() for c in configs]},
                configs,
                indent=2,
                ensure_ascii=True,
            )
        )
        return 0
    _safe_print(scrub(format_scan(configs, theme), protected_values(configs)))
    return 0


def _cmd_check(args: argparse.Namespace, theme: Theme) -> int:
    configs = _targets(args)
    if args.report:
        validate_report_path(Path(args.report).expanduser(), configs)

    issues = diagnose_configs(configs)
    probes = (
        probe_configs(
            configs, server=args.server, timeout=args.timeout, jobs=args.jobs, deep=args.deep
        )
        if args.probe or args.deep
        else []
    )

    audit_report = audit_probes(probes) if probes else None
    issues.extend(probe_issues(probes))
    report_written: Path | None = None
    if getattr(args, "report", None):
        report_written = write_report(
            Path(args.report).expanduser(), configs, issues, probes, audit=audit_report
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
        _safe_print(_json(payload, configs, indent=2, ensure_ascii=True))
    else:
        _safe_print(
            scrub(format_check(configs, issues, probes, theme), protected_values(configs))
        )
        if report_written:
            _safe_print(f"\nRedacted report written to: {report_written}")

    if err_count > 0:
        return 1
    if args.strict and warn_count > 0:
        return 1
    return 0


def _cmd_audit(args: argparse.Namespace, theme: Theme) -> int:
    configs = _targets(args)

    if args.max_growth is not None and (args.max_growth < 0 or not args.baseline):
        raise ValueError("--max-growth requires --baseline and a non-negative token count.")
    output = Path(args.snapshot).expanduser() if args.snapshot else None
    if output:
        validate_file_path(output)
    if output and (output.suffix.lower() != ".json" or output.exists() or output.is_symlink()):
        raise ValueError(
            "--snapshot requires a new .json file. Existing snapshots are never overwritten."
        )
    previous = (
        baseline.load_snapshot(Path(args.baseline).expanduser()) if args.baseline else None
    )
    parse_errors = [cfg.parse_error for cfg in configs if cfg.parse_error]
    probes = probe_configs(configs, server=args.server, timeout=args.timeout, jobs=args.jobs)

    report = audit_probes(
        probes,
        budget=args.budget,
        heavy_tool_threshold=args.heavy_threshold,
    )

    failed = [probe for probe in probes if not probe.ok]
    complete = not failed and not parse_errors
    comparison = None
    saved = None
    secrets = protected_values(configs)
    if complete and (previous is not None or output is not None):
        if not probes:
            return _error(
                args,
                "No enabled servers matched. Cannot snapshot or compare an empty selection.",
                1,
            )
        snapshot = baseline.capture(probes, secrets)
        if previous is not None:
            comparison = baseline.compare(previous, snapshot)
        if output is not None:
            baseline.save_snapshot(output, snapshot)
            saved = str(output)
    exceeded = (
        comparison is not None
        and args.max_growth is not None
        and comparison["delta"] > args.max_growth
    )

    if args.json:
        _safe_print(
            _json(
                {
                    "audit": report.to_dict(),
                    "complete": complete,
                    "comparison": comparison,
                    "snapshot_path": saved,
                    "growth_exceeded": exceeded,
                    "parse_errors": parse_errors,
                    "failed_probes": [p.to_dict() for p in failed],
                },
                configs,
                indent=2,
                ensure_ascii=True,
            )
        )
    else:
        _safe_print(scrub(format_audit(report, theme), secrets))
        for error in parse_errors:
            _safe_print(scrub(f"  [FAIL] {error}"))
        if comparison is not None:
            _safe_print(scrub(baseline.format_comparison(comparison), secrets))
        if saved:
            _safe_print(f"Token snapshot saved to {saved}")
        if exceeded:
            _safe_print(theme.red(f"Token growth exceeds the allowed {args.max_growth:,}."))
        if not complete:
            _safe_print(
                theme.red(
                    "Incomplete audit. Totals exclude failed servers. No snapshot or comparison was produced."
                )
            )
        if failed:
            _safe_print("")
            for fp in failed:
                _safe_print(
                    scrub(
                        f"  {theme.red('[FAIL]')} {fp.client_id}/{fp.server_name}: {fp.error}",
                        secrets,
                    )
                )

    if not complete or exceeded:
        return 1
    if args.strict and (report.total_tokens > report.budget or bool(report.duplicate_tools)):
        return 1
    return 0


def _cmd_restore(args: argparse.Namespace, theme: Theme) -> int:
    configs = _resolve_targets(args)
    if args.file and not args.backup and not configs[0].exists and not list_backups(configs):
        return _error(args, f"file not found and no backups beside: {args.file}", 2)

    entries = list_backups(configs)
    if args.list or (not args.backup and not args.client and not args.file):
        if args.json:
            _safe_print(
                _json(
                    {"backups": [e.to_dict() for e in entries]},
                    indent=2,
                    ensure_ascii=True,
                )
            )
        else:
            _safe_print(format_backups(entries, theme))
        return 0

    selected = None
    if args.backup:
        bp = Path(args.backup).expanduser()
        validate_file_path(bp)
        for entry in entries:
            if entry.backup_path.resolve() == bp.resolve():
                selected = entry
                break
        if selected is None:
            if not bp.is_file():
                return _error(args, f"backup file not found: {bp}", 2)
            if not (args.client or args.file) or len(configs) != 1:
                return _error(args, "Specify a single --client or --file as restore target.")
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
            return _error(args, "No backups found for the specified target.", 2)
        idx = args.index - 1
        if idx < 0 or idx >= len(entries):
            return _error(args, f"Backup index {args.index} out of range (1..{len(entries)}).")
        selected = entries[idx]

    pre_snapshot = restore_backup(
        selected,
        dry_run=args.dry_run,
        snapshot_current=not args.no_snapshot,
    )

    if args.json:
        _safe_print(
            _json(
                {
                    "dry_run": args.dry_run,
                    "restored_from": str(selected.backup_path),
                    "target": str(selected.original_path),
                    "pre_restore_snapshot": str(pre_snapshot) if pre_snapshot else None,
                },
                configs,
                indent=2,
                ensure_ascii=True,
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
    configs = _targets(args)

    for cfg in configs:
        if cfg.parse_error:
            return _error(args, cfg.parse_error, 1)
    secrets = protected_values(configs)
    all_actions: list[FixAction] = []
    backups: list[Path] = []
    for cfg in configs:
        if not cfg.exists or cfg.parse_error:
            continue
        actions, bp = apply_fixes(cfg, dry_run=args.dry_run, backup=not args.no_backup)
        all_actions.extend(actions)
        if bp:
            backups.append(bp)

    if args.json:
        _safe_print(
            _json(
                {
                    "dry_run": args.dry_run,
                    "actions": scrub([a.to_dict() for a in all_actions], secrets),
                    "backups": [str(b) for b in backups],
                },
                configs,
                indent=2,
                ensure_ascii=True,
            )
        )
    else:
        _safe_print(
            scrub(
                format_fixes(all_actions, backups, dry_run=args.dry_run, theme=theme), secrets
            )
        )
    return 0


def _names(value: str | None) -> set[str] | None:
    return {s.strip() for s in value.split(",") if s.strip()} if value is not None else None


def _cmd_templates(args: argparse.Namespace) -> int:
    templates = list_templates()
    if args.json:
        _safe_print(_json({"templates": templates}, indent=2))
    else:
        for row in templates:
            env = ", ".join(row["required_env"]) or "-"
            _safe_print(f"{row['name']:20} {row['transport']}  env: {env}")
            _safe_print(f"  {row['description']}")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    source = resolve_endpoint(args.source)
    output = Path(args.output).expanduser()
    data = export_bundle(
        source,
        output,
        only=_names(args.only),
        exclude=_names(args.exclude),
        include_disabled=args.include_disabled,
        include_secrets=args.include_secrets,
    )
    summary = {
        "output": str(output),
        "server_count": len(data["servers"]),
        "required_env": data["required_env"],
        "include_secrets": args.include_secrets,
    }
    if args.json:
        _safe_print(_json(summary, [source], indent=2))
    else:
        names = ", ".join(summary["required_env"]) or "none"
        message = (
            f"Exported {summary['server_count']} server(s) to {output}. Required env: {names}"
        )
        if args.include_secrets:
            message += "\nWarning: this bundle can contain plaintext credentials."
        _safe_print(scrub(message, protected_values([source])))
    return 0


def _cmd_sync(args: argparse.Namespace, theme: Theme) -> int:
    if args.command == "self-install":
        if args.target not in CLIENT_REGISTRY and Path(args.target).suffix.lower() not in (
            ".json",
            ".jsonc",
            ".toml",
        ):
            raise ValueError(
                "Choose a supported client ID or a .json, .jsonc or .toml config path."
            )
        spec = build_self(args.name)
        source = ClientConfig(
            "self",
            "mcp-remedy",
            Path("mcp-remedy"),
            "json_mcp_servers",
            scope="custom",
            exists=True,
            servers={spec.name: spec},
        )
    elif args.command == "add":
        spec = build_server(
            args.template,
            name=args.name,
            args=args.arg,
            env=args.env,
            raw_command=args.raw_command,
        )
        source = ClientConfig(
            "template",
            "Template",
            Path(args.template),
            "json_mcp_servers",
            scope="custom",
            exists=True,
            servers={spec.name: spec},
        )
    elif args.command == "import":
        source = load_bundle(Path(args.bundle).expanduser())
    else:
        source = resolve_endpoint(args.source)
    if not source.exists:
        return _error(args, f"source configuration not found: {source.path}", 2)
    if source.parse_error:
        return _error(args, f"{source.parse_error}", 1)

    target = resolve_endpoint(args.target)
    if args.command == "import" and source.path.resolve() == target.path.resolve():
        raise ValueError("The target must differ from the bundle.")
    if target.exists and target.parse_error:
        return _error(args, f"target configuration has parse error: {target.parse_error}", 1)

    if args.command == "self-install" and spec.name in target.servers and not args.overwrite:
        from .sync import changed_fields

        if changed_fields(spec, target.servers[spec.name]):
            raise ValueError(
                "Server name already in use. Choose --name or preview --overwrite --dry-run."
            )
    if args.command == "diff":
        if not target.exists:
            return _error(args, f"Target configuration not found: {target.path}")
        differences = compare_configs(source, target)
        if args.json:
            _safe_print(_json({"differences": differences}, [source, target], indent=2))
        elif differences:
            for row in differences:
                fields = ", ".join(row["fields"])
                _safe_print(
                    scrub(
                        f"{row['status']:12} {row['server']}  {fields}".rstrip(),
                        protected_values([source, target]),
                    )
                )
        else:
            _safe_print(theme.green("No differences in portable server fields."))
        return int(bool(differences))

    actions, backup_path = execute_sync(
        source,
        target,
        only=_names(args.only),
        exclude=_names(args.exclude),
        overwrite=args.overwrite,
        include_disabled=args.include_disabled,
        dry_run=args.dry_run,
        backup=not args.no_backup,
    )

    if args.command == "self-install" and not args.json:
        _safe_print("Launch argv " + json.dumps([spec.command, *spec.args], ensure_ascii=False))
    if args.json:
        _safe_print(
            _json(
                {
                    "dry_run": args.dry_run,
                    "source": str(source.path),
                    **({"launch": spec.to_dict()} if args.command == "self-install" else {}),
                    "target": str(target.path),
                    "actions": [a.to_dict() for a in actions],
                    "backup": str(backup_path) if backup_path else None,
                },
                [source, target],
                indent=2,
                ensure_ascii=True,
            )
        )
    else:
        _safe_print(
            scrub(
                format_sync(
                    f"{source.client_name} ({source.path})",
                    f"{target.client_name} ({target.path})",
                    actions,
                    backup_path,
                    dry_run=args.dry_run,
                    theme=theme,
                ),
                protected_values([source, target]),
            )
        )
    return 0


def _add_jobs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-j", "--jobs", type=int, default=1, help="Concurrent probes (1-32, default: 1)."
    )


def build_parser() -> argparse.ArgumentParser:
    client_choices = sorted(CLIENT_REGISTRY.keys())
    parser = argparse.ArgumentParser(
        prog="mcp-remedy",
        description=(
            "Diagnose, live-probe, auto-fix, and sync MCP server configs "
            "across AI coding clients."
        ),
    )
    parser.add_argument("--version", action="version", version=f"mcp-remedy {__version__}")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="Serve diagnostic MCP tools over JSON-RPC stdio.")
    rules = sub.add_parser("rules", help="List diagnostic rules or explain one code.")
    rules.add_argument("code", nargs="?", metavar="CODE")
    rules.add_argument("--json", action="store_true")
    catalog = sub.add_parser("templates", help="List offline MCP server templates.")
    catalog.add_argument("--json", action="store_true")
    add = sub.add_parser("add", help="Add an offline server template to a config.")
    add.add_argument("template")
    add.add_argument("--name", help="Server alias (defaults to the template name).")
    add.add_argument("--arg", action="append", help="Append one argument. Repeat for more.")
    add.add_argument(
        "--env", action="append", metavar="KEY=VALUE", help="Set a server variable."
    )
    add.add_argument("--raw-command", action="store_true", help="Skip Windows cmd /c wrapping.")
    add.set_defaults(only=None, exclude=None, include_disabled=False)
    export = sub.add_parser(
        "export", help="Write a portable server bundle.", allow_abbrev=False
    )
    export.add_argument("--from", dest="source", required=True, help="Client ID or file.")
    export.add_argument("-o", "--output", required=True, help="New .json bundle file.")
    export.add_argument("--only", help="Comma-separated server names.")
    export.add_argument("--exclude", help="Comma-separated names to omit.")
    export.add_argument("--include-disabled", action="store_true")
    export.add_argument(
        "--include-secrets", action="store_true", help="DANGER: keep plaintext credentials."
    )
    export.add_argument("--json", action="store_true")
    load = sub.add_parser("import", help="Merge a trusted profile bundle into a config.")
    load.add_argument("bundle")
    load.add_argument("--only", help="Comma-separated server names.")
    load.set_defaults(exclude=None, include_disabled=True)
    register = sub.add_parser(
        "self-install",
        help="Register mcp-remedy serve in one client or file.",
        allow_abbrev=False,
    )
    register.add_argument(
        "--name", default="mcp-remedy", help="Alias for the diagnostic server."
    )
    register.set_defaults(only=None, exclude=None, include_disabled=False)
    for command in (add, load, register):
        command.add_argument("--to", dest="target", required=True, help="Client ID or file.")
        command.add_argument("--dry-run", action="store_true", help="Validate without writing.")
        command.add_argument(
            "--overwrite", action="store_true", help="Replace existing entries."
        )
        command.add_argument("--no-backup", action="store_true", help="Skip the target backup.")
        command.add_argument("--json", action="store_true")

    completion = sub.add_parser("completion", help="Print a shell completion script.")
    completion.add_argument("shell", choices=("bash", "zsh", "powershell"))

    matrix = sub.add_parser("matrix", help="Compare server definitions across clients.")
    matrix.add_argument("--client", choices=client_choices, help="Limit to one client.")
    matrix.add_argument("--workspace", metavar="DIR", help="Include workspace configs.")
    matrix.add_argument(
        "--workspace-only",
        nargs="?",
        const=True,
        metavar="DIR",
        help="Skip globals. Defaults to --workspace or the current directory.",
    )
    matrix.add_argument("--json", action="store_true", help="Output JSON.")

    # scan
    p_scan = sub.add_parser("scan", help="Discover MCP config files on this machine.")
    p_scan.add_argument("--client", choices=client_choices, help="Limit to one client.")
    p_scan.add_argument("--workspace", help="Also scan workspace-level MCP configs.")
    p_scan.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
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
        p_check.add_argument("--workspace", help="Also check workspace-level MCP configs.")
        p_check.add_argument(
            "--workspace-only",
            metavar="DIR",
            help="Only read configs under this workspace. Ignore global profiles.",
        )
        p_check.add_argument("--file", help="Check a specific config file.")
        p_check.add_argument(
            "--deep",
            action="store_true",
            help="Implies --probe. Also ping and list advertised resources and prompts.",
        )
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
            help="Export a redacted diagnostic report (.md, .html or .sarif).",
        )
        _add_jobs(p_check)
        p_check.add_argument("--json", action="store_true", help="Output JSON.")

    # audit
    p_audit = sub.add_parser(
        "audit",
        help="Audit MCP tool schema token usage, bloat, and duplicate tool names.",
    )
    p_audit.add_argument("--client", choices=client_choices, help="Audit a specific AI client.")
    p_audit.add_argument("--workspace", help="Also audit workspace-level MCP configs.")
    p_audit.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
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
    p_audit.add_argument(
        "--snapshot",
        metavar="NEW.json",
        help="Save tool names and token estimates after a complete audit.",
    )
    p_audit.add_argument(
        "--baseline", metavar="PREVIOUS.json", help="Compare tool costs with an audit snapshot."
    )
    p_audit.add_argument(
        "--max-growth",
        type=int,
        metavar="TOKENS",
        help="Exit 1 if total token growth above the baseline exceeds this value.",
    )
    _add_jobs(p_audit)
    p_audit.add_argument("--json", action="store_true", help="Output JSON.")

    # restore
    p_restore = sub.add_parser(
        "restore",
        help="List or restore timestamped .bak config backups.",
    )
    p_restore.add_argument("--list", action="store_true", help="List available backups.")
    p_restore.add_argument("--client", choices=client_choices, help="Client config to restore.")
    p_restore.add_argument(
        "--workspace", help="Include workspace-level configs when listing backups."
    )
    p_restore.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    p_restore.add_argument("--file", help="Specific config file to restore.")
    p_restore.add_argument(
        "--index",
        type=int,
        default=1,
        help="1-based backup index from --list (default: 1 = most recent).",
    )
    p_restore.add_argument("--backup", help="Explicit path to a .bak file to restore from.")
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
    p_fix.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    p_fix.add_argument("--file", help="Fix a specific config file.")
    p_fix.add_argument(
        "--dry-run", action="store_true", help="Preview fixes without writing files."
    )
    p_fix.add_argument(
        "--no-backup", action="store_true", help="Do not create .bak backup files."
    )
    p_fix.add_argument("--json", action="store_true", help="Output JSON.")

    diff = sub.add_parser(
        "diff", help="Compare portable fields without printing values. Exit 1 for differences."
    )
    diff.add_argument("--from", dest="source", required=True, help="Source client ID or file.")
    diff.add_argument("--to", dest="target", required=True, help="Target client ID or file.")
    diff.add_argument("--json", action="store_true", help="Output JSON.")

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
    p_sync.add_argument("--only", help="Comma-separated list of server names to sync.")
    p_sync.add_argument("--exclude", help="Comma-separated list of server names to skip.")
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
    if args.command == "serve":
        from .mcp_server import serve

        return serve()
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
        if args.command == "completion":
            from .completion import generate_completion

            _safe_print(generate_completion(parser, args.shell))
            return 0
        if args.command == "rules":
            _safe_print(
                json.dumps(list_rules(args.code), indent=2)
                if args.json
                else format_rules(args.code, theme)
            )
            return 0
        if args.command == "matrix":
            matrix = server_matrix(_resolve_targets(args))
            _safe_print(json.dumps(matrix, indent=2) if args.json else format_matrix(matrix))
            return 0
        if args.command == "scan":
            return _cmd_scan(args, theme)
        if args.command in ("check", "doctor"):
            return _cmd_check(args, theme)
        if args.command == "audit":
            return _cmd_audit(args, theme)
        if args.command == "fix":
            return _cmd_fix(args, theme)
        if args.command == "templates":
            return _cmd_templates(args)
        if args.command == "export":
            return _cmd_export(args)
        if args.command in ("sync", "diff", "add", "import", "self-install"):
            return _cmd_sync(args, theme)
        if args.command == "restore":
            return _cmd_restore(args, theme)
    except (ValueError, OSError, RuntimeError) as exc:
        return _error(args, str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
