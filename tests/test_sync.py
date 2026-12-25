from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.models import ClientConfig
from mcp_remedy.parsers import load_client_config
from mcp_remedy.sync import execute_sync


class TestSync(unittest.TestCase):
    def test_sync_cursor_json_to_codex_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_path = root / "cursor_mcp.json"
            dst_path = root / "config.toml"

            src_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "alpha": {
                                "command": "uvx",
                                "args": ["alpha-mcp"],
                                "env": {"MODE": "prod"},
                            },
                            "beta": {
                                "command": "uvx",
                                "args": ["beta-mcp"],
                                "disabled": True,
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            dst_path.write_text('model = "gpt-5"\n', encoding="utf-8")

            source = ClientConfig(
                client_id="cursor",
                client_name="Cursor",
                path=src_path,
                config_format="json_mcp_servers",
                exists=True,
            )
            load_client_config(source)

            target = ClientConfig(
                client_id="codex",
                client_name="Codex CLI",
                path=dst_path,
                config_format="toml_codex",
                exists=True,
            )
            load_client_config(target)

            actions, bp = execute_sync(source, target, dry_run=False, backup=True)
            self.assertIsNotNone(bp)
            act_map = {a.server_name: a.action for a in actions}
            self.assertEqual(act_map, {"alpha": "add", "beta": "skip"})

            # Reload target and verify alpha is present & model preserved
            reloaded = ClientConfig(
                client_id="codex",
                client_name="Codex CLI",
                path=dst_path,
                config_format="toml_codex",
                exists=True,
            )
            load_client_config(reloaded)
            self.assertIsNone(reloaded.parse_error)
            self.assertIn("alpha", reloaded.servers)
            self.assertNotIn("beta", reloaded.servers)
            self.assertIn('model = "gpt-5"', dst_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
