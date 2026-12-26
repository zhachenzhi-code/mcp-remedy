from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import main
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.models import DiagnosticIssue, HandshakeResult
from mcp_remedy.redaction import redact_secrets
from mcp_remedy.report import render_html_report, render_markdown_report

SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())


class CLITests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "demo.json"
        self.server = {"command": sys.executable, "args": [SERVER]}

    def write(self, servers, path=None):
        p = path or self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"mcpServers": servers}), encoding="utf8")

    def cli(self, *args, code=0, as_json=True):
        out = io.StringIO()
        with redirect_stdout(out):
            result = main(["--no-color", *map(str, args), *(["--json"] if as_json else [])])
        self.assertEqual(result, code, out.getvalue())
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def test_diff_fields_only_and_sync(self):
        dst = self.root / "dest.json"
        self.write(
            {"new": {"command": "xyz"}, "x": {"command": "node", "env": {"KEY": "hide-1"}}}
        )
        self.write(
            {"old": {"command": "xyz"}, "x": {"command": "node", "env": {"KEY": "hide-2"}}}, dst
        )
        args = ["--from", self.path, "--to", dst]
        report = self.cli("diff", *args, code=1)
        self.assertNotIn("hide-", str(report))
        self.assertEqual(
            [d["status"] for d in report["differences"]],
            ["source_only", "target_only", "changed"],
        )
        self.assertEqual(report["differences"][-1]["fields"], ["env"])
        self.assertFalse(list(self.root.glob("*.bak.*")))
        self.cli("sync", *args, "--overwrite")
        self.assertEqual(len(self.cli("diff", *args, code=1)["differences"]), 1)
        self.assertEqual(self.cli("diff", "--from", dst, "--to", dst)["differences"], [])

    def test_json_error_paths(self):
        for command in ("scan", "check", "doctor", "audit", "fix", "restore"):
            result = self.cli(command, "--file", self.path, code=2)
            self.assertIn("error", result)
        self.write({"x": self.server})
        for opt, value in [
            ("--jobs", "0"),
            ("--jobs", "33"),
            ("--timeout", "nan"),
            ("--timeout", "inf"),
            ("--timeout", "-1"),
            ("--budget", 0),
            ("--heavy-threshold", -5),
            ("--server", "missing"),
        ]:
            with self.subTest(opt=opt, value=value):
                self.assertIn(
                    "error", self.cli("audit", "--file", self.path, opt, value, code=2)
                )

    def test_failures_are_visible_without_strict(self):
        self.path.write_text("{broken", encoding="utf8")
        self.assertTrue(self.cli("audit", "--file", self.path, code=1)["parse_errors"])
        self.assertIn("error", self.cli("fix", "--file", self.path, code=1))
        self.write(
            {
                "failed": {"command": sys.executable, "args": [SERVER, "--mode", "error"]},
                "ok": self.server,
            }
        )
        result = self.cli("audit", "--file", self.path, "-j", "2", code=1)
        self.assertEqual(result["audit"]["total_tools"], 2)
        self.assertEqual(result["failed_probes"][0]["server_name"], "failed")

    def test_missing_reference_and_untrusted_source_are_not_synced(self):
        self.write({"x": {"command": sys.executable, "args": "this-is-not-an-array"}})
        with patch("mcp_remedy.handshake.subprocess.Popen") as popen:
            output = self.cli("doctor", "--file", self.path, "--probe", code=1)
            self.assertIn("MCP008", [x["code"] for x in output["issues"]])
            popen.assert_not_called()
        dst = self.root / "out.json"
        self.cli("sync", "--from", self.path, "--to", dst, code=2)
        self.assertFalse(dst.exists())
        self.write({"x": self.server})
        self.cli("sync", "--from", self.path, "--to", dst, "--only", "typo", code=2)
        self.assertFalse(dst.exists())

    def test_workspace_only_isolation(self):
        home = self.root / "home"
        workspace = self.root / "project"
        self.write({"global": {"command": " global-cmd "}}, home / ".cursor/mcp.json")
        self.write({"local": {"command": " local-cmd "}}, workspace / ".cursor/mcp.json")
        args = ["--workspace-only", workspace, "--client", "cursor"]
        with patch.object(Path, "home", return_value=home):
            found = self.cli("scan", *args)["configs"]
            self.assertEqual([c["scope"] for c in found], ["workspace"])
            self.cli("fix", *args)
            self.assertIn(" global-cmd ", (home / ".cursor/mcp.json").read_text())
            self.assertNotIn(" local-cmd ", (workspace / ".cursor/mcp.json").read_text())
            self.assertEqual(len(self.cli("restore", *args, "--list")["backups"]), 1)
            self.cli("restore", *args)
            self.assertIn(" local-cmd ", (workspace / ".cursor/mcp.json").read_text())

    def test_refuse_ambiguous_or_unsafe_report_paths(self):
        self.write({"x": self.server})
        orig = self.path.read_bytes()
        self.cli("check", "--file", self.path, "--report", self.path, code=2)
        self.assertEqual(orig, self.path.read_bytes())
        self.cli("scan", "--file", self.path, "--client", "cursor", code=2)
        other = self.root / "input.md"
        other.write_bytes(orig)
        self.cli("check", "--file", other, "--report", other, code=2)
        self.assertEqual(orig, other.read_bytes())

    def test_url_arg_header_and_environment_redaction(self):
        self.write(
            {
                "remote": {
                    "url": " https://user:hide-password@host.test/api?foo=hide-query&a=hide-query2 ",
                    "headers": {"X-API-Key": "hide-header"},
                },
                "local": {
                    "command": " npx ",
                    "args": ["--token", "hide-arg", "--api-key=hide-inline"],
                    "env": {"ACCESS_KEY": "hide-env"},
                },
            }
        )
        for command in [["scan"], ["check"], ["fix", "--dry-run"]]:
            for as_json in (False, True):
                result = self.cli(
                    *command,
                    "--file",
                    self.path,
                    code=int(command[0] == "check"),
                    as_json=as_json,
                )
                self.assertNotIn("hide-", str(result))
        self.assertIn("hide-arg", self.path.read_text())
        cfg = load_custom_config(self.path)
        probe = HandshakeResult(
            "x|<img src=a>", "client", "http", False, 1, error="hide-header hide-env hide-arg"
        )
        issue = DiagnosticIssue("ERR", "error", "hide-env <img> ![a](img)", "client", "path")
        for render in (render_html_report, render_markdown_report):
            content = render([cfg], [issue], [probe])
            self.assertNotIn("hide-", content)
            self.assertNotIn("<img", content)
            if render is render_markdown_report:
                self.assertNotIn("![a]", content)

    def test_common_token_patterns(self):
        for text in [
            "Authorization: Bearer hide-abc",
            "--password hide-abc",
            "--token=hide-abc",
            "USER_SECRET=hide-abc",
            '{"password":"hide-abc"}',
            "Basic hide-abc",
            "postgres://admin:hide-abc@localhost/data",
            "https://x/?t=hide-abc",
        ]:
            self.assertNotIn("hide-", redact_secrets(text), text)

    def test_bad_endpoint_is_diagnostic(self):
        for url in ["http://[", "http://host:invalid", "http://x:123456", "file:///bad"]:
            self.write({"bad": {"url": url}})
            result = self.cli("check", "--file", self.path, code=1)
            self.assertEqual(result["issues"][0]["code"], "MCP007")

    def test_jsonrpc_secrets_from_server_stderr(self):
        code = "import sys,os;print(os.environ['SERVICE_TOKEN'],file=sys.stderr);sys.exit(2)"
        self.write(
            {
                "x": {
                    "command": sys.executable,
                    "args": ["-c", code],
                    "env": {"SERVICE_TOKEN": "hidden-test-value"},
                }
            }
        )
        for command in [["check", "--probe"], ["audit"]]:
            out = self.cli(*command, "--file", self.path, code=1)
            self.assertNotIn("hidden-test-value", str(out))
            self.assertIn("***REDACTED***", str(out))

    def test_codex_references_preserved_between_toml_files(self):
        source = self.root / "source.toml"
        source.write_text(
            '[mcp_servers.s]\nurl="https://example.test"\nbearer_token_env_var="TEST_TOKEN"\n',
            encoding="utf8",
        )
        dst = self.root / "out.toml"
        self.cli("sync", "--from", source, "--to", dst)
        self.assertIn("TEST_TOKEN", dst.read_text())
        self.cli("sync", "--from", source, "--to", self.path, code=2)
        self.assertFalse(self.path.exists())

    def test_unrelated_backup_requires_specific_target(self):
        backup = self.root / "external.bak"
        backup.write_bytes(b"{}")
        with (
            patch.object(Path, "home", return_value=self.root),
            patch.dict(os.environ, {"APPDATA": str(self.root), "CODEX_HOME": str(self.root)}),
        ):
            self.cli("restore", "--backup", backup, code=2)
            self.cli("restore", "--backup", backup, "--file", self.path)
            self.assertEqual(self.path.read_bytes(), b"{}")

    def test_snapshot_growth_and_removals(self):
        base = self.root / "before.json"
        after = self.root / "after.json"
        self.write({"x": {**self.server, "env": {"SECRET": "secret-value"}}})
        opts = ["audit", "--file", self.path]
        result = self.cli(*opts, "--snapshot", base)
        self.assertTrue(result["complete"])
        saved = base.read_text(encoding="utf8")
        for raw in (
            "secret-value",
            "Echo text",
            "description",
            "inputSchema",
            "fake_mcp_server.py",
            "command",
            str(self.root),
        ):
            self.assertNotIn(raw, saved)
        self.write({"x": {"command": sys.executable, "args": [SERVER, "--mode", "paged"]}})
        result = self.cli(
            *opts, "--baseline", base, "--max-growth", 0, "--snapshot", after, code=1
        )
        self.assertTrue(result["growth_exceeded"])
        changes = result["comparison"]["changes"]
        self.assertEqual([c["tool"] for c in changes], ["last"])
        growth = result["comparison"]["delta"]
        self.assertGreater(growth, 0)
        out = self.cli(*opts, "--baseline", base, "--max-growth", growth, as_json=False)
        self.assertIn(f"+{growth}", out)
        self.write({"x": self.server})
        delta = self.cli(*opts, "--baseline", after)["comparison"]
        self.assertEqual(delta["changes"][0]["status"], "removed")
        self.assertEqual(delta["delta"], -growth)

    def test_incomplete_audit_never_creates_snapshot(self):
        self.write(
            {
                "failed": {"command": sys.executable, "args": [SERVER, "--mode", "error"]},
                "ok": self.server,
            }
        )
        path = self.root / "new.json"
        result = self.cli("audit", "--file", self.path, "--snapshot", path, code=1)
        self.assertFalse(result["complete"])
        self.assertIsNone(result["snapshot_path"])
        self.assertFalse(path.exists())

    def test_invalid_snapshots_checked_before_process_start(self):
        self.write({"x": self.server})
        opts = ["audit", "--file", self.path]
        with patch("mcp_remedy.handshake.subprocess.Popen") as popen:
            before = self.path.read_bytes()
            self.cli(*opts, "--snapshot", self.path, code=2)
            self.assertEqual(self.path.read_bytes(), before)
            self.cli(*opts, "--baseline", self.path, code=2)
            self.cli(*opts, "--max-growth", 0, code=2)
            popen.assert_not_called()

    def test_windows_wrapper_does_not_reinterpret_shell_syntax(self):
        from mcp_remedy.diagnostics import diagnose_config
        from mcp_remedy.fixer import plan_fixes

        for value in ("a&b", "a|b", "%PATH%", ">log", "x(y)", 'a"b', "a\nb", "^cmd"):
            self.write({"x": {"command": "npx", "args": [value]}})
            cfg = load_custom_config(self.path)
            _, actions = plan_fixes(cfg, platform="win32")
            self.assertEqual(actions, [])
            issues = diagnose_config(cfg, platform="win32", which_fn=lambda x: "npx.cmd")
            warning = next(i for i in issues if i.code == "WIN001")
            self.assertFalse(warning.fixable)
        self.write({"x": {"command": "npx.exe"}})
        _, actions = plan_fixes(load_custom_config(self.path), platform="win32")
        self.assertFalse(actions)

    def test_relative_command_checked_against_cwd(self):
        (self.root / "local.exe").write_bytes(b"")
        self.write({"x": {"command": "./local.exe", "cwd": str(self.root)}})
        report = self.cli("check", "--file", self.path)
        self.assertEqual(report["summary"]["errors"], 0)

    def test_server_filter_omits_other_definitions(self):
        self.write({"x": self.server, "private": {"command": "do-not-start"}})
        result = self.cli("check", "--file", self.path, "--server", "x", "--probe")
        self.assertNotIn("private", str(result))
        self.assertEqual(result["configs"][0]["server_count"], 1)
        self.assertEqual(len(result["probes"]), 1)

    def test_reject_invalid_report_before_live_probes(self):
        self.write({"x": self.server})
        with patch("mcp_remedy.handshake.subprocess.Popen") as popen:
            self.cli("check", "--file", self.path, "--probe", "--report", self.path, code=2)
            popen.assert_not_called()
