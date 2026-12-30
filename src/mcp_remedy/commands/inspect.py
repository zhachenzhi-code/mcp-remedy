"""CLI handlers for inspect operations."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from ..clients import list_profiles
from ..diagnostics import diagnose_configs
from ..explain import build_diagnoses, format_explain_text
from ..handshake import probe_configs
from ..models import ClientConfig
from ..redaction import protected_values, scrub
from ..report import validate_report_path, write_report
from ..resolver import resolve_configs
from ..snapshot import snapshot_configs, write_snapshot
from ..tokens import audit_probes
from ..tool_checks import probe_issues
from ..ui import (
    Theme,
    format_check,
    format_scan,
)
from ..visibility import analyze_target_visibility
from .common import _error, _json, _safe_print


def _cmd_scan(args: argparse.Namespace, theme: Theme, configs: list[ClientConfig]) -> int:
    if args.json:
        _safe_print(
            _json(
                {"configs": [c.to_dict() for c in configs]},
                configs,
                indent=2,
                ensure_ascii=True,
            )
        )
        return 0
    _safe_print(scrub(format_scan(configs, theme), protected_values(configs)))
    return 0


def _cmd_clients(args: argparse.Namespace) -> int:
    extra = tuple(c.profile for c in args.policy.clients)
    data = list_profiles(
        args.client, overrides=args.policy.profile_overrides, extra=extra
    )
    if args.json:
        _safe_print(json.dumps(data, indent=2))
        return 0
    rows = [data["client"]] if "client" in data else data["clients"]
    for row in rows:
        toggle = row["toggle"]
        mode = toggle["mode"]
        detail = toggle.get("flag") or toggle.get("path") or ""
        toggle_label = f"{mode}({detail})" if detail else mode
        _safe_print(
            f"{row['client_id']:16} {row['config_format']:26} toggle={toggle_label:22} env={row['env_style']}"
        )
        if toggle.get("hint"):
            _safe_print(f"  note: {toggle['hint']}")
    return 0


def _cmd_snapshot(args: argparse.Namespace, configs: list[ClientConfig]) -> int:
    if args.output:
        output = Path(args.output).expanduser()
        data = write_snapshot(configs, output)
        if args.json:
            _safe_print(json.dumps({"output": str(output), **data}, indent=2))
        else:
            _safe_print(
                f"Wrote redacted schema snapshot for {len(data['snapshots'])} config(s) to {output}."
            )
        return 0
    data = snapshot_configs(configs)
    if args.json:
        _safe_print(json.dumps(data, indent=2))
        return 0
    for snap in data["snapshots"]:
        unknown = ", ".join(snap["unknown_server_fields"]) or "none"
        _safe_print(
            f"{snap['client_id']:16} {snap['filename']:24} servers={snap['server_count']}  unknown_fields={unknown}"
        )
    return 0


def _valid_tool_name(name: Any) -> bool:
    return isinstance(name, str) and bool(name.strip()) and name.isprintable() and "\x00" not in name


def _evaluate_tool_assertion(
    tool_name: str,
    diag: dict[str, Any],
    tool_query: dict[str, Any],
    *,
    err_count: int,
    warn_count: int,
    strict: bool,
    probe_req_failed: bool,
) -> dict[str, Any]:
    obs = tool_query["server_observation"]
    flt = tool_query["config_filter"]
    inv_state = obs["inventory_state"]
    inv_complete = bool(obs["inventory_complete"])
    server_returned = obs["server_returned"]
    dup = bool(obs["duplicate_in_server"])
    decision = flt["decision"]
    matched_field = flt.get("matched_field")

    passed = False
    if diag.get("status") == "disabled":
        reason_code = "server_disabled"
        detail = f"Target server '{diag['server_name']}' is disabled."
    elif inv_state == "not_probed":
        reason_code = "probe_skipped"
        detail = f"Live probe did not execute for '{diag['server_name']}' ({diag.get('reason_code')})."
    elif not inv_complete:
        reason_code = {
            "auth_denied": "probe_auth_denied",
            "timeout": "probe_timeout",
            "pagination_interrupted": "pagination_interrupted",
        }.get(inv_state, "inventory_incomplete")
        detail = tool_query["summary"]
    elif inv_state == "not_applicable":
        reason_code = "server_no_tools_capability"
        detail = tool_query["summary"]
    elif inv_state == "complete_empty":
        reason_code = "server_returned_empty"
        detail = tool_query["summary"]
    elif server_returned is not True:
        reason_code = "tool_not_returned"
        detail = tool_query["summary"]
    elif dup:
        reason_code = "tool_duplicate"
        detail = tool_query["summary"]
    elif decision == "excluded":
        reason_code = "tool_excluded"
        detail = tool_query["summary"]
    elif decision not in ("allowed", "no_filter"):
        reason_code = "tool_visibility_unknown"
        detail = tool_query["summary"]
    elif err_count > 0 or probe_req_failed or (strict and warn_count > 0):
        reason_code = "check_failed"
        detail = (
            f"Tool '{tool_name}' was returned and allowed, but underlying check failed "
            f"(errors={err_count}, warnings={warn_count}, strict={strict})."
        )
    else:
        passed = True
        reason_code = "ok"
        detail = (
            f"Tool '{tool_name}' was uniquely returned by '{diag['server_name']}' and is not "
            f"excluded by {diag['client_name']} configuration (host session visibility remains unknown)."
        )

    return {
        "tool_name": tool_name,
        "passed": passed,
        "reason_code": reason_code,
        "client_id": diag["client_id"],
        "client_name": diag["client_name"],
        "server_name": diag["server_name"],
        "scope": diag["scope"],
        "inventory_state": inv_state,
        "inventory_complete": inv_complete,
        "server_returned": server_returned,
        "duplicate_in_server": dup,
        "filter_decision": decision,
        "matched_field": matched_field,
        "host_visibility": "unknown",
        "detail": detail,
    }


def _cmd_check(args: argparse.Namespace, theme: Theme, configs: list[ClientConfig]) -> int:
    why_tool: str | None = getattr(args, "why_tool", None)
    require_tool: str | None = getattr(args, "require_tool", None)

    if why_tool is not None and not _valid_tool_name(why_tool):
        return _error(args, "Invalid tool name for --why-tool.", status=2)
    if require_tool is not None:
        if not _valid_tool_name(require_tool):
            return _error(args, "Invalid tool name for --require-tool.", status=2)
        if not (args.probe or args.deep):
            return _error(args, "--require-tool requires --probe or --deep.", status=2)
        matched_targets: list[tuple[int, ClientConfig, str]] = [
            (idx, cfg, name)
            for idx, cfg in enumerate(configs)
            if not cfg.parse_error
            for name in cfg.servers
            if args.server is None or args.server == name
        ]
        if len(matched_targets) == 0:
            return _error(
                args,
                "No matching target server for --require-tool. Specify --client, --server, or --file.",
                status=2,
            )
        if len(matched_targets) > 1:
            desc = ", ".join(
                f"{cfg.client_id}/{name} ({cfg.scope})" for _, cfg, name in matched_targets
            )
            return _error(
                args,
                f"Ambiguous target for --require-tool: matched {len(matched_targets)} servers ({desc}). "
                "Narrow to one target using --client, --server, or --file.",
                status=2,
            )

    if args.report:
        validate_report_path(Path(args.report).expanduser(), configs)

    # Capture one frozen env snapshot so static checks and live probes stay consistent.
    env_snapshot = dict(os.environ)
    resolutions = resolve_configs(
        configs,
        env=env_snapshot,
        ignored_env=args.policy.ignored_env,
        overrides=args.policy.profile_overrides,
    )
    extra_secrets = tuple(
        sorted(
            {s for res in resolutions.values() for s in res.secret_values},
            key=len,
            reverse=True,
        )
    )

    issues = diagnose_configs(
        configs,
        ignored_env=args.policy.ignored_env,
        resolutions=resolutions,
        env=env_snapshot,
    )
    probes = (
        probe_configs(
            configs,
            server=args.server,
            timeout=args.timeout,
            jobs=args.jobs,
            deep=args.deep,
            resolutions=resolutions,
            env=env_snapshot,
        )
        if args.probe or args.deep
        else []
    )

    audit_report = audit_probes(probes) if probes else None
    issues.extend(probe_issues(probes))
    issues = args.policy.apply(configs, issues)
    report_written: Path | None = None
    if getattr(args, "report", None):
        report_written = write_report(
            Path(args.report).expanduser(),
            configs,
            issues,
            probes,
            audit=audit_report,
            extra=args.policy.rules,
        )

    err_count = sum(1 for i in issues if i.severity == "error") + sum(
        1 for p in probes if not p.ok
    )
    warn_count = sum(1 for i in issues if i.severity == "warning")
    want_explain = bool(getattr(args, "explain", False))
    require_probes = bool(getattr(args, "require_probes", False))
    want_visibility = want_explain or why_tool is not None or require_tool is not None
    diagnoses: list[dict[str, Any]] | None = None
    probe_coverage: dict[str, Any] | None = None
    if want_visibility or require_probes:
        diagnoses, probe_coverage = build_diagnoses(
            configs,
            issues,
            probes,
            resolutions,
            probe_requested=bool(args.probe or args.deep),
            server=args.server,
            why_tool=why_tool if why_tool is not None else require_tool,
        )

    probe_req_failed = bool(
        require_probes
        and probe_coverage is not None
        and (probe_coverage["executed"] == 0 or probe_coverage["skipped"] > 0)
    )

    tool_assertion: dict[str, Any] | None = None
    if require_tool is not None and diagnoses is not None:
        server_diags = [d for d in diagnoses if d.get("server_name") is not None]
        target_diag = server_diags[0]
        if why_tool is not None and why_tool != require_tool:
            target_idx, target_cfg, target_name = matched_targets[0]
            target_spec = target_cfg.servers[target_name]
            target_probe = next(
                (
                    p
                    for p in probes
                    if p.client_id == target_cfg.client_id
                    and (p.config_path or "") == str(target_cfg.path)
                    and p.server_name == target_name
                ),
                None,
            )
            target_res = resolutions.get((target_idx, target_name))
            attempted = (
                target_probe is not None
                and target_probe.execution_state not in ("not_attempted", "preflight_blocked")
            )
            _, assert_tq = analyze_target_visibility(
                target_cfg,
                target_spec,
                target_probe,
                target_res,
                attempted=attempted,
                why_tool=require_tool,
            )
            assert assert_tq is not None
        else:
            assert_tq = target_diag["tool_query"]
        tool_assertion = _evaluate_tool_assertion(
            require_tool,
            target_diag,
            assert_tq,
            err_count=err_count,
            warn_count=warn_count,
            strict=bool(args.strict),
            probe_req_failed=probe_req_failed,
        )

    if args.json:
        payload: dict[str, Any] = {
            "configs": [c.to_dict() for c in configs],
            "issues": [i.to_dict() for i in issues],
            "probes": [p.to_dict() for p in probes],
            "audit": audit_report.to_dict() if audit_report else None,
            "report_path": str(report_written) if report_written else None,
            "summary": {
                "errors": err_count,
                "warnings": warn_count,
            },
        }
        if want_visibility and diagnoses is not None and probe_coverage is not None:
            payload["diagnoses"] = diagnoses
            payload["probe_coverage"] = probe_coverage
        if tool_assertion is not None:
            payload["tool_assertion"] = tool_assertion
        _safe_print(
            _json(payload, configs, extra=extra_secrets, indent=2, ensure_ascii=True)
        )
    else:
        all_secrets = (*protected_values(configs), *extra_secrets)
        if want_visibility and diagnoses is not None and probe_coverage is not None:
            _safe_print(
                scrub(format_explain_text(diagnoses, probe_coverage), all_secrets)
            )
        else:
            _safe_print(scrub(format_check(configs, issues, probes, theme), all_secrets))
            if probe_req_failed and probe_coverage is not None:
                _safe_print(
                    f"\nProbe requirement failed (--require-probes): "
                    f"selected={probe_coverage['selected']} executed={probe_coverage['executed']} "
                    f"skipped={probe_coverage['skipped']}."
                )
        if tool_assertion is not None:
            status_lbl = "PASS" if tool_assertion["passed"] else "FAIL"
            _safe_print(
                scrub(
                    f"\nTool assertion (--require-tool {tool_assertion['tool_name']}): "
                    f"{status_lbl} [{tool_assertion['reason_code']}] - {tool_assertion['detail']}",
                    all_secrets,
                )
            )
        if report_written:
            _safe_print(f"\nRedacted report written to: {report_written}")

    if tool_assertion is not None:
        return 0 if tool_assertion["passed"] else 1
    if err_count > 0:
        return 1
    if probe_req_failed:
        return 1
    if args.strict and warn_count > 0:
        return 1
    return 0
