"""Static diagnostic rules for MCP server configurations."""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path, PureWindowsPath

from . import rules
from .clients import profile_for
from .endpoints import valid_http_url
from .field_fixes import can_normalize, unquoted_executable
from .models import ClientConfig, DiagnosticIssue, ServerSpec
from .resolver import ResolvedLaunch, resolve_configs, resolve_server_launch
from .security import inspect_launch
from .sync import changed_fields

WINDOWS_BATCH_RUNNERS = {"npx", "npm", "pnpm", "pnpx", "yarn", "bunx"}

SECRET_KEY_PATTERNS = re.compile(
    r"(API_KEY|TOKEN|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|ACCESS_KEY|AUTH)",
    re.IGNORECASE,
)

SECRET_VALUE_PATTERNS = [
    re.compile(r"^sk-[A-Za-z0-9_-]{16,}$"),
    re.compile(r"^gh[pousr]_[A-Za-z0-9]{20,}$"),
    re.compile(r"^github_pat_[A-Za-z0-9_]{20,}$"),
    re.compile(r"^xox[baprs]-[A-Za-z0-9-]{16,}$"),
    re.compile(r"^AIza[0-9A-Za-z_-]{25,}$"),
    re.compile(r"^Bearer\s+\S{16,}$", re.IGNORECASE),
]

PLACEHOLDER_PATTERNS = re.compile(
    r"^(\$\{?.+\}?|<.+>|YOUR[_-].+|REPLACE[_-].+|TODO|xxx+|changeme)$",
    re.IGNORECASE,
)


def is_windowsapps_stub(path_str: str | None) -> bool:
    """Return True if a resolved executable path points to a WindowsApps alias stub."""
    if not path_str:
        return False
    normalized = path_str.replace("/", "\\").lower()
    return "\\microsoft\\windowsapps\\" in normalized


def find_real_python(
    *,
    platform: str | None = None,
    home: Path | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """Locate a real non-WindowsApps Python interpreter if available."""
    plat = platform or sys.platform
    user_home = home or Path.home()

    # Prefer uv-managed Pythons on Windows if present
    if plat.startswith("win"):
        uv_py_dir = user_home / "AppData" / "Roaming" / "uv" / "python"
        if uv_py_dir.is_dir():
            candidates = sorted(uv_py_dir.glob("cpython-*/python.exe"), reverse=True)
            for cand in candidates:
                if cand.is_file():
                    return str(cand)

    # Check current interpreter if it is not a WindowsApps stub
    if (
        sys.executable
        and not is_windowsapps_stub(sys.executable)
        and Path(sys.executable).is_file()
    ):
        return sys.executable

    for name in ("python3", "python"):
        found = which_fn(name)
        if found and not is_windowsapps_stub(found):
            return found

    return None


def _looks_like_plaintext_secret(key: str, value: str) -> bool:
    val = value.strip()
    if len(val) < 12:
        return False
    if PLACEHOLDER_PATTERNS.match(val) or re.fullmatch(
        r"(?:(?:Bearer|Basic) )?(?:\$\{(?:env:)?|\{env:)[A-Za-z_][A-Za-z_0-9]*\}",
        val,
        re.IGNORECASE,
    ):
        return False
    for pattern in SECRET_VALUE_PATTERNS:
        if pattern.match(val):
            return True
    return bool(SECRET_KEY_PATTERNS.search(key) and len(val) >= 16 and not val.startswith("$"))


def is_batch_runner(command: str) -> bool:
    path = PureWindowsPath(command)
    return path.stem.lower() in WINDOWS_BATCH_RUNNERS and path.suffix.lower() in (
        "",
        ".cmd",
        ".bat",
    )


def can_wrap_batch(command: str, args: list[str]) -> bool:
    # A literal argv becomes shell syntax under cmd.exe. Keep such edits manual.
    # cmd /c can strip the first and last quote across a spaced executable
    # and a quoted argument. Leave that layout for manual configuration.
    return not any(ch.isspace() for ch in command) and not any(
        re.search(r'[&|<>^%!()"\x00-\x1f]', arg) for arg in [command, *args]
    )


def _is_cmd_wrapped(command: str, args: list[str]) -> bool:
    cmd_base = PureWindowsPath(command).name.lower()
    return cmd_base in ("cmd", "cmd.exe") and any(a.lower() == "/c" for a in args[:2])


def _resolve_command(
    command: str,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
    cwd: str | None = None,
) -> str | None:
    cmd = command.strip()
    if not cmd:
        return None
    expanded = os.path.expanduser(cmd)
    p = Path(expanded)
    if p.is_absolute() or os.sep in expanded or "/" in expanded:
        if cwd and not p.is_absolute():
            p = Path(os.path.expanduser(cwd)) / p
        return str(p) if p.is_file() else None
    return which_fn(expanded)


def diagnose_server(
    cfg: ClientConfig,
    spec: ServerSpec,
    *,
    platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    ignored_env: tuple[str, ...] = (),
    resolved: ResolvedLaunch | None = None,
    env: Mapping[str, str] | None = None,
) -> list[DiagnosticIssue]:
    """Run static diagnostics against a single ServerSpec."""
    plat = platform or sys.platform
    is_win = plat.startswith("win")
    issues: list[DiagnosticIssue] = []
    path_str = str(cfg.path)
    res = resolved or resolve_server_launch(
        cfg, spec, env=env, platform=plat, ignored_env=ignored_env
    )

    if "_invalid" in spec.raw:
        issues.append(
            rules.MCP002.issue(
                message="Server entry must be an object/table.",
                client_id=cfg.client_id,
                path=path_str,
                server_name=spec.name,
                suggestion="Replace the entry with a valid server object containing 'command' or 'url'.",
            )
        )
        return issues

    bad_fields = spec.invalid_fields()
    if bad_fields:
        issues.append(
            rules.MCP008.issue(
                fixable=can_normalize(spec, cfg),
                client_id=cfg.client_id,
                path=path_str,
                server_name=spec.name,
                message="Invalid server fields: " + ", ".join(bad_fields),
                suggestion="Use a command or URL, string arguments in an array, string-valued env/headers and boolean flags.",
            )
        )

    if spec.disabled:
        issues.append(
            rules.MCP010.issue(
                message="Server is currently disabled.",
                client_id=cfg.client_id,
                path=path_str,
                server_name=spec.name,
            )
        )

    if spec.transport == "unknown":
        issues.append(
            rules.MCP003.issue(
                message="Server has neither 'command' (stdio) nor 'url' (HTTP/SSE).",
                client_id=cfg.client_id,
                path=path_str,
                server_name=spec.name,
                suggestion="Add a 'command' for stdio transport or a 'url' for HTTP/SSE transport.",
            )
        )
        return issues

    # Stdio diagnostics
    if spec.transport == "stdio":
        if not spec.command or not spec.command.strip():
            issues.append(
                rules.MCP004.issue(
                    message="Stdio server has an empty 'command'.",
                    client_id=cfg.client_id,
                    path=path_str,
                    server_name=spec.name,
                )
            )
        else:
            raw_cmd = spec.command
            if raw_cmd != raw_cmd.strip():
                issues.append(
                    rules.MCP011.issue(
                        fixable=not bad_fields,
                        message=f"Command has leading/trailing whitespace: {raw_cmd!r}.",
                        client_id=cfg.client_id,
                        path=path_str,
                        server_name=spec.name,
                        suggestion="Trim whitespace around the command string.",
                    )
                )

            cmd_clean = raw_cmd.strip()
            cmd_has_unresolved = any(
                r.field == "command" and r.status != "resolved" for r in res.references
            )
            effective_cmd = res.command if res.command is not None else cmd_clean
            cmd_base = PureWindowsPath(effective_cmd).stem.lower()

            # Windows npx/pnpm/bunx without cmd /c wrapper
            if (
                is_win
                and not cmd_has_unresolved
                and is_batch_runner(effective_cmd)
                and not _is_cmd_wrapped(effective_cmd, list(res.args))
            ):
                issues.append(
                    rules.WIN001.issue(
                        message=(
                            f"Windows desktop clients often fail to spawn '{cmd_clean}' "
                            "directly because it is a .cmd batch shim."
                        ),
                        client_id=cfg.client_id,
                        path=path_str,
                        server_name=spec.name,
                        suggestion=(
                            "Run mcp-remedy fix --dry-run to preview the cmd /c wrapper."
                            if can_wrap_batch(cmd_clean, spec.args)
                            else "Review shell syntax or a spaced runner path manually before invoking cmd.exe."
                        ),
                        fixable=can_wrap_batch(cmd_clean, spec.args) and not bad_fields,
                    )
                )

            if not cmd_has_unresolved:
                resolved_exe = _resolve_command(
                    effective_cmd, which_fn=which_fn, cwd=res.cwd
                )
                if resolved_exe is None:
                    issues.append(
                        rules.MCP005.issue(
                            fixable=is_win
                            and not bad_fields
                            and unquoted_executable(cmd_clean) is not None,
                            message=f"Command '{cmd_clean}' was not found on PATH or at the specified path.",
                            client_id=cfg.client_id,
                            path=path_str,
                            server_name=spec.name,
                            suggestion="Install the binary, add it to PATH, or specify its absolute executable path.",
                        )
                    )
                elif is_win and is_windowsapps_stub(resolved_exe) and cmd_base.startswith("python"):
                    issues.append(
                        rules.WIN002.issue(
                            fixable=not bad_fields,
                            message=(
                                f"'{cmd_clean}' resolves to Microsoft Store alias stub ({resolved_exe}), "
                                "which often fails with OS error 1920 or opens the Store."
                            ),
                            client_id=cfg.client_id,
                            path=path_str,
                            server_name=spec.name,
                            suggestion="Point 'command' to a real Python executable (e.g. from uv or python.org), or run `mcp-remedy fix`.",
                        )
                    )

            # Check non-ASCII or suspicious paths in command/args/cwd
            path_candidates = [cmd_clean, *spec.args]
            if spec.cwd:
                path_candidates.append(spec.cwd)
            if is_win and any(not p.isascii() for p in path_candidates):
                issues.append(
                    rules.WIN003.issue(
                        message="Command or arguments contain non-ASCII characters; ensure UTF-8 encoding (PYTHONUTF8=1 / chcp 65001) if startup fails.",
                        client_id=cfg.client_id,
                        path=path_str,
                        server_name=spec.name,
                    )
                )

        if spec.cwd:
            cwd_has_unresolved = any(
                r.field == "cwd" and r.status != "resolved" for r in res.references
            )
            if not cwd_has_unresolved:
                cwd_path = Path(res.cwd or os.path.expanduser(spec.cwd))
                if not cwd_path.is_dir():
                    issues.append(
                        rules.MCP006.issue(
                            message=f"Working directory 'cwd' does not exist: {spec.cwd}",
                            client_id=cfg.client_id,
                            path=path_str,
                            server_name=spec.name,
                            suggestion="Create the directory or update 'cwd' to a valid path.",
                        )
                    )

    # HTTP / SSE diagnostics
    if spec.transport in ("http", "sse"):
        url = (spec.url or "").strip()
        url_has_unresolved = any(
            r.field == "url" and r.status != "resolved" for r in res.references
        )
        effective_url = res.url if res.url is not None else url
        if not url_has_unresolved and not valid_http_url(effective_url):
            issues.append(
                rules.MCP007.issue(
                    message="Invalid MCP URL, credentials in URL, or unsupported URL fragment.",
                    client_id=cfg.client_id,
                    path=path_str,
                    server_name=spec.name,
                    suggestion="Provide a valid http:// or https:// URL.",
                )
            )
        elif spec.url and spec.url != url:
            issues.append(
                rules.MCP012.issue(
                    fixable=not bad_fields,
                    message="URL has leading/trailing whitespace.",
                    client_id=cfg.client_id,
                    path=path_str,
                    server_name=spec.name,
                    suggestion="Trim whitespace around the URL.",
                )
            )

    if res.diverging_candidates:
        cands = ", ".join(res.diverging_candidates)
        issues.append(
            rules.MCP015.issue(
                message=(
                    f"Shared config '{cfg.path.name}' resolves differently across candidate "
                    f"clients ({cands}). Select one target client explicitly with --client."
                ),
                client_id=cfg.client_id,
                path=path_str,
                server_name=spec.name,
            )
        )

    issues.extend(inspect_launch(cfg, spec, ignored_env=ignored_env, resolved=res))

    # Secret hygiene checks across env and headers
    can_extract = profile_for(cfg).env_style != "none"
    for env_key, env_val in spec.env.items():
        if _looks_like_plaintext_secret(env_key, env_val):
            issues.append(
                rules.SEC001.issue(
                    fixable=can_extract
                    and spec.transport == "stdio"
                    and not bad_fields
                    and bool(re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", env_key)),
                    message=f"Environment variable '{env_key}' appears to contain a hardcoded secret.",
                    client_id=cfg.client_id,
                    path=path_str,
                    server_name=spec.name,
                    suggestion="Avoid committing this file to git; use OS env vars or client secret references where supported.",
                )
            )

    for hdr_key, hdr_val in spec.headers.items():
        if _looks_like_plaintext_secret(hdr_key, hdr_val):
            issues.append(
                rules.SEC002.issue(
                    message=f"HTTP header '{hdr_key}' appears to contain a hardcoded token/secret.",
                    client_id=cfg.client_id,
                    path=path_str,
                    server_name=spec.name,
                    suggestion="Keep this config file out of version control or inject credentials via environment variables.",
                )
            )

    return issues


def diagnose_config(
    cfg: ClientConfig,
    *,
    platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    ignored_env: tuple[str, ...] = (),
    resolutions: Mapping[str, ResolvedLaunch] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[DiagnosticIssue]:
    """Run static diagnostics on an entire ClientConfig."""
    issues: list[DiagnosticIssue] = []
    if cfg.parse_error:
        is_perm = cfg.parse_error.startswith("Permission denied")
        issues.append(
            (rules.MCP000 if is_perm else rules.MCP001).issue(
                message=cfg.parse_error,
                client_id=cfg.client_id,
                path=str(cfg.path),
                suggestion=(
                    "Check file permissions or run outside a restricted sandbox."
                    if is_perm
                    else "Fix syntax errors (missing commas, unmatched quotes, or invalid TOML)."
                ),
            )
        )
        return issues

    if cfg.host_trust_required:
        issues.append(
            rules.MCP014.issue(
                message=(
                    f"{cfg.client_name} project config discovered statically; host trust state "
                    "is unverified. Automatic probes and fixes skip this file unless selected via --file."
                ),
                client_id=cfg.client_id,
                path=str(cfg.path),
            )
        )

    for name, spec in cfg.servers.items():
        issues.extend(
            diagnose_server(
                cfg,
                spec,
                platform=platform,
                which_fn=which_fn,
                ignored_env=ignored_env,
                resolved=resolutions.get(name) if resolutions else None,
                env=env,
            )
        )
    return issues


def diagnose_configs(
    configs: list[ClientConfig],
    *,
    ignored_env: tuple[str, ...] = (),
    resolutions: Mapping[tuple[int, str], ResolvedLaunch] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[DiagnosticIssue]:
    """Run static checks in discovery order, then compare enabled definitions."""
    if resolutions is None:
        resolutions = resolve_configs(configs, env=env, ignored_env=ignored_env)
    issues: list[DiagnosticIssue] = []
    for idx, config in enumerate(configs):
        per_cfg = {
            name: resolutions[(idx, name)]
            for name in config.servers
            if (idx, name) in resolutions
        }
        issues.extend(
            diagnose_config(
                config, ignored_env=ignored_env, resolutions=per_cfg, env=env
            )
        )
    issues.extend(diagnose_drift(configs))
    return issues


def diagnose_drift(configs: list[ClientConfig]) -> list[DiagnosticIssue]:
    """Detect server definitions with the same name but different settings across configs."""
    by_name: dict[str, list[tuple[ClientConfig, ServerSpec]]] = {}
    for cfg in configs:
        if cfg.parse_error:
            continue
        for name, spec in cfg.servers.items():
            if spec.disabled:
                continue
            by_name.setdefault(name, []).append((cfg, spec))

    issues: list[DiagnosticIssue] = []
    for name, entries in by_name.items():
        if len(entries) < 2:
            continue
        fields = sorted(
            {key for _, spec in entries[1:] for key in changed_fields(entries[0][1], spec)}
        )
        if fields:
            client_labels = ", ".join(f"{c.client_id}({c.scope})" for c, _ in entries)
            first_cfg = entries[0][0]
            issues.append(
                rules.DUP001.issue(
                    message=(
                        f"Server '{name}' has diverging definitions across clients: {client_labels}. Fields: {', '.join(fields)}."
                    ),
                    client_id=first_cfg.client_id,
                    path=str(first_cfg.path),
                    server_name=name,
                    suggestion=(
                        f"Align configs with `mcp-remedy sync --from <source> --to <target> --only {name} --overwrite`."
                    ),
                )
            )
    return issues
