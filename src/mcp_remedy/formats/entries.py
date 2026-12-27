"""Normalize client-native configuration fields and encode new server entries."""

from __future__ import annotations

from typing import Any

from ..models import ConfigFormat, ServerSpec, Transport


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


def _root_key(doc: dict[str, Any], fmt: ConfigFormat) -> str:
    if fmt == "json_zed_context_servers":
        return "context_servers"
    first, fallback = (
        ("servers", "mcpServers") if fmt == "json_vscode_servers" else ("mcpServers", "servers")
    )
    return fallback if first not in doc and fallback in doc else first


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
