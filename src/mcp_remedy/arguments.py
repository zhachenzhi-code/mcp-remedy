"""Argument definitions shared by the CLI and shell completion."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import __version__
from .discovery import (
    CLIENT_REGISTRY,
)


def _add_jobs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-j", "--jobs", type=int, default=1, help="Concurrent probes (1-32, default: 1)."
    )


def build_parser(extra_clients=()) -> argparse.ArgumentParser:
    client_choices = sorted([*CLIENT_REGISTRY, *extra_clients])
    parser = argparse.ArgumentParser(
        prog="mcp-remedy",
        description=(
            "Diagnose, live-probe, auto-fix, and sync MCP server configs "
            "across AI coding clients."
        ),
    )
    parser.add_argument("--version", action="version", version=f"mcp-remedy {__version__}")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")

    sub = parser.add_subparsers(dest="command", required=True)

    contract = sub.add_parser("contract", help="Print a frozen v1 contract as JSON.")
    contract.add_argument("name", choices=["cli", "outputs", "bundle", "tools"])
    panel = sub.add_parser(
        "ui",
        aliases=["dashboard"],
        help="Open the local dashboard (read-only by default).",
        allow_abbrev=False,
    )
    panel.add_argument(
        "--allow-writes",
        action="store_true",
        help="Allow reviewed edits to scanned configs with automatic backups.",
    )
    panel.add_argument(
        "--demo",
        action="store_true",
        help="Use synthetic data without discovering or probing any configs.",
    )
    panel.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the local link without opening a browser.",
    )
    panel.add_argument(
        "--port", default=0, type=int, help="Loopback port, automatically assigned by default."
    )
    panel.add_argument("--file", help="Read one config file.")
    panel.add_argument("--client", choices=client_choices)
    panel.add_argument("--workspace", help="Include the specified workspace.")
    panel.add_argument(
        "--workspace-only", metavar="DIR", help="Read only the specified workspace."
    )
    panel.add_argument(
        "--allow-probes",
        action="store_true",
        help="Allow confirmed live probes and tool calls on trusted servers from the dashboard.",
    )
    panel.add_argument("--timeout", type=float, default=8.0)
    panel.add_argument("--budget", type=int, default=12000)
    _add_jobs(panel)
    panel.set_defaults(json=False)
    serve_cmd = sub.add_parser(
        "serve", help="Serve diagnostic and planning MCP tools over JSON-RPC stdio."
    )
    serve_cmd.add_argument(
        "--allow-writes",
        action="store_true",
        help="Also expose gated write tools (apply_edit) that require explicit confirm=true.",
    )
    rules = sub.add_parser("rules", help="List diagnostic rules or explain one code.")
    rules.add_argument("code", nargs="?", metavar="CODE")
    rules.add_argument("--json", action="store_true")
    clients_cmd = sub.add_parser(
        "clients", help="List client capability profiles or inspect one client."
    )
    clients_cmd.add_argument("client", nargs="?", metavar="CLIENT")
    clients_cmd.add_argument("--json", action="store_true")
    catalog = sub.add_parser("templates", help="List offline MCP server templates.")
    catalog.add_argument(
        "--templates",
        metavar="FILE.toml",
        help="Load additional custom templates from a trusted TOML file.",
    )
    catalog.add_argument("--json", action="store_true")
    add = sub.add_parser("add", help="Add an offline server template to a config.")
    add.add_argument("template")
    add.add_argument("--name", help="Server alias (defaults to the template name).")
    add.add_argument("--arg", action="append", help="Append one argument. Repeat for more.")
    add.add_argument(
        "--env", action="append", metavar="KEY=VALUE", help="Set a server variable."
    )
    add.add_argument(
        "--templates",
        metavar="FILE.toml",
        help="Load additional custom templates from a trusted TOML file.",
    )
    add.add_argument("--raw-command", action="store_true", help="Skip Windows cmd /c wrapping.")
    add.set_defaults(only=None, exclude=None, include_disabled=False)
    export = sub.add_parser(
        "export", help="Write a portable server bundle.", allow_abbrev=False
    )
    export.add_argument("--from", dest="source", required=True, help="Client ID or file.")
    export.add_argument("-o", "--output", required=True, help="New .json bundle file.")
    export.add_argument("--only", help="Comma-separated server names.")
    export.add_argument("--exclude", help="Comma-separated names to omit.")
    export.add_argument("--include-disabled", action="store_true")
    export.add_argument(
        "--include-secrets", action="store_true", help="DANGER: keep plaintext credentials."
    )
    export.add_argument("--json", action="store_true")
    load = sub.add_parser("import", help="Merge a trusted profile bundle into a config.")
    load.add_argument("bundle")
    load.add_argument("--only", help="Comma-separated server names.")
    load.set_defaults(exclude=None, include_disabled=True)
    register = sub.add_parser(
        "self-install",
        help="Register mcp-remedy serve in one client or file.",
        allow_abbrev=False,
    )
    register.add_argument(
        "--name", default="mcp-remedy", help="Alias for the diagnostic server."
    )
    register.set_defaults(only=None, exclude=None, include_disabled=False)
    lifecycle = []
    for verb in ("enable", "disable", "remove"):
        action = sub.add_parser(
            verb, help=f"{verb.title()} one configured server.", allow_abbrev=False
        )
        action.add_argument("server")
        lifecycle.append(action)
    editor = sub.add_parser(
        "edit",
        help="Edit fields of an existing server in place with backup.",
        allow_abbrev=False,
    )
    editor.add_argument("server")
    editor.add_argument(
        "--command", dest="server_command", help="Set stdio command executable."
    )
    editor.add_argument(
        "--clear-command", action="store_true", help="Remove command and args."
    )
    editor.add_argument(
        "--arg",
        action="append",
        help="Replace args list. Repeat for multiple values (use --arg=--flag for leading dashes).",
    )
    editor.add_argument("--clear-args", action="store_true", help="Remove all arguments.")
    editor.add_argument(
        "--add-arg",
        action="append",
        help="Append one argument (use --add-arg=--flag for leading dashes).",
    )
    editor.add_argument(
        "--remove-arg",
        action="append",
        help="Remove matching argument (use --remove-arg=--flag for leading dashes).",
    )
    editor.add_argument(
        "--set-env", action="append", metavar="KEY=VALUE", help="Set or update an env variable."
    )
    editor.add_argument(
        "--unset-env", action="append", metavar="KEY", help="Remove an env variable."
    )
    editor.add_argument("--url", help="Set HTTP/SSE endpoint URL.")
    editor.add_argument("--clear-url", action="store_true", help="Remove endpoint URL.")
    editor.add_argument(
        "--set-header",
        action="append",
        metavar="KEY=VALUE",
        help="Set or update an HTTP header.",
    )
    editor.add_argument(
        "--unset-header", action="append", metavar="KEY", help="Remove an HTTP header."
    )
    editor.add_argument("--cwd", help="Set working directory.")
    editor.add_argument("--clear-cwd", action="store_true", help="Remove working directory.")
    editor.add_argument(
        "--transport",
        choices=("stdio", "http", "sse"),
        help="Explicitly set transport type.",
    )
    lifecycle.append(editor)
    snap = sub.add_parser(
        "snapshot-schema",
        help="Export a fully redacted structural schema snapshot for issue reports or fixtures.",
        allow_abbrev=False,
    )
    snap.add_argument("--client", choices=client_choices, help="Limit to one client.")
    snap.add_argument("--workspace", help="Include workspace-level MCP configs.")
    snap.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    snap.add_argument("--file", help="Snapshot a specific config file.")
    snap.add_argument(
        "-o", "--output", metavar="SNAPSHOT.json", help="Write snapshot to a new .json file."
    )
    snap.add_argument("--json", action="store_true", help="Output JSON.")
    caller = sub.add_parser(
        "call", help="Inspect or invoke one tool on a trusted server.", allow_abbrev=False
    )
    caller.add_argument("--client", required=True, help="Client ID or file.")
    caller.add_argument("--server", required=True)
    caller.add_argument("--tool", required=True)
    payload = caller.add_mutually_exclusive_group()
    payload.add_argument("--args", help="JSON object of tool arguments (default {}).")
    payload.add_argument("--args-file", type=Path, help="UTF-8 file containing a JSON object.")
    caller.add_argument(
        "--timeout", type=float, default=15.0, help="Total timeout in seconds (default 15)."
    )
    caller.add_argument(
        "--dry-run",
        action="store_true",
        help="Connect and show inputSchema without invoking the tool.",
    )
    caller.add_argument("--json", action="store_true")
    res_cmd = sub.add_parser(
        "resource",
        help="List advertised resources or read one resource URI on a trusted server.",
        allow_abbrev=False,
    )
    res_cmd.add_argument("--client", required=True, help="Client ID or file.")
    res_cmd.add_argument("--server", required=True)
    res_cmd.add_argument("--uri", help="Resource URI to read. Omit to list resources.")
    res_cmd.add_argument(
        "--timeout", type=float, default=15.0, help="Total timeout in seconds (default 15)."
    )
    res_cmd.add_argument("--json", action="store_true")
    prompt_cmd = sub.add_parser(
        "prompt",
        help="List advertised prompts or render one prompt on a trusted server.",
        allow_abbrev=False,
    )
    prompt_cmd.add_argument("--client", required=True, help="Client ID or file.")
    prompt_cmd.add_argument("--server", required=True)
    prompt_cmd.add_argument("--name", help="Prompt name to fetch. Omit to list prompts.")
    prompt_payload = prompt_cmd.add_mutually_exclusive_group()
    prompt_payload.add_argument(
        "--args", help="JSON object of string prompt arguments (default {})."
    )
    prompt_payload.add_argument(
        "--args-file", type=Path, help="UTF-8 file containing a JSON object of prompt arguments."
    )
    prompt_cmd.add_argument(
        "--timeout", type=float, default=15.0, help="Total timeout in seconds (default 15)."
    )
    prompt_cmd.add_argument("--json", action="store_true")
    auth_cmd = sub.add_parser(
        "auth",
        help="Discover OAuth 2.1 metadata or test PKCE loopback login for remote MCP servers.",
        allow_abbrev=False,
    )
    auth_sub = auth_cmd.add_subparsers(dest="auth_action", required=True)
    for act, desc in (
        ("discover", "Discover RFC 9728/8414 OAuth 2.1 metadata for a remote MCP server."),
        ("login", "Run interactive OAuth 2.1 PKCE login in memory without writing tokens to disk."),
    ):
        p_auth = auth_sub.add_parser(act, help=desc, allow_abbrev=False)
        p_auth.add_argument("--url", help="Remote HTTPS MCP endpoint URL.")
        p_auth.add_argument("--client", help="Client ID or config file containing --server.")
        p_auth.add_argument("--server", help="Configured server name (with --client).")
        p_auth.add_argument(
            "--timeout",
            type=float,
            default=120.0 if act == "login" else 15.0,
            help="Timeout in seconds.",
        )
        if act == "login":
            p_auth.add_argument("--client-id", help="Pre-registered OAuth client_id (skips DCR).")
            p_auth.add_argument("--scope", action="append", help="Requested OAuth scope (repeatable).")
            p_auth.add_argument(
                "--probe",
                action="store_true",
                help="Verify the fresh in-memory token with an authenticated MCP probe.",
            )
        p_auth.add_argument("--json", action="store_true")
    for command in (add, load, register, *lifecycle):
        command.add_argument("--to", dest="target", required=True, help="Client ID or file.")
        command.add_argument("--dry-run", action="store_true", help="Validate without writing.")
        if command not in lifecycle:
            command.add_argument(
                "--overwrite", action="store_true", help="Replace existing entries."
            )
        command.add_argument("--no-backup", action="store_true", help="Skip the target backup.")
        command.add_argument("--json", action="store_true")

    completion = sub.add_parser("completion", help="Print a shell completion script.")
    completion.add_argument("shell", choices=("bash", "zsh", "powershell"))

    matrix = sub.add_parser("matrix", help="Compare server definitions across clients.")
    matrix.add_argument("--client", choices=client_choices, help="Limit to one client.")
    matrix.add_argument("--workspace", metavar="DIR", help="Include workspace configs.")
    matrix.add_argument(
        "--workspace-only",
        nargs="?",
        const=True,
        metavar="DIR",
        help="Skip globals. Defaults to --workspace or the current directory.",
    )
    matrix.add_argument("--json", action="store_true", help="Output JSON.")

    # scan
    p_scan = sub.add_parser("scan", help="Discover MCP config files on this machine.")
    p_scan.add_argument("--client", choices=client_choices, help="Limit to one client.")
    p_scan.add_argument("--workspace", help="Also scan workspace-level MCP configs.")
    p_scan.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    p_scan.add_argument("--file", help="Inspect a specific config file.")
    p_scan.add_argument(
        "--all", action="store_true", help="Show missing default locations as well."
    )
    p_scan.add_argument("--json", action="store_true", help="Output JSON.")

    # check (also aliased as doctor)
    for cmd_name, help_text in (
        ("check", "Run static diagnostics and optional live MCP handshake probes."),
        ("doctor", "Alias for `check`."),
    ):
        p_check = sub.add_parser(cmd_name, help=help_text)
        p_check.add_argument(
            "--client", choices=client_choices, help="Check a specific AI client."
        )
        p_check.add_argument("--workspace", help="Also check workspace-level MCP configs.")
        p_check.add_argument(
            "--workspace-only",
            metavar="DIR",
            help="Only read configs under this workspace. Ignore global profiles.",
        )
        p_check.add_argument("--file", help="Check a specific config file.")
        p_check.add_argument(
            "--deep",
            action="store_true",
            help="Implies --probe. Also ping and list advertised resources and prompts.",
        )
        p_check.add_argument("--server", help="Filter to a single server name.")
        p_check.add_argument(
            "--probe",
            action="store_true",
            help="Perform live MCP initialize + tools/list handshake.",
        )
        p_check.add_argument(
            "--timeout",
            type=float,
            default=8.0,
            help="Timeout in seconds for each live probe (default: 8.0).",
        )
        p_check.add_argument(
            "--strict",
            action="store_true",
            help="Exit with code 1 when warnings are present.",
        )
        p_check.add_argument(
            "--explain",
            action="store_true",
            help="Show 8-stage failure localization, concrete evidence, and probe coverage.",
        )
        p_check.add_argument(
            "--why-tool",
            metavar="NAME",
            help="Explain why exact tool NAME is or is not visible for each matching server.",
        )
        p_check.add_argument(
            "--require-tool",
            metavar="NAME",
            help="CI assertion: require one probed target to return NAME uniquely without config exclusion.",
        )
        p_check.add_argument(
            "--require-probes",
            action="store_true",
            help="Fail CI with exit code 1 if zero probes execute or any enabled target is skipped.",
        )
        p_check.add_argument(
            "--report",
            help="Export a redacted diagnostic report (.md, .html or .sarif).",
        )
        _add_jobs(p_check)
        p_check.add_argument("--json", action="store_true", help="Output JSON.")

    # audit
    p_audit = sub.add_parser(
        "audit",
        help="Audit MCP tool schema token usage, bloat, and duplicate tool names.",
    )
    p_audit.add_argument("--client", choices=client_choices, help="Audit a specific AI client.")
    p_audit.add_argument("--workspace", help="Also audit workspace-level MCP configs.")
    p_audit.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    p_audit.add_argument(
        "--schema-file",
        action="append",
        metavar="TOOLS.json",
        help="Offline tools/list JSON, repeat for multiple servers. Never start probes.",
    )
    p_audit.add_argument(
        "--tokenizer",
        "--encoding",
        choices=("estimated", "o200k_base", "cl100k_base"),
        default="estimated",
        help="Token counter. Exact encodings require cached tiktoken data.",
    )
    p_audit.add_argument(
        "--require-exact",
        action="store_true",
        help="Fail instead of falling back when the tokenizer is unavailable.",
    )
    p_audit.add_argument(
        "--context-window",
        default="128K",
        metavar="SIZE",
        help="Context size in tokens, e.g. 128K, 200K or 1M.",
    )
    p_audit.add_argument("--file", help="Audit a specific config file.")
    p_audit.add_argument("--server", help="Filter to a single server name.")
    p_audit.add_argument(
        "--timeout",
        type=float,
        default=8.0,
        help="Timeout in seconds for each live probe (default: 8.0).",
    )
    p_audit.add_argument(
        "--budget",
        type=int,
        default=12000,
        help="Target context token budget for MCP tools (default: 12000).",
    )
    p_audit.add_argument(
        "--heavy-threshold",
        type=int,
        default=400,
        help="Flag individual tools at or above this token count (default: 400).",
    )
    p_audit.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 1 if token budget is exceeded or duplicate tools exist.",
    )
    p_audit.add_argument(
        "--snapshot",
        metavar="NEW.json",
        help="Save tool names, token counts and tokenizer after a complete audit.",
    )
    p_audit.add_argument(
        "--baseline",
        action="append",
        metavar="PREVIOUS.json",
        help="Compare with an audit snapshot. Repeat to check every baseline.",
    )
    p_audit.add_argument(
        "--max-growth",
        type=int,
        metavar="TOKENS",
        help="Exit 1 if total token growth above the baseline exceeds this value.",
    )
    _add_jobs(p_audit)
    p_audit.add_argument("--json", action="store_true", help="Output JSON.")

    # restore
    p_restore = sub.add_parser(
        "restore",
        help="List or restore timestamped .bak config backups.",
    )
    p_restore.add_argument("--list", action="store_true", help="List available backups.")
    p_restore.add_argument("--client", choices=client_choices, help="Client config to restore.")
    p_restore.add_argument(
        "--workspace", help="Include workspace-level configs when listing backups."
    )
    p_restore.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    p_restore.add_argument("--file", help="Specific config file to restore.")
    p_restore.add_argument(
        "--index",
        type=int,
        default=1,
        help="1-based backup index from --list (default: 1 = most recent).",
    )
    p_restore.add_argument("--backup", help="Explicit path to a .bak file to restore from.")
    p_restore.add_argument(
        "--dry-run", action="store_true", help="Preview restore without writing."
    )
    p_restore.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip creating a pre-restore safety snapshot of the current file.",
    )
    p_restore.add_argument("--json", action="store_true", help="Output JSON.")

    # fix
    p_fix = sub.add_parser("fix", help="Auto-fix safe MCP config issues with backup.")
    p_fix.add_argument("--client", choices=client_choices, help="Target one client.")
    p_fix.add_argument("--workspace", help="Also fix workspace-level MCP configs.")
    p_fix.add_argument(
        "--workspace-only",
        metavar="DIR",
        help="Only read configs under this workspace. Ignore global profiles.",
    )
    p_fix.add_argument("--file", help="Fix a specific config file.")
    p_fix.add_argument(
        "--dry-run", action="store_true", help="Preview fixes without writing files."
    )
    p_fix.add_argument(
        "--no-backup", action="store_true", help="Do not create .bak backup files."
    )
    p_fix.add_argument(
        "--extract-secrets",
        action="store_true",
        help="Replace recognized literal env credentials with environment references.",
    )
    p_fix.add_argument(
        "--pin-versions",
        metavar="PINS.json",
        help="Pin bare or @latest npx/uvx packages using reviewed local versions.",
    )
    p_fix.add_argument("--json", action="store_true", help="Output JSON.")

    diff = sub.add_parser(
        "diff", help="Compare portable fields without printing values. Exit 1 for differences."
    )
    diff.add_argument("--from", dest="source", required=True, help="Source client ID or file.")
    diff.add_argument("--to", dest="target", required=True, help="Target client ID or file.")
    diff.add_argument("--json", action="store_true", help="Output JSON.")

    # sync
    p_sync = sub.add_parser(
        "sync",
        help="Sync MCP servers between clients (with JSON/VS Code/Codex TOML translation).",
    )
    p_sync.add_argument(
        "--from",
        dest="source",
        required=True,
        help=f"Source client ID ({', '.join(client_choices)}) or config file path.",
    )
    p_sync.add_argument(
        "--to",
        dest="target",
        required=True,
        help=f"Target client ID ({', '.join(client_choices)}) or config file path.",
    )
    p_sync.add_argument("--only", help="Comma-separated list of server names to sync.")
    p_sync.add_argument("--exclude", help="Comma-separated list of server names to skip.")
    p_sync.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing servers in target.",
    )
    p_sync.add_argument(
        "--include-disabled",
        action="store_true",
        help="Also sync servers marked disabled in source.",
    )
    p_sync.add_argument(
        "--dry-run", action="store_true", help="Preview sync without writing files."
    )
    p_sync.add_argument(
        "--no-backup", action="store_true", help="Do not create a target backup file."
    )
    p_sync.add_argument("--json", action="store_true", help="Output JSON.")

    for command in (parser, *dict.fromkeys(sub.choices.values())):
        command.add_argument(
            "--config",
            metavar="POLICY.toml",
            default=argparse.SUPPRESS,
            help="Load trusted team rules and client paths for this invocation.",
        )
    return parser
