"""Read-only dashboard snapshots. Never serialize configuration values to the browser."""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import __version__
from .diagnostics import diagnose_configs
from .discovery import CLIENT_REGISTRY
from .handshake import probe_configs
from .matrix import server_matrix
from .models import ClientConfig, HandshakeResult, ServerSpec, ToolSchema
from .policy import DEFAULT, Policy
from .redaction import protected_values, scrub
from .report import render_html_report, render_markdown_report, render_sarif_report
from .rules import PROBE001, get_rule, list_rules
from .sync import compare_configs
from .tokens import audit_probes
from .tool_checks import probe_issues


def example():
    """Deterministic demo. These definitions must never be probed."""
    clients = ["claude-code", "cursor", "vscode", "codex", "windsurf"]
    # Blank = not configured, x = disabled, d = different settings, ! = invalid.
    layout = {
        "filesystem": ("ooooo", 312, 6),
        "github": ("oo oo", 780, 14),
        "memory": ("o ox ", 257, 4),
        "notion": ("o oo ", 433, 8),
        "playwright": ("od oo", 518, 11),
        "postgres": (" o! o", 340, 7),
        "slack": ("x o o", 281, 5),
        "web-search": ("oooo ", 183, 3),
    }
    configs, probes = [], []
    for i, cid in enumerate(clients):
        desc = CLIENT_REGISTRY[cid]
        cfg = ClientConfig(
            cid, desc.client_name, Path(f"demo-{cid}.json"), desc.config_format, exists=True
        )
        configs.append(cfg)
        for name, (pattern, cost, count) in layout.items():
            status = pattern[i]
            if status == " ":
                continue
            scheme = "http" if name == "notion" and i == 0 else "https"
            url = f"{scheme}://{name}.example.test/mcp"
            raw = {"headers": 1} if status == "!" else {}
            cfg.servers[name] = ServerSpec(
                name,
                "http",
                url=url,
                disabled=status == "x",
                raw=raw,
                headers={"Mode": "demo"} if status == "d" else {},
            )
            if status in "x!":
                continue
            tools = [
                ToolSchema(
                    f"{name}_tool_{j + 1}",
                    estimated_tokens=cost // count + int(j < cost % count),
                )
                for j in range(count)
            ]
            probes.append(
                HandshakeResult(
                    name,
                    cid,
                    "http",
                    True,
                    14 + 3 * i,
                    tool_count=count,
                    tools=tools,
                    estimated_tokens=cost,
                    scope="global",
                    config_path=str(cfg.path),
                    ping_ms=2 + i,
                )
            )
    return configs, probes


class Dashboard:
    def __init__(
        self,
        load: Callable[[], list[ClientConfig]],
        *,
        demo=False,
        allow_probes=False,
        timeout=8.0,
        jobs=1,
        budget=12000,
        policy: Policy = DEFAULT,
    ):
        self.load = load
        self.policy = DEFAULT if demo else policy
        self.demo = demo
        self.allow_probes = allow_probes and not demo
        self.timeout, self.jobs, self.budget = timeout, jobs, budget
        self.lock = threading.Lock()
        self.refresh()

    def refresh(self):
        configs, probes = example() if self.demo else (self.load(), [])
        issues = diagnose_configs(configs)
        self.configs, self.probes, self.issues = configs, probes, issues
        self.revision = secrets.token_urlsafe(16)
        self.updated = datetime.now().astimezone().isoformat(timespec="seconds")

    def probe(self, revision: str):
        if not self.allow_probes or revision != self.revision:
            raise PermissionError
        # Work exclusively from the snapshot reviewed in the browser. There is
        # no endpoint for submitting a command, URL, filename, or server definition.
        self.probes = probe_configs(
            self.configs, server=None, timeout=self.timeout, jobs=self.jobs, deep=True
        )
        self.updated = datetime.now().astimezone().isoformat(timespec="seconds")

    def _safe_results(self):
        protected = protected_values(self.configs)

        def clean(name):
            return scrub(name, protected)

        # Strip raw messages that may include commands, local paths or server-controlled data.
        issues = []
        for issue in self.policy.apply(self.configs, self.issues + probe_issues(self.probes)):
            rule = get_rule(issue.code, self.policy.rules)
            issues.append(
                replace(
                    issue,
                    server_name=clean(issue.server_name),
                    message=rule.title,
                    suggestion=rule.remediation,
                )
            )
        probes = []
        for p in self.probes:
            probes.append(
                replace(
                    p,
                    server_name=clean(p.server_name),
                    server_name_reported=None,
                    server_version=None,
                    error=None if p.ok else PROBE001.title,
                    stderr=None,
                    tools=[
                        ToolSchema(
                            clean(t.name),
                            estimated_tokens=t.estimated_tokens,
                            description_tokens=t.description_tokens,
                        )
                        for t in p.tools
                    ],
                )
            )
        return issues, probes, audit_probes(probes, budget=self.budget)

    def export(self, ext: str) -> str:
        issues, probes, audit = self._safe_results()
        if ext == "sarif":
            text = render_sarif_report(
                self.configs, issues, probes, anonymous=True, extra=self.policy.rules
            )
            if not self.demo:
                return text
            payload = json.loads(text)
            payload["runs"][0]["properties"] = {"demo": True}
            return json.dumps(payload, indent=2)
        render = {"md": render_markdown_report, "html": render_html_report}[ext]
        text = render(self.configs, issues, probes, audit)
        if self.demo:
            text = text.replace(
                "MCP Remedy Diagnostic Report", "MCP Remedy Diagnostic Report (demo data)", 2
            )
        return text

    def diff(self, pair):
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(i) is not int or not 0 <= i < len(self.configs) for i in pair)
        ):
            raise ValueError("Invalid configuration pair.")
        source, target = (self.configs[i] for i in pair)
        if source.parse_error or target.parse_error or pair[0] == pair[1]:
            raise ValueError("Choose two different, readable configurations.")
        return scrub(compare_configs(source, target), protected_values(self.configs))

    def state(self):
        matrix = server_matrix(self.configs)
        issues, probes, audit = self._safe_results()
        for p in probes:
            if not p.ok:
                issues.append(
                    PROBE001.issue(
                        client_id=p.client_id,
                        server_name=p.server_name,
                        path="",
                        message=PROBE001.title,
                    )
                )
        issues.sort(key=lambda i: ["error", "warning", "info"].index(i.severity))
        totals = {}
        for row in audit.servers:
            entry = totals.setdefault(
                row.server_name, {"name": row.server_name, "tokens": 0, "tools": 0}
            )
            entry["tokens"] += row.estimated_tokens
            entry["tools"] += row.tool_count
        return {
            "version": __version__,
            "demo": self.demo,
            "allowProbes": self.allow_probes,
            "updated": self.updated,
            "revision": self.revision,
            "registry": {
                **{k: v.client_name for k, v in CLIENT_REGISTRY.items()},
                **{c.client_id: c.client_name for c in self.policy.clients},
            },
            "matrix": matrix,
            "ids": [c.client_id for c in self.configs],
            "active": sum(not s.disabled for c in self.configs for s in c.servers.values()),
            "issues": [
                {
                    "code": i.code,
                    "client": i.client_id,
                    "server": i.server_name,
                    "severity": i.severity,
                }
                for i in issues
            ],
            "rules": list_rules(extra=self.policy.rules)["rules"],
            "tokens": {
                "total": audit.total_tokens,
                "tools": audit.total_tools,
                "budget": self.budget,
                "rows": sorted(totals.values(), key=lambda t: -t["tokens"]),
            },
            "probes": [
                {
                    "name": p.server_name,
                    "client": p.client_id,
                    "ok": p.ok,
                    "tools": p.tool_count,
                    "ms": round(p.latency_ms, 1),
                    "ping": p.ping_ms,
                    "resources": p.resource_count,
                    "prompts": p.prompt_count,
                }
                for p in probes
            ],
        }
