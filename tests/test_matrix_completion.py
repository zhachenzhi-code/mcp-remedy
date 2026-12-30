"""Read-only client comparisons and shell completion catalogs."""

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import build_parser, main
from mcp_remedy.discovery import CLIENT_REGISTRY
from mcp_remedy.templates import TEMPLATES


def output(*args, status=0):
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(list(map(str, args)))
    if code != status or "never-show" in out.getvalue():
        raise AssertionError((code, out.getvalue()))
    return out.getvalue()


class MatrixTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cursor = self.root / ".cursor/mcp.json"
        self.vscode = self.root / ".vscode/mcp.json"
        self.cursor.parent.mkdir()
        self.vscode.parent.mkdir()
        same = {"command": "not-installed"}
        self.cursor.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "local": same,
                        "shared": same,
                        "bad": {"args": [2]},
                        "diff": {**same, "env": {"TOKEN": "never-show"}},
                        "off": {**same, "disabled": True},
                    }
                }
            )
        )
        self.vscode.write_text(
            json.dumps(
                {
                    "servers": {
                        "shared": same,
                        "remote": {"url": "https://example.org"},
                        "diff": {**same, "env": {"TOKEN": "never-show-2"}},
                        "off": {"command": "other"},
                    }
                }
            )
        )

    def matrix(self, *args):
        return json.loads(output("matrix", "--workspace-only", self.root, *args, "--json"))

    def test_all_statuses_and_order(self):
        result = self.matrix()
        self.assertEqual(result["clients"], ["cursor", "vscode"])
        self.assertEqual(result["errors"], [])
        cells = {row["server"]: row["cells"] for row in result["rows"]}
        self.assertEqual(list(cells), sorted(cells))
        self.assertEqual(
            cells,
            {
                "local": {"cursor": "ok", "vscode": "-"},
                "shared": {"cursor": "ok", "vscode": "ok"},
                "bad": {"cursor": "err", "vscode": "-"},
                "diff": {"cursor": "drift", "vscode": "drift"},
                "off": {"cursor": "disabled", "vscode": "ok"},
                "remote": {"cursor": "-", "vscode": "ok"},
            },
        )

    def test_text_and_workspace_flag(self):
        text = output("matrix", "--workspace", self.root, "--workspace-only")
        self.assertRegex(text, r"Server +cursor +vscode")
        self.assertRegex(text, r"diff +drift +drift")
        self.assertRegex(text, r"local +ok +-")
        self.assertRegex(text, r"off +disabled +ok")
        self.assertNotIn("not-installed", text)

    def test_filter_single_client_recomputes_drift(self):
        result = self.matrix("--client", "cursor")
        self.assertEqual(result["clients"], ["cursor"])
        self.assertNotIn("drift", str(result))
        self.assertNotIn("remote", str(result))

    def test_workspace_only_defaults_to_current_directory(self):
        with patch("mcp_remedy.cli.Path", return_value=self.root):
            result = json.loads(output("matrix", "--workspace-only", "--json"))
        self.assertEqual(result, self.matrix())

    def test_unreadable_column_is_not_reported_as_missing(self):
        self.cursor.write_text("{never-show")
        result = self.matrix()
        self.assertEqual(result["errors"], ["cursor"])
        self.assertTrue(all(row["cells"]["cursor"] == "err" for row in result["rows"]))

    def test_empty_matrix(self):
        self.assertEqual(
            self.matrix("--client", "kiro"), {"clients": [], "rows": [], "errors": []}
        )
        self.assertIn(
            "No MCP", output("matrix", "--workspace-only", self.root, "--client", "kiro")
        )

    def test_repeated_client_columns_preserve_scope(self):
        home = self.root / "home"
        (home / ".cursor").mkdir(parents=True)
        (home / ".cursor/mcp.json").write_text('{"mcpServers":{"local":{"command":"other"}}}')
        with patch.object(Path, "home", return_value=home):
            result = json.loads(
                output("matrix", "--workspace", self.root, "--client", "cursor", "--json")
            )
        self.assertEqual(result["clients"], ["cursor:global", "cursor:workspace"])
        local = next(row for row in result["rows"] if row["server"] == "local")
        self.assertEqual(list(local["cells"].values()), ["drift", "drift"])

    def test_multiple_workspace_paths_do_not_overwrite_each_other(self):
        for name in ("opencode.json", "opencode.jsonc"):
            (self.root / name).write_text("{}")
        columns = self.matrix("--client", "opencode")["clients"]
        self.assertEqual(columns, ["opencode:workspace", "opencode:workspace#2"])

    def test_empty_workspace_does_not_fall_back_to_global(self):
        with patch("mcp_remedy.cli.discover_configs") as discover:
            output("matrix", "--workspace-only", "", "--json", status=2)
            discover.assert_not_called()

    def test_invalid_workspace(self):
        error = json.loads(
            output("matrix", "--workspace-only", self.cursor, "--json", status=2)
        )
        self.assertIn("Workspace", error["error"])

    def test_redacts_names_and_blocks_terminal_line_injection(self):
        self.cursor.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "never-show": {"command": "x", "env": {"PASSWORD": "never-show"}},
                        "a\nb": {"command": "x"},
                    }
                }
            )
        )
        text = output("matrix", "--workspace-only", self.root)
        self.assertIn("REDACTED", text)
        self.assertRegex(text, r"a\?b +err")

    def test_invalid_disabled_type_and_nul_are_errors(self):
        self.cursor.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "disabled": {"command": "demo", "disabled": "false"},
                        "nul": {"command": "demo", "args": ["a\x00b"]},
                    }
                }
            )
        )
        rows = self.matrix("--client", "cursor")["rows"]
        self.assertEqual([r["cells"]["cursor"] for r in rows], ["err", "err"])

    def test_structural_errors_do_not_trigger_peer_drift(self):
        self.vscode.write_text('{"servers":{"local":{"url":"file:///tmp"}}}')
        result = self.matrix()
        local = next(row for row in result["rows"] if row["server"] == "local")
        self.assertEqual(local["cells"], {"cursor": "ok", "vscode": "err"})


class CompletionTests(unittest.TestCase):
    def script(self, shell):
        script = output("completion", shell)
        parser = build_parser()
        commands = next(
            a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        self.assertEqual(len(CLIENT_REGISTRY), 17)
        for name in ("enable", "disable", "remove", "call", "--args-file", "--allow-writes"):
            self.assertIn(name, script)
        for name in [*commands, *CLIENT_REGISTRY, *TEMPLATES, "bash", "zsh", "powershell"]:
            self.assertIn(name, script)
        for command in [parser, *commands.values()]:
            for action in command._actions:
                for option in action.option_strings:
                    self.assertIn(option, script)
        return script

    def test_bash(self):
        script = self.script("bash")
        self.assertIn("complete -o default -F _mcp_remedy mcp-remedy", script)
        self.assertIn("COMPREPLY", script)

    def test_zsh(self):
        script = self.script("zsh")
        self.assertTrue(script.startswith("#compdef mcp-remedy"))
        self.assertIn("compdef _mcp_remedy mcp-remedy", script)
        self.assertIn("compadd --", script)

    def test_powershell(self):
        script = self.script("powershell")
        self.assertIn("Register-ArgumentCompleter -Native -CommandName mcp-remedy", script)
        self.assertIn("$wordToComplete", script)
        self.assertNotIn("Invoke-Expression", script)

    def test_completion_uses_no_discovery(self):
        with patch("mcp_remedy.cli.discover_configs") as discover:
            for shell in ("bash", "zsh", "powershell"):
                output("completion", shell)
            discover.assert_not_called()
