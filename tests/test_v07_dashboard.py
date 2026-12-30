"""Local HTTP requests against temporary dashboards. No desktop or real profiles needed."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch

from mcp_remedy.cli import main
from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import load_custom_config
from mcp_remedy.models import HandshakeResult, ToolSchema


class DashboardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "private-location.json"
        self.secret = "private-sentinel-1234567890"
        self.write({"command": sys.executable, "env": {"API_KEY": self.secret}})
        self.model = Dashboard(lambda: [load_custom_config(self.path)])
        self.http = LocalServer(self.model)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(
            target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.http.shutdown)

    def write(self, spec):
        self.path.write_text(json.dumps({"mcpServers": {"demo": spec}}), encoding="utf8")

    def call(
        self,
        path="/api/state",
        params=None,
        *,
        method="POST",
        custom=None,
        status=200,
        raw=None,
    ):
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=8)
        try:
            headers = {
                "Origin": self.http.origin,
                "Authorization": "Bearer " + self.http.token,
                "Content-Type": "application/json",
            }
            headers.update(custom or {})
            headers = {k: v for k, v in headers.items() if v is not None}
            body = (
                raw
                if raw is not None
                else json.dumps(
                    params if params is not None else {"revision": self.model.revision}
                )
            )
            conn.request(method, path, headers=headers, body=body if method == "POST" else None)
            r = conn.getresponse()
            body = r.read().decode()
            self.assertEqual(r.status, status, body[:140])
            self.assertNotIn(self.http.token, body)
            self.assertNotIn(self.secret, body)
            self.assertNotIn(self.path.name, body)
            self.assertNotIn("Access-Control-Allow-Origin", r.headers)
            return body, r.headers
        finally:
            conn.close()

    def state(self):
        return json.loads(self.call()[0])

    def test_loopback_link_and_shell(self):
        self.assertEqual(self.http.server_address[0], "127.0.0.1")
        self.assertIn("/#", self.http.link)
        self.assertGreaterEqual(len(self.http.token), 40)
        body, headers = self.call("/", method="GET", custom={"Authorization": None})
        self.assertIn("MCP Remedy", body)
        self.assertNotIn("__NONCE__", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertIn("script-src 'nonce-", headers["Content-Security-Policy"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.call("/api/state", method="GET", status=404)
        self.call("/?token=x", method="GET", status=404)
        self.call("/", method="GET", custom={"Host": "example.test"}, status=403)

    def test_missing_or_wrong_origin_and_token(self):
        for custom in (
            {"Origin": None},
            {"Origin": "null"},
            {"Origin": "https://invalid.test"},
            {"Authorization": None},
            {"Authorization": "Bearer wrong"},
            {"Host": "localhost"},
        ):
            self.call(custom=custom, status=403)

    def test_only_known_actions_and_small_json(self):
        for path in (
            "/api/export/json",
            "/../config",
            "/api/probe?file=a",
        ):
            self.call(path, status=404)
        self.call(custom={"Content-Type": "text/plain"}, status=400)
        for raw in ("{", "[]", '{"id":0,"id":1}', "null"):
            self.call(raw=raw, status=400)
        self.call(raw="a" * 1025, status=413)

    def enable_edits(self):
        self.other = self.root / "other.json"
        self.other.write_text('{"mcpServers":{}}')
        self.write(
            {
                "command": " example ",
                "args": ["--token", self.secret],
                "env": {"API_KEY": self.secret},
            }
        )
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(f) for f in (self.path, self.other)], allow_writes=True
        )

    def preview(self, op, target=0, status=200, **args):
        data = {"revision": self.model.revision, "dry_run": True, "target": target, **args}
        body, _ = self.call("/api/" + op, data, status=status)
        if status == 200:
            return json.loads(body)

    def apply(self, op, ticket, status=200):
        body, _ = self.call(
            "/api/" + op,
            {"revision": self.model.revision, "confirm": True, "ticket": ticket},
            status=status,
        )
        if status == 200:
            return json.loads(body)

    def test_write_gates(self):
        paths = ["/api/" + op for op in ("toggle", "remove", "fix", "add", "sync", "restore")]
        for path in paths:
            self.call(path, status=403)
            self.call(path, raw="", status=403)
            self.call(path, method="GET", status=403)
        self.enable_edits()
        for path in paths:
            self.call(path, status=403)
            self.call(path, {"revision": "old", "confirm": True}, status=409)
            for custom in (
                {"Origin": None},
                {"Origin": "null"},
                {"Host": "localhost"},
                {"Authorization": None},
                {"Authorization": "Bearer bad"},
            ):
                self.call(path, custom=custom, status=403)
        self.assertFalse(list(self.root.glob("*.bak.*")))
        for index in (-1, 2, False, self.path.name):
            self.preview("fix", target=index, status=400)
            self.preview("remove", row=index, status=400)
        self.preview("sync", source=0, row=0, status=400)
        self.preview("add", template="untrusted", status=400)
        self.preview("add", template="github", name="demo", status=422)
        self.preview("restore", backup=str(self.other), status=400)

    def test_stale_and_cross_operation_tickets(self):
        self.enable_edits()
        ticket = self.preview("toggle", row=0)["ticket"]
        self.apply("remove", ticket, 409)
        self.apply("toggle", "bogus", 409)
        self.call("/api/refresh")
        self.apply("toggle", ticket, 409)
        ticket = self.preview("sync", target=1, source=0, row=0)["ticket"]
        self.write({"command": "changed"})
        self.apply("sync", ticket, 409)
        self.preview("remove", row=0, status=409)
        self.call("/api/refresh")
        ticket = self.preview("remove", row=0)["ticket"]
        self.write({"command": "newer"})
        self.apply("remove", ticket, 409)
        self.assertFalse(list(self.root.glob("*.bak.*")))

    def test_write_workflows_and_reversible_restore(self):
        self.enable_edits()
        self.assertTrue(self.state()["allowWrites"])
        self.assertEqual(len(self.state()["templates"]), 10)
        for template in self.state()["templates"]:
            self.assertTrue(self.preview("add", template=template["name"])["ticket"])
        self.assertFalse(list(self.root.glob("*.bak.*")))

        def change(op, target=0, **params):
            old = self.model.revision
            path = (self.path, self.other)[target]
            before = path.read_bytes()
            count = len(self.state()["backups"])
            result = self.preview(op, target, **params)
            self.assertEqual(path.read_bytes(), before)
            new = self.apply(op, result["ticket"])
            self.assertNotEqual(old, new["revision"])
            self.assertEqual(len(new["backups"]), count + 1)
            self.assertIn(
                before, [p.read_bytes() for p in self.root.glob(path.name + ".bak.*")]
            )
            self.apply(op, result["ticket"], 409)
            return result["preview"][0]

        with patch("subprocess.Popen") as launch:
            self.assertTrue(change("toggle", row=0)["after"]["disabled"])
            self.assertEqual(self.state()["active"], 0)
            self.assertFalse(change("toggle", row=0)["after"]["disabled"])
            fix = change("fix")
            self.assertEqual((fix["before"], fix["after"]), (" example ", "example"))
            sync = change("sync", target=1, source=0, row=0)
            self.assertIn("REDACTED", sync["after"]["args"][1])
            self.assertEqual(
                load_custom_config(self.other).servers["demo"].args[-1], self.secret
            )
            change(
                "add",
                target=1,
                template="github",
                name="test",
                args=["one"],
                env=["API_KEY=" + self.secret],
            )
            self.assertEqual(
                load_custom_config(self.other).servers["test"].env["API_KEY"], self.secret
            )
            original = self.path.read_bytes()
            change("remove", row=0)
            removed = self.path.read_bytes()
            idx = next(i for i, b in enumerate(self.state()["backups"]) if b["target"] == 0)
            self.preview("restore", target=1, backup=idx, status=400)
            change("restore", backup=idx)
            self.assertEqual(self.path.read_bytes(), original)
            idx = next(i for i, b in enumerate(self.state()["backups"]) if b["target"] == 0)
            change("restore", backup=idx)
            self.assertEqual(self.path.read_bytes(), removed)
            launch.assert_not_called()

    def test_changed_backup_is_rejected(self):
        self.enable_edits()
        self.apply("toggle", self.preview("toggle", row=0)["ticket"])
        ticket = self.preview("restore", backup=0)["ticket"]
        next(self.root.glob("*.bak.*")).write_text("{}")
        self.apply("restore", ticket, 409)
        self.assertTrue(load_custom_config(self.path).servers["demo"].disabled)

    def test_no_background_launch_or_write(self):
        before = self.path.read_bytes()
        with patch("subprocess.Popen") as launch:
            self.state()
            self.call(
                "/api/probe", {"confirm": True, "revision": self.model.revision}, status=403
            )
            self.call("/api/refresh")
            launch.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_read_only_snapshot_changes_on_refresh(self):
        old = self.state()
        self.assertFalse(old["allowProbes"])
        self.assertEqual(len(old["registry"]), 17)
        self.assertIn("SEC001", [issue["code"] for issue in old["issues"]])
        self.write({"command": sys.executable, "disabled": True})
        self.assertEqual(self.state(), old)
        fresh = json.loads(self.call("/api/refresh")[0])
        self.assertNotEqual(old["revision"], fresh["revision"])
        self.assertEqual(fresh["active"], 0)
        self.call("/api/export/md", {"revision": old["revision"]}, status=409)
        with self.model.lock:
            self.call(status=409)

    def test_reports_drop_paths_commands_and_untrusted_probe_output(self):
        name = "visible"
        self.model.probes = [
            HandshakeResult(
                name,
                "custom",
                "stdio",
                False,
                5,
                stderr="private-stderr",
                error="server-controlled",
                server_version="private-version",
            ),
            HandshakeResult(
                name,
                "custom",
                "stdio",
                True,
                10,
                estimated_tokens=123,
                tools=[
                    ToolSchema("tool", description="private-description", estimated_tokens=123)
                ],
            ),
        ]
        for ext in ["html", "md", "sarif"]:
            text, h = self.call("/api/export/" + ext)
            self.assertIn("attachment", h["Content-Disposition"])
            for value in (
                "private-stderr",
                "private-description",
                "server-controlled",
                "private-version",
                self.root.name,
                "python.exe",
            ):
                self.assertNotIn(value, text)
            if ext == "sarif":
                payload = json.loads(text)
                self.assertEqual(payload["version"], "2.1.0")
                self.assertNotIn("originalUriBaseIds", payload["runs"][0])
                self.assertNotIn("file://", text)
            else:
                self.assertIn("123", text)
        self.assertEqual(self.state()["tokens"]["total"], 123)
        self.assertIn("PROBE001", [i["code"] for i in self.state()["issues"]])

    def test_demo_bypasses_discovery_and_live_probes(self):
        loader = Mock(side_effect=AssertionError("profile discovery"))
        self.http.model = self.model = Dashboard(loader, demo=True, allow_probes=True)
        demo = self.state()
        self.assertTrue(demo["demo"])
        self.assertFalse(demo["allowProbes"])
        self.assertEqual(len(demo["matrix"]["rows"]), 8)
        self.assertEqual(
            sum(row["tokens"] for row in demo["tokens"]["rows"]), demo["tokens"]["total"]
        )
        self.call("/api/refresh")
        self.call("/api/probe", {"revision": self.model.revision, "confirm": True}, status=403)
        for ext in ("html", "md"):
            self.assertIn("demo data", self.call("/api/export/" + ext)[0])
        self.assertTrue(
            json.loads(self.call("/api/export/sarif")[0])["runs"][0]["properties"]["demo"]
        )
        loader.assert_not_called()

    def test_compare_is_index_only_and_hides_values(self):
        second = self.root / "two.json"
        second.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "demo": {
                            "command": "private-command",
                            "env": {"API_KEY": "private-env"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(p) for p in (self.path, second)]
        )
        rev = self.model.revision
        text, _ = self.call("/api/diff", {"revision": rev, "pair": [0, 1]})
        self.assertEqual(json.loads(text)[0]["fields"], ["command", "env"])
        self.assertNotIn("private-", text)
        for pair in ([0, -1], [True, 1], [0, 2], ["file", 1], [], None):
            self.call("/api/diff", {"revision": rev, "pair": pair}, status=400)

    def test_live_requires_opt_in_confirmation_and_matching_scan(self):
        fake = Path(__file__).with_name("fake_mcp_server.py").resolve()
        self.write({"command": sys.executable, "args": [str(fake), "--mode", "deep"]})
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(self.path)], allow_probes=True
        )
        rev = self.model.revision
        with patch("subprocess.Popen") as launch:
            self.call("/api/probe", {"revision": rev}, status=403)
            self.call("/api/probe", {"revision": rev, "confirm": "true"}, status=403)
            self.call("/api/probe", {"revision": "wrong", "confirm": True}, status=409)
            launch.assert_not_called()
        data = json.loads(self.call("/api/probe", {"revision": rev, "confirm": True})[0])
        self.assertTrue(data["probes"][0]["ok"])
        self.assertEqual(data["probes"][0]["resources"], 2)
        self.assertGreater(data["tokens"]["total"], 0)
        self.assertFalse(json.loads(self.call("/api/refresh")[0])["probes"])

    def live(self, mode="inspector", **options):
        self.marker = self.root / "invoked"
        self.write(
            {
                "command": sys.executable,
                "args": [
                    str(Path(__file__).with_name("fake_mcp_server.py").resolve()),
                    "--mode",
                    mode,
                ],
                "env": {"FAKE_CALL_MARKER": str(self.marker), "FAKE_TOKEN": self.secret},
                **options,
            }
        )
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(self.path)], allow_probes=True
        )
        return {
            "revision": self.model.revision,
            "confirm": True,
            "client_id": "custom",
            "server_name": "demo",
            "tool_name": "echo",
            "arguments": {},
        }

    def test_every_disabled_action_denies_before_validation(self):
        for route in ("toggle", "remove", "add", "restore", "fix", "sync", "probe", "call"):
            with self.subTest(route=route):
                for raw in ("", "{", "a" * 1025, '{"confirm":true}'):
                    self.call("/api/" + route, raw=raw, status=403)
                self.call("/api/" + route, method="GET", status=403)

    def test_live_and_write_permissions_are_independent(self):
        self.enable_edits()
        for route in ("probe", "call"):
            self.call("/api/" + route, raw="{}", status=403)
        args = self.live()
        for route in ("toggle", "remove", "add", "restore", "fix", "sync"):
            self.call("/api/" + route, args, status=403)

    def test_all_post_limits(self):
        self.http.model = self.model = Dashboard(
            lambda: [load_custom_config(self.path)], allow_writes=True, allow_probes=True
        )
        for route in (
            "state",
            "refresh",
            "diff",
            "probe",
            "export/html",
            "export/md",
            "export/sarif",
        ):
            self.call("/api/" + route, raw=" " * 1025, status=413)
        for route in ("toggle", "remove", "add", "restore", "fix", "sync", "call"):
            self.call("/api/" + route, raw=" " * 65537, status=413)

    def test_ambiguous_post_headers(self):
        self.live()
        for header in (
            {"Content-Length": "+2"},
            {"Content-Length": "2_0"},
            {"Transfer-Encoding": ""},
        ):
            self.call("/api/call", raw="{}", custom=header, status=400)
        self.call("/api/call", raw="{}", custom={"Content-Length": "9" * 5000}, status=413)

    def test_duplicate_post_headers(self):
        self.live()
        base = {
            "Host": self.http.host,
            "Origin": self.http.origin,
            "Authorization": "Bearer " + self.http.token,
            "Content-Length": "2",
            "Content-Type": "application/json",
        }
        for duplicate, dup_value in base.items():
            with self.subTest(duplicate=duplicate):
                conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=3)
                try:
                    conn.putrequest("POST", "/api/call", skip_host=True)
                    for name, value in base.items():
                        conn.putheader(name, value)
                    conn.putheader(duplicate, dup_value)
                    conn.endheaders(b"{}")
                    response = conn.getresponse()
                    self.assertEqual(
                        response.status, 400 if duplicate.startswith("Content-") else 403
                    )
                    response.read()
                finally:
                    conn.close()

    def test_call_at_exact_body_limit(self):
        params = self.live()
        raw = json.dumps(params).encode().ljust(64 * 1024)
        result = json.loads(self.call("/api/call", raw=raw)[0])
        self.assertTrue(result["ok"])
        self.call("/api/call", raw=raw + b" ", status=413)

    def test_live_authentication(self):
        params = self.live()
        with patch("subprocess.Popen") as launch:
            for route in ("probe", "call"):
                for headers in (
                    {"Origin": None},
                    {"Origin": "null"},
                    {"Origin": "http://localhost"},
                    {"Host": "localhost"},
                    {"Authorization": None},
                    {"Authorization": "Bearer wrong"},
                ):
                    self.call("/api/" + route, params, custom=headers, status=403)
            launch.assert_not_called()

    def test_call_requires_boolean_confirmation(self):
        params = self.live()
        for confirm in (False, None, "true", 1):
            self.call("/api/call", dict(params, confirm=confirm), status=403)
        del params["confirm"]
        self.call("/api/call", params, status=403)
        self.assertFalse(self.marker.exists())

    def test_call_stale_or_busy(self):
        params = self.live()
        with self.model.lock:
            self.call("/api/call", params, status=409)
        self.call("/api/refresh")
        self.call("/api/call", params, status=409)
        self.assertFalse(self.marker.exists())

    def test_call_rejects_changed_files(self):
        params = self.live()
        self.write({"command": "changed"})
        self.call("/api/call", params, status=409)
        self.path.unlink()
        self.call("/api/call", params, status=409)
        self.assertFalse(self.marker.exists())

    def test_call_rejects_unscanned_targets(self):
        params = self.live()
        with patch("subprocess.Popen") as launch:
            for invalid in (
                {"server_name": "missing"},
                {"client_id": "missing"},
                {"client_id": None},
                {"config_path": str(self.root / "other.json")},
                {"config_index": False},
                {"config_index": 1},
                {"command": "new"},
                {"url": "http://example.invalid"},
                {"tool_name": "\n"},
                {"tool_name": {}},
                {"server_name": []},
            ):
                self.call("/api/call", {**params, **invalid}, status=400)
            del params["client_id"]
            self.call("/api/call", params, status=400)
            launch.assert_not_called()

    def test_call_disabled_server(self):
        params = self.live(disabled=True)
        self.call("/api/call", params, status=400)
        self.assertFalse(self.marker.exists())

    def test_call_strict_arguments(self):
        params = self.live()
        for value in (None, [], 42, "{}", False):
            self.call("/api/call", dict(params, arguments=value), status=400)
        for invalid in ('{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}'):
            self.call("/api/call", raw=json.dumps(params).replace("{}", invalid), status=400)
        del params["arguments"]
        self.call("/api/call", params, status=400)
        self.assertFalse(self.marker.exists())

    def test_inspection_keeps_private_schemas_out_of_reports(self):
        params = self.live()
        self.assertEqual(self.state()["tools"], [])
        state = json.loads(
            self.call("/api/probe", {"revision": params["revision"], "confirm": True})[0]
        )
        self.assertEqual(len(state["tools"]), 2)
        tool = state["tools"][1]
        self.assertEqual(tool["tool_name"], "inspect <b>工具</b>")
        self.assertIn("REDACTED", tool["inputSchema"]["properties"]["apiKey"]["default"])
        self.assertNotIn("schema-private", json.dumps(state))
        for ext in ("md", "html", "sarif"):
            report = self.call("/api/export/" + ext)[0]
            self.assertNotIn("schema-private", report)
            self.assertNotIn("apiKey", report)
        self.assertFalse(self.marker.exists())
        self.assertEqual(json.loads(self.call("/api/refresh")[0])["tools"], [])

    def test_call_live_result_is_ephemeral(self):
        params = self.live()
        self.model.probe(params["revision"])
        params.update(
            tool_name="inspect <b>工具</b>",
            config_index=0,
            arguments={"text": "<b>message</b>" + "x" * 2000, "token": "personal-input"},
        )
        before = self.state()
        raw, headers = self.call("/api/call", params)
        data = json.loads(raw)
        self.assertEqual(
            set(data), {"ok", "latency_ms", "is_error", "content", "stderr", "error"}
        )
        self.assertTrue(data["ok"])
        self.assertGreater(data["latency_ms"], 0)
        self.assertFalse(data["is_error"])
        self.assertIn("<b>message</b>", data["content"][0]["text"])
        self.assertNotIn("personal-input", raw)
        self.assertTrue(self.marker.exists())
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(before, self.state())

    def test_call_config_selection_with_duplicate_clients(self):
        params = self.live()
        other = self.root / "other.json"
        other.write_bytes(self.path.read_bytes())
        self.model.configs.append(load_custom_config(other))
        self.call("/api/call", params, status=400)
        self.call(
            "/api/call", dict(params, config_index=1, config_path=str(self.path)), status=400
        )
        self.assertTrue(
            json.loads(self.call("/api/call", dict(params, config_index=1))[0])["ok"]
        )
        del params["client_id"]
        self.assertTrue(
            json.loads(self.call("/api/call", dict(params, config_path=str(other)))[0])["ok"]
        )

    def test_call_discovers_before_executing(self):
        params = self.live()
        data = json.loads(self.call("/api/call", dict(params, tool_name="missing"))[0])
        self.assertFalse(data["ok"])
        self.assertIn("Unknown tool", data["error"])
        self.assertFalse(self.marker.exists())

    def test_call_error_and_stderr_are_redacted(self):
        for mode in ("rpc-error", "tool-error"):
            data = json.loads(self.call("/api/call", self.live(mode))[0])
            self.assertFalse(data["ok"])
            self.assertTrue(data["is_error"])
            self.assertIn("REDACTED", data["stderr"])
            self.assertIn("REDACTED", data["error"] or str(data["content"]))

    def test_call_bounded_display(self):
        raw = self.call("/api/call", self.live("large"))[0]
        self.assertIn("[truncated]", raw)
        self.assertLess(len(raw), 20000)

    def test_call_media_summary(self):
        raw = self.call("/api/call", self.live("media"))[0]
        self.assertNotIn("QUJD", raw)
        self.assertEqual(json.loads(raw)["content"][0]["bytes"], 196608)

    def test_demo_has_no_call_access(self):
        self.http.model = self.model = Dashboard(Mock(), demo=True, allow_probes=True)
        self.assertEqual(self.state()["tools"], [])
        self.call("/api/call", raw="{}", status=403)

    def test_cli_no_browser_and_alias(self):
        with (
            patch("mcp_remedy.dashboard.webbrowser.open") as browser,
            patch.object(LocalServer, "serve_forever", side_effect=KeyboardInterrupt),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["dashboard", "--no-browser", "--demo"]), 0)
            browser.assert_not_called()
            self.assertIn("http://127.0.0.1:", output.getvalue())
            self.assertEqual(main(["ui", "--demo"]), 0)
            browser.assert_called_once()
            for args in (
                ["--port", "65536"],
                ["--port", "-1"],
                ["--demo", "--file", "other.json"],
                ["--allow-probes", "--demo"],
                ["--allow-writes", "--demo"],
            ):
                self.assertEqual(main(["ui", *args]), 2)
