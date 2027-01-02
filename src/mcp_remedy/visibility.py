"""Pure-function tool visibility & client filter analysis.

Strictly separates three independent conclusions for every target:
1. Server observation (inventory_state, raw_tool_count, whether a tool appeared in THIS probe)
2. Current config filter estimate (client allow/deny rules, matched field, estimated kept count)
3. Host session visibility (ALWAYS "unknown" — Remedy cannot observe host IDE caches,
   auth-scoped server variation, uninspected config overlays, or LLM tool selection).

Never launches processes, never contacts networks, never mutates raw server inventory,
and never writes filtered counts back into Token audit results.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .clients import ClientProfile, profile_for
from .models import ClientConfig, HandshakeResult, ServerSpec
from .resolver import ResolvedLaunch

HOST_VISIBILITY_NOTE = (
    "Host IDE/CLI session cache, auth-scoped server responses, uninspected config overlays, "
    "and LLM tool-schema acceptance are outside Remedy's direct observation."
)


@dataclass(frozen=True)
class _ParsedFilterField:
    present: bool
    valid: bool
    items: tuple[str, ...]
    duplicates: tuple[str, ...]
    error: str | None = None


def _parse_filter_list(
    raw: Mapping[str, Any], field_name: str | None
) -> _ParsedFilterField:
    if not field_name or field_name not in raw:
        return _ParsedFilterField(False, True, (), ())
    val = raw[field_name]
    if not isinstance(val, list):
        return _ParsedFilterField(
            True, False, (), (), f"'{field_name}' must be an array of non-empty strings"
        )
    seen: set[str] = set()
    unique: list[str] = []
    dups: list[str] = []
    for elem in val:
        if not isinstance(elem, str) or not elem.strip() or "\x00" in elem:
            return _ParsedFilterField(
                True,
                False,
                (),
                (),
                f"'{field_name}' contains a non-string, empty, or invalid tool name",
            )
        if elem in seen:
            if elem not in dups:
                dups.append(elem)
        else:
            seen.add(elem)
            unique.append(elem)
    return _ParsedFilterField(True, True, tuple(unique), tuple(dups))


def extract_inventory_observation(
    probe: HandshakeResult | None,
    *,
    attempted: bool,
) -> dict[str, Any]:
    """Build strictly server-side inventory observation from a single probe (or static state)."""
    if probe is None or not attempted:
        return {
            "probed": False,
            "observed_at": None,
            "protocol_version": None,
            "tools_capability_declared": None,
            "tools_list_requested": False,
            "pages": 0,
            "inventory_complete": False,
            "inventory_state": "not_probed",
            "raw_tool_count": None,
            "raw_tool_names": [],
            "duplicate_tool_names": [],
        }

    # Explicit telemetry populated by protocol.handshake()
    if probe.inventory_state is not None:
        complete = bool(probe.inventory_complete)
        raw_names = list(probe.tool_names) if complete else []
        if not raw_names and complete and probe.tools:
            raw_names = [t.name for t in probe.tools]
        dups = list(probe.duplicate_tool_names)
        if complete and not dups and raw_names:
            counts = Counter(raw_names)
            dups = sorted(n for n, c in counts.items() if c > 1)
        raw_count: int | None
        if probe.inventory_state == "not_applicable":
            raw_count = 0
        elif complete:
            raw_count = probe.tool_count if probe.tool_count is not None else len(raw_names)
        else:
            raw_count = None
        return {
            "probed": True,
            "observed_at": probe.observed_at,
            "protocol_version": probe.protocol_version,
            "tools_capability_declared": probe.tools_capability_declared,
            "tools_list_requested": bool(probe.tools_list_requested),
            "pages": int(probe.pages or 0),
            "inventory_complete": complete,
            "inventory_state": probe.inventory_state,
            "raw_tool_count": raw_count,
            "raw_tool_names": raw_names,
            "duplicate_tool_names": dups,
        }

    # Backward-compatible inference for synthetic HandshakeResults built directly in tests/demo
    if probe.ok:
        raw_names = list(probe.tool_names) if probe.tool_names else [t.name for t in probe.tools]
        counts = Counter(raw_names)
        dups = sorted(n for n, c in counts.items() if c > 1)
        raw_count = probe.tool_count if probe.tool_count is not None else len(raw_names)
        if raw_count == 0:
            state = "complete_empty"
        elif dups:
            state = "complete_with_duplicates"
        else:
            state = "complete"
        return {
            "probed": True,
            "observed_at": probe.observed_at,
            "protocol_version": probe.protocol_version,
            "tools_capability_declared": True,
            "tools_list_requested": True,
            "pages": int(probe.pages or 0),
            "inventory_complete": True,
            "inventory_state": state,
            "raw_tool_count": raw_count,
            "raw_tool_names": raw_names,
            "duplicate_tool_names": dups,
        }

    if probe.failure_kind == "auth":
        fail_state = "auth_denied"
    elif probe.error and "timed out" in probe.error.lower():
        fail_state = "timeout"
    else:
        fail_state = "failed"
    return {
        "probed": True,
        "observed_at": probe.observed_at,
        "protocol_version": probe.protocol_version,
        "tools_capability_declared": probe.tools_capability_declared,
        "tools_list_requested": bool(probe.tools_list_requested),
        "pages": int(probe.pages or 0),
        "inventory_complete": False,
        "inventory_state": fail_state,
        "raw_tool_count": None,
        "raw_tool_names": [],
        "duplicate_tool_names": [],
    }


def _allow_entry_matches(
    entry: str, tool_name: str, *, allow_param_prefix: bool
) -> bool:
    """Match an allowlist entry against an exact raw tool name.

    Gemini CLI's includeTools discovery rule accepts either an exact tool name or an entry
    starting with ``f"{tool_name}("`` (parameter-scoped allowlist form). All other clients
    (including Codex CLI) use exact case-sensitive string equality only.
    """
    if entry == tool_name:
        return True
    return bool(allow_param_prefix and entry.startswith(tool_name + "("))


def _evaluate_filter_config(
    cfg: ClientConfig,
    spec: ServerSpec,
    profile: ClientProfile,
    resolved: ResolvedLaunch | None,
    *,
    overlay_detected: bool = False,
) -> dict[str, Any]:
    tf = profile.tool_filters
    if cfg.parse_error or spec.invalid_fields():
        return {
            "support": "invalid_filter",
            "state": "invalid_filter",
            "reason_code": "invalid_server_definition",
            "allow_field": None,
            "deny_field": None,
            "allow_present": False,
            "deny_present": False,
            "allow_items": (),
            "deny_items": (),
            "allow_param_prefix": False,
            "duplicate_filter_entries": {},
            "invalid_fields": list(spec.invalid_fields()),
            "rationale": "Server definition has structural or field-type errors.",
        }

    if not profile.identified or not tf.supported:
        reason = (
            "Standalone custom config file is not bound to a verified client profile."
            if not profile.identified
            else f"{profile.client_name} per-server tool filter rules are not verified by Remedy."
        )
        return {
            "support": "unsupported_client",
            "state": "unsupported_client",
            "reason_code": (
                "standalone_custom_file" if not profile.identified else "client_filter_unverified"
            ),
            "allow_field": None,
            "deny_field": None,
            "allow_present": False,
            "deny_present": False,
            "allow_items": (),
            "deny_items": (),
            "allow_param_prefix": False,
            "duplicate_filter_entries": {},
            "invalid_fields": [],
            "rationale": reason,
        }

    if len(cfg.candidate_clients) > 1 or (resolved and resolved.diverging_candidates):
        cands = ", ".join(cfg.candidate_clients)
        return {
            "support": "unknown",
            "state": "unknown",
            "reason_code": "shared_candidates_ambiguous",
            "allow_field": None,
            "deny_field": None,
            "allow_present": False,
            "deny_present": False,
            "allow_items": (),
            "deny_items": (),
            "allow_param_prefix": False,
            "duplicate_filter_entries": {},
            "invalid_fields": [],
            "rationale": (
                f"Shared config has multiple candidate clients ({cands}); "
                "select one client explicitly with --client."
            ),
        }

    raw = spec.raw if isinstance(spec.raw, Mapping) else {}
    allow = _parse_filter_list(raw, tf.allow_field)
    deny = _parse_filter_list(raw, tf.deny_field)

    invalid_fields: list[str] = []
    invalid_msgs: list[str] = []
    if allow.present and not allow.valid and tf.allow_field:
        invalid_fields.append(tf.field_path(spec.name, tf.allow_field))
        if allow.error:
            invalid_msgs.append(allow.error)
    if deny.present and not deny.valid and tf.deny_field:
        invalid_fields.append(tf.field_path(spec.name, tf.deny_field))
        if deny.error:
            invalid_msgs.append(deny.error)

    if invalid_fields:
        return {
            "support": "invalid_filter",
            "state": "invalid_filter",
            "reason_code": "invalid_filter_type",
            "allow_field": tf.field_path(spec.name, tf.allow_field) if tf.allow_field else None,
            "deny_field": tf.field_path(spec.name, tf.deny_field) if tf.deny_field else None,
            "allow_present": allow.present,
            "deny_present": deny.present,
            "allow_items": (),
            "deny_items": (),
            "allow_param_prefix": tf.allow_param_prefix,
            "duplicate_filter_entries": {},
            "invalid_fields": invalid_fields,
            "rationale": "; ".join(invalid_msgs) or "Invalid tool filter field type.",
        }

    if overlay_detected:
        return {
            "support": "unknown",
            "state": "unknown",
            "reason_code": "overlay_scopes_unverified",
            "allow_field": tf.field_path(spec.name, tf.allow_field) if tf.allow_field else None,
            "deny_field": tf.field_path(spec.name, tf.deny_field) if tf.deny_field else None,
            "allow_present": allow.present,
            "deny_present": deny.present,
            "allow_items": allow.items,
            "deny_items": deny.items,
            "allow_param_prefix": tf.allow_param_prefix,
            "duplicate_filter_entries": {},
            "invalid_fields": [],
            "rationale": (
                f"Multiple {profile.client_name} config scopes define '{spec.name}'; "
                "effective merged filter precedence is unverified."
            ),
        }

    dup_map: dict[str, list[str]] = {}
    if allow.duplicates and tf.allow_field:
        dup_map[tf.field_path(spec.name, tf.allow_field)] = list(allow.duplicates)
    if deny.duplicates and tf.deny_field:
        dup_map[tf.field_path(spec.name, tf.deny_field)] = list(deny.duplicates)

    allow_path = tf.field_path(spec.name, tf.allow_field) if tf.allow_field else None
    deny_path = tf.field_path(spec.name, tf.deny_field) if tf.deny_field else None

    if not allow.present and not deny.present:
        return {
            "support": "supported",
            "state": "no_filter",
            "reason_code": "no_filter_configured",
            "allow_field": allow_path,
            "deny_field": deny_path,
            "allow_present": False,
            "deny_present": False,
            "allow_items": (),
            "deny_items": (),
            "allow_param_prefix": tf.allow_param_prefix,
            "duplicate_filter_entries": dup_map,
            "invalid_fields": [],
            "rationale": (
                f"No per-server tool filter fields are configured in this {profile.client_name} file."
            ),
        }

    return {
        "support": "supported",
        "state": "configured",
        "reason_code": "configured_filters",
        "allow_field": allow_path,
        "deny_field": deny_path,
        "allow_present": allow.present,
        "deny_present": deny.present,
        "allow_items": allow.items,
        "deny_items": deny.items,
        "allow_param_prefix": tf.allow_param_prefix,
        "empty_allow_blocks_all": tf.empty_allow_blocks_all,
        "deny_precedence": tf.deny_precedence,
        "duplicate_filter_entries": dup_map,
        "invalid_fields": [],
        "rationale": tf.notes,
    }


def evaluate_tool_against_filter(
    tool_name: str,
    filter_cfg: Mapping[str, Any],
    client_name: str,
) -> dict[str, Any]:
    """Evaluate exact case-sensitive raw tool_name against parsed config filter rules."""
    state = filter_cfg["state"]
    if state in ("unsupported_client", "invalid_filter", "unknown"):
        invalid_fields = filter_cfg.get("invalid_fields") or []
        return {
            "decision": state,
            "matched_field": invalid_fields[0] if invalid_fields else None,
            "matched_entry": None,
            "case_hint": None,
            "reason": filter_cfg.get("reason_code") or state,
            "detail": filter_cfg["rationale"],
        }

    if state == "no_filter":
        return {
            "decision": "no_filter",
            "matched_field": None,
            "matched_entry": None,
            "case_hint": None,
            "reason": "no_filter_configured",
            "detail": filter_cfg["rationale"],
        }

    allow_present = bool(filter_cfg["allow_present"])
    deny_present = bool(filter_cfg["deny_present"])
    allow_items: tuple[str, ...] = tuple(filter_cfg["allow_items"])
    deny_items: tuple[str, ...] = tuple(filter_cfg["deny_items"])
    allow_field: str | None = filter_cfg.get("allow_field")
    deny_field: str | None = filter_cfg.get("deny_field")
    allow_param_prefix = bool(filter_cfg.get("allow_param_prefix", False))
    empty_allow_blocks = bool(filter_cfg.get("empty_allow_blocks_all", True))

    matched_allow = [
        entry
        for entry in allow_items
        if _allow_entry_matches(entry, tool_name, allow_param_prefix=allow_param_prefix)
    ]

    # Explicit exclude ALWAYS takes precedence over allowlist
    if deny_present and tool_name in deny_items:
        if allow_present and matched_allow:
            detail = (
                f"{client_name} config lists '{tool_name}' in both {allow_field} and "
                f"{deny_field}; explicit exclusion in {deny_field} takes precedence."
            )
            reason = "excluded_overrides_allowlist"
        else:
            detail = f"{client_name} config excludes '{tool_name}' via {deny_field}."
            reason = "explicitly_excluded"
        return {
            "decision": "excluded",
            "matched_field": deny_field,
            "matched_entry": tool_name,
            "case_hint": None,
            "reason": reason,
            "detail": detail,
        }

    if allow_present:
        if not allow_items and empty_allow_blocks:
            return {
                "decision": "excluded",
                "matched_field": allow_field,
                "matched_entry": None,
                "case_hint": None,
                "reason": "empty_allowlist",
                "detail": (
                    f"{client_name} config sets {allow_field} to an empty array, "
                    "which excludes all tools from this server."
                ),
            }
        if matched_allow:
            if tool_name in matched_allow:
                return {
                    "decision": "allowed",
                    "matched_field": allow_field,
                    "matched_entry": tool_name,
                    "case_hint": None,
                    "reason": "in_allowlist",
                    "detail": f"{client_name} config includes '{tool_name}' in {allow_field}.",
                }
            entry = matched_allow[0]
            return {
                "decision": "allowed",
                "matched_field": allow_field,
                "matched_entry": entry,
                "case_hint": None,
                "reason": "in_allowlist_param_pattern",
                "detail": (
                    f"{client_name} config {allow_field} entry '{entry}' matches '{tool_name}' "
                    "during tool discovery (argument-level call authorization is not guaranteed)."
                ),
            }
        case_hint = next(
            (
                x
                for x in allow_items
                if (
                    x.lower() == tool_name.lower()
                    or (allow_param_prefix and x.lower().startswith(tool_name.lower() + "("))
                )
                and not _allow_entry_matches(x, tool_name, allow_param_prefix=allow_param_prefix)
            ),
            None,
        )
        extra = (
            f" Note: {allow_field} contains '{case_hint}' with different letter casing "
            "(matching is exact and case-sensitive)."
            if case_hint
            else ""
        )
        return {
            "decision": "excluded",
            "matched_field": allow_field,
            "matched_entry": None,
            "case_hint": case_hint,
            "reason": "not_in_allowlist",
            "detail": (
                f"{client_name} config restricts tools with {allow_field}, "
                f"which does not include '{tool_name}'.{extra}"
            ),
        }

    # Only deny list present, and tool_name is not in it
    return {
        "decision": "allowed",
        "matched_field": deny_field,
        "matched_entry": None,
        "case_hint": None,
        "reason": "not_in_denylist",
        "detail": f"{client_name} config {deny_field} does not exclude '{tool_name}'.",
    }


def analyze_target_visibility(
    cfg: ClientConfig,
    spec: ServerSpec,
    probe: HandshakeResult | None,
    resolved: ResolvedLaunch | None,
    *,
    attempted: bool,
    overlay_detected: bool = False,
    why_tool: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Compute separated server observation, config filter estimate, and optional --why-tool query."""
    profile = profile_for(cfg)
    inv = extract_inventory_observation(probe, attempted=attempted)
    filter_cfg = _evaluate_filter_config(
        cfg, spec, profile, resolved, overlay_detected=overlay_detected
    )

    configured_filters: dict[str, Any] = {}
    if filter_cfg["allow_present"] and filter_cfg["allow_field"]:
        configured_filters[filter_cfg["allow_field"]] = list(filter_cfg["allow_items"])
    if filter_cfg["deny_present"] and filter_cfg["deny_field"]:
        configured_filters[filter_cfg["deny_field"]] = list(filter_cfg["deny_items"])

    estimated_kept_count: int | None = None
    estimated_excluded_count: int | None = None
    estimated_kept_tools: list[str] | None = None
    estimated_excluded_tools: list[str] | None = None
    configured_not_returned: list[str] = []

    raw_names: list[str] = inv["raw_tool_names"]
    filter_determinable = filter_cfg["state"] in ("no_filter", "configured")

    if inv["inventory_complete"] and filter_determinable:
        if inv["inventory_state"] == "not_applicable":
            estimated_kept_count = 0
            estimated_excluded_count = 0
            estimated_kept_tools = []
            estimated_excluded_tools = []
        else:
            kept: list[str] = []
            excluded: list[str] = []
            for raw_name in raw_names:
                dec = evaluate_tool_against_filter(raw_name, filter_cfg, cfg.client_name)
                if dec["decision"] in ("allowed", "no_filter"):
                    kept.append(raw_name)
                else:
                    excluded.append(raw_name)
            estimated_kept_tools = kept
            estimated_excluded_tools = excluded
            estimated_kept_count = len(kept)
            estimated_excluded_count = len(excluded)

        if filter_cfg["allow_present"]:
            returned_set = set(raw_names)
            allow_param_prefix = bool(filter_cfg.get("allow_param_prefix", False))
            configured_not_returned = [
                entry
                for entry in filter_cfg["allow_items"]
                if not any(
                    _allow_entry_matches(entry, rn, allow_param_prefix=allow_param_prefix)
                    for rn in returned_set
                )
            ]

    visibility: dict[str, Any] = {
        "inventory_state": inv["inventory_state"],
        "inventory_complete": inv["inventory_complete"],
        "tools_capability_declared": inv["tools_capability_declared"],
        "tools_list_requested": inv["tools_list_requested"],
        "observed_at": inv["observed_at"],
        "raw_tool_count": inv["raw_tool_count"],
        "duplicate_tool_names": list(inv["duplicate_tool_names"]),
        "filter_support": filter_cfg["support"],
        "filter_state": filter_cfg["state"],
        "filter_reason_code": filter_cfg["reason_code"],
        "filter_rationale": filter_cfg["rationale"],
        "configured_filters": configured_filters,
        "duplicate_filter_entries": dict(filter_cfg["duplicate_filter_entries"]),
        "invalid_filter_fields": list(filter_cfg["invalid_fields"]),
        "estimated_kept_count": estimated_kept_count,
        "estimated_excluded_count": estimated_excluded_count,
        "estimated_kept_tools": estimated_kept_tools,
        "estimated_excluded_tools": estimated_excluded_tools,
        "configured_not_returned": configured_not_returned,
        "host_visibility": "unknown",
        "host_visibility_note": HOST_VISIBILITY_NOTE,
    }

    tool_query: dict[str, Any] | None = None
    if why_tool is not None:
        tool_query = _build_tool_query(
            why_tool, cfg, spec, inv, filter_cfg, visibility, overlay_detected=overlay_detected
        )

    return visibility, tool_query


def _build_tool_query(
    tool_name: str,
    cfg: ClientConfig,
    spec: ServerSpec,
    inv: Mapping[str, Any],
    filter_cfg: Mapping[str, Any],
    visibility: Mapping[str, Any],
    *,
    overlay_detected: bool,
) -> dict[str, Any]:
    filter_dec = evaluate_tool_against_filter(tool_name, filter_cfg, cfg.client_name)
    inv_state: str = inv["inventory_state"]
    inv_complete: bool = bool(inv["inventory_complete"])
    raw_names: list[str] = list(inv["raw_tool_names"])

    if inv_complete:
        occ = raw_names.count(tool_name)
        server_returned: bool | None = occ > 0
        occurrence_count: int | None = occ
        dup_in_server = occ > 1
    else:
        server_returned = None
        occurrence_count = None
        dup_in_server = False

    unverified: list[str] = []
    if inv_state == "not_probed":
        unverified.append(
            "Service process was not started; whether the server currently returns this tool is unverified."
        )
    elif not inv_complete:
        unverified.append(
            f"Tool inventory is incomplete ({inv_state}); absence of '{tool_name}' cannot be inferred."
        )
    if filter_dec["decision"] in ("unsupported_client", "invalid_filter", "unknown"):
        unverified.append(filter_dec["detail"])
    if overlay_detected:
        unverified.append(
            f"Multiple {cfg.client_name} config scopes define '{spec.name}'; merged host precedence is unverified."
        )
    if cfg.host_trust_required:
        unverified.append(f"{cfg.client_name} host project trust state is unverified.")
    cfg_profile = profile_for(cfg)
    if (
        cfg.scope == "workspace"
        and cfg.project_key is None
        and cfg_profile.workspace_approval_hint
    ):
        unverified.append(cfg_profile.workspace_approval_hint)
    if filter_dec["reason"] == "in_allowlist_param_pattern":
        unverified.append(
            "Parameter-scoped includeTools matching applies to tool discovery only; "
            "runtime argument-level authorization is not verified by Remedy."
        )
    unverified.append(HOST_VISIBILITY_NOTE)

    matched = filter_dec["matched_field"]
    decision = filter_dec["decision"]

    if spec.disabled:
        verdict = "server_disabled"
        summary = f"Server '{spec.name}' is disabled in {cfg.client_name}; '{tool_name}' will not be loaded."
        next_step = f"Verify whether '{spec.name}' is intentionally disabled before enabling it."
    elif inv_state == "not_probed":
        if decision == "excluded":
            verdict = "not_probed_excluded_by_config"
            summary = (
                f"Static config analysis: {cfg.client_name} ({matched}) excludes '{tool_name}'. "
                "Live server inventory was not probed."
            )
            next_step = (
                f"Verify whether excluding '{tool_name}' via {matched} matches your intent; "
                "re-run with --probe on trusted configs to check whether the server exposes it."
            )
        elif decision in ("allowed", "no_filter"):
            verdict = "not_probed_allowed_by_config"
            summary = (
                f"Static config analysis: this {cfg.client_name} file does not exclude '{tool_name}', "
                "but the server was not probed."
            )
            next_step = "Re-run with --probe on trusted configs to verify whether the server returns this tool."
        else:
            verdict = "not_probed_filter_unknown"
            summary = (
                f"Static config analysis: cannot determine {cfg.client_name} filter status for "
                f"'{tool_name}' ({decision}), and the server was not probed."
            )
            next_step = (
                "Re-run with --probe on trusted configs (and --client for known filter semantics) "
                "to inspect live server tools."
            )
    elif not inv_complete:
        verdict = "inventory_incomplete"
        summary = (
            f"Tool inventory for '{spec.name}' is incomplete ({inv_state}); "
            f"cannot confirm whether the server provides '{tool_name}'."
        )
        if decision == "excluded":
            summary += f" Independently, current {cfg.client_name} config ({matched}) would exclude it."
        next_step = (
            "Resolve the probe failure (timeout, auth, or pagination error) first so complete tool inventory can be inspected."
        )
    elif inv_state == "not_applicable":
        verdict = "server_no_tools_capability"
        summary = (
            f"Server '{spec.name}' connected but did not advertise MCP tools capability; "
            f"tools/list was not sent, so '{tool_name}' is not available."
        )
        next_step = (
            "Verify whether this server provides tools (rather than only resources/prompts) or requires specific flags/auth."
        )
    elif inv_state == "complete_empty":
        verdict = "server_returned_empty"
        summary = (
            f"Server '{spec.name}' advertised tools capability but tools/list completed with 0 tools; "
            f"'{tool_name}' was not returned."
        )
        next_step = (
            "Check server runtime arguments, permissions, or account scope to see why it returned an empty tool list."
        )
    elif not server_returned:
        verdict = "not_returned_by_server"
        case_srv = next(
            (n for n in raw_names if n.lower() == tool_name.lower() and n != tool_name),
            None,
        )
        case_note = (
            f" (Server returned '{case_srv}' with different letter casing.)" if case_srv else ""
        )
        if decision == "excluded":
            summary = (
                f"Server '{spec.name}' completed tools/list ({len(raw_names)} tool(s)) without returning "
                f"'{tool_name}'{case_note}, and current {cfg.client_name} config ({matched}) also excludes it."
            )
        elif decision == "allowed":
            summary = (
                f"Server '{spec.name}' completed tools/list ({len(raw_names)} tool(s)) without returning "
                f"'{tool_name}'{case_note}, even though {cfg.client_name} config ({matched}) allows it."
            )
        else:
            summary = (
                f"Server '{spec.name}' completed tools/list ({len(raw_names)} tool(s)) without returning "
                f"'{tool_name}'{case_note}."
            )
        next_step = (
            "Verify the exact tool name (case-sensitive), server version, launch arguments, and auth scope."
        )
    else:
        # Server DID return tool_name in this probe!
        if decision == "excluded":
            verdict = "returned_and_excluded_by_config"
            dup_note = (
                f" (Also duplicated {occurrence_count} times in server tools/list.)"
                if dup_in_server
                else ""
            )
            summary = (
                f"Server returned '{tool_name}', but current {cfg.client_name} config ({matched}) "
                f"excludes it ({filter_dec['reason']}).{dup_note}"
            )
            next_step = (
                f"Confirm whether excluding '{tool_name}' in {matched} matches your intended policy "
                "before modifying the filter."
            )
        elif dup_in_server:
            verdict = "returned_with_duplicate_name"
            summary = (
                f"Server returned '{tool_name}' {occurrence_count} times in tools/list; "
                "duplicate tool names within one server cause ambiguous tool dispatch."
            )
            next_step = (
                "Fix the MCP server so each exported tool has a unique name."
            )
        elif decision in ("unsupported_client", "invalid_filter", "unknown"):
            verdict = "returned_and_filter_unknown"
            summary = (
                f"Server returned '{tool_name}', but {cfg.client_name} config filter status is "
                f"{decision}: {filter_dec['detail']}"
            )
            next_step = (
                f"Inspect {cfg.client_name} client settings or fix invalid filter fields directly, "
                "since Remedy cannot verify this client's tool filter rules."
            )
        else:
            verdict = "returned_and_allowed_by_config"
            summary = (
                f"Server returned '{tool_name}' uniquely and this {cfg.client_name} config does not "
                "exclude it (host session visibility remains unverified)."
            )
            next_step = (
                f"If AI still cannot see '{tool_name}', refresh or restart the {cfg.client_name} session, "
                "check client UI/project overlays, or inspect host logs for tool-schema rejection."
            )

    return {
        "tool_name": tool_name,
        "server_observation": {
            "inventory_state": inv_state,
            "inventory_complete": inv_complete,
            "observed_at": inv["observed_at"],
            "server_returned": server_returned,
            "occurrence_count": occurrence_count,
            "duplicate_in_server": dup_in_server,
            "raw_tool_count": inv["raw_tool_count"],
        },
        "config_filter": {
            "decision": decision,
            "matched_field": matched,
            "matched_entry": filter_dec.get("matched_entry"),
            "case_hint": filter_dec.get("case_hint"),
            "reason": filter_dec["reason"],
            "detail": filter_dec["detail"],
            "estimated_kept_count": visibility["estimated_kept_count"],
        },
        "host_visibility": "unknown",
        "verdict": verdict,
        "summary": summary,
        "next_step": next_step,
        "unverified": unverified,
    }
