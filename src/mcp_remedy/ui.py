"""Lightweight ANSI terminal renderer with NO_COLOR and Windows-safe fallbacks."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .models import (
    ClientConfig,
    DiagnosticIssue,
    FixAction,
    HandshakeResult,
    SyncAction,
)


class Theme:
    """Minimal ANSI color helper respecting TTY and NO_COLOR."""

    def __init__(self, *, use_color: bool | None = None) -> None:
        if use_color is None:
            use_color = (
                sys.stdout.isatty()
                and "NO_COLOR" not in os.environ
                and os.environ.get("TERM", "") != "dumb"
            )
        self.enabled = use_color

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)


def format_scan(configs: list[ClientConfig], theme: Theme) -> str:
    lines: list[str] = []
    lines.append(theme.bold("MCP Configuration Scan"))
    lines.append("")

    if not configs:
        lines.append(theme.dim("No MCP configuration files found."))
        return "\n".join(lines)

    for cfg in configs:
        status = (
            theme.red("PARSE ERROR")
            if cfg.parse_error
            else (
                theme.green(f"{len(cfg.servers)} server(s)")
                if cfg.exists
                else theme.dim("not found")
            )
        )
        scope_tag = theme.dim(f"[{cfg.scope}]")
        lines.append(
            f"  {theme.cyan(cfg.client_id):<18} {cfg.client_name:<16} {scope_tag}  {status}"
        )
        lines.append(f"    {theme.dim(str(cfg.path))}")
        if cfg.parse_error:
            lines.append(f"    {theme.red(cfg.parse_error)}")
        elif cfg.servers:
            server_list = ", ".join(
                f"{name}({spec.transport})" for name, spec in cfg.servers.items()
            )
            lines.append(f"    servers: {server_list}")
    return "\n".join(lines)


def format_check(
    configs: list[ClientConfig],
    issues: list[DiagnosticIssue],
    probes: list[HandshakeResult],
    theme: Theme,
) -> str:
    lines: list[str] = []
    lines.append(theme.bold("MCP Remedy Diagnostic Report"))
    lines.append("")

    if not configs:
        lines.append(theme.dim("No MCP configuration files found to check."))
        return "\n".join(lines)

    for cfg in configs:
        header = f"{cfg.client_name} ({cfg.client_id}) - {cfg.path}"
        lines.append(theme.bold(header))

        cfg_issues = [
            i for i in issues if i.client_id == cfg.client_id and i.path == str(cfg.path)
        ]
        cfg_probes = [p for p in probes if p.client_id == cfg.client_id]

        if not cfg_issues and not cfg_probes:
            if cfg.servers:
                lines.append(
                    f"  {theme.green('OK')}  {len(cfg.servers)} server(s) passed static checks."
                )
            else:
                lines.append(f"  {theme.dim('EMPTY')}  No MCP servers configured.")
        else:
            for issue in cfg_issues:
                if issue.severity == "error":
                    badge = theme.red(f"[ERR  {issue.code}]")
                elif issue.severity == "warning":
                    badge = theme.yellow(f"[WARN {issue.code}]")
                else:
                    badge = theme.cyan(f"[INFO {issue.code}]")
                srv = f"{issue.server_name}: " if issue.server_name else ""
                fix_hint = theme.green(" (fixable)") if issue.fixable else ""
                lines.append(f"  {badge} {srv}{issue.message}{fix_hint}")
                if issue.suggestion:
                    lines.append(f"      {theme.dim('-> ' + issue.suggestion)}")

            if cfg_probes:
                lines.append("  Live Handshake Probes:")
                for p in cfg_probes:
                    if p.ok:
                        meta_parts = [f"{p.latency_ms:.0f}ms"]
                        if p.tool_count is not None:
                            meta_parts.append(f"{p.tool_count} tool(s)")
                        if p.server_name_reported:
                            ver = f" v{p.server_version}" if p.server_version else ""
                            meta_parts.append(f"{p.server_name_reported}{ver}")
                        meta = ", ".join(meta_parts)
                        lines.append(
                            f"    {theme.green('[PASS]')} {p.server_name} ({p.transport}) - {meta}"
                        )
                    else:
                        lines.append(
                            f"    {theme.red('[FAIL]')} {p.server_name} ({p.transport}) - {p.error}"
                        )
                        if p.stderr:
                            first_lines = p.stderr.splitlines()[:4]
                            for err_line in first_lines:
                                lines.append(
                                    f"      {theme.dim('stderr: ' + err_line)}"
                                )
        lines.append("")

    err_count = sum(1 for i in issues if i.severity == "error") + sum(
        1 for p in probes if not p.ok
    )
    warn_count = sum(1 for i in issues if i.severity == "warning")
    info_count = sum(1 for i in issues if i.severity == "info")
    fixable_count = sum(1 for i in issues if i.fixable)

    summary_parts = [
        theme.red(f"{err_count} error(s)") if err_count else theme.green("0 errors"),
        theme.yellow(f"{warn_count} warning(s)") if warn_count else "0 warnings",
        f"{info_count} info",
    ]
    lines.append(theme.bold("Summary: ") + ", ".join(summary_parts))
    if fixable_count:
        lines.append(
            theme.cyan(
                f"Tip: {fixable_count} issue(s) can be fixed automatically with `mcp-remedy fix --dry-run`."
            )
        )
    return "\n".join(lines)


def format_fixes(
    actions: list[FixAction],
    backups: list[Path],
    *,
    dry_run: bool,
    theme: Theme,
) -> str:
    lines: list[str] = []
    title = "MCP Remedy Fix Preview (--dry-run)" if dry_run else "MCP Remedy Fix Applied"
    lines.append(theme.bold(title))
    lines.append("")

    if not actions:
        lines.append(theme.green("No auto-fixable issues found."))
        return "\n".join(lines)

    for act in actions:
        lines.append(
            f"  {theme.cyan(f'[{act.code}]')} {act.client_id} / {act.server_name}: {act.description}"
        )
        lines.append(f"    {theme.dim('file:   ' + act.path)}")
        lines.append(f"    {theme.red('- ' + str(act.before))}")
        lines.append(f"    {theme.green('+ ' + str(act.after))}")

    if backups:
        lines.append("")
        lines.append(theme.bold("Backups created:"))
        for bp in backups:
            lines.append(f"  {theme.dim(str(bp))}")

    return "\n".join(lines)


def format_sync(
    source_desc: str,
    target_desc: str,
    actions: list[SyncAction],
    backup_path: Path | None,
    *,
    dry_run: bool,
    theme: Theme,
) -> str:
    lines: list[str] = []
    title = "MCP Sync Preview (--dry-run)" if dry_run else "MCP Sync Completed"
    lines.append(theme.bold(title))
    lines.append(f"  Source: {source_desc}")
    lines.append(f"  Target: {target_desc}")
    lines.append("")

    if not actions:
        lines.append(theme.dim("No matching servers to sync."))
        return "\n".join(lines)

    for act in actions:
        if act.action == "add":
            badge = theme.green("[ADD]   ")
        elif act.action == "update":
            badge = theme.yellow("[UPDATE]")
        else:
            badge = theme.dim("[SKIP]  ")
        lines.append(f"  {badge} {act.server_name} - {act.reason}")

    if backup_path:
        lines.append("")
        lines.append(f"Backup created: {theme.dim(str(backup_path))}")
    return "\n".join(lines)
