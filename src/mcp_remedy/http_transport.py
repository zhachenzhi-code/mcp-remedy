"""Streamable HTTP and same-origin legacy HTTP+SSE transport."""

from __future__ import annotations

import contextlib
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

from .auth import explain_auth
from .endpoints import origin as _origin
from .endpoints import sse_endpoint
from .jsonc import strict_loads
from .models import ServerSpec
from .protocol import MAX_MESSAGE, remaining


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Stop before urllib parses Location or tries to drain the redirect body.
    def http_error_302(self, req, fp, code, msg, headers):
        fp.close()
        raise ValueError(f"HTTP {code}: redirects are disabled")

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _chunks(stream: Any, deadline: float) -> Iterator[bytes]:
    # read1 yields available bytes without waiting for the entire body or a newline.
    available = MAX_MESSAGE
    if getattr(stream, "length", None) is not None and stream.length > available:
        raise ValueError("HTTP response too large")
    while True:
        remaining(deadline)
        chunk = stream.read1(min(65536, available + 1))
        remaining(deadline)
        if not chunk:
            return
        available -= len(chunk)
        if available < 0:
            raise ValueError("HTTP response too large")
        yield chunk


def _lines(stream: Any, deadline: float) -> Iterator[bytes]:
    pending = bytearray()
    for chunk in _chunks(stream, deadline):
        for part in chunk.splitlines(keepends=True):
            pending.extend(part)
            if len(pending) > MAX_MESSAGE:
                raise ValueError("SSE line too large")
            if pending.endswith(b"\n"):
                yield bytes(pending)
                pending.clear()


def _events(stream: Any, deadline: float) -> Iterator[tuple[str, str]]:
    """Consume complete SSE events without waiting for a persistent connection to close."""
    data: list[str] = []
    event = "message"
    size = 0
    for line in _lines(stream, deadline):
        size += len(line)
        if size > MAX_MESSAGE:
            raise ValueError("SSE event too large")
        text = line.decode("utf-8-sig").rstrip("\r\n")
        if not text:
            if data:
                yield event, "\n".join(data)
            data.clear()
            event, size = "message", 0
            continue
        name, _, value = text.partition(":")
        if name == "event":
            event = value.removeprefix(" ")
        elif name == "data":
            data.append(value.removeprefix(" "))

    raise ValueError("SSE stream closed before the expected response.")


def _message(events: Iterator[tuple[str, str]], seq: int) -> dict:
    for kind, text in events:
        if kind != "message" or not text:
            continue
        parsed = strict_loads(text)
        if isinstance(parsed, dict) and parsed.get("id") == seq and "method" not in parsed:
            return parsed
    raise ValueError("Missing SSE response")


def _headers(spec: ServerSpec) -> dict[str, str]:
    headers = {k.lower(): v for k, v in spec.headers.items()}
    variables = spec.raw.get("env_http_headers", {})
    if not isinstance(variables, dict):
        raise TypeError("env_http_headers must be a table")
    for key, name in variables.items():
        if not isinstance(name, str) or not os.environ.get(name):
            raise ValueError(f"Missing environment variable for HTTP header {key}")
        headers[key.lower()] = os.environ[name]
    name = spec.raw.get("bearer_token_env_var")
    if name is not None:
        if not isinstance(name, str) or not os.environ.get(name):
            raise ValueError("Missing environment variable for bearer_token_env_var")
        headers["authorization"] = "Bearer " + os.environ[name]
    for reserved in (
        "host",
        "content-length",
        "transfer-encoding",
        "mcp-session-id",
        "mcp-protocol-version",
    ):
        headers.pop(reserved, None)
    for key, value in headers.items():
        if not re.fullmatch(r"[!#$%&'*+.^_~|0-9a-z-]+", key) or re.search(
            r"[\x00-\x08\x0a-\x1f\x7f]", value
        ):
            raise ValueError("Invalid HTTP header.")
    return headers


class HTTPTransport:
    version: str | None = None
    deep: bool = False

    def __init__(self, spec: ServerSpec, deadline: float):
        self.url = (spec.url or "").strip()
        self.origin = _origin(self.url)
        self.headers = _headers(spec)
        self.deadline = deadline
        self.legacy = spec.transport == "sse"
        self.opener = urllib.request.build_opener(_NoRedirect())
        self.stream = None
        self.events = None
        self.session_id = None

    def _open(self, method: str, payload: bytes | None = None):
        headers = {
            **self.headers,
            "accept": "text/event-stream"
            if method == "GET"
            else "application/json, text/event-stream",
        }
        if payload is not None:
            headers["content-type"] = "application/json"
        if self.version:
            headers["mcp-protocol-version"] = self.version
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        if _origin(self.url) != self.origin:
            raise ValueError("Refusing cross-origin HTTP request")
        req = urllib.request.Request(self.url, data=payload, headers=headers, method=method)
        try:
            timeout = remaining(self.deadline)
            return self.opener.open(
                req, timeout=min(timeout, 0.25) if method == "DELETE" else timeout
            )
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                challenges = exc.headers.get_all("WWW-Authenticate", []) if exc.headers else []
                raise ValueError(
                    explain_auth(
                        exc.code,
                        challenges,
                        supplied=any(
                            re.search("auth|key|token|cookie", k) for k in self.headers
                        ),
                        url=self.url,
                        opener=self.opener,
                        deadline=self.deadline,
                        deep=self.deep and method != "DELETE",
                    )
                ) from exc
            raise ValueError(f"HTTP {exc.code}: {exc.reason}") from exc

    def _connect_legacy(self):
        self.stream = self._open("GET")
        if self.stream.headers.get_content_type() != "text/event-stream":
            raise ValueError("Legacy SSE requires text/event-stream")
        self.events = _events(self.stream, self.deadline)
        kind, path = next(self.events)
        if kind != "endpoint" or not path.strip():
            raise ValueError("Missing legacy SSE endpoint event")
        self.url = sse_endpoint(self.url, path)

    def send(self, message: dict[str, Any]) -> Any:
        if self.legacy and self.stream is None:
            self._connect_legacy()
        seq = message.get("id")
        with self._open("POST", json.dumps(message).encode()) as response:
            if seq is None:
                return None
            if self.events is not None:
                return _message(self.events, seq)
            if seq == 1:
                session = response.headers.get("Mcp-Session-Id")
                if session is not None:
                    if not session or not all(33 <= ord(ch) <= 126 for ch in session):
                        raise ValueError("Invalid Mcp-Session-Id")
                    self.session_id = session
            mime = response.headers.get_content_type()
            if mime == "text/event-stream":
                return _message(_events(response, self.deadline), seq)
            if mime != "application/json":
                raise ValueError(f"Expected JSON or SSE, received {mime}")
            data = bytearray()
            expected = response.length
            for chunk in _chunks(response, self.deadline):
                data.extend(chunk)
            if expected is not None and len(data) != expected:
                raise ValueError("Truncated HTTP response")
            return strict_loads(data.decode("utf-8-sig"))

    def close(self):
        if self.stream is not None:
            self.stream.close()
        if self.session_id and self.version:
            # Only terminate a session allocated by this probe, never a configured session.
            with contextlib.suppress(Exception), self._open("DELETE"):
                pass
