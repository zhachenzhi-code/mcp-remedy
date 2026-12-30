"""Phase 1 (v2.0) architecture tests: profiles, unified mutations, edit, templates, snapshots."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import main
from mcp_remedy.clients import PROFILES, UnsupportedOperation, profile_for
from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.diagnostics import diagnose_config
from mcp_remedy.discovery import discover_configs, load_custom_config
from mcp_remedy.fixer import apply_fixes
from mcp_remedy.models import ClientConfig
from mcp_remedy.mutations import (
    RemoveServer,
    ToggleServer,
    mutate_config,
)
from mcp_remedy.parsers import load_client_config
from mcp_remedy.policy import load_policy
from mcp_remedy.snapshot import snapshot_config

FIXTURES = Path(__file__).parent / "fixtures"


class Phase1Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def cli(self, *args, status=0, text=False):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main([*map(str, args), *(() if text else ("--json",))])
        raw = out.getvalue()
        self.assertEqual(rc, status, raw)
        return raw if text else json.loads(raw)

    # ------------------------------------------------------------------
    # 1. Declarative ClientProfile & Toggle Capability Enforcement
    # ------------------------------------------------------------------

    def test_clients_command_and_registry(self):
        all_clients = self.cli("clients")["clients"]
        self.assertEqual(len(all_clients), len(PROFILES))
        by_id = {c["client_id"]: c for c in all_clients}
        self.assertEqual(by_id["cursor"]["toggle"]["mode"], "unsupported")
        self.assertEqual(by_id["codex"]["toggle"]["mode"], "entry_flag")
        self.assertEqual(by_id["codex"]["toggle"]["flag"], "enabled")
        self.assertEqual(by_id["gemini-cli"]["toggle"]["mode"], "exclude_list")
        self.assertEqual(by_id["gemini-cli"]["toggle"]["path"], "mcp.excluded")
        self.assertEqual(by_id["claude-desktop"]["env_style"], "none")
        single = self.cli("clients", "gemini-cli")["client"]
        self.assertEqual(single["client_id"], "gemini-cli")
        text_out = self.cli("clients", "cursor", text=True)
        self.assertIn("unsupported", text_out)
        self.cli("clients", "nonexistent", status=2)

    def test_unsupported_toggle_clients_refuse_fake_writes(self):
        for cid, fmt in (
            ("cursor", "json_mcp_servers"),
            ("claude-desktop", "json_mcp_servers"),
            ("claude-code", "json_mcp_servers"),
            ("vscode", "json_vscode_servers"),
            ("copilot", "json_copilot"),
            ("zed", "json_zed_context_servers"),
            ("continue", "json_continue_mcp"),
            ("trae", "json_mcp_servers"),
        ):
            with self.subTest(client=cid):
                path = self.root / f"{cid}.json"
                if fmt == "json_vscode_servers":
                    raw = '{"servers": {"demo": {"command": "node"}}}'
                elif fmt == "json_zed_context_servers":
                    raw = '{"context_servers": {"demo": {"command": "node"}}}'
                elif fmt == "json_continue_mcp":
                    raw = '{"mcpServers": [{"name": "demo", "command": "node"}]}'
                else:
                    raw = '{"mcpServers": {"demo": {"command": "node"}}}'
                path.write_text(raw, encoding="utf8")
                cfg = load_client_config(
                    ClientConfig(cid, PROFILES[cid].client_name, path, fmt, exists=True)
                )
                before = path.read_bytes()
                for disabled in (True, False):
                    with self.assertRaises(UnsupportedOperation):
                        mutate_config(cfg, [ToggleServer("demo", disabled=disabled)])
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(list(self.root.glob(f"{cid}.json.bak.*")))

    def test_gemini_cli_exclude_list_toggle_and_remove(self):
        path = self.root / "gemini-settings.json"
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "alpha": {"command": "node", "args": ["a.js"], "trust": True},
                        "beta": {"command": "node", "args": ["b.js"]},
                    }
                }
            ),
            encoding="utf8",
        )
        cfg = load_client_config(
            ClientConfig("gemini-cli", "Gemini CLI", path, "json_mcp_servers", exists=True)
        )
        self.assertFalse(cfg.servers["alpha"].disabled)

        # Disable via mcp.excluded without writing fake entry-level disabled flag
        res = mutate_config(cfg, [ToggleServer("alpha", disabled=True)])
        self.assertTrue(res.changed)
        doc = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual(doc["mcp"]["excluded"], ["alpha"])
        self.assertNotIn("disabled", doc["mcpServers"]["alpha"])
        self.assertTrue(cfg.servers["alpha"].disabled)

        # Idempotent repeat disable creates no backup
        backups_before = list(self.root.glob("gemini-settings.json.bak.*"))
        repeat = mutate_config(cfg, [ToggleServer("alpha", disabled=True)])
        self.assertFalse(repeat.changed)
        self.assertIsNone(repeat.backup)
        self.assertEqual(list(self.root.glob("gemini-settings.json.bak.*")), backups_before)

        # Enable removes from mcp.excluded
        res2 = mutate_config(cfg, [ToggleServer("alpha", disabled=False)])
        self.assertTrue(res2.changed)
        doc = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual(doc["mcp"]["excluded"], [])
        self.assertFalse(cfg.servers["alpha"].disabled)

        # Disable again, then remove cleans up mcp.excluded too
        mutate_config(cfg, [ToggleServer("alpha", disabled=True)])
        mutate_config(cfg, [RemoveServer("alpha")])
        doc = json.loads(path.read_text(encoding="utf8"))
        self.assertNotIn("alpha", doc["mcpServers"])
        self.assertNotIn("alpha", doc["mcp"]["excluded"])

    def test_gemini_cli_legacy_exclude_and_allow_lists(self):
        path = self.root / "gemini-legacy.json"
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {"a": {"command": "node"}, "b": {"command": "node"}},
                    "excludeMCPServers": ["a"],
                    "mcp": {"allowed": ["b"]},
                }
            ),
            encoding="utf8",
        )
        cfg = load_client_config(
            ClientConfig("gemini-cli", "Gemini CLI", path, "json_mcp_servers", exists=True)
        )
        self.assertTrue(cfg.servers["a"].disabled)
        self.assertFalse(cfg.servers["b"].disabled)

        mutate_config(cfg, [ToggleServer("a", disabled=False)])
        doc = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual(doc["excludeMCPServers"], [])
        self.assertIn("a", doc["mcp"]["allowed"])
        self.assertFalse(cfg.servers["a"].disabled)

    def test_claude_desktop_refuses_secret_extraction(self):
        path = self.root / "claude_desktop_config.json"
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "gh": {
                            "command": sys.executable,
                            "env": {"GITHUB_TOKEN": "ghp_1234567890abcdef1234567890"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        cfg = load_client_config(
            ClientConfig(
                "claude-desktop", "Claude Desktop", path, "json_mcp_servers", exists=True
            )
        )
        sec001 = [i for i in diagnose_config(cfg) if i.code == "SEC001"]
        self.assertEqual(len(sec001), 1)
        self.assertFalse(sec001[0].fixable)
        with self.assertRaises(UnsupportedOperation):
            apply_fixes(cfg, extract_secrets=True)

    # ------------------------------------------------------------------
    # 2. Policy Profile Overrides & ignore_env
    # ------------------------------------------------------------------

    def test_policy_profile_overrides_and_ignore_env(self):
        home = self.root / "home"
        cursor_dir = home / ".cursor"
        cursor_dir.mkdir(parents=True)
        cursor_cfg = cursor_dir / "mcp.json"
        cursor_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo": {
                            "command": sys.executable,
                            "args": ["${corpRoot}", "${CORP_INJECTED_1}", "${GLOBAL_IGN_1}"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        policy_file = self.root / "policy.toml"
        policy_file.write_text(
            """version = 1
ignore_env = ["GLOBAL_IGN_*"]
[profiles.cursor]
toggle = "disabled"
injected_env = ["CORP_INJECTED_*"]
placeholders = ["corpRoot"]
""",
            encoding="utf8",
        )
        policy = load_policy(policy_file)
        with patch.dict(os.environ, {}, clear=True):
            configs = discover_configs(
                clients=["cursor"],
                home=home,
                overrides=policy.profile_overrides,
            )
            self.assertEqual(len(configs), 1)
            cfg = configs[0]
            self.assertEqual(profile_for(cfg).toggle.mode, "entry_flag")
            issues = [
                i
                for i in diagnose_config(cfg, ignored_env=policy.ignored_env)
                if i.code == "SEC007"
            ]
            self.assertEqual(issues, [])
            # Overridden toggle now works on cursor for this policy
            res = mutate_config(cfg, [ToggleServer("demo", disabled=True)])
            self.assertTrue(res.changed)
            self.assertTrue(json.loads(cursor_cfg.read_text())["mcpServers"]["demo"]["disabled"])

        # CLI clients command reflects the policy override
        info = self.cli("--config", policy_file, "clients", "cursor")["client"]
        self.assertEqual(info["toggle"]["mode"], "entry_flag")
        self.assertIn("CORP_INJECTED_*", info["injected_env"])
        self.assertIn("corpRoot", info["placeholders"])

    def test_policy_custom_client_toggle_none(self):
        target = self.root / "strict.json"
        target.write_text('{"mcpServers": {"s": {"command": "node"}}}', encoding="utf8")
        policy_file = self.root / "policy.toml"
        policy_file.write_text(
            """version = 1
[clients.strict]
name = "Strict Host"
path = "strict.json"
toggle = "none"
""",
            encoding="utf8",
        )
        err = self.cli("--config", policy_file, "disable", "s", "--to", "strict", status=2)
        self.assertIn("does not read a per-server switch", err["error"])

    # ------------------------------------------------------------------
    # 3. CLI edit command & Lossless Patch across All Formats
    # ------------------------------------------------------------------

    def test_edit_command_stdio_preserves_native_fields_and_comments(self):
        path = self.root / "mcp.json"
        raw = """{
  // header comment
  "mcpServers": {
    "demo": {
      "command": "npx",
      "args": ["-y", "@old/pkg", "--old"],
      "env": {"KEEP": "yes", "DROP": "bye"},
      "timeout": 45,
      "autoApprove": ["read"]
    }
  }
}"""
        path.write_bytes(raw.replace("\n", "\r\n").encode("utf-8-sig"))
        secret = "super-secret-value-9999"

        preview = self.cli(
            "edit",
            "demo",
            "--to",
            path,
            "--command",
            "uvx",
            "--remove-arg=--old",
            "--add-arg=--verbose",
            "--set-env",
            f"API_KEY={secret}",
            "--unset-env",
            "DROP",
            "--cwd",
            str(self.root),
            "--dry-run",
        )
        self.assertTrue(preview["changed"])
        self.assertIsNone(preview["backup"])
        self.assertNotIn(secret, json.dumps(preview))
        self.assertEqual(path.read_bytes(), raw.replace("\n", "\r\n").encode("utf-8-sig"))

        applied = self.cli(
            "edit",
            "demo",
            "--to",
            path,
            "--command",
            "uvx",
            "--remove-arg=--old",
            "--add-arg=--verbose",
            "--set-env",
            f"API_KEY={secret}",
            "--unset-env",
            "DROP",
            "--cwd",
            str(self.root),
        )
        self.assertTrue(applied["changed"])
        self.assertTrue(Path(applied["backup"]).is_file())
        self.assertNotIn(secret, json.dumps(applied))
        self.assertEqual(applied["after"]["command"], "uvx")
        self.assertEqual(applied["after"]["args"], ["-y", "@old/pkg", "--verbose"])
        self.assertEqual(applied["after"]["env_keys"], ["API_KEY", "KEEP"])
        self.assertEqual(applied["after"]["cwd"], str(self.root))

        # Check native preservation: comment, BOM, CRLF, timeout, autoApprove, secret on disk
        disk = path.read_bytes()
        self.assertTrue(disk.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"// header comment\r\n", disk)
        cfg = load_custom_config(path)
        self.assertEqual(cfg.servers["demo"].env["API_KEY"], secret)
        self.assertEqual(cfg.servers["demo"].raw["timeout"], 45)
        self.assertEqual(cfg.servers["demo"].raw["autoApprove"], ["read"])

        # Idempotent edit produces changed=False and no backup
        before_repeat = path.read_bytes()
        repeat = self.cli("edit", "demo", "--to", path, "--command", "uvx")
        self.assertFalse(repeat["changed"])
        self.assertIsNone(repeat["backup"])
        self.assertEqual(path.read_bytes(), before_repeat)

    def test_edit_across_all_native_layouts(self):
        cases = [
            ("codex.toml", "toml_codex"),
            ("opencode.jsonc", "json_opencode"),
            ("vscode.jsonc", "json_vscode_servers"),
            ("zed.json", "json_zed_context_servers"),
            ("continue.json", "json_continue_mcp"),
            ("mcp-config.json", "json_copilot"),
        ]
        for filename, expected_fmt in cases:
            with self.subTest(file=filename):
                path = self.root / filename
                src = FIXTURES / ("copilot.json" if filename == "mcp-config.json" else filename)
                path.write_bytes(src.read_bytes())
                cfg = load_custom_config(path)
                self.assertEqual(cfg.config_format, expected_fmt)

                res = self.cli(
                    "edit",
                    "demo",
                    "--to",
                    path,
                    "--add-arg=--extra",
                    "--set-env",
                    "MODE=staging",
                )
                self.assertTrue(res["changed"])
                reloaded = load_custom_config(path)
                self.assertIsNone(reloaded.parse_error)
                self.assertIn("--extra", reloaded.servers["demo"].args)
                self.assertEqual(reloaded.servers["demo"].env["MODE"], "staging")

    def test_edit_switch_transport_and_codex_http_headers(self):
        path = self.root / "codex-switch.toml"
        path.write_text(
            '[mcp_servers.svc]\ncommand = "npx"\nargs = ["-y", "demo"]\nstartup_timeout_sec = 20\n',
            encoding="utf8",
        )
        # Cannot set URL while command still exists
        self.cli(
            "edit",
            "svc",
            "--to",
            path,
            "--url",
            "https://api.example.test/mcp",
            status=2,
        )
        # Switch stdio -> http cleanly
        switched = self.cli(
            "edit",
            "svc",
            "--to",
            path,
            "--clear-command",
            "--url",
            "https://api.example.test/mcp",
            "--set-header",
            "Authorization=Bearer secret-tok-1234",
        )
        self.assertNotIn("secret-tok-1234", json.dumps(switched))
        self.assertEqual(switched["after"]["transport"], "http")
        self.assertEqual(switched["after"]["url"], "https://api.example.test/mcp")
        self.assertEqual(switched["after"]["header_keys"], ["Authorization"])
        reloaded = load_custom_config(path)
        self.assertIsNone(reloaded.servers["svc"].command)
        self.assertEqual(reloaded.servers["svc"].raw["startup_timeout_sec"], 20)
        self.assertIn("http_headers", reloaded.servers["svc"].raw)

        # Switch back http -> stdio
        back = self.cli(
            "edit",
            "svc",
            "--to",
            path,
            "--clear-url",
            "--unset-header",
            "Authorization",
            "--command",
            "uvx",
            "--arg",
            "mcp-server-fetch",
        )
        self.assertEqual(back["after"]["transport"], "stdio")
        self.assertEqual(back["after"]["command"], "uvx")
        self.assertEqual(back["after"]["args"], ["mcp-server-fetch"])
        self.assertEqual(back["after"]["header_keys"], [])

    def test_edit_validation_errors(self):
        path = self.root / "bad.json"
        path.write_text('{"mcpServers": {"a": {"command": "node"}}}', encoding="utf8")
        # Empty edit
        self.cli("edit", "a", "--to", path, status=2)
        # Conflicting arg flags
        self.cli("edit", "a", "--to", path, "--arg", "x", "--add-arg", "y", status=2)
        # Invalid URL
        self.cli("edit", "a", "--to", path, "--clear-command", "--url", "ftp://x", status=2)
        # Invalid env name
        self.cli("edit", "a", "--to", path, "--set-env", "1BAD=val", status=2)
        # Unknown server
        self.cli("edit", "missing", "--to", path, "--command", "python", status=2)

    def test_dashboard_edit_and_toggle_support(self):
        cursor_path = self.root / "cursor_mcp.json"
        cursor_path.write_text(
            '{"mcpServers": {"demo": {"command": "node", "args": ["a.js"]}}}', encoding="utf8"
        )
        windsurf_path = self.root / "windsurf_mcp.json"
        windsurf_path.write_text(
            '{"mcpServers": {"demo": {"command": "node", "args": ["a.js"]}}}', encoding="utf8"
        )

        def loader():
            return [
                load_client_config(
                    ClientConfig("cursor", "Cursor", cursor_path, "json_mcp_servers", exists=True)
                ),
                load_client_config(
                    ClientConfig(
                        "windsurf", "Windsurf", windsurf_path, "json_mcp_servers", exists=True
                    )
                ),
            ]

        dash = Dashboard(loader, allow_writes=True)
        state = dash.state()
        self.assertEqual(state["toggleSupport"][0]["mode"], "unsupported")
        self.assertEqual(state["toggleSupport"][1]["mode"], "entry_flag")

        # Toggle rejected for Cursor
        with self.assertRaises(UnsupportedOperation):
            dash.edits.preview("/api/toggle", {"target": 0, "row": 0})
        # Toggle succeeds for Windsurf
        t = dash.edits.preview("/api/toggle", {"target": 1, "row": 0})["ticket"]
        self.assertIsNotNone(t)
        dash.edits.apply("/api/toggle", t)
        dash.refresh()
        self.assertTrue(load_custom_config(windsurf_path).servers["demo"].disabled)

        # /api/edit works on Cursor via two-stage preview/apply
        preview = dash.edits.preview(
            "/api/edit",
            {
                "target": 0,
                "row": 0,
                "patch": {
                    "command": "python",
                    "add_args": ["-u"],
                    "set_env": {"SECRET_TOKEN": "dash-secret-987654"},
                },
            },
        )
        self.assertNotIn("dash-secret-987654", json.dumps(preview))
        self.assertIsNotNone(preview["ticket"])
        dash.edits.apply("/api/edit", preview["ticket"])
        reloaded = load_custom_config(cursor_path)
        self.assertEqual(reloaded.servers["demo"].command, "python")
        self.assertEqual(reloaded.servers["demo"].args, ["a.js", "-u"])
        self.assertEqual(reloaded.servers["demo"].env["SECRET_TOKEN"], "dash-secret-987654")

    # ------------------------------------------------------------------
    # 4. Custom Templates (--templates FILE & POLICY.toml [templates.*])
    # ------------------------------------------------------------------

    def test_custom_templates_file_and_policy(self):
        tpl_file = self.root / "templates.toml"
        tpl_file.write_text(
            """version = 1
[templates.corp-docs]
description = "Internal docs over HTTPS."
transport = "http"
url = "https://docs.corp.test/mcp"
headers = { Authorization = "Bearer ${CORP_DOCS_TOKEN}" }
required_env = ["CORP_DOCS_TOKEN"]

[templates.corp-local]
description = "Internal stdio helper."
command = "uvx"
args = ["corp-mcp==1.0.0"]
required_env = ["CORP_ID"]
""",
            encoding="utf8",
        )
        listing = self.cli("templates", "--templates", tpl_file)["templates"]
        by_name = {t["name"]: t for t in listing}
        self.assertEqual(by_name["corp-docs"]["source"], "custom")
        self.assertEqual(by_name["corp-docs"]["transport"], "http")
        self.assertEqual(by_name["github"]["source"], "builtin")

        target = self.root / "target.json"
        target.write_text('{"mcpServers": {}}', encoding="utf8")
        self.cli("add", "corp-docs", "--templates", tpl_file, "--to", target)
        self.cli("add", "corp-local", "--templates", tpl_file, "--to", target, "--env", "CORP_ID=42")
        loaded = load_custom_config(target)
        self.assertEqual(loaded.servers["corp-docs"].transport, "http")
        self.assertEqual(loaded.servers["corp-docs"].url, "https://docs.corp.test/mcp")
        self.assertEqual(loaded.servers["corp-local"].command, "uvx")
        self.assertEqual(loaded.servers["corp-local"].env["CORP_ID"], "42")

        # Also works via --config POLICY.toml and surfaces in Dashboard
        policy_file = self.root / "team.toml"
        policy_file.write_text(tpl_file.read_text(encoding="utf8"), encoding="utf8")
        pol = load_policy(policy_file)
        dash = Dashboard(lambda: [load_custom_config(target)], allow_writes=True, policy=pol)
        tpl_names = {t["name"] for t in dash.state()["templates"]}
        self.assertIn("corp-docs", tpl_names)
        self.assertIn("corp-local", tpl_names)

        # Invalid templates file rejected cleanly
        bad_tpl = self.root / "bad-tpl.toml"
        bad_tpl.write_text(
            'version = 1\n[templates.broken]\ndescription = "x"\ncommand = "a"\nurl = "https://b"\n',
            encoding="utf8",
        )
        self.cli("templates", "--templates", bad_tpl, status=2)

    # ------------------------------------------------------------------
    # 5. Redacted Structural Schema Snapshots
    # ------------------------------------------------------------------

    def test_snapshot_schema_strips_all_private_values_and_detects_unknown_fields(self):
        folder = self.root / "测试用户" / "private-workspace"
        folder.mkdir(parents=True)
        cfg_path = folder / "settings.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "userEmail": "alice@corp.internal",
                    "theme": "dark",
                    "mcpServers": {
                        "internal-payroll-db": {
                            "command": "npx",
                            "args": ["-y", "@corp/payroll-mcp", r"C:\Users\测试用户\payroll"],
                            "env": {
                                "PAYROLL_MASTER_SECRET": "sk-proj-supersecret1234567890",
                                "WORKSPACE": "${env:CORP_ENV}",
                            },
                            "experimental_sandbox_mode": True,
                            "timeout": 30,
                        },
                        "corp-api": {
                            "url": "https://secret-internal.corp.example/mcp",
                            "headers": {
                                "X-Corp-Internal-Auth": "Bearer ghp_0123456789abcdef0123456789"
                            },
                        },
                    },
                    "mcp": {"excluded": ["internal-payroll-db"]},
                }
            ),
            encoding="utf8",
        )
        cfg = load_client_config(
            ClientConfig("gemini-cli", "Gemini CLI", cfg_path, "json_mcp_servers", exists=True)
        )
        snap = snapshot_config(cfg)
        raw_out = json.dumps(snap, ensure_ascii=False)

        # Zero private leakage
        for private in (
            "测试用户",
            "private-workspace",
            "alice@corp.internal",
            "internal-payroll-db",
            "corp-api",
            "PAYROLL_MASTER_SECRET",
            "sk-proj-supersecret",
            "CORP_ENV",
            "secret-internal.corp.example",
            "X-Corp-Internal-Auth",
            "ghp_0123456789",
            "payroll",
        ):
            self.assertNotIn(private, raw_out)

        # Structural fidelity & unknown field detection
        self.assertEqual(snap["filename"], "settings.json")
        self.assertEqual(snap["server_count"], 2)
        self.assertEqual(snap["unknown_server_fields"], ["experimental_sandbox_mode"])
        self.assertEqual(snap["structure"]["userEmail"], "<string>")
        self.assertEqual(snap["structure"]["mcp"]["excluded"], ["server_2"])
        servers_struct = snap["structure"]["mcpServers"]
        self.assertEqual(servers_struct["server_2"]["command"], "<runner:npx>")
        self.assertEqual(servers_struct["server_2"]["experimental_sandbox_mode"], True)
        self.assertEqual(servers_struct["server_2"]["timeout"], "<int>")
        self.assertEqual(
            servers_struct["server_2"]["env"],
            {"ENV_1": "<string>", "ENV_2": "<env_ref:${env:...}>"},
        )
        self.assertEqual(servers_struct["server_1"]["url"], "<url:https>")
        self.assertEqual(servers_struct["server_1"]["headers"], {"HEADER_1": "<string>"})

        # CLI write to -o output file and refuse overwrite
        out_file = self.root / "snap.json"
        written = self.cli("snapshot-schema", "--file", cfg_path, "-o", out_file)
        self.assertEqual(written["schema_version"], 1)
        self.assertTrue(out_file.is_file())
        self.cli("snapshot-schema", "--file", cfg_path, "-o", out_file, status=2)

    def test_dashboard_http_toggle_422_and_edit_roundtrip(self):
        cursor_path = self.root / "http_cursor.json"
        cursor_path.write_text(
            '{"mcpServers": {"demo": {"command": "node", "args": ["old.js"]}}}',
            encoding="utf8",
        )
        model = Dashboard(
            lambda: [
                load_client_config(
                    ClientConfig("cursor", "Cursor", cursor_path, "json_mcp_servers", exists=True)
                )
            ],
            allow_writes=True,
        )
        server = LocalServer(model, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(path: str, payload: dict):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(
                    "POST",
                    path,
                    body=json.dumps(payload).encode("utf8"),
                    headers={
                        "Host": server.host,
                        "Origin": server.origin,
                        "Authorization": "Bearer " + server.token,
                        "Content-Type": "application/json",
                    },
                )
                resp = conn.getresponse()
                return resp.status, resp.read().decode("utf8")
            finally:
                conn.close()

        # Unsupported toggle returns HTTP 422
        status, _ = post(
            "/api/toggle",
            {"revision": model.revision, "dry_run": True, "target": 0, "row": 0},
        )
        self.assertEqual(status, 422)

        # /api/edit preview + confirm roundtrip returns HTTP 200 and updates file
        status, body = post(
            "/api/edit",
            {
                "revision": model.revision,
                "dry_run": True,
                "target": 0,
                "row": 0,
                "patch": {"command": "python", "args": ["new.py"]},
            },
        )
        self.assertEqual(status, 200, body)
        ticket = json.loads(body)["ticket"]
        self.assertIsNotNone(ticket)
        status, body = post(
            "/api/edit",
            {"revision": model.revision, "confirm": True, "ticket": ticket},
        )
        self.assertEqual(status, 200, body)
        reloaded = load_custom_config(cursor_path)
        self.assertEqual(reloaded.servers["demo"].command, "python")
        self.assertEqual(reloaded.servers["demo"].args, ["new.py"])
