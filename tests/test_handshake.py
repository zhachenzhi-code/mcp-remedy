from __future__ import annotations

import http.server
import json
import sys
import threading
import unittest
from pathlib import Path

from mcp_remedy.handshake import probe_server
from mcp_remedy.models import ServerSpec

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


class _MockMCPHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "http-mock", "version": "0.9.0"},
                },
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


class TestHandshake(unittest.TestCase):
    def test_stdio_healthy_handshake_and_tools(self) -> None:
        spec = ServerSpec(
            name="healthy",
            transport="stdio",
            command=sys.executable,
            args=[FAKE_SERVER, "--mode", "healthy"],
        )
        res = probe_server("cursor", spec, timeout=5.0)
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.server_name_reported, "fake-mcp")
        self.assertEqual(res.server_version, "1.2.3")
        self.assertEqual(res.tool_count, 2)
        self.assertEqual(res.tool_names, ["echo", "ping"])

    def test_stdio_crash_captures_stderr(self) -> None:
        spec = ServerSpec(
            name="crashy",
            transport="stdio",
            command=sys.executable,
            args=[FAKE_SERVER, "--mode", "crash"],
        )
        res = probe_server("cursor", spec, timeout=5.0)
        self.assertFalse(res.ok)
        self.assertIsNotNone(res.stderr)
        assert res.stderr is not None
        self.assertIn("simulated startup crash", res.stderr)

    def test_stdio_timeout(self) -> None:
        spec = ServerSpec(
            name="slow",
            transport="stdio",
            command=sys.executable,
            args=[FAKE_SERVER, "--mode", "slow"],
        )
        res = probe_server("cursor", spec, timeout=0.4)
        self.assertFalse(res.ok)
        self.assertIn("Timed out", res.error or "")

    def test_http_probe(self) -> None:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockMCPHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            spec = ServerSpec(
                name="http-srv",
                transport="http",
                url=f"http://127.0.0.1:{port}/mcp",
            )
            res = probe_server("cursor", spec, timeout=3.0)
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.server_name_reported, "http-mock")
            self.assertEqual(res.server_version, "0.9.0")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
