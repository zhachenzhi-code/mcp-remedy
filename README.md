# mcp-remedy

[![CI](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml/badge.svg)](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/mcp-remedy.svg)](https://pypi.org/project/mcp-remedy/)
[![Glama MCP Server](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy/badges/score.svg)](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)

[中文文档](README.zh-CN.md)

**Local-first MCP management, cross-client diagnostics, and debugging platform across 17 AI clients.** Python 3.11+ requires only the standard library (zero external runtime dependencies; Python 3.10 installs `tomli`).

## Installation

```sh
pip install mcp-remedy
# or run without installing:
uvx mcp-remedy --version
```

> Probe only trusted configurations — live probes and sessions launch configured programs and contact remote endpoints.

```sh
# Static diagnostics, 8-stage explanation & tool visibility
mcp-remedy check --client cursor
mcp-remedy check --workspace-only . --explain
mcp-remedy doctor --client codex --server docs --probe --explain --why-tool write
mcp-remedy doctor --client codex --server docs --probe --require-tool read
mcp-remedy check --file ./trusted.json --probe --require-probes --explain

# Transactional editing, cross-client sync & local Web control plane
mcp-remedy edit github --to cursor --set-env MODE=debug --dry-run
mcp-remedy sync --from cursor --to codex --dry-run
mcp-remedy ui --allow-writes --allow-probes
```

| Workflow | Commands |
| --- | --- |
| Discover configs, inspect capabilities & compare clients | `scan`, `clients`, `matrix`, `diff`, `snapshot-schema` |
| Diagnose failures, explain stages, audit tokens & rules | `check` (`--explain`, `--require-probes`), `doctor` (`--why-tool`, `--require-tool`), `audit`, `rules` |
| Edit, add, toggle, fix & roll back configurations | `edit`, `add`, `enable`, `disable`, `remove`, `fix`, `restore` |
| Debug live MCP tools, resources, prompts & OAuth | `call`, `resource`, `prompt`, `auth` |
| Migrate across clients, run local Web UI & MCP server | `sync`, `export`, `import`, `ui`, `serve`, `self-install`, `contract` |

[Full guide](docs/guide.md) · [Client compatibility & evidence](docs/compatibility.md) · [Team rules & contracts](docs/v1.md) · [Changelog](CHANGELOG.md)

## Static Diagnostics, 8-Stage `--explain` & Interactive Inputs

- **Static checks (`mcp-remedy check`)** never start subprocesses or contact networks. They parse JSON/JSONC/TOML, evaluate client-specific variable syntax (Claude Code empty-string vs unset `${VAR:-default}`, Gemini `${VAR}`/`$VAR`/`%VAR%`, OpenCode `{env:VAR}`, Codex `env_vars`, VS Code `${input:...}`), and flag missing executables, hardcoded credentials, and drift.
- **Interactive host inputs**: VS Code `${input:...}` references are validated against top-level `inputs[]`. Undeclared IDs emit **`MCP013`** citing exact field and ID; both undeclared and declared interactive inputs are blocked **before** process launch or network calls across CLI, Web, MCP, `call`, and persistent sessions.
- **8-stage `--explain`, `--why-tool`, `--require-tool` & `--require-probes`**: Pass `--explain` to `check` or `doctor` for stage-by-stage localization (`discovery`, `parse`, `input_resolution`, `executable_lookup`, `launch_or_connect`, `auth`, `negotiation`, `inventory`), concrete evidence, selected-config cross-client contrast, probe coverage stats, and explicit unverified boundaries. Pass `--why-tool NAME` (static or with `--probe`) to answer *"The server connected — why can't AI see tool X?"* by separating raw server observation, client filter rules (Codex `enabled_tools`/`disabled_tools`, Gemini CLI `includeTools`/`excludeTools`), and unverified host session visibility. Pass `--require-tool NAME` with `--probe` in CI to assert a single target returns `NAME` uniquely without config exclusion (never invokes `tools/call`; exits `2` pre-launch on invalid/ambiguous usage, `1` with concrete `reason_code` on failure). Pass `--require-probes` in CI to exit `1` if zero probes execute or any enabled target is skipped (such as auto-discovered untrusted `.codex/config.toml` project configs flagged by `MCP014`).

## Local Web Control Plane (`mcp-remedy ui`)

`mcp-remedy ui` serves a native ES-Module local control plane on `127.0.0.1` with a private session token, strict CSP, light/dark themes, and English/Chinese switching. Try `mcp-remedy ui --demo` with synthetic data (never reads local files).

- **Permission model**: Read-only by default. Pass `--allow-writes` to enable reviewed config mutations and `--allow-probes` to enable live sessions and probes. The backend publishes per-target `can_edit`, `can_probe`, and `can_connect` capabilities with localized reasons — restricted targets (untrusted Codex project configs, unresolved VS Code inputs, diverging shared `.mcp.json`, disabled entries) disable restricted controls up front and remain enforced on the backend.
- **Servers & Matrix**: View structural validity (`Valid`, `Drift`, `Invalid`, `Disabled`), restricted badges, per-client toggle support, visual **Server Editor** with **field-level redacted change previews** (`added`, `modified`, `removed`, `unchanged` — zero plaintext/prefix/length/hash), **+ New server**, **+ Add template**, **Sync**, **Safe fix**, and **Backups**.
- **Session Inspector** (`--allow-probes`): Persistent warm sessions backed by `SessionPool` (single-flight concurrent connection sharing, parallel distinct targets, automatic idle TTL expiry, and invalidation when file revision, client interpretation, or explicit forwarded env vars change), manual **Refresh tools** with before/after diff (`added`/`removed`/`unchanged`, timestamps, stale-list retention on error, and auth-context isolation), **JSON Schema forms** with persistent drafts across repeated tool calls, **Resources**, **Prompts**, redacted **Stderr logs**, **Ping**, and memory-only **OAuth 2.1** controls.
- **Diagnostics & Tokens**: Interactive **Tool Visibility & Filter Analysis** query bar (pure static/cached — never launches live probes), severity-filtered findings with concrete field/ID details, 8-stage failure cards with probe coverage stats, token budget breakdown, cross-client field diff, and redacted Markdown, HTML, or SARIF 2.1.0 exports.

Keep the private loopback URL to yourself.

![MCP Remedy local control plane showing cross-client server matrix, KPI strip, and diagnostics](docs/dashboard.png)

## Transactional Editing & Client-Aware Lifecycle

All config writes share a unified transactional `MutationEngine` that preserves JSONC comments, TOML structure, unknown client-specific fields, checks file revisions against concurrent edits, reports field-level redacted diffs (`env.MODE: modified`, `headers.Authorization: credential replaced`), and creates `.bak.*` backups automatically (skip with `--no-backup`). No-op edits write zero files and create zero backups.

```sh
mcp-remedy clients cursor --json
mcp-remedy edit github --to cursor --set-env LOG_LEVEL=debug --dry-run
mcp-remedy disable github --to gemini-cli --dry-run
mcp-remedy remove github --to .vscode/mcp.json --dry-run
```

Clients that ignore per-server config toggles (Cursor, VS Code, Claude Desktop, Claude Code, Copilot CLI, Zed, Continue, Trae) refuse unsupported `disable`/`enable` writes with an explicit explanation; Gemini CLI toggles natively via `mcp.excluded`.

## Live Protocol (`2026-07-28` + Legacy), Tools, Resources, Prompts & OAuth 2.1

Dual-path MCP protocol negotiation supports stateless **MCP `2026-07-28`** (`server/discover`, per-request `_meta`, HTTP routing headers, `-32022` fallback, and MRTR `resultType: "input_required"`) alongside stateful **`2025-11-25` ~ `2024-11-05`** servers.

```sh
# Test one tool, read a resource, or render a prompt
mcp-remedy call --client cursor --server filesystem --tool list_directory --args '{"path":"."}'
mcp-remedy resource --client cursor --server filesystem --uri file:///workspace/README.md
mcp-remedy prompt --client cursor --server docs --name summarize --args '{"topic":"mcp"}'

# Unified OAuth 2.1 endpoint discovery & browser PKCE S256 login (memory-only, never written to disk)
mcp-remedy auth discover --url https://mcp.example.com/mcp
mcp-remedy auth login --client opencode --server remote-docs --probe
```

## Manage MCP from Your AI Assistant (`mcp-remedy serve`)

Register `mcp-remedy serve` in any supported client with `mcp-remedy self-install --to cursor`. Default `serve` exposes **13** diagnostic and planning tools over dual-stack `2026-07-28` + legacy stdio JSON-RPC:

- Pure static / read-only & planning (`readOnlyHint: true`): `scan_configs`, `explain_configs`, `diff_configs`, `list_backups`, `server_matrix`, `list_rules`, `inspect_client_capabilities`, `plan_edit`, `plan_fix`, `plan_sync`, `snapshot_schema`.
- Live-capable (`readOnlyHint: false`): `check_configs` (supports optional `probe`, `deep`, `explain`) and `audit_tokens`.
- Opt-in write (`serve --allow-writes` only): `apply_edit` (requires explicit `confirm: true` and `expected_revision`).

## Exit Codes

- `0`: Completed without errors (and without warnings under `--strict`, and with required probes passing under `--require-probes`).
- `1`: Diagnostic errors, failed live probes, incomplete audits, exceeded token growth limits, `diff` differences, warnings under `--strict`, or zero/skipped probes under `--require-probes`.
- `2`: Invalid CLI arguments, unreadable/missing explicit target, or invalid policy file.

## Glama MCP Server Listing

View **[mcp-remedy on Glama](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)** to browse tools or test online with [MCP Inspector](https://glama.ai/mcp/inspector).

[![mcp-remedy MCP server – quality and maintenance score on Glama](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy/badges/card.svg)](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)

---

## Contributing & License

Contributions, bug reports, and verified third-party client evidence are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under [MIT](LICENSE).
