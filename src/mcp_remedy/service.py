"""Unified application service layer shared by CLI, Web dashboard and MCP serve mode."""

from __future__ import annotations

import base64
import json
import os
import shlex
from pathlib import Path
from typing import Any

from .backup import list_backups
from .clients import list_profiles
from .counting import select_counter
from .diagnostics import diagnose_configs
from .discovery import discover_configs, resolve_endpoint
from .explain import build_diagnoses
from .fixer import plan_fixes
from .handshake import probe_configs
from .matrix import server_matrix
from .models import ClientConfig
from .mutations import (
    FixServer,
    PatchServer,
    ServerPatch,
    UpsertServer,
    apply_plan,
    plan_mutations,
)
from .policy import DEFAULT, Policy
from .redaction import protected_values, scrub, scrub_tool
from .resolver import resolve_configs, resolve_remote_oauth_url, resolve_server_launch
from .rules import list_rules
from .sessions import MCPSession, OAuthTokenStore, SessionAuthChangedError, SessionPool
from .snapshot import snapshot_configs
from .sync import compare_configs, plan_sync
from .templates import list_templates
from .tokens import audit_probes
from .tool_checks import probe_issues

DISPLAY_LIMIT = 16_384
TRUNCATED = "[truncated]"


def summarize_content_block(block: dict[str, Any]) -> dict[str, Any]:
    kind = block.get("type")
    if kind not in ("image", "audio", "resource"):
        return block
    item = block.get("resource", block) if kind == "resource" else block
    if not isinstance(item, dict):
        item = {}
    mime = item.get("mimeType")
    summary: dict[str, Any] = {
        "type": kind,
        "mimeType": mime if isinstance(mime, str) else "unknown",
    }
    encoded = item.get("blob" if kind == "resource" else "data")
    size = None
    if isinstance(encoded, str):
        try:
            size = len(base64.b64decode(encoded, validate=True))
        except ValueError:
            pass
    elif kind == "resource" and isinstance(item.get("text"), str):
        size = len(item["text"].encode("utf8", errors="replace"))
    return {**summary, "bytes": size}


def summarize_resource_content(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"uri": item.get("uri", "")}
    if isinstance(item.get("mimeType"), str):
        out["mimeType"] = item["mimeType"]
    if isinstance(item.get("blob"), str):
        size = None
        try:
            size = len(base64.b64decode(item["blob"], validate=True))
        except ValueError:
            pass
        out["blob_bytes"] = size
    elif isinstance(item.get("text"), str):
        text = item["text"]
        if len(text) > DISPLAY_LIMIT:
            text = text[:DISPLAY_LIMIT] + TRUNCATED
        out["text"] = text
    return out


def bound_live_output(data: dict[str, Any]) -> None:
    """Bound text collections, structured data and stderr without breaking JSON types."""
    remaining = DISPLAY_LIMIT
    for key in ("content", "contents", "messages"):
        items = data.get(key)
        if not isinstance(items, list):
            continue
        rem = remaining
        for index, item in enumerate(items):
            rem -= len(json.dumps(item, ensure_ascii=False))
            if rem < 0:
                if key == "content" and isinstance(item, dict):
                    text = item.get("text")
                    prefix = (
                        text[: max(0, rem + len(text))] if isinstance(text, str) else ""
                    )
                    items[index:] = [{"type": "text", "text": prefix + TRUNCATED}]
                else:
                    items[index:] = [{"truncated": True, "message": TRUNCATED}]
                break
    for key in ("structuredContent", "inputSchema"):
        if key in data and len(json.dumps(data[key], ensure_ascii=False)) > DISPLAY_LIMIT:
            data[key] = {"message": TRUNCATED}
    for key in ("stderr", "error"):
        if isinstance(data.get(key), str) and len(data[key]) > DISPLAY_LIMIT:
            data[key] = data[key][:DISPLAY_LIMIT] + TRUNCATED


def _cli_edit_preview(target: str, server: str, patch: ServerPatch) -> str:
    parts = ["mcp-remedy", "edit", server, "--to", target]
    if patch.clear_command:
        parts.append("--clear-command")
    elif patch.command is not None:
        parts.extend(["--command", patch.command])
    if patch.clear_args:
        parts.append("--clear-args")
    elif patch.args is not None:
        for arg in patch.args:
            parts.append(f"--arg={arg}" if arg.startswith("-") else "--arg")
            if not arg.startswith("-"):
                parts.append(arg)
    for arg in patch.add_args:
        parts.append(f"--add-arg={arg}" if arg.startswith("-") else "--add-arg")
        if not arg.startswith("-"):
            parts.append(arg)
    for arg in patch.remove_args:
        parts.append(f"--remove-arg={arg}" if arg.startswith("-") else "--remove-arg")
        if not arg.startswith("-"):
            parts.append(arg)
    for key, _ in patch.set_env:
        parts.extend(["--set-env", f"{key}=<VALUE>"])
    for key in patch.unset_env:
        parts.extend(["--unset-env", key])
    if patch.clear_url:
        parts.append("--clear-url")
    elif patch.url is not None:
        parts.extend(["--url", patch.url])
    for key, _ in patch.set_headers:
        parts.extend(["--set-header", f"{key}=<VALUE>"])
    for key in patch.unset_headers:
        parts.extend(["--unset-header", key])
    if patch.clear_cwd:
        parts.append("--clear-cwd")
    elif patch.cwd is not None:
        parts.extend(["--cwd", patch.cwd])
    if patch.transport is not None:
        parts.extend(["--transport", patch.transport])
    return " ".join(shlex.quote(p) for p in parts)


class RemedyService:
    """Central use-case facade shared across CLI, Web dashboard and MCP serve."""

    def __init__(
        self,
        policy: Policy = DEFAULT,
        *,
        pool: SessionPool | None = None,
        oauth: OAuthTokenStore | None = None,
    ) -> None:
        self.policy = policy
        self.oauth = oauth or (pool.oauth if pool else OAuthTokenStore())
        self.pool = pool or SessionPool(oauth_store=self.oauth)

    def discover(
        self,
        *,
        clients: list[str] | None = None,
        workspace: Path | None = None,
        workspace_only: bool = False,
        include_missing: bool = False,
    ) -> list[ClientConfig]:
        return discover_configs(
            clients=clients,
            workspace=workspace,
            workspace_only=workspace_only,
            include_missing=include_missing,
            extra=self.policy.clients,
            overrides=self.policy.profile_overrides,
        )

    def endpoint(self, value: str) -> ClientConfig:
        return resolve_endpoint(
            value, extra=self.policy.clients, overrides=self.policy.profile_overrides
        )

    def scan(self, configs: list[ClientConfig]) -> dict[str, Any]:
        return scrub({"configs": [c.to_dict() for c in configs]}, protected_values(configs))

    def check(
        self,
        configs: list[ClientConfig],
        *,
        probe: bool = False,
        deep: bool = False,
        server: str | None = None,
        timeout: float = 8.0,
        jobs: int = 1,
        strip_stderr: bool = False,
        explain: bool = False,
        why_tool: str | None = None,
    ) -> dict[str, Any]:
        env_snapshot = dict(os.environ)
        resolutions = resolve_configs(
            configs,
            env=env_snapshot,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        extra_secrets = tuple(
            sorted(
                {s for res in resolutions.values() for s in res.secret_values},
                key=len,
                reverse=True,
            )
        )
        static_issues = diagnose_configs(
            configs,
            ignored_env=self.policy.ignored_env,
            resolutions=resolutions,
            env=env_snapshot,
        )
        probes = (
            probe_configs(
                configs,
                server=server,
                timeout=timeout,
                jobs=jobs,
                deep=deep,
                resolutions=resolutions,
                env=env_snapshot,
            )
            if (probe or deep)
            else []
        )
        issues = self.policy.apply(configs, static_issues + probe_issues(probes))
        summaries = [
            {**p.to_dict(), "stderr": None} if strip_stderr else p.to_dict() for p in probes
        ]
        failed = [p for p in summaries if not p["ok"]]
        all_secrets = (*protected_values(configs), *extra_secrets)
        payload: dict[str, Any] = {
            "configs": [c.to_dict() for c in configs],
            "issues": [i.to_dict() for i in issues],
            "probes": summaries,
            "audit": audit_probes(probes).to_dict() if probes else None,
            "summary": {
                "errors": len(failed) + sum(i.severity == "error" for i in issues),
                "warnings": sum(i.severity == "warning" for i in issues),
            },
        }
        if explain or why_tool is not None:
            diagnoses, probe_coverage = build_diagnoses(
                configs,
                issues,
                probes,
                resolutions,
                probe_requested=bool(probe or deep),
                server=server,
                why_tool=why_tool,
            )
            payload["diagnoses"] = diagnoses
            payload["probe_coverage"] = probe_coverage
        return scrub(payload, all_secrets)

    def explain(
        self,
        configs: list[ClientConfig],
        *,
        server: str | None = None,
        why_tool: str | None = None,
    ) -> dict[str, Any]:
        """Pure static 8-stage explanation: never launches processes or contacts networks."""
        env_snapshot = dict(os.environ)
        resolutions = resolve_configs(
            configs,
            env=env_snapshot,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        extra_secrets = tuple(
            sorted(
                {s for res in resolutions.values() for s in res.secret_values},
                key=len,
                reverse=True,
            )
        )
        static_issues = diagnose_configs(
            configs,
            ignored_env=self.policy.ignored_env,
            resolutions=resolutions,
            env=env_snapshot,
        )
        issues = self.policy.apply(configs, static_issues)
        diagnoses, probe_coverage = build_diagnoses(
            configs,
            issues,
            [],
            resolutions,
            probe_requested=False,
            server=server,
            why_tool=why_tool,
        )
        all_secrets = (*protected_values(configs), *extra_secrets)
        return scrub(
            {
                "configs": [c.to_dict() for c in configs],
                "issues": [i.to_dict() for i in issues],
                "diagnoses": diagnoses,
                "probe_coverage": probe_coverage,
                "summary": {
                    "errors": sum(i.severity == "error" for i in issues),
                    "warnings": sum(i.severity == "warning" for i in issues),
                },
            },
            all_secrets,
        )

    def audit(
        self,
        configs: list[ClientConfig],
        *,
        timeout: float = 8.0,
        jobs: int = 1,
        budget: int = 12000,
        context_window: int = 128000,
        tokenizer: str = "estimated",
        require_exact: bool = False,
        heavy_threshold: int = 400,
    ) -> dict[str, Any]:
        counter = select_counter(tokenizer, require_exact)
        env_snapshot = dict(os.environ)
        resolutions = resolve_configs(
            configs,
            env=env_snapshot,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        extra_secrets = tuple(
            sorted(
                {s for res in resolutions.values() for s in res.secret_values},
                key=len,
                reverse=True,
            )
        )
        skipped_untrusted = [c for c in configs if not c.execution_allowed]
        probes = probe_configs(
            configs,
            server=None,
            timeout=timeout,
            jobs=jobs,
            deep=False,
            counter=counter,
            resolutions=resolutions,
            env=env_snapshot,
        )
        summaries = [{**p.to_dict(), "stderr": None} for p in probes]
        failed = [p for p in summaries if not p["ok"]]
        errors = [c.parse_error for c in configs if c.parse_error]
        audit = audit_probes(
            probes,
            budget=budget,
            counter=counter,
            context_window=context_window,
            heavy_tool_threshold=heavy_threshold,
        )
        all_secrets = (*protected_values(configs), *extra_secrets)
        return scrub(
            {
                "audit": audit.to_dict(),
                "complete": not failed and not errors and not skipped_untrusted,
                "failed_probes": failed,
                "parse_errors": errors,
            },
            all_secrets,
        )

    def matrix(self, configs: list[ClientConfig]) -> dict[str, Any]:
        return server_matrix(configs)

    def diff(self, source_target: str, target_target: str) -> dict[str, Any]:
        configs = [self.endpoint(source_target), self.endpoint(target_target)]
        if any(not c.exists or c.parse_error for c in configs):
            raise ValueError("Unreadable endpoint.")
        return scrub({"differences": compare_configs(*configs)}, protected_values(configs))

    def backups(self, configs: list[ClientConfig]) -> dict[str, Any]:
        return scrub(
            {"backups": [b.to_dict() for b in list_backups(configs)]},
            protected_values(configs),
        )

    def rules(self, code: str | None = None) -> dict[str, Any]:
        return list_rules(code, self.policy.rules)

    def clients(self, client_id: str | None = None) -> dict[str, Any]:
        extra = tuple(c.profile for c in self.policy.clients)
        return list_profiles(
            client_id, overrides=self.policy.profile_overrides, extra=extra
        )

    def templates(self) -> dict[str, Any]:
        return {"templates": list_templates(self.policy.templates or None)}

    def snapshot_schema(self, configs: list[ClientConfig]) -> dict[str, Any]:
        return snapshot_configs(configs)

    # ------------------------------------------------------------------
    # Controlled Mutation Planning (read-only) & Gated Execution
    # ------------------------------------------------------------------

    def plan_edit(self, target: str, server: str, patch_payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self.endpoint(target)
        patch = ServerPatch.from_mapping(patch_payload)
        plan = plan_mutations(cfg, [PatchServer(server, patch)])
        change = plan.changes[0]
        secrets = (*protected_values([cfg]), *plan.extra_secrets)
        payload: dict[str, Any] = {
            "action": "edit",
            "server": server,
            "target": str(cfg.path),
            "revision": cfg.revision,
            "dry_run": True,
            "changed": plan.changed,
            "before": change.before,
            "after": change.after,
            "updated_fields": list(change.updated_fields),
            "cli_command": _cli_edit_preview(target, server, patch),
        }
        if change.field_changes:
            payload["field_changes"] = [fc.to_dict() for fc in change.field_changes]
            payload["change_summary"] = change.change_summary()
        return scrub(payload, secrets)

    def apply_edit(
        self,
        target: str,
        server: str,
        patch_payload: dict[str, Any],
        *,
        expected_revision: str,
        confirm: bool,
        backup: bool = True,
    ) -> dict[str, Any]:
        if confirm is not True:
            raise PermissionError("Explicit confirm=true is required to apply edits.")
        cfg = self.endpoint(target)
        if not cfg.revision or cfg.revision != expected_revision:
            raise ValueError("Configuration revision mismatch. Run plan_edit again.")
        patch = ServerPatch.from_mapping(patch_payload)
        plan = plan_mutations(cfg, [PatchServer(server, patch)])
        res = apply_plan(plan, dry_run=False, backup=backup)
        self.pool.invalidate_path(str(cfg.path))
        change = res.changes[0]
        secrets = (*protected_values([cfg]), *plan.extra_secrets)
        payload: dict[str, Any] = {
            "action": "edit",
            "server": server,
            "target": str(cfg.path),
            "dry_run": False,
            "changed": res.changed,
            "before": change.before,
            "after": change.after,
            "updated_fields": list(change.updated_fields),
            "backup": str(res.backup) if res.backup else None,
        }
        if change.field_changes:
            payload["field_changes"] = [fc.to_dict() for fc in change.field_changes]
            payload["change_summary"] = change.change_summary()
        return scrub(payload, secrets)

    def plan_fix(self, target: str, *, extract_secrets: bool = False) -> dict[str, Any]:
        cfg = self.endpoint(target)
        if not cfg.exists or cfg.parse_error:
            raise ValueError("Select a readable configuration.")
        updated, actions = plan_fixes(cfg, extract_secrets=extract_secrets)
        by_server: dict[str, list] = {}
        for act in actions:
            by_server.setdefault(act.server_name, []).append(act)
        if by_server:
            ops = [
                FixServer(name, updated[name], tuple(acts)) for name, acts in by_server.items()
            ]
            plan_mutations(cfg, ops)
        return scrub(
            {
                "dry_run": True,
                "target": str(cfg.path),
                "actions": [a.to_dict() for a in actions],
                "backups": [],
                "required_env": sorted(
                    {
                        a.description.split()[1]
                        for a in actions
                        if a.code == "SEC001" and len(a.description.split()) > 1
                    }
                ),
            },
            protected_values([cfg]),
        )

    def plan_sync(
        self,
        source_target: str,
        target_target: str,
        *,
        only: set[str] | None = None,
        exclude: set[str] | None = None,
        overwrite: bool = False,
        include_disabled: bool = False,
    ) -> dict[str, Any]:
        source = self.endpoint(source_target)
        target = self.endpoint(target_target)
        if not source.exists or source.parse_error:
            raise ValueError("Source configuration is unreadable.")
        if target.exists and target.parse_error:
            raise ValueError("Target configuration is unreadable.")
        merged, actions = plan_sync(
            source,
            target,
            only=only,
            exclude=exclude,
            overwrite=overwrite,
            include_disabled=include_disabled,
        )
        ops = [
            UpsertServer(a.server_name, merged[a.server_name], overwrite=True, reason=a.reason)
            for a in actions
            if a.action != "skip"
        ]
        if ops:
            plan_mutations(target, ops)
        rows = []
        for a in actions:
            row = a.to_dict()
            if a.action != "skip" and a.server_name in source.servers:
                row["preview"] = source.servers[a.server_name].to_dict()
            rows.append(row)
        return scrub(
            {
                "dry_run": True,
                "source": str(source.path),
                "target": str(target.path),
                "actions": rows,
                "backup": None,
            },
            protected_values([source, target]),
        )

    # ------------------------------------------------------------------
    # Live Session Operations (Tools, Resources, Prompts)
    # ------------------------------------------------------------------

    def _with_session(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        timeout: float,
        persistent: bool,
        fn,
    ):
        if not cfg.execution_allowed:
            raise PermissionError(
                f"{cfg.client_name} project config requires explicit --file selection before launching."
            )
        env_snapshot = dict(os.environ)
        if persistent:
            session = self.pool.acquire(
                cfg,
                server_name,
                timeout=timeout,
                env=env_snapshot,
                ignored_env=self.policy.ignored_env,
                overrides=self.policy.profile_overrides,
            )
            return fn(session), session
        spec = cfg.servers.get(server_name)
        if spec is None:
            raise ValueError(f"Unknown server: {server_name}")
        if spec.disabled:
            raise ValueError(f"Server is disabled: {server_name}")
        resolved = resolve_server_launch(
            cfg,
            spec,
            env=env_snapshot,
            ignored_env=self.policy.ignored_env,
            overrides=self.policy.profile_overrides,
        )
        if resolved.launch_blocked_reason:
            raise ValueError(resolved.launch_blocked_reason)
        extra_headers = None
        has_static_auth = (
            bool(spec.raw.get("bearer_token_env_var"))
            or any(k.lower() == "authorization" for k, _ in resolved.headers)
            or (
                isinstance(spec.raw.get("env_http_headers"), dict)
                and any(
                    isinstance(k, str) and k.lower() == "authorization"
                    for k in spec.raw["env_http_headers"]
                )
            )
        )
        auth_validator = None
        if spec.transport in ("http", "sse") and spec.url and not has_static_auth:
            try:
                concrete_url = resolve_remote_oauth_url(
                    cfg,
                    spec,
                    env=env_snapshot,
                    ignored_env=self.policy.ignored_env,
                    overrides=self.policy.profile_overrides,
                )
            except ValueError:
                concrete_url = None
            if concrete_url:
                self.oauth.clear_last_header_fingerprint()
                extra_headers = self.oauth.header_for(
                    concrete_url, timeout=min(timeout, 10.0)
                )
                captured_fp = self.oauth.consume_last_header_fingerprint(concrete_url)
                matches, current_fp = self.oauth.verify_header_binding(
                    concrete_url, extra_headers, expected_fingerprint=captured_fp
                )
                if not matches:
                    raise SessionAuthChangedError(
                        "OAuth credentials changed before session connect; reconnect required."
                    )
                bound_url = concrete_url
                bound_headers = dict(extra_headers) if extra_headers else None
                auth_validator = (
                    lambda u=bound_url, h=bound_headers, fp=current_fp: (
                        self.oauth.verify_header_binding(u, h, expected_fingerprint=fp)[0]
                    )
                )
        session = MCPSession(
            cfg.client_id,
            spec,
            revision=cfg.revision,
            extra_headers=extra_headers,
            resolved=resolved,
            env=env_snapshot,
            auth_validator=auth_validator,
        )
        try:
            session.connect(timeout=timeout)
            return fn(session), session
        finally:
            session.close()

    def call_tool(
        self,
        cfg: ClientConfig,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        dry_run: bool = False,
        timeout: float = 15.0,
        persistent: bool = False,
        extra_secrets: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        data: dict[str, Any]
        schema = None
        stderr_text = None
        session_secrets: tuple[str, ...] = ()
        try:
            def _do(sess: MCPSession):
                return sess.call_tool(
                    tool_name, arguments, dry_run=dry_run, timeout=timeout
                )

            data, sess = self._with_session(
                cfg, server_name, timeout=timeout, persistent=persistent, fn=_do
            )
            session_secrets = sess.secret_values
            schema = next(
                (t.input_schema for t in sess.tools if t.name == tool_name), None
            )
            lines = sess.stderr_lines()
            stderr_text = "\n".join(lines).strip() or None
        except Exception as exc:  # noqa: BLE001
            suggestions = getattr(exc, "suggestions", None)
            data = {
                "server": server_name,
                "tool": tool_name,
                "dry_run": dry_run,
                "latency_ms": 0.0,
                "isError": True,
                "error": str(exc) or type(exc).__name__,
                "exit_code": 2 if suggestions is not None else 1,
            }
            if suggestions is not None:
                data["suggestions"] = suggestions
            active = self.pool.get_active(cfg, server_name) if persistent else None
            if active is not None:
                session_secrets = active.secret_values
                stderr_text = "\n".join(active.stderr_lines()).strip() or None
            elif server_name in cfg.servers:
                session_secrets = resolve_server_launch(
                    cfg,
                    cfg.servers[server_name],
                    ignored_env=self.policy.ignored_env,
                    overrides=self.policy.profile_overrides,
                ).secret_values

        if "content" in data:
            data["content"] = [summarize_content_block(b) for b in data["content"]]
        if stderr_text and data.get("exit_code"):
            data["stderr"] = stderr_text
        safe = scrub_tool(
            data,
            arguments,
            cfg,
            extra=(*extra_secrets, *session_secrets),
            input_schema=schema,
        )
        bound_live_output(safe)
        return safe

    def list_resources(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        timeout: float = 15.0,
        persistent: bool = False,
        extra_secrets: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        session_secrets: tuple[str, ...] = ()
        try:
            def _do(sess: MCPSession):
                return {
                    "server": server_name,
                    "resources": list(sess.resources),
                    "isError": False,
                    "exit_code": 0,
                }

            data, sess = self._with_session(
                cfg, server_name, timeout=timeout, persistent=persistent, fn=_do
            )
            session_secrets = sess.secret_values
        except Exception as exc:  # noqa: BLE001
            data = {
                "server": server_name,
                "resources": [],
                "isError": True,
                "error": str(exc) or type(exc).__name__,
                "exit_code": 1,
            }
            active = self.pool.get_active(cfg, server_name) if persistent else None
            if active is not None:
                session_secrets = active.secret_values
        safe = scrub_tool(data, {}, cfg, extra=(*extra_secrets, *session_secrets))
        bound_live_output(safe)
        return safe

    def read_resource(
        self,
        cfg: ClientConfig,
        server_name: str,
        uri: str,
        *,
        timeout: float = 15.0,
        persistent: bool = False,
        extra_secrets: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        session_secrets: tuple[str, ...] = ()
        try:
            def _do(sess: MCPSession):
                return sess.read_resource(uri, timeout=timeout)

            data, sess = self._with_session(
                cfg, server_name, timeout=timeout, persistent=persistent, fn=_do
            )
            session_secrets = sess.secret_values
            data["contents"] = [summarize_resource_content(c) for c in data.get("contents", [])]
        except Exception as exc:  # noqa: BLE001
            data = {
                "server": server_name,
                "uri": uri,
                "latency_ms": 0.0,
                "isError": True,
                "error": str(exc) or type(exc).__name__,
                "exit_code": 1,
            }
            active = self.pool.get_active(cfg, server_name) if persistent else None
            if active is not None:
                session_secrets = active.secret_values
        safe = scrub_tool(data, {"uri": uri}, cfg, extra=(*extra_secrets, *session_secrets))
        bound_live_output(safe)
        return safe

    def list_prompts(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        timeout: float = 15.0,
        persistent: bool = False,
        extra_secrets: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        session_secrets: tuple[str, ...] = ()
        try:
            def _do(sess: MCPSession):
                return {
                    "server": server_name,
                    "prompts": list(sess.prompts),
                    "isError": False,
                    "exit_code": 0,
                }

            data, sess = self._with_session(
                cfg, server_name, timeout=timeout, persistent=persistent, fn=_do
            )
            session_secrets = sess.secret_values
        except Exception as exc:  # noqa: BLE001
            data = {
                "server": server_name,
                "prompts": [],
                "isError": True,
                "error": str(exc) or type(exc).__name__,
                "exit_code": 1,
            }
            active = self.pool.get_active(cfg, server_name) if persistent else None
            if active is not None:
                session_secrets = active.secret_values
        safe = scrub_tool(data, {}, cfg, extra=(*extra_secrets, *session_secrets))
        bound_live_output(safe)
        return safe

    def get_prompt(
        self,
        cfg: ClientConfig,
        server_name: str,
        prompt_name: str,
        arguments: dict[str, str] | None = None,
        *,
        timeout: float = 15.0,
        persistent: bool = False,
        extra_secrets: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        args_map = arguments or {}
        session_secrets: tuple[str, ...] = ()
        try:
            def _do(sess: MCPSession):
                return sess.get_prompt(prompt_name, args_map, timeout=timeout)

            data, sess = self._with_session(
                cfg, server_name, timeout=timeout, persistent=persistent, fn=_do
            )
            session_secrets = sess.secret_values
            for msg in data.get("messages", []):
                content = msg.get("content")
                if isinstance(content, dict) and "type" in content:
                    msg["content"] = summarize_content_block(content)
                elif isinstance(content, list):
                    msg["content"] = [
                        summarize_content_block(b) if isinstance(b, dict) else b
                        for b in content
                    ]
        except Exception as exc:  # noqa: BLE001
            suggestions = getattr(exc, "suggestions", None)
            data = {
                "server": server_name,
                "prompt": prompt_name,
                "latency_ms": 0.0,
                "isError": True,
                "error": str(exc) or type(exc).__name__,
                "exit_code": 2 if suggestions is not None else 1,
            }
            if suggestions is not None:
                data["suggestions"] = suggestions
            active = self.pool.get_active(cfg, server_name) if persistent else None
            if active is not None:
                session_secrets = active.secret_values
        safe = scrub_tool(data, args_map, cfg, extra=(*extra_secrets, *session_secrets))
        bound_live_output(safe)
        return safe

    def close(self) -> None:
        self.pool.close_all()
