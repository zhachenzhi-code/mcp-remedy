"""Phase 3 tests: modular native ES Modules web bundle, ServerEditor API, and SessionInspector API."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import load_custom_config

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())


class Phase3ModularDashboardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "workspace-mcp.json"
        self.secret = "phase3-super-secret-987654"
        self.path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "stateful": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"FAKE_TOKEN": self.secret, "MODE": "dev"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        self.model = Dashboard(
            lambda: [load_custom_config(self.path)],
            allow_writes=True,
            allow_probes=True,
            timeout=12.0,
        )
        self.http = LocalServer(self.model)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(
            target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.http.shutdown)

    def req(self, path: str, payload: dict | None = None, *, method="POST", headers=None, status=200):
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=15)
        try:
            hdrs = {
                "Host": self.http.host,
                "Origin": self.http.origin,
                "Authorization": "Bearer " + self.http.token,
            }
            if method == "POST":
                hdrs["Content-Type"] = "application/json"
            hdrs.update(headers or {})
            hdrs = {k: v for k, v in hdrs.items() if v is not None}
            body = (
                json.dumps({"revision": self.model.revision, **(payload or {})}).encode("utf8")
                if method == "POST"
                else None
            )
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read().decode("utf8")
            self.assertEqual(resp.status, status, raw[:200])
            self.assertNotIn(self.secret, raw)
            return raw, resp.headers
        finally:
            conn.close()

    def test_modular_static_assets_and_traversal_blocking(self):
        legacy = Path(__file__).resolve().parents[1] / "src" / "mcp_remedy" / "dashboard.html"
        self.assertFalse(legacy.exists(), "Legacy monolithic dashboard.html should be removed")

        html, headers = self.req("/", method="GET", headers={"Authorization": None})
        self.assertIn('/static/js/app.js', html)
        self.assertIn('/static/styles/tokens.css', html)
        self.assertIn("script-src 'nonce-", headers["Content-Security-Policy"])
        self.assertIn("style-src 'self'", headers["Content-Security-Policy"])

        expected_assets = [
            ("/static/styles/tokens.css", "text/css"),
            ("/static/styles/layout.css", "text/css"),
            ("/static/styles/components.css", "text/css"),
            ("/static/js/app.js", "text/javascript"),
            ("/static/js/api.js", "text/javascript"),
            ("/static/js/state.js", "text/javascript"),
            ("/static/js/i18n.js", "text/javascript"),
            ("/static/js/dom.js", "text/javascript"),
            ("/static/js/components/matrix.js", "text/javascript"),
            ("/static/js/components/server_editor.js", "text/javascript"),
            ("/static/js/components/schema_form.js", "text/javascript"),
            ("/static/js/components/session_inspector.js", "text/javascript"),
            ("/static/js/components/diagnostics.js", "text/javascript"),
            ("/static/js/components/backups.js", "text/javascript"),
        ]
        for path, mime in expected_assets:
            body, h = self.req(path, method="GET", headers={"Authorization": None})
            self.assertTrue(body.strip())
            self.assertTrue(h["Content-Type"].startswith(mime))
            self.assertEqual(h["Cache-Control"], "no-store")
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")

        # Traversal and unknown static files rejected with 404
        for bad in (
            "/static/../cli.py",
            "/static/js/../../__init__.py",
            "/static/missing.js",
            "/static/js/app.js?v=1",
        ):
            self.req(bad, method="GET", headers={"Authorization": None}, status=404)

        # Host spoofing rejected with 403
        self.req(
            "/static/js/app.js",
            method="GET",
            headers={"Host": "evil.example", "Authorization": None},
            status=403,
        )

    def test_server_editor_spec_and_roundtrip_edit(self):
        spec_raw, _ = self.req("/api/edit-spec", {"target": 0, "row": 0})
        info = json.loads(spec_raw)
        self.assertEqual(info["spec"]["name"], "stateful")
        self.assertEqual(info["spec"]["env_keys"], ["FAKE_TOKEN", "MODE"])
        self.assertNotIn(self.secret, spec_raw)

        prev_raw, _ = self.req(
            "/api/edit",
            {
                "dry_run": True,
                "target": 0,
                "row": 0,
                "patch": {
                    "add_args": ["--flag"],
                    "set_env": {"NEW_API_KEY": "another-secret-value-5555"},
                    "unset_env": ["MODE"],
                },
            },
        )
        self.assertNotIn("another-secret-value-5555", prev_raw)
        ticket = json.loads(prev_raw)["ticket"]
        self.assertIsNotNone(ticket)

        state_raw, _ = self.req("/api/edit", {"confirm": True, "ticket": ticket})
        self.assertEqual(len(json.loads(state_raw)["backups"]), 1)

        reloaded = load_custom_config(self.path)
        self.assertIn("--flag", reloaded.servers["stateful"].args)
        self.assertEqual(reloaded.servers["stateful"].env["NEW_API_KEY"], "another-secret-value-5555")
        self.assertNotIn("MODE", reloaded.servers["stateful"].env)

    def test_persistent_session_inspector_endpoints(self):
        # Connect warm session
        conn_raw, _ = self.req(
            "/api/session/connect",
            {"confirm": True, "config_index": 0, "server_name": "stateful"},
        )
        connected = json.loads(conn_raw)
        self.assertTrue(connected["session"]["alive"])
        self.assertEqual(len(connected["resources"]), 2)
        self.assertEqual(len(connected["prompts"]), 2)
        self.assertIn("session_info", [t["tool_name"] for t in connected["tools"]])

        # Two consecutive calls reuse the exact same process PID
        c1 = json.loads(
            self.req(
                "/api/session/call",
                {
                    "confirm": True,
                    "config_index": 0,
                    "server_name": "stateful",
                    "tool_name": "session_info",
                    "arguments": {},
                },
            )[0]
        )
        c2 = json.loads(
            self.req(
                "/api/session/call",
                {
                    "confirm": True,
                    "config_index": 0,
                    "server_name": "stateful",
                    "tool_name": "session_info",
                    "arguments": {},
                },
            )[0]
        )
        self.assertTrue(c1["ok"] and c2["ok"])
        self.assertEqual(c1["structuredContent"]["pid"], c2["structuredContent"]["pid"])
        self.assertEqual(c1["structuredContent"]["calls"], 1)
        self.assertEqual(c2["structuredContent"]["calls"], 2)

        # Read resource & get prompt on the same warm session
        res = json.loads(
            self.req(
                "/api/session/resource",
                {
                    "confirm": True,
                    "config_index": 0,
                    "server_name": "stateful",
                    "uri": "memory://private/first",
                },
            )[0]
        )
        self.assertTrue(res["ok"])
        self.assertIn("REDACTED", res["contents"][0]["text"])

        prm = json.loads(
            self.req(
                "/api/session/prompt",
                {
                    "confirm": True,
                    "config_index": 0,
                    "server_name": "stateful",
                    "prompt_name": "first",
                    "arguments": {"topic": "web-ui"},
                },
            )[0]
        )
        self.assertTrue(prm["ok"])
        self.assertIn("Topic=web-ui", prm["messages"][0]["content"]["text"])

        # Ping & stderr check
        err_check = json.loads(
            self.req(
                "/api/session/stderr",
                {"config_index": 0, "server_name": "stateful", "ping": True},
            )[0]
        )
        self.assertTrue(err_check["active"])
        self.assertGreaterEqual(err_check["ping_ms"], 0.0)

        # Restart resets counter to 1
        self.req(
            "/api/session/restart",
            {"confirm": True, "config_index": 0, "server_name": "stateful"},
        )
        c3 = json.loads(
            self.req(
                "/api/session/call",
                {
                    "confirm": True,
                    "config_index": 0,
                    "server_name": "stateful",
                    "tool_name": "session_info",
                    "arguments": {},
                },
            )[0]
        )
        self.assertEqual(c3["structuredContent"]["calls"], 1)

        # Disconnect closes cleanly
        disc = json.loads(
            self.req(
                "/api/session/disconnect",
                {"config_index": 0, "server_name": "stateful"},
            )[0]
        )
        self.assertTrue(disc["disconnected"])

    def test_session_endpoints_blocked_without_allow_probes(self):
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(self.path)],
            allow_writes=True,
            allow_probes=False,
        )
        for route in (
            "/api/session/connect",
            "/api/session/restart",
            "/api/session/disconnect",
            "/api/session/call",
            "/api/session/resource",
            "/api/session/prompt",
            "/api/session/stderr",
        ):
            self.req(route, {"confirm": True}, status=403)
