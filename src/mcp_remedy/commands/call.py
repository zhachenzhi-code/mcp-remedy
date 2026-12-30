"""Inspect or invoke tools, resources and prompts on a live MCP session."""

from __future__ import annotations

import json
import os

from ..handshake import probe_server
from ..jsonc import strict_loads
from ..models import ClientConfig, ServerSpec
from ..protocol import ToolCall
from ..redaction import scrub_tool
from ..resolver import resolve_server_launch
from ..service import RemedyService, bound_live_output, summarize_content_block
from .common import _error, _safe_print

DISPLAY_LIMIT = 16_384
TRUNCATED = "[truncated]"
_summarize = summarize_content_block
_bound_output = bound_live_output


def run_tool(
    cfg: ClientConfig, spec: ServerSpec, tool: ToolCall, timeout: float, *, extra=()
) -> dict:
    """Use one session and the same output policy for browser and terminal calls."""
    env_snapshot = dict(os.environ)
    resolved = resolve_server_launch(cfg, spec, env=env_snapshot)
    result = probe_server(
        cfg.client_id,
        spec,
        timeout=timeout,
        tool=tool,
        resolved=resolved,
        env=env_snapshot,
    )
    data = {
        "server": spec.name,
        "tool": tool.name,
        "dry_run": tool.dry_run,
        "latency_ms": round(result.latency_ms, 2),
        "isError": not result.ok,
        **(tool.response or {}),
    }
    if "content" in data:
        data["content"] = [summarize_content_block(block) for block in data["content"]]
    data["exit_code"] = 2 if tool.suggestions is not None else int(data["isError"])
    if tool.suggestions is not None:
        data["suggestions"] = tool.suggestions
    if result.error:
        data["error"] = result.error
    if result.stderr:
        data["stderr"] = result.stderr
    schema = next((item.input_schema for item in result.tools if item.name == tool.name), None)
    all_extra = (*extra, *resolved.secret_values)
    safe = scrub_tool(data, tool.arguments, cfg, extra=all_extra, input_schema=schema)
    bound_live_output(safe)
    return safe


def _validate_target_server(args, cfg: ClientConfig) -> ServerSpec | None:
    if cfg.parse_error or not cfg.exists:
        return None
    return cfg.servers.get(args.server)


def call_tool(args, cfg: ClientConfig) -> int:
    if cfg.parse_error or not cfg.exists:
        return _error(args, "Select a readable configuration.")
    spec = cfg.servers.get(args.server)
    if spec is None:
        return _error(args, f"Unknown server: {args.server}")
    if spec.disabled:
        return _error(args, "Server disabled. Enable it before calling tools.")
    if not args.tool.strip() or not args.tool.isprintable():
        return _error(args, "Specify a tool name.")
    try:
        raw = (
            args.args_file.expanduser().read_text(encoding="utf-8-sig")
            if args.args_file
            else args.args
        )
        arguments = strict_loads(raw) if raw is not None else {}
        if not isinstance(arguments, dict):
            raise TypeError
    except (ValueError, TypeError, OSError, RecursionError, OverflowError):
        return _error(args, "Expected a readable JSON object in --args or --args-file.")
    tool = ToolCall(args.tool, arguments, args.dry_run)
    safe = run_tool(cfg, spec, tool, args.timeout)
    if not safe["exit_code"]:
        safe.pop("stderr", None)
    if args.json:
        _safe_print(json.dumps(safe, indent=2))
    else:
        _safe_print(
            f"{safe['server']} / {safe['tool']}  {safe['latency_ms']} ms  isError={safe['isError']}"
        )
        for key in ("error", "inputSchema", "content", "structuredContent", "stderr"):
            if key in safe:
                value = safe[key]
                _safe_print(
                    key
                    + ": "
                    + (
                        value
                        if isinstance(value, str)
                        else json.dumps(value, ensure_ascii=False, indent=2)
                    )
                )
    return safe["exit_code"]


def inspect_resource(args, cfg: ClientConfig) -> int:
    if cfg.parse_error or not cfg.exists:
        return _error(args, "Select a readable configuration.")
    spec = cfg.servers.get(args.server)
    if spec is None:
        return _error(args, f"Unknown server: {args.server}")
    if spec.disabled:
        return _error(args, "Server disabled. Enable it before reading resources.")
    service = RemedyService(args.policy)
    try:
        if args.uri:
            if not args.uri.strip() or not args.uri.isprintable():
                return _error(args, "Specify a valid resource URI.")
            safe = service.read_resource(cfg, args.server, args.uri, timeout=args.timeout)
        else:
            safe = service.list_resources(cfg, args.server, timeout=args.timeout)
    finally:
        service.close()
    if args.json:
        _safe_print(json.dumps(safe, indent=2))
    else:
        if args.uri:
            _safe_print(
                f"{safe['server']} · {safe.get('uri', args.uri)}  {safe.get('latency_ms', 0)} ms  isError={safe['isError']}"
            )
            for key in ("error", "contents"):
                if key in safe:
                    val = safe[key]
                    _safe_print(
                        key
                        + ": "
                        + (
                            val
                            if isinstance(val, str)
                            else json.dumps(val, ensure_ascii=False, indent=2)
                        )
                    )
        else:
            if safe.get("error"):
                _safe_print(f"Error: {safe['error']}")
            else:
                items = safe.get("resources", [])
                if not items:
                    _safe_print(f"{safe['server']}: no resources advertised.")
                for item in items:
                    _safe_print(f"{item.get('name', ''):24} {item.get('uri', '')}")
    return safe["exit_code"]


def inspect_prompt(args, cfg: ClientConfig) -> int:
    if cfg.parse_error or not cfg.exists:
        return _error(args, "Select a readable configuration.")
    spec = cfg.servers.get(args.server)
    if spec is None:
        return _error(args, f"Unknown server: {args.server}")
    if spec.disabled:
        return _error(args, "Server disabled. Enable it before inspecting prompts.")
    arguments: dict[str, str] = {}
    if args.args is not None or args.args_file is not None:
        try:
            raw = (
                args.args_file.expanduser().read_text(encoding="utf-8-sig")
                if args.args_file
                else args.args
            )
            parsed = strict_loads(raw) if raw is not None else {}
            if not isinstance(parsed, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()
            ):
                raise TypeError
            arguments = parsed
        except (ValueError, TypeError, OSError, RecursionError, OverflowError):
            return _error(
                args, "Expected a JSON object of string prompt arguments in --args or --args-file."
            )
    service = RemedyService(args.policy)
    try:
        if args.name:
            if not args.name.strip() or not args.name.isprintable():
                return _error(args, "Specify a valid prompt name.")
            safe = service.get_prompt(
                cfg, args.server, args.name, arguments, timeout=args.timeout
            )
        else:
            safe = service.list_prompts(cfg, args.server, timeout=args.timeout)
    finally:
        service.close()
    if args.json:
        _safe_print(json.dumps(safe, indent=2))
    else:
        if args.name:
            _safe_print(
                f"{safe['server']} / {safe.get('prompt', args.name)}  {safe.get('latency_ms', 0)} ms  isError={safe['isError']}"
            )
            for key in ("error", "description", "messages"):
                if key in safe:
                    val = safe[key]
                    _safe_print(
                        key
                        + ": "
                        + (
                            val
                            if isinstance(val, str)
                            else json.dumps(val, ensure_ascii=False, indent=2)
                        )
                    )
        else:
            if safe.get("error"):
                _safe_print(f"Error: {safe['error']}")
            else:
                items = safe.get("prompts", [])
                if not items:
                    _safe_print(f"{safe['server']}: no prompts advertised.")
                for item in items:
                    _safe_print(f"{item.get('name', ''):24} {item.get('description', '')}")
    return safe["exit_code"]
