"""Persistent stateful MCP session supporting tools, resources, prompts and live stderr."""

from __future__ import annotations

import contextlib
import hashlib
import json
import subprocess
import threading
import time
from collections import Counter as NameCounter
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from difflib import get_close_matches
from typing import Any

from ..counting import ESTIMATOR, Counter
from ..handshake import StdioTransport
from ..http_transport import HTTPTransport
from ..models import ServerSpec, ToolSchema
from ..protocol import (
    collect_inventory,
    negotiate_session,
    request,
    validate_prompt_get_result,
    validate_resource_read_result,
    validate_tool_result,
    with_protocol_meta,
)
from ..redaction import scrub
from ..resolver import ResolvedLaunch
from ..tokens import parse_tool_schemas


class SessionAuthChangedError(PermissionError):
    """Raised when a live session's backing OAuth credentials changed, expired, or were cleared."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _auth_context_fingerprint(
    context_fingerprint: str, extra_headers: Mapping[str, str] | None
) -> str:
    payload = {
        "context": context_fingerprint,
        "extra_headers": sorted(
            (str(k).lower(), str(v)) for k, v in (extra_headers or {}).items()
        ),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


class MCPSession:
    """Reusable MCP JSON-RPC session over stdio or HTTP/SSE."""

    def __init__(
        self,
        client_id: str,
        spec: ServerSpec,
        *,
        revision: str | None = None,
        extra_headers: dict[str, str] | None = None,
        resolved: ResolvedLaunch | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        oauth_url_key: str = "",
        auth_validator: Callable[[], bool] | None = None,
    ) -> None:
        self.client_id = client_id
        self.spec = spec
        self.revision = revision
        self.extra_headers = dict(extra_headers) if extra_headers else None
        self.resolved = resolved
        self.env_snapshot = dict(env) if env is not None else None
        self._clock = clock
        self.oauth_url_key = oauth_url_key
        self._auth_validator = auth_validator
        extra_secret_vals: set[str] = set(resolved.secret_values if resolved is not None else ())
        if extra_headers:
            for v in extra_headers.values():
                if v and len(v) >= 4:
                    extra_secret_vals.add(v)
                    if " " in v:
                        tail = v.rsplit(" ", 1)[-1]
                        if len(tail) >= 4:
                            extra_secret_vals.add(tail)
        self.secret_values: tuple[str, ...] = tuple(
            sorted(extra_secret_vals, key=len, reverse=True)
        )
        self.context_fingerprint: str = (
            resolved.context_fingerprint if resolved is not None else ""
        )
        self.auth_fingerprint: str = _auth_context_fingerprint(
            self.context_fingerprint, self.extra_headers
        )
        self.lock = threading.Lock()
        self.transport: StdioTransport | HTTPTransport | None = None
        self.seq = 0
        self.protocol_version: str | None = None
        self.stateless: bool = False
        self.server_name_reported: str | None = None
        self.server_version: str | None = None
        self.capabilities: dict[str, Any] = {}
        self.tools: list[ToolSchema] = []
        self.resources: list[dict[str, Any]] = []
        self.prompts: list[dict[str, Any]] = []
        self.tools_observed_at: str | None = None
        self.tools_inventory_complete: bool = False
        self.tools_stale: bool = False
        self.tools_last_error: str | None = None
        self.tools_history: list[dict[str, Any]] = []
        self.created_at = self._clock()
        self.last_used_at = self.created_at
        self.call_count = 0
        self.closed = False

    def is_alive(self) -> bool:
        if self.closed or self.transport is None:
            return False
        if isinstance(self.transport, StdioTransport):
            return self.transport.proc.poll() is None
        return True

    def _next_id(self) -> int:
        self.seq += 1
        return self.seq

    def _ensure_auth_valid_locked(self, *, phase: str = "before") -> None:
        if self._auth_validator is not None and not self._auth_validator():
            self.tools = []
            self.tools_history = []
            self.tools_observed_at = None
            self.tools_inventory_complete = False
            self.tools_stale = False
            self.tools_last_error = None
            self._close_locked()
            msg = (
                "OAuth credentials changed during operation; reconnect this session."
                if phase == "after"
                else "OAuth credentials changed or expired; reconnect this session."
            )
            raise SessionAuthChangedError(msg)

    def _call_locked(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        if not self.is_alive() or self.transport is None:
            raise RuntimeError("MCP session is closed.")
        self._ensure_auth_valid_locked(phase="before")
        self.transport.deadline = time.monotonic() + timeout
        self.last_used_at = self._clock()
        resp = request(
            self.transport,
            self._next_id(),
            method,
            with_protocol_meta(params, self.protocol_version),
        )
        self._ensure_auth_valid_locked(phase="after")
        return resp

    def connect(self, *, timeout: float = 8.0, counter: Counter = ESTIMATOR) -> None:
        with self.lock:
            if self.closed:
                raise RuntimeError("Cannot connect a closed session.")
            invalid = self.spec.invalid_fields()
            if invalid:
                raise ValueError("Invalid server fields: " + ", ".join(invalid))
            if self.resolved is not None and self.resolved.launch_blocked_reason:
                raise ValueError(self.resolved.launch_blocked_reason)
            self._ensure_auth_valid_locked(phase="before")
            deadline = time.monotonic() + timeout
            if self.spec.transport == "stdio":
                self.transport = StdioTransport(
                    self.spec, deadline, resolved=self.resolved, env=self.env_snapshot
                )
            elif self.spec.transport in ("http", "sse"):
                self.transport = HTTPTransport(
                    self.spec,
                    deadline,
                    extra_headers=self.extra_headers,
                    resolved=self.resolved,
                    env=self.env_snapshot,
                )
            else:
                raise ValueError("Unsupported or unknown transport.")

            try:
                def _rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
                    assert self.transport is not None
                    self._ensure_auth_valid_locked(phase="before")
                    resp = request(self.transport, self._next_id(), method, params)
                    self._ensure_auth_valid_locked(phase="after")
                    return resp

                version, info, capabilities, stateless = negotiate_session(self.transport, _rpc)
                self.protocol_version = version
                self.stateless = stateless
                self.server_name_reported = info["name"]
                self.server_version = info["version"]
                self.capabilities = capabilities
                self._refresh_inventories_locked(counter=counter)
                self._ensure_auth_valid_locked(phase="after")
                self.last_used_at = self._clock()
            except BaseException:
                self._close_locked()
                raise

    def _refresh_inventories_locked(self, *, counter: Counter = ESTIMATOR) -> None:
        assert self.transport is not None

        def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
            assert self.transport is not None
            self._ensure_auth_valid_locked(phase="before")
            resp = request(self.transport, self._next_id(), method, params)
            self._ensure_auth_valid_locked(phase="after")
            return resp

        if "tools" in self.capabilities:
            raw_tools, _ = collect_inventory(
                rpc, self.capabilities, "tools", version=self.protocol_version
            )
            self.tools = parse_tool_schemas(raw_tools, counter)
        else:
            self.tools = []
        observed = _utc_now_iso()
        self.tools_observed_at = observed
        self.tools_inventory_complete = True
        self.tools_stale = False
        self.tools_last_error = None
        self._record_tools_snapshot_locked(observed, [t.name for t in self.tools])
        if "resources" in self.capabilities:
            self.resources, _ = collect_inventory(
                rpc, self.capabilities, "resources", version=self.protocol_version
            )
        else:
            self.resources = []
        if "prompts" in self.capabilities:
            self.prompts, _ = collect_inventory(
                rpc, self.capabilities, "prompts", version=self.protocol_version
            )
        else:
            self.prompts = []

    def _record_tools_snapshot_locked(self, observed_at: str, names: list[str]) -> None:
        self.tools_history.append(
            {
                "observed_at": observed_at,
                "tool_names": list(names),
                "auth_fingerprint": self.auth_fingerprint,
            }
        )
        if len(self.tools_history) > 2:
            self.tools_history = self.tools_history[-2:]

    @staticmethod
    def _compute_tools_diff(
        prev: Mapping[str, Any] | None, curr: Mapping[str, Any]
    ) -> dict[str, Any]:
        if prev is None:
            return {
                "comparable": False,
                "added": [],
                "removed": [],
                "unchanged": [],
                "changed": False,
                "reason": "first_observation",
            }
        if prev.get("auth_fingerprint") != curr.get("auth_fingerprint"):
            return {
                "comparable": False,
                "added": [],
                "removed": [],
                "unchanged": [],
                "changed": False,
                "reason": "auth_context_changed",
            }
        prev_names: list[str] = list(prev.get("tool_names", []))
        curr_names: list[str] = list(curr.get("tool_names", []))
        prev_set = set(prev_names)
        curr_set = set(curr_names)
        added = sorted(curr_set - prev_set)
        removed = sorted(prev_set - curr_set)
        unchanged = sorted(curr_set & prev_set)
        changed = bool(added or removed or NameCounter(prev_names) != NameCounter(curr_names))
        return {
            "comparable": True,
            "added": added,
            "removed": removed,
            "unchanged": unchanged,
            "changed": changed,
            "reason": None,
        }

    def refresh_tools(
        self, *, timeout: float = 8.0, counter: Counter = ESTIMATOR
    ) -> dict[str, Any]:
        """Manually refresh ONLY the tools list on this live session without restarting."""
        with self.lock:
            if not self.is_alive() or self.transport is None:
                raise RuntimeError("MCP session is closed.")
            self._ensure_auth_valid_locked(phase="before")
            self.transport.deadline = time.monotonic() + timeout
            prev_snapshot = self.tools_history[-1] if self.tools_history else None

            def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
                assert self.transport is not None
                return request(self.transport, self._next_id(), method, params)

            try:
                if "tools" in self.capabilities:
                    raw_tools, _ = collect_inventory(
                        rpc, self.capabilities, "tools", version=self.protocol_version
                    )
                    new_tools = parse_tool_schemas(raw_tools, counter)
                else:
                    new_tools = []
            except Exception as exc:  # noqa: BLE001 - preserve previous list as stale unless auth changed
                self._ensure_auth_valid_locked(phase="after")
                err_msg = scrub(str(exc) or type(exc).__name__, self.secret_values)
                self.tools_stale = True
                self.tools_last_error = err_msg
                self.last_used_at = self._clock()
                return {
                    "ok": False,
                    "stale": True,
                    "error": err_msg,
                    "observed_at": self.tools_observed_at,
                    "previous_observed_at": (
                        self.tools_history[-2]["observed_at"]
                        if len(self.tools_history) >= 2
                        else None
                    ),
                    "inventory_complete": False,
                    "tools_capability_declared": "tools" in self.capabilities,
                    "tool_count": len(self.tools),
                    "auth_fingerprint": self.auth_fingerprint,
                    "diff": {
                        "comparable": False,
                        "added": [],
                        "removed": [],
                        "unchanged": [],
                        "changed": False,
                        "reason": "refresh_failed_stale_retained",
                    },
                }

            # Re-verify backing OAuth credentials BEFORE mutating tools/history or returning!
            self._ensure_auth_valid_locked(phase="after")
            self.tools = new_tools
            observed = _utc_now_iso()
            self.tools_observed_at = observed
            self.tools_inventory_complete = True
            self.tools_stale = False
            self.tools_last_error = None
            self.last_used_at = self._clock()
            self._record_tools_snapshot_locked(observed, [t.name for t in self.tools])
            curr_snapshot = self.tools_history[-1]
            diff = self._compute_tools_diff(prev_snapshot, curr_snapshot)
            return {
                "ok": True,
                "stale": False,
                "error": None,
                "observed_at": observed,
                "previous_observed_at": prev_snapshot["observed_at"] if prev_snapshot else None,
                "inventory_complete": True,
                "tools_capability_declared": "tools" in self.capabilities,
                "tool_count": len(self.tools),
                "auth_fingerprint": self.auth_fingerprint,
                "diff": diff,
            }

    def refresh_inventory(self, *, timeout: float = 8.0, counter: Counter = ESTIMATOR) -> None:
        with self.lock:
            if not self.is_alive() or self.transport is None:
                raise RuntimeError("MCP session is closed.")
            self.transport.deadline = time.monotonic() + timeout
            self._refresh_inventories_locked(counter=counter)
            self.last_used_at = self._clock()

    def ping(self, *, timeout: float = 5.0) -> float:
        with self.lock:
            start = time.monotonic()
            self._call_locked("ping", {}, timeout)
            return round((time.monotonic() - start) * 1000, 2)

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        dry_run: bool = False,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        with self.lock:
            start = time.monotonic()
            matches = [t for t in self.tools if t.name == name]
            if not matches:
                suggestions = get_close_matches(
                    name, [t.name for t in self.tools], n=3, cutoff=0.5
                )
                hint = " Did you mean " + ", ".join(suggestions) + "?" if suggestions else ""
                err = ValueError(f"Unknown tool: {name}.{hint}")
                err.suggestions = suggestions  # type: ignore[attr-defined]
                raise err
            if len(matches) != 1:
                raise ValueError("tools/list: ambiguous duplicate tool name")
            if dry_run:
                return {
                    "server": self.spec.name,
                    "tool": name,
                    "dry_run": True,
                    "latency_ms": round((time.monotonic() - start) * 1000, 2),
                    "isError": False,
                    "inputSchema": matches[0].input_schema,
                    "exit_code": 0,
                }
            response = self._call_locked(
                "tools/call", {"name": name, "arguments": arguments}, timeout
            )
            self.call_count += 1
            validated = validate_tool_result(response)
            is_err = bool(validated.get("isError", False))
            return {
                "server": self.spec.name,
                "tool": name,
                "dry_run": False,
                "latency_ms": round((time.monotonic() - start) * 1000, 2),
                "isError": is_err,
                **validated,
                "exit_code": int(is_err),
            }

    def read_resource(self, uri: str, *, timeout: float = 15.0) -> dict[str, Any]:
        with self.lock:
            start = time.monotonic()
            if "resources" not in self.capabilities:
                raise ValueError("Server does not advertise resources capability.")
            response = self._call_locked("resources/read", {"uri": uri}, timeout)
            self.call_count += 1
            validated = validate_resource_read_result(response)
            return {
                "server": self.spec.name,
                "uri": uri,
                "latency_ms": round((time.monotonic() - start) * 1000, 2),
                "isError": False,
                **validated,
                "exit_code": 0,
            }

    def get_prompt(
        self,
        name: str,
        arguments: dict[str, str] | None = None,
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        with self.lock:
            start = time.monotonic()
            if "prompts" not in self.capabilities:
                raise ValueError("Server does not advertise prompts capability.")
            known = [p["name"] for p in self.prompts]
            if known and name not in known:
                suggestions = get_close_matches(name, known, n=3, cutoff=0.5)
                hint = " Did you mean " + ", ".join(suggestions) + "?" if suggestions else ""
                err = ValueError(f"Unknown prompt: {name}.{hint}")
                err.suggestions = suggestions  # type: ignore[attr-defined]
                raise err
            params: dict[str, Any] = {"name": name}
            if arguments:
                params["arguments"] = {str(k): str(v) for k, v in arguments.items()}
            response = self._call_locked("prompts/get", params, timeout)
            self.call_count += 1
            validated = validate_prompt_get_result(response)
            return {
                "server": self.spec.name,
                "prompt": name,
                "latency_ms": round((time.monotonic() - start) * 1000, 2),
                "isError": False,
                **validated,
                "exit_code": 0,
            }

    def stderr_lines(self) -> list[str]:
        if isinstance(self.transport, StdioTransport):
            return [scrub(line, self.secret_values) for line in self.transport.errors]
        return []

    @property
    def non_json_stdout_count(self) -> int:
        if isinstance(self.transport, StdioTransport):
            return self.transport.non_json_stdout_count
        return 0

    def summary(self) -> dict[str, Any]:
        now = time.monotonic()
        raw = {
            "client_id": self.client_id,
            "server": self.spec.name,
            "transport": self.spec.transport,
            "alive": self.is_alive(),
            "protocol_version": self.protocol_version,
            "stateless": self.stateless,
            "server_info": {
                "name": self.server_name_reported,
                "version": self.server_version,
            },
            "call_count": self.call_count,
            "idle_seconds": round(max(0.0, now - self.last_used_at), 1),
            "tool_count": len(self.tools),
            "tools_observed_at": self.tools_observed_at,
            "tools_stale": self.tools_stale,
            "tools_last_error": self.tools_last_error,
            "auth_fingerprint": self.auth_fingerprint,
            "resource_count": len(self.resources),
            "prompt_count": len(self.prompts),
            "stderr_count": len(self.stderr_lines()),
        }
        return scrub(raw, self.secret_values)

    def _close_locked(self) -> None:
        self.closed = True
        if self.transport is not None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self.transport.close()

    def close(self) -> None:
        with self.lock:
            self._close_locked()
