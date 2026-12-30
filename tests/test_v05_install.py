"""Client-shaped examples, isolated registration and genuine stdio smoke tests."""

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

from mcp_remedy.backup import list_backups_for_config, restore_backup
from mcp_remedy.cli import main
from mcp_remedy.discovery import (
    CLIENT_REGISTRY,
    discover_configs,
    get_primary_config_path,
)
from mcp_remedy.handshake import probe_server
from mcp_remedy.parsers import load_raw_document

FIXTURES = Path(__file__).parent / "fixtures"


class InstallTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "MCP test 中文"
        self.enter(patch.object(Path, "home", return_value=self.home))
        self.enter(
            patch.dict(
                os.environ,
                {
                    "APPDATA": str(self.home / "appdata"),
                    "XDG_CONFIG_HOME": str(self.home / ".config"),
                    "COPILOT_HOME": str(self.home / ".copilot"),
                    "CODEX_HOME": str(self.home / ".codex"),
                },
            )
        )

    def enter(self, context):
        context.start()
        self.addCleanup(context.stop)

    def cli(self, *args, expected=0):
        out = io.StringIO()
        with redirect_stdout(out):
            status = main(["self-install", "--json", "--to", *map(str, args)])
        self.assertEqual(status, expected, out.getvalue())
        return json.loads(out.getvalue())

    def test_client_matrix(self):
        fixtures = {p.stem: p for p in FIXTURES.iterdir() if p.is_file()}
        self.assertEqual(set(CLIENT_REGISTRY), set(fixtures))
        for client, fixture in sorted(fixtures.items()):
            with self.subTest(client=client):
                path, fmt, _ = get_primary_config_path(client)
                self.assertTrue(path.is_relative_to(self.home))
                path.parent.mkdir(parents=True, exist_ok=True)
                original = fixture.read_bytes()
                path.write_bytes(original)
                (cfg,) = discover_configs(clients=[client])
                self.assertIsNone(cfg.parse_error)
                self.assertEqual(cfg.servers["demo"].command, "example-server")
                self.assertEqual(cfg.servers["demo"].args, ["--stdio"])
                self.assertEqual(cfg.servers["demo"].env, {"MODE": "demo"})
                if client in ("codex", "antigravity", "cursor"):
                    self.assertEqual(cfg.servers["docs"].transport, "http")
                plan = self.cli(client, "--dry-run")
                self.assertEqual(plan["actions"][0]["action"], "add")
                self.assertEqual(path.read_bytes(), original)
                self.assertFalse(list_backups_for_config(cfg))
                done = self.cli(client)
                self.assertEqual(Path(done["backup"]).read_bytes(), original)
                (loaded,) = discover_configs(clients=[client])
                self.assertIsNone(loaded.parse_error)
                self.assertEqual(loaded.servers["demo"].raw, cfg.servers["demo"].raw)
                launch = loaded.servers["mcp-remedy"]
                self.assertEqual(launch.args[-1], "serve")
                self.assertEqual(launch.transport, "stdio")
                self.assertFalse(launch.disabled)
                if client == "zed":
                    native = load_raw_document(path, fmt)["context_servers"]["mcp-remedy"]
                    self.assertIsInstance(native["command"], str)
                if client == "vscode":
                    self.assertIn("// Example", path.read_text(encoding="utf8"))
                after = path.read_bytes()
                self.assertEqual(self.cli(client)["actions"][0]["action"], "skip")
                self.assertEqual(path.read_bytes(), after)
                (backup,) = list_backups_for_config(loaded)
                restore_backup(backup)
                self.assertEqual(path.read_bytes(), original)

    def test_dogfood_registered_entry_outside_checkout(self):
        self.cli("codex")
        (cfg,) = discover_configs(clients=["codex"])
        spec = cfg.servers["mcp-remedy"]
        spec.cwd = str(self.home)
        with patch.dict(os.environ, {"PYTHONPATH": ""}):
            result = probe_server("codex", spec, timeout=10, deep=True)
        self.assertTrue(result.ok, (result.error, result.stderr))
        self.assertIn("list_rules", result.tool_names)
        self.assertIsNotNone(result.ping_ms)
        from mcp_remedy.mcp_server import TOOLS

        self.assertEqual(result.tool_count, len(TOOLS))
        self.assertFalse([tool.findings for tool in result.tools if tool.findings])

    def test_unrecognized_target_cannot_create_an_arbitrary_file(self):
        path = self.home / "curosr"
        self.cli(path, expected=2)
        self.assertFalse(path.exists())

    def test_collision_and_alias(self):
        path = self.home / "new" / "mcp.json"
        self.cli(path, "--dry-run")
        self.assertFalse(path.parent.exists())
        path.parent.mkdir(parents=True)
        before = b'{"mcpServers":{"mcp-remedy":{"command":"other"}}}'
        path.write_bytes(before)
        self.cli(path, expected=2)
        self.assertEqual(path.read_bytes(), before)
        self.cli(path, "--name", "tools")
        self.assertEqual(
            json.loads(path.read_bytes())["mcpServers"]["mcp-remedy"]["command"], "other"
        )
        self.cli(path, "--overwrite")
        self.assertEqual(
            json.loads(path.read_bytes())["mcpServers"]["mcp-remedy"]["command"], sys.executable
        )
