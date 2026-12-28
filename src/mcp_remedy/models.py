"""Core data models for mcp-remedy."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

Severity = Literal["error", "warning", "info"]
Transport = Literal["stdio", "http", "sse", "unknown"]
ConfigFormat = Literal[
    "json_mcp_servers",
    "json_vscode_servers",
    "toml_codex",
    "json_zed_context_servers",
    "json_continue_mcp",
    "json_opencode",
    "json_copilot",
]


def valid_server_name(name: str) -> bool:
    return bool(name and name == name.strip() and name.isprintable())


@dataclass
class ToolSchema:
    """Metadata and estimated token footprint of a single MCP tool."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    estimated_tokens: int = 0
    findings: tuple[str, ...] = ()
    description_tokens: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "estimated_tokens": self.estimated_tokens,
            "tokens": self.estimated_tokens,
            "description_tokens": self.description_tokens,
        }


@dataclass
class BackupEntry:
    """Represents a timestamped backup file created by mcp-remedy."""

    backup_path: Path
    original_path: Path
    client_id: str
    modified_at: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "backup_path": str(self.backup_path),
            "original_path": str(self.original_path),
            "client_id": self.client_id,
            "modified_at": self.modified_at,
            "size_bytes": self.size_bytes,
        }


@dataclass
class ServerSpec:
    """Normalized representation of a single MCP server entry."""

    name: str
    transport: Transport = "unknown"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    disabled: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    def invalid_fields(self) -> list[str]:
        """Detect lossy normalization before a probe or sync can use it."""
        raw = self.raw
        if "_invalid" in raw:
            return ["entry"]
        bad = []
        command = raw.get("command")
        nested = command if isinstance(command, dict) else {}
        if isinstance(command, dict):
            command = command.get("path") or command.get("command")
        if "command" in raw and (not isinstance(command, str) or not command.strip()):
            bad.append("command")
        for field_name in ("url", "httpUrl", "serverUrl", "cwd"):
            if field_name in raw and not isinstance(raw[field_name], str):
                bad.append(field_name)
        args = raw.get("args", nested.get("args", []))
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            bad.append("args")
        for field_name in ("env", "headers", "http_headers", "env_http_headers"):
            values = raw.get(field_name, nested.get(field_name, {}))
            if not isinstance(values, dict) or not all(
                isinstance(v, str) for v in values.values()
            ):
                bad.append(field_name)
        for field_name in ("enabled", "disabled"):
            if field_name in raw and not isinstance(raw[field_name], bool):
                bad.append(field_name)
        for key, values in (
            ("command", [self.command or ""]),
            ("args", self.args),
            ("cwd", [self.cwd or ""]),
            ("env", [*self.env, *self.env.values()]),
        ):
            if key not in bad and any("\x00" in value for value in values):
                bad.append(key)
        if self.url and self.command:
            bad.append("command + url")
        return bad

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env_keys": sorted(self.env.keys()),
            "url": self.url,
            "header_keys": sorted(self.headers.keys()),
            "cwd": self.cwd,
            "disabled": self.disabled,
        }


@dataclass
class ClientConfig:
    """Discovered MCP configuration file for a specific AI client."""

    client_id: str
    client_name: str
    path: Path
    config_format: ConfigFormat
    scope: Literal["global", "workspace", "custom"] = "global"
    exists: bool = False
    servers: dict[str, ServerSpec] = field(default_factory=dict)
    parse_error: str | None = None
    revision: str | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "client_name": self.client_name,
            "path": str(self.path),
            "config_format": self.config_format,
            "scope": self.scope,
            "exists": self.exists,
            "server_count": len(self.servers),
            "servers": [s.to_dict() for s in self.servers.values()],
            "parse_error": self.parse_error,
        }


@dataclass
class DiagnosticIssue:
    """A single diagnostic finding on a client config or server."""

    code: str
    severity: Severity
    message: str
    client_id: str
    path: str
    server_name: str | None = None
    suggestion: str | None = None
    fixable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HandshakeResult:
    """Result of a live MCP protocol handshake probe."""

    server_name: str
    client_id: str
    transport: Transport
    ok: bool
    latency_ms: float
    protocol_version: str | None = None
    server_name_reported: str | None = None
    server_version: str | None = None
    tool_count: int | None = None
    tool_names: list[str] = field(default_factory=list)
    tools: list[ToolSchema] = field(default_factory=list)
    estimated_tokens: int = 0
    error: str | None = None
    stderr: str | None = None
    config_path: str | None = None
    pages: int = 0
    resource_count: int | None = None
    prompt_count: int | None = None
    ping_ms: float | None = None
    timings_ms: dict[str, list[float]] = field(default_factory=dict)
    scope: str = "custom"

    def to_dict(self) -> dict[str, Any]:
        # Do not deep-copy large, private input schemas just to discard them.
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "tools"}
        data["tools"] = [t.to_dict() for t in self.tools]
        return data


@dataclass
class FixAction:
    """A concrete remediation change made (or proposed) to a config file."""

    code: str
    client_id: str
    path: str
    server_name: str
    description: str
    before: Any
    after: Any

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SyncAction:
    """A single server sync decision between source and target clients."""

    server_name: str
    action: Literal["add", "update", "skip"]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
