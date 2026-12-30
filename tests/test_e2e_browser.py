"""Repeatable Playwright browser E2E regression tests for the v2.0 Web Control Plane.

Uses installed Microsoft Edge (channel="msedge") or Chromium when available, and skips
cleanly in headless CI environments without Playwright or browser binaries.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from mcp_remedy.dashboard import LocalServer
from mcp_remedy.dashboard_data import Dashboard
from mcp_remedy.discovery import discover_configs, load_custom_config

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py").resolve())
REQUIRE_E2E = os.environ.get("MCP_REMEDY_REQUIRE_E2E") == "1"


def _launch_browser(pw):
    for channel in ("msedge", "chrome", None):
        with contextlib.suppress(Exception):
            if channel:
                return pw.chromium.launch(channel=channel, headless=True)
            return pw.chromium.launch(headless=True)
    return None


@unittest.skipIf(
    sync_playwright is None and not REQUIRE_E2E,
    "playwright not installed in this environment",
)
class DashboardBrowserE2ETests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

        # Two disjoint client configs: alpha ONLY in client A, beta ONLY in client B.
        # Directly guards against the matrix "-" phantom-target regression!
        self.cfg_a = self.root / "client_a.json"
        self.cfg_b = self.root / "client_b.json"
        self.cfg_a.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "alpha": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        self.cfg_b.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "beta": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateless-2026"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )

        model = Dashboard(
            lambda: [load_custom_config(self.cfg_a), load_custom_config(self.cfg_b)],
            allow_writes=True,
            allow_probes=True,
        )
        self.server = LocalServer(model)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_v2_matrix_inspector_drafts_stateless_and_create(self):
        if sync_playwright is None:
            self.fail("MCP_REMEDY_REQUIRE_E2E=1 set, but playwright is not installed")
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            if browser is None:
                if REQUIRE_E2E:
                    self.fail("MCP_REMEDY_REQUIRE_E2E=1 set, but no Chromium/Edge binary available")
                self.skipTest("No Chromium/Edge/Chrome browser binary available for Playwright")

            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                # Force English initially for deterministic assertions, then test 中文 toggle.
                page.add_init_script("localStorage.setItem('mcp-remedy-lang', 'en');")

                console_errors: list[str] = []
                page_errors: list[str] = []
                http_errors: list[str] = []
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else None,
                )
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "response",
                    lambda resp: http_errors.append(f"{resp.status} {resp.url}")
                    if resp.status >= 400
                    else None,
                )

                page.goto(self.server.link, wait_until="networkidle")
                page.wait_for_selector("table tbody tr")

                # 1) Matrix absent "-" cells MUST NOT render phantom buttons or status chips
                rows = page.locator("table tbody tr")
                self.assertEqual(rows.count(), 2)
                # Only 2 configured cells total across the 2x2 matrix -> exactly 2 Inspect buttons
                self.assertEqual(page.locator("[data-op='inspect']").count(), 2)
                self.assertEqual(page.locator("td.muted", has_text="—").count(), 2)
                # Status chip says "Valid" (not "OK")
                self.assertEqual(page.locator(".status-chip", has_text="Valid").count(), 2)

                # Toggle Chinese and verify "配置有效"
                page.click("#btn-lang")
                self.assertEqual(page.locator(".status-chip", has_text="配置有效").count(), 2)
                page.click("#btn-lang")

                # 2) Session Inspector MUST list ONLY 2 real targets (never 4!)
                page.click(".tab[data-tab='inspector']")
                page.wait_for_selector("#ins-target")
                target_options = page.locator("#ins-target option")
                self.assertEqual(target_options.count(), 2)

                # Connect to alpha (stateful) and test repeated tool call argument persistence
                page.select_option("#ins-target", "0::alpha")
                page.click("#ins-connect")
                page.wait_for_selector("#modal-footer .btn.primary")
                page.click("#modal-footer .btn.primary")
                page.wait_for_selector("#btn-run-tool")

                # Select echo tool and enter {"example": "repeat-me"} in Raw JSON mode
                page.locator(".list-item", has_text="echo").click()
                page.locator("#schema-form-host .subtab", has_text="Raw JSON").click()
                area = page.locator("#schema-form-host textarea")
                area.fill('{"example": "repeat-me"}')

                # First execution
                page.click("#btn-run-tool")
                page.wait_for_selector("#tool-result-host pre")
                res1 = page.locator("#tool-result-host pre").inner_text()
                self.assertIn("repeat-me", res1)
                self.assertIn("calls: 1", page.locator("#workspace").inner_text())

                # Second execution WITHOUT re-typing: args MUST persist (NOT reset to {})!
                self.assertIn(
                    "repeat-me", page.locator("#schema-form-host textarea").input_value()
                )
                page.click("#btn-run-tool")
                page.wait_for_function(
                    "() => document.querySelector('#workspace').innerText.includes('calls: 2')"
                )
                res2 = page.locator("#tool-result-host pre").inner_text()
                self.assertIn("repeat-me", res2)
                self.assertNotIn('"{}"', res2)

                # 3) Switch to beta (stateless 2026-07-28) & verify MRTR input_required UI
                page.select_option("#ins-target", "1::beta")
                page.click("#ins-connect")
                page.wait_for_selector("#modal-footer .btn.primary")
                page.click("#modal-footer .btn.primary")
                page.wait_for_function(
                    "() => document.querySelector('#workspace').innerText.includes('2026-07-28')"
                )
                self.assertIn("stateless", page.locator("#workspace").inner_text())

                page.locator(".list-item", has_text="ask_more").click()
                page.click("#btn-run-tool")
                page.wait_for_selector("#tool-result-host .pill.warn")
                self.assertIn("INPUT REQUIRED", page.locator("#tool-result-host").inner_text())

                # 4) Create custom server through Matrix "+ New server" modal
                page.click(".tab[data-tab='matrix']")
                page.wait_for_selector("#act-create")
                page.click("#act-create")
                page.wait_for_selector("#cr-name")
                page.select_option("#cr-target", "1")
                page.fill("#cr-name", "gamma")
                page.fill("#cr-command", sys.executable)
                page.click("#modal-footer .btn.primary")
                page.wait_for_selector("#btn-confirm-apply")
                page.click("#btn-confirm-apply")
                page.wait_for_function(
                    "() => document.querySelector('table tbody').innerText.includes('gamma')"
                )
                self.assertIn("gamma", load_custom_config(self.cfg_b).servers)

                self.assertEqual(console_errors, [])
                self.assertEqual(page_errors, [])
                self.assertEqual(http_errors, [])
            finally:
                browser.close()

    def test_v2_hardening_capabilities_diagnostics_and_edit_preview(self):
        """Task 06/07/08 Edge E2E: restricted targets disabled (zero 400), diagnostics detail, edit preview."""
        if sync_playwright is None:
            self.fail("MCP_REMEDY_REQUIRE_E2E=1 set, but playwright is not installed")

        proj = self.root / "workspace_hardening"
        proj.mkdir()
        # 1) Untrusted Codex project config
        (proj / ".codex").mkdir()
        (proj / ".codex" / "config.toml").write_text(
            "[mcp_servers.codex_proj]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps([FAKE_SERVER, '--mode', 'stateful'])}\n",
            encoding="utf8",
        )
        # 2) VS Code project config with undeclared input typo
        (proj / ".vscode").mkdir()
        (proj / ".vscode" / "mcp.json").write_text(
            json.dumps(
                {
                    "servers": {
                        "vs_typo": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"REVIEW_REGION": "${input:region_typo}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        # 3) Shared .mcp.json with diverging claude-code vs copilot interpretation (MCP015)
        (proj / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "shared_conflict": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"TAG": "${TAG:-claude_only_default}"},
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        # 4) Explicit trusted config with one valid server (with MODE=old) and one disabled server
        trusted = self.root / "trusted_mix.json"
        trusted.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "valid_srv": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER, "--mode", "stateful"],
                            "env": {"MODE": "old-ui-secret"},
                        },
                        "off_srv": {
                            "command": sys.executable,
                            "args": [FAKE_SERVER],
                            "disabled": True,
                        },
                    }
                }
            ),
            encoding="utf8",
        )

        def load_mix():
            return [load_custom_config(trusted), *discover_configs(workspace_only=True, workspace=proj)]

        dash = Dashboard(load_mix, allow_writes=True, allow_probes=True)
        http = LocalServer(dash)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.addCleanup(dash.close)

        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            if browser is None:
                if REQUIRE_E2E:
                    self.fail("MCP_REMEDY_REQUIRE_E2E=1 set, but no Chromium/Edge binary available")
                self.skipTest("No Chromium/Edge/Chrome browser binary available for Playwright")

            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.add_init_script("localStorage.setItem('mcp-remedy-lang', 'en');")
                console_errors: list[str] = []
                page_errors: list[str] = []
                http_errors: list[str] = []
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "response",
                    lambda resp: http_errors.append(f"{resp.status} {resp.url}")
                    if resp.status >= 400
                    else None,
                )

                page.goto(http.link, wait_until="networkidle")
                page.wait_for_selector("table tbody tr")

                # Matrix: restricted targets render disabled inspect button (data-op='inspect-blocked')
                self.assertGreaterEqual(page.locator("[data-op='inspect-blocked']").count(), 2)
                self.assertEqual(page.locator("[data-op='inspect']").count(), 1)

                # Diagnostics: shows MCP013, env.REVIEW_REGION, region_typo, 8 stages, and probeCoverage
                page.click(".tab[data-tab='diagnostics']")
                page.wait_for_selector(".panel-title")
                diag_text = page.locator("#workspace").inner_text()
                self.assertIn("MCP013", diag_text)
                self.assertIn("env.REVIEW_REGION", diag_text)
                self.assertIn("region_typo", diag_text)
                self.assertIn("executed=0", diag_text)
                self.assertIn("8-Stage Failure Diagnosis", diag_text)

                # Session Inspector: restricted targets disable #ins-connect and explain why in EN & ZH
                page.click(".tab[data-tab='inspector']")
                page.wait_for_selector("#ins-target")
                options = page.locator("#ins-target option").all_text_contents()
                for srv_label in ("codex_proj", "vs_typo", "shared_conflict", "off_srv"):
                    match = next(o for o in options if srv_label in o)
                    page.locator("#ins-target").select_option(label=match)
                    self.assertFalse(
                        page.locator("#ins-connect").is_enabled(),
                        f"Expected Connect disabled for {srv_label}",
                    )
                    banner_en = page.locator("#ins-blocked-banner").inner_text()
                    self.assertTrue(len(banner_en.strip()) > 10)

                # Toggle Chinese and verify localized banner
                page.click("#btn-lang")
                banner_zh = page.locator("#ins-blocked-banner").inner_text()
                self.assertIn("下一步", banner_zh)
                page.click("#btn-lang")

                # Valid server still connects and runs tool twice preserving arguments
                valid_opt = next(o for o in options if "valid_srv" in o)
                page.locator("#ins-target").select_option(label=valid_opt)
                self.assertTrue(page.locator("#ins-connect").is_enabled())
                page.click("#ins-connect")
                page.wait_for_selector("#modal-footer .btn.primary")
                page.click("#modal-footer .btn.primary")
                page.wait_for_selector("#btn-run-tool")
                page.locator(".list-item", has_text="echo").click()
                page.locator("#schema-form-host .subtab", has_text="Raw JSON").click()
                page.locator("#schema-form-host textarea").fill('{"keep": "yes"}')
                page.click("#btn-run-tool")
                page.wait_for_selector("#tool-result-host pre")
                page.click("#btn-run-tool")
                page.wait_for_function(
                    "() => document.querySelector('#workspace').innerText.includes('calls: 2')"
                )
                self.assertIn("yes", page.locator("#tool-result-host pre").inner_text())

                # Matrix Edit on valid_srv: change MODE -> preview shows env.MODE modified without plaintext!
                page.click(".tab[data-tab='matrix']")
                page.wait_for_selector("table tbody tr")
                page.locator("table tbody tr", has_text="valid_srv").locator("[data-op='edit']").click()
                page.wait_for_selector("#ed-env-list .kv-row input")
                env_val_input = page.locator("#ed-env-list .kv-row input").nth(1)
                env_val_input.fill("new-ui-secret")
                page.click("#modal-footer .btn.primary")
                page.wait_for_selector("#btn-confirm-apply")
                preview_text = page.locator("#modal-body").inner_text()
                self.assertIn("env.MODE", preview_text)
                self.assertIn("modified", preview_text)
                self.assertNotIn("old-ui-secret", preview_text)
                self.assertNotIn("new-ui-secret", preview_text)
                page.click("#modal-footer .btn:not(.primary)")

                self.assertEqual(console_errors, [])
                self.assertEqual(page_errors, [])
                self.assertEqual(http_errors, [])
            finally:
                browser.close()

    def test_v21_tool_visibility_parity_and_manual_refresh_diff(self):
        """Tasks 06 & 08 Edge E2E: Web/CLI/MCP visibility parity, XSS escaping, Unknown!=0, and manual refresh diff."""
        if sync_playwright is None:
            self.fail("MCP_REMEDY_REQUIRE_E2E=1 set, but playwright is not installed")

        from mcp_remedy.service import RemedyService

        dyn_py = self.root / "dyn_e2e.py"
        dyn_py.write_text(
            r'''
import json, sys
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
    m, seq = q["method"], q["id"]
    with open(events_file, "a", encoding="utf8") as ef:
        ef.write(m + "\n")
    if m == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":seq,"result":{
            "protocolVersion":"2025-11-25",
            "serverInfo":{"name":"dyn-e2e","version":"1.0"},
            "capabilities":{"tools":{}},
        }}), flush=True)
    elif m == "tools/list":
        st = json.loads(state_file.read_text(encoding="utf8"))
        if st.get("fail"):
            print(json.dumps({"jsonrpc":"2.0","id":seq,"error":{"code":-32000,"message":"refresh failed"}}), flush=True)
            continue
        tools = [{"name": n, "description": f"Synthetic {n}", "inputSchema": {"type": "object"}} for n in st["tools"]]
        print(json.dumps({"jsonrpc":"2.0","id":seq,"result":{"tools":tools}}), flush=True)
    else:
        print(json.dumps({"jsonrpc":"2.0","id":seq,"result":{}}), flush=True)
''',
            encoding="utf8",
        )
        state_file = self.root / "e2e_tools.json"
        events_file = self.root / "e2e_events.log"
        state_file.write_text(json.dumps({"tools": ["read", "write"]}), encoding="utf8")

        home_dir = self.root / "e2e_home"
        codex_cfg = home_dir / ".codex" / "config.toml"
        codex_cfg.parent.mkdir(parents=True, exist_ok=True)
        codex_cfg.write_text(
            "[mcp_servers.docs]\n"
            f"command = {json.dumps(sys.executable)}\n"
            f"args = {json.dumps(['-I', str(dyn_py), str(state_file), str(events_file)])}\n"
            'enabled_tools = ["read", "write"]\n'
            'disabled_tools = ["write"]\n',
            encoding="utf8",
        )
        gemini_cfg = home_dir / ".gemini" / "settings.json"
        gemini_cfg.parent.mkdir(parents=True, exist_ok=True)
        gemini_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "docs": {
                            "command": sys.executable,
                            "args": ["-I", str(dyn_py), str(state_file), str(events_file)],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        custom_cfg = self.root / "custom_unsup.json"
        custom_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "custom_srv": {
                            "command": sys.executable,
                            "args": ["-I", str(dyn_py), str(state_file), str(events_file)],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        env = {
            **os.environ,
            "HOME": str(home_dir),
            "USERPROFILE": str(home_dir),
            "CODEX_HOME": str(home_dir / ".codex"),
        }

        def load_v21():
            return [
                *discover_configs(clients=["codex", "gemini-cli"], home=home_dir, env=env),
                load_custom_config(custom_cfg),
            ]

        # 1) Service/MCP baseline verdict for parity check (static, zero probes)
        svc = RemedyService()
        self.addCleanup(svc.close)
        mcp_static = svc.explain(load_v21(), why_tool="write")
        mcp_by_cid = {d["client_id"]: d for d in mcp_static["diagnoses"]}
        self.assertEqual(
            mcp_by_cid["codex"]["tool_query"]["verdict"],
            "not_probed_excluded_by_config",
        )
        self.assertFalse(events_file.exists())

        dash = Dashboard(load_v21, allow_writes=False, allow_probes=True)
        http = LocalServer(dash)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.addCleanup(dash.close)

        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            if browser is None:
                if REQUIRE_E2E:
                    self.fail("MCP_REMEDY_REQUIRE_E2E=1 set, but no Chromium/Edge binary available")
                self.skipTest("No Chromium/Edge/Chrome browser binary available for Playwright")

            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.add_init_script("localStorage.setItem('mcp-remedy-lang', 'en');")
                console_errors: list[str] = []
                page_errors: list[str] = []
                http_errors: list[str] = []
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "response",
                    lambda resp: http_errors.append(f"{resp.status} {resp.url}")
                    if resp.status >= 400
                    else None,
                )

                page.goto(http.link, wait_until="networkidle")
                page.click(".tab[data-tab='diagnostics']")
                page.wait_for_selector("#tool-visibility-panel")

                # Static query MUST NOT trigger live probes and MUST match MCP static verdict!
                page.fill("#why-tool-input", "write")
                page.click("#btn-why-tool")
                page.wait_for_selector("[data-why-tool-card='codex::docs']")
                self.assertFalse(events_file.exists())
                codex_static_txt = page.locator("[data-why-tool-card='codex::docs']").inner_text()
                self.assertIn("not_probed_excluded_by_config", codex_static_txt)
                self.assertIn("mcp_servers.docs.disabled_tools", codex_static_txt)

                # Untrusted XSS tool name MUST be escaped safely with zero console/page errors
                xss_name = "<img src=x onerror=alert(1)>"
                page.fill("#why-tool-input", xss_name)
                page.click("#btn-why-tool")
                page.wait_for_function(
                    "() => document.querySelector('#tool-visibility-panel').innerText.includes('<img src=x')"
                )
                self.assertEqual(page.locator("#tool-visibility-panel img").count(), 0)

                # Run live probes explicitly via top bar Run probes + modal confirm
                page.click("#btn-probe")
                page.wait_for_selector("#modal-footer .btn.primary")
                page.click("#modal-footer .btn.primary")
                page.wait_for_function(
                    "() => document.querySelector('#tool-visibility-panel').innerText.includes('Live probe')"
                )

                # Query 'write' after live probe -> verify Codex=1, Gemini=2, Custom=Unknown (NEVER 0!)
                page.fill("#why-tool-input", "write")
                page.click("#btn-why-tool")
                page.wait_for_selector("[data-why-tool-card='codex::docs']")

                codex_card = page.locator("[data-vis-card='codex::docs']")
                self.assertEqual(codex_card.locator("[data-vis-raw]").inner_text().strip(), "2")
                self.assertEqual(codex_card.locator("[data-vis-kept]").inner_text().strip(), "1")
                self.assertIn("returned_and_excluded_by_config", codex_card.inner_text())
                self.assertIn("mcp_servers.docs.disabled_tools", codex_card.inner_text())
                self.assertIn("Unverified", codex_card.inner_text())

                gemini_card = page.locator("[data-vis-card='gemini-cli::docs']")
                self.assertEqual(gemini_card.locator("[data-vis-raw]").inner_text().strip(), "2")
                self.assertEqual(gemini_card.locator("[data-vis-kept]").inner_text().strip(), "2")
                self.assertIn("returned_and_allowed_by_config", gemini_card.inner_text())

                custom_card = page.locator("[data-vis-card='custom::custom_srv']")
                self.assertEqual(custom_card.locator("[data-vis-raw]").inner_text().strip(), "2")
                self.assertEqual(custom_card.locator("[data-vis-kept]").inner_text().strip(), "Unknown")

                # Verify parity with live MCP check_configs(probe=True, why_tool='write')
                mcp_live = svc.check(load_v21(), probe=True, why_tool="write")
                mcp_live_codex = next(
                    d for d in mcp_live["diagnoses"] if d["client_id"] == "codex"
                )
                self.assertEqual(
                    mcp_live_codex["tool_query"]["verdict"],
                    "returned_and_excluded_by_config",
                )
                self.assertEqual(mcp_live_codex["tool_visibility"]["estimated_kept_count"], 1)

                # Toggle Chinese and verify localized visibility UI (positive Chinese copy + zero English prose + zero re-probes!)
                events_before_lang = len(events_file.read_text(encoding="utf8").splitlines())
                page.click("#btn-lang")
                zh_panel = page.locator("#tool-visibility-panel").inner_text()
                self.assertIn("工具可见性与过滤分析", zh_panel)
                self.assertIn("未知", custom_card.locator("[data-vis-kept]").inner_text())
                # Positive Chinese assertions for conclusions, next steps, no-filter basis, and cross-client contrast
                codex_zh_summary = codex_card.locator("[data-why-summary]").inner_text()
                codex_zh_next = codex_card.locator("[data-why-next]").inner_text()
                codex_zh_contrast = codex_card.locator("[data-vis-contrast]").inner_text()
                gemini_zh_basis = gemini_card.locator("[data-vis-basis]").inner_text()
                gemini_zh_summary = gemini_card.locator("[data-why-summary]").inner_text()
                custom_zh_basis = custom_card.locator("[data-vis-basis]").inner_text()
                self.assertIn("服务端已返回工具「write」", codex_zh_summary)
                self.assertIn("mcp_servers.docs.disabled_tools", codex_zh_summary)
                self.assertIn("修改过滤前请先确认", codex_zh_next)
                self.assertIn("服务已返回", codex_zh_contrast)
                self.assertIn("未验证是否为同一后端", codex_zh_contrast)
                self.assertIn("未设置单服务工具过滤字段", gemini_zh_basis)
                self.assertIn("服务端已唯一返回工具「write」", gemini_zh_summary)
                self.assertIn("未绑定已验证的客户端配置规范", custom_zh_basis)
                # Zero English explanation prose leakage in Chinese mode
                for leaked in (
                    "Server returned",
                    "No per-server tool filter",
                    "Confirm whether excluding",
                    "If AI still cannot see",
                    "Standalone custom config file",
                    "returned=yes",
                ):
                    self.assertNotIn(leaked, zh_panel)
                # Exact machine codes & field names preserved in Chinese mode
                self.assertIn("returned_and_excluded_by_config", zh_panel)
                self.assertIn("returned_and_allowed_by_config", zh_panel)
                self.assertIn("mcp_servers.docs.disabled_tools", zh_panel)

                # Toggle back to English -> EN prose returns, then back to ZH -> ZH prose syncs, ZERO extra probes!
                page.click("#btn-lang")
                en_panel_after = page.locator("#tool-visibility-panel").inner_text()
                self.assertIn("Server returned 'write'", en_panel_after)
                self.assertIn("No per-server tool filter fields", en_panel_after)
                self.assertIn("returned=yes", en_panel_after)

                page.click("#btn-lang")
                zh_panel_again = page.locator("#tool-visibility-panel").inner_text()
                self.assertIn("服务端已返回工具「write」", zh_panel_again)
                self.assertNotIn("Server returned", zh_panel_again)
                self.assertEqual(
                    len(events_file.read_text(encoding="utf8").splitlines()),
                    events_before_lang,
                )
                page.click("#btn-lang")

                # Task 08: Session Inspector manual Refresh tools + before/after diff + stale banner
                page.click(".tab[data-tab='inspector']")
                page.wait_for_selector("#ins-target")
                page.select_option("#ins-target", "0::docs")
                page.click("#ins-connect")
                page.wait_for_selector("#modal-footer .btn.primary")
                page.click("#modal-footer .btn.primary")
                page.wait_for_selector("#ins-refresh-tools")
                self.assertTrue(page.locator("#ins-tools-observed").is_visible())

                # Mutate server tools without restarting process -> click Refresh tools -> verify diff
                state_file.write_text(json.dumps({"tools": ["read", "deploy"]}), encoding="utf8")
                page.click("#ins-refresh-tools")
                page.wait_for_selector("#ins-tools-diff")
                diff_txt = page.locator("#ins-tools-diff").inner_text()
                self.assertIn("+ deploy", diff_txt)
                self.assertIn("- write", diff_txt)
                self.assertIn("= read", diff_txt)

                # Simulate refresh failure -> stale banner appears AND previous tools remain!
                state_file.write_text(json.dumps({"fail": True}), encoding="utf8")
                page.click("#ins-refresh-tools")
                page.wait_for_selector("#ins-tools-stale-banner")
                self.assertIn("stale", page.locator("#ins-tools-stale-banner").inner_text().lower())
                self.assertIn("deploy", page.locator(".list-col").inner_text())
                self.assertIn("read", page.locator(".list-col").inner_text())

                self.assertEqual(console_errors, [])
                self.assertEqual(page_errors, [])
                self.assertEqual(http_errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
