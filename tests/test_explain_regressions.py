"""Formal regression assertions for the 4 diagnostic fixes on feat/v2-hardening.

Covers the 5 acceptance scenarios (control, trust_static, peer_static, after_negotiation,
before_launch) plus boundary cases across CLI, Web Dashboard, and MCP serve.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.cli import main
from mcp_remedy.clients import PROFILES
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import discover_configs
from mcp_remedy.mcp_server import _run_tool
from mcp_remedy.models import ClientConfig
from mcp_remedy.parsers import load_client_config
from mcp_remedy.policy import load_policy
from mcp_remedy.service import RemedyService

# Configurable local stdio MCP server for deterministic lifecycle testing.
# Modes via CLI argv:
#   default       -> initialize (2025-11-25), tools/list, ping succeed
#   failping      -> initialize & tools/list succeed, ping returns -32601
#   failinit      -> initialize returns -32000 error
#   failtools     -> initialize succeeds, tools/list returns -32000 error
#   failresources -> initialize (with resources cap), tools/list, ping succeed; resources/list fails
#   failprompts   -> initialize (with prompts cap), tools/list, ping succeed; prompts/list fails
#   fallback2025  -> rejects 2026-07-28 with -32022, succeeds on 2025-11-25 fallback
#   discover2026  -> rejects initialize with -32601, succeeds via server/discover (2026-07-28)
PROBE_FIXTURE_SERVER = """
import json, sys
from pathlib import Path

args = set(sys.argv[1:])
marker = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--marker=")), None)
observed = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--observed=")), None)
slow_method = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--slow=")), None)
if marker:
    Path(marker).write_text("started\\n", encoding="utf8")

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req = json.loads(raw)
    if "id" not in req:
        continue
    mid = req["id"]
    m = req["method"]
    if observed:
        with open(observed, "a", encoding="utf8") as fh:
            fh.write(m + "\\n")
    if slow_method and m == slow_method:
        import time
        time.sleep(5.0)
    resp = {"jsonrpc": "2.0", "id": mid}
    if m == "initialize":
        pv = (req.get("params") or {}).get("protocolVersion")
        if "failinit" in args:
            resp["error"] = {"code": -32000, "message": "init refused"}
        elif "discover2026" in args:
            resp["error"] = {"code": -32601, "message": "method not found"}
        elif "fallback2025" in args and pv == "2026-07-28":
            resp["error"] = {"code": -32022, "message": "unsupported protocol version"}
        else:
            caps = {"tools": {}}
            if "failresources" in args:
                caps["resources"] = {}
            if "failprompts" in args:
                caps["prompts"] = {}
            resp["result"] = {
                "protocolVersion": "2025-11-25",
                "serverInfo": {"name": "fixture", "version": "1"},
                "capabilities": caps,
            }
    elif m == "server/discover" and "discover2026" in args:
        resp["result"] = {
            "resultType": "complete",
            "cacheScope": "private",
            "ttlMs": 0,
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "fixture", "version": "1"}},
        }
    elif m == "tools/list":
        if "failtools" in args:
            resp["error"] = {"code": -32000, "message": "tools exploded"}
        else:
            res = {"tools": [{"name": "ping_echo", "description": "Echo", "inputSchema": {"type": "object"}}]}
            if "discover2026" in args:
                res.update({"resultType": "complete", "cacheScope": "private", "ttlMs": 0})
            resp["result"] = res
    elif m == "ping":
        if "failping" in args:
            resp["error"] = {"code": -32601, "message": "method not found"}
        else:
            resp["result"] = {"resultType": "complete"} if "discover2026" in args else {}
    elif m == "resources/list":
        if "failresources" in args:
            resp["error"] = {"code": -32000, "message": "resources denied"}
        else:
            resp["result"] = {"resources": []}
    elif m == "prompts/list":
        if "failprompts" in args:
            resp["error"] = {"code": -32000, "message": "prompts denied"}
        else:
            resp["result"] = {"prompts": []}
    else:
        resp["result"] = {}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
"""


def _clean_env(root: Path, **extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"SYSTEMROOT", "COMSPEC", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "SYSTEMDRIVE"}
    }
    env.update(
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        HOME=str(root),
        USERPROFILE=str(root),
        **extra,
    )
    return env


def _run_cli(root: Path, *args: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
    buf = io.StringIO()
    run_env = _clean_env(root) if env is None else env
    with patch.dict(os.environ, run_env, clear=True), redirect_stdout(buf):
        rc = main(list(args))
    return rc, json.loads(buf.getvalue())


class ExplainRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="remedy-explain-reg-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server_py = self.root / "fixture_server.py"
        self.server_py.write_text(PROBE_FIXTURE_SERVER, encoding="utf8")
        self.marker = self.root / "started.txt"
        self.observed = self.root / "observed.txt"

    def _srv_entry(self, *flags: str, env: dict[str, str] | None = None) -> dict:
        entry: dict = {
            "command": sys.executable,
            "args": [
                "-I",
                str(self.server_py),
                f"--marker={self.marker}",
                f"--observed={self.observed}",
                *flags,
            ],
        }
        if env is not None:
            entry["env"] = env
        return entry

    def _reset_markers(self) -> None:
        self.marker.unlink(missing_ok=True)
        self.observed.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Control baseline
    # ------------------------------------------------------------------

    def test_control_healthy_deep_probe_passes(self):
        vs = self.root / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True, exist_ok=True)
        vs.write_text(json.dumps({"servers": {"docs": self._srv_entry()}}), encoding="utf8")

        rc, data = _run_cli(
            self.root,
            "check",
            "--workspace-only",
            str(self.root),
            "--deep",
            "--require-probes",
            "--explain",
            "--json",
        )
        self.assertEqual(rc, 0)
        self.assertTrue(self.marker.exists())
        self.assertEqual(
            self.observed.read_text(encoding="utf8").splitlines(),
            ["initialize", "tools/list", "ping"],
        )
        self.assertEqual(data["summary"]["errors"], 0)
        cov = data["probe_coverage"]
        self.assertEqual(
            (cov["requested"], cov["selected"], cov["executed"], cov["passed"], cov["failed"], cov["skipped"]),
            (True, 1, 1, 1, 0, 0),
        )
        diag = data["diagnoses"][0]
        self.assertEqual(diag["status"], "ok")
        self.assertEqual(diag["reason_code"], "ok")
        self.assertIsNone(diag["first_failure_stage"])
        stages = {s["stage"]: s["status"] for s in diag["stages"]}
        self.assertEqual(stages["negotiation"], "passed")
        self.assertEqual(stages["inventory"], "passed")

    # ------------------------------------------------------------------
    # Fix 01: Project config host trust must NOT mask real static errors
    # ------------------------------------------------------------------

    def test_fix01_trust_static_broken_command_and_valid_command_and_explicit_file(self):
        codex_toml = self.root / ".codex" / "config.toml"
        codex_toml.parent.mkdir(parents=True, exist_ok=True)
        codex_toml.write_text(
            '[mcp_servers.docs]\ncommand = "no-such-command-review86c"\n',
            encoding="utf8",
        )

        # 1) Broken command in untrusted Codex project config (static check)
        with patch("subprocess.Popen") as mock_popen, patch("urllib.request.urlopen") as mock_url:
            rc, data = _run_cli(
                self.root,
                "check",
                "--workspace-only",
                str(self.root),
                "--client",
                "codex",
                "--explain",
                "--json",
            )
            mock_popen.assert_not_called()
            mock_url.assert_not_called()

        self.assertEqual(rc, 1)
        self.assertEqual(data["summary"]["errors"], 1)
        diag = data["diagnoses"][0]
        self.assertEqual(diag["client_id"], "codex")
        self.assertEqual(diag["status"], "error")
        self.assertEqual(diag["first_failure_stage"], "executable_lookup")
        self.assertEqual(diag["execution_eligibility"], "host_trust_required")
        self.assertTrue(diag["host_trust_required"])
        self.assertTrue(any("trust" in u.lower() for u in diag["unverified"]))
        # Next step prioritizes fixing the missing executable before host trust guidance
        next_low = diag["next_step"].lower()
        self.assertIn("command", next_low)
        self.assertIn("trust", next_low)
        self.assertLess(next_low.index("command"), next_low.index("trust"))

        # Consistency across doctor, MCP explain_configs, MCP check_configs, Web Dashboard
        _, doc_data = _run_cli(
            self.root,
            "doctor",
            "--workspace-only",
            str(self.root),
            "--client",
            "codex",
            "--explain",
            "--json",
        )
        self.assertEqual(doc_data["diagnoses"][0]["status"], "error")
        self.assertEqual(doc_data["diagnoses"][0]["first_failure_stage"], "executable_lookup")

        with patch.dict(os.environ, _clean_env(self.root), clear=True):
            mcp_exp = _run_tool("explain_configs", {"workspace_only": str(self.root), "client": "codex"})
            mcp_chk = _run_tool(
                "check_configs", {"workspace_only": str(self.root), "client": "codex", "explain": True}
            )
            dash = Dashboard(
                lambda: discover_configs(clients=["codex"], workspace=self.root, workspace_only=True),
                allow_probes=True,
            )
            self.addCleanup(dash.close)
            web_diag = dash.state()["diagnoses"][0]

        for other in (mcp_exp["diagnoses"][0], mcp_chk["diagnoses"][0], web_diag):
            self.assertEqual(other["status"], "error")
            self.assertEqual(other["first_failure_stage"], "executable_lookup")
            self.assertEqual(other["execution_eligibility"], "host_trust_required")

        # 2) Valid command in untrusted Codex project config -> static ok + trust unverified, zero launch
        codex_toml.write_text(
            "[mcp_servers.docs]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps(self._srv_entry()['args'])}\n",
            encoding="utf8",
        )
        self._reset_markers()
        with patch("subprocess.Popen") as mock_popen:
            rc_valid, data_valid = _run_cli(
                self.root,
                "check",
                "--workspace-only",
                str(self.root),
                "--client",
                "codex",
                "--explain",
                "--json",
            )
            mock_popen.assert_not_called()
        self.assertEqual(rc_valid, 0)
        self.assertFalse(self.marker.exists())
        d_valid = data_valid["diagnoses"][0]
        self.assertEqual(d_valid["status"], "ok")
        self.assertIsNone(d_valid["first_failure_stage"])
        self.assertEqual(d_valid["execution_eligibility"], "host_trust_required")
        self.assertTrue(any("trust" in u.lower() for u in d_valid["unverified"]))

        # 3) Explicit --file selection on that same Codex file IS allowed to probe!
        self._reset_markers()
        rc_file, data_file = _run_cli(
            self.root,
            "check",
            "--file",
            str(codex_toml),
            "--probe",
            "--require-probes",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_file, 0)
        self.assertTrue(self.marker.exists())
        self.assertEqual(data_file["probe_coverage"]["passed"], 1)
        self.assertEqual(data_file["diagnoses"][0]["status"], "ok")

    # ------------------------------------------------------------------
    # Fix 02: Cross-client contrast MUST reflect peer post-policy static evaluation
    # ------------------------------------------------------------------

    def test_fix02_peer_static_order_invariance_scopes_disabled_and_policy(self):
        vs = self.root / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True, exist_ok=True)
        vs.write_text(json.dumps({"servers": {"docs": self._srv_entry()}}), encoding="utf8")

        cur = self.root / ".cursor" / "mcp.json"
        cur.parent.mkdir(parents=True, exist_ok=True)
        cur.write_text(
            json.dumps({"mcpServers": {"docs": {"command": "no-such-command-review86c"}}}),
            encoding="utf8",
        )

        rc, data = _run_cli(self.root, "check", "--workspace-only", str(self.root), "--explain", "--json")
        self.assertEqual(rc, 1)
        by_client = {d["client_id"]: d for d in data["diagnoses"]}
        self.assertEqual(by_client["cursor"]["status"], "error")
        self.assertEqual(by_client["cursor"]["first_failure_stage"], "executable_lookup")
        self.assertEqual(by_client["vscode"]["status"], "ok")

        # VS Code's contrast for Cursor MUST NOT claim valid_static!
        vs_peer = by_client["vscode"]["cross_client_contrast"][0]
        self.assertEqual(vs_peer["client_id"], "cursor")
        self.assertEqual(vs_peer["status"], "error")
        self.assertEqual(vs_peer["first_failure_stage"], "executable_lookup")
        self.assertNotEqual(vs_peer["summary"], "valid_static")
        self.assertIn("executable_lookup", vs_peer["summary"])
        self.assertFalse(vs_peer["same_backend_verified"])

        # Cursor's contrast for VS Code shows valid_static
        cur_peer = by_client["cursor"]["cross_client_contrast"][0]
        self.assertEqual(cur_peer["client_id"], "vscode")
        self.assertEqual(cur_peer["status"], "ok")
        self.assertEqual(cur_peer["summary"], "valid_static")
        self.assertFalse(cur_peer["same_backend_verified"])

        # Reversing config order produces identical conclusions!
        cfg_cur = load_client_config(
            ClientConfig("cursor", "Cursor", cur, "json_mcp_servers", scope="workspace", exists=True, profile=PROFILES["cursor"])
        )
        cfg_vs = load_client_config(
            ClientConfig("vscode", "VS Code", vs, "json_vscode_servers", scope="workspace", exists=True, profile=PROFILES["vscode"])
        )
        svc = RemedyService()
        self.addCleanup(svc.close)
        fwd = {d["client_id"]: d["cross_client_contrast"] for d in svc.explain([cfg_cur, cfg_vs])["diagnoses"]}
        rev = {d["client_id"]: d["cross_client_contrast"] for d in svc.explain([cfg_vs, cfg_cur])["diagnoses"]}
        self.assertEqual(fwd, rev)

        # Single-client selection -> empty contrast
        _, single_data = _run_cli(
            self.root, "check", "--workspace-only", str(self.root), "--client", "vscode", "--explain", "--json"
        )
        self.assertEqual(single_data["diagnoses"][0]["cross_client_contrast"], [])

        # Same client across global vs workspace scopes + disabled target
        global_cur = self.root / "global_cursor.json"
        global_cur.write_text(
            json.dumps({"mcpServers": {"docs": {"command": sys.executable, "disabled": True}}}),
            encoding="utf8",
        )
        cfg_cur_global = load_client_config(
            ClientConfig(
                "cursor", "Cursor", global_cur, "json_mcp_servers", scope="global", exists=True, profile=PROFILES["cursor"]
            )
        )
        multi = svc.explain([cfg_cur_global, cfg_cur, cfg_vs])["diagnoses"]
        vs_peers = next(d for d in multi if d["client_id"] == "vscode")["cross_client_contrast"]
        self.assertEqual(len(vs_peers), 2)
        by_scope = {p["scope"]: p for p in vs_peers}
        self.assertEqual(by_scope["global"]["status"], "disabled")
        self.assertEqual(by_scope["global"]["summary"], "disabled")
        self.assertEqual(by_scope["workspace"]["status"], "error")
        self.assertEqual(by_scope["workspace"]["first_failure_stage"], "executable_lookup")

        # Policy ignore & exceptions MUST suppress warning/error in BOTH self and peer contrast!
        pol_path = self.root / "pol.toml"
        pol_path.write_text(
            'version=1\nignore=["SEC007"]\n'
            '[[rules]]\ncode="TEAM001"\nfield="env"\noperator="missing"\nvalue="REQ_KEY"\n'
            'severity="error"\ntitle="Req key"\nremediation="Set REQ_KEY"\n'
            '[[exceptions]]\ncode="TEAM001"\nclient="vscode"\nserver="docs"\n',
            encoding="utf8",
        )
        cur_env = self.root / "cur_env.json"
        cur_env.write_text(
            json.dumps({"mcpServers": {"docs": {"command": sys.executable, "env": {"X": "${UNSET_X}"}}}}),
            encoding="utf8",
        )
        cfg_cur_env = load_client_config(
            ClientConfig("cursor", "Cursor", cur_env, "json_mcp_servers", scope="workspace", exists=True, profile=PROFILES["cursor"])
        )
        svc_pol = RemedyService(load_policy(pol_path))
        self.addCleanup(svc_pol.close)
        pol_diags = {d["client_id"]: d for d in svc_pol.explain([cfg_cur_env, cfg_vs])["diagnoses"]}
        # VS Code is excepted from TEAM001 and SEC007 is ignored -> ok!
        self.assertEqual(pol_diags["vscode"]["status"], "ok")
        self.assertFalse(any(ev["code"] == "SEC007" for ev in pol_diags["cursor"]["evidence"]))
        # Cursor fails TEAM001 -> VS Code's contrast reflects Cursor's error without re-exposing SEC007!
        self.assertEqual(pol_diags["cursor"]["status"], "error")
        vs_c_peer = pol_diags["vscode"]["cross_client_contrast"][0]
        self.assertEqual(vs_c_peer["status"], "error")
        self.assertNotIn("SEC007", json.dumps(vs_c_peer))

        # Shared .mcp.json diverging candidate contrast
        shared = self.root / ".mcp.json"
        shared.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "docs": {
                            "command": sys.executable,
                            "args": ["-I", str(self.server_py)],
                            "env": {"TAG": "${TAG:-claude_default}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        _, shared_data = _run_cli(
            self.root, "check", "--workspace-only", str(self.root), "--explain", "--json"
        )
        vs_diag_shared = next(d for d in shared_data["diagnoses"] if d["client_id"] == "vscode")
        claude_peer = next(p for p in vs_diag_shared["cross_client_contrast"] if p["client_id"] == "claude-code")
        self.assertEqual(claude_peer["status"], "blocked")
        self.assertEqual(claude_peer["reason_code"], "diverging_candidates")

    # ------------------------------------------------------------------
    # Fix 03: Structured probe telemetry (ping, tools/list, resources/list, prompts/list, auth, fallback)
    # ------------------------------------------------------------------

    def test_fix03_after_negotiation_ping_failure_preserves_completed_stages(self):
        vs = self.root / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True, exist_ok=True)
        vs.write_text(json.dumps({"servers": {"docs": self._srv_entry("failping")}}), encoding="utf8")

        rc, data = _run_cli(
            self.root,
            "check",
            "--workspace-only",
            str(self.root),
            "--deep",
            "--require-probes",
            "--explain",
            "--json",
        )
        self.assertEqual(rc, 1)
        self.assertTrue(self.marker.exists())
        self.assertEqual(
            self.observed.read_text(encoding="utf8").splitlines(),
            ["initialize", "tools/list", "ping"],
        )
        diag = data["diagnoses"][0]
        stages = {s["stage"]: s["status"] for s in diag["stages"]}
        self.assertEqual(diag["status"], "error")
        self.assertEqual(diag["reason_code"], "ping_failed")
        self.assertEqual(stages["launch_or_connect"], "passed")
        self.assertEqual(stages["negotiation"], "passed")
        self.assertEqual(stages["inventory"], "passed")
        self.assertIsNone(diag["first_failure_stage"])
        self.assertEqual(diag["deep_checks"]["ping"]["status"], "failed")
        self.assertIn("ping", diag["impact"].lower())
        # Verify explain did NOT double-probe
        self.assertEqual(data["probe_coverage"]["executed"], 1)
        self.assertEqual(data["probe_coverage"]["failed"], 1)

        # Web Dashboard & MCP check_configs produce identical stage/reason/deep_checks!
        with patch.dict(os.environ, _clean_env(self.root), clear=True):
            mcp_res = _run_tool(
                "check_configs", {"workspace_only": str(self.root), "deep": True, "explain": True}
            )
            dash = Dashboard(
                lambda: discover_configs(workspace=self.root, workspace_only=True),
                allow_probes=True,
            )
            self.addCleanup(dash.close)
            dash.probe(dash.revision)
            web_diag = dash.state()["diagnoses"][0]

        for other in (mcp_res["diagnoses"][0], web_diag):
            o_stages = {s["stage"]: s["status"] for s in other["stages"]}
            self.assertEqual(other["status"], "error")
            self.assertEqual(other["reason_code"], "ping_failed")
            self.assertEqual(o_stages["negotiation"], "passed")
            self.assertEqual(o_stages["inventory"], "passed")
            self.assertEqual(other["deep_checks"]["ping"]["status"], "failed")

    def test_fix03_matrix_of_negotiation_inventory_fallback_and_post_negotiation_auth(self):
        vs = self.root / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True, exist_ok=True)

        # 1) Real negotiation failure (initialize fails)
        vs.write_text(json.dumps({"servers": {"docs": self._srv_entry("failinit")}}), encoding="utf8")
        rc, d_init = _run_cli(self.root, "check", "--workspace-only", str(self.root), "--probe", "--explain", "--json")
        self.assertEqual(rc, 1)
        diag = d_init["diagnoses"][0]
        st = {s["stage"]: s["status"] for s in diag["stages"]}
        self.assertEqual(diag["reason_code"], "negotiation_failed")
        self.assertEqual(diag["first_failure_stage"], "negotiation")
        self.assertEqual((st["launch_or_connect"], st["negotiation"], st["inventory"]), ("passed", "failed", "not_run"))

        # 2) tools/list failure -> negotiation=passed, inventory=failed
        vs.write_text(json.dumps({"servers": {"docs": self._srv_entry("failtools")}}), encoding="utf8")
        rc, d_tools = _run_cli(self.root, "check", "--workspace-only", str(self.root), "--probe", "--explain", "--json")
        self.assertEqual(rc, 1)
        diag = d_tools["diagnoses"][0]
        st = {s["stage"]: s["status"] for s in diag["stages"]}
        self.assertEqual(diag["reason_code"], "inventory_failed")
        self.assertEqual(diag["first_failure_stage"], "inventory")
        self.assertEqual((st["negotiation"], st["inventory"]), ("passed", "failed"))

        # 3) resources/list and prompts/list failures in --deep -> negotiation=passed, ping=passed, inventory=failed
        for flag, key in (("failresources", "resources"), ("failprompts", "prompts")):
            with self.subTest(deep_failure=flag):
                vs.write_text(json.dumps({"servers": {"docs": self._srv_entry(flag)}}), encoding="utf8")
                rc, d_deep = _run_cli(
                    self.root, "check", "--workspace-only", str(self.root), "--deep", "--explain", "--json"
                )
                self.assertEqual(rc, 1)
                diag = d_deep["diagnoses"][0]
                st = {s["stage"]: s["status"] for s in diag["stages"]}
                self.assertEqual(st["negotiation"], "passed")
                self.assertEqual(st["inventory"], "failed")
                self.assertEqual(diag["first_failure_stage"], "inventory")
                self.assertEqual(diag["deep_checks"]["ping"]["status"], "passed")
                self.assertEqual(diag["deep_checks"][key]["status"], "failed")

        # 4) Protocol fallbacks (2026-07-28 -> 2025-11-25 AND initialize -> server/discover) MUST succeed cleanly!
        for flag in ("fallback2025", "discover2026"):
            with self.subTest(fallback=flag):
                vs.write_text(json.dumps({"servers": {"docs": self._srv_entry(flag)}}), encoding="utf8")
                rc, d_fb = _run_cli(
                    self.root, "check", "--workspace-only", str(self.root), "--deep", "--require-probes", "--explain", "--json"
                )
                self.assertEqual(rc, 0)
                diag = d_fb["diagnoses"][0]
                self.assertEqual(diag["status"], "ok")
                self.assertEqual(diag["reason_code"], "ok")
                self.assertIsNone(diag["first_failure_stage"])
                self.assertEqual(d_fb["probe_coverage"]["passed"], 1)

        # 5) Real HTTP post-negotiation auth failure: initialize=200, tools/list=403 -> negotiation=passed, auth=failed
        class PostNegAuthHandler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                m = req.get("method")
                if m == "initialize":
                    body = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": req["id"],
                            "result": {
                                "protocolVersion": "2025-11-25",
                                "serverInfo": {"name": "http-auth", "version": "1"},
                                "capabilities": {"tools": {}},
                            },
                        }
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                elif m == "notifications/initialized":
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self.send_response(403)
                    self.send_header("WWW-Authenticate", 'Bearer error="insufficient_scope"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), PostNegAuthHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        http_cfg = self.root / "http_auth.json"
        http_cfg.write_text(
            json.dumps({"mcpServers": {"rem": {"url": f"http://127.0.0.1:{srv.server_port}/mcp"}}}),
            encoding="utf8",
        )
        rc, d_auth = _run_cli(
            self.root, "check", "--file", str(http_cfg), "--probe", "--explain", "--json"
        )
        self.assertEqual(rc, 1)
        diag = d_auth["diagnoses"][0]
        st = {s["stage"]: s["status"] for s in diag["stages"]}
        self.assertEqual(diag["reason_code"], "auth_failed")
        self.assertEqual(diag["first_failure_stage"], "auth")
        self.assertEqual((st["launch_or_connect"], st["negotiation"], st["auth"]), ("passed", "passed", "failed"))

    # ------------------------------------------------------------------
    # Fix 04: Preflight-blocked targets NOT counted as executed + coverage invariants
    # ------------------------------------------------------------------

    def test_fix04_before_launch_and_multi_target_coverage_invariants(self):
        vs = self.root / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True, exist_ok=True)
        vs.write_text(
            json.dumps({"servers": {"docs": self._srv_entry(env={"REGION": "${input:missing}"})}}),
            encoding="utf8",
        )
        self._reset_markers()
        rc, data = _run_cli(
            self.root,
            "check",
            "--workspace-only",
            str(self.root),
            "--probe",
            "--require-probes",
            "--explain",
            "--json",
        )
        self.assertEqual(rc, 1)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.observed.exists())
        cov = data["probe_coverage"]
        self.assertEqual(
            (cov["requested"], cov["selected"], cov["executed"], cov["passed"], cov["failed"], cov["skipped"]),
            (True, 1, 0, 0, 0, 1),
        )
        self.assertEqual(cov["selected"], cov["executed"] + cov["skipped"])
        self.assertEqual(cov["executed"], cov["passed"] + cov["failed"])
        self.assertEqual(len(cov["skip_reasons"]), 1)
        self.assertEqual(cov["skip_reasons"][0]["reason_code"], "undeclared_input")
        diag = data["diagnoses"][0]
        self.assertEqual(diag["status"], "blocked")
        self.assertEqual(diag["reason_code"], "undeclared_input")
        self.assertEqual(diag["first_failure_stage"], "input_resolution")
        self.assertEqual({s["stage"]: s["status"] for s in diag["stages"]}["launch_or_connect"], "not_run")

        # Pure static mode marks requested=False, executed=0, skipped=0 (not unreasoned skips!)
        _, static_data = _run_cli(
            self.root, "check", "--workspace-only", str(self.root), "--explain", "--json"
        )
        scov = static_data["probe_coverage"]
        self.assertFalse(scov["requested"])
        self.assertEqual((scov["selected"], scov["executed"], scov["passed"], scov["failed"], scov["skipped"]), (1, 0, 0, 0, 0))
        self.assertEqual(scov["not_requested"], 1)

        # CLI, Web, and MCP MUST match on before_launch probe_coverage!
        with patch.dict(os.environ, _clean_env(self.root), clear=True):
            mcp_data = _run_tool(
                "check_configs", {"workspace_only": str(self.root), "probe": True, "explain": True}
            )
            dash = Dashboard(
                lambda: discover_configs(workspace=self.root, workspace_only=True),
                allow_probes=True,
            )
            self.addCleanup(dash.close)
            dash.probe(dash.revision)
            web_cov = dash.state()["probeCoverage"]

        for other_cov in (mcp_data["probe_coverage"], web_cov):
            self.assertEqual(
                (
                    other_cov["requested"],
                    other_cov["selected"],
                    other_cov["executed"],
                    other_cov["passed"],
                    other_cov["failed"],
                    other_cov["skipped"],
                ),
                (True, 1, 0, 0, 0, 1),
            )
            self.assertEqual(other_cov["skip_reasons"][0]["reason_code"], "undeclared_input")

        # Multi-target mixed scenario:
        #   1) healthy (passed)
        #   2) real launch/init failure (executed + failed)
        #   3) preflight blocked undeclared input (skipped)
        #   4) untrusted codex project config (skipped)
        #   5) disabled server (not counted in selected)
        (self.root / ".codex").mkdir(exist_ok=True)
        (self.root / ".codex" / "config.toml").write_text(
            "[mcp_servers.untrusted_srv]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps(self._srv_entry()['args'])}\n",
            encoding="utf8",
        )
        vs.write_text(
            json.dumps(
                {
                    "servers": {
                        "healthy_srv": self._srv_entry(),
                        "broken_launch": {"command": "no-such-cmd-launch-fail"},
                        "blocked_input": self._srv_entry(env={"REGION": "${input:typo}"}),
                        "off_srv": {**self._srv_entry(), "disabled": True},
                    }
                }
            ),
            encoding="utf8",
        )
        rc_mix, mix_data = _run_cli(
            self.root,
            "check",
            "--workspace-only",
            str(self.root),
            "--probe",
            "--explain",
            "--json",
        )
        self.assertEqual(rc_mix, 1)
        mcov = mix_data["probe_coverage"]
        # selected=4 (healthy, broken_launch, blocked_input, untrusted_srv); off_srv disabled!
        # executed=2 (healthy passed, broken_launch attempted & failed); skipped=2 (blocked_input, untrusted_srv)
        self.assertEqual(
            (mcov["requested"], mcov["selected"], mcov["executed"], mcov["passed"], mcov["failed"], mcov["skipped"]),
            (True, 4, 2, 1, 1, 2),
        )
        self.assertEqual(mcov["selected"], mcov["executed"] + mcov["skipped"])
        self.assertEqual(mcov["executed"], mcov["passed"] + mcov["failed"])
        skip_codes = {item["server_name"]: item["reason_code"] for item in mcov["skip_reasons"]}
        self.assertEqual(skip_codes, {"blocked_input": "undeclared_input", "untrusted_srv": "host_trust_required"})

    # ------------------------------------------------------------------
    # Fix 05 (P1 follow-up): Distinguish spawn/HTTP connect timeout vs RPC response timeout
    # ------------------------------------------------------------------

    def test_fix05_stdio_response_timeouts_vs_real_spawn_and_http_connect_timeout(self):
        vs = self.root / ".vscode" / "mcp.json"
        vs.parent.mkdir(parents=True, exist_ok=True)

        # 1) Delay matrix: none (control), initialize, tools/list, ping
        cases = [
            ("none", 0, "ok", "ok", None, "passed", "passed", "passed", "passed"),
            (
                "initialize",
                1,
                "error",
                "negotiation_failed",
                "negotiation",
                "passed",
                "failed",
                "not_run",
                None,
            ),
            (
                "tools/list",
                1,
                "error",
                "inventory_failed",
                "inventory",
                "passed",
                "passed",
                "failed",
                "not_run",
            ),
            (
                "ping",
                1,
                "error",
                "ping_failed",
                None,
                "passed",
                "passed",
                "passed",
                "failed",
            ),
        ]
        for slow, exp_rc, exp_status, exp_reason, exp_first, st_launch, st_neg, st_inv, st_ping in cases:
            with self.subTest(delay=slow):
                self._reset_markers()
                flags = () if slow == "none" else (f"--slow={slow}",)
                vs.write_text(json.dumps({"servers": {"docs": self._srv_entry(*flags)}}), encoding="utf8")
                rc, data = _run_cli(
                    self.root,
                    "check",
                    "--workspace-only",
                    str(self.root),
                    "--deep",
                    "--require-probes",
                    "--timeout",
                    "1.0",
                    "--explain",
                    "--json",
                )
                self.assertEqual(rc, exp_rc)
                self.assertTrue(self.marker.exists())
                events = self.observed.read_text(encoding="utf8").splitlines()
                if slow == "none":
                    self.assertEqual(events, ["initialize", "tools/list", "ping"])
                else:
                    self.assertEqual(events[-1], slow)
                cov = data["probe_coverage"]
                self.assertEqual((cov["selected"], cov["executed"], cov["skipped"]), (1, 1, 0))
                self.assertEqual(cov["failed"], 0 if exp_rc == 0 else 1)
                diag = data["diagnoses"][0]
                stages = {s["stage"]: s["status"] for s in diag["stages"]}
                self.assertEqual(diag["status"], exp_status)
                self.assertEqual(diag["reason_code"], exp_reason)
                self.assertEqual(diag["first_failure_stage"], exp_first)
                self.assertEqual(
                    (stages["launch_or_connect"], stages["negotiation"], stages["inventory"]),
                    (st_launch, st_neg, st_inv),
                )
                ping_st = diag.get("deep_checks", {}).get("ping", {}).get("status")
                self.assertEqual(ping_st, st_ping)

        # 2) Real stdio launch failure (missing executable) -> launch_or_connect=failed, launch_failed
        vs.write_text(
            json.dumps({"servers": {"docs": {"command": "no-such-binary-timeout-reg"}}}),
            encoding="utf8",
        )
        rc_launch, d_launch = _run_cli(
            self.root, "check", "--workspace-only", str(self.root), "--probe", "--explain", "--json"
        )
        self.assertEqual(rc_launch, 1)
        diag_l = d_launch["diagnoses"][0]
        st_l = {s["stage"]: s["status"] for s in diag_l["stages"]}
        self.assertEqual(diag_l["reason_code"], "launch_failed")
        self.assertEqual((st_l["launch_or_connect"], st_l["negotiation"], st_l["inventory"]), ("failed", "not_run", "not_run"))
        self.assertEqual((d_launch["probe_coverage"]["executed"], d_launch["probe_coverage"]["failed"]), (1, 1))

        # 3) HTTP connect timeout -> launch_or_connect=failed, launch_failed (NOT negotiation_failed!)
        http_cfg = self.root / "http_timeout.json"
        http_cfg.write_text(
            json.dumps({"mcpServers": {"rem": {"url": "https://connect-timeout.invalid/mcp"}}}),
            encoding="utf8",
        )
        with patch(
            "urllib.request.OpenerDirector.open",
            side_effect=urllib.error.URLError(TimeoutError("connect timed out")),
        ):
            rc_http, d_http = _run_cli(
                self.root, "check", "--file", str(http_cfg), "--probe", "--explain", "--json"
            )
        self.assertEqual(rc_http, 1)
        diag_h = d_http["diagnoses"][0]
        st_h = {s["stage"]: s["status"] for s in diag_h["stages"]}
        self.assertEqual(diag_h["reason_code"], "launch_failed")
        self.assertEqual(diag_h["first_failure_stage"], "launch_or_connect")
        self.assertEqual((st_h["launch_or_connect"], st_h["negotiation"], st_h["inventory"]), ("failed", "not_run", "not_run"))
        self.assertEqual((d_http["probe_coverage"]["executed"], d_http["probe_coverage"]["failed"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
