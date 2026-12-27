"""CLI handlers for inspect operations."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..diagnostics import diagnose_configs
from ..handshake import probe_configs
from ..models import ClientConfig
from ..redaction import protected_values, scrub
from ..report import validate_report_path, write_report
from ..tokens import audit_probes
from ..tool_checks import probe_issues
from ..ui import (
    Theme,
    format_check,
    format_scan,
)
from .common import _json, _safe_print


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


def _cmd_check(args: argparse.Namespace, theme: Theme, configs: list[ClientConfig]) -> int:
    if args.report:
        validate_report_path(Path(args.report).expanduser(), configs)

    issues = diagnose_configs(configs)
    probes = (
        probe_configs(
            configs, server=args.server, timeout=args.timeout, jobs=args.jobs, deep=args.deep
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
        _safe_print(_json(payload, configs, indent=2, ensure_ascii=True))
    else:
        _safe_print(
            scrub(format_check(configs, issues, probes, theme), protected_values(configs))
        )
        if report_written:
            _safe_print(f"\nRedacted report written to: {report_written}")

    if err_count > 0:
        return 1
    if args.strict and warn_count > 0:
        return 1
    return 0
