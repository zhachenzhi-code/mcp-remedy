# Contributing to mcp-remedy

Thanks for your interest in contributing to **mcp-remedy**!

## Development Setup

```bash
git clone https://github.com/zhachenzhi-code/mcp-remedy.git
cd mcp-remedy
uv venv
uv pip install -e ".[dev]"
```

Or using standard Python:

```bash
python -m pip install -e ".[dev]"
```

## Running Tests

```bash
pytest -v
# or without pytest installed:
python -m unittest discover -s tests -v
```

## Adding Support for a New AI Client

1. Add the client descriptor and default config paths in `src/mcp_remedy/discovery.py`.
2. Add normalization to `formats/entries.py` and native edits to `formats/writer.py`. Keep file safety and whole-document validation in `parsers.py`.
3. Add a synthetic configuration under `tests/fixtures/` named after the client ID. Extend the matrix in `docs/compatibility.md` and verify dry runs, idempotence and rollback.
4. Update the supported clients table in `README.md` and `README.zh-CN.md`.

## Pull Request Guidelines

- Keep runtime dependencies minimal (zero third-party runtime dependencies on Python 3.11+).
- Ensure all diagnostic rules include actionable remediation advice.
- Never modify user config files without creating a backup first (unless explicitly requested otherwise).

## Code map

- `src/mcp_remedy/cli.py` validates selections and dispatches subcommands. Put flags in `arguments.py` and handlers in `commands/`. Shell completions derive their choices from the same parser.
- `formats/entries.py` normalizes server entries. `formats/toml.py` handles Codex tables, `formats/writer.py` patches native fields and `jsonc.py` preserves JSONC offsets.
- `offline.py` reads complete tools/list exports without discovery. `counting.py` selects the counter. `tokens.py` aggregates costs and recommendations. `baseline.py` rejects incompatible counting modes.
- `fixer.py` computes repair plans and applies conflict-checked writes. Keep optional edits in `field_fixes.py` or `pins.py`. Avoid exposing values in action objects, exceptions and snapshots.

## Before opening a pull request

Run the full suite in a clean environment with no optional libraries. On Python 3.10 install the declared `tomli` dependency. Exercise opt-in counting in a second environment.

```sh
python -m pip install -e ".[dev,tiktoken]"
python -c "import tiktoken as t; t.get_encoding('o200k_base'); t.get_encoding('cl100k_base')"
python -m unittest discover -s tests -p "test_v06*.py" -v
mcp-remedy audit --schema-file docs/examples/tools.json --tokenizer cl100k_base --require-exact --json
uv build
```

The vocabulary preparation command needs network access on first use. Set `TIKTOKEN_CACHE_DIR` to a dedicated directory for repeatable CI jobs. Review any new snapshot fields for privacy. Never use live production credentials or unreviewed server definitions in tests.

## Dashboard changes

Use `mcp-remedy ui --demo` for screenshots. The demonstration bypasses client discovery and live servers. The HTML, CSS and JavaScript live in `src/mcp_remedy/dashboard.html`. No frontend build step is required. Keep the screen and download projections in `dashboard_data.py` free of raw config values, local paths and server-controlled logs.

Run `python -m unittest discover -s tests -p "test_v07_dashboard.py"`. Check a narrow viewport, both languages, all downloads, a stale scan, and an empty workspace. For a live smoke test, use the development fake server in a temporary config. Never accept a new executable, path or endpoint from a browser request.
