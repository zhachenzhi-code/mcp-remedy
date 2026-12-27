"""Apply targeted edits to client-native configuration documents."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..field_fixes import FLAGS, OPTIONAL
from ..models import ConfigFormat, ServerSpec
from .entries import (
    _bare_copilot,
    _opencode_root,
    _parse_server_entry,
    _root_key,
    server_to_client_dict,
)


def _apply_fields(
    updated: dict[str, Any], obj: dict[str, Any], spec: ServerSpec, *, opencode: bool = False
) -> None:
    # Write back only the normalized fields represented in the original native object.
    for key in FLAGS:
        target = updated if key in updated else obj
        if key in target and isinstance(spec.raw.get(key), bool):
            target[key] = spec.raw[key]
    for key in OPTIONAL:
        if opencode and key == "args":
            continue
        field = "environment" if opencode and key == "env" else key
        if field in obj and field not in spec.raw:
            del obj[field]


def _fixed_entry(entry: dict[str, Any], spec: ServerSpec) -> dict[str, Any]:
    """Only modify the fields that fix actually changed, including nested legacy forms."""
    updated = deepcopy(entry)
    obj = updated["transport"] if isinstance(updated.get("transport"), dict) else updated
    before = _parse_server_entry(spec.name, obj)
    _apply_fields(updated, obj, spec)
    nested = isinstance(obj.get("command"), dict)
    command = obj["command"] if nested else obj
    if spec.command != before.command:
        command["path" if nested and "path" in command else "command"] = spec.command
    if spec.args != before.args:
        (obj if "args" in obj else command)["args"] = list(spec.args)
    if spec.env != before.env:
        target = obj if "env" in obj else command
        if spec.env:
            target["env"] = dict(spec.env)
        else:
            target.pop("env", None)
        if "env_vars" in spec.raw:
            obj["env_vars"] = spec.raw["env_vars"]
    if spec.url != before.url:
        key = next(k for k in ("url", "serverUrl", "httpUrl") if obj.get(k))
        obj[key] = spec.url
    return updated


def _native_entry(spec: ServerSpec, fmt: ConfigFormat) -> dict[str, Any]:
    result = server_to_client_dict(spec, fmt)
    if fmt == "toml_codex":
        for key in ("bearer_token_env_var", "env_http_headers"):
            if key in spec.raw:
                result[key] = spec.raw[key]
    if fmt == "toml_codex" and "headers" in result:
        result["http_headers"] = result.pop("headers")
    return result


def _updated_document(
    doc: dict[str, Any],
    fmt: ConfigFormat,
    servers: dict[str, ServerSpec],
    changes: set[str] | None,
    fixing: bool,
) -> dict[str, Any]:
    updated = deepcopy(doc)
    if fmt == "json_opencode":
        entries, legacy = _opencode_root(updated)
        result = {}
        for name, spec in servers.items():
            if changes is not None and name not in changes:
                result[name] = entries[name]
            elif fixing:
                entry = entries[name]
                _apply_fields(entry, entry, spec, opencode=True)
                if "environment" in entry and spec.env != entry["environment"]:
                    entry["environment"] = dict(spec.env)
                if spec.command:
                    entry["command"] = [spec.command, *spec.args]
                elif spec.url:
                    entry["url"] = spec.url
                result[name] = entry
            else:
                entry = server_to_client_dict(spec, fmt)
                if legacy and entry.pop("disabled", False):
                    entry["enabled"] = False
                result[name] = entry
        if legacy:
            updated["mcp"] = result
        else:
            updated.setdefault("mcp", {})["servers"] = result
        return updated
    bare = fmt == "json_copilot" and _bare_copilot(doc)
    is_continue = fmt == "json_continue_mcp"
    if fmt == "toml_codex":
        key = "mcp_servers"
    elif is_continue:
        key = "mcpServers" if "mcpServers" in updated else "modelContextProtocolServers"
    else:
        key = _root_key(updated, fmt)
    parent = (
        updated.setdefault("experimental", {})
        if is_continue and key != "mcpServers"
        else updated
    )
    old = doc if bare else parent.get(key, [] if is_continue else {})
    if isinstance(old, list):
        existing = {
            str(item.get("name") or f"server-{idx + 1}"): item for idx, item in enumerate(old)
        }
    else:
        existing = old

    result = {}
    for name, spec in servers.items():
        if changes is not None and name not in changes:
            result[name] = existing[name]
        elif fixing:
            result[name] = _fixed_entry(existing[name], spec)
        else:
            # Continue accepts both a list with nested transports and an object keyed by name.
            native = "json_mcp_servers" if is_continue and isinstance(old, dict) else fmt
            if (
                native == "json_zed_context_servers"
                and spec.transport == "stdio"
                and changes is not None
                and not any(
                    isinstance(v, dict) and isinstance(v.get("command"), dict)
                    for v in existing.values()
                )
            ):
                # Current Zed uses a string command. Preserve the older nested style for legacy files.
                result[name] = _native_entry(spec, "json_mcp_servers")
                if result[name].pop("disabled", False):
                    result[name]["enabled"] = False
            else:
                result[name] = _native_entry(spec, native)
    if bare:
        return result
    parent[key] = list(result.values()) if isinstance(old, list) else result
    return updated
