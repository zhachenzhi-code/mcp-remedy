"""MCP OAuth 2.1 Authorization Code + PKCE (S256) with loopback callback.

Tokens are kept strictly in process memory (OAuthTokenStore) and are never
written back into client MCP configuration files.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from ..endpoints import origin
from ..http_transport import _NoRedirect
from ..jsonc import strict_loads

_MAX_META_BYTES = 65_536


class OAuthFlowError(ValueError):
    """OAuth discovery, authorization, or token exchange failed."""


class OAuthContextChangedError(RuntimeError):
    """Raised when OAuth credentials changed or were cleared during an in-flight refresh."""


@dataclass(frozen=True)
class OAuthMetadata:
    resource: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None = None
    scopes_supported: tuple[str, ...] = ()


@dataclass(frozen=True)
class OAuthSessionToken:
    resource: str
    access_token: str
    token_type: str = "Bearer"
    refresh_token: str | None = None
    expires_at: float | None = None
    scope: str | None = None
    client_id: str | None = None
    token_endpoint: str | None = None

    def is_expired(self, *, leeway: float = 30.0) -> bool:
        return self.expires_at is not None and time.time() + leeway >= self.expires_at

    def authorization_header(self) -> str:
        return f"{self.token_type} {self.access_token}"

    def public_summary(self) -> dict[str, Any]:
        """Metadata without ever returning token strings."""
        return {
            "resource": self.resource,
            "token_type": self.token_type,
            "has_refresh_token": bool(self.refresh_token),
            "expires_at": self.expires_at,
            "expired": self.is_expired(),
            "scope": self.scope,
        }


class OAuthTokenStore:
    """Thread-safe, in-memory token store. Never persists secrets to disk."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, OAuthSessionToken] = {}
        self._generations: dict[str, int] = {}
        self._clear_all_gen = 0
        self._listeners: list[Callable[[str | None], None]] = []
        self._tls = threading.local()

    @staticmethod
    def _key(url: str) -> str:
        scheme, host, port = origin(url.strip())
        path = urllib.parse.urlsplit(url.strip()).path.rstrip("/")
        return f"{scheme}://{host}:{port}{path}"

    @classmethod
    def url_key(cls, url: str) -> str:
        """Canonical normalized authorization-context key for an OAuth resource URL."""
        return cls._key(url)

    def subscribe(self, listener: Callable[[str | None], None]) -> None:
        """Register a callback notified with normalized url_key (or None on clear-all)."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def _notify(self, key: str | None) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            listener(key)

    @staticmethod
    def _fingerprint_for(
        key: str, gen: int, clear_gen: int, token: OAuthSessionToken | None
    ) -> str:
        if token is None:
            state: tuple[str, ...] = ("none",)
        elif token.is_expired():
            state = ("expired", token.access_token)
        else:
            state = ("active", token.token_type, token.access_token, token.scope or "")
        raw = json.dumps(
            {"clear_gen": clear_gen, "gen": gen, "key": key, "state": state},
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:20]

    def auth_fingerprint(self, url: str) -> str:
        """Return a non-secret one-way digest capturing generation and live expiry state."""
        key = self._key(url)
        with self._lock:
            gen = self._generations.get(key, 0)
            clear_gen = self._clear_all_gen
            token = self._tokens.get(key)
            return self._fingerprint_for(key, gen, clear_gen, token)

    def verify_header_binding(
        self,
        url: str,
        headers: Mapping[str, str] | None,
        *,
        expected_fingerprint: str | None = None,
    ) -> tuple[bool, str]:
        """Atomically verify that headers match the live OAuth token and expected generation."""
        key = self._key(url)
        supplied_auth: str | None = None
        if headers:
            for hkey, hval in headers.items():
                if isinstance(hkey, str) and hkey.lower() == "authorization":
                    supplied_auth = hval
                    break
        with self._lock:
            gen = self._generations.get(key, 0)
            clear_gen = self._clear_all_gen
            token = self._tokens.get(key)
            fp = self._fingerprint_for(key, gen, clear_gen, token)
            if token is None or token.is_expired():
                header_ok = supplied_auth is None
            else:
                header_ok = supplied_auth == token.authorization_header()
            fp_ok = expected_fingerprint is None or fp == expected_fingerprint
            return (header_ok and fp_ok), fp

    def clear_last_header_fingerprint(self) -> None:
        """Clear any thread-local snapshot captured by an earlier header_for() call."""
        self._tls.last_header_snapshot = None

    def consume_last_header_fingerprint(self, url: str) -> str | None:
        """Return and clear the generation fingerprint captured by the last header_for() call."""
        snap = getattr(self._tls, "last_header_snapshot", None)
        self._tls.last_header_snapshot = None
        if snap is not None and snap[0] == self._key(url):
            return snap[1]
        return None

    def get(self, url: str) -> OAuthSessionToken | None:
        key = self._key(url)
        with self._lock:
            return self._tokens.get(key)

    def put(self, url: str, token: OAuthSessionToken) -> None:
        key = self._key(url)
        with self._lock:
            self._tokens[key] = token
            self._generations[key] = self._generations.get(key, 0) + 1
        self._notify(key)

    def clear(self, url: str | None = None) -> None:
        key = self._key(url) if url is not None else None
        with self._lock:
            if key is None:
                self._tokens.clear()
                self._clear_all_gen += 1
            else:
                self._tokens.pop(key, None)
                self._generations[key] = self._generations.get(key, 0) + 1
        self._notify(key)

    def summaries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [tok.public_summary() for tok in self._tokens.values()]

    def header_and_fingerprint(
        self, url: str, *, allow_loopback_http: bool = False, timeout: float = 10.0
    ) -> tuple[dict[str, str] | None, str]:
        """Atomically read or CAS-refresh OAuth headers together with their state fingerprint."""
        key = self._key(url)
        with self._lock:
            gen0 = self._generations.get(key, 0)
            clear_gen0 = self._clear_all_gen
            token = self._tokens.get(key)
            if token is None:
                return None, self._fingerprint_for(key, gen0, clear_gen0, None)
            if not token.is_expired():
                return (
                    {"Authorization": token.authorization_header()},
                    self._fingerprint_for(key, gen0, clear_gen0, token),
                )
            if not (token.refresh_token and token.token_endpoint and token.client_id):
                # Expired without a refresh token: keep observable summary instead of deleting.
                return None, self._fingerprint_for(key, gen0, clear_gen0, token)
            stale_token = token

        # Perform network token refresh outside self._lock to avoid blocking concurrent writers.
        try:
            refreshed = refresh_oauth_token(
                stale_token,
                timeout=timeout,
                allow_loopback_http=allow_loopback_http,
            )
        except OAuthFlowError as exc:
            # Do not silently delete credentials on refresh rejection; report clearly.
            raise OAuthFlowError(
                "OAuth token refresh failed. Run interactive login again; "
                "existing in-memory credentials were not deleted."
            ) from exc

        # Commit refreshed token ONLY if the authorization context generation is still unchanged.
        with self._lock:
            if (
                self._generations.get(key, 0) != gen0
                or self._clear_all_gen != clear_gen0
                or self._tokens.get(key) != stale_token
            ):
                raise OAuthContextChangedError(
                    "OAuth credentials changed or were cleared during token refresh; reconnect required."
                )
            self._tokens[key] = refreshed
            new_gen = gen0 + 1
            self._generations[key] = new_gen
            fp = self._fingerprint_for(key, new_gen, clear_gen0, refreshed)
        self._notify(key)
        return {"Authorization": refreshed.authorization_header()}, fp

    def header_for(
        self, url: str, *, allow_loopback_http: bool = False, timeout: float = 10.0
    ) -> dict[str, str] | None:
        headers, fp = self.header_and_fingerprint(
            url, allow_loopback_http=allow_loopback_http, timeout=timeout
        )
        self._tls.last_header_snapshot = (self._key(url), fp)
        return headers


def pkce_pair() -> tuple[str, str]:
    """Generate a high-entropy PKCE verifier and S256 challenge."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _check_endpoint_scheme(url: str, *, allow_loopback_http: bool) -> tuple[str, str, int]:
    scheme, host, port = origin(url)
    if scheme == "https":
        return scheme, host, port
    if allow_loopback_http and host in ("127.0.0.1", "localhost", "::1"):
        return scheme, host, port
    raise OAuthFlowError("OAuth endpoints must use https://.")


def _fetch_json(
    url: str,
    *,
    opener: urllib.request.OpenerDirector,
    timeout: float,
    allow_loopback_http: bool,
    method: str = "GET",
    body: bytes | None = None,
    content_type: str | None = None,
) -> dict[str, Any]:
    _check_endpoint_scheme(url, allow_loopback_http=allow_loopback_http)
    headers = {"Accept": "application/json"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_META_BYTES + 1)
            if len(raw) > _MAX_META_BYTES:
                raise OAuthFlowError("OAuth metadata response exceeded size limit.")
            data = strict_loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        exc.close()
        raise OAuthFlowError(f"OAuth HTTP {exc.code} from {urllib.parse.urlsplit(url).path}") from exc
    except (ValueError, OSError) as exc:
        raise OAuthFlowError(f"OAuth request failed: {exc}") from exc
    if not isinstance(data, dict):
        raise OAuthFlowError("Expected JSON object from OAuth endpoint.")
    return data


def discover_oauth_metadata(
    resource_url: str,
    *,
    timeout: float = 10.0,
    allow_loopback_http: bool = False,
) -> OAuthMetadata:
    """Discover RFC 9728 Protected Resource Metadata + RFC 8414 Authorization Server Metadata."""
    cleaned = resource_url.strip()
    _check_endpoint_scheme(cleaned, allow_loopback_http=allow_loopback_http)
    parsed = urllib.parse.urlsplit(cleaned)
    base = parsed._replace(path="", query="", fragment="").geturl()
    expected_resource = parsed._replace(query="", fragment="").geturl()
    opener = urllib.request.build_opener(_NoRedirect())

    prm: dict[str, Any] | None = None
    candidates = [
        base + "/.well-known/oauth-protected-resource" + parsed.path,
        base + "/.well-known/oauth-protected-resource",
    ]
    for link in dict.fromkeys(candidates):
        try:
            data = _fetch_json(
                link,
                opener=opener,
                timeout=timeout,
                allow_loopback_http=allow_loopback_http,
            )
        except OAuthFlowError:
            continue
        if data.get("resource") == expected_resource and isinstance(
            data.get("authorization_servers"), list
        ):
            prm = data
            break
    if prm is None:
        raise OAuthFlowError(
            "Could not verify RFC 9728 OAuth protected resource metadata for this endpoint."
        )

    issuers = [v for v in prm["authorization_servers"] if isinstance(v, str) and v.strip()]
    if not issuers:
        raise OAuthFlowError("OAuth protected resource metadata advertised no authorization server.")
    issuer = issuers[0].rstrip("/")
    _check_endpoint_scheme(issuer, allow_loopback_http=allow_loopback_http)

    iparsed = urllib.parse.urlsplit(issuer)
    ibase = iparsed._replace(path="", query="", fragment="").geturl()
    ipath = iparsed.path.rstrip("/")
    as_candidates = [
        f"{ibase}/.well-known/oauth-authorization-server{ipath}",
        f"{ibase}/.well-known/openid-configuration{ipath}",
        f"{issuer}/.well-known/openid-configuration",
    ]
    as_meta: dict[str, Any] | None = None
    for link in dict.fromkeys(as_candidates):
        try:
            data = _fetch_json(
                link,
                opener=opener,
                timeout=timeout,
                allow_loopback_http=allow_loopback_http,
            )
        except OAuthFlowError:
            continue
        if isinstance(data.get("authorization_endpoint"), str) and isinstance(
            data.get("token_endpoint"), str
        ):
            as_meta = data
            break
    if as_meta is None:
        raise OAuthFlowError("Could not discover OAuth authorization server metadata.")

    methods = as_meta.get("code_challenge_methods_supported")
    if isinstance(methods, list) and "S256" not in methods:
        raise OAuthFlowError("Authorization server does not advertise PKCE S256 support.")

    auth_ep = as_meta["authorization_endpoint"]
    token_ep = as_meta["token_endpoint"]
    reg_ep = as_meta.get("registration_endpoint")
    _check_endpoint_scheme(auth_ep, allow_loopback_http=allow_loopback_http)
    _check_endpoint_scheme(token_ep, allow_loopback_http=allow_loopback_http)
    if reg_ep is not None:
        if not isinstance(reg_ep, str):
            reg_ep = None
        else:
            _check_endpoint_scheme(reg_ep, allow_loopback_http=allow_loopback_http)

    scopes_raw = prm.get("scopes_supported") or as_meta.get("scopes_supported") or []
    scopes = tuple(s for s in scopes_raw if isinstance(s, str)) if isinstance(scopes_raw, list) else ()
    return OAuthMetadata(
        resource=expected_resource,
        issuer=issuer,
        authorization_endpoint=auth_ep,
        token_endpoint=token_ep,
        registration_endpoint=reg_ep,
        scopes_supported=scopes,
    )


def _register_client(
    registration_endpoint: str,
    redirect_uri: str,
    *,
    opener: urllib.request.OpenerDirector,
    timeout: float,
    allow_loopback_http: bool,
) -> str:
    payload = json.dumps(
        {
            "client_name": "mcp-remedy",
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
    ).encode("utf-8")
    data = _fetch_json(
        registration_endpoint,
        opener=opener,
        timeout=timeout,
        allow_loopback_http=allow_loopback_http,
        method="POST",
        body=payload,
        content_type="application/json",
    )
    client_id = data.get("client_id")
    if not isinstance(client_id, str) or not client_id.strip():
        raise OAuthFlowError("Dynamic client registration did not return a client_id.")
    return client_id


def _parse_token_response(
    data: dict[str, Any],
    *,
    resource: str,
    client_id: str,
    token_endpoint: str,
    fallback_refresh: str | None = None,
) -> OAuthSessionToken:
    access = data.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise OAuthFlowError("OAuth token response missing access_token.")
    token_type = data.get("token_type", "Bearer")
    if not isinstance(token_type, str) or token_type.lower() != "bearer":
        raise OAuthFlowError("Only Bearer OAuth tokens are supported.")
    expires_in = data.get("expires_in")
    expires_at = (
        time.time() + float(expires_in)
        if isinstance(expires_in, (int, float)) and expires_in > 0
        else None
    )
    refresh = data.get("refresh_token")
    if not isinstance(refresh, str) or not refresh.strip():
        refresh = fallback_refresh
    scope = data.get("scope") if isinstance(data.get("scope"), str) else None
    return OAuthSessionToken(
        resource=resource,
        access_token=access,
        token_type="Bearer",
        refresh_token=refresh,
        expires_at=expires_at,
        scope=scope,
        client_id=client_id,
        token_endpoint=token_endpoint,
    )


def refresh_oauth_token(
    token: OAuthSessionToken,
    *,
    timeout: float = 10.0,
    allow_loopback_http: bool = False,
) -> OAuthSessionToken:
    if not token.refresh_token or not token.token_endpoint or not token.client_id:
        raise OAuthFlowError("Token cannot be refreshed.")
    opener = urllib.request.build_opener(_NoRedirect())
    form = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": token.refresh_token,
            "client_id": token.client_id,
            "resource": token.resource,
        }
    ).encode("utf-8")
    data = _fetch_json(
        token.token_endpoint,
        opener=opener,
        timeout=timeout,
        allow_loopback_http=allow_loopback_http,
        method="POST",
        body=form,
        content_type="application/x-www-form-urlencoded",
    )
    return _parse_token_response(
        data,
        resource=token.resource,
        client_id=token.client_id,
        token_endpoint=token.token_endpoint,
        fallback_refresh=token.refresh_token,
    )


def authorize_oauth(
    resource_url: str,
    *,
    client_id: str | None = None,
    scopes: list[str] | None = None,
    timeout: float = 120.0,
    open_browser: Callable[[str], Any] | None = None,
    allow_loopback_http: bool = False,
) -> OAuthSessionToken:
    """Run an interactive OAuth 2.1 + PKCE S256 loopback login and return an in-memory token."""
    meta = discover_oauth_metadata(
        resource_url, timeout=min(timeout, 15.0), allow_loopback_http=allow_loopback_http
    )
    opener = urllib.request.build_opener(_NoRedirect())
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(32)
    received: dict[str, str] = {}
    done = threading.Event()

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            query = urllib.parse.parse_qs(parsed.query)
            if "error" in query:
                received["error"] = query["error"][0]
                body = b"Authorization failed. You may close this tab."
                self.send_response(400)
            elif (
                "code" in query
                and "state" in query
                and hmac.compare_digest(query["state"][0], state)
            ):
                received["code"] = query["code"][0]
                body = b"Authorization complete. Return to mcp-remedy."
                self.send_response(200)
            else:
                received["error"] = "state_mismatch"
                body = b"Invalid OAuth callback state."
                self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done.set()

    callback_server = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    callback_server.timeout = 0.5
    redirect_uri = f"http://127.0.0.1:{callback_server.server_port}/callback"

    try:
        resolved_client_id = client_id
        if not resolved_client_id:
            if not meta.registration_endpoint:
                raise OAuthFlowError(
                    "Authorization server requires a pre-registered client_id (no registration_endpoint)."
                )
            resolved_client_id = _register_client(
                meta.registration_endpoint,
                redirect_uri,
                opener=opener,
                timeout=min(timeout, 15.0),
                allow_loopback_http=allow_loopback_http,
            )

        query_params = {
            "response_type": "code",
            "client_id": resolved_client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": meta.resource,
        }
        chosen_scopes = scopes if scopes is not None else list(meta.scopes_supported)
        if chosen_scopes:
            query_params["scope"] = " ".join(chosen_scopes)
        sep = "&" if "?" in meta.authorization_endpoint else "?"
        auth_url = meta.authorization_endpoint + sep + urllib.parse.urlencode(query_params)

        def _serve() -> None:
            deadline = time.monotonic() + timeout
            while not done.is_set() and time.monotonic() < deadline:
                callback_server.handle_request()

        worker = threading.Thread(target=_serve, daemon=True)
        worker.start()

        launcher = open_browser or webbrowser.open
        launcher(auth_url)

        if not done.wait(timeout=timeout):
            raise OAuthFlowError("Timed out waiting for OAuth callback.")
        if "error" in received:
            raise OAuthFlowError(f"OAuth authorization rejected: {received['error']}.")
        code = received.get("code")
        if not code:
            raise OAuthFlowError("OAuth callback did not include an authorization code.")
    finally:
        callback_server.server_close()

    form = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": resolved_client_id,
            "code_verifier": verifier,
            "resource": meta.resource,
        }
    ).encode("utf-8")
    token_data = _fetch_json(
        meta.token_endpoint,
        opener=opener,
        timeout=min(timeout, 15.0),
        allow_loopback_http=allow_loopback_http,
        method="POST",
        body=form,
        content_type="application/x-www-form-urlencoded",
    )
    return _parse_token_response(
        token_data,
        resource=meta.resource,
        client_id=resolved_client_id,
        token_endpoint=meta.token_endpoint,
    )
