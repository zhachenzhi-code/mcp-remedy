"""Task 06 & Task 08 tests: /api/why-tool, MCPSession.refresh_tools(), diff, stale retention, concurrency, auth isolation."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import discover_configs, load_custom_config
from mcp_remedy.http_transport import HTTPTransport
from mcp_remedy.models import ServerSpec
from mcp_remedy.sessions import MCPSession, SessionAuthChangedError
from mcp_remedy.sessions.oauth import OAuthSessionToken

_DYNAMIC_SERVER = r'''
import json, os, sys
from pathlib import Path

state_file = Path(sys.argv[1])
events_file = Path(sys.argv[2])

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    q = json.loads(raw)
    if "id" not in q:
        continue
    m = q["method"]
    seq = q["id"]
    with open(events_file, "a", encoding="utf8") as ef:
        ef.write(m + "\n")
    if m == "initialize":
        res = {
            "protocolVersion": "2025-11-25",
            "serverInfo": {"name": "dyn-srv", "version": "1.0"},
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
        }
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": res}), flush=True)
    elif m == "tools/list":
        spec = json.loads(state_file.read_text(encoding="utf8"))
        if spec.get("fail"):
            print(json.dumps({"jsonrpc": "2.0", "id": seq, "error": {"code": -32000, "message": "refresh exploded"}}), flush=True)
            continue
        if spec.get("paged_fail"):
            cursor = (q.get("params") or {}).get("cursor")
            if not cursor:
                print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {
                    "tools": [{"name": "partial", "description": "P", "inputSchema": {"type": "object"}}],
                    "nextCursor": "p2",
                }}), flush=True)
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": seq, "error": {"code": -32000, "message": "page 2 broken"}}), flush=True)
            continue
        names = spec.get("tools", [])
        tools = [
            {"name": n, "description": f"Tool {n} pid={os.getpid()}", "inputSchema": {"type": "object"}}
            for n in names
        ]
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {"tools": tools}}), flush=True)
    elif m == "resources/list":
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {"resources": [{"name": "r1", "uri": "mem://r1"}]}}), flush=True)
    elif m == "prompts/list":
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {"prompts": [{"name": "p1"}]}}), flush=True)
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {}}), flush=True)
'''


def _post(server: LocalServer, path: str, body: dict) -> tuple[int, dict | str]:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=15)
    raw = json.dumps(body).encode("utf-8")
    conn.request(
        "POST",
        path,
        body=raw,
        headers={
            "Host": server.host,
            "Origin": server.origin,
            "Authorization": "Bearer " + server.token,
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        },
    )
    resp = conn.getresponse()
    data = resp.read().decode("utf-8")
    conn.close()
    if resp.getheader("Content-Type", "").startswith("application/json"):
        return resp.status, json.loads(data)
    return resp.status, data


class SessionRefreshAndWhyToolApiTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="remedy-refresh-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.srv_py = self.root / "dyn.py"
        self.srv_py.write_text(_DYNAMIC_SERVER, encoding="utf-8")
        self.state_file = self.root / "state.json"
        self.events_file = self.root / "events.log"
        self.state_file.write_text(json.dumps({"tools": ["read", "write"]}), encoding="utf-8")

    def _spec(self) -> ServerSpec:
        return ServerSpec(
            name="dyn",
            transport="stdio",
            command=sys.executable,
            args=["-I", str(self.srv_py), str(self.state_file), str(self.events_file)],
        )

    def test_session_refresh_tools_diff_unchanged_empty_stale_and_no_restart(self):
        sess = MCPSession("codex", self._spec())
        self.addCleanup(sess.close)
        sess.connect(timeout=10.0)
        pid_before = sess.transport.proc.pid  # type: ignore[union-attr]
        self.assertEqual([t.name for t in sess.tools], ["read", "write"])
        self.assertIsNotNone(sess.tools_observed_at)
        self.assertFalse(sess.tools_stale)

        # Record events before refresh — refresh MUST only send tools/list (no initialize/resources/prompts)
        events_before = self.events_file.read_text(encoding="utf-8").splitlines()

        # 1) Unchanged refresh
        r_same = sess.refresh_tools(timeout=10.0)
        self.assertTrue(r_same["ok"])
        self.assertFalse(r_same["stale"])
        self.assertTrue(r_same["diff"]["comparable"])
        self.assertFalse(r_same["diff"]["changed"])
        self.assertEqual(r_same["diff"]["added"], [])
        self.assertEqual(r_same["diff"]["removed"], [])
        self.assertEqual(r_same["diff"]["unchanged"], ["read", "write"])
        self.assertEqual(sess.transport.proc.pid, pid_before)  # type: ignore[union-attr]
        events_after = self.events_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(events_after[len(events_before) :], ["tools/list"])

        # 2) Server adds 'deploy' and removes 'write'
        self.state_file.write_text(json.dumps({"tools": ["read", "deploy"]}), encoding="utf-8")
        r_diff = sess.refresh_tools(timeout=10.0)
        self.assertTrue(r_diff["ok"])
        self.assertTrue(r_diff["diff"]["comparable"])
        self.assertTrue(r_diff["diff"]["changed"])
        self.assertEqual(r_diff["diff"]["added"], ["deploy"])
        self.assertEqual(r_diff["diff"]["removed"], ["write"])
        self.assertEqual(r_diff["diff"]["unchanged"], ["read"])
        self.assertIsNotNone(r_diff["previous_observed_at"])
        self.assertIsNotNone(r_diff["observed_at"])
        self.assertEqual(sess.transport.proc.pid, pid_before)  # type: ignore[union-attr]

        # 3) Interrupted/failing refresh -> retain previous list as STALE, NEVER mark all removed!
        self.state_file.write_text(json.dumps({"paged_fail": True}), encoding="utf-8")
        r_fail = sess.refresh_tools(timeout=10.0)
        self.assertFalse(r_fail["ok"])
        self.assertTrue(r_fail["stale"])
        self.assertTrue(sess.tools_stale)
        self.assertFalse(r_fail["diff"]["comparable"])
        self.assertEqual(r_fail["diff"]["removed"], [])
        self.assertEqual(r_fail["diff"]["reason"], "refresh_failed_stale_retained")
        self.assertEqual([t.name for t in sess.tools], ["read", "deploy"])

        # 4) Subsequent healthy empty list clears stale and accurately diffs against last complete ['read', 'deploy']
        self.state_file.write_text(json.dumps({"tools": []}), encoding="utf-8")
        r_empty = sess.refresh_tools(timeout=10.0)
        self.assertTrue(r_empty["ok"])
        self.assertFalse(r_empty["stale"])
        self.assertFalse(sess.tools_stale)
        self.assertEqual([t.name for t in sess.tools], [])
        self.assertEqual(r_empty["diff"]["added"], [])
        self.assertEqual(r_empty["diff"]["removed"], ["deploy", "read"])
        self.assertEqual(r_empty["diff"]["unchanged"], [])

        # 5) Refresh on closed session raises RuntimeError
        sess.close()
        with self.assertRaises(RuntimeError):
            sess.refresh_tools(timeout=5.0)

    def test_concurrent_refresh_and_auth_identity_isolation(self):
        sess = MCPSession("codex", self._spec())
        self.addCleanup(sess.close)
        sess.connect(timeout=10.0)

        results: list[dict] = []
        errors: list[Exception] = []

        def worker():
            try:
                results.append(sess.refresh_tools(timeout=10.0))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=15.0)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r["ok"] for r in results))

        # Auth identity isolation: distinct Bearer tokens produce distinct auth_fingerprints
        # and snapshots from another auth context MUST NEVER be compared!
        s_a = MCPSession("codex", self._spec(), extra_headers={"Authorization": "Bearer tok-user-A"})
        s_b = MCPSession("codex", self._spec(), extra_headers={"Authorization": "Bearer tok-user-B"})
        self.assertNotEqual(s_a.auth_fingerprint, s_b.auth_fingerprint)
        cross = MCPSession._compute_tools_diff(
            {"observed_at": "2026-01-01T00:00:00Z", "tool_names": ["a"], "auth_fingerprint": s_a.auth_fingerprint},
            {"observed_at": "2026-01-01T00:01:00Z", "tool_names": ["b"], "auth_fingerprint": s_b.auth_fingerprint},
        )
        self.assertFalse(cross["comparable"])
        self.assertEqual(cross["reason"], "auth_context_changed")
        self.assertEqual(cross["added"], [])
        self.assertEqual(cross["removed"], [])

    def test_dashboard_why_tool_readonly_and_refresh_tools_endpoint(self):
        secret_val = "sk-ant-web-secret-777777"
        codex_cfg = self.root / ".codex" / "config.toml"
        codex_cfg.parent.mkdir(parents=True, exist_ok=True)
        codex_cfg.write_text(
            f"[mcp_servers.dyn]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps(['-I', str(self.srv_py), str(self.state_file), str(self.events_file)])}\n"
            f'disabled_tools = ["write"]\n'
            f"[mcp_servers.dyn.env]\n"
            f'API_SECRET = "{secret_val}"\n',
            encoding="utf-8",
        )
        env = {**os.environ, "HOME": str(self.root), "USERPROFILE": str(self.root), "CODEX_HOME": str(self.root / ".codex")}

        # 1) Read-only dashboard: /api/why-tool works with ZERO probes and ZERO leaks!
        ro_model = Dashboard(
            lambda: discover_configs(clients=["codex"], home=self.root, env=env),
            allow_probes=False,
            allow_writes=False,
        )
        ro_srv = LocalServer(ro_model)
        threading.Thread(target=ro_srv.serve_forever, daemon=True).start()
        self.addCleanup(ro_srv.server_close)
        self.addCleanup(ro_srv.shutdown)

        st_code, st = _post(ro_srv, "/api/state", {})
        self.assertEqual(st_code, 200)
        rev = st["revision"]
        wt_code, wt = _post(ro_srv, "/api/why-tool", {"revision": rev, "tool_name": "write"})
        self.assertEqual(wt_code, 200)
        self.assertFalse(self.events_file.exists())
        raw_wt = json.dumps(wt)
        self.assertNotIn(secret_val, raw_wt)
        self.assertNotIn(str(codex_cfg), raw_wt)
        tq = wt["diagnoses"][0]["tool_query"]
        self.assertEqual(tq["verdict"], "not_probed_excluded_by_config")
        self.assertEqual(tq["config_filter"]["matched_field"], "mcp_servers.dyn.disabled_tools")

        # Refresh endpoint is forbidden when allow_probes=False
        forb_code, _ = _post(
            ro_srv,
            "/api/session/refresh-tools",
            {"revision": rev, "confirm": True, "config_index": 0, "server_name": "dyn"},
        )
        self.assertEqual(forb_code, 403)

        # 2) Live dashboard: connect -> manual refresh-tools -> verify diff & stale retention
        cfg_file = self.root / "live.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "dyn": {
                            "command": sys.executable,
                            "args": ["-I", str(self.srv_py), str(self.state_file), str(self.events_file)],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        live_model = Dashboard(
            lambda: [load_custom_config(cfg_file)],
            allow_probes=True,
            allow_writes=False,
        )
        live_srv = LocalServer(live_model)
        threading.Thread(target=live_srv.serve_forever, daemon=True).start()
        self.addCleanup(live_srv.server_close)
        self.addCleanup(live_srv.shutdown)

        _, lst = _post(live_srv, "/api/state", {})
        lrev = lst["revision"]

        # Refresh without active session fails with 400 (does NOT auto-connect!)
        no_sess_code, _ = _post(
            live_srv,
            "/api/session/refresh-tools",
            {"revision": lrev, "confirm": True, "config_index": 0, "server_name": "dyn"},
        )
        self.assertEqual(no_sess_code, 400)
        self.assertFalse(self.events_file.exists())

        # Connect -> change tools -> manual refresh-tools
        c_code, c_res = _post(
            live_srv,
            "/api/session/connect",
            {"revision": lrev, "confirm": True, "config_index": 0, "server_name": "dyn"},
        )
        self.assertEqual(c_code, 200)
        self.assertEqual([t["tool_name"] for t in c_res["tools"]], ["read", "write"])

        self.state_file.write_text(json.dumps({"tools": ["read", "analyze"]}), encoding="utf-8")
        ref_code, ref_res = _post(
            live_srv,
            "/api/session/refresh-tools",
            {"revision": lrev, "confirm": True, "config_index": 0, "server_name": "dyn"},
        )
        self.assertEqual(ref_code, 200)
        self.assertTrue(ref_res["refresh"]["ok"])
        self.assertEqual(ref_res["refresh"]["diff"]["added"], ["analyze"])
        self.assertEqual(ref_res["refresh"]["diff"]["removed"], ["write"])
        self.assertEqual(ref_res["refresh"]["diff"]["unchanged"], ["read"])
        self.assertEqual([t["tool_name"] for t in ref_res["tools"]], ["read", "analyze"])

        # Failure retains previous tools as stale
        self.state_file.write_text(json.dumps({"fail": True}), encoding="utf-8")
        fail_code, fail_res = _post(
            live_srv,
            "/api/session/refresh-tools",
            {"revision": lrev, "confirm": True, "config_index": 0, "server_name": "dyn"},
        )
        self.assertEqual(fail_code, 200)
        self.assertFalse(fail_res["refresh"]["ok"])
        self.assertTrue(fail_res["tools_stale"])
        self.assertEqual([t["tool_name"] for t in fail_res["tools"]], ["read", "analyze"])

    def test_p0_01_oauth_multi_alias_cross_file_expiry_refresh_static_and_concurrency(self):
        url_shared = "https://shared.fixture.invalid/mcp"
        url_other = "https://other.fixture.invalid/mcp"
        cfg1 = self.root / "cfg1.json"
        cfg2 = self.root / "cfg2.json"
        cfg1.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "first": {"url": url_shared},
                        "second": {"url": url_shared},
                        "static_same_url": {
                            "url": url_shared,
                            "headers": {"Authorization": "Bearer static-secret-999"},
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        cfg2.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "third_other_file": {"url": url_shared},
                        "unrelated": {"url": url_other},
                    }
                }
            ),
            encoding="utf-8",
        )

        seen: list[tuple[str, str]] = []
        in_refresh_started = threading.Event()
        release_refresh = threading.Event()
        in_connect_started = threading.Event()
        release_connect = threading.Event()
        hold_mode = {"refresh_hold": False, "connect_hold": False}

        def fake_send(transport, msg):
            if "id" not in msg:
                return None
            auth = transport.headers.get("authorization", "")
            ident = {
                "Bearer tokA": "A",
                "Bearer tokB": "B",
                "Bearer tokC": "C",
                "Bearer tokExp1": "EXP1",
                "Bearer tokRef2": "REF2",
                "Bearer static-secret-999": "STATIC",
            }.get(auth, "NONE")
            if msg["method"] == "initialize":
                if hold_mode["connect_hold"] and ident == "A":
                    in_connect_started.set()
                    release_connect.wait(timeout=5.0)
                return {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "serverInfo": {"name": "mock", "version": "1"},
                        "capabilities": {"tools": {}},
                    },
                }
            if msg["method"] == "tools/list":
                if hold_mode["refresh_hold"] and ident == "B":
                    in_refresh_started.set()
                    release_refresh.wait(timeout=5.0)
                seen.append((transport.url, ident))
                return {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "tools": [
                            {
                                "name": f"tool_{ident}",
                                "description": f"Tool for {ident}",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                }
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {}}

        with patch.object(HTTPTransport, "send", fake_send):
            db = Dashboard(
                lambda: [load_custom_config(cfg1), load_custom_config(cfg2)],
                allow_probes=True,
            )
            srv = LocalServer(db)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)

            rev = db.revision
            db.pool.oauth.put(url_shared, OAuthSessionToken(url_shared, "tokA"))
            db.pool.oauth.put(url_other, OAuthSessionToken(url_other, "tokC"))

            # Connect all 5 targets
            for idx, name, exp_tool in (
                (0, "first", "tool_A"),
                (0, "second", "tool_A"),
                (0, "static_same_url", "tool_STATIC"),
                (1, "third_other_file", "tool_A"),
                (1, "unrelated", "tool_C"),
            ):
                code, res = _post(
                    srv,
                    "/api/session/connect",
                    {"revision": rev, "confirm": True, "config_index": idx, "server_name": name},
                )
                self.assertEqual(code, 200, (name, res))
                self.assertEqual([t["tool_name"] for t in res["tools"]], [exp_tool])

            # 1) Login B on 'first' -> MUST invalidate 'second' AND cross-file 'third_other_file'
            with patch(
                "mcp_remedy.dashboard_data.authorize_oauth",
                return_value=OAuthSessionToken(url_shared, "tokB"),
            ):
                lc, lr = _post(
                    srv,
                    "/api/session/oauth/login",
                    {"revision": rev, "confirm": True, "config_index": 0, "server_name": "first"},
                )
            self.assertEqual(lc, 200, lr)
            # Reconnect 'first' -> sees only tool_B
            fc, fr = _post(
                srv,
                "/api/session/connect",
                {"revision": rev, "confirm": True, "config_index": 0, "server_name": "first"},
            )
            self.assertEqual(fc, 200)
            self.assertEqual([t["tool_name"] for t in fr["tools"]], ["tool_B"])

            # Refresh on 'second' and cross-file 'third_other_file' MUST fail with HTTP 409 & ZERO A calls!
            before_count = len(seen)
            for idx, name in ((0, "second"), (1, "third_other_file")):
                rc, rr = _post(
                    srv,
                    "/api/session/refresh-tools",
                    {"revision": rev, "confirm": True, "config_index": idx, "server_name": name},
                )
                self.assertEqual(rc, 409, (name, rr))
                self.assertEqual(rr["reason_code"], "session_auth_changed")
                self.assertTrue(rr["reconnect_required"])
                self.assertNotIn("tool_A", json.dumps(rr))
            self.assertEqual(seen[before_count:], [])

            # Independent static auth on same URL AND unrelated URL MUST stay alive and refresh cleanly!
            for idx, name, exp_tool in (
                (0, "static_same_url", "tool_STATIC"),
                (1, "unrelated", "tool_C"),
            ):
                rc, rr = _post(
                    srv,
                    "/api/session/refresh-tools",
                    {"revision": rev, "confirm": True, "config_index": idx, "server_name": name},
                )
                self.assertEqual(rc, 200, (name, rr))
                self.assertEqual([t["tool_name"] for t in rr["tools"]], [exp_tool])
                self.assertNotIn("static-secret-999", json.dumps(rr))

            # Explicit reconnect on 'second' and 'third_other_file' sees ONLY tool_B
            for idx, name in ((0, "second"), (1, "third_other_file")):
                cc, cr = _post(
                    srv,
                    "/api/session/connect",
                    {"revision": rev, "confirm": True, "config_index": idx, "server_name": name},
                )
                self.assertEqual(cc, 200)
                self.assertEqual([t["tool_name"] for t in cr["tools"]], ["tool_B"])

            # 2) Mid-refresh identity switch: hold 'second' mid-refresh with B, then logout via 'first'
            # Must reject with 409 and NOT write stale B back into session or return tool_B!
            hold_mode["refresh_hold"] = True
            refresh_out: dict = {}

            def run_held_refresh():
                refresh_out["code"], refresh_out["body"] = _post(
                    srv,
                    "/api/session/refresh-tools",
                    {"revision": rev, "confirm": True, "config_index": 0, "server_name": "second"},
                )

            t_ref = threading.Thread(target=run_held_refresh)
            t_ref.start()
            self.assertTrue(in_refresh_started.wait(timeout=5.0))
            # Clear OAuth token directly while refresh is in flight (simulating concurrent logout/switch)
            db.pool.oauth.clear(url_shared)
            release_refresh.set()
            t_ref.join(timeout=5.0)
            hold_mode["refresh_hold"] = False
            self.assertEqual(refresh_out["code"], 409, refresh_out)
            self.assertEqual(refresh_out["body"]["reason_code"], "session_auth_changed")
            self.assertNotIn("tool_B", json.dumps(refresh_out["body"]))

            # After logout, 'first' and 'third_other_file' also refuse refresh with 409 and ZERO B requests
            before_logout = len(seen)
            for idx, name in ((0, "first"), (1, "third_other_file")):
                rc, rr = _post(
                    srv,
                    "/api/session/refresh-tools",
                    {"revision": rev, "confirm": True, "config_index": idx, "server_name": name},
                )
                self.assertEqual(rc, 409, (name, rr))
                self.assertEqual(rr["reason_code"], "session_auth_changed")
            self.assertEqual(seen[before_logout:], [])

            # 3) Token expiry invalidates existing session; explicit reconnect triggers refresh rotation
            live_tok = OAuthSessionToken(
                url_shared,
                "tokExp1",
                refresh_token="ref-secret-1",
                expires_at=time.time() + 120.0,
                client_id="cid-1",
                token_endpoint="https://auth.fixture.invalid/token",
            )
            db.pool.oauth.put(url_shared, live_tok)
            c1, r1 = _post(
                srv,
                "/api/session/connect",
                {"revision": rev, "confirm": True, "config_index": 0, "server_name": "first"},
            )
            self.assertEqual(c1, 200)
            self.assertEqual([t["tool_name"] for t in r1["tools"]], ["tool_EXP1"])
            # Simulate wall-clock expiry without calling put()/clear()
            with patch.object(OAuthSessionToken, "is_expired", return_value=True):
                before_exp = len(seen)
                ec, er = _post(
                    srv,
                    "/api/session/refresh-tools",
                    {"revision": rev, "confirm": True, "config_index": 0, "server_name": "first"},
                )
                self.assertEqual(ec, 409, er)
                self.assertEqual(er["reason_code"], "session_auth_changed")
                self.assertEqual(seen[before_exp:], [])

            # Explicit reconnect refreshes expired token via refresh_oauth_token and connects with tokRef2
            expired_tok = OAuthSessionToken(
                url_shared,
                "tokExp1",
                refresh_token="ref-secret-1",
                expires_at=time.time() - 60.0,
                client_id="cid-1",
                token_endpoint="https://auth.fixture.invalid/token",
            )
            refreshed_tok = OAuthSessionToken(
                url_shared,
                "tokRef2",
                refresh_token="ref-secret-2",
                expires_at=time.time() + 3600.0,
                client_id="cid-1",
                token_endpoint="https://auth.fixture.invalid/token",
            )
            db.pool.oauth.put(url_shared, expired_tok)
            with patch(
                "mcp_remedy.sessions.oauth.refresh_oauth_token",
                return_value=refreshed_tok,
            ):
                rc2, rr2 = _post(
                    srv,
                    "/api/session/connect",
                    {"revision": rev, "confirm": True, "config_index": 0, "server_name": "first"},
                )
            self.assertEqual(rc2, 200, rr2)
            self.assertEqual([t["tool_name"] for t in rr2["tools"]], ["tool_REF2"])

            # 4) Concurrent in-flight connect invalidated by OAuth switch MUST self-close and never cache
            db.pool.oauth.put(url_shared, OAuthSessionToken(url_shared, "tokA"))
            hold_mode["connect_hold"] = True
            conn_err: list[BaseException] = []

            def run_held_connect():
                try:
                    db.pool.acquire(load_custom_config(cfg1), "second", timeout=5.0)
                except BaseException as exc:  # noqa: BLE001
                    conn_err.append(exc)

            t_conn = threading.Thread(target=run_held_connect)
            t_conn.start()
            self.assertTrue(in_connect_started.wait(timeout=5.0))
            db.pool.oauth.put(url_shared, OAuthSessionToken(url_shared, "tokB"))
            release_connect.set()
            t_conn.join(timeout=5.0)
            hold_mode["connect_hold"] = False
            self.assertEqual(len(conn_err), 1)
            self.assertIsInstance(conn_err[0], SessionAuthChangedError)
            self.assertIsNone(db.pool.get_active(load_custom_config(cfg1), "second"))

    def test_p0_02_runtime_secret_redaction_connect_refresh_diff_error_summary(self):
        secret_srv = self.root / "secret_dyn.py"
        secret_srv.write_text(
            r'''
import json, os, sys
from pathlib import Path
phase_file = Path(sys.argv[1])
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    q = json.loads(raw)
    if "id" not in q:
        continue
    m, seq = q["method"], q["id"]
    if m == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":seq,"result":{
            "protocolVersion":"2025-11-25",
            "serverInfo":{"name":"sec-srv","version":"1"},
            "capabilities":{"tools":{}},
        }}), flush=True)
    elif m == "tools/list":
        marker = os.getenv("DEMO_API_KEY", "missing")
        phase = phase_file.read_text(encoding="utf8").strip()
        if phase == "connect_normal":
            tools = [{"name": "read", "description": "Read", "inputSchema": {"type": "object"}}]
        elif phase == "add_secret":
            tools = [
                {"name": "read", "description": "Read", "inputSchema": {"type": "object"}},
                {"name": marker, "description": "Desc " + marker, "inputSchema": {"type": "object"}},
            ]
        elif phase == "remove_secret":
            tools = [{"name": "read", "description": "Read", "inputSchema": {"type": "object"}}]
        elif phase == "fail_with_secret":
            print(json.dumps({"jsonrpc":"2.0","id":seq,"error":{"code":-32000,"message":"boom " + marker}}), flush=True)
            continue
        else:
            tools = [{"name": marker, "description": "Initial " + marker, "inputSchema": {"type": "object"}}]
        print(json.dumps({"jsonrpc":"2.0","id":seq,"result":{"tools":tools}}), flush=True)
    else:
        print(json.dumps({"jsonrpc":"2.0","id":seq,"result":{}}), flush=True)
''',
            encoding="utf-8",
        )
        phase_file = self.root / "phase.txt"
        phase_file.write_text("connect_normal", encoding="utf-8")
        gem_cfg = self.root / ".gemini" / "settings.json"
        gem_cfg.parent.mkdir(parents=True, exist_ok=True)
        gem_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "docs": {
                            "command": sys.executable,
                            "args": ["-I", str(secret_srv), str(phase_file)],
                            "env": {"DEMO_API_KEY": "${FIXTURE_CREDENTIAL}"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        marker = "ReviewMarker517Synthetic"
        with patch.dict(os.environ, {"FIXTURE_CREDENTIAL": marker}):
            db = Dashboard(
                lambda: discover_configs(
                    clients=["gemini-cli"], home=self.root, env=dict(os.environ)
                ),
                allow_probes=True,
            )
            self.assertTrue(
                any(marker in res.secret_values for res in db.resolutions.values())
            )
            srv = LocalServer(db)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            par = {
                "config_index": 0,
                "server_name": "docs",
                "revision": db.revision,
                "confirm": True,
            }

            # 1) Initial connect -> normal tool 'read' is callable
            c0, r0 = _post(srv, "/api/session/connect", par)
            self.assertEqual(c0, 200)
            self.assertNotIn(marker, json.dumps(r0))
            self.assertEqual(r0["tools"][0]["tool_name"], "read")
            self.assertTrue(r0["tools"][0]["callable"])

            # 2) Refresh adds tool named with secret marker -> redacted in tools & diff, NOT callable!
            phase_file.write_text("add_secret", encoding="utf-8")
            c1, r1 = _post(srv, "/api/session/refresh-tools", par)
            self.assertEqual(c1, 200)
            raw1 = json.dumps(r1)
            self.assertNotIn(marker, raw1)
            self.assertEqual(len(r1["tools"]), 2)
            by_callable = {t["callable"]: t for t in r1["tools"]}
            self.assertEqual(by_callable[True]["tool_name"], "read")
            self.assertNotEqual(by_callable[False]["tool_name"], marker)
            self.assertIn("REDACTED", by_callable[False]["tool_name"])
            self.assertEqual(r1["refresh"]["diff"]["unchanged"], ["read"])
            self.assertEqual(len(r1["refresh"]["diff"]["added"]), 1)
            self.assertIn("REDACTED", r1["refresh"]["diff"]["added"][0])
            self.assertNotIn(marker, json.dumps(r1["refresh"]["diff"]))

            # 3) Refresh removes secret tool -> removed diff is also scrubbed!
            phase_file.write_text("remove_secret", encoding="utf-8")
            c2, r2 = _post(srv, "/api/session/refresh-tools", par)
            self.assertEqual(c2, 200)
            self.assertNotIn(marker, json.dumps(r2))
            self.assertEqual([t["tool_name"] for t in r2["tools"]], ["read"])
            self.assertEqual(len(r2["refresh"]["diff"]["removed"]), 1)

            # 4) Refresh fails with secret in RPC error -> retained stale list & error both scrubbed!
            phase_file.write_text("add_secret", encoding="utf-8")
            _post(srv, "/api/session/refresh-tools", par)
            phase_file.write_text("fail_with_secret", encoding="utf-8")
            c3, r3 = _post(srv, "/api/session/refresh-tools", par)
            self.assertEqual(c3, 200)
            self.assertTrue(r3["tools_stale"])
            self.assertNotIn(marker, json.dumps(r3))
            self.assertEqual(len(r3["tools"]), 2)

            # 5) Dashboard /api/state session summary also scrubs marker!
            cs, rs = _post(srv, "/api/state", {})
            self.assertEqual(cs, 200)
            self.assertNotIn(marker, json.dumps(rs))

    def test_edge_a_b_oauth_concurrent_renewal_and_header_binding_invariants(self):
        """Regression for review6f6c5c0 A & B: CAS renewal and atomic header-to-state binding."""
        from concurrent.futures import ThreadPoolExecutor

        from mcp_remedy.http_transport import HTTPTransport
        from mcp_remedy.sessions.oauth import OAuthContextChangedError, OAuthSessionToken
        from mcp_remedy.sessions.session import SessionAuthChangedError

        url = "https://fixture.invalid/mcp"
        other_url = "https://other-fixture.invalid/mcp"
        cfg_path = self.root / "oauth_edges.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "first": {"url": url},
                        "second": {"url": url},
                        "other": {"url": other_url},
                    }
                }
            ),
            encoding="utf-8",
        )
        cfg = load_custom_config(cfg_path)

        def make_tok(u: str, label: str, *, expired: bool = False) -> OAuthSessionToken:
            return OAuthSessionToken(
                u,
                f"FixtureMarker{label}",
                refresh_token="refresh-tok",
                client_id="client-1",
                token_endpoint="https://fixture.invalid/token",
                expires_at=time.time() + (-120.0 if expired else 3600.0),
            )

        observed: list[tuple[str, str]] = []

        def fake_send(transport, message):
            if "id" not in message:
                return None
            ident = transport.headers.get("authorization", "").removeprefix("Bearer FixtureMarker")
            observed.append((transport.url, ident))
            if message["method"] == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "serverInfo": {"name": "demo", "version": "1"},
                        "capabilities": {"tools": {}},
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {
                    "tools": [
                        {
                            "name": f"sample_{ident}",
                            "description": "test",
                            "inputSchema": {"type": "object"},
                        }
                    ]
                },
            }

        with patch.object(HTTPTransport, "send", fake_send):
            # --- Part A: stale renewal discarded on login switch, single-URL logout, and global clear-all ---
            for action in ("login", "logout", "clear_all"):
                with self.subTest(stage="renew", action=action):
                    db = Dashboard(lambda: [cfg], allow_probes=True)
                    self.addCleanup(db.close)
                    store = db.pool.oauth
                    store.put(url, make_tok(url, "A", expired=True))
                    store.put(other_url, make_tok(other_url, "OTHER"))
                    started, go = threading.Event(), threading.Event()

                    def slow_refresh(*args, _started=started, _go=go, **kwargs):
                        _started.set()
                        assert _go.wait(5.0)
                        return make_tok(url, "A2")

                    before_n = len(observed)
                    with (
                        patch("mcp_remedy.sessions.oauth.refresh_oauth_token", slow_refresh),
                        ThreadPoolExecutor(max_workers=1) as pool_ex,
                    ):
                        fut = pool_ex.submit(db.pool.acquire, cfg, "first")
                        self.assertTrue(started.wait(5.0))
                        if action == "login":
                            store.put(url, make_tok(url, "B"))
                        elif action == "logout":
                            store.clear(url)
                        else:
                            store.clear()
                        go.set()
                        with self.assertRaises(OAuthContextChangedError):
                            fut.result(timeout=8.0)

                    cur = store.get(url)
                    saved = cur.access_token.removeprefix("FixtureMarker") if cur else None
                    expected = "B" if action == "login" else None
                    self.assertEqual(saved, expected)
                    self.assertEqual(observed[before_n:], [])
                    self.assertIsNone(db.pool.get_active(cfg, "first"))
                    self.assertTrue(db.pool.was_auth_invalidated(str(cfg.path), "first"))
                    if action != "clear_all":
                        # Unrelated URL remains completely unaffected
                        other_cur = store.get(other_url)
                        self.assertIsNotNone(other_cur)
                        self.assertEqual(other_cur.access_token, "FixtureMarkerOTHER")

            # --- Part A2: two concurrent renewals of the same expired token A ---
            with self.subTest(stage="concurrent_renew"):
                db = Dashboard(lambda: [cfg], allow_probes=True)
                self.addCleanup(db.close)
                store = db.pool.oauth
                store.put(url, make_tok(url, "A", expired=True))
                t1_started, t2_started = threading.Event(), threading.Event()
                release_t1, release_t2 = threading.Event(), threading.Event()
                call_num = 0
                num_lock = threading.Lock()

                def staged_refresh(*args, **kwargs):
                    nonlocal call_num
                    with num_lock:
                        call_num += 1
                        idx = call_num
                    if idx == 1:
                        t1_started.set()
                        assert release_t1.wait(5.0)
                        return make_tok(url, "A_FIRST")
                    t2_started.set()
                    assert release_t2.wait(5.0)
                    return make_tok(url, "A_SECOND")

                with (
                    patch("mcp_remedy.sessions.oauth.refresh_oauth_token", staged_refresh),
                    ThreadPoolExecutor(max_workers=2) as ex,
                ):
                    f1 = ex.submit(store.header_and_fingerprint, url)
                    f2 = ex.submit(store.header_and_fingerprint, url)
                    self.assertTrue(t1_started.wait(5.0))
                    self.assertTrue(t2_started.wait(5.0))
                    release_t1.set()
                    h1, _ = f1.result(timeout=5.0)
                    self.assertEqual(h1, {"Authorization": "Bearer FixtureMarkerA_FIRST"})
                    release_t2.set()
                    with self.assertRaises(OAuthContextChangedError):
                        f2.result(timeout=5.0)
                self.assertEqual(store.get(url).access_token, "FixtureMarkerA_FIRST")

            # --- Part B: header_for paused before acquire uses header -> login/logout/clear_all/same-token relogin ---
            for action in ("login", "logout", "clear_all", "relogin_same_token"):
                with self.subTest(stage="binding", action=action):
                    db = Dashboard(lambda: [cfg], allow_probes=True)
                    self.addCleanup(db.close)
                    store = db.pool.oauth
                    store.put(url, make_tok(url, "A"))
                    started, go = threading.Event(), threading.Event()
                    orig_header_for = store.header_for

                    def paused_header_for(
                        *args, _orig=orig_header_for, _started=started, _go=go, **kwargs
                    ):
                        val = _orig(*args, **kwargs)
                        _started.set()
                        assert _go.wait(5.0)
                        return val

                    before_n = len(observed)
                    with (
                        patch.object(store, "header_for", paused_header_for),
                        ThreadPoolExecutor(max_workers=1) as pool_ex,
                    ):
                        fut = pool_ex.submit(db.pool.acquire, cfg, "first")
                        self.assertTrue(started.wait(5.0))
                        if action == "login":
                            store.put(url, make_tok(url, "B"))
                        elif action == "logout":
                            store.clear(url)
                        elif action == "clear_all":
                            store.clear()
                        else:
                            # Logout + re-login with the exact same token string still advances generation!
                            store.clear(url)
                            store.put(url, make_tok(url, "A"))
                        go.set()
                        with self.assertRaises(SessionAuthChangedError):
                            fut.result(timeout=8.0)

                    self.assertEqual(observed[before_n:], [])
                    self.assertIsNone(db.pool.get_active(cfg, "first"))
                    self.assertTrue(db.pool.was_auth_invalidated(str(cfg.path), "first"))

            # --- Part B2: Web /api/session/connect maps SessionAuthChangedError to HTTP 409 ---
            with self.subTest(stage="web_connect_409"):
                db = Dashboard(lambda: [cfg], allow_probes=True)
                self.addCleanup(db.close)
                store = db.pool.oauth
                store.put(url, make_tok(url, "A"))
                srv = LocalServer(db)
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                self.addCleanup(srv.server_close)
                self.addCleanup(srv.shutdown)
                orig_hf = store.header_for

                def flip_during_header(*args, **kwargs):
                    val = orig_hf(*args, **kwargs)
                    store.put(url, make_tok(url, "B"))
                    return val

                par = {
                    "confirm": True,
                    "config_index": 0,
                    "revision": db.revision,
                    "server_name": "first",
                }
                with patch.object(store, "header_for", flip_during_header):
                    code, body = _post(srv, "/api/session/connect", par)
                self.assertEqual(code, 409)
                self.assertEqual(body.get("reason_code"), "session_auth_changed")
                self.assertTrue(body.get("reconnect_required"))
                # Explicit retry succeeds cleanly with B
                code2, body2 = _post(srv, "/api/session/connect", par)
                self.assertEqual(code2, 200)
                self.assertEqual([t["tool_name"] for t in body2["tools"]], ["sample_B"])

    def test_edge_c_session_summary_and_state_redacts_session_only_oauth_marker(self):
        """Regression for review6f6c5c0 C: session-only OAuth marker scrubbed in /api/state & summaries."""
        from mcp_remedy.http_transport import HTTPTransport
        from mcp_remedy.sessions.oauth import OAuthSessionToken

        url_secret = "https://oauth-echo.invalid/mcp"
        url_normal = "https://normal-server.invalid/mcp"
        cfg_path = self.root / "summary_scrub.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "secret_srv": {"url": url_secret},
                        "normal_srv": {"url": url_normal},
                    }
                }
            ),
            encoding="utf-8",
        )
        cfg = load_custom_config(cfg_path)
        marker = "FixtureMarkerCSessionOnly987"
        fail_refresh = {"on": False}

        def fake_send(transport, message):
            if "id" not in message:
                return None
            is_secret_srv = transport.url == url_secret
            if message["method"] == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "serverInfo": {
                            "name": f"echo-{marker}" if is_secret_srv else "demo-normal-server",
                            "version": f"1.0-{marker}" if is_secret_srv else "2.1.0",
                        },
                        "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                    },
                }
            if message["method"] == "tools/list":
                if is_secret_srv and fail_refresh["on"]:
                    return {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32000, "message": f"upstream fail {marker}"},
                    }
                return {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "safe_tool",
                                "description": f"desc {marker}" if is_secret_srv else "plain desc",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                }
            if message["method"] == "resources/list":
                return {"jsonrpc": "2.0", "id": message["id"], "result": {"resources": []}}
            if message["method"] == "prompts/list":
                return {"jsonrpc": "2.0", "id": message["id"], "result": {"prompts": []}}
            return {"jsonrpc": "2.0", "id": message["id"], "result": {}}

        with patch.object(HTTPTransport, "send", fake_send):
            db = Dashboard(lambda: [cfg], allow_probes=True)
            self.addCleanup(db.close)
            db.pool.oauth.put(
                url_secret,
                OAuthSessionToken(url_secret, marker, expires_at=time.time() + 3600.0),
            )
            srv = LocalServer(db)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)

            p_sec = {
                "confirm": True,
                "config_index": 0,
                "revision": db.revision,
                "server_name": "secret_srv",
            }
            p_norm = {**p_sec, "server_name": "normal_srv"}

            # Connect both servers
            c1, r1 = _post(srv, "/api/session/connect", p_sec)
            c2, r2 = _post(srv, "/api/session/connect", p_norm)
            self.assertEqual(c1, 200)
            self.assertEqual(c2, 200)
            self.assertNotIn(marker, json.dumps(r1))
            self.assertIn("REDACTED", r1["session"]["server_info"]["name"])
            self.assertEqual(r2["session"]["server_info"]["name"], "demo-normal-server")

            # /api/state sessions summary MUST scrub session-only marker while keeping normal server intact!
            cs, state = _post(srv, "/api/state", {})
            self.assertEqual(cs, 200)
            self.assertNotIn(marker, json.dumps(state))
            by_srv = {s["server"]: s for s in state["sessions"]}
            self.assertIn("REDACTED", by_srv["secret_srv"]["server_info"]["name"])
            self.assertEqual(by_srv["normal_srv"]["server_info"]["name"], "demo-normal-server")

            # Direct pool.status() and sess.summary() also scrub!
            self.assertNotIn(marker, json.dumps(db.pool.status()))

            # Refresh failure -> error + /api/state summary remain scrubbed!
            fail_refresh["on"] = True
            cr, rr = _post(srv, "/api/session/refresh-tools", p_sec)
            self.assertEqual(cr, 200)
            self.assertNotIn(marker, json.dumps(rr))
            cs2, state2 = _post(srv, "/api/state", {})
            self.assertEqual(cs2, 200)
            self.assertNotIn(marker, json.dumps(state2))

            # Disconnect & OAuth logout responses + subsequent /api/state remain scrubbed!
            cd, rd = _post(srv, "/api/session/disconnect", {"config_index": 0, "revision": db.revision, "server_name": "normal_srv"})
            self.assertEqual(cd, 200)
            self.assertNotIn(marker, json.dumps(rd))
            cl, rl = _post(srv, "/api/session/oauth/logout", {"config_index": 0, "revision": db.revision, "server_name": "secret_srv"})
            self.assertEqual(cl, 200)
            self.assertNotIn(marker, json.dumps(rl))
            cs3, state3 = _post(srv, "/api/state", {})
            self.assertEqual(cs3, 200)
            self.assertNotIn(marker, json.dumps(state3))


if __name__ == "__main__":
    unittest.main()
