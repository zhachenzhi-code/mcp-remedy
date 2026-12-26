"""Offline scaffolding and portable profiles through the CLI and native writers."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.bundle import load_bundle
from mcp_remedy.cli import main
from mcp_remedy.diagnostics import diagnose_config
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.templates import build_server


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "input.json"
        self.bundle = self.root / "profile.json"
        self.target = self.root / "config.toml"

    def cli(self, *args, code=0, as_json=True):
        out = io.StringIO()
        with redirect_stdout(out):
            result = main(["--no-color", *map(str, args), *(["--json"] if as_json else [])])
        self.assertEqual(result, code, out.getvalue())
        self.assertNotIn("never-show", out.getvalue())
        self.assertFalse(list(self.root.rglob(".mcp-remedy-*")))
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def export(self, *args, code=0):
        return self.cli("export", "--from", self.source, "-o", self.bundle, *args, code=code)

    def write(self, **servers):
        self.source.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    def test_templates_and_runners(self):
        items = self.cli("templates")["templates"]
        self.assertEqual(
            {t["name"] for t in items},
            {
                "filesystem",
                "github",
                "fetch",
                "memory",
                "postgres",
                "sqlite",
                "playwright",
                "sequential-thinking",
                "brave-search",
                "context7",
            },
        )
        listing = self.cli("templates", as_json=False)
        for t in items:
            self.assertIn(t["name"], listing)
            self.assertTrue(t["description"])
            server = build_server(t["name"], platform="linux")
            self.assertEqual(server.transport, t["transport"])
            self.assertEqual(sorted(server.env), t["required_env"])
            win = build_server(t["name"], platform="win32")
            if server.command == "npx":
                self.assertEqual(win.command, "cmd")
                self.assertEqual(win.args, ["/c", "npx", *server.args])
            else:
                self.assertEqual(win, server)
        with self.assertRaises(ValueError):
            build_server("filesystem", args=["A&B"], platform="win32")
        self.assertEqual(
            build_server(
                "filesystem", args=["A&B"], platform="win32", raw_command=True
            ).command,
            "npx",
        )

    def test_add_jsonc_dry_run_backup_and_overwrite(self):
        original = b'\xef\xbb\xbf{\r\n  // existing\r\n  "servers": { /* keep */ },\r\n}\r\n'
        target = self.root / ".vscode/mcp.json"
        target.parent.mkdir()
        target.write_bytes(original)
        opts = [
            "add",
            "filesystem",
            "--name",
            "files",
            "--to",
            target,
            "--raw-command",
            "--arg",
            "project one",
            "--arg",
            "project two",
            "--env",
            "MY_TOKEN=never-show=a",
        ]
        result = self.cli(*opts, "--dry-run")
        self.assertTrue(result["dry_run"])
        self.assertIsNone(result["backup"])
        self.assertEqual(target.read_bytes(), original)
        result = self.cli(*opts)
        self.assertEqual(Path(result["backup"]).read_bytes(), original)
        self.assertTrue(target.read_bytes().startswith(b"\xef\xbb\xbf{\r\n"))
        self.assertIn(b"// existing", target.read_bytes())
        self.assertIn(b"/* keep */", target.read_bytes())
        spec = load_custom_config(target).servers["files"]
        self.assertEqual(spec.args[-2:], ["project one", "project two"])
        self.assertEqual(spec.env["MY_TOKEN"], "never-show=a")
        other = ["add", "fetch", "--name", "files", "--to", target]
        self.assertEqual(self.cli(*other)["actions"][0]["action"], "skip")
        self.assertEqual(
            self.cli(*other, "--no-backup", "--overwrite")["actions"][0]["action"], "update"
        )
        self.assertEqual(load_custom_config(target).servers["files"].command, "uvx")
        self.assertEqual(len(list(target.parent.glob("*.bak.*"))), 1)

    def test_add_client_placeholder_and_invalid_input(self):
        with patch.object(Path, "home", return_value=self.root):
            self.cli("add", "github", "--to", "kiro", as_json=False)
        server = load_custom_config(self.root / ".kiro/settings/mcp.json").servers["github"]
        self.assertEqual(
            server.env["GITHUB_PERSONAL_ACCESS_TOKEN"], "${GITHUB_PERSONAL_ACCESS_TOKEN}"
        )
        for args in (["bogus"], ["memory", "--env", "never-show"], ["memory", "--name", " "]):
            self.cli("add", *args, "--to", self.target, code=2)
        self.assertFalse(self.target.exists())

    def test_placeholders_and_all_seven_layouts(self):
        self.write(
            local={
                "command": "uvx",
                "args": ["--token", "never-show-arg", "--key=never-show-inline"],
                "env": {
                    "LANG": "zh",
                    "SERVICE_TOKEN": "never-show-token",
                    "PASSWORD": "x",
                    "API_KEY": "${EXISTING}",
                },
                "clientOnly": "never-show-extra",
            },
            web={
                "url": "https://host/mcp",
                "headers": {
                    "Authorization": "Bearer never-show-http",
                    "X-Api-Key": "never-show-key",
                    "Accept": "application/json",
                },
            },
            off={"command": "sleep", "disabled": True},
            skip={"command": "ignored"},
        )
        summary = self.export(
            "--only", "local,web,off,skip", "--exclude", "skip", "--include-disabled"
        )
        text = self.bundle.read_text(encoding="utf-8")
        self.assertNotIn("never-show", text)
        data = json.loads(text)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(set(data["servers"]), {"local", "web", "off"})
        self.assertEqual(data["required_env"], summary["required_env"])
        self.assertIn("EXISTING", summary["required_env"])
        env = data["servers"]["local"]["env"]
        self.assertEqual(env["LANG"], "zh")
        self.assertEqual(env["SERVICE_TOKEN"], "${SERVICE_TOKEN}")
        self.assertEqual(env["PASSWORD"], "${PASSWORD}")
        headers = data["servers"]["web"]["headers"]
        self.assertEqual(headers["Accept"], "application/json")
        self.assertTrue(headers["Authorization"].startswith("Bearer ${"))
        for name in (
            "config.toml",
            ".vscode/mcp.json",
            "zed/settings.json",
            ".continue/config.json",
            "opencode.jsonc",
            "mcp-config.json",
            "plain.json",
        ):
            with self.subTest(name=name):
                target = self.root / name
                self.cli("import", self.bundle, "--to", target)
                result = load_custom_config(target)
                self.assertIsNone(result.parse_error)
                self.assertEqual(result.servers["local"].env, env)
                self.assertEqual(result.servers["web"].headers, headers)
                self.assertNotIn("SEC002", [i.code for i in diagnose_config(result)])
                self.assertTrue(result.servers["off"].disabled)
                self.assertNotIn("never-show", target.read_text(encoding="utf-8"))

    def test_urls_existing_refs_and_explicit_secrets(self):
        self.write(
            off={"disabled": True, "command": "ignore"},
            remote={
                "url": "https://user:never-show-url@host/mcp?code=never-show-query",
                "headers": {"Cookie": "never-show-cookie"},
            },
            db={
                "command": "node",
                "args": ["postgres://foo:never-show-db@db/data"],
                "env": {"DATABASE_URI": "never-show-dsn"},
            },
        )
        self.export()
        data = self.bundle.read_text(encoding="utf-8")
        self.assertNotIn("never-show", data)
        self.assertNotIn("off", json.loads(data)["servers"])
        self.bundle = self.root / "unsafe.json"
        self.export("--include-secrets")
        raw = self.bundle.read_text(encoding="utf-8")
        for value in ("url", "query", "cookie", "db", "dsn"):
            self.assertIn("never-show-" + value, raw)

    def test_codex_reference_export_does_not_expand_env(self):
        self.source = self.root / "source.toml"
        self.source.write_text(
            '[mcp_servers.web]\nurl="https://host"\nbearer_token_env_var="AUTH_VAR"\n'
            'env_http_headers = {X-Test = "CUSTOM_VAR"}\n',
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"AUTH_VAR": "never-show-real"}):
            summary = self.export()
        self.assertEqual(summary["required_env"], ["AUTH_VAR", "CUSTOM_VAR"])
        self.assertNotIn("never-show", self.bundle.read_text())
        self.assertEqual(
            load_bundle(self.bundle).servers["web"].headers["X-Test"], "${CUSTOM_VAR}"
        )

    def test_suffixed_secrets_and_client_references(self):
        self.write(
            local={
                "command": "demo",
                "env": {
                    "AUTH_TOKEN_2": "never-show-numbered",
                    "CLIENT_SECRET_VALUE": "never-show-suffixed",
                    "API_KEY": "${env:LOCAL_KEY}",
                },
            },
            remote={
                "url": "https://example.test",
                "headers": {
                    "Authorization": "Bearer {env:HTTP_KEY}",
                    "X-Token-Backup": "never-show-header",
                },
            },
        )
        summary = self.export()
        self.assertEqual(
            set(summary["required_env"]),
            {
                "AUTH_TOKEN_2",
                "CLIENT_SECRET_VALUE",
                "LOCAL_KEY",
                "HTTP_KEY",
                "REMOTE_X_TOKEN_BACKUP",
            },
        )
        self.assertNotIn("never-show", self.bundle.read_text())
        self.assertEqual(
            load_bundle(self.bundle).servers["remote"].headers["Authorization"],
            "Bearer ${HTTP_KEY}",
        )

    def test_export_rejects_credentials_in_identifiers_and_cleans_failed_writes(self):
        self.write(
            **{"never-show-name": {"command": "test", "env": {"TOKEN": "never-show-name"}}}
        )
        self.export(code=2)
        self.assertFalse(self.bundle.exists())
        self.write(ok={"command": "test"})
        with patch("mcp_remedy.storage.os.fsync", side_effect=OSError("write failed")):
            self.export(code=2)
        self.assertFalse(self.bundle.exists())

    def test_import_only_overwrite_and_backup(self):
        original = b'# retained\nmodel = "demo"\n[mcp_servers.one]\ncommand = "old"\n'
        self.target.write_bytes(original)
        self.write(one={"command": "new"}, two={"command": "second"})
        self.export()
        args = ["import", self.bundle, "--to", self.target, "--only", "one"]
        self.assertEqual(self.cli(*args)["actions"][0]["action"], "skip")
        self.cli(*args, "--overwrite", "--dry-run")
        self.assertEqual(self.target.read_bytes(), original)
        self.assertFalse(list(self.root.glob("*.bak.*")))
        result = self.cli(*args, "--overwrite")
        self.assertEqual(Path(result["backup"]).read_bytes(), original)
        self.assertTrue(self.target.read_bytes().startswith(b'# retained\nmodel = "demo"'))
        servers = load_custom_config(self.target).servers
        self.assertEqual(list(servers), ["one"])
        self.assertEqual(servers["one"].command, "new")

    def check_add(self, relative, seed, fmt):
        target = self.root / relative
        args = ["add", "github", "--name", "my.repo", "--to", target]
        self.assertTrue(self.cli(*args, "--dry-run")["dry_run"])
        self.assertFalse(target.exists())
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(seed)
        self.assertIsNone(self.cli(*args, "--dry-run")["backup"])
        self.assertEqual(list(target.parent.iterdir()), [target])
        self.assertEqual(target.read_bytes(), seed)
        with patch("mcp_remedy.storage.os.replace", wraps=os.replace) as replace:
            result = self.cli(*args)
            replace.assert_called_once()
            staged, dest = replace.call_args.args
            self.assertEqual(staged.parent, target.parent)
            self.assertEqual(dest, target)
        self.assertEqual(Path(result["backup"]).read_bytes(), seed)
        cfg = load_custom_config(target)
        self.assertIsNone(cfg.parse_error)
        self.assertEqual(cfg.config_format, fmt)
        self.assertEqual(set(cfg.servers), {"my.repo", "old"})
        self.assertEqual(cfg.servers["old"].command, "keep")
        self.assertEqual(cfg.servers["my.repo"].command, "docker")
        self.assertEqual(cfg.servers["my.repo"].env, build_server("github").env)
        self.assertEqual(self.cli(*args)["actions"][0]["action"], "skip")
        self.assertEqual(len(list(target.parent.glob("*.bak.*"))), 1)
        return target

    def test_add_standard_json(self):
        path = self.check_add(
            "plain.json", b'{"mcpServers":{"old":{"command":"keep"}}}', "json_mcp_servers"
        )
        self.assertIn("my.repo", json.loads(path.read_bytes())["mcpServers"])

    def test_add_vscode(self):
        path = self.check_add(
            ".vscode/mcp.json", b'{"servers":{"old":{"command":"keep"}}}', "json_vscode_servers"
        )
        self.assertEqual(json.loads(path.read_bytes())["servers"]["my.repo"]["type"], "stdio")

    def test_add_codex(self):
        path = self.check_add(
            "config.toml", b'[mcp_servers.old]\ncommand = "keep"\n', "toml_codex"
        )
        self.assertIn(b'[mcp_servers."my.repo".env]', path.read_bytes())

    def test_add_zed(self):
        path = self.check_add(
            "zed/settings.json",
            b'{"context_servers":{"old":{"command":{"path":"keep"}}}}',
            "json_zed_context_servers",
        )
        self.assertEqual(
            json.loads(path.read_bytes())["context_servers"]["my.repo"]["command"]["path"],
            "docker",
        )

    def test_add_continue_list(self):
        path = self.check_add(
            ".continue/config.json",
            b'{"mcpServers":[{"name":"old","command":"keep"}]}',
            "json_continue_mcp",
        )
        self.assertEqual(
            json.loads(path.read_bytes())["mcpServers"][1]["transport"]["type"], "stdio"
        )

    def test_add_opencode(self):
        path = self.check_add(
            "opencode.json",
            b'{"mcp":{"servers":{"old":{"type":"local","command":["keep"]}}}}',
            "json_opencode",
        )
        self.assertEqual(
            json.loads(path.read_bytes())["mcp"]["servers"]["my.repo"]["command"][0], "docker"
        )

    def test_add_copilot(self):
        path = self.check_add(
            "mcp-config.json", b'{"mcpServers":{"old":{"command":"keep"}}}', "json_copilot"
        )
        self.assertEqual(
            json.loads(path.read_bytes())["mcpServers"]["my.repo"]["type"], "local"
        )

    def test_add_close_typo_suggests_template(self):
        error = self.cli("add", "githb", "--to", self.target, code=2)
        self.assertEqual(error["error"], "Unknown template 'githb'. Did you mean: github?")
        self.assertFalse(self.target.exists())

    def test_add_unrelated_typo_lists_catalog(self):
        with self.assertRaisesRegex(ValueError, "mcp-remedy templates"):
            build_server("zzzzzz")

    def test_add_rejects_nul_and_control_characters(self):
        for option, arg in [
            ("--arg", "bad\x00"),
            ("--env", "A=bad\x00"),
            ("--name", "bad\x7f"),
        ]:
            self.cli("add", "github", "--to", self.target, option, arg, code=2)
        self.assertFalse(self.target.exists())

    def test_add_dry_run_rejects_directory(self):
        self.target.mkdir()
        self.cli("add", "github", "--to", self.target, "--dry-run", code=2)

    def test_add_publish_failure_preserves_original(self):
        self.target.write_bytes(b"# untouched")
        with patch("mcp_remedy.storage.os.replace", side_effect=PermissionError("busy")):
            self.cli("add", "fetch", "--to", self.target, code=2)
        self.assertEqual(self.target.read_bytes(), b"# untouched")

    def test_secret_matching_flag_name_does_not_replace_the_flag(self):
        self.write(local={"command": "demo", "args": ["--token", "token"]})
        self.export()
        self.assertEqual(
            load_bundle(self.bundle).servers["local"].args, ["--token", "${LOCAL_ARG_2}"]
        )

    def test_flag_forms_keep_argument_boundaries(self):
        args = [
            "--token",
            "x",
            "--api-key=never-show,two",
            "--password",
            "a b",
            "--TOKEN=${EXISTING}",
            "ok",
        ]
        self.write(local={"command": "node", "args": args})
        summary = self.export()
        self.assertEqual(
            summary["required_env"], ["EXISTING", "LOCAL_ARG_2", "LOCAL_ARG_3", "LOCAL_ARG_5"]
        )
        self.assertEqual(
            load_bundle(self.bundle).servers["local"].args,
            [
                "--token",
                "${LOCAL_ARG_2}",
                "--api-key=${LOCAL_ARG_3}",
                "--password",
                "${LOCAL_ARG_5}",
                "--TOKEN=${EXISTING}",
                "ok",
            ],
        )

    def test_url_full_placeholder_even_with_unlabelled_query(self):
        self.write(
            remote={"url": "https://user:p@ss@host/?api_key=never-show"},
            signed={"url": "https://host/mcp?never-show"},
            plain={"url": "https://host/plain"},
        )
        self.assertEqual(self.export()["required_env"], ["REMOTE_URL", "SIGNED_URL"])
        servers = load_bundle(self.bundle).servers
        self.assertEqual(servers["remote"].url, "${REMOTE_URL}")
        self.assertEqual(servers["signed"].url, "${SIGNED_URL}")
        self.assertEqual(servers["plain"].url, "https://host/plain")

    def reject(self, payload):
        self.bundle.write_bytes(
            payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        )
        with patch("mcp_remedy.cli.resolve_endpoint") as resolve:
            self.cli("import", self.bundle, "--to", self.target, "--only", "good", code=2)
            resolve.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_invalid_names_before_target_resolution(self):
        server = {"transport": "stdio", "command": "test"}
        for key in ["", "  ", " bad", "bad\nkey", "bad\x7f", "bad\u202e", "\udfff"]:
            self.reject({"schema_version": 1, "servers": {"good": server, key: server}})

    def test_reject_bad_envelopes_and_constants(self):
        for raw in [
            b"\xff",
            b'{"schema_version":1,"servers":{},"extra":NaN}',
            {"schema_version": 1, "servers": {}, "unknown": True},
            {"schema_version": 1, "servers": {}, "required_env": ["bad-key"]},
            {"schema_version": 1.0, "servers": {}},
            {"schema_version": 1, "servers": []},
            {"schema_version": 1, "servers": None},
        ]:
            self.reject(raw)

    def test_reject_even_unselected_invalid_local_entries(self):
        good = {"transport": "stdio", "command": "test"}
        for bad in [
            42,
            None,
            {},
            {**good, "command": "bad\x00"},
            {**good, "args": [False]},
            {**good, "env": {"A=B": "never-show"}},
            {**good, "cwd": ""},
            {**good, "env": {"A": 1}},
            {**good, "disabled": 1},
            {**good, "url": "https://host"},
        ]:
            self.reject({"schema_version": 1, "servers": {"good": good, "bad": bad}})

    def test_reject_invalid_remote_entries(self):
        good = {"transport": "http", "url": "https://example.org"}
        for bad in [
            {"url": "ftp://host"},
            {"url": "https://[bad"},
            {"url": "https://host:99999"},
            {"headers": {"Bad Key": "value"}},
            {"headers": {"X": "a\r\nY: never-show"}},
        ]:
            self.reject(
                {"schema_version": 1, "servers": {"good": good, "bad": {**good, **bad}}}
            )

    def test_invalid_profiles_never_touch_target(self):
        self.write(one={"command": "new"})
        self.export("--only", "missing", code=2)
        self.assertFalse(self.bundle.exists())
        self.export()
        before = self.bundle.read_bytes()
        self.export(code=2)
        self.cli("import", self.bundle, "--to", self.bundle, code=2)
        self.assertEqual(before, self.bundle.read_bytes())
        self.target.write_bytes(b"# keep\n")
        for raw in (
            "invalid",
            "[]",
            '{"schema_version":true,"servers":{}}',
            '{"schema_version":1,"servers":{},"servers":{}}',
            '{"schema_version":2,"servers":{}}',
            '{"schema_version":1,"servers":{"x":{"transport":"stdio","command":"test","args":2}}}',
            '{"schema_version":1,"servers":{"x":{"transport":"stdio","command":"test","raw":{}}}}',
            '{"schema_version":1,"servers":{"x":{"transport":"http","url":"https://host","headers":[]}}}',
        ):
            self.bundle.write_text(raw)
            self.cli("import", self.bundle, "--to", self.target, "--overwrite", code=2)
            self.assertEqual(self.target.read_bytes(), b"# keep\n")
            self.assertFalse(list(self.root.glob("*.bak.*")))
