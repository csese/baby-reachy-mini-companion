"""Parent sessions, media sessions, and request auth.

- The long-lived CONTROL_TOKEN never travels beyond ``POST /session``.
- Parent sessions are short-lived bearer tokens held in memory only.
- Media access uses HTTP-only cookies scoped to a parent session, with a much
  shorter TTL, so stream URLs never contain tokens (PRD §9: no tokens in URLs).
"""

from __future__ import annotations
import hmac
import time
import uuid
import threading
from typing import Any


def media_cookie_name(kind: str) -> str:
    """Cookie name for a media kind."""
    return f"reachy_media_{kind}"


class SessionManager:
    """In-memory parent + media session store (thread-safe)."""

    def __init__(self, control_token: str, parent_ttl_s: int, media_ttl_s: int, required: bool = True) -> None:
        """Initialize with the operator's control token."""
        self._control_token = control_token
        self._parent_ttl_s = parent_ttl_s
        self._media_ttl_s = media_ttl_s
        self._required = required
        self._lock = threading.Lock()
        self._parent_sessions: dict[str, dict[str, Any]] = {}
        self._media_sessions: dict[str, dict[str, Any]] = {}

    # --- control token ---

    def check_control_token(self, token: str | None) -> bool:
        """Constant-time check of the master control token."""
        if not self._required:
            return True
        if not token:
            return False
        return hmac.compare_digest(token, self._control_token)

    # --- parent sessions ---

    def _cleanup_locked(self) -> None:
        now = time.time()
        expired = [t for t, d in self._parent_sessions.items() if d["expires_at"] <= now]
        for token in expired:
            self._parent_sessions.pop(token, None)
            self._revoke_media_for_parent_locked(token)
        expired_media = [t for t, d in self._media_sessions.items() if d["expires_at"] <= now]
        for token in expired_media:
            self._media_sessions.pop(token, None)

    def create_parent_session(self) -> dict[str, Any]:
        """Mint a parent session token."""
        with self._lock:
            self._cleanup_locked()
            token = uuid.uuid4().hex + uuid.uuid4().hex
            expires_at = time.time() + self._parent_ttl_s
            self._parent_sessions[token] = {"expires_at": expires_at}
            return {"token": token, "expires_at": expires_at, "ttl_seconds": self._parent_ttl_s}

    def check_parent_session(self, token: str | None) -> bool:
        """Validate a parent session bearer token."""
        if not self._required:
            return True
        if not token:
            return False
        with self._lock:
            self._cleanup_locked()
            return token in self._parent_sessions

    def revoke_parent_session(self, token: str | None) -> None:
        """Revoke a parent session and any media sessions it owns."""
        if not token:
            return
        with self._lock:
            self._parent_sessions.pop(token, None)
            self._revoke_media_for_parent_locked(token)

    # --- media sessions ---

    def _revoke_media_for_parent_locked(self, parent_token: str) -> None:
        stale = [t for t, d in self._media_sessions.items() if d.get("parent_session") == parent_token]
        for token in stale:
            self._media_sessions.pop(token, None)

    def create_media_session(self, kind: str, parent_token: str | None) -> dict[str, Any]:
        """Mint a short-lived media session bound to a parent session."""
        with self._lock:
            self._cleanup_locked()
            token = uuid.uuid4().hex
            expires_at = time.time() + self._media_ttl_s
            self._media_sessions[token] = {
                "kind": kind,
                "expires_at": expires_at,
                "parent_session": parent_token,
            }
            return {"token": token, "kind": kind, "expires_at": expires_at, "ttl_seconds": self._media_ttl_s}

    def check_media_session(self, token: str | None, kind: str) -> bool:
        """Validate a media session cookie for the given kind."""
        if not self._required:
            return True
        if not token:
            return False
        with self._lock:
            self._cleanup_locked()
            data = self._media_sessions.get(token)
            if not data or data.get("kind") != kind:
                return False
            parent = data.get("parent_session")
            if parent is not None and parent not in self._parent_sessions:
                self._media_sessions.pop(token, None)
                return False
            return True

    def revoke_all_media(self) -> None:
        """Drop every media session (used on idle cleanup)."""
        with self._lock:
            self._media_sessions.clear()

    def active_media_kinds(self) -> set[str]:
        """Kinds with at least one live media session."""
        with self._lock:
            self._cleanup_locked()
            return {d["kind"] for d in self._media_sessions.values()}


def bearer_token(authorization: str | None) -> str | None:
    """Extract a bearer token from an Authorization header."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token.strip()
