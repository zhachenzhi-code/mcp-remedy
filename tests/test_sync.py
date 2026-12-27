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

    def test_add_dry_run_shows_command_and_json_preview_without_leaking_secrets(self) -> None:
        import io
        from contextlib import redirect_stdout

        from mcp_remedy.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "mcp.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(
                    [
                        "--no-color",
                        "add",
                        "github",
                        "--to",
                        str(dst),
                        "--env",
                        "GITHUB_PERSONAL_ACCESS_TOKEN=ghp_1234567890abcdefghij123456",
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0)
            text_out = buf.getvalue()
            self.assertIn("command:", text_out)
            self.assertIn("env:     GITHUB_PERSONAL_ACCESS_TOKEN", text_out)
            self.assertNotIn("ghp_1234567890abcdefghij123456", text_out)

            buf_json = io.StringIO()
            with redirect_stdout(buf_json):
                code = main(
                    [
                        "--no-color",
                        "add",
                        "filesystem",
                        "--to",
                        str(dst),
                        "--arg",
                        "C:/demo/docs",
                        "--dry-run",
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            payload = json.loads(buf_json.getvalue())
            preview = payload["actions"][0]["preview"]
            self.assertEqual(preview["name"], "filesystem")
            self.assertIn("C:/demo/docs", preview["args"])


if __name__ == "__main__":
    unittest.main()
