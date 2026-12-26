import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.backup import list_backups_for_config, restore_backup
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.fixer import apply_fixes
from mcp_remedy.parsers import load_raw_document
from mcp_remedy.sync import execute_sync


class SafeWriteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.config("source.json", {"mcpServers": {"new": {"command": "foo"}}})

    def config(self, name, data):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes((data if isinstance(data, str) else json.dumps(data)).encode())
        return load_custom_config(path)

    def test_only_a_scalar_is_changed_in_jsonc(self):
        raw = '\ufeff{\r\n // notes\r\n "servers": {"one":{"command":" foo ", "args":["a,}", ",]", "http://host/*"],"meta":true,},},\r\n}'
        cfg = self.config("mcp.json", raw)
        _, backup = apply_fixes(cfg)
        self.assertEqual(cfg.path.read_bytes(), raw.replace(" foo ", "foo").encode())
        self.assertEqual(backup.read_bytes(), raw.encode())
        self.assertEqual(cfg.servers["one"].args, ["a,}", ",]", "http://host/*"])
        self.assertEqual(apply_fixes(cfg), ([], None))

    def test_jsonc_add_preserves_comments_and_aliases(self):
        for i, data in enumerate(
            [
                '{"servers":{/* marker */}}',
                '{"servers":{"x":{"serverUrl":"https://a","custom":2},// marker\n}}',
                "// marker\n",
                '{"servers":{}/* marker */}',
            ]
        ):
            dst = self.config(f"{i}.json", data)
            execute_sync(self.source, dst)
            self.assertIn("marker", dst.path.read_text())
            self.assertIn("new", dst.servers)
            if "servers" in data:
                self.assertNotIn("mcpServers", dst.path.read_text())
            if "custom" in data:
                self.assertEqual(dst.servers["x"].raw["custom"], 2)

    def test_invalid_collections_never_written(self):
        for raw in [
            '{"mcpServers": []}',
            '{"mcpServers":null}',
            '{"a":1,"a":2}',
            '{"a":1/*missing}',
            '{"mcpServers":{"a":1,"a":2}}',
        ]:
            cfg = self.config("broken.json", raw)
            self.assertTrue(cfg.parse_error, raw)
            with self.assertRaises(ValueError):
                execute_sync(self.source, cfg)
            self.assertEqual(cfg.path.read_bytes(), raw.encode())

    def test_nested_formats_and_disabled_state(self):
        cfg = self.config(
            "Zed/settings.json",
            {
                "context_servers": {
                    "nested": {
                        "command": {"path": " foo ", "extra": 22},
                        "settings": {"a": "b"},
                    }
                }
            },
        )
        apply_fixes(cfg)
        self.assertEqual(cfg.servers["nested"].raw["command"], {"path": "foo", "extra": 22})
        for servers in [
            [{"name": "x", "transport": {"command": " foo ", "other": 2}, "disabled": True}],
            {"x": {"command": " foo ", "disabled": True, "other": 2}},
        ]:
            dst = self.config(".continue/config.json", {"mcpServers": servers})
            apply_fixes(dst)
            execute_sync(self.source, dst)
            self.assertTrue(dst.servers["x"].disabled)
            self.assertEqual(dst.servers["x"].raw["other"], 2)
            self.assertIn("new", dst.servers)
            self.assertNotIn("experimental", dst.path.read_text())

    def test_toml_keeps_settings_unknown_fields_and_unrelated_tables(self):
        raw = (
            'model = "demo"\n[mcp_servers.foo]\ncommand = " foo "\n'
            "startup_timeout_sec = 12\n[mcp_servers.foo.extra]\na = 42\n"
            '[mcp_servers."survivor.a"]\n# keep me\nurl="https://a"\nbearer_token_env_var="T"\n'
            '[[profiles.items]]\nname="P"\n'
        )
        cfg = self.config("config.toml", raw)
        apply_fixes(cfg)
        execute_sync(self.source, cfg)
        doc = load_raw_document(cfg.path, cfg.config_format)
        self.assertEqual(
            doc["mcp_servers"]["foo"],
            {"command": "foo", "startup_timeout_sec": 12, "extra": {"a": 42}},
        )
        self.assertEqual(doc["profiles"]["items"][0]["name"], "P")
        self.assertIn(
            '# keep me\nurl="https://a"\nbearer_token_env_var="T"', cfg.path.read_text()
        )
        self.assertIn("new", cfg.servers)

    def test_inline_toml_fails_closed_even_on_dry_run(self):
        cfg = self.config("config.toml", 'mcp_servers = {x={command=" test "}}')
        before = cfg.path.read_bytes()
        for preview in [True, False]:
            with self.assertRaises(ValueError):
                apply_fixes(cfg, dry_run=preview)
            self.assertEqual(cfg.path.read_bytes(), before)
        self.assertFalse(list_backups_for_config(cfg))

    def test_detect_concurrent_edit_and_creation(self):
        cfg = self.config("dest.json", {})
        for name in ["dest.json", "absent.json"]:
            cfg = load_custom_config(self.root / name)
            cfg.path.write_bytes(b'{"some":"edit"}')
            with self.assertRaisesRegex(ValueError, "changed"):
                execute_sync(self.source, cfg)
            self.assertEqual(cfg.path.read_bytes(), b'{"some":"edit"}')
            self.assertFalse(list_backups_for_config(cfg))

    def test_failed_replace_leaves_original_and_no_temp(self):
        cfg = self.config("dest.json", {})
        with (
            patch("mcp_remedy.storage.os.replace", side_effect=PermissionError("locked")),
            self.assertRaises(PermissionError),
        ):
            execute_sync(self.source, cfg)
        self.assertEqual(cfg.path.read_bytes(), b"{}")
        self.assertFalse(list(self.root.glob(".mcp-remedy-*")))
        self.assertEqual(list_backups_for_config(cfg)[0].backup_path.read_bytes(), b"{}")

    def test_unchanged_overwrite_has_no_side_effects(self):
        dst = self.config(
            "dest.json", {"mcpServers": {"new": {"command": "foo", "settings": 42}}}
        )
        actions, bp = execute_sync(self.source, dst, overwrite=True)
        self.assertEqual(actions[0].action, "skip")
        self.assertIsNone(bp)
        self.assertIn("settings", dst.path.read_text())

    def test_backup_numeric_order_and_restore_missing_target(self):
        dst = self.config("dst.json", {})
        for name in ["20251224-010203.10", "20251224-010203.2", "manual"]:
            backup = self.root / f"dst.json.bak.{name}"
            backup.write_bytes(b'{"restored":true}')
            if name.endswith("10"):
                os.utime(backup, (1234567890, 1234567890))
        dst.path.unlink()
        entries = list_backups_for_config(dst)
        self.assertEqual(len(entries), 2)
        self.assertTrue(entries[0].backup_path.name.endswith(".10"))
        restore_backup(entries[0])
        self.assertTrue(json.loads(dst.path.read_bytes())["restored"])
