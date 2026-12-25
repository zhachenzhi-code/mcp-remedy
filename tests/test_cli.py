from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from mcp_remedy.cli import main

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


class TestCLI(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_check_probe_json_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "mcp.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "healthy": {
                                "command": sys.executable,
                                "args": [FAKE_SERVER, "--mode", "healthy"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            code, out = self._run(
                ["--no-color", "check", "--file", str(cfg_path), "--probe", "--json"]
            )
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual(payload["summary"]["errors"], 0)
            self.assertEqual(len(payload["probes"]), 1)
            self.assertTrue(payload["probes"][0]["ok"])
            self.assertEqual(payload["probes"][0]["tool_count"], 2)

    def test_sync_cli_between_custom_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.json"
            dst = Path(tmp) / "target.toml"
            src.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "demo": {"command": "uvx", "args": ["mcp-demo"]}
                        }
                    }
                ),
                encoding="utf-8",
            )
            code, out = self._run(
                ["--no-color", "sync", "--from", str(src), "--to", str(dst), "--json"]
            )
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual(payload["actions"][0]["action"], "add")
            self.assertTrue(dst.is_file())
            self.assertIn("[mcp_servers.demo]", dst.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
