"""Protocol and OAuth diagnostics. No connection to a real provider is required."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

from mcp_remedy.auth import explain_auth
from mcp_remedy.cli import main
from mcp_remedy.http_transport import HTTPTransport
from mcp_remedy.mcp_server import _run_tool
from mcp_remedy.models import HandshakeResult, ServerSpec
from mcp_remedy.protocol import handshake

FAKE = str(Path(__file__).with_name("fake_mcp_server.py").resolve())


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / ".mcp.json"

    def cli(self, mode, *args, code=0):
        self.config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "example": {"command": sys.executable, "args": [FAKE, "--mode", mode]}
                    }
                }
            ),
            encoding="utf8",
        )
        output = io.StringIO()
        with redirect_stdout(output):
            rc = main(["check", "--file", str(self.config), "--json", *args])
        self.assertEqual(rc, code, output.getvalue())
        return json.loads(output.getvalue())

    def test_deep_opt_in(self):
        normal = self.cli("deep", "--probe")["probes"][0]
        self.assertIsNone(normal["resource_count"])
        self.assertEqual(set(normal["timings_ms"]), {"initialize", "tools/list"})
        report = self.root / "example.html"
        out = self.cli("deep", "--deep", "--report", str(report))
        probe = out["probes"][0]
        self.assertEqual(probe["prompt_count"], 2)
        self.assertEqual(probe["resource_count"], 2)
        self.assertGreaterEqual(probe["ping_ms"], 0)
        self.assertNotIn("memory://private", str(out))
        self.assertIn("2 resources", report.read_text(encoding="utf8"))
        self.assertEqual([len(v) for v in probe["timings_ms"].values()], [1, 1, 1, 2, 2])

    def test_mcp_check_tool_accepts_deep(self):
        self.cli("deep")
        out = _run_tool("check_configs", {"workspace_only": str(self.root), "deep": True})
        self.assertEqual(len(out["probes"]), 1)
        self.assertEqual(out["probes"][0]["prompt_count"], 2)

    def test_unadvertised_lists_not_requested(self):
        probe = self.cli("no-tools", "--deep")["probes"][0]
        self.assertEqual(set(probe["timings_ms"]), {"initialize", "ping"})
        self.assertIsNone(probe["prompt_count"])

    def test_live_lint_strict_and_sarif(self):
        path = self.root / "report.sarif"
        payload = self.cli("suspicious", "--probe", "--strict", "--report", str(path), code=1)
        self.assertNotIn("HIDDEN_MARKER", str(payload))
        result = json.loads(path.read_bytes())["runs"][0]
        self.assertNotIn("HIDDEN_MARKER", str(result))
        self.assertEqual(
            {row["ruleId"] for row in result["results"] if row["level"] == "warning"},
            {"SEC008", "PROTO001", "PROTO002", "PROTO004"},
        )
        self.assertTrue(payload["probes"][0]["ok"])
        out = _run_tool("check_configs", {"workspace_only": str(self.root), "probe": True})
        self.assertNotIn("HIDDEN_MARKER", str(out))
        self.assertIn("SEC008", str(out))

    def test_pagination_without_tools_and_cyclic_cursor(self):
        class Session:
            def send(self, msg):
                if "id" not in msg:
                    return None
                if msg["method"] == "initialize":
                    value = {
                        "protocolVersion": "2025-11-25",
                        "serverInfo": {"name": "test", "version": "1"},
                        "capabilities": {"resources": {}},
                    }
                elif msg["method"] == "ping":
                    value = {}
                else:
                    value = {"resources": [], "nextCursor": "loop"}
                return {"id": msg["id"], "jsonrpc": "2.0", "result": value}

        result = HandshakeResult("test", "demo", "stdio", False, 0)
        with self.assertRaisesRegex(ValueError, "resources/list: invalid or repeated"):
            handshake(Session(), result, deep=True)
        self.assertEqual(len(result.timings_ms["resources/list"]), 2)

    def test_invalid_capability(self):
        session = Mock()
        session.send.return_value = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "protocolVersion": "2025-11-25",
                "serverInfo": {"name": "test", "version": "1"},
                "capabilities": {"tools": "yes"},
            },
        }
        with self.assertRaisesRegex(TypeError, "tools capability"):
            handshake(session, HandshakeResult("test", "demo", "stdio", False, 0), deep=True)


class AuthTests(unittest.TestCase):
    url = "https://example.test/mcp"
    metadata = "https://example.test/.well-known/oauth-protected-resource/mcp"

    def explain(self, challenge, status=401, supplied=False, deep=False):
        return explain_auth(
            status,
            [challenge],
            supplied=supplied,
            deep=deep,
            url=self.url,
            opener=self.opener,
            deadline=time.monotonic() + 2,
        )

    def setUp(self):
        self.opener = Mock()

    def test_classification(self):
        self.assertIn("sign-in", self.explain("Bearer"))
        self.assertIn("rejected", self.explain('Bearer error="invalid_token"'))
        self.assertIn(
            "insufficient scope", self.explain("Bearer error=insufficient_scope", 403)
        )
        self.assertIn("permissions", self.explain("", 403))
        self.assertIn("configured credentials", self.explain("Bearer", supplied=True))
        self.assertNotIn("private", self.explain('Bearer realm="private"'))
        self.opener.open.assert_not_called()

    def test_real_transport_uses_challenge_and_does_not_echo_reason(self):
        headers = Message()
        headers["WWW-Authenticate"] = (
            'Bearer error="invalid_token", error_description="private"'
        )
        spec = ServerSpec("test", "http", url=self.url)
        transport = HTTPTransport(spec, time.monotonic() + 3)
        transport.opener = self.opener
        self.opener.open.side_effect = HTTPError(
            self.url, 401, "private", headers, io.BytesIO()
        )
        with self.assertRaisesRegex(ValueError, "token rejected") as ctx:
            transport.send({"id": 1})
        self.assertNotIn("private", str(ctx.exception))

    def test_discovery_omits_all_credentials(self):
        response = io.BytesIO(
            json.dumps(
                {"resource": self.url, "authorization_servers": ["https://login.example.test"]}
            ).encode()
        )
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        self.opener.open.return_value = response
        result = self.explain(f'Bearer resource_metadata="{self.metadata}"', deep=True)
        self.assertIn("advertises authorization servers", result)
        req = self.opener.open.call_args.args[0]
        self.assertEqual(req.full_url, self.metadata)
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.header_items(), [("Accept", "application/json")])

    def test_discovery_bound_and_resource_match(self):
        payload = json.dumps(
            {
                "resource": "https://other.test",
                "authorization_servers": ["https://login.example.test"],
            }
        ).encode()
        for body, expected in (
            (payload, "mismatch"),
            (payload + b" " * 65536, "could not be verified"),
        ):
            response = io.BytesIO(body)
            response.headers = Message()
            response.headers["Content-Type"] = "application/json"
            self.opener.open.return_value = response
            result = self.explain(f'Bearer resource_metadata="{self.metadata}"', deep=True)
            self.assertIn(expected, result)
            self.assertNotIn("other.test", result)

    def test_untrusted_discovery_urls_ignored(self):
        for url in (
            "https://other.test/.well-known/oauth-protected-resource",
            "http://example.test/.well-known/oauth-protected-resource",
            self.metadata + "?token=private",
            self.metadata + "/../admin",
            "https://example.test/other",
        ):
            result = self.explain(f'Bearer resource_metadata="{url}"', deep=True)
            self.assertNotIn("private", result)
        self.opener.open.assert_not_called()
