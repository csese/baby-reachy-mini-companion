"""Mode contract and mode manager.

The mode table is the product contract (PRD §6, verified black-box by
``scripts/verify_parent_robot_live.py``). Feature flags are *derived from the
mode*; the LLM can never change them, and safety-critical alert delivery never
depends on the LLM (PRD non-goal: "No LLM-dependent delivery for critical
parent notifications").
"""

from __future__ import annotations
import asyncio
import logging
from enum import Enum
from typing import Any, Callable, Awaitable

from reachy_nest.config import FeatureSettings
from reachy_nest.events import EventLog


logger = logging.getLogger(__name__)


class Mode(str, Enum):
    """Parent-selectable modes."""

    IDLE = "idle"
    MONITORING = "monitoring"
    SOOTHING = "soothing"
    TALKBACK = "talkback"
    STORY = "story"
    CONVERSATION = "conversation"


# Contract: mode -> derived feature flags + whether LLM interaction is allowed.
MODE_CONTRACT: dict[Mode, dict[str, Any]] = {
    Mode.IDLE: {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": False,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    Mode.MONITORING: {
        "features": {
            "FEATURE_CRY_DETECTION": True,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": True,
            "FEATURE_STORY_TIME": False,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    Mode.SOOTHING: {
        "features": {
            "FEATURE_CRY_DETECTION": True,
            "FEATURE_AUTO_SOOTHE": True,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": True,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    Mode.TALKBACK: {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": False,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    Mode.STORY: {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": True,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": True,
    },
    Mode.CONVERSATION: {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": True,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": True,
    },
}

ModeListener = Callable[[Mode, Mode], Awaitable[None]]


class ModeManager:
    """Owns the current mode and derives effective feature flags."""

    def __init__(self, settings: FeatureSettings, event_log: EventLog) -> None:
        """Start in idle: connected but passive."""
        self._settings = settings
        self._event_log = event_log
        self._mode = Mode.IDLE
        self._listeners: list[ModeListener] = []
        self._lock = asyncio.Lock()

    @property
    def mode(self) -> Mode:
        """Current mode."""
        return self._mode

    def add_listener(self, listener: ModeListener) -> None:
        """Register an async callback invoked as (previous, new) on change."""
        self._listeners.append(listener)

    def effective_features(self) -> dict[str, bool]:
        """Mode contract ANDed with the parent's global toggles."""
        contract = MODE_CONTRACT[self._mode]["features"]
        globals_ = self._settings.features()
        return {key: bool(value) and globals_.get(key, True) for key, value in contract.items()}

    def llm_interaction_allowed(self) -> bool:
        """Whether the active mode permits LLM-driven speech."""
        return bool(MODE_CONTRACT[self._mode]["llm_interaction_allowed"])

    async def set_mode(self, new_mode: Mode) -> Mode:
        """Switch modes, notifying listeners and the event log."""
        async with self._lock:
            previous = self._mode
            if new_mode == previous:
                return previous
            self._mode = new_mode
            self._event_log.record("mode_change", mode=new_mode.value, previous_mode=previous.value)
            for listener in self._listeners:
                try:
                    await listener(previous, new_mode)
                except Exception:
                    logger.exception("Mode listener failed for %s -> %s", previous.value, new_mode.value)
            return previous
