"""Auto-discovery of MCP configuration files across AI coding clients."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .models import ClientConfig, ConfigFormat
from .parsers import load_client_config
from .storage import validate_file_path


@dataclass(frozen=True)
class ClientDescriptor:
    client_id: str
    client_name: str
    config_format: ConfigFormat


@dataclass(frozen=True)
class ExtraClient(ClientDescriptor):
    path: Path

    def config(self, *, workspace: bool = False) -> ClientConfig:
        validate_file_path(self.path)
        cfg = ClientConfig(
            self.client_id,
            self.client_name,
            self.path,
            self.config_format,
            scope="workspace" if workspace else "custom",
            exists=self.path.is_file(),
        )
        return load_client_config(cfg) if cfg.exists else cfg


CLIENT_REGISTRY: dict[str, ClientDescriptor] = {
    "opencode": ClientDescriptor("opencode", "OpenCode", "json_opencode"),
    "copilot": ClientDescriptor("copilot", "GitHub Copilot CLI", "json_copilot"),
    "claude-desktop": ClientDescriptor("claude-desktop", "Claude Desktop", "json_mcp_servers"),
    "claude-code": ClientDescriptor("claude-code", "Claude Code", "json_mcp_servers"),
    "cursor": ClientDescriptor("cursor", "Cursor", "json_mcp_servers"),
    "vscode": ClientDescriptor("vscode", "VS Code", "json_vscode_servers"),
    "windsurf": ClientDescriptor("windsurf", "Windsurf", "json_mcp_servers"),
    "codex": ClientDescriptor("codex", "Codex CLI", "toml_codex"),
    "gemini-cli": ClientDescriptor("gemini-cli", "Gemini CLI", "json_mcp_servers"),
    "antigravity": ClientDescriptor("antigravity", "Antigravity", "json_mcp_servers"),
    "trae": ClientDescriptor("trae", "Trae", "json_mcp_servers"),
    "amazon-q": ClientDescriptor("amazon-q", "Amazon Q CLI", "json_mcp_servers"),
    "kiro": ClientDescriptor("kiro", "Kiro", "json_mcp_servers"),
    "cline": ClientDescriptor("cline", "Cline (VS Code)", "json_mcp_servers"),
    "roo-code": ClientDescriptor("roo-code", "Roo Code (VS Code)", "json_mcp_servers"),
    "zed": ClientDescriptor("zed", "Zed", "json_zed_context_servers"),
    "continue": ClientDescriptor("continue", "Continue", "json_continue_mcp"),
}


def _default_global_paths(
    platform: str | None = None,
    home: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, list[Path]]:
    plat = platform or sys.platform
    user_home = home or Path.home()
    env_map = env if env is not None else dict(os.environ)

    def location(key: str, default: Path) -> Path:
        # Empty or relative overrides must never redirect global writes into a repo.
        path = Path(env_map.get(key, ""))
        return path if path.is_absolute() else default

    appdata = location("APPDATA", user_home / "AppData" / "Roaming")
    xdg_config = location("XDG_CONFIG_HOME", user_home / ".config")

    if plat.startswith("win"):
        claude_desktop = appdata / "Claude" / "claude_desktop_config.json"
        vscode_user_dir = appdata / "Code" / "User"
        zed_config = appdata / "Zed" / "settings.json"
    elif plat == "darwin":
        app_support = user_home / "Library" / "Application Support"
        claude_desktop = app_support / "Claude" / "claude_desktop_config.json"
        vscode_user_dir = app_support / "Code" / "User"
        zed_config = xdg_config / "zed" / "settings.json"
    else:
        claude_desktop = xdg_config / "Claude" / "claude_desktop_config.json"
        vscode_user_dir = xdg_config / "Code" / "User"
        zed_config = xdg_config / "zed" / "settings.json"

    vscode_global = vscode_user_dir / "mcp.json"
    vscode_global_storage = vscode_user_dir / "globalStorage"
    cline_config = (
        vscode_global_storage
        / "saoudrizwan.claude-dev"
        / "settings"
        / "cline_mcp_settings.json"
    )
    roo_config = (
        vscode_global_storage / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json"
    )
    codex_home = location("CODEX_HOME", user_home / ".codex")

    return {
        "opencode": [
            xdg_config / "opencode" / name for name in ("opencode.jsonc", "opencode.json")
        ],
        "copilot": [location("COPILOT_HOME", user_home / ".copilot") / "mcp-config.json"],
        "claude-desktop": [claude_desktop],
        "claude-code": [user_home / ".claude.json"],
        "cursor": [user_home / ".cursor" / "mcp.json"],
        "vscode": [vscode_global],
        "windsurf": [user_home / ".codeium" / "windsurf" / "mcp_config.json"],
        "codex": [codex_home / "config.toml"],
        "gemini-cli": [user_home / ".gemini" / "settings.json"],
        "antigravity": [
            user_home / ".gemini" / folder / "mcp_config.json"
            for folder in ("antigravity", "config")
        ],
        "trae": [
            vscode_user_dir.parents[1] / "Trae" / "User" / "mcp.json",
            user_home / ".trae" / "mcp.json",
        ],
        "amazon-q": [user_home / ".aws" / "amazonq" / "mcp.json"],
        "kiro": [user_home / ".kiro" / "settings" / "mcp.json"],
        "cline": [cline_config],
        "roo-code": [roo_config],
        "zed": [zed_config],
        "continue": [user_home / ".continue" / "config.json"],
    }


def _workspace_paths(workspace: Path) -> dict[str, list[Path]]:
    return {
        "opencode": [
            base / name
            for base in (workspace, workspace / ".opencode")
            for name in ("opencode.jsonc", "opencode.json")
        ],
        "copilot": [workspace / ".github" / "mcp.json", workspace / ".mcp.json"],
        "claude-code": [workspace / ".mcp.json"],
        "cursor": [workspace / ".cursor" / "mcp.json"],
        "vscode": [workspace / ".vscode" / "mcp.json"],
        "trae": [workspace / ".trae" / "mcp.json"],
        "kiro": [workspace / ".kiro" / "settings" / "mcp.json"],
    }


def get_primary_config_path(
    client_id: str,
    *,
    platform: str | None = None,
    home: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[Path, ConfigFormat, str]:
    """Return the primary global config path, format, and display name for a client."""
    if client_id not in CLIENT_REGISTRY:
        supported = ", ".join(sorted(CLIENT_REGISTRY.keys()))
        raise ValueError(f"Unknown client '{client_id}'. Supported: {supported}")
    desc = CLIENT_REGISTRY[client_id]
    paths = _default_global_paths(platform=platform, home=home, env=env)[client_id]
    existing = [p for p in paths if p.is_file()]
    if len(existing) > 1:
        raise ValueError(f"Multiple configs for {client_id}. Specify a file path instead.")
    return (existing or paths)[0], desc.config_format, desc.client_name


def resolve_endpoint(value: str, *, extra: tuple[ExtraClient, ...] = ()) -> ClientConfig:
    """Resolve a global client ID or a user-supplied file, including new targets."""
    for client in extra:
        if value == client.client_id:
            return client.config()
    if value not in CLIENT_REGISTRY:
        return load_custom_config(Path(value))
    path, fmt, name = get_primary_config_path(value)
    cfg = ClientConfig(value, name, path, fmt, exists=path.is_file())
    return load_client_config(cfg) if cfg.exists else cfg


def infer_config_format(path: Path) -> ConfigFormat:
    """Guess MCP config format from filename and extension."""
    name = path.name.lower()
    parts_lower = [p.lower() for p in path.parts]
    if name == "mcp.json" and path.parent.name.lower() in (".trae", ".cursor", "amazonq"):
        return "json_mcp_servers"
    if name == "mcp.json" and parts_lower[-3:-1] == [".kiro", "settings"]:
        return "json_mcp_servers"
    if name in ("opencode.json", "opencode.jsonc"):
        return "json_opencode"
    if name == "mcp-config.json" or (
        name == "mcp.json" and path.parent.name.lower() == ".github"
    ):
        return "json_copilot"
    if path.suffix.lower() == ".toml":
        return "toml_codex"
    if path.parent.name.lower() in ("zed", ".zed") and name == "settings.json":
        return "json_zed_context_servers"
    if path.parent.name.lower() == ".continue" and name == "config.json":
        return "json_continue_mcp"
    if path.parent.name.lower() == ".vscode" or (
        name == "mcp.json" and parts_lower[-3:-1] == ["code", "user"]
    ):
        return "json_vscode_servers"
    return "json_mcp_servers"


def discover_configs(
    *,
    clients: list[str] | None = None,
    workspace: Path | None = None,
    include_missing: bool = False,
    extra: tuple[ExtraClient, ...] = (),
    workspace_only: bool = False,
    platform: str | None = None,
    home: Path | None = None,
    env: dict[str, str] | None = None,
) -> list[ClientConfig]:
    """Discover and load MCP configs for requested (or all) AI clients."""
    extensions = {client.client_id: client for client in extra}
    selected = clients if clients else [*CLIENT_REGISTRY, *extensions]
    for cid in selected:
        if cid not in CLIENT_REGISTRY and cid not in extensions:
            supported = ", ".join(sorted(CLIENT_REGISTRY.keys()))
            raise ValueError(f"Unknown client '{cid}'. Supported: {supported}")

    if workspace_only and workspace is None:
        raise ValueError("A directory is required for workspace-only discovery.")
    global_map = (
        {} if workspace_only else _default_global_paths(platform=platform, home=home, env=env)
    )
    root = workspace.expanduser().resolve() if workspace else None
    if root and not root.is_dir():
        raise ValueError(f"Workspace directory not found: {root}")
    ws_map = _workspace_paths(root) if root else {}

    results: list[ClientConfig] = []
    seen_paths: set[str] = set()

    def _add(cid: str, path: Path, scope: Literal["global", "workspace"]) -> None:
        key = f"{cid}:{os.path.normcase(str(path))}"
        if key in seen_paths:
            return
        seen_paths.add(key)
        if scope == "workspace" and root and not path.resolve().is_relative_to(root):
            raise ValueError(f"Workspace config resolves outside the workspace: {path}")
        exists = path.is_file()
        if not exists and not include_missing:
            return
        desc = CLIENT_REGISTRY[cid]
        cfg = ClientConfig(
            client_id=cid,
            client_name=desc.client_name,
            path=path,
            config_format=desc.config_format,
            scope=scope,
            exists=exists,
        )
        if exists:
            load_client_config(cfg)
        results.append(cfg)

    for cid in selected:
        if cid in extensions:
            client = extensions[cid]
            if workspace_only and root and not client.path.resolve().is_relative_to(root):
                continue
            if any(client.path.resolve() == cfg.path.resolve() for cfg in results):
                raise ValueError(
                    "A custom client duplicates a discovered path. Select one client explicitly."
                )
            cfg = client.config(workspace=workspace_only)
            if cfg.exists or include_missing:
                results.append(cfg)
            continue
        for p in global_map.get(cid, []):
            _add(cid, p, "global")
        for p in ws_map.get(cid, []):
            # One physical .mcp.json can be consumed by both tools. Probe/fix it once.
            if cid == "copilot" and p.name == ".mcp.json" and "claude-code" in selected:
                continue
            _add(cid, p, "workspace")

    return results


def load_custom_config(path: Path, client_id: str = "custom") -> ClientConfig:
    """Load an arbitrary MCP config file specified via --file."""
    resolved = path.expanduser()
    fmt = infer_config_format(resolved)
    cfg = ClientConfig(
        client_id=client_id,
        client_name="Custom Config",
        path=resolved,
        config_format=fmt,
        scope="custom",
        exists=resolved.is_file(),
    )
    if cfg.exists:
        load_client_config(cfg)
    else:
        cfg.parse_error = f"File not found: {resolved}"
    return cfg
