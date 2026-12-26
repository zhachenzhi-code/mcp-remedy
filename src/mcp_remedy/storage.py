"""Staged, conflict-checked writes for configs and rollback snapshots."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_file_path(path: Path) -> None:
    """Check the original spelling before mkdir, resolve or opening a file."""
    if not path.name or ".." in path.parts:
        raise ValueError(f"Refusing path traversal or missing filename: {path}")
    if os.name == "nt":
        if (path.drive and not path.root) or path.drive.startswith(("\\\\?\\", "\\\\.\\")):
            raise ValueError(f"Unsafe Windows path: {path}")
        for part in path.parts[bool(path.anchor) :]:
            if ":" in part or part.endswith((" ", ".")) or _reserved(part):
                raise ValueError(f"Unsafe Windows path: {path}")
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Refusing symlink or reparse point: {item}")
        if item == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ValueError(f"Expected a regular, unshared file: {item}")
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a directory: {item}")


def _reserved(part: str) -> bool:
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return Path(part).is_reserved()


def _snapshot(path: Path, data: bytes) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    index = 0
    while True:
        suffix = f".{index}" if index else ""
        backup = path.with_name(f"{path.name}.bak.{stamp}{suffix}")
        try:
            _publish_new(backup, data)
        except FileExistsError:
            index += 1
            continue
        return backup


@contextmanager
def _stage(path: Path, data: bytes) -> Iterator[Path]:
    validate_file_path(path)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".mcp-remedy-", delete=False
        ) as file:
            staged = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        yield staged
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _install_new(staged: Path, path: Path) -> None:
    # Both operations fail if another writer won the race.
    if os.name == "nt":
        os.rename(staged, path)
    else:
        os.link(staged, path)


def _publish_new(path: Path, data: bytes) -> None:
    if path.exists():
        raise FileExistsError(path)
    with _stage(path, data) as staged:
        validate_file_path(path)
        _install_new(staged, path)


def create_backup(path: Path) -> Path | None:
    validate_file_path(path)
    return _snapshot(path, path.read_bytes()) if path.is_file() else None


def replace_file(
    path: Path, data: bytes, *, previous: bytes | None, backup: bool
) -> Path | None:
    """Write beside the destination. Never truncate it on validation or I/O errors."""

    def check_current() -> None:
        validate_file_path(path)
        if previous is None:
            unchanged = not path.exists()
        else:
            unchanged = path.exists() and path.read_bytes() == previous
        if not unchanged:
            raise ValueError(f"File changed during operation. Review it and retry: {path}")

    check_current()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _stage(path, data) as staged:
        if previous is not None:
            os.chmod(staged, stat.S_IMODE(path.stat().st_mode) & 0o777)
        snapshot = _snapshot(path, previous) if backup and previous is not None else None
        check_current()
        validate_file_path(staged)
        if previous is None:
            _install_new(staged, path)
        else:
            os.replace(staged, path)
        return snapshot
