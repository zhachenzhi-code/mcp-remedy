"""Tests for the diagnostic rule catalog, list_rules MCP tool, and endpoint validation."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from mcp_remedy.cli import build_parser, main
from mcp_remedy.completion import generate_completion
from mcp_remedy.endpoints import origin, sse_endpoint, valid_http_url
from mcp_remedy.rules import RULES, get_rule, list_rules


class RuleCatalogAndSecurityTests(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_rules_cli_table_single_json_and_typo_suggestion(self) -> None:
        code, table_out = self._run(["--no-color", "rules"])
        self.assertEqual(code, 0)
        self.assertIn("WIN001", table_out)
        self.assertIn("PROBE001", table_out)

        code, single_out = self._run(["--no-color", "rules", "win001"])
        self.assertEqual(code, 0)
        self.assertIn("Windows batch runner", single_out)
        self.assertIn("Remediation", single_out)

        code, json_out = self._run(["--no-color", "rules", "MCP007", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(json_out)
        self.assertEqual(payload["rule"]["code"], "MCP007")

        code, all_json = self._run(["--no-color", "rules", "--json"])
        self.assertEqual(code, 0)
        all_payload = json.loads(all_json)
        self.assertEqual(len(all_payload["rules"]), len(RULES))

        code, err_out = self._run(["--no-color", "rules", "WIN009"])
        self.assertEqual(code, 2)
        self.assertIn("Did you mean", err_out)

    def test_get_rule_and_list_rules_api(self) -> None:
        self.assertEqual(get_rule(" sec001 ").code, "SEC001")
        self.assertEqual(list_rules("dup001")["rule"]["code"], "DUP001")
        with self.assertRaises(ValueError):
            get_rule("ZZZ999")

    def test_mcp_serve_list_rules_live_stdio(self) -> None:
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_rules", "arguments": {"code": "win001"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_rules", "arguments": {"code": "BAD999"}},
            },
        ]
        stdin_payload = "".join(json.dumps(msg) + "\n" for msg in messages)
        completed = subprocess.run(
            [sys.executable, "-m", "mcp_remedy", "serve"],
            input=stdin_payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
        by_id = {r["id"]: r for r in responses if "id" in r}
        self.assertIn(1, by_id)
        self.assertIn(2, by_id)
        self.assertFalse(by_id[2]["result"].get("isError", False))
        rule_payload = json.loads(by_id[2]["result"]["content"][0]["text"])
        self.assertEqual(rule_payload["rule"]["code"], "WIN001")

        self.assertIn(3, by_id)
        self.assertTrue(by_id[3]["result"].get("isError", False))

    def test_sarif_report_includes_catalog_rule_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "mcp.json"
            sarif = Path(tmp) / "findings.sarif"
            cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "bad": {"url": "https://example.org:0/mcp#frag"},
                        }
                    }
                ),
                encoding="utf-8",
            )
            code, _ = self._run(
                ["--no-color", "check", "--file", str(cfg), "--report", str(sarif)]
            )
            self.assertEqual(code, 1)
            doc = json.loads(sarif.read_text(encoding="utf-8"))
            rules = doc["runs"][0]["tool"]["driver"]["rules"]
            rule_ids = {r["id"]: r for r in rules}
            self.assertIn("MCP007", rule_ids)
            self.assertIn("shortDescription", rule_ids["MCP007"])

    def test_endpoints_strict_validation(self) -> None:
        self.assertTrue(valid_http_url("https://mcp.example.org/v1"))
        self.assertFalse(valid_http_url("https://user:pass@mcp.example.org/v1"))
        self.assertTrue(
            valid_http_url("https://user:pass@mcp.example.org/v1", allow_credentials=True)
        )
        self.assertFalse(valid_http_url("https://mcp.example.org:0/v1"))
        self.assertFalse(valid_http_url("https://mcp.example.org/v1#frag"))
        self.assertFalse(valid_http_url("https://mcp.example.org/v1\\bad"))
        self.assertEqual(origin("http://127.0.0.1:8080/mcp"), ("http", "127.0.0.1", 8080))
        self.assertEqual(
            sse_endpoint("https://mcp.example.org/sse", "/messages?id=1"),
            "https://mcp.example.org/messages?id=1",
        )
        with self.assertRaises(ValueError):
            sse_endpoint("https://mcp.example.org/sse", "https://evil.example.net/messages")

    def test_completion_includes_rules_and_codes(self) -> None:
        parser = build_parser()
        for shell in ("bash", "zsh", "powershell"):
            script = generate_completion(parser, shell)
            self.assertIn("rules", script)
            self.assertIn("WIN001", script)
            self.assertIn("MCP007", script)


if __name__ == "__main__":
    unittest.main()
