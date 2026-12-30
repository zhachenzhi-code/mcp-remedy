"""Phase 2 tests: persistent SessionPool, resources/prompts, OAuth 2.1 PKCE, and RemedyService."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp_remedy.cli import main
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.mcp_server import Session as McpServeSession
from mcp_remedy.protocol import MCP_PROTOCOL_VERSION
from mcp_remedy.service import RemedyService
from mcp_remedy.sessions import (
    OAuthTokenStore,
    SessionPool,
    authorize_oauth,
    discover_oauth_metadata,
)

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())


class Phase2SessionAndProtocolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg_path = self.root / "mcp.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "stateful": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"FAKE_TOKEN": "top-secret-token-999"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )

    def cli(self, *args, status=0, text=False):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main([*map(str, args), *(() if text else ("--json",))])
        raw = out.getvalue()
        self.assertEqual(rc, status, raw)
        return raw if text else json.loads(raw)

    def test_session_pool_reuses_warm_process_and_restarts_cleanly(self):
        cfg = load_custom_config(self.cfg_path)
        pool = SessionPool(max_sessions=2, idle_ttl=60.0)
        self.addCleanup(pool.close_all)

        sess1 = pool.acquire(cfg, "stateful", timeout=10.0)
        r1 = sess1.call_tool("session_info", {})
        r2 = sess1.call_tool("session_info", {})
        sess2 = pool.acquire(cfg, "stateful", timeout=10.0)
        self.assertIs(sess1, sess2)
        r3 = sess2.call_tool("session_info", {})

        pid1 = r1["structuredContent"]["pid"]
        self.assertEqual(r2["structuredContent"]["pid"], pid1)
        self.assertEqual(r3["structuredContent"]["pid"], pid1)
        self.assertEqual(
            [
                r1["structuredContent"]["calls"],
                r2["structuredContent"]["calls"],
                r3["structuredContent"]["calls"],
            ],
            [1, 2, 3],
        )
        self.assertGreaterEqual(sess1.ping(), 0.0)
        self.assertEqual(len(pool.status()), 1)
        self.assertEqual(pool.status()[0]["call_count"], 3)

        # Restart spawns a new process PID and closes the old one
        restarted = pool.restart(cfg, "stateful", timeout=10.0)
        self.assertIsNot(restarted, sess1)
        self.assertFalse(sess1.is_alive())
        r4 = restarted.call_tool("session_info", {})
        self.assertEqual(r4["structuredContent"]["calls"], 1)

        # Invalidate closes and removes all sessions for that config path
        self.assertEqual(pool.invalidate_path(str(cfg.path)), 1)
        self.assertFalse(restarted.is_alive())
        self.assertEqual(pool.status(), [])

    def test_session_pool_reaps_idle_sessions(self):
        cfg = load_custom_config(self.cfg_path)
        pool = SessionPool(max_sessions=4, idle_ttl=1.0)
        self.addCleanup(pool.close_all)

        sess = pool.acquire(cfg, "stateful", timeout=10.0)
        sess.last_used_at = time.monotonic() - 5.0
        reaped = pool.reap_idle()
        self.assertEqual(reaped, 1)
        self.assertFalse(sess.is_alive())

    def test_resources_and_prompts_via_session_and_cli(self):
        # CLI resource list + read (text & binary blob) with secret redaction
        listed = self.cli("resource", "--client", self.cfg_path, "--server", "stateful")
        self.assertEqual(len(listed["resources"]), 2)
        self.assertEqual(listed["resources"][0]["uri"], "memory://private/first")

        read_text = self.cli(
            "resource",
            "--client",
            self.cfg_path,
            "--server",
            "stateful",
            "--uri",
            "memory://private/first",
        )
        self.assertFalse(read_text["isError"])
        self.assertNotIn("top-secret-token-999", json.dumps(read_text))
        self.assertIn("REDACTED", read_text["contents"][0]["text"])

        read_blob = self.cli(
            "resource",
            "--client",
            self.cfg_path,
            "--server",
            "stateful",
            "--uri",
            "memory://private/blob",
        )
        self.assertEqual(read_blob["contents"][0]["blob_bytes"], 3)
        self.assertNotIn("QUJD", json.dumps(read_blob))

        # CLI prompt list + get + unknown prompt suggestion
        prompts = self.cli("prompt", "--client", self.cfg_path, "--server", "stateful")
        self.assertEqual([p["name"] for p in prompts["prompts"]], ["first", "second"])

        got = self.cli(
            "prompt",
            "--client",
            self.cfg_path,
            "--server",
            "stateful",
            "--name",
            "first",
            "--args",
            '{"topic":"architecture"}',
        )
        self.assertFalse(got["isError"])
        self.assertIn("Topic=architecture", got["messages"][0]["content"]["text"])
        self.assertNotIn("top-secret-token-999", json.dumps(got))

        bad = self.cli(
            "prompt",
            "--client",
            self.cfg_path,
            "--server",
            "stateful",
            "--name",
            "frist",
            status=2,
        )
        self.assertIn("first", bad["suggestions"])

    def test_serve_plan_tools_and_gated_writes(self):
        # Default serve mode: read-only + plan-only tools, apply_edit NOT exposed
        ro_session = McpServeSession(allow_writes=False)
        ro_session.version = MCP_PROTOCOL_VERSION
        ro_session.ready = True
        self.addCleanup(ro_session.service.close)

        tools_list = ro_session.respond(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )["result"]["tools"]
        names = {t["name"] for t in tools_list}
        self.assertIn("plan_edit", names)
        self.assertIn("plan_fix", names)
        self.assertIn("plan_sync", names)
        self.assertIn("inspect_client_capabilities", names)
        self.assertIn("snapshot_schema", names)
        self.assertNotIn("apply_edit", names)

        # Calling apply_edit in read-only mode fails with Invalid params / Unknown tool
        denied = ro_session.respond(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "apply_edit",
                    "arguments": {
                        "target": str(self.cfg_path),
                        "server": "stateful",
                        "patch": {"add_args": ["--x"]},
                        "expected_revision": "abc",
                        "confirm": True,
                    },
                },
            }
        )
        self.assertIn("error", denied)

        # plan_edit previews cleanly without modifying disk
        before = self.cfg_path.read_bytes()
        plan_resp = ro_session.respond(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "plan_edit",
                    "arguments": {
                        "target": str(self.cfg_path),
                        "server": "stateful",
                        "patch": {"add_args": ["--checked"]},
                    },
                },
            }
        )["result"]["structuredContent"]
        self.assertTrue(plan_resp["changed"])
        self.assertTrue(plan_resp["dry_run"])
        self.assertIn("mcp-remedy edit stateful", plan_resp["cli_command"])
        self.assertEqual(self.cfg_path.read_bytes(), before)

        # allow_writes=True exposes apply_edit, requires confirm=True + matching revision
        rw_session = McpServeSession(allow_writes=True)
        rw_session.version = MCP_PROTOCOL_VERSION
        rw_session.ready = True
        self.addCleanup(rw_session.service.close)

        # confirm=False rejected
        rejected = rw_session.respond(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "apply_edit",
                    "arguments": {
                        "target": str(self.cfg_path),
                        "server": "stateful",
                        "patch": {"add_args": ["--checked"]},
                        "expected_revision": plan_resp["revision"],
                        "confirm": False,
                    },
                },
            }
        )["result"]
        self.assertTrue(rejected["isError"])
        self.assertEqual(self.cfg_path.read_bytes(), before)

        # confirm=True + matching revision succeeds with backup
        applied = rw_session.respond(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "apply_edit",
                    "arguments": {
                        "target": str(self.cfg_path),
                        "server": "stateful",
                        "patch": {"add_args": ["--checked"]},
                        "expected_revision": plan_resp["revision"],
                        "confirm": True,
                    },
                },
            }
        )["result"]["structuredContent"]
        self.assertTrue(applied["changed"])
        self.assertTrue(Path(applied["backup"]).is_file())
        self.assertIn("--checked", load_custom_config(self.cfg_path).servers["stateful"].args)


class Phase2OAuthFlowTests(unittest.TestCase):
    """End-to-end OAuth 2.1 + PKCE S256 + DCR + loopback callback + protected MCP HTTP server."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

        state = {
            "client_id": "dyn-client-1",
            "expected_challenge": None,
            "issued_code": "auth-code-xyz",
            "valid_tokens": {"access-tok-1"},
            "refresh_count": 0,
        }
        self.oauth_state = state

        class MockOAuthAndMCPHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send_json(self, code: int, data: dict, headers: dict | None = None):
                body = json.dumps(data).encode("utf8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                base = f"http://127.0.0.1:{self.server.server_port}"
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path in (
                    "/.well-known/oauth-protected-resource/mcp",
                    "/.well-known/oauth-protected-resource",
                ):
                    return self._send_json(
                        200,
                        {
                            "resource": f"{base}/mcp",
                            "authorization_servers": [base],
                            "scopes_supported": ["mcp:read"],
                        },
                    )
                if parsed.path == "/.well-known/oauth-authorization-server":
                    return self._send_json(
                        200,
                        {
                            "issuer": base,
                            "authorization_endpoint": f"{base}/authorize",
                            "token_endpoint": f"{base}/token",
                            "registration_endpoint": f"{base}/register",
                            "code_challenge_methods_supported": ["S256"],
                        },
                    )
                if parsed.path == "/authorize":
                    q = urllib.parse.parse_qs(parsed.query)
                    state["expected_challenge"] = q["code_challenge"][0]
                    redirect = q["redirect_uri"][0]
                    callback = (
                        f"{redirect}?code={state['issued_code']}&state={q['state'][0]}"
                    )
                    self.send_response(302)
                    self.send_header("Location", callback)
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf8")
                if self.path == "/register":
                    return self._send_json(201, {"client_id": state["client_id"]})
                if self.path == "/token":
                    form = urllib.parse.parse_qs(raw)
                    grant = form["grant_type"][0]
                    if grant == "authorization_code":
                        verifier = form["code_verifier"][0]
                        digest = hashlib.sha256(verifier.encode("ascii")).digest()
                        challenge = (
                            base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                        )
                        if challenge != state["expected_challenge"]:
                            return self._send_json(400, {"error": "invalid_grant"})
                        return self._send_json(
                            200,
                            {
                                "access_token": "access-tok-1",
                                "token_type": "Bearer",
                                "refresh_token": "refresh-tok-1",
                                "expires_in": 3600,
                                "scope": "mcp:read",
                            },
                        )
                    if grant == "refresh_token" and form["refresh_token"][0] == "refresh-tok-1":
                        state["refresh_count"] += 1
                        new_tok = f"access-tok-refreshed-{state['refresh_count']}"
                        state["valid_tokens"].add(new_tok)
                        return self._send_json(
                            200,
                            {
                                "access_token": new_tok,
                                "token_type": "Bearer",
                                "expires_in": 3600,
                            },
                        )
                    return self._send_json(400, {"error": "unsupported_grant_type"})
                if self.path == "/mcp":
                    auth = self.headers.get("Authorization", "")
                    token = auth.removeprefix("Bearer ")
                    if token not in state["valid_tokens"]:
                        return self._send_json(
                            401,
                            {"error": "unauthorized"},
                            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
                        )
                    msg = json.loads(raw)
                    method = msg.get("method")
                    seq = msg.get("id")
                    if seq is None:
                        self.send_response(202)
                        self.end_headers()
                        return
                    if method == "initialize":
                        return self._send_json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": seq,
                                "result": {
                                    "protocolVersion": MCP_PROTOCOL_VERSION,
                                    "capabilities": {"tools": {}},
                                    "serverInfo": {"name": "oauth-mcp", "version": "1.0"},
                                },
                            },
                        )
                    if method == "tools/list":
                        return self._send_json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": seq,
                                "result": {
                                    "tools": [
                                        {
                                            "name": "whoami",
                                            "description": "Protected tool",
                                            "inputSchema": {"type": "object"},
                                        }
                                    ]
                                },
                            },
                        )
                    if method == "tools/call":
                        return self._send_json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": seq,
                                "result": {
                                    "content": [{"type": "text", "text": "authenticated-ok"}],
                                    "isError": False,
                                },
                            },
                        )
                self.send_response(404)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockOAuthAndMCPHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.mcp_url = f"http://127.0.0.1:{self.server.server_port}/mcp"

    def test_oauth_pkce_login_memory_store_and_refresh(self):
        meta = discover_oauth_metadata(self.mcp_url, allow_loopback_http=True)
        self.assertEqual(meta.resource, self.mcp_url)
        self.assertIsNotNone(meta.registration_endpoint)

        def simulated_browser(auth_url: str):
            # Simulate user approving in browser and following 302 to loopback callback
            urllib.request.urlopen(auth_url, timeout=5).read()

        token = authorize_oauth(
            self.mcp_url,
            open_browser=simulated_browser,
            timeout=10.0,
            allow_loopback_http=True,
        )
        self.assertEqual(token.access_token, "access-tok-1")
        self.assertEqual(token.refresh_token, "refresh-tok-1")
        self.assertNotIn("access-tok-1", json.dumps(token.public_summary()))

        # Store token in memory only and call protected MCP server without putting token on disk
        cfg_file = self.root / "remote.json"
        cfg_file.write_text(
            json.dumps({"mcpServers": {"remote": {"url": self.mcp_url}}}), encoding="utf8"
        )
        before_disk = cfg_file.read_bytes()
        store = OAuthTokenStore()
        store.put(self.mcp_url, token)

        service = RemedyService(oauth=store)
        self.addCleanup(service.close)
        cfg = load_custom_config(cfg_file)
        res = service.call_tool(cfg, "remote", "whoami", {}, persistent=True, timeout=10.0)
        self.assertFalse(res["isError"])
        self.assertEqual(res["content"][0]["text"], "authenticated-ok")
        self.assertEqual(cfg_file.read_bytes(), before_disk)
        self.assertNotIn("access-tok-1", cfg_file.read_text(encoding="utf8"))

        # Expired token automatically refreshes via refresh_token
        expired = token.__class__(**{**token.__dict__, "expires_at": time.time() - 60})
        store.put(self.mcp_url, expired)
        header = store.header_for(self.mcp_url, allow_loopback_http=True)
        self.assertEqual(header, {"Authorization": "Bearer access-tok-refreshed-1"})
        self.assertEqual(self.oauth_state["refresh_count"], 1)
