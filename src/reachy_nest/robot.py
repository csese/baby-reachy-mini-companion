"""Robot adapter: real Reachy Mini daemon backend + simulated backend.

The real backend drives the Reachy Mini daemon's HTTP API (the same routes the
official dashboard uses): wake/sleep moves, motor enable/disable, head goto.
The simulated backend keeps identical state transitions so the whole product
can be exercised end-to-end without hardware.
"""

from __future__ import annotations
import asyncio
import logging
from typing import Any

import httpx


logger = logging.getLogger(__name__)


class RobotBackend:
    """Interface for robot control backends."""

    name = "abstract"

    async def wake_up(self) -> None:
        """Enable motors and play the wake-up move."""
        raise NotImplementedError

    async def sleep(self) -> None:
        """Play the sleep move and disable motors."""
        raise NotImplementedError

    async def hold_still(self) -> None:
        """Stop running moves and hold the current pose."""
        raise NotImplementedError

    async def head_move(self, direction: str) -> None:
        """Nudge the head in a direction: up/down/left/right/center."""
        raise NotImplementedError

    async def shutdown(self) -> None:
        """Disable motors entirely (destructive, confirm-gated upstream)."""
        raise NotImplementedError

    async def is_reachable(self) -> bool:
        """Whether the backend can currently control a robot."""
        raise NotImplementedError


class DaemonRobotBackend(RobotBackend):
    """Controls the robot through the local Reachy Mini daemon HTTP API."""

    name = "daemon"

    # Head nudge targets in radians (pitch, yaw) — small, safe angles.
    _DIRECTIONS: dict[str, dict[str, float]] = {
        "up": {"pitch": -0.25},
        "down": {"pitch": 0.25},
        "left": {"yaw": 0.4},
        "right": {"yaw": -0.4},
        "center": {"pitch": 0.0, "yaw": 0.0, "roll": 0.0},
    }

    def __init__(self, base_url: str, timeout_s: float = 8.0) -> None:
        """Point at the daemon, e.g. http://127.0.0.1:8000."""
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout_s)

    async def _post(self, path: str, json_body: Any | None = None) -> httpx.Response:
        response = await self._client.post(path, json=json_body)
        response.raise_for_status()
        return response

    async def wake_up(self) -> None:
        """Enable motors, then play the wake-up move."""
        await self._post("/api/motors/set_mode/enabled")
        await self._post("/api/move/play/wake_up")

    async def sleep(self) -> None:
        """Play goto_sleep, then disable motors after it settles."""
        await self._post("/api/move/play/goto_sleep")
        await asyncio.sleep(2.5)
        await self._post("/api/motors/set_mode/disabled")

    async def hold_still(self) -> None:
        """Stop any running move."""
        await self._post("/api/move/stop")

    async def head_move(self, direction: str) -> None:
        """Send a small head goto."""
        target = self._DIRECTIONS.get(direction)
        if target is None:
            raise ValueError(f"Unknown direction: {direction}")
        await self._post("/api/move/goto", {"head_pose": target, "duration": 0.8})

    async def shutdown(self) -> None:
        """Stop moves and cut motor torque."""
        try:
            await self._post("/api/move/stop")
        except httpx.HTTPError:
            pass
        await self._post("/api/motors/set_mode/disabled")

    async def is_reachable(self) -> bool:
        """Ping the daemon."""
        try:
            response = await self._client.get("/api/daemon/status")
            return response.status_code < 500
        except httpx.HTTPError:
            return False

    async def aclose(self) -> None:
        """Release the HTTP client."""
        await self._client.aclose()


class SimulatedRobotBackend(RobotBackend):
    """In-memory robot with the same lifecycle, for tests and no-hardware runs."""

    name = "simulated"

    def __init__(self) -> None:
        """Start asleep."""
        self.awake = False
        self.holding = False
        self.motors_enabled = False
        self.last_head_direction: str | None = None

    async def wake_up(self) -> None:
        """Wake."""
        self.motors_enabled = True
        self.awake = True
        self.holding = False

    async def sleep(self) -> None:
        """Sleep."""
        self.awake = False
        self.motors_enabled = False

    async def hold_still(self) -> None:
        """Freeze."""
        self.holding = True

    async def head_move(self, direction: str) -> None:
        """Record the nudge."""
        if direction not in ("up", "down", "left", "right", "center"):
            raise ValueError(f"Unknown direction: {direction}")
        self.last_head_direction = direction
        self.holding = False

    async def shutdown(self) -> None:
        """Power down."""
        self.awake = False
        self.motors_enabled = False

    async def is_reachable(self) -> bool:
        """Always reachable."""
        return True


class Robot:
    """Facade the rest of the app talks to; tracks app-level state."""

    def __init__(self, backend: RobotBackend) -> None:
        """Wrap a backend."""
        self.backend = backend
        self.state = "stopped"  # stopped | running | sleeping | shutdown
        self._lock = asyncio.Lock()

    async def start_app(self) -> None:
        """Mark the robot app started (models/loops are managed elsewhere)."""
        async with self._lock:
            self.state = "running"

    async def wake_up(self) -> None:
        """Wake the robot."""
        async with self._lock:
            await self.backend.wake_up()
            self.state = "running"

    async def sleep(self) -> None:
        """Put the robot to sleep."""
        async with self._lock:
            await self.backend.sleep()
            self.state = "sleeping"

    async def hold_still(self) -> None:
        """Pause autonomous motion."""
        await self.backend.hold_still()

    async def head_move(self, direction: str) -> None:
        """Nudge the head."""
        await self.backend.head_move(direction)

    async def shutdown(self) -> None:
        """Full stop."""
        async with self._lock:
            await self.backend.shutdown()
            self.state = "shutdown"

    async def is_reachable(self) -> bool:
        """Backend reachability."""
        try:
            return await self.backend.is_reachable()
        except Exception:
            return False
