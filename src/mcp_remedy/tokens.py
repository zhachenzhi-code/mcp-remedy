"""Token footprint estimation and bloat auditing for MCP tool schemas."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from .models import HandshakeResult, ToolSchema


def estimate_text_tokens(text: str) -> int:
    """Zero-dependency token estimator calibrated for JSON schemas + mixed CJK/ASCII."""
    if not text:
        return 0
    cjk_chars = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other_chars = len(text) - cjk_chars
    # CJK averages ~1.5 chars/token; compact JSON/ASCII averages ~3.8 chars/token
    return max(1, math.ceil(cjk_chars / 1.5 + other_chars / 3.8))


def estimate_tool_tokens(raw_tool: dict[str, Any]) -> int:
    """Estimate the prompt token cost of a single MCP tool definition."""
    serialized = json.dumps(raw_tool, ensure_ascii=False, separators=(",", ":"))
    # Add small constant framing overhead for tool wrapper in LLM system prompt
    return estimate_text_tokens(serialized) + 12


def parse_tool_schemas(raw_tools: list[Any]) -> list[ToolSchema]:
    """Convert raw `tools/list` entries into ToolSchema objects with token counts."""
    parsed: list[ToolSchema] = []
    for item in raw_tools:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        desc = str(item.get("description") or "")
        schema = item.get("inputSchema")
        input_schema = schema if isinstance(schema, dict) else {}
        tokens = estimate_tool_tokens(item)
        parsed.append(
            ToolSchema(
                name=name,
                description=desc,
                input_schema=input_schema,
                estimated_tokens=tokens,
            )
        )
    return parsed


@dataclass
class ServerTokenUsage:
    client_id: str
    server_name: str
    tool_count: int
    estimated_tokens: int
    share_pct: float
    heaviest_tools: list[ToolSchema] = field(default_factory=list)
    scope: str = "custom"

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "server_name": self.server_name,
            "tool_count": self.tool_count,
            "estimated_tokens": self.estimated_tokens,
            "share_pct": round(self.share_pct, 1),
            "scope": self.scope,
            "heaviest_tools": [t.to_dict() for t in self.heaviest_tools],
        }


@dataclass
class DuplicateToolWarning:
    tool_name: str
    servers: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {"tool_name": self.tool_name, "servers": list(self.servers)}


@dataclass
class TokenAuditReport:
    total_servers: int
    total_tools: int
    total_tokens: int
    budget: int
    grade: str
    servers: list[ServerTokenUsage] = field(default_factory=list)
    heavy_tools: list[tuple[str, ToolSchema]] = field(default_factory=list)
    duplicate_tools: list[DuplicateToolWarning] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_servers": self.total_servers,
            "total_tools": self.total_tools,
            "total_tokens": self.total_tokens,
            "budget": self.budget,
            "grade": self.grade,
            "servers": [s.to_dict() for s in self.servers],
            "heavy_tools": [
                {"server": srv, **tool.to_dict()} for srv, tool in self.heavy_tools
            ],
            "duplicate_tools": [d.to_dict() for d in self.duplicate_tools],
        }


def compute_grade(total_tokens: int, budget: int) -> str:
    if budget <= 0:
        return "A"
    ratio = total_tokens / budget
    if ratio <= 0.4:
        return "A"
    if ratio <= 0.75:
        return "B"
    if ratio <= 1.0:
        return "C"
    return "D"


def audit_probes(
    probes: list[HandshakeResult],
    *,
    budget: int = 12000,
    heavy_tool_threshold: int = 400,
) -> TokenAuditReport:
    """Analyze token footprint, heavy schemas, and tool name collisions across probes."""
    ok_probes = [p for p in probes if p.ok]
    total_tokens = sum(p.estimated_tokens for p in ok_probes)
    total_tools = sum(len(p.tools) for p in ok_probes)

    server_usages: list[ServerTokenUsage] = []
    heavy_tools: list[tuple[str, ToolSchema]] = []
    tool_owners: dict[str, list[str]] = {}

    for p in ok_probes:
        share = (p.estimated_tokens / total_tokens * 100.0) if total_tokens > 0 else 0.0
        sorted_tools = sorted(p.tools, key=lambda t: t.estimated_tokens, reverse=True)
        server_usages.append(
            ServerTokenUsage(
                client_id=p.client_id,
                server_name=p.server_name,
                tool_count=len(p.tools),
                estimated_tokens=p.estimated_tokens,
                share_pct=share,
                heaviest_tools=sorted_tools[:3],
                scope=p.scope,
            )
        )
        owner_label = f"{p.client_id}/{p.scope}:{p.server_name}"
        for tool in p.tools:
            tool_owners.setdefault(tool.name, []).append(owner_label)
            if tool.estimated_tokens >= heavy_tool_threshold:
                heavy_tools.append((owner_label, tool))

    server_usages.sort(key=lambda s: s.estimated_tokens, reverse=True)
    heavy_tools.sort(key=lambda pair: pair[1].estimated_tokens, reverse=True)

    duplicates = [
        DuplicateToolWarning(tool_name=tname, servers=owners)
        for tname, owners in sorted(tool_owners.items())
        if len(owners) > 1
    ]

    return TokenAuditReport(
        total_servers=len(ok_probes),
        total_tools=total_tools,
        total_tokens=total_tokens,
        budget=budget,
        grade=compute_grade(total_tokens, budget) if ok_probes else "N/A",
        servers=server_usages,
        heavy_tools=heavy_tools,
        duplicate_tools=duplicates,
    )
