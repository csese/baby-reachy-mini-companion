import asyncio
import logging
import os
from pathlib import Path
from typing import Tuple
from urllib.request import urlretrieve

import numpy as np
from kokoro_onnx import Kokoro


logger = logging.getLogger(__name__)


KOKORO_RELEASE_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"


class LocalTTS:
    """Wrapper for Kokoro-ONNX TTS."""

    def __init__(self, model_path: str = "kokoro-v1.0.int8.onnx", voices_path: str = "voices-v1.0.bin"):
        """Initialize the TTS engine."""
        self.model_path = model_path
        self.voices_path = voices_path
        self.kokoro: Kokoro | None = None
        self._init_model()

    def _init_model(self):
        try:
            logger.info("TTS init v3 - Kokoro v1.0 auto-download enabled")

            if not os.path.exists(self.model_path):
                logger.info(f"Downloading Kokoro model to {self.model_path}...")
                self._download_release_asset(Path(self.model_path).name, self.model_path)

            if not os.path.exists(self.voices_path):
                logger.info(f"Downloading Kokoro voices to {self.voices_path}...")
                self._download_release_asset(Path(self.voices_path).name, self.voices_path)
                self._verify_voices()

            self.kokoro = Kokoro(self.model_path, self.voices_path)
            logger.info(f"Kokoro TTS loaded from {self.model_path}")
        except Exception as e:
            logger.error(f"Failed to load Kokoro TTS: {e}")
            logger.warning("Ensure kokoro-v1.0.int8.onnx and voices-v1.0.bin are present!")

    def _download_release_asset(self, filename: str, destination: str) -> None:
        """Download a Kokoro release asset."""
        url = f"{KOKORO_RELEASE_BASE}/{filename}"
        try:
            logger.info(f"Downloading {url} ...")
            urlretrieve(url, destination)
        except Exception as e:
            logger.error(f"Failed to download Kokoro asset {filename}: {e}")
            raise

    def _verify_voices(self) -> None:
        """Verify voices-v1.0.bin loads as an npz voice bundle."""
        data = np.load(self.voices_path)
        logger.info(f"Downloaded Kokoro voices with {len(data.files)} voices")

    async def synthesize(self, text: str, voice: str = "af_sarah", speed: float = 1.0) -> Tuple[int, np.ndarray]:
        """Synthesize text to audio. Returns (sample_rate, audio_float32)."""
        if self.kokoro is None:
            return 24000, np.zeros(0, dtype=np.float32)

        try:
            # Run in thread pool to avoid blocking async loop
            samples, sample_rate = await asyncio.to_thread(
                self.kokoro.create, text, voice=voice, speed=speed, lang="en-us"
            )
            return sample_rate, samples
        except Exception as e:
            logger.error(f"TTS Synthesis failed: {e}")
            return 24000, np.zeros(0, dtype=np.float32)
