# mcp-remedy

[![CI](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml/badge.svg)](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/mcp-remedy.svg)](https://pypi.org/project/mcp-remedy/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)

[中文文档](README.zh-CN.md)

**Diagnose, live-probe, auto-fix, audit, and sync MCP server configurations across AI coding clients — with first-class Windows diagnostics and zero external runtime dependencies on Python 3.11+.**

![mcp-remedy terminal demo](docs/demo.svg)

If you use multiple AI coding tools (Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Codex CLI, Gemini CLI, Antigravity), you have probably hit silent MCP failures:
- `npx` works in your terminal, but fails silently inside a desktop client on Windows without `cmd /c`.
- `python` resolves to the Microsoft Store `WindowsApps\python.exe` stub (`os error 1920`).
- A non-ASCII username or path with spaces breaks argument quoting.
- Your MCP server crashes on startup, and the client only shows *"Connection closed"* without `stderr`.
- You configured 8 servers in Cursor and now have to rewrite them in Claude Code or Codex TOML format.

Start with a static check, inspect the findings, then probe a trusted server or preview a fix.

---

## Try the 0.3 development build

The commands below use the current checkout. The published 0.2.0 package does not include these flags.

```bash
uv run --no-project --with . mcp-remedy --version
uv run --no-project --with . mcp-remedy scan --workspace-only .
```

For repeated use, install the checkout in a virtual environment with `pip install -e .`. Python 3.11+ uses only the standard library. Python 3.10 needs `tomli`.

### Compare before syncing

```bash
mcp-remedy diff --from cursor --to codex
mcp-remedy sync --from cursor --to codex --only filesystem --dry-run
```

`diff` reports servers present on just one side and the names of changed fields. It compares transport, command, arguments, environment, URL, headers, working directory, disabled state and Codex header references. Values stay out of the diff. Exit 1 means a difference or a parse failure. Inspect `differences` or `error` in the JSON output. Use paths for workspace files. Client IDs refer to global configs.

`fix` and `sync` validate the proposed file before replacing it. They keep unrelated server entries and save a backup by default. Changed TOML tables may be reformatted and lose their internal comments. Some inline TOML layouts require manual editing. An explicit `--overwrite` replaces the selected definition and may discard client-specific options. Sync can copy literal credentials. Review the source and keep backups private. Operations on multiple files are independent.

### Check a project and track tool costs

```bash
mcp-remedy check --workspace-only . --strict
mcp-remedy check --file ./trusted.json --probe -j 4 --report report.html
mcp-remedy audit --file ./trusted.json --snapshot before.json
mcp-remedy audit --file ./trusted.json --baseline before.json --max-growth 200 --json
```

- `--workspace-only DIR` excludes global settings. `--workspace DIR` includes both. Paths are checked directly under that directory. For the shared `.mcp.json` file, all-client discovery checks it once under Claude Code.
- Review configs before running `--probe` or `audit`. Both can start programs with your environment and contact remote endpoints using configured credentials. Static `check`, `scan` and `diff` do neither. Do not run live probes on untrusted contributions.
- `-j` accepts 1–32 workers and defaults to one. Output follows discovery order. Servers advertising tools are queried across pages. A probe rejects responses larger than 4 MiB, more than 100 tool pages or more than 10,000 tools.
- HTTP probes use configured headers and Codex environment references. They do not open OAuth login flows, follow redirects or implement every client's variable interpolation. Reports and JSON mask common credentials on a best-effort basis. Review every file before sharing.
- An audit snapshot records client, scope, server and tool names and estimated token counts. It omits paths, arguments and descriptions. A snapshot needs a new JSON path and a complete audit. Compare the same selection each time. Counts are summed across selected configs, including duplicate tools. `--max-growth 200` fails only for growth above 200 tokens or other errors. Estimates are independent of a specific model tokenizer.
- See [MCP transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports), [OpenCode configuration](https://opencode.ai/docs/mcp-servers/) and [Copilot CLI configuration](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) for format details.

---

## Features

- **Multi-Client Discovery (`scan`)**: Finds local and workspace MCP configs across **14 AI clients** automatically.
- **Static + Windows-First Diagnostics (`check`)**:
  - JSON / JSONC / TOML syntax and schema validation
  - Executable resolution (`PATH`, relative paths, missing binaries)
  - Windows `npx` / `npm` / `pnpm` / `yarn` / `bunx` missing `cmd /c` wrapper check
  - Microsoft Store `WindowsApps` Python stub detection
  - Non-ASCII path notices on Windows
  - Cross-client server config drift detection (`DUP001`)
  - Hardcoded plaintext API key / token detection in `env` and HTTP headers
- **Real MCP Handshake Probe (`check --probe`)**:
  - Spawns `stdio` servers and performs a real JSON-RPC handshake (`initialize` -> `notifications/initialized` -> `tools/list`)
  - Probes remote `HTTP` / `SSE` endpoints
  - Reports startup latency, server version, discovered tool count, estimated token cost, and captured `stderr` when startup fails
- **Context Token Bloat Auditor (`audit`)**:
  - Measures per-server and per-tool prompt token cost with ASCII share bars and a context budget grade (`A`–`D`)
  - Flags overly verbose tool schemas and duplicate tool names across servers (`TOOL001`)
- **Safe Auto-Remediation (`fix`) & Rollback (`restore`)**:
  - Automatically wraps Windows Node runners (`npx` -> `cmd /c npx`), replaces broken `WindowsApps` Python stubs when a real Python is installed, and trims command or URL whitespace
  - Always creates a timestamped backup (`.bak.<timestamp>`) before writing and supports `--dry-run`
  - List and roll back any backup cleanly with `mcp-remedy restore`
- **Cross-Client Config Sync (`sync`)**:
  - Syncs MCP server definitions between any supported clients
  - Automatically translates schemas (`mcpServers` JSON <-> VS Code `servers` <-> Codex TOML <-> Zed `context_servers` <-> Continue MCP list)
  - Supports `--dry-run`, `--only <server>`, `--overwrite`, and automatic backups
- **Redacted Shareable Reports (`check --report`)**:
  - Exports GitHub-Issue-ready `.md` or self-contained dark-mode `.html` diagnostic reports with automatic secret masking
- **CI & Automation Friendly**: `--json` output and meaningful exit codes on every command.

---

## Quick Start

### Run the published version without installing (`uvx`)

```bash
uvx mcp-remedy scan
uvx mcp-remedy check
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

### 5. Audit MCP tool token bloat & export redacted reports

```bash
# Measure how many LLM context tokens your MCP tools consume
mcp-remedy audit --budget 12000

# Export a secret-redacted Markdown or HTML diagnostic report
mcp-remedy check --probe --report mcp-report.html
```

### 6. List and roll back config backups

```bash
mcp-remedy restore --list
mcp-remedy restore --client cursor
```

---

## Supported AI Clients

| Client ID | Name | Config Format | Default Locations |
| --- | --- | --- | --- |
| `opencode` | OpenCode | JSONC (`mcp.servers` or legacy `mcp`) | `~/.config/opencode/opencode.json[c]`, `<workspace>/[.opencode/]opencode.json[c]` |
| `copilot` | GitHub Copilot CLI | JSON (`mcpServers`) | `~/.copilot/mcp-config.json` or `COPILOT_HOME`, `<workspace>/.github/mcp.json`, `<workspace>/.mcp.json` |
| `claude-desktop` | Claude Desktop | JSON (`mcpServers`) | `%APPDATA%/Claude/claude_desktop_config.json`, `~/Library/Application Support/Claude/...`, `~/.config/Claude/...` |
| `claude-code` | Claude Code | JSON (`mcpServers`) | `~/.claude.json`, `<workspace>/.mcp.json` |
| `cursor` | Cursor | JSON (`mcpServers`) | `~/.cursor/mcp.json`, `<workspace>/.cursor/mcp.json` |
| `vscode` | VS Code | JSON (`servers`) | `%APPDATA%/Code/User/mcp.json`, `<workspace>/.vscode/mcp.json` |
| `windsurf` | Windsurf | JSON (`mcpServers`) | `~/.codeium/windsurf/mcp_config.json` |
| `codex` | Codex CLI | TOML (`[mcp_servers.*]`) | `~/.codex/config.toml` |
| `gemini-cli` | Gemini CLI | JSON (`mcpServers`) | `~/.gemini/settings.json` |
| `antigravity` | Antigravity | JSON (`mcpServers`) | `~/.gemini/antigravity/mcp_config.json` |
| `cline` | Cline (VS Code) | JSON (`mcpServers`) | `.../Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json` |
| `roo-code` | Roo Code (VS Code) | JSON (`mcpServers`) | `.../Code/User/globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json` |
| `zed` | Zed | JSON (`context_servers`) | `%APPDATA%/Zed/settings.json`, `~/.config/zed/settings.json` |
| `continue` | Continue | JSON (`modelContextProtocolServers`) | `~/.continue/config.json` |

---

## Exit Codes

- `0`: All checks passed (or only info/warnings when `--strict` is not set).
- `1` for diagnostic errors, incomplete audits, exceeded growth limits or configuration differences. Strict mode also flags check warnings, audit budget overruns and duplicate tool names.
- `2`: Invalid CLI arguments or target file not found.

---

## Contributing

Contributions, bug reports, and new client definitions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
