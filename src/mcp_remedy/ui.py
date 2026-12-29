"""Lightweight ANSI terminal renderer with NO_COLOR and Windows-safe fallbacks."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import rules
from .models import (
    BackupEntry,
    ClientConfig,
    DiagnosticIssue,
    FixAction,
    HandshakeResult,
    ServerSpec,
    SyncAction,
)
from .tokens import TokenAuditReport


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
        cfg_probes = [
            p
            for p in probes
            if p.client_id == cfg.client_id
            and (p.config_path is None or p.config_path == str(cfg.path))
        ]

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
                        if p.ping_ms is not None:
                            meta_parts.append(f"ping {p.ping_ms:.1f}ms")
                        if p.resource_count is not None:
                            meta_parts.append(f"{p.resource_count} resource(s)")
                        if p.prompt_count is not None:
                            meta_parts.append(f"{p.prompt_count} prompt(s)")
                        if p.estimated_tokens:
                            meta_parts.append(f"~{p.estimated_tokens:,} tok")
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
                            last_lines = p.stderr.splitlines()[-4:]
                            for err_line in last_lines:
                                lines.append(f"      {theme.dim('stderr: ' + err_line)}")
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


def _format_argv(command: str, args: list[str]) -> str:
    parts = [command, *args]
    return " ".join(f'"{p}"' if (" " in p or "\t" in p) else p for p in parts)


def format_sync(
    source_desc: str,
    target_desc: str,
    actions: list[SyncAction],
    backup_path: Path | None,
    *,
    dry_run: bool,
    theme: Theme,
    servers: dict[str, ServerSpec] | None = None,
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
        spec = servers.get(act.server_name) if servers and act.action != "skip" else None
        if spec is not None:
            if spec.command:
                lines.append(
                    f"           {theme.dim('command: ' + _format_argv(spec.command, spec.args))}"
                )
            elif spec.url:
                lines.append(f"           {theme.dim('url:     ' + spec.url)}")
            if spec.env:
                keys = ", ".join(sorted(spec.env))
                lines.append(f"           {theme.dim('env:     ' + keys)}")
            if spec.headers:
                keys = ", ".join(sorted(spec.headers))
                lines.append(f"           {theme.dim('headers: ' + keys)}")
            if spec.cwd:
                lines.append(f"           {theme.dim('cwd:     ' + spec.cwd)}")

    if backup_path:
        lines.append("")
        lines.append(f"Backup created: {theme.dim(str(backup_path))}")
    return "\n".join(lines)


def _ascii_bar(pct: float, width: int = 20) -> str:
    filled = max(0, min(width, round(pct / 100.0 * width)))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def format_audit(report: TokenAuditReport, theme: Theme) -> str:
    lines: list[str] = []
    lines.append(theme.bold("MCP Context Token Audit"))
    lines.append("")

    if report.counter.warning:
        lines.append(theme.yellow(report.counter.warning))
    lines.append(f"  Counting: {report.counter.mode} ({report.counter.name})")
    if report.total_servers == 0:
        lines.append(theme.dim("No reachable MCP servers returned tool schemas."))
        return "\n".join(lines)

    grade_colored = (
        theme.green(report.grade)
        if report.grade in ("A", "B")
        else (theme.yellow(report.grade) if report.grade == "C" else theme.red(report.grade))
    )
    lines.append(
        f"  Grade: {grade_colored}  |  Total: {theme.bold(f'{report.total_tokens:,}')} / "
        f"{report.budget:,} tokens  |  {report.total_tools} tool(s) across {report.total_servers} server(s)"
    )
    lines.append("")

    lines.append(
        f"  Context: {report.total_tokens * 100 / report.context_window:.4f}% of {report.context_window:,} tokens"
    )
    prefix = "~" if report.counter.mode == "estimated" else ""
    for srv in report.servers:
        bar = _ascii_bar(srv.share_pct, width=18)
        lines.append(
            f"  {theme.cyan(srv.server_name):<24} {bar}  "
            f"{srv.estimated_tokens:>6,} tok ({srv.share_pct:>4.1f}%)  [{srv.tool_count} tools, {srv.client_id}/{srv.scope}]"
        )
        for tool in srv.heaviest_tools[:2]:
            lines.append(
                f"    {theme.dim(f'- {tool.name}: {prefix}{tool.estimated_tokens:,} tok')}"
            )

    if report.heavy_tools:
        lines.append("")
        lines.append(theme.yellow(f"Heavy Tools ({len(report.heavy_tools)}):"))
        for owner, tool in report.heavy_tools[:8]:
            lines.append(
                f"  {theme.yellow('[BLOAT]')} {owner} -> {tool.name} ({prefix}{tool.estimated_tokens:,} tok)"
            )

    if report.recommendations:
        lines.extend(["", theme.bold("Optimization suggestions")])
        for row in report.recommendations[:10]:
            if row["kind"] == "review_server":
                lines.append(
                    f"  If unused, disable {row['server']} to save {row['tokens']:,} tokens ({row['share_pct']}% of tools, {row['context_pct']}% of context)."
                )
            else:
                lines.append(
                    f"  Shorten {row['server']} / {row['tool']} description from {row['description_tokens']:,} to 300 tokens."
                )
        if len(report.recommendations) > 10:
            lines.append("  See --json for the remaining suggestions.")
    if report.duplicate_tools:
        lines.append("")
        lines.append(theme.yellow(f"Duplicate Tool Names ({len(report.duplicate_tools)}):"))
        for dup in report.duplicate_tools:
            lines.append(
                f"  {theme.yellow(f'[{rules.TOOL001.code}]')} '{dup.tool_name}' exposed by: {', '.join(dup.servers)}"
            )

    return "\n".join(lines)


def format_backups(entries: list[BackupEntry], theme: Theme) -> str:
    lines: list[str] = []
    lines.append(theme.bold("MCP Remedy Config Backups"))
    lines.append("")
    if not entries:
        lines.append(theme.dim("No backup files (*.bak.*) found."))
        return "\n".join(lines)

    for idx, entry in enumerate(entries, start=1):
        lines.append(
            f"  {theme.cyan(f'#{idx:<2}')} {entry.client_id:<15} {entry.modified_at}  "
            f"{entry.size_bytes:>6} B"
        )
        lines.append(f"      backup: {theme.dim(str(entry.backup_path))}")
        lines.append(f"      target: {theme.dim(str(entry.original_path))}")
    return "\n".join(lines)


def format_rules(code: str | None, theme: Theme, extra: tuple[rules.Rule, ...] = ()) -> str:
    if code is not None:
        rule = rules.get_rule(code, extra)
        return "\n".join(
            [
                theme.bold(f"{rule.code}  {rule.title}"),
                f"Severity  {rule.default_severity}    Auto-fix  {'conditional' if rule.fixable else 'no'}",
                "",
                theme.bold("Why it matters"),
                rule.summary,
                "",
                theme.bold("Remediation"),
                rule.remediation,
                "",
                theme.bold("Example"),
                rule.example,
            ]
        )
    lines = [theme.bold(f"{'Category':15} {'Code':9} {'Severity':9} {'Fix':4} Title")]
    for category, group in [*rules.CATEGORIES.items(), ("Team", extra)]:
        for i, rule in enumerate(group):
            lines.append(
                f"{category if not i else '':15} {rule.code:9} {rule.default_severity:9} {'yes' if rule.fixable else '-':4} {rule.title}"
            )
    return "\n".join(lines)
