from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.discovery import discover_configs


class TestDiscovery(unittest.TestCase):
    def test_discover_global_and_workspace_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            appdata = home / "AppData" / "Roaming"
            workspace = root / "repo"

            claude_path = appdata / "Claude" / "claude_desktop_config.json"
            claude_path.parent.mkdir(parents=True)
            claude_path.write_text(
                json.dumps({"mcpServers": {"a": {"command": "uvx", "args": ["demo"]}}}),
                encoding="utf-8",
            )

            ws_cursor = workspace / ".cursor" / "mcp.json"
            ws_cursor.parent.mkdir(parents=True)
            ws_cursor.write_text(
                json.dumps({"mcpServers": {"b": {"url": "https://example.com/mcp"}}}),
                encoding="utf-8",
            )

            configs = discover_configs(
                workspace=workspace,
                platform="win32",
                home=home,
                env={"APPDATA": str(appdata)},
            )
            found_ids = {(c.client_id, c.scope) for c in configs}
            self.assertIn(("claude-desktop", "global"), found_ids)
            self.assertIn(("cursor", "workspace"), found_ids)
            self.assertEqual(len(configs), 2)

    def test_unknown_client_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            discover_configs(clients=["nonexistent-ai"])


if __name__ == "__main__":
    unittest.main()
