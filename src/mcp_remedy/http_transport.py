"""Streamable HTTP and same-origin legacy HTTP+SSE transport."""

from __future__ import annotations

import contextlib
import json
import os
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any
from urllib.parse import urljoin, urlsplit

from .models import ServerSpec
from .protocol import MAX_MESSAGE, remaining


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never replay configured credentials at a redirected endpoint.
        return None


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.fragment
    ):
        raise ValueError("Use an HTTP(S) endpoint without userinfo or fragments.")
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def _chunks(stream: Any, deadline: float) -> Iterator[bytes]:
    # read1 yields available bytes without waiting for the entire body or a newline.
    while True:
        remaining(deadline)
        chunk = stream.read1(65536)
        remaining(deadline)
        if not chunk:
            return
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
        parsed = json.loads(text)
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
    return headers


class HTTPTransport:
    version: str | None = None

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
        req = urllib.request.Request(self.url, data=payload, headers=headers, method=method)
        try:
            timeout = remaining(self.deadline)
            return self.opener.open(
                req, timeout=min(timeout, 0.25) if method == "DELETE" else timeout
            )
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ValueError(f"HTTP {exc.code}: {exc.reason}") from exc

    def _connect_legacy(self):
        self.stream = self._open("GET")
        if self.stream.headers.get_content_type() != "text/event-stream":
            raise ValueError("Legacy SSE requires text/event-stream")
        self.events = _events(self.stream, self.deadline)
        kind, path = next(self.events)
        if kind != "endpoint" or not path.strip():
            raise ValueError("Missing legacy SSE endpoint event")
        endpoint = urljoin(self.url, path)
        if _origin(endpoint) != self.origin:
            raise ValueError("Refusing cross-origin legacy SSE endpoint")
        self.url = endpoint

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
                if len(data) > MAX_MESSAGE:
                    raise ValueError("HTTP response too large")
            if expected is not None and len(data) != expected:
                raise ValueError("Truncated HTTP response")
            return json.loads(data)

    def close(self):
        if self.stream is not None:
            self.stream.close()
        if self.session_id and self.version:
            # Only terminate a session allocated by this probe, never a configured session.
            with contextlib.suppress(Exception), self._open("DELETE"):
                pass
