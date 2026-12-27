"""Parsers and writers for JSON/JSONC and Codex TOML MCP configurations."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import date, time
from pathlib import Path
from typing import Any

from . import jsonc
from .jsonc import strip_jsonc
from .models import ClientConfig, ConfigFormat, ServerSpec, Transport
from .storage import create_backup, fingerprint, replace_file, validate_file_path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

__all__ = [
    "create_backup",
    "load_client_config",
    "load_raw_document",
    "save_servers_to_config",
    "server_to_client_dict",
    "strip_jsonc",
]


class ConfigError(ValueError):
    """The file is readable but its schema is invalid."""


def _infer_transport(entry: dict[str, Any]) -> Transport:
    raw_type = str(entry.get("type") or entry.get("transport") or "").lower().strip()
    if raw_type in ("stdio",):
        return "stdio"
    if raw_type in ("sse",):
        return "sse"
    if raw_type in ("http", "streamable-http", "streamablehttp"):
        return "http"
    if entry.get("command"):
        return "stdio"
    url = entry.get("url") or entry.get("serverUrl") or entry.get("httpUrl")
    if isinstance(url, str) and url.strip():
        if "/sse" in url.lower():
            return "sse"
        return "http"
    return "unknown"


def _parse_server_entry(name: str, entry: Any) -> ServerSpec:
    if not isinstance(entry, dict):
        return ServerSpec(name=name, transport="unknown", raw={"_invalid": entry})

    # Normalize Zed's nested command object: {"command": {"path": "...", "args": [...], "env": {...}}}
    normalized = dict(entry)
    if isinstance(entry.get("command"), dict):
        cmd_obj = entry["command"]
        normalized["command"] = cmd_obj.get("path") or cmd_obj.get("command")
        if "args" in cmd_obj and "args" not in normalized:
            normalized["args"] = cmd_obj["args"]
        if "env" in cmd_obj and "env" not in normalized:
            normalized["env"] = cmd_obj["env"]

    transport = _infer_transport(normalized)
    command = normalized.get("command")
    if command is not None:
        command = str(command)

    raw_args = normalized.get("args", [])
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []

    raw_env = normalized.get("env", {})
    env = {str(k): str(v) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}

    url = normalized.get("url") or normalized.get("serverUrl") or normalized.get("httpUrl")
    if url is not None:
        url = str(url)

    raw_headers = normalized.get("headers") or normalized.get("http_headers") or {}
    headers = (
        {str(k): str(v) for k, v in raw_headers.items()}
        if isinstance(raw_headers, dict)
        else {}
    )

    cwd = normalized.get("cwd")
    if cwd is not None:
        cwd = str(cwd)

    disabled = bool(normalized.get("disabled", False))
    if "enabled" in normalized and normalized["enabled"] is False:
        disabled = True

    return ServerSpec(
        name=name,
        transport=transport,
        command=command,
        args=args,
        env=env,
        url=url,
        headers=headers,
        cwd=cwd,
        disabled=disabled,
        raw=dict(entry),
    )


def _opencode_root(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Current mcp.servers and older mcp.<name> have different enable flags."""
    mcp = data.get("mcp", {})
    if not isinstance(mcp, dict):
        raise ConfigError("OpenCode mcp must be an object.")
    if "servers" in mcp:
        if not isinstance(mcp["servers"], dict):
            raise ConfigError("OpenCode mcp.servers must be an object.")
        return mcp["servers"], False
    legacy = any(
        isinstance(item, dict) and ("type" in item or "enabled" in item)
        for item in mcp.values()
    )
    return (mcp if legacy else {}), legacy


def _opencode_entry(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return entry
    normalized = dict(entry)
    if entry.get("type") == "local":
        command = entry.get("command")
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(x, str) for x in command)
        ):
            return {"_invalid": entry}
        normalized.update(
            command=command[0], args=command[1:], env=entry.get("environment", {}), type="stdio"
        )
    elif entry.get("type") == "remote":
        normalized["type"] = "http"
    elif not (entry.get("disabled") or entry.get("enabled") is False):
        return {"_invalid": entry}
    return normalized


def _bare_copilot(data: dict[str, Any]) -> bool:
    return (
        bool(data)
        and "mcpServers" not in data
        and "servers" not in data
        and all(isinstance(v, dict) and ("command" in v or "url" in v) for v in data.values())
    )


def _extract_servers_dict(data: dict[str, Any], fmt: ConfigFormat) -> dict[str, Any]:
    if fmt == "json_opencode":
        entries, _ = _opencode_root(data)
        return {name: _opencode_entry(entry) for name, entry in entries.items()}
    if fmt == "json_copilot" and _bare_copilot(data):
        return data
    if fmt == "toml_codex":
        val = data.get("mcp_servers", {})
        return val if isinstance(val, dict) else {}
    if fmt == "json_zed_context_servers":
        val = data.get("context_servers", {})
        return val if isinstance(val, dict) else {}
    if fmt == "json_continue_mcp":
        # Continue supports experimental.modelContextProtocolServers (list) or mcpServers (list/dict)
        candidates = data.get("mcpServers")
        if candidates is None and isinstance(data.get("experimental"), dict):
            candidates = data["experimental"].get("modelContextProtocolServers")
        if isinstance(candidates, dict):
            return candidates
        if isinstance(candidates, list):
            out: dict[str, Any] = {}
            for idx, item in enumerate(candidates):
                if not isinstance(item, dict):
                    raise ConfigError("Continue server entries must be objects.")
                srv_name = str(item.get("name") or f"server-{idx + 1}")
                if srv_name in out:
                    raise ConfigError("Duplicate Continue server name.")
                if isinstance(item.get("transport"), dict):
                    merged = dict(item["transport"])
                    for key in ("enabled", "disabled"):
                        if key in item:
                            merged[key] = item[key]
                    if "name" in item:
                        merged["name"] = item["name"]
                    out[srv_name] = merged
                else:
                    out[srv_name] = item
            return out
        return {}
    if fmt == "json_vscode_servers":
        if isinstance(data.get("servers"), dict):
            return data["servers"]
        if isinstance(data.get("mcpServers"), dict):
            return data["mcpServers"]
        return {}
    # Standard JSON mcpServers (also fallback to servers if present)
    if isinstance(data.get("mcpServers"), dict):
        return data["mcpServers"]
    if isinstance(data.get("servers"), dict):
        return data["servers"]
    return {}


def _parse_document(text: str, fmt: ConfigFormat) -> dict[str, Any]:
    data = tomllib.loads(text) if fmt == "toml_codex" else jsonc.loads(text)
    if not isinstance(data, dict):
        raise ConfigError("Top-level configuration must be an object/table.")
    if fmt == "json_opencode":
        _opencode_root(data)
        return data
    if fmt == "toml_codex":
        key = "mcp_servers"
    elif fmt == "json_zed_context_servers":
        key = "context_servers"
    elif fmt == "json_continue_mcp":
        exp = data.get("experimental", {})
        if "mcpServers" in data:
            if not isinstance(data["mcpServers"], (dict, list)):
                raise ConfigError("Continue mcpServers must be a list or object.")
        elif not isinstance(exp, dict) or not isinstance(
            exp.get("modelContextProtocolServers", []), (list, dict)
        ):
            raise ConfigError("Invalid Continue experimental server collection.")
        return data
    else:
        key = _root_key(data, fmt)
    if not isinstance(data.get(key, {}), dict):
        raise ConfigError(f"'{key}' must be an object/table keyed by server name.")
    return data


def _root_key(doc: dict[str, Any], fmt: ConfigFormat) -> str:
    if fmt == "json_zed_context_servers":
        return "context_servers"
    first, fallback = (
        ("servers", "mcpServers") if fmt == "json_vscode_servers" else ("mcpServers", "servers")
    )
    return fallback if first not in doc and fallback in doc else first


def load_raw_document(path: Path, fmt: ConfigFormat) -> dict[str, Any]:
    return _parse_document(path.read_bytes().decode("utf-8-sig"), fmt)


def load_client_config(cfg: ClientConfig) -> ClientConfig:
    """Keep a revision of the exact bytes used for planning writes."""
    cfg.revision = None
    cfg.servers = {}
    try:
        content = cfg.path.read_bytes()
        data = _parse_document(content.decode("utf-8-sig"), cfg.config_format)
        raw = _extract_servers_dict(data, cfg.config_format)
        cfg.servers = {name: _parse_server_entry(name, entry) for name, entry in raw.items()}
        cfg.revision = fingerprint(content)
        cfg.parse_error = None
    except PermissionError as exc:
        cfg.parse_error = f"Permission denied reading {cfg.path.name}: {exc}"
    except (ValueError, OSError, RecursionError, OverflowError) as exc:
        cfg.parse_error = f"Failed to parse {cfg.path.name}: {exc}"
    return cfg


def server_to_client_dict(spec: ServerSpec, fmt: ConfigFormat) -> dict[str, Any]:
    """Convert normalized ServerSpec into client-native dict format."""
    if fmt == "json_opencode":
        if spec.transport == "stdio":
            out = {"type": "local", "command": [spec.command, *spec.args]}
            if spec.env:
                out["environment"] = dict(spec.env)
            if spec.cwd:
                out["cwd"] = spec.cwd
        else:
            out = {"type": "remote", "url": spec.url}
            if spec.headers:
                out["headers"] = dict(spec.headers)
        if spec.disabled:
            out["disabled"] = True
        return out
    if fmt == "json_zed_context_servers":
        if spec.transport == "stdio" or spec.command:
            cmd_block: dict[str, Any] = {"path": spec.command or ""}
            if spec.args:
                cmd_block["args"] = list(spec.args)
            if spec.env:
                cmd_block["env"] = dict(spec.env)
            out: dict[str, Any] = {"source": "custom", "command": cmd_block}
            if spec.cwd:
                out["cwd"] = spec.cwd
            if spec.disabled:
                out["enabled"] = False
            return out
        out = {"source": "custom", "url": spec.url or ""}
        if spec.headers:
            out["headers"] = dict(spec.headers)
        if spec.disabled:
            out["enabled"] = False
        return out

    if fmt == "json_continue_mcp":
        transport_obj: dict[str, Any] = {}
        if spec.transport == "stdio" or spec.command:
            transport_obj["type"] = "stdio"
            if spec.command is not None:
                transport_obj["command"] = spec.command
            if spec.args:
                transport_obj["args"] = list(spec.args)
            if spec.env:
                transport_obj["env"] = dict(spec.env)
        else:
            transport_obj["type"] = "sse" if spec.transport == "sse" else "streamable-http"
            if spec.url is not None:
                transport_obj["url"] = spec.url
            if spec.headers:
                transport_obj["headers"] = dict(spec.headers)
        if spec.cwd:
            transport_obj["cwd"] = spec.cwd
        out = {"name": spec.name, "transport": transport_obj}
        if spec.disabled:
            out["disabled"] = True
        return out

    out = {}
    if spec.transport == "stdio" or spec.command:
        if fmt == "json_copilot":
            out["type"] = "local"
        if fmt == "json_vscode_servers":
            out["type"] = "stdio"
        if spec.command is not None:
            out["command"] = spec.command
        if spec.args:
            out["args"] = list(spec.args)
        if spec.env:
            out["env"] = dict(spec.env)
        if spec.cwd:
            out["cwd"] = spec.cwd
    else:
        if fmt in ("json_vscode_servers", "json_copilot") or (
            fmt == "json_mcp_servers" and spec.transport == "sse"
        ):
            out["type"] = "sse" if spec.transport == "sse" else "http"
        if spec.url is not None:
            out["url"] = spec.url
        if spec.headers:
            out["headers"] = dict(spec.headers)

    if spec.disabled:
        if fmt == "toml_codex":
            out["enabled"] = False
        else:
            out["disabled"] = True
    return out


def _toml_quote_key(key: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _toml_format_value(value: Any) -> str:
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_format_value(v) for v in value) + "]"
    if isinstance(value, dict):
        items = [
            f"{_toml_quote_key(str(k))} = {_toml_format_value(v)}" for k, v in value.items()
        ]
        return "{ " + ", ".join(items) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def _render_toml(text: str, old: dict[str, Any], entries: dict[str, Any]) -> str:
    """Leave unchanged tables intact. The caller verifies the entire document after editing."""
    changed = {key for key in old.keys() | entries.keys() if old.get(key) != entries.get(key)}
    lines: list[str] = []
    skip = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            try:
                section = tomllib.loads(stripped)
            except ValueError:
                pass
            else:
                root = section.get("mcp_servers")
                skip = isinstance(root, dict) and bool(changed.intersection(root))
        if not skip:
            lines.append(line)
    result = "".join(lines)
    eol = "\r\n" if "\r\n" in text else "\n"
    for name, entry in entries.items():
        if name not in changed:
            continue
        key = _toml_quote_key(name)
        block = [f"[mcp_servers.{key}]"]
        for k, v in entry.items():
            if k not in ("env", "http_headers") or not isinstance(v, dict):
                block.append(f"{_toml_quote_key(k)} = {_toml_format_value(v)}")
        for k in ("env", "http_headers"):
            if isinstance(entry.get(k), dict):
                block.extend(["", f"[mcp_servers.{key}.{k}]"])
                block.extend(
                    f"{_toml_quote_key(a)} = {_toml_format_value(b)}"
                    for a, b in entry[k].items()
                )
        if result and not result.endswith("\n"):
            result += eol
        result += (eol if result else "") + eol.join(block) + eol
    return result


def _fixed_entry(entry: dict[str, Any], spec: ServerSpec) -> dict[str, Any]:
    """Only modify the fields that fix actually changed, including nested legacy forms."""
    updated = deepcopy(entry)
    obj = updated["transport"] if isinstance(updated.get("transport"), dict) else updated
    before = _parse_server_entry(spec.name, obj)
    nested = isinstance(obj.get("command"), dict)
    command = obj["command"] if nested else obj
    if spec.command != before.command:
        command["path" if nested and "path" in command else "command"] = spec.command
    if spec.args != before.args:
        (obj if "args" in obj else command)["args"] = list(spec.args)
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


def save_servers_to_config(
    path: Path,
    fmt: ConfigFormat,
    servers: dict[str, ServerSpec],
    *,
    backup: bool = True,
    changes: set[str] | None = None,
    fixing: bool = False,
    revision: str | None = None,
    expect_missing: bool = False,
    dry_run: bool = False,
) -> Path | None:
    """Validate a staged edit against the full expected document before replacing a file."""
    validate_file_path(path)
    previous = path.read_bytes() if path.is_file() else None
    if (expect_missing and previous is not None) or (
        revision is not None and (previous is None or fingerprint(previous) != revision)
    ):
        raise ConfigError(f"Config changed after it was read. Review it and retry: {path}")
    text = (previous or b"").decode("utf-8-sig")
    doc = _parse_document(text, fmt)
    updated = _updated_document(doc, fmt, servers, changes, fixing)
    if previous is not None and doc == updated:
        return None
    if fmt == "toml_codex":
        rendered = _render_toml(text, doc.get("mcp_servers", {}), updated["mcp_servers"])
    else:
        rendered = jsonc.patch(text, doc, updated)
    if _parse_document(rendered, fmt) != updated:
        raise ConfigError(f"Cannot safely preserve this document layout: {path}")
    if dry_run:
        return None
    encoding = "utf-8-sig" if (previous or b"").startswith(b"\xef\xbb\xbf") else "utf-8"
    return replace_file(path, rendered.encode(encoding), previous=previous, backup=backup)
