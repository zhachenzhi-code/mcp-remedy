"""Local HTTP requests against temporary dashboards. No desktop or real profiles needed."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch

from mcp_remedy.cli import main
from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.models import HandshakeResult, ToolSchema


class DashboardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "private-location.json"
        self.secret = "private-sentinel-1234567890"
        self.write({"command": sys.executable, "env": {"API_KEY": self.secret}})
        self.model = Dashboard(lambda: [load_custom_config(self.path)])
        self.http = LocalServer(self.model)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(
            target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.http.shutdown)

    def write(self, spec):
        self.path.write_text(json.dumps({"mcpServers": {"demo": spec}}), encoding="utf8")

    def call(
        self,
        path="/api/state",
        params=None,
        *,
        method="POST",
        custom=None,
        status=200,
        raw=None,
    ):
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=8)
        try:
            headers = {
                "Origin": self.http.origin,
                "Authorization": "Bearer " + self.http.token,
                "Content-Type": "application/json",
            }
            headers.update(custom or {})
            headers = {k: v for k, v in headers.items() if v is not None}
            body = (
                raw
                if raw is not None
                else json.dumps(
                    params if params is not None else {"revision": self.model.revision}
                )
            )
            conn.request(method, path, headers=headers, body=body if method == "POST" else None)
            r = conn.getresponse()
            body = r.read().decode()
            self.assertEqual(r.status, status, body[:140])
            self.assertNotIn(self.http.token, body)
            self.assertNotIn(self.secret, body)
            self.assertNotIn(self.path.name, body)
            self.assertNotIn("Access-Control-Allow-Origin", r.headers)
            return body, r.headers
        finally:
            conn.close()

    def state(self):
        return json.loads(self.call()[0])

    def test_loopback_link_and_shell(self):
        self.assertEqual(self.http.server_address[0], "127.0.0.1")
        self.assertIn("/#", self.http.link)
        self.assertGreaterEqual(len(self.http.token), 40)
        body, headers = self.call("/", method="GET", custom={"Authorization": None})
        self.assertIn("MCP Remedy", body)
        self.assertNotIn("__NONCE__", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertIn("script-src 'nonce-", headers["Content-Security-Policy"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.call("/api/state", method="GET", status=404)
        self.call("/?token=x", method="GET", status=404)
        self.call("/", method="GET", custom={"Host": "example.test"}, status=403)

    def test_missing_or_wrong_origin_and_token(self):
        for custom in (
            {"Origin": None},
            {"Origin": "null"},
            {"Origin": "https://invalid.test"},
            {"Authorization": None},
            {"Authorization": "Bearer wrong"},
            {"Host": "localhost"},
        ):
            self.call(custom=custom, status=403)

    def test_only_known_actions_and_small_json(self):
        for path in (
            "/api/fix",
            "/api/sync",
            "/api/export/json",
            "/../config",
            "/api/probe?file=a",
        ):
            self.call(path, status=404)
        self.call(custom={"Content-Type": "text/plain"}, status=400)
        for raw in ("{", "[]", '{"id":0,"id":1}', "null"):
            self.call(raw=raw, status=400)
        self.call(raw="a" * 1025, status=413)

    def test_no_background_launch_or_write(self):
        before = self.path.read_bytes()
        with patch("subprocess.Popen") as launch:
            self.state()
            self.call(
                "/api/probe", {"confirm": True, "revision": self.model.revision}, status=403
            )
            self.call("/api/refresh")
            launch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_read_only_snapshot_changes_on_refresh(self):
        old = self.state()
        self.assertFalse(old["allowProbes"])
        self.assertEqual(len(old["registry"]), 17)
        self.assertIn("SEC001", [issue["code"] for issue in old["issues"]])
        self.write({"command": sys.executable, "disabled": True})
        self.assertEqual(self.state(), old)
        fresh = json.loads(self.call("/api/refresh")[0])
        self.assertNotEqual(old["revision"], fresh["revision"])
        self.assertEqual(fresh["active"], 0)
        self.call("/api/export/md", {"revision": old["revision"]}, status=409)
        with self.model.lock:
            self.call(status=409)

    def test_reports_drop_paths_commands_and_untrusted_probe_output(self):
        name = "visible"
        self.model.probes = [
            HandshakeResult(
                name,
                "custom",
                "stdio",
                False,
                5,
                stderr="private-stderr",
                error="server-controlled",
                server_version="private-version",
            ),
            HandshakeResult(
                name,
                "custom",
                "stdio",
                True,
                10,
                estimated_tokens=123,
                tools=[
                    ToolSchema("tool", description="private-description", estimated_tokens=123)
                ],
            ),
        ]
        for ext in ["html", "md", "sarif"]:
            text, h = self.call("/api/export/" + ext)
            self.assertIn("attachment", h["Content-Disposition"])
            for value in (
                "private-stderr",
                "private-description",
                "server-controlled",
                "private-version",
                self.root.name,
                "python.exe",
            ):
                self.assertNotIn(value, text)
            if ext == "sarif":
                payload = json.loads(text)
                self.assertEqual(payload["version"], "2.1.0")
                self.assertNotIn("originalUriBaseIds", payload["runs"][0])
                self.assertNotIn("file://", text)
            else:
                self.assertIn("123", text)
        self.assertEqual(self.state()["tokens"]["total"], 123)
        self.assertIn("PROBE001", [i["code"] for i in self.state()["issues"]])

    def test_demo_bypasses_discovery_and_live_probes(self):
        loader = Mock(side_effect=AssertionError("profile discovery"))
        self.http.model = self.model = Dashboard(loader, demo=True, allow_probes=True)
        demo = self.state()
        self.assertTrue(demo["demo"])
        self.assertFalse(demo["allowProbes"])
        self.assertEqual(len(demo["matrix"]["rows"]), 8)
        self.assertEqual(
            sum(row["tokens"] for row in demo["tokens"]["rows"]), demo["tokens"]["total"]
        )
        self.call("/api/refresh")
        self.call("/api/probe", {"revision": self.model.revision, "confirm": True}, status=403)
        for ext in ("html", "md"):
            self.assertIn("demo data", self.call("/api/export/" + ext)[0])
        self.assertTrue(
            json.loads(self.call("/api/export/sarif")[0])["runs"][0]["properties"]["demo"]
        )
        loader.assert_not_called()

    def test_compare_is_index_only_and_hides_values(self):
        second = self.root / "two.json"
        second.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo": {
                            "command": "private-command",
                            "env": {"API_KEY": "private-env"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(p) for p in (self.path, second)]
        )
        rev = self.model.revision
        text, _ = self.call("/api/diff", {"revision": rev, "pair": [0, 1]})
        self.assertEqual(json.loads(text)[0]["fields"], ["command", "env"])
        self.assertNotIn("private-", text)
        for pair in ([0, -1], [True, 1], [0, 2], ["file", 1], [], None):
            self.call("/api/diff", {"revision": rev, "pair": pair}, status=400)

    def test_live_requires_opt_in_confirmation_and_matching_scan(self):
        fake = Path(__file__).with_name("fake_mcp_server.py").resolve()
        self.write({"command": sys.executable, "args": [str(fake), "--mode", "deep"]})
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(self.path)], allow_probes=True
        )
        rev = self.model.revision
        with patch("subprocess.Popen") as launch:
            self.call("/api/probe", {"revision": rev}, status=403)
            self.call("/api/probe", {"revision": rev, "confirm": "true"}, status=403)
            self.call("/api/probe", {"revision": "wrong", "confirm": True}, status=409)
            launch.assert_not_called()
        data = json.loads(self.call("/api/probe", {"revision": rev, "confirm": True})[0])
        self.assertTrue(data["probes"][0]["ok"])
        self.assertEqual(data["probes"][0]["resources"], 2)
        self.assertGreater(data["tokens"]["total"], 0)
        self.assertFalse(json.loads(self.call("/api/refresh")[0])["probes"])

    def test_cli_no_browser_and_alias(self):
        with (
            patch("mcp_remedy.dashboard.webbrowser.open") as browser,
            patch.object(LocalServer, "serve_forever", side_effect=KeyboardInterrupt),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["dashboard", "--no-browser", "--demo"]), 0)
            browser.assert_not_called()
            self.assertIn("http://127.0.0.1:", output.getvalue())
            self.assertEqual(main(["ui", "--demo"]), 0)
            browser.assert_called_once()
            for args in (
                ["--port", "65536"],
                ["--port", "-1"],
                ["--demo", "--file", "other.json"],
                ["--allow-probes", "--demo"],
            ):
                self.assertEqual(main(["ui", *args]), 2)
