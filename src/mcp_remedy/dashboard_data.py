"""Dashboard snapshots with optional session-scoped editing and persistent live sessions."""

from __future__ import annotations

import json
import os
import secrets
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import __version__
from .commands.call import run_tool
from .dashboard_writes import WorkspaceEdits, check_current
from .diagnostics import diagnose_configs
from .discovery import CLIENT_REGISTRY
from .explain import build_diagnoses, target_capability
from .handshake import probe_configs
from .matrix import server_matrix
from .models import ClientConfig, HandshakeResult, ServerSpec, ToolSchema
from .policy import DEFAULT, Policy
from .protocol import ToolCall
from .redaction import protected_values, scrub, scrub_tool
from .report import render_html_report, render_markdown_report, render_sarif_report
from .resolver import resolve_configs, resolve_remote_oauth_url, resolve_server_launch
from .rules import PROBE001, get_rule, list_rules
from .service import RemedyService
from .sessions import OAuthFlowError, SessionPool, authorize_oauth
from .sessions.oauth import OAuthContextChangedError, OAuthTokenStore
from .sessions.session import SessionAuthChangedError
from .sync import compare_configs
from .tokens import audit_probes
from .tool_checks import probe_issues


class SessionReconnectRequired(ValueError):
    """Raised when an active session was invalidated by auth/credential change and must reconnect."""

    def __init__(self, message: str, *, reason_code: str = "session_auth_changed") -> None:
        self.reason_code = reason_code
        super().__init__(message)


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
        allow_writes=False,
        timeout=8.0,
        jobs=1,
        budget=12000,
        policy: Policy = DEFAULT,
    ):
        self.load = load
        self.policy = DEFAULT if demo else policy
        self.demo = demo
        self.allow_probes = allow_probes and not demo
        self.allow_writes = allow_writes and not demo
        self.timeout, self.jobs, self.budget = timeout, jobs, budget
        self.lock = threading.Lock()
        self.pool = SessionPool(max_sessions=8, idle_ttl=300.0)
        self.service = RemedyService(self.policy, pool=self.pool)
        self.refresh()

    def close(self) -> None:
        self.pool.close_all()

    def refresh(self, *, modified_paths: list[str] | None = None):
        if modified_paths is None:
            self.pool.close_all()
        else:
            for path in modified_paths:
                self.pool.invalidate_path(path)
        env_snapshot = dict(os.environ)
        configs, probes = example() if self.demo else (self.load(), [])
        resolutions = resolve_configs(
            configs,
            env=env_snapshot,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        issues = diagnose_configs(
            configs,
            ignored_env=self.policy.ignored_env,
            resolutions=resolutions,
            env=env_snapshot,
        )
        self.configs, self.probes, self.issues = configs, probes, issues
        self.resolutions = resolutions
        self.probes_requested = bool(self.demo and probes)
        self.revision = secrets.token_urlsafe(16)
        self.edits = (
            WorkspaceEdits(configs, templates=self.policy.templates)
            if self.allow_writes
            else None
        )
        self.updated = datetime.now().astimezone().isoformat(timespec="seconds")

    def probe(self, revision: str):
        if not self.allow_probes or revision != self.revision:
            raise PermissionError
        env_snapshot = dict(os.environ)
        self.resolutions = resolve_configs(
            self.configs,
            env=env_snapshot,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        self.issues = diagnose_configs(
            self.configs,
            ignored_env=self.policy.ignored_env,
            resolutions=self.resolutions,
            env=env_snapshot,
        )
        self.probes = probe_configs(
            self.configs,
            server=None,
            timeout=self.timeout,
            jobs=self.jobs,
            deep=True,
            resolutions=self.resolutions,
            env=env_snapshot,
        )
        self.probes_requested = True
        self.updated = datetime.now().astimezone().isoformat(timespec="seconds")

    def _select_live_target(
        self, params: dict, *, check_launchable: bool = True
    ) -> tuple[ClientConfig, ServerSpec, int]:
        idx = params.get("config_index")
        server_name = params.get("server_name")
        if (
            type(idx) is not int
            or not 0 <= idx < len(self.configs)
            or not isinstance(server_name, str)
            or not server_name.strip()
            or not server_name.isprintable()
        ):
            raise ValueError
        cfg = self.configs[idx]
        spec = cfg.servers.get(server_name)
        if (
            cfg.parse_error
            or not cfg.exists
            or not cfg.revision
            or not cfg.execution_allowed
            or spec is None
            or spec.disabled
            or bool(spec.invalid_fields())
            or spec.transport == "unknown"
        ):
            raise ValueError
        if check_launchable:
            resolved = resolve_server_launch(
                cfg,
                spec,
                ignored_env=self.policy.ignored_env,
                overrides=self.policy.profile_overrides,
            )
            if resolved.launch_blocked_reason:
                raise ValueError(resolved.launch_blocked_reason)
        check_current(cfg)
        return cfg, spec, idx

    def _session_scrub_values(self, sess=None) -> tuple[str, ...]:
        """Merge config-level secrets, scan-resolved env secrets, and live session secrets."""
        vals: set[str] = set(protected_values(self.configs))
        for res in self.resolutions.values():
            vals.update(res.secret_values)
        if sess is not None:
            vals.update(getattr(sess, "secret_values", ()) or ())
            extra_hdrs = getattr(sess, "extra_headers", None) or {}
            for val in extra_hdrs.values():
                if isinstance(val, str) and len(val) >= 4:
                    vals.add(val)
                    if " " in val:
                        tail = val.rsplit(" ", 1)[-1]
                        if len(tail) >= 4:
                            vals.add(tail)
        return tuple(sorted(vals, key=len, reverse=True))

    def _session_payload(self, cfg: ClientConfig, idx: int, sess) -> dict:
        secrets_tuple = self._session_scrub_values(sess)
        tools = []
        for tool in sess.tools:
            safe = scrub_tool(
                {
                    "tool_name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                },
                {},
                cfg,
                extra=secrets_tuple,
            )
            tools.append(
                {
                    **safe,
                    "tokens": tool.estimated_tokens,
                    "callable": safe["tool_name"] == tool.name,
                }
            )
        resources = scrub(list(sess.resources), secrets_tuple)
        prompts = scrub(list(sess.prompts), secrets_tuple)
        stderr = [scrub(line, secrets_tuple) for line in sess.stderr_lines()]
        summary = scrub(sess.summary(), secrets_tuple)
        return {
            "config_index": idx,
            "session": summary,
            "tools": tools,
            "tools_observed_at": sess.tools_observed_at,
            "tools_stale": sess.tools_stale,
            "tools_last_error": scrub(sess.tools_last_error, secrets_tuple)
            if sess.tools_last_error
            else None,
            "resources": resources,
            "prompts": prompts,
            "stderr": stderr,
        }

    def session_refresh_tools(self, params: dict) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params)
        sess = self.pool.get_active(cfg, spec.name)
        if sess is None or not sess.is_alive():
            if self.pool.was_auth_invalidated(str(cfg.path), spec.name):
                raise SessionReconnectRequired(
                    "OAuth credentials changed or expired; reconnect this session.",
                    reason_code="session_auth_changed",
                )
            raise ValueError("No active session for this target. Connect first.")
        try:
            refresh_info = sess.refresh_tools(timeout=self.timeout)
        except (SessionAuthChangedError, OAuthContextChangedError) as exc:
            self.pool.mark_auth_invalidated(str(cfg.path), spec.name)
            self.pool.disconnect(str(cfg.path), spec.name)
            self.pool.mark_auth_invalidated(str(cfg.path), spec.name)
            raise SessionReconnectRequired(
                str(exc), reason_code="session_auth_changed"
            ) from exc
        secrets_tuple = self._session_scrub_values(sess)
        payload = self._session_payload(cfg, idx, sess)
        payload["refresh"] = scrub(refresh_info, secrets_tuple)
        return payload

    def session_connect(self, params: dict, *, restart: bool = False) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params)
        try:
            sess = (
                self.pool.restart(cfg, spec.name, timeout=self.timeout)
                if restart
                else self.pool.acquire(cfg, spec.name, timeout=self.timeout)
            )
        except (SessionAuthChangedError, OAuthContextChangedError) as exc:
            self.pool.mark_auth_invalidated(str(cfg.path), spec.name)
            raise SessionReconnectRequired(
                str(exc), reason_code="session_auth_changed"
            ) from exc
        return self._session_payload(cfg, idx, sess)

    def session_disconnect(self, params: dict) -> dict:
        if not self.allow_probes or params.get("revision") != self.revision:
            raise PermissionError
        idx = params.get("config_index")
        server_name = params.get("server_name")
        if (
            type(idx) is not int
            or not 0 <= idx < len(self.configs)
            or not isinstance(server_name, str)
            or not server_name.strip()
        ):
            raise ValueError
        cfg = self.configs[idx]
        closed = self.pool.disconnect(str(cfg.path), server_name)
        return {"disconnected": closed, "sessions": self._sessions_summary()}

    def session_call(self, params: dict) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params)
        tool_name = params.get("tool_name")
        arguments = params.get("arguments")
        if (
            not isinstance(tool_name, str)
            or not tool_name.strip()
            or not tool_name.isprintable()
            or not isinstance(arguments, dict)
        ):
            raise ValueError
        result = self.service.call_tool(
            cfg,
            spec.name,
            tool_name,
            arguments,
            timeout=self.timeout,
            persistent=True,
            extra_secrets=self._session_scrub_values(),
        )
        sess = self.pool.get_active(cfg, spec.name)
        protected = self._session_scrub_values(sess)
        payload = {
            "ok": not result["isError"],
            "latency_ms": result["latency_ms"],
            "is_error": result["isError"],
            "resultType": result.get("resultType"),
            "content": result.get("content", []),
            "structuredContent": result.get("structuredContent"),
            "stderr": result.get("stderr"),
            "error": result.get("error"),
            "suggestions": result.get("suggestions"),
            "session": scrub(sess.summary(), protected) if sess else None,
            "stderr_lines": [scrub(line, protected) for line in sess.stderr_lines()]
            if sess
            else [],
            "config_index": idx,
        }
        for key in ("elicitation", "message", "inputSchema"):
            if key in result:
                payload[key] = result[key]
        return payload

    def session_resource(self, params: dict) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        cfg, spec, _ = self._select_live_target(params)
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri.strip() or not uri.isprintable():
            raise ValueError
        active_sess = self.pool.get_active(cfg, spec.name)
        result = self.service.read_resource(
            cfg,
            spec.name,
            uri,
            timeout=self.timeout,
            persistent=True,
            extra_secrets=self._session_scrub_values(active_sess),
        )
        return {
            "ok": not result["isError"],
            "uri": uri,
            "latency_ms": result.get("latency_ms", 0.0),
            "contents": result.get("contents", []),
            "error": result.get("error"),
        }

    def session_prompt(self, params: dict) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        cfg, spec, _ = self._select_live_target(params)
        prompt_name = params.get("prompt_name")
        arguments = params.get("arguments", {})
        if (
            not isinstance(prompt_name, str)
            or not prompt_name.strip()
            or not prompt_name.isprintable()
            or not isinstance(arguments, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in arguments.items())
        ):
            raise ValueError
        active_sess = self.pool.get_active(cfg, spec.name)
        result = self.service.get_prompt(
            cfg,
            spec.name,
            prompt_name,
            arguments,
            timeout=self.timeout,
            persistent=True,
            extra_secrets=self._session_scrub_values(active_sess),
        )
        return {
            "ok": not result["isError"],
            "prompt": prompt_name,
            "latency_ms": result.get("latency_ms", 0.0),
            "description": result.get("description"),
            "messages": result.get("messages", []),
            "error": result.get("error"),
            "suggestions": result.get("suggestions"),
        }

    def _concrete_oauth_url(self, cfg: ClientConfig, spec: ServerSpec) -> str | None:
        try:
            return resolve_remote_oauth_url(
                cfg,
                spec,
                ignored_env=self.policy.ignored_env,
                overrides=self.policy.profile_overrides,
            )
        except ValueError:
            return None

    def session_oauth_status(self, params: dict) -> dict:
        if not self.allow_probes or params.get("revision") != self.revision:
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params, check_launchable=False)
        url = self._concrete_oauth_url(cfg, spec)
        is_remote = url is not None
        token = self.pool.oauth.get(url) if url else None
        return {
            "config_index": idx,
            "server_name": spec.name,
            "is_remote": is_remote,
            "authenticated": token is not None and not token.is_expired(),
            "token": token.public_summary() if token else None,
        }

    def session_oauth_login(self, params: dict) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params)
        url = self._concrete_oauth_url(cfg, spec)
        if not url:
            raise ValueError(
                "OAuth login requires a concrete remote HTTP/SSE URL without unresolved placeholders."
            )
        client_id = params.get("client_id")
        if client_id is not None and (not isinstance(client_id, str) or not client_id.strip()):
            raise ValueError("Invalid OAuth client_id.")
        scopes = params.get("scopes")
        if scopes is not None and (
            not isinstance(scopes, list) or not all(isinstance(s, str) and s.strip() for s in scopes)
        ):
            raise ValueError("Invalid OAuth scopes.")
        try:
            token = authorize_oauth(
                url,
                client_id=client_id.strip() if client_id else None,
                scopes=scopes,
                timeout=120.0,
            )
        except OAuthFlowError as exc:
            raise ValueError(str(exc)) from exc
        self.pool.oauth.put(url, token)
        self.pool.invalidate_oauth_context(OAuthTokenStore.url_key(url))
        return {
            "config_index": idx,
            "server_name": spec.name,
            "authenticated": True,
            "token": token.public_summary(),
        }

    def session_oauth_logout(self, params: dict) -> dict:
        if not self.allow_probes or params.get("revision") != self.revision:
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params, check_launchable=False)
        url = self._concrete_oauth_url(cfg, spec)
        if url:
            self.pool.oauth.clear(url)
            self.pool.invalidate_oauth_context(OAuthTokenStore.url_key(url))
        else:
            self.pool.disconnect(str(cfg.path), spec.name)
        return {
            "config_index": idx,
            "server_name": spec.name,
            "authenticated": False,
            "token": None,
        }

    def session_stderr(self, params: dict) -> dict:
        if not self.allow_probes or params.get("revision") != self.revision:
            raise PermissionError
        cfg, spec, idx = self._select_live_target(params)
        sess = self.pool.get_active(cfg, spec.name)
        if sess is None:
            return {"active": False, "config_index": idx, "stderr": [], "session": None}
        protected = self._session_scrub_values(sess)
        ping_ms = None
        if params.get("ping") is True:
            ping_ms = sess.ping(timeout=min(self.timeout, 5.0))
        return {
            "active": sess.is_alive(),
            "config_index": idx,
            "ping_ms": ping_ms,
            "session": scrub(sess.summary(), protected),
            "stderr": [scrub(line, protected) for line in sess.stderr_lines()],
        }

    def call(self, params: dict) -> dict:
        if (
            not self.allow_probes
            or params.get("confirm") is not True
            or params.get("revision") != self.revision
        ):
            raise PermissionError
        selectors = {"client_id", "config_path"}
        allowed = selectors | {
            "revision",
            "confirm",
            "config_index",
            "server_name",
            "tool_name",
            "arguments",
        }
        if params.keys() - allowed or not params.keys() & selectors:
            raise ValueError
        for field in ("server_name", "tool_name", *selectors.intersection(params)):
            value = params.get(field)
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise ValueError
        if not isinstance(params.get("arguments"), dict) or (
            "config_index" in params and type(params["config_index"]) is not int
        ):
            raise ValueError
        matches = [
            cfg
            for i, cfg in enumerate(self.configs)
            if params.get("config_index", i) == i
            and params.get("client_id", cfg.client_id) == cfg.client_id
            and params.get("config_path", str(cfg.path)) == str(cfg.path)
        ]
        if len(matches) != 1:
            raise ValueError
        cfg = matches[0]
        spec = cfg.servers.get(params["server_name"])
        if (
            cfg.parse_error
            or not cfg.exists
            or not cfg.revision
            or not cfg.execution_allowed
            or spec is None
            or spec.disabled
            or bool(spec.invalid_fields())
            or spec.transport == "unknown"
        ):
            raise ValueError
        resolved = resolve_server_launch(
            cfg,
            spec,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        if resolved.launch_blocked_reason:
            raise ValueError(resolved.launch_blocked_reason)
        check_current(cfg)
        tool = ToolCall(params["tool_name"], params["arguments"])
        result = run_tool(cfg, spec, tool, self.timeout, extra=protected_values(self.configs))
        return {
            "ok": not result["isError"],
            "latency_ms": result["latency_ms"],
            "is_error": result["isError"],
            "content": result.get("content", []),
            "stderr": result.get("stderr"),
            "error": result.get("error"),
        }

    def _sessions_summary(self):
        if not self.allow_probes:
            return []
        protected = self._session_scrub_values()
        by_scoped = {
            (cfg.client_id, str(cfg.path), cfg.scope): i for i, cfg in enumerate(self.configs)
        }
        by_path = {str(cfg.path): i for i, cfg in enumerate(self.configs)}
        rows = []
        for item in self.pool.status():
            cpath = item.pop("config_path", "")
            scope = item.pop("scope", "global")
            idx = by_scoped.get((item.get("client_id", ""), cpath, scope))
            if idx is None:
                idx = by_path.get(cpath)
            if idx is None:
                continue
            rows.append({"config_index": idx, **scrub(item, protected)})
        return rows

    def _tools(self):
        if not self.allow_probes or not self.probes:
            return []
        protected = protected_values(self.configs)
        by_scoped = {
            (cfg.client_id, str(cfg.path), cfg.scope): i for i, cfg in enumerate(self.configs)
        }
        by_path = {(cfg.client_id, str(cfg.path)): i for i, cfg in enumerate(self.configs)}
        tools = []
        for probe in self.probes:
            index = by_scoped.get((probe.client_id, probe.config_path, probe.scope))
            if index is None:
                index = by_path.get((probe.client_id, probe.config_path))
            if index is None or not probe.ok:
                continue
            for tool in probe.tools:
                safe = scrub_tool(
                    {
                        "server_name": probe.server_name,
                        "tool_name": tool.name,
                        "inputSchema": tool.input_schema,
                    },
                    {},
                    self.configs[index],
                    extra=protected,
                )
                tools.append(
                    {
                        **safe,
                        "client_id": probe.client_id,
                        "config_index": index,
                        "tokens": tool.estimated_tokens,
                        "callable": safe["server_name"] == probe.server_name
                        and safe["tool_name"] == tool.name,
                    }
                )
        return tools

    def _dashboard_scrub_values(self) -> tuple[str, ...]:
        """Secrets + local paths/filenames/executables that must never appear in Web state."""
        vals: set[str] = set(protected_values(self.configs))
        for res in self.resolutions.values():
            vals.update(res.secret_values)
        for cfg in self.configs:
            for item in (
                str(cfg.path),
                cfg.path.name,
                str(cfg.path.parent),
                cfg.path.parent.name,
            ):
                if item and len(item) >= 3 and item not in ("/", "\\", "."):
                    vals.add(item)
            for spec in cfg.servers.values():
                if spec.command and ("/" in spec.command or "\\" in spec.command):
                    vals.add(spec.command)
                    vals.add(Path(spec.command).name)
        return tuple(sorted(vals, key=len, reverse=True))

    def _safe_results(self):
        protected = protected_values(self.configs)
        scrub_vals = self._dashboard_scrub_values()

        def clean(name):
            return scrub(name, protected)

        issues = []
        detailed_messages: list[str] = []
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
            safe_detail = (
                rule.title
                if issue.code in ("MCP001", "MCP004", "MCP005", "MCP006", "WIN002")
                else scrub(issue.message, scrub_vals)
            )
            detailed_messages.append(safe_detail)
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
                    tool_names=[clean(n) for n in p.tool_names],
                    duplicate_tool_names=tuple(clean(n) for n in p.duplicate_tool_names),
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
        return issues, detailed_messages, probes, audit_probes(probes, budget=self.budget)

    def export(self, ext: str) -> str:
        issues, _, probes, audit = self._safe_results()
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

    def why_tool(self, params: dict) -> dict:
        """Pure-static / cached-probe tool visibility query; NEVER launches probes."""
        tool_name = params.get("tool_name")
        if (
            not isinstance(tool_name, str)
            or not tool_name.strip()
            or not tool_name.isprintable()
            or "\x00" in tool_name
            or len(tool_name) > 256
        ):
            raise ValueError("Invalid tool name.")
        issues, detailed_messages, probes, _ = self._safe_results()
        scrub_vals = self._dashboard_scrub_values()
        diag_issues = [
            replace(i, message=detail) for i, detail in zip(issues, detailed_messages)
        ]
        diagnoses, probe_coverage = build_diagnoses(
            self.configs,
            diag_issues,
            probes,
            self.resolutions,
            probe_requested=self.probes_requested,
            include_paths=False,
            why_tool=tool_name,
        )
        return {
            "tool_name": scrub(tool_name, scrub_vals),
            "diagnoses": scrub(diagnoses, scrub_vals),
            "probeCoverage": scrub(probe_coverage, scrub_vals),
        }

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
        issues, detailed_messages, probes, audit = self._safe_results()
        scrub_vals = self._dashboard_scrub_values()
        protected = protected_values(self.configs)

        issue_rows = [
            {
                "code": i.code,
                "client": i.client_id,
                "server": i.server_name,
                "severity": i.severity,
                "detail": detail,
            }
            for i, detail in zip(issues, detailed_messages)
        ]
        for p in probes:
            if not p.ok:
                issue_rows.append(
                    {
                        "code": PROBE001.code,
                        "client": p.client_id,
                        "server": p.server_name,
                        "severity": "error",
                        "detail": PROBE001.title,
                    }
                )
        issue_rows.sort(key=lambda i: ["error", "warning", "info"].index(i["severity"]))

        # Compute per-target capabilities and 8-stage diagnoses (path-free & secret-scrubbed)
        capabilities = [
            {
                scrub(name, protected): scrub(
                    target_capability(
                        cfg,
                        spec,
                        allow_writes=self.allow_writes,
                        allow_probes=self.allow_probes,
                        resolved=self.resolutions.get((idx, name)),
                        ignored_env=self.policy.ignored_env,
                        overrides=self.policy.profile_overrides,
                    ),
                    scrub_vals,
                )
                for name, spec in cfg.servers.items()
            }
            for idx, cfg in enumerate(self.configs)
        ]
        diag_issues = [
            replace(i, message=detail) for i, detail in zip(issues, detailed_messages)
        ]
        diagnoses, probe_coverage = build_diagnoses(
            self.configs,
            diag_issues,
            probes,
            self.resolutions,
            probe_requested=self.probes_requested,
            include_paths=False,
        )
        diagnoses = scrub(diagnoses, scrub_vals)
        probe_coverage = scrub(probe_coverage, scrub_vals)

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
            "tools": self._tools(),
            "sessions": self._sessions_summary(),
            "allowWrites": self.allow_writes,
            **(self.edits.controls() if self.edits else {}),
            "updated": self.updated,
            "revision": self.revision,
            "registry": {
                **{k: v.client_name for k, v in CLIENT_REGISTRY.items()},
                **{c.client_id: c.client_name for c in self.policy.clients},
            },
            "matrix": matrix,
            "capabilities": capabilities,
            "diagnoses": diagnoses,
            "probeCoverage": probe_coverage,
            "transports": [
                {
                    scrub(name, protected): spec.transport
                    for name, spec in c.servers.items()
                }
                for c in self.configs
            ],
            "ids": [c.client_id for c in self.configs],
            "active": sum(not s.disabled for c in self.configs for s in c.servers.values()),
            "issues": issue_rows,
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
