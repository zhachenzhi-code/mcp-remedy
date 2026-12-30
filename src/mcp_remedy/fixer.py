"""Safe auto-remediation engine for common MCP configuration issues."""

from __future__ import annotations

import copy
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

from . import rules
from .clients import profile_for
from .diagnostics import (
    _is_cmd_wrapped,
    _looks_like_plaintext_secret,
    _resolve_command,
    can_wrap_batch,
    find_real_python,
    is_batch_runner,
    is_windowsapps_stub,
    valid_http_url,
)
from .field_fixes import clean_fields, env_reference, forward_codex, unquoted_executable
from .models import ClientConfig, FixAction, ServerSpec
from .mutations import FixServer, mutate_config
from .pins import Pins, apply_pin
from .redaction import MASK


def plan_fixes(
    cfg: ClientConfig,
    *,
    extract_secrets: bool = False,
    pins: Pins | None = None,
    platform: str | None = None,
    home: Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> tuple[dict[str, ServerSpec], list[FixAction]]:
    """Compute safe fixes for a ClientConfig without writing to disk."""
    plat = platform or sys.platform
    is_win = plat.startswith("win")
    updated_servers: dict[str, ServerSpec] = {}
    actions: list[FixAction] = []

    if cfg.parse_error:
        return updated_servers, actions

    for name, orig in cfg.servers.items():
        spec = copy.deepcopy(orig)
        edits = clean_fields(spec, opencode=cfg.config_format == "json_opencode")
        if spec.invalid_fields():
            updated_servers[name] = orig
            continue
        for key, previous, new in edits:
            description = (
                f"Remove empty optional field {key}"
                if new is None
                else f"Convert {key} to boolean"
            )
            actions.append(
                FixAction(
                    "MCP008", cfg.client_id, str(cfg.path), name, description, previous, new
                )
            )

        if extract_secrets and spec.transport == "stdio":
            profile = profile_for(cfg)
            for key, value in list(spec.env.items()):
                if not _looks_like_plaintext_secret(key, value):
                    continue
                ref = env_reference(cfg, key)
                if profile.env_style == "codex_forward":
                    forward_codex(spec, key)
                else:
                    spec.env[key] = ref
                actions.append(
                    FixAction(
                        "SEC001",
                        cfg.client_id,
                        str(cfg.path),
                        name,
                        f"Provide {key} in the client environment",
                        MASK,
                        ref,
                    )
                )

        if pins and spec.transport == "stdio" and (pin := apply_pin(spec, pins)):
            actions.append(
                FixAction(
                    "SEC003",
                    cfg.client_id,
                    str(cfg.path),
                    name,
                    "Pin a package using the local version map",
                    *pin,
                )
            )

        if is_win and spec.command and (unquoted := unquoted_executable(spec.command)):
            actions.append(
                FixAction(
                    "MCP005",
                    cfg.client_id,
                    str(cfg.path),
                    name,
                    "Remove literal quotes around an existing Windows executable",
                    spec.command,
                    unquoted,
                )
            )
            spec.command = unquoted

        # 1. Trim whitespace around command
        if spec.command is not None and spec.command != spec.command.strip():
            before = spec.command
            spec.command = spec.command.strip()
            actions.append(
                FixAction(
                    code=rules.MCP011.code,
                    client_id=cfg.client_id,
                    path=str(cfg.path),
                    server_name=name,
                    description="Trim leading/trailing whitespace from command",
                    before=before,
                    after=spec.command,
                )
            )

        # 2. Trim whitespace around URL
        if (
            spec.url is not None
            and spec.url != spec.url.strip()
            and valid_http_url(spec.url.strip())
        ):
            before = spec.url
            spec.url = spec.url.strip()
            actions.append(
                FixAction(
                    code=rules.MCP012.code,
                    client_id=cfg.client_id,
                    path=str(cfg.path),
                    server_name=name,
                    description="Trim leading/trailing whitespace from url",
                    before=before,
                    after=spec.url,
                )
            )

        if spec.transport == "stdio" and spec.command:
            cmd_base = PureWindowsPath(spec.command).stem.lower()

            # 3. Wrap Windows batch runners with cmd /c
            if (
                is_win
                and is_batch_runner(spec.command)
                and can_wrap_batch(spec.command, spec.args)
                and not _is_cmd_wrapped(spec.command, spec.args)
            ):
                before_val = {"command": spec.command, "args": list(spec.args)}
                spec.args = ["/c", spec.command, *spec.args]
                spec.command = "cmd"
                after_val = {"command": spec.command, "args": list(spec.args)}
                actions.append(
                    FixAction(
                        code=rules.WIN001.code,
                        client_id=cfg.client_id,
                        path=str(cfg.path),
                        server_name=name,
                        description=f"Wrap Windows batch runner '{before_val['command']}' with 'cmd /c'",
                        before=before_val,
                        after=after_val,
                    )
                )

            # 4. Replace WindowsApps Python alias stub with a real Python executable
            elif is_win and cmd_base.startswith("python"):
                resolved = _resolve_command(spec.command, which_fn=which_fn, cwd=spec.cwd)
                if is_windowsapps_stub(resolved):
                    real_py = find_real_python(platform=plat, home=home, which_fn=which_fn)
                    if real_py:
                        before = spec.command
                        spec.command = real_py
                        actions.append(
                            FixAction(
                                code=rules.WIN002.code,
                                client_id=cfg.client_id,
                                path=str(cfg.path),
                                server_name=name,
                                description="Replace WindowsApps Python stub with a real Python interpreter",
                                before=before,
                                after=real_py,
                            )
                        )

        updated_servers[name] = spec

    return updated_servers, actions


def apply_fixes(
    cfg: ClientConfig,
    *,
    dry_run: bool = False,
    backup: bool = True,
    extract_secrets: bool = False,
    pins: Pins | None = None,
    platform: str | None = None,
    home: Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> tuple[list[FixAction], Path | None]:
    """Plan and optionally apply safe fixes to a ClientConfig."""
    updated, actions = plan_fixes(
        cfg,
        platform=platform,
        home=home,
        which_fn=which_fn,
        extract_secrets=extract_secrets,
        pins=pins,
    )
    if extract_secrets and not dry_run and not backup:
        for name, spec in updated.items():
            for key, value in cfg.servers[name].env.items():
                if value != spec.env.get(key) and os.environ.get(key) != value:
                    raise ValueError(
                        "Keep backups enabled or set matching environment variables before extracting without a backup."
                    )
    if not actions:
        return actions, None

    by_server: dict[str, list[FixAction]] = {}
    for action in actions:
        by_server.setdefault(action.server_name, []).append(action)
    ops = [
        FixServer(name, updated[name], tuple(server_actions))
        for name, server_actions in by_server.items()
    ]
    result = mutate_config(cfg, ops, dry_run=dry_run, backup=backup)
    return actions, result.backup
