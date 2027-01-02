"""Declarative client profiles: what each client reads, expands and honors.

Client-specific knowledge lives here as data. Other modules ask a profile instead of
comparing client IDs, so a client update means editing one table entry.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal

from .models import ClientConfig, ConfigFormat

Evidence = Literal["documented", "community", "inferred", "generic"]
ToggleMode = Literal["entry_flag", "exclude_list", "unsupported"]
EnvStyle = Literal["dollar", "dollar_env", "brace_env", "codex_forward", "none"]
EnvReadSyntax = Literal[
    "dollar_braced",
    "dollar_braced_default",
    "dollar_bare",
    "dollar_env",
    "brace_env",
    "win_percent",
]

# Variables that VS Code style hosts substitute themselves. They are not environment lookups.
VSCODE_VARIABLES = frozenset(
    {
        "workspaceFolder",
        "workspaceRoot",
        "workspaceFolderBasename",
        "file",
        "fileDirname",
        "fileBasename",
        "relativeFile",
        "cwd",
        "userHome",
        "pathSeparator",
        "execPath",
    }
)
CURSOR_VARIABLES = frozenset(
    {"workspaceFolder", "workspaceFolderBasename", "userHome", "pathSeparator"}
)


class UnsupportedOperation(ValueError):
    """The selected client does not honor the requested change."""


@dataclass(frozen=True)
class Toggle:
    """How a client stores a per-server on/off switch, if it reads one from this file."""

    mode: ToggleMode
    # entry_flag: "disabled", "enabled" or None to keep the layout's native flag.
    flag: Literal["disabled", "enabled"] | None = None
    # exclude_list: candidate document paths, the first existing one wins.
    exclude_paths: tuple[tuple[str, ...], ...] = ()
    allow_paths: tuple[tuple[str, ...], ...] = ()
    hint: str = ""
    evidence: Evidence = "generic"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"mode": self.mode, "evidence": self.evidence}
        if self.mode == "entry_flag":
            data["flag"] = self.flag or "native"
        if self.mode == "exclude_list" and self.exclude_paths:
            data["path"] = ".".join(self.exclude_paths[0])
        if self.hint:
            data["hint"] = self.hint
        return data


@dataclass(frozen=True)
class ToolFilterProfile:
    """Declarative per-server tool filter fields read by a host client."""

    supported: bool = False
    allow_field: str | None = None
    deny_field: str | None = None
    deny_precedence: bool = True
    allow_param_prefix: bool = False
    section_prefix: str = ""
    evidence: Evidence = "generic"
    empty_allow_blocks_all: bool = True
    notes: str = ""

    def field_path(self, server_name: str, field_name: str) -> str:
        if self.section_prefix:
            return f"{self.section_prefix}.{server_name}.{field_name}"
        return f"{server_name}.{field_name}"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"supported": self.supported, "evidence": self.evidence}
        if self.supported:
            data["allow_field"] = self.allow_field
            data["deny_field"] = self.deny_field
            data["deny_precedence"] = self.deny_precedence
            data["allow_param_prefix"] = self.allow_param_prefix
            data["empty_allow_blocks_all"] = self.empty_allow_blocks_all
        if self.notes:
            data["notes"] = self.notes
        return data


@dataclass(frozen=True)
class ClientProfile:
    client_id: str
    client_name: str
    config_format: ConfigFormat
    toggle: Toggle
    env_style: EnvStyle = "dollar"
    env_read_syntaxes: tuple[EnvReadSyntax, ...] = ("dollar_braced",)
    supports_vscode_inputs: bool = False
    missing_env_becomes_empty: bool = False
    default_on_empty: bool = True
    workspace_trust_required: bool = False
    workspace_approval_hint: str | None = None
    placeholders: frozenset[str] = VSCODE_VARIABLES
    injected_env: tuple[str, ...] = ()
    docs: str | None = None
    identified: bool = True
    tool_filters: ToolFilterProfile = field(default_factory=ToolFilterProfile)

    def env_reference(self, key: str) -> str | None:
        """Text that makes this client read KEY from its environment, if supported."""
        return {
            "dollar": "${" + key + "}",
            "dollar_env": "${env:" + key + "}",
            "brace_env": "{env:" + key + "}",
        }.get(self.env_style)

    def is_placeholder(self, name: str) -> bool:
        return name in self.placeholders

    def is_injected(self, name: str) -> bool:
        return any(fnmatchcase(name, pattern) for pattern in self.injected_env)

    def require_toggle(self) -> Toggle:
        if self.toggle.mode == "unsupported":
            raise UnsupportedOperation(
                f"{self.client_name} does not read a per-server switch from this file. "
                + (self.toggle.hint + " " if self.toggle.hint else "")
                + "Use 'remove' instead; it keeps a backup you can restore."
            )
        return self.toggle

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "client_name": self.client_name,
            "config_format": self.config_format,
            "toggle": self.toggle.to_dict(),
            "env_style": self.env_style,
            "env_reference": self.env_reference("NAME"),
            "placeholders": sorted(self.placeholders),
            "injected_env": list(self.injected_env),
            "tool_filters": self.tool_filters.to_dict(),
            "docs": self.docs,
        }


def _flag(flag: Literal["disabled", "enabled"] | None, evidence: Evidence) -> Toggle:
    return Toggle("entry_flag", flag=flag, evidence=evidence)


def _none(hint: str, evidence: Evidence) -> Toggle:
    return Toggle("unsupported", hint=hint, evidence=evidence)


_P = ClientProfile
PROFILES: dict[str, ClientProfile] = {
    p.client_id: p
    for p in (
        _P(
            "opencode",
            "OpenCode",
            "json_opencode",
            _flag(None, "documented"),
            env_style="brace_env",
            env_read_syntaxes=("brace_env",),
            missing_env_becomes_empty=True,
            placeholders=frozenset(),
            docs="https://opencode.ai/docs/mcp-servers/",
        ),
        _P(
            "copilot",
            "GitHub Copilot CLI",
            "json_copilot",
            _none(
                "Copilot CLI keeps switches in ~/.copilot/settings.json (disabledMcpServers); "
                "use /mcp in a session.",
                "community",
            ),
            env_read_syntaxes=("dollar_braced", "dollar_env"),
            placeholders=frozenset(),
        ),
        _P(
            "claude-desktop",
            "Claude Desktop",
            "json_mcp_servers",
            _none("Claude Desktop has no per-server switch in its config.", "community"),
            env_style="none",
            env_read_syntaxes=(),
            placeholders=frozenset(),
        ),
        _P(
            "claude-code",
            "Claude Code",
            "json_mcp_servers",
            _none(
                "Claude Code keeps switches per project (disabledMcpServers); use /mcp.",
                "community",
            ),
            env_read_syntaxes=("dollar_braced_default",),
            # Per https://code.claude.com/docs/en/mcp#variables-set-to-an-empty-string,
            # explicit empty strings are preserved instead of falling back to defaults.
            default_on_empty=False,
            workspace_approval_hint=(
                "Project-scoped .mcp.json servers in Claude Code remain pending until approved "
                "in the host (run 'claude' in this workspace to approve); a passing Remedy probe "
                "does not confirm host approval."
            ),
            placeholders=frozenset(),
            docs="https://code.claude.com/docs/en/mcp",
        ),
        _P(
            "cursor",
            "Cursor",
            "json_mcp_servers",
            _none(
                "Cursor stores per-project disable state in ~/.cursor/projects/.../mcp-disabled.json; "
                "use 'cursor mcp disable/enable' or Settings > Tools & MCP.",
                "documented",
            ),
            env_style="dollar_env",
            env_read_syntaxes=("dollar_env",),
            workspace_approval_hint=(
                "Project-scoped .cursor/mcp.json servers in Cursor require user approval "
                "(or 'cursor mcp enable <name>') and may also be disabled in "
                "~/.cursor/projects/.../mcp-disabled.json; a passing Remedy probe does not confirm host activation."
            ),
            placeholders=CURSOR_VARIABLES,
            docs="https://docs.cursor.com/context/mcp",
        ),
        _P(
            "vscode",
            "VS Code",
            "json_vscode_servers",
            _none(
                "VS Code keeps switches in its UI state; use 'MCP: List Servers'.",
                "community",
            ),
            env_style="dollar_env",
            env_read_syntaxes=("dollar_env",),
            supports_vscode_inputs=True,
            docs="https://code.visualstudio.com/docs/copilot/customization/mcp-servers",
        ),
        _P(
            "windsurf",
            "Windsurf",
            "json_mcp_servers",
            _flag("disabled", "community"),
            placeholders=frozenset(),
        ),
        _P(
            "codex",
            "Codex CLI",
            "toml_codex",
            _flag("enabled", "documented"),
            env_style="codex_forward",
            env_read_syntaxes=(),
            workspace_trust_required=True,
            placeholders=frozenset(),
            # Variables the Codex host injects into the processes it launches.
            injected_env=("BROWSER_USE_ACCESS_*", "CODEX_WINDOWS_REGISTERED_CORE"),
            docs="https://developers.openai.com/codex/mcp/",
            tool_filters=ToolFilterProfile(
                supported=True,
                allow_field="enabled_tools",
                deny_field="disabled_tools",
                deny_precedence=True,
                section_prefix="mcp_servers",
                evidence="documented",
                empty_allow_blocks_all=True,
                notes=(
                    "Applies enabled_tools allowlist (empty array excludes all tools) "
                    "and then removes disabled_tools (explicit exclude takes precedence)."
                ),
            ),
        ),
        _P(
            "gemini-cli",
            "Gemini CLI",
            "json_mcp_servers",
            Toggle(
                "exclude_list",
                exclude_paths=(("mcp", "excluded"), ("excludeMCPServers",)),
                allow_paths=(("mcp", "allowed"), ("allowMCPServers",)),
                evidence="documented",
            ),
            env_read_syntaxes=("dollar_braced", "dollar_bare", "win_percent"),
            workspace_trust_required=True,
            placeholders=frozenset(),
            docs="https://geminicli.com/docs/tools/mcp-server/",
            tool_filters=ToolFilterProfile(
                supported=True,
                allow_field="includeTools",
                deny_field="excludeTools",
                deny_precedence=True,
                allow_param_prefix=True,
                section_prefix="mcpServers",
                evidence="documented",
                empty_allow_blocks_all=True,
                notes=(
                    "Applies includeTools allowlist (matching exact tool names or "
                    "toolName(...) parameter forms during discovery; empty array excludes all tools) "
                    "with excludeTools taking precedence over includeTools."
                ),
            ),
        ),
        _P(
            "antigravity",
            "Antigravity",
            "json_mcp_servers",
            _flag("disabled", "inferred"),
            placeholders=frozenset(),
        ),
        _P(
            "trae",
            "Trae",
            "json_mcp_servers",
            _none("Trae does not document a per-server switch in mcp.json.", "inferred"),
        ),
        _P(
            "amazon-q",
            "Amazon Q CLI",
            "json_mcp_servers",
            _flag("disabled", "documented"),
            placeholders=frozenset(),
        ),
        _P(
            "kiro",
            "Kiro",
            "json_mcp_servers",
            _flag("disabled", "documented"),
            placeholders=frozenset(),
            docs="https://kiro.dev/docs/mcp/configuration/",
        ),
        _P(
            "cline",
            "Cline (VS Code)",
            "json_mcp_servers",
            _flag("disabled", "documented"),
            placeholders=frozenset(),
        ),
        _P(
            "roo-code",
            "Roo Code (VS Code)",
            "json_mcp_servers",
            _flag("disabled", "documented"),
            placeholders=frozenset(),
        ),
        _P(
            "zed",
            "Zed",
            "json_zed_context_servers",
            _none("Zed controls context servers through agent profiles.", "community"),
            placeholders=frozenset(),
            docs="https://zed.dev/docs/ai/mcp",
        ),
        _P(
            "continue",
            "Continue",
            "json_continue_mcp",
            _none("Continue does not document a per-server switch in config.json.", "inferred"),
            placeholders=frozenset(),
            docs="https://docs.continue.dev/customize/deep-dives/mcp",
        ),
    )
}

# Native flag per layout for standalone files that no known client claims.
_GENERIC_FLAG: dict[str, Literal["disabled", "enabled"] | None] = {
    "toml_codex": "enabled",
    "json_zed_context_servers": "enabled",
    "json_opencode": None,
}


def generic_profile(
    fmt: ConfigFormat,
    client_id: str = "custom",
    name: str = "Custom Config",
    *,
    path: Path | None = None,
) -> ClientProfile:
    """A permissive profile for standalone files not bound to a known global client."""
    env_style: EnvStyle = {
        "json_opencode": "brace_env",
        "json_vscode_servers": "dollar_env",
        "toml_codex": "codex_forward",
    }.get(fmt, "dollar")
    env_read_syntaxes: tuple[EnvReadSyntax, ...] = {
        "json_opencode": ("brace_env",),
        "json_vscode_servers": ("dollar_env",),
        "toml_codex": (),
    }.get(fmt, ("dollar_braced", "dollar_env", "brace_env"))
    supports_vscode_inputs = fmt == "json_vscode_servers"
    missing_env_becomes_empty = fmt == "json_opencode"
    placeholders = VSCODE_VARIABLES
    injected_env: tuple[str, ...] = ()
    if fmt == "toml_codex":
        injected_env = PROFILES["codex"].injected_env
        placeholders = frozenset()
    elif fmt == "json_opencode":
        placeholders = frozenset()
    elif path is not None and path.parent.name.lower() == ".cursor":
        env_style = "dollar_env"
        env_read_syntaxes = ("dollar_env",)
        placeholders = CURSOR_VARIABLES
    elif path is not None and path.parent.name.lower() == ".gemini":
        env_style = "dollar"
        env_read_syntaxes = PROFILES["gemini-cli"].env_read_syntaxes
        placeholders = frozenset()
    return ClientProfile(
        client_id,
        name,
        fmt,
        Toggle("entry_flag", flag=_GENERIC_FLAG.get(fmt, "disabled"), evidence="generic"),
        env_style=env_style,
        env_read_syntaxes=env_read_syntaxes,
        supports_vscode_inputs=supports_vscode_inputs,
        missing_env_becomes_empty=missing_env_becomes_empty,
        placeholders=placeholders,
        injected_env=injected_env,
        identified=False,
    )


def profile_for(cfg: ClientConfig) -> ClientProfile:
    if isinstance(cfg.profile, ClientProfile) and cfg.profile.config_format == cfg.config_format:
        return cfg.profile
    known = PROFILES.get(cfg.client_id)
    if known is not None and known.config_format == cfg.config_format:
        return known
    return generic_profile(cfg.config_format, cfg.client_id, cfg.client_name, path=cfg.path)


@dataclass(frozen=True)
class ProfileOverride:
    """Trusted team settings that extend one profile without code changes."""

    toggle: Literal["disabled", "enabled", "none"] | None = None
    env_style: EnvStyle | None = None
    injected_env: tuple[str, ...] = ()
    placeholders: tuple[str, ...] = ()
    extra: dict = field(default_factory=dict, compare=False)

    def apply(self, profile: ClientProfile) -> ClientProfile:
        toggle = profile.toggle
        if self.toggle == "none":
            toggle = Toggle("unsupported", hint="Disabled by team settings.", evidence="generic")
        elif self.toggle:
            toggle = Toggle("entry_flag", flag=self.toggle, evidence="generic")
        return replace(
            profile,
            toggle=toggle,
            env_style=self.env_style or profile.env_style,
            injected_env=(*profile.injected_env, *self.injected_env),
            placeholders=profile.placeholders | frozenset(self.placeholders),
        )


def resolve_profile(
    client_id: str,
    *,
    overrides: dict[str, ProfileOverride] | None = None,
    extra: tuple[ClientProfile, ...] = (),
) -> ClientProfile:
    catalog: dict[str, ClientProfile] = {**PROFILES, **{p.client_id: p for p in extra}}
    if client_id not in catalog:
        supported = ", ".join(sorted(catalog))
        raise ValueError(f"Unknown client '{client_id}'. Supported: {supported}")
    profile = catalog[client_id]
    if overrides and client_id in overrides:
        profile = overrides[client_id].apply(profile)
    return profile


def list_profiles(
    client_id: str | None = None,
    *,
    overrides: dict[str, ProfileOverride] | None = None,
    extra: tuple[ClientProfile, ...] = (),
) -> dict[str, Any]:
    if client_id is not None:
        return {"client": resolve_profile(client_id, overrides=overrides, extra=extra).to_dict()}
    ids = sorted({*PROFILES, *(p.client_id for p in extra)})
    return {
        "clients": [
            resolve_profile(cid, overrides=overrides, extra=extra).to_dict() for cid in ids
        ]
    }
