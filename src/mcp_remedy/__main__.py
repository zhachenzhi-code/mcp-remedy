"""Module entrypoint for `python -m mcp_remedy`."""

from __future__ import annotations

import sys

if not __package__:
    # Absolute script entry used by self-install. -I prevents imports from the client's cwd.
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from mcp_remedy.cli import main
else:
    from .cli import main

if __name__ == "__main__":
    sys.exit(main())
