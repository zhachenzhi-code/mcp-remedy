from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from mcp_remedy.backup import list_backups_for_config, restore_backup
from mcp_remedy.cli import main
from mcp_remedy.diagnostics import diagnose_drift
from mcp_remedy.discovery import discover_configs
from mcp_remedy.models import ClientConfig, HandshakeResult, ServerSpec, ToolSchema
from mcp_remedy.parsers import load_client_config, save_servers_to_config
from mcp_remedy.report import redact_secrets, render_html_report, render_markdown_report
from mcp_remedy.tokens import audit_probes

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


class TestV02Features(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_zed_and_continue_parsers_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zed_path = root / "Zed" / "settings.json"
            zed_path.parent.mkdir(parents=True)
            zed_path.write_text(json.dumps({"theme": "One Dark"}), encoding="utf-8")

            servers = {
                "demo": ServerSpec(
                    name="demo",
                    transport="stdio",
                    command="uvx",
                    args=["demo-mcp"],
                    env={"DEBUG": "1"},
                )
            }
            save_servers_to_config(
                zed_path, "json_zed_context_servers", servers, backup=False
            )
            zed_raw = json.loads(zed_path.read_text(encoding="utf-8"))
            self.assertEqual(zed_raw["theme"], "One Dark")
            self.assertEqual(
                zed_raw["context_servers"]["demo"]["command"]["path"], "uvx"
            )

            zed_cfg = ClientConfig(
                client_id="zed",
                client_name="Zed",
                path=zed_path,
                config_format="json_zed_context_servers",
                exists=True,
            )
            load_client_config(zed_cfg)
            self.assertIsNone(zed_cfg.parse_error)
            self.assertEqual(zed_cfg.servers["demo"].command, "uvx")
            self.assertEqual(zed_cfg.servers["demo"].args, ["demo-mcp"])

            cont_path = root / ".continue" / "config.json"
            save_servers_to_config(
                cont_path, "json_continue_mcp", servers, backup=False
            )
            cont_cfg = ClientConfig(
                client_id="continue",
                client_name="Continue",
                path=cont_path,
                config_format="json_continue_mcp",
                exists=True,
            )
            load_client_config(cont_cfg)
            self.assertIsNone(cont_cfg.parse_error)
            self.assertIn("demo", cont_cfg.servers)
            self.assertEqual(cont_cfg.servers["demo"].command, "uvx")

    def test_discover_new_clients(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            appdata = home / "AppData" / "Roaming"
            cline_path = (
                appdata
                / "Code"
                / "User"
                / "globalStorage"
                / "saoudrizwan.claude-dev"
                / "settings"
                / "cline_mcp_settings.json"
            )
            cline_path.parent.mkdir(parents=True)
            cline_path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

            roo_path = (
                appdata
                / "Code"
                / "User"
                / "globalStorage"
                / "rooveterinaryinc.roo-cline"
                / "settings"
                / "mcp_settings.json"
            )
            roo_path.parent.mkdir(parents=True)
            roo_path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

            zed_path = appdata / "Zed" / "settings.json"
            zed_path.parent.mkdir(parents=True)
            zed_path.write_text(json.dumps({"context_servers": {}}), encoding="utf-8")

            found = discover_configs(
                platform="win32", home=home, env={"APPDATA": str(appdata)}
            )
            ids = {c.client_id for c in found}
            self.assertTrue({"cline", "roo-code", "zed"}.issubset(ids))

    def test_drift_detection(self) -> None:
        cfg_a = ClientConfig(
            client_id="cursor",
            client_name="Cursor",
            path=Path("a.json"),
            config_format="json_mcp_servers",
            exists=True,
            servers={
                "github": ServerSpec(
                    name="github", transport="stdio", command="npx", args=["-y", "v1"]
                )
            },
        )
        cfg_b = ClientConfig(
            client_id="codex",
            client_name="Codex CLI",
            path=Path("b.toml"),
            config_format="toml_codex",
            exists=True,
            servers={
                "github": ServerSpec(
                    name="github", transport="stdio", command="npx", args=["-y", "v2"]
                )
            },
        )
        issues = diagnose_drift([cfg_a, cfg_b])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].code, "DUP001")
        self.assertEqual(issues[0].server_name, "github")

    def test_token_audit_and_duplicate_tools(self) -> None:
        p1 = HandshakeResult(
            server_name="srv_a",
            client_id="cursor",
            transport="stdio",
            ok=True,
            latency_ms=42.0,
            tool_count=2,
            tool_names=["search", "huge_tool"],
            tools=[
                ToolSchema(name="search", estimated_tokens=120),
                ToolSchema(name="huge_tool", estimated_tokens=650),
            ],
            estimated_tokens=770,
        )
        p2 = HandshakeResult(
            server_name="srv_b",
            client_id="cursor",
            transport="stdio",
            ok=True,
            latency_ms=30.0,
            tool_count=1,
            tool_names=["search"],
            tools=[ToolSchema(name="search", estimated_tokens=100)],
            estimated_tokens=100,
        )
        report = audit_probes([p1, p2], budget=800, heavy_tool_threshold=400)
        self.assertEqual(report.total_tokens, 870)
        self.assertEqual(report.grade, "D")
        self.assertEqual(len(report.heavy_tools), 1)
        self.assertEqual(report.heavy_tools[0][1].name, "huge_tool")
        self.assertEqual(len(report.duplicate_tools), 1)
        self.assertEqual(report.duplicate_tools[0].tool_name, "search")

    def test_audit_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "mcp.json"
            cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "healthy": {
                                "command": sys.executable,
                                "args": [FAKE_SERVER, "--mode", "healthy"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            code, out = self._run_cli(
                ["--no-color", "audit", "--file", str(cfg), "--json"]
            )
            self.assertEqual(code, 0, out)
            data = json.loads(out)
            self.assertEqual(data["audit"]["total_tools"], 2)
            self.assertGreater(data["audit"]["total_tokens"], 0)
            self.assertEqual(data["audit"]["grade"], "A")

    def test_backup_list_and_restore_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "mcp.json"
            original = {"mcpServers": {"fs": {"command": " npx ", "args": ["demo"]}}}
            cfg_path.write_text(json.dumps(original), encoding="utf-8")

            # Run fix to generate a backup and mutate file
            code, _ = self._run_cli(["--no-color", "fix", "--file", str(cfg_path)])
            self.assertEqual(code, 0)
            self.assertNotEqual(json.loads(cfg_path.read_text(encoding="utf-8")), original)

            # Verify backup listing
            cfg = ClientConfig(
                client_id="custom",
                client_name="Custom",
                path=cfg_path,
                config_format="json_mcp_servers",
                exists=True,
            )
            backups = list_backups_for_config(cfg)
            self.assertEqual(len(backups), 1)

            # Restore via CLI
            code, out = self._run_cli(
                ["--no-color", "restore", "--file", str(cfg_path), "--json"]
            )
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertIsNotNone(payload["pre_restore_snapshot"])
            self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8")), original)

    def test_redacted_markdown_and_html_reports(self) -> None:
        leaked = "Error with sk-proj-abcdef1234567890xyz and Bearer tok_secret_value_12345"
        redacted = redact_secrets(leaked)
        self.assertNotIn("sk-proj-abcdef1234567890xyz", redacted)
        self.assertNotIn("tok_secret_value_12345", redacted)
        self.assertIn("***REDACTED***", redacted)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "mcp.json"
            md_out = Path(tmp) / "report.md"
            html_out = Path(tmp) / "report.html"
            cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "healthy": {
                                "command": sys.executable,
                                "args": [FAKE_SERVER, "--mode", "healthy"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            code_md, _ = self._run_cli(
                [
                    "--no-color",
                    "check",
                    "--file",
                    str(cfg),
                    "--probe",
                    "--report",
                    str(md_out),
                ]
            )
            self.assertEqual(code_md, 0)
            self.assertTrue(md_out.is_file())
            md_text = md_out.read_text(encoding="utf-8")
            self.assertIn("# MCP Remedy Diagnostic Report", md_text)
            self.assertIn("## Context Token Audit", md_text)

            code_html, _ = self._run_cli(
                [
                    "--no-color",
                    "check",
                    "--file",
                    str(cfg),
                    "--probe",
                    "--report",
                    str(html_out),
                ]
            )
            self.assertEqual(code_html, 0)
            self.assertTrue(html_out.is_file())
            html_text = html_out.read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", html_text)
            self.assertIn("MCP Remedy Diagnostic Report", html_text)


if __name__ == "__main__":
    unittest.main()
