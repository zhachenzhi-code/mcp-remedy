"""Validate endpoint spellings before urllib normalizes or decodes them."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit


def _check_text(value: str) -> None:
    if (
        not value
        or re.search(r"%(?![0-9a-fA-F]{2})", value)
        or any(ch in "\\#" or ch.isspace() or not ch.isprintable() for ch in value)
    ):
        raise ValueError("Invalid HTTP endpoint characters.")


def origin(url: str, *, allow_credentials: bool = False) -> tuple[str, str, int]:
    _check_text(url)
    parts = urlsplit(url)
    authority = parts.netloc.rpartition("@")[2]
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or (not allow_credentials and parts.username is not None)
        or parts.port == 0
        or not re.fullmatch(r"(?:\[[0-9a-fA-F:.]+\]|[\w.-]+)(?::[0-9]+)?", authority)
    ):
        raise ValueError("Use an HTTP(S) endpoint with a valid authority and port.")
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def valid_http_url(url: str, *, allow_credentials: bool = False) -> bool:
    try:
        origin(url, allow_credentials=allow_credentials)
    except ValueError:
        return False
    return True


def sse_endpoint(base: str, path: str) -> str:
    _check_text(path)
    parts = urlsplit(path)
    if (parts.scheme or path.startswith("//")) and not parts.netloc:
        raise ValueError("Invalid legacy SSE endpoint authority.")
    if not parts.scheme and ":" in parts.path.partition("/")[0]:
        raise ValueError("Invalid legacy SSE endpoint path.")
    endpoint = urljoin(base, path)
    if origin(endpoint) != origin(base):
        raise ValueError("Refusing cross-origin legacy SSE endpoint")
    return endpoint
