"""Offline launch and credential hygiene. Never evaluate command lines or resolve DNS."""

from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path, PureWindowsPath

from . import rules
from .endpoints import origin
from .models import ClientConfig, DiagnosticIssue, ServerSpec

_ENV = re.compile(
    r"(?<!\$)\$\{(?:env:)?([A-Za-z_][A-Za-z_0-9]*)\}|(?<!\$)\{env:([A-Za-z_][A-Za-z_0-9]*)\}"
)
_NPM = re.compile(r"(?:@[\w.-]+/)?[\w.-]+(?:@(.+))?")
_VERSION = re.compile(r"v?\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?")
_PYTHON = re.compile(
    r"[\w.-]+(?:\[[\w,.-]+\])?(?:(?:==|@)(\d+(?:\.\d+)*(?:[a-z]+\d+)?(?:\.[a-z]+\d+)?))?",
    re.IGNORECASE,
)
_SKIP_VALUE = {
    "--index",
    "--index-url",
    "--registry",
    "--python",
    "-p",
    "--directory",
    "--cache-dir",
    "--config-file",
    "--default-index",
    "--env-file",
    "--with",
    "--extra-index-url",
    "--prefix",
    "--userconfig",
    "--loglevel",
}


def _base(cmd: str) -> str:
    return re.sub(r"\.(exe|cmd|bat)$", "", PureWindowsPath(cmd.strip().strip('"')).name.lower())


def _unpinned(cmd: str, args: list[str]) -> bool:
    if cmd not in ("npx", "uvx"):
        return False
    flags = ("--package", "-p") if cmd == "npx" else ("--from",)
    i = 0
    while i < len(args):
        arg = args[i]
        name, sep, value = arg.partition("=")
        if name in flags:
            arg = value if sep else (args[i + 1] if i + 1 < len(args) else "")
        elif arg.startswith("-"):
            i += 2 if name in _SKIP_VALUE and not sep else 1
            continue
        if not arg or arg.startswith((".", "/", "file:", "git+")):
            return False
        if cmd == "npx":
            match = _NPM.fullmatch(arg)
            return bool(match and not _VERSION.fullmatch(match[1] or ""))
        if (match := _PYTHON.fullmatch(arg)) and match[1]:
            return False
        return bool(re.match(r"^[\w.-]+(?:\[[\w,.-]+\])?(?:$|[=<>!~@])", arg))
    return False


def _broad(value: str) -> bool:
    value = value.strip().strip('"').replace("\\", "/").rstrip("/")
    home = Path.home().as_posix().rstrip("/")
    return (
        value in ("", "~", "$HOME", "${HOME}", "%USERPROFILE%", "${env:USERPROFILE}")
        or bool(re.fullmatch("[A-Za-z]:", value))
        or (value.casefold() == home.casefold() if os.name == "nt" else value == home)
    )


def _docker_risk(args: list[str]) -> bool:
    for i, arg in enumerate(args):
        flag, sep, value = arg.partition("=")
        if flag == "--privileged" and value.lower() not in ("false", "0"):
            return True
        if flag not in ("-v", "--volume", "--mount"):
            continue
        if not sep:
            value = args[i + 1] if i + 1 < len(args) else ""
        if flag == "--mount":
            attrs = dict(part.split("=", 1) for part in value.split(",") if "=" in part)
            source = attrs.get("source") or attrs.get("src")
        else:
            source = re.split(r":(?=/)", value, maxsplit=1)[0]
        if source and (_broad(source) or source.endswith("/docker.sock")):
            return True
    return False


def _launch(spec: ServerSpec) -> tuple[str, list[str], bool]:
    cmd, args = _base(spec.command or ""), spec.args
    risky = spec.raw.get("shell") is True or spec.raw.get("shell") == "true"
    if cmd == "cmd":
        risky |= any(re.search(r"(?<!\^)[|&<>]|[\r\n]", v) is not None for v in args)
        for i, arg in enumerate(args[:-1]):
            if arg.lower() in ("/c", "/k"):
                return _base(args[i + 1]), args[i + 2 :], risky
    elif cmd in ("sh", "bash", "zsh", "dash", "powershell", "pwsh"):
        for i, arg in enumerate(args[:-1]):
            if arg.lower() in ("-c", "-lc", "-command"):
                risky |= bool(re.search(r"(?<!\\)[|&;<>]|\$\(|[\r\n]", args[i + 1]))
    return cmd, args, risky


def _remote(spec: ServerSpec) -> tuple[str, bool] | None:
    """Return a message and whether the finding is informational."""
    try:
        scheme, host, _ = origin((spec.url or "").strip())
    except ValueError:
        return None
    host = host.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        public = "." in host and not host.endswith((".local", ".internal", ".test", ".invalid"))
    else:
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback:
            return None
        public = ip.is_global
    if scheme == "http":
        return "Non-loopback HTTP endpoint uses plaintext transport.", False
    if public and not (
        spec.raw.get("oauth") is not None
        and spec.raw.get("oauth") is not False
        or spec.raw.get("bearer_token_env_var")
        or spec.raw.get("env_http_headers")
        or any(re.search("auth|token|key|cookie", k, re.IGNORECASE) for k in spec.headers)
        or "?" in (spec.url or "")
    ):
        return (
            "No configured authentication is visible for a potentially public HTTPS endpoint.",
            True,
        )
    return None


def _missing_env(spec: ServerSpec) -> list[str]:
    names = set()
    for value in [
        spec.command or "",
        spec.url or "",
        spec.cwd or "",
        *spec.args,
        *spec.env.values(),
        *spec.headers.values(),
    ]:
        for match in _ENV.finditer(value):
            name = match[1] or match[2]
            if name not in (
                "workspaceFolder",
                "workspaceRoot",
                "userHome",
                "file",
                "pathSeparator",
                "cwd",
            ):
                names.add(name)
    forwarded = spec.raw.get("env_vars")
    if isinstance(forwarded, list):
        names.update(v for v in forwarded if isinstance(v, str))
    refs = spec.raw.get("env_http_headers")
    if isinstance(refs, dict):
        names.update(v for v in refs.values() if isinstance(v, str))
    ref = spec.raw.get("bearer_token_env_var")
    if isinstance(ref, str):
        names.add(ref)
    return sorted(
        n for n in names if re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", n) and not os.environ.get(n)
    )


def inspect_launch(cfg: ClientConfig, spec: ServerSpec) -> list[DiagnosticIssue]:
    findings = []

    def add(
        rule: rules.Rule, message: str, *, info: bool = False, fixable: bool | None = None
    ) -> None:
        issue = rule.issue(
            message=message,
            fixable=fixable,
            client_id=cfg.client_id,
            path=str(cfg.path),
            server_name=spec.name,
            suggestion=rule.remediation,
        )
        if info:
            issue.severity = "info"
        findings.append(issue)

    if spec.transport == "stdio":
        cmd, args, risky = _launch(spec)
        if _unpinned(cmd, args):
            add(
                rules.SEC003,
                f"{cmd} package has no exact version pin.",
                fixable=not risky and not spec.invalid_fields(),
            )
        if any("filesystem" in arg.lower() for arg in [spec.name, cmd, *args]) and any(
            arg and _broad(arg) for arg in args
        ):
            add(rules.SEC004, "Filesystem server receives a volume root or home directory.")
        if risky or (cmd in ("docker", "podman") and _docker_risk(args)):
            add(
                rules.SEC005,
                "Review shell interpretation, container privileges or host mounts.",
            )
    elif spec.transport in ("http", "sse"):
        finding = _remote(spec)
        if finding:
            message, info = finding
            add(rules.SEC006, message, info=info)
    missing = _missing_env(spec)
    if missing:
        add(
            rules.SEC007,
            "Environment references unavailable in this process: " + ", ".join(missing),
        )
    return findings
