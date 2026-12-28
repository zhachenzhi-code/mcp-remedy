"""Token footprint estimation and bloat auditing for MCP tool schemas."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .counting import ESTIMATOR, Counter, estimate_text_tokens
from .models import HandshakeResult, ToolSchema
from .tool_checks import lint_tool

__all__ = [
    "DuplicateToolWarning",
    "ServerTokenUsage",
    "TokenAuditReport",
    "audit_probes",
    "compute_grade",
    "estimate_text_tokens",
    "estimate_tool_tokens",
    "parse_tool_schemas",
]


def estimate_tool_tokens(raw_tool: dict[str, Any]) -> int:
    return ESTIMATOR.tool(raw_tool)


def parse_tool_schemas(raw_tools: list[Any], counter: Counter = ESTIMATOR) -> list[ToolSchema]:
    """Convert raw `tools/list` entries into ToolSchema objects with token counts."""
    parsed: list[ToolSchema] = []
    for item in raw_tools:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        desc = str(item.get("description") or "")
        schema = item.get("inputSchema")
        input_schema = schema if isinstance(schema, dict) else {}
        findings = lint_tool(item)
        parsed.append(
            ToolSchema(
                name=name,
                description="[Withheld: SEC008]" if "SEC008" in findings else desc,
                input_schema=input_schema,
                estimated_tokens=counter.tool(item),
                description_tokens=counter.text(desc),
                findings=findings,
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
            "tokens": self.estimated_tokens,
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
    counter: Counter = field(default_factory=Counter)
    context_window: int = 128000
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    servers: list[ServerTokenUsage] = field(default_factory=list)
    heavy_tools: list[tuple[str, ToolSchema]] = field(default_factory=list)
    duplicate_tools: list[DuplicateToolWarning] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "count_mode": self.counter.mode,
            "tokenizer": self.counter.name,
            "tokenizer_warning": self.counter.warning,
            "context_window": self.context_window,
            "context_pct": round(self.total_tokens * 100 / self.context_window, 4),
            "recommendations": self.recommendations,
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
    counter: Counter = ESTIMATOR,
    context_window: int = 128000,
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

    recommendations = []
    if server_usages and total_tokens:
        top = server_usages[0]
        recommendations.append(
            {
                "kind": "review_server",
                "server": f"{top.client_id}/{top.scope}:{top.server_name}",
                "tokens": top.estimated_tokens,
                "share_pct": round(top.share_pct, 2),
                "context_pct": round(top.estimated_tokens * 100 / context_window, 4),
            }
        )
    for probe in ok_probes:
        for tool in probe.tools:
            if tool.description_tokens > 300:
                recommendations.append(
                    {
                        "kind": "shorten_description",
                        "server": f"{probe.client_id}/{probe.scope}:{probe.server_name}",
                        "tool": tool.name,
                        "description_tokens": tool.description_tokens,
                        "target_tokens": 300,
                    }
                )
    return TokenAuditReport(
        counter=counter,
        context_window=context_window,
        recommendations=recommendations,
        total_servers=len(ok_probes),
        total_tools=total_tools,
        total_tokens=total_tokens,
        budget=budget,
        grade=compute_grade(total_tokens, budget) if ok_probes else "N/A",
        servers=server_usages,
        heavy_tools=heavy_tools,
        duplicate_tools=duplicates,
    )
