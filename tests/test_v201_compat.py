"""v2.0.1 compatibility, scope-permission, resolver consistency, leak, and session-isolation tests."""

from __future__ import annotations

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
from mcp_remedy.clients import PROFILES
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.diagnostics import diagnose_config, diagnose_server
from mcp_remedy.discovery import discover_configs, load_custom_config
from mcp_remedy.handshake import probe_configs
from mcp_remedy.models import ClientConfig, HandshakeResult, ServerSpec
from mcp_remedy.parsers import load_client_config
from mcp_remedy.resolver import resolve_server_launch
from mcp_remedy.service import RemedyService
from mcp_remedy.sessions import OAuthSessionToken, OAuthTokenStore, SessionPool

try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None

ROOT = Path(__file__).resolve().parents[1]
FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())

NOISY_HELPER = r'''
import json, sys
if "stderr_only" in sys.argv:
    print("normal startup banner on stderr", file=sys.stderr, flush=True)
if "noise" in sys.argv:
    print("SYNTHETIC_BUILD_BANNER_LINE_1", flush=True)
    if "two" in sys.argv:
        print("SYNTHETIC_BUILD_BANNER_LINE_2", flush=True)
if "echo_secret" in sys.argv:
    print("stderr leaked: " + os.environ.get("SHORT_KEY", ""), file=sys.stderr, flush=True) if "os" in globals() else None
for line in sys.stdin:
    q = json.loads(line)
    if "id" not in q:
        continue
    m = q["method"]
    if m == "initialize":
        res = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "compat-fixture", "version": "1.0"},
        }
    elif m == "tools/list":
        if "paged" in sys.argv and not (q.get("params") or {}).get("cursor"):
            if "noise" in sys.argv:
                print("PAGE2_INTERLEAVED_LOG", flush=True)
            res = {
                "tools": [{"name": "t1", "description": "First tool", "inputSchema": {"type": "object"}}],
                "nextCursor": "p2",
            }
        else:
            res = {
                "tools": [{"name": "echo", "description": "Echo args", "inputSchema": {"type": "object"}}]
            }
    elif m == "tools/call":
        res = {
            "content": [{"type": "text", "text": json.dumps(q["params"].get("arguments", {}))}],
            "structuredContent": {"argv": sys.argv[1:]},
            "isError": False,
        }
    else:
        res = {}
    print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": res}), flush=True)
'''


class V201BaselineAndResolverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.home.mkdir()
        self.project.mkdir()
        self.helper = self.root / "compat_helper.py"
        self.helper.write_text("import os\n" + NOISY_HELPER, encoding="utf8")

    def _run_cli(self, *args: str, env_extra: dict[str, str] | None = None) -> tuple[int, dict]:
        env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "APPDATA": str(self.home / "appdata"),
            "LOCALAPPDATA": str(self.home / "local"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "COMSPEC": os.environ.get("COMSPEC", ""),
        }
        if env_extra:
            env.update(env_extra)
        buf = io.StringIO()
        with patch.dict(os.environ, env, clear=True), redirect_stdout(buf):
            rc = main([*args, "--json"])
        raw = buf.getvalue()
        return rc, json.loads(raw)

    def test_c1_c2_codex_project_discovery_and_no_upward_traversal(self):
        codex_file = self.project / ".codex" / "config.toml"
        codex_file.parent.mkdir(parents=True)
        codex_file.write_text('[mcp_servers.demo]\ncommand = "demo"\n', encoding="utf8")

        rc1, c1 = self._run_cli("scan", "--workspace-only", str(self.project), "--client", "codex")
        rc2, c2 = self._run_cli("scan", "--file", str(codex_file))
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertEqual(len(c1["configs"]), 1)
        self.assertEqual(len(c2["configs"]), 1)
        self.assertEqual(c1["configs"][0]["servers"][0]["name"], "demo")
        self.assertEqual(c2["configs"][0]["servers"][0]["name"], "demo")
        self.assertTrue(c1["configs"][0].get("host_trust_required"))

        # workspace-only on a child directory must NOT walk upward to parent .codex/config.toml
        child = self.project / "nested"
        child.mkdir()
        rc3, c3 = self._run_cli("scan", "--workspace-only", str(child), "--client", "codex")
        self.assertEqual(rc3, 0)
        self.assertEqual(c3["configs"], [])

    def test_s_group_shared_mcp_json_candidates_and_divergence_guard(self):
        shared = self.project / ".mcp.json"
        shared.write_text(
            json.dumps({"mcpServers": {"docs": {"command": sys.executable}}}),
            encoding="utf8",
        )

        _, s_claude = self._run_cli(
            "scan", "--workspace-only", str(self.project), "--client", "claude-code"
        )
        _, s_copilot = self._run_cli(
            "scan", "--workspace-only", str(self.project), "--client", "copilot"
        )
        _, s_all = self._run_cli("scan", "--workspace-only", str(self.project))

        self.assertEqual([c["client_id"] for c in s_claude["configs"]], ["claude-code"])
        self.assertEqual([c["client_id"] for c in s_copilot["configs"]], ["copilot"])
        # Single physical file entry retained (no double launch/write), with BOTH candidates!
        self.assertEqual(len(s_all["configs"]), 1)
        self.assertEqual(s_all["configs"][0]["client_id"], "claude-code")
        self.assertEqual(s_all["configs"][0]["candidate_clients"], ["claude-code", "copilot"])

        # Diverging interpretation: ${TAG:-fallback} resolves on claude-code, NOT on copilot
        shared.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "docs": {
                            "command": sys.executable,
                            "args": ["-I", str(self.helper), "${TAG:-fallback}"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        rc_div, div_data = self._run_cli(
            "check", "--workspace-only", str(self.project), "--probe"
        )
        codes = [i["code"] for i in div_data["issues"]]
        self.assertIn("MCP015", codes)
        # Probe refuses to silently pick candidate #0 when interpretations diverge
        self.assertEqual(rc_div, 1)
        self.assertEqual(len(div_data["probes"]), 1)
        self.assertFalse(div_data["probes"][0]["ok"])
        self.assertIn("--client", div_data["probes"][0]["error"])

        # Explicit --client claude-code removes ambiguity and succeeds!
        rc_ok, ok_data = self._run_cli(
            "check", "--workspace-only", str(self.project), "--client", "claude-code", "--probe"
        )
        self.assertEqual(rc_ok, 0)
        self.assertTrue(ok_data["probes"][0]["ok"])

    def test_g1_g2_g3_gemini_syntaxes_strict_and_counter_examples(self):
        gemini = self.home / ".gemini" / "settings.json"
        gemini.parent.mkdir(parents=True)
        static_cmd = sys.executable

        # 1) Missing vars trigger SEC007 (exit 0 normal, exit 1 --strict)
        cases = ["${REMEDY_MISSING}", "$REMEDY_MISSING"]
        if os.name == "nt":
            cases.append("%REMEDY_MISSING%")
        for expr in cases:
            with self.subTest(missing_expr=expr):
                gemini.write_text(
                    json.dumps({"mcpServers": {"demo": {"command": static_cmd, "args": [expr]}}}),
                    encoding="utf8",
                )
                rc_norm, d_norm = self._run_cli("check", "--client", "gemini-cli")
                rc_strict, _ = self._run_cli("check", "--client", "gemini-cli", "--strict")
                self.assertEqual(rc_norm, 0)
                self.assertEqual(rc_strict, 1)
                self.assertIn("SEC007", [i["code"] for i in d_norm["issues"]])

        # 2) Present variable -> ZERO SEC007
        for expr in cases:
            with self.subTest(present_expr=expr):
                gemini.write_text(
                    json.dumps({"mcpServers": {"demo": {"command": static_cmd, "args": [expr]}}}),
                    encoding="utf8",
                )
                _, d_ok = self._run_cli(
                    "check",
                    "--client",
                    "gemini-cli",
                    env_extra={"REMEDY_MISSING": "present-value"},
                )
                self.assertNotIn("SEC007", [i["code"] for i in d_ok["issues"]])

        # 3) Escaped syntax, plain literals, non-Windows platform, and other clients -> NO false positives
        cfg_gemini = ClientConfig(
            "gemini-cli", "Gemini CLI", gemini, "json_mcp_servers", profile=PROFILES["gemini-cli"]
        )
        spec_literals = ServerSpec(
            "lit",
            "stdio",
            static_cmd,
            ["$$ESCAPED", r"\${ESCAPED}", r"\$ESCAPED", "%%ESCAPED%%", "price$5", "100%", "%20", "%s", "foo$BAR"],
        )
        self.assertNotIn(
            "SEC007",
            [i.code for i in diagnose_server(cfg_gemini, spec_literals, env={}, platform="win32")],
        )
        # %VAR% ignored on POSIX even for Gemini CLI
        spec_pct = ServerSpec("pct", "stdio", static_cmd, ["%WIN_ONLY_VAR%"])
        self.assertNotIn(
            "SEC007",
            [i.code for i in diagnose_server(cfg_gemini, spec_pct, env={}, platform="linux")],
        )
        # $VAR and %VAR% ignored on non-Gemini clients even on Windows
        for other_cid in ("claude-code", "cursor", "vscode", "opencode", "claude-desktop"):
            prof = PROFILES[other_cid]
            cfg_other = ClientConfig(other_cid, prof.client_name, Path("x.json"), prof.config_format, profile=prof)
            spec_other = ServerSpec("s", "stdio", static_cmd, ["$OTHER_VAR", "%OTHER_PCT%"])
            self.assertNotIn(
                "SEC007",
                [i.code for i in diagnose_server(cfg_other, spec_other, env={}, platform="win32")],
                f"False positive on {other_cid}",
            )

    def test_v1_v2_vscode_inputs_and_claude_defaults_and_opencode(self):
        vs = self.project / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True)
        # V1: declared input -> clean (not SEC007, not MCP013)
        vs.write_text(
            json.dumps(
                {
                    "servers": {
                        "demo": {
                            "command": sys.executable,
                            "env": {"REGION": "${input:region}"},
                        }
                    },
                    "inputs": [{"id": "region", "type": "promptString", "description": "Region"}],
                }
            ),
            encoding="utf8",
        )
        rc1, d1 = self._run_cli(
            "check", "--workspace-only", str(self.project), "--client", "vscode", "--strict"
        )
        self.assertEqual(rc1, 0)
        self.assertEqual([i["code"] for i in d1["issues"] if i["code"] != "WIN003"], [])

        # V2: undeclared input -> MCP013 citing field and id (strict returns 1)
        vs.write_text(
            json.dumps(
                {
                    "servers": {
                        "demo": {
                            "command": sys.executable,
                            "env": {"REGION": "${input:region_typo}"},
                        }
                    },
                    "inputs": [{"id": "region", "type": "promptString", "description": "Region"}],
                }
            ),
            encoding="utf8",
        )
        rc2_norm, d2 = self._run_cli(
            "check", "--workspace-only", str(self.project), "--client", "vscode"
        )
        rc2_strict, _ = self._run_cli(
            "check", "--workspace-only", str(self.project), "--client", "vscode", "--strict"
        )
        self.assertEqual(rc2_norm, 0)
        self.assertEqual(rc2_strict, 1)
        mcp013 = [i for i in d2["issues"] if i["code"] == "MCP013"]
        self.assertEqual(len(mcp013), 1)
        self.assertIn("env.REGION", mcp013[0]["message"])
        self.assertIn("region_typo", mcp013[0]["message"])

        # Interactive input in command stops live probe before launching any subprocess
        vs.write_text(
            json.dumps(
                {
                    "servers": {"demo": {"command": "${input:runner}"}},
                    "inputs": [{"id": "runner", "type": "promptString"}],
                }
            ),
            encoding="utf8",
        )
        with patch("subprocess.Popen") as popen:
            rc_blk, blk = self._run_cli(
                "check", "--workspace-only", str(self.project), "--client", "vscode", "--probe"
            )
            popen.assert_not_called()
        self.assertEqual(rc_blk, 1)
        self.assertIn("host_input", blk["probes"][0]["error"])

        # Claude Code ${VAR:-default} resolves default cleanly without SEC007
        cfg_cc = ClientConfig(
            "claude-code", "Claude Code", Path(".mcp.json"), "json_mcp_servers", profile=PROFILES["claude-code"]
        )
        res_cc = resolve_server_launch(
            cfg_cc,
            ServerSpec("s", "stdio", sys.executable, ["--mode=${MODE:-safe}"]),
            env={},
        )
        self.assertEqual(res_cc.args, ("--mode=safe",))
        self.assertEqual(res_cc.missing_env_names(), [])

        # OpenCode {env:VAR} triggers SEC007 without leaking header content
        oc = self.project / "opencode.json"
        oc.write_text(
            json.dumps(
                {
                    "mcp": {
                        "demo": {
                            "type": "remote",
                            "url": "https://example.invalid/mcp",
                            "headers": {"Authorization": "Bearer {env:OPENCODE_SECRET_MISSING}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        _, d_oc = self._run_cli(
            "check", "--workspace-only", str(self.project), "--client", "opencode"
        )
        self.assertIn("SEC007", [i["code"] for i in d_oc["issues"]])
        self.assertNotIn("Bearer", json.dumps(d_oc["issues"]))

    def test_p1_p2_stdout_noise_count_without_content_leak_or_stderr_false_positive(self):
        gemini = self.home / ".gemini" / "settings.json"
        gemini.parent.mkdir(parents=True)

        # P1 clean + stderr only -> ok=True, NO PROTO005, no non_json_stdout_count key
        gemini.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo": {
                            "command": sys.executable,
                            "args": ["-I", str(self.helper), "stderr_only"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        rc_clean, d_clean = self._run_cli("check", "--client", "gemini-cli", "--probe", "--strict")
        self.assertEqual(rc_clean, 0)
        self.assertTrue(d_clean["probes"][0]["ok"])
        self.assertNotIn("PROTO005", [i["code"] for i in d_clean["issues"]])
        self.assertNotIn("non_json_stdout_count", d_clean["probes"][0])

        # P2 noisy stdout across paginated tools/list -> ok=True, ONE PROTO005, count=3, ZERO raw text!
        gemini.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo": {
                            "command": sys.executable,
                            "args": ["-I", str(self.helper), "noise", "two", "paged"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        rc_norm, d_noise = self._run_cli("check", "--client", "gemini-cli", "--probe")
        rc_strict, _ = self._run_cli("check", "--client", "gemini-cli", "--probe", "--strict")
        self.assertEqual(rc_norm, 0)
        self.assertEqual(rc_strict, 1)
        self.assertTrue(d_noise["probes"][0]["ok"])
        self.assertEqual(d_noise["probes"][0]["non_json_stdout_count"], 3)
        p5 = [i for i in d_noise["issues"] if i["code"] == "PROTO005"]
        self.assertEqual(len(p5), 1)
        self.assertIn("3 lines", p5[0]["message"])
        serialized = json.dumps(d_noise)
        self.assertNotIn("SYNTHETIC_BUILD_BANNER_LINE_1", serialized)
        self.assertNotIn("PAGE2_INTERLEAVED_LOG", serialized)

    def test_p3_unified_static_probe_call_session_and_single_round_snapshot(self):
        gemini = self.home / ".gemini" / "settings.json"
        gemini.parent.mkdir(parents=True)
        variants = ["${REMEDY_TEST_PY}", "$REMEDY_TEST_PY"]
        if os.name == "nt":
            variants.append("%REMEDY_TEST_PY%")

        for cmd_expr in variants:
            with self.subTest(cmd_expr=cmd_expr):
                gemini.write_text(
                    json.dumps(
                        {
                            "mcpServers": {
                                "demo": {
                                    "command": cmd_expr,
                                    "args": ["-I", str(self.helper)],
                                }
                            }
                        }
                    ),
                    encoding="utf8",
                )
                rc_s, d_s = self._run_cli(
                    "check",
                    "--client",
                    "gemini-cli",
                    env_extra={"REMEDY_TEST_PY": sys.executable},
                )
                rc_p, d_p = self._run_cli(
                    "check",
                    "--client",
                    "gemini-cli",
                    "--probe",
                    env_extra={"REMEDY_TEST_PY": sys.executable},
                )
                rc_c, d_c = self._run_cli(
                    "call",
                    "--client",
                    "gemini-cli",
                    "--server",
                    "demo",
                    "--tool",
                    "echo",
                    "--args",
                    '{"hi":"ok"}',
                    env_extra={"REMEDY_TEST_PY": sys.executable},
                )
                self.assertEqual(rc_s, 0, d_s)
                self.assertNotIn("SEC007", [i["code"] for i in d_s["issues"]])
                self.assertNotIn("MCP005", [i["code"] for i in d_s["issues"]])
                self.assertEqual(rc_p, 0, d_p)
                self.assertTrue(d_p["probes"][0]["ok"])
                self.assertEqual(rc_c, 0, d_c)
                self.assertFalse(d_c["isError"])

        # Missing variable stops BEFORE Popen (never misleading WinError 2)
        gemini.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo": {"command": "${REMEDY_TEST_PY}", "args": ["-I", str(self.helper)]}
                    }
                }
            ),
            encoding="utf8",
        )
        with patch("subprocess.Popen") as popen:
            rc_miss, d_miss = self._run_cli("check", "--client", "gemini-cli", "--probe")
            popen.assert_not_called()
        self.assertEqual(rc_miss, 1)
        self.assertIn("SEC007", [i["code"] for i in d_miss["issues"]])
        self.assertIn("REMEDY_TEST_PY", d_miss["probes"][0]["error"])

        # Single-round snapshot consistency: mutating os.environ after diagnose does NOT affect probe!
        cfg = load_client_config(
            ClientConfig(
                "gemini-cli",
                "Gemini CLI",
                gemini,
                "json_mcp_servers",
                exists=True,
                profile=PROFILES["gemini-cli"],
            )
        )
        orig_diag = diagnose_config

        def mutating_diag(*args, **kwargs):
            os.environ.pop("REMEDY_TEST_PY", None)
            return orig_diag(*args, **kwargs)

        svc = RemedyService()
        self.addCleanup(svc.close)
        with (
            patch.dict(os.environ, {"REMEDY_TEST_PY": sys.executable}),
            patch("mcp_remedy.diagnostics.diagnose_config", side_effect=mutating_diag),
        ):
            out = svc.check([cfg], probe=True, timeout=10.0)
        self.assertTrue(out["probes"][0]["ok"], out)


class V201ScopePermissionDecouplingTests(unittest.TestCase):
    """P0-1: Auto-discovered untrusted .codex/config.toml causes ZERO batch launches or writes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()

        # Existing trusted workspace config (.cursor/mcp.json)
        self.cursor_file = self.project / ".cursor" / "mcp.json"
        self.cursor_file.parent.mkdir(parents=True)
        self.cursor_file.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "trusted": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        # Newly auto-discovered project Codex config with a fixable issue & enabled server
        self.codex_file = self.project / ".codex" / "config.toml"
        self.codex_file.parent.mkdir(parents=True)
        py_fwd = sys.executable.replace("\\", "/")
        srv_fwd = FAKE_SERVER.replace("\\", "/")
        self.codex_file.write_text(
            f'[mcp_servers.untrusted_codex]\ncommand = " {py_fwd} "\nargs = ["{srv_fwd}"]\n',
            encoding="utf8",
        )
        self.codex_before = self.codex_file.read_bytes()

    def test_zero_implicit_probes_audits_fixes_restores_web_or_mcp_side_effects(self):
        configs = discover_configs(workspace=self.project, workspace_only=True)
        by_cid = {c.client_id: c for c in configs}
        self.assertIn("codex", by_cid)
        self.assertFalse(by_cid["codex"].execution_allowed)
        self.assertFalse(by_cid["codex"].write_allowed)

        # 1) Static diagnosis emits MCP014 explaining host trust boundary
        issues = diagnose_config(by_cid["codex"])
        self.assertIn("MCP014", [i.code for i in issues])

        # 2) probe_configs skips untrusted Codex (probes ONLY trusted Cursor)
        probes = probe_configs(configs, server=None, timeout=10.0, jobs=1, deep=True)
        self.assertEqual([p.client_id for p in probes], ["cursor"])

        # 3) CLI batch fix & restore leave .codex/config.toml untouched with zero backups
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_fix = main(["fix", "--workspace-only", str(self.project), "--json"])
        self.assertEqual(rc_fix, 0)
        self.assertEqual(self.codex_file.read_bytes(), self.codex_before)
        self.assertEqual(list(self.codex_file.parent.glob("*.bak.*")), [])

        buf_r = io.StringIO()
        with redirect_stdout(buf_r):
            rc_r = main(["restore", "--workspace-only", str(self.project), "--list", "--json"])
        self.assertEqual(rc_r, 0)
        self.assertEqual(json.loads(buf_r.getvalue())["backups"], [])

        # 4) CLI online audit skips Codex and marks complete=False (never falsely passed!)
        buf_a = io.StringIO()
        with redirect_stdout(buf_a):
            rc_a = main(["audit", "--workspace-only", str(self.project), "--json"])
        self.assertEqual(rc_a, 1)
        audit_payload = json.loads(buf_a.getvalue())
        self.assertFalse(audit_payload["complete"])
        self.assertEqual([s["server_name"] for s in audit_payload["audit"]["servers"]], ["trusted"])

        # 5) Web Dashboard excludes untrusted Codex from write targets, bulk probes, and live connect
        dash = Dashboard(
            lambda: discover_configs(workspace=self.project, workspace_only=True),
            allow_writes=True,
            allow_probes=True,
        )
        self.addCleanup(dash.close)
        state = dash.state()
        codex_idx = state["ids"].index("codex")
        self.assertNotIn(codex_idx, state["targets"])
        dash.probe(state["revision"])
        self.assertEqual([p.client_id for p in dash.probes], ["cursor"])
        with self.assertRaises(ValueError):
            dash.session_connect(
                {
                    "revision": dash.revision,
                    "confirm": True,
                    "config_index": codex_idx,
                    "server_name": "untrusted_codex",
                }
            )

        # 6) Service / MCP check & audit skip Codex with zero subprocesses for Codex
        svc = RemedyService()
        self.addCleanup(svc.close)
        svc_check = svc.check(configs, probe=True, timeout=10.0)
        self.assertEqual([p["client_id"] for p in svc_check["probes"]], ["cursor"])
        svc_audit = svc.audit(configs, timeout=10.0)
        self.assertFalse(svc_audit["complete"])
        self.assertEqual(self.codex_file.read_bytes(), self.codex_before)

        # 7) Explicit --file selection DOES allow controlled probing!
        buf_exp = io.StringIO()
        with redirect_stdout(buf_exp):
            rc_exp = main(["check", "--file", str(self.codex_file), "--probe", "--json"])
        self.assertEqual(rc_exp, 0, buf_exp.getvalue())
        exp_data = json.loads(buf_exp.getvalue())
        self.assertTrue(exp_data["probes"][0]["ok"])


class V201PrivacyWhitelistAndSessionIsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_short_sentinel_redaction_and_handshake_whitelist_and_schema(self):
        cfg_file = self.root / "gemini.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "secret_srv": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"API_KEY": "${SHORT_SENTINEL}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        cfg = load_client_config(
            ClientConfig(
                "gemini-cli",
                "Gemini CLI",
                cfg_file,
                "json_mcp_servers",
                exists=True,
                profile=PROFILES["gemini-cli"],
            )
        )
        svc = RemedyService()
        self.addCleanup(svc.close)
        with patch.dict(os.environ, {"SHORT_SENTINEL": "q9x"}):
            # Original spec MUST NOT be mutated with expanded secret!
            check_out = svc.check([cfg], probe=True, timeout=10.0)
            self.assertEqual(cfg.servers["secret_srv"].env["API_KEY"], "${SHORT_SENTINEL}")
            self.assertNotIn("q9x", json.dumps(check_out))

            # Tool call echoing a 3-char secret must redact it cleanly
            res = svc.call_tool(
                cfg, "secret_srv", "echo", {"note": "token is q9x"}, persistent=True, timeout=10.0
            )
            self.assertNotIn("q9x", json.dumps(res))

        # HandshakeResult.to_dict() uses explicit whitelist (never leaks dynamic attrs or 0 noise)
        hr = HandshakeResult("s", "cursor", "stdio", True, 1.5)
        hr._internal_secret = "never-serialize-me"  # type: ignore[attr-defined]
        dumped = hr.to_dict()
        self.assertNotIn("_internal_secret", dumped)
        self.assertNotIn("non_json_stdout_count", dumped)

        # Contract schema conformance on check output
        if Draft202012Validator is not None:
            doc = json.loads((ROOT / "src/mcp_remedy/contracts/outputs.json").read_bytes())
            schema = {"$defs": doc["$defs"], "$ref": "#/$defs/mcpCheck"}
            Draft202012Validator(schema).validate(check_out)

    def test_session_pool_isolates_shared_file_client_interpretations_and_oauth_urls(self):
        shared_file = self.root / ".mcp.json"
        shared_file.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "shared": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"SERVER_TAG": "${TAG:-claude_default}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "TEMP", "TMP"}
        }
        cfg_claude = load_client_config(
            ClientConfig(
                "claude-code",
                "Claude Code",
                shared_file,
                "json_mcp_servers",
                exists=True,
                profile=PROFILES["claude-code"],
            )
        )
        cfg_copilot = load_client_config(
            ClientConfig(
                "copilot",
                "GitHub Copilot CLI",
                shared_file,
                "json_mcp_servers",
                exists=True,
                profile=PROFILES["copilot"],
            )
        )
        self.assertEqual(cfg_claude.revision, cfg_copilot.revision)

        pool = SessionPool()
        self.addCleanup(pool.close_all)

        # 1) Connect under claude-code -> warm reuse keeps same PID & increments calls
        s1 = pool.acquire(cfg_claude, "shared", timeout=10.0, env=base_env)
        r1 = s1.call_tool("session_info", {})
        pid1 = r1["structuredContent"]["pid"]
        self.assertIs(pool.get_active(cfg_claude, "shared", env=base_env), s1)
        s1_again = pool.acquire(cfg_claude, "shared", timeout=10.0, env=base_env)
        self.assertIs(s1_again, s1)
        r2 = s1_again.call_tool("session_info", {})
        self.assertEqual(r2["structuredContent"]["pid"], pid1)
        self.assertEqual(r2["structuredContent"]["calls"], 2)

        # 2) Switching to copilot interpretation MUST NOT reuse claude-code's session!
        self.assertIsNone(pool.get_active(cfg_copilot, "shared", env=base_env))
        s2 = pool.acquire(cfg_copilot, "shared", timeout=10.0, env=base_env)
        self.assertIsNot(s2, s1)
        self.assertFalse(s1.is_alive())
        r3 = s2.call_tool("session_info", {})
        self.assertNotEqual(r3["structuredContent"]["pid"], pid1)
        self.assertEqual(r3["structuredContent"]["calls"], 1)

        # 3) OAuth must NOT bind or look up unresolved placeholder URLs
        dyn_file = self.root / "dyn.json"
        dyn_file.write_text(
            json.dumps({"mcpServers": {"remote": {"url": "https://${UNSET_HOST}/mcp"}}}),
            encoding="utf8",
        )
        dyn_cfg = load_custom_config(dyn_file)
        store = OAuthTokenStore()
        store.put("https://example.test/mcp", OAuthSessionToken("https://example.test/mcp", "tok"))
        dash = Dashboard(lambda: [dyn_cfg], allow_probes=True)
        self.addCleanup(dash.close)
        dash.pool.oauth = store
        st = dash.session_oauth_status(
            {"revision": dash.revision, "config_index": 0, "server_name": "remote"}
        )
        self.assertFalse(st["is_remote"])
        self.assertFalse(st["authenticated"])


if __name__ == "__main__":
    unittest.main()
