# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
