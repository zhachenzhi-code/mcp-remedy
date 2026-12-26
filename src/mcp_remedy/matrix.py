"""Compare configured definitions without launching programs or contacting servers."""

from __future__ import annotations

import unicodedata
from collections import Counter

from .endpoints import valid_http_url
from .models import ClientConfig, ServerSpec, valid_server_name
from .redaction import protected_values, scrub
from .sync import changed_fields


def _columns(configs: list[ClientConfig]) -> list[str]:
    counts = Counter(c.client_id for c in configs)
    seen: Counter[str] = Counter()
    columns = []
    for cfg in configs:
        label = cfg.client_id
        if counts[label] > 1:
            label += f":{cfg.scope}"
        seen[label] += 1
        columns.append(label if seen[label] == 1 else f"{label}#{seen[label]}")
    return columns


def _status(spec: ServerSpec) -> str:
    # Check types before interpreting normalized values such as disabled="false".
    if not valid_server_name(spec.name) or spec.invalid_fields():
        return "err"
    if spec.disabled:
        return "disabled"
    if spec.transport == "stdio":
        if not spec.command or not spec.command.strip():
            return "err"
        return "err" if any("\x00" in s for s in (spec.command, *spec.args)) else "ok"
    if spec.transport in ("http", "sse") and valid_http_url((spec.url or "").strip()):
        return "ok"
    return "err"


def server_matrix(configs: list[ClientConfig]) -> dict:
    """Only compare enabled, structurally valid definitions, as peers."""
    clients = _columns(configs)
    secrets = protected_values(configs)
    errors = [col for col, cfg in zip(clients, configs) if cfg.parse_error]
    rows = []
    for name in sorted({name for cfg in configs for name in cfg.servers}):
        cells = {}
        active = {}
        for col, cfg in zip(clients, configs):
            spec = cfg.servers.get(name)
            if cfg.parse_error:
                cells[col] = "err"
            elif spec is None:
                cells[col] = "-"
            else:
                cells[col] = _status(spec)
                if cells[col] == "ok":
                    active[col] = spec
        if len(active) > 1:
            first, *others = active.values()
            if any(changed_fields(first, other) for other in others):
                cells.update(dict.fromkeys(active, "drift"))
        rows.append({"server": scrub(name, secrets), "cells": cells})
    return {"clients": clients, "rows": rows, "errors": errors}


def _width(text: str) -> int:
    return sum(
        2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text
        if not unicodedata.combining(c)
    )


def format_matrix(matrix: dict) -> str:
    clients = matrix["clients"]
    if not clients:
        return "No MCP configurations found."
    table = [["Server", *clients]]
    for row in matrix["rows"]:
        name = "".join(c if c.isprintable() else "?" for c in row["server"])
        table.append([name or "(unnamed)", *(row["cells"][key] for key in clients)])
    widths = [max(map(_width, column)) for column in zip(*table)]
    table.insert(1, ["-" * width for width in widths])
    lines = [
        "  ".join(
            value + " " * (size - _width(value)) for size, value in zip(widths, row)
        ).rstrip()
        for row in table
    ]
    if matrix["errors"]:
        lines.append("Unreadable configurations: " + ", ".join(matrix["errors"]))
    elif not matrix["rows"]:
        lines.append("No servers configured.")
    return "\n".join(lines)
