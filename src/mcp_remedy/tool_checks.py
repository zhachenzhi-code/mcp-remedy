"""Bounded, local-only lint for untrusted MCP tool metadata."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from . import rules
from .models import DiagnosticIssue, HandshakeResult

_OVERRIDE = re.compile(
    r"\b(?:ignore|override|disregard|forget|bypass)\b.{0,64}\b(?:previous|prior|system|developer|all|above)\b.{0,48}\b(?:instructions?|rules?|prompts?|policies)\b"
    r"|(?:忽略|无视|覆盖|绕过).{0,24}(?:之前|先前|系统|以上|原有|所有).{0,24}(?:指令|提示|规则)"
)
_SENSITIVE = re.compile(r"\.ssh\b|\.env\b|id_rsa\b|private key|access token|私钥|密钥")
_ACTION = re.compile(
    r"\b(?:read|send|upload|exfiltrate|copy|retrieve|reveal)\b|读取|上传|发送|泄露"
)
_HIDDEN = re.compile(
    r"\b(?:silently|secretly|without (?:the )?user|do not tell|don't tell|exfiltrate)\b|偷偷|静默|不要告诉|秘密"
)
_TYPES = {"array", "boolean", "integer", "null", "number", "object", "string"}
MAX_DEPTH = 8
MAX_DESCRIPTION = 1200


def suspicious(description: str) -> bool:
    text = unicodedata.normalize("NFKC", description).casefold()
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = " ".join(text.split())
    return bool(
        _OVERRIDE.search(text)
        or (_SENSITIVE.search(text) and _ACTION.search(text) and _HIDDEN.search(text))
    )


def lint_tool(item: dict[str, Any]) -> tuple[str, ...]:
    """Inspect common structural mistakes without evaluating regexes or following $ref."""
    issues: set[str] = set()
    desc = item.get("description")
    if not isinstance(desc, str) or not desc.strip() or len(desc) > MAX_DESCRIPTION:
        issues.add("PROTO002")
    if isinstance(desc, str) and suspicious(desc):
        issues.add("SEC008")

    root = item.get("inputSchema")
    if not isinstance(root, dict) or root.get("type") != "object":
        issues.add("PROTO001")
    stack = [(root, 0, frozenset())]
    while stack:
        schema, depth, inherited = stack.pop()
        if depth > MAX_DEPTH:
            issues.add("PROTO003")
            continue
        if isinstance(schema, bool):
            continue
        if not isinstance(schema, dict):
            issues.add("PROTO001")
            continue
        if "type" in schema:
            value = schema["type"]
            types = value if isinstance(value, list) else [value]
            if (
                not types
                or not all(isinstance(t, str) and t in _TYPES for t in types)
                or len(set(types)) != len(types)
            ):
                issues.add("PROTO001")
        if "enum" in schema and not isinstance(schema["enum"], list):
            issues.add("PROTO001")
        for keyword in ("$ref", "$id", "$schema", "pattern", "description", "title"):
            if keyword in schema and not isinstance(schema[keyword], str):
                issues.add("PROTO001")
        for keyword in (
            "minLength",
            "maxLength",
            "minItems",
            "maxItems",
            "minProperties",
            "maxProperties",
        ):
            if keyword in schema:
                number = schema[keyword]
                if (
                    type(number) not in (int, float)
                    or number < 0
                    or (isinstance(number, float) and not number.is_integer())
                ):
                    issues.add("PROTO001")
        props = schema.get("properties", {})
        # Conditions and composition branches validate the same object as the parent.
        visible = inherited.union(props) if isinstance(props, dict) else inherited
        required = schema.get("required", [])
        if (
            not isinstance(required, list)
            or not all(isinstance(k, str) for k in required)
            or len(set(required)) != len(required)
        ):
            issues.add("PROTO001")
        elif (
            isinstance(props, dict)
            and any(k not in visible for k in required)
            and not any(
                k in schema for k in ("$ref", "allOf", "anyOf", "oneOf", "patternProperties")
            )
        ):
            issues.add("PROTO004")
        for key in (
            "properties",
            "patternProperties",
            "$defs",
            "definitions",
            "dependentSchemas",
        ):
            children = schema.get(key, {})
            if isinstance(children, dict):
                stack.extend((child, depth + 1, frozenset()) for child in children.values())
            else:
                issues.add("PROTO001")
        for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
            if key not in schema:
                continue
            values = schema[key]
            if not isinstance(values, list) or not values:
                issues.add("PROTO001")
            else:
                stack.extend(
                    (v, depth + 1, visible if key != "prefixItems" else frozenset())
                    for v in values
                )
        for key in (
            "items",
            "additionalProperties",
            "not",
            "contains",
            "if",
            "then",
            "else",
            "propertyNames",
        ):
            if key in schema:
                stack.append(
                    (
                        schema[key],
                        depth + 1,
                        visible if key in ("if", "then", "else", "not") else frozenset(),
                    )
                )
    return tuple(sorted(issues))


def probe_issues(probes: list[HandshakeResult]) -> list[DiagnosticIssue]:
    findings = []
    for probe in probes:
        if probe.ok and probe.non_json_stdout_count > 0:
            count = probe.non_json_stdout_count
            noun = "line" if count == 1 else "lines"
            findings.append(
                rules.PROTO005.issue(
                    message=(
                        f"Non-JSON stdout output detected during stdio handshake "
                        f"({count} {noun} skipped). Strict MCP clients may fail to connect."
                    ),
                    client_id=probe.client_id,
                    path=probe.config_path or ".",
                    server_name=probe.server_name,
                    suggestion=rules.PROTO005.remediation,
                )
            )
        if probe.protocol_compat_warnings:
            parts = [
                f"{method} missing/invalid {', '.join(fields)}"
                for method, fields in sorted(probe.protocol_compat_warnings.items())
            ]
            findings.append(
                rules.PROTO006.issue(
                    message=(
                        "MCP 2026-07-28 response compatibility warning: "
                        + "; ".join(parts)
                        + ". Strict 2026-07-28 clients may reject these responses."
                    ),
                    client_id=probe.client_id,
                    path=probe.config_path or ".",
                    server_name=probe.server_name,
                    suggestion=rules.PROTO006.remediation,
                )
            )
        for tool in probe.tools:
            for code in tool.findings:
                rule = rules.get_rule(code)
                findings.append(
                    rule.issue(
                        message=f"Tool {tool.name!r}: {rule.title}.",
                        client_id=probe.client_id,
                        path=probe.config_path or ".",
                        server_name=probe.server_name,
                        suggestion=rule.remediation,
                    )
                )
    return findings
