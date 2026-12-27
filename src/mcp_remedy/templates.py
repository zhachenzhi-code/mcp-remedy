"""Offline starter definitions. Building one never installs or runs a package."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from difflib import get_close_matches

from .diagnostics import can_wrap_batch, is_batch_runner
from .models import ServerSpec, valid_server_name


@dataclass(frozen=True)
class Template:
    description: str
    command: str
    args: tuple[str, ...]
    required_env: tuple[str, ...] = ()
    default_path: str | None = None


TEMPLATES = {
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


def list_templates() -> list[dict]:
    return [
        {
            "name": name,
            "transport": "stdio",
            "description": item.description,
            "required_env": list(item.required_env),
            "command": item.command,
            "args": list(item.args),
            "default_path": item.default_path,
        }
        for name, item in TEMPLATES.items()
    ]


def build_server(
    template: str,
    *,
    name: str | None = None,
    args: list[str] | None = None,
    env: list[str] | None = None,
    raw_command: bool = False,
    platform: str | None = None,
) -> ServerSpec:
    if template not in TEMPLATES:
        matches = get_close_matches(template, TEMPLATES, n=1)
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
    item = TEMPLATES[template]
    variables = {key: "${" + key + "}" for key in item.required_env}
    for pair in env or []:
        key, sep, value = pair.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError("Expected --env KEY=VALUE.")
        variables[key] = value

    command = item.command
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
    return ServerSpec(alias, "stdio", command, argv, variables)


def build_self(name: str) -> ServerSpec:
    """Use an isolated interpreter, or a pinned launcher for disposable uvx environments."""
    import shutil
    from pathlib import Path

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
