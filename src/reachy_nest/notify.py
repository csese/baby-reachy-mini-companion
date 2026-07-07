"""Notification providers.

Deterministic delivery: alerts are sent by this code path directly — never via
LLM tool calls (PRD: "No LLM-dependent delivery for critical parent
notifications"). A provider interface fronts Signal now and Telegram/WhatsApp
later.
"""

from __future__ import annotations
import os
import json
import time
import shutil
import asyncio
import logging
import threading
import urllib.error
import urllib.request
from typing import Any

from reachy_nest.config import FeatureSettings


logger = logging.getLogger(__name__)

_SIGNAL_CLI_SEARCH_PATHS = ["/opt/homebrew/bin/signal-cli", "/usr/local/bin/signal-cli"]


def _find_signal_cli() -> str | None:
    path = shutil.which("signal-cli")
    if path:
        return path
    for candidate in _SIGNAL_CLI_SEARCH_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


class NotificationProvider:
    """Interface for parent notification backends."""

    name = "abstract"

    def configured(self) -> bool:
        """Whether the provider can deliver right now."""
        raise NotImplementedError

    async def send(self, text: str, attachment_path: str | None = None) -> bool:
        """Deliver a message; returns success."""
        raise NotImplementedError


class SignalProvider(NotificationProvider):
    """Signal delivery via signal-cli or a private HTTP gateway."""

    name = "signal"

    def __init__(self, settings: FeatureSettings) -> None:
        """Read recipient/gateway from the settings store at send time."""
        self._settings = settings
        self._cli_path = _find_signal_cli()

    def _recipient(self) -> str:
        return self._settings.get_secret("SIGNAL_USER_PHONE")

    def _gateway(self) -> tuple[str, str]:
        return (
            self._settings.get_secret("SIGNAL_GATEWAY_URL").rstrip("/"),
            self._settings.get_secret("SIGNAL_GATEWAY_API_KEY"),
        )

    def configured(self) -> bool:
        """Configured if a gateway is set, or signal-cli plus a recipient."""
        gateway_url, gateway_key = self._gateway()
        if gateway_url and gateway_key:
            return True
        return bool(self._cli_path and self._recipient())

    async def send(self, text: str, attachment_path: str | None = None) -> bool:
        """Send through the gateway if configured, else signal-cli."""
        gateway_url, gateway_key = self._gateway()
        if gateway_url and gateway_key:
            return await self._send_via_gateway(gateway_url, gateway_key, text, attachment_path)
        recipient = self._recipient()
        if not (self._cli_path and recipient):
            logger.warning("Signal not configured; alert not delivered")
            return False
        cmd = [self._cli_path, "-u", recipient, "send", "-m", text]
        if attachment_path:
            cmd.extend(["-a", attachment_path])
        cmd.append("--note-to-self")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            _, stderr = await proc.communicate()
            if proc.returncode == 0:
                return True
            logger.error("signal-cli send failed (rc=%s)", proc.returncode)
            return False
        except Exception:
            logger.exception("signal-cli send error")
            return False

    async def _send_via_gateway(self, url: str, key: str, text: str, attachment_path: str | None) -> bool:
        payload: dict[str, str] = {"recipient": self._recipient(), "message": text}
        if attachment_path:
            import base64

            try:
                with open(attachment_path, "rb") as handle:
                    payload["attachment_base64"] = base64.b64encode(handle.read()).decode("ascii")
                payload["attachment_name"] = os.path.basename(attachment_path)
            except OSError:
                logger.exception("Failed to read alert attachment")
                return False

        def _post() -> bool:
            request = urllib.request.Request(
                f"{url}/send",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return response.status == 200
            except urllib.error.URLError:
                logger.exception("Signal gateway error")
                return False

        return await asyncio.to_thread(_post)


class ConsoleProvider(NotificationProvider):
    """Fallback provider for development: logs delivery locally."""

    name = "console"

    def __init__(self) -> None:
        """Track sent messages for tests."""
        self.sent: list[str] = []

    def configured(self) -> bool:
        """Always available."""
        return True

    async def send(self, text: str, attachment_path: str | None = None) -> bool:
        """Log and record."""
        self.sent.append(text)
        logger.info("[console-alert] %s", text)
        return True


class Notifier:
    """Chooses a provider and tracks last-alert delivery status for the app."""

    def __init__(self, providers: list[NotificationProvider]) -> None:
        """Providers are tried in order; first configured one wins."""
        self._providers = providers
        self._lock = threading.Lock()
        self.last_alert: dict[str, Any] = {}

    def active_provider(self) -> NotificationProvider | None:
        """First configured provider."""
        for provider in self._providers:
            if provider.configured():
                return provider
        return None

    def configured(self) -> bool:
        """Whether any provider can deliver."""
        return self.active_provider() is not None

    async def send_alert(self, alert_type: str, text: str, attachment_path: str | None = None) -> dict[str, Any]:
        """Deliver an alert and record its status."""
        provider = self.active_provider()
        delivered = False
        provider_name = None
        if provider is not None:
            provider_name = provider.name
            delivered = await provider.send(text, attachment_path)
        status = {
            "type": alert_type,
            "at": round(time.time(), 3),
            "status": "sent" if delivered else "failed",
            "provider": provider_name,
        }
        with self._lock:
            self.last_alert = status
        return dict(status)

    def status(self) -> dict[str, Any]:
        """Last alert + configuration state (client-safe)."""
        with self._lock:
            last = dict(self.last_alert)
        return {"configured": self.configured(), "last_alert": last or None}
