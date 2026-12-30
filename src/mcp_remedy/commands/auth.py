"""CLI handlers for OAuth 2.1 metadata discovery and interactive loopback login."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..models import ClientConfig, ServerSpec
from ..policy import DEFAULT
from ..redaction import scrub
from ..resolver import resolve_remote_oauth_url
from ..service import RemedyService
from ..sessions import OAuthFlowError, OAuthTokenStore, authorize_oauth, discover_oauth_metadata
from .common import _error, _safe_print


def _resolve_oauth_target(
    args: argparse.Namespace, resolve_endpoint
) -> tuple[str, ClientConfig | None, str | None]:
    policy = getattr(args, "policy", DEFAULT)
    if args.url:
        url = resolve_remote_oauth_url(None, None, literal_url=args.url)
        return url, None, None
    cfg = resolve_endpoint(args.client)
    if cfg.parse_error or not cfg.exists:
        raise ValueError("Select a readable configuration.")
    spec = cfg.servers.get(args.server)
    if spec is None:
        raise ValueError(f"Unknown server: {args.server}")
    url = resolve_remote_oauth_url(
        cfg,
        spec,
        ignored_env=policy.ignored_env,
        overrides=policy.profile_overrides,
    )
    return url, cfg, args.server


def _cmd_auth(args: argparse.Namespace, resolve_endpoint) -> int:
    try:
        url, cfg, server_name = _resolve_oauth_target(args, resolve_endpoint)
        if args.auth_action == "discover":
            meta = discover_oauth_metadata(url, timeout=args.timeout)
            data = {
                "action": "discover",
                "resource": meta.resource,
                "issuer": meta.issuer,
                "authorization_endpoint": meta.authorization_endpoint,
                "token_endpoint": meta.token_endpoint,
                "registration_endpoint": meta.registration_endpoint,
                "scopes_supported": list(meta.scopes_supported),
            }
            if args.json:
                _safe_print(json.dumps(scrub(data), indent=2))
            else:
                _safe_print(f"Resource:   {meta.resource}")
                _safe_print(f"Issuer:     {meta.issuer}")
                _safe_print(f"Authorize:  {meta.authorization_endpoint}")
                _safe_print(f"Token:      {meta.token_endpoint}")
                _safe_print(f"Register:   {meta.registration_endpoint or '(manual client_id)'}")
                if meta.scopes_supported:
                    _safe_print(f"Scopes:     {', '.join(meta.scopes_supported)}")
            return 0

        if args.auth_action == "login":
            token = authorize_oauth(
                url,
                client_id=args.client_id,
                scopes=args.scope,
                timeout=args.timeout,
            )
            summary = token.public_summary()
            probe_data = None
            if args.probe:
                store = OAuthTokenStore()
                store.put(url, token)
                probe_cfg = cfg
                probe_name = server_name
                if probe_cfg is None or probe_name is None:
                    probe_name = "remote"
                    probe_cfg = ClientConfig(
                        "remote",
                        "Remote MCP",
                        Path("<oauth-probe>"),
                        "json_mcp_servers",
                        exists=True,
                        servers={probe_name: ServerSpec(probe_name, "http", url=url)},
                    )
                svc = RemedyService(args.policy, oauth=store)
                try:
                    sess = svc.pool.acquire(
                        probe_cfg, probe_name, timeout=min(args.timeout, 15.0)
                    )
                    probe_data = {
                        "ok": True,
                        "protocol_version": sess.protocol_version,
                        "stateless": sess.stateless,
                        "tool_count": len(sess.tools),
                        "resource_count": len(sess.resources),
                        "prompt_count": len(sess.prompts),
                    }
                finally:
                    svc.close()
            data = {
                "action": "login",
                "authenticated": True,
                "stored_in_memory_only": True,
                "token": summary,
                **({"probe": probe_data} if probe_data is not None else {}),
            }
            if args.json:
                _safe_print(json.dumps(scrub(data), indent=2))
            else:
                _safe_print(f"Authenticated with {summary['resource']} (in-memory only; never written to config).")
                if summary.get("scope"):
                    _safe_print(f"  scope: {summary['scope']}")
                if probe_data:
                    _safe_print(
                        f"  verified: {probe_data['protocol_version']} · {probe_data['tool_count']} tool(s)"
                    )
            return 0
        return _error(args, f"Unknown auth action: {args.auth_action}")
    except (OAuthFlowError, ValueError, OSError) as exc:
        return _error(args, str(exc))
