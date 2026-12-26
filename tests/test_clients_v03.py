"""Interoperability checks use isolated files for each supported schema."""

import json
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.discovery import (
    CLIENT_REGISTRY,
    discover_configs,
    get_primary_config_path,
    load_custom_config,
)
from mcp_remedy.fixer import apply_fixes
from mcp_remedy.models import ServerSpec
from mcp_remedy.parsers import save_servers_to_config
from mcp_remedy.sync import compare_configs, execute_sync


class ClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, path, data):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        return load_custom_config(p)

    def test_discovery_and_primary_preference(self):
        op = self.write("xdg/opencode/opencode.json", {"mcp": {"servers": {}}})
        cp = self.write("cli/mcp-config.json", {"mcpServers": {}})
        env = {
            "XDG_CONFIG_HOME": str(self.root / "xdg"),
            "COPILOT_HOME": str(self.root / "cli"),
        }
        clients = ["opencode", "copilot"]
        found = discover_configs(home=self.root, env=env, clients=clients)
        self.assertEqual({cfg.path for cfg in found}, {op.path, cp.path})
        self.assertEqual(
            get_primary_config_path("opencode", home=self.root, env=env)[0], op.path
        )
        self.write("xdg/opencode/opencode.jsonc", {})
        with self.assertRaisesRegex(ValueError, "Multiple configs"):
            get_primary_config_path("opencode", home=self.root, env=env)

    def test_shared_workspace_file_only_once(self):
        self.write(".mcp.json", {"mcpServers": {"x": {"command": "demo"}}})
        self.write(".github/mcp.json", {"svc": {"command": "demo", "tools": ["read"]}})
        self.write(".opencode/opencode.jsonc", {})
        configs = discover_configs(workspace=self.root, workspace_only=True)
        self.assertEqual(len(configs), 3)
        self.assertEqual(len({c.path for c in configs}), 3)
        selected = discover_configs(
            workspace=self.root, workspace_only=True, clients=["copilot"]
        )
        self.assertEqual(len(selected), 2)
        self.assertTrue(all(len(c.servers) == 1 for c in selected))

    def test_opencode_legacy_and_current(self):
        local = {
            "type": "local",
            "command": [" npx ", "--yes", "foo"],
            "environment": {"LANG": "zh_CN"},
            "timeout": 1200,
        }
        remote = {
            "type": "remote",
            "url": " https://host/endpoint ",
            "headers": {"API_KEY": "{env:TEST_KEY}"},
            "oauth": False,
        }
        for legacy in (False, True):
            entries = {
                "a": local,
                "b": {**remote, **({"enabled": False} if legacy else {"disabled": True})},
            }
            data = {
                "mcp": entries if legacy else {"servers": entries, "timeout": 12},
                "model": "vendor/foo",
            }
            cfg = self.write("opencode.jsonc", data)
            self.assertEqual(cfg.servers["a"].env, local["environment"])
            self.assertTrue(cfg.servers["b"].disabled)
            apply_fixes(cfg, platform="win32")
            raw = json.loads(cfg.path.read_bytes())
            self.assertEqual(raw["model"], "vendor/foo")
            if not legacy:
                self.assertEqual(raw["mcp"]["timeout"], 12)
            changed = raw["mcp"] if legacy else raw["mcp"]["servers"]
            self.assertEqual(
                changed["a"], {**local, "command": ["cmd", "/c", "npx", "--yes", "foo"]}
            )
            self.assertFalse(changed["b"]["oauth"])
            self.assertEqual(changed["b"]["url"], "https://host/endpoint")
            self.assertTrue(cfg.servers["b"].disabled)

    def test_copilot_bare_project_object(self):
        cfg = self.write(".github/mcp.json", {"foo": {"command": " demo ", "tools": ["one"]}})
        apply_fixes(cfg)
        data = json.loads(cfg.path.read_bytes())
        self.assertEqual(data, {"foo": {"command": "demo", "tools": ["one"]}})

    def test_all_schema_pairs(self):
        formats = {
            "json_mcp_servers": "mcp.json",
            "json_vscode_servers": ".vscode/mcp.json",
            "json_zed_context_servers": "Zed/settings.json",
            "json_continue_mcp": ".continue/config.json",
            "toml_codex": "config.toml",
            "json_opencode": "opencode.jsonc",
            "json_copilot": "mcp-config.json",
        }
        self.assertEqual(set(formats), {d.config_format for d in CLIENT_REGISTRY.values()})
        servers = {
            "local.test": ServerSpec(
                "local.test",
                "stdio",
                "run",
                ["a,}", "中文", "-v"],
                {"MODE": "测试"},
                cwd="dir with spaces",
            ),
            "remote": ServerSpec(
                "remote", "http", url="https://app.test/mcp", headers={"X-Test": "test"}
            ),
            "off": ServerSpec("off", "stdio", "demo", disabled=True),
        }
        for src_format, src_name in formats.items():
            path = self.root / "originals" / src_name
            save_servers_to_config(path, src_format, servers)
            source = load_custom_config(path)
            self.assertEqual(source.config_format, src_format)
            self.assertFalse(source.parse_error)
            self.assertEqual(len(source.servers), 3)
            self.assertTrue(source.servers["off"].disabled)
            for dst_format, dst_name in formats.items():
                with self.subTest(source=src_format, target=dst_format):
                    target = load_custom_config(self.root / src_format / dst_name)
                    self.assertEqual(target.config_format, dst_format)
                    execute_sync(source, target, include_disabled=True)
                    self.assertFalse(target.parse_error)
                    self.assertEqual(compare_configs(source, target), [])
                    actions, bp = execute_sync(
                        source, target, overwrite=True, include_disabled=True
                    )
                    self.assertTrue(all(a.action == "skip" for a in actions))
                    self.assertIsNone(bp)
