# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-25

### Added
- Multi-client auto-discovery for Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Codex CLI (`config.toml`), Gemini CLI, and Antigravity.
- Static diagnostics for MCP server configurations, including Windows-specific pitfalls (`npx`/`pnpm`/`bunx` missing `cmd /c` wrapper, Microsoft Store `WindowsApps` Python stub aliases, non-ASCII/spaced paths, unresolved commands, and hardcoded plaintext secrets).
- Live MCP protocol handshake probe (`initialize` -> `notifications/initialized` -> `tools/list`) over `stdio` and `HTTP/SSE` with latency tracking, discovered tool counts, and raw `stderr` capture.
- Safe `--fix` auto-remediation with `--dry-run` preview and timestamped automatic backups.
- Cross-client `sync` command with schema translation (`mcpServers`, VS Code `servers`, Codex TOML `[mcp_servers.*]`), merge/overwrite modes, `--dry-run` diffing, and automatic backups.
- Zero external runtime dependencies on Python 3.11+ (pure standard library).
