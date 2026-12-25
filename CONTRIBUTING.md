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
2. If the client uses a distinct schema format, add read/write handling in `src/mcp_remedy/parsers.py`.
3. Add unit tests in `tests/test_discovery.py` and `tests/test_parsers.py`.
4. Update the supported clients table in `README.md` and `README.zh-CN.md`.

## Pull Request Guidelines

- Keep runtime dependencies minimal (zero third-party runtime dependencies on Python 3.11+).
- Ensure all diagnostic rules include actionable remediation advice.
- Never modify user config files without creating a backup first (unless explicitly requested otherwise).
