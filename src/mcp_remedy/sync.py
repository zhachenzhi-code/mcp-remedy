"""Cross-client MCP configuration synchronization with schema translation."""

from __future__ import annotations

import copy
from pathlib import Path

from .models import ClientConfig, ServerSpec, SyncAction
from .parsers import save_servers_to_config


def plan_sync(
    source: ClientConfig,
    target: ClientConfig,
    *,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
    overwrite: bool = False,
    include_disabled: bool = False,
) -> tuple[dict[str, ServerSpec], list[SyncAction]]:
    """Build a merged server map and per-server action plan without writing to disk."""
    merged: dict[str, ServerSpec] = {
        name: copy.deepcopy(spec) for name, spec in target.servers.items()
    }
    actions: list[SyncAction] = []

    for name, spec in source.servers.items():
        if only is not None and name not in only:
            continue
        if exclude is not None and name in exclude:
            actions.append(
                SyncAction(server_name=name, action="skip", reason="excluded by --exclude")
            )
            continue
        if spec.disabled and not include_disabled:
            actions.append(
                SyncAction(
                    server_name=name,
                    action="skip",
                    reason="disabled in source (use --include-disabled to sync)",
                )
            )
            continue

        if name not in merged:
            merged[name] = copy.deepcopy(spec)
            actions.append(
                SyncAction(server_name=name, action="add", reason="new in target")
            )
        elif overwrite:
            merged[name] = copy.deepcopy(spec)
            actions.append(
                SyncAction(
                    server_name=name, action="update", reason="overwritten by --overwrite"
                )
            )
        else:
            actions.append(
                SyncAction(
                    server_name=name,
                    action="skip",
                    reason="already exists in target (use --overwrite to replace)",
                )
            )

    return merged, actions


def execute_sync(
    source: ClientConfig,
    target: ClientConfig,
    *,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
    overwrite: bool = False,
    include_disabled: bool = False,
    dry_run: bool = False,
    backup: bool = True,
) -> tuple[list[SyncAction], Path | None]:
    """Synchronize MCP server entries from `source` to `target`."""
    merged, actions = plan_sync(
        source,
        target,
        only=only,
        exclude=exclude,
        overwrite=overwrite,
        include_disabled=include_disabled,
    )
    has_changes = any(a.action in ("add", "update") for a in actions)
    if dry_run or not has_changes:
        return actions, None

    backup_path = save_servers_to_config(
        target.path, target.config_format, merged, backup=backup
    )
    target.servers = merged
    target.exists = True
    return actions, backup_path
