"""Loopback-only UI with a random session capability and same-origin POSTs."""

from __future__ import annotations

import hmac
import json
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .dashboard_data import Dashboard
from .jsonc import strict_loads


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, model: Dashboard, port: int = 0):
        self.model = model
        self.token = secrets.token_urlsafe(32)
        self.page = Path(__file__).with_name("dashboard.html").read_text(encoding="utf8")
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


class Handler(BaseHTTPRequestHandler):
    server: LocalServer
    server_version = "mcp-remedy"
    sys_version = ""

    def log_message(self, *args):
        # No request paths, headers, credentials or untrusted terminal sequences in logs.
        pass

    def _reply(self, status, body="", mime="text/plain", filename=None, nonce=None):
        data = body.encode("utf8", errors="replace")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        script = f"'nonce-{nonce}'" if nonce else "'none'"
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; connect-src 'self'; script-src {script}; style-src 'unsafe-inline'; img-src data:",
        )
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get_all("Host") != [self.server.host]:
            return self._reply(403)
        if self.path != "/":
            return self._reply(404)
        nonce = secrets.token_urlsafe(24)
        self._reply(200, self.server.page.replace("__NONCE__", nonce), "text/html", nonce=nonce)

    def do_POST(self):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
            return self._reply(400)
        try:
            length = int(lengths[0])
        except ValueError:
            return self._reply(400)
        if length <= 0 or length > 8192:
            return self._reply(413)
        # Drain short request bodies before closing. On Windows an unread body
        # can reset the TCP connection before the browser sees a rejection.
        raw = self.rfile.read(length)
        if length > 1024:
            return self._reply(413)
        auth = self.headers.get_all("Authorization", [])
        if (
            self.headers.get_all("Host") != [self.server.host]
            or self.headers.get_all("Origin") != [self.server.origin]
            or len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0], "Bearer " + self.server.token)
        ):
            return self._reply(403)
        if self.headers.get_content_type() != "application/json":
            return self._reply(400)
        model = self.server.model
        try:
            params = strict_loads(raw.decode("utf8"))
            if not isinstance(params, dict):
                return self._reply(400)
            if not model.lock.acquire(blocking=False):
                return self._reply(409)
            try:
                return self._route(model, params)
            finally:
                model.lock.release()
        except (ValueError, RecursionError, OverflowError):
            return self._reply(400)
        except PermissionError:
            return self._reply(403)
        except (OSError, RuntimeError):
            return self._reply(500)

    def _route(self, model, params):
        path = self.path
        if path not in (
            "/api/state",
            "/api/refresh",
            "/api/diff",
            "/api/probe",
            "/api/export/html",
            "/api/export/md",
            "/api/export/sarif",
        ):
            return self._reply(404)
        if (
            path not in ("/api/state", "/api/refresh")
            and params.get("revision") != model.revision
        ):
            return self._reply(409)
        if path == "/api/refresh":
            model.refresh()
        if path == "/api/probe":
            if params.get("confirm") is not True:
                return self._reply(403)
            model.probe(params["revision"])
        if path.startswith("/api/export/"):
            ext = path.rsplit("/", 1)[-1]
            mime = {
                "html": "text/html",
                "md": "text/markdown",
                "sarif": "application/sarif+json",
            }[ext]
            return self._reply(200, model.export(ext), mime, "mcp-remedy." + ext)
        data = model.diff(params.get("pair")) if path == "/api/diff" else model.state()
        self._reply(200, json.dumps(data, allow_nan=False), "application/json")


def run_dashboard(args, load):
    if not 0 <= args.port <= 65535:
        raise ValueError("--port must be between 0 and 65535.")
    if args.demo and any(
        v is not None for v in (args.file, args.workspace, args.workspace_only, args.client)
    ):
        raise ValueError("--demo cannot be combined with a configuration selection.")
    if args.allow_probes and args.demo:
        raise ValueError("Demo mode does not allow live probes.")
    model = Dashboard(
        load,
        demo=args.demo,
        allow_probes=args.allow_probes,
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
