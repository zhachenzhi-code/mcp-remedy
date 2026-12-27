"""Shared JSON-RPC lifecycle for stdio and HTTP transports."""

from __future__ import annotations

import time
from typing import Any, Protocol

from . import __version__
from .models import HandshakeResult
from .tokens import parse_tool_schemas
from .tool_checks import lint_tool

MCP_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED = {MCP_PROTOCOL_VERSION, "2025-06-18", "2025-03-26", "2024-11-05"}
MAX_MESSAGE = 4 * 1024 * 1024
MAX_PAGES = 100
MAX_TOOLS = 10000


class TransportSession(Protocol):
    version: str | None

    def send(self, message: dict[str, Any]) -> Any: ...


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("Timed out")
    return seconds


def request(session: TransportSession, seq: int, method: str, params: dict) -> dict:
    message = session.send({"jsonrpc": "2.0", "id": seq, "method": method, "params": params})
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError(f"{method}: invalid JSON-RPC envelope")
    if type(message.get("id")) is not int or message["id"] != seq:
        raise ValueError(f"{method}: response id mismatch")
    if "error" in message:
        error = message["error"]
        detail = error.get("message") if isinstance(error, dict) else None
        raise ValueError(f"{method}: JSON-RPC error: {str(detail or 'unspecified')[:500]}")
    if not isinstance(message.get("result"), dict):
        raise TypeError(f"{method}: missing or invalid result")
    return message["result"]


def handshake(
    session: TransportSession, result: HandshakeResult, *, deep: bool = False
) -> None:
    seq = 0

    def call(method: str, params: dict) -> dict:
        nonlocal seq
        seq += 1
        start = time.monotonic()
        try:
            return request(session, seq, method, params)
        finally:
            result.timings_ms.setdefault(method, []).append(
                round((time.monotonic() - start) * 1000, 3)
            )

    init = call(
        "initialize",
        {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "mcp-remedy", "version": __version__},
        },
    )
    version = init.get("protocolVersion")
    info = init.get("serverInfo")
    capabilities = init.get("capabilities", {})
    if not isinstance(version, str) or version not in SUPPORTED:
        raise ValueError("initialize: unsupported or missing protocolVersion")
    if not isinstance(info, dict) or not all(
        isinstance(info.get(k), str) for k in ("name", "version")
    ):
        raise ValueError("initialize: invalid serverInfo")
    if not isinstance(capabilities, dict):
        raise TypeError("initialize: invalid capabilities")
    result.protocol_version = session.version = version
    result.server_name_reported = info["name"]
    result.server_version = info["version"]
    session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def inventory(kind: str) -> int:
        if not isinstance(capabilities[kind], dict):
            raise TypeError(f"initialize: invalid {kind} capability")
        method = kind + "/list"
        seen: set[str] = set()
        params: dict[str, str] = {}
        count = 0
        for _ in range(MAX_PAGES):
            response = call(method, params)
            items = response.get(kind)
            keys = ("name", "uri") if kind == "resources" else ("name",)
            if not isinstance(items, list) or any(
                not isinstance(item, dict)
                or not all(isinstance(item.get(k), str) and item[k].strip() for k in keys)
                for item in items
            ):
                raise ValueError(f"{method}: malformed {kind} array")
            count += len(items)
            if count > MAX_TOOLS:
                raise ValueError(f"{method}: too many {kind}")
            if kind == "tools":
                parsed = parse_tool_schemas(items)
                for raw, tool in zip(items, parsed):
                    tool.findings = lint_tool(raw)
                    if "SEC008" in tool.findings:
                        tool.description = "[Withheld: SEC008]"
                tools.extend(parsed)
                result.pages += 1
            if "nextCursor" not in response:
                return count
            cursor = response["nextCursor"]
            if (
                not isinstance(cursor, str)
                or not cursor
                or len(cursor) > 4096
                or cursor in seen
            ):
                raise ValueError(f"{method}: invalid or repeated nextCursor")
            seen.add(cursor)
            params = {"cursor": cursor}
        raise ValueError(f"{method}: too many pages")

    tools = []
    result.tool_count = inventory("tools") if "tools" in capabilities else 0
    result.tools = tools
    result.tool_names = [t.name for t in tools]
    result.estimated_tokens = sum(t.estimated_tokens for t in tools)
    if deep:
        call("ping", {})
        result.ping_ms = result.timings_ms["ping"][0]
        if "resources" in capabilities:
            result.resource_count = inventory("resources")
        if "prompts" in capabilities:
            result.prompt_count = inventory("prompts")
