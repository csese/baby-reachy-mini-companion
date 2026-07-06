import base64
import json
import os
import re
import shutil
import asyncio
import logging
import subprocess
import urllib.error
import urllib.request
from typing import Dict, List, Optional


logger = logging.getLogger(__name__)

# Common install locations for signal-cli (Homebrew on ARM/Intel macOS, Linux)
_SIGNAL_CLI_SEARCH_PATHS = [
    "/opt/homebrew/bin/signal-cli",
    "/usr/local/bin/signal-cli",
]


def _find_signal_cli() -> Optional[str]:
    """Locate the signal-cli binary, checking PATH then common install paths."""
    path = shutil.which("signal-cli")
    if path:
        return path
    for candidate in _SIGNAL_CLI_SEARCH_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _extract_phone_number(text: str) -> Optional[str]:
    """Extract phone number from signal-cli output."""
    # Match phone numbers like +33650924838
    match = re.search(r"(\+\d+)", text)
    return match.group(1) if match else None


class SignalInterface:
    """Interface for signal-cli."""

    def __init__(self, username: Optional[str] = None):
        """Initialize the interface.

        Args:
            username: The registered phone number (with country code).
                      If None, tries to find one or logs a warning.

        """
        self.username = username
        self._cli_path: Optional[str] = None
        self.gateway_url = os.getenv("SIGNAL_GATEWAY_URL", "").strip().rstrip("/")
        self.gateway_api_key = os.getenv("SIGNAL_GATEWAY_API_KEY", "").strip()
        self.available = self._check_availability()

        if self.available and not self.username and not self.gateway_url:
            # Try to auto-detect
            try:
                assert self._cli_path is not None
                res = subprocess.run([self._cli_path, "listAccounts"], capture_output=True, text=True)
                lines = res.stdout.strip().splitlines()
                if lines:
                    # Extract just the phone number from "Number: +33..." format
                    self.username = _extract_phone_number(lines[0])
                    if self.username:
                        logger.info(f"Auto-detected Signal account: {self.username}")
            except Exception:
                pass

    def _check_availability(self) -> bool:
        if self.gateway_url and self.gateway_api_key:
            logger.info("Signal gateway configured at %s", self.gateway_url)
            return True

        self._cli_path = _find_signal_cli()
        if self._cli_path is None:
            logger.warning("signal-cli not found. Signal features will be disabled/mocked.")
            return False
        try:
            subprocess.run([self._cli_path, "--version"], capture_output=True, check=True)
            logger.info(f"signal-cli found at {self._cli_path}")
            return True
        except (FileNotFoundError, subprocess.CalledProcessError):
            logger.warning("signal-cli found but failed to run. Signal features will be disabled.")
            return False

    async def send_message(self, text: str, recipient: str, attachment: Optional[str] = None) -> bool:
        """Send a message via signal-cli.

        Args:
            text: The message text.
            recipient: The recipient phone number.
            attachment: Optional path to a file to attach.

        """
        if self.gateway_url and self.gateway_api_key:
            return await self._send_via_gateway(text, recipient, attachment)

        if not self.available or not self.username or not self._cli_path:
            logger.warning(f"[MOCK] Signal send to {recipient}: {text}")
            return True

        # Build command: signal-cli -u USER send -m TEXT [-a FILE] [--note-to-self | RECIPIENT]
        cmd = [self._cli_path, "-u", self.username, "send", "-m", text]

        if attachment:
            cmd.extend(["-a", attachment])

        # If sending to self, use --note-to-self flag
        if recipient == self.username:
            cmd.append("--note-to-self")
        else:
            cmd.append(recipient)

        logger.debug(f"Signal cmd: {' '.join(cmd)}")

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await proc.communicate()

            if proc.returncode == 0:
                logger.info(f"Signal sent to {recipient}" + (" with attachment" if attachment else ""))
                return True
            else:
                logger.error(f"Signal send failed: {stderr.decode()}")
                return False
        except Exception as e:
            logger.error(f"Signal send error: {e}")
            return False

    async def _send_via_gateway(self, text: str, recipient: str, attachment: Optional[str] = None) -> bool:
        """Send a Signal message through a private HTTP gateway."""
        payload: dict[str, str] = {
            "recipient": recipient,
            "message": text,
        }
        if attachment:
            try:
                with open(attachment, "rb") as f:
                    payload["attachment_base64"] = base64.b64encode(f.read()).decode("ascii")
                payload["attachment_name"] = os.path.basename(attachment)
            except Exception as e:
                logger.error("Failed to read Signal attachment: %s", e)
                return False

        def _post() -> bool:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{self.gateway_url}/send",
                data=data,
                headers={
                    "Authorization": f"Bearer {self.gateway_api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body = resp.read().decode("utf-8")
                    if resp.status == 200:
                        logger.info("Signal gateway sent to %s", recipient)
                        return True
                    logger.error("Signal gateway failed with %s: %s", resp.status, body)
                    return False
            except urllib.error.HTTPError as e:
                logger.error("Signal gateway HTTP error %s: %s", e.code, e.read().decode("utf-8", "ignore"))
                return False
            except Exception as e:
                logger.error("Signal gateway error: %s", e)
                return False

        return await asyncio.to_thread(_post)

    async def poll_messages(self) -> List[Dict[str, str]]:
        """Poll for new messages."""
        if self.gateway_url and self.gateway_api_key:
            return []

        if not self.available or not self.username or not self._cli_path:
            return []

        # signal-cli 0.13.x outputs plain text, not JSON
        cmd = [self._cli_path, "-u", self.username, "receive"]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await proc.communicate()

            output = stdout.decode()
            if not output.strip():
                return []

            messages = []
            current_sender = None
            current_body = None

            for line in output.splitlines():
                # Parse envelope header: Envelope from: "Name" +1234567890 (device: 1)
                if line.startswith("Envelope from:"):
                    # Extract phone number
                    current_sender = _extract_phone_number(line)
                    current_body = None

                # Parse message body
                elif line.strip().startswith("Body:"):
                    current_body = line.strip()[5:].strip()  # Remove "Body:" prefix

                    if current_sender and current_body:
                        # Skip messages from ourselves (sync messages we sent)
                        # unless it's a "Note to Self" which we want to process
                        messages.append({"sender": current_sender, "content": current_body, "type": "text"})
                        current_body = None

            return messages

        except Exception as e:
            logger.error(f"Signal poll error: {e}")
            return []
