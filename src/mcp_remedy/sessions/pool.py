"""Thread-safe warm session pool with single-flight connect, TTL reaping, LRU bounds and clean shutdown."""

from __future__ import annotations

import atexit
import contextlib
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..clients import ProfileOverride
from ..counting import ESTIMATOR, Counter
from ..models import ClientConfig
from ..resolver import ResolvedLaunch, resolve_remote_oauth_url, resolve_server_launch
from .oauth import OAuthContextChangedError, OAuthTokenStore
from .session import MCPSession, SessionAuthChangedError


@dataclass(frozen=True)
class SessionKey:
    config_path: str
    revision: str
    server_name: str
    client_id: str
    context_fingerprint: str
    oauth_url_key: str = ""
    oauth_state_token: str = ""
    scope: str = "global"


def _uses_static_auth(spec, resolved: ResolvedLaunch) -> bool:
    """True if server defines its own independent static Authorization / bearer env credential."""
    if spec.raw.get("bearer_token_env_var"):
        return True
    if any(k.lower() == "authorization" for k, _ in resolved.headers):
        return True
    env_hdrs = spec.raw.get("env_http_headers")
    return isinstance(env_hdrs, dict) and any(
        isinstance(k, str) and k.lower() == "authorization" for k in env_hdrs
    )


class _PendingConnect:
    """Single-flight coordinator for concurrent acquire() requests on the same SessionKey."""

    def __init__(self, key: SessionKey, gen: int) -> None:
        self.key = key
        self.gen = gen
        self.event = threading.Event()
        self.session: MCPSession | None = None
        self.error: BaseException | None = None


class SessionPool:
    """Keep live MCP sessions warm across repeated calls and clean up on exit."""

    def __init__(
        self,
        *,
        max_sessions: int = 8,
        idle_ttl: float = 300.0,
        oauth_store: OAuthTokenStore | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_sessions = max(1, max_sessions)
        self.idle_ttl = max(0.01, idle_ttl)
        self.oauth = oauth_store or OAuthTokenStore()
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[SessionKey, MCPSession] = {}
        self._inflight: dict[SessionKey, _PendingConnect] = {}
        self._generation = 0
        self._closed_gen = 0
        self._oauth_clear_all_gen = 0
        self._path_gen: dict[str, int] = {}
        self._slot_gen: dict[tuple[str, str], int] = {}
        self._oauth_gen: dict[str, int] = {}
        self._auth_invalidated_slots: set[tuple[str, str]] = set()
        self.oauth.subscribe(self.invalidate_oauth_context)
        atexit.register(self.close_all)

    def _is_expired_locked(self, sess: MCPSession, now: float) -> bool:
        return (now - sess.last_used_at) > self.idle_ttl

    def _is_invalidated_locked(self, key: SessionKey, my_gen: int) -> bool:
        slot = (key.config_path, key.server_name)
        oauth_stale = bool(
            key.oauth_url_key
            and (
                self._oauth_clear_all_gen >= my_gen
                or self._oauth_gen.get(key.oauth_url_key, 0) >= my_gen
            )
        )
        return (
            self._closed_gen >= my_gen
            or self._path_gen.get(key.config_path, 0) >= my_gen
            or self._slot_gen.get(slot, 0) >= my_gen
            or oauth_stale
        )

    def _evict_locked(self, *, reserve_for_new: bool = False) -> list[MCPSession]:
        now = self._clock()
        stale: list[SessionKey] = []
        for key, sess in self._sessions.items():
            if not sess.is_alive() or self._is_expired_locked(sess, now):
                stale.append(key)
        removed = [self._sessions.pop(k) for k in stale]
        limit = self.max_sessions - 1 if reserve_for_new else self.max_sessions
        limit = max(0, limit)
        while len(self._sessions) > limit:
            oldest = min(self._sessions, key=lambda k: self._sessions[k].last_used_at)
            removed.append(self._sessions.pop(oldest))
        return removed

    def _resolve_oauth_binding(
        self,
        cfg: ClientConfig,
        spec,
        resolved: ResolvedLaunch,
        env_snapshot: Mapping[str, str],
        *,
        ignored_env: tuple[str, ...] = (),
        overrides: dict[str, ProfileOverride] | None = None,
    ) -> tuple[str | None, str, str]:
        """Return (concrete_url, oauth_url_key, oauth_state_token) for OAuth-backed servers."""
        if spec.transport not in ("http", "sse") or not spec.url:
            return None, "", ""
        if _uses_static_auth(spec, resolved):
            return None, "", ""
        try:
            concrete_url = resolve_remote_oauth_url(
                cfg,
                spec,
                env=env_snapshot,
                ignored_env=ignored_env,
                overrides=overrides,
            )
        except ValueError:
            return None, "", ""
        url_key = OAuthTokenStore.url_key(concrete_url)
        state_tok = self.oauth.auth_fingerprint(concrete_url)
        return concrete_url, url_key, state_tok

    def _resolve_key(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        env: Mapping[str, str] | None = None,
        ignored_env: tuple[str, ...] = (),
        overrides: dict[str, ProfileOverride] | None = None,
    ) -> tuple[SessionKey, ResolvedLaunch, dict[str, str], str | None]:
        spec = cfg.servers.get(server_name)
        if spec is None:
            raise ValueError(f"Unknown server: {server_name}")
        env_snapshot = dict(os.environ if env is None else env)
        resolved = resolve_server_launch(
            cfg,
            spec,
            env=env_snapshot,
            ignored_env=ignored_env,
            overrides=overrides,
        )
        concrete_url, oauth_url_key, oauth_state_tok = self._resolve_oauth_binding(
            cfg,
            spec,
            resolved,
            env_snapshot,
            ignored_env=ignored_env,
            overrides=overrides,
        )
        key = SessionKey(
            str(cfg.path),
            cfg.revision or "",
            server_name,
            cfg.client_id,
            resolved.context_fingerprint,
            oauth_url_key=oauth_url_key,
            oauth_state_token=oauth_state_tok,
            scope=cfg.scope,
        )
        return key, resolved, env_snapshot, concrete_url

    @staticmethod
    def _close_many(sessions: list[MCPSession]) -> None:
        for sess in sessions:
            with contextlib.suppress(Exception):
                sess.close()

    def acquire(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        timeout: float = 8.0,
        counter: Counter = ESTIMATOR,
        env: Mapping[str, str] | None = None,
        ignored_env: tuple[str, ...] = (),
        overrides: dict[str, ProfileOverride] | None = None,
    ) -> MCPSession:
        if not cfg.execution_allowed:
            raise PermissionError(
                f"{cfg.client_name} project config requires explicit --file selection before launching."
            )
        spec = cfg.servers.get(server_name)
        if spec is None:
            raise ValueError(f"Unknown server: {server_name}")
        if spec.disabled:
            raise ValueError(f"Server is disabled: {server_name}")
        key, resolved, env_snapshot, concrete_url = self._resolve_key(
            cfg, server_name, env=env, ignored_env=ignored_env, overrides=overrides
        )
        if resolved.launch_blocked_reason:
            raise ValueError(resolved.launch_blocked_reason)

        slot = (key.config_path, key.server_name)
        deadline = self._clock() + max(0.1, timeout)

        # Fast-path check for an existing live session matching the current auth state.
        # If none matches, atomically read/CAS-refresh OAuth headers and verify header-to-state
        # binding so concurrent login/logout/clear can never attach stale headers to a new key.
        extra_headers: dict[str, str] | None = None
        if concrete_url and key.oauth_url_key:
            with self._lock:
                now_fast = self._clock()
                existing_fast = self._sessions.get(key)
                if (
                    existing_fast is not None
                    and existing_fast.is_alive()
                    and not self._is_expired_locked(existing_fast, now_fast)
                ):
                    existing_fast.last_used_at = now_fast
                    self._auth_invalidated_slots.discard(slot)
                    return existing_fast
            self.oauth.clear_last_header_fingerprint()
            try:
                extra_headers = self.oauth.header_for(
                    concrete_url, timeout=min(timeout, 10.0)
                )
            except OAuthContextChangedError:
                with self._lock:
                    self._auth_invalidated_slots.add(slot)
                raise
            captured_fp = self.oauth.consume_last_header_fingerprint(concrete_url)
            matches, current_fp = self.oauth.verify_header_binding(
                concrete_url, extra_headers, expected_fingerprint=captured_fp
            )
            if not matches:
                with self._lock:
                    self._auth_invalidated_slots.add(slot)
                raise SessionAuthChangedError(
                    "OAuth credentials changed before session connect; reconnect required."
                )
            key = SessionKey(
                key.config_path,
                key.revision,
                key.server_name,
                key.client_id,
                key.context_fingerprint,
                oauth_url_key=key.oauth_url_key,
                oauth_state_token=current_fp,
                scope=key.scope,
            )

        while True:
            to_close: list[MCPSession] = []
            wait_pending: _PendingConnect | None = None
            leader_pending: _PendingConnect | None = None
            my_gen = 0

            with self._lock:
                if concrete_url and key.oauth_url_key:
                    binding_ok, _ = self.oauth.verify_header_binding(
                        concrete_url,
                        extra_headers,
                        expected_fingerprint=key.oauth_state_token,
                    )
                    if not binding_ok:
                        self._auth_invalidated_slots.add(slot)
                        raise SessionAuthChangedError(
                            "OAuth credentials changed before session connect; reconnect required."
                        )
                now = self._clock()
                existing = self._sessions.get(key)
                if existing is not None:
                    if existing.is_alive() and not self._is_expired_locked(existing, now):
                        existing.last_used_at = now
                        self._auth_invalidated_slots.discard(slot)
                        return existing
                    to_close.append(self._sessions.pop(key))

                # Evict any other key occupying the same (path, server) slot (stale revision / env / client / oauth)
                for k in list(self._sessions):
                    if k.config_path == key.config_path and k.server_name == key.server_name:
                        to_close.append(self._sessions.pop(k))

                inflight = self._inflight.get(key)
                if inflight is not None:
                    wait_pending = inflight
                else:
                    # Also invalidate any in-flight connect for a DIFFERENT key on the same slot
                    has_other_slot_inflight = any(
                        ik != key
                        and ik.config_path == key.config_path
                        and ik.server_name == key.server_name
                        for ik in self._inflight
                    )
                    self._generation += 1
                    if has_other_slot_inflight:
                        self._slot_gen[slot] = self._generation
                        self._generation += 1
                    my_gen = self._generation
                    leader_pending = _PendingConnect(key, my_gen)
                    self._inflight[key] = leader_pending

            self._close_many(to_close)

            if wait_pending is not None:
                rem = max(0.0, deadline - self._clock())
                if not wait_pending.event.wait(timeout=rem):
                    raise TimeoutError(
                        f"Timed out waiting for concurrent connection to {server_name}."
                    )
                if wait_pending.error is not None:
                    raise wait_pending.error
                sess = wait_pending.session
                if sess is not None:
                    with self._lock:
                        now = self._clock()
                        if (
                            self._sessions.get(key) is sess
                            and sess.is_alive()
                            and not self._is_expired_locked(sess, now)
                        ):
                            sess.last_used_at = now
                            self._auth_invalidated_slots.discard(slot)
                            return sess
                # Session was invalidated or evicted right after connecting; retry once if time remains
                if self._clock() >= deadline:
                    raise RuntimeError(f"Session for {server_name} became unavailable.")
                continue

            assert leader_pending is not None
            session: MCPSession | None = None
            try:
                auth_validator: Callable[[], bool] | None = None
                if concrete_url and key.oauth_url_key:
                    expected_fp = key.oauth_state_token
                    bound_url = concrete_url
                    bound_headers = dict(extra_headers) if extra_headers else None
                    auth_validator = (
                        lambda u=bound_url, h=bound_headers, fp=expected_fp: (
                            self.oauth.verify_header_binding(
                                u, h, expected_fingerprint=fp
                            )[0]
                        )
                    )

                session = MCPSession(
                    cfg.client_id,
                    spec,
                    revision=cfg.revision,
                    extra_headers=extra_headers,
                    resolved=resolved,
                    env=env_snapshot,
                    clock=self._clock,
                    oauth_url_key=key.oauth_url_key,
                    auth_validator=auth_validator,
                )
                session.connect(timeout=timeout, counter=counter)
                session.last_used_at = self._clock()
            except BaseException as exc:
                if session is not None:
                    self._close_many([session])
                with self._lock:
                    if isinstance(exc, (SessionAuthChangedError, OAuthContextChangedError)):
                        self._auth_invalidated_slots.add(slot)
                    if self._inflight.get(key) is leader_pending:
                        self._inflight.pop(key, None)
                    leader_pending.error = exc
                    leader_pending.event.set()
                raise

            extra_close: list[MCPSession] = []
            invalidated = False
            with self._lock:
                if self._inflight.get(key) is leader_pending:
                    self._inflight.pop(key, None)
                oauth_still_valid = (
                    not concrete_url
                    or not key.oauth_url_key
                    or self.oauth.verify_header_binding(
                        concrete_url,
                        extra_headers,
                        expected_fingerprint=key.oauth_state_token,
                    )[0]
                )
                if self._is_invalidated_locked(key, my_gen) or not oauth_still_valid:
                    invalidated = True
                    oauth_changed = not oauth_still_valid or (
                        key.oauth_url_key
                        and (
                            self._oauth_clear_all_gen >= my_gen
                            or self._oauth_gen.get(key.oauth_url_key, 0) >= my_gen
                        )
                    )
                    if oauth_changed:
                        self._auth_invalidated_slots.add(slot)
                        leader_pending.error = SessionAuthChangedError(
                            f"OAuth credentials changed while connecting to {server_name}; reconnect required."
                        )
                    else:
                        leader_pending.error = RuntimeError(
                            f"Session for {server_name} was invalidated while connecting."
                        )
                    leader_pending.event.set()
                else:
                    # Close any other key on the same slot + evict expired/LRU entries
                    for k in list(self._sessions):
                        if k.config_path == key.config_path and k.server_name == key.server_name:
                            extra_close.append(self._sessions.pop(k))
                    extra_close.extend(self._evict_locked(reserve_for_new=True))
                    self._sessions[key] = session
                    self._auth_invalidated_slots.discard(slot)
                    leader_pending.session = session
                    leader_pending.event.set()

            if invalidated:
                self._close_many([session])
                raise leader_pending.error  # type: ignore[misc]

            self._close_many(extra_close)
            return session

    def get_active(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        env: Mapping[str, str] | None = None,
        ignored_env: tuple[str, ...] = (),
        overrides: dict[str, ProfileOverride] | None = None,
    ) -> MCPSession | None:
        if server_name not in cfg.servers:
            return None
        key, _, _, _ = self._resolve_key(
            cfg, server_name, env=env, ignored_env=ignored_env, overrides=overrides
        )
        to_close: list[MCPSession] = []
        found: MCPSession | None = None
        slot = (key.config_path, key.server_name)
        with self._lock:
            now = self._clock()
            # Evict stale-context, stale-OAuth, or expired sessions for this slot without auto-reconnecting.
            for k in list(self._sessions):
                if k.config_path == key.config_path and k.server_name == key.server_name:
                    sess = self._sessions[k]
                    oauth_changed = k.oauth_url_key == key.oauth_url_key and (
                        k.oauth_state_token != key.oauth_state_token
                    )
                    if k != key or not sess.is_alive() or self._is_expired_locked(sess, now):
                        to_close.append(self._sessions.pop(k))
                        if oauth_changed:
                            self._auth_invalidated_slots.add(slot)
                    else:
                        found = sess
        self._close_many(to_close)
        return found

    def was_auth_invalidated(self, config_path: str, server_name: str) -> bool:
        with self._lock:
            return (config_path, server_name) in self._auth_invalidated_slots

    def mark_auth_invalidated(self, config_path: str, server_name: str) -> None:
        with self._lock:
            self._auth_invalidated_slots.add((config_path, server_name))

    def invalidate_oauth_context(self, oauth_url_key: str | None) -> int:
        """Invalidate all live sessions and in-flight connects bound to oauth_url_key (or all OAuth)."""
        removed: list[MCPSession] = []
        with self._lock:
            self._generation += 1
            if oauth_url_key is None:
                self._oauth_clear_all_gen = self._generation
                for k in list(self._sessions):
                    if k.oauth_url_key:
                        self._auth_invalidated_slots.add((k.config_path, k.server_name))
                        removed.append(self._sessions.pop(k))
            else:
                self._oauth_gen[oauth_url_key] = self._generation
                for k in list(self._sessions):
                    if k.oauth_url_key == oauth_url_key:
                        self._auth_invalidated_slots.add((k.config_path, k.server_name))
                        removed.append(self._sessions.pop(k))
        self._close_many(removed)
        return len(removed)

    def restart(
        self,
        cfg: ClientConfig,
        server_name: str,
        *,
        timeout: float = 8.0,
        counter: Counter = ESTIMATOR,
        env: Mapping[str, str] | None = None,
        ignored_env: tuple[str, ...] = (),
        overrides: dict[str, ProfileOverride] | None = None,
    ) -> MCPSession:
        self.disconnect(str(cfg.path), server_name)
        return self.acquire(
            cfg,
            server_name,
            timeout=timeout,
            counter=counter,
            env=env,
            ignored_env=ignored_env,
            overrides=overrides,
        )

    def disconnect(self, config_path: str, server_name: str) -> bool:
        slot = (config_path, server_name)
        removed: list[MCPSession] = []
        with self._lock:
            self._generation += 1
            self._slot_gen[slot] = self._generation
            self._auth_invalidated_slots.discard(slot)
            for k in list(self._sessions):
                if k.config_path == config_path and k.server_name == server_name:
                    removed.append(self._sessions.pop(k))
        self._close_many(removed)
        return bool(removed)

    def invalidate_path(self, config_path: str) -> int:
        removed: list[MCPSession] = []
        with self._lock:
            self._generation += 1
            self._path_gen[config_path] = self._generation
            for slot in [s for s in self._auth_invalidated_slots if s[0] == config_path]:
                self._auth_invalidated_slots.discard(slot)
            for k in list(self._sessions):
                if k.config_path == config_path:
                    removed.append(self._sessions.pop(k))
        self._close_many(removed)
        return len(removed)

    def reap_idle(self) -> int:
        now = self._clock()
        removed: list[MCPSession] = []
        with self._lock:
            for k in list(self._sessions):
                sess = self._sessions[k]
                if not sess.is_alive() or self._is_expired_locked(sess, now):
                    removed.append(self._sessions.pop(k))
        self._close_many(removed)
        return len(removed)

    def status(self) -> list[dict[str, Any]]:
        self.reap_idle()
        with self._lock:
            return [
                {"config_path": k.config_path, "scope": k.scope, **sess.summary()}
                for k, sess in self._sessions.items()
            ]

    def close_all(self) -> None:
        with self._lock:
            self._generation += 1
            self._closed_gen = self._generation
            sessions = list(self._sessions.values())
            self._sessions.clear()
        self._close_many(sessions)
