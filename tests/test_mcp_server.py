"""Real pipes exercise the installed CLI, including its own client handshake."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_remedy import __version__
from mcp_remedy.handshake import probe_stdio_server
from mcp_remedy.mcp_server import serve
from mcp_remedy.models import ServerSpec
from mcp_remedy.protocol import MCP_PROTOCOL_VERSION

ARGS = ["-m", "mcp_remedy", "serve"]
TOOLS = {
    "scan_configs",
    "check_configs",
    "explain_configs",
    "audit_tokens",
    "diff_configs",
    "list_backups",
    "list_rules",
    "server_matrix",
    "inspect_client_capabilities",
    "plan_edit",
    "plan_fix",
    "plan_sync",
    "snapshot_schema",
}


def request(seq, method, **params):
    msg = {"jsonrpc": "2.0", "method": method, "params": params}
    if seq is not None:
        msg["id"] = seq
    return json.dumps(msg)


def call(seq, name, **args):
    return request(seq, "tools/call", name=name, arguments=args)


def initialize(version=MCP_PROTOCOL_VERSION):
    return [
        request(
            0,
            "initialize",
            protocolVersion=version,
            capabilities={},
            clientInfo={"name": "test", "version": "1"},
        ),
        request(None, "notifications/initialized"),
    ]


class ServerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {
            key: temp.name
            for key in (
                "HOME",
                "USERPROFILE",
                "APPDATA",
                "XDG_CONFIG_HOME",
                "CODEX_HOME",
                "COPILOT_HOME",
            )
        }
        self.env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")

    def exchange(self, *lines):
        proc = subprocess.run(
            [sys.executable, *ARGS],
            check=False,
            env={**os.environ, **self.env},
            cwd=self.root,
            input=("\n".join(lines) + "\n").encode(),
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(b"never-show", proc.stdout + proc.stderr)
        responses = [json.loads(line) for line in proc.stdout.splitlines()]
        for response in responses:
            if isinstance(response, list):
                self.assertTrue(response)
                continue
            self.assertEqual(response["jsonrpc"], "2.0")
            self.assertIn("id", response)
            self.assertNotEqual("result" in response, "error" in response)
        return responses

    def test_dogfood_stdio_probe(self):
        spec = ServerSpec("remedy", "stdio", sys.executable, ARGS, self.env, cwd=str(self.root))
        result = probe_stdio_server("dogfood", spec)
        self.assertTrue(result.ok, (result.error, result.stderr))
        self.assertEqual(result.server_name_reported, "mcp-remedy")
        self.assertEqual(result.server_version, __version__)
        self.assertEqual(set(result.tool_names), TOOLS)
        self.assertEqual(result.tool_count, len(TOOLS))
        for tool in result.tools:
            self.assertEqual(tool.input_schema["type"], "object")
            self.assertFalse(tool.input_schema["additionalProperties"])

    def test_all_tools_real_stdio(self):
        path = self.root / "工作区/.kiro/settings/mcp.json"
        path.parent.mkdir(parents=True)
        server = {
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("fake_mcp_server.py").resolve())],
            "env": {"KEY": "never-show-env"},
        }
        hidden = {
            "command": "missing",
            "args": ["--token", "never-show-arg"],
            "disabled": True,
        }
        path.write_text(
            json.dumps({"mcpServers": {"one": server, "two": server, "off": hidden}})
        )
        backup = path.with_name(path.name + ".bak.20260101-090001")
        backup.write_text("never-show-backup")
        selector = {
            "workspace": str(self.root / "工作区"),
            "workspace_only": True,
            "client": "kiro",
        }
        init, pong, scan, backups, static, live, audit, diff = self.exchange(
            *initialize(),
            request("ping", "ping"),
            call(1, "scan_configs", **selector),
            call(2, "list_backups", **selector),
            call(3, "check_configs", workspace_only=selector["workspace"]),
            call(4, "check_configs", **selector, probe=True, timeout=5, jobs=2),
            call(5, "audit_tokens", **selector, budget=100, heavy_threshold=1),
            call(6, "diff_configs", source=str(path), target=str(path)),
        )
        self.assertEqual(init["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertEqual(pong["id"], "ping")
        self.assertEqual(pong["result"], {"resultType": "complete"})

        def data(response):
            result = response["result"]
            self.assertFalse(result["isError"])
            self.assertEqual(
                json.loads(result["content"][0]["text"]), result["structuredContent"]
            )
            return result["structuredContent"]

        self.assertEqual(data(scan)["configs"][0]["server_count"], 3)
        self.assertEqual(data(backups)["backups"][0]["backup_path"], str(backup.resolve()))
        self.assertFalse(data(static)["probes"])
        self.assertEqual(len(data(live)["probes"]), 2)
        self.assertTrue(data(audit)["complete"])
        self.assertEqual(data(audit)["audit"]["budget"], 100)
        self.assertEqual(data(audit)["audit"]["total_tools"], 4)
        self.assertEqual(len(data(audit)["audit"]["duplicate_tools"]), 2)
        self.assertEqual(data(diff)["differences"], [])
        self.assertEqual(set(path.parent.iterdir()), {path, backup})

    def test_protocol_faults_notifications_and_recovery(self):
        responses = self.exchange(
            "not json",
            "[]",
            request(1, "tools/list"),
            *initialize("future"),
            request(None, "notifications/cancelled"),
            request(None, "ping"),
            request(2, "unknown"),
            call(3, "never-show"),
            call(4, "scan_configs", extra=1),
            call(5, "check_configs", jobs=True),
            call(6, "audit_tokens", timeout=0),
            call(7, "diff_configs", source="kiro"),
            call(8, "diff_configs", source="kiro", target="never-show"),
            request(9, "tools/list"),
        )
        self.assertEqual([r["id"] for r in responses], [None, None, 1, 0, *range(2, 10)])
        self.assertEqual(
            [r["error"]["code"] for r in responses if "error" in r],
            [-32700, -32600, -32002, -32601] + [-32602] * 5,
        )
        self.assertEqual(responses[3]["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertTrue(responses[-2]["result"]["isError"])
        self.assertEqual({t["name"] for t in responses[-1]["result"]["tools"]}, TOOLS)

    def test_mixed_batch_preserves_ids_and_skips_notifications(self):
        messages = [
            request("first", "ping"),
            request(None, "unknown"),
            "1",
            "[]",
            request(3, "missing"),
            request(4, "ping"),
        ]
        batch, after = self.exchange("[" + ",".join(messages) + "]", request(5, "ping"))
        self.assertEqual([r["id"] for r in batch], ["first", None, None, 3, 4])
        self.assertEqual(
            [r["error"]["code"] for r in batch if "error" in r], [-32600, -32600, -32601]
        )
        self.assertEqual(after["id"], 5)

    def test_blank_lines_and_notification_only_batch_are_silent(self):
        note = request(None, "unrecognized", token="never-show")
        self.assertEqual(self.exchange("", "  \t", note, "[" + note + "]"), [])

    def test_invalid_objects_and_boolean_id(self):
        results = self.exchange(
            "null",
            "{}",
            "true",
            request(False, "ping"),
            '{"jsonrpc":"2.0","method":0,"id":3}',
            '{"jsonrpc":"1.0","method":"ping","id":4}',
        )
        self.assertEqual(len(results), 6)
        for r in results:
            self.assertIsNone(r["id"])
            self.assertEqual(r["error"]["code"], -32600)

    def test_null_and_fractional_ids_are_requests(self):
        replies = self.exchange(
            '{"jsonrpc":"2.0","id":null,"method":"ping"}', request(2.5, "ping")
        )
        self.assertEqual([r["id"] for r in replies], [None, 2.5])
        self.assertTrue(all(r["result"] == {} for r in replies))

    def test_nonfinite_and_duplicate_input_recovery(self):
        replies = self.exchange(
            "{",
            "NaN",
            "Infinity",
            '{"id":1e999}',
            '{"method":"ping","method":"never-show"}',
            request(6, "ping"),
        )
        self.assertEqual([r["error"]["code"] for r in replies[:-1]], [-32700] * 5)
        self.assertEqual(replies[-1]["result"], {})

    def test_malformed_params_after_initialize(self):
        bad = [
            '{"jsonrpc":"2.0","method":"tools/call","params":[],"id":1}',
            request(2, "tools/call", name="server_matrix", arguments=None),
            request(3, "tools/call", name=[]),
            request(4, "tools/list", cursor="abc"),
            call(5, "server_matrix", workspace_only=True),
            call(6, "server_matrix", workspace="here", workspace_only="there"),
            call(7, "server_matrix", probe=True),
            call(8, "check_configs", jobs=33),
            call(9, "audit_tokens", budget=False),
            call(10, "scan_configs", client="unknown"),
            call(11, "never-show"),
            call(12, "diff_configs", source="   ", target="cursor"),
        ]
        init, *replies = self.exchange(*initialize(), *bad)
        self.assertIn("result", init)
        self.assertEqual([r["error"]["code"] for r in replies], [-32602] * len(bad))

    def test_catalog_selection_and_live_schemas(self):
        _, reply = self.exchange(*initialize(), request(3, "tools/list"))
        tools = reply["result"]["tools"]
        self.assertEqual(len(tools), len(TOOLS))
        for tool in tools:
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertFalse(schema["additionalProperties"])
            props = schema["properties"]
            if tool["name"] == "list_rules":
                self.assertEqual(set(props), {"code"})
                self.assertFalse(schema["required"])
                self.assertTrue(tool["annotations"]["readOnlyHint"])
            elif tool["name"] == "inspect_client_capabilities":
                self.assertEqual(set(props), {"client"})
                self.assertEqual(len(props["client"]["enum"]), 17)
                self.assertTrue(tool["annotations"]["readOnlyHint"])
            elif tool["name"] == "diff_configs":
                self.assertEqual(set(schema["required"]), {"source", "target"})
                self.assertEqual(set(props), {"source", "target"})
            elif tool["name"] == "plan_edit":
                self.assertEqual(set(schema["required"]), {"target", "server", "patch"})
                self.assertTrue(tool["annotations"]["readOnlyHint"])
            elif tool["name"] == "plan_fix":
                self.assertEqual(set(schema["required"]), {"target"})
                self.assertTrue(tool["annotations"]["readOnlyHint"])
            elif tool["name"] == "plan_sync":
                self.assertEqual(set(schema["required"]), {"source", "target"})
                self.assertTrue(tool["annotations"]["readOnlyHint"])
            else:
                self.assertEqual(len(props["client"]["enum"]), 17)
                self.assertIn("workspace_only", props)
                self.assertEqual(
                    "jobs" in props, tool["name"] in {"check_configs", "audit_tokens"}
                )
                self.assertEqual("probe" in props, tool["name"] == "check_configs")
            if tool["name"] == "server_matrix":
                self.assertTrue(tool["annotations"]["readOnlyHint"])

    def test_server_matrix_real_stdio(self):
        path = self.root / ".cursor/mcp.json"
        path.parent.mkdir()
        path.write_text('{"mcpServers":{"one":{"command":"never-show"}}}')
        _, reply = self.exchange(
            *initialize(), call(3, "server_matrix", workspace_only=str(self.root))
        )
        matrix = reply["result"]["structuredContent"]
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), matrix)
        self.assertEqual(matrix["rows"], [{"server": "one", "cells": {"cursor": "ok"}}])

    def _in_memory(self, raw):
        with patch("sys.stdin") as stdin, patch("sys.stdout") as stdout:
            stdin.buffer, stdout.buffer = io.BytesIO(raw), io.BytesIO()
            self.assertEqual(serve(), 0)
            responses = stdout.buffer.getvalue()
        self.assertNotIn(b"never-show", responses)
        return [json.loads(row) for row in responses.splitlines()]

    def test_unexpected_handler_error_is_private_and_recoverable(self):
        lines = [
            *initialize(),
            call(1, "scan_configs"),
            call(2, "scan_configs"),
            request(3, "ping"),
        ]
        with patch(
            "mcp_remedy.mcp_server._run_tool",
            side_effect=[KeyError("Bearer never-show opaque-never-show"), {"configs": []}],
        ):
            _, error, good, ping = self._in_memory("\n".join(lines).encode())
        self.assertTrue(error["result"]["isError"])
        self.assertIn("REDACTED", error["result"]["content"][0]["text"])
        self.assertFalse(good["result"]["isError"])
        self.assertEqual(ping["result"], {"resultType": "complete"})

    def test_invalid_handler_output_cannot_break_stream(self):
        lines = [*initialize(), call(1, "check_configs"), request(2, "ping")]
        with patch("mcp_remedy.mcp_server._run_tool", return_value={"bad": float("nan")}):
            _, error, ping = self._in_memory("\n".join(lines).encode())
        self.assertTrue(error["result"]["isError"])
        self.assertEqual(ping["id"], 2)

    def test_overlong_line_drained_and_bad_utf8_rejected(self):
        with patch("mcp_remedy.mcp_server.MAX_MESSAGE", 256):
            too_long, invalid, ping = self._in_memory(
                b"x" * 1024 + b"\n\xff\n" + request(5, "ping").encode()
            )
        self.assertEqual(too_long["error"]["code"], -32600)
        self.assertEqual(invalid["error"]["code"], -32700)
        self.assertEqual(ping["result"], {})

    def test_old_protocol_and_missing_original_backup(self):
        folder = self.root / ".kiro/settings"
        folder.mkdir(parents=True)
        (folder / "mcp.json.bak.20260101-101010").write_text("never-show")
        init, listing = self.exchange(
            *initialize("2024-11-05"), call(1, "list_backups", client="kiro")
        )
        self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
        self.assertNotIn("structuredContent", listing["result"])
        self.assertEqual(len(json.loads(listing["result"]["content"][0]["text"])["backups"]), 1)
