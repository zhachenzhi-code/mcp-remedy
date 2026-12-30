"""CLI handlers for repair operations."""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

from ..backup import list_backups, restore_backup
from ..fixer import apply_fixes, plan_fixes
from ..models import ClientConfig, FixAction
from ..pins import load_pins
from ..redaction import protected_values, scrub
from ..storage import validate_file_path
from ..ui import (
    Theme,
    format_backups,
    format_fixes,
)
from .common import _error, _json, _safe_print


def _cmd_restore(args: argparse.Namespace, theme: Theme, configs: list[ClientConfig]) -> int:
    configs = [c for c in configs if c.write_allowed]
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
            from ..models import BackupEntry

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


def _cmd_fix(args: argparse.Namespace, theme: Theme, configs: list[ClientConfig]) -> int:
    skipped_untrusted = [cfg for cfg in configs if not cfg.write_allowed]
    writable = [cfg for cfg in configs if cfg.write_allowed]

    for cfg in writable:
        if cfg.parse_error:
            return _error(args, cfg.parse_error, 1)
    pins = load_pins(Path(args.pin_versions).expanduser()) if args.pin_versions else None
    secrets = protected_values(writable)
    required = {}
    if args.extract_secrets:
        for cfg in writable:
            updated, _ = plan_fixes(cfg, extract_secrets=True)
            for name, spec in cfg.servers.items():
                for key, value in spec.env.items():
                    if (
                        value != updated[name].env.get(key)
                        and required.setdefault(key, value) != value
                    ):
                        raise ValueError(
                            "Different credentials would share one variable. Select a single configuration or give them distinct names."
                        )
        if (
            args.no_backup
            and not args.dry_run
            and any(os.environ.get(key) != value for key, value in required.items())
        ):
            raise ValueError(
                "Keep backups enabled or set matching environment variables before extracting without a backup."
            )
        # Preserve printable references in the preview, including those reused by other servers.
        refs = re.compile(r"(?:\$\{(?:env:)?|\{env:)[A-Za-z_][A-Za-z_0-9]*\}")
        secrets = (*(v for v in secrets if not refs.fullmatch(v)), *required.values())
    all_actions: list[FixAction] = []
    backups: list[Path] = []
    for cfg in writable:
        if not cfg.exists or cfg.parse_error:
            continue
        actions, bp = apply_fixes(
            cfg,
            dry_run=args.dry_run,
            backup=not args.no_backup,
            extract_secrets=args.extract_secrets,
            pins=pins,
        )
        all_actions.extend(actions)
        if bp:
            backups.append(bp)

    if args.json:
        _safe_print(
            _json(
                scrub(
                    {
                        "dry_run": args.dry_run,
                        "actions": [a.to_dict() for a in all_actions],
                        "backups": [str(b) for b in backups],
                        "required_env": sorted(required),
                    },
                    secrets,
                ),
                indent=2,
                ensure_ascii=True,
            )
        )
    else:
        for cfg in skipped_untrusted:
            _safe_print(
                f"Skipped project config requiring host trust ({cfg.client_name}): {cfg.path}. "
                "Pass --file explicitly to edit it."
            )
        if required:
            _safe_print(
                "Set these variables in your client environment or private .env file before restarting. Backups retain the original values."
            )
            for key in sorted(required):
                _safe_print(scrub(f"  {key}=<set privately>", secrets))
        _safe_print(
            scrub(
                format_fixes(all_actions, backups, dry_run=args.dry_run, theme=theme), secrets
            )
        )
    return 0
