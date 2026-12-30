"""Real-process MCP integration tests exercising live stdio/HTTP servers and SessionPool."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.discovery import load_custom_config
from mcp_remedy.service import RemedyService
from mcp_remedy.sessions import SessionPool


class RealSelfServerIntegrationTests(unittest.TestCase):
    """Exercise SessionPool and RemedyService against a real spawned `mcp-remedy serve` process."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ws = self.root / "workspace"
        (self.ws / ".cursor").mkdir(parents=True)
        (self.ws / ".cursor" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"sample": {"command": sys.executable}}}),
            encoding="utf8",
        )
        self.host_cfg = self.root / "host.json"
        self.host_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "remedy-live": {
                            "command": sys.executable,
                            "args": ["-m", "mcp_remedy", "serve"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )

    def test_persistent_session_against_real_mcp_remedy_serve(self):
        cfg = load_custom_config(self.host_cfg)
        pool = SessionPool(max_sessions=2, idle_ttl=60.0)
        service = RemedyService(pool=pool)
        self.addCleanup(service.close)

        # Call multiple tools on the SAME warm real `mcp-remedy serve` child process
        r1 = service.call_tool(
            cfg,
            "remedy-live",
            "inspect_client_capabilities",
            {"client": "cursor"},
            persistent=True,
            timeout=15.0,
        )
        self.assertFalse(r1["isError"], r1)
        self.assertEqual(r1["structuredContent"]["client"]["toggle"]["mode"], "unsupported")

        r2 = service.call_tool(
            cfg,
            "remedy-live",
            "server_matrix",
            {"workspace_only": str(self.ws)},
            persistent=True,
            timeout=15.0,
        )
        self.assertFalse(r2["isError"], r2)
        self.assertEqual(r2["structuredContent"]["rows"][0]["server"], "sample")

        r3 = service.call_tool(
            cfg,
            "remedy-live",
            "snapshot_schema",
            {"workspace_only": str(self.ws)},
            persistent=True,
            timeout=15.0,
        )
        self.assertFalse(r3["isError"], r3)
        self.assertEqual(r3["structuredContent"]["snapshots"][0]["server_count"], 1)

        status = pool.status()
        self.assertEqual(len(status), 1)
        self.assertTrue(status[0]["alive"])
        self.assertEqual(status[0]["call_count"], 3)

        # Clean shutdown terminates child process
        pool.close_all()
        self.assertEqual(pool.status(), [])

    @unittest.skipUnless(
        os.environ.get("MCP_REMEDY_REAL_EXTERNAL") == "1" and shutil.which("npx"),
        "Set MCP_REMEDY_REAL_EXTERNAL=1 with npx installed to run external MCP server integration",
    )
    def test_external_official_server_everything(self):
        ext_cfg = self.root / "external.json"
        cmd = "cmd" if sys.platform.startswith("win") else "npx"
        args = (
            ["/c", "npx", "-y", "@modelcontextprotocol/server-everything"]
            if sys.platform.startswith("win")
            else ["-y", "@modelcontextprotocol/server-everything"]
        )
        ext_cfg.write_text(
            json.dumps({"mcpServers": {"everything": {"command": cmd, "args": args}}}),
            encoding="utf8",
        )
        cfg = load_custom_config(ext_cfg)
        service = RemedyService()
        self.addCleanup(service.close)
        sess = service.pool.acquire(cfg, "everything", timeout=45.0)
        self.assertGreater(len(sess.tools), 0)
        self.assertGreaterEqual(sess.ping(timeout=10.0), 0.0)
