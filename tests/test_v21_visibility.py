"""Tasks 02-05 & 07 tests: inventory telemetry, client filters, --why-tool, contrast, --require-tool, MCP parity."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.mcp_server import TOOLS
from mcp_remedy.mcp_server import Session as McpServeSession

_CONTROLLED_SERVER = r'''
import json, os, sys, time
from pathlib import Path

mode = sys.argv[1]
log_path = Path(sys.argv[2])
launch_marker = sys.argv[3] if len(sys.argv) > 3 else ""
if launch_marker:
    with open(launch_marker, "a", encoding="utf8") as mf:
        mf.write("launched\n")

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    q = json.loads(line)
    if "id" not in q:
        continue
    m = q["method"]
    seq = q["id"]
    with open(log_path, "a", encoding="utf8") as lf:
        lf.write(m + "\n")
    if m == "initialize":
        if mode == "no_cap":
            caps = {}
        elif mode == "bad_cap":
            caps = {"tools": False}
        elif mode == "no_cap_res":
            caps = {"resources": {}, "prompts": {}}
        else:
            caps = {"tools": {}}
        r = {
            "protocolVersion": "2025-11-25",
            "serverInfo": {"name": "fixture", "version": "1.0"},
            "capabilities": caps,
        }
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": r}), flush=True)
    elif m == "tools/list":
        if mode == "timeout_tools":
            time.sleep(5.0)
            continue
        if mode == "paged_fail":
            cursor = (q.get("params") or {}).get("cursor")
            if not cursor:
                r = {
                    "tools": [{"name": "read", "description": "Read", "inputSchema": {"type": "object"}}],
                    "nextCursor": "p2",
                }
                print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": r}), flush=True)
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": seq, "error": {"code": -32000, "message": "page 2 failed"}}), flush=True)
            continue
        names = {
            "empty": [],
            "one": ["read"],
            "write_only": ["write"],
            "writer_only": ["writer"],
            "duplicate": ["read", "read"],
            "fail_ping": ["read", "write"],
        }.get(mode, ["read", "write"])
        r = {
            "tools": [
                {"name": n, "description": f"Synthetic {n}", "inputSchema": {"type": "object"}}
                for n in names
            ]
        }
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": r}), flush=True)
    elif m == "ping":
        if mode == "fail_ping":
            print(json.dumps({"jsonrpc": "2.0", "id": seq, "error": {"code": -32601, "message": "no ping"}}), flush=True)
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {}}), flush=True)
    elif m == "resources/list":
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {"resources": [{"name": "r1", "uri": "mem://r1"}]}}), flush=True)
    elif m == "prompts/list":
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {"prompts": [{"name": "p1"}]}}), flush=True)
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {}}), flush=True)
'''


def _clean_env(root: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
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
        CODEX_HOME=str(root / ".codex"),
    )
    if extra:
        env.update(extra)
    return env


def _write_codex(path: Path, servers: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[str] = []
    for name, entry in servers.items():
        chunks.append(f"[mcp_servers.{name}]\n")
        for k, v in entry.items():
            if isinstance(v, dict):
                chunks.append(f"[mcp_servers.{name}.{k}]\n")
                for ek, ev in v.items():
                    chunks.append(f"{ek} = {json.dumps(ev, ensure_ascii=False)}\n")
            else:
                chunks.append(f"{k} = {json.dumps(v, ensure_ascii=False)}\n")
    path.write_text("".join(chunks), encoding="utf-8")


def _write_json_servers(path: Path, servers: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _run_cli(root: Path, *args: str, env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "mcp_remedy", *args],
        cwd=str(root),
        env=_clean_env(root, env_extra),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    return proc.returncode, proc.stdout, proc.stderr


class VisibilityBaselineAndEdgeTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="remedy-v21-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.server_py = self.root / "srv.py"
        self.server_py.write_text(_CONTROLLED_SERVER, encoding="utf-8")

    def _entry(self, mode: str, log: Path, marker: Path | None = None, **extra) -> dict:
        args = ["-I", str(self.server_py), mode, str(log)]
        if marker is not None:
            args.append(str(marker))
        return {"command": sys.executable, "args": args, **extra}

    def test_all_ten_visibility_baseline_scenarios_with_exact_assertions(self):
        cases = [
            ("codex", "both", {}, "complete", 2, 2, "no_filter", "returned_and_allowed_by_config", None),
            ("codex", "both", {"enabled_tools": ["read"]}, "complete", 2, 1, "configured", "returned_and_excluded_by_config", "mcp_servers.docs.enabled_tools"),
            ("codex", "both", {"enabled_tools": ["read", "write"], "disabled_tools": ["write"]}, "complete", 2, 1, "configured", "returned_and_excluded_by_config", "mcp_servers.docs.disabled_tools"),
            ("codex", "both", {"disabled_tools": ["read", "write"]}, "complete", 2, 0, "configured", "returned_and_excluded_by_config", "mcp_servers.docs.disabled_tools"),
            ("codex", "one", {"enabled_tools": ["write"]}, "complete", 1, 0, "configured", "not_returned_by_server", "mcp_servers.docs.enabled_tools"),
            ("codex", "empty", {}, "complete_empty", 0, 0, "no_filter", "server_returned_empty", None),
            ("codex", "no_cap", {}, "not_applicable", 0, 0, "no_filter", "server_no_tools_capability", None),
            ("codex", "duplicate", {}, "complete_with_duplicates", 2, 2, "no_filter", "not_returned_by_server", None),
            ("gemini-cli", "both", {"includeTools": ["read"]}, "complete", 2, 1, "configured", "returned_and_excluded_by_config", "mcpServers.docs.includeTools"),
            ("gemini-cli", "both", {"excludeTools": ["write"]}, "complete", 2, 1, "configured", "returned_and_excluded_by_config", "mcpServers.docs.excludeTools"),
        ]
        for idx, (client, mode, filters, exp_inv, exp_raw, exp_kept, exp_fstate, exp_verdict, exp_field) in enumerate(cases):
            with self.subTest(case=idx + 1, client=client, mode=mode, filters=filters):
                sub = self.root / f"c{idx}"
                sub.mkdir()
                log = sub / "events.log"
                marker = sub / "launches.log"
                entry = self._entry(mode, log, marker, **filters)
                if client == "codex":
                    _write_codex(sub / ".codex" / "config.toml", {"docs": entry})
                else:
                    _write_json_servers(sub / ".gemini" / "settings.json", {"docs": entry})

                rc, out, err = _run_cli(
                    sub,
                    "doctor",
                    "--client",
                    client,
                    "--server",
                    "docs",
                    "--probe",
                    "--explain",
                    "--why-tool",
                    "write",
                    "--json",
                )
                self.assertEqual(rc, 0, out + err)
                doc = json.loads(out)
                events = log.read_text(encoding="utf-8").splitlines()
                # Strictly single probe launch and ZERO tools/call!
                self.assertEqual(len(marker.read_text(encoding="utf-8").splitlines()), 1)
                self.assertNotIn("tools/call", events)
                if mode == "no_cap":
                    self.assertEqual(events, ["initialize"])
                else:
                    self.assertEqual(events, ["initialize", "tools/list"])

                diag = doc["diagnoses"][0]
                vis = diag["tool_visibility"]
                tq = diag["tool_query"]
                probe = doc["probes"][0]

                self.assertEqual(vis["inventory_state"], exp_inv)
                self.assertEqual(vis["raw_tool_count"], exp_raw)
                self.assertEqual(vis["estimated_kept_count"], exp_kept)
                self.assertEqual(vis["filter_state"], exp_fstate)
                self.assertEqual(vis["host_visibility"], "unknown")
                self.assertEqual(tq["verdict"], exp_verdict)
                self.assertEqual(tq["host_visibility"], "unknown")
                self.assertEqual(tq["config_filter"]["matched_field"], exp_field)

                # Raw probe tool_count & audit total_tools are NEVER altered by client filters!
                self.assertEqual(probe["tool_count"], exp_raw)
                self.assertEqual(doc["audit"]["total_tools"], exp_raw)

                if mode == "no_cap":
                    inv_stage = next(s for s in diag["stages"] if s["stage"] == "inventory")
                    self.assertEqual(inv_stage["status"], "not_applicable")
                    self.assertFalse(vis["tools_capability_declared"])
                    self.assertFalse(vis["tools_list_requested"])
                elif mode == "empty":
                    inv_stage = next(s for s in diag["stages"] if s["stage"] == "inventory")
                    self.assertEqual(inv_stage["status"], "passed")
                    self.assertTrue(vis["tools_capability_declared"])
                    self.assertTrue(vis["tools_list_requested"])
                elif mode == "one":
                    self.assertEqual(vis["configured_not_returned"], ["write"])
                elif mode == "duplicate":
                    self.assertEqual(vis["duplicate_tool_names"], ["read"])

        # Case 8 targeted query for the duplicated tool 'read'
        sub8 = self.root / "c7"
        rc_d, out_d, _ = _run_cli(
            sub8,
            "doctor",
            "--client",
            "codex",
            "--server",
            "docs",
            "--probe",
            "--why-tool",
            "read",
            "--json",
        )
        self.assertEqual(rc_d, 0)
        tq_dup = json.loads(out_d)["diagnoses"][0]["tool_query"]
        self.assertTrue(tq_dup["server_observation"]["duplicate_in_server"])
        self.assertEqual(tq_dup["server_observation"]["occurrence_count"], 2)
        self.assertEqual(tq_dup["verdict"], "returned_with_duplicate_name")

    def test_no_cap_preserves_resources_and_prompts_independently_in_deep(self):
        log = self.root / "no_cap_res.log"
        _write_codex(self.root / ".codex" / "config.toml", {"docs": self._entry("no_cap_res", log)})
        rc, out, err = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--deep", "--explain", "--json"
        )
        self.assertEqual(rc, 0, out + err)
        doc = json.loads(out)
        diag = doc["diagnoses"][0]
        self.assertEqual(diag["tool_visibility"]["inventory_state"], "not_applicable")
        self.assertFalse(diag["tool_visibility"]["tools_list_requested"])
        self.assertEqual(doc["probes"][0]["resource_count"], 1)
        self.assertEqual(doc["probes"][0]["prompt_count"], 1)
        self.assertEqual(diag["deep_checks"]["resources"]["status"], "passed")
        self.assertEqual(diag["deep_checks"]["prompts"]["status"], "passed")
        self.assertNotIn("tools/list", log.read_text(encoding="utf-8").splitlines())

    def test_filter_edge_cases_empty_duplicates_invalid_case_unsupported_overlay(self):
        # 1) Empty allowlist blocks all; empty denylist excludes nothing
        log = self.root / "e1.log"
        _write_codex(
            self.root / ".codex" / "config.toml",
            {
                "empty_allow": self._entry("both", log, enabled_tools=[]),
                "empty_deny": self._entry("both", log, disabled_tools=[]),
                "dup_filter": self._entry("both", log, enabled_tools=["read", "read"]),
                "case_mismatch": self._entry("both", log, enabled_tools=["Write"]),
                "bad_type": self._entry("both", log, enabled_tools="read"),
            },
        )
        rc, out, err = _run_cli(
            self.root, "doctor", "--client", "codex", "--probe", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc, 0, out + err)
        by_srv = {d["server_name"]: d for d in json.loads(out)["diagnoses"]}

        self.assertEqual(by_srv["empty_allow"]["tool_visibility"]["estimated_kept_count"], 0)
        self.assertEqual(by_srv["empty_allow"]["tool_query"]["config_filter"]["reason"], "empty_allowlist")

        self.assertEqual(by_srv["empty_deny"]["tool_visibility"]["estimated_kept_count"], 2)
        self.assertEqual(by_srv["empty_deny"]["tool_query"]["config_filter"]["decision"], "allowed")

        self.assertEqual(
            by_srv["dup_filter"]["tool_visibility"]["duplicate_filter_entries"],
            {"mcp_servers.dup_filter.enabled_tools": ["read"]},
        )
        self.assertEqual(by_srv["dup_filter"]["tool_visibility"]["estimated_kept_count"], 1)

        self.assertEqual(by_srv["case_mismatch"]["tool_query"]["config_filter"]["decision"], "excluded")
        self.assertIn("case-sensitive", by_srv["case_mismatch"]["tool_query"]["config_filter"]["detail"])

        self.assertEqual(by_srv["bad_type"]["tool_visibility"]["filter_state"], "invalid_filter")
        self.assertIsNone(by_srv["bad_type"]["tool_visibility"]["estimated_kept_count"])
        self.assertEqual(by_srv["bad_type"]["tool_query"]["verdict"], "returned_and_filter_unknown")

        # 2) Unsupported client (cursor) & standalone --file NEVER default to allowed or 0
        custom = self.root / "standalone.json"
        _write_json_servers(custom, {"docs": self._entry("both", log)})
        rc_c, out_c, _ = _run_cli(
            self.root, "doctor", "--file", str(custom), "--probe", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc_c, 0)
        d_c = json.loads(out_c)["diagnoses"][0]
        self.assertEqual(d_c["tool_visibility"]["filter_state"], "unsupported_client")
        self.assertIsNone(d_c["tool_visibility"]["estimated_kept_count"])
        self.assertEqual(d_c["tool_query"]["verdict"], "returned_and_filter_unknown")

        # 3) Multi-scope same-client overlay (global + workspace codex both define 'docs')
        ws = self.root / "proj"
        _write_codex(self.root / ".codex" / "config.toml", {"docs": self._entry("both", log)})
        _write_codex(ws / ".codex" / "config.toml", {"docs": self._entry("both", log, disabled_tools=["write"])})
        rc_o, out_o, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--workspace", str(ws), "--why-tool", "write", "--json"
        )
        self.assertEqual(rc_o, 0)
        diags_o = json.loads(out_o)["diagnoses"]
        self.assertEqual(len(diags_o), 2)
        for d in diags_o:
            self.assertEqual(d["tool_visibility"]["filter_state"], "unknown")
            self.assertIsNone(d["tool_visibility"]["estimated_kept_count"])

    def test_incomplete_inventories_and_deep_ping_failure_preservation(self):
        # 1) Pagination interrupted -> NEVER infer tool is absent!
        log1 = self.root / "pg.log"
        _write_codex(self.root / ".codex" / "config.toml", {"docs": self._entry("paged_fail", log1)})
        rc1, out1, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--probe", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc1, 1)
        d1 = json.loads(out1)["diagnoses"][0]
        self.assertEqual(d1["tool_visibility"]["inventory_state"], "pagination_interrupted")
        self.assertFalse(d1["tool_visibility"]["inventory_complete"])
        self.assertIsNone(d1["tool_visibility"]["raw_tool_count"])
        self.assertIsNone(d1["tool_query"]["server_observation"]["server_returned"])
        self.assertEqual(d1["tool_query"]["verdict"], "inventory_incomplete")

        # 2) Timeout during tools/list -> inventory_state='timeout', server_returned=None
        log2 = self.root / "to.log"
        _write_codex(self.root / ".codex" / "config.toml", {"docs": self._entry("timeout_tools", log2)})
        rc2, out2, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--probe", "--timeout", "1.0", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc2, 1)
        d2 = json.loads(out2)["diagnoses"][0]
        self.assertEqual(d2["tool_visibility"]["inventory_state"], "timeout")
        self.assertFalse(d2["tool_visibility"]["inventory_complete"])
        self.assertIsNone(d2["tool_query"]["server_observation"]["server_returned"])

        # 3) HTTP 401 auth denied on tools/list -> inventory_state='auth_denied'
        class AuthDenyHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                msg = json.loads(self.rfile.read(length).decode("utf-8"))
                m = msg.get("method")
                if "id" not in msg:
                    self.send_response(202)
                    self.end_headers()
                    return
                if m == "initialize":
                    body = json.dumps({
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {
                            "protocolVersion": "2025-11-25",
                            "serverInfo": {"name": "auth-srv", "version": "1"},
                            "capabilities": {"tools": {}},
                        },
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    body = b'{"error":"unauthorized"}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), AuthDenyHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        _write_codex(
            self.root / ".codex" / "config.toml",
            {"remote": {"url": f"http://127.0.0.1:{srv.server_port}/mcp"}},
        )
        rc3, out3, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--probe", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc3, 1)
        d3 = json.loads(out3)["diagnoses"][0]
        self.assertEqual(d3["tool_visibility"]["inventory_state"], "auth_denied")
        self.assertFalse(d3["tool_visibility"]["inventory_complete"])
        self.assertIsNone(d3["tool_query"]["server_observation"]["server_returned"])

        # 4) --deep ping fails AFTER tools/list completed -> tool inventory MUST be preserved!
        log4 = self.root / "fp.log"
        _write_codex(
            self.root / ".codex" / "config.toml",
            {"docs": self._entry("fail_ping", log4, disabled_tools=["write"])},
        )
        rc4, out4, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--deep", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc4, 1)
        d4 = json.loads(out4)["diagnoses"][0]
        self.assertTrue(d4["tool_visibility"]["inventory_complete"])
        self.assertEqual(d4["tool_visibility"]["inventory_state"], "complete")
        self.assertEqual(d4["tool_visibility"]["raw_tool_count"], 2)
        self.assertEqual(d4["tool_visibility"]["estimated_kept_count"], 1)
        self.assertEqual(d4["tool_query"]["verdict"], "returned_and_excluded_by_config")

    def test_static_why_tool_zero_launch_and_cross_client_contrast(self):
        # 1) Static --why-tool NEVER launches process!
        log = self.root / "static.log"
        marker = self.root / "static_marker.log"
        _write_codex(
            self.root / ".codex" / "config.toml",
            {"docs": self._entry("both", log, marker, disabled_tools=["write"])},
        )
        rc_s, out_s, err_s = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc_s, 0, out_s + err_s)
        self.assertFalse(marker.exists())
        d_s = json.loads(out_s)["diagnoses"][0]
        self.assertEqual(d_s["tool_visibility"]["inventory_state"], "not_probed")
        self.assertEqual(d_s["tool_query"]["verdict"], "not_probed_excluded_by_config")
        self.assertEqual(d_s["tool_query"]["config_filter"]["matched_field"], "mcp_servers.docs.disabled_tools")

        # Text output does NOT advise blindly deleting restrictions
        rc_t, out_t, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--probe", "--explain", "--why-tool", "write"
        )
        self.assertEqual(rc_t, 0)
        self.assertIn("mcp_servers.docs.disabled_tools", out_t)
        self.assertIn("estimated_kept=1", out_t)
        self.assertIn("host_visibility=unknown", out_t)
        self.assertIn("intended policy", out_t)

        # 2) Task 05 Cross-client contrast: same server in Codex (excludes write) vs Gemini CLI (no filter)
        log_g = self.root / "gem.log"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {"docs": self._entry("both", log_g)},
        )
        rc_cc, out_cc, err_cc = _run_cli(
            self.root, "doctor", "--server", "docs", "--probe", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc_cc, 0, out_cc + err_cc)
        diags_cc = {d["client_id"]: d for d in json.loads(out_cc)["diagnoses"]}
        self.assertEqual(set(diags_cc), {"codex", "gemini-cli"})
        codex_peer = diags_cc["codex"]["cross_client_contrast"][0]
        self.assertEqual(codex_peer["client_id"], "gemini-cli")
        self.assertFalse(codex_peer["same_backend_verified"])
        self.assertTrue(codex_peer["tool_query"]["server_returned"])
        self.assertEqual(codex_peer["tool_query"]["filter_decision"], "no_filter")

        gemini_peer = diags_cc["gemini-cli"]["cross_client_contrast"][0]
        self.assertEqual(gemini_peer["client_id"], "codex")
        self.assertEqual(gemini_peer["tool_query"]["filter_decision"], "excluded")
        self.assertEqual(gemini_peer["tool_query"]["matched_field"], "mcp_servers.docs.disabled_tools")

        # 3) Counter-example: same server name backed by DIFFERENT servers (one has read, one has write)
        log_diff = self.root / "diff.log"
        _write_codex(self.root / ".codex" / "config.toml", {"docs": self._entry("one", log_diff)})
        _write_json_servers(self.root / ".gemini" / "settings.json", {"docs": self._entry("write_only", log_diff)})
        rc_ce, out_ce, _ = _run_cli(
            self.root, "doctor", "--server", "docs", "--probe", "--why-tool", "write", "--json"
        )
        self.assertEqual(rc_ce, 0)
        diags_ce = {d["client_id"]: d for d in json.loads(out_ce)["diagnoses"]}
        self.assertFalse(diags_ce["codex"]["tool_query"]["server_observation"]["server_returned"])
        self.assertTrue(diags_ce["codex"]["cross_client_contrast"][0]["tool_query"]["server_returned"])
        self.assertFalse(diags_ce["codex"]["cross_client_contrast"][0]["same_backend_verified"])

    def test_require_tool_exit_codes_0_1_2_and_zero_tools_call(self):
        log = self.root / "req.log"
        marker = self.root / "req_launch.log"
        _write_codex(
            self.root / ".codex" / "config.toml",
            {
                "docs": self._entry("both", log, marker, enabled_tools=["read"]),
                "extra": self._entry("both", log, marker),
            },
        )

        # Exit 2 BEFORE any launch: missing --probe/--deep
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 2)
        self.assertFalse(marker.exists())

        # Exit 2 BEFORE any launch: ambiguous multiple targets
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--probe", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 2)
        self.assertIn("Ambiguous", out)
        self.assertFalse(marker.exists())

        # Exit 2 BEFORE any launch: blank tool name
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--probe", "--require-tool", "   ", "--json"
        )
        self.assertEqual(rc, 2)
        self.assertFalse(marker.exists())

        # Exit 0: single target, returned uniquely, allowed by enabled_tools
        rc, out, err = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--probe", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 0, out + err)
        doc = json.loads(out)
        self.assertTrue(doc["tool_assertion"]["passed"])
        self.assertEqual(doc["tool_assertion"]["reason_code"], "ok")
        self.assertNotIn("tools/call", log.read_text(encoding="utf-8").splitlines())

        # Exit 1: tool_excluded
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--probe", "--require-tool", "write", "--json"
        )
        self.assertEqual(rc, 1)
        ta = json.loads(out)["tool_assertion"]
        self.assertFalse(ta["passed"])
        self.assertEqual(ta["reason_code"], "tool_excluded")
        self.assertEqual(ta["matched_field"], "mcp_servers.docs.enabled_tools")

        # Exit 1: tool_not_returned
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "extra", "--probe", "--require-tool", "missing_tool", "--json"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["tool_assertion"]["reason_code"], "tool_not_returned")

        # Exit 1: tool_duplicate
        _write_codex(self.root / ".codex" / "config.toml", {"dup": self._entry("duplicate", log)})
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "dup", "--probe", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["tool_assertion"]["reason_code"], "tool_duplicate")

        # Exit 1: tool_visibility_unknown (standalone custom file -> unsupported client filter)
        custom = self.root / "c.json"
        _write_json_servers(custom, {"docs": self._entry("both", log)})
        rc, out, _ = _run_cli(
            self.root, "doctor", "--file", str(custom), "--probe", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["tool_assertion"]["reason_code"], "tool_visibility_unknown")

        # Exit 1: probe_skipped (untrusted workspace .codex/config.toml)
        ws = self.root / "untrusted"
        _write_codex(ws / ".codex" / "config.toml", {"docs": self._entry("both", log)})
        rc, out, _ = _run_cli(
            self.root, "doctor", "--workspace-only", str(ws), "--client", "codex", "--server", "docs", "--probe", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["tool_assertion"]["reason_code"], "probe_skipped")

        # Exit 1: pagination_interrupted
        _write_codex(self.root / ".codex" / "config.toml", {"docs": self._entry("paged_fail", log)})
        rc, out, _ = _run_cli(
            self.root, "doctor", "--client", "codex", "--server", "docs", "--probe", "--require-tool", "read", "--json"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["tool_assertion"]["reason_code"], "pagination_interrupted")

        # Verify ZERO tools/call across all --require-tool executions
        self.assertNotIn("tools/call", log.read_text(encoding="utf-8").splitlines())

    def test_mcp_parity_and_secret_redaction(self):
        # Verify annotations unchanged
        self.assertTrue(TOOLS["explain_configs"]["annotations"]["readOnlyHint"])
        self.assertFalse(TOOLS["check_configs"]["annotations"]["readOnlyHint"])

        log = self.root / "mcp.log"
        marker = self.root / "mcp_marker.log"
        secret_sentinel = "sk-ant-remedy21-secret-999999"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {
                "docs": self._entry(
                    "both",
                    log,
                    marker,
                    excludeTools=["write"],
                    env={"API_TOKEN": secret_sentinel},
                )
            },
        )

        # CLI static --why-tool
        rc_cli, out_cli, err_cli = _run_cli(
            self.root,
            "doctor",
            "--client",
            "gemini-cli",
            "--server",
            "docs",
            "--why-tool",
            "write",
            "--json",
        )
        self.assertEqual(rc_cli, 0, out_cli + err_cli)
        self.assertNotIn(secret_sentinel, out_cli)
        self.assertFalse(marker.exists())
        cli_static_tq = json.loads(out_cli)["diagnoses"][0]["tool_query"]

        # MCP explain_configs(why_tool="write") -> pure static, identical conclusion, zero secrets!
        with patch.dict(os.environ, _clean_env(self.root), clear=True):
            sess = McpServeSession()
            self.addCleanup(sess.service.close)
            resp_static = sess.respond(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"},
                        "name": "explain_configs",
                        "arguments": {
                            "client": "gemini-cli",
                            "server": "docs",
                            "why_tool": "write",
                        },
                    },
                }
            )["result"]
            self.assertFalse(resp_static["isError"], resp_static)
            self.assertEqual(resp_static["resultType"], "complete")
            self.assertNotIn(secret_sentinel, json.dumps(resp_static))
            self.assertFalse(marker.exists())
            mcp_static_tq = resp_static["structuredContent"]["diagnoses"][0]["tool_query"]
            self.assertEqual(mcp_static_tq["verdict"], cli_static_tq["verdict"])
            self.assertEqual(mcp_static_tq["config_filter"], cli_static_tq["config_filter"])

            # MCP check_configs(probe=True, why_tool="write") -> matches CLI live --why-tool!
            resp_live = sess.respond(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"},
                        "name": "check_configs",
                        "arguments": {
                            "client": "gemini-cli",
                            "server": "docs",
                            "probe": True,
                            "why_tool": "write",
                        },
                    },
                }
            )["result"]
            self.assertFalse(resp_live["isError"], resp_live)
            self.assertNotIn(secret_sentinel, json.dumps(resp_live))
            mcp_live_tq = resp_live["structuredContent"]["diagnoses"][0]["tool_query"]
            self.assertEqual(mcp_live_tq["verdict"], "returned_and_excluded_by_config")
            self.assertEqual(
                mcp_live_tq["config_filter"]["matched_field"], "mcpServers.docs.excludeTools"
            )
            self.assertEqual(mcp_live_tq["config_filter"]["estimated_kept_count"], 1)

    def test_p1_03_gemini_includetools_param_signatures_and_codex_isolation(self):
        from mcp_remedy.dashboard_data import Dashboard
        from mcp_remedy.discovery import discover_configs

        # 1) Gemini includeTools=["write(path)"] allows 'write', excludes 'read', CI exits 0, zero tools/call
        log1 = self.root / "gem_sig.log"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {"docs": self._entry("both", log1, includeTools=["write(path)"])},
        )
        rc, out, err = _run_cli(
            self.root,
            "doctor",
            "--client",
            "gemini-cli",
            "--server",
            "docs",
            "--probe",
            "--why-tool",
            "write",
            "--require-tool",
            "write",
            "--json",
        )
        self.assertEqual(rc, 0, out + err)
        doc = json.loads(out)
        diag = doc["diagnoses"][0]
        self.assertEqual(diag["tool_visibility"]["estimated_kept_count"], 1)
        self.assertEqual(diag["tool_visibility"]["estimated_kept_tools"], ["write"])
        self.assertEqual(diag["tool_visibility"]["configured_not_returned"], [])
        self.assertEqual(diag["tool_query"]["verdict"], "returned_and_allowed_by_config")
        self.assertEqual(diag["tool_query"]["config_filter"]["decision"], "allowed")
        self.assertEqual(diag["tool_query"]["config_filter"]["reason"], "in_allowlist_param_pattern")
        self.assertEqual(diag["tool_query"]["config_filter"]["matched_entry"], "write(path)")
        self.assertTrue(doc["tool_assertion"]["passed"])
        self.assertEqual(doc["tool_assertion"]["reason_code"], "ok")
        self.assertNotIn("tools/call", log1.read_text(encoding="utf-8").splitlines())

        # MCP & Web parity on includeTools=["write(path)"]
        with patch.dict(os.environ, _clean_env(self.root), clear=True):
            sess = McpServeSession()
            self.addCleanup(sess.service.close)
            mcp_res = sess.respond(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"},
                        "name": "check_configs",
                        "arguments": {
                            "client": "gemini-cli",
                            "server": "docs",
                            "probe": True,
                            "why_tool": "write",
                        },
                    },
                }
            )["result"]
            self.assertFalse(mcp_res["isError"])
            mcp_d = mcp_res["structuredContent"]["diagnoses"][0]
            self.assertEqual(mcp_d["tool_visibility"]["estimated_kept_count"], 1)
            self.assertEqual(mcp_d["tool_query"]["verdict"], "returned_and_allowed_by_config")
            self.assertEqual(mcp_d["tool_query"]["config_filter"]["decision"], "allowed")

            db = Dashboard(
                lambda: discover_configs(
                    clients=["gemini-cli"], home=self.root, env=dict(os.environ)
                ),
                allow_probes=True,
            )
            self.addCleanup(db.close)
            db.probe(db.revision)
            web_wt = db.why_tool({"tool_name": "write"})
            web_d = web_wt["diagnoses"][0]
            self.assertEqual(web_d["tool_visibility"]["estimated_kept_count"], 1)
            self.assertEqual(web_d["tool_query"]["verdict"], "returned_and_allowed_by_config")
            self.assertEqual(web_d["tool_query"]["config_filter"]["decision"], "allowed")

        # 2) Non-prefix match: 'writer' MUST NOT match 'write(path)'
        log2 = self.root / "gem_writer.log"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {"docs": self._entry("writer_only", log2, includeTools=["write(path)"])},
        )
        rc2, out2, _ = _run_cli(
            self.root,
            "doctor",
            "--client",
            "gemini-cli",
            "--server",
            "docs",
            "--probe",
            "--require-tool",
            "writer",
            "--json",
        )
        self.assertEqual(rc2, 1)
        d2 = json.loads(out2)
        self.assertEqual(d2["diagnoses"][0]["tool_visibility"]["estimated_kept_count"], 0)
        self.assertEqual(d2["tool_assertion"]["reason_code"], "tool_excluded")

        # 3) Case sensitivity: 'Write(path)' MUST NOT match 'write'
        log3 = self.root / "gem_case.log"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {"docs": self._entry("both", log3, includeTools=["Write(path)"])},
        )
        rc3, out3, _ = _run_cli(
            self.root,
            "doctor",
            "--client",
            "gemini-cli",
            "--server",
            "docs",
            "--probe",
            "--why-tool",
            "write",
            "--require-tool",
            "write",
            "--json",
        )
        self.assertEqual(rc3, 1)
        d3 = json.loads(out3)
        self.assertEqual(d3["diagnoses"][0]["tool_visibility"]["estimated_kept_count"], 0)
        self.assertEqual(d3["diagnoses"][0]["tool_query"]["config_filter"]["case_hint"], "Write(path)")
        self.assertEqual(d3["tool_assertion"]["reason_code"], "tool_excluded")

        # 4) Explicit excludeTools overrides includeTools=["write(path)"]
        log4 = self.root / "gem_override.log"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {"docs": self._entry("both", log4, includeTools=["write(path)"], excludeTools=["write"])},
        )
        rc4, out4, _ = _run_cli(
            self.root,
            "doctor",
            "--client",
            "gemini-cli",
            "--server",
            "docs",
            "--probe",
            "--why-tool",
            "write",
            "--require-tool",
            "write",
            "--json",
        )
        self.assertEqual(rc4, 1)
        d4 = json.loads(out4)
        self.assertEqual(d4["diagnoses"][0]["tool_visibility"]["estimated_kept_count"], 0)
        self.assertEqual(
            d4["diagnoses"][0]["tool_query"]["config_filter"]["reason"],
            "excluded_overrides_allowlist",
        )
        self.assertEqual(d4["tool_assertion"]["reason_code"], "tool_excluded")

        # 5) Unreturned tool in includeTools=["write(path)"] when server only returns ['read']
        log5 = self.root / "gem_missing.log"
        _write_json_servers(
            self.root / ".gemini" / "settings.json",
            {"docs": self._entry("one", log5, includeTools=["write(path)"])},
        )
        rc5, out5, _ = _run_cli(
            self.root,
            "doctor",
            "--client",
            "gemini-cli",
            "--server",
            "docs",
            "--probe",
            "--why-tool",
            "write",
            "--require-tool",
            "write",
            "--json",
        )
        self.assertEqual(rc5, 1)
        d5 = json.loads(out5)
        self.assertEqual(d5["diagnoses"][0]["tool_visibility"]["configured_not_returned"], ["write(path)"])
        self.assertEqual(d5["tool_assertion"]["reason_code"], "tool_not_returned")

        # 6) Codex CLI control: enabled_tools=["write(path)"] MUST stay exact-match only (excluded!)
        log6 = self.root / "codex_sig.log"
        _write_codex(
            self.root / ".codex" / "config.toml",
            {"docs": self._entry("both", log6, enabled_tools=["write(path)"])},
        )
        rc6, out6, _ = _run_cli(
            self.root,
            "doctor",
            "--client",
            "codex",
            "--server",
            "docs",
            "--probe",
            "--why-tool",
            "write",
            "--require-tool",
            "write",
            "--json",
        )
        self.assertEqual(rc6, 1)
        d6 = json.loads(out6)
        self.assertEqual(d6["diagnoses"][0]["tool_visibility"]["estimated_kept_count"], 0)
        self.assertEqual(d6["tool_assertion"]["reason_code"], "tool_excluded")

    def test_p1_04_tools_list_requested_matches_actual_rpc_events(self):
        matrix = [
            ("bad_cap", 1, ["initialize"], False, "failed", False),
            ("no_cap", 1, ["initialize"], False, "not_applicable", True),
            ("empty", 1, ["initialize", "tools/list"], True, "complete_empty", True),
            ("timeout_tools", 1, ["initialize", "tools/list"], True, "timeout", False),
            ("paged_fail", 1, ["initialize", "tools/list", "tools/list"], True, "pagination_interrupted", False),
        ]
        for mode, exp_rc, exp_events, exp_sent, exp_state, exp_complete in matrix:
            with self.subTest(mode=mode):
                sub = self.root / f"rpc_{mode}"
                sub.mkdir()
                log = sub / "rpc.log"
                _write_codex(sub / ".codex" / "config.toml", {"docs": self._entry(mode, log)})
                extra = ["--timeout", "1.0"] if mode == "timeout_tools" else []
                rc, out, err = _run_cli(
                    sub,
                    "doctor",
                    "--client",
                    "codex",
                    "--server",
                    "docs",
                    "--probe",
                    "--explain",
                    "--why-tool",
                    "write",
                    "--require-tool",
                    "write",
                    *extra,
                    "--json",
                )
                self.assertEqual(rc, exp_rc, out + err)
                events = log.read_text(encoding="utf-8").splitlines()
                self.assertEqual(events, exp_events)
                diag = json.loads(out)["diagnoses"][0]
                vis = diag["tool_visibility"]
                self.assertEqual(vis["tools_list_requested"], exp_sent)
                self.assertEqual(vis["inventory_state"], exp_state)
                self.assertEqual(vis["inventory_complete"], exp_complete)
                # Negotiation stage stayed passed in all five cases!
                st_map = {s["stage"]: s["status"] for s in diag["stages"]}
                self.assertEqual(st_map["negotiation"], "passed")
                if mode == "bad_cap":
                    self.assertEqual(st_map["inventory"], "failed")

    def test_edge_d_pre_send_vs_post_send_timeout_stdio_and_http(self):
        """Regression for review6f6c5c0 D: tools_list_requested tracks actual transport send."""
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from mcp_remedy.handshake import StdioTransport, probe_server
        from mcp_remedy.http_transport import HTTPTransport
        from mcp_remedy.models import ServerSpec

        # --- 1) Real stdio subprocess: deadline expires BEFORE tools/list is enqueued ---
        stdio_srv = self.root / "stdio_presend.py"
        stdio_log = self.root / "stdio_presend.log"
        stdio_srv.write_text(
            r"""
import json, sys, time
from pathlib import Path
log = Path(sys.argv[1])
hang = sys.argv[2] == "hang"
for raw in sys.stdin:
    q = json.loads(raw)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(q["method"] + "\n")
    if "id" not in q:
        continue
    if q["method"] == "initialize":
        res = {
            "protocolVersion": "2025-11-25",
            "serverInfo": {"name": "fixture", "version": "1"},
            "capabilities": {"tools": {}},
        }
        print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": res}), flush=True)
    elif q["method"] == "tools/list":
        if hang:
            time.sleep(5.0)
        print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": {"tools": []}}), flush=True)
""",
            encoding="utf-8",
        )
        spec_pre = ServerSpec(
            name="demo",
            transport="stdio",
            command=sys.executable,
            args=["-I", str(stdio_srv), str(stdio_log), "fast"],
        )
        orig_stdio_send = StdioTransport.send

        def expire_before_tools(self_tr, msg):
            if msg["method"] == "tools/list":
                self_tr.deadline = time.monotonic() - 0.01
            return orig_stdio_send(self_tr, msg)

        with patch.object(StdioTransport, "send", expire_before_tools):
            out_pre = probe_server("codex", spec_pre, timeout=5.0)

        seen_pre = stdio_log.read_text(encoding="utf-8").splitlines()
        self.assertNotIn("tools/list", seen_pre)
        self.assertFalse(out_pre.tools_list_requested)
        self.assertEqual(out_pre.inventory_state, "timeout")
        self.assertEqual(out_pre.failure_kind, "inventory")
        self.assertEqual(out_pre.failed_method, "tools/list")

        # --- 2) Real stdio subprocess: tools/list IS sent, server hangs waiting for response ---
        stdio_hang_log = self.root / "stdio_hang.log"
        spec_post = ServerSpec(
            name="demo",
            transport="stdio",
            command=sys.executable,
            args=["-I", str(stdio_srv), str(stdio_hang_log), "hang"],
        )
        out_post = probe_server("codex", spec_post, timeout=0.8)
        seen_post = stdio_hang_log.read_text(encoding="utf-8").splitlines()
        self.assertIn("tools/list", seen_post)
        self.assertTrue(out_post.tools_list_requested)
        self.assertEqual(out_post.inventory_state, "timeout")

        # --- 3) Real loopback HTTP server: pre-send timeout vs post-send response timeout ---
        http_methods: list[str] = []
        hang_http = {"on": False}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                msg = json.loads(self.rfile.read(length).decode("utf-8"))
                http_methods.append(msg["method"])
                if "id" not in msg:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if msg["method"] == "initialize":
                    body = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {
                                "protocolVersion": "2025-11-25",
                                "serverInfo": {"name": "http-fix", "version": "1"},
                                "capabilities": {"tools": {}},
                            },
                        }
                    ).encode("utf-8")
                else:
                    if hang_http["on"]:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", "100")
                        self.end_headers()
                        time.sleep(1.5)
                        return
                    body = json.dumps(
                        {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": []}}
                    ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        http_spec = ServerSpec(
            name="http-demo",
            transport="http",
            url=f"http://127.0.0.1:{httpd.server_port}/mcp",
        )

        # HTTP pre-send timeout -> tools/list never hits server, tools_list_requested=False
        orig_http_send = HTTPTransport.send

        def expire_http_before_tools(self_tr, msg):
            if msg.get("method") == "tools/list":
                self_tr.deadline = time.monotonic() - 0.01
            return orig_http_send(self_tr, msg)

        with patch.object(HTTPTransport, "send", expire_http_before_tools):
            out_hpre = probe_server("codex", http_spec, timeout=5.0)
        self.assertNotIn("tools/list", http_methods)
        self.assertFalse(out_hpre.tools_list_requested)
        self.assertEqual(out_hpre.inventory_state, "timeout")

        # HTTP post-send timeout -> tools/list reaches server, tools_list_requested=True
        http_methods.clear()
        hang_http["on"] = True
        out_hpost = probe_server("codex", http_spec, timeout=0.6)
        self.assertIn("tools/list", http_methods)
        self.assertTrue(out_hpost.tools_list_requested)
        self.assertEqual(out_hpost.inventory_state, "timeout")


if __name__ == "__main__":
    unittest.main()
