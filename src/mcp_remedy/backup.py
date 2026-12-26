"""Backup discovery and safe configuration rollback for mcp-remedy."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .models import BackupEntry, ClientConfig
from .storage import replace_file, validate_file_path


def _sort_key(entry: BackupEntry) -> tuple[str, int]:
    stamp, _, n = entry.backup_path.name.rsplit(".bak.", 1)[1].partition(".")
    return stamp, int(n or "0")


def list_backups_for_config(cfg: ClientConfig) -> list[BackupEntry]:
    """List timestamped `.bak.*` files beside a single ClientConfig, newest first."""
    validate_file_path(cfg.path)
    parent = cfg.path.parent
    if not parent.is_dir():
        return []

    prefix = f"{cfg.path.name}.bak."
    entries: list[BackupEntry] = []
    for candidate in parent.iterdir():
        if not candidate.name.startswith(prefix) or candidate.is_symlink():
            continue
        if not candidate.is_file():
            continue
        if not re.fullmatch(r"\d{8}-\d{6}(?:\.\d+)?", candidate.name[len(prefix) :]):
            continue
        try:
            validate_file_path(candidate)
            stat = candidate.stat()
        except (ValueError, FileNotFoundError):
            continue
        mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        entries.append(
            BackupEntry(
                backup_path=candidate,
                original_path=cfg.path,
                client_id=cfg.client_id,
                modified_at=mtime,
                size_bytes=stat.st_size,
            )
        )

    entries.sort(key=_sort_key, reverse=True)
    return entries


def list_backups(configs: list[ClientConfig]) -> list[BackupEntry]:
    """List all backups across a set of configs, newest first."""
    all_entries: list[BackupEntry] = []
    seen: set[Path] = set()
    for cfg in configs:
        for entry in list_backups_for_config(cfg):
            if entry.backup_path not in seen:
                seen.add(entry.backup_path)
                all_entries.append(entry)
    all_entries.sort(
        key=_sort_key,
        reverse=True,
    )
    return all_entries


def restore_backup(
    entry: BackupEntry,
    *,
    dry_run: bool = False,
    snapshot_current: bool = True,
) -> Path | None:
    """Restore `entry.backup_path` onto `entry.original_path` safely."""
    validate_file_path(entry.backup_path)
    validate_file_path(entry.original_path)
    if entry.original_path.exists() and entry.backup_path.samefile(entry.original_path):
        raise ValueError("Backup and restore target must differ.")
    if not entry.backup_path.is_file():
        raise FileNotFoundError(f"Backup file not found: {entry.backup_path}")
    if dry_run:
        return None

    previous = entry.original_path.read_bytes() if entry.original_path.exists() else None
    return replace_file(
        entry.original_path,
        entry.backup_path.read_bytes(),
        previous=previous,
        backup=snapshot_current,
    )
