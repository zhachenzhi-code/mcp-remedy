"""CLI handlers for transfer operations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..bundle import export_bundle, load_bundle
from ..discovery import (
    CLIENT_REGISTRY,
)
from ..lifecycle import edit_server, patch_server
from ..models import ClientConfig
from ..mutations import ServerPatch
from ..redaction import protected_values, scrub
from ..sync import compare_configs, execute_sync
from ..templates import build_self, build_server, list_templates, load_templates_file
from ..ui import (
    Theme,
    format_sync,
)
from .common import _error, _json, _safe_print


def _names(value: str | None) -> set[str] | None:
    return {s.strip() for s in value.split(",") if s.strip()} if value is not None else None


def _cmd_lifecycle(args, cfg: ClientConfig) -> int:
    data = edit_server(
        cfg, args.server, args.command, dry_run=args.dry_run, backup=not args.no_backup
    )
    data.update(target=str(cfg.path), dry_run=args.dry_run)
    if args.json:
        _safe_print(_json(data, [cfg], indent=2))
    else:
        status = (
            "No change" if not data["changed"] else ("Preview" if args.dry_run else "Applied")
        )
        _safe_print(
            f"{status} · {args.command} "
            + _json(args.server, [cfg])
            + " in "
            + _json(str(cfg.path), [cfg])
        )
        for key in ("before", "after", "backup"):
            if key != "backup" or data[key]:
                _safe_print(key.title() + ": " + _json(data[key], [cfg], ensure_ascii=False))
    return 0


def _extra_templates(args: argparse.Namespace):
    extra = dict(args.policy.templates)
    file_path = getattr(args, "templates", None)
    if file_path:
        extra.update(load_templates_file(Path(file_path)))
    return extra or None


def _cmd_edit(args: argparse.Namespace, cfg: ClientConfig) -> int:
    patch = ServerPatch.from_cli(
        command=args.server_command,
        clear_command=args.clear_command,
        args=args.arg,
        clear_args=args.clear_args,
        add_args=args.add_arg,
        remove_args=args.remove_arg,
        set_env=args.set_env,
        unset_env=args.unset_env,
        url=args.url,
        clear_url=args.clear_url,
        set_headers=args.set_header,
        unset_headers=args.unset_header,
        cwd=args.cwd,
        clear_cwd=args.clear_cwd,
        transport=args.transport,
    )
    secrets = (*protected_values([cfg]), *patch.secret_values())
    data = patch_server(
        cfg, args.server, patch, dry_run=args.dry_run, backup=not args.no_backup
    )
    data.update(target=str(cfg.path), dry_run=args.dry_run)
    if args.json:
        _safe_print(json.dumps(scrub(data, secrets), indent=2))
    else:
        status = (
            "No change" if not data["changed"] else ("Preview" if args.dry_run else "Applied")
        )
        _safe_print(
            scrub(
                f"{status} · edit "
                + json.dumps(args.server)
                + " in "
                + json.dumps(str(cfg.path)),
                secrets,
            )
        )
        field_changes = data.get("field_changes") or []
        if field_changes:
            summary = data.get("change_summary") or {}
            _safe_print(
                f"Field changes ({summary.get('changed_count', 0)} changed, "
                f"{summary.get('unchanged', 0)} unchanged):"
            )
            for fc in field_changes:
                note = f" ({fc['note']})" if fc.get("note") else ""
                _safe_print(f"  - {fc['field']}: {fc['change']}{note}")
        if args.dry_run and data["changed"]:
            backup_note = "none (--no-backup)" if args.no_backup else "will create .bak snapshot"
            _safe_print(f"Backup plan: {backup_note}")
        if data["changed"]:
            _safe_print("Session note: reconnect active sessions to pick up changes.")
        # Annotate redacted value changes on text After snapshot so users see why Before != After
        after_display = dict(data["after"]) if isinstance(data.get("after"), dict) else data.get("after")
        if isinstance(after_display, dict) and field_changes:
            mod_env = [
                fc["field"].removeprefix("env.")
                for fc in field_changes
                if fc["field"].startswith("env.") and fc["change"] == "modified"
            ]
            mod_hdr = [
                fc["field"].removeprefix("headers.")
                for fc in field_changes
                if fc["field"].startswith("headers.") and fc["change"] == "modified"
            ]
            if mod_env:
                after_display["env_modified"] = mod_env
            if mod_hdr:
                after_display["headers_modified"] = mod_hdr
        for key, val in (("before", data.get("before")), ("after", after_display), ("backup", data.get("backup"))):
            if key != "backup" or val:
                _safe_print(
                    key.title()
                    + ": "
                    + json.dumps(scrub(val, secrets), ensure_ascii=False)
                )
    return 0


def _cmd_templates(args: argparse.Namespace) -> int:
    templates = list_templates(_extra_templates(args))
    if args.json:
        _safe_print(_json({"templates": templates}, indent=2))
    else:
        for row in templates:
            env = ", ".join(row["required_env"]) or "-"
            source = " [custom]" if row.get("source") == "custom" else ""
            _safe_print(f"{row['name']:20} {row['transport']}  env: {env}{source}")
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
            extra=_extra_templates(args),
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
