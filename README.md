# mcp-remedy

[![CI](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml/badge.svg)](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)

[中文文档](README.zh-CN.md)

**Diagnose, live-probe, auto-fix, and sync MCP server configurations across AI coding clients — with first-class Windows diagnostics and zero runtime dependencies.**

If you use multiple AI coding tools (Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Codex CLI, Gemini CLI, Antigravity), you have probably hit silent MCP failures:
- `npx` works in your terminal, but fails silently inside a desktop client on Windows without `cmd /c`.
- `python` resolves to the Microsoft Store `WindowsApps\python.exe` stub (`os error 1920`).
- A non-ASCII username or path with spaces breaks argument quoting.
- Your MCP server crashes on startup, and the client only shows *"Connection closed"* without `stderr`.
- You configured 8 servers in Cursor and now have to rewrite them in Claude Code or Codex TOML format.

`mcp-remedy` solves all of these from one fast, zero-dependency CLI.

---

## Features

- **Multi-Client Discovery (`scan`)**: Finds local and workspace MCP configs across 8+ AI clients automatically.
- **Static + Windows-First Diagnostics (`check`)**:
  - JSON / JSONC / TOML syntax and schema validation
  - Executable resolution (`PATH`, relative paths, missing binaries)
  - Windows `npx` / `npm` / `pnpm` / `yarn` / `bunx` missing `cmd /c` wrapper check
  - Microsoft Store `WindowsApps` Python stub detection
  - Non-ASCII & unquoted spaced-path warnings
  - Hardcoded plaintext API key / token detection in `env` and HTTP headers
- **Real MCP Handshake Probe (`check --probe`)**:
  - Spawns `stdio` servers and performs a real JSON-RPC handshake (`initialize` -> `notifications/initialized` -> `tools/list`)
  - Probes remote `HTTP` / `SSE` endpoints
  - Reports startup latency, server version, discovered tool count, and captured `stderr` when startup fails
- **Safe Auto-Remediation (`fix`)**:
  - Automatically wraps Windows Node runners (`npx` -> `cmd /c npx`), replaces broken `WindowsApps` Python stubs when a real Python is installed, and normalizes malformed fields
  - Always creates a timestamped backup (`.bak.<timestamp>`) before writing and supports `--dry-run`
- **Cross-Client Config Sync (`sync`)**:
  - Syncs MCP server definitions between any supported clients
  - Automatically translates schemas (`mcpServers` JSON <-> VS Code `servers` JSON <-> Codex CLI `[mcp_servers.*]` TOML)
  - Supports `--dry-run`, `--only <server>`, `--overwrite`, and automatic backups
- **CI & Automation Friendly**: `--json` output and meaningful exit codes on every command.

---

## Quick Start

### Run without installing (`uvx`)

```bash
uvx mcp-remedy scan
uvx mcp-remedy check --probe
```

### Install with `uv` or `pip`

```bash
uv tool install mcp-remedy
# or
pip install mcp-remedy
```

### From source

```bash
git clone https://github.com/zhachenzhi-code/mcp-remedy.git
cd mcp-remedy
pip install -e .
```

---

## Usage Examples

### 1. Discover all MCP configs on your machine

```bash
mcp-remedy scan
mcp-remedy scan --workspace .
```

### 2. Run static diagnostics + live MCP handshake probes

```bash
# Static check across all discovered clients
mcp-remedy check

# Include live stdio/HTTP MCP handshake probe
mcp-remedy check --probe --timeout 8

# Check a single client or specific config file
mcp-remedy check --client cursor --probe
mcp-remedy check --file ~/.cursor/mcp.json --probe
```

### 3. Preview and auto-fix common issues (especially on Windows)

```bash
# Preview changes without modifying files
mcp-remedy fix --dry-run

# Apply fixes (automatically writes a timestamped .bak backup)
mcp-remedy fix --client claude-desktop
```

### 4. Sync MCP servers between AI clients

```bash
# Preview syncing Cursor -> Claude Code
mcp-remedy sync --from cursor --to claude-code --dry-run

# Sync specific servers from Cursor -> Codex CLI (auto-converts JSON -> TOML)
mcp-remedy sync --from cursor --to codex --only github,filesystem
```

---

## Supported AI Clients

| Client ID | Name | Config Format | Default Locations |
| --- | --- | --- | --- |
| `claude-desktop` | Claude Desktop | JSON (`mcpServers`) | `%APPDATA%/Claude/claude_desktop_config.json`, `~/Library/Application Support/Claude/...`, `~/.config/Claude/...` |
| `claude-code` | Claude Code | JSON (`mcpServers`) | `~/.claude.json`, `<workspace>/.mcp.json` |
| `cursor` | Cursor | JSON (`mcpServers`) | `~/.cursor/mcp.json`, `<workspace>/.cursor/mcp.json` |
| `vscode` | VS Code | JSON (`servers`) | `%APPDATA%/Code/User/mcp.json`, `<workspace>/.vscode/mcp.json` |
| `windsurf` | Windsurf | JSON (`mcpServers`) | `~/.codeium/windsurf/mcp_config.json` |
| `codex` | Codex CLI | TOML (`[mcp_servers.*]`) | `~/.codex/config.toml` |
| `gemini-cli` | Gemini CLI | JSON (`mcpServers`) | `~/.gemini/settings.json` |
| `antigravity` | Antigravity | JSON (`mcpServers`) | `~/.gemini/antigravity/mcp_config.json` |

---

## Exit Codes

- `0`: All checks passed (or only info/warnings when `--strict` is not set).
- `1`: One or more errors found (or warnings present with `--strict`).
- `2`: Invalid CLI arguments or target file not found.

---

## Contributing

Contributions, bug reports, and new client definitions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
