"""Staged, conflict-checked writes for configs and rollback snapshots."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from datetime import datetime
from pathlib import Path


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot(path: Path, data: bytes) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    index = 0
    while True:
        suffix = f".{index}" if index else ""
        backup = path.with_name(f"{path.name}.bak.{stamp}{suffix}")
        try:
            fd = os.open(
                backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600
            )
        except FileExistsError:
            index += 1
            continue
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
        return backup


def create_backup(path: Path) -> Path | None:
    return _snapshot(path, path.read_bytes()) if path.is_file() else None


def replace_file(
    path: Path, data: bytes, *, previous: bytes | None, backup: bool
) -> Path | None:
    """Write beside the destination. Never truncate it on validation or I/O errors."""
    path.parent.mkdir(parents=True, exist_ok=True)

    def check_current() -> None:
        if path.is_symlink():
            raise ValueError(f"Refusing to replace a symlink. Specify the real path: {path}")
        current = path.read_bytes() if path.exists() else None
        if current != previous:
            raise ValueError(f"File changed during operation. Review it and retry: {path}")

    check_current()
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".mcp-remedy-", delete=False
    ) as file:
        staged = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        if previous is not None:
            os.chmod(staged, stat.S_IMODE(path.stat().st_mode) & 0o777)
        snapshot = _snapshot(path, previous) if backup and previous is not None else None
        check_current()
        if previous is None:
            # Do not overwrite a file created concurrently.
            if os.name == "nt":
                os.rename(staged, path)  # On Windows this fails if the target exists.
            else:
                os.link(staged, path)
        else:
            os.replace(staged, path)
        return snapshot
    finally:
        staged.unlink(missing_ok=True)
