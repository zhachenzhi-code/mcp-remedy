"""Conservative field edits shared by diagnosis and repair planning."""

from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path, PureWindowsPath

from .clients import UnsupportedOperation, profile_for
from .models import ClientConfig, ServerSpec

OPTIONAL = ("args", "env", "headers", "http_headers", "env_http_headers", "cwd")
FLAGS = ("enabled", "disabled")


def clean_fields(spec: ServerSpec, *, opencode: bool) -> list[tuple[str, object, object]]:
    """Apply lossless normalizations to a private copy of a parsed server."""
    changes = []
    raw = spec.raw
    if "_invalid" in raw:
        return []
    flags = {key: raw[key] for key in FLAGS if key in raw}
    for field in FLAGS:
        value = raw.get(field)
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            raw[field] = value.strip().lower() == "true"
            changes.append((field, value, raw[field]))
    if "enabled" in raw and "disabled" in raw and raw["enabled"] == raw["disabled"]:
        raw.update(flags)
        return []
    if changes:
        spec.disabled = raw.get("enabled") is False or raw.get("disabled") is True

    for field in OPTIONAL:
        key = "environment" if opencode and field == "env" else field
        if key not in raw or (opencode and field == "args"):
            continue
        value = raw[key]
        empty = value is None or (isinstance(value, str) and not value.strip())
        if (
            empty
            or (field == "args" and value == [])
            or (field not in ("cwd", "args") and value == {})
        ):
            del raw[key]
            if opencode and key == "environment":
                raw.pop("env", None)
            if key == "cwd":
                spec.cwd = None
            changes.append((key, value, None))
    return changes


def can_normalize(spec: ServerSpec, cfg: ClientConfig) -> bool:
    candidate = deepcopy(spec)
    edits = clean_fields(candidate, opencode=cfg.config_format == "json_opencode")
    return bool(edits) and not candidate.invalid_fields()


def env_reference(cfg: ClientConfig, key: str) -> str:
    if not re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", key):
        raise ValueError(
            "Cannot extract a credential with an invalid environment variable name."
        )
    profile = profile_for(cfg)
    if profile.env_style == "codex_forward":
        return "env_vars: " + key
    ref = profile.env_reference(key)
    if ref is None:
        raise UnsupportedOperation(
            f"{profile.client_name} does not expand environment variable placeholders in its config file."
        )
    return ref


def forward_codex(spec: ServerSpec, key: str) -> None:
    forwarded = spec.raw.setdefault("env_vars", [])
    if not isinstance(forwarded, list):
        raise ValueError("Expected Codex env_vars to be a list.")  # noqa: TRY004
    if any(isinstance(v, dict) and v.get("name") == key for v in forwarded):
        raise ValueError(
            "Review the existing Codex env_vars source before extracting this key."
        )
    if key not in forwarded:
        forwarded.append(key)
    del spec.env[key]


def unquoted_executable(command: str) -> str | None:
    """Unwrap only a quoted, existing local Windows executable without arguments."""
    match = re.fullmatch(r'"([^"]+)"', command.strip())
    if not match:
        return None
    path = PureWindowsPath(match[1])
    if (
        path.is_absolute()
        and len(path.drive) == 2
        and path.suffix.lower() == ".exe"
        and Path(match[1]).is_file()
    ):
        return match[1]
    return None
