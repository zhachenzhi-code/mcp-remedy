"""Explain bearer challenges without echoing headers or initiating authentication."""

from __future__ import annotations

import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .endpoints import origin
from .jsonc import strict_loads
from .protocol import remaining

_PARAM = re.compile(
    r'(?:^|[,\s])(resource_metadata|error)\s*=\s*(?:"([^"]*)"|([^,\s"]+))', re.IGNORECASE
)
_PREFIX = "/.well-known/oauth-protected-resource"


def _discover(url: str, metadata: str | None, opener, deadline: float) -> str:
    """Do not forward any MCP credentials, query strings or redirects to discovery."""
    import urllib.request

    if origin(url)[0] != "https":
        return ""
    endpoint = urlsplit(url)
    base = endpoint._replace(path="", query="").geturl()
    expected = endpoint._replace(query="").geturl()
    paths = [metadata] if metadata else [base + _PREFIX + endpoint.path, base + _PREFIX]
    for link in dict.fromkeys(paths):
        try:
            if origin(link) != origin(url):
                return " Cross-origin discovery skipped."
            parts = urlsplit(link)
            if (
                parts.query
                or not re.fullmatch(
                    r"/\.well-known/oauth-protected-resource(?:/[\w./~-]*)?", parts.path
                )
                or any(s in (".", "..") for s in parts.path.split("/"))
            ):
                return " Unsupported discovery URL skipped."
            request = urllib.request.Request(link, headers={"Accept": "application/json"})
            with opener.open(request, timeout=min(1, remaining(deadline))) as response:
                if response.headers.get_content_type() != "application/json":
                    continue
                raw = bytearray()
                while len(raw) <= 65536:
                    remaining(deadline)
                    chunk = response.read1(65537 - len(raw))
                    remaining(deadline)
                    if not chunk:
                        break
                    raw.extend(chunk)
                if len(raw) > 65536:
                    continue
                data = strict_loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or data.get("resource") != expected:
                return " OAuth resource identifier mismatch. Verify the endpoint."
            issuers = data.get("authorization_servers")
            if (
                isinstance(issuers, list)
                and issuers
                and all(
                    isinstance(v, str) and origin(v)[0] == "https" and not urlsplit(v).query
                    for v in issuers
                )
            ):
                return " OAuth resource metadata advertises authorization servers. Sign in through the client."
        except HTTPError as exc:
            exc.close()
        except (ValueError, TypeError, OSError, HTTPException, RecursionError):
            continue
    return " OAuth resource metadata could not be verified."


def classify_auth_failure(
    status: int,
    challenges: list[str],
    *,
    supplied: bool,
    static_header: bool = False,
    refresh_failed: bool = False,
) -> tuple[str, str]:
    """Classify an observed auth failure without assuming token expiry on unknown 403s."""
    text = ",".join(challenges)[:16384]
    bearer = bool(re.search(r"(?:^|,)\s*Bearer(?:\s|,|$)", text, re.IGNORECASE))
    params = {m[1].lower(): m[2] or m[3] for m in _PARAM.finditer(text)}
    prefix = f"HTTP {status}: "
    if refresh_failed:
        return (
            "refresh_failed",
            prefix
            + "OAuth token refresh was rejected. Run interactive login again; existing credentials were not deleted.",
        )
    if params.get("error") == "insufficient_scope":
        return (
            "insufficient_scope",
            prefix + "Token has insufficient scope. Review the required permissions.",
        )
    if params.get("error") == "invalid_token":
        if static_header:
            return (
                "static_header_rejected",
                prefix
                + "Configured static Authorization header was rejected. Verify the static key/token rather than initiating OAuth.",
            )
        return (
            "invalid_token",
            prefix + "Bearer token rejected. Check its expiry, audience and configured header.",
        )
    if status == 403:
        return (
            "forbidden_unknown",
            prefix
            + "Access denied. Check permissions and endpoint policy (HTTP 403 alone does not prove token expiration).",
        )
    if supplied:
        if static_header:
            return (
                "static_header_rejected",
                prefix
                + "Configured static credentials were rejected. Check the static header value or secret reference.",
            )
        return (
            "credentials_rejected",
            prefix
            + "Authentication failed with configured credentials. Check the header or refresh the token.",
        )
    if bearer:
        return (
            "bearer_required",
            prefix + "Bearer credentials required. Check client OAuth sign-in or token configuration.",
        )
    return (
        "auth_required",
        prefix + "Authentication required. Check the endpoint's supported credentials.",
    )


def explain_auth(
    status: int,
    challenges: list[str],
    *,
    supplied: bool,
    url: str,
    opener,
    deadline: float,
    deep: bool,
    static_header: bool = False,
) -> str:
    text = ",".join(challenges)[:16384]
    bearer = bool(re.search(r"(?:^|,)\s*Bearer(?:\s|,|$)", text, re.IGNORECASE))
    params = {m[1].lower(): m[2] or m[3] for m in _PARAM.finditer(text)}
    code, message = classify_auth_failure(
        status, challenges, supplied=supplied, static_header=static_header
    )
    if deep and bearer and code not in ("insufficient_scope", "forbidden_unknown", "static_header_rejected"):
        message += _discover(url, params.get("resource_metadata"), opener, deadline)
    return message
