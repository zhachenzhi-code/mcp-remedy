# mcp-remedy

[![CI](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml/badge.svg)](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/mcp-remedy.svg)](https://pypi.org/project/mcp-remedy/)
[![Glama MCP Server](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy/badges/score.svg)](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-zhachenzhi-code-mcp-remedy-b77d0059/badge.svg)](https://www.tensorblock.co/mcp/servers/github-zhachenzhi-code-mcp-remedy-b77d0059)

[中文文档](README.zh-CN.md)

**Diagnose, live-probe, auto-fix, audit, and sync MCP server configurations across AI coding clients — with first-class Windows diagnostics and zero external runtime dependencies on Python 3.11+.**

![Local dashboard with synthetic configurations, token costs and diagnostic findings](docs/dashboard.png)

## What's new in v1.0.0

### Stable v1 contracts & team policies

Inspect the [stable interface baseline and team settings](docs/v1.md). The sample policy adds one client and reports one team warning. It loads only when selected.

```sh
mcp-remedy --config docs/examples/team.toml check --client team --json
mcp-remedy contract outputs
```

### Local read-only dashboard (`mcp-remedy ui`)

Compare server definitions across clients, inspect diagnostic rules and see which tools consume the context budget. Try the dashboard directly from PyPI with sample data:

```sh
uvx mcp-remedy ui --demo
```

Press `Ctrl+C` to stop. `ui` and `dashboard` are aliases. Choose one mode for each session.

| Command | Scope |
| --- | --- |
| `mcp-remedy ui --demo` | Simulated configurations and results. Never reads user profiles or runs configured programs. |
| `mcp-remedy ui` | Read local profiles and show static findings. Select **All clients** in the matrix to see the 17 supported clients. |
| `mcp-remedy ui --workspace-only .` | Inspect only this workspace. Use `--file PATH` or `--client ID` for a narrower selection. |
| `mcp-remedy ui --file ./trusted.json --allow-probes` | Enable **Run probes** with confirmation. A deep probe may start configured programs and send credentials. Use only trusted inputs. |

The standard-library HTTP server listens only on `127.0.0.1`. It uses an automatically assigned port and a private session link. `--no-browser` prints the link without opening it. Keep the entire URL private. Use the page's **Refresh** button to rescan. After a hard reload, reopen the original link. The dashboard has no configuration write endpoint.

The matrix shows structural status. Live connectivity and estimated token counts appear after probing. A refresh clears live results. The compare page shows field names only. Downloads are available in HTML, Markdown and SARIF 2.1.0. Reports omit raw logs, command lines and local paths. Review server and tool names before sharing.

[Terminal walkthrough](docs/demo.svg)

If you use multiple AI coding tools (Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Codex CLI, Gemini CLI, Antigravity), you have probably hit silent MCP failures:
- `npx` works in your terminal, but fails silently inside a desktop client on Windows without `cmd /c`.
- `python` resolves to the Microsoft Store `WindowsApps\python.exe` stub (`os error 1920`).
- A non-ASCII username or path with spaces breaks argument quoting.
- Your MCP server crashes on startup, and the client only shows *"Connection closed"* without `stderr`.
- You configured 8 servers in Cursor and now have to rewrite them in Claude Code or Codex TOML format.

Start with a static check, inspect the findings, then probe a trusted server or preview a fix.

---

## What's new in v0.6.0

Run directly from PyPI with `uvx mcp-remedy` (or install with `uv tool install mcp-remedy` / `pip install mcp-remedy`). Python 3.11+ still needs only the standard library for the default mode.

### Measure tool costs without starting servers

```sh
mcp-remedy audit --schema-file docs/examples/tools.json --context-window 200K --strict --budget 12000
mcp-remedy audit --schema-file docs/examples/tools.json --snapshot before.json
mcp-remedy audit --schema-file docs/examples/tools.json --baseline before.json --max-growth 200 --json
```

`--schema-file` accepts a JSON array of tools, a `tools` object or a complete JSON-RPC `result.tools` response. Merge all pages first. Repeat the flag with distinct filenames to audit several servers. Each basename identifies one server. Keep those names stable when comparing snapshots. Offline audits skip config discovery and omit descriptions and schema bodies from the report.

- `--context-window` accepts token counts or decimal sizes such as `128K` (default), `200K` and `1M`. The report shows the largest server's share and how many tokens its removal would save. It flags descriptions over 300 tokens.
- Repeat `--baseline` to compare multiple snapshots. Any delta greater than `--max-growth` returns exit code 1. `--strict` also fails on duplicate tool names or budget overruns. CLI usage errors, partial input pages and incompatible counters return 2.
- JSON includes `comparisons` for every baseline and `comparison` for a single baseline. Old snapshots use estimated counts. Exact snapshots require the same encoding when compared.

### Optional precise counting

Run the first two commands once while online to install the extra and populate the [tiktoken vocabulary cache](https://github.com/openai/tiktoken/blob/main/tiktoken/load.py). Keep `TIKTOKEN_CACHE_DIR` consistent if configured.

```sh
python -m pip install "mcp-remedy[tiktoken]"
python -c "import tiktoken as t; t.get_encoding('o200k_base'); t.get_encoding('cl100k_base')"
mcp-remedy audit --schema-file docs/examples/tools.json --tokenizer o200k_base --require-exact
```

The default estimator includes a 12-token allowance per tool. `exact` counts each compact UTF-8 JSON tool definition separately with the requested encoding, including annotations. Actual client framing and model requests can change billing. If the library or vocabulary is unavailable, the report warns and falls back to `estimated`. `--require-exact` stops instead. The live `audit_tokens` MCP tool also accepts `tokenizer`, `require_exact` and an integer `context_window`.

### Preview repairs

```sh
mcp-remedy fix --file ./trusted.json --dry-run
mcp-remedy fix --file ./trusted.json --pin-versions docs/examples/pins.json --dry-run
mcp-remedy fix --file ./trusted.json --extract-secrets --dry-run --json
```

`fix` converts unambiguous string booleans, removes empty optional fields and can unwrap literal quotes around existing absolute Windows executable paths. Review enable flags before applying. `--pin-versions` accepts a [reviewed local version map](docs/examples/pins.json) for bare or `@latest` npx/uvx packages. It skips explicit ranges and unknown packages without querying registries.

`--extract-secrets` is opt-in for recognized literal stdio environment credentials. Configure the named variables in your client first. Confirm its placeholder syntax, especially with generic JSON files. Codex uses [`env_vars` forwarding](https://developers.openai.com/codex/mcp/). No raw values are printed or written to a new `.env` file. Protect backups because they contain the original values. With `--no-backup`, a write requires matching environment values. Remove `--dry-run` only after reviewing the changes.

## What's new in v0.5.0

Run directly from PyPI with `uvx mcp-remedy` (or install with `uv tool install mcp-remedy` / `pip install mcp-remedy`). Python 3.11+ needs only the standard library; Python 3.10 requires `tomli`.

```sh
mcp-remedy check --file ./trusted.json
mcp-remedy check --file ./trusted.json --deep --json --report checks.sarif
mcp-remedy self-install --to cursor --dry-run
mcp-remedy self-install --to cursor
```

- Static `check` flags unpinned npx/uvx packages, broad filesystem access, risky shell and container arguments, remote transport risks and missing environment variables (`SEC003`–`SEC007`). A public-looking HTTPS URL without visible credentials gets an informational note. Clients can manage OAuth outside their config files.
- `check --probe` scans tool descriptions for suspicious instructions (`SEC008`). Flagged descriptions are withheld. `PROTO001`–`PROTO004` check common schema errors, missing or long descriptions (over 1,200 characters), nesting beyond eight levels and required names without matching properties. These checks are heuristics. They do not resolve external references or fully validate JSON Schema.
- `check --deep` includes `--probe`, sends `ping` and paginates advertised resources and prompts. The JSON output includes `timings_ms` per request. The MCP tool `check_configs` accepts `deep: true`. Probes can start configured programs and send credentials. **Use only trusted configurations.** Probes never invoke tools or read resource contents.
- HTTP 401/403 diagnostics interpret Bearer challenges. A deep probe can also check same-origin HTTPS protected resource metadata after a Bearer 401, without forwarding credentials, following redirects or initiating login.
- `self-install` registers `mcp-remedy serve` in a [supported client](docs/compatibility.md) or an explicit JSON, JSONC or TOML file. Preview the target first. Repeating the same registration skips writes. Existing files are backed up by default. For a conflicting entry, use `--name` or preview `--overwrite --dry-run`. Keep the registered interpreter and package installed.

## What's new in v0.4.0

Run directly from PyPI with `uvx mcp-remedy` (Python 3.11+ uses only the standard library; Python 3.10 requires `tomli`):

```bash
uvx mcp-remedy --version
uvx mcp-remedy rules WIN001
uvx mcp-remedy matrix --workspace .
```

### Inspect built-in diagnostic rules

```bash
mcp-remedy rules
mcp-remedy rules WIN001
mcp-remedy rules --json
```

The current branch lists 30 diagnostic rules (`MCP000`–`MCP008`, `MCP010`–`MCP012`, `WIN001`–`WIN003`, `SEC001`–`SEC008`, `PROTO001`–`PROTO004`, `DUP001`, `TOOL001`, `PROBE001`) with severity, auto-fix support, rationale, remediation guidance, and examples — also exposed via the `list_rules` tool in `mcp-remedy serve` and embedded in SARIF 2.1.0 reports.

### Compare clients at a glance

```bash
mcp-remedy matrix
mcp-remedy matrix --workspace .
mcp-remedy matrix --workspace-only . --json
mcp-remedy matrix --workspace . --workspace-only --client cursor
```

```text
Server      cursor  vscode
----------  ------  --------
filesystem  ok      -
github      drift   drift
memory      ok      disabled
```

Each row is a server name. `ok` means the definition is structurally valid and agrees with any enabled peers. `drift` marks all enabled peers whose portable fields differ. `disabled` entries are excluded from comparison, `-` means absent, and `err` flags an invalid definition or unreadable config. No server is started. Use `diff` for field names or `check` for diagnostics.

`--workspace` includes global and project configs. For `matrix`, a bare `--workspace-only` uses the specified workspace or the current directory. Repeated client columns get scope and, if needed, number suffixes. JSON contains `clients`, `rows` (each with `server` and `cells` keyed by column), and `errors` listing unreadable columns. A completed matrix exits 0 even with drift or error cells.

### Enable tab completion

Load the command for your shell in the current session. Completion covers subcommands, flags, all 17 client IDs and all ten templates. The generator only prints a script and leaves shell profiles unchanged.

```bash
# Bash
source <(mcp-remedy completion bash)

# Zsh
autoload -Uz compinit && compinit
source <(mcp-remedy completion zsh)
```

```powershell
# PowerShell
mcp-remedy completion powershell | Out-String | Invoke-Expression
```

### Add a server from an offline template

```bash
mcp-remedy templates --json
mcp-remedy add filesystem --to cursor --name docs --arg /absolute/path/to/docs --dry-run
mcp-remedy add memory --to .vscode/mcp.json --env MEMORY_FILE_PATH=notes.jsonl
mcp-remedy add github --to codex --json
```

`templates` lists the transport, required environment variables and purpose of each template. The catalog includes `filesystem`, `github`, `fetch`, `memory`, `postgres`, `sqlite`, `playwright`, `sequential-thinking`, `brave-search` and `context7`. Scaffolding runs offline. Starting a server later may download packages through `npx`, `uvx` or Docker. Review the commands first. The [SQLite reference server is archived](https://github.com/modelcontextprotocol/servers-archived).

Repeat `--arg` for each argument and `--env KEY=VALUE` for each variable. Use `--arg=--flag` for options. Supply allowed directories for filesystem or a database file for SQLite. Omitting those paths leaves `${MCP_ROOT}` or `${SQLITE_DB_PATH}`. Required credentials also start as placeholders. Literal values passed with `--env` go into the config and may remain in shell history. On Windows, `add` wraps batch runners with `cmd /c` and rejects unsafe shell metacharacters. Use `--raw-command` to skip wrapping.

### Move a profile between clients

```bash
mcp-remedy export --from cursor -o profile.json --only docs,github
mcp-remedy import profile.json --to codex --only docs --dry-run
mcp-remedy import profile.json --to codex --only docs
```

Export writes a **new** JSON file containing `schema_version: 1`, a `servers` object keyed by name and a sorted `required_env` list. Use comma-separated `--only` and `--exclude` lists. Disabled servers are omitted unless you pass `--include-disabled`, which preserves their disabled state through import.

By default, recognized sensitive environment values, HTTP credentials, secret flags and credential-bearing URLs become `${VAR_NAME}` references. **Review the file before sharing**, especially custom arguments, paths and names. `--include-secrets` explicitly exports plaintext. For example, a URL with user credentials or a query becomes a single `${REMOTE_URL}` placeholder for a server named `remote`. Import validates every definition before reading the target, even with `--only`, and keeps placeholders literal. Configure each client's variable syntax or secret store before starting the servers. Inspect bundles from others because they can define executable commands.

`add` and `import` use the same validated atomic writes and JSONC edits as `sync`. Existing names are skipped unless you specify `--overwrite`. Use `--dry-run` to preview, `--no-backup` to skip the default backup of an existing target, and `--json` for machine-readable results. If multiple global paths exist, pass the exact file.

### Run as an MCP server

Start `mcp-remedy serve` or `python -m mcp_remedy serve` from a trusted MCP host. For a client using `mcpServers`, merge this entry into its configuration.

```json
{
  "mcpServers": {
    "remedy": { "command": "mcp-remedy", "args": ["serve"] }
  }
}
```

The server exposes six tools over newline-delimited JSON-RPC on stdio. None writes configurations. The read-only `server_matrix` tool returns the same data as `matrix --json`. It and `scan_configs`, `check_configs`, `audit_tokens` and `list_backups` accept an optional `client` and `workspace`. To exclude globals use `{"workspace_only":"/path/to/repo"}`. `diff_configs` accepts `source` and `target` client IDs or paths and returns changed field names.

`check_configs` runs static checks by default. **Only approve live calls for trusted configs.** Setting `probe` to true or calling `audit_tokens` can start programs and contact endpoints. Both accept `timeout` in seconds and `jobs`. Audit also accepts `budget` and `heavy_threshold`.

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
mcp-remedy check --workspace-only . --report findings.sarif
mcp-remedy check --file ./trusted.json --probe -j 4 --report report.html
mcp-remedy audit --file ./trusted.json --snapshot before.json
mcp-remedy audit --file ./trusted.json --baseline before.json --max-growth 200 --json
```

- Run from the repository root for relative SARIF 2.1.0 locations. Upload `findings.sarif` to [GitHub Code Scanning](https://docs.github.com/en/code-security/reference/code-scanning/sarif-files/sarif-support) even when the check exits 1. Static findings and failed probes are redacted. Reports still include file paths.
- `--workspace-only DIR` excludes global settings. `--workspace DIR` includes both. Paths are checked directly under that directory. Discovery rejects workspace config links that resolve outside the workspace. For the shared `.mcp.json` file, all-client discovery checks it once under Claude Code.
- Review configs before running `--probe` or `audit`. Both can start programs with your environment and contact remote endpoints using configured credentials. Static `check`, `scan` and `diff` do neither. Do not run live probes on untrusted contributions.
- `-j` accepts 1–32 workers and defaults to one. Output follows discovery order. Servers advertising tools are queried across pages. A probe rejects responses larger than 4 MiB, more than 100 tool pages or more than 10,000 tools.
- HTTP probes use configured headers and Codex environment references. They do not open OAuth login flows, follow redirects or implement every client's variable interpolation. Reports and JSON mask common credentials on a best-effort basis. Review every file before sharing.
- An audit snapshot records client, scope, server and tool names and token counts with the selected tokenizer. It omits paths, arguments and descriptions. A snapshot needs a new JSON path and a complete audit. Compare the same selection each time. Counts are summed across selected configs, including duplicate tools. `--max-growth 200` fails only for growth above 200 tokens or other errors. Estimates are independent of a specific model tokenizer.
- See [MCP transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports), [OpenCode configuration](https://opencode.ai/docs/mcp-servers/) and [Copilot CLI configuration](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) for format details.

---

## Features

- **Multi-Client Discovery (`scan`)** finds local and workspace MCP configs across **17 AI clients** automatically.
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
  - Creates a timestamped backup (`.bak.<timestamp>`) by default and supports `--dry-run`
  - List and roll back any backup cleanly with `mcp-remedy restore`
- **Cross-Client Config Sync (`sync`)**:
  - Syncs MCP server definitions between any supported clients
  - Automatically translates schemas (`mcpServers` JSON <-> VS Code `servers` <-> Codex TOML <-> Zed `context_servers` <-> Continue MCP list)
  - Supports `--dry-run`, `--only <server>`, `--overwrite`, and automatic backups
- **Redacted Shareable Reports (`check --report`)**:
  - Exports Markdown, self-contained HTML or SARIF 2.1.0 with automatic secret masking
- **CI and automation** use `--json` and exit codes for CLI commands. `serve` reserves stdout for JSON-RPC.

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
| `antigravity` | Antigravity | JSON (`mcpServers`) | `~/.gemini/antigravity/mcp_config.json`, `~/.gemini/config/mcp_config.json` |
| `trae` | Trae | JSON (`mcpServers`) | `Trae/User/mcp.json` under %APPDATA%, macOS Application Support or XDG config, `~/.trae/mcp.json`, `<workspace>/.trae/mcp.json` |
| `amazon-q` | Amazon Q CLI | JSON (`mcpServers`) | `~/.aws/amazonq/mcp.json` |
| `kiro` | Kiro | JSON (`mcpServers`) | `~/.kiro/settings/mcp.json`, `<workspace>/.kiro/settings/mcp.json` |
| `cline` | Cline (VS Code) | JSON (`mcpServers`) | `.../Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json` |
| `roo-code` | Roo Code (VS Code) | JSON (`mcpServers`) | `.../Code/User/globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json` |
| `zed` | Zed | JSON (`context_servers`) | `%APPDATA%/Zed/settings.json`, `~/.config/zed/settings.json` |
| `continue` | Continue | JSON (`modelContextProtocolServers`) | `~/.continue/config.json` |

---

## Exit Codes

- `0`: All checks passed (or only info/warnings when `--strict` is not set).
- `1` for diagnostic errors, incomplete audits, exceeded growth limits or differences reported by `diff`. Strict mode also flags check warnings, audit budget overruns and duplicate tool names.
- `2`: Invalid CLI arguments or target file not found.

---

## Glama MCP Server Listing

View **[mcp-remedy on Glama](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)** to:

- Browse the server's tools and check its quality and maintenance score
- Test the server online using [MCP Inspector](https://glama.ai/mcp/inspector)

[![mcp-remedy MCP server – quality and maintenance score on Glama](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy/badges/card.svg)](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)

---

## Contributing

Contributions, bug reports, and new client definitions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
