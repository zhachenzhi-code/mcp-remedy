"""Regression tests for real-client verification findings (v1.1.1):
1. Gemini CLI project-level .gemini/settings.json discovery + host trust gating (MCP014).
2. Claude Code project-local ~/.claude.json projects[<workspace>].mcpServers discovery (read-only, executable).
3. Project-scoped host approval hints for Claude Code (.mcp.json) and Cursor (.cursor/mcp.json).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.diagnostics import diagnose_configs
from mcp_remedy.discovery import discover_configs
from mcp_remedy.explain import build_diagnoses, target_capability
from mcp_remedy.resolver import resolve_configs

_SIMPLE_MCP = r"""
import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if "id" not in q:
        continue
    if q["method"] == "initialize":
        res = {
            "protocolVersion": "2025-11-25",
            "serverInfo": {"name": "fixture", "version": "1.0"},
            "capabilities": {"tools": {}},
        }
    elif q["method"] == "tools/list":
        res = {
            "tools": [
                {"name": "list_rules", "description": "List rules", "inputSchema": {"type": "object"}}
            ]
        }
    else:
        res = {}
    print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": res}), flush=True)
"""


def _run_cli(home: Path, cwd: Path, *args: str) -> tuple[int, str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP")
    }
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["APPDATA"] = str(home / "AppData" / "Roaming")
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["CODEX_HOME"] = str(home / ".codex")
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "mcp_remedy", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


class RealClientDiscoveryAndApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.proj = self.root / "project"
        self.home.mkdir()
        self.proj.mkdir()
        self.srv_script = self.root / "fake_srv.py"
        self.srv_script.write_text(_SIMPLE_MCP, encoding="utf-8")

    def _entry(self) -> dict:
        return {"command": sys.executable, "args": ["-I", str(self.srv_script)]}

    def test_gemini_project_settings_discovered_and_trust_gated(self) -> None:
        gem_proj = self.proj / ".gemini" / "settings.json"
        gem_proj.parent.mkdir(parents=True)
        gem_proj.write_text(
            json.dumps({"mcpServers": {"gsample": self._entry()}}),
            encoding="utf-8",
        )

        # Both --workspace and --workspace-only discover .gemini/settings.json
        for flag in ("--workspace", "--workspace-only"):
            with self.subTest(flag=flag):
                rc, out, err = _run_cli(
                    self.home, self.proj, "scan", "--client", "gemini-cli", flag, ".", "--json"
                )
                self.assertEqual(rc, 0, out + err)
                data = json.loads(out)
                self.assertEqual(len(data["configs"]), 1)
                cfg = data["configs"][0]
                self.assertEqual(cfg["scope"], "workspace")
                self.assertTrue(cfg["host_trust_required"])
                self.assertEqual([s["name"] for s in cfg["servers"]], ["gsample"])

        # Doctor with --workspace --probe respects host trust gate (skips untrusted project config, emits MCP014)
        rc_d, out_d, err_d = _run_cli(
            self.home,
            self.proj,
            "doctor",
            "--client",
            "gemini-cli",
            "--workspace",
            ".",
            "--server",
            "gsample",
            "--probe",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_d, 0, out_d + err_d)
        doc = json.loads(out_d)
        self.assertEqual(doc["probe_coverage"]["executed"], 0)
        self.assertEqual(doc["probe_coverage"]["skipped"], 1)
        self.assertEqual(doc["probe_coverage"]["skip_reasons"][0]["reason_code"], "host_trust_required")
        self.assertIn("MCP014", {i["code"] for i in doc["issues"]})
        self.assertEqual(doc["diagnoses"][0]["execution_eligibility"], "host_trust_required")

        # --require-probes and --require-tool fail cleanly with exit 1 (not exit 2 missing config!)
        rc_rp, out_rp, _ = _run_cli(
            self.home,
            self.proj,
            "doctor",
            "--client",
            "gemini-cli",
            "--workspace",
            ".",
            "--server",
            "gsample",
            "--probe",
            "--require-probes",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_rp, 1)
        self.assertEqual(json.loads(out_rp)["probe_coverage"]["skipped"], 1)

        rc_rt, out_rt, _ = _run_cli(
            self.home,
            self.proj,
            "doctor",
            "--client",
            "gemini-cli",
            "--workspace",
            ".",
            "--server",
            "gsample",
            "--probe",
            "--require-tool",
            "list_rules",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_rt, 1)
        self.assertEqual(json.loads(out_rt)["tool_assertion"]["reason_code"], "probe_skipped")

        # Explicit --file opts into live probing cleanly
        rc_f, out_f, err_f = _run_cli(
            self.home,
            self.proj,
            "doctor",
            "--file",
            str(gem_proj),
            "--server",
            "gsample",
            "--probe",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_f, 0, out_f + err_f)
        self.assertEqual(json.loads(out_f)["probe_coverage"]["passed"], 1)

    def test_claude_code_local_project_scope_in_claude_json_discovered_and_probed(self) -> None:
        other_proj = self.root / "other-project"
        other_proj.mkdir()
        claude_json = self.home / ".claude.json"
        # Match real Claude Code format: forward-slash POSIX path key under projects{}
        claude_json.write_text(
            json.dumps(
                {
                    "mcpServers": {"cglobal": self._entry()},
                    "projects": {
                        self.proj.resolve().as_posix(): {
                            "hasTrustDialogAccepted": True,
                            "mcpServers": {"clocal": self._entry()},
                        },
                        other_proj.resolve().as_posix(): {
                            "hasTrustDialogAccepted": True,
                            "mcpServers": {"other_only": self._entry()},
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        # --workspace sees BOTH global (cglobal) and workspace-local (clocal), NEVER other_only!
        rc_w, out_w, err_w = _run_cli(
            self.home, self.proj, "scan", "--client", "claude-code", "--workspace", ".", "--json"
        )
        self.assertEqual(rc_w, 0, out_w + err_w)
        w_cfgs = json.loads(out_w)["configs"]
        self.assertEqual(len(w_cfgs), 2)
        by_scope = {c["scope"]: c for c in w_cfgs}
        self.assertEqual([s["name"] for s in by_scope["global"]["servers"]], ["cglobal"])
        self.assertEqual([s["name"] for s in by_scope["workspace"]["servers"]], ["clocal"])
        self.assertTrue(by_scope["workspace"]["project_local"])

        # --workspace-only sees ONLY clocal (not cglobal, not other_only)
        rc_wo, out_wo, err_wo = _run_cli(
            self.home,
            self.proj,
            "scan",
            "--client",
            "claude-code",
            "--workspace-only",
            ".",
            "--json",
        )
        self.assertEqual(rc_wo, 0, out_wo + err_wo)
        wo_cfgs = json.loads(out_wo)["configs"]
        self.assertEqual(len(wo_cfgs), 1)
        self.assertEqual([s["name"] for s in wo_cfgs[0]["servers"]], ["clocal"])
        self.assertTrue(wo_cfgs[0]["project_local"])

        # Live probe of clocal succeeds (execution_allowed=True), while write_allowed=False protects ~/.claude.json
        rc_p, out_p, err_p = _run_cli(
            self.home,
            self.proj,
            "doctor",
            "--client",
            "claude-code",
            "--workspace",
            ".",
            "--server",
            "clocal",
            "--probe",
            "--require-probes",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_p, 0, out_p + err_p)
        doc = json.loads(out_p)
        self.assertEqual(doc["probe_coverage"]["passed"], 1)
        self.assertEqual(doc["diagnoses"][0]["scope"], "workspace")
        self.assertEqual(doc["diagnoses"][0]["status"], "ok")

        # Verify read-only protection on nested project-local config in Dashboard capability API
        cfgs = discover_configs(clients=["claude-code"], workspace=self.proj, home=self.home)
        local_cfg = next(c for c in cfgs if c.project_key is not None)
        self.assertFalse(local_cfg.write_allowed)
        self.assertTrue(local_cfg.execution_allowed)
        cap = target_capability(
            local_cfg, local_cfg.servers["clocal"], allow_writes=True, allow_probes=True
        )
        self.assertFalse(cap["can_edit"])
        self.assertTrue(cap["can_probe"])
        self.assertEqual(cap["edit_reason_code"], "nested_project_read_only")

        # Empty projects entry without mcpServers must NOT pollute --workspace-only scan
        claude_json.write_text(
            json.dumps(
                {"projects": {self.proj.resolve().as_posix(): {"hasTrustDialogAccepted": True}}}
            ),
            encoding="utf-8",
        )
        rc_e, out_e, _ = _run_cli(
            self.home, self.proj, "scan", "--client", "claude-code", "--workspace-only", ".", "--json"
        )
        self.assertEqual(rc_e, 0)
        self.assertEqual(json.loads(out_e)["configs"], [])

        # Dashboard state & sessions index cleanly when both global and local share ~/.claude.json
        claude_json.write_text(
            json.dumps(
                {
                    "mcpServers": {"shared_name": self._entry()},
                    "projects": {
                        self.proj.resolve().as_posix(): {
                            "mcpServers": {"shared_name": self._entry()}
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        db = Dashboard(
            lambda: discover_configs(clients=["claude-code"], workspace=self.proj, home=self.home),
            allow_probes=True,
        )
        self.addCleanup(db.close)
        self.assertEqual(len(db.configs), 2)
        db.probe(db.revision)
        self.assertEqual(len(db.probes), 2)
        state = db.state()
        self.assertEqual(len(state["tools"]), 2)
        self.assertEqual({t["config_index"] for t in state["tools"]}, {0, 1})

    def test_claude_project_and_cursor_workspace_emit_host_approval_unverified_hints(self) -> None:
        (self.proj / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"cproject": self._entry()}}), encoding="utf-8"
        )
        (self.proj / ".cursor").mkdir()
        (self.proj / ".cursor" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"curproj": self._entry()}}), encoding="utf-8"
        )
        cfgs = discover_configs(
            clients=["claude-code", "cursor"],
            workspace=self.proj,
            workspace_only=True,
            home=self.home,
        )
        res = resolve_configs(cfgs)
        issues = diagnose_configs(cfgs, resolutions=res)
        diags, _ = build_diagnoses(
            cfgs, issues, [], res, probe_requested=False, why_tool="list_rules"
        )
        by_client = {d["client_id"]: d for d in diags}

        claude_unv = " ".join(by_client["claude-code"]["unverified"])
        self.assertIn("Pending", claude_unv.title())
        self.assertIn("approve", claude_unv.lower())
        claude_tq_unv = " ".join(by_client["claude-code"]["tool_query"]["unverified"])
        self.assertIn("approve", claude_tq_unv.lower())

        cursor_unv = " ".join(by_client["cursor"]["unverified"])
        self.assertIn("approval", cursor_unv.lower())
        self.assertIn("mcp-disabled.json", cursor_unv)
        cursor_tq_unv = " ".join(by_client["cursor"]["tool_query"]["unverified"])
        self.assertIn("approval", cursor_tq_unv.lower())


if __name__ == "__main__":
    unittest.main()
