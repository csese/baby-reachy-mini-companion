"""Environment-driven configuration for Reachy Nest.

All values come from the process environment (optionally seeded from a .env
file). Secrets are never logged; the parent API only ever reports
``*_CONFIGURED`` booleans for secret-bearing settings.
"""

from __future__ import annotations
import os
import secrets
import threading
from dataclasses import field, dataclass

from dotenv import find_dotenv, load_dotenv


_dotenv_path = find_dotenv(usecwd=True)
if _dotenv_path:
    load_dotenv(dotenv_path=_dotenv_path, override=False)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


# Notifier settings the parent can edit from the app. Secret-bearing keys are
# reported to the client only as <KEY>_CONFIGURED booleans.
NOTIFIER_SETTING_KEYS = (
    "SIGNAL_USER_PHONE",
    "SIGNAL_GATEWAY_URL",
    "SIGNAL_GATEWAY_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "WHATSAPP_GATEWAY_URL",
    "WHATSAPP_GATEWAY_API_KEY",
    "WHATSAPP_TO_PHONE",
)

SECRET_KEY_FRAGMENTS = ("TOKEN", "API_KEY", "GATEWAY_URL", "SECRET", "PASSWORD", "PHONE")

FEATURE_KEYS = (
    "FEATURE_CRY_DETECTION",
    "FEATURE_AUTO_SOOTHE",
    "FEATURE_DANGER_DETECTION",
    "FEATURE_STORY_TIME",
    "FEATURE_SIGNAL_ALERTS",
)


@dataclass
class Config:
    """Runtime configuration snapshot."""

    # --- Parent API security ---
    control_token: str = field(default_factory=lambda: os.getenv("CONTROL_TOKEN", ""))
    control_token_required: bool = field(default_factory=lambda: _env_bool("CONTROL_TOKEN_REQUIRED", True))
    parent_session_ttl_s: int = field(default_factory=lambda: _env_int("PARENT_SESSION_TTL_SECONDS", 21600))
    media_session_ttl_s: int = field(default_factory=lambda: _env_int("MEDIA_SESSION_TTL_SECONDS", 300))
    rate_limit_per_minute: int = field(default_factory=lambda: _env_int("RATE_LIMIT_PER_MINUTE", 120))
    cors_origins: list[str] = field(
        default_factory=lambda: [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
    )
    media_cookie_secure: str = field(default_factory=lambda: os.getenv("MEDIA_COOKIE_SECURE", "").strip().lower())
    debug_mode: bool = field(default_factory=lambda: _env_bool("REACHY_NEST_DEBUG", False))

    # --- Server ---
    host: str = field(default_factory=lambda: os.getenv("REACHY_NEST_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("REACHY_NEST_PORT", 8321))

    # --- Robot backend ---
    simulated: bool = field(default_factory=lambda: _env_bool("REACHY_NEST_SIMULATED", False))
    robot_daemon_url: str = field(
        default_factory=lambda: os.getenv("ROBOT_CONTROL_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    )
    camera_index: int = field(default_factory=lambda: _env_int("REACHY_NEST_CAMERA_INDEX", 0))
    mic_gain: float = field(default_factory=lambda: _env_float("MIC_GAIN", 1.0))

    # --- Local AI ---
    llm_url: str = field(default_factory=lambda: os.getenv("LOCAL_LLM_URL", "http://localhost:11434/v1"))
    llm_model: str = field(default_factory=lambda: os.getenv("LOCAL_LLM_MODEL", "ministral-3:3b"))
    llm_api_key: str = field(default_factory=lambda: os.getenv("LOCAL_LLM_API_KEY", "ollama"))
    stt_model: str = field(default_factory=lambda: os.getenv("LOCAL_STT_MODEL", "small.en"))
    tts_voice: str = field(default_factory=lambda: os.getenv("REACHY_NEST_TTS_VOICE", "af_sarah"))

    # --- Detection ---
    cry_threshold: float = field(default_factory=lambda: _env_float("CRY_THRESHOLD", 0.35))
    cry_alert_cooldown_s: float = field(default_factory=lambda: _env_float("CRY_ALERT_COOLDOWN_SECONDS", 60.0))

    # --- Privacy ---
    event_log_enabled: bool = field(default_factory=lambda: _env_bool("EVENT_LOG_ENABLED", True))
    event_retention_s: int = field(default_factory=lambda: _env_int("EVENT_RETENTION_SECONDS", 3600))

    generated_token: str | None = None

    def __post_init__(self) -> None:
        """Validate security configuration at startup."""
        if self.control_token_required and len(self.control_token) < 32:
            # Generate an ephemeral token rather than running open: the
            # operator must set CONTROL_TOKEN for a stable deployment.
            self.generated_token = secrets.token_urlsafe(32)
            self.control_token = self.generated_token
        else:
            self.generated_token = None


class FeatureSettings:
    """Thread-safe store for parent-editable settings.

    Holds notifier configuration and global feature enablement. Effective
    feature flags are the AND of these globals and the active mode contract
    (see :mod:`reachy_nest.modes`).
    """

    def __init__(self) -> None:
        """Seed from environment."""
        self._lock = threading.Lock()
        self._values: dict[str, str] = {}
        self._features: dict[str, bool] = {key: _env_bool(key, True) for key in FEATURE_KEYS}
        for key in NOTIFIER_SETTING_KEYS:
            value = os.getenv(key, "").strip()
            if value:
                self._values[key] = value

    def update(self, incoming: dict[str, object]) -> None:
        """Apply a settings payload from the parent app."""
        with self._lock:
            for key, value in incoming.items():
                if key in FEATURE_KEYS:
                    self._features[key] = (
                        bool(value)
                        if isinstance(value, bool)
                        else str(value).lower()
                        in {
                            "1",
                            "true",
                            "yes",
                            "on",
                        }
                    )
                elif key in NOTIFIER_SETTING_KEYS:
                    text = str(value).strip()
                    if text:
                        self._values[key] = text
                    else:
                        self._values.pop(key, None)

    def get_secret(self, key: str) -> str:
        """Return a raw setting value for internal use only."""
        with self._lock:
            return self._values.get(key, "")

    def feature_enabled(self, key: str) -> bool:
        """Return the global toggle for a feature."""
        with self._lock:
            return self._features.get(key, True)

    def features(self) -> dict[str, bool]:
        """Return a copy of the global feature toggles."""
        with self._lock:
            return dict(self._features)

    def sanitized(self) -> dict[str, object]:
        """Return a client-safe view: secrets become *_CONFIGURED booleans."""
        with self._lock:
            out: dict[str, object] = dict(self._features)
            for key in NOTIFIER_SETTING_KEYS:
                out[f"{key}_CONFIGURED"] = bool(self._values.get(key))
            return out
