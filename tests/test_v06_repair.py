"""Field repairs with isolated files, synthetic credentials and native client formats."""

from __future__ import annotations

import io
import itertools
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy import jsonc
from mcp_remedy.cli import main
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.fixer import apply_fixes
from mcp_remedy.parsers import load_raw_document

VALUE = "a-demo-literal-here-000123"
KEY = "REMEDY_EXAMPLE_TOKEN"
REF = "$" + "{" + KEY + "}"


class RepairTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "demo.json"

    def write(self, entry):
        self.file.parent.mkdir(exist_ok=True, parents=True)
        self.file.write_text(json.dumps({"mcpServers": {"a": entry}}), encoding="utf8")

    def cli(self, *args, status=0, as_json=True):
        stream = io.StringIO()
        with redirect_stdout(stream):
            rc = main(
                ["fix", "--file", str(self.file), *args, *(["--json"] if as_json else [])]
            )
        text = stream.getvalue()
        self.assertNotIn(VALUE, text)
        self.assertEqual(rc, status, text)
        return json.loads(text) if as_json else text

    def read(self):
        cfg = load_custom_config(self.file)
        self.assertFalse(cfg.parse_error)
        return load_raw_document(self.file, cfg.config_format)

    def test_flags_and_optional_fields(self):
        for flag in ("enabled", "disabled"):
            for word, expected in ((" True ", True), ("false", False)):
                self.write(
                    {
                        "command": " runner ",
                        flag: word,
                        "args": None,
                        "cwd": " ",
                        "env": {},
                        "headers": "",
                        "timeout": 0,
                        "nested": {"enabled": "false"},
                    }
                )
                original = self.file.read_bytes()
                result = self.cli("--dry-run")
                self.assertEqual(self.file.read_bytes(), original)
                self.assertFalse(result["backups"])
                result = self.cli()
                self.assertEqual(Path(result["backups"][0]).read_bytes(), original)
                self.assertEqual(
                    self.read()["mcpServers"]["a"],
                    {
                        "command": "runner",
                        flag: expected,
                        "timeout": 0,
                        "nested": {"enabled": "false"},
                    },
                )
                self.assertEqual(self.cli()["actions"], [])

    def test_ambiguous_inputs_are_not_rewritten(self):
        for data in (
            {"enabled": "yes"},
            {"disabled": 1},
            {"args": "--stdio"},
            {"enabled": "false", "disabled": "false"},
            {"env": {"value": None}},
        ):
            self.write({"command": " runner ", **data})
            before = self.file.read_bytes()
            self.assertFalse(self.cli()["actions"])
            self.assertEqual(self.file.read_bytes(), before)

    def test_jsonc_comments_bom_and_crlf(self):
        text = '{\r\n  "mcpServers":{"a":{"args":[], /* note */ "command":"demo", // keep\r\n "disabled":"false","env":{},}},\r\n}'
        self.file.write_bytes(text.encode("utf-8-sig"))
        self.cli()
        updated = self.file.read_bytes()
        self.assertTrue(updated.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"/* note */", updated)
        self.assertIn(b"// keep\r\n", updated)
        self.assertEqual(self.read()["mcpServers"]["a"], {"command": "demo", "disabled": False})

    def test_jsonc_adjacent_deletions_and_additions(self):
        old = {"a": 1, "b": 2, "c": 3}
        for trailing, add in itertools.product((" ", ","), (True, False)):
            text = '{"a":1, /* kept */ "b":2, "c":3' + trailing + " // end,\n}"
            for count in range(4):
                for keep in itertools.combinations(old, count):
                    new = {k: old[k] for k in keep}
                    if add:
                        new["d"] = 4
                    result = jsonc.patch(text, old, new)
                    self.assertEqual(jsonc.loads(result), new)
                    self.assertIn("/* kept */", result)
                    self.assertIn("// end,", result)

    def test_opt_in_masked_output_and_idempotence(self):
        self.write(
            {
                "command": "runner",
                "env": {KEY: VALUE, "MODE": "demo", "EMPTY": "", "OTHER_TOKEN": REF},
            }
        )
        before = self.file.read_bytes()
        self.assertFalse(self.cli()["actions"])
        preview = self.cli("--extract-secrets", "--dry-run")
        self.assertEqual(preview["required_env"], [KEY])
        self.assertEqual(preview["actions"][0]["after"], REF)
        self.assertEqual(before, self.file.read_bytes())
        self.assertIn(KEY, self.cli("--extract-secrets", "--dry-run", as_json=False))
        result = self.cli("--extract-secrets")
        self.assertEqual(Path(result["backups"][0]).read_bytes(), before)
        env = self.read()["mcpServers"]["a"]["env"]
        self.assertEqual(env, {KEY: REF, "MODE": "demo", "EMPTY": "", "OTHER_TOKEN": REF})
        self.assertFalse((self.root / ".env").exists())
        self.assertFalse(self.cli("--extract-secrets")["actions"])

    def test_no_backup_requires_existing_environment(self):
        self.write({"command": "runner", "env": {KEY: VALUE}})
        before = self.file.read_bytes()
        with patch.dict(os.environ, {KEY: "not-the-same"}):
            self.cli("--extract-secrets", "--no-backup", status=2)
        self.assertEqual(before, self.file.read_bytes())
        with patch.dict(os.environ, {KEY: VALUE}):
            data = self.cli("--extract-secrets", "--no-backup")
        self.assertFalse(data["backups"])
        self.assertNotIn(VALUE, self.file.read_text(encoding="utf8"))

    def test_conflicts_fail_before_writing(self):
        self.file.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        name: {"command": "demo", "env": {KEY: VALUE + name}}
                        for name in ("a", "b")
                    }
                }
            ),
            encoding="utf8",
        )
        before = self.file.read_bytes()
        self.cli("--extract-secrets", status=2)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertFalse(list(self.root.glob("*.bak.*")))

    def test_codex_toml_uses_env_vars(self):
        self.file = self.root / "config.toml"
        self.file.write_text(
            f'[mcp_servers.demo]\ncommand="example"\nenabled="false"\nenv_vars=["KEEP"]\n[mcp_servers.demo.env]\n{KEY}="{VALUE}"\nMODE="demo"\n',
            encoding="utf8",
        )
        self.cli("--extract-secrets")
        data = self.read()["mcp_servers"]["demo"]
        self.assertIs(data["enabled"], False)
        self.assertEqual(data["env_vars"], ["KEEP", KEY])
        self.assertEqual(data["env"], {"MODE": "demo"})
        self.assertFalse(self.cli("--extract-secrets")["actions"])

    def test_vscode_and_cursor_reference(self):
        for parent in (".vscode", ".cursor"):
            self.file = self.root / parent / "mcp.json"
            self.write({"command": "example", "env": {KEY: VALUE}})
            self.cli("--extract-secrets")
            self.assertEqual(
                self.read()["mcpServers"]["a"]["env"][KEY], "$" + "{env:" + KEY + "}"
            )

    def test_opencode_native_shape(self):
        self.file = self.root / "opencode.jsonc"
        self.file.write_text(
            json.dumps(
                {
                    "mcp": {
                        "servers": {
                            "a": {
                                "type": "local",
                                "command": ["runner", "arg"],
                                "environment": {KEY: VALUE},
                                "disabled": "false",
                            }
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        self.cli("--extract-secrets")
        data = self.read()["mcp"]["servers"]["a"]
        self.assertIs(data["disabled"], False)
        self.assertEqual(data["environment"], {KEY: "{env:" + KEY + "}"})
        self.assertEqual(data["command"], ["runner", "arg"])
        self.assertFalse(self.cli("--extract-secrets")["actions"])

    def test_continue_and_zed_nested_entries(self):
        for client in ("zed", "continue"):
            folder = self.root / ("." + client)
            folder.mkdir()
            self.file = folder / ("settings.json" if client == "zed" else "config.json")
            if client == "zed":
                data = {
                    "context_servers": {
                        "demo": {
                            "command": {"path": "demo", "env": {KEY: VALUE}},
                            "enabled": "true",
                        }
                    }
                }
            else:
                data = {
                    "experimental": {
                        "modelContextProtocolServers": [
                            {
                                "name": "demo",
                                "enabled": "true",
                                "transport": {
                                    "type": "stdio",
                                    "command": "demo",
                                    "env": {KEY: VALUE},
                                },
                            }
                        ]
                    }
                }
            self.file.write_text(json.dumps(data), encoding="utf8")
            self.cli("--extract-secrets")
            self.assertNotIn(VALUE, str(self.read()))
            self.assertEqual(load_custom_config(self.file).servers["demo"].env, {KEY: REF})
            self.assertFalse(self.cli("--extract-secrets")["actions"])

    def test_literal_executable_quotes_only(self):
        if sys.platform != "win32":
            self.skipTest("Windows path")
        self.write({"command": f'"{sys.executable}"'})
        self.cli()
        self.assertEqual(self.read()["mcpServers"]["a"]["command"], sys.executable)
        self.write({"command": '"C:\\missing path\\fake.exe" --other'})
        self.assertFalse(self.cli()["actions"])

    def test_revision_guard(self):
        self.write({"command": "demo", "enabled": "false"})
        cfg = load_custom_config(self.file)
        self.write({"command": "changed"})
        with self.assertRaisesRegex(ValueError, "changed"):
            apply_fixes(cfg)
        self.assertEqual(self.read()["mcpServers"]["a"]["command"], "changed")

    def test_pinning_from_local_versions_only(self):
        pins = self.root / "pins.json"
        pins.write_text(
            json.dumps({"npx": {"@demo/server": "1.2.3"}, "uvx": {"sample": "2.0.0"}}),
            encoding="utf8",
        )
        for cmd, args, expected in (
            ("cmd", ["/c", "npx", "-y", "@demo/server", "run"], ["@demo/server@1.2.3", "run"]),
            (
                "npx",
                ["--package=@demo/server@latest", "tool"],
                ["--package=@demo/server@1.2.3", "tool"],
            ),
            ("uvx", ["sample"], ["sample@2.0.0"]),
            ("uvx", ["--from", "sample", "tool"], ["sample==2.0.0", "tool"]),
        ):
            with (
                self.subTest(args=args),
                patch("subprocess.Popen") as proc,
                patch("socket.getaddrinfo") as dns,
            ):
                self.write({"command": cmd, "args": args})
                original = self.file.read_bytes()
                self.cli("--pin-versions", str(pins), "--dry-run")
                self.assertEqual(original, self.file.read_bytes())
                result = self.cli("--pin-versions", str(pins))
                self.assertIn("SEC003", [a["code"] for a in result["actions"]])
                entry = self.read()["mcpServers"]["a"]
                self.assertEqual(entry["args"][-len(expected) :], expected)
                self.assertFalse(self.cli("--pin-versions", str(pins))["actions"])
                proc.assert_not_called()
                dns.assert_not_called()

    def test_pinning_preserves_explicit_constraints_and_unknown_arguments(self):
        pins = self.root / "pins.json"
        pins.write_text('{"uvx":{"sample":"2.0"}}', encoding="utf8")
        for args in (
            ["sample@1.2.3"],
            ["--from", "sample>=1", "bin"],
            ["--unknown", "sample"],
            ["not-in-map"],
            ["./sample"],
        ):
            self.write({"command": "uvx", "args": args})
            self.assertFalse(self.cli("--pin-versions", str(pins))["actions"])
        pins.write_text('{"uvx":{"sample":"not-a-version"}}', encoding="utf8")
        self.write({"command": " uvx ", "args": ["sample"]})
        before = self.file.read_bytes()
        self.cli("--pin-versions", str(pins), status=2)
        self.assertEqual(before, self.file.read_bytes())
