# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.1] - 2027-01-02

### Added
- **Gemini CLI project configuration discovery & trust gating**: Workspace discovery (`--workspace` / `--workspace-only`) now discovers `<workspace>/.gemini/settings.json` with `workspace_trust_required=True` (`MCP014`), matching Gemini CLI's folder-trust boundary (`trustedFolders.json`) while allowing explicit `--file` inspection and probing.
- **Claude Code project-local scope discovery**: Workspace discovery now reads matching project-local entries from `~/.claude.json` (`projects["<workspace>"].mcpServers`) across Windows/POSIX slash and case variants (`project_local: true`, executable for live probes, read-only `write_allowed=False` so top-level writers never disturb unrelated projects in `~/.claude.json`, with scope-aware probe/session indexing across `explain.py`, `SessionPool`, and `Dashboard`).
- **Workspace host-approval guidance**: Added explicit unverified host-approval notes for Claude Code (`.mcp.json` pending approval) and Cursor (`.cursor/mcp.json` user approval & `~/.cursor/projects/.../mcp-disabled.json` state) in `--explain` and `--why-tool` outputs without changing strict exit codes.
- **Immutable-SHA CI release gate (`tools/release_gate.py`, `.github/workflows/release.yml`)**: Release publishing (both `release` events and explicit `workflow_dispatch` with `publish_to_pypi: true`) now requires a passing `ci.yml` run for the exact 40-char immutable `github.sha`, verifies tag / `pyproject.toml` / `__init__.py` / wheel `METADATA` / sdist `PKG-INFO` version parity, defaults manual `workflow_dispatch` to build-and-verify only (`publish_to_pypi: false`), reuses a single verified build artifact, and scopes least-privilege permissions per job while keeping PyPI Trusted Publishing.
- **Real-client verification evidence**: Updated `docs/compatibility.md` with controlled real official host CLI verification records for Codex CLI, Claude Code (`2.1.358`), Gemini CLI (`0.74.1`), and Cursor CLI.

### Fixed
- **POSIX CI compatibility**: Specified explicit `platform="win32"` and `platform="linux"` assertions for Gemini CLI `%VAR%` syntax in `tests/test_v2_hardening.py` (already committed on `main` as `7180378`).

## [1.1.0] - 2026-12-30

### Added
- **Dual-Stack MCP `2026-07-28` & Legacy Protocol Support**: Support stateless MCP `2026-07-28` (`server/discover`, per-request `_meta`, HTTP routing headers `MCP-Protocol-Version`/`Mcp-Method`/`Mcp-Name`, `-32022` fallback, MRTR `resultType: "input_required"`, and schema-compliant `cacheScope` / `ttlMs` / `resultType` responses) alongside stateful `2025-11-25` ~ `2024-11-05` servers across probes, persistent `MCPSession`, and `mcp-remedy serve`, plus `PROTO006` compatibility warnings for non-conforming third-party `2026-07-28` servers.
- **Tool Visibility (`--why-tool`), Cross-Client Contrast & CI Gate (`--require-tool`)**:
  - Separate raw server observation (`inventory_state`, `raw_tool_count`, duplicates, completeness), current client config filter analysis (Codex `enabled_tools`/`disabled_tools`, Gemini CLI `includeTools`/`excludeTools` including `toolName(...)` parameter-scoped discovery with `excludeTools` precedence, and explicit `unsupported_client`/`unknown` for unverified/custom/overlay configs), and unverified host session visibility across CLI, Web (`/api/why-tool`), and MCP (`explain_configs` + `check_configs`).
  - Add `--require-tool NAME` CI assertion (pre-validates usage with exit `2` before launch; exits `0` only on complete unique return without config exclusion; exits `1` with concrete `reason_code`; never invokes `tools/call`).
- **8-Stage Diagnosis (`--explain`) & Probe Coverage Gate (`--require-probes`)**: Localize failures across `discovery`, `parse`, `input_resolution`, `executable_lookup`, `launch_or_connect`, `auth`, `negotiation`, and `inventory` with concrete field/ID evidence, selected-config cross-client contrast, `deep_checks` isolation, and exact probe coverage stats (`selected = executed + skipped`, `executed = passed + failed`) while keeping default JSON output without `--explain` fully v1.0-compatible.
- **Persistent Sessions, Live Tools/Resources/Prompts & OAuth 2.1**:
  - Introduce `MCPSession`, `SessionPool` (single-flight concurrent connects, parallel distinct targets, idle TTL expiry, LRU bounds, and context/env/OAuth isolation), `RemedyService`, CLI commands `call`, `resource`, `prompt`, and `auth` (`discover` / `login` with in-memory PKCE S256, RFC 9728/8414 discovery, RFC 7591 DCR, and refresh rotation — tokens are never written to disk).
  - Add manual `MCPSession.refresh_tools()` (`POST /api/session/refresh-tools`) comparing the last 2 complete observations (`added`/`removed`/`unchanged`) with timestamps, stale-list retention on error, and auth-identity isolation.
- **Declarative Client Profiles & Transactional Mutation Engine**: Add `clients`, `edit`, `enable`, `disable`, `remove`, and `snapshot-schema` commands backed by unified transactional `MutationEngine` (preserving JSONC comments, TOML structure, and unknown fields; native Gemini CLI `mcp.excluded` toggling; explicit rejection of unsupported client toggle writes; field-level redacted edit previews across CLI, MCP, and Web).
- **Modular Local Web Control Plane (`mcp-remedy ui`)**: Replace the monolithic HTML view with native ES Modules (zero runtime deps, zero Node build chain, strict CSP, EN/中文 live switching) featuring per-target capability gating (`can_edit`/`can_probe`/`can_connect`), visual `ServerEditor` with field-level redacted previews, **+ New server**, `SchemaForm` with persistent argument drafts, `SessionInspector` (tools, refresh diff, resources, prompts, stderr, ping, OAuth), and read-only **Tool Visibility & Filter Analysis** panel.
- **Expanded MCP `serve` Catalog**: Add pure static `explain_configs` (`readOnlyHint: true`) plus `inspect_client_capabilities`, `plan_edit`, `plan_fix`, `plan_sync`, and `snapshot_schema` (13 default tools total, plus opt-in `apply_edit` under `serve --allow-writes`).
- **Verification & CI Hardening**: Add pinned official MCP `2026-07-28` JSON Schema conformance tests, mandatory Windows Playwright Edge browser E2E tests, isolated zero-dependency wheel smoke checks, and scheduled real-process integration checks.

### Fixed
- **Unified Client-Aware Variable & Host Input Resolution (`resolver.py`)**: Share one frozen per-round environment snapshot and client syntax rules across static diagnostics, probes, single `call`, persistent sessions, and OAuth URL resolution — supporting Gemini CLI `${VAR}`/`$VAR`/`%VAR%`, Claude Code empty-string vs unset `${VAR:-default}`, OpenCode `{env:VAR}`, Codex `env_vars`, and VS Code `${input:...}` (`MCP013` for undeclared IDs; pre-launch blocking for unresolved interactive inputs).
- **Project Discovery & Shared-Config Safety**: Discover workspace `.codex/config.toml` (`MCP014`, excluded from automatic batch probes/writes until explicitly selected via `--file`) and preserve all `candidate_clients` on shared physical files such as `.mcp.json` (`MCP015` on diverging interpretations).
- **OAuth Context Isolation, CAS Renewal & Header Binding**: Invalidate all sessions sharing a normalized OAuth URL across aliases and config files on login switch, logout, expiry, or refresh rotation without disrupting independent static-auth servers; guard in-flight token refreshes with URL/clear-all generation CAS (`OAuthContextChangedError`) and verify live header-to-generation binding before connect, mid-handshake, and under `SessionPool._lock` (returning HTTP `409`, `reason_code: "session_auth_changed"`, `reconnect_required: true`).
- **End-to-End Runtime Secret Redaction**: Merge config-level secrets, scan-resolved `secret_values`, and live session/OAuth header secrets across `MCPSession.summary()`, `pool.status()`, `/api/state`, `/api/session/connect`, `/api/session/refresh-tools` (including `tools`, `refresh.diff`, and `tools_last_error`), `RemedyService` resource/prompt/tool responses, and `HandshakeResult` public whitelists, marking redacted tool names `callable: false`.
- **Accurate Protocol & Tool Inventory Telemetry**: Wire transport-level `on_send` hooks in `StdioTransport` and `HTTPTransport` so `tools_list_requested` records `True` only after a `tools/list` request passes deadline validation and is submitted for transmission; properly classify `not_applicable` (no `tools` capability), malformed `capabilities.tools = false` (`failed`, `tools_list_requested: false`), pre-send vs post-send timeouts, `ResponseTimeoutError` negotiation vs launch failures, post-negotiation `ping` failures preserving completed tool inventory, and stdio non-JSON stdout noise (`PROTO005`).
- **Web UI Reliability & Localization**: Filter absent matrix cells (`"-"`) in `matrix.js` and `session_inspector.js`, preserve tool/prompt input drafts across consecutive calls, switch post-write invalidation from `pool.close_all()` to targeted `invalidate_path()`, and drive bilingual EN/中文 Tool Visibility conclusions, next steps, filter basis, and cross-client contrast from stable machine codes with instant zero-reprobe language toggling.

## [1.0.0] - 2026-12-29

### Added

- **Versioned v1 Contracts & Team Policy**: Establish stable CLI, MCP tool, JSON response, and portable Bundle v1 contracts (`mcp-remedy contract cli|outputs|bundle|tools`), offline drift checks, and schema conformance tests.
- **Explicit Per-Session Team Policies (`--config POLICY.toml`)**: Define private client paths, declarative team rules, and per-server diagnostic exceptions reused across CLI, SARIF 2.1.0, local dashboard, and MCP `serve` sessions.
- **Local Read-Only Visual Dashboard (`mcp-remedy ui` / `dashboard`)**: Serve a loopback-only (`127.0.0.1`) bilingual (EN / 中文) web dashboard with a private session token, zero external frontend assets or build tools, cross-client server matrix, rule explorer, token usage charts, field-only client diff, `--demo` mode, explicitly confirmed `--allow-probes`, and redacted HTML/Markdown/SARIF exports.

## [0.6.0] - 2026-12-28

### Added

- Audit complete tools/list JSON exports offline, compare repeated baselines and enforce token growth against each one.
- Select cached o200k_base or cl100k_base through the optional tiktoken extra. Report counting mode, context usage, potential savings and long descriptions.
- Normalize boolean flags and empty optional fields. Preview Windows executable quote fixes, offline version pins and opt-in extraction of literal environment credentials.
- Preserve JSONC comments around removed properties. Refuse conflicting secret mappings and guard unbacked credential extraction.
- Show full redacted command previews in `sync` and `add` `--dry-run` output.

### Changed

- Keep CLI dispatch in `cli.py` and split command handlers, argument definitions and format adapters into dedicated modules.
- Store the tokenizer in snapshots, treating existing v1 snapshots as estimated. Compare only compatible counting methods.

## [0.5.0] - 2026-12-27

### Added

- Check launch arguments, filesystem scope, package pins, remote transport and environment references offline (`SEC003`–`SEC007`).
- Flag suspicious tool descriptions (`SEC008`) and common tool schema issues (`PROTO001`–`PROTO004`) in live checks. Include findings in the rule catalog, MCP diagnostics and SARIF.
- Add `check --deep` and `check_configs(deep=true)` for ping, paginated resource and prompt inventories, per-request timings and optional same-origin OAuth metadata diagnostics.
- Add `self-install --to CLIENT` with dry run, conflict detection, backup and repeatable registration. See the [17-client fixture matrix](docs/compatibility.md).

### Changed

- Explain HTTP 401 and 403 challenges without copying the challenge text into diagnostics.
- Write string commands for modern Zed configurations while preserving the legacy nested command form where present.

## [0.4.0] - 2026-12-27

### Added
- `rules [CODE]` built-in offline diagnostic rule catalog (and `list_rules` MCP tool) with rationale, remediation, examples, fuzzy typo suggestions, and rich SARIF driver rule metadata.
- `matrix` compares server definitions across clients, with table and JSON output. The `server_matrix` MCP tool provides the same read-only comparison.
- `completion bash|zsh|powershell` generates standalone completions for all commands, flags, 17 clients, 10 templates, and all 20 diagnostic rule codes.
- `serve` exposes `list_rules`, `scan_configs`, `check_configs`, `audit_tokens`, `diff_configs`, `list_backups`, and `server_matrix` over JSON-RPC stdio. Live probes can launch configured programs and contact remote endpoints.
- `templates` lists ten offline definitions. `add` scaffolds them with optional aliases, arguments, environment settings and Windows batch wrapping.
- `export` and `import` move versioned JSON profiles between client layouts. Export uses credential placeholders and records `required_env` by default. `--include-secrets` explicitly retains plaintext.
- Discovery now covers Trae, Amazon Q CLI, Kiro and Antigravity's `~/.gemini/config/mcp_config.json` (17 clients total). Trae and Kiro support workspace discovery.
- `check --report findings.sarif` writes redacted SARIF 2.1.0 findings for GitHub Code Scanning.
- Strict endpoint authority/origin validation (`endpoints.py`) and Windows Job Object descendant process cleanup (`windows_job.py`) for stdio probes.

### Changed
- `serve` handles mixed JSON-RPC batches, ignores blank lines and notifications, and masks tool exceptions without breaking the stream.
- Bundle exports replace credential-bearing URLs and sensitive argument values with placeholders. Imports validate all entries before opening the target.
- `add` suggests close template names and checks the same destination constraints during previews and writes across seven layouts.
- Workspace discovery rejects config links outside the workspace. Empty or relative global config directory overrides fall back to home defaults.
- SARIF findings reference indexed rules and escape literal braces in messages.

## [0.3.0] - 2026-12-27

### Added
- OpenCode and GitHub Copilot CLI discovery, parsers, and sync targets. Seven supported configuration layouts across 14 clients.
- Read-only `diff --from ... --to ...` with field names, workspace-only discovery, and ordered parallel probes via -j.
- Per-tool audit snapshots and comparisons with an optional token-growth threshold.

### Changed
- Stdio, Streamable HTTP, and legacy SSE share protocol validation and paginated tool discovery. Probes negotiate the protocol, carry HTTP sessions forward, and reject non-MCP responses.
- Audit exits 1 for failed probes or unreadable configs, even outside strict mode. An incomplete audit never produces a snapshot.
- CLI output and reports mask common credentials, including query values and sensitive command arguments. HTML reports include suggested fixes, per-server tool costs, and name collisions.
- Config edits preserve unrelated entries, detect stale inputs, and validate rendered files before replacement. Restore uses the timestamp and numeric suffix of the backup name for ordering.

### Fixed
- JSONC comments and strings containing punctuation survive edits. Malformed fields and duplicate keys are diagnosed instead of being silently normalized.
- No-op sync skips backups. Unsupported auth and legacy SSE conversions stop before writing.
- Handle verbose stderr without blocking the child. Include the most recent error lines on failure.

## [0.2.0] - 2026-12-26

### Added
- **4 new AI client integrations** (12 total): Cline (VS Code), Roo Code (VS Code), Zed (`context_servers` schema), and Continue (`experimental.modelContextProtocolServers` schema) — all supported across `scan`, `check`, `fix`, `sync`, `audit`, and `restore`.
- **Context Token Auditor (`mcp-remedy audit`)**: probes live MCP servers to measure per-server and per-tool prompt token footprint with ASCII share bars, grades context budget (`A`–`D`), flags bloated tool schemas, and catches cross-server duplicate tool names (`TOOL001`).
- **Backup Management & Safe Rollback (`mcp-remedy restore`)**: lists timestamped `.bak.*` files created by `fix`/`sync` (`--list`) and restores any previous config safely while taking a pre-restore safety snapshot.
- **Redacted Shareable Reports (`check --report <file.md|file.html>`)**: exports GitHub-Issue-ready Markdown or self-contained dark-mode HTML diagnostic reports with automatic secret/token redaction.
- **Cross-Client Config Drift Detection (`DUP001`)**: flags servers sharing a name across clients/scopes with diverging commands, args, or URLs.
- **Release distribution workflow** (`.github/workflows/release.yml`) and upgraded CI actions to Node 24 native versions (`actions/checkout@v5`, `actions/setup-python@v6`).

## [0.1.0] - 2026-12-25

### Added
- Multi-client auto-discovery for Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Codex CLI (`config.toml`), Gemini CLI, and Antigravity.
- Static diagnostics for MCP server configurations, including Windows-specific pitfalls (`npx`/`pnpm`/`bunx` missing `cmd /c` wrapper, Microsoft Store `WindowsApps` Python stub aliases, non-ASCII/spaced paths, unresolved commands, and hardcoded plaintext secrets).
- Live MCP protocol handshake probe (`initialize` -> `notifications/initialized` -> `tools/list`) over `stdio` and `HTTP/SSE` with latency tracking, discovered tool counts, and raw `stderr` capture.
- Safe `--fix` auto-remediation with `--dry-run` preview and timestamped automatic backups.
- Cross-client `sync` command with schema translation (`mcpServers`, VS Code `servers`, Codex TOML `[mcp_servers.*]`), merge/overwrite modes, `--dry-run` diffing, and automatic backups.
- Zero external runtime dependencies on Python 3.11+ (pure standard library).
