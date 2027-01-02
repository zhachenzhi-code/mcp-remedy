"""Unified 8-stage diagnosis, probe coverage, and per-target capability model.

Shared across CLI (--explain), Web control plane (capabilities + diagnostics), and MCP
serve (check_configs explain + pure static explain_configs). Never launches processes,
never contacts networks, and never exposes plaintext secret values.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .clients import profile_for
from .models import ClientConfig, DiagnosticIssue, HandshakeResult, ServerSpec
from .resolver import ResolvedLaunch, resolve_server_launch
from .visibility import analyze_target_visibility

StageId = Literal[
    "discovery",
    "parse",
    "input_resolution",
    "executable_lookup",
    "launch_or_connect",
    "auth",
    "negotiation",
    "inventory",
]
StageStatus = Literal["passed", "failed", "not_run", "not_applicable", "unknown"]

STAGE_ORDER: tuple[StageId, ...] = (
    "discovery",
    "parse",
    "input_resolution",
    "executable_lookup",
    "launch_or_connect",
    "auth",
    "negotiation",
    "inventory",
)


def _reason_texts(
    code: str,
    cfg: ClientConfig,
    spec: ServerSpec,
    resolved: ResolvedLaunch | None,
) -> tuple[str, str, str, str]:
    """Return (reason_en, reason_zh, next_step_en, next_step_zh) with concrete non-secret IDs."""
    if code == "invalid_config":
        return (
            "Configuration or server definition has structural errors.",
            "配置文件或服务定义存在结构错误，无法执行。",
            "Fix the reported syntax or field type errors before connecting.",
            "先修复报错的语法或字段类型错误，再尝试连接。",
        )
    if code == "disabled":
        return (
            "Server is disabled in configuration.",
            "该服务在配置中处于已停用状态。",
            "Enable the server first if you want to probe or connect to it.",
            "如需探测或连接，请先启用该服务。",
        )
    if code == "host_trust_required":
        return (
            f"{cfg.client_name} project config requires host trust; automatic execution and editing are disabled.",
            f"该 {cfg.client_name} 项目配置尚未确认宿主信任，已禁止自动探测、连接与修改。",
            f"Confirm project trust in {cfg.client_name}, or pass --file explicitly to inspect this file.",
            f"请在 {cfg.client_name} 中确认项目信任，或显式传入 --file 指定该配置文件。",
        )
    if code == "nested_project_read_only":
        return (
            f"{cfg.client_name} project-local servers inside {cfg.path.name} are inspected read-only.",
            f"位于 {cfg.path.name} 内的 {cfg.client_name} 项目私有配置仅支持只读巡检与探测。",
            "Manage project-local entries using the host client CLI (e.g. `claude mcp`).",
            "请使用宿主客户端命令（例如 `claude mcp`）修改项目私有配置。",
        )
    if code == "undeclared_input":
        undeclared = resolved.undeclared_inputs() if resolved else []
        detail = ", ".join(
            dict.fromkeys(f"{r.field} (${{input:{r.var_name}}})" for r in undeclared)
        )
        return (
            f"Undeclared VS Code input reference: {detail}.",
            f"引用了未声明的 VS Code 输入变量：{detail}。",
            "Add the missing id to the file's top-level inputs array or fix the typo.",
            "在文件顶层 inputs 数组补充对应 id，或修正拼写错误。",
        )
    if code == "host_input":
        inputs = resolved.host_inputs() if resolved else []
        detail = ", ".join(
            dict.fromkeys(f"{r.field} (${{input:{r.var_name}}})" for r in inputs)
        )
        return (
            f"Requires interactive input from VS Code host: {detail}.",
            f"需要由 VS Code 宿主交互提供输入值：{detail}。",
            "Launch through VS Code, or test against a controlled copy with concrete test values.",
            "请通过 VS Code 启动，或使用带测试值的独立副本进行探测。",
        )
    if code == "diverging_candidates":
        cands = ", ".join(
            resolved.diverging_candidates
            if resolved and resolved.diverging_candidates
            else cfg.candidate_clients
        )
        return (
            f"Shared config resolves differently across {cands}.",
            f"共享配置文件在多个客户端（{cands}）下解析结果不一致。",
            "Select one target client explicitly with --client ID.",
            "请使用 --client 显式指定目标客户端后再连接或探测。",
        )
    if code == "empty_command":
        return (
            "Resolved launch command is empty.",
            "解析后的启动命令为空，无法启动进程。",
            "Set a non-empty command or provide a valid environment value.",
            "请设置非空启动命令，或提供有效的环境变量值。",
        )
    if code in ("unresolved_command", "unresolved_cwd", "unresolved_url"):
        field_name = code.removeprefix("unresolved_")
        bad = (
            [r for r in resolved.references if r.field == field_name and r.status != "resolved"]
            if resolved
            else []
        )
        names = ", ".join(dict.fromkeys(r.var_name for r in bad)) or field_name
        return (
            f"Cannot determine {field_name}: unresolved reference ({names}).",
            f"无法确定 {field_name}：存在未解析引用（{names}）。",
            f"Set {names} in the launching environment or use an explicit path/URL.",
            f"请在启动环境中设置 {names}，或改用明确路径/地址。",
        )
    if code == "probes_disabled":
        return (
            "Live probes and sessions are disabled in this UI session.",
            "当前控制台会话未开启实时探测权限。",
            "Restart with mcp-remedy ui --allow-probes for trusted configs.",
            "如配置可信，请使用 mcp-remedy ui --allow-probes 重新启动。",
        )
    if code == "read_only":
        return (
            "Configuration writes are disabled in this UI session.",
            "当前控制台处于只读模式，不允许写入配置。",
            "Restart with mcp-remedy ui --allow-writes to enable editing.",
            "如需修改配置，请使用 mcp-remedy ui --allow-writes 重新启动。",
        )
    return ("Ready.", "可执行。", "", "")


def target_capability(
    cfg: ClientConfig,
    spec: ServerSpec,
    *,
    allow_writes: bool,
    allow_probes: bool,
    resolved: ResolvedLaunch | None = None,
    ignored_env: tuple[str, ...] = (),
    overrides: dict | None = None,
) -> dict[str, Any]:
    """Compute unified edit/probe/connect permissions and stable bilingual reason codes."""
    res = resolved or resolve_server_launch(
        cfg, spec, ignored_env=ignored_env, overrides=overrides
    )
    bad = (
        bool(cfg.parse_error)
        or not cfg.exists
        or bool(spec.invalid_fields())
        or spec.transport == "unknown"
    )
    can_edit = bool(
        allow_writes and cfg.write_allowed and not cfg.parse_error and cfg.exists and cfg.revision
    )

    reason_code = "ok"
    if bad:
        reason_code = "invalid_config"
    elif spec.disabled:
        reason_code = "disabled"
    elif not cfg.execution_allowed or cfg.host_trust_required:
        reason_code = "host_trust_required"
    elif res.block_code:
        reason_code = res.block_code
    elif not allow_probes:
        reason_code = "probes_disabled"

    can_live = reason_code == "ok" and allow_probes
    edit_reason_code = (
        "ok"
        if can_edit
        else (
            "host_trust_required"
            if cfg.host_trust_required
            else (
                "nested_project_read_only"
                if not cfg.write_allowed
                else ("invalid_config" if cfg.parse_error or not cfg.exists else "read_only")
            )
        )
    )
    r_en, r_zh, next_en, next_zh = _reason_texts(reason_code, cfg, spec, res)
    er_en, er_zh, _, _ = _reason_texts(edit_reason_code, cfg, spec, res)
    return {
        "can_edit": can_edit,
        "can_probe": can_live,
        "can_connect": can_live,
        "reason_code": reason_code,
        "reason_en": r_en,
        "reason_zh": r_zh,
        "next_step_en": next_en,
        "next_step_zh": next_zh,
        "edit_reason_code": edit_reason_code,
        "edit_reason_en": er_en,
        "edit_reason_zh": er_zh,
    }


def _probe_was_attempted(probe: HandshakeResult | None, resolved: ResolvedLaunch | None) -> bool:
    """True only when a subprocess launch or network request was genuinely attempted."""
    if probe is None:
        return False
    if probe.execution_state in ("not_attempted", "preflight_blocked"):
        return False
    return not (
        not probe.ok
        and resolved is not None
        and resolved.launch_blocked_reason
        and probe.error == resolved.launch_blocked_reason
    )


def _fallback_probe_failure(probe: HandshakeResult) -> tuple[str, str]:
    """Legacy fallback classification ONLY for synthetic HandshakeResults without telemetry."""
    err = (probe.error or "").lower()
    if any(
        k in err
        for k in ("http 401", "http 403", "bearer", "oauth", "insufficient scope", "credentials")
    ):
        return "auth", "auth_failed"
    if any(k in err for k in ("tools/list", "resources/list", "prompts/list")):
        return "inventory", "inventory_failed"
    if "ping:" in err:
        return "ping", "ping_failed"
    if any(
        k in err
        for k in (
            "initialize",
            "server/discover",
            "protocol",
            "json-rpc",
            "jsonrpc",
            "closed stdout before",
            "timed out waiting for initialize",
        )
    ):
        return "negotiation", "negotiation_failed"
    return "launch_or_connect", "launch_failed"


def _failure_kind_and_reason(probe: HandshakeResult) -> tuple[str, str]:
    """Map structured probe telemetry to (failure_kind, reason_code)."""
    if probe.failure_kind:
        mapping = {
            "preflight_blocked": probe.block_code or "preflight_blocked",
            "launch_or_connect": "launch_failed",
            "auth": "auth_failed",
            "negotiation": "negotiation_failed",
            "inventory": "inventory_failed",
            "ping": "ping_failed",
            "tool_call": "tool_call_failed",
        }
        return probe.failure_kind, mapping.get(probe.failure_kind, "probe_failed")
    return _fallback_probe_failure(probe)


def _build_evidence(
    server_issues: list[DiagnosticIssue],
    resolved: ResolvedLaunch | None,
    probe: HandshakeResult | None,
    *,
    attempted: bool,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    active_codes = {i.code for i in server_issues}

    def _add(code: str, field: str, detail: str) -> None:
        key = (code, field, detail)
        if key not in seen:
            seen.add(key)
            items.append({"code": code, "field": field, "detail": detail})

    if resolved is not None:
        if "MCP013" in active_codes:
            for ref in resolved.undeclared_inputs():
                _add("MCP013", ref.field, f"undeclared VS Code input '{ref.var_name}'")
        for ref in resolved.host_inputs():
            _add("HOST_INPUT", ref.field, f"declared VS Code interactive input '{ref.var_name}'")
        if "SEC007" in active_codes:
            for ref in resolved.references:
                if ref.status in ("unset", "empty") and ref.syntax != "vscode_input":
                    _add(
                        "SEC007",
                        ref.field,
                        f"environment variable '{ref.var_name}' is {ref.status}",
                    )
        if "MCP015" in active_codes and resolved.diverging_candidates:
            _add(
                "MCP015",
                "config",
                "diverging interpretations across: " + ", ".join(resolved.diverging_candidates),
            )

    for issue in server_issues:
        if issue.code in ("MCP013", "SEC007", "MCP015") and any(
            it["code"] == issue.code for it in items
        ):
            continue
        _add(issue.code, issue.server_name or "config", issue.message)

    if probe is not None and attempted:
        if probe.ok:
            if probe.non_json_stdout_count > 0 and "PROTO005" in active_codes:
                _add(
                    "PROTO005",
                    "stdout",
                    f"{probe.non_json_stdout_count} non-JSON stdout line(s) skipped during handshake",
                )
        elif probe.error:
            field_label = probe.failed_method or "live_probe"
            _add("PROBE001", field_label, probe.error)

    return items


@dataclass(frozen=True)
class _StaticEvaluation:
    """Single-source-of-truth post-policy static evaluation for one target."""

    idx: int
    cfg: ClientConfig
    name: str
    spec: ServerSpec
    resolved: ResolvedLaunch | None
    srv_issues: tuple[DiagnosticIssue, ...]
    issue_codes: frozenset[str]
    static_stages: tuple[dict[str, str], ...]
    static_first_fail: str | None
    static_status: str  # "disabled" | "blocked" | "error" | "warning" | "ok"
    static_reason_code: str
    static_summary: str
    execution_eligibility: str
    has_static_err: bool
    has_static_warn: bool


def _evaluate_target_static(
    idx: int,
    cfg: ClientConfig,
    name: str,
    spec: ServerSpec,
    resolved: ResolvedLaunch | None,
    srv_issues: list[DiagnosticIssue],
) -> _StaticEvaluation:
    """Evaluate static health and execution eligibility once per target (post-policy)."""
    issue_codes = frozenset(i.code for i in srv_issues)
    cands = list(cfg.candidate_clients or (cfg.client_id,))

    disc_detail = f"Found {cfg.scope} config"
    if len(cands) > 1:
        disc_detail += f" (shared candidates: {', '.join(cands)})"
    if cfg.host_trust_required:
        disc_detail += "; host project trust unverified"

    parse_failed = (
        bool(issue_codes & {"MCP002", "MCP003", "MCP008"})
        or bool(spec.invalid_fields())
        or spec.transport == "unknown"
    )
    parse_status: StageStatus = "failed" if parse_failed else "passed"
    parse_detail = "Invalid server entry or fields." if parse_failed else "Valid server structure."

    # Input resolution stage
    if spec.disabled:
        in_status: StageStatus = "not_applicable"
        in_detail = "Server is disabled."
    elif parse_failed:
        in_status = "not_run"
        in_detail = "Blocked by parse error."
    elif resolved and resolved.block_code == "undeclared_input":
        in_status = "failed"
        in_detail = resolved.launch_blocked_reason or "Undeclared VS Code input."
    elif resolved and resolved.block_code == "host_input":
        in_status = "unknown"
        in_detail = resolved.launch_blocked_reason or "Requires VS Code interactive input."
    elif resolved and resolved.block_code in (
        "diverging_candidates",
        "unresolved_command",
        "empty_command",
        "unresolved_cwd",
        "unresolved_url",
    ):
        in_status = "failed"
        in_detail = resolved.launch_blocked_reason or "Unresolved launch input."
    elif "SEC007" in issue_codes:
        missing = ", ".join(resolved.missing_env_names()) if resolved else ""
        in_status = "unknown"
        in_detail = (
            f"Environment variable(s) unavailable in Remedy process ({missing}); "
            "host client environment may differ."
        )
    else:
        in_status = "passed"
        in_detail = "All recognized client references resolved cleanly."

    # Executable lookup stage
    if spec.disabled:
        exe_status: StageStatus = "not_applicable"
        exe_detail = "Server is disabled."
    elif spec.transport in ("http", "sse"):
        exe_status = "not_applicable"
        exe_detail = f"Remote {spec.transport} transport does not launch a local executable."
    elif parse_failed or in_status == "failed" or (resolved and resolved.block_code == "host_input"):
        exe_status = "not_run"
        exe_detail = "Blocked by earlier configuration or input issue."
    elif issue_codes & {"MCP004", "MCP005", "MCP006", "WIN002"}:
        exe_status = "failed"
        exe_detail = next(
            (i.message for i in srv_issues if i.code in {"MCP004", "MCP005", "MCP006", "WIN002"}),
            "Executable or working directory unavailable.",
        )
    else:
        exe_status = "passed"
        exe_detail = "Executable located in current environment."

    static_stages = (
        {"stage": "discovery", "status": "passed", "detail": disc_detail},
        {"stage": "parse", "status": parse_status, "detail": parse_detail},
        {"stage": "input_resolution", "status": in_status, "detail": in_detail},
        {"stage": "executable_lookup", "status": exe_status, "detail": exe_detail},
    )
    static_first_fail = next(
        (s["stage"] for s in static_stages if s["status"] == "failed"), None
    )

    # Probe-originated issues and cross-client drift (DUP001) are NOT single-target static defects:
    # DUP001 is emitted once on whichever config was scanned first, so excluding it from
    # single-target static_status keeps diagnosis & peer contrast strictly order-invariant.
    _NON_SINGLE_STATIC_CODES = {
        "PROTO001",
        "PROTO002",
        "PROTO003",
        "PROTO004",
        "PROTO005",
        "PROTO006",
        "SEC008",
        "PROBE001",
        "DUP001",
    }
    static_only_issues = [i for i in srv_issues if i.code not in _NON_SINGLE_STATIC_CODES]
    has_static_err = static_first_fail is not None or any(
        i.severity == "error" for i in static_only_issues
    )
    has_static_warn = any(i.severity == "warning" for i in static_only_issues)

    # Execution eligibility is strictly separate from static configuration health!
    if spec.disabled:
        eligibility = "disabled"
    elif parse_failed:
        eligibility = "invalid_config"
    elif not cfg.execution_allowed or cfg.host_trust_required:
        eligibility = "host_trust_required"
    elif resolved and resolved.block_code:
        eligibility = resolved.block_code
    else:
        eligibility = "allowed"

    # Compute authoritative post-policy static status & summary (NEVER masked by host trust!)
    if spec.disabled:
        static_status = "disabled"
        static_reason_code = "disabled"
        static_summary = "disabled"
    elif resolved and resolved.block_code in ("undeclared_input", "host_input", "diverging_candidates"):
        static_status = "blocked"
        static_reason_code = resolved.block_code
        static_summary = f"blocked:{resolved.block_code}"
    elif parse_failed:
        static_status = "error"
        static_reason_code = "parse_error"
        static_summary = "error:parse"
    elif has_static_err:
        static_status = "error"
        static_reason_code = "static_error"
        static_summary = f"error:{static_first_fail or 'static_error'}"
    elif has_static_warn:
        static_status = "warning"
        static_reason_code = "missing_env" if "SEC007" in issue_codes else "static_warning"
        static_summary = f"warning:{static_reason_code}"
    else:
        static_status = "ok"
        static_reason_code = "ok"
        static_summary = "valid_static"

    return _StaticEvaluation(
        idx=idx,
        cfg=cfg,
        name=name,
        spec=spec,
        resolved=resolved,
        srv_issues=tuple(srv_issues),
        issue_codes=issue_codes,
        static_stages=static_stages,
        static_first_fail=static_first_fail,
        static_status=static_status,
        static_reason_code=static_reason_code,
        static_summary=static_summary,
        execution_eligibility=eligibility,
        has_static_err=has_static_err,
        has_static_warn=has_static_warn,
    )


def _evaluate_live_stages(
    ev: _StaticEvaluation,
    probe: HandshakeResult | None,
    *,
    probe_requested: bool,
    attempted: bool,
) -> tuple[list[dict[str, str]], dict[str, dict[str, Any]] | None]:
    """Compute stages 5–8 and optional deep_checks strictly from structured execution facts."""
    cfg, spec, res = ev.cfg, ev.spec, ev.resolved
    auth_status: StageStatus = "not_applicable" if spec.transport == "stdio" else "not_run"
    auth_detail = (
        "Not applicable to stdio servers."
        if spec.transport == "stdio"
        else "Not run (probes not requested)."
    )
    launch_status: StageStatus = "not_run"
    if spec.disabled:
        launch_detail = "Server is disabled."
    elif probe_requested and (not cfg.execution_allowed or cfg.host_trust_required):
        launch_detail = (
            "Skipped: project config requires explicit --file selection (host trust unverified)."
        )
    elif probe_requested and res and res.launch_blocked_reason:
        launch_detail = "Stopped before launch: " + res.launch_blocked_reason
    elif probe_requested and probe is not None and not attempted:
        launch_detail = "Stopped before launch: " + (probe.error or "preflight check failed.")
    else:
        launch_detail = "Not run (--probe not requested)."

    neg_status: StageStatus = "not_run"
    neg_detail = "Not run."
    inv_status: StageStatus = "not_run"
    inv_detail = "Not run."
    deep_checks: dict[str, dict[str, Any]] | None = None

    if probe is None or not attempted:
        return [
            {"stage": "launch_or_connect", "status": launch_status, "detail": launch_detail},
            {"stage": "auth", "status": auth_status, "detail": auth_detail},
            {"stage": "negotiation", "status": neg_status, "detail": neg_detail},
            {"stage": "inventory", "status": inv_status, "detail": inv_detail},
        ], deep_checks

    completed = set(probe.completed_steps)
    err_msg = probe.error or "Live probe failed."
    caps = set(probe.advertised_capabilities)
    is_deep = probe.deep_requested or probe.ping_ms is not None or probe.failed_method in (
        "ping",
        "resources/list",
        "prompts/list",
    )

    if probe.ok:
        launch_status = "passed"
        launch_detail = f"Connected via {probe.transport} ({round(probe.latency_ms, 1)} ms)."
        if spec.transport in ("http", "sse"):
            auth_status = "passed"
            auth_detail = "No authentication rejection observed."
        neg_status = "passed"
        neg_detail = f"Negotiated MCP {probe.protocol_version or 'unknown'}."
        if probe.protocol_fallback:
            neg_detail += " (compatible fallback succeeded)"
        if probe.non_json_stdout_count > 0:
            neg_detail += (
                f" Warning: {probe.non_json_stdout_count} non-JSON stdout line(s) skipped."
            )
        if probe.inventory_state == "not_applicable" or probe.tools_capability_declared is False:
            if probe.resource_count is not None or probe.prompt_count is not None:
                inv_status = "passed"
                inv_detail = (
                    "Server did not advertise tools capability (tools/list not sent); "
                    f"listed {probe.resource_count or 0} resource(s), {probe.prompt_count or 0} prompt(s)."
                )
            else:
                inv_status = "not_applicable"
                inv_detail = "Server did not advertise tools capability; tools/list was not sent."
        elif probe.inventory_state == "complete_empty":
            inv_status = "passed"
            inv_detail = "Server advertised tools capability; tools/list completed with 0 tools."
            if probe.resource_count is not None or probe.prompt_count is not None:
                inv_detail += (
                    f" ({probe.resource_count or 0} resources, {probe.prompt_count or 0} prompts)"
                )
        elif probe.inventory_state == "complete_with_duplicates" and probe.duplicate_tool_names:
            inv_status = "passed"
            inv_detail = (
                f"Discovered {probe.tool_count or 0} tool(s) "
                f"(duplicate name(s): {', '.join(probe.duplicate_tool_names)})."
            )
            if probe.resource_count is not None or probe.prompt_count is not None:
                inv_detail += (
                    f" ({probe.resource_count or 0} resources, {probe.prompt_count or 0} prompts)"
                )
        else:
            inv_status = "passed"
            inv_detail = f"Discovered {probe.tool_count or 0} tool(s)."
            if probe.resource_count is not None or probe.prompt_count is not None:
                inv_detail += (
                    f" ({probe.resource_count or 0} resources, {probe.prompt_count or 0} prompts)"
                )
        if is_deep:
            deep_checks = {
                "ping": {
                    "status": "passed",
                    "detail": (
                        f"Ping succeeded ({round(probe.ping_ms, 1)} ms)."
                        if probe.ping_ms is not None
                        else "Ping succeeded."
                    ),
                },
                "resources": (
                    {
                        "status": "passed",
                        "detail": f"Listed {probe.resource_count or 0} resource(s).",
                    }
                    if ("resources" in caps or probe.resource_count is not None)
                    else {
                        "status": "not_applicable",
                        "detail": "Server did not advertise resources capability.",
                    }
                ),
                "prompts": (
                    {
                        "status": "passed",
                        "detail": f"Listed {probe.prompt_count or 0} prompt(s).",
                    }
                    if ("prompts" in caps or probe.prompt_count is not None)
                    else {
                        "status": "not_applicable",
                        "detail": "Server did not advertise prompts capability.",
                    }
                ),
            }
    else:
        fail_kind, _ = _failure_kind_and_reason(probe)
        neg_done = "negotiation" in completed or bool(probe.protocol_version)
        tools_done = "tools/list" in completed
        ping_done = "ping" in completed or probe.ping_ms is not None
        res_done = "resources/list" in completed
        prm_done = "prompts/list" in completed

        if fail_kind == "launch_or_connect":
            launch_status = "failed"
            launch_detail = err_msg
            if spec.transport in ("http", "sse"):
                auth_status = "unknown"
                auth_detail = "Not reached before transport error."
        elif fail_kind == "auth":
            launch_status = "passed"
            launch_detail = "Transport reached remote endpoint."
            auth_status = "failed"
            auth_detail = err_msg
            if neg_done:
                neg_status = "passed"
                neg_detail = (
                    f"Negotiated MCP {probe.protocol_version or 'unknown'} before auth rejection."
                )
            if tools_done and probe.failed_method in ("ping", "resources/list", "prompts/list"):
                inv_status = "passed" if probe.failed_method == "ping" else "failed"
                inv_detail = (
                    f"Discovered {probe.tool_count or 0} tool(s) before auth rejection on {probe.failed_method}."
                )
            elif neg_done:
                inv_status = "not_run"
                inv_detail = f"Blocked by authentication failure on {probe.failed_method or 'request'}."
        elif fail_kind == "negotiation":
            launch_status = "passed"
            launch_detail = "Process started / endpoint reached."
            if spec.transport in ("http", "sse"):
                auth_status = "unknown"
                auth_detail = "No auth challenge observed before negotiation failure."
            neg_status = "failed"
            neg_detail = err_msg
        elif fail_kind == "ping":
            # Negotiation & tools/list SUCCEEDED; do NOT overwrite them!
            launch_status = "passed"
            launch_detail = f"Connected via {probe.transport}."
            if spec.transport in ("http", "sse"):
                auth_status = "passed"
                auth_detail = "No authentication rejection observed."
            neg_status = "passed"
            neg_detail = f"Negotiated MCP {probe.protocol_version or 'unknown'}."
            if probe.protocol_fallback:
                neg_detail += " (compatible fallback succeeded)"
            if probe.inventory_state == "not_applicable" or probe.tools_capability_declared is False:
                inv_status = "not_applicable"
                inv_detail = "Server did not advertise tools capability; tools/list was not sent."
            elif tools_done:
                inv_status = "passed"
                inv_detail = (
                    "Server advertised tools capability; tools/list completed with 0 tools."
                    if probe.inventory_state == "complete_empty"
                    else f"Discovered {probe.tool_count or 0} tool(s)."
                )
            else:
                inv_status = "not_run"
                inv_detail = "Not run."
            if "resources" in caps or "prompts" in caps:
                inv_detail += " Additional deep inventory skipped after ping failed."
        elif fail_kind == "inventory":
            launch_status = "passed"
            launch_detail = f"Connected via {probe.transport}."
            if spec.transport in ("http", "sse"):
                auth_status = "passed"
                auth_detail = "No authentication rejection observed."
            neg_status = "passed"
            neg_detail = f"Negotiated MCP {probe.protocol_version or 'unknown'}."
            inv_status = "failed"
            if tools_done and probe.failed_method in ("resources/list", "prompts/list"):
                inv_detail = (
                    f"Discovered {probe.tool_count or 0} tool(s), but {probe.failed_method} failed: {err_msg}"
                )
            else:
                inv_detail = err_msg
        else:
            launch_status = "passed" if "launch_or_connect" in completed else "failed"
            launch_detail = "Connected." if launch_status == "passed" else err_msg
            if neg_done:
                neg_status = "passed"
                neg_detail = f"Negotiated MCP {probe.protocol_version or 'unknown'}."
            if tools_done:
                inv_status = "passed"
                inv_detail = f"Discovered {probe.tool_count or 0} tool(s)."

        if is_deep and neg_done:
            if ping_done:
                ping_info: dict[str, Any] = {
                    "status": "passed",
                    "detail": (
                        f"Ping succeeded ({round(probe.ping_ms, 1)} ms)."
                        if probe.ping_ms is not None
                        else "Ping succeeded."
                    ),
                }
            elif probe.failed_method == "ping" or fail_kind == "ping":
                ping_info = {"status": "failed", "detail": err_msg}
            else:
                ping_info = {"status": "not_run", "detail": "Not reached before earlier failure."}

            if res_done:
                res_info = {
                    "status": "passed",
                    "detail": f"Listed {probe.resource_count or 0} resource(s).",
                }
            elif probe.failed_method == "resources/list":
                res_info = {"status": "failed", "detail": err_msg}
            elif "resources" in caps:
                res_info = {"status": "not_run", "detail": "Not run due to earlier deep check failure."}
            else:
                res_info = {
                    "status": "not_applicable",
                    "detail": "Server did not advertise resources capability.",
                }

            if prm_done:
                prm_info = {
                    "status": "passed",
                    "detail": f"Listed {probe.prompt_count or 0} prompt(s).",
                }
            elif probe.failed_method == "prompts/list":
                prm_info = {"status": "failed", "detail": err_msg}
            elif "prompts" in caps:
                prm_info = {"status": "not_run", "detail": "Not run due to earlier deep check failure."}
            else:
                prm_info = {
                    "status": "not_applicable",
                    "detail": "Server did not advertise prompts capability.",
                }

            deep_checks = {"ping": ping_info, "resources": res_info, "prompts": prm_info}

    return [
        {"stage": "launch_or_connect", "status": launch_status, "detail": launch_detail},
        {"stage": "auth", "status": auth_status, "detail": auth_detail},
        {"stage": "negotiation", "status": neg_status, "detail": neg_detail},
        {"stage": "inventory", "status": inv_status, "detail": inv_detail},
    ], deep_checks


def build_diagnoses(
    configs: list[ClientConfig],
    issues: list[DiagnosticIssue],
    probes: list[HandshakeResult],
    resolutions: Mapping[tuple[int, str], ResolvedLaunch],
    *,
    probe_requested: bool = False,
    server: str | None = None,
    include_paths: bool = True,
    why_tool: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build post-policy 8-stage diagnoses, tool visibility, and exact probe coverage stats."""
    issues_by_target: dict[tuple[str, str, str | None], list[DiagnosticIssue]] = {}
    for issue in issues:
        issues_by_target.setdefault(
            (issue.client_id, issue.path, issue.server_name), []
        ).append(issue)

    probes_by_target: dict[tuple[str, str, str, str], HandshakeResult] = {}
    probes_by_legacy_key: dict[tuple[str, str, str], HandshakeResult] = {}
    for p in probes:
        probes_by_target[(p.client_id, p.config_path or "", p.scope, p.server_name)] = p
        probes_by_legacy_key[(p.client_id, p.config_path or "", p.server_name)] = p

    # Pass 1: Compute authoritative post-policy static evaluation ONCE per target
    evals: dict[tuple[int, str], _StaticEvaluation] = {}
    evals_by_name: dict[str, list[_StaticEvaluation]] = {}
    same_client_counts: dict[tuple[str, str], int] = {}
    for idx, cfg in enumerate(configs):
        if cfg.parse_error:
            continue
        path_str = str(cfg.path)
        cfg_issues = issues_by_target.get((cfg.client_id, path_str, None), [])
        for name, spec in cfg.servers.items():
            if server and name != server:
                continue
            srv_issues = [
                *cfg_issues,
                *issues_by_target.get((cfg.client_id, path_str, name), []),
            ]
            ev = _evaluate_target_static(
                idx, cfg, name, spec, resolutions.get((idx, name)), srv_issues
            )
            evals[(idx, name)] = ev
            evals_by_name.setdefault(name, []).append(ev)
            same_client_counts[(cfg.client_id, name)] = (
                same_client_counts.get((cfg.client_id, name), 0) + 1
            )

    # Sort peer lists deterministically so scan order NEVER affects cross-client contrast
    for peer_list in evals_by_name.values():
        peer_list.sort(key=lambda e: (e.cfg.client_id, e.cfg.scope, str(e.cfg.path), e.idx))

    # Pass 1b: Compute separated tool visibility & optional why_tool analysis per target
    vis_by_key: dict[tuple[int, str], tuple[dict[str, Any], dict[str, Any] | None]] = {}
    for (idx, name), ev in evals.items():
        probe = probes_by_target.get(
            (ev.cfg.client_id, str(ev.cfg.path), ev.cfg.scope, name)
        ) or probes_by_legacy_key.get((ev.cfg.client_id, str(ev.cfg.path), name))
        attempted = _probe_was_attempted(probe, ev.resolved)
        overlay = same_client_counts.get((ev.cfg.client_id, name), 0) > 1
        vis_by_key[(idx, name)] = analyze_target_visibility(
            ev.cfg,
            ev.spec,
            probe,
            ev.resolved,
            attempted=attempted,
            overlay_detected=overlay,
            why_tool=why_tool,
        )

    # Pass 2: Assemble diagnoses + exact probe coverage strictly from actual execution facts
    diagnoses: list[dict[str, Any]] = []
    selected_enabled = 0
    executed = 0
    passed = 0
    failed = 0
    skipped = 0
    skip_reasons: list[dict[str, str]] = []

    for idx, cfg in enumerate(configs):
        path_str = str(cfg.path)
        cfg_issues = issues_by_target.get((cfg.client_id, path_str, None), [])

        if cfg.parse_error:
            stages = [
                {"stage": "discovery", "status": "passed", "detail": f"Found {cfg.scope} config."},
                {"stage": "parse", "status": "failed", "detail": cfg.parse_error},
                {"stage": "input_resolution", "status": "not_run", "detail": "Blocked by parse error."},
                {"stage": "executable_lookup", "status": "not_run", "detail": "Blocked by parse error."},
                {"stage": "launch_or_connect", "status": "not_run", "detail": "Blocked by parse error."},
                {"stage": "auth", "status": "not_run", "detail": "Blocked by parse error."},
                {"stage": "negotiation", "status": "not_run", "detail": "Blocked by parse error."},
                {"stage": "inventory", "status": "not_run", "detail": "Blocked by parse error."},
            ]
            entry: dict[str, Any] = {
                "client_id": cfg.client_id,
                "client_name": cfg.client_name,
                "scope": cfg.scope,
                "server_name": None,
                "transport": "unknown",
                "candidate_clients": list(cfg.candidate_clients or (cfg.client_id,)),
                "status": "error",
                "first_failure_stage": "parse",
                "reason_code": "parse_error",
                "execution_eligibility": "invalid_config",
                "host_trust_required": bool(cfg.host_trust_required),
                "impact": f"{cfg.client_name} configuration could not be parsed.",
                "evidence": _build_evidence(cfg_issues, None, None, attempted=False),
                "cross_client_contrast": [],
                "next_step": "Fix the syntax or schema error in this configuration file.",
                "unverified": ["Server definitions could not be read until parsing succeeds."],
                "stages": stages,
            }
            if include_paths:
                entry["config_path"] = path_str
            else:
                entry["config_index"] = idx
            diagnoses.append(entry)
            continue

        for name, spec in cfg.servers.items():
            if server and name != server:
                continue
            ev = evals[(idx, name)]
            res = ev.resolved
            probe = probes_by_target.get(
                (cfg.client_id, path_str, cfg.scope, name)
            ) or probes_by_legacy_key.get((cfg.client_id, path_str, name))
            attempted = _probe_was_attempted(probe, res)
            cands = list(cfg.candidate_clients or (cfg.client_id,))

            # Exact target-level probe coverage accounting
            if not spec.disabled:
                selected_enabled += 1
                if probe_requested:
                    if attempted and probe is not None:
                        executed += 1
                        if probe.ok:
                            passed += 1
                        else:
                            failed += 1
                    else:
                        skipped += 1
                        if not cfg.execution_allowed or cfg.host_trust_required:
                            skip_code = "host_trust_required"
                            skip_msg = (
                                f"{cfg.client_name} project config requires host trust; "
                                "pass --file explicitly."
                            )
                        elif res and res.block_code:
                            skip_code = res.block_code
                            skip_msg = res.launch_blocked_reason or "Blocked before launch."
                        elif probe is not None and probe.block_code:
                            skip_code = probe.block_code
                            skip_msg = probe.error or "Blocked before launch."
                        elif spec.invalid_fields() or spec.transport == "unknown":
                            skip_code = "invalid_config"
                            skip_msg = "Server definition has invalid fields."
                        else:
                            skip_code = "not_executed"
                            skip_msg = "Skipped during probe."
                        skip_reasons.append(
                            {
                                "client_id": cfg.client_id,
                                "server_name": name,
                                "reason_code": skip_code,
                                "reason": skip_msg,
                            }
                        )

            live_stages, deep_checks = _evaluate_live_stages(
                ev, probe, probe_requested=probe_requested, attempted=attempted
            )
            stages = [*ev.static_stages, *live_stages]
            first_fail = next((s["stage"] for s in stages if s["status"] == "failed"), None)
            has_live_warn = any(
                i.severity == "warning"
                for i in ev.srv_issues
                if i.code
                in {
                    "PROTO001",
                    "PROTO002",
                    "PROTO003",
                    "PROTO004",
                    "PROTO005",
                    "PROTO006",
                    "SEC008",
                }
            )

            # Combine static health + execution eligibility + actual live probe outcome
            trust_note_next = (
                f" Then confirm project trust in {cfg.client_name} or pass --file explicitly to probe."
                if cfg.host_trust_required and not cfg.execution_allowed
                else ""
            )

            if ev.static_status == "disabled":
                status = "disabled"
                reason_code = "disabled"
                impact = f"{name} is disabled in {cfg.client_name}."
                next_step = "Enable this server if you want it checked or probed."
            elif ev.static_status == "blocked":
                status = "blocked"
                reason_code = ev.static_reason_code
                if reason_code == "undeclared_input":
                    impact = f"{name} in {cfg.client_name} references an undeclared VS Code input and cannot launch."
                    next_step = "Add the missing input id to the file's top-level inputs list or fix the typo."
                elif reason_code == "host_input":
                    impact = f"{name} in {cfg.client_name} requires interactive input from VS Code before launch."
                    next_step = "Launch from VS Code, or test using a controlled copy with concrete test values."
                else:
                    impact = f"Shared configuration resolves '{name}' differently across candidate clients."
                    next_step = "Re-run with --client <id> to choose one client interpretation."
            elif attempted and probe is not None and not probe.ok:
                status = "error"
                fail_kind, reason_code = _failure_kind_and_reason(probe)
                if fail_kind == "ping":
                    impact = (
                        f"Deep check 'ping' failed for {name} in {cfg.client_name} "
                        "after protocol negotiation and tool discovery succeeded."
                    )
                    next_step = (
                        "Check whether this server implements MCP ping or run --probe without --deep."
                    )
                elif fail_kind == "inventory" and probe.failed_method in (
                    "resources/list",
                    "prompts/list",
                ):
                    impact = (
                        f"Deep inventory check '{probe.failed_method}' failed for {name} in {cfg.client_name} "
                        "after protocol negotiation and tool discovery succeeded."
                    )
                    next_step = probe.error or f"Check server implementation of {probe.failed_method}."
                else:
                    impact = (
                        f"Live probe failed for {name} in {cfg.client_name} "
                        f"at stage '{first_fail or fail_kind}'."
                    )
                    next_step = probe.error or "Review server configuration, environment, and stderr logs."
            elif ev.static_status == "error":
                # Fix 01: Static configuration errors ALWAYS surface as status="error",
                # even on untrusted project configs!
                status = "error"
                reason_code = ev.static_reason_code
                impact = f"{name} in {cfg.client_name} has static configuration error(s)."
                if cfg.host_trust_required and not cfg.execution_allowed:
                    impact += " Host project trust is also unverified (automatic probing disabled)."
                base_fix = next(
                    (i.suggestion for i in ev.srv_issues if i.severity == "error" and i.suggestion),
                    "Fix the reported command or configuration errors.",
                )
                if first_fail == "executable_lookup" and "command" not in base_fix.lower():
                    base_fix = "Fix the missing command or executable path: " + base_fix
                next_step = base_fix.rstrip(".") + "." + trust_note_next
            elif cfg.host_trust_required and not cfg.execution_allowed:
                # Valid/warning-only static config with unverified host trust
                status = "skipped" if probe_requested else ev.static_status
                reason_code = (
                    "host_trust_required"
                    if probe_requested
                    else (ev.static_reason_code if ev.static_status == "warning" else "ok")
                )
                impact = (
                    f"{name} in {cfg.client_name} project config passed static checks; "
                    "host trust is unverified so automatic probing was not executed."
                    if ev.static_status == "ok"
                    else f"{name} in {cfg.client_name} project config has static warning(s) "
                    "and host trust is unverified."
                )
                next_step = (
                    f"Confirm project trust in {cfg.client_name}, or pass --file explicitly to probe."
                )
            elif ev.static_status == "warning" or has_live_warn:
                status = "warning"
                reason_code = (
                    "stdout_noise"
                    if "PROTO005" in ev.issue_codes
                    else (
                        "protocol_compat"
                        if "PROTO006" in ev.issue_codes
                        else ("missing_env" if "SEC007" in ev.issue_codes else "static_warning")
                    )
                )
                impact = f"{name} in {cfg.client_name} has compatibility or security warning(s)."
                next_step = next(
                    (i.suggestion for i in ev.srv_issues if i.severity == "warning" and i.suggestion),
                    "Review the reported warnings.",
                )
            else:
                status = "ok"
                reason_code = "ok"
                impact = (
                    f"{name} in {cfg.client_name} passed live handshake and capability checks."
                    if (attempted and probe is not None and probe.ok)
                    else f"{name} in {cfg.client_name} passed static checks (service not started)."
                )
                next_step = (
                    "No immediate action needed in Remedy."
                    if (attempted and probe is not None and probe.ok)
                    else "Run with --probe on trusted configs to verify live startup and protocol handshake."
                )

            # Fix 02 + Task 05: Build cross-client contrast strictly from selected configs
            contrast: list[dict[str, Any]] = []
            for peer_ev in evals_by_name.get(name, []):
                if peer_ev.idx == idx:
                    continue
                peer_vis, peer_tq = vis_by_key[(peer_ev.idx, name)]
                peer_entry: dict[str, Any] = {
                    "client_id": peer_ev.cfg.client_id,
                    "client_name": peer_ev.cfg.client_name,
                    "scope": peer_ev.cfg.scope,
                    "transport": peer_ev.spec.transport,
                    "status": peer_ev.static_status,
                    "reason_code": peer_ev.static_reason_code,
                    "first_failure_stage": peer_ev.static_first_fail,
                    "summary": peer_ev.static_summary,
                    "same_backend_verified": False,
                    "tool_visibility": {
                        "inventory_state": peer_vis["inventory_state"],
                        "raw_tool_count": peer_vis["raw_tool_count"],
                        "filter_state": peer_vis["filter_state"],
                        "estimated_kept_count": peer_vis["estimated_kept_count"],
                        "configured_filters": peer_vis["configured_filters"],
                    },
                }
                if include_paths:
                    peer_entry["config_path"] = str(peer_ev.cfg.path)
                else:
                    peer_entry["config_index"] = peer_ev.idx
                if peer_tq is not None:
                    peer_entry["tool_query"] = {
                        "tool_name": peer_tq["tool_name"],
                        "server_returned": peer_tq["server_observation"]["server_returned"],
                        "duplicate_in_server": peer_tq["server_observation"]["duplicate_in_server"],
                        "filter_decision": peer_tq["config_filter"]["decision"],
                        "matched_field": peer_tq["config_filter"]["matched_field"],
                        "verdict": peer_tq["verdict"],
                    }
                contrast.append(peer_entry)

            target_vis, target_tq = vis_by_key[(idx, name)]

            # Explicit unverified scope
            unverified: list[str] = []
            if not attempted:
                unverified.append("Service process was not started; live connectivity is unknown.")
            if cfg.host_trust_required:
                unverified.append(f"{cfg.client_name} host project trust state is unverified.")
            cfg_profile = profile_for(cfg)
            if (
                cfg.scope == "workspace"
                and cfg.project_key is None
                and cfg_profile.workspace_approval_hint
            ):
                unverified.append(cfg_profile.workspace_approval_hint)
            if contrast:
                unverified.append(
                    "Same server name across selected clients does not verify they run the same backend."
                )
            unverified.append(
                "Host IDE loading, background host PATH/env, and model tool-schema acceptance are outside Remedy's direct observation."
            )

            diag_entry: dict[str, Any] = {
                "client_id": cfg.client_id,
                "client_name": cfg.client_name,
                "scope": cfg.scope,
                "server_name": name,
                "transport": spec.transport,
                "candidate_clients": cands,
                "status": status,
                "first_failure_stage": first_fail,
                "reason_code": reason_code,
                "execution_eligibility": ev.execution_eligibility,
                "host_trust_required": bool(cfg.host_trust_required),
                "impact": impact,
                "evidence": _build_evidence(
                    list(ev.srv_issues), res, probe, attempted=attempted
                ),
                "cross_client_contrast": contrast,
                "next_step": next_step,
                "unverified": unverified,
                "stages": stages,
                "tool_visibility": target_vis,
            }
            if target_tq is not None:
                diag_entry["tool_query"] = target_tq
            if deep_checks is not None:
                diag_entry["deep_checks"] = deep_checks
            if include_paths:
                diag_entry["config_path"] = path_str
            else:
                diag_entry["config_index"] = idx
            diagnoses.append(diag_entry)

    probe_coverage: dict[str, Any] = {
        "requested": bool(probe_requested),
        "selected": selected_enabled,
        "executed": executed,
        "passed": passed,
        "failed": failed,
        "skipped": skipped if probe_requested else 0,
        "skip_reasons": skip_reasons if probe_requested else [],
    }
    if not probe_requested:
        probe_coverage["not_requested"] = selected_enabled
    return diagnoses, probe_coverage


_STAGE_ICONS = {
    "passed": "✓",
    "failed": "✗",
    "not_run": "○",
    "not_applicable": "—",
    "unknown": "?",
}

_STAGE_LABELS = {
    "discovery": "Config discovery",
    "parse": "Config parse",
    "input_resolution": "Input & env resolution",
    "executable_lookup": "Executable lookup",
    "launch_or_connect": "Launch / connect",
    "auth": "Authentication",
    "negotiation": "Protocol negotiation",
    "inventory": "Capability inventory",
}


def format_explain_text(
    diagnoses: list[dict[str, Any]], probe_coverage: dict[str, Any]
) -> str:
    """Render 8-stage diagnoses in fixed order: Impact -> Evidence -> Contrast -> Next -> Unverified."""
    lines: list[str] = []
    for diag in diagnoses:
        title = diag["server_name"] or "(config)"
        trust_tag = " [host-trust-unverified]" if diag.get("host_trust_required") else ""
        lines.append(
            f"{title} · {diag['client_name']} ({diag['scope']}) [{diag['status'].upper()}]{trust_tag}"
        )
        for st in diag["stages"]:
            icon = _STAGE_ICONS.get(st["status"], "?")
            label = _STAGE_LABELS.get(st["stage"], st["stage"])
            lines.append(f"  {icon} {label}: {st['detail']}")
        if diag.get("deep_checks"):
            for check_name, info in diag["deep_checks"].items():
                icon = _STAGE_ICONS.get(info["status"], "?")
                lines.append(f"  {icon} Deep check ({check_name}): {info['detail']}")
        vis = diag.get("tool_visibility")
        if vis:
            raw_cnt = vis.get("raw_tool_count")
            raw_lbl = str(raw_cnt) if raw_cnt is not None else "unknown"
            kept_cnt = vis.get("estimated_kept_count")
            kept_lbl = str(kept_cnt) if kept_cnt is not None else "unknown"
            lines.append(
                f"  Tool visibility: server={vis['inventory_state']} (raw={raw_lbl}), "
                f"config_filter={vis['filter_state']} (estimated_kept={kept_lbl}), "
                f"host_visibility={vis['host_visibility']}"
            )
            if vis.get("configured_not_returned"):
                missing_cfg = ", ".join(vis["configured_not_returned"])
                lines.append(f"    Configured allowlist tool(s) not returned by server: {missing_cfg}")
        tq = diag.get("tool_query")
        if tq:
            obs = tq["server_observation"]
            flt = tq["config_filter"]
            ret_val = obs["server_returned"]
            ret_lbl = (
                "returned"
                if ret_val is True
                else ("not returned" if ret_val is False else "unknown")
            )
            field_lbl = f" via {flt['matched_field']}" if flt.get("matched_field") else ""
            kept_q = flt.get("estimated_kept_count")
            kept_q_lbl = str(kept_q) if kept_q is not None else "unknown"
            lines.append(f"  Tool query '{tq['tool_name']}' [{tq['verdict']}]:")
            lines.append(
                f"    Server observation: {ret_lbl} "
                f"(state={obs['inventory_state']}, raw_tools={obs['raw_tool_count'] if obs['raw_tool_count'] is not None else 'unknown'})"
            )
            lines.append(
                f"    Config filter: {flt['decision']}{field_lbl} "
                f"(estimated_kept={kept_q_lbl})"
            )
            lines.append(f"    Host visibility: {tq['host_visibility']}")
            lines.append(f"    Conclusion: {tq['summary']}")
            lines.append(f"    Tool next step: {tq['next_step']}")
        lines.append(f"  Impact: {diag['impact']}")
        if diag["evidence"]:
            lines.append("  Evidence:")
            for ev in diag["evidence"]:
                lines.append(f"    - [{ev['code']}] {ev['field']}: {ev['detail']}")
        if diag["cross_client_contrast"]:
            lines.append("  Cross-client contrast (selected configs only):")
            for peer in diag["cross_client_contrast"]:
                tq_peer = peer.get("tool_query")
                extra_peer = ""
                if tq_peer:
                    p_ret = tq_peer.get("server_returned")
                    p_ret_s = "yes" if p_ret is True else ("no" if p_ret is False else "unknown")
                    p_fld = (
                        f" ({tq_peer['matched_field']})" if tq_peer.get("matched_field") else ""
                    )
                    extra_peer = (
                        f" | tool '{tq_peer['tool_name']}': returned={p_ret_s}, "
                        f"filter={tq_peer['filter_decision']}{p_fld}"
                    )
                lines.append(
                    f"    - {peer['client_name']} ({peer['scope']}): {peer['summary']}{extra_peer} "
                    "[same backend unverified]"
                )
        lines.append(f"  Next step: {diag['next_step']}")
        lines.append("  Unverified: " + " ".join(diag["unverified"]))
        lines.append("")

    cov = probe_coverage
    if not cov["requested"]:
        lines.append(
            f"Probe coverage: probes not requested (static check only; selected={cov['selected']}, "
            f"executed=0). No services were started."
        )
    elif cov["executed"] == 0:
        lines.append(
            f"Probe coverage: 0 of {cov['selected']} enabled target(s) probed "
            f"(skipped={cov['skipped']}). Live connectivity NOT verified."
        )
    else:
        lines.append(
            f"Probe coverage: selected={cov['selected']} executed={cov['executed']} "
            f"passed={cov['passed']} failed={cov['failed']} skipped={cov['skipped']}"
        )
    for item in cov.get("skip_reasons", []):
        lines.append(
            f"  skipped {item['client_id']}/{item['server_name']} [{item['reason_code']}]: {item['reason']}"
        )
    return "\n".join(lines)
