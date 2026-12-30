"""Lifecycle and single-tool workflows on disposable profiles."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import main
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.lifecycle import edit_server
from mcp_remedy.redaction import MASK, scrub_tool
from mcp_remedy.security import inspect_launch


class Workflows(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "config.json"
        self.marker = self.root / "called"

    def cli(self, *args, status=0, text=False):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([*map(str, args), *(() if text else ("--json",))])
        value = out.getvalue()
        self.assertEqual(code, status, value)
        for secret in ("private-marker", "fake-secret", "sensitive-input"):
            self.assertNotIn(secret, value)
        return value if text else json.loads(value)

    def test_layouts(self):
        for file, fmt, positive in [
            ("cursor.json", "json_mcp_servers", False),
            ("vscode.jsonc", "json_vscode_servers", False),
            ("codex.toml", "toml_codex", True),
            ("zed.json", "json_zed_context_servers", True),
            ("continue.json", "json_continue_mcp", False),
            ("opencode.jsonc", "json_opencode", False),
            ("mcp-config.json", "json_copilot", False),
        ]:
            with self.subTest(file=file):
                path = self.root / file
                fixture = "copilot.json" if file == "mcp-config.json" else file
                path.write_bytes((Path(__file__).parent / "fixtures" / fixture).read_bytes())
                cfg = load_custom_config(path)
                self.assertEqual(cfg.config_format, fmt)
                for op in ("disable", "enable", "remove"):
                    old = path.read_bytes()
                    preview = self.cli(op, "demo", "--to", path, "--dry-run")
                    self.assertTrue(preview["changed"])
                    self.assertEqual(old, path.read_bytes())
                    self.assertIsNone(preview["backup"])
                    actual = self.cli(op, "demo", "--to", path)
                    self.assertEqual(actual["after"], preview["after"])
                    self.assertEqual(Path(actual["backup"]).read_bytes(), old)
                    new = load_custom_config(path)
                    self.assertIsNone(new.parse_error)
                    if op == "remove":
                        self.assertNotIn("demo", new.servers)
                        self.assertIsNone(actual["after"])
                    else:
                        now = new.servers["demo"]
                        self.assertEqual(now.disabled, op == "disable")
                        self.assertIs(
                            now.raw["enabled" if positive else "disabled"],
                            (op == "enable") == positive,
                        )
                        self.assertEqual(now.args, cfg.servers["demo"].args)
                        repeat = self.cli(op, "demo", "--to", path)
                        self.assertFalse(repeat["changed"])
                        self.assertIsNone(repeat["backup"])
                self.assertEqual(len(list(self.root.glob(file + ".bak.*"))), 3)

    def test_legacy_and_nested_flags(self):
        for filename, obj in [
            (
                "opencode.json",
                {
                    "mcp": {
                        "x": {
                            "type": "local",
                            "command": ["test"],
                            "enabled": False,
                            "extra": 42,
                        }
                    }
                },
            ),
            ("mcp-config.json", {"x": {"command": "test", "tools": ["abc"], "disabled": True}}),
            (
                "old.json",
                {
                    "mcpServers": [
                        {
                            "name": "x",
                            "transport": {"command": "test", "enabled": False},
                            "disabled": True,
                        }
                    ]
                },
            ),
        ]:
            path = self.root / filename
            path.write_text(json.dumps(obj))
            self.cli("enable", "x", "--to", path, "--no-backup")
            self.assertFalse(load_custom_config(path).servers["x"].disabled)
            self.cli("disable", "x", "--to", path, "--no-backup")
            self.assertEqual(json.loads(path.read_bytes()), obj)
            self.assertFalse(list(self.root.glob("*.bak.*")))

    def test_comment_retention_and_redaction(self):
        raw = """{
          // top
          "servers": {
            "a":{"command":"one"},
            /* note */ "x":{// inside
            "command":"two","args":["--token","private-marker","http://a"], "env":{"KEY":"fake-secret"}},
            "b":{"command":"three"}, // last
          }, "inputs":[1],
        }"""
        self.path.write_bytes(raw.replace("\n", "\r\n").encode("utf-8-sig"))
        output = self.cli("disable", "x", "--to", self.path, "--dry-run", text=True)
        self.assertIn("two", output)
        self.assertIn("REDACTED", output)
        for name in ("x", "b", "a"):
            self.cli("remove", name, "--to", self.path)
            current = self.path.read_bytes()
            for note in (
                b"// top",
                b"/* note */",
                b"// inside",
                b"// last",
                b"\r\n",
                b"\xef\xbb\xbf",
            ):
                self.assertIn(note, current)
        self.assertFalse(load_custom_config(self.path).servers)

    def test_continue_list_removal_and_stale_write(self):
        self.path.write_text("""{"experimental":{"modelContextProtocolServers":[
        {"name":"first","command":"a"}, // retained
        {"name":"next",/* native */"command":"b"},]}}""")
        cfg = load_custom_config(self.path)
        self.cli("remove", "first", "--to", self.path)
        self.assertIn("// retained", self.path.read_text())
        self.assertIn("/* native */", self.path.read_text())
        with self.assertRaisesRegex(ValueError, "changed"):
            edit_server(cfg, "next", "disable", dry_run=False)
        self.cli("remove", "absent", "--to", self.path, status=2)
        self.assertEqual(list(load_custom_config(self.path).servers), ["next"])

    def server(self, mode="healthy"):
        spec = {
            "command": sys.executable,
            "args": [
                str(Path(__file__).with_name("fake_mcp_server.py").resolve()),
                "--mode",
                mode,
            ],
            "env": {"FAKE_TOKEN": "fake-secret", "FAKE_CALL_MARKER": str(self.marker)},
        }
        self.path.write_text(json.dumps({"mcpServers": {"local": spec}}))

    def call(self, *args, name="echo", server="local", **opts):
        return self.cli(
            "call", "--client", self.path, "--server", server, "--tool", name, *args, **opts
        )

    def test_live_call_and_schema(self):
        self.server()
        dry = self.call("--dry-run")
        self.assertEqual(dry["inputSchema"], {"type": "object"})
        self.assertFalse(self.marker.exists())
        args = self.root / "args.json"
        args.write_text('{"text":"hello","nested":{"password":"sensitive-input"}}')
        result = self.call("--args-file", args)
        self.assertTrue(self.marker.exists())
        self.assertGreater(result["latency_ms"], 0)
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["text"], "hello")
        self.assertIn("REDACTED", result["structuredContent"]["nested"]["password"])
        self.assertIn("REDACTED", result["content"][0]["text"])
        self.assertIn("hello", self.call("--args", args.read_text(), text=True))

    def test_errors_and_invalid_inputs(self):
        self.server()
        for raw in ("[]", "null", "{", "NaN", '{"x":1,"x":1}'):
            self.call("--args", raw, status=2)
        self.call("--args-file", self.root / "missing", status=2)
        self.call("--timeout", "0", status=2)
        self.call(server="missing", status=2)
        self.assertIn("echo", self.call(name="ehco", status=2)["suggestions"])
        self.assertFalse(self.marker.exists())
        for mode in ("tool-error", "rpc-error", "bad-result", "crash"):
            self.server(mode)
            result = self.call(status=1)
            self.assertTrue(result["isError"])
            if mode != "bad-result":
                self.assertIn("stderr", result)
        self.server("no-tools")
        self.call(status=2)
        self.server("paged")
        self.assertFalse(self.call(name="last")["isError"])

    def test_schema_does_not_reveal_credential_defaults(self):
        self.server()
        schema = {
            "properties": {
                "apiKey": {
                    "type": "string",
                    "default": "private-marker",
                    "examples": ["fake-secret"],
                }
            }
        }
        result = scrub_tool({"inputSchema": schema}, {}, load_custom_config(self.path))
        self.assertEqual(
            result["inputSchema"]["properties"]["apiKey"],
            {"type": "string", "default": MASK, "examples": MASK},
        )

    def test_last_codex_table(self):
        path = self.root / "last.toml"
        path.write_text('model="test"\n[mcp_servers."x.y"]\ncommand="demo"\n')
        self.cli("remove", "x.y", "--to", path)
        self.assertEqual(path.read_text(), 'model="test"\n')

    def last_server(self, filename, layout, collection):
        # Exercise the native path, not just its string representation in a mocked call.
        path = self.root / "测试用户" / "my docs" / filename
        path.parent.mkdir(parents=True)
        if layout == "toml_codex":
            raw = (
                '# keep\nmodel = "test"\n[mcp_servers."果汁.1"]\ncommand = "example"\n'
                '[mcp_servers."果汁.1".env]\nMODE = "demo"\n'
                "# project settings\n[project]\nactive = true\n"
            )
        else:
            raw = (
                '{ // keep\n"models": ["中文"],\n'
                + collection
                + ', /* trailing */ "project": {"active": true},\n}'
            )
        path.write_bytes(raw.replace("\n", "\r\n").encode("utf-8-sig"))
        for op, changed in (
            ("disable", True),
            ("disable", False),
            ("enable", True),
            ("enable", False),
            ("disable", True),
            ("disable", False),
            ("remove", True),
        ):
            before = path.read_bytes()
            backups = set(path.parent.glob("*.bak.*"))
            cfg = load_custom_config(path)
            self.assertEqual(cfg.config_format, layout)
            self.assertIsNone(cfg.parse_error)
            result = edit_server(cfg, "果汁.1", op, dry_run=False)
            self.assertIs(result["changed"], changed)
            new = set(path.parent.glob("*.bak.*")) - backups
            if changed:
                self.assertEqual(new, {Path(result["backup"])})
                self.assertEqual(Path(result["backup"]).read_bytes(), before)
            else:
                self.assertIsNone(result["backup"])
                self.assertFalse(new)
                self.assertEqual(path.read_bytes(), before)
            current = load_custom_config(path)
            self.assertIsNone(current.parse_error)
            self.assertEqual(current.config_format, layout)
            if op != "remove":
                self.assertIs(current.servers["果汁.1"].disabled, op == "disable")
        self.assertFalse(current.servers)
        result = path.read_bytes()
        self.assertTrue(result.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", result.replace(b"\r\n", b""))
        self.assertIn(b"keep", result)
        if layout == "toml_codex":
            self.assertIn(b"# project settings", result)
            self.assertIn(b'model = "test"', result)
            self.assertIn(b"[project]\r\nactive = true", result)
        else:
            self.assertIn(b"/* trailing */", result)
            self.assertIn(b"// inside", result)
            self.assertIn(b'"project": {"active": true}', result)
            self.assertIn('"models": ["中文"]', result.decode("utf8"))

    def test_last_json_server(self):
        self.last_server(
            "mcp.json",
            "json_mcp_servers",
            '"mcpServers":{"果汁.1":{ // inside\n"command":"example"}, /* , */ }',
        )

    def test_last_vscode_server(self):
        self.last_server(
            "vscode.jsonc",
            "json_vscode_servers",
            '"servers":{"果汁.1":{"command":"example" // inside\n}, // ,\n}',
        )

    def test_last_toml_server_with_env(self):
        self.last_server("config.toml", "toml_codex", "")

    def test_last_zed_server(self):
        self.last_server(
            "settings.json",
            "json_zed_context_servers",
            '"context_servers":{"果汁.1":{"command":{"path":"example", // inside\n}},}',
        )

    def test_last_continue_server(self):
        self.last_server(
            "profile.json",
            "json_continue_mcp",
            '"mcpServers":[{"name":"果汁.1","transport":{"command":"example" // inside\n}},]',
        )

    def test_last_experimental_continue_server(self):
        self.last_server(
            "continue.json",
            "json_continue_mcp",
            '"experimental":{"modelContextProtocolServers":[{"name":"果汁.1", // inside\n"command":"example"}]}',
        )

    def test_last_opencode_server(self):
        self.last_server(
            "opencode.jsonc",
            "json_opencode",
            '"mcp":{"servers":{"果汁.1":{"type":"local", // inside\n"command":["example"]},}, "timeout":5}',
        )

    def test_last_legacy_opencode_server(self):
        self.last_server(
            "opencode.json",
            "json_opencode",
            '"mcp":{"果汁.1":{"type":"remote", // inside\n"url":"https://example.test/"},}',
        )

    def test_last_copilot_server(self):
        self.last_server(
            "mcp-config.json",
            "json_copilot",
            '"mcpServers":{"果汁.1":{ // inside\n"command":"example","tools":["*"]},}',
        )

    def test_real_stdio_unicode_path_and_spaces(self):
        folder = self.root / "测试用户" / "my docs"
        folder.mkdir(parents=True)
        script = folder / "我的 server.py"
        script.write_bytes(Path(__file__).with_name("fake_mcp_server.py").read_bytes())
        self.path = folder / "mcp.json"
        self.path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "local": {
                            "command": sys.executable,
                            "cwd": str(folder),
                            "args": [str(script)],
                        }
                    }
                }
            )
        )
        args = folder / "输入 文件.json"
        args.write_text(
            json.dumps({"path": r"C:\Users\测试用户\my docs\mcp.json"}), encoding="utf-8-sig"
        )
        self.assertEqual(
            self.call("--args-file", args)["structuredContent"], json.loads(args.read_bytes())
        )

    def test_cli_media_sizes(self):
        self.server("media")
        data = self.call()
        self.assertEqual([block["bytes"] for block in data["content"]], [196608, 2, 6, 1, None])
        self.assertNotIn("QUJD", json.dumps(data))
        self.assertEqual(data["content"][2]["mimeType"], "text/plain")

    def test_terminal_media_is_summarized(self):
        self.server("media")
        output = self.call(text=True)
        self.assertIn("audio/wav", output)
        self.assertIn("application/pdf", output)
        self.assertNotIn("QUJD", output)
        self.assertLess(len(output), 1000)

    def test_large_structured_and_text_results(self):
        self.server("large")
        data = self.call()
        self.assertIn("[truncated]", data["content"][0]["text"])
        self.assertIn("REDACTED", data["content"][0]["text"])
        self.assertIn("[truncated]", str(data["structuredContent"]))
        self.assertLess(len(json.dumps(data)), 20000)

    def test_many_small_results_share_one_limit(self):
        self.server("many")
        output = self.call(text=True)
        self.assertIn("[truncated]", output)
        self.assertLess(len(output), 35000)

    def test_long_stderr_line_does_not_split_secret(self):
        self.server("long-stderr")
        result = self.call(status=1)
        self.assertIn("[truncated]", result["stderr"])
        self.assertNotIn("fake", result["stderr"])
        self.assertNotIn("secret", result["stderr"])

    def test_duplicate_advertised_name_never_called(self):
        self.server("duplicate")
        self.assertIn("ambiguous", self.call(status=1)["error"])
        self.assertFalse(self.marker.exists())

    def test_unicode_escaped_secret_echo(self):
        self.server()
        secret = '果汁"private-marker'
        data = self.call("--args", json.dumps({"nested": {"apiKey": secret}}))
        self.assertNotIn("u679c", data["content"][0]["text"])
        self.assertIn("REDACTED", data["content"][0]["text"])

    def test_credential_schema_examples_and_echoes(self):
        self.server()
        schema = {
            "properties": {"token": {"enum": ["hidden-one"], "description": "hidden-one"}},
            "examples": [{"password": "hidden-two"}],
            "description": "hidden-two",
        }
        result = scrub_tool({"inputSchema": schema}, {}, load_custom_config(self.path))
        self.assertNotIn("hidden-", str(result))

    def test_quoted_credential_in_unstructured_error(self):
        self.server()
        error = json.dumps({"password": 'part"private-marker'})
        result = scrub_tool({"error": error}, {}, load_custom_config(self.path))
        self.assertNotIn("private-marker", result["error"])
        self.assertIn("REDACTED", result["error"])

    def test_call_scrubs_echoed_schema_defaults(self):
        self.server("inspector")
        data = self.call("--args", '{"text":"schema-private"}', name="inspect <b>工具</b>")
        self.assertNotIn("schema-private", str(data))
        self.assertIn("REDACTED", str(data))

    def test_call_redacts_header_tokens_without_bearer_prefix(self):
        self.server()
        cfg = load_custom_config(self.path)
        spec = cfg.servers["local"]
        spec.headers = {"Authorization": "Bearer xyz"}
        spec.raw["env_http_headers"] = {"X-Custom": "TEST_VAR"}
        with patch.dict(os.environ, {"TEST_VAR": "Bearer sensitive-input"}):
            data = scrub_tool({"stderr": "xyz sensitive-input"}, {}, cfg)
            self.assertEqual(data["stderr"], MASK + " " + MASK)

    def test_runtime_variables(self):
        path = self.root / "config.toml"
        path.write_text("""[mcp_servers.browser]
command="browser"
env_vars=["BROWSER_USE_ACCESS_TOKEN","CODEX_WINDOWS_REGISTERED_CORE","MISSING_USER_VAR"]
args=["${BROWSER_USE_ACCESS_URL}"]
""")
        self.path.write_text(
            '{"servers":{"v":{"command":"demo","args":["${workspaceFolder}","${userHome}","${env:MISSING_USER_VAR}"]}}}'
        )
        with patch.dict(os.environ, {}, clear=True):
            for file in (path, self.path):
                cfg = load_custom_config(file)
                issues = inspect_launch(cfg, next(iter(cfg.servers.values())))
                messages = [i.message for i in issues if i.code == "SEC007"]
                self.assertEqual(
                    messages,
                    ["Environment references unavailable in this process: MISSING_USER_VAR"],
                )
