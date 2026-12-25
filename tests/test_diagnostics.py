from __future__ import annotations

import unittest
from pathlib import Path

from mcp_remedy.diagnostics import diagnose_config
from mcp_remedy.models import ClientConfig, ServerSpec


class TestDiagnostics(unittest.TestCase):
    def _make_cfg(self, servers: dict[str, ServerSpec]) -> ClientConfig:
        return ClientConfig(
            client_id="cursor",
            client_name="Cursor",
            path=Path("C:/Users/tester/.cursor/mcp.json"),
            config_format="json_mcp_servers",
            exists=True,
            servers=servers,
        )

    def test_windows_npx_and_windowsapps_python_rules(self) -> None:
        cfg = self._make_cfg(
            {
                "node_srv": ServerSpec(
                    name="node_srv",
                    transport="stdio",
                    command="npx",
                    args=["-y", "demo-mcp"],
                ),
                "py_srv": ServerSpec(
                    name="py_srv",
                    transport="stdio",
                    command="python",
                    args=["server.py"],
                ),
            }
        )

        def fake_which(cmd: str) -> str | None:
            if cmd == "npx":
                return r"C:\Program Files\nodejs\npx.cmd"
            if cmd == "python":
                return r"C:\Users\tester\AppData\Local\Microsoft\WindowsApps\python.exe"
            return None

        issues = diagnose_config(cfg, platform="win32", which_fn=fake_which)
        codes = {i.code for i in issues}
        self.assertIn("WIN001", codes)
        self.assertIn("WIN002", codes)

    def test_secret_detection_ignores_placeholders(self) -> None:
        cfg = self._make_cfg(
            {
                "srv": ServerSpec(
                    name="srv",
                    transport="http",
                    url="https://mcp.example.com",
                    env={
                        "OPENAI_API_KEY": "sk-proj-1234567890abcdef123456",
                        "SAFE_TOKEN": "${MY_ENV_TOKEN}",
                    },
                    headers={
                        "Authorization": "Bearer supersecrettoken123456",
                    },
                )
            }
        )
        issues = diagnose_config(cfg, platform="linux")
        codes = [i.code for i in issues]
        self.assertIn("SEC001", codes)
        self.assertIn("SEC002", codes)
        self.assertEqual(codes.count("SEC001"), 1)

    def test_missing_command_and_invalid_url(self) -> None:
        cfg = self._make_cfg(
            {
                "missing": ServerSpec(
                    name="missing", transport="stdio", command="definitely-not-installed-bin"
                ),
                "badurl": ServerSpec(
                    name="badurl", transport="http", url="ftp://invalid.local"
                ),
            }
        )
        issues = diagnose_config(cfg, platform="linux", which_fn=lambda _: None)
        codes = {i.code for i in issues}
        self.assertIn("MCP005", codes)
        self.assertIn("MCP007", codes)

    def test_permission_error_gets_dedicated_code(self) -> None:
        cfg = ClientConfig(
            client_id="codex",
            client_name="Codex CLI",
            path=Path("C:/Users/tester/.codex/config.toml"),
            config_format="toml_codex",
            exists=True,
            parse_error="Permission denied reading config.toml: [Errno 13] Permission denied",
        )
        issues = diagnose_config(cfg, platform="win32")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].code, "MCP000")
        self.assertIn("permissions", issues[0].suggestion or "")


if __name__ == "__main__":
    unittest.main()
