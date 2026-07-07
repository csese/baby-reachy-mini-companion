"""Media streams and talkback."""

from __future__ import annotations
import io
import wave
import base64

import numpy as np
from fastapi.testclient import TestClient


def _wav_clip(seconds: float, rate: int = 16000) -> str:
    t = np.arange(int(rate * seconds)) / rate
    samples = (0.3 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(samples.tobytes())
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def test_video_feed_requires_cookie(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Direct stream access without a media session must 401."""
    client.post("/set_mode", json={"mode": "monitoring"}, headers=parent_headers)
    assert client.get("/video_feed").status_code == 401


def test_video_stream_delivers_jpeg(live_server: str) -> None:
    """The MJPEG stream contains real JPEG frames (real server, real sockets)."""
    import httpx
    from conftest import CONTROL_TOKEN

    with httpx.Client(base_url=live_server, timeout=10, trust_env=False) as http:
        token = http.post("/session", headers={"Authorization": f"Bearer {CONTROL_TOKEN}"}).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        http.post("/set_mode", json={"mode": "monitoring"}, headers=headers)
        session = http.post("/media_session", json={"kind": "video"}, headers=headers)
        assert session.status_code == 200
        assert session.json()["stream_path"] == "/video_feed"
        collected = b""
        with http.stream("GET", "/video_feed") as response:
            assert response.status_code == 200
            assert "multipart/x-mixed-replace" in response.headers["content-type"]
            for chunk in response.iter_bytes():
                collected += chunk
                if len(collected) > 4096:
                    break
        assert b"\xff\xd8" in collected  # JPEG SOI marker


def test_audio_stream_delivers_wav(live_server: str) -> None:
    """The audio stream starts with a WAV header and yields PCM."""
    import httpx
    from conftest import CONTROL_TOKEN

    with httpx.Client(base_url=live_server, timeout=10, trust_env=False) as http:
        token = http.post("/session", headers={"Authorization": f"Bearer {CONTROL_TOKEN}"}).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        http.post("/set_mode", json={"mode": "monitoring"}, headers=headers)
        session = http.post("/media_session", json={"kind": "audio"}, headers=headers)
        assert session.status_code == 200
        collected = b""
        with http.stream("GET", "/audio_stream") as response:
            assert response.status_code == 200
            for chunk in response.iter_bytes():
                collected += chunk
                if len(collected) > 2048:
                    break
        assert collected.startswith(b"RIFF")
        assert b"WAVE" in collected[:16]


def test_talkback_accepts_clip(client: TestClient, parent_headers: dict[str, str], nest) -> None:  # noqa: ANN001
    """A valid clip plays through the audio sink."""
    client.post("/set_mode", json={"mode": "talkback"}, headers=parent_headers)
    response = client.post("/talkback_audio", json={"audio_base64": _wav_clip(1.0)}, headers=parent_headers)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert nest.player._sink.played  # simulated sink recorded playback


def test_talkback_rejects_bad_clips(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Too-short and malformed clips are rejected."""
    too_short = client.post("/talkback_audio", json={"audio_base64": _wav_clip(0.1)}, headers=parent_headers)
    assert too_short.status_code == 422
    garbage = client.post("/talkback_audio", json={"audio_base64": "bm90IGEgd2F2"}, headers=parent_headers)
    assert garbage.status_code == 422
