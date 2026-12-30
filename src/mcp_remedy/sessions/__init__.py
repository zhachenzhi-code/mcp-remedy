"""Persistent MCP session pool and OAuth 2.1 in-memory authentication."""

from .oauth import (
    OAuthContextChangedError,
    OAuthFlowError,
    OAuthMetadata,
    OAuthSessionToken,
    OAuthTokenStore,
    authorize_oauth,
    discover_oauth_metadata,
    pkce_pair,
    refresh_oauth_token,
)
from .pool import SessionKey, SessionPool
from .session import MCPSession, SessionAuthChangedError

__all__ = [
    "MCPSession",
    "OAuthContextChangedError",
    "OAuthFlowError",
    "OAuthMetadata",
    "OAuthSessionToken",
    "OAuthTokenStore",
    "SessionAuthChangedError",
    "SessionKey",
    "SessionPool",
    "authorize_oauth",
    "discover_oauth_metadata",
    "pkce_pair",
    "refresh_oauth_token",
]
