"""Apply exact versions from a reviewed local file without launching package managers."""

from __future__ import annotations

import re
from pathlib import Path

from .jsonc import strict_loads
from .models import ServerSpec
from .security import _launch, _unpinned

Pins = dict[str, dict[str, str]]
_NAMES = {
    "npx": re.compile(r"(?:@[a-zA-Z0-9_][\w.-]*/)?[a-zA-Z0-9_][\w.-]*", re.ASCII),
    "uvx": re.compile(r"[a-zA-Z0-9][\w.-]*", re.ASCII),
}
_VERSIONS = {
    "npx": re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"),
    "uvx": re.compile(r"[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc|\.post|\.dev)[0-9]+)?"),
}


def load_pins(path: Path) -> Pins:
    if not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("Expected a local version map of at most 1 MiB.")
    try:
        pins = strict_loads(path.read_bytes().decode("utf-8-sig"))
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Invalid JSON version map.") from None
    if not isinstance(pins, dict) or not pins or set(pins) - _NAMES.keys():
        raise ValueError("Use npx or uvx as top-level keys in the version map.")
    for runner, mapping in pins.items():
        if (
            not isinstance(mapping, dict)
            or not mapping
            or any(
                not _NAMES[runner].fullmatch(name)
                or not isinstance(version, str)
                or not _VERSIONS[runner].fullmatch(version)
                for name, version in mapping.items()
            )
        ):
            raise ValueError(
                f"Expected {runner} package names mapped to exact version strings."
            )
    return pins


def apply_pin(spec: ServerSpec, pins: Pins) -> tuple[str, str] | None:
    """Only rewrite unambiguous positional packages or explicit package flags."""
    runner, args, risky = _launch(spec)
    if risky or runner not in pins or not _unpinned(runner, args):
        return None
    flags = ("--package", "-p") if runner == "npx" else ("--from",)
    pos = 0
    prefix = ""
    from_flag = False
    while pos < len(args):
        arg = args[pos]
        flag, sep, value = arg.partition("=")
        if flag in flags:
            from_flag = True
            if sep:
                prefix = flag + "="
                arg = value
            elif pos + 1 < len(args):
                pos += 1
                arg = args[pos]
            else:
                return None
        elif (
            flag in ("--yes", "-y", "--quiet", "-q", "--no-install", "--isolated", "--")
            and not sep
        ):
            pos += 1
            continue
        elif arg.startswith("-"):
            # Unknown options could consume a positional value.
            return None
        package = arg.removesuffix("@latest")
        version = pins[runner].get(package)
        if not version:
            return None
        separator = "==" if runner == "uvx" and from_flag else "@"
        replacement = package + separator + version
        spec.args[len(spec.args) - len(args) + pos] = prefix + replacement
        return arg, replacement
    return None
