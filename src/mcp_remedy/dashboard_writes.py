"""One reviewed change at a time, restricted to the current scan."""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from dataclasses import replace
from functools import partial

from .backup import _sort_key, list_backups_for_config
from .clients import profile_for
from .endpoints import valid_http_url
from .fixer import plan_fixes
from .models import ServerSpec, valid_server_name
from .mutations import (
    FixServer,
    PatchServer,
    RemoveServer,
    ServerPatch,
    ToggleServer,
    UpsertServer,
    apply_plan,
    plan_mutations,
)
from .parsers import load_client_config
from .redaction import protected_values, scrub
from .storage import fingerprint, replace_file, validate_file_path
from .sync import plan_sync
from .templates import Template, build_server, list_templates

WRITE_PATHS = {
    "/api/" + op
    for op in ("toggle", "remove", "edit", "edit-spec", "create", "fix", "sync", "add", "restore")
}


class StaleScan(Exception):
    """The reviewed scan or backup is no longer current."""


def _index(items, index):
    if type(index) is not int or not 0 <= index < len(items):
        raise ValueError
    return items[index]


def _strings(items):
    if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
        raise ValueError
    return items


def check_current(cfg):
    validate_file_path(cfg.path)
    if not cfg.path.is_file() or fingerprint(cfg.path.read_bytes()) != cfg.revision:
        raise StaleScan


class WorkspaceEdits:
    def __init__(self, configs, *, templates: Mapping[str, Template] | None = None):
        self.configs = configs
        self.templates = templates
        self.names = sorted({name for cfg in configs for name in cfg.servers})
        self.pending = None
        self.backups = []
        self.targets = []
        for i, cfg in enumerate(configs):
            if not cfg.revision or cfg.parse_error or not cfg.write_allowed:
                continue
            try:
                entries = list_backups_for_config(cfg)
            except (ValueError, OSError):
                continue
            self.targets.append(i)
            self.backups.extend((i, entry) for entry in entries)

        self.backups.sort(key=lambda pair: _sort_key(pair[1]), reverse=True)

    def controls(self):
        return {
            "templates": list_templates(self.templates),
            "targets": self.targets,
            "toggleSupport": [profile_for(cfg).toggle.to_dict() for cfg in self.configs],
            "disabled": [
                [
                    j
                    for j, name in enumerate(self.names)
                    if name in cfg.servers and cfg.servers[name].disabled
                ]
                for cfg in self.configs
            ],
            "backups": [
                {
                    "target": i,
                    "date": entry.modified_at,
                    "size": entry.size_bytes,
                    "stamp": entry.backup_path.name.rsplit(".bak.", 1)[1],
                }
                for i, entry in self.backups
            ],
        }

    def _target(self, i):
        cfg = _index(self.configs, i)
        if i not in self.targets:
            raise ValueError
        check_current(cfg)
        return cfg

    def apply(self, path, ticket) -> list[str]:
        if not self.pending or (path, ticket) != self.pending[:2]:
            raise StaleScan
        _, _, configs, save = self.pending
        self.pending = None
        for cfg in configs:
            check_current(cfg)
        save()
        return [str(cfg.path) for cfg in configs]

    def _restore(self, target, params):
        owner, entry = _index(self.backups, params.get("backup"))
        if owner != params["target"]:
            raise ValueError
        backup = entry.backup_path
        validate_file_path(backup)
        content = backup.read_bytes()
        # A corrupt backup must not make the target unreadable and hide Undo.
        candidate = load_client_config(replace(target, path=backup))
        if candidate.parse_error or candidate.revision != fingerprint(content):
            raise ValueError("Unreadable backup.")
        previous = target.path.read_bytes()
        if fingerprint(previous) != target.revision:
            raise StaleScan

        def save():
            check_current(candidate)
            replace_file(target.path, content, previous=previous, backup=True)

        return save, [{"stamp": backup.name.rsplit(".bak.", 1)[1], "size": len(content)}]

    def _template(self, target, params):
        template = params.get("template")
        alias = params.get("name")
        if not isinstance(template, str) or (alias is not None and not isinstance(alias, str)):
            raise ValueError
        spec = build_server(
            template,
            name=alias,
            args=_strings(params.get("args", [])),
            env=_strings(params.get("env", [])),
            extra=self.templates,
        )
        if spec.name in target.servers:
            raise FileExistsError
        return replace(target, servers={spec.name: spec}), spec.name

    def server_spec(self, target_idx, row_idx):
        """Return redacted editable fields for one server without exposing secret values."""
        target = self._target(target_idx)
        name = _index(self.names, row_idx)
        spec = target.servers.get(name)
        if spec is None:
            raise ValueError
        protected = protected_values(self.configs)
        safe = scrub(spec.to_dict(), protected)
        return {
            "target": target_idx,
            "row": row_idx,
            "client_id": target.client_id,
            "client_name": target.client_name,
            "config_format": target.config_format,
            "spec": safe,
        }

    def _custom_server(self, target, params):
        name = params.get("name")
        if not isinstance(name, str) or not valid_server_name(name):
            raise ValueError("Use a printable server name without leading or trailing whitespace.")
        if name in target.servers:
            raise FileExistsError
        transport = params.get("transport", "stdio")
        if transport not in ("stdio", "http", "sse"):
            raise ValueError("Transport must be stdio, http, or sse.")
        cwd = params.get("cwd")
        if cwd is not None and (not isinstance(cwd, str) or "\x00" in cwd):
            raise ValueError("Invalid working directory.")
        cwd = cwd.strip() if isinstance(cwd, str) and cwd.strip() else None

        def _kv(raw):
            if raw is None:
                return {}
            if not isinstance(raw, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and "\x00" not in k and "\x00" not in v
                for k, v in raw.items()
            ):
                raise ValueError("Expected string key-value mapping.")
            return dict(raw)

        env = _kv(params.get("env"))
        headers = _kv(params.get("headers"))
        if transport == "stdio":
            command = params.get("command")
            if not isinstance(command, str) or not command.strip() or "\x00" in command:
                raise ValueError("Stdio server requires a non-empty command.")
            args = _strings(params.get("args", []))
            if any("\x00" in a for a in args):
                raise ValueError("Arguments cannot contain NUL.")
            spec = ServerSpec(name, "stdio", command.strip(), args, env, cwd=cwd)
        else:
            url = params.get("url")
            if not isinstance(url, str) or not valid_http_url(url.strip()):
                raise ValueError("Remote server requires a valid http:// or https:// URL.")
            spec = ServerSpec(name, transport, url=url.strip(), headers=headers, env=env, cwd=cwd)
        return replace(target, servers={name: spec}), name

    def preview(self, path, params):
        self.pending = None
        target = self._target(params.get("target"))
        checked = [target]
        protected = protected_values(self.configs)

        if path == "/api/restore":
            save, changes = self._restore(target, params)
        elif path in ("/api/toggle", "/api/remove"):
            name = _index(self.names, params.get("row"))
            if name not in target.servers:
                raise ValueError
            op = (
                RemoveServer(name)
                if path == "/api/remove"
                else ToggleServer(name, disabled=not target.servers[name].disabled)
            )
            plan = plan_mutations(target, [op])
            change = plan.changes[0]
            changes = [
                {
                    "action": change.action,
                    "server": change.server,
                    "changed": plan.changed,
                    "before": change.before,
                    "after": change.after,
                    "backup": None,
                }
            ]
            save = partial(apply_plan, plan, dry_run=False, backup=True)
        elif path == "/api/edit":
            name = _index(self.names, params.get("row"))
            if name not in target.servers:
                raise ValueError
            patch_data = params.get("patch")
            if not isinstance(patch_data, dict):
                raise ValueError("Expected a patch object.")
            patch = ServerPatch.from_mapping(patch_data)
            plan = plan_mutations(target, [PatchServer(name, patch)])
            protected = (*protected, *plan.extra_secrets)
            if plan.changed:
                change = plan.changes[0]
                changes = [change.to_dict()]
                save = partial(apply_plan, plan, dry_run=False, backup=True)
            else:
                changes = []
                save = None
        elif path == "/api/fix":
            merged, actions = plan_fixes(target)
            by_server: dict[str, list] = {}
            for action in actions:
                by_server.setdefault(action.server_name, []).append(action)
            ops = [
                FixServer(srv, merged[srv], tuple(srv_actions))
                for srv, srv_actions in by_server.items()
            ]
            if ops:
                plan = plan_mutations(target, ops)
                changes = [
                    {
                        "server": a.server_name,
                        "code": a.code,
                        "description": a.description,
                        "before": a.before,
                        "after": a.after,
                    }
                    for a in actions
                ]
                save = partial(apply_plan, plan, dry_run=False, backup=True)
            else:
                changes = []
                save = None
        else:
            if path == "/api/sync":
                source = self._target(params.get("source"))
                if source.path.samefile(target.path):
                    raise ValueError
                checked.append(source)
                name = _index(self.names, params.get("row"))
            elif path == "/api/add":
                source, name = self._template(target, params)
                protected = protected_values([*self.configs, source])
            elif path == "/api/create":
                source, name = self._custom_server(target, params)
                protected = protected_values([*self.configs, source])
            else:
                raise ValueError
            merged, actions = plan_sync(
                source, target, only={name}, include_disabled=True, overwrite=True
            )
            changes = []
            save = None
            if actions[0].action != "skip":
                plan = plan_mutations(
                    target, [UpsertServer(name, merged[name], overwrite=True)]
                )
                changes.append(plan.changes[0].to_dict())
                save = partial(apply_plan, plan, dry_run=False, backup=True)

        ticket = secrets.token_urlsafe(24) if changes and save else None
        if ticket:
            self.pending = path, ticket, checked, save
        return {"preview": scrub(changes, protected), "ticket": ticket}
