"""Portable server profiles. Only normalized, explicitly allowed fields cross this boundary."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .endpoints import valid_http_url
from .jsonc import strict_loads
from .models import ClientConfig, ServerSpec, valid_server_name
from .redaction import SECRET_FLAG, SECRET_KEY, protected_values, scrub
from .storage import replace_file, validate_file_path
from .sync import selected_servers

SCHEMA_VERSION = 1
_VARIABLE = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
_REF = re.compile(r"\$\{([a-zA-Z_][a-zA-Z_0-9]*)\}")
_CLIENT_REF = re.compile(r"(?:\$\{env:|\{env:)([a-zA-Z_][a-zA-Z_0-9]*)\}")


def _placeholder(key: str) -> str:
    key = re.sub("[^a-zA-Z_0-9]", "_", key)
    if not _VARIABLE.fullmatch(key):
        key = "MCP_" + key
    return "${" + key + "}"


def _headers(spec: ServerSpec) -> dict[str, str]:
    """Convert Codex auth references without consulting the process environment."""
    headers = dict(spec.headers)
    refs = spec.raw.get("env_http_headers", {})
    for key, variable in refs.items():
        if not _VARIABLE.fullmatch(variable):
            raise ValueError("Invalid Codex header environment variable name.")
        headers[key] = _placeholder(variable)
    if "bearer_token_env_var" in spec.raw:
        variable = spec.raw["bearer_token_env_var"]
        if not isinstance(variable, str) or not _VARIABLE.fullmatch(variable):
            raise ValueError("Invalid Codex bearer token variable name.")
        headers["Authorization"] = "Bearer " + _placeholder(variable)
    return headers


def _portable(spec: ServerSpec, secrets: tuple[str, ...], include_secrets: bool) -> dict:
    prefix = spec.name.upper()
    # Renaming identifiers would silently change what the client launches or sends.
    if not include_secrets and any(
        scrub(key, secrets) != key for key in (spec.name, *spec.env, *spec.headers)
    ):
        raise ValueError(
            "A server or field name contains a credential. Rename it before export."
        )

    def safe(value: str, key: str, sensitive: bool = False) -> str:
        if _REF.fullmatch(value):
            return value
        reference = _CLIENT_REF.fullmatch(value)
        if reference:
            return _placeholder(reference[1])
        if include_secrets:
            return value
        if sensitive or scrub(value, secrets) != value:
            return _placeholder(key)
        return value

    entry: dict[str, Any] = {"transport": spec.transport, "disabled": spec.disabled}
    if spec.cwd:
        entry["cwd"] = safe(spec.cwd, prefix + "_CWD")
    if spec.transport == "stdio":
        entry["command"] = safe(spec.command or "", prefix + "_COMMAND")
        args = []
        for index, arg in enumerate(spec.args):
            key = f"{prefix}_ARG_{index + 1}"
            flag, sep, value = arg.partition("=")
            if index and SECRET_FLAG.fullmatch(spec.args[index - 1]):
                args.append(safe(arg, key, True))
            elif SECRET_FLAG.fullmatch(flag):
                args.append(flag + "=" + safe(value, key, True) if sep else flag)
            else:
                args.append(safe(arg, key))
        entry["args"] = args
        entry["env"] = {
            key: safe(value, key, bool(SECRET_KEY.search(key)))
            for key, value in spec.env.items()
        }
    else:
        # Replace the complete endpoint: even an unlabelled query or fragment can
        # carry a signed credential. Never reconstruct a URL with partial userinfo.
        url = spec.url or ""
        try:
            parts = urlsplit(url)
        except ValueError:
            raise ValueError("Invalid source URL.") from None
        entry["url"] = safe(
            url,
            prefix + "_URL",
            bool(parts.username is not None or parts.query or parts.fragment),
        )
        headers = _headers(spec)
        for key, value in headers.items():
            scheme = re.match(r"(?i)^(Bearer|Basic) ", value)
            lead = scheme.group() if scheme else ""
            headers[key] = lead + safe(
                value[len(lead) :],
                prefix + "_" + key.upper(),
                bool(lead or SECRET_KEY.search(key)),
            )
        entry["headers"] = headers
    return entry


def export_bundle(
    source: ClientConfig,
    output: Path,
    *,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
    include_disabled: bool = False,
    include_secrets: bool = False,
) -> dict:
    if not source.exists or source.parse_error:
        raise ValueError("Cannot export a missing or unreadable configuration.")
    validate_file_path(output)
    if output.suffix.lower() != ".json" or output.exists() or output.is_symlink():
        raise ValueError("Export requires a new .json file.")
    secrets = protected_values([source]) if not include_secrets else ()
    servers = {}
    for spec, reason in selected_servers(
        source, only=only, exclude=exclude, include_disabled=include_disabled
    ):
        if reason is None:
            entry = _portable(spec, secrets, include_secrets)
            _decode_server(spec.name, entry)
            servers[spec.name] = entry
    required = sorted(set(_REF.findall(json.dumps(servers))))
    data = {"schema_version": SCHEMA_VERSION, "required_env": required, "servers": servers}
    encoded = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()
    replace_file(output, encoded, previous=None, backup=False)
    return data


def _decode_server(name: str, entry: Any) -> ServerSpec:
    if not valid_server_name(name) or not isinstance(entry, dict):
        raise ValueError("Invalid bundle server entry.")
    transport = entry.get("transport")
    if transport not in ("stdio", "http", "sse"):
        raise ValueError("Unsupported bundle transport.")
    fields = {"command", "args", "env"} if transport == "stdio" else {"url", "headers"}
    endpoint = entry.get("command" if transport == "stdio" else "url")
    if (
        entry.keys() - fields - {"transport", "disabled", "cwd"}
        or not isinstance(endpoint, str)
        or not endpoint.strip()
        or ServerSpec(name, raw=entry).invalid_fields()
    ):
        raise ValueError("Invalid fields in bundle server definition.")
    spec = ServerSpec(name=name, **entry)
    strings = [
        endpoint,
        *spec.args,
        *spec.env,
        *spec.env.values(),
        *spec.headers,
        *spec.headers.values(),
    ]
    if spec.cwd is not None:
        if not spec.cwd.strip():
            raise ValueError("Invalid bundle working directory.")
        strings.append(spec.cwd)
    if any("\x00" in s or re.search(r"[\ud800-\udfff]", s) for s in strings):
        raise ValueError("Invalid character in bundle.")
    if any(not key.strip() or not key.isprintable() or "=" in key for key in spec.env):
        raise ValueError("Invalid bundle environment key.")
    for key, value in spec.headers.items():
        if not re.fullmatch(r"[!#$%&'*+.^_~|0-9A-Za-z`-]+", key) or re.search(
            r"[\x00-\x08\x0a-\x1f\x7f]", value
        ):
            raise ValueError("Invalid bundle HTTP header.")
    if (
        spec.url
        and not _REF.fullmatch(spec.url)
        and not valid_http_url(spec.url, allow_credentials=True)
    ):
        raise ValueError("Invalid bundle URL.")
    return spec


def load_bundle(path: Path) -> ClientConfig:
    """Validate the entire bundle before allowing a sync, even with --only."""
    validate_file_path(path)
    try:
        data = strict_loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid bundle JSON or duplicate key.") from exc
    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] != SCHEMA_VERSION
    ):
        raise ValueError("Unsupported bundle schema_version.")
    required = data.get("required_env", [])
    servers = data.get("servers")
    if (
        data.keys() - {"schema_version", "servers", "required_env"}
        or not isinstance(servers, dict)
        or not isinstance(required, list)
        or not all(isinstance(v, str) and _VARIABLE.fullmatch(v) for v in required)
    ):
        raise ValueError("Invalid bundle servers or required_env.")
    return ClientConfig(
        "bundle",
        "Profile bundle",
        path,
        "json_mcp_servers",
        scope="custom",
        exists=True,
        servers={name: _decode_server(name, entry) for name, entry in servers.items()},
    )
