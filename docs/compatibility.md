# Client Compatibility & Verification Evidence · 客户端兼容性与验证证据

This document records configuration schema coverage, toggle semantics, and **factual verification evidence** across all 17 supported AI clients.

> **Evidence integrity rule / 证据原则**: Mock MCP servers, synthetic fixtures, and self-hosted `mcp-remedy serve` process tests are **never** counted as third-party host actual loads or real tool calls. Where a third-party binary or real host session was not available in the local verification environment, the cell is explicitly marked **`Unverified / 未验证`**.

## 4-Column Verification Matrix (17 Clients)

Verification environment for latest run: **Windows 11 (`win32`), Python 3.12.10 & 3.14.10, date `2026-12-29`** (plus prior local real-config copy round-trip recorded on `2026-12-28`, without modifying real user configs).

| Client (`client_id`) | Config Format & Toggle (`clients`) | 1. Fixture Parse / 样本解析 | 2. Real Config Copy Round-Trip / 真实配置副本往返 | 3. Host Actual Load / 宿主实际加载 | 4. Real Tool Call / 真实工具调用 |
| --- | --- | --- | --- | --- | --- |
| **[Codex CLI](https://developers.openai.com/codex/mcp/)** (`codex`) | TOML (`[mcp_servers.*]`), `entry_flag(enabled)` | **Verified** (`tests/fixtures/codex.toml`, `test_v05_install.py`, `test_v2_hardening.py`; Win11, 2026-12-29) | **Verified (copy only)** — local `~/.codex/config.toml` copied to temp dir, parsed & lossless edit round-trip passed (Win11, Python 3.12.10, 2026-12-28; CLI binary not on PATH, version unknown) | Unverified / 未验证 | Unverified / 未验证 |
| **[VS Code](https://code.visualstudio.com/docs/copilot/customization/mcp-servers)** (`vscode`) | JSONC (`servers`, `inputs[]`), `unsupported` | **Verified** (`tests/fixtures/vscode.jsonc`, `test_v201_compat.py`, `test_v2_hardening.py`; Win11, 2026-12-29) | Unverified / 未验证 (`code` CLI not on PATH; no real user config tested) | Unverified / 未验证 | Unverified / 未验证 |
| **[Claude Code](https://code.claude.com/docs/en/mcp)** (`claude-code`) | JSON (`mcpServers`), `unsupported` | **Verified** (`tests/fixtures/claude-code.json`, `test_v2_hardening.py` empty-string `${VAR:-default}`; Win11, 2026-12-29) | Unverified / 未验证 (`claude` CLI not on PATH; no real user config tested) | Unverified / 未验证 | Unverified / 未验证 |
| **Gemini CLI** (`gemini-cli`) | JSON (`mcpServers`), `exclude_list(mcp.excluded)` | **Verified** (`tests/fixtures/gemini-cli.json`, `test_v201_compat.py` `${VAR}`/`$VAR`/`%VAR%`; Win11, 2026-12-29) | **Verified (copy only)** — local `~/.gemini/settings.json` copied to temp dir, parsed & lossless edit round-trip passed (Win11, Python 3.12.10, 2026-12-28; CLI binary not on PATH, version unknown) | Unverified / 未验证 | Unverified / 未验证 |
| **[OpenCode](https://opencode.ai/docs/mcp-servers/)** (`opencode`) | JSONC (`mcp.servers` / `mcp`, `{env:VAR}`), `entry_flag(enabled)` | **Verified** (`tests/fixtures/opencode.jsonc`, `test_v2_hardening.py` OAuth `{env:VAR}` URL; Win11, 2026-12-29) | **Verified (copy only)** — local OpenCode config copied to temp dir, parsed & lossless edit round-trip passed (Win11, Python 3.12.10, 2026-12-28; CLI binary not on PATH, version unknown) | Unverified / 未验证 | Unverified / 未验证 |
| **Antigravity** (`antigravity`) | JSON (`mcpServers`, `serverUrl`), `entry_flag(disabled)` | **Verified** (`tests/fixtures/antigravity.json`, `test_v05_install.py`; Win11, 2026-12-29) | **Verified (copy only)** — local config copied to temp dir, parsed & lossless edit round-trip passed (Win11, Python 3.12.10, 2026-12-28; host version not recorded) | Unverified / 未验证 | Unverified / 未验证 |
| **Claude Desktop** (`claude-desktop`) | JSON (`mcpServers`), `unsupported` | **Verified** (`tests/fixtures/claude-desktop.json`, `test_v05_install.py`; Win11, 2026-12-29) | **Verified (copy only)** — local config copied to temp dir, parsed & lossless edit round-trip passed (Win11, Python 3.12.10, 2026-12-28; desktop version not recorded) | Unverified / 未验证 | Unverified / 未验证 |
| **Amazon Q CLI** (`amazon-q`) | JSON (`mcpServers`), `entry_flag(disabled)` | **Verified** (`tests/fixtures/amazon-q.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **Cline** (`cline`) | JSON (`mcpServers`), `entry_flag(disabled)` | **Verified** (`tests/fixtures/cline.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **[Continue](https://docs.continue.dev/customize/deep-dives/mcp)** (`continue`) | JSON (`experimental.modelContextProtocolServers`), `unsupported` | **Verified** (`tests/fixtures/continue.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **GitHub Copilot CLI** (`copilot`) | JSON (`mcpServers`, `tools`), `unsupported` | **Verified** (`tests/fixtures/copilot.json`, `test_v201_compat.py` shared `.mcp.json`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **Cursor** (`cursor`) | JSON (`mcpServers`), `unsupported` | **Verified** (`tests/fixtures/cursor.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **[Kiro](https://kiro.dev/docs/mcp/configuration/)** (`kiro`) | JSON (`mcpServers`), `entry_flag(disabled)` | **Verified** (`tests/fixtures/kiro.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **Roo Code** (`roo-code`) | JSON (`mcpServers`), `entry_flag(disabled)` | **Verified** (`tests/fixtures/roo-code.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **Trae** (`trae`) | JSON (`mcpServers`), `unsupported` | **Verified** (`tests/fixtures/trae.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **Windsurf** (`windsurf`) | JSON (`mcpServers`), `entry_flag(disabled)` | **Verified** (`tests/fixtures/windsurf.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |
| **[Zed](https://zed.dev/docs/ai/mcp)** (`zed`) | JSON (`context_servers`), `unsupported` | **Verified** (`tests/fixtures/zed.json`, `test_v05_install.py`; Win11, 2026-12-29) | Unverified / 未验证 | Unverified / 未验证 | Unverified / 未验证 |

### Scope Boundary: What Local Tests *Do* vs *Do Not* Prove

- **Verified locally (controlled self-hosted / synthetic environment)**:
  - All 17 client config formats pass automated discovery, dry-run, lossless edit/preserve, idempotency, and byte-for-byte backup restoration tests (`tests/test_v05_install.py`, `tests/test_v2_phase1.py`).
  - Client-specific variable & input semantics are verified against official documentation for Claude Code (`${VAR:-default}` empty-string vs unset), Gemini CLI (`${VAR}`, `$VAR`, `%VAR%`), OpenCode (`{env:VAR}`), VS Code (`${input:...}` declared & undeclared), and Codex CLI (`env_vars`, `.codex/config.toml` project trust).
  - Real subprocess MCP handshakes, persistent `SessionPool` concurrency/TTL/env-invalidation, self-hosted `mcp-remedy serve` stdio probing, and Playwright Microsoft Edge E2E tests (`tests/test_e2e_browser.py`, `tests/integration_real/test_real_mcp.py`) pass locally on Windows 11.
- **Explicitly unverified**:
  - Loading modified configurations inside closed-source or uninstalled third-party host applications (Columns 3 & 4 above), background host IDE `PATH`/env differences, and downstream LLM provider acceptance of arbitrary tool schemas remain outside Remedy's direct observation.
  - External npm MCP server integration (`MCP_REMEDY_REAL_EXTERNAL=1` with `@modelcontextprotocol/server-everything`) is optional and intentionally skipped in offline/local verification runs.

## Protocol & Auth Compatibility

- **MCP `2026-07-28` (stateless)**: `server/discover` (`resultType`, `cacheScope`, `ttlMs`), `tools/list` (`resultType`, `cacheScope`, `ttlMs`), `tools/call` (`resultType` on both `isError: false` and `isError: true`), `ping` (`resultType`), per-request `_meta` (`io.modelcontextprotocol/protocolVersion`, `clientCapabilities`, `clientInfo`), HTTP routing headers (`MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`, omitting `Mcp-Session-Id`), `-32022` unsupported-version fallback, MRTR `resultType: "input_required"`, offline verification against the pinned official `2026-07-28` JSON Schema (`de10e9ade14b9ba96c6dbc2f08f25818eadae5cc`), and **`PROTO006`** compatibility warnings when probing non-compliant third-party `2026-07-28` servers.
- **MCP `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05` (stateful)**: `initialize` → `notifications/initialized`, `Mcp-Session-Id`, Streamable HTTP & legacy SSE, paginated `tools/list`, `resources/list`, `resources/read`, `prompts/list`, `prompts/get`, `ping`, and `tools/call`.
- **OAuth 2.1**: RFC 9728 protected resource metadata, RFC 8414 authorization server metadata, RFC 7591 dynamic client registration, Authorization Code + PKCE (S256) via loopback callback, memory-only `OAuthTokenStore`, unified `resolve_remote_oauth_url` resolution, and structured auth failure classification (`static_header_rejected`, `insufficient_scope`, `refresh_failed`, `invalid_token`, `forbidden_unknown`).

## Client Tool Filter Semantics · 客户端工具过滤语义

Remedy separates **server observation** (raw tools returned in this probe), **config filter estimate** (deterministic per-client rules below), and **host session visibility** (always **`unknown`** — host caches, auth-scoped server behavior, uninspected overlays, and LLM tool selection are outside Remedy's direct observation).

| Client (`client_id`) | Allowlist Field | Denylist Field | Precedence & Edge Rules | Evidence |
| --- | --- | --- | --- | --- |
| **Codex CLI** (`codex`) | `enabled_tools` | `disabled_tools` | Exact case-sensitive match; `disabled_tools` overrides `enabled_tools`; empty `enabled_tools = []` excludes all tools; empty `disabled_tools = []` excludes none; invalid types mark `invalid_filter` (`estimated_kept_count: null`). | Documented (`developers.openai.com/codex/mcp/`) + controlled tests (`test_v21_visibility.py`) |
| **Gemini CLI** (`gemini-cli`) | `includeTools` | `excludeTools` | Case-sensitive match; `includeTools` accepts either an exact tool name or `toolName(...)` parameter-scoped discovery form (matching `mcp-client.ts`, discovery only — runtime argument authorization is not guaranteed); `excludeTools` overrides `includeTools`; empty `includeTools: []` excludes all tools; empty `excludeTools: []` excludes none; invalid types mark `invalid_filter` (`estimated_kept_count: null`). | Documented (`geminicli.com/docs/tools/mcp-server/`) + pinned source (`google-gemini/gemini-cli@81145bc`, `mcp-client.ts#L2635-L2646`) + controlled tests (`test_v21_visibility.py`) |
| **Other 15 clients & standalone `--file`** | Unverified / Unsupported | Unverified / Unsupported | Never defaulted to `allowed` and never displayed as `0` kept tools — explicitly reported as `unsupported_client` with `estimated_kept_count: null` (`Unknown` / `未知`). | Conservative boundary |
| **Same-client multi-scope overlay / shared multi-candidate files** | Unverified | Unverified | Marked `unknown` with explicit unverified note because merged host precedence cannot be guaranteed statically. | Conservative boundary |

## Reproduce Locally

```sh
python -m pip install -e ".[dev]"
pytest -q
python tools/freeze_contracts.py check
```

For mandatory browser E2E verification (requires Chromium or Microsoft Edge):

```sh
python -m pip install -e ".[dev,e2e]"
MCP_REMEDY_REQUIRE_E2E=1 pytest -v tests/test_e2e_browser.py
```
