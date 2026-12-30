"""Line-delimited MCP stdio server backed by RemedyService.

Stdout is reserved strictly for JSON-RPC responses. Default tools are read-only or
plan-only previews; write execution requires explicit --allow-writes opt-in.
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import __version__
from .discovery import CLIENT_REGISTRY
from .jsonc import strict_loads
from .policy import DEFAULT, Policy
from .protocol import (
    LEGACY_PROTOCOL_VERSION,
    MAX_MESSAGE,
    MCP_PROTOCOL_VERSION,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    STATELESS_VERSIONS,
    SUPPORTED,
    VERSION_ORDER,
)
from .redaction import tool_error_message
from .service import RemedyService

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
_STRING_LIST = {"type": "array", "items": {"type": "string"}}


def _tool(
    name: str,
    description: str,
    properties: dict,
    *required: str,
    read_only: bool | None = None,
) -> dict:
    schema: dict[str, Any] = {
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
    is_ro = (
        read_only
        if read_only is not None
        else name not in ("check_configs", "audit_tokens", "apply_edit")
    )
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
        "annotations": {"readOnlyHint": is_ro},
    }


TOOLS: dict[str, dict[str, Any]] = {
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
                "explain": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include 8-stage structured diagnoses and probe coverage stats.",
                },
                "probe": {"type": "boolean", "default": False},
                "server": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional server name filter.",
                },
                "why_tool": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Explain why exact tool NAME is or is not visible for each matching server.",
                },
            },
        ),
        _tool(
            "explain_configs",
            "Pure static 8-stage diagnosis with concrete field/ID evidence, tool visibility, and cross-client contrast. "
            "Never launches processes or contacts networks.",
            {
                **_SELECTION,
                "server": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional server name filter.",
                },
                "why_tool": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional exact tool name to analyze static config filter visibility.",
                },
            },
            read_only=True,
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
        _tool(
            "inspect_client_capabilities",
            "List declarative client profiles including toggle support, env syntax and placeholders.",
            {"client": {"type": "string", "enum": sorted(CLIENT_REGISTRY)}},
            read_only=True,
        ),
        _tool(
            "plan_edit",
            "Preview a redacted in-place server edit and return a copyable CLI command without writing to disk.",
            {
                "target": _ENDPOINT,
                "server": {"type": "string", "minLength": 1},
                "patch": {"type": "object"},
            },
            "target",
            "server",
            "patch",
            read_only=True,
        ),
        _tool(
            "plan_fix",
            "Preview safe automatic configuration fixes without writing to disk.",
            {
                "target": _ENDPOINT,
                "extract_secrets": {"type": "boolean", "default": False},
            },
            "target",
            read_only=True,
        ),
        _tool(
            "plan_sync",
            "Preview synchronizing servers from source to target without writing to disk.",
            {
                "source": _ENDPOINT,
                "target": _ENDPOINT,
                "only": _STRING_LIST,
                "exclude": _STRING_LIST,
                "overwrite": {"type": "boolean", "default": False},
                "include_disabled": {"type": "boolean", "default": False},
            },
            "source",
            "target",
            read_only=True,
        ),
        _tool(
            "snapshot_schema",
            "Export a fully anonymized structural schema snapshot safe for sharing.",
            _SELECTION,
            read_only=True,
        ),
    )
}

WRITE_TOOLS: dict[str, dict[str, Any]] = {
    tool["name"]: tool
    for tool in (
        _tool(
            "apply_edit",
            "Apply a previously reviewed server edit with automatic backup. Requires confirm=true and expected_revision from plan_edit.",
            {
                "target": _ENDPOINT,
                "server": {"type": "string", "minLength": 1},
                "patch": {"type": "object"},
                "expected_revision": {"type": "string", "minLength": 1},
                "confirm": {"type": "boolean"},
            },
            "target",
            "server",
            "patch",
            "expected_revision",
            "confirm",
            read_only=False,
        ),
    )
}


def _valid_arguments(schema: dict, args: Any) -> bool:
    """Validate arguments against the JSON Schema subset used by the tool catalog."""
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
        if isinstance(value, bool):
            if "boolean" not in kinds:
                return False
        elif isinstance(value, str):
            if "string" not in kinds or not value.strip() or "\x00" in value:
                return False
            if "enum" in rule and value not in rule["enum"]:
                return False
        elif isinstance(value, int):
            if "integer" in kinds:
                if value < rule.get("minimum", value) or value > rule.get("maximum", value):
                    return False
            elif "number" in kinds:
                if not rule["exclusiveMinimum"] < value <= rule["maximum"]:
                    return False
            else:
                return False
        elif isinstance(value, float):
            if "number" not in kinds or not rule["exclusiveMinimum"] < value <= rule["maximum"]:
                return False
        elif isinstance(value, dict):
            if "object" not in kinds:
                return False
        elif isinstance(value, list):
            if "array" not in kinds:
                return False
            item_rule = rule.get("items")
            if (
                item_rule
                and item_rule.get("type") == "string"
                and not all(isinstance(v, str) and v.strip() and "\x00" not in v for v in value)
            ):
                return False
        else:
            return False
    return True


def _discover(service: RemedyService, args: dict, backups: bool):
    only = args.get("workspace_only", False)
    directory = args.get("workspace")
    if isinstance(only, str):
        directory = only
    workspace = Path(directory).expanduser() if directory else None
    if workspace and not workspace.is_dir():
        raise ValueError("Invalid workspace.")
    return service.discover(
        clients=[args["client"]] if "client" in args else None,
        workspace=workspace,
        workspace_only=bool(only),
        include_missing=backups,
    )


def _run_tool(
    name: str,
    args: dict,
    policy: Policy = DEFAULT,
    *,
    service: RemedyService | None = None,
    allow_writes: bool = False,
) -> dict:
    svc = service or RemedyService(policy)
    try:
        if name == "list_rules":
            return svc.rules(args.get("code"))
        if name == "inspect_client_capabilities":
            return svc.clients(args.get("client"))
        if name == "diff_configs":
            return svc.diff(args["source"], args["target"])
        if name == "plan_edit":
            return svc.plan_edit(args["target"], args["server"], args["patch"])
        if name == "apply_edit":
            if not allow_writes:
                raise PermissionError("Write tools require --allow-writes.")
            return svc.apply_edit(
                args["target"],
                args["server"],
                args["patch"],
                expected_revision=args["expected_revision"],
                confirm=args["confirm"],
            )
        if name == "plan_fix":
            return svc.plan_fix(
                args["target"], extract_secrets=args.get("extract_secrets", False)
            )
        if name == "plan_sync":
            return svc.plan_sync(
                args["source"],
                args["target"],
                only=set(args["only"]) if "only" in args else None,
                exclude=set(args["exclude"]) if "exclude" in args else None,
                overwrite=args.get("overwrite", False),
                include_disabled=args.get("include_disabled", False),
            )
        configs = _discover(svc, args, name == "list_backups")
        if name == "server_matrix":
            return svc.matrix(configs)
        if name == "list_backups":
            return svc.backups(configs)
        if name == "scan_configs":
            return svc.scan(configs)
        if name == "snapshot_schema":
            return svc.snapshot_schema(configs)
        if name == "explain_configs":
            return svc.explain(
                configs, server=args.get("server"), why_tool=args.get("why_tool")
            )
        if name == "audit_tokens":
            return svc.audit(
                configs,
                timeout=args.get("timeout", 8),
                jobs=args.get("jobs", 1),
                budget=args.get("budget", 12000),
                context_window=args.get("context_window", 128000),
                tokenizer=args.get("tokenizer", "estimated"),
                require_exact=args.get("require_exact", False),
                heavy_threshold=args.get("heavy_threshold", 400),
            )
        return svc.check(
            configs,
            probe=args.get("probe", False),
            deep=args.get("deep", False),
            server=args.get("server"),
            timeout=args.get("timeout", 8),
            jobs=args.get("jobs", 1),
            strip_stderr=True,
            explain=args.get("explain", False),
            why_tool=args.get("why_tool"),
        )
    finally:
        if service is None:
            svc.close()


def _error(request_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class Session:
    def __init__(self, policy: Policy = DEFAULT, *, allow_writes: bool = False) -> None:
        self.policy = policy
        self.allow_writes = allow_writes
        self.service = RemedyService(policy)
        catalog = {**TOOLS, **(WRITE_TOOLS if allow_writes else {})}
        self.tools = deepcopy(catalog)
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
        if method not in (
            "initialize",
            "server/discover",
            "ping",
            "tools/list",
            "tools/call",
        ):
            return _error(seq, -32601, "Method not found")
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            return _error(seq, -32602, "Invalid params")
        meta = params.get("_meta", {})
        meta_version = meta.get(META_PROTOCOL_VERSION)
        if meta_version is not None and (
            not isinstance(meta_version, str) or meta_version not in SUPPORTED
        ):
            return _error(seq, -32022, "Unsupported protocol version")
        stateless_req = meta_version in STATELESS_VERSIONS
        active_version = meta_version if stateless_req else self.version

        result: dict[str, Any] = {}
        if method == "server/discover":
            if params.keys() - {"_meta"}:
                return _error(seq, -32602, "Invalid discover parameters")
            result = {
                "resultType": "complete",
                "cacheScope": "private",
                "ttlMs": 0,
                "supportedVersions": list(VERSION_ORDER),
                "capabilities": {"tools": {"listChanged": False}},
                "_meta": {
                    META_SERVER_INFO: {"name": "mcp-remedy", "version": __version__}
                },
            }
        elif method == "initialize":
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
            if self.version in STATELESS_VERSIONS:
                self.ready = True
        elif method == "ping":
            if active_version in STATELESS_VERSIONS:
                result = {"resultType": "complete"}
        elif not self.ready and not stateless_req:
            return _error(seq, -32002, "Server not initialized")
        elif method == "tools/list":
            if params.keys() - {"_meta"}:
                return _error(seq, -32602, "Invalid list parameters")
            result = {"tools": list(self.tools.values())}
            if active_version in STATELESS_VERSIONS:
                result["resultType"] = "complete"
                result["cacheScope"] = "private"
                result["ttlMs"] = 0
        else:
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or name not in self.tools:
                return _error(seq, -32602, "Unknown tool")
            if params.keys() - {"_meta", "name", "arguments"} or not _valid_arguments(
                self.tools[name]["inputSchema"], args
            ):
                return _error(seq, -32602, "Invalid tool arguments")
            try:
                data = _run_tool(
                    name,
                    args,
                    self.policy,
                    service=self.service,
                    allow_writes=self.allow_writes,
                )
                content = json.dumps(data, allow_nan=False)
            except Exception as exc:  # noqa: BLE001 - isolate untrusted handler failures
                result = {
                    "isError": True,
                    "content": [{"type": "text", "text": tool_error_message(exc)}],
                }
                if active_version in STATELESS_VERSIONS:
                    result["resultType"] = "complete"
            else:
                result = {
                    "isError": False,
                    "content": [{"type": "text", "text": content}],
                }
                if active_version in ("2025-06-18", LEGACY_PROTOCOL_VERSION, MCP_PROTOCOL_VERSION):
                    result["structuredContent"] = data
                if active_version in STATELESS_VERSIONS:
                    result["resultType"] = "complete"
        return {"jsonrpc": "2.0", "id": seq, "result": result}


def _encode(response: dict | list) -> bytes:
    return json.dumps(response, separators=(",", ":"), allow_nan=False).encode()


def serve(policy: Policy = DEFAULT, *, allow_writes: bool = False) -> int:
    session = Session(policy, allow_writes=allow_writes)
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
    finally:
        session.service.close()
    return 0
