"""Unified configuration mutation transaction engine.

Every write path (edit, enable/disable, remove, add, fix, sync, import, self-install,
and dashboard edits) stages atomic operations into a validated MutationPlan before
writing anything to disk.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from . import jsonc
from .clients import profile_for
from .endpoints import valid_http_url
from .formats.entries import ConfigError
from .formats.toml import _render_toml
from .formats.writer import (
    _apply_fields,
    _clear_entry_disabled_flags,
    _fixed_entry,
    _toggle,
    apply_exclude_list_toggle,
    build_native_entry,
    cleanup_exclude_lists,
    commit_entries,
    document_entries,
    patch_native_entry,
)
from .models import ClientConfig, FixAction, ServerSpec, Transport, valid_server_name
from .parsers import _parse_document, load_client_config
from .redaction import SECRET_FLAG, SECRET_KEY
from .storage import fingerprint, replace_file, validate_file_path

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _no_nul(value: str, label: str) -> str:
    if "\x00" in value:
        raise ValueError(f"{label} cannot contain NUL bytes.")
    return value


def _parse_kv(items: Sequence[str], *, label: str, validate_env: bool = False) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw in items:
        _no_nul(raw, label)
        key, sep, value = raw.partition("=")
        if not sep or not key or key != key.strip():
            raise ValueError(f"Expected {label} KEY=VALUE.")
        if validate_env and not _ENV_NAME.fullmatch(key):
            raise ValueError(f"Invalid environment variable name: {key!r}.")
        if not validate_env and any(ch in "\r\n:" for ch in key):
            raise ValueError(f"Invalid header name: {key!r}.")
        parsed[key] = value
    return parsed


@dataclass(frozen=True)
class ServerPatch:
    """Lossless in-place modifications to one existing configured server."""

    command: str | None = None
    clear_command: bool = False
    args: tuple[str, ...] | None = None
    clear_args: bool = False
    add_args: tuple[str, ...] = ()
    remove_args: tuple[str, ...] = ()
    set_env: tuple[tuple[str, str], ...] = ()
    unset_env: tuple[str, ...] = ()
    url: str | None = None
    clear_url: bool = False
    set_headers: tuple[tuple[str, str], ...] = ()
    unset_headers: tuple[str, ...] = ()
    cwd: str | None = None
    clear_cwd: bool = False
    transport: Transport | None = None

    def is_empty(self) -> bool:
        return (
            self.command is None
            and not self.clear_command
            and self.args is None
            and not self.clear_args
            and not self.add_args
            and not self.remove_args
            and not self.set_env
            and not self.unset_env
            and self.url is None
            and not self.clear_url
            and not self.set_headers
            and not self.unset_headers
            and self.cwd is None
            and not self.clear_cwd
            and self.transport is None
        )

    def validate(self) -> None:
        if self.is_empty():
            raise ValueError("Specify at least one field to edit.")
        if self.command is not None and self.clear_command:
            raise ValueError("Cannot combine --command and --clear-command.")
        if self.url is not None and self.clear_url:
            raise ValueError("Cannot combine --url and --clear-url.")
        if self.cwd is not None and self.clear_cwd:
            raise ValueError("Cannot combine --cwd and --clear-cwd.")
        if self.command is not None and self.url is not None:
            raise ValueError("Cannot set both --command and --url on the same server.")
        if (self.args is not None or self.clear_args) and (
            self.add_args or self.remove_args or (self.args is not None and self.clear_args)
        ):
            raise ValueError(
                "Cannot combine --arg / --clear-args with --add-arg or --remove-arg."
            )
        if self.command is not None:
            _no_nul(self.command, "command")
            if not self.command.strip():
                raise ValueError("Command cannot be empty.")
        if self.url is not None:
            _no_nul(self.url, "url")
            if not valid_http_url(self.url.strip()):
                raise ValueError("Use a valid http:// or https:// URL without credentials.")
        if self.cwd is not None:
            _no_nul(self.cwd, "cwd")
            if not self.cwd.strip():
                raise ValueError("Working directory cannot be empty (use --clear-cwd).")
        for arg in (*(self.args or ()), *self.add_args, *self.remove_args):
            _no_nul(arg, "arg")
        for key, value in self.set_env:
            if not _ENV_NAME.fullmatch(key):
                raise ValueError(f"Invalid environment variable name: {key!r}.")
            _no_nul(value, "env value")
        for key in self.unset_env:
            if not _ENV_NAME.fullmatch(key):
                raise ValueError(f"Invalid environment variable name: {key!r}.")
        for key, value in self.set_headers:
            if not key or key != key.strip() or any(ch in "\r\n:" for ch in key):
                raise ValueError(f"Invalid header name: {key!r}.")
            _no_nul(value, "header value")
        for key in self.unset_headers:
            if not key or key != key.strip():
                raise ValueError(f"Invalid header name: {key!r}.")
        if self.transport is not None and self.transport not in ("stdio", "http", "sse"):
            raise ValueError("Transport must be stdio, http, or sse.")

    def updated_fields(self) -> list[str]:
        fields: list[str] = []
        if self.command is not None or self.clear_command:
            fields.append("command")
        if self.args is not None or self.clear_args or self.add_args or self.remove_args:
            fields.append("args")
        if self.set_env or self.unset_env:
            fields.append("env")
        if self.url is not None or self.clear_url:
            fields.append("url")
        if self.set_headers or self.unset_headers:
            fields.append("headers")
        if self.cwd is not None or self.clear_cwd:
            fields.append("cwd")
        if self.transport is not None:
            fields.append("transport")
        return fields

    def secret_values(self) -> tuple[str, ...]:
        secrets: set[str] = set()
        for key, value in (*self.set_env, *self.set_headers):
            if len(value) >= 2:
                secrets.add(value)
                if SECRET_KEY.search(key) and value.lower().startswith(("bearer ", "basic ")):
                    tok = value.split(" ", 1)[1].strip()
                    if len(tok) >= 2:
                        secrets.add(tok)
        all_args = list(self.args or ()) + list(self.add_args)
        for idx, arg in enumerate(all_args):
            key, sep, value = arg.partition("=")
            if SECRET_FLAG.fullmatch(key):
                if sep and len(value) >= 2:
                    secrets.add(value)
                elif not sep and idx + 1 < len(all_args) and len(all_args[idx + 1]) >= 2:
                    secrets.add(all_args[idx + 1])
        return tuple(sorted(secrets, key=len, reverse=True))

    @classmethod
    def from_cli(
        cls,
        *,
        command: str | None = None,
        clear_command: bool = False,
        args: Sequence[str] | None = None,
        clear_args: bool = False,
        add_args: Sequence[str] | None = None,
        remove_args: Sequence[str] | None = None,
        set_env: Sequence[str] | None = None,
        unset_env: Sequence[str] | None = None,
        url: str | None = None,
        clear_url: bool = False,
        set_headers: Sequence[str] | None = None,
        unset_headers: Sequence[str] | None = None,
        cwd: str | None = None,
        clear_cwd: bool = False,
        transport: Transport | None = None,
    ) -> ServerPatch:
        env_map = _parse_kv(set_env or (), label="--set-env", validate_env=True)
        header_map = _parse_kv(set_headers or (), label="--set-header", validate_env=False)
        patch = cls(
            command=command,
            clear_command=clear_command,
            args=tuple(args) if args is not None else None,
            clear_args=clear_args,
            add_args=tuple(add_args or ()),
            remove_args=tuple(remove_args or ()),
            set_env=tuple(env_map.items()),
            unset_env=tuple(unset_env or ()),
            url=url,
            clear_url=clear_url,
            set_headers=tuple(header_map.items()),
            unset_headers=tuple(unset_headers or ()),
            cwd=cwd,
            clear_cwd=clear_cwd,
            transport=transport,
        )
        patch.validate()
        return patch

    @classmethod
    def from_mapping(cls, payload: dict[str, Any]) -> ServerPatch:
        """Build and validate a ServerPatch from a structured API dict (e.g. dashboard)."""
        allowed = {
            "command",
            "clear_command",
            "args",
            "clear_args",
            "add_args",
            "remove_args",
            "set_env",
            "unset_env",
            "url",
            "clear_url",
            "set_headers",
            "unset_headers",
            "cwd",
            "clear_cwd",
            "transport",
        }
        if not isinstance(payload, dict) or payload.keys() - allowed:
            raise ValueError("Invalid edit payload.")

        def _opt_str(key: str) -> str | None:
            val = payload.get(key)
            if val is not None and not isinstance(val, str):
                raise ValueError(f"Expected string for {key}.")
            return val

        def _opt_bool(key: str) -> bool:
            val = payload.get(key, False)
            if type(val) is not bool:
                raise ValueError(f"Expected boolean for {key}.")
            return val

        def _opt_str_list(key: str) -> tuple[str, ...] | None:
            if key not in payload or payload[key] is None:
                return None
            val = payload[key]
            if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
                raise ValueError(f"Expected list of strings for {key}.")
            return tuple(val)

        def _opt_str_map(key: str) -> tuple[tuple[str, str], ...]:
            val = payload.get(key)
            if val is None:
                return ()
            if not isinstance(val, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in val.items()
            ):
                raise ValueError(f"Expected string mapping for {key}.")
            return tuple(val.items())

        patch = cls(
            command=_opt_str("command"),
            clear_command=_opt_bool("clear_command"),
            args=_opt_str_list("args"),
            clear_args=_opt_bool("clear_args"),
            add_args=_opt_str_list("add_args") or (),
            remove_args=_opt_str_list("remove_args") or (),
            set_env=_opt_str_map("set_env"),
            unset_env=_opt_str_list("unset_env") or (),
            url=_opt_str("url"),
            clear_url=_opt_bool("clear_url"),
            set_headers=_opt_str_map("set_headers"),
            unset_headers=_opt_str_list("unset_headers") or (),
            cwd=_opt_str("cwd"),
            clear_cwd=_opt_bool("clear_cwd"),
            transport=_opt_str("transport"),  # type: ignore[arg-type]
        )
        patch.validate()
        return patch


@dataclass(frozen=True)
class UpsertServer:
    name: str
    spec: ServerSpec
    overwrite: bool = True
    reason: str = ""


@dataclass(frozen=True)
class PatchServer:
    name: str
    patch: ServerPatch
    reason: str = ""


@dataclass(frozen=True)
class FixServer:
    name: str
    spec: ServerSpec
    actions: tuple[FixAction, ...] = ()


@dataclass(frozen=True)
class ToggleServer:
    name: str
    disabled: bool


@dataclass(frozen=True)
class RemoveServer:
    name: str


MutationOp = UpsertServer | PatchServer | FixServer | ToggleServer | RemoveServer


@dataclass(frozen=True)
class FieldDiff:
    """Redacted field-level diff entry (never includes plaintext values, prefixes, lengths or hashes)."""

    field: str
    change: Literal["added", "removed", "modified", "unchanged"]
    redacted: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "change": self.change,
            "redacted": self.redacted,
            "note": self.note,
        }


def summarize_field_diffs(
    before: ServerSpec | None,
    after: ServerSpec | None,
    patch: ServerPatch | None = None,
) -> tuple[FieldDiff, ...]:
    """Produce non-secret field-level change descriptions for CLI, Web, and MCP previews."""
    diffs: list[FieldDiff] = []

    def _scalar(name: str, old_val: Any, new_val: Any, *, touched: bool = False, redacted: bool = False):
        if old_val == new_val:
            if touched:
                diffs.append(FieldDiff(name, "unchanged", redacted=redacted, note="unchanged"))
            return
        if old_val is None or old_val == "":
            diffs.append(
                FieldDiff(
                    name,
                    "added",
                    redacted=redacted,
                    note="value set (hidden)" if redacted else "added",
                )
            )
        elif new_val is None or new_val == "":
            diffs.append(FieldDiff(name, "removed", redacted=redacted, note="removed"))
        else:
            diffs.append(
                FieldDiff(
                    name,
                    "modified",
                    redacted=redacted,
                    note="value modified (hidden)" if redacted else "modified",
                )
            )

    if before is None and after is not None:
        _scalar("transport", None, after.transport)
        if after.command:
            _scalar("command", None, after.command)
        if after.args:
            diffs.append(FieldDiff("args", "added", redacted=False, note="added"))
        if after.url:
            _scalar("url", None, after.url, redacted="?" in after.url or "@" in after.url)
        if after.cwd:
            _scalar("cwd", None, after.cwd)
        for k in sorted(after.env):
            note = "credential added (hidden)" if SECRET_KEY.search(k) else "value added (hidden)"
            diffs.append(FieldDiff(f"env.{k}", "added", redacted=True, note=note))
        for k in sorted(after.headers):
            note = (
                "credential added (hidden)" if SECRET_KEY.search(k) else "value added (hidden)"
            )
            diffs.append(FieldDiff(f"headers.{k}", "added", redacted=True, note=note))
        return tuple(diffs)

    if before is not None and after is None:
        diffs.append(FieldDiff("server", "removed", redacted=False, note="server entry removed"))
        return tuple(diffs)

    assert before is not None and after is not None
    _scalar("transport", before.transport, after.transport, touched=bool(patch and patch.transport))
    _scalar(
        "command",
        before.command,
        after.command,
        touched=bool(patch and (patch.command is not None or patch.clear_command)),
    )
    args_touched = bool(
        patch
        and (
            patch.args is not None
            or patch.clear_args
            or patch.add_args
            or patch.remove_args
        )
    )
    if before.args != after.args:
        if not before.args:
            diffs.append(FieldDiff("args", "added", redacted=False, note="added"))
        elif not after.args:
            diffs.append(FieldDiff("args", "removed", redacted=False, note="removed"))
        else:
            diffs.append(FieldDiff("args", "modified", redacted=False, note="modified"))
    elif args_touched:
        diffs.append(FieldDiff("args", "unchanged", redacted=False, note="unchanged"))

    url_sensitive = bool((before.url and ("?" in before.url or "@" in before.url)) or (after.url and ("?" in after.url or "@" in after.url)))
    _scalar(
        "url",
        before.url,
        after.url,
        touched=bool(patch and (patch.url is not None or patch.clear_url)),
        redacted=url_sensitive,
    )
    _scalar(
        "cwd",
        before.cwd,
        after.cwd,
        touched=bool(patch and (patch.cwd is not None or patch.clear_cwd)),
    )
    if before.disabled != after.disabled:
        diffs.append(
            FieldDiff(
                "disabled",
                "modified",
                redacted=False,
                note="disabled" if after.disabled else "enabled",
            )
        )

    patched_env_keys = {k for k, _ in (patch.set_env if patch else ())} | set(
        patch.unset_env if patch else ()
    )
    for k in sorted(set(before.env) | set(after.env) | patched_env_keys):
        in_old = k in before.env
        in_new = k in after.env
        is_sec = bool(SECRET_KEY.search(k))
        if not in_old and in_new:
            note = "credential added (hidden)" if is_sec else "value added (hidden)"
            diffs.append(FieldDiff(f"env.{k}", "added", redacted=True, note=note))
        elif in_old and not in_new:
            diffs.append(FieldDiff(f"env.{k}", "removed", redacted=True, note="removed"))
        elif in_old and in_new:
            if before.env[k] != after.env[k]:
                note = "credential replaced (hidden)" if is_sec else "value modified (hidden)"
                diffs.append(FieldDiff(f"env.{k}", "modified", redacted=True, note=note))
            elif k in patched_env_keys:
                diffs.append(FieldDiff(f"env.{k}", "unchanged", redacted=True, note="unchanged"))
        elif k in patched_env_keys:
            diffs.append(FieldDiff(f"env.{k}", "unchanged", redacted=True, note="unchanged"))

    patched_hdr_keys = {k for k, _ in (patch.set_headers if patch else ())} | set(
        patch.unset_headers if patch else ()
    )
    for k in sorted(set(before.headers) | set(after.headers) | patched_hdr_keys):
        in_old = k in before.headers
        in_new = k in after.headers
        is_sec = bool(SECRET_KEY.search(k))
        if not in_old and in_new:
            note = "credential added (hidden)" if is_sec else "value added (hidden)"
            diffs.append(FieldDiff(f"headers.{k}", "added", redacted=True, note=note))
        elif in_old and not in_new:
            diffs.append(FieldDiff(f"headers.{k}", "removed", redacted=True, note="removed"))
        elif in_old and in_new:
            if before.headers[k] != after.headers[k]:
                note = "credential replaced (hidden)" if is_sec else "value modified (hidden)"
                diffs.append(FieldDiff(f"headers.{k}", "modified", redacted=True, note=note))
            elif k in patched_hdr_keys:
                diffs.append(
                    FieldDiff(f"headers.{k}", "unchanged", redacted=True, note="unchanged")
                )
        elif k in patched_hdr_keys:
            diffs.append(
                FieldDiff(f"headers.{k}", "unchanged", redacted=True, note="unchanged")
            )

    return tuple(diffs)


@dataclass(frozen=True)
class ServerChange:
    action: Literal["add", "update", "edit", "fix", "enable", "disable", "remove"]
    server: str
    changed: bool
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    updated_fields: tuple[str, ...] = ()
    details: tuple[dict[str, Any], ...] = ()
    field_changes: tuple[FieldDiff, ...] = ()

    def change_summary(self) -> dict[str, Any]:
        counts = {"added": 0, "modified": 0, "removed": 0, "unchanged": 0}
        for item in self.field_changes:
            counts[item.change] += 1
        return {
            "changed_count": counts["added"] + counts["modified"] + counts["removed"],
            **counts,
            "reconnect_recommended": self.changed,
        }

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "action": self.action,
            "server": self.server,
            "changed": self.changed,
            "before": self.before,
            "after": self.after,
        }
        if self.updated_fields:
            data["updated_fields"] = list(self.updated_fields)
        if self.details:
            data["details"] = list(self.details)
        if self.field_changes:
            data["field_changes"] = [fc.to_dict() for fc in self.field_changes]
            data["change_summary"] = self.change_summary()
        return data


@dataclass
class MutationPlan:
    cfg: ClientConfig
    ops: tuple[MutationOp, ...]
    changes: tuple[ServerChange, ...]
    changed: bool
    rendered: str
    previous_bytes: bytes | None
    revision: str | None
    expect_missing: bool
    encoding: str
    extra_secrets: tuple[str, ...] = ()
    updated_servers: dict[str, ServerSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class MutationResult:
    target: Path
    changed: bool
    dry_run: bool
    backup: Path | None
    changes: tuple[ServerChange, ...]


def _compute_patched_collections(
    before: ServerSpec, patch: ServerPatch
) -> tuple[list[str] | None, dict[str, str] | None, dict[str, str] | None]:
    new_args: list[str] | None = None
    if patch.clear_args:
        new_args = []
    elif patch.args is not None:
        new_args = list(patch.args)
    elif patch.add_args or patch.remove_args:
        items = list(before.args)
        for target in patch.remove_args:
            items = [a for a in items if a != target]
        items.extend(patch.add_args)
        new_args = items

    new_env: dict[str, str] | None = None
    if patch.set_env or patch.unset_env:
        env = dict(before.env)
        for key in patch.unset_env:
            env.pop(key, None)
        for key, value in patch.set_env:
            env[key] = value
        new_env = env

    new_headers: dict[str, str] | None = None
    if patch.set_headers or patch.unset_headers:
        headers = dict(before.headers)
        for key in patch.unset_headers:
            headers.pop(key, None)
        for key, value in patch.set_headers:
            headers[key] = value
        new_headers = headers

    return new_args, new_env, new_headers


def plan_mutations(cfg: ClientConfig, ops: Sequence[MutationOp]) -> MutationPlan:
    """Validate, stage, render and round-trip verify a batch of config mutations."""
    validate_file_path(cfg.path)
    op_tuple = tuple(ops)
    profile = profile_for(cfg)
    fmt = cfg.config_format
    allow_create = bool(op_tuple) and all(isinstance(op, UpsertServer) for op in op_tuple)

    if cfg.exists:
        if cfg.parse_error or not cfg.revision:
            raise ValueError("Select a readable configuration.")
    elif not allow_create:
        raise ValueError("Select a readable configuration.")

    previous = cfg.path.read_bytes() if cfg.path.is_file() else None
    expect_missing = not cfg.exists
    if (expect_missing and previous is not None) or (
        cfg.revision is not None and (previous is None or fingerprint(previous) != cfg.revision)
    ):
        raise ConfigError(f"Config changed after it was read. Review it and retry: {cfg.path}")

    encoding = "utf-8-sig" if (previous or b"").startswith(b"\xef\xbb\xbf") else "utf-8"
    text = (previous or b"").decode("utf-8-sig")
    before_doc = _parse_document(text, fmt)
    current_doc = deepcopy(before_doc)
    servers = deepcopy(cfg.servers)
    changes: list[ServerChange] = []
    extra_secrets: list[str] = []

    for op in op_tuple:
        if isinstance(op, UpsertServer):
            if not valid_server_name(op.name):
                raise ValueError(
                    "Use a printable server name without leading or trailing whitespace."
                )
            existing_map, meta = document_entries(current_doc, fmt)
            existed = op.name in servers
            if existed and not op.overwrite:
                raise FileExistsError(f"Server already exists: {op.name}")
            before_spec = servers.get(op.name)
            existing_map[op.name] = build_native_entry(op.spec, fmt, existing_map, meta)
            current_doc = commit_entries(existing_map, meta)
            servers[op.name] = deepcopy(op.spec)
            changes.append(
                ServerChange(
                    action="update" if existed else "add",
                    server=op.name,
                    changed=True,
                    before=before_spec.to_dict() if before_spec else None,
                    after=op.spec.to_dict(),
                    field_changes=summarize_field_diffs(before_spec, op.spec),
                )
            )
        elif isinstance(op, PatchServer):
            op.patch.validate()
            extra_secrets.extend(op.patch.secret_values())
            if op.name not in servers:
                raise ValueError(f"Unknown server: {op.name}")
            before_spec = servers[op.name]
            existing_map, meta = document_entries(current_doc, fmt)
            new_args, new_env, new_headers = _compute_patched_collections(before_spec, op.patch)
            patched_entry, after_spec = patch_native_entry(
                existing_map[op.name],
                op.name,
                fmt,
                command=op.patch.command,
                clear_command=op.patch.clear_command,
                new_args=new_args,
                new_env=new_env,
                unset_env_keys=op.patch.unset_env,
                url=op.patch.url,
                clear_url=op.patch.clear_url,
                new_headers=new_headers,
                cwd=op.patch.cwd,
                clear_cwd=op.patch.clear_cwd,
                transport=op.patch.transport,
            )
            if after_spec.invalid_fields():
                raise ValueError(
                    "Edited server has invalid fields: " + ", ".join(after_spec.invalid_fields())
                )
            if after_spec.transport == "unknown":
                raise ValueError("Server must define either a command or a URL.")
            changed_entry = patched_entry != existing_map[op.name]
            existing_map[op.name] = patched_entry
            current_doc = commit_entries(existing_map, meta)
            # Preserve document-level disabled status (e.g. Gemini CLI mcp.excluded)
            if profile.toggle.mode == "exclude_list":
                after_spec = replace(after_spec, disabled=before_spec.disabled)
            servers[op.name] = after_spec
            changes.append(
                ServerChange(
                    action="edit",
                    server=op.name,
                    changed=changed_entry,
                    before=before_spec.to_dict(),
                    after=after_spec.to_dict(),
                    updated_fields=tuple(op.patch.updated_fields()),
                    field_changes=summarize_field_diffs(before_spec, after_spec, op.patch),
                )
            )
        elif isinstance(op, FixServer):
            if op.name not in servers:
                raise ValueError(f"Unknown server: {op.name}")
            before_spec = servers[op.name]
            existing_map, meta = document_entries(current_doc, fmt)
            if meta["kind"] == "opencode":
                entry = deepcopy(existing_map[op.name])
                _apply_fields(entry, entry, op.spec, opencode=True)
                if "environment" in entry and op.spec.env != entry["environment"]:
                    entry["environment"] = dict(op.spec.env)
                if op.spec.command:
                    entry["command"] = [op.spec.command, *op.spec.args]
                elif op.spec.url:
                    entry["url"] = op.spec.url
                fixed = entry
            else:
                fixed = _fixed_entry(existing_map[op.name], op.spec)
            changed_entry = fixed != existing_map[op.name]
            existing_map[op.name] = fixed
            current_doc = commit_entries(existing_map, meta)
            servers[op.name] = deepcopy(op.spec)
            changes.append(
                ServerChange(
                    action="fix",
                    server=op.name,
                    changed=changed_entry,
                    before=before_spec.to_dict(),
                    after=op.spec.to_dict(),
                    details=tuple(a.to_dict() for a in op.actions),
                )
            )
        elif isinstance(op, ToggleServer):
            if op.name not in servers:
                raise ValueError(f"Unknown server: {op.name}")
            toggle_spec = profile.require_toggle()
            before_spec = servers[op.name]
            action: Literal["enable", "disable"] = "disable" if op.disabled else "enable"
            if before_spec.disabled == op.disabled:
                changes.append(
                    ServerChange(
                        action=action,
                        server=op.name,
                        changed=False,
                        before=before_spec.to_dict(),
                        after=before_spec.to_dict(),
                    )
                )
                continue
            if toggle_spec.mode == "exclude_list":
                current_doc = apply_exclude_list_toggle(
                    current_doc, toggle_spec, op.name, disabled=op.disabled
                )
                if not op.disabled:
                    existing_map, meta = document_entries(current_doc, fmt)
                    existing_map[op.name] = _clear_entry_disabled_flags(existing_map[op.name])
                    current_doc = commit_entries(existing_map, meta)
            else:
                existing_map, meta = document_entries(current_doc, fmt)
                if toggle_spec.flag is not None:
                    positive = toggle_spec.flag == "enabled"
                else:
                    positive = (
                        meta["legacy"]
                        if meta["kind"] == "opencode"
                        else fmt in ("toml_codex", "json_zed_context_servers")
                    )
                existing_map[op.name] = _toggle(
                    existing_map[op.name], op.disabled, positive=positive
                )
                current_doc = commit_entries(existing_map, meta)
            after_spec = replace(before_spec, disabled=op.disabled)
            servers[op.name] = after_spec
            changes.append(
                ServerChange(
                    action=action,
                    server=op.name,
                    changed=True,
                    before=before_spec.to_dict(),
                    after=after_spec.to_dict(),
                )
            )
        elif isinstance(op, RemoveServer):
            if op.name not in servers:
                raise ValueError(f"Unknown server: {op.name}")
            before_spec = servers.pop(op.name)
            existing_map, meta = document_entries(current_doc, fmt)
            existing_map.pop(op.name, None)
            current_doc = commit_entries(existing_map, meta)
            if profile.toggle.mode == "exclude_list":
                current_doc = cleanup_exclude_lists(current_doc, profile.toggle, op.name)
            changes.append(
                ServerChange(
                    action="remove",
                    server=op.name,
                    changed=True,
                    before=before_spec.to_dict(),
                    after=None,
                )
            )
        else:
            raise TypeError(f"Unknown mutation operation: {op!r}")

    changed = previous is None or before_doc != current_doc
    if not changed:
        return MutationPlan(
            cfg=cfg,
            ops=op_tuple,
            changes=tuple(changes),
            changed=False,
            rendered=text,
            previous_bytes=previous,
            revision=cfg.revision,
            expect_missing=expect_missing,
            encoding=encoding,
            extra_secrets=tuple(extra_secrets),
            updated_servers=servers,
        )

    if fmt == "toml_codex":
        rendered = _render_toml(
            text, before_doc.get("mcp_servers", {}), current_doc["mcp_servers"]
        )
    else:
        rendered = jsonc.patch(text, before_doc, current_doc)
    checked = _parse_document(rendered, fmt)
    if fmt == "toml_codex" and not current_doc["mcp_servers"]:
        checked.setdefault("mcp_servers", {})
    if checked != current_doc:
        raise ConfigError(f"Cannot safely preserve this document layout: {cfg.path}")

    return MutationPlan(
        cfg=cfg,
        ops=op_tuple,
        changes=tuple(changes),
        changed=True,
        rendered=rendered,
        previous_bytes=previous,
        revision=cfg.revision,
        expect_missing=expect_missing,
        encoding=encoding,
        extra_secrets=tuple(extra_secrets),
        updated_servers=servers,
    )


def apply_plan(
    plan: MutationPlan, *, dry_run: bool = False, backup: bool = True
) -> MutationResult:
    """Persist a verified MutationPlan atomically, creating a backup unless disabled."""
    if dry_run or not plan.changed:
        return MutationResult(
            target=plan.cfg.path,
            changed=plan.changed,
            dry_run=dry_run,
            backup=None,
            changes=plan.changes,
        )
    backup_path = replace_file(
        plan.cfg.path,
        plan.rendered.encode(plan.encoding),
        previous=plan.previous_bytes,
        backup=backup,
    )
    plan.cfg.exists = True
    load_client_config(plan.cfg)
    return MutationResult(
        target=plan.cfg.path,
        changed=True,
        dry_run=False,
        backup=backup_path,
        changes=plan.changes,
    )


def mutate_config(
    cfg: ClientConfig,
    ops: Sequence[MutationOp],
    *,
    dry_run: bool = False,
    backup: bool = True,
) -> MutationResult:
    """Plan and optionally apply mutations in one call."""
    return apply_plan(plan_mutations(cfg, ops), dry_run=dry_run, backup=backup)
