"""Local, bounded ingestion of complete tools/list exports."""

from __future__ import annotations

from pathlib import Path

from .counting import Counter
from .jsonc import strict_loads
from .models import HandshakeResult, valid_server_name
from .protocol import MAX_MESSAGE, MAX_TOOLS
from .tokens import parse_tool_schemas


def read_exports(files: list[str], counter: Counter) -> list[HandshakeResult]:
    results = []
    names = set()
    for filename in files:
        path = Path(filename).expanduser()
        name = path.stem
        if name in names or not valid_server_name(name):
            raise ValueError("Use distinct, printable --schema-file basenames for each server.")
        names.add(name)
        if not path.is_file():
            raise ValueError(f"Expected a regular tools JSON file: {path}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_MESSAGE + 1)
        if len(raw) > MAX_MESSAGE:
            raise ValueError("Schema file exceeds the 4 MiB limit.")
        try:
            data = strict_loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError, OverflowError):
            raise ValueError(f"Invalid JSON in schema file {name}.") from None
        if isinstance(data, dict) and "result" in data:
            if "error" in data or "tools" in data or not isinstance(data["result"], dict):
                raise ValueError("Invalid tools/list response envelope.")
            data = data["result"]
        if isinstance(data, dict):
            if "nextCursor" in data or "error" in data:
                raise ValueError("Incomplete tools/list export. Combine all pages first.")
            data = data.get("tools")
        if (
            not isinstance(data, list)
            or len(data) > MAX_TOOLS
            or any(
                not isinstance(t, dict)
                or not isinstance(t.get("name"), str)
                or not valid_server_name(t["name"])
                for t in data
            )
        ):
            raise ValueError(
                "Expected a tools array with valid tool names, tools or result.tools."
            )
        try:
            tools = parse_tool_schemas(data, counter)
        except (ValueError, RecursionError, OverflowError):
            raise ValueError("The tool definitions cannot be serialized safely.") from None
        for tool in tools:
            # Even short descriptions can contain untrusted instructions and private examples.
            tool.description = ""
        results.append(
            HandshakeResult(
                name,
                "offline",
                "unknown",
                True,
                0,
                tools=tools,
                tool_count=len(tools),
                estimated_tokens=sum(t.estimated_tokens for t in tools),
            )
        )
    return results
