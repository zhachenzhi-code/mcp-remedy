from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.models import ClientConfig, ServerSpec
from mcp_remedy.parsers import (
    load_client_config,
    save_servers_to_config,
    strip_jsonc,
)


class TestParsers(unittest.TestCase):
    def test_strip_jsonc_handles_comments_and_trailing_commas(self) -> None:
        raw = """
        {
          // single line comment with http://example.com
          "mcpServers": {
            "demo": {
              "url": "https://example.com/mcp", /* block comment */
            },
          },
        }
        """
        data = json.loads(strip_jsonc(raw))
        self.assertEqual(data["mcpServers"]["demo"]["url"], "https://example.com/mcp")

    def test_vscode_servers_format_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mcp.json"
            servers = {
                "fs": ServerSpec(
                    name="fs",
                    transport="stdio",
                    command="npx",
                    args=["-y", "@modelcontextprotocol/server-filesystem", "."],
                ),
                "remote": ServerSpec(
                    name="remote",
                    transport="http",
                    url="https://mcp.example.com/v1",
                    headers={"Authorization": "Bearer ${TOKEN}"},
                ),
            }
            save_servers_to_config(p, "json_vscode_servers", servers, backup=False)
            raw = json.loads(p.read_text(encoding="utf-8"))
            self.assertIn("servers", raw)
            self.assertEqual(raw["servers"]["fs"]["type"], "stdio")
            self.assertEqual(raw["servers"]["remote"]["type"], "http")

            cfg = ClientConfig(
                client_id="vscode",
                client_name="VS Code",
                path=p,
                config_format="json_vscode_servers",
                exists=True,
            )
            load_client_config(cfg)
            self.assertIsNone(cfg.parse_error)
            self.assertEqual(set(cfg.servers.keys()), {"fs", "remote"})
            self.assertEqual(cfg.servers["remote"].headers["Authorization"], "Bearer ${TOKEN}")

    def test_codex_toml_preserves_unrelated_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.toml"
            p.write_text(
                'model = "o3"\napproval_policy = "on-request"\n\n'
                '[mcp_servers.old]\ncommand = "echo"\n',
                encoding="utf-8",
            )
            servers = {
                "github": ServerSpec(
                    name="github",
                    transport="stdio",
                    command="cmd",
                    args=["/c", "npx", "-y", "@modelcontextprotocol/server-github"],
                    env={"GITHUB_TOKEN": "${GITHUB_TOKEN}"},
                )
            }
            backup = save_servers_to_config(p, "toml_codex", servers, backup=True)
            self.assertIsNotNone(backup)
            assert backup is not None
            self.assertTrue(backup.is_file())

            text = p.read_text(encoding="utf-8")
            self.assertIn('model = "o3"', text)
            self.assertIn('approval_policy = "on-request"', text)
            self.assertNotIn("[mcp_servers.old]", text)

            cfg = ClientConfig(
                client_id="codex",
                client_name="Codex CLI",
                path=p,
                config_format="toml_codex",
                exists=True,
            )
            load_client_config(cfg)
            self.assertIsNone(cfg.parse_error)
            self.assertEqual(list(cfg.servers.keys()), ["github"])
            self.assertEqual(cfg.servers["github"].env["GITHUB_TOKEN"], "${GITHUB_TOKEN}")


if __name__ == "__main__":
    unittest.main()
