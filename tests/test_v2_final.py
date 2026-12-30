"""Final v2.0 regression suite: MCP 2026-07-28 dual-stack, OAuth CLI/Web, /api/create, targeted invalidation."""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import main
from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.handshake import probe_configs
from mcp_remedy.mcp_server import Session as McpServeSession
from mcp_remedy.protocol import (
    LEGACY_PROTOCOL_VERSION,
    MCP_PROTOCOL_VERSION,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
)
from mcp_remedy.sessions import SessionPool, authorize_oauth, discover_oauth_metadata

try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())
ROOT = Path(__file__).resolve().parents[1]


def _post(server: LocalServer, path: str, body: dict) -> tuple[int, dict | str]:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=15)
    raw = json.dumps(body).encode("utf8")
    conn.request(
        "POST",
        path,
        body=raw,
        headers={
            "Host": server.host,
            "Origin": server.origin,
            "Authorization": "Bearer " + server.token,
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        },
    )
    resp = conn.getresponse()
    data = resp.read().decode("utf8")
    conn.close()
    if resp.getheader("Content-Type", "").startswith("application/json"):
        return resp.status, json.loads(data)
    return resp.status, data


class Stateless2026ProtocolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg_path = self.root / "stateless.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "v2026": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateless-2026"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )

    def test_probe_stateless_2026_stdio_server(self):
        cfg = load_custom_config(self.cfg_path)
        probes = probe_configs([cfg], server=None, timeout=10.0, jobs=1, deep=True)
        self.assertEqual(len(probes), 1)
        p = probes[0]
        self.assertTrue(p.ok, p.error)
        self.assertEqual(p.protocol_version, MCP_PROTOCOL_VERSION)
        self.assertEqual(p.server_name_reported, "stateless-mcp")
        self.assertEqual(p.tool_count, 2)
        self.assertEqual(p.resource_count, 1)
        self.assertEqual(p.prompt_count, 1)
        self.assertIsNotNone(p.ping_ms)

    def test_session_stateless_2026_and_mrtr_input_required(self):
        cfg = load_custom_config(self.cfg_path)
        pool = SessionPool()
        self.addCleanup(pool.close_all)

        sess = pool.acquire(cfg, "v2026", timeout=10.0)
        self.assertTrue(sess.stateless)
        self.assertEqual(sess.protocol_version, MCP_PROTOCOL_VERSION)
        self.assertTrue(sess.summary()["stateless"])

        echo = sess.call_tool("echo", {"text": "hello-2026"})
        self.assertFalse(echo["isError"])
        self.assertEqual(echo["resultType"], "complete")
        self.assertIn("hello-2026", echo["content"][0]["text"])

        mrtr = sess.call_tool("ask_more", {})
        self.assertFalse(mrtr["isError"])
        self.assertEqual(mrtr["resultType"], "input_required")
        self.assertIn("elicitation", mrtr)
        self.assertEqual(mrtr["inputSchema"]["required"], ["reason"])

        res = sess.read_resource("mcp://stateless/spec")
        self.assertIn("stateless-ok", res["contents"][0]["text"])
        prompt = sess.get_prompt("greet", {"topic": "mcp"})
        self.assertIn("Topic=mcp", prompt["messages"][0]["content"]["text"])

    def test_http_stateless_2026_headers_and_no_session_id(self):
        captured: list[tuple[str, dict[str, str]]] = []

        class StatelessHttpHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                msg = json.loads(self.rfile.read(length).decode("utf8"))
                method = msg.get("method", "")
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                captured.append((method, hdrs))
                seq = msg.get("id")
                if method == "initialize":
                    body = {
                        "jsonrpc": "2.0",
                        "id": seq,
                        "error": {"code": -32601, "message": "Use server/discover"},
                    }
                elif method == "server/discover":
                    body = {
                        "jsonrpc": "2.0",
                        "id": seq,
                        "result": {
                            "resultType": "complete",
                            "supportedVersions": [MCP_PROTOCOL_VERSION],
                            "capabilities": {"tools": {}},
                            "_meta": {
                                "io.modelcontextprotocol/serverInfo": {
                                    "name": "http-2026",
                                    "version": "2.0",
                                }
                            },
                        },
                    }
                elif method == "tools/list":
                    body = {
                        "jsonrpc": "2.0",
                        "id": seq,
                        "result": {
                            "tools": [
                                {
                                    "name": "ping_tool",
                                    "description": "Echo",
                                    "inputSchema": {"type": "object"},
                                }
                            ]
                        },
                    }
                elif method == "tools/call":
                    body = {
                        "jsonrpc": "2.0",
                        "id": seq,
                        "result": {
                            "resultType": "complete",
                            "content": [{"type": "text", "text": "http-ok"}],
                            "isError": False,
                        },
                    }
                else:
                    body = {
                        "jsonrpc": "2.0",
                        "id": seq,
                        "error": {"code": -32601, "message": "Unknown"},
                    }
                raw = json.dumps(body).encode("utf8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "should-be-ignored-in-stateless")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), StatelessHttpHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        http_cfg = self.root / "http2026.json"
        http_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "remote": {"url": f"http://127.0.0.1:{srv.server_port}/mcp"}
                    }
                }
            ),
            encoding="utf8",
        )
        pool = SessionPool()
        self.addCleanup(pool.close_all)
        sess = pool.acquire(load_custom_config(http_cfg), "remote", timeout=10.0)
        self.assertTrue(sess.stateless)
        res = sess.call_tool("ping_tool", {})
        self.assertEqual(res["content"][0]["text"], "http-ok")

        by_method = {m: h for m, h in captured}
        call_hdrs = by_method["tools/call"]
        self.assertEqual(call_hdrs.get("mcp-protocol-version"), MCP_PROTOCOL_VERSION)
        self.assertEqual(call_hdrs.get("mcp-method"), "tools/call")
        self.assertEqual(call_hdrs.get("mcp-name"), "ping_tool")
        self.assertNotIn("mcp-session-id", call_hdrs)

    def test_mcp_serve_dual_stack_2026_and_legacy(self):
        # 1) Pure 2026-07-28 stateless client: server/discover + direct tools/list + tools/call
        s2026 = McpServeSession()
        self.addCleanup(s2026.service.close)
        disc = s2026.respond(
            {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
        )["result"]
        self.assertEqual(disc["resultType"], "complete")
        self.assertIn(MCP_PROTOCOL_VERSION, disc["supportedVersions"])
        self.assertIn("tools", disc["capabilities"])

        meta_2026 = {
            META_PROTOCOL_VERSION: MCP_PROTOCOL_VERSION,
            META_CLIENT_INFO: {"name": "test-client", "version": "1.0"},
        }
        listed = s2026.respond(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": meta_2026},
            }
        )
        self.assertIn("result", listed)
        self.assertGreaterEqual(len(listed["result"]["tools"]), 12)

        called = s2026.respond(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "_meta": meta_2026,
                    "name": "list_rules",
                    "arguments": {},
                },
            }
        )["result"]
        self.assertEqual(called["resultType"], "complete")
        self.assertFalse(called["isError"])

        # Unknown _meta version returns -32022
        bad_ver = s2026.respond(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/list",
                "params": {"_meta": {META_PROTOCOL_VERSION: "2099-01-01"}},
            }
        )
        self.assertEqual(bad_ver["error"]["code"], -32022)

        # 2) Legacy 2025-11-25 stateful initialize still works cleanly
        legacy = McpServeSession()
        self.addCleanup(legacy.service.close)
        init = legacy.respond(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": LEGACY_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "legacy-client", "version": "1.0"},
                },
            }
        )
        self.assertEqual(init["result"]["protocolVersion"], LEGACY_PROTOCOL_VERSION)
        legacy.respond({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = legacy.respond(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        self.assertIn("tools", tools["result"])


class OAuthEntrypointsAndDashboardV2Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

        oauth_state = {
            "expected_challenge": None,
            "valid_tokens": {"secret-oauth-tok-888"},
        }
        self.oauth_state = oauth_state

        class MockOAuthServer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, code: int, data: dict):
                raw = json.dumps(data).encode("utf8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                base = f"http://127.0.0.1:{self.server.server_port}"
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path.startswith("/.well-known/oauth-protected-resource"):
                    return self._json(
                        200,
                        {
                            "resource": f"{base}/mcp",
                            "authorization_servers": [base],
                            "scopes_supported": ["mcp:read"],
                        },
                    )
                if parsed.path == "/.well-known/oauth-authorization-server":
                    return self._json(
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
                    oauth_state["expected_challenge"] = q["code_challenge"][0]
                    cb = f"{q['redirect_uri'][0]}?code=code-ok&state={q['state'][0]}"
                    self.send_response(302)
                    self.send_header("Location", cb)
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf8")
                if self.path == "/register":
                    return self._json(201, {"client_id": "cli-dyn-1"})
                if self.path == "/token":
                    form = urllib.parse.parse_qs(raw)
                    verifier = form["code_verifier"][0]
                    digest = hashlib.sha256(verifier.encode("ascii")).digest()
                    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                    if challenge != oauth_state["expected_challenge"]:
                        return self._json(400, {"error": "invalid_grant"})
                    return self._json(
                        200,
                        {
                            "access_token": "secret-oauth-tok-888",
                            "token_type": "Bearer",
                            "expires_in": 3600,
                            "scope": "mcp:read",
                        },
                    )
                if self.path == "/mcp":
                    auth = self.headers.get("Authorization", "")
                    if auth != "Bearer secret-oauth-tok-888":
                        return self._json(401, {"error": "unauthorized"})
                    msg = json.loads(raw)
                    method = msg.get("method")
                    seq = msg.get("id")
                    if seq is None:
                        self.send_response(202)
                        self.end_headers()
                        return
                    if method == "initialize":
                        return self._json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": seq,
                                "result": {
                                    "protocolVersion": LEGACY_PROTOCOL_VERSION,
                                    "capabilities": {"tools": {}},
                                    "serverInfo": {"name": "oauth-srv", "version": "1.0"},
                                },
                            },
                        )
                    if method == "tools/list":
                        return self._json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": seq,
                                "result": {
                                    "tools": [
                                        {
                                            "name": "whoami",
                                            "description": "Protected",
                                            "inputSchema": {"type": "object"},
                                        }
                                    ]
                                },
                            },
                        )
                self.send_response(404)
                self.end_headers()

        self.oauth_server = ThreadingHTTPServer(("127.0.0.1", 0), MockOAuthServer)
        threading.Thread(target=self.oauth_server.serve_forever, daemon=True).start()
        self.addCleanup(self.oauth_server.server_close)
        self.addCleanup(self.oauth_server.shutdown)
        self.mcp_url = f"http://127.0.0.1:{self.oauth_server.server_port}/mcp"

    def test_cli_auth_discover_and_login_probe(self):
        cfg_file = self.root / "remote.json"
        cfg_file.write_text(
            json.dumps({"mcpServers": {"remote": {"url": self.mcp_url}}}), encoding="utf8"
        )
        before_disk = cfg_file.read_bytes()

        def fake_discover(url, **kw):
            return discover_oauth_metadata(url, allow_loopback_http=True, **kw)

        def fake_authorize(url, **kw):
            return authorize_oauth(
                url,
                open_browser=lambda u: urllib.request.urlopen(u, timeout=5).read(),
                allow_loopback_http=True,
                **kw,
            )

        with (
            patch("mcp_remedy.commands.auth.discover_oauth_metadata", side_effect=fake_discover),
            patch("mcp_remedy.commands.auth.authorize_oauth", side_effect=fake_authorize),
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["auth", "discover", "--url", self.mcp_url, "--json"])
            self.assertEqual(rc, 0, buf.getvalue())
            disc = json.loads(buf.getvalue())
            self.assertEqual(disc["action"], "discover")
            self.assertEqual(disc["resource"], self.mcp_url)

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = main(
                    [
                        "auth",
                        "login",
                        "--client",
                        str(cfg_file),
                        "--server",
                        "remote",
                        "--probe",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0, buf2.getvalue())
            raw_out = buf2.getvalue()
            self.assertNotIn("secret-oauth-tok-888", raw_out)
            login = json.loads(raw_out)
            self.assertTrue(login["authenticated"])
            self.assertTrue(login["stored_in_memory_only"])
            self.assertTrue(login["probe"]["ok"])
            self.assertEqual(login["probe"]["tool_count"], 1)
            self.assertEqual(cfg_file.read_bytes(), before_disk)

            if Draft202012Validator is not None:
                doc = json.loads(
                    (ROOT / "src/mcp_remedy/contracts/outputs.json").read_bytes()
                )
                schema = {"$defs": doc["$defs"], "$ref": "#/$defs/auth"}
                Draft202012Validator(schema).validate(disc)
                Draft202012Validator(schema).validate(login)

    def test_dashboard_create_oauth_and_targeted_invalidation(self):
        cfg_a = self.root / "client_a.json"
        cfg_b = self.root / "client_b.json"
        cfg_a.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "warm": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        cfg_b.write_text(
            json.dumps({"mcpServers": {"remote": {"url": self.mcp_url}}}),
            encoding="utf8",
        )

        model = Dashboard(
            lambda: [load_custom_config(cfg_a), load_custom_config(cfg_b)],
            allow_writes=True,
            allow_probes=True,
        )
        srv = LocalServer(model)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        st_code, state = _post(srv, "/api/state", {})
        self.assertEqual(st_code, 200)
        rev = state["revision"]
        self.assertEqual(state["transports"][0]["warm"], "stdio")
        self.assertEqual(state["transports"][1]["remote"], "http")

        # 1) Connect warm session on client_a and verify PID & call #1
        c_code, connected = _post(
            srv,
            "/api/session/connect",
            {"revision": rev, "confirm": True, "config_index": 0, "server_name": "warm"},
        )
        self.assertEqual(c_code, 200)
        self.assertTrue(connected["session"]["alive"])
        r1_code, r1 = _post(
            srv,
            "/api/session/call",
            {
                "revision": rev,
                "confirm": True,
                "config_index": 0,
                "server_name": "warm",
                "tool_name": "session_info",
                "arguments": {},
            },
        )
        self.assertEqual(r1_code, 200)
        pid_before = r1["structuredContent"]["pid"]
        self.assertEqual(r1["structuredContent"]["calls"], 1)

        # 2) Create custom server on client_b -> client_a's warm session MUST stay alive!
        p_code, preview = _post(
            srv,
            "/api/create",
            {
                "revision": rev,
                "dry_run": True,
                "target": 1,
                "name": "custom_srv",
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-V"],
                "env": {"MY_SECRET": "top-secret-create-val"},
            },
        )
        self.assertEqual(p_code, 200)
        self.assertTrue(preview["ticket"])
        self.assertNotIn("top-secret-create-val", json.dumps(preview))

        a_code, new_state = _post(
            srv,
            "/api/create",
            {"revision": rev, "confirm": True, "ticket": preview["ticket"]},
        )
        self.assertEqual(a_code, 200)
        rev = new_state["revision"]
        self.assertIn("custom_srv", load_custom_config(cfg_b).servers)
        # Warm session on client_a survived edit to client_b!
        self.assertEqual(len(new_state["sessions"]), 1)
        self.assertEqual(new_state["sessions"][0]["server"], "warm")

        r2_code, r2 = _post(
            srv,
            "/api/session/call",
            {
                "revision": rev,
                "confirm": True,
                "config_index": 0,
                "server_name": "warm",
                "tool_name": "session_info",
                "arguments": {},
            },
        )
        self.assertEqual(r2_code, 200)
        self.assertEqual(r2["structuredContent"]["pid"], pid_before)
        self.assertEqual(r2["structuredContent"]["calls"], 2)

        # 3) Editing client_a invalidates client_a's warm session
        ep_code, ep = _post(
            srv,
            "/api/create",
            {
                "revision": rev,
                "dry_run": True,
                "target": 0,
                "name": "another_a",
                "transport": "http",
                "url": "https://example.test/mcp",
            },
        )
        self.assertEqual(ep_code, 200)
        ea_code, after_a = _post(
            srv,
            "/api/create",
            {"revision": rev, "confirm": True, "ticket": ep["ticket"]},
        )
        self.assertEqual(ea_code, 200)
        rev = after_a["revision"]
        self.assertEqual(after_a["sessions"], [])

        # 4) Web OAuth status -> login -> connect protected HTTP MCP -> logout
        os_code, oauth_status = _post(
            srv,
            "/api/session/oauth/status",
            {"revision": rev, "config_index": 1, "server_name": "remote"},
        )
        self.assertEqual(os_code, 200)
        self.assertTrue(oauth_status["is_remote"])
        self.assertFalse(oauth_status["authenticated"])

        # Login without confirm is rejected (403)
        no_confirm, _ = _post(
            srv,
            "/api/session/oauth/login",
            {"revision": rev, "config_index": 1, "server_name": "remote"},
        )
        self.assertEqual(no_confirm, 403)

        def fake_web_auth(url, **kw):
            return authorize_oauth(
                url,
                open_browser=lambda u: urllib.request.urlopen(u, timeout=5).read(),
                allow_loopback_http=True,
                **kw,
            )

        with patch("mcp_remedy.dashboard_data.authorize_oauth", side_effect=fake_web_auth):
            ol_code, logged_in = _post(
                srv,
                "/api/session/oauth/login",
                {
                    "revision": rev,
                    "confirm": True,
                    "config_index": 1,
                    "server_name": "remote",
                },
            )
        self.assertEqual(ol_code, 200)
        self.assertTrue(logged_in["authenticated"])
        self.assertNotIn("secret-oauth-tok-888", json.dumps(logged_in))

        # Now connecting to the protected HTTP server succeeds via in-memory token
        rc_code, remote_sess = _post(
            srv,
            "/api/session/connect",
            {"revision": rev, "confirm": True, "config_index": 1, "server_name": "remote"},
        )
        self.assertEqual(rc_code, 200)
        self.assertEqual([t["tool_name"] for t in remote_sess["tools"]], ["whoami"])

        # Logout clears memory token and drops session
        lo_code, logged_out = _post(
            srv,
            "/api/session/oauth/logout",
            {"revision": rev, "config_index": 1, "server_name": "remote"},
        )
        self.assertEqual(lo_code, 200)
        self.assertFalse(logged_out["authenticated"])
        self.assertNotIn("secret-oauth-tok-888", cfg_b.read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
