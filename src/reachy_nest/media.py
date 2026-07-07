"""Camera and audio capture/playback with simulated fallbacks.

Sources are started only when something needs them (parent stream or cry
detection) and stopped when idle — camera and microphone are **off by
default** (PRD: media off until the parent starts it).
"""

from __future__ import annotations
import io
import time
import wave
import base64
import struct
import logging
import threading
from typing import Any, Callable, Iterator

import numpy as np


logger = logging.getLogger(__name__)

AUDIO_SAMPLE_RATE = 16000


# ---------------------------------------------------------------------------
# Camera
# ---------------------------------------------------------------------------


class CameraSource:
    """Interface: provides the latest JPEG frame."""

    def start(self) -> None:
        """Begin capture."""
        raise NotImplementedError

    def stop(self) -> None:
        """End capture."""
        raise NotImplementedError

    def latest_jpeg(self) -> bytes | None:
        """Most recent frame encoded as JPEG."""
        raise NotImplementedError


class OpenCVCameraSource(CameraSource):
    """Local webcam / robot camera via OpenCV, polled in a thread."""

    def __init__(self, camera_index: int = 0, fps: float = 15.0) -> None:
        """Configure but do not open the device yet."""
        self._camera_index = camera_index
        self._interval = 1.0 / fps
        self._latest: bytes | None = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Open the device and start polling."""
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop polling and release the device."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
        with self._lock:
            self._latest = None

    def latest_jpeg(self) -> bytes | None:
        """Latest encoded frame."""
        with self._lock:
            return self._latest

    def _loop(self) -> None:
        import cv2  # heavy import kept local

        capture = cv2.VideoCapture(self._camera_index)
        try:
            while not self._stop_event.is_set():
                ok, frame = capture.read()
                if ok:
                    encoded, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                    if encoded:
                        with self._lock:
                            self._latest = buf.tobytes()
                time.sleep(self._interval)
        finally:
            capture.release()


class SimulatedCameraSource(CameraSource):
    """Generates real JPEG frames (moving gradient + timestamp block)."""

    def __init__(self) -> None:
        """Idle until started."""
        self._running = False

    def start(self) -> None:
        """Begin producing frames."""
        self._running = True

    def stop(self) -> None:
        """Stop producing frames."""
        self._running = False

    def latest_jpeg(self) -> bytes | None:
        """Synthesize a frame on demand."""
        if not self._running:
            return None
        height, width = 240, 320
        t = time.time()
        x = np.linspace(0, 255, width, dtype=np.float32)
        y = np.linspace(0, 255, height, dtype=np.float32)[:, None]
        phase = (t * 40.0) % 255.0
        frame = np.zeros((height, width, 3), dtype=np.uint8)
        frame[:, :, 0] = ((x + phase) % 255).astype(np.uint8)
        frame[:, :, 1] = ((y + phase) % 255).astype(np.uint8)
        frame[:, :, 2] = int(phase)
        return _encode_jpeg(frame)


def _encode_jpeg(frame: np.ndarray) -> bytes:
    """Encode an RGB ndarray to JPEG, preferring cv2, falling back to PIL/stdlib."""
    try:
        import cv2

        ok, buf = cv2.imencode(".jpg", frame)
        if ok:
            return bytes(buf.tobytes())
    except ImportError:
        pass
    try:
        from PIL import Image

        out = io.BytesIO()
        Image.fromarray(frame).save(out, format="JPEG")
        return out.getvalue()
    except ImportError:
        # Minimal grayscale JPEG via stdlib is impractical; return a tiny
        # pre-encoded JPEG so stream consumers still see valid frames.
        return _TINY_JPEG


# A valid 1x1 grey JPEG (used only when no encoder is installed).
_TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=="
)


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------


class AudioSource:
    """Interface: yields mono float32 chunks at 16 kHz."""

    def start(self) -> None:
        """Begin capture."""
        raise NotImplementedError

    def stop(self) -> None:
        """End capture."""
        raise NotImplementedError

    def read_chunk(self, seconds: float = 0.5) -> np.ndarray | None:
        """Return the next chunk, or None if unavailable."""
        raise NotImplementedError


class SoundDeviceAudioSource(AudioSource):
    """Microphone capture via sounddevice with an internal ring buffer."""

    def __init__(self, gain: float = 1.0) -> None:
        """Configure but do not open the device yet."""
        self._gain = gain
        self._stream: Any = None
        self._buffer: list[np.ndarray] = []
        self._lock = threading.Lock()

    def start(self) -> None:
        """Open the input stream."""
        if self._stream is not None:
            return
        import sounddevice as sd

        def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
            mono = np.asarray(indata, dtype=np.float32).mean(axis=1) * self._gain
            with self._lock:
                self._buffer.append(mono)
                # Keep at most ~10s buffered.
                total = sum(len(chunk) for chunk in self._buffer)
                while total > AUDIO_SAMPLE_RATE * 10 and self._buffer:
                    total -= len(self._buffer.pop(0))

        self._stream = sd.InputStream(samplerate=AUDIO_SAMPLE_RATE, channels=1, callback=callback)
        self._stream.start()

    def stop(self) -> None:
        """Close the input stream."""
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        with self._lock:
            self._buffer.clear()

    def read_chunk(self, seconds: float = 0.5) -> np.ndarray | None:
        """Drain up to `seconds` of audio from the buffer."""
        needed = int(AUDIO_SAMPLE_RATE * seconds)
        with self._lock:
            if not self._buffer:
                return None
            data = np.concatenate(self._buffer)
            self._buffer.clear()
        return data[-needed:] if len(data) > needed else data


class SimulatedAudioSource(AudioSource):
    """Quiet noise generator with an injectable 'cry' burst for testing."""

    def __init__(self) -> None:
        """Idle until started."""
        self._running = False
        self._cry_until = 0.0

    def start(self) -> None:
        """Begin producing audio."""
        self._running = True

    def stop(self) -> None:
        """Stop producing audio."""
        self._running = False

    def inject_cry(self, seconds: float = 3.0) -> None:
        """Make subsequent chunks sound like a cry (test hook)."""
        self._cry_until = time.time() + seconds

    def read_chunk(self, seconds: float = 0.5) -> np.ndarray | None:
        """Produce noise (or a wailing tone while a cry is injected)."""
        if not self._running:
            return None
        n = int(AUDIO_SAMPLE_RATE * seconds)
        t = np.arange(n, dtype=np.float32) / AUDIO_SAMPLE_RATE
        if time.time() < self._cry_until:
            # Rough infant-cry-like signal: modulated 400-600 Hz wail.
            f = 500 + 100 * np.sin(2 * np.pi * 3.0 * t)
            return (0.5 * np.sin(2 * np.pi * f * t)).astype(np.float32)
        return (0.005 * np.random.randn(n)).astype(np.float32)


class AudioSink:
    """Interface: plays mono float32 audio."""

    async def play(self, samples: np.ndarray, sample_rate: int) -> float:
        """Play audio; returns the playback duration in seconds."""
        raise NotImplementedError


class SoundDeviceAudioSink(AudioSink):
    """Speaker playback via sounddevice."""

    async def play(self, samples: np.ndarray, sample_rate: int) -> float:
        """Play and wait."""
        import asyncio

        import sounddevice as sd

        duration = len(samples) / sample_rate

        def _play() -> None:
            sd.play(samples, samplerate=sample_rate, blocking=True)

        await asyncio.to_thread(_play)
        return duration


class SimulatedAudioSink(AudioSink):
    """Records what would have been played."""

    def __init__(self) -> None:
        """Track playback history."""
        self.played: list[tuple[int, int]] = []  # (num_samples, sample_rate)

    async def play(self, samples: np.ndarray, sample_rate: int) -> float:
        """Pretend to play instantly."""
        self.played.append((len(samples), sample_rate))
        return len(samples) / sample_rate


# ---------------------------------------------------------------------------
# Encoding helpers
# ---------------------------------------------------------------------------


def wav_header(sample_rate: int = AUDIO_SAMPLE_RATE, bits: int = 16, channels: int = 1) -> bytes:
    """Streaming WAV header with an unknown (max) data length."""
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    return (
        b"RIFF"
        + struct.pack("<I", 0xFFFFFFFF)
        + b"WAVE"
        + b"fmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, block_align, bits)
        + b"data"
        + struct.pack("<I", 0xFFFFFFFF)
    )


def float_to_pcm16(samples: np.ndarray) -> bytes:
    """Convert float32 [-1, 1] to little-endian PCM16 bytes."""
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def decode_wav_base64(payload: str, max_seconds: float = 20.0) -> tuple[np.ndarray, int]:
    """Decode a base64 WAV clip into mono float32; enforce a length cap."""
    raw = base64.b64decode(payload, validate=True)
    with wave.open(io.BytesIO(raw), "rb") as wav_file:
        channels = wav_file.getnchannels()
        width = wav_file.getsampwidth()
        rate = wav_file.getframerate()
        frames = wav_file.getnframes()
        if frames / max(rate, 1) > max_seconds:
            raise ValueError("Clip too long")
        data = wav_file.readframes(frames)
    if width == 2:
        samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        samples = np.frombuffer(data, dtype="<i4").astype(np.float32) / 2147483648.0
    elif width == 1:
        samples = (np.frombuffer(data, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError("Unsupported sample width")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def mjpeg_stream(source: CameraSource, is_active: "Callable[[], bool]", fps: float = 10.0) -> Iterator[bytes]:
    """Yield multipart MJPEG parts while `is_active` stays true."""
    interval = 1.0 / fps
    while is_active():
        frame = source.latest_jpeg()
        if frame:
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(frame)).encode()
                + b"\r\n\r\n"
                + frame
                + b"\r\n"
            )
        time.sleep(interval)
