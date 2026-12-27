"""Parsers and writers for JSON/JSONC and Codex TOML MCP configurations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import jsonc
from .formats.entries import (
    ConfigError,
    _extract_servers_dict,
    _opencode_root,
    _parse_server_entry,
    _root_key,
    server_to_client_dict,
)
from .formats.toml import _render_toml, tomllib
from .formats.writer import _updated_document
from .jsonc import strip_jsonc
from .models import ClientConfig, ConfigFormat, ServerSpec
from .storage import create_backup, fingerprint, replace_file, validate_file_path

__all__ = [
    "create_backup",
    "load_client_config",
    "load_raw_document",
    "save_servers_to_config",
    "server_to_client_dict",
    "strip_jsonc",
]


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
