"""Console and JSON output helpers."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ..models import ClientConfig
from ..redaction import protected_values, scrub


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(text.encode(enc, errors="backslashreplace").decode(enc))


def _error(args: argparse.Namespace, message: str, status: int = 2) -> int:
    message = scrub(message)
    _safe_print(
        json.dumps({"error": message, "exit_code": status})
        if args.json
        else f"Error: {message}"
    )
    return status


def _json(
    data: Any,
    configs: list[ClientConfig] | None = None,
    *,
    extra: tuple[str, ...] = (),
    **kwargs: Any,
) -> str:
    secrets = (*protected_values(configs or []), *extra)
    return json.dumps(scrub(data, secrets), **kwargs)
