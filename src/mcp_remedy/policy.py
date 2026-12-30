"""Explicit, declarative team settings. No plugins, shell commands or value interpolation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import get_args
from urllib.parse import urlsplit

from .clients import EnvStyle, ProfileOverride
from .discovery import CLIENT_REGISTRY, ExtraClient, infer_config_format
from .formats.toml import tomllib
from .models import ClientConfig, ConfigFormat, DiagnosticIssue, ServerSpec
from .redaction import scrub
from .rules import RULES, Rule
from .storage import validate_file_path
from .templates import Template, parse_templates_table

_FIELDS = {"command", "args", "transport", "server", "env", "headers", "host", "cwd"}
_OPERATORS = {"equals", "matches", "not_matches", "contains", "missing", "present"}
_RESERVED = {"custom", "bundle", "self", "template", "constructor", "prototype"}
_TOGGLE_VALUES = {"disabled", "enabled", "none"}
_ENV_STYLES = set(get_args(EnvStyle))
_PATTERN = re.compile(r"^[A-Za-z0-9_*?-]{1,128}$")


@dataclass(frozen=True)
class Scope:
    client: str = "*"
    server: str = "*"

    def accepts(self, client: str, server: str | None) -> bool:
        return fnmatchcase(client, self.client) and fnmatchcase(server or "", self.server)


@dataclass(frozen=True)
class Check:
    rule: Rule
    scope: Scope
    field: str
    operator: str
    value: str

    def matches(self, spec: ServerSpec) -> bool:
        if self.field == "host":
            try:
                values = [urlsplit(spec.url or "").hostname or ""]
            except ValueError:
                return False
        elif self.field == "server":
            values = [spec.name]
        elif self.field in ("env", "headers", "args"):
            # Mappings expose names only. No secret values can be referenced.
            values = list(getattr(spec, self.field))
        else:
            values = [getattr(spec, self.field) or ""]
        values = [v for v in values if v]
        if self.operator in ("present", "missing"):
            found = self.value in values if self.value else bool(values)
            return found == (self.operator == "present")
        if self.operator == "equals":
            return self.value in values
        if self.operator == "contains":
            return any(self.value in item for item in values)
        matched = any(fnmatchcase(item, self.value) for item in values)
        return bool(values) and (matched == (self.operator == "matches"))


@dataclass(frozen=True)
class Policy:
    clients: tuple[ExtraClient, ...] = ()
    checks: tuple[Check, ...] = ()
    exceptions: tuple[tuple[str, Scope], ...] = ()
    profile_overrides: dict[str, ProfileOverride] = field(default_factory=dict)
    ignored_env: tuple[str, ...] = ()
    templates: dict[str, Template] = field(default_factory=dict)

    @property
    def rules(self) -> tuple[Rule, ...]:
        return tuple(c.rule for c in self.checks)

    def apply(
        self, configs: list[ClientConfig], issues: list[DiagnosticIssue]
    ) -> list[DiagnosticIssue]:
        if not self.checks and not self.exceptions:
            return issues
        findings = list(issues)
        for cfg in configs:
            if cfg.parse_error:
                continue
            for spec in cfg.servers.values():
                if spec.disabled or spec.invalid_fields():
                    continue
                for check in self.checks:
                    if check.scope.accepts(cfg.client_id, spec.name) and check.matches(spec):
                        rule = check.rule
                        findings.append(
                            rule.issue(
                                message=rule.title,
                                client_id=cfg.client_id,
                                server_name=spec.name,
                                path=str(cfg.path),
                                suggestion=rule.remediation,
                            )
                        )
        return [
            issue
            for issue in findings
            if not any(
                code == issue.code and scope.accepts(issue.client_id, issue.server_name)
                for code, scope in self.exceptions
            )
        ]


DEFAULT = Policy()


def _text(value, field: str, limit: int = 256) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or value.strip() != value
        or not value.isprintable()
    ):
        raise ValueError(f"Expected printable, nonempty {field} text up to {limit} characters.")
    return value


def _keys(data, allowed: set[str], label: str):
    if not isinstance(data, dict) or data.keys() - allowed:
        raise ValueError(f"Invalid {label} table or unknown key.")


def _array(data, key: str):
    items = data.get(key, [])
    if not isinstance(items, list) or len(items) > 128:
        raise ValueError(f"Expected up to 128 entries in {key}.")
    return items


def _patterns(data: dict, key: str) -> tuple[str, ...]:
    items = _array(data, key)
    out = []
    for item in items:
        text = _text(item, key, 128)
        if not _PATTERN.fullmatch(text):
            raise ValueError(f"Invalid pattern in {key}: {text!r}.")
        out.append(text)
    return tuple(out)


def _parse_override(item: dict) -> ProfileOverride | None:
    toggle = item.get("toggle")
    if toggle is not None and toggle not in _TOGGLE_VALUES:
        raise ValueError("toggle must be disabled, enabled, or none.")
    env_style = item.get("env_style")
    if env_style is not None and env_style not in _ENV_STYLES:
        raise ValueError("Unknown env_style value.")
    injected = _patterns(item, "injected_env")
    placeholders = _patterns(item, "placeholders")
    if toggle is None and env_style is None and not injected and not placeholders:
        return None
    return ProfileOverride(
        toggle=toggle,
        env_style=env_style,
        injected_env=injected,
        placeholders=placeholders,
    )


def load_policy(path: Path) -> Policy:
    path = path.expanduser().absolute()
    validate_file_path(path)
    if not path.is_file() or path.stat().st_size > 262144:
        raise ValueError("Expected a readable team configuration of at most 256 KiB.")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Invalid TOML in team configuration.") from None
    _keys(
        data,
        {
            "version",
            "ignore",
            "ignore_env",
            "clients",
            "profiles",
            "templates",
            "rules",
            "exceptions",
        },
        "configuration",
    )
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Team configuration requires version = 1.")

    ignored_env = _patterns(data, "ignore_env")

    clients = []
    paths = {path.resolve()}
    entries = data.get("clients", {})
    if not isinstance(entries, dict) or len(entries) > 64:
        raise ValueError("Expected up to 64 custom clients.")
    for cid, item in entries.items():
        if (
            cid in CLIENT_REGISTRY
            or cid in _RESERVED
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", cid)
        ):
            raise ValueError("Invalid or reserved client ID.")
        _keys(
            item,
            {"name", "path", "format", "toggle", "env_style", "injected_env", "placeholders"},
            "client",
        )
        name = _text(item.get("name", cid), "client name", 80)
        if any(c in name for c in "<>&|" + chr(96)):
            raise ValueError("Use a plain-text client name.")
        target = Path(_text(item.get("path"), "client path", 4096)).expanduser()
        if not target.is_absolute():
            target = path.parent / target
        validate_file_path(target)
        if target.resolve() in paths:
            raise ValueError("Client paths must be distinct from each other and the policy.")
        paths.add(target.resolve())
        fmt = item.get("format", infer_config_format(target))
        if fmt not in get_args(ConfigFormat):
            raise ValueError("Unknown client format. Choose an existing client adapter.")
        override = _parse_override(item)
        clients.append(ExtraClient(cid, name, fmt, target, profile_override=override))

    profile_overrides: dict[str, ProfileOverride] = {}
    profiles_raw = data.get("profiles", {})
    if not isinstance(profiles_raw, dict) or len(profiles_raw) > 64:
        raise ValueError("Expected up to 64 profile overrides.")
    for cid, item in profiles_raw.items():
        if cid not in CLIENT_REGISTRY:
            raise ValueError(f"Profile override must target a built-in client ID: {cid!r}.")
        _keys(item, {"toggle", "env_style", "injected_env", "placeholders"}, "profile")
        override = _parse_override(item)
        if override is not None:
            profile_overrides[cid] = override

    templates = parse_templates_table(data.get("templates"))

    known_clients = set(CLIENT_REGISTRY) | set(entries) | {"custom"}

    def scope(row):
        client = _text(row.get("client", "*"), "client pattern")
        if not any(fnmatchcase(c, client) for c in known_clients):
            raise ValueError("Client selector does not match any registered ID.")
        return Scope(client, _text(row.get("server", "*"), "server pattern"))

    checks = []
    codes = set(RULES)
    for item in _array(data, "rules"):
        _keys(
            item,
            {
                "code",
                "title",
                "severity",
                "summary",
                "remediation",
                "example",
                "field",
                "operator",
                "value",
                "client",
                "server",
            },
            "rule",
        )
        code = _text(item.get("code"), "code")
        if not re.fullmatch("[A-Z][A-Z_]{1,23}[0-9]{3,5}", code) or code in codes:
            raise ValueError("Expected a unique custom rule code such as TEAM001.")
        codes.add(code)
        field_name = _text(item.get("field"), "field")
        op = _text(item.get("operator"), "operator")
        if field_name not in _FIELDS or op not in _OPERATORS:
            raise ValueError("Unknown rule field or operator.")
        value = _text(item["value"], "value") if "value" in item else ""
        if not value and op not in ("present", "missing"):
            raise ValueError("This operator requires a value.")
        severity = item.get("severity", "warning")
        if severity not in ("info", "warning", "error"):
            raise ValueError("Invalid rule severity.")
        title = _text(item.get("title"), "title")
        rule = Rule(
            code,
            scrub(title),
            severity,
            False,
            scrub(_text(item.get("summary", title), "summary", 1024)),
            scrub(
                _text(
                    item.get("remediation", "Review the team configuration."),
                    "remediation",
                    1024,
                )
            ),
            scrub(
                _text(item.get("example", f"Review the {field_name} field."), "example", 1024)
            ),
        )
        checks.append(Check(rule, scope(item), field_name, op, value))
    exceptions = []
    rows = [{"code": v} for v in _array(data, "ignore")] + _array(data, "exceptions")
    for row in rows:
        _keys(row, {"code", "server", "client", "reason"}, "exception")
        code = _text(row.get("code"), "code")
        if code not in codes or code in ("MCP000", "MCP001", "PROBE001"):
            raise ValueError("Unknown rule or non-suppressible scan failure.")
        if "reason" in row:
            _text(row["reason"], "reason", 1024)
        exceptions.append((code, scope(row)))
    return Policy(
        tuple(clients),
        tuple(checks),
        tuple(exceptions),
        profile_overrides,
        ignored_env,
        templates,
    )
