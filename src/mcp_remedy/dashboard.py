"""Loopback-only modular UI server with random session token and same-origin POSTs."""

from __future__ import annotations

import contextlib
import hmac
import json
import secrets
import socket
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .clients import UnsupportedOperation
from .dashboard_data import Dashboard, SessionReconnectRequired
from .dashboard_writes import WRITE_PATHS, StaleScan
from .jsonc import strict_loads

SESSION_PATHS = {
    "/api/session/connect",
    "/api/session/restart",
    "/api/session/disconnect",
    "/api/session/refresh-tools",
    "/api/session/call",
    "/api/session/resource",
    "/api/session/prompt",
    "/api/session/stderr",
    "/api/session/oauth/status",
    "/api/session/oauth/login",
    "/api/session/oauth/logout",
}
LIVE_PATHS = {"/api/probe", "/api/call", *SESSION_PATHS}
MAX_BODY = 64 * 1024
MAX_CONTROL_BODY = 1024

_MIME_TYPES = {
    ".css": "text/css",
    ".js": "text/javascript",
}


def _load_web_assets() -> tuple[str, dict[str, tuple[bytes, str]]]:
    """Load the fixed modular web bundle into memory at server startup (no runtime path lookups)."""
    root = Path(__file__).with_name("web")
    page = (root / "index.html").read_text(encoding="utf8")
    assets: dict[str, tuple[bytes, str]] = {}
    for sub in ("styles", "js", "js/components"):
        folder = root / sub
        if not folder.is_dir():
            continue
        for item in sorted(folder.iterdir()):
            if item.is_file() and item.suffix in _MIME_TYPES:
                rel = f"/static/{sub}/{item.name}"
                assets[rel] = (item.read_bytes(), _MIME_TYPES[item.suffix])
    return page, assets


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, model: Dashboard, port: int = 0):
        self.model = model
        self.token = secrets.token_urlsafe(32)
        self.page, self.assets = _load_web_assets()
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.host

    @property
    def link(self):
        return f"{self.origin}/#{self.token}"

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(5)
        return sock, address

    def server_close(self):
        with contextlib.suppress(Exception):
            self.model.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: LocalServer
    server_version = "mcp-remedy"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _forbidden(self):
        model = self.server.model
        return (
            self.client_address[0] != "127.0.0.1"
            or self.headers.get_all("Host") != [self.server.host]
            or (self.path in WRITE_PATHS and not model.allow_writes)
            or (self.path in LIVE_PATHS and not model.allow_probes)
        )

    def _reply(self, status, body: str | bytes = "", mime="text/plain", filename=None, nonce=None):
        data = body if isinstance(body, bytes) else body.encode("utf8", errors="replace")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        script = f"'nonce-{nonce}' 'self'" if nonce else "'none'"
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; connect-src 'self'; script-src {script}; style-src 'self' 'unsafe-inline'; img-src data:",
        )
        if self.close_connection:
            self.send_header("Connection", "close")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self._forbidden():
            return self._reply(403)
        if self.path == "/":
            nonce = secrets.token_urlsafe(24)
            return self._reply(
                200,
                self.server.page.replace("__NONCE__", nonce),
                "text/html",
                nonce=nonce,
            )
        asset = self.server.assets.get(self.path)
        if asset is not None:
            raw, mime = asset
            return self._reply(200, raw, mime)
        return self._reply(404)

    def _reject(self, status):
        self.close_connection = True
        self._reply(status)
        with contextlib.suppress(OSError):
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + 1.0
            remaining_bytes = 2 * MAX_BODY
            while remaining_bytes > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.connection.settimeout(min(0.25, left))
                chunk = self.rfile.read1(min(65536, remaining_bytes))
                if not chunk:
                    break
                remaining_bytes -= len(chunk)

    def do_POST(self):
        if self._forbidden():
            return self._reject(403)
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdigit()
        ):
            return self._reject(400)
        digits = lengths[0].lstrip("0") or "0"
        limit = (
            MAX_BODY
            if self.path in WRITE_PATHS or self.path in LIVE_PATHS - {"/api/probe"}
            else MAX_CONTROL_BODY
        )
        if len(digits) > len(str(limit)) or int(digits) > limit:
            return self._reject(413)
        length = int(digits)
        auth = self.headers.get_all("Authorization", [])
        if (
            self.headers.get_all("Origin") != [self.server.origin]
            or len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0], "Bearer " + self.server.token)
        ):
            return self._reject(403)
        if (
            len(self.headers.get_all("Content-Type", [])) != 1
            or self.headers.get_content_type() != "application/json"
        ):
            return self._reject(400)
        try:
            raw = self.rfile.read(length)
        except TimeoutError:
            return self._reply(408)
        if not length or len(raw) != length:
            return self._reply(400)
        model = self.server.model
        try:
            params = strict_loads(raw.decode("utf8"))
            if not isinstance(params, dict):
                return self._reply(400)
            if not model.lock.acquire(blocking=False):
                return self._reply(409)
            try:
                response = self._route(model, params)
            finally:
                model.lock.release()
            return self._reply(*response)
        except SessionReconnectRequired as exc:
            body = json.dumps(
                {
                    "error": str(exc),
                    "reason_code": exc.reason_code,
                    "reconnect_required": True,
                },
                allow_nan=False,
            )
            return self._reply(409, body, "application/json")
        except StaleScan:
            return self._reply(409)
        except (FileExistsError, UnsupportedOperation):
            return self._reply(422)
        except (ValueError, RecursionError, OverflowError):
            return self._reply(400)
        except PermissionError:
            return self._reply(403)
        except (OSError, RuntimeError):
            return self._reply(500)

    def _route(self, model: Dashboard, params: dict):
        path = self.path
        if path in WRITE_PATHS:
            if not model.allow_writes or not model.edits:
                return (403,)
            if params.get("revision") != model.revision:
                return (409,)
            if path == "/api/edit-spec":
                data = model.edits.server_spec(params.get("target"), params.get("row"))
                return (200, json.dumps(data, allow_nan=False), "application/json")
            if params.get("dry_run") is True:
                data = model.edits.preview(path, params)
            elif params.get("confirm") is True and set(params) == {
                "revision",
                "ticket",
                "confirm",
            }:
                touched = model.edits.apply(path, params["ticket"])
                model.refresh(modified_paths=touched)
                data = model.state()
            else:
                return (403,)
            return (200, json.dumps(data, allow_nan=False), "application/json")

        if path in SESSION_PATHS:
            if not model.allow_probes:
                return (403,)
            if params.get("revision") != model.revision:
                return (409,)
            if path == "/api/session/connect":
                data = model.session_connect(params, restart=False)
            elif path == "/api/session/restart":
                data = model.session_connect(params, restart=True)
            elif path == "/api/session/disconnect":
                data = model.session_disconnect(params)
            elif path == "/api/session/refresh-tools":
                data = model.session_refresh_tools(params)
            elif path == "/api/session/call":
                data = model.session_call(params)
            elif path == "/api/session/resource":
                data = model.session_resource(params)
            elif path == "/api/session/prompt":
                data = model.session_prompt(params)
            elif path == "/api/session/stderr":
                data = model.session_stderr(params)
            elif path == "/api/session/oauth/status":
                data = model.session_oauth_status(params)
            elif path == "/api/session/oauth/login":
                data = model.session_oauth_login(params)
            elif path == "/api/session/oauth/logout":
                data = model.session_oauth_logout(params)
            else:
                return (404,)
            return (200, json.dumps(data, allow_nan=False), "application/json")

        if path not in (
            "/api/state",
            "/api/refresh",
            "/api/diff",
            "/api/why-tool",
            "/api/probe",
            "/api/call",
            "/api/export/html",
            "/api/export/md",
            "/api/export/sarif",
        ):
            return (404,)
        if (
            path not in ("/api/state", "/api/refresh")
            and params.get("revision") != model.revision
        ):
            return (409,)
        if path == "/api/refresh":
            model.refresh()
        if path == "/api/why-tool":
            data = model.why_tool(params)
            return (200, json.dumps(data, allow_nan=False), "application/json")
        if path in ("/api/probe", "/api/call"):
            if params.get("confirm") is not True:
                return (403,)
            if path == "/api/call":
                data = model.call(params)
                return (200, json.dumps(data, allow_nan=False), "application/json")
            model.probe(params["revision"])
        if path.startswith("/api/export/"):
            ext = path.rsplit("/", 1)[-1]
            mime = {
                "html": "text/html",
                "md": "text/markdown",
                "sarif": "application/sarif+json",
            }[ext]
            return (200, model.export(ext), mime, "mcp-remedy." + ext)
        data = model.diff(params.get("pair")) if path == "/api/diff" else model.state()
        return (200, json.dumps(data, allow_nan=False), "application/json")


def run_dashboard(args, load):
    if not 0 <= args.port <= 65535:
        raise ValueError("--port must be between 0 and 65535.")
    if args.demo and any(
        v is not None for v in (args.file, args.workspace, args.workspace_only, args.client)
    ):
        raise ValueError("--demo cannot be combined with a configuration selection.")
    if args.allow_probes and args.demo:
        raise ValueError("Demo mode does not allow live probes.")
    if args.allow_writes and args.demo:
        raise ValueError("Demo mode does not allow writes.")
    model = Dashboard(
        load,
        demo=args.demo,
        allow_probes=args.allow_probes,
        allow_writes=args.allow_writes,
        timeout=args.timeout,
        jobs=args.jobs,
        budget=args.budget,
        policy=args.policy,
    )
    with LocalServer(model, args.port) as server:
        print(f"Local dashboard (private link, Ctrl+C to stop)\n{server.link}", flush=True)
        if not args.no_browser:
            webbrowser.open(server.link)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
