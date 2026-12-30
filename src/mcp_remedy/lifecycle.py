"""Single-server edits shared by the terminal and local dashboard."""

from __future__ import annotations

from .models import ClientConfig
from .mutations import (
    PatchServer,
    RemoveServer,
    ServerPatch,
    ToggleServer,
    mutate_config,
)


def edit_server(
    cfg: ClientConfig, name: str, action: str, *, dry_run: bool, backup: bool = True
) -> dict:
    if action == "remove":
        op = RemoveServer(name)
    elif action in ("enable", "disable"):
        op = ToggleServer(name, disabled=action == "disable")
    else:
        raise ValueError("Unknown lifecycle action.")
    result = mutate_config(cfg, [op], dry_run=dry_run, backup=backup)
    change = result.changes[0]
    return {
        "action": action,
        "server": name,
        "changed": result.changed,
        "before": change.before,
        "after": change.after,
        "backup": str(result.backup) if result.backup else None,
    }


def patch_server(
    cfg: ClientConfig,
    name: str,
    patch: ServerPatch,
    *,
    dry_run: bool,
    backup: bool = True,
) -> dict:
    """Apply an in-place ServerPatch to one configured server."""
    result = mutate_config(cfg, [PatchServer(name, patch)], dry_run=dry_run, backup=backup)
    change = result.changes[0]
    data = {
        "action": "edit",
        "server": name,
        "changed": result.changed,
        "before": change.before,
        "after": change.after,
        "updated_fields": list(change.updated_fields),
        "backup": str(result.backup) if result.backup else None,
    }
    if change.field_changes:
        data["field_changes"] = [fc.to_dict() for fc in change.field_changes]
        data["change_summary"] = change.change_summary()
    return data
