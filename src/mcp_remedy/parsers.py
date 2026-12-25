"""Parsers and writers for JSON/JSONC and Codex TOML MCP configurations."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import ClientConfig, ConfigFormat, ServerSpec, Transport

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]


def strip_jsonc(text: str) -> str:
    """Strip // comments, /* */ comments, and trailing commas from JSONC text."""
    result: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False

    while i < n:
        ch = text[i]
        if in_string:
            result.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            result.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue

        result.append(ch)
        i += 1

    cleaned = "".join(result)
    # Remove trailing commas before } or ] outside strings
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    return cleaned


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

    transport = _infer_transport(entry)
    command = entry.get("command")
    if command is not None:
        command = str(command)

    raw_args = entry.get("args", [])
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []

    raw_env = entry.get("env", {})
    env = (
        {str(k): str(v) for k, v in raw_env.items()}
        if isinstance(raw_env, dict)
        else {}
    )

    url = entry.get("url") or entry.get("serverUrl") or entry.get("httpUrl")
    if url is not None:
        url = str(url)

    raw_headers = entry.get("headers") or entry.get("http_headers") or {}
    headers = (
        {str(k): str(v) for k, v in raw_headers.items()}
        if isinstance(raw_headers, dict)
        else {}
    )

    cwd = entry.get("cwd")
    if cwd is not None:
        cwd = str(cwd)

    disabled = bool(entry.get("disabled", False))
    if "enabled" in entry and entry["enabled"] is False:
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


def _extract_servers_dict(data: dict[str, Any], fmt: ConfigFormat) -> dict[str, Any]:
    if fmt == "toml_codex":
        val = data.get("mcp_servers", {})
        return val if isinstance(val, dict) else {}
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


def load_raw_document(path: Path, fmt: ConfigFormat) -> dict[str, Any]:
    """Load raw document dict from JSON/JSONC or TOML file."""
    text = path.read_text(encoding="utf-8-sig")
    if fmt == "toml_codex":
        data = tomllib.loads(text)
    else:
        stripped = strip_jsonc(text).strip()
        data = json.loads(stripped) if stripped else {}
    if not isinstance(data, dict):
        raise ValueError("Top-level configuration must be an object/table.")
    return data


def load_client_config(cfg: ClientConfig) -> ClientConfig:
    """Populate `cfg.servers` or `cfg.parse_error` by reading `cfg.path`."""
    try:
        data = load_raw_document(cfg.path, cfg.config_format)
    except PermissionError as exc:
        cfg.parse_error = f"Permission denied reading {cfg.path.name}: {exc}"
        cfg.servers = {}
        return cfg
    except Exception as exc:
        cfg.parse_error = f"Failed to parse {cfg.path.name}: {exc}"
        cfg.servers = {}
        return cfg

    raw_servers = _extract_servers_dict(data, cfg.config_format)
    servers: dict[str, ServerSpec] = {}
    for name, entry in raw_servers.items():
        servers[str(name)] = _parse_server_entry(str(name), entry)

    cfg.servers = servers
    cfg.parse_error = None
    return cfg


def create_backup(path: Path) -> Path | None:
    """Create a timestamped backup copy beside `path` if it exists."""
    if not path.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak.{stamp}")
    counter = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.bak.{stamp}.{counter}")
        counter += 1
    shutil.copy2(path, backup)
    return backup


def server_to_client_dict(spec: ServerSpec, fmt: ConfigFormat) -> dict[str, Any]:
    """Convert normalized ServerSpec into client-native dict format."""
    out: dict[str, Any] = {}
    if spec.transport == "stdio" or spec.command:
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
        if fmt == "json_vscode_servers":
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
            f"{_toml_quote_key(str(k))} = {_toml_format_value(v)}"
            for k, v in value.items()
        ]
        return "{ " + ", ".join(items) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def _render_codex_toml_blocks(servers: dict[str, ServerSpec]) -> str:
    lines: list[str] = []
    for name, spec in servers.items():
        data = server_to_client_dict(spec, "toml_codex")
        table_key = _toml_quote_key(name)
        lines.append(f"[mcp_servers.{table_key}]")
        env_table = data.pop("env", None)
        headers_table = data.pop("headers", None)
        for k, v in data.items():
            lines.append(f"{_toml_quote_key(k)} = {_toml_format_value(v)}")
        if isinstance(env_table, dict) and env_table:
            lines.append("")
            lines.append(f"[mcp_servers.{table_key}.env]")
            for ek, ev in env_table.items():
                lines.append(f"{_toml_quote_key(ek)} = {_toml_format_value(ev)}")
        if isinstance(headers_table, dict) and headers_table:
            lines.append("")
            lines.append(f"[mcp_servers.{table_key}.http_headers]")
            for hk, hv in headers_table.items():
                lines.append(f"{_toml_quote_key(hk)} = {_toml_format_value(hv)}")
        lines.append("")
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def _strip_existing_mcp_servers_toml(text: str) -> str:
    """Remove existing [mcp_servers...] sections from TOML while keeping other settings."""
    out_lines: list[str] = []
    skipping = False
    section_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
    for line in text.splitlines():
        m = section_re.match(line)
        if m:
            header = m.group(1).strip()
            if header == "mcp_servers" or header.startswith("mcp_servers."):
                skipping = True
                continue
            skipping = False
        if not skipping:
            out_lines.append(line)
    return "\n".join(out_lines).rstrip()


def save_servers_to_config(
    path: Path,
    fmt: ConfigFormat,
    servers: dict[str, ServerSpec],
    *,
    backup: bool = True,
) -> Path | None:
    """Write `servers` back into `path` preserving unrelated top-level keys."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = create_backup(path) if backup else None

    if fmt == "toml_codex":
        existing = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
        preserved = _strip_existing_mcp_servers_toml(existing)
        mcp_blocks = _render_codex_toml_blocks(servers)
        if preserved and mcp_blocks:
            final_text = preserved + "\n\n" + mcp_blocks
        elif mcp_blocks:
            final_text = mcp_blocks
        else:
            final_text = preserved + ("\n" if preserved else "")
        path.write_text(final_text, encoding="utf-8")
        return backup_path

    # JSON formats
    doc: dict[str, Any] = {}
    if path.is_file():
        doc = load_raw_document(path, fmt)

    root_key = "servers" if fmt == "json_vscode_servers" else "mcpServers"
    doc[root_key] = {
        name: server_to_client_dict(spec, fmt) for name, spec in servers.items()
    }
    path.write_text(
        json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return backup_path
