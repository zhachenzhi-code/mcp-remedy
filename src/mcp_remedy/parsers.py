"""Parsers and writers for JSON/JSONC and Codex TOML MCP configurations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import jsonc
from .clients import generic_profile, profile_for
from .formats.entries import (
    ConfigError,
    _bare_copilot,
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
    return _validate_document(data, fmt)


def _validate_document(data: dict[str, Any], fmt: ConfigFormat) -> dict[str, Any]:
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


def _nested_list(data: dict[str, Any], paths: tuple[tuple[str, ...], ...]) -> list[str] | None:
    """Return the first present string list along candidate nested keys, or None."""
    for keys in paths:
        node: Any = data
        found = True
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                found = False
                break
            node = node[key]
        if found and isinstance(node, list):
            return [item for item in node if isinstance(item, str)]
    return None


def load_client_config(cfg: ClientConfig) -> ClientConfig:
    """Keep a revision of the exact bytes used for planning writes."""
    cfg.revision = None
    cfg.servers = {}
    cfg.declared_inputs = frozenset()
    try:
        content = cfg.path.read_bytes()
        text = content.decode("utf-8-sig")
        if cfg.client_id == "custom" and cfg.config_format == "json_mcp_servers":
            data = jsonc.loads(text)
            if not isinstance(data, dict):
                raise ConfigError("Top-level configuration must be an object/table.")
            cfg.config_format = _custom_layout(data)
            cfg.profile = generic_profile(
                cfg.config_format, cfg.client_id, cfg.client_name, path=cfg.path
            )
            _validate_document(data, cfg.config_format)
        else:
            data = _parse_document(text, cfg.config_format)
        inputs_raw = data.get("inputs")
        if isinstance(inputs_raw, list):
            cfg.declared_inputs = frozenset(
                item["id"].strip()
                for item in inputs_raw
                if isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and item["id"].strip()
            )
        if cfg.project_key is not None:
            projects = data.get("projects")
            proj_entry = projects.get(cfg.project_key) if isinstance(projects, dict) else None
            if not isinstance(proj_entry, dict):
                raw = {}
            else:
                raw_proj = proj_entry.get("mcpServers", {})
                if not isinstance(raw_proj, dict):
                    raise ConfigError(
                        "Project-local 'mcpServers' must be an object keyed by server name."
                    )
                raw = raw_proj
        else:
            raw = _extract_servers_dict(data, cfg.config_format)
        cfg.servers = {name: _parse_server_entry(name, entry) for name, entry in raw.items()}
        profile = profile_for(cfg)
        if profile.toggle.mode == "exclude_list":
            excluded = set(_nested_list(data, profile.toggle.exclude_paths) or ())
            allowed = _nested_list(data, profile.toggle.allow_paths)
            allowed_set = set(allowed) if allowed is not None else None
            for name, spec in cfg.servers.items():
                if name in excluded or (allowed_set is not None and name not in allowed_set):
                    spec.disabled = True
        cfg.revision = fingerprint(content)
        cfg.parse_error = None
    except PermissionError as exc:
        cfg.parse_error = f"Permission denied reading {cfg.path.name}: {exc}"
    except (ValueError, OSError, RecursionError, OverflowError) as exc:
        cfg.parse_error = f"Failed to parse {cfg.path.name}: {exc}"
    return cfg


def _custom_layout(data: dict[str, Any]) -> ConfigFormat:
    """Recognize standalone copies whose filenames don't identify the client."""
    # Continue profiles still have a list after the last entry is removed.
    # A bare empty list without any client context is ambiguous, keep rejecting it.
    if isinstance(data.get("mcpServers"), list) and (data["mcpServers"] or len(data) > 1):
        return "json_continue_mcp"
    if "mcpServers" in data:
        return "json_mcp_servers"
    if "servers" in data:
        return "json_vscode_servers"
    if "context_servers" in data:
        return "json_zed_context_servers"
    if (
        isinstance(data.get("experimental"), dict)
        and "modelContextProtocolServers" in data["experimental"]
    ):
        return "json_continue_mcp"
    if "mcp" in data:
        return "json_opencode"
    if _bare_copilot(data):
        return "json_copilot"
    return "json_mcp_servers"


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
    toggle: bool = False,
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
    updated = _updated_document(doc, fmt, servers, changes, fixing, toggle=toggle)
    if previous is not None and doc == updated:
        return None
    if fmt == "toml_codex":
        rendered = _render_toml(text, doc.get("mcp_servers", {}), updated["mcp_servers"])
    else:
        rendered = jsonc.patch(text, doc, updated)
    checked = _parse_document(rendered, fmt)
    if fmt == "toml_codex" and not updated["mcp_servers"]:
        checked.setdefault("mcp_servers", {})
    if checked != updated:
        raise ConfigError(f"Cannot safely preserve this document layout: {path}")
    if dry_run:
        return None
    encoding = "utf-8-sig" if (previous or b"").startswith(b"\xef\xbb\xbf") else "utf-8"
    return replace_file(path, rendered.encode(encoding), previous=previous, backup=backup)
