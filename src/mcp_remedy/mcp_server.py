"""Line-delimited MCP stdio server. Stdout is reserved for JSON-RPC responses."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import __version__
from .backup import list_backups
from .counting import select_counter
from .diagnostics import diagnose_configs
from .discovery import CLIENT_REGISTRY, discover_configs, resolve_endpoint
from .handshake import probe_configs
from .jsonc import strict_loads
from .matrix import server_matrix
from .models import ClientConfig
from .policy import DEFAULT, Policy
from .protocol import MAX_MESSAGE, MCP_PROTOCOL_VERSION, SUPPORTED
from .redaction import protected_values, scrub, tool_error_message
from .rules import list_rules
from .sync import compare_configs
from .tokens import audit_probes
from .tool_checks import probe_issues

_SELECTION = {
    "client": {"type": "string", "enum": sorted(CLIENT_REGISTRY)},
    "workspace": {"type": "string", "minLength": 1, "description": "Also scan this directory."},
    "workspace_only": {
        "type": ["boolean", "string"],
        "minLength": 1,
        "description": "Skip globals. Supply a directory, or true with workspace.",
    },
}
_LIVE = {
    "timeout": {"type": "number", "exclusiveMinimum": 0, "maximum": 86400, "default": 8},
    "jobs": {"type": "integer", "minimum": 1, "maximum": 32, "default": 1},
}
_ENDPOINT = {"type": "string", "minLength": 1, "description": "Global client ID or file path."}


def _tool(name: str, description: str, properties: dict, *required: str) -> dict:
    schema = {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }
    if "workspace_only" in properties:
        schema["allOf"] = [
            {
                "if": {
                    "required": ["workspace_only"],
                    "properties": {"workspace_only": {"const": True}},
                },
                "then": {"required": ["workspace"]},
            },
            {
                "if": {"required": ["workspace"]},
                "then": {"properties": {"workspace_only": {"type": "boolean"}}},
            },
        ]
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
        # The live operations can execute programs outside our control.
        "annotations": {"readOnlyHint": name not in ("check_configs", "audit_tokens")},
    }


TOOLS = {
    tool["name"]: tool
    for tool in (
        _tool(
            "list_rules",
            "List built-in diagnostic rules or explain one code.",
            {"code": {"type": "string", "minLength": 1}},
        ),
        _tool("scan_configs", "Discover MCP configurations and redacted servers.", _SELECTION),
        _tool(
            "check_configs",
            "Check configurations and drift. probe=true starts programs or contacts endpoints. "
            "Only probe trusted configurations.",
            {
                **_SELECTION,
                **_LIVE,
                "deep": {
                    "type": "boolean",
                    "default": False,
                    "description": "Start live probes, ping, list advertised resources and prompts.",
                },
                "probe": {"type": "boolean", "default": False},
            },
        ),
        _tool(
            "audit_tokens",
            "Live audit of tool costs and duplicate names. Starts programs or contacts "
            "endpoints. Only run on trusted configurations.",
            {
                **_SELECTION,
                **_LIVE,
                "budget": {"type": "integer", "minimum": 1, "default": 12000},
                "context_window": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000000000,
                    "default": 128000,
                },
                "tokenizer": {
                    "type": "string",
                    "enum": ["estimated", "o200k_base", "cl100k_base"],
                    "default": "estimated",
                },
                "require_exact": {"type": "boolean", "default": False},
                "heavy_threshold": {"type": "integer", "minimum": 1, "default": 400},
            },
        ),
        _tool(
            "diff_configs",
            "Compare portable server fields without returning their values.",
            {"source": _ENDPOINT, "target": _ENDPOINT},
            "source",
            "target",
        ),
        _tool(
            "list_backups",
            "List timestamped backups without reading their contents.",
            _SELECTION,
        ),
        _tool(
            "server_matrix",
            "Compare configured servers across clients without probing. Returns clients, rows with status cells, and unreadable columns.",
            _SELECTION,
        ),
    )
}


def _valid_arguments(schema: dict, args: Any) -> bool:
    """Check the small subset of JSON Schema used by this fixed tool catalog."""
    if not isinstance(args, dict) or not args.keys() >= set(schema["required"]):
        return False
    only = args.get("workspace_only")
    if (only is True and "workspace" not in args) or (
        isinstance(only, str) and "workspace" in args
    ):
        return False
    for key, value in args.items():
        rule = schema["properties"].get(key)
        if not rule:
            return False
        kind = rule["type"]
        kinds = kind if isinstance(kind, list) else [kind]
        if isinstance(value, str):
            if "string" not in kinds or not value.strip() or "\x00" in value:
                return False
            if "enum" in rule and value not in rule["enum"]:
                return False
        elif isinstance(value, bool):
            if "boolean" not in kinds:
                return False
        elif kind == "number" and isinstance(value, (float, int)):
            if not rule["exclusiveMinimum"] < value <= rule["maximum"]:
                return False
        elif kind == "integer" and isinstance(value, int):
            if value < rule["minimum"] or ("maximum" in rule and value > rule["maximum"]):
                return False
        else:
            return False
    return True


def _discover(args: dict, backups: bool, policy: Policy = DEFAULT) -> list[ClientConfig]:
    only = args.get("workspace_only", False)
    directory = args.get("workspace")
    if isinstance(only, str):
        directory = only
    workspace = Path(directory).expanduser() if directory else None
    if workspace and not workspace.is_dir():
        raise ValueError("Invalid workspace.")
    return discover_configs(
        clients=[args["client"]] if "client" in args else None,
        workspace=workspace,
        workspace_only=bool(only),
        include_missing=backups,
        extra=policy.clients,
    )


def _diagnostics(
    configs: list[ClientConfig], args: dict, *, audit_only: bool, policy: Policy = DEFAULT
) -> dict:
    counter = select_counter(
        args.get("tokenizer", "estimated"), args.get("require_exact", False)
    )
    probes = []
    if audit_only or args.get("probe") or args.get("deep"):
        probes = probe_configs(
            configs,
            server=None,
            timeout=args.get("timeout", 8),
            jobs=args.get("jobs", 1),
            deep=args.get("deep", False),
            counter=counter,
        )
    # Subprocess logs may contain arbitrary untrusted data.
    summaries = [{**p.to_dict(), "stderr": None} for p in probes]
    failed = [p for p in summaries if not p["ok"]]
    if audit_only:
        errors = [c.parse_error for c in configs if c.parse_error]
        audit = audit_probes(
            probes,
            budget=args.get("budget", 12000),
            counter=counter,
            context_window=args.get("context_window", 128000),
            heavy_tool_threshold=args.get("heavy_threshold", 400),
        )
        return {
            "audit": audit.to_dict(),
            "complete": not failed and not errors,
            "failed_probes": failed,
            "parse_errors": errors,
        }

    issues = policy.apply(configs, diagnose_configs(configs) + probe_issues(probes))
    return {
        "configs": [c.to_dict() for c in configs],
        "issues": [i.to_dict() for i in issues],
        "probes": summaries,
        "audit": audit_probes(probes).to_dict() if probes else None,
        "summary": {
            "errors": len(failed) + sum(i.severity == "error" for i in issues),
            "warnings": sum(i.severity == "warning" for i in issues),
        },
    }


def _run_tool(name: str, args: dict, policy: Policy = DEFAULT) -> dict:
    if name == "list_rules":
        return list_rules(args.get("code"), policy.rules)
    if name == "diff_configs":
        configs = [
            resolve_endpoint(args[key], extra=policy.clients) for key in ("source", "target")
        ]
        if any(not c.exists or c.parse_error for c in configs):
            raise ValueError("Unreadable endpoint.")
        output = {"differences": compare_configs(*configs)}
    else:
        configs = _discover(args, name == "list_backups", policy)
        if name == "server_matrix":
            return server_matrix(configs)
        if name == "list_backups":
            output = {"backups": [b.to_dict() for b in list_backups(configs)]}
        elif name == "scan_configs":
            output = {"configs": [c.to_dict() for c in configs]}
        else:
            output = _diagnostics(
                configs, args, audit_only=name == "audit_tokens", policy=policy
            )
    return scrub(output, protected_values(configs))


def _error(request_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class Session:
    def __init__(self, policy: Policy = DEFAULT) -> None:
        self.policy = policy
        self.tools = deepcopy(TOOLS) if policy.clients else TOOLS
        if policy.clients:
            ids = sorted([*CLIENT_REGISTRY, *(c.client_id for c in policy.clients)])
            for tool in self.tools.values():
                properties = tool["inputSchema"]["properties"]
                if "client" in properties:
                    properties["client"]["enum"] = ids
        self.version: str | None = None
        self.ready = False

    def respond(self, message: Any) -> dict | list[dict] | None:
        if not isinstance(message, list):
            return self._single(message)
        if not message:
            return _error(None, -32600, "Invalid Request")
        responses = []
        size = 2
        for item in message:
            response = self._single(item)
            if response is not None:
                size += len(_encode(response)) + 1
                if size > MAX_MESSAGE:
                    return _error(None, -32603, "Response too large")
                responses.append(response)
        return responses or None

    def _single(self, message: Any) -> dict | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, -32600, "Invalid Request")
        method = message.get("method")
        seq = message.get("id")
        if not isinstance(method, str) or (
            seq is not None and type(seq) not in (int, float, str)
        ):
            return _error(None, -32600, "Invalid Request")
        params = message.get("params", {})
        if "id" not in message:
            if (
                method == "notifications/initialized"
                and self.version
                and isinstance(params, dict)
            ):
                self.ready = True
            return None
        if method not in ("initialize", "ping", "tools/list", "tools/call"):
            return _error(seq, -32601, "Method not found")
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            return _error(seq, -32602, "Invalid params")
        result: dict[str, Any] = {}
        if method == "initialize":
            version = params.get("protocolVersion")
            if not isinstance(version, str) or not version.strip():
                return _error(seq, -32602, "Expected protocolVersion")
            if not isinstance(params.get("capabilities", {}), dict) or not isinstance(
                params.get("clientInfo", {}), dict
            ):
                return _error(seq, -32602, "Invalid initialization parameters")
            if self.version:
                return _error(seq, -32600, "Already initialized")
            self.version = version if version in SUPPORTED else MCP_PROTOCOL_VERSION
            result = {
                "protocolVersion": self.version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mcp-remedy", "version": __version__},
            }
        elif method == "ping":
            pass
        elif not self.ready:
            return _error(seq, -32002, "Server not initialized")
        elif method == "tools/list":
            if params.keys() - {"_meta"}:
                return _error(seq, -32602, "Invalid list parameters")
            result = {"tools": list(self.tools.values())}
        else:
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or name not in TOOLS:
                return _error(seq, -32602, "Unknown tool")
            if params.keys() - {"_meta", "name", "arguments"} or not _valid_arguments(
                self.tools[name]["inputSchema"], args
            ):
                return _error(seq, -32602, "Invalid tool arguments")
            try:
                data = _run_tool(name, args, self.policy)
                content = json.dumps(data, allow_nan=False)
            except Exception as exc:  # noqa: BLE001 - isolate untrusted handler failures
                result = {
                    "isError": True,
                    "content": [{"type": "text", "text": tool_error_message(exc)}],
                }
            else:
                result = {
                    "isError": False,
                    "content": [{"type": "text", "text": content}],
                }
                if self.version in ("2025-06-18", MCP_PROTOCOL_VERSION):
                    result["structuredContent"] = data
        return {"jsonrpc": "2.0", "id": seq, "result": result}


def _encode(response: dict | list) -> bytes:
    return json.dumps(response, separators=(",", ":"), allow_nan=False).encode()


def serve(policy: Policy = DEFAULT) -> int:
    session = Session(policy)
    stream = sys.stdin.buffer
    try:
        while line := stream.readline(MAX_MESSAGE + 1):
            if len(line) > MAX_MESSAGE:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_MESSAGE + 1)
                response = _error(None, -32600, "Request too large")
            elif not line.strip():
                continue
            else:
                try:
                    message = strict_loads(line.decode("utf-8"))
                except (ValueError, RecursionError):
                    response = _error(None, -32700, "Parse error")
                else:
                    try:
                        response = session.respond(message)
                    except Exception:  # noqa: BLE001 - isolate each RPC request
                        # Never echo exception text or request data across the protocol boundary.
                        response = _error(None, -32603, "Internal error")
            if response is not None:
                try:
                    encoded = _encode(response)
                except (ValueError, TypeError, RecursionError, OverflowError):
                    encoded = _encode(_error(None, -32603, "Internal error"))
                if len(encoded) >= MAX_MESSAGE:
                    seq = response.get("id") if isinstance(response, dict) else None
                    encoded = _encode(_error(seq, -32603, "Response too large"))
                    if len(encoded) >= MAX_MESSAGE:
                        encoded = _encode(_error(None, -32603, "Response too large"))
                sys.stdout.buffer.write(encoded + b"\n")
                sys.stdout.buffer.flush()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0
