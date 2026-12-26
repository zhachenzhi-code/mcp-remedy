"""Cross-client MCP configuration synchronization with schema translation."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from pathlib import Path

from .models import ClientConfig, ServerSpec, SyncAction
from .parsers import load_client_config, save_servers_to_config


def changed_fields(left: ServerSpec, right: ServerSpec) -> list[str]:
    """Compare portable fields without ever returning their values."""
    fields = [
        key
        for key in ("transport", "command", "args", "env", "url", "headers", "cwd", "disabled")
        if getattr(left, key) != getattr(right, key)
    ]
    for key in ("env_http_headers", "bearer_token_env_var"):
        if left.raw.get(key) != right.raw.get(key):
            fields.append(key)
    return fields


def compare_configs(source: ClientConfig, target: ClientConfig) -> list[dict]:
    differences = []
    for name in sorted(source.servers.keys() | target.servers.keys()):
        fields = []
        if name not in target.servers:
            status = "source_only"
        elif name not in source.servers:
            status = "target_only"
        else:
            fields = changed_fields(source.servers[name], target.servers[name])
            if not fields:
                continue
            status = "changed"
        differences.append({"server": name, "status": status, "fields": fields})
    return differences


def selected_servers(
    source: ClientConfig,
    *,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
    include_disabled: bool = False,
) -> Iterator[tuple[ServerSpec, str | None]]:
    """Share selection and lossless source validation between export and sync."""
    if source.parse_error:
        raise ValueError("Cannot read source configuration.")
    if only is not None and (not only or only - source.servers.keys()):
        raise ValueError("--only must select existing source servers.")

    for name, spec in source.servers.items():
        if only is not None and name not in only:
            continue
        if exclude is not None and name in exclude:
            yield spec, "excluded by --exclude"
            continue
        if spec.disabled and not include_disabled:
            yield spec, "disabled in source (use --include-disabled to sync)"
            continue

        if (
            spec.invalid_fields()
            or spec.transport == "unknown"
            or (spec.transport == "stdio" and not spec.command)
            or (spec.transport != "stdio" and not spec.url)
        ):
            raise ValueError(f"Invalid source server: {name}. Run check before syncing.")
        yield spec, None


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
    if source.parse_error or (target.exists and target.parse_error):
        raise ValueError("Cannot sync an unreadable configuration.")
    merged = copy.deepcopy(target.servers)
    actions: list[SyncAction] = []
    for spec, reason in selected_servers(
        source, only=only, exclude=exclude, include_disabled=include_disabled
    ):
        name = spec.name
        if reason:
            actions.append(SyncAction(name, "skip", reason))
            continue
        if (
            (name not in merged or overwrite)
            and spec.transport == "sse"
            and target.config_format
            in ("toml_codex", "json_zed_context_servers", "json_opencode")
        ):
            raise ValueError(f"Cannot preserve legacy SSE transport for {name} in this target.")
        if (
            (name not in merged or overwrite)
            and target.config_format != "toml_codex"
            and ("bearer_token_env_var" in spec.raw or "env_http_headers" in spec.raw)
        ):
            raise ValueError(
                f"Cannot translate Codex environment header references for {name}. Configure authentication manually."
            )
        if name not in merged:
            merged[name] = copy.deepcopy(spec)
            actions.append(SyncAction(server_name=name, action="add", reason="new in target"))
        elif not changed_fields(spec, merged[name]):
            actions.append(SyncAction(name, "skip", "already in sync"))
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
    if not has_changes:
        return actions, None

    backup_path = save_servers_to_config(
        target.path,
        target.config_format,
        merged,
        backup=backup,
        dry_run=dry_run,
        changes={a.server_name for a in actions if a.action != "skip"},
        revision=target.revision,
        expect_missing=not target.exists,
    )
    if not dry_run:
        target.exists = True
        load_client_config(target)
    return actions, backup_path
