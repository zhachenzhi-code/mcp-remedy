"""CLI handlers for audit operations."""

from __future__ import annotations

import argparse
from pathlib import Path

from .. import baseline
from ..counting import parse_window, select_counter
from ..handshake import probe_configs
from ..models import ClientConfig
from ..offline import read_exports
from ..redaction import protected_values, scrub
from ..storage import validate_file_path
from ..tokens import audit_probes
from ..ui import (
    Theme,
    format_audit,
)
from .common import _error, _json, _safe_print


def _cmd_audit(args: argparse.Namespace, theme: Theme, configs: list[ClientConfig]) -> int:

    if args.schema_file and any(
        x is not None
        for x in (args.workspace, args.workspace_only, args.client, args.file, args.server)
    ):
        raise ValueError(
            "--schema-file cannot be combined with live config or server selection."
        )
    window = parse_window(args.context_window)
    counter = select_counter(args.tokenizer, args.require_exact)
    if args.max_growth is not None and (args.max_growth < 0 or not args.baseline):
        raise ValueError("--max-growth requires --baseline and a non-negative token count.")
    output = Path(args.snapshot).expanduser() if args.snapshot else None
    if output:
        validate_file_path(output)
    if output and (output.suffix.lower() != ".json" or output.exists() or output.is_symlink()):
        raise ValueError(
            "--snapshot requires a new .json file. Existing snapshots are never overwritten."
        )
    previous = [
        (name, baseline.load_snapshot(Path(name).expanduser(), tokenizer=counter.name))
        for name in args.baseline or []
    ]
    parse_errors = [cfg.parse_error for cfg in configs if cfg.parse_error]
    skipped_untrusted = [cfg for cfg in configs if not cfg.execution_allowed]
    executable = [cfg for cfg in configs if cfg.execution_allowed]
    probes = (
        read_exports(args.schema_file, counter)
        if args.schema_file
        else probe_configs(
            executable, server=args.server, timeout=args.timeout, jobs=args.jobs, counter=counter
        )
    )

    report = audit_probes(
        probes,
        budget=args.budget,
        counter=counter,
        context_window=window,
        heavy_tool_threshold=args.heavy_threshold,
    )

    failed = [probe for probe in probes if not probe.ok]
    complete = not failed and not parse_errors and not skipped_untrusted
    comparisons = []
    saved = None
    secrets = protected_values(configs)
    if complete and (previous or output is not None):
        if not probes:
            return _error(
                args,
                "No enabled servers matched. Cannot snapshot or compare an empty selection.",
                1,
            )
        snapshot = baseline.capture(probes, secrets)
        for name, old in previous:
            delta = baseline.compare(old, snapshot)
            comparisons.append(
                {
                    "baseline": name,
                    **delta,
                    "growth_exceeded": args.max_growth is not None
                    and delta["delta"] > args.max_growth,
                }
            )
        if output is not None:
            baseline.save_snapshot(output, snapshot, tokenizer=counter.name)
            saved = str(output)
    exceeded = any(row["growth_exceeded"] for row in comparisons)

    if args.json:
        _safe_print(
            _json(
                {
                    "audit": report.to_dict(),
                    "complete": complete,
                    "comparison": comparisons[0] if len(comparisons) == 1 else None,
                    "comparisons": comparisons,
                    "source": "offline" if args.schema_file else "live",
                    "snapshot_path": saved,
                    "growth_exceeded": exceeded,
                    "parse_errors": parse_errors,
                    "failed_probes": [p.to_dict() for p in failed],
                },
                configs,
                indent=2,
                ensure_ascii=True,
            )
        )
    else:
        _safe_print(scrub(format_audit(report, theme), secrets))
        for cfg in skipped_untrusted:
            _safe_print(
                f"  [SKIP] {cfg.client_name} project config requires host trust ({cfg.path}). "
                "Pass --file explicitly to audit it."
            )
        for error in parse_errors:
            _safe_print(scrub(f"  [FAIL] {error}"))
        for comparison in comparisons:
            _safe_print(scrub(f"Baseline {comparison['baseline']}", secrets))
            _safe_print(scrub(baseline.format_comparison(comparison), secrets))
        if saved:
            _safe_print(f"Token snapshot saved to {saved}")
        if exceeded:
            _safe_print(theme.red(f"Token growth exceeds the allowed {args.max_growth:,}."))
        if not complete:
            _safe_print(
                theme.red(
                    "Incomplete audit. Totals exclude failed servers. No snapshot or comparison was produced."
                )
            )
        if failed:
            _safe_print("")
            for fp in failed:
                _safe_print(
                    scrub(
                        f"  {theme.red('[FAIL]')} {fp.client_id}/{fp.server_name}: {fp.error}",
                        secrets,
                    )
                )

    if not complete or exceeded:
        return 1
    if args.strict and (report.total_tokens > report.budget or bool(report.duplicate_tools)):
        return 1
    return 0
