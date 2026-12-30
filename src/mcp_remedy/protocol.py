"""Shared JSON-RPC lifecycle supporting MCP 2026-07-28 (stateless) and 2024–2025 handshakes."""

from __future__ import annotations

import time
from collections import Counter as NameCounter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import get_close_matches
from typing import Any, Protocol

from . import __version__
from .counting import ESTIMATOR, Counter
from .models import HandshakeResult
from .tokens import parse_tool_schemas

MCP_PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSION = "2025-11-25"
STATELESS_VERSIONS = {"2026-07-28"}
LEGACY_SUPPORTED = {"2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"}
SUPPORTED = STATELESS_VERSIONS | LEGACY_SUPPORTED
VERSION_ORDER = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

MAX_MESSAGE = 4 * 1024 * 1024
MAX_PAGES = 100
MAX_TOOLS = 10000


class AuthHttpError(ValueError):
    """Structured HTTP 401/403 error carrying status and classified auth code."""

    def __init__(self, message: str, *, status: int, auth_code: str) -> None:
        self.status = status
        self.auth_code = auth_code
        super().__init__(message)


class ResponseTimeoutError(TimeoutError):
    """Timed out before sending a request or waiting for a JSON-RPC response."""

    def __init__(
        self, method: str, message: str | None = None, *, sent: bool = True
    ) -> None:
        self.method = method
        self.sent = sent
        default_msg = (
            f"Timed out waiting for {method} response."
            if sent
            else f"Timed out before sending {method} request."
        )
        super().__init__(message or default_msg)


class RpcError(ValueError):
    """JSON-RPC error returned by a remote MCP peer."""

    def __init__(self, method: str, code: int | None, detail: str) -> None:
        self.method = method
        self.code = code
        self.detail = detail
        super().__init__(f"{method}: JSON-RPC error: {detail}")


class InventoryPaginationError(ValueError):
    """Raised when paginated inventory traversal breaks due to cursor or page limits."""

    def __init__(self, message: str, *, pages_fetched: int) -> None:
        self.pages_fetched = pages_fetched
        super().__init__(message)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class TransportSession(Protocol):
    version: str | None

    def send(self, message: dict[str, Any]) -> Any: ...


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("Timed out")
    return seconds


def stateless_meta(version: str = MCP_PROTOCOL_VERSION) -> dict[str, Any]:
    return {
        META_PROTOCOL_VERSION: version,
        META_CLIENT_INFO: {"name": "mcp-remedy", "version": __version__},
        META_CLIENT_CAPABILITIES: {},
    }


def with_protocol_meta(params: dict[str, Any], version: str | None) -> dict[str, Any]:
    """Attach 2026-07-28 per-request _meta envelope when speaking a stateless version."""
    if version not in STATELESS_VERSIONS:
        return params
    existing = params.get("_meta")
    merged = {**stateless_meta(version), **(existing if isinstance(existing, dict) else {})}
    return {**params, "_meta": merged}


def request(session: TransportSession, seq: int, method: str, params: dict) -> dict:
    message = session.send({"jsonrpc": "2.0", "id": seq, "method": method, "params": params})
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError(f"{method}: invalid JSON-RPC envelope")
    if type(message.get("id")) is not int or message["id"] != seq:
        raise ValueError(f"{method}: response id mismatch")
    if "error" in message:
        error = message["error"]
        code = error.get("code") if isinstance(error, dict) else None
        detail = error.get("message") if isinstance(error, dict) else None
        detail = str(detail or "unspecified")
        if len(detail) > 500:
            detail = "[truncated]"
        raise RpcError(method, code if isinstance(code, int) else None, detail)
    if not isinstance(message.get("result"), dict):
        raise TypeError(f"{method}: missing or invalid result")
    return message["result"]


def _parse_discover_result(
    discover: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any], bool]:
    versions = discover.get("supportedVersions")
    if (
        not isinstance(versions, list)
        or not versions
        or not all(isinstance(v, str) for v in versions)
    ):
        raise ValueError("server/discover: missing or invalid supportedVersions")
    selected = next((v for v in VERSION_ORDER if v in versions), None)
    if selected is None:
        raise ValueError("server/discover: no mutually supported protocol version")
    capabilities = discover.get("capabilities", {})
    if not isinstance(capabilities, dict):
        raise TypeError("server/discover: invalid capabilities")
    meta = discover.get("_meta")
    info = (
        meta.get(META_SERVER_INFO)
        if isinstance(meta, dict) and isinstance(meta.get(META_SERVER_INFO), dict)
        else discover.get("serverInfo")
    )
    if isinstance(info, dict) and all(isinstance(info.get(k), str) for k in ("name", "version")):
        server_info = {"name": info["name"], "version": info["version"]}
    else:
        server_info = {"name": "unknown", "version": "0.0.0"}
    return selected, server_info, capabilities, selected in STATELESS_VERSIONS


def _parse_init_result(
    init: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any], bool]:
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
    return (
        version,
        {"name": info["name"], "version": info["version"]},
        capabilities,
        version in STATELESS_VERSIONS,
    )


_CACHE_LIST_METHODS = frozenset(
    {"server/discover", "tools/list", "resources/list", "prompts/list"}
)
_RESULT_TYPE_METHODS = _CACHE_LIST_METHODS | frozenset(
    {"tools/call", "ping", "resources/read", "prompts/get"}
)


def missing_2026_07_28_fields(method: str, response: dict[str, Any]) -> tuple[str, ...]:
    """Return sorted missing or mistyped official MCP 2026-07-28 result fields for method."""
    if method not in _RESULT_TYPE_METHODS:
        return ()
    issues: list[str] = []
    rt = response.get("resultType")
    if not isinstance(rt, str) or not rt.strip():
        issues.append("resultType")
    if method in _CACHE_LIST_METHODS:
        cs = response.get("cacheScope")
        if cs not in ("private", "public"):
            issues.append("cacheScope")
        ttl = response.get("ttlMs")
        if type(ttl) is not int or ttl < 0:
            issues.append("ttlMs")
    return tuple(sorted(issues))


def negotiate_session(
    session: TransportSession,
    call: Callable[[str, dict[str, Any]], dict[str, Any]],
    *,
    on_fallback: Callable[[], None] | None = None,
    on_discover: Callable[[dict[str, Any], str], None] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any], bool]:
    """Negotiate MCP 2026-07-28 (server/discover + stateless _meta) or legacy initialize."""

    def _run_discover() -> tuple[str, dict[str, str], dict[str, Any], bool]:
        session.version = MCP_PROTOCOL_VERSION
        disc = call("server/discover", {"_meta": stateless_meta(MCP_PROTOCOL_VERSION)})
        version, server_info, capabilities, stateless = _parse_discover_result(disc)
        session.version = version
        if on_discover is not None:
            on_discover(disc, version)
        if on_fallback is not None:
            on_fallback()
        return version, server_info, capabilities, stateless

    init_params = {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "mcp-remedy", "version": __version__},
    }
    used_legacy_fallback = False
    try:
        init = call("initialize", init_params)
    except RpcError as exc:
        if exc.code == -32601:
            return _run_discover()
        if exc.code == -32022:
            try:
                init = call(
                    "initialize",
                    {**init_params, "protocolVersion": LEGACY_PROTOCOL_VERSION},
                )
                used_legacy_fallback = True
            except RpcError as legacy_exc:
                if legacy_exc.code == -32601:
                    return _run_discover()
                raise
        else:
            raise

    version, server_info, capabilities, stateless = _parse_init_result(init)
    session.version = version
    if not stateless:
        session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    if used_legacy_fallback and on_fallback is not None:
        on_fallback()
    return version, server_info, capabilities, stateless


def validate_tool_result(response: dict[str, Any]) -> dict[str, Any]:
    if response.get("resultType") == "input_required":
        out: dict[str, Any] = {
            "resultType": "input_required",
            "isError": False,
            "content": response.get("content")
            if isinstance(response.get("content"), list)
            else [],
        }
        for key in ("elicitation", "message", "inputSchema", "structuredContent"):
            if key in response:
                out[key] = response[key]
        return out
    if (
        not isinstance(response.get("isError", False), bool)
        or not isinstance(response.get("content"), list)
        or any(
            not isinstance(block, dict) or not isinstance(block.get("type"), str)
            for block in response["content"]
        )
        or not isinstance(response.get("structuredContent", {}), dict)
    ):
        raise ValueError("tools/call: invalid tool result")
    return {
        k: response[k]
        for k in ("content", "structuredContent", "isError", "resultType")
        if k in response
    }


def validate_resource_read_result(response: dict[str, Any]) -> dict[str, Any]:
    contents = response.get("contents")
    if not isinstance(contents, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("uri"), str)
        for item in contents
    ):
        raise ValueError("resources/read: invalid resource contents")
    return {"contents": contents}


def validate_prompt_get_result(response: dict[str, Any]) -> dict[str, Any]:
    messages = response.get("messages")
    if not isinstance(messages, list) or any(
        not isinstance(msg, dict)
        or not isinstance(msg.get("role"), str)
        or not isinstance(msg.get("content"), (dict, list))
        for msg in messages
    ):
        raise ValueError("prompts/get: invalid prompt messages")
    out: dict[str, Any] = {"messages": messages}
    if isinstance(response.get("description"), str):
        out["description"] = response["description"]
    return out


def collect_inventory(
    call: Callable[[str, dict[str, Any]], dict[str, Any]],
    capabilities: dict[str, Any],
    kind: str,
    *,
    version: str | None = None,
    on_page: Callable[[int], None] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Fetch all paginated entries for tools/list, resources/list or prompts/list."""
    if not isinstance(capabilities[kind], dict):
        raise TypeError(f"initialize: invalid {kind} capability")
    method = kind + "/list"
    seen: set[str] = set()
    params: dict[str, Any] = {}
    collected: list[dict[str, Any]] = []
    keys = ("name", "uri") if kind == "resources" else ("name",)
    for pages in range(1, MAX_PAGES + 1):
        response = call(method, with_protocol_meta(params, version))
        items = response.get(kind)
        if not isinstance(items, list) or any(
            not isinstance(item, dict)
            or not all(isinstance(item.get(k), str) and item[k].strip() for k in keys)
            for item in items
        ):
            raise ValueError(f"{method}: malformed {kind} array")
        collected.extend(items)
        if on_page is not None:
            on_page(pages)
        if len(collected) > MAX_TOOLS:
            raise InventoryPaginationError(
                f"{method}: too many {kind}", pages_fetched=pages
            )
        if "nextCursor" not in response:
            return collected, pages
        cursor = response["nextCursor"]
        if (
            not isinstance(cursor, str)
            or not cursor
            or len(cursor) > 4096
            or cursor in seen
        ):
            raise InventoryPaginationError(
                f"{method}: invalid or repeated nextCursor", pages_fetched=pages
            )
        seen.add(cursor)
        params = {"cursor": cursor}
    raise InventoryPaginationError(f"{method}: too many pages", pages_fetched=MAX_PAGES)


@dataclass
class ToolCall:
    name: str
    arguments: dict
    dry_run: bool = False
    response: dict | None = None
    suggestions: list[str] | None = None


def handshake(
    session: TransportSession,
    result: HandshakeResult,
    *,
    deep: bool = False,
    counter: Counter = ESTIMATOR,
    tool: ToolCall | None = None,
) -> None:
    seq = 0
    result.deep_requested = bool(deep)
    last_method = "initialize"

    def _mark_step(step: str) -> None:
        if step not in result.completed_steps:
            result.completed_steps.append(step)

    def _mark_fallback() -> None:
        result.protocol_fallback = True

    def _record_2026_compat(method: str, resp: dict[str, Any], ver: str | None) -> None:
        if ver not in STATELESS_VERSIONS:
            return
        missing = missing_2026_07_28_fields(method, resp)
        if not missing:
            return
        existing = result.protocol_compat_warnings.setdefault(method, [])
        for field_name in missing:
            if field_name not in existing:
                existing.append(field_name)
        existing.sort()

    def _on_discover(disc: dict[str, Any], ver: str) -> None:
        _record_2026_compat("server/discover", disc, ver)

    has_send_hook = hasattr(session, "_on_send")

    def call(method: str, params: dict) -> dict:
        nonlocal seq, last_method
        seq += 1
        last_method = method
        prev_on_send = getattr(session, "_on_send", None) if has_send_hook else None
        if has_send_hook:
            def _record_send(sent_method: str) -> None:
                if sent_method == "tools/list":
                    result.tools_list_requested = True
                if prev_on_send is not None:
                    prev_on_send(sent_method)

            session._on_send = _record_send  # type: ignore[attr-defined]
        elif method == "tools/list":
            result.tools_list_requested = True
        start = time.monotonic()
        try:
            resp = request(session, seq, method, params)
            if method == "tools/list":
                result.tools_list_requested = True
            if method != "server/discover" and result.protocol_version in STATELESS_VERSIONS:
                _record_2026_compat(method, resp, result.protocol_version)
            return resp
        except (RpcError, AuthHttpError):
            if method == "tools/list":
                result.tools_list_requested = True
            raise
        finally:
            if has_send_hook:
                session._on_send = prev_on_send  # type: ignore[attr-defined]
            result.timings_ms.setdefault(method, []).append(
                round((time.monotonic() - start) * 1000, 3)
            )

    try:
        version, server_info, capabilities, _ = negotiate_session(
            session, call, on_fallback=_mark_fallback, on_discover=_on_discover
        )
    except AuthHttpError as exc:
        _mark_step("launch_or_connect")
        result.observed_at = _utc_now_iso()
        result.failed_method = last_method
        result.failure_kind = "auth"
        result.auth_failure_code = exc.auth_code
        result.inventory_complete = False
        result.inventory_state = "auth_denied"
        raise
    except ResponseTimeoutError as exc:
        _mark_step("launch_or_connect")
        result.observed_at = _utc_now_iso()
        result.failed_method = exc.method
        result.failure_kind = "negotiation"
        result.inventory_complete = False
        result.inventory_state = "timeout"
        raise
    except OSError:
        result.observed_at = _utc_now_iso()
        result.failed_method = "launch_or_connect"
        result.failure_kind = "launch_or_connect"
        result.inventory_complete = False
        result.inventory_state = "failed"
        raise
    except (RpcError, ValueError, TypeError) as exc:
        _mark_step("launch_or_connect")
        result.observed_at = _utc_now_iso()
        result.failed_method = exc.method if isinstance(exc, RpcError) else last_method
        result.failure_kind = "negotiation"
        result.inventory_complete = False
        result.inventory_state = "failed"
        raise
    except Exception:
        result.observed_at = _utc_now_iso()
        result.failed_method = "launch_or_connect"
        result.failure_kind = "launch_or_connect"
        result.inventory_complete = False
        result.inventory_state = "failed"
        raise

    result.execution_state = "connected"
    _mark_step("launch_or_connect")
    _mark_step("negotiation")
    result.protocol_version = version
    result.server_name_reported = server_info["name"]
    result.server_version = server_info["version"]
    result.advertised_capabilities = tuple(sorted(capabilities.keys()))
    result.tools_capability_declared = "tools" in capabilities

    tools = []
    if "tools" in capabilities:
        pages_completed = 0

        def _on_tool_page(page_num: int) -> None:
            nonlocal pages_completed
            pages_completed = page_num

        try:
            raw_tools, pages = collect_inventory(
                call, capabilities, "tools", version=version, on_page=_on_tool_page
            )
            tools = parse_tool_schemas(raw_tools, counter)
            result.pages = pages
            result.tool_count = len(tools)
            raw_names = [t.name for t in tools]
            counts = NameCounter(raw_names)
            dups = tuple(sorted(n for n, c in counts.items() if c > 1))
            result.duplicate_tool_names = dups
            result.inventory_complete = True
            if not tools:
                result.inventory_state = "complete_empty"
            elif dups:
                result.inventory_state = "complete_with_duplicates"
            else:
                result.inventory_state = "complete"
            result.observed_at = _utc_now_iso()
            _mark_step("tools/list")
        except AuthHttpError as exc:
            result.observed_at = _utc_now_iso()
            result.pages = pages_completed
            result.inventory_complete = False
            result.inventory_state = "auth_denied"
            result.failed_method = "tools/list"
            result.failure_kind = "auth"
            result.auth_failure_code = exc.auth_code
            raise
        except (ResponseTimeoutError, TimeoutError):
            result.observed_at = _utc_now_iso()
            result.pages = pages_completed
            result.inventory_complete = False
            result.inventory_state = (
                "pagination_interrupted" if pages_completed >= 1 else "timeout"
            )
            result.failed_method = "tools/list"
            result.failure_kind = "inventory"
            raise
        except InventoryPaginationError as exc:
            result.observed_at = _utc_now_iso()
            result.pages = exc.pages_fetched
            result.inventory_complete = False
            result.inventory_state = "pagination_interrupted"
            result.failed_method = "tools/list"
            result.failure_kind = "inventory"
            raise
        except Exception:
            result.observed_at = _utc_now_iso()
            result.pages = pages_completed
            result.inventory_complete = False
            result.inventory_state = (
                "pagination_interrupted" if pages_completed >= 1 else "failed"
            )
            result.failed_method = "tools/list"
            result.failure_kind = "inventory"
            raise
    else:
        result.tools_list_requested = False
        result.pages = 0
        result.tool_count = 0
        result.duplicate_tool_names = ()
        result.inventory_complete = True
        result.inventory_state = "not_applicable"
        result.observed_at = _utc_now_iso()
    result.tools = tools
    result.tool_names = [t.name for t in tools]
    result.estimated_tokens = sum(t.estimated_tokens for t in tools)

    if tool is not None:
        matches = [t for t in tools if t.name == tool.name]
        if not matches:
            tool.suggestions = get_close_matches(tool.name, result.tool_names, n=3, cutoff=0.5)
            hint = (
                " Did you mean " + ", ".join(tool.suggestions) + "?" if tool.suggestions else ""
            )
            result.failed_method = "tools/call"
            result.failure_kind = "tool_call"
            raise ValueError(f"Unknown tool: {tool.name}.{hint}")
        if len(matches) != 1:
            result.failed_method = "tools/call"
            result.failure_kind = "tool_call"
            raise ValueError("tools/list: ambiguous duplicate tool name")
        if tool.dry_run:
            tool.response = {"inputSchema": matches[0].input_schema}
            return
        try:
            response = call(
                "tools/call",
                with_protocol_meta({"name": tool.name, "arguments": tool.arguments}, version),
            )
            tool.response = validate_tool_result(response)
        except AuthHttpError as exc:
            result.failed_method = "tools/call"
            result.failure_kind = "auth"
            result.auth_failure_code = exc.auth_code
            raise
        except Exception:
            result.failed_method = "tools/call"
            result.failure_kind = "tool_call"
            raise

    if deep:
        try:
            call("ping", with_protocol_meta({}, version))
            result.ping_ms = result.timings_ms["ping"][0]
            _mark_step("ping")
        except AuthHttpError as exc:
            result.failed_method = "ping"
            result.failure_kind = "auth"
            result.auth_failure_code = exc.auth_code
            raise
        except Exception:
            result.failed_method = "ping"
            result.failure_kind = "ping"
            raise

        if "resources" in capabilities:
            try:
                res_items, _ = collect_inventory(
                    call, capabilities, "resources", version=version
                )
                result.resource_count = len(res_items)
                _mark_step("resources/list")
            except AuthHttpError as exc:
                result.failed_method = "resources/list"
                result.failure_kind = "auth"
                result.auth_failure_code = exc.auth_code
                raise
            except Exception:
                result.failed_method = "resources/list"
                result.failure_kind = "inventory"
                raise

        if "prompts" in capabilities:
            try:
                prompt_items, _ = collect_inventory(
                    call, capabilities, "prompts", version=version
                )
                result.prompt_count = len(prompt_items)
                _mark_step("prompts/list")
            except AuthHttpError as exc:
                result.failed_method = "prompts/list"
                result.failure_kind = "auth"
                result.auth_failure_code = exc.auth_code
                raise
            except Exception:
                result.failed_method = "prompts/list"
                result.failure_kind = "inventory"
                raise
