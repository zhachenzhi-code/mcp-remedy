import http.server
import json
import os
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.endpoints import sse_endpoint
from mcp_remedy.handshake import probe_configs, probe_server
from mcp_remedy.http_transport import HTTPTransport
from mcp_remedy.models import ClientConfig, HandshakeResult, ServerSpec
from mcp_remedy.protocol import ToolCall

FAKE = str(Path(__file__).with_name("fake_mcp_server.py"))


class StdioTests(unittest.TestCase):
    def run_probe(self, mode, timeout=3):
        return probe_server(
            "test",
            ServerSpec(mode, "stdio", sys.executable, [FAKE, "--mode", mode]),
            timeout=timeout,
        )

    def test_pagination(self):
        result = self.run_probe("paged")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.pages, 2)
        self.assertEqual(result.tool_names, ["echo", "ping", "last"])
        self.assertGreater(result.estimated_tokens, self.run_probe("healthy").estimated_tokens)

    def test_errors_are_not_successes(self):
        for mode, error in (
            ("loop", "repeated"),
            ("invalid", "malformed"),
            ("error", "denied"),
            ("bad-init", "initialize"),
        ):
            with self.subTest(mode=mode):
                result = self.run_probe(mode)
                self.assertFalse(result.ok)
                self.assertIn(error, result.error)
                self.assertFalse(result.tools)

    def test_timeout_on_tools_list(self):
        result = self.run_probe("hang", 1)
        self.assertFalse(result.ok)
        self.assertIn("Timed out", result.error)

    def test_chatty_server_cannot_fill_stderr_pipe(self):
        result = self.run_probe("chatty")
        self.assertTrue(result.ok, result.error)
        self.assertIn("last line", result.stderr)
        self.assertLessEqual(len(result.stderr.splitlines()), 40)
        self.assertTrue(self.run_probe("noisy").ok)

    def test_server_without_tools(self):
        result = self.run_probe("no-tools")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.pages, 0)
        self.assertEqual(result.tool_count, 0)

    def test_ordered_bounded_workers(self):
        cfg = ClientConfig("cursor", "Cursor", Path("test.json"), "json_mcp_servers")
        cfg.servers = {
            x: ServerSpec(x, "stdio", disabled=x == "off") for x in ["a", "off", "b", "c", "d"]
        }
        barrier = threading.Barrier(2, timeout=3)
        lock = threading.Lock()
        active = peak = 0

        def fake(client, spec, timeout, **_kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            barrier.wait()
            if spec.name in ("a", "c"):
                time.sleep(0.015)
            with lock:
                active -= 1
            return HandshakeResult(spec.name, client, spec.transport, True, 0)

        with patch("mcp_remedy.handshake.probe_server", side_effect=fake):
            results = probe_configs([cfg], server=None, timeout=2, jobs=2)
        self.assertEqual(peak, 2)
        self.assertEqual([r.server_name for r in results], list("abcd"))
        self.assertTrue(all(r.config_path == "test.json" for r in results))


class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self, status, data=b"", mime="application/json", session=False):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        if session:
            self.send_header("Mcp-Session-Id", "probe-1")
            if self.path == "/duplicate-session":
                self.send_header("Mcp-Session-Id", "probe-2")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if self.path == "/foreign":
            self.wfile.write(b"event: endpoint\ndata: https://other.invalid/messages\n\n")
            return
        if self.path == "/invalid":
            self.wfile.write(b"event: endpoint\ndata: /messages%XZ\n\n")
            return
        self.wfile.write(b"event: endpoint\ndata: /messages\n\n")
        self.wfile.flush()
        for _ in range(4 if self.path == "/call-sse" else 3):
            try:
                self.wfile.write(self.server.events.get(timeout=3))
                self.wfile.flush()
            except (queue.Empty, OSError):
                break

    def do_DELETE(self):
        self.server.records.append(("DELETE", self.headers, {}))
        self.reply(204)

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = msg["method"]
        self.server.records.append((method, self.headers, msg))
        if self.path == "/web":
            self.reply(200, b"<html>login</html>", "text/html")
            return
        if self.path == "/denied":
            self.reply(401)
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/web")
            self.end_headers()
            return
        if method == "notifications/initialized":
            self.reply(202)
            return
        if method == "initialize":
            data = {
                "serverInfo": {"name": "mock", "version": "1.0"},
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
            }
        elif method == "tools/call":
            if self.path == "/call-redirect":
                self.send_response(307)
                self.send_header("Location", "https://other.invalid/messages")
                self.end_headers()
                return
            if self.path == "/call-denied":
                self.reply(403)
                return
            data = {
                "content": [{"type": "text", "text": "done"}],
                "structuredContent": msg["params"],
            }
            if self.path == "/call-bad":
                data["content"] = "bad"
        elif msg["params"].get("cursor") == "next":
            data = {"tools": [{"name": "second"}]}
        else:
            data = {"tools": [{"name": "first"}], "nextCursor": "next"}
        response = {"jsonrpc": "2.0", "id": msg["id"], "result": data}
        if self.path == "/call-rpc" and method == "tools/call":
            response = {"jsonrpc": "2.0", "id": msg["id"], "error": {"message": "unavailable"}}
        if self.path == "/mismatch":
            response["id"] = 404
        if self.path == "/rpc-error":
            response = {"jsonrpc": "2.0", "id": 1, "error": {"message": "denied"}}
        raw = json.dumps(response).encode()
        sse = (
            b': keepalive\n\nevent: message\ndata: {"jsonrpc":"2.0","method":"notifications/message"}\n\ndata: '
            + raw
            + b"\n\n"
        )
        if self.path == "/messages":
            self.server.events.put(sse)
            self.reply(202)
        elif self.path == "/stream":
            self.reply(200, sse, "text/event-stream; charset=utf-8", method == "initialize")
        else:
            self.reply(200, raw, session=method == "initialize")

    def log_message(self, *args):
        pass


class RemoteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.http.events = queue.Queue()
        cls.url = f"http://127.0.0.1:{cls.http.server_port}"
        cls.worker = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.worker.join()

    def probe(self, path, transport="http", tool=None):
        self.http.records = []
        with patch.dict(os.environ, {"MCP_TEST_BEARER": "test-token", "NO_PROXY": "127.0.0.1"}):
            spec = ServerSpec(
                "net",
                transport,
                url=self.url + path,
                raw={"bearer_token_env_var": "MCP_TEST_BEARER"},
            )
            return probe_server("codex", spec, timeout=3, tool=tool)

    def test_single_tool_uses_the_negotiated_session(self):
        for path in ("/json", "/stream", "/call-sse"):
            tool = ToolCall("second", {"hello": 42})
            legacy = path == "/call-sse"
            result = self.probe(path, "sse" if legacy else "http", tool)
            self.assertTrue(result.ok, result.error)
            self.assertEqual(
                tool.response["structuredContent"],
                {"name": "second", "arguments": {"hello": 42}},
            )
            methods = [
                "initialize",
                "notifications/initialized",
                "tools/list",
                "tools/list",
                "tools/call",
            ]
            self.assertEqual(
                [r[0] for r in self.http.records], methods + ([] if legacy else ["DELETE"])
            )
            self.assertEqual(self.http.records[4][2]["id"], 4)

    def test_json_and_streamable_sse(self):
        for path in ["/json", "/stream"]:
            with self.subTest(path=path):
                result = self.probe(path)
                self.assertTrue(result.ok, result.error)
                self.assertEqual(result.tool_names, ["first", "second"])
                self.assertGreater(result.estimated_tokens, 0)
                records = self.http.records
                self.assertEqual(
                    [r[0] for r in records],
                    [
                        "initialize",
                        "notifications/initialized",
                        "tools/list",
                        "tools/list",
                        "DELETE",
                    ],
                )
                self.assertEqual(records[0][1]["Authorization"], "Bearer test-token")
                for _, headers, _ in records[1:]:
                    self.assertEqual(headers["Mcp-Session-Id"], "probe-1")
                    self.assertEqual(headers["MCP-Protocol-Version"], "2025-03-26")

    def test_legacy_sse(self):
        result = self.probe("/sse", "sse")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.tool_names, ["first", "second"])

    def test_cross_origin_sse_rejected_before_post(self):
        result = self.probe("/foreign", "sse")
        self.assertFalse(result.ok)
        self.assertIn("cross-origin", result.error)
        self.assertEqual(self.http.records, [])

    def test_protocol_errors(self):
        for path, expected in [
            ("/web", "text/html"),
            ("/denied", "401"),
            ("/redirect", "302"),
            ("/rpc-error", "denied"),
            ("/mismatch", "mismatch"),
        ]:
            with self.subTest(path=path):
                result = self.probe(path)
                self.assertFalse(result.ok)
                self.assertIn(expected, result.error)

    def test_missing_env_does_not_send_request(self):
        with patch.dict(os.environ, {}, clear=True):
            spec = ServerSpec(
                "net", "http", url=self.url, raw={"bearer_token_env_var": "MISSING"}
            )
            self.assertIn("Missing environment", probe_server("test", spec).error)

    def assert_cleanup(self):
        self.assertEqual([r[0] for r in self.http.records].count("DELETE"), 1)
        self.assertEqual(self.http.records[-1][0], "DELETE")
        self.assertEqual(self.http.records[-1][1]["Mcp-Session-Id"], "probe-1")

    def test_call_failure_tears_down_session(self):
        for path, reason in (
            ("/call-bad", "invalid tool result"),
            ("/call-denied", "403"),
            ("/call-rpc", "unavailable"),
            ("/call-redirect", "307"),
        ):
            with self.subTest(path=path):
                result = self.probe(path, tool=ToolCall("second", {}))
                self.assertFalse(result.ok)
                self.assertIn(reason, result.error)
                self.assert_cleanup()
                self.assertEqual([r[0] for r in self.http.records].count("tools/call"), 1)

    def test_unknown_tool_session_cleanup(self):
        self.assertFalse(self.probe("/stream", tool=ToolCall("unknown", {})).ok)
        self.assert_cleanup()
        self.assertNotIn("tools/call", [r[0] for r in self.http.records])

    def test_bad_initialize_session_cleanup(self):
        self.assertFalse(self.probe("/mismatch", tool=ToolCall("first", {})).ok)
        self.assert_cleanup()

    def test_ambiguous_session_rejected(self):
        result = self.probe("/duplicate-session", tool=ToolCall("first", {}))
        self.assertIn("Ambiguous", result.error)
        self.assertEqual([r[0] for r in self.http.records], ["initialize"])

    def test_expired_session_cleanup_is_idempotent(self):
        self.http.records = []
        with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}):
            transport = HTTPTransport(
                ServerSpec("http", "http", url=self.url), time.monotonic() + 3
            )
            transport.send({"id": 1, "method": "initialize"})
            transport.deadline = time.monotonic() - 1
            transport.close()
            transport.close()
        self.assert_cleanup()

    def test_invalid_and_foreign_sse_never_receive_calls(self):
        for path in ("/invalid", "/foreign"):
            result = self.probe(path, "sse", ToolCall("first", {"key": "private"}))
            self.assertFalse(result.ok)
            self.assertEqual(self.http.records, [])

    def test_invalid_sse_endpoint_spellings(self):
        for endpoint in (
            "///other",
            "https:relative",
            "//user@127.0.0.1/",
            "/a#frag",
            "/%",
            "/a%2",
            "/a%zz",
            "/\\evil",
            "//127.0.0.1:0/",
            "://invalid",
            "file:///tmp",
            "//127.0.0.1:1/a",
            "/a b",
            "/a\nb",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                sse_endpoint(self.url, endpoint)

    def test_legacy_stream_closed_on_invalid_endpoint(self):
        with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}):
            transport = HTTPTransport(
                ServerSpec("sse", "sse", url=self.url + "/foreign"), time.monotonic() + 3
            )
            try:
                with self.assertRaisesRegex(ValueError, "cross-origin"):
                    transport.send({"id": 1, "method": "initialize"})
                stream = transport.stream
            finally:
                transport.close()
        self.assertTrue(stream.closed)


class StreamingTests(unittest.TestCase):
    def test_split_utf8_and_multiline_sse(self):
        import io

        from mcp_remedy.http_transport import _events, _message

        class SplitBytes(io.BytesIO):
            def read1(self, n):
                return self.read(1)

        data = (
            ': ping\r\n\r\nevent: message\r\ndata: {"id": 3,\r\ndata: "value":"你好"}\r\n\r\n'
        )
        messages = _events(SplitBytes(data.encode()), time.monotonic() + 2)
        self.assertEqual(_message(messages, 3)["value"], "你好")

    def test_expired_event_stream_is_stopped(self):
        import io

        from mcp_remedy.http_transport import _events

        with self.assertRaises(TimeoutError):
            next(_events(io.BytesIO(b"data: {}\n\n"), time.monotonic() - 1))
