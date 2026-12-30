"""Task 01 tests: official MCP 2026-07-28 JSON Schema wire validation & third-party compat hints."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ImportError:  # pragma: no cover - dev dependency in test environments
    Draft202012Validator = None
    Registry = None
    Resource = None

from mcp_remedy.discovery import load_custom_config
from mcp_remedy.handshake import probe_configs
from mcp_remedy.protocol import MCP_PROTOCOL_VERSION, META_PROTOCOL_VERSION
from mcp_remedy.tool_checks import probe_issues

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "tests" / "fixtures" / "mcp_schema_2026_07_28" / "schema.json"
FAKE_SERVER = str((ROOT / "tests" / "fake_mcp_server.py").resolve())

_META_2026 = {
    META_PROTOCOL_VERSION: MCP_PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "schema-test", "version": "1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _validator(def_name: str):
    assert Draft202012Validator is not None
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    uri = "urn:mcp:2026-07-28:schema.json"
    registry = Registry().with_resource(uri, Resource.from_contents(schema))
    return Draft202012Validator({"$ref": f"{uri}#/$defs/{def_name}"}, registry=registry)


def _rpc_session(messages: list[dict], *, extra_args: tuple[str, ...] = ()) -> list[dict]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"SYSTEMROOT", "COMSPEC", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "SYSTEMDRIVE"}
    }
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen(
        [sys.executable, "-m", "mcp_remedy", "serve", *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        out: list[dict] = []
        for msg in messages:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if "id" in msg:
                line = proc.stdout.readline()
                assert line, "mcp-remedy serve closed stdout unexpectedly"
                out.append(json.loads(line))
        return out
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@unittest.skipIf(Draft202012Validator is None, "jsonschema dev dependency required")
class OfficialSchema2026Tests(unittest.TestCase):
    def test_vendored_schema_and_license_present(self):
        self.assertTrue(SCHEMA_PATH.is_file())
        self.assertTrue((SCHEMA_PATH.parent / "LICENSE-MCP.txt").is_file())

    def test_serve_stdio_default_conforms_to_official_2026_schema(self):
        requests = [
            ("DiscoverRequest", "DiscoverResult", {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "server/discover",
                "params": {"_meta": _META_2026},
            }),
            ("ListToolsRequest", "ListToolsResult", {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": _META_2026},
            }),
            ("JSONRPCRequest", "EmptyResult", {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "ping",
                "params": {"_meta": _META_2026},
            }),
            ("CallToolRequest", "CallToolResult", {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"_meta": _META_2026, "name": "list_rules", "arguments": {}},
            }),
            ("CallToolRequest", "CallToolResult", {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "_meta": _META_2026,
                    "name": "list_rules",
                    "arguments": {"code": "NONEXISTENT_RULE_XYZ"},
                },
            }),
            ("CallToolRequest", "JSONRPCErrorResponse", {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "_meta": _META_2026,
                    "name": "list_rules",
                    "arguments": {"unknown_extra": True},
                },
            }),
        ]

        responses = _rpc_session([msg for _, _, msg in requests])
        env_validator = _validator("JSONRPCResultResponse")

        for (req_def, resp_def, req), resp in zip(requests, responses):
            with self.subTest(method=req["method"], id=req["id"]):
                req_errs = list(_validator(req_def).iter_errors(req))
                self.assertEqual(req_errs, [], f"Request schema error: {req_errs}")
                if resp_def == "JSONRPCErrorResponse":
                    self.assertIn("error", resp)
                    self.assertEqual(resp["error"]["code"], -32602)
                    errs = list(_validator("JSONRPCErrorResponse").iter_errors(resp))
                    self.assertEqual(errs, [], f"Error response schema error: {errs}")
                else:
                    self.assertIn("result", resp, f"Unexpected RPC error: {resp}")
                    env_errs = list(env_validator.iter_errors(resp))
                    self.assertEqual(env_errs, [], f"Envelope schema error: {env_errs}")
                    res_errs = list(_validator(resp_def).iter_errors(resp["result"]))
                    self.assertEqual(res_errs, [], f"Result schema error for {resp_def}: {res_errs}")

        # Verify specific required field semantics
        disc = responses[0]["result"]
        self.assertEqual(disc["resultType"], "complete")
        self.assertEqual(disc["cacheScope"], "private")
        self.assertEqual(disc["ttlMs"], 0)

        listed = responses[1]["result"]
        self.assertEqual(listed["resultType"], "complete")
        self.assertEqual(listed["cacheScope"], "private")
        self.assertEqual(listed["ttlMs"], 0)
        self.assertNotIn("apply_edit", {t["name"] for t in listed["tools"]})

        self.assertEqual(responses[2]["result"]["resultType"], "complete")

        call_ok = responses[3]["result"]
        self.assertFalse(call_ok["isError"])
        self.assertEqual(call_ok["resultType"], "complete")

        call_err = responses[4]["result"]
        self.assertTrue(call_err["isError"])
        self.assertEqual(call_err["resultType"], "complete")

    def test_serve_stdio_allow_writes_conforms_to_official_2026_schema(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": _META_2026},
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "_meta": _META_2026,
                    "name": "apply_edit",
                    "arguments": {
                        "target": "nonexistent.json",
                        "server": "demo",
                        "patch": {"command": "echo"},
                        "expected_revision": "rev-0",
                        "confirm": False,
                    },
                },
            },
        ]
        responses = _rpc_session(requests, extra_args=("--allow-writes",))
        list_errs = list(_validator("ListToolsResult").iter_errors(responses[0]["result"]))
        self.assertEqual(list_errs, [])
        self.assertIn("apply_edit", {t["name"] for t in responses[0]["result"]["tools"]})

        err_result = responses[1]["result"]
        self.assertTrue(err_result["isError"])
        self.assertEqual(err_result["resultType"], "complete")
        call_errs = list(_validator("CallToolResult").iter_errors(err_result))
        self.assertEqual(call_errs, [])

    def test_serve_stdio_legacy_2025_handshake_preserves_legacy_shapes(self):
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "legacy-test", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_rules", "arguments": {"code": "NONEXISTENT"}},
            },
        ]
        responses = _rpc_session(messages)
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(responses[1]["result"], {})
        self.assertNotIn("cacheScope", responses[2]["result"])
        self.assertNotIn("ttlMs", responses[2]["result"])
        self.assertNotIn("resultType", responses[2]["result"])
        self.assertTrue(responses[3]["result"]["isError"])
        self.assertNotIn("resultType", responses[3]["result"])

    def test_negative_controls_schema_validator_catches_missing_and_wrong_types(self):
        # Missing required fields MUST fail
        self.assertTrue(
            list(_validator("DiscoverResult").iter_errors({"resultType": "complete", "supportedVersions": ["2026-07-28"], "capabilities": {}}))
        )
        self.assertTrue(list(_validator("ListToolsResult").iter_errors({"tools": []})))
        self.assertTrue(
            list(_validator("CallToolResult").iter_errors({"isError": True, "content": [{"type": "text", "text": "err"}]}))
        )
        # Wrong types MUST fail
        self.assertTrue(
            list(
                _validator("ListToolsResult").iter_errors(
                    {"resultType": "complete", "cacheScope": "global", "ttlMs": 0, "tools": []}
                )
            )
        )
        self.assertTrue(
            list(
                _validator("ListToolsResult").iter_errors(
                    {"resultType": "complete", "cacheScope": "private", "ttlMs": -5, "tools": []}
                )
            )
        )


_NONCOMPLIANT_2026_SERVER = r'''
import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if "id" not in q:
        continue
    m = q["method"]
    seq = q["id"]
    if m == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "error": {"code": -32601, "message": "use discover"}}), flush=True)
    elif m == "server/discover":
        # Deliberately omits cacheScope and ttlMs
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {
            "resultType": "complete",
            "supportedVersions": ["2026-07-28"],
            "capabilities": {"tools": {}},
            "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "partial-2026", "version": "1.0"}},
        }}), flush=True)
    elif m == "tools/list":
        # Paginated 2-page response deliberately omitting resultType, cacheScope, ttlMs
        cursor = (q.get("params") or {}).get("cursor")
        if not cursor:
            res = {"tools": [{"name": "a", "description": "A", "inputSchema": {"type": "object"}}], "nextCursor": "p2"}
        else:
            res = {"tools": [{"name": "b", "description": "B", "inputSchema": {"type": "object"}}]}
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": res}), flush=True)
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": seq, "result": {}}), flush=True)
'''


class ThirdParty2026CompatHintTests(unittest.TestCase):
    def test_compliant_2026_server_has_zero_proto006_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "ok.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "ok2026": {
                                "command": sys.executable,
                                "args": [FAKE_SERVER, "--mode", "stateless-2026"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            probes = probe_configs([load_custom_config(cfg_path)], server=None, timeout=10.0, jobs=1, deep=True)
            self.assertTrue(probes[0].ok, probes[0].error)
            self.assertEqual(probes[0].protocol_compat_warnings, {})
            self.assertFalse([i for i in probe_issues(probes) if i.code == "PROTO006"])

    def test_noncompliant_2026_server_emits_single_deduped_proto006_and_preserves_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srv = root / "partial2026.py"
            srv.write_text(_NONCOMPLIANT_2026_SERVER, encoding="utf-8")
            cfg_path = root / "cfg.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "partial": {"command": sys.executable, "args": ["-I", str(srv)]}
                        }
                    }
                ),
                encoding="utf-8",
            )
            probes = probe_configs([load_custom_config(cfg_path)], server=None, timeout=10.0, jobs=1, deep=False)
            self.assertTrue(probes[0].ok, probes[0].error)
            self.assertEqual(probes[0].protocol_version, MCP_PROTOCOL_VERSION)
            self.assertEqual(probes[0].pages, 2)
            # Deduplicated across 2 pages!
            self.assertEqual(
                probes[0].protocol_compat_warnings,
                {
                    "server/discover": ["cacheScope", "ttlMs"],
                    "tools/list": ["cacheScope", "resultType", "ttlMs"],
                },
            )
            # Internal telemetry must NOT leak into public HandshakeResult.to_dict()
            self.assertNotIn("protocol_compat_warnings", probes[0].to_dict())

            issues = [i for i in probe_issues(probes) if i.code == "PROTO006"]
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].severity, "warning")
            self.assertIn("server/discover", issues[0].message)
            self.assertIn("tools/list", issues[0].message)
            self.assertIn("cacheScope", issues[0].message)
            self.assertIn("resultType", issues[0].message)
            self.assertIn("ttlMs", issues[0].message)

            # Non-strict CLI exit code stays 0; --strict returns 1
            proc_default = subprocess.run(
                [sys.executable, "-m", "mcp_remedy", "check", "--file", str(cfg_path), "--probe", "--json"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(proc_default.returncode, 0, proc_default.stdout + proc_default.stderr)
            doc = json.loads(proc_default.stdout)
            self.assertEqual(doc["summary"]["errors"], 0)
            self.assertEqual([i["code"] for i in doc["issues"] if i["code"] == "PROTO006"], ["PROTO006"])

            proc_strict = subprocess.run(
                [sys.executable, "-m", "mcp_remedy", "check", "--file", str(cfg_path), "--probe", "--strict", "--json"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(proc_strict.returncode, 1)

    def test_legacy_protocol_server_never_triggers_proto006(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "legacy.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "legacy": {
                                "command": sys.executable,
                                "args": [FAKE_SERVER, "--mode", "healthy"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            probes = probe_configs([load_custom_config(cfg_path)], server=None, timeout=10.0, jobs=1, deep=False)
            self.assertTrue(probes[0].ok, probes[0].error)
            self.assertEqual(probes[0].protocol_version, "2024-11-05")
            self.assertEqual(probes[0].protocol_compat_warnings, {})
            self.assertFalse([i for i in probe_issues(probes) if i.code == "PROTO006"])


if __name__ == "__main__":
    unittest.main()
