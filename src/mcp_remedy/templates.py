"""Offline starter definitions and optional custom TOML template catalogs.

Building a server from a template never installs or runs a package.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from .diagnostics import can_wrap_batch, is_batch_runner
from .endpoints import valid_http_url
from .formats.toml import tomllib
from .models import ServerSpec, Transport, valid_server_name
from .storage import validate_file_path

_TEMPLATE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED_TEMPLATE_KEYS = {
    "description",
    "transport",
    "command",
    "args",
    "url",
    "headers",
    "required_env",
    "default_path",
    "cwd",
}


@dataclass(frozen=True)
class Template:
    description: str
    command: str | None = None
    args: tuple[str, ...] = ()
    required_env: tuple[str, ...] = ()
    default_path: str | None = None
    transport: Transport = "stdio"
    url: str | None = None
    headers: tuple[tuple[str, str], ...] = ()
    cwd: str | None = None


TEMPLATES: dict[str, Template] = {
    "filesystem": Template(
        "Access allowed directories. Pass each directory with --arg.",
        "npx",
        ("-y", "@modelcontextprotocol/server-filesystem"),
        default_path="${MCP_ROOT}",
    ),
    "github": Template(
        "Access GitHub repositories through the official Docker image.",
        "docker",
        (
            "run",
            "-i",
            "--rm",
            "-e",
            "GITHUB_PERSONAL_ACCESS_TOKEN",
            "ghcr.io/github/github-mcp-server",
        ),
        ("GITHUB_PERSONAL_ACCESS_TOKEN",),
    ),
    "fetch": Template("Fetch and extract web pages.", "uvx", ("mcp-server-fetch",)),
    "memory": Template(
        "Store a local knowledge graph.",
        "npx",
        ("-y", "@modelcontextprotocol/server-memory"),
    ),
    "postgres": Template(
        "Inspect PostgreSQL in restricted mode.",
        "uvx",
        ("postgres-mcp", "--access-mode=restricted"),
        ("DATABASE_URI",),
    ),
    "sqlite": Template(
        "Query a SQLite file. Supply its path with --arg (archived reference server).",
        "uvx",
        ("mcp-server-sqlite", "--db-path"),
        default_path="${SQLITE_DB_PATH}",
    ),
    "playwright": Template(
        "Automate a browser with Playwright.",
        "npx",
        ("-y", "@playwright/mcp"),
    ),
    "sequential-thinking": Template(
        "Work through multi-step reasoning.",
        "npx",
        ("-y", "@modelcontextprotocol/server-sequential-thinking"),
    ),
    "brave-search": Template(
        "Search the web with Brave.",
        "npx",
        ("-y", "@brave/brave-search-mcp-server", "--transport", "stdio"),
        ("BRAVE_API_KEY",),
    ),
    "context7": Template(
        "Look up library documentation.",
        "npx",
        ("-y", "@upstash/context7-mcp"),
    ),
}


def _check_str(value: Any, label: str, *, limit: int = 1024, nonempty: bool = True) -> str:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or "\x00" in value
        or (nonempty and not value.strip())
    ):
        raise ValueError(f"Invalid template {label}.")
    return value


def parse_templates_table(raw: Any) -> dict[str, Template]:
    """Validate a declarative [templates.*] TOML table into Template objects."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 128:
        raise ValueError("Expected up to 128 entries in templates.")
    parsed: dict[str, Template] = {}
    for name, item in raw.items():
        if not isinstance(name, str) or not _TEMPLATE_NAME.fullmatch(name):
            raise ValueError(f"Invalid template name: {name!r}.")
        if not isinstance(item, dict) or item.keys() - _ALLOWED_TEMPLATE_KEYS:
            raise ValueError(f"Invalid keys in template {name!r}.")
        description = _check_str(item.get("description"), f"{name}.description", limit=512)
        transport = item.get("transport", "stdio")
        if transport not in ("stdio", "http", "sse"):
            raise ValueError(f"Template {name!r} transport must be stdio, http, or sse.")
        req_raw = item.get("required_env", [])
        if (
            not isinstance(req_raw, list)
            or len(req_raw) > 64
            or not all(isinstance(k, str) and _ENV_NAME.fullmatch(k) for k in req_raw)
        ):
            raise ValueError(f"Invalid required_env in template {name!r}.")
        cwd_raw = item.get("cwd")
        cwd = _check_str(cwd_raw, f"{name}.cwd", limit=4096) if cwd_raw is not None else None

        if transport == "stdio":
            if "url" in item or "headers" in item:
                raise ValueError(f"Stdio template {name!r} cannot define url or headers.")
            command = _check_str(item.get("command"), f"{name}.command", limit=4096)
            args_raw = item.get("args", [])
            if (
                not isinstance(args_raw, list)
                or len(args_raw) > 128
                or not all(isinstance(a, str) and "\x00" not in a for a in args_raw)
            ):
                raise ValueError(f"Invalid args in template {name!r}.")
            default_path_raw = item.get("default_path")
            default_path = (
                _check_str(default_path_raw, f"{name}.default_path", limit=1024)
                if default_path_raw is not None
                else None
            )
            parsed[name] = Template(
                description=description,
                command=command,
                args=tuple(args_raw),
                required_env=tuple(req_raw),
                default_path=default_path,
                transport="stdio",
                cwd=cwd,
            )
        else:
            if "command" in item or "args" in item or "default_path" in item:
                raise ValueError(
                    f"Remote template {name!r} cannot define command, args, or default_path."
                )
            url = _check_str(item.get("url"), f"{name}.url", limit=4096)
            if not valid_http_url(url.strip()):
                raise ValueError(f"Invalid URL in template {name!r}.")
            headers_raw = item.get("headers", {})
            if (
                not isinstance(headers_raw, dict)
                or len(headers_raw) > 64
                or not all(
                    isinstance(k, str)
                    and k
                    and k == k.strip()
                    and not any(ch in "\r\n:" for ch in k)
                    and isinstance(v, str)
                    and "\x00" not in v
                    for k, v in headers_raw.items()
                )
            ):
                raise ValueError(f"Invalid headers in template {name!r}.")
            parsed[name] = Template(
                description=description,
                required_env=tuple(req_raw),
                transport=transport,
                url=url.strip(),
                headers=tuple(headers_raw.items()),
                cwd=cwd,
            )
    return parsed


def load_templates_file(path: Path) -> dict[str, Template]:
    """Load custom templates from an explicit, trusted TOML file."""
    resolved = path.expanduser().absolute()
    validate_file_path(resolved)
    if not resolved.is_file() or resolved.stat().st_size > 262144:
        raise ValueError("Expected a readable templates file of at most 256 KiB.")
    try:
        data = tomllib.loads(resolved.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Invalid TOML in templates file.") from None
    if not isinstance(data, dict) or data.keys() - {"version", "templates"}:
        raise ValueError("Templates file supports only version and [templates.*] tables.")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Templates file requires version = 1.")
    return parse_templates_table(data.get("templates", {}))


def merged_templates(extra: Mapping[str, Template] | None = None) -> dict[str, Template]:
    return {**TEMPLATES, **(dict(extra) if extra else {})}


def list_templates(extra: Mapping[str, Template] | None = None) -> list[dict]:
    custom = set(extra) if extra else set()
    catalog = merged_templates(extra)
    rows = []
    for name, item in catalog.items():
        row: dict[str, Any] = {
            "name": name,
            "transport": item.transport,
            "description": item.description,
            "required_env": list(item.required_env),
            "command": item.command,
            "args": list(item.args),
            "default_path": item.default_path,
            "source": "custom" if name in custom else "builtin",
        }
        if item.url is not None:
            row["url"] = item.url
        if item.headers:
            row["header_keys"] = sorted(k for k, _ in item.headers)
        rows.append(row)
    return rows


def build_server(
    template: str,
    *,
    name: str | None = None,
    args: list[str] | None = None,
    env: list[str] | None = None,
    raw_command: bool = False,
    platform: str | None = None,
    extra: Mapping[str, Template] | None = None,
) -> ServerSpec:
    catalog = merged_templates(extra)
    if template not in catalog:
        matches = get_close_matches(template, catalog, n=1)
        hint = (
            f"Did you mean: {matches[0]}?"
            if matches
            else "Run 'mcp-remedy templates' to list choices."
        )
        raise ValueError(f"Unknown template {template!r}. {hint}")
    alias = name if name is not None else template
    if not valid_server_name(alias):
        raise ValueError("Use a printable server name without leading or trailing whitespace.")
    if any("\x00" in value for value in (args or []) + (env or [])):
        raise ValueError("Arguments and variables cannot contain NUL.")
    item = catalog[template]

    if item.transport != "stdio":
        if args or raw_command:
            raise ValueError("Remote templates do not accept --arg or --raw-command.")
        if env:
            raise ValueError("Remote templates do not accept --env; configure headers instead.")
        return ServerSpec(
            alias,
            item.transport,
            url=item.url,
            headers=dict(item.headers),
            cwd=item.cwd,
        )

    variables = {key: "${" + key + "}" for key in item.required_env}
    for pair in env or []:
        key, sep, value = pair.partition("=")
        if not sep or not _ENV_NAME.fullmatch(key):
            raise ValueError("Expected --env KEY=VALUE.")
        variables[key] = value

    command = item.command or ""
    argv = [*item.args, *(args or ([item.default_path] if item.default_path else []))]
    if (
        not raw_command
        and (platform or sys.platform).startswith("win")
        and is_batch_runner(command)
    ):
        if not can_wrap_batch(command, argv):
            raise ValueError(
                "Unsafe shell metacharacters. Review arguments or use --raw-command."
            )
        command, argv = "cmd", ["/c", command, *argv]
    return ServerSpec(alias, "stdio", command, argv, variables, cwd=item.cwd)


def build_self(name: str) -> ServerSpec:
    """Use an isolated interpreter, or a pinned launcher for disposable uvx environments."""
    import shutil

    from . import __version__

    if not valid_server_name(name):
        raise ValueError("Use a printable server name without leading or trailing whitespace.")
    entry = Path(__file__).resolve().with_name("__main__.py")
    if any(part.startswith("archive-v") for part in entry.parts) and ".dev" not in __version__:
        uvx = shutil.which("uvx")
        if not uvx:
            raise ValueError(
                "Install mcp-remedy into a persistent environment before registering it."
            )
        return ServerSpec(
            name, "stdio", uvx, ["--from", f"mcp-remedy=={__version__}", "mcp-remedy", "serve"]
        )
    return ServerSpec(name, "stdio", sys.executable, ["-I", "-X", "utf8", str(entry), "serve"])
