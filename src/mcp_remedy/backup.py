"""Backup discovery and safe configuration rollback for mcp-remedy."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

from .models import BackupEntry, ClientConfig
from .parsers import create_backup


def list_backups_for_config(cfg: ClientConfig) -> list[BackupEntry]:
    """List timestamped `.bak.*` files beside a single ClientConfig, newest first."""
    parent = cfg.path.parent
    if not parent.is_dir():
        return []

    prefix = f"{cfg.path.name}.bak."
    entries: list[BackupEntry] = []
    for candidate in parent.iterdir():
        if not candidate.is_file():
            continue
        if not candidate.name.startswith(prefix):
            continue
        stat = candidate.stat()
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

    entries.sort(key=lambda e: (e.backup_path.stat().st_mtime, e.backup_path.name), reverse=True)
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
        key=lambda e: (e.backup_path.stat().st_mtime, e.backup_path.name),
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
    if not entry.backup_path.is_file():
        raise FileNotFoundError(f"Backup file not found: {entry.backup_path}")
    if dry_run:
        return None

    pre_restore: Path | None = None
    if snapshot_current and entry.original_path.is_file():
        pre_restore = create_backup(entry.original_path)

    entry.original_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(entry.backup_path, entry.original_path)
    return pre_restore
