"""Client-aware, single-snapshot variable resolution shared by diagnostics and launches.

Expanded runtime values live strictly in memory inside ResolvedLaunch and are never
written back to ClientConfig/ServerSpec or serialized into JSON, logs, or reports.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from typing import Literal

from .clients import ClientProfile, ProfileOverride, profile_for, resolve_profile
from .endpoints import valid_http_url
from .models import ClientConfig, ServerSpec
from .redaction import SECRET_FLAG, SECRET_KEY

VarStatus = Literal[
    "resolved",
    "unset",
    "empty",
    "host_input",
    "undeclared_input",
    "host_placeholder",
    "host_injected",
    "ignored",
]

BlockCode = Literal[
    "undeclared_input",
    "host_input",
    "unresolved_command",
    "empty_command",
    "unresolved_cwd",
    "unresolved_url",
    "diverging_candidates",
    "host_trust_required",
]

# Precompiled syntax patterns — never invoke a shell or read external files.
_RE_VSCODE_INPUT = re.compile(r"(?<!\\)(?<!\$)\$\{input:([A-Za-z0-9_.-]+)\}")
_RE_DOLLAR_ENV = re.compile(r"(?<!\\)(?<!\$)\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
_RE_BRACE_ENV = re.compile(r"(?<!\\)(?<!\$)\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
_RE_DOLLAR_BRACED_DEFAULT = re.compile(
    r"(?<!\\)(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}"
)
_RE_DOLLAR_BRACED = re.compile(r"(?<!\\)(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_RE_DOLLAR_BARE = re.compile(
    r"(?<![\\$A-Za-z0-9_])\$([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_])"
)
_RE_WIN_PERCENT = re.compile(r"(?<!%)%([A-Za-z_][A-Za-z0-9_]*)%(?!%)")


@dataclass(frozen=True)
class VarReference:
    """Public-safe metadata describing one variable or input reference (never holds values)."""

    field: str
    var_name: str
    syntax: str
    status: VarStatus
    has_default: bool = False


@dataclass(frozen=True)
class ResolvedLaunch:
    """Strictly in-memory resolved launch parameters and non-secret diagnostic references."""

    client_id: str
    server_name: str
    transport: str
    command: str | None
    args: tuple[str, ...]
    cwd: str | None
    url: str | None
    env: tuple[tuple[str, str], ...]
    headers: tuple[tuple[str, str], ...]
    references: tuple[VarReference, ...]
    launch_blocked_reason: str | None
    context_fingerprint: str
    secret_values: tuple[str, ...]
    block_code: BlockCode | None = None
    diverging_candidates: tuple[str, ...] = ()

    def build_process_env(self, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
        merged = dict(os.environ if base_env is None else base_env)
        for key, value in self.env:
            merged[key] = value
        return merged

    def headers_dict(self) -> dict[str, str]:
        return dict(self.headers)

    def missing_env_names(self) -> list[str]:
        return sorted(
            {
                ref.var_name
                for ref in self.references
                if ref.status in ("unset", "empty")
                and ref.syntax != "vscode_input"
            }
        )

    def undeclared_inputs(self) -> list[VarReference]:
        return [ref for ref in self.references if ref.status == "undeclared_input"]

    def host_inputs(self) -> list[VarReference]:
        return [ref for ref in self.references if ref.status == "host_input"]


def _is_ignored(name: str, ignored_env: tuple[str, ...]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in ignored_env)


def _classify_env_var(
    name: str,
    *,
    profile: ClientProfile,
    env_map: Mapping[str, str],
    ignored_env: tuple[str, ...],
    default: str | None = None,
) -> tuple[VarStatus, str | None]:
    if name in env_map:
        val = env_map[name]
        if val != "":
            return "resolved", val
        # Variable is explicitly set to "" in the environment snapshot.
        if default is not None:
            if profile.default_on_empty:
                return "resolved", default
            # Client (e.g. Claude Code) preserves explicit empty string instead of default.
            return "resolved", ""
        if profile.is_injected(name):
            return "host_injected", None
        if _is_ignored(name, ignored_env):
            return "ignored", None
        if not profile.default_on_empty:
            return "empty", ""
        return "empty", None
    # Variable is absent (unset) from the environment snapshot.
    if default is not None:
        return "resolved", default
    if profile.is_injected(name):
        return "host_injected", None
    if _is_ignored(name, ignored_env):
        return "ignored", None
    return "unset", None


def _resolve_string(
    text: str,
    *,
    field: str,
    cfg: ClientConfig,
    profile: ClientProfile,
    env_map: Mapping[str, str],
    is_win: bool,
    ignored_env: tuple[str, ...],
    sensitive_field: bool,
    refs: list[VarReference],
    secrets: set[str],
) -> tuple[str, bool]:
    """Resolve supported variable/input references in one string without shell evaluation.

    Returns (expanded_text, has_unresolved_ref).
    """
    if not text:
        return text, False

    syntaxes = profile.env_read_syntaxes
    unresolved = False
    out = text

    def _record_secret(var_name: str, resolved_val: str) -> None:
        if not resolved_val:
            return
        if sensitive_field or SECRET_KEY.search(var_name):
            secrets.add(resolved_val)
            if resolved_val.lower().startswith(("bearer ", "basic ")):
                tok = resolved_val.split(" ", 1)[1].strip()
                if tok:
                    secrets.add(tok)

    # 1) VS Code ${input:id} references (never expanded; validated against top-level inputs[])
    if profile.supports_vscode_inputs:

        def _sub_input(match: re.Match[str]) -> str:
            nonlocal unresolved
            input_id = match.group(1)
            if input_id in cfg.declared_inputs:
                refs.append(VarReference(field, input_id, "vscode_input", "host_input"))
            else:
                refs.append(VarReference(field, input_id, "vscode_input", "undeclared_input"))
            unresolved = True
            return match.group(0)

        out = _RE_VSCODE_INPUT.sub(_sub_input, out)

    # 2) ${env:VAR}
    if "dollar_env" in syntaxes:

        def _sub_dollar_env(match: re.Match[str]) -> str:
            nonlocal unresolved
            name = match.group(1)
            status, val = _classify_env_var(
                name, profile=profile, env_map=env_map, ignored_env=ignored_env
            )
            refs.append(VarReference(field, name, "dollar_env", status))
            if status == "resolved" and val is not None:
                _record_secret(name, val)
                return val
            unresolved = True
            return match.group(0)

        out = _RE_DOLLAR_ENV.sub(_sub_dollar_env, out)

    # 3) {env:VAR} (OpenCode)
    if "brace_env" in syntaxes:

        def _sub_brace_env(match: re.Match[str]) -> str:
            nonlocal unresolved
            name = match.group(1)
            status, val = _classify_env_var(
                name, profile=profile, env_map=env_map, ignored_env=ignored_env
            )
            refs.append(VarReference(field, name, "brace_env", status))
            if status == "resolved" and val is not None:
                _record_secret(name, val)
                return val
            unresolved = True
            return "" if profile.missing_env_becomes_empty else match.group(0)

        out = _RE_BRACE_ENV.sub(_sub_brace_env, out)

    # 4) ${VAR:-default} or ${VAR}
    if "dollar_braced_default" in syntaxes:

        def _sub_braced_default(match: re.Match[str]) -> str:
            nonlocal unresolved
            name, default = match.group(1), match.group(2)
            if default is None and profile.is_placeholder(name):
                refs.append(
                    VarReference(field, name, "dollar_braced_default", "host_placeholder")
                )
                unresolved = True
                return match.group(0)
            status, val = _classify_env_var(
                name,
                profile=profile,
                env_map=env_map,
                ignored_env=ignored_env,
                default=default,
            )
            refs.append(
                VarReference(
                    field,
                    name,
                    "dollar_braced_default",
                    status,
                    has_default=default is not None,
                )
            )
            if status == "resolved" and val is not None:
                _record_secret(name, val)
                return val
            if status == "empty" and val is not None:
                return val
            unresolved = True
            return match.group(0)

        out = _RE_DOLLAR_BRACED_DEFAULT.sub(_sub_braced_default, out)
    elif "dollar_braced" in syntaxes:

        def _sub_braced(match: re.Match[str]) -> str:
            nonlocal unresolved
            name = match.group(1)
            if profile.is_placeholder(name):
                refs.append(VarReference(field, name, "dollar_braced", "host_placeholder"))
                unresolved = True
                return match.group(0)
            status, val = _classify_env_var(
                name, profile=profile, env_map=env_map, ignored_env=ignored_env
            )
            refs.append(VarReference(field, name, "dollar_braced", status))
            if status == "resolved" and val is not None:
                _record_secret(name, val)
                return val
            unresolved = True
            return match.group(0)

        out = _RE_DOLLAR_BRACED.sub(_sub_braced, out)
    elif profile.placeholders:
        # Clients like VS Code / Cursor use ${workspaceFolder} host placeholders without ${VAR}.
        def _sub_placeholder(match: re.Match[str]) -> str:
            nonlocal unresolved
            name = match.group(1)
            if profile.is_placeholder(name):
                refs.append(VarReference(field, name, "host_placeholder", "host_placeholder"))
                unresolved = True
            return match.group(0)

        out = _RE_DOLLAR_BRACED.sub(_sub_placeholder, out)

    # 5) Bare $VAR (Gemini CLI)
    if "dollar_bare" in syntaxes:

        def _sub_bare(match: re.Match[str]) -> str:
            nonlocal unresolved
            name = match.group(1)
            status, val = _classify_env_var(
                name, profile=profile, env_map=env_map, ignored_env=ignored_env
            )
            refs.append(VarReference(field, name, "dollar_bare", status))
            if status == "resolved" and val is not None:
                _record_secret(name, val)
                return val
            unresolved = True
            return match.group(0)

        out = _RE_DOLLAR_BARE.sub(_sub_bare, out)

    # 6) Windows %VAR% (Gemini CLI on Windows only)
    if "win_percent" in syntaxes and is_win:

        def _sub_percent(match: re.Match[str]) -> str:
            nonlocal unresolved
            name = match.group(1)
            status, val = _classify_env_var(
                name, profile=profile, env_map=env_map, ignored_env=ignored_env
            )
            refs.append(VarReference(field, name, "win_percent", status))
            if status == "resolved" and val is not None:
                _record_secret(name, val)
                return val
            unresolved = True
            return match.group(0)

        out = _RE_WIN_PERCENT.sub(_sub_percent, out)

    return out, unresolved


def _evaluate_launch_eligibility(
    spec: ServerSpec,
    *,
    resolved_cmd: str | None,
    cmd_unresolved: bool,
    cwd_unresolved: bool,
    resolved_url: str | None,
    url_unresolved: bool,
    refs: list[VarReference],
) -> tuple[BlockCode | None, str | None]:
    """Unified launch eligibility across ALL fields (command, args, cwd, env, url, headers).

    - Any undeclared VS Code ${input:...} in any field blocks launch with field + ID.
    - Any declared VS Code ${input:...} requiring interactive host input in any field blocks
      launch (never sends literal placeholder text to a child process or remote server).
    - Structural fields (command, cwd, url) must resolve cleanly; empty commands are rejected.
    """
    # 1) Undeclared interactive inputs anywhere (highest-clarity error first)
    undeclared = [r for r in refs if r.status == "undeclared_input"]
    if undeclared:
        parts = ", ".join(
            dict.fromkeys(f"{r.field} (${{input:{r.var_name}}})" for r in undeclared)
        )
        return (
            "undeclared_input",
            (
                f"Cannot launch server '{spec.name}': undeclared VS Code input in {parts}. "
                "Add the input id to the file's top-level inputs list or fix the reference."
            ),
        )

    # 2) Declared interactive inputs anywhere (must be supplied by VS Code host)
    host_inputs = [r for r in refs if r.status == "host_input"]
    if host_inputs:
        parts = ", ".join(
            dict.fromkeys(f"{r.field} (${{input:{r.var_name}}})" for r in host_inputs)
        )
        return (
            "host_input",
            (
                f"Cannot launch server '{spec.name}': {parts} requires interactive input from "
                "VS Code (host_input). Launch via VS Code or use a controlled test copy with concrete values."
            ),
        )

    # 3) Structural command / cwd / url checks
    if spec.transport == "stdio":
        if cmd_unresolved:
            bad = [r for r in refs if r.field == "command" and r.status != "resolved"]
            detail = ", ".join(f"{r.var_name} ({r.status})" for r in bad) or "unresolved reference"
            return (
                "unresolved_command",
                f"Cannot launch server '{spec.name}': unresolved command reference ({detail}).",
            )
        if spec.command is not None and (resolved_cmd is None or not resolved_cmd.strip()):
            return (
                "empty_command",
                f"Cannot launch server '{spec.name}': resolved command is empty.",
            )
        if cwd_unresolved:
            bad = [r for r in refs if r.field == "cwd" and r.status != "resolved"]
            detail = ", ".join(f"{r.var_name} ({r.status})" for r in bad) or "unresolved reference"
            return (
                "unresolved_cwd",
                f"Cannot launch server '{spec.name}': unresolved cwd reference ({detail}).",
            )

    if spec.transport in ("http", "sse"):
        if url_unresolved:
            bad = [r for r in refs if r.field == "url" and r.status != "resolved"]
            detail = ", ".join(f"{r.var_name} ({r.status})" for r in bad) or "unresolved reference"
            return (
                "unresolved_url",
                f"Cannot contact server '{spec.name}': unresolved URL reference ({detail}).",
            )
        if spec.url is not None and (
            resolved_url is None or not valid_http_url(resolved_url.strip())
        ):
            return (
                "unresolved_url",
                f"Cannot contact server '{spec.name}': resolved URL is not a valid http(s) endpoint.",
            )

    return None, None


def _resolve_single(
    cfg: ClientConfig,
    spec: ServerSpec,
    profile: ClientProfile,
    env_map: Mapping[str, str],
    is_win: bool,
    ignored_env: tuple[str, ...],
) -> ResolvedLaunch:
    refs: list[VarReference] = []
    secrets: set[str] = set()

    # 1) Command
    resolved_cmd: str | None = None
    cmd_unresolved = False
    if spec.command is not None:
        raw_cmd = spec.command.strip()
        cmd_expanded, cmd_unresolved = _resolve_string(
            raw_cmd,
            field="command",
            cfg=cfg,
            profile=profile,
            env_map=env_map,
            is_win=is_win,
            ignored_env=ignored_env,
            sensitive_field=False,
            refs=refs,
            secrets=secrets,
        )
        resolved_cmd = os.path.expanduser(cmd_expanded) if cmd_expanded else cmd_expanded

    # 2) Arguments
    resolved_args: list[str] = []
    for idx, arg in enumerate(spec.args):
        prev_secret = idx > 0 and bool(SECRET_FLAG.fullmatch(spec.args[idx - 1]))
        key_part, sep, _ = arg.partition("=")
        arg_sensitive = prev_secret or (bool(sep) and bool(SECRET_FLAG.fullmatch(key_part)))
        arg_expanded, _ = _resolve_string(
            arg,
            field=f"args[{idx}]",
            cfg=cfg,
            profile=profile,
            env_map=env_map,
            is_win=is_win,
            ignored_env=ignored_env,
            sensitive_field=arg_sensitive,
            refs=refs,
            secrets=secrets,
        )
        resolved_args.append(arg_expanded)

    # 3) Working directory
    resolved_cwd: str | None = None
    cwd_unresolved = False
    if spec.cwd is not None:
        cwd_expanded, cwd_unresolved = _resolve_string(
            spec.cwd,
            field="cwd",
            cfg=cfg,
            profile=profile,
            env_map=env_map,
            is_win=is_win,
            ignored_env=ignored_env,
            sensitive_field=False,
            refs=refs,
            secrets=secrets,
        )
        resolved_cwd = os.path.expanduser(cwd_expanded) if cwd_expanded else cwd_expanded

    # 4) Endpoint URL
    resolved_url: str | None = None
    url_unresolved = False
    if spec.url is not None:
        raw_url = spec.url.strip()
        url_expanded, url_unresolved = _resolve_string(
            raw_url,
            field="url",
            cfg=cfg,
            profile=profile,
            env_map=env_map,
            is_win=is_win,
            ignored_env=ignored_env,
            sensitive_field=True,
            refs=refs,
            secrets=secrets,
        )
        resolved_url = url_expanded

    # 5) Environment mapping
    resolved_env_pairs: list[tuple[str, str]] = []
    for key, raw_val in sorted(spec.env.items()):
        sensitive = bool(SECRET_KEY.search(key))
        is_self_ref = raw_val in (
            "${" + key + "}",
            "${env:" + key + "}",
            "{env:" + key + "}",
            "$" + key,
            "%" + key + "%",
        )
        expanded_val, env_unresolved = _resolve_string(
            raw_val,
            field=f"env.{key}",
            cfg=cfg,
            profile=profile,
            env_map=env_map,
            is_win=is_win,
            ignored_env=ignored_env,
            sensitive_field=sensitive,
            refs=refs,
            secrets=secrets,
        )
        if sensitive and raw_val and not env_unresolved:
            secrets.add(raw_val)
        # Do not clobber inherited process env with an unresolved same-key placeholder.
        if is_self_ref and env_unresolved:
            continue
        resolved_env_pairs.append((key, expanded_val))

    # 6) HTTP Headers
    resolved_header_pairs: list[tuple[str, str]] = []
    for key, raw_val in sorted(spec.headers.items()):
        sensitive = bool(SECRET_KEY.search(key))
        expanded_val, _ = _resolve_string(
            raw_val,
            field=f"headers.{key}",
            cfg=cfg,
            profile=profile,
            env_map=env_map,
            is_win=is_win,
            ignored_env=ignored_env,
            sensitive_field=sensitive,
            refs=refs,
            secrets=secrets,
        )
        if sensitive and raw_val:
            secrets.add(raw_val)
            if raw_val.lower().startswith(("bearer ", "basic ")):
                tok = raw_val.split(" ", 1)[1].strip()
                if tok:
                    secrets.add(tok)
        resolved_header_pairs.append((key, expanded_val))

    # 7) Explicit forwarded env vars & Codex auth header env refs
    # Track exact (name, present, value_or_none) strictly for in-memory session context hashing.
    forwarded_context: list[tuple[str, bool, str | None]] = []
    forwarded = spec.raw.get("env_vars")
    if isinstance(forwarded, list):
        for name in sorted({v for v in forwarded if isinstance(v, str)}):
            if re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", name):
                present = name in env_map
                raw_env_val = env_map.get(name) if present else None
                forwarded_context.append((name, present, raw_env_val))
                status, val = _classify_env_var(
                    name, profile=profile, env_map=env_map, ignored_env=ignored_env
                )
                refs.append(VarReference("env_vars", name, "codex_ref", status))
                if present and raw_env_val and SECRET_KEY.search(name):
                    secrets.add(raw_env_val)
                elif status == "resolved" and val is not None and SECRET_KEY.search(name):
                    secrets.add(val)

    env_headers = spec.raw.get("env_http_headers")
    if isinstance(env_headers, dict):
        for hdr_name, var_name in sorted(env_headers.items()):
            if isinstance(var_name, str) and re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", var_name):
                present = var_name in env_map
                forwarded_context.append((f"hdr:{hdr_name}:{var_name}", present, env_map.get(var_name)))
                status, val = _classify_env_var(
                    var_name, profile=profile, env_map=env_map, ignored_env=ignored_env
                )
                refs.append(
                    VarReference(f"env_http_headers.{hdr_name}", var_name, "codex_ref", status)
                )
                if status == "resolved" and val is not None:
                    secrets.add(val)
                    resolved_header_pairs.append((str(hdr_name), val))

    bearer_var = spec.raw.get("bearer_token_env_var")
    if isinstance(bearer_var, str) and re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", bearer_var):
        present = bearer_var in env_map
        forwarded_context.append((f"bearer:{bearer_var}", present, env_map.get(bearer_var)))
        status, val = _classify_env_var(
            bearer_var, profile=profile, env_map=env_map, ignored_env=ignored_env
        )
        refs.append(VarReference("bearer_token_env_var", bearer_var, "codex_ref", status))
        if status == "resolved" and val is not None:
            secrets.add(val)
            resolved_header_pairs.append(("Authorization", f"Bearer {val}"))

    # Also capture exact presence/value of any referenced env variable (e.g. self-ref env keys)
    # so changing or unsetting a referenced variable invalidates cached sessions deterministically.
    ref_env_context = [
        (name, name in env_map, env_map.get(name))
        for name in sorted(
            {
                r.var_name
                for r in refs
                if r.syntax not in ("vscode_input", "host_placeholder")
            }
        )
    ]

    block_code, blocked_reason = _evaluate_launch_eligibility(
        spec,
        resolved_cmd=resolved_cmd,
        cmd_unresolved=cmd_unresolved,
        cwd_unresolved=cwd_unresolved,
        resolved_url=resolved_url,
        url_unresolved=url_unresolved,
        refs=refs,
    )

    # Deterministic, one-way context fingerprint (zero plaintext in keys, logs, or UI).
    fp_payload = json.dumps(
        {
            "client_id": profile.client_id,
            "env_style": profile.env_style,
            "syntaxes": list(profile.env_read_syntaxes),
            "default_on_empty": profile.default_on_empty,
            "inputs": profile.supports_vscode_inputs,
            "transport": spec.transport,
            "command": resolved_cmd,
            "args": resolved_args,
            "cwd": resolved_cwd,
            "url": resolved_url,
            "env": resolved_env_pairs,
            "headers": sorted(resolved_header_pairs),
            "forwarded_env": forwarded_context,
            "referenced_env": ref_env_context,
            "block_code": block_code,
            "blocked": blocked_reason,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf8")
    digest = hashlib.sha256(fp_payload).hexdigest()[:32]

    ordered_secrets = tuple(sorted((s for s in secrets if len(s) >= 2), key=len, reverse=True))
    return ResolvedLaunch(
        client_id=profile.client_id,
        server_name=spec.name,
        transport=spec.transport,
        command=resolved_cmd,
        args=tuple(resolved_args),
        cwd=resolved_cwd,
        url=resolved_url,
        env=tuple(resolved_env_pairs),
        headers=tuple(sorted(resolved_header_pairs)),
        references=tuple(refs),
        launch_blocked_reason=blocked_reason,
        context_fingerprint=digest,
        secret_values=ordered_secrets,
        block_code=block_code,
    )


def _equivalence_key(res: ResolvedLaunch) -> tuple:
    return (
        res.transport,
        res.command,
        res.args,
        res.cwd,
        res.url,
        res.env,
        res.headers,
        res.block_code,
        res.launch_blocked_reason,
        tuple((r.field, r.var_name, r.status) for r in res.references),
    )


def resolve_server_launch(
    cfg: ClientConfig,
    spec: ServerSpec,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    ignored_env: tuple[str, ...] = (),
    overrides: dict[str, ProfileOverride] | None = None,
) -> ResolvedLaunch:
    """Resolve one server under cfg's profile using a single frozen env snapshot."""
    env_map = os.environ if env is None else env
    plat = platform or sys.platform
    is_win = plat.startswith("win")
    primary = profile_for(cfg)
    base = _resolve_single(cfg, spec, primary, env_map, is_win, ignored_env)

    # For shared physical files (e.g. .mcp.json), check whether candidate clients diverge.
    if len(cfg.candidate_clients) > 1:
        base_eq = _equivalence_key(base)
        diverged = False
        for cid in cfg.candidate_clients:
            if cid == primary.client_id:
                continue
            try:
                cand_profile = resolve_profile(cid, overrides=overrides)
            except ValueError:
                continue
            cand_res = _resolve_single(cfg, spec, cand_profile, env_map, is_win, ignored_env)
            if _equivalence_key(cand_res) != base_eq:
                diverged = True
                break
        if diverged:
            cands = ", ".join(cfg.candidate_clients)
            reason = (
                f"Shared config '{cfg.path.name}' resolves differently across candidate clients "
                f"({cands}) for server '{spec.name}'. Select one explicitly with --client."
            )
            base = replace(
                base,
                diverging_candidates=cfg.candidate_clients,
                block_code=base.block_code or "diverging_candidates",
                launch_blocked_reason=base.launch_blocked_reason or reason,
            )
    return base


def resolve_remote_oauth_url(
    cfg: ClientConfig | None,
    spec: ServerSpec | None,
    *,
    literal_url: str | None = None,
    env: Mapping[str, str] | None = None,
    ignored_env: tuple[str, ...] = (),
    overrides: dict[str, ProfileOverride] | None = None,
) -> str:
    """Single canonical OAuth endpoint resolver shared by CLI, Web, Pool and Service.

    - Direct literal URLs are validated literally without client variable expansion.
    - Config targets are expanded under the client's profile, checked for unresolved
      references/placeholders/inputs, and validated as concrete http(s) URLs.
    """
    if literal_url is not None:
        cleaned = literal_url.strip()
        if not valid_http_url(cleaned):
            raise ValueError("Specify a valid concrete http:// or https:// OAuth URL.")
        return cleaned
    if cfg is None or spec is None:
        raise ValueError("Select a remote HTTP/SSE server or pass --url.")
    if spec.transport not in ("http", "sse") or not spec.url:
        raise ValueError(f"Server {spec.name!r} does not define an HTTP/SSE URL.")
    resolved = resolve_server_launch(
        cfg,
        spec,
        env=env,
        ignored_env=ignored_env,
        overrides=overrides,
    )
    if resolved.launch_blocked_reason:
        raise ValueError(resolved.launch_blocked_reason)
    if not resolved.url or not valid_http_url(resolved.url.strip()):
        raise ValueError(
            f"Server {spec.name!r} URL did not resolve to a valid http:// or https:// endpoint."
        )
    return resolved.url.strip()


def resolve_configs(
    configs: list[ClientConfig],
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    ignored_env: tuple[str, ...] = (),
    overrides: dict[str, ProfileOverride] | None = None,
) -> dict[tuple[int, str], ResolvedLaunch]:
    """Capture one env snapshot for an entire check/probe round and resolve every server."""
    snapshot = dict(os.environ if env is None else env)
    plat = platform or sys.platform
    out: dict[tuple[int, str], ResolvedLaunch] = {}
    for idx, cfg in enumerate(configs):
        if cfg.parse_error:
            continue
        for name, spec in cfg.servers.items():
            out[(idx, name)] = resolve_server_launch(
                cfg,
                spec,
                env=snapshot,
                platform=plat,
                ignored_env=ignored_env,
                overrides=overrides,
            )
    return out
