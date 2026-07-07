"""Local speech stack: TTS (Kokoro), STT (Faster-Whisper), LLM client.

All engines are optional and lazily loaded; every consumer must tolerate an
engine being unavailable. Nothing here ever calls a cloud service — the LLM
client points at a local OpenAI-compatible server (Ollama/vLLM).
"""

from __future__ import annotations
import asyncio
import logging
from typing import Any

import numpy as np


logger = logging.getLogger(__name__)

KOKORO_RELEASE_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"

VOICE_BY_LANGUAGE = {"en": "af_sarah", "fr": "ff_siwis", "es": "ef_dora"}
KOKORO_LANG_BY_LANGUAGE = {"en": "en-us", "fr": "fr-fr", "es": "es"}


class TextToSpeech:
    """Kokoro ONNX wrapper with graceful degradation."""

    def __init__(self, model_path: str = "kokoro-v1.0.int8.onnx", voices_path: str = "voices-v1.0.bin") -> None:
        """Store paths; load lazily on first synthesis."""
        self._model_path = model_path
        self._voices_path = voices_path
        self._kokoro: Any = None
        self._load_attempted = False

    def _load(self) -> None:
        self._load_attempted = True
        try:
            import os
            from urllib.request import urlretrieve

            for path in (self._model_path, self._voices_path):
                if not os.path.exists(path):
                    name = os.path.basename(path)
                    logger.info("Downloading Kokoro asset %s", name)
                    urlretrieve(f"{KOKORO_RELEASE_BASE}/{name}", path)
            from kokoro_onnx import Kokoro

            self._kokoro = Kokoro(self._model_path, self._voices_path)
            logger.info("Kokoro TTS loaded")
        except Exception:
            logger.exception("Kokoro TTS unavailable")

    @property
    def available(self) -> bool:
        """Whether synthesis is possible."""
        if not self._load_attempted:
            self._load()
        return self._kokoro is not None

    async def synthesize(self, text: str, language: str = "en", speed: float = 1.0) -> tuple[int, np.ndarray]:
        """Synthesize; returns (sample_rate, float32 samples) — empty on failure."""
        if not self.available:
            return 24000, np.zeros(0, dtype=np.float32)
        voice = VOICE_BY_LANGUAGE.get(language, "af_sarah")
        lang = KOKORO_LANG_BY_LANGUAGE.get(language, "en-us")
        try:
            samples, sample_rate = await asyncio.to_thread(
                self._kokoro.create, text, voice=voice, speed=speed, lang=lang
            )
            return sample_rate, samples
        except Exception:
            logger.exception("TTS synthesis failed")
            return 24000, np.zeros(0, dtype=np.float32)


class SpeechToText:
    """Faster-Whisper wrapper, lazily loaded."""

    def __init__(self, model_size: str = "small.en") -> None:
        """Store config; load on first use."""
        self._model_size = model_size
        self._model: Any = None
        self._load_attempted = False

    def _load(self) -> None:
        self._load_attempted = True
        try:
            from faster_whisper import WhisperModel

            self._model = WhisperModel(self._model_size, device="auto", compute_type="int8")
            logger.info("Faster-Whisper loaded (%s)", self._model_size)
        except Exception:
            logger.exception("Faster-Whisper unavailable")

    @property
    def available(self) -> bool:
        """Whether transcription is possible."""
        if not self._load_attempted:
            self._load()
        return self._model is not None

    async def transcribe(self, audio: np.ndarray) -> str:
        """Transcribe 16 kHz mono float32 audio."""
        if not self.available:
            return ""
        try:

            def _run() -> str:
                segments, _ = self._model.transcribe(audio, beam_size=5)
                return " ".join(segment.text for segment in segments).strip()

            return await asyncio.to_thread(_run)
        except Exception:
            logger.exception("Transcription failed")
            return ""


class ChildSafeLLM:
    """Minimal chat client for Story/Conversation modes.

    Deliberately has **no tools**: the model cannot send notifications, change
    settings, or start media (PRD child-interaction constraints). History is
    kept in memory only and cleared whenever interaction mode ends.
    """

    def __init__(self, base_url: str, model: str, api_key: str) -> None:
        """Point at a local OpenAI-compatible server."""
        self._base_url = base_url
        self._model = model
        self._api_key = api_key
        self._client: Any = None
        self.history: list[dict[str, str]] = []
        self.max_history = 10

    def _ensure_client(self) -> bool:
        if self._client is not None:
            return True
        try:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(base_url=self._base_url, api_key=self._api_key)
            return True
        except Exception:
            logger.exception("OpenAI client unavailable")
            return False

    def reset(self) -> None:
        """Drop conversation history (no transcripts are persisted)."""
        self.history.clear()

    async def reply(self, system_prompt: str, user_text: str, max_tokens: int = 220) -> str:
        """One-turn child-safe completion; empty string on any failure."""
        if not self._ensure_client():
            return ""
        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(self.history[-self.max_history :])
        messages.append({"role": "user", "content": user_text})
        try:
            response = await self._client.chat.completions.create(
                model=self._model, messages=messages, max_tokens=max_tokens, temperature=0.6
            )
            text = (response.choices[0].message.content or "").strip()
        except Exception:
            logger.exception("LLM request failed")
            return ""
        if text:
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": text})
        return text
