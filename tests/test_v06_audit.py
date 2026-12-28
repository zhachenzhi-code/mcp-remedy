"""Audit the same compact JSON through offline and live paths."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from mcp_remedy.cli import main
from mcp_remedy.counting import parse_window
from mcp_remedy.tokens import estimate_tool_tokens


class AuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "tools.json"
        self.tool = {
            "name": "search",
            "description": "查找用户 <|endoftext|> private-example",
            "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
            "annotations": {"readOnlyHint": True},
        }
        self.write([self.tool])

    def write(self, data, path=None):
        (path or self.file).write_text(json.dumps(data), encoding="utf-8-sig")

    def audit(self, *args, status=0, offline=True, output_json=True):
        opts = ["audit"]
        if offline:
            opts.extend(["--schema-file", str(self.file)])
        if output_json:
            opts.append("--json")
        stream = io.StringIO()
        with redirect_stdout(stream):
            rc = main([*opts, *map(str, args)])
        text = stream.getvalue()
        self.assertEqual(rc, status, text)
        return json.loads(text) if output_json else text

    def test_supported_shapes_and_no_launch(self):
        with (
            patch("mcp_remedy.cli.discover_configs") as discover,
            patch("subprocess.Popen") as launch,
            patch("socket.getaddrinfo") as dns,
        ):
            for data in (
                [self.tool],
                {"tools": [self.tool]},
                {"jsonrpc": "2.0", "id": 2, "result": {"tools": [self.tool]}},
            ):
                self.write(data)
                payload = self.audit()
                self.assertTrue(payload["complete"])
                self.assertEqual(payload["source"], "offline")
                self.assertEqual(
                    payload["audit"]["total_tokens"], estimate_tool_tokens(self.tool)
                )
                self.assertNotIn("private-example", str(payload))
            discover.assert_not_called()
            launch.assert_not_called()
            dns.assert_not_called()

    def test_invalid_inputs_and_partial_pages(self):
        target = self.root / "out.json"
        for data in (
            None,
            {},
            [{"name": ""}],
            [{"name": "bad\nname"}],
            [1],
            {"tools": [], "nextCursor": "more"},
            {"error": {}, "result": {"tools": []}},
            {"mcpServers": {"x": {"command": "unused"}}},
        ):
            self.write(data)
            self.audit("--snapshot", target, status=2)
            self.assertFalse(target.exists())
        for raw in ('{"tools":[],"tools":[]}', "[NaN]", "x" * 4194305):
            self.file.write_text(raw, encoding="utf8")
            self.audit(status=2)

    def test_mixed_sources_rejected(self):
        with patch("mcp_remedy.commands.audit.probe_configs") as probe:
            for opts in (
                ("--file", self.file),
                ("--client", "cursor"),
                ("--server", "x"),
                ("--workspace-only", self.root),
                ("--schema-file", self.file),
            ):
                self.audit(*opts, status=2)
            probe.assert_not_called()

    def test_strict_budget_boundary_and_multiple_files(self):
        t = estimate_tool_tokens(self.tool)
        self.audit("--budget", t, "--strict")
        self.audit("--budget", t - 1, "--strict", status=1)
        second = self.root / "second.json"
        self.write({"tools": [self.tool]}, second)
        report = self.audit("--schema-file", second, "--strict", status=1)["audit"]
        self.assertEqual(report["total_tokens"], t * 2)
        self.assertEqual(report["duplicate_tools"][0]["tool_name"], "search")
        self.assertEqual(report["recommendations"][0]["share_pct"], 50)

    def test_context_and_recommendations(self):
        self.write([{**self.tool, "description": "中" * 600}])
        for window, size in (
            ("128K", 128000),
            ("200k", 200000),
            ("1M", 1000000),
            ("32768", 32768),
        ):
            data = self.audit("--context-window", window)["audit"]
            self.assertEqual(data["context_window"], size)
            self.assertEqual(data["context_pct"], round(data["total_tokens"] * 100 / size, 4))
            top, desc = data["recommendations"]
            self.assertEqual(top["tokens"], data["total_tokens"])
            self.assertEqual(desc["description_tokens"], 400)
            self.assertEqual(desc["tool"], "search")
        text = self.audit(output_json=False)
        self.assertIn("Shorten", text)
        self.assertIn("128,000", text)
        for bad in ("0", "-128K", "1.1", "K", "200MB", ""):
            with self.assertRaises(ValueError):
                parse_window(bad)

    def test_no_tools(self):
        self.write([])
        data = self.audit("--strict")["audit"]
        self.assertEqual(data["total_tokens"], 0)
        self.assertEqual(data["recommendations"], [])

    def test_fallback_and_enforced_exact(self):
        with (
            patch.dict(os.environ, {"TIKTOKEN_CACHE_DIR": str(self.root)}),
            patch("socket.getaddrinfo") as dns,
        ):
            data = self.audit("--tokenizer", "cl100k_base")["audit"]
            self.assertEqual(data["count_mode"], "estimated")
            self.assertIn("cl100k_base", data["tokenizer_warning"])
            self.audit("--require-exact", status=2)
            dns.assert_not_called()

    def test_exact_count_and_baseline_mismatch(self):
        fake = Mock()
        fake.encode_ordinary.side_effect = lambda s: list(s)
        baseline = self.root / "precise.json"
        with patch("mcp_remedy.counting._encoding", return_value=fake):
            data = self.audit("--tokenizer", "o200k_base", "--snapshot", baseline)["audit"]
            self.assertEqual(data["count_mode"], "exact")
            serialized = json.dumps(self.tool, ensure_ascii=False, separators=(",", ":"))
            self.assertEqual(data["total_tokens"], len(serialized))
            self.assertEqual(json.loads(baseline.read_bytes())["tokenizer"], "o200k_base")
            self.audit("--tokenizer", "cl100k_base", "--baseline", baseline, status=2)
            self.audit("--baseline", baseline, status=2)
            self.audit("--require-exact", "--baseline", baseline)

    def test_exact_live_probes(self):
        fake = Mock()
        fake.encode_ordinary.return_value = [1, 2, 3]
        server = {
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("fake_mcp_server.py").resolve())],
        }
        self.write({"mcpServers": {"a": server, "b": server}})
        with patch("mcp_remedy.counting._encoding", return_value=fake):
            report = self.audit("--file", self.file, "--require-exact", "-j", 2, offline=False)[
                "audit"
            ]
        self.assertGreater(report["total_tools"], 0)
        self.assertEqual(report["total_tokens"], report["total_tools"] * 3)

    def test_multiple_baselines_and_old_v1(self):
        tiny = self.root / "tiny.json"
        large = self.root / "large.json"
        self.audit("--snapshot", tiny)
        data = json.loads(tiny.read_bytes())
        self.assertNotIn("private-example", str(data))
        data.pop("tokenizer")
        self.write(data, tiny)
        self.write([self.tool, {**self.tool, "name": "extra"}])
        self.audit("--snapshot", large)
        opts = ["--baseline", large, "--baseline", tiny, "--max-growth", 0]
        payload = self.audit(*opts, status=1)
        self.assertTrue(payload["growth_exceeded"])
        self.assertEqual([d["growth_exceeded"] for d in payload["comparisons"]], [False, True])
        self.assertIsNone(payload["comparison"])
        self.assertEqual(
            self.audit(*opts, status=1, output_json=False).count("Token change"), 2
        )
        self.assertEqual(self.audit("--baseline", large)["comparison"]["delta"], 0)

    def test_bad_second_baseline_stops_live_probe(self):
        snap = self.root / "first.json"
        self.audit("--snapshot", snap)
        self.write({"mcpServers": {"example": {"command": "ignored"}}})
        with patch("subprocess.Popen") as launch:
            self.audit(
                "--file",
                self.file,
                "--baseline",
                snap,
                "--baseline",
                self.file,
                offline=False,
                status=2,
            )
            launch.assert_not_called()

    def test_mcp_audit_uses_selected_counter(self):
        from mcp_remedy.mcp_server import _run_tool

        server = {
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("fake_mcp_server.py").resolve())],
        }
        self.write({"mcpServers": {"a": server}}, self.root / ".mcp.json")
        fake = Mock()
        fake.encode_ordinary.return_value = [1, 2, 3]
        with patch("mcp_remedy.counting._encoding", return_value=fake):
            report = _run_tool(
                "audit_tokens",
                {
                    "workspace_only": str(self.root),
                    "tokenizer": "cl100k_base",
                    "context_window": 200000,
                },
            )["audit"]
        self.assertEqual(report["context_window"], 200000)
        self.assertEqual(report["tokenizer"], "cl100k_base")
        self.assertGreater(report["total_tools"], 0)
        self.assertEqual(report["total_tokens"], report["total_tools"] * 3)

    def test_corrupt_cache_cannot_trigger_download(self):
        # Cache is checked before calling the optional library, even if installed.
        fake = Mock()
        (self.root / "fb374d419588a4632f3f557e76b4b70aebbca790").write_bytes(b"corrupt")
        with (
            patch.dict(sys.modules, {"tiktoken": fake}),
            patch.dict(os.environ, {"TIKTOKEN_CACHE_DIR": str(self.root)}),
        ):
            self.assertEqual(
                self.audit("--encoding", "o200k_base")["audit"]["count_mode"], "estimated"
            )
            fake.get_encoding.assert_not_called()
