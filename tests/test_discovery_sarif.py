"""Discovery precedence and GitHub code scanning reports."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy import __version__
from mcp_remedy.cli import main
from mcp_remedy.discovery import discover_configs, get_primary_config_path
from mcp_remedy.models import ClientConfig, DiagnosticIssue, HandshakeResult, ServerSpec
from mcp_remedy.report import render_sarif_report


class DiscoveryReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.project = self.home / "project"

    def test_new_global_and_workspace_locations(self):
        locations = {
            "antigravity": ".gemini/config/mcp_config.json",
            "trae": "AppData/Roaming/Trae/User/mcp.json",
            "amazon-q": ".aws/amazonq/mcp.json",
            "kiro": ".kiro/settings/mcp.json",
        }
        for rel in (
            *locations.values(),
            "project/.kiro/settings/mcp.json",
            "project/.trae/mcp.json",
        ):
            path = self.home / rel
            path.parent.mkdir(parents=True)
            path.write_text('{"mcpServers":{"demo":{"command":"ok"}}}')
        opts = {"platform": "win32", "home": self.home, "env": {}}
        for client, rel in locations.items():
            path, fmt, _ = get_primary_config_path(client, **opts)
            self.assertEqual(path, self.home / rel)
            self.assertEqual(fmt, "json_mcp_servers")
        found = discover_configs(workspace=self.project, **opts)
        self.assertEqual(len(found), 6)
        self.assertTrue(all("demo" in c.servers for c in found))
        workspace = discover_configs(workspace=self.project, workspace_only=True, **opts)
        self.assertEqual({c.client_id for c in workspace}, {"kiro", "trae"})
        other = self.home / ".gemini/antigravity/mcp_config.json"
        other.parent.mkdir()
        other.write_text("{}")
        self.assertEqual(len(discover_configs(clients=["antigravity"], **opts)), 2)
        with self.assertRaisesRegex(ValueError, "Multiple configs"):
            get_primary_config_path("antigravity", **opts)

    def test_trae_per_platform(self):
        for platform, rel in [("darwin", "Library/Application Support"), ("linux", "xdg")]:
            path, _, _ = get_primary_config_path(
                "trae",
                platform=platform,
                home=self.home,
                env={"XDG_CONFIG_HOME": str(self.home / "xdg")},
            )
            self.assertEqual(path, self.home / rel / "Trae/User/mcp.json")

    def test_check_sarif_redaction_rules_and_locations(self):
        self.project.mkdir()
        path = self.project / "bad #config.json"
        secret = "hidden-credential-test"
        servers = {
            "bad": {"command": "missing-" + secret, "env": {"MY_TOKEN": secret}},
            "other": {"command": "missing-another-test-binary"},
            "off": {"command": sys.executable, "disabled": True},
        }
        path.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
        report = self.project / "findings.sarif"
        out = io.StringIO()
        with patch.object(Path, "cwd", return_value=self.project), redirect_stdout(out):
            status = main(
                ["check", "--file", str(path), "--report", str(report), "--probe", "--json"]
            )
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(out.getvalue())["report_path"], str(report))
        content = report.read_text(encoding="utf-8")
        self.assertNotIn(secret, content + out.getvalue())
        log = json.loads(content)
        self.assertEqual(log["version"], "2.1.0")
        run = log["runs"][0]
        driver = run["tool"]["driver"]
        self.assertEqual(driver["name"], "mcp-remedy")
        self.assertEqual(driver["version"], __version__)
        results = run["results"]
        ids = [rule["id"] for rule in driver["rules"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), {r["ruleId"] for r in results})
        levels = {r["ruleId"]: r["level"] for r in results}
        self.assertEqual(levels["MCP005"], "error")
        self.assertEqual(levels["MCP010"], "note")
        self.assertEqual(levels["SEC001"], "warning")
        self.assertEqual(levels["PROBE001"], "error")
        for r in results:
            self.assertTrue(r["message"]["text"])
            loc = r["locations"][0]["physicalLocation"]["artifactLocation"]
            self.assertEqual(loc["uri"], "bad%20%23config.json")
            self.assertIn(loc["uriBaseId"], run["originalUriBaseIds"])
            self.assertGreater(r["locations"][0]["physicalLocation"]["region"]["startLine"], 1)
        self.assertFalse(list(self.home.rglob(".mcp-remedy-*")))

    def test_empty_global_overrides_fall_back_to_home(self):
        env = {
            "APPDATA": "",
            "XDG_CONFIG_HOME": "relative",
            "CODEX_HOME": "",
            "COPILOT_HOME": ".",
        }
        for client in ["vscode", "copilot", "opencode", "codex"]:
            path, _, _ = get_primary_config_path(
                client, platform="win32", home=self.home, env=env
            )
            self.assertTrue(path.is_relative_to(self.home))

    def test_workspace_link_outside_root_fails_closed(self):
        self.project.mkdir()
        outside = self.home / "outside.json"
        outside.write_text("{}")
        original = Path.resolve

        def resolve(path):
            return outside if path.name == ".mcp.json" else original(path)

        with (
            patch.object(Path, "resolve", resolve),
            self.assertRaisesRegex(ValueError, "outside"),
        ):
            discover_configs(
                workspace=self.project, workspace_only=True, clients=["claude-code"]
            )

    def test_sarif_rule_indices_and_escaped_messages(self):
        path = str(self.home / "a file.json")
        issues = [
            DiagnosticIssue(code, level, "Problem {0}", "cursor", path, "example")
            for code, level in [("A", "info"), ("B", "warning"), ("A", "info")]
        ]
        report = json.loads(render_sarif_report([], issues, []))
        self.assertEqual(report["$schema"], "https://json.schemastore.org/sarif-2.1.0.json")
        self.assertEqual(report["version"], "2.1.0")
        self.assertEqual(len(report["runs"]), 1)
        run = report["runs"][0]
        rules = run["tool"]["driver"]["rules"]
        self.assertEqual(len(rules), 2)
        self.assertEqual(len(run["results"]), 3)
        for result in run["results"]:
            rule = rules[result["ruleIndex"]]
            self.assertEqual(rule["id"], result["ruleId"])
            self.assertEqual(rule["defaultConfiguration"]["level"], result["level"])
            self.assertIn("{{0}}", result["message"]["text"])
            loc = result["locations"][0]["physicalLocation"]
            self.assertTrue(loc["artifactLocation"]["uri"].endswith("a%20file.json"))
            self.assertGreaterEqual(loc["region"]["startLine"], 1)

    def test_sarif_masks_credentials_in_paths_messages_and_probes(self):
        path = self.home / "never-show-env.json"
        server = ServerSpec(
            "svc",
            "stdio",
            "demo",
            ["--password", "never-show-arg"],
            {"API_KEY": "never-show-env"},
        )
        cfg = ClientConfig(
            "cursor", "Cursor", path, "json_mcp_servers", servers={"svc": server}
        )
        issue = DiagnosticIssue(
            "SEC001",
            "warning",
            "See https://uid:p@never-show-pass@host/?api_key=never-show-query",
            "cursor",
            str(path),
            "svc",
            suggestion="--token never-show-flag",
        )
        probe = HandshakeResult(
            "svc",
            "cursor",
            "stdio",
            False,
            0,
            error="never-show-arg Bearer never-show-auth",
            stderr="never-show-stderr",
        )
        report = render_sarif_report([cfg], [issue], [probe])
        self.assertNotIn("never-show", report)
        results = json.loads(report)["runs"][0]["results"]
        self.assertEqual([r["ruleId"] for r in results], ["SEC001", "PROBE001"])
        self.assertIn("REDACTED", results[1]["message"]["text"])

    def test_clean_sarif_is_an_empty_run(self):
        run = json.loads(render_sarif_report([], [], []))["runs"][0]
        self.assertEqual(run["results"], [])
        self.assertEqual(run["tool"]["driver"]["rules"], [])
