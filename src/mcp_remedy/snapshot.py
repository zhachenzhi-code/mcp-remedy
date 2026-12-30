"""Redacted structural schema snapshots for safe issue reporting and fixture capture.

Every personal value, path, credential, server name, environment key and custom header
name is replaced with a deterministic structural token before output.
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PureWindowsPath
from typing import Any

from .clients import ClientProfile, profile_for
from .formats.entries import _bare_copilot, _opencode_root, _root_key
from .models import ClientConfig
from .parsers import load_raw_document
from .redaction import protected_values, scrub
from .storage import _publish_new, validate_file_path

SCHEMA_VERSION = 1

KNOWN_RUNNERS = frozenset(
    {
        "npx",
        "uvx",
        "uv",
        "node",
        "python",
        "python3",
        "docker",
        "podman",
        "cmd",
        "sh",
        "bash",
        "zsh",
        "pwsh",
        "powershell",
        "bunx",
        "bun",
        "pnpm",
        "pnpx",
        "yarn",
        "deno",
    }
)

KNOWN_SERVER_FIELDS = frozenset(
    {
        "command",
        "path",
        "args",
        "env",
        "environment",
        "env_vars",
        "url",
        "serverUrl",
        "httpUrl",
        "headers",
        "http_headers",
        "env_http_headers",
        "bearer_token_env_var",
        "cwd",
        "type",
        "transport",
        "disabled",
        "enabled",
        "name",
        "source",
        "timeout",
        "startup_timeout_sec",
        "tool_timeout_sec",
        "autoApprove",
        "alwaysAllow",
        "tools",
        "trust",
        "shell",
        "oauth",
        "required",
        "enabled_tools",
        "disabled_tools",
        "envFile",
    }
)

_ENV_BRACES = re.compile(r"^\$\{env:[A-Za-z_][A-Za-z0-9_]*\}$")
_ENV_BRACE_ONLY = re.compile(r"^\{env:[A-Za-z_][A-Za-z0-9_]*\}$")
_ENV_DOLLAR = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_SAFE_ENUM_VALUES = frozenset(
    {"stdio", "http", "sse", "streamable-http", "local", "remote", "custom"}
)


def _scalar_token(value: Any, *, field: str = "", profile: ClientProfile) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return "<int>"
    if isinstance(value, float):
        return "<float>"
    if not isinstance(value, str):
        return f"<{type(value).__name__}>"
    s = value.strip()
    if not s:
        return "<empty>"
    if field in ("type", "transport", "source") and s.lower() in _SAFE_ENUM_VALUES:
        return s.lower()
    if _ENV_BRACES.fullmatch(s):
        return "<env_ref:${env:...}>"
    if _ENV_BRACE_ONLY.fullmatch(s):
        return "<env_ref:{env:...}>"
    m = _ENV_DOLLAR.fullmatch(s)
    if m:
        return "<placeholder:${...}>" if profile.is_placeholder(m[1]) else "<env_ref:${...}>"
    lower = s.lower()
    if lower.startswith("https://"):
        return "<url:https>"
    if lower.startswith("http://"):
        return "<url:http>"
    if field in ("command", "path"):
        stem = re.sub(r"\.(exe|cmd|bat)$", "", PureWindowsPath(s.strip('"')).name.lower())
        if stem in KNOWN_RUNNERS:
            return f"<runner:{stem}>"
        if s.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:[/\\]", s):
            return "<path:abs>"
        return "<command>"
    if field == "arg":
        if s.startswith("--"):
            return "<flag:--...>"
        if s.startswith("-") and len(s) <= 4:
            return "<flag:-...>"
    if s.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:[/\\]", s):
        return "<path:abs>"
    if "/" in s or "\\" in s:
        return "<path:rel>"
    return "<string>"


def _scrub_entry(
    entry: Any,
    *,
    profile: ClientProfile,
    detected: set[str],
    depth: int = 0,
) -> Any:
    if depth > 6:
        return "<nested>"
    if not isinstance(entry, dict):
        return _scalar_token(entry, profile=profile)
    out: dict[str, Any] = {}
    for key, value in entry.items():
        detected.add(key)
        if key in ("env", "environment"):
            if isinstance(value, dict):
                out[key] = {
                    f"ENV_{i + 1}": _scalar_token(v, profile=profile)
                    for i, v in enumerate(value.values())
                }
            else:
                out[key] = _scalar_token(value, profile=profile)
        elif key in ("headers", "http_headers", "env_http_headers"):
            if isinstance(value, dict):
                out[key] = {
                    f"HEADER_{i + 1}": (
                        "<env_name>"
                        if key == "env_http_headers" and isinstance(v, str)
                        else _scalar_token(v, profile=profile)
                    )
                    for i, v in enumerate(value.values())
                }
            else:
                out[key] = _scalar_token(value, profile=profile)
        elif key == "command":
            if isinstance(value, list):
                out[key] = [
                    _scalar_token(
                        item, field="command" if idx == 0 else "arg", profile=profile
                    )
                    for idx, item in enumerate(value[:8])
                ]
            elif isinstance(value, dict):
                out[key] = _scrub_entry(
                    value, profile=profile, detected=detected, depth=depth + 1
                )
            else:
                out[key] = _scalar_token(value, field="command", profile=profile)
        elif key == "transport" and isinstance(value, dict):
            out[key] = _scrub_entry(
                value, profile=profile, detected=detected, depth=depth + 1
            )
        elif key == "args" and isinstance(value, list):
            out[key] = [
                _scalar_token(item, field="arg", profile=profile) for item in value[:8]
            ]
        elif key == "bearer_token_env_var" and isinstance(value, str):
            out[key] = "<env_name>"
        elif key == "env_vars" and isinstance(value, list):
            out[key] = ["<env_name>" for _ in value[:8]]
        elif key == "name" and isinstance(value, str):
            out[key] = "<server_name>"
        elif isinstance(value, dict):
            out[key] = {
                k: _scalar_token(v, profile=profile)
                if not isinstance(v, (dict, list))
                else f"<{type(v).__name__}>"
                for k, v in list(value.items())[:16]
            }
        elif isinstance(value, list):
            out[key] = [_scalar_token(item, profile=profile) for item in value[:8]]
        else:
            out[key] = _scalar_token(value, field=key, profile=profile)
    return out


def _shape_of_other(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return "<int>"
    if isinstance(value, float):
        return "<float>"
    if isinstance(value, str):
        return "<string>"
    if isinstance(value, list):
        return "<array>"
    if isinstance(value, dict):
        return "<object>"
    return f"<{type(value).__name__}>"


def _anonymize_name_list(items: Any, name_map: dict[str, str]) -> Any:
    if not isinstance(items, list):
        return _shape_of_other(items)
    out = []
    extra = 0
    for item in items:
        if isinstance(item, str):
            if item in name_map:
                out.append(name_map[item])
            else:
                extra += 1
                out.append(f"other_{extra}")
        else:
            out.append(_shape_of_other(item))
    return out


def _scrub_document(
    doc: dict[str, Any], cfg: ClientConfig, profile: ClientProfile
) -> tuple[dict[str, Any], list[str], list[str]]:
    fmt = cfg.config_format
    detected: set[str] = set()
    name_map: dict[str, str] = {}

    def anon(server_name: str) -> str:
        if server_name not in name_map:
            name_map[server_name] = f"server_{len(name_map) + 1}"
        return name_map[server_name]

    for name in sorted(cfg.servers):
        anon(name)

    if fmt == "json_copilot" and _bare_copilot(doc):
        structure = {
            anon(k): _scrub_entry(v, profile=profile, detected=detected)
            for k, v in doc.items()
        }
        return structure, sorted(detected), sorted(detected - KNOWN_SERVER_FIELDS)

    structure: dict[str, Any] = {}
    server_root_key = (
        "mcp_servers"
        if fmt == "toml_codex"
        else ("context_servers" if fmt == "json_zed_context_servers" else _root_key(doc, fmt))
    )

    for key, value in doc.items():
        if fmt == "json_opencode" and key == "mcp" and isinstance(value, dict):
            entries, legacy = _opencode_root(doc)
            scrubbed_entries = {
                anon(name): _scrub_entry(entry, profile=profile, detected=detected)
                for name, entry in entries.items()
            }
            if legacy:
                structure["mcp"] = scrubbed_entries
            else:
                mcp_obj: dict[str, Any] = {}
                for mk, mv in value.items():
                    if mk == "servers":
                        mcp_obj["servers"] = scrubbed_entries
                    else:
                        mcp_obj[mk] = _shape_of_other(mv)
                structure["mcp"] = mcp_obj
        elif fmt == "json_continue_mcp" and key == "mcpServers":
            if isinstance(value, list):
                structure[key] = [
                    {
                        **_scrub_entry(item, profile=profile, detected=detected),
                        **(
                            {"name": anon(str(item["name"]))}
                            if isinstance(item, dict) and isinstance(item.get("name"), str)
                            else {}
                        ),
                    }
                    if isinstance(item, dict)
                    else _shape_of_other(item)
                    for item in value
                ]
            elif isinstance(value, dict):
                structure[key] = {
                    anon(k): _scrub_entry(v, profile=profile, detected=detected)
                    for k, v in value.items()
                }
            else:
                structure[key] = _shape_of_other(value)
        elif (
            fmt == "json_continue_mcp"
            and key == "experimental"
            and isinstance(value, dict)
            and "modelContextProtocolServers" in value
        ):
            exp_out: dict[str, Any] = {}
            for ek, ev in value.items():
                if ek == "modelContextProtocolServers" and isinstance(ev, list):
                    exp_out[ek] = [
                        {
                            **_scrub_entry(item, profile=profile, detected=detected),
                            **(
                                {"name": anon(str(item["name"]))}
                                if isinstance(item, dict) and isinstance(item.get("name"), str)
                                else {}
                            ),
                        }
                        if isinstance(item, dict)
                        else _shape_of_other(item)
                        for item in ev
                    ]
                else:
                    exp_out[ek] = _shape_of_other(ev)
            structure["experimental"] = exp_out
        elif key == server_root_key and isinstance(value, dict):
            structure[key] = {
                anon(k): _scrub_entry(v, profile=profile, detected=detected)
                for k, v in value.items()
            }
        elif key == "mcp" and isinstance(value, dict):
            mcp_meta: dict[str, Any] = {}
            for mk, mv in value.items():
                if mk in ("excluded", "allowed"):
                    mcp_meta[mk] = _anonymize_name_list(mv, name_map)
                else:
                    mcp_meta[mk] = _shape_of_other(mv)
            structure["mcp"] = mcp_meta
        elif key in ("excludeMCPServers", "allowMCPServers"):
            structure[key] = _anonymize_name_list(value, name_map)
        elif key == "inputs" and isinstance(value, list):
            structure["inputs"] = [
                {
                    k: _scalar_token(v, profile=profile)
                    for k, v in item.items()
                    if isinstance(k, str)
                }
                if isinstance(item, dict)
                else _shape_of_other(item)
                for item in value[:8]
            ]
        else:
            structure[key] = _shape_of_other(value)

    return structure, sorted(detected), sorted(detected - KNOWN_SERVER_FIELDS)


def snapshot_config(cfg: ClientConfig) -> dict[str, Any]:
    """Build a fully anonymized structural schema snapshot for one ClientConfig."""
    profile = profile_for(cfg)
    base: dict[str, Any] = {
        "client_id": cfg.client_id,
        "client_name": cfg.client_name,
        "config_format": cfg.config_format,
        "scope": cfg.scope,
        "filename": cfg.path.name,
        "profile": {
            "toggle": profile.toggle.to_dict(),
            "env_style": profile.env_style,
        },
        "server_count": len(cfg.servers),
        "detected_server_fields": [],
        "unknown_server_fields": [],
        "structure": None,
        "parse_error": None,
    }
    if not cfg.exists or cfg.parse_error:
        base["parse_error"] = "Unreadable or missing configuration."
        return base
    doc = load_raw_document(cfg.path, cfg.config_format)
    structure, detected, unknown = _scrub_document(doc, cfg, profile)
    base["detected_server_fields"] = detected
    base["unknown_server_fields"] = unknown
    base["structure"] = structure
    return scrub(base, protected_values([cfg]))


def snapshot_configs(configs: list[ClientConfig]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "snapshots": [snapshot_config(cfg) for cfg in configs],
    }


def write_snapshot(configs: list[ClientConfig], output: Path) -> dict[str, Any]:
    validate_file_path(output)
    if output.suffix.lower() != ".json":
        raise ValueError("Schema snapshot output path must end in .json.")
    data = snapshot_configs(configs)
    output.parent.mkdir(parents=True, exist_ok=True)
    _publish_new(output, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return data
