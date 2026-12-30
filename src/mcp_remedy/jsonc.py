"""JSONC parsing and small, position-preserving edits of existing documents."""

from __future__ import annotations

import json
import math
import re
from typing import Any


def strip_jsonc(text: str) -> str:
    """Blank comments and trailing commas without shifting offsets or touching strings."""
    chars = list(text)
    i = 0
    comma = None
    previous = ""
    while i < len(text):
        if text.startswith("//", i) or text.startswith("/*", i):
            if text[i + 1] == "/":
                end = i + 2
                while end < len(text) and text[end] not in "\r\n":
                    end += 1
            else:
                end = text.find("*/", i + 2)
                if end < 0:
                    raise ValueError("Unterminated JSONC block comment.")
                end += 2
            for j in range(i, end):
                if text[j] not in "\r\n":
                    chars[j] = " "
            i = end
            continue
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch in "]}" and comma is not None:
            chars[comma] = " "
        if ch == "," and previous in ("[", "{", ","):
            raise ValueError("Misplaced comma in JSONC document.")
        previous = ch
        comma = i if ch == "," else None
        if ch == '"':
            _, i = json.decoder.scanstring(text, i + 1)
        else:
            i += 1
    return "".join(chars)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON key.")
        result[name] = value
    return result


def _finite_number(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Invalid JSON number.")
    return number


def strict_loads(text: str) -> Any:
    """Reject duplicate properties and non-finite numbers on wire and profile inputs."""
    return json.loads(
        text,
        object_pairs_hook=unique_object,
        parse_float=_finite_number,
        parse_constant=_finite_number,
    )


def loads(text: str) -> dict[str, Any]:
    cleaned = strip_jsonc(text)
    if not cleaned.strip():
        return {}
    return strict_loads(cleaned)


def patch(text: str, before: dict[str, Any], after: dict[str, Any]) -> str:
    """Edit values in place when possible. Keep comments, BOM (handled by caller), and EOLs."""
    cleaned = strip_jsonc(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    decoder = json.JSONDecoder()
    edits: list[tuple[int, int, str]] = []

    def skip(pos: int) -> int:
        while pos < len(cleaned) and cleaned[pos] in " \n\r\t":
            pos += 1
        return pos

    def indent(pos: int) -> str:
        line = text[text.rfind("\n", 0, pos) + 1 : pos]
        return re.match(r"[ \t]*", line)[0]

    def render(value: Any, prefix: str) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).replace(
            "\n", newline + prefix
        )

    def visit(start: int, end: int, old: Any, new: Any) -> None:
        if old == new and type(old) is type(new):
            return
        mapping = isinstance(old, dict) and isinstance(new, dict)
        sequence = isinstance(old, list) and isinstance(new, list)
        # Match surviving Continue entries to retain comments between servers.
        if sequence and len(old) > len(new):
            items = iter(old)
            sequence = all(item in items for item in new)
        if not mapping and not sequence:
            edits.append((start, end, render(new, indent(start))))
            return
        pos = skip(start + 1)
        first = pos
        last_end = start + 1
        kept = 0
        for idx in range(len(old)):
            comma = pos
            if idx:
                pos = skip(pos + 1)
            item_start = pos
            if mapping:
                key, pos = decoder.raw_decode(cleaned, pos)
                pos = skip(skip(pos) + 1)
            else:
                key = idx
            _, last_end = decoder.raw_decode(cleaned, pos)
            remove = (
                key not in new
                if mapping
                else (len(new) < len(old) and (kept == len(new) or old[idx] != new[kept]))
            )
            # Keep the separator only between surviving entries. Comments outside
            # the removed key/value are left at their original offsets.
            if idx and (remove or not kept):
                edits.append((comma, comma + 1, ""))
            if remove:
                # Keep comments inside deleted entries, skipping quoted URLs.
                notes = [
                    token[0]
                    + (newline + indent(item_start) if token[0].startswith("//") else "")
                    for token in re.finditer(
                        r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*.*?\*/',
                        text[item_start:last_end],
                        re.DOTALL,
                    )
                    if token[0].startswith("/")
                ]
                edits.append((item_start, last_end, "".join(notes)))
            else:
                visit(pos, last_end, old[key], new[key if mapping else kept])
                kept += 1
            pos = skip(last_end)
        if not kept and not new and old:
            # strip_jsonc blanked any trailing comma. Locate it outside comments.
            for token in re.finditer(r"//[^\r\n]*|/\*.*?\*/|,", text[last_end:end], re.DOTALL):
                if token[0] == ",":
                    edits.append((last_end + token.start(), last_end + token.end(), ""))
        if len(new) == kept:
            return
        base = indent(start)
        prefix = indent(first) if old and "\n" in text[start:first] else base + "  "
        if mapping:
            additions = [
                json.dumps(k, ensure_ascii=False) + ": " + render(v, prefix)
                for k, v in new.items()
                if k not in old
            ]
        else:
            additions = [render(v, prefix) for v in new[len(old) :]]
        # Insert before the old trailing comma and any following comments.
        block = (
            ("," if kept else "") + newline + prefix + ("," + newline + prefix).join(additions)
        )
        if "\n" not in text[last_end:end]:
            block += newline + base
        edits.append((last_end, last_end, block))

    if not cleaned.strip():
        return text + (newline if text else "") + render(after, "") + newline
    visit(skip(0), len(cleaned.rstrip()), before, after)
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text
