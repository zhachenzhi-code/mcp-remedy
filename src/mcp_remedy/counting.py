"""Token counting strategies. Only explicitly selected encodings import tiktoken."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Standard tiktoken cache entries and verified vocabulary digests from
# https://github.com/openai/tiktoken/blob/main/tiktoken_ext/openai_public.py
_VOCABS = {
    "o200k_base": (
        "fb374d419588a4632f3f557e76b4b70aebbca790",
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    ),
    "cl100k_base": (
        "9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    ),
}


def parse_window(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]{0,9})([km]?)", value.strip().lower())
    if not match:
        raise ValueError(
            "--context-window expects a positive token count, e.g. 128K, 200K or 1M."
        )
    return int(match[1]) * {"": 1, "k": 1000, "m": 1_000_000}[match[2]]


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return max(1, math.ceil(cjk / 1.5 + (len(text) - cjk) / 3.8))


@dataclass(frozen=True)
class Counter:
    name: str = "estimated"
    text: Callable[[str], int] = estimate_text_tokens
    warning: str | None = None

    @property
    def mode(self) -> str:
        return "estimated" if self.name == "estimated" else "exact"

    def tool(self, item: dict[str, Any]) -> int:
        serialized = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        # Legacy estimates include a wrapper allowance. Exact mode counts only compact JSON.
        return self.text(serialized) + (12 if self.mode == "estimated" else 0)


def _encoding(name: str):
    import tiktoken

    # get_encoding downloads missing or damaged vocabularies. Preflight the cache
    # before asking it to load anything, including in air-gapped CI jobs.
    folder = os.environ.get("TIKTOKEN_CACHE_DIR", os.environ.get("DATA_GYM_CACHE_DIR"))
    if folder == "":
        raise ValueError("Cache disabled.")
    cache = Path(folder) if folder else Path(tempfile.gettempdir()) / "data-gym-cache"
    filename, digest = _VOCABS[name]
    path = cache / filename
    if (
        not path.is_file()
        or path.stat().st_size > 5_000_000
        or hashlib.sha256(path.read_bytes()).hexdigest() != digest
    ):
        raise ValueError("Missing or invalid cached vocabulary.")
    return tiktoken.get_encoding(name)


def select_counter(name: str, required: bool = False) -> Counter:
    if name == "estimated":
        if not required:
            return Counter()
        name = "o200k_base"
    if name not in _VOCABS:
        raise ValueError("Unknown encoding.")
    try:
        encoding = _encoding(name)
    except (ImportError, OSError, ValueError, RuntimeError):
        warning = f"{name} unavailable. Install mcp-remedy[tiktoken] and cache the vocabulary with tiktoken.get_encoding('{name}') before auditing."
        if required:
            raise ValueError(warning) from None
        return Counter(warning=warning + " Using estimated tokens.")
    return Counter(name, lambda text: len(encoding.encode_ordinary(text)))


ESTIMATOR = Counter()
