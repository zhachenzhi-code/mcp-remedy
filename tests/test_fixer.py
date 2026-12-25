from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.fixer import apply_fixes
from mcp_remedy.models import ClientConfig
from mcp_remedy.parsers import load_client_config


class TestFixer(unittest.TestCase):
    def test_dry_run_and_apply_windows_npx_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mcp.json"
            original = {
                "mcpServers": {
                    "fs": {
                        "command": " npx ",
                        "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
                    }
                }
            }
            p.write_text(json.dumps(original), encoding="utf-8")

            cfg = ClientConfig(
                client_id="claude-desktop",
                client_name="Claude Desktop",
                path=p,
                config_format="json_mcp_servers",
                exists=True,
            )
            load_client_config(cfg)

            # Dry run leaves file untouched
            actions, bp = apply_fixes(cfg, dry_run=True, platform="win32")
            self.assertIsNone(bp)
            self.assertEqual({a.code for a in actions}, {"MCP011", "WIN001"})
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), original)

            # Apply creates backup and writes fixed config
            actions, bp = apply_fixes(cfg, dry_run=False, backup=True, platform="win32")
            self.assertIsNotNone(bp)
            assert bp is not None
            self.assertTrue(bp.is_file())
            updated = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(updated["mcpServers"]["fs"]["command"], "cmd")
            self.assertEqual(
                updated["mcpServers"]["fs"]["args"][:2], ["/c", "npx"]
            )


if __name__ == "__main__":
    unittest.main()
