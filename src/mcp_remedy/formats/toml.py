"""Codex TOML loading and section rendering."""

from __future__ import annotations

import json
import re
from datetime import date, time
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]


def _toml_quote_key(key: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _toml_format_value(value: Any) -> str:
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_format_value(v) for v in value) + "]"
    if isinstance(value, dict):
        items = [
            f"{_toml_quote_key(str(k))} = {_toml_format_value(v)}" for k, v in value.items()
        ]
        return "{ " + ", ".join(items) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def _render_toml(text: str, old: dict[str, Any], entries: dict[str, Any]) -> str:
    """Leave unchanged tables intact. The caller verifies the entire document after editing."""
    changed = {key for key in old.keys() | entries.keys() if old.get(key) != entries.get(key)}
    lines: list[str] = []
    trailing: list[str] = []
    skip = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            try:
                section = tomllib.loads(stripped)
            except ValueError:
                pass
            else:
                # A comment above the next table belongs to the surrounding
                # document. Buffer only complete comment lines between tables.
                if skip:
                    lines.extend(trailing)
                    trailing.clear()
                root = section.get("mcp_servers")
                skip = isinstance(root, dict) and bool(changed.intersection(root))
        if not skip:
            lines.append(line)
        elif stripped.startswith("#") or (not stripped and trailing):
            trailing.append(line)
        else:
            trailing.clear()
    lines.extend(trailing)
    result = "".join(lines)
    eol = "\r\n" if "\r\n" in text else "\n"
    for name, entry in entries.items():
        if name not in changed:
            continue
        key = _toml_quote_key(name)
        block = [f"[mcp_servers.{key}]"]
        for k, v in entry.items():
            if k not in ("env", "http_headers") or not isinstance(v, dict):
                block.append(f"{_toml_quote_key(k)} = {_toml_format_value(v)}")
        for k in ("env", "http_headers"):
            if isinstance(entry.get(k), dict):
                block.extend(["", f"[mcp_servers.{key}.{k}]"])
                block.extend(
                    f"{_toml_quote_key(a)} = {_toml_format_value(b)}"
                    for a, b in entry[k].items()
                )
        if result and not result.endswith("\n"):
            result += eol
        result += (
            (eol if result and not result.endswith(eol * 2) else "") + eol.join(block) + eol
        )
    return result
