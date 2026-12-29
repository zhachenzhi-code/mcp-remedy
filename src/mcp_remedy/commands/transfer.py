"""CLI handlers for transfer operations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..bundle import export_bundle, load_bundle
from ..discovery import (
    CLIENT_REGISTRY,
)
from ..models import ClientConfig
from ..redaction import protected_values, scrub
from ..sync import compare_configs, execute_sync
from ..templates import build_self, build_server, list_templates
from ..ui import (
    Theme,
    format_sync,
)
from .common import _error, _json, _safe_print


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


def _cmd_export(args: argparse.Namespace, resolve_endpoint) -> int:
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


def _cmd_sync(args: argparse.Namespace, theme: Theme, resolve_endpoint) -> int:
    if args.command == "self-install":
        if (
            args.target not in CLIENT_REGISTRY
            and args.target not in {c.client_id for c in args.policy.clients}
            and Path(args.target).suffix.lower()
            not in (
                ".json",
                ".jsonc",
                ".toml",
            )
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
        from ..sync import changed_fields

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
        action_rows = []
        for a in actions:
            row = a.to_dict()
            if a.action != "skip" and a.server_name in source.servers:
                row["preview"] = source.servers[a.server_name].to_dict()
            action_rows.append(row)
        _safe_print(
            _json(
                {
                    "dry_run": args.dry_run,
                    "source": str(source.path),
                    **({"launch": spec.to_dict()} if args.command == "self-install" else {}),
                    "target": str(target.path),
                    "actions": action_rows,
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
                    servers=source.servers,
                ),
                protected_values([source, target]),
            )
        )
    return 0
