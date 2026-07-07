"""Local cry detection.

A background loop classifies microphone audio with YAMNet (ONNX, fully local)
and — deterministically, in this code path — notifies the parent when a baby
cry is confirmed. Multi-window confirmation filters one-off misfires, and a
cooldown prevents alert spam.
"""

from __future__ import annotations
import csv
import time
import asyncio
import logging
from pathlib import Path
from collections import deque

import numpy as np

from reachy_nest.media import AudioSource
from reachy_nest.events import EventLog
from reachy_nest.notify import Notifier


logger = logging.getLogger(__name__)

YAMNET_MODEL_URL = "https://huggingface.co/jafet21/yamnetonnx/resolve/main/yamnet.onnx"
YAMNET_MAP_URL = "https://huggingface.co/jafet21/yamnetonnx/resolve/main/yamnet_class_map.csv"

CRY_CLASSES = {"Baby cry, infant cry", "Crying, sobbing", "Whimper"}


class CryClassifier:
    """Interface: score an audio window for baby crying (0..1)."""

    def score(self, audio: np.ndarray) -> float:
        """Return cry confidence for a ~1s 16 kHz window."""
        raise NotImplementedError


class YamnetCryClassifier(CryClassifier):
    """YAMNet ONNX classifier, downloaded on first use."""

    def __init__(self, cache_dir: str = "cache/models--yamnet") -> None:
        """Load (downloading if needed) the model and class map."""
        self._session = None
        self._class_names: list[str] = []
        cache = Path(cache_dir)
        cache.mkdir(parents=True, exist_ok=True)
        model_path = cache / "yamnet.onnx"
        map_path = cache / "yamnet_class_map.csv"
        try:
            self._ensure(model_path, YAMNET_MODEL_URL)
            self._ensure(map_path, YAMNET_MAP_URL)
            with open(map_path) as handle:
                reader = csv.reader(handle)
                next(reader)
                self._class_names = [row[2] for row in reader]
            import onnxruntime as ort

            self._session = ort.InferenceSession(str(model_path))
            logger.info("YAMNet cry classifier loaded")
        except Exception:
            logger.exception("Failed to load YAMNet; cry detection unavailable")

    @staticmethod
    def _ensure(path: Path, url: str) -> None:
        if path.exists():
            return
        import requests

        response = requests.get(url, stream=True, timeout=60)
        response.raise_for_status()
        with open(path, "wb") as handle:
            for chunk in response.iter_content(chunk_size=8192):
                handle.write(chunk)

    def score(self, audio: np.ndarray) -> float:
        """Sum probabilities of cry-related classes."""
        if self._session is None:
            return 0.0
        target = 15600  # 0.975 s at 16 kHz
        if len(audio) < target:
            audio = np.pad(audio, (0, target - len(audio)))
        else:
            audio = audio[:target]
        try:
            inputs = {self._session.get_inputs()[0].name: audio.astype(np.float32)}
            scores = self._session.run(None, inputs)[0][0]
        except Exception:
            logger.exception("YAMNet inference failed")
            return 0.0
        total = 0.0
        for index, name in enumerate(self._class_names):
            if name in CRY_CLASSES:
                total += float(scores[index])
        return min(total, 1.0)


class EnergyCryClassifier(CryClassifier):
    """Dependency-free fallback: flags sustained tonal energy bursts.

    Only used when onnxruntime/YAMNet are unavailable (e.g. CI); good enough
    to exercise the alert path with the simulated audio source.
    """

    def score(self, audio: np.ndarray) -> float:
        """Crude loudness+periodicity heuristic."""
        if audio.size == 0:
            return 0.0
        rms = float(np.sqrt(np.mean(audio**2)))
        if rms < 0.05:
            return 0.0
        spectrum = np.abs(np.fft.rfft(audio))
        freqs = np.fft.rfftfreq(len(audio), d=1.0 / 16000)
        band = spectrum[(freqs > 250) & (freqs < 1200)].sum()
        ratio = float(band / (spectrum.sum() + 1e-9))
        return min(1.0, rms * 4.0) * ratio


class CryDetector:
    """Background loop: mic -> classifier -> deterministic parent alert."""

    def __init__(
        self,
        source: AudioSource,
        classifier: CryClassifier,
        notifier: Notifier,
        event_log: EventLog,
        threshold: float = 0.35,
        confirmations: int = 2,
        window: int = 4,
        cooldown_s: float = 60.0,
    ) -> None:
        """Configure thresholds; the loop is started per-mode."""
        self._source = source
        self._classifier = classifier
        self._notifier = notifier
        self._event_log = event_log
        self._threshold = threshold
        self._confirmations = confirmations
        self._recent: deque[bool] = deque(maxlen=window)
        self._cooldown_s = cooldown_s
        self._last_alert_mono = 0.0
        self._task: asyncio.Task[None] | None = None
        self.running = False

    def start(self) -> None:
        """Start the detection loop (idempotent)."""
        if self._task is not None:
            return
        self._source.start()
        self.running = True
        self._task = asyncio.get_running_loop().create_task(self._loop())
        self._event_log.record("cry_detection", enabled=True)

    async def stop(self) -> None:
        """Stop the loop and release the microphone."""
        if self._task is None:
            return
        self.running = False
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
        self._source.stop()
        self._recent.clear()
        self._event_log.record("cry_detection", enabled=False)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            chunk = self._source.read_chunk(seconds=1.0)
            if chunk is None or chunk.size == 0:
                continue
            score = await asyncio.to_thread(self._classifier.score, chunk)
            self._recent.append(score >= self._threshold)
            if sum(self._recent) >= self._confirmations:
                self._recent.clear()
                await self._maybe_alert(score)

    async def _maybe_alert(self, confidence: float) -> None:
        now = time.monotonic()
        if now - self._last_alert_mono < self._cooldown_s:
            return
        self._last_alert_mono = now
        # Deterministic delivery — never routed through an LLM.
        status = await self._notifier.send_alert("baby_crying", "Reachy Nest: baby crying detected in the nursery.")
        self._event_log.record(
            "baby_crying",
            status=status["status"],
            provider=status.get("provider"),
            confidence=confidence,
        )
