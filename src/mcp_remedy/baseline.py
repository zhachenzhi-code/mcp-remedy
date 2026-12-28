"""Portable token snapshots: no paths, command lines, descriptions or input schemas."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .jsonc import strict_loads
from .models import HandshakeResult
from .redaction import scrub
from .storage import replace_file

FORMAT = "mcp-remedy.tokens.v1"


@dataclass(frozen=True, order=True)
class ToolKey:
    client: str
    scope: str
    server: str
    tool: str


Snapshot = dict[ToolKey, int]


def capture(probes: list[HandshakeResult], secrets: tuple[str, ...]) -> Snapshot:
    snapshot: Snapshot = {}
    for probe in probes:
        if not probe.ok:
            raise ValueError("Cannot snapshot a failed probe.")
        for tool in probe.tools:
            key = ToolKey(
                probe.client_id,
                probe.scope,
                scrub(probe.server_name, secrets),
                scrub(tool.name, secrets),
            )
            # Count every occurrence, including duplicates in the same client scope.
            snapshot[key] = snapshot.get(key, 0) + tool.estimated_tokens
    return snapshot


def save_snapshot(path: Path, snapshot: Snapshot, *, tokenizer: str = "estimated") -> None:
    data = {
        "format": FORMAT,
        "tokenizer": tokenizer,
        "tools": [{**asdict(key), "tokens": snapshot[key]} for key in sorted(snapshot)],
    }
    payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    # A baseline is immutable so an accidental rerun cannot replace it.
    replace_file(path, payload.encode("utf8"), previous=None, backup=False)


def load_snapshot(path: Path, *, tokenizer: str = "estimated") -> Snapshot:
    try:
        raw = strict_loads(path.read_bytes().decode("utf-8-sig"))
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Invalid token snapshot JSON.") from None
    if (
        not isinstance(raw, dict)
        or raw.get("format") != FORMAT
        or not isinstance(raw.get("tools"), list)
    ):
        raise ValueError("Expected a baseline written by audit --snapshot.")
    if raw.get("tokenizer", "estimated") != tokenizer:
        raise ValueError(
            f"Baseline tokenizer mismatch. Select the same counter for {path.name} and this audit."
        )
    snapshot: Snapshot = {}
    for item in raw["tools"]:
        if (
            not isinstance(item, dict)
            or not all(
                isinstance(item.get(field), str)
                for field in ("client", "scope", "server", "tool")
            )
            or type(item.get("tokens")) is not int
            or item["tokens"] < 0
        ):
            raise ValueError("Invalid token snapshot entry.")
        key = ToolKey(item["client"], item["scope"], item["server"], item["tool"])
        if key in snapshot:
            raise ValueError("Duplicate token snapshot entry.")
        snapshot[key] = item["tokens"]
    return snapshot


def compare(before: Snapshot, after: Snapshot) -> dict[str, Any]:
    changes = []
    for key in sorted(before.keys() | after.keys()):
        if before.get(key) == after.get(key):
            continue
        old, new = before.get(key, 0), after.get(key, 0)
        status = "added" if key not in before else "removed" if key not in after else "changed"
        changes.append(
            {**asdict(key), "status": status, "before": old, "after": new, "delta": new - old}
        )
    changes.sort(key=lambda row: -abs(row["delta"]))
    old_total = sum(before.values())
    new_total = sum(after.values())
    return {
        "before": old_total,
        "after": new_total,
        "delta": new_total - old_total,
        "changes": changes,
    }


def format_comparison(delta: dict[str, Any]) -> str:
    changes = delta["changes"]
    lines = [f"Token change: {delta['before']:,} -> {delta['after']:,} ({delta['delta']:+,})"]
    for row in changes[:12]:
        lines.append(
            f"  {row['delta']:+7,}  {row['status']:<7} {row['client']}/{row['scope']}/{row['server']}  {row['tool']}"
        )
    if len(changes) > 12:
        lines.append(f"  {len(changes) - 12} more changes. Use --json to see all tools.")
    return "\n".join(lines)
