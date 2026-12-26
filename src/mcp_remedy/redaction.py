"""Apply the same credential masking rules to CLI, JSON and shareable reports."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .models import ClientConfig

MASK = "***REDACTED***"
_KEY = (
    r"(?:[\w-]*?(?:api[-_]?key|access[-_]?key|token|password|passwd|secret|authorization|"
    r"cookie|private[-_]?key|signature|credentials?|database_ur[il]|connection_string)|"
    r"(?:[\w-]*[-_])?(?:sig|key|auth|pwd|bearer|pat|dsn|session))"
)
# Include suffixed keys such as SERVICE_TOKEN_2 and CLIENT_SECRET_VALUE.
_SENSITIVE = _KEY + r"(?:[-_][\w-]+)?"
SECRET_KEY = re.compile(_SENSITIVE + "$", re.IGNORECASE)
SECRET_FLAG = re.compile(r"--?" + _SENSITIVE + r"$", re.IGNORECASE)
_TOKEN = re.compile(
    r"\b(?:sk-[\w-]{12,}|gh[pousr]_\w{16,}|github_pat_\w{16,}|xox[baprs]-[\w-]{12,}|AIza[\w-]{20,})"
)
_AUTH = re.compile(r"\b((?:Bearer|Basic)\s+)[^\s,'\";<>]+", re.IGNORECASE)
_USERINFO = re.compile(r"(\b[a-z][\w+.-]*://)[^/\s?#]+@", re.IGNORECASE)
_QUERY = re.compile(r"([?&][^?&=\s#]+?=)[^&#\s'\"<>]+")
_ASSIGNMENT = re.compile(
    r"(\b"
    + _SENSITIVE
    + r"""["']?\s*[:=]\s*|--?"""
    + _SENSITIVE
    + r"""\s+)(?:"[^"]*"|'[^']*'|(?:(?:Bearer|Basic)\s+)?[^\s,;'"}]+)""",
    re.IGNORECASE,
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1a\x1c-\x1f\x7f-\x9f]")


def tool_error_message(exc: Exception) -> str:
    """Exception messages can contain unlabeled credentials, even in paths."""
    if isinstance(exc, (ValueError, OSError)):
        return "Check the workspace or configuration paths and syntax."
    return f"Tool failed. Private error details: {MASK}"


def redact_secrets(text: str) -> str:
    text = _CONTROL.sub("", text)
    text = re.sub(r"\x1b(?!\[[0-9;]*m)", "", text)
    text = _USERINFO.sub(r"\1" + MASK + "@", text)
    text = _QUERY.sub(r"\1" + MASK, text)
    text = _AUTH.sub(r"\1" + MASK, text)
    text = _ASSIGNMENT.sub(r"\1" + MASK, text)
    return _TOKEN.sub(MASK, text)


def protected_values(configs: list[ClientConfig]) -> tuple[str, ...]:
    values: set[str] = set()
    for cfg in configs:
        for spec in cfg.servers.values():
            for key, value in spec.env.items():
                if SECRET_KEY.search(key):
                    values.add(value)
            for key, value in spec.headers.items():
                if SECRET_KEY.search(key):
                    values.add(value)
                    if value.lower().startswith(("bearer ", "basic ")):
                        values.add(value.split(" ", 1)[1])
            if spec.url:
                try:
                    parsed = urlsplit(spec.url)
                    values.update(v for _, v in parse_qsl(parsed.query))
                    if parsed.password:
                        values.add(parsed.password)
                except ValueError:
                    pass
            for idx, arg in enumerate(spec.args):
                key, sep, value = arg.partition("=")
                if SECRET_FLAG.fullmatch(key):
                    if sep:
                        values.add(value)
                    elif idx + 1 < len(spec.args):
                        values.add(spec.args[idx + 1])
            refs = spec.raw.get("env_http_headers")
            names = list(refs.values()) if isinstance(refs, dict) else []
            names.append(spec.raw.get("bearer_token_env_var"))
            for name in names:
                if isinstance(name, str) and name:
                    values.add(os.environ.get(name, ""))
    # Avoid replacing single letters or digits throughout diagnostic text.
    return tuple(sorted((v for v in values if len(v) >= 4), key=len, reverse=True))


def scrub(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Walk values before JSON encoding so masking cannot corrupt the JSON envelope."""
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, MASK)
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        result = []
        for i, item in enumerate(value):
            if i and isinstance(value[i - 1], str) and SECRET_FLAG.fullmatch(value[i - 1]):
                result.append(MASK)
            elif (
                isinstance(item, str)
                and "=" in item
                and SECRET_FLAG.fullmatch(item.partition("=")[0])
            ):
                result.append(item.partition("=")[0] + "=" + MASK)
            else:
                result.append(scrub(item, secrets))
        return result
    return value
