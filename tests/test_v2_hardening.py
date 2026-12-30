"""Comprehensive regression suite for Tasks 01–08 on feat/v2-hardening.

Self-contained, isolated temporary files & local servers only; zero external paths,
credentials, or real user profiles.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from mcp_remedy.auth import classify_auth_failure
from mcp_remedy.cli import main
from mcp_remedy.clients import PROFILES
from mcp_remedy.commands.auth import _resolve_oauth_target
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.dashboard_writes import WorkspaceEdits
from mcp_remedy.discovery import load_custom_config, resolve_endpoint
from mcp_remedy.explain import build_diagnoses
from mcp_remedy.mcp_server import TOOLS, _run_tool
from mcp_remedy.models import ClientConfig, HandshakeResult, ServerSpec
from mcp_remedy.mutations import PatchServer, ServerPatch, apply_plan, plan_mutations
from mcp_remedy.parsers import load_client_config
from mcp_remedy.policy import load_policy
from mcp_remedy.resolver import (
    resolve_configs,
    resolve_remote_oauth_url,
    resolve_server_launch,
)
from mcp_remedy.service import RemedyService
from mcp_remedy.sessions import (
    MCPSession,
    OAuthFlowError,
    OAuthSessionToken,
    OAuthTokenStore,
    SessionPool,
)

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())

# Minimal self-contained MCP echo server that reports process env, argv, and PID
ENV_ECHO_SERVER = """
import json, os, sys
marker = os.environ.get("REMEDY_TEST_MARKER")
if marker:
    with open(marker, "a", encoding="utf8") as fh:
        fh.write("started\\n")
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        res = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "env-echo", "version": "1"},
        }
    elif method == "tools/list":
        res = {"tools": [{"name": "inspect_env", "description": "Inspect env", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        payload = {
            "pid": os.getpid(),
            "argv": sys.argv[1:],
            "region": os.environ.get("REVIEW_REGION"),
            "region_present": "REVIEW_REGION" in os.environ,
            "color": os.environ.get("COLOR_OUT"),
        }
        res = {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "structuredContent": payload,
        }
    elif mid is None:
        continue
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
"""


def _base_env(**extra: str | None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "TEMP", "TMP", "PATHEXT", "HOME", "USERPROFILE"}
    }
    for k, v in extra.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


def _run_cli(*args: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    buf = io.StringIO()
    ctx = patch.dict(os.environ, env, clear=True) if env is not None else contextlib.nullcontext()
    with ctx, redirect_stdout(buf):
        rc = main(list(args))
    return rc, buf.getvalue()


class Task01UnresolvedHostInputBlockingTests(unittest.TestCase):
    """01 | P0: Block declared & undeclared VS Code ${input:...} across all 6 fields."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.helper = self.root / "env_echo.py"
        self.helper.write_text(ENV_ECHO_SERVER, encoding="utf8")
        self.marker = self.root / "spawned.txt"

    def _write_vscode(self, server_obj: dict, *, inputs: list[dict] | None = None) -> Path:
        path = self.root / ".vscode" / "mcp.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        doc: dict = {"servers": {"sample": server_obj}}
        if inputs is not None:
            doc["inputs"] = inputs
        path.write_text(json.dumps(doc), encoding="utf8")
        return path

    def test_declared_and_undeclared_inputs_blocked_across_all_six_fields(self):
        cases = [
            ("command", {"command": "${input:target_id}", "args": [str(self.helper)]}),
            ("args", {"command": sys.executable, "args": [str(self.helper), "${input:target_id}"]}),
            ("cwd", {"command": sys.executable, "args": [str(self.helper)], "cwd": "${input:target_id}"}),
            (
                "env",
                {
                    "command": sys.executable,
                    "args": [str(self.helper)],
                    "env": {"REVIEW_REGION": "${input:target_id}"},
                },
            ),
            ("url", {"url": "https://${input:target_id}.example.test/mcp"}),
            (
                "headers",
                {
                    "url": "https://api.example.test/mcp",
                    "headers": {"X-Region": "${input:target_id}"},
                },
            ),
        ]
        env = _base_env(REMEDY_TEST_MARKER=str(self.marker))

        for declared in (False, True):
            inputs = [{"id": "target_id", "type": "promptString"}] if declared else []
            for field_name, spec_obj in cases:
                with self.subTest(declared=declared, field=field_name):
                    path = self._write_vscode(spec_obj, inputs=inputs)
                    with patch("subprocess.Popen") as mock_popen, patch(
                        "urllib.request.urlopen"
                    ) as mock_url:
                        rc, out = _run_cli("check", "--file", str(path), "--probe", "--json", env=env)
                        data = json.loads(out)
                        self.assertEqual(rc, 1)
                        self.assertFalse(data["probes"][0]["ok"])
                        mock_popen.assert_not_called()
                        mock_url.assert_not_called()
                        self.assertFalse(self.marker.exists())

                        codes = {i["code"] for i in data["issues"]}
                        if declared:
                            self.assertNotIn("MCP013", codes)
                            self.assertNotIn("SEC007", codes)
                        else:
                            self.assertIn("MCP013", codes)
                            msg = next(i["message"] for i in data["issues"] if i["code"] == "MCP013")
                            self.assertIn("target_id", msg)
                            self.assertIn(field_name, msg)

    def test_consistent_blocking_across_cli_call_session_web_and_mcp(self):
        path = self._write_vscode(
            {
                "command": sys.executable,
                "args": [str(self.helper)],
                "env": {"REVIEW_REGION": "${input:region_typo}"},
            },
            inputs=[{"id": "region", "type": "promptString"}],
        )
        env = _base_env(REMEDY_TEST_MARKER=str(self.marker))

        with patch("subprocess.Popen") as mock_popen:
            # 1) CLI call
            rc, out = _run_cli(
                "call", "--client", str(path), "--server", "sample", "--tool", "inspect_env", "--json", env=env
            )
            self.assertEqual(rc, 1)
            self.assertTrue(json.loads(out)["isError"])

            # 2) Persistent MCPSession / SessionPool
            cfg = resolve_endpoint(str(path))
            pool = SessionPool()
            self.addCleanup(pool.close_all)
            with self.assertRaises(ValueError):
                pool.acquire(cfg, "sample", timeout=5.0, env=env)

            # 3) Web Dashboard connect & probe
            dash = Dashboard(lambda: [cfg], allow_probes=True)
            self.addCleanup(dash.close)
            with self.assertRaises(ValueError):
                dash.session_connect(
                    {"revision": dash.revision, "confirm": True, "config_index": 0, "server_name": "sample"}
                )
            dash.probe(dash.revision)
            self.assertEqual([p.ok for p in dash.probes], [False])

            # 4) MCP check_configs(probe=True)
            with patch.dict(os.environ, env, clear=True):
                mcp_res = _run_tool(
                    "check_configs",
                    {"workspace_only": str(self.root), "probe": True},
                )
            self.assertEqual([p["ok"] for p in mcp_res["probes"]], [False])
            mock_popen.assert_not_called()
            self.assertFalse(self.marker.exists())

    def test_escaped_and_non_input_dollars_not_falsely_blocked(self):
        path = self._write_vscode(
            {
                "command": sys.executable,
                "args": [str(self.helper), "$100", "price$", "$${input:region}"],
                "env": {"PRICE_TAG": "$50"},
            }
        )
        rc, out = _run_cli("check", "--file", str(path), "--probe", "--json", env=_base_env())
        data = json.loads(out)
        self.assertEqual(rc, 0, out)
        self.assertTrue(data["probes"][0]["ok"])


class Task02ForwardedEnvInvalidationTests(unittest.TestCase):
    """02 | P0: SessionPool invalidates when Codex env_vars change, ignores unrelated env."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.helper = self.root / "env_echo.py"
        self.helper.write_text(ENV_ECHO_SERVER, encoding="utf8")
        self.cfg_path = self.root / "config.toml"
        self.cfg_path.write_text(
            "[mcp_servers.demo]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps(['-I', str(self.helper)])}\n"
            'env_vars = ["REVIEW_REGION"]\n',
            encoding="utf8",
        )
        self.cfg = load_client_config(
            ClientConfig("codex", "Codex CLI", self.cfg_path, "toml_codex", exists=True, profile=PROFILES["codex"])
        )

    def test_env_vars_transitions_unrelated_reuse_and_no_secret_leak(self):
        pool = SessionPool()
        self.addCleanup(pool.close_all)
        secret_val = "secret-region-token-999"

        env1 = _base_env(REVIEW_REGION="one", UNRELATED_VAR="a")
        s1 = pool.acquire(self.cfg, "demo", timeout=10.0, env=env1)
        r1 = s1.call_tool("inspect_env", {})["structuredContent"]
        self.assertEqual(r1["region"], "one")

        # Same value -> reused
        self.assertIs(pool.acquire(self.cfg, "demo", timeout=10.0, env=env1), s1)
        # Unrelated env var changed -> still reused!
        env1_noise = _base_env(REVIEW_REGION="one", UNRELATED_VAR="different-value")
        self.assertIs(pool.get_active(self.cfg, "demo", env=env1_noise), s1)
        self.assertIs(pool.acquire(self.cfg, "demo", timeout=10.0, env=env1_noise), s1)

        # Forwarded var changed one -> two -> old session closed, new process sees two
        env2 = _base_env(REVIEW_REGION="two")
        self.assertIsNone(pool.get_active(self.cfg, "demo", env=env2))
        s2 = pool.acquire(self.cfg, "demo", timeout=10.0, env=env2)
        self.assertIsNot(s2, s1)
        self.assertFalse(s1.is_alive())
        r2 = s2.call_tool("inspect_env", {})["structuredContent"]
        self.assertEqual(r2["region"], "two")
        self.assertNotEqual(r2["pid"], r1["pid"])

        # Forwarded var changed two -> "" (empty string) -> invalidated
        env_empty = _base_env(REVIEW_REGION="")
        s3 = pool.acquire(self.cfg, "demo", timeout=10.0, env=env_empty)
        self.assertIsNot(s3, s2)
        self.assertFalse(s2.is_alive())
        r3 = s3.call_tool("inspect_env", {})["structuredContent"]
        self.assertTrue(r3["region_present"])
        self.assertEqual(r3["region"], "")

        # Forwarded var removed (unset) -> invalidated
        env_unset = _base_env(REVIEW_REGION=None)
        s4 = pool.acquire(self.cfg, "demo", timeout=10.0, env=env_unset)
        self.assertIsNot(s4, s3)
        self.assertFalse(s3.is_alive())
        r4 = s4.call_tool("inspect_env", {})["structuredContent"]
        self.assertFalse(r4["region_present"])

        # Secret value in forwarded env never appears in summary/status
        env_sec = _base_env(REVIEW_REGION=secret_val)
        s5 = pool.acquire(self.cfg, "demo", timeout=10.0, env=env_sec)
        blob = json.dumps({"summary": s5.summary(), "pool": pool.status()})
        self.assertNotIn(secret_val, blob)

        # restart, disconnect, invalidate_path
        s6 = pool.restart(self.cfg, "demo", timeout=10.0, env=env_sec)
        self.assertIsNot(s6, s5)
        self.assertFalse(s5.is_alive())
        self.assertTrue(pool.disconnect(str(self.cfg_path), "demo"))
        self.assertFalse(s6.is_alive())
        s7 = pool.acquire(self.cfg, "demo", timeout=10.0, env=env_sec)
        self.assertEqual(pool.invalidate_path(str(self.cfg_path)), 1)
        self.assertFalse(s7.is_alive())


class Task03ClientEmptyAndDefaultSemanticsTests(unittest.TestCase):
    """03 | P0: Calibrate Claude Code empty-string vs unset default semantics."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _claude_cfg(self, spec: ServerSpec) -> ClientConfig:
        return ClientConfig(
            "claude-code",
            "Claude Code",
            self.root / ".mcp.json",
            "json_mcp_servers",
            exists=True,
            profile=PROFILES["claude-code"],
            servers={spec.name: spec},
        )

    def test_claude_code_empty_vs_unset_across_fields(self):
        spec = ServerSpec(
            "demo",
            "stdio",
            command="${CMD:-python}",
            args=["--color=${COLOR:-blue}", "--opt=${EMPTY_DEF:-}", "$${COLOR:-blue}", "{env:COLOR}"],
            env={"OUT": "${COLOR:-blue}"},
            url=None,
        )
        cfg = self._claude_cfg(spec)

        # Unset -> uses default "blue", empty default -> ""
        r_unset = resolve_server_launch(cfg, spec, env={})
        self.assertEqual(r_unset.command, "python")
        self.assertEqual(
            list(r_unset.args), ["--color=blue", "--opt=", "$${COLOR:-blue}", "{env:COLOR}"]
        )
        self.assertEqual(dict(r_unset.env)["OUT"], "blue")

        # Explicit empty string "" -> stays "" (does NOT fall back to "blue"!)
        r_empty = resolve_server_launch(cfg, spec, env={"CMD": sys.executable, "COLOR": "", "EMPTY_DEF": ""})
        self.assertEqual(r_empty.command, sys.executable)
        self.assertEqual(list(r_empty.args[:2]), ["--color=", "--opt="])
        self.assertEqual(dict(r_empty.env)["OUT"], "")

        # Set "red" -> "red"
        r_set = resolve_server_launch(cfg, spec, env={"CMD": sys.executable, "COLOR": "red", "EMPTY_DEF": "ok"})
        self.assertEqual(list(r_set.args[:2]), ["--color=red", "--opt=ok"])
        self.assertEqual(dict(r_set.env)["OUT"], "red")

        # URL field empty vs unset vs set
        remote = ServerSpec("rem", "http", url="https://${HOST:-default.test}/mcp")
        self.assertEqual(resolve_server_launch(self._claude_cfg(remote), remote, env={}).url, "https://default.test/mcp")
        self.assertEqual(resolve_server_launch(self._claude_cfg(remote), remote, env={"HOST": "api.test"}).url, "https://api.test/mcp")
        r_empty_url = resolve_server_launch(self._claude_cfg(remote), remote, env={"HOST": ""})
        self.assertEqual(r_empty_url.url, "https:///mcp")
        self.assertEqual(r_empty_url.block_code, "unresolved_url")

        # Empty command is blocked and cannot launch
        empty_cmd = ServerSpec("bad", "stdio", command="${CMD:-}")
        r_bad = resolve_server_launch(self._claude_cfg(empty_cmd), empty_cmd, env={})
        self.assertEqual(r_bad.block_code, "empty_command")

    def test_other_client_syntax_counterexamples_preserved(self):
        # Gemini CLI supports ${VAR} and $VAR everywhere, plus %VAR% on Windows only
        gem_spec = ServerSpec("g", "stdio", command="python", env={"A": "${X}", "B": "$Y", "C": "%Z%"})
        gem_cfg = ClientConfig("gemini-cli", "Gemini CLI", self.root / "s.json", "json_mcp_servers", exists=True, profile=PROFILES["gemini-cli"], servers={"g": gem_spec})
        r_gem_win = resolve_server_launch(
            gem_cfg, gem_spec, env={"X": "1", "Y": "2", "Z": "3"}, platform="win32"
        )
        self.assertEqual(dict(r_gem_win.env), {"A": "1", "B": "2", "C": "3"})
        r_gem_posix = resolve_server_launch(
            gem_cfg, gem_spec, env={"X": "1", "Y": "2", "Z": "3"}, platform="linux"
        )
        self.assertEqual(dict(r_gem_posix.env), {"A": "1", "B": "2", "C": "%Z%"})

        # OpenCode {env:VAR}
        oc_spec = ServerSpec("o", "http", url="{env:BASE}/mcp")
        oc_cfg = ClientConfig("opencode", "OpenCode", self.root / "opencode.json", "jsonc_opencode", exists=True, profile=PROFILES["opencode"], servers={"o": oc_spec})
        self.assertEqual(resolve_server_launch(oc_cfg, oc_spec, env={"BASE": "https://a.test"}).url, "https://a.test/mcp")

        # Generic JSON resolves ${VAR}
        gen_spec = ServerSpec("gen", "stdio", command="python", env={"A": "${VAR}"})
        gen_cfg = ClientConfig("custom", "Custom", self.root / "c.json", "json_mcp_servers", exists=True, servers={"gen": gen_spec})
        self.assertEqual(dict(resolve_server_launch(gen_cfg, gen_spec, env={"VAR": "val"}).env)["A"], "val")


class Task04SessionPoolConcurrencyAndTTLTests(unittest.TestCase):
    """04 | P1: Single-flight concurrency, parallel distinct targets, TTL expiry, and cleanup."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _make_cfg(self, name: str, server: str = "demo") -> ClientConfig:
        p = self.root / f"{name}.json"
        p.write_text(
            json.dumps({"mcpServers": {server: {"command": sys.executable, "args": [FAKE_SERVER, "--mode", "stateful"]}}}),
            encoding="utf8",
        )
        return load_custom_config(p)

    def _exercise_single_flight(self, cfg: ClientConfig, count: int) -> None:
        created = 0
        closed = 0
        gate = threading.Event()
        lock = threading.Lock()

        class FakeSess:
            def __init__(self, *a, **kw):
                nonlocal created
                with lock:
                    created += 1
                self.alive = False
                self.client_id = "custom"
                self.spec = cfg.servers["demo"]
                self.revision = cfg.revision
                self.created_at = 0.0
                self.last_used_at = 0.0
                self.call_count = 0
                self.tools = []
                self.resources = []
                self.prompts = []
                self.secret_values = ()

            def connect(self, timeout=8.0, counter=None):
                gate.wait(2.0)
                self.alive = True

            def is_alive(self):
                return self.alive

            def close(self):
                nonlocal closed
                if self.alive:
                    self.alive = False
                    with lock:
                        closed += 1

            def summary(self):
                return {"alive": self.alive, "server": "demo"}

        pool = SessionPool()
        results: list = []
        barrier = threading.Barrier(count + 1)

        def worker():
            barrier.wait()
            results.append(pool.acquire(cfg, "demo", timeout=5.0))

        with patch("mcp_remedy.sessions.pool.MCPSession", FakeSess):
            threads = [threading.Thread(target=worker) for _ in range(count)]
            for t in threads:
                t.start()
            barrier.wait()
            gate.set()
            for t in threads:
                t.join(5.0)
            pool.close_all()

        self.assertEqual(len(results), count)
        self.assertEqual(created, 1)
        self.assertEqual(len({id(x) for x in results}), 1)
        self.assertEqual(closed, created)
        self.assertEqual(pool.status(), [])

    def test_single_flight_2_10_20_concurrent_requests(self):
        cfg = self._make_cfg("sf")
        for count in (2, 10, 20):
            with self.subTest(threads=count):
                self._exercise_single_flight(cfg, count)

    def test_distinct_targets_connect_in_parallel_without_global_lock(self):
        cfg_a = self._make_cfg("a", "srv_a")
        cfg_b = self._make_cfg("b", "srv_b")
        both_connecting = threading.Barrier(2, timeout=3.0)

        class ParallelSess:
            def __init__(self, *a, **kw):
                self.alive = False
                self.last_used_at = 0.0

            def connect(self, timeout=8.0, counter=None):
                # Would deadlock if SessionPool held a global lock during connect()!
                both_connecting.wait()
                self.alive = True

            def is_alive(self):
                return self.alive

            def close(self):
                self.alive = False

        pool = SessionPool()
        out: list = []
        with patch("mcp_remedy.sessions.pool.MCPSession", ParallelSess):
            t1 = threading.Thread(target=lambda: out.append(pool.acquire(cfg_a, "srv_a", timeout=5.0)))
            t2 = threading.Thread(target=lambda: out.append(pool.acquire(cfg_b, "srv_b", timeout=5.0)))
            t1.start()
            t2.start()
            t1.join(5.0)
            t2.join(5.0)
            pool.close_all()
        self.assertEqual(len(out), 2)
        self.assertIsNot(out[0], out[1])

    def test_ttl_expiry_retry_failure_eviction_and_late_close_cleanup(self):
        cfg_a = self._make_cfg("ttl_a", "a")
        cfg_b = self._make_cfg("ttl_b", "b")
        cfg_c = self._make_cfg("ttl_c", "c")
        now = [100.0]
        created = [0]
        closed = [0]
        fail_first = [True]

        class ClockSess:
            def __init__(self, *a, **kw):
                created[0] += 1
                self.id = created[0]
                self.alive = False
                self.last_used_at = now[0]

            def connect(self, timeout=8.0, counter=None):
                if fail_first[0]:
                    fail_first[0] = False
                    raise RuntimeError("transient connect failure")
                self.alive = True

            def is_alive(self):
                return self.alive

            def close(self):
                if self.alive:
                    self.alive = False
                    closed[0] += 1

        pool = SessionPool(max_sessions=2, idle_ttl=10.0, clock=lambda: now[0])
        with patch("mcp_remedy.sessions.pool.MCPSession", ClockSess):
            # 1) Failure allows retry
            with self.assertRaises(RuntimeError):
                pool.acquire(cfg_a, "a", timeout=5.0)
            s1 = pool.acquire(cfg_a, "a", timeout=5.0)
            self.assertTrue(s1.is_alive())

            # 2) Direct acquire after TTL expiry without calling status() closes expired session
            now[0] += 15.0
            self.assertIsNone(pool.get_active(cfg_a, "a"))
            self.assertFalse(s1.is_alive())
            s2 = pool.acquire(cfg_a, "a", timeout=5.0)
            self.assertIsNot(s2, s1)

            # 3) Capacity LRU eviction (max_sessions=2)
            now[0] += 1.0
            s_b = pool.acquire(cfg_b, "b", timeout=5.0)
            now[0] += 1.0
            s_c = pool.acquire(cfg_c, "c", timeout=5.0)
            self.assertFalse(s2.is_alive())
            self.assertTrue(s_b.is_alive())
            self.assertTrue(s_c.is_alive())

            pool.close_all()
            self.assertEqual(pool.status(), [])
            # Every connected session was closed (created[0] - 1 failed-to-connect = closed[0])
            self.assertEqual(closed[0], created[0] - 1)

    def test_close_all_during_inflight_connect_self_closes_late_session(self):
        cfg = self._make_cfg("late")
        entered = threading.Event()
        release = threading.Event()
        closed_count = [0]

        class SlowSess:
            def __init__(self, *a, **kw):
                self.alive = False
                self.last_used_at = 0.0

            def connect(self, timeout=8.0, counter=None):
                entered.set()
                release.wait(3.0)
                self.alive = True

            def is_alive(self):
                return self.alive

            def close(self):
                if self.alive:
                    self.alive = False
                    closed_count[0] += 1

        pool = SessionPool()
        err: list[Exception] = []

        def worker():
            try:
                pool.acquire(cfg, "demo", timeout=5.0)
            except Exception as exc:  # noqa: BLE001
                err.append(exc)

        with patch("mcp_remedy.sessions.pool.MCPSession", SlowSess):
            t = threading.Thread(target=worker)
            t.start()
            self.assertTrue(entered.wait(2.0))
            pool.close_all()
            release.set()
            t.join(5.0)
        self.assertEqual(len(err), 1)
        self.assertEqual(closed_count[0], 1)
        self.assertEqual(pool.status(), [])

    def test_real_subprocess_concurrent_lifecycle_and_ttl(self):
        cfg = self._make_cfg("real_sub")
        now = [1000.0]
        pool = SessionPool(idle_ttl=5.0, clock=lambda: now[0])
        self.addCleanup(pool.close_all)

        barrier = threading.Barrier(4)
        sessions: list[MCPSession] = []

        def worker():
            barrier.wait()
            sessions.append(pool.acquire(cfg, "demo", timeout=10.0))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10.0)
        self.assertEqual(len({id(s) for s in sessions}), 1)
        s1 = sessions[0]
        pid1 = s1.call_tool("session_info", {})["structuredContent"]["pid"]

        # Advance clock past TTL -> direct acquire spawns a fresh subprocess and terminates old
        now[0] += 10.0
        s2 = pool.acquire(cfg, "demo", timeout=10.0)
        self.assertIsNot(s2, s1)
        self.assertFalse(s1.is_alive())
        pid2 = s2.call_tool("session_info", {})["structuredContent"]["pid"]
        self.assertNotEqual(pid1, pid2)
        pool.close_all()
        self.assertFalse(s2.is_alive())


class Task05UnifiedOAuthResolutionAndErrorClassificationTests(unittest.TestCase):
    """05 | P1: Unified OAuth URL resolution across CLI/Web/Pool and error classification."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_opencode_env_url_matches_across_cli_web_and_zero_requests_when_unset(self):
        p = self.root / "opencode.json"
        p.write_text(
            json.dumps({"mcp": {"remote": {"type": "remote", "url": "{env:REVIEW_BASE_URL}/mcp"}}}),
            encoding="utf8",
        )
        cfg = resolve_endpoint(str(p))
        spec = cfg.servers["remote"]

        with patch.dict(os.environ, _base_env(REVIEW_BASE_URL="https://demo.invalid"), clear=True):
            cli_url, _, _ = _resolve_oauth_target(
                argparse.Namespace(url=None, client=str(p), server="remote"), resolve_endpoint
            )
            dash = Dashboard(lambda: [cfg], allow_probes=True)
            self.addCleanup(dash.close)
            web_url = dash._concrete_oauth_url(cfg, spec)
            canon_url = resolve_remote_oauth_url(cfg, spec)
            self.assertEqual(cli_url, "https://demo.invalid/mcp")
            self.assertEqual(web_url, cli_url)
            self.assertEqual(canon_url, cli_url)

        # Direct --url is validated literally (never expands placeholders!) & zero network calls
        with patch("urllib.request.urlopen") as mock_open:
            with self.assertRaises(ValueError):
                _resolve_oauth_target(
                    argparse.Namespace(url="{env:REVIEW_BASE_URL}/mcp", client=None, server=None),
                    resolve_endpoint,
                )
            with (
                patch.dict(os.environ, _base_env(REVIEW_BASE_URL=None), clear=True),
                self.assertRaises(ValueError),
            ):
                _resolve_oauth_target(
                    argparse.Namespace(url=None, client=str(p), server="remote"),
                    resolve_endpoint,
                )
            mock_open.assert_not_called()

        # URL change cannot inherit old endpoint OAuth token
        store = OAuthTokenStore()
        store.put("https://a.invalid/mcp", OAuthSessionToken("https://a.invalid/mcp", "tok-a"))
        self.assertIsNotNone(store.get("https://a.invalid/mcp"))
        self.assertIsNone(store.get("https://b.invalid/mcp"))

    def test_auth_failure_classification_and_refresh_failure_preserves_credentials(self):
        self.assertEqual(
            classify_auth_failure(401, [], supplied=True, static_header=True)[0],
            "static_header_rejected",
        )
        self.assertEqual(
            classify_auth_failure(
                403,
                ['Bearer error="insufficient_scope", scope="read:all"'],
                supplied=True,
                static_header=False,
            )[0],
            "insufficient_scope",
        )
        self.assertEqual(
            classify_auth_failure(403, [], supplied=True, static_header=False)[0],
            "forbidden_unknown",
        )
        self.assertEqual(
            classify_auth_failure(
                401, ['Bearer error="invalid_token"'], supplied=True, static_header=False
            )[0],
            "invalid_token",
        )
        self.assertEqual(
            classify_auth_failure(401, [], supplied=True, refresh_failed=True)[0],
            "refresh_failed",
        )

        # Refresh failure raises OAuthFlowError WITHOUT silently deleting stored credentials!
        store = OAuthTokenStore()
        expired_tok = OAuthSessionToken(
            resource="https://api.invalid/mcp",
            access_token="expired-access",
            refresh_token="refresh-tok",
            token_endpoint="https://auth.invalid/token",
            client_id="cid-1",
            expires_at=1.0,
        )
        store.put("https://api.invalid/mcp", expired_tok)
        with (
            patch(
                "mcp_remedy.sessions.oauth.refresh_oauth_token",
                side_effect=OAuthFlowError("refresh rejected"),
            ),
            self.assertRaises(OAuthFlowError),
        ):
            store.header_for("https://api.invalid/mcp")
        # Stored token MUST still be retained for diagnosis / explicit logout
        self.assertIsNotNone(store.get("https://api.invalid/mcp"))

    def test_loopback_mock_oauth_discover_and_probe_flow(self):
        class OAuthHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                base = f"http://127.0.0.1:{self.server.server_port}"
                if self.path == "/.well-known/oauth-protected-resource":
                    body = json.dumps({"resource": f"{base}/mcp", "authorization_servers": [base]}).encode()
                elif self.path == "/.well-known/oauth-authorization-server":
                    body = json.dumps(
                        {
                            "issuer": base,
                            "authorization_endpoint": f"{base}/authorize",
                            "token_endpoint": f"{base}/token",
                            "scopes_supported": ["mcp:read"],
                        }
                    ).encode()
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length > 0 else b""
                auth = self.headers.get("Authorization", "")
                if auth != "Bearer valid-loopback-token":
                    self.send_response(403)
                    self.send_header(
                        "WWW-Authenticate", 'Bearer error="insufficient_scope", scope="mcp:read"'
                    )
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                req = json.loads(raw_body)
                method = req.get("method")
                if method == "initialize":
                    res = {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "rem", "version": "1"},
                    }
                elif method == "tools/list":
                    res = {"tools": [{"name": "ok_tool", "inputSchema": {"type": "object"}}]}
                else:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": res}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), OAuthHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_port}/mcp"

        # 1) CLI auth discover rejects non-HTTPS literally; real loopback discovery works with allow_loopback_http=True
        rc_http, out_http = _run_cli("auth", "discover", "--url", url, "--json")
        self.assertEqual(rc_http, 2)
        self.assertIn("https://", out_http)

        from mcp_remedy.sessions.oauth import discover_oauth_metadata

        loopback_meta = discover_oauth_metadata(url, allow_loopback_http=True, timeout=5.0)
        self.assertEqual(loopback_meta.scopes_supported, ("mcp:read",))

        https_url = "https://oauth-mock.invalid/mcp"

        def _fake_fetch_json(target_url: str, **kwargs):
            if target_url.endswith(
                ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource")
            ):
                return {"resource": https_url, "authorization_servers": ["https://auth.invalid"]}
            if target_url.endswith("/.well-known/oauth-authorization-server"):
                return {
                    "issuer": "https://auth.invalid",
                    "authorization_endpoint": "https://auth.invalid/authorize",
                    "token_endpoint": "https://auth.invalid/token",
                    "scopes_supported": ["mcp:read"],
                }
            raise OAuthFlowError("unexpected URL")

        with patch("mcp_remedy.sessions.oauth._fetch_json", side_effect=_fake_fetch_json):
            rc, out = _run_cli("auth", "discover", "--url", https_url, "--json")
        self.assertEqual(rc, 0, out)
        disc = json.loads(out)
        self.assertEqual(disc["action"], "discover")
        self.assertEqual(disc["scopes_supported"], ["mcp:read"])

        # 2) Probe with bad token -> classified insufficient_scope & does NOT delete OAuth token
        cfg_file = self.root / "remote.json"
        cfg_file.write_text(json.dumps({"mcpServers": {"rem": {"url": url}}}), encoding="utf8")
        cfg = load_custom_config(cfg_file)
        store = OAuthTokenStore()
        store.put(url, OAuthSessionToken(url, "wrong-token"))
        pool = SessionPool(oauth_store=store)
        self.addCleanup(pool.close_all)
        with self.assertRaises(Exception) as ctx:
            pool.acquire(cfg, "rem", timeout=5.0)
        self.assertIn("insufficient", str(ctx.exception).lower())
        self.assertIsNotNone(store.get(url))

        # 3) Probe with valid token -> succeeds cleanly
        store.put(url, OAuthSessionToken(url, "valid-loopback-token"))
        sess = pool.acquire(cfg, "rem", timeout=5.0)
        self.assertEqual([tool.name for tool in sess.tools], ["ok_tool"])
        store.clear(url)
        self.assertIsNone(store.get(url))


class Task07ExplainAndRequireProbesTests(unittest.TestCase):
    """07 | P1: 8-stage diagnosis, --explain, --require-probes, policy & MCP alignment."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_explain_default_json_compat_8_stages_and_require_probes(self):
        (self.root / ".codex").mkdir()
        (self.root / ".codex" / "config.toml").write_text(
            f'[mcp_servers.shared]\ncommand = {json.dumps(sys.executable)}\nargs = {json.dumps([FAKE_SERVER])}\n',
            encoding="utf8",
        )
        (self.root / ".vscode").mkdir()
        (self.root / ".vscode" / "mcp.json").write_text(
            json.dumps(
                {
                    "servers": {
                        "shared": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER],
                            "env": {"REVIEW_REGION": "${input:region_typo}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )

        # Default JSON WITHOUT --explain keeps legacy 6 keys ONLY
        with patch("subprocess.Popen") as mock_popen:
            rc_plain, out_plain = _run_cli("check", "--workspace-only", str(self.root), "--json")
            plain = json.loads(out_plain)
            self.assertEqual(
                set(plain.keys()),
                {"configs", "issues", "probes", "audit", "report_path", "summary"},
            )

            # --explain (both check & doctor) adds ZERO launches and reports 8 stages + concrete field/ID
            rc_exp, out_exp = _run_cli("doctor", "--workspace-only", str(self.root), "--explain", "--json")
            exp = json.loads(out_exp)
            self.assertEqual(rc_exp, rc_plain)
            self.assertIn("diagnoses", exp)
            self.assertIn("probe_coverage", exp)
            self.assertEqual(exp["probe_coverage"]["executed"], 0)
            vscode_diag = next(d for d in exp["diagnoses"] if d["client_id"] == "vscode")
            self.assertEqual(len(vscode_diag["stages"]), 8)
            self.assertTrue(
                any("env.REVIEW_REGION" in ev["field"] and "region_typo" in ev["detail"] for ev in vscode_diag["evidence"])
            )
            # Cross-client contrast uses selected configs only and marks same_backend_verified=False
            self.assertEqual(len(vscode_diag["cross_client_contrast"]), 1)
            self.assertFalse(vscode_diag["cross_client_contrast"][0]["same_backend_verified"])

            # Text mode order: Impact -> Evidence -> Cross-client contrast -> Next step -> Unverified
            _, txt = _run_cli("check", "--workspace-only", str(self.root), "--explain")
            self.assertIn("env.REVIEW_REGION", txt)
            self.assertIn("region_typo", txt)
            self.assertIn("No services were started", txt)
            for a, b in (
                ("Impact:", "Evidence:"),
                ("Evidence:", "Cross-client contrast"),
                ("Cross-client contrast", "Next step:"),
                ("Next step:", "Unverified:"),
            ):
                self.assertLess(txt.index(a), txt.index(b))
            mock_popen.assert_not_called()

        # --require-probes fails when 0 probes executed or untrusted project skipped
        rc_untrusted, _ = _run_cli("check", "--workspace-only", str(self.root), "--probe", "--require-probes", "--json")
        self.assertEqual(rc_untrusted, 1)

        # Explicit trusted file with --probe --require-probes passes cleanly!
        good = self.root / "trusted.json"
        good.write_text(
            json.dumps({"mcpServers": {"ok_srv": {"command": sys.executable, "args": [FAKE_SERVER, "--mode", "stateful"]}}}),
            encoding="utf8",
        )
        rc_ok, out_ok = _run_cli(
            "check", "--file", str(good), "--probe", "--require-probes", "--explain", "--json"
        )
        self.assertEqual(rc_ok, 0, out_ok)
        ok_data = json.loads(out_ok)
        self.assertEqual(ok_data["probe_coverage"]["executed"], 1)
        self.assertEqual(ok_data["probe_coverage"]["passed"], 1)
        self.assertEqual(ok_data["probe_coverage"]["skipped"], 0)

    def test_policy_filtering_post_negotiation_auth_and_mcp_explain_tool(self):
        # Policy ignores SEC007 -> neither issues nor diagnoses evidence should report SEC007
        pol_file = self.root / "policy.toml"
        pol_file.write_text('version=1\nignore=["SEC007"]\n', encoding="utf8")
        cfg_file = self.root / "cfg.json"
        cfg_file.write_text(
            json.dumps({"mcpServers": {"s": {"command": sys.executable, "env": {"API": "${MISSING_ENV_VAR}"}}}}),
            encoding="utf8",
        )
        pol = load_policy(pol_file)
        svc = RemedyService(pol)
        self.addCleanup(svc.close)
        explained = svc.explain([load_custom_config(cfg_file)])
        self.assertFalse(any(i["code"] == "SEC007" for i in explained["issues"]))
        self.assertFalse(any(ev["code"] == "SEC007" for ev in explained["diagnoses"][0]["evidence"]))

        # Post-negotiation auth failure: negotiation=passed, auth=failed
        rem_cfg = ClientConfig(
            "cursor",
            "Cursor",
            self.root / "rem.json",
            "json_mcp_servers",
            exists=True,
            servers={"rem": ServerSpec("rem", "http", url="https://api.example.test/mcp")},
        )
        probe = HandshakeResult(
            "rem",
            "cursor",
            "http",
            ok=False,
            latency_ms=12.0,
            protocol_version="2025-11-25",
            error="HTTP 403 insufficient scope on tools/list",
            config_path=str(rem_cfg.path),
        )
        diags, _ = build_diagnoses([rem_cfg], [], [probe], resolve_configs([rem_cfg]), probe_requested=True)
        stages = {s["stage"]: s["status"] for s in diags[0]["stages"]}
        self.assertEqual(stages["negotiation"], "passed")
        self.assertEqual(stages["auth"], "failed")

        # MCP explain_configs is readOnlyHint=True and never launches; check_configs keeps readOnlyHint=False
        self.assertTrue(TOOLS["explain_configs"]["annotations"]["readOnlyHint"])
        self.assertFalse(TOOLS["check_configs"]["annotations"]["readOnlyHint"])
        with patch("subprocess.Popen") as mock_popen:
            mcp_exp = _run_tool("explain_configs", {"workspace_only": str(self.root)})
            self.assertIn("diagnoses", mcp_exp)
            self.assertEqual(mcp_exp["probe_coverage"]["executed"], 0)
            mock_popen.assert_not_called()


class Task08FieldLevelRedactedEditPreviewTests(unittest.TestCase):
    """08 | P1: Field-level redacted edit previews across CLI, Web, and MCP."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg_path = self.root / "cursor.jsonc"
        self.cfg_path.write_text(
            "{\n"
            "  // Keep this comment\n"
            '  "mcpServers": {\n'
            '    "demo": {\n'
            f'      "command": {json.dumps(sys.executable)},\n'
            '      "env": {"MODE": "old-secret-val", "KEEP": "stay"},\n'
            '      "customFlag": 42\n'
            "    },\n"
            '    "untouched": {"command": "echo"}\n'
            "  }\n"
            "}\n",
            encoding="utf8",
        )

    def test_cli_mcp_web_previews_report_env_mode_modified_without_leaking_values(self):
        before_bytes = self.cfg_path.read_bytes()

        # 1) CLI dry-run text + JSON
        rc_txt, txt = _run_cli(
            "edit", "demo", "--to", str(self.cfg_path),
            "--set-env", "MODE=new-secret-val",
            "--set-env", "NEW_VAR=added-val",
            "--unset-env", "KEEP",
            "--dry-run",
        )
        self.assertEqual(rc_txt, 0, txt)
        self.assertIn("env.MODE: modified", txt)
        self.assertIn("env.NEW_VAR: added", txt)
        self.assertIn("env.KEEP: removed", txt)
        self.assertIn("Backup plan:", txt)
        self.assertIn("reconnect", txt.lower())
        for secret in ("old-secret-val", "new-secret-val", "added-val"):
            self.assertNotIn(secret, txt)
        self.assertEqual(self.cfg_path.read_bytes(), before_bytes)

        rc_js, js_out = _run_cli(
            "edit", "demo", "--to", str(self.cfg_path),
            "--set-env", "MODE=new-secret-val",
            "--dry-run", "--json",
        )
        self.assertEqual(rc_js, 0)
        js = json.loads(js_out)
        self.assertEqual(js["field_changes"][0]["field"], "env.MODE")
        self.assertEqual(js["field_changes"][0]["change"], "modified")
        self.assertEqual(js["change_summary"]["modified"], 1)
        self.assertNotIn("old-secret-val", js_out)
        self.assertNotIn("new-secret-val", js_out)

        # 2) MCP plan_edit
        svc = RemedyService()
        self.addCleanup(svc.close)
        planned = svc.plan_edit(str(self.cfg_path), "demo", {"set_env": {"MODE": "new-secret-val"}})
        self.assertEqual(planned["field_changes"][0]["field"], "env.MODE")
        self.assertEqual(planned["field_changes"][0]["change"], "modified")
        self.assertNotIn("new-secret-val", json.dumps(planned))

        # 3) Web WorkspaceEdits preview + apply + comment/unknown preservation + no-op zero backup
        cfg = resolve_endpoint(str(self.cfg_path))
        edits = WorkspaceEdits([cfg])
        preview = edits.preview(
            "/api/edit",
            {"target": 0, "row": 0, "patch": {"set_env": {"MODE": "new-secret-val"}}},
        )
        self.assertTrue(preview["ticket"])
        self.assertEqual(preview["preview"][0]["field_changes"][0]["field"], "env.MODE")
        self.assertEqual(preview["preview"][0]["field_changes"][0]["change"], "modified")
        self.assertNotIn("new-secret-val", json.dumps(preview))

        # Apply edit -> preserves JSONC comment, customFlag, and untouched server
        edits.apply("/api/edit", preview["ticket"])
        updated_text = self.cfg_path.read_text(encoding="utf8")
        self.assertIn("// Keep this comment", updated_text)
        self.assertIn('"customFlag": 42', updated_text)
        self.assertIn('"untouched"', updated_text)
        self.assertIn('"new-secret-val"', updated_text)
        backups_after_change = list(self.root.glob("*.bak.*"))
        self.assertEqual(len(backups_after_change), 1)

        # Repeat exact same edit -> unchanged, NO new backup created
        cfg2 = resolve_endpoint(str(self.cfg_path))
        plan_noop = plan_mutations(cfg2, [PatchServer("demo", ServerPatch.from_mapping({"set_env": {"MODE": "new-secret-val"}}))])
        self.assertFalse(plan_noop.changed)
        self.assertEqual(plan_noop.changes[0].field_changes[0].change, "unchanged")
        apply_plan(plan_noop, dry_run=False, backup=True)
        self.assertEqual(len(list(self.root.glob("*.bak.*"))), 1)

        # Special-character header key & credential replacement note
        rem_path = self.root / "rem.json"
        rem_path.write_text(
            json.dumps({"mcpServers": {"r": {"url": "https://api.test/mcp", "headers": {"Authorization": "Bearer oldtok", "X-Custom_Key.v1": "v1"}}}}),
            encoding="utf8",
        )
        rem_cfg = resolve_endpoint(str(rem_path))
        rem_plan = plan_mutations(
            rem_cfg,
            [
                PatchServer(
                    "r",
                    ServerPatch.from_mapping(
                        {"set_headers": {"Authorization": "Bearer newtok", "X-Custom_Key.v1": "v2"}}
                    ),
                )
            ],
        )
        by_field = {fc.field: fc for fc in rem_plan.changes[0].field_changes}
        self.assertEqual(by_field["headers.Authorization"].change, "modified")
        self.assertIn("credential replaced", by_field["headers.Authorization"].note)
        self.assertEqual(by_field["headers.X-Custom_Key.v1"].change, "modified")

        # Stale revision rejected
        with self.assertRaises(ValueError):
            svc.apply_edit(
                str(self.cfg_path),
                "demo",
                {"set_env": {"MODE": "third"}},
                expected_revision="stale-rev",
                confirm=True,
            )


if __name__ == "__main__":
    unittest.main()
