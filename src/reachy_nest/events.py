"""Privacy-preserving event log.

Design rules (PRD §9):
- Off-by-default retention of anything sensitive: entries carry only an event
  type, a timestamp, and a small allow-listed metadata dict.
- Values are sanitized: URLs, filesystem paths, phone numbers, and token-like
  strings are redacted before storage.
- Bounded retention window and bounded size; the parent can disable or clear
  the log at any time.
"""

from __future__ import annotations
import re
import time
import threading
from typing import Any
from collections import deque


_URL_RE = re.compile(r"https?://[^\s,;]+")
_PATH_RE = re.compile(r"(?:/Users|/home|/var|/tmp|/private|/Volumes)/[^\s,;]+")
_PHONE_RE = re.compile(r"\+\d[\d\s().-]{7,}\d")
_TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9._-]+|[A-Za-z0-9_-]{24,}\.[A-Za-z0-9._-]+|[A-Za-z0-9_-]{32,})\b")

_ALLOWED_META_KEYS = frozenset(
    {
        "mode",
        "previous_mode",
        "action",
        "status",
        "provider",
        "kind",
        "reason",
        "direction",
        "language",
        "duration_s",
        "confidence",
        "delivered",
        "enabled",
    }
)


def sanitize_text(value: str) -> str:
    """Redact URLs, paths, phone numbers, and token-like strings."""
    text = _URL_RE.sub("[redacted-url]", value)
    text = _PATH_RE.sub("[redacted-path]", text)
    text = _PHONE_RE.sub("[redacted-phone]", text)
    text = _TOKEN_RE.sub("[redacted-token]", text)
    return text


class EventLog:
    """Bounded, sanitized, in-memory event log."""

    def __init__(self, enabled: bool = True, retention_s: int = 3600, max_entries: int = 200) -> None:
        """Initialize the log."""
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self.enabled = enabled
        self.retention_s = retention_s

    def record(self, event_type: str, **meta: Any) -> None:
        """Record an event with allow-listed, sanitized metadata."""
        if not self.enabled:
            return
        entry: dict[str, Any] = {"type": sanitize_text(str(event_type))[:64], "at": round(time.time(), 3)}
        for key, value in meta.items():
            if key not in _ALLOWED_META_KEYS or value is None:
                continue
            if isinstance(value, bool):
                entry[key] = value
            elif isinstance(value, (int, float)):
                entry[key] = round(float(value), 3)
            else:
                entry[key] = sanitize_text(str(value))[:120]
        with self._lock:
            self._entries.append(entry)

    def _prune_locked(self) -> None:
        cutoff = time.time() - self.retention_s
        while self._entries and self._entries[0]["at"] < cutoff:
            self._entries.popleft()

    def events(self) -> list[dict[str, Any]]:
        """Return events within the retention window, newest last."""
        with self._lock:
            self._prune_locked()
            return [dict(entry) for entry in self._entries]

    def clear(self) -> None:
        """Erase everything."""
        with self._lock:
            self._entries.clear()

    def configure(self, enabled: bool | None = None, retention_s: int | None = None) -> None:
        """Update privacy settings; disabling also clears the log."""
        with self._lock:
            if retention_s is not None:
                self.retention_s = max(0, min(int(retention_s), 7 * 24 * 3600))
            if enabled is not None:
                self.enabled = bool(enabled)
                if not self.enabled:
                    self._entries.clear()
