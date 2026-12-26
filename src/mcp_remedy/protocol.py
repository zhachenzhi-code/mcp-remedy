"""Shared JSON-RPC lifecycle for stdio and HTTP transports."""

from __future__ import annotations

import time
from typing import Any, Protocol

from . import __version__
from .models import HandshakeResult
from .tokens import parse_tool_schemas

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


def handshake(session: TransportSession, result: HandshakeResult) -> None:
    init = request(
        session,
        1,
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
    if "tools" not in capabilities:
        result.tool_count = 0
        return
    if not isinstance(capabilities["tools"], dict):
        raise TypeError("initialize: invalid tools capability")
    seen: set[str] = set()
    params: dict[str, str] = {}
    tools = []
    for page in range(MAX_PAGES):
        response = request(session, page + 2, "tools/list", params)
        items = response.get("tools")
        if not isinstance(items, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not item["name"].strip()
            for item in items
        ):
            raise ValueError("tools/list: malformed tools array")
        if len(tools) + len(items) > MAX_TOOLS:
            raise ValueError("tools/list: too many tools")
        tools.extend(parse_tool_schemas(items))
        result.pages += 1
        if "nextCursor" not in response:
            break
        cursor = response["nextCursor"]
        if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in seen:
            raise ValueError("tools/list: invalid or repeated nextCursor")
        seen.add(cursor)
        params = {"cursor": cursor}
    else:
        raise ValueError("tools/list: too many pages")
    result.tools = tools
    result.tool_count = len(tools)
    result.tool_names = [t.name for t in tools]
    result.estimated_tokens = sum(t.estimated_tokens for t in tools)
