"""Application wiring: builds every component and enforces mode transitions.

This is the single place where modes gate services:
- cry detection runs only when the mode contract enables it
- media sources stop and media sessions are revoked on idle
- interaction behaviors start/stop with their modes
"""

from __future__ import annotations
import logging

from reachy_nest.media import (
    AudioSink,
    AudioSource,
    CameraSource,
    SimulatedAudioSink,
    SimulatedAudioSource,
    SimulatedCameraSource,
)
from reachy_nest.modes import Mode, ModeManager
from reachy_nest.robot import Robot, RobotBackend, SimulatedRobotBackend
from reachy_nest.config import Config, FeatureSettings
from reachy_nest.events import EventLog
from reachy_nest.notify import Notifier, SignalProvider, ConsoleProvider
from reachy_nest.speech import ChildSafeLLM, TextToSpeech
from reachy_nest.security import SessionManager
from reachy_nest.detection import CryDetector, CryClassifier, EnergyCryClassifier
from reachy_nest.interaction import SpeechPlayer, InteractionEngine


logger = logging.getLogger(__name__)


class NestApp:
    """Container for all wired components."""

    def __init__(
        self,
        config: Config,
        robot_backend: RobotBackend,
        camera: CameraSource,
        audio_source: AudioSource,
        audio_sink: AudioSink,
        cry_classifier: CryClassifier,
    ) -> None:
        """Wire components; nothing heavy starts until modes demand it."""
        self.config = config
        self.settings = FeatureSettings()
        self.event_log = EventLog(enabled=config.event_log_enabled, retention_s=config.event_retention_s)
        self.modes = ModeManager(self.settings, self.event_log)
        self.sessions = SessionManager(
            config.control_token,
            config.parent_session_ttl_s,
            config.media_session_ttl_s,
            required=config.control_token_required,
        )
        self.robot = Robot(robot_backend)
        self.camera = camera
        self.audio_source = audio_source
        self.notifier = Notifier(
            [SignalProvider(self.settings)] + ([ConsoleProvider()] if config.simulated or config.debug_mode else [])
        )
        self.tts = TextToSpeech()
        self.player = SpeechPlayer(self.tts, audio_sink)
        self.llm = ChildSafeLLM(config.llm_url, config.llm_model, config.llm_api_key)
        self.interaction = InteractionEngine(self.robot, self.player, self.llm, self.event_log)
        self.cry_detector = CryDetector(
            audio_source,
            cry_classifier,
            self.notifier,
            self.event_log,
            threshold=config.cry_threshold,
            cooldown_s=config.cry_alert_cooldown_s,
        )
        self.modes.add_listener(self._on_mode_change)

    # --- mode orchestration ---

    async def enter_mode(self, mode: Mode) -> None:
        """Switch modes (listener applies service changes)."""
        await self.modes.set_mode(mode)

    async def _on_mode_change(self, previous: Mode, new: Mode) -> None:
        await self.apply_mode_services()
        if new is Mode.IDLE:
            # Idle cleanup: monitoring, media, and interaction all torn down.
            self.sessions.revoke_all_media()
            self.camera.stop()
            self.audio_source.stop()
            await self.interaction.stop()
            return
        if new is Mode.SOOTHING:
            if self.modes.effective_features().get("FEATURE_AUTO_SOOTHE"):
                await self.interaction.start_soothe()
        elif new is Mode.STORY:
            await self.interaction.start_story()
        elif new is Mode.CONVERSATION:
            await self.interaction.start_conversation()
        else:
            await self.interaction.stop()

    async def apply_mode_services(self) -> None:
        """Start/stop background services to match effective feature flags."""
        features = self.modes.effective_features()
        if features.get("FEATURE_CRY_DETECTION"):
            self.cry_detector.start()
        else:
            await self.cry_detector.stop()

    def start_media(self, kind: str) -> None:
        """Start the underlying source for an approved media session."""
        if kind == "video":
            self.camera.start()
        elif kind == "audio":
            self.audio_source.start()

    # --- status blob ---

    def control_state(self) -> dict[str, object]:
        """The dashboard state returned by /control_state and most POSTs."""
        alert = self.notifier.status()
        return {
            "mode": self.modes.mode.value,
            "state": self.robot.state,
            "features": self.modes.effective_features(),
            "llm_interaction_allowed": self.modes.llm_interaction_allowed(),
            "interaction": {
                "active": self.interaction.active_behavior,
                "paused": self.interaction.paused,
            },
            "media": {
                "video_active": "video" in self.sessions.active_media_kinds(),
                "audio_active": "audio" in self.sessions.active_media_kinds(),
            },
            "alerts": alert,
            "privacy": {
                "event_log_enabled": self.event_log.enabled,
                "event_retention_seconds": self.event_log.retention_s,
            },
            "language": self.interaction.language,
        }

    async def shutdown(self) -> None:
        """Tear everything down (process exit)."""
        await self.interaction.stop()
        await self.cry_detector.stop()
        self.camera.stop()
        self.audio_source.stop()


def build_app(config: Config | None = None) -> NestApp:
    """Factory: choose real or simulated backends based on config/availability."""
    config = config or Config()

    if config.simulated:
        logger.info("Running with simulated robot, camera, and audio")
        return NestApp(
            config,
            robot_backend=SimulatedRobotBackend(),
            camera=SimulatedCameraSource(),
            audio_source=SimulatedAudioSource(),
            audio_sink=SimulatedAudioSink(),
            cry_classifier=EnergyCryClassifier(),
        )

    # Real backends, each falling back to simulated if unavailable.
    from reachy_nest.robot import DaemonRobotBackend

    robot_backend: RobotBackend = DaemonRobotBackend(config.robot_daemon_url)

    camera: CameraSource
    try:
        import cv2  # noqa: F401

        from reachy_nest.media import OpenCVCameraSource

        camera = OpenCVCameraSource(config.camera_index)
    except ImportError:
        logger.warning("OpenCV unavailable; using simulated camera")
        camera = SimulatedCameraSource()

    audio_source: AudioSource
    audio_sink: AudioSink
    try:
        import sounddevice  # noqa: F401

        from reachy_nest.media import SoundDeviceAudioSink, SoundDeviceAudioSource

        audio_source = SoundDeviceAudioSource(gain=config.mic_gain)
        audio_sink = SoundDeviceAudioSink()
    except ImportError:
        logger.warning("sounddevice unavailable; using simulated audio")
        audio_source = SimulatedAudioSource()
        audio_sink = SimulatedAudioSink()

    cry_classifier: CryClassifier
    try:
        from reachy_nest.detection import YamnetCryClassifier

        cry_classifier = YamnetCryClassifier()
    except Exception:
        logger.warning("YAMNet unavailable; using energy heuristic")
        cry_classifier = EnergyCryClassifier()

    return NestApp(
        config,
        robot_backend=robot_backend,
        camera=camera,
        audio_source=audio_source,
        audio_sink=audio_sink,
        cry_classifier=cry_classifier,
    )
