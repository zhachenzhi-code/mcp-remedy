"""Apply targeted edits to client-native configuration documents."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..clients import Toggle
from ..field_fixes import FLAGS, OPTIONAL
from ..models import ConfigFormat, ServerSpec, Transport
from .entries import (
    _bare_copilot,
    _opencode_entry,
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


def _toggle(entry: dict, disabled: bool, *, positive: bool) -> dict:
    """Only touch flags, including legacy flags in a Continue transport."""
    if not isinstance(entry, dict) or not entry:
        raise ValueError("Invalid server entry.")
    updated = deepcopy(entry)
    locations = [updated]
    if isinstance(updated.get("transport"), dict):
        locations.append(updated["transport"])
    found = False
    for obj in locations:
        for key in ("enabled", "disabled"):
            if key in obj:
                obj[key] = not disabled if key == "enabled" else disabled
                found = True
    if not found:
        if positive:
            updated["enabled"] = not disabled
        else:
            updated["disabled"] = disabled
    return updated


def _clear_entry_disabled_flags(entry: dict) -> dict:
    """Ensure no stale entry-level disabled flag contradicts an exclude-list enable."""
    updated = deepcopy(entry)
    locations = [updated]
    if isinstance(updated.get("transport"), dict):
        locations.append(updated["transport"])
    for obj in locations:
        if obj.get("disabled") is True:
            obj["disabled"] = False
        if obj.get("enabled") is False:
            obj["enabled"] = True
    return updated


def _set_transport_field(
    obj: dict[str, Any], fmt: ConfigFormat, transport: Transport, *, explicit: bool
) -> None:
    if fmt == "json_opencode":
        obj["type"] = "local" if transport == "stdio" else "remote"
        return
    if fmt == "json_continue_mcp":
        if "type" in obj or explicit:
            obj["type"] = (
                "stdio"
                if transport == "stdio"
                else ("sse" if transport == "sse" else "streamable-http")
            )
        return
    if fmt == "json_copilot":
        if "type" in obj or explicit:
            obj["type"] = "local" if transport == "stdio" else transport
        return
    if fmt == "json_vscode_servers":
        if "type" in obj or explicit:
            obj["type"] = transport
        return
    if fmt == "toml_codex":
        if "type" in obj:
            if transport == "stdio":
                obj.pop("type", None)
            else:
                obj["type"] = transport
        return
    if explicit or "type" in obj or "transport" in obj:
        key = "transport" if "transport" in obj and "type" not in obj else "type"
        obj[key] = transport


def patch_native_entry(
    entry: dict[str, Any],
    name: str,
    fmt: ConfigFormat,
    *,
    command: str | None = None,
    clear_command: bool = False,
    new_args: list[str] | None = None,
    new_env: dict[str, str] | None = None,
    unset_env_keys: tuple[str, ...] = (),
    url: str | None = None,
    clear_url: bool = False,
    new_headers: dict[str, str] | None = None,
    cwd: str | None = None,
    clear_cwd: bool = False,
    transport: Transport | None = None,
) -> tuple[dict[str, Any], ServerSpec]:
    """Patch one client-native entry in place without dropping client-specific keys."""
    if not isinstance(entry, dict) or not entry:
        raise ValueError("Invalid server entry.")
    updated = deepcopy(entry)

    if fmt == "json_opencode":
        before = _parse_server_entry(name, _opencode_entry(updated))
        if clear_command:
            updated.pop("command", None)
        elif command is not None or new_args is not None:
            cmd = command if command is not None else before.command
            if not cmd:
                raise ValueError("Cannot set arguments without a command.")
            argv = list(before.args) if new_args is None else list(new_args)
            updated["command"] = [cmd, *argv]
        if new_env is not None:
            if new_env:
                updated["environment"] = dict(new_env)
            else:
                updated.pop("environment", None)
                updated.pop("env", None)
        if clear_url:
            updated.pop("url", None)
        elif url is not None:
            updated["url"] = url
        if new_headers is not None:
            if new_headers:
                updated["headers"] = dict(new_headers)
            else:
                updated.pop("headers", None)
        if clear_cwd:
            updated.pop("cwd", None)
        elif cwd is not None:
            updated["cwd"] = cwd
        final_cmd = updated.get("command")
        final_url = updated.get("url")
        if final_cmd and final_url:
            raise ValueError(
                "A server cannot define both command and url. "
                "Use --clear-command or --clear-url when switching transport."
            )
        inferred: Transport = (
            transport
            if transport is not None
            else ("stdio" if final_cmd else ("http" if final_url else before.transport))
        )
        _set_transport_field(updated, fmt, inferred, explicit=True)
        parsed = _parse_server_entry(name, _opencode_entry(updated))
        return updated, parsed

    obj = updated["transport"] if isinstance(updated.get("transport"), dict) else updated
    before = _parse_server_entry(name, obj)
    nested_cmd = isinstance(obj.get("command"), dict)
    cmd_container = obj["command"] if nested_cmd else obj

    if clear_command:
        if nested_cmd:
            obj.pop("command", None)
            nested_cmd = False
            cmd_container = obj
        else:
            obj.pop("command", None)
        obj.pop("args", None)
    elif command is not None:
        if nested_cmd:
            cmd_container["path" if "path" in cmd_container else "command"] = command
        else:
            obj["command"] = command

    if new_args is not None and not clear_command:
        args_target = obj if ("args" in obj or not nested_cmd) else cmd_container
        if new_args:
            args_target["args"] = list(new_args)
        else:
            args_target.pop("args", None)

    if new_env is not None:
        env_target = obj if ("env" in obj or not nested_cmd) else cmd_container
        if new_env:
            env_target["env"] = dict(new_env)
        else:
            env_target.pop("env", None)
        if fmt == "toml_codex" and unset_env_keys and isinstance(obj.get("env_vars"), list):
            remaining = [
                v for v in obj["env_vars"] if not (isinstance(v, str) and v in unset_env_keys)
            ]
            if remaining:
                obj["env_vars"] = remaining
            else:
                obj.pop("env_vars", None)

    url_key = next((k for k in ("url", "serverUrl", "httpUrl") if k in obj), "url")
    if clear_url:
        for k in ("url", "serverUrl", "httpUrl"):
            obj.pop(k, None)
    elif url is not None:
        obj[url_key] = url

    if new_headers is not None:
        header_key = (
            "http_headers"
            if fmt == "toml_codex" and "headers" not in obj
            else ("http_headers" if "http_headers" in obj else "headers")
        )
        if new_headers:
            obj[header_key] = dict(new_headers)
        else:
            obj.pop(header_key, None)

    if clear_cwd:
        obj.pop("cwd", None)
    elif cwd is not None:
        obj["cwd"] = cwd

    has_cmd = bool(obj.get("command"))
    has_url = any(obj.get(k) for k in ("url", "serverUrl", "httpUrl"))
    if has_cmd and has_url:
        raise ValueError(
            "A server cannot define both command and url. "
            "Use --clear-command or --clear-url when switching transport."
        )
    if transport is not None or clear_command or clear_url:
        inferred = (
            transport
            if transport is not None
            else (
                "stdio"
                if has_cmd
                else (
                    "sse"
                    if has_url and "/sse" in str(obj.get(url_key, "")).lower()
                    else ("http" if has_url else before.transport)
                )
            )
        )
        _set_transport_field(obj, fmt, inferred, explicit=transport is not None)

    parsed = _parse_server_entry(name, obj)
    if updated is not obj:
        for flag in ("enabled", "disabled"):
            if flag in updated and isinstance(updated[flag], bool):
                parsed.disabled = (
                    updated[flag] if flag == "disabled" else not updated[flag]
                )
    return updated, parsed


def _get_nested(doc: dict[str, Any], keys: tuple[str, ...]) -> tuple[dict[str, Any], str] | None:
    node: Any = doc
    for key in keys[:-1]:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    if isinstance(node, dict) and keys[-1] in node:
        return node, keys[-1]
    return None


def _ensure_nested_list(doc: dict[str, Any], keys: tuple[str, ...]) -> list[Any]:
    node = doc
    for key in keys[:-1]:
        child = node.get(key)
        if child is None:
            child = {}
            node[key] = child
        elif not isinstance(child, dict):
            raise ValueError(f"Expected '{key}' to be an object.")
        node = child
    existing = node.get(keys[-1])
    if existing is None:
        existing = []
        node[keys[-1]] = existing
    elif not isinstance(existing, list):
        raise ValueError(f"Expected '{'.'.join(keys)}' to be a list.")
    return existing


def apply_exclude_list_toggle(
    doc: dict[str, Any], toggle: Toggle, name: str, *, disabled: bool
) -> dict[str, Any]:
    """Update a client's document-level exclude/allow lists (e.g. Gemini CLI mcp.excluded)."""
    updated = deepcopy(doc)
    if disabled:
        target_path = next(
            (p for p in toggle.exclude_paths if _get_nested(updated, p) is not None),
            toggle.exclude_paths[0],
        )
        items = _ensure_nested_list(updated, target_path)
        if name not in items:
            items.append(name)
    else:
        for path in toggle.exclude_paths:
            located = _get_nested(updated, path)
            if located is not None:
                parent, key = located
                if isinstance(parent[key], list):
                    parent[key] = [item for item in parent[key] if item != name]
        for path in toggle.allow_paths:
            located = _get_nested(updated, path)
            if located is not None:
                parent, key = located
                if isinstance(parent[key], list) and name not in parent[key]:
                    parent[key].append(name)
    return updated


def cleanup_exclude_lists(doc: dict[str, Any], toggle: Toggle, name: str) -> dict[str, Any]:
    """Drop a removed server name from document-level exclude/allow lists."""
    updated = deepcopy(doc)
    for path in (*toggle.exclude_paths, *toggle.allow_paths):
        located = _get_nested(updated, path)
        if located is not None:
            parent, key = located
            if isinstance(parent[key], list):
                parent[key] = [item for item in parent[key] if item != name]
    return updated


def document_entries(
    doc: dict[str, Any], fmt: ConfigFormat
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Extract mutable native entry mapping plus layout metadata for lossless writeback."""
    updated = deepcopy(doc)
    if fmt == "json_opencode":
        entries, legacy = _opencode_root(updated)
        return dict(entries), {"kind": "opencode", "doc": updated, "legacy": legacy}
    bare = fmt == "json_copilot" and _bare_copilot(updated)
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
    old = updated if bare else parent.get(key, [] if is_continue else {})
    is_list = isinstance(old, list)
    if is_list:
        existing = {
            str(item.get("name") or f"server-{idx + 1}"): item for idx, item in enumerate(old)
        }
    else:
        existing = dict(old)
    return existing, {
        "kind": "standard",
        "doc": updated,
        "bare": bare,
        "parent": parent,
        "key": key,
        "is_list": is_list,
        "is_continue": is_continue,
    }


def commit_entries(entries: dict[str, dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    """Place updated native entries back into their exact document container."""
    if meta["kind"] == "opencode":
        doc = meta["doc"]
        if meta["legacy"]:
            doc["mcp"] = entries
        else:
            doc.setdefault("mcp", {})["servers"] = entries
        return doc
    if meta["bare"]:
        return entries
    meta["parent"][meta["key"]] = list(entries.values()) if meta["is_list"] else entries
    return meta["doc"]


def build_native_entry(
    spec: ServerSpec, fmt: ConfigFormat, existing: dict[str, Any], meta: dict[str, Any]
) -> dict[str, Any]:
    """Encode a brand-new or replaced ServerSpec in the layout's native style."""
    if meta["kind"] == "opencode":
        entry = server_to_client_dict(spec, fmt)
        if meta["legacy"] and entry.pop("disabled", False):
            entry["enabled"] = False
        return entry
    native: ConfigFormat = (
        "json_mcp_servers" if meta["is_continue"] and not meta["is_list"] else fmt
    )
    if (
        native == "json_zed_context_servers"
        and spec.transport == "stdio"
        and not any(
            isinstance(v, dict) and isinstance(v.get("command"), dict) for v in existing.values()
        )
    ):
        entry = _native_entry(spec, "json_mcp_servers")
        if entry.pop("disabled", False):
            entry["enabled"] = False
        return entry
    return _native_entry(spec, native)


def _updated_document(
    doc: dict[str, Any],
    fmt: ConfigFormat,
    servers: dict[str, ServerSpec],
    changes: set[str] | None,
    fixing: bool,
    *,
    toggle: bool = False,
) -> dict[str, Any]:
    existing, meta = document_entries(doc, fmt)
    result: dict[str, dict[str, Any]] = {}
    for name, spec in servers.items():
        if changes is not None and name not in changes:
            result[name] = existing[name]
        elif toggle:
            positive = (
                meta["legacy"]
                if meta["kind"] == "opencode"
                else fmt in ("toml_codex", "json_zed_context_servers")
            )
            result[name] = _toggle(existing[name], spec.disabled, positive=positive)
        elif fixing:
            if meta["kind"] == "opencode":
                entry = deepcopy(existing[name])
                _apply_fields(entry, entry, spec, opencode=True)
                if "environment" in entry and spec.env != entry["environment"]:
                    entry["environment"] = dict(spec.env)
                if spec.command:
                    entry["command"] = [spec.command, *spec.args]
                elif spec.url:
                    entry["url"] = spec.url
                result[name] = entry
            else:
                result[name] = _fixed_entry(existing[name], spec)
        else:
            if (
                meta["kind"] == "standard"
                and fmt == "json_zed_context_servers"
                and changes is None
            ):
                # Explicit full rewrite (save_servers_to_config without changes) keeps legacy nested form.
                result[name] = _native_entry(spec, fmt)
            else:
                result[name] = build_native_entry(spec, fmt, existing, meta)
    return commit_entries(result, meta)
