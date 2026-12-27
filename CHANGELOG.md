# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased] — 1.0.0.dev0

- Establish versioned CLI and MCP catalogs, JSON response schemas and the portable Bundle v1 contract.
- Add explicit per-session TOML policies for private clients, declarative checks and diagnostic exceptions. Reuse policies in CLI, SARIF, dashboard and MCP sessions.
- Add offline contract inspection, drift checks and schema conformance tests.

## 0.7.0.dev0 (development)

### Added

- Serve a local, read-only dashboard with `ui` or `dashboard`. Explore a client matrix, diagnostic rules, token shares, probe results and field-only configuration differences in English or Chinese.
- Support a non-discovering `--demo` mode, scoped scans, and explicitly enabled and confirmed deep probes. Sessions bind to loopback with a private token and check the request host, origin and scan revision.
- Export minimized HTML, Markdown and anonymous-location SARIF reports. Refreshing the scan clears prior live results.
- Include screenshots of the demo in both READMEs. The UI uses no external assets or frontend build tools.

## 0.6.0.dev0 (development)

### Added

- Audit complete tools/list JSON exports offline, compare repeated baselines and enforce token growth against each one.
- Select cached o200k_base or cl100k_base through the optional tiktoken extra. Report counting mode, context usage, potential savings and long descriptions.
- Normalize boolean flags and empty optional fields. Preview Windows executable quote fixes, offline version pins and opt-in extraction of literal environment credentials.
- Preserve JSONC comments around removed properties. Refuse conflicting secret mappings and guard unbacked credential extraction.

### Changed

- Keep CLI dispatch in `cli.py` and split command handlers, argument definitions and format adapters into dedicated modules.
- Store the tokenizer in snapshots, treating existing v1 snapshots as estimated. Compare only compatible counting methods.

## 0.5.0.dev0 (development)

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
