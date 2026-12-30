"""Exercise the versioned interfaces without touching real profiles."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import main
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import resolve_endpoint
from mcp_remedy.mcp_server import TOOLS, Session, _run_tool
from mcp_remedy.policy import load_policy
from mcp_remedy.protocol import MCP_PROTOCOL_VERSION

try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = """version=1
ignore=["WIN003"]
[clients.localdev]
name="Local workspace"
path="sample.json"
format="json_mcp_servers"
[[rules]]
code="TEAM001"
field="env"
operator="missing"
value="TEAM_ID"
severity="error"
title="Team identity required"
client="localdev"
server="repo*"
remediation="Set the identity."
[[exceptions]]
code="TEAM001"
server="repo2"
client="localdev"
"""


class V1Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / ".mcp-remedy.toml"
        self.config.write_text(SAMPLE, encoding="utf8")
        self.client = self.root / "sample.json"
        self.client.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        name: {"command": sys.executable} for name in ["repo", "repo2", "other"]
                    }
                }
            ),
            encoding="utf8",
        )
        self.policy = load_policy(self.config)

    def cli(self, *args, status=0, policy=True):
        stream = io.StringIO()
        cmd = ["--config", str(self.config)] if policy else []
        with redirect_stdout(stream):
            rc = main([*cmd, *map(str, args)])
        self.assertEqual(rc, status, stream.getvalue()[:300])
        return json.loads(stream.getvalue())

    def test_private_rule_and_sarif(self):
        report = self.root / "test.sarif"
        data = self.cli("check", "--client", "localdev", "--report", report, "--json", status=1)
        self.assertEqual([i["server_name"] for i in data["issues"]], ["repo"])
        self.assertEqual(data["summary"]["errors"], 1)
        rule = json.loads(report.read_bytes())["runs"][0]["tool"]["driver"]["rules"][0]
        self.assertEqual(rule["id"], "TEAM001")
        self.assertIn("Set the identity", rule["help"]["text"])
        self.assertEqual(
            self.cli("rules", "TEAM001", "--json")["rule"]["title"], "Team identity required"
        )
        self.assertFalse(
            any(
                r["code"] == "TEAM001"
                for r in self.cli("rules", "--json", policy=False)["rules"]
            )
        )

    def test_scopes_and_explicit_opt_in(self):
        result = self.cli(
            "scan",
            "--config",
            self.config,
            "--workspace-only",
            self.root,
            "--json",
            policy=False,
        )
        self.assertEqual(result["configs"][0]["client_id"], "localdev")
        self.assertFalse(
            self.cli("scan", "--workspace-only", self.root, "--json", policy=False)["configs"]
        )
        other = self.root / "child"
        other.mkdir()
        self.assertFalse(self.cli("scan", "--workspace-only", other, "--json")["configs"])

    def test_invalid_policy_prevents_launch(self):
        for text in (
            "version=2",
            'version=1\nignore=["BAD"]',
            'version=1\nignore=["MCP001"]',
            'version=1\nshell="test"',
            'version=1\n[clients.cursor]\npath="sample.json"',
            SAMPLE.replace("sample.json", ".mcp-remedy.toml"),
            SAMPLE.replace("TEAM001", "SEC001"),
            SAMPLE.replace('field="env"', 'field="bad"'),
            SAMPLE.replace('operator="missing"', 'operator="execute"'),
        ):
            self.config.write_text(text, encoding="utf8")
            with patch("subprocess.Popen") as launch:
                self.cli("check", "--probe", "--json", status=2)
                launch.assert_not_called()

    def test_private_client_write_and_diff(self):
        dst = self.root / "dest.json"
        self.cli("sync", "--from", "localdev", "--to", dst, "--json")
        self.assertEqual(
            self.cli("diff", "--from", "localdev", "--to", dst, "--json")["differences"], []
        )
        before = self.client.read_bytes()
        self.cli("self-install", "--to", "localdev", "--dry-run", "--json")
        self.assertEqual(self.client.read_bytes(), before)

    def test_session_and_dashboard_isolation(self):
        session = Session(self.policy)
        self.assertIn(
            "localdev",
            session.tools["check_configs"]["inputSchema"]["properties"]["client"]["enum"],
        )
        self.assertNotIn(
            "localdev", TOOLS["check_configs"]["inputSchema"]["properties"]["client"]["enum"]
        )
        session.version = MCP_PROTOCOL_VERSION
        session.ready = True
        result = session.respond(
            {
                "id": 1,
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {"name": "check_configs", "arguments": {"client": "localdev"}},
            }
        )
        self.assertEqual(result["result"]["structuredContent"]["issues"][0]["code"], "TEAM001")
        d = Dashboard(
            lambda: [resolve_endpoint("localdev", extra=self.policy.clients)],
            policy=self.policy,
        )
        self.assertEqual(d.state()["issues"][0]["code"], "TEAM001")
        self.assertIn("TEAM001", d.export("sarif"))

    def test_contract_snapshots(self):
        import runpy

        frozen = runpy.run_path(str(ROOT / "tools/freeze_contracts.py"))["snapshots"]()
        for name, expected in frozen.items():
            self.assertEqual(self.cli("contract", name, policy=False), expected)
        self.assertEqual(set(frozen["tools"]["results"]), set(TOOLS))

    @unittest.skipUnless(Draft202012Validator, "install the dev extra for schema conformance")
    def test_schema_contracts(self):
        doc = self.cli("contract", "outputs")
        bundle = self.cli("contract", "bundle")
        for schema in (doc, bundle):
            Draft202012Validator.check_schema(schema)

        def validate(name, payload):
            schema = {"$defs": doc["$defs"], "$ref": "#/$defs/" + name}
            Draft202012Validator(schema).validate(payload)

        dst = self.root / "out.json"
        profile = self.root / "profile.json"
        opts = ["--client", "localdev"]
        cases = [
            ("scan", *opts),
            ("check", *opts),
            ("doctor", *opts),
            ("matrix", *opts),
            ("fix", *opts, "--dry-run"),
            ("enable", "repo", "--to", "localdev", "--dry-run"),
            ("disable", "repo", "--to", "localdev", "--dry-run"),
            ("remove", "repo", "--to", "localdev", "--dry-run"),
            ("edit", "repo", "--to", "localdev", "--add-arg=--flag", "--dry-run"),
            ("clients",),
            ("clients", "cursor"),
            ("snapshot-schema", *opts),
            ("templates",),
            ("rules",),
            ("rules", "TEAM001"),
            ("restore", *opts, "--list"),
            ("self-install", "--to", dst, "--dry-run"),
            ("add", "github", "--to", dst, "--dry-run"),
            ("sync", "--from", "localdev", "--to", dst),
            ("diff", "--from", "localdev", "--to", dst),
            ("export", "--from", "localdev", "--output", profile),
            ("import", profile, "--to", dst, "--dry-run"),
            ("audit", "--schema-file", ROOT / "docs/examples/tools.json"),
        ]
        for args in cases:
            code = int(args[0] in ("check", "doctor"))
            validate(args[0], self.cli(*args, "--json", status=code))
        self.assertEqual(
            {a[0] for a in cases} | {"call", "resource", "prompt"},
            {
                k
                for k, opts in self.cli("contract", "cli")["commands"].items()
                if any("--json" in row["flags"] for row in opts)
            },
        )
        Draft202012Validator(bundle).validate(json.loads(profile.read_bytes()))
        self.assertFalse(
            Draft202012Validator(bundle).is_valid(
                {"schema_version": 1, "servers": {"x": {"transport": "stdio", "url": "bad"}}}
            )
        )
        validate("error", self.cli("rules", "UNKNOWN", "--json", status=2))
        self.client.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "repo": {
                            "command": sys.executable,
                            "args": [str(ROOT / "tests/fake_mcp_server.py")],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        for flags in ([], ["--dry-run"]):
            validate(
                "call",
                self.cli("call", *opts, "--server", "repo", "--tool", "echo", "--json", *flags),
            )
        validate("resource", self.cli("resource", *opts, "--server", "repo", "--json"))
        validate("prompt", self.cli("prompt", *opts, "--server", "repo", "--json"))
        validate("check", self.cli("check", *opts, "--deep", "--json", status=1))
        validate("check", self.cli("check", *opts, "--deep", "--explain", "--json", status=1))
        validate("check", self.cli("check", *opts, "--explain", "--json", status=1))
        validate("doctor", self.cli("doctor", *opts, "--explain", "--json", status=1))
        validate("doctor", self.cli("doctor", *opts, "--why-tool", "echo", "--json", status=1))
        validate(
            "check",
            self.cli("check", *opts, "--probe", "--why-tool", "echo", "--json", status=1),
        )
        validate(
            "check",
            self.cli("check", *opts, "--probe", "--require-tool", "echo", "--json", status=1),
        )
        validate(
            "edit",
            self.cli("edit", "repo", "--to", "localdev", "--set-env", "MODE=v2", "--dry-run", "--json"),
        )
        validate(
            "mcpCheck",
            _run_tool(
                "check_configs",
                {"workspace_only": str(self.root), "explain": True, "why_tool": "echo"},
                self.policy,
            ),
        )
        validate(
            "explain",
            _run_tool(
                "explain_configs",
                {"workspace_only": str(self.root), "why_tool": "echo"},
                self.policy,
            ),
        )
        for tool, target in self.cli("contract", "tools")["results"].items():
            args = {"workspace_only": str(self.root)}
            if tool in ("list_rules", "inspect_client_capabilities"):
                args = {}
            elif tool in ("diff_configs", "plan_sync"):
                args = {"source": "localdev", "target": str(dst)}
            elif tool == "plan_edit":
                args = {
                    "target": "localdev",
                    "server": "repo",
                    "patch": {"add_args": ["--flag"]},
                }
            elif tool == "plan_fix":
                args = {"target": "localdev"}
            validate(target, _run_tool(tool, args, self.policy))
